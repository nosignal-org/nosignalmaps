"""Tiered Mapbox Terrain-RGB land elevation & 1m LiDAR tile generator (lossless WebP)."""

from __future__ import annotations

import atexit
import io
import json
import logging
import multiprocessing
import os
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ.setdefault("GDAL_CACHEMAX", "256")

import mercantile
import numpy as np
import rasterio
from PIL import Image
from pyproj import Geod
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.warp import reproject, transform_bounds
from shapely.geometry import box

from terrazim.config import (
    COPERNICUS_30M_URL,
    PILOT_BBOX,
    PILOT_DATA_DIR,
    PILOT_DIST_DIR,
    PILOT_REGION,
    USGS_1M_URLS,
    USGS_10M_URL,
)

logger = logging.getLogger(__name__)

HALO = 2
TILE_SIZE = 256
BUF = TILE_SIZE + 2 * HALO  # 260
TERRAIN_OFFSET = -10000.0
TERRAIN_STEP = 0.1
NODATA_ELEV = -9999.0
LAND_MIN_ELEV = -500.0
LAND_MAX_ELEV = 9000.0
WEB_MERCATOR_CRS = CRS.from_epsg(3857)
MAX_OPEN_HANDLES = 64

_RASTER_HANDLES: OrderedDict[str, tuple[rasterio.DatasetReader, tuple[float, float, float, float]]] = (
    OrderedDict()
)
_BOUNDS_3857_CACHE: dict[str, tuple[float, float, float, float]] = {}


def clear_raster_cache() -> None:
    """Close and clear all cached raster handles in the current worker."""
    for ds, _ in _RASTER_HANDLES.values():
        try:
            ds.close()
        except Exception:
            pass
    _RASTER_HANDLES.clear()
    _BOUNDS_3857_CACHE.clear()


def get_cached_dataset(
    path: Path,
) -> tuple[rasterio.DatasetReader, tuple[float, float, float, float]]:
    """Open *path* with a bounded LRU handle cache (`MAX_OPEN_HANDLES`)."""
    key = str(Path(path).resolve())
    cached = _RASTER_HANDLES.get(key)
    if cached is not None:
        if not cached[0].closed:
            _RASTER_HANDLES.move_to_end(key)
            return cached
        _RASTER_HANDLES.pop(key, None)

    while len(_RASTER_HANDLES) >= MAX_OPEN_HANDLES:
        _, (old_ds, _) = _RASTER_HANDLES.popitem(last=False)
        try:
            old_ds.close()
        except Exception:
            pass

    ds = rasterio.open(key)
    bounds_3857 = _BOUNDS_3857_CACHE.get(key)
    if bounds_3857 is None:
        src_crs = ds.crs or CRS.from_epsg(4326)
        bounds_3857 = transform_bounds(src_crs, WEB_MERCATOR_CRS, *ds.bounds, densify_pts=16)
        _BOUNDS_3857_CACHE[key] = bounds_3857
    _RASTER_HANDLES[key] = (ds, bounds_3857)
    return ds, bounds_3857


