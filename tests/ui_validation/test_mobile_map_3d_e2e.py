"""Exhaustive Playwright E2E UI validation for Mobile Companion Map, 3D Topo, Layers & UHD LiDAR.

Exercises every top-bar, right-rail, and Map Layers drawer control in `apps/mobile-companion/`
against a real same-origin local loopback server serving real Zion `.zim` / `NSMSLIC1` archives
(configured via `CUJ_ZIM_DIR` env var, falling back cleanly to repo `dist/`).

Run locally with real Zion terrain & z16-z17 UHD archives:
    CUJ_ZIM_DIR=/path/to/missions .venv/bin/pytest -v tests/ui_validation/test_mobile_map_3d_e2e.py
"""

from __future__ import annotations

import http.server
import json
import math
import mimetypes
import os
import re
import socketserver
import threading
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

from terrazim.mission.server import _read_zim_entry_bytes
from terrazim.zim.zim_index import read_tile_by_zim_index

REPO_ROOT = Path(__file__).resolve().parents[2]
MOBILE_DIST_DIR = REPO_ROOT / "apps" / "mobile-companion" / "dist"
TILE_PATH_RE = re.compile(r"^tiles/([^/]+)/(\d+)/(\d+)/(\d+)\.(webp|png|pbf|jpg)$", re.IGNORECASE)


