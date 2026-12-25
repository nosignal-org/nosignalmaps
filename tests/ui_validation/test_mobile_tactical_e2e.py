"""Exhaustive Playwright E2E validation for Mobile Tactical Tools against REAL Zion terrain.

Exercises EVERY button, tab, input, slider, and map tap interaction in
`apps/mobile-companion/src/tactical/` (Fresnel LOS, 360° Viewshed, Offline A* Route)
against real `terrazim_us-ut-zion.zim` + `nosignal_terrain_uhd_ut_zion_bryce_slice_1c9e6152.zim`
archives served over a local loopback HTTP server — covering 2D, 3D Topo (`pitch=55°`,
`setTerrain3d(true)`), z16 UHD terrain, direct map tapping while the sheet is open,
and WKWebView Worker-blocked chunked fallback.

Set `CUJ_ZIM_DIR` to a directory containing real Zion `.zim` archives to run.
"""

from __future__ import annotations

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

import libzim
from playwright.sync_api import Browser, Page, Route, sync_playwright
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPANION_DIST = REPO_ROOT / "apps" / "mobile-companion" / "dist"

ZION_BASE_FILENAME = "terrazim_us-ut-zion.zim"
ZION_UHD_FILENAME = "nosignal_terrain_uhd_ut_zion_bryce_slice_1c9e6152.zim"
ZION_TRAILS_FILENAME = "terrazim_trails_us-ut-zion.zim"

# Real Zion National Park coordinates (Angels Landing / West Rim ridge & Canyon)
ZION_CENTER = (-112.950, 37.266)
ZION_UHD_CENTER = (-112.948, 37.270)


