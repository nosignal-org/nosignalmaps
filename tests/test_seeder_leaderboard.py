"""Offline black-box acceptance tests for the privacy-preserving Seeder Leaderboard."""

from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
from typing import Any

import pytest
import requests

from scripts.leaderboard_audit import run_audit, validate_pipeline_sink

REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_DIR = REPO_ROOT / "rust" / "openmapzim-iroh"
WORKER_DIR = REPO_ROOT / "deploy" / "leaderboard-worker"
DEFAULT_NODE_BIN = Path(
    os.environ.get(
        "NOSIGNALMESH_NODE_BIN",
        str(RUST_DIR / "target" / "debug" / "nosignalmesh-node"),
    )
)

FORBIDDEN_ANALYTICS_CRATES = ("arrow", "parquet", "polars", "duckdb", "vector")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _build_signed_140b_receipt_via_node(
    *,
    seeder_lid_hex: str,
    pack_root_hex: str,
    verified_bytes: int,
    hour_epoch: int,
) -> dict[str, Any]:
    """Generate a downloader Ed25519 identity and sign a 140-byte NSR1 receipt via Worker TS helpers."""
    js = r"""
import fs from 'node:fs';
import path from 'node:path';
import { stripTypeScriptTypes } from 'node:module';

const input = JSON.parse(process.argv[1]);
const tsSrc = fs.readFileSync(path.join(input.workerDir, 'src', 'index.ts'), 'utf8');
const jsSrc = stripTypeScriptTypes(tsSrc, { mode: 'strip' });
const worker = await import(`data:text/javascript;base64,${Buffer.from(jsSrc, 'utf8').toString('base64')}`);

const kp = await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify']);
const pubBytes = new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey));
const dlLidBytes = worker.deriveLidBytes(pubBytes);
const seederLidBytes = worker.hexToBytes(input.seederLidHex);
const packRootBytes = worker.hexToBytes(input.packRootHex);

const unsigned = worker.buildReceiptFrame({
  seederLid: seederLidBytes,
  downloaderLid: dlLidBytes,
  packBlake3Root: packRootBytes,
  verifiedBytes: BigInt(input.verifiedBytes),
  hourEpoch: BigInt(input.hourEpoch),
  signature: new Uint8Array(64),
});
const sig = new Uint8Array(await crypto.subtle.sign('Ed25519', kp.privateKey, unsigned.subarray(0, 76)));
const frame = worker.buildReceiptFrame({
  seederLid: seederLidBytes,
  downloaderLid: dlLidBytes,
  packBlake3Root: packRootBytes,
  verifiedBytes: BigInt(input.verifiedBytes),
  hourEpoch: BigInt(input.hourEpoch),
  signature: sig,
});

process.stdout.write(JSON.stringify({
  downloader_pubkey: worker.bytesToHex(pubBytes),
  downloader_lid: worker.bytesToHex(dlLidBytes),
  receipt_frame_hex: worker.bytesToHex(frame),
  receipt_frame_b64: Buffer.from(frame).toString('base64'),
  frame_len: frame.length,
}));
"""
    res = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            js,
            json.dumps(
                {
                    "workerDir": str(WORKER_DIR),
                    "seederLidHex": seeder_lid_hex,
                    "packRootHex": pack_root_hex,
                    "verifiedBytes": verified_bytes,
                    "hourEpoch": hour_epoch,
                }
            ),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return json.loads(res.stdout)


