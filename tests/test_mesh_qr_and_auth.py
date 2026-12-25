"""Tests for NoSignalMesh QR SVG endpoints and first-boot operator authentication."""

from __future__ import annotations

import http.server
import json
import mimetypes
from pathlib import Path
import socketserver
import threading
from urllib.parse import urlparse

from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from playwright.sync_api import Page, Route, sync_playwright
import pytest
import requests

from terrazim.mesh import MeshNodeService, create_mesh_server
from terrazim.mesh.auth import SESSION_COOKIE_NAME

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"

BOOTSTRAP_PW = "InitBootPass!2026"
ROTATED_PW = "RotatedStrongPass!2026"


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


def _make_sample_zim(path: Path, region: str = "yosemite", title: str = "Yosemite Demo") -> Path:
    with Creator(path).config_compression(Compression.none) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", region)
        creator.add_metadata("Title", title)
        creator.add_item(_BytesItem("index.html", "text/html", b"<html><body>demo</body></html>"))
        creator.add_item(_BytesItem("tiles/0/0/0.bin", "application/octet-stream", b"\x22" * 2048))
    return path


def _make_sample_idx(zim_path: Path, *, tile_count: int = 48, region: str = "yosemite") -> Path:
    idx_path = Path(f"{zim_path}.idx")
    idx_path.write_text(
        json.dumps(
            {
                "region": region,
                "title": f"Index for {region}",
                "tile_count": tile_count,
                "bounds": [-119.8, 37.6, -119.4, 37.9],
                "tiers": {},
            }
        ),
        encoding="utf-8",
    )
    return idx_path


def _extract_session_cookie(set_cookie_header: str) -> str:
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie_header
    return set_cookie_header.split(";", 1)[0].strip()


