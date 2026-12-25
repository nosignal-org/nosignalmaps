"""PMTiles v3 exporter combining TerraZIM Terrain-RGB tile trees."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any, Sequence

from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import write as pmtiles_write

from terrazim.config import PILOT_BBOX, PILOT_PMTILES_PATH, PILOT_TILES_DIR


def _tile_type_from_format(fmt: str) -> tuple[TileType, Compression]:
    f = fmt.lower().lstrip(".")
    if f in ("pbf", "mvt"):
        return TileType.MVT, Compression.GZIP
    if f == "webp":
        return TileType.WEBP, Compression.NONE
    if f == "png":
        return TileType.PNG, Compression.NONE
    if f in ("jpg", "jpeg"):
        return TileType.JPEG, Compression.NONE
    return TileType.UNKNOWN, Compression.NONE


def _make_header(
    tile_type: TileType,
    tile_compression: Compression,
    bounds: tuple[float, float, float, float],
    min_zoom: int,
    max_zoom: int,
    center_zoom: int,
) -> dict[str, Any]:
    w, s, e, n = bounds
    center_lon = (w + e) / 2.0
    center_lat = (s + n) / 2.0
    return {
        "tile_type": tile_type,
        "tile_compression": tile_compression,
        "min_zoom": int(min_zoom),
        "max_zoom": int(max_zoom),
        "min_lon_e7": int(round(w * 1e7)),
        "min_lat_e7": int(round(s * 1e7)),
        "max_lon_e7": int(round(e * 1e7)),
        "max_lat_e7": int(round(n * 1e7)),
        "center_zoom": int(center_zoom),
        "center_lon_e7": int(round(center_lon * 1e7)),
        "center_lat_e7": int(round(center_lat * 1e7)),
    }


def tile_dirs_to_pmtiles(
    tile_dirs: Sequence[Path],
    pmtiles_path: Path,
    *,
    tile_format: str = "webp",
    bounds: tuple[float, float, float, float] = PILOT_BBOX,
    name: str | None = None,
    description: str | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> Path:
    """Package one or more `{z}/{x}/{y}.{ext}` directories into a clustered `.pmtiles` v3 file.

    When multiple directories overlap on the same `(z, x, y)`, later directories in
    `tile_dirs` take precedence.
    """
    pmtiles_path = Path(pmtiles_path)
    pmtiles_path.parent.mkdir(parents=True, exist_ok=True)

    ext = tile_format.lower().lstrip(".")
    tile_type, tile_compression = _tile_type_from_format(ext)

    # Map tile_id -> (z, path) so higher-priority directories cleanly override
    by_tid: dict[int, tuple[int, Path]] = {}
    for tdir in tile_dirs:
        troot = Path(tdir)
        if not troot.exists():
            continue
        for path in troot.rglob(f"*.{ext}"):
            if not path.is_file():
                continue
            try:
                y = int(path.stem)
                x = int(path.parent.name)
                z = int(path.parent.parent.name)
            except ValueError:
                continue
            tid = zxy_to_tileid(z, x, y)
            by_tid[tid] = (z, path)

    if not by_tid:
        raise ValueError(f"No .{ext} tiles found in {[str(d) for d in tile_dirs]}")

    records = sorted((tid, z, path) for tid, (z, path) in by_tid.items())
    zooms = [r[1] for r in records]
    min_z = min(zooms)
    max_z = max(zooms)
    center_z = int(round((min_z + max_z) / 2))

    pm_meta: dict[str, Any] = {
        "name": name or pmtiles_path.stem,
        "format": ext,
        "encoding": "mapbox" if ext == "webp" else "unknown",
        "bounds": ",".join(str(v) for v in bounds),
        "minzoom": min_z,
        "maxzoom": max_z,
        "tile_count": len(records),
    }
    if description:
        pm_meta["description"] = description
    if extra_metadata:
        pm_meta.update(extra_metadata)

    with pmtiles_write(str(pmtiles_path)) as writer:
        for tid, _, path in records:
            data = path.read_bytes()
            if tile_type == TileType.MVT and data[:2] != b"\x1f\x8b":
                data = gzip.compress(data, mtime=0)
            writer.write_tile(tid, data)
        header = _make_header(tile_type, tile_compression, bounds, min_z, max_z, center_z)
        writer.finalize(header, pm_meta)

    return pmtiles_path


def tile_dir_to_pmtiles(
    tile_dir: Path,
    pmtiles_path: Path,
    *,
    tile_format: str = "webp",
    bounds: tuple[float, float, float, float] = PILOT_BBOX,
    name: str | None = None,
) -> Path:
    """Package a single `{z}/{x}/{y}.{ext}` directory into a clustered `.pmtiles` v3 file."""
    return tile_dirs_to_pmtiles(
        [tile_dir],
        pmtiles_path,
        tile_format=tile_format,
        bounds=bounds,
        name=name,
    )


def export_pilot_pmtiles(
    tiles_root: Path | None = None,
    pmtiles_path: Path | None = None,
    *,
    bounds: tuple[float, float, float, float] = PILOT_BBOX,
) -> Path:
    """Export Yosemite `terrain-base` + `terrain-lidar` into `terrazim_yosemite_terrain.pmtiles`."""
    root = Path(tiles_root or PILOT_TILES_DIR)
    out = Path(pmtiles_path or PILOT_PMTILES_PATH)
    return tile_dirs_to_pmtiles(
        [root / "terrain-base", root / "terrain-lidar"],
        out,
        tile_format="webp",
        bounds=bounds,
        name="terrazim_yosemite_terrain",
        description="TerraZIM Yosemite Valley tiered Terrain-RGB (Copernicus 30m -> USGS 10m -> USGS 1m LiDAR)",
    )
