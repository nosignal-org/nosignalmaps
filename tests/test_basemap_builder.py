"""Offline black-box acceptance & regression tests for Global Base Map ZIM."""

from __future__ import annotations

import ast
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
import pytest
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_bounds
import requests

from tests.test_streetzim_mvt_drape import build_sample_openmaptiles_pbf
from terrazim.cli import main as cli_main
from terrazim.mesh.inventory import _infer_project
from terrazim.mission.bullseye import build_bullseye_package, estimate_bullseye_slice
from terrazim.mission.server import MissionServerConfig, create_mission_server
from terrazim.mission.slicer import build_tak_mission_package, estimate_mission_package
from terrazim.zim.viewer_pack import MAX_DATA_ONLY_STUB_BYTES
from terrazim.zim.zim_index import read_tile_by_zim_index

ROOT = Path(__file__).resolve().parents[1]
GLOBAL_BOUNDS = [-180.0, -85.0511, 180.0, 85.0511]


def _make_webp_bytes(color: tuple[int, int, int] = (20, 48, 82), *, uniform: bool = True, seed: int = 7) -> bytes:
    if uniform:
        arr = np.full((256, 256, 3), color, dtype=np.uint8)
    else:
        rng = np.random.default_rng(seed)
        arr = rng.integers(20, 220, size=(256, 256, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", quality=75)
    return buf.getvalue()


def _make_jpeg_bytes(color: tuple[int, int, int] = (46, 104, 62)) -> bytes:
    arr = np.full((256, 256, 3), color, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_terrain_rgb_webp(elev_m: float = 250.0) -> bytes:
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    encoded = int(round((elev_m + 10000.0) * 10.0))
    arr[..., 0] = (encoded >> 16) & 0xFF
    arr[..., 1] = (encoded >> 8) & 0xFF
    arr[..., 2] = encoded & 0xFF
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", lossless=True)
    return buf.getvalue()


def _make_terrarium_png(elev_m: float = 1500.0) -> bytes:
    # Terrarium encoding: elev_m = (R * 256 + G + B / 256) - 32768
    val = elev_m + 32768.0
    r = int(val // 256) & 0xFF
    g = int(val % 256) & 0xFF
    b = int(round((val - int(val)) * 256)) & 0xFF
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    arr[..., 0] = r
    arr[..., 1] = g
    arr[..., 2] = b
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def _decode_terrain_rgb_mean_m(webp_bytes: bytes) -> float:
    rgb = np.asarray(Image.open(io.BytesIO(webp_bytes)).convert("RGB"), dtype=np.float64)
    elev = -10000.0 + (rgb[..., 0] * 65536.0 + rgb[..., 1] * 256.0 + rgb[..., 2]) * 0.1
    return float(np.mean(elev))


def _make_ne_relief_zip_bytes() -> bytes:
    arr = np.zeros((3, 32, 64), dtype=np.uint8)
    arr[0] = 64
    arr[1] = 128
    arr[2] = 96
    with rasterio.MemoryFile() as memfile:
        with memfile.open(
            driver="GTiff",
            height=32,
            width=64,
            count=3,
            dtype="uint8",
            crs=CRS.from_epsg(4326),
            transform=from_bounds(-180.0, -90.0, 180.0, 90.0, 64, 32),
        ) as dst:
            dst.write(arr)
        tif_bytes = memfile.read()
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("NE1_50M_SR_W.tif", tif_bytes)
    return zbuf.getvalue()


def _sample_basemap_geojson() -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"layer": "country", "name": "France", "scalerank": 1, "extra_unused": "drop_me"},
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


def _stage_mock_basemap_tiles(tiles_dir: Path, *, max_zoom: int = 2) -> tuple[bytes, tuple[int, int, int]]:
    uniform_ocean = _make_webp_bytes((12, 34, 62), uniform=True)
    land_tile = _make_webp_bytes(uniform=False, seed=42)
    paris_tile = mercantile.tile(2.35, 48.85, max_zoom)
    for z in range(0, max_zoom + 1):
        n = 1 << z
        for x in range(n):
            for y in range(n):
                p = tiles_dir / str(z) / str(x) / f"{y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                if z == max_zoom and (x, y) == (paris_tile.x, paris_tile.y):
                    p.write_bytes(land_tile)
                else:
                    p.write_bytes(uniform_ocean)
    return uniform_ocean, (paris_tile.z, paris_tile.x, paris_tile.y)


def _iter_zim_paths(arc: Archive) -> list[str]:
    return [arc.get_entry_by_id(i).path for i in range(arc.all_entry_count)]


def _assert_common_basemap_zim_invariants(
    zim_path: Path,
    *,
    expected_tier: str,
    expected_max_zoom: int,
) -> tuple[Archive, dict]:
    assert zim_path.is_file()
    idx_path = Path(f"{zim_path}.idx")
    assert idx_path.is_file(), f"Expected sidecar index {idx_path}"

    arc = Archive(str(zim_path))
    assert arc.main_entry.get_item().path == "index.html"
    stub_html = bytes(arc.get_entry_by_path("index.html").get_item().content)
    assert len(stub_html) < MAX_DATA_ONLY_STUB_BYTES
    assert arc.article_count == 1  # FRONT_ARTICLE == True ONLY on index.html

    paths = _iter_zim_paths(arc)
    assert not any(p.lower().endswith(".pmtiles") for p in paths), "Zero .pmtiles allowed in ZIM"
    assert not any(p.startswith("assets/") for p in paths), "data-only ZIM must not bundle viewer assets"

    assert arc.has_entry_by_path("map-config.json")
    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "openmapzim.basemap-config.v1"
    assert cfg["project"] == "basemap"
    assert cfg["layerKind"] == "basemap"
    assert cfg["tier"] == expected_tier
    assert cfg["dataOnly"] is True
    assert cfg["bounds"] == pytest.approx(GLOBAL_BOUNDS)
    assert cfg["minZoom"] == 0
    assert cfg["maxZoom"] == expected_max_zoom
    assert cfg["sources"]["basemap"] == "tiles/basemap/{z}/{x}/{y}.webp"
    assert cfg["sources"]["basemapVectors"] == "data/basemap_vectors.geojson"

    # Verify uncompressed (.webp) cluster offsets in .zim.idx resolve cleanly
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    basemap_tiles_idx = idx_data.get("tiers", {}).get("basemap", {})
    assert len(basemap_tiles_idx) > 0
    sample_key = next(iter(basemap_tiles_idx.keys()))
    sz, sx, sy = (int(v) for v in sample_key.split("/"))
    raw_tile = read_tile_by_zim_index(zim_path, idx_data, "basemap", sz, sx, sy)
    assert raw_tile is not None and raw_tile.startswith(b"RIFF")

    return arc, cfg


def test_zero_top_level_rasterio_imports() -> None:
    """Ensure mission/mesh/pack modules never import rasterio and basemap fetcher lazy-imports it only."""
    strict_no_rasterio = [
        ROOT / "terrazim" / "zim" / "basemap_pack.py",
        ROOT / "terrazim" / "mission" / "bullseye.py",
        ROOT / "terrazim" / "mission" / "slicer.py",
        ROOT / "terrazim" / "mesh" / "inventory.py",
    ]
    forbidden = {"gdal", "osgeo", "rasterio", "pyproj", "fiona"}
    for path in strict_no_rasterio:
        assert path.is_file(), f"Expected module to exist: {path}"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0].lower())
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0].lower())
        assert not (imported & forbidden), f"{path.name} imported forbidden GIS libs: {imported & forbidden}"

    fetcher_path = ROOT / "terrazim" / "fetch" / "basemap.py"
    assert fetcher_path.is_file()
    fetcher_tree = ast.parse(fetcher_path.read_text(encoding="utf-8"))
    top_level_imports: set[str] = set()
    for node in fetcher_tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_level_imports.add(alias.name.split(".")[0].lower())
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_level_imports.add(node.module.split(".")[0].lower())
    assert "rasterio" not in top_level_imports, "terrazim.fetch.basemap must NOT import rasterio at top level"


