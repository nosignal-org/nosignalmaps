"""Playwright E2E tests for Desktop Viewer Basic Mode declutter, Layer Store CTA, & Smart 3D Guard.

Verifies:
1. Default `Basic` mode keeps the sidebar clean (only `+ Add Offline Maps (Layer Store)`,
   Theme + Basic/Advanced switch, Place Search, Multi-ZIM Layer Composer, and 3D Terrain block
   with live `Needs Terrain / LiDAR Pack` vs `3D Ready` badge), hiding dense Advanced sections.
2. Clicking `Advanced` restores all hidden technical sections (UI Profile, Resolution Tier,
   Land Analysis Mode, Hillshade & Sun Geometry, extra Overlays, and Field Tools).
3. Embedded iframe `postMessage` bridge:
   - Clicking `+ Add Offline Maps (Layer Store)` posts `{ type: 'nosignal:open-store', intent: 'default', center, zoom }`.
   - Clicking Online OSM Starter pill `Get Packs` posts the same `nosignal:open-store` message.
4. Smart 3D Missing-Terrain Guard (`#modal-3d-requires-terrain`):
   - With 0 Terrain/LiDAR packs mounted (only World Base Map + Online OSM Starter), clicking
     `3D Topo` (`#btn-3d-toggle`) OR `3D View (62°)` (`#btn-flyover`) opens the guard modal instead
     of enabling flat 3D; `Stay in 2D` dismisses cleanly; `Pick Area & Get 3D Terrain →` posts
     `{ type: 'nosignal:open-store', intent: '3d', center, zoom }`!
   - When a Terrain pack IS mounted, badge shows `3D Ready` and `3D Topo` / `3D View (62°)` work
     immediately with zero modal.
"""

from __future__ import annotations

import http.server
import json
import mimetypes
import socketserver
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