def test_mesh_qr_endpoints_svg_and_json(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    zim_name = "nosignal_terrain_qr_demo.zim"
    zpath = _make_sample_zim(downloads / zim_name, region="qr-demo", title="QR Demo Pack")
    _make_sample_idx(zpath, tile_count=32, region="qr-demo")

    svc = MeshNodeService(downloads_dir=downloads, state_dir=state)
    try:
        assert svc.auth.enabled is False

        # Node QR: SVG
        r_node_svg = svc.dispatch_request("GET", "/api/mesh/qr?format=svg&size=240")
        assert r_node_svg.status == 200
        assert r_node_svg.headers["Content-Type"].startswith("image/svg+xml")
        node_svg_text = r_node_svg.body.decode("utf-8")
        assert "<svg" in node_svg_text
        assert "<script" not in node_svg_text.lower()

        # Node QR: JSON
        r_node_json = svc.dispatch_request("GET", "/api/mesh/qr?format=json&size=240")
        assert r_node_json.status == 200
        node_json = json.loads(r_node_json.body)
        assert node_json["mode"] == "node"
        assert node_json["uri"].startswith("nosignalmesh://node/")
        assert isinstance(node_json["qr_version"], int) and 1 <= node_json["qr_version"] <= 15
        assert "<svg" in node_json["svg"]

        # Archive QR: mode=blob (SVG & JSON)
        r_blob_svg = svc.dispatch_request("GET", f"/api/mesh/files/{zim_name}/qr?mode=blob&format=svg")
        assert r_blob_svg.status == 200
        assert r_blob_svg.headers["Content-Type"].startswith("image/svg+xml")
        assert "<svg" in r_blob_svg.body.decode("utf-8")

        r_blob_json = svc.dispatch_request("GET", f"/api/mesh/files/{zim_name}/qr?mode=blob&format=json")
        assert r_blob_json.status == 200
        blob_json = json.loads(r_blob_json.body)
        assert blob_json["filename"] == zim_name
        assert blob_json["mode"] == "blob"
        assert blob_json["uri"].startswith("nosignalmesh://blob/")
        assert isinstance(blob_json["qr_version"], int) and 1 <= blob_json["qr_version"] <= 15
        assert "<svg" in blob_json["svg"]

        # Archive QR: mode=mission (SVG & JSON) — exact prefix from terrazim/mesh/qr_svg.py
        r_mission_svg = svc.dispatch_request("GET", f"/api/mesh/files/{zim_name}/qr?mode=mission&format=svg")
        assert r_mission_svg.status == 200
        assert r_mission_svg.headers["Content-Type"].startswith("image/svg+xml")
        assert "<svg" in r_mission_svg.body.decode("utf-8")

        r_mission_json = svc.dispatch_request("GET", f"/api/mesh/files/{zim_name}/qr?mode=mission&format=json")
        assert r_mission_json.status == 200
        mission_json = json.loads(r_mission_json.body)
        assert mission_json["filename"] == zim_name
        assert mission_json["mode"] == "mission"
        assert mission_json["uri"].startswith("nosignalmaps://m?v=1&d=")
        assert isinstance(mission_json["qr_version"], int) and 1 <= mission_json["qr_version"] <= 15
        assert "<svg" in mission_json["svg"]

        # Unknown file -> 404 FILE_NOT_FOUND
        r_missing = svc.dispatch_request("GET", "/api/mesh/files/does_not_exist.zim/qr?mode=blob&format=json")
        assert r_missing.status == 404
        assert json.loads(r_missing.body)["code"] == "FILE_NOT_FOUND"
    finally:
        svc.close()


def test_mesh_auth_lifecycle(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    svc = MeshNodeService(
        downloads_dir=downloads,
        state_dir=state,
        auth_enabled=True,
        admin_init_password=BOOTSTRAP_PW,
    )
    try:
        # Unauthenticated protected route -> 401 AUTH_REQUIRED
        r_sum_unauth = svc.dispatch_request("GET", "/api/mesh/summary")
        assert r_sum_unauth.status == 401
        assert json.loads(r_sum_unauth.body)["code"] == "AUTH_REQUIRED"

        # Exempt routes -> 200
        for exempt_path in ("/api/mesh/health", "/api/mesh/addr", "/api/mesh/auth/status"):
            r_ex = svc.dispatch_request("GET", exempt_path)
            assert r_ex.status == 200, f"expected 200 for {exempt_path}, got {r_ex.status}"
        status_unauth = json.loads(svc.dispatch_request("GET", "/api/mesh/auth/status").body)
        assert status_unauth["auth_enabled"] is True
        assert status_unauth["authenticated"] is False

        # Bad credentials -> 401 INVALID_CREDENTIALS; 5 failures trigger lockout (429 AUTH_LOCKED)
        lock_ip = "198.51.100.10"
        for i in range(5):
            r_bad = svc.dispatch_request(
                "POST",
                "/api/mesh/auth/login",
                body_bytes=json.dumps({"username": "admin", "password": f"WrongPass-{i}"}).encode("utf-8"),
                client_ip=lock_ip,
            )
            assert r_bad.status == 401
            assert json.loads(r_bad.body)["code"] == "INVALID_CREDENTIALS"

        r_locked = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/login",
            body_bytes=json.dumps({"username": "admin", "password": BOOTSTRAP_PW}).encode("utf-8"),
            client_ip=lock_ip,
        )
        assert r_locked.status == 429
        assert json.loads(r_locked.body)["code"] == "AUTH_LOCKED"

        # Valid bootstrap login from an unlocked IP -> 200 + Set-Cookie + must_change_password == True
        r_login = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/login",
            body_bytes=json.dumps({"username": "admin", "password": BOOTSTRAP_PW}).encode("utf-8"),
            client_ip="192.0.2.25",
        )
        assert r_login.status == 200
        set_cookie = r_login.headers.get("Set-Cookie", "")
        assert f"{SESSION_COOKIE_NAME}=" in set_cookie
        login_cookie = _extract_session_cookie(set_cookie)
        login_body = json.loads(r_login.body)
        assert login_body["must_change_password"] is True
        old_token = login_body["token"]
        old_headers = {"Cookie": login_cookie}

        # Protected route while must_change_password == True -> 403 PASSWORD_CHANGE_REQUIRED
        r_sum_blocked = svc.dispatch_request("GET", "/api/mesh/summary", headers=old_headers)
        assert r_sum_blocked.status == 403
        assert json.loads(r_sum_blocked.body)["code"] == "PASSWORD_CHANGE_REQUIRED"

        # Password change < 12 chars -> 422 PASSWORD_TOO_SHORT
        r_short = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/change-password",
            body_bytes=json.dumps({"current_password": BOOTSTRAP_PW, "new_password": "short123"}).encode("utf-8"),
            headers=old_headers,
        )
        assert r_short.status == 422
        assert json.loads(r_short.body)["code"] == "PASSWORD_TOO_SHORT"

        # Password change same as current -> 422 PASSWORD_UNCHANGED
        r_same = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/change-password",
            body_bytes=json.dumps({"current_password": BOOTSTRAP_PW, "new_password": BOOTSTRAP_PW}).encode("utf-8"),
            headers=old_headers,
        )
        assert r_same.status == 422
        assert json.loads(r_same.body)["code"] == "PASSWORD_UNCHANGED"

        # Valid >= 12-char rotation -> 200, rotates token/cookie, unlocks protected route, invalidates old token
        r_rot = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/change-password",
            body_bytes=json.dumps({"current_password": BOOTSTRAP_PW, "new_password": ROTATED_PW}).encode("utf-8"),
            headers=old_headers,
        )
        assert r_rot.status == 200
        rot_body = json.loads(r_rot.body)
        assert rot_body["must_change_password"] is False
        new_token = rot_body["token"]
        assert new_token != old_token
        new_cookie = _extract_session_cookie(r_rot.headers.get("Set-Cookie", ""))
        new_headers = {"Cookie": new_cookie}

        # Old token/cookie invalidated
        r_old_after = svc.dispatch_request("GET", "/api/mesh/summary", headers=old_headers)
        assert r_old_after.status == 401
        assert json.loads(r_old_after.body)["code"] == "AUTH_REQUIRED"
        r_old_bearer = svc.dispatch_request(
            "GET",
            "/api/mesh/summary",
            headers={"Authorization": f"Bearer {old_token}"},
        )
        assert r_old_bearer.status == 401

        # New token/cookie unlocks /api/mesh/summary
        r_sum_ok = svc.dispatch_request("GET", "/api/mesh/summary", headers=new_headers)
        assert r_sum_ok.status == 200
        r_bearer_ok = svc.dispatch_request(
            "GET",
            "/api/mesh/summary",
            headers={"Authorization": f"Bearer {new_token}"},
        )
        assert r_bearer_ok.status == 200

        # Logout -> 200 and revokes token -> 401
        r_logout = svc.dispatch_request("POST", "/api/mesh/auth/logout", headers=new_headers)
        assert r_logout.status == 200
        assert "Max-Age=0" in r_logout.headers.get("Set-Cookie", "")

        r_after_logout = svc.dispatch_request("GET", "/api/mesh/summary", headers=new_headers)
        assert r_after_logout.status == 401
        assert json.loads(r_after_logout.body)["code"] == "AUTH_REQUIRED"
    finally:
        svc.close()


