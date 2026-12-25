"""Tests for M8/M10: Rust sidecar HTTP bridge, private track archiving, catalog exclusion, and TAK CoT bridge."""

from __future__ import annotations

import http.server
import json
from pathlib import Path
import socket
import socketserver
import subprocess
import threading
import time
import xml.etree.ElementTree as ET

import pytest
import requests

from terrazim.mesh.blake3 import blake3_file
from terrazim.mesh.node import MeshNodeService, create_mesh_server
from terrazim.mesh.sidecar_bridge import SidecarClient
from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.mission.tak_client import build_cot_beacon_xml
from terrazim.zim.pack import ZimMetadata, pack_zim_archive

ROOT = Path(__file__).resolve().parents[1]
RUST_SIDECAR_BIN = ROOT / "rust" / "openmapzim-iroh" / "target" / "debug" / "openmapzim-iroh"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_sidecar_bridge_unset_and_unreachable_graceful_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENMAPZIM_IROH_SIDECAR_URL", raising=False)
    client = SidecarClient()
    assert client.get_health() is None
    assert client.get_swarm() is None
    assert client.put_policy({"relay_mode": "disabled"}) is None
    assert client.get_private_tracks_outbox() is None

    # Unreachable port -> returns None gracefully and MeshNodeService omits 'swarm'
    unused_port = _free_port()
    svc = MeshNodeService(state_dir=tmp_path / "state", sidecar_url=f"http://127.0.0.1:{unused_port}")
    try:
        stats = svc.get_stats()
        summary = svc.get_summary()
        assert "swarm" not in stats
        assert "swarm" not in summary
    finally:
        svc.close()


