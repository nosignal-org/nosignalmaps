"""Build, ZIM-integrity, profile-schema, and headless-browser validation for all shipped UIs.

Covers:
- Main 3D Field Viewer (`viewer/dist/` & `openmapzim_viewer.zim`)
- HAM-UI (`viewer/dist-ham/` & `nosignal_ui_ham.zim`)
- All 4 declarative UI profiles (`ham_field`, `ridgeline_backcountry`, `trailrig_overland`, `helm_marine`)
- Mobile Companion UI (`apps/mobile-companion/dist/` incl. `overview_z0_6.pmtiles` & `us_gazetteer.json`)

Playwright checks run at both iPhone (`390x844`) and iPad (`1024x1366`) viewports:
- Zero uncaught JS/page errors and zero console errors
- Zero external network requests (strict air-gap enforcement)
- Zero horizontal overflow (`scrollWidth <= clientWidth`)
- Zero mobile HUD/sidebar overlap across all 4 UI profiles
- Zero HAM-UI tablist vertical/horizontal clipping or telemetry strip overflow
- Interactive controls present and operable (PACE Bullseye, Mission QR,
  layer toggles, HAM-UI tabs, UI profile switching, companion offline assets/UI)

Set `NOSIGNAL_SCREENSHOT_DIR` to persist iPhone `390x844` full-window screenshots.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
from pathlib import Path
import socketserver
import threading
from typing import Any, Iterator
from urllib.parse import urlparse

from libzim.reader import Archive
from playwright.sync_api import Browser, BrowserContext, Page, Route, sync_playwright
import pytest

from terrazim.zim.ham_pack import pack_ham_ui_zim
from terrazim.zim.ui_pack import (
    MAX_HAM_UI_ZIM_BYTES,
    MAX_UI_ZIM_BYTES,
    UI_PROFILE_SCHEMA,
    pack_ui_zim,
    validate_ui_profile_dict,
)
from terrazim.zim.viewer_pack import MAX_VIEWER_BUNDLE_BYTES, pack_viewer_zim

REPO_ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIST = REPO_ROOT / "viewer" / "dist"
HAM_DIST = REPO_ROOT / "viewer" / "dist-ham"
COMPANION_DIST = REPO_ROOT / "apps" / "mobile-companion" / "dist"
UI_PROFILES_DIR = REPO_ROOT / "viewer" / "src" / "ui_profiles"

VIEWPORTS: dict[str, dict[str, int]] = {
    "iphone_390x844": {"width": 390, "height": 844},
    "ipad_1024x1366": {"width": 1024, "height": 1366},
}

PROFILE_SPECS: list[tuple[str, str, str, bool, int, str]] = [
    # (filename, id, defaultTheme, glovedMode, minTargetPx, landMode)
    ("ham_field.json", "ham-field", "red-light", True, 56, "topo_sun"),
    ("ridgeline_backcountry.json", "ridgeline-backcountry", "day", False, 44, "slope_grade"),
    ("trailrig_overland.json", "trailrig-overland", "red-light", True, 56, "topo_sun"),
    ("helm_marine.json", "helm-marine", "red-light", True, 56, "topo_sun"),
]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def guess_type(self, path: str) -> str:
        if path.endswith(".pmtiles"):
            return "application/octet-stream"
        if path.endswith(".json") or path.endswith(".geojson"):
            return "application/json"
        return super().guess_type(path)


class _ReusableTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _serve_dir(directory: Path) -> tuple[_ReusableTCPServer, str]:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    server = _ReusableTCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _serve_zim(zim_path: Path) -> tuple[_ReusableTCPServer, str]:
    archive = Archive(str(zim_path))
    mime_map = {
        ".html": "text/html; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".geojson": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".webp": "image/webp",
    }

    class _ZimHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            # Standard empty Kiwix/loopback discovery responses (matches test_ui_profiles.py)
            if path == "/api/catalog.json":
                payload = json.dumps({"packs": [], "entries": []}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if path == "/catalog/v2/entries":
                payload = b'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'
                self.send_response(200)
                self.send_header("Content-Type", "application/atom+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if path == "/api/health":
                payload = b'{"ok":true,"ham":false}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            rel = path.lstrip("/") or "index.html"
            if not archive.has_entry_by_path(rel):
                self.send_response(404)
                self.end_headers()
                return
            item = archive.get_entry_by_path(rel).get_item()
            payload = bytes(item.content)
            ext = Path(rel).suffix.lower()
            ctype = mime_map.get(ext, item.mimetype or "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                _ = self.rfile.read(length)
            path = urlparse(self.path).path
            if path.startswith("/api/mission/"):
                payload = b'{"offline":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

    server = _ReusableTCPServer(("127.0.0.1", 0), _ZimHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _dir_size_bytes(directory: Path) -> int:
    return sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())


def _screenshot_path(name: str, tmp_path: Path) -> Path:
    env_dir = os.environ.get("NOSIGNAL_SCREENSHOT_DIR", "").strip()
    out_dir = Path(env_dir) if env_dir else tmp_path
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / name


def _is_external_url(url: str) -> bool:
    if url.startswith(("data:", "blob:", "about:")):
        return False
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https", "ws", "wss") and parsed.hostname not in (
        "127.0.0.1",
        "localhost",
    )


def _attach_airgap_and_error_probes(
    page: Page,
) -> tuple[list[str], list[str], list[str]]:
    page_errors: list[str] = []
    console_errors: list[str] = []
    external_requests: list[str] = []

    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

    def _route_guard(route: Route) -> None:
        url = route.request.url
        if _is_external_url(url):
            external_requests.append(url)
            route.abort("blockedbyclient")
            return
        route.continue_()

    page.route("**/*", _route_guard)
    return page_errors, console_errors, external_requests


def _measure_overflow(page: Page) -> dict[str, int]:
    return page.evaluate(
        """() => {
            const doc = document.documentElement;
            const body = document.body;
            return {
                docScrollWidth: doc.scrollWidth,
                docClientWidth: doc.clientWidth,
                bodyScrollWidth: body ? body.scrollWidth : 0,
                bodyClientWidth: body ? body.clientWidth : 0,
            };
        }"""
    )


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as p:
        b = p.chromium.launch(
            headless=True,
            args=[
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--ignore-gpu-blocklist",
            ],
        )
        try:
            yield b
        finally:
            b.close()


def _new_context(browser: Browser, vp_name: str) -> BrowserContext:
    vp = VIEWPORTS[vp_name]
    return browser.new_context(
        viewport=vp,
        device_scale_factor=2 if vp_name.startswith("iphone") else 1,
        is_mobile=vp_name.startswith("iphone"),
        has_touch=True,
    )


# ---------------------------------------------------------------------------
# 1. Build & Size Budgets
# ---------------------------------------------------------------------------


def test_viewer_dist_size_budget() -> None:
    assert (VIEWER_DIST / "index.html").is_file(), "viewer/dist/index.html missing (run npm run build)"
    total = _dir_size_bytes(VIEWER_DIST)
    assert total < MAX_VIEWER_BUNDLE_BYTES, (
        f"viewer/dist/ size {total:,} B exceeds budget {MAX_VIEWER_BUNDLE_BYTES:,} B"
    )


def test_viewer_public_map_config_rebranded() -> None:
    cfg = json.loads((REPO_ROOT / "viewer" / "public" / "map-config.json").read_text(encoding="utf-8"))
    assert "terrazim" not in cfg.get("title", "").lower()
    assert "NoSignalMaps" in cfg.get("title", "")


def test_ham_dist_size_budget() -> None:
    assert (HAM_DIST / "index.html").is_file(), "viewer/dist-ham/index.html missing (run npm run build:ham)"
    total = _dir_size_bytes(HAM_DIST)
    assert total < MAX_HAM_UI_ZIM_BYTES, (
        f"viewer/dist-ham/ size {total:,} B exceeds budget {MAX_HAM_UI_ZIM_BYTES:,} B"
    )


def test_mobile_companion_dist_and_offline_assets() -> None:
    assert (COMPANION_DIST / "index.html").is_file(), "apps/mobile-companion/dist/index.html missing"
    pmtiles = COMPANION_DIST / "data" / "overview_z0_6.pmtiles"
    gazetteer = COMPANION_DIST / "data" / "us_gazetteer.json"

    assert pmtiles.is_file() and pmtiles.stat().st_size > 0, "overview_z0_6.pmtiles missing or empty"
    magic = pmtiles.read_bytes()[:7]
    assert magic == b"PMTiles", f"Invalid PMTiles magic header: {magic!r}"

    assert gazetteer.is_file() and gazetteer.stat().st_size > 0, "us_gazetteer.json missing or empty"
    gaz_data = json.loads(gazetteer.read_text(encoding="utf-8"))
    assert isinstance(gaz_data, (list, dict)) and len(gaz_data) > 0, "us_gazetteer.json is empty"


# ---------------------------------------------------------------------------
# 2. UI Profile JSON Schema Compliance & ZIM Archive Integrity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "filename,profile_id,theme,gloved,min_target,land_mode",
    PROFILE_SPECS,
)
def test_ui_profile_schema_compliance(
    filename: str,
    profile_id: str,
    theme: str,
    gloved: bool,
    min_target: int,
    land_mode: str,
) -> None:
    path = UI_PROFILES_DIR / filename
    assert path.is_file(), f"Missing UI profile: {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = validate_ui_profile_dict(data)
    assert errors == [], f"{filename} schema errors: {errors}"
    assert data["schema"] == UI_PROFILE_SCHEMA
    assert data["id"] == profile_id
    assert data["display"]["defaultTheme"] == theme
    assert data["touch"]["glovedMode"] is gloved
    assert data["touch"]["minTargetPx"] >= min_target
    assert data["defaults"]["landMode"] == land_mode


def test_openmapzim_viewer_zim_integrity_and_budget(tmp_path: Path) -> None:
    out_zim = tmp_path / "openmapzim_viewer.zim"
    res = pack_viewer_zim(VIEWER_DIST, out_zim)
    assert out_zim.is_file()
    assert out_zim.stat().st_size < MAX_VIEWER_BUNDLE_BYTES
    assert res["counts"]["pmtiles_bundled"] == 0

    archive = Archive(str(out_zim))
    assert archive.has_entry_by_path("index.html")
    assert archive.has_entry_by_path("map-config.json")
    assert archive.main_entry.get_item().path == "index.html"
    index_bytes = bytes(archive.get_entry_by_path("index.html").get_item().content)
    assert len(index_bytes) > 1000
    cfg = json.loads(bytes(archive.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "openmapzim.viewer-config.v1"
    assert cfg["composerMode"] == "catalog"
    for i in range(archive.all_entry_count):
        p = archive.get_entry_by_id(i).path
        assert not p.lower().endswith(".pmtiles"), f"Unexpected .pmtiles inside ZIM: {p}"


def test_ham_ui_zim_integrity_and_budget(tmp_path: Path) -> None:
    out_zim = tmp_path / "nosignal_ui_ham.zim"
    res = pack_ham_ui_zim(
        viewer_dir=HAM_DIST,
        profile_path=UI_PROFILES_DIR / "ham_field.json",
        output_path=out_zim,
    )
    assert out_zim.is_file()
    assert out_zim.stat().st_size < MAX_HAM_UI_ZIM_BYTES
    assert res["profile_id"] == "ham-field"

    archive = Archive(str(out_zim))
    assert archive.has_entry_by_path("index.html")
    assert archive.has_entry_by_path("ui-profile.json")
    assert archive.has_entry_by_path("map-config.json")
    assert archive.main_entry.get_item().path == "index.html"
    prof = json.loads(bytes(archive.get_entry_by_path("ui-profile.json").get_item().content))
    assert prof["id"] == "ham-field"
    assert prof["schema"] == UI_PROFILE_SCHEMA


@pytest.mark.parametrize("filename,profile_id,theme,gloved,min_target,land_mode", PROFILE_SPECS)
def test_profile_zim_archives_integrity_and_budget(
    tmp_path: Path,
    filename: str,
    profile_id: str,
    theme: str,
    gloved: bool,
    min_target: int,
    land_mode: str,
) -> None:
    out_zim = tmp_path / f"nosignal_ui_{profile_id}.zim"
    res = pack_ui_zim(
        viewer_dir=VIEWER_DIST,
        profile_path=UI_PROFILES_DIR / filename,
        output_path=out_zim,
    )
    assert out_zim.is_file()
    assert out_zim.stat().st_size < MAX_UI_ZIM_BYTES
    assert res["profile_id"] == profile_id

    archive = Archive(str(out_zim))
    assert archive.has_entry_by_path("index.html")
    assert archive.has_entry_by_path("ui-profile.json")
    assert archive.has_entry_by_path("map-config.json")
    cfg = json.loads(bytes(archive.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["uiProfileId"] == profile_id
    src_name = json.loads((UI_PROFILES_DIR / filename).read_text(encoding="utf-8"))["name"]
    assert src_name in cfg["title"], (
        f"map-config.json title truncated: got {cfg['title']!r}, expected to contain {src_name!r}"
    )


# ---------------------------------------------------------------------------
# 3. Headless Browser Validation — Main 3D Field Viewer & All 4 UI Profiles
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vp_name", list(VIEWPORTS.keys()))
def test_main_viewer_default_and_interactive_controls(
    browser: Browser,
    vp_name: str,
    tmp_path: Path,
) -> None:
    out_zim = tmp_path / "openmapzim_viewer.zim"
    pack_viewer_zim(VIEWER_DIST, out_zim)
    server, base_url = _serve_zim(out_zim)
    ctx = _new_context(browser, vp_name)
    try:
        page = ctx.new_page()
        page_errors, console_errors, ext_reqs = _attach_airgap_and_error_probes(page)
        page.goto(f"{base_url}/index.html", wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector("#map", timeout=15_000)
        page.wait_for_timeout(1200)

        overflow = _measure_overflow(page)
        assert overflow["docScrollWidth"] <= overflow["docClientWidth"], (
            f"Main Viewer horizontal overflow at {vp_name}: {overflow}"
        )

        # Ensure telemetry bar does not horizontally clip on mobile
        if vp_name.startswith("iphone"):
            page.screenshot(path=str(_screenshot_path("viewer_default_390x844.png", tmp_path)))
            tel = page.evaluate(
                """() => {
                    const el = document.querySelector('#telemetry-bar');
                    return { scrollWidth: el.scrollWidth, clientWidth: el.clientWidth };
                }"""
            )
            assert tel["scrollWidth"] <= tel["clientWidth"] + 1, (
                f"Main Viewer #telemetry-bar horizontally clipped at {vp_name}: {tel}"
            )
            if page.locator("#sidebar").evaluate("el => el.classList.contains('collapsed')"):
                page.click("#btn-sidebar-toggle")
                page.wait_for_timeout(250)

        # Airspace controls live under Advanced Layers UI Mode by default.
        adv_btn = page.locator("#btn-ui-mode-advanced")
        if adv_btn.count() == 1 and page.locator("#airspace-controls-group").is_hidden():
            adv_btn.click(force=True)
            page.wait_for_timeout(150)

        for sel in ("#toggle-airspace", "#toggle-streetzim", "#toggle-hydrography"):
            loc = page.locator(sel)
            assert loc.count() == 1, f"Missing layer toggle {sel}"
            if loc.is_disabled():
                assert not loc.is_checked(), f"Disabled layer toggle {sel} should not be checked"
                continue
            was = loc.is_checked()
            loc.click(force=True)
            assert loc.is_checked() is (not was), f"Layer toggle {sel} did not toggle"
            loc.click(force=True)

        page.click("#btn-theme-red-light", force=True)
        page.wait_for_timeout(150)
        page.click("#btn-theme-day", force=True)

        # Open Mission Pack drawer -> PACE Bullseye & Mission QR fallback
        page.click("#btn-mission-pack", force=True)
        page.wait_for_selector("#mission-drawer:not([hidden])", timeout=5_000)
        assert page.locator("#mission-bullseye-mount").inner_html().strip() != ""

        page.click("#btn-mission-qr", force=True)
        page.wait_for_selector("#mission-qr-panel:not([hidden])", timeout=5_000)
        chk_stock = page.locator("#chk-mission-stock-qr")
        assert chk_stock.count() == 1
        chk_stock.click(force=True)
        assert chk_stock.is_checked()

        page.click("#btn-mission-close", force=True)
        page.wait_for_timeout(200)

        overflow_after = _measure_overflow(page)
        assert overflow_after["docScrollWidth"] <= overflow_after["docClientWidth"]
        assert ext_reqs == [], f"External network requests detected: {ext_reqs}"
        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
    finally:
        ctx.close()
        server.shutdown()


@pytest.mark.parametrize("vp_name", list(VIEWPORTS.keys()))
@pytest.mark.parametrize(
    "profile_id,expected_theme,expected_gloved",
    [
        ("trailrig-overland", "red-light", "true"),
        ("ridgeline-backcountry", "day", "false"),
        ("ham-field", "red-light", "true"),
        ("helm-marine", "red-light", "true"),
    ],
)
def test_main_viewer_ui_profiles_render_and_switch(
    browser: Browser,
    vp_name: str,
    profile_id: str,
    expected_theme: str,
    expected_gloved: str,
    tmp_path: Path,
) -> None:
    out_zim = tmp_path / "openmapzim_viewer.zim"
    pack_viewer_zim(VIEWER_DIST, out_zim)
    server, base_url = _serve_zim(out_zim)
    ctx = _new_context(browser, vp_name)
    try:
        page = ctx.new_page()
        page_errors, console_errors, ext_reqs = _attach_airgap_and_error_probes(page)
        page.goto(f"{base_url}/index.html", wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector("#map", timeout=15_000)
        page.wait_for_timeout(400)
        if page.locator("#sidebar").evaluate("el => el.classList.contains('collapsed')"):
            page.click("#btn-sidebar-toggle")
            page.wait_for_timeout(250)
        page.wait_for_selector("#select-ui-profile", timeout=15_000)
        page.wait_for_timeout(800)

        page.select_option("#select-ui-profile", profile_id)
        page.wait_for_timeout(450)

        body_attrs = page.evaluate(
            """() => ({
                profile: document.body.getAttribute('data-ui-profile'),
                themeClass: document.body.classList.contains('theme-red-light')
                    ? 'red-light'
                    : document.body.classList.contains('theme-dim-night')
                        ? 'dim-night'
                        : 'day',
                gloved: document.body.getAttribute('data-gloved-mode'),
            })"""
        )
        assert body_attrs["profile"] == profile_id, f"Profile did not activate: {body_attrs}"
        assert body_attrs["themeClass"] == expected_theme, f"Unexpected theme: {body_attrs}"
        assert body_attrs["gloved"] == expected_gloved, f"Unexpected gloved mode: {body_attrs}"
        assert page.locator("#ui-profile-hud").is_visible(), "UI profile HUD deck should be visible"

        if vp_name.startswith("iphone"):
            slug = profile_id.replace("-", "_")
            page.screenshot(path=str(_screenshot_path(f"viewer_{slug}_390x844.png", tmp_path)))

        overflow = _measure_overflow(page)
        assert overflow["docScrollWidth"] <= overflow["docClientWidth"], (
            f"Profile {profile_id} horizontal overflow at {vp_name}: {overflow}"
        )

        if vp_name.startswith("iphone"):
            overlap = page.evaluate(
                """() => {
                    const h = document.querySelector('#ui-profile-hud').getBoundingClientRect();
                    const s = document.querySelector('.sidebar-header').getBoundingClientRect();
                    return {
                        hudBottom: Math.round(h.bottom),
                        headerTop: Math.round(s.top),
                        overlapPx: Math.round(h.bottom - s.top),
                    };
                }"""
            )
            assert overlap["overlapPx"] <= 0, (
                f"Profile {profile_id} HUD overlaps .sidebar-header by {overlap['overlapPx']}px at {vp_name}: {overlap}"
            )

        assert ext_reqs == [], f"External network requests detected: {ext_reqs}"
        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
    finally:
        ctx.close()
        server.shutdown()


# ---------------------------------------------------------------------------
# 4. Headless Browser Validation — HAM-UI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vp_name", list(VIEWPORTS.keys()))
def test_ham_ui_tabs_controls_and_airgap(
    browser: Browser,
    vp_name: str,
    tmp_path: Path,
) -> None:
    out_zim = tmp_path / "nosignal_ui_ham.zim"
    pack_ham_ui_zim(
        viewer_dir=HAM_DIST,
        profile_path=UI_PROFILES_DIR / "ham_field.json",
        output_path=out_zim,
    )
    server, base_url = _serve_zim(out_zim)
    ctx = _new_context(browser, vp_name)
    try:
        page = ctx.new_page()
        page_errors, console_errors, ext_reqs = _attach_airgap_and_error_probes(page)
        page.goto(f"{base_url}/index.html", wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector("#ham-strip", timeout=15_000)
        page.wait_for_timeout(1000)

        overflow = _measure_overflow(page)
        assert overflow["docScrollWidth"] <= overflow["docClientWidth"], (
            f"HAM-UI initial horizontal overflow at {vp_name}: {overflow}"
        )

        if vp_name.startswith("iphone"):
            page.screenshot(path=str(_screenshot_path("ham_ui_390x844.png", tmp_path)))

        # Verify tablist and top strip have zero clipping
        layout = page.evaluate(
            """() => {
                const tb = document.querySelector('#ham-tablist');
                const tbr = tb.getBoundingClientRect();
                const st = document.querySelector('#ham-strip');
                return {
                    tabHeight: tbr.height,
                    tabScrollHeight: tb.scrollHeight,
                    tabWidth: tb.clientWidth,
                    tabScrollWidth: tb.scrollWidth,
                    stripWidth: st.clientWidth,
                    stripScrollWidth: st.scrollWidth,
                };
            }"""
        )
        assert layout["tabHeight"] + 1 >= layout["tabScrollHeight"], (
            f"HAM-UI #ham-tablist vertically clipped at {vp_name}: {layout}"
        )
        assert layout["tabScrollWidth"] <= layout["tabWidth"] + 1, (
            f"HAM-UI #ham-tablist horizontally clipped at {vp_name}: {layout}"
        )
        assert layout["stripScrollWidth"] <= layout["stripWidth"] + 1, (
            f"HAM-UI #ham-strip horizontally clipped at {vp_name}: {layout}"
        )

        tabs = [
            ("#tab-rf", "#panel-rf"),
            ("#tab-horizon", "#panel-horizon"),
            ("#tab-grids", "#panel-grids"),
            ("#tab-stations", "#panel-stations"),
            ("#tab-foxhunt", "#panel-foxhunt"),
        ]
        for tab_sel, panel_sel in tabs:
            page.click(tab_sel, force=True)
            page.wait_for_timeout(150)
            assert page.locator(tab_sel).get_attribute("aria-selected") == "true"
            assert page.locator(panel_sel).is_visible()
            tab_overflow = _measure_overflow(page)
            assert tab_overflow["docScrollWidth"] <= tab_overflow["docClientWidth"]

        page.click("#btn-ham-theme", force=True)
        page.click("#btn-ham-settings", force=True)
        page.click("#btn-ham-gloved", force=True)
        page.click("#btn-ham-theme", force=True)
        page.click("#btn-ham-gloved", force=True)
        page.click("#btn-ham-settings", force=True)

        page.click("#tab-rf", force=True)
        page.click("#btn-rf-analyze", force=True)
        page.wait_for_timeout(300)

        assert ext_reqs == [], f"External network requests detected: {ext_reqs}"
        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
    finally:
        ctx.close()
        server.shutdown()


# ---------------------------------------------------------------------------
# 5. Headless Browser Validation — Mobile Companion UI (supports Phase 3 redesign)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vp_name", list(VIEWPORTS.keys()))
def test_mobile_companion_ui_offline_assets_and_controls(
    browser: Browser,
    vp_name: str,
    tmp_path: Path,
) -> None:
    server, base_url = _serve_dir(COMPANION_DIST)
    ctx = _new_context(browser, vp_name)
    try:
        page = ctx.new_page()
        page_errors, console_errors, ext_reqs = _attach_airgap_and_error_probes(page)
        page.goto(f"{base_url}/index.html", wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector("#aoi-map, #map", timeout=15_000)
        page.wait_for_timeout(1200)

        overflow = _measure_overflow(page)
        assert overflow["docScrollWidth"] <= overflow["docClientWidth"], (
            f"Mobile Companion initial horizontal overflow at {vp_name}: {overflow}"
        )

        # Offline US Gazetteer search (works in both Phase 2 & Phase 3 consumer layouts)
        gaz = page.locator("#gazetteer-query")
        if gaz.count() == 1 and gaz.is_visible():
            gaz.fill("Zion")
            page.wait_for_timeout(300)
            assert page.locator("#gazetteer-results li").count() > 0

        # If Phase 3 bottom dock is present, verify core tabs open cleanly
        dock_tabs = page.locator(".dock-tab[data-tab], [data-dock-tab]")
        if vp_name.startswith("iphone"):
            page.screenshot(path=str(_screenshot_path("mobile_companion_390x844.png", tmp_path)))

        if dock_tabs.count() > 0:
            for i in range(dock_tabs.count()):
                tab = dock_tabs.nth(i)
                tab_name = tab.get_attribute("data-tab") or ""
                tab.click(force=True)
                page.wait_for_timeout(150)
                ov = _measure_overflow(page)
                assert ov["docScrollWidth"] <= ov["docClientWidth"], (
                    f"Mobile Companion overflow on tab {tab_name!r} at {vp_name}: {ov}"
                )
                if tab_name == "share" and page.locator("#chk-drop-stock-qr").count() == 1:
                    page.click("#chk-drop-stock-qr", force=True)
                    assert page.locator("#chk-drop-stock-qr").is_checked()
        else:
            if page.locator("#chk-drop-stock-qr").count() == 1:
                page.click("#chk-drop-stock-qr", force=True)
                assert page.locator("#drop-stock-qr-panel").is_visible()

        assert ext_reqs == [], f"External network requests detected in offline mode: {ext_reqs}"
        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
    finally:
        ctx.close()
        server.shutdown()


def test_mobile_companion_pace_polygon_and_convoy_usability(browser: Browser) -> None:
    """Verify PACE rings, Polygon drawing, and labeled CoT convoy pins are interactive on iPhone 390x844."""
    server, base_url = _serve_dir(COMPANION_DIST)
    ctx = _new_context(browser, "iphone_390x844")
    try:
        page = ctx.new_page()
        page_errors, console_errors, ext_reqs = _attach_airgap_and_error_probes(page)
        page.goto(f"{base_url}/index.html", wait_until="domcontentloaded", timeout=20_000)
        page.wait_for_selector("#aoi-map", timeout=15_000)
        page.wait_for_timeout(1200)

        # 1. PACE Rings interactive flow
        page.click("#tab-maps", force=True)
        page.wait_for_timeout(150)
        page.click("#btn-add-bullseye", force=True)
        page.wait_for_timeout(350)
        assert page.locator("#bottom-sheet").is_hidden(), "Bottom sheet should auto-close when adjusting PACE rings"
        assert page.locator("#pace-tuner-bar").is_visible(), "PACE tuner bar must appear"
        assert page.locator(".pace-center-handle").count() == 1, "Draggable PACE center handle must render"
        assert page.locator(".pace-ring-badge").count() >= 1, "Outer PACE ring distance badge must render"
        assert page.locator("#pace-ring-toggles .chip-btn.active").count() == 4, "4 active PACE ring toggle chips"

        bbox_before = page.evaluate("() => window.__nosignalCompanion.picker.getBbox()")
        page.click('[data-pace-preset="trail"]', force=True)
        page.wait_for_timeout(250)
        assert page.locator("#pace-ring-toggles .chip-btn.active").count() == 3, "Trail preset enables P/A/C (3 rings)"
        bbox_trail = page.evaluate("() => window.__nosignalCompanion.picker.getBbox()")
        assert (bbox_trail[2] - bbox_trail[0]) < (bbox_before[2] - bbox_before[0]), "Trail preset shrinks outer bbox"

        # Slider must strictly increase estimated download size across 20 -> 75 -> 140 mi (no artificial clamp!)
        def _parse_mb(txt: str) -> float:
            import re
            m = re.search(r"([\d.]+)\s*(MB|GB)", txt or "")
            assert m, f"Missing MB/GB unit in estimate text: {txt!r}"
            val = float(m.group(1))
            return val * 1024.0 if m.group(2) == "GB" else val

        page.locator("#pace-radius-slider").fill("20")
        page.locator("#pace-radius-slider").dispatch_event("input")
        page.wait_for_timeout(100)
        est_20 = _parse_mb(page.locator("#pace-tuner-est").text_content() or "")

        page.locator("#pace-radius-slider").fill("75")
        page.locator("#pace-radius-slider").dispatch_event("input")
        page.wait_for_timeout(100)
        est_75 = _parse_mb(page.locator("#pace-tuner-est").text_content() or "")

        page.locator("#pace-radius-slider").fill("140")
        page.locator("#pace-radius-slider").dispatch_event("input")
        page.wait_for_timeout(100)
        assert "140 mi" in (page.locator("#pace-radius-value").text_content() or "")
        est_140 = _parse_mb(page.locator("#pace-tuner-est").text_content() or "")
        assert est_20 < est_75 < est_140, f"Estimate must scale monotonically with radius: {est_20}, {est_75}, {est_140}"

        # Extending 1m LiDAR coverage from 5 mi -> 25 mi must update scope and increase estimate
        page.click('[data-pace-lidar="wide_25mi"]', force=True)
        page.wait_for_timeout(120)
        assert page.evaluate("() => window.__nosignalCompanion.picker.getPaceLidarScope()") == "wide_25mi"
        est_140_wide = _parse_mb(page.locator("#pace-tuner-est").text_content() or "")
        assert est_140_wide > est_140, f"25 mi 1m LiDAR estimate ({est_140_wide}) must exceed 5 mi ({est_140})"
        page.click('[data-pace-lidar="core_5mi"]', force=True)
        page.wait_for_timeout(100)
        assert page.evaluate("() => window.__nosignalCompanion.picker.getPaceLidarScope()") == "core_5mi"

        ov_pace = _measure_overflow(page)
        assert ov_pace["docScrollWidth"] <= ov_pace["docClientWidth"]

        # Toggle E ring back on, confirm Use This Area returns to Maps sheet
        page.click('[data-pace-ring="E"]', force=True)
        page.wait_for_timeout(150)
        assert page.locator("#pace-ring-toggles .chip-btn.active").count() == 4
        page.click("#btn-pace-use", force=True)
        page.wait_for_timeout(150)
        assert page.locator("#bottom-sheet").is_visible()

        # 2. Polygon drawing: Box & Sculpt default (coexists with PACE rings) + midpoint split + corner delete + Undo + Tap to Plot
        page.click("#btn-draw-polygon", force=True)
        page.wait_for_timeout(250)
        assert page.locator("#bottom-sheet").is_hidden()
        assert page.locator("#polygon-tuner-bar").is_visible()
        assert page.locator(".pace-center-handle").count() == 1, "Entering Polygon mode should keep existing PACE rings"
        assert page.locator(".poly-corner-handle").count() == 4, "Starter box should drop 4 corner handles"
        assert page.locator(".poly-mid-handle").count() == 4, "Starter box should show 4 + midpoint handles"
        assert not page.locator("#btn-poly-use").is_disabled()
        assert "sq mi" in (page.locator("#polygon-tuner-stats").text_content() or "")
        assert "PACE" in (page.locator("#polygon-tuner-stats").text_content() or ""), "Polygon bar should note PACE is also included"

        # Confirm Maps sheet shows BOTH selected area pills, combined estimate > single, and individual remove works
        page.click("#btn-poly-use", force=True)
        page.wait_for_timeout(150)
        assert page.locator("#selected-areas-list .area-pill").count() == 2, "Both PACE and Polygon pills must appear"
        assert "BOTH" in (page.locator("#area-summary").text_content() or "")
        assert "Both Areas" in (page.locator("#btn-download-area").text_content() or "")
        est_both = _parse_mb(page.locator("#size-estimate-label").text_content() or "")
        assert est_both > est_140, f"Combined estimate ({est_both}) must exceed PACE-only ({est_140})"

        # Check Maps server row overflow with Scan LAN & Sync Seed buttons present & clickable
        ov_maps = _measure_overflow(page)
        assert ov_maps["docScrollWidth"] <= ov_maps["docClientWidth"], f"Maps sheet overflow with Scan LAN / Sync Seed buttons: {ov_maps}"
        assert page.locator("#btn-maps-scan-lan").is_visible()
        assert page.locator("#btn-maps-sync-seed").is_visible()
        assert (page.locator("#btn-maps-load-catalog").text_content() or "").strip() == "Browse"
        assert page.locator("#maps-download-confirm").count() == 1
        assert page.locator("#btn-maps-cancel-download").count() == 1
        page.click("#btn-maps-scan-lan", force=True)
        page.wait_for_timeout(150)
        scan_status = (page.locator("#maps-download-status").text_content() or "").lower()
        assert "mobile app" in scan_status or "iphone" in scan_status, f"Unexpected scan status: {scan_status}"
        page.click("#btn-maps-sync-seed", force=True)
        page.wait_for_timeout(150)
        sync_status = (page.locator("#maps-download-status").text_content() or "").lower()
        assert (
            "strict air-gap" in sync_status
            or "mobile app" in sync_status
            or "iphone" in sync_status
        ), f"Unexpected sync status: {sync_status}"
        page.click("#btn-download-area", force=True)
        page.wait_for_timeout(150)
        dl_toast = (page.locator("#status-toast").text_content() or "").lower()
        assert "mobile app" in dl_toast or "iphone" in dl_toast, f"Unexpected download toast: {dl_toast}"

        # Remove ONLY PACE via its pill × button -> Polygon remains intact
        page.click('[data-remove-area="pace"]', force=True)
        page.wait_for_timeout(150)
        assert page.locator(".pace-center-handle").count() == 0
        assert page.locator(".poly-corner-handle").count() == 4
        assert page.locator("#selected-areas-list .area-pill").count() == 1
        assert "Polygon" in (page.locator("#btn-download-area").text_content() or "")

        # Re-open Polygon editor for midpoint split / delete / Undo / Tap to Plot checks
        page.click("#btn-draw-polygon", force=True)
        page.wait_for_timeout(200)

        # Tap a + midpoint handle -> inserts a 5th corner
        page.locator(".poly-mid-hit").first.click(force=True)
        page.wait_for_timeout(320)
        assert page.locator(".poly-corner-handle").count() == 5, "Clicking + midpoint must add a 5th corner"
        assert page.locator(".poly-mid-handle").count() == 5

        # Tap a corner handle -> deletes back to 4 corners
        page.locator(".poly-handle-hit").first.click(force=True)
        page.wait_for_timeout(320)
        assert page.locator(".poly-corner-handle").count() == 4, "Tapping corner must delete it down to 4"

        # Undo restores 5 corners
        page.click("#btn-poly-undo", force=True)
        page.wait_for_timeout(150)
        assert page.locator(".poly-corner-handle").count() == 5, "Undo must restore 5 corners"

        # Clear and switch to Tap to Plot mode
        page.click("#btn-poly-clear", force=True)
        page.wait_for_timeout(120)
        assert page.locator(".poly-corner-handle").count() == 0
        page.click("#btn-poly-mode-tap", force=True)
        page.wait_for_timeout(120)
        page.mouse.click(120, 260)
        page.wait_for_timeout(120)
        assert page.locator(".poly-corner-handle").count() == 1
        page.mouse.click(260, 260)
        page.wait_for_timeout(120)
        assert page.locator(".poly-corner-handle").count() == 2
        page.mouse.click(200, 380)
        page.wait_for_timeout(120)
        assert page.locator(".poly-corner-handle").count() == 3
        assert not page.locator("#btn-poly-use").is_disabled()
        page.click("#btn-poly-clear", force=True)
        page.click("#tab-more", force=True)
        page.wait_for_timeout(150)
        page.click("#btn-sheet-close", force=True)
        page.wait_for_timeout(150)

        # 3. Red-Light OLED night mode must be decoupled from Activity Profiles
        for prof in ("offroad", "ham", "marine", "tactical", "hiking"):
            page.evaluate("(p) => window.__nosignalCompanion.applyProfile(p, false)", prof)
            is_oled = page.evaluate("() => document.body.classList.contains('theme-oled')")
            assert is_oled is False, f"Switching to profile {prof!r} must NOT auto-enable OLED mode"
        page.click("#btn-oled-toggle", force=True)
        assert page.evaluate("() => document.body.classList.contains('theme-oled')") is True
        for prof in ("marine", "hiking", "tactical"):
            page.evaluate("(p) => window.__nosignalCompanion.applyProfile(p, false)", prof)
            assert page.evaluate("() => document.body.classList.contains('theme-oled')") is True, (
                f"Switching to profile {prof!r} must preserve user's manual OLED setting"
            )
        page.click("#btn-oled-toggle", force=True)
        assert page.evaluate("() => document.body.classList.contains('theme-oled')") is False

        # 4. Labeled CoT Demo Convoy markers on map
        page.click("#tab-team", force=True)
        page.wait_for_timeout(150)
        page.click("#btn-load-demo-convoy", force=True)
        page.wait_for_timeout(250)
        assert page.locator(".cot-pin-marker").count() == 4, "All 4 demo convoy callsign markers must render"

        # 5. Live Map Layers Selector popover + opacity + CoT/AOI/Imagery/Terrain toggles + OLED compliance
        if page.locator("#bottom-sheet").is_visible():
            page.click("#btn-sheet-close", force=True)
            page.wait_for_timeout(150)
        page.click("#btn-map-layers", force=True)
        page.wait_for_timeout(150)
        assert page.locator("#layers-panel").is_visible(), "Map Layers panel must open from rail button"
        ov_layers = _measure_overflow(page)
        assert ov_layers["docScrollWidth"] <= ov_layers["docClientWidth"], f"Layers panel overflow: {ov_layers}"

        # Imagery opacity slider exists (hidden until satellite imagery is mounted)
        assert page.locator("#vis-imagery-opacity").count() == 1
        page.evaluate(
            """() => {
                const el = document.querySelector('#vis-imagery-opacity');
                el.value = '55';
                el.dispatchEvent(new Event('input', { bubbles: true }));
            }"""
        )
        assert "55%" in (page.locator("#vis-imagery-opacity-val").text_content() or "")
        vis_state = page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState()")
        assert abs(vis_state["imageryOpacity"] - 0.55) < 0.01

        # Toggle terrain off/on and verify state updates
        page.click("#vis-terrain", force=True)
        vis_state2 = page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState()")
        assert vis_state2["terrain"] is False
        page.click("#vis-terrain", force=True)

        # Verify Draped Land Surface buttons, Slope Angle toggle, and Advanced Saved Area Outlines toggle
        page.click('[data-land-surface="lidar_mono"]', force=True)
        assert page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState().reliefMode") == "lidar_mono"
        page.click("#vis-slope-overlay", force=True)
        assert page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState().slopeOverlay") is True
        page.click("#btn-layers-advanced", force=True)
        page.wait_for_timeout(120)
        page.click("#vis-footprints", force=True)
        assert page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState().footprints") is False
        assert page.locator("#offline-storage-summary").count() == 1
        assert page.locator("#btn-clear-slices").count() == 1

        # Toggle CoT off -> DOM markers hidden, then back on -> visible
        page.click("#vis-cot", force=True)
        page.wait_for_timeout(100)
        cot_hidden = page.evaluate(
            "() => Array.from(document.querySelectorAll('.cot-pin-marker')).every(el => el.style.display === 'none')"
        )
        assert cot_hidden is True, "Toggling CoT off must hide convoy pin markers"
        page.click("#vis-cot", force=True)
        page.wait_for_timeout(100)
        cot_shown = page.evaluate(
            "() => Array.from(document.querySelectorAll('.cot-pin-marker')).every(el => el.style.display !== 'none')"
        )
        assert cot_shown is True, "Toggling CoT back on must restore convoy pin markers"

        # Verify OLED mode strips backdrop-filter blur from layers panel
        page.click("#btn-oled-toggle", force=True)
        page.wait_for_timeout(100)
        blur_val = page.evaluate("() => getComputedStyle(document.querySelector('#layers-panel')).backdropFilter")
        assert blur_val in ("none", ""), f"OLED mode must disable backdrop-filter on layers panel, got {blur_val!r}"
        page.click("#btn-oled-toggle", force=True)

        # Close layers panel and verify GPS toggle starts OFF (no silent startup prompt)
        assert page.locator("#chk-gps-location").is_checked() is False
        page.click("#btn-layers-close", force=True)
        page.wait_for_timeout(120)
        assert page.locator("#layers-panel").is_hidden()
        assert page.locator("#chk-confirm-range-slice").count() == 1

        assert ext_reqs == [], f"External network requests detected: {ext_reqs}"
        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
    finally:
        ctx.close()
        server.shutdown()
