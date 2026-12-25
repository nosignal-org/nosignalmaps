"""M8 E2E tests: Live Rust openmapzim-iroh sidecar, swarm telemetry bridge, 409 lock, and /mesh/ Playwright UI."""

from __future__ import annotations

import http.server
import json
import mimetypes
from pathlib import Path
import socket
import socketserver
import subprocess
import threading
import time
from urllib.parse import urlparse

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from playwright.sync_api import Page, Route, sync_playwright
import pytest
import requests

from terrazim.mesh import create_mesh_server
from terrazim.mesh.sidecar_bridge import SidecarClient
from terrazim.mission.server import MissionServerConfig, create_mission_server

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"
RUST_DIR = ROOT / "rust" / "openmapzim-iroh"
RUST_SIDECAR_BIN = RUST_DIR / "target" / "debug" / "openmapzim-iroh"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _stop_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def _ensure_rust_sidecar_binary() -> Path:
    if RUST_SIDECAR_BIN.is_file():
        return RUST_SIDECAR_BIN
    res = subprocess.run(
        ["cargo", "build"],
        cwd=str(RUST_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"cargo build failed:\n{res.stderr}"
    assert RUST_SIDECAR_BIN.is_file(), f"Expected binary at {RUST_SIDECAR_BIN}"
    return RUST_SIDECAR_BIN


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


def _create_mesh_fixture(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    zim_path = downloads_dir / "terrazim_us-ca-yosemite-m8.zim"
    blob = bytes((i * 17) % 251 for i in range(4096))

    with Creator(zim_path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "terrazim_us_ca_m8")
        creator.add_metadata("Title", "Synthetic Yosemite M8 Swarm Fixture")
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>m8</body></html>"))
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", blob))

    Path(f"{zim_path}.idx").write_text(
        json.dumps(
            {
                "region": "us-ca-yosemite-m8",
                "title": "Synthetic Yosemite M8 Swarm Fixture",
                "tile_count": 24,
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
    return downloads_dir, tiles_dir, cache_dir, state_dir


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
                or path.startswith("/content/")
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


class _ReusableThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


def test_m8_live_rust_sidecar_swarm_telemetry_and_dashboard_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    sidecar_bin = _ensure_rust_sidecar_binary()
    sidecar_port = _free_port()
    sidecar_state = tmp_path / "rust-sidecar-state"
    sidecar_url = f"http://127.0.0.1:{sidecar_port}"
    custom_relay_url = "https://relay.example.local"
    custom_alpn = "/openmapzim/m8-test/1"

    proc = subprocess.Popen(
        [
            str(sidecar_bin),
            "--listen",
            f"127.0.0.1:{sidecar_port}",
            "--state-dir",
            str(sidecar_state),
            "--relay-mode",
            "disabled",
            "--network-mode",
            "lan_mdns",
            "--custom-relay-url",
            custom_relay_url,
            "--custom-alpn",
            custom_alpn,
            "--no-open",
            "--no-mdns",
            "--auth-disabled",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    try:
        client = SidecarClient(base_url=sidecar_url)
        health = None
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                _, stderr_b = proc.communicate(timeout=2)
                pytest.fail(f"openmapzim-iroh exited early ({proc.returncode}): {stderr_b.decode('utf-8', 'replace')}")
            health = client.get_health()
            if health is not None:
                break
            time.sleep(0.1)
        assert health is not None, "openmapzim-iroh sidecar failed to become healthy"
        assert health["status"] == "ok"
        assert health["endpoint_id"] != health["private_sync_endpoint_id"]
        assert health["custom_relay_url"] == custom_relay_url
        assert health["custom_alpn"] == custom_alpn

        monkeypatch.setenv("OPENMAPZIM_IROH_SIDECAR_URL", sidecar_url)
        downloads_dir, tiles_dir, cache_dir, state_dir = _create_mesh_fixture(tmp_path)

        node_srv = create_mesh_server(
            "127.0.0.1",
            0,
            downloads_dir=downloads_dir,
            regions_root=tmp_path,
            cache_dir=cache_dir,
            state_dir=state_dir,
        )
        threading.Thread(target=node_srv.serve_forever, daemon=True).start()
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
        threading.Thread(target=slicer_srv.serve_forever, daemon=True).start()
        slicer_base = f"http://127.0.0.1:{slicer_srv.server_address[1]}"

        gateway_srv = _ReusableThreadingServer(("127.0.0.1", 0), _make_gateway_handler(slicer_base, node_base))
        threading.Thread(target=gateway_srv.serve_forever, daemon=True).start()
        gateway_url = f"http://127.0.0.1:{gateway_srv.server_address[1]}"

        try:
            # 1. Verify /api/mesh/stats & /api/mesh/summary include additive 'swarm' telemetry
            for base in (node_base, slicer_base, gateway_url):
                stats = requests.get(f"{base}/api/mesh/stats", timeout=5).json()
                summary = requests.get(f"{base}/api/mesh/summary", timeout=5).json()
                for payload in (stats, summary):
                    assert "swarm" in payload and isinstance(payload["swarm"], dict)
                    swarm = payload["swarm"]
                    assert "piece_rarity_distribution" in swarm
                    assert "origin_upload_ratio" in swarm
                    assert "endgame_duplicate_bytes" in swarm
                    assert "peer_backoff_scores" in swarm
                    assert swarm["custom_relay_url"] == custom_relay_url
                    assert swarm["custom_alpn"] == custom_alpn

            # 2. Verify /content/<archive_id>/<path> behind gateway
            r_content = requests.get(f"{gateway_url}/content/terrazim_us_ca_m8/index.html", timeout=5)
            assert r_content.status_code == 200
            assert "m8" in r_content.text

            # 3. Verify 409 Conflict lock on PUT /api/mesh/config/policy with bwprobe_enabled=True in lan_mdns/disabled
            for relay_mode, net_mode in (
                ("disabled", "lan_mdns"),
                ("disabled", "airgapped"),
                ("default", "lan_mdns"),
                ("default", "metered"),
            ):
                r_409 = requests.put(
                    f"{slicer_base}/api/mesh/config/policy",
                    json={"relay_mode": relay_mode, "network_mode": net_mode, "bwprobe_enabled": True},
                    timeout=5,
                )
                assert r_409.status_code == 409, f"Expected 409 for {relay_mode}/{net_mode}: {r_409.text}"
                assert r_409.json()["code"] == "BWPROBE_FORBIDDEN_IN_MODE"

            # 4. Offline Playwright test against site/mesh/ while sidecar is active, then stopped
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
                page.locator('[data-view-mode="advanced"]').click()
                page.locator("#advanced-view").wait_for(state="visible", timeout=5000)
                page.wait_for_function(
                    "() => (document.getElementById('swarm-status-pill')?.textContent || '').includes('Sidecar Active')"
                )

                assert page.locator("#swarm-active-grid").is_visible() is True
                assert page.locator("#swarm-standby-card").is_visible() is False
                assert "0.00" in page.locator("#swarm-origin-ratio").inner_text()
                assert page.locator("#swarm-endgame-dup-bytes").inner_text().strip() == "0 B"
                assert page.locator("#swarm-custom-relay-url").inner_text().strip() == custom_relay_url
                assert page.locator("#swarm-custom-alpn").inner_text().strip() == custom_alpn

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

                page.set_viewport_size({"width": 390, "height": 844})
                assert (
                    page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                    is True
                )
                page.set_viewport_size({"width": 1440, "height": 900})

                # 5. Stop Rust sidecar cleanly -> verify graceful degradation to swarm omitted & standby card
                proc.terminate()
                proc.wait(timeout=5)

                for base in (node_base, slicer_base):
                    r_stats = requests.get(f"{base}/api/mesh/stats", timeout=5)
                    r_sum = requests.get(f"{base}/api/mesh/summary", timeout=5)
                    assert r_stats.status_code == 200
                    assert r_sum.status_code == 200
                    assert r_stats.json().get("swarm") is None
                    assert r_sum.json().get("swarm") is None

                page.locator("#refresh-now-btn").click()
                page.wait_for_function(
                    "() => (document.getElementById('swarm-status-pill')?.textContent || '').includes('Standby')"
                )
                assert page.locator("#swarm-standby-card").is_visible() is True
                assert page.locator("#swarm-active-grid").is_visible() is False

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
    finally:
        _stop_proc(proc)


def test_m8_dashboard_renders_populated_swarm_metrics_offline(tmp_path: Path) -> None:
    """Verify #swarm-rarity-list and #swarm-backoff-list render populated swarm distributions cleanly."""
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    class _MockSidecarHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/sidecar/health":
                payload = {
                    "status": "ok",
                    "endpoint_id": "11" * 32,
                    "private_sync_endpoint_id": "22" * 32,
                    "relay_mode": "disabled",
                    "network_mode": "lan_mdns",
                    "bwprobe_allowed": False,
                    "bwprobe_enabled": False,
                    "custom_relay_url": "https://relay.example.local",
                    "custom_alpn": "/openmapzim/m8/1",
                    "active_swarms": 2,
                }
            elif self.path == "/sidecar/swarm":
                payload = {
                    "piece_rarity_distribution": {"0": 1, "1": 4, "2+": 15},
                    "origin_upload_ratio": 1.08,
                    "endgame_duplicate_bytes": 16384,
                    "peer_backoff_scores": {
                        "peer-field-ipad-01": 0.94,
                        "peer-nomad-relay-02": 0.35,
                    },
                    "custom_relay_url": "https://relay.example.local",
                    "custom_alpn": "/openmapzim/m8/1",
                    "active_swarms": 2,
                }
            else:
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    sidecar_srv = _ReusableThreadingServer(("127.0.0.1", 0), _MockSidecarHandler)
    threading.Thread(target=sidecar_srv.serve_forever, daemon=True).start()
    sidecar_url = f"http://127.0.0.1:{sidecar_srv.server_address[1]}"

    downloads_dir, tiles_dir, cache_dir, state_dir = _create_mesh_fixture(tmp_path)
    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads_dir,
        regions_root=tmp_path,
        cache_dir=cache_dir,
        state_dir=state_dir,
    )
    node_srv.mesh_service.sidecar = SidecarClient(base_url=sidecar_url)
    threading.Thread(target=node_srv.serve_forever, daemon=True).start()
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
    threading.Thread(target=slicer_srv.serve_forever, daemon=True).start()
    slicer_base = f"http://127.0.0.1:{slicer_srv.server_address[1]}"

    gateway_srv = _ReusableThreadingServer(("127.0.0.1", 0), _make_gateway_handler(slicer_base, node_base))
    threading.Thread(target=gateway_srv.serve_forever, daemon=True).start()
    gateway_url = f"http://127.0.0.1:{gateway_srv.server_address[1]}"

    try:
        external_requests: list[str] = []
        console_errors: list[str] = []
        page_errors: list[str] = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})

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

            page.goto(f"{gateway_url}/mesh/", wait_until="networkidle")
            page.locator('[data-view-mode="advanced"]').click()
            page.locator("#advanced-view").wait_for(state="visible", timeout=5000)
            page.wait_for_function(
                "() => (document.getElementById('swarm-status-pill')?.textContent || '').includes('2 Swarms')"
            )

            assert page.locator("#swarm-active-grid").is_visible() is True
            assert page.locator("#swarm-origin-ratio").inner_text().strip() == "1.08×"
            assert page.locator("#swarm-endgame-dup-bytes").inner_text().strip() == "16.0 KiB"
            assert "Replica count 2+" in page.locator("#swarm-rarity-list").inner_text()
            assert "20 pieces" in page.locator("#swarm-rarity-total-tag").inner_text()
            assert "score 0.94" in page.locator("#swarm-backoff-list").inner_text()
            assert "score 0.35" in page.locator("#swarm-backoff-list").inner_text()
            assert (
                page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                is True
            )

            page.set_viewport_size({"width": 390, "height": 844})
            assert (
                page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                is True
            )
            browser.close()

        assert external_requests == []
        assert console_errors == []
        assert page_errors == []
    finally:
        gateway_srv.shutdown()
        gateway_srv.server_close()
        slicer_srv.shutdown()
        slicer_srv.server_close()
        node_srv.shutdown()
        node_srv.server_close()
        sidecar_srv.shutdown()
        sidecar_srv.server_close()


def test_python_node_sync_pull_addr_and_507_budget_with_real_rust_sidecar(tmp_path: Path) -> None:
    """Verify two openmapzim-iroh + openmapzim-node pairs complete a pull and enforce 507 budget."""
    bin_path = _ensure_rust_sidecar_binary()

    seed_dir = tmp_path / "seed"
    client_dir = tmp_path / "client"
    seed_dl = seed_dir / "downloads"
    client_dl = client_dir / "downloads"
    seed_dl.mkdir(parents=True, exist_ok=True)
    client_dl.mkdir(parents=True, exist_ok=True)

    # Create a real uncompressed ZIM fixture (~512 KiB) in seed downloads.
    sample_zim = seed_dl / "terrazim_sample_test.zim"
    payload = bytes((i * 29 + 3) % 251 for i in range(512 * 1024))
    with Creator(sample_zim).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "terrazim_sample_test")
        creator.add_metadata("Title", "Sample Test ZIM")
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>sample</body></html>"))
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", payload))

    seed_sidecar_port = _free_port()
    client_sidecar_port = _free_port()

    seed_proc = subprocess.Popen(
        [
            str(bin_path),
            "--listen",
            f"127.0.0.1:{seed_sidecar_port}",
            "--state-dir",
            str(seed_dir / "iroh-state"),
            "--downloads-dir",
            str(seed_dl),
            "--relay-mode",
            "disabled",
            "--network-mode",
            "lan_mdns",
            "--site-name",
            "seed-test",
            "--no-open",
            "--no-mdns",
            "--auth-disabled",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    client_proc = subprocess.Popen(
        [
            str(bin_path),
            "--listen",
            f"127.0.0.1:{client_sidecar_port}",
            "--state-dir",
            str(client_dir / "iroh-state"),
            "--downloads-dir",
            str(client_dl),
            "--relay-mode",
            "disabled",
            "--network-mode",
            "lan_mdns",
            "--max-storage-mib",
            "1",
            "--site-name",
            "client-test",
            "--no-open",
            "--no-mdns",
            "--auth-disabled",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )

    seed_node = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=seed_dl,
        state_dir=seed_dir / "py-state",
        relay_mode="disabled",
        network_mode="lan_mdns",
    )
    seed_node.mesh_service.sidecar = SidecarClient(base_url=f"http://127.0.0.1:{seed_sidecar_port}")
    threading.Thread(target=seed_node.serve_forever, daemon=True).start()
    seed_node_url = f"http://127.0.0.1:{seed_node.server_address[1]}"

    client_node = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=client_dl,
        state_dir=client_dir / "py-state",
        relay_mode="disabled",
        network_mode="lan_mdns",
    )
    client_node.mesh_service.sidecar = SidecarClient(base_url=f"http://127.0.0.1:{client_sidecar_port}")
    threading.Thread(target=client_node.serve_forever, daemon=True).start()
    client_node_url = f"http://127.0.0.1:{client_node.server_address[1]}"

    try:
        seed_addr = None
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if seed_proc.poll() is not None:
                _, err = seed_proc.communicate(timeout=2)
                pytest.fail(f"seed openmapzim-iroh exited early ({seed_proc.returncode}): {err}")
            try:
                r = requests.get(f"{seed_node_url}/api/mesh/addr", timeout=1.0)
                if r.status_code == 200 and r.json().get("seeded_blobs"):
                    seed_addr = r.json()
                    break
            except Exception:
                pass
            time.sleep(0.1)
        assert seed_addr is not None
        assert seed_addr["site_name"] == "seed-test"
        blob = seed_addr["seeded_blobs"][0]

        client_ready = False
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if client_proc.poll() is not None:
                _, err = client_proc.communicate(timeout=2)
                pytest.fail(f"client openmapzim-iroh exited early ({client_proc.returncode}): {err}")
            try:
                rc = requests.get(f"{client_node_url}/api/mesh/addr", timeout=1.0)
                if rc.status_code == 200 and rc.json().get("status") == "ok":
                    client_ready = True
                    break
            except Exception:
                pass
            time.sleep(0.1)
        assert client_ready, "client openmapzim-iroh failed to become ready"

        # 507 STORAGE_BUDGET_EXCEEDED check (> 1 MiB)
        r_507 = requests.post(
            f"{client_node_url}/api/mesh/sync/pull",
            json={
                "blake3_root": blob["blake3_root"],
                "size_bytes": 5 * 1024 * 1024,
                "filename": "too_big.zim",
                "peers": [seed_addr["endpoint_addr"]],
            },
            timeout=5.0,
        )
        assert r_507.status_code == 507
        assert r_507.json()["code"] == "STORAGE_BUDGET_EXCEEDED"

        # Real loopback pull within 1 MiB budget
        r_pull = requests.post(
            f"{client_node_url}/api/mesh/sync/pull",
            json={
                "blake3_root": blob["blake3_root"],
                "size_bytes": blob["size_bytes"],
                "filename": blob["filename"],
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 65536,
            },
            timeout=5.0,
        )
        assert r_pull.status_code == 202
        job_id = r_pull.json()["job"]["job_id"]

        done_job = None
        for _ in range(100):
            jobs_r = requests.get(f"{client_node_url}/api/mesh/sync/jobs", timeout=2.0).json()
            for j in jobs_r["jobs"]:
                if j["job_id"] == job_id and j["status"] != "running":
                    done_job = j
                    break
            if done_job is not None:
                break
            time.sleep(0.1)

        assert done_job is not None and done_job["status"] == "completed", f"job={done_job}"
        assert done_job["verified"] is True
        assert (client_dl / blob["filename"]).is_file()
        assert (client_dl / blob["filename"]).read_bytes() == sample_zim.read_bytes()

        r_imp = requests.post(f"{client_node_url}/api/mesh/blobs/import-dir", timeout=5.0)
        assert r_imp.status_code == 200
        assert r_imp.json()["inventory_count"] >= 1
    finally:
        seed_node.shutdown()
        seed_node.server_close()
        client_node.shutdown()
        client_node.server_close()
        for p in (seed_proc, client_proc):
            _stop_proc(p)
