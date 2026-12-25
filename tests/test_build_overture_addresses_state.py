"""Offline unit tests for per-state Overture Maps Addresses builder (`CDLA-Permissive-2.0`).

Runs 100% air-gapped using DuckDB to synthesize a local Overture-schema GeoParquet
fixture (zero S3/network access required).
"""

from __future__ import annotations

import json
from pathlib import Path
import time

import duckdb
from libzim.reader import Archive

from scripts.build_overture_addresses_state import (
    ADDRESSES_LICENSE_ID,
    AddressZimReader,
    build_state_addresses_zim,
    lookup_address_in_zim,
    main,
    normalize_street_name,
)
from scripts.build_streetzim_state import resolve_state_spec


def _write_synthetic_overture_addresses_parquet(parquet_path: Path) -> Path:
    """Create a realistic local Overture `theme=addresses/type=address` Parquet fixture."""
    con = duckdb.connect()
    try:
        con.execute(
            """
            CREATE TABLE raw_addr AS
            SELECT * FROM (VALUES
                -- Valid Utah addresses
                ('ov-1', '123', 'Main Street', NULL, '84532', 'Moab', 'US',
                 [{'value': 'US-UT'}, {'value': 'Moab'}],
                 {'xmin': -109.54984, 'xmax': -109.54984, 'ymin': 38.57331, 'ymax': 38.57331},
                 [{'dataset': 'OpenAddresses', 'property': ''}]),
                ('ov-2', '125', 'Main St', 'Suite B', '84532', 'Moab', 'US',
                 [{'value': 'UT'}, {'value': 'Moab'}],
                 {'xmin': -109.54981, 'xmax': -109.54981, 'ymin': 38.57345, 'ymax': 38.57345},
                 [{'dataset': 'NAD', 'property': ''}]),
                ('ov-3', '450', 'Zion Park Boulevard', '', '84767', 'Springdale', 'US',
                 [{'value': 'US-UT'}, {'value': 'Springdale'}],
                 {'xmin': -112.99855, 'xmax': -112.99855, 'ymin': 37.18887, 'ymax': 37.18887},
                 [{'dataset': 'OpenAddresses', 'property': ''}]),
                ('ov-4', '100', 'East Center Street', '', '84770', 'St George', 'US',
                 [{'value': 'US-UT'}, {'value': 'St George'}],
                 {'xmin': -113.58413, 'xmax': -113.58413, 'ymin': 37.10415, 'ymax': 37.10415},
                 [{'dataset': 'NAD', 'property': ''}]),
                -- Duplicate of ov-1 (must be deduplicated)
                ('ov-1-dup', '123', 'Main St', NULL, '84532', 'Moab', 'US',
                 [{'value': 'US-UT'}, {'value': 'Moab'}],
                 {'xmin': -109.54984, 'xmax': -109.54984, 'ymin': 38.57331, 'ymax': 38.57331},
                 [{'dataset': 'NAD', 'property': ''}]),
                -- Out-of-state Nevada address inside Utah's bounding-box edge (must be clipped out by state code)
                ('ov-nv', '55', 'Mesquite Blvd', '', '89027', 'Mesquite', 'US',
                 [{'value': 'US-NV'}, {'value': 'Mesquite'}],
                 {'xmin': -114.05100, 'xmax': -114.05100, 'ymin': 36.80550, 'ymax': 36.80550},
                 [{'dataset': 'NAD', 'property': ''}]),
                -- Out-of-bounds Colorado address (must be clipped out by spatial bbox)
                ('ov-co', '900', 'Main Ave', '', '81301', 'Durango', 'US',
                 [{'value': 'US-CO'}, {'value': 'Durango'}],
                 {'xmin': -107.88007, 'xmax': -107.88007, 'ymin': 37.27528, 'ymax': 37.27528},
                 [{'dataset': 'NAD', 'property': ''}]),
                -- ODbL-tainted record (must be rejected to keep pack strictly CDLA-Permissive-2.0)
                ('ov-taint', '999', 'Tainted Ln', '', '84532', 'Moab', 'US',
                 [{'value': 'US-UT'}, {'value': 'Moab'}],
                 {'xmin': -109.54000, 'xmax': -109.54000, 'ymin': 38.57000, 'ymax': 38.57000},
                 [{'dataset': 'OpenStreetMap', 'property': 'ODbL'}])
            ) AS t(id, number, street, unit, postcode, postal_city, country, address_levels, bbox, sources)
            """
        )
        con.execute(f"COPY raw_addr TO '{parquet_path.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    return parquet_path


def test_build_utah_addresses_zim_and_sub_5ms_offline_lookup(tmp_path: Path) -> None:
    parquet_path = _write_synthetic_overture_addresses_parquet(tmp_path / "utah_overture.parquet")
    out_dir = tmp_path / "dist"
    utah = resolve_state_spec("utah")

    summary = build_state_addresses_zim(
        utah,
        output_dir=out_dir,
        version_tag="2026-12",
        input_parquet=str(parquet_path),
        threads=4,
    )

    zim_path = Path(summary["output_zim"])
    assert zim_path.name == "nosignal_addresses_us_ut_2026-12.zim"
    assert zim_path.is_file()
    assert summary["layer_kind"] == "addresses"
    assert summary["license"] == ADDRESSES_LICENSE_ID
    assert summary["address_count"] == 4  # 4 unique Utah CDLA-Permissive-2.0 records (NV, CO, dup, ODbL excluded)
    assert summary["postcode_count"] == 3

    # Inspect ZIM metadata & map-config.json for pure CDLA-Permissive-2.0 compliance
    arch = Archive(str(zim_path))
    cfg = json.loads(bytes(arch.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["layerKind"] == "addresses"
    assert cfg["project"] == "addresses"
    assert cfg["region"] == "us_ut"
    assert cfg["license"] == "CDLA-Permissive-2.0"
    assert cfg["addressCount"] == 4
    cfg_raw = json.dumps(cfg).lower()
    assert "odbl" not in cfg_raw
    assert "cc-by-nc" not in cfg_raw

    # Verify ZIM License & Tags metadata
    assert bytes(arch.get_metadata("License")).decode("utf-8") == "CDLA-Permissive-2.0"
    tags = bytes(arch.get_metadata("Tags")).decode("utf-8")
    assert "layer:addresses" in tags
    assert "license:CDLA-Permissive-2.0" in tags

    # Fast < 5 ms offline lookup on open reader for "123 Main St, Moab, UT"
    reader = AddressZimReader(zim_path)
    # Warm single manifest read already done in __init__; time exact query lookup
    t0 = time.perf_counter()
    hits = reader.lookup("123 Main St, Moab, UT")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 5.0, f"Offline lookup took {elapsed_ms:.2f} ms (expected < 5 ms)"
    assert len(hits) >= 1
    top = hits[0]
    assert top["number"] == "123"
    assert top["city"] == "Moab"
    assert top["state"] == "UT"
    assert top["postcode"] == "84532"
    assert abs(top["lat"] - 38.57331) < 1e-5
    assert abs(top["lon"] - (-109.54984)) < 1e-5

    # Directional + suffix normalization: "100 Center St, St George, UT" finds "100 East Center Street"
    center_hits = reader.lookup("100 Center St, St George, UT")
    assert len(center_hits) == 1
    assert center_hits[0]["postcode"] == "84770"

    # Abbreviated street type lookup: "450 Zion Park Blvd, Springdale, UT"
    zion_hits = lookup_address_in_zim(zim_path, "450 Zion Park Blvd, Springdale, UT")
    assert len(zion_hits) == 1
    assert zion_hits[0]["postcode"] == "84767"

    # Pure postcode lookup
    zip_hits = reader.lookup("84532")
    assert len(zip_hits) == 1
    assert zip_hits[0]["city"] == "Moab"

    # Clipped / rejected records MUST NOT appear
    assert reader.lookup("999 Tainted Ln, Moab, UT") == []
    assert reader.lookup("55 Mesquite Blvd, Mesquite, NV") == []
    assert reader.lookup("900 Main Ave, Durango, CO") == []


def test_adaptive_subsharding_and_cli_dry_run(tmp_path: Path, capsys) -> None:
    # Verify adaptive 3-char sub-sharding when bucket exceeds max_shard_records=1
    parquet_path = _write_synthetic_overture_addresses_parquet(tmp_path / "subshard.parquet")
    utah = resolve_state_spec("ut")
    summary = build_state_addresses_zim(
        utah,
        output_dir=tmp_path / "out",
        version_tag="2026-12",
        input_parquet=str(parquet_path),
        max_shard_records=1,
    )
    assert "ma" in summary["subsharded_prefixes"]
    hits = lookup_address_in_zim(summary["output_zim"], "125 Main St, Moab, UT")
    assert len(hits) == 1
    assert hits[0]["unit"] == "Suite B"

    # Normalization check
    assert normalize_street_name("North Main Street") == "n main st"
    assert normalize_street_name("Zion Park Boulevard") == "zion park blvd"

    # CLI --dry-run produces valid JSON plan without network
    rc = main(["--state", "utah", "--output-dir", str(tmp_path / "dry"), "--dry-run"])
    assert rc == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["built"] == 1
    plan = captured["results"][0]
    assert plan["dry_run"] is True
    assert plan["region"] == "us_ut"
    assert plan["license"] == "CDLA-Permissive-2.0"
    assert "theme=addresses/type=address/*.parquet" in plan["source_parquet"]


def test_scale_10k_addresses_lookup_under_5ms(tmp_path: Path) -> None:
    """Verify prefix-sharded lookup remains < 5 ms even across 10,000 addresses."""
    parquet_path = tmp_path / "utah_10k.parquet"
    con = duckdb.connect()
    try:
        con.execute(
            """
            CREATE TABLE synth AS
            SELECT
                'ov-' || i AS id,
                CAST(100 + i AS VARCHAR) AS number,
                CASE (i % 10)
                    WHEN 0 THEN 'Main St'
                    WHEN 1 THEN 'Maple Ave'
                    WHEN 2 THEN 'Center St'
                    WHEN 3 THEN 'Canyon Rd'
                    WHEN 4 THEN 'Zion Park Blvd'
                    WHEN 5 THEN 'Redrock Trl'
                    WHEN 6 THEN 'Cedar Dr'
                    WHEN 7 THEN 'Pine Ln'
                    WHEN 8 THEN 'Summit Way'
                    ELSE 'Valley Ct'
                END AS street,
                '' AS unit,
                CAST(84532 + (i % 50) AS VARCHAR) AS postcode,
                CASE WHEN i % 50 = 0 THEN 'Moab' ELSE 'Springdale' END AS postal_city,
                'US' AS country,
                [{'value': 'US-UT'}] AS address_levels,
                {'xmin': -112.95 + (i % 100) * 0.001, 'xmax': -112.95 + (i % 100) * 0.001,
                 'ymin': 37.20 + (i % 100) * 0.001, 'ymax': 37.20 + (i % 100) * 0.001} AS bbox,
                [{'dataset': 'NAD'}] AS sources
            FROM range(10000) t(i)
            """
        )
        con.execute(f"COPY synth TO '{parquet_path.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()

    utah = resolve_state_spec("utah")
    summary = build_state_addresses_zim(
        utah,
        output_dir=tmp_path / "out",
        version_tag="2026-12",
        input_parquet=str(parquet_path),
        max_shard_records=1500,
    )
    assert summary["address_count"] == 10000
    assert "ma" in summary["subsharded_prefixes"]
    reader = AddressZimReader(summary["output_zim"])
    t0 = time.perf_counter()
    hits = reader.lookup("150 Main St, Moab, UT")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 5.0, f"10k-scale lookup took {elapsed_ms:.2f} ms (expected < 5 ms)"
    assert len(hits) >= 1
    assert hits[0]["number"] == "150"
    assert hits[0]["city"] == "Moab"

