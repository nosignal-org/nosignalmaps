"""Tests for ZIM 6.3 packing, TileAliaser, StreetZIM merge, and PMTiles v3 export."""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider
from PIL import Image
from pmtiles.reader import MmapSource, Reader
from pmtiles.tile import Compression as PmCompression
from pmtiles.tile import TileType

from terrazim.tiles.pmtiles_export import tile_dirs_to_pmtiles
from terrazim.zim.pack import (
    LARGE_BINARY_NO_COMPRESS_BYTES,
    ZimMetadata,
    pack_zim_archive,
    should_compress_entry,
)
from terrazim.zim.streetzim_merge import build_map_config, merge_streetzim_layer
from terrazim.zim.tile_alias import TileAliaser


def _make_webp_bytes(val: int, *, uniform: bool = True) -> bytes:
    if uniform:
        arr = np.full((256, 256, 3), val, dtype=np.uint8)
    else:
        rng = np.random.default_rng(val)
        arr = rng.integers(0, 255, size=(256, 256, 3), dtype=np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    buf = io.BytesIO()
    img.save(buf, format="WEBP", lossless=True, quality=100)
    return buf.getvalue()


class _SimpleTestItem(Item):
    def __init__(self, path: str, mimetype: str, data: bytes) -> None:
        super().__init__()
        self._path = path
        self._mime = mimetype
        self._data = data

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return ""

    def get_mimetype(self) -> str:
        return self._mime

    def get_contentprovider(self):
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1}


def test_tile_aliaser_dedup_and_threshold() -> None:
    aliaser = TileAliaser()
    small_tile = _make_webp_bytes(42, uniform=True)
    assert len(small_tile) <= aliaser.raster_max_bytes

    is_alias_1, target_1 = aliaser.register("tiles/terrain-base/10/1/1.webp", small_tile, kind="raster")
    is_alias_2, target_2 = aliaser.register("tiles/terrain-base/10/1/2.webp", small_tile, kind="raster")
    assert is_alias_1 is False
    assert is_alias_2 is True
    assert target_2 == target_1 == "tiles/terrain-base/10/1/1.webp"

    noisy_tile = _make_webp_bytes(7, uniform=False)
    assert len(noisy_tile) > aliaser.raster_max_bytes
    is_alias_3, _ = aliaser.register("tiles/terrain-lidar/14/1/1.webp", noisy_tile, kind="raster")
    assert is_alias_3 is False
    assert aliaser.aliased_tiles == 1
    assert aliaser.bytes_saved == len(small_tile)


def test_compression_policy_for_media_and_200mb_threshold() -> None:
    assert should_compress_entry("tile.webp", 25_000) is False
    assert should_compress_entry("icon.png", 2_048) is False
    assert should_compress_entry("photo.jpg", 8_192) is False
    assert should_compress_entry("font.woff2", 32_768) is False
    assert should_compress_entry("index.html", 4_096) is True
    assert should_compress_entry("app.js", 65_536) is True
    assert should_compress_entry("map-config.json", 2_048) is True
    assert should_compress_entry("roads.pbf", 12_000) is True
    assert should_compress_entry("huge.bin", LARGE_BINARY_NO_COMPRESS_BYTES) is False
    assert should_compress_entry("huge.geojson", LARGE_BINARY_NO_COMPRESS_BYTES + 1) is False
    assert should_compress_entry("normal.bin", LARGE_BINARY_NO_COMPRESS_BYTES - 1) is True


