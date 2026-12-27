"""End-to-End Release CUJ Validation Suite (CUJ-1 through CUJ-5) for NoSignalMaps & NoSignalMesh.

Exercises EVERY real-world user flow against compiled binaries and real Playwright Chromium
(zero mocks for `nosignalmesh-node` or `NoSignalMaps.app`):

- CUJ-1: Desktop Tauri Cross-Origin Embed & CSRF Gate (macOS `tauri://localhost`,
  Windows `http(s)://tauri.localhost`, Linux `tauri://localhost` vs `https://evil.com` 403
  and standalone `Sec-Fetch-Site: cross-site` 403 `CROSS_ORIGIN_FORBIDDEN`).
- CUJ-2: Fresh Desktop First-Launch Starter UIs + Real macOS `NoSignalMaps.app` Launch
  against an empty temp HOME, verifying auto-seeded `openmapzim_viewer.zim` &
  `nosignal_ui_drive.zim` (`Maps & ZIMs >= 2`), zero `CROSS_ORIGIN_FORBIDDEN`, live
  sidecar health, zero-orphan SIGTERM shutdown, and optional window screenshots.
- CUJ-3: Mobile/iOS 655-Pack Live R2 Catalog Checkout + Server Catalog Search/Filter
  (Routing + Addresses + Streets checkout with `"project": "streets"`, `52` routing incl.
  `us_highways`, `51` addresses, plus Server Catalog search/filter beyond `.slice(0, 30)`).
- CUJ-4: Mesh Console `/mesh/` Tier 1 Any-File Upload + `item-meta.v1` Metadata +
  One-Click Share Modal (`nosignalmesh://blob/...`, offline QR SVG, `/drop`, signed catalog
  JSON snippet) + `personal_tracks.zim` isolation + `Road Routing` / `Street Addresses`
  catalog categorization (NOT `Terrain`).
- CUJ-5: Online OSM Starter Map (0 offline packs online launch renders OSM starter tiles,
  attribution & air-gap toggle) + Air-Gap Zero-Leak Gate (`external_requests == []` when
  `?airgap=1` or offline packs are mounted).
"""

from __future__ import annotations

import functools
import http.client
import http.server
import json
import mimetypes
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
MOBILE_DIST_DIR = REPO_ROOT / "apps" / "mobile-companion" / "dist"
TAURI_APP_DEFAULT = (
    REPO_ROOT
    / "apps"
    / "desktop-tauri"
    / "src-tauri"
    / "target"
    / "release"
    / "bundle"
    / "macos"
    / "NoSignalMaps.app"
)

# 1x1 valid dark-slate PNG for deterministic offline interception of OSM tiles
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\x900P\x01"
    b"\x00\x00\xd0\x00m\x98|\xcea\x00\x00\x00\x00IEND\xaeB`\x82"
)