def test_infer_project_and_catalog_basemap_classification(tmp_path: Path) -> None:
    assert _infer_project("openmapzim_world_base.zim") == "basemap"
    assert _infer_project("openmapzim_basemap_relief.zim") == "basemap"
    assert _infer_project("world_basemap.zim") == "basemap"

    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir(parents=True)
    tiles_dir = tmp_path / "staged_tiles"
    _stage_mock_basemap_tiles(tiles_dir, max_zoom=1)
    vec_dir = tmp_path / "staged_vectors"
    vec_dir.mkdir()
    (vec_dir / "basemap_vectors.geojson").write_text(json.dumps(_sample_basemap_geojson()), encoding="utf-8")

    out_zim = dl_dir / "openmapzim_world_base.zim"
    runner = CliRunner()
    res = runner.invoke(
        cli_main,
        [
            "build-basemap",
            "--tier",
            "relief",
            "--max-zoom",
            "1",
            "--tiles-dir",
            str(tiles_dir),
            "--vectors-dir",
            str(vec_dir),
            "--dist-dir",
            str(tmp_path / "dist_basemap"),
            "--output",
            str(out_zim),
            "--workers",
            "1",
        ],
    )
    assert res.exit_code == 0, res.output

    cfg = MissionServerConfig(
        tiles_dir=tmp_path / "empty_tiles",
        downloads_dir=dl_dir,
        cache_dir=tmp_path / "cache",
        workers=1,
    )
    srv = create_mission_server("127.0.0.1", 0, config=cfg)
    port = srv.server_address[1]
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    try:
        cat = requests.get(f"http://127.0.0.1:{port}/api/catalog.json", timeout=5).json()
        packs = {p["filename"]: p for p in cat["packs"]}
        assert "openmapzim_world_base.zim" in packs
        bm = packs["openmapzim_world_base.zim"]
        assert bm["project"] == "basemap"
        assert bm.get("layerKind", bm["project"]) == "basemap"
        assert bm["data_only"] is True
        assert bm["idx_url"] == "/downloads/openmapzim_world_base.zim.idx"
        assert bm["bounds"] == pytest.approx(GLOBAL_BOUNDS)

        mc = requests.get(f"http://127.0.0.1:{port}/content/openmapzim_world_base/map-config.json", timeout=5).json()
        assert mc["layerKind"] == "basemap"
        assert mc["project"] == "basemap"
    finally:
        srv.shutdown()
        srv.server_close()


