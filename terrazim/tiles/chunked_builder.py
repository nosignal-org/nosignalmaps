"""Chunked multi-region DEM clip, selective-slope Terrain-RGB renderer, PMTiles/ZIM builder."""

from __future__ import annotations

import atexit
import io
import json
import logging
import math
import multiprocessing
import os
import re
import shutil
import tarfile
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import mercantile
import numpy as np
from PIL import Image

from terrazim.config import DIST_DIR, VIEWER_DIR, get_padded_bbox
from terrazim.fetch.dem import fetch_and_clip_geotiff
from terrazim.fetch.hydrography import fetch_nhd_hydrography
from terrazim.fetch.region_dem import build_region_pois_geojson, discover_region_sources
from terrazim.regions import RegionSpec, get_region
from terrazim.tiles.pmtiles_export import tile_dirs_to_pmtiles
from terrazim.tiles.terrain_rgb import (
    BUF,
    HALO,
    NODATA_ELEV,
    TERRAIN_OFFSET,
    TERRAIN_STEP,
    TILE_SIZE,
    _fill_border_nodata,
    _halo_window_3857,
    bbox_area_km2,
    clear_raster_cache,
    composite_sources_into_buffer,
    encode_terrain_rgb,
)
from terrazim.zim.pack import MAX_DESC_LEN, MAX_TITLE_LEN, ZimMetadata, pack_zim_archive
from terrazim.zim.streetzim_merge import build_map_config
from terrazim.zim.zim_index import build_zim_spatial_index

logger = logging.getLogger(__name__)

_RE_COP30_TILE = re.compile(
    r"Copernicus_DSM_COG_10_([NS])(\d{2})_00_([EW])(\d{3})_00_DEM",
    re.IGNORECASE,
)
_RE_10M_TILE = re.compile(r"([ns])(\d{2})([ew])(\d{3})", re.IGNORECASE)


def _10m_url_intersects_bbox(url: str, bbox: tuple[float, float, float, float]) -> bool:
    m = _RE_10M_TILE.search(url)
    if not m:
        return True
    ns, lat_s, ew, lon_s = m.groups()
    lat_nw = int(lat_s) * (1 if ns.lower() == "n" else -1)
    lon_nw = int(lon_s) * (1 if ew.lower() == "e" else -1)
    tw, ts, te, tn = float(lon_nw), float(lat_nw - 1), float(lon_nw + 1), float(lat_nw)
    bw, bs, be, bn = bbox
    return not (te <= bw or tw >= be or tn <= bs or ts >= bn)


def split_bbox_into_chunks(
    bbox: tuple[float, float, float, float],
    chunk_deg: float,
) -> list[tuple[float, float, float, float]]:
    """Deterministically split `(west, south, east, north)` into sub-bboxes of size `<= chunk_deg`."""
    w, s, e, n = (float(v) for v in bbox)
    if w >= e or s >= n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")
    if chunk_deg <= 0:
        raise ValueError(f"chunk_deg must be > 0, got {chunk_deg}")

    nx = max(1, math.ceil((e - w - 1e-12) / chunk_deg))
    ny = max(1, math.ceil((n - s - 1e-12) / chunk_deg))

    chunks: list[tuple[float, float, float, float]] = []
    for j in range(ny):
        cs = s if j == 0 else round(s + j * chunk_deg, 10)
        cn = n if j == ny - 1 else min(n, round(s + (j + 1) * chunk_deg, 10))
        for i in range(nx):
            cw = w if i == 0 else round(w + i * chunk_deg, 10)
            ce = e if i == nx - 1 else min(e, round(w + (i + 1) * chunk_deg, 10))
            if cw < ce and cs < cn:
                chunks.append((cw, cs, ce, cn))
    return chunks


def assign_tiles_to_chunks(
    bbox: tuple[float, float, float, float],
    chunks: list[tuple[float, float, float, float]],
    zooms: tuple[int, ...] | list[int],
) -> list[dict[int, list[tuple[int, int, int]]]]:
    """Assign each Web Mercator `(z, x, y)` tile in `bbox` uniquely to one chunk by centroid."""
    w, s, e, n = bbox
    per_chunk: list[dict[int, list[tuple[int, int, int]]]] = [{} for _ in chunks]
    assigned: set[tuple[int, int, int]] = set()

    for z in zooms:
        for tile in mercantile.tiles(w, s, e, n, [z]):
            key = (tile.z, tile.x, tile.y)
            if key in assigned:
                continue
            tb = mercantile.bounds(tile.x, tile.y, tile.z)
            cx = min(max((tb.west + tb.east) * 0.5, w), e)
            cy = min(max((tb.south + tb.north) * 0.5, s), n)

            target_idx = 0
            for idx, (cw, cs, ce, cn) in enumerate(chunks):
                if cw <= cx <= ce and cs <= cy <= cn:
                    target_idx = idx
                    break
            assigned.add(key)
            per_chunk[target_idx].setdefault(tile.z, []).append(key)

    return per_chunk


def _cop30_url_intersects_bbox(url: str, bbox: tuple[float, float, float, float]) -> bool:
    m = _RE_COP30_TILE.search(url)
    if not m:
        return True
    ns, lat_s, ew, lon_s = m.groups()
    lat_sw = int(lat_s) * (1 if ns.upper() == "N" else -1)
    lon_sw = int(lon_s) * (1 if ew.upper() == "E" else -1)
    tw, ts, te, tn = float(lon_sw), float(lat_sw), float(lon_sw + 1), float(lat_sw + 1)
    bw, bs, be, bn = bbox
    return not (te <= bw or tw >= be or tn <= bs or ts >= bn)


