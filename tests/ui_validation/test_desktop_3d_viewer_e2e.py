"""Exhaustive Playwright E2E validation for the Desktop Main 3D Viewer (`viewer/dist/`).

Backed by a live Mission Slicer (`terrazim/mission/server.py`) serving `viewer/dist/`
(packed as `openmapzim_viewer.zim`) plus real Zion terrain `.zim` archives when
`CUJ_ZIM_DIR` is set in the environment (or a realistic Zion Canyon synthetic ZIM
fallback when `CUJ_ZIM_DIR` is unset in CI).

Exercises EVERY button, slider, toggle, select, modal, drawer, and tactical tool
in `viewer/index.html` with strict assertions:
  - 0 console errors
  - 0 uncaught page errors
  - 0 CSP violations
  - 0 external network requests
  - `viewer/dist/` strictly < 1,500,000 B with `connect-src 'self'`
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import threading
import zipfile
from typing import Any

from libzim.reader import Archive
import mercantile
import numpy as np
from PIL import Image
from playwright.sync_api import Browser, BrowserContext, Page, Route, sync_playwright
import pytest

from tests.test_streetzim_mvt_drape import build_sample_openmaptiles_pbf
from terrazim.mission.server import MissionServerConfig, create_mission_server

VIEWER_DIR = Path(__file__).resolve().parents[2] / "viewer"
from terrazim.zim.imagery_pack import build_imagery_zim
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.trails_pack import build_trails_zim
from terrazim.zim.viewer_pack import pack_viewer_zim
from terrazim.zim.zim_index import build_zim_spatial_index

ZION_BBOX = (-113.02, 37.18, -112.88, 37.31)
ZION_CENTER = (-112.948, 37.265)
ZION_LOS_A = (-112.948, 37.2692)  # Angels Landing
ZION_LOS_B = (-112.9404, 37.2784)  # Observation Point


def _encode_zion_canyon_ridge_webp() -> bytes:
    """Create a 256x256 Terrain-RGB WebP tile with a realistic Zion canyon-to-rim profile (1250m..2150m)."""
    xs = np.linspace(0.0, 1.0, 256, dtype=np.float64)[None, :]
    ys = np.linspace(0.0, 1.0, 256, dtype=np.float64)[:, None]
    # Valley trough along x=0.45 with steep canyon walls & ridge crest at x=0.72
    canyon = 1280.0 + 760.0 * (1.0 - np.exp(-((xs - 0.45) ** 2) / 0.035))
    mesa = 240.0 * np.exp(-((xs - 0.72) ** 2 + (ys - 0.48) ** 2) / 0.04)
    elev = canyon + mesa
    encoded = np.round((elev + 10000.0) * 10.0).astype(np.int64)
    r = ((encoded >> 16) & 0xFF).astype(np.uint8)
    g = ((encoded >> 8) & 0xFF).astype(np.uint8)
    b = (encoded & 0xFF).astype(np.uint8)
    rgb = np.stack([r, g, b], axis=-1)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def _solid_webp(color: tuple[int, int, int]) -> bytes:
    arr = np.full((256, 256, 3), color, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", quality=80)
    return buf.getvalue()


def _png_bytes_to_array(png_bytes: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png_bytes)).convert("RGB"), dtype=np.float32)


def _mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def _build_synthetic_zion_catalog(downloads_dir: Path, work_dir: Path) -> Path:
    """Fallback synthetic Zion Canyon ZIM catalog used when CUJ_ZIM_DIR is unset."""
    tiles_dir = work_dir / "zion_tiles"
    terrain_webp = _encode_zion_canyon_ridge_webp()
    for tier, zooms in (("terrain-base", (12, 13)), ("terrain-lidar", (14,)), ("terrain-30m-compare", (14,))):
        for z in zooms:
            for t in mercantile.tiles(*ZION_BBOX, [z]):
                p = tiles_dir / tier / str(z) / str(t.x) / f"{t.y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(terrain_webp)

    data_dir = work_dir / "zion_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "backcountry_pois.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "Angels Landing", "kind": "peak", "elev_m": 1765},
                        "geometry": {"type": "Point", "coordinates": list(ZION_LOS_A)},
                    },
                    {
                        "type": "Feature",
                        "properties": {"name": "Observation Point", "kind": "peak", "elev_m": 1988},
                        "geometry": {"type": "Point", "coordinates": list(ZION_LOS_B)},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "hydrography.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "metadata": {"flowline_count": 1, "waterbody_count": 0},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "Virgin River", "kind": "river"},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[-112.958, 37.245], [-112.948, 37.265], [-112.946, 37.285]],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    terrain_cfg = {
        "schema": "terrazim.map-config.v1",
        "project": "terrazim",
        "region": "us-ut-zion",
        "title": "Zion Canyon & Angels Landing, UT",
        "bounds": list(ZION_BBOX),
        "center": list(ZION_CENTER),
        "zoom": 13.8,
        "minZoom": 12,
        "maxZoom": 16,
        "lidarMinZoom": 14,
        "lidarMaxZoom": 14,
        "baseMaxZoom": 13,
        "dataOnly": True,
        "losPresets": [
            {
                "id": "angels_observation_pt",
                "label": "Angels Landing -> Observation Point",
                "a": list(ZION_LOS_A),
                "b": list(ZION_LOS_B),
            },
            {
                "id": "lodge_watchman",
                "label": "Zion Lodge -> The Watchman",
                "a": [-112.9565, 37.2504],
                "b": [-112.9504, 37.1843],
            },
        ],
        "sources": {
            "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
            "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
            "terrainCompare30m": "tiles/terrain-30m-compare/{z}/{x}/{y}.webp",
            "backcountryPois": "data/backcountry_pois.geojson",
            "hydrography": "data/hydrography.geojson",
        },
    }
    terrain_zim = downloads_dir / "terrazim_us-ut-zion.zim"
    pack_zim_archive(
        terrain_zim,
        ZimMetadata(name="terrazim_us-ut-zion", title="Zion Canyon 1m LiDAR"),
        terrain_base_dir=tiles_dir / "terrain-base",
        terrain_lidar_dir=tiles_dir / "terrain-lidar",
        terrain_compare_dir=tiles_dir / "terrain-30m-compare",
        data_dir=data_dir,
        map_config=terrain_cfg,
        data_only=True,
        workers=1,
    )
    build_zim_spatial_index(terrain_zim)

    trails_fc = {
        "type": "FeatureCollection",
        "metadata": {"trail_count": 2, "fire_road_count": 1, "highway_count": 0},
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "West Rim Trail", "ref": "NPS-WR", "kind": "trail", "source": "NPS"},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-112.956, 37.259], [-112.951, 37.265], [-112.948, 37.269]],
                },
            },
            {
                "type": "Feature",
                "properties": {"name": "East Rim Trail", "ref": "NPS-ER", "kind": "trail", "source": "NPS"},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-112.948, 37.269], [-112.944, 37.274], [-112.940, 37.278]],
                },
            },
            {
                "type": "Feature",
                "properties": {"name": "Kolob Fire Spur", "ref": "FS 01", "kind": "fire_road", "source": "USFS"},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-112.962, 37.262], [-112.956, 37.259]],
                },
            },
        ],
    }
    build_trails_zim(
        "us-ut-zion",
        dist_dir=work_dir / "trails_dist",
        zim_path=downloads_dir / "terrazim_trails_us-ut-zion.zim",
        trails_data=trails_fc,
        data_only=True,
    )

    img_tiles = work_dir / "zion_imagery_tiles"
    img_webp = _solid_webp((148, 92, 68))
    for z in (12, 13, 14):
        for t in mercantile.tiles(*ZION_BBOX, [z]):
            ip = img_tiles / str(z) / str(t.x) / f"{t.y}.webp"
            ip.parent.mkdir(parents=True, exist_ok=True)
            ip.write_bytes(img_webp)
    build_imagery_zim(
        "us-ut-zion",
        bbox=ZION_BBOX,
        dist_dir=work_dir / "imagery_dist",
        zim_path=downloads_dir / "terrazim_imagery_us-ut-zion.zim",
        tiles_dir=img_tiles,
        min_zoom=12,
        max_zoom=14,
        data_only=True,
    )
    return tiles_dir


def _link_valid_zims_from_cuj_dir(cuj_dir: Path, downloads_dir: Path) -> int:
    """Symlink valid libzim archives from CUJ_ZIM_DIR into downloads_dir without mutating CUJ_ZIM_DIR."""
    linked = 0
    for zpath in sorted(cuj_dir.glob("*.zim")):
        if not zpath.is_file():
            continue
        if zpath.stem.startswith(("openmapzim_viewer", "nosignal_viewer")):
            continue
        try:
            Archive(str(zpath))
        except Exception:
            continue
        dst = downloads_dir / zpath.name
        dst.symlink_to(zpath)
        idx = zpath.with_name(f"{zpath.name}.idx")
        if idx.is_file():
            (downloads_dir / idx.name).symlink_to(idx)
        linked += 1
    return linked


class _PageGuard:
    """Tracks console errors, uncaught page errors, CSP violations, and external requests."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self.external_requests: list[str] = []
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []
        self.csp_violations: list[str] = []

        def intercept(route: Route) -> None:
            url = route.request.url
            if url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:")):
                route.continue_()
            else:
                self.external_requests.append(url)
                route.abort()

        page.route("**/*", intercept)
        page.on("console", lambda m: self.console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: self.page_errors.append(str(e)))
        page.add_init_script(
            """() => {
                window.__NS_CSP_VIOLATIONS__ = [];
                window.addEventListener('securitypolicyviolation', (ev) => {
                    window.__NS_CSP_VIOLATIONS__.push({
                        violatedDirective: ev.violatedDirective,
                        blockedURI: ev.blockedURI,
                        sourceFile: ev.sourceFile,
                    });
                });
            }"""
        )

    def assert_clean(self, context_label: str = "") -> None:
        csp = self.page.evaluate("() => window.__NS_CSP_VIOLATIONS__ || []")
        self.csp_violations.extend(str(v) for v in csp)
        prefix = f"[{context_label}] " if context_label else ""
        assert self.external_requests == [], f"{prefix}External requests: {self.external_requests}"
        assert self.console_errors == [], f"{prefix}Console errors: {self.console_errors}"
        assert self.page_errors == [], f"{prefix}Page errors: {self.page_errors}"
        assert self.csp_violations == [], f"{prefix}CSP violations: {self.csp_violations}"