def test_build_basemap_cli_relief_prestaged_and_tile_aliaser(tmp_path: Path) -> None:
    tiles_dir = tmp_path / "tiles"
    uniform_ocean, _ = _stage_mock_basemap_tiles(tiles_dir, max_zoom=2)
    vec_dir = tmp_path / "vectors"
    vec_dir.mkdir()
    (vec_dir / "basemap_vectors.geojson").write_text(json.dumps(_sample_basemap_geojson()), encoding="utf-8")

    out_zim = tmp_path / "openmapzim_world_base.zim"
    runner = CliRunner()
    res = runner.invoke(
        cli_main,
        [
            "build-basemap",
            "--tier",
            "relief",
            "--min-zoom",
            "0",
            "--max-zoom",
            "2",
            "--tiles-dir",
            str(tiles_dir),
            "--vectors-dir",
            str(vec_dir),
            "--dist-dir",
            str(tmp_path / "dist_basemap"),
            "--output",
            str(out_zim),
            "--data-only",
            "--workers",
            "1",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["tier"] == "relief"
    assert payload["data_only"] is True
    assert payload["counts"]["raster_tiles"] == 1 + 4 + 16
    assert payload["tile_alias"]["aliased_tiles"] >= 1

    arc, cfg = _assert_common_basemap_zim_invariants(out_zim, expected_tier="relief", expected_max_zoom=2)
    assert "terrainBase" not in cfg["sources"]
    assert "basemapMvt" not in cfg["sources"]

    # Verify uniform ocean tiles deduplicated via TileAliaser redirect
    e_dup = arc.get_entry_by_path("tiles/basemap/1/0/0.webp")
    assert e_dup.is_redirect
    assert bytes(e_dup.get_redirect_entry().get_item().content) == uniform_ocean


def test_build_basemap_cli_mocked_http_all_three_tiers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ne_zip = _make_ne_relief_zip_bytes()
    eox_jpg = _make_jpeg_bytes((40, 100, 64))
    terrarium_png = _make_terrarium_png(1500.0)
    ne_countries = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"NAME": "Testland", "scalerank": 1, "ISO_A3": "TST", "FEATURECLA": "Admin-0 country"},
                "geometry": {"type": "Polygon", "coordinates": [[[-10.0, 35.0], [10.0, 35.0], [10.0, 45.0], [-10.0, 45.0], [-10.0, 35.0]]]},
            }
        ],
    }
    ne_roads = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "I-80", "scalerank": 3, "type": "Major Highway"},
                "geometry": {"type": "LineString", "coordinates": [[-5.0, 40.0], [5.0, 40.0]]},
            },
            {
                "type": "Feature",
                "properties": {"name": "Minor Lane", "scalerank": 10, "type": "Track"},
                "geometry": {"type": "LineString", "coordinates": [[-1.0, 40.0], [0.0, 40.0]]},
            },
        ],
    }

    class _MockResp:
        def __init__(self, content: bytes, status_code: int = 200) -> None:
            self.content = content
            self.status_code = status_code
            self.text = content.decode("utf-8", errors="replace")

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise requests.HTTPError(f"HTTP {self.status_code}")

        def json(self) -> dict:
            return json.loads(self.text)

    def _mock_get(_self_or_url: object, url: str | None = None, **_kwargs: object) -> _MockResp:
        target = url if isinstance(url, str) else str(_self_or_url)
        low = target.lower()
        if low.endswith(".zip"):
            return _MockResp(ne_zip)
        if "roads" in low:
            return _MockResp(json.dumps(ne_roads).encode("utf-8"))
        if low.endswith(".geojson"):
            return _MockResp(json.dumps(ne_countries).encode("utf-8"))
        if "terrarium" in low or low.endswith(".png"):
            return _MockResp(terrarium_png)
        if "eox" in low or low.endswith(".jpg") or low.endswith(".jpeg"):
            return _MockResp(eox_jpg)
        return _MockResp(b"", status_code=404)

    monkeypatch.setattr(requests.Session, "get", _mock_get)
    monkeypatch.setattr(requests, "get", lambda u, **kw: _mock_get(u, **kw))

    runner = CliRunner()
    cache_dir = tmp_path / "basemap_cache"

    # 1. Option A — Relief + Vectors from mocked NE GeoTIFF zip + NE GeoJSONs
    relief_zim = tmp_path / "relief.zim"
    r_rel = runner.invoke(
        cli_main,
        [
            "build-basemap",
            "--tier",
            "relief",
            "--max-zoom",
            "0",
            "--cache-dir",
            str(cache_dir),
            "--dist-dir",
            str(tmp_path / "dist_rel"),
            "--output",
            str(relief_zim),
            "--workers",
            "1",
        ],
    )
    assert r_rel.exit_code == 0, r_rel.output
    arc_rel, cfg_rel = _assert_common_basemap_zim_invariants(relief_zim, expected_tier="relief", expected_max_zoom=0)
    assert cfg_rel["counts"]["raster_tiles"] == 1
    vec_fc = json.loads(bytes(arc_rel.get_entry_by_path("data/basemap_vectors.geojson").get_item().content))
    assert len(vec_fc["features"]) >= 1
    for feat in vec_fc["features"]:
        assert set(feat["properties"].keys()).issubset({"layer", "name", "scalerank", "class"})

    # 2. Option B — Satellite + Vectors from mocked EOX JPEG
    sat_zim = tmp_path / "satellite.zim"
    r_sat = runner.invoke(
        cli_main,
        [
            "build-basemap",
            "--tier",
            "satellite",
            "--max-zoom",
            "0",
            "--cache-dir",
            str(cache_dir),
            "--dist-dir",
            str(tmp_path / "dist_sat"),
            "--output",
            str(sat_zim),
            "--workers",
            "1",
        ],
    )
    assert r_sat.exit_code == 0, r_sat.output
    _assert_common_basemap_zim_invariants(sat_zim, expected_tier="satellite", expected_max_zoom=0)

    # 3. Option C — Hybrid (Terrarium -> Terrain-RGB WebP + vectors)
    hyb_zim = tmp_path / "hybrid.zim"
    r_hyb = runner.invoke(
        cli_main,
        [
            "build-basemap",
            "--tier",
            "hybrid",
            "--max-zoom",
            "0",
            "--cache-dir",
            str(cache_dir),
            "--dist-dir",
            str(tmp_path / "dist_hyb"),
            "--output",
            str(hyb_zim),
            "--workers",
            "1",
        ],
    )
    assert r_hyb.exit_code == 0, r_hyb.output
    arc_hyb, cfg_hyb = _assert_common_basemap_zim_invariants(hyb_zim, expected_tier="hybrid", expected_max_zoom=0)
    assert cfg_hyb["vectorMaxZoom"] == 8
    assert cfg_hyb["hasTerrainDem"] is True
    assert cfg_hyb["sources"]["terrainBase"] == "tiles/terrain-base/{z}/{x}/{y}.webp"
    assert cfg_hyb["datums"] == {"elevation": "EGM96", "encoding": "mapbox-terrain-rgb"}
    dem_bytes = bytes(arc_hyb.get_entry_by_path("tiles/terrain-base/0/0/0.webp").get_item().content)
    assert abs(_decode_terrain_rgb_mean_m(dem_bytes) - 1500.0) < 1.0