REPO_ROOT = Path(__file__).resolve().parent.parent
VIEWER_DIST = REPO_ROOT / "viewer" / "dist"

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\x900P\x01"
    b"\x00\x00\xd0\x00m\x98|\xcea\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _BasicUiTestServer:
    def __init__(self, *, mount_terrain: bool = False) -> None:
        self.mount_terrain = mount_terrain
        self._httpd: socketserver.ThreadingTCPServer | None = None

    def start(self) -> str:
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path

                if path == "/host.html":
                    body = (
                        b"<!doctype html><html><body style='margin:0'>"
                        b"<script>window.__msgs=[];window.addEventListener('message',e=>window.__msgs.push(e.data));</script>"
                        b"<iframe id='v' src='/index.html' style='width:1280px;height:860px;border:0'></iframe>"
                        b"</body></html>"
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/api/catalog.json":
                    packs: list[dict[str, Any]] = [
                        {
                            "id": "openmapzim_world_base",
                            "filename": "openmapzim_world_base.zim",
                            "title": "World Base Map",
                            "layerKind": "basemap",
                            "contentBase": "/content/openmapzim_world_base/",
                            "mapConfigUrl": "/content/openmapzim_world_base/map-config.json",
                            "bounds": [-180, -85, 180, 85],
                            "minZoom": 0,
                            "maxZoom": 6,
                        }
                    ]
                    if parent.mount_terrain:
                        packs.append(
                            {
                                "id": "terrazim_us-ut-zion",
                                "filename": "terrazim_us-ut-zion.zim",
                                "title": "Zion 1m LiDAR",
                                "layerKind": "terrazim",
                                "contentBase": "/content/terrazim_us-ut-zion/",
                                "mapConfigUrl": "/content/terrazim_us-ut-zion/map-config.json",
                                "bounds": [-113.22, 37.14, -112.82, 37.50],
                                "center": [-113.02, 37.29],
                                "zoom": 12,
                                "minZoom": 8,
                                "maxZoom": 15,
                            }
                        )
                    body = json.dumps({"schema": "terrazim.catalog.v1", "packs": packs}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/map-config.json":
                    body = json.dumps(
                        {
                            "schema": "openmapzim.viewer-config.v1",
                            "composerMode": "catalog",
                            "title": "NoSignalMaps Viewer",
                            "catalogEndpoints": ["/api/catalog.json"],
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/content/openmapzim_world_base/map-config.json":
                    body = json.dumps(
                        {
                            "schema": "openmapzim.basemap-config.v1",
                            "title": "World Base Map",
                            "region": "world-base",
                            "bounds": [-180, -85, 180, 85],
                            "center": [-98.58, 39.83],
                            "zoom": 4,
                            "minZoom": 0,
                            "maxZoom": 6,
                            "sources": {"basemap": "tiles/basemap/{z}/{x}/{y}.png"},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/content/terrazim_us-ut-zion/map-config.json":
                    body = json.dumps(
                        {
                            "schema": "openmapzim.terrain-config.v1",
                            "title": "Zion 1m LiDAR",
                            "region": "us-ut-zion",
                            "bounds": [-113.22, 37.14, -112.82, 37.50],
                            "center": [-113.02, 37.29],
                            "zoom": 12,
                            "minZoom": 8,
                            "maxZoom": 15,
                            "sources": {"terrainBase": "tiles/terrain-base/{z}/{x}/{y}.png"},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path.startswith("/content/") and "/tiles/" in path:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(_TINY_PNG)))
                    self.end_headers()
                    self.wfile.write(_TINY_PNG)
                    return

                rel = unquote(path.lstrip("/")) or "index.html"
                target = (VIEWER_DIST / rel).resolve()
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

        class _Reuse(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = _Reuse(("127.0.0.1", 0), _Handler)
        port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{port}"

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def test_basic_declutter_advanced_restore_and_smart_3d_guard_postmessage() -> None:
    if not (VIEWER_DIST / "index.html").is_file():
        pytest.skip("viewer/dist/index.html not built")

    # Part A: 0 Terrain packs mounted (World Base Map + Online OSM Starter) inside iframe host
    srv_2d = _BasicUiTestServer(mount_terrain=False)
    url_2d = srv_2d.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 860})
            page = ctx.new_page()
            page_errs: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(url_2d) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                    return
                if u.startswith("https://tile.openstreetmap.org/"):
                    route.fulfill(
                        status=200,
                        body=_TINY_PNG,
                        headers={"Content-Type": "image/png", "Access-Control-Allow-Origin": "*"},
                    )
                    return
                route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.goto(f"{url_2d}/host.html", wait_until="networkidle")
            frame = page.frame_locator("#v")
            frame.get_by_test_id("btn-open-layer-store").wait_for(state="visible", timeout=10000)
            frame.get_by_test_id("osm-starter-pill").wait_for(state="visible", timeout=10000)

            # 1. Basic mode (default) keeps core controls visible, defaults to Day with single Night toggle, and hides dense Advanced groups
            assert frame.get_by_test_id("btn-ui-mode-basic").get_attribute("aria-pressed") == "true"
            assert frame.get_by_test_id("btn-open-layer-store").is_visible()
            assert frame.get_by_test_id("theme-selector").is_hidden()
            assert frame.get_by_test_id("toggle-night-mode").is_visible()
            assert frame.get_by_test_id("toggle-night-mode").is_checked() is False
            assert frame.get_by_test_id("input-gazetteer").is_visible()
            assert frame.get_by_test_id("terrain-3d-group").is_visible()
            badge_text = frame.get_by_test_id("badge-3d-terrain-status").inner_text().strip()
            assert "Needs Terrain" in badge_text, f"Expected amber Needs Terrain badge, got: {badge_text}"

            # Single Night / Red-Light Mode setting toggle works cleanly and returns to Day
            frame.get_by_test_id("toggle-night-mode").check()
            assert frame.locator("body").get_attribute("data-theme") == "red-light"
            frame.get_by_test_id("toggle-night-mode").uncheck()
            assert frame.locator("body").get_attribute("data-theme") == "day"

            for hidden_tid in (
                "ui-profile-group",
                "resolution-tier-group",
                "land-analysis-group",
                "field-tools-group",
            ):
                assert frame.get_by_test_id(hidden_tid).is_hidden(), f"Expected {hidden_tid} hidden in Basic mode"
            assert frame.locator("#hillshade-group").is_hidden()
            assert frame.locator("#overlays-extra-group").is_hidden()

            # 2. Clicking Advanced restores ALL hidden sections cleanly
            frame.get_by_test_id("btn-ui-mode-advanced").click()
            assert frame.get_by_test_id("btn-ui-mode-advanced").get_attribute("aria-pressed") == "true"
            for shown_tid in (
                "ui-profile-group",
                "resolution-tier-group",
                "land-analysis-group",
                "field-tools-group",
            ):
                assert frame.get_by_test_id(shown_tid).is_visible(), f"Expected {shown_tid} visible in Advanced mode"
            assert frame.locator("#hillshade-group").is_visible()
            assert frame.locator("#overlays-extra-group").is_visible()
            frame.get_by_test_id("btn-ui-mode-basic").click()

            # 3. Clicking + Add Offline Maps opens Live Zoomable MapLibre PACE Area Picker
            frame.get_by_test_id("btn-open-layer-store").click()
            picker = frame.get_by_test_id("area-picker-bar")
            picker.wait_for(state="visible", timeout=5000)
            assert frame.get_by_test_id("picker-mode-pace").get_attribute("aria-pressed") == "true"
            assert frame.get_by_test_id("picker-intent-3d-badge").is_hidden()

            # Verify live MapLibre GeoJSON PACE layers are mounted on the real map
            child_frame = page.frame(name=None, url=f"{url_2d}/index.html")
            assert child_frame is not None
            assert child_frame.evaluate(
                "() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-fill') && "
                "window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-rings') && "
                "window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-stroke'))"
            ) is True

            # Adjust PACE radius slider & click real map to recenter, then submit to Layer Store Step 2
            frame.get_by_test_id("picker-radius-slider").fill("50")
            frame.get_by_test_id("picker-radius-slider").dispatch_event("input")
            assert frame.get_by_test_id("picker-radius-value").inner_text().strip() == "50 mi"
            assert "km²" in frame.get_by_test_id("picker-area-summary").inner_text()

            frame.get_by_test_id("picker-next-layers").click()
            assert picker.is_hidden()
            assert child_frame.evaluate(
                "() => !window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-fill')"
            ) is True

            page.wait_for_function(
                "() => window.__msgs.some(m => m && m.type === 'nosignal:open-store')",
                timeout=5000,
            )
            msgs = page.evaluate(
                "() => window.__msgs.filter(m => m && m.type === 'nosignal:open-store')"
            )
            assert msgs[0]["type"] == "nosignal:open-store"
            assert msgs[0]["intent"] == "default"
            assert msgs[0]["step"] == 2
            assert msgs[0]["areaMode"] == "pace"
            assert msgs[0]["radiusMiles"] == 50
            assert isinstance(msgs[0]["bbox"], list) and len(msgs[0]["bbox"]) == 4
            assert isinstance(msgs[0]["center"], list) and len(msgs[0]["center"]) == 2

            # Online OSM Starter Get Packs button also opens Live Area Picker & Cancel exits cleanly
            frame.locator('[data-testid="osm-starter-pill"] [data-act="packs"]').click()
            picker.wait_for(state="visible", timeout=5000)
            frame.get_by_test_id("picker-cancel").click()
            assert picker.is_hidden()

            # 4. Smart 3D Guard -> Pick Area & Get 3D Terrain -> Draw Polygon on real zoomable map!
            frame.get_by_test_id("btn-3d-toggle").click()
            modal = frame.get_by_test_id("modal-3d-requires-terrain")
            assert modal.is_visible(), "Expected #modal-3d-requires-terrain on 3D Topo click with 0 terrain packs"
            assert "Terrain (30m)" in modal.inner_text()
            frame.get_by_test_id("btn-3d-modal-dismiss").click()
            assert modal.is_hidden()

            frame.get_by_test_id("btn-flyover").click()
            assert modal.is_visible(), "Expected #modal-3d-requires-terrain on 3D View (62°) click with 0 terrain packs"
            frame.get_by_test_id("btn-3d-modal-go-store").click()
            assert modal.is_hidden()
            picker.wait_for(state="visible", timeout=5000)
            assert frame.get_by_test_id("picker-intent-3d-badge").is_visible()

            # Zoom/pan real map to Utah, switch to Draw Polygon, click 4 vertices (+ test Undo), submit Step 2!
            child_frame.evaluate("() => window.__TERRAZIM_DEMO__.map.jumpTo({ center: [-112.95, 37.27], zoom: 9 })")
            frame.get_by_test_id("picker-mode-polygon").click()
            assert frame.get_by_test_id("picker-mode-polygon").get_attribute("aria-pressed") == "true"
            assert frame.get_by_test_id("picker-next-layers").is_disabled()

            canvas = frame.locator("#map canvas")
            box = canvas.bounding_box()
            assert box is not None
            cx, cy = box["x"] + box["width"] * 0.62, box["y"] + box["height"] * 0.56
            for dx, dy in [(-45, -35), (45, -35), (50, 40), (-40, 40), (0, 60)]:
                page.mouse.click(cx + dx, cy + dy)
            frame.get_by_test_id("picker-poly-undo").click()
            assert frame.get_by_test_id("picker-next-layers").is_enabled()
            assert "km²" in frame.get_by_test_id("picker-area-summary").inner_text()
            frame.get_by_test_id("picker-next-layers").click()
            assert picker.is_hidden()

            page.wait_for_function(
                "() => window.__msgs.filter(m => m && m.type === 'nosignal:open-store').length >= 2",
                timeout=5000,
            )
            msgs_after = page.evaluate(
                "() => window.__msgs.filter(m => m && m.type === 'nosignal:open-store')"
            )
            last_msg = msgs_after[-1]
            assert last_msg["type"] == "nosignal:open-store"
            assert last_msg["intent"] == "3d"
            assert last_msg["step"] == 2
            assert last_msg["areaMode"] == "polygon"
            assert isinstance(last_msg["bbox"], list) and len(last_msg["bbox"]) == 4
            assert isinstance(last_msg["polygon"], list) and len(last_msg["polygon"]) == 4
            assert isinstance(last_msg["center"], list) and len(last_msg["center"]) == 2
            assert isinstance(last_msg["zoom"], (int, float))

            # 5. Incoming postMessage nosignal:pick-area from parent opens Live Area Picker at target center/radius
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage("
                "{ type: 'nosignal:pick-area', intent: '3d', mode: 'pace', center: [-112.95, 37.27], innerRadiusMiles: 10, outerRadiusMiles: 35 }, '*')"
            )
            picker.wait_for(state="visible", timeout=5000)
            assert frame.get_by_test_id("picker-intent-3d-badge").is_visible()
            assert frame.get_by_test_id("picker-inner-radius-value").inner_text().strip() == "10 mi"
            assert frame.get_by_test_id("picker-radius-value").inner_text().strip() == "35 mi"
            frame.get_by_test_id("picker-cancel").click()
            assert picker.is_hidden()

            assert page_errs == [], f"Uncaught page errors: {page_errs}"

            ctx.close()
            browser.close()
    finally:
        srv_2d.stop()

    # Part B: Terrain pack mounted -> green "3D Ready" badge, zero modal on 3D Topo / 3D View (62°)
    srv_3d = _BasicUiTestServer(mount_terrain=True)
    url_3d = srv_3d.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 860})
            page = ctx.new_page()
            page.route(
                "**/*",
                lambda r: r.continue_()
                if r.request.url.startswith((url_3d, "data:", "blob:"))
                else r.abort(),
            )
            page.goto(f"{url_3d}/index.html", wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=10000)

            assert page.get_by_test_id("badge-3d-terrain-status").inner_text().strip() == "3D Ready"
            page.get_by_test_id("btn-3d-toggle").click()
            assert page.get_by_test_id("modal-3d-requires-terrain").is_hidden()
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True

            page.get_by_test_id("btn-flyover").click()
            assert page.get_by_test_id("modal-3d-requires-terrain").is_hidden()

            ctx.close()
            browser.close()
    finally:
        srv_3d.stop()


def test_embed_desktop_unified_bridge_4tier_resume_and_concentric_pace() -> None:
    """Verify ?embed=desktop full-bleed mode, 12-message Desktop bridge, concentric Inner+Outer PACE rings, and 4-tier camera resume."""
    if not (VIEWER_DIST / "index.html").is_file():
        pytest.skip("viewer/dist/index.html not built")

    # Part 1: 0 Terrain packs + ?embed=desktop -> full-bleed collapsed sidebar, missing-pack event, concentric PACE sync
    srv_2d = _BasicUiTestServer(mount_terrain=False)
    url_2d = srv_2d.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 860})
            page = ctx.new_page()
            page_errs: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(url_2d) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                    return
                if u.startswith("https://tile.openstreetmap.org/"):
                    route.fulfill(
                        status=200,
                        body=_TINY_PNG,
                        headers={"Content-Type": "image/png", "Access-Control-Allow-Origin": "*"},
                    )
                    return
                route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.set_content(
                f"<!doctype html><html><body style='margin:0'>"
                f"<iframe id='v' src='{url_2d}/index.html?embed=desktop' style='width:1280px;height:860px;border:0'></iframe>"
                f"<script>window.__msgs=[];window.addEventListener('message',e=>window.__msgs.push(e.data));</script>"
                f"</body></html>",
                wait_until="networkidle",
            )
            page.wait_for_function(
                "() => window.__msgs.some(m => m && m.type === 'nosignal:map-state')",
                timeout=10000,
            )
            frame = page.frame_locator("#v")
            child = page.frame(url=f"{url_2d}/index.html?embed=desktop")
            assert child is not None

            # Sidebar starts collapsed & OSM pill hidden in ?embed=desktop
            assert "collapsed" in (frame.locator("#sidebar").get_attribute("class") or "")
            assert frame.locator(".ns-osm-pill").is_hidden()

            # Toggle Layers Drawer via postMessage
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage({ type: 'nosignal:toggle-layers-panel', open: true }, '*')"
            )
            page.wait_for_function(
                "() => window.__msgs.some(m => m && m.type === 'nosignal:layers-panel-state' && m.open === true)",
                timeout=5000,
            )
            assert "collapsed" not in (frame.locator("#sidebar").get_attribute("class") or "")
            assert frame.get_by_test_id("toggle-coverage-outlines").is_visible()
            assert frame.get_by_test_id("toggle-airgap-mode").is_visible()
            frame.get_by_test_id("btn-layers-drawer-close").click()
            assert "collapsed" in (frame.locator("#sidebar").get_attribute("class") or "")

            # Requesting 3d-lidar with 0 terrain packs emits nosignal:missing-pack (no blocking modal in embed=desktop)
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage({ type: 'nosignal:set-view-mode', mode: '3d-lidar' }, '*')"
            )
            page.wait_for_function(
                "() => window.__msgs.some(m => m && m.type === 'nosignal:missing-pack' && m.need === '3d-terrain')",
                timeout=5000,
            )
            assert frame.get_by_test_id("modal-3d-requires-terrain").is_hidden()

            # Open Concentric Inner + Outer PACE Picker -> shows slim pill (not full bar) & emits nosignal:area-updated
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage("
                "{ type: 'nosignal:pick-area', intent: '3d', mode: 'pace', center: [-112.95, 37.27], innerRadiusMiles: 12, outerRadiusMiles: 40, outerEnabled: true }, '*')"
            )
            frame.get_by_test_id("area-picker-pill").wait_for(state="visible", timeout=5000)
            assert frame.get_by_test_id("area-picker-bar").is_hidden()
            assert child.evaluate(
                "() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-fill') && "
                "window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-outer-fill') && "
                "window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-rings') && "
                "window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-stroke'))"
            ) is True

            # Live resize concentric rings via nosignal:pace-rings-change -> re-emits nosignal:area-updated
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage("
                "{ type: 'nosignal:pace-rings-change', innerRadiusMiles: 18, outerRadiusMiles: 65, outerEnabled: true }, '*')"
            )
            page.wait_for_function(
                "() => window.__msgs.some(m => m && m.type === 'nosignal:area-updated' && m.innerRadiusMiles === 18 && m.outerRadiusMiles === 65)",
                timeout=5000,
            )
            upd = page.evaluate(
                "() => [...window.__msgs].reverse().find(m => m && m.type === 'nosignal:area-updated')"
            )
            assert len(upd["innerBbox"]) == 4 and len(upd["outerBbox"]) == 4 and upd["areaKm2"] > upd["innerAreaKm2"] > 0

            # Cancel picker via nosignal:cancel-pick-area
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage({ type: 'nosignal:cancel-pick-area' }, '*')"
            )
            assert frame.get_by_test_id("area-picker-pill").is_hidden()
            assert child.evaluate("() => !window.__TERRAZIM_DEMO__.map.getLayer('nosignal-area-picker-fill')") is True

            # Coordinate search & Air-gap toggle via Desktop bridge
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage({ type: 'nosignal:search-query', query: '37.27, -112.95', fly: true }, '*')"
            )
            page.wait_for_function(
                "() => window.__msgs.some(m => m && m.type === 'nosignal:search-results' && m.results.length >= 1)",
                timeout=5000,
            )
            page.evaluate(
                "() => document.getElementById('v').contentWindow.postMessage({ type: 'nosignal:set-airgap', enabled: true }, '*')"
            )
            page.wait_for_function(
                "() => [...window.__msgs].reverse().find(m => m && m.type === 'nosignal:map-state')?.airgapOnly === true",
                timeout=5000,
            )
            assert page_errs == [], f"Uncaught page errors: {page_errs}"
            ctx.close()
            browser.close()
    finally:
        srv_2d.stop()

    # Part 2: Mounted regional terrain pack + ?embed=desktop -> Tier 3 auto-frames region, auto-enables 3D, coverage outlines ON, 1-click view presets
    srv_3d = _BasicUiTestServer(mount_terrain=True)
    url_3d = srv_3d.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 860})
            page = ctx.new_page()
            page.route(
                "**/*",
                lambda r: r.continue_()
                if r.request.url.startswith((url_3d, "data:", "blob:"))
                else r.abort(),
            )
            page.goto(f"{url_3d}/index.html?embed=desktop", wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=10000)
            page.wait_for_function("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null", timeout=8000)

            st = page.evaluate("() => window.__TERRAZIM_DEMO__.getMapState()")
            assert st["hasTerrain"] is True and st["hasRegionalPacks"] is True
            # Tier 3 auto-framed onto Zion region (~-113.0, 37.27), NOT North America (-98.58, 39.83)
            assert abs(st["center"][0] - (-112.95)) < 1.0 and abs(st["center"][1] - 37.27) < 1.0
            # Coverage Outlines MUST default OFF (no garbled overlapping footprint labels or fill slabs!)
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('nosignal-coverage-outlines-line', 'visibility')"
            ) == "none"
            assert page.evaluate("() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('terrazim-footprints-label'))") is False
            assert page.evaluate("() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('terrazim-footprints-fill'))") is False
            page.evaluate("() => window.__TERRAZIM_DEMO__.setCoverageOutlinesVisible(true)")
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('nosignal-coverage-outlines-line', 'visibility')"
            ) == "visible"
            page.evaluate("() => window.__TERRAZIM_DEMO__.setCoverageOutlinesVisible(false)")

            # 1-click View Preset cycling: streets (relief hidden!) -> topo (relief visible) -> 3d-lidar (3D + relief visible)
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('streets')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getViewMode()") == "streets"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() === null") is True
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-relief-layer', 'visibility')"
            ) == "none"

            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('topo')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getViewMode()") == "topo"
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-relief-layer', 'visibility')"
            ) == "visible"

            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('3d-lidar')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getViewMode()") == "3d-lidar"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-relief-layer', 'visibility')"
            ) == "visible"

            # Verify strict canonical bottom -> top z-order (relief < trails < POIs < coverage outlines)
            order = page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerOrder()")
            assert order.index("terrazim-relief-layer") < order.index("terrazim-trails-path")
            assert order.index("terrazim-trails-path") < order.index("streetzim-poi-circles")
            assert order.index("streetzim-poi-circles") < order.index("nosignal-coverage-outlines-line")

            # Tier 1 URL override (?lat=&lon=&zoom=) wins over saved localStorage camera
            page.goto(f"{url_3d}/index.html?embed=desktop&lat=37.74&lon=-119.58&zoom=12", wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=10000)
            st_url = page.evaluate("() => window.__TERRAZIM_DEMO__.getMapState()")
            assert abs(st_url["center"][0] - (-119.58)) < 0.1 and abs(st_url["center"][1] - 37.74) < 0.1

            ctx.close()
            browser.close()
    finally:
        srv_3d.stop()


