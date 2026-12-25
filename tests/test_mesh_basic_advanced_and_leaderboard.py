"""E2E Playwright tests for NoSignalMesh Console Basic/Advanced views, Speed-Test Auto-Tune,
24-Hour Time-of-Day Allowance Picker, Community Seeder Leaderboard Opt-In, and 4-viewport responsiveness."""

from __future__ import annotations

import http.server
import json
import mimetypes
from pathlib import Path
import socketserver
import threading
from urllib.parse import urlparse

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from playwright.sync_api import Page, Route, sync_playwright
import pytest
import requests

from terrazim.mesh import create_mesh_server

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"

VIEWPORTS = (
    ("mobile", 390, 844),
    ("ipad-portrait", 820, 1180),
    ("ipad-landscape", 1024, 768),
    ("desktop", 1440, 900),
)


class _BytesItem(Item):
    def __init__(self, path: str, mimetype: str, data: bytes) -> None:
        super().__init__()
        self._path = path
        self._mime = mimetype
        self._data = data

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._path

    def get_mimetype(self) -> str:
        return self._mime

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 0}


def _create_fixture(tmp_path: Path) -> tuple[Path, Path]:
    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)

    zim_path = downloads / "nosignal_terrain_alpine_demo.zim"
    blob = bytes((i * 13 + 7) % 251 for i in range(8192))
    with Creator(zim_path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "nosignal_terrain_alpine_demo")
        creator.add_metadata("Title", "Alpine Demo Terrain Pack")
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>alpine</body></html>"))
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", blob))

    Path(f"{zim_path}.idx").write_text(
        json.dumps(
            {
                "region": "alpine-demo",
                "title": "Alpine Demo Terrain Pack",
                "tile_count": 64,
                "bounds": [-120.2, 37.5, -119.5, 38.0],
            }
        ),
        encoding="utf-8",
    )
    return downloads, state


