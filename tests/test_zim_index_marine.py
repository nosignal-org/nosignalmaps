"""TDD tests for MarineZIM terrain/terrain-s102 support in terrazim.zim.zim_index (UP-13)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.zim.zim_index import build_zim_spatial_index, read_tile_by_zim_index


class _BytesItem(Item):
    def __init__(self, path: str, data: bytes, mimetype: str, *, front: bool = False) -> None:
        super().__init__()
        self._path = path
        self._data = data
        self._mimetype = mimetype
        self._front = front

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._path if self._front else ""

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> Any:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 0,
        }


def _make_marine_bathy_zim(path: Path) -> tuple[bytes, bytes, bytes]:
    base_tile = b"RIFF\x10\x00\x00\x00WEBPVP8 base-11-560-878"
    s102_tile = b"RIFF\x10\x00\x00\x00WEBPVP8 s102-14-4480-7024"
    map_cfg = {
        "region": "us-se-fl-keys",
        "title": "FL Keys Bathy",
        "bounds": [-82.5, 24.4, -80.5, 25.5],
        "layerKind": "marine_bathy",
        "dataOnly": True,
    }
    with (
        Creator(path)
        .config_compression(Compression.none)
        .config_clustersize(1024 * 1024)
        .config_indexing(False, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "nosignal_marine_bathy_us_se_fl_keys")
        creator.add_metadata("Title", "FL Keys Bathy")
        creator.add_metadata("Description", "Marine bathymetry test archive")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", "2026-12-21")
        creator.add_item(_BytesItem("index.html", b"<html><title>Bathy</title></html>", "text/html", front=True))
        creator.add_item(
            _BytesItem("map-config.json", json.dumps(map_cfg).encode("utf-8"), "application/json")
        )
        creator.add_item(_BytesItem("terrain/11/560/878.webp", base_tile, "image/webp"))
        creator.add_item(_BytesItem("terrain-s102/14/4480/7024.webp", s102_tile, "image/webp"))
        # Also include a redirect alias to verify redirect resolution for marine tiers
        creator.add_redirection("terrain-s102/14/4480/7025.webp", "", "terrain-s102/14/4480/7024.webp", {Hint.FRONT_ARTICLE: 0})
    return base_tile, s102_tile, s102_tile


def test_zim_index_indexes_marine_terrain_and_s102_tiles(tmp_path: Path) -> None:
    zim_path = tmp_path / "nosignal_marine_bathy_us_se_fl_keys_2026-12.zim"
    base_tile, s102_tile, alias_tile = _make_marine_bathy_zim(zim_path)

    idx_path = tmp_path / f"{zim_path.name}.idx"
    idx_data = build_zim_spatial_index(zim_path, idx_path)

    assert idx_path.is_file()
    on_disk = json.loads(idx_path.read_text(encoding="utf-8"))
    assert on_disk["schema"] == "terrazim.zim-idx.v1"
    assert on_disk["zim_filename"] == zim_path.name
    assert on_disk["region"] == "us-se-fl-keys"
    assert on_disk["tile_count"] == 3
    assert "terrain" in on_disk["tiers"]
    assert "terrain-s102" in on_disk["tiers"]
    assert "11/560/878" in on_disk["tiers"]["terrain"]
    assert "14/4480/7024" in on_disk["tiers"]["terrain-s102"]
    assert "14/4480/7025" in on_disk["tiers"]["terrain-s102"]

    assert read_tile_by_zim_index(zim_path, idx_data, "terrain", 11, 560, 878) == base_tile
    assert read_tile_by_zim_index(zim_path, idx_data, "terrain-s102", 14, 4480, 7024) == s102_tile
    assert read_tile_by_zim_index(zim_path, idx_data, "terrain-s102", 14, 4480, 7025) == alias_tile
    assert read_tile_by_zim_index(zim_path, idx_data, "terrain", 9, 0, 0) is None
