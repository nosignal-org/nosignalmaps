"""
Playwright E2E regression test for Mobile Companion UX fixes M-1..M-4 on 390x844 iPhone viewport:
  - M-1: Tactical Tools drawer mutually excludes Bottom Sheet (#bottom-sheet) & Layers (#layers-panel)
  - M-2: FieldNotes drawer mutually excludes Bottom Sheet, Layers, and Tactical Tools
  - M-3: Drive Nav (#nsd-planner) stays strictly below #btn-profile-pill and above .dock on 390x844,
         keeping #btn-profile-pill clickable to switch profiles directly without closing Drive first
  - M-4: #btn-drop-share-multipeer handles rejected startMultipeerDrop() cleanly with zero pageerror
"""

from __future__ import annotations

import functools
import http.server
import socketserver
import threading
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

APP_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = APP_ROOT / "dist"


@pytest.fixture(scope="module")
def mobile_ux_server():
    if not (DIST_DIR / "index.html").exists():
        pytest.skip("apps/mobile-companion/dist not built — run `npm run build` first")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

    handler = functools.partial(Handler, directory=str(DIST_DIR))

    class ReuseServer(socketserver.TCPServer):
        allow_reuse_address = True

    srv = ReuseServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()
    srv.server_close()


def test_mobile_drawer_mutual_exclusion_drive_geometry_and_multipeer_error_handling(mobile_ux_server: str):
    base_url = mobile_ux_server
    page_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()

        # Simulate native iOS bridge where startMultipeerDrop rejects (tests M-4)
        page.add_init_script("""
        const NoSignalNative = {
          async startLoopbackServer() {
            return { loopbackBaseUrl: location.origin, archiveCount: 0, libzimLinked: true, rustZimEngine: true, archives: [] };
          },
          async getLoopbackStatus() {
            return { loopbackBaseUrl: location.origin, archiveCount: 0, libzimLinked: true, rustZimEngine: true, archives: [] };
          },
          async listRegisteredZims() { return { archives: [] }; },
          async getDeviceStorageInfo() {
            return { availableBytes: 32e9, totalBytes: 128e9, safeReserveBytes: 2e9, isFat32: false, maxSingleFileBytes: 128e9, volumeLabel: 'iPhone' };
          },
          async getNetworkStatus() {
            return { connectionType: 'wifi', isExpensive: false, isConstrained: false, isMetered: false, connected: true, downlinkMbps: 100 };
          },
          async getCachedSeedBootstrap() { return { cached: false }; },
          async getTrackRecordingStatus() { return { recording: false, pointCount: 0, durationSeconds: 0, distanceMeters: 0 }; },
          async getMeshNodeStatus() { return { running: false, endpointId: '', relayMode: 'default', peerCount: 0, advertisedBlobs: 0 }; },
          async getDropStatus() { return { active: false, transport: 'none', sessionCount: 0 }; },
          async startMultipeerDrop() { throw new Error('Local Network permission denied'); },
          async stopMultipeerDrop() { return { active: false }; },
          async getPrivateSyncStatus() { return { configured: false, lastSyncIso: null }; },
          async getBackgroundSyncStatus() { return { enabled: false, wifiOnly: true }; },
          async listSafDirectories() { return { directories: [] }; },
        };
        window.CapacitorPlatforms = {
          currentPlatform: { name: 'ios', getPlatform: () => 'ios', isNativePlatform: () => true },
        };
        window.Capacitor = {
          PluginHeaders: [{
            name: 'NoSignalNative',
            methods: Object.keys(NoSignalNative).map((name) => ({ name, rtype: 'promise' })),
          }],
          Plugins: { NoSignalNative },
          nativePromise: async (plugin, method, opts) => {
            if (plugin === 'NoSignalNative' && typeof NoSignalNative[method] === 'function') {
              return await NoSignalNative[method](opts || {});
            }
            return {};
          },
          nativeCallback: () => '0',
        };
        """)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        page.goto(base_url, wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector("#tab-maps", timeout=15_000)
        page.wait_for_selector("#btn-tactical-tools", timeout=10_000)
        page.wait_for_selector("#btn-fieldnotes-toggle", timeout=10_000)
        page.wait_for_selector("#btn-mobile-drive", timeout=10_000)

        # --- M-1: Tactical Tools <-> Bottom Sheet & Layers mutual exclusion ---
        page.click("#btn-tactical-tools")
        page.wait_for_selector("#tactical-tools-sheet:not([hidden])", timeout=5_000)

        # Tapping Maps auto-closes Tactical Tools and makes Maps buttons clickable
        page.click("#tab-maps")
        page.wait_for_selector("#sheet-maps:not([hidden])", timeout=5_000)
        assert page.locator("#tactical-tools-sheet").is_hidden(), "M-1: Tactical Tools must auto-close when Maps sheet opens"
        assert page.locator("#btn-maps-load-catalog").is_visible()

        # Opening Tactical Tools while Maps sheet is open auto-closes #bottom-sheet
        page.evaluate("() => document.getElementById('btn-tactical-tools')?.click()")
        page.wait_for_selector("#tactical-tools-sheet:not([hidden])", timeout=5_000)
        assert page.locator("#bottom-sheet").is_hidden(), "M-1: Bottom sheet must auto-close when Tactical Tools opens"

        # Opening Layers (unobstructed above sheet) while Tactical Tools is open auto-closes Tactical Tools
        page.click("#btn-map-layers")
        page.wait_for_selector("#layers-panel:not([hidden])", timeout=5_000)
        assert page.locator("#tactical-tools-sheet").is_hidden(), "M-1: Tactical Tools must auto-close when Layers opens"
        page.click("#btn-layers-close")
        assert page.locator("#layers-panel").is_hidden()

        # --- M-2: FieldNotes <-> Layers / Bottom Sheet / Tactical Tools mutual exclusion ---
        page.click("#btn-fieldnotes-toggle")
        page.wait_for_selector("#fieldnotes-drawer:not([hidden])", timeout=5_000)

        page.click("#tab-share")
        page.wait_for_selector("#sheet-share:not([hidden])", timeout=5_000)
        assert page.locator("#fieldnotes-drawer").is_hidden(), "M-2: FieldNotes must auto-close when Share sheet opens"

        # --- M-4: Enable Local Transfer handles rejected startMultipeerDrop gracefully ---
        page.click("#btn-drop-share-multipeer")
        page.wait_for_timeout(250)
        assert page.inner_text("#btn-drop-share-multipeer").strip() == "Enable Local Transfer"
        assert "Local Network permission denied" in page.inner_text("#status-toast")

        # Open FieldNotes while Share sheet is open -> auto-closes Share sheet
        page.evaluate("() => document.getElementById('btn-fieldnotes-toggle')?.click()")
        page.wait_for_selector("#fieldnotes-drawer:not([hidden])", timeout=5_000)
        assert page.locator("#bottom-sheet").is_hidden(), "M-2: Bottom sheet must auto-close when FieldNotes opens"

        # Open Tactical Tools while FieldNotes is open -> auto-closes FieldNotes
        page.evaluate("() => document.getElementById('btn-tactical-tools')?.click()")
        page.wait_for_selector("#tactical-tools-sheet:not([hidden])", timeout=5_000)
        assert page.locator("#fieldnotes-drawer").is_hidden(), "M-2: FieldNotes must auto-close when Tactical Tools opens"
        page.locator('#tactical-tools-sheet button[data-action="close"]').click()
        assert page.locator("#tactical-tools-sheet").is_hidden()

        # --- M-3: Drive Nav geometry & Profile Pill accessibility on 390x844 iPhone viewport ---
        page.click("#btn-profile-pill")
        page.wait_for_selector("#profile-dropdown-menu:not([hidden])", timeout=5_000)
        page.locator('#profile-dropdown-menu button[data-profile-select="drive"]').click()
        page.wait_for_selector("#ns-drive-root:not([hidden])", timeout=5_000)
        page.wait_for_selector("#nsd-planner:not([hidden])", timeout=5_000)

        pill_box = page.locator("#btn-profile-pill").bounding_box()
        planner_box = page.locator("#nsd-planner").bounding_box()
        dock_box = page.locator("nav.dock").bounding_box()
        assert pill_box and planner_box and dock_box
        assert planner_box["y"] >= pill_box["y"] + pill_box["height"], (
            f"M-3: Drive planner top ({planner_box['y']}) overlaps profile pill bottom ({pill_box['y'] + pill_box['height']})"
        )
        assert planner_box["y"] + planner_box["height"] <= dock_box["y"], (
            f"M-3: Drive planner bottom ({planner_box['y'] + planner_box['height']}) overlaps dock top ({dock_box['y']})"
        )

        # Profile pill MUST remain clickable WHILE Drive Nav is open (no pointer interception!)
        page.click("#btn-profile-pill", timeout=5_000)
        page.wait_for_selector("#profile-dropdown-menu:not([hidden])", timeout=5_000)
        page.locator('#profile-dropdown-menu button[data-profile-select="hiking"]').click()
        page.wait_for_timeout(200)
        assert "Hiking" in page.inner_text("#btn-profile-pill")
        assert page.locator("#ns-drive-root").is_hidden(), "Switching away from Drive profile closes Drive Nav"

        # Opening Maps while Drive Nav is open via rail button auto-closes Drive Nav
        page.click("#btn-mobile-drive")
        page.wait_for_selector("#ns-drive-root:not([hidden])", timeout=5_000)
        page.click("#tab-maps")
        page.wait_for_selector("#sheet-maps:not([hidden])", timeout=5_000)
        assert page.locator("#ns-drive-root").is_hidden(), "M-1/M-2: Drive Nav must auto-close when Maps sheet opens"

        assert not page_errors, f"Unexpected uncaught page errors: {page_errors}"
        browser.close()
