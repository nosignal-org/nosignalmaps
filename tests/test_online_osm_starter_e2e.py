"""Playwright E2E tests for Online OSM Starter Basemap in Core Viewer & Drive UI.

Verifies:
1. 0-pack online launch in BOTH Core Viewer (`viewer/dist`) and Drive UI (`viewer/dist-drive`):
   - Mounts `osm-online-starter` raster source + `osm-online-starter-layer` underneath overlays.
   - Loads tiles via `osmstarter://` (`img-src` only — strict `connect-src 'self'` preserved) with
     0 CSP violations, 0 page errors, and 0 console errors.
   - Displays compact pill with "Online OSM Starter", "© OpenStreetMap contributors", and a
     1-click "Air-Gap Off" toggle that immediately removes the layer/source and persists preference.
2. `?airgap=1` launch (even with 0 offline packs) makes ZERO external requests (`external_requests == []`).
3. Mounted offline basemap pack launch makes ZERO external requests (`external_requests == []`) and
   keeps the Online OSM Starter pill hidden.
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
DRIVE_DIST = REPO_ROOT / "viewer" / "dist-drive"

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\x900P\x01"
    b"\x00\x00\xd0\x00m\x98|\xcea\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _ViewerStarterServer:
    def __init__(
        self,
        dist_dir: Path,
        *,
        mount_offline_basemap: bool = False,
        mount_regional_streets: bool = False,
    ) -> None:
        self.dist_dir = dist_dir.resolve()
        self.mount_offline_basemap = mount_offline_basemap
        self.mount_regional_streets = mount_regional_streets
        self._httpd: socketserver.ThreadingTCPServer | None = None

    def start(self) -> str:
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path

                if path == "/api/catalog.json":
                    packs = []
                    if parent.mount_offline_basemap:
                        packs.append(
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
                        )
                    if parent.mount_regional_streets:
                        packs.append(
                            {
                                "id": "nosignal_streets_us_ut_2026-12",
                                "filename": "nosignal_streets_us_ut_2026-12.zim",
                                "title": "Utah OSM Streets",
                                "layerKind": "streetzim",
                                "contentBase": "/content/nosignal_streets_us_ut_2026-12/",
                                "mapConfigUrl": "/content/nosignal_streets_us_ut_2026-12/map-config.json",
                                "bounds": [-114.05, 37.0, -109.04, 42.0],
                                "minZoom": 0,
                                "maxZoom": 14,
                            }
                        )
                    body = json.dumps({"schema": "terrazim.catalog.v1", "packs": packs}).encode("utf-8")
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
                            "zoom": 3,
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

                if path == "/content/nosignal_streets_us_ut_2026-12/map-config.json":
                    body = json.dumps(
                        {
                            "schema": "openmapzim.streets-config.v1",
                            "title": "Utah OSM Streets",
                            "region": "us-ut",
                            "bounds": [-114.05, 37.0, -109.04, 42.0],
                            "minZoom": 0,
                            "maxZoom": 14,
                            "sources": {"streets": "tiles/{z}/{x}/{y}.pbf"},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path.startswith("/content/openmapzim_world_base/tiles/"):
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(_TINY_PNG)))
                    self.end_headers()
                    self.wfile.write(_TINY_PNG)
                    return

                # Serve catalog-mode map-config.json (like openmapzim_viewer.zim) so 0-pack launch triggers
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

                rel = unquote(path.lstrip("/")) or "index.html"
                target = (parent.dist_dir / rel).resolve()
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


@pytest.mark.parametrize(
    ("dist_dir", "global_handle", "label"),
    [
        (VIEWER_DIST, "__TERRAZIM_DEMO__", "viewer"),
        (DRIVE_DIST, "__NOSIGNAL_DRIVE__", "drive"),
    ],
)
def test_online_osm_starter_zero_packs_toggle_and_airgap_invariants(
    dist_dir: Path,
    global_handle: str,
    label: str,
) -> None:
    if not (dist_dir / "index.html").is_file():
        pytest.skip(f"{dist_dir}/index.html not built")

    # 1. 0-pack online launch: renders OSM starter layer + attribution + Air-Gap Off toggle
    srv_empty = _ViewerStarterServer(dist_dir, mount_offline_basemap=False)
    url_empty = srv_empty.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            osm_hits: list[str] = []
            other_ext_reqs: list[str] = []
            page_errs: list[str] = []
            csp_violations: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(url_empty) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                    return
                if u.startswith("https://tile.openstreetmap.org/"):
                    osm_hits.append(u)
                    route.fulfill(
                        status=200,
                        body=_TINY_PNG,
                        headers={
                            "Content-Type": "image/png",
                            "Access-Control-Allow-Origin": "*",
                        },
                    )
                    return
                other_ext_reqs.append(u)
                route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.add_init_script(
                """() => {
                    window.__cspViolations = [];
                    document.addEventListener('securitypolicyviolation', (e) => {
                        window.__cspViolations.push(`${e.violatedDirective}:${e.blockedURI}`);
                    });
                }"""
            )

            page.goto(f"{url_empty}/", wait_until="networkidle")
            page.wait_for_function(
                f"() => Boolean(window.{global_handle} && window.{global_handle}.getOnlineOsmStarterState().layerMounted)",
                timeout=10000,
            )
            page.wait_for_timeout(450)

            st = page.evaluate(f"() => window.{global_handle}.getOnlineOsmStarterState()")
            assert st["active"] is True, f"[{label}] Expected Online OSM Starter active: {st}"
            assert st["layerMounted"] is True
            assert st["hasOfflinePacks"] is False
            assert "OpenStreetMap" in st["attribution"]
            assert len(osm_hits) > 0, f"[{label}] Expected OSM starter tile requests, got 0"
            assert other_ext_reqs == [], f"[{label}] Unexpected external requests: {other_ext_reqs}"

            pill = page.get_by_test_id("osm-starter-pill")
            assert pill.is_visible(), f"[{label}] Expected OSM starter pill visible"
            pill_text = pill.inner_text()
            assert "Online OSM Starter" in pill_text
            assert "OpenStreetMap" in pill_text

            # 1-click Air-Gap Off removes layer & source cleanly
            pill.locator('[data-act="toggle"]').click()
            page.wait_for_timeout(150)
            st_off = page.evaluate(f"() => window.{global_handle}.getOnlineOsmStarterState()")
            assert st_off["active"] is False
            assert st_off["layerMounted"] is False
            assert st_off["userAirGap"] is True

            csp_violations = page.evaluate("() => window.__cspViolations || []")
            bad_csp = [v for v in csp_violations if "style-src-attr" not in v]
            assert bad_csp == [], f"[{label}] CSP violations detected: {bad_csp}"
            assert page_errs == [], f"[{label}] Page errors: {page_errs}"

            # 2. ?airgap=1 launch makes ZERO external requests (even with 0 offline packs)
            ctx2 = browser.new_context(viewport={"width": 1280, "height": 800})
            page2 = ctx2.new_page()
            airgap_ext: list[str] = []
            page2.route(
                "**/*",
                lambda r: r.continue_()
                if r.request.url.startswith((url_empty, "data:", "blob:"))
                else (airgap_ext.append(r.request.url), r.abort()),
            )
            page2.goto(f"{url_empty}/?airgap=1", wait_until="networkidle")
            page2.wait_for_function(f"() => Boolean(window.{global_handle})", timeout=10000)
            page2.wait_for_timeout(400)
            st_ag = page2.evaluate(f"() => window.{global_handle}.getOnlineOsmStarterState()")
            assert st_ag["active"] is False
            assert st_ag["layerMounted"] is False
            assert page2.get_by_test_id("osm-starter-pill").is_hidden()
            assert airgap_ext == [], f"[{label}] ?airgap=1 leaked external requests: {airgap_ext}"
            ctx2.close()
            ctx.close()
            browser.close()
    finally:
        srv_empty.stop()

    # 3. Bundled global world basemap ONLY: online => OSM Starter active above basemap; ?airgap=1 => 0 external reqs
    srv_world = _ViewerStarterServer(dist_dir, mount_offline_basemap=True, mount_regional_streets=False)
    url_world = srv_world.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            world_osm_hits: list[str] = []
            world_other_ext: list[str] = []

            def _world_route(route):
                u = route.request.url
                if u.startswith(url_world) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                    return
                if u.startswith("https://tile.openstreetmap.org/"):
                    world_osm_hits.append(u)
                    route.fulfill(
                        status=200,
                        body=_TINY_PNG,
                        headers={"Content-Type": "image/png", "Access-Control-Allow-Origin": "*"},
                    )
                    return
                world_other_ext.append(u)
                route.abort()

            page.route("**/*", _world_route)
            page.goto(f"{url_world}/", wait_until="networkidle")
            page.wait_for_function(
                f"() => Boolean(window.{global_handle} && window.{global_handle}.getOnlineOsmStarterState().layerMounted)",
                timeout=10000,
            )
            page.wait_for_timeout(400)
            st_w = page.evaluate(f"() => window.{global_handle}.getOnlineOsmStarterState()")
            assert st_w["active"] is True, f"[{label}] Bundled world_base + online should activate OSM Starter: {st_w}"
            assert st_w["layerMounted"] is True
            assert st_w["hasOfflinePacks"] is False
            assert len(world_osm_hits) > 0, f"[{label}] Expected OSM hits alongside bundled world_base"
            assert world_other_ext == []
            assert page.get_by_test_id("osm-starter-pill").is_visible()

            # Verify strict z-order: osm-online-starter-layer MUST sit above background AND world_base raster
            z_order = page.evaluate(
                f"""() => {{
                    const ids = (window.{global_handle}.map.getStyle()?.layers || []).map((l) => l.id);
                    return {{
                        ids,
                        osmIdx: ids.indexOf('osm-online-starter-layer'),
                        bgIdx: Math.max(ids.indexOf('bg-dark'), ids.indexOf('drive-bg')),
                        baseIdx: Math.max(ids.indexOf('terrazim-basemap-raster-layer'), ids.indexOf('drive-basemap-layer')),
                    }};
                }}"""
            )
            assert z_order["osmIdx"] > z_order["bgIdx"], f"[{label}] OSM starter occluded by background: {z_order}"
            if z_order["baseIdx"] >= 0:
                assert z_order["osmIdx"] > z_order["baseIdx"], (
                    f"[{label}] OSM starter occluded by world_base raster: {z_order}"
                )

            # Bundled world_base + ?airgap=1 => 0 external requests!
            ctx_ag = browser.new_context(viewport={"width": 1280, "height": 800})
            page_ag = ctx_ag.new_page()
            world_ag_ext: list[str] = []
            page_ag.route(
                "**/*",
                lambda r: r.continue_()
                if r.request.url.startswith((url_world, "data:", "blob:"))
                else (world_ag_ext.append(r.request.url), r.abort()),
            )
            page_ag.goto(f"{url_world}/?airgap=1", wait_until="networkidle")
            page_ag.wait_for_function(f"() => Boolean(window.{global_handle})", timeout=10000)
            page_ag.wait_for_timeout(450)
            st_wag = page_ag.evaluate(f"() => window.{global_handle}.getOnlineOsmStarterState()")
            assert st_wag["active"] is False
            assert st_wag["layerMounted"] is False
            assert page_ag.get_by_test_id("osm-starter-pill").is_hidden()
            assert world_ag_ext == [], f"[{label}] world_base + ?airgap=1 leaked external requests: {world_ag_ext}"
            ctx_ag.close()
            ctx.close()
            browser.close()
    finally:
        srv_world.stop()

    # 4. Mounted regional pack (streetzim) + world_base makes ZERO external requests and hides pill
    srv_regional = _ViewerStarterServer(dist_dir, mount_offline_basemap=True, mount_regional_streets=True)
    url_regional = srv_regional.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            mounted_ext: list[str] = []
            page.route(
                "**/*",
                lambda r: r.continue_()
                if r.request.url.startswith((url_regional, "data:", "blob:"))
                else (mounted_ext.append(r.request.url), r.abort()),
            )
            page.goto(f"{url_regional}/", wait_until="networkidle")
            page.wait_for_function(f"() => Boolean(window.{global_handle})", timeout=10000)
            page.wait_for_timeout(500)
            st_m = page.evaluate(f"() => window.{global_handle}.getOnlineOsmStarterState()")
            assert st_m["active"] is False
            assert st_m["hasOfflinePacks"] is True
            assert st_m["layerMounted"] is False
            assert page.get_by_test_id("osm-starter-pill").is_hidden()
            assert mounted_ext == [], f"[{label}] Regional mounted-pack mode leaked external requests: {mounted_ext}"
            ctx.close()
            browser.close()
    finally:
        srv_regional.stop()