def _start_auth_gateway(node_base: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _proxy(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else None
            hdrs: dict[str, str] = {"X-Real-IP": str(self.client_address[0])}
            for k in (
                "Content-Type",
                "Cookie",
                "Authorization",
                "X-Filename",
                "X-Confirm-Delete",
                "X-NoSignal-Transport",
                "X-TerraZIM-Transport",
            ):
                v = self.headers.get(k)
                if v:
                    hdrs[k] = v
            r = requests.request(
                method,
                f"{node_base}{self.path}",
                data=body,
                headers=hdrs,
                timeout=15,
                allow_redirects=False,
            )
            self.send_response(r.status_code)
            for k in ("Content-Type", "Set-Cookie", "Accept-Ranges", "Content-Range"):
                val = r.headers.get(k)
                if val:
                    self.send_header(k, val)
            self.send_header("Content-Length", str(len(r.content)))
            self.send_header("Connection", "close")
            self.end_headers()
            if r.content:
                self.wfile.write(r.content)

        def do_GET(self) -> None:  # noqa: N802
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
            if fp.suffix == ".svg":
                ctype = "image/svg+xml"
            elif fp.suffix == ".woff2":
                ctype = "font/woff2"
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            self._proxy("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._proxy("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._proxy("DELETE")

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv


def test_mesh_qr_and_auth_e2e_playwright(tmp_path: Path) -> None:
    if not (SITE_DIR / "mesh" / "index.html").is_file():
        pytest.skip("site/mesh/index.html missing")

    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    zim_name = "nosignal_terrain_e2e_qr.zim"
    zpath = _make_sample_zim(downloads / zim_name, region="e2e-qr", title="E2E QR Pack")
    _make_sample_idx(zpath, tile_count=24, region="e2e-qr")

    node_srv = create_mesh_server(
        "127.0.0.1",
        0,
        downloads_dir=downloads,
        state_dir=state,
        auth_enabled=True,
        admin_init_password=BOOTSTRAP_PW,
    )
    node_thread = threading.Thread(target=node_srv.serve_forever, daemon=True)
    node_thread.start()
    node_base = f"http://127.0.0.1:{node_srv.server_address[1]}"

    gw = _start_auth_gateway(node_base)
    gw_url = f"http://127.0.0.1:{gw.server_address[1]}/mesh/"

    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    allow_expected_http_errors = {"enabled": False}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page: Page = context.new_page()

            def _check_route(route: Route) -> None:
                url = route.request.url
                if (
                    url.startswith(f"http://127.0.0.1:{gw.server_address[1]}")
                    or url.startswith("data:")
                    or url.startswith("blob:")
                ):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", _check_route)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if (msg.type == "error" and not allow_expected_http_errors["enabled"])
                else None,
            )

            # 1. Opens /mesh/ -> #auth-modal visible in login mode
            page.goto(gw_url, wait_until="networkidle")
            page.locator("#auth-modal").wait_for(state="visible", timeout=5000)
            assert page.locator("#auth-login-form").is_visible() is True
            assert page.locator("#auth-change-form").is_visible() is False
            assert page.locator("#auth-controls").is_visible() is False

            # 2. Wrong password -> #auth-login-error visible
            allow_expected_http_errors["enabled"] = True
            page.fill("#auth-username", "admin")
            page.fill("#auth-password", "WrongPassword123!")
            page.click("#auth-login-submit")
            page.locator("#auth-login-error").wait_for(state="visible", timeout=5000)
            assert page.locator("#auth-login-error").inner_text().strip() != ""
            allow_expected_http_errors["enabled"] = False

            # 3. Bootstrap login -> mandatory #auth-change-form visible, Cancel hidden
            page.fill("#auth-password", BOOTSTRAP_PW)
            page.click("#auth-login-submit")
            page.locator("#auth-change-form").wait_for(state="visible", timeout=5000)
            assert page.locator("#auth-change-cancel-btn").is_visible() is False
            assert page.locator("#auth-change-mandatory-note").is_visible() is True

            # 4. Short password rejected -> stays on #auth-change-form with error
            page.fill("#auth-current-password", BOOTSTRAP_PW)
            page.fill("#auth-new-password", "short123")
            page.fill("#auth-confirm-password", "short123")
            page.click("#auth-change-submit")
            page.locator("#auth-change-error").wait_for(state="visible", timeout=5000)
            assert page.locator("#auth-change-form").is_visible() is True
            assert "12" in page.locator("#auth-change-error").inner_text()

            # 5. Valid >= 12-char rotation -> modal closes, #auth-controls visible, KPI strip loads live data
            page.fill("#auth-new-password", ROTATED_PW)
            page.fill("#auth-confirm-password", ROTATED_PW)
            page.click("#auth-change-submit")
            page.locator("#auth-modal").wait_for(state="hidden", timeout=5000)
            page.locator("#auth-controls").wait_for(state="visible", timeout=5000)
            assert page.locator("#auth-user-label").inner_text().strip() == "admin"
            assert page.locator("#open-change-password-btn").is_visible() is True
            assert page.locator("#logout-btn").is_visible() is True

            page.wait_for_function(
                "() => (document.getElementById('status-node-id')?.textContent || '').trim() !== '—'",
                timeout=10000,
            )
            assert page.locator("#basic-view").is_visible() is True
            page.locator('[data-view-mode="advanced"]').click()
            page.locator("#advanced-view").wait_for(state="visible", timeout=5000)
            assert page.locator("#kpi-shared-total").inner_text().strip() != "—"
            assert page.locator(f'[data-archive-row="{zim_name}"]').is_visible() is True

            # 6. Local Node QR modal
            page.locator("#show-node-qr-btn").click()
            page.locator("#qr-modal").wait_for(state="visible", timeout=5000)
            page.wait_for_function(
                "() => (document.getElementById('qr-uri-text')?.value || '').startsWith('nosignalmesh://node/')",
                timeout=5000,
            )
            node_svg_box = page.locator("#qr-svg-box svg").bounding_box()
            assert node_svg_box is not None and node_svg_box["width"] > 100 and node_svg_box["height"] > 100
            assert page.locator("#qr-uri-text").input_value().startswith("nosignalmesh://node/")
            page.click("#qr-modal-close")
            page.locator("#qr-modal").wait_for(state="hidden", timeout=5000)

            # 7. Archive row QR modal (blob -> mission)
            page.locator(f'[data-archive-row="{zim_name}"] [data-testid="qr-file-btn"]').click()
            page.locator("#qr-modal").wait_for(state="visible", timeout=5000)
            page.wait_for_function(
                "() => (document.getElementById('qr-uri-text')?.value || '').startsWith('nosignalmesh://blob/')",
                timeout=5000,
            )
            blob_svg_box = page.locator("#qr-svg-box svg").bounding_box()
            assert blob_svg_box is not None and blob_svg_box["width"] > 100 and blob_svg_box["height"] > 100

            page.click('[data-qr-mode="mission"]')
            page.wait_for_function(
                "() => (document.getElementById('qr-uri-text')?.value || '').startsWith('nosignalmaps://m?v=1&d=')",
                timeout=5000,
            )
            mission_svg_box = page.locator("#qr-svg-box svg").bounding_box()
            assert mission_svg_box is not None and mission_svg_box["width"] > 100 and mission_svg_box["height"] > 100
            page.click("#qr-modal-close")
            page.locator("#qr-modal").wait_for(state="hidden", timeout=5000)

            # 8. Sign Out -> re-locks back to #auth-modal login form
            page.click("#logout-btn")
            page.locator("#auth-modal").wait_for(state="visible", timeout=5000)
            assert page.locator("#auth-login-form").is_visible() is True
            assert page.locator("#auth-controls").is_visible() is False

            browser.close()
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()

    assert external_requests == [], f"External requests found: {external_requests}"
    assert page_errors == [], f"Uncaught page errors found: {page_errors}"
    assert console_errors == [], f"Unexpected console errors found: {console_errors}"
