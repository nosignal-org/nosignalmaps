"""Unit and Playwright E2E tests for bundled USGS NHD rivers, creeks, and waterbodies."""

from __future__ import annotations

import functools
import http.server
import io
import json
import shutil
import socketserver
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
import requests
from libzim.reader import Archive
from PIL import Image
from playwright.sync_api import sync_playwright
from rasterio.crs import CRS
from rasterio.transform import from_bounds

from terrazim.config import VIEWER_DIR
from terrazim.fetch.hydrography import (
    NHD_AREA_URL,
    NHD_FLOWLINE_URL,
    NHD_WATERBODY_URL,
    fetch_nhd_hydrography,
)
from terrazim.regions import RegionSpec
from terrazim.tiles.chunked_builder import build_region_chunked


class _FakeNhdResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeNhdSession:
    def __init__(self, responses: dict[tuple[str, int], _FakeNhdResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, int]] = []

    def get(self, url: str, params: dict[str, Any], timeout: int = 25) -> _FakeNhdResponse:
        offset = int(params.get("resultOffset", 0))
        self.calls.append((url, offset))
        return self.responses.get((url, offset), _FakeNhdResponse({"type": "FeatureCollection", "features": []}))


def test_fetch_nhd_hydrography_pagination_clipping_and_classification(tmp_path: Path) -> None:
    bbox = (-82.90, 35.22, -82.68, 35.38)
    page0 = {
        "type": "FeatureCollection",
        "exceededTransferLimit": True,
        "features": [
            {
                "type": "Feature",
                "properties": {"gnis_name": "Looking Glass Creek", "fcode": 46006, "ftype": 460, "lengthkm": 2.4},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-82.92, 35.30, 880.123],  # outside west bound -> clipped cleanly
                        [-82.7931111, 35.3012345, 865.0],
                        [-82.775, 35.295, 840.0],
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {"gnis_name": "Davidson River", "fcode": 55800, "ftype": 558, "lengthkm": 1.8},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-82.78, 35.29], [-82.73, 35.276]],
                },
            },
        ],
    }
    page1 = {
        "type": "FeatureCollection",
        "exceededTransferLimit": False,
        "features": [
            {
                "type": "Feature",
                "properties": {"gnis_name": "Dry Branch", "fcode": 46003, "ftype": 460, "lengthkm": 0.7},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-82.81, 35.32], [-82.80, 35.31]],
                },
            },
            {
                "type": "Feature",
                "properties": {"gnis_name": "Completely Outside Creek", "fcode": 46006, "ftype": 460, "lengthkm": 0.5},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-83.50, 35.30], [-83.40, 35.31]],
                },
            },
        ],
    }
    waterbodies = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"gnis_name": "Pink Beds Pond", "fcode": 39004, "areasqkm": 0.02},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[-82.79, 35.35, 990.0], [-82.785, 35.35, 990.0], [-82.785, 35.355, 990.0], [-82.79, 35.355, 990.0], [-82.79, 35.35, 990.0]]],
                },
            }
        ],
    }
    areas = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"gnis_name": "Davidson River", "fcode": 46006, "areasqkm": 0.04},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[-82.74, 35.28], [-82.735, 35.28], [-82.735, 35.282], [-82.74, 35.282], [-82.74, 35.28]]],
                },
            }
        ],
    }

    session = _FakeNhdSession(
        {
            (NHD_FLOWLINE_URL, 0): _FakeNhdResponse(page0),
            (NHD_FLOWLINE_URL, 2): _FakeNhdResponse(page1),
            (NHD_WATERBODY_URL, 0): _FakeNhdResponse(waterbodies),
            (NHD_AREA_URL, 0): _FakeNhdResponse(areas),
        }
    )

    out_file = tmp_path / "hydrography.geojson"
    fc = fetch_nhd_hydrography(bbox, output_path=out_file, session=session)
    assert out_file.exists()
    assert fc["metadata"]["flowline_count"] == 3
    assert fc["metadata"]["waterbody_count"] == 2
    assert fc["metadata"]["named_waterways"] == 4

    by_name = {(f["properties"]["name"], f["properties"]["kind"]): f for f in fc["features"]}
    lg = by_name[("Looking Glass Creek", "stream")]
    assert lg["properties"]["perennial"] is True
    # Clipped west endpoint must be >= -82.90 and Z dropped (len == 2)
    assert all(len(pt) == 2 and pt[0] >= -82.90 for pt in lg["geometry"]["coordinates"])
    assert by_name[("Davidson River", "river")]["properties"]["perennial"] is True
    assert by_name[("Dry Branch", "intermittent")]["properties"]["perennial"] is False
    assert ("Pink Beds Pond", "waterbody") in by_name
    assert ("Davidson River", "waterbody") in by_name

    # Graceful empty result on HTTP 503 failure
    fail_session = _FakeNhdSession(
        {
            (NHD_FLOWLINE_URL, 0): _FakeNhdResponse({}, status_code=503),
            (NHD_WATERBODY_URL, 0): _FakeNhdResponse({}, status_code=503),
            (NHD_AREA_URL, 0): _FakeNhdResponse({}, status_code=503),
        }
    )
    empty_fc = fetch_nhd_hydrography(bbox, session=fail_session)
    assert empty_fc["features"] == []
    assert empty_fc["metadata"]["flowline_count"] == 0


