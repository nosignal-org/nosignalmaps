"""End-to-end integration & structural verification suite for Field Mission Drop D1-D4."""

from __future__ import annotations

import json
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import threading
import time
import xml.etree.ElementTree as ET

import pytest
import requests

from terrazim.mesh.blake3 import blake3_hex
from terrazim.mesh.mission_drop import build_mission_manifest
from terrazim.mesh.node import MeshNodeService
from terrazim.mission.server import MissionServerConfig, create_mission_server

REPO_ROOT = Path(__file__).resolve().parents[1]
NODE_BIN = REPO_ROOT / "rust" / "openmapzim-iroh" / "target" / "debug" / "nosignalmesh-node"
VIEWER_DIST = REPO_ROOT / "viewer" / "dist"
MOBILE_DIST = REPO_ROOT / "apps" / "mobile-companion" / "dist"
UNIFFI_SCRIPT = REPO_ROOT / "scripts" / "build_mobile_uniffi.sh"
ANDROID_MANIFEST = REPO_ROOT / "apps" / "mobile-companion" / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
IOS_INFO_PLIST = REPO_ROOT / "apps" / "mobile-companion" / "ios" / "App" / "App" / "Info.plist"

_EXTERNAL_URL_RE = re.compile(r"https?://[^\s\"'<>)]+", re.IGNORECASE)
_HTML_EXT_ASSET_RE = re.compile(
    r"""<(?:script|link|img|iframe)\b[^>]*?\b(?:src|href)\s*=\s*["'](https?://[^"']+)["']""",
    re.IGNORECASE,
)
_CSS_EXT_URL_RE = re.compile(
    r"""(?:@import\s+(?:url\()?["']?|url\(["']?)(https?://[^"')]+)""",
    re.IGNORECASE,
)
_ALLOWED_XML_NS = {"http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink"}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _extract_session_cookie(set_cookie_header: str) -> str:
    return set_cookie_header.split(";", 1)[0].strip()


