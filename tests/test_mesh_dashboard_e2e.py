"""Offline Playwright E2E test for the /mesh/ Operator Dashboard (site/mesh/)."""

from __future__ import annotations

import http.server
import json
import mimetypes
from pathlib import Path
import re
import socketserver
import threading
from urllib.parse import urlparse

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from playwright.sync_api import Page, Route, sync_playwright
import pytest
import requests

from terrazim.mesh import create_mesh_server
from terrazim.mission.server import MissionServerConfig, create_mission_server

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"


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


def _create_synthetic_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    zim_path = downloads_dir / "terrazim_us-ca-yosemite-synth.zim"
    blob = bytes((i * 19) % 251 for i in range(6144))

    with Creator(zim_path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "terrazim_us_ca_synth")
        creator.add_metadata("Title", "Synthetic Yosemite Mesh Fixture")
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>synth</body></html>"))
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", blob))

    Path(f"{zim_path}.idx").write_text(
        json.dumps(
            {
                "region": "us-ca-yosemite-synth",
                "title": "Synthetic Yosemite Mesh Fixture",
                "tile_count": 42,
                "bounds": [-119.7, 37.6, -119.4, 37.9],
            }
        ),
        encoding="utf-8",
    )

    tiles_dir = tmp_path / "tiles"
    (tiles_dir / "terrain-base").mkdir(parents=True, exist_ok=True)
    cache_dir = tmp_path / "slicer-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "mesh-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return downloads_dir, tiles_dir, state_dir


def _make_gateway_handler(slicer_base: str, node_base: str):
    class GatewayHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _proxy(self, method: str, target_url: str) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else None
            headers = {
                "X-Real-IP": str(self.client_address[0]),
                "Connection": "close",
            }
            if "Content-Type" in self.headers:
                headers["Content-Type"] = self.headers["Content-Type"]
            if "X-TerraZIM-Transport" in self.headers:
                headers["X-TerraZIM-Transport"] = self.headers["X-TerraZIM-Transport"]
            resp = requests.request(method, target_url, data=body, headers=headers, timeout=15.0)
            self.send_response(resp.status_code)
            for k in ("Content-Type", "Accept-Ranges", "Content-Range", "Access-Control-Allow-Origin"):
                if k in resp.headers:
                    self.send_header(k, resp.headers[k])
            self.send_header("Connection", "close")
            self.send_header("Content-Length", str(len(resp.content)))
            self.end_headers()
            if resp.content:
                self.wfile.write(resp.content)

        def _dispatch(self, method: str) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if method == "GET" and path == "/mesh":
                self.send_response(301)
                self.send_header("Location", "/mesh/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if (
                path.startswith("/api/mesh/")
                or path.startswith("/api/leaderboard/")
                or path.startswith("/api/mission/")
                or path == "/api/catalog.json"
            ):
                self._proxy(method, f"{slicer_base}{self.path}")
                return

            if path.startswith("/api/node/"):
                rewritten = "/api/mesh/" + path.removeprefix("/api/node/")
                if parsed.query:
                    rewritten = f"{rewritten}?{parsed.query}"
                self._proxy(method, f"{node_base}{rewritten}")
                return

            if method != "GET":
                self.send_error(405)
                return

            rel = path.lstrip("/")
            if not rel or rel.endswith("/"):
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
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._dispatch("OPTIONS")

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._dispatch("PUT")

        def do_PATCH(self) -> None:  # noqa: N802
            self._dispatch("PATCH")

    return GatewayHandler


