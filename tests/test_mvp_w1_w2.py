from __future__ import annotations

import functools
import http.server
import io
import json
import socketserver
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Generator

import numpy as np
import pytest
from libzim.reader import Archive
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright

from terrazim.config import PILOT_TILES_DIR, VIEWER_DIR
from terrazim.fetch.trails import USFS_ROADS_URL, fetch_trails_and_fire_roads
from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.zim_index import build_zim_spatial_index, read_tile_by_zim_index

ROOT = Path(__file__).resolve().parents[1]
YOSEMITE_DIST_DIR = ROOT / "dist" / "yosemite"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        body = json.dumps(
            {
                "tile_count": 12,
                "area_km2": 1.25,
                "min_zoom": 8,
                "max_zoom": 15,
                "estimated_zim_bytes": 420000,
                "estimated_mbtiles_bytes": 240000,
                "estimated_kml_bytes": 4096,
                "estimated_zip_bytes": 650000,
                "estimated_build_seconds": 2.5,
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_webp_bytes(seed: int, *, uniform: bool = False) -> bytes:
    if uniform:
        arr = np.full((256, 256, 3), seed, dtype=np.uint8)
    else:
        rng = np.random.default_rng(seed)
        arr = rng.integers(0, 255, size=(256, 256, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", lossless=True, quality=100)
    return buf.getvalue()


def test_zim_spatial_index_exact_byte_offsets_and_no_pmtiles(tmp_path: Path) -> None:
    viewer_dir = tmp_path / "viewer_dist"
    viewer_dir.mkdir(parents=True)
    (viewer_dir / "index.html").write_text("<html><title>Test</title><body>ok</body></html>", encoding="utf-8")

    base_dir = tmp_path / "tiles" / "terrain-base" / "12" / "686"
    lidar_dir = tmp_path / "tiles" / "terrain-lidar" / "14" / "2747"
    base_dir.mkdir(parents=True)
    lidar_dir.mkdir(parents=True)

    dup_tile = _make_webp_bytes(55, uniform=True)
    uniq_tile = _make_webp_bytes(13, uniform=False)
    (base_dir / "1582.webp").write_bytes(dup_tile)
    (base_dir / "1583.webp").write_bytes(dup_tile)  # TileAliaser redirect
    (lidar_dir / "6336.webp").write_bytes(uniq_tile)

    zim_path = tmp_path / "sample.zim"
    res = pack_zim_archive(
        zim_path,
        ZimMetadata(),
        viewer_staging_dir=viewer_dir,
        terrain_base_dir=tmp_path / "tiles" / "terrain-base",
        terrain_lidar_dir=tmp_path / "tiles" / "terrain-lidar",
        pmtiles_path=None,
    )
    assert res["counts"]["pmtiles_bundled"] == 0

    idx_path = tmp_path / "sample.zim.idx"
    idx_data = build_zim_spatial_index(zim_path, idx_path)
    assert idx_path.is_file()
    assert idx_data["tile_count"] == 3
    assert "terrain-base" in idx_data["tiers"]
    assert "terrain-lidar" in idx_data["tiers"]

    arc = Archive(str(zim_path))
    for i in range(arc.all_entry_count):
        assert not arc.get_entry_by_id(i).path.endswith(".pmtiles")

    # Byte-exact match vs libzim (including redirected duplicate tile)
    assert read_tile_by_zim_index(zim_path, idx_data, "terrain-base", 12, 686, 1582) == dup_tile
    assert read_tile_by_zim_index(zim_path, idx_data, "terrain-base", 12, 686, 1583) == dup_tile
    assert read_tile_by_zim_index(zim_path, idx_data, "terrain-lidar", 14, 2747, 6336) == uniq_tile
    assert read_tile_by_zim_index(zim_path, idx_data, "terrain-lidar", 14, 0, 0) is None


def test_mission_slicer_api_parity_catalog_and_cache(tmp_path: Path) -> None:
    downloads_dir = tmp_path / "downloads"
    cache_dir = tmp_path / "cache"
    downloads_dir.mkdir(parents=True)
    cache_dir.mkdir(parents=True)

    # Place a small dummy ZIM + idx in downloads_dir
    viewer_dir = tmp_path / "v"
    viewer_dir.mkdir()
    (viewer_dir / "index.html").write_text("<html><title>Z</title></html>", encoding="utf-8")
    zim_file = downloads_dir / "terrazim_us-ca-yosemite.zim"
    pack_zim_archive(zim_file, ZimMetadata(), viewer_staging_dir=viewer_dir, pmtiles_path=None)
    build_zim_spatial_index(zim_file)

    tiles_source = YOSEMITE_DIST_DIR / "tiles"
    if not tiles_source.is_dir():
        tiles_source = PILOT_TILES_DIR
    if not (tiles_source / "terrain-base").is_dir():
        pytest.skip("No built Yosemite tiles available for slicer API test")

    cfg = MissionServerConfig(
        tiles_dir=tiles_source,
        viewer_dir=VIEWER_DIR / "dist",
        downloads_dir=downloads_dir,
        cache_dir=cache_dir,
        max_tiles=250,
    )
    server = create_mission_server(host="127.0.0.1", port=0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base_url = f"http://127.0.0.1:{port}"
        # 1. GET /api/catalog.json
        with urllib.request.urlopen(f"{base_url}/api/catalog.json") as resp:
            assert resp.status == 200
            cat = json.loads(resp.read().decode("utf-8"))
        assert cat["schema"] == "terrazim.catalog.v1"
        assert len(cat["packs"]) == 1
        assert cat["packs"][0]["filename"] == "terrazim_us-ca-yosemite.zim"
        assert cat["packs"][0]["idx_url"] == "/downloads/terrazim_us-ca-yosemite.zim.idx"

        # 2. POST /api/mission/estimate with bare polygon ring + shader_mode
        ring = [
            [-119.640, 37.728],
            [-119.620, 37.728],
            [-119.620, 37.742],
            [-119.640, 37.742],
        ]
        est_req = urllib.request.Request(
            f"{base_url}/api/mission/estimate",
            data=json.dumps({"polygon": ring, "shader_mode": "slope"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(est_req) as resp:
            assert resp.status == 200
            est = json.loads(resp.read().decode("utf-8"))
        assert est["tile_count"] > 0
        assert est["estimated_build_seconds"] >= 0.5
        assert est["estimated_zip_bytes"] > 0
        assert est["estimated_kml_bytes"] > 0

        # 3. POST /api/mission/slice with polygon + shader_mode="slope"
        slice_req = urllib.request.Request(
            f"{base_url}/api/mission/slice",
            data=json.dumps(
                {
                    "mission_name": "El Cap Polygon",
                    "polygon": ring,
                    "shader_mode": "slope",
                    "include_zim": False,
                    "include_mbtiles": True,
                    "include_kml": True,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(slice_req) as resp:
            assert resp.status == 200
            zip_bytes = resp.read()
            sha = resp.headers.get("X-TerraZIM-Sha256")
            assert sha and len(sha) == 64

        # 4. GET /api/mission/cache/<sha> returns identical cached ZIP
        with urllib.request.urlopen(f"{base_url}/api/mission/cache/{sha}") as resp:
            assert resp.status == 200
            assert resp.read() == zip_bytes

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base_url}/api/mission/cache/{'0' * 64}")
        assert exc_info.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_trails_preserves_open_for_use_to() -> None:
    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._p = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._p

    class _FakeSess:
        def get(self, url: str, params: dict[str, Any], timeout: int = 25) -> _FakeResp:
            if url == USFS_ROADS_URL and int(params.get("resultOffset", 0)) == 0:
                return _FakeResp(
                    {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "properties": {
                                    "NAME": "HEADWATERS RD",
                                    "ID": "475",
                                    "SURFACE_TYPE": "NAT - NATIVE MATERIAL",
                                    "OPER_MAINT_LEVEL": "2 - HIGH CLEARANCE VEHICLES",
                                    "OPENFORUSETO": "PUBLIC; SEASONAL 04/01-12/15",
                                },
                                "geometry": {
                                    "type": "LineString",
                                    "coordinates": [[-82.79, 35.29], [-82.78, 35.30]],
                                },
                            }
                        ],
                    }
                )
            return _FakeResp({"type": "FeatureCollection", "features": []})

    fc = fetch_trails_and_fire_roads((-82.82, 35.27, -82.76, 35.32), session=_FakeSess())
    roads = [f for f in fc["features"] if f["properties"].get("kind") == "fire_road"]
    assert len(roads) == 1
    assert roads[0]["properties"]["open_for_use_to"] == "PUBLIC; SEASONAL 04/01-12/15"


def test_w2_viewer_mobile_hud_atak_sync_qr_and_los_offline() -> None:
    total_bytes = sum(p.stat().st_size for p in (VIEWER_DIR / "dist").rglob("*") if p.is_file())
    assert total_bytes < 1_500_000, f"viewer/dist exceeded 1.5 MB: {total_bytes}"

    if not (YOSEMITE_DIST_DIR / "index.html").is_file():
        pytest.skip("dist/yosemite not built")

    handler = functools.partial(_QuietHandler, directory=str(YOSEMITE_DIST_DIR))
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    with _ReusableTCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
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
                context = browser.new_context(viewport={"width": 390, "height": 844})
                page: Page = context.new_page()

                def intercept(route: Route) -> None:
                    u = route.request.url
                    if u.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:")):
                        route.continue_()
                    else:
                        external_requests.append(u)
                        route.abort()

                page.route("**/*", intercept)
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))

                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load")
                page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
                page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

                # 1. Mobile bottom-sheet HUD verification on 390x844 (auto-collapsed map-first launch)
                sb_box = page.locator("#sidebar").bounding_box()
                assert sb_box is not None
                assert sb_box["y"] > 300, f"Expected bottom-sheet sidebar y > 300, got {sb_box}"
                assert sb_box["width"] >= 380
                assert sb_box["height"] < 80, f"Expected collapsed sidebar on mobile boot, got {sb_box}"

                # Toggle expands and re-collapses cleanly
                page.locator("#btn-sidebar-toggle").click()
                sb_expanded = page.locator("#sidebar").bounding_box()
                assert sb_expanded is not None and sb_expanded["height"] > 200
                page.locator("#btn-sidebar-toggle").click()
                sb_recollapsed = page.locator("#sidebar").bounding_box()
                assert sb_recollapsed is not None and sb_recollapsed["height"] < 80

                # 2. Synthetic terrazim:atak-sync CoT dispatch verification
                page.evaluate(
                    """() => window.dispatchEvent(new CustomEvent('terrazim:atak-sync', {
                        detail: {
                            cotMarkers: {
                                type: 'FeatureCollection',
                                features: [
                                    { type: 'Feature', properties: { uid: 'u1', callsign: 'ALPHA-1', cotType: 'a-f-G-U-C' }, geometry: { type: 'Point', coordinates: [-119.585, 37.738] } },
                                    { type: 'Feature', properties: { uid: 'u2', callsign: 'HOSTILE-1', cotType: 'a-h-G-U-C' }, geometry: { type: 'Point', coordinates: [-119.590, 37.736] } }
                                ]
                            }
                        }
                    }))"""
                )
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getTakCotCount()") == 2

                # 3. Mission QR generator verification
                qr_res = page.evaluate("() => window.__TERRAZIM_DEMO__.openMissionQr()")
                assert qr_res["uri"].startswith(("nosignalmaps://m?v=1&d=", "terrazim://m?v=1&d="))
                assert len(qr_res["uri"]) < 450
                assert qr_res["svgPresent"] is True
                assert page.locator("#mission-qr-svg svg").is_visible()

                # 4. k=4/3 + 60% Fresnel LOS profile verification
                los_res = page.evaluate(
                    "() => window.__TERRAZIM_DEMO__.runLosPreset('el_cap_half_dome', '915')"
                )
                assert los_res["svgPresent"] is True
                assert los_res["distanceKm"] > 5.0

                browser.close()
        finally:
            httpd.shutdown()

    assert external_requests == [], f"External requests detected: {external_requests}"
    assert console_errors == [], f"Console errors detected: {console_errors}"
    assert page_errors == [], f"Page errors detected: {page_errors}"
