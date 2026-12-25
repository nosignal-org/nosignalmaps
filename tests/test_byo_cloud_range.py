"""Offline black-box acceptance tests for BYO Personal Cloud .zim.idx HTTP Range slicing."""

from __future__ import annotations

import hashlib
import http.server
import json
import math
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import libzim.reader
import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
MOBILE_COMPANION_DIR = REPO_ROOT / "apps" / "mobile-companion"
DEFAULT_NODE_BIN = Path(
    os.environ.get(
        "NOSIGNALMESH_NODE_BIN",
        str(REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "debug" / "nosignalmesh-node"),
    )
)

# Synthetic source tiles placed at controlled byte offsets for span-coalescing tests
TILE_A = b"RIFF\x18\x00\x00\x00WEBPVP8 TILE_A_ZION_15_5934_12661"
TILE_B = b"RIFF\x18\x00\x00\x00WEBPVP8 TILE_B_ZION_15_5934_12662"
TILE_FAR = b"\x89PNG\r\n\x1a\nTILE_FAR_12_100_100_ISOLATED"

TILE_A_OFFSET = 4096
TILE_B_OFFSET = 12288  # 8192 bytes from start of TILE_A (< 64 KiB gap -> coalesces)
TILE_FAR_OFFSET = 200_000  # > 64 KiB gap from TILE_B -> separate span
SYNTH_ARCHIVE_SIZE = 256 * 1024


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _tile_center_lon_lat(z: int, x: int, y: int) -> tuple[float, float]:
    n = float(1 << z)
    lon = ((x + 0.5) / n) * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 0.5) / n)))
    return lon, math.degrees(lat_rad)