def _start_gateway(node_base: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _proxy(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else None
            headers = {"X-Real-IP": str(self.client_address[0]), "Connection": "close"}
            for k in (
                "Content-Type",
                "Cookie",
                "Authorization",
                "X-Filename",
                "X-Confirm-Delete",
                "X-NoSignal-Transport",
            ):
                val = self.headers.get(k)
                if val:
                    headers[k] = val
            resp = requests.request(method, f"{node_base}{self.path}", data=body, headers=headers, timeout=15.0)
            self.send_response(resp.status_code)
            for k in ("Content-Type", "Accept-Ranges", "Content-Range", "Cache-Control"):
                if k in resp.headers:
                    self.send_header(k, resp.headers[k])
            self.send_header("Connection", "close")
            self.send_header("Content-Length", str(len(resp.content)))
            self.end_headers()
            if resp.content:
                self.wfile.write(resp.content)

        def _dispatch(self, method: str) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/") or parsed.path == "/metrics":
                self._proxy(method)
                return
            if method != "GET":
                self.send_error(405)
                return
            rel = parsed.path.lstrip("/")
            if not rel or parsed.path.endswith("/"):
                rel = f"{rel}index.html"
            target = (SITE_DIR / rel).resolve()
            if not str(target).startswith(str(SITE_DIR.resolve())) or not target.is_file():
                self.send_error(404)
                return
            data = target.read_bytes()
            ctype, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".svg":
                ctype = "image/svg+xml"
            elif target.suffix == ".woff2":
                ctype = "font/woff2"
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._dispatch("PUT")

        def do_PATCH(self) -> None:  # noqa: N802
            self._dispatch("PATCH")

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch("DELETE")

    class ReusableServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
        request_queue_size = 64

    srv = ReusableServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _attach_guards(page: Page, base_url: str):
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    def _route(route: Route) -> None:
        url = route.request.url
        if url.startswith(base_url) or url.startswith("data:") or url.startswith("blob:"):
            route.continue_()
        else:
            external_requests.append(url)
            route.abort()

    page.route("**/*", _route)
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    return external_requests, console_errors, page_errors


def _wait_ready(page: Page) -> None:
    page.wait_for_function(
        "() => (document.getElementById('status-node-id')?.textContent || '').trim() !== '—'",
        timeout=10000,
    )


def test_basic_advanced_view_persistence_and_url_override(tmp_path: Path) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads, state = _create_fixture(tmp_path)
    node_srv = create_mesh_server("127.0.0.1", 0, downloads_dir=downloads, state_dir=state)
    threading.Thread(target=node_srv.serve_forever, daemon=True).start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"
    gw = _start_gateway(node_base)
    base_url = f"http://127.0.0.1:{gw.server_address[1]}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            external_requests, console_errors, page_errors = _attach_guards(page, base_url)

            # Default load -> Basic View
            page.goto(f"{base_url}/mesh/", wait_until="networkidle")
            _wait_ready(page)
            assert page.locator("#basic-view").is_visible() is True
            assert page.locator("#advanced-view").is_visible() is False
            assert page.locator('[data-view-mode="basic"]').get_attribute("aria-pressed") == "true"
            assert page.locator('[data-view-mode="advanced"]').get_attribute("aria-pressed") == "false"

            # Toggle to Advanced View -> persists across reload in localStorage
            page.locator('[data-view-mode="advanced"]').click()
            assert page.locator("#advanced-view").is_visible() is True
            assert page.locator("#basic-view").is_visible() is False
            stored = page.evaluate("() => window.localStorage.getItem('nosignalmesh.view_mode')")
            assert stored == "advanced"

            page.reload(wait_until="networkidle")
            _wait_ready(page)
            assert page.locator("#advanced-view").is_visible() is True
            assert page.locator("#basic-view").is_visible() is False

            # ?view=basic overrides localStorage
            page.goto(f"{base_url}/mesh/?view=basic", wait_until="networkidle")
            _wait_ready(page)
            assert page.locator("#basic-view").is_visible() is True
            assert page.locator("#advanced-view").is_visible() is False

            # ?view=advanced overrides back to Advanced
            page.goto(f"{base_url}/mesh/?view=advanced", wait_until="networkidle")
            _wait_ready(page)
            assert page.locator("#advanced-view").is_visible() is True
            assert page.locator("#basic-view").is_visible() is False

            # Toggle back to Basic persists on reload
            page.locator('[data-view-mode="basic"]').click()
            assert page.evaluate("() => window.localStorage.getItem('nosignalmesh.view_mode')") == "basic"
            page.reload(wait_until="networkidle")
            _wait_ready(page)
            assert page.locator("#basic-view").is_visible() is True

            browser.close()

        assert external_requests == [], f"External requests: {external_requests}"
        assert console_errors == [], f"Console errors: {console_errors}"
        assert page_errors == [], f"Page errors: {page_errors}"
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()




def test_speedtest_auto_tune_manual_fallback_presets_and_tod_windows(tmp_path: Path) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads, state = _create_fixture(tmp_path)
    # Start in lan_mdns/disabled to verify graceful manual fallback first
    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads,
        state_dir=state,
        relay_mode="disabled",
        network_mode="lan_mdns",
    )
    threading.Thread(target=node_srv.serve_forever, daemon=True).start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"
    gw = _start_gateway(node_base)
    base_url = f"http://127.0.0.1:{gw.server_address[1]}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            external_requests, console_errors, page_errors = _attach_guards(page, base_url)

            page.goto(f"{base_url}/mesh/", wait_until="networkidle")
            _wait_ready(page)

            # 1. Graceful Manual ISP Speed fallback in lan_mdns/disabled mode
            fallback = page.locator("#basic-manual-fallback")
            fallback.wait_for(state="visible", timeout=5000)
            assert page.locator("#basic-switch-internet-btn").is_visible() is True
            assert "local" in page.locator("#basic-manual-reason").inner_text().lower() or "locked" in page.locator("#basic-manual-reason").inner_text().lower()

            # Pick quick ISP chip (Fiber 1000/1000) and apply manual speeds
            page.locator('.isp-chip[data-isp-label="Fiber 1000/1000"]').click()
            assert page.locator("#basic-manual-down-mbps").input_value() == "1000"
            assert page.locator("#basic-manual-up-mbps").input_value() == "1000"
            page.locator("#basic-apply-manual-btn").click()
            page.locator("#basic-setup-feedback").wait_for(state="visible", timeout=5000)
            assert "Mbps" in page.locator("#basic-speed-up-mbps").inner_text()
            assert "Mbps" in page.locator("#basic-speed-down-mbps").inner_text()

            # Verify saved schedule windows are valid & non-overlapping in backend
            cfg_after_manual = requests.get(f"{node_base}/api/mesh/config", timeout=5).json()
            assert cfg_after_manual["schedules"]["enabled"] is True
            assert len(cfg_after_manual["schedules"]["windows"]) == 2
            assert cfg_after_manual["rate_limits"]["ledbat_enabled"] is True

            # 2. Switch to internet_mesh / default & run 3-burst speed test
            r_pol = requests.put(
                f"{node_base}/api/mesh/config/policy",
                json={"relay_mode": "default", "network_mode": "internet_mesh", "bwprobe_enabled": True},
                timeout=5,
            )
            assert r_pol.status_code == 200
            page.locator("#refresh-now-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('status-network-mode')?.textContent || '').trim() === 'internet_mesh'",
                timeout=5000,
            )

            page.locator("#basic-run-speedtest-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('basic-speed-source')?.textContent || '').toLowerCase().includes('probe') "
                "|| (document.getElementById('basic-tune-status-pill')?.textContent || '').includes('Calibrated')",
                timeout=20000,
            )
            page.wait_for_function(
                "() => !(document.getElementById('basic-run-speedtest-btn')?.disabled)",
                timeout=20000,
            )
            assert "Mbps" in page.locator("#basic-speed-up-mbps").inner_text()
            assert "Mbps" in page.locator("#basic-speed-down-mbps").inner_text()
            assert "KiB/s" in page.locator("#basic-speed-up-kib").inner_text()
            assert "KiB/s" in page.locator("#basic-speed-down-kib").inner_text()

            # Balanced Home defaults applied & persisted across reload
            cfg_after_probe = requests.get(f"{node_base}/api/mesh/config", timeout=5).json()
            assert cfg_after_probe["rate_limits"]["ledbat_enabled"] is True
            assert cfg_after_probe["rate_limits"]["target_rtt_ms"] == 80
            assert cfg_after_probe["rate_limits"]["global_upload_kib_s"] > 0
            assert cfg_after_probe["rate_limits"]["global_download_kib_s"] > 0
            assert cfg_after_probe["schedules"]["enabled"] is True
            assert len(cfg_after_probe["schedules"]["windows"]) == 2

            saved_up_kib = page.locator("#basic-speed-up-kib").inner_text().strip()
            page.reload(wait_until="networkidle")
            _wait_ready(page)
            assert page.locator("#basic-speed-up-kib").inner_text().strip() == saved_up_kib

            # 3. Test Presets: Quiet / Metered, Dedicated Seeder, and Balanced Home
            page.locator('[data-preset="quiet"]').click()
            assert page.locator('[data-preset="quiet"]').get_attribute("aria-pressed") == "true"
            assert page.locator("#basic-tod-day-up-pct").input_value() == "10"
            assert page.locator("#basic-tod-night-up-pct").input_value() == "25"

            page.locator('[data-preset="dedicated"]').click()
            assert page.locator('[data-preset="dedicated"]').get_attribute("aria-pressed") == "true"
            assert page.locator("#basic-tod-day-up-pct").input_value() == "90"
            assert page.locator("#basic-tod-night-up-pct").input_value() == "90"

            # Save overnight wrap window via 24h picker (Quiet 07:00 -> 23:00, Boost 23:00 -> 07:00)
            page.locator('[data-preset="balanced"]').click()
            page.locator("#basic-tod-quiet-start").select_option("7")
            page.locator("#basic-tod-quiet-end").select_option("23")
            page.locator("#basic-tod-tz").fill("America/Los_Angeles")
            page.locator("#basic-save-schedule-btn").click()
            page.locator("#basic-setup-feedback").wait_for(state="visible", timeout=5000)

            cfg_final = requests.get(f"{node_base}/api/mesh/config", timeout=5).json()
            assert cfg_final["schedules"]["timezone"] == "America/Los_Angeles"
            assert cfg_final["schedules"]["enabled"] is True
            wins = cfg_final["schedules"]["windows"]
            assert len(wins) == 2
            starts = {w["start_hhmm"] for w in wins}
            ends = {w["end_hhmm"] for w in wins}
            assert starts == {"07:00", "23:00"} and ends == {"23:00", "07:00"}, f"Unexpected windows: {wins}"

            browser.close()

        assert external_requests == [], f"External requests: {external_requests}"
        assert console_errors == [], f"Console errors: {console_errors}"
        assert page_errors == [], f"Page errors: {page_errors}"
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()




def test_leaderboard_disclosure_and_toggle_live_backend(tmp_path: Path) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads, state = _create_fixture(tmp_path)
    # Start in internet_mesh + default so toggling opt-in activates leaderboard immediately
    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads,
        state_dir=state,
        relay_mode="default",
        network_mode="internet_mesh",
    )
    threading.Thread(target=node_srv.serve_forever, daemon=True).start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"
    gw = _start_gateway(node_base)
    base_url = f"http://127.0.0.1:{gw.server_address[1]}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            external_requests, console_errors, page_errors = _attach_guards(page, base_url)

            page.goto(f"{base_url}/mesh/", wait_until="networkidle")
            _wait_ready(page)

            # Verify exact privacy disclosure text
            disclosure_text = page.get_by_test_id("leaderboard-disclosure").inner_text()
            for token in ("140", "NSR1", "seeder_lid", "hour_epoch"):
                assert token in disclosure_text, f"Missing {token!r} in disclosure"
            lower = disclosure_text.lower()
            assert "raw ip" in lower, f"Missing raw IP exclusion guarantee: {disclosure_text}"
            assert "unlinkable" in lower and "nodeid" in lower, f"Missing unlinkable NodeId guarantee: {disclosure_text}"

            # Default OFF state
            toggle = page.get_by_test_id("leaderboard-toggle-btn")
            assert toggle.get_attribute("aria-checked") == "false"
            assert page.get_by_test_id("leaderboard-active-strip").is_visible() is False

            # Toggle ON -> active strip visible with Callsign & Seeder LID
            toggle.click()
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"leaderboard-toggle-btn\"]')?.getAttribute('aria-checked') === 'true'",
                timeout=5000,
            )
            page.get_by_test_id("leaderboard-active-strip").wait_for(state="visible", timeout=5000)
            callsign = page.get_by_test_id("lb-callsign").inner_text().strip()
            lid = page.get_by_test_id("lb-seeder-lid").inner_text().strip()
            assert callsign and callsign != "—"
            assert len(lid) == 24

            lb_on = requests.get(f"{node_base}/api/leaderboard/status", timeout=5).json()
            assert lb_on["active"] is True
            assert lb_on["leaderboard_opt_in"] is True
            assert lb_on["callsign"] == callsign
            assert lb_on["seeder_lid"] == lid

            # Toggle OFF -> hides identity & sets server privacy gate back to null
            toggle.click()
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"leaderboard-toggle-btn\"]')?.getAttribute('aria-checked') === 'false'",
                timeout=5000,
            )
            page.get_by_test_id("leaderboard-active-strip").wait_for(state="hidden", timeout=5000)

            lb_off = requests.get(f"{node_base}/api/leaderboard/status", timeout=5).json()
            assert lb_off["active"] is False
            assert lb_off["leaderboard_opt_in"] is False
            assert lb_off["seeder_lid"] is None
            assert lb_off["callsign"] is None

            browser.close()

        assert external_requests == [], f"External requests: {external_requests}"
        assert console_errors == [], f"Console errors: {console_errors}"
        assert page_errors == [], f"Page errors: {page_errors}"
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()