def test_private_track_archive_ingest_catalog_exclusion_and_tak_cot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    seed_zim = dl_dir / "terrazim_us-ut-zion.zim"
    pack_zim_archive(
        seed_zim,
        ZimMetadata(name="terrazim_zion", title="Zion Seed"),
        data_only=True,
        workers=1,
    )
    seed_root_before, _ = blake3_file(seed_zim)

    # Mock TAK Server receiving CoT XML
    cot_received: list[str] = []

    class _TakHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            ln = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(ln).decode("utf-8")
            if self.path == "/Marti/api/cot":
                cot_received.append(body)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
            else:
                self.send_response(404)
                self.end_headers()

    class _Srv(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    tak_srv = _Srv(("127.0.0.1", 0), _TakHandler)
    tak_port = tak_srv.server_address[1]
    threading.Thread(target=tak_srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("TAK_SERVER_URL", f"http://127.0.0.1:{tak_port}")

    # Direct CoT XML helper check
    sample_beacon = {
        "sender_short_id": [1, 2, 3, 4, 5, 6, 7, 8],
        "timestamp_ms": 1_765_900_001_000,
        "lat": 37.259,
        "lon": -112.951,
        "alt_m": 1310.0,
        "speed_mps": 2.0,
        "heading_deg": 90.0,
        "battery_pct": 91,
        "callsign": "ALPHA-1",
    }
    cot_xml = build_cot_beacon_xml(sample_beacon)
    ev = ET.fromstring(cot_xml)
    assert ev.tag == "event"
    assert ev.attrib["type"] == "a-f-G-U-C"
    assert ev.find("./detail/contact").attrib["callsign"] == "ALPHA-1"

    state_dir = tmp_path / "mesh-state"
    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "tiles",
        downloads_dir=dl_dir,
        mesh_state_dir=state_dir,
    )
    mission_srv = create_mission_server("127.0.0.1", 0, config=cfg)
    m_port = mission_srv.server_address[1]
    threading.Thread(target=mission_srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{m_port}"

    try:
        # Ingest track segment + opt-in live beacon
        ingest_payload = {
            "segment": {
                "track_id": "../zion/west-rim",
                "seq": 1,
                "name": "West Rim Ridge",
                "recorded_at_ms": 1_765_900_000_000,
                "points": [
                    {"lat": 37.285, "lon": -112.961, "ele_m": 1920.0, "grade_pct": 6.2, "timestamp_ms": 1_765_900_000_000},
                    {"lat": 37.287, "lon": -112.960, "ele_m": 1955.0, "grade_pct": 8.1, "timestamp_ms": 1_765_900_060_000},
                ],
            },
            "beacon": sample_beacon,
            "forward_tak": True,
        }
        r_ing = requests.post(f"{base}/api/mesh/private-tracks/ingest", json=ingest_payload, timeout=5)
        assert r_ing.status_code == 200, r_ing.text
        body = r_ing.json()
        assert body["status"] == "archived"
        assert len(body["archived_segments"]) == 1
        assert body["cot_forwarded"]["status"] == "forwarded"
        assert len(cot_received) == 1
        assert 'type="a-f-G-U-C"' in cot_received[0]

        gpx_rel = body["archived_segments"][0]["gpx_path"]
        kml_rel = body["archived_segments"][0]["kml_path"]
        assert gpx_rel.startswith("private-tracks/")
        assert ".." not in gpx_rel
        assert (state_dir / gpx_rel).is_file()
        assert (state_dir / kml_rel).is_file()
        assert "<gpx" in (state_dir / gpx_rel).read_text(encoding="utf-8")
        assert "<kml" in (state_dir / kml_rel).read_text(encoding="utf-8")

        # Verify private tracks are strictly excluded from /api/catalog.json & /api/mesh/inventory
        cat = requests.get(f"{base}/api/catalog.json", timeout=5).json()
        assert [p["filename"] for p in cat["packs"]] == ["terrazim_us-ut-zion.zim"]
        inv = requests.get(f"{base}/api/mesh/inventory", timeout=5).json()
        assert [a["filename"] for a in inv["archives"]] == ["terrazim_us-ut-zion.zim"]

        # Immutable seed BLAKE3 root unchanged
        seed_root_after, _ = blake3_file(seed_zim)
        assert seed_root_before == seed_root_after
    finally:
        mission_srv.shutdown()
        mission_srv.server_close()
        tak_srv.shutdown()
        tak_srv.server_close()


def test_real_rust_openmapzim_iroh_sidecar_integration(tmp_path: Path) -> None:
    if not RUST_SIDECAR_BIN.is_file():
        pytest.skip("openmapzim-iroh debug binary not built")

    sidecar_port = _free_port()
    sidecar_state = tmp_path / "rust-sidecar-state"
    sidecar_url = f"http://127.0.0.1:{sidecar_port}"

    proc = subprocess.Popen(
        [
            str(RUST_SIDECAR_BIN),
            "--listen",
            f"127.0.0.1:{sidecar_port}",
            "--state-dir",
            str(sidecar_state),
            "--relay-mode",
            "disabled",
            "--network-mode",
            "lan_mdns",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        # Wait up to 8s for sidecar to bind
        health = None
        client = SidecarClient(base_url=sidecar_url)
        for _ in range(40):
            health = client.get_health()
            if health is not None:
                break
            time.sleep(0.2)
        assert health is not None, "openmapzim-iroh sidecar failed to become healthy"
        assert health["status"] == "ok"
        assert health["endpoint_id"] != health["private_sync_endpoint_id"]
        assert health["bwprobe_allowed"] is False

        # Wire MeshNodeService to live Rust sidecar
        node_srv = create_mesh_server(
            "127.0.0.1",
            0,
            state_dir=tmp_path / "py-mesh-state",
        )
        node_srv.mesh_service.sidecar = client
        node_port = node_srv.server_address[1]
        threading.Thread(target=node_srv.serve_forever, daemon=True).start()
        node_base = f"http://127.0.0.1:{node_port}"

        try:
            # 1. /api/mesh/stats & /api/mesh/summary enriched with live sidecar 'swarm' block
            stats = requests.get(f"{node_base}/api/mesh/stats", timeout=5).json()
            summary = requests.get(f"{node_base}/api/mesh/summary", timeout=5).json()
            assert "swarm" in stats
            assert "swarm" in summary
            assert "piece_rarity_distribution" in stats["swarm"]
            assert "origin_upload_ratio" in stats["swarm"]
            assert "endgame_duplicate_bytes" in stats["swarm"]
            assert "peer_backoff_scores" in stats["swarm"]

            # 2. Policy 409 Conflict lock propagated consistently
            r_409 = requests.put(
                f"{node_base}/api/mesh/config/policy",
                json={"bwprobe_enabled": True},
                timeout=5,
            )
            assert r_409.status_code == 409
            assert r_409.json()["code"] == "BWPROBE_FORBIDDEN_IN_MODE"

            # 3. Private track ingest -> Rust sidecar outbox -> Python pull & .gpx/.kml archive
            ingest_res = client.post_private_tracks_ingest(
                {
                    "segment": {
                        "track_id": "rust-synced-loop",
                        "seq": 2,
                        "name": "Bryce Navajo Rust Sync",
                        "recorded_at_ms": 1_765_900_123_000,
                        "points": [
                            {"lat": 37.621, "lon": -112.166, "ele_m": 2310.0, "grade_pct": 5.0, "timestamp_ms": 1_765_900_123_000},
                            {"lat": 37.623, "lon": -112.164, "ele_m": 2345.0, "grade_pct": 7.5, "timestamp_ms": 1_765_900_183_000},
                        ],
                    }
                }
            )
            assert ingest_res is not None and ingest_res[0] == 200

            r_sync = requests.get(f"{node_base}/api/mesh/private-tracks/outbox?sync=1", timeout=5)
            assert r_sync.status_code == 200
            sync_data = r_sync.json()
            assert len(sync_data["archived_segments"]) == 1
            gpx_path = tmp_path / "py-mesh-state" / sync_data["archived_segments"][0]["gpx_path"]
            assert gpx_path.is_file()
        finally:
            node_srv.shutdown()
            node_srv.server_close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
