"""End-to-end validation for the Activity Profile dropdown selector & Custom UI installer/QR/directory."""

from __future__ import annotations

import functools
import http.server
import json
import os
from pathlib import Path
import socketserver
import tempfile
import threading

from playwright.sync_api import sync_playwright

COMPANION_DIST = Path(__file__).resolve().parents[1] / "apps" / "mobile-companion" / "dist"
SCREENSHOT_DIR = Path(
    os.environ.get("CUSTOM_UI_PREVIEW_DIR", str(Path(tempfile.gettempdir()) / "custom_ui_preview"))
)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


def _start_static_server(directory: Path) -> tuple[socketserver.TCPServer, str]:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


def test_profile_dropdown_and_custom_ui_marketplace() -> None:
    assert COMPANION_DIST.exists(), "Build apps/mobile-companion first"
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    srv, base_url = _start_static_server(COMPANION_DIST)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
            page = context.new_page()

            # Mock GitHub raw manifest fetch for shorthand install test
            mock_github_ui = {
                "schema": "nosignalmaps.ui-profile.v1",
                "id": "alice-canyon-sar",
                "name": "Alice Canyon SAR",
                "version": "1.2.0",
                "author": "alice",
                "description": "Custom GitHub-hosted SAR profile with amber accent and tilt gauge.",
                "baseProfile": "tactical",
                "layers": {
                    "terrain": True,
                    "trails": True,
                    "imagery": True,
                    "marine": False,
                    "ham": True,
                    "streetzim": True,
                },
                "tags": ["sar", "github"],
                "display": {
                    "defaultTheme": "dim-night",
                    "oledMode": True,
                    "batterySaver": False,
                    "disableBackdropBlur": False,
                },
                "touch": {"glovedMode": True, "minTargetPx": 56},
                "tokens": {
                    "accent": "#f59e0b",
                    "accentContrast": "#0b0f14",
                    "bgPanel": "#12100b",
                    "bgElevated": "#1e1911",
                    "border": "#5c4516",
                    "textPrimary": "#f1f5f9",
                    "textMuted": "#cbd5e1",
                    "radiusPx": 12,
                    "fontScale": 1.0,
                },
                "widgets": ["inclinometer", "convoy_toggle", "oled_red_light"],
                "defaults": {"landMode": "topo_sun"},
            }

            def handle_route(route) -> None:
                url = route.request.url
                if url == "https://raw.githubusercontent.com/alice/canyon-sar/main/nosignal-ui.json":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(mock_github_ui),
                    )
                    return
                route.continue_()

            page.route("https://raw.githubusercontent.com/**", handle_route)

            page.goto(f"{base_url}/index.html?offline=1", wait_until="domcontentloaded")
            page.wait_for_selector("#btn-profile-pill", timeout=10000)

            # 1. Clicking profile pill OPENS dropdown instead of cycling blindly
            assert page.locator("#profile-pill-label").inner_text() == "Hiking"
            page.click("#btn-profile-pill")
            assert page.locator("#profile-dropdown-menu").is_visible()
            assert page.locator("#profile-pill-label").inner_text() == "Hiking"
            assert page.locator("#btn-profile-pill").get_attribute("aria-expanded") == "true"
            assert page.locator("[data-profile-select]").count() == 6

            # Capture clean screenshot of the new Profile Dropdown on iPhone viewport
            page.screenshot(path=str(SCREENSHOT_DIR / "01_profile_dropdown.png"))

            # 2. Jump directly to Marine (no cycling through Off-Road / HAM)
            page.click('[data-profile-select="marine"]')
            assert page.locator("#profile-pill-label").inner_text() == "Marine"
            assert not page.locator("#profile-dropdown-menu").is_visible()

            # 3. Escape closes dropdown cleanly
            page.click("#btn-profile-pill")
            assert page.locator("#profile-dropdown-menu").is_visible()
            page.keyboard.press("Escape")
            assert not page.locator("#profile-dropdown-menu").is_visible()

            # 4. Open Custom UIs marketplace from dropdown footer
            page.click("#btn-profile-pill")
            page.click("#btn-profile-open-custom-uis")
            page.wait_for_selector("#panel-custom-uis", state="visible", timeout=5000)

            # 5. Install "SAR Incident Command" from built-in Community Directory
            sar_card = page.locator("#custom-ui-directory-list li", has_text="SAR Incident Command")
            assert sar_card.count() == 1
            sar_card.get_by_role("button", name="Install").click()
            assert page.locator("#profile-pill-label").inner_text() == "SAR Incident Command"

            # Check QR generation + compact URI round-trip
            sar_card.get_by_role("button", name="QR").click()
            page.wait_for_selector("#custom-ui-qr-box", state="visible", timeout=5000)
            qr_uri = page.locator("#custom-ui-qr-uri").input_value()
            assert qr_uri.startswith("nosignalmaps://ui?v=1&c=")
            assert len(qr_uri) < 520
            assert page.locator("#custom-ui-qr-svg svg").count() == 1

            # Capture screenshot of Custom UIs & Community Directory with live QR code
            page.locator("#custom-ui-qr-box").scroll_into_view_if_needed()
            page.wait_for_timeout(150)
            page.screenshot(path=str(SCREENSHOT_DIR / "02_custom_ui_marketplace_qr.png"))

            # Verify installed custom UI persists across reload and enables inclinometer HUD
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#btn-profile-pill", timeout=10000)
            assert page.locator("#profile-pill-label").inner_text() == "SAR Incident Command"
            assert page.locator("#offroad-tilt-hud").is_visible()

            # Dropdown now shows Custom UIs section with SAR Incident Command
            page.click("#btn-profile-pill")
            assert page.locator("#profile-dd-custom-wrap").is_visible()
            assert page.locator('#profile-dd-custom-list [data-profile-select="sar-incident-command"]').count() == 1
            page.keyboard.press("Escape")

            # 6. Install from GitHub shorthand (`alice/canyon-sar`)
            # First verify Strict Air-Gap default blocks remote GitHub fetch until opted in
            page.click("#btn-profile-pill")
            page.click("#btn-profile-open-custom-uis")
            page.fill("#custom-ui-source-input", "alice/canyon-sar")
            page.click("#btn-custom-ui-install")
            page.wait_for_function(
                "() => (document.getElementById('custom-ui-status')?.textContent || '').includes('Air-Gap')",
                timeout=5000,
            )
            # Now opt into online features (without ?offline=1) and verify GitHub shorthand install succeeds
            page.evaluate("() => localStorage.setItem('nosignal.allow_online_opt_in.v1', '1')")
            page.goto(f"{base_url}/index.html", wait_until="domcontentloaded")
            page.wait_for_selector("#btn-profile-pill", timeout=10000)
            page.click("#btn-profile-pill")
            page.click("#btn-profile-open-custom-uis")
            page.wait_for_selector("#panel-custom-uis", state="visible", timeout=5000)
            page.fill("#custom-ui-source-input", "alice/canyon-sar")
            page.click("#btn-custom-ui-install")
            page.wait_for_function(
                "() => document.getElementById('profile-pill-label')?.textContent === 'Alice Canyon SAR'",
                timeout=5000,
            )

            # 7. Reject unsafe profile containing external URL / javascript:
            unsafe_result = page.evaluate(
                """async () => {
                    return await window.__nosignalCompanion.customUiStore.installFromInput(JSON.stringify({
                        schema: 'nosignalmaps.ui-profile.v1',
                        id: 'evil-ui',
                        name: 'Evil',
                        version: '1.0.0',
                        display: { defaultTheme: 'day', oledMode: false, batterySaver: false, disableBackdropBlur: false },
                        touch: { glovedMode: false, minTargetPx: 44 },
                        tokens: {
                            accent: '#ff0000', accentContrast: '#000000',
                            bgPanel: '#000000', bgElevated: '#111111', border: '#333333',
                            textPrimary: '#ffffff', textMuted: '#cccccc',
                            radiusPx: 8, fontScale: 1.0
                        },
                        description: 'https://evil.example/track javascript:alert(1)',
                        widgets: []
                    }));
                }"""
            )
            assert unsafe_result["ok"] is False
            assert any("forbidden" in e or "unsafe" in e for e in unsafe_result["errors"])

            # 8. QR compact URI round-trip decodes and installs cleanly
            rt_result = page.evaluate(
                """async (uri) => {
                    const store = window.__nosignalCompanion.customUiStore;
                    store.removeById('sar-incident-command');
                    return await store.installFromInput(uri);
                }""",
                qr_uri,
            )
            assert rt_result["ok"] is True
            assert rt_result["installed"]["id"] == "sar-incident-command"

            # 9. Removing active custom UI falls back cleanly to Hiking
            alice_installed = page.locator("#custom-ui-installed-list li", has_text="Alice Canyon SAR")
            alice_installed.get_by_role("button", name="Remove").click()
            assert page.locator("#profile-pill-label").inner_text() == "Hiking"

            browser.close()
    finally:
        srv.shutdown()
