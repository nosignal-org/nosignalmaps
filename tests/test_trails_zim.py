"""Unit and Playwright E2E tests for optional sibling Hiking Trails & Fire Roads .zim archives."""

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

import mercantile
import numpy as np
import pytest
import requests
from click.testing import CliRunner
from libzim.reader import Archive
from PIL import Image
from playwright.sync_api import sync_playwright

from terrazim.cli import main
from terrazim.config import VIEWER_DIR
from terrazim.fetch.trails import (
    USFS_ROADS_URL,
    USFS_TRAILS_URL,
    USGS_4WD_URL,
    USGS_CONNECTORS_URL,
    USGS_HIGHWAYS_URL,
    USGS_TRAILS_URL,
    fetch_trails_and_fire_roads,
)
from terrazim.zim.trails_pack import build_trails_zim


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeTrailsSession:
    def __init__(self, responses: dict[tuple[str, int], _FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, int]] = []

    def get(self, url: str, params: dict[str, Any], timeout: int = 25) -> _FakeResponse:
        offset = int(params.get("resultOffset", 0))
        self.calls.append((url, offset))
        return self.responses.get((url, offset), _FakeResponse({"type": "FeatureCollection", "features": []}))


def test_fetch_trails_and_fire_roads_classification_and_fallback(tmp_path: Path) -> None:
    bbox = (-82.90, 35.22, -82.68, 35.38)
    sess = _FakeTrailsSession(
        {
            (USFS_TRAILS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "trail_name": "LOOKING GLASS ROCK",
                                "trail_no": "TR105",
                                "trail_class": "3",
                                "trail_surface": "NATIVE MATERIAL",
                            },
                            "geometry": {
                                "type": "LineString",
                                "coordinates": [[-82.92, 35.30, 900.0], [-82.7931111, 35.2977777, 1209.0]],
                            },
                        }
                    ],
                }
            ),
            (USFS_ROADS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "id": "475B",
                                "name": "HEADWATERS",
                                "oper_maint_level": "2 - HIGH CLEARANCE VEHICLES",
                                "surface_type": "AGG - CRUSHED AGGREGATE OR GRAVEL",
                            },
                            "geometry": {
                                "type": "LineString",
                                "coordinates": [[-82.81, 35.31], [-82.79, 35.31]],
                            },
                        }
                    ],
                }
            ),
            (USGS_4WD_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"fullname": "Yellow Gap Spur"},
                            "geometry": {"type": "LineString", "coordinates": [[-82.75, 35.32], [-82.74, 35.33]]},
                        }
                    ],
                }
            ),
            (USGS_HIGHWAYS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"fullname": "US Hwy 276", "us_route": "276"},
                            "geometry": {"type": "LineString", "coordinates": [[-82.77, 35.25], [-82.77, 35.36]]},
                        }
                    ],
                }
            ),
            (USGS_CONNECTORS_URL, 0): _FakeResponse({"type": "FeatureCollection", "features": []}),
        }
    )

    out_path = tmp_path / "trails.geojson"
    fc = fetch_trails_and_fire_roads(bbox, output_path=out_path, session=sess)
    assert out_path.exists()
    assert fc["metadata"]["trail_count"] == 1
    assert fc["metadata"]["fire_road_count"] == 2
    assert fc["metadata"]["highway_count"] == 1

    by_kind = {f["properties"]["kind"]: f for f in fc["features"]}
    assert by_kind["trail"]["properties"]["ref"] == "TR105"
    assert all(len(pt) == 2 and pt[0] >= -82.90 for pt in by_kind["trail"]["geometry"]["coordinates"])
    assert any(f["properties"]["ref"] == "FS 475B" for f in fc["features"] if f["properties"]["kind"] == "fire_road")
    # USGS trails are now ALWAYS merged alongside USFS trails (no longer skipped when USFS is present!)
    assert any(url == USGS_TRAILS_URL for url, _ in sess.calls)

    # When USFS Trails returns empty (National Park), fall back to USGS Trails
    np_sess = _FakeTrailsSession(
        {
            (USGS_TRAILS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"name": "Mist Trail"},
                            "geometry": {"type": "LineString", "coordinates": [[-82.80, 35.30], [-82.79, 35.31]]},
                        }
                    ],
                }
            )
        }
    )
    np_fc = fetch_trails_and_fire_roads(bbox, session=np_sess)
    assert np_fc["metadata"]["trail_count"] == 1
    assert np_fc["features"][0]["properties"]["source"] == "USGS"