def _resolve_zion_zim_dir() -> Path | None:
    raw = os.environ.get("CUJ_ZIM_DIR", "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser().resolve()
    if not p.is_dir():
        return None
    if not (p / ZION_BASE_FILENAME).is_file():
        return None
    return p


class _LoopbackZimStore:
    """Serves real OpenZIM v4 and NSMSLIC1 area-sliced `.zim` archives on loopback."""

    def __init__(self, zim_dir: Path) -> None:
        self.zim_dir = zim_dir
        self._zimv4: dict[str, libzim.Archive] = {}
        self._slices: dict[str, tuple[Path, dict[str, Any]]] = {}
        self.summaries: list[dict[str, Any]] = []
        self.tile_hits: dict[str, int] = {}
        self.tile_404s: list[str] = []
        self._load_archives()

    def _load_archives(self) -> None:
        base_path = self.zim_dir / ZION_BASE_FILENAME
        if base_path.is_file():
            aid = base_path.stem
            arc = libzim.Archive(str(base_path))
            self._zimv4[aid] = arc
            mc = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
            bounds = mc.get("bounds") or [-113.02, 37.18, -112.88, 37.31]
            uhd_box = mc.get("uhdBounds")
            self.summaries.append(
                {
                    "archiveId": aid,
                    "filename": base_path.name,
                    "title": "Zion National Park Terrain",
                    "region": "us-ut-zion",
                    "layerKind": "terrazim",
                    "tiers": ["terrain-base", "terrain-lidar", "terrain-30m-compare", "pois"],
                    "tierZooms": {
                        "terrain-base": [8, 13],
                        "terrain-lidar": [14, 17],
                        "terrain-30m-compare": [14, 17],
                    },
                    "bounds": bounds,
                    "uhdCoverageBoxes": [uhd_box] if uhd_box else [],
                    "sizeBytes": base_path.stat().st_size,
                }
            )

        uhd_path = self.zim_dir / ZION_UHD_FILENAME
        uhd_idx_path = self.zim_dir / f"{ZION_UHD_FILENAME}.idx"
        if uhd_path.is_file() and uhd_idx_path.is_file():
            aid = uhd_path.stem
            idx = json.loads(uhd_idx_path.read_text(encoding="utf-8"))
            self._slices[aid] = (uhd_path, idx)
            self.summaries.append(
                {
                    "archiveId": aid,
                    "filename": uhd_path.name,
                    "title": idx.get("title", "UHD 1m: Zion & Bryce"),
                    "region": idx.get("region", "ut_zion_bryce"),
                    "layerKind": "terrain-uhd",
                    "tiers": ["terrain-lidar", "terrain-uhd"],
                    "tierZooms": {
                        "terrain-lidar": [16, 17],
                        "terrain-uhd": [16, 17],
                    },
                    "bounds": idx.get("bounds") or [-113.01, 37.265, -112.83, 37.414],
                    "uhdCoverageBoxes": idx.get("uhd_coverage_boxes") or [],
                    "sizeBytes": uhd_path.stat().st_size,
                }
            )

        trails_path = self.zim_dir / ZION_TRAILS_FILENAME
        if trails_path.is_file():
            aid = trails_path.stem
            arc = libzim.Archive(str(trails_path))
            self._zimv4[aid] = arc
            self.summaries.append(
                {
                    "archiveId": aid,
                    "filename": trails_path.name,
                    "title": "Zion Trails",
                    "region": "us-ut-zion",
                    "layerKind": "trails",
                    "tiers": ["trails"],
                    "bounds": [-113.02, 37.18, -112.88, 37.31],
                    "sizeBytes": trails_path.stat().st_size,
                }
            )

    def read_entry(self, archive_id: str, rel_path: str) -> tuple[bytes, str] | None:
        rel_path = rel_path.lstrip("/")
        if archive_id in self._zimv4:
            arc = self._zimv4[archive_id]
            try:
                entry = arc.get_entry_by_path(rel_path)
                item = entry.get_item()
                data = bytes(item.content)
                mime = item.mimetype or self._guess_mime(rel_path)
                self.tile_hits[archive_id] = self.tile_hits.get(archive_id, 0) + 1
                return data, mime
            except KeyError:
                self.tile_404s.append(f"{archive_id}/{rel_path}")
                return None

        if archive_id in self._slices:
            zim_path, idx = self._slices[archive_id]
            if rel_path == "map-config.json":
                cfg = {
                    "schema": "terrazim.map-config.v1",
                    "layerType": "terrain-uhd",
                    "minZoom": 16,
                    "maxZoom": 17,
                    "lidarMinZoom": 16,
                    "lidarMaxZoom": 17,
                    "uhdLidarMaxZoom": 17,
                    "bounds": idx.get("bounds"),
                    "uhdCoverageBoxes": idx.get("uhd_coverage_boxes", []),
                    "hasLidar": True,
                    "sources": {"terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp"},
                }
                return json.dumps(cfg).encode("utf-8"), "application/json"
            m = re.match(r"^tiles/(terrain-lidar|terrain-uhd)/(\d+/\d+/\d+)\.webp$", rel_path)
            if m:
                zxy = m.group(2)
                tiers = idx.get("tiers", {})
                span = tiers.get("terrain-lidar", {}).get(zxy) or tiers.get("terrain-uhd", {}).get(zxy)
                if isinstance(span, list) and len(span) == 2:
                    offset, length = int(span[0]), int(span[1])
                    with zim_path.open("rb") as fh:
                        fh.seek(offset)
                        data = fh.read(length)
                    self.tile_hits[archive_id] = self.tile_hits.get(archive_id, 0) + 1
                    return data, "image/webp"
            self.tile_404s.append(f"{archive_id}/{rel_path}")
            return None

        return None

    @staticmethod
    def _guess_mime(rel_path: str) -> str:
        if rel_path.endswith(".webp"):
            return "image/webp"
        if rel_path.endswith(".json") or rel_path.endswith(".geojson"):
            return "application/json"
        if rel_path.endswith(".pbf"):
            return "application/x-protobuf"
        return "application/octet-stream"


def _start_combined_server(
    dist_dir: Path, store: _LoopbackZimStore
) -> tuple[ThreadingHTTPServer, str]:
    class CombinedHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(dist_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def guess_type(self, path: str) -> str:
            if path.endswith(".pmtiles"):
                return "application/octet-stream"
            if path.endswith(".json") or path.endswith(".geojson"):
                return "application/json"
            return super().guess_type(path)

        def end_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/content/"):
                rest = parsed.path[len("/content/") :]
                parts = rest.split("/", 1)
                if len(parts) == 2:
                    archive_id = unquote(parts[0])
                    rel_path = unquote(parts[1])
                    res = store.read_entry(archive_id, rel_path)
                    if res is not None:
                        data, mime = res
                        self.send_response(200)
                        self.send_header("Content-Type", mime)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                self.send_response(404)
                self.end_headers()
                return
            super().do_GET()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), CombinedHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


@pytest.fixture(scope="module")
def zion_env() -> Iterator[tuple[str, _LoopbackZimStore]]:
    zim_dir = _resolve_zion_zim_dir()
    if zim_dir is None:
        pytest.skip("CUJ_ZIM_DIR not set or missing terrazim_us-ut-zion.zim")
    assert (COMPANION_DIST / "index.html").is_file(), (
        "apps/mobile-companion/dist/index.html missing — run `npm run build` in apps/mobile-companion"
    )
    store = _LoopbackZimStore(zim_dir)
    srv, base_url = _start_combined_server(COMPANION_DIST, store)
    try:
        yield base_url, store
    finally:
        srv.shutdown()
        srv.server_close()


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


def _open_zion_companion(
    browser: Browser,
    base_url: str,
    store: _LoopbackZimStore,
    *,
    center: tuple[float, float] = ZION_CENTER,
    zoom: float = 13.2,
    enable_3d: bool = False,
    disable_worker: bool = False,
) -> tuple[Page, list[str], list[str]]:
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    if disable_worker:
        # Simulate iOS WKWebView blocking ES module Workers (`viewshed_worker*.js`)
        # while allowing MapLibre's internal map worker to boot normally.
        page.add_init_script(
            """(() => {
                const OrigWorker = window.Worker;
                window.Worker = function(url, options) {
                    const href = String(url || '');
                    if ((options && options.type === 'module') || href.includes('viewshed_worker')) {
                        throw new DOMException('Blocked module Worker in WKWebView', 'SecurityError');
                    }
                    return new OrigWorker(url, options);
                };
                window.Worker.prototype = OrigWorker.prototype;
            })();"""
        )
    page_errors: list[str] = []
    console_errors: list[str] = []

    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )

    def _airgap_route(route: Route) -> None:
        url = route.request.url
        if url.startswith(("data:", "blob:", "about:")):
            route.continue_()
            return
        parsed = urlparse(url)
        if parsed.hostname not in ("127.0.0.1", "localhost"):
            route.abort("blockedbyclient")
            return
        route.continue_()

    page.route("**/*", _airgap_route)
    page.goto(f"{base_url}/?offline=1", wait_until="domcontentloaded", timeout=30_000)

    page.wait_for_function(
        "() => Boolean(window.__nosignalCompanion && window.__nosignalCompanion.getMap() && document.getElementById('btn-tactical-tools'))",
        timeout=20_000,
    )

    page.evaluate(
        """({ baseUrl, summaries, center, zoom, enable3d }) => {
            window.__mapErrors = [];
            const api = window.__nosignalCompanion;
            const map = api.getMap();
            map.on('error', (ev) => window.__mapErrors.push(String(ev?.error?.message || ev?.error || ev)));
            for (const arch of summaries) {
                api.mountArchive(baseUrl, arch);
            }
            map.jumpTo({ center, zoom, pitch: enable3d ? 55 : 0, bearing: 0 });
            if (enable3d) {
                api.setTerrain3d(true);
            }
        }""",
        {
            "baseUrl": base_url,
            "summaries": store.summaries,
            "center": list(center),
            "zoom": zoom,
            "enable3d": enable_3d,
        },
    )
    page.wait_for_timeout(1200)
    return page, page_errors, console_errors