def test_mesh_dashboard_e2e_offline_playwright(tmp_path: Path) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads_dir, tiles_dir, state_dir = _create_synthetic_fixture(tmp_path)
    cache_dir = tmp_path / "slicer-cache"

    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads_dir,
        regions_root=tmp_path,
        cache_dir=cache_dir,
        state_dir=state_dir,
    )
    node_thread = threading.Thread(target=node_srv.serve_forever, daemon=True)
    node_thread.start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"

    slicer_srv = create_mission_server(
        "127.0.0.1",
        0,
        config=MissionServerConfig(
            tiles_dir=tiles_dir,
            downloads_dir=downloads_dir,
            cache_dir=cache_dir,
            openmapzim_node_url=node_base,
        ),
    )
    slicer_thread = threading.Thread(target=slicer_srv.serve_forever, daemon=True)
    slicer_thread.start()
    slicer_base = f"http://127.0.0.1:{slicer_srv.server_address[1]}"

    class ReusableThreadingServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
        request_queue_size = 64

    gateway_srv = ReusableThreadingServer(("127.0.0.1", 0), _make_gateway_handler(slicer_base, node_base))
    gateway_thread = threading.Thread(target=gateway_srv.serve_forever, daemon=True)
    gateway_thread.start()
    gateway_url = f"http://127.0.0.1:{gateway_srv.server_address[1]}"

    try:
        # Seed a LAN peer transfer and a WAN transfer so peer/queue tables render real rows
        requests.post(
            f"{node_base}/api/mesh/transfers/record",
            json={
                "transfer_id": "tx-e2e-lan",
                "priority": "P1",
                "direction": "upload",
                "peer_node_id": "peer-field-ipad-01",
                "peer_label": "Field iPad",
                "transport": "lan_mdns",
                "archive": "terrazim_us-ca-yosemite-synth.zim",
                "kind": "zim_idx_range",
                "bytes_total": 4096,
                "bytes_done": 4096,
                "rtt_ms": 3.5,
                "state": "completed",
            },
            timeout=5,
        ).raise_for_status()
        requests.post(
            f"{node_base}/api/mesh/transfers/record",
            json={
                "transfer_id": "tx-e2e-wan",
                "priority": "P2",
                "direction": "upload",
                "peer_node_id": "peer-wan-relay-02",
                "peer_label": "Relay Peer",
                "transport": "quic_direct",
                "archive": "terrazim_us-ca-yosemite-synth.zim",
                "kind": "full_zim",
                "bytes_total": 6144,
                "bytes_done": 3072,
                "rtt_ms": 48.0,
                "state": "active",
            },
            timeout=5,
        ).raise_for_status()

        # Verify nginx-mirrored /mesh -> 301 /mesh/ and /api/node/health
        r_redir = requests.get(f"{gateway_url}/mesh", allow_redirects=False, timeout=5)
        assert r_redir.status_code == 301
        assert r_redir.headers["Location"] == "/mesh/"
        assert requests.get(f"{gateway_url}/api/node/health", timeout=5).json()["service"] == "openmapzim-node"

        inv_data = requests.get(f"{gateway_url}/api/mesh/inventory", timeout=5).json()
        synth_root = inv_data["archives"][0]["blake3_root"]
        node_health = requests.get(f"{gateway_url}/api/node/health", timeout=5).json()

        external_requests: list[str] = []
        failed_local_requests: list[str] = []
        console_errors: list[str] = []
        page_errors: list[str] = []
        allow_expected_http_errors = {"enabled": False}

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page: Page = context.new_page()

            def intercept_route(route: Route) -> None:
                url = route.request.url
                if (
                    url.startswith("http://127.0.0.1:")
                    or url.startswith("http://localhost:")
                    or url.startswith("data:")
                    or url.startswith("blob:")
                ):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", intercept_route)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if (msg.type == "error" and not allow_expected_http_errors["enabled"])
                else None,
            )
            page.on(
                "response",
                lambda resp: failed_local_requests.append(f"{resp.status} {resp.url}")
                if (resp.status >= 400 and not allow_expected_http_errors["enabled"])
                else None,
            )

            # 1. Desktop 1440x900 initial load & telemetry checks
            page.goto(f"{gateway_url}/mesh/", wait_until="networkidle")
            page.wait_for_function(
                "() => (document.getElementById('status-node-id')?.textContent || '').trim() !== '—'"
            )
            assert page.locator("#basic-view").is_visible() is True
            page.locator('[data-view-mode="advanced"]').click()
            page.locator("#advanced-view").wait_for(state="visible", timeout=5000)

            assert node_health["short_id"] in page.locator("#status-node-id").inner_text()
            assert page.locator("#status-relay-mode").inner_text().strip() == "disabled"
            assert page.locator("#status-network-mode").inner_text().strip() == "lan_mdns"
            assert page.locator("#status-bwprobe-lock").inner_text().strip() == "LOCKED OFF"
            assert "nosignalmaps-slicer" in page.locator("#header-service-pill").inner_text()
            assert page.locator("#slicer-metrics-badge").is_visible()

            assert "terrazim_us-ca-yosemite-synth.zim" in page.locator("#inventory-tbody").inner_text()
            assert "42 tiles" in page.locator("#inventory-tbody").inner_text()
            assert "Field iPad" in page.locator("#peers-tbody").inner_text()
            assert "WAN Exempt" in page.locator("#peers-tbody").inner_text()
            assert "tx-e2e-wan" in page.locator("#transfers-tbody").inner_text()

            broken_imgs = page.evaluate(
                """() => Array.from(document.images)
                    .filter(img => !img.complete || img.naturalWidth === 0)
                    .map(img => img.getAttribute('src'))"""
            )
            assert broken_imgs == []
            assert (
                page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                is True
            )

            # 2. Mobile 390x844 overflow & image check
            page.set_viewport_size({"width": 390, "height": 844})
            assert (
                page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                is True
            )
            page.set_viewport_size({"width": 1440, "height": 900})

            # 3. Exercise Verify Chunks button against live API
            page.locator(f'button[data-verify-root="{synth_root}"]').click()
            verify_note = page.locator(f'[data-testid="verify-result-{synth_root}"]')
            verify_note.wait_for(state="visible", timeout=5000)
            assert "Verified" in verify_note.inner_text()

            # 4. Update Rate Limits, Quotas, and Schedules via UI & confirm persistence on reload
            page.locator("#global_upload_kib_s").fill("3072")
            page.locator("#per_peer_upload_kib_s").fill("768")
            page.locator("#save-rate-limits-btn").click()
            page.locator("#rate-limits-feedback").wait_for(state="visible", timeout=5000)
            assert "saved" in page.locator("#rate-limits-feedback").inner_text().lower()
            assert "3072 KiB/s" in page.locator("#kpi-rate-global").inner_text()

            page.locator("#daily_upload_limit_mib").fill("4096")
            page.locator("#monthly_upload_limit_gib").fill("80")
            page.locator("#save-quotas-btn").click()
            page.locator("#quotas-feedback").wait_for(state="visible", timeout=5000)
            assert "saved" in page.locator("#quotas-feedback").inner_text().lower()

            page.locator("#schedules_timezone").fill("America/Los_Angeles")
            page.locator("#add-schedule-window-btn").click()
            row = page.locator("#schedule-windows-list .window-row").first
            row.locator('[data-win-field="id"]').fill("night_offpeak")
            row.locator('[data-win-field="label"]').fill("Night Offpeak")
            row.locator('[data-win-field="upload_kib_s"]').fill("4096")
            row.locator('[data-win-field="download_kib_s"]').fill("8192")
            page.locator("#save-schedules-btn").click()
            page.locator("#schedules-feedback").wait_for(state="visible", timeout=5000)
            assert "Saved 1 schedule window" in page.locator("#schedules-feedback").inner_text()

            page.reload(wait_until="networkidle")
            page.wait_for_function(
                "() => (document.getElementById('status-node-id')?.textContent || '').trim() !== '—'"
            )
            assert page.locator("#global_upload_kib_s").input_value() == "3072"
            assert page.locator("#per_peer_upload_kib_s").input_value() == "768"
            assert page.locator("#daily_upload_limit_mib").input_value() == "4096"
            assert page.locator("#monthly_upload_limit_gib").input_value() == "80"
            assert page.locator("#schedules_timezone").input_value() == "America/Los_Angeles"
            assert page.locator("#schedule-windows-list .window-row").count() == 1

            # 4b. Permitted 200 POST /api/mesh/bwprobe/run via UI, then re-lock policy
            page.locator("#relay_mode").select_option("default")
            page.locator("#network_mode").select_option("internet_mesh")
            assert page.locator("#bwprobe_enabled").is_disabled() is False
            page.locator("#bwprobe_enabled").check()
            page.locator("#save-policy-btn").click()
            page.locator("#policy-feedback").wait_for(state="visible", timeout=5000)
            assert "internet_mesh" in page.locator("#policy-feedback").inner_text()
            assert page.locator("#status-bwprobe-lock").inner_text().strip() == "ARMED (<=8 MiB)"

            page.locator("#run-bwprobe-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('policy-feedback')?.textContent || '').includes('Bandwidth probe completed:')"
            )
            probe_fb = page.locator("#policy-feedback").inner_text()
            rates = re.findall(r"([0-9]+(?:\.[0-9]+)?)\s+KiB/s", probe_fb)
            assert len(rates) == 2 and all(float(r) > 0.0 for r in rates), probe_fb

            page.locator("#relay_mode").select_option("disabled")
            page.locator("#network_mode").select_option("lan_mdns")
            assert page.locator("#bwprobe_enabled").is_disabled() is True
            assert page.locator("#policy-bwprobe-badge").inner_text().strip() == "LOCKED OFF"
            page.locator("#save-policy-btn").click()
            page.wait_for_function(
                "() => (document.getElementById('status-bwprobe-lock')?.textContent || '').trim() === 'LOCKED OFF'"
            )

            # 5. Exercise 422 cross-field rejection & 409 locked bwprobe error handling cleanly
            allow_expected_http_errors["enabled"] = True

            page.locator("#per_peer_upload_kib_s").fill("9999")
            page.locator("#save-rate-limits-btn").click()
            page.locator("#rate-limits-feedback").wait_for(state="visible", timeout=5000)
            assert "HTTP 422" in page.locator("#rate-limits-feedback").inner_text()

            assert page.locator("#bwprobe_enabled").is_disabled() is True
            page.locator("#run-bwprobe-btn").click()
            page.locator("#policy-feedback").wait_for(state="visible", timeout=5000)
            fb_text = page.locator("#policy-feedback").inner_text()
            assert "HTTP 409" in fb_text
            assert "BWPROBE_FORBIDDEN_IN_MODE" in fb_text

            browser.close()

        assert external_requests == [], f"External requests found: {external_requests}"
        assert failed_local_requests == [], f"Unexpected failed local requests: {failed_local_requests}"
        assert console_errors == [], f"Console errors found: {console_errors}"
        assert page_errors == [], f"Uncaught page errors found: {page_errors}"
    finally:
        gateway_srv.shutdown()
        gateway_srv.server_close()
        slicer_srv.shutdown()
        slicer_srv.server_close()
        node_srv.shutdown()
        node_srv.server_close()


