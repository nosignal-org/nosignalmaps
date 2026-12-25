"""Terrain-RGB tile generation and PMTiles v3 export for TerraZIM."""

from __future__ import annotations

from terrazim.tiles.pmtiles_export import tile_dir_to_pmtiles, tile_dirs_to_pmtiles
from terrazim.tiles.terrain_rgb import (
    BUF,
    HALO,
    NODATA_ELEV,
    TERRAIN_OFFSET,
    TERRAIN_STEP,
    TILE_SIZE,
    decode_terrain_rgb,
    encode_terrain_rgb,
    render_terrain_tile,
    render_tiered_terrain_tiles,
)

__all__ = [
    "BUF",
    "HALO",
    "NODATA_ELEV",
    "TERRAIN_OFFSET",
    "TERRAIN_STEP",
    "TILE_SIZE",
    "decode_terrain_rgb",
    "encode_terrain_rgb",
    "render_terrain_tile",
    "render_tiered_terrain_tiles",
    "tile_dir_to_pmtiles",
    "tile_dirs_to_pmtiles",
]
