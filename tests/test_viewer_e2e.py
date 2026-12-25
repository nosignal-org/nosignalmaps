from __future__ import annotations

import functools
import http.server
import io
import socketserver
import sqlite3
import threading
from pathlib import Path
from typing import Generator

import numpy as np
import pytest
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "dist" / "yosemite"
SITE_ASSETS = ROOT / "site" / "assets"


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def static_server() -> Generator[str, None, None]:
    if not (DIST_DIR / "index.html").is_file():
        pytest.skip(
            f"{DIST_DIR / 'index.html'} not built yet; run `terrazim build-pilot` first"
        )

    handler = functools.partial(QuietHandler, directory=str(DIST_DIR))

    class ReusableTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with ReusableTCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}/index.html"
        finally:
            httpd.shutdown()


def _png_bytes_to_array(png_bytes: bytes) -> np.ndarray:
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    return np.asarray(img, dtype=np.float32)


def _save_webp(png_bytes: bytes, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    img.save(dest, format="WEBP", quality=90, method=4)


def _mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def _edge_sharpness(arr: np.ndarray) -> float:
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    dx = np.abs(gray[:, 1:] - gray[:, :-1])
    dy = np.abs(gray[1:, :] - gray[:-1, :])
    return float(np.mean(dx) + np.mean(dy))


def test_terrazim_viewer_offline_e2e(static_server: str, tmp_path: Path) -> None:
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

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
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page: Page = context.new_page()

        def intercept_route(route: Route) -> None:
            url = route.request.url
            if (
                url.startswith("http://127.0.0.1:")
                or url.startswith("http://localhost:")
                or url.startswith("data:")
                or url.startswith("blob:")
            ):
                route.continue_()
            else:
                external_requests.append(url)
                route.abort()

        page.route("**/*", intercept_route)
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text)
            if msg.type == "error"
            else None,
        )
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        page.goto(static_server, wait_until="load")
        page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
        page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

        # 1. Verify non-blank canvas
        canvas_box = page.locator("#map canvas").bounding_box()
        assert canvas_box is not None
        assert canvas_box["width"] >= 800 and canvas_box["height"] >= 500
        initial_png = page.screenshot(type="png")
        initial_arr = _png_bytes_to_array(initial_png)
        assert float(np.std(initial_arr)) > 5.0, "Map canvas rendered uniform/blank"

        # Verify MGRS & WMM2025 telemetry populated
        mgrs_text = page.get_by_test_id("tel-mgrs").inner_text()
        wmm_text = page.get_by_test_id("tel-wmm").inner_text()
        assert "11S" in mgrs_text
        assert "E" in wmm_text

        # 2. 1m LiDAR vs 30m Baseline comparison at z >= 14
        page.evaluate(
            "() => window.__TERRAZIM_DEMO__.setPitch(0, 0, [-119.622, 37.734], 14.3)"
        )
        page.evaluate("() => window.__TERRAZIM_DEMO__.setMode('topo_sun')")
        page.evaluate("() => window.__TERRAZIM_DEMO__.setSun(315, 35, 2.2)")

        page.evaluate("() => window.__TERRAZIM_DEMO__.setCompareTier('30m')")
        png_30m = page.screenshot(type="png")
        _save_webp(png_30m, SITE_ASSETS / "yosemite-30m-dem.webp")
        arr_30m = _png_bytes_to_array(png_30m)

        page.evaluate("() => window.__TERRAZIM_DEMO__.setCompareTier('1m')")
        png_1m = page.screenshot(type="png")
        _save_webp(png_1m, SITE_ASSETS / "yosemite-1m-lidar.webp")
        arr_1m = _png_bytes_to_array(png_1m)

        diff_1m_30m = _mean_abs_diff(arr_1m, arr_30m)
        sharp_1m = _edge_sharpness(arr_1m)
        sharp_30m = _edge_sharpness(arr_30m)
        assert diff_1m_30m > 0.5, f"Expected 1m vs 30m pixel diff > 0.5, got {diff_1m_30m}"
        assert sharp_1m >= sharp_30m, (
            f"Expected 1m LiDAR edge sharpness ({sharp_1m:.2f}) >= 30m ({sharp_30m:.2f})"
        )

        # 3. Sun azimuth rotation (315 deg vs 135 deg)
        page.evaluate(
            "() => window.__TERRAZIM_DEMO__.setPitch(0, 0, [-119.585, 37.738], 13.8)"
        )
        page.evaluate("() => window.__TERRAZIM_DEMO__.setSun(315, 30, 2.2)")
        png_sun_315 = page.screenshot(type="png")
        _save_webp(png_sun_315, SITE_ASSETS / "yosemite-sun-315.webp")
        arr_sun_315 = _png_bytes_to_array(png_sun_315)

        page.evaluate("() => window.__TERRAZIM_DEMO__.setSun(135, 30, 2.2)")
        png_sun_135 = page.screenshot(type="png")
        _save_webp(png_sun_135, SITE_ASSETS / "yosemite-sun-135.webp")
        arr_sun_135 = _png_bytes_to_array(png_sun_135)

        sun_diff = _mean_abs_diff(arr_sun_315, arr_sun_135)
        assert sun_diff > 4.0, f"Expected sun azimuth diff > 4.0, got {sun_diff}"

        # 4. Slope passability heatmap mode
        page.evaluate("() => window.__TERRAZIM_DEMO__.setSun(315, 35, 2.0)")
        page.evaluate("() => window.__TERRAZIM_DEMO__.setMode('slope_grade')")
        png_slope = page.screenshot(type="png")
        _save_webp(png_slope, SITE_ASSETS / "yosemite-slope-heatmap.webp")
        arr_slope = _png_bytes_to_array(png_slope)
        assert _mean_abs_diff(arr_slope, arr_sun_315) > 5.0

        # 5. 3D flyover (pitch = 62 deg)
        page.evaluate("() => window.__TERRAZIM_DEMO__.setMode('topo_sun')")
        page.evaluate(
            "() => window.__TERRAZIM_DEMO__.setPitch(62, 68, [-119.592, 37.734], 13.8)"
        )
        png_3d = page.screenshot(type="png")
        _save_webp(png_3d, SITE_ASSETS / "yosemite-3d-flyover.webp")
        arr_3d = _png_bytes_to_array(png_3d)
        assert float(np.std(arr_3d)) > 5.0
        assert _mean_abs_diff(arr_3d, arr_sun_315) > 5.0

        # 6. LOS / Fresnel preset (El Capitan -> Half Dome)
        page.evaluate(
            "() => window.__TERRAZIM_DEMO__.setPitch(0, 0, [-119.585, 37.738], 13.3)"
        )
        los_res = page.evaluate(
            "() => window.__TERRAZIM_DEMO__.runLosPreset('el_cap_half_dome', '915')"
        )
        assert los_res["svgPresent"] is True
        assert los_res["distanceKm"] > 5.0
        assert (los_res["maxElevM"] - los_res["minElevM"]) > 800.0
        assert page.locator("#los-chart svg").is_visible()
        png_los = page.screenshot(type="png")
        _save_webp(png_los, SITE_ASSETS / "yosemite-los-profile.webp")

        # 7. StreetZIM POI overlay toggle
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getOverlayVisible()") is True
        page.evaluate("() => window.__TERRAZIM_DEMO__.toggleStreetZimOverlay(false)")
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getOverlayVisible()") is False
        page.evaluate("() => window.__TERRAZIM_DEMO__.toggleStreetZimOverlay(true)")
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getOverlayVisible()") is True

        # 8. Offline ATAK SQLite3 .mbtiles export
        mbtiles_bytes_list = page.evaluate(
            "() => window.__TERRAZIM_DEMO__.exportAtakMbtiles()"
        )
        mbtiles_path = tmp_path / "terrazim_yosemite_atak.mbtiles"
        mbtiles_path.write_bytes(bytes(mbtiles_bytes_list))

        con = sqlite3.connect(str(mbtiles_path))
        try:
            integrity = con.execute("PRAGMA integrity_check").fetchall()
            assert integrity == [("ok",)], f"SQLite integrity check failed: {integrity}"

            meta = dict(con.execute("SELECT name, value FROM metadata").fetchall())
            assert meta.get("format") == "png"
            assert "bounds" in meta
            assert "minzoom" in meta and "maxzoom" in meta

            tile_count = con.execute("SELECT count(*) FROM tiles").fetchone()[0]
            assert tile_count > 0, "Expected exported .mbtiles to contain tiles"

            sample_blob = con.execute(
                "SELECT tile_data FROM tiles LIMIT 1"
            ).fetchone()[0]
            assert bytes(sample_blob[:8]) == b"\x89PNG\r\n\x1a\n"
        finally:
            con.close()

        browser.close()

    assert external_requests == [], f"External network requests detected: {external_requests}"
    assert console_errors == [], f"Console errors detected: {console_errors}"
    assert page_errors == [], f"Page errors detected: {page_errors}"
