"""Verification tests for NoSignalMesh Console tooltips, docs suite, and public hygiene."""

from __future__ import annotations

import http.server
import mimetypes
from pathlib import Path
import socketserver
import threading
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from tests.test_public_repo_hygiene import FORBIDDEN_PATTERNS, GEOGRAPHIC_LINE_ALLOWLIST
from terrazim.mesh import create_mesh_server

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "site"
DOC_PATHS = (
    ROOT / "docs" / "NOSIGNALMESH_GUIDE.md",
    ROOT / "docs" / "NOSIGNALMESH_API_REFERENCE.md",
    SITE_DIR / "mesh" / "docs.html",
    SITE_DIR / "mesh" / "index.html",
    SITE_DIR / "mesh" / "mesh.js",
    SITE_DIR / "mesh" / "mesh.css",
)


def test_nosignalmesh_docs_exist_complete_and_public_clean() -> None:
    guide = (ROOT / "docs" / "NOSIGNALMESH_GUIDE.md").read_text(encoding="utf-8")
    api_ref = (ROOT / "docs" / "NOSIGNALMESH_API_REFERENCE.md").read_text(encoding="utf-8")
    docs_html = (SITE_DIR / "mesh" / "docs.html").read_text(encoding="utf-8")

    assert len(guide) > 4000
    assert len(api_ref) > 4000
    assert len(docs_html) > 4000

    for token in (
        "/api/mesh/storage/config",
        "/api/mesh/files/upload",
        "/api/mesh/timeseries",
        "/api/seed-gate/lease",
        "/api/remote/slice/pull",
        "/api/leaderboard/claim-sign",
        "/nosignalmesh/bwprobe/1",
    ):
        assert token in api_ref, f"Missing {token} in NOSIGNALMESH_API_REFERENCE.md"

    for token in ("storage_config.json", "claim-sign", "/metrics", "extra_scan_dirs"):
        assert token in guide, f"Missing {token} in NOSIGNALMESH_GUIDE.md"

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/NOSIGNALMESH_GUIDE.md" in readme
    assert "docs/NOSIGNALMESH_API_REFERENCE.md" in readme

    violations: list[str] = []
    for path in DOC_PATHS:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        for line_no, line in enumerate(text.splitlines(), 1):
            for rule_name, pat in FORBIDDEN_PATTERNS:
                if pat.search(line):
                    if rule_name == "homelab_site_label" and any(a.search(line) for a in GEOGRAPHIC_LINE_ALLOWLIST):
                        continue
                    violations.append(f"{rel}:{line_no} [{rule_name}]: {line.strip()[:120]}")
    assert not violations, "Public hygiene violations in mesh docs/UI:\n" + "\n".join(violations)


def _start_static_and_proxy_server(node_port: int):
    import urllib.request

    node_base = f"http://127.0.0.1:{node_port}"

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                try:
                    with urllib.request.urlopen(f"{node_base}{self.path}", timeout=5) as r:
                        raw = r.read()
                        self.send_response(r.status)
                        self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                except urllib.error.HTTPError as e:
                    raw = e.read()
                    self.send_response(e.code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                return

            rel = parsed.path.lstrip("/")
            if not rel or parsed.path.endswith("/"):
                rel = f"{rel}index.html"
            fp = (SITE_DIR / rel).resolve()
            if not str(fp).startswith(str(SITE_DIR.resolve())) or not fp.is_file():
                self.send_response(404)
                self.end_headers()
                return
            raw = fp.read_bytes()
            ctype, _ = mimetypes.guess_type(str(fp))
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = Server(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_mesh_tooltips_and_docs_page_playwright_e2e(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    state = tmp_path / "state"
    downloads.mkdir()
    state.mkdir()

    node_srv = create_mesh_server(host="127.0.0.1", port=0, downloads_dir=downloads, state_dir=state)
    node_port = node_srv.server_address[1]
    threading.Thread(target=node_srv.serve_forever, daemon=True).start()
    gw = _start_static_and_proxy_server(node_port)
    base_url = f"http://127.0.0.1:{gw.server_address[1]}"

    console_errors: list[str] = []
    page_errors: list[str] = []
    external_requests: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

            def _route(route) -> None:
                url = route.request.url
                if url.startswith(base_url) or url.startswith("data:"):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", _route)
            page.goto(f"{base_url}/mesh/", wait_until="networkidle")

            tips = page.locator(".tip-btn[data-tip]")
            assert tips.count() >= 25, f"expected >= 25 tooltips, found {tips.count()}"

            # Click tooltip trigger, check popover visible & clamped inside desktop viewport
            first_tip = tips.first
            first_tip.click()
            popover = page.locator("#mesh-tooltip")
            assert popover.is_visible()
            assert len(popover.inner_text().strip()) > 20
            box = popover.bounding_box()
            assert box is not None and box["x"] >= 8 and (box["x"] + box["width"]) <= 1440 - 8

            # Escape dismisses cleanly
            page.keyboard.press("Escape")
            assert not popover.is_visible()

            # Mobile viewport clamping & zero overflow
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(120)
            rightmost_tip = page.locator('[aria-label="Explain Active Schedule"]')
            rightmost_tip.scroll_into_view_if_needed()
            rightmost_tip.click()
            assert popover.is_visible()
            mbox = popover.bounding_box()
            assert mbox is not None and mbox["x"] >= 8 and (mbox["x"] + mbox["width"]) <= 390 - 8
            overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 2, f"mobile horizontal overflow with tooltip open: {overflow}px"
            page.keyboard.press("Escape")

            # Navigate to in-console Docs page
            page.set_viewport_size({"width": 1440, "height": 900})
            page.click('[data-testid="mesh-docs-link"]')
            page.wait_for_load_state("networkidle")
            assert page.url.endswith("/mesh/docs.html")
            assert "NoSignalMesh Operator Documentation" in page.inner_text("h1")
            assert page.locator('[data-testid="back-to-console-link"]').is_visible()
            browser.close()
    finally:
        gw.shutdown()
        gw.server_close()
        node_srv.shutdown()
        node_srv.server_close()

    assert external_requests == [], f"unexpected external requests: {external_requests}"
    assert page_errors == [], f"page errors: {page_errors}"
    assert console_errors == [], f"console errors: {console_errors}"
