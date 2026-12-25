"""ESA WorldCover 2021 (10 m, CC-BY 4.0) COG fetcher and categorical macro-block tiler.

Produces 4-bit categorical PNG tiles (`z6-z13`) matching `rf_clutter_<region>.zim`
(`openmapzim.rf-clutter-config.v1`) so one compact `--data-only` pack drives both
HAM-UI ITU-R P.833 RF clutter attenuation and T.REX-style 2D topo landcover shading.
"""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
import io
import logging
import math
import multiprocessing
import os
from pathlib import Path
import time
from typing import Callable, Iterable, Iterator

import mercantile
import numpy as np
from PIL import Image
import requests

from terrazim.regions import REGIONS, RegionSpec

logger = logging.getLogger(__name__)

WORLDCOVER_BASE_URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map"
WORLDCOVER_ATTRIBUTION = "ESA WorldCover 2021 v200 (CC-BY 4.0)"

NODATA_SENTINEL = 255
TILE_SIZE = 256
DEFAULT_MIN_ZOOM = 6
DEFAULT_MAX_ZOOM = 13
MACRO_ZOOM = 9

# Backwards-compatible with viewer/src/tools/ham/rf_physics.ts (codes 0-5 unchanged).
CLUTTER_CLASSES: dict[str, str] = {
    "0": "open",
    "1": "water",
    "2": "shrub",
    "3": "forest",
    "4": "suburban",
    "5": "urban",
    "6": "wetland",
    "7": "bare_rock_sand",
    "8": "snow_ice",
}

# 256-entry lookup table mapping ESA WorldCover v200 uint8 values -> 4-bit clutter class.
# ESA value 0 is nodata and maps to NODATA_SENTINEL (255) during pyramid construction.
ESA_TO_CLUTTER_LUT = np.full(256, NODATA_SENTINEL, dtype=np.uint8)
ESA_TO_CLUTTER_LUT[10] = 3   # Tree cover -> forest
ESA_TO_CLUTTER_LUT[20] = 2   # Shrubland -> shrub
ESA_TO_CLUTTER_LUT[30] = 0   # Grassland -> open
ESA_TO_CLUTTER_LUT[40] = 0   # Cropland -> open
ESA_TO_CLUTTER_LUT[50] = 5   # Built-up -> urban
ESA_TO_CLUTTER_LUT[60] = 7   # Bare / sparse vegetation -> bare_rock_sand
ESA_TO_CLUTTER_LUT[70] = 8   # Snow and ice -> snow_ice
ESA_TO_CLUTTER_LUT[80] = 1   # Permanent water bodies -> water
ESA_TO_CLUTTER_LUT[90] = 6   # Herbaceous wetland -> wetland
ESA_TO_CLUTTER_LUT[95] = 3   # Mangroves -> forest
ESA_TO_CLUTTER_LUT[100] = 0  # Moss and lichen -> open

PILOT_SUBREGION_SLUGS: frozenset[str] = frozenset({
    "us-ca-yosemite",
    "us-nc-pisgah",
    "us-co-front-range",
    "us-ut-moab",
    "us-wy-tetons",
    "us-ut-zion",
    "us-ut-bryce",
    "us-wa-olympic",
    "us-ut-wasatch",
})

CONUS_SUPER_REGION_SLUGS: frozenset[str] = frozenset({
    "us-conus-nw",
    "us-conus-sw",
    "us-conus-central",
    "us-conus-ne",
    "us-conus-se",
})

ALASKA_HAWAII_SLUGS: frozenset[str] = frozenset({
    "us-hi",
    "us-ak-southcentral",
    "us-ak-southeast",
    "us-ak-interior-west",
    "us-ak-aleutians",
})


def _make_uniform_png(class_val: int, size: int = TILE_SIZE) -> bytes:
    buf = io.BytesIO()
    arr = np.full((size, size), class_val, dtype=np.uint8)
    Image.fromarray(arr, mode="L").save(buf, format="PNG", compress_level=4)
    return buf.getvalue()


