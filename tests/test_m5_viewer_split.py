"""M5 tests: openmapzim_viewer.zim, --data-only split, --bundle-trails, and trails_graph.v1."""

from __future__ import annotations

import io
import json
from collections import deque
from pathlib import Path

import numpy as np
import pytest
import rasterio
from libzim.reader import Archive
from PIL import Image
from rasterio.crs import CRS
from rasterio.transform import from_bounds

from terrazim.config import VIEWER_DIR
from terrazim.mesh.blake3 import blake3_file
from terrazim.regions import RegionSpec
from terrazim.tiles.chunked_builder import build_region_chunked
from terrazim.tiles.terrain_rgb import NODATA_ELEV
from terrazim.zim.imagery_pack import build_imagery_zim
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.trails_pack import build_trails_graph, build_trails_zim
from terrazim.zim.viewer_pack import (
    MAX_DATA_ONLY_STUB_BYTES,
    MAX_VIEWER_BUNDLE_BYTES,
    build_data_only_stub_html,
    pack_viewer_zim,
)
from terrazim.zim.zim_index import read_tile_by_zim_index


def _make_webp_bytes(seed: int = 42, *, uniform: bool = False) -> bytes:
    if uniform:
        arr = np.full((256, 256, 3), seed, dtype=np.uint8)
    else:
        rng = np.random.default_rng(seed)
        arr = rng.integers(0, 255, size=(256, 256, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="WEBP", lossless=True, quality=100)
    return buf.getvalue()


def _iter_zim_paths(arc: Archive) -> list[str]:
    return [arc.get_entry_by_id(i).path for i in range(arc.all_entry_count)]


def _write_synthetic_dem(path: Path, bounds: tuple[float, float, float, float], elev: float) -> Path:
    arr = np.full((64, 64), elev, dtype=np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=64,
        width=64,
        count=1,
        dtype="float32",
        crs=CRS.from_epsg(4326),
        transform=from_bounds(*bounds, 64, 64),
        nodata=NODATA_ELEV,
    ) as dst:
        dst.write(arr, 1)
    return path


def test_pack_viewer_zim_validation_and_metadata(tmp_path: Path) -> None:
    viewer_dir = tmp_path / "viewer_dist"
    (viewer_dir / "assets").mkdir(parents=True)
    (viewer_dir / "index.html").write_text(
        "<!doctype html><html><head><title>Field Viewer</title></head><body>viewer</body></html>",
        encoding="utf-8",
    )
    (viewer_dir / "about.html").write_text(
        "<!doctype html><html><head><title>About Viewer</title></head><body>about</body></html>",
        encoding="utf-8",
    )
    (viewer_dir / "assets" / "app.js").write_text("console.log('openmapzim');", encoding="utf-8")
    (viewer_dir / "assets" / "app.css").write_text("body{margin:0}", encoding="utf-8")
    # Even if a stale map-config.json or stray .pmtiles exists, viewer_pack enforces schema and 0 .pmtiles
    (viewer_dir / "map-config.json").write_text('{"region":"stale"}', encoding="utf-8")
    (viewer_dir / "stale.pmtiles").write_bytes(b"PMTiles\x03")

    out_zim = tmp_path / "openmapzim_viewer.zim"
    res = pack_viewer_zim(viewer_dir, out_zim, workers=2)
    assert out_zim.is_file()
    assert res["viewer_bytes"] < MAX_VIEWER_BUNDLE_BYTES
    assert res["counts"]["html_front_articles"] == 2
    assert res["counts"]["pmtiles_bundled"] == 0

    arc = Archive(str(out_zim))
    assert arc.main_entry.get_item().path == "index.html"
    assert arc.article_count == 2  # FRONT_ARTICLE == True ONLY on .html/.htm

    name_meta = arc.get_metadata("Name")
    title_meta = arc.get_metadata("Title")
    assert (name_meta.decode("utf-8") if isinstance(name_meta, bytes) else str(name_meta)) == "openmapzim_viewer"
    assert (
        title_meta.decode("utf-8") if isinstance(title_meta, bytes) else str(title_meta)
    ) == "OpenMapZIM Field Viewer"

    paths = _iter_zim_paths(arc)
    assert not any(p.endswith(".pmtiles") for p in paths)
    assert "assets/app.js" in paths
    assert "assets/app.css" in paths

    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["schema"] == "openmapzim.viewer-config.v1"
    assert cfg["composerMode"] == "catalog"
    assert cfg["catalogEndpoints"] == ["/api/catalog.json", "/catalog/v2/entries"]

    # Size limit >= MAX_VIEWER_BUNDLE_BYTES (3.0 MiB uncompressed) raises ValueError
    oversize_dir = tmp_path / "oversize_viewer"
    oversize_dir.mkdir(parents=True)
    (oversize_dir / "index.html").write_text("<html><title>Big</title></html>", encoding="utf-8")
    (oversize_dir / "big.js").write_bytes(b"x" * MAX_VIEWER_BUNDLE_BYTES)
    with pytest.raises(ValueError, match=str(MAX_VIEWER_BUNDLE_BYTES)):
        pack_viewer_zim(oversize_dir, tmp_path / "too_big.zim")

    # Missing index.html raises FileNotFoundError
    empty_dir = tmp_path / "empty_viewer"
    empty_dir.mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        pack_viewer_zim(empty_dir, tmp_path / "missing.zim")


def test_pack_viewer_zim_real_viewer_dist_if_built(tmp_path: Path) -> None:
    viewer_dist = VIEWER_DIR / "dist"
    if not (viewer_dist / "index.html").is_file():
        pytest.skip("viewer/dist not built")
    out_zim = tmp_path / "openmapzim_viewer.zim"
    res = pack_viewer_zim(viewer_dist, out_zim, workers=2)
    assert res["viewer_bytes"] < MAX_VIEWER_BUNDLE_BYTES
    arc = Archive(str(out_zim))
    assert arc.main_entry.get_item().path == "index.html"
    assert not any(p.endswith(".pmtiles") for p in _iter_zim_paths(arc))


def test_data_only_stub_omits_viewer_assets_and_preserves_immutable_seed(tmp_path: Path) -> None:
    stub = build_data_only_stub_html(
        "terrazim",
        "Pisgah 1m LiDAR",
        "us-nc-pisgah",
        [-82.9, 35.22, -82.68, 35.38],
    )
    assert len(stub.encode("utf-8")) < MAX_DATA_ONLY_STUB_BYTES
    assert "../openmapzim_viewer/index.html" in stub
    assert "us-nc-pisgah" in stub
    assert "terrazim" in stub
    assert "https://" not in stub and "http://" not in stub

    # Stage heavy viewer assets + tiles + dummy pmtiles; data_only=True must omit JS/CSS/fonts/pmtiles
    viewer_dir = tmp_path / "viewer_dist"
    (viewer_dir / "assets").mkdir(parents=True)
    (viewer_dir / "index.html").write_text("<html><title>Heavy</title><script src='assets/bundle.js'></script></html>", encoding="utf-8")
    (viewer_dir / "assets" / "bundle.js").write_text("console.log('heavy');", encoding="utf-8")
    (viewer_dir / "assets" / "style.css").write_text("body{}", encoding="utf-8")
    (viewer_dir / "assets" / "font.woff2").write_bytes(b"wOF2\x00\x01")

    base_tile_dir = tmp_path / "tiles" / "terrain-base" / "12" / "686"
    base_tile_dir.mkdir(parents=True)
    tile_bytes = _make_webp_bytes(77, uniform=False)
    (base_tile_dir / "1582.webp").write_bytes(tile_bytes)

    dummy_pmtiles = tmp_path / "redundant.pmtiles"
    dummy_pmtiles.write_bytes(b"PMTiles\x03" + b"\x00" * 100)

    data_zim = tmp_path / "terrazim_us-nc-pisgah.zim"
    res = pack_zim_archive(
        data_zim,
        ZimMetadata(name="terrazim_us_nc_pisgah", title="Pisgah Test"),
        viewer_staging_dir=viewer_dir,
        terrain_base_dir=tmp_path / "tiles" / "terrain-base",
        pmtiles_path=dummy_pmtiles,
        data_only=True,
        workers=2,
    )
    assert res["counts"]["pmtiles_bundled"] == 0
    assert res["counts"]["html_front_articles"] == 1

    arc = Archive(str(data_zim))
    assert arc.main_entry.get_item().path == "index.html"
    assert arc.article_count == 1
    stub_in_zim = bytes(arc.get_entry_by_path("index.html").get_item().content).decode("utf-8")
    assert len(stub_in_zim.encode("utf-8")) < MAX_DATA_ONLY_STUB_BYTES
    assert "../openmapzim_viewer/index.html" in stub_in_zim

    paths = _iter_zim_paths(arc)
    assert not any(p.endswith((".js", ".mjs", ".css", ".woff2", ".woff", ".ttf", ".pmtiles")) for p in paths)
    assert not any(p.startswith("assets/") for p in paths)
    assert "tiles/terrain-base/12/686/1582.webp" in paths

    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["dataOnly"] is True
    assert cfg["project"] == "terrazim"
    assert "pmtiles" not in (cfg.get("sources") or {})

    # Immutable Seed Test: rebuild openmapzim_viewer.zim with modified HTML -> data-only BLAKE3 root unchanged
    viewer_zim = tmp_path / "openmapzim_viewer.zim"
    pack_viewer_zim(viewer_dir, viewer_zim, workers=2)
    viewer_root_v1, _ = blake3_file(viewer_zim)
    seed_root_v1, _ = blake3_file(data_zim)

    (viewer_dir / "index.html").write_text(
        "<html><title>Field Viewer v2</title><body>updated UI v2</body></html>",
        encoding="utf-8",
    )
    (viewer_dir / "assets" / "bundle.js").write_text("console.log('updated v2');", encoding="utf-8")
    pack_viewer_zim(viewer_dir, viewer_zim, workers=2)
    viewer_root_v2, _ = blake3_file(viewer_zim)
    seed_root_v2, _ = blake3_file(data_zim)

    assert viewer_root_v1 != viewer_root_v2
    assert seed_root_v1 == seed_root_v2


def test_trails_and_imagery_data_only_mode(tmp_path: Path) -> None:
    sample_fc = {
        "type": "FeatureCollection",
        "metadata": {"trail_count": 1, "fire_road_count": 0, "highway_count": 0},
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.80, 35.30], [-82.79, 35.30]]},
                "properties": {"name": "Test Trail", "kind": "trail"},
            }
        ],
    }
    trails_zim = tmp_path / "terrazim_trails_us-nc-pisgah.zim"
    trails_res = build_trails_zim(
        "us-nc-pisgah",
        dist_dir=tmp_path / "dist_trails",
        zim_path=trails_zim,
        trails_data=sample_fc,
        data_only=True,
    )
    assert trails_res["data_only"] is True
    t_arc = Archive(str(trails_zim))
    t_html = bytes(t_arc.get_entry_by_path("index.html").get_item().content).decode("utf-8")
    assert len(t_html.encode("utf-8")) < MAX_DATA_ONLY_STUB_BYTES
    assert "../openmapzim_viewer/index.html" in t_html
    t_cfg = json.loads(bytes(t_arc.get_entry_by_path("map-config.json").get_item().content))
    assert t_cfg["dataOnly"] is True
    assert t_cfg["project"] == "trails"
    assert not any(p.endswith(".pmtiles") for p in _iter_zim_paths(t_arc))

    tiles_dir = tmp_path / "img_tiles"
    (tiles_dir / "12" / "1106").mkdir(parents=True)
    (tiles_dir / "12" / "1106" / "1621.webp").write_bytes(_make_webp_bytes(11, uniform=True))
    imagery_zim = tmp_path / "terrazim_imagery_us-nc-pisgah.zim"
    img_res = build_imagery_zim(
        "us-nc-pisgah",
        dist_dir=tmp_path / "dist_img",
        zim_path=imagery_zim,
        tiles_dir=tiles_dir,
        data_only=True,
    )
    assert img_res["data_only"] is True
    i_arc = Archive(str(imagery_zim))
    i_html = bytes(i_arc.get_entry_by_path("index.html").get_item().content).decode("utf-8")
    assert len(i_html.encode("utf-8")) < MAX_DATA_ONLY_STUB_BYTES
    assert "../openmapzim_viewer/index.html" in i_html
    i_cfg = json.loads(bytes(i_arc.get_entry_by_path("map-config.json").get_item().content))
    assert i_cfg["dataOnly"] is True
    assert i_cfg["project"] == "imagery"
    assert not any(p.endswith(".pmtiles") for p in _iter_zim_paths(i_arc))