def _build_synthetic_archive_and_idx() -> tuple[bytes, dict[str, Any]]:
    buf = bytearray(SYNTH_ARCHIVE_SIZE)
    buf[TILE_A_OFFSET : TILE_A_OFFSET + len(TILE_A)] = TILE_A
    buf[TILE_B_OFFSET : TILE_B_OFFSET + len(TILE_B)] = TILE_B
    buf[TILE_FAR_OFFSET : TILE_FAR_OFFSET + len(TILE_FAR)] = TILE_FAR
    idx = {
        "schema": "terrazim.zim-idx.v1",
        "zim_filename": "nosignal_terrain_synthetic_2026-12.zim",
        "size_bytes": SYNTH_ARCHIVE_SIZE,
        "sha256": hashlib.sha256(buf).hexdigest(),
        "region": "us-ut-synth",
        "title": "Synthetic Zion Range Fixture",
        "bounds": [-113.2, 37.1, -112.8, 37.5],
        "tile_count": 3,
        "tiers": {
            "terrain-rgb": {
                "15/5934/12661": [TILE_A_OFFSET, len(TILE_A)],
                "15/5934/12662": [TILE_B_OFFSET, len(TILE_B)],
                "12/100/100": [TILE_FAR_OFFSET, len(TILE_FAR)],
            }
        },
    }
    return bytes(buf), idx


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _MockCloudCluster:
    """Two-origin local HTTP 206 mock cluster (main provider origin + cross-origin CDN)."""

    def __init__(self, archive_bytes: bytes, idx_bytes: bytes) -> None:
        self.archive_bytes = archive_bytes
        self.idx_bytes = idx_bytes
        self.records: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.main_port = _free_port()
        self.cdn_port = _free_port()
        self._main_srv: _ThreadingHTTPServer | None = None
        self._cdn_srv: _ThreadingHTTPServer | None = None

    @property
    def main_url(self) -> str:
        return f"http://127.0.0.1:{self.main_port}"

    @property
    def cdn_url(self) -> str:
        return f"http://127.0.0.1:{self.cdn_port}"

    def record(self, server_role: str, method: str, path: str, headers: Any) -> None:
        lower_headers = {k.lower(): v for k, v in headers.items()}
        with self._lock:
            self.records.append(
                {
                    "role": server_role,
                    "method": method,
                    "path": path,
                    "headers": lower_headers,
                }
            )

    def clear_records(self) -> None:
        with self._lock:
            self.records.clear()

    def get_records(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.records)

    def __enter__(self) -> _MockCloudCluster:
        cluster = self

        def serve_range_bytes(
            handler: http.server.BaseHTTPRequestHandler,
            payload: bytes,
            *,
            head_only: bool = False,
            force_200: bool = False,
        ) -> None:
            if head_only:
                handler.send_response(200)
                handler.send_header("Content-Length", str(len(payload)))
                handler.send_header("Accept-Ranges", "bytes")
                handler.end_headers()
                return

            range_hdr = handler.headers.get("Range")
            if force_200 or not range_hdr:
                handler.send_response(200)
                handler.send_header("Content-Length", str(len(payload)))
                handler.end_headers()
                handler.wfile.write(payload)
                return

            if not range_hdr.lower().startswith("bytes=") or "-" not in range_hdr:
                handler.send_response(400)
                handler.end_headers()
                return
            span = range_hdr[6:].split("-", 1)
            start = int(span[0])
            end = int(span[1]) if span[1] else len(payload) - 1
            if start < 0 or end < start or end >= len(payload):
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{len(payload)}")
                handler.end_headers()
                return
            chunk = payload[start : end + 1]
            handler.send_response(206)
            handler.send_header("Content-Length", str(len(chunk)))
            handler.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            handler.end_headers()
            handler.wfile.write(chunk)

        class MainHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _handle(self, head_only: bool) -> None:
                cluster.record("main", self.command, self.path, self.headers)
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)

                # Oversize .zim.idx check (> 64 MiB)
                if path == "/oversize/too-big.zim.idx":
                    if head_only:
                        self.send_response(200)
                        self.send_header("Content-Length", str(64 * 1024 * 1024 + 1024))
                        self.end_headers()
                    else:
                        self.send_response(416)
                        self.end_headers()
                    return

                # Silent HTTP 200 endpoint (ignores Range)
                if path == "/silent-200/archive.zim":
                    serve_range_bytes(
                        self, cluster.archive_bytes, head_only=head_only, force_200=True
                    )
                    return

                # Redirect loop (> 5 hops)
                if path == "/redirect-loop/archive.zim":
                    self.send_response(302)
                    self.send_header("Location", f"{cluster.main_url}/redirect-loop/archive.zim")
                    self.end_headers()
                    return

                # S3/R2/B2 SigV4 path-style endpoints
                if path in ("/test-bucket/synth.zim", "/test-bucket/synth.zim.idx"):
                    auth = self.headers.get("Authorization", "")
                    if not auth.startswith("AWS4-HMAC-SHA256 Credential=AKIAUNITTEST/"):
                        self.send_response(401)
                        self.end_headers()
                        return
                    if self.headers.get("x-amz-content-sha256") != "UNSIGNED-PAYLOAD":
                        self.send_response(403)
                        self.end_headers()
                        return
                    if not self.headers.get("x-amz-date"):
                        self.send_response(403)
                        self.end_headers()
                        return
                    payload = (
                        cluster.idx_bytes if path.endswith(".idx") else cluster.archive_bytes
                    )
                    serve_range_bytes(self, payload, head_only=head_only)
                    return

                # S3 presigned URLs where HEAD returns 403 -> triggers Range 0-0 fallback
                if path in ("/presigned/synth.zim", "/presigned/synth.zim.idx"):
                    if head_only:
                        self.send_response(403)
                        self.end_headers()
                        return
                    payload = (
                        cluster.idx_bytes if path.endswith(".idx") else cluster.archive_bytes
                    )
                    serve_range_bytes(self, payload, head_only=False)
                    return

                # Google Drive endpoints
                if path.startswith("/drive/v3/files/"):
                    file_id = path.rsplit("/", 1)[-1]
                    auth = self.headers.get("Authorization", "")
                    if auth != "Bearer gdrive-drive-file-token":
                        self.send_response(401)
                        self.end_headers()
                        return
                    if file_id == "gd-quota":
                        body = json.dumps(
                            {"error": {"errors": [{"reason": "downloadQuotaExceeded"}]}}
                        ).encode("utf-8")
                        self.send_response(403)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        if not head_only:
                            self.wfile.write(body)
                        return
                    if file_id == "gd-redirect" and "alt" in qs and qs["alt"] == ["media"]:
                        self.send_response(302)
                        self.send_header("Location", f"{cluster.cdn_url}/cdn/synth.zim")
                        self.end_headers()
                        return
                    if file_id in ("gd-zim", "gd-idx", "gd-redirect"):
                        payload = cluster.idx_bytes if file_id == "gd-idx" else cluster.archive_bytes
                        if qs.get("alt") == ["media"]:
                            serve_range_bytes(self, payload, head_only=head_only)
                        else:
                            meta = json.dumps(
                                {
                                    "id": file_id,
                                    "name": "synth.zim.idx" if file_id == "gd-idx" else "synth.zim",
                                    "size": str(len(payload)),
                                }
                            ).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(meta)))
                            self.end_headers()
                            if not head_only:
                                self.wfile.write(meta)
                        return

                # OneDrive Graph Step 1 metadata endpoints
                if path in ("/v1.0/me/drive/items/od-zim", "/v1.0/me/drive/items/od-idx"):
                    auth = self.headers.get("Authorization", "")
                    if auth != "Bearer onedrive-graph-token":
                        self.send_response(401)
                        self.end_headers()
                        return
                    is_idx = path.endswith("od-idx")
                    payload = cluster.idx_bytes if is_idx else cluster.archive_bytes
                    dl_target = (
                        f"{cluster.main_url}/od-download/synth.zim.idx"
                        if is_idx
                        else f"{cluster.main_url}/od-download/synth.zim"
                    )
                    meta = json.dumps(
                        {
                            "id": "od-idx" if is_idx else "od-zim",
                            "name": "synth.zim.idx" if is_idx else "synth.zim",
                            "size": len(payload),
                            "@microsoft.graph.downloadUrl": dl_target,
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(meta)))
                    self.end_headers()
                    if not head_only:
                        self.wfile.write(meta)
                    return

                # OneDrive Step 2 downloadUrl -> must omit Authorization & 302 redirect cross-origin
                if path in ("/od-download/synth.zim", "/od-download/synth.zim.idx"):
                    if "Authorization" in self.headers:
                        self.send_response(400)
                        self.end_headers()
                        return
                    cdn_target = (
                        f"{cluster.cdn_url}/cdn/synth.zim.idx"
                        if path.endswith(".idx")
                        else f"{cluster.cdn_url}/cdn/synth.zim"
                    )
                    self.send_response(302)
                    self.send_header("Location", cdn_target)
                    self.end_headers()
                    return

                self.send_response(404)
                self.end_headers()

            def do_HEAD(self) -> None:
                self._handle(head_only=True)

            def do_GET(self) -> None:
                self._handle(head_only=False)

        class CdnHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _handle(self, head_only: bool) -> None:
                cluster.record("cdn", self.command, self.path, self.headers)
                if "Authorization" in self.headers or any(
                    k.lower().startswith("x-amz-") for k in self.headers.keys()
                ):
                    self.send_response(400)
                    self.end_headers()
                    return
                if self.path == "/cdn/synth.zim":
                    serve_range_bytes(self, cluster.archive_bytes, head_only=head_only)
                    return
                if self.path == "/cdn/synth.zim.idx":
                    serve_range_bytes(self, cluster.idx_bytes, head_only=head_only)
                    return
                self.send_response(404)
                self.end_headers()

            def do_HEAD(self) -> None:
                self._handle(head_only=True)

            def do_GET(self) -> None:
                self._handle(head_only=False)

        self._main_srv = _ThreadingHTTPServer(("127.0.0.1", self.main_port), MainHandler)
        self._cdn_srv = _ThreadingHTTPServer(("127.0.0.1", self.cdn_port), CdnHandler)
        threading.Thread(target=self._main_srv.serve_forever, daemon=True).start()
        threading.Thread(target=self._cdn_srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._main_srv:
            self._main_srv.shutdown()
            self._main_srv.server_close()
        if self._cdn_srv:
            self._cdn_srv.shutdown()
            self._cdn_srv.server_close()


@pytest.fixture(scope="module")
def synth_cloud_fixture():
    archive_bytes, idx_obj = _build_synthetic_archive_and_idx()
    idx_bytes = json.dumps(idx_obj).encode("utf-8")
    with _MockCloudCluster(archive_bytes, idx_bytes) as cluster:
        yield cluster, archive_bytes, idx_obj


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


def _find_tsc_bin() -> Path:
    candidates = [
        MOBILE_COMPANION_DIR / "node_modules" / ".bin" / "tsc",
        REPO_ROOT / "viewer" / "node_modules" / ".bin" / "tsc",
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
                common_parent / "apps" / "mobile-companion" / "node_modules" / ".bin" / "tsc",
                common_parent / "viewer" / "node_modules" / ".bin" / "tsc",
            ]
        )
    for cand in candidates:
        if cand.is_file():
            return cand
    which_tsc = shutil.which("tsc")
    if which_tsc:
        return Path(which_tsc)
    pytest.skip("TypeScript compiler (tsc) not found in node_modules or PATH")


