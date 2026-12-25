"""TDD & Validation Suite for Field Mission Drop / NoSignalDrop (FMD-V01..FMD-V14)."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import zlib

import pytest

from terrazim.mesh.mission_drop import (
    BAO_CHUNK_GROUP_BYTES,
    INLINE_QR_PIVOT_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_QR_URI_BYTES,
    MISSION_MANIFEST_SCHEMA,
    MISSION_MANIFEST_SHARE_SCOPE,
    MOBILE_IDLE_AUTO_STOP_SECONDS,
    MOBILE_MIN_BATTERY_PCT,
    WifiHotspotSpec,
    build_mission_manifest,
    build_mission_qr_uri,
    decode_mission_qr_uri,
    evaluate_mobile_share_guardrails,
    filter_manifest_packs,
    format_wifi_qr_string,
    plan_virtual_range_pull,
    select_field_transport,
    select_qr_mode,
    validate_mission_manifest,
)
from terrazim.mesh.qr_svg import encode_qr_svg

REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_CRATE_DIR = REPO_ROOT / "rust" / "openmapzim-iroh"


def _hex64(fill: str = "a") -> str:
    return (fill * 64)[:64]


def _make_manifest(**overrides):
    base = {
        "mission_name": "Rainier-North",
        "created_at": "2026-12-19T12:00:00Z",
        "expires_at": "2026-12-20T12:00:00Z",
        "aoi": {
            "mode": "pace_bullseye",
            "bounds": [-121.9, 46.7, -121.5, 47.0],
            "pace_locations": [
                {"role_idx": 0, "lat": 46.8523, "lon": -121.7603, "rings_bitmask": 0x07, "label": "P"},
                {"role_idx": 1, "lat": 46.7860, "lon": -121.7350, "rings_bitmask": 0x03, "label": "A"},
            ],
        },
        "packs": [
            {
                "filename": "rainier_terrain.zim",
                "layer": "terrain",
                "format": "zim",
                "blake3_root": _hex64("1"),
                "size_bytes": 10_485_760,
                "idx_blake3_root": _hex64("2"),
                "idx_size_bytes": 8192,
                "required": True,
            },
            {
                "filename": "rainier_imagery.zim",
                "layer": "imagery",
                "format": "zim",
                "blake3_root": _hex64("3"),
                "size_bytes": 209_715_200,
                "required": False,
            },
        ],
        "fallback_http_url": "http://192.168.49.1:8094/drop",
    }
    base.update(overrides)
    return base


def test_fmd_v01_one_scan_qr_hotspot_pace_roundtrip_and_svg_render():
    """FMD-V01: 1-scan QR with w/m/g/p round-trips, stays <= 350 B typical / <= 520 B hard cap, renders V1-V15 SVG."""
    manifest_root = _hex64("b")
    wifi = WifiHotspotSpec(ssid="NSM-A1B2", password="trailpass1", security="WPA2")

    # Typical manifest + hotspot + PACE QR stays <= 350 B.
    typical_uri = build_mission_qr_uri(
        f"iroh://0123456789ab@192.168.49.1:8093/{_hex64('c')}",
        m=manifest_root,
        n="Cascade-SAR",
        b=[-121.85, 46.75, -121.62, 46.92],
        p=[[0, 46.8523, -121.7603, 7], [1, 46.7860, -121.7350, 3]],
        l=["terrain", "trails"],
        z=16,
        w=wifi,
        s="http://192.168.49.1:8094/drop",
        t="4821",
    )
    assert typical_uri.startswith("nosignalmaps://m?v=1&d=")
    assert len(typical_uri.encode("utf-8")) <= 350

    # Full 12-field stress payload (adding g + r) still round-trips within <= 520 B hard cap.
    uri = build_mission_qr_uri(
        f"iroh://0123456789ab@192.168.49.1:8093/{_hex64('c')}",
        m=manifest_root,
        n="Cascade-SAR",
        b=[-121.85, 46.75, -121.62, 46.92],
        g="_p~iF~ps|U_ulLnnqC",
        p=[[0, 46.8523, -121.7603, 7], [1, 46.7860, -121.7350, 3]],
        l=["terrain", "trails"],
        z=16,
        r="_p~iF~ps|U_ulLnnqC_mqNvxq`@",
        w=wifi,
        s="http://192.168.49.1:8094/drop",
        t="4821",
    )
    assert len(uri.encode("utf-8")) <= MAX_QR_URI_BYTES

    decoded = decode_mission_qr_uri(uri)
    assert decoded["m"] == manifest_root
    assert decoded["n"] == "Cascade-SAR"
    assert decoded["w"] == ["NSM-A1B2", "trailpass1", "WPA2"]
    assert decoded["p"] == [[0.0, 46.8523, -121.7603, 7.0], [1.0, 46.786, -121.735, 3.0]]
    assert decoded["g"] == "_p~iF~ps|U_ulLnnqC"
    assert decoded["r"] == "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
    assert decoded["s"] == "http://192.168.49.1:8094/drop"
    assert decoded["t"] == "4821"

    version, svg = encode_qr_svg(uri)
    assert 1 <= version <= 15
    assert svg.startswith("<svg ") and "</svg>" in svg


def test_fmd_v02_wifi_hotspot_tuple_validation_and_stock_camera_format():
    """FMD-V02 + FMD-V10: Strict WifiHotspotSpec validation and WIFI:T:... formatter."""
    assert WifiHotspotSpec.from_compact_tuple(["NSM-01", "secret1234"]) == WifiHotspotSpec(
        ssid="NSM-01", password="secret1234", security="WPA2"
    )
    assert WifiHotspotSpec.from_compact_tuple(["NSM-OPEN", "", "nopass"]).security == "nopass"

    assert format_wifi_qr_string("NSM-01", "secret1234", "WPA2") == "WIFI:T:WPA;S:NSM-01;P:secret1234;;"
    assert format_wifi_qr_string("NSM-01", "secret1234", "WPA3") == "WIFI:T:WPA;S:NSM-01;P:secret1234;;"
    assert format_wifi_qr_string("NSM-OPEN", "", "nopass") == "WIFI:T:nopass;S:NSM-OPEN;;"
    assert format_wifi_qr_string("Camp:North,1", "secret1234", "WPA2") == r"WIFI:T:WPA;S:Camp\:North\,1;P:secret1234;;"

    invalid_cases = [
        ("", "secret1234", "WPA2"),
        ("S" * 33, "secret1234", "WPA2"),
        ("BAD;SSID", "secret1234", "WPA2"),
        ("BAD\nSSID", "secret1234", "WPA2"),
        ("NSM-01", "short", "WPA2"),
        ("NSM-01", "p" * 64, "WPA2"),
        ("NSM-01", "bad;pass1", "WPA2"),
        ("NSM-01", "secret1234", "WEP"),
        ("NSM-OPEN", "secret1234", "nopass"),
    ]
    for ssid, pw, sec in invalid_cases:
        with pytest.raises(ValueError):
            WifiHotspotSpec(ssid=ssid, password=pw, security=sec).validate()
        with pytest.raises(ValueError):
            format_wifi_qr_string(ssid, pw, sec)


def test_fmd_v03_auto_pivot_to_manifest_mode_and_hard_520_cap():
    """FMD-V03: Inline <= 260 B stays inline; > 260 B or > 1 pack pivots to manifest mode (`m`)."""
    small_inline = {
        "iroh": "iroh://0123456789ab@192.168.1.5:8093/deadbeef",
        "n": "Quick-Drop",
        "b": [-121.8, 46.8, -121.7, 46.9],
        "l": ["trails"],
        "z": 15,
    }
    res_inline = select_qr_mode(
        inline_payload=small_inline,
        packs=[{"filename": "single.zim"}],
        manifest_root=_hex64("a"),
    )
    assert res_inline["mode"] == "inline"
    assert res_inline["inline_bytes"] <= INLINE_QR_PIVOT_BYTES

    # Multi-pack forces manifest mode even if inline URI is tiny.
    res_multipack = select_qr_mode(
        inline_payload=small_inline,
        packs=[{"filename": "terrain.zim"}, {"filename": "imagery.zim"}],
        manifest_root=_hex64("b"),
    )
    assert res_multipack["mode"] == "manifest"
    assert res_multipack["reason"] == "multi_pack"

    # High-entropy/large inline payload exceeding 260 B pivots to manifest mode.
    big_inline = dict(
        small_inline,
        g="".join(chr(63 + ((i * 7 + 13) % 55)) for i in range(180)),
        p=[
            [0, 46.85231, -121.76031, 31],
            [1, 46.78602, -121.73504, 15],
            [2, 46.91234, -121.55123, 7],
            [3, 46.60111, -121.89444, 3],
        ],
        l=["terrain", "imagery", "trails", "streets", "lands", "ham"],
    )
    res_big = select_qr_mode(inline_payload=big_inline, packs=[{"filename": "single.zim"}])
    assert res_big["inline_bytes"] > INLINE_QR_PIVOT_BYTES
    assert res_big["mode"] == "manifest"
    assert res_big["reason"] == "exceeds_inline_pivot_bytes"

    # Hard 520-byte URI cap must raise ValueError for incompressible payload.
    incompressible_g = "".join(hashlib.sha256(str(i).encode()).hexdigest() for i in range(20))
    with pytest.raises(ValueError, match="hard budget"):
        build_mission_qr_uri(
            "iroh://0123456789ab@192.168.1.5:8093/" + _hex64("f"),
            g=incompressible_g,
            enforce_budget=True,
        )


def test_fmd_v04_legacy_terrazim_scheme_and_omitted_fields_compat():
    """FMD-V04: Legacy terrazim:// URIs without m/g/p/w decode cleanly; new URIs emit nosignalmaps://."""
    legacy_obj = {
        "iroh": f"iroh://0123456789ab@127.0.0.1:8093/{_hex64('d')}",
        "n": "Legacy-Mission",
        "l": ["trails"],
        "z": 15,
    }
    compressed = zlib.compress(json.dumps(legacy_obj, separators=(",", ":")).encode("utf-8"), level=9)
    b64 = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    legacy_uri = f"terrazim://m?v=1&d={b64}"

    decoded = decode_mission_qr_uri(legacy_uri)
    assert decoded["n"] == "Legacy-Mission"
    assert decoded["l"] == ["trails"]
    assert decoded.get("m") is None
    assert decoded.get("g") is None
    assert decoded.get("p") is None
    assert decoded.get("w") is None

    reencoded = build_mission_qr_uri(decoded["iroh"], n=decoded["n"], l=decoded["l"], z=decoded["z"])
    assert reencoded.startswith("nosignalmaps://m?v=1&d=")