def test_build_region_chunked_bundles_hydrography_in_dist_and_zim(tmp_path: Path) -> None:
    region = RegionSpec(
        slug="us-nc-pisgah-hydro",
        title="Pisgah Hydro Test",
        bbox=(-82.81, 35.29, -82.78, 35.31),
        center=(-82.795, 35.30),
        pad_deg=0.01,
        chunk_deg=0.1,
        min_zoom=13,
        max_zoom=13,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
    )
    dem_bbox = (-82.85, 35.25, -82.75, 35.35)
    dem_path = tmp_path / "dem.tif"
    arr = np.full((64, 64), 950.0, dtype=np.float32)
    with rasterio.open(
        dem_path,
        "w",
        driver="GTiff",
        height=64,
        width=64,
        count=1,
        dtype="float32",
        crs=CRS.from_epsg(4326),
        transform=from_bounds(*dem_bbox, 64, 64),
    ) as dst:
        dst.write(arr, 1)

    viewer_dir = tmp_path / "viewer_dist"
    viewer_dir.mkdir()
    (viewer_dir / "index.html").write_text("<html><title>Test</title><body></body></html>", encoding="utf-8")

    hydro_fc = {
        "type": "FeatureCollection",
        "metadata": {"source": "USGS NHD", "flowline_count": 1, "waterbody_count": 0, "named_waterways": 1},
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.805, 35.295], [-82.785, 35.305]]},
                "properties": {"name": "Looking Glass Creek", "kind": "stream", "fcode": 46006, "perennial": True},
            }
        ],
    }

    dist_dir = tmp_path / "dist"
    zim_path = tmp_path / "pisgah_hydro.zim"
    manifest = build_region_chunked(
        region,
        dist_dir=dist_dir,
        scratch_dir=tmp_path / "scratch",
        viewer_dir=viewer_dir,
        zim_path=zim_path,
        pack_zim=True,
        workers=1,
        generate_compare=False,
        use_vsicurl=False,
        include_hydrography=True,
        hydrography_data=hydro_fc,
        sources={"cop30_urls": [str(dem_path)], "usgs10m_urls": [], "usgs1m_urls": [], "counts": {"cop30": 1, "usgs10m": 0, "usgs1m": 0}},
    )

    cfg = json.loads((dist_dir / "map-config.json").read_text(encoding="utf-8"))
    assert cfg["sources"]["hydrography"] == "data/hydrography.geojson"
    assert (dist_dir / "data" / "hydrography.geojson").exists()
    assert manifest["hydrography"]["feature_count"] == 1
    assert manifest["hydrography"]["flowline_count"] == 1

    arc = Archive(str(zim_path))
    assert arc.has_entry_by_path("data/hydrography.geojson")
    packed_hydro = json.loads(bytes(arc.get_entry_by_path("data/hydrography.geojson").get_item().content))
    assert packed_hydro["features"][0]["properties"]["name"] == "Looking Glass Creek"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


