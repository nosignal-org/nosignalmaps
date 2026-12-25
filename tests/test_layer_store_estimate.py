"""Tests for Layer Store estimation API (`POST /api/mission/estimate`) and catalog preview endpoints."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import urllib.error
import urllib.request

import mercantile
import pytest

from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.storage.estimator import (
    FAT32_MAX_SINGLE_FILE_BYTES,
    estimate_layer_store_cart,
)


def _http_request(url: str, *, method: str = "GET", payload: dict | None = None) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


@pytest.fixture()
def mission_server_url(tmp_path: Path):
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    # Build spatially valid .zim.idx tile keys inside Yosemite Valley + 1 outside tile
    t12 = mercantile.tile(-119.55, 37.75, 12)
    t13 = mercantile.tile(-119.55, 37.75, 13)
    t14 = mercantile.tile(-119.55, 37.75, 14)
    t15 = mercantile.tile(-119.55, 37.75, 15)
    t12_out = mercantile.tile(-118.00, 36.00, 12)
    idx_payload = {
        "schema": "terrazim.idx.v1",
        "region": "us-ca-yosemite",
        "bounds": [-119.70, 37.65, -119.40, 37.85],
        "tiers": {
            "terrain-base": {
                f"12/{t12.x}/{t12.y}": [1024, 36000],
                f"13/{t13.x}/{t13.y}": [37024, 52000],
                f"12/{t12_out.x}/{t12_out.y}": [89024, 99999],
            },
            "terrain-lidar": {
                f"14/{t14.x}/{t14.y}": [189024, 41000],
                f"15/{t15.x}/{t15.y}": [230024, 29000],
            },
        },
    }
    (downloads_dir / "terrazim_us-ca-yosemite.zim.idx").write_text(json.dumps(idx_payload), encoding="utf-8")

    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir(parents=True, exist_ok=True)
    cfg = MissionServerConfig(
        tiles_dir=tiles_dir,
        downloads_dir=downloads_dir,
        cache_dir=tmp_path / "cache",
    )
    server = create_mission_server(host="127.0.0.1", port=0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def test_current_view_wide_triggers_uhd_and_wide_warnings():
    # ~100 km x 110 km bbox (> 10,000 km2) around Yosemite
    est = estimate_layer_store_cart(
        {
            "area_mode": "current_view",
            "bbox": [-120.1, 37.2, -119.0, 38.2],
            "buffer_km": 3.21869,
            "layers": [
                {"id": "terrain_base"},
                {"id": "terrain_lidar"},
                {"id": "terrain_uhd", "max_zoom": 17},
            ],
        }
    )
    assert est["schema"] == "nosignalmaps.mission-estimate.v1"
    assert est["area_mode"] == "current_view"
    assert est["area_km2"] > 10_000
    assert est["viewport_width_km"] > 90
    assert est["viewport_height_km"] > 100
    codes = {w["code"] for w in est["warnings"]}
    assert "current_view_too_wide" in codes
    assert "uhd_zoom_explosion" in codes
    assert "fat32_single_file_risk" in codes
    assert est["max_single_layer_bytes"] > FAT32_MAX_SINGLE_FILE_BYTES


def test_missing_dependency_warning():
    est = estimate_layer_store_cart(
        {
            "area_mode": "current_view",
            "bbox": [-119.62, 37.72, -119.56, 37.76],
            "layers": [{"id": "terrain_uhd", "max_zoom": 17}],
        }
    )
    dep_warnings = [w for w in est["warnings"] if w["code"] == "missing_dependency"]
    assert len(dep_warnings) == 1
    assert set(dep_warnings[0]["missing_layers"]) == {"terrain_base", "terrain_lidar"}


def test_pace_polygon_deduplication_saves_bytes():
    # Yosemite PACE pin + overlapping corridor polygon
    est = estimate_layer_store_cart(
        {
            "area_mode": "pace_polygon",
            "pace_pins": [{"lat": 37.7459, "lon": -119.5332, "label": "Primary"}],
            "pace_rings": ["P", "A", "C"],
            "polygon": [
                [-119.60, 37.70],
                [-119.45, 37.70],
                [-119.45, 37.82],
                [-119.60, 37.82],
                [-119.60, 37.70],
            ],
            "layers": [
                {"id": "terrain_base"},
                {"id": "terrain_lidar"},
                {"id": "trails_fed"},
                {"id": "terrain_uhd", "max_zoom": 17, "pace_rings": ["P"]},
            ],
        }
    )
    assert est["area_mode"] == "pace_polygon"
    assert est["dedup_saved_bytes"] > 0
    assert est["dedup_overlap_pct"] > 0
    assert est["full_region_total_bytes"] > est["total_bytes"]
    assert est["savings_vs_full_region_pct"] > 50.0


def test_full_region_mode_and_fat32_risk():
    est = estimate_layer_store_cart(
        {
            "area_mode": "full_region",
            "region_id": "us-ca",
            "layers": [
                {"id": "terrain_base"},
                {"id": "terrain_lidar"},
                {"id": "terrain_uhd", "max_zoom": 17},
                {"id": "streetzim"},
            ],
        }
    )
    assert est["area_mode"] == "full_region"
    assert est["total_bytes"] >= est["full_region_total_bytes"]
    codes = {w["code"] for w in est["warnings"]}
    assert "fat32_single_file_risk" in codes


def test_http_estimate_with_exact_zim_idx(mission_server_url: str):
    status, _, raw = _http_request(
        f"{mission_server_url}/api/mission/estimate",
        method="POST",
        payload={
            "area_mode": "polygon",
            "polygon": [
                [-119.65, 37.70],
                [-119.45, 37.70],
                [-119.45, 37.82],
                [-119.65, 37.82],
                [-119.65, 37.70],
            ],
            "layers": [
                {"id": "terrain_base"},
                {"id": "terrain_lidar"},
                {"id": "trails_fed"},
            ],
        },
    )
    assert status == 200
    body = json.loads(raw.decode("utf-8"))
    by_id = {item["id"]: item for item in body["layer_breakdown"]}
    assert by_id["terrain_base"]["source"] == "zim_idx_exact"
    # Outside tile (99999 B) must be excluded; only the two intersecting tiles + 32768 overhead count
    assert by_id["terrain_base"]["exact_bytes"] == (36000 + 52000 + 32768)
    assert by_id["terrain_lidar"]["source"] == "zim_idx_exact"
    assert by_id["terrain_lidar"]["exact_bytes"] == (41000 + 29000 + 32768)
    assert by_id["trails_fed"]["source"] == "analytical_calibrated"
    assert by_id["trails_fed"]["exact_bytes"] is None


def test_http_pace_polygon_exact_zim_idx_dedup(mission_server_url: str):
    status, _, raw = _http_request(
        f"{mission_server_url}/api/mission/estimate",
        method="POST",
        payload={
            "area_mode": "pace_polygon",
            "pace_pins": [{"lat": 37.75, "lon": -119.55}],
            "pace_rings": ["P", "A"],
            "polygon": [
                [-119.65, 37.70],
                [-119.45, 37.70],
                [-119.45, 37.82],
                [-119.65, 37.82],
                [-119.65, 37.70],
            ],
            "layers": [{"id": "terrain_base"}, {"id": "terrain_lidar"}],
        },
    )
    assert status == 200
    body = json.loads(raw.decode("utf-8"))
    assert body["dedup_saved_bytes"] == (36000 + 52000 + 41000 + 29000)
    assert body["dedup_overlap_pct"] > 0


def test_catalog_manifest_and_previews_security(mission_server_url: str):
    # 1. Manifest endpoint
    st, hdrs, raw = _http_request(f"{mission_server_url}/api/catalog/layers-manifest.json")
    assert st == 200
    assert "application/json" in hdrs.get("Content-Type", "")
    manifest = json.loads(raw.decode("utf-8"))
    assert manifest["schema"] == "nosignalmaps.layer-qa-manifest.v1"
    assert len(manifest["layers"]) == 20
    manifest_ids = {item["id"] for item in manifest["layers"]}
    assert {"streetzim", "routing-szci", "addresses-overture"}.issubset(manifest_ids)

    # 2. Valid WebP thumbnail
    st2, hdrs2, img_bytes = _http_request(f"{mission_server_url}/api/catalog/previews/01-world-base.webp")
    assert st2 == 200
    assert hdrs2.get("Content-Type") == "image/webp"
    assert img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP"

    # 3. Path traversal & invalid extension attempts blocked with 400
    for bad_path in (
        "/api/catalog/previews/..%2Flayers-manifest.json",
        "/api/catalog/previews/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
        "/api/catalog/previews/subdir/01-world-base.webp",
        "/api/catalog/previews/01-world-base.png",
        "/api/catalog/previews/.hidden.webp",
    ):
        st_bad, _, _ = _http_request(f"{mission_server_url}{bad_path}")
        assert st_bad == 400, f"Expected 400 for {bad_path}, got {st_bad}"

    # 4. Missing valid .webp returns 404
    st_missing, _, _ = _http_request(f"{mission_server_url}/api/catalog/previews/does-not-exist.webp")
    assert st_missing == 404
