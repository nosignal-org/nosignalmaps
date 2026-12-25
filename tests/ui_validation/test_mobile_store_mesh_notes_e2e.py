"""Exhaustive Playwright E2E validation for Mobile Companion:
Layer Store, Cart, Presets, QR Share, Area Scope, Share/Drop, Team, Mesh,
Community Custom UI Directory, Settings, and FieldNotes v2.0.

Uses real Zion ZIMs when `CUJ_ZIM_DIR` env var points to a local missions directory;
otherwise falls back cleanly to a temporary synthetic archive directory (zero hardcoded paths).
"""

from __future__ import annotations

import functools
import http.server
import json
import os
from pathlib import Path
import socketserver
import tempfile
import threading
import urllib.error
import urllib.request

import mercantile
from playwright.sync_api import sync_playwright
import pytest

from terrazim.mission.server import MissionServerConfig, create_mission_server

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPANION_DIST = REPO_ROOT / "apps" / "mobile-companion" / "dist"


def _build_synthetic_downloads_dir(base: Path) -> Path:
    downloads_dir = base / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    t12 = mercantile.tile(-113.0263, 37.2982, 12)
    t13 = mercantile.tile(-113.0263, 37.2982, 13)
    t14 = mercantile.tile(-113.0263, 37.2982, 14)
    idx_payload = {
        "schema": "terrazim.idx.v1",
        "region": "us-ut-zion",
        "bounds": [-113.20, 37.15, -112.85, 37.45],
        "tiers": {
            "terrain-base": {
                f"12/{t12.x}/{t12.y}": [1024, 36000],
                f"13/{t13.x}/{t13.y}": [37024, 52000],
            },
            "terrain-lidar": {
                f"14/{t14.x}/{t14.y}": [89024, 41000],
            },
        },
    }
    (downloads_dir / "terrazim_us-ut-zion.zim.idx").write_text(
        json.dumps(idx_payload),
        encoding="utf-8",
    )
    return downloads_dir


