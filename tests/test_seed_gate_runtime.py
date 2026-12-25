"""Runtime, staging-hardlink, Compose profile, HTTP API, and Playwright E2E tests for R2 Seed-Gate."""

from __future__ import annotations

from datetime import datetime, timezone
import http.server
import json
import mimetypes
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import threading
import time
from urllib.parse import urlparse
import uuid

from playwright.sync_api import Page, Route, sync_playwright
import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = REPO_ROOT / "site"
SYNC_SCRIPT_PATH = REPO_ROOT / "scripts" / "sync_drive_to_nas_and_r2.sh"
COMPOSE_PATH = REPO_ROOT / "deploy" / "replica-node" / "docker-compose.yml"
DEFAULT_NODE_BIN = Path(
    os.environ.get(
        "NOSIGNALMESH_NODE_BIN",
        str(REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "debug" / "nosignalmesh-node"),
    )
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _sign_ed25519_lease_request(
    *,
    filename: str,
    blake3_root: str,
    network_mode: str = "internet_mesh",
    relay_mode: str = "default",
    nonce: str | None = None,
    timestamp_utc: str | None = None,
    relay_url: str = "https://relay.example.org",
) -> dict:
    """Generates a fresh Ed25519 identity and signs a canonical Seed-Gate lease payload via Node.js stdlib."""
    payload = {
        "timestamp_utc": timestamp_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "nonce": nonce or uuid.uuid4().hex,
        "network_mode": network_mode,
        "relay_mode": relay_mode,
        "requested_filename": filename,
        "requested_blake3_root": blake3_root,
        "relay_url": relay_url,
    }
    js = r"""
const crypto = require('crypto');
const input = JSON.parse(process.argv[1]);
const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519');
const pubHex = publicKey.export({ type: 'spki', format: 'der' }).subarray(-32).toString('hex');
input.endpoint_id = pubHex;
const sorted = {};
for (const k of Object.keys(input).sort()) sorted[k] = input[k];
const canonical = Buffer.from(JSON.stringify(sorted));
const sigHex = crypto.sign(null, canonical, privateKey).toString('hex');
sorted.signature_alg = 'ed25519';
sorted.signature = sigHex;
process.stdout.write(JSON.stringify(sorted));
"""
    res = subprocess.run(
        ["node", "-e", js, json.dumps(payload)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return json.loads(res.stdout)


def test_sync_script_real_local_hardlink_pairing_and_unpaired_skip(tmp_path: Path) -> None:
    staging_dir = tmp_path / "_drive_staging" / "2026-12"
    alpha_dir = staging_dir / "alpha"
    orphan_dir = staging_dir / "orphan"
    empty_dir = staging_dir / "empty"
    downloads_dir = tmp_path / "downloads"
    bin_dir = tmp_path / "mock-bin"
    for d in (alpha_dir, orphan_dir, empty_dir, downloads_dir, bin_dir):
        d.mkdir(parents=True)

    # Complete pair -> MUST be hardlinked (.zim.idx before .zim).
    pair_zim = alpha_dir / "nosignal_terrain_alpha_2026-12.zim"
    pair_idx = alpha_dir / "nosignal_terrain_alpha_2026-12.zim.idx"
    pair_zim.write_bytes(b"ZIM\x04synthetic-alpha-archive-bytes")
    pair_idx.write_bytes(b'{"format":"zim.idx.v1","tile_count":12}')

    # Orphan .zim without .zim.idx -> MUST be skipped.
    orphan_zim = orphan_dir / "nosignal_terrain_orphan_2026-12.zim"
    orphan_zim.write_bytes(b"ZIM\x04orphan-without-idx")

    # Empty .zim.idx pair -> MUST be skipped.
    empty_zim = empty_dir / "nosignal_terrain_empty_2026-12.zim"
    empty_idx = empty_dir / "nosignal_terrain_empty_2026-12.zim.idx"
    empty_zim.write_bytes(b"ZIM\x04empty-idx-pair")
    empty_idx.write_bytes(b"")

    # Zero-network mock rclone stub on PATH.
    mock_rclone = bin_dir / "rclone"
    mock_rclone.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    mock_rclone.chmod(0o755)

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

    res = subprocess.run(
        [
            str(SYNC_SCRIPT_PATH),
            "--staging-dir",
            str(staging_dir),
            "--downloads-dir",
            str(downloads_dir),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"

    published_names = sorted(p.name for p in downloads_dir.iterdir())
    assert published_names == [
        "nosignal_terrain_alpha_2026-12.zim",
        "nosignal_terrain_alpha_2026-12.zim.idx",
    ]

    # Verify same-filesystem hardlink (identical inode) and zero extra copy.
    assert (downloads_dir / pair_zim.name).stat().st_ino == pair_zim.stat().st_ino
    assert (downloads_dir / pair_idx.name).stat().st_ino == pair_idx.stat().st_ino

    # Verify companion .zim.idx was published strictly before .zim.
    idx_pos = res.stdout.index("Hardlinked: nosignal_terrain_alpha_2026-12.zim.idx")
    zim_pos = res.stdout.index("Hardlinked: nosignal_terrain_alpha_2026-12.zim\n")
    assert idx_pos < zim_pos
    assert "Waiting for companion index: nosignal_terrain_orphan_2026-12.zim.idx" in res.stdout
    assert "Skipping empty/incomplete pair: nosignal_terrain_empty_2026-12.zim" in res.stderr


def test_replica_compose_seed_bootstrap_profile_contract() -> None:
    text = COMPOSE_PATH.read_text(encoding="utf-8")
    sections: dict[str, str] = {}
    current_name: str | None = None
    buf: list[str] = []
    for line in text.splitlines():
        if line.startswith("  ") and not line.startswith("    ") and line.endswith(":"):
            if current_name is not None:
                sections[current_name] = "\n".join(buf)
            current_name = line.strip()[:-1]
            buf = []
        elif current_name is not None:
            buf.append(line)
    if current_name is not None:
        sections[current_name] = "\n".join(buf)

    for default_svc in (
        "replica-terrazim-web",
        "replica-openmapzim-node",
        "replica-openmapzim-iroh",
        "replica-terrazim-slicer",
    ):
        assert default_svc in sections, f"Missing default service {default_svc}"
        assert "seed-bootstrap" not in sections[default_svc], (
            f"Default service {default_svc} must remain unchanged"
        )

    assert "replica-seed-bootstrap" in sections, "Missing opt-in replica-seed-bootstrap service"
    sb = sections["replica-seed-bootstrap"]
    for token in (
        'profiles: ["seed-bootstrap"]',
        'OPENMAPZIM_NETWORK_MODE: "internet_mesh"',
        'OPENMAPZIM_RELAY_MODE: "default"',
        'R2_BUCKET_NAME: "nosignalmesh-seed-private"',
        'R2_PRESIGN_EXPIRES_S: "900"',
        'R2_MAX_VERIFIED_SEEDERS_PER_PACK: "10"',
        "OPENMAPZIM_SEED_GATE_URL",
        "OPENMAPZIM_SEED_TOKEN",
    ):
        assert token in sb, f"replica-seed-bootstrap missing {token}"


def test_live_nosignalmesh_node_seed_gate_http_and_metrics(tmp_path: Path) -> None:
    if not DEFAULT_NODE_BIN.is_file():
        pytest.skip(f"nosignalmesh-node binary not built at {DEFAULT_NODE_BIN}")

    state_dir = tmp_path / "state"
    downloads_dir = tmp_path / "downloads"
    state_dir.mkdir()
    downloads_dir.mkdir()
    sample_zim = downloads_dir / "nosignal_terrain_synth_2026-12.zim"
    sample_zim.write_bytes(b"ZIM\x04" + b"\x00" * 4096)

    port = _free_port()
    quic_port = _free_port()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }
    proc = subprocess.Popen(
        [
            str(DEFAULT_NODE_BIN),
            "--listen",
            f"127.0.0.1:{port}",
            "--quic-bind",
            f"127.0.0.1:{quic_port}",
            "--state-dir",
            str(state_dir),
            "--downloads-dir",
            str(downloads_dir),
            "--relay-mode",
            "disabled",
            "--network-mode",
            "lan_mdns",
            "--auth-disabled",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        # Wait for HTTP readiness.
        ready = False
        for _ in range(50):
            try:
                r = requests.get(f"{base_url}/api/mesh/health", timeout=0.5)
                if r.status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                time.sleep(0.1)
        assert ready, f"nosignalmesh-node did not become ready on {base_url}"

        # 1. GET /api/seed-gate/status (wait briefly for async startup downloads scan)
        st_resp = None
        st = None
        for _ in range(50):
            st_resp = requests.get(f"{base_url}/api/seed-gate/status", timeout=5)
            assert st_resp.status_code == 200
            st = st_resp.json()
            if len(st.get("packs", [])) == 1:
                break
            time.sleep(0.1)
        assert st_resp is not None and st is not None
        assert st_resp.headers.get("Cache-Control") == "no-store"
        assert st["schema"] == "openmapzim.seed-gate.v1"
        assert st["r2_enabled"] is False
        assert st["bucket_name"] == "nosignalmesh-seed-private"
        assert st["presign_max_expires_s"] <= 900
        assert st["saturation_threshold"] == 10
        assert len(st["packs"]) == 1
        st_text = json.dumps(st)
        for leak in ("r2.cloudflarestorage.com", "X-Amz-Signature", "X-Amz-Expires"):
            assert leak not in st_text

        # 2. Malformed / unsafe filename -> 400 invalid_request
        bad_req = requests.post(
            f"{base_url}/api/seed-gate/lease",
            data=json.dumps({"requested_filename": "../etc/passwd"}),
            headers={"Content-Type": "application/json"},
            timeout=5,
        )
        assert bad_req.status_code == 400
        assert bad_req.headers.get("Cache-Control") == "no-store"
        assert bad_req.json()["reason"] == "invalid_request"

        # 3. Signed request tampered -> 401 invalid_signature
        pack = st["packs"][0]
        tampered = _sign_ed25519_lease_request(
            filename=pack["filename"],
            blake3_root=pack["blake3_root"],
        )
        tampered["requested_filename"] = "tampered.zim"
        sig_resp = requests.post(
            f"{base_url}/api/seed-gate/lease",
            json=tampered,
            timeout=5,
        )
        assert sig_resp.status_code == 401
        assert sig_resp.json()["reason"] == "invalid_signature"

        # 4. Valid signed metered request -> 403 metered_not_allowed
        metered = _sign_ed25519_lease_request(
            filename=pack["filename"],
            blake3_root=pack["blake3_root"],
            network_mode="metered",
            relay_mode="default",
        )
        met_resp = requests.post(
            f"{base_url}/api/seed-gate/lease",
            json=metered,
            timeout=5,
        )
        assert met_resp.status_code == 403
        assert met_resp.json()["reason"] == "metered_not_allowed"

        # 5. Valid signed internet_mesh request with R2 disabled -> 503 seed_gate_disabled
        eligible = _sign_ed25519_lease_request(
            filename=pack["filename"],
            blake3_root=pack["blake3_root"],
            network_mode="internet_mesh",
            relay_mode="default",
        )
        dis_resp = requests.post(
            f"{base_url}/api/seed-gate/lease",
            json=eligible,
            timeout=5,
        )
        assert dis_resp.status_code == 503
        assert dis_resp.json()["reason"] == "seed_gate_disabled"

        # 6. GET /metrics reports nosignalmesh_seed_gate_* counters with zero leaks
        prom_resp = requests.get(f"{base_url}/metrics", timeout=5)
        assert prom_resp.status_code == 200
        prom = prom_resp.text
        assert "nosignalmesh_seed_gate_enabled 0" in prom
        assert "nosignalmesh_seed_gate_leases_denied_total 4" in prom
        for leak in ("r2.cloudflarestorage.com", "X-Amz-Signature"):
            assert leak not in prom
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _make_mock_console_handler():
    sg_payload = {
        "schema": "openmapzim.seed-gate.v1",
        "r2_enabled": True,
        "bucket_name": "nosignalmesh-seed-private",
        "object_prefix": "packs/maps/terrain/2026-12",
        "presign_max_expires_s": 900,
        "saturation_threshold": 10,
        "starter_lease_ttl_s": 1800,
        "audit_alpn": "/nosignalmesh/bao-range/1",
        "audit_chunk_count": 3,
        "audit_timeout_s": 5.0,
        "packs": [
            {
                "filename": "nosignal_terrain_zion_1m_2026-12.zim",
                "blake3_root": "aa" * 32,
                "size_bytes": 4_294_967_296,
                "verified_seeders_count": 10,
                "swarm_healthy": True,
                "r2_leases_active": 0,
                "r2_bytes_leased_30d": 42_949_672_960,
                "archive_org_available": True,
            },
            {
                "filename": "nosignal_terrain_yosemite_1m_2026-12.zim",
                "blake3_root": "bb" * 32,
                "size_bytes": 2_147_483_648,
                "verified_seeders_count": 4,
                "swarm_healthy": False,
                "r2_leases_active": 2,
                "r2_bytes_leased_30d": 8_589_934_592,
                "archive_org_available": True,
            },
        ],
    }

    mock_json = {
        "/api/mesh/auth/status": {
            "auth_enabled": False,
            "authenticated": True,
            "username": "admin",
            "must_change_password": False,
        },
        "/api/mesh/health": {
            "status": "ok",
            "service": "nosignalmesh-node",
            "node_id": "12" * 32,
            "short_id": "121212121212",
            "relay_mode": "default",
            "network_mode": "internet_mesh",
            "bwprobe_allowed": True,
            "bwprobe_enabled": False,
        },
        "/api/mesh/summary": {
            "schema": "nosignalmesh.summary.v1",
            "node": {
                "node_id": "12" * 32,
                "short_id": "121212121212",
                "service": "nosignalmesh-node",
                "status": "ok",
                "peer_count": 10,
                "connected_count": 10,
                "archive_count": 2,
            },
            "data_shared": {
                "wan_upload_bytes": 51_539_607_552,
                "wan_download_bytes": 6_442_450_944,
                "lan_upload_bytes": 1_073_741_824,
                "lan_download_bytes": 0,
                "wan_exempt_lan_bytes": 1_073_741_824,
                "total_shared_bytes": 59_055_800_320,
            },
            "quotas": {
                "daily_upload_limit_mib": 0,
                "daily_download_limit_mib": 0,
                "monthly_upload_limit_gib": 0,
                "monthly_download_limit_gib": 0,
            },
            "quota_usage": {
                "daily_upload_bytes": 268_435_456,
                "daily_download_bytes": 67_108_864,
                "monthly_upload_bytes": 51_539_607_552,
                "monthly_download_bytes": 6_442_450_944,
            },
            "effective_policy": {
                "relay_mode": "default",
                "network_mode": "internet_mesh",
                "schedule_mode": "unscheduled",
                "effective_upload_kib_s": 0,
                "effective_download_kib_s": 0,
            },
            "storage": {"downloads_bytes": 6_442_450_944, "disk_free_bytes": 200_000_000_000},
            "ledbat": {"enabled": True, "target_rtt_ms": 100, "observed_rtt_p50_ms": 18.4, "observed_rtt_p95_ms": 31.2, "aimd_scale": 1.0, "backoff_active": False},
            "swarm": {"origin_upload_ratio": 1.08, "endgame_duplicate_bytes": 16384, "piece_rarity_distribution": {"3+": 24}, "peer_backoff_scores": {"ab" * 32: 1.0}},
            "sync_jobs": [],
        },
        "/api/mesh/stats": {"peers": []},
        "/api/mesh/config": {
            "policy": {"relay_mode": "default", "network_mode": "internet_mesh", "lan_mdns_exempt": True, "bwprobe_enabled": False},
            "rate_limits": {"global_upload_kib_s": 0, "global_download_kib_s": 0, "per_peer_upload_kib_s": 0, "per_peer_download_kib_s": 0, "ledbat_enabled": True, "target_rtt_ms": 100, "backoff_factor": 0.5},
            "quotas": {"daily_upload_limit_mib": 0, "daily_download_limit_mib": 0, "monthly_upload_limit_gib": 0, "monthly_download_limit_gib": 0},
            "schedules": {"enabled": False, "timezone": "UTC", "windows": []},
            "effective_policy": {"schedule_mode": "unscheduled"},
        },
        "/api/mesh/inventory": {"archives": []},
        "/api/mesh/peers": {"peers": []},
        "/api/mesh/transfers": {"active": [], "recent": []},
        "/api/mesh/storage/config": {
            "downloads_dir": "/srv/downloads",
            "extra_scan_dirs": [],
            "max_storage_mib": 0,
            "exists": True,
            "writable": True,
            "filesystem_hint": "local",
            "disk_free_bytes": 100 * 1024**3,
            "disk_total_bytes": 200 * 1024**3,
            "shares": [],
        },
        "/api/mesh/timeseries": {
            "window": "1m",
            "bucket_seconds": 60,
            "points": [],
            "summary": {"total_upload_bytes": 0, "total_download_bytes": 0, "peak_bucket_bytes": 0},
        },
        "/api/leaderboard/status": {
            "status": "ok",
            "active": False,
            "leaderboard_opt_in": False,
            "network_mode": "internet_mesh",
            "relay_mode": "default",
            "seeder_lid": None,
            "leaderboard_pubkey": None,
            "callsign": None,
            "pending_receipts": 0,
            "max_pending_receipts": 4096,
            "flushed_total": 0,
            "accepted_total": 0,
            "last_flush_at": None,
        },
        "/api/seed-gate/status": sg_payload,
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in mock_json:
                raw = json.dumps(mock_json[path]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == "/metrics":
                raw = (
                    "# TYPE nosignalmesh_seed_gate_enabled gauge\n"
                    "nosignalmesh_seed_gate_enabled 1\n"
                    "nosignalmesh_seed_gate_verified_seeders 14\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            rel = path.lstrip("/")
            if not rel or rel.endswith("/"):
                rel = f"{rel}index.html"
            fpath = (SITE_DIR / rel).resolve()
            if not str(fpath).startswith(str(SITE_DIR.resolve())) or not fpath.is_file():
                self.send_response(404)
                self.end_headers()
                return
            mime, _ = mimetypes.guess_type(str(fpath))
            raw = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler


def test_mesh_console_seed_gate_panel_playwright_e2e() -> None:
    port = _free_port()
    server = socketserver.TCPServer(("127.0.0.1", port), _make_mock_console_handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page: Page = context.new_page()

            def intercept(route: Route) -> None:
                url = route.request.url
                parsed = urlparse(url)
                if parsed.hostname not in ("127.0.0.1", "localhost", None):
                    external_requests.append(url)
                    route.abort()
                    return
                route.continue_()

            page.route("**/*", intercept)
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"{base_url}/mesh/", wait_until="networkidle")
            assert page.locator("#basic-view").is_visible()
            page.locator('[data-view-mode="advanced"]').click()
            section = page.get_by_test_id("seed-gate-section")
            section.wait_for(state="visible", timeout=10000)

            page.get_by_test_id("seed-gate-status-pill").filter(has_text="R2 Leasing Active").wait_for(timeout=5000)
            assert "GET /metrics · OK (seed_gate)" in page.get_by_test_id("metrics-endpoint-pill").inner_text()
            assert "nosignalmesh-seed-private" in page.get_by_test_id("sg-bucket-name").inner_text()
            assert "<= 900 s" in page.get_by_test_id("sg-presign-ttl").inner_text()
            assert "10 verified" in page.get_by_test_id("sg-saturation-threshold").inner_text()
            assert "2/2 ready" in page.get_by_test_id("sg-archive-summary").inner_text()

            tbody_text = page.get_by_test_id("seed-gate-tbody").inner_text()
            assert "nosignal_terrain_zion_1m_2026-12.zim" in tbody_text
            assert "Swarm Healthy" in tbody_text
            assert "10 / 10" in tbody_text
            assert "nosignal_terrain_yosemite_1m_2026-12.zim" in tbody_text
            assert "Bootstrapping" in tbody_text
            assert "4 / 10" in tbody_text

            # Verify zero R2 URL leakage in rendered DOM.
            body_html = page.content()
            for leak in ("r2.cloudflarestorage.com", "X-Amz-Signature"):
                assert leak not in body_html

            # Optional screenshot capture when SEED_GATE_SCREENSHOT_DIR is set.
            shot_dir = os.environ.get("SEED_GATE_SCREENSHOT_DIR", "").strip()
            if shot_dir:
                out_dir = Path(shot_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                section.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                page.screenshot(path=str(out_dir / "seed-gate-panel-desktop.png"), full_page=False)
                page.screenshot(path=str(out_dir / "mesh-console-full.png"), full_page=True)

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    assert external_requests == [], f"Unexpected external requests: {external_requests}"
    assert console_errors == [], f"Console errors: {console_errors}"
    assert page_errors == [], f"Page errors: {page_errors}"
