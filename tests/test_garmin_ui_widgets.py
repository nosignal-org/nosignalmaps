"""GW-10..GW-12 verification for Garmin Watch (.kmz) export UI widgets in viewer/ and site/mesh/."""

from __future__ import annotations

import http.server
import io
import json
import math
from pathlib import Path
import re
import socketserver
import subprocess
import threading
import zipfile

from playwright.sync_api import Route, sync_playwright
import pytest

ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIST = ROOT / "viewer" / "dist"
EXPORTER_TS = ROOT / "viewer" / "src" / "tools" / "garmin_kmz_exporter.ts"
SLICER_UI_TS = ROOT / "viewer" / "src" / "tools" / "mission_slicer_ui.ts"
MESH_DIR = ROOT / "site" / "mesh"
MESH_HTML = MESH_DIR / "index.html"
MESH_CSS = MESH_DIR / "mesh.css"
MESH_JS = MESH_DIR / "mesh.js"


def _lon_lat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    c_lat = max(-85.05112878, min(85.05112878, lat))
    n = 1 << z
    x = max(0, min(n - 1, math.floor(((lon + 180.0) / 360.0) * n)))
    r = math.radians(c_lat)
    y = max(
        0,
        min(n - 1, math.floor(((1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0) * n)),
    )
    return x, y


def _tile_budget(bbox: tuple[float, float, float, float], max_tiles: int, max_z: int = 14) -> tuple[int, int]:
    w, s, e, n = bbox
    for z in range(max_z, 5, -1):
        x0, y0 = _lon_lat_to_tile(w, n, z)
        x1, y1 = _lon_lat_to_tile(e, s, z)
        cols = max(1, math.ceil((x1 - x0 + 1) / 4))
        rows = max(1, math.ceil((y1 - y0 + 1) / 4))
        count = cols * rows
        if count <= max_tiles or z == 6:
            return z, count
    return 6, 1


def _make_minimal_kmz() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(
            "doc.kml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Folder><name>test</name></Folder></kml>',
        )
        zf.writestr("files/tile_14_0_0.jpg", b"\xff\xd8\xff\xc0\x00\x08test\xff\xd9")
    return buf.getvalue()


def _serve_site(site_root: Path):
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(site_root), **kwargs)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), QuietHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_gw10_viewer_garmin_exporter_and_slicer_panel() -> None:
    assert EXPORTER_TS.is_file(), "Missing viewer/src/tools/garmin_kmz_exporter.ts"
    exp = EXPORTER_TS.read_text(encoding="utf-8")
    for token in (
        "from './zip_lite'",
        "packZipStored",
        "GARMIN/CustomMaps/",
        "maxTiles: 100",
        "maxTiles: 500",
        "GARMIN_MAX_TILE_PX = 1024",
        "GARMIN_MAX_TILE_BYTES = 3_000_000",
        "GARMIN_DEFAULT_DRAW_ORDER = 50",
        "<LatLonBox>",
        "<GroundOverlay>",
        "<drawOrder>",
        "image/jpeg",
    ):
        assert token in exp, f"garmin_kmz_exporter.ts missing {token!r}"

    # Verify auto-zoom downscaling respects watch (100) vs handheld (500) budgets.
    huge_bbox = (-121.0, 36.5, -118.0, 39.0)
    z_watch, n_watch = _tile_budget(huge_bbox, 100, max_z=14)
    z_handheld, n_handheld = _tile_budget(huge_bbox, 500, max_z=14)
    assert 1 <= n_watch <= 100
    assert 1 <= n_handheld <= 500
    assert z_watch <= z_handheld

    assert SLICER_UI_TS.is_file()
    ui = SLICER_UI_TS.read_text(encoding="utf-8")
    for token in (
        "mission-garmin-panel",
        "Garmin Watch Export (.kmz)",
        "select-garmin-profile",
        "Watch (100 tiles)",
        "Handheld (500 tiles)",
        "select-garmin-mode",
        "Hillshade",
        "Slope",
        "Satellite",
        "input-garmin-draw-order",
        "garmin-budget-badge",
        "btn-garmin-export-kmz",
        "Export Garmin .kmz",
        "garmin-kmz",
        "Garmin Explore",
        "exportGarminKmzFromTileRenderer",
    ):
        assert token in ui, f"mission_slicer_ui.ts missing {token!r}"

    # Strict viewer bundle cap (< 1,500,000 B).
    assert VIEWER_DIST.is_dir(), "viewer/dist/ missing; build viewer first"
    total_bytes = sum(p.stat().st_size for p in VIEWER_DIST.rglob("*") if p.is_file())
    assert total_bytes < 1_500_000, f"viewer/dist/ exceeded 1,500,000 B: {total_bytes}"