def test_multilayer_slice_classification_zorder_and_4_view_modes() -> None:
    """Verify sliced Florida-style multi-layer stack (Terrain + Imagery + Streets + Trails + POIs):
    - Every pack classifies accurately (never falling back to TERRAZIM for imagery/trails/pois).
    - Strict canonical z-order: relief < imagery < streetzim roads < trails < POIs < coverage outlines.
    - 3D Hybrid hides hypsometric relief completely under opaque 1.0 Satellite imagery!
    - Streets hides hypsometric relief completely so OSM streets render crisp!
    """
    if not (VIEWER_DIST / "index.html").is_file():
        pytest.skip("viewer/dist/index.html not built")

    class _MultiLayerServer:
        def __init__(self) -> None:
            self._httpd: socketserver.ThreadingTCPServer | None = None

        def start(self) -> str:
            class _H(http.server.BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                    return

                def do_GET(self) -> None:  # noqa: N802
                    path = urlparse(self.path).path
                    if path == "/api/catalog.json":
                        packs = [
                            {
                                "id": "openmapzim_world_base",
                                "filename": "openmapzim_world_base.zim",
                                "title": "World Base Map",
                                "layerKind": "basemap",
                                "contentBase": "/content/openmapzim_world_base/",
                                "mapConfigUrl": "/content/openmapzim_world_base/map-config.json",
                                "bounds": [-180, -85, 180, 85],
                                "minZoom": 0,
                                "maxZoom": 6,
                            },
                            {
                                "id": "slice_terrazim_us_fl",
                                "filename": "slice_terrazim_us_fl.zim",
                                "title": "Florida",
                                "project": "terrazim",
                                "layer_kind": "terrazim",
                                "content_base": "/content/slice_terrazim_us_fl/",
                                "bounds": [-87.63, 24.5, -80.03, 31.0],
                            },
                            {
                                "id": "slice_nosignal_imagery_us_fl_z13_2026-12",
                                "filename": "slice_nosignal_imagery_us_fl_z13_2026-12.zim",
                                "title": "Florida · Satellite & Aerial Imagery",
                                "project": "terrazim",
                                "layer_kind": "terrazim",
                                "content_base": "/content/slice_nosignal_imagery_us_fl_z13_2026-12/",
                                "bounds": [-87.63, 24.5, -80.03, 31.0],
                            },
                            {
                                "id": "slice_nosignal_streets_us_fl_2026-12",
                                "filename": "slice_nosignal_streets_us_fl_2026-12.zim",
                                "title": "OSM Streets & Waterways — Florida",
                                "project": "terrazim",
                                "layer_kind": "terrazim",
                                "content_base": "/content/slice_nosignal_streets_us_fl_2026-12/",
                                "bounds": [-87.63, 24.5, -80.03, 31.0],
                            },
                            {
                                "id": "slice_nosignal_trails_osm_us_fl_2026-12",
                                "filename": "slice_nosignal_trails_osm_us_fl_2026-12.zim",
                                "title": "Florida · OSM Trails",
                                "project": "terrazim",
                                "layer_kind": "terrazim",
                                "content_base": "/content/slice_nosignal_trails_osm_us_fl_2026-12/",
                                "bounds": [-87.63, 24.5, -80.03, 31.0],
                            },
                            {
                                "id": "slice_nosignal_pois_core_us_fl_2026-12",
                                "filename": "slice_nosignal_pois_core_us_fl_2026-12.zim",
                                "title": "NoSignal POIs (CORE): us-fl",
                                "project": "terrazim",
                                "layer_kind": "terrazim",
                                "content_base": "/content/slice_nosignal_pois_core_us_fl_2026-12/",
                                "bounds": [-87.63, 24.5, -80.03, 31.0],
                            },
                        ]
                        body = json.dumps({"schema": "terrazim.catalog.v1", "packs": packs}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.viewer-config.v1",
                            "composerMode": "catalog",
                            "title": "NoSignalMaps Viewer",
                            "catalogEndpoints": ["/api/catalog.json"],
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/content/openmapzim_world_base/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.basemap-config.v1",
                            "title": "World Base Map",
                            "region": "world-base",
                            "bounds": [-180, -85, 180, 85],
                            "minZoom": 0,
                            "maxZoom": 6,
                            "sources": {"basemap": "tiles/basemap/{z}/{x}/{y}.png"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path.endswith("/map-config.json"):
                        # Simulate bare sliced map-config.json (missing layerKind & sources!)
                        body = json.dumps({
                            "schema": "openmapzim.map-config.v1",
                            "bounds": [-87.63, 24.5, -80.03, 31.0],
                            "region": "us-fl",
                            "tileCount": 77,
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path.endswith(".png") or path.endswith(".webp"):
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(_TINY_PNG)))
                        self.end_headers()
                        self.wfile.write(_TINY_PNG)
                        return
                    if path.endswith(".pbf"):
                        self.send_response(204)
                        self.end_headers()
                        return
                    rel = unquote(path.lstrip("/")) or "index.html"
                    target = (VIEWER_DIST / rel).resolve()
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

            socketserver.ThreadingTCPServer.allow_reuse_address = True
            self._httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _H)
            port = self._httpd.server_address[1]
            threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
            return f"http://127.0.0.1:{port}"

        def stop(self) -> None:
            if self._httpd is not None:
                self._httpd.shutdown()
                self._httpd.server_close()

    srv = _MultiLayerServer()
    url = srv.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 860})
            page = ctx.new_page()
            page.route(
                "**/*",
                lambda r: r.continue_() if r.request.url.startswith((url, "data:", "blob:")) else r.abort(),
            )
            page.goto(f"{url}/index.html?embed=desktop", wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=10000)

            st = page.evaluate("() => window.__TERRAZIM_DEMO__.getMapState()")
            assert st["hasTerrain"] is True
            assert st["hasImagery"] is True, f"Expected sliced imagery rescued & loaded, got {st}"
            assert st["hasStreets"] is True, f"Expected sliced streets rescued & mounted, got {st}"

            # Check canonical bottom -> top layer order:
            # relief < imagery < streetzim-roads < trails < streetzim-road-labels < POIs < coverage-outlines
            order = page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerOrder()")
            img_idx = next(i for i, lid in enumerate(order) if "terrazim-imagery" in lid)
            assert order.index("terrazim-relief-layer") < img_idx
            assert img_idx < order.index("streetzim-roads")
            assert order.index("streetzim-roads") < order.index("terrazim-trails-path")
            assert order.index("terrazim-trails-path") < order.index("streetzim-road-labels")
            assert order.index("streetzim-road-labels") < order.index("streetzim-poi-circles")
            assert order.index("streetzim-poi-circles") < order.index("nosignal-coverage-outlines-line")

            # Verify dedicated DEM sources separate from 3D terrain mesh (zero MapLibre same-source warning)
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayer('terrazim-color-relief-layer')?.source") == "terrazim-relief-dem"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayer('terrazim-relief-layer')?.source") == "terrazim-relief-dem"

            # Mode 1: Streets -> ALL land relief layers HIDDEN, imagery HIDDEN, 3D OFF
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('streets')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-color-relief-layer', 'visibility')") == "none"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-relief-layer', 'visibility')") == "none"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-imagery-layer', 'visibility')") == "none"

            # Mode 2: Topo -> ALL land relief layers VISIBLE, imagery HIDDEN, 3D OFF
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('topo')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-color-relief-layer', 'visibility')") == "visible"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-relief-layer', 'visibility')") == "visible"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-imagery-layer', 'visibility')") == "none"

            # Mode 3: 3D Hybrid -> 3D ON, Satellite Imagery VISIBLE @ 1.0, ALL land relief layers HIDDEN (zero dark washout!)
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('3d-hybrid')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-imagery-layer', 'visibility')") == "visible"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getPaintProperty('terrazim-imagery-layer', 'raster-opacity')") == 1.0
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-color-relief-layer', 'visibility')") == "none"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-relief-layer', 'visibility')") == "none"

            # Mode 4: 3D LiDAR -> 3D ON, ALL land relief layers VISIBLE, imagery HIDDEN
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('3d-lidar')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-color-relief-layer', 'visibility')") == "visible"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-relief-layer', 'visibility')") == "visible"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-imagery-layer', 'visibility')") == "none"

            ctx.close()
            browser.close()
    finally:
        srv.stop()