def test_mesh_dashboard_inflight_autorefresh_race_e2e(tmp_path: Path) -> None:
    """Verify epoch-guarded coalesced refreshAll discards stale in-flight auto-refresh payloads
    and delays form feedback until post-mutation DOM render completes."""
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads_dir, tiles_dir, state_dir = _create_synthetic_fixture(tmp_path)
    cache_dir = tmp_path / "slicer-cache"

    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads_dir,
        regions_root=tmp_path,
        cache_dir=cache_dir,
        state_dir=state_dir,
    )
    node_thread = threading.Thread(target=node_srv.serve_forever, daemon=True)
    node_thread.start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"

    slicer_srv = create_mission_server(
        "127.0.0.1",
        0,
        config=MissionServerConfig(
            tiles_dir=tiles_dir,
            downloads_dir=downloads_dir,
            cache_dir=cache_dir,
            openmapzim_node_url=node_base,
        ),
    )
    slicer_thread = threading.Thread(target=slicer_srv.serve_forever, daemon=True)
    slicer_thread.start()
    slicer_base = f"http://127.0.0.1:{slicer_srv.server_address[1]}"

    class ReusableThreadingServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
        request_queue_size = 64

    gateway_srv = ReusableThreadingServer(("127.0.0.1", 0), _make_gateway_handler(slicer_base, node_base))
    gateway_thread = threading.Thread(target=gateway_srv.serve_forever, daemon=True)
    gateway_thread.start()
    gateway_url = f"http://127.0.0.1:{gateway_srv.server_address[1]}"

    try:
        external_requests: list[str] = []
        failed_local_requests: list[str] = []
        console_errors: list[str] = []
        page_errors: list[str] = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page: Page = context.new_page()

            def intercept_route(route: Route) -> None:
                url = route.request.url
                if (
                    url.startswith("http://127.0.0.1:")
                    or url.startswith("http://localhost:")
                    or url.startswith("data:")
                    or url.startswith("blob:")
                ):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", intercept_route)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on(
                "response",
                lambda resp: failed_local_requests.append(f"{resp.status} {resp.url}")
                if resp.status >= 400
                else None,
            )

            page.goto(f"{gateway_url}/mesh/", wait_until="networkidle")
            page.wait_for_function(
                "() => (document.getElementById('status-node-id')?.textContent || '').trim() !== '—'"
            )
            assert page.locator("#basic-view").is_visible() is True
            page.locator('[data-view-mode="advanced"]').click()
            page.locator("#advanced-view").wait_for(state="visible", timeout=5000)

            # Install a fetch gate that holds one stale GET /api/mesh/summary response
            # in-flight while a mutation (PUT /config/rate-limits) completes.
            page.evaluate(
                """() => {
                    const origFetch = window.fetch.bind(window);
                    window.__heldResolvers = [];
                    window.__holdNextSummaryGet = false;
                    window.__summaryGetHeldCount = 0;
                    window.__putCompletedCount = 0;
                    window.fetch = async (input, init) => {
                        const url = typeof input === 'string' ? input : input.url;
                        const method = (init?.method || 'GET').toUpperCase();
                        const resp = await origFetch(input, init);
                        if (method === 'PUT' && url.includes('/api/mesh/config/')) {
                            window.__putCompletedCount += 1;
                            return resp;
                        }
                        if (method === 'GET' && url.endsWith('/api/mesh/summary') && window.__holdNextSummaryGet) {
                            window.__holdNextSummaryGet = false;
                            window.__summaryGetHeldCount += 1;
                            await new Promise((resolve) => window.__heldResolvers.push(resolve));
                        }
                        return resp;
                    };
                    window.__releaseHeldFetches = () => {
                        while (window.__heldResolvers.length > 0) {
                            window.__heldResolvers.shift()();
                        }
                    };
                }"""
            )

            # 1. Start a background refresh and wait until its GET /summary is held in-flight (pre-mutation data)
            page.evaluate("() => { window.__holdNextSummaryGet = true; }")
            page.locator("#refresh-now-btn").click()
            page.wait_for_function("() => window.__summaryGetHeldCount === 1")

            # 2. Submit rate-limits form while background refresh is in-flight
            page.locator("#global_upload_kib_s").fill("2048")
            page.locator("#per_peer_upload_kib_s").fill("512")
            page.locator("#save-rate-limits-btn").click()

            # Wait until PUT /config/rate-limits has completed on the server
            page.wait_for_function("() => window.__putCompletedCount === 1")
            # Feedback must NOT appear yet, and submit button must remain disabled while refreshAll waits
            assert page.locator("#rate-limits-feedback").is_visible() is False
            assert page.locator("#save-rate-limits-btn").is_disabled() is True

            # 3. Release the stale pre-mutation summary response; epoch guard must discard it and re-fetch
            page.evaluate("() => window.__releaseHeldFetches()")
            page.locator("#rate-limits-feedback").wait_for(state="visible", timeout=5000)

            # Immediately upon feedback visibility, KPI and input must reflect the post-mutation state
            assert "2048 KiB/s" in page.locator("#kpi-rate-global").inner_text()
            assert page.locator("#global_upload_kib_s").input_value() == "2048"
            assert page.locator("#save-rate-limits-btn").is_disabled() is False

            # 4. Repeat with policy-form while a stale GET /summary is held in-flight
            page.evaluate("() => { window.__holdNextSummaryGet = true; }")
            page.locator("#refresh-now-btn").click()
            page.wait_for_function("() => window.__summaryGetHeldCount === 2")

            page.locator("#relay_mode").select_option("default")
            page.locator("#network_mode").select_option("internet_mesh")
            page.locator("#bwprobe_enabled").check()
            page.locator("#save-policy-btn").click()

            page.wait_for_function("() => window.__putCompletedCount === 2")
            assert page.locator("#policy-feedback").is_visible() is False
            assert page.locator("#save-policy-btn").is_disabled() is True

            page.evaluate("() => window.__releaseHeldFetches()")
            page.locator("#policy-feedback").wait_for(state="visible", timeout=5000)
            assert page.locator("#status-bwprobe-lock").inner_text().strip() == "ARMED (<=8 MiB)"
            assert page.locator("#save-policy-btn").is_disabled() is False

            browser.close()

        assert external_requests == [], f"External requests found: {external_requests}"
        assert failed_local_requests == [], f"Unexpected failed local requests: {failed_local_requests}"
        assert console_errors == [], f"Console errors found: {console_errors}"
        assert page_errors == [], f"Uncaught page errors found: {page_errors}"
    finally:
        gateway_srv.shutdown()
        gateway_srv.server_close()
        slicer_srv.shutdown()
        slicer_srv.server_close()
        node_srv.shutdown()
        node_srv.server_close()
