"""Unit tests for scripts/build_streetzim_state.py state-level StreetZIM builder."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
import sqlite3
import sys

from libzim.reader import Archive

# Import script module cleanly from scripts/
_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import build_streetzim_state as bss  # noqa: E402
from terrazim.zim.zim_index import read_tile_by_zim_index  # noqa: E402


def _create_synthetic_mbtiles(path: Path) -> dict[tuple[int, int, int], bytes]:
    """Create a synthetic Planetiler-style OpenMapTiles .mbtiles (TMS tile_row) with gzipped & raw .pbf."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
        conn.execute(
            "CREATE TABLE tiles ("
            "zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)"
        )
        vector_json = json.dumps(
            {
                "vector_layers": [
                    {"id": "water"},
                    {"id": "waterway"},
                    {"id": "transportation"},
                    {"id": "transportation_name"},
                    {"id": "building"},
                    {"id": "place"},
                ]
            }
        )
        conn.executemany(
            "INSERT INTO metadata (name, value) VALUES (?, ?)",
            [
                ("name", "OpenMapTiles Utah"),
                ("format", "pbf"),
                ("bounds", "-114.053,36.9979,-109.0411,42.0016"),
                ("minzoom", "8"),
                ("maxzoom", "14"),
                ("json", vector_json),
            ],
        )

        # Store tiles keyed by XYZ (z, x, y_xyz) while writing TMS y = (1<<z)-1-y_xyz into SQLite
        z8_gz = gzip.compress(b"MVT-UT-Z8-WATERWAY-TRANSPORTATION", mtime=0)
        z12_gz = gzip.compress(b"MVT-UT-Z12-ZION-CREEKS-ROADS", mtime=0)
        z14_raw = b"MVT-UT-Z14-UNCOMPRESSED-SOURCE-PBF"
        expected_xyz: dict[tuple[int, int, int], bytes] = {
            (8, 47, 99): z8_gz,
            (12, 762, 1590): z12_gz,
            # Identical payload to test deduplication redirect -> exact same uncompressed byte range
            (12, 762, 1591): z12_gz,
            # Uncompressed input tile should be auto-gzipped by packer
            (14, 3050, 6362): gzip.compress(z14_raw, compresslevel=6, mtime=0),
        }

        rows = [
            (8, 47, (1 << 8) - 1 - 99, z8_gz),
            (12, 762, (1 << 12) - 1 - 1590, z12_gz),
            (12, 762, (1 << 12) - 1 - 1591, z12_gz),
            (14, 3050, (1 << 14) - 1 - 6362, z14_raw),
        ]
        conn.executemany(
            "INSERT INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    return expected_xyz


def test_pack_mbtiles_to_streetzim_emits_sliceable_zim_idx_and_clean_license(tmp_path: Path) -> None:
    mbtiles = tmp_path / "utah-openmaptiles.mbtiles"
    expected_xyz = _create_synthetic_mbtiles(mbtiles)

    utah = bss.resolve_state_spec("utah")
    assert utah.abbr == "ut"
    assert bss.resolve_state_spec("UT") == utah

    out_zim = tmp_path / "nosignal_streets_us_ut_test.zim"
    summary = bss.pack_mbtiles_to_streetzim(
        mbtiles,
        out_zim,
        state=utah,
        version_tag="test",
        build_date="2026-12-25",
    )

    out_idx = tmp_path / "nosignal_streets_us_ut_test.zim.idx"
    assert out_zim.is_file()
    assert out_idx.is_file()
    assert summary["layer_kind"] == "streets"
    assert summary["range_sliceable"] is True
    assert summary["tile_count"] == 4
    assert summary["unique_blobs"] == 3
    assert summary["dedup_redirects"] == 1

    idx_data = json.loads(out_idx.read_text(encoding="utf-8"))
    assert idx_data["schema"] == "terrazim.zim-idx.v1"
    assert idx_data["layer_kind"] == "streets"
    assert idx_data["range_sliceable"] is True
    assert idx_data["compressed_tile_count"] == 0
    assert idx_data["tile_count"] == 4
    assert idx_data["bounds"] == [-114.053, 36.9979, -109.0411, 42.0016]
    assert "range_slicing_warning" not in idx_data

    # Every XYZ tile coordinate must read back exact gzipped .pbf bytes via raw file byte ranges
    streets_tier = idx_data["tiers"]["streets"]
    assert set(streets_tier.keys()) == {"8/47/99", "12/762/1590", "12/762/1591", "14/3050/6362"}
    for (z, x, y_xyz), expected_bytes in expected_xyz.items():
        sliced = read_tile_by_zim_index(out_zim, idx_data, "streets", z, x, y_xyz)
        assert sliced == expected_bytes
        assert sliced is not None and sliced[:2] == b"\x1f\x8b"
        # Confirm direct HTTP 206 byte range match
        off, length = streets_tier[f"{z}/{x}/{y_xyz}"]
        with out_zim.open("rb") as fh:
            fh.seek(off)
            assert fh.read(length) == expected_bytes

    # Verify deduplicated tiles share identical [offset, length]
    assert streets_tier["12/762/1590"] == streets_tier["12/762/1591"]

    # Verify openZIM metadata & map-config.json have ZERO non-commercial license taint
    arc = Archive(str(out_zim))
    license_str = arc.get_metadata("License").decode("utf-8")
    assert "ODbL 1.0" in license_str
    assert "CC-BY 4.0" in license_str
    assert "NC" not in license_str.upper()
    assert "NON-COMMERCIAL" not in license_str.upper()

    mc_raw = bytes(arc.get_entry_by_path("map-config.json").get_item().content).decode("utf-8")
    assert "BY-NC" not in mc_raw.upper()
    assert "NON-COMMERCIAL" not in mc_raw.upper()
    mc = json.loads(mc_raw)
    assert mc["schema"] == "openmaptiles"
    assert mc["layerKind"] == "streets"
    assert mc["project"] == "streetzim"
    assert mc["dataOnly"] is True
    assert mc["tileEncoding"] == "gzip"
    assert mc["bounds"] == [-114.053, 36.9979, -109.0411, 42.0016]
    assert "waterway" in mc["vectorLayers"]
    assert "transportation" in mc["vectorLayers"]


def test_cli_dry_run_and_all_51_us_states_catalog(tmp_path: Path, capsys: object) -> None:
    assert len(bss.US_STATES) == 51  # 50 US states + DC
    rc = bss.main(
        [
            "--state",
            "utah",
            "--output-dir",
            str(tmp_path / "out"),
            "--work-dir",
            str(tmp_path / "work"),
            "--version-tag",
            "2026-12",
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    plan = json.loads(captured.out)
    assert plan["dry_run"] is True
    assert plan["state"] == "utah"
    assert plan["abbr"] == "ut"
    assert plan["geofabrik_url"] == "https://download.geofabrik.de/north-america/us/utah-latest.osm.pbf"
    assert plan["output_zim"].endswith("nosignal_streets_us_ut_2026-12.zim")
    assert plan["output_idx"].endswith("nosignal_streets_us_ut_2026-12.zim.idx")
    assert "ghcr.io/onthegomap/planetiler:latest" in plan["planetiler_cmd"]
    assert "--maxzoom=14" in plan["planetiler_cmd"]
    assert "--bounds=-114.053,36.9979,-109.0411,42.0016" in plan["planetiler_cmd"]


def test_planetiler_docker_command_clips_alaska_and_hawaii_non_wrapping_bounds(tmp_path: Path) -> None:
    # Verify all 51 US states have valid non-wrapping geographic bounds (no antimeridian wrap).
    for st in bss.US_STATES:
        w, s, e, n = st.bounds
        assert -180.0 < w < e < 180.0, f"bad lon bounds for {st.slug}: {st.bounds}"
        assert -90.0 < s < n < 90.0, f"bad lat bounds for {st.slug}: {st.bounds}"
        assert (e - w) < 60.0, f"suspiciously wide lon span for {st.slug}: {st.bounds}"

    alaska = bss.resolve_state_spec("alaska")
    assert alaska.bounds == (-179.1489, 51.2142, -129.9795, 71.3651)
    ak_cmd = bss.build_planetiler_docker_command(
        work_dir=tmp_path,
        pbf_filename="alaska-latest.osm.pbf",
        mbtiles_filename="alaska-openmaptiles.mbtiles",
        bounds=alaska.bounds,
        max_zoom=14,
    )
    assert "--bounds=-179.1489,51.2142,-129.9795,71.3651" in ak_cmd

    ak_plan = bss.build_state_streetzim(
        alaska,
        output_dir=tmp_path / "out",
        work_dir=tmp_path / "work",
        version_tag="2026-12",
        dry_run=True,
    )
    assert "--bounds=-179.1489,51.2142,-129.9795,71.3651" in ak_plan["planetiler_cmd"]

    hawaii = bss.resolve_state_spec("hi")
    assert hawaii.bounds == (-160.2471, 18.9104, -154.8068, 22.2356)
    hi_cmd = bss.build_planetiler_docker_command(
        work_dir=tmp_path,
        pbf_filename="hawaii-latest.osm.pbf",
        mbtiles_filename="hawaii-openmaptiles.mbtiles",
        bounds=hawaii.bounds,
    )
    assert "--bounds=-160.2471,18.9104,-154.8068,22.2356" in hi_cmd

    # Defense-in-depth: _parse_mbtiles_bounds rejects >180-deg wrapped bounds and falls back cleanly.
    assert bss._parse_mbtiles_bounds({"bounds": "-179.9,51.2,179.9,71.4"}, alaska.bounds) == [
        -179.1489,
        51.2142,
        -129.9795,
        71.3651,
    ]


def test_streetzim_sanity_guard_warns_on_tile_and_idx_bloat_and_enforces_optional_cap(
    tmp_path: Path,
    capsys: object,
) -> None:
    import pytest

    texas = bss.resolve_state_spec("tx")
    alaska = bss.resolve_state_spec("ak")

    # Large healthy state (e.g. TX ~350k tiles, ~8 MiB idx) emits zero warnings.
    ok_warnings = bss.check_streetzim_sanity(
        350_000,
        8 * 1024 * 1024,
        state=texas,
    )
    assert ok_warnings == []

    # Antimeridian-wrapped Alaska (23.77M tiles, 659 MiB idx) emits loud warnings on stderr.
    bad_warnings = bss.check_streetzim_sanity(
        23_770_000,
        659 * 1024 * 1024,
        state=alaska,
    )
    assert len(bad_warnings) == 2
    assert "23,770,000" in bad_warnings[0]
    assert "--bounds=-179.1489,51.2142,-129.9795,71.3651" in bad_warnings[0]
    assert "659.0 MiB" in bad_warnings[1]
    err_out = capsys.readouterr().err  # type: ignore[attr-defined]
    assert "SANITY WARNING [ak]" in err_out

    # Optional hard fail-safe raises RuntimeError when idx_size_bytes exceeds max_idx_bytes.
    with pytest.raises(RuntimeError, match="--max-idx-mb"):
        bss.check_streetzim_sanity(
            23_770_000,
            659 * 1024 * 1024,
            state=alaska,
            max_idx_bytes=32 * 1024 * 1024,
        )

    # End-to-end pack_mbtiles_to_streetzim surfaces sanity_warnings when thresholds are exceeded.
    mbtiles = tmp_path / "ak-test.mbtiles"
    _create_synthetic_mbtiles(mbtiles)
    summary = bss.pack_mbtiles_to_streetzim(
        mbtiles,
        tmp_path / "nosignal_streets_us_ak_test.zim",
        state=alaska,
        version_tag="test",
        warn_tile_count=2,
        warn_idx_bytes=10,
    )
    assert len(summary["sanity_warnings"]) == 2


def test_geofabrik_polygon_support_and_antimeridian_ring_sanitization(
    tmp_path: Path,
    capsys: object,
) -> None:
    alaska = bss.resolve_state_spec("alaska")
    assert bss.geofabrik_poly_url(alaska) == "https://download.geofabrik.de/north-america/us/alaska.poly"

    # Multi-ring Osmosis .poly matching Geofabrik alaska.poly (Ring 1 western + Ring 2 eastern antimeridian)
    raw_poly = (
        "none\n"
        "1\n"
        "   -1.335648E+02   5.342951E+01\n"
        "   -1.800000E+02   4.980890E+01\n"
        "   -1.409715E+02   7.298845E+01\n"
        "   -1.335648E+02   5.342951E+01\n"
        "END\n"
        "2\n"
        "   1.800000E+02   5.419459E+01\n"
        "   1.717602E+02   5.113801E+01\n"
        "   1.800000E+02   5.419459E+01\n"
        "END\n"
        "END\n"
    )
    sanitized = bss.sanitize_osm_poly_for_bounds(raw_poly, alaska.bounds)
    assert "-1.409715E+02" in sanitized
    assert "1.717602E+02" not in sanitized
    assert sanitized.endswith("END\nEND\n")

    # 1. Polygon inside work_dir uses existing /data mount
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    in_work_poly = work_dir / "alaska.poly"
    in_work_poly.write_text(sanitized, encoding="utf-8")
    cmd_in = bss.build_planetiler_docker_command(
        work_dir=work_dir,
        pbf_filename="alaska-latest.osm.pbf",
        mbtiles_filename="alaska-openmaptiles.mbtiles",
        bounds=alaska.bounds,
        polygon_path=in_work_poly,
    )
    assert "--bounds=-179.1489,51.2142,-129.9795,71.3651" in cmd_in
    assert "--polygon=/data/alaska.poly" in cmd_in

    # 2. External polygon outside work_dir adds read-only bind mount
    ext_poly = tmp_path / "custom_ak.poly"
    ext_poly.write_text(sanitized, encoding="utf-8")
    cmd_ext = bss.build_planetiler_docker_command(
        work_dir=work_dir,
        pbf_filename="alaska-latest.osm.pbf",
        mbtiles_filename="alaska-openmaptiles.mbtiles",
        bounds=alaska.bounds,
        polygon_path=ext_poly,
    )
    assert f"{ext_poly.resolve()}:/data/custom_ak.poly:ro" in cmd_ext
    assert "--polygon=/data/custom_ak.poly" in cmd_ext
    assert "--bounds=-179.1489,51.2142,-129.9795,71.3651" in cmd_ext

    # 3. CLI --fetch-polygon --skip-filled-tiles --dry-run emits polygon_url, polygon_path, --bounds, --polygon, and --skip-filled-tiles
    rc = bss.main(
        [
            "--state",
            "alaska",
            "--output-dir",
            str(tmp_path / "out"),
            "--work-dir",
            str(work_dir),
            "--version-tag",
            "2026-12",
            "--fetch-polygon",
            "--skip-filled-tiles",
            "--dry-run",
        ]
    )
    assert rc == 0
    plan = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert plan["polygon_url"] == "https://download.geofabrik.de/north-america/us/alaska.poly"
    assert plan["polygon_path"].endswith("alaska.poly")
    assert "--bounds=-179.1489,51.2142,-129.9795,71.3651" in plan["planetiler_cmd"]
    assert "--polygon=/data/alaska.poly" in plan["planetiler_cmd"]
    assert "--skip-filled-tiles" in plan["planetiler_cmd"]