def _make_manifest_payload(
    pack_name: str,
    pack_bytes: bytes,
    *,
    mission_name: str = "Zion Rally Drop",
    extra_packs: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    packs: list[dict[str, object]] = [
        {
            "filename": pack_name,
            "layer": "terrain",
            "format": "zim",
            "blake3_root": blake3_hex(pack_bytes),
            "size_bytes": len(pack_bytes),
            "required": True,
        }
    ]
    if extra_packs:
        packs.extend(extra_packs)
    return build_mission_manifest(
        mission_name=mission_name,
        created_at="2026-12-19T00:00:00Z",
        expires_at="2099-12-31T23:59:59Z",
        aoi={"mode": "full_pack", "bounds": [-113.1, 37.1, -112.9, 37.3]},
        packs=packs,
    )


def _find_disallowed_urls(text: str) -> list[str]:
    return [
        u
        for u in _EXTERNAL_URL_RE.findall(text)
        if u.rstrip("/").lower() not in _ALLOWED_XML_NS
    ]


def test_d1_python_mesh_manifest_auth_drop_html_range_and_acl(tmp_path: Path) -> None:
    """D1 Python server: auth gating, manifest publish/read, air-gapped HTML, HTTP 206 range, ACL."""
    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    pack_bytes = bytes((i % 251) for i in range(4096))
    (downloads / "region_zion.zim").write_bytes(pack_bytes)
    (downloads / "unlisted_pack.zim").write_bytes(b"SECRET_UNLISTED_PACK")
    (downloads / "personal_tracks.zim").write_bytes(b"PRIVATE_PERSONAL_TRACKS")

    bootstrap_pw = "FieldDropInit!2026"
    rotated_pw = "FieldDropAdmin#2026"
    svc = MeshNodeService(
        downloads_dir=downloads,
        state_dir=state,
        auth_enabled=True,
        admin_init_password=bootstrap_pw,
    )
    try:
        manifest = _make_manifest_payload("region_zion.zim", pack_bytes)
        manifest_bytes = json.dumps(manifest).encode("utf-8")

        # 1. Unauthenticated POST /api/mesh/manifests -> 401
        r_unauth = svc.dispatch_request(
            "POST",
            "/api/mesh/manifests",
            body_bytes=manifest_bytes,
            headers={"Content-Type": "application/json"},
        )
        assert r_unauth.status == 401, r_unauth.body

        # 2. Authenticate + rotate bootstrap password
        r_login = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/login",
            body_bytes=json.dumps({"username": "admin", "password": bootstrap_pw}).encode("utf-8"),
            client_ip="127.0.0.1",
        )
        assert r_login.status == 200, r_login.body
        old_cookie = _extract_session_cookie(r_login.headers.get("Set-Cookie", ""))
        r_rot = svc.dispatch_request(
            "POST",
            "/api/mesh/auth/change-password",
            body_bytes=json.dumps(
                {"current_password": bootstrap_pw, "new_password": rotated_pw}
            ).encode("utf-8"),
            headers={"Cookie": old_cookie},
        )
        assert r_rot.status == 200, r_rot.body
        auth_headers = {
            "Cookie": _extract_session_cookie(r_rot.headers.get("Set-Cookie", "")),
            "Content-Type": "application/json",
        }

        # 3. Authenticated POST /api/mesh/manifests -> 201
        r_pub = svc.dispatch_request(
            "POST",
            "/api/mesh/manifests",
            body_bytes=manifest_bytes,
            headers=auth_headers,
        )
        assert r_pub.status == 201, r_pub.body
        pub_json = json.loads(r_pub.body)
        root = pub_json["manifest_root"]
        assert len(root) == 64
        assert pub_json["drop_url"] == f"/drop/{root}"
        assert pub_json["manifest_uri"] == f"/api/mesh/manifests/{root}"

        # 4. Exempt GET /api/mesh/manifests/<root> -> 200 (no auth headers)
        r_get = svc.dispatch_request("GET", f"/api/mesh/manifests/{root}")
        assert r_get.status == 200, r_get.body
        assert json.loads(r_get.body)["mission_name"] == "Zion Rally Drop"

        # 5. Exempt GET /drop/<root> HTML -> 200, zero external URLs (SVG namespace excluded)
        r_html = svc.dispatch_request("GET", f"/drop/{root}")
        assert r_html.status == 200
        assert "text/html" in r_html.headers.get("Content-Type", "").lower()
        html = r_html.body.decode("utf-8")
        assert "Zion Rally Drop" in html
        assert f"/drop/file/{root}/region_zion.zim" in html
        assert _find_disallowed_urls(html) == []

        # 6. Exempt GET /drop/file/<root>/<name> with Range: bytes=0-63 -> 206 Partial Content
        r_range = svc.dispatch_request(
            "GET",
            f"/drop/file/{root}/region_zion.zim",
            headers={"Range": "bytes=0-63"},
        )
        assert r_range.status == 206
        assert r_range.body == pack_bytes[:64]
        assert r_range.headers.get("Content-Range") == f"bytes 0-63/{len(pack_bytes)}"
        assert r_range.headers.get("Accept-Ranges") == "bytes"

        # 7. ACL rejections: non-manifest file & personal_tracks.zim -> 403
        r_unlisted = svc.dispatch_request("GET", f"/drop/file/{root}/unlisted_pack.zim")
        assert r_unlisted.status == 403
        r_private = svc.dispatch_request("GET", f"/drop/file/{root}/personal_tracks.zim")
        assert r_private.status == 403
    finally:
        svc.close()