def compute_buf_max_slope_deg(
    elev_buf: np.ndarray,
    z: int,
    lat_deg: float,
) -> float:
    """Compute max slope (degrees) over the 256×256 tile using central differences in the 260×260 buffer."""
    m_per_px = max(1e-6, 156543.03392 * math.cos(math.radians(lat_deg)) / (2**z))
    buf = np.asarray(elev_buf, dtype=np.float32)
    dz_dy = (
        buf[HALO + 1 : HALO + TILE_SIZE + 1, HALO : HALO + TILE_SIZE]
        - buf[HALO - 1 : HALO + TILE_SIZE - 1, HALO : HALO + TILE_SIZE]
    ) / (2.0 * m_per_px)
    dz_dx = (
        buf[HALO : HALO + TILE_SIZE, HALO + 1 : HALO + TILE_SIZE + 1]
        - buf[HALO : HALO + TILE_SIZE, HALO - 1 : HALO + TILE_SIZE - 1]
    ) / (2.0 * m_per_px)
    slope_deg = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))
    return float(np.max(slope_deg))


def _init_chunk_worker() -> None:
    clear_raster_cache()
    atexit.register(clear_raster_cache)


def _worker_render_chunk_batch(
    args: tuple[str, list[tuple[int, int, int]], str, list[str], float, bool],
) -> tuple[str, int, int, dict[int, list[int]], float, float, int, list[tuple[int, int, int]]]:
    tier_key, tiles, out_dir_str, sources_strs, min_slope_deg, skip_existing = args
    out_dir = Path(out_dir_str)
    sources = [Path(s) for s in sources_strs]

    written = 0
    total_bytes = 0
    by_zoom: dict[int, list[int]] = {}
    min_elev = float("inf")
    max_elev = float("-inf")
    skipped_flat = 0
    kept_tiles: list[tuple[int, int, int]] = []

    try:
        for z, x, y in tiles:
            tile_path = out_dir / str(z) / str(x) / f"{y}.webp"
            if skip_existing and tile_path.exists():
                sz = tile_path.stat().st_size
                written += 1
                total_bytes += sz
                z_stats = by_zoom.setdefault(z, [0, 0])
                z_stats[0] += 1
                z_stats[1] += sz
                kept_tiles.append((z, x, y))
                continue

            halo_bounds, dst_transform = _halo_window_3857(z, x, y)
            elev_buf, any_data = composite_sources_into_buffer(
                sources,
                halo_bounds,
                dst_transform,
                nodata=NODATA_ELEV,
            )
            missing = (~np.isfinite(elev_buf)) | (elev_buf == np.float32(NODATA_ELEV))
            if np.any(missing):
                if any_data:
                    elev_buf = _fill_border_nodata(elev_buf, missing)
                    still_missing = (~np.isfinite(elev_buf)) | (elev_buf == np.float32(NODATA_ELEV))
                    if np.any(still_missing):
                        elev_buf[still_missing] = np.float32(0.0)
                else:
                    elev_buf[missing] = np.float32(0.0)

            if min_slope_deg > 0.0:
                tb = mercantile.bounds(x, y, z)
                center_lat = (tb.south + tb.north) * 0.5
                max_slope = compute_buf_max_slope_deg(elev_buf, z, center_lat)
                if max_slope < min_slope_deg:
                    skipped_flat += 1
                    continue

            cropped = elev_buf[HALO : HALO + TILE_SIZE, HALO : HALO + TILE_SIZE]
            tmin = float(np.min(cropped))
            tmax = float(np.max(cropped))

            rgb = encode_terrain_rgb(cropped)
            img = Image.fromarray(rgb, mode="RGB")
            buf = io.BytesIO()
            img.save(buf, format="WEBP", lossless=True, quality=50, method=1)
            webp_bytes = buf.getvalue()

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
            kept_tiles.append((z, x, y))
    finally:
        clear_raster_cache()

    return tier_key, written, total_bytes, by_zoom, min_elev, max_elev, skipped_flat, kept_tiles


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def _write_checkpoint_tar(out_dir: Path, rel_paths: list[str], tar_path: Path) -> int:
    """Atomically write an uncompressed `.tar` containing relative paths inside `out_dir`."""
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = tar_path.with_suffix(tar_path.suffix + ".tmp")
    seen: set[str] = set()
    written = 0
    try:
        with tarfile.open(tmp_path, "w") as tf:
            for rel in rel_paths:
                norm = Path(rel).as_posix()
                if norm in seen:
                    continue
                seen.add(norm)
                src = out_dir / norm
                if src.is_file():
                    tf.add(src, arcname=norm, recursive=False)
                    written += 1
        os.replace(tmp_path, tar_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return written


def _safe_extract_checkpoint_tar(tar_path: Path, out_dir: Path) -> int:
    """Safely extract checkpoint tile tarballs strictly into `out_dir/tiles/`."""
    out_resolved = out_dir.resolve()
    tiles_root_resolved = (out_resolved / "tiles").resolve()
    extracted = 0
    with tarfile.open(tar_path, "r") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                raise ValueError(f"Unsafe non-file tar member in {tar_path}: {member.name!r}")
            if member.name.startswith("/") or member.name.startswith("\\"):
                raise ValueError(f"Unsafe absolute tar member path in {tar_path}: {member.name!r}")
            member_path = Path(member.name)
            if ".." in member_path.parts:
                raise ValueError(f"Unsafe traversal tar member path in {tar_path}: {member.name!r}")
            posix_rel = member_path.as_posix()
            if not posix_rel.startswith("tiles/"):
                raise ValueError(f"Tar member outside tiles/ in {tar_path}: {member.name!r}")
            dest = (out_resolved / posix_rel).resolve()
            if not dest.is_relative_to(tiles_root_resolved):
                raise ValueError(f"Tar member escapes tiles/ in {tar_path}: {member.name!r}")
            src_fh = tf.extractfile(member)
            if src_fh is None:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with src_fh, dest.open("wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh)
            extracted += 1
    return extracted


def _serialize_accum(accum: dict[str, dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, entry in accum.items():
        emin = entry["elev_min_m"]
        emax = entry["elev_max_m"]
        out[k] = {
            "tile_count": int(entry["tile_count"]),
            "total_bytes": int(entry["total_bytes"]),
            "by_zoom": {
                str(zk): {
                    "tile_count": int(zv["tile_count"]),
                    "total_bytes": int(zv["total_bytes"]),
                }
                for zk, zv in entry["by_zoom"].items()
            },
            "elev_min_m": float(emin) if math.isfinite(emin) else None,
            "elev_max_m": float(emax) if math.isfinite(emax) else None,
        }
    return out


def _deserialize_accum(raw: dict[str, Any], tier_keys: list[str]) -> dict[str, dict[str, Any]]:
    accum: dict[str, dict[str, Any]] = {}
    for k in tier_keys:
        src = raw.get(k) or {}
        emin_raw = src.get("elev_min_m")
        emax_raw = src.get("elev_max_m")
        accum[k] = {
            "tile_count": int(src.get("tile_count", 0)),
            "total_bytes": int(src.get("total_bytes", 0)),
            "by_zoom": {
                str(zk): {
                    "tile_count": int(zv.get("tile_count", 0)),
                    "total_bytes": int(zv.get("total_bytes", 0)),
                }
                for zk, zv in (src.get("by_zoom") or {}).items()
            },
            "elev_min_m": float(emin_raw) if emin_raw is not None else float("inf"),
            "elev_max_m": float(emax_raw) if emax_raw is not None else float("-inf"),
        }
    return accum


def _clip_tier_urls(
    urls: list[str],
    clip_bbox: tuple[float, float, float, float],
    out_dir: Path,
    prefix: str,
    *,
    use_vsicurl: bool,
    filter_cop30: bool = False,
) -> list[Path]:
    matched = [
        (idx, url)
        for idx, url in enumerate(urls)
        if not (filter_cop30 and not _cop30_url_intersects_bbox(url, clip_bbox))
    ]
    if not matched:
        return []

    def _fetch_one(item: tuple[int, str]) -> Path | None:
        idx, url = item
        out_path = out_dir / f"{prefix}_{idx:04d}.tif"
        clipped = fetch_and_clip_geotiff(
            url,
            clip_bbox,
            out_path,
            use_vsicurl=use_vsicurl,
            missing_ok=True,
        )
        return clipped if (clipped is not None and clipped.exists()) else None

    if len(matched) > 4:
        with ThreadPoolExecutor(max_workers=min(12, len(matched))) as pool:
            fetched = list(pool.map(_fetch_one, matched))
        return [p for p in fetched if p is not None]

    clips: list[Path] = []
    for item in matched:
        p = _fetch_one(item)
        if p is not None:
            clips.append(p)
    return clips


def _run_batches(
    batches: list[tuple[str, list[tuple[int, int, int]], str, list[str], float, bool]],
    workers: int,
    pool: ProcessPoolExecutor | None = None,
) -> list[tuple[str, int, int, dict[int, list[int]], float, float, int, list[tuple[int, int, int]]]]:
    if not batches:
        return []
    total_tiles = sum(len(b[1]) for b in batches)
    clear_raster_cache()
    if workers <= 1 or total_tiles < 8:
        _init_chunk_worker()
        results = [_worker_render_chunk_batch(b) for b in batches]
    elif pool is not None:
        results = list(pool.map(_worker_render_chunk_batch, batches))
    else:
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_chunk_worker,
        ) as owned_pool:
            results = list(owned_pool.map(_worker_render_chunk_batch, batches))
    clear_raster_cache()
    return results


def _copy_viewer_assets(src_dir: Path, dest_dir: Path) -> None:
    if not src_dir.exists():
        raise FileNotFoundError(f"viewer_dir does not exist: {src_dir}")
    for item in src_dir.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(src_dir)
        # Never overwrite freshly compiled region tiles/data/config with stale viewer artifacts
        if rel.as_posix() in ("map-config.json", "manifest.json") or rel.parts[0] in ("tiles", "data"):
            continue
        target = dest_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)


def build_region_chunked(
    region_or_slug: RegionSpec | str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    dist_dir: Path | None = None,
    scratch_dir: Path | None = None,
    viewer_dir: Path | None = None,
    zim_path: Path | None = None,
    pack_zim: bool = False,
    workers: int = 4,
    chunk_deg: float | None = None,
    selective_lidar_slope_deg: float | None = None,
    generate_compare: bool = True,
    use_vsicurl: bool = True,
    overwrite: bool = True,
    include_hydrography: bool = True,
    hydrography_data: dict[str, Any] | None = None,
    sources: dict[str, Any] | None = None,
    source_cache_path: Path | None = None,
    data_only: bool = False,
    bundle_trails_path: Path | None = None,
    checkpoint_dir: Path | None = None,
    checkpoint_every: int = 15,
    export_pmtiles: bool = True,
) -> dict[str, Any]:
    """Build a multi-tier Terrain-RGB tile tree, PMTiles, map-config, POIs, manifest, and optional ZIM."""
    t_start = time.monotonic()

    region = get_region(region_or_slug) if isinstance(region_or_slug, str) else region_or_slug
    target_bbox = tuple(float(v) for v in (bbox if bbox is not None else region.bbox))  # type: ignore[assignment]
    eff_chunk_deg = float(chunk_deg if chunk_deg is not None else region.chunk_deg)
    eff_slope_deg = float(
        selective_lidar_slope_deg
        if selective_lidar_slope_deg is not None
        else region.selective_lidar_slope_deg
    )
    eff_workers = max(1, int(workers))

    out_dir = Path(dist_dir) if dist_dir is not None else (DIST_DIR / region.slug)
    out_dir.mkdir(parents=True, exist_ok=True)
    tiles_root = out_dir / "tiles"
    base_dir = tiles_root / "terrain-base"
    lidar_dir = tiles_root / "terrain-lidar"
    compare_dir = tiles_root / "terrain-30m-compare"
    if overwrite:
        shutil.rmtree(base_dir, ignore_errors=True)
        shutil.rmtree(lidar_dir, ignore_errors=True)
        shutil.rmtree(compare_dir, ignore_errors=True)
    base_dir.mkdir(parents=True, exist_ok=True)
    lidar_dir.mkdir(parents=True, exist_ok=True)
    if generate_compare:
        compare_dir.mkdir(parents=True, exist_ok=True)

    scratch_root = Path(scratch_dir) if scratch_dir is not None else (out_dir / "_scratch")
    scratch_root.mkdir(parents=True, exist_ok=True)

    large_bbox = ((target_bbox[2] - target_bbox[0]) * (target_bbox[3] - target_bbox[1])) > 4.0
    if sources is not None:
        discovered = sources
    elif large_bbox:
        from terrazim.fetch.region_dem import discover_copernicus_30m_urls

        discovered = {
            "cop30_urls": discover_copernicus_30m_urls(target_bbox),
            "usgs10m_urls": [],
            "usgs1m_urls": [],
            "per_chunk_discovery": True,
        }
    else:
        discovered = discover_region_sources(target_bbox, cache_path=source_cache_path)
    cop30_urls: list[str] = list(discovered.get("cop30_urls") or [])
    usgs10m_urls: list[str] = list(discovered.get("usgs10m_urls") or [])
    usgs1m_urls: list[str] = list(discovered.get("usgs1m_urls") or [])
    per_chunk_discovery = bool(discovered.get("per_chunk_discovery", False))

    base_zooms = tuple(range(region.min_zoom, region.max_zoom + 1))
    lidar_zooms = tuple(range(region.lidar_min_zoom, region.lidar_max_zoom + 1))
    chunks = split_bbox_into_chunks(target_bbox, eff_chunk_deg)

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

    def _accumulate(
        results: list[tuple[str, int, int, dict[int, list[int]], float, float, int, list[tuple[int, int, int]]]],
    ) -> tuple[int, dict[int, list[tuple[int, int, int]]]]:
        skipped = 0
        kept_by_zoom: dict[int, list[tuple[int, int, int]]] = {}
        for tier_key, written, tbytes, by_z, tmin, tmax, sk, kept in results:
            entry = accum[tier_key]
            entry["tile_count"] += written
            entry["total_bytes"] += tbytes
            if written > 0:
                entry["elev_min_m"] = min(entry["elev_min_m"], tmin)
                entry["elev_max_m"] = max(entry["elev_max_m"], tmax)
            for z, (zc, zb) in by_z.items():
                zkey = str(z)
                prev = entry["by_zoom"].setdefault(zkey, {"tile_count": 0, "total_bytes": 0})
                prev["tile_count"] += zc
                prev["total_bytes"] += zb
            skipped += sk
            for z, x, y in kept:
                kept_by_zoom.setdefault(z, []).append((z, x, y))
        return skipped, kept_by_zoom

    def _make_batches(
        tier_key: str,
        tiles: list[tuple[int, int, int]],
        dest_dir: Path,
        src_paths: list[Path],
        min_slope: float = 0.0,
    ) -> list[tuple[str, list[tuple[int, int, int]], str, list[str], float, bool]]:
        if not tiles:
            return []
        src_strs = [str(p) for p in src_paths]
        skip_existing = not overwrite
        if eff_workers <= 1:
            return [(tier_key, tiles, str(dest_dir), src_strs, min_slope, skip_existing)]
        batch_sz = max(1, min(64, (len(tiles) + eff_workers - 1) // eff_workers))
        return [
            (tier_key, tiles[i : i + batch_sz], str(dest_dir), src_strs, min_slope, skip_existing)
            for i in range(0, len(tiles), batch_sz)
        ]

    peak_scratch_bytes = 0
    skipped_flat_lidar_tiles = 0
    chunks_processed = 0
    coarse_done = False
    completed_chunks: set[int] = set()
    ckpt_root = Path(checkpoint_dir) if checkpoint_dir is not None else None
    eff_ckpt_every = max(1, int(checkpoint_every))

    if ckpt_root is not None:
        ckpt_root.mkdir(parents=True, exist_ok=True)
        state_path = ckpt_root / "checkpoint_state.json"
        if state_path.exists():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                compatible = (
                    state.get("region_slug") == region.slug
                    and int(state.get("total_chunks", -1)) == len(chunks)
                    and abs(float(state.get("selective_lidar_slope_deg", -1.0)) - eff_slope_deg) < 1e-6
                    and bool(state.get("generate_compare")) == bool(generate_compare)
                )
                if compatible:
                    extracted_tiles = 0
                    coarse_tar = ckpt_root / "coarse_base.tar"
                    if coarse_tar.exists():
                        extracted_tiles += _safe_extract_checkpoint_tar(coarse_tar, out_dir)
                    for batch_tar in sorted(ckpt_root.glob("chunk_batch_*.tar")):
                        extracted_tiles += _safe_extract_checkpoint_tar(batch_tar, out_dir)
                    coarse_done = bool(state.get("coarse_done", False))
                    completed_chunks = {int(c) for c in (state.get("completed_chunks") or [])}
                    chunks_processed = int(state.get("chunks_processed", len(completed_chunks)))
                    skipped_flat_lidar_tiles = int(state.get("skipped_flat_lidar_tiles", 0))
                    accum = _deserialize_accum(state.get("accum") or {}, tier_keys)
                    logger.info(
                        "Resumed %s from checkpoint: coarse_done=%s completed_chunks=%d/%d extracted_tiles=%d base_tiles=%d lidar_tiles=%d",
                        region.slug,
                        coarse_done,
                        len(completed_chunks),
                        len(chunks),
                        extracted_tiles,
                        accum["terrain-base"]["tile_count"],
                        accum["terrain-lidar"]["tile_count"],
                    )
                else:
                    logger.warning(
                        "Ignoring incompatible checkpoint at %s (region=%s chunks=%s slope=%s compare=%s)",
                        state_path,
                        state.get("region_slug"),
                        state.get("total_chunks"),
                        state.get("selective_lidar_slope_deg"),
                        state.get("generate_compare"),
                    )
            except Exception as exc:
                logger.warning("Failed to load checkpoint at %s (%s); starting fresh", state_path, exc)

    def _save_checkpoint_state() -> None:
        if ckpt_root is None:
            return
        _atomic_write_json(
            ckpt_root / "checkpoint_state.json",
            {
                "region_slug": region.slug,
                "total_chunks": len(chunks),
                "chunk_deg": eff_chunk_deg,
                "selective_lidar_slope_deg": eff_slope_deg,
                "generate_compare": bool(generate_compare),
                "coarse_done": coarse_done,
                "completed_chunks": sorted(completed_chunks),
                "chunks_processed": int(chunks_processed),
                "skipped_flat_lidar_tiles": int(skipped_flat_lidar_tiles),
                "accum": _serialize_accum(accum),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    coarse_zooms = [z for z in base_zooms if z <= 11]
    fine_base_zooms = [z for z in base_zooms if z >= 12]

    shared_pool: ProcessPoolExecutor | None = (
        ProcessPoolExecutor(
            max_workers=eff_workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_chunk_worker,
        )
        if eff_workers > 1
        else None
    )
    try:
        # When multiple chunks exist, render z<=11 from a dedicated cop30-only scratch pass
        # so large coarse tiles never lose data across chunk boundaries, then purge immediately.
        # For large mega-regions (>25 Copernicus tiles), macro-chunk at 4.0° to stay under MAX_OPEN_HANDLES.
        if len(chunks) > 1 and coarse_zooms and not coarse_done:
            coarse_rel_paths: list[str] = []
            macro_chunks = (
                split_bbox_into_chunks(target_bbox, 4.0)
                if len(cop30_urls) > 25
                else [target_bbox]
            )
            macro_tile_map = assign_tiles_to_chunks(target_bbox, macro_chunks, coarse_zooms)
            for m_idx, macro_bbox in enumerate(macro_chunks):
                coarse_tiles: list[tuple[int, int, int]] = []
                for z in coarse_zooms:
                    coarse_tiles.extend(macro_tile_map[m_idx].get(z, []))
                if not coarse_tiles:
                    continue
                coarse_dir = scratch_root / f"coarse_cop30_{m_idx:03d}"
                coarse_dir.mkdir(parents=True, exist_ok=True)
                try:
                    coarse_pad = 1.5 if len(macro_chunks) > 1 else max(region.pad_deg, 0.03)
                    coarse_bbox = get_padded_bbox(macro_bbox, coarse_pad)
                    cop_coarse_clips = _clip_tier_urls(
                        cop30_urls,
                        coarse_bbox,
                        coarse_dir,
                        "cop30",
                        use_vsicurl=use_vsicurl,
                        filter_cop30=True,
                    )
                    if cop_coarse_clips:
                        peak_scratch_bytes = max(peak_scratch_bytes, _dir_size_bytes(coarse_dir))
                        batches = _make_batches("terrain-base", coarse_tiles, base_dir, cop_coarse_clips)
                        _, kept_coarse_by_zoom = _accumulate(_run_batches(batches, eff_workers, pool=shared_pool))
                        for z, ztiles in kept_coarse_by_zoom.items():
                            for _, x, y in ztiles:
                                coarse_rel_paths.append(f"tiles/terrain-base/{z}/{x}/{y}.webp")
                finally:
                    clear_raster_cache()
                    shutil.rmtree(coarse_dir, ignore_errors=True)
            coarse_done = True
            if ckpt_root is not None:
                if coarse_rel_paths:
                    _write_checkpoint_tar(out_dir, coarse_rel_paths, ckpt_root / "coarse_base.tar")
                _save_checkpoint_state()

        chunk_base_zooms = base_zooms if len(chunks) == 1 else fine_base_zooms
        base_tile_map = assign_tiles_to_chunks(target_bbox, chunks, chunk_base_zooms)
        lidar_tile_map = assign_tiles_to_chunks(target_bbox, chunks, lidar_zooms)
        build_start_t = time.monotonic()
        last_log_t = build_start_t
        pending_rel_paths: list[str] = []
        chunks_since_ckpt = 0

        for chunk_idx, chunk_bbox in enumerate(chunks):
            if chunk_idx in completed_chunks:
                continue
            chunk_dir = scratch_root / f"chunk_{chunk_idx:04d}"
            chunk_dir.mkdir(parents=True, exist_ok=True)
            try:
                base_clip_bbox = get_padded_bbox(chunk_bbox, max(region.pad_deg, 0.045))
                lidar_clip_bbox = get_padded_bbox(chunk_bbox, max(region.pad_deg, 0.015))

                cop_clips = _clip_tier_urls(
                    cop30_urls,
                    base_clip_bbox,
                    chunk_dir,
                    "cop30",
                    use_vsicurl=use_vsicurl,
                    filter_cop30=True,
                )
                if per_chunk_discovery and not cop_clips:
                    logger.debug("Skipping open-water chunk %d/%d (%s)", chunk_idx + 1, len(chunks), chunk_bbox)
                    completed_chunks.add(chunk_idx)
                    chunks_processed += 1
                    chunks_since_ckpt += 1
                    if ckpt_root is not None and (chunks_since_ckpt >= eff_ckpt_every or chunk_idx == len(chunks) - 1):
                        if pending_rel_paths:
                            _write_checkpoint_tar(out_dir, pending_rel_paths, ckpt_root / f"chunk_batch_{chunk_idx:04d}.tar")
                            pending_rel_paths.clear()
                        _save_checkpoint_state()
                        chunks_since_ckpt = 0
                    continue

                chunk_10m_urls = usgs10m_urls
                chunk_1m_urls = usgs1m_urls
                if per_chunk_discovery and not region.slug.startswith("ca-"):
                    try:
                        chunk_disc = discover_region_sources(base_clip_bbox)
                        chunk_10m_urls = list(chunk_disc.get("usgs10m_urls") or [])
                        chunk_1m_urls = list(chunk_disc.get("usgs1m_urls") or [])
                    except Exception as exc:
                        logger.warning(
                            "Non-fatal per-chunk TNM discovery failure on chunk %d/%d (%s); falling back to Copernicus 30m",
                            chunk_idx + 1,
                            len(chunks),
                            exc,
                        )
                        chunk_10m_urls = []
                        chunk_1m_urls = []
                else:
                    chunk_10m_urls = [u for u in usgs10m_urls if _10m_url_intersects_bbox(u, base_clip_bbox)]

                u10_clips = _clip_tier_urls(
                    chunk_10m_urls,
                    base_clip_bbox,
                    chunk_dir,
                    "usgs10m",
                    use_vsicurl=use_vsicurl,
                )
                u1_clips = _clip_tier_urls(
                    chunk_1m_urls,
                    lidar_clip_bbox,
                    chunk_dir,
                    "usgs1m",
                    use_vsicurl=use_vsicurl,
                )

                peak_scratch_bytes = max(peak_scratch_bytes, _dir_size_bytes(chunk_dir))

                # 1. terrain-base (z8..11 cop30, z12..13 cop30 -> usgs10m)
                base_batches: list[tuple[str, list[tuple[int, int, int]], str, list[str], float, bool]] = []
                for z, ztiles in sorted(base_tile_map[chunk_idx].items()):
                    srcs = cop_clips if z <= 11 else [*cop_clips, *u10_clips]
                    base_batches.extend(_make_batches("terrain-base", ztiles, base_dir, srcs))
                base_kept_by_zoom: dict[int, list[tuple[int, int, int]]] = {}
                if base_batches:
                    _, base_kept_by_zoom = _accumulate(_run_batches(base_batches, eff_workers, pool=shared_pool))
                    for z, ztiles in base_kept_by_zoom.items():
                        for _, x, y in ztiles:
                            pending_rel_paths.append(f"tiles/terrain-base/{z}/{x}/{y}.webp")

                # 2. terrain-lidar (z14..15 cop30 -> usgs10m -> usgs1m) with selective slope filtering
                lidar_srcs = [*cop_clips, *u10_clips, *u1_clips]
                lidar_batches: list[tuple[str, list[tuple[int, int, int]], str, list[str], float, bool]] = []
                for z, ztiles in sorted(lidar_tile_map[chunk_idx].items()):
                    lidar_batches.extend(
                        _make_batches(
                            "terrain-lidar",
                            ztiles,
                            lidar_dir,
                            lidar_srcs,
                            min_slope=eff_slope_deg,
                        )
                    )
                kept_lidar_by_zoom: dict[int, list[tuple[int, int, int]]] = {}
                if lidar_batches:
                    sk, kept_lidar_by_zoom = _accumulate(_run_batches(lidar_batches, eff_workers, pool=shared_pool))
                    skipped_flat_lidar_tiles += sk
                    for z, ztiles in kept_lidar_by_zoom.items():
                        for _, x, y in ztiles:
                            pending_rel_paths.append(f"tiles/terrain-lidar/{z}/{x}/{y}.webp")

                # 3. Optional terrain-30m-compare matching kept lidar tiles
                if generate_compare and kept_lidar_by_zoom:
                    cmp_batches: list[tuple[str, list[tuple[int, int, int]], str, list[str], float, bool]] = []
                    for z, ztiles in sorted(kept_lidar_by_zoom.items()):
                        cmp_batches.extend(_make_batches("terrain-30m-compare", ztiles, compare_dir, cop_clips))
                    if cmp_batches:
                        _, cmp_kept_by_zoom = _accumulate(_run_batches(cmp_batches, eff_workers, pool=shared_pool))
                        for z, ztiles in cmp_kept_by_zoom.items():
                            for _, x, y in ztiles:
                                pending_rel_paths.append(f"tiles/terrain-30m-compare/{z}/{x}/{y}.webp")

                completed_chunks.add(chunk_idx)
                chunks_processed += 1
                chunks_since_ckpt += 1
                if ckpt_root is not None and (chunks_since_ckpt >= eff_ckpt_every or chunk_idx == len(chunks) - 1):
                    if pending_rel_paths:
                        _write_checkpoint_tar(out_dir, pending_rel_paths, ckpt_root / f"chunk_batch_{chunk_idx:04d}.tar")
                        pending_rel_paths.clear()
                    _save_checkpoint_state()
                    chunks_since_ckpt = 0

                now_t = time.monotonic()
                if chunks_processed == 1 or chunks_processed % 25 == 0 or (now_t - last_log_t) >= 60.0 or chunk_idx == len(chunks) - 1:
                    logger.info(
                        "Progress %s: chunk %d/%d | base_tiles=%d | lidar_tiles=%d | skipped_flat=%d | elapsed=%.1fs",
                        region.slug,
                        chunk_idx + 1,
                        len(chunks),
                        accum["terrain-base"]["tile_count"],
                        accum["terrain-lidar"]["tile_count"],
                        skipped_flat_lidar_tiles,
                        now_t - build_start_t,
                    )
                    last_log_t = now_t
            finally:
                clear_raster_cache()
                shutil.rmtree(chunk_dir, ignore_errors=True)

        if ckpt_root is not None and (pending_rel_paths or chunks_since_ckpt > 0):
            if pending_rel_paths:
                _write_checkpoint_tar(out_dir, pending_rel_paths, ckpt_root / "chunk_batch_final.tar")
                pending_rel_paths.clear()
            _save_checkpoint_state()
            chunks_since_ckpt = 0
    finally:
        if shared_pool is not None:
            shared_pool.shutdown(wait=True)

    # Optional focal UHD 1:1 native z16-z17 1m LiDAR tiles over signature landforms
    uhd_bbox = region.focal_uhd_bbox
    uhd_lidar_max_zoom: int | None = None
    if uhd_bbox is not None:
        uhd_dir = scratch_root / "uhd_focal"
        uhd_dir.mkdir(parents=True, exist_ok=True)
        try:
            uhd_clip = get_padded_bbox(uhd_bbox, max(region.pad_deg, 0.015))
            u_cop = _clip_tier_urls(cop30_urls, uhd_clip, uhd_dir, "cop30", use_vsicurl=use_vsicurl, filter_cop30=True)
            u_10 = _clip_tier_urls(usgs10m_urls, uhd_clip, uhd_dir, "usgs10m", use_vsicurl=use_vsicurl)
            u_1 = _clip_tier_urls(usgs1m_urls, uhd_clip, uhd_dir, "usgs1m", use_vsicurl=use_vsicurl)
            peak_scratch_bytes = max(peak_scratch_bytes, _dir_size_bytes(uhd_dir))
            uw, us, ue, un = uhd_bbox
            uhd_zooms = (16, 17)
            uhd_tiles_by_z: dict[int, list[tuple[int, int, int]]] = {
                z: [(t.z, t.x, t.y) for t in mercantile.tiles(uw, us, ue, un, [z])]
                for z in uhd_zooms
            }
            u_srcs = [*u_cop, *u_10, *u_1]
            u_batches: list[tuple[str, list[tuple[int, int, int]], str, list[str], float, bool]] = []
            for z, ztiles in sorted(uhd_tiles_by_z.items()):
                u_batches.extend(_make_batches("terrain-lidar", ztiles, lidar_dir, u_srcs, min_slope=eff_slope_deg))
            kept_uhd_by_z: dict[int, list[tuple[int, int, int]]] = {}
            if u_batches:
                sk, kept_uhd_by_z = _accumulate(_run_batches(u_batches, eff_workers))
                skipped_flat_lidar_tiles += sk
                uhd_lidar_max_zoom = 17
            if generate_compare and kept_uhd_by_z:
                uc_batches: list[tuple[str, list[tuple[int, int, int]], str, list[str], float, bool]] = []
                for z, ztiles in sorted(kept_uhd_by_z.items()):
                    uc_batches.extend(_make_batches("terrain-30m-compare", ztiles, compare_dir, u_cop))
                if uc_batches:
                    _accumulate(_run_batches(uc_batches, eff_workers))
        finally:
            clear_raster_cache()
            shutil.rmtree(uhd_dir, ignore_errors=True)

    # Remove scratch root if empty
    shutil.rmtree(scratch_root, ignore_errors=True)

    # Export clustered PMTiles v3 (optional; skipped on pure-ZIM builds via --no-pmtiles)
    pmtiles_path: Path | None = None
    pmtiles_bytes = 0
    if export_pmtiles:
        pmtiles_path = out_dir / f"terrazim_{region.slug}_terrain.pmtiles"
        tile_dirs_to_pmtiles(
            [base_dir, lidar_dir],
            pmtiles_path,
            tile_format="webp",
            bounds=target_bbox,
            name=f"terrazim_{region.slug}_terrain",
            description=f"TerraZIM {region.title} tiered Terrain-RGB",
        )
        pmtiles_bytes = pmtiles_path.stat().st_size

    trails_src: Path | None = None
    if bundle_trails_path is not None:
        trails_src = Path(bundle_trails_path)
        if not trails_src.is_file():
            raise FileNotFoundError(f"bundle_trails_path not found: {trails_src}")

    # Stage viewer assets if requested (omitted when data_only=True)
    if viewer_dir is not None and not data_only:
        _copy_viewer_assets(Path(viewer_dir), out_dir)

    # Write region POIs GeoJSON
    pois_path = out_dir / "data" / "backcountry_pois.geojson"
    build_region_pois_geojson(region, output_path=pois_path)

    # Stage optional bundled trails GeoJSON
    if trails_src is not None:
        staged_trails = out_dir / "data" / "trails_roads.geojson"
        staged_trails.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(trails_src, staged_trails)

    # Fetch or stage compact NHD rivers, creeks, and waterbodies GeoJSON
    hydro_path = out_dir / "data" / "hydrography.geojson"
    hydro_rel: str | None = None
    hydro_telemetry: dict[str, Any] | None = None
    if include_hydrography:
        if hydrography_data is not None:
            hydro_fc = hydrography_data
            hydro_path.parent.mkdir(parents=True, exist_ok=True)
            hydro_path.write_text(json.dumps(hydro_fc, separators=(",", ":")), encoding="utf-8")
        elif bbox_area_km2(target_bbox) > 100_000.0:
            logger.info("Skipping live NHD query on mega-region (%.0f km2); use StreetZIM continental vectors.", bbox_area_km2(target_bbox))
            hydro_fc = {"type": "FeatureCollection", "features": [], "metadata": {"skipped_mega_region": True}}
        else:
            try:
                hydro_fc = fetch_nhd_hydrography(target_bbox, output_path=hydro_path)
            except Exception as exc:
                logger.warning("Non-fatal NHD hydrography fetch failure (%s); continuing without waterways.", exc)
                hydro_fc = {"type": "FeatureCollection", "features": [], "metadata": {"error": str(exc)}}
        hydro_features = hydro_fc.get("features") or []
        hydro_meta = hydro_fc.get("metadata") or {}
        if hydro_features and hydro_path.exists():
            hydro_rel = "data/hydrography.geojson"
            hydro_telemetry = {
                "path": str(hydro_path),
                "bytes": hydro_path.stat().st_size,
                "feature_count": len(hydro_features),
                "flowline_count": int(hydro_meta.get("flowline_count", 0)),
                "waterbody_count": int(hydro_meta.get("waterbody_count", 0)),
                "named_waterways_count": int(hydro_meta.get("named_waterways", 0)),
            }

    # Write map-config.json with center, zoom, bounds, losPresets, defaultMissionBbox
    has_lidar_tiles = accum["terrain-lidar"]["tile_count"] > 0
    has_compare_tiles = generate_compare and accum["terrain-30m-compare"]["tile_count"] > 0
    map_config = build_map_config(
        region=region.slug,
        title=region.title,
        bounds=target_bbox,
        center=region.center,
        zoom=region.default_zoom,
        base_max_zoom=region.max_zoom,
        lidar_min_zoom=region.lidar_min_zoom,
        lidar_max_zoom=region.lidar_max_zoom,
        has_lidar=has_lidar_tiles,
        has_compare_30m=has_compare_tiles,
        has_bundled_vector=False,
        hydrography_geojson_rel=hydro_rel,
        uhd_bounds=uhd_bbox if uhd_lidar_max_zoom else None,
        uhd_lidar_max_zoom=uhd_lidar_max_zoom,
        pmtiles_rel=pmtiles_path.name if pmtiles_path is not None else None,
    )
    map_config["losPresets"] = [p.to_dict() for p in region.los_presets]
    map_config["defaultMissionBbox"] = (
        list(region.default_mission_bbox)
        if region.default_mission_bbox is not None
        else list(target_bbox)
    )
    if trails_src is not None:
        mc_sources = dict(map_config.get("sources") or {})
        mc_sources["trails"] = "data/trails_roads.geojson"
        map_config["sources"] = mc_sources
    if data_only:
        map_config["dataOnly"] = True
        map_config["project"] = "terrazim"
    map_config_path = out_dir / "map-config.json"
    map_config_path.write_text(json.dumps(map_config, indent=2), encoding="utf-8")

    # Optional ZIM packing (zero-duplication: omit redundant .pmtiles inside .zim and emit .zim.idx)
    zim_result: dict[str, Any] | None = None
    zim_idx_path: Path | None = None
    zim_idx_bytes: int | None = None
    resolved_zim_path = Path(zim_path) if zim_path is not None else (DIST_DIR / f"terrazim_{region.slug}.zim")
    if pack_zim:
        zim_map_config = dict(map_config)
        zim_sources = dict(zim_map_config.get("sources") or {})
        zim_sources.pop("pmtiles", None)
        zim_map_config["sources"] = zim_sources
        meta = ZimMetadata(
            name=f"terrazim_{region.slug.replace('-', '_')}",
            title=region.title[:MAX_TITLE_LEN],
            description=f"Offline 1m LiDAR & terrain relief ZIM for {region.title}"[:MAX_DESC_LEN],
        )
        if data_only:
            zim_map_config["dataOnly"] = True
            zim_map_config["project"] = "terrazim"
            zim_result = pack_zim_archive(
                resolved_zim_path,
                meta,
                viewer_staging_dir=None,
                terrain_base_dir=base_dir,
                terrain_lidar_dir=lidar_dir if has_lidar_tiles else None,
                terrain_compare_dir=compare_dir if has_compare_tiles else None,
                data_dir=out_dir / "data",
                pmtiles_path=None,
                map_config=zim_map_config,
                bundle_trails_path=trails_src,
                data_only=True,
                workers=eff_workers,
            )
        else:
            effective_viewer = Path(viewer_dir) if viewer_dir is not None else (VIEWER_DIR / "dist")
            if not (effective_viewer / "index.html").exists():
                raise FileNotFoundError(f"Cannot pack ZIM without viewer index.html at {effective_viewer}")
            with tempfile.TemporaryDirectory() as zstage_tmp:
                zstage = Path(zstage_tmp)
                _copy_viewer_assets(effective_viewer, zstage)
                (zstage / "map-config.json").write_text(json.dumps(zim_map_config, indent=2), encoding="utf-8")
                zim_result = pack_zim_archive(
                    resolved_zim_path,
                    meta,
                    viewer_staging_dir=zstage,
                    terrain_base_dir=base_dir,
                    terrain_lidar_dir=lidar_dir if has_lidar_tiles else None,
                    terrain_compare_dir=compare_dir if has_compare_tiles else None,
                    data_dir=out_dir / "data",
                    pmtiles_path=None,
                    map_config=zim_map_config,
                    bundle_trails_path=trails_src,
                    data_only=False,
                    workers=eff_workers,
                )
        zim_idx_path = Path(f"{resolved_zim_path}.idx")
        build_zim_spatial_index(resolved_zim_path, zim_idx_path)
        zim_idx_bytes = zim_idx_path.stat().st_size

    wall_clock_seconds = max(1e-6, time.monotonic() - t_start)
    area_km2 = bbox_area_km2(target_bbox)

    tiers_manifest: dict[str, Any] = {}
    total_written_tiles = 0
    for key, entry in accum.items():
        tc = entry["tile_count"]
        tb = entry["total_bytes"]
        total_written_tiles += tc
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
            "elev_min_m": round(entry["elev_min_m"], 2) if tc and math.isfinite(entry["elev_min_m"]) else None,
            "elev_max_m": round(entry["elev_max_m"], 2) if tc and math.isfinite(entry["elev_max_m"]) else None,
            "zooms": [int(z) for z in by_zoom_formatted.keys()],
            "by_zoom": by_zoom_formatted,
        }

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
        "region": region.slug,
        "title": region.title,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "bbox": list(target_bbox),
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
        "wall_clock_seconds": round(wall_clock_seconds, 3),
        "tiles_per_second": round(total_written_tiles / wall_clock_seconds, 2),
        "peak_scratch_bytes": int(peak_scratch_bytes),
        "chunks_processed": int(chunks_processed),
        "skipped_flat_lidar_tiles": int(skipped_flat_lidar_tiles),
        "workers": int(eff_workers),
        "chunk_deg": eff_chunk_deg,
        "selective_lidar_slope_deg": eff_slope_deg,
        "pmtiles_path": str(pmtiles_path) if pmtiles_path is not None else None,
        "pmtiles_bytes": int(pmtiles_bytes),
        "pois_path": str(pois_path),
        "hydrography": hydro_telemetry,
        "map_config_path": str(map_config_path),
        "zim_path": str(resolved_zim_path) if zim_result is not None else None,
        "zim_bytes": zim_result["size_bytes"] if zim_result is not None else None,
        "zim_idx_path": str(zim_idx_path) if zim_idx_path is not None else None,
        "zim_idx_bytes": zim_idx_bytes,
        "data_only": bool(data_only),
        "bundled_trails_path": str(trails_src) if trails_src is not None else None,
        "sources": {
            "counts": discovered.get("counts", {}),
            "cop30_urls": cop30_urls,
            "usgs10m_urls": usgs10m_urls,
            "usgs1m_urls": usgs1m_urls,
        },
        "tiers": tiers_manifest,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
