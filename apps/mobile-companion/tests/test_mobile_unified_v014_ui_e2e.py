"""
Playwright E2E validation for Mobile Companion v0.1.4 Unified Gaia/onX UI parity:
  - Unified 5-mode floating View Dock (`Streets | Topo | 3D Hybrid | 3D LiDAR | Marine`)
  - Day-first default across launch, all 5 view modes, and all activity profiles (never auto-OLED)
  - Zero UI overlaps & >=44px right-rail touch targets on 390x844 (iPhone) and 1024x768 (iPad)
  - MapLibre GL JS 6.23.1 native GPU relief (`color-relief` + `hillshade`, zero CPU relief raster)
  - Composite multi-MarineZIM ENC mounting (largest-bbox-first -> smallest-bbox-on-top)
  - MVT Trails OOM guard (prefers tiles/{z}/{x}/{y}.pbf and never fetches trails_roads.geojson)
  - Canonical layer z-order (S-102 marine relief above flat street water, below roads & ENC soundings)
  - Live download progress pill (`MB/s`, `%`, `LAN` / `P2P` / `R2` source badges)
"""

from __future__ import annotations

import http.server
import json
import mimetypes
import os
import socketserver
import threading
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest
from playwright.sync_api import sync_playwright

APP_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = APP_ROOT / "dist"

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\x900P\x01"
    b"\x00\x00\xd0\x00m\x98|\xcea\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture(scope="module")