UNIFORM_PNGS: dict[int, bytes] = {c: _make_uniform_png(c) for c in range(9)}


def resolve_landcover_wave(wave: str) -> list[str]:
    """Return canonical region slugs for a named landcover build wave."""
    w = wave.strip().lower()
    all_slugs = list(REGIONS.keys())
    if w == "pilot":
        return [s for s in all_slugs if s in PILOT_SUBREGION_SLUGS]
    if w == "conus-states":
        return [
            s
            for s in all_slugs
            if s.startswith("us-")
            and s not in PILOT_SUBREGION_SLUGS
            and s not in CONUS_SUPER_REGION_SLUGS
            and s not in ALASKA_HAWAII_SLUGS
        ]
    if w == "us-all":
        return [
            s
            for s in all_slugs
            if s.startswith("us-")
            and s not in PILOT_SUBREGION_SLUGS
            and s not in CONUS_SUPER_REGION_SLUGS
        ]
    if w == "canada":
        return [s for s in all_slugs if s.startswith("ca-")]
    if w == "north-america":
        return [
            s
            for s in all_slugs
            if s not in PILOT_SUBREGION_SLUGS and s not in CONUS_SUPER_REGION_SLUGS
        ]
    if w == "conus":
        return [s for s in all_slugs if s in CONUS_SUPER_REGION_SLUGS]
    raise ValueError(
        f"Unknown landcover wave {wave!r}. Expected one of: "
        "pilot, conus-states, us-all, canada, north-america, conus."
    )


def bbox_area_approx_km2(bbox: tuple[float, float, float, float]) -> float:
    """Approximate bounding-box area in km² for LPT scheduling."""
    w, s, e, n = bbox
    mid_lat = math.radians(0.5 * (s + n))
    dx_km = max(0.0, e - w) * 111.32 * max(0.05, math.cos(mid_lat))
    dy_km = max(0.0, n - s) * 110.574
    return dx_km * dy_km


def worldcover_tile_key(lat_deg: int, lon_deg: int) -> str:
    """Format an ESA WorldCover 3°x3° tile key such as `N36W084`."""
    ns = "N" if lat_deg >= 0 else "S"
    ew = "E" if lon_deg >= 0 else "W"
    return f"{ns}{abs(lat_deg):02d}{ew}{abs(lon_deg):03d}"


def worldcover_cog_url(key: str) -> str:
    """Return the anonymous HTTPS URL for an ESA WorldCover 2021 v200 COG."""
    return f"{WORLDCOVER_BASE_URL}/ESA_WorldCover_10m_2021_v200_{key}_Map.tif"


def worldcover_tile_keys_for_bbox(bbox: tuple[float, float, float, float]) -> list[str]:
    """Return sorted 3°x3° ESA WorldCover tile keys intersecting `[west, south, east, north]`."""
    west, south, east, north = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    if west >= east or south >= north:
        return []

    eps = 1e-9
    w_clamped = max(-180.0, min(180.0 - eps, west))
    e_clamped = max(w_clamped + eps, min(180.0 - eps, east - eps))
    s_clamped = max(-90.0, min(90.0 - eps, south))
    n_clamped = max(s_clamped + eps, min(90.0 - eps, north - eps))

    lat_start = 3 * math.floor(s_clamped / 3.0)
    lat_end = 3 * math.floor(n_clamped / 3.0)
    lon_start = 3 * math.floor(w_clamped / 3.0)
    lon_end = 3 * math.floor(e_clamped / 3.0)

    keys: list[str] = []
    for lat in range(lat_start, lat_end + 1, 3):
        if lat < -60 or lat >= 84:
            continue
        for lon in range(lon_start, lon_end + 1, 3):
            if lon < -180 or lon >= 180:
                continue
            keys.append(worldcover_tile_key(lat, lon))
    return sorted(set(keys))


def _cog_filename(key: str) -> str:
    return f"ESA_WorldCover_10m_2021_v200_{key}_Map.tif"