def test_build_trails_zim_packs_valid_sibling_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample_fc = {
        "type": "FeatureCollection",
        "metadata": {
            "trail_count": 2,
            "fire_road_count": 1,
            "highway_count": 1,
            "sample_trails": ["Looking Glass Rock", "Art Loeb"],
            "sample_fire_roads": ["FS 475B Headwaters"],
        },
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.80, 35.30], [-82.79, 35.30]]},
                "properties": {"name": "Looking Glass Rock", "ref": "TR105", "kind": "trail", "source": "USFS"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.81, 35.31], [-82.78, 35.31]]},
                "properties": {"name": "Art Loeb", "ref": "TR146", "kind": "trail", "source": "USFS"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.80, 35.29], [-82.77, 35.29]]},
                "properties": {"name": "Headwaters", "ref": "FS 475B", "kind": "fire_road", "source": "USFS"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.77, 35.25], [-82.77, 35.35]]},
                "properties": {"name": "US 276", "ref": "276", "kind": "highway", "source": "USGS"},
            },
        ],
    }

    dist_dir = tmp_path / "dist_trails"
    zim_path = tmp_path / "terrazim_trails_us-nc-pisgah.zim"
    res = build_trails_zim(
        "us-nc-pisgah",
        dist_dir=dist_dir,
        zim_path=zim_path,
        trails_data=sample_fc,
    )
    assert zim_path.exists()
    assert res["counts"] == {"hiking_trails": 2, "fire_roads": 1, "highways": 1}

    arc = Archive(str(zim_path))
    assert arc.has_entry_by_path("index.html")
    assert arc.has_entry_by_path("map-config.json")
    assert arc.has_entry_by_path("data/trails_roads.geojson")
    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "terrazim.trails-config.v1"
    assert cfg["region"] == "us-nc-pisgah"
    assert cfg["sources"]["trails"] == "data/trails_roads.geojson"

    # CLI wiring check
    monkeypatch.setattr("terrazim.cli.build_trails_zim", lambda *a, **kw: res)
    runner = CliRunner()
    cli_res = runner.invoke(main, ["build-trails-zim", "us-nc-pisgah"])
    assert cli_res.exit_code == 0, cli_res.output
    assert json.loads(cli_res.output)["counts"]["fire_roads"] == 1


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