def unified_mobile_server():
    if not (DIST_DIR / "index.html").exists():
        pytest.skip("apps/mobile-companion/dist not built — run `npm run build` first")

    requested_paths: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_GET(self):  # noqa: N802
            path = urlparse(self.path).path
            requested_paths.append(path)

            if path == "/api/catalog.json":
                body = json.dumps({"schema": "nosignal.catalog.v1", "packs": []}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/catalog/v2/entries":
                body = b'<?xml version="1.0" encoding="utf-8"?><feed></feed>'
                self.send_response(200)
                self.send_header("Content-Type", "application/atom+xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/content/nosignal_trails_osm_us_fl/map-config.json":
                body = json.dumps({
                    "schema": "terrazim.trails-config.v1",
                    "title": "Florida · OSM Trails",
                    "bounds": [-87.63, 24.5, -80.03, 31.0],
                    "counts": {"hiking_trails": 512000, "fire_roads": 140000, "highways": 126291},
                    "sources": {
                        "tiles": "tiles/{z}/{x}/{y}.pbf",
                        "trails": "data/trails_roads.geojson",
                    },
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path.startswith("/content/") and path.endswith("/map-config.json"):
                body = json.dumps({
                    "schema": "openmapzim.map-config.v1",
                    "sources": {"vector": "tiles/{z}/{x}/{y}.pbf"},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path.startswith("/content/") and (path.endswith(".png") or path.endswith(".webp")):
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(_TINY_PNG)))
                self.end_headers()
                self.wfile.write(_TINY_PNG)
                return

            if path.startswith("/content/") and path.endswith(".geojson"):
                body = b'{"type":"FeatureCollection","features":[]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path.startswith("/content/") and path.endswith(".pbf"):
                self.send_response(204)
                self.end_headers()
                return

            rel = unquote(path.lstrip("/")) or "index.html"
            target = (DIST_DIR / rel).resolve()
            if not target.is_file():
                self.send_error(404)
                return
            data = target.read_bytes()
            ctype, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif target.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif target.suffix == ".html":
                ctype = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class ReuseServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    srv = ReuseServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}", requested_paths
    srv.shutdown()
    srv.server_close()


def _install_native_bridge_script(archives: list[dict]) -> str:
    archives_json = json.dumps(archives)
    return f"""
    const __ARCHIVES = {archives_json};
    const NoSignalNative = {{
      async startLoopbackServer() {{
        return {{ loopbackBaseUrl: location.origin, archiveCount: __ARCHIVES.length, libzimLinked: true, rustZimEngine: true, archives: __ARCHIVES }};
      }},
      async getLoopbackStatus() {{
        return {{ loopbackBaseUrl: location.origin, archiveCount: __ARCHIVES.length, libzimLinked: true, rustZimEngine: true, archives: __ARCHIVES }};
      }},
      async listRegisteredZims() {{ return {{ archives: __ARCHIVES }}; }},
      async getDeviceStorageInfo() {{
        return {{ availableBytes: 32e9, totalBytes: 128e9, safeReserveBytes: 2e9, isFat32: false, maxSingleFileBytes: 128e9, volumeLabel: 'iPhone' }};
      }},
      async getNetworkStatus() {{
        return {{ connectionType: 'wifi', isExpensive: false, isConstrained: false, isMetered: false, connected: true, downlinkMbps: 100 }};
      }},
      async getCachedSeedBootstrap() {{ return {{ cached: false }}; }},
      async getTrackRecordingStatus() {{ return {{ recording: false, pointCount: 0, durationSeconds: 0, distanceMeters: 0 }}; }},
      async getMeshNodeStatus() {{ return {{ running: false, endpointId: '', relayMode: 'default', peerCount: 0, advertisedBlobs: 0 }}; }},
      async getDropStatus() {{ return {{ active: false, transport: 'none', sessionCount: 0 }}; }},
      async getPrivateSyncStatus() {{ return {{ configured: false, lastSyncIso: null }}; }},
      async getBackgroundSyncStatus() {{ return {{ enabled: false, wifiOnly: true }}; }},
      async listSafDirectories() {{ return {{ directories: [] }}; }},
      async getActiveDownloadCount() {{ return {{ count: 0 }}; }},
    }};
    window.CapacitorPlatforms = {{
      currentPlatform: {{ name: 'ios', getPlatform: () => 'ios', isNativePlatform: () => true }},
    }};
    window.Capacitor = {{
      PluginHeaders: [{{
        name: 'NoSignalNative',
        methods: Object.keys(NoSignalNative).map((name) => ({{ name, rtype: 'promise' }})),
      }}],
      Plugins: {{ NoSignalNative }},
      nativePromise: async (plugin, method, opts) => {{
        if (plugin === 'NoSignalNative' && typeof NoSignalNative[method] === 'function') {{
          return await NoSignalNative[method](opts || {{}});
        }}
        return {{}};
      }},
      nativeCallback: () => '0',
    }};
    """


def _mock_tampa_archives() -> list[dict]:
    return [
        {
            "archiveId": "openmapzim_world_base",
            "filename": "openmapzim_world_base.zim",
            "title": "World Base Map",
            "bounds": [-180.0, -85.0511, 180.0, 85.0511],
            "tiers": ["basemap"],
            "tierZooms": {"basemap": [0, 6]},
            "layerKind": "basemap",
            "sizeBytes": 11_900_000,
        },
        {
            "archiveId": "terrazim_us_fl",
            "filename": "terrazim_us_fl.zim",
            "title": "Florida 1m LiDAR",
            "bounds": [-87.63, 24.5, -80.03, 31.0],
            "tiers": ["terrain-base", "terrain-lidar"],
            "tierZooms": {"terrain-base": [8, 13], "terrain-lidar": [14, 15]},
            "layerKind": "terrazim",
            "sizeBytes": 500_000_000,
        },
        {
            "archiveId": "nosignal_imagery_us_fl",
            "filename": "nosignal_imagery_us_fl_z13.zim",
            "title": "Florida Satellite",
            "bounds": [-87.63, 24.5, -80.03, 31.0],
            "tiers": ["imagery"],
            "tierZooms": {"imagery": [8, 13]},
            "layerKind": "imagery",
            "sizeBytes": 800_000_000,
        },
        {
            "archiveId": "nosignal_streets_us_fl",
            "filename": "nosignal_streets_us_fl.zim",
            "title": "Florida OSM Streets",
            "bounds": [-87.63, 24.5, -80.03, 31.0],
            "tiers": ["streetzim"],
            "tierZooms": {"streetzim": [0, 14]},
            "layerKind": "streetzim",
            "sizeBytes": 140_000_000,
        },
        {
            "archiveId": "nosignal_trails_osm_us_fl",
            "filename": "nosignal_trails_osm_us_fl.zim",
            "title": "Florida OSM Trails (MVT)",
            "bounds": [-87.63, 24.5, -80.03, 31.0],
            "tiers": ["trails"],
            "layerKind": "trails",
            "sizeBytes": 986_000_000,
        },
        {
            "archiveId": "marinezim_na_canada_mexico",
            "filename": "marinezim_na_canada_mexico_20261215.zim",
            "title": "MarineZIM Canada & Mexico",
            "bounds": [-141.0, 14.5, -52.0, 62.0],
            "tiers": ["marine-enc"],
            "tierZooms": {"marine-enc": [0, 14]},
            "layerKind": "marinezim",
            "sizeBytes": 200_000_000,
        },
        {
            "archiveId": "marinezim_us_gulf",
            "filename": "marinezim_us_gulf_20261214.zim",
            "title": "MarineZIM US Gulf",
            "bounds": [-97.8, 25.8, -82.5, 31.0],
            "tiers": ["marine-enc", "marine-bathy"],
            "tierZooms": {"marine-enc": [0, 15], "marine-bathy": [0, 13]},
            "layerKind": "marinezim",
            "sizeBytes": 180_000_000,
        },
        {
            "archiveId": "marinezim_us_se_fl_keys",
            "filename": "marinezim_us_se_fl_keys_20261214.zim",
            "title": "MarineZIM FL & Keys",
            "bounds": [-83.6, 24.3, -79.8, 28.6],
            "tiers": ["marine-enc", "marine-s102"],
            "tierZooms": {"marine-enc": [0, 15], "marine-s102": [14, 17]},
            "layerKind": "marinezim",
            "sizeBytes": 160_000_000,
        },
    ]


def _boxes_overlap(a: dict, b: dict, margin: float = 1.0) -> bool:
    return not (
        a["x"] + a["width"] <= b["x"] + margin
        or b["x"] + b["width"] <= a["x"] + margin
        or a["y"] + a["height"] <= b["y"] + margin
        or b["y"] + b["height"] <= a["y"] + margin
    )


@pytest.mark.parametrize(
    "label,width,height",
    [
        ("iphone", 390, 844),
        ("ipad", 1024, 768),
    ],
)
def test_mobile_unified_5mode_dock_gpu_relief_day_first_and_zero_overlaps(
    unified_mobile_server: tuple[str, list[str]],
    label: str,
    width: int,
    height: int,
) -> None:
    base_url, requested_paths = unified_mobile_server
    requested_paths.clear()
    shot_dir = os.environ.get("MOBILE_SCREENSHOT_DIR")
    page_errors: list[str] = []
    console_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-webgl",
                "--ignore-gpu-blocklist",
            ],
        )
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page.add_init_script(_install_native_bridge_script(_mock_tampa_archives()))
        page.route(
            "**/*",
            lambda r: r.continue_()
            if r.request.url.startswith((base_url, "data:", "blob:"))
            else r.abort(),
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )

        page.goto(f"{base_url}/?offline=1", wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector('[data-testid="mobile-view-dock"]', timeout=15_000)
        page.wait_for_function(
            "() => Boolean(window.__nosignalCompanion && window.__nosignalCompanion.getMountedMarineEncIds().length === 3)",
            timeout=15_000,
        )
        page.wait_for_timeout(350)

        # 1. Day-first launch & collapsed drawers (90%+ pure full-bleed map canvas!)
        assert page.get_attribute("body", "data-theme") == "day"
        assert page.get_attribute("body", "data-oled-mode") == "false"
        assert page.locator("#bottom-sheet").is_hidden()
        assert page.locator("#layers-panel").is_hidden()

        # 2. MapLibre 6.23.1 native GPU relief active & ZERO 460MB trails_roads.geojson fetch!
        assert page.evaluate("() => window.__nosignalCompanion.getGpuReliefActive()") is True
        assert not any("trails_roads.geojson" in pth for pth in requested_paths), (
            f"Mobile MUST NOT fetch huge trails_roads.geojson when MVT tiles exist: {requested_paths}"
        )

        # 3. Composite multi-MarineZIM ENC mounting (largest-bbox-first -> smallest-bbox-on-top)
        enc_ids = page.evaluate("() => window.__nosignalCompanion.getMountedMarineEncIds()")
        assert enc_ids == [
            "marinezim_na_canada_mexico",
            "marinezim_us_gulf",
            "marinezim_us_se_fl_keys",
        ], f"Expected all 3 MarineZIM packs mounted largest-to-smallest, got {enc_ids}"

        # 4. Layout & zero-overlap checks on top bar, right rail, 5-mode dock, and bottom nav
        top_box = page.locator(".top-row").bounding_box()
        offline_cta_box = page.get_by_test_id("btn-top-offline").bounding_box()
        rail_box = page.get_by_test_id("mobile-map-rail").bounding_box()
        vmd_box = page.get_by_test_id("mobile-view-dock").bounding_box()
        dock_box = page.locator("nav.dock").bounding_box()
        assert top_box and offline_cta_box and rail_box and vmd_box and dock_box

        # Zero horizontal viewport clipping on 5-mode dock & top bar
        assert vmd_box["x"] >= 0 and vmd_box["x"] + vmd_box["width"] <= width + 1, (
            f"[{label}] 5-mode dock clips horizontally: {vmd_box} vs {width}"
        )
        assert top_box["x"] >= 0 and top_box["x"] + top_box["width"] <= width + 1, (
            f"[{label}] top bar clips horizontally: {top_box} vs {width}"
        )
        assert not _boxes_overlap(vmd_box, dock_box), f"[{label}] View dock overlaps bottom nav: {vmd_box} vs {dock_box}"
        assert not _boxes_overlap(rail_box, top_box), f"[{label}] Right rail overlaps top bar: {rail_box} vs {top_box}"
        assert not _boxes_overlap(rail_box, vmd_box), f"[{label}] Right rail overlaps view dock: {rail_box} vs {vmd_box}"

        # Right-rail touch targets >= 44x44px
        rail_sizes = page.evaluate(
            """() => Array.from(document.querySelectorAll('.map-rail .rail-btn')).filter(el => !el.hidden).map(el => {
              const r = el.getBoundingClientRect();
              return { id: el.id, w: r.width, h: r.height };
            })"""
        )
        assert len(rail_sizes) >= 6
        for rs in rail_sizes:
            assert rs["w"] >= 44 and rs["h"] >= 44, f"[{label}] Rail touch target < 44px: {rs}"

        if shot_dir and label == "iphone":
            page.screenshot(path=str(Path(shot_dir) / "mobile_iphone_390x844_topo.png"))
        if shot_dir and label == "ipad":
            page.screenshot(path=str(Path(shot_dir) / "mobile_ipad_1024x768_unified.png"))

        # 5. Cycle ALL 5 Unified View Modes & verify Day-first + z-order invariants!
        for mode in ("streets", "topo", "3d-hybrid", "3d-lidar", "marine"):
            page.get_by_test_id(f"view-btn-{mode}").click()
            page.wait_for_timeout(180)
            assert page.get_attribute("body", "data-view-mode") == mode
            assert page.get_by_test_id(f"view-btn-{mode}").get_attribute("aria-pressed") == "true"
            assert page.get_attribute("body", "data-theme") == "day", f"Mode {mode} must stay in Day mode"
            assert page.get_attribute("body", "data-oled-mode") == "false"

        if shot_dir and label == "iphone":
            page.screenshot(path=str(Path(shot_dir) / "mobile_iphone_390x844_marine_day.png"))

        # Verify canonical layer z-order in Marine mode
        order = page.evaluate("() => window.__nosignalCompanion.getLayerOrder()")
        assert "nosignal-color-relief-layer" in order
        assert "nosignal-marine-relief-layer" in order
        assert "nosignal-marine-enc-soundings" in order
        assert "nosignal-marine-enc-contour-labels" in order
        assert "zim-nosignal_trails_osm_us_fl-trails-mvt-path" in order

        img_idx = order.index("zim-nosignal_imagery_us_fl-imagery-layer")
        water_idx = order.index("zim-nosignal_streets_us_fl-streets-water")
        marine_idx = order.index("nosignal-marine-relief-layer")
        roads_idx = order.index("zim-nosignal_streets_us_fl-streets-roads")
        enc_ca_idx = order.index("nosignal-marine-enc-marinezim_na_canada_mexico-contours")
        enc_gulf_idx = order.index("nosignal-marine-enc-marinezim_us_gulf-contours")
        enc_fl_idx = order.index("nosignal-marine-enc-contours")
        enc_snd_idx = order.index("nosignal-marine-enc-soundings")
        trails_idx = order.index("zim-nosignal_trails_osm_us_fl-trails-mvt-path")

        assert order.index("nosignal-color-relief-layer") < img_idx
        assert img_idx < water_idx < marine_idx, f"S-102 bathy must sit ABOVE imagery & flat water: {order}"
        assert marine_idx < roads_idx < enc_ca_idx < enc_gulf_idx < enc_fl_idx < enc_snd_idx < trails_idx, (
            f"Canonical Marine/ENC/Trails z-order violated: {order}"
        )

        # 6. Verify ALL Activity Profiles preserve Day-first default (NEVER auto-OLED!)
        for prof in ("offroad", "ham", "marine", "tactical", "hiking"):
            page.evaluate("(p) => window.__nosignalCompanion.applyProfile(p, false)", prof)
            assert page.get_attribute("body", "data-theme") == "day", f"Profile {prof} auto-switched to Night!"
            assert page.get_attribute("body", "data-oled-mode") == "false"

        # 7. Verify Live Download Progress Pill (`MB/s`, `%`, `LAN` / `P2P` / `R2`)
        page.get_by_test_id("view-btn-3d-hybrid").click()
        page.wait_for_timeout(220)
        page.evaluate(
            "() => window.__nosignalCompanion.setDownloadTelemetryPreview({ active: true, pct: 64, bytesPerSec: 18500000, sourceLabel: 'LAN Direct' })"
        )
        dl_pill = page.get_by_test_id("mobile-live-dl-pill")
        assert dl_pill.is_visible()
        assert "17.6 MB/s" in page.inner_text("#mobile-live-dl-speed")
        assert "64%" in page.inner_text("#mobile-live-dl-pct")
        assert page.inner_text("#mobile-live-dl-source").strip() == "LAN"

        # Verify download pill does NOT overlap top bar or right rail
        dl_box = dl_pill.bounding_box()
        assert dl_box is not None
        assert not _boxes_overlap(dl_box, top_box), f"[{label}] Live DL pill overlaps top bar: {dl_box} vs {top_box}"
        assert not _boxes_overlap(dl_box, rail_box), f"[{label}] Live DL pill overlaps right rail: {dl_box} vs {rail_box}"

        if shot_dir and label == "iphone":
            page.screenshot(path=str(Path(shot_dir) / "mobile_iphone_390x844_3d_hybrid_dl.png"))

        page.evaluate(
            "() => window.__nosignalCompanion.setDownloadTelemetryPreview({ active: true, pct: 82, bytesPerSec: 4200000, sourceLabel: 'Iroh P2P' })"
        )
        assert page.inner_text("#mobile-live-dl-source").strip() == "P2P"
        page.evaluate(
            "() => window.__nosignalCompanion.setDownloadTelemetryPreview({ active: true, pct: 95, bytesPerSec: 9100000, sourceLabel: 'Seed-Gate R2' })"
        )
        assert page.inner_text("#mobile-live-dl-source").strip() == "R2"
        page.evaluate("() => window.__nosignalCompanion.setDownloadTelemetryPreview({ active: false })")
        assert dl_pill.is_hidden()

        # 8. + Offline CTA opens Offline Maps sheet cleanly
        page.get_by_test_id("btn-top-offline").click()
        page.wait_for_selector("#sheet-maps:not([hidden])", timeout=5_000)

        assert page_errors == [], f"[{label}] Uncaught page errors: {page_errors}"
        assert console_errors == [], f"[{label}] Console errors: {console_errors}"
        browser.close()
