"""Tests for same-origin Desktop Viewer extensions API (`terrazim/mission/desktop_extensions_api.py`).

Verifies:
- `GET /api/catalog/gazetteer.json` serves offline US gazetteer places
- `GET /api/catalog/ui-directory.json` serves curated starter Community UIs
- `GET /api/catalog/ui-directory.{js,css}` are strict CSP safe (zero external URLs, zero eval, zero inline handlers)
- `POST /api/catalog/ui-directory/refresh` enforces SSRF & HTTPS guards and fails closed on invalid Ed25519 signatures
- Valid Ed25519-signed directory refresh succeeds and enforces monotonic `directorySeq` rollback protection
"""

from __future__ import annotations

import http.server
import json
import re
import socketserver
import threading
import urllib.error
import urllib.request
from typing import Any

from terrazim.fieldnotes.security import Ed25519Keypair
from terrazim.mission import desktop_extensions_api as api


def _start_ext_server(*, allow_loopback_refresh: bool = False):
    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if api.handle_desktop_ext_get(self, self.path.split("?", 1)[0]):
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if api.handle_desktop_ext_post(
                self,
                self.path.split("?", 1)[0],
                None,
                allow_loopback_for_tests=allow_loopback_refresh,
            ):
                return
            self.send_response(404)
            self.end_headers()

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def test_gazetteer_and_ui_directory_json_endpoints() -> None:
    httpd, port = _start_ext_server()
    try:
        # 1. Gazetteer endpoint
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/catalog/gazetteer.json", timeout=5) as resp:
            assert resp.status == 200
            assert "application/json" in resp.headers.get("Content-Type", "")
            data = json.loads(resp.read().decode("utf-8"))
            assert isinstance(data.get("entries"), list)
            assert len(data["entries"]) >= 4
            names = {e["name"] for e in data["entries"]}
            assert "Zion National Park" in names

        # 2. UI directory JSON endpoint
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/catalog/ui-directory.json", timeout=5) as resp:
            assert resp.status == 200
            dir_data = json.loads(resp.read().decode("utf-8"))
            assert dir_data["schema"] == "nosignalmaps.ui-directory.v1"
            entries = dir_data["entries"]
            assert len(entries) >= 5
            ids = {e["id"] for e in entries}
            assert {
                "sar-incident-command",
                "bluewater-offshore",
                "backcountry-ski-avy",
                "overland-night-convoy",
                "bush-pilot-vfr",
            }.issubset(ids)
            for entry in entries:
                prof = entry["profile"]
                assert prof["schema"] == "nosignalmaps.ui-profile.v1"
                assert prof["id"] == entry["id"]
                disp = prof.get("display")
                assert isinstance(disp, dict), f"{entry['id']} missing required display object"
                assert disp.get("defaultTheme") in ("day", "dim-night", "red-light")
                for bkey in ("oledMode", "batterySaver", "disableBackdropBlur"):
                    assert isinstance(disp.get(bkey), bool), f"{entry['id']} display.{bkey} must be bool"
                touch = prof.get("touch")
                assert isinstance(touch, dict)
                assert isinstance(touch.get("glovedMode"), bool)
                assert 44 <= touch.get("minTargetPx", 0) <= 96
                assert isinstance(prof.get("tokens"), dict)
                assert isinstance(prof.get("widgets"), list) and len(prof["widgets"]) >= 1

        # 3. Unknown route falls through to 404
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/catalog/does-not-exist", timeout=5)
            raise AssertionError("Expected HTTP 404")
        except urllib.error.HTTPError as err:
            assert err.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_ui_directory_lazy_js_and_css_are_airgapped_and_csp_safe() -> None:
    httpd, port = _start_ext_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/catalog/ui-directory.js", timeout=5) as resp:
            assert resp.status == 200
            assert "javascript" in resp.headers.get("Content-Type", "")
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            js_text = resp.read().decode("utf-8")

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/catalog/ui-directory.css", timeout=5) as resp:
            assert resp.status == 200
            assert "text/css" in resp.headers.get("Content-Type", "")
            css_text = resp.read().decode("utf-8")

        # Zero external http(s) URLs in lazy desktop JS/CSS
        assert not re.search(r"https?://", js_text), "External URL found in ui-directory.js"
        assert not re.search(r"https?://", css_text), "External URL found in ui-directory.css"
        # Zero unsafe eval / inline HTML event handlers
        assert "eval(" not in js_text
        assert "new Function" not in js_text
        assert "innerHTML" not in js_text
        assert not re.search(r"\bon[a-z]+\s*=", js_text, flags=re.IGNORECASE)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_directory_refresh_blocks_ssrf_and_verifies_ed25519_signatures() -> None:
    # 1. URL SSRF / cleartext guard checks
    for bad in (
        "http://evil.example/directory.json",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "https://user:pass@ui.nosignalmaps.com/v1/directory.json",
    ):
        ok, _ = api.validate_directory_refresh_url(bad, allow_loopback=False)
        assert not ok, f"Expected SSRF/cleartext rejection for {bad}"

    # 2. Ed25519 signature verification & rollback protection
    kp = Ed25519Keypair.generate()
    pub_hex = kp.public_key.hex()

    unsigned_doc: dict[str, Any] = {
        "schema": "nosignalmaps.ui-directory.v1",
        "directorySeq": 3,
        "publisherPubkey": pub_hex,
        "signatureAlg": "ed25519",
        "entries": [
            {
                "id": "alpine-test-ui",
                "name": "Alpine Test UI",
                "version": "1.0.0",
                "description": "Signed test entry",
                "tags": ["test"],
            }
        ],
    }
    canonical = api._canonical_directory_bytes(unsigned_doc)
    sig_hex = kp.sign(canonical).hex()
    signed_doc = dict(unsigned_doc, signature=sig_hex)

    # Valid signature passes
    ok, err, meta = api.verify_directory_document(
        signed_doc,
        expected_pubkey_hex=pub_hex,
        require_signature=True,
        min_directory_seq=1,
    )
    assert ok, err
    assert meta["verified"] is True
    assert meta["directorySeq"] == 3
    assert len(meta["entries"]) == 1

    # Tampered payload fails closed
    tampered = dict(signed_doc, directorySeq=4)
    ok_t, _, _ = api.verify_directory_document(tampered, expected_pubkey_hex=pub_hex, require_signature=True)
    assert not ok_t

    # Rollback sequence fails closed
    ok_rb, _, _ = api.verify_directory_document(
        signed_doc,
        expected_pubkey_hex=pub_hex,
        require_signature=True,
        min_directory_seq=5,
    )
    assert not ok_rb

    # Wrong pinned pubkey fails closed
    ok_pk, _, _ = api.verify_directory_document(
        signed_doc,
        expected_pubkey_hex="00" * 32,
        require_signature=True,
    )
    assert not ok_pk

    # Unsigned payload fails closed when require_signature=True
    ok_u, _, _ = api.verify_directory_document({"entries": [], "directorySeq": 1}, require_signature=True)
    assert not ok_u