def _compile_ts_range_client(ts_out: Path) -> None:
    tsc_bin = _find_tsc_bin()
    ts_out.mkdir(parents=True, exist_ok=True)
    node_modules_dir = tsc_bin.parent.parent
    tsconfig_path = ts_out / "tsconfig.probe.json"
    tsconfig_path.write_text(
        json.dumps(
            {
                "compilerOptions": {
                    "outDir": str(ts_out),
                    "module": "commonjs",
                    "target": "ES2022",
                    "moduleResolution": "node",
                    "esModuleInterop": True,
                    "skipLibCheck": True,
                    "baseUrl": str(node_modules_dir),
                    "paths": {"*": ["*"]},
                },
                "files": [
                    str(MOBILE_COMPANION_DIR / "src" / "cloud_auth.ts"),
                    str(MOBILE_COMPANION_DIR / "src" / "remote_range_reader.ts"),
                ],
            }
        ),
        encoding="utf-8",
    )
    tsc_res = subprocess.run(
        [str(tsc_bin), "-p", str(tsconfig_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert tsc_res.returncode == 0, f"tsc compile failed:\n{tsc_res.stderr}\n{tsc_res.stdout}"


@pytest.fixture(scope="module")
def running_sidecar(tmp_path_factory: pytest.TempPathFactory):
    if not DEFAULT_NODE_BIN.is_file():
        pytest.skip(f"nosignalmesh-node binary not built at {DEFAULT_NODE_BIN}")

    root = tmp_path_factory.mktemp("sidecar_remote")
    state_dir = root / "state"
    downloads_dir = root / "downloads"
    state_dir.mkdir()
    downloads_dir.mkdir()

    http_port = _free_port()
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
                r = requests.get(f"{base_url}/api/mesh/health", timeout=0.5)
                if r.status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                time.sleep(0.1)
        if not ready:
            if proc.poll() is None:
                proc.terminate()
            try:
                _, stderr_out = proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                _, stderr_out = proc.communicate(timeout=3)
            pytest.fail(
                f"nosignalmesh-node sidecar failed to start (rc={proc.returncode}): {stderr_out}"
            )
        yield base_url, downloads_dir
    finally:
        _stop_proc(proc)


def _assert_no_secrets_in_text(text: str, secrets: list[str]) -> None:
    for secret in secrets:
        assert secret not in text, f"Secret value leaked into HTTP response: {secret!r}"


def _verify_sliced_zim_with_libzim(zim_path: Path, expected_tiles: dict[str, bytes]) -> None:
    assert zim_path.is_file()
    raw = zim_path.read_bytes()
    assert len(raw) > 80 + 16
    assert hashlib.md5(raw[:-16]).digest() == raw[-16:], "MD5 trailer mismatch at checksumPos"

    archive = libzim.reader.Archive(zim_path)
    assert archive.check() is True, "libzim.reader.Archive.check() failed"

    for key in ("Name", "Title", "Creator", "Publisher", "Date", "Description", "Language"):
        assert archive.get_metadata(key).decode("utf-8"), f"Missing metadata {key}"

    html_item = archive.get_entry_by_path("index.html").get_item()
    assert b"<html" in bytes(html_item.content).lower()

    cfg_item = archive.get_entry_by_path("map-config.json").get_item()
    cfg = json.loads(bytes(cfg_item.content).decode("utf-8"))
    assert cfg["schema"] == "openmapzim.map-config.v1"

    for tile_path, expected_bytes in expected_tiles.items():
        item = archive.get_entry_by_path(tile_path).get_item()
        assert bytes(item.content) == expected_bytes, f"Tile payload mismatch for {tile_path}"


def test_s3_sigv4_and_presigned_coalescing_pull_and_libzim_verification(
    synth_cloud_fixture, running_sidecar, tmp_path: Path
) -> None:
    cluster, _, _ = synth_cloud_fixture
    base_url, _ = running_sidecar
    cluster.clear_records()

    s3_source = {
        "provider": "s3_compatible",
        "endpoint": cluster.main_url,
        "bucket": "test-bucket",
        "object_key": "synth.zim",
        "idx_object_key": "synth.zim.idx",
        "region": "us-east-1",
        "access_key_id": "AKIAUNITTEST",
        "secret_access_key": "super-secret-s3-key-value",
        "session_token": "temp-session-token-xyz",
        "path_style": True,
    }
    secrets = ["AKIAUNITTEST", "super-secret-s3-key-value", "temp-session-token-xyz"]

    # 1. Inspect twice (cache miss -> cache hit) and force_refresh
    r1 = requests.post(f"{base_url}/api/remote/idx/inspect", json={"source": s3_source}, timeout=5)
    assert r1.status_code == 200, r1.text
    _assert_no_secrets_in_text(r1.text, secrets)
    j1 = r1.json()
    assert j1["provider"] == "s3_compatible"
    assert j1["remote_zim_size_bytes"] == SYNTH_ARCHIVE_SIZE
    assert j1["tile_count"] == 3
    assert j1["idx_cache_hit"] is False

    r2 = requests.post(f"{base_url}/api/remote/idx/inspect", json={"source": s3_source}, timeout=5)
    assert r2.status_code == 200
    assert r2.json()["idx_cache_hit"] is True

    r3 = requests.post(
        f"{base_url}/api/remote/idx/inspect",
        json={"source": s3_source, "force_refresh": True},
        timeout=5,
    )
    assert r3.status_code == 200
    assert r3.json()["idx_cache_hit"] is False

    # 2. PACE Bullseye coalesced estimate vs uncoalesced (max_gap_bytes=0)
    lon1, lat1 = _tile_center_lon_lat(15, 5934, 12661)
    bullseye = [
        {
            "name": "Base",
            "role": "primary",
            "lon": lon1,
            "lat": lat1,
            "rings": [{"radius_mi": 5.0, "min_zoom": 15, "max_zoom": 15}],
        }
    ]
    est_coal = requests.post(
        f"{base_url}/api/remote/slice/estimate",
        json={"source": s3_source, "bullseye": bullseye},
        timeout=5,
    )
    assert est_coal.status_code == 200, est_coal.text
    _assert_no_secrets_in_text(est_coal.text, secrets)
    jc = est_coal.json()
    assert jc["selected_tile_count"] == 2
    assert jc["span_count"] == 1
    assert jc["coalesced_transfer_bytes"] < SYNTH_ARCHIVE_SIZE
    assert jc["savings_vs_full_zim_pct"] > 90.0

    est_uncoal = requests.post(
        f"{base_url}/api/remote/slice/estimate",
        json={"source": s3_source, "bullseye": bullseye, "max_gap_bytes": 0},
        timeout=5,
    )
    assert est_uncoal.status_code == 200
    assert est_uncoal.json()["span_count"] == 2

    # 3. Pull coalesced Bullseye slice via SigV4 and verify output .zim with libzim
    cluster.clear_records()
    out_sigv4 = tmp_path / "s3_sigv4_bullseye.zim"
    pull_r = requests.post(
        f"{base_url}/api/remote/slice/pull",
        json={
            "source": s3_source,
            "bullseye": bullseye,
            "out_path": str(out_sigv4),
            "title": "SigV4 Pull Test",
            "region": "us-ut-synth",
        },
        timeout=10,
    )
    assert pull_r.status_code == 200, pull_r.text
    _assert_no_secrets_in_text(pull_r.text, secrets)
    jp = pull_r.json()
    assert jp["tiles_pulled"] == 2
    assert jp["span_count"] == 1

    zim_gets = [
        rec
        for rec in cluster.get_records()
        if rec["method"] == "GET" and rec["path"] == "/test-bucket/synth.zim"
    ]
    assert len(zim_gets) == 1, f"Expected 1 coalesced HTTP 206 GET, got {len(zim_gets)}"
    assert "x-amz-security-token" in zim_gets[0]["headers"]

    _verify_sliced_zim_with_libzim(
        out_sigv4,
        {
            "tiles/terrain-rgb/15/5934/12661.webp": TILE_A,
            "tiles/terrain-rgb/15/5934/12662.webp": TILE_B,
        },
    )

    # 4. Presigned URL where HEAD returns 403 -> falls back to Range: bytes=0-0 and pulls full bbox
    presigned_source = {
        "provider": "s3_compatible",
        "presigned_url": f"{cluster.main_url}/presigned/synth.zim?X-Amz-Signature=deadbeef",
        "idx_presigned_url": f"{cluster.main_url}/presigned/synth.zim.idx?X-Amz-Signature=deadbeef",
    }
    out_presigned = tmp_path / "s3_presigned_all.zim"
    pull_pre = requests.post(
        f"{base_url}/api/remote/slice/pull",
        json={
            "source": presigned_source,
            "bbox": [-180.0, -90.0, 180.0, 90.0],
            "out_path": str(out_presigned),
        },
        timeout=10,
    )
    assert pull_pre.status_code == 200, pull_pre.text
    _assert_no_secrets_in_text(pull_pre.text, ["X-Amz-Signature=deadbeef"])
    assert pull_pre.json()["tiles_pulled"] == 3
    # Adjacent tiles (A+B) coalesce into span 1, distant tile (FAR) stays span 2
    assert pull_pre.json()["span_count"] == 2
    _verify_sliced_zim_with_libzim(
        out_presigned,
        {
            "tiles/terrain-rgb/15/5934/12661.webp": TILE_A,
            "tiles/terrain-rgb/15/5934/12662.webp": TILE_B,
            "tiles/terrain-rgb/12/100/100.png": TILE_FAR,
        },
    )


def test_google_drive_drive_file_scope_quota_and_redirect_guard(
    synth_cloud_fixture, running_sidecar, tmp_path: Path
) -> None:
    cluster, _, _ = synth_cloud_fixture
    base_url, _ = running_sidecar

    # 1. Explicitly reject restricted drive.readonly scope
    bad_scope_source = {
        "provider": "google_drive",
        "file_id": "gd-zim",
        "idx_file_id": "gd-idx",
        "api_base": cluster.main_url,
        "access_token": "gdrive-drive-file-token",
        "scope": "https://www.googleapis.com/auth/drive.readonly",
    }
    bad_resp = requests.post(
        f"{base_url}/api/remote/idx/inspect", json={"source": bad_scope_source}, timeout=5
    )
    assert bad_resp.status_code == 403
    assert bad_resp.json()["code"] == "insufficient_scope"

    # 2. Valid drive.file + 15 GB quota warning + alt=media HTTP 206 pull
    gd_source = {
        "provider": "google_drive",
        "file_id": "gd-zim",
        "idx_file_id": "gd-idx",
        "api_base": cluster.main_url,
        "access_token": "gdrive-drive-file-token",
        "scope": "https://www.googleapis.com/auth/drive.file",
        "account_plan_gb": 15,
    }
    out_gd = tmp_path / "gdrive_slice.zim"
    lon1, lat1 = _tile_center_lon_lat(15, 5934, 12661)
    pull_gd = requests.post(
        f"{base_url}/api/remote/slice/pull",
        json={
            "source": gd_source,
            "bullseye": [
                {
                    "lon": lon1,
                    "lat": lat1,
                    "rings": [{"radius_mi": 5.0, "min_zoom": 15, "max_zoom": 15}],
                }
            ],
            "out_path": str(out_gd),
        },
        timeout=10,
    )
    assert pull_gd.status_code == 200, pull_gd.text
    _assert_no_secrets_in_text(pull_gd.text, ["gdrive-drive-file-token"])
    assert pull_gd.json()["quota_warning_15gb"]
    _verify_sliced_zim_with_libzim(
        out_gd,
        {
            "tiles/terrain-rgb/15/5934/12661.webp": TILE_A,
            "tiles/terrain-rgb/15/5934/12662.webp": TILE_B,
        },
    )

    # 3. 403 downloadQuotaExceeded error surfacing
    quota_source = dict(gd_source, file_id="gd-quota")
    quota_resp = requests.post(
        f"{base_url}/api/remote/slice/estimate", json={"source": quota_source}, timeout=5
    )
    assert quota_resp.status_code == 403
    assert quota_resp.json()["code"] == "downloadQuotaExceeded"

    # 4. Cross-origin 302 redirect on Google Drive alt=media strips Authorization & preserves Range
    cluster.clear_records()
    redir_source = dict(gd_source, file_id="gd-redirect")
    out_redir = tmp_path / "gdrive_redir.zim"
    pull_redir = requests.post(
        f"{base_url}/api/remote/slice/pull",
        json={
            "source": redir_source,
            "bullseye": [
                {
                    "lon": lon1,
                    "lat": lat1,
                    "rings": [{"radius_mi": 5.0, "min_zoom": 15, "max_zoom": 15}],
                }
            ],
            "out_path": str(out_redir),
        },
        timeout=10,
    )
    assert pull_redir.status_code == 200, pull_redir.text
    cdn_recs = [r for r in cluster.get_records() if r["role"] == "cdn"]
    assert cdn_recs, "Expected cross-origin redirect to reach CDN server"
    for rec in cdn_recs:
        assert "authorization" not in rec["headers"], "Authorization leaked across 302 origin hop!"
        assert rec["headers"].get("range", "").startswith("bytes=")


def test_onedrive_two_step_download_url_and_302_redirect(
    synth_cloud_fixture, running_sidecar, tmp_path: Path
) -> None:
    cluster, _, _ = synth_cloud_fixture
    base_url, _ = running_sidecar
    cluster.clear_records()

    od_source = {
        "provider": "one_drive",
        "item_id": "od-zim",
        "idx_item_id": "od-idx",
        "graph_base": cluster.main_url,
        "access_token": "onedrive-graph-token",
        "scope": "Files.Read.Selected",
    }
    out_od = tmp_path / "onedrive_slice.zim"
    lon1, lat1 = _tile_center_lon_lat(15, 5934, 12661)
    pull_od = requests.post(
        f"{base_url}/api/remote/slice/pull",
        json={
            "source": od_source,
            "bullseye": [
                {
                    "lon": lon1,
                    "lat": lat1,
                    "rings": [{"radius_mi": 5.0, "min_zoom": 15, "max_zoom": 15}],
                }
            ],
            "out_path": str(out_od),
        },
        timeout=10,
    )
    assert pull_od.status_code == 200, pull_od.text
    _assert_no_secrets_in_text(pull_od.text, ["onedrive-graph-token"])
    _verify_sliced_zim_with_libzim(
        out_od,
        {
            "tiles/terrain-rgb/15/5934/12661.webp": TILE_A,
            "tiles/terrain-rgb/15/5934/12662.webp": TILE_B,
        },
    )

    records = cluster.get_records()
    step1 = [r for r in records if r["path"].startswith("/v1.0/me/drive/items/")]
    step2 = [r for r in records if r["path"].startswith("/od-download/")]
    cdn_hits = [r for r in records if r["role"] == "cdn"]
    assert step1 and all(
        r["headers"].get("authorization") == "Bearer onedrive-graph-token" for r in step1
    )
    assert step2 and all("authorization" not in r["headers"] for r in step2)
    assert cdn_hits and all("authorization" not in r["headers"] for r in cdn_hits)
    assert any(r["headers"].get("range", "").startswith("bytes=") for r in cdn_hits)


def test_reject_silent_http_200_redirect_loop_and_adversarial_idx_bounds(
    synth_cloud_fixture, running_sidecar, tmp_path: Path
) -> None:
    cluster, _, idx_obj = synth_cloud_fixture
    base_url, _ = running_sidecar

    # 1. Silent HTTP 200 full-file payload rejected
    bad_200_source = {
        "provider": "s3_compatible",
        "presigned_url": f"{cluster.main_url}/silent-200/archive.zim",
        "idx_presigned_url": f"{cluster.main_url}/presigned/synth.zim.idx",
    }
    resp_200 = requests.post(
        f"{base_url}/api/remote/slice/pull",
        json={"source": bad_200_source, "out_path": str(tmp_path / "never.zim")},
        timeout=5,
    )
    assert resp_200.status_code == 502
    assert resp_200.json()["code"] == "PARTIAL_CONTENT_REQUIRED"
    assert not (tmp_path / "never.zim").exists()

    # 2. > 5 redirect hops rejected
    loop_source = {
        "provider": "s3_compatible",
        "presigned_url": f"{cluster.main_url}/redirect-loop/archive.zim",
        "idx_presigned_url": f"{cluster.main_url}/presigned/synth.zim.idx",
    }
    resp_loop = requests.post(
        f"{base_url}/api/remote/slice/estimate", json={"source": loop_source}, timeout=5
    )
    assert resp_loop.status_code == 502
    assert resp_loop.json()["code"] == "REDIRECT_LIMIT_EXCEEDED"

    # 3. Oversized remote .zim.idx (> 64 MiB) rejected
    oversize_source = {
        "provider": "s3_compatible",
        "presigned_url": f"{cluster.main_url}/presigned/synth.zim",
        "idx_presigned_url": f"{cluster.main_url}/oversize/too-big.zim.idx",
    }
    resp_big = requests.post(
        f"{base_url}/api/remote/idx/inspect", json={"source": oversize_source}, timeout=5
    )
    assert resp_big.status_code == 413
    assert resp_big.json()["code"] == "REMOTE_IDX_TOO_LARGE"

    # 4. Adversarial out-of-bounds .zim.idx slices rejected BEFORE any tile Range request
    cluster.clear_records()
    bad_idx = json.loads(json.dumps(idx_obj))
    bad_idx["tiers"]["terrain-rgb"]["15/5934/12661"] = [SYNTH_ARCHIVE_SIZE - 10, 64]
    resp_oob = requests.post(
        f"{base_url}/api/remote/slice/pull",
        json={
            "source": {
                "provider": "s3_compatible",
                "presigned_url": f"{cluster.main_url}/presigned/synth.zim",
            },
            "index": bad_idx,
            "out_path": str(tmp_path / "oob.zim"),
        },
        timeout=5,
    )
    assert resp_oob.status_code == 422
    assert resp_oob.json()["code"] == "OUT_OF_BOUNDS_SLICE"
    tile_gets = [
        r
        for r in cluster.get_records()
        if r["method"] == "GET"
        and r["path"] == "/presigned/synth.zim"
        and r["headers"].get("range") != "bytes=0-0"
    ]
    assert tile_gets == [], "Out-of-bounds slice must be rejected before issuing tile Range fetches"


def test_mobile_companion_build_and_ts_range_client_contracts(
    synth_cloud_fixture, running_sidecar, tmp_path: Path
) -> None:
    cluster, _, idx_obj = synth_cloud_fixture
    base_url, _ = running_sidecar

    # 1. Verify mobile-companion TypeScript check & Vite build succeed cleanly when deps are installed
    if (MOBILE_COMPANION_DIR / "node_modules").is_dir():
        build_res = subprocess.run(
            ["npm", "run", "build"],
            cwd=str(MOBILE_COMPANION_DIR),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert build_res.returncode == 0, f"mobile-companion build failed:\n{build_res.stderr}\n{build_res.stdout}"

    # 2. Compile cloud_auth.ts & remote_range_reader.ts to tmp_path and execute Node 22 tests
    ts_out = tmp_path / "ts_out"
    _compile_ts_range_client(ts_out)

    node_script = ts_out / "verify_ts_client.cjs"
    node_script.write_text(
        f"""
const assert = require('node:assert/strict');
const auth = require('./cloud_auth.js');
const rr = require('./remote_range_reader.js');

async function main() {{
  // 1. CASA-safe Google Drive scope + 15 GB warning
  const badScope = auth.validateGoogleDriveScope('drive.readonly');
  assert.equal(badScope.valid, false);
  assert.equal(badScope.code, 'restricted_scope_disallowed');
  assert.equal(auth.validateGoogleDriveScope('https://www.googleapis.com/auth/drive.file').valid, true);
  const quotaWarn = auth.evaluateGoogleStorageQuotaWarning(15);
  assert.equal(quotaWarn.warn, true);
  assert.equal(quotaWarn.code, 'quota_warning_15gb');

  // 2. GoogleDriveRangeReader constructor rejects drive.readonly
  assert.throws(() => new rr.GoogleDriveRangeReader({{
    provider: 'google_drive',
    fileId: 'gd-zim',
    apiBase: {json.dumps(cluster.main_url)},
    accessToken: 'gdrive-drive-file-token',
    scope: 'drive.readonly',
  }}), (e) => e.code === 'restricted_scope_disallowed');

  // 3. S3RangeReader SigV4 + presigned HEAD 403 fallback
  const s3 = rr.createRemoteRangeReader({{
    provider: 's3_compatible',
    endpoint: {json.dumps(cluster.main_url)},
    bucket: 'test-bucket',
    objectKey: 'synth.zim',
    region: 'us-east-1',
    accessKeyId: 'AKIAUNITTEST',
    secretAccessKey: 'super-secret-s3-key-value',
    pathStyle: true,
  }});
  assert.equal(await s3.headSize(), {SYNTH_ARCHIVE_SIZE});
  const gotA = await s3.readRange({TILE_A_OFFSET}, {len(TILE_A)});
  assert.equal(Buffer.from(gotA).toString('utf8'), {json.dumps(TILE_A.decode('latin1'))});

  const s3Pre = rr.createRemoteRangeReader({{
    provider: 's3_compatible',
    presignedUrl: {json.dumps(cluster.main_url + '/presigned/synth.zim')},
  }});
  assert.equal(await s3Pre.headSize(), {SYNTH_ARCHIVE_SIZE});

  // 4. GoogleDriveRangeReader alt=media + 302 cross-origin auth strip
  const gd = rr.createRemoteRangeReader({{
    provider: 'google_drive',
    fileId: 'gd-redirect',
    apiBase: {json.dumps(cluster.main_url)},
    accessToken: 'gdrive-drive-file-token',
    scope: auth.GOOGLE_DRIVE_SAFE_SCOPE,
  }});
  const gotB = await gd.readRange({TILE_B_OFFSET}, {len(TILE_B)});
  assert.equal(Buffer.from(gotB).toString('utf8'), {json.dumps(TILE_B.decode('latin1'))});

  // 5. OneDriveRangeReader 2-step @microsoft.graph.downloadUrl + 302 CDN redirect
  const od = rr.createRemoteRangeReader({{
    provider: 'one_drive',
    itemId: 'od-zim',
    graphBase: {json.dumps(cluster.main_url)},
    accessToken: 'onedrive-graph-token',
    scope: auth.ONEDRIVE_SAFE_SCOPE,
  }});
  assert.equal(await od.headSize(), {SYNTH_ARCHIVE_SIZE});
  const gotOd = await od.readRange({TILE_A_OFFSET}, {len(TILE_A)});
  assert.equal(Buffer.from(gotOd).toString('utf8'), {json.dumps(TILE_A.decode('latin1'))});

  // 6. Reject silent HTTP 200 full-file payload
  const bad200 = rr.createRemoteRangeReader({{
    provider: 's3_compatible',
    presignedUrl: {json.dumps(cluster.main_url + '/silent-200/archive.zim')},
  }});
  await assert.rejects(() => bad200.readRange(0, 16), (e) => e.code === 'PARTIAL_CONTENT_REQUIRED');

  // 7. Coalescing plan matches Rust span coalescing
  const plan = rr.buildRemoteSlicePlan({{
    idx: {json.dumps(idx_obj)},
    remoteTotalSizeBytes: {SYNTH_ARCHIVE_SIZE},
    bbox: [-180, -90, 180, 90],
  }});
  assert.equal(plan.selectedTiles.length, 3);
  assert.equal(plan.spans.length, 2);

  // 8. SidecarRemoteBridge talks to live nosignalmesh-node sidecar
  const bridge = new rr.SidecarRemoteBridge({json.dumps(base_url)});
  const est = await bridge.estimateSlice({{
    source: {{
      provider: 's3_compatible',
      presignedUrl: {json.dumps(cluster.main_url + '/presigned/synth.zim')},
      idxPresignedUrl: {json.dumps(cluster.main_url + '/presigned/synth.zim.idx')},
    }},
    bbox: [-180, -90, 180, 90],
  }});
  assert.equal(est.selected_tile_count, 3);
  assert.equal(est.span_count, 2);
}}

main().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
""",
        encoding="utf-8",
    )
    node_res = subprocess.run(
        ["node", str(node_script)],
        cwd=str(ts_out),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert node_res.returncode == 0, f"TS Node verification failed:\n{node_res.stderr}\n{node_res.stdout}"
