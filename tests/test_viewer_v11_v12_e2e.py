"""E2E Playwright verification for Wave 3 Viewer UI wiring (v1.1/v1.2 M5-M9)."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import socketserver
import threading
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import mercantile
import numpy as np
import pytest
from libzim.reader import Archive
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright

from tests.test_streetzim_mvt_drape import build_sample_openmaptiles_pbf
from terrazim.config import VIEWER_DIR
from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.zim.imagery_pack import build_imagery_zim
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.trails_pack import build_trails_zim
from terrazim.zim.viewer_pack import MAX_DATA_ONLY_STUB_BYTES, pack_viewer_zim
from terrazim.zim.zim_index import build_zim_spatial_index


def _encode_terrain_rgb_ridge_webp() -> bytes:
    """Create a 256x256 Terrain-RGB WebP tile with a steep mountain ridge for shadow/elevation tests."""
    xs = np.linspace(0.0, 1.0, 256, dtype=np.float64)[None, :]
    ys = np.linspace(0.0, 1.0, 256, dtype=np.float64)[:, None]
    elev = 1400.0 + 1200.0 * np.exp(-((xs - 0.5) ** 2 + (ys - 0.5) ** 2) / 0.04)
    encoded = np.round((elev + 10000.0) * 10.0).astype(np.int64)
    r = ((encoded >> 16) & 0xFF).astype(np.uint8)
    g = ((encoded >> 8) & 0xFF).astype(np.uint8)
    b = (encoded & 0xFF).astype(np.uint8)
    rgb = np.stack([r, g, b], axis=-1)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def _solid_webp(color: tuple[int, int, int] = (50, 115, 70)) -> bytes:
    arr = np.full((256, 256, 3), color, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", quality=80)
    return buf.getvalue()


def _png_bytes_to_array(png_bytes: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png_bytes)).convert("RGB"), dtype=np.float32)


def _mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def _build_synthetic_streetzim(zim_path: Path, bbox: tuple[float, float, float, float], work_dir: Path) -> None:
    vtiles = work_dir / "streetzim_tiles"
    pbf = build_sample_openmaptiles_pbf()
    for z in (12, 13, 14):
        for t in mercantile.tiles(*bbox, [z]):
            p = vtiles / str(z) / str(t.x) / f"{t.y}.pbf"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(pbf)

    cfg = {
        "schema": "streetzim.map-config.v1",
        "project": "streetzim",
        "title": "StreetZIM Yosemite Vectors",
        "region": "us-ca-yosemite",
        "bounds": list(bbox),
        "center": [-119.585, 37.738],
        "minZoom": 12,
        "maxZoom": 14,
        "dataOnly": True,
        "sources": {"vector": "tiles/{z}/{x}/{y}.pbf"},
    }
    pack_zim_archive(
        zim_path,
        ZimMetadata(name="streetzim_us_ca", title="StreetZIM Yosemite"),
        vector_tiles_dir=vtiles,
        map_config=cfg,
        data_only=True,
        workers=1,
    )


def _setup_catalog_zims(tmp_path: Path) -> tuple[Path, Path, Path, dict[str, Any]]:
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True)
    bbox = (-119.65, 37.71, -119.54, 37.76)

    # 1. Standalone decoupled viewer ZIM (< 1.5 MB)
    viewer_zim = downloads_dir / "openmapzim_viewer.zim"
    pack_viewer_zim(VIEWER_DIR / "dist", viewer_zim, workers=1)

    # 2. Primary data-only TerraZIM archive with Terrain-RGB ridge tiles + POIs + Hydrography
    tiles_dir = tmp_path / "terrain_tiles"
    terrain_webp = _encode_terrain_rgb_ridge_webp()
    for tier, zooms in (("terrain-base", (12, 13)), ("terrain-lidar", (14,)), ("terrain-30m-compare", (14,))):
        for z in zooms:
            for t in mercantile.tiles(*bbox, [z]):
                p = tiles_dir / tier / str(z) / str(t.x) / f"{t.y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(terrain_webp)

    data_dir = tmp_path / "terrain_data"
    data_dir.mkdir()
    (data_dir / "backcountry_pois.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "El Capitan", "kind": "peak", "elev_m": 2307},
                        "geometry": {"type": "Point", "coordinates": [-119.6377, 37.7341]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "hydrography.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "metadata": {"flowline_count": 1, "waterbody_count": 0},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "Merced River", "kind": "river"},
                        "geometry": {"type": "LineString", "coordinates": [[-119.62, 37.725], [-119.56, 37.742]]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    terrain_cfg = {
        "schema": "terrazim.map-config.v1",
        "project": "terrazim",
        "region": "us-ca-yosemite",
        "title": "TerraZIM Yosemite 1m LiDAR",
        "bounds": list(bbox),
        "center": [-119.585, 37.738],
        "zoom": 13.5,
        "minZoom": 12,
        "maxZoom": 16,
        "lidarMinZoom": 14,
        "lidarMaxZoom": 14,
        "baseMaxZoom": 13,
        "dataOnly": True,
        "losPresets": [
            {
                "id": "el_cap_half_dome",
                "label": "El Capitan → Half Dome (LOS)",
                "a": [-119.6377, 37.7341],
                "b": [-119.5550, 37.7450],
            }
        ],
        "sources": {
            "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
            "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
            "terrainCompare30m": "tiles/terrain-30m-compare/{z}/{x}/{y}.webp",
            "backcountryPois": "data/backcountry_pois.geojson",
            "hydrography": "data/hydrography.geojson",
        },
    }
    terrain_zim = downloads_dir / "terrazim_us-ca-yosemite.zim"
    pack_zim_archive(
        terrain_zim,
        ZimMetadata(name="terrazim_us-ca-yosemite", title="Yosemite 1m LiDAR"),
        terrain_base_dir=tiles_dir / "terrain-base",
        terrain_lidar_dir=tiles_dir / "terrain-lidar",
        terrain_compare_dir=tiles_dir / "terrain-30m-compare",
        data_dir=data_dir,
        map_config=terrain_cfg,
        data_only=True,
        workers=1,
    )
    build_zim_spatial_index(terrain_zim)

    # 3. Trails ZIM with MVUM closed / out-of-season roads + trails_graph.json
    trails_fc = {
        "type": "FeatureCollection",
        "metadata": {"trail_count": 2, "fire_road_count": 2, "highway_count": 0},
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "Valley Loop Trail", "ref": "TR01", "kind": "trail", "source": "USFS"},
                "geometry": {"type": "LineString", "coordinates": [[-119.605, 37.738], [-119.585, 37.738]]},
            },
            {
                "type": "Feature",
                "properties": {"name": "Mist Spur", "ref": "TR02", "kind": "trail", "source": "USFS"},
                "geometry": {"type": "LineString", "coordinates": [[-119.585, 37.738], [-119.565, 37.742]]},
            },
            {
                "type": "Feature",
                "properties": {
                    "name": "Closed Timber Spur",
                    "ref": "FS 120",
                    "kind": "fire_road",
                    "surface": "Native",
                    "maint_level": "1 - BASIC CUSTODIAL CARE (CLOSED)",
                    "open_season": "Seasonal",
                    "vehicle_class": "Administrative Only",
                    "level1_closed": True,
                    "out_of_season": False,
                    "source": "USFS",
                },
                "geometry": {"type": "LineString", "coordinates": [[-119.595, 37.734], [-119.575, 37.734]]},
            },
            {
                "type": "Feature",
                "properties": {
                    "name": "Seasonal Fire Rd",
                    "ref": "FS 475",
                    "kind": "fire_road",
                    "surface": "Gravel",
                    "maint_level": "2 - HIGH CLEARANCE VEHICLES",
                    "open_season": "05/01-10/15",
                    "vehicle_class": "High-Clearance Vehicles",
                    "level1_closed": False,
                    "out_of_season": True,
                    "source": "USFS",
                },
                "geometry": {"type": "LineString", "coordinates": [[-119.600, 37.743], [-119.575, 37.743]]},
            },
        ],
    }
    build_trails_zim(
        "us-ca-yosemite",
        dist_dir=tmp_path / "trails_dist",
        zim_path=downloads_dir / "terrazim_trails_us-ca-yosemite.zim",
        trails_data=trails_fc,
        data_only=True,
    )

    # 4. Imagery ZIM
    img_tiles = tmp_path / "imagery_tiles"
    img_webp = _solid_webp((44, 108, 66))
    for z in (12, 13, 14):
        for t in mercantile.tiles(*bbox, [z]):
            ip = img_tiles / str(z) / str(t.x) / f"{t.y}.webp"
            ip.parent.mkdir(parents=True, exist_ok=True)
            ip.write_bytes(img_webp)
    build_imagery_zim(
        "us-ca-yosemite",
        bbox=bbox,
        dist_dir=tmp_path / "imagery_dist",
        zim_path=downloads_dir / "terrazim_imagery_us-ca-yosemite.zim",
        tiles_dir=img_tiles,
        min_zoom=12,
        max_zoom=14,
        data_only=True,
    )

    # 5. StreetZIM MVT sibling ZIM
    _build_synthetic_streetzim(downloads_dir / "streetzim_us_ca.zim", bbox, tmp_path)

    mock_alerts = {
        "schema": "terrazim.alerts.v1",
        "wildfires": [{"name": "Bridalveil Prescribed Burn"}],
        "closures": [{"title": "05-16-00-01"}],
        "forest_orders": [],
        "counts": {"wildfires": 1, "closures": 1, "forest_orders": 0},
    }
    return downloads_dir, tiles_dir, terrain_zim, mock_alerts


def test_viewer_v11_v12_full_e2e_over_catalog_and_opds(tmp_path: Path) -> None:
    viewer_dist = VIEWER_DIR / "dist"
    assert (viewer_dist / "index.html").is_file(), "viewer/dist must be built before E2E"
    dist_bytes = sum(p.stat().st_size for p in viewer_dist.rglob("*") if p.is_file())
    assert dist_bytes < 1_500_000, f"viewer/dist size {dist_bytes} >= 1,500,000 B"

    downloads_dir, tiles_dir, terrain_zim, mock_alerts = _setup_catalog_zims(tmp_path)
    seed_sha_before = hashlib.sha256(terrain_zim.read_bytes()).hexdigest()

    cfg = MissionServerConfig(
        tiles_dir=tiles_dir,
        viewer_dir=viewer_dist,
        downloads_dir=downloads_dir,
        cache_dir=tmp_path / "cache",
        max_tiles=250,
        max_bullseye_tiles=25000,
        workers=1,
        alerts_fetcher=lambda _bbox: mock_alerts,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        base_url = f"http://127.0.0.1:{port}"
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
            context = browser.new_context(viewport={"width": 1280, "height": 840}, accept_downloads=True)
            page: Page = context.new_page()

            def intercept_route(route: Route) -> None:
                url = route.request.url
                if url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:")):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", intercept_route)
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            # 1. Serve openmapzim_viewer.zim via /content/openmapzim_viewer/index.html & discover via /api/catalog.json
            page.goto(f"{base_url}/content/openmapzim_viewer/index.html", wait_until="load")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

            # Verify primary Terrain-RGB rebinding + Layer Composer discovery
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveTerrainBaseUrl()").endswith(
                "/content/terrazim_us-ca-yosemite/"
            )
            entries = page.evaluate("() => window.__TERRAZIM_DEMO__.getCatalogEntries()")
            kinds = {e["layerKind"] for e in entries}
            assert {"terrazim", "streetzim", "trails", "imagery"}.issubset(kinds)
            assert page.locator("#layer-composer-group").is_visible()

            # 2. Layer Picker combination toggles:
            # 2a. StreetZIM alone
            page.get_by_test_id("composer-layer-terrazim_us-ca-yosemite").uncheck()
            page.get_by_test_id("composer-layer-terrazim_trails_us-ca-yosemite").uncheck()
            page.get_by_test_id("composer-layer-terrazim_imagery_us-ca-yosemite").uncheck()
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-relief-layer')") == "none"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('streetzim-roads')") == "visible"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-path')") == "none"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-imagery-layer')") == "none"

            # 2b. StreetZIM + TerraZIM 3D
            page.get_by_test_id("composer-layer-terrazim_us-ca-yosemite").check()
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-relief-layer')") == "visible"
            page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(55, 10, [-119.585, 37.738], 13.5)")
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True

            # 2c. Trails + Imagery
            page.get_by_test_id("composer-layer-terrazim_trails_us-ca-yosemite").check()
            page.get_by_test_id("composer-layer-terrazim_imagery_us-ca-yosemite").check()
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-path')") == "visible"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-imagery-layer')") == "visible"

            # Reset pitch flat for crisp visual checks
            page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(0, 0, [-119.585, 37.738], 13.5)")
            page.get_by_test_id("composer-layer-terrazim_imagery_us-ca-yosemite").uncheck()

            # 3. Cast Mountain Shadows (in Advanced controls; default OFF -> ON produces visual delta)
            page.get_by_test_id("btn-ui-mode-advanced").click()
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getCastShadows()") is False
            assert page.get_by_test_id("toggle-cast-shadows").is_checked() is False
            page.evaluate("() => window.__TERRAZIM_DEMO__.setSun(300, 12, 2.5)")
            no_shadow_arr = _png_bytes_to_array(page.screenshot(type="png"))
            page.get_by_test_id("toggle-cast-shadows").check()
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getCastShadows()") is True
            shadow_arr = _png_bytes_to_array(page.screenshot(type="png"))
            assert _mean_abs_diff(no_shadow_arr, shadow_arr) > 0.2
            page.get_by_test_id("toggle-cast-shadows").uncheck()

            # 4. NOAA Solar Controls + manual override
            solar_am = page.evaluate("() => window.__TERRAZIM_DEMO__.setSolarDateTime('2026-06-21', 540)")
            assert "Rise" in solar_am["readout"] and "Daylight" in solar_am["readout"]
            assert 60 <= solar_am["azimuthDeg"] <= 140
            solar_pm = page.evaluate("() => window.__TERRAZIM_DEMO__.setSolarDateTime('2026-06-21', 960)")
            assert 220 <= solar_pm["azimuthDeg"] <= 300
            page.get_by_test_id("btn-solar-now").click()
            # Manual Azimuth override intact
            page.locator("#input-sun-az").fill("180")
            page.locator("#input-sun-az").dispatch_event("input")
            assert page.locator("#val-sun-az").inner_text() == "180°"

            # 5. Dim Night & Red-Light OLED Mode + Battery Saver
            page.get_by_test_id("btn-theme-dim-night").click()
            assert page.evaluate("() => document.body.classList.contains('theme-dim-night')") is True
            dim_bg = page.evaluate("() => getComputedStyle(document.getElementById('sidebar')).backgroundColor")
            assert dim_bg == "rgb(0, 0, 0)"

            page.get_by_test_id("btn-theme-red-light").click()
            assert page.evaluate("() => document.body.classList.contains('theme-red-light')") is True
            red_styles = page.evaluate(
                "() => ({ bg: getComputedStyle(document.getElementById('sidebar')).backgroundColor, "
                "bf: getComputedStyle(document.getElementById('sidebar')).backdropFilter })"
            )
            assert red_styles["bg"] == "rgb(0, 0, 0)"
            assert red_styles["bf"] == "none"

            # Battery Saver disables continuous 3D terrain extrusion
            page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(45, 0)")
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True
            page.get_by_test_id("toggle-battery-saver").check()
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() === null") is True
            page.get_by_test_id("toggle-battery-saver").uncheck()
            page.get_by_test_id("btn-theme-day").click()
            page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(0, 0, [-119.585, 37.738], 13.8)")

            # 6. MVUM closed-road styling + click popup
            assert (
                page.evaluate("() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('terrazim-trails-fireroad-closed-overlay'))")
                is True
            )
            pt = page.evaluate(
                "() => { const p = window.__TERRAZIM_DEMO__.map.project([-119.585, 37.734]); return { x: p.x, y: p.y }; }"
            )
            page.mouse.click(pt["x"], pt["y"])
            popup_html = page.locator(".maplibregl-popup-content").inner_html()
            assert "CLOSED (USFS Level 1)" in popup_html
            assert "Administrative Only" in popup_html
            page.locator(".maplibregl-popup-close-button").click()

            # 7. A* Route Planner (precomputed trails_graph.json) + .gpx/.kml export
            page.get_by_test_id("btn-route-toggle").click()
            assert "Graph" in page.get_by_test_id("route-graph-pill").inner_text()
            route_res = page.evaluate(
                "() => window.__TERRAZIM_DEMO__.planRoute(["
                "{ lon: -119.605, lat: 37.738, mode: 'snap-to-trail', label: 'Start' },"
                "{ lon: -119.565, lat: 37.742, mode: 'snap-to-trail', label: 'Goal' }"
                "])"
            )
            assert route_res is not None
            assert route_res["svgPresent"] is True
            assert route_res["distanceKm"] > 2.0
            assert route_res["legs"][0]["snappedToTrail"] is True
            gpx_txt = page.evaluate("() => window.__TERRAZIM_DEMO__.exportRouteFormat('gpx')")
            kml_txt = page.evaluate("() => window.__TERRAZIM_DEMO__.exportRouteFormat('kml')")
            assert "<gpx" in gpx_txt and "<trkpt" in gpx_txt
            assert "<kml" in kml_txt and "<Placemark>" in kml_txt
            page.locator("#btn-route-close").click()

            # 8. Bullseye mode + Kiwix Mobile bundle_viewer toggle + include_alerts slice
            page.get_by_test_id("btn-mission-pack").click()
            page.locator("#chk-bullseye-mode").check()
            page.evaluate(
                "() => { const b = window.__TERRAZIM_DEMO__.getBullseyeController(); "
                "b.addPin(-119.585, 37.738, 'primary', 'HQ'); "
                "b.addPin(-119.610, 37.734, 'alternate', 'LZ'); }"
            )
            page.locator("#chk-bullseye-uhd").check()
            page.get_by_test_id("chk-mission-bundle-viewer").uncheck()
            page.get_by_test_id("chk-mission-alerts").check()

            payload = page.evaluate("() => window.__TERRAZIM_DEMO__.getMissionSlicePayload()")
            assert payload["bundle_viewer"] is False
            assert payload["include_alerts"] is True
            assert payload["uhd_topup"] is True
            assert len(payload["locations"]) == 2
            assert "terrazim_us-ca-yosemite.zim" in payload["archives"]

            # Disable live USGS uhd_topup before slicing in 100% air-gapped E2E mode
            page.locator("#chk-bullseye-uhd").uncheck()
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getMissionSlicePayload().uhd_topup") is False

            with page.expect_download() as dl_info:
                page.get_by_test_id("btn-mission-slice").click()
            dl = dl_info.value
            dl_path = tmp_path / "sliced_bullseye.zip"
            dl.save_as(str(dl_path))
            with zipfile.ZipFile(dl_path, "r") as zf:
                names = set(zf.namelist())
                assert "alerts/nifc_forest_alerts.json" in names
                m_meta = json.loads(zf.read("terrazim_mission.json"))
                assert m_meta["mode"] == "bullseye"
                assert m_meta["bundle_viewer"] is False
                assert m_meta["include_alerts"] is True
                zim_names = [n for n in names if n.endswith(".zim")]
                assert len(zim_names) == 1
                sliced_zim = tmp_path / "sliced_mission.zim"
                sliced_zim.write_bytes(zf.read(zim_names[0]))
                s_arc = Archive(str(sliced_zim))
                assert len(bytes(s_arc.get_entry_by_path("index.html").get_item().content)) < MAX_DATA_ONLY_STUB_BYTES
            page.locator("#btn-mission-close").click()

            # 9. IndexedDB/OPFS personal track persistence across page reload
            trk = page.evaluate("() => window.__TERRAZIM_DEMO__.createPersonalTrack('Half Dome Recon', 'Dry creek')")
            trk = page.evaluate(
                "([id]) => window.__TERRAZIM_DEMO__.addPersonalTrackPoint(id, -119.585, 37.738)",
                [trk["id"]],
            )
            trk = page.evaluate(
                "([id]) => window.__TERRAZIM_DEMO__.addPersonalWaypoint(id, -119.580, 37.740, 'Camp 1', 'Flat bench')",
                [trk["id"]],
            )
            assert trk["points"][0]["elevM"] is not None and trk["points"][0]["elevM"] > 1300
            trk_gpx = page.evaluate("([id]) => window.__TERRAZIM_DEMO__.exportPersonalTrack(id, 'gpx')", [trk["id"]])
            assert "<trkpt" in trk_gpx and "<ele>" in trk_gpx and "Camp 1" in trk_gpx

            page.reload(wait_until="load")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
            persisted = page.evaluate("() => window.__TERRAZIM_DEMO__.listPersonalTracks()")
            assert len(persisted) == 1
            assert persisted[0]["name"] == "Half Dome Recon"
            assert len(persisted[0]["points"]) == 1
            assert len(persisted[0]["waypoints"]) == 1

            # 10. OPDS /catalog/v2/entries XML discovery test
            class OpdsProxyHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: object) -> None:
                    pass

                def do_GET(self) -> None:
                    path = urlparse(self.path).path
                    if path == "/api/catalog.json":
                        body = json.dumps({"schema": "terrazim.catalog.v1", "packs": []}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/catalog/v2/entries":
                        feed = (
                            '<?xml version="1.0" encoding="UTF-8"?>'
                            '<feed xmlns="http://www.w3.org/2005/Atom">'
                            '<entry><id>urn:uuid:1</id><title>OpenMapZIM Field Viewer</title>'
                            '<link rel="alternate" type="text/html" href="/content/openmapzim_viewer/index.html"/></entry>'
                            '<entry><id>urn:uuid:2</id><title>TerraZIM Yosemite 1m LiDAR</title>'
                            '<link rel="alternate" type="text/html" href="/content/terrazim_us-ca-yosemite/index.html"/></entry>'
                            '<entry><id>urn:uuid:3</id><title>StreetZIM Yosemite Vectors</title>'
                            '<link rel="alternate" type="text/html" href="/content/streetzim_us_ca/index.html"/></entry>'
                            "</feed>"
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/atom+xml; charset=utf-8")
                        self.send_header("Content-Length", str(len(feed)))
                        self.end_headers()
                        self.wfile.write(feed)
                        return
                    if path.startswith("/content/"):
                        rest = path.removeprefix("/content/")
                        aid, _, ep = rest.partition("/")
                        zpath = downloads_dir / f"{unquote(aid)}.zim"
                        if zpath.is_file():
                            arc = Archive(str(zpath))
                            ep_clean = unquote(ep) or "index.html"
                            if arc.has_entry_by_path(ep_clean):
                                ent = arc.get_entry_by_path(ep_clean)
                                while ent.is_redirect:
                                    ent = ent.get_redirect_entry()
                                item = ent.get_item()
                                data = bytes(item.content)
                                self.send_response(200)
                                self.send_header("Content-Type", item.mimetype or "application/octet-stream")
                                self.send_header("Content-Length", str(len(data)))
                                self.end_headers()
                                self.wfile.write(data)
                                return
                    self.send_response(404)
                    self.end_headers()

            class ReusableOpds(socketserver.ThreadingTCPServer):
                allow_reuse_address = True
                daemon_threads = True

            with ReusableOpds(("127.0.0.1", 0), OpdsProxyHandler) as opds_srv:
                opds_port = opds_srv.server_address[1]
                opds_thr = threading.Thread(target=opds_srv.serve_forever, daemon=True)
                opds_thr.start()
                try:
                    opds_page = context.new_page()
                    opds_page.route("**/*", intercept_route)
                    opds_page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    opds_page.on("pageerror", lambda e: page_errors.append(str(e)))
                    opds_page.goto(f"http://127.0.0.1:{opds_port}/content/openmapzim_viewer/index.html", wait_until="load")
                    opds_page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
                    opds_page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
                    assert opds_page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveTerrainBaseUrl()").endswith(
                        "/content/terrazim_us-ca-yosemite/"
                    )
                    opds_entries = opds_page.evaluate("() => window.__TERRAZIM_DEMO__.getCatalogEntries()")
                    assert {"terrazim", "streetzim"}.issubset({e["layerKind"] for e in opds_entries})
                finally:
                    opds_srv.shutdown()

            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()

    seed_sha_after = hashlib.sha256(terrain_zim.read_bytes()).hexdigest()
    assert seed_sha_before == seed_sha_after
    assert external_requests == [], f"External requests detected: {external_requests}"
    assert console_errors == [], f"Console errors detected: {console_errors}"
    assert page_errors == [], f"Page errors detected: {page_errors}"
