"""Tests for Terrain-RGB encoding, BUF=260 halo continuity, and 3-tier fallback."""

from __future__ import annotations

import io
import json
from pathlib import Path

import mercantile
import numpy as np
import rasterio
from PIL import Image
from rasterio.crs import CRS
from rasterio.transform import from_bounds

from terrazim.tiles.terrain_rgb import (
    BUF,
    HALO,
    NODATA_ELEV,
    TILE_SIZE,
    decode_terrain_rgb,
    encode_terrain_rgb,
    render_terrain_tile,
    render_tiered_terrain_tiles,
)


def _write_synthetic_dem(
    path: Path,
    bounds_4326: tuple[float, float, float, float],
    arr: np.ndarray,
    *,
    nodata: float = NODATA_ELEV,
) -> Path:
    h, w = arr.shape
    transform = from_bounds(*bounds_4326, w, h)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=1,
        dtype="float32",
        crs=CRS.from_epsg(4326),
        transform=transform,
        nodata=nodata,
    ) as dst:
        dst.write(arr.astype(np.float32), 1)
    return path


def test_terrain_rgb_roundtrip_and_negative_land_elevations() -> None:
    # Include Death Valley (-86m), sea level (0m), Yosemite (1200..2700m), Everest (8848.9m)
    elev = np.array(
        [
            [-420.0, -86.3, 0.0, 1216.4],
            [1555.7, 2307.1, 2694.8, 8848.9],
        ],
        dtype=np.float64,
    )
    rgb = encode_terrain_rgb(elev)
    assert rgb.shape == (2, 4, 3)
    assert rgb.dtype == np.uint8

    decoded = decode_terrain_rgb(rgb)
    max_err = float(np.max(np.abs(decoded - elev)))
    assert max_err <= 0.051, f"Expected <= 0.1m quantization accuracy, got {max_err}m"
    # Verify NO sea-masking: negative land elevations stay negative
    assert decoded[0, 0] < -419.0
    assert decoded[0, 1] < -86.0


def test_halo_border_continuity_across_adjacent_tiles(tmp_path: Path) -> None:
    assert BUF == TILE_SIZE + 2 * HALO == 260
    # Smooth planar ramp spanning two horizontally and vertically adjacent z=12 tiles
    w_tile = mercantile.bounds(686, 1583, 12)
    e_tile = mercantile.bounds(687, 1583, 12)
    s_tile = mercantile.bounds(686, 1584, 12)
    bbox = (
        w_tile.west - 0.05,
        s_tile.south - 0.05,
        e_tile.east + 0.05,
        w_tile.north + 0.05,
    )
    rows, cols = 256, 256
    xs = np.linspace(1000.0, 2200.0, cols, dtype=np.float32)
    ys = np.linspace(2600.0, 1400.0, rows, dtype=np.float32)
    grid = ys[:, None] + (xs[None, :] - 1000.0) * 0.5

    dem_path = _write_synthetic_dem(tmp_path / "ramp.tif", bbox, grid)

    left_bytes, _, _ = render_terrain_tile(12, 686, 1583, [dem_path])
    right_bytes, _, _ = render_terrain_tile(12, 687, 1583, [dem_path])
    bottom_bytes, _, _ = render_terrain_tile(12, 686, 1584, [dem_path])

    left_arr = decode_terrain_rgb(np.array(Image.open(io.BytesIO(left_bytes))))
    right_arr = decode_terrain_rgb(np.array(Image.open(io.BytesIO(right_bytes))))
    bottom_arr = decode_terrain_rgb(np.array(Image.open(io.BytesIO(bottom_bytes))))

    assert left_arr.shape == (256, 256)
    # Adjacent horizontal seam: step across tile boundary should match interior column step
    interior_step_x = np.abs(left_arr[:, -1] - left_arr[:, -2])
    seam_step_x = np.abs(right_arr[:, 0] - left_arr[:, -1])
    assert np.max(np.abs(seam_step_x - interior_step_x)) < 0.25

    # Adjacent vertical seam: step across tile boundary should match interior row step
    interior_step_y = np.abs(left_arr[-1, :] - left_arr[-2, :])
    seam_step_y = np.abs(bottom_arr[0, :] - left_arr[-1, :])
    assert np.max(np.abs(seam_step_y - interior_step_y)) < 0.25