def _download_one_cog(
    key: str,
    cache_dir: Path,
    timeout_s: int,
    max_attempts: int = 3,
) -> tuple[str, Path | None, str]:
    tif_path = cache_dir / _cog_filename(key)
    miss_path = cache_dir / f"{key}.missing"
    if tif_path.is_file() and tif_path.stat().st_size > 0:
        return key, tif_path, "cached"
    if miss_path.is_file():
        return key, None, "missing_cached"

    url = worldcover_cog_url(key)
    part_path = cache_dir / f"{tif_path.name}.{os.getpid()}.part"

    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            with requests.get(url, stream=True, timeout=timeout_s) as resp:
                if resp.status_code in (403, 404):
                    miss_path.touch()
                    return key, None, "missing"
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"HTTP {resp.status_code} for {url}", response=resp)
                resp.raise_for_status()
                with part_path.open("wb") as f:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f.write(chunk)
            if part_path.stat().st_size == 0:
                part_path.unlink(missing_ok=True)
                raise IOError(f"Empty download for {url}")
            os.replace(part_path, tif_path)
            return key, tif_path, "downloaded"
        except Exception as exc:
            part_path.unlink(missing_ok=True)
            last_err = exc
            if attempt < max_attempts:
                time.sleep(min(20.0, 2.0 ** attempt))

    raise RuntimeError(f"Failed downloading ESA WorldCover COG {key} after {max_attempts} attempts: {last_err}")