def test_fmd_v05_v06_v08_manifest_validation_optout_expiry_and_private_track_block():
    """FMD-V05/V06/V08: Manifest schema, <=4096 B, layer opt-out, expiry, format boundary, personal_tracks block."""
    manifest = build_mission_manifest(**_make_manifest())
    assert manifest["schema"] == MISSION_MANIFEST_SCHEMA
    assert manifest["share_scope"] == MISSION_MANIFEST_SHARE_SCOPE
    size = validate_mission_manifest(manifest, now=datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc))
    assert size <= MAX_MANIFEST_BYTES

    # Native P2P packs are raw .zim (not .zip).
    assert all(p["format"] == "zim" for p in manifest["packs"])

    # Receiver layer opt-out keeps required terrain pack and drops unchecked optional imagery.
    kept = filter_manifest_packs(manifest, selected_layers=["terrain"])
    assert [p["filename"] for p in kept] == ["rainier_terrain.zim"]
    kept_all = filter_manifest_packs(manifest, selected_layers=["terrain", "imagery"])
    assert len(kept_all) == 2

    # Expired manifest fails when now > expires_at.
    with pytest.raises(ValueError, match="expired"):
        validate_mission_manifest(manifest, now=datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc))

    # expires_at <= created_at fails.
    with pytest.raises(ValueError, match="after created_at"):
        build_mission_manifest(**_make_manifest(expires_at="2026-12-19T11:00:00Z"))

    # Wrong schema / share_scope rejected.
    with pytest.raises(ValueError, match="schema"):
        build_mission_manifest(**_make_manifest(schema="legacy.v0"))
    with pytest.raises(ValueError, match="share_scope"):
        build_mission_manifest(**_make_manifest(share_scope="full_node"))

    # Oversized > 4096 B rejected.
    with pytest.raises(ValueError, match="4096"):
        build_mission_manifest(**_make_manifest(alerts={"pad": "x" * 4200}))

    # Hard-reject personal_tracks* (case-insensitive) and path traversal.
    for bad_name in [
        "personal_tracks.zim",
        "PERSONAL_TRACKS_2026.zim",
        "../rainier.zim",
        "dir/rainier.zim",
        r"dir\rainier.zim",
    ]:
        bad = build_mission_manifest(**_make_manifest())
        bad["packs"][0]["filename"] = bad_name
        with pytest.raises(ValueError, match="Forbidden pack filename"):
            validate_mission_manifest(bad)

    # Invalid BLAKE3 root rejected.
    bad_root = build_mission_manifest(**_make_manifest())
    bad_root["packs"][0]["blake3_root"] = "not-hex"
    with pytest.raises(ValueError, match="64 hex"):
        validate_mission_manifest(bad_root)