def test_zero_parquet_arrow_vector_crates_and_zero_worker_node_modules() -> None:
    cargo_toml = (RUST_DIR / "Cargo.toml").read_text(encoding="utf-8").lower()
    cargo_lock = (RUST_DIR / "Cargo.lock").read_text(encoding="utf-8").lower()
    for crate in FORBIDDEN_ANALYTICS_CRATES:
        assert f"{crate} =" not in cargo_toml and f'"{crate}"' not in cargo_toml
        assert f'name = "{crate}"' not in cargo_lock

    tree_res = subprocess.run(
        ["cargo", "tree", "--offline"],
        cwd=str(RUST_DIR),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert tree_res.returncode == 0, tree_res.stderr
    tree_lower = tree_res.stdout.lower()
    for crate in FORBIDDEN_ANALYTICS_CRATES:
        assert f" {crate} v" not in tree_lower, f"Forbidden crate {crate} found in cargo tree"

    if DEFAULT_NODE_BIN.is_file():
        nm_res = subprocess.run(
            ["nm", "-gU", str(DEFAULT_NODE_BIN)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if nm_res.returncode == 0:
            sym_lower = nm_res.stdout.lower()
            for marker in ("parquet", "arrow_array", "polars", "duckdb"):
                assert marker not in sym_lower, f"Forbidden symbol {marker} in nosignalmesh-node"

    # Worker zero node_modules & zero hardcoded secrets/account IDs
    assert not (WORKER_DIR / "node_modules").exists()
    pkg = json.loads((WORKER_DIR / "package.json").read_text(encoding="utf-8"))
    assert pkg.get("dependencies", {}) == {}
    assert pkg.get("devDependencies", {}) == {}

    wrangler = (WORKER_DIR / "wrangler.toml").read_text(encoding="utf-8")
    active_lines = [ln.strip() for ln in wrangler.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert not any(ln.lower().startswith("account_id") for ln in active_lines)
    assert "PARQUET_BUCKET" in wrangler
    assert "RECEIPT_PIPELINE" in wrangler
    assert "DAILY_ASN_SALT" in wrangler


def _stop_proc(proc: subprocess.Popen[Any]) -> None:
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


def _find_tsc_bin() -> Path | None:
    candidates = [
        REPO_ROOT / "viewer" / "node_modules" / ".bin" / "tsc",
        REPO_ROOT / "apps" / "mobile-companion" / "node_modules" / ".bin" / "tsc",
    ]
    res = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        common_parent = (REPO_ROOT / res.stdout.strip()).resolve().parent
        candidates.extend(
            [
                common_parent / "viewer" / "node_modules" / ".bin" / "tsc",
                common_parent / "apps" / "mobile-companion" / "node_modules" / ".bin" / "tsc",
            ]
        )
    for cand in candidates:
        if cand.is_file():
            return cand
    which_tsc = shutil.which("tsc")
    return Path(which_tsc) if which_tsc else None


def test_worker_typecheck_and_offline_node22_suite() -> None:
    local_viewer_tsc = REPO_ROOT / "viewer" / "node_modules" / ".bin" / "tsc"
    if local_viewer_tsc.is_file():
        chk_cmd = ["npm", "run", "check"]
    else:
        tsc_bin = _find_tsc_bin()
        assert tsc_bin is not None, "TypeScript compiler (tsc) not found in node_modules or PATH"
        chk_cmd = [str(tsc_bin), "--noEmit", "-p", "tsconfig.json"]
    chk = subprocess.run(
        chk_cmd,
        cwd=str(WORKER_DIR),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert chk.returncode == 0, f"Worker tsc check failed:\n{chk.stderr}\n{chk.stdout}"

    tst = subprocess.run(
        ["node", "--test", "test/worker.test.mjs"],
        cwd=str(WORKER_DIR),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert tst.returncode == 0, f"Worker node:test failed:\n{tst.stderr}\n{tst.stdout}"


def test_leaderboard_audit_sql_and_pipeline_sink_validation() -> None:
    sink = validate_pipeline_sink(WORKER_DIR / "pipeline_sink.json")
    assert sink["valid"] is True
    assert sink["format"] == "parquet"
    assert "dt" in sink["partition_fields"] and "hr" in sink["partition_fields"]

    smoke = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "leaderboard_audit.py"),
            "--smoke",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert smoke.returncode == 0, f"leaderboard_audit.py --smoke failed:\n{smoke.stderr}\n{smoke.stdout}"
    report = json.loads(smoke.stdout)
    assert report["pipeline_sink_valid"] is True
    assert report["clean"] is False
    assert any(r["seeder_lid"] == "aa" * 12 for r in report["findings"]["closed_loop_clusters"])
    assert any(r["seeder_lid"] == "aa" * 12 for r in report["findings"]["pack_cap_violations"])
    assert any(r["asn_hmac"] == "asn_sybil_same" for r in report["findings"]["sybil_asn_bursts"])

    # Reject telemetry record containing PII
    with pytest.raises(ValueError, match="forbidden PII"):
        run_audit(
            [
                {
                    "seeder_lid": "11" * 12,
                    "downloader_lid": "22" * 12,
                    "pack_blake3_root": "cc" * 32,
                    "pack_size_bytes": 65536,
                    "verified_bytes": 16384,
                    "hour_epoch": 500000,
                    "asn_hmac": "asn_1",
                    "ip_address": "198.51.100.42",
                }
            ]
        )


def test_nosignalmesh_node_opt_out_legacy_config_and_restricted_modes(tmp_path: Path) -> None:
    if not DEFAULT_NODE_BIN.is_file():
        pytest.skip(f"nosignalmesh-node binary not built at {DEFAULT_NODE_BIN}")

    state_dir = tmp_path / "state"
    downloads_dir = tmp_path / "downloads"
    state_dir.mkdir()
    downloads_dir.mkdir()

    # Legacy mesh_config.json lacking leaderboard_opt_in MUST deserialize cleanly with opt-in=false
    (state_dir / "mesh_config.json").write_text(
        json.dumps(
            {
                "policy": {
                    "relay_mode": "disabled",
                    "network_mode": "lan_mdns",
                    "lan_mdns_exempt": True,
                    "bwprobe_enabled": False,
                    "bwprobe_max_duration_s": 3.0,
                    "bwprobe_max_bytes": 8388608,
                },
                "schedules": {"enabled": False, "timezone": "UTC", "windows": []},
            }
        ),
        encoding="utf-8",
    )

    outbound_hits: list[str] = []

    class SinkHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            outbound_hits.append(self.path)
            self.send_response(200)
            self.end_headers()

    sink_port = _free_port()
    sink_srv = _ThreadingHTTPServer(("127.0.0.1", sink_port), SinkHandler)
    threading.Thread(target=sink_srv.serve_forever, daemon=True).start()

    http_port = _free_port()
    quic_port = _free_port()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }
    env["NOSIGNAL_LEADERBOARD_URL"] = f"http://127.0.0.1:{sink_port}"

    proc = subprocess.Popen(
        [
            str(DEFAULT_NODE_BIN),
            "--listen",
            f"127.0.0.1:{http_port}",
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
            "--no-open",
            "--no-mdns",
            "--auth-disabled",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    base_url = f"http://127.0.0.1:{http_port}"
    try:
        ready = False
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                if requests.get(f"{base_url}/api/mesh/health", timeout=0.5).status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                time.sleep(0.1)
        if not ready:
            if proc.poll() is None:
                proc.terminate()
            _, stderr_out = proc.communicate(timeout=3)
            pytest.fail(f"nosignalmesh-node failed to start (rc={proc.returncode}): {stderr_out}")

        # 1. Opt-out default hides seeder_lid & leaderboard_pubkey
        st = requests.get(f"{base_url}/api/leaderboard/status", timeout=5)
        assert st.status_code == 200
        j = st.json()
        assert j["leaderboard_opt_in"] is False
        assert j["active"] is False
        assert j["seeder_lid"] is None
        assert j["leaderboard_pubkey"] is None

        # 2. Even with opt-in=true, restricted modes (lan_mdns/airgapped/metered/relay=disabled) suppress leaderboard
        for mode in ("lan_mdns", "airgapped", "metered"):
            requests.put(
                f"{base_url}/sidecar/policy",
                json={"network_mode": mode, "relay_mode": "disabled", "leaderboard_opt_in": True},
                timeout=5,
            )
            st_m = requests.get(f"{base_url}/api/leaderboard/status", timeout=5).json()
            assert st_m["active"] is False
            assert st_m["seeder_lid"] is None

            flush_r = requests.post(
                f"{base_url}/api/leaderboard/receipts/flush",
                json={"endpoint_url": f"http://127.0.0.1:{sink_port}"},
                timeout=5,
            )
            assert flush_r.status_code == 409
            assert flush_r.json()["code"] == "LEADERBOARD_INACTIVE"

        assert outbound_hits == [], "Inactive leaderboard must emit zero outbound HTTP requests"
    finally:
        _stop_proc(proc)
        sink_srv.shutdown()
        sink_srv.server_close()


def test_claim_sign_cli_receipt_flush_and_worker_end_to_end(tmp_path: Path) -> None:
    if not DEFAULT_NODE_BIN.is_file():
        pytest.skip(f"nosignalmesh-node binary not built at {DEFAULT_NODE_BIN}")

    # 1. `nosignalmesh-node claim-sign` creates ONLY leaderboard_key.json (never node_key.json)
    cli_state = tmp_path / "cli_only_state"
    cli_state.mkdir()
    claim_res = subprocess.run(
        [
            str(DEFAULT_NODE_BIN),
            "claim-sign",
            "nonce-cli-init",
            "--handle",
            "AlpineRelay_01",
            "--state-dir",
            str(cli_state),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert claim_res.returncode == 0, claim_res.stderr
    assert (cli_state / "leaderboard_key.json").is_file()
    assert not (cli_state / "node_key.json").exists()
    claim_json = json.loads(claim_res.stdout)
    assert claim_json["alg"] == "ed25519"
    assert len(claim_json["lid"]) == 24
    assert len(claim_json["leaderboard_pubkey"]) == 64

    # 2. Spin up local HTTP bridge wrapping deploy/leaderboard-worker/src/index.ts + node:sqlite
    worker_port = _free_port()
    bridge_js = tmp_path / "worker_http_bridge.mjs"
    bridge_js.write_text(
        f"""
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import {{ DatabaseSync }} from 'node:sqlite';
import {{ stripTypeScriptTypes }} from 'node:module';

const WORKER_DIR = {json.dumps(str(WORKER_DIR))};
const tsSource = fs.readFileSync(path.join(WORKER_DIR, 'src', 'index.ts'), 'utf8');
const jsSource = stripTypeScriptTypes(tsSource, {{ mode: 'strip' }});
const worker = await import(`data:text/javascript;base64,${{Buffer.from(jsSource, 'utf8').toString('base64')}}`);
const schemaSql = fs.readFileSync(path.join(WORKER_DIR, 'schema.sql'), 'utf8');

class MockD1Statement {{
  constructor(db, sql, bound = []) {{ this.db = db; this.sql = sql; this.bound = bound; }}
  bind(...values) {{ return new MockD1Statement(this.db, this.sql, values); }}
  async first(colName) {{
    const row = this.db.prepare(this.sql).get(...this.bound);
    if (!row) return null;
    const plain = {{ ...row }};
    return colName ? plain[colName] ?? null : plain;
  }}
  async run() {{
    const info = this.db.prepare(this.sql).run(...this.bound);
    return {{ results: [], success: true, meta: {{ changes: Number(info.changes ?? 0) }} }};
  }}
  async all() {{
    const rows = this.db.prepare(this.sql).all(...this.bound).map((r) => ({{ ...r }}));
    return {{ results: rows, success: true, meta: {{ changes: 0 }} }};
  }}
}}

const sqlite = new DatabaseSync(':memory:');
sqlite.exec(schemaSql);
const env = {{
  DB: {{
    prepare: (q) => new MockD1Statement(sqlite, q),
    batch: async (stmts) => Promise.all(stmts.map((s) => s.run())),
    exec: async (q) => {{ sqlite.exec(q); return {{ count: 1, duration: 0 }}; }},
  }},
  DAILY_ASN_SALT: 'offline-test-salt-0123456789abcdef',
  ENVIRONMENT: 'test',
  MAX_RECEIPTS_PER_BATCH: '256',
  CLAIM_CHALLENGE_TTL_S: '600',
  RECEIPT_PIPELINE: {{ async send() {{}} }},
}};

const srv = http.createServer(async (req, res) => {{
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const body = Buffer.concat(chunks);
  const url = `http://127.0.0.1:{worker_port}${{req.url}}`;
  const request = new Request(url, {{
    method: req.method,
    headers: req.headers,
    body: req.method === 'GET' || req.method === 'HEAD' ? undefined : body,
  }});
  const resp = await worker.default.fetch(request, env, {{ waitUntil() {{}}, passThroughOnException() {{}} }});
  const buf = Buffer.from(await resp.arrayBuffer());
  res.writeHead(resp.status, Object.fromEntries(resp.headers.entries()));
  res.end(buf);
}});
srv.listen({worker_port}, '127.0.0.1', () => console.log('READY'));
""",
        encoding="utf-8",
    )
    worker_proc = subprocess.Popen(
        ["node", str(bridge_js)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    node_proc: subprocess.Popen[str] | None = None
    try:
        # 3. Start nosignalmesh-node, enable internet_mesh + default relay + opt-in via policy
        node_state = tmp_path / "node_state"
        node_dl = tmp_path / "node_dl"
        node_state.mkdir()
        node_dl.mkdir()
        http_port = _free_port()
        quic_port = _free_port()
        node_proc = subprocess.Popen(
            [
                str(DEFAULT_NODE_BIN),
                "--listen",
                f"127.0.0.1:{http_port}",
                "--quic-bind",
                f"127.0.0.1:{quic_port}",
                "--state-dir",
                str(node_state),
                "--downloads-dir",
                str(node_dl),
                "--relay-mode",
                "disabled",
                "--network-mode",
                "lan_mdns",
                "--no-open",
                "--no-mdns",
                "--auth-disabled",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        base_url = f"http://127.0.0.1:{http_port}"
        worker_url = f"http://127.0.0.1:{worker_port}"

        # Wait for Worker bridge & sidecar
        assert worker_proc.stdout and worker_proc.stdout.readline().strip() == "READY"
        ready = False
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if node_proc.poll() is not None:
                break
            try:
                if requests.get(f"{base_url}/api/mesh/health", timeout=0.5).status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                time.sleep(0.1)
        if not ready:
            if node_proc.poll() is None:
                node_proc.terminate()
            _, stderr_out = node_proc.communicate(timeout=3)
            pytest.fail(f"nosignalmesh-node failed to start (rc={node_proc.returncode}): {stderr_out}")

        # Activate leaderboard via policy update
        pol_r = requests.put(
            f"{base_url}/sidecar/policy",
            json={
                "network_mode": "internet_mesh",
                "relay_mode": "default",
                "leaderboard_opt_in": True,
            },
            timeout=5,
        )
        assert pol_r.status_code == 200

        st = requests.get(f"{base_url}/api/leaderboard/status", timeout=5).json()
        assert st["active"] is True
        seeder_lid = st["seeder_lid"]
        seeder_pub = st["leaderboard_pubkey"]

        # Verify leaderboard_pubkey != node_key.json EndpointId
        node_key = json.loads((node_state / "node_key.json").read_text(encoding="utf-8"))
        assert seeder_pub != node_key["node_id"]

        # Build valid 140 B NSR1 receipt (32 KiB BAO milestone) and queue via /api/leaderboard/receipt
        pack_root = "ab" * 32
        rcpt = _build_signed_140b_receipt_via_node(
            seeder_lid_hex=seeder_lid,
            pack_root_hex=pack_root,
            verified_bytes=32768,
            hour_epoch=500100,
        )
        assert rcpt["frame_len"] == 140

        q_r = requests.post(
            f"{base_url}/api/leaderboard/receipt",
            json={
                "downloader_pubkey": rcpt["downloader_pubkey"],
                "receipt_frame_hex": rcpt["receipt_frame_hex"],
                "pack_size_bytes": 65536,
            },
            timeout=5,
        )
        assert q_r.status_code == 200, q_r.text
        assert q_r.json()["pending_receipts"] == 1

        # Reject unaligned (non-16 KiB) receipt
        bad_rcpt = _build_signed_140b_receipt_via_node(
            seeder_lid_hex=seeder_lid,
            pack_root_hex=pack_root,
            verified_bytes=1000,
            hour_epoch=500101,
        )
        bad_q = requests.post(
            f"{base_url}/api/leaderboard/receipt",
            json={
                "downloader_pubkey": bad_rcpt["downloader_pubkey"],
                "receipt_frame_hex": bad_rcpt["receipt_frame_hex"],
            },
            timeout=5,
        )
        assert bad_q.status_code == 422

        # Flush queued receipt from nosignalmesh-node straight into Cloudflare Worker /v1/receipts/batch
        flush_r = requests.post(
            f"{base_url}/api/leaderboard/receipts/flush",
            json={"endpoint_url": worker_url},
            timeout=10,
        )
        assert flush_r.status_code == 200, flush_r.text
        fj = flush_r.json()
        assert fj["sent"] == 1 and fj["accepted"] == 1 and fj["pending_receipts"] == 0

        # End-to-end cryptographic handle claim: Worker /v1/claim/challenge -> CLI claim-sign -> /v1/claim/verify
        ch = requests.get(f"{worker_url}/v1/claim/challenge", timeout=5).json()
        nonce = ch["nonce"]

        cli_sign = subprocess.run(
            [
                str(DEFAULT_NODE_BIN),
                "claim-sign",
                nonce,
                "--handle",
                "SierraRelay77",
                "--state-dir",
                str(node_state),
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        signed_claim = json.loads(cli_sign.stdout)
        assert signed_claim["leaderboard_pubkey"] == seeder_pub

        ver = requests.post(f"{worker_url}/v1/claim/verify", json=signed_claim, timeout=5)
        assert ver.status_code == 200, ver.text
        assert ver.json()["handle"] == "SierraRelay77"

        # Nonce replay MUST fail with 409
        replay = requests.post(f"{worker_url}/v1/claim/verify", json=signed_claim, timeout=5)
        assert replay.status_code == 409

        # Leaderboard reflects credited bytes and claimed_handle
        lb = requests.get(f"{worker_url}/v1/leaderboard", timeout=5).json()
        top = lb["entries"][0]
        assert top["seeder_lid"] == seeder_lid
        assert top["claimed_handle"] == "SierraRelay77"
        assert top["verified_bytes_total"] == 32768
    finally:
        if node_proc is not None:
            _stop_proc(node_proc)
        _stop_proc(worker_proc)