def test_viewer_kiwix_sibling_trails_auto_discovery_and_toggle(tmp_path: Path) -> None:
    viewer_dist = VIEWER_DIR / "dist"
    if not (viewer_dist / "index.html").is_file():
        pytest.skip("viewer/dist not built")

    root_srv = tmp_path / "kiwix_root"
    content_dir = root_srv / "content"
    terrain_dir = content_dir / "terrazim_us-nc-pisgah"
    trails_dir = content_dir / "terrazim_trails_us-nc-pisgah"
    shutil.copytree(viewer_dist, terrain_dir)

    rgb_tile = np.zeros((256, 256, 3), dtype=np.uint8)
    rgb_tile[..., 1] = 160
    buf = io.BytesIO()
    Image.fromarray(rgb_tile, mode="RGB").save(buf, format="WEBP", lossless=True)
    webp_bytes = buf.getvalue()

    bbox = (-82.82, 35.28, -82.76, 35.32)
    for tier in ("terrain-base", "terrain-lidar", "terrain-30m-compare"):
        for z in (13, 14):
            for t in mercantile.tiles(*bbox, [z]):
                p = terrain_dir / "tiles" / tier / str(t.z) / str(t.x) / f"{t.y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(webp_bytes)

    (terrain_dir / "data").mkdir(parents=True, exist_ok=True)
    (terrain_dir / "data" / "backcountry_pois.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": []}),
        encoding="utf-8",
    )
    (terrain_dir / "map-config.json").write_text(
        json.dumps(
            {
                "region": "us-nc-pisgah",
                "title": "Pisgah Terrain + Kiwix Trails E2E",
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
                },
            }
        ),
        encoding="utf-8",
    )

    # Also build sibling trails directory under /content/terrazim_trails_us-nc-pisgah/
    build_trails_zim(
        "us-nc-pisgah",
        dist_dir=trails_dir,
        zim_path=tmp_path / "trails_sibling.zim",
        trails_data={
            "type": "FeatureCollection",
            "metadata": {"trail_count": 1, "fire_road_count": 1, "highway_count": 1},
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": [[-82.80, 35.30], [-82.79, 35.305]]},
                    "properties": {"name": "Looking Glass Trail", "ref": "TR105", "kind": "trail", "source": "USFS"},
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": [[-82.81, 35.29], [-82.78, 35.29]]},
                    "properties": {"name": "Headwaters", "ref": "FS 475B", "kind": "fire_road", "source": "USFS"},
                },
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": [[-82.77, 35.28], [-82.77, 35.32]]},
                    "properties": {"name": "US 276", "ref": "276", "kind": "highway", "source": "USGS"},
                },
            ],
        },
    )

    class ReusableServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    handler = functools.partial(_QuietHandler, directory=str(root_srv))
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

                # Kiwix /content/ URL -> automatically discovers ../terrazim_trails_us-nc-pisgah/map-config.json
                page.goto(f"http://127.0.0.1:{port}/content/terrazim_us-nc-pisgah/index.html", wait_until="domcontentloaded")
                page.wait_for_function("() => window.__TERRAZIM_DEMO__ !== undefined", timeout=15000)
                page.evaluate("async () => { await window.__TERRAZIM_DEMO__.ready(); }")

                info = page.evaluate("() => window.__TERRAZIM_DEMO__.getTrailsInfo()")
                assert info["foundSibling"] is True
                assert info["loaded"] is True
                assert info["visible"] is True
                assert info["trailCount"] == 1
                assert info["fireRoadCount"] == 1
                assert info["highwayCount"] == 1
                assert "1 trails · 1 fire rds · 1 hwys (Trail ZIM)" in page.locator("#trails-status").inner_text()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-path')") == "visible"
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-fireroad')") == "visible"

                page.locator("#toggle-trails").uncheck()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-path')") == "none"
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-fireroad')") == "none"
                assert "(Hidden)" in page.locator("#trails-status").inner_text()

                page.locator("#toggle-trails").check()
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerVisibility('terrazim-trails-path')") == "visible"

                # Also verify clean disabled state when no sibling Trail ZIM is mounted (outside /content/)
                non_kiwix_dir = root_srv / "standalone"
                shutil.copytree(terrain_dir, non_kiwix_dir)
                solo_console_errs: list[str] = []
                solo_page = browser.new_page(viewport={"width": 1280, "height": 800})
                solo_page.on("console", lambda m: solo_console_errs.append(m.text) if m.type == "error" else None)
                solo_page.goto(f"http://127.0.0.1:{port}/standalone/index.html", wait_until="domcontentloaded")
                solo_page.wait_for_function("() => window.__TERRAZIM_DEMO__ !== undefined", timeout=15000)
                solo_page.evaluate("async () => { await window.__TERRAZIM_DEMO__.ready(); }")
                solo_info = solo_page.evaluate("() => window.__TERRAZIM_DEMO__.getTrailsInfo()")
                assert solo_info["foundSibling"] is False
                assert solo_info["loaded"] is False
                assert solo_page.locator("#toggle-trails").is_disabled() is True
                assert "Optional Trail ZIM not mounted" in solo_page.locator("#trails-status").inner_text()
                assert solo_console_errs == []
                browser.close()
        finally:
            httpd.shutdown()

    assert external_reqs == []
    # Optional sibling StreetZIM discovery in /content/ probes unmounted ../streetzim*/ paths (404 expected)
    assert [m for m in console_errs if "status of 404" not in m] == []
    assert page_errs == []