def test_chunked_builder_data_only_and_bundle_trails(tmp_path: Path) -> None:
    region = RegionSpec(
        slug="us-nc-pisgah-m5",
        title="Pisgah M5 Test",
        bbox=(-82.82, 35.28, -82.78, 35.32),
        center=(-82.80, 35.30),
        chunk_deg=0.1,
        min_zoom=13,
        max_zoom=13,
        lidar_min_zoom=14,
        lidar_max_zoom=14,
    )
    dem_bbox = (-82.88, 35.22, -82.72, 35.38)
    cop30 = _write_synthetic_dem(tmp_path / "cop30.tif", dem_bbox, 850.0)
    u10 = _write_synthetic_dem(tmp_path / "u10.tif", dem_bbox, 950.0)
    u1 = _write_synthetic_dem(tmp_path / "u1.tif", dem_bbox, 1100.0)

    trails_geojson = tmp_path / "input_trails.geojson"
    trails_payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.81, 35.29], [-82.79, 35.31]]},
                "properties": {"name": "Art Loeb Spur", "kind": "trail"},
            }
        ],
    }
    trails_geojson.write_text(json.dumps(trails_payload), encoding="utf-8")

    zim_path = tmp_path / f"terrazim_{region.slug}.zim"
    manifest = build_region_chunked(
        region,
        dist_dir=tmp_path / "dist",
        scratch_dir=tmp_path / "scratch",
        viewer_dir=None,
        zim_path=zim_path,
        pack_zim=True,
        workers=1,
        generate_compare=False,
        use_vsicurl=False,
        include_hydrography=False,
        data_only=True,
        bundle_trails_path=trails_geojson,
        sources={
            "cop30_urls": [str(cop30)],
            "usgs10m_urls": [str(u10)],
            "usgs1m_urls": [str(u1)],
            "counts": {"cop30": 1, "usgs10m": 1, "usgs1m": 1},
        },
    )
    assert manifest["data_only"] is True
    assert zim_path.is_file()
    idx_path = Path(f"{zim_path}.idx")
    assert idx_path.is_file()
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    assert idx_data["tile_count"] > 0

    arc = Archive(str(zim_path))
    paths = _iter_zim_paths(arc)
    assert not any(p.endswith((".js", ".css", ".woff2", ".pmtiles")) for p in paths)
    assert "data/trails_roads.geojson" in paths
    assert json.loads(bytes(arc.get_entry_by_path("data/trails_roads.geojson").get_item().content)) == trails_payload

    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["dataOnly"] is True
    assert cfg["project"] == "terrazim"
    assert cfg["sources"]["trails"] == "data/trails_roads.geojson"

    # Verify .zim.idx still resolves compressed-free tile bytes accurately
    first_tile_key, _ = next(iter(idx_data["tiers"]["terrain-base"].items()))
    z_s, x_s, y_s = first_tile_key.split("/")
    raw_from_idx = read_tile_by_zim_index(zim_path, idx_data, "terrain-base", int(z_s), int(x_s), int(y_s))
    assert raw_from_idx is not None
    assert raw_from_idx[:4] == b"RIFF"


