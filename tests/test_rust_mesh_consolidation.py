"""Offline integration and contract tests for single-binary NoSignalMesh consolidation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import time
import urllib.request

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
CARGO_TARGET = Path(
    os.environ.get("NOSIGNAL_CARGO_TARGET", str(REPO_ROOT / "rust" / "openmapzim-iroh" / "target"))
)
NODE_BIN = CARGO_TARGET / "debug" / "nosignalmesh-node"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http(url: str, timeout_s: float = 15.0) -> str:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                return resp.read().decode("utf-8")
        except Exception as exc:
            last_err = exc
            time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {url}: {last_err}")


def _http_get(url: str) -> tuple[str, str]:
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        ct = resp.headers.get("Content-Type", "")
        return ct, resp.read().decode("utf-8")


def _write_synthetic_zim_and_idx(downloads_dir: Path, name: str, region: str, tile_count: int) -> None:
    zim_path = downloads_dir / name
    hdr = bytearray(80)
    hdr[0:4] = b"ZIM\x04"
    struct.pack_into("<HH", hdr, 4, 6, 2)
    struct.pack_into("<II", hdr, 24, 42, 7)
    zim_path.write_bytes(bytes(hdr))

    idx_path = downloads_dir / f"{name}.idx"
    prefix = json.dumps(
        {
            "format": "zim.idx.v1",
            "region": region,
            "title": f"Test {region}",
            "bounds": [-112.5, 37.0, -112.0, 37.5],
            "tile_count": tile_count,
        }
    )[:-1]
    # Append > 256 KiB synthetic tiers block that header-only scanner must skip.
    with idx_path.open("wb") as fh:
        fh.write((prefix + ',"tiers":{').encode("utf-8"))
        chunk = b'"0":' + (b"1" * 32768)
        for i in range(9):
            if i:
                fh.write(b",")
            fh.write(chunk.replace(b'"0":', f'"{i}":'.encode("ascii")))
        fh.write(b"}}")


def test_single_container_compose_and_dashboard_json_contracts() -> None:
    compose_path = REPO_ROOT / "deploy" / "seeder-node" / "docker-compose.single.yml"
    assert compose_path.is_file(), "Missing deploy/seeder-node/docker-compose.single.yml"
    compose_text = compose_path.read_text(encoding="utf-8")
    assert "nosignalmesh-node:" in compose_text
    assert "/api/mesh/health" in compose_text
    assert "stop_grace_period:" in compose_text
    assert "kiwix-serve:" in compose_text
    assert "profiles:" in compose_text
    # Ensure no embedded Arrow/Parquet or Vector sidecar crept into single-container compose.
    lowered = compose_text.lower()
    assert "vector:" not in lowered
    assert "parquet" not in lowered

    dash_path = REPO_ROOT / "deploy" / "monitoring" / "nosignalmesh-dashboard.json"
    assert dash_path.is_file(), "Missing deploy/monitoring/nosignalmesh-dashboard.json"
    dash = json.loads(dash_path.read_text(encoding="utf-8"))
    assert dash["uid"] == "nosignalmesh-node-overview"
    panels = dash["panels"]
    assert isinstance(panels, list) and len(panels) >= 10
    exprs = [
        t["expr"]
        for p in panels
        for t in p.get("targets", [])
        if isinstance(t.get("expr"), str)
    ]
    joined = "\n".join(exprs)
    for metric in (
        "nosignalmesh_uptime_seconds",
        "nosignalmesh_wan_upload_bytes_total",
        "nosignalmesh_ledbat_rtt_p50_ms",
        "nosignalmesh_metrics_db_rrd_rows",
        "nosignalmesh_metrics_db_degraded",
        "nosignalmesh_enospc_errors_total",
        "nosignalmesh_zim_scan_cache_hits_total",
    ):
        assert metric in joined, f"Dashboard missing metric: {metric}"


def test_consolidation_docs_exist_and_document_boundary() -> None:
    for rel in (
        "docs/MESH_CONSOLIDATION_PLAN.md",
        "docs/MESH_CONSOLIDATION_SPEC.md",
        "docs/MESH_CONSOLIDATION_VALIDATION_SPEC.md",
    ):
        doc = REPO_ROOT / rel
        assert doc.is_file(), f"Missing {rel}"
        text = doc.read_text(encoding="utf-8")
        assert "nosignalmesh-node" in text
        assert "redb" in text
    spec = (REPO_ROOT / "docs" / "MESH_CONSOLIDATION_SPEC.md").read_text(encoding="utf-8")
    assert "Arrow/Parquet" in spec
    assert "1,440" in spec
    assert "2,160" in spec


@pytest.mark.skipif(not NODE_BIN.is_file(), reason="nosignalmesh-node binary not built yet")
def test_nosignalmesh_node_binary_endpoints_and_graceful_shutdown(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    downloads_dir = tmp_path / "downloads"
    state_dir.mkdir()
    downloads_dir.mkdir()
    _write_synthetic_zim_and_idx(
        downloads_dir,
        "nosignal_terrain_canyon_2026-12.zim",
        "canyon",
        9876,
    )

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [
            str(NODE_BIN),
            "--listen",
            f"127.0.0.1:{port}",
            "--state-dir",
            str(state_dir),
            "--downloads-dir",
            str(downloads_dir),
            "--relay-mode",
            "disabled",
            "--network-mode",
            "lan_mdns",
            "--site-name",
            "ci-edge-test",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health_raw = _wait_http(f"{base}/api/mesh/health")
        health = json.loads(health_raw)
        assert health["status"] == "ok"
        assert health["site_name"] == "ci-edge-test"

        # Inventory endpoint reads .zim.idx header without loading huge tiers map.
        _, inv1_raw = _http_get(f"{base}/api/mesh/inventory")
        inv1 = json.loads(inv1_raw)
        assert inv1["schema"] == "nosignalmesh.inventory.v1"
        assert inv1["archive_count"] == 1
        entry = inv1["archives"][0]
        assert entry["region"] == "canyon"
        assert entry["idx_tile_count"] == 9876
        assert entry["valid_zim_header"] is True
        assert inv1["cache_misses"] == 1

        # Second inventory call must hit stat cache.
        _, inv2_raw = _http_get(f"{base}/api/mesh/inventory")
        inv2 = json.loads(inv2_raw)
        assert inv2["cache_hits"] == 1

        # Storage endpoint returns stat-only breakdown.
        _, stor_raw = _http_get(f"{base}/api/mesh/storage")
        stor = json.loads(stor_raw)
        assert stor["downloads_bytes"] > 256 * 1024
        categories = {item["category"] for item in stor["breakdown"]}
        assert {"downloads", "regions_tiles", "slicer_cache", "mesh_state"}.issubset(categories)

        # Summary and stats endpoints report embedded redb metadata.
        _, sum_raw = _http_get(f"{base}/api/mesh/summary")
        summary = json.loads(sum_raw)
        assert summary["schema"] == "nosignalmesh.summary.v1"
        assert summary["node"]["service"] == "nosignalmesh-node"
        assert summary["metrics_db"]["engine"] == "redb"

        _, stats_raw = _http_get(f"{base}/api/mesh/stats")
        stats = json.loads(stats_raw)
        assert stats["metrics_db"]["engine"] == "redb"
        assert stats["metrics_db"]["degraded"] is False

        # Prometheus /metrics returns valid exposition text.
        ct, prom = _http_get(f"{base}/metrics")
        assert ct.startswith("text/plain")
        assert "nosignalmesh_build_info{" in prom
        assert 'site="ci-edge-test"' in prom
        assert "# TYPE nosignalmesh_wan_upload_bytes_total counter" in prom
        # Hit count is 2 because /api/mesh/inventory (2nd call) and /api/mesh/summary both hit the cache.
        assert "nosignalmesh_zim_scan_cache_hits_total 2" in prom
        assert "nosignalmesh_zim_scan_cache_misses_total 1" in prom
        assert 'nosignalmesh_metrics_db_rrd_rows{window="1m"}' in prom

        # Graceful SIGTERM flushes embedded redb database.
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10.0)
        assert rc == 0, f"Expected clean SIGTERM exit 0, got {rc}; stderr={proc.stderr.read() if proc.stderr else ''}"
        assert (state_dir / "metrics.redb").is_file()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