def test_four_viewports_zero_overflow_and_clean_console(tmp_path: Path) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads, state = _create_fixture(tmp_path)
    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads,
        state_dir=state,
        relay_mode="default",
        network_mode="internet_mesh",
    )
    threading.Thread(target=node_srv.serve_forever, daemon=True).start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"
    gw = _start_gateway(node_base)
    base_url = f"http://127.0.0.1:{gw.server_address[1]}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            external_requests, console_errors, page_errors = _attach_guards(page, base_url)

            page.goto(f"{base_url}/mesh/", wait_until="networkidle")
            _wait_ready(page)

            for view_mode in ("basic", "advanced"):
                page.locator(f'[data-view-mode="{view_mode}"]').click()
                page.locator(f"#{view_mode}-view").wait_for(state="visible", timeout=5000)
                for label, width, height in VIEWPORTS:
                    page.set_viewport_size({"width": width, "height": height})
                    page.wait_for_timeout(120)
                    overflow = page.evaluate(
                        "() => document.documentElement.scrollWidth - window.innerWidth"
                    )
                    assert overflow <= 2, f"Horizontal overflow in {view_mode} at {label} ({width}x{height}): {overflow}px"

                    if label == "mobile" and view_mode == "basic":
                        for sel in (
                            '[data-view-mode="basic"]',
                            '[data-view-mode="advanced"]',
                            "#basic-run-speedtest-btn",
                            "#basic-save-schedule-btn",
                            "#leaderboard-toggle-btn",
                        ):
                            box = page.locator(sel).bounding_box()
                            assert box is not None and box["height"] >= 44, (
                                f"Mobile touch target {sel} < 44px: {box}"
                            )

            browser.close()

        assert external_requests == [], f"External requests: {external_requests}"
        assert console_errors == [], f"Console errors: {console_errors}"
        assert page_errors == [], f"Page errors: {page_errors}"
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()