def test_up16_trails_six_bug_regression_and_bulk_duckdb(tmp_path: Path) -> None:
    """UP-16: MVUM /1+/2 endpoints, ALLOWED_TERRA_USE, USGS/NPS/BLM merge+dedup, dispersed camping, and bulk reader."""
    import duckdb
    from terrazim.fetch.trails import (
        BLM_GTLF_ROADS_URL,
        BLM_GTLF_TRAILS_URL,
        NPS_TRAILS_URL,
        USFS_MVUM_ROADS_URL,
        USFS_MVUM_TRAILS_URL,
        fetch_trails_bulk,
    )

    # Bug #6: MVUM MUST NOT point at group layer /0/query!
    assert USFS_MVUM_ROADS_URL.endswith("/MapServer/1/query")
    assert USFS_MVUM_TRAILS_URL.endswith("/MapServer/2/query")

    bbox = (-109.65, 38.45, -109.40, 38.70)
    sess = _FakeTrailsSession(
        {
            (USFS_TRAILS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "TRAIL_NAME": "Whole Enchilada",
                                "TRAIL_NO": "TR201",
                                "TRAIL_CLASS": "3",
                                "TRAIL_SURFACE": "NAT",
                                "ALLOWED_TERRA_USE": "Hiker/Pedestrian; Bicycle; Motorcycle",
                            },
                            "geometry": {"type": "LineString", "coordinates": [[-109.55, 38.55], [-109.50, 38.56]]},
                        }
                    ],
                }
            ),
            (USFS_MVUM_TRAILS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "TRAIL_NO": "TR201",
                                "SEASONAL": "05/01-11/15",
                                "MOTORCYCLE": "Y",
                                "DISPERSED_CAMPING": "300 ft corridor",
                            },
                            "geometry": {"type": "LineString", "coordinates": [[-109.55, 38.55], [-109.50, 38.56]]},
                        }
                    ],
                }
            ),
            (USGS_TRAILS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        # Duplicate of USFS trail -> should be deduplicated
                        {
                            "type": "Feature",
                            "properties": {"name": "Whole Enchilada"},
                            "geometry": {"type": "LineString", "coordinates": [[-109.55, 38.55], [-109.50, 38.56]]},
                        },
                        # Distinct state park trail -> MUST be kept!
                        {
                            "type": "Feature",
                            "properties": {"name": "Dead Horse Rim Trail"},
                            "geometry": {"type": "LineString", "coordinates": [[-109.60, 38.50], [-109.58, 38.51]]},
                        },
                    ],
                }
            ),
            (NPS_TRAILS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"TRLNAME": "Delicate Arch Trail", "TRLSURFACE": "Rock"},
                            "geometry": {"type": "LineString", "coordinates": [[-109.51, 38.68], [-109.50, 38.69]]},
                        }
                    ],
                }
            ),
            (BLM_GTLF_TRAILS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"ROUTE_NAME": "Slickrock Bike Trail", "PLAN_OHV_ROUTE_DSGNTN": "Limited"},
                            "geometry": {"type": "LineString", "coordinates": [[-109.52, 38.58], [-109.51, 38.585]]},
                        }
                    ],
                }
            ),
            (BLM_GTLF_ROADS_URL, 0): _FakeResponse(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"ROUTE_NAME": "Shafer Trail Rd", "PLAN_ASSET_CLASS": "Primitive"},
                            "geometry": {"type": "LineString", "coordinates": [[-109.62, 38.48], [-109.61, 38.49]]},
                        }
                    ],
                }
            ),
        }
    )

    fc = fetch_trails_and_fire_roads(bbox, session=sess)
    trail_names = {f["properties"]["name"] for f in fc["features"] if f["properties"]["kind"] == "trail"}
    assert "Whole Enchilada" in trail_names
    assert "Dead Horse Rim Trail" in trail_names
    assert "Delicate Arch Trail" in trail_names
    assert "Slickrock Bike Trail" in trail_names
    # Deduplicated: Whole Enchilada appears once (from USFS)
    we_feats = [f for f in fc["features"] if f["properties"]["name"] == "Whole Enchilada"]
    assert len(we_feats) == 1
    assert "Motorcycle" in we_feats[0]["properties"]["allowed_terra_use"]
    assert we_feats[0]["properties"]["open_season"] == "05/01-11/15"
    assert we_feats[0]["properties"]["dispersed_camping"] == "300 ft corridor"

    # Bulk DuckDB reader from cached GeoJSON/Parquet without 20k cap
    bulk_dir = tmp_path / "bulk_trails"
    bulk_dir.mkdir()
    usfs_pq = bulk_dir / "usfs_trails.parquet"
    con = duckdb.connect()
    con.execute(
        f"""
        COPY (
            SELECT 'Bulk Ridge Trail' AS TRAIL_NAME, 'TR900' AS TRAIL_NO, '3' AS TRAIL_CLASS,
                   'NAT' AS TRAIL_SURFACE, 'Hiker/Pedestrian' AS ALLOWED_TERRA_USE,
                   'LINESTRING(-109.56 38.52, -109.54 38.53)' AS wkt
        ) TO '{usfs_pq.as_posix()}' (FORMAT PARQUET)
        """
    )
    con.close()
    bulk_fc = fetch_trails_bulk(bbox, bulk_dir)
    assert bulk_fc["metadata"]["trail_count"] == 1
    assert bulk_fc["features"][0]["properties"]["name"] == "Bulk Ridge Trail"

    # Stage 1A regression: DuckDB ST_Read auto-detects "Shape" geometry column in GPKG/GDB
    shape_dir = tmp_path / "bulk_shape_gpkg"
    shape_dir.mkdir()
    shape_gpkg = shape_dir / "usfs_trails_shape.gpkg"
    con_s = duckdb.connect()
    try:
        try:
            con_s.execute("LOAD spatial;")
        except Exception:
            con_s.execute("INSTALL spatial; LOAD spatial;")
        con_s.execute(
            f"""
            COPY (
                SELECT
                    'Art Loeb Shape Trail' AS TRAIL_NAME,
                    'TR146' AS TRAIL_NO,
                    '3' AS TRAIL_CLASS,
                    'NAT' AS TRAIL_SURFACE,
                    'Hiker/Pedestrian' AS ALLOWED_TERRA_USE,
                    ST_GeomFromText('LINESTRING(-109.56 38.52, -109.54 38.53)') AS Shape
            ) TO '{shape_gpkg.as_posix()}' (FORMAT GDAL, DRIVER 'GPKG')
            """
        )
    finally:
        con_s.close()
    shape_fc = fetch_trails_bulk(bbox, shape_dir)
    assert shape_fc["metadata"]["trail_count"] == 1
    assert shape_fc["features"][0]["properties"]["name"] == "Art Loeb Shape Trail"
    assert shape_fc["features"][0]["properties"]["allowed_terra_use"] == "Hiker/Pedestrian"

    # Also verify zipped `.gpkg.zip` extraction in fetch_trails_bulk
    import zipfile

    zip_dir = tmp_path / "bulk_shape_zip"
    zip_dir.mkdir()
    with zipfile.ZipFile(zip_dir / "usfs_trails.gpkg.zip", "w") as zf:
        zf.write(shape_gpkg, arcname=shape_gpkg.name)
    zfc = fetch_trails_bulk(bbox, zip_dir)
    assert zfc["metadata"]["trail_count"] == 1
    assert zfc["features"][0]["properties"]["name"] == "Art Loeb Shape Trail"


