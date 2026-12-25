"""NoSignalMaps Corpus Optimization subpackage.

Provides zero-rerender polygon-clipping repacks, lossless codec re-encoding,
opt-in non-LiDAR z15 quantization, and single-pack benchmarking for `.zim + .zim.idx`
archives.
"""

from __future__ import annotations

OPTIMIZE_REPORT_SCHEMA: str = "nosignal.optimize-report.v1"
OPTIMIZE_BENCHMARK_SCHEMA: str = "nosignal.optimize-benchmark.v1"
DEFAULT_HALO_TILES: int = 2
DEFAULT_TERRAIN_CODEC: str = "webp_lossless_m4_q90"
DEFAULT_LANDCOVER_CODEC: str = "png_indexed4_oxipng"

from terrazim.optimize.benchmark import (
    benchmark_pack,
    estimate_pack_savings_from_idx,
    validate_optimize_benchmark,
)
from terrazim.optimize.clip import (
    PolygonClipConfig,
    compute_kept_tiles_for_polygon,
    compute_residual_overlap_stats,
    load_region_polygon,
    tile_in_polygon_halo,
    tile_to_shard_key,
    verify_cross_border_seam,
)
from terrazim.optimize.codecs import (
    LANDCOVER_CODECS,
    TERRAIN_CODECS,
    CodecResult,
    quantize_non_lidar_z15,
    reencode_landcover_tile,
    reencode_quantized_terrain_z15,
    reencode_terrain_webp,
    should_strip_coarse_tile,
)
from terrazim.optimize.repack import (
    RepackOptions,
    repack_zim_polygon_clip,
    validate_optimize_report,
)

__all__ = [
    "DEFAULT_HALO_TILES",
    "DEFAULT_LANDCOVER_CODEC",
    "DEFAULT_TERRAIN_CODEC",
    "LANDCOVER_CODECS",
    "OPTIMIZE_BENCHMARK_SCHEMA",
    "OPTIMIZE_REPORT_SCHEMA",
    "TERRAIN_CODECS",
    "CodecResult",
    "PolygonClipConfig",
    "RepackOptions",
    "benchmark_pack",
    "compute_kept_tiles_for_polygon",
    "compute_residual_overlap_stats",
    "estimate_pack_savings_from_idx",
    "load_region_polygon",
    "quantize_non_lidar_z15",
    "reencode_landcover_tile",
    "reencode_quantized_terrain_z15",
    "reencode_terrain_webp",
    "repack_zim_polygon_clip",
    "should_strip_coarse_tile",
    "tile_in_polygon_halo",
    "tile_to_shard_key",
    "validate_optimize_benchmark",
    "validate_optimize_report",
    "verify_cross_border_seam",
]
