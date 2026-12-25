"""Orthogonal adversarial & boundary regression probes for BYO Cloud Range and Seeder Leaderboard."""

from __future__ import annotations

import base64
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
import sys
import threading
import time
from typing import Any
from urllib.parse import urlparse

import libzim.reader
import pytest
import requests

from scripts.leaderboard_audit import run_audit, validate_pipeline_sink

REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_DIR = REPO_ROOT / "rust" / "openmapzim-iroh"
MOBILE_COMPANION_DIR = REPO_ROOT / "apps" / "mobile-companion"
WORKER_DIR = REPO_ROOT / "deploy" / "leaderboard-worker"
DEFAULT_NODE_BIN = Path(
    os.environ.get(
        "NOSIGNALMESH_NODE_BIN",
        str(RUST_DIR / "target" / "debug" / "nosignalmesh-node"),
    )
)

BAO_MILESTONE_BYTES = 16_384


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _tile_center_lon_lat(z: int, x: int, y: int) -> tuple[float, float]:
    n = float(1 << z)
    lon = ((x + 0.5) / n) * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 0.5) / n)))
    return lon, math.degrees(lat_rad)


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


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


def _start_sidecar(tmp_path: Path, *, name: str = "node") -> tuple[subprocess.Popen[str], str, Path, Path]:
    if not DEFAULT_NODE_BIN.is_file():
        pytest.skip(f"nosignalmesh-node binary not built at {DEFAULT_NODE_BIN}")
    root = tmp_path / name
    state_dir = root / "state"
    downloads_dir = root / "downloads"
    state_dir.mkdir(parents=True, exist_ok=True)
    downloads_dir.mkdir(parents=True, exist_ok=True)

    http_port = _free_port()
    quic_port = _free_port()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CLOUDFLARE_") and k != "OPENMAPZIM_SEED_TOKEN"
    }
    env["NOSIGNAL_ALLOW_LOOPBACK_REMOTE_FOR_TESTS"] = "1"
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
        try:
            _, stderr = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, stderr = proc.communicate(timeout=3)
        _stop_proc(proc)
        raise AssertionError(f"nosignalmesh-node failed to start (rc={proc.returncode}): {stderr}")
    return proc, base_url, state_dir, downloads_dir


def _stop_proc(proc: subprocess.Popen[str]) -> None:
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


def _verify_libzim_archive(zim_path: Path, expected_tiles: dict[str, bytes]) -> None:
    assert zim_path.is_file()
    raw = zim_path.read_bytes()
    assert len(raw) > 80 + 16
    assert hashlib.md5(raw[:-16]).digest() == raw[-16:]

    archive = libzim.reader.Archive(zim_path)
    assert archive.check() is True
    for key in ("Name", "Title", "Creator", "Publisher", "Date", "Description", "Language"):
        assert archive.get_metadata(key).decode("utf-8")
    assert b"<html" in bytes(archive.get_entry_by_path("index.html").get_item().content).lower()
    cfg = json.loads(bytes(archive.get_entry_by_path("map-config.json").get_item().content).decode("utf-8"))
    assert cfg["schema"] == "openmapzim.map-config.v1"

    for tile_path, expected_bytes in expected_tiles.items():
        item = archive.get_entry_by_path(tile_path).get_item()
        assert bytes(item.content) == expected_bytes, f"payload mismatch for {tile_path}"


# ---------------------------------------------------------------------------
# Part 1: BYO Personal Cloud `.zim.idx` HTTP `Range` Adversarial Probes
# ---------------------------------------------------------------------------


