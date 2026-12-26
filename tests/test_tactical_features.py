from __future__ import annotations

import functools
import http.server
import io
import json
import socketserver
import threading
import zipfile
from pathlib import Path
from typing import Generator

import numpy as np
import pytest
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "dist" / "yosemite"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


class _ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@pytest.fixture(scope="module")
def yosemite_server() -> Generator[str, None, None]:
    if not (DIST_DIR / "index.html").is_file():
        pytest.skip(f"{DIST_DIR / 'index.html'} missing")
    handler = functools.partial(_QuietHandler, directory=str(DIST_DIR))
    with _ReusableTCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}/index.html"
        finally:
            httpd.shutdown()


def _png_bytes_to_array(png_bytes: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png_bytes)).convert("RGB"), dtype=np.float32)


def _mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def _build_test_kmz_bytes() -> bytes:
    """Build a synthetic .kmz containing a 3000x2400 PNG overlay + blocked remote https overlay."""
    img = Image.new("RGBA", (3000, 2400), (224, 109, 59, 175))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")

    kml = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>Yosemite KMZ Memory Guard Test</name>
    <Folder>
      <name>Drape Raster</name>
      <GroundOverlay>
        <name>Oversized Tactical Sheet</name>
        <color>bfffffff</color>
        <Icon><href>files/huge_overlay.png</href></Icon>
        <LatLonBox>
          <north>37.752</north>
          <south>37.724</south>
          <east>-119.562</east>
          <west>-119.608</west>
        </LatLonBox>
      </GroundOverlay>
      <GroundOverlay>
        <name>Blocked Remote Sheet</name>
        <Icon><href>https://evil.example.com/img.png</href></Icon>
        <LatLonBox>
          <north>37.750</north>
          <south>37.730</south>
          <east>-119.570</east>
          <west>-119.600</west>
        </LatLonBox>
      </GroundOverlay>
    </Folder>
  </Document>
