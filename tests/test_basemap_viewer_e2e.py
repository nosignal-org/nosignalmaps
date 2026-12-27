"""Playwright E2E acceptance & regression tests for Global Base Map ZIM viewer compositing."""

from __future__ import annotations

import io
import json
from pathlib import Path
import threading
import zipfile

from click.testing import CliRunner
from libzim.reader import Archive
import mercantile
import numpy as np
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright
import pytest

from tests.test_streetzim_mvt_drape import build_sample_openmaptiles_pbf
from terrazim.cli import main as cli_main
from terrazim.config import VIEWER_DIR
from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.zim.imagery_pack import build_imagery_zim
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.trails_pack import build_trails_zim
from terrazim.zim.viewer_pack import pack_viewer_zim
from terrazim.zim.zim_index import build_zim_spatial_index

ROOT = Path(__file__).resolve().parents[1]
YOSEMITE_BBOX = (-119.65, 37.71, -119.54, 37.76)


def _encode_terrain_rgb_webp(elev_m: float) -> bytes:
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    encoded = int(round((elev_m + 10000.0) * 10.0))
    arr[..., 0] = (encoded >> 16) & 0xFF
    arr[..., 1] = (encoded >> 8) & 0xFF
    arr[..., 2] = encoded & 0xFF
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def _solid_webp(color: tuple[int, int, int]) -> bytes:
    arr = np.full((256, 256, 3), color, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", quality=78)
    return buf.getvalue()


def _build_synthetic_basemap_zim(
    downloads_dir: Path,
    work_dir: Path,
    *,
    tier: str = "hybrid",
    max_zoom: int = 2,
) -> Path:
    bm_tiles = work_dir / f"bm_tiles_{tier}"
    bm_webp = _solid_webp((22, 46, 72))
    for z in range(0, max_zoom + 1):
        n = 1 << z
        for x in range(n):
            for y in range(n):
                p = bm_tiles / str(z) / str(x) / f"{y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(bm_webp)

    vec_dir = work_dir / f"bm_vectors_{tier}"
    vec_dir.mkdir(parents=True, exist_ok=True)
    (vec_dir / "basemap_vectors.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"layer": "country", "name": "France", "scalerank": 1},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[-4.0, 42.0], [8.0, 42.0], [8.0, 51.0], [-4.0, 51.0], [-4.0, 42.0]]],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"layer": "highway", "name": "A6", "scalerank": 2},
                        "geometry": {"type": "LineString", "coordinates": [[2.2, 48.7], [4.8, 45.7]]},
                    },
                    {
                        "type": "Feature",
                        "properties": {"layer": "city", "name": "Paris", "scalerank": 0},
                        "geometry": {"type": "Point", "coordinates": [2.3522, 48.8566]},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    out_zim = downloads_dir / "openmapzim_world_base.zim"
    args = [
        "build-basemap",
        "--tier",
        tier,
        "--min-zoom",
        "0",
        "--max-zoom",
        str(max_zoom),
        "--tiles-dir",
        str(bm_tiles),
        "--vectors-dir",
        str(vec_dir),
        "--dist-dir",
        str(work_dir / f"bm_dist_{tier}"),
        "--output",
        str(out_zim),
        "--workers",
        "1",
    ]
    if tier == "hybrid":
        dem_dir = work_dir / f"bm_dem_{tier}"
        dem_webp = _encode_terrain_rgb_webp(250.0)
        for z in range(0, max_zoom + 1):
            n = 1 << z
            for x in range(n):
                for y in range(n):
                    dp = dem_dir / str(z) / str(x) / f"{y}.webp"
                    dp.parent.mkdir(parents=True, exist_ok=True)
                    dp.write_bytes(dem_webp)
        args.extend(["--dem-tiles-dir", str(dem_dir)])

    runner = CliRunner()
    res = runner.invoke(cli_main, args)
    assert res.exit_code == 0, res.output
    return out_zim


def _setup_multi_zim_catalog(tmp_path: Path, *, basemap_tier: str = "hybrid") -> tuple[Path, Path]:
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True)

    # 1. Viewer ZIM (< 1.5 MB)
    pack_viewer_zim(VIEWER_DIR / "dist", downloads_dir / "openmapzim_viewer.zim", workers=1)

    # 2. Global Basemap ZIM
    _build_synthetic_basemap_zim(downloads_dir, tmp_path, tier=basemap_tier, max_zoom=2)

    # 3. Regional Yosemite TerraZIM (elev = 1800 m so it clearly dominates 250 m hybrid basemap DEM)
    tiles_dir = tmp_path / "terrain_tiles"
    yosemite_dem = _encode_terrain_rgb_webp(1800.0)
    for tier_dir, zooms in (("terrain-base", (12, 13)), ("terrain-lidar", (14,)), ("terrain-30m-compare", (14,))):
        for z in zooms:
            for t in mercantile.tiles(*YOSEMITE_BBOX, [z]):
                tp = tiles_dir / tier_dir / str(z) / str(t.x) / f"{t.y}.webp"
                tp.parent.mkdir(parents=True, exist_ok=True)
                tp.write_bytes(yosemite_dem)

    data_dir = tmp_path / "terrain_data"
    data_dir.mkdir()
    (data_dir / "backcountry_pois.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "El Capitan", "kind": "peak", "elev_m": 2307},
                        "geometry": {"type": "Point", "coordinates": [-119.6377, 37.7341]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    terrain_cfg = {
        "schema": "terrazim.map-config.v1",
        "project": "terrazim",
        "region": "us-ca-yosemite",
        "title": "TerraZIM Yosemite 1m LiDAR",
        "bounds": list(YOSEMITE_BBOX),
        "center": [-119.585, 37.738],
        "zoom": 13.5,
        "minZoom": 12,
        "maxZoom": 16,
        "lidarMinZoom": 14,
        "lidarMaxZoom": 14,
        "baseMaxZoom": 13,
        "dataOnly": True,
        "sources": {
            "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
            "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
            "terrainCompare30m": "tiles/terrain-30m-compare/{z}/{x}/{y}.webp",
            "backcountryPois": "data/backcountry_pois.geojson",
        },
    }
    terrain_zim = downloads_dir / "terrazim_us-ca-yosemite.zim"
    pack_zim_archive(
        terrain_zim,
        ZimMetadata(name="terrazim_us-ca-yosemite", title="Yosemite 1m LiDAR"),
        terrain_base_dir=tiles_dir / "terrain-base",
        terrain_lidar_dir=tiles_dir / "terrain-lidar",
        terrain_compare_dir=tiles_dir / "terrain-30m-compare",
        data_dir=data_dir,
        map_config=terrain_cfg,
        data_only=True,
        workers=1,
    )
    build_zim_spatial_index(terrain_zim)

    # 4. Trails ZIM
    build_trails_zim(
        "us-ca-yosemite",
        dist_dir=tmp_path / "trails_dist",
        zim_path=downloads_dir / "terrazim_trails_us-ca-yosemite.zim",
        trails_data={
            "type": "FeatureCollection",
            "metadata": {"trail_count": 1, "fire_road_count": 0, "highway_count": 0},
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Valley Loop Trail", "ref": "TR01", "kind": "trail", "source": "USFS"},
                    "geometry": {"type": "LineString", "coordinates": [[-119.605, 37.738], [-119.585, 37.738]]},
                }
            ],
        },
        data_only=True,
    )

    # 5. Imagery ZIM
    img_tiles = tmp_path / "imagery_tiles"
    img_webp = _solid_webp((44, 108, 66))
    for z in (12, 13, 14):
        for t in mercantile.tiles(*YOSEMITE_BBOX, [z]):
            ip = img_tiles / str(z) / str(t.x) / f"{t.y}.webp"
            ip.parent.mkdir(parents=True, exist_ok=True)
            ip.write_bytes(img_webp)
    build_imagery_zim(
        "us-ca-yosemite",
        bbox=YOSEMITE_BBOX,
        dist_dir=tmp_path / "imagery_dist",
        zim_path=downloads_dir / "terrazim_imagery_us-ca-yosemite.zim",
        tiles_dir=img_tiles,
        min_zoom=12,
        max_zoom=14,
        data_only=True,
    )

    # 6. StreetZIM MVT sibling ZIM
    vtiles = tmp_path / "streetzim_tiles"
    pbf = build_sample_openmaptiles_pbf()
    for z in (12, 13, 14):
        for t in mercantile.tiles(*YOSEMITE_BBOX, [z]):
            sp = vtiles / str(z) / str(t.x) / f"{t.y}.pbf"
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_bytes(pbf)
    pack_zim_archive(
        downloads_dir / "streetzim_us_ca.zim",
        ZimMetadata(name="streetzim_us_ca", title="StreetZIM Yosemite"),
        vector_tiles_dir=vtiles,
        map_config={
            "schema": "streetzim.map-config.v1",
            "project": "streetzim",
            "title": "StreetZIM Yosemite Vectors",
            "region": "us-ca-yosemite",
            "bounds": list(YOSEMITE_BBOX),
            "center": [-119.585, 37.738],
            "minZoom": 12,
            "maxZoom": 14,
            "dataOnly": True,
            "sources": {"vector": "tiles/{z}/{x}/{y}.pbf"},
        },
        data_only=True,
        workers=1,
    )
    return downloads_dir, tiles_dir


def _assert_bottom_of_stack_z_order(layer_order: list[str]) -> None:
    assert "bg-dark" in layer_order
    bg_idx = layer_order.index("bg-dark")
    bm_indices = [i for i, lid in enumerate(layer_order) if lid.startswith("terrazim-basemap-")]
    assert len(bm_indices) >= 2, f"Expected basemap raster + vector layers, got {layer_order}"
    assert min(bm_indices) == bg_idx + 1
    assert max(bm_indices) - min(bm_indices) + 1 == len(bm_indices), "Basemap layers must be contiguous after bg-dark"

    max_bm = max(bm_indices)
    above_prefixes = (
        "terrazim-relief-layer",
        "terrazim-imagery-layer",
        "terrazim-trails-",
        "streetzim-",
    )
    for idx, lid in enumerate(layer_order):
        if lid == "terrazim-relief-layer" or lid.startswith(above_prefixes):
            assert idx > max_bm, f"Expected {lid} (idx={idx}) above all basemap layers (max_bm={max_bm})"


def test_viewer_dist_budget_and_site_mesh_isolation() -> None:
    viewer_dist = VIEWER_DIR / "dist"
    assert (viewer_dist / "index.html").is_file(), "viewer/dist must be built before E2E"
    dist_bytes = sum(p.stat().st_size for p in viewer_dist.rglob("*") if p.is_file())
    assert dist_bytes < 3_145_728, f"viewer/dist size {dist_bytes} >= 3,145,728 B"
    assert (ROOT / "site" / "mesh" / "index.html").is_file()
    # Ensure site/mesh operator dashboard files are never bundled into viewer/dist
    viewer_rel_paths = [p.relative_to(viewer_dist).as_posix().lower() for p in viewer_dist.rglob("*") if p.is_file()]
    assert not any("mesh" in rel for rel in viewer_rel_paths)


def test_basemap_viewer_compositing_z_order_globe_dem_and_global_slicer_e2e(tmp_path: Path) -> None:
    downloads_dir, tiles_dir = _setup_multi_zim_catalog(tmp_path, basemap_tier="hybrid")
    cfg = MissionServerConfig(
        tiles_dir=tiles_dir,
        viewer_dir=VIEWER_DIR / "dist",
        downloads_dir=downloads_dir,
        cache_dir=tmp_path / "cache",
        max_tiles=250,
        max_bullseye_tiles=25000,
        workers=1,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        base_url = f"http://127.0.0.1:{port}"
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
            context = browser.new_context(viewport={"width": 1280, "height": 840}, accept_downloads=True)
            page: Page = context.new_page()

            def intercept_route(route: Route) -> None:
                url = route.request.url
                if url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:")):
                    route.continue_()
                else:
                    external_requests.append(url)
                    route.abort()

            page.route("**/*", intercept_route)
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"{base_url}/content/openmapzim_viewer/index.html", wait_until="load")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

            # 1. Layer Composer entry + getBasemapInfo()
            entries = page.evaluate("() => window.__TERRAZIM_DEMO__.getCatalogEntries()")
            bm_entry = next((e for e in entries if e["layerKind"] == "basemap"), None)
            assert bm_entry is not None, f"Expected basemap entry in catalog: {entries}"
            assert page.get_by_test_id("composer-layer-openmapzim_world_base").is_visible()

            bm_info = page.evaluate("() => window.__TERRAZIM_DEMO__.getBasemapInfo()")
            assert bm_info["loaded"] is True
            assert bm_info["active"] is True
            assert bm_info["tier"] == "hybrid"

            # 2. Bottom-of-stack z-order initially AND after toggling regional TerraZIM off/on
            initial_order = page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerOrder()")
            _assert_bottom_of_stack_z_order(initial_order)

            page.get_by_test_id("composer-layer-terrazim_us-ca-yosemite").uncheck()
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
            # Hybrid basemap keeps global 3D terrain active even with 0 regional TerraZIM packs active
            page.evaluate("() => window.__TERRAZIM_DEMO__.setPitch(45, 0, [2.35, 48.85], 4)")
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getTerrain() !== null") is True

            page.get_by_test_id("composer-layer-terrazim_us-ca-yosemite").check()
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
            rebuilt_order = page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerOrder()")
            _assert_bottom_of_stack_z_order(rebuilt_order)

            # 3. Focus on basemap pans camera without clobbering regional TerraZIM context
            active_url_before = page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveTerrainBaseUrl()")
            region_before = page.evaluate("() => window.__TERRAZIM_DEMO__.getRegionInfo().region")
            page.get_by_test_id("composer-focus-openmapzim_world_base").click()
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getActiveTerrainBaseUrl()") == active_url_before
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.getRegionInfo().region") == region_before
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getZoom()") < 10.0

            # 4. z0-z19 zoom range in BOTH Mercator and 3D Globe modes
            for proj in ("mercator", "globe"):
                actual_proj = page.evaluate("([p]) => window.__TERRAZIM_DEMO__.setProjection(p)", [proj])
                assert actual_proj == proj
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getMinZoom()") == 0
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getMaxZoom()") >= 19
                page.evaluate("() => window.__TERRAZIM_DEMO__.map.jumpTo({ zoom: 0, pitch: 0 })")
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getZoom()") <= 1.0
                page.evaluate("() => window.__TERRAZIM_DEMO__.map.jumpTo({ zoom: 19 })")
                assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getZoom()") >= 18.9
            page.evaluate("() => window.__TERRAZIM_DEMO__.setProjection('mercator')")

            # 5. Hybrid basemap DEM outside regional parks (~250m) vs regional Yosemite DEM (>1200m)
            trk = page.evaluate("() => window.__TERRAZIM_DEMO__.createPersonalTrack('Global vs Local DEM')")
            trk = page.evaluate(
                "([id]) => window.__TERRAZIM_DEMO__.addPersonalTrackPoint(id, 2.35, 48.85)",
                [trk["id"]],
            )
            trk = page.evaluate(
                "([id]) => window.__TERRAZIM_DEMO__.addPersonalTrackPoint(id, -119.585, 37.738)",
                [trk["id"]],
            )
            europe_elev = trk["points"][0]["elevM"]
            yos_elev = trk["points"][1]["elevM"]
            assert europe_elev is not None and 150.0 <= europe_elev <= 350.0, f"Unexpected Europe elev: {europe_elev}"
            assert yos_elev is not None and yos_elev > 1200.0, f"Regional Yosemite DEM did not win: {yos_elev}"

            # 6. Mission Slicer "Use Current View" + PACE Bullseye pin anywhere on global basemap
            page.get_by_test_id("btn-mission-pack").click()
            page.evaluate(
                "() => window.__TERRAZIM_DEMO__.map.fitBounds([[-5, 35], [5, 45]], { padding: 0, duration: 0 })"
            )
            page.locator("#btn-mission-use-view").click()
            page.wait_for_function(
                "() => { const p = window.__TERRAZIM_DEMO__.getMissionSlicePayload(); "
                "return p.polygon && p.polygon[0][0] > -20 && p.polygon[0][0] < 20; }",
                timeout=10000,
            )
            bbox_payload = page.evaluate("() => window.__TERRAZIM_DEMO__.getMissionSlicePayload()")
            assert "basemap" in (bbox_payload.get("layers") or [])
            lons = [pt[0] for pt in bbox_payload["polygon"]]
            lats = [pt[1] for pt in bbox_payload["polygon"]]
            assert min(lons) > -20.0 and max(lons) < 20.0, f"AOI clamped to Yosemite unexpectedly: {bbox_payload['polygon']}"
            assert min(lats) > 25.0 and max(lats) < 55.0

            # Place Bullseye pin outside Yosemite (Paris) and slice via backend
            page.locator("#chk-bullseye-mode").check()
            page.evaluate(
                "() => window.__TERRAZIM_DEMO__.getBullseyeController().addPin(2.35, 48.85, 'primary', 'Paris HQ')"
            )
            page.get_by_test_id("chk-mission-bundle-viewer").uncheck()
            be_payload = page.evaluate("() => window.__TERRAZIM_DEMO__.getMissionSlicePayload()")
            assert "basemap" in (be_payload.get("layers") or [])
            assert be_payload["locations"][0]["lon"] == pytest.approx(2.35, abs=0.01)
            assert be_payload["locations"][0]["lat"] == pytest.approx(48.85, abs=0.01)

            with page.expect_download() as dl_info:
                page.get_by_test_id("btn-mission-slice").click()
            dl_path = tmp_path / "basemap_bullseye.zip"
            dl_info.value.save_as(str(dl_path))
            with zipfile.ZipFile(dl_path, "r") as zf:
                zname = next(n for n in zf.namelist() if n.endswith(".zim"))
                sliced_zim = tmp_path / "sliced_basemap_e2e.zim"
                sliced_zim.write_bytes(zf.read(zname))
                s_arc = Archive(str(sliced_zim))
                s_paths = [s_arc.get_entry_by_id(i).path for i in range(s_arc.all_entry_count)]
                assert any(path.startswith("tiles/basemap/") for path in s_paths)

            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()

    assert external_requests == [], f"External requests detected: {external_requests}"
    assert console_errors == [], f"Console errors detected: {console_errors}"
    assert page_errors == [], f"Page errors detected: {page_errors}"


def test_basemap_only_catalog_boots_globally_without_regional_packs(tmp_path: Path) -> None:
    downloads_dir = tmp_path / "downloads_only"
    downloads_dir.mkdir(parents=True)
    pack_viewer_zim(VIEWER_DIR / "dist", downloads_dir / "openmapzim_viewer.zim", workers=1)
    _build_synthetic_basemap_zim(downloads_dir, tmp_path, tier="relief", max_zoom=1)

    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "empty_tiles",
        viewer_dir=VIEWER_DIR / "dist",
        downloads_dir=downloads_dir,
        cache_dir=tmp_path / "cache",
        workers=1,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    external_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--enable-webgl", "--ignore-gpu-blocklist", "--use-gl=angle", "--use-angle=swiftshader"],
            )
            page = browser.new_context(viewport={"width": 1280, "height": 840}).new_page()
            page.route(
                "**/*",
                lambda r: r.continue_()
                if r.request.url.startswith(("http://127.0.0.1:", "http://localhost:", "data:", "blob:"))
                else (external_requests.append(r.request.url), r.abort()),
            )
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(f"http://127.0.0.1:{port}/content/openmapzim_viewer/index.html", wait_until="load")
            page.wait_for_function("() => Boolean(window.__TERRAZIM_DEMO__)", timeout=15000)
            page.evaluate("() => window.__TERRAZIM_DEMO__.ready()")

            bm_info = page.evaluate("() => window.__TERRAZIM_DEMO__.getBasemapInfo()")
            assert bm_info["loaded"] is True
            assert bm_info["active"] is True
            assert bm_info["tier"] == "relief"
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getMinZoom()") == 0
            assert page.evaluate("() => window.__TERRAZIM_DEMO__.map.getMaxZoom()") >= 19
            order = page.evaluate("() => window.__TERRAZIM_DEMO__.getLayerOrder()")
            assert any(lid.startswith("terrazim-basemap-") for lid in order)
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()

    assert external_requests == []
    assert console_errors == []
    assert page_errors == []