def _bounds_intersect(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def bbox_area_km2(bbox: tuple[float, float, float, float]) -> float:
    """Return geodesic area in square kilometers for `(west, south, east, north)`."""
    geod = Geod(ellps="WGS84")
    area_m2, _ = geod.geometry_area_perimeter(box(*bbox))
    return abs(float(area_m2)) / 1_000_000.0


def encode_terrain_rgb(elev_m: np.ndarray) -> np.ndarray:
    """Encode 2D elevation array (meters) to Mapbox Terrain-RGB uint8 `(H, W, 3)`."""
    clamped = np.clip(np.asarray(elev_m, dtype=np.float64), TERRAIN_OFFSET, 1667721.5)
    encoded = np.round((clamped - TERRAIN_OFFSET) / TERRAIN_STEP).astype(np.int64)
    r = ((encoded >> 16) & 0xFF).astype(np.uint8)
    g = ((encoded >> 8) & 0xFF).astype(np.uint8)
    b = (encoded & 0xFF).astype(np.uint8)
    return np.stack([r, g, b], axis=-1)


def decode_terrain_rgb(rgb: np.ndarray) -> np.ndarray:
    """Decode Mapbox Terrain-RGB `(H, W, 3)` uint8 array back to meters."""
    arr = np.asarray(rgb, dtype=np.float64)
    r = arr[..., 0]
    g = arr[..., 1]
    b = arr[..., 2]
    return TERRAIN_OFFSET + ((r * 65536.0 + g * 256.0 + b) * TERRAIN_STEP)


def _halo_window_3857(z: int, x: int, y: int) -> tuple[tuple[float, float, float, float], rasterio.Affine]:
    bounds = mercantile.xy_bounds(x, y, z)
    px_x = (bounds.right - bounds.left) / TILE_SIZE
    px_y = (bounds.top - bounds.bottom) / TILE_SIZE
    halo_bounds = (
        bounds.left - HALO * px_x,
        bounds.bottom - HALO * px_y,
        bounds.right + HALO * px_x,
        bounds.top + HALO * px_y,
    )
    dst_transform = from_bounds(*halo_bounds, BUF, BUF)
    return halo_bounds, dst_transform


def composite_sources_into_buffer(
    raster_sources_ordered: list[Path],
    halo_bounds: tuple[float, float, float, float],
    dst_transform: rasterio.Affine,
    *,
    nodata: float = NODATA_ELEV,
    resampling: Resampling = Resampling.cubic,
) -> tuple[np.ndarray, bool]:
    """Composite ordered rasters (lowest priority -> highest priority) into a 260x260 buffer.

    Higher-priority layers overwrite lower-priority layers only where pixels are finite,
    non-nodata, and within physical land elevation bounds (`-500m..9000m`), guaranteeing
    seamless fallback and zero nodata holes.
    """
    elev_buf = np.full((BUF, BUF), nodata, dtype=np.float32)
    any_data = False

    for src_path in raster_sources_ordered:
        if not Path(src_path).exists():
            continue
        ds, ds_bounds_3857 = get_cached_dataset(src_path)
        if not _bounds_intersect(halo_bounds, ds_bounds_3857):
            continue

        tmp = np.full((BUF, BUF), nodata, dtype=np.float32)
        src_nodata = ds.nodata if ds.nodata is not None else nodata
        reproject(
            source=rasterio.band(ds, 1),
            destination=tmp,
            src_transform=ds.transform,
            src_crs=ds.crs or CRS.from_epsg(4326),
            src_nodata=src_nodata,
            dst_transform=dst_transform,
            dst_crs=WEB_MERCATOR_CRS,
            dst_nodata=nodata,
            resampling=resampling,
        )
        valid = (
            np.isfinite(tmp)
            & (tmp != np.float32(nodata))
            & (tmp >= np.float32(LAND_MIN_ELEV))
            & (tmp <= np.float32(LAND_MAX_ELEV))
        )
        if np.any(valid):
            elev_buf[valid] = tmp[valid]
            any_data = True

    return elev_buf, any_data


def _fill_border_nodata(elev_buf: np.ndarray, missing: np.ndarray) -> np.ndarray:
    """Propagate valid edge elevations into any uncovered outer-tile nodata pixels."""
    out = elev_buf.copy()
    h, w = out.shape
    # Horizontal left-to-right then right-to-left
    valid = ~missing
    for c in range(1, w):
        fill = (~valid[:, c]) & valid[:, c - 1]
        if np.any(fill):
            out[fill, c] = out[fill, c - 1]
            valid[fill, c] = True
    for c in range(w - 2, -1, -1):
        fill = (~valid[:, c]) & valid[:, c + 1]
        if np.any(fill):
            out[fill, c] = out[fill, c + 1]
            valid[fill, c] = True
    # Vertical top-to-bottom then bottom-to-top
    for r in range(1, h):
        fill = (~valid[r, :]) & valid[r - 1, :]
        if np.any(fill):
            out[r, fill] = out[r - 1, fill]
            valid[r, fill] = True
    for r in range(h - 2, -1, -1):
        fill = (~valid[r, :]) & valid[r + 1, :]
        if np.any(fill):
            out[r, fill] = out[r + 1, fill]
            valid[r, fill] = True
    return out


def render_terrain_tile(
    z: int,
    x: int,
    y: int,
    raster_sources_ordered: list[Path],
    *,
    nodata: float = NODATA_ELEV,
    fallback_elev_m: float | None = None,
    resampling: Resampling = Resampling.cubic,
) -> tuple[bytes, float, float]:
    """Render one `256x256` lossless WebP Terrain-RGB tile using a 2-px halo (`BUF=260`).

    Returns `(webp_bytes, min_elev_m, max_elev_m)`.
    """
    halo_bounds, dst_transform = _halo_window_3857(z, x, y)
    elev_buf, any_data = composite_sources_into_buffer(
        raster_sources_ordered,
        halo_bounds,
        dst_transform,
        nodata=nodata,
        resampling=resampling,
    )

    missing = (~np.isfinite(elev_buf)) | (elev_buf == np.float32(nodata))
    if np.any(missing):
        if fallback_elev_m is not None:
            elev_buf[missing] = np.float32(fallback_elev_m)
        elif any_data:
            elev_buf = _fill_border_nodata(elev_buf, missing)
            still_missing = (~np.isfinite(elev_buf)) | (elev_buf == np.float32(nodata))
            if np.any(still_missing):
                elev_buf[still_missing] = np.float32(0.0)
        else:
            elev_buf[missing] = np.float32(0.0)

    cropped = elev_buf[HALO : HALO + TILE_SIZE, HALO : HALO + TILE_SIZE]
    tile_min = float(np.min(cropped))
    tile_max = float(np.max(cropped))

    rgb = encode_terrain_rgb(cropped)
    img = Image.fromarray(rgb, mode="RGB")
    buf = io.BytesIO()
    img.save(buf, format="WEBP", lossless=True, quality=100)
    return buf.getvalue(), tile_min, tile_max


def _init_worker() -> None:
    clear_raster_cache()
    atexit.register(clear_raster_cache)


def _worker_render_batch(
    args: tuple[str, list[tuple[int, int, int]], str, list[str]],
) -> tuple[str, int, int, dict[int, list[int]], float, float]:
    tier_key, tiles, out_dir_str, sources_strs = args
    out_dir = Path(out_dir_str)
    sources = [Path(s) for s in sources_strs]

    written = 0
    total_bytes = 0
    by_zoom: dict[int, list[int]] = {}
    min_elev = float("inf")
    max_elev = float("-inf")

    for z, x, y in tiles:
        webp_bytes, tmin, tmax = render_terrain_tile(z, x, y, sources)
        tile_path = out_dir / str(z) / str(x) / f"{y}.webp"
        tile_path.parent.mkdir(parents=True, exist_ok=True)
        tile_path.write_bytes(webp_bytes)

        sz = len(webp_bytes)
        written += 1
        total_bytes += sz
        z_stats = by_zoom.setdefault(z, [0, 0])
        z_stats[0] += 1
        z_stats[1] += sz
        min_elev = min(min_elev, tmin)
        max_elev = max(max_elev, tmax)

    return tier_key, written, total_bytes, by_zoom, min_elev, max_elev


def render_tiered_terrain_tiles(
    bbox: tuple[float, float, float, float] = PILOT_BBOX,
    *,
    cop30_path: Path | None = None,
    usgs10m_path: Path | None = None,
    usgs1m_path: Path | None = None,
    output_dir: Path | None = None,
    manifest_path: Path | None = None,
    base_zooms: tuple[int, ...] = (8, 9, 10, 11, 12, 13),
    lidar_zooms: tuple[int, ...] = (14, 15),
    generate_compare: bool = True,
    workers: int = 4,
    region: str = PILOT_REGION,
) -> dict[str, Any]:
    """Render tiered lossless WebP Terrain-RGB tile trees and emit `manifest.json`.

    Trees written under `output_dir` (default `dist/yosemite/tiles/`):
      - `terrain-base/{z}/{x}/{y}.webp` for `z=8..13` (`cop30` for `z8..11`, `usgs10m > cop30` for `z12..13`)
      - `terrain-lidar/{z}/{x}/{y}.webp` for `z=14..15` (`usgs1m > usgs10m > cop30`)
      - `terrain-30m-compare/{z}/{x}/{y}.webp` for `z=14..15` (`cop30` only for A/B comparison)
    """
    data_dir = PILOT_DATA_DIR
    cop30 = Path(cop30_path or (data_dir / "cop30.tif"))
    usgs10m = Path(usgs10m_path or (data_dir / "usgs10m.tif"))
    usgs1m = Path(usgs1m_path or (data_dir / "usgs1m.tif"))

    tiles_root = Path(output_dir or (PILOT_DIST_DIR / "tiles"))
    tiles_root.mkdir(parents=True, exist_ok=True)
    m_path = Path(manifest_path or (tiles_root.parent / "manifest.json"))

    if not cop30.exists():
        raise FileNotFoundError(f"Missing Copernicus 30m DEM: {cop30}")

    base_dir = tiles_root / "terrain-base"
    lidar_dir = tiles_root / "terrain-lidar"
    compare_dir = tiles_root / "terrain-30m-compare"

    w, s, e, n = bbox
    area_km2 = bbox_area_km2(bbox)

    batches: list[tuple[str, list[tuple[int, int, int]], str, list[str]]] = []

    def _enqueue(tier_key: str, tiles: list[tuple[int, int, int]], out_dir: Path, srcs: list[Path]) -> None:
        if not tiles:
            return
        src_strs = [str(p) for p in srcs if p.exists()]
        if not src_strs:
            return
        if workers <= 1:
            batches.append((tier_key, tiles, str(out_dir), src_strs))
            return
        chunk = max(1, min(64, (len(tiles) + workers - 1) // workers))
        for i in range(0, len(tiles), chunk):
            batches.append((tier_key, tiles[i : i + chunk], str(out_dir), src_strs))

    # 1. terrain-base: z8..11 cop30, z12..13 usgs10m with cop30 fallback
    for z in base_zooms:
        ztiles = [(t.z, t.x, t.y) for t in mercantile.tiles(w, s, e, n, [z])]
        if z <= 11 or not usgs10m.exists():
            srcs = [cop30]
        else:
            srcs = [cop30, usgs10m]  # lowest -> highest priority
        _enqueue("terrain-base", ztiles, base_dir, srcs)

    # 2. terrain-lidar: z14..15 usgs1m > usgs10m > cop30
    lidar_srcs = [p for p in (cop30, usgs10m, usgs1m) if p.exists()]
    for z in lidar_zooms:
        ztiles = [(t.z, t.x, t.y) for t in mercantile.tiles(w, s, e, n, [z])]
        _enqueue("terrain-lidar", ztiles, lidar_dir, lidar_srcs)
        if generate_compare:
            _enqueue("terrain-30m-compare", ztiles, compare_dir, [cop30])

    tier_keys = ["terrain-base", "terrain-lidar"]
    if generate_compare:
        tier_keys.append("terrain-30m-compare")

    accum: dict[str, dict[str, Any]] = {
        k: {
            "tile_count": 0,
            "total_bytes": 0,
            "by_zoom": {},
            "elev_min_m": float("inf"),
            "elev_max_m": float("-inf"),
        }
        for k in tier_keys
    }

    total_tiles = sum(len(b[1]) for b in batches)
    if batches:
        clear_raster_cache()
        if workers <= 1 or total_tiles < 8:
            _init_worker()
            results = [_worker_render_batch(b) for b in batches]
        else:
            with ProcessPoolExecutor(
                max_workers=workers,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_init_worker,
            ) as pool:
                results = list(pool.map(_worker_render_batch, batches))

        for tier_key, written, tbytes, by_z, tmin, tmax in results:
            entry = accum[tier_key]
            entry["tile_count"] += written
            entry["total_bytes"] += tbytes
            entry["elev_min_m"] = min(entry["elev_min_m"], tmin)
            entry["elev_max_m"] = max(entry["elev_max_m"], tmax)
            for z, (zc, zb) in by_z.items():
                zkey = str(z)
                prev = entry["by_zoom"].setdefault(zkey, {"tile_count": 0, "total_bytes": 0})
                prev["tile_count"] += zc
                prev["total_bytes"] += zb

    clear_raster_cache()

    tiers_manifest: dict[str, Any] = {}
    for key, entry in accum.items():
        tc = entry["tile_count"]
        tb = entry["total_bytes"]
        by_zoom_formatted: dict[str, Any] = {}
        for zkey, zval in sorted(entry["by_zoom"].items(), key=lambda kv: int(kv[0])):
            zc = zval["tile_count"]
            zb = zval["total_bytes"]
            by_zoom_formatted[zkey] = {
                "tile_count": zc,
                "total_bytes": zb,
                "bytes_per_tile": round(zb / zc, 2) if zc else 0.0,
                "bytes_per_km2": round(zb / area_km2, 2) if area_km2 > 0 else 0.0,
            }
        tiers_manifest[key] = {
            "tile_count": tc,
            "total_bytes": tb,
            "bytes_per_tile": round(tb / tc, 2) if tc else 0.0,
            "bytes_per_km2": round(tb / area_km2, 2) if area_km2 > 0 else 0.0,
            "elev_min_m": round(entry["elev_min_m"], 2) if tc else None,
            "elev_max_m": round(entry["elev_max_m"], 2) if tc else None,
            "zooms": [int(z) for z in by_zoom_formatted.keys()],
            "by_zoom": by_zoom_formatted,
        }

    # Global elevation range across primary tiers (base + lidar)
    primary_mins = [
        tiers_manifest[k]["elev_min_m"]
        for k in ("terrain-base", "terrain-lidar")
        if tiers_manifest.get(k, {}).get("elev_min_m") is not None
    ]
    primary_maxs = [
        tiers_manifest[k]["elev_max_m"]
        for k in ("terrain-base", "terrain-lidar")
        if tiers_manifest.get(k, {}).get("elev_max_m") is not None
    ]

    manifest: dict[str, Any] = {
        "region": region,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "bbox": list(bbox),
        "area_km2": round(area_km2, 4),
        "encoding": {
            "scheme": "mapbox-terrain-rgb",
            "format": "webp-lossless",
            "tile_size": TILE_SIZE,
            "halo_px": HALO,
            "buf_px": BUF,
            "offset_m": TERRAIN_OFFSET,
            "step_m": TERRAIN_STEP,
        },
        "elev_min_m": min(primary_mins) if primary_mins else None,
        "elev_max_m": max(primary_maxs) if primary_maxs else None,
        "sources": [
            {
                "id": "cop30",
                "label": "Copernicus GLO-30 DEM (30m)",
                "zooms": [z for z in base_zooms if z <= 11],
                "url": COPERNICUS_30M_URL,
                "local_path": str(cop30),
            },
            {
                "id": "usgs10m",
                "label": "USGS 3DEP 1/3 arc-second (~10m)",
                "zooms": [z for z in base_zooms if z >= 12],
                "url": USGS_10M_URL,
                "local_path": str(usgs10m),
                "present": usgs10m.exists(),
            },
            {
                "id": "usgs1m",
                "label": "USGS 3DEP 1m Bare-Earth LiDAR (CA_YosemiteNP_2019_D19)",
                "zooms": list(lidar_zooms),
                "urls": list(USGS_1M_URLS),
                "local_path": str(usgs1m),
                "present": usgs1m.exists(),
            },
        ],
        "tiers": tiers_manifest,
    }
    m_path.parent.mkdir(parents=True, exist_ok=True)
    m_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