</kml>"""

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("doc.kml", kml.encode("utf-8"))
        zf.writestr("files/huge_overlay.png", img_buf.getvalue())
    return out.getvalue()


def test_tactical_features_offline_playwright(yosemite_server: str) -> None:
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
            if url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:")):
                route.continue_()
            else:
                external_requests.append(url)
                route.abort()

        page.route("**/*", intercept_route)
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        page.goto(yosemite_server, wait_until="load")
        page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
        page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

        # 1. 360° Viewshed & RF Coverage (Optical + 915 MHz 60% Fresnel) + KMZ / GeoJSON exports
        page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(0, 0, [-119.585, 37.738], 13.5)")
        base_png = page.screenshot(type="png")
        base_arr = _png_bytes_to_array(base_png)

        opt_res = page.evaluate(
            """() => window.__TERRAZIM_DEMO__.runViewshed({
                lon: -119.635,
                lat: 37.734,
                obsHeightM: 3,
                targetHeightM: 2,
                maxRadiusM: 3000,
                mode: 'optical',
                showObstructedRed: true
            })"""
        )
        assert 0.0 < opt_res["visiblePct"] < 100.0
        assert opt_res["observerElevM"] > 900.0
        assert opt_res["kmzBytesLen"] > 500
        assert opt_res["geojsonFeatureCount"] == 2

        rf_res = page.evaluate(
            """() => window.__TERRAZIM_DEMO__.runViewshed({
                lon: -119.585,
                lat: 37.738,
                obsHeightM: 2,
                targetHeightM: 2,
                maxRadiusM: 3500,
                mode: '915',
                showObstructedRed: true
            })"""
        )
        assert 0.0 < rf_res["visiblePct"] < 100.0
        vs_png = page.screenshot(type="png")
        assert _mean_abs_diff(_png_bytes_to_array(vs_png), base_arr) > 3.0

        kmz_list = page.evaluate("() => window.__TERRAZIM_DEMO__.exportViewshedKmz()")
        assert kmz_list is not None
        with zipfile.ZipFile(io.BytesIO(bytes(kmz_list)), "r") as zf:
            names = set(zf.namelist())
            assert "doc.kml" in names
            assert "viewshed.png" in names
            doc_kml = zf.read("doc.kml").decode("utf-8")
            assert "<GroundOverlay>" in doc_kml
            assert "<LatLonBox>" in doc_kml
            assert zf.read("viewshed.png")[:8] == b"\x89PNG\r\n\x1a\n"

        gj = page.evaluate("() => window.__TERRAZIM_DEMO__.exportViewshedGeoJson()")
        assert gj is not None
        assert gj["type"] == "FeatureCollection"
        geom_types = {f["geometry"]["type"] for f in gj["features"]}
        assert {"Point", "Polygon"}.issubset(geom_types)

        page.evaluate("() => window.__TERRAZIM_DEMO__.clearViewshed()")

        # 2. KML Import (2 folders, relativeToGround Point, LineString, extruded Polygon) + folder toggles
        sample_kml = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Style id="amberLine">
      <LineStyle><color>ff34b2f2</color><width>4</width></LineStyle>
      <PolyStyle><color>8034b2f2</color><fill>1</fill><outline>1</outline></PolyStyle>
    </Style>
    <Folder>
      <name>Alpha Waypoints</name>
      <Placemark>
        <name>LZ Hawk</name>
        <description>Helispot with 15m AGL mast</description>
        <Point>
          <altitudeMode>relativeToGround</altitudeMode>
          <coordinates>-119.585,37.738,15</coordinates>
        </Point>
      </Placemark>
      <Placemark>
        <name>Ingress Route</name>
        <styleUrl>#amberLine</styleUrl>
        <LineString>
          <coordinates>-119.605,37.734,0 -119.585,37.738,0 -119.565,37.742,0</coordinates>
        </LineString>
      </Placemark>
    </Folder>
    <Folder>
      <name>Bravo Zones</name>
      <Placemark>
        <name>Extruded Sector</name>
        <styleUrl>#amberLine</styleUrl>
        <Polygon>
          <extrude>1</extrude>
          <altitudeMode>relativeToGround</altitudeMode>
          <outerBoundaryIs><LinearRing><coordinates>
            -119.592,37.732,120 -119.578,37.732,120 -119.578,37.744,120 -119.592,37.744,120 -119.592,37.732,120
          </coordinates></LinearRing></outerBoundaryIs>
        </Polygon>
      </Placemark>
    </Folder>
  </Document>
</kml>"""
        kml_res = page.evaluate(
            "([text]) => window.__TERRAZIM_DEMO__.importKmlText(text, 'mission_alpha.kml')",
            [sample_kml],
        )
        assert kml_res["placemarkCount"] == 3
        assert len(kml_res["folders"]) == 2
        assert kml_res["warnings"] == []

        kml_on_arr = _png_bytes_to_array(page.screenshot(type="png"))
        assert _mean_abs_diff(kml_on_arr, base_arr) > 1.0

        for f in kml_res["folders"]:
            page.evaluate(
                "([fid]) => window.__TERRAZIM_DEMO__.setKmlFolderVisible(fid, false)",
                [f["id"]],
            )
        kml_hidden_arr = _png_bytes_to_array(page.screenshot(type="png"))
        assert _mean_abs_diff(kml_on_arr, kml_hidden_arr) > 1.0

        # 3. KMZ Import with WebKit 2048px Downsample Guard + Blocked External URL Enforcement
        kmz_bytes = list(_build_test_kmz_bytes())
        kmz_res = page.evaluate(
            "(b) => window.__TERRAZIM_DEMO__.importKmzBytes(b, 'oversized_test.kmz')",
            kmz_bytes,
        )
        assert kmz_res["overlayCount"] == 1
        assert any("WebKit memory guard" in w and "2048" in w for w in kmz_res["warnings"])
        assert any("Blocked external GroundOverlay href" in w for w in kmz_res["warnings"])
        kmz_arr = _png_bytes_to_array(page.screenshot(type="png"))
        assert _mean_abs_diff(kmz_arr, kml_hidden_arr) > 3.0
        page.evaluate("() => window.__TERRAZIM_DEMO__.clearKmlOverlays()")

        # 4. Tier-1 Extruded 3D Airspace Cylinders & Corridors
        page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(62, 40, [-119.585, 37.738], 13.4)")
        before_airspace = _png_bytes_to_array(page.screenshot(type="png"))
        page.evaluate("() => window.__TERRAZIM_DEMO__.toggleAirspace(true)")
        air_info = page.evaluate("() => window.__TERRAZIM_DEMO__.getAirspaceInfo()")
        assert air_info["visible"] is True
        assert air_info["count"] >= 2
        assert air_info["layerType"] == "fill-extrusion"
        after_airspace = _png_bytes_to_array(page.screenshot(type="png"))
        assert _mean_abs_diff(after_airspace, before_airspace) > 1.0
        page.evaluate("() => window.__TERRAZIM_DEMO__.toggleAirspace(false)")

        # 5. 3D Globe Projection + 3D Terrain interaction check
        proj = page.evaluate("() => window.__TERRAZIM_DEMO__.setProjection('globe')")
        assert proj == "globe"
        assert page.evaluate("() => window.__TERRAZIM_DEMO__.getProjection()") == "globe"
        page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(45, 10, [-119.585, 37.738], 3.0)")
        globe_arr = _png_bytes_to_array(page.screenshot(type="png"))
        assert float(np.std(globe_arr)) > 5.0
        back_merc = page.evaluate("() => window.__TERRAZIM_DEMO__.setProjection('mercator')")
        assert back_merc == "mercator"

        browser.close()

    assert external_requests == [], f"External requests detected: {external_requests}"
    assert console_errors == [], f"Console errors detected: {console_errors}"
    assert page_errors == [], f"Page errors detected: {page_errors}"


def test_streetzim_buildings_are_3d_extruded() -> None:
    bridge_src = (ROOT / "viewer" / "src" / "tools" / "streetzim_bridge.ts").read_text(
        encoding="utf-8"
    )
    assert "id: 'streetzim-buildings'" in bridge_src
    assert "type: 'fill-extrusion'" in bridge_src
    assert "'fill-extrusion-height'" in bridge_src
    assert "'fill-extrusion-base'" in bridge_src


def test_no_cdn_or_external_urls_in_viewer_dist() -> None:
    for path in (ROOT / "viewer" / "dist").rglob("*"):
        if path.suffix in {".html", ".js", ".css"}:
            txt = path.read_text(encoding="utf-8", errors="ignore")
            assert "cdn.jsdelivr" not in txt
            assert "unpkg.com" not in txt
            assert "fonts.googleapis.com" not in txt
            if path.suffix == ".html":
                assert "connect-src 'self'" in txt
                assert "script-src 'self'" in txt