def ensure_worldcover_cogs(
    keys: Iterable[str],
    cache_dir: Path,
    *,
    max_workers: int = 24,
    timeout_s: int = 60,
    progress_cb: Callable[[int, int, str, str], None] | None = None,
) -> dict[str, Path | None]:
    """Ensure all requested ESA WorldCover 3°x3° COGs are cached locally (or marked missing)."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    unique_keys = sorted(set(keys))
    result: dict[str, Path | None] = {}
    if not unique_keys:
        return result

    pending: list[str] = []
    done = 0
    total = len(unique_keys)
    for k in unique_keys:
        tif_path = cache_dir / _cog_filename(k)
        miss_path = cache_dir / f"{k}.missing"
        if tif_path.is_file() and tif_path.stat().st_size > 0:
            result[k] = tif_path
            done += 1
        elif miss_path.is_file():
            result[k] = None
            done += 1
        else:
            pending.append(k)

    if progress_cb and done:
        progress_cb(done, total, "cache", f"{done}/{total} already cached")

    if not pending:
        return result

    workers = max(1, min(int(max_workers), len(pending)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_download_one_cog, k, cache_dir, timeout_s) for k in pending]
        from concurrent.futures import as_completed

        for fut in as_completed(futures):
            k, path, status = fut.result()
            result[k] = path
            done += 1
            if progress_cb and (done % 10 == 0 or done == total or status == "downloaded" and total <= 25):
                progress_cb(done, total, k, status)

    return result


def _downsample_2x_categorical(arr: np.ndarray) -> np.ndarray:
    """Fast vectorized 2x2 categorical mode downsampling ignoring NODATA_SENTINEL (255)."""
    a = arr[0::2, 0::2]
    b = arr[0::2, 1::2]
    c = arr[1::2, 0::2]
    d = arr[1::2, 1::2]

    nd = NODATA_SENTINEL
    m_b = (b != nd) & ((b == c) | (b == d))
    m_c = (c != nd) & (c == d)
    first_valid = np.where(a != nd, a, np.where(b != nd, b, np.where(c != nd, c, d)))
    return np.where(m_b, b, np.where(m_c, c, first_valid)).astype(np.uint8, copy=False)


def encode_clutter_png(arr: np.ndarray) -> bytes:
    """Encode a 256x256 uint8 clutter class tile to PNG, fast-pathing uniform tiles."""
    if arr.dtype != np.uint8:
        arr = arr.astype(np.uint8, copy=False)
    v0 = int(arr[0, 0])
    if v0 != NODATA_SENTINEL and bool(np.all(arr == v0)):
        cached = UNIFORM_PNGS.get(v0)
        if cached is not None:
            return cached
    if bool(np.any(arr == NODATA_SENTINEL)):
        arr = np.where(arr == NODATA_SENTINEL, 0, arr).astype(np.uint8, copy=False)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="L").save(buf, format="PNG", compress_level=4)
    return buf.getvalue()


def _tile_range_for_bbox(bbox: tuple[float, float, float, float], z: int) -> tuple[int, int, int, int]:
    """Return inclusive `(x_min, y_min, x_max, y_max)` tile bounds at zoom `z` for WGS84 `bbox`."""
    w, s, e, n = bbox
    eps = 1e-9
    nw = mercantile.tile(max(-180.0, min(180.0 - eps, w)), min(85.0511, max(-85.0511, n - eps)), z)
    se = mercantile.tile(max(-180.0, min(180.0 - eps, e - eps)), min(85.0511, max(-85.0511, s + eps)), z)
    return (min(nw.x, se.x), min(nw.y, se.y), max(nw.x, se.x), max(nw.y, se.y))


# Per-worker LRU cache of open rasterio datasets (avoids repeated header opens).
_WORKER_DS_CACHE: OrderedDict[str, object] = OrderedDict()
_WORKER_DS_MAX = 6


def _get_worker_dataset(path_str: str):
    import rasterio

    ds = _WORKER_DS_CACHE.get(path_str)
    if ds is not None and not ds.closed:  # type: ignore[attr-defined]
        _WORKER_DS_CACHE.move_to_end(path_str)
        return ds
    ds = rasterio.open(path_str)
    _WORKER_DS_CACHE[path_str] = ds
    if len(_WORKER_DS_CACHE) > _WORKER_DS_MAX:
        _, old = _WORKER_DS_CACHE.popitem(last=False)
        try:
            old.close()  # type: ignore[attr-defined]
        except Exception:
            pass
    return ds


def _render_macro_block(
    args: tuple[
        int,
        int,
        int,
        int,
        int,
        tuple[str, ...],
        dict[int, tuple[int, int, int, int]],
    ],
) -> tuple[int, int, list[tuple[int, int, int, bytes]], np.ndarray | None]:
    """Worker: warp one macro-block at `max_zoom` and pyramid down to `macro_zoom`.

    Returns `(mx, my, encoded_tiles, macro_zoom_uint8_grid_or_none)`.
    """
    from rasterio.transform import from_bounds
    from rasterio.warp import Resampling, reproject

    macro_z, mx, my, min_zoom, max_zoom, cog_paths, zoom_ranges = args
    shift = max(0, max_zoom - macro_z)
    dim = TILE_SIZE * (1 << shift)

    mb_xy = mercantile.xy_bounds(mx, my, macro_z)
    dst_transform = from_bounds(mb_xy.left, mb_xy.bottom, mb_xy.right, mb_xy.top, dim, dim)
    dest = np.zeros((dim, dim), dtype=np.uint8)

    for p in cog_paths:
        ds = _get_worker_dataset(p)
        reproject(
            source=_rasterio_band1(ds),
            destination=dest,
            src_transform=ds.transform,
            src_crs=ds.crs,
            dst_transform=dst_transform,
            dst_crs="EPSG:3857",
            resampling=Resampling.nearest,
            src_nodata=0,
            dst_nodata=0,
            init_dest_nodata=False,
        )

    if not bool(np.any(dest)):
        return mx, my, [], None

    cur = ESA_TO_CLUTTER_LUT[dest]
    encoded: list[tuple[int, int, int, bytes]] = []
    macro_grid: np.ndarray | None = None

    for z in range(max_zoom, macro_z - 1, -1):
        z_shift = z - macro_z
        n_tiles = 1 << z_shift
        base_x = mx << z_shift
        base_y = my << z_shift
        xr0, yr0, xr1, yr1 = zoom_ranges.get(z, (0, 0, -1, -1))
        emit_this_z = z >= min_zoom

        if z == macro_z:
            if not bool(np.all(cur == NODATA_SENTINEL)):
                macro_grid = cur.copy()
                if emit_this_z and xr0 <= base_x <= xr1 and yr0 <= base_y <= yr1:
                    encoded.append((z, base_x, base_y, encode_clutter_png(cur)))
        else:
            if emit_this_z:
                ix0 = max(0, xr0 - base_x)
                ix1 = min(n_tiles - 1, xr1 - base_x)
                iy0 = max(0, yr0 - base_y)
                iy1 = min(n_tiles - 1, yr1 - base_y)
                for iy in range(iy0, iy1 + 1):
                    r0 = iy * TILE_SIZE
                    r1 = r0 + TILE_SIZE
                    for ix in range(ix0, ix1 + 1):
                        c0 = ix * TILE_SIZE
                        c1 = c0 + TILE_SIZE
                        tile = cur[r0:r1, c0:c1]
                        if bool(np.all(tile == NODATA_SENTINEL)):
                            continue
                        encoded.append((z, base_x + ix, base_y + iy, encode_clutter_png(tile)))
            cur = _downsample_2x_categorical(cur)

    return mx, my, encoded, macro_grid


def _rasterio_band1(ds):
    import rasterio

    return rasterio.band(ds, 1)


def _derive_coarse_levels(
    macro_grids: dict[tuple[int, int], np.ndarray],
    macro_z: int,
    min_zoom: int,
    bbox: tuple[float, float, float, float],
) -> Iterator[tuple[int, int, int, bytes]]:
    """Build `macro_z-1` down to `min_zoom` purely from in-memory `macro_z` uint8 grids."""
    if not macro_grids or min_zoom >= macro_z:
        return
    cur_grids = macro_grids
    for z in range(macro_z - 1, min_zoom - 1, -1):
        parents: set[tuple[int, int]] = {(cx >> 1, cy >> 1) for cx, cy in cur_grids}
        xr0, yr0, xr1, yr1 = _tile_range_for_bbox(bbox, z)
        next_grids: dict[tuple[int, int], np.ndarray] = {}
        for px, py in sorted(parents):
            big = np.full((TILE_SIZE * 2, TILE_SIZE * 2), NODATA_SENTINEL, dtype=np.uint8)
            has_any = False
            for dy in (0, 1):
                for dx in (0, 1):
                    child = cur_grids.get(((px << 1) + dx, (py << 1) + dy))
                    if child is not None:
                        r0 = dy * TILE_SIZE
                        c0 = dx * TILE_SIZE
                        big[r0 : r0 + TILE_SIZE, c0 : c0 + TILE_SIZE] = child
                        has_any = True
            if not has_any:
                continue
            out = _downsample_2x_categorical(big)
            if bool(np.all(out == NODATA_SENTINEL)):
                continue
            next_grids[(px, py)] = out
            if xr0 <= px <= xr1 and yr0 <= py <= yr1:
                yield (z, px, py, encode_clutter_png(out))
        cur_grids = next_grids


def iter_worldcover_region_tiles(
    bbox: tuple[float, float, float, float],
    cache_dir: Path,
    *,
    min_zoom: int = DEFAULT_MIN_ZOOM,
    max_zoom: int = DEFAULT_MAX_ZOOM,
    workers: int = 8,
    cog_map: dict[str, Path | None] | None = None,
    progress_cb: Callable[[int, int, int], None] | None = None,
) -> Iterator[tuple[int, int, int, bytes]]:
    """Yield `(z, x, y, png_bytes)` for `bbox` from cached ESA WorldCover 2021 COGs."""
    if min_zoom < 0 or max_zoom < min_zoom or max_zoom > 14:
        raise ValueError(f"Invalid zoom range min_zoom={min_zoom}, max_zoom={max_zoom}")

    cache_dir = Path(cache_dir)
    if cog_map is None:
        keys = worldcover_tile_keys_for_bbox(bbox)
        cog_map = ensure_worldcover_cogs(keys, cache_dir)

    macro_z = min(MACRO_ZOOM, max_zoom)
    mx0, my0, mx1, my1 = _tile_range_for_bbox(bbox, macro_z)
    zoom_ranges = {z: _tile_range_for_bbox(bbox, z) for z in range(macro_z, max_zoom + 1)}

    tasks: list[tuple[int, int, int, int, int, tuple[str, ...], dict[int, tuple[int, int, int, int]]]] = []
    for my in range(my0, my1 + 1):
        for mx in range(mx0, mx1 + 1):
            mb = mercantile.bounds(mx, my, macro_z)
            tkeys = worldcover_tile_keys_for_bbox((mb.west, mb.south, mb.east, mb.north))
            paths = tuple(str(cog_map[k]) for k in tkeys if cog_map.get(k) is not None)
            if not paths:
                continue
            tasks.append((macro_z, mx, my, min_zoom, max_zoom, paths, zoom_ranges))

    if not tasks:
        return

    macro_grids: dict[tuple[int, int], np.ndarray] = {}
    emitted = 0
    done = 0
    total = len(tasks)
    eff_workers = max(1, min(int(workers), total))

    if eff_workers == 1:
        for t in tasks:
            mx, my, enc, grid = _render_macro_block(t)
            if grid is not None:
                macro_grids[(mx, my)] = grid
            for item in enc:
                emitted += 1
                yield item
            done += 1
            if progress_cb and (done % 25 == 0 or done == total):
                progress_cb(done, total, emitted)
    else:
        mp_ctx = multiprocessing.get_context("spawn")
        max_in_flight = eff_workers * 2
        task_iter = iter(tasks)
        with ProcessPoolExecutor(max_workers=eff_workers, mp_context=mp_ctx) as pool:
            in_flight = set()
            for _ in range(min(max_in_flight, total)):
                in_flight.add(pool.submit(_render_macro_block, next(task_iter)))
            while in_flight:
                finished, in_flight = wait(in_flight, return_when=FIRST_COMPLETED)
                for fut in finished:
                    mx, my, enc, grid = fut.result()
                    if grid is not None:
                        macro_grids[(mx, my)] = grid
                    for item in enc:
                        emitted += 1
                        yield item
                    done += 1
                    if progress_cb and (done % 25 == 0 or done == total):
                        progress_cb(done, total, emitted)
                    try:
                        nxt = next(task_iter)
                        in_flight.add(pool.submit(_render_macro_block, nxt))
                    except StopIteration:
                        pass

    for item in _derive_coarse_levels(macro_grids, macro_z, min_zoom, bbox):
        emitted += 1
        yield item
    if progress_cb:
        progress_cb(total, total, emitted)


def build_worldcover_region_zim(
    region_slug: str,
    *,
    cache_dir: Path,
    zim_path: Path | None = None,
    min_zoom: int = DEFAULT_MIN_ZOOM,
    max_zoom: int = DEFAULT_MAX_ZOOM,
    workers: int = 8,
    write_idx: bool = True,
    cog_map: dict[str, Path | None] | None = None,
    progress_cb: Callable[[int, int, int], None] | None = None,
) -> dict[str, object]:
    """Build `rf_clutter_<region>.zim` (+ `.zim.idx`) from ESA WorldCover 2021 COGs."""
    from terrazim.zim.ham_pack import build_rf_clutter_zim_streaming

    slug = region_slug.strip().lower().replace("_", "-")
    if slug not in REGIONS:
        raise KeyError(f"Unknown region slug: {region_slug!r}")
    spec: RegionSpec = REGIONS[slug]
    png_iter = iter_worldcover_region_tiles(
        spec.bbox,
        cache_dir,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        workers=workers,
        cog_map=cog_map,
        progress_cb=progress_cb,
    )
    return build_rf_clutter_zim_streaming(
        slug,
        png_iter,
        bounds=list(spec.bbox),
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        source_id="worldcover",
        zim_path=zim_path,
        title=f"Landcover & RF Clutter: {spec.title}",
        write_idx=write_idx,
    )