def _discover_zim_dir() -> Path | None:
    env_dir = os.environ.get("CUJ_ZIM_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        if p.is_dir():
            return p
    fallback = REPO_ROOT / "dist"
    if fallback.is_dir() and any(fallback.glob("*.zim")):
        return fallback
    return None


def _is_nsmslic1(zim_path: Path) -> bool:
    try:
        with zim_path.open("rb") as f:
            return f.read(8) == b"NSMSLIC1"
    except OSError:
        return False


def _load_idx_json(zim_path: Path) -> dict[str, Any] | None:
    idx_path = zim_path.with_name(zim_path.name + ".idx")
    if not idx_path.is_file():
        return None
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _infer_archive_summary(zim_path: Path) -> dict[str, Any]:
    archive_id = zim_path.stem
    filename = zim_path.name
    size_bytes = zim_path.stat().st_size
    idx_data = _load_idx_json(zim_path)
    is_slice = _is_nsmslic1(zim_path)

    map_cfg: dict[str, Any] = {}
    if not is_slice:
        raw_cfg = _read_zim_entry_bytes(zim_path, "map-config.json")
        if raw_cfg is not None:
            try:
                parsed = json.loads(raw_cfg[1].decode("utf-8"))
                if isinstance(parsed, dict):
                    map_cfg = parsed
            except Exception:
                pass

    tiers: list[str] = []
    tier_zooms: dict[str, list[int]] = {}
    tile_count = 0

    if idx_data and isinstance(idx_data.get("tiers"), dict):
        for tname, tmap in idx_data["tiers"].items():
            if not isinstance(tmap, dict) or not tmap:
                continue
            zs = []
            for key in tmap.keys():
                parts = str(key).split("/")
                if parts and parts[0].isdigit():
                    zs.append(int(parts[0]))
            if zs:
                tiers.append(tname)
                tier_zooms[tname] = [min(zs), max(zs)]
                tile_count += len(tmap)

    low = filename.lower()
    if not tiers:
        if "world_base" in low or "basemap_world" in low:
            tiers = ["basemap"]
            tier_zooms["basemap"] = [0, 6]
        elif "imagery" in low:
            tiers = ["imagery"]
            tier_zooms["imagery"] = [8, 15]
        elif "trails" in low:
            tiers = ["trails"]
        elif "terrain_uhd" in low:
            tiers = ["terrain-lidar", "terrain-uhd"]
            tier_zooms["terrain-lidar"] = [16, 17]
            tier_zooms["terrain-uhd"] = [16, 17]
        elif "terrazim" in low:
            tiers = ["terrain-base", "terrain-lidar"]
            tier_zooms["terrain-base"] = [8, 13]
            tier_zooms["terrain-lidar"] = [14, 15]

    # Mirror Rust loopback aliasing: z16-z17 terrain UHD emits both terrain-lidar & terrain-uhd
    is_uhd = (
        "terrain_uhd" in low
        or str(map_cfg.get("layerType", "")).lower() == "terrain-uhd"
        or (idx_data and str(idx_data.get("layer_kind", "")).lower() == "terrain-uhd")
        or ("terrain-lidar" in tier_zooms and tier_zooms["terrain-lidar"][0] >= 16 and "terrain-base" not in tiers)
    )
    if is_uhd:
        if "terrain-uhd" not in tiers:
            tiers.append("terrain-uhd")
        if "terrain-lidar" in tier_zooms and "terrain-uhd" not in tier_zooms:
            tier_zooms["terrain-uhd"] = list(tier_zooms["terrain-lidar"])
        elif "terrain-uhd" in tier_zooms and "terrain-lidar" not in tier_zooms:
            tier_zooms["terrain-lidar"] = list(tier_zooms["terrain-uhd"])

    bounds = (
        (idx_data.get("bounds") if idx_data else None)
        or map_cfg.get("bounds")
        or [-180.0, -85.0, 180.0, 85.0]
    )
    uhd_boxes = (
        (idx_data.get("uhd_coverage_boxes") if idx_data else None)
        or map_cfg.get("uhdCoverageBoxes")
        or (([bounds] if is_uhd and isinstance(bounds, list) and len(bounds) == 4 else None))
    )
    layer_kind = (
        "terrain-uhd"
        if is_uhd
        else (
            str(idx_data.get("layer_kind"))
            if idx_data and idx_data.get("layer_kind")
            else str(map_cfg.get("layerType") or map_cfg.get("layerKind") or "terrazim")
        )
    )
    title = str(
        (idx_data.get("title") if idx_data else None)
        or map_cfg.get("title")
        or archive_id
    )

    summary: dict[str, Any] = {
        "archiveId": archive_id,
        "filename": filename,
        "title": title,
        "sizeBytes": size_bytes,
        "tileCount": tile_count,
        "bounds": bounds,
        "tiers": tiers,
        "tierZooms": tier_zooms,
        "layerKind": layer_kind,
        "hasSpatialIndex": idx_data is not None,
    }
    if uhd_boxes:
        summary["uhdCoverageBoxes"] = uhd_boxes
    return summary


class _MobileLoopbackTestServer:
    """Same-origin HTTP server serving `apps/mobile-companion/dist/` + real ZIM/NSMSLIC1 `/content/`."""

    def __init__(self, dist_dir: Path, zim_dir: Path) -> None:
        self.dist_dir = dist_dir.resolve()
        self.zim_dir = zim_dir.resolve()
        self.archives: dict[str, dict[str, Any]] = {}
        self.zim_paths: dict[str, Path] = {}
        self.idx_cache: dict[str, dict[str, Any]] = {}
        self._load_archives()
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def _load_archives(self) -> None:
        for zpath in sorted(self.zim_dir.glob("*.zim")):
            if zpath.name.startswith("cuj_canary"):
                continue
            summary = _infer_archive_summary(zpath)
            aid = summary["archiveId"]
            self.archives[aid] = summary
            self.zim_paths[aid] = zpath
            idx = _load_idx_json(zpath)
            if idx is not None:
                self.idx_cache[aid] = idx

    def read_entry(self, archive_id: str, entry_path: str) -> tuple[str, bytes] | None:
        zpath = self.zim_paths.get(archive_id)
        if zpath is None:
            return None
        rel = entry_path.lstrip("/")
        if _is_nsmslic1(zpath):
            idx = self.idx_cache.get(archive_id)
            if idx is None:
                return None
            if rel == "map-config.json":
                summary = self.archives[archive_id]
                cfg = {
                    "schema": "nosignalmaps.slice-config.v1",
                    "title": summary["title"],
                    "bounds": summary["bounds"],
                    "layerType": summary["layerKind"],
                    "uhdCoverageBoxes": summary.get("uhdCoverageBoxes", []),
                }
                return "application/json; charset=utf-8", json.dumps(cfg).encode("utf-8")
            m = TILE_PATH_RE.match(rel)
            if not m:
                return None
            tier, zs, xs, ys, ext = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4)), m.group(5).lower()
            raw = read_tile_by_zim_index(zpath, idx, tier, zs, xs, ys)
            if raw is None and tier == "terrain-uhd":
                raw = read_tile_by_zim_index(zpath, idx, "terrain-lidar", zs, xs, ys)
            elif raw is None and tier == "terrain-lidar":
                raw = read_tile_by_zim_index(zpath, idx, "terrain-uhd", zs, xs, ys)
            if raw is None:
                return None
            ctype = {
                "webp": "image/webp",
                "png": "image/png",
                "jpg": "image/jpeg",
                "pbf": "application/x-protobuf",
            }.get(ext, "application/octet-stream")
            return ctype, raw

        # Standard ZIM\x04 archive
        res = _read_zim_entry_bytes(zpath, rel)
        if res is None and rel.startswith("tiles/terrain-uhd/"):
            res = _read_zim_entry_bytes(zpath, rel.replace("tiles/terrain-uhd/", "tiles/terrain-lidar/", 1))
        return res

    def start(self) -> str:
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_cors(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "*")

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self._send_cors()
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path
                if path == "/api/catalog.json":
                    payload = json.dumps({"archives": list(parent.archives.values())}).encode("utf-8")
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if path.startswith("/content/"):
                    rest = path.removeprefix("/content/")
                    parts = rest.split("/", 1)
                    aid = unquote(parts[0])
                    entry_path = unquote(parts[1]) if len(parts) > 1 and parts[1] else "index.html"
                    entry = parent.read_entry(aid, entry_path)
                    if entry is None:
                        body = b"Not Found"
                        self.send_response(404)
                        self._send_cors()
                        self.send_header("Content-Type", "text/plain")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    ctype, data = entry
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", ctype)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                rel = unquote(path.lstrip("/")) or "index.html"
                target = (parent.dist_dir / rel).resolve()
                if not (target == parent.dist_dir or parent.dist_dir in target.parents):
                    self.send_error(403)
                    return
                if target.is_dir():
                    target = target / "index.html"
                if not target.is_file():
                    self.send_error(404)
                    return
                data = target.read_bytes()
                ctype, _ = mimetypes.guess_type(str(target))
                if target.suffix == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif target.suffix == ".css":
                    ctype = "text/css; charset=utf-8"
                elif target.suffix == ".html":
                    ctype = "text/html; charset=utf-8"
                elif target.suffix == ".json":
                    ctype = "application/json; charset=utf-8"
                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class _ReusableTCPServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = _ReusableTCPServer(("127.0.0.1", 0), _Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


@pytest.fixture(scope="module")
def mobile_session():
    if not (MOBILE_DIST_DIR / "index.html").is_file():
        pytest.skip("apps/mobile-companion/dist/index.html not built; run `npm run build` in apps/mobile-companion")
    zim_dir = _discover_zim_dir()
    if zim_dir is None:
        pytest.skip("No .zim directory available (set CUJ_ZIM_DIR)")

    srv = _MobileLoopbackTestServer(MOBILE_DIST_DIR, zim_dir)
    base_url = srv.start()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(
                viewport={"width": 390, "height": 844},
                permissions=["geolocation"],
                geolocation={"latitude": 37.268, "longitude": -112.948, "accuracy": 8},
            )
            page = ctx.new_page()
            ext_reqs: list[str] = []
            page_errs: list[str] = []
            console_errs: list[str] = []
            tile_200_urls: list[str] = []

            def _route(route):
                u = route.request.url
                if u.startswith(base_url) or u.startswith("data:") or u.startswith("blob:"):
                    route.continue_()
                else:
                    ext_reqs.append(u)
                    route.abort()

            page.route("**/*", _route)
            page.on("pageerror", lambda e: page_errs.append(str(e)))
            page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
            page.on(
                "response",
                lambda r: tile_200_urls.append(r.url)
                if r.status == 200 and "/content/" in r.url and "/tiles/" in r.url
                else None,
            )

            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_function("() => Boolean(window.__nosignalCompanion && window.__nosignalCompanion.getMap())", timeout=10000)

            # Mount all discovered archives via the real companion API
            page.evaluate(
                """([base, archives]) => {
                    const api = window.__nosignalCompanion;
                    for (const arch of archives) {
                        api.mountArchive(base, arch);
                    }
                }""",
                [base_url, list(srv.archives.values())],
            )
            page.wait_for_timeout(600)

            yield {
                "page": page,
                "base_url": base_url,
                "server": srv,
                "ext_reqs": ext_reqs,
                "page_errs": page_errs,
                "console_errs": console_errs,
                "tile_200_urls": tile_200_urls,
            }
            ctx.close()
            browser.close()
    finally:
        srv.stop()


def _assert_no_runtime_errors(session: dict[str, Any]) -> None:
    assert session["ext_reqs"] == [], f"Unexpected external requests: {session['ext_reqs']}"
    assert session["page_errs"] == [], f"Uncaught page errors: {session['page_errs']}"
    bad_console = [
        e for e in session["console_errs"]
        if "status of 404 (Not Found)" not in e
        and "Failed to load resource" not in e
    ]
    assert bad_console == [], f"Unexpected console errors: {bad_console}"


def test_top_bar_gazetteer_search_and_all_profiles(mobile_session: dict[str, Any]) -> None:
    page = mobile_session["page"]

    # 1. Gazetteer search -> "Zion" -> select result -> map moves to Zion -> clear
    page.click("#gazetteer-query")
    page.fill("#gazetteer-query", "Zion")
    page.wait_for_selector("#gazetteer-results:not([hidden]) li", timeout=5000)
    first_text = page.locator("#gazetteer-results li").first.inner_text()
    assert "Zion" in first_text
    page.locator("#gazetteer-results li").first.click()
    page.wait_for_timeout(550)

    center = page.evaluate(
        "() => { const c = window.__nosignalCompanion.getMap().getCenter(); return [c.lng, c.lat]; }"
    )
    assert -113.4 <= center[0] <= -112.6, f"Expected Zion longitude, got {center}"
    assert 37.0 <= center[1] <= 37.6, f"Expected Zion latitude, got {center}"

    assert page.locator("#btn-gazetteer-clear").is_visible()
    page.click("#btn-gazetteer-clear")
    assert page.input_value("#gazetteer-query") == ""
    assert page.locator("#gazetteer-results").is_hidden()

    # 2. Profile selector dropdown -> switch EVERY built-in profile
    expected_profiles = [
        ("offroad", "Off-Road", True),
        ("ham", "HAM RF", True),
        ("marine", "Marine", True),
        ("tactical", "Tactical", False),
        ("hiking", "Hiking", False),
    ]
    for profile_id, label, expect_gloved in expected_profiles:
        page.click("#btn-profile-pill")
        page.wait_for_selector("#profile-dropdown-menu:not([hidden])", timeout=3000)
        item = page.locator(f'#profile-dropdown-menu [data-profile-select="{profile_id}"]')
        item.click()
        page.wait_for_timeout(150)
        assert page.locator("#profile-pill-label").inner_text().strip() == label
        assert page.locator("#profile-dropdown-menu").is_hidden()
        assert item.get_attribute("aria-checked") == "true"
        has_gloved = page.evaluate("() => document.body.classList.contains('mode-gloved')")
        assert has_gloved is expect_gloved, f"Profile {profile_id} gloved={has_gloved}, expected {expect_gloved}"
        if profile_id == "offroad":
            assert page.locator("#offroad-tilt-hud").is_visible()
        elif profile_id == "hiking":
            assert page.locator("#offroad-tilt-hud").is_hidden()

    _assert_no_runtime_errors(mobile_session)


def test_right_rail_3d_topo_surface_oled_gloved_locate_and_track(mobile_session: dict[str, Any]) -> None:
    page = mobile_session["page"]

    # Center on Zion at z13 so terrain DEM is mounted and active
    page.evaluate("() => window.__nosignalCompanion.getMap().jumpTo({ center: [-112.95, 37.265], zoom: 13.0, pitch: 0 })")
    page.wait_for_timeout(450)

    # 1. Locate / GPS button
    page.click("#btn-locate-me")
    page.wait_for_timeout(450)
    assert "active" in (page.locator("#btn-locate-me").get_attribute("class") or "")
    # Toggle GPS back off cleanly so it doesn't interfere with later pan/zoom checks
    page.click("#btn-locate-me")
    page.wait_for_timeout(150)

    # 2. 3D Button (#btn-globe): 0° -> 55° -> 72° -> 0° with REAL map.getTerrain() toggling!
    page.click("#btn-globe")
    page.wait_for_function("() => Math.round(window.__nosignalCompanion.getMap().getPitch()) >= 50", timeout=3000)
    st1 = page.evaluate(
        """() => {
            const m = window.__nosignalCompanion.getMap();
            const t = m.getTerrain();
            return { pitch: Math.round(m.getPitch()), hasTerrain: Boolean(t), exag: t ? t.exaggeration : 0 };
        }"""
    )
    assert st1["hasTerrain"], f"Expected map.getTerrain() != null after 1st 3D tap: {st1}"
    assert st1["pitch"] >= 50, f"Expected pitch ~55° after 1st 3D tap: {st1}"
    assert page.locator("#vis-terrain-3d").is_checked()

    page.click("#btn-globe")
    page.wait_for_function("() => Math.round(window.__nosignalCompanion.getMap().getPitch()) >= 68", timeout=3000)
    st2 = page.evaluate(
        """() => {
            const m = window.__nosignalCompanion.getMap();
            return { pitch: Math.round(m.getPitch()), hasTerrain: Boolean(m.getTerrain()) };
        }"""
    )
    assert st2["hasTerrain"] and st2["pitch"] >= 68, f"Expected pitch ~72° after 2nd 3D tap: {st2}"

    page.click("#btn-globe")
    page.wait_for_function("() => Math.round(window.__nosignalCompanion.getMap().getPitch()) <= 3", timeout=3000)
    st3 = page.evaluate(
        """() => {
            const m = window.__nosignalCompanion.getMap();
            return { pitch: Math.round(m.getPitch()), hasTerrain: Boolean(m.getTerrain()) };
        }"""
    )
    assert not st3["hasTerrain"] and st3["pitch"] <= 3, f"Expected flat 2D after 3rd 3D tap: {st3}"
    assert not page.locator("#vis-terrain-3d").is_checked()

    # 3. Quick Topo / Sat surface button (#btn-surface-quick)
    if page.locator("#btn-surface-quick").is_visible():
        before_surf = page.evaluate("() => window.__nosignalCompanion.picker.getEffectiveLandSurface()")
        page.click("#btn-surface-quick")
        page.wait_for_timeout(200)
        after_surf = page.evaluate("() => window.__nosignalCompanion.picker.getEffectiveLandSurface()")
        assert after_surf != before_surf
        page.click("#btn-surface-quick")
        page.wait_for_timeout(200)
        restored_surf = page.evaluate("() => window.__nosignalCompanion.picker.getEffectiveLandSurface()")
        assert restored_surf == before_surf

    # 4. Dark / Red-Light OLED theme toggle (#btn-oled-toggle)
    page.click("#btn-oled-toggle")
    page.wait_for_timeout(200)
    assert page.evaluate("() => document.body.classList.contains('theme-oled')")
    page.click("#btn-oled-toggle")
    page.wait_for_timeout(200)
    assert not page.evaluate("() => document.body.classList.contains('theme-oled')")

    # 5. Gloved Mode toggle (#chk-gloved-mode inside More tab)
    page.click("#tab-more")
    page.wait_for_selector("#sheet-more:not([hidden])", timeout=3000)
    # Expand Display & Field Mode card if collapsed
    display_card = page.locator("#sheet-more details").first
    if display_card.count() > 0:
        display_card.evaluate("(el) => { el.open = true; }")
    page.locator("#chk-gloved-mode").evaluate("(el) => el.click()")
    page.wait_for_timeout(150)
    assert page.evaluate("() => document.body.classList.contains('mode-gloved')")
    page.locator("#chk-gloved-mode").evaluate("(el) => el.click()")
    page.wait_for_timeout(150)
    assert not page.evaluate("() => document.body.classList.contains('mode-gloved')")
    # Also verify regression fix: opening Map Layers while More sheet is open auto-closes #bottom-sheet!
    page.click("#btn-map-layers")
    page.wait_for_selector("#layers-panel:not([hidden])", timeout=3000)
    assert not page.evaluate("() => document.getElementById('bottom-sheet')?.classList.contains('open')"), (
        "Opening Map Layers must auto-close any open bottom sheet so controls are never obscured"
    )
    page.click("#btn-layers-close")
    page.wait_for_timeout(150)

    # 6. Track Recording Start -> Stop -> Export GPX
    page.click("#btn-track-toggle")
    page.wait_for_timeout(350)
    assert "recording" in (page.locator("#btn-track-toggle").get_attribute("class") or "")
    # Inject a second track point via real recordPoint() API so GPX export always has a valid track
    page.evaluate(
        "() => window.__nosignalCompanion.trackRecorder.recordPoint({ lat: 37.269, lon: -112.947, altM: 1210 })"
    )
    page.click("#btn-track-toggle")
    page.wait_for_timeout(300)
    assert "recording" not in (page.locator("#btn-track-toggle").get_attribute("class") or "")

    page.click("#tab-maps")
    page.wait_for_selector("#sheet-maps:not([hidden])", timeout=3000)
    if not page.locator("#btn-track-export").is_disabled():
        page.click("#btn-track-export")
        page.wait_for_timeout(200)
    page.click("#tab-maps")
    page.wait_for_timeout(150)

    _assert_no_runtime_errors(mobile_session)


def test_map_layers_drawer_all_switches_sliders_marine_and_reset(mobile_session: dict[str, Any]) -> None:
    page = mobile_session["page"]

    # Open Map Layers drawer (ensure clean closed start)
    if page.locator("#layers-panel").is_hidden():
        page.click("#btn-map-layers")
    page.wait_for_selector("#layers-panel:not([hidden])", timeout=3000)

    # Basic <-> Advanced mode switch
    page.click("#btn-layers-advanced")
    page.wait_for_timeout(150)
    assert page.locator("#layers-panel").get_attribute("data-ui-mode") == "advanced"
    page.click("#btn-layers-basic")
    page.wait_for_timeout(150)
    assert page.locator("#layers-panel").get_attribute("data-ui-mode") == "basic"
    page.click("#btn-layers-advanced")
    page.wait_for_timeout(150)

    # Strict air-gap basemap button stays offline
    page.click("#btn-layers-basemap-online")
    page.wait_for_timeout(150)
    assert page.evaluate("() => window.__nosignalCompanion.picker.getBasemapMode()") == "offline"
    page.click("#btn-layers-basemap-offline")
    page.wait_for_timeout(100)

    # 3D View switch + Camera Tilt slider + 3D Topo [GPU] switch
    page.locator("#vis-view-3d").evaluate("(el) => el.click()")
    page.wait_for_timeout(250)
    assert page.locator("#vis-view-3d").is_checked()

    page.locator("#slider-3d-pitch").evaluate(
        "(el) => { el.value = '60'; el.dispatchEvent(new Event('input', { bubbles: true })); }"
    )
    page.wait_for_timeout(250)
    assert page.locator("#val-3d-pitch").inner_text().strip() == "60°"

    page.locator("#vis-terrain-3d").evaluate("(el) => el.click()")
    page.wait_for_timeout(300)
    assert page.evaluate("() => Boolean(window.__nosignalCompanion.getMap().getTerrain())")

    # Land surface segmented buttons: Topo Sun, LiDAR Mono, Satellite + Opacity
    page.click("#btn-surface-topo")
    page.wait_for_timeout(150)
    assert page.evaluate("() => window.__nosignalCompanion.picker.getEffectiveLandSurface()") == "topo_sun"

    page.click("#btn-surface-lidar")
    page.wait_for_timeout(150)
    assert page.evaluate("() => window.__nosignalCompanion.picker.getEffectiveLandSurface()") == "lidar_mono"

    if page.locator("#btn-surface-satellite").is_visible():
        page.click("#btn-surface-satellite")
        page.wait_for_timeout(150)
        assert page.evaluate("() => window.__nosignalCompanion.picker.getEffectiveLandSurface()") == "satellite"
        page.locator("#vis-imagery-opacity").evaluate(
            "(el) => { el.value = '60'; el.dispatchEvent(new Event('input', { bubbles: true })); }"
        )
        page.wait_for_timeout(150)
        assert page.locator("#vis-imagery-opacity-val").inner_text().strip() == "60%"

    page.click("#btn-surface-topo")
    page.wait_for_timeout(150)

    # Contour Lines switch: verify vector contour layers exist & toggle visibility
    has_contours = page.evaluate(
        """() => {
            const m = window.__nosignalCompanion.getMap();
            return Boolean(m.getLayer('nosignal-contours-minor') && m.getLayer('nosignal-contours-index'));
        }"""
    )
    assert has_contours, "Expected nosignal-contours-minor and nosignal-contours-index layers on map"

    page.locator("#vis-contours").evaluate("(el) => el.click()")
    page.wait_for_timeout(150)
    assert page.evaluate("() => window.__nosignalCompanion.getMap().getLayoutProperty('nosignal-contours-index', 'visibility')") == "none"
    page.locator("#vis-contours").evaluate("(el) => el.click()")
    page.wait_for_timeout(150)
    assert page.evaluate("() => window.__nosignalCompanion.getMap().getLayoutProperty('nosignal-contours-index', 'visibility')") == "visible"

    # Land 3D Exag slider, Relief Contrast slider, Cast Mountain Shadows toggle
    page.locator("#slider-land-3d-exag").evaluate(
        "(el) => { el.value = '2.4'; el.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    page.wait_for_timeout(200)
    assert page.locator("#val-land-3d-exag").inner_text().strip() == "2.4×"
    exag_now = page.evaluate("() => window.__nosignalCompanion.getMap().getTerrain()?.exaggeration ?? 0")
    assert abs(exag_now - 2.4) < 0.05, f"Expected 3D terrain exaggeration 2.4, got {exag_now}"

    page.locator("#slider-land-relief-exag").evaluate(
        "(el) => { el.value = '3.4'; el.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    page.wait_for_timeout(200)
    assert page.locator("#val-land-relief-exag").inner_text().strip() == "3.4×"
    assert abs(page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState().landReliefExag") - 3.4) < 0.05

    page.locator("#vis-land-shadows").evaluate("(el) => el.click()")
    page.wait_for_timeout(150)
    assert page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState().landCastShadows") is True

    # Slope Angle + Elevation Bands + Min/Max sliders
    page.locator("#vis-slope-overlay").evaluate("(el) => el.click()")
    page.wait_for_timeout(150)
    assert page.locator("#slope-legend-wrap").is_visible()

    page.locator("#vis-elev-band-overlay").evaluate("(el) => el.click()")
    page.wait_for_timeout(150)
    assert page.locator("#elev-band-controls").is_visible()
    page.locator("#slider-elev-min").evaluate(
        "(el) => { el.value = '1000'; el.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    page.locator("#slider-elev-max").evaluate(
        "(el) => { el.value = '2800'; el.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    page.wait_for_timeout(150)
    st_eb = page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState()")
    assert st_eb["elevBandMinM"] == 1000 and st_eb["elevBandMaxM"] == 2800

    # Trails, Topo master switch, CoT, Footprints, AOI, and per-pack switch
    for chk_id in ("#vis-trails", "#vis-cot", "#vis-footprints", "#vis-aoi"):
        page.locator(chk_id).evaluate("(el) => el.click()")
        page.wait_for_timeout(80)
        page.locator(chk_id).evaluate("(el) => el.click()")
        page.wait_for_timeout(80)

    pack_cb = page.locator("#layers-packs-list input[data-toggle-arch]").first
    if pack_cb.count() > 0:
        pack_cb.evaluate("(el) => el.click()")
        page.wait_for_timeout(150)
        pack_cb.evaluate("(el) => el.click()")
        page.wait_for_timeout(150)

    # Marine section controls (switch to marine profile to expose primary marine controls)
    page.evaluate("() => window.__nosignalCompanion.applyProfile('marine', false)")
    page.wait_for_timeout(150)
    assert page.locator("#layers-domain-marine").is_visible()
    page.select_option("#select-marine-preset", "wreck_3d")
    page.wait_for_timeout(120)
    page.click("#btn-marine-unit-m")
    page.wait_for_timeout(120)
    assert page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState().marineDepthUnit") == "m"
    page.click("#btn-marine-unit-ft")
    page.wait_for_timeout(120)
    page.click("#btn-sounding-inc")
    page.wait_for_timeout(100)
    assert page.locator("#val-sounding-density").inner_text().strip() == "Dense"
    page.click("#btn-sounding-dec")
    page.wait_for_timeout(100)
    assert page.locator("#val-sounding-density").inner_text().strip() == "Balanced"
    page.select_option("#select-marine-palette", "ocean")
    page.wait_for_timeout(100)
    page.locator("#chk-marine-multidir").evaluate("(el) => el.click()")
    page.locator("#chk-marine-slope-hi").evaluate("(el) => el.click()")
    page.wait_for_timeout(100)
    page.click("#btn-marine-reset-auto")
    page.wait_for_timeout(120)
    page.evaluate("() => window.__nosignalCompanion.applyProfile('hiking', false)")
    page.wait_for_timeout(150)

    # Reset Layers to Defaults
    page.click("#btn-layers-reset-defaults")
    page.wait_for_timeout(250)
    reset_st = page.evaluate("() => window.__nosignalCompanion.picker.getLayerVisibilityState()")
    assert reset_st["terrain3d"] is False
    assert reset_st["contours"] is True
    assert abs(reset_st["land3dExag"] - 1.6) < 0.01
    assert abs(reset_st["landReliefExag"] - 2.6) < 0.01
    assert reset_st["landCastShadows"] is False
    assert reset_st["slopeOverlay"] is False

    # Close Map Layers drawer
    page.click("#btn-layers-close")
    page.wait_for_timeout(150)
    assert page.locator("#layers-panel").is_hidden()

    _assert_no_runtime_errors(mobile_session)


def test_real_zion_z12_and_z16_z17_uhd_tiles_and_contours(mobile_session: dict[str, Any]) -> None:
    page = mobile_session["page"]
    srv: _MobileLoopbackTestServer = mobile_session["server"]
    base_url: str = mobile_session["base_url"]

    has_zion_base = "terrazim_us-ut-zion" in srv.archives
    uhd_ids = [aid for aid, a in srv.archives.items() if a.get("layerKind") == "terrain-uhd"]
    if not has_zion_base and not uhd_ids:
        pytest.skip("Zion terrain & UHD archives not present in CUJ_ZIM_DIR")

    # 1. Direct loopback HTTP 200 verification for real Zion z12 base & z16 UHD tiles
    if has_zion_base:
        with urllib.request.urlopen(f"{base_url}/content/terrazim_us-ut-zion/tiles/terrain-base/12/762/1590.webp", timeout=5) as r:
            assert r.status == 200
            assert "image/webp" in r.headers.get("Content-Type", "")
            assert len(r.read()) > 1000

    if uhd_ids:
        uhd_id = uhd_ids[0]
        uhd_idx = srv.idx_cache.get(uhd_id, {})
        lidar_tiles = (uhd_idx.get("tiers") or {}).get("terrain-lidar") or {}
        sample_z16 = next((k for k in lidar_tiles.keys() if k.startswith("16/")), None)
        sample_z17 = next((k for k in lidar_tiles.keys() if k.startswith("17/")), None)
        assert sample_z16 is not None, f"Expected z16 tiles in {uhd_id}"
        for zxy in [k for k in (sample_z16, sample_z17) if k]:
            for tier_path in ("terrain-lidar", "terrain-uhd"):
                with urllib.request.urlopen(f"{base_url}/content/{uhd_id}/tiles/{tier_path}/{zxy}.webp", timeout=5) as r:
                    assert r.status == 200
                    assert "image/webp" in r.headers.get("Content-Type", "")
                    assert len(r.read()) > 500

    # 2. Fly live browser to a real z12 base tile AND a real z16 UHD tile in 3D Topo + Contours
    mobile_session["tile_200_urls"].clear()
    if has_zion_base:
        page.evaluate(
            """() => {
                const api = window.__nosignalCompanion;
                api.picker.setLayerVisibility({ landSurface: 'topo_sun', terrain: true, contours: true });
                api.getMap().jumpTo({ center: [-112.95, 37.24], zoom: 12.2, pitch: 0 });
            }"""
        )
        page.wait_for_timeout(900)

    uhd_center = [-112.948, 37.268]
    if uhd_ids:
        uhd_idx = srv.idx_cache.get(uhd_ids[0], {})
        lidar_tiles = (uhd_idx.get("tiers") or {}).get("terrain-lidar") or {}
        z16_keys = [k for k in lidar_tiles.keys() if k.startswith("16/")]
        if z16_keys:
            z_t, x_t, y_t = map(int, z16_keys[len(z16_keys) // 2].split("/"))
            n_t = 1 << z_t
            lon_t = ((x_t + 0.5) / n_t) * 360.0 - 180.0
            lat_t = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y_t + 0.5) / n_t))))
            uhd_center = [lon_t, lat_t]

    page.evaluate(
        """(center) => {
            const api = window.__nosignalCompanion;
            api.picker.setLayerVisibility({ landSurface: 'topo_sun', terrain: true, contours: true });
            api.setTerrain3d(true);
            api.getMap().jumpTo({ center, zoom: 16.0, pitch: 55 });
        }""",
        uhd_center,
    )
    page.wait_for_timeout(1200)

    assert len(mobile_session["tile_200_urls"]) > 0, "Expected live HTTP 200 terrain tile loads at Zion z12/z16"
    if uhd_ids:
        uhd_status = page.evaluate("() => window.__nosignalCompanion.picker.getTerrainUhdOverlayStatus([])")
        assert uhd_status["hasMountedUhd"] is True
        assert uhd_status["insideActiveBox"] is True
        assert "1m UHD" in uhd_status["badgeLabel"]

        # Open Map Layers briefly to verify #terrain-uhd-badge is visible
        if page.locator("#layers-panel").is_hidden():
            page.click("#btn-map-layers")
        page.wait_for_selector("#layers-panel:not([hidden])", timeout=3000)
        assert page.locator("#terrain-uhd-badge").is_visible()
        assert "1m UHD" in page.locator("#terrain-uhd-badge").inner_text()
        page.click("#btn-layers-close")
        page.wait_for_timeout(150)

    # 3. Standalone UHD zoom-in pill check: hide base terrain, zoom to z12.5, click #terrain-uhd-pill -> zooms to z16+
    if has_zion_base and uhd_ids:
        page.evaluate(
            """(center) => {
                const api = window.__nosignalCompanion;
                api.picker.setArchiveVisibility('terrazim_us-ut-zion', false);
                api.getMap().jumpTo({ center, zoom: 12.5, pitch: 0 });
            }""",
            uhd_center,
        )
        page.wait_for_timeout(450)
        assert page.locator("#terrain-uhd-pill").is_visible(), "Expected standalone UHD zoom-in pill at z12.5"
        page.click("#terrain-uhd-pill")
        page.wait_for_timeout(800)
        zoom_after = page.evaluate("() => window.__nosignalCompanion.getMap().getZoom()")
        assert zoom_after >= 15.8, f"Expected #terrain-uhd-pill to zoom into z16+, got z{zoom_after:.2f}"
        # Restore base terrain archive
        page.evaluate("() => window.__nosignalCompanion.picker.setArchiveVisibility('terrazim_us-ut-zion', true)")
        page.wait_for_timeout(200)

    _assert_no_runtime_errors(mobile_session)
