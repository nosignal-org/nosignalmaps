"""Tests for NoSignalMesh Console File Tool, Storage/Share Config, and Pure-SVG Charts/Gauges."""

from __future__ import annotations

import http.server
import json
import mimetypes
from pathlib import Path
import socketserver
import threading
from urllib.parse import urlparse

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from playwright.sync_api import sync_playwright
import pytest
import requests

from terrazim.mesh import MeshNodeService, create_mesh_server

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"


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


def _make_sample_zim(path: Path, region: str = "demo", title: str = "Demo Terrain") -> Path:
    with Creator(path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", region)
        creator.add_metadata("Title", title)
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>demo</body></html>"))
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", b"\x11" * 2048))
    return path


def _make_sample_idx(zim_path: Path, *, tile_count: int = 128, region: str = "demo") -> Path:
    idx_path = Path(f"{zim_path}.idx")
    idx_path.write_text(
        json.dumps(
            {
                "region": region,
                "title": f"Index for {region}",
                "tile_count": tile_count,
                "bounds": [-120.5, 37.2, -119.5, 38.1],
                "tiers": {},
            }
        ),
        encoding="utf-8",
    )
    return idx_path


def test_python_mesh_storage_file_tool_and_timeseries_api(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    share = tmp_path / "share"
    state = tmp_path / "state"
    downloads.mkdir()
    share.mkdir()
    state.mkdir()

    share_zim = _make_sample_zim(share / "nosignal_marine_reef.zim", region="reef", title="Marine Reef")
    _make_sample_idx(share_zim, tile_count=64, region="reef")

    svc = MeshNodeService(downloads_dir=downloads, state_dir=state)
    try:
        # Timeseries validation & bucketing
        svc.policy.record_transfer(
            {
                "direction": "upload",
                "peer_node_id": "peer-wan-1",
                "peer_addr": "198.51.100.10",
                "transport": "iroh_relay",
                "archive": "demo.zim",
                "bytes_total": 4096,
                "bytes_done": 4096,
                "state": "completed",
            }
        )
        svc.policy.record_transfer(
            {
                "direction": "download",
                "peer_node_id": "peer-lan-1",
                "peer_addr": "10.0.0.25",
                "transport": "lan_mdns",
                "archive": "demo.zim",
                "bytes_total": 8192,
                "bytes_done": 8192,
                "state": "completed",
            }
        )
        ts_resp = svc.dispatch_request("GET", "/api/mesh/timeseries?window=1m&limit=10")
        assert ts_resp.status == 200
        ts_data = json.loads(ts_resp.body)
        assert ts_data["window"] == "1m"
        assert ts_data["bucket_seconds"] == 60
        assert len(ts_data["points"]) >= 1
        assert ts_data["summary"]["total_upload_bytes"] == 4096
        assert ts_data["summary"]["total_download_bytes"] == 8192

        bad_ts = svc.dispatch_request("GET", "/api/mesh/timeseries?window=5y")
        assert bad_ts.status == 422

        # Storage config rejects traversal / system roots
        for bad_dir in ("/etc", "/etc/ssh", "relative/dir", "/tmp/../etc"):
            r = svc.dispatch_request(
                "PUT",
                "/api/mesh/storage/config",
                body_bytes=json.dumps({"downloads_dir": bad_dir}).encode("utf-8"),
            )
            assert r.status == 422, f"expected 422 for {bad_dir}"

        # Valid storage config update persists & scans read-only share
        r_ok = svc.dispatch_request(
            "PUT",
            "/api/mesh/storage/config",
            body_bytes=json.dumps(
                {
                    "downloads_dir": str(downloads),
                    "extra_scan_dirs": [str(share)],
                    "max_storage_mib": 4096,
                }
            ).encode("utf-8"),
        )
        assert r_ok.status == 200
        sc_data = json.loads(r_ok.body)
        assert sc_data["max_storage_mib"] == 4096
        assert len(sc_data["shares"]) == 2
        assert (state / "storage_config.json").is_file()

        inv = svc.get_inventory(refresh=True)
        share_entry = next(a for a in inv["archives"] if a["filename"] == "nosignal_marine_reef.zim")
        assert share_entry["path_role"] == "mounted_share"
        assert share_entry["deletable"] is False

        # Cannot delete from read-only mounted share
        del_share = svc.dispatch_request(
            "DELETE",
            "/api/mesh/files/nosignal_marine_reef.zim",
            headers={"X-Confirm-Delete": "true"},
        )
        assert del_share.status == 403

        # Upload security validation
        for bad_name in ("../evil.zim", "dir/a.zim", "payload.exe", ".secret.zim"):
            up_bad = svc.dispatch_request(
                "POST",
                "/api/mesh/files/upload",
                body_bytes=b"abc",
                headers={"X-Filename": bad_name},
            )
            assert up_bad.status == 422, f"expected 422 for {bad_name}"

        # Valid upload (.zim + .zim.idx)
        src_zim = _make_sample_zim(tmp_path / "src.zim", region="upload_test", title="Uploaded Pack")
        zim_bytes = src_zim.read_bytes()
        up_ok = svc.dispatch_request(
            "POST",
            "/api/mesh/files/upload",
            body_bytes=zim_bytes,
            headers={"X-Filename": "nosignal_terrain_upload.zim"},
        )
        assert up_ok.status == 201
        up_json = json.loads(up_ok.body)
        assert up_json["status"] == "uploaded"
        assert up_json["blake3_root"]

        # Duplicate rejected (409); overwrite succeeds (201)
        up_dup = svc.dispatch_request(
            "POST",
            "/api/mesh/files/upload",
            body_bytes=zim_bytes,
            headers={"X-Filename": "nosignal_terrain_upload.zim"},
        )
        assert up_dup.status == 409

        up_ow = svc.dispatch_request(
            "POST",
            "/api/mesh/files/upload?overwrite=1",
            body_bytes=zim_bytes,
            headers={"X-Filename": "nosignal_terrain_upload.zim"},
        )
        assert up_ow.status == 201

        idx_bytes = json.dumps({"tile_count": 33, "region": "upload_test", "bounds": [-121, 38, -120, 39]}).encode("utf-8")
        up_idx = svc.dispatch_request(
            "POST",
            "/api/mesh/files/upload",
            body_bytes=idx_bytes,
            headers={"X-Filename": "nosignal_terrain_upload.zim.idx"},
        )
        assert up_idx.status == 201

        # Inspect returns paired metadata
        insp = svc.dispatch_request("GET", "/api/mesh/files/nosignal_terrain_upload.zim/inspect")
        assert insp.status == 200
        insp_data = json.loads(insp.body)
        assert insp_data["idx_present"] is True
        assert insp_data["idx_tile_count"] == 33
        assert insp_data["deletable"] is True

        # Delete requires confirmation header
        del_nc = svc.dispatch_request("DELETE", "/api/mesh/files/nosignal_terrain_upload.zim")
        assert del_nc.status == 400

        del_ok = svc.dispatch_request(
            "DELETE",
            "/api/mesh/files/nosignal_terrain_upload.zim?delete_idx=1",
            headers={"X-Confirm-Delete": "true"},
        )
        assert del_ok.status == 200
        assert not (downloads / "nosignal_terrain_upload.zim").exists()
        assert not (downloads / "nosignal_terrain_upload.zim.idx").exists()
    finally:
        svc.close()


def _start_gateway(node_base: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _proxy(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else None
            hdrs = {}
            for k in ("Content-Type", "X-Filename", "X-Confirm-Delete", "X-NoSignal-Transport"):
                v = self.headers.get(k)
                if v:
                    hdrs[k] = v
            r = requests.request(method, f"{node_base}{self.path}", data=body, headers=hdrs, timeout=15)
            self.send_response(r.status_code)
            self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(r.content)))
            self.send_header("Connection", "close")
            self.end_headers()
            if r.content:
                self.wfile.write(r.content)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self._proxy("GET")
                return
            rel = parsed.path.lstrip("/")
            if not rel or parsed.path.endswith("/"):
                rel = f"{rel}index.html"
            fp = (SITE_DIR / rel).resolve()
            if not str(fp).startswith(str(SITE_DIR.resolve())) or not fp.is_file():
                self.send_response(404)
                self.end_headers()
                return
            data = fp.read_bytes()
            ctype, _ = mimetypes.guess_type(str(fp))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            self._proxy("POST")

        def do_PUT(self) -> None:
            self._proxy("PUT")

        def do_DELETE(self) -> None:
            self._proxy("DELETE")

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = Server(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_mesh_console_file_tool_storage_and_charts_e2e(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    share = tmp_path / "share"
    state = tmp_path / "state"
    downloads.mkdir()
    share.mkdir()
    state.mkdir()

    z1 = _make_sample_zim(downloads / "nosignal_terrain_ridge.zim", region="ridge", title="Ridge Terrain")
    _make_sample_idx(z1, tile_count=96, region="ridge")
    z2 = _make_sample_zim(share / "nosignal_marine_sound.zim", region="sound", title="Sound Chart")
    _make_sample_idx(z2, tile_count=48, region="sound")

    upload_zim = _make_sample_zim(tmp_path / "nosignal_trails_loop.zim", region="loop", title="Loop Trails")
    upload_idx = _make_sample_idx(upload_zim, tile_count=22, region="loop")

    node_srv = create_mesh_server(host="127.0.0.1", port=0, downloads_dir=downloads, state_dir=state)
    node_srv.mesh_service.policy.record_transfer(
        {
            "direction": "upload",
            "peer_node_id": "peer-wan-test",
            "peer_addr": "198.51.100.42",
            "transport": "iroh_relay",
            "archive": "nosignal_terrain_ridge.zim",
            "bytes_total": 16384,
            "bytes_done": 16384,
            "state": "completed",
        }
    )
    node_srv.mesh_service.policy.record_transfer(
        {
            "direction": "download",
            "peer_node_id": "peer-lan-test",
            "peer_addr": "10.0.0.18",
            "transport": "lan_mdns",
            "archive": "nosignal_terrain_ridge.zim",
            "bytes_total": 32768,
            "bytes_done": 32768,
            "state": "completed",
        }
    )
    node_port = node_srv.server_address[1]
    node_thread = threading.Thread(target=node_srv.serve_forever, daemon=True)
    node_thread.start()
    gw = _start_gateway(f"http://127.0.0.1:{node_port}")
    gw_url = f"http://127.0.0.1:{gw.server_address[1]}/mesh/"

    console_errors: list[str] = []
    page_errors: list[str] = []
    external_requests: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            def _check_route(route) -> None:
                url = route.request.url
                if url.startswith(f"http://127.0.0.1:{gw.server_address[1]}") or url.startswith("data:"):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", _check_route)
            page.goto(gw_url, wait_until="networkidle")
            page.locator("#basic-view").wait_for(state="visible", timeout=5000)
            page.locator('[data-view-mode="advanced"]').click()
            page.wait_for_selector('[data-archive-row="nosignal_terrain_ridge.zim"]', timeout=10000)

            # 1. Verify SVG gauges, throughput chart, and storage donut render with non-zero box
            for sel in (
                "#gauge-quota-svg svg",
                "#gauge-storage-svg svg",
                "#gauge-swarm-svg svg",
                '[data-testid="throughput-chart-svg"] svg',
                '[data-testid="storage-donut-svg"] svg',
            ):
                box = page.locator(sel).bounding_box()
                assert box is not None and box["width"] > 20 and box["height"] > 20, f"bad box for {sel}: {box}"

            # Switch throughput chart range pills
            page.click('[data-ts-window="1h"]')
            page.wait_for_timeout(150)
            assert page.locator('[data-ts-window="1h"]').get_attribute("aria-selected") == "true"
            page.click('[data-ts-window="1d"]')
            page.wait_for_timeout(150)
            assert page.locator('[data-ts-window="1d"]').get_attribute("aria-selected") == "true"

            # 2. Storage Location & Mounted Shares form validation + save + reload persistence
            page.fill("#storage_downloads_dir", "/etc")
            page.click("#save-storage-config-btn")
            page.wait_for_selector("#storage-config-feedback.is-error", timeout=5000)

            page.fill("#storage_downloads_dir", str(downloads))
            page.fill("#storage_extra_dirs", str(share))
            page.fill("#storage_max_mib", "1024")
            page.click("#save-storage-config-btn")
            page.wait_for_selector("#storage-config-feedback.is-success", timeout=5000)

            page.reload(wait_until="networkidle")
            page.wait_for_selector('[data-archive-row="nosignal_marine_sound.zim"]', timeout=10000)
            assert page.locator("#storage_max_mib").input_value() == "1024"
            assert str(share) in page.locator("#storage_extra_dirs").input_value()
            # Read-only mounted share row has disabled Delete button
            assert page.locator('[data-archive-row="nosignal_marine_sound.zim"] [data-delete-file]').is_disabled()

            # 3. Upload .zim + .zim.idx via ZIM Pack & File Tool
            page.set_input_files("#pack-file-input", [str(upload_zim), str(upload_idx)])
            page.wait_for_selector('[data-archive-row="nosignal_trails_loop.zim"]', timeout=10000)

            # Inspect inline drawer
            page.click('[data-archive-row="nosignal_trails_loop.zim"] [data-inspect-file]')
            page.wait_for_selector('[data-inspect-drawer="nosignal_trails_loop.zim"]', timeout=5000)
            drawer_text = page.locator('[data-inspect-drawer="nosignal_trails_loop.zim"]').inner_text()
            assert "22 tiles" in drawer_text

            # 2-click inline delete
            del_btn = page.locator('[data-archive-row="nosignal_trails_loop.zim"] [data-delete-file]')
            del_btn.click()
            assert "Confirm Delete" in del_btn.inner_text()
            del_btn.click()
            page.wait_for_timeout(400)
            assert page.locator('[data-archive-row="nosignal_trails_loop.zim"]').count() == 0
            assert not (downloads / "nosignal_trails_loop.zim").exists()
            assert not (downloads / "nosignal_trails_loop.zim.idx").exists()

            # Mobile viewport check (zero horizontal overflow)
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(150)
            overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 2, f"mobile horizontal overflow: {overflow}px"

            browser.close()
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()

    assert external_requests == [], f"unexpected external requests: {external_requests}"
    assert page_errors == [], f"page errors: {page_errors}"
    # Allow only the expected 422 response log from our negative /etc validation test
    unexpected_console = [e for e in console_errors if "422" not in e]
    assert unexpected_console == [], f"unexpected console errors: {unexpected_console}"
