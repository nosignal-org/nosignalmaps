"""Unit tests verifying AF_INET6 and dual-stack [::] HTTP binding for Python servers."""

from __future__ import annotations

from pathlib import Path
import socket
import threading

import pytest
import requests

from terrazim.mesh.node import create_mesh_server
from terrazim.mission.server import MissionServerConfig, create_mission_server


def _has_ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(("::1", 0))
            return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    not _has_ipv6_loopback(),
    reason="IPv6 loopback (::1) unavailable on this host",
)


def test_mesh_http_server_binds_ipv6_loopback_and_serves_health(tmp_path: Path) -> None:
    srv = create_mesh_server(
        "::1",
        0,
        state_dir=tmp_path / "mesh-state",
        downloads_dir=tmp_path / "downloads",
        auth_enabled=False,
    )
    assert srv.address_family == socket.AF_INET6
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        resp = requests.get(f"http://[::1]:{port}/api/mesh/health", timeout=5)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
    finally:
        srv.shutdown()
        srv.server_close()


def test_mesh_http_server_dual_stack_wildcard_accepts_ipv4_and_ipv6(tmp_path: Path) -> None:
    srv = create_mesh_server(
        "::",
        0,
        state_dir=tmp_path / "mesh-state-dual",
        downloads_dir=tmp_path / "downloads-dual",
        auth_enabled=False,
    )
    assert srv.address_family == socket.AF_INET6
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        r_v6 = requests.get(f"http://[::1]:{port}/api/mesh/health", timeout=5)
        assert r_v6.status_code == 200
        r_v4 = requests.get(f"http://127.0.0.1:{port}/api/mesh/health", timeout=5)
        assert r_v4.status_code == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_mission_http_server_binds_ipv6_loopback_and_serves_health(tmp_path: Path) -> None:
    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "tiles",
        downloads_dir=tmp_path / "downloads",
        mesh_state_dir=tmp_path / "mesh-state",
    )
    srv = create_mission_server("::1", 0, config=cfg)
    assert srv.address_family == socket.AF_INET6
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        resp = requests.get(f"http://[::1]:{port}/api/mission/health", timeout=5)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
    finally:
        srv.shutdown()
        srv.server_close()


def test_mission_http_server_dual_stack_wildcard_accepts_ipv4_and_ipv6(tmp_path: Path) -> None:
    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "tiles-dual",
        downloads_dir=tmp_path / "downloads-dual",
        mesh_state_dir=tmp_path / "mesh-state-dual",
    )
    srv = create_mission_server("::", 0, config=cfg)
    assert srv.address_family == socket.AF_INET6
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        r_v6 = requests.get(f"http://[::1]:{port}/api/mission/health", timeout=5)
        assert r_v6.status_code == 200
        r_v4 = requests.get(f"http://127.0.0.1:{port}/api/mission/health", timeout=5)
        assert r_v4.status_code == 200
    finally:
        srv.shutdown()
        srv.server_close()
