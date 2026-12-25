"""TDD & Validation Tests (`UP-21`..`UP-24`) for Gate 4 POI Pipelines (`nosignal_pois_core` & `nosignal_pois_osm`)."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import time
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import pytest
from click.testing import CliRunner
from libzim.reader import Archive

from terrazim.cli import main as cli_main
from terrazim.fetch.ham_batch import generate_ed25519_keypair
from terrazim.fetch.pois_common import (
    ALLOWED_POI_SOURCES,
    ODBL_POI_SOURCES,
    POI_RECORD_SCHEMA,
    REJECTED_PROPRIETARY_POI_SOURCES,
    normalize_poi_record,
    validate_poi_pack_licenses,
    validate_poi_source,
)
from terrazim.fetch.pois_emergency import (
    parse_faa_nasr_apt_csv,
    parse_nrel_afdc_records,
    parse_ourairports_csv,
    parse_usgs_nsd_records,
)
from terrazim.fetch.pois_fedrec import parse_fedrec_geojson, parse_ridb_csv_zip
from terrazim.fetch.pois_gazetteer import parse_cgndb_csv, parse_gnis_domestic_text
from terrazim.fetch.pois_osm import extract_osm_pois_from_geojsonseq
from terrazim.fetch.pois_overture import query_overture_places_parquet
from terrazim.zim.pois_pack import (
    apply_poi_delta_to_sqlite,
    build_pois_sqlite,
    build_pois_zim,
    check_poi_sanity_gates,
    compute_poi_delta,
    run_poi_batch,
)


def _sample_core_pois() -> list[dict[str, Any]]:
    return [
        normalize_poi_record(
            poi_id="ov:1001",
            name="Moab Gear Trader",
            category="outdoor_supply",
            subcategory="gear",
            lat=38.5733,
            lon=-109.5498,
            source_dataset="overture_places",
            license_class="cdla_permissive_2_0",
            attribution="Overture Maps Foundation",
        ),
        normalize_poi_record(
            poi_id="ridb:fac-201",
            name="Sand Flats Recreation Area Campground",
            category="campground",
            subcategory="developed_camp",
            lat=38.5750,
            lon=-109.5001,
            elev_m=1320.0,
            source_dataset="ridb",
            license_class="public_domain",
            attribution="Recreation.gov RIDB",
        ),
        normalize_poi_record(
            poi_id="gnis:1441234",
            name="Delicate Arch",
            category="landmark",
            subcategory="arch",
            lat=38.7436,
            lon=-109.4993,
            elev_m=1465.0,
            source_dataset="usgs_gnis",
            license_class="public_domain",
            attribution="USGS GNIS",
        ),
        normalize_poi_record(
            poi_id="nsd:hosp-1",
            name="Moab Regional Hospital",
            category="emergency",
            subcategory="hospital",
            lat=38.5670,
            lon=-109.5480,
            source_dataset="usgs_nsd",
            license_class="public_domain",
            attribution="USGS National Structures Dataset",
        ),
        normalize_poi_record(
            poi_id="nasr:CNY",
            name="Canyonlands Regional Airport",
            category="aviation",
            subcategory="airport",
            lat=38.7550,
            lon=-109.7548,
            elev_m=1389.0,
            source_dataset="faa_nasr",
            license_class="public_domain",
            attribution="FAA NASR",
        ),
    ]


def _sample_osm_pois() -> list[dict[str, Any]]:
    return [
        normalize_poi_record(
            poi_id="osm:node/9001",
            name="Hidden Spring",
            category="water",
            subcategory="spring",
            lat=38.5810,
            lon=-109.5120,
            source_dataset="osm_pois",
            license_class="odbl_1_0",
            attribution="© OpenStreetMap contributors (ODbL 1.0)",
        ),
        normalize_poi_record(
            poi_id="osm:node/9002",
            name="Rim Backcountry Shelter",
            category="shelter",
            subcategory="wilderness_hut",
            lat=38.5900,
            lon=-109.5200,
            source_dataset="osm_pois",
            license_class="odbl_1_0",
            attribution="© OpenStreetMap contributors (ODbL 1.0)",
        ),
    ]


def test_up21_poi_license_allowlist_and_strict_odbl_isolation(tmp_path: Path) -> None:
    """UP-21: Reject proprietary/NC sources everywhere and reject cross-contamination between core & osm packs."""
    assert "overture_places" in ALLOWED_POI_SOURCES
    assert "osm_pois" in ODBL_POI_SOURCES
    for bad in ("ioverlander", "alltrails", "trailforks", "park4night", "activecaptain", "global_fishing_watch_nc"):
        assert bad in REJECTED_PROPRIETARY_POI_SOURCES
        with pytest.raises(ValueError):
            validate_poi_source(bad)

    core = _sample_core_pois()
    osm = _sample_osm_pois()

    # Valid isolated packs pass
    validate_poi_pack_licenses(core, pack_kind="core")
    validate_poi_pack_licenses(osm, pack_kind="osm")

    # Cross-contamination MUST fail unconditionally
    with pytest.raises(ValueError, match="ODbL"):
        validate_poi_pack_licenses([*core, osm[0]], pack_kind="core")
    with pytest.raises(ValueError, match="ODbL"):
        validate_poi_pack_licenses([*osm, core[0]], pack_kind="osm")
    with pytest.raises(ValueError):
        build_pois_zim("us-ut-moab", [*core, osm[0]], pack_kind="core", zim_path=tmp_path / "bad.zim")


def test_up21_source_parsers_overture_ridb_gnis_emergency_osm(tmp_path: Path) -> None:
    """Verify all 5 P0 POI source ETL adapters normalize cleanly into nosignal.pois.v1."""
    # 1. Overture DuckDB local GeoParquet query with bbox pushdown
    pq_path = tmp_path / "overture_places.parquet"
    con = duckdb.connect()
    con.execute(
        f"""
        COPY (
            SELECT
                'ov-1' AS id,
                {{'primary': 'Desert Fuel Stop'}} AS names,
                {{'primary': 'gas_station'}} AS categories,
                0.95::DOUBLE AS confidence,
                {{'xmin': -109.55, 'xmax': -109.55, 'ymin': 38.57, 'ymax': 38.57}} AS bbox,
                [{{'dataset': 'meta'}}] AS sources
            UNION ALL
            SELECT
                'ov-outside' AS id,
                {{'primary': 'Far Away Shop'}} AS names,
                {{'primary': 'retail'}} AS categories,
                0.95::DOUBLE AS confidence,
                {{'xmin': -70.0, 'xmax': -70.0, 'ymin': 42.0, 'ymax': 42.0}} AS bbox,
                [{{'dataset': 'foursquare'}}] AS sources
        ) TO '{pq_path.as_posix()}' (FORMAT PARQUET)
        """
    )
    con.close()
    ov_recs = query_overture_places_parquet(
        parquet_glob=str(pq_path),
        bbox=(-110.0, 38.0, -109.0, 39.0),
        min_confidence=0.5,
    )
    assert len(ov_recs) == 1
    assert ov_recs[0]["name"] == "Desert Fuel Stop"
    assert ov_recs[0]["source_dataset"] == "overture_places"
    assert ov_recs[0]["license_class"] == "cdla_permissive_2_0"

    # 1b. Live Overture 2026-12-16.0 schema (`taxonomy` + `basic_category`, no legacy `categories`)
    pq_2026 = tmp_path / "overture_2026_12_16.parquet"
    con2 = duckdb.connect()
    con2.execute(
        f"""
        COPY (
            SELECT
                'ov-2026-1' AS id,
                {{'primary': 'Porcupine Trailhead'}} AS names,
                'recreational_trail_or_path' AS basic_category,
                {{'primary': 'trailhead', 'hierarchy': ['sports_and_recreation', 'trailhead'], 'alternates': ['mountain_bike_trail']}} AS taxonomy,
                0.91::DOUBLE AS confidence,
                {{'xmin': -109.52, 'xmax': -109.52, 'ymin': 38.58, 'ymax': 38.58}} AS bbox,
                [{{'dataset': 'meta'}}] AS sources
            UNION ALL
            SELECT
                'ov-2026-2' AS id,
                {{'primary': 'Canyon Fuel Co'}} AS names,
                'gas_station' AS basic_category,
                {{'primary': NULL::VARCHAR, 'hierarchy': ['automotive'], 'alternates': []::VARCHAR[]}} AS taxonomy,
                0.88::DOUBLE AS confidence,
                {{'xmin': -109.54, 'xmax': -109.54, 'ymin': 38.57, 'ymax': 38.57}} AS bbox,
                [{{'dataset': 'foursquare'}}] AS sources
        ) TO '{pq_2026.as_posix()}' (FORMAT PARQUET)
        """
    )
    con2.close()
    ov26 = query_overture_places_parquet(
        parquet_glob=str(pq_2026),
        bbox=(-110.0, 38.0, -109.0, 39.0),
        min_confidence=0.5,
    )
    assert len(ov26) == 2
    by_id26 = {r["poi_id"]: r for r in ov26}
    assert by_id26["ov:ov-2026-1"]["category"] == "trailhead"
    assert by_id26["ov:ov-2026-1"]["license_class"] == "cdla_permissive_2_0"
    assert by_id26["ov:ov-2026-2"]["category"] == "fuel"
    assert by_id26["ov:ov-2026-2"]["license_class"] == "apache_2_0"

    # 2. RIDB CSV ZIP parser
    ridb_zip = tmp_path / "RIDBFullExport_V1_CSV.zip"
    with zipfile.ZipFile(ridb_zip, "w") as zf:
        zf.writestr(
            "Facilities_API_v1.csv",
            "FacilityID,FacilityName,FacilityTypeDescription,FacilityLatitude,FacilityLongitude\n"
            "232447,Devils Garden Campground,Campground,38.7828,-109.5950\n"
            "999999,Outside Camp,Campground,45.0000,-70.0000\n",
        )
        zf.writestr(
            "PermitEntrances_API_v1.csv",
            "PermitEntranceID,Name,Latitude,Longitude\n"
            "501,Fiery Furnace Trailhead,38.7455,-109.5665\n",
        )
    ridb_recs = parse_ridb_csv_zip(ridb_zip, bbox=(-110.0, 38.0, -109.0, 39.0))
    assert len(ridb_recs) == 2
    assert {r["category"] for r in ridb_recs} >= {"campground", "trailhead"}

    # 2b. USFS/NPS/USACE GeoJSON rec sites
    fed_fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-109.55, 38.58]},
                "properties": {"RECAREA_NAME": "Moab Ranger Station", "SITE_TYPE": "Ranger Station"},
            }
        ],
    }
    fed_recs = parse_fedrec_geojson(fed_fc, source_dataset="usfs_rec", bbox=(-110.0, 38.0, -109.0, 39.0))
    assert len(fed_recs) == 1 and fed_recs[0]["source_dataset"] == "usfs_rec"

    # 3. USGS GNIS Domestic Names pipe-delimited text + CGNDB CSV
    gnis_txt = (
        "feature_id|feature_name|feature_class|state_name|state_numeric|county_name|county_numeric|"
        "map_name|date_created|date_edited|bgn_type|bgn_authority|bgn_date|prim_lat_dms|prim_long_dms|"
        "prim_lat_dec|prim_long_dec|source_lat_dms|source_long_dms|source_lat_dec|source_long_dec|elev_in_m\n"
        "1441001|Mount Peale|Summit|Utah|49|San Juan|037|Mount Peale|1979-12-31|||||||38.4386|-109.2293|||||3877\n"
        "1441002|Castleton Spring|Spring|Utah|49|Grand|019|Castle Valley|1979-12-31|||||||38.6300|-109.3800|||||1600\n"
    )
    gnis_recs = parse_gnis_domestic_text(gnis_txt, bbox=(-110.0, 38.0, -109.0, 39.0))
    assert len(gnis_recs) == 2
    assert any(r["category"] == "peak" and r["elev_m"] == 3877.0 for r in gnis_recs)
    assert any(r["category"] == "water" for r in gnis_recs)

    cgndb_recs = parse_cgndb_csv(
        "CGNDB Key,Geographical Name,Generic Term,Latitude,Longitude\n"
        "CA001,Mount Robson,Mountain,53.1106,-119.1564\n"
    )
    assert len(cgndb_recs) == 1 and cgndb_recs[0]["license_class"] == "ogl_canada"

    # 4. Emergency & Aviation: USGS NSD, FAA NASR, OurAirports, NREL AFDC
    nsd_recs = parse_usgs_nsd_records(
        [{"OBJECTID": 10, "NAME": "Grand County EMS", "FCODE": 74026, "lat": 38.57, "lon": -109.55}]
    )
    assert len(nsd_recs) == 1 and nsd_recs[0]["source_dataset"] == "usgs_nsd"

    nasr_recs = parse_faa_nasr_apt_csv(
        "ARPT_ID,SITE_TYPE_CODE,ARPT_NAME,LAT_DECIMAL,LONG_DECIMAL,ELEV\n"
        "CNY,A,CANYONLANDS REGIONAL,38.755,-109.7548,4557\n"
        "UT42,H,MOAB HOSPITAL HELIPAD,38.567,-109.548,4020\n"
    )
    assert len(nasr_recs) == 2
    assert any(r["subcategory"] == "helipad" for r in nasr_recs)

    oa_recs = parse_ourairports_csv(
        "ident,type,name,latitude_deg,longitude_deg,elevation_ft\n"
        "KCNY,medium_airport,Canyonlands Field,38.755,-109.7548,4557\n"
    )
    assert len(oa_recs) == 1 and oa_recs[0]["source_dataset"] == "ourairports"

    afdc_recs = parse_nrel_afdc_records(
        [{"id": 77, "station_name": "Moab Supercharger", "fuel_type_code": "ELEC", "latitude": 38.57, "longitude": -109.55}]
    )
    assert len(afdc_recs) == 1 and afdc_recs[0]["source_dataset"] == "nrel_afdc"

    # 5. OSM backcountry POIs from geojsonseq
    seq_text = (
        '\x1e{"type":"Feature","id":"node/10","geometry":{"type":"Point","coordinates":[-109.52,38.58]},'
        '"properties":{"natural":"spring","name":"Canyon Spring"}}\n'
        '\x1e{"type":"Feature","id":"node/11","geometry":{"type":"Point","coordinates":[-109.53,38.59]},'
        '"properties":{"tourism":"camp_site","name":"Willow Flat"}}\n'
    )
    osm_recs = extract_osm_pois_from_geojsonseq(seq_text)
    assert len(osm_recs) == 2
    assert all(r["license_class"] == "odbl_1_0" for r in osm_recs)


def test_up22_pois_sqlite_100k_query_latency_under_5ms(tmp_path: Path) -> None:
    """UP-22: 100,000-row pois.sqlite R*Tree viewport + FTS5 search queries MUST complete in < 5 ms."""
    records: list[dict[str, Any]] = []
    for i in range(100_000):
        lat = 35.0 + (i % 500) * 0.01
        lon = -115.0 + (i // 500) * 0.03
        records.append(
            {
                "schema": POI_RECORD_SCHEMA,
                "poi_id": f"gnis:{i}",
                "name": f"Summit Peak {i}" if i % 1000 != 42 else f"UniqueNeedleSpring {i}",
                "category": "peak" if i % 2 == 0 else "water",
                "subcategory": "summit",
                "lat": lat,
                "lon": lon,
                "elev_m": 2500.0,
                "source_dataset": "usgs_gnis",
                "license_class": "public_domain",
                "attribution": "USGS GNIS",
                "updated_at": "2026-12-21T00:00:00Z",
                "tags_json": "{}",
            }
        )

    db_path = tmp_path / "pois_100k.sqlite"
    info = build_pois_sqlite(db_path, records, pack_kind="core")
    assert info["poi_count"] == 100_000

    conn = sqlite3.connect(str(db_path))
    try:
        # Warm page cache with a throwaway pragma, then time R*Tree viewport query
        conn.execute("SELECT COUNT(*) FROM pois").fetchone()

        t0 = time.perf_counter()
        spatial_hits = conn.execute(
            """
            SELECT p.poi_id, p.name, p.lat, p.lon
            FROM pois_rtree r
            JOIN pois p ON p.rowid = r.rowid
            WHERE r.min_lon <= -114.80 AND r.max_lon >= -114.95
              AND r.min_lat <= 35.20 AND r.max_lat >= 35.05
            LIMIT 200
            """
        ).fetchall()
        spatial_ms = (time.perf_counter() - t0) * 1000.0
        assert len(spatial_hits) > 0
        assert spatial_ms < 5.0, f"100k R*Tree query took {spatial_ms:.2f} ms (>= 5 ms)"

        t1 = time.perf_counter()
        fts_hits = conn.execute(
            """
            SELECT p.poi_id, p.name
            FROM pois_fts f
            JOIN pois p ON p.rowid = f.rowid
            WHERE pois_fts MATCH 'UniqueNeedleSpring'
            LIMIT 20
            """
        ).fetchall()
        fts_ms = (time.perf_counter() - t1) * 1000.0
        assert len(fts_hits) > 0
        assert fts_ms < 5.0, f"100k FTS5 query took {fts_ms:.2f} ms (>= 5 ms)"
    finally:
        conn.close()


def test_up23_poidelta_ed25519_sign_apply_and_sanity_gate(tmp_path: Path) -> None:
    """UP-23: .poidelta.json.gz Ed25519 sign/verify/apply parity + >15% drop sanity gate abort."""
    seed, pubkey = generate_ed25519_keypair(b"\x11" * 32)
    v1 = _sample_core_pois()
    v2 = [
        *v1[:-1],
        normalize_poi_record(
            poi_id="nasr:CNY",
            name="Canyonlands Regional Airport (Updated)",
            category="aviation",
            subcategory="airport",
            lat=38.7550,
            lon=-109.7548,
            elev_m=1390.0,
            source_dataset="faa_nasr",
            license_class="public_domain",
            attribution="FAA NASR",
        ),
        normalize_poi_record(
            poi_id="nrel:901",
            name="Moab Fast Charger",
            category="fuel",
            subcategory="ev_charger",
            lat=38.5730,
            lon=-109.5510,
            source_dataset="nrel_afdc",
            license_class="public_domain",
            attribution="NREL AFDC",
        ),
    ]

    db_path = tmp_path / "pois.sqlite"
    build_pois_sqlite(db_path, v1, pack_kind="core", base_version="2026-11", sequence=1)

    delta_path = tmp_path / "pois_delta_202612.poidelta.json.gz"
    d_info = compute_poi_delta(
        v1,
        v2,
        pack_kind="core",
        base_version="2026-11",
        target_version="2026-12",
        sequence=2,
        signing_seed=seed,
        out_delta_path=delta_path,
    )
    assert d_info["upserts"] == 2
    assert d_info["deletes"] == 0
    assert delta_path.is_file()

    # Wrong key MUST abort without modifying DB
    _, bad_pub = generate_ed25519_keypair(b"\x22" * 32)
    with pytest.raises(ValueError, match="Ed25519"):
        apply_poi_delta_to_sqlite(db_path, delta_path.read_bytes(), bad_pub)

    # Correct key applies cleanly
    applied = apply_poi_delta_to_sqlite(db_path, delta_path.read_bytes(), pubkey)
    assert applied["applied"] is True
    assert applied["sequence"] == 2

    conn = sqlite3.connect(str(db_path))
    row = conn.execute("SELECT name FROM pois WHERE poi_id = 'nasr:CNY'").fetchone()
    count = conn.execute("SELECT COUNT(*) FROM pois").fetchone()[0]
    conn.close()
    assert row is not None and "Updated" in row[0]
    assert count == len(v2)

    # Sanity gate MUST abort on >15% drop or >200% surge
    with pytest.raises(ValueError, match="dropped"):
        check_poi_sanity_gates(v1[:3], pack_kind="core", prev_manifest={"poi_count": 5})
    with pytest.raises(ValueError, match="surged"):
        check_poi_sanity_gates(
            [
                normalize_poi_record(
                    poi_id=f"gnis:s{i}",
                    name=f"Peak {i}",
                    category="peak",
                    lat=38.5,
                    lon=-109.5,
                    source_dataset="usgs_gnis",
                    license_class="public_domain",
                )
                for i in range(16)
            ],
            pack_kind="core",
            prev_manifest={"poi_count": 4},
        )


def test_up24_build_pois_zim_and_cli_roundtrip(tmp_path: Path) -> None:
    """UP-24: Pack --data-only nosignal_pois_{core,osm}.zim + .zim.idx + sharded search + CLI."""
    core_zim = tmp_path / "nosignal_pois_core_us-ut-moab_2026-12.zim"
    res = build_pois_zim(
        "us-ut-moab",
        _sample_core_pois(),
        pack_kind="core",
        zim_path=core_zim,
        emit_mvt=False,
        write_idx=True,
    )
    assert core_zim.is_file()
    assert Path(f"{core_zim}.idx").is_file()
    assert res["poi_count"] == 5

    arc = Archive(str(core_zim))
    assert arc.has_entry_by_path("map-config.json")
    assert arc.has_entry_by_path("data/pois.sqlite")
    assert arc.has_entry_by_path("search/manifest.json")
    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "nosignal.pois-config.v1"
    assert cfg["layerKind"] == "pois"
    assert cfg["packKind"] == "core"
    assert cfg["dataOnly"] is True

    # Also test CLI build-pois-zim & poi-batch
    in_json = tmp_path / "core_pois.json"
    in_json.write_text(json.dumps({"pois": _sample_core_pois()}), encoding="utf-8")
    runner = CliRunner()
    r_zim = runner.invoke(
        cli_main,
        [
            "build-pois-zim",
            "us-ut-moab",
            "--pois-json",
            str(in_json),
            "--pack-kind",
            "core",
            "--no-mvt",
            "-o",
            str(tmp_path / "cli_pois.zim"),
        ],
    )
    assert r_zim.exit_code == 0, r_zim.output
    assert json.loads(r_zim.output)["poi_count"] == 5

    r_batch = runner.invoke(
        cli_main,
        [
            "poi-batch",
            "--pois-json",
            str(in_json),
            "--pack-kind",
            "core",
            "-o",
            str(tmp_path / "cli_poi_batch"),
        ],
    )
    assert r_batch.exit_code == 0, r_batch.output
    assert (tmp_path / "cli_poi_batch" / "pois.sqlite").is_file()


def test_stage1a_live_gov_file_quirks_gnis_bom_nsd_gpkg_and_nasr_nested_zip(tmp_path: Path) -> None:
    """Stage 1A regression: GNIS UTF-8 BOM ZIP, USGS NSD Struct_Point GPKG (Shape col), and FAA NASR nested CSV_Data ZIP."""
    from terrazim.fetch.pois_emergency import parse_faa_nasr_zip, parse_usgs_nsd_gpkg
    from terrazim.fetch.pois_gazetteer import parse_gnis_national_zip

    # 1. GNIS ZIP with UTF-8 BOM prefix (`\ufefffeature_id|...`)
    gnis_zip = tmp_path / "DomesticNames_National_Text.zip"
    bom_txt = (
        "\ufefffeature_id|feature_name|feature_class|state_name|prim_lat_dec|prim_long_dec|elev_in_m\n"
        "1449001|Corona Arch|Arch|Utah|38.5798|-109.6200|1380\n"
    ).encode("utf-8")
    with zipfile.ZipFile(gnis_zip, "w") as zf:
        zf.writestr("DomesticNames_National.txt", bom_txt)
    gnis_bom_recs = parse_gnis_national_zip(gnis_zip, bbox=(-110.0, 38.0, -109.0, 39.0))
    assert len(gnis_bom_recs) == 1
    assert gnis_bom_recs[0]["poi_id"] == "gnis:1449001"
    assert gnis_bom_recs[0]["name"] == "Corona Arch"

    # 2. USGS NSD GPKG inside ZIP with layer='Struct_Point' & geometry column 'Shape'
    nsd_gpkg = tmp_path / "STRUCT_Utah_State_GPKG.gpkg"
    con = duckdb.connect()
    try:
        try:
            con.execute("LOAD spatial;")
        except Exception:
            con.execute("INSTALL spatial; LOAD spatial;")
        con.execute(
            f"""
            COPY (
                SELECT
                    'guid-ut-1' AS globalid,
                    'Moab Valley Fire Dept' AS name,
                    74034 AS fcode,
                    740 AS ftype,
                    'Fire Station / EMS Station' AS fcode_desc,
                    ST_Point(-109.5498, 38.5733) AS Shape
                UNION ALL
                SELECT
                    'guid-ut-out' AS globalid,
                    'Far North Station' AS name,
                    74034 AS fcode,
                    740 AS ftype,
                    'Fire Station / EMS Station' AS fcode_desc,
                    ST_Point(-111.89, 41.74) AS Shape
            ) TO '{nsd_gpkg.as_posix()}' (FORMAT GDAL, DRIVER 'GPKG', LAYER_NAME 'Struct_Point')
            """
        )
    finally:
        con.close()
    nsd_zip = tmp_path / "STRUCT_Utah_State_GPKG.zip"
    with zipfile.ZipFile(nsd_zip, "w") as zf:
        zf.write(nsd_gpkg, arcname=nsd_gpkg.name)

    nsd_recs = parse_usgs_nsd_gpkg(nsd_zip, bbox=(-110.0, 38.0, -109.0, 39.0))
    assert len(nsd_recs) == 1
    assert nsd_recs[0]["poi_id"] == "nsd:guid-ut-1"
    assert nsd_recs[0]["subcategory"] == "fire_station"

    # 3. FAA NASR 28-day bulk ZIP with nested `CSV_Data/26_Nov_2026_CSV.zip -> APT_BASE.csv`
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w") as inner_zf:
        inner_zf.writestr(
            "APT_BASE.csv",
            "\ufeffARPT_ID,SITE_TYPE_CODE,ARPT_NAME,LAT_DECIMAL,LONG_DECIMAL,ELEV\n"
            "CNY,A,CANYONLANDS REGIONAL,38.755,-109.7548,4557\n"
            "BOS,A,LOGAN INTL,42.3656,-71.0096,20\n",
        )
    nasr_zip = tmp_path / "28DaySubscription_Effective_2026-11-26.zip"
    with zipfile.ZipFile(nasr_zip, "w") as outer_zf:
        outer_zf.writestr("CSV_Data/26_Nov_2026_CSV.zip", inner_buf.getvalue())

    nasr_recs = parse_faa_nasr_zip(nasr_zip, bbox=(-110.0, 38.0, -109.0, 39.0))
    assert len(nasr_recs) == 1
    assert nasr_recs[0]["poi_id"] == "nasr:CNY"