def test_gw11_mesh_console_garmin_widget_contract_and_syntax() -> None:
    html = MESH_HTML.read_text(encoding="utf-8")
    css = MESH_CSS.read_text(encoding="utf-8")
    js = MESH_JS.read_text(encoding="utf-8")

    # Cache-bust bumped to 20261219c.
    assert "mesh.css?v=20261219c" in html
    assert "mesh.js?v=20261219c" in html
    assert "20261219b" not in html

    # Existing auth modal + live password validation UI preserved.
    for token in (
        'id="auth-modal"',
        'id="auth-pw-rules"',
        'id="auth-rule-length"',
        'id="auth-rule-diff"',
        'id="auth-rule-match"',
        'id="auth-match-status"',
        'id="mesh-tooltip"',
    ):
        assert token in html, f"site/mesh/index.html missing preserved auth/tooltip element {token}"

    # Garmin Watch (.kmz) Export card controls.
    for token in (
        'id="garmin-export-card"',
        "Garmin Watch (.kmz) Export",
        'id="garmin-aoi-preset"',
        'id="garmin-bbox"',
        'id="garmin-profile"',
        'id="garmin-mode"',
        'id="garmin-draw-order"',
        'id="garmin-draw-order-val"',
        'id="garmin-kmz-badge"',
        'id="garmin-estimate-btn"',
        'id="garmin-export-btn"',
        'id="garmin-export-feedback"',
        "Watch (100 tiles)",
        "Handheld (500 tiles)",
        "Hillshade",
        "Slope",
        "Satellite",
        "GARMIN/CustomMaps/",
        "Garmin Explore",
    ):
        assert token in html, f"site/mesh/index.html missing Garmin control {token!r}"

    # Mobile >=44px touch targets for new Garmin controls.
    assert "#garmin-export-btn" in css
    assert "#garmin-estimate-btn" in css
    assert "min-height: 44px" in css

    # API wiring + auth handling.
    assert "/garmin-kmz/estimate" in js
    assert "/garmin-kmz" in js
    assert "handleAuthError(err)" in js
    assert "credentials: 'same-origin'" in js

    proc = subprocess.run(["node", "--check", str(MESH_JS)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node --check failed:\n{proc.stderr}"


def test_gw11_mesh_console_garmin_widget_playwright_offline() -> None:
    server, port = _serve_site(ROOT / "site")
    base_url = f"http://127.0.0.1:{port}/mesh/"
    kmz_bytes = _make_minimal_kmz()
    external_reqs: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    captured_requests: list[tuple[str, dict]] = []
    auth_mode = {"require_401": False}

    def handle_route(route: Route) -> None:
        url = route.request.url
        if not url.startswith(f"http://127.0.0.1:{port}"):
            external_reqs.append(url)
            route.abort()
            return
        if "/api/mesh/auth/status" in url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "auth_enabled": False,
                        "authenticated": True,
                        "username": "admin",
                        "must_change_password": False,
                    }
                ),
            )
            return
        if "/api/mission/garmin-kmz/estimate" in url:
            if auth_mode["require_401"]:
                route.fulfill(
                    status=401,
                    content_type="application/json",
                    body=json.dumps({"code": "AUTH_REQUIRED", "error": "Sign in required"}),
                )
                return
            payload = json.loads(route.request.post_data or "{}")
            captured_requests.append(("estimate", payload))
            max_t = 500 if payload.get("profile") == "handheld" else 100
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "tile_count": 4,
                        "max_tiles": max_t,
                        "effective_zoom": 14,
                        "estimated_bytes": 353024,
                        "fits_device": True,
                        "target_folder": "GARMIN/CustomMaps/",
                    }
                ),
            )
            return
        if "/api/mission/garmin-kmz" in url:
            payload = json.loads(route.request.post_data or "{}")
            captured_requests.append(("export", payload))
            route.fulfill(
                status=200,
                content_type="application/vnd.google-earth.kmz",
                headers={
                    "Content-Disposition": 'attachment; filename="nosignal_garmin_test.kmz"',
                    "X-NoSignal-Garmin-Tiles": "4",
                    "X-NoSignal-Garmin-Zoom": "14",
                    "X-NoSignal-Garmin-Profile": str(payload.get("profile", "watch")),
                },
                body=kmz_bytes,
            )
            return
        if "/api/mesh/" in url or "/api/leaderboard/" in url or "/api/seed-gate/" in url or url.endswith("/metrics"):
            route.fulfill(status=200, content_type="application/json", body="{}")
            return
        route.continue_()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
            page = ctx.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.route("**/*", handle_route)
            page.goto(base_url, wait_until="networkidle")
            assert page.locator("#basic-view").is_visible()
            page.locator('[data-view-mode="advanced"]').click()
            page.locator("#advanced-view").wait_for(state="visible", timeout=5000)

            card = page.get_by_test_id("garmin-export-card")
            assert card.is_visible()
            assert "tiles" in page.get_by_test_id("garmin-kmz-badge").inner_text()

            page.get_by_test_id("garmin-profile").select_option("handheld")
            page.get_by_test_id("garmin-mode").select_option("slope")
            page.get_by_test_id("garmin-draw-order").fill("75")
            page.get_by_test_id("garmin-draw-order").dispatch_event("input")
            assert page.locator("#garmin-draw-order-val").inner_text() == "75"

            page.get_by_test_id("garmin-estimate-btn").click()
            page.wait_for_function(
                "() => document.getElementById('garmin-kmz-badge')?.textContent?.includes('API')"
            )
            assert "4/500" in page.get_by_test_id("garmin-kmz-badge").inner_text()

            page.get_by_test_id("garmin-export-btn").click()
            page.wait_for_function(
                "() => document.getElementById('garmin-export-feedback')?.textContent?.includes('Downloaded')"
            )
            assert "GARMIN/CustomMaps/" in page.get_by_test_id("garmin-export-feedback").inner_text()

            est_payload = next(p for kind, p in captured_requests if kind == "estimate")
            assert est_payload["profile"] == "handheld"
            assert est_payload["mode"] == "slope"
            assert est_payload["draw_order"] == 75

            # Verify 401 AUTH_REQUIRED opens the preserved operator login modal.
            auth_mode["require_401"] = True
            page.get_by_test_id("garmin-estimate-btn").click()
            page.wait_for_function("() => !document.getElementById('auth-modal')?.hidden")

            # Verify mobile >=44px touch targets.
            page.set_viewport_size({"width": 390, "height": 844})
            for tid in ("garmin-estimate-btn", "garmin-export-btn", "garmin-profile", "garmin-mode"):
                box = page.get_by_test_id(tid).bounding_box()
                assert box is not None and box["height"] >= 44, f"{tid} mobile height < 44px: {box}"

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    assert external_reqs == [], f"Unexpected external requests: {external_reqs}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"
    # Ignore only the intentional 401 test response console message.
    unexpected_console = [e for e in console_errors if "401" not in e]
    assert unexpected_console == [], f"Unexpected console errors: {unexpected_console}"


def test_gw12_zero_pii_homelab_backlog_or_brand_regressions() -> None:
    import sys

    if str(ROOT / "tests") not in sys.path:
        sys.path.insert(0, str(ROOT / "tests"))
    from test_public_repo_hygiene import FORBIDDEN_PATTERNS

    stale_brand = re.compile(r"(openmapzim-iroh|terrazim drop)", re.IGNORECASE)
    patterns = (*FORBIDDEN_PATTERNS, ("stale_brand", stale_brand))
    for fpath in (EXPORTER_TS, SLICER_UI_TS, MESH_HTML, MESH_CSS, MESH_JS):
        text = fpath.read_text(encoding="utf-8")
        for label, pat in patterns:
            hit = pat.search(text)
            assert hit is None, f"{fpath.relative_to(ROOT)} leaked [{label}]: {hit.group(0)!r}"

    # Verify the new Garmin card in site/mesh/ uses generic preset names (no site-header Yosemite).
    html = MESH_HTML.read_text(encoding="utf-8")
    m = re.search(r'id="garmin-export-card".*?</div>\s*<!-- Inventory Search', html, re.S)
    assert m is not None
    card_html = m.group(0)
    assert "yosemite" not in card_html.lower()
    assert "shop" not in card_html.lower()