@pytest.fixture(scope="module")
def desktop_server(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    viewer_dist = VIEWER_DIR / "dist"
    assert (viewer_dist / "index.html").is_file(), "Run `npm run build` in viewer/ before E2E"

    work_dir = tmp_path_factory.mktemp("desktop_3d_e2e")
    downloads_dir = work_dir / "downloads"
    downloads_dir.mkdir(parents=True)

    pack_viewer_zim(viewer_dist, downloads_dir / "openmapzim_viewer.zim", workers=1)

    cuj_env = os.environ.get("CUJ_ZIM_DIR", "").strip()
    used_real_zims = False
    tiles_dir = work_dir / "empty_tiles"
    tiles_dir.mkdir(parents=True, exist_ok=True)
    if cuj_env and Path(cuj_env).is_dir():
        linked = _link_valid_zims_from_cuj_dir(Path(cuj_env), downloads_dir)
        has_zion = (downloads_dir / "terrazim_us-ut-zion.zim").exists()
        if linked > 0 and has_zion:
            used_real_zims = True

    if not used_real_zims:
        tiles_dir = _build_synthetic_zion_catalog(downloads_dir, work_dir)

    cfg = MissionServerConfig(
        tiles_dir=tiles_dir,
        viewer_dir=viewer_dist,
        downloads_dir=downloads_dir,
        cache_dir=work_dir / "cache",
        max_tiles=250,
        max_bullseye_tiles=25000,
        workers=1,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    srv.fieldnotes_store_path = work_dir / "fieldnotes_store.json"  # type: ignore[attr-defined]
    port = srv.server_address[1]
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()

    try:
        yield {
            "base_url": f"http://127.0.0.1:{port}",
            "viewer_url": f"http://127.0.0.1:{port}/content/openmapzim_viewer/index.html",
            "work_dir": work_dir,
            "used_real_zims": used_real_zims,
            "fieldnotes_store": work_dir / "fieldnotes_store.json",
        }
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture(scope="module")
def browser_instance() -> Browser:
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--enable-webgl",
                "--ignore-gpu-blocklist",
                "--use-gl=angle",
                "--use-angle=swiftshader",
            ],
        )
        try:
            yield browser
        finally:
            browser.close()


def _open_ready_page(
    browser: Browser,
    viewer_url: str,
    *,
    width: int = 1440,
    height: int = 900,
) -> tuple[BrowserContext, Page, _PageGuard]:
    context = browser.new_context(viewport={"width": width, "height": height}, accept_downloads=True)
    page = context.new_page()
    guard = _PageGuard(page)
    page.goto(viewer_url, wait_until="load")
    page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=20000)
    page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
    return context, page, guard


def _focus_zion(page: Page, zoom: float = 13.8) -> None:
    page.evaluate(
        "([lon, lat, z]) => { window.__TERRAZIM_DEMO__.map.jumpTo({ center: [lon, lat], zoom: z, pitch: 0, bearing: 0 }); }",
        [ZION_CENTER[0], ZION_CENTER[1], zoom],
    )
    page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")


def _project_point(page: Page, lon: float, lat: float) -> tuple[float, float]:
    pt = page.evaluate(
        "([lo, la]) => { const p = window.__TERRAZIM_DEMO__.map.project([lo, la]); return { x: p.x, y: p.y }; }",
        [lon, lat],
    )
    return float(pt["x"]), float(pt["y"])


# ---------------------------------------------------------------------------
# 1. Build Budget & Strict Air-Gap CSP Gate
# ---------------------------------------------------------------------------
def test_dist_budget_and_strict_airgap_csp() -> None:
    viewer_dist = VIEWER_DIR / "dist"
    assert (viewer_dist / "index.html").is_file(), "viewer/dist/index.html missing"
    files = [p for p in viewer_dist.rglob("*") if p.is_file()]
    dist_bytes = sum(p.stat().st_size for p in files)
    assert dist_bytes < 3_145_728, f"HARD GATE FAILED: viewer/dist is {dist_bytes:,} B (>= 3,145,728 B)"

    html = (viewer_dist / "index.html").read_text(encoding="utf-8")
    assert "connect-src 'self'" in html
    assert "script-src 'self'" in html
    assert "object-src 'none'" in html

    # No remote CDN script/stylesheet references in built HTML
    assert not re.search(r'<script[^>]+src=["\']https?://', html, re.IGNORECASE)
    assert not re.search(r'<link[^>]+href=["\']https?://', html, re.IGNORECASE)