def test_build_basemap_hybrid_with_prestaged_dem_and_mvt_pbf(tmp_path: Path) -> None:
    tiles_dir = tmp_path / "raster_tiles"
    _stage_mock_basemap_tiles(tiles_dir, max_zoom=1)

    dem_dir = tmp_path / "dem_tiles"
    dem_webp = _make_terrain_rgb_webp(320.0)
    for z in (0, 1):
        n = 1 << z
        for x in range(n):
            for y in range(n):
                p = dem_dir / str(z) / str(x) / f"{y}.webp"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(dem_webp)

    vec_dir = tmp_path / "vectors_with_pbf"
    vec_dir.mkdir()
    (vec_dir / "basemap_vectors.geojson").write_text(json.dumps(_sample_basemap_geojson()), encoding="utf-8")
    pbf_bytes = build_sample_openmaptiles_pbf()
    for z in (0, 1):
        p = vec_dir / str(z) / "0" / "0.pbf"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(pbf_bytes)

    out_zim = tmp_path / "openmapzim_world_base.zim"
    runner = CliRunner()
    res = runner.invoke(
        cli_main,
        [
            "build-basemap",
            "--tier",
            "hybrid",
            "--max-zoom",
            "1",
            "--tiles-dir",
            str(tiles_dir),
            "--dem-tiles-dir",
            str(dem_dir),
            "--vectors-dir",
            str(vec_dir),
            "--dist-dir",
            str(tmp_path / "dist_hyb_pbf"),
            "--output",
            str(out_zim),
            "--workers",
            "1",
        ],
    )
    assert res.exit_code == 0, res.output
    arc, cfg = _assert_common_basemap_zim_invariants(out_zim, expected_tier="hybrid", expected_max_zoom=1)
    assert cfg["sources"]["terrainBase"] == "tiles/terrain-base/{z}/{x}/{y}.webp"
    assert cfg["sources"]["basemapMvt"] == "tiles/basemap-vector/{z}/{x}/{y}.pbf"
    assert cfg["counts"]["terrain_tiles"] == 5
    assert cfg["counts"]["vector_tiles"] == 2
    assert arc.has_entry_by_path("tiles/basemap-vector/0/0/0.pbf")
    assert arc.has_entry_by_path("tiles/terrain-base/0/0/0.webp")