def test_up17_trails_graph_dem_elevation_gain_and_grade(tmp_path: Path) -> None:
    """UP-17: build_trails_graph(fc, dem_path=...) computes gain_m, loss_m, max_grade_pct, min/max elev."""
    import rasterio
    from rasterio.transform import from_bounds
    from terrazim.zim.trails_pack import build_trails_graph

    dem_path = tmp_path / "slope_dem.tif"
    # Create a smooth west->east ramp from 1000m to 1400m across bbox
    arr = np.tile(np.linspace(1000.0, 1400.0, 64, dtype=np.float32), (64, 1))
    transform = from_bounds(-109.60, 38.50, -109.50, 38.60, 64, 64)
    with rasterio.open(
        dem_path,
        "w",
        driver="GTiff",
        height=64,
        width=64,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
    ) as dst:
        dst.write(arr, 1)

    fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-109.58, 38.55], [-109.52, 38.55]]},
                "properties": {"name": "Ramp Trail", "kind": "trail", "source": "USFS"},
            }
        ],
    }
    graph = build_trails_graph(fc, dem_path=dem_path)
    assert len(graph["edges"]) == 1
    edge = graph["edges"][0]
    assert len(edge) >= 6
    elev_meta = edge[5]
    assert elev_meta["gain_m"] > 150.0
    assert elev_meta["loss_m"] == 0.0
    assert elev_meta["max_grade_pct"] > 0.0
    assert elev_meta["max_elev_m"] > elev_meta["min_elev_m"]