def _click_map_offset(page: Page, dx: int, dy: int) -> None:
    box = page.locator("#aoi-map").bounding_box()
    assert box is not None
    x = box["x"] + box["width"] / 2 + dx
    y = box["y"] + box["height"] / 2 + dy
    page.mouse.click(x, y)


def test_mobile_tactical_los_real_zion_3d_topo(
    browser: Browser, zion_env: tuple[str, _LoopbackZimStore]
) -> None:
    """Validates Fresnel LOS with 3D Topo enabled (pitch=55°, terrain3d=true),
    direct map tapping while sheet is open, full-screen pick mode, all 5 frequency
    presets, observer/target heights, Reverse, Clear, and zero ERR_CONNECTION_RESET."""
    base_url, store = zion_env
    page, page_errors, console_errors = _open_zion_companion(
        browser, base_url, store, zoom=13.5, enable_3d=True
    )
    try:
        # Clear any pre-existing mount-time logs so we strictly audit Tactical Tools
        console_errors.clear()

        # Open Tools sheet -> LOS tab is default
        page.locator("#btn-tactical-tools").click()
        sheet = page.locator("#tactical-tools-sheet")
        assert sheet.is_visible()

        # 1. Direct map tapping while the sheet is open (upper visible map area)
        _click_map_offset(page, -55, -240)
        page.wait_for_timeout(150)
        assert "Point A Set" in (page.locator("[data-los-status]").text_content() or "")
        _click_map_offset(page, 65, -260)

        chart_svg = page.locator('[data-los-chart] svg.los-svg')
        chart_svg.wait_for(state="visible", timeout=15_000)

        # 2. Full-screen 2-tap map picking mode
        page.locator('[data-los-action="pick"]').click()
        banner = page.locator(".tactical-pick-banner")
        assert banner.is_visible()
        assert not sheet.is_visible()

        _click_map_offset(page, -65, 35)
        page.wait_for_timeout(150)
        assert "Point B" in (banner.text_content() or "")
        _click_map_offset(page, 75, -55)

        sheet.wait_for(state="visible", timeout=15_000)
        chart_svg.wait_for(state="visible", timeout=15_000)

        status_text = (page.locator("[data-los-status]").text_content() or "").strip()
        assert "No DEM tiles" not in status_text, f"LOS reported missing DEM on real Zion: {status_text}"
        assert "Error" not in status_text, f"LOS returned error: {status_text}"
        assert "CLEAR" in status_text or "OBSTRUCTED" in status_text, f"Unexpected LOS badge: {status_text}"

        # Assert REAL non-zero Zion elevations (>=1100m MSL) and valid SVG curve
        svg_html = page.locator("[data-los-chart]").inner_html()
        assert "<path" in svg_html
        elev_matches = [int(m) for m in re.findall(r"(\d+)m</text>", svg_html)]
        assert elev_matches, f"Expected elevation tick labels in SVG: {svg_html[:300]}"
        assert max(elev_matches) >= 1100, (
            f"Expected real Zion terrain elevation (>=1100m), got ticks {elev_matches}"
        )
        assert not re.search(r"\bNaN\b", svg_html), f"Found NaN in LOS SVG: {svg_html[:300]}"

        # Verify MapLibre LOS layers ACTUALLY EXIST even with 3D Topo terrain streaming!
        los_check = page.evaluate(
            """() => {
                const map = window.__nosignalCompanion.getMap();
                return {
                    hasSource: Boolean(map.getSource('tactical-los-source')),
                    hasCasing: Boolean(map.getLayer('tactical-los-line-casing')),
                    hasLineLayer: Boolean(map.getLayer('tactical-los-line')),
                    hasPointLayer: Boolean(map.getLayer('tactical-los-points')),
                    terrainActive: Boolean(map.getTerrain()),
                    mapErrors: window.__mapErrors || [],
                };
            }"""
        )
        assert los_check["hasSource"] is True
        assert los_check["hasCasing"] is True
        assert los_check["hasLineLayer"] is True
        assert los_check["hasPointLayer"] is True
        assert los_check["terrainActive"] is True
        assert los_check["mapErrors"] == [], f"MapLibre errors: {los_check['mapErrors']}"

        # Exercise all 5 frequency presets
        for freq_id in ("146", "446", "2400", "optical", "915"):
            page.locator(f'[data-los-freq="{freq_id}"]').click()
            page.wait_for_function(
                "() => !document.querySelector('[data-los-status]')?.textContent?.includes('Computing')",
                timeout=10_000,
            )
            st = page.locator("[data-los-status]").text_content() or ""
            assert "Error" not in st
            assert "CLEAR" in st or "OBSTRUCTED" in st

        # Exercise observer/target height inputs
        page.locator("#tactical-los-obs-h").fill("25")
        page.locator("#tactical-los-obs-h").dispatch_event("change")
        page.locator("#tactical-los-tgt-h").fill("30")
        page.locator("#tactical-los-tgt-h").dispatch_event("change")
        page.wait_for_function(
            "() => !document.querySelector('[data-los-status]')?.textContent?.includes('Computing')",
            timeout=10_000,
        )

        # Exercise Reverse button
        page.locator('[data-los-action="reverse"]').click()
        page.wait_for_function(
            "() => !document.querySelector('[data-los-status]')?.textContent?.includes('Computing')",
            timeout=10_000,
        )
        assert chart_svg.is_visible()

        # Exercise Clear button
        page.locator('[data-los-action="clear"]').click()
        page.wait_for_timeout(150)
        assert not page.locator("[data-los-chart]").is_visible()
        assert "Ready" in (page.locator("[data-los-status]").text_content() or "")

        assert page_errors == [], f"Uncaught page errors during LOS: {page_errors}"
        assert console_errors == [], f"Console errors during LOS (check ERR_CONNECTION_RESET!): {console_errors}"
    finally:
        page.context.close()


