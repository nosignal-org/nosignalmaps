"""Adversarial & boundary regression tests for HamZIM builders, batch/delta pipeline, RF physics, geodesy, and HAM-UI."""

from __future__ import annotations

import base64
import gzip
import http.server
import json
from pathlib import Path
import socket
import socketserver
import sqlite3
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlparse

import libzim.reader
import numpy as np
from playwright.sync_api import Route, sync_playwright
import pytest

from terrazim.fetch.ham_batch import (
    apply_ham_delta_to_sqlite,
    build_ham_sqlite,
    check_batch_sanity_gates,
    compute_ham_delta,
    ed25519_sign,
    generate_ed25519_keypair,
    run_ham_batch,
)
from terrazim.fetch.ham_feeds import (
    parse_hearham_records,
    parse_meshtastic_mqtt_nodes,
    validate_ham_source,
)
from terrazim.zim.ham_pack import (
    _shard_path_for_callsign,
    build_ham_callsigns_zim,
    build_ham_live_zim,
    build_ham_static_zim,
    build_rf_clutter_zim,
    pack_ham_ui_zim,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIR = REPO_ROOT / "viewer"
VIEWER_DIST_HAM_DIR = VIEWER_DIR / "dist-ham"
HAM_PROFILE_PATH = VIEWER_DIR / "src" / "ui_profiles" / "ham_field.json"
HAM_TS_DIR = VIEWER_DIR / "src" / "tools" / "ham"


def _make_station(
    idx: int,
    *,
    lat: float = 37.74,
    lon: float = -119.55,
    source: str = "hearham",
    name: str | None = None,
) -> dict[str, Any]:
    return {
        "id": f"st:adv:{idx}",
        "kind": "repeater",
        "callsign": f"W6A{idx:03d}",
        "name": name or f"Adv Station {idx}",
        "lat": lat,
        "lon": lon,
        "elev_m": 1200.0 + idx,
        "freq_mhz": 146.52,
        "offset_mhz": -0.6,
        "tone_ctcss": 103.5,
        "mode": "FM",
        "source": source,
        "meta_json": "{}",
        "updated_at": "2026-12-18T00:00:00Z",
    }


def _make_callsign(idx: int, *, callsign: str | None = None, source: str = "fcc_uls", city: str = "Bishop") -> dict[str, Any]:
    return {
        "callsign": callsign or f"K6ADV{idx:04d}",
        "country": "US",
        "name": f"Operator {idx}",
        "license_class": "E",
        "city": city,
        "state": "CA",
        "zip": "93514",
        "grid4": "DM07",
        "status": "A",
        "source": source,
        "updated_at": "2026-12-18T00:00:00Z",
    }


def test_proprietary_source_rejection_variants_across_feeds_batch_and_zim(tmp_path: Path) -> None:
    bad_variants = [
        "repeaterbook",
        "RepeaterBook",
        "REPEATERBOOK",
        "repeaterbook.com",
        "RepeaterBook.com",
        "REPEATERBOOK_API",
        "repeaterbook_export",
        "radioid",
        "RadioID",
        "RADIOID",
        "radioid.net",
        "RadioID.net",
        "RADIOID_BULK",
    ]
    for bad in bad_variants:
        with pytest.raises(ValueError):
            validate_ham_source(bad)
        with pytest.raises(ValueError):
            validate_ham_source("hearham", f"https://{bad}/v1/export")
        with pytest.raises(ValueError):
            parse_hearham_records(
                [{"id": "x", "latitude": 37.7, "longitude": -119.5, "source": bad}]
            )
        with pytest.raises(ValueError):
            check_batch_sanity_gates([_make_station(0, source=bad)], [_make_callsign(0)])
        with pytest.raises(ValueError):
            check_batch_sanity_gates([_make_station(0)], [_make_callsign(0, source=bad)])
        with pytest.raises(ValueError):
            run_ham_batch(tmp_path / f"batch_{bad}", [_make_station(0, source=bad)], [_make_callsign(0)])
        with pytest.raises(ValueError):
            build_ham_live_zim("bad", [_make_station(0, source=bad)], zim_path=tmp_path / "bad_live.zim")
        with pytest.raises(ValueError):
            build_ham_static_zim("bad", [_make_station(0, source=bad)], zim_path=tmp_path / "bad_static.zim")
        with pytest.raises(ValueError):
            build_ham_callsigns_zim("bad", [_make_callsign(0, source=bad)], zim_path=tmp_path / "bad_calls.zim")
        with pytest.raises(ValueError):
            build_rf_clutter_zim(
                "bad",
                {(10, 10, 10): np.zeros((8, 8), dtype=np.uint8)},
                source_id=bad,
                zim_path=tmp_path / "bad_clutter.zim",
            )

    seed, _ = generate_ed25519_keypair(b"\x22" * 32)
    with pytest.raises(ValueError):
        compute_ham_delta(
            [],
            [_make_station(0)],
            [],
            [_make_callsign(0)],
            base_version="v1",
            target_version="v2",
            sequence=2,
            signing_seed=seed,
            sources=["RepeaterBook.com"],
        )
    with pytest.raises(ValueError):
        compute_ham_delta(
            [],
            [_make_station(0)],
            [],
            [_make_callsign(0, source="RadioID.net")],
            base_version="v1",
            target_version="v2",
            sequence=2,
            signing_seed=seed,
        )


def test_meshtastic_strict_boundary_filtering_and_coords() -> None:
    records = [
        # Dropped: ok_to_mqtt is False / missing / truthy non-bool on infrastructure roles
        {"id": "drop-rtr-false", "role": "ROUTER", "ok_to_mqtt": False, "lat": 37.7, "lon": -119.5},
        {"id": "drop-rtr-none", "role": "ROUTER", "ok_to_mqtt": None, "lat": 37.7, "lon": -119.5},
        {"id": "drop-rtr-missing", "role": "ROUTER", "lat": 37.7, "lon": -119.5},
        {"id": "drop-rtr-int", "role": "ROUTER", "ok_to_mqtt": 1, "lat": 37.7, "lon": -119.5},
        {"id": "drop-rtr-str", "role": "ROUTER", "ok_to_mqtt": "true", "lat": 37.7, "lon": -119.5},
        # Dropped: non-infrastructure moving / client roles even with ok_to_mqtt=True
        {"id": "drop-client", "role": "CLIENT", "ok_to_mqtt": True, "lat": 37.7, "lon": -119.5},
        {"id": "drop-client-mute", "role": "CLIENT_MUTE", "ok_to_mqtt": True, "lat": 37.7, "lon": -119.5},
        {"id": "drop-tracker", "role": "TRACKER", "ok_to_mqtt": True, "lat": 37.7, "lon": -119.5},
        {"id": "drop-empty-role", "role": "", "ok_to_mqtt": True, "lat": 37.7, "lon": -119.5},
        # Dropped: missing or out-of-range WGS84 coords or missing id
        {"id": "drop-no-lat", "role": "ROUTER", "ok_to_mqtt": True, "lon": -119.5},
        {"id": "drop-no-lon", "role": "ROUTER", "ok_to_mqtt": True, "lat": 37.7},
        {"id": "drop-lat-gt90", "role": "ROUTER", "ok_to_mqtt": True, "lat": 90.0001, "lon": 0.0},
        {"id": "drop-lat-lt-90", "role": "ROUTER", "ok_to_mqtt": True, "lat": -90.0001, "lon": 0.0},
        {"id": "drop-lon-gt180", "role": "ROUTER", "ok_to_mqtt": True, "lat": 0.0, "lon": 180.0001},
        {"id": "drop-lon-lt-180", "role": "ROUTER", "ok_to_mqtt": True, "lat": 0.0, "lon": -180.0001},
        {"id": "drop-nan", "role": "ROUTER", "ok_to_mqtt": True, "lat": float("nan"), "lon": 0.0},
        {"id": "drop-inf", "role": "ROUTER", "ok_to_mqtt": True, "lat": 0.0, "lon": float("inf")},
        {"id": "drop-bad-str", "role": "ROUTER", "ok_to_mqtt": True, "lat": "bad", "lon": 0.0},
        {"role": "ROUTER", "ok_to_mqtt": True, "lat": 37.7, "lon": -119.5},
        # Kept: allowed infrastructure roles + ok_to_mqtt=True + valid boundary coords
        {"id": "keep-rtr", "role": "ROUTER", "ok_to_mqtt": True, "lat": 37.7, "lon": -119.5, "precision_bits": 10},
        {"id": "keep-late", "role": "ROUTER_LATE", "ok_to_mqtt": True, "lat": 90.0, "lon": 180.0, "precision_bits": 14},
        {"id": "keep-rep", "role": "REPEATER", "ok_to_mqtt": True, "lat": -90.0, "lon": -180.0, "precision_bits": 32},
        {"id": "keep-base", "role": " client_base ", "ok_to_mqtt": True, "lat": 0.0, "lon": 0.0, "precision_bits": 12},
    ]
    parsed = parse_meshtastic_mqtt_nodes(records)
    assert [p["id"] for p in parsed] == ["mt:keep-rtr", "mt:keep-late", "mt:keep-rep", "mt:keep-base"]

    metas = {p["id"]: json.loads(p["meta_json"]) for p in parsed}
    assert metas["mt:keep-base"]["role"] == "CLIENT_BASE"
    assert metas["mt:keep-rtr"]["uncertainty_radius_m"] > metas["mt:keep-base"]["uncertainty_radius_m"]
    assert metas["mt:keep-base"]["uncertainty_radius_m"] > metas["mt:keep-late"]["uncertainty_radius_m"]
    assert metas["mt:keep-rep"]["uncertainty_radius_m"] == 0.0


def test_ham_batch_sanity_gates_exact_boundaries_and_multi_round_rollback(tmp_path: Path) -> None:
    # Exact 15.0% drop boundary (1000 -> 850 passes, 1000 -> 849 fails)
    stations_1000 = [_make_station(i) for i in range(1000)]
    calls_1000 = [_make_callsign(i) for i in range(1000)]
    prev_1000 = {"station_count": 1000, "callsign_count": 1000}

    check_batch_sanity_gates(stations_1000[:850], calls_1000[:850], prev_manifest=prev_1000)
    with pytest.raises(ValueError, match="stations dropped 15.1%"):
        check_batch_sanity_gates(stations_1000[:849], calls_1000[:850], prev_manifest=prev_1000)
    with pytest.raises(ValueError, match="callsigns dropped 15.1%"):
        check_batch_sanity_gates(stations_1000[:850], calls_1000[:849], prev_manifest=prev_1000)

    # Exact 200.0% surge boundary (100 -> 300 passes, 100 -> 301 fails)
    stations_301 = [_make_station(i) for i in range(301)]
    calls_301 = [_make_callsign(i) for i in range(301)]
    prev_100 = {"station_count": 100, "callsign_count": 100}

    check_batch_sanity_gates(stations_301[:300], calls_301[:300], prev_manifest=prev_100)
    with pytest.raises(ValueError, match="stations surged 201.0%"):
        check_batch_sanity_gates(stations_301, calls_301[:300], prev_manifest=prev_100)
    with pytest.raises(ValueError, match="callsigns surged 201.0%"):
        check_batch_sanity_gates(stations_301[:300], calls_301, prev_manifest=prev_100)

    # Out-of-range WGS84 bounds
    for bad_lat, bad_lon in [(90.001, 0.0), (-90.001, 0.0), (0.0, 180.001), (0.0, -180.001), (float("nan"), 0.0)]:
        with pytest.raises(ValueError, match="out-of-range WGS84"):
            check_batch_sanity_gates([_make_station(0, lat=bad_lat, lon=bad_lon)], calls_301[:5])

    # Multi-round delta apply + rollback preserving BYO tables
    seed, pubkey = generate_ed25519_keypair(b"\x33" * 32)
    r1_stations = [_make_station(i) for i in range(20)]
    r1_calls = [_make_callsign(i) for i in range(20)]
    manifest1 = run_ham_batch(
        tmp_path / "r1",
        r1_stations,
        r1_calls,
        signing_seed=seed,
        version="2026-12-18",
        sequence=1,
    )
    db_path = Path(manifest1["db_path"])

    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute(
            "INSERT INTO user_chirp_channels (channel_no, name, freq_mhz, mode, source, imported_at) "
            "VALUES (1, 'BYO-CH1', 146.52, 'FM', 'local_byo', '2026-12-18T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO user_chirp_channels (channel_no, name, freq_mhz, mode, source, imported_at) "
            "VALUES (2, 'BYO-CH2', 446.00, 'FM', 'local_byo', '2026-12-18T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO user_dmr_ids (radio_id, callsign, name, source, imported_at) "
            "VALUES (3101111, 'K6BYO1', 'Alice', 'local_byo', '2026-12-18T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO user_dmr_ids (radio_id, callsign, name, source, imported_at) "
            "VALUES (3102222, 'K6BYO2', 'Bob', 'local_byo', '2026-12-18T00:00:00Z')"
        )
    conn.close()

    # Round 2 delta (deletes, updates, additions)
    r2_stations = [_make_station(0, name="R2 Updated")] + r1_stations[2:] + [_make_station(20, lat=37.8, lon=-119.6)]
    r2_calls = [_make_callsign(0, city="Reno")] + r1_calls[2:] + [_make_callsign(20)]
    d2 = compute_ham_delta(
        r1_stations,
        r2_stations,
        r1_calls,
        r2_calls,
        base_version="2026-12-18",
        target_version="2026-12-19",
        sequence=2,
        signing_seed=seed,
    )
    apply_ham_delta_to_sqlite(db_path, d2["gz_bytes"], pubkey)

    # Failed Round 3A: wrong signing key
    _, wrong_pubkey = generate_ed25519_keypair(b"\x44" * 32)
    with pytest.raises(ValueError, match="Ed25519"):
        apply_ham_delta_to_sqlite(db_path, d2["gz_bytes"], wrong_pubkey)

    # Failed Round 3B: validly signed delta that fails mid-transaction (after deleting st:adv:0) -> must ROLLBACK!
    bad_unsigned = {
        "schema": "openmapzim.ham-delta.v1",
        "baseVersion": "2026-12-19",
        "targetVersion": "2026-12-20",
        "sequence": 3,
        "generatedAt": "2026-12-20T00:00:00Z",
        "sources": ["hearham"],
        "ops": {
            "stations": {
                "delete": ["st:adv:0"],
                "upsert": [_make_station(999, lat=95.0, lon=-119.5)],
            },
            "callsigns": {"delete": ["K6ADV0000"], "upsert": []},
        },
    }
    canon = json.dumps(bad_unsigned, separators=(",", ":"), sort_keys=True).encode("utf-8")
    bad_signed = dict(bad_unsigned)
    import hashlib

    bad_signed["sha256"] = hashlib.sha256(canon).hexdigest()
    bad_signed["sigEd25519"] = base64.b64encode(ed25519_sign(seed, canon)).decode("ascii")
    bad_gz = gzip.compress(json.dumps(bad_signed, separators=(",", ":")).encode("utf-8"))

    with pytest.raises(ValueError, match="Out-of-range WGS84"):
        apply_ham_delta_to_sqlite(db_path, bad_gz, pubkey)

    # Confirm st:adv:0 and K6ADV0000 were NOT deleted (atomic rollback) and BYO tables are intact
    c_chk = sqlite3.connect(str(db_path))
    assert c_chk.execute("SELECT name FROM stations WHERE id = 'st:adv:0'").fetchone() == ("R2 Updated",)
    assert c_chk.execute("SELECT city FROM callsigns WHERE callsign = 'K6ADV0000'").fetchone() == ("Reno",)
    assert c_chk.execute("SELECT value FROM meta_versions WHERE key = 'last_delta_seq'").fetchone() == ("2",)
    assert c_chk.execute("SELECT name FROM user_chirp_channels ORDER BY id").fetchall() == [("BYO-CH1",), ("BYO-CH2",)]
    assert c_chk.execute("SELECT radio_id, callsign FROM user_dmr_ids ORDER BY radio_id").fetchall() == [
        (3101111, "K6BYO1"),
        (3102222, "K6BYO2"),
    ]
    c_chk.close()

    # Round 3C valid delta apply -> row-for-row match with fresh full build + intact BYO
    r3_stations = [_make_station(0, name="R3 Final")] + r2_stations[2:] + [_make_station(21, lat=37.9, lon=-119.7)]
    r3_calls = [_make_callsign(0, city="Truckee")] + r2_calls[2:] + [_make_callsign(21)]
    d3 = compute_ham_delta(
        r2_stations,
        r3_stations,
        r2_calls,
        r3_calls,
        base_version="2026-12-19",
        target_version="2026-12-20",
        sequence=3,
        signing_seed=seed,
    )
    apply_ham_delta_to_sqlite(db_path, d3["gz_bytes"], pubkey)

    full_r3 = tmp_path / "full_r3.sqlite"
    build_ham_sqlite(full_r3, r3_stations, r3_calls, base_version="2026-12-20", sequence=3)
    c_d = sqlite3.connect(str(db_path))
    c_f = sqlite3.connect(str(full_r3))
    assert (
        c_d.execute("SELECT id, name, lat, lon FROM stations ORDER BY id").fetchall()
        == c_f.execute("SELECT id, name, lat, lon FROM stations ORDER BY id").fetchall()
    )
    assert (
        c_d.execute("SELECT callsign, city FROM callsigns ORDER BY callsign").fetchall()
        == c_f.execute("SELECT callsign, city FROM callsigns ORDER BY callsign").fetchall()
    )
    assert c_d.execute("SELECT name FROM user_chirp_channels ORDER BY id").fetchall() == [("BYO-CH1",), ("BYO-CH2",)]
    assert c_d.execute("SELECT radio_id FROM user_dmr_ids ORDER BY radio_id").fetchall() == [(3101111,), (3102222,)]
    c_d.close()
    c_f.close()


def test_ham_callsigns_prefix_sharding_edge_cases_and_lookup_latency(tmp_path: Path) -> None:
    assert _shard_path_for_callsign("A") == "uls/A/__.json"
    assert _shard_path_for_callsign("K1") == "uls/K/1_.json"
    assert _shard_path_for_callsign("W1A") == "uls/W/1A.json"
    assert _shard_path_for_callsign("4U1UN") == "uls/4/U1.json"
    assert _shard_path_for_callsign("9A1A") == "uls/9/A1.json"
    assert _shard_path_for_callsign("3DA0AA") == "uls/3/DA.json"
    assert _shard_path_for_callsign("VE7/W6TEST") == "uls/V/E7.json"
    assert _shard_path_for_callsign("   ") == "uls/_/__.json"

    edge_calls = [
        _make_callsign(1, callsign="A"),
        _make_callsign(2, callsign="K1"),
        _make_callsign(3, callsign="W1A"),
        _make_callsign(4, callsign="4U1UN"),
        _make_callsign(5, callsign="9A1A"),
        _make_callsign(6, callsign="3DA0AA"),
        _make_callsign(7, callsign="VE7/W6TEST", source="ised_ca"),
        _make_callsign(8, callsign="VK2XYZ", source="acma_rrl"),
    ]
    # Add 2,500 bulk callsigns across multiple prefixes to test shard fanout & latency
    bulk_calls = edge_calls + [_make_callsign(100 + i, callsign=f"W{(i % 9) + 1}X{i:04d}") for i in range(2500)]

    zim_path = tmp_path / "ham_callsigns_edge.zim"
    res = build_ham_callsigns_zim("na", bulk_calls, zim_path=zim_path, workers=2)
    assert res["callsign_count"] == len(bulk_calls)

    arch = libzim.reader.Archive(zim_path)
    assert arch.check() is True

    for expected_shard, expected_call in [
        ("uls/A/__.json", "A"),
        ("uls/K/1_.json", "K1"),
        ("uls/W/1A.json", "W1A"),
        ("uls/4/U1.json", "4U1UN"),
        ("uls/9/A1.json", "9A1A"),
        ("uls/3/DA.json", "3DA0AA"),
        ("uls/V/E7.json", "VE7/W6TEST"),
        ("uls/V/K2.json", "VK2XYZ"),
    ]:
        t0 = time.perf_counter()
        payload = json.loads(bytes(arch.get_entry_by_path(expected_shard).get_item().content))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert any(r["callsign"] == expected_call for r in payload["records"])
        assert elapsed_ms < 5.0, f"Shard lookup {expected_shard} took {elapsed_ms:.2f} ms"

    # Non-existent / empty shard lookup fails cleanly with KeyError
    with pytest.raises(KeyError):
        arch.get_entry_by_path("uls/Z/99.json")


def test_rf_physics_and_geodesy_boundary_probes_via_esbuild(tmp_path: Path) -> None:
    esbuild = VIEWER_DIR / "node_modules" / ".bin" / "esbuild"
    assert esbuild.is_file()

    shim_dir = tmp_path / "node_modules" / "maplibre-gl"
    shim_dir.mkdir(parents=True)
    (shim_dir / "package.json").write_text(
        json.dumps({"name": "maplibre-gl", "type": "module", "exports": "./index.mjs"}),
        encoding="utf-8",
    )
    (shim_dir / "index.mjs").write_text(
        "export default { MercatorCoordinate: { fromLngLat: ([lng, lat], alt = 0) => ({ x: (180 + lng) / 360, y: 0.5, z: alt }) } };\n",
        encoding="utf-8",
    )

    entry_ts = tmp_path / "entry.ts"
    entry_ts.write_text(
        f"""
export * from {json.dumps(str(HAM_TS_DIR / "maidenhead.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "rf_physics.ts"))};
export * from {json.dumps(str(HAM_TS_DIR / "great_circle_greyline.ts"))};
""",
        encoding="utf-8",
    )
    bundled_mjs = tmp_path / "bundle.mjs"
    res_b = subprocess.run(
        [str(esbuild), str(entry_ts), "--bundle", "--format=esm", "--platform=node", f"--outfile={bundled_mjs}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res_b.returncode == 0, res_b.stderr

    probe_mjs = tmp_path / "probe.mjs"
    probe_mjs.write_text(
        f"""
import assert from 'node:assert/strict';
import * as ham from {json.dumps(str(bundled_mjs))};

// 1. Antimeridian (+-180 lon) Great-Circle path splitting
const gcEast = ham.computeGreatCirclePath([179.5, 0], [-179.5, 0], 0);
assert.equal(gcEast.shortPathGeoJson.geometry.type, 'MultiLineString');
assert.ok(Math.abs(gcEast.distanceKm - 111.19) <= 0.5);
assert.ok(Math.abs(gcEast.shortPathTrueDeg - 90.0) <= 0.2);
assert.ok(Math.abs(gcEast.longPathTrueDeg - 270.0) <= 0.2);
for (const seg of gcEast.shortPathGeoJson.geometry.coordinates) {{
  for (let i = 1; i < seg.length; i++) {{
    assert.ok(Math.abs(seg[i][0] - seg[i - 1][0]) <= 180.0, 'Antimeridian jump inside segment');
  }}
}}
assert.equal(gcEast.shortPathGeoJson.geometry.coordinates[0].at(-1)[0], 180);
assert.equal(gcEast.shortPathGeoJson.geometry.coordinates[1][0][0], -180);

const gcWest = ham.computeGreatCirclePath([-179.5, 0], [179.5, 0], 0);
assert.equal(gcWest.shortPathGeoJson.geometry.type, 'MultiLineString');
assert.ok(Math.abs(gcWest.shortPathTrueDeg - 270.0) <= 0.2);
assert.equal(gcWest.shortPathGeoJson.geometry.coordinates[0].at(-1)[0], -180);
assert.equal(gcWest.shortPathGeoJson.geometry.coordinates[1][0][0], 180);

// 1b. Antipodal Great-Circle SLERP stability (no sin(pi) oscillation/cancellation)
const toVec = ([lon, lat]) => {{
  const la = (lat * Math.PI) / 180;
  const lo = (lon * Math.PI) / 180;
  return [Math.cos(la) * Math.cos(lo), Math.cos(la) * Math.sin(lo), Math.sin(la)];
}};
for (const [pA, pB] of [[[0, 0], [180, 0]], [[-10, 20], [170, -20]]]) {{
  const anti = ham.computeGreatCirclePath(pA, pB, 0, 64);
  assert.ok(Math.abs(anti.distanceKm - 20015.09) <= 1.0);
  for (const feat of [anti.shortPathGeoJson, anti.longPathGeoJson]) {{
    const segs = feat.geometry.type === 'MultiLineString' ? feat.geometry.coordinates : [feat.geometry.coordinates];
    const allPts = [];
    for (const seg of segs) {{
      for (let i = 0; i < seg.length; i++) {{
        assert.ok(Number.isFinite(seg[i][0]) && Number.isFinite(seg[i][1]));
        if (i > 0) {{
          assert.ok(Math.abs(seg[i][0] - seg[i - 1][0]) <= 180.0, 'Antimeridian jump inside antipodal segment');
        }}
        allPts.push(seg[i]);
      }}
    }}
    const expectedStep = Math.PI / 64;
    for (let i = 1; i < allPts.length; i++) {{
      const u0 = toVec(allPts[i - 1]);
      const u1 = toVec(allPts[i]);
      const step = Math.acos(Math.max(-1, Math.min(1, u0[0] * u1[0] + u0[1] * u1[1] + u0[2] * u1[2])));
      assert.ok(step <= expectedStep + 0.02, `Antipodal step spike/oscillation: ${{step}}`);
    }}
  }}
}}

// 2. Maidenhead poles & antimeridian boundaries + viewport coarsening
assert.equal(ham.encodeMaidenhead(-90, -180, 10), 'AA00aa00aa');
assert.equal(ham.encodeMaidenhead(0, 180, 6), ham.encodeMaidenhead(0, -180, 6));
assert.equal(ham.encodeMaidenhead(90, 0, 8).slice(0, 4), 'JR09');
const poleProx = ham.distanceToEdgesAndCorner(90, 0, 6, 50);
assert.equal(poleProx.northM, 0);
assert.equal(poleProx.hysteresisWarn, true);
assert.ok(Number.isFinite(poleProx.nearestCornerM));

const amProx = ham.distanceToEdgesAndCorner(0, 179.9999, 6, 50);
assert.equal(amProx.locator.slice(0, 2), 'RJ');
assert.ok(amProx.eastM < 50 && amProx.hysteresisWarn === true);

const wholeWorld = ham.generateViewportGrid([-180, -90, 180, 90], 10);
assert.ok(wholeWorld.features.filter((f) => f.properties.kind === 'grid_line').length <= 400);

assert.throws(() => ham.decodeMaidenhead('ZZ00'));
assert.throws(() => ham.decodeMaidenhead('CM87yy'));
assert.throws(() => ham.decodeMaidenhead('CM87f'));

// 3. ITU-R P.526 knife-edge boundary at v = -0.78
assert.equal(ham.computeSingleKnifeEdgeDb(-0.78), 0);
assert.equal(ham.computeSingleKnifeEdgeDb(-0.7801), 0);
assert.equal(ham.computeSingleKnifeEdgeDb(-2.0), 0);
assert.equal(ham.computeSingleKnifeEdgeDb(Number.NaN), 0);
const justAbove = ham.computeSingleKnifeEdgeDb(-0.779);
assert.ok(justAbove > 0 && justAbove < 0.1, `Unexpected loss at v=-0.779: ${{justAbove}}`);
assert.ok(ham.computeSingleKnifeEdgeDb(0) > justAbove);
assert.ok(ham.computeSingleKnifeEdgeDb(1) > ham.computeSingleKnifeEdgeDb(0));

// 4. Epstein-Peterson multi-ridge with < 50 m adjacent ridge filtering
const ridgeProfile = [
  {{ distM: 0, elevM: 100 }},
  {{ distM: 1000, elevM: 320 }}, // dominant ridge
  {{ distM: 1030, elevM: 318 }}, // adjacent ridge 30 m (< 50 m) from dominant (pierces sub-chord)
  {{ distM: 1500, elevM: 250 }}, // secondary ridge 500 m (>= 50 m) from dominant
  {{ distM: 2000, elevM: 100 }},
];
const epFiltered = ham.computeEpsteinPetersonDb(ridgeProfile, 915.0, 4 / 3, 50, 102, 102);
assert.ok(epFiltered.ridges.some((r) => r.distM === 1000));
assert.ok(epFiltered.ridges.some((r) => r.distM === 1500));
assert.equal(epFiltered.ridges.some((r) => r.distM === 1030), false, 'Adjacent <50m ridge must be filtered');

const epUnfiltered = ham.computeEpsteinPetersonDb(ridgeProfile, 915.0, 4 / 3, 0, 102, 102);
assert.equal(epUnfiltered.ridges.some((r) => r.distM === 1030), true, 'With minSeparationM=0 adjacent ridge is kept');

// 5. Phase H5 rf_clutter computeClutterLossDb vs zero-clutter baseline
assert.equal(ham.computeClutterLossDb([], 915.0), 0);
assert.equal(ham.computeClutterLossDb([0, 1, 0, 1], 915.0), 0);
const lShrub = ham.computeClutterLossDb([2, 2], 915.0);
const lForest = ham.computeClutterLossDb([3, 3], 915.0);
const lSuburb = ham.computeClutterLossDb([4, 4], 915.0);
const lUrban = ham.computeClutterLossDb([5, 5], 915.0);
assert.ok(0 < lShrub && lShrub < lForest && lForest < lSuburb && lSuburb < lUrban && lUrban <= 24.0);
assert.ok(ham.computeClutterLossDb([3, 3], 5800.0) > ham.computeClutterLossDb([3, 3], 146.0));
assert.ok(ham.computeClutterLossDb([5, 5], 24000.0, 100.0) <= 24.0);

const lbBase = ham.computeLinkBudget({{ distKm: 10, freqMhz: 915, txPowerDbm: 37, rxSensitivityDbm: -118, clutterLossDb: 0 }});
const lbClut = ham.computeLinkBudget({{ distKm: 10, freqMhz: 915, txPowerDbm: 37, rxSensitivityDbm: -118, clutterLossDb: lForest }});
assert.ok(Math.abs((lbBase.fadeMarginDb - lbClut.fadeMarginDb) - lForest) < 1e-9);

// 6. Reachable from Here radiusKm clamping (< 10 -> 10, > 150 -> 150)
// 1 deg lat ~ 111.195 km -> 0.072 deg ~ 8.0 km, 0.108 deg ~ 12.0 km, 1.304 deg ~ 145.0 km, 1.394 deg ~ 155.0 km
const obsLat = 37.0, obsLon = -119.0;
const candStations = [
  {{ id: 'd8', name: '8 km', kind: 'repeater', lat: obsLat + 0.072, lon: obsLon, elevM: 1000, freqMhz: 146.52, source: 'hearham' }},
  {{ id: 'd12', name: '12 km', kind: 'repeater', lat: obsLat + 0.108, lon: obsLon, elevM: 1000, freqMhz: 146.52, source: 'hearham' }},
  {{ id: 'd145', name: '145 km', kind: 'repeater', lat: obsLat + 1.304, lon: obsLon, elevM: 1000, freqMhz: 146.52, source: 'hearham' }},
  {{ id: 'd155', name: '155 km', kind: 'repeater', lat: obsLat + 1.394, lon: obsLon, elevM: 1000, freqMhz: 146.52, source: 'hearham' }},
];
const flatElev = (_a, _b, _c, _d, steps = 16) => Array(steps).fill(1000);

const lowClamped = await ham.analyzeReachableStations(
  {{ observerLon: obsLon, observerLat: obsLat, observerAglM: 2, radiusKm: 1, freqMhz: 146.52 }},
  candStations,
  flatElev,
);
assert.deepEqual(lowClamped.map((r) => r.stationId), ['d8']);

const highClamped = await ham.analyzeReachableStations(
  {{ observerLon: obsLon, observerLat: obsLat, observerAglM: 2, radiusKm: 500, freqMhz: 146.52 }},
  candStations,
  flatElev,
);
assert.deepEqual(highClamped.map((r) => r.stationId), ['d8', 'd12', 'd145']);
""",
        encoding="utf-8",
    )

    res_n = subprocess.run(
        ["node", str(probe_mjs)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res_n.returncode == 0, f"Node boundary probe failed:\n{res_n.stderr}\n{res_n.stdout}"


def test_offline_ham_ui_zim_red_oled_zero_backdrop_filter_all_5_tabs(tmp_path: Path) -> None:
    assert VIEWER_DIST_HAM_DIR.is_dir(), "viewer/dist-ham must be built"
    ui_zim = tmp_path / "nosignal_ui_ham.zim"
    res = pack_ham_ui_zim(VIEWER_DIST_HAM_DIR, HAM_PROFILE_PATH, output_path=ui_zim, workers=2)
    assert res["size_bytes"] < 2_000_000

    arch = libzim.reader.Archive(ui_zim)
    assert arch.check() is True
    entries: dict[str, tuple[str, bytes]] = {}
    for i in range(arch.all_entry_count):
        e = arch.get_entry_by_id(i)
        if e.is_redirect:
            continue
        item = e.get_item()
        entries[e.path.lstrip("/")] = (item.mimetype or "application/octet-stream", bytes(item.content))

    entries["api/catalog.json"] = (
        "application/json",
        json.dumps(
            {
                "packs": [
                    {
                        "filename": "ham_callsigns_na.zim",
                        "layer_kind": "ham",
                        "content_base": "/ham_calls/",
                        "data_only": True,
                    }
                ]
            }
        ).encode("utf-8"),
    )
    entries["ham_calls/map-config.json"] = (
        "application/json",
        json.dumps(
            {
                "schema": "openmapzim.ham-config.v1",
                "layerKind": "ham",
                "packTier": "ham_callsigns",
                "dataOnly": True,
                "sources": {"hamCallsigns": "uls/{c0}/{c1}{c2}.json"},
            }
        ).encode("utf-8"),
    )
    entries["ham_calls/index/stations.json"] = ("application/json", b'{"stations":[]}')
    entries["ham_calls/satellites/amateur.json"] = ("application/json", b'{"satellites":[]}')
    entries["catalog/v2/entries"] = (
        "application/atom+xml",
        b'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>',
    )
    entries["favicon.ico"] = ("image/x-icon", b"")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            req_path = urlparse(self.path).path.lstrip("/") or "index.html"
            if req_path == "ham.html":
                req_path = "index.html"
            hit = entries.get(req_path)
            if hit is None:
                self.send_response(404)
                self.end_headers()
                return
            mime, data = hit
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    srv = Server(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--enable-webgl",
                    "--ignore-gpu-blocklist",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                ],
            )
            page = browser.new_page(viewport={"width": 1280, "height": 800})

            def _guard(route: Route) -> None:
                url = route.request.url
                if url.startswith("http://127.0.0.1:") or url.startswith("data:") or url.startswith("blob:"):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", _guard)
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"http://127.0.0.1:{port}", wait_until="domcontentloaded")
            page.wait_for_function("() => Boolean(window.__NOSIGNALMAPS_HAM_DEMO__)")
            page.wait_for_timeout(300)

            for tab_id, panel_id in [
                ("tab-rf", "panel-rf"),
                ("tab-horizon", "panel-horizon"),
                ("tab-grids", "panel-grids"),
                ("tab-stations", "panel-stations"),
                ("tab-foxhunt", "panel-foxhunt"),
            ]:
                page.click(f"#{tab_id}")
                page.wait_for_timeout(60)
                check = page.evaluate(
                    """
                    (panelId) => {
                      const panel = document.getElementById(panelId);
                      const blurHits = [];
                      for (const el of document.querySelectorAll('*')) {
                        const cs = getComputedStyle(el);
                        if ((cs.backdropFilter && cs.backdropFilter !== 'none') ||
                            (cs.webkitBackdropFilter && cs.webkitBackdropFilter !== 'none')) {
                          blurHits.push({ tag: el.tagName, id: el.id, bf: cs.backdropFilter, wbf: cs.webkitBackdropFilter });
                        }
                      }
                      const cardBgs = Array.from(panel.querySelectorAll('.ham-card')).map(
                        (c) => getComputedStyle(c).backgroundColor
                      );
                      return {
                        theme: document.body.dataset.theme,
                        oled: document.body.dataset.oledMode,
                        panelHidden: panel.hidden,
                        bodyBg: getComputedStyle(document.body).backgroundColor,
                        appBg: getComputedStyle(document.getElementById('app')).backgroundColor,
                        cardBgs,
                        blurHits,
                      };
                    }
                    """,
                    panel_id,
                )
                assert check["theme"] == "red-light"
                assert check["oled"] == "true"
                assert check["panelHidden"] is False
                assert check["bodyBg"] == "rgb(0, 0, 0)"
                assert check["appBg"] == "rgb(0, 0, 0)"
                assert all(bg == "rgb(0, 0, 0)" for bg in check["cardBgs"])
                assert check["blurHits"] == [], f"backdrop-filter leaked on {tab_id}: {check['blurHits']}"

            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()

    assert external_requests == [], f"External requests detected: {external_requests}"
    assert console_errors == [], f"Console errors detected: {console_errors}"
    assert page_errors == [], f"Page errors detected: {page_errors}"


def test_ham_source_zim_callsign_shard_parity_with_ham_pack(tmp_path: Path) -> None:
    """Verify TypeScript HamDataClient.lookupCallsign matches ham_pack.py shards for 1-char, 2-char, slash, and standard callsigns."""
    esbuild = VIEWER_DIR / "node_modules" / ".bin" / "esbuild"
    assert esbuild.is_file()

    target_calls = ["A", "K1", "K6", "W6/K1A", "W1AW"]
    records = [_make_callsign(i, callsign=call) for i, call in enumerate(target_calls)]
    zim_path = tmp_path / "ham_callsigns_parity.zim"
    build_ham_callsigns_zim("na", records, zim_path=zim_path, workers=2)

    arch = libzim.reader.Archive(zim_path)
    zim_entries: dict[str, str] = {}
    for i in range(arch.all_entry_count):
        e = arch.get_entry_by_id(i)
        if not e.is_redirect and e.path.endswith(".json"):
            zim_entries[f"http://127.0.0.1/ham_calls/{e.path.lstrip('/')}"] = bytes(
                e.get_item().content
            ).decode("utf-8")

    bundled_client = tmp_path / "ham_source_zim.mjs"
    res_b = subprocess.run(
        [
            str(esbuild),
            str(HAM_TS_DIR / "ham_source_zim.ts"),
            "--bundle",
            "--format=esm",
            "--platform=node",
            f"--outfile={bundled_client}",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res_b.returncode == 0, res_b.stderr

    probe_mjs = tmp_path / "shard_parity.mjs"
    probe_mjs.write_text(
        f"""
import assert from 'node:assert/strict';
import {{ HamDataClient }} from {json.dumps(str(bundled_client))};

const entries = {json.dumps(zim_entries)};
globalThis.window = {{}};
globalThis.fetch = async (url) => {{
  const key = String(url);
  if (key in entries) {{
    return {{ ok: true, status: 200, json: async () => JSON.parse(entries[key]) }};
  }}
  return {{ ok: false, status: 404, json: async () => ({{}}) }};
}};

const mockComposer = {{
  getEntries: () => [
    {{
      id: 'ham_callsigns_na',
      layerKind: 'ham',
      contentBase: 'http://127.0.0.1/ham_calls/',
      sources: {{ hamCallsigns: 'uls/{{c0}}/{{c1}}{{c2}}.json' }},
    }},
  ],
}};

const client = new HamDataClient(mockComposer);
await client.probeBackend(false);

for (const call of {json.dumps(target_calls)}) {{
  const hits = await client.lookupCallsign(call);
  assert.ok(hits.length >= 1, `Missing shard lookup hit for ${{call}}`);
  assert.ok(hits.some((r) => r.callsign === call), `Expected ${{call}} in results: ${{JSON.stringify(hits)}}`);
}}

const lowercaseSlash = await client.lookupCallsign(' w6/k1a ');
assert.ok(lowercaseSlash.some((r) => r.callsign === 'W6/K1A'));
""",
        encoding="utf-8",
    )

    res_n = subprocess.run(
        ["node", str(probe_mjs)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res_n.returncode == 0, f"HamDataClient shard parity check failed:\n{res_n.stderr}\n{res_n.stdout}"