def test_fmd_v07_virtual_pace_range_pull_coalescing_and_delta_dedup(tmp_path: Path):
    """FMD-V07: Exact .zim.idx tile subset, 16 KiB alignment, delta dedup, zero .zip created."""
    idx_entries = [
        {"tile": "14/2648/5788", "offset": 1000, "length": 4000, "chunk_hash": _hex64("1")},
        {"tile": "14/2648/5789", "offset": 9000, "length": 3000, "chunk_hash": _hex64("2")},
        {"tile": "14/2649/5788", "offset": 32768, "length": 5000, "chunk_hash": _hex64("3")},
        {"tile": "14/9999/9999", "offset": 131072, "length": 8000, "chunk_hash": _hex64("4")},
    ]
    aoi_tiles = ["14/2648/5788", "14/2648/5789", "14/2649/5788", "14/2648/5788"]
    local_owned = {_hex64("2")}

    plan = plan_virtual_range_pull(idx_entries, aoi_tiles, local_chunk_hashes=local_owned)
    assert plan["zip_created"] is False
    assert plan["transfer_format"] == "bao_range_virtual"
    assert plan["chunk_size"] == BAO_CHUNK_GROUP_BYTES
    assert plan["tiles_requested"] == ["14/2648/5788", "14/2649/5788"]
    assert plan["tiles_skipped_local"] == ["14/2648/5789"]
    assert plan["chunks_skipped"] == 1
    assert plan["chunks_needed"] == 2
    assert plan["bytes_to_fetch"] == 2 * BAO_CHUNK_GROUP_BYTES
    assert plan["missing_ranges"] == [
        {"start": 0, "end": 16384, "length": 16384, "tiles": ["14/2648/5788"]},
        {"start": 32768, "end": 49152, "length": 16384, "tiles": ["14/2649/5788"]},
    ]
    assert plan["bytes_saved"] > 0
    assert list(tmp_path.glob("*.zip")) == []