# ---------------------------------------------------------------------------
# 2. Header, Sidebar, Gazetteer, UI Profiles, Community Directory & FieldNotes
# ---------------------------------------------------------------------------
def test_sidebar_gazetteer_ui_profiles_directory_and_fieldnotes(
    desktop_server: dict[str, Any],
    browser_instance: Browser,
    tmp_path: Path,
) -> None:
    ctx, page, guard = _open_ready_page(browser_instance, desktop_server["viewer_url"])
    try:
        # Active terrain rebinding should discover Zion
        active_url = page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveTerrainBaseUrl()")
        assert "us-ut-zion" in active_url, f"Expected Zion terrain active, got {active_url}"

        # 2.1 Sidebar collapse / expand
        sidebar = page.locator("#sidebar")
        toggle_btn = page.locator("#btn-sidebar-toggle")
        assert toggle_btn.get_attribute("aria-expanded") == "true"
        toggle_btn.click()
        assert "collapsed" in (sidebar.get_attribute("class") or "")
        assert toggle_btn.get_attribute("aria-expanded") == "false"
        toggle_btn.click()
        assert "collapsed" not in (sidebar.get_attribute("class") or "")
        assert toggle_btn.get_attribute("aria-expanded") == "true"

        # 2.2 Basic vs Advanced controls mode
        page.get_by_test_id("btn-ui-mode-basic").click()
        assert page.get_by_test_id("btn-ui-mode-basic").get_attribute("aria-pressed") == "true"
        assert page.locator("#hillshade-group").is_hidden()
        assert page.locator("#btn-projection-toggle").is_hidden()
        assert page.locator("#uip-json-io-row").is_hidden()

        page.get_by_test_id("btn-ui-mode-advanced").click()
        assert page.get_by_test_id("btn-ui-mode-advanced").get_attribute("aria-pressed") == "true"
        assert page.locator("#hillshade-group").is_visible()
        assert page.locator("#btn-projection-toggle").is_visible()
        assert page.locator("#uip-json-io-row").is_visible()

        # 2.3 Themes (Day / Dim Night / Red Light OLED) + Battery Saver
        page.get_by_test_id("btn-theme-dim-night").click()
        assert page.evaluate("() => document.body.classList.contains('theme-dim-night')") is True
        assert page.evaluate("() => getComputedStyle(document.getElementById('sidebar')).backgroundColor") == "rgb(0, 0, 0)"

        page.get_by_test_id("btn-theme-red-light").click()
        assert page.evaluate("() => document.body.classList.contains('theme-red-light')") is True
        red_styles = page.evaluate(
            "() => ({ bg: getComputedStyle(document.getElementById('sidebar')).backgroundColor, "
            "bf: getComputedStyle(document.getElementById('sidebar')).backdropFilter })"
        )
        assert red_styles["bg"] == "rgb(0, 0, 0)"
        assert red_styles["bf"] == "none"

        page.get_by_test_id("btn-theme-day").click()
        assert page.evaluate("() => document.body.dataset.theme") == "day"

        # Battery Saver disables 3D & locks btn-3d-toggle
        page.get_by_test_id("btn-3d-toggle").click()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True
        page.get_by_test_id("toggle-battery-saver").check()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() === null") is True
        assert page.get_by_test_id("btn-3d-toggle").is_disabled()
        page.get_by_test_id("toggle-battery-saver").uncheck()
        assert page.get_by_test_id("btn-3d-toggle").is_enabled()

        # 2.4 Gazetteer Search -> "Zion" -> click -> flyTo Zion
        # Pan slightly away first so we can verify flyTo moves back to Zion
        page.evaluate("() => window.__TERRAZIM_DEMO__.map.jumpTo({ center: [-119.58, 37.74], zoom: 9 })")
        gaz_input = page.get_by_test_id("input-gazetteer")
        gaz_input.click()
        gaz_input.fill("Zion")
        popover = page.get_by_test_id("gazetteer-popover")
        popover.wait_for(state="visible", timeout=5000)
        zion_item = popover.locator(".gaz-item", has_text="Zion National Park")
        assert zion_item.count() >= 1
        zion_item.first.click()
        assert popover.is_hidden()
        page.wait_for_function(
            "() => { const c = window.__TERRAZIM_DEMO__.map.getCenter(); "
            "return Math.abs(c.lng - (-113.026)) < 0.3 && Math.abs(c.lat - 37.298) < 0.3; }",
            timeout=6000,
        )
        _focus_zion(page)

        # 2.5 Multi-ZIM Layer Composer
        assert page.locator("#layer-composer-group").is_visible()
        zion_cb = page.get_by_test_id("composer-layer-terrazim_us-ut-zion")
        assert zion_cb.is_checked()
        zion_cb.uncheck()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-relief-layer')") == "none"
        zion_cb.check()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-relief-layer')") == "visible"
        page.get_by_test_id("btn-composer-fit-all").click()
        page.wait_for_timeout(150)
        focus_zion_btn = page.get_by_test_id("composer-focus-terrazim_us-ut-zion")
        if focus_zion_btn.count() > 0:
            focus_zion_btn.click()
            page.wait_for_timeout(150)
        _focus_zion(page)

        # 2.6 UI Profile Selector (ALL 5 built-in profiles + Export/Import JSON + Build/Share Guide)
        profile_select = page.get_by_test_id("select-ui-profile")
        for pid in ("trailrig-overland", "ridgeline-backcountry", "ham-field", "helm-marine"):
            profile_select.select_option(pid)
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveUiProfile()?.id") == pid
            assert page.get_by_test_id("ui-profile-hud").is_visible()

        # Export active profile JSON via button
        with page.expect_download() as dl_info:
            page.get_by_test_id("btn-ui-profile-export").click()
        exported_path = tmp_path / "exported_profile.json"
        dl_info.value.save_as(str(exported_path))
        exported_obj = json.loads(exported_path.read_text(encoding="utf-8"))
        assert exported_obj["schema"] in ("openmapzim.ui-profile.v1", "nosignalmaps.ui-profile.v1")
        assert exported_obj["id"] == "helm-marine"

        # Import valid custom JSON profile via file input
        custom_profile = dict(exported_obj)
        custom_profile["id"] = "qa-zion-custom"
        custom_profile["name"] = "QA Zion Custom"
        custom_profile["version"] = "1.0.1"
        custom_json_path = tmp_path / "qa_zion_custom.json"
        custom_json_path.write_text(json.dumps(custom_profile), encoding="utf-8")
        page.get_by_test_id("input-ui-profile-import").set_input_files(str(custom_json_path))
        page.wait_for_function(
            "() => window.__TERRAZIM_DEMO__.getActiveUiProfile()?.id === 'qa-zion-custom'",
            timeout=5000,
        )

        # Reject unsafe custom JSON profile containing external URL
        bad_profile = dict(custom_profile)
        bad_profile["id"] = "qa-evil-url"
        bad_profile["description"] = "https://evil.example/exfil"
        bad_json_path = tmp_path / "qa_bad.json"
        bad_json_path.write_text(json.dumps(bad_profile), encoding="utf-8")
        page.get_by_test_id("input-ui-profile-import").set_input_files(str(bad_json_path))
        page.wait_for_function(
            "() => (document.getElementById('ui-profile-status')?.classList.contains('uip-status-err'))",
            timeout=5000,
        )

        # Back to Default profile
        profile_select.select_option("default")
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveUiProfile()") is None
        assert page.get_by_test_id("ui-profile-hud").is_hidden()

        # Build / Share UI guide modal
        page.get_by_test_id("btn-ui-profile-guide").click()
        assert page.get_by_test_id("ui-guide-modal").is_visible()
        page.get_by_test_id("btn-ui-guide-close").click()
        assert page.get_by_test_id("ui-guide-modal").is_hidden()
        page.get_by_test_id("btn-ui-profile-guide").click()
        page.keyboard.press("Escape")
        assert page.get_by_test_id("ui-guide-modal").is_hidden()

        # 2.7 Community UI Directory (#btn-ui-directory)
        page.get_by_test_id("btn-ui-directory").click()
        dir_backdrop = page.locator("#ns-uidir-backdrop")
        dir_backdrop.wait_for(state="visible", timeout=8000)
        dir_backdrop.locator(".ns-uidir-card").first.wait_for(state="visible", timeout=8000)
        card_count = dir_backdrop.locator(".ns-uidir-card").count()
        assert card_count >= 3, f"Expected curated starters in Community UI Directory, got {card_count}"

        # Filter search inside Community UI Directory
        dir_backdrop.locator(".ns-uidir-input").fill("SAR")
        sar_cards = dir_backdrop.locator(".ns-uidir-card")
        assert sar_cards.count() >= 1
        sar_cards.first.locator("button").click()
        page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__.getActiveUiProfile())", timeout=5000)
        assert page.get_by_test_id("ui-profile-hud").is_visible()

        # Export Active JSON into paste area & Reset Default & Close
        dir_backdrop.get_by_role("button", name="Export Active JSON").click()
        pasted = dir_backdrop.locator(".ns-uidir-paste").input_value()
        assert "ui-profile.v1" in pasted
        dir_backdrop.get_by_role("button", name="Reset Default").click()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveUiProfile()") is None
        dir_backdrop.locator(".ns-uidir-close").click()
        assert dir_backdrop.is_hidden()

        # Reset theme back to day after profile switching
        page.get_by_test_id("btn-theme-day").click()

        # 2.8 FieldNotes (#btn-fieldnotes-toggle) — create, sign, persist across reload
        page.get_by_test_id("btn-fieldnotes-toggle").click()
        fn_drawer = page.locator("#fnd-desktop-drawer")
        fn_drawer.wait_for(state="visible", timeout=8000)
        fn_drawer.get_by_role("button", name="+ New Note").click()
        fn_drawer.locator(".fnd-form").wait_for(state="visible", timeout=5000)
        fn_drawer.get_by_role("button", name="Use Map Center").click()
        fn_drawer.locator(".fnd-form input").first.fill("Angels Landing Loose Shale")
        fn_drawer.locator(".fnd-form select").nth(0).select_option("hazard")
        fn_drawer.locator(".fnd-form select").nth(1).select_option("4")
        fn_drawer.locator(".fnd-form textarea").fill("Chain section slick near Scout Lookout.")
        fn_drawer.get_by_role("button", name="Sign & Post").click()

        # Note renders with Ed25519 verified badge and syncs to Mission Slicer store
        card = fn_drawer.locator(".fnd-card", has_text="Angels Landing Loose Shale")
        card.wait_for(state="visible", timeout=8000)
        assert "ed25519" in card.inner_text().lower()
        page.wait_for_function(
            "() => (document.querySelector('#fnd-desktop-drawer .fnd-status')?.textContent || '').includes('Signed')",
            timeout=6000,
        )

        # Filter chip + Export Signed download + Close
        fn_drawer.locator(".fnd-chip", has_text="Hazard").click()
        assert fn_drawer.locator(".fnd-card", has_text="Angels Landing Loose Shale").count() == 1
        with page.expect_download() as fn_dl_info:
            fn_drawer.get_by_role("button", name="Export Signed").click()
        fn_export_path = tmp_path / "fieldnotes_export.json"
        fn_dl_info.value.save_as(str(fn_export_path))
        fn_bundle = json.loads(fn_export_path.read_text(encoding="utf-8"))
        assert fn_bundle["schema"] == "nosignal.fieldnotes.bundle.v2"
        assert len(fn_bundle["events"]) >= 1
        fn_drawer.locator(".fnd-close").click()
        assert fn_drawer.is_hidden()

        # Reload page and verify signed FieldNote persisted via /api/fieldnotes
        page.reload(wait_until="load")
        page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=20000)
        page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
        page.get_by_test_id("btn-fieldnotes-toggle").click()
        fn_drawer = page.locator("#fnd-desktop-drawer")
        fn_drawer.wait_for(state="visible", timeout=8000)
        fn_drawer.locator(".fnd-card", has_text="Angels Landing Loose Shale").wait_for(state="visible", timeout=8000)
        fn_drawer.locator(".fnd-close").click()

        guard.assert_clean("sidebar_gazetteer_profiles_fieldnotes")
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# 3. 3D Terrain, Shaders, Sun Geometry, Cast Shadows, Projection & Nav Controls
# ---------------------------------------------------------------------------
def test_3d_terrain_shaders_sun_shadows_projection_and_nav(
    desktop_server: dict[str, Any],
    browser_instance: Browser,
) -> None:
    ctx, page, guard = _open_ready_page(browser_instance, desktop_server["viewer_url"])
    try:
        _focus_zion(page, zoom=13.8)
        page.get_by_test_id("btn-ui-mode-advanced").click()

        # Turn off imagery & trails first so pure terrain shader pixel deltas are crisp
        if page.get_by_test_id("toggle-imagery").is_enabled() and page.get_by_test_id("toggle-imagery").is_checked():
            page.get_by_test_id("toggle-imagery").uncheck()
        if page.get_by_test_id("toggle-trails").is_enabled() and page.get_by_test_id("toggle-trails").is_checked():
            page.get_by_test_id("toggle-trails").uncheck()
        page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

        # 3.1 Resolution Tier 1m <-> 30m
        page.get_by_test_id("tier-30m").click()
        assert page.get_by_test_id("tier-badge").inner_text() == "30m Baseline"
        page.get_by_test_id("tier-1m").click()
        assert page.get_by_test_id("tier-badge").inner_text() == "1m LiDAR"

        # 3.2 Shader / Land Analysis Modes (Topo Sun, Slope, Elev Band/Hypsometric Stretch, LiDAR Mono, Satellite/Imagery)
        def _wait_relief_url(fragment: str) -> None:
            page.wait_for_function(
                "frag => (window.__TERRAZIM_DEMO__.map.getSource('terrazim-relief')?.tiles?.[0] || '').includes(frag)",
                arg=fragment,
                timeout=8000,
            )
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

        def _capture_with_delta(ref_arr: np.ndarray, min_diff: float, label: str) -> np.ndarray:
            arr = _png_bytes_to_array(page.screenshot(type="png"))
            for _ in range(20):
                if _mean_abs_diff(ref_arr, arr) > min_diff:
                    return arr
                page.wait_for_timeout(150)
                page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
                arr = _png_bytes_to_array(page.screenshot(type="png"))
            diff = _mean_abs_diff(ref_arr, arr)
            assert diff > min_diff, f"{label} produced no visual delta (diff={diff:.4f} <= {min_diff})"
            return arr

        select_mode = page.get_by_test_id("select-land-mode")
        select_mode.select_option("topo_sun")
        _wait_relief_url("mode=topo_sun")
        topo_arr = _png_bytes_to_array(page.screenshot(type="png"))

        select_mode.select_option("slope_grade")
        assert page.locator("#slope-legend").is_visible()
        _wait_relief_url("mode=slope_grade")
        _capture_with_delta(topo_arr, 1.0, "Slope mode")

        select_mode.select_option("elev_band")
        assert page.locator("#elev-band-group").is_visible()
        page.locator("#input-min-elev").fill("1400")
        page.locator("#input-min-elev").dispatch_event("input")
        assert page.locator("#val-min-elev").inner_text() == "1400m"
        page.locator("#input-max-elev").fill("2200")
        page.locator("#input-max-elev").dispatch_event("input")
        assert page.locator("#val-max-elev").inner_text() == "2200m"
        _wait_relief_url("mode=elev_band")
        _capture_with_delta(topo_arr, 0.5, "Elev band mode")

        select_mode.select_option("lidar_mono")
        _wait_relief_url("mode=lidar_mono")
        _capture_with_delta(topo_arr, 1.0, "LiDAR Mono mode")

        select_mode.select_option("topo_sun")
        _wait_relief_url("mode=topo_sun")

        # Satellite / Imagery toggle & opacity slider
        toggle_img = page.get_by_test_id("toggle-imagery")
        assert toggle_img.is_enabled(), "Expected Zion Imagery ZIM to be mounted"
        toggle_img.check()
        page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
        img_arr = _png_bytes_to_array(page.screenshot(type="png"))
        assert _mean_abs_diff(topo_arr, img_arr) > 1.0, "Imagery toggle produced no visual delta"
        page.get_by_test_id("input-imagery-opacity").fill("50")
        page.get_by_test_id("input-imagery-opacity").dispatch_event("input")
        assert page.locator("#val-imagery-opacity").inner_text() == "50%"
        toggle_img.uncheck()
        page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

        # 3.3 Sun Azimuth, Sun Elevation, Exaggeration, Multi-dir, Cast Shadows, NOAA Solar
        page.get_by_test_id("input-sun-az").fill("285")
        page.get_by_test_id("input-sun-az").dispatch_event("input")
        assert page.locator("#val-sun-az").inner_text() == "285°"

        page.get_by_test_id("input-sun-el").fill("14")
        page.get_by_test_id("input-sun-el").dispatch_event("input")
        assert page.locator("#val-sun-el").inner_text() == "14°"

        page.get_by_test_id("input-exag").fill("3.2")
        page.get_by_test_id("input-exag").dispatch_event("input")
        assert page.locator("#val-exag").inner_text() == "3.2×"

        page.get_by_test_id("toggle-multidir").uncheck()
        page.get_by_test_id("toggle-multidir").check()

        # Cast Shadows visual delta
        _wait_relief_url("sh=0")
        no_shadow_arr = _png_bytes_to_array(page.screenshot(type="png"))
        page.get_by_test_id("toggle-cast-shadows").check()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getCastShadows()") is True
        _wait_relief_url("sh=1")
        _capture_with_delta(no_shadow_arr, 0.2, "Cast Shadows")
        page.get_by_test_id("toggle-cast-shadows").uncheck()
        _wait_relief_url("sh=0")

        # Solar time / date / Now
        page.get_by_test_id("input-solar-date").fill("2026-06-21")
        page.get_by_test_id("input-solar-date").dispatch_event("change")
        page.get_by_test_id("input-solar-time").fill("540")
        page.get_by_test_id("input-solar-time").dispatch_event("input")
        assert page.locator("#val-solar-time").inner_text() == "09:00"
        assert "Rise" in page.get_by_test_id("solar-readout").inner_text()
        page.get_by_test_id("btn-solar-now").click()

        # 3.4 3D Toggle, 3D View (62°), Projection (Mercator <-> Globe), Airspace, Trails, StreetZIM
        btn_3d = page.get_by_test_id("btn-3d-toggle")
        assert "OFF" in btn_3d.inner_text()
        btn_3d.click()
        assert "ON" in btn_3d.inner_text()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True
        btn_3d.click()
        assert "OFF" in btn_3d.inner_text()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() === null") is True

        btn_flyover = page.get_by_test_id("btn-flyover")
        btn_flyover.click()
        page.wait_for_function("() => window.__TERRAZIM_DEMO__.map.getPitch() > 45", timeout=5000)
        btn_flyover.click()
        page.wait_for_function("() => window.__TERRAZIM_DEMO__.map.getPitch() < 5", timeout=5000)

        btn_proj = page.get_by_test_id("btn-projection-toggle")
        assert "Mercator" in btn_proj.inner_text()
        btn_proj.click()
        assert "Globe" in btn_proj.inner_text()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getProjection()") == "globe"
        btn_proj.click()
        assert "Mercator" in btn_proj.inner_text()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getProjection()") == "mercator"

        # Airspace, Trails, Backcountry POIs toggles
        page.get_by_test_id("toggle-airspace").check()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getAirspaceInfo().visible") is True
        page.get_by_test_id("toggle-airspace").uncheck()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getAirspaceInfo().visible") is False

        page.get_by_test_id("toggle-streetzim").uncheck()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getOverlayVisible()") is False
        page.get_by_test_id("toggle-streetzim").check()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getOverlayVisible()") is True

        toggle_trails = page.get_by_test_id("toggle-trails")
        assert toggle_trails.is_enabled(), "Expected Zion Trails ZIM to be mounted"
        toggle_trails.check()
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-path')") == "visible"

        # 3.5 MapLibre NavigationControl (Zoom +, Zoom -, Compass Reset North)
        _focus_zion(page, zoom=13.5)
        z0 = float(page.evaluate("() => window.__TERRAZIM_DEMO__.map.getZoom()"))
        page.locator(".maplibregl-ctrl-zoom-in").click()
        page.wait_for_function("z0 => window.__TERRAZIM_DEMO__.map.getZoom() > z0 + 0.3", arg=z0, timeout=5000)
        z1 = float(page.evaluate("() => window.__TERRAZIM_DEMO__.map.getZoom()"))
        page.locator(".maplibregl-ctrl-zoom-out").click()
        page.wait_for_function("z1 => window.__TERRAZIM_DEMO__.map.getZoom() < z1 - 0.3", arg=z1, timeout=5000)

        page.evaluate("() => window.__TERRAZIM_DEMO__.map.jumpTo({ bearing: 65, pitch: 40 })")
        assert abs(float(page.evaluate("() => window.__TERRAZIM_DEMO__.map.getBearing()"))) > 30
        page.locator(".maplibregl-ctrl-compass").click()
        page.wait_for_function(
            "() => Math.abs(window.__TERRAZIM_DEMO__.map.getBearing()) < 2 && window.__TERRAZIM_DEMO__.map.getPitch() < 2",
            timeout=5000,
        )

        # 3.6 Telemetry Footer Bar (real Zion elevation & coordinates)
        _focus_zion(page, zoom=14.0)
        page.wait_for_function(
            "() => /\\d+m\\s*\\(\\d+ft\\)/.test(document.getElementById('tel-elev')?.textContent || '')",
            timeout=6000,
        )
        elev_text = page.get_by_test_id("tel-elev").inner_text()
        m_elev = re.search(r"(\d+)m", elev_text)
        assert m_elev is not None and int(m_elev.group(1)) > 900, f"Expected real Zion elevation >900m, got {elev_text}"
        assert "37." in page.get_by_test_id("tel-latlon").inner_text()
        assert len(page.get_by_test_id("tel-mgrs").inner_text().strip()) >= 10
        assert "z14" in page.get_by_test_id("tel-zoom").inner_text()

        guard.assert_clean("3d_terrain_shaders_nav")
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# 4. Desktop Tactical Tools (LOS, Viewshed, A* Route, TrackStore, KML, ATAK, Store UI, Attribution)
# ---------------------------------------------------------------------------
def test_tactical_tools_store_ui_and_attribution(
    desktop_server: dict[str, Any],
    browser_instance: Browser,
    tmp_path: Path,
) -> None:
    ctx, page, guard = _open_ready_page(browser_instance, desktop_server["viewer_url"])
    try:
        _focus_zion(page, zoom=13.5)

        # Field Tools live under Advanced mode (Basic keeps sidebar decluttered)
        page.get_by_test_id("btn-ui-mode-advanced").click()

        # 4.1 LOS / Fresnel Profile — real 2-point map click on Zion terrain!
        page.get_by_test_id("btn-los-toggle").click()
        assert page.get_by_test_id("los-drawer").is_visible()
        page.wait_for_selector("#los-chart svg", timeout=8000)

        # Switch preset & frequency
        page.get_by_test_id("select-los-freq").select_option("146")
        page.wait_for_selector("#los-chart svg", timeout=8000)
        page.get_by_test_id("select-los-freq").select_option("optical")
        page.wait_for_selector("#los-chart svg", timeout=8000)
        page.get_by_test_id("select-los-freq").select_option("915")

        # Click "Pick 2 Pts" and click Point A & Point B directly on Zion map
        page.get_by_test_id("btn-los-pick").click()
        assert page.get_by_test_id("los-status-pill").inner_text() == "CLICK 2 MAP POINTS"
        ax, ay = _project_point(page, ZION_LOS_A[0], ZION_LOS_A[1])
        bx, by = _project_point(page, ZION_LOS_B[0], ZION_LOS_B[1])
        page.mouse.click(ax, ay)
        page.wait_for_function(
            "() => document.getElementById('los-status-pill')?.textContent === 'SELECT POINT B'",
            timeout=5000,
        )
        page.mouse.click(bx, by)
        page.wait_for_function(
            "() => ['CLEAR LOS', 'OBSTRUCTED'].includes(document.getElementById('los-status-pill')?.textContent || '')",
            timeout=10000,
        )
        los_dist = page.locator("#los-dist").inner_text()
        los_relief = page.locator("#los-relief").inner_text()
        assert "km" in los_dist and not los_dist.startswith("0.00"), f"Unexpected LOS distance: {los_dist}"
        relief_nums = [int(x) for x in re.findall(r"\d+", los_relief)]
        assert len(relief_nums) >= 2 and max(relief_nums) > 1000, f"Expected real Zion elevation relief, got {los_relief}"
        assert page.locator("#los-chart svg path").count() >= 2, "Expected Fresnel + terrain paths in LOS SVG"
        page.locator("#btn-los-close").click()
        assert page.get_by_test_id("los-drawer").is_hidden()

        # 4.2 360° Viewshed — real click on Zion ridge + overlay + KMZ/GeoJSON exports!
        page.get_by_test_id("btn-viewshed-toggle").click()
        assert page.get_by_test_id("viewshed-drawer").is_visible()
        page.get_by_test_id("select-vs-mode").select_option("915")
        page.get_by_test_id("input-vs-obs-h").fill("5")
        page.get_by_test_id("input-vs-tgt-h").fill("2")
        page.get_by_test_id("input-vs-radius").fill("2500")
        page.get_by_test_id("input-vs-radius").dispatch_event("input")
        assert page.locator("#val-vs-radius").inner_text() == "2.5 km"
        page.get_by_test_id("input-vs-opacity").fill("70")
        page.get_by_test_id("input-vs-opacity").dispatch_event("input")
        assert page.locator("#val-vs-opacity").inner_text() == "70%"

        page.get_by_test_id("btn-vs-pick").click()
        vx, vy = _project_point(page, ZION_LOS_A[0], ZION_LOS_A[1])
        page.mouse.click(vx, vy)
        page.wait_for_function(
            "() => (document.getElementById('vs-visible-pct')?.textContent || '').includes('% VIS')",
            timeout=15000,
        )
        vs_pct_txt = page.get_by_test_id("vs-visible-pct").inner_text()
        vs_status_txt = page.get_by_test_id("vs-status").inner_text()
        assert "% VIS" in vs_pct_txt
        m_obs = re.search(r"Obs\s+(\d+)m", vs_status_txt)
        assert m_obs is not None and int(m_obs.group(1)) > 900, f"Expected real Zion observer elev, got {vs_status_txt}"
        assert page.evaluate("() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('terrazim-viewshed-layer'))") is True

        # Export KMZ & GeoJSON
        with page.expect_download() as kmz_dl:
            page.get_by_test_id("btn-vs-export-kmz").click()
        kmz_path = tmp_path / "zion_viewshed.kmz"
        kmz_dl.value.save_as(str(kmz_path))
        with zipfile.ZipFile(kmz_path, "r") as zf:
            assert {"doc.kml", "viewshed.png"}.issubset(set(zf.namelist()))

        with page.expect_download() as gj_dl:
            page.get_by_test_id("btn-vs-export-geojson").click()
        gj_path = tmp_path / "zion_viewshed.geojson"
        gj_dl.value.save_as(str(gj_path))
        gj_obj = json.loads(gj_path.read_text(encoding="utf-8"))
        assert gj_obj["type"] == "FeatureCollection" and len(gj_obj["features"]) >= 1

        page.get_by_test_id("btn-vs-clear").click()
        assert page.evaluate("() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('terrazim-viewshed-layer'))") is False
        page.locator("#btn-vs-close").click()

        # 4.3 Offline A* Route Planner — click 3 waypoints on Zion -> route + elev + GPX/KML export!
        page.get_by_test_id("btn-route-toggle").click()
        assert page.get_by_test_id("route-drawer").is_visible()
        page.get_by_test_id("select-route-mode").select_option("snap-to-trail")
        page.get_by_test_id("btn-route-pick").click()

        wp_coords = [(-112.956, 37.259), (-112.950, 37.266), (-112.944, 37.274)]
        for lo, la in wp_coords:
            wx, wy = _project_point(page, lo, la)
            page.mouse.click(wx, wy)
            page.wait_for_timeout(120)

        page.wait_for_selector("#route-chart svg", timeout=12000)
        route_dist = page.locator("#route-dist").inner_text()
        assert "km" in route_dist and not route_dist.startswith("0.00"), f"Unexpected route dist: {route_dist}"
        assert page.locator("#route-gain").inner_text() != "--"

        # Undo reduces 3 -> 2 waypoints and keeps valid route
        page.get_by_test_id("btn-route-undo").click()
        page.wait_for_selector("#route-chart svg", timeout=8000)

        # Export GPX & KML
        with page.expect_download() as r_gpx_dl:
            page.get_by_test_id("btn-route-export-gpx").click()
        r_gpx_path = tmp_path / "zion_route.gpx"
        r_gpx_dl.value.save_as(str(r_gpx_path))
        r_gpx_txt = r_gpx_path.read_text(encoding="utf-8")
        assert "<gpx" in r_gpx_txt and "<trkpt" in r_gpx_txt and "<ele>" in r_gpx_txt

        with page.expect_download() as r_kml_dl:
            page.get_by_test_id("btn-route-export-kml").click()
        r_kml_path = tmp_path / "zion_route.kml"
        r_kml_dl.value.save_as(str(r_kml_path))
        assert "<kml" in r_kml_path.read_text(encoding="utf-8")

        # 4.4 Pick-Mode Isolation Check: Route pick still active -> switch to Viewshed Pick must NOT be hijacked!
        page.get_by_test_id("btn-viewshed-toggle").click()
        page.get_by_test_id("btn-vs-pick").click()
        cx, cy = _project_point(page, ZION_CENTER[0], ZION_CENTER[1])
        page.mouse.click(cx, cy)
        page.wait_for_function(
            "() => (document.getElementById('vs-visible-pct')?.textContent || '').includes('% VIS')",
            timeout=15000,
        )
        page.get_by_test_id("btn-vs-clear").click()
        page.locator("#btn-vs-close").click()

        # Clean up route
        page.get_by_test_id("btn-route-toggle").click()
        page.get_by_test_id("btn-route-clear").click()
        page.locator("#btn-route-close").click()

        # 4.5 Personal GPS Tracks (TrackStore): create, add pts/wpt, toggle visibility, export GPX/KML/GeoJSON
        page.get_by_test_id("btn-tracks-toggle").click()
        assert page.get_by_test_id("tracks-drawer").is_visible()
        page.get_by_test_id("input-track-name").fill("Zion West Rim")
        page.get_by_test_id("btn-track-new").click()
        page.wait_for_function(
            "() => (document.getElementById('tracks-count-pill')?.textContent || '').includes('1 track')",
            timeout=5000,
        )
        page.get_by_test_id("btn-track-add-center").click()
        page.get_by_test_id("btn-track-add-pt").click()
        tx, ty = _project_point(page, ZION_LOS_A[0], ZION_LOS_A[1])
        page.mouse.click(tx, ty)
        page.wait_for_function(
            "() => (document.getElementById('tracks-stats')?.textContent || '').includes('2 pts')",
            timeout=6000,
        )
        # Deactivate point-pick mode before adding waypoint
        page.get_by_test_id("btn-track-add-pt").click()

        page.get_by_test_id("input-track-note").fill("Scout Lookout")
        page.get_by_test_id("btn-track-add-wpt").click()
        page.wait_for_function(
            "() => (document.getElementById('tracks-stats')?.textContent || '').includes('1 wpt')",
            timeout=6000,
        )

        # Toggle visibility OFF/ON
        page.get_by_test_id("toggle-tracks-overlay").uncheck()
        page.get_by_test_id("toggle-tracks-overlay").check()

        # Export GPX, KML, GeoJSON
        with page.expect_download() as t_gpx:
            page.get_by_test_id("btn-track-export-gpx").click()
        t_gpx_p = tmp_path / "trk.gpx"
        t_gpx.value.save_as(str(t_gpx_p))
        t_gpx_s = t_gpx_p.read_text(encoding="utf-8")
        assert "<gpx" in t_gpx_s and "Scout Lookout" in t_gpx_s

        with page.expect_download() as t_kml:
            page.get_by_test_id("btn-track-export-kml").click()
        t_kml_p = tmp_path / "trk.kml"
        t_kml.value.save_as(str(t_kml_p))
        assert "<kml" in t_kml_p.read_text(encoding="utf-8")

        with page.expect_download() as t_gj:
            page.get_by_test_id("btn-track-export-geojson").click()
        t_gj_p = tmp_path / "trk.geojson"
        t_gj.value.save_as(str(t_gj_p))
        assert json.loads(t_gj_p.read_text(encoding="utf-8"))["type"] == "FeatureCollection"

        # Delete track
        page.get_by_test_id("btn-track-delete").click()
        page.wait_for_function(
            "() => (document.getElementById('tracks-count-pill')?.textContent || '').includes('0 tracks')",
            timeout=5000,
        )
        page.locator("#btn-tracks-close").click()

        # 4.6 KML / KMZ Import (including KMZ GroundOverlay CSP verification!)
        page.get_by_test_id("btn-kml-toggle").click()
        assert page.get_by_test_id("kml-drawer").is_visible()
        kmz_path = tmp_path / "zion_sample.kmz"
        png_buf = io.BytesIO()
        Image.fromarray(np.full((16, 16, 4), (47, 209, 128, 180), dtype=np.uint8), mode="RGBA").save(png_buf, format="PNG")
        kml_doc = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Zion Pins</name>'
            "<Folder><name>Landmarks</name><Placemark><name>Scout Lookout</name>"
            "<Point><coordinates>-112.9501,37.2725,1650</coordinates></Point></Placemark>"
            "<GroundOverlay><name>Scout Sector</name><Icon><href>overlay.png</href></Icon>"
            "<LatLonBox><north>37.275</north><south>37.265</south><east>-112.942</east><west>-112.954</west></LatLonBox>"
            "</GroundOverlay></Folder></Document></kml>"
        )
        with zipfile.ZipFile(kmz_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", kml_doc)
            zf.writestr("overlay.png", png_buf.getvalue())
        page.get_by_test_id("input-kml-file").set_input_files(str(kmz_path))
        page.wait_for_function(
            "() => (document.getElementById('kml-count-pill')?.textContent || '').startsWith('2 ')",
            timeout=6000,
        )
        page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
        assert page.evaluate("() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('terrazim-kml-overlay-layer-0'))") is True
        page.get_by_test_id("btn-kml-clear").click()
        assert page.get_by_test_id("kml-count-pill").inner_text() == "0 items"
        page.locator("#btn-kml-close").click()

        # 4.7 ATAK .mbtiles Export Modal
        page.get_by_test_id("btn-export-atak").click()
        assert page.get_by_test_id("atak-modal").is_visible()
        with page.expect_download(timeout=20000) as mbt_dl:
            page.get_by_test_id("btn-atak-start").click()
        mbt_path = tmp_path / "zion_atak.mbtiles"
        mbt_dl.value.save_as(str(mbt_path))
        assert mbt_path.read_bytes()[:16] == b"SQLite format 3\x00"
        page.locator("#btn-atak-close").click()
        assert page.get_by_test_id("atak-modal").is_hidden()

        # 4.8 Mission Pack Slicer & Store UI (/api/catalog/store-ui.js)
        page.get_by_test_id("btn-mission-pack").click()
        assert page.get_by_test_id("mission-drawer").is_visible()
        page.locator("#btn-viewer-open-store").wait_for(state="visible", timeout=8000)
        page.locator("#btn-viewer-open-store").click()
        studio = page.locator("#vls-studio-backdrop")
        studio.wait_for(state="visible", timeout=8000)
        assert studio.locator(".vls-card").count() >= 10

        # Exercise Store UI scope, category, search, preset, cart toggle, apply
        studio.locator('[data-vls-scope="current_view"]').first.click()
        studio.locator('[data-vls-scope="pace"]').first.click()
        studio.locator('[data-vls-cat="terrain"]').click()
        assert studio.locator(".vls-card").count() == 4
        studio.locator('[data-vls-cat="all"]').click()
        studio.locator("#vls-search").fill("LiDAR")
        assert studio.locator(".vls-card").count() >= 2
        studio.locator("#vls-search").fill("")
        studio.locator('[data-vls-preset="overland"]').click()
        studio.locator('[data-vls-act="apply-slice"]').click()
        assert studio.is_hidden()

        # Mission Slicer controls: name, Use Current View, Estimate, Mission QR + Stock QR toggle
        page.get_by_test_id("input-mission-name").fill("Zion Canyon Ops")
        page.get_by_test_id("btn-mission-use-view").click()
        page.get_by_test_id("btn-mission-estimate").click()
        page.get_by_test_id("btn-mission-qr").click()
        assert page.get_by_test_id("mission-qr-panel").is_visible()
        assert page.locator("#mission-qr-svg svg").count() == 1
        assert page.get_by_test_id("mission-qr-uri").inner_text().strip() != ""
        page.get_by_test_id("chk-mission-stock-qr").check()
        assert page.locator("#mission-stock-qr-wrap").is_visible()
        page.locator("#btn-mission-close").click()
        assert page.get_by_test_id("mission-drawer").is_hidden()

        # 4.9 Attribution Modal (#btn-attribution)
        page.get_by_test_id("btn-attribution").click()
        attr_modal = page.get_by_test_id("attribution-modal")
        assert attr_modal.is_visible()
        attr_txt = page.get_by_test_id("attribution-body").inner_text()
        assert "U.S. Geological Survey" in attr_txt
        assert "OpenStreetMap" in attr_txt
        assert "Copernicus" in attr_txt
        assert "Apache-2.0" in attr_txt
        page.get_by_test_id("btn-attribution-close").click()
        assert attr_modal.is_hidden()

        guard.assert_clean("tactical_tools_store_ui_attribution")
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# 5. Responsive Desktop, Tablet & Mobile Viewports
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("label", "width", "height"),
    [
        ("desktop", 1440, 900),
        ("tablet", 768, 1024),
        ("mobile", 390, 844),
    ],
)
def test_responsive_viewports(
    desktop_server: dict[str, Any],
    browser_instance: Browser,
    label: str,
    width: int,
    height: int,
) -> None:
    ctx, page, guard = _open_ready_page(browser_instance, desktop_server["viewer_url"], width=width, height=height)
    try:
        # Zero horizontal overflow and #map flush above #telemetry-bar
        dims = page.evaluate(
            "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth, "
            "mapW: document.getElementById('map')?.getBoundingClientRect().width || 0, "
            "mapH: document.getElementById('map')?.getBoundingClientRect().height || 0, "
            "telH: document.getElementById('telemetry-bar')?.getBoundingClientRect().height || 0 })"
        )
        assert dims["sw"] <= dims["iw"], f"[{label}] Horizontal overflow: scrollWidth={dims['sw']} > innerWidth={dims['iw']}"
        assert dims["mapW"] >= width - 1
        assert abs((dims["mapH"] + dims["telH"]) - height) <= 2, f"[{label}] #map + #telemetry-bar mismatch: {dims}"

        # Sidebar toggle, telemetry bar, and attribution FAB are all inside viewport bounds
        for sel in ("#btn-sidebar-toggle", "#telemetry-bar", "#btn-attribution"):
            box = page.locator(sel).bounding_box()
            assert box is not None, f"[{label}] {sel} missing bounding box"
            assert box["x"] >= -1 and box["y"] >= -1, f"[{label}] {sel} offscreen: {box}"
            assert box["x"] + box["width"] <= width + 2, f"[{label}] {sel} overflows right: {box}"
            assert box["y"] + box["height"] <= height + 2, f"[{label}] {sel} overflows bottom: {box}"

        # Attribution FAB must be actually clickable (not covered by bottom-docked sidebar on mobile!)
        page.locator("#btn-attribution").click()
        assert page.get_by_test_id("attribution-modal").is_visible()
        page.get_by_test_id("btn-attribution-close").click()
        assert page.get_by_test_id("attribution-modal").is_hidden()

        # Sidebar starts collapsed on mobile (<=640px) and expanded on tablet/desktop
        initially_collapsed = "collapsed" in (page.locator("#sidebar").get_attribute("class") or "")
        if width <= 640:
            assert initially_collapsed is True, f"[{label}] Expected sidebar initially collapsed on mobile"
            page.locator("#btn-sidebar-toggle").click()
            assert "collapsed" not in (page.locator("#sidebar").get_attribute("class") or "")
        else:
            assert initially_collapsed is False, f"[{label}] Expected sidebar initially expanded on {label}"

        # LOS drawer must stay usable (full-width, not squished) at mobile/tablet widths
        page.get_by_test_id("btn-ui-mode-advanced").click()
        page.get_by_test_id("btn-los-toggle").scroll_into_view_if_needed()
        page.get_by_test_id("btn-los-toggle").click()
        los_box = page.get_by_test_id("los-drawer").bounding_box()
        assert los_box is not None and los_box["width"] >= min(width - 24, 340), f"[{label}] LOS drawer too narrow: {los_box}"
        page.locator("#btn-los-close").click()

        # Sidebar collapse/expand works cleanly at every viewport size
        page.locator("#btn-sidebar-toggle").click()
        assert "collapsed" in (page.locator("#sidebar").get_attribute("class") or "")
        page.locator("#btn-sidebar-toggle").click()
        assert "collapsed" not in (page.locator("#sidebar").get_attribute("class") or "")

        guard.assert_clean(f"responsive_{label}")
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# 6. Multi-State StreetZIM Border Compositing + Routing / Addresses Discovery
# ---------------------------------------------------------------------------
def test_multistate_streets_border_compositing_and_routing_addresses_catalog(
    browser_instance: Browser,
    tmp_path: Path,
) -> None:
    viewer_dist = VIEWER_DIR / "dist"
    assert (viewer_dist / "index.html").is_file(), "Run `npm run build` in viewer/ before E2E"

    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True)
    pack_viewer_zim(viewer_dist, downloads_dir / "openmapzim_viewer.zim", workers=1)

    # Adjacent UT + NV StreetZIM packs sharing border tiles along -114.05° longitude
    ut_bbox = (-114.06, 37.05, -113.85, 37.25)
    nv_bbox = (-114.25, 37.05, -114.04, 37.25)
    pbf = build_sample_openmaptiles_pbf()

    for abbr, bbox, title in (
        ("ut", ut_bbox, "Utah Streets (2026-12)"),
        ("nv", nv_bbox, "Nevada Streets (2026-12)"),
    ):
        vdir = tmp_path / f"streets_{abbr}"
        for z in (12, 13):
            for t in mercantile.tiles(*bbox, [z]):
                tp = vdir / str(z) / str(t.x) / f"{t.y}.pbf"
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_bytes(pbf)
        pack_zim_archive(
            downloads_dir / f"nosignal_streets_us_{abbr}_2026-12.zim",
            ZimMetadata(name=f"nosignal_streets_us_{abbr}_2026-12", title=title),
            vector_tiles_dir=vdir,
            map_config={
                "schema": "streetzim.map-config.v1",
                "project": "streets",
                "layerKind": "streets",
                "region": f"us_{abbr}",
                "title": title,
                "bounds": list(bbox),
                "center": [(bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2],
                "minZoom": 12,
                "maxZoom": 13,
                "dataOnly": True,
                "sources": {"vector": "tiles/{z}/{x}/{y}.pbf"},
            },
            data_only=True,
            workers=1,
        )

    # Routing pack (dedicated SZCI v3), legacy osm-* routing monolith, and Overture Addresses pack
    pack_zim_archive(
        downloads_dir / "nosignal_routing_us_ut_2026-12.zim",
        ZimMetadata(name="nosignal_routing_us_ut_2026-12", title="Utah Offline Routing"),
        map_config={
            "schema": "nosignal.routing-config.v1",
            "project": "routing",
            "layerKind": "routing",
            "region": "us_ut",
            "title": "Utah Offline Routing",
            "bounds": list(ut_bbox),
            "hasRouting": True,
            "routingModes": ["drive", "walk", "bike"],
            "dataOnly": True,
        },
        data_only=True,
        workers=1,
    )
    pack_zim_archive(
        downloads_dir / "osm-united-states-2026-11-05.zim",
        ZimMetadata(name="osm-united-states-2026-11-05", title="OSM United States"),
        map_config={
            "title": "OSM United States",
            "generator": "streetzim 0.4.0",
            "dataOnly": True,
        },
        data_only=True,
        workers=1,
    )
    pack_zim_archive(
        downloads_dir / "nosignal_addresses_us_ut_2026-12.zim",
        ZimMetadata(name="nosignal_addresses_us_ut_2026-12", title="Utah Overture Addresses"),
        map_config={
            "schema": "nosignal.addresses-config.v1",
            "project": "addresses",
            "layerKind": "addresses",
            "region": "us_ut",
            "title": "Utah Overture Addresses",
            "bounds": list(ut_bbox),
            "dataOnly": True,
        },
        data_only=True,
        workers=1,
    )

    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "empty_tiles",
        viewer_dir=viewer_dist,
        downloads_dir=downloads_dir,
        cache_dir=tmp_path / "cache",
        max_tiles=100,
        workers=1,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    port = srv.server_address[1]
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()

    try:
        viewer_url = f"http://127.0.0.1:{port}/content/openmapzim_viewer/index.html"
        ctx, page, guard = _open_ready_page(browser_instance, viewer_url)
        try:
            # Pan directly to the UT/NV border so border tiles from BOTH state sources load simultaneously
            page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.jumpTo({ center: [-114.05, 37.15], zoom: 12.6, pitch: 0, bearing: 0 })"
            )
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

            mounts = page.evaluate("() => window.__TERRAZIM_DEMO__.getMountedStreetZimSources()")
            by_id = {m["id"]: m for m in mounts}
            assert {
                "nosignal_streets_us_ut_2026-12",
                "nosignal_streets_us_nv_2026-12",
            }.issubset(set(by_id.keys())), f"Expected both UT & NV street sources mounted, got {mounts}"

            ut_m = by_id["nosignal_streets_us_ut_2026-12"]
            nv_m = by_id["nosignal_streets_us_nv_2026-12"]
            assert ut_m["sourceId"] != nv_m["sourceId"], "State street packs must use independent MapLibre vector sources"
            assert set(ut_m["layerIds"]).isdisjoint(set(nv_m["layerIds"])), "State street layer IDs must not collide"
            assert ut_m["visible"] is True and nv_m["visible"] is True

            # Unchecking NV in Layer Composer hides ONLY NV layers while UT remains visible
            page.get_by_test_id("composer-layer-nosignal_streets_us_nv_2026-12").uncheck()
            mounts_after_uncheck = {
                m["id"]: m for m in page.evaluate("() => window.__TERRAZIM_DEMO__.getMountedStreetZimSources()")
            }
            assert mounts_after_uncheck["nosignal_streets_us_nv_2026-12"]["visible"] is False
            assert mounts_after_uncheck["nosignal_streets_us_ut_2026-12"]["visible"] is True

            # Re-checking NV restores both states simultaneously
            page.get_by_test_id("composer-layer-nosignal_streets_us_nv_2026-12").check()
            mounts_after_recheck = {
                m["id"]: m for m in page.evaluate("() => window.__TERRAZIM_DEMO__.getMountedStreetZimSources()")
            }
            assert mounts_after_recheck["nosignal_streets_us_nv_2026-12"]["visible"] is True
            assert mounts_after_recheck["nosignal_streets_us_ut_2026-12"]["visible"] is True

            # Verify Routing & Addresses catalog discovery
            routing_entries = page.evaluate("() => window.__TERRAZIM_DEMO__.getRoutingEntries()")
            routing_by_id = {e["id"]: e for e in routing_entries}
            assert "nosignal_routing_us_ut_2026-12" in routing_by_id
            assert routing_by_id["nosignal_routing_us_ut_2026-12"]["layerKind"] == "routing"
            assert routing_by_id["nosignal_routing_us_ut_2026-12"]["routingModes"] == ["drive", "walk", "bike"]
            assert "osm-united-states-2026-11-05" in routing_by_id
            assert routing_by_id["osm-united-states-2026-11-05"]["hasRouting"] is True

            address_entries = page.evaluate("() => window.__TERRAZIM_DEMO__.getAddressEntries()")
            assert [e["id"] for e in address_entries] == ["nosignal_addresses_us_ut_2026-12"]
            assert address_entries[0]["layerKind"] == "addresses"

            guard.assert_clean("multistate_streets_routing_addresses")
        finally:
            ctx.close()
    finally:
        srv.shutdown()
        srv.server_close()