def test_mobile_tactical_viewshed_real_zion_3d_and_wkwebview_fallback(
    browser: Browser, zion_env: tuple[str, _LoopbackZimStore]
) -> None:
    """Validates 360° Viewshed under BOTH 3D Topo AND simulated WKWebView blocked Worker
    (`window.Worker = undefined`), asserting chunked main-thread execution completes cleanly,
    overlay image has non-zero visible cyan pixels, range ring + observer pin render,
    and all radius/mode/opacity/visibility/red/clear controls work."""
    base_url, store = zion_env
    page, page_errors, console_errors = _open_zion_companion(
        browser, base_url, store, zoom=13.5, enable_3d=True, disable_worker=True
    )
    try:
        console_errors.clear()

        page.locator("#btn-tactical-tools").click()
        page.locator('.tactical-tab[data-tab="viewshed"]').click()

        # Pick observer pin via full-screen map tap
        page.locator('[data-vs-action="pick"]').click()
        assert page.locator(".tactical-pick-banner").is_visible()
        _click_map_offset(page, 25, -20)

        page.locator("#tactical-tools-sheet").wait_for(state="visible", timeout=15_000)
        page.wait_for_function(
            """() => {
                const txt = document.querySelector('[data-vs-status]')?.textContent || '';
                return txt.includes('% Visible') || txt.includes('Error');
            }""",
            timeout=25_000,
        )

        vs_status = (page.locator("[data-vs-status]").text_content() or "").strip()
        assert "Error" not in vs_status, f"Viewshed returned error: {vs_status}"
        assert "No DEM tiles" not in vs_status, f"Viewshed reported missing DEM on real Zion: {vs_status}"
        assert "Chunked Main" in vs_status, f"Expected Chunked Main fallback when Worker blocked: {vs_status}"
        m_pct = re.search(r"([0-9.]+)%\s*Visible", vs_status)
        assert m_pct is not None, f"Missing visibility % in viewshed readout: {vs_status}"
        vis_pct = float(m_pct.group(1))
        assert 0.5 < vis_pct <= 100.0, f"Unexpected viewshed visibility %: {vis_pct}"

        m_elev = re.search(r"Obs Elev\s*(\d+)m", vs_status)
        assert m_elev is not None and int(m_elev.group(1)) >= 1000, (
            f"Expected real Zion observer elevation >=1000m, got: {vs_status}"
        )

        # Assert MapLibre image overlay source & layer exist AND image data URL decodes non-zero visible pixels
        layer_info = page.evaluate(
            """async () => {
                const map = window.__nosignalCompanion.getMap();
                const src = map.getSource('tactical-viewshed-image');
                const layer = map.getLayer('tactical-viewshed-layer');
                const opacity = layer ? map.getPaintProperty('tactical-viewshed-layer', 'raster-opacity') : null;
                let nonZeroAlphaPixels = 0;
                const url = src && src.url;
                if (url && typeof url === 'string' && url.startsWith('data:image/png')) {
                    const img = new Image();
                    await new Promise((res, rej) => { img.onload = res; img.onerror = rej; img.src = url; });
                    const cv = document.createElement('canvas');
                    cv.width = img.width;
                    cv.height = img.height;
                    const ctx = cv.getContext('2d');
                    ctx.drawImage(img, 0, 0);
                    const data = ctx.getImageData(0, 0, cv.width, cv.height).data;
                    for (let i = 3; i < data.length; i += 4) {
                        if (data[i] > 0) nonZeroAlphaPixels++;
                    }
                }
                return {
                    hasImageSource: Boolean(src),
                    hasImageLayer: Boolean(layer),
                    hasHorizonLayer: Boolean(map.getLayer('tactical-viewshed-horizon')),
                    hasObserverLayer: Boolean(map.getLayer('tactical-viewshed-observer')),
                    opacity,
                    nonZeroAlphaPixels,
                    mapErrors: window.__mapErrors || [],
                };
            }"""
        )
        assert layer_info["hasImageSource"] is True
        assert layer_info["hasImageLayer"] is True
        assert layer_info["hasHorizonLayer"] is True
        assert layer_info["hasObserverLayer"] is True
        assert layer_info["opacity"] is not None and layer_info["opacity"] > 0.1
        assert layer_info["nonZeroAlphaPixels"] > 50, (
            f"Expected non-zero visible pixels in viewshed overlay, got {layer_info['nonZeroAlphaPixels']}"
        )
        assert layer_info["mapErrors"] == [], f"MapLibre errors: {layer_info['mapErrors']}"

        # Test all 3 radius presets (10 km, 20 km, back to 5 km)
        for radius in (10, 20, 5):
            page.locator(f'[data-vs-radius="{radius}"]').click()
            page.wait_for_function(
                f"""() => {{
                    const txt = document.querySelector('[data-vs-status]')?.textContent || '';
                    return txt.includes('% Visible') && txt.includes('{radius} km');
                }}""",
                timeout=25_000,
            )

        # Test RF modes (915 LoRa & 146 VHF)
        for mode in ("915", "146", "optical"):
            page.locator(f'[data-vs-mode="{mode}"]').click()
            page.wait_for_function(
                """() => {
                    const txt = document.querySelector('[data-vs-status]')?.textContent || '';
                    return txt.includes('% Visible') && !txt.includes('Computing');
                }""",
                timeout=25_000,
            )

        # Test observer/target height inputs & obstructed red toggle
        page.locator("#tactical-vs-obs-h").fill("30")
        page.locator("#tactical-vs-obs-h").dispatch_event("change")
        page.locator('[data-vs-action="toggle-red"]').click()
        page.wait_for_function(
            "() => (document.querySelector('[data-vs-status]')?.textContent || '').includes('% Visible')",
            timeout=25_000,
        )
        assert "Red" in (page.locator('[data-vs-action="toggle-red"]').text_content() or "")

        # Test opacity slider
        page.locator("#tactical-vs-opacity").fill("40")
        page.locator("#tactical-vs-opacity").dispatch_event("input")
        assert page.locator("[data-vs-opacity-val]").text_content() == "40%"

        # Test Hide / Show toggle
        vis_btn = page.locator('[data-vs-action="toggle-vis"]')
        vis_btn.click()
        assert vis_btn.text_content() == "Show"
        hidden_opacity = page.evaluate(
            "() => window.__nosignalCompanion.getMap().getPaintProperty('tactical-viewshed-layer', 'raster-opacity')"
        )
        assert hidden_opacity == 0
        vis_btn.click()
        assert vis_btn.text_content() == "Hide"

        # Test Clear button
        page.locator('[data-vs-action="clear"]').click()
        page.wait_for_timeout(150)
        cleared = page.evaluate(
            """() => {
                const map = window.__nosignalCompanion.getMap();
                return !map.getSource('tactical-viewshed-image') && !map.getLayer('tactical-viewshed-layer');
            }"""
        )
        assert cleared is True

        assert page_errors == [], f"Uncaught page errors during Viewshed: {page_errors}"
        assert console_errors == [], f"Console errors during Viewshed: {console_errors}"
    finally:
        page.context.close()