def test_marine_hero_zorder_day_profiles_topo_contours_and_mgrs_grid() -> None:
    """Verify composite multi-MarineZIM (Canada/Mexico + US Gulf + FL Keys), S-102 Hero Marine view,
    Day-first UI profiles, Topo Contours, MGRS Coord Grid, & live nosignal:download-complete hot-reload."""
    if not (VIEWER_DIST / "index.html").is_file():
        pytest.skip("viewer/dist/index.html not built")

    class _MarineTopoServer:
        def __init__(self) -> None:
            self._httpd: socketserver.ThreadingTCPServer | None = None
            self.extra_pack_added = False

        def start(self) -> str:
            parent = self

            class _H(http.server.BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                    return

                def do_GET(self) -> None:  # noqa: N802
                    path = urlparse(self.path).path
                    if path == "/api/catalog.json":
                        packs: list[dict[str, Any]] = [
                            {
                                "id": "openmapzim_world_base",
                                "filename": "openmapzim_world_base.zim",
                                "title": "World Base Map",
                                "layerKind": "basemap",
                                "contentBase": "/content/openmapzim_world_base/",
                                "mapConfigUrl": "/content/openmapzim_world_base/map-config.json",
                                "bounds": [-180, -85, 180, 85],
                                "minZoom": 0,
                                "maxZoom": 6,
                            },
                            {
                                "id": "terrazim_us-fl-tampa",
                                "filename": "terrazim_us-fl-tampa.zim",
                                "title": "Tampa Bay Terrain",
                                "layerKind": "terrazim",
                                "contentBase": "/content/terrazim_us-fl-tampa/",
                                "mapConfigUrl": "/content/terrazim_us-fl-tampa/map-config.json",
                                "bounds": [-82.9, 27.5, -82.3, 28.0],
                                "minZoom": 8,
                                "maxZoom": 15,
                            },
                            {
                                "id": "nosignal_imagery_us-fl-tampa",
                                "filename": "nosignal_imagery_us-fl-tampa.zim",
                                "title": "Tampa Satellite",
                                "layerKind": "imagery",
                                "contentBase": "/content/nosignal_imagery_us-fl-tampa/",
                                "mapConfigUrl": "/content/nosignal_imagery_us-fl-tampa/map-config.json",
                                "bounds": [-82.9, 27.5, -82.3, 28.0],
                                "minZoom": 8,
                                "maxZoom": 14,
                            },
                            {
                                "id": "nosignal_streets_us-fl-tampa",
                                "filename": "nosignal_streets_us-fl-tampa.zim",
                                "title": "Tampa Streets",
                                "layerKind": "streetzim",
                                "contentBase": "/content/nosignal_streets_us-fl-tampa/",
                                "mapConfigUrl": "/content/nosignal_streets_us-fl-tampa/map-config.json",
                                "bounds": [-82.9, 27.5, -82.3, 28.0],
                                "minZoom": 0,
                                "maxZoom": 14,
                            },
                            {
                                "id": "nosignal_trails_us-fl-tampa",
                                "filename": "nosignal_trails_us-fl-tampa.zim",
                                "title": "Tampa Trails",
                                "layerKind": "trails",
                                "contentBase": "/content/nosignal_trails_us-fl-tampa/",
                                "mapConfigUrl": "/content/nosignal_trails_us-fl-tampa/map-config.json",
                                "bounds": [-82.9, 27.5, -82.3, 28.0],
                            },
                            # Exact 3 MarineZIM packs from Tampa Bay / Egmont Key regression!
                            {
                                "id": "marinezim_na_canada_mexico_20261215",
                                "filename": "marinezim_na_canada_mexico_20261215.zim",
                                "title": "MarineZIM Canada & Mexico",
                                "layerKind": "marinezim",
                                "contentBase": "/content/marinezim_na_canada_mexico_20261215/",
                                "mapConfigUrl": "/content/marinezim_na_canada_mexico_20261215/map-config.json",
                                "bounds": [-141.0, 14.5, -52.0, 62.0],
                                "minZoom": 0,
                                "maxZoom": 14,
                            },
                            {
                                "id": "marinezim_us_gulf_20261214",
                                "filename": "marinezim_us_gulf_20261214.zim",
                                "title": "MarineZIM US Gulf Coast",
                                "layerKind": "marinezim",
                                "contentBase": "/content/marinezim_us_gulf_20261214/",
                                "mapConfigUrl": "/content/marinezim_us_gulf_20261214/map-config.json",
                                "bounds": [-97.8, 25.8, -82.5, 31.0],
                                "minZoom": 0,
                                "maxZoom": 15,
                            },
                            {
                                "id": "marinezim_us_se_fl_keys_20261214",
                                "filename": "marinezim_us_se_fl_keys_20261214.zim",
                                "title": "MarineZIM FL & Keys",
                                "layerKind": "marinezim",
                                "contentBase": "/content/marinezim_us_se_fl_keys_20261214/",
                                "mapConfigUrl": "/content/marinezim_us_se_fl_keys_20261214/map-config.json",
                                "bounds": [-83.6, 24.3, -79.8, 28.6],
                                "minZoom": 0,
                                "maxZoom": 15,
                            },
                            {
                                "id": "nosignal_marine_bathy_uhd_tampa",
                                "filename": "nosignal_marine_bathy_uhd_tampa.zim",
                                "title": "Tampa Bay NOAA S-102 UHD",
                                "layerKind": "marine-s102-uhd",
                                "contentBase": "/content/nosignal_marine_bathy_uhd_tampa/",
                                "mapConfigUrl": "/content/nosignal_marine_bathy_uhd_tampa/map-config.json",
                                "bounds": [-82.85, 27.55, -82.35, 27.95],
                                "minZoom": 14,
                                "maxZoom": 17,
                            },
                        ]
                        if parent.extra_pack_added:
                            packs.append(
                                {
                                    "id": "marinezim_us_tampa_harbor_hot",
                                    "filename": "marinezim_us_tampa_harbor_hot.zim",
                                    "title": "MarineZIM Tampa Harbor Hot-Reloaded",
                                    "layerKind": "marinezim",
                                    "contentBase": "/content/marinezim_us_tampa_harbor_hot/",
                                    "mapConfigUrl": "/content/marinezim_us_tampa_harbor_hot/map-config.json",
                                    "bounds": [-82.80, 27.58, -82.40, 27.85],
                                    "minZoom": 10,
                                    "maxZoom": 16,
                                }
                            )
                        body = json.dumps({"schema": "terrazim.catalog.v1", "packs": packs}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.viewer-config.v1",
                            "composerMode": "catalog",
                            "title": "NoSignalMaps Viewer",
                            "catalogEndpoints": ["/api/catalog.json"],
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/content/openmapzim_world_base/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.basemap-config.v1",
                            "title": "World Base Map",
                            "bounds": [-180, -85, 180, 85],
                            "minZoom": 0,
                            "maxZoom": 6,
                            "sources": {"basemap": "tiles/basemap/{z}/{x}/{y}.png"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/content/terrazim_us-fl-tampa/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.terrain-config.v1",
                            "title": "Tampa Bay Terrain",
                            "bounds": [-82.9, 27.5, -82.3, 28.0],
                            "minZoom": 8,
                            "maxZoom": 15,
                            "sources": {"terrainBase": "tiles/terrain-base/{z}/{x}/{y}.png"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/content/nosignal_imagery_us-fl-tampa/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.imagery-config.v1",
                            "layerKind": "imagery",
                            "bounds": [-82.9, 27.5, -82.3, 28.0],
                            "minZoom": 8,
                            "maxZoom": 14,
                            "sources": {"imagery": "tiles/imagery/{z}/{x}/{y}.webp"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/content/nosignal_streets_us-fl-tampa/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.streets-config.v1",
                            "layerKind": "streetzim",
                            "bounds": [-82.9, 27.5, -82.3, 28.0],
                            "minZoom": 0,
                            "maxZoom": 14,
                            "sources": {"vector": "tiles/vector/{z}/{x}/{y}.pbf"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/content/nosignal_trails_us-fl-tampa/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.trails-config.v1",
                            "layerKind": "trails",
                            "bounds": [-82.9, 27.5, -82.3, 28.0],
                            "sources": {"trails": "data/trails.geojson"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path.startswith("/content/marinezim_") and path.endswith("/map-config.json"):
                        body = json.dumps({
                            "schema": "openmapzim.marinezim-config.v1",
                            "layerKind": "marinezim",
                            "minZoom": 0,
                            "maxZoom": 15,
                            "sources": {"vector": "tiles/marine/{z}/{x}/{y}.pbf"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path == "/content/nosignal_marine_bathy_uhd_tampa/map-config.json":
                        body = json.dumps({
                            "schema": "openmapzim.marinezim-config.v1",
                            "layerKind": "marine-s102-uhd",
                            "bounds": [-82.85, 27.55, -82.35, 27.95],
                            "minZoom": 14,
                            "maxZoom": 17,
                            "s102MinZoom": 14,
                            "s102MaxZoom": 17,
                            "sources": {"terrainS102": "terrain-s102/{z}/{x}/{y}.webp"},
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path.endswith(".geojson"):
                        body = b'{"type":"FeatureCollection","features":[]}'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if path.endswith(".png") or path.endswith(".webp"):
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(_TINY_PNG)))
                        self.end_headers()
                        self.wfile.write(_TINY_PNG)
                        return
                    if path.endswith(".pbf"):
                        self.send_response(204)
                        self.end_headers()
                        return
                    rel = unquote(path.lstrip("/")) or "index.html"
                    target = (VIEWER_DIST / rel).resolve()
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

            socketserver.ThreadingTCPServer.allow_reuse_address = True
            self._httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _H)
            port = self._httpd.server_address[1]
            threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
            return f"http://127.0.0.1:{port}"

        def stop(self) -> None:
            if self._httpd is not None:
                self._httpd.shutdown()
                self._httpd.server_close()

    srv = _MarineTopoServer()
    url = srv.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 860})
            page = ctx.new_page()
            page.route(
                "**/*",
                lambda r: r.continue_() if r.request.url.startswith((url, "data:", "blob:")) else r.abort(),
            )
            page.goto(f"{url}/index.html?embed=desktop", wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=10000)

            st = page.evaluate("() => window.__TERRAZIM_DEMO__.getMapState()")
            assert st["hasMarine"] is True

            # 0. Verify ALL THREE marinezim ENC packs mounted simultaneously in largest-bbox-first
            #    order (Canada & Mexico -> US Gulf -> FL & Keys on top!) — fixes Tampa Bay missing ENCs!
            mounted = page.evaluate("() => window.__TERRAZIM_DEMO__.getMountedMarineSources()")
            mounted_ids = [m["entryId"] for m in mounted]
            assert mounted_ids == [
                "marinezim_na_canada_mexico_20261215",
                "marinezim_us_gulf_20261214",
                "marinezim_us_se_fl_keys_20261214",
            ], f"Expected all 3 marinezim packs mounted largest-to-smallest, got {mounted_ids}"

            # 1. Hero Marine preset: Day-first (NEVER Red-Light!), opens Helm Marine HUD clear of Desktop right icon rail,
            #    and lifts terrazim-marine-relief-layer ABOVE flat water & imagery while BELOW roads/contours/soundings/trails/labels!
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('marine')") is True
            assert page.get_attribute("body", "data-theme") == "day"
            assert page.get_attribute("body", "data-oled-mode") == "false"
            assert page.get_attribute("body", "data-ui-profile") == "helm-marine"

            # Verify .uip-hud leaves >= 70px margin on the right in ?embed=desktop (clear of Desktop right icon rail)
            hud_right_gap = page.evaluate(
                """() => {
                  const hud = document.getElementById('ui-profile-hud');
                  if (!hud || hud.hidden) return -1;
                  return window.innerWidth - hud.getBoundingClientRect().right;
                }"""
            )
            assert hud_right_gap >= 70, f"Expected .uip-hud right clearance >= 70px, got {hud_right_gap}"

            order = page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerOrder()")
            img_idx = order.index("terrazim-imagery-layer")
            water_idx = order.index("streetzim-water")
            marine_relief_idx = order.index("terrazim-marine-relief-layer")
            roads_idx = order.index("streetzim-roads")
            ca_contours_idx = order.index("terrazim-marine-marinezim_na_canada_mexico_20261215-depth-contours")
            gulf_contours_idx = order.index("terrazim-marine-marinezim_us_gulf_20261214-depth-contours")
            fl_contours_idx = order.index("terrazim-marine-depth-contours")
            fl_contour_labels_idx = order.index("terrazim-marine-depth-contour-labels")
            fl_soundings_idx = order.index("terrazim-marine-soundings")
            trails_idx = order.index("terrazim-trails-path")
            labels_idx = order.index("streetzim-road-labels")

            assert img_idx < marine_relief_idx, f"Marine relief must sit ABOVE imagery: {order}"
            assert water_idx < marine_relief_idx, f"Marine relief must sit ABOVE flat streetzim-water: {order}"
            assert marine_relief_idx < roads_idx, f"Marine relief must sit BELOW roads: {order}"
            assert marine_relief_idx < ca_contours_idx < gulf_contours_idx < fl_contours_idx, (
                f"Regional ENC contours must stack above Canada/Mexico and S-102 relief: {order}"
            )
            assert fl_contours_idx < fl_contour_labels_idx and fl_contours_idx < fl_soundings_idx
            assert fl_soundings_idx < trails_idx < labels_idx

            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-marine-relief-layer', 'visibility')"
            ) == "visible"
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-marine-soundings', 'visibility')"
            ) == "visible"
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-marine-marinezim_us_gulf_20261214-soundings', 'visibility')"
            ) == "visible"

            # 3D Hybrid keeps S-102 Marine relief visible over water alongside opaque 1.0 Satellite Imagery
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('3d-hybrid')") is True
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-marine-relief-layer', 'visibility')"
            ) == "visible"

            # 2. Topo preset auto-enables client-side Topo Contour Lines; Streets turns them off
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('topo')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getMapState().topoContoursVisible") is True
            assert page.evaluate(
                "() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('terrazim-topo-contours-index'))"
            ) is True
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-topo-contours-index', 'visibility')"
            ) == "visible"

            assert page.evaluate("() => window.__TERRAZIM_DEMO__.applyViewPreset('streets')") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getMapState().topoContoursVisible") is False
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('terrazim-topo-contours-index', 'visibility')"
            ) == "none"

            # 3. MGRS / Coord Grid toggle dynamically mounts viewport-clipped grid lines & labels
            assert page.evaluate("() => { window.__TERRAZIM_DEMO__.setCoordGridVisible(true); return true; }") is True
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getMapState().coordGridVisible") is True
            assert page.evaluate(
                "() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('nosignal-coord-grid-line') && "
                "window.__TERRAZIM_DEMO__.map.getLayer('nosignal-coord-grid-label'))"
            ) is True
            assert page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.getLayoutProperty('nosignal-coord-grid-line', 'visibility')"
            ) == "visible"

            # 4. Live hot-reload via nosignal:download-complete mounts newly downloaded marine pack with ZERO restart!
            srv.extra_pack_added = True
            page.evaluate("() => window.postMessage({ type: 'nosignal:download-complete' }, '*')")
            page.wait_for_function(
                "() => window.__TERRAZIM_DEMO__.getMountedMarineSources().length === 4",
                timeout=8000,
            )
            mounted_after = [m["entryId"] for m in page.evaluate("() => window.__TERRAZIM_DEMO__.getMountedMarineSources()")]
            assert mounted_after[-1] == "marinezim_us_tampa_harbor_hot", (
                f"Expected smallest hot-reloaded Tampa Harbor pack on top, got {mounted_after}"
            )

            ctx.close()
            browser.close()
    finally:
        srv.stop()