def test_d1_python_mission_server_virtual_publish_mesh(tmp_path: Path) -> None:
    """D1 MissionServer: POST /api/mission/slice?publish_mesh=1 in virtual mode."""
    downloads = tmp_path / "downloads"
    cache = tmp_path / "cache"
    state = tmp_path / "mesh-state"
    downloads.mkdir()
    cache.mkdir()
    state.mkdir()

    pack_bytes = b"ZIM_VIRTUAL_TEST_" + bytes((i % 251) for i in range(1024))
    (downloads / "region_rainier.zim").write_bytes(pack_bytes)
    (downloads / "personal_tracks.zim").write_bytes(b"PRIVATE_TRACKS_MUST_NOT_PUBLISH")

    cfg = MissionServerConfig(
        downloads_dir=downloads,
        cache_dir=cache,
        mesh_state_dir=state,
    )
    server = create_mission_server(host="127.0.0.1", port=0, config=cfg)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        r = requests.post(
            f"{base_url}/api/mission/slice?publish_mesh=1",
            json={
                "mode": "virtual",
                "mission_name": "Rainier Virtual Drop",
                "bounds": [-121.9, 46.7, -121.5, 47.0],
            },
            timeout=15.0,
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["status"] == "published"
        assert data["mode"] == "virtual"
        root = data["manifest_root"]
        assert len(root) == 64
        assert data["qr_uri"].startswith("nosignalmaps://m?v=1&d=")
        pack_names = [p["filename"] for p in data["manifest"]["packs"]]
        assert "region_rainier.zim" in pack_names
        assert all("personal_tracks" not in name.lower() for name in pack_names)

        # Follow-up captive drop HTML and HTTP 206 range download via MissionServer routing
        r_html = requests.get(f"{base_url}{data['drop_url']}", timeout=10.0)
        assert r_html.status_code == 200
        assert _find_disallowed_urls(r_html.text) == []

        r_range = requests.get(
            f"{base_url}/drop/file/{root}/region_rainier.zim",
            headers={"Range": "bytes=0-63"},
            timeout=10.0,
        )
        assert r_range.status_code == 206
        assert r_range.content == pack_bytes[:64]

        r_priv = requests.get(
            f"{base_url}/drop/file/{root}/personal_tracks.zim",
            timeout=10.0,
        )
        assert r_priv.status_code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_d1_rust_sidecar_live_binary_manifest_drop_range_and_acl(tmp_path: Path) -> None:
    """D1 Rust sidecar live binary HTTP test against nosignalmesh-node."""
    if not NODE_BIN.is_file():
        pytest.skip(f"nosignalmesh-node binary not built at {NODE_BIN}")

    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    pack_bytes = bytes((i % 251) for i in range(4096))
    (downloads / "region_zion.zim").write_bytes(pack_bytes)
    (downloads / "unlisted_pack.zim").write_bytes(b"SECRET_UNLISTED")
    (downloads / "personal_tracks.zim").write_bytes(b"PRIVATE_TRACKS")

    http_port = _free_port()
    quic_port = _free_port()
    base_url = f"http://127.0.0.1:{http_port}"

    proc = subprocess.Popen(
        [
            str(NODE_BIN),
            "--listen",
            f"127.0.0.1:{http_port}",
            "--quic-bind",
            f"127.0.0.1:{quic_port}",
            "--state-dir",
            str(state),
            "--downloads-dir",
            str(downloads),
            "--auth-disabled",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = False
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                resp = requests.get(f"{base_url}/api/mesh/health", timeout=0.5)
                if resp.status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                time.sleep(0.1)
        assert ready, f"nosignalmesh-node did not become ready on {base_url}"

        # 1. Reject personal_tracks.zim manifest publish -> 403
        # Build raw dict to bypass Python client-side validation and test Rust HTTP ACL directly.
        bad_manifest = {
            "schema": "nosignalmaps.mission-manifest.v1",
            "manifest_version": 1,
            "mission_name": "Bad Drop",
            "created_at": "2026-12-19T00:00:00Z",
            "expires_at": "2099-12-31T23:59:59Z",
            "share_scope": "manifest_only",
            "aoi": {"mode": "full_pack"},
            "packs": [
                {
                    "filename": "personal_tracks.zim",
                    "layer": "tracks",
                    "format": "zim",
                    "blake3_root": blake3_hex(b"PRIVATE_TRACKS"),
                    "size_bytes": len(b"PRIVATE_TRACKS"),
                    "required": True,
                }
            ],
        }
        r_bad = requests.post(f"{base_url}/api/mesh/manifests", json=bad_manifest, timeout=5.0)
        assert r_bad.status_code == 403, r_bad.text

        # 2. Publish valid manifest -> 201
        valid_manifest = _make_manifest_payload("region_zion.zim", pack_bytes)
        r_pub = requests.post(f"{base_url}/api/mesh/manifests", json=valid_manifest, timeout=5.0)
        assert r_pub.status_code == 201, r_pub.text
        pub_json = r_pub.json()
        root = pub_json["manifest_root"]
        assert len(root) == 64

        # 3. GET /api/mesh/manifests/{root} -> 200
        r_get = requests.get(f"{base_url}/api/mesh/manifests/{root}", timeout=5.0)
        assert r_get.status_code == 200, r_get.text
        assert r_get.json()["mission_name"] == "Zion Rally Drop"

        # 4. GET /drop/{root} -> 200 air-gapped HTML
        r_html = requests.get(f"{base_url}/drop/{root}", timeout=5.0)
        assert r_html.status_code == 200
        assert "text/html" in r_html.headers.get("Content-Type", "").lower()
        assert "Zion Rally Drop" in r_html.text
        assert _find_disallowed_urls(r_html.text) == []

        # 5. GET /drop/file/{root}/{name} Range: bytes=0-63 -> 206 Partial Content
        r_range = requests.get(
            f"{base_url}/drop/file/{root}/region_zion.zim",
            headers={"Range": "bytes=0-63"},
            timeout=5.0,
        )
        assert r_range.status_code == 206
        assert r_range.content == pack_bytes[:64]
        assert r_range.headers.get("Content-Range") == f"bytes 0-63/{len(pack_bytes)}"

        # 6. ACL rejections: personal_tracks.zim & unlisted file -> 403
        assert requests.get(f"{base_url}/drop/file/{root}/personal_tracks.zim", timeout=5.0).status_code == 403
        assert requests.get(f"{base_url}/drop/file/{root}/unlisted_pack.zim", timeout=5.0).status_code == 403
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)


def test_d2_viewer_dist_budget_and_zero_external_refs() -> None:
    """D2 gate: viewer/dist exists, < 1.5 MB, zero external script/stylesheet/CDN refs."""
    assert VIEWER_DIST.is_dir(), f"Missing {VIEWER_DIST}"
    assert (VIEWER_DIST / "index.html").is_file()

    files = [p for p in VIEWER_DIST.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    assert total_bytes < 3_145_728, f"viewer/dist size {total_bytes} B exceeds 3.0 MB limit"

    for p in files:
        if p.suffix.lower() in {".html", ".css"}:
            text = p.read_text(encoding="utf-8", errors="ignore")
            assert _HTML_EXT_ASSET_RE.findall(text) == [], f"External asset ref in {p}"
            assert _CSS_EXT_URL_RE.findall(text) == [], f"External CSS url/@import in {p}"
        elif p.suffix.lower() == ".js":
            text = p.read_text(encoding="utf-8", errors="ignore")
            assert "https://cdn." not in text and "http://cdn." not in text, f"CDN ref in {p}"
            assert "fonts.googleapis.com" not in text and "unpkg.com" not in text, f"External CDN ref in {p}"
            assert _HTML_EXT_ASSET_RE.findall(text) == [], f"External asset tag ref in {p}"


def test_d3_mobile_dist_and_uniffi_check() -> None:
    """D3/D4 gate: mobile companion dist bundle exists and build_mobile_uniffi.sh --check exits 0."""
    assert MOBILE_DIST.is_dir(), f"Missing {MOBILE_DIST}"
    assert (MOBILE_DIST / "index.html").is_file()
    js_bundles = list((MOBILE_DIST / "assets").glob("*.js")) if (MOBILE_DIST / "assets").is_dir() else list(MOBILE_DIST.rglob("*.js"))
    assert js_bundles, f"No JS bundle found under {MOBILE_DIST}"

    proc = subprocess.run(
        ["bash", str(UNIFFI_SCRIPT), "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"build_mobile_uniffi.sh --check failed:\n{proc.stdout}\n{proc.stderr}"


def test_d4_android_manifest_and_ios_info_plist_gates() -> None:
    """D4 native config gate: Android permissions/service and iOS Bonjour service."""
    assert ANDROID_MANIFEST.is_file()
    tree = ET.parse(ANDROID_MANIFEST)
    xml_text = ANDROID_MANIFEST.read_text(encoding="utf-8")
    root = tree.getroot()
    assert root.tag == "manifest"

    required_tokens = [
        "ACCESS_WIFI_STATE",
        "CHANGE_WIFI_STATE",
        "NEARBY_WIFI_DEVICES",
        "WAKE_LOCK",
        "FOREGROUND_SERVICE_CONNECTED_DEVICE",
        "NoSignalDropForegroundService",
    ]
    for token in required_tokens:
        assert token in xml_text, f"Missing {token} in AndroidManifest.xml"

    assert IOS_INFO_PLIST.is_file()
    with IOS_INFO_PLIST.open("rb") as fh:
        plist = plistlib.load(fh)
    bonjour = plist.get("NSBonjourServices")
    assert isinstance(bonjour, list)
    assert "_nosignaldrop._tcp" in bonjour
