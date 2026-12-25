"""Regression tests for z16-z17 (UHD) mission slicer, server catalog, and spatial index fixes."""

from __future__ import annotations

import json
from pathlib import Path

import mercantile
from libzim.writer import Creator, Hint, Item, StringProvider
from shapely.geometry import box

from terrazim.mission.server import MissionServerConfig, _build_catalog_payload
from terrazim.mission.slicer import select_intersecting_tiles
from terrazim.zim.zim_index import build_zim_spatial_index, read_tile_by_zim_index


class _StaticItem(Item):
    def __init__(self, path: str, mime: str, content: bytes) -> None:
        super().__init__()
        self._path = path
        self._mime = mime
        self._content = content

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._path

    def get_mimetype(self) -> str:
        return self._mime

    def get_contentprovider(self):
        return StringProvider(self._content)

    def get_hints(self):
        return {Hint.COMPRESS: False}


def _create_zim(path: Path, entries: list[tuple[str, str, bytes]]) -> None:
    creator = Creator(path)
    creator.config_indexing(False, "eng")
    with creator:
        for entry_path, mime, data in entries:
            creator.add_item(_StaticItem(entry_path, mime, data))


def test_select_intersecting_tiles_preserves_z16_z17_for_terrain_lidar(tmp_path: Path):
    poly = box(-119.592, 37.738, -119.588, 37.742)
    tiles_dir = tmp_path / "tiles"
    for z in (14, 15, 16, 17):
        t = mercantile.tile(-119.59, 37.74, z)
        p = tiles_dir / "terrain-lidar" / str(z) / str(t.x) / f"{t.y}.webp"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"RIFF_TILE")

    selected = select_intersecting_tiles(poly, tiles_dir, min_zoom=14, max_zoom=17)
    zooms = sorted({z for z, _x, _y, _p in selected["terrain-lidar"]})
    assert zooms == [14, 15, 16, 17]


def test_mission_server_catalog_preserves_uhd_metadata(tmp_path: Path):
    uhd_zim = tmp_path / "nosignal_terrain_uhd_ca_yosemite.zim"
    cfg = {
        "schema": "terrazim.map-config.v1",
        "packId": "nosignal_terrain_uhd_ca_yosemite",
        "layerKind": "terrazim",
        "layerType": "terrain-uhd",
        "tier": "terrain-uhd",
        "dataOnly": True,
        "region": "ca_yosemite",
        "title": "UHD 1m: Yosemite NP",
        "bounds": [-119.9, 37.5, -119.2, 38.18],
        "uhdBounds": [-119.9, 37.5, -119.2, 38.18],
        "boxes": [[-119.9, 37.5, -119.2, 38.18]],
        "minZoom": 16,
        "maxZoom": 17,
        "lidarMinZoom": 16,
        "lidarMaxZoom": 17,
        "uhdLidarMaxZoom": 17,
        "overlaysBasePacks": ["us-ca"],
        "hasLidar": True,
        "sources": {"terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp"},
    }
    _create_zim(
        uhd_zim,
        [
            ("map-config.json", "application/json", json.dumps(cfg).encode("utf-8")),
            ("tiles/terrain-lidar/16/10996/25305.webp", "image/webp", b"RIFF16"),
            ("tiles/terrain-lidar/17/21992/50610.webp", "image/webp", b"RIFF17"),
        ],
    )

    payload = _build_catalog_payload(MissionServerConfig(downloads_dir=tmp_path))
    packs = payload.get("packs") or payload.get("archives") or []
    assert len(packs) == 1
    entry = packs[0]
    assert entry["layer_kind"] == "terrain-uhd"
    assert entry["data_only"] is True
    assert entry["uhd_coverage_boxes"] == [[-119.9, 37.5, -119.2, 38.18]]
    assert entry["overlays_base_packs"] == ["us-ca"]
    assert entry["tier_zooms"]["terrain-lidar"] == [16, 17]
    assert "terrain-uhd" in entry["tiers"]


def test_zim_spatial_index_uhd_header_and_marine_tier_aliases(tmp_path: Path):
    uhd_zim = tmp_path / "nosignal_terrain_uhd_ca_yosemite.zim"
    cfg = {
        "schema": "terrazim.map-config.v1",
        "layerKind": "terrazim",
        "layerType": "terrain-uhd",
        "dataOnly": True,
        "region": "ca_yosemite",
        "title": "Yosemite UHD",
        "bounds": [-119.9, 37.5, -119.2, 38.18],
        "boxes": [[-119.9, 37.5, -119.2, 38.18]],
        "overlaysBasePacks": ["us-ca"],
    }
    _create_zim(
        uhd_zim,
        [
            ("map-config.json", "application/json", json.dumps(cfg).encode("utf-8")),
            ("tiles/terrain-lidar/17/21992/50610.webp", "image/webp", b"RIFF_UHD_17"),
        ],
    )
    idx_data = build_zim_spatial_index(uhd_zim)
    assert idx_data["layer_kind"] == "terrain-uhd"
    assert idx_data["data_only"] is True
    assert idx_data["uhd_coverage_boxes"] == [[-119.9, 37.5, -119.2, 38.18]]
    assert idx_data["overlays_base_packs"] == ["us-ca"]

    marine_zim = tmp_path / "marinezim_s102_uhd_fl_keys.zim"
    marine_cfg = {
        "project": "marinezim",
        "layerKind": "marine-s102-uhd",
        "dataOnly": True,
        "region": "us-se-fl-keys",
        "title": "FL Keys S-102 UHD",
        "bounds": [-82.7, 24.44, -80.28, 27.66],
        "uhdCoverageBoxes": [[-81.75, 24.44, -81.71, 24.48]],
    }
    _create_zim(
        marine_zim,
        [
            ("map-config.json", "application/json", json.dumps(marine_cfg).encode("utf-8")),
            ("terrain-s102/17/35776/56308.webp", "image/webp", b"RIFF_S102_17"),
        ],
    )
    marine_idx_data = build_zim_spatial_index(marine_zim)
    assert marine_idx_data["layer_kind"] == "marine-s102-uhd"
    assert "terrain-s102" in marine_idx_data["tiers"]
    # Both canonical "terrain-s102" and normalized "marine-s102" / "marine-s102-uhd" aliases work
    assert read_tile_by_zim_index(marine_zim, marine_idx_data, "terrain-s102", 17, 35776, 56308) == b"RIFF_S102_17"
    assert read_tile_by_zim_index(marine_zim, marine_idx_data, "marine-s102", 17, 35776, 56308) == b"RIFF_S102_17"
    assert read_tile_by_zim_index(marine_zim, marine_idx_data, "marine-s102-uhd", 17, 35776, 56308) == b"RIFF_S102_17"