def test_up18_osm_trails_tag_preservation_and_odbl_isolation(tmp_path: Path) -> None:
    """UP-18: OSM trails preserve sac_scale/trail_visibility/mtb:scale/osmc:symbol and enforce ODbL pack isolation."""
    from terrazim.fetch.trails_osm import extract_osm_trails_from_geojsonseq

    seq_text = (
        '\x1e{"type":"Feature","id":"way/501","geometry":{"type":"LineString","coordinates":[[-109.55,38.55],[-109.54,38.56]]},'
        '"properties":{"highway":"path","name":"Porcupine Singletrack","sac_scale":"mountain_hiking",'
        '"trail_visibility":"good","mtb:scale":"3","osmc:symbol":"red:white:red_bar","surface":"rock",'
        '"incline":"12%","4wd_only":"no","seasonal":"summer","route":"mtb"}}\n'
    )
    osm_fc = extract_osm_trails_from_geojsonseq(seq_text)
    assert osm_fc["metadata"]["trail_count"] == 1
    props = osm_fc["features"][0]["properties"]
    assert props["sac_scale"] == "mountain_hiking"
    assert props["trail_visibility"] == "good"
    assert props["mtb_scale"] == "3"
    assert props["osmc_symbol"] == "red:white:red_bar"
    assert props["surface"] == "rock"
    assert props["incline"] == "12%"
    assert props["seasonal"] == "summer"
    assert props["license_class"] == "odbl_1_0"

    # Cross-contamination MUST raise ValueError
    with pytest.raises(ValueError, match="ODbL"):
        build_trails_zim(
            "us-ut-moab",
            trails_data=osm_fc,
            pack_kind="fed",
            zim_path=tmp_path / "bad_fed.zim",
        )

    # Valid OSM trails pack succeeds with ODbL metadata & .zim.idx
    osm_zim = tmp_path / "nosignal_trails_osm_us-ut-moab_2026-12.zim"
    res = build_trails_zim(
        "us-ut-moab",
        trails_data=osm_fc,
        pack_kind="osm",
        zim_path=osm_zim,
        data_only=True,
        write_idx=True,
    )
    assert osm_zim.is_file()
    assert Path(f"{osm_zim}.idx").is_file()
    assert res["pack_kind"] == "osm"
    arc = Archive(str(osm_zim))
    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["packKind"] == "osm"
    assert cfg["licenseClass"] == "odbl_1_0"