def test_zim_packing_invariants_and_streetzim_merge(tmp_path: Path) -> None:
    # 1. Create a sibling StreetZIM archive to test inspect + merge
    sibling_zim = tmp_path / "streetzim_yosemite.zim"
    sibling_cfg = {
        "region": "us-ca",
        "title": "StreetZIM California",
        "bounds": [-124.4, 32.5, -114.1, 42.0],
        "vectorMaxZoom": 14,
        "sources": {"vector": "tiles/{z}/{x}/{y}.pbf"},
    }
    with Creator(sibling_zim).config_compression(Compression.zstd) as creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "streetzim_us_ca")
        creator.add_metadata("Title", "StreetZIM CA")
        creator.add_item(_SimpleTestItem("index.html", "text/html", b"<html><title>StreetZIM</title></html>"))
        creator.add_item(
            _SimpleTestItem("map-config.json", "application/json", json.dumps(sibling_cfg).encode("utf-8"))
        )

    # 2. Stage minimal viewer, POIs, and tile trees
    viewer_dir = tmp_path / "viewer_dist"
    viewer_dir.mkdir(parents=True)
    (viewer_dir / "index.html").write_text(
        "<!doctype html><html><head><title>TerraZIM Viewer</title></head><body>ok</body></html>",
        encoding="utf-8",
    )
    (viewer_dir / "about.html").write_text(
        "<!doctype html><html><head><title>About</title></head><body>about</body></html>",
        encoding="utf-8",
    )
    (viewer_dir / "app.js").write_text("console.log('terrazim');", encoding="utf-8")

    poi_file = tmp_path / "data" / "backcountry_pois.geojson"
    poi_file.parent.mkdir(parents=True)
    poi_file.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")

    base_dir = tmp_path / "tiles" / "terrain-base" / "10" / "171"
    lidar_dir = tmp_path / "tiles" / "terrain-lidar" / "14" / "2747"
    vec_dir = tmp_path / "land-tiles" / "12" / "686"
    base_dir.mkdir(parents=True)
    lidar_dir.mkdir(parents=True)
    vec_dir.mkdir(parents=True)

    uniform_webp = _make_webp_bytes(100, uniform=True)
    noisy_webp = _make_webp_bytes(19, uniform=False)
    (base_dir / "395.webp").write_bytes(uniform_webp)
    (base_dir / "396.webp").write_bytes(uniform_webp)  # aliased duplicate
    (lidar_dir / "6336.webp").write_bytes(noisy_webp)
    (vec_dir / "1583.pbf").write_bytes(b"\x1a\x03foo")

    merged_cfg = merge_streetzim_layer(
        map_config=build_map_config(),
        streetzim_zim_path=sibling_zim,
        bundled_vector_dir=tmp_path / "land-tiles",
        bundled_poi_paths=[poi_file],
        staging_dir=viewer_dir,
    )
    assert merged_cfg["streetzim_integration"]["mode"] == "sibling_and_bundled"
    assert merged_cfg["streetzim_integration"]["sibling_archive"]["name"] == "streetzim_us_ca"

    out_zim = tmp_path / "terrazim_test.zim"
    res = pack_zim_archive(
        out_zim,
        ZimMetadata(),
        viewer_staging_dir=viewer_dir,
        terrain_base_dir=tmp_path / "tiles" / "terrain-base",
        terrain_lidar_dir=tmp_path / "tiles" / "terrain-lidar",
        vector_tiles_dir=tmp_path / "land-tiles",
        data_dir=tmp_path / "data",
        map_config=merged_cfg,
        workers=2,
    )
    assert res["counts"]["html_front_articles"] == 2
    assert res["tile_alias"]["aliased_tiles"] == 1
    assert out_zim.exists()

    # 3. Verify openZIM invariants with libzim.reader.Archive
    arc = Archive(str(out_zim))
    assert arc.main_entry.get_item().path == "index.html"
    # FRONT_ARTICLE == True ONLY for the 2 HTML files
    assert arc.article_count == 2
    assert arc.has_entry_by_path("map-config.json")
    packed_cfg = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content))
    assert packed_cfg["streetzim_integration"]["sibling_archive"]["title"] == "StreetZIM California"

    # Aliased tile resolves via redirect to canonical tile with identical WebP bytes
    e396 = arc.get_entry_by_path("tiles/terrain-base/10/171/396.webp")
    assert e396.is_redirect
    assert bytes(e396.get_redirect_entry().get_item().content) == uniform_webp
    assert bytes(arc.get_entry_by_path("tiles/terrain-lidar/14/2747/6336.webp").get_item().content) == noisy_webp
    assert bytes(arc.get_entry_by_path("land-tiles/12/686/1583.pbf").get_item().content) == b"\x1a\x03foo"


def test_pmtiles_v3_export_and_readback(tmp_path: Path) -> None:
    base_dir = tmp_path / "terrain-base"
    lidar_dir = tmp_path / "terrain-lidar"
    (base_dir / "10" / "171").mkdir(parents=True)
    (lidar_dir / "14" / "2747").mkdir(parents=True)

    b_tile = _make_webp_bytes(55, uniform=False)
    l_tile = _make_webp_bytes(88, uniform=False)
    (base_dir / "10" / "171" / "395.webp").write_bytes(b_tile)
    (lidar_dir / "14" / "2747" / "6336.webp").write_bytes(l_tile)

    pm_path = tmp_path / "test_terrain.pmtiles"
    tile_dirs_to_pmtiles([base_dir, lidar_dir], pm_path, name="test_terrain")
    assert pm_path.exists()

    with open(pm_path, "rb") as f:
        reader = Reader(MmapSource(f))
        hdr = reader.header()
        meta = reader.metadata()
        assert hdr["tile_type"] == TileType.WEBP
        assert hdr["tile_compression"] == PmCompression.NONE
        assert hdr["min_zoom"] == 10
        assert hdr["max_zoom"] == 14
        assert meta["tile_count"] == 2
        assert reader.get(10, 171, 395) == b_tile
        assert reader.get(14, 2747, 6336) == l_tile