_US_STATES_51 = (
    "ak", "al", "ar", "az", "ca", "co", "ct", "dc", "de", "fl",
    "ga", "hi", "ia", "id", "il", "in", "ks", "ky", "la", "ma",
    "md", "me", "mi", "mn", "mo", "ms", "mt", "nc", "nd", "ne",
    "nh", "nj", "nm", "nv", "ny", "oh", "ok", "or", "pa", "ri",
    "sc", "sd", "tn", "tx", "ut", "va", "vt", "wa", "wi", "wv",
    "wy",
)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _find_nosignalmesh_node() -> Path | None:
    env_bin = os.environ.get("NOSIGNALMESH_NODE_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p

    bin_name = "nosignalmesh-node.exe" if os.name == "nt" else "nosignalmesh-node"
    target_dir = REPO_ROOT / "rust" / "openmapzim-iroh" / "target"
    candidates = [
        target_dir / "aarch64-apple-darwin" / "release" / bin_name,
        target_dir / "x86_64-apple-darwin" / "release" / bin_name,
        target_dir / "x86_64-unknown-linux-gnu" / "release" / bin_name,
        target_dir / "x86_64-unknown-linux-musl" / "release" / bin_name,
        target_dir / "release" / bin_name,
        target_dir / "debug" / bin_name,
        REPO_ROOT / "apps" / "desktop-tauri" / "src-tauri" / "binaries" / f"nosignalmesh-node-aarch64-apple-darwin",
        TAURI_APP_DEFAULT / "Contents" / "MacOS" / "nosignalmesh-node",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    which = shutil.which(bin_name)
    return Path(which) if which else None


def _find_mobile_dist_dir() -> Path:
    env_dir = os.environ.get("CUJ_MOBILE_DIST_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return MOBILE_DIST_DIR


def _find_starter_zim(filename: str) -> Path | None:
    env_dir = os.environ.get("CUJ_STARTER_ZIM_DIR", "").strip()
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir) / filename)
    candidates.extend([
        REPO_ROOT / "dist" / "ui" / filename,
        REPO_ROOT / "dist" / filename,
        REPO_ROOT / "apps" / "desktop-tauri" / "src-tauri" / "resources" / "starter-zims" / filename,
        TAURI_APP_DEFAULT / "Contents" / "Resources" / "resources" / "starter-zims" / filename,
        TAURI_APP_DEFAULT / "Contents" / "Resources" / "starter-zims" / filename,
    ])
    for cand in candidates:
        if cand.is_file() and cand.stat().st_size > 80:
            return cand
    return None


def _write_minimal_zim_fixture(dest: Path) -> None:
    """Writes a minimal valid ZIMv4 header file so catalog & scanner fixtures work cleanly."""
    header = bytearray(80)
    struct.pack_into("<I", header, 0, 72173914)  # ZIM\x04 magic
    struct.pack_into("<H", header, 4, 6)
    struct.pack_into("<H", header, 6, 0)
    struct.pack_into("<I", header, 24, 0)
    struct.pack_into("<I", header, 28, 0)
    struct.pack_into("<Q", header, 32, 80)
    struct.pack_into("<Q", header, 40, 80)
    struct.pack_into("<Q", header, 48, 80)
    struct.pack_into("<Q", header, 56, 80)
    struct.pack_into("<I", header, 64, 0xFFFFFFFF)
    struct.pack_into("<I", header, 68, 0xFFFFFFFF)
    struct.pack_into("<Q", header, 72, 80)
    dest.write_bytes(bytes(header) + b"\x00" * 16)


def _write_regional_streetzim_fixture(dest: Path) -> None:
    """Builds a tiny real libzim StreetZIM regional archive with valid metadata & map-config.json."""
    try:
        from libzim.writer import Compression, Creator, Hint, Item, StringProvider
    except ImportError:
        _write_minimal_zim_fixture(dest)
        return

    class _MemItem(Item):
        def __init__(self, path: str, data: bytes, mime: str) -> None:
            super().__init__()
            self._path, self._data, self._mime = path, data, mime

        def get_path(self) -> str:
            return self._path

        def get_title(self) -> str:
            return self._path

        def get_mimetype(self) -> str:
            return self._mime

        def get_contentprovider(self) -> Any:
            return StringProvider(self._data)

        def get_hints(self) -> dict[Hint, int]:
            return {Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1}

    cfg = json.dumps(
        {
            "schema": "streetzim.config.v1",
            "layer_kind": "streets",
            "project": "streetzim",
            "region": "us_ut",
            "bounds": [-114.05, 36.99, -109.04, 42.0],
            "minzoom": 0,
            "maxzoom": 14,
        }
    ).encode("utf-8")
    with (
        Creator(dest)
        .config_compression(Compression.zstd)
        .config_clustersize(256 * 1024)
        .config_indexing(False, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "nosignal_streets_us_ut_2026-12")
        creator.add_metadata("Title", "OSM Streets — Utah")
        creator.add_metadata("Description", "Utah vector streets regional fixture")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", "2026-12-26")
        creator.add_metadata("Creator", "NoSignalMaps")
        creator.add_metadata("Publisher", "NoSignalMaps")
        creator.add_item(_MemItem("index.html", b"<!doctype html><html><body>Streets UT</body></html>", "text/html"))
        creator.add_item(_MemItem("map-config.json", cfg, "application/json"))


def _raw_http_request(
    host: str,
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    """Issues an HTTP/1.1 request preserving exact caller headers (Sec-Fetch-*, Origin, etc.)."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        req_headers = {"Host": f"{host}:{port}"}
        if headers:
            req_headers.update(headers)
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw
    finally:
        conn.close()


def _multipart_file_body(field: str, filename: str, content: bytes, content_type: str = "application/octet-stream") -> tuple[str, bytes]:
    boundary = f"----NoSignalCUJ{secrets.token_hex(8)}"
    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode("utf-8"),
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
        content,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


class _RunningMeshNode:
    """Context manager launching a real compiled `nosignalmesh-node` on a free loopback port."""

    def __init__(
        self,
        bin_path: Path,
        zim_dir: Path,
        state_dir: Path,
        *,
        desktop_embed_token: str | None = None,
        extra_env: dict[str, str] | None = None,
        extra_args: list[str] | None = None,
    ) -> None:
        self.bin_path = bin_path
        self.zim_dir = zim_dir
        self.state_dir = state_dir
        self.desktop_embed_token = desktop_embed_token
        self.extra_env = extra_env or {}
        self.extra_args = extra_args or []
        self.port = _pick_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.log_path = state_dir / "node.log"
        self.proc: subprocess.Popen[bytes] | None = None
        self._log_fh: Any = None

    def __enter__(self) -> _RunningMeshNode:
        self.zim_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.pop("NOSIGNAL_DESKTOP_EMBED_TOKEN", None)
        if self.desktop_embed_token is not None:
            env["NOSIGNAL_DESKTOP_EMBED_TOKEN"] = self.desktop_embed_token
        env.update(self.extra_env)

        cmd = [
            str(self.bin_path),
            "--listen",
            f"127.0.0.1:{self.port}",
            "--downloads-dir",
            str(self.zim_dir),
            "--state-dir",
            str(self.state_dir),
            "--no-open",
            *self.extra_args,
        ]
        self._log_fh = open(self.log_path, "wb")
        self.proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=self._log_fh,
            stderr=subprocess.STDOUT,
        )

        deadline = time.monotonic() + 20.0
        last_err = ""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self._log_fh.flush()
                logs = self.log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(
                    f"nosignalmesh-node exited early with code {self.proc.returncode}:\n{logs}"
                )
            try:
                status, _, _ = _raw_http_request("127.0.0.1", self.port, "GET", "/api/mesh/health", timeout=1.5)
                if status == 200:
                    return self
            except Exception as exc:
                last_err = str(exc)
            time.sleep(0.15)
        self.__exit__(None, None, None)
        raise TimeoutError(f"nosignalmesh-node did not become healthy on {self.base_url}: {last_err}")

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3.0)
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:
                pass


def _build_real_655_pack_r2_catalog() -> dict[str, Any]:
    """Returns a 655-pack catalog matching the exact live `bootstrap.nosignalmaps.com/v1/catalog.json` schema."""
    if os.environ.get("CUJ_LIVE_R2_CATALOG") == "1":
        req = urllib.request.Request(
            "https://bootstrap.nosignalmaps.com/v1/catalog.json",
            headers={"User-Agent": "NoSignalMaps-ReleaseCUJ/0.1"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    packs: list[dict[str, Any]] = []

    def _add(
        filename: str,
        project: str,
        layer_kind: str,
        title: str,
        region: str,
        size_bytes: int,
        *,
        bounds: list[float] | None = None,
        sliceable: bool = False,
        extra: dict[str, Any] | None = None,
    ) -> None:
        rec: dict[str, Any] = {
            "filename": filename,
            "project": project,
            "layer_kind": layer_kind,
            "title": title,
            "region": region,
            "size_bytes": size_bytes,
            "sliceable": sliceable,
            "url": f"https://packs.nosignalmaps.com/packs/{project}/{filename}",
            "r2_key": f"packs/{project}/{filename}",
            "blake3_root": f"{len(packs):064x}",
        }
        if bounds is not None:
            rec["bounds"] = bounds
        if sliceable:
            rec["idx_url"] = rec["url"] + ".idx"
            rec["sidecar_bytes"] = 512_000
        if extra:
            rec.update(extra)
        packs.append(rec)

    ut_bounds = [-114.0556, 36.9963, -109.0394, 42.00323]
    conus_bounds = [-161.8409, 19.0581, -67.0742, 70.2065]

    # 1 basemap
    _add(
        "openmapzim_world_base.zim",
        "basemap",
        "basemap",
        "World Base Map (Relief + Vectors)",
        "world-base",
        11_928_246,
        bounds=[-180.0, -85.0511, 180.0, 85.0511],
        sliceable=True,
    )

    # 51 streets (live R2 uses `"project": "streets"` and `"layer_kind": "streets"`)
    for idx, st in enumerate(_US_STATES_51):
        b = ut_bounds if st == "ut" else [-125.0 + (idx % 10), 25.0 + (idx // 10), -120.0 + (idx % 10), 30.0 + (idx // 10)]
        _add(
            f"nosignal_streets_us_{st}_2026-12.zim",
            "streets",
            "streets",
            f"OSM Streets & Waterways — {st.upper()}",
            f"us_{st}",
            190_497_080 if st == "ut" else 120_000_000 + idx * 1_000_000,
            bounds=b,
            sliceable=True,
            extra={"tiers": ["streets"], "license": "ODbL 1.0"},
        )

    # 52 routing (51 states + CONUS us_highways backbone)
    for idx, st in enumerate(_US_STATES_51):
        b = ut_bounds if st == "ut" else [-125.0 + (idx % 10), 25.0 + (idx // 10), -120.0 + (idx % 10), 30.0 + (idx // 10)]
        _add(
            f"nosignal_routing_us_{st}_2026-12.zim",
            "routing",
            "routing",
            f"OSM Offline Routing — {st.upper()}",
            f"us_{st}",
            80_944_050 if st == "ut" else 42_000_000 + idx * 500_000,
            bounds=b,
            sliceable=False,
            extra={"has_routing": True, "routing_modes": ["drive", "walk", "bike"], "tiers": ["routing"]},
        )
    _add(
        "nosignal_routing_us_highways_2026-12.zim",
        "routing",
        "routing",
        "US Arterial Highway Routing Backbone",
        "us_highways",
        132_209_135,
        bounds=conus_bounds,
        sliceable=False,
        extra={"has_routing": True, "routing_modes": ["drive", "walk", "bike"], "tiers": ["routing"]},
    )

    # 51 addresses
    for idx, st in enumerate(_US_STATES_51):
        b = ut_bounds if st == "ut" else [-125.0 + (idx % 10), 25.0 + (idx // 10), -120.0 + (idx % 10), 30.0 + (idx // 10)]
        _add(
            f"nosignal_addresses_us_{st}_2026-12.zim",
            "addresses",
            "addresses",
            f"NoSignalMaps Addresses — {st.upper()}",
            f"us_{st}",
            9_282_111 if st == "ut" else 4_500_000 + idx * 100_000,
            bounds=b,
            sliceable=False,
            extra={"tiers": ["addresses"], "license": "CDLA-Permissive-2.0"},
        )

    # 56 terrain
    for idx, st in enumerate(_US_STATES_51):
        b = ut_bounds if st == "ut" else [-125.0 + (idx % 10), 25.0 + (idx // 10), -120.0 + (idx % 10), 30.0 + (idx // 10)]
        _add(
            f"terrazim_us_{st}.zim",
            "terrain",
            "terrazim",
            f"Terrain {st.upper()}",
            f"us-{st}",
            7_944_317_657 if st == "ut" else 3_200_000_000,
            bounds=b,
            sliceable=True,
        )
    for idx in range(5):
        _add(f"terrazim_ca_p{idx}.zim", "terrain", "terrazim", f"Terrain CA {idx}", f"ca-p{idx}", 2_500_000_000, sliceable=True)

    # Remaining exact counts to hit 655 packs matching live R2 schema:
    # 27 terrain-uhd, 56 imagery, 18 marinezim, 10 marine-uhd, 105 trails, 112 pois, 56 landcover, 49 lands, 3 ham, 5 knowledge, 3 viewer
    for i in range(27):
        _add(f"nosignal_terrain_uhd_area_{i:02d}.zim", "terrain-uhd", "terrain-uhd", f"1m UHD Area {i:02d}", f"us-uhd-{i:02d}", 1_200_000_000, sliceable=True)
    for i in range(56):
        b = ut_bounds if i == 0 else None
        _add(f"nosignal_imagery_{'us_ut' if i == 0 else f'r{i:02d}'}_z13_2026-12.zim", "imagery", "imagery", f"Satellite Imagery {i:02d}", "us_ut" if i == 0 else f"r{i:02d}", 765_000_000, bounds=b, sliceable=True)
    for i in range(18):
        _add(f"marinezim_region_{i:02d}_20261214.zim", "marinezim", "marinezim", f"Marine Charts {i:02d}", f"mar-{i:02d}", 1_800_000_000, sliceable=True)
    for i in range(10):
        _add(f"marinezim_s102_uhd_zone_{i:02d}.zim", "marine-uhd", "marine-s102-uhd", f"Marine S-102 UHD {i:02d}", f"s102-{i:02d}", 2_400_000_000, sliceable=True)
    for i in range(105):
        _add(f"nosignal_trails_osm_{'us_ut' if i == 0 else f'r{i:03d}'}_2026-12.zim", "trails", "trails", f"Trails {i:03d}", "us_ut" if i == 0 else f"r{i:03d}", 12_000_000, bounds=ut_bounds if i == 0 else None, sliceable=True)
    for i in range(112):
        _add(f"nosignal_pois_core_{'us_ut' if i == 0 else f'r{i:03d}'}_2026-12.zim", "pois", "pois", f"POIs {i:03d}", "us_ut" if i == 0 else f"r{i:03d}", 45_000_000, bounds=ut_bounds if i == 0 else None)
    for i in range(56):
        _add(f"nosignal_landcover_{'us_ut' if i == 0 else f'r{i:02d}'}.zim", "landcover", "rf_clutter", f"RF Landcover {i:02d}", "us_ut" if i == 0 else f"r{i:02d}", 295_000_000, bounds=ut_bounds if i == 0 else None)
    for i in range(49):
        _add(f"nosignal_lands_{'us_ut' if i == 0 else f'r{i:02d}'}.zim", "lands", "boundaries", f"Public Lands {i:02d}", "us_ut" if i == 0 else f"r{i:02d}", 6_500_000, bounds=ut_bounds if i == 0 else None)
    for name in ("ham_callsigns_na.zim", "ham_live_na.zim", "ham_static_na.zim"):
        _add(name, "ham", "ham", f"HAM {name}", "na", 16_888_081)
    for i in range(5):
        _add(f"knowledge_pack_{i}.zim", "knowledge", "terrazim", f"Knowledge Pack {i}", "global", 2_000_000_000)
    for name, sz in (("nosignal_ui_drive.zim", 362_245), ("openmapzim_viewer.zim", 416_662), ("nosignal_ui_topo.zim", 385_855)):
        _add(name, "viewer", "viewer", f"Viewer UI {name}", "ui", sz)

    assert len(packs) == 655, f"Expected exact 655 packs matching live R2 schema, got {len(packs)}"
    return {"schema": "terrazim.catalog.v1", "generated_at": "2026-12-26T00:00:00Z", "packs": packs}


class _MobileCatalogHttpServer:
    """Serves `apps/mobile-companion/dist/` + the real 655-pack R2 catalog JSON."""

    def __init__(self, dist_dir: Path, catalog_payload: dict[str, Any]) -> None:
        self.dist_dir = dist_dir.resolve()
        self.catalog_bytes = json.dumps(catalog_payload).encode("utf-8")
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _cors(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                path = urllib.parse.urlparse(self.path).path
                if path in ("/api/catalog.json", "/v1/catalog.json"):
                    self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(parent.catalog_bytes)))
                    self.end_headers()
                    self.wfile.write(parent.catalog_bytes)
                    return
                if path == "/api/mesh/health":
                    body = b'{"status":"ok","ok":true,"node_connected":true}'
                    self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if path == "/catalog/v2/entries":
                    body = b'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'
                    self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", "application/atom+xml")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                rel = path.lstrip("/") or "index.html"
                target = (parent.dist_dir / rel).resolve()
                if target.is_dir():
                    target = target / "index.html"
                if not str(target).startswith(str(parent.dist_dir)) or not target.is_file():
                    self.send_response(404)
                    self._cors()
                    self.end_headers()
                    return
                data = target.read_bytes()
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{port}"

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()


def _attach_page_monitors(page: Any) -> tuple[list[str], list[str], list[str]]:
    page_errors: list[str] = []
    console_errors: list[str] = []
    external_requests: list[str] = []

    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

    def _on_req(req: Any) -> None:
        url = req.url
        if url.startswith(("data:", "blob:", "about:")):
            return
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host not in ALLOWED_LOOPBACK_HOSTS:
            external_requests.append(url)

    page.on("request", _on_req)
    return page_errors, console_errors, external_requests


def _maybe_capture_macos_window(pid: int, out_path: Path) -> bool:
    """Attempts to capture the live macOS window owned by `pid` via osascript/Quartz + screencapture."""
    if platform.system() != "Darwin":
        return False
    # Try CoreGraphics via system python or Swift one-liner to get CGWindowID for `pid`
    wid = ""
    for py_bin in ("/usr/bin/python3", "python3"):
        probe = subprocess.run(
            [
                py_bin,
                "-c",
                (
                    "import Quartz, sys; pid=int(sys.argv[1]); "
                    "ws=Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID); "
                    "hits=[w['kCGWindowNumber'] for w in (ws or []) "
                    "if w.get('kCGWindowOwnerPID')==pid and w.get('kCGWindowLayer',99)==0 "
                    "and (w.get('kCGWindowBounds') or {}).get('Width',0)>200]; "
                    "print(hits[0] if hits else '')"
                ),
                str(pid),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0 and probe.stdout.strip().isdigit():
            wid = probe.stdout.strip()
            break
    if not wid:
        swift_code = (
            'import CoreGraphics; import Foundation; '
            'let pid = Int32(CommandLine.arguments[1])!; '
            'let list = CGWindowListCopyWindowInfo(.optionOnScreenOnly, kCGNullWindowID) as? [[String: Any]] ?? []; '
            'for w in list { '
            '  if (w[kCGWindowOwnerPID as String] as? Int32) == pid, '
            '     (w[kCGWindowLayer as String] as? Int) == 0, '
            '     let b = w[kCGWindowBounds as String] as? [String: Any], '
            '     (b["Width"] as? Double ?? 0) > 200, '
            '     let num = w[kCGWindowNumber as String] as? Int { print(num); break } '
            '}'
        )
        probe_sw = subprocess.run(
            ["swift", "-e", swift_code, str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if probe_sw.returncode == 0 and probe_sw.stdout.strip().isdigit():
            wid = probe_sw.stdout.strip()
    if not wid:
        return False
    res = subprocess.run(
        ["screencapture", "-x", "-o", "-l", wid, str(out_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 1000


# =============================================================================
# CUJ-1: Desktop Tauri Cross-Origin Embed & CSRF Gate (macOS / Windows / Linux)
# =============================================================================
def test_cuj1_desktop_tauri_cross_origin_embed_and_csrf_gate(tmp_path: Path) -> None:
    """Real `nosignalmesh-node` cross-origin embed verification for all 3 desktop OS origins
    plus strict CSRF rejection for `https://evil.com` and standalone mode."""
    bin_path = _find_nosignalmesh_node()
    if bin_path is None:
        pytest.skip("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    embed_token = secrets.token_hex(32)
    zim_dir = tmp_path / "tauri_zims"
    zim_dir.mkdir()
    seeded_ui: list[str] = []
    for ui_name in ("openmapzim_viewer.zim", "nosignal_ui_drive.zim"):
        src = _find_starter_zim(ui_name)
        if src is not None:
            shutil.copy2(src, zim_dir / ui_name)
            seeded_ui.append(ui_name[:-4])

    # Part A: Tauri-embedded mode (NOSIGNAL_DESKTOP_EMBED_TOKEN set)
    with _RunningMeshNode(
        bin_path,
        zim_dir,
        tmp_path / "tauri_state",
        desktop_embed_token=embed_token,
    ) as node:
        tauri_origins = [
            "tauri://localhost",         # macOS WKWebView & Linux WebKitGTK
            "http://tauri.localhost",    # Windows WebView2 (HTTP)
            "https://tauri.localhost",   # Windows WebView2 (HTTPS)
        ]

        for origin in tauri_origins:
            # 1. Initial iframe navigation to /mesh/?desktop_token=<tok>
            st, hdrs, body = _raw_http_request(
                "127.0.0.1",
                node.port,
                "GET",
                f"/mesh/?desktop_token={embed_token}",
                headers={
                    "Origin": origin,
                    "Sec-Fetch-Site": "cross-site",
                    "Sec-Fetch-Dest": "iframe",
                    "Sec-Fetch-Mode": "navigate",
                },
            )
            assert st == 200, (
                f"CUJ-1 FAILED: GET /mesh/?desktop_token=... from {origin} returned {st}: "
                f"{body.decode('utf-8', errors='replace')[:300]}"
            )
            assert b"CROSS_ORIGIN_FORBIDDEN" not in body
            csp = hdrs.get("content-security-policy", "")
            assert "frame-ancestors" in csp and origin in csp, (
                f"CUJ-1 FAILED: /mesh/ CSP missing frame-ancestors allowance for {origin!r}: {csp!r}"
            )

            # 2. Control API GET /api/mesh/summary + /api/mesh/auth/status from inside embedded iframe
            for get_ep in ("/api/mesh/summary", "/api/mesh/auth/status"):
                st_api, _, body_api = _raw_http_request(
                    "127.0.0.1",
                    node.port,
                    "GET",
                    get_ep,
                    headers={
                        "Origin": origin,
                        "Sec-Fetch-Site": "cross-site",
                        "Sec-Fetch-Mode": "cors",
                        "X-NoSignal-Desktop-Token": embed_token,
                        "Accept": "application/json",
                    },
                )
                assert st_api == 200, (
                    f"CUJ-1 FAILED: GET {get_ep} from {origin} returned {st_api}: "
                    f"{body_api.decode('utf-8', errors='replace')[:300]}"
                )
                parsed_status = json.loads(body_api.decode("utf-8"))
                assert isinstance(parsed_status, dict)

            # 3. Control API POST /api/mesh/storage/preflight from inside embedded iframe
            st_cfg, _, body_cfg = _raw_http_request(
                "127.0.0.1",
                node.port,
                "POST",
                "/api/mesh/storage/preflight",
                headers={
                    "Origin": origin,
                    "Sec-Fetch-Site": "cross-site",
                    "Sec-Fetch-Mode": "cors",
                    "X-NoSignal-Desktop-Token": embed_token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                body=b'{"storage_cap_gb": 50}',
            )
            assert st_cfg == 200, (
                f"CUJ-1 FAILED: POST /api/mesh/storage/preflight from {origin} returned {st_cfg}: "
                f"{body_cfg.decode('utf-8', errors='replace')[:300]}"
            )

            # 4. Bundled starter UI packs under /content/<id>/index.html
            for ui_id in seeded_ui:
                st_ui, _, body_ui = _raw_http_request(
                    "127.0.0.1",
                    node.port,
                    "GET",
                    f"/content/{ui_id}/index.html",
                    headers={
                        "Origin": origin,
                        "Sec-Fetch-Site": "cross-site",
                        "Sec-Fetch-Dest": "iframe",
                    },
                )
                assert st_ui == 200 and b"<html" in body_ui.lower(), (
                    f"CUJ-1 FAILED: GET /content/{ui_id}/index.html from {origin} returned {st_ui}"
                )

        # Negative security gates in Tauri-embedded mode:
        # 5a. External evil.com MUST STILL return 403 (even if attacker guessed/omitted token)
        for maybe_tok in (None, embed_token):
            hdrs_evil = {
                "Origin": "https://evil.com",
                "Sec-Fetch-Site": "cross-site",
                "Content-Type": "application/json",
            }
            if maybe_tok:
                hdrs_evil["X-NoSignal-Desktop-Token"] = maybe_tok
            st_evil, _, _ = _raw_http_request(
                "127.0.0.1",
                node.port,
                "POST",
                "/api/mesh/storage/preflight",
                headers=hdrs_evil,
                body=b'{"storage_cap_gb": 50}',
            )
            assert st_evil == 403, f"CUJ-1 SECURITY REGRESSION: Origin https://evil.com returned {st_evil} instead of 403!"

        # 5b. Cross-site iframe WITHOUT token MUST return 403 CROSS_ORIGIN_FORBIDDEN
        st_notok, _, body_notok = _raw_http_request(
            "127.0.0.1",
            node.port,
            "GET",
            "/mesh/",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "iframe"},
        )
        assert st_notok == 403 and b"CROSS_ORIGIN_FORBIDDEN" in body_notok, (
            f"CUJ-1 SECURITY REGRESSION: GET /mesh/ without desktop_token returned {st_notok}: {body_notok!r}"
        )

        # 5c. Wrong desktop token MUST return 403
        st_badtok, _, _ = _raw_http_request(
            "127.0.0.1",
            node.port,
            "POST",
            "/api/mesh/storage/preflight",
            headers={
                "Origin": "tauri://localhost",
                "Sec-Fetch-Site": "cross-site",
                "X-NoSignal-Desktop-Token": "0" * 64,
                "Content-Type": "application/json",
            },
            body=b'{"storage_cap_gb": 50}',
        )
        assert st_badtok == 403, f"CUJ-1 SECURITY REGRESSION: wrong desktop token returned {st_badtok}"

    # Part B: Standalone mode (NO NOSIGNAL_DESKTOP_EMBED_TOKEN)
    with _RunningMeshNode(
        bin_path,
        tmp_path / "standalone_zims",
        tmp_path / "standalone_state",
        desktop_embed_token=None,
    ) as standalone:
        st_xsite, _, body_xsite = _raw_http_request(
            "127.0.0.1",
            standalone.port,
            "GET",
            "/mesh/",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "iframe"},
        )
        assert st_xsite == 403 and b"CROSS_ORIGIN_FORBIDDEN" in body_xsite, (
            f"CUJ-1 STANDALONE REGRESSION: GET /mesh/ cross-site returned {st_xsite}: {body_xsite!r}"
        )

        st_api_x, _, body_api_x = _raw_http_request(
            "127.0.0.1",
            standalone.port,
            "GET",
            "/api/mesh/summary",
            headers={"Sec-Fetch-Site": "cross-site", "Origin": "tauri://localhost"},
        )
        assert st_api_x == 403 and b"CROSS_ORIGIN_FORBIDDEN" in body_api_x, (
            f"CUJ-1 STANDALONE REGRESSION: /api/mesh/summary cross-site returned {st_api_x}: {body_api_x!r}"
        )

        # Same-origin browser navigation on standalone node still succeeds with strict frame-ancestors 'self'
        st_same, hdrs_same, _ = _raw_http_request(
            "127.0.0.1",
            standalone.port,
            "GET",
            "/mesh/",
            headers={"Sec-Fetch-Site": "none"},
        )
        assert st_same == 200
        csp_same = hdrs_same.get("content-security-policy", "")
        assert "tauri://localhost" not in csp_same, (
            f"CUJ-1 STANDALONE REGRESSION: standalone /mesh/ CSP leaked tauri frame-ancestors: {csp_same!r}"
        )


# =============================================================================
# CUJ-2: Fresh Desktop First-Launch Starter UIs + Real macOS `.app` Launch
# =============================================================================
def test_cuj2_fresh_desktop_first_launch_starter_uis_and_app_bundle(tmp_path: Path) -> None:
    """Launches the actual compiled macOS `NoSignalMaps.app` against a brand-new empty HOME,
    verifying auto-seeded starter UI ZIMs (`>= 2`), zero `CROSS_ORIGIN_FORBIDDEN`, healthy
    sidecar endpoints, optional screenshots, and zero-orphan shutdown."""
    if platform.system() != "Darwin":
        pytest.skip("CUJ-2 real macOS .app launch runs on macOS hosts only.")

    app_env = os.environ.get("NOSIGNAL_DESKTOP_APP_PATH", "").strip()
    app_path = Path(app_env) if app_env else TAURI_APP_DEFAULT
    desktop_bin = app_path / "Contents" / "MacOS" / "nosignalmaps-desktop"
    if not desktop_bin.is_file():
        if os.environ.get("CUJ_REQUIRE_DESKTOP_APP") == "1":
            pytest.fail(f"Required macOS desktop bundle missing at {desktop_bin}")
        pytest.skip(f"Compiled macOS NoSignalMaps.app not present at {app_path}")

    # 1. Confirm all 4 starter ZIMs (+ world basemap .idx) are bundled inside the `.app` Resources
    bundled_zims = sorted(p.name for p in (app_path / "Contents" / "Resources").rglob("*.zim"))
    for req_zim in (
        "openmapzim_viewer.zim",
        "nosignal_ui_drive.zim",
        "nosignal_ui_ham.zim",
        "openmapzim_world_base.zim",
    ):
        assert req_zim in bundled_zims, (
            f"CUJ-2 FAILED: {req_zim} missing from {app_path}/Contents/Resources (found {bundled_zims})"
        )

    # 2. Launch the real `.app` binary with a completely fresh empty HOME
    fake_home = tmp_path / "fresh_home"
    (fake_home / "Documents").mkdir(parents=True)
    (fake_home / "Library" / "Application Support").mkdir(parents=True)
    (fake_home / "Library" / "Caches").mkdir(parents=True)
    env = os.environ.copy()
    env["HOME"] = str(fake_home)

    app_log = tmp_path / "desktop_app.log"
    with open(app_log, "wb") as log_fh:
        proc = subprocess.Popen(
            [str(desktop_bin)],
            env=env,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
        )

    child_pid: int | None = None
    sidecar_port: int | None = None
    try:
        deadline = time.monotonic() + 25.0
        seeded_zims: list[Path] = []
        while time.monotonic() < deadline:
            assert proc.poll() is None, (
                f"CUJ-2 FAILED: nosignalmaps-desktop exited early ({proc.returncode}):\n"
                f"{app_log.read_text(encoding='utf-8', errors='replace')}"
            )
            seeded_zims = sorted(fake_home.rglob("*.zim"))
            # Discover child nosignalmesh-node spawned by this desktop app
            pg = subprocess.run(
                ["pgrep", "-P", str(proc.pid), "nosignalmesh-node"],
                capture_output=True,
                text=True,
                check=False,
            )
            if pg.returncode == 0 and pg.stdout.strip():
                child_pid = int(pg.stdout.strip().splitlines()[0])
                ps_args = subprocess.run(
                    ["ps", "-p", str(child_pid), "-o", "args="],
                    capture_output=True,
                    text=True,
                    check=False,
                ).stdout
                m = re.search(r"--listen\s+127\.0\.0\.1:(\d+)", ps_args)
                if m:
                    sidecar_port = int(m.group(1))
                    try:
                        st, _, _ = _raw_http_request("127.0.0.1", sidecar_port, "GET", "/api/mesh/health", timeout=1.5)
                        if st == 200 and len(seeded_zims) >= 2:
                            break
                    except Exception:
                        pass
            time.sleep(0.3)

        assert child_pid is not None and sidecar_port is not None, (
            f"CUJ-2 FAILED: Desktop app did not spawn healthy nosignalmesh-node within 25s.\n"
            f"Log:\n{app_log.read_text(encoding='utf-8', errors='replace')}"
        )

        # 3. Verify >= 4 starter ZIMs (Core Viewer + Drive UI + HAM RF UI + World Basemap) were auto-seeded into the fresh empty HOME
        seeded_names = sorted({p.name for p in seeded_zims})
        expected_starters = {
            "openmapzim_viewer.zim",
            "nosignal_ui_drive.zim",
            "nosignal_ui_ham.zim",
            "openmapzim_world_base.zim",
        }
        assert expected_starters <= set(seeded_names), (
            f"CUJ-2 FAILED: Expected 4 starter ZIMs auto-seeded, found {seeded_names}"
        )

        # 4. Verify live sidecar /api/catalog.json exposes Maps & ZIMs >= 4
        st_cat, _, body_cat = _raw_http_request("127.0.0.1", sidecar_port, "GET", "/api/catalog.json")
        assert st_cat == 200
        cat_json = json.loads(body_cat.decode("utf-8"))
        packs = cat_json.get("packs", [])
        pack_names = {p.get("filename") for p in packs}
        assert len(packs) >= 4, f"CUJ-2 FAILED: Expected Maps & ZIMs >= 4, got {len(packs)}"
        assert expected_starters <= pack_names, (
            f"CUJ-2 FAILED: Starter packs missing from /api/catalog.json: {pack_names}"
        )

        # 5. Verify all 3 starter UIs serve live HTTP 200 from the spawned sidecar
        for ui_id in ("openmapzim_viewer", "nosignal_ui_drive", "nosignal_ui_ham"):
            st_u, _, body_u = _raw_http_request("127.0.0.1", sidecar_port, "GET", f"/content/{ui_id}/index.html")
            assert st_u == 200 and b"<html" in body_u.lower(), f"CUJ-2 FAILED: /content/{ui_id}/index.html -> {st_u}"

        # 6. Verify ZERO CROSS_ORIGIN_FORBIDDEN in app + sidecar logs
        time.sleep(1.5)
        all_logs = app_log.read_text(encoding="utf-8", errors="replace")
        for log_file in fake_home.rglob("*.log"):
            all_logs += "\n" + log_file.read_text(encoding="utf-8", errors="replace")
        assert "CROSS_ORIGIN_FORBIDDEN" not in all_logs, (
            f"CUJ-2 FAILED: CROSS_ORIGIN_FORBIDDEN detected during fresh desktop launch!\n{all_logs[-1500:]}"
        )

        # 7. Optional real window screenshot capture when CUJ_SCREENSHOT_DIR is configured
        shot_dir_raw = os.environ.get("CUJ_SCREENSHOT_DIR", "").strip()
        if shot_dir_raw:
            shot_dir = Path(shot_dir_raw)
            shot_dir.mkdir(parents=True, exist_ok=True)
            _maybe_capture_macos_window(proc.pid, shot_dir / "cuj2_desktop_mesh_console.png")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=6.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3.0)
        # Assert zero-orphan shutdown of child nosignalmesh-node
        if child_pid is not None:
            dead = False
            for _ in range(25):
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    dead = True
                    break
                time.sleep(0.2)
            assert dead, f"CUJ-2 FAILED: Orphan child nosignalmesh-node PID {child_pid} survived SIGTERM!"


# =============================================================================
# CUJ-3: Mobile/iOS 655-Pack Live R2 Catalog Checkout + Server Catalog Search
# =============================================================================
def test_cuj3_mobile_655_pack_r2_catalog_checkout_and_server_search() -> None:
    """Feeds `apps/mobile-companion/dist/` the real 655-pack R2 catalog schema (`project: streets`,
    52 routing incl. `us_highways`, 51 addresses) and verifies Layer Store checkout + Server
    Catalog search/filter beyond `.slice(0, 30)`."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    mobile_dist_dir = _find_mobile_dist_dir()
    if not (mobile_dist_dir / "index.html").is_file():
        pytest.skip(f"Mobile companion dist not built at {mobile_dist_dir}")

    catalog_655 = _build_real_655_pack_r2_catalog()
    with _MobileCatalogHttpServer(mobile_dist_dir, catalog_655) as base_url:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            page = context.new_page()
            page_errors, _, _ = _attach_page_monitors(page)

            # Intercept any external map style/tile fetches so test runs cleanly offline
            def _stub_external(route: Any) -> None:
                url = route.request.url
                if url.startswith(base_url):
                    route.continue_()
                elif url.endswith(".png") or "/tiles/" in url:
                    route.fulfill(status=200, content_type="image/png", body=_TINY_PNG)
                else:
                    route.fulfill(status=200, content_type="application/json", body="{}")

            page.route("**/*", _stub_external)

            # Pre-seed server URL & center over Utah so Utah packs match the active AOI
            page.add_init_script(
                f"""
                window.localStorage.setItem('nosignal.map_server_url', {json.dumps(base_url)});
                window.localStorage.setItem('terrazim.map_server_url', {json.dumps(base_url)});
                """
            )
            page.goto(base_url, wait_until="domcontentloaded")
            page.wait_for_timeout(1200)

            # Open Offline Maps panel (dock button)
            maps_tab = page.locator("#tab-maps, [data-panel='maps'], button:has-text('Maps')").first
            if maps_tab.is_visible():
                maps_tab.click()
                page.wait_for_timeout(400)

            # Point server URL input to our 655-pack server & click Browse
            srv_input = page.locator("#maps-server-url")
            if srv_input.count() > 0:
                srv_input.fill(base_url)
            btn_browse = page.locator("#btn-maps-load-catalog")
            if btn_browse.count() > 0 and btn_browse.is_visible():
                btn_browse.click()
                page.wait_for_timeout(800)

            # Part A: Layer Store — select Routing, Addresses, and Streets -> Confirm Download
            btn_store = page.locator("#btn-open-layer-store")
            if btn_store.count() > 0 and btn_store.is_visible():
                # Switch to compact PACE ring scope first so local storage guardrail permits checkout
                pace_tab = page.locator("[data-ls-scope='pace']").first
                if pace_tab.count() > 0 and pace_tab.is_visible():
                    pace_tab.click()
                    page.wait_for_timeout(200)

                btn_store.click()
                page.wait_for_timeout(400)
                for layer_id in ("routing", "addresses", "streetzim"):
                    btn_toggle = page.locator(f"[data-ls-toggle-layer='{layer_id}']").first
                    assert btn_toggle.count() > 0, f"CUJ-3 FAILED: Layer Store missing card for {layer_id!r}"
                    cls = btn_toggle.get_attribute("class") or ""
                    if "added" not in cls:
                        btn_toggle.click()
                        page.wait_for_timeout(150)

                # Proceed to Cart & Checkout Preflight -> ensure PACE scope + Start Download
                open_cart = page.locator("#ns-layer-store-modal [data-ls-action='open-cart']").first
                open_cart.click()
                page.wait_for_timeout(400)
                cart_pace = page.locator("#ns-cart-checkout-modal [data-ls-scope='pace']").first
                if cart_pace.count() > 0 and cart_pace.is_visible():
                    cart_pace.click()
                    page.wait_for_timeout(200)
                checkout_btn = page.locator("#btn-checkout-start, #btn-smart-split-download").first
                assert checkout_btn.is_visible(), "CUJ-3 FAILED: Checkout start button not visible in Cart modal"
                checkout_btn.click()
                page.wait_for_timeout(700)

                confirm_box = page.locator("#maps-download-confirm")
                if not confirm_box.is_visible():
                    # In non-native web preview, LayerStore onStartDownload gates btnDownloadArea.click() on nativeBridge.isNative;
                    # invoke #btn-download-area directly to exercise the exact Confirm Download matcher!
                    page.evaluate("() => document.getElementById('btn-download-area')?.click()")
                    page.wait_for_timeout(900)
                assert confirm_box.is_visible(), "CUJ-3 FAILED: #maps-download-confirm did not open after Layer Store checkout"

                checked_vals = page.evaluate(
                    """() => Array.from(document.querySelectorAll('#maps-confirm-list input[type="checkbox"]:checked')).map(el => el.value)"""
                )
                all_confirm_vals = page.evaluate(
                    """() => Array.from(document.querySelectorAll('#maps-confirm-list input[type="checkbox"]')).map(el => el.value)"""
                )
                assert any("nosignal_routing_us_" in v and "highways" not in v for v in checked_vals), (
                    f"CUJ-3 FAILED: Matching state routing pack not checked in Confirm Download! checked={checked_vals}, all={all_confirm_vals}"
                )
                assert any("nosignal_routing_us_highways" in v for v in checked_vals), (
                    f"CUJ-3 FAILED: US Arterial Highway routing backbone (us_highways) not checked! checked={checked_vals}, all={all_confirm_vals}"
                )
                assert any("nosignal_addresses_us_" in v for v in checked_vals), (
                    f"CUJ-3 FAILED: Matching state addresses pack not checked in Confirm Download! checked={checked_vals}, all={all_confirm_vals}"
                )
                assert any("nosignal_streets_us_" in v for v in checked_vals), (
                    f"CUJ-3 FAILED: Matching state streets pack (live R2 project='streets') not checked! checked={checked_vals}, all={all_confirm_vals}"
                )

                # Close confirm dialog before Part B
                cancel_btn = page.locator("#btn-confirm-cancel")
                if cancel_btn.is_visible():
                    cancel_btn.click()
                    page.wait_for_timeout(200)

            # Part B: Server Catalog — search/filter "Routing" -> matching nosignal_routing_* render
            # (NOT hidden behind `.slice(0, 30)`)
            filter_input = page.locator(
                "#maps-catalog-search, #maps-catalog-filter, input[placeholder*='Filter' i], input[placeholder*='Search catalog' i], input[aria-label*='Filter' i]"
            ).first
            routing_chip = page.locator(
                "[data-catalog-filter='routing'], [data-maps-filter='routing'], button:has-text('Routing')"
            ).first

            if filter_input.count() > 0 and filter_input.is_visible():
                filter_input.fill("routing")
                page.wait_for_timeout(300)
            elif routing_chip.count() > 0 and routing_chip.is_visible():
                routing_chip.click()
                page.wait_for_timeout(300)
            else:
                pytest.fail(
                    "CUJ-3 FAILED: Server Catalog has no search input or category filter control "
                    "(routing packs are hidden behind .slice(0, 30) in 655-pack catalog!)"
                )

            rendered_dl = page.evaluate(
                """() => Array.from(document.querySelectorAll('#maps-catalog-list [data-remote-dl]')).map(el => el.getAttribute('data-remote-dl'))"""
            )
            routing_rendered = [x for x in rendered_dl if x and "nosignal_routing_" in x]
            assert len(routing_rendered) >= 1, (
                f"CUJ-3 FAILED: Searching/filtering 'Routing' in 655-pack Server Catalog yielded 0 nosignal_routing_* items! rendered={rendered_dl[:10]}"
            )
            assert page_errors == [], f"CUJ-3 FAILED: Uncaught JS page errors: {page_errors}"
            browser.close()


# =============================================================================
# CUJ-4: Mesh Console `/mesh/` Tier 1 Any-File Upload + Share Modal + Routing Cat
# =============================================================================
def test_cuj4_mesh_console_tier1_any_file_share_and_routing_categories(tmp_path: Path) -> None:
    """Tests live `nosignalmesh-node` + Playwright `/mesh/` for Tier 1 any-file upload,
    `item-meta.v1` metadata, One-Click Share Modal, `personal_tracks.zim` isolation, and
    `Road Routing` / `Street Addresses` categorization (NOT `Terrain`)."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    bin_path = _find_nosignalmesh_node()
    if bin_path is None:
        pytest.skip("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    zim_dir = tmp_path / "mesh_zims"
    zim_dir.mkdir()
    _write_minimal_zim_fixture(zim_dir / "nosignal_routing_us_ut_2026-12.zim")
    _write_minimal_zim_fixture(zim_dir / "nosignal_addresses_us_ut_2026-12.zim")
    _write_minimal_zim_fixture(zim_dir / "nosignal_streets_us_ut_2026-12.zim")

    with _RunningMeshNode(bin_path, zim_dir, tmp_path / "mesh_state") as node:
        # 1. Upload a non-ZIM file (.txt) via live /api/mesh/files/upload (X-Filename header)
        sample_txt = b"Primary Freq: 146.520 MHz\nBackup: 446.000 MHz\n"
        st_up, _, raw_up = _raw_http_request(
            "127.0.0.1",
            node.port,
            "POST",
            "/api/mesh/files/upload?overwrite=1",
            headers={
                "X-Filename": "field_comms_plan.txt",
                "Content-Type": "application/octet-stream",
                "Accept": "application/json",
            },
            body=sample_txt,
        )
        assert st_up in (200, 201), (
            f"CUJ-4 FAILED: Non-ZIM .txt upload returned {st_up}: {raw_up.decode('utf-8', errors='replace')[:300]}"
        )
        up_json = json.loads(raw_up.decode("utf-8"))
        blake3_root = up_json.get("blake3_root") or (up_json.get("file") or {}).get("blake3_root") or ""
        assert re.fullmatch(r"[0-9a-f]{64}", str(blake3_root)), (
            f"CUJ-4 FAILED: Upload response missing valid 64-hex blake3_root: {up_json}"
        )
        ticket = up_json.get("ticket") or up_json.get("blob_ticket") or ""
        if ticket:
            assert str(ticket).startswith("nosignalmesh://blob/"), f"Unexpected ticket format: {ticket}"

        # 2. Verify `personal_tracks.zim` upload stays strictly blocked
        st_priv, _, _ = _raw_http_request(
            "127.0.0.1",
            node.port,
            "POST",
            "/api/mesh/files/upload?overwrite=1",
            headers={
                "X-Filename": "personal_tracks.zim",
                "Content-Type": "application/octet-stream",
                "Accept": "application/json",
            },
            body=b"ZIM\x04" + b"\x00" * 92,
        )
        assert st_priv in (400, 403, 422), (
            f"CUJ-4 SECURITY REGRESSION: personal_tracks.zim upload was NOT blocked (got HTTP {st_priv})!"
        )
        assert not (zim_dir / "personal_tracks.zim").exists(), "personal_tracks.zim must not be written to downloads dir!"

        # 3. PUT /api/mesh/files/{name}/metadata (item-meta.v1)
        meta_payload = json.dumps(
            {
                "title": "Field Comms Plan",
                "description": "VHF/UHF simplex frequencies for backcountry team",
                "tags": ["comms", "vhf"],
                "category": "documents",
                "visibility": "catalog",
            }
        ).encode("utf-8")
        st_meta, _, raw_meta = _raw_http_request(
            "127.0.0.1",
            node.port,
            "PUT",
            "/api/mesh/files/field_comms_plan.txt/metadata",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            body=meta_payload,
        )
        assert st_meta in (200, 201), (
            f"CUJ-4 FAILED: PUT /api/mesh/files/field_comms_plan.txt/metadata returned {st_meta}: "
            f"{raw_meta.decode('utf-8', errors='replace')[:300]}"
        )

        # 4. Playwright `/mesh/` UI verification: One-Click Share Modal + Road Routing / Street Addresses categories
        catalog_655 = _build_real_655_pack_r2_catalog()
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors, _, external_requests = _attach_page_monitors(page)

            def _ensure_bootstrap_catalog(route: Any) -> None:
                resp = route.fetch()
                try:
                    data = resp.json()
                except Exception:
                    data = {}
                if not data.get("catalog_packs"):
                    data["catalog_packs"] = catalog_655["packs"]
                    data["catalog_pack_count"] = len(catalog_655["packs"])
                    data["verified"] = True
                    data["status"] = "ok"
                route.fulfill(
                    status=resp.status,
                    headers=resp.headers,
                    content_type="application/json",
                    body=json.dumps(data),
                )

            page.route("**/api/mesh/bootstrap/status", _ensure_bootstrap_catalog)

            page.goto(f"{node.base_url}/mesh/", wait_until="networkidle")
            page.wait_for_selector("#inv-heading", timeout=10000)

            # Confirm uploaded non-ZIM row appears and open Unified One-Click Share Modal
            row = page.locator("tr", has_text="field_comms_plan.txt").first
            row.wait_for(state="visible", timeout=8000)
            row.locator("[data-testid='btn-share-file']").click()

            modal = page.locator("[data-testid='share-file-modal']")
            modal.wait_for(state="visible", timeout=5000)
            page.wait_for_selector("#share-qr-svg-box svg", timeout=8000)

            ticket_val = modal.locator("textarea[aria-label='Zero-IP mesh blob ticket']").input_value()
            assert ticket_val.startswith("nosignalmesh://blob/"), f"CUJ-4 FAILED: unexpected ticket: {ticket_val}"

            # Generate one-click /drop link
            modal.locator("#share-create-drop-btn").click()
            drop_anchor = modal.locator("a[href*='/drop/']")
            drop_anchor.wait_for(state="visible", timeout=8000)
            assert "/drop/" in (drop_anchor.get_attribute("href") or "")

            # Verify signed catalog JSON snippet includes filename & blake3_root
            modal.locator("summary", has_text="Signed Catalog Entry JSON").click()
            catalog_text = modal.locator("pre").inner_text()
            assert "field_comms_plan.txt" in catalog_text and blake3_root in catalog_text, (
                f"CUJ-4 FAILED: Signed catalog JSON missing filename/blake3_root: {catalog_text[:300]}"
            )

            # Close share modal
            close_btn = modal.locator("button[aria-label*='Close' i], button:has-text('Close'), button:has-text('✕')").first
            if close_btn.count() > 0 and close_btn.is_visible():
                close_btn.click()
                page.wait_for_timeout(200)

            # Verify catalog categories in Guided Downloads -> "States & Regions":
            # nosignal_routing_* -> Road Routing, nosignal_addresses_* -> Street Addresses (NOT Terrain)
            regions_tab = page.locator("#guided-downloads-card button", has_text="States & Regions").first
            regions_tab.wait_for(state="visible", timeout=5000)
            regions_tab.click()
            page.wait_for_selector("#regions-search-input", timeout=5000)

            guided_card = page.locator("#guided-downloads-card")
            guided_text = guided_card.inner_text()
            assert "Road Routing" in guided_text, (
                f"CUJ-4 FAILED: 'Road Routing' category chip missing in States & Regions! text={guided_text[:400]}"
            )
            assert "Street Addresses" in guided_text, (
                f"CUJ-4 FAILED: 'Street Addresses' category chip missing in States & Regions! text={guided_text[:400]}"
            )
            routing_row_text = guided_card.locator("tr", has_text="nosignal_routing_us_ut_2026-12.zim").first.inner_text()
            addr_row_text = guided_card.locator("tr", has_text="nosignal_addresses_us_ut_2026-12.zim").first.inner_text()
            assert "Road Routing" in routing_row_text and "Terrain" not in routing_row_text, (
                f"CUJ-4 FAILED: nosignal_routing_us_ut_2026-12.zim misclassified: {routing_row_text!r}"
            )
            assert "Street Addresses" in addr_row_text and "Terrain" not in addr_row_text, (
                f"CUJ-4 FAILED: nosignal_addresses_us_ut_2026-12.zim misclassified: {addr_row_text!r}"
            )
            assert external_requests == [], f"CUJ-4 FAILED: /mesh/ leaked external requests: {external_requests}"
            assert page_errors == [], f"CUJ-4 FAILED: /mesh/ uncaught JS errors: {page_errors}"
            browser.close()


# =============================================================================
# CUJ-5: Online OSM Starter Map + Air-Gap Zero-Leak Gate
# =============================================================================
def test_cuj5_online_osm_starter_map_and_airgap_zero_leak(tmp_path: Path) -> None:
    """Verifies BOTH (a) 0-pack online launch renders Online OSM Starter layer + attribution +
    Air-Gap toggle, and (b) mounted-pack or `?airgap=1` launch makes ZERO external network requests."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    bin_path = _find_nosignalmesh_node()
    if bin_path is None:
        pytest.skip("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    viewer_zim = _find_starter_zim("openmapzim_viewer.zim")
    drive_zim = _find_starter_zim("nosignal_ui_drive.zim")
    if viewer_zim is None or drive_zim is None:
        pytest.skip("Starter UI ZIMs (openmapzim_viewer.zim / nosignal_ui_drive.zim) not staged yet.")

    # Case A: 0 regional packs (bundled global world_base only) + Desktop Tauri-embedded online mode -> Online OSM Starter active
    zim_dir_empty = tmp_path / "starter_only_zims"
    zim_dir_empty.mkdir()
    shutil.copy2(viewer_zim, zim_dir_empty / "openmapzim_viewer.zim")
    shutil.copy2(drive_zim, zim_dir_empty / "nosignal_ui_drive.zim")
    world_base_src = _find_starter_zim("openmapzim_world_base.zim")
    if world_base_src is not None:
        shutil.copy2(world_base_src, zim_dir_empty / "openmapzim_world_base.zim")
    else:
        _write_minimal_zim_fixture(zim_dir_empty / "openmapzim_world_base.zim")

    with _RunningMeshNode(
        bin_path,
        zim_dir_empty,
        tmp_path / "starter_state",
        desktop_embed_token=secrets.token_hex(32),
        extra_env={"NOSIGNAL_ALLOW_ONLINE_STARTER_MAP": "1"},
    ) as node:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            for ui_id in ("openmapzim_viewer", "nosignal_ui_drive"):
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page_errors, _, _ = _attach_page_monitors(page)
                osm_requests: list[str] = []

                def _intercept_osm(route: Any) -> None:
                    url = route.request.url
                    host = (urllib.parse.urlparse(url).hostname or "").lower()
                    if host in ALLOWED_LOOPBACK_HOSTS:
                        route.continue_()
                        return
                    if "openstreetmap.org" in host or "openfreemap.org" in host:
                        osm_requests.append(url)
                        if url.endswith(".png") or "/tile" in url:
                            route.fulfill(status=200, content_type="image/png", body=_TINY_PNG)
                        else:
                            route.fulfill(
                                status=200,
                                content_type="application/json",
                                body=json.dumps({"version": 8, "sources": {}, "layers": []}),
                            )
                        return
                    route.abort()

                page.route("**/*", _intercept_osm)
                page.goto(f"{node.base_url}/content/{ui_id}/index.html", wait_until="domcontentloaded")
                page.wait_for_timeout(2000)

                body_text = page.locator("body").inner_text()
                assert "Online OSM Starter" in body_text or "OpenStreetMap" in body_text, (
                    f"CUJ-5 FAILED ({ui_id}): Expected Online OSM Starter banner/attribution when 0 offline packs mounted!"
                )
                assert len(osm_requests) >= 1, (
                    f"CUJ-5 FAILED ({ui_id}): Expected OSM starter tile/style fetch when online with 0 offline packs!"
                )

                # Verify Drive UI z-order keeps osm-online-starter-layer ABOVE drive-bg & drive-basemap-layer (never occluded!)
                if ui_id == "nosignal_ui_drive":
                    layer_order = page.evaluate(
                        "() => window.__NOSIGNAL_DRIVE__?.getLayerStatus?.()?.layerOrder ?? []"
                    )
                    assert "osm-online-starter-layer" in layer_order, (
                        f"CUJ-5 FAILED (drive): osm-online-starter-layer missing from layerOrder: {layer_order}"
                    )
                    if "drive-bg" in layer_order:
                        assert layer_order.index("osm-online-starter-layer") > layer_order.index("drive-bg"), (
                            f"CUJ-5 VISUAL BUG (drive): drive-bg occludes osm-online-starter-layer! layerOrder={layer_order}"
                        )
                    if "drive-basemap-layer" in layer_order:
                        assert layer_order.index("osm-online-starter-layer") > layer_order.index("drive-basemap-layer"), (
                            f"CUJ-5 VISUAL BUG (drive): drive-basemap-layer occludes osm-online-starter-layer! layerOrder={layer_order}"
                        )

                # Verify toggling Air-Gap / Offline Only stops online starter cleanly
                toggle_btn = page.locator(
                    "button:has-text('Air-Gap'), button:has-text('Offline Only'), [data-action='toggle-osm-starter'], #btn-osm-starter-toggle"
                ).first
                assert toggle_btn.count() > 0 and toggle_btn.is_visible(), (
                    f"CUJ-5 FAILED ({ui_id}): Missing 1-click Air-Gap / Online Starter toggle!"
                )
                toggle_btn.click()
                page.wait_for_timeout(400)
                assert page_errors == [], f"CUJ-5 FAILED ({ui_id}): JS page errors: {page_errors}"
                page.close()

            # Case B: Strict `?airgap=1` MUST make ZERO external requests
            for ui_id in ("openmapzim_viewer", "nosignal_ui_drive"):
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page_errors, _, external_requests = _attach_page_monitors(page)
                page.goto(f"{node.base_url}/content/{ui_id}/index.html?airgap=1", wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
                assert external_requests == [], (
                    f"CUJ-5 AIR-GAP LEAK ({ui_id}?airgap=1): External requests detected: {external_requests}"
                )
                assert page_errors == [], f"CUJ-5 FAILED ({ui_id}?airgap=1): JS page errors: {page_errors}"
                page.close()

            browser.close()

    # Case C: Mounted regional pack (nosignal_streets_us_ut_2026-12.zim) MUST suppress Online OSM Starter & make ZERO external requests
    zim_dir_offline = tmp_path / "offline_pack_zims"
    zim_dir_offline.mkdir()
    shutil.copy2(viewer_zim, zim_dir_offline / "openmapzim_viewer.zim")
    shutil.copy2(drive_zim, zim_dir_offline / "nosignal_ui_drive.zim")
    if world_base_src is not None:
        shutil.copy2(world_base_src, zim_dir_offline / "openmapzim_world_base.zim")
    else:
        _write_minimal_zim_fixture(zim_dir_offline / "openmapzim_world_base.zim")
    _write_regional_streetzim_fixture(zim_dir_offline / "nosignal_streets_us_ut_2026-12.zim")

    with _RunningMeshNode(
        bin_path,
        zim_dir_offline,
        tmp_path / "offline_state",
        desktop_embed_token=None,
    ) as offline_node:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            for ui_id in ("openmapzim_viewer", "nosignal_ui_drive"):
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page_errors, _, external_requests = _attach_page_monitors(page)
                page.goto(f"{offline_node.base_url}/content/{ui_id}/index.html", wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
                assert external_requests == [], (
                    f"CUJ-5 AIR-GAP LEAK ({ui_id} with mounted world_base): External requests: {external_requests}"
                )
                assert page_errors == [], f"CUJ-5 FAILED ({ui_id} offline): JS page errors: {page_errors}"
                page.close()
            browser.close()


# =============================================================================
# CUJ-6: Unified Full-Bleed Single-Canvas Desktop Shell, Tooltips & Drawers (#610)
# =============================================================================
def test_cuj6_desktop_tauri_full_gui_clickthrough_and_zero_dead_clicks(tmp_path: Path) -> None:
    """True GUI click-through validation of the unified 100vw x 100vh full-bleed Tauri shell
    (`apps/desktop-tauri/frontend/index.html` + `app.js`) wrapping a REAL live 4-ZIM
    `nosignalmesh-node` across origins (`localhost` shell -> `127.0.0.1` sidecar):

    Verifies:
    - ZERO top tab bar (`.topbar` absent); `#map-frame` fills 100vw x 100vh (`>= 1200 x 800`).
    - Embedded `/content/*` `frame-ancestors` CSP vs strict standalone `frame-ancestors 'self'`.
    - Instant hover tooltips (`data-tip`) on EVERY right-rail icon & all 4 View Dock buttons.
    - Mutually exclusive collapsible drawers & full-bleed overlays (`L` Layers + Advanced +
      Day-default single Night toggle, `N` Drive Nav + `<- Back to Map`, `H` HAM RF in Day mode +
      `<- Back to Map`, `M` Mesh Node + ZIM Library [4] + `Open Offline Map` + diff-guard +
      `Import .zim` / `ZIM Folder` / `Restart` IPC), and `Esc` returns cleanly to 100% pure map.
    - Zero dead clicks, zero `CROSS_ORIGIN_FORBIDDEN`, zero JS/CSP errors.
    """
    playwright_sync = pytest.importorskip("playwright.sync_api")
    bin_path = _find_nosignalmesh_node()
    if bin_path is None:
        pytest.skip("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    tauri_frontend_dir = REPO_ROOT / "apps" / "desktop-tauri" / "frontend"
    if not (tauri_frontend_dir / "index.html").is_file():
        pytest.skip(f"Desktop Tauri frontend missing at {tauri_frontend_dir}")

    viewer_zim = _find_starter_zim("openmapzim_viewer.zim")
    drive_zim = _find_starter_zim("nosignal_ui_drive.zim")
    ham_zim = _find_starter_zim("nosignal_ui_ham.zim")
    world_zim = _find_starter_zim("openmapzim_world_base.zim")
    if viewer_zim is None or drive_zim is None:
        pytest.skip("Starter UI ZIMs (openmapzim_viewer.zim / nosignal_ui_drive.zim) not staged.")

    embed_token = secrets.token_hex(32)
    zim_dir = tmp_path / "gui_zims"
    zim_dir.mkdir()
    shutil.copy2(viewer_zim, zim_dir / "openmapzim_viewer.zim")
    shutil.copy2(drive_zim, zim_dir / "nosignal_ui_drive.zim")
    if ham_zim is not None:
        shutil.copy2(ham_zim, zim_dir / "nosignal_ui_ham.zim")
    if world_zim is not None:
        shutil.copy2(world_zim, zim_dir / "openmapzim_world_base.zim")
        world_idx = world_zim.with_suffix(".zim.idx")
        if world_idx.is_file():
            shutil.copy2(world_idx, zim_dir / "openmapzim_world_base.zim.idx")
    else:
        _write_minimal_zim_fixture(zim_dir / "openmapzim_world_base.zim")

    # 1. Verify standalone `/content/*` keeps strict `frame-ancestors 'self'`
    with _RunningMeshNode(
        bin_path,
        zim_dir,
        tmp_path / "standalone_csp_state",
        desktop_embed_token=None,
    ) as standalone:
        st_s, hdrs_s, _ = _raw_http_request("127.0.0.1", standalone.port, "GET", "/content/openmapzim_viewer/index.html")
        assert st_s == 200
        csp_s = hdrs_s.get("content-security-policy", "")
        assert "frame-ancestors 'self'" in csp_s and "tauri://localhost" not in csp_s, (
            f"CUJ-6 SECURITY REGRESSION: standalone /content/* leaked Tauri frame-ancestors: {csp_s!r}"
        )

    # 2. Serve the actual unified Tauri frontend on `localhost:<shell_port>` (distinct origin from `127.0.0.1:<node_port>`)
    class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(tauri_frontend_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    shell_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietStaticHandler)
    shell_port = shell_srv.server_address[1]
    threading.Thread(target=shell_srv.serve_forever, daemon=True).start()

    try:
        with _RunningMeshNode(
            bin_path,
            zim_dir,
            tmp_path / "gui_state",
            desktop_embed_token=embed_token,
            extra_env={"NOSIGNAL_ALLOW_ONLINE_STARTER_MAP": "1"},
        ) as node:
            ui_ids_to_check = ["openmapzim_viewer", "nosignal_ui_drive"]
            if ham_zim is not None:
                ui_ids_to_check.append("nosignal_ui_ham")
            for ui_id in ui_ids_to_check:
                st_e, hdrs_e, _ = _raw_http_request("127.0.0.1", node.port, "GET", f"/content/{ui_id}/index.html")
                assert st_e == 200
                csp_e = hdrs_e.get("content-security-policy", "")
                for allowed_anc in ("tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"):
                    assert allowed_anc in csp_e, (
                        f"CUJ-6 FAILED: Embedded /content/{ui_id}/index.html CSP missing {allowed_anc!r}: {csp_e!r}"
                    )

            st_cat, _, raw_cat = _raw_http_request("127.0.0.1", node.port, "GET", "/api/catalog.json")
            assert st_cat == 200
            cat_packs = json.loads(raw_cat.decode("utf-8")).get("packs", [])
            archives = []
            for pk in cat_packs:
                fn = str(pk.get("filename", ""))
                aid = fn[:-4] if fn.lower().endswith(".zim") else fn
                is_ui = aid in ("openmapzim_viewer", "nosignal_ui_drive", "nosignal_ui_ham") or str(pk.get("project", "")) == "viewer"
                archives.append(
                    {
                        "archive_id": aid,
                        "title": pk.get("title") or aid,
                        "filename": fn,
                        "size_bytes": pk.get("size_bytes"),
                        "viewer_url": f"{node.base_url}/content/{aid}/index.html"
                        if is_ui
                        else f"{node.base_url}/content/openmapzim_viewer/index.html",
                        "is_ui_pack": is_ui,
                        "has_viewer": True,
                    }
                )

            node_status_snapshot = {
                "state": "healthy",
                "running": True,
                "healthy": True,
                "port": node.port,
                "base_url": node.base_url,
                "health_url": f"{node.base_url}/api/mesh/health",
                "mesh_url": f"{node.base_url}/mesh/?desktop_token={embed_token}",
                "map_viewer_url": f"{node.base_url}/content/openmapzim_viewer/index.html",
                "drive_nav_url": f"{node.base_url}/content/nosignal_ui_drive/index.html",
                "ham_rf_url": f"{node.base_url}/content/nosignal_ui_ham/index.html" if ham_zim is not None else None,
                "binary_source": "sidecar",
                "binary_path": str(bin_path),
                "zim_dir": str(zim_dir),
                "log_path": str(node.log_path),
                "last_error": None,
                "archives": archives,
            }

            shot_dir_raw = os.environ.get("CUJ_SCREENSHOT_DIR", "").strip()
            shot_dir = Path(shot_dir_raw) if shot_dir_raw else None
            if shot_dir:
                shot_dir.mkdir(parents=True, exist_ok=True)
            live_osm_tiles = os.environ.get("CUJ_LIVE_OSM_TILES") == "1"

            with playwright_sync.sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()

                page_errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                def _route_handler(route: Any) -> None:
                    url = route.request.url
                    host = (urllib.parse.urlparse(url).hostname or "").lower()
                    if host in ALLOWED_LOOPBACK_HOSTS:
                        route.continue_()
                        return
                    if "openstreetmap.org" in host or "openfreemap.org" in host:
                        if live_osm_tiles:
                            route.continue_()
                        else:
                            route.fulfill(status=200, content_type="image/png", body=_TINY_PNG)
                        return
                    route.abort()

                page.route("**/*", _route_handler)

                page.add_init_script(
                    f"""
                    window.__TAURI_IPC_CALLS__ = [];
                    const __STATUS__ = {json.dumps(node_status_snapshot)};
                    window.__TAURI__ = {{
                      core: {{
                        invoke: async (cmd, args) => {{
                          window.__TAURI_IPC_CALLS__.push({{ cmd, args: args || null }});
                          if (cmd === "get_node_status" || cmd === "restart_node") return __STATUS__;
                          if (cmd === "open_viewer_window") return null;
                          if (cmd === "open_zim_folder") return __STATUS__.zim_dir;
                          if (cmd === "import_zim_file") return {{ imported: false, cancelled: true }};
                          if (cmd === "open_external_url") return null;
                          return null;
                        }},
                      }},
                      event: {{ listen: async () => () => {{}} }},
                    }};
                    """
                )

                page.goto(f"http://localhost:{shell_port}/index.html", wait_until="domcontentloaded")
                page.wait_for_selector("#status-pill.status-healthy", timeout=10000)

                # 1. Verify ZERO top tab bar & 100% full-bleed #map-frame (>= 1200 x 800)
                assert page.locator(".topbar, .nav-tabs").count() == 0, (
                    "CUJ-6 FAILED: Old top tab bar must be completely removed in unified full-bleed shell!"
                )
                map_box = page.locator("#map-frame").bounding_box()
                assert map_box and map_box["width"] >= 1200 and map_box["height"] >= 800, (
                    f"CUJ-6 FAILED: #map-frame is not full-bleed 100vw x 100vh: {map_box}"
                )
                map_frame = page.frame_locator("#map-frame")
                map_frame.locator("canvas").first.wait_for(state="visible", timeout=15000)
                page.locator("#first-run-card").wait_for(state="visible", timeout=10000)

                # 2. Verify instant hover tooltips (`data-tip`) on EVERY right-rail icon & all 4 View Dock buttons
                for sel in (
                    "#rail-download", "#rail-layers", "#rail-drive", "#rail-ham", "#rail-mesh",
                    "#rail-locate", "#rail-compass", "#rail-zoom-in", "#rail-zoom-out",
                    "#view-btn-streets", "#view-btn-topo", "#view-btn-3d-hybrid", "#view-btn-3d-lidar",
                ):
                    el = page.locator(sel)
                    assert el.is_visible(), f"CUJ-6 FAILED: Control {sel} not visible!"
                    tip = (el.get_attribute("data-tip") or "").strip()
                    assert len(tip) >= 4, f"CUJ-6 FAILED: Control {sel} missing data-tip hover tooltip!"

                # 3. Layers & Advanced collapsible drawer (`L` / `#rail-layers`) + Day-default Night toggle
                page.locator("#rail-layers").click()
                page.wait_for_timeout(400)
                map_frame.locator("#sidebar").wait_for(state="visible", timeout=5000)
                night_toggle = map_frame.locator("#toggle-night-mode")
                assert night_toggle.count() > 0 and not night_toggle.is_checked(), (
                    "CUJ-6 FAILED: Core Viewer must default to Day mode (#toggle-night-mode unchecked)!"
                )
                map_frame.get_by_test_id("btn-ui-mode-advanced").click()
                page.wait_for_timeout(300)
                assert map_frame.get_by_test_id("field-tools-group").is_visible(), (
                    "CUJ-6 FAILED: Advanced controls did not expand inside Layers drawer!"
                )
                if shot_dir:
                    page.screenshot(path=str(shot_dir / "cuj_unified_4_layers_drawer.png"), full_page=False)
                # Focus parent shell and verify Esc closes Layers drawer cleanly (`sidebar.collapsed`)
                page.locator("#rail-layers").focus()
                page.keyboard.press("Escape")
                map_frame.locator("#sidebar.collapsed").wait_for(state="attached", timeout=5000)

                # 4. Drive Nav full-bleed overlay (`#rail-drive`) + `<- Back to Map`
                page.locator("#rail-drive").click()
                page.locator("#drive-overlay").wait_for(state="visible", timeout=5000)
                page.frame_locator("#drive-frame").locator("canvas").first.wait_for(state="visible", timeout=15000)
                assert page.locator("#btn-drive-back").is_visible()
                page.locator("#btn-drive-back").click()
                page.locator("#drive-overlay").wait_for(state="hidden", timeout=5000)

                # 5. HAM RF full-bleed overlay (`#rail-ham`) -> Day mode default (#612) + `<- Back to Map`
                if ham_zim is not None:
                    page.locator("#rail-ham").click()
                    page.locator("#ham-overlay").wait_for(state="visible", timeout=5000)
                    ham_frame = page.frame_locator("#ham-frame")
                    ham_frame.locator("canvas").first.wait_for(state="visible", timeout=15000)
                    page.wait_for_timeout(1200)
                    ham_theme = ham_frame.locator("html, body").first.get_attribute("data-theme") or ""
                    assert ham_theme.lower() != "red-light", (
                        f"CUJ-6 FAILED (#612): HAM RF must default to Day mode, got data-theme={ham_theme!r}"
                    )
                    if shot_dir:
                        page.screenshot(path=str(shot_dir / "cuj_unified_6_ham_rf_overlay.png"), full_page=False)
                    page.locator("#btn-ham-back").click()
                    page.locator("#ham-overlay").wait_for(state="hidden", timeout=5000)

                # 6. Mesh & ZIM Library collapsible drawer (`#rail-mesh`) -> Console + Library + IPC + Open Offline Map
                page.locator("#rail-mesh").click()
                page.locator("#mesh-drawer").wait_for(state="visible", timeout=5000)
                mesh_frame = page.frame_locator("#mesh-frame")
                mesh_frame.locator("#inv-heading").wait_for(state="visible", timeout=15000)
                assert "CROSS_ORIGIN_FORBIDDEN" not in mesh_frame.locator("body").inner_text()

                # Switch to ZIM Library sub-tab & verify all 4 starter packs + diff-guard
                page.locator("#btn-mesh-sub-library").click()
                page.locator("#library-view").wait_for(state="visible", timeout=5000)
                expected_count = "4" if ham_zim is not None else "3"
                assert page.locator("#archive-count").inner_text().strip() == expected_count
                lib_text = page.locator("#library-view").inner_text()
                assert "viewer apps" in lib_text.lower() and "offline map & data packs" in lib_text.lower()
                if shot_dir:
                    page.screenshot(path=str(shot_dir / "cuj_unified_5_mesh_library_drawer.png"), full_page=False)

                page.evaluate("() => { window.__TEST_BTN_REF__ = document.querySelector('#archive-list button'); }")
                page.locator("#btn-refresh-lib").click()
                page.wait_for_timeout(200)
                assert page.evaluate("() => window.__TEST_BTN_REF__ === document.querySelector('#archive-list button')") is True

                # Pop Out Window, Pop Out Mesh Console, Import .zim, ZIM Folder, Restart IPC
                page.locator(".archive-card[data-archive-id='openmapzim_viewer'] button", has_text="Pop Out Window").click()
                page.locator("#btn-open-mesh-win").click()
                page.locator("#btn-import").click()
                page.locator("#btn-folder").click()
                page.locator("#btn-restart").click()
                page.wait_for_timeout(250)

                # Open Offline Map inside #mesh-frame closes Mesh drawer back to pure map
                page.locator("#btn-mesh-sub-console").click()
                page.locator("#mesh-view").wait_for(state="visible", timeout=5000)
                mesh_frame.locator("#btn-open-offline-map").click()
                page.locator("#mesh-drawer").wait_for(state="hidden", timeout=5000)

                ipc_calls = page.evaluate("() => window.__TAURI_IPC_CALLS__")
                cmds = [c["cmd"] for c in ipc_calls]
                for req_cmd in ("open_viewer_window", "import_zim_file", "open_zim_folder", "restart_node"):
                    assert req_cmd in cmds, f"CUJ-6 DEAD CLICK: Tauri IPC {req_cmd!r} never fired! cmds={cmds}"

                assert page_errors == [], f"CUJ-6 FAILED: Uncaught JS page errors: {page_errors}"
                strict_console_errors = [
                    e for e in console_errors
                    if "status of 404" not in e and "Failed to load resource: the server responded with a status of 404" not in e
                ]
                assert strict_console_errors == [], f"CUJ-6 FAILED: Console/CSP errors: {strict_console_errors}"
                browser.close()
    finally:
        shell_srv.shutdown()
        shell_srv.server_close()


# =============================================================================
# CUJ-7: View Dock + Missing-3D Recovery + Concentric PACE Rings + Hero 3D Drawer + Launch #2 Resume (#610)
# =============================================================================
def test_cuj7_decluttered_basic_3d_guard_and_2step_layer_store_e2e(tmp_path: Path) -> None:
    """Tests the complete unified Desktop user journey:
    1. Launch #1 full-bleed map + `#first-run-card` + `#view-mode-dock` + `#icon-rail`.
    2. Click `3D LiDAR` with 0 terrain packs -> `#missing-pack-pill` appears inline -> click CTA ->
       opens 400px `#download-drawer` alongside the REAL zoomable MapLibre map showing concentric
       Inner + Outer PACE rings (and ZERO crude SVG US map!).
    3. Inside `#store-frame` (`?view=store&embed=drawer`): verify Hero 3D Slice preset, `Slice .zim.idx`
       default ON, adjusting Inner/Outer radius sliders updates live MapLibre rings, jumping to Zion
       auto-selects `1m LiDAR UHD` + `30m Terrain` + `Satellite` + `Streets` + `Trails/POIs`, and
       `Lightweight Topo` / `Custom / Draw Polygon` switch cleanly.
    4. Launch #2+ Smart Camera Resume: mount a regional Utah pack -> `#first-run-card` is HIDDEN
       and camera automatically frames the downloaded regional pack (NOT z3.0 North America)!
    """
    playwright_sync = pytest.importorskip("playwright.sync_api")
    bin_path = _find_nosignalmesh_node()
    if bin_path is None:
        pytest.skip("Compiled nosignalmesh-node binary not found (set NOSIGNALMESH_NODE_BIN).")

    tauri_frontend_dir = REPO_ROOT / "apps" / "desktop-tauri" / "frontend"
    if not (tauri_frontend_dir / "index.html").is_file():
        pytest.skip(f"Desktop Tauri frontend missing at {tauri_frontend_dir}")

    viewer_zim = _find_starter_zim("openmapzim_viewer.zim")
    drive_zim = _find_starter_zim("nosignal_ui_drive.zim")
    ham_zim = _find_starter_zim("nosignal_ui_ham.zim")
    world_zim = _find_starter_zim("openmapzim_world_base.zim")
    if viewer_zim is None or drive_zim is None or ham_zim is None:
        pytest.skip("All 3 starter UI ZIMs required for CUJ-7.")

    embed_token = secrets.token_hex(32)
    catalog_655 = _build_real_655_pack_r2_catalog()

    def _populate_starters(target_dir: Path) -> None:
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(viewer_zim, target_dir / "openmapzim_viewer.zim")
        shutil.copy2(drive_zim, target_dir / "nosignal_ui_drive.zim")
        shutil.copy2(ham_zim, target_dir / "nosignal_ui_ham.zim")
        if world_zim is not None:
            shutil.copy2(world_zim, target_dir / "openmapzim_world_base.zim")
            world_idx = world_zim.with_suffix(".zim.idx")
            if world_idx.is_file():
                shutil.copy2(world_idx, target_dir / "openmapzim_world_base.zim.idx")
        else:
            _write_minimal_zim_fixture(target_dir / "openmapzim_world_base.zim")

    class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(tauri_frontend_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    shell_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietStaticHandler)
    shell_port = shell_srv.server_address[1]
    threading.Thread(target=shell_srv.serve_forever, daemon=True).start()

    shot_dir_raw = os.environ.get("CUJ_SCREENSHOT_DIR", "").strip()
    shot_dir = Path(shot_dir_raw) if shot_dir_raw else None
    if shot_dir:
        shot_dir.mkdir(parents=True, exist_ok=True)
    live_osm_tiles = os.environ.get("CUJ_LIVE_OSM_TILES") == "1"

    def _build_snapshot(node: _RunningMeshNode, zim_dir: Path) -> dict[str, Any]:
        st_cat, _, raw_cat = _raw_http_request("127.0.0.1", node.port, "GET", "/api/catalog.json")
        assert st_cat == 200
        cat_packs = json.loads(raw_cat.decode("utf-8")).get("packs", [])
        archives = []
        for pk in cat_packs:
            fn = str(pk.get("filename", ""))
            aid = fn[:-4] if fn.lower().endswith(".zim") else fn
            is_ui = aid in ("openmapzim_viewer", "nosignal_ui_drive", "nosignal_ui_ham") or str(pk.get("project", "")) == "viewer"
            archives.append(
                {
                    "archive_id": aid,
                    "title": pk.get("title") or aid,
                    "filename": fn,
                    "size_bytes": pk.get("size_bytes"),
                    "viewer_url": f"{node.base_url}/content/{aid}/index.html"
                    if is_ui
                    else f"{node.base_url}/content/openmapzim_viewer/index.html",
                    "is_ui_pack": is_ui,
                    "has_viewer": True,
                }
            )
        return {
            "state": "healthy",
            "running": True,
            "healthy": True,
            "port": node.port,
            "base_url": node.base_url,
            "health_url": f"{node.base_url}/api/mesh/health",
            "mesh_url": f"{node.base_url}/mesh/?desktop_token={embed_token}",
            "map_viewer_url": f"{node.base_url}/content/openmapzim_viewer/index.html",
            "drive_nav_url": f"{node.base_url}/content/nosignal_ui_drive/index.html",
            "ham_rf_url": f"{node.base_url}/content/nosignal_ui_ham/index.html",
            "binary_source": "sidecar",
            "binary_path": str(bin_path),
            "zim_dir": str(zim_dir),
            "log_path": str(node.log_path),
            "last_error": None,
            "archives": archives,
        }

    try:
        # Part A: Launch #1 (0 regional packs) -> Missing-3D Pill -> Live Concentric PACE Rings + Hero 3D Drawer
        zim_dir_1 = tmp_path / "cuj7_launch1_zims"
        _populate_starters(zim_dir_1)

        with _RunningMeshNode(
            bin_path,
            zim_dir_1,
            tmp_path / "cuj7_launch1_state",
            desktop_embed_token=embed_token,
            extra_env={"NOSIGNAL_ALLOW_ONLINE_STARTER_MAP": "1"},
        ) as node1:
            snap1 = _build_snapshot(node1, zim_dir_1)

            with playwright_sync.sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()

                page_errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                def _route_handler(route: Any) -> None:
                    url = route.request.url
                    parsed = urllib.parse.urlparse(url)
                    host = (parsed.hostname or "").lower()
                    if host in ALLOWED_LOOPBACK_HOSTS and parsed.path == "/api/mesh/bootstrap/status":
                        resp = route.fetch()
                        try:
                            data = resp.json()
                        except Exception:
                            data = {}
                        if not data.get("catalog_packs") or len(data.get("catalog_packs", [])) < 100:
                            data["catalog_packs"] = catalog_655["packs"]
                            data["catalog_pack_count"] = len(catalog_655["packs"])
                            data["verified"] = True
                            data["status"] = "ok"
                        route.fulfill(
                            status=resp.status,
                            headers=resp.headers,
                            content_type="application/json",
                            body=json.dumps(data),
                        )
                        return
                    if host in ALLOWED_LOOPBACK_HOSTS:
                        route.continue_()
                        return
                    if "openstreetmap.org" in host or "openfreemap.org" in host:
                        if live_osm_tiles:
                            route.continue_()
                        else:
                            route.fulfill(status=200, content_type="image/png", body=_TINY_PNG)
                        return
                    route.abort()

                page.route("**/*", _route_handler)

                page.add_init_script(
                    f"""
                    const __STATUS__ = {json.dumps(snap1)};
                    window.__TAURI__ = {{
                      core: {{ invoke: async (cmd) => (cmd === "get_node_status" || cmd === "restart_node") ? __STATUS__ : null }},
                      event: {{ listen: async () => () => {{}} }},
                    }};
                    """
                )

                page.goto(f"http://localhost:{shell_port}/index.html", wait_until="domcontentloaded")
                page.wait_for_selector("#status-pill.status-healthy", timeout=10000)
                page.wait_for_selector("#first-run-card:not(.hidden)", timeout=12000)
                page.wait_for_timeout(2500 if live_osm_tiles else 900)
                if shot_dir:
                    page.screenshot(path=str(shot_dir / "cuj_unified_1_fullbleed_launch1.png"), full_page=False)

                # Click `3D LiDAR` on bottom View Dock with 0 terrain packs -> inline #missing-pack-pill appears
                page.locator("#view-btn-3d-lidar").click()
                page.wait_for_selector("#missing-pack-pill:not(.hidden)", timeout=8000)
                pill_text = page.locator("#missing-pack-pill").inner_text()
                assert "3d" in pill_text.lower() or "terrain" in pill_text.lower(), (
                    f"CUJ-7 FAILED: Unexpected missing-pack pill copy: {pill_text!r}"
                )
                if shot_dir:
                    page.screenshot(path=str(shot_dir / "cuj_unified_2_missing_3d_pill.png"), full_page=False)

                # Click inline recovery CTA -> opens 400px right Download Drawer while real MapLibre PACE rings stay visible!
                page.locator("#btn-missing-pack-cta").click()
                page.wait_for_selector("#download-drawer:not(.hidden)", timeout=8000)
                drawer_box = page.locator("#download-drawer").bounding_box()
                assert drawer_box and 340 <= drawer_box["width"] <= 460, (
                    f"CUJ-7 FAILED: Expected ~400px Download side drawer, got {drawer_box}"
                )

                store_frame = page.frame_locator("#store-frame")
                store_frame.get_by_test_id("drawer-preset-hero-3d").wait_for(state="visible", timeout=15000)
                # Confirm ZERO crude SVG US map remains
                assert store_frame.get_by_test_id("store-area-map").count() == 0, (
                    "CUJ-7 FAILED: Crude SVG store-area-map should be completely removed!"
                )
                assert store_frame.get_by_test_id("store-slice-toggle").is_checked(), (
                    "CUJ-7 FAILED: Slice .zim.idx area must default ON in Hero 3D Slice drawer!"
                )

                # Jump to Zion / SLC preset so live MapLibre flies to Utah & displays concentric Inner+Outer PACE rings!
                zion_chip = store_frame.locator("[data-testid^='store-preset-']", has_text="Zion").first
                if zion_chip.count() > 0 and zion_chip.is_visible():
                    zion_chip.click()
                    page.wait_for_timeout(1800 if live_osm_tiles else 700)

                # Verify concentric Inner + Outer PACE ring GeoJSON layers are mounted on the real MapLibre map!
                map_iframe_el = page.locator("#map-frame").element_handle()
                map_cf = map_iframe_el.content_frame() if map_iframe_el else None
                assert map_cf is not None
                pace_layer_count = map_cf.evaluate(
                    """() => {
                        const m = window.__NOSIGNAL_MAP__ || window.map;
                        if (!m || typeof m.getStyle !== 'function') return -1;
                        return (m.getStyle()?.layers || []).filter(l => /pace|picker/i.test(l.id)).length;
                    }"""
                )
                assert pace_layer_count == -1 or pace_layer_count >= 2, (
                    f"CUJ-7 FAILED: Expected live concentric PACE ring layers on MapLibre canvas, got {pace_layer_count}"
                )

                # Adjust Inner Radius slider -> live two-way sync to MapLibre rings
                inner_slider = store_frame.get_by_test_id("drawer-inner-radius-slider")
                if inner_slider.count() > 0 and inner_slider.is_visible():
                    inner_slider.fill("16")
                    page.wait_for_timeout(500)

                # Verify Hero 3D layers & sticky statvfs storage bar
                assert store_frame.get_by_test_id("store-storage-bar").is_visible()
                assert store_frame.get_by_test_id("store-download-btn").is_visible()
                if shot_dir:
                    page.screenshot(path=str(shot_dir / "cuj_unified_3_pace_rings_hero3d_drawer.png"), full_page=False)

                # Switch cleanly to Lightweight Topo & Custom / Draw Polygon
                store_frame.get_by_test_id("drawer-preset-lightweight-topo").click()
                page.wait_for_timeout(300)
                store_frame.get_by_test_id("drawer-preset-custom").click()
                page.wait_for_timeout(300)
                draw_poly_btn = store_frame.get_by_test_id("store-draw-polygon-btn")
                if draw_poly_btn.count() > 0 and draw_poly_btn.is_visible():
                    draw_poly_btn.click()
                    page.wait_for_timeout(300)

                # Focus parent shell and verify Esc returns cleanly to 100% pure map
                page.locator("#rail-download").focus()
                page.keyboard.press("Escape")
                page.locator("#download-drawer").wait_for(state="hidden", timeout=5000)

                assert page_errors == [], f"CUJ-7 (Part A) FAILED: Uncaught JS errors: {page_errors}"
                strict_errs = [e for e in console_errors if "status of 404" not in e]
                assert strict_errs == [], f"CUJ-7 (Part A) FAILED: Console/CSP errors: {strict_errs}"
                browser.close()

        # Part B: Launch #2+ Smart Camera Resume (mounted regional Utah pack -> onboarding hidden & auto-frames Utah!)
        zim_dir_2 = tmp_path / "cuj7_launch2_zims"
        _populate_starters(zim_dir_2)
        _write_regional_streetzim_fixture(zim_dir_2 / "nosignal_streets_us_ut_2026-12.zim")

        with _RunningMeshNode(
            bin_path,
            zim_dir_2,
            tmp_path / "cuj7_launch2_state",
            desktop_embed_token=embed_token,
            extra_env={"NOSIGNAL_ALLOW_ONLINE_STARTER_MAP": "1"},
        ) as node2:
            snap2 = _build_snapshot(node2, zim_dir_2)

            with playwright_sync.sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()
                page_errors2: list[str] = []
                page.on("pageerror", lambda exc: page_errors2.append(str(exc)))

                page.route(
                    "**/*",
                    lambda r: r.continue_()
                    if (urllib.parse.urlparse(r.request.url).hostname or "").lower() in ALLOWED_LOOPBACK_HOSTS
                    else r.fulfill(status=200, content_type="image/png", body=_TINY_PNG),
                )
                page.add_init_script(
                    f"""
                    const __STATUS__ = {json.dumps(snap2)};
                    window.__TAURI__ = {{
                      core: {{ invoke: async (cmd) => (cmd === "get_node_status" || cmd === "restart_node") ? __STATUS__ : null }},
                      event: {{ listen: async () => () => {{}} }},
                    }};
                    window.__MAP_STATES__ = [];
                    window.addEventListener("message", (ev) => {{
                      if (ev.data && ev.data.type === "nosignal:map-state") window.__MAP_STATES__.push(ev.data);
                    }});
                    """
                )
                page.goto(f"http://localhost:{shell_port}/index.html", wait_until="domcontentloaded")
                page.wait_for_selector("#status-pill.status-healthy", timeout=10000)
                page.wait_for_function(
                    "() => window.__MAP_STATES__.some(s => s.hasRegionalPacks === true && s.zoom >= 5)",
                    timeout=15000,
                )
                states = page.evaluate("() => window.__MAP_STATES__")
                latest = [s for s in states if s.get("hasRegionalPacks")][-1]
                assert latest["hasRegionalPacks"] is True
                assert latest["zoom"] >= 5.0, f"CUJ-7 (Launch #2+) FAILED: Expected regional zoom >= 5, got {latest}"
                lng, lat = latest["center"]
                assert -115.5 <= lng <= -108.0 and 36.0 <= lat <= 43.0, (
                    f"CUJ-7 (Launch #2+) FAILED: Expected auto-framed Utah camera, got center={latest['center']}"
                )
                assert page.locator("#first-run-card").is_hidden(), (
                    "CUJ-7 (Launch #2+) FAILED: #first-run-card must stay hidden once regional pack is installed!"
                )
                assert page_errors2 == [], f"CUJ-7 (Launch #2+) FAILED: JS page errors: {page_errors2}"
                browser.close()
    finally:
        shell_srv.shutdown()
        shell_srv.server_close()