class _CombinedCompanionHandler(http.server.SimpleHTTPRequestHandler):
    """Serves static mobile-companion dist AND proxies /api/* to a live Mission Slicer."""

    api_origin: str = ""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _proxy_api(self, method: str) -> None:
        target = f"{self.api_origin}{self.path}"
        body = None
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            body = self.rfile.read(length)
        headers: dict[str, str] = {}
        for k in ("Content-Type", "Accept"):
            if self.headers.get(k):
                headers[k] = self.headers[k]
        req = urllib.request.Request(target, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read()
                self.send_response(resp.status)
                for hk, hv in resp.headers.items():
                    if hk.lower() in ("transfer-encoding", "connection", "content-length"):
                        continue
                    self.send_header(hk, hv)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as err:
            data = err.read()
            self.send_response(err.code)
            self.send_header("Content-Type", err.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            self._proxy_api("GET")
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            self._proxy_api("POST")
            return
        self.send_error(405)


class _ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


@pytest.fixture()
def mobile_e2e_env(tmp_path: Path):
    if not (COMPANION_DIST / "index.html").is_file():
        pytest.skip("apps/mobile-companion/dist not built")

    cuj_env = os.environ.get("CUJ_ZIM_DIR", "").strip()
    cuj_path = Path(cuj_env) if cuj_env else None
    using_real_zims = bool(cuj_path and cuj_path.is_dir())
    downloads_dir = cuj_path if using_real_zims else _build_synthetic_downloads_dir(tmp_path)

    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir(parents=True, exist_ok=True)
    fieldnotes_store = tmp_path / "fieldnotes_store.json"

    cfg = MissionServerConfig(
        tiles_dir=tiles_dir,
        downloads_dir=downloads_dir,
        cache_dir=tmp_path / "cache",
    )
    api_srv = create_mission_server(host="127.0.0.1", port=0, config=cfg)
    api_srv.fieldnotes_store_path = fieldnotes_store  # type: ignore[attr-defined]
    api_port = api_srv.server_address[1]
    api_origin = f"http://127.0.0.1:{api_port}"
    api_thread = threading.Thread(target=api_srv.serve_forever, daemon=True)
    api_thread.start()

    class _BoundHandler(_CombinedCompanionHandler):
        pass

    _BoundHandler.api_origin = api_origin
    handler = functools.partial(_BoundHandler, directory=str(COMPANION_DIST))
    web_srv = _ThreadingTCPServer(("127.0.0.1", 0), handler)
    web_port = web_srv.server_address[1]
    web_origin = f"http://127.0.0.1:{web_port}"
    web_thread = threading.Thread(target=web_srv.serve_forever, daemon=True)
    web_thread.start()

    try:
        yield {
            "web_origin": web_origin,
            "api_origin": api_origin,
            "using_real_zims": using_real_zims,
            "fieldnotes_store": fieldnotes_store,
            "tmp_path": tmp_path,
        }
    finally:
        web_srv.shutdown()
        web_srv.server_close()
        api_srv.shutdown()
        api_srv.server_close()


def test_mobile_store_share_team_more_and_fieldnotes_exhaustive_e2e(mobile_e2e_env) -> None:
    web_origin = mobile_e2e_env["web_origin"]
    fieldnotes_store: Path = mobile_e2e_env["fieldnotes_store"]
    tmp_path: Path = mobile_e2e_env["tmp_path"]

    console_errors: list[str] = []
    page_errors: list[str] = []
    local_http_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 390, "height": 844},
            device_scale_factor=2,
            accept_downloads=True,
        )
        page = context.new_page()

        # Block accidental external network fetches while letting localhost work natively
        aborted_external: list[str] = []

        def _block_external(route) -> None:
            url = route.request.url
            if url.startswith(web_origin) or url.startswith("data:") or url.startswith("blob:"):
                route.continue_()
            else:
                aborted_external.append(url)
                route.abort()

        page.route("**/*", _block_external)

        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "response",
            lambda resp: local_http_errors.append(f"{resp.status} {resp.url}")
            if resp.url.startswith(web_origin) and resp.status >= 400
            else None,
        )

        page.goto(f"{web_origin}/index.html?offline=1", wait_until="domcontentloaded")
        page.wait_for_selector("#tab-maps", timeout=10000)
        page.wait_for_selector("#btn-fieldnotes-toggle", timeout=10000)

        # =====================================================================
        # 1. MAPS TAB — LAYER STORE, AREA SCOPE, PRESETS, QR, CART & CATALOG
        # =====================================================================
        page.click("#tab-maps")
        assert page.locator("#sheet-maps").is_visible()
        assert page.locator("#ls-area-scope-switcher").is_visible()

        # Point Map Server URL to our live local Mission Slicer first so preflight & catalog hit real API
        page.fill("#maps-server-url", web_origin)
        page.locator("#maps-server-url").dispatch_event("change")
        page.click("#btn-maps-load-catalog")
        page.wait_for_timeout(400)
        if mobile_e2e_env["using_real_zims"]:
            # Real Zion ZIMs should populate catalog packs
            assert page.locator("#maps-catalog-list li").count() >= 1
        page.click("#btn-maps-scan-lan")
        page.wait_for_timeout(200)
        assert page.locator("#offline-storage-summary").is_visible()

        # Exercise ALL 5 Area Scope tabs on inline mount
        for scope in ("pace", "polygon", "pace_polygon", "full_region", "current_view"):
            btn = page.locator(f'#ls-area-scope-switcher [data-ls-scope="{scope}"]')
            btn.click()
            assert btn.get_attribute("aria-selected") == "true"
            if scope == "full_region":
                region_sel = page.locator("#ls-area-scope-switcher [data-ls-region-select]")
                assert region_sel.is_visible()
                options = region_sel.locator("option").all()
                assert len(options) >= 2
                second_val = options[1].get_attribute("value")
                assert second_val
                region_sel.select_option(second_val)

        # Toggle +2 mi buffer on Current View
        buf_btn = page.locator('#ls-area-scope-switcher [data-ls-action="toggle-view-buffer"]')
        buf_btn.click()
        assert "Buffer On" in buf_btn.inner_text()
        buf_btn.click()

        # Open Layer Store Modal
        page.click("#btn-open-layer-store")
        page.wait_for_selector("#ns-layer-store-modal", timeout=5000)

        # Verify all visible preview images in Layer Store loaded cleanly (0 broken)
        broken_imgs = page.evaluate(
            """() => {
                const imgs = Array.from(document.querySelectorAll('#ns-layer-store-modal img'));
                return imgs.filter(i => i.complete && i.naturalWidth === 0).map(i => i.getAttribute('src'));
            }"""
        )
        assert broken_imgs == [], f"Broken layer preview images: {broken_imgs}"

        # Search input filters cards & preserves input
        search_inp = page.locator("#ls-store-search")
        total_cards = page.locator("#ns-layer-store-modal [data-layer-card]").count()
        assert total_cards >= 16
        search_inp.fill("LiDAR")
        lidar_cards = page.locator("#ns-layer-store-modal [data-layer-card]").count()
        assert 1 <= lidar_cards < total_cards
        search_inp.fill("")
        assert page.locator("#ns-layer-store-modal [data-layer-card]").count() == total_cards

        # Exercise ALL Category filter pills
        cat_pills = page.locator("#ns-layer-store-modal [data-ls-cat]")
        cat_count = cat_pills.count()
        assert cat_count >= 7
        for idx in range(cat_count):
            pill = cat_pills.nth(idx)
            cat_id = pill.get_attribute("data-ls-cat")
            pill.click()
            assert page.locator(f'#ns-layer-store-modal [data-ls-cat="{cat_id}"]').get_attribute("aria-selected") == "true"
            assert page.locator("#ns-layer-store-modal [data-layer-card]").count() >= 1
        # Reset back to 'all'
        page.click('#ns-layer-store-modal [data-ls-cat="all"]')

        # Presets dropdown in Layer Store — apply each built-in preset & verify cart updates
        preset_toggle = page.locator('#ns-layer-store-modal [data-ls-action="toggle-presets-menu"]')
        assert preset_toggle.is_visible()
        for preset_id, expected_substr in (
            ("trailrig-overland", "TrailRig"),
            ("helm-marine", "Marine"),
            ("ham-emcomm-rf", "HAM"),
            ("sar-atak-full", "SAR"),
            ("backcountry-hiker", "Backcountry"),
        ):
            preset_toggle.click()
            page.wait_for_selector("#ls-store-presets-menu", timeout=3000)
            page.click(f'#ls-store-presets-menu [data-ls-apply-preset="{preset_id}"]')
            assert expected_substr.lower() in page.locator("#ns-layer-store-modal .ls-head-title").inner_text().lower()

        # QR Share modal from Layer Store: open, verify SVG + URI, test invalid & valid import, close
        page.click('#ns-layer-store-modal [data-ls-action="open-qr"]')
        page.wait_for_selector("#ns-preset-qr-modal", timeout=5000)
        assert page.locator("#ls-preset-qr-svg svg").count() == 1
        qr_uri = page.locator("#ls-preset-qr-uri").inner_text().strip()
        assert qr_uri.startswith("nosignalmaps://p?v=1&d=")
        page.click('#ns-preset-qr-modal [data-ls-action="copy-qr-uri"]')
        # Invalid import shows error
        page.fill("#ls-import-qr-input", "not-a-valid-preset")
        page.click('#ns-preset-qr-modal [data-ls-action="import-qr"]')
        assert "Invalid preset" in page.locator("#ns-preset-qr-modal").inner_text()
        # Valid import succeeds & closes QR modal
        page.fill("#ls-import-qr-input", qr_uri)
        page.click('#ns-preset-qr-modal [data-ls-action="import-qr"]')
        assert page.locator("#ns-preset-qr-modal").count() == 0

        # + Add / Remove layer cards (toggle ham layer)
        ham_btn = page.locator('#ns-layer-store-modal [data-ls-toggle-layer="ham"]')
        was_added = "In Cart" in ham_btn.inner_text()
        ham_btn.click()
        assert ("In Cart" in ham_btn.inner_text()) != was_added
        ham_btn.click()
        assert ("In Cart" in ham_btn.inner_text()) == was_added

        # Layer info 'i' modal (open on terrain_uhd, test zoom control, close)
        page.click('#ns-layer-store-modal [data-layer-card="terrain_uhd"] .ls-detail-btn')
        page.wait_for_selector("#ns-layer-detail-modal", timeout=5000)
        assert "UHD" in page.locator("#ns-layer-detail-modal").inner_text()
        page.click('#ns-layer-detail-modal [data-ls-detail-opt="terrain_uhd:z16"]')
        assert page.locator('#ns-layer-detail-modal [data-ls-detail-opt="terrain_uhd:z16"]').evaluate(
            "el => el.classList.contains('active')"
        )
        page.click('#ns-layer-detail-modal [data-ls-action="close-detail"]')
        assert page.locator("#ns-layer-detail-modal").count() == 0

        # Open Cart & Checkout modal from Layer Store footer
        page.click('#ns-layer-store-modal [data-ls-action="open-cart"]')
        page.wait_for_selector("#ns-cart-checkout-modal", timeout=5000)

        # Save a custom preset, verify chip appears, then delete it
        page.click('#ns-cart-checkout-modal [data-ls-action="toggle-new-preset"]')
        page.fill("#ls-new-preset-name", "Zion QA Pack")
        page.click('#ns-cart-checkout-modal [data-ls-action="create-preset"]')
        assert "Zion QA Pack" in page.locator("#ns-cart-checkout-modal .ls-preset-grid").inner_text()
        page.click('#ns-cart-checkout-modal [data-ls-action="save-default"]')
        page.locator('#ns-cart-checkout-modal [aria-label="Delete Zion QA Pack"]').click()
        assert "Zion QA Pack" not in page.locator("#ns-cart-checkout-modal .ls-preset-grid").inner_text()

        # Remove a layer from cart breakdown, toggle Bundle Viewer checkbox, then confirm download
        cart_rows_before = page.locator("#ns-cart-checkout-modal .ls-cart-row").count()
        assert cart_rows_before >= 2
        page.locator("#ns-cart-checkout-modal [data-ls-rm-layer]").first.click()
        assert page.locator("#ns-cart-checkout-modal .ls-cart-row").count() < cart_rows_before
        bundle_chk = page.locator('#ns-cart-checkout-modal [data-ls-opt="bundleViewer"]')
        bundle_chk.uncheck()
        assert not bundle_chk.is_checked()
        bundle_chk.check()
        assert bundle_chk.is_checked()

        # Switch to PACE scope inside Cart so download fits comfortably & triggers live /api/mission/estimate
        page.click('#ns-cart-checkout-modal [data-ls-scope="pace"]')
        assert page.locator('#ns-cart-checkout-modal [data-ls-scope="pace"]').get_attribute("aria-selected") == "true"
        page.wait_for_function(
            "() => (document.querySelector('#ns-cart-checkout-modal')?.textContent || '').includes('preflight')",
            timeout=5000,
        )

        # Confirm checkout button closes modals and updates download status
        page.click("#btn-checkout-start")
        assert page.locator("#ns-cart-checkout-modal").count() == 0
        assert page.locator("#ns-layer-store-modal").count() == 0

        # Verify Escape closes Layer Store modal cleanly
        page.click("#btn-open-layer-store")
        page.wait_for_selector("#ns-layer-store-modal", timeout=3000)
        page.keyboard.press("Escape")
        assert page.locator("#ns-layer-store-modal").count() == 0

        # Quick Area & Layer Controls details toggle
        classic_details = page.locator("#maps-classic-controls")
        classic_details.locator("summary").click()
        assert classic_details.evaluate("el => el.open") is True
        page.locator("#layer-ham").click(force=True)
        page.locator("#layer-ham").click(force=True)
        classic_details.locator("summary").click()
        assert classic_details.evaluate("el => el.open") is False

        # =====================================================================
        # 2. SHARE TAB — QR, NOSIGNALDROP, HOTSPOT, RECEIVE
        # =====================================================================
        page.click("#tab-share")
        assert page.locator("#sheet-share").is_visible()
        assert page.locator("#share-qr-svg svg").count() == 1
        page.click("#btn-share-text")
        page.click("#btn-drop-share-multipeer")
        page.click("#btn-drop-share-hotspot")
        # 2-QR stock camera fallback toggle
        assert not page.locator("#drop-stock-qr-panel").is_visible()
        page.locator("#chk-drop-stock-qr").click(force=True)
        assert page.locator("#drop-stock-qr-panel").is_visible()
        page.locator("#chk-drop-stock-qr").click(force=True)
        assert not page.locator("#drop-stock-qr-panel").is_visible()
        # Receive empty input -> guidance text
        page.fill("#drop-qr-input", "")
        page.click("#btn-drop-receive")
        assert "Scan a QR" in page.locator("#drop-status-line").inner_text()
        page.click("#btn-drop-scan-qr")

        # =====================================================================
        # 3. TEAM TAB — CHECK-IN BEACON, DEMO CONVOY, KML OVERLAY IMPORT
        # =====================================================================
        page.click("#tab-team")
        assert page.locator("#sheet-team").is_visible()
        page.fill("#team-callsign", "ZION-SAR1")
        page.select_option("#team-role", "sar")
        page.click("#btn-team-share-toggle")
        assert "Stop Sharing Location" in page.locator("#btn-team-share-toggle").inner_text()
        page.wait_for_function(
            "() => (document.querySelector('#team-beacon-status')?.textContent || '').includes('ZION-SAR1')",
            timeout=5000,
        )
        page.click("#btn-team-share-toggle")
        assert "Share My Location" in page.locator("#btn-team-share-toggle").inner_text()

        # Load Demo Convoy (note: closes sheet to fitBounds on map) -> reopen Team & verify 4 teammates
        page.click("#btn-load-demo-convoy")
        page.click("#tab-team")
        assert page.locator("#team-roster-list li").count() == 4
        assert "4 active" in page.locator("#overlay-summary").inner_text()

        # Import a KML overlay file via #input-package
        kml_path = tmp_path / "zion_waypoint.kml"
        kml_path.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            "<Placemark><name>Angels Landing Saddle</name>"
            "<Point><coordinates>-112.9479,37.2692,1760</coordinates></Point>"
            "</Placemark></Document></kml>",
            encoding="utf-8",
        )
        page.set_input_files("#input-package", str(kml_path))
        page.wait_for_timeout(250)
        assert "Overlays: 1" in page.locator("#overlay-summary").inner_text()

        # =====================================================================
        # 4. MORE TAB — DISPLAY, CUSTOM UI DIRECTORY, MESH, PRIVACY, UNITS
        # =====================================================================
        page.click("#tab-more")
        assert page.locator("#sheet-more").is_visible()

        # Display & ergonomics switches
        page.locator("#chk-oled-mode").click(force=True)
        assert page.evaluate("() => document.body.classList.contains('theme-oled')") is True
        page.locator("#chk-oled-mode").click(force=True)
        assert page.evaluate("() => document.body.classList.contains('theme-oled')") is False

        page.locator("#chk-gloved-mode").click(force=True)
        assert page.evaluate("() => document.body.classList.contains('mode-gloved')") is True
        page.locator("#chk-gloved-mode").click(force=True)
        assert page.evaluate("() => document.body.classList.contains('mode-gloved')") is False

        page.locator("#chk-allow-online-mode").click(force=True)
        page.locator("#chk-allow-online-mode").click(force=True)

        # Community Custom UI Directory
        custom_panel = page.locator("#panel-custom-uis")
        custom_panel.locator("summary").click()
        assert custom_panel.evaluate("el => el.open") is True
        assert page.locator("#custom-ui-directory-list li").count() >= 1

        # Install first starter from Community Directory
        page.locator("#custom-ui-directory-list li button.primary").first.click()
        assert page.locator("#custom-ui-installed-wrap").is_visible()
        assert page.locator("#custom-ui-installed-list li").count() >= 1

        # Share active Custom UI QR modal & verify URI round-trip via source install box
        page.click("#btn-custom-ui-share-active")
        assert page.locator("#custom-ui-qr-box").is_visible()
        assert page.locator("#custom-ui-qr-svg svg").count() == 1
        custom_qr_uri = page.locator("#custom-ui-qr-uri").input_value()
        assert custom_qr_uri.startswith("nosignalmaps://ui?")
        page.click("#btn-custom-ui-qr-copy")
        page.click("#btn-custom-ui-qr-close")
        assert not page.locator("#custom-ui-qr-box").is_visible()

        # Install via source input using the compact QR URI (zero network)
        page.fill("#custom-ui-source-input", custom_qr_uri)
        page.click("#btn-custom-ui-install")
        page.wait_for_timeout(200)

        # Export starter template JSON
        with page.expect_download() as dl_info:
            page.click("#btn-custom-ui-export-template")
        starter_dl = dl_info.value
        assert starter_dl.suggested_filename.endswith(".json")

        # Import declarative JSON file via #input-custom-ui-file
        custom_ui_file = tmp_path / "zion_custom_ui.json"
        custom_ui_file.write_text(
            json.dumps(
                {
                    "schema": "nosignalmaps.ui-profile.v1",
                    "id": "zion-qa-hud",
                    "name": "Zion QA HUD",
                    "version": "1.0.0",
                    "author": "qa",
                    "description": "Declarative QA test profile",
                    "baseProfile": "hiking",
                    "display": {
                        "defaultTheme": "dim-night",
                        "oledMode": False,
                        "batterySaver": False,
                        "disableBackdropBlur": False,
                    },
                    "touch": {"glovedMode": False, "minTargetPx": 44},
                    "tokens": {
                        "accent": "#38c985",
                        "accentContrast": "#0b0f14",
                        "bgPanel": "#0f1419",
                        "bgElevated": "#18212a",
                        "border": "#334155",
                        "textPrimary": "#f1f5f9",
                        "textMuted": "#cbd5e1",
                        "radiusPx": 12,
                        "fontScale": 1.0,
                    },
                    "widgets": ["trail_card"],
                }
            ),
            encoding="utf-8",
        )
        page.set_input_files("#input-custom-ui-file", str(custom_ui_file))
        page.wait_for_timeout(200)
        assert "Zion QA HUD" in page.locator("#profile-pill-label").inner_text()

        # Reset back to Hiking profile via More profile grid
        page.click('#sheet-more [data-profile="hiking"]')
        assert page.locator("#profile-pill-label").inner_text() == "Hiking"

        # Mesh & Advanced Sources accordion
        adv_panel = page.locator("#advanced-accordion")
        adv_panel.locator("summary").click()
        assert adv_panel.evaluate("el => el.open") is True
        page.click("#btn-mesh-toggle")
        page.wait_for_timeout(150)
        assert page.locator("#mesh-status-banner").is_visible()
        page.click("#btn-mesh-pull-ranges")
        assert "Paste a NoSignalMesh" in page.locator("#mesh-detail-line").inner_text()
        page.select_option("#seed-channel-select", "beta")
        page.select_option("#seed-channel-select", "prod")

        # Privacy & Offline Info modal
        priv_card = page.locator("#more-privacy-card")
        priv_card.locator("summary").click()
        page.click("#btn-privacy-info")
        assert page.locator("#privacy-modal").is_visible()
        page.click("#btn-privacy-close")
        assert not page.locator("#privacy-modal").is_visible()

        # Test Marine ft/m unit toggle in Layers panel via Marine profile
        page.click('#sheet-more [data-profile="marine"]')
        page.click("#btn-sheet-close")
        assert not page.locator("#bottom-sheet").is_visible()
        page.click("#btn-map-layers")
        page.wait_for_selector("#layers-panel", timeout=3000)
        page.click("#btn-layers-advanced")
        page.locator("#btn-marine-unit-m").scroll_into_view_if_needed()
        page.click("#btn-marine-unit-m")
        assert page.locator("#btn-marine-unit-m").get_attribute("aria-pressed") == "true"
        page.click("#btn-marine-unit-ft")
        assert page.locator("#btn-marine-unit-ft").get_attribute("aria-pressed") == "true"
        page.click("#btn-layers-close")
        # Restore Hiking profile via top profile pill dropdown
        page.click("#btn-profile-pill")
        page.click('[data-profile-select="hiking"]')

        # =====================================================================
        # 5. FIELDNOTES V2.0 DRAWER — SIGN, VERIFY, FILTER, SYNC, EXPORT, IMPORT
        # =====================================================================
        notes_btn = page.locator("#btn-fieldnotes-toggle")
        assert notes_btn.is_visible()
        notes_btn.click()
        page.wait_for_selector("#fieldnotes-drawer", timeout=5000)
        assert page.locator("#fieldnotes-drawer").is_visible()
        page.wait_for_function(
            "() => /Ed25519 ID: [0-9A-F]{4}-[0-9A-F]{4}/.test(document.querySelector('#fieldnotes-drawer .fn-key-btn')?.textContent || '')",
            timeout=5000,
        )

        # Create Note 1: Hazard with XSS attempt -> sanitized + Ed25519 verified
        page.click("#fieldnotes-drawer .fn-toolbar .fn-btn.primary")
        form = page.locator("#fieldnotes-drawer form.fn-form")
        assert form.is_visible()
        form.locator('input[type="text"]').fill("<script>alert(1)</script>Rockfall on West Rim")
        form.locator('.fn-chips button:has-text("Hazard")').click()
        assert form.locator(".fn-notice").is_visible()
        form.locator('.fn-chips button:has-text("S4")').click()
        form.locator('button:has-text("Use Map Center")').click()
        form.locator("textarea").fill("<img src=x onerror=alert(9)>Trail blocked near mile 2.3")
        form.locator('button[type="submit"]').click()

        page.wait_for_selector("#fieldnotes-drawer .fn-card", timeout=5000)
        card1_text = page.locator("#fieldnotes-drawer .fn-card").first.inner_text()
        assert "Rockfall on West Rim" in card1_text
        assert "<script>" not in card1_text
        assert "<img" not in card1_text
        assert "ed25519 ✓" in card1_text.lower()
        assert page.locator("#btn-fieldnotes-toggle .fn-rail-badge").inner_text() == "1"

        # Create Note 2: Water source
        page.click("#fieldnotes-drawer .fn-toolbar .fn-btn.primary")
        form.locator('input[type="text"]').fill("Emerald Pools Spring")
        form.locator('.fn-chips button:has-text("Water")').click()
        form.locator('.fn-chips button:has-text("S2")').click()
        form.locator('button:has-text("Use Map Center")').click()
        form.locator("textarea").fill("Clear cold flow; filter recommended.")
        form.locator('button[type="submit"]').click()
        page.wait_for_function(
            "() => document.querySelectorAll('#fieldnotes-drawer .fn-card').length === 2",
            timeout=5000,
        )

        # Category filter chips
        page.locator('#fieldnotes-drawer > .fn-body > .fn-chips button:has-text("Water")').click()
        page.wait_for_function(
            "() => document.querySelectorAll('#fieldnotes-drawer .fn-card').length === 1",
            timeout=5000,
        )
        assert "Emerald Pools Spring" in page.locator("#fieldnotes-drawer .fn-card").first.inner_text()

        page.locator('#fieldnotes-drawer > .fn-body > .fn-chips button:has-text("All")').click()
        page.wait_for_function(
            "() => document.querySelectorAll('#fieldnotes-drawer .fn-card').length === 2",
            timeout=5000,
        )

        # Search filter
        fn_search = page.locator('#fieldnotes-drawer input[type="search"]')
        fn_search.fill("Rockfall")
        page.wait_for_function(
            "() => document.querySelectorAll('#fieldnotes-drawer .fn-card').length === 1",
            timeout=5000,
        )
        fn_search.fill("")
        page.wait_for_function(
            "() => document.querySelectorAll('#fieldnotes-drawer .fn-card').length === 2",
            timeout=5000,
        )

        # Sync with live local Mission Slicer (/api/fieldnotes)
        page.locator('#fieldnotes-drawer button:has-text("Sync")').click()
        page.wait_for_function(
            "() => (document.querySelector('#fieldnotes-drawer .fn-status')?.textContent || '').includes('Synced: pushed 2')",
            timeout=5000,
        )
        assert fieldnotes_store.is_file()
        persisted = json.loads(fieldnotes_store.read_text(encoding="utf-8"))
        assert len(persisted.get("notes", [])) == 2

        # Export signed .fieldnotes.json bundle
        with page.expect_download() as fn_dl_info:
            page.locator('#fieldnotes-drawer button:has-text("Export Signed")').click()
        fn_dl = fn_dl_info.value
        assert fn_dl.suggested_filename.endswith(".fieldnotes.json")
        exported_path = tmp_path / "exported.fieldnotes.json"
        fn_dl.save_as(str(exported_path))
        bundle_data = json.loads(exported_path.read_text(encoding="utf-8"))
        assert bundle_data["schema"] == "nosignal.fieldnotes.bundle.v2"
        assert len(bundle_data["events"]) == 2
        assert len(bundle_data["signature"]) == 128

        # Delete both notes & verify empty state
        for _ in range(2):
            page.locator('#fieldnotes-drawer .fn-card button:has-text("Delete")').first.click()
            page.wait_for_timeout(150)
        assert page.locator("#fieldnotes-drawer .fn-card").count() == 0
        assert page.locator("#fieldnotes-drawer .fn-empty").is_visible()

        # Re-import valid signed bundle -> both notes restored & verified
        fn_file_input = page.locator('#fieldnotes-drawer input[type="file"]')
        fn_file_input.set_input_files(str(exported_path))
        page.wait_for_function(
            "() => document.querySelectorAll('#fieldnotes-drawer .fn-card').length === 2",
            timeout=5000,
        )
        assert "Imported 2 verified" in page.locator("#fieldnotes-drawer .fn-status").inner_text()

        # Tampered bundle MUST be rejected
        tampered_bundle = json.loads(json.dumps(bundle_data))
        tampered_bundle["events"][0]["title"] = "Tampered Evil Title"
        tampered_path = tmp_path / "tampered.fieldnotes.json"
        tampered_path.write_text(json.dumps(tampered_bundle), encoding="utf-8")
        fn_file_input.set_input_files(str(tampered_path))
        page.wait_for_function(
            "() => (document.querySelector('#fieldnotes-drawer .fn-status')?.textContent || '').includes('rejected')",
            timeout=5000,
        )
        assert "Tampered Evil Title" not in page.locator("#fieldnotes-drawer .fn-list").inner_text()

        # Verify Fly To button on note card closes drawer cleanly, then reopen
        page.locator('#fieldnotes-drawer .fn-card button:has-text("Fly To")').first.click()
        assert not page.locator("#fieldnotes-drawer").is_visible()
        notes_btn.click()
        page.wait_for_selector("#fieldnotes-drawer .fn-card", timeout=5000)

        # Verify IndexedDB persistence across a real page reload
        fp_before = page.locator("#fieldnotes-drawer .fn-key-btn").inner_text()
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#btn-fieldnotes-toggle", timeout=10000)
        page.click("#btn-fieldnotes-toggle")
        page.wait_for_function(
            "() => document.querySelectorAll('#fieldnotes-drawer .fn-card').length === 2",
            timeout=5000,
        )
        assert page.locator("#fieldnotes-drawer .fn-key-btn").inner_text() == fp_before

        # Close Notes drawer
        page.click("#fieldnotes-drawer .fn-close-btn")
        assert not page.locator("#fieldnotes-drawer").is_visible()

        browser.close()

    assert aborted_external == [], f"Unexpected external network requests: {aborted_external}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"
    assert console_errors == [], f"Console errors: {console_errors}"
    assert local_http_errors == [], f"Local HTTP >=400 errors: {local_http_errors}"