def test_trails_graph_20m_snapping_and_zim_embedding(tmp_path: Path) -> None:
    # At lat ~35.3 deg, 0.00013 deg lon ~= 11.8 m (< 20 m snap tolerance)
    # 1) Endpoint-to-endpoint gap of ~11.8 m between Trail A and Trail B -> must snap!
    # 2) T-junction gap of ~11 m from Spur C start to Trail A+B midpoint -> must split & connect!
    # 3) Far Trail D ~2 km away -> must remain separate connected component!
    fc = {
        "type": "FeatureCollection",
        "metadata": {"trail_count": 3, "fire_road_count": 1, "highway_count": 0},
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.80500, 35.30000], [-82.80000, 35.30000]]},
                "properties": {"name": "Trail A", "kind": "trail"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.79987, 35.30000], [-82.79500, 35.30000]]},
                "properties": {"name": "Trail B", "kind": "trail"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.79750, 35.30010], [-82.79750, 35.30300]]},
                "properties": {"name": "Spur C", "kind": "fire_road"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[-82.78000, 35.32000], [-82.77500, 35.32000]]},
                "properties": {"name": "Far Trail D", "kind": "trail"},
            },
        ],
    }

    graph = build_trails_graph(fc, snap_tolerance_m=20.0)
    assert graph["schema"] == "terrazim.trails-graph.v1"
    assert graph["snap_tolerance_m"] == 20
    nodes = graph["nodes"]
    edges = graph["edges"]
    assert len(nodes) >= 5
    assert len(edges) >= 4
    for u, v, dist_m, kind, name in edges:
        assert isinstance(u, int) and isinstance(v, int) and u != v
        assert dist_m > 0
        assert kind in ("trail", "fire_road", "highway")
        assert isinstance(name, str)

    # Check graph connectivity via BFS from Trail A west end to Spur C north end
    adj: dict[int, set[int]] = {}
    for u, v, *_ in edges:
        adj.setdefault(u, set()).add(v)
        adj.setdefault(v, set()).add(u)

    def _find_node(lon: float, lat: float) -> int:
        return min(range(len(nodes)), key=lambda i: (nodes[i][0] - lon) ** 2 + (nodes[i][1] - lat) ** 2)

    n_west = _find_node(-82.80500, 35.30000)
    n_spur_north = _find_node(-82.79750, 35.30300)
    n_far = _find_node(-82.78000, 35.32000)

    visited: set[int] = {n_west}
    q: deque[int] = deque([n_west])
    while q:
        cur = q.popleft()
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                q.append(nxt)

    assert n_spur_north in visited, "20 m endpoint snap + T-junction split must connect Trail A -> Trail B -> Spur C"
    assert n_far not in visited, "Trail 2 km away must stay disconnected"

    # Verify build_trails_zim embeds data/trails_graph.json and wires map-config.json
    zim_path = tmp_path / "terrazim_trails_us-nc-pisgah.zim"
    res = build_trails_zim(
        "us-nc-pisgah",
        dist_dir=tmp_path / "trails_out",
        zim_path=zim_path,
        trails_data=fc,
    )
    assert res["graph_nodes"] == len(nodes)
    assert res["graph_edges"] == len(edges)

    arc = Archive(str(zim_path))
    assert arc.has_entry_by_path("data/trails_graph.json")
    packed_graph = json.loads(bytes(arc.get_entry_by_path("data/trails_graph.json").get_item().content))
    assert packed_graph["schema"] == "terrazim.trails-graph.v1"
    assert packed_graph["snap_tolerance_m"] == 20
    assert len(packed_graph["edges"]) == len(edges)

    cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert cfg["sources"]["trails"] == "data/trails_roads.geojson"
    assert cfg["sources"]["trailsGraph"] == "data/trails_graph.json"