def test_global_basemap_slicer_and_bullseye_outside_regional_parks(tmp_path: Path) -> None:
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir(parents=True)

    tiles_dir = tmp_path / "bm_tiles"
    _stage_mock_basemap_tiles(tiles_dir, max_zoom=2)
    vec_dir = tmp_path / "bm_vectors"
    vec_dir.mkdir()
    (vec_dir / "basemap_vectors.geojson").write_text(json.dumps(_sample_basemap_geojson()), encoding="utf-8")

    basemap_zim = dl_dir / "openmapzim_world_base.zim"
    runner = CliRunner()
    r_bm = runner.invoke(
        cli_main,
        [
            "build-basemap",
            "--tier",
            "relief",
            "--max-zoom",
            "2",
            "--tiles-dir",
            str(tiles_dir),
            "--vectors-dir",
            str(vec_dir),
            "--dist-dir",
            str(tmp_path / "dist_bm"),
            "--output",
            str(basemap_zim),
            "--workers",
            "1",
        ],
    )
    assert r_bm.exit_code == 0, r_bm.output

    # Yosemite-only regional tiles dir -> zero overlap in Europe / Pacific
    yosemite_tiles = tmp_path / "yosemite_tiles"
    c_yos = mercantile.tile(-119.63, 37.735, 14)
    yp = yosemite_tiles / "terrain-lidar" / str(c_yos.z) / str(c_yos.x) / f"{c_yos.y}.webp"
    yp.parent.mkdir(parents=True, exist_ok=True)
    yp.write_bytes(_make_terrain_rgb_webp(1800.0))

    europe_bbox = [-5.0, 35.0, 5.0, 45.0]
    pacific_bbox = [-150.0, 10.0, -145.0, 15.0]

    # 1. Direct slicer API against basemap_zim + .zim.idx outside regional parks
    for aoi in (europe_bbox, pacific_bbox):
        est = estimate_mission_package(
            aoi,
            yosemite_tiles,
            basemap_zim=basemap_zim,
            layers=["basemap"],
        )
        assert est["tile_count"] > 0
        assert est["basemap_tiles"] > 0

        out_zip = tmp_path / f"slice_{aoi[0]}.zip"
        res = build_tak_mission_package(
            aoi,
            yosemite_tiles,
            out_zip,
            mission_name="Global Basemap Slice",
            basemap_zim=basemap_zim,
            layers=["basemap"],
            bundle_viewer=False,
            include_mbtiles=True,
        )
        assert res["tile_count"] > 0
        assert res["basemap_tiles"] > 0
        with zipfile.ZipFile(out_zip, "r") as zf:
            zim_name = next(n for n in zf.namelist() if n.endswith(".zim"))
            extracted = tmp_path / f"sliced_{aoi[0]}.zim"
            extracted.write_bytes(zf.read(zim_name))
            arc = Archive(str(extracted))
            assert any(p.startswith("tiles/basemap/") for p in _iter_zim_paths(arc))
            scfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
            assert scfg["sources"]["basemap"] == "tiles/basemap/{z}/{x}/{y}.webp"

    # 2. Direct Bullseye API at Paris (outside regional parks) with "basemap" layer
    paris_locs = [{"lon": 2.35, "lat": 48.85, "role": "primary", "name": "Paris HQ"}]
    be_est = estimate_bullseye_slice(
        paris_locs,
        seed_zim=basemap_zim,
        tiles_dir=yosemite_tiles,
        layers=["basemap"],
        data_only=True,
    )
    assert be_est["tile_count"] > 0
    assert be_est["basemap_tiles"] > 0

    be_zip = tmp_path / "paris_bullseye.zip"
    be_res = build_bullseye_package(
        paris_locs,
        be_zip,
        seed_zim=basemap_zim,
        tiles_dir=yosemite_tiles,
        mission_name="Paris Basemap PACE",
        layers=["basemap"],
        data_only=True,
        include_mbtiles=False,
    )
    assert be_res["tile_count"] > 0
    assert be_res["basemap_tiles"] > 0
    assert be_res["pmtiles_bundled"] == 0

    # 3. Mission HTTP API (/api/mission/estimate & /api/mission/slice) in Europe + Bullseye
    srv_cfg = MissionServerConfig(
        tiles_dir=yosemite_tiles,
        downloads_dir=dl_dir,
        cache_dir=tmp_path / "cache",
        max_tiles=250,
        max_bullseye_tiles=25000,
        workers=1,
    )
    srv = create_mission_server("127.0.0.1", 0, config=srv_cfg)
    port = srv.server_address[1]
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    base = f"http://127.0.0.1:{port}"
    try:
        r_est = requests.post(
            f"{base}/api/mission/estimate",
            json={"bbox": europe_bbox, "layers": ["basemap"], "bundle_viewer": False},
            timeout=10,
        )
        assert r_est.status_code == 200, r_est.text
        assert r_est.json()["tile_count"] > 0

        r_slice = requests.post(
            f"{base}/api/mission/slice",
            json={"bbox": europe_bbox, "mission_name": "Europe AOI", "layers": ["basemap"], "bundle_viewer": False},
            timeout=15,
        )
        assert r_slice.status_code == 200, r_slice.text
        with zipfile.ZipFile(io.BytesIO(r_slice.content), "r") as zf:
            zname = next(n for n in zf.namelist() if n.endswith(".zim"))
            s_zim = tmp_path / "api_europe.zim"
            s_zim.write_bytes(zf.read(zname))
            assert any(p.startswith("tiles/basemap/") for p in _iter_zim_paths(Archive(str(s_zim))))

        r_be_est = requests.post(
            f"{base}/api/mission/estimate",
            json={"locations": paris_locs, "layers": ["basemap"], "bundle_viewer": False},
            timeout=10,
        )
        assert r_be_est.status_code == 200, r_be_est.text
        assert r_be_est.json()["tile_count"] > 0

        r_be_slice = requests.post(
            f"{base}/api/mission/slice",
            json={"locations": paris_locs, "mission_name": "Paris API PACE", "layers": ["basemap"], "bundle_viewer": False},
            timeout=15,
        )
        assert r_be_slice.status_code == 200, r_be_slice.text
    finally:
        srv.shutdown()
        srv.server_close()
