"""Offline black-box acceptance tests for HamZIM feed parsers, ZIM builders, RF clutter, and SQLite delta pipeline."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
import sqlite3
import time

from click.testing import CliRunner
import libzim.reader
import numpy as np
import pytest

from terrazim.cli import main as cli_main
from terrazim.fetch.ham_batch import (
    apply_ham_delta_to_sqlite,
    build_ham_sqlite,
    check_batch_sanity_gates,
    compute_ham_delta,
    generate_ed25519_keypair,
    run_ham_batch,
)
from terrazim.fetch.ham_feeds import (
    build_geomagnetic_auroral_contours,
    parse_acma_nz_rsm_records,
    parse_ad1c_cty_dat,
    parse_allstar_nodes,
    parse_aredn_nodes,
    parse_arlhs_lighthouses,
    parse_brandmeister_repeaters,
    parse_celestrak_tle_text,
    parse_faa_ddof_csv,
    parse_fcc_asr_records,
    parse_fcc_broadcast_rfi,
    parse_fcc_uls_lines,
    parse_hearham_records,
    parse_hifld_facilities,
    parse_ised_canada_delim,
    parse_meshcore_repeaters,
    parse_meshtastic_mqtt_nodes,
    parse_noaa_nwr_records,
    parse_osm_repeaters,
    parse_pota_parks_csv,
    parse_radiofax_navtex,
    parse_sota_summits_csv,
    parse_winlink_gateways,
    parse_wwff_csv,
    validate_ham_source,
)
from terrazim.mesh.inventory import _infer_project
from terrazim.zim.ham_pack import (
    build_ham_callsigns_zim,
    build_ham_live_zim,
    build_ham_static_zim,
    build_rf_clutter_zim,
    pack_ham_ui_zim,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIR = REPO_ROOT / "viewer"
VIEWER_DIST_DIR = VIEWER_DIR / "dist"
VIEWER_DIST_HAM_DIR = VIEWER_DIR / "dist-ham"
HAM_PROFILE_PATH = VIEWER_DIR / "src" / "ui_profiles" / "ham_field.json"


def _sample_stations() -> list[dict]:
    hearham = parse_hearham_records(
        [
            {
                "id": "101",
                "callsign": "W6YOS",
                "name": "Half Dome 2m",
                "latitude": 37.7459,
                "longitude": -119.5332,
                "frequency": 146880000,
                "offset": -600000,
                "encode": 103.5,
                "mode": "FM",
            }
        ]
    )
    winlink = parse_winlink_gateways(
        [
            {
                "Callsign": "K6MAR-10",
                "Latitude": 37.7279,
                "Longitude": -119.5728,
                "Frequency": 145050000,
                "Mode": "VARA FM",
                "GridSquare": "CM87fr",
            }
        ]
    )
    mesh = parse_meshtastic_mqtt_nodes(
        [
            {
                "id": "!a1b2c3d4",
                "short_name": "ELCP",
                "long_name": "El Cap Router",
                "role": "ROUTER",
                "ok_to_mqtt": True,
                "lat": 37.7341,
                "lon": -119.6377,
                "precision_bits": 13,
            }
        ]
    )
    return hearham + winlink + mesh


def _sample_callsigns() -> list[dict]:
    uls = parse_fcc_uls_lines(
        [
            "HD|1001|||W1AW|A|",
            "HD|1002|||K6TEST|A|",
            "HD|1003|||N7EXP|E|",
        ],
        [
            "EN|1001||||||ARRL HQ|||||||||NEWINGTON|CT|06111",
            "EN|1002|||||||Sierra|Operator||||||||YOSEMITE|CA|95389",
        ],
        [
            "AM|1001||||E|",
            "AM|1002||||G|",
        ],
    )
    ised = parse_ised_canada_delim(
        "callsign;first_name;surname;qual_a;city;prov_cd;postal_code\n"
        "VE7TEST;Alex;North;A;Squamish;BC;V8B\n"
    )
    return uls + ised


def test_open_data_allowlist_meshtastic_privacy_and_pota_polygon_crosslink() -> None:
    # Proprietary sources must be rejected unconditionally
    for bad in ("repeaterbook", "repeaterbook_api", "radioid", "radioid_bulk"):
        with pytest.raises(ValueError):
            validate_ham_source(bad)
    with pytest.raises(ValueError):
        validate_ham_source("hearham", "https://example.org/repeaterbook_export.json")

    # Meshtastic MQTT filter: fixed infrastructure + ok_to_mqtt=True only
    mesh = parse_meshtastic_mqtt_nodes(
        [
            {
                "id": "keep-rtr",
                "short_name": "RTR1",
                "role": "ROUTER",
                "ok_to_mqtt": True,
                "lat": 37.7,
                "lon": -119.5,
                "precision_bits": 12,
            },
            {
                "id": "keep-base",
                "short_name": "BASE1",
                "role": "CLIENT_BASE",
                "ok_to_mqtt": True,
                "lat": 37.71,
                "lon": -119.51,
                "precision_bits": 14,
            },
            {
                "id": "drop-moving-client",
                "short_name": "MOB1",
                "role": "CLIENT",
                "ok_to_mqtt": True,
                "lat": 37.72,
                "lon": -119.52,
            },
            {
                "id": "drop-no-mqtt",
                "short_name": "NO1",
                "role": "REPEATER",
                "ok_to_mqtt": False,
                "lat": 37.73,
                "lon": -119.53,
            },
        ]
    )
    assert [m["id"] for m in mesh] == ["mt:keep-rtr", "mt:keep-base"]
    meta0 = json.loads(mesh[0]["meta_json"])
    assert meta0["precision_bits"] == 12
    assert meta0["uncertainty_radius_m"] > 100.0

    # POTA public-land polygon cross-link vs Point-Only fallback
    public_lands = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"parcel_id": "NPS-YOSE-01"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[-119.7, 37.6], [-119.4, 37.6], [-119.4, 37.9], [-119.7, 37.9], [-119.7, 37.6]]],
                },
            }
        ],
    }
    pota_csv = (
        "reference,name,latitude,longitude\n"
        "US-0077,Yosemite National Park,37.74,-119.55\n"
        "US-9999,Unverified Private Pin,39.00,-105.00\n"
    )
    parks = parse_pota_parks_csv(pota_csv, public_lands_fc=public_lands)
    assert len(parks) == 2
    assert parks[0]["point_only"] is False
    assert json.loads(parks[0]["meta_json"])["boundary_id"] == "NPS-YOSE-01"
    assert parks[1]["point_only"] is True
    assert "Point-Only" in json.loads(parks[1]["meta_json"])["badge"]

    # Additional open feed adapters normalize cleanly
    assert len(parse_osm_repeaters({"type": "FeatureCollection", "features": [{"type": "Feature", "id": 5, "geometry": {"type": "Point", "coordinates": [-119.5, 37.7]}, "properties": {"callsign": "K6OSM"}}]})) == 1
    assert len(parse_allstar_nodes([{"node": "12345", "lat": 37.7, "lon": -119.5, "callsign": "W6ASL"}])) == 1
    assert len(parse_brandmeister_repeaters([{"id": "310601", "lat": 37.7, "lng": -119.5, "callsign": "K6DMR", "tx": 442.5}])) == 1
    assert len(parse_aredn_nodes([{"node": "K6ARD-HAP", "lat": 37.7, "lon": -119.5, "band": "5G"}])) == 1
    assert len(parse_meshcore_repeaters([{"id": "mc1", "name": "RIDGE-MC", "role": "REPEATER", "lat": 37.7, "lon": -119.5}])) == 1
    assert len(parse_sota_summits_csv("SummitCode,SummitName,AltM,Latitude,Longitude,Points,AssociationName\nW6/SN-001,Half Dome,2694,37.7459,-119.5332,10,W6\n")) == 1
    assert len(parse_wwff_csv("reference,name,latitude,longitude\nKFF-0077,Yosemite,37.74,-119.55\n")) == 1
    assert len(parse_arlhs_lighthouses([{"arlhs": "USA-001", "name": "Point Bonita", "lat": 37.81, "lon": -122.53}])) == 1
    assert len(parse_hifld_facilities([{"id": "eoc1", "name": "County EOC", "lat": 37.5, "lon": -119.9}])) == 1
    assert len(parse_faa_ddof_csv("oas,obstacle_type,agl_ft,amsl_m,lat,lon\n06-001,TOWER,320,1400,37.7,-119.6\n06-002,POLE,80,1200,37.7,-119.6\n")) == 1
    assert len(parse_fcc_asr_records([{"registration": "1045555", "lat": 37.7, "lon": -119.6, "elev_m": 1200}])) == 1
    assert len(parse_fcc_broadcast_rfi([{"callsign": "KQED", "lat": 37.75, "lon": -122.45, "freq_mhz": 88.5, "erp_kw": 110}])) == 1
    assert len(parse_noaa_nwr_records([{"callsign": "WXM86", "site": "Mt Bullion", "lat": 37.5, "lon": -120.0}])) == 1
    assert len(parse_radiofax_navtex([{"callsign": "NMC", "station": "Pt Reyes", "lat": 38.0, "lon": -122.9, "freq_mhz": 8.682}])) == 1
    assert len(parse_acma_nz_rsm_records([{"callsign": "VK2XYZ", "name": "Sydney Club"}], country="AU")) == 1
    cty = parse_ad1c_cty_dat("United States:            05:  08:  NA:   37.53:    97.00:     5.0:  K:\n    K,W,N,A;\n")
    assert cty[0]["primary_prefix"] == "K" and cty[0]["lon"] == pytest.approx(-97.0)
    assert len(build_geomagnetic_auroral_contours()["features"]) == 2


def test_ham_zim_builders_callsign_latency_clutter_and_ui_budget(tmp_path: Path) -> None:
    stations = _sample_stations()
    callsigns = _sample_callsigns()
    sats, tps = parse_celestrak_tle_text(
        "ISS (ZARYA)\n"
        "1 25544U 98067A   26352.50000000  .00016717  00000-0  10270-3 0  9995\n"
        "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537\n",
        [{"norad_cat_id": 25544, "description": "APRS", "uplink_low": 145825000, "downlink_low": 145825000, "mode": "APRS"}],
    )

    # Disallowed source fails ZIM build
    with pytest.raises(ValueError):
        build_ham_live_zim("bad", [{"id": "bad1", "kind": "repeater", "name": "X", "lat": 37.0, "lon": -119.0, "source": "repeaterbook"}], zim_path=tmp_path / "bad.zim")

    # 1. ham_live_<region>.zim + .zim.idx
    live_zim = tmp_path / "ham_live_na.zim"
    live_res = build_ham_live_zim("na", stations, satellites=sats, transponders=tps, zim_path=live_zim)
    assert live_res["data_only"] is True
    assert live_res["pmtiles_emitted"] is False
    assert Path(live_res["idx_path"]).is_file()
    arch_live = libzim.reader.Archive(live_zim)
    assert arch_live.check() is True
    live_cfg = json.loads(bytes(arch_live.get_entry_by_path("map-config.json").get_item().content))
    assert live_cfg["schema"] == "openmapzim.ham-config.v1"
    assert live_cfg["layerKind"] == "ham"
    sat_doc = json.loads(bytes(arch_live.get_entry_by_path("satellites/amateur.json").get_item().content))
    assert len(sat_doc["satellites"]) == 1

    # 2. ham_callsigns_<region>.zim prefix shards (< 5 ms lookup, zero SQLite/WASM)
    call_zim = tmp_path / "ham_callsigns_na.zim"
    call_res = build_ham_callsigns_zim("na", callsigns, zim_path=call_zim)
    assert call_res["shard_count"] >= 3
    arch_call = libzim.reader.Archive(call_zim)
    assert arch_call.check() is True
    for i in range(arch_call.all_entry_count):
        p = arch_call.get_entry_by_id(i).path
        assert not p.endswith(".sqlite") and not p.endswith(".wasm")

    t0 = time.perf_counter()
    shard_item = arch_call.get_entry_by_path("uls/W/1A.json").get_item()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    shard_json = json.loads(bytes(shard_item.content))
    assert shard_json["records"][0]["callsign"] == "W1AW"
    assert elapsed_ms < 5.0, f"Pure-ZIM callsign shard lookup took {elapsed_ms:.2f} ms"

    # 3. ham_static_<region>.zim
    static_stations = parse_sota_summits_csv(
        "SummitCode,SummitName,AltM,Latitude,Longitude,Points,AssociationName\n"
        "W6/SN-001,Half Dome,2694,37.7459,-119.5332,10,W6\n"
    )
    static_zim = tmp_path / "ham_static_na.zim"
    build_ham_static_zim("na", static_stations, cty_entities=[], zim_path=static_zim)
    arch_static = libzim.reader.Archive(static_zim)
    assert arch_static.check() is True
    assert json.loads(bytes(arch_static.get_entry_by_path("static/ncdxf.json").get_item().content))["beacons"]

    # 4. Phase H5 rf_clutter_<region>.zim + .zim.idx
    clutter_arr = np.full((64, 64), 3, dtype=np.uint8)
    clutter_zim = tmp_path / "rf_clutter_na.zim"
    clutter_res = build_rf_clutter_zim("na", {(10, 171, 397): clutter_arr}, bounds=[-120.0, 37.0, -119.0, 38.0], zim_path=clutter_zim)
    assert clutter_res["layer_kind"] == "rf_clutter"
    assert clutter_res["idx_tile_count"] == 1
    arch_clutter = libzim.reader.Archive(clutter_zim)
    assert arch_clutter.check() is True
    clutter_cfg = json.loads(bytes(arch_clutter.get_entry_by_path("map-config.json").get_item().content))
    assert clutter_cfg["schema"] == "openmapzim.rf-clutter-config.v1"
    assert clutter_cfg["layerKind"] == "rf_clutter"

    # 5. Inventory classifier
    assert _infer_project("nosignal_ui_ham.zim") == "viewer"
    assert _infer_project("openmapzim_ui_ham_2026-12.zim") == "viewer"
    assert _infer_project("ham_live_na.zim") == "ham"
    assert _infer_project("ham_callsigns_na.zim") == "ham"
    assert _infer_project("ham_static_na.zim") == "ham"
    assert _infer_project("rf_cell_deadzones_us.zim") == "ham"
    assert _infer_project("rf_clutter_na.zim") == "rf_clutter"

    # 6. Core viewer/dist budget (< 1,500,000 B & < 1.5 MiB) + standalone HAM-UI .zim (< 2,000,000 B)
    assert VIEWER_DIST_DIR.is_dir(), "viewer/dist must be built"
    core_bytes = sum(p.stat().st_size for p in VIEWER_DIST_DIR.rglob("*") if p.is_file())
    assert core_bytes < 1_500_000, f"Core viewer/dist bloated to {core_bytes} bytes"
    assert core_bytes < 1_572_864

    assert VIEWER_DIST_HAM_DIR.is_dir(), "viewer/dist-ham must be built"
    ham_dist_bytes = sum(p.stat().st_size for p in VIEWER_DIST_HAM_DIR.rglob("*") if p.is_file())
    assert ham_dist_bytes < 2_000_000

    ui_zim_path = tmp_path / "nosignal_ui_ham.zim"
    ui_res = pack_ham_ui_zim(VIEWER_DIST_HAM_DIR, HAM_PROFILE_PATH, output_path=ui_zim_path, workers=2)
    assert ui_res["size_bytes"] < 2_000_000
    assert ui_zim_path.stat().st_size < 2_000_000
    arch_ui = libzim.reader.Archive(ui_zim_path)
    assert arch_ui.check() is True
    for i in range(arch_ui.all_entry_count):
        entry = arch_ui.get_entry_by_id(i)
        assert not entry.path.endswith(".pmtiles")
        if entry.path.endswith((".html", ".js", ".css", ".json")):
            txt = bytes(entry.get_item().content).decode("utf-8", errors="ignore")
            assert "cdn." not in txt and "fonts.googleapis.com" not in txt


def test_ham_batch_sanity_gates_ed25519_delta_parity_and_sqlite_latency(tmp_path: Path) -> None:
    base_stations = _sample_stations()
    base_calls = _sample_callsigns()

    # Expand dataset for meaningful > 15% drop / latency checks
    extra_stations = [
        {
            "id": f"st:syn:{i}",
            "kind": "repeater",
            "callsign": f"W6S{i:03d}",
            "name": f"Synth Repeater {i}",
            "lat": 37.5 + (i % 40) * 0.01,
            "lon": -119.8 + (i // 40) * 0.01,
            "elev_m": 1200.0 + i,
            "freq_mhz": 146.52,
            "mode": "FM",
            "source": "hearham",
            "meta_json": "{}",
            "updated_at": "2026-12-18T00:00:00Z",
        }
        for i in range(200)
    ]
    extra_calls = [
        {
            "callsign": f"K6Z{i:04d}",
            "country": "US",
            "name": f"Operator {i}",
            "license_class": "E",
            "city": "Bishop",
            "state": "CA",
            "zip": "93514",
            "grid4": "DM07",
            "status": "A",
            "source": "fcc_uls",
            "updated_at": "2026-12-18T00:00:00Z",
        }
        for i in range(500)
    ]
    day1_stations = base_stations + extra_stations
    day1_calls = base_calls + extra_calls

    seed, pubkey = generate_ed25519_keypair(b"\x11" * 32)
    batch_dir = tmp_path / "batch1"
    manifest1 = run_ham_batch(batch_dir, day1_stations, day1_calls, signing_seed=seed, version="2026-12-18", sequence=1)
    db_path = Path(manifest1["db_path"])
    assert db_path.is_file()

    # Insert local-only BYO records that MUST survive delta upgrades
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute(
            "INSERT INTO user_chirp_channels (channel_no, name, freq_mhz, mode, source, imported_at) VALUES (1, 'MY-HT-CH', 146.52, 'FM', 'local_byo', '2026-12-18T01:00:00Z')"
        )
        conn.execute(
            "INSERT INTO user_dmr_ids (radio_id, callsign, name, source, imported_at) VALUES (3109999, 'K6BYO', 'Local User', 'local_byo', '2026-12-18T01:00:00Z')"
        )
    conn.close()

    # Sanity gates: > 15% drop and > 200% surge must abort
    with pytest.raises(ValueError, match="dropped"):
        check_batch_sanity_gates(day1_stations[:10], day1_calls, prev_manifest=manifest1)
    with pytest.raises(ValueError, match="surged"):
        check_batch_sanity_gates(day1_stations * 4, day1_calls, prev_manifest=manifest1)
    with pytest.raises(ValueError, match="out-of-range"):
        check_batch_sanity_gates([dict(day1_stations[0], lat=123.0)], day1_calls)

    # Day 2 small churn -> signed .hamdelta.json.gz (< 50 KB)
    day2_stations = list(day1_stations[:-1]) + [dict(day1_stations[0], name="Updated Half Dome")]
    day2_calls = list(day1_calls[:-1]) + [dict(day1_calls[0], city="HARTFORD")]
    delta_res = compute_ham_delta(
        day1_stations,
        day2_stations,
        day1_calls,
        day2_calls,
        base_version="2026-12-18",
        target_version="2026-12-19",
        sequence=2,
        signing_seed=seed,
    )
    assert delta_res["gz_size"] < 50_000

    # Tampered .hamdelta.json.gz MUST fail signature check and leave SQLite unchanged
    tampered_doc = json.loads(gzip.decompress(delta_res["gz_bytes"]).decode("utf-8"))
    tampered_doc["ops"]["stations"]["delete"].append("rep:w6yose")
    tampered_gz = gzip.compress(json.dumps(tampered_doc).encode("utf-8"))
    with pytest.raises(ValueError):
        apply_ham_delta_to_sqlite(db_path, tampered_gz, pubkey)

    conn_chk = sqlite3.connect(str(db_path))
    assert conn_chk.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == len(day1_stations)
    conn_chk.close()

    # Valid delta applies cleanly, matches full rebuild row-for-row, and preserves BYO tables
    apply_ham_delta_to_sqlite(db_path, delta_res["gz_bytes"], pubkey)
    full_db = tmp_path / "full_day2.sqlite"
    build_ham_sqlite(full_db, day2_stations, day2_calls, base_version="2026-12-19", sequence=2)

    c_delta = sqlite3.connect(str(db_path))
    c_full = sqlite3.connect(str(full_db))
    assert (
        c_delta.execute("SELECT id, kind, callsign, name, lat, lon, source FROM stations ORDER BY id").fetchall()
        == c_full.execute("SELECT id, kind, callsign, name, lat, lon, source FROM stations ORDER BY id").fetchall()
    )
    assert (
        c_delta.execute("SELECT callsign, country, name, city, state FROM callsigns ORDER BY callsign").fetchall()
        == c_full.execute("SELECT callsign, country, name, city, state FROM callsigns ORDER BY callsign").fetchall()
    )
    assert c_delta.execute("SELECT name FROM user_chirp_channels").fetchall() == [("MY-HT-CH",)]
    assert c_delta.execute("SELECT radio_id FROM user_dmr_ids").fetchall() == [(3109999,)]

    # V12 indexed query latency (< 2 ms R*Tree bbox, < 5 ms FTS5 prefix)
    t_rt = time.perf_counter()
    rt_hits = c_delta.execute(
        "SELECT s.id FROM stations s JOIN stations_rtree r ON s.rowid = r.rowid "
        "WHERE r.min_lon >= -119.9 AND r.max_lon <= -119.5 AND r.min_lat >= 37.5 AND r.max_lat <= 37.8"
    ).fetchall()
    rt_ms = (time.perf_counter() - t_rt) * 1000.0
    assert rt_hits and rt_ms < 2.0, f"stations_rtree query took {rt_ms:.2f} ms"

    t_fts = time.perf_counter()
    fts_hits = c_delta.execute(
        "SELECT callsign, name FROM callsigns_fts WHERE callsigns_fts MATCH 'K6Z01*'"
    ).fetchall()
    fts_ms = (time.perf_counter() - t_fts) * 1000.0
    assert fts_hits and fts_ms < 5.0, f"callsigns_fts query took {fts_ms:.2f} ms"
    c_delta.close()
    c_full.close()


def test_ham_cli_subcommands_end_to_end(tmp_path: Path) -> None:
    stations_json = tmp_path / "stations.json"
    stations_json.write_text(json.dumps({"stations": _sample_stations()}), encoding="utf-8")
    calls_json = tmp_path / "callsigns.json"
    calls_json.write_text(json.dumps({"callsigns": _sample_callsigns()}), encoding="utf-8")
    clutter_json = tmp_path / "clutter.json"
    clutter_json.write_text(json.dumps({"tiles": {"10/171/397": [[3, 3], [2, 3]]}}), encoding="utf-8")

    runner = CliRunner()

    # Without --allow-noncommercial-or-tos, ToS feeds like hearham are blocked by default
    r_live_blocked = runner.invoke(cli_main, ["build-ham-live", "test-reg", "--stations-json", str(stations_json), "-o", str(tmp_path / "cli_live_blocked.zim")])
    assert r_live_blocked.exit_code != 0
    assert "allow-noncommercial-or-tos" in r_live_blocked.output

    r_live = runner.invoke(cli_main, ["build-ham-live", "test-reg", "--allow-noncommercial-or-tos", "--stations-json", str(stations_json), "-o", str(tmp_path / "cli_live.zim")])
    assert r_live.exit_code == 0, r_live.output

    r_calls = runner.invoke(cli_main, ["build-ham-callsigns", "test-reg", "--callsigns-json", str(calls_json), "-o", str(tmp_path / "cli_calls.zim")])
    assert r_calls.exit_code == 0, r_calls.output

    r_stat_blocked = runner.invoke(cli_main, ["build-ham-static", "test-reg", "--stations-json", str(stations_json), "-o", str(tmp_path / "cli_static_blocked.zim")])
    assert r_stat_blocked.exit_code != 0

    r_stat = runner.invoke(cli_main, ["build-ham-static", "test-reg", "--allow-noncommercial-or-tos", "--stations-json", str(stations_json), "-o", str(tmp_path / "cli_static.zim")])
    assert r_stat.exit_code == 0, r_stat.output

    r_clut = runner.invoke(cli_main, ["build-rf-clutter", "test-reg", "--clutter-json", str(clutter_json), "-o", str(tmp_path / "cli_clutter.zim")])
    assert r_clut.exit_code == 0, r_clut.output

    r_ui = runner.invoke(cli_main, ["pack-ham-ui", "--viewer-dir", str(VIEWER_DIST_HAM_DIR), "--profile", str(HAM_PROFILE_PATH), "-o", str(tmp_path / "cli_ui_ham.zim")])
    assert r_ui.exit_code == 0, r_ui.output
    assert (tmp_path / "cli_ui_ham.zim").stat().st_size < 2_000_000

    r_batch = runner.invoke(cli_main, ["ham-batch", "--stations-json", str(stations_json), "--callsigns-json", str(calls_json), "-o", str(tmp_path / "cli_batch")])
    assert r_batch.exit_code == 0, r_batch.output
    assert (tmp_path / "cli_batch" / "ham_db.sqlite").is_file()


def test_up19_hifld_open_migration_and_stale_archive_flag() -> None:
    """UP-19: HIFLD Open replaced with usgs_nsd, faa_nasr, eia_grid; legacy hifld_archive flagged stale."""
    from terrazim.fetch.ham_feeds import (
        ALLOWED_HAM_SOURCES,
        parse_eia_grid_facilities,
        parse_faa_nasr_facilities,
        parse_hifld_facilities,
        parse_usgs_nsd_emcomm,
    )

    for src in ("usgs_nsd", "faa_nasr", "eia_grid", "hifld_archive"):
        assert src in ALLOWED_HAM_SOURCES

    nsd = parse_usgs_nsd_emcomm(
        [{"OBJECTID": 1, "NAME": "Mercy Hospital", "FCODE": 74026, "lat": 35.3, "lon": -82.7}]
    )
    assert len(nsd) == 1 and nsd[0]["source"] == "usgs_nsd" and nsd[0]["kind"] == "emcomm_hospital"

    nasr = parse_faa_nasr_facilities(
        [{"ARPT_ID": "AVL", "SITE_TYPE_CODE": "A", "ARPT_NAME": "Asheville Regional", "LAT_DECIMAL": 35.43, "LONG_DECIMAL": -82.54}]
    )
    assert len(nasr) == 1 and nasr[0]["source"] == "faa_nasr" and nasr[0]["kind"] == "emcomm_helipad_airport"

    eia = parse_eia_grid_facilities(
        [{"id": "SUB-1", "name": "Pisgah 230kV Sub", "voltage_kv": 230, "lat": 35.31, "lon": -82.72}]
    )
    assert len(eia) == 1 and eia[0]["source"] == "eia_grid" and eia[0]["kind"] == "power_substation"

    legacy = parse_hifld_facilities(
        [{"id": "EOC-1", "name": "County EOC", "lat": 35.32, "lon": -82.73}],
        facility_kind="emcomm_eoc",
        archive_snapshot=True,
    )
    assert len(legacy) == 1
    assert legacy[0]["source"] == "hifld_archive"
    meta = json.loads(legacy[0]["meta_json"])
    assert meta["stale_snapshot"] is True
    assert meta["snapshot_year"] == 2025


def test_up20_ham_download_etag_caching_and_no_dead_hifld_urls(tmp_path: Path) -> None:
    """UP-20: ham_download caches with ETag/Last-Modified (304 Not Modified) and has zero dead DHS HIFLD Open URLs."""
    from terrazim.fetch.ham_download import HAM_FEED_URLS, download_cached_feed

    for url in HAM_FEED_URLS.values():
        assert "hifld-geoplatform.opendata.arcgis.com" not in url.lower()

    calls: list[dict[str, str]] = []

    class _Resp:
        def __init__(self, status_code: int, body: bytes, headers: dict[str, str]) -> None:
            self.status_code = status_code
            self._body = body
            self.headers = headers

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def iter_content(self, chunk_size: int = 65536):
            yield self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Session:
        def get(self, url: str, headers: dict[str, str] | None = None, stream: bool = True, timeout: int = 30):
            hdrs = dict(headers or {})
            calls.append(hdrs)
            if hdrs.get("If-None-Match") == '"etag-v1"':
                return _Resp(304, b"", {"ETag": '"etag-v1"'})
            return _Resp(200, b"sample-feed-payload", {"ETag": '"etag-v1"', "Last-Modified": "Mon, 21 Dec 2026 00:00:00 GMT"})

    sess = _Session()
    r1 = download_cached_feed("https://example.org/pota.csv", tmp_path / "cache", "pota.csv", session=sess)
    assert r1["status"] == "downloaded"
    assert Path(r1["path"]).read_bytes() == b"sample-feed-payload"

    r2 = download_cached_feed("https://example.org/pota.csv", tmp_path / "cache", "pota.csv", session=sess)
    assert r2["status"] == "not_modified"
    assert calls[1].get("If-None-Match") == '"etag-v1"'

    from terrazim.fetch.ham_download import fetch_ham_feed

    for gated in ("pota", "sota", "hearham", "ad1c_cty"):
        with pytest.raises(ValueError, match="allow-noncommercial-or-tos"):
            fetch_ham_feed(gated, tmp_path / "cache", session=sess)

    ok_optin = fetch_ham_feed(
        "pota",
        tmp_path / "cache_optin",
        session=sess,
        url_override="https://example.org/pota_optin.csv",
        allow_noncommercial_or_tos=True,
    )
    assert ok_optin["status"] == "downloaded"
    assert ok_optin["source_id"] == "pota"