def test_structured_tooltips_recommendation_why_clamping_and_preset_isolation(tmp_path: Path) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads, state = _create_fixture(tmp_path)
    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads,
        state_dir=state,
        relay_mode="default",
        network_mode="internet_mesh",
    )
    threading.Thread(target=node_srv.serve_forever, daemon=True).start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"
    gw = _start_gateway(node_base)
    base_url = f"http://127.0.0.1:{gw.server_address[1]}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            external_requests, console_errors, page_errors = _attach_guards(page, base_url)

            page.goto(f"{base_url}/mesh/", wait_until="networkidle")
            _wait_ready(page)

            total_tips = page.locator(".tip-btn[data-tip]").count()
            rec_tips = page.locator(".tip-btn[data-tip-rec]").count()
            assert total_tips >= 60, f"Expected >= 60 .tip-btn triggers, found {total_tips}"
            assert rec_tips >= 30, f"Expected >= 30 [data-tip-rec] triggers, found {rec_tips}"

            popover = page.locator("#mesh-tooltip")

            # 1. Confirm clicking a preset card's sibling '?' opens structured tooltip WITHOUT switching preset
            assert page.locator('[data-preset="balanced"]').get_attribute("aria-pressed") == "true"
            assert page.locator('[data-preset="quiet"]').get_attribute("aria-pressed") == "false"

            quiet_tip = page.locator('[aria-label="Explain Quiet / Metered preset"]')
            quiet_tip.click()
            assert popover.is_visible() is True
            assert popover.locator(".tip-body").inner_text().strip() != ""
            assert popover.locator(".tip-rec").is_visible() is True
            assert "recommended" in popover.locator(".tip-rec-tag").inner_text().lower()
            assert popover.locator(".tip-rec-val").inner_text().strip() != ""
            assert popover.locator(".tip-why").inner_text().strip() != ""
            # Preset selection must remain unchanged
            assert page.locator('[data-preset="balanced"]').get_attribute("aria-pressed") == "true"
            assert page.locator('[data-preset="quiet"]').get_attribute("aria-pressed") == "false"
            page.keyboard.press("Escape")
            assert popover.is_visible() is False

            # 2. Verify popover clamping and zero horizontal overflow across Desktop, iPad Portrait, and Mobile
            for label, width, height in (
                ("desktop", 1440, 900),
                ("ipad-portrait", 820, 1180),
                ("mobile", 390, 844),
            ):
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_timeout(120)
                trigger = page.locator('[aria-label="Explain Dedicated Seeder preset"]')
                trigger.scroll_into_view_if_needed()
                trigger.click()
                assert popover.is_visible() is True, f"Popover not visible at {label}"
                box = popover.bounding_box()
                assert box is not None
                assert box["x"] >= 8, f"Popover clipped left at {label}: {box}"
                assert (box["x"] + box["width"]) <= width - 8, f"Popover clipped right at {label}: {box}"
                overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                assert overflow <= 2, f"Horizontal overflow with tooltip open at {label}: {overflow}px"
                page.keyboard.press("Escape")

            browser.close()

        assert external_requests == [], f"External requests: {external_requests}"
        assert console_errors == [], f"Console errors: {console_errors}"
        assert page_errors == [], f"Page errors: {page_errors}"
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()