def test_viewer_hydrography_layers_and_toggle(tmp_path: Path) -> None:
    viewer_dist = VIEWER_DIR / "dist"
    if not (viewer_dist / "index.html").is_file():
        pytest.skip("viewer/dist not built")

    site_dir = tmp_path / "viewer_site"
    shutil.copytree(viewer_dist, site_dir)

    # Synthetic constant Terrain-RGB 256x256 lossless WebP tiles so MapLibre loads cleanly with 0 network
    rgb_tile = np.zeros((256, 256, 3), dtype=np.uint8)
    rgb_tile[..., 1] = 160
    buf = io.BytesIO()
    Image.fromarray(rgb_tile, mode="RGB").save(buf, format="WEBP", lossless=True)
    webp_bytes = buf.getvalue()

    import mercantile

    bbox = (-82.82, 35.28, -82.76, 35.32)
    for tier in ("terrain-base", "terrain-lidar", "terrain-30m-compare"):
        for z in (13, 14):
            for t in mercantile.tiles(*bbox, [z]):
                p = site_dir / "tiles" / tier / str(t.z) / str(t.x) / f"{t.y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(webp_bytes)

    (site_dir / "data").mkdir(parents=True, exist_ok=True)
    (site_dir / "data" / "backcountry_pois.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": []}),
        encoding="utf-8",
    )
    (site_dir / "data" / "hydrography.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "metadata": {"flowline_count": 2, "waterbody_count": 1, "named_waterways": 3},
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": [[-82.805, 35.295], [-82.775, 35.295]]},
                        "properties": {"name": "Davidson River", "kind": "river", "fcode": 55800, "perennial": True},
                    },
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": [[-82.795, 35.31], [-82.785, 35.30]]},
                        "properties": {"name": "Looking Glass Creek", "kind": "stream", "fcode": 46006, "perennial": True},
                    },
                    {
                        "type": "Feature",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[-82.80, 35.305], [-82.798, 35.305], [-82.798, 35.307], [-82.80, 35.307], [-82.80, 35.305]]],
                        },
                        "properties": {"name": "Cove Pond", "kind": "waterbody", "fcode": 39004},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (site_dir / "map-config.json").write_text(
        json.dumps(
            {
                "region": "us-nc-pisgah",
                "title": "Pisgah Hydro E2E",
                "bounds": list(bbox),
                "center": [-82.79, 35.30],
                "zoom": 13.5,
                "terrainMinZoom": 13,
                "terrainMaxZoom": 13,
                "lidarMinZoom": 14,
                "lidarMaxZoom": 14,
                "sources": {
                    "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
                    "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
                    "terrainCompare30m": "tiles/terrain-30m-compare/{z}/{x}/{y}.webp",
                    "pois": "data/backcountry_pois.geojson",
                    "backcountryPois": "data/backcountry_pois.geojson",
                    "hydrography": "data/hydrography.geojson",
                },
            }
        ),
        encoding="utf-8",
    )

    class ReusableServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    handler = functools.partial(_QuietHandler, directory=str(site_dir))
    external_reqs: list[str] = []
    console_errs: list[str] = []
    page_errs: list[str] = []

    with ReusableServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.route(
                    "**/*",
                    lambda route: route.continue_()
                    if route.request.url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:"))
                    else (external_reqs.append(route.request.url), route.abort()),
                )
                page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errs.append(str(e)))

                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="domcontentloaded")
                page.wait_for_function("() => window.__TERRAZIM_DEMO__ !== undefined", timeout=15000)
                page.evaluate("async () => { await window.__TERRAZIM_DEMO__.ready(); }")

                info = page.evaluate("() => window.__TERRAZIM_DEMO__.getHydrographyInfo()")
                assert info == {
                    "loaded": True,
                    "visible": True,
                    "featureCount": 3,
                    "flowlineCount": 2,
                    "waterbodyCount": 1,
                }
                assert "2 streams · 1 waterbodies" in page.locator("#hydrography-status").inner_text()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-hydro-river')") == "visible"
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-hydro-stream')") == "visible"

                page.locator("#toggle-hydrography").uncheck()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-hydro-river')") == "none"
                assert "(Hidden)" in page.locator("#hydrography-status").inner_text()

                page.locator("#toggle-hydrography").check()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-hydro-river')") == "visible"
                browser.close()
        finally:
            httpd.shutdown()

    assert external_reqs == []
    assert console_errs == []
    assert page_errs == []
