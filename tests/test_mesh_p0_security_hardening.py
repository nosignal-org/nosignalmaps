"""Regression tests for Phase 1 NoSignalMesh & Mission Slicer P0 security hardening."""

from __future__ import annotations

import http.server
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from terrazim.mission.server import MissionServerConfig, create_mission_server


class _EchoUpstreamHandler(http.server.BaseHTTPRequestHandler):
    received_headers: list[dict[str, str]] = []

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        self.__class__.received_headers.append({k.lower(): v for k, v in self.headers.items()})
        body = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        if length > 0:
            self.rfile.read(length)
        self.__class__.received_headers.append({k.lower(): v for k, v in self.headers.items()})
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_mission_slicer_scopes_cors_and_tags_forwarded_proxy_headers(tmp_path: Path) -> None:
    _EchoUpstreamHandler.received_headers = []
    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EchoUpstreamHandler)
    up_port = upstream.server_address[1]
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()

    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "tiles",
        viewer_dir=tmp_path / "viewer",
        downloads_dir=tmp_path / "downloads",
        cache_dir=tmp_path / "cache",
        openmapzim_node_url=f"http://127.0.0.1:{up_port}",
    )
    server = create_mission_server("127.0.0.1", 0, config=cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    try:
        # 1. Public read-only /api/mission/health still returns ACAO: *
        with urllib.request.urlopen(f"{base}/api/mission/health", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"

        # 2. Public read-only /api/mesh/health returns ACAO: * AND forwards X-NoSignal-Forwarded: 1
        with urllib.request.urlopen(f"{base}/api/mesh/health", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"

        # 3. Admin/control /api/mesh/config MUST NOT return ACAO: * and MUST send forwarding headers
        with urllib.request.urlopen(f"{base}/api/mesh/config", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") is None
            assert resp.headers.get("Vary") == "Origin"

        # 4. Mutating PUT /api/mesh/config/policy MUST NOT return ACAO: *
        put_req = urllib.request.Request(
            f"{base}/api/mesh/config/policy",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(put_req, timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") is None

        # 5. OPTIONS preflight for mutating /api/mesh/config/policy MUST NOT return ACAO: *
        opt_req = urllib.request.Request(
            f"{base}/api/mesh/config/policy",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "PUT",
            },
            method="OPTIONS",
        )
        with urllib.request.urlopen(opt_req, timeout=5) as resp:
            assert resp.status == 204
            assert resp.headers.get("Access-Control-Allow-Origin") is None

        # Verify every proxied request carried X-NoSignal-Forwarded: 1 & X-Forwarded-For
        assert len(_EchoUpstreamHandler.received_headers) >= 3
        for hdrs in _EchoUpstreamHandler.received_headers:
            assert hdrs.get("x-nosignal-forwarded") == "1"
            assert hdrs.get("x-forwarded-for")
            assert hdrs.get("x-real-ip")
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()
