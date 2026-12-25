from __future__ import annotations

import http.server
import io
import json
import mimetypes
import socketserver
import threading
from pathlib import Path
from typing import Any, Generator

import numpy as np
import pytest
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VIEWER_DIST_DIR = ROOT / "viewer" / "dist"
YOSEMITE_DIST_DIR = ROOT / "dist" / "yosemite"


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    v = value & 0xFFFFFFFFFFFFFFFF
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _zigzag(n: int) -> int:
    return ((n << 1) ^ (n >> 31)) & 0xFFFFFFFF


def _pb_varint_field(field_num: int, val: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(val)


def _pb_bytes_field(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _pb_packed_uint32(field_num: int, ints: list[int]) -> bytes:
    packed = b"".join(_encode_varint(i) for i in ints)
    return _pb_bytes_field(field_num, packed)


def _mvt_linestring_geom(points: list[tuple[int, int]]) -> list[int]:
    cmds: list[int] = [1 | (1 << 3), _zigzag(points[0][0]), _zigzag(points[0][1])]
    cx, cy = points[0]
    count = len(points) - 1
    cmds.append(2 | (count << 3))
    for nx, ny in points[1:]:
        cmds.append(_zigzag(nx - cx))
        cmds.append(_zigzag(ny - cy))
        cx, cy = nx, ny
    return cmds


def _mvt_polygon_geom(ring: list[tuple[int, int]]) -> list[int]:
    # Exterior ring (clockwise in MVT tile screen coords y-down)
    cmds: list[int] = [1 | (1 << 3), _zigzag(ring[0][0]), _zigzag(ring[0][1])]
    cx, cy = ring[0]
    count = len(ring) - 1
    cmds.append(2 | (count << 3))
    for nx, ny in ring[1:]:
        cmds.append(_zigzag(nx - cx))
        cmds.append(_zigzag(ny - cy))
        cx, cy = nx, ny
    cmds.append(7 | (1 << 3))  # ClosePath
    return cmds


def _build_mvt_layer(
    name: str,
    features: list[tuple[int, int, list[int], list[int]]],
    keys: list[str],
    values: list[str],
    extent: int = 4096,
) -> bytes:
    parts = bytearray()
    parts.extend(_pb_varint_field(15, 2))  # version = 2
    parts.extend(_pb_bytes_field(1, name.encode("utf-8")))
    for fid, geom_type, tags, geom in features:
        feat = bytearray()
        feat.extend(_pb_varint_field(1, fid))
        if tags:
            feat.extend(_pb_packed_uint32(2, tags))
        feat.extend(_pb_varint_field(3, geom_type))
        feat.extend(_pb_packed_uint32(4, geom))
        parts.extend(_pb_bytes_field(2, bytes(feat)))
    for k in keys:
        parts.extend(_pb_bytes_field(3, k.encode("utf-8")))
    for v in values:
        val_msg = _pb_bytes_field(1, v.encode("utf-8"))
        parts.extend(_pb_bytes_field(4, val_msg))
    parts.extend(_pb_varint_field(5, extent))
    return bytes(parts)


def build_sample_openmaptiles_pbf() -> bytes:
    """Build a valid OpenMapTiles-compatible MVT protobuf tile with water, roads, and buildings."""
    water_layer = _build_mvt_layer(
        "water",
        [
            (
                1,
                3,  # POLYGON
                [],
                _mvt_polygon_geom([(400, 400), (1400, 400), (1400, 1200), (400, 1200)]),
            )
        ],
        keys=[],
        values=[],
    )
    waterway_layer = _build_mvt_layer(
        "waterway",
        [
            (
                2,
                2,  # LINESTRING
                [],
                _mvt_linestring_geom([(200, 2000), (2000, 2100), (3900, 2200)]),
            )
        ],
        keys=[],
        values=[],
    )
    roads_layer = _build_mvt_layer(
        "transportation",
        [
            (
                3,
                2,  # LINESTRING
                [0, 0],  # class=primary
                _mvt_linestring_geom([(150, 1500), (2048, 1600), (3950, 1450)]),
            ),
            (
                4,
                2,  # LINESTRING
                [0, 1],  # class=path
                _mvt_linestring_geom([(500, 3200), (1900, 2600), (3500, 2900)]),
            ),
        ],
        keys=["class"],
        values=["primary", "path"],
    )
    buildings_layer = _build_mvt_layer(
        "building",
        [
            (
                5,
                3,  # POLYGON
                [],
                _mvt_polygon_geom([(2200, 800), (2700, 800), (2700, 1200), (2200, 1200)]),
            )
        ],
        keys=[],
        values=[],
    )

    tile = bytearray()
    for layer_bytes in (water_layer, waterway_layer, roads_layer, buildings_layer):
        tile.extend(_pb_bytes_field(3, layer_bytes))
    return bytes(tile)


def _png_bytes_to_array(png_bytes: bytes) -> np.ndarray:
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    return np.asarray(img, dtype=np.float32)


def _mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


class _ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_merged_viewer_handler(
    primary_dir: Path,
    fallback_dir: Path,
    config_override: dict[str, Any] | None = None,
    synthetic_terrain_webp: bytes | None = None,
    empty_pois: bool = False,
) -> type[http.server.BaseHTTPRequestHandler]:
    class MergedViewerHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            clean_path = self.path.split("?", 1)[0].lstrip("/")
            if not clean_path:
                clean_path = "index.html"

            if clean_path == "map-config.json" and config_override is not None:
                body = json.dumps(config_override).encode("utf-8")
                self._send(200, "application/json", body)
                return

            if clean_path == "data/backcountry_pois.geojson" and empty_pois:
                body = json.dumps({"type": "FeatureCollection", "features": []}).encode("utf-8")
                self._send(200, "application/geo+json", body)
                return

            target: Path | None = None
            cand1 = (primary_dir / clean_path).resolve()
            if str(cand1).startswith(str(primary_dir.resolve())) and cand1.is_file():
                target = cand1
            else:
                cand2 = (fallback_dir / clean_path).resolve()
                if str(cand2).startswith(str(fallback_dir.resolve())) and cand2.is_file():
                    target = cand2

            if target is not None:
                ctype, _ = mimetypes.guess_type(str(target))
                if target.suffix == ".geojson":
                    ctype = "application/geo+json"
                self._send(200, ctype or "application/octet-stream", target.read_bytes())
                return

            if synthetic_terrain_webp is not None and clean_path.startswith("tiles/"):
                self._send(200, "image/webp", synthetic_terrain_webp)
                return

            self._send(404, "text/plain", b"Not found")

        def _send(self, code: int, content_type: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

    return MergedViewerHandler


@pytest.fixture(scope="module")
def viewer_dist_ready() -> None:
    if not (VIEWER_DIST_DIR / "index.html").is_file():
        pytest.skip(f"{VIEWER_DIST_DIR / 'index.html'} not built; run `npm run build` in viewer/")
    if not (YOSEMITE_DIST_DIR / "map-config.json").is_file():
        pytest.skip(f"{YOSEMITE_DIST_DIR / 'map-config.json'} missing")


@pytest.fixture()
def mock_streetzim_server() -> Generator[dict[str, Any], None, None]:
    pbf_bytes = build_sample_openmaptiles_pbf()
    requested_tiles: list[str] = []
    config_payload = {
        "schema": "streetzim.map-config.v1",
        "title": "StreetZIM US-CA OpenMapTiles",
        "region": "us-ca",
        "minZoom": 0,
        "maxZoom": 14,
        "sources": {
            "vector": "tiles/{z}/{x}/{y}.pbf",
        },
    }

    class MockStreetZimHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            clean_path = self.path.split("?", 1)[0]
            if clean_path == "/map-config.json":
                body = json.dumps(config_payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
                return

            if clean_path.startswith("/tiles/") and clean_path.endswith(".pbf"):
                requested_tiles.append(clean_path)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", str(len(pbf_bytes)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(pbf_bytes)
                return

            self.send_response(404)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

    with _ReusableTCPServer(("127.0.0.1", 0), MockStreetZimHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield {
                "url": f"http://127.0.0.1:{port}/map-config.json",
                "port": port,
                "requested_tiles": requested_tiles,
            }
        finally:
            httpd.shutdown()


def _make_synthetic_terrain_tile_webp(elev_m: float = 1200.0) -> bytes:
    """Create a 256x256 Terrain-RGB WebP tile with a gentle ridge gradient."""
    xs = np.linspace(0.0, 1.0, 256, dtype=np.float64)[None, :]
    ys = np.linspace(0.0, 1.0, 256, dtype=np.float64)[:, None]
    elev = elev_m + 350.0 * np.sin(xs * np.pi) * np.sin(ys * np.pi)
    encoded = np.round((elev + 10000.0) * 10.0).astype(np.int64)
    r = ((encoded >> 16) & 0xFF).astype(np.uint8)
    g = ((encoded >> 8) & 0xFF).astype(np.uint8)
    b = (encoded & 0xFF).astype(np.uint8)
    rgb = np.stack([r, g, b], axis=-1)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def test_streetzim_mvt_sibling_drape_e2e(
    viewer_dist_ready: None,
    mock_streetzim_server: dict[str, Any],
) -> None:
    handler = _make_merged_viewer_handler(VIEWER_DIST_DIR, YOSEMITE_DIST_DIR)
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    with _ReusableTCPServer(("127.0.0.1", 0), handler) as viewer_httpd:
        viewer_port = viewer_httpd.server_address[1]
        v_thread = threading.Thread(target=viewer_httpd.serve_forever, daemon=True)
        v_thread.start()
        try:
            viewer_url = (
                f"http://127.0.0.1:{viewer_port}/index.html"
                f"?streetzim_url={mock_streetzim_server['url']}"
            )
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

                page.goto(viewer_url, wait_until="load")
                page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
                page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getStreetZimMvtLoaded()") is True
                assert page.evaluate(
                    "() => Boolean(window.__TERRAZIM_DEMO__.map.getSource('streetzim-mvt'))"
                ) is True

                for layer_id in (
                    "streetzim-water",
                    "streetzim-waterway",
                    "streetzim-roads-casing",
                    "streetzim-roads",
                    "streetzim-buildings",
                ):
                    assert page.evaluate(
                        f"() => Boolean(window.__TERRAZIM_DEMO__.map.getLayer('{layer_id}'))"
                    ) is True, f"Missing StreetZIM MVT layer: {layer_id}"

                status_text = page.get_by_test_id("streetzim-status").inner_text()
                assert "StreetZIM MVT + POIs" in status_text
                assert len(mock_streetzim_server["requested_tiles"]) > 0

                # Zoom to z14.2 so buildings (minzoom 14) and roads/water clearly render
                page.evaluate(
                    "() => window.__TERRAZIM_DEMO__.setPitch(0, 0, [-119.585, 37.738], 14.2)"
                )
                png_on = page.screenshot(type="png")
                arr_on = _png_bytes_to_array(png_on)

                # Toggle overlay OFF via demo API and verify both MVT + POI layers hide
                page.evaluate("() => window.__TERRAZIM_DEMO__.toggleStreetZimOverlay(false)")
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getOverlayVisible()") is False
                assert (
                    page.evaluate(
                        "() => window.__TERRAZIM_DEMO__.getLayerVisibility('streetzim-roads')"
                    )
                    == "none"
                )
                assert (
                    page.evaluate(
                        "() => window.__TERRAZIM_DEMO__.getLayerVisibility('streetzim-water')"
                    )
                    == "none"
                )
                assert (
                    page.evaluate(
                        "() => window.__TERRAZIM_DEMO__.getLayerVisibility('streetzim-poi-circles')"
                    )
                    == "none"
                )
                png_off = page.screenshot(type="png")
                arr_off = _png_bytes_to_array(png_off)
                assert _mean_abs_diff(arr_on, arr_off) > 0.3, (
                    "Expected StreetZIM MVT + POI toggle to produce visible canvas change"
                )

                # Toggle overlay back ON via sidebar checkbox
                page.get_by_test_id("toggle-streetzim").click()
                page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getOverlayVisible()") is True
                assert (
                    page.evaluate(
                        "() => window.__TERRAZIM_DEMO__.getLayerVisibility('streetzim-roads')"
                    )
                    == "visible"
                )
                assert "StreetZIM MVT + POIs" in page.get_by_test_id("streetzim-status").inner_text()

                browser.close()
        finally:
            viewer_httpd.shutdown()

    assert external_requests == [], f"External requests detected: {external_requests}"
    assert console_errors == [], f"Console errors detected: {console_errors}"
    assert page_errors == [], f"Page errors detected: {page_errors}"


def test_static_localhost_does_not_probe_sibling(viewer_dist_ready: None) -> None:
    """Normal localhost load without ?streetzim_url must not trigger sibling 404 probes."""
    handler = _make_merged_viewer_handler(VIEWER_DIST_DIR, YOSEMITE_DIST_DIR)
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    with _ReusableTCPServer(("127.0.0.1", 0), handler) as viewer_httpd:
        port = viewer_httpd.server_address[1]
        v_thread = threading.Thread(target=viewer_httpd.serve_forever, daemon=True)
        v_thread.start()
        try:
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
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.route(
                    "**/*",
                    lambda r: r.continue_()
                    if r.request.url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:"))
                    else (external_requests.append(r.request.url), r.abort()),
                )
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error"
                    else None,
                )
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))

                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load")
                page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
                page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getStreetZimMvtLoaded()") is False
                reg = page.evaluate("() => window.__TERRAZIM_DEMO__.getRegionInfo()")
                assert reg["region"] == "us-ca-yosemite"
                assert reg["losPresetIds"] == ["el_cap_half_dome", "village_glacier_point"]
                browser.close()
        finally:
            viewer_httpd.shutdown()

    assert external_requests == []
    assert console_errors == []
    assert page_errors == []


def test_dynamic_multi_region_pisgah_config(viewer_dist_ready: None) -> None:
    """Verify map-config.json dynamically populates title, bounds, LOS presets, and Mission Slicer."""
    pisgah_cfg = {
        "region": "us-nc-pisgah",
        "title": "TerraZIM Pisgah Ranger District (1m LiDAR)",
        "bounds": [-82.86, 35.22, -82.70, 35.35],
        "center": [-82.78, 35.285],
        "zoom": 13.0,
        "minZoom": 8,
        "maxZoom": 16,
        "lidarMinZoom": 14,
        "lidarMaxZoom": 15,
        "baseMaxZoom": 13,
        "defaultMissionBbox": [-82.82, 35.25, -82.75, 35.31],
        "losPresets": [
            {
                "id": "looking_glass_black_balsam",
                "label": "Looking Glass Rock → Black Balsam Knob (VHF)",
                "a": [-82.7905, 35.2981],
                "b": [-82.8742, 35.3278],
            },
            {
                "id": "cradle_davidson_river",
                "label": "Cradle of Forestry → Davidson River",
                "a": [-82.7790, 35.3460],
                "b": [-82.7250, 35.2740],
            },
        ],
        "sources": {
            "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
            "terrainCompare30m": "tiles/terrain-30m-compare/{z}/{x}/{y}.webp",
            "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
            "backcountryPois": "data/backcountry_pois.geojson",
        },
    }
    handler = _make_merged_viewer_handler(
        VIEWER_DIST_DIR,
        YOSEMITE_DIST_DIR,
        config_override=pisgah_cfg,
        synthetic_terrain_webp=_make_synthetic_terrain_tile_webp(1100.0),
        empty_pois=True,
    )
    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    with _ReusableTCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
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
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.route(
                    "**/*",
                    lambda r: r.continue_()
                    if r.request.url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:"))
                    else (external_requests.append(r.request.url), r.abort()),
                )
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error"
                    else None,
                )
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))

                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load")
                page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
                page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

                assert page.title() == "TerraZIM Pisgah Ranger District (1m LiDAR)"

                reg = page.evaluate("() => window.__TERRAZIM_DEMO__.getRegionInfo()")
                assert reg["region"] == "us-nc-pisgah"
                assert reg["bounds"] == pytest.approx(pisgah_cfg["bounds"])
                assert reg["losPresetIds"] == [
                    "looking_glass_black_balsam",
                    "cradle_davidson_river",
                ]
                assert reg["defaultMissionBbox"] == pytest.approx(pisgah_cfg["defaultMissionBbox"])
                assert "Pisgah" in reg["defaultMissionName"]

                # Telemetry footer updated to North Carolina MGRS zone 17S
                assert "17S" in page.get_by_test_id("tel-mgrs").inner_text()

                # LOS preset select populated dynamically and arbitrary preset works
                option_values = page.eval_on_selector_all(
                    "#select-los-preset option",
                    "els => els.map(e => e.value)",
                )
                assert option_values == [
                    "looking_glass_black_balsam",
                    "cradle_davidson_river",
                    "custom",
                ]
                los_res = page.evaluate(
                    "() => window.__TERRAZIM_DEMO__.runLosPreset('looking_glass_black_balsam', '146')"
                )
                assert los_res["svgPresent"] is True
                assert los_res["distanceKm"] > 5.0
                assert page.locator("#los-chart svg").is_visible()

                # Mission Slicer defaults to Pisgah sector name & bbox
                page.get_by_test_id("btn-mission-pack").click()
                assert "Pisgah" in page.get_by_test_id("input-mission-name").input_value()
                assert "-82.820" in page.get_by_test_id("mission-aoi-summary").inner_text()

                browser.close()
        finally:
            httpd.shutdown()

    assert external_requests == []
    assert console_errors == []
    assert page_errors == []