def test_fmd_v11_smart_transport_selection_matrix():
    """FMD-V11: Canonical guided transport matrix for server, LAN, Android, and iOS."""
    srv = select_field_transport("server", on_shared_lan=False, has_cell_signal=False)
    assert srv["transport"] == "lan_direct"
    assert srv["requires_hotspot"] is False

    lan_android = select_field_transport("android", on_shared_lan=True, has_cell_signal=False)
    assert lan_android["transport"] == "lan_direct"
    assert lan_android["embed_wifi_tuple"] is False

    offgrid_android = select_field_transport("android", on_shared_lan=False, has_cell_signal=False)
    assert offgrid_android["transport"] == "android_local_only_hotspot"
    assert offgrid_android["embed_wifi_tuple"] is True
    assert offgrid_android["requires_cell_signal"] is False
    assert offgrid_android["fallback_http_path"] == "/drop"

    offgrid_ios = select_field_transport("ios", on_shared_lan=False, has_cell_signal=False)
    assert offgrid_ios["transport"] == "ios_guided_hotspot_or_multipeer"
    assert offgrid_ios["peer_fallback"] == "MultipeerConnectivity"
    assert offgrid_ios["personal_hotspot_available"] is False

    ios_cell = select_field_transport("ios", on_shared_lan=False, has_cell_signal=True)
    assert ios_cell["transport"] == "ios_guided_hotspot_or_multipeer"
    assert ios_cell["personal_hotspot_available"] is True


def test_fmd_v12_mobile_share_guardrails():
    """FMD-V12: 600s idle auto-stop and <20% battery cutoff unless charging."""
    ok = evaluate_mobile_share_guardrails(idle_seconds=120, battery_pct=65, charging=False)
    assert ok["allow_seeding"] is True
    assert ok["should_stop"] is False
    assert ok["reasons"] == []

    idle = evaluate_mobile_share_guardrails(idle_seconds=MOBILE_IDLE_AUTO_STOP_SECONDS, battery_pct=80, charging=True)
    assert idle["allow_seeding"] is False
    assert "idle_timeout_600s" in idle["reasons"]

    low_bat = evaluate_mobile_share_guardrails(idle_seconds=30, battery_pct=MOBILE_MIN_BATTERY_PCT - 1, charging=False)
    assert low_bat["allow_seeding"] is False
    assert "low_battery_under_20pct" in low_bat["reasons"]

    charging_low = evaluate_mobile_share_guardrails(idle_seconds=30, battery_pct=15, charging=True)
    assert charging_low["allow_seeding"] is True
    assert charging_low["should_stop"] is False
    assert "low_battery_charging" in charging_low["warnings"]


def test_cross_runtime_rust_ticket_tests_parity():
    """Cross-runtime parity gate executing Rust `ticket::tests` offline."""
    proc = subprocess.run(
        ["cargo", "test", "--offline", "ticket::tests"],
        cwd=RUST_CRATE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"cargo test failed:\n{proc.stdout}\n{proc.stderr}"
    assert "mission_qr_with_wifi_hotspot_and_pace_roundtrip ... ok" in proc.stdout
    assert "mission_manifest_v1_rejects_private_tracks_and_oversized_payload ... ok" in proc.stdout
