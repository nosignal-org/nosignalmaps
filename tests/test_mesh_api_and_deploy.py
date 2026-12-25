"""API, paired/standalone slicer, deployment config, CLI, and R1 docs tests for TerraZIM Mesh."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import threading
import zipfile

from click.testing import CliRunner
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import numpy as np
from PIL import Image
import pytest
import requests

from terrazim.cli import main as cli_main
from terrazim.mesh import create_mesh_server
from terrazim.mission.server import MissionServerConfig, create_mission_server

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = ROOT / "deploy" / "seeder-node"
DOCS_DIR = ROOT / "docs"

# Covers mercantile tile (10, 171, 395) and (14, 2747, 6336)
EL_CAPITAN_BBOX = [-119.645, 37.725, -119.615, 37.745]


# ---------------------------------------------------------------------------
# Lightweight Synthetic Fixtures
# ---------------------------------------------------------------------------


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


def _make_webp_bytes(seed: int = 11) -> bytes:
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 255, size=(256, 256, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", lossless=True, quality=100)
    return buf.getvalue()


def _create_synthetic_env(tmp_path: Path) -> dict[str, Path]:
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    zim_path = downloads_dir / "terrazim_us-ca-synthetic.zim"

    payload = bytes((i * 29) % 251 for i in range(8192))
    with Creator(zim_path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "terrazim_us_ca_synthetic")
        creator.add_metadata("Title", "Synthetic Yosemite Region")
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>synth</body></html>"))
        creator.add_item(
            _BytesItem(
                "map-config.json",
                "application/json",
                json.dumps(
                    {
                        "region": "us-ca-synthetic",
                        "title": "Synthetic Yosemite Region",
                        "bounds": EL_CAPITAN_BBOX,
                    }
                ).encode("utf-8"),
            )
        )
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", payload))

    idx_path = Path(f"{zim_path}.idx")
    idx_path.write_text(
        json.dumps(
            {
                "region": "us-ca-synthetic",
                "title": "Synthetic Yosemite Region",
                "tile_count": 17,
                "bounds": EL_CAPITAN_BBOX,
            }
        ),
        encoding="utf-8",
    )

    # Synthetic tiles covering EL_CAPITAN_BBOX for fast slicing without external dist/
    tiles_dir = tmp_path / "demo" / "tiles"
    (tiles_dir / "terrain-base" / "10" / "171").mkdir(parents=True, exist_ok=True)
    (tiles_dir / "terrain-lidar" / "14" / "2747").mkdir(parents=True, exist_ok=True)
    (tiles_dir / "terrain-base" / "10" / "171" / "395.webp").write_bytes(_make_webp_bytes(1))
    (tiles_dir / "terrain-lidar" / "14" / "2747" / "6336.webp").write_bytes(_make_webp_bytes(2))

    viewer_dir = tmp_path / "demo"
    (viewer_dir / "index.html").write_text("<html><body>viewer</body></html>", encoding="utf-8")
    (viewer_dir / "map-config.json").write_text(
        json.dumps({"region": "us-ca-synthetic", "bounds": EL_CAPITAN_BBOX}),
        encoding="utf-8",
    )

    pois_path = viewer_dir / "data" / "backcountry_pois.geojson"
    pois_path.parent.mkdir(parents=True, exist_ok=True)
    pois_path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "El Capitan Camp", "kind": "camp"},
                        "geometry": {"type": "Point", "coordinates": [-119.63, 37.735]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    cache_dir = tmp_path / "slicer-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    node_state_dir = tmp_path / "mesh-state"
    node_state_dir.mkdir(parents=True, exist_ok=True)

    return {
        "downloads_dir": downloads_dir,
        "zim_path": zim_path,
        "tiles_dir": tiles_dir,
        "viewer_dir": viewer_dir,
        "pois_path": pois_path,
        "cache_dir": cache_dir,
        "node_state_dir": node_state_dir,
    }


def _start_server(server):
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server.server_address[1]


# ---------------------------------------------------------------------------
# 1. Direct openmapzim-node HTTP API & Restart Persistence
# ---------------------------------------------------------------------------


def test_openmapzim_node_http_all_endpoints_and_restart_persistence(tmp_path: Path) -> None:
    env = _create_synthetic_env(tmp_path)
    srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=env["downloads_dir"],
        regions_root=tmp_path,
        cache_dir=env["cache_dir"],
        state_dir=env["node_state_dir"],
    )
    port = _start_server(srv)
    base = f"http://127.0.0.1:{port}"
    try:
        r_health = requests.get(f"{base}/api/mesh/health", timeout=5)
        assert r_health.status_code == 200
        assert r_health.headers.get("Access-Control-Allow-Origin") == "*"
        h = r_health.json()
        assert h["schema"] == "openmapzim.mesh.v1"
        assert h["service"] == "openmapzim-node"
        assert h["node_connected"] is True
        assert h["relay_mode"] == "disabled"
        assert h["network_mode"] == "lan_mdns"
        assert h["bwprobe_allowed"] is False
        assert h["archive_count"] == 1
        orig_node_id = h["node_id"]

        for ep in ("summary", "stats", "storage", "peers", "transfers", "config", "bwprobe/status"):
            r = requests.get(f"{base}/api/mesh/{ep}", timeout=5)
            assert r.status_code == 200, ep
            assert "application/json" in r.headers.get("Content-Type", "")

        summary = requests.get(f"{base}/api/mesh/summary", timeout=5).json()
        assert summary["schema"] == "openmapzim.mesh.summary.v1"
        assert summary["slicer_metrics"] is None

        inv = requests.get(f"{base}/api/mesh/inventory?refresh=1", timeout=5).json()
        assert inv["archive_count"] == 1
        assert inv["verified_count"] == 1
        arc = inv["archives"][0]
        root = arc["blake3_root"]
        assert arc["idx_present"] is True
        assert arc["idx_tile_count"] == 17

        r_ver = requests.get(f"{base}/api/mesh/blobs/{root}/verify", timeout=5)
        assert r_ver.status_code == 200
        assert r_ver.json()["verified"] is True

        # Binary range serving & bounds checks
        raw_zim = env["zim_path"].read_bytes()
        r_range = requests.get(f"{base}/api/mesh/blobs/{root}/range?offset=100&length=512", timeout=5)
        assert r_range.status_code == 206
        assert r_range.headers["Content-Type"] == "application/octet-stream"
        assert r_range.headers["Accept-Ranges"] == "bytes"
        assert r_range.headers["X-TerraZIM-Blake3-Root"] == root
        assert r_range.headers["X-TerraZIM-Chunk-Size"] == "1024"
        assert r_range.headers["X-TerraZIM-Exempt-Lan"] == "true"
        assert r_range.content == raw_zim[100:612]

        assert requests.get(f"{base}/api/mesh/blobs/{root}/range?offset=-1&length=10", timeout=5).status_code == 400
        assert requests.get(f"{base}/api/mesh/blobs/{root}/range?offset=0&length=4194305", timeout=5).status_code == 400
        assert requests.get(f"{base}/api/mesh/blobs/{'0'*64}/range?offset=0&length=10", timeout=5).status_code == 404
        assert requests.get(f"{base}/api/mesh/blobs/{root}/range?offset={len(raw_zim)}&length=10", timeout=5).status_code == 416

        # Probe lock 409 in default lan_mdns + disabled relay
        assert (
            requests.put(
                f"{base}/api/mesh/config/policy",
                json={"bwprobe_enabled": True},
                timeout=5,
            ).status_code
            == 409
        )
        assert requests.post(f"{base}/api/mesh/bwprobe/run", json={}, timeout=5).status_code == 409

        # Validation 422 on NaN, bool-as-number, and cross-field rules
        assert (
            requests.put(
                f"{base}/api/mesh/config/rate-limits",
                data=b'{"global_upload_kib_s": NaN}',
                headers={"Content-Type": "application/json"},
                timeout=5,
            ).status_code
            == 422
        )
        assert (
            requests.put(
                f"{base}/api/mesh/config/rate-limits",
                json={"global_upload_kib_s": 100, "per_peer_upload_kib_s": 200},
                timeout=5,
            ).status_code
            == 422
        )
        assert (
            requests.put(
                f"{base}/api/mesh/config/quotas",
                json={"daily_upload_limit_mib": 2048, "monthly_upload_limit_gib": 1},
                timeout=5,
            ).status_code
            == 422
        )

        # Valid runtime updates across all 4 control endpoints
        assert (
            requests.put(
                f"{base}/api/mesh/config/rate-limits",
                json={"global_upload_kib_s": 3072, "per_peer_upload_kib_s": 768},
                timeout=5,
            ).status_code
            == 200
        )
        assert (
            requests.put(
                f"{base}/api/mesh/config/quotas",
                json={"daily_upload_limit_mib": 4096, "monthly_upload_limit_gib": 80},
                timeout=5,
            ).status_code
            == 200
        )
        assert (
            requests.put(
                f"{base}/api/mesh/config/schedules",
                json={
                    "enabled": True,
                    "timezone": "America/Los_Angeles",
                    "windows": [
                        {
                            "id": "night",
                            "label": "Night Window",
                            "mode": "off_peak",
                            "start_hhmm": "22:00",
                            "end_hhmm": "06:00",
                            "days": ["mon", "tue"],
                            "upload_kib_s": 4096,
                            "download_kib_s": 8192,
                        }
                    ],
                },
                timeout=5,
            ).status_code
            == 200
        )
        assert (
            requests.put(
                f"{base}/api/mesh/config/policy",
                json={"relay_mode": "default", "network_mode": "internet_mesh", "bwprobe_enabled": True},
                timeout=5,
            ).status_code
            == 200
        )
        assert requests.post(f"{base}/api/mesh/bwprobe/run", json={"duration_s": 1.0}, timeout=5).status_code == 200
    finally:
        srv.shutdown()
        srv.server_close()

    # Restart on same state_dir and confirm node_id + updated config + last_probe persisted
    srv2 = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=env["downloads_dir"],
        regions_root=tmp_path,
        cache_dir=env["cache_dir"],
        state_dir=env["node_state_dir"],
    )
    port2 = _start_server(srv2)
    try:
        h2 = requests.get(f"http://127.0.0.1:{port2}/api/mesh/health", timeout=5).json()
        assert h2["node_id"] == orig_node_id
        cfg2 = requests.get(f"http://127.0.0.1:{port2}/api/mesh/config", timeout=5).json()
        assert cfg2["rate_limits"]["global_upload_kib_s"] == 3072.0
        assert cfg2["quotas"]["daily_upload_limit_mib"] == 4096.0
        assert cfg2["schedules"]["timezone"] == "America/Los_Angeles"
        assert len(cfg2["schedules"]["windows"]) == 1
        assert cfg2["policy"]["relay_mode"] == "default"
        assert cfg2["policy"]["network_mode"] == "internet_mesh"
        assert cfg2["policy"]["bwprobe_enabled"] is True
        probe2 = requests.get(f"http://127.0.0.1:{port2}/api/mesh/bwprobe/status", timeout=5).json()
        assert probe2["last_probe"] is not None
    finally:
        srv2.shutdown()
        srv2.server_close()


# ---------------------------------------------------------------------------
# 2. terrazim-slicer Standalone Embedded Mode & Isolated State Cleanup
# ---------------------------------------------------------------------------


def test_terrazim_slicer_standalone_embedded_mode(tmp_path: Path) -> None:
    env = _create_synthetic_env(tmp_path)
    cfg = MissionServerConfig(
        tiles_dir=env["tiles_dir"],
        pois_geojson_path=env["pois_path"],
        viewer_dir=env["viewer_dir"],
        downloads_dir=env["downloads_dir"],
        cache_dir=env["cache_dir"],
        openmapzim_node_url=None,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    port = _start_server(srv)
    base = f"http://127.0.0.1:{port}"
    try:
        health = requests.get(f"{base}/api/mesh/health", timeout=5).json()
        assert health["status"] == "ok"
        assert health["service"] == "terrazim-slicer"
        assert health["node_connected"] is True

        inv = requests.get(f"{base}/api/mesh/inventory", timeout=5).json()
        root = inv["archives"][0]["blake3_root"]
        r_rng = requests.get(f"{base}/api/mesh/blobs/{root}/range?offset=0&length=256", timeout=5)
        assert r_rng.status_code == 206
        assert r_rng.content == env["zim_path"].read_bytes()[:256]

        # Build a slice and re-fetch from cache -> verify slicer_metrics & slice_zip transfers
        r_slice = requests.post(
            f"{base}/api/mission/slice",
            json={"bbox": EL_CAPITAN_BBOX, "mission_name": "Mesh Slice"},
            timeout=20,
        )
        assert r_slice.status_code == 200
        sha = r_slice.headers["X-TerraZIM-Sha256"]
        assert sha == hashlib.sha256(r_slice.content).hexdigest()
        with zipfile.ZipFile(io.BytesIO(r_slice.content), "r") as zf:
            assert "MANIFEST/manifest.xml" in zf.namelist()

        # Fetch from cache simulating a WAN client via X-Real-IP
        r_cache = requests.get(
            f"{base}/api/mission/cache/{sha}",
            headers={"X-Real-IP": "198.51.100.5"},
            timeout=5,
        )
        assert r_cache.status_code == 200

        summary = requests.get(f"{base}/api/mesh/summary", timeout=5).json()
        sm = summary["slicer_metrics"]
        assert sm["slices_built_total"] == 1
        assert sm["cache_hits_total"] == 1
        assert sm["cached_slices_count"] == 1
        assert sm["slicer_bytes_served"] >= len(r_slice.content) * 2

        transfers = requests.get(f"{base}/api/mesh/transfers", timeout=5).json()
        slice_txs = [t for t in transfers["recent"] if t["kind"] == "slice_zip"]
        assert len(slice_txs) == 2
        transports = {t["transport"] for t in slice_txs}
        assert transports == {"lan_mdns", "quic_direct"}
    finally:
        srv.shutdown()
        srv.server_close()

    # Verify isolated temp state_dir cleanup when cache_dir=None & mesh_state_dir=None
    isolated_srv = create_mission_server(
        "127.0.0.1",
        0,
        config=MissionServerConfig(tiles_dir=env["tiles_dir"], cache_dir=None, mesh_state_dir=None),
    )
    temp_state_path = isolated_srv.mesh_service.state_dir
    assert temp_state_path.exists()
    isolated_srv.server_close()
    assert not temp_state_path.exists()


# ---------------------------------------------------------------------------
# 3. Paired Proxy Mode (terrazim-slicer -> openmapzim-node) & Upstream Failure
# ---------------------------------------------------------------------------


def test_terrazim_slicer_paired_proxy_mode_and_degraded_upstream(tmp_path: Path) -> None:
    env = _create_synthetic_env(tmp_path)
    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=env["downloads_dir"],
        regions_root=tmp_path,
        cache_dir=env["cache_dir"],
        state_dir=env["node_state_dir"],
    )
    node_port = _start_server(node_srv)
    node_base = f"http://127.0.0.1:{node_port}"

    slicer_cfg = MissionServerConfig(
        tiles_dir=env["tiles_dir"],
        pois_geojson_path=env["pois_path"],
        viewer_dir=env["viewer_dir"],
        downloads_dir=env["downloads_dir"],
        cache_dir=env["cache_dir"],
        openmapzim_node_url=node_base,
    )
    slicer_srv = create_mission_server("127.0.0.1", 0, config=slicer_cfg)
    slicer_port = _start_server(slicer_srv)
    slicer_base = f"http://127.0.0.1:{slicer_port}"

    try:
        # Paired health & summary enrichment
        h_slicer = requests.get(f"{slicer_base}/api/mesh/health", timeout=5).json()
        h_node = requests.get(f"{node_base}/api/mesh/health", timeout=5).json()
        assert h_slicer["service"] == "terrazim-slicer"
        assert h_slicer["node_connected"] is True
        assert h_slicer["node_id"] == h_node["node_id"]

        inv = requests.get(f"{slicer_base}/api/mesh/inventory", timeout=5).json()
        root = inv["archives"][0]["blake3_root"]

        # Raw binary passthrough on /range through paired proxy + WAN spoofing rejection
        raw_zim = env["zim_path"].read_bytes()
        r_proxy_wan = requests.get(
            f"{slicer_base}/api/mesh/blobs/{root}/range?offset=128&length=1024",
            headers={"X-Real-IP": "203.0.113.88", "X-TerraZIM-Transport": "lan_mdns"},
            timeout=5,
        )
        assert r_proxy_wan.status_code == 206
        assert r_proxy_wan.headers["Content-Type"] == "application/octet-stream"
        assert r_proxy_wan.headers["X-TerraZIM-Blake3-Root"] == root
        assert r_proxy_wan.headers["X-TerraZIM-Chunk-Size"] == "1024"
        assert r_proxy_wan.headers["X-TerraZIM-Exempt-Lan"] == "false"
        assert r_proxy_wan.content == raw_zim[128:1152]

        # PUT propagates to upstream openmapzim-node; 409 propagates faithfully
        assert (
            requests.put(
                f"{slicer_base}/api/mesh/config/rate-limits",
                json={"global_upload_kib_s": 1536, "per_peer_upload_kib_s": 512},
                timeout=5,
            ).status_code
            == 200
        )
        assert (
            requests.put(
                f"{slicer_base}/api/mesh/config/policy",
                json={"bwprobe_enabled": True},
                timeout=5,
            ).status_code
            == 409
        )
        assert requests.get(f"{node_base}/api/mesh/config", timeout=5).json()["rate_limits"]["global_upload_kib_s"] == 1536.0

        # Slice & cache hit record slice_zip transfers on upstream node
        r_slice = requests.post(
            f"{slicer_base}/api/mission/slice",
            json={"bbox": EL_CAPITAN_BBOX, "mission_name": "Paired Slice"},
            timeout=20,
        )
        assert r_slice.status_code == 200
        sha = r_slice.headers["X-TerraZIM-Sha256"]
        assert requests.get(
            f"{slicer_base}/api/mission/cache/{sha}",
            headers={"X-Real-IP": "198.51.100.77"},
            timeout=5,
        ).status_code == 200

        slicer_summary = requests.get(f"{slicer_base}/api/mesh/summary", timeout=5).json()
        assert slicer_summary["slicer_metrics"]["slices_built_total"] == 1
        assert slicer_summary["slicer_metrics"]["cache_hits_total"] == 1

        node_transfers = requests.get(f"{node_base}/api/mesh/transfers", timeout=5).json()
        assert any(t["kind"] == "slice_zip" and t["transport"] == "quic_direct" for t in node_transfers["recent"])

        # Stop upstream openmapzim-node -> degraded health (200) & 502 UPSTREAM_NODE_UNREACHABLE
        node_srv.shutdown()
        node_srv.server_close()

        r_deg = requests.get(f"{slicer_base}/api/mesh/health", timeout=5)
        assert r_deg.status_code == 200
        deg = r_deg.json()
        assert deg["status"] == "degraded"
        assert deg["node_connected"] is False

        r_502 = requests.get(f"{slicer_base}/api/mesh/summary", timeout=5)
        assert r_502.status_code == 502
        assert r_502.json()["code"] == "UPSTREAM_NODE_UNREACHABLE"
    finally:
        slicer_srv.shutdown()
        slicer_srv.server_close()
        try:
            node_srv.shutdown()
            node_srv.server_close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 4. Deployment Configs (docker-compose, nginx.conf, Dockerfiles) & CLI
# ---------------------------------------------------------------------------


def test_deploy_seeder_node_configs_and_cli() -> None:
    compose_path = DEPLOY_DIR / "docker-compose.yml"
    nginx_path = DEPLOY_DIR / "nginx.conf"
    df_node = DEPLOY_DIR / "Dockerfile.openmapzim"
    df_slicer = DEPLOY_DIR / "Dockerfile.slicer"
    for p in (compose_path, nginx_path, df_node, df_slicer):
        assert p.is_file(), f"Missing deploy artifact: {p}"

    if shutil.which("docker"):
        res_quiet = subprocess.run(
            ["docker", "compose", "-f", str(compose_path), "config", "--quiet"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_quiet.returncode == 0, res_quiet.stderr

        res_json = subprocess.run(
            ["docker", "compose", "-f", str(compose_path), "config", "--format", "json"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_json.returncode == 0, res_json.stderr
        parsed = json.loads(res_json.stdout)
        services = parsed["services"]
        assert {"terrazim-web", "openmapzim-node", "terrazim-slicer", "terrazim-kiwix"}.issubset(services)
        assert any(p.get("published") in (8093, "8093") for p in services["openmapzim-node"].get("ports", []))
        assert services["terrazim-slicer"]["environment"]["OPENMAPZIM_NODE_URL"] == "http://openmapzim-node:8093"
        assert parsed.get("volumes") in (None, {})

    compose_text = compose_path.read_text(encoding="utf-8")
    assert "openmapzim-node" in compose_text
    assert "8093:8093" in compose_text
    assert "./mesh-state:/srv/mesh-state" in compose_text
    assert "OPENMAPZIM_NODE_URL: \"http://openmapzim-node:8093\"" in compose_text

    nginx_text = nginx_path.read_text(encoding="utf-8")
    for snippet in (
        "location = /mesh",
        "return 301 /mesh/;",
        "location /mesh/",
        "location /api/mesh/",
        "location /api/node/",
        "location /api/",
        "X-Real-IP $remote_addr",
        "http://openmapzim-node:8093/api/mesh/",
        "http://terrazim-slicer:8092",
    ):
        assert snippet in nginx_text, f"Missing nginx.conf directive: {snippet}"

    assert "terrazim.mesh.node" in df_node.read_text(encoding="utf-8")
    assert "terrazim.mission.server" in df_slicer.read_text(encoding="utf-8")

    runner = CliRunner()
    res_node = runner.invoke(cli_main, ["openmapzim-node", "--help"])
    assert res_node.exit_code == 0
    assert "--relay-mode" in res_node.output
    assert "--network-mode" in res_node.output

    res_slicer = runner.invoke(cli_main, ["serve-mission-api", "--help"])
    assert res_slicer.exit_code == 0
    assert "--openmapzim-node-url" in res_slicer.output
    assert "--mesh-state-dir" in res_slicer.output


# ---------------------------------------------------------------------------
# 5. R1 Docs & MVP Backlog Cutline Integration
# ---------------------------------------------------------------------------


def test_r1_docs_and_backlog_integration() -> None:
    for fname in ("MESH_API_PLAN.md", "MESH_API_SPEC.md", "MESH_VALIDATION_SPEC.md"):
        doc = DOCS_DIR / fname
        assert doc.is_file(), f"Missing doc: {doc}"
        assert len(doc.read_text(encoding="utf-8")) > 500

    backlog_path = DOCS_DIR / "BACKLOG.md"
    if backlog_path.is_file():
        backlog = backlog_path.read_text(encoding="utf-8")
        for token in ("W5 — MVP", "W1 — MVP", "W4 — MVP", "Post-MVP (`v1.2`)"):
            assert token in backlog, f"Missing in BACKLOG.md: {token}"

    prd = (DOCS_DIR / "PRD.md").read_text(encoding="utf-8")
    for token in (
        "FR-17",
        "FR-18",
        "NFR-07",
        "test_mesh_blake3_and_policy.py",
        "test_mesh_api_and_deploy.py",
        "test_mesh_dashboard_e2e.py",
    ):
        assert token in prd, f"Missing in PRD.md: {token}"

    spec = (DOCS_DIR / "SPEC.md").read_text(encoding="utf-8")
    for token in (
        "## 13.",
        "MESH_API_SPEC.md",
        "test_mesh_blake3_and_policy.py",
        "test_mesh_api_and_deploy.py",
        "test_mesh_dashboard_e2e.py",
    ):
        assert token in spec, f"Missing in SPEC.md: {token}"