def test_three_tier_priority_fallback_fills_nodata_holes(tmp_path: Path) -> None:
    # Choose one z=14 tile in Yosemite and verify 1m > 10m > 30m compositing with zero holes
    z, x, y = 14, 2747, 6336
    tb = mercantile.bounds(x, y, z)
    full_bbox = (tb.west - 0.001, tb.south - 0.001, tb.east + 0.001, tb.north + 0.001)

    # Tier 30m: covers 100% at 1000m
    arr30 = np.full((64, 64), 1000.0, dtype=np.float32)
    p30 = _write_synthetic_dem(tmp_path / "cop30.tif", full_bbox, arr30)

    # Tier 10m: covers 100% at 1500m EXCEPT a central nodata hole (rows 24..40, cols 24..40)
    arr10 = np.full((64, 64), 1500.0, dtype=np.float32)
    arr10[24:40, 24:40] = NODATA_ELEV
    p10 = _write_synthetic_dem(tmp_path / "usgs10m.tif", full_bbox, arr10)

    # Tier 1m: covers 100% at 2000m EXCEPT a wider central nodata hole (rows 16..48, cols 16..48)
    # Inside tile tb (~rows 3..61, cols 3..61):
    #   - outer ring: 1m wins -> ~2000m
    #   - middle ring (16..24, 40..48): 1m is nodata -> 10m fills -> ~1500m
    #   - inner core (24..40): both 1m and 10m are nodata -> 30m fills -> ~1000m
    arr1 = np.full((64, 64), 2000.0, dtype=np.float32)
    arr1[16:48, 16:48] = NODATA_ELEV
    p1 = _write_synthetic_dem(tmp_path / "usgs1m.tif", full_bbox, arr1)

    webp_bytes, tmin, tmax = render_terrain_tile(z, x, y, [p30, p10, p1])
    decoded = decode_terrain_rgb(np.array(Image.open(io.BytesIO(webp_bytes))))

    assert tmin >= 999.0 and tmax <= 2001.0
    assert np.all(np.isfinite(decoded))
    assert np.all(decoded > 900.0), "No nodata holes allowed"
    assert np.any(np.abs(decoded - 2000.0) < 1.0), "1m tier did not take top priority"
    assert np.any(np.abs(decoded - 1500.0) < 1.0), "10m fallback did not fill 1m hole"
    assert np.any(np.abs(decoded - 1000.0) < 1.0), "30m fallback did not fill 1m+10m hole"


def test_render_tiered_terrain_tiles_emits_trees_and_manifest(tmp_path: Path) -> None:
    bbox = (-119.62, 37.73, -119.58, 37.76)
    padded = (bbox[0] - 0.03, bbox[1] - 0.03, bbox[2] + 0.03, bbox[3] + 0.03)
    p30 = _write_synthetic_dem(tmp_path / "cop30.tif", padded, np.full((64, 64), 1200.0, dtype=np.float32))
    p10 = _write_synthetic_dem(tmp_path / "usgs10m.tif", padded, np.full((64, 64), 1600.0, dtype=np.float32))
    p1 = _write_synthetic_dem(
        tmp_path / "usgs1m.tif",
        (bbox[0], bbox[1], -119.60, bbox[3]),  # partial coverage
        np.full((64, 64), 2200.0, dtype=np.float32),
    )

    tiles_out = tmp_path / "dist" / "tiles"
    manifest_out = tmp_path / "dist" / "manifest.json"
    manifest = render_tiered_terrain_tiles(
        bbox=bbox,
        cop30_path=p30,
        usgs10m_path=p10,
        usgs1m_path=p1,
        output_dir=tiles_out,
        manifest_path=manifest_out,
        base_zooms=(11, 12, 13),
        lidar_zooms=(14,),
        generate_compare=True,
        workers=1,
    )

    assert manifest_out.exists()
    loaded = json.loads(manifest_out.read_text(encoding="utf-8"))
    assert loaded["tiers"]["terrain-base"]["tile_count"] > 0
    assert loaded["tiers"]["terrain-lidar"]["tile_count"] > 0
    assert loaded["tiers"]["terrain-30m-compare"]["tile_count"] == loaded["tiers"]["terrain-lidar"]["tile_count"]
    assert (tiles_out / "terrain-base").exists()
    assert (tiles_out / "terrain-lidar").exists()
    assert (tiles_out / "terrain-30m-compare").exists()
    assert loaded["elev_min_m"] >= 1199.0
    assert loaded["elev_max_m"] <= 2201.0
