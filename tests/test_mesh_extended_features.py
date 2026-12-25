"""Track 3 Mesh & Security extended E2E verification tests (T11, T12, T13, T14, T16, T17, T18, T20)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import socket
import subprocess
import threading
import time

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
import pytest
import requests

from terrazim.mesh import create_mesh_server
from terrazim.mesh.sidecar_bridge import SidecarClient

ROOT = Path(__file__).resolve().parents[1]
RUST_DIR = ROOT / "rust" / "openmapzim-iroh"
RUST_SIDECAR_BIN = RUST_DIR / "target" / "debug" / "openmapzim-iroh"

_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_IPV6_RE = re.compile(r"(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def sidecar_bin() -> Path:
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


def _make_zim(dest_path: Path, name: str, size_bytes: int) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = bytes((i * 31 + 7) % 251 for i in range(size_bytes))
    with Creator(dest_path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", name)
        creator.add_metadata("Title", f"Fixture {name}")
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>fixture</body></html>"))
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", payload))


def _spawn_sidecar(
    bin_path: Path,
    state_dir: Path,
    downloads_dir: Path,
    *,
    site_name: str,
    relay_mode: str = "disabled",
    network_mode: str = "lan_mdns",
    custom_relay_url: str | None = None,
    custom_alpn: str | None = None,
) -> tuple[subprocess.Popen[str], str, SidecarClient]:
    port = _free_port()
    cmd = [
        str(bin_path),
        "--listen",
        f"127.0.0.1:{port}",
        "--state-dir",
        str(state_dir),
        "--downloads-dir",
        str(downloads_dir),
        "--relay-mode",
        relay_mode,
        "--network-mode",
        network_mode,
        "--site-name",
        site_name,
        "--auth-disabled",
    ]
    if custom_relay_url:
        cmd.extend(["--custom-relay-url", custom_relay_url])
    if custom_alpn:
        cmd.extend(["--custom-alpn", custom_alpn])
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base_url = f"http://127.0.0.1:{port}"
    client = SidecarClient(base_url=base_url)
    for _ in range(50):
        if proc.poll() is not None:
            out, _ = proc.communicate(timeout=2)
            pytest.fail(f"sidecar exited early ({proc.returncode}): {out}")
        if client.get_health() is not None:
            return proc, base_url, client
        time.sleep(0.1)
    proc.terminate()
    pytest.fail("sidecar failed to become healthy")


def _start_node(
    tmp_path: Path,
    name: str,
    downloads_dir: Path,
    sidecar_url: str | None,
    *,
    relay_mode: str = "disabled",
    network_mode: str = "lan_mdns",
):
    srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads_dir,
        state_dir=tmp_path / f"py-state-{name}",
        relay_mode=relay_mode,
        network_mode=network_mode,
    )
    if sidecar_url:
        srv.mesh_service.sidecar = SidecarClient(base_url=sidecar_url)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _wait_for_job(node_url: str, job_id: str, timeout_s: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        jobs = requests.get(f"{node_url}/api/mesh/sync/jobs", timeout=2.0).json().get("jobs", [])
        for j in jobs:
            if j.get("job_id") == job_id and j.get("status") != "running":
                return j
        time.sleep(0.1)
    pytest.fail(f"job {job_id} did not finish within {timeout_s}s")


def test_t11_zero_ip_bootstrap_catalog_and_ticket_import_with_gossip(
    tmp_path: Path,
    sidecar_bin: Path,
) -> None:
    """T11: Zero-IP GET /api/mesh/bootstrap + POST /api/mesh/bootstrap/import + iroh-gossip discovery."""
    seed_dl = tmp_path / "seed_dl"
    cli_cat_dl = tmp_path / "cli_cat_dl"
    cli_tkt_dl = tmp_path / "cli_tkt_dl"
    for d in (seed_dl, cli_cat_dl, cli_tkt_dl):
        d.mkdir(parents=True, exist_ok=True)

    zim_file = seed_dl / "terrazim_t11_bootstrap.zim"
    _make_zim(zim_file, "terrazim_t11_bootstrap", 256 * 1024)

    p_seed, sc_seed, _ = _spawn_sidecar(sidecar_bin, tmp_path / "sc-seed", seed_dl, site_name="seed-boot")
    p_cat, sc_cat, _ = _spawn_sidecar(sidecar_bin, tmp_path / "sc-cat", cli_cat_dl, site_name="cli-cat")
    p_tkt, sc_tkt, _ = _spawn_sidecar(sidecar_bin, tmp_path / "sc-tkt", cli_tkt_dl, site_name="cli-tkt")

    n_seed, url_seed = _start_node(tmp_path, "seed", seed_dl, sc_seed)
    n_cat, url_cat = _start_node(tmp_path, "cat", cli_cat_dl, sc_cat)
    n_tkt, url_tkt = _start_node(tmp_path, "tkt", cli_tkt_dl, sc_tkt)
    n_py_only, url_py_only = _start_node(tmp_path, "pyonly", seed_dl, None)

    try:
        # 1. Zero-IP check on GET /api/mesh/bootstrap (both sidecar-backed and Python fallback)
        for u in (url_seed, url_py_only):
            boot = requests.get(f"{u}/api/mesh/bootstrap", timeout=5.0).json()
            assert boot["schema"] == "openmapzim.bootstrap.v1"
            peers_blob = json.dumps(boot["bootstrap_peers"])
            assert _IPV4_RE.findall(peers_blob) == [], f"IPv4 literal leaked in bootstrap_peers: {peers_blob}"
            assert _IPV6_RE.findall(peers_blob) == [], f"IPv6 literal leaked in bootstrap_peers: {peers_blob}"
            assert len(boot["tickets"]) >= 1
            for t in boot["tickets"]:
                assert t.startswith(("nosignalmesh://blob/", "openmapzim://blob/"))
                assert _IPV4_RE.findall(t) == [], f"IPv4 literal leaked in ticket: {t}"

        boot = requests.get(f"{url_seed}/api/mesh/bootstrap", timeout=5.0).json()
        assert boot["signature_alg"] == "ed25519"
        ticket = boot["tickets"][0]

        # 2. Tampered catalog signature must be rejected (422 INVALID_BOOTSTRAP_SIGNATURE)
        tampered = dict(boot)
        tampered["site_name"] = "tampered-site"
        r_bad = requests.post(f"{url_cat}/api/mesh/bootstrap/import", json={"catalog": tampered}, timeout=5.0)
        assert r_bad.status_code == 422
        assert r_bad.json()["code"] == "INVALID_BOOTSTRAP_SIGNATURE"

        # 3. Import via catalog_url (fetches zero-IP signed catalog, verifies Ed25519, runs gossip discovery + pull)
        r_cat = requests.post(
            f"{url_cat}/api/mesh/bootstrap/import",
            json={"catalog_url": f"{url_seed}/api/mesh/bootstrap"},
            timeout=5.0,
        )
        assert r_cat.status_code == 202, r_cat.text
        assert r_cat.json()["verified_catalog"] is True
        done_cat = _wait_for_job(url_cat, r_cat.json()["job"]["job_id"])
        assert done_cat["status"] == "completed", done_cat
        assert done_cat["verified"] is True
        assert (cli_cat_dl / "terrazim_t11_bootstrap.zim").read_bytes() == zim_file.read_bytes()

        # 4. Register peer identity and dial strictly via zero-IP openmapzim:// ticket string
        seed_addr = requests.get(f"{url_seed}/api/mesh/addr", timeout=5.0).json()["endpoint_addr"]
        r_reg = requests.post(f"{url_tkt}/api/mesh/peers/register", json={"endpoint_addr": seed_addr}, timeout=5.0)
        assert r_reg.status_code == 200
        r_tkt = requests.post(f"{url_tkt}/api/mesh/bootstrap/import", json={"ticket": ticket}, timeout=5.0)
        assert r_tkt.status_code == 202, r_tkt.text
        assert r_tkt.json()["zero_ip_dial"] is True
        done_tkt = _wait_for_job(url_tkt, r_tkt.json()["job"]["job_id"])
        assert done_tkt["status"] == "completed", done_tkt
        assert (cli_tkt_dl / "terrazim_t11_bootstrap.zim").read_bytes() == zim_file.read_bytes()
    finally:
        for srv in (n_seed, n_cat, n_tkt, n_py_only):
            srv.shutdown()
            srv.server_close()
        for proc in (p_seed, p_cat, p_tkt):
            proc.terminate()
            proc.wait(timeout=3)


def test_t12_lan_mdns_exempt_bypasses_wan_cap_while_wan_throttled(
    tmp_path: Path,
    sidecar_bin: Path,
) -> None:
    """T12: Mixed LAN (192.168.1.50 / loopback with lan_mdns_exempt=true) bypasses 128 KiB/s WAN cap & increments wan_exempt_lan_bytes."""
    seed_dl = tmp_path / "seed_dl"
    lan_dl = tmp_path / "lan_dl"
    wan_dl = tmp_path / "wan_dl"
    for d in (seed_dl, lan_dl, wan_dl):
        d.mkdir(parents=True, exist_ok=True)

    zim_file = seed_dl / "terrazim_t12_fixture.zim"
    _make_zim(zim_file, "terrazim_t12_fixture", 256 * 1024)

    p_seed, sc_seed, _ = _spawn_sidecar(sidecar_bin, tmp_path / "sc-seed", seed_dl, site_name="t12-seed")
    p_lan, sc_lan, _ = _spawn_sidecar(
        sidecar_bin, tmp_path / "sc-lan", lan_dl, site_name="t12-lan", network_mode="lan_mdns"
    )
    p_wan, sc_wan, _ = _spawn_sidecar(
        sidecar_bin, tmp_path / "sc-wan", wan_dl, site_name="t12-wan", network_mode="internet_mesh"
    )

    n_seed, url_seed = _start_node(tmp_path, "seed", seed_dl, sc_seed)
    n_lan, url_lan = _start_node(tmp_path, "lan", lan_dl, sc_lan, network_mode="lan_mdns")
    n_wan, url_wan = _start_node(tmp_path, "wan", wan_dl, sc_wan, network_mode="internet_mesh")

    try:
        # Apply identical 128 KiB/s download cap to both LAN-exempt and WAN-enforced nodes.
        for u, exempt in ((url_lan, True), (url_wan, False)):
            r_pol = requests.put(
                f"{u}/api/mesh/config/policy",
                json={"network_mode": "lan_mdns" if exempt else "internet_mesh", "lan_mdns_exempt": exempt},
                timeout=5.0,
            )
            assert r_pol.status_code == 200
            r_rl = requests.put(
                f"{u}/api/mesh/config/rate-limits",
                json={"global_download_kib_s": 128, "per_peer_download_kib_s": 128, "ledbat_enabled": False},
                timeout=5.0,
            )
            assert r_rl.status_code == 200

        seed_addr = requests.get(f"{url_seed}/api/mesh/addr", timeout=5.0).json()
        blob = seed_addr["seeded_blobs"][0]

        t0 = time.monotonic()
        r_pull_lan = requests.post(
            f"{url_lan}/api/mesh/sync/pull",
            json={
                "blake3_root": blob["blake3_root"],
                "size_bytes": blob["size_bytes"],
                "filename": blob["filename"],
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 65536,
            },
            timeout=5.0,
        )
        assert r_pull_lan.status_code == 202
        done_lan = _wait_for_job(url_lan, r_pull_lan.json()["job"]["job_id"])
        lan_elapsed = time.monotonic() - t0
        assert done_lan["status"] == "completed"
        lan_stats = requests.get(f"{url_lan}/api/mesh/stats", timeout=5.0).json()
        assert lan_stats["data_shared"]["wan_exempt_lan_bytes"] >= blob["size_bytes"]
        assert lan_elapsed < 0.8

        t1 = time.monotonic()
        r_pull_wan = requests.post(
            f"{url_wan}/api/mesh/sync/pull",
            json={
                "blake3_root": blob["blake3_root"],
                "size_bytes": blob["size_bytes"],
                "filename": blob["filename"],
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 65536,
            },
            timeout=5.0,
        )
        assert r_pull_wan.status_code == 202
        done_wan = _wait_for_job(url_wan, r_pull_wan.json()["job"]["job_id"])
        wan_elapsed = time.monotonic() - t1
        assert done_wan["status"] == "completed"
        wan_stats = requests.get(f"{url_wan}/api/mesh/stats", timeout=5.0).json()
        assert wan_stats["data_shared"]["wan_exempt_lan_bytes"] == 0
        assert wan_elapsed >= 0.7, f"WAN node must be throttled at 128 KiB/s, took {wan_elapsed:.3f}s"

        # Mixed LAN (192.168.1.50) vs WAN (198.51.100.10) on the SAME node HTTP range endpoint
        assert requests.put(
            f"{url_seed}/api/mesh/config/policy",
            json={"network_mode": "lan_mdns", "lan_mdns_exempt": True},
            timeout=5.0,
        ).status_code == 200
        assert requests.put(
            f"{url_seed}/api/mesh/config/quotas",
            json={"daily_upload_limit_mib": 1, "reset_daily_counters": True},
            timeout=5.0,
        ).status_code == 200

        inv = requests.get(f"{url_seed}/api/mesh/inventory?refresh=1", timeout=5.0).json()
        b3 = inv["archives"][0]["blake3_root"]
        # LAN peer 192.168.1.50 bypasses 1 MiB WAN cap across multiple range fetches
        for _ in range(5):
            r_lan_http = requests.get(
                f"{url_seed}/api/mesh/blobs/{b3}/range?offset=0&length=262144",
                headers={"X-Real-IP": "192.168.1.50", "X-TerraZIM-Transport": "lan_mdns"},
                timeout=5.0,
            )
            assert r_lan_http.status_code == 206
            assert r_lan_http.headers.get("X-TerraZIM-Exempt-Lan") == "true"

        # WAN peer 198.51.100.10 cannot spoof X-TerraZIM-Transport: lan_mdns and exhausts 1 MiB WAN quota -> 429
        statuses = []
        for _ in range(6):
            r_wan_http = requests.get(
                f"{url_seed}/api/mesh/blobs/{b3}/range?offset=0&length=262144",
                headers={"X-Real-IP": "198.51.100.10", "X-TerraZIM-Transport": "lan_mdns"},
                timeout=5.0,
            )
            statuses.append(r_wan_http.status_code)
        assert 429 in statuses, f"Expected WAN peer to hit 429 quota, got {statuses}"
    finally:
        for srv in (n_seed, n_lan, n_wan):
            srv.shutdown()
            srv.server_close()
        for proc in (p_seed, p_lan, p_wan):
            proc.terminate()
            proc.wait(timeout=3)


def test_t13_priority_p0_p1_preempts_p2_under_throttled_contention(
    tmp_path: Path,
    sidecar_bin: Path,
) -> None:
    """T13: P0/P1 priority queue preempts P2 background backlog under real 64 KiB/s throttled contention."""
    seed_dl = tmp_path / "seed_dl"
    cli_dl = tmp_path / "cli_dl"
    seed_dl.mkdir(parents=True, exist_ok=True)
    cli_dl.mkdir(parents=True, exist_ok=True)

    _make_zim(seed_dl / "p2_backlog.zim", "p2_backlog", 256 * 1024)
    _make_zim(seed_dl / "p1_interactive.zim", "p1_interactive", 32 * 1024)
    _make_zim(seed_dl / "p0_alert.zim", "p0_alert", 16 * 1024)

    p_seed, sc_seed, c_seed = _spawn_sidecar(
        sidecar_bin, tmp_path / "sc-seed", seed_dl, site_name="t13-seed", network_mode="internet_mesh"
    )
    p_cli, sc_cli, _ = _spawn_sidecar(
        sidecar_bin, tmp_path / "sc-cli", cli_dl, site_name="t13-cli", network_mode="internet_mesh"
    )
    n_seed, url_seed = _start_node(tmp_path, "seed", seed_dl, sc_seed, network_mode="internet_mesh")
    n_cli, url_cli = _start_node(tmp_path, "cli", cli_dl, sc_cli, network_mode="internet_mesh")

    try:
        assert requests.put(
            f"{url_seed}/api/mesh/config/policy",
            json={"network_mode": "internet_mesh", "lan_mdns_exempt": False},
            timeout=5.0,
        ).status_code == 200
        assert requests.put(
            f"{url_seed}/api/mesh/config/rate-limits",
            json={"global_upload_kib_s": 64, "per_peer_upload_kib_s": 64, "ledbat_enabled": False},
            timeout=5.0,
        ).status_code == 200

        seed_addr = requests.get(f"{url_seed}/api/mesh/addr", timeout=5.0).json()
        by_name = {b["filename"]: b for b in seed_addr["seeded_blobs"]}

        # Start P2 background pull first
        t_start = time.monotonic()
        r_p2 = requests.post(
            f"{url_cli}/api/mesh/sync/pull",
            json={
                "blake3_root": by_name["p2_backlog.zim"]["blake3_root"],
                "size_bytes": by_name["p2_backlog.zim"]["size_bytes"],
                "filename": "p2_backlog.zim",
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 262144,
                "priority": 2,
            },
            timeout=5.0,
        )
        assert r_p2.status_code == 202
        job_p2 = r_p2.json()["job"]["job_id"]

        time.sleep(0.08)

        r_p1 = requests.post(
            f"{url_cli}/api/mesh/sync/pull",
            json={
                "blake3_root": by_name["p1_interactive.zim"]["blake3_root"],
                "size_bytes": by_name["p1_interactive.zim"]["size_bytes"],
                "filename": "p1_interactive.zim",
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 65536,
                "priority": 1,
            },
            timeout=5.0,
        )
        assert r_p1.status_code == 202
        job_p1 = r_p1.json()["job"]["job_id"]

        r_p0 = requests.post(
            f"{url_cli}/api/mesh/sync/pull",
            json={
                "blake3_root": by_name["p0_alert.zim"]["blake3_root"],
                "size_bytes": by_name["p0_alert.zim"]["size_bytes"],
                "filename": "p0_alert.zim",
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 16384,
                "priority": 0,
            },
            timeout=5.0,
        )
        assert r_p0.status_code == 202
        job_p0 = r_p0.json()["job"]["job_id"]

        done_p0 = _wait_for_job(url_cli, job_p0, timeout_s=10.0)
        t_p0_done = time.monotonic() - t_start
        done_p1 = _wait_for_job(url_cli, job_p1, timeout_s=10.0)
        t_p1_done = time.monotonic() - t_start
        done_p2 = _wait_for_job(url_cli, job_p2, timeout_s=15.0)
        t_p2_done = time.monotonic() - t_start

        assert done_p0["status"] == "completed"
        assert done_p1["status"] == "completed"
        assert done_p2["status"] == "completed"
        assert t_p0_done < t_p2_done
        assert t_p1_done < t_p2_done

        metrics = c_seed.get_metrics()
        assert metrics is not None
        pstats = metrics["priority_stats"]
        assert pstats["p0_dispatched"] >= 1
        assert pstats["p1_dispatched"] >= 1
        assert pstats["p2_dispatched"] >= 1
        assert pstats["preemption_yields"] >= 1
    finally:
        n_seed.shutdown()
        n_seed.server_close()
        n_cli.shutdown()
        n_cli.server_close()
        p_seed.terminate()
        p_seed.wait(timeout=3)
        p_cli.terminate()
        p_cli.wait(timeout=3)


def test_t14_corrupted_16kib_chunk_rejection_and_peer_backoff_failover(
    tmp_path: Path,
    sidecar_bin: Path,
) -> None:
    """T14: Corrupted 16 KiB BAO chunk rejection, peer_backoff_scores < 1.0, and healthy 2nd seeder failover."""
    # 1. Verify exact cryptographic 1-byte flip in 16 KiB BAO chunk rejection + rogue backoff < 1.0 + 2nd seeder completion
    res = subprocess.run(
        ["cargo", "test", "--lib", "rogue_peer_corrupted_16kib_chunk_rejected_backoff_and_failover_to_healthy_seeder"],
        cwd=str(RUST_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Rust T14 rogue test failed:\n{res.stdout}\n{res.stderr}"

    # 2. Verify live sidecar /api/mesh/stats swarm.peer_backoff_scores < 1.0 and 2nd seeder failover over HTTP
    seed_dl = tmp_path / "seed_dl"
    cli_dl = tmp_path / "cli_dl"
    seed_dl.mkdir(parents=True, exist_ok=True)
    cli_dl.mkdir(parents=True, exist_ok=True)
    zim_file = seed_dl / "terrazim_t14_failover.zim"
    _make_zim(zim_file, "terrazim_t14_failover", 128 * 1024)

    p_seed, sc_seed, _ = _spawn_sidecar(sidecar_bin, tmp_path / "sc-seed", seed_dl, site_name="t14-seed")
    p_bad, sc_bad, _ = _spawn_sidecar(sidecar_bin, tmp_path / "sc-bad", tmp_path / "empty_dl", site_name="t14-bad")
    p_cli, sc_cli, _ = _spawn_sidecar(sidecar_bin, tmp_path / "sc-cli", cli_dl, site_name="t14-cli")

    n_seed, url_seed = _start_node(tmp_path, "seed", seed_dl, sc_seed)
    n_bad, url_bad = _start_node(tmp_path, "bad", tmp_path / "empty_dl", sc_bad)
    n_cli, url_cli = _start_node(tmp_path, "cli", cli_dl, sc_cli)

    try:
        seed_addr = requests.get(f"{url_seed}/api/mesh/addr", timeout=5.0).json()
        bad_addr = requests.get(f"{url_bad}/api/mesh/addr", timeout=5.0).json()
        blob = seed_addr["seeded_blobs"][0]

        # Set healthy seed as origin so non-origin bad peer is tried first, fails, gets backoff < 1.0,
        # and healthy 2nd seeder completes 100% verified pull.
        r_pull = requests.post(
            f"{url_cli}/api/mesh/sync/pull",
            json={
                "blake3_root": blob["blake3_root"],
                "size_bytes": blob["size_bytes"],
                "filename": blob["filename"],
                "origin_peer_id": seed_addr["endpoint_id"],
                "peers": [bad_addr["endpoint_addr"], seed_addr["endpoint_addr"]],
                "piece_size_bytes": 16384,
            },
            timeout=5.0,
        )
        assert r_pull.status_code == 202
        done = _wait_for_job(url_cli, r_pull.json()["job"]["job_id"])
        assert done["status"] == "completed", done
        assert done["verified"] is True
        assert (cli_dl / blob["filename"]).read_bytes() == zim_file.read_bytes()

        stats = requests.get(f"{url_cli}/api/mesh/stats", timeout=5.0).json()
        scores = stats["swarm"]["peer_backoff_scores"]
        bad_id = bad_addr["endpoint_addr"]["id"]
        assert bad_id in scores and scores[bad_id] < 1.0, f"Expected bad peer backoff < 1.0, got {scores}"
    finally:
        for srv in (n_seed, n_bad, n_cli):
            srv.shutdown()
            srv.server_close()
        for proc in (p_seed, p_bad, p_cli):
            proc.terminate()
            proc.wait(timeout=3)


def test_t16_client_download_rate_cap_daily_download_and_monthly_upload_quotas(
    tmp_path: Path,
    sidecar_bin: Path,
) -> None:
    """T16: Client-side global_download_kib_s, daily_download_limit_mib, and monthly_upload_limit_gib enforce pacing / 429."""
    seed_dl = tmp_path / "seed_dl"
    cli_dl = tmp_path / "cli_dl"
    seed_dl.mkdir(parents=True, exist_ok=True)
    cli_dl.mkdir(parents=True, exist_ok=True)

    _make_zim(seed_dl / "small_256k.zim", "small_256k", 256 * 1024)
    _make_zim(seed_dl / "medium_256k.zim", "medium_256k", 256 * 1024)
    _make_zim(seed_dl / "big_2m.zim", "big_2m", 2 * 1024 * 1024)

    # Pre-seed monthly_upload_bytes right near 1 GiB boundary on a second seed server to test monthly_upload_limit_gib=1
    m_seed_state = tmp_path / "sc-mseed"
    m_seed_state.mkdir(parents=True, exist_ok=True)
    month_key = datetime.now(timezone.utc).strftime("%Y-%m")
    day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    (m_seed_state / "mesh_state.json").write_text(
        json.dumps(
            {
                "quota_usage": {
                    "daily_window_start": day_key,
                    "monthly_window_start": month_key,
                    "daily_upload_bytes": 0,
                    "daily_download_bytes": 0,
                    "monthly_upload_bytes": (1024 * 1024 * 1024) - 4096,
                    "monthly_download_bytes": 0,
                }
            }
        ),
        encoding="utf-8",
    )

    p_seed, sc_seed, _ = _spawn_sidecar(
        sidecar_bin, tmp_path / "sc-seed", seed_dl, site_name="t16-seed", network_mode="internet_mesh"
    )
    p_mseed, sc_mseed, _ = _spawn_sidecar(
        sidecar_bin, m_seed_state, seed_dl, site_name="t16-mseed", network_mode="internet_mesh"
    )
    p_cli, sc_cli, _ = _spawn_sidecar(
        sidecar_bin, tmp_path / "sc-cli", cli_dl, site_name="t16-cli", network_mode="internet_mesh"
    )

    n_seed, url_seed = _start_node(tmp_path, "seed", seed_dl, sc_seed, network_mode="internet_mesh")
    n_mseed, url_mseed = _start_node(tmp_path, "mseed", seed_dl, sc_mseed, network_mode="internet_mesh")
    n_cli, url_cli = _start_node(tmp_path, "cli", cli_dl, sc_cli, network_mode="internet_mesh")

    try:
        seed_addr = requests.get(f"{url_seed}/api/mesh/addr", timeout=5.0).json()
        mseed_addr = requests.get(f"{url_mseed}/api/mesh/addr", timeout=5.0).json()
        by_name = {b["filename"]: b for b in seed_addr["seeded_blobs"]}

        # 1. Client-side global_download_kib_s = 128 KiB/s -> 256 KiB pull paced >= 0.7s
        assert requests.put(
            f"{url_cli}/api/mesh/config/policy",
            json={"network_mode": "internet_mesh", "lan_mdns_exempt": False},
            timeout=5.0,
        ).status_code == 200
        assert requests.put(
            f"{url_cli}/api/mesh/config/rate-limits",
            json={"global_download_kib_s": 128, "per_peer_download_kib_s": 128, "ledbat_enabled": False},
            timeout=5.0,
        ).status_code == 200

        t0 = time.monotonic()
        r1 = requests.post(
            f"{url_cli}/api/mesh/sync/pull",
            json={
                "blake3_root": by_name["small_256k.zim"]["blake3_root"],
                "size_bytes": by_name["small_256k.zim"]["size_bytes"],
                "filename": "small_256k.zim",
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 65536,
            },
            timeout=5.0,
        )
        assert r1.status_code == 202
        done1 = _wait_for_job(url_cli, r1.json()["job"]["job_id"])
        assert done1["status"] == "completed"
        assert time.monotonic() - t0 >= 0.7

        # 2. Client-side daily_download_limit_mib = 1 MiB -> 2 MiB pull hits 429 QUOTA_EXHAUSTED
        assert requests.put(
            f"{url_cli}/api/mesh/config/rate-limits",
            json={"global_download_kib_s": 0, "per_peer_download_kib_s": 0},
            timeout=5.0,
        ).status_code == 200
        assert requests.put(
            f"{url_cli}/api/mesh/config/quotas",
            json={"daily_download_limit_mib": 1, "reset_daily_counters": True},
            timeout=5.0,
        ).status_code == 200

        r2 = requests.post(
            f"{url_cli}/api/mesh/sync/pull",
            json={
                "blake3_root": by_name["big_2m.zim"]["blake3_root"],
                "size_bytes": by_name["big_2m.zim"]["size_bytes"],
                "filename": "big_2m.zim",
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 524288,
            },
            timeout=5.0,
        )
        assert r2.status_code == 202
        done2 = _wait_for_job(url_cli, r2.json()["job"]["job_id"])
        assert done2["status"] == "quota_exhausted", done2
        assert done2["error_code"] == "QUOTA_EXHAUSTED"

        # 3. Server-side monthly_upload_limit_gib = 1 GiB (with pre-seeded monthly_upload_bytes near 1 GiB) -> 429
        assert requests.put(
            f"{url_cli}/api/mesh/config/quotas",
            json={"daily_download_limit_mib": 0, "reset_daily_counters": True},
            timeout=5.0,
        ).status_code == 200
        assert requests.put(
            f"{url_mseed}/api/mesh/config/policy",
            json={"network_mode": "internet_mesh", "lan_mdns_exempt": False},
            timeout=5.0,
        ).status_code == 200
        assert requests.put(
            f"{url_mseed}/api/mesh/config/quotas",
            json={"daily_upload_limit_mib": 0, "monthly_upload_limit_gib": 1},
            timeout=5.0,
        ).status_code == 200

        mseed_by_name = {b["filename"]: b for b in mseed_addr["seeded_blobs"]}
        r3 = requests.post(
            f"{url_cli}/api/mesh/sync/pull",
            json={
                "blake3_root": mseed_by_name["medium_256k.zim"]["blake3_root"],
                "size_bytes": mseed_by_name["medium_256k.zim"]["size_bytes"],
                "filename": "medium_from_mseed.zim",
                "peers": [mseed_addr["endpoint_addr"]],
                "piece_size_bytes": 65536,
            },
            timeout=5.0,
        )
        assert r3.status_code == 202
        done3 = _wait_for_job(url_cli, r3.json()["job"]["job_id"])
        assert done3["status"] == "quota_exhausted", done3
        assert done3["error_code"] == "QUOTA_EXHAUSTED"

        # 4. Also verify Python PolicyEngine monthly_upload_limit_gib (0.001 GiB) returns 429 on /api/mesh/blobs/<root>/range
        assert requests.put(
            f"{url_mseed}/api/mesh/config/quotas",
            json={"daily_upload_limit_mib": 0, "monthly_upload_limit_gib": 0.001, "reset_monthly_counters": True},
            timeout=5.0,
        ).status_code == 200
        inv = requests.get(f"{url_mseed}/api/mesh/inventory?refresh=1", timeout=5.0).json()
        b3_big = next(a["blake3_root"] for a in inv["archives"] if a["filename"] == "big_2m.zim")
        r_py_first = requests.get(
            f"{url_mseed}/api/mesh/blobs/{b3_big}/range?offset=0&length=1572864",
            headers={"X-Real-IP": "198.51.100.20"},
            timeout=5.0,
        )
        assert r_py_first.status_code == 206
        r_py_429 = requests.get(
            f"{url_mseed}/api/mesh/blobs/{b3_big}/range?offset=0&length=1572864",
            headers={"X-Real-IP": "198.51.100.20"},
            timeout=5.0,
        )
        assert r_py_429.status_code == 429
    finally:
        for srv in (n_seed, n_mseed, n_cli):
            srv.shutdown()
            srv.server_close()
        for proc in (p_seed, p_mseed, p_cli):
            proc.terminate()
            proc.wait(timeout=3)


def test_t20_custom_relay_custom_alpn_and_relay_dmz_bundle(
    tmp_path: Path,
    sidecar_bin: Path,
) -> None:
    """T20: Custom relay URL + matching/mismatched Custom ALPN handshake + generic deploy/relay-dmz bundle check."""
    seed_dl = tmp_path / "seed_dl"
    match_dl = tmp_path / "match_dl"
    mismatch_dl = tmp_path / "mismatch_dl"
    for d in (seed_dl, match_dl, mismatch_dl):
        d.mkdir(parents=True, exist_ok=True)

    zim_file = seed_dl / "terrazim_t20_alpn.zim"
    _make_zim(zim_file, "terrazim_t20_alpn", 64 * 1024)

    custom_relay = "https://relay.example.org:3340"
    alpn_alpha = "/openmapzim/t20-alpha/1"
    alpn_beta = "/openmapzim/t20-beta/1"

    p_seed, sc_seed, _ = _spawn_sidecar(
        sidecar_bin,
        tmp_path / "sc-seed",
        seed_dl,
        site_name="t20-seed",
        custom_relay_url=custom_relay,
        custom_alpn=alpn_alpha,
    )
    p_match, sc_match, _ = _spawn_sidecar(
        sidecar_bin,
        tmp_path / "sc-match",
        match_dl,
        site_name="t20-match",
        custom_relay_url=custom_relay,
        custom_alpn=alpn_alpha,
    )
    p_mismatch, sc_mismatch, _ = _spawn_sidecar(
        sidecar_bin,
        tmp_path / "sc-mismatch",
        mismatch_dl,
        site_name="t20-mismatch",
        custom_relay_url=custom_relay,
        custom_alpn=alpn_beta,
    )

    n_seed, url_seed = _start_node(tmp_path, "seed", seed_dl, sc_seed)
    n_match, url_match = _start_node(tmp_path, "match", match_dl, sc_match)
    n_mismatch, url_mismatch = _start_node(tmp_path, "mismatch", mismatch_dl, sc_mismatch)

    try:
        seed_addr = requests.get(f"{url_seed}/api/mesh/addr", timeout=5.0).json()
        assert seed_addr["custom_relay_url"] == custom_relay
        assert seed_addr["custom_alpn"] == alpn_alpha
        blob = seed_addr["seeded_blobs"][0]

        # Matching ALPN succeeds cleanly
        r_ok = requests.post(
            f"{url_match}/api/mesh/sync/pull",
            json={
                "blake3_root": blob["blake3_root"],
                "size_bytes": blob["size_bytes"],
                "filename": blob["filename"],
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 16384,
            },
            timeout=5.0,
        )
        assert r_ok.status_code == 202
        done_ok = _wait_for_job(url_match, r_ok.json()["job"]["job_id"])
        assert done_ok["status"] == "completed", done_ok
        assert (match_dl / blob["filename"]).read_bytes() == zim_file.read_bytes()

        # Mismatched ALPN fails cleanly
        r_fail = requests.post(
            f"{url_mismatch}/api/mesh/sync/pull",
            json={
                "blake3_root": blob["blake3_root"],
                "size_bytes": blob["size_bytes"],
                "filename": blob["filename"],
                "peers": [seed_addr["endpoint_addr"]],
                "piece_size_bytes": 16384,
            },
            timeout=5.0,
        )
        assert r_fail.status_code == 202
        done_fail = _wait_for_job(url_mismatch, r_fail.json()["job"]["job_id"])
        assert done_fail["status"] == "failed", done_fail

        # Verify generic deploy/relay-dmz/ bundle exists and documents required architecture
        dmz_dir = ROOT / "deploy" / "relay-dmz"
        compose_txt = (dmz_dir / "docker-compose.yml").read_text(encoding="utf-8")
        caddy_txt = (dmz_dir / "Caddyfile.example").read_text(encoding="utf-8")
        readme_txt = (dmz_dir / "README.md").read_text(encoding="utf-8")
        assert "3340" in compose_txt and "7842" in compose_txt
        assert "3340" in caddy_txt and "relay.example.org" in caddy_txt
        assert "RFC1918" in readme_txt and "3340" in readme_txt and "7842" in readme_txt
        assert "scale-to-zero" in readme_txt and "30" in readme_txt and "50" in readme_txt
    finally:
        for srv in (n_seed, n_match, n_mismatch):
            srv.shutdown()
            srv.server_close()
        for proc in (p_seed, p_match, p_mismatch):
            proc.terminate()
            proc.wait(timeout=3)