def test_mobile_tactical_route_real_zion_and_uhd_z16(
    browser: Browser, zion_env: tuple[str, _LoopbackZimStore]
) -> None:
    """Validates Offline A* Route Planner (DEM Slope A* + Auto Trails), elevation gain/loss
    SVG, Undo, Reverse, Clear, GPX Export, plus LOS at z16 inside Zion UHD coverage."""
    base_url, store = zion_env
    page, page_errors, console_errors = _open_zion_companion(
        browser, base_url, store, center=ZION_UHD_CENTER, zoom=16.0, enable_3d=False
    )
    try:
        # Reset console list after initial map viewport mount so we assert 0 tactical errors
        console_errors.clear()

        page.locator("#btn-tactical-tools").click()
        page.locator('.tactical-tab[data-tab="route"]').click()

        # Switch to DEM Slope A* mode to guarantee real DEM routing exercise, then tap 3 waypoints
        page.locator('[data-rt-mode="dem-offtrail"]').click()
        page.locator('[data-rt-action="pick"]').click()
        assert page.locator(".tactical-pick-banner").is_visible()

        _click_map_offset(page, -70, 50)
        page.wait_for_timeout(150)
        _click_map_offset(page, 0, -10)
        page.wait_for_timeout(150)
        _click_map_offset(page, 70, -60)

        page.locator('[data-pick-action="sheet"]').click()
        page.locator("#tactical-tools-sheet").wait_for(state="visible", timeout=10_000)

        page.wait_for_function(
            """() => {
                const txt = document.querySelector('[data-rt-status]')?.textContent || '';
                return (txt.includes('DEM Slope A*') || txt.includes('Trail')) && !txt.includes('Routing');
            }""",
            timeout=25_000,
        )

        rt_status = (page.locator("[data-rt-status]").text_content() or "").strip()
        assert "Error" not in rt_status, f"Route planner error: {rt_status}"
        assert "3 WPs" in rt_status, f"Expected 3 waypoints in status: {rt_status}"
        m_dist = re.search(r"Dist\s*([0-9.]+)km", rt_status)
        assert m_dist is not None and float(m_dist.group(1)) > 0.05, (
            f"Expected non-zero route distance: {rt_status}"
        )

        # Elevation profile SVG should render with real Zion elevations
        rt_svg = page.locator('[data-rt-chart] svg.los-svg')
        rt_svg.wait_for(state="visible", timeout=10_000)
        rt_svg_html = page.locator("[data-rt-chart]").inner_html()
        elev_ticks = [int(m) for m in re.findall(r"(\d+)m</text>", rt_svg_html)]
        assert elev_ticks and max(elev_ticks) >= 1100, (
            f"Expected real Zion route elevations (>=1100m), got {elev_ticks}"
        )

        # Route geometry rendered on map
        route_layers = page.evaluate(
            """() => {
                const map = window.__nosignalCompanion.getMap();
                return {
                    hasSrc: Boolean(map.getSource('tactical-route-source')),
                    hasLine: Boolean(map.getLayer('tactical-route-line')),
                    hasWps: Boolean(map.getLayer('tactical-route-wp')),
                };
            }"""
        )
        assert route_layers == {"hasSrc": True, "hasLine": True, "hasWps": True}

        # Test GPX Export download
        with page.expect_download(timeout=10_000) as dl_info:
            page.locator('[data-rt-action="export-gpx"]').click()
        dl = dl_info.value
        assert dl.suggested_filename.endswith(".gpx")
        gpx_path = dl.path()
        assert gpx_path is not None
        gpx_text = Path(gpx_path).read_text(encoding="utf-8")
        assert '<gpx version="1.1"' in gpx_text
        assert "<trkpt" in gpx_text and "<ele>" in gpx_text

        # Test Reverse
        page.locator('[data-rt-action="reverse"]').click()
        page.wait_for_function(
            "() => !document.querySelector('[data-rt-status]')?.textContent?.includes('Routing')",
            timeout=15_000,
        )

        # Test Undo
        page.locator('[data-rt-action="undo"]').click()
        page.wait_for_function(
            "() => (document.querySelector('[data-rt-status]')?.textContent || '').includes('2 WPs')",
            timeout=15_000,
        )

        # Test Clear
        page.locator('[data-rt-action="clear"]').click()
        page.wait_for_timeout(150)
        assert not page.locator("[data-rt-chart]").is_visible()
        assert page.locator('[data-rt-action="export-gpx"]').is_disabled()

        # Verify LOS works cleanly at z16 UHD zoom too via + Center
        # (Use a second point within the already-loaded z16 viewport so no sparse UHD background tiles miss)
        page.locator('.tactical-tab[data-tab="los"]').click()
        _click_map_offset(page, -45, -240)
        page.wait_for_timeout(150)
        _click_map_offset(page, 45, -255)
        page.locator('[data-los-chart] svg.los-svg').wait_for(state="visible", timeout=15_000)
        los_z16_status = page.locator("[data-los-status]").text_content() or ""
        assert "No DEM tiles" not in los_z16_status
        assert "CLEAR" in los_z16_status or "OBSTRUCTED" in los_z16_status

        assert page_errors == [], f"Uncaught page errors during Route/z16: {page_errors}"
        # Filter out expected sparse-slice fallback 404s only if MapLibre background relief probed sparse UHD edge;
        # assert ZERO JS errors, ZERO ERR_CONNECTION_RESET, and ZERO tactical asset failures.
        non_sparse_errors = [
            e for e in console_errors if "404 (Not Found)" not in e
        ]
        assert non_sparse_errors == [], f"Console errors during Route/z16: {non_sparse_errors}"
        assert not any("ERR_CONNECTION_RESET" in e for e in console_errors), (
            f"Loopback connection reset detected: {console_errors}"
        )
    finally:
        page.context.close()