def test_byo_cloud_overlapping_unsorted_zero_length_and_u64_max_overflow(tmp_path: Path) -> None:
    """Probe overlapping/unsorted/nested spans, u64::MAX overflow, and zero-length tile indices."""
    archive_size = 256 * 1024
    buf = bytearray(archive_size)
    # Deliberately construct overlapping and nested byte intervals at non-zero offsets:
    # - Outer tile (4096..4192, 96 bytes): starts with RIFF...WEBP
    # - Nested tile (4104..4120, 16 bytes): inside outer tile
    # - Overlapping tile (4116..4164, 48 bytes): starts inside outer tile, ends inside outer tile
    # - Distant PBF tile (150000..150028, 28 bytes): separate span (> 64 KiB gap)
    outer_bytes = b"RIFF" + b"0123456789" * 9 + b"AB"
    assert len(outer_bytes) == 96
    buf[4096 : 4096 + 96] = outer_bytes
    nested_bytes = bytes(buf[4104:4120])
    overlap_bytes = bytes(buf[4116:4164])

    pbf_bytes = b"\x1a\x18PBF_LAND_TILE_14_2967_6330"
    assert len(pbf_bytes) == 28
    buf[150_000 : 150_000 + 28] = pbf_bytes

    # Unsorted key insertion order in .zim.idx
    idx_overlapping = {
        "schema": "terrazim.zim-idx.v1",
        "zim_filename": "overlap.zim",
        "size_bytes": archive_size,
        "region": "us-ut-overlap",
        "title": "Overlap Boundary Test",
        "bounds": [-113.2, 37.1, -112.8, 37.5],
        "tile_count": 4,
        "tiers": {
            "land-tiles": {
                "14/2967/6330": [150_000, 28],
            },
            "terrain-rgb": {
                "15/5934/12662": [4116, 48],
                "15/5935/12661": [4104, 16],
                "15/5934/12661": [4096, 96],
            },
        },
    }

    range_requests: list[str] = []
    lock = threading.Lock()

    class OverlapHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_HEAD(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(buf)))
            self.end_headers()

        def do_GET(self) -> None:
            rng = self.headers.get("Range", "")
            with lock:
                range_requests.append(rng)
            start_s, end_s = rng.removeprefix("bytes=").split("-", 1)
            start, end = int(start_s), int(end_s)
            chunk = bytes(buf[start : end + 1])
            self.send_response(206)
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(buf)}")
            self.end_headers()
            self.wfile.write(chunk)

    port = _free_port()
    srv = _ThreadingHTTPServer(("127.0.0.1", port), OverlapHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    proc, base_url, _, _ = _start_sidecar(tmp_path, name="overlap_sidecar")

    try:
        src = {
            "provider": "s3_compatible",
            "presigned_url": f"http://127.0.0.1:{port}/overlap.zim",
        }

        # 1. Estimate coalesces overlapping/nested tiles into a single span (4096..4192) + distant span
        est = requests.post(
            f"{base_url}/api/remote/slice/estimate",
            json={"source": src, "index": idx_overlapping},
            timeout=5,
        )
        assert est.status_code == 200, est.text
        ej = est.json()
        assert ej["selected_tile_count"] == 4
        assert ej["span_count"] == 2
        assert ej["spans"][0] == {"start": 4096, "length": 96, "tile_count": 3}
        assert ej["spans"][1] == {"start": 150_000, "length": 28, "tile_count": 1}

        # 2. Pull writes a valid multi-tile OpenZIM archive verified by libzim
        range_requests.clear()
        out_overlap = tmp_path / "overlap_out.zim"
        pull = requests.post(
            f"{base_url}/api/remote/slice/pull",
            json={"source": src, "index": idx_overlapping, "out_path": str(out_overlap)},
            timeout=10,
        )
        assert pull.status_code == 200, pull.text
        pj = pull.json()
        assert pj["tiles_pulled"] == 4
        assert pj["span_count"] == 2
        assert len(range_requests) == 2

        _verify_libzim_archive(
            out_overlap,
            {
                "tiles/terrain-rgb/15/5934/12661.webp": outer_bytes,
                "tiles/terrain-rgb/15/5935/12661.webp": nested_bytes,
                "tiles/terrain-rgb/15/5934/12662.webp": overlap_bytes,
                "land-tiles/14/2967/6330.pbf": pbf_bytes,
            },
        )

        # 3. Force max_span_bytes=50 (smaller than outer_bytes=96): nested/overlapping tiles must still extract cleanly
        range_requests.clear()
        out_split = tmp_path / "split_overlap.zim"
        pull_split = requests.post(
            f"{base_url}/api/remote/slice/pull",
            json={
                "source": src,
                "index": idx_overlapping,
                "max_span_bytes": 50,
                "out_path": str(out_split),
            },
            timeout=10,
        )
        assert pull_split.status_code == 200, pull_split.text
        assert pull_split.json()["tiles_pulled"] == 4
        assert pull_split.json()["span_count"] >= 3
        _verify_libzim_archive(
            out_split,
            {
                "tiles/terrain-rgb/15/5934/12661.webp": outer_bytes,
                "tiles/terrain-rgb/15/5935/12661.webp": nested_bytes,
                "tiles/terrain-rgb/15/5934/12662.webp": overlap_bytes,
                "land-tiles/14/2967/6330.pbf": pbf_bytes,
            },
        )

        # 4. u64::MAX and u64::MAX - 5 overflow offsets MUST fail BEFORE any tile Range request
        for overflow_off in (2**64 - 1, 2**64 - 5):
            range_requests.clear()
            bad_idx = {
                "schema": "terrazim.zim-idx.v1",
                "zim_filename": "overflow.zim",
                "size_bytes": archive_size,
                "tile_count": 1,
                "tiers": {"terrain-rgb": {"15/5934/12661": [overflow_off, 16]}},
            }
            est_ovf = requests.post(
                f"{base_url}/api/remote/slice/estimate",
                json={"source": src, "index": bad_idx},
                timeout=5,
            )
            assert est_ovf.status_code == 422, est_ovf.text
            assert est_ovf.json()["code"] == "OUT_OF_BOUNDS_SLICE"
            assert range_requests == []

            pull_ovf = requests.post(
                f"{base_url}/api/remote/slice/pull",
                json={"source": src, "index": bad_idx, "out_path": str(tmp_path / "never_ovf.zim")},
                timeout=5,
            )
            assert pull_ovf.status_code == 422, pull_ovf.text
            assert pull_ovf.json()["code"] == "OUT_OF_BOUNDS_SLICE"
            assert range_requests == []
            assert not (tmp_path / "never_ovf.zim").exists()

        # 5. Zero-length tile entries [offset, 0] are ignored by selector -> empty pull produces valid 0-tile ZIM
        zero_idx = {
            "schema": "terrazim.zim-idx.v1",
            "zim_filename": "zero_len.zim",
            "size_bytes": archive_size,
            "tile_count": 1,
            "tiers": {"terrain-rgb": {"15/5934/12661": [4096, 0]}},
        }
        range_requests.clear()
        out_zero = tmp_path / "zero_len.zim"
        pull_zero = requests.post(
            f"{base_url}/api/remote/slice/pull",
            json={"source": src, "index": zero_idx, "out_path": str(out_zero)},
            timeout=5,
        )
        assert pull_zero.status_code == 200, pull_zero.text
        assert pull_zero.json()["tiles_pulled"] == 0
        assert pull_zero.json()["span_count"] == 0
        assert range_requests == []
        _verify_libzim_archive(out_zero, {})
    finally:
        _stop_proc(proc)
        srv.shutdown()
        srv.server_close()


def test_byo_cloud_empty_tile_selection_and_ts_coalesce_bounds(tmp_path: Path) -> None:
    """Verify empty bbox selection produces a valid libzim archive and TS client rejects zero/overflow."""
    archive_size = 64 * 1024
    buf = bytearray(archive_size)
    buf[4096 : 4096 + 16] = b"RIFF_TILE_SAMPLE"
    idx_obj = {
        "schema": "terrazim.zim-idx.v1",
        "zim_filename": "empty_sel.zim",
        "size_bytes": archive_size,
        "region": "us-ut-empty",
        "title": "Empty Selection Probe",
        "tile_count": 1,
        "tiers": {"terrain-rgb": {"15/5934/12661": [4096, 16]}},
    }

    class SimpleHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_HEAD(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(archive_size))
            self.end_headers()

        def do_GET(self) -> None:
            self.send_response(206)
            self.send_header("Content-Length", "1")
            self.send_header("Content-Range", f"bytes 0-0/{archive_size}")
            self.end_headers()
            self.wfile.write(b"\x00")

    port = _free_port()
    srv = _ThreadingHTTPServer(("127.0.0.1", port), SimpleHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    proc, base_url, _, _ = _start_sidecar(tmp_path, name="empty_sidecar")

    try:
        # Bbox in the Atlantic ocean matching 0 tiles
        out_empty = tmp_path / "empty_bbox.zim"
        r = requests.post(
            f"{base_url}/api/remote/slice/pull",
            json={
                "source": {"provider": "s3_compatible", "presigned_url": f"http://127.0.0.1:{port}/a.zim"},
                "index": idx_obj,
                "bbox": [-30.0, 10.0, -20.0, 20.0],
                "out_path": str(out_empty),
            },
            timeout=5,
        )
        assert r.status_code == 200, r.text
        assert r.json()["tiles_pulled"] == 0
        _verify_libzim_archive(out_empty, {})

        # Cross-check mobile-companion TS validateSliceBounds & coalesceByteSpans
        ts_out = tmp_path / "ts_bounds"
        _compile_ts_range_client(ts_out)
        probe_js = ts_out / "probe_bounds.cjs"
        probe_js.write_text(
            """
const assert = require('node:assert/strict');
const rr = require('./remote_range_reader.js');

assert.throws(
  () => rr.validateSliceBounds([{ tier: 't', z: 15, x: 1, y: 1, offset: 4096, length: 0 }], 65536),
  (e) => e.code === 'OUT_OF_BOUNDS_SLICE',
);
assert.throws(
  () => rr.validateSliceBounds([{ tier: 't', z: 15, x: 1, y: 1, offset: Number.MAX_SAFE_INTEGER, length: 16 }], 65536),
  (e) => e.code === 'OUT_OF_BOUNDS_SLICE',
);
const spans = rr.coalesceByteSpans([
  { tier: 'terrain-rgb', z: 15, x: 1, y: 2, offset: 4116, length: 48 },
  { tier: 'terrain-rgb', z: 15, x: 1, y: 3, offset: 4104, length: 16 },
  { tier: 'terrain-rgb', z: 15, x: 1, y: 1, offset: 4096, length: 96 },
  { tier: 'land-tiles', z: 14, x: 2, y: 2, offset: 150000, length: 28 },
]);
assert.equal(spans.length, 2);
assert.equal(spans[0].start, 4096);
assert.equal(spans[0].length, 96);
assert.equal(spans[1].start, 150000);
assert.equal(spans[1].length, 28);
""",
            encoding="utf-8",
        )
        node_res = subprocess.run(
            ["node", str(probe_js)],
            cwd=str(ts_out),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert node_res.returncode == 0, node_res.stderr
    finally:
        _stop_proc(proc)
        srv.shutdown()
        srv.server_close()


def test_byo_cloud_truncated_206_mismatched_content_range_and_redirect_hops(tmp_path: Path) -> None:
    """Probe truncated 206 body, Content-Range mismatches, 5-vs-6 redirect hops, and x-amz-* stripping."""
    archive_size = 128 * 1024
    buf = bytearray(archive_size)
    tile_payload = b"RIFF" + b"TILE_PAYLOAD_BYTES_" * 4
    assert len(tile_payload) == 80
    buf[4096 : 4096 + 80] = tile_payload

    idx_obj = {
        "schema": "terrazim.zim-idx.v1",
        "zim_filename": "adversarial_http.zim",
        "size_bytes": archive_size,
        "tile_count": 1,
        "tiers": {"terrain-rgb": {"15/5934/12661": [4096, 80]}},
    }

    main_port = _free_port()
    cdn_port = _free_port()
    main_url = f"http://127.0.0.1:{main_port}"
    cdn_url = f"http://127.0.0.1:{cdn_port}"

    records: list[dict[str, Any]] = []
    lock = threading.Lock()

    def record(role: str, method: str, path: str, headers: Any) -> None:
        with lock:
            records.append(
                {
                    "role": role,
                    "method": method,
                    "path": path,
                    "headers": {k.lower(): v for k, v in headers.items()},
                }
            )

    def serve_valid_206(handler: http.server.BaseHTTPRequestHandler) -> None:
        rng = handler.headers.get("Range", "")
        start_s, end_s = rng.removeprefix("bytes=").split("-", 1)
        start, end = int(start_s), int(end_s)
        chunk = bytes(buf[start : end + 1])
        handler.send_response(206)
        handler.send_header("Content-Length", str(len(chunk)))
        handler.send_header("Content-Range", f"bytes {start}-{end}/{archive_size}")
        handler.end_headers()
        handler.wfile.write(chunk)

    class MainHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _handle(self, head_only: bool) -> None:
            path = urlparse(self.path).path
            record("main", self.command, path, self.headers)

            if head_only:
                if path.startswith("/hops/"):
                    hop = int(path.split("/")[2])
                    if hop > 0:
                        self.send_response(302)
                        self.send_header("Location", f"{main_url}/hops/{hop - 1}/archive.zim")
                        self.end_headers()
                        return
                self.send_response(200)
                self.send_header("Content-Length", str(archive_size))
                self.end_headers()
                return

            # Truncated body: Content-Range lies and claims 80 bytes, body only delivers 12 bytes
            if path == "/truncated-206":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 4096-4175/{archive_size}")
                self.send_header("Content-Length", "12")
                self.end_headers()
                self.wfile.write(tile_payload[:12])
                return

            # Mismatched Content-Range start (4097 instead of 4096)
            if path == "/mismatch-start-206":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 4097-4176/{archive_size}")
                self.send_header("Content-Length", "80")
                self.end_headers()
                self.wfile.write(tile_payload)
                return

            # Mismatched Content-Range end (4150 instead of 4175)
            if path == "/mismatch-end-206":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 4096-4150/{archive_size}")
                self.send_header("Content-Length", "55")
                self.end_headers()
                self.wfile.write(tile_payload[:55])
                return

            # Content-Range end >= total_size
            if path == "/oob-total-206":
                self.send_response(206)
                self.send_header("Content-Range", "bytes 4096-4175/4150")
                self.send_header("Content-Length", "80")
                self.end_headers()
                self.wfile.write(tile_payload)
                return

            # Redirect chains: /hops/<n>/archive.zim -> decrements down to /hops/0/archive.zim
            if path.startswith("/hops/"):
                hop = int(path.split("/")[2])
                if hop > 0:
                    self.send_response(307)
                    self.send_header("Location", f"{main_url}/hops/{hop - 1}/archive.zim")
                    self.end_headers()
                    return
                serve_valid_206(self)
                return

            # S3 SigV4 cross-origin redirect -> CDN -> bounce back to main
            if path == "/bkt/s3-redir.zim":
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("AWS4-HMAC-SHA256 "):
                    self.send_response(401)
                    self.end_headers()
                    return
                self.send_response(302)
                self.send_header("Location", f"{cdn_url}/cdn-step1.zim")
                self.end_headers()
                return

            if path == "/bounce-back.zim":
                if "Authorization" in self.headers or any(
                    k.lower().startswith("x-amz-") for k in self.headers.keys()
                ):
                    self.send_response(400)
                    self.end_headers()
                    return
                serve_valid_206(self)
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
            path = urlparse(self.path).path
            record("cdn", self.command, path, self.headers)
            if "Authorization" in self.headers or any(
                k.lower().startswith("x-amz-") for k in self.headers.keys()
            ):
                self.send_response(400)
                self.end_headers()
                return
            if path == "/cdn-step1.zim":
                self.send_response(308)
                self.send_header("Location", f"{main_url}/bounce-back.zim")
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_HEAD(self) -> None:
            self._handle(head_only=True)

        def do_GET(self) -> None:
            self._handle(head_only=False)

    main_srv = _ThreadingHTTPServer(("127.0.0.1", main_port), MainHandler)
    cdn_srv = _ThreadingHTTPServer(("127.0.0.1", cdn_port), CdnHandler)
    threading.Thread(target=main_srv.serve_forever, daemon=True).start()
    threading.Thread(target=cdn_srv.serve_forever, daemon=True).start()
    proc, base_url, _, _ = _start_sidecar(tmp_path, name="http_adv_sidecar")

    try:
        # 1. Truncated 206 & Content-Range mismatches
        for endpoint, expected_status, expected_code in (
            ("/truncated-206", 502, "INVALID_CONTENT_RANGE"),
            ("/mismatch-start-206", 502, "INVALID_CONTENT_RANGE"),
            ("/mismatch-end-206", 502, "INVALID_CONTENT_RANGE"),
            ("/oob-total-206", 422, "OUT_OF_BOUNDS_SLICE"),
        ):
            out_bad = tmp_path / f"bad_{endpoint.strip('/')}.zim"
            r = requests.post(
                f"{base_url}/api/remote/slice/pull",
                json={
                    "source": {"provider": "s3_compatible", "presigned_url": f"{main_url}{endpoint}"},
                    "index": idx_obj,
                    "out_path": str(out_bad),
                },
                timeout=5,
            )
            assert r.status_code == expected_status, f"{endpoint}: {r.status_code} {r.text}"
            assert r.json()["code"] == expected_code
            assert not out_bad.exists()

        # 2. Exactly 5 redirect hops MUST succeed and preserve Range on every hop
        records.clear()
        out_5 = tmp_path / "hops_5.zim"
        r5 = requests.post(
            f"{base_url}/api/remote/slice/pull",
            json={
                "source": {"provider": "s3_compatible", "presigned_url": f"{main_url}/hops/5/archive.zim"},
                "index": idx_obj,
                "out_path": str(out_5),
            },
            timeout=5,
        )
        assert r5.status_code == 200, r5.text
        _verify_libzim_archive(out_5, {"tiles/terrain-rgb/15/5934/12661.webp": tile_payload})
        get_hops = [rec for rec in records if rec["method"] == "GET"]
        assert len(get_hops) == 6  # initial + 5 redirects
        assert all(rec["headers"].get("range") == "bytes=4096-4175" for rec in get_hops)

        # 3. 6 redirect hops MUST fail with 502 REDIRECT_LIMIT_EXCEEDED
        r6 = requests.post(
            f"{base_url}/api/remote/slice/pull",
            json={
                "source": {"provider": "s3_compatible", "presigned_url": f"{main_url}/hops/6/archive.zim"},
                "index": idx_obj,
                "out_path": str(tmp_path / "hops_6.zim"),
            },
            timeout=5,
        )
        assert r6.status_code == 502
        assert r6.json()["code"] == "REDIRECT_LIMIT_EXCEEDED"
        assert not (tmp_path / "hops_6.zim").exists()

        # 4. S3 SigV4 cross-origin redirect strips Authorization & x-amz-* (even after bounce-back)
        records.clear()
        out_s3 = tmp_path / "s3_sigv4_redir.zim"
        r_s3 = requests.post(
            f"{base_url}/api/remote/slice/pull",
            json={
                "source": {
                    "provider": "s3_compatible",
                    "endpoint": main_url,
                    "bucket": "bkt",
                    "object_key": "s3-redir.zim",
                    "region": "us-east-1",
                    "access_key_id": "AKIAADVERSARIAL",
                    "secret_access_key": "secret-adversarial-key",
                    "session_token": "tok-session-adv",
                    "path_style": True,
                },
                "index": idx_obj,
                "out_path": str(out_s3),
            },
            timeout=5,
        )
        assert r_s3.status_code == 200, r_s3.text
        _verify_libzim_archive(out_s3, {"tiles/terrain-rgb/15/5934/12661.webp": tile_payload})

        cdn_recs = [rec for rec in records if rec["role"] == "cdn"]
        bounce_recs = [rec for rec in records if rec["path"] == "/bounce-back.zim"]
        assert cdn_recs and bounce_recs
        for rec in cdn_recs + bounce_recs:
            assert "authorization" not in rec["headers"]
            assert not any(k.startswith("x-amz-") for k in rec["headers"].keys())
            if rec["method"] == "GET":
                assert rec["headers"].get("range") == "bytes=4096-4175"

        # 5. Cross-check TS S3RangeReader on truncated 206, 5-vs-6 redirect hops, and SigV4 header strip
        ts_out = tmp_path / "ts_http_adv"
        _compile_ts_range_client(ts_out)
        ts_probe = ts_out / "probe_http_adv.cjs"
        ts_probe.write_text(
            f"""
const assert = require('node:assert/strict');
const rr = require('./remote_range_reader.js');

async function main() {{
  for (const path of ['/truncated-206', '/mismatch-start-206', '/mismatch-end-206']) {{
    const r = rr.createRemoteRangeReader({{
      provider: 's3_compatible',
      presignedUrl: {json.dumps(main_url)} + path,
    }});
    await assert.rejects(() => r.readRange(4096, 80), (e) => e.code === 'INVALID_CONTENT_RANGE');
  }}

  const ok5 = rr.createRemoteRangeReader({{
    provider: 's3_compatible',
    presignedUrl: {json.dumps(main_url + '/hops/5/archive.zim')},
  }});
  const got5 = await ok5.readRange(4096, 80);
  assert.equal(got5.byteLength, 80);

  const fail6 = rr.createRemoteRangeReader({{
    provider: 's3_compatible',
    presignedUrl: {json.dumps(main_url + '/hops/6/archive.zim')},
  }});
  await assert.rejects(() => fail6.readRange(4096, 80), (e) => e.code === 'REDIRECT_LIMIT_EXCEEDED');

  const sigv4 = rr.createRemoteRangeReader({{
    provider: 's3_compatible',
    endpoint: {json.dumps(main_url)},
    bucket: 'bkt',
    objectKey: 's3-redir.zim',
    region: 'us-east-1',
    accessKeyId: 'AKIAADVERSARIAL',
    secretAccessKey: 'secret-adversarial-key',
    sessionToken: 'tok-session-adv',
    pathStyle: true,
  }});
  const gotSig = await sigv4.readRange(4096, 80);
  assert.equal(gotSig.byteLength, 80);
}}

main().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
""",
            encoding="utf-8",
        )
        node_res = subprocess.run(
            ["node", str(ts_probe)],
            cwd=str(ts_out),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert node_res.returncode == 0, node_res.stderr
    finally:
        _stop_proc(proc)
        main_srv.shutdown()
        main_srv.server_close()
        cdn_srv.shutdown()
        cdn_srv.server_close()


# ---------------------------------------------------------------------------
# Part 2: Seeder Leaderboard Cryptographic & Anti-Cheat Boundary Probes
# ---------------------------------------------------------------------------


def _sign_nsr1_with_rust_key(
    *,
    secret_hex: str,
    seeder_lid_hex: str,
    downloader_lid_hex: str,
    pack_root_hex: str,
    verified_bytes: int,
    hour_epoch: int,
) -> dict[str, Any]:
    """Use a Rust-generated Ed25519 key from leaderboard_key.json to sign a 140 B NSR1 frame."""
    js = r"""
import fs from 'node:fs';
import path from 'node:path';
import { createPrivateKey, sign } from 'node:crypto';
import { stripTypeScriptTypes } from 'node:module';

const input = JSON.parse(process.argv[1]);
const tsSrc = fs.readFileSync(path.join(input.workerDir, 'src', 'index.ts'), 'utf8');
const jsSrc = stripTypeScriptTypes(tsSrc, { mode: 'strip' });
const worker = await import(`data:text/javascript;base64,${Buffer.from(jsSrc, 'utf8').toString('base64')}`);

const pkcs8Prefix = Buffer.from('302e020100300506032b657004220420', 'hex');
const seed = Buffer.from(input.secretHex, 'hex');
const privKey = createPrivateKey({ key: Buffer.concat([pkcs8Prefix, seed]), format: 'der', type: 'pkcs8' });

const seederLidBytes = worker.hexToBytes(input.seederLidHex);
const dlLidBytes = worker.hexToBytes(input.downloaderLidHex);
const packRootBytes = worker.hexToBytes(input.packRootHex);

const unsigned = worker.buildReceiptFrame({
  seederLid: seederLidBytes,
  downloaderLid: dlLidBytes,
  packBlake3Root: packRootBytes,
  verifiedBytes: BigInt(input.verifiedBytes),
  hourEpoch: BigInt(input.hourEpoch),
  signature: new Uint8Array(64),
});
const sig = new Uint8Array(sign(null, unsigned.subarray(0, 76), privKey));
const frame = worker.buildReceiptFrame({
  seederLid: seederLidBytes,
  downloaderLid: dlLidBytes,
  packBlake3Root: packRootBytes,
  verifiedBytes: BigInt(input.verifiedBytes),
  hourEpoch: BigInt(input.hourEpoch),
  signature: sig,
});
process.stdout.write(JSON.stringify({
  frame_hex: worker.bytesToHex(frame),
  frame_b64: Buffer.from(frame).toString('base64'),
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
                    "secretHex": secret_hex,
                    "seederLidHex": seeder_lid_hex,
                    "downloaderLidHex": downloader_lid_hex,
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


def _derive_worker_lid_and_callsign(pubkey_hex: str) -> tuple[str, str]:
    js = r"""
import fs from 'node:fs';
import path from 'node:path';
import { stripTypeScriptTypes } from 'node:module';

const input = JSON.parse(process.argv[1]);
const tsSrc = fs.readFileSync(path.join(input.workerDir, 'src', 'index.ts'), 'utf8');
const jsSrc = stripTypeScriptTypes(tsSrc, { mode: 'strip' });
const worker = await import(`data:text/javascript;base64,${Buffer.from(jsSrc, 'utf8').toString('base64')}`);
const pk = worker.hexToBytes(input.pubkeyHex);
const lid = worker.deriveLidBytes(pk);
process.stdout.write(JSON.stringify({
  lid: worker.bytesToHex(lid),
  callsign: worker.deriveCallsign(lid),
}));
"""
    res = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            js,
            json.dumps({"workerDir": str(WORKER_DIR), "pubkeyHex": pubkey_hex}),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    out = json.loads(res.stdout)
    return out["lid"], out["callsign"]


def test_cross_verify_rust_receipt_and_claim_sign_with_worker_boundaries(tmp_path: Path) -> None:
    """Cross-verify Rust NSR1 frames & claim-sign against Worker /v1/receipts/batch & /v1/claim/verify."""
    if not DEFAULT_NODE_BIN.is_file():
        pytest.skip(f"nosignalmesh-node binary not built at {DEFAULT_NODE_BIN}")

    # 1. Start Worker HTTP bridge backed by node:sqlite
    worker_port = _free_port()
    bridge_js = tmp_path / "worker_bridge.mjs"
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
  DAILY_ASN_SALT: 'challenger-test-salt-abcdef0123456789',
  ENVIRONMENT: 'test',
  MAX_RECEIPTS_PER_BATCH: '256',
  CLAIM_CHALLENGE_TTL_S: '600',
  RECEIPT_PIPELINE: {{ async send() {{}} }},
}};

const srv = http.createServer(async (req, res) => {{
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const body = Buffer.concat(chunks);
  const request = new Request(`http://127.0.0.1:{worker_port}${{req.url}}`, {{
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
    worker_url = f"http://127.0.0.1:{worker_port}"

    node_proc: subprocess.Popen[str] | None = None
    try:
        # 2. Generate two isolated Rust identities (seeder sidecar + downloader CLI state)
        dl_state = tmp_path / "dl_state"
        dl_state.mkdir()
        subprocess.run(
            [
                str(DEFAULT_NODE_BIN),
                "claim-sign",
                "init-dl",
                "--handle",
                "Downloader_Node1",
                "--state-dir",
                str(dl_state),
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        dl_key = json.loads((dl_state / "leaderboard_key.json").read_text(encoding="utf-8"))

        alt_state = tmp_path / "alt_state"
        alt_state.mkdir()
        subprocess.run(
            [
                str(DEFAULT_NODE_BIN),
                "claim-sign",
                "init-alt",
                "--handle",
                "Alt_Node2",
                "--state-dir",
                str(alt_state),
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        alt_key = json.loads((alt_state / "leaderboard_key.json").read_text(encoding="utf-8"))

        node_proc, base_url, node_state, _ = _start_sidecar(tmp_path, name="lb_seeder")

        assert worker_proc.stdout and worker_proc.stdout.readline().strip() == "READY"
        pol = requests.put(
            f"{base_url}/sidecar/policy",
            json={
                "network_mode": "internet_mesh",
                "relay_mode": "default",
                "leaderboard_opt_in": True,
            },
            timeout=5,
        )
        assert pol.status_code == 200
        seeder_key = json.loads((node_state / "leaderboard_key.json").read_text(encoding="utf-8"))
        seeder_lid = seeder_key["lid"]
        seeder_pub = seeder_key["leaderboard_pubkey"]

        # Verify Rust <-> Worker BLAKE3 LID & callsign parity
        w_seeder_lid, w_seeder_cs = _derive_worker_lid_and_callsign(seeder_pub)
        assert w_seeder_lid == seeder_lid
        assert w_seeder_cs == seeder_key["callsign"]
        w_dl_lid, w_dl_cs = _derive_worker_lid_and_callsign(dl_key["leaderboard_pubkey"])
        assert w_dl_lid == dl_key["lid"]
        assert w_dl_cs == dl_key["callsign"]

        pack_a = "1a" * 32
        pack_b = "2b" * 32

        # Helper to build frame signed by Rust downloader key
        def make_frame(
            *,
            s_lid: str = seeder_lid,
            d_lid: str = dl_key["lid"],
            secret: str = dl_key["secret_hex"],
            p_root: str = pack_a,
            vbytes: int = BAO_MILESTONE_BYTES,
            epoch: int = 500_000,
        ) -> dict[str, Any]:
            return _sign_nsr1_with_rust_key(
                secret_hex=secret,
                seeder_lid_hex=s_lid,
                downloader_lid_hex=d_lid,
                pack_root_hex=p_root,
                verified_bytes=vbytes,
                hour_epoch=epoch,
            )

        # Boundary 1: verified_bytes = 0 -> rejected by both Rust sidecar and Worker
        f_zero = make_frame(vbytes=0, epoch=500_001)
        assert (
            requests.post(
                f"{base_url}/api/leaderboard/receipt",
                json={"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_hex": f_zero["frame_hex"]},
                timeout=5,
            ).status_code
            == 422
        )
        w_zero = requests.post(
            f"{worker_url}/v1/receipts/batch",
            json={
                "seeder_pubkey": seeder_pub,
                "receipts": [{"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_b64": f_zero["frame_b64"]}],
            },
            timeout=5,
        ).json()
        assert w_zero["rejected"] == 1
        assert w_zero["results"][0]["reason"] == "unaligned_bao_milestone"

        # Boundary 2: verified_bytes = 16383 (non-16KiB) -> rejected by both Rust and Worker
        f_16383 = make_frame(vbytes=16383, epoch=500_002)
        assert (
            requests.post(
                f"{base_url}/api/leaderboard/receipt",
                json={"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_hex": f_16383["frame_hex"]},
                timeout=5,
            ).status_code
            == 422
        )
        w_16383 = requests.post(
            f"{worker_url}/v1/receipts/batch",
            json={
                "seeder_pubkey": seeder_pub,
                "receipts": [{"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_b64": f_16383["frame_b64"]}],
            },
            timeout=5,
        ).json()
        assert w_16383["rejected"] == 1
        assert w_16383["results"][0]["reason"] == "unaligned_bao_milestone"

        # Boundary 3: verified_bytes = 16384 (exact 16 KiB) -> accepted in Rust, flushed to Worker -> accepted
        f_16384 = make_frame(vbytes=16384, epoch=500_003)
        q_ok = requests.post(
            f"{base_url}/api/leaderboard/receipt",
            json={
                "downloader_pubkey": dl_key["leaderboard_pubkey"],
                "receipt_frame_hex": f_16384["frame_hex"],
                "pack_size_bytes": 32768,
            },
            timeout=5,
        )
        assert q_ok.status_code == 200, q_ok.text
        flush_ok = requests.post(
            f"{base_url}/api/leaderboard/receipts/flush",
            json={"endpoint_url": worker_url},
            timeout=5,
        )
        assert flush_ok.status_code == 200, flush_ok.text
        assert flush_ok.json()["accepted"] == 1

        # Boundary 4: bit-flipped byte in frame[0..76] (offset 68 = hour_epoch) and sig_downloader (offset 76, 139)
        raw_valid = bytearray(base64.b64decode(f_16384["frame_b64"]))
        for flip_pos, expected_reason in (
            (32, "invalid_signature"),   # pack_blake3_root inside frame[0..76]
            (68, "invalid_signature"),   # hour_epoch inside frame[0..76]
            (76, "invalid_signature"),   # first byte of sig_downloader
            (139, "invalid_signature"),  # last byte of sig_downloader
        ):
            tampered = bytearray(raw_valid)
            tampered[flip_pos] ^= 0x01
            tampered_hex = bytes(tampered).hex()
            tampered_b64 = base64.b64encode(bytes(tampered)).decode("ascii")
            assert (
                requests.post(
                    f"{base_url}/api/leaderboard/receipt",
                    json={"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_hex": tampered_hex},
                    timeout=5,
                ).status_code
                == 422
            )
            wt = requests.post(
                f"{worker_url}/v1/receipts/batch",
                json={
                    "seeder_pubkey": seeder_pub,
                    "receipts": [{"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_b64": tampered_b64}],
                },
                timeout=5,
            ).json()
            assert wt["rejected"] == 1
            assert wt["results"][0]["reason"] == expected_reason

        # Boundary 5: seeder_lid == downloader_lid (self-seeding signed by seeder key) -> rejected
        f_self = make_frame(
            s_lid=seeder_lid,
            d_lid=seeder_lid,
            secret=seeder_key["secret_hex"],
            epoch=500_004,
        )
        assert (
            requests.post(
                f"{base_url}/api/leaderboard/receipt",
                json={"downloader_pubkey": seeder_pub, "receipt_frame_hex": f_self["frame_hex"]},
                timeout=5,
            ).status_code
            == 422
        )
        w_self = requests.post(
            f"{worker_url}/v1/receipts/batch",
            json={
                "seeder_pubkey": seeder_pub,
                "receipts": [{"downloader_pubkey": seeder_pub, "receipt_frame_b64": f_self["frame_b64"]}],
            },
            timeout=5,
        ).json()
        assert w_self["rejected"] == 1
        assert w_self["results"][0]["reason"] == "self_seeding_forbidden"

        # Boundary 6: wrong downloader_pubkey for downloader_lid -> rejected with downloader_lid_mismatch
        assert (
            requests.post(
                f"{base_url}/api/leaderboard/receipt",
                json={"downloader_pubkey": alt_key["leaderboard_pubkey"], "receipt_frame_hex": f_16384["frame_hex"]},
                timeout=5,
            ).status_code
            == 422
        )
        w_wrong_pk = requests.post(
            f"{worker_url}/v1/receipts/batch",
            json={
                "seeder_pubkey": seeder_pub,
                "receipts": [{"downloader_pubkey": alt_key["leaderboard_pubkey"], "receipt_frame_b64": f_16384["frame_b64"]}],
            },
            timeout=5,
        ).json()
        assert w_wrong_pk["rejected"] == 1
        assert w_wrong_pk["results"][0]["reason"] == "downloader_lid_mismatch"

        # Boundary 7: pack_caps 1x exact boundary (pack_a already has 16384 of 32768 credited)
        # +16384 hits exact 1x cap (32768) -> accepted; subsequent +16384 -> rejected pack_cap_exceeded
        f_exact = make_frame(p_root=pack_a, vbytes=16384, epoch=500_010)
        f_over = make_frame(p_root=pack_a, vbytes=16384, epoch=500_011)
        cap_exact = requests.post(
            f"{worker_url}/v1/receipts/batch",
            json={
                "seeder_pubkey": seeder_pub,
                "receipts": [
                    {
                        "downloader_pubkey": dl_key["leaderboard_pubkey"],
                        "receipt_frame_b64": f_exact["frame_b64"],
                        "pack_size_bytes": 32768,
                    },
                    {
                        "downloader_pubkey": dl_key["leaderboard_pubkey"],
                        "receipt_frame_b64": f_over["frame_b64"],
                        "pack_size_bytes": 32768,
                    },
                ],
            },
            timeout=5,
        ).json()
        assert cap_exact["accepted"] == 1 and cap_exact["rejected"] == 1
        assert cap_exact["results"][0] == {"index": 0, "status": "accepted", "credited_bytes": 16384}
        assert cap_exact["results"][1] == {"index": 1, "status": "rejected", "reason": "pack_cap_exceeded"}

        # Pack B: 16384 accepted, then 32768 clamped to remaining 16384, then +16384 rejected
        fb_1 = make_frame(p_root=pack_b, vbytes=16384, epoch=500_020)
        fb_2 = make_frame(p_root=pack_b, vbytes=32768, epoch=500_021)
        fb_3 = make_frame(p_root=pack_b, vbytes=16384, epoch=500_022)
        cap_clamp = requests.post(
            f"{worker_url}/v1/receipts/batch",
            json={
                "seeder_pubkey": seeder_pub,
                "receipts": [
                    {"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_b64": fb_1["frame_b64"], "pack_size_bytes": 32768},
                    {"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_b64": fb_2["frame_b64"], "pack_size_bytes": 32768},
                    {"downloader_pubkey": dl_key["leaderboard_pubkey"], "receipt_frame_b64": fb_3["frame_b64"], "pack_size_bytes": 32768},
                ],
            },
            timeout=5,
        ).json()
        assert cap_clamp["accepted"] == 2 and cap_clamp["rejected"] == 1
        assert cap_clamp["results"][0]["credited_bytes"] == 16384
        assert cap_clamp["results"][1]["credited_bytes"] == 16384
        assert cap_clamp["results"][2]["reason"] == "pack_cap_exceeded"

        # 3. Cross-verify nosignalmesh-node claim-sign directly against /v1/claim/verify
        ch = requests.get(f"{worker_url}/v1/claim/challenge", timeout=5).json()
        nonce = ch["nonce"]
        signed_claim = json.loads(
            subprocess.run(
                [
                    str(DEFAULT_NODE_BIN),
                    "claim-sign",
                    nonce,
                    "--handle",
                    "Trail_Node-99",
                    "--state-dir",
                    str(node_state),
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout
        )

        # Negative probes before consuming nonce
        bad_handle = dict(signed_claim, handle="Trail_Node-00")
        assert requests.post(f"{worker_url}/v1/claim/verify", json=bad_handle, timeout=5).status_code == 401

        bad_pub = dict(signed_claim, leaderboard_pubkey=dl_key["leaderboard_pubkey"])
        assert requests.post(f"{worker_url}/v1/claim/verify", json=bad_pub, timeout=5).status_code == 401

        sig_flipped = bytearray.fromhex(signed_claim["signature"])
        sig_flipped[0] ^= 0x01
        bad_sig = dict(signed_claim, signature=bytes(sig_flipped).hex())
        assert requests.post(f"{worker_url}/v1/claim/verify", json=bad_sig, timeout=5).status_code == 401

        bad_nonce = dict(signed_claim, nonce="nonexistent-nonce-0000")
        assert requests.post(f"{worker_url}/v1/claim/verify", json=bad_nonce, timeout=5).status_code == 404

        # Valid claim-sign succeeds and binds handle; replay returns 409
        ok_claim = requests.post(f"{worker_url}/v1/claim/verify", json=signed_claim, timeout=5)
        assert ok_claim.status_code == 200, ok_claim.text
        assert ok_claim.json()["seeder_lid"] == seeder_lid
        assert requests.post(f"{worker_url}/v1/claim/verify", json=signed_claim, timeout=5).status_code == 409

        lb = requests.get(f"{worker_url}/v1/leaderboard", timeout=5).json()
        entry = next(e for e in lb["entries"] if e["seeder_lid"] == seeder_lid)
        assert entry["claimed_handle"] == "Trail_Node-99"
        assert entry["verified_bytes_total"] == 65536
    finally:
        if node_proc is not None:
            _stop_proc(node_proc)
        _stop_proc(worker_proc)


def test_leaderboard_audit_ring_triangle_sybil_and_zero_pii_enforcement(tmp_path: Path) -> None:
    """Probe audit.sql on 2-node ring, 3-node triangle, ASN Sybil boundary, and sink zero-PII enforcement."""
    pack = "42" * 32
    healthy = "10" * 12
    ring_a, ring_b = "20" * 12, "21" * 12
    tri_1, tri_2, tri_3 = "30" * 12, "31" * 12, "32" * 12
    sybil_target = "40" * 12
    asn_ok_target = "50" * 12

    records: list[dict[str, Any]] = [
        # Healthy seeder: 3 distinct downloaders across 3 ASNs, <= 60% share, within 1x cap
        {"seeder_lid": healthy, "downloader_lid": "a1" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600000, "asn_hmac": "asn_h1"},
        {"seeder_lid": healthy, "downloader_lid": "a2" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600000, "asn_hmac": "asn_h2"},
        {"seeder_lid": healthy, "downloader_lid": "a3" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600000, "asn_hmac": "asn_h3"},
        # Disguised 2-node reciprocal ring A <-> B (even with 3 extra external downloaders so share <= 0.25)
        {"seeder_lid": ring_a, "downloader_lid": ring_b, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600001, "asn_hmac": "asn_r1"},
        {"seeder_lid": ring_a, "downloader_lid": "b1" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600001, "asn_hmac": "asn_r2"},
        {"seeder_lid": ring_a, "downloader_lid": "b2" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600001, "asn_hmac": "asn_r3"},
        {"seeder_lid": ring_a, "downloader_lid": "b3" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600001, "asn_hmac": "asn_r4"},
        {"seeder_lid": ring_b, "downloader_lid": ring_a, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600002, "asn_hmac": "asn_r5"},
        {"seeder_lid": ring_b, "downloader_lid": "b4" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600002, "asn_hmac": "asn_r6"},
        {"seeder_lid": ring_b, "downloader_lid": "b5" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600002, "asn_hmac": "asn_r7"},
        {"seeder_lid": ring_b, "downloader_lid": "b6" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600002, "asn_hmac": "asn_r8"},
        # Pure 3-node closed-loop triangle: T1 -> T2 -> T3 -> T1
        {"seeder_lid": tri_1, "downloader_lid": tri_2, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600003, "asn_hmac": "asn_t1"},
        {"seeder_lid": tri_2, "downloader_lid": tri_3, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600003, "asn_hmac": "asn_t2"},
        {"seeder_lid": tri_3, "downloader_lid": tri_1, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600003, "asn_hmac": "asn_t3"},
        # Single-ASN Sybil boundary: 2 downloaders on asn_pair_ok (NOT flagged), 3 on asn_sybil_3 (FLAGGED)
        {"seeder_lid": asn_ok_target, "downloader_lid": "c1" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600004, "asn_hmac": "asn_pair_ok"},
        {"seeder_lid": asn_ok_target, "downloader_lid": "c2" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600004, "asn_hmac": "asn_pair_ok"},
        {"seeder_lid": asn_ok_target, "downloader_lid": "c3" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600004, "asn_hmac": "asn_pair_other"},
        {"seeder_lid": sybil_target, "downloader_lid": "d1" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600005, "asn_hmac": "asn_sybil_3"},
        {"seeder_lid": sybil_target, "downloader_lid": "d2" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600005, "asn_hmac": "asn_sybil_3"},
        {"seeder_lid": sybil_target, "downloader_lid": "d3" * 12, "pack_blake3_root": pack, "pack_size_bytes": 131072, "verified_bytes": 16384, "hour_epoch": 600005, "asn_hmac": "asn_sybil_3"},
    ]

    report = run_audit(records, engine="sqlite3")
    assert report["clean"] is False

    flagged_clusters = {row["seeder_lid"]: row for row in report["findings"]["closed_loop_clusters"]}
    assert healthy not in flagged_clusters
    assert asn_ok_target not in flagged_clusters
    assert ring_a in flagged_clusters and flagged_clusters[ring_a]["has_reciprocal_pair"] == 1
    assert ring_b in flagged_clusters and flagged_clusters[ring_b]["has_reciprocal_pair"] == 1
    assert tri_1 in flagged_clusters and tri_2 in flagged_clusters and tri_3 in flagged_clusters

    sybil_rows = report["findings"]["sybil_asn_bursts"]
    sybil_asns = {row["asn_hmac"] for row in sybil_rows}
    assert "asn_sybil_3" in sybil_asns
    assert "asn_pair_ok" not in sybil_asns

    # CLI --fail-on-findings exits 2 when findings exist
    fixture_path = tmp_path / "audit_records.json"
    fixture_path.write_text(json.dumps(records), encoding="utf-8")
    cli_res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "leaderboard_audit.py"),
            "--input",
            str(fixture_path),
            "--fail-on-findings",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert cli_res.returncode == 2

    # Zero-PII enforcement on pipeline_sink.json
    base_sink = json.loads((WORKER_DIR / "pipeline_sink.json").read_text(encoding="utf-8"))
    for forbidden_col in (
        "ip",
        "ip_address",
        "client_ip",
        "remote_addr",
        "endpoint_id",
        "shipping_address",
        "email",
        "name",
        "phone",
    ):
        bad_sink = json.loads(json.dumps(base_sink))
        bad_sink["columns"].append({"name": forbidden_col, "type": "string", "nullable": True})
        sink_p = tmp_path / f"bad_sink_{forbidden_col}.json"
        sink_p.write_text(json.dumps(bad_sink), encoding="utf-8")
        with pytest.raises(ValueError, match="forbidden PII"):
            validate_pipeline_sink(sink_p)

        # Telemetry record carrying PII field must also be rejected
        with pytest.raises(ValueError, match="forbidden PII"):
            run_audit([dict(records[0], **{forbidden_col: "redacted-test-value"})])

    bad_raw_ip = json.loads(json.dumps(base_sink))
    bad_raw_ip["privacy_invariants"]["raw_ip_persisted"] = True
    bad_raw_ip_p = tmp_path / "bad_raw_ip.json"
    bad_raw_ip_p.write_text(json.dumps(bad_raw_ip), encoding="utf-8")
    with pytest.raises(ValueError, match="raw_ip_persisted"):
        validate_pipeline_sink(bad_raw_ip_p)
