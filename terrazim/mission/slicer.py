"""Polygon-clipped TerraZIM Mission Slicer & TAK Data Package (.zip) builder.

Designed with ZERO GDAL/rasterio/pyproj dependencies so it can run inside lightweight
container images (e.g. ``python:3.12-slim``) using pre-rendered Terrain-RGB tiles.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any, Callable
import uuid
import xml.etree.ElementTree as ET
import zipfile

from libzim.writer import Compression, Creator, Hint
import mercantile
import numpy as np
from PIL import Image
from shapely.geometry import MultiPolygon, Polygon, box, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from terrazim.config import DATA_DIR, DIST_DIR, PILOT_DATA_DIR, PILOT_DIST_DIR, PILOT_TILES_DIR, VIEWER_DIR
from terrazim.fetch.alerts import fetch_pre_mission_alerts
from terrazim.zim.pack import (
    ZimMetadata,
    _TerraZimItem,
    _extract_html_title,
    _guess_mimetype,
    _iter_files,
    pack_zim_archive,
    should_compress_entry,
)
from terrazim.zim.streetzim_merge import build_map_config, merge_streetzim_layer
from terrazim.zim.tile_alias import TileAliaser
from terrazim.zim.viewer_pack import build_data_only_stub_html
from terrazim.zim.zim_index import read_tile_by_zim_index

VALID_RENDER_MODES: tuple[str, ...] = ("topo_sun", "slope_grade", "elev_band", "lidar_mono")
_RENDER_MODE_ALIASES: dict[str, str] = {
    "slope": "slope_grade",
    "bare_mono": "lidar_mono",
}


def normalize_render_mode(raw: str | None) -> str:
    """Normalize shader/render mode aliases (`slope`, `bare_mono`) to canonical modes."""
    val = str(raw or "topo_sun").strip().lower()
    if not val:
        val = "topo_sun"
    val = _RENDER_MODE_ALIASES.get(val, val)
    if val not in VALID_RENDER_MODES:
        raise ValueError(f"Invalid render_mode {raw!r}; expected one of {VALID_RENDER_MODES}")
    return val

_EARTH_AUTHALIC_RADIUS_M = 6371007.181

_TOPO_STOPS: tuple[tuple[float, tuple[float, float, float]], ...] = (
    (0.0, (52.0, 114.0, 64.0)),
    (0.2, (98.0, 138.0, 82.0)),
    (0.42, (176.0, 160.0, 128.0)),
    (0.65, (158.0, 154.0, 148.0)),
    (0.84, (122.0, 132.0, 146.0)),
    (1.0, (242.0, 246.0, 252.0)),
)

_ELEV_BAND_STOPS: tuple[tuple[float, tuple[float, float, float]], ...] = (
    (0.0, (36.0, 214.0, 184.0)),
    (0.5, (248.0, 208.0, 62.0)),
    (1.0, (242.0, 88.0, 126.0)),
)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "slice"


def _validate_wgs84_bounds(geom: BaseGeometry) -> None:
    if geom.is_empty:
        raise ValueError("Mission geometry is empty.")
    minx, miny, maxx, maxy = geom.bounds
    if not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
        raise ValueError("Mission geometry contains non-finite coordinates.")
    if minx < -180.0 or maxx > 180.0 or miny < -90.0 or maxy > 90.0:
        raise ValueError(
            f"Mission geometry coordinates out of WGS84 bounds [-180, -90, 180, 90]: {geom.bounds}"
        )
    if geom.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError(f"Mission geometry must be Polygon or MultiPolygon, got {geom.geom_type}.")
    if geom.area <= 0.0:
        raise ValueError("Mission geometry has zero area.")


def _extract_polygon_geoms(raw: Any) -> list[BaseGeometry]:
    if not isinstance(raw, dict):
        raise ValueError("GeoJSON geometry must be a JSON object.")
    gtype = raw.get("type")
    if gtype in ("Polygon", "MultiPolygon"):
        return [shape(raw)]
    if gtype == "Feature":
        geom = raw.get("geometry")
        if not geom:
            raise ValueError("GeoJSON Feature has null/missing geometry.")
        return _extract_polygon_geoms(geom)
    if gtype == "FeatureCollection":
        features = raw.get("features")
        if not isinstance(features, list) or not features:
            raise ValueError("GeoJSON FeatureCollection contains no features.")
        collected: list[BaseGeometry] = []
        for feat in features:
            if not isinstance(feat, dict):
                continue
            geom = feat.get("geometry")
            if geom:
                collected.extend(_extract_polygon_geoms(geom))
        if not collected:
            raise ValueError("GeoJSON FeatureCollection contains no polygonal geometries.")
        return collected
    raise ValueError(f"Unsupported GeoJSON type: {gtype!r}")


def parse_mission_geometry(geojson_or_bbox: Any) -> Polygon | MultiPolygon:
    """Parse a WGS84 bounding box ``[minLon, minLat, maxLon, maxLat]`` or GeoJSON into a valid Shapely geometry.

    Raises ``ValueError`` on invalid, non-polygonal, out-of-range, or empty geometry.
    """
    if isinstance(geojson_or_bbox, str):
        try:
            geojson_or_bbox = json.loads(geojson_or_bbox)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON geometry string: {exc}") from exc

    if isinstance(geojson_or_bbox, (Polygon, MultiPolygon)):
        geom: BaseGeometry = geojson_or_bbox
        if not geom.is_valid:
            geom = geom.buffer(0)
        _validate_wgs84_bounds(geom)
        return geom  # type: ignore[return-value]

    if isinstance(geojson_or_bbox, (list, tuple)):
        if (
            len(geojson_or_bbox) >= 3
            and all(isinstance(pt, (list, tuple)) and len(pt) >= 2 for pt in geojson_or_bbox)
        ):
            try:
                ring = [(float(pt[0]), float(pt[1])) for pt in geojson_or_bbox]
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Polygon ring coordinates must be numeric: {exc}") from exc
            if ring[0] != ring[-1]:
                ring.append(ring[0])
            poly_geom: BaseGeometry = Polygon(ring)
            if not poly_geom.is_valid:
                poly_geom = poly_geom.buffer(0)
            _validate_wgs84_bounds(poly_geom)
            return poly_geom  # type: ignore[return-value]
        if len(geojson_or_bbox) != 4:
            raise ValueError(f"Bounding box must have 4 elements [minLon, minLat, maxLon, maxLat], got {len(geojson_or_bbox)}.")
        try:
            min_lon, min_lat, max_lon, max_lat = (float(v) for v in geojson_or_bbox)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Bounding box coordinates must be numeric: {exc}") from exc
        if not all(math.isfinite(v) for v in (min_lon, min_lat, max_lon, max_lat)):
            raise ValueError("Bounding box contains non-finite coordinates.")
        if min_lon < -180.0 or max_lon > 180.0 or min_lat < -90.0 or max_lat > 90.0:
            raise ValueError("Bounding box coordinates must be within WGS84 [-180..180, -90..90].")
        if min_lon >= max_lon or min_lat >= max_lat:
            raise ValueError(
                f"Invalid bounding box ordering (require minLon < maxLon and minLat < maxLat): {geojson_or_bbox}"
            )
        return box(min_lon, min_lat, max_lon, max_lat)

    if isinstance(geojson_or_bbox, dict):
        geoms = _extract_polygon_geoms(geojson_or_bbox)
        fixed: list[BaseGeometry] = []
        for g in geoms:
            if not g.is_valid:
                g = g.buffer(0)
            if not g.is_empty:
                fixed.append(g)
        if not fixed:
            raise ValueError("Mission GeoJSON resolved to empty geometry.")
        merged = fixed[0] if len(fixed) == 1 else unary_union(fixed)
        if not merged.is_valid:
            merged = merged.buffer(0)
        _validate_wgs84_bounds(merged)
        return merged  # type: ignore[return-value]

    raise ValueError(
        f"Expected [minLon, minLat, maxLon, maxLat] bbox or GeoJSON Polygon/MultiPolygon/Feature/FeatureCollection, got {type(geojson_or_bbox).__name__}"
    )


def _ring_area_m2(coords: Any) -> float:
    pts = list(coords)
    if len(pts) < 3:
        return 0.0
    total = 0.0
    n = len(pts)
    for i in range(n):
        lon1, lat1 = pts[i][0], pts[i][1]
        lon2, lat2 = pts[(i + 1) % n][0], pts[(i + 1) % n][1]
        lam1 = math.radians(lon1)
        lam2 = math.radians(lon2)
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        total += (lam2 - lam1) * (2.0 + math.sin(phi1) + math.sin(phi2))
    return abs(total) * (_EARTH_AUTHALIC_RADIUS_M ** 2) / 2.0


def _geodesic_area_km2(geom: Polygon | MultiPolygon) -> float:
    """Compute approximate WGS84 spherical-excess area in km^2 without pyproj."""
    polys = [geom] if isinstance(geom, Polygon) else list(geom.geoms)
    area_m2 = 0.0
    for p in polys:
        outer = _ring_area_m2(p.exterior.coords)
        holes = sum(_ring_area_m2(r.coords) for r in p.interiors)
        area_m2 += max(0.0, outer - holes)
    return round(area_m2 / 1_000_000.0, 4)


def _scan_tier_tiles(
    tier_dir: Path,
    poly: Polygon | MultiPolygon,
    *,
    zoom_min: int,
    zoom_max: int,
) -> list[tuple[int, int, int, Path]]:
    if not tier_dir.exists():
        return []
    matches: list[tuple[int, int, int, Path]] = []
    for z_dir in tier_dir.iterdir():
        if not z_dir.is_dir():
            continue
        try:
            z = int(z_dir.name)
        except ValueError:
            continue
        if z < zoom_min or z > zoom_max:
            continue
        for x_dir in z_dir.iterdir():
            if not x_dir.is_dir():
                continue
            try:
                x = int(x_dir.name)
            except ValueError:
                continue
            for tile_path in x_dir.iterdir():
                if not tile_path.is_file() or tile_path.suffix.lower() != ".webp":
                    continue
                try:
                    y = int(tile_path.stem)
                except ValueError:
                    continue
                b = mercantile.bounds(x, y, z)
                if poly.intersects(box(b.west, b.south, b.east, b.north)):
                    matches.append((z, x, y, tile_path))
    matches.sort(key=lambda item: (item[0], item[1], item[2]))
    return matches


def select_intersecting_tiles(
    poly: Polygon | MultiPolygon,
    tiles_dir: Path,
    min_zoom: int = 8,
    max_zoom: int = 15,
) -> dict[str, list[tuple[int, int, int, Path]]]:
    """Select Terrain-RGB WebP tiles in ``terrain-base`` (z8..13) and ``terrain-lidar`` (z14..15) intersecting ``poly``."""
    troot = Path(tiles_dir)
    base_tiles = _scan_tier_tiles(
        troot / "terrain-base",
        poly,
        zoom_min=max(8, min_zoom),
        zoom_max=min(13, max_zoom),
    )
    lidar_tiles = _scan_tier_tiles(
        troot / "terrain-lidar",
        poly,
        zoom_min=max(14, min_zoom),
        zoom_max=min(17, max_zoom),
    )
    return {
        "terrain-base": base_tiles,
        "terrain-lidar": lidar_tiles,
    }


def resolve_tile_from_zim_stack(
    zim_stack: list[tuple[Path, dict[str, Any]]],
    tier: str,
    z: int,
    x: int,
    y: int,
) -> bytes | None:
    """Resolve raw tile bytes from an ordered `[addendum_N, ..., addendum_1, base]` `.zim`+`.zim.idx` stack.

    Checks highest-precedence addendums first and falls back to the base `.zim` when uncovered.
    """
    for zpath, idx_data in zim_stack:
        raw = read_tile_by_zim_index(zpath, idx_data, tier, z, x, y)
        if raw is not None:
            return raw
    return None


def slice_tiles_from_zim_stack(
    poly: Polygon | MultiPolygon,
    base_zim_path: Path,
    *,
    addendum_zim_paths: list[Path] | None = None,
    out_tiles_dir: Path,
    min_zoom: int = 8,
    max_zoom: int = 15,
    tiers: tuple[str, ...] = ("terrain-base", "terrain-lidar"),
) -> dict[str, Any]:
    """Merge tiles intersecting *poly* from Base + Addendum `.zim`+`.zim.idx` archives into *out_tiles_dir*.

    Addendums are ordered by `addendum_seq` DESC (from `.zim.idx` or `map-config.json`, breaking ties by
    input order reversed) so newer addendum tiles override base tiles while uncovered base tiles are
    preserved — ensuring single-`.zim` ATAK mission exports receive updates with zero Kotlin plugin edits.
    """
    from libzim.reader import Archive

    def _load_idx_and_seq(zp: Path, fallback_order: int) -> tuple[int, Path, dict[str, Any]]:
        zp = Path(zp)
        idx_p = Path(f"{zp}.idx")
        if not idx_p.is_file():
            raise FileNotFoundError(f"Missing companion spatial index: {idx_p}")
        idx_data = json.loads(idx_p.read_text(encoding="utf-8"))
        seq_raw = idx_data.get("addendum_seq")
        if seq_raw is None:
            seq_raw = idx_data.get("addendumSeq")
        if seq_raw is None:
            try:
                arc = Archive(str(zp))
                if arc.has_entry_by_path("map-config.json"):
                    mc = json.loads(bytes(arc.get_entry_by_path("map-config.json").get_item().content).decode("utf-8"))
                    seq_raw = mc.get("addendum_seq") if mc.get("addendum_seq") is not None else mc.get("addendumSeq")
            except Exception:
                pass
        seq = int(seq_raw) if seq_raw is not None else fallback_order
        return seq, zp, idx_data

    addendum_entries: list[tuple[int, int, Path, dict[str, Any]]] = []
    for i, ap in enumerate(addendum_zim_paths or []):
        seq, zp, idx_data = _load_idx_and_seq(ap, i + 1)
        addendum_entries.append((seq, i, zp, idx_data))
    # Highest addendum_seq first, then latest provided index first.
    addendum_entries.sort(key=lambda item: (item[0], item[1]), reverse=True)

    _, base_zp, base_idx = _load_idx_and_seq(base_zim_path, 0)
    ordered_stack: list[tuple[Path, dict[str, Any]]] = [
        (zp, idx_data) for _, _, zp, idx_data in addendum_entries
    ] + [(base_zp, base_idx)]

    out_root = Path(out_tiles_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    written_by_tier: dict[str, int] = {}
    overridden_by_addendum = 0

    for tier in tiers:
        all_coords: set[tuple[int, int, int]] = set()
        for _, idx_data in ordered_stack:
            tmap = (idx_data.get("tiers") or {}).get(tier) or {}
            for key in tmap:
                parts = key.split("/")
                if len(parts) != 3:
                    continue
                try:
                    z, x, y = int(parts[0]), int(parts[1]), int(parts[2])
                except ValueError:
                    continue
                if z < min_zoom or z > max_zoom:
                    continue
                b = mercantile.bounds(x, y, z)
                if poly.intersects(box(b.west, b.south, b.east, b.north)):
                    all_coords.add((z, x, y))

        tier_written = 0
        for z, x, y in sorted(all_coords):
            chosen_raw: bytes | None = None
            from_addendum = False
            for stack_i, (zp, idx_data) in enumerate(ordered_stack):
                raw = read_tile_by_zim_index(zp, idx_data, tier, z, x, y)
                if raw is not None:
                    chosen_raw = raw
                    from_addendum = stack_i < len(addendum_entries)
                    break
            if chosen_raw is None:
                continue
            dst = out_root / tier / str(z) / str(x) / f"{y}.webp"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(chosen_raw)
            tier_written += 1
            if from_addendum:
                overridden_by_addendum += 1
        written_by_tier[tier] = tier_written

    return {
        "out_tiles_dir": str(out_root),
        "tiers": written_by_tier,
        "total_tiles": sum(written_by_tier.values()),
        "addendum_tiles_applied": overridden_by_addendum,
        "stack_order": [zp.name for zp, _ in ordered_stack],
    }


def _resolve_pois_path(tiles_dir: Path, pois_geojson_path: Path | None) -> Path | None:
    if pois_geojson_path is not None:
        return Path(pois_geojson_path)
    candidates = (
        Path(tiles_dir).parent / "data" / "backcountry_pois.geojson",
        PILOT_DIST_DIR / "data" / "backcountry_pois.geojson",
        PILOT_DATA_DIR / "backcountry_pois.geojson",
    )
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def _resolve_viewer_dir(tiles_dir: Path, viewer_dir: Path | None) -> Path:
    if viewer_dir is not None:
        return Path(viewer_dir)
    candidates = (
        Path(tiles_dir).parent,
        VIEWER_DIR / "dist",
        PILOT_DIST_DIR,
    )
    for cand in candidates:
        if (cand / "index.html").exists():
            return cand
    return VIEWER_DIR / "dist"


def _load_pois_geojson(pois_source: Any) -> dict[str, Any]:
    if pois_source is None:
        return {"type": "FeatureCollection", "features": []}
    if isinstance(pois_source, dict):
        return pois_source
    if isinstance(pois_source, Path):
        if not pois_source.exists():
            return {"type": "FeatureCollection", "features": []}
        return json.loads(pois_source.read_text(encoding="utf-8"))
    if isinstance(pois_source, str):
        p = Path(pois_source)
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
        return json.loads(pois_source)
    return {"type": "FeatureCollection", "features": []}


def filter_pois_for_polygon(
    poly: Polygon | MultiPolygon,
    pois_source: Any,
    *,
    buffer_deg: float = 0.005,
) -> dict[str, Any]:
    """Return a GeoJSON FeatureCollection of POIs intersecting ``poly.buffer(buffer_deg)``."""
    raw = _load_pois_geojson(pois_source)
    buffered = poly.buffer(buffer_deg) if buffer_deg > 0 else poly
    kept: list[dict[str, Any]] = []
    for feat in raw.get("features") or []:
        if not isinstance(feat, dict) or not feat.get("geometry"):
            continue
        try:
            fgeom = shape(feat["geometry"])
        except Exception:
            continue
        if not fgeom.is_empty and buffered.intersects(fgeom):
            kept.append(feat)
    return {
        "type": "FeatureCollection",
        "name": raw.get("name", "mission_pois"),
        "features": kept,
    }


def _estimate_viewer_compressed_bytes(viewer_dir: Path) -> int:
    if not viewer_dir.exists():
        return 420_000
    total = 0
    for p in viewer_dir.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(viewer_dir).as_posix()
        if rel.startswith("tiles/") or rel.endswith(".pmtiles") or rel.endswith(".zim"):
            continue
        sz = p.stat().st_size
        if p.suffix.lower() in (".js", ".css", ".html", ".svg", ".json", ".geojson"):
            total += int(sz * 0.36)
        else:
            total += sz
    return max(total, 64_000)


def _resolve_basemap_zim_and_idx(
    tiles_dir: Path,
    basemap_zim: Path | None,
    basemap_idx_data: dict[str, Any] | None,
    layers: list[str] | None,
) -> tuple[Path | None, dict[str, Any] | None]:
    resolved_zim: Path | None = Path(basemap_zim) if basemap_zim is not None else None
    if resolved_zim is None:
        wants_basemap = bool(layers and any(str(l).strip().lower() == "basemap" for l in layers))
        cand_dirs: list[Path] = [Path(tiles_dir).parent, Path(tiles_dir).parent / "downloads"]
        if wants_basemap:
            cand_dirs.extend([DATA_DIR, DIST_DIR])
        for cdir in cand_dirs:
            if not cdir.is_dir():
                continue
            for name in ("openmapzim_world_base.zim", "openmapzim_basemap.zim"):
                cand = cdir / name
                if cand.is_file() and (Path(f"{cand}.idx").is_file() or basemap_idx_data is not None):
                    resolved_zim = cand
                    break
            if resolved_zim is not None:
                break
            for cand in sorted(cdir.glob("openmapzim_basemap*.zim")):
                if cand.is_file() and (Path(f"{cand}.idx").is_file() or basemap_idx_data is not None):
                    resolved_zim = cand
                    break
            if resolved_zim is not None:
                break

    if resolved_zim is None and basemap_idx_data is None:
        return None, None

    idx_data = basemap_idx_data
    if idx_data is None and resolved_zim is not None:
        idx_path = Path(f"{resolved_zim}.idx")
        if idx_path.is_file():
            try:
                idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
            except Exception:
                idx_data = None
    return resolved_zim, idx_data


def _select_basemap_tiles_from_idx(
    poly: Polygon | MultiPolygon,
    idx_data: dict[str, Any] | None,
    *,
    min_zoom: int = 0,
    max_zoom: int = 6,
) -> dict[str, list[tuple[int, int, int, int]]]:
    out: dict[str, list[tuple[int, int, int, int]]] = {"basemap": [], "terrain-base": []}
    if not isinstance(idx_data, dict):
        return out
    tiers = idx_data.get("tiers") or {}
    zmin = max(0, int(min_zoom))
    zmax = min(6, int(max_zoom))
    if zmin > zmax:
        return out

    minx, miny, maxx, maxy = poly.bounds
    for tier_name in ("basemap", "terrain-base"):
        tier_map = tiers.get(tier_name)
        if not isinstance(tier_map, dict) or not tier_map:
            continue
        est_bbox_tiles = 0
        for z in range(zmin, zmax + 1):
            try:
                ul = mercantile.tile(minx, maxy, z)
                lr = mercantile.tile(maxx, miny, z)
                est_bbox_tiles += max(1, (lr.x - ul.x + 1) * (lr.y - ul.y + 1))
            except Exception:
                est_bbox_tiles += len(tier_map) + 1

        matches: list[tuple[int, int, int, int]] = []
        if est_bbox_tiles <= len(tier_map):
            for z in range(zmin, zmax + 1):
                for t in mercantile.tiles(minx, miny, maxx, maxy, [z]):
                    entry = tier_map.get(f"{t.z}/{t.x}/{t.y}")
                    if not isinstance(entry, list) or len(entry) != 2:
                        continue
                    length = int(entry[1])
                    if length <= 0:
                        continue
                    b = mercantile.bounds(t.x, t.y, t.z)
                    if poly.intersects(box(b.west, b.south, b.east, b.north)):
                        matches.append((t.z, t.x, t.y, length))
        else:
            for key, entry in tier_map.items():
                if not isinstance(entry, list) or len(entry) != 2:
                    continue
                length = int(entry[1])
                if length <= 0:
                    continue
                parts = str(key).split("/")
                if len(parts) != 3:
                    continue
                try:
                    z, x, y = int(parts[0]), int(parts[1]), int(parts[2])
                except ValueError:
                    continue
                if z < zmin or z > zmax:
                    continue
                b = mercantile.bounds(x, y, z)
                if poly.intersects(box(b.west, b.south, b.east, b.north)):
                    matches.append((z, x, y, length))
        matches.sort()
        out[tier_name] = matches
    return out


def _normalize_layer_list(layers: list[Any] | None) -> list[str] | None:
    if layers is None:
        return None
    out: list[str] = []
    for item in layers:
        if isinstance(item, dict):
            lid = str(item.get("id") or "").strip()
            if lid:
                out.append(lid)
        else:
            lid = str(item or "").strip()
            if lid:
                out.append(lid)
    return out


def estimate_mission_package(
    geojson_or_bbox: Any,
    tiles_dir: Path = PILOT_TILES_DIR,
    *,
    pois_geojson_path: Path | None = None,
    viewer_dir: Path | None = None,
    min_zoom: int = 8,
    max_zoom: int = 15,
    include_zim: bool = True,
    include_mbtiles: bool = True,
    include_kml: bool = True,
    bundle_viewer: bool = True,
    layers: list[str] | None = None,
    archives: list[str] | None = None,
    include_alerts: bool = False,
    basemap_zim: Path | None = None,
    basemap_idx_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform a fast dry-run estimate of tile counts, POIs, area, and artifact sizes."""
    poly = parse_mission_geometry(geojson_or_bbox)
    tdir = Path(tiles_dir)
    selected = select_intersecting_tiles(poly, tdir, min_zoom=min_zoom, max_zoom=max_zoom)
    base_list = selected["terrain-base"]
    lidar_list = selected["terrain-lidar"]
    regional_count = len(base_list) + len(lidar_list)

    norm_layers = _normalize_layer_list(layers)
    wants_basemap = bool(norm_layers and any(l.lower() == "basemap" for l in norm_layers))
    resolved_bm_zim, resolved_bm_idx = _resolve_basemap_zim_and_idx(
        tdir, basemap_zim, basemap_idx_data, norm_layers
    )
    bm_basemap_tiles: list[tuple[int, int, int, int]] = []
    bm_terrain_tiles: list[tuple[int, int, int, int]] = []
    bm_dir_tiles: list[tuple[int, int, int, Path]] = []

    if wants_basemap or regional_count == 0:
        bm_zmax = min(6, max(0, int(max_zoom)))
        if resolved_bm_idx is not None:
            bm_sel = _select_basemap_tiles_from_idx(poly, resolved_bm_idx, min_zoom=0, max_zoom=bm_zmax)
            bm_basemap_tiles = bm_sel["basemap"]
            existing_base_coords = {(z, x, y) for z, x, y, _ in base_list}
            bm_terrain_tiles = [
                item for item in bm_sel["terrain-base"] if (item[0], item[1], item[2]) not in existing_base_coords
            ]
        if not bm_basemap_tiles and (tdir / "basemap").is_dir():
            bm_dir_tiles = _scan_tier_tiles(tdir / "basemap", poly, zoom_min=0, zoom_max=bm_zmax)

    basemap_count = len(bm_basemap_tiles) + len(bm_dir_tiles)
    terrain_count = len(base_list) + len(lidar_list) + len(bm_terrain_tiles)
    tile_count = terrain_count + basemap_count

    resolved_pois = _resolve_pois_path(tdir, pois_geojson_path)
    filtered_pois = filter_pois_for_polygon(poly, resolved_pois)
    poi_count = len(filtered_pois["features"])

    raw_tile_bytes = (
        sum(p.stat().st_size for _, _, _, p in base_list)
        + sum(p.stat().st_size for _, _, _, p in lidar_list)
        + sum(p.stat().st_size for _, _, _, p in bm_dir_tiles)
        + sum(length for _, _, _, length in bm_basemap_tiles)
        + sum(length for _, _, _, length in bm_terrain_tiles)
    )

    resolved_viewer = _resolve_viewer_dir(tdir, viewer_dir)
    viewer_est = _estimate_viewer_compressed_bytes(resolved_viewer) if bundle_viewer else 2_400
    est_zim = (viewer_est + raw_tile_bytes + 32_768) if include_zim else 0
    est_mbtiles = (terrain_count * 48_000 + 16_384) if (include_mbtiles and terrain_count > 0) else 0
    est_kml = (2_048 + poi_count * 512) if include_kml else 0
    est_alerts = 4_096 if include_alerts else 0
    est_zip = int((est_zim + est_mbtiles + est_kml + est_alerts) * 0.98) + 4_096
    est_build_seconds = round(
        max(0.5, tile_count * 0.045 + (1.2 if (include_zim and bundle_viewer) else 0.3 if include_zim else 0.0) + (0.8 if (include_mbtiles and terrain_count > 0) else 0.0)),
        1,
    )

    minx, miny, maxx, maxy = poly.bounds
    res: dict[str, Any] = {
        "tile_count": tile_count,
        "base_tiles": len(base_list) + len(bm_terrain_tiles),
        "lidar_tiles": len(lidar_list),
        "basemap_tiles": basemap_count,
        "poi_count": poi_count,
        "area_km2": _geodesic_area_km2(poly),
        "min_zoom": min_zoom,
        "max_zoom": max_zoom,
        "bundle_viewer": bool(bundle_viewer),
        "data_only": not bool(bundle_viewer),
        "include_alerts": bool(include_alerts),
        "estimated_zim_bytes": est_zim,
        "estimated_mbtiles_bytes": est_mbtiles,
        "estimated_kml_bytes": est_kml,
        "estimated_zip_bytes": est_zip,
        "estimated_bytes": est_zip,
        "zim_bytes": est_zim,
        "mbtiles_bytes": est_mbtiles,
        "kml_bytes": est_kml,
        "estimated_build_seconds": est_build_seconds,
        "bounds": [round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6)],
    }
    if norm_layers is not None:
        res["layers"] = list(norm_layers)
    if archives is not None:
        res["archives"] = list(archives)
    return res


def _sample_color_ramp(
    stops: tuple[tuple[float, tuple[float, float, float]], ...],
    t: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    t_clipped = np.clip(t, 0.0, 1.0)
    xs = [s[0] for s in stops]
    rs = [s[1][0] for s in stops]
    gs = [s[1][1] for s in stops]
    bs = [s[1][2] for s in stops]
    return (
        np.interp(t_clipped, xs, rs),
        np.interp(t_clipped, xs, gs),
        np.interp(t_clipped, xs, bs),
    )


def _sun_vector(az_deg: float, el_deg: float) -> tuple[float, float, float]:
    az = math.radians(az_deg)
    el = math.radians(el_deg)
    cos_el = math.cos(el)
    return (math.sin(az) * cos_el, math.cos(az) * cos_el, math.sin(el))


def _render_terrain_rgb_tile_to_png(
    tile_path: Path,
    z: int,
    y: int,
    *,
    render_mode: str,
    sun_azimuth: float,
    sun_elevation: float,
    exaggeration: float,
    min_elev_m: float = 1500.0,
    max_elev_m: float = 2400.0,
    multi_dir: bool = True,
) -> bytes:
    with Image.open(tile_path) as im:
        rgba = np.asarray(im.convert("RGBA"), dtype=np.float64)

    elev = -10000.0 + (rgba[..., 0] * 65536.0 + rgba[..., 1] * 256.0 + rgba[..., 2]) * 0.1
    nodata = (rgba[..., 3] == 0.0) | (elev <= -9000.0) | ~np.isfinite(elev)

    # Pad elevation by 1 pixel on each edge and replace nodata neighbors with center pixel
    padded_e = np.pad(elev, 1, mode="edge")
    padded_nd = np.pad(nodata, 1, mode="edge")

    h, w = elev.shape

    def _nbr(dr: int, dc: int) -> np.ndarray:
        r0, r1 = 1 + dr, 1 + dr + h
        c0, c1 = 1 + dc, 1 + dc + w
        sub = padded_e[r0:r1, c0:c1]
        sub_nd = padded_nd[r0:r1, c0:c1]
        return np.where(sub_nd, elev, sub)

    tl, tc, tr = _nbr(-1, -1), _nbr(-1, 0), _nbr(-1, 1)
    ml, mr = _nbr(0, -1), _nbr(0, 1)
    bl, bc, br = _nbr(1, -1), _nbr(1, 0), _nbr(1, 1)

    n = 1 << z
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - (2.0 * (y + 0.5)) / n)))
    meters_per_px = max(1e-6, (156543.03392 * math.cos(lat_rad)) / n)
    inv_denom = 1.0 / (8.0 * meters_per_px)

    dzdx_raw = ((tr + 2.0 * mr + br) - (tl + 2.0 * ml + bl)) * inv_denom
    dzdy_raw = ((tl + 2.0 * tc + tr) - (bl + 2.0 * bc + br)) * inv_denom

    ex = max(0.5, float(exaggeration))
    dzdx = dzdx_raw * ex
    dzdy = dzdy_raw * ex

    nx = -dzdx
    ny = -dzdy
    inv_len = 1.0 / np.sqrt(nx * nx + ny * ny + 1.0)
    unx = nx * inv_len
    uny = ny * inv_len
    unz = inv_len

    sx1, sy1, sz1 = _sun_vector(sun_azimuth, sun_elevation)
    dot1 = np.maximum(0.0, unx * sx1 + uny * sy1 + unz * sz1)
    if multi_dir:
        sx2, sy2, sz2 = _sun_vector((sun_azimuth + 65.0) % 360.0, min(78.0, sun_elevation + 18.0))
        dot2 = np.maximum(0.0, unx * sx2 + uny * sy2 + unz * sz2)
        shade = 0.12 + 0.88 * dot1 + 0.15 * dot2
    else:
        shade = 0.1 + 0.96 * dot1
    slope_mag = 1.0 - unz

    if render_mode == "topo_sun":
        t = (elev - 1100.0) / (2900.0 - 1100.0)
        pr, pg, pb = _sample_color_ramp(_TOPO_STOPS, t)
        contrast = np.clip(shade - slope_mag * 0.08, 0.2, 1.28)
        cr = pr * contrast
        cg = pg * contrast
        cb = pb * contrast
    elif render_mode == "slope_grade":
        slope_deg = np.degrees(np.arctan(np.hypot(dzdx_raw, dzdy_raw)))
        cr = np.empty_like(slope_deg)
        cg = np.empty_like(slope_deg)
        cb = np.empty_like(slope_deg)

        m0 = slope_deg < 5.0
        m1 = (slope_deg >= 5.0) & (slope_deg < 15.0)
        m2 = (slope_deg >= 15.0) & (slope_deg < 27.0)
        m3 = (slope_deg >= 27.0) & (slope_deg < 45.0)
        m4 = slope_deg >= 45.0

        cr[m0], cg[m0], cb[m0] = 52.0, 168.0, 83.0

        f1 = (slope_deg[m1] - 5.0) / 10.0
        cr[m1] = 148.0 + 56.0 * f1
        cg[m1] = 184.0 + 8.0 * f1
        cb[m1] = 108.0 + 18.0 * f1

        f2 = (slope_deg[m2] - 15.0) / 12.0
        cr[m2] = 234.0 + 10.0 * f2
        cg[m2] = 188.0 - 20.0 * f2
        cb[m2] = 62.0 - 14.0 * f2

        f3 = (slope_deg[m3] - 27.0) / 18.0
        cr[m3] = 240.0 - 12.0 * f3
        cg[m3] = 118.0 - 34.0 * f3
        cb[m3] = 58.0 + 8.0 * f3

        cr[m4], cg[m4], cb[m4] = 188.0, 24.0, 48.0

        mod = np.minimum(1.15, 0.7 + 0.36 * shade)
        cr *= mod
        cg *= mod
        cb *= mod
    elif render_mode == "elev_band":
        max_b = max(min_elev_m + 10.0, max_elev_m)
        span = max_b - min_elev_m
        mod = np.clip(0.34 + 0.78 * shade, 0.28, 1.2)
        in_band = (elev >= min_elev_m) & (elev <= max_b)
        t = (elev - min_elev_m) / span
        br_c, bg_c, bb_c = _sample_color_ramp(_ELEV_BAND_STOPS, t)
        dim = 74.0 * mod
        cr = np.where(in_band, br_c * mod, dim * 0.92)
        cg = np.where(in_band, bg_c * mod, dim * 0.96)
        cb = np.where(in_band, bb_c * mod, dim * 1.05)
    elif render_mode == "lidar_mono":
        raw = np.clip(shade - slope_mag * 0.14, 0.05, 1.18)
        boosted = np.clip(0.5 + (raw - 0.52) * 1.25, 0.0, 1.0)
        v = 18.0 + boosted * 230.0
        cr = v
        cg = v * 1.01
        cb = v * 1.02
    else:
        raise ValueError(f"Unsupported render_mode {render_mode!r}; expected one of {VALID_RENDER_MODES}")

    out = np.empty((h, w, 4), dtype=np.uint8)
    out[..., 0] = np.clip(np.rint(cr), 0, 255).astype(np.uint8)
    out[..., 1] = np.clip(np.rint(cg), 0, 255).astype(np.uint8)
    out[..., 2] = np.clip(np.rint(cb), 0, 255).astype(np.uint8)
    out[..., 3] = np.where(nodata, 0, 255).astype(np.uint8)

    buf = io.BytesIO()
    Image.fromarray(out, mode="RGBA").save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def render_shaded_mbtiles(
    tile_items: list[tuple[int, int, int, Path]] | dict[str, list[tuple[int, int, int, Path]]],
    output_mbtiles: Path,
    *,
    render_mode: str = "topo_sun",
    sun_azimuth: float = 315.0,
    sun_elevation: float = 35.0,
    exaggeration: float = 2.0,
    mission_name: str = "TerraZIM Mission",
    bounds: tuple[float, float, float, float] | list[float] | None = None,
    min_elev_m: float = 1500.0,
    max_elev_m: float = 2400.0,
) -> Path:
    """Decode lossless Terrain-RGB WebP tiles, render shaded PNG relief, and write an ATAK-ready SQLite3 ``.mbtiles``."""
    if render_mode not in VALID_RENDER_MODES:
        raise ValueError(f"Unsupported render_mode {render_mode!r}; expected one of {VALID_RENDER_MODES}")

    if isinstance(tile_items, dict):
        by_zxy: dict[tuple[int, int, int], Path] = {}
        for item in tile_items.get("terrain-base", []):
            by_zxy[(int(item[0]), int(item[1]), int(item[2]))] = Path(item[3])
        for item in tile_items.get("terrain-lidar", []):
            by_zxy[(int(item[0]), int(item[1]), int(item[2]))] = Path(item[3])
        flat_items = [(z, x, y, p) for (z, x, y), p in sorted(by_zxy.items())]
    else:
        flat_items = sorted((int(z), int(x), int(y), Path(p)) for z, x, y, p in tile_items)

    if not flat_items:
        raise ValueError("Cannot render .mbtiles with zero input tiles.")

    out_path = Path(output_mbtiles)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    zooms = [z for z, _, _, _ in flat_items]
    min_z = min(zooms)
    max_z = max(zooms)
    center_z = int(round((min_z + max_z) / 2))

    if bounds is None:
        all_b = [mercantile.bounds(x, y, z) for z, x, y, _ in flat_items]
        resolved_bounds = (
            min(b.west for b in all_b),
            min(b.south for b in all_b),
            max(b.east for b in all_b),
            max(b.north for b in all_b),
        )
    else:
        resolved_bounds = (float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3]))

    cx = (resolved_bounds[0] + resolved_bounds[2]) / 2.0
    cy = (resolved_bounds[1] + resolved_bounds[3]) / 2.0

    metadata_rows = [
        ("name", mission_name),
        ("type", "baselayer"),
        ("version", "1.0"),
        ("description", f"TerraZIM 1m LiDAR shaded relief ({render_mode})"),
        ("format", "png"),
        ("bounds", ",".join(f"{v:.5f}" for v in resolved_bounds)),
        ("center", f"{cx:.5f},{cy:.5f},{center_z}"),
        ("minzoom", str(min_z)),
        ("maxzoom", str(max_z)),
    ]

    conn = sqlite3.connect(str(out_path))
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("CREATE TABLE metadata (name text, value text)")
        conn.execute(
            "CREATE TABLE tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob)"
        )
        conn.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
        conn.executemany("INSERT INTO metadata (name, value) VALUES (?, ?)", metadata_rows)

        tile_rows: list[tuple[int, int, int, bytes]] = []
        for z, x, y, tile_path in flat_items:
            png_bytes = _render_terrain_rgb_tile_to_png(
                tile_path,
                z,
                y,
                render_mode=render_mode,
                sun_azimuth=sun_azimuth,
                sun_elevation=sun_elevation,
                exaggeration=exaggeration,
                min_elev_m=min_elev_m,
                max_elev_m=max_elev_m,
            )
            tms_y = (1 << z) - 1 - y
            tile_rows.append((z, x, tms_y, sqlite3.Binary(png_bytes)))

        conn.executemany(
            "INSERT INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)",
            tile_rows,
        )
        conn.commit()
    finally:
        conn.close()

    return out_path


def _coords_to_kml_text(coords: Any, default_alt: float = 0.0) -> str:
    parts: list[str] = []
    for c in coords:
        lon = float(c[0])
        lat = float(c[1])
        alt = float(c[2]) if len(c) > 2 else default_alt
        parts.append(f"{lon:.6f},{lat:.6f},{alt:.1f}")
    return " ".join(parts)


def _append_kml_polygon(parent: ET.Element, polygon: Polygon) -> None:
    poly_el = ET.SubElement(parent, "Polygon")
    ET.SubElement(poly_el, "tessellate").text = "1"
    outer = ET.SubElement(poly_el, "outerBoundaryIs")
    outer_ring = ET.SubElement(outer, "LinearRing")
    ET.SubElement(outer_ring, "coordinates").text = _coords_to_kml_text(polygon.exterior.coords)
    for interior in polygon.interiors:
        inner = ET.SubElement(poly_el, "innerBoundaryIs")
        inner_ring = ET.SubElement(inner, "LinearRing")
        ET.SubElement(inner_ring, "coordinates").text = _coords_to_kml_text(interior.coords)


def _append_kml_geometry(parent: ET.Element, geom: BaseGeometry, default_alt: float = 0.0) -> None:
    gtype = geom.geom_type
    if gtype == "Point":
        pt_el = ET.SubElement(parent, "Point")
        ET.SubElement(pt_el, "coordinates").text = _coords_to_kml_text([(geom.x, geom.y)], default_alt)
    elif gtype == "LineString":
        ls_el = ET.SubElement(parent, "LineString")
        ET.SubElement(ls_el, "tessellate").text = "1"
        ET.SubElement(ls_el, "coordinates").text = _coords_to_kml_text(geom.coords, default_alt)
    elif gtype == "Polygon":
        _append_kml_polygon(parent, geom)  # type: ignore[arg-type]
    elif gtype in ("MultiPoint", "MultiLineString", "MultiPolygon", "GeometryCollection"):
        mg = ET.SubElement(parent, "MultiGeometry")
        for sub in geom.geoms:  # type: ignore[attr-defined]
            _append_kml_geometry(mg, sub, default_alt=default_alt)


def build_mission_kml(
    poly: Polygon | MultiPolygon,
    pois_geojson: dict[str, Any] | Path | str | None,
    mission_name: str,
) -> str:
    """Build OGC KML 2.2 containing the mission AOI polygon and enclosed/buffered (0.005 deg) POIs."""
    kml = ET.Element("kml", {"xmlns": "http://www.opengis.net/kml/2.2"})
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = mission_name
    ET.SubElement(doc, "description").text = f"TerraZIM Mission Slice AOI and POIs for {mission_name}"

    aoi_style = ET.SubElement(doc, "Style", {"id": "aoiStyle"})
    aoi_line = ET.SubElement(aoi_style, "LineStyle")
    ET.SubElement(aoi_line, "color").text = "ff00d4ff"
    ET.SubElement(aoi_line, "width").text = "3"
    aoi_poly = ET.SubElement(aoi_style, "PolyStyle")
    ET.SubElement(aoi_poly, "color").text = "3300d4ff"

    poi_style = ET.SubElement(doc, "Style", {"id": "poiStyle"})
    poi_line = ET.SubElement(poi_style, "LineStyle")
    ET.SubElement(poi_line, "color").text = "ff38a8ff"
    ET.SubElement(poi_line, "width").text = "2"

    aoi_pm = ET.SubElement(doc, "Placemark")
    ET.SubElement(aoi_pm, "name").text = f"{mission_name} AOI"
    ET.SubElement(aoi_pm, "description").text = "Mission Area of Interest boundary"
    ET.SubElement(aoi_pm, "styleUrl").text = "#aoiStyle"
    _append_kml_geometry(aoi_pm, poly)

    filtered = filter_pois_for_polygon(poly, pois_geojson, buffer_deg=0.005)
    for idx, feat in enumerate(filtered.get("features") or [], start=1):
        props = feat.get("properties") or {}
        try:
            fgeom = shape(feat["geometry"])
        except Exception:
            continue
        pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(pm, "name").text = str(props.get("name") or f"POI {idx}")
        desc_parts = []
        if props.get("category"):
            desc_parts.append(f"Category: {props['category']}")
        if props.get("elev_m") is not None:
            desc_parts.append(f"Elev: {props['elev_m']} m")
        if props.get("mgrs"):
            desc_parts.append(f"MGRS: {props['mgrs']}")
        if props.get("notes"):
            desc_parts.append(str(props["notes"]))
        ET.SubElement(pm, "description").text = " | ".join(desc_parts)
        ET.SubElement(pm, "styleUrl").text = "#poiStyle"

        if props:
            ext = ET.SubElement(pm, "ExtendedData")
            for k, v in props.items():
                data_el = ET.SubElement(ext, "Data", {"name": str(k)})
                ET.SubElement(data_el, "value").text = "" if v is None else str(v)

        alt = float(props["elev_m"]) if isinstance(props.get("elev_m"), (int, float)) else 0.0
        _append_kml_geometry(pm, fgeom, default_alt=alt)

    ET.indent(kml, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(kml, encoding="unicode") + "\n"


def build_tak_manifest_xml(
    package_uid: str,
    mission_name: str,
    filenames: list[str],
) -> str:
    """Build TAK Data Package ``MANIFEST/manifest.xml`` (``MissionPackageManifest version="2"``)."""
    root = ET.Element("MissionPackageManifest", {"version": "2"})
    cfg = ET.SubElement(root, "Configuration")
    params = [
        ("uid", str(package_uid)),
        ("name", str(mission_name)),
        ("onReceiveImport", "true"),
        ("onReceiveDelete", "false"),
    ]
    for pname, pval in params:
        ET.SubElement(cfg, "Parameter", {"name": pname, "value": pval})

    contents = ET.SubElement(root, "Contents")
    for fname in filenames:
        ET.SubElement(contents, "Content", {"ignore": "false", "zipEntry": str(fname)})

    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def _copy_viewer_assets(src_viewer: Path, dst_viewer: Path) -> None:
    if not (src_viewer / "index.html").exists():
        raise FileNotFoundError(f"Missing index.html in viewer_dir: {src_viewer}")
    dst_viewer.mkdir(parents=True, exist_ok=True)
    for item in src_viewer.iterdir():
        name = item.name
        if name in ("tiles", "data", "map-config.json", "manifest.json"):
            continue
        if item.suffix.lower() in (".pmtiles", ".zim"):
            continue
        dest = dst_viewer / name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True)
        elif item.is_file():
            shutil.copy2(item, dest)


def _stage_selected_tiles(
    selected: dict[str, list[tuple[int, int, int, Path]]],
    tiles_stage_dir: Path,
) -> tuple[Path | None, Path | None]:
    base_root: Path | None = None
    lidar_root: Path | None = None

    if selected["terrain-base"]:
        base_root = tiles_stage_dir / "terrain-base"
        for z, x, y, src_path in selected["terrain-base"]:
            dst = base_root / str(z) / str(x) / f"{y}.webp"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dst)

    if selected["terrain-lidar"]:
        lidar_root = tiles_stage_dir / "terrain-lidar"
        for z, x, y, src_path in selected["terrain-lidar"]:
            dst = lidar_root / str(z) / str(x) / f"{y}.webp"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dst)

    return base_root, lidar_root


def _pack_mission_zim_with_basemap(
    output_zim: Path,
    metadata: ZimMetadata,
    *,
    viewer_staging_dir: Path | None,
    terrain_base_dir: Path | None,
    terrain_lidar_dir: Path | None,
    basemap_dir: Path | None,
    data_dir: Path | None,
    map_config: dict[str, Any],
    data_only: bool,
    workers: int = 2,
) -> dict[str, Any]:
    output_zim = Path(output_zim)
    output_zim.parent.mkdir(parents=True, exist_ok=True)
    if output_zim.exists():
        output_zim.unlink()
    metadata.validate()
    aliaser = TileAliaser()
    seen_paths: set[str] = set()
    pending_redirects: list[tuple[str, str]] = []

    with (
        Creator(output_zim)
        .config_compression(Compression.zstd)
        .config_clustersize(2 * 1024 * 1024)
        .config_nbworkers(max(1, int(workers)))
        .config_indexing(True, metadata.language) as creator
    ):
        creator.set_mainpath("index.html")
        for m_key, m_val in metadata.as_dict().items():
            creator.add_metadata(m_key, m_val)
        creator.add_illustration(metadata.illustration_48x48, 48, 48)

        def _add_file(src_path: Path, zim_rel: str) -> None:
            zim_rel = zim_rel.lstrip("/")
            if zim_rel in seen_paths or src_path.suffix.lower() == ".pmtiles":
                return
            seen_paths.add(zim_rel)
            is_html = src_path.suffix.lower() in (".html", ".htm")
            title = _extract_html_title(src_path, src_path.stem) if is_html else ""
            comp = 1 if should_compress_entry(src_path, src_path.stat().st_size) else 0
            creator.add_item(
                _TerraZimItem(
                    zim_rel,
                    _guess_mimetype(src_path),
                    title,
                    src_path=src_path,
                    hints={Hint.FRONT_ARTICLE: 1 if is_html else 0, Hint.COMPRESS: comp},
                )
            )

        if data_only:
            stub_html = build_data_only_stub_html(
                project=str(map_config.get("project") or "terrazim"),
                title=str(map_config.get("title") or metadata.title),
                region=str(map_config.get("region") or metadata.name),
                bounds=map_config.get("bounds"),
            )
            seen_paths.add("index.html")
            creator.add_item(
                _TerraZimItem(
                    "index.html",
                    "text/html",
                    str(map_config.get("title") or metadata.title),
                    raw_bytes=stub_html.encode("utf-8"),
                    hints={Hint.FRONT_ARTICLE: 1, Hint.COMPRESS: 1},
                )
            )
        elif viewer_staging_dir is not None:
            for fpath in _iter_files(viewer_staging_dir):
                rel = fpath.relative_to(viewer_staging_dir).as_posix()
                if rel == "map-config.json" or fpath.suffix.lower() == ".pmtiles":
                    continue
                _add_file(fpath, rel)

        seen_paths.add("map-config.json")
        creator.add_item(
            _TerraZimItem(
                "map-config.json",
                "application/json",
                "",
                raw_bytes=json.dumps(map_config, indent=2).encode("utf-8"),
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )

        if data_dir is not None and Path(data_dir).exists():
            droot = Path(data_dir)
            for fpath in _iter_files(droot):
                if fpath.suffix.lower() in (".tif", ".tiff", ".pmtiles"):
                    continue
                _add_file(fpath, f"data/{fpath.relative_to(droot).as_posix()}")

        for tdir_root, prefix in (
            (terrain_base_dir, "tiles/terrain-base"),
            (terrain_lidar_dir, "tiles/terrain-lidar"),
            (basemap_dir, "tiles/basemap"),
        ):
            if tdir_root is None or not Path(tdir_root).exists():
                continue
            troot = Path(tdir_root)
            for fpath in sorted(troot.rglob("*.webp")):
                if not fpath.is_file():
                    continue
                zim_path = f"{prefix}/{fpath.relative_to(troot).as_posix()}".lstrip("/")
                if zim_path in seen_paths:
                    continue
                seen_paths.add(zim_path)
                raw = fpath.read_bytes()
                is_alias, canonical = aliaser.register(zim_path, raw, kind="raster")
                if is_alias:
                    pending_redirects.append((zim_path, canonical))
                else:
                    creator.add_item(
                        _TerraZimItem(
                            zim_path,
                            "image/webp",
                            "",
                            raw_bytes=raw,
                            hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 0},
                        )
                    )

        for alias_path, target_path in pending_redirects:
            creator.add_redirection(alias_path, "", target_path, {Hint.FRONT_ARTICLE: 0})

    return {"zim_path": str(output_zim), "size_bytes": output_zim.stat().st_size}


def build_tak_mission_package(
    geojson_or_bbox: Any,
    tiles_dir: Path = PILOT_TILES_DIR,
    output_zip: Path | None = None,
    *,
    mission_name: str = "TerraZIM Mission",
    pois_geojson_path: Path | None = None,
    viewer_dir: Path | None = None,
    render_mode: str = "topo_sun",
    sun_azimuth: float = 315.0,
    sun_elevation: float = 35.0,
    exaggeration: float = 2.0,
    min_zoom: int = 8,
    max_zoom: int = 15,
    include_zim: bool = True,
    include_mbtiles: bool = True,
    include_kml: bool = True,
    bundle_viewer: bool = True,
    layers: list[str] | None = None,
    archives: list[str] | None = None,
    include_alerts: bool = False,
    alerts_fetcher: Callable[[tuple[float, float, float, float]], dict[str, Any]] | None = None,
    workers: int = 2,
    basemap_zim: Path | None = None,
    basemap_idx_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Slice Terrain-RGB tiles to a mission polygon and package ``.zim``, ``.mbtiles``, ``.kml``, and TAK manifest into a ``.zip``."""
    poly = parse_mission_geometry(geojson_or_bbox)
    tdir = Path(tiles_dir)
    selected = select_intersecting_tiles(poly, tdir, min_zoom=min_zoom, max_zoom=max_zoom)
    base_list = selected["terrain-base"]
    lidar_list = selected["terrain-lidar"]
    regional_count = len(base_list) + len(lidar_list)

    norm_layers = _normalize_layer_list(layers)
    wants_basemap = bool(norm_layers and any(l.lower() == "basemap" for l in norm_layers))
    resolved_bm_zim, resolved_bm_idx = _resolve_basemap_zim_and_idx(
        tdir, basemap_zim, basemap_idx_data, norm_layers
    )
    bm_basemap_tiles: list[tuple[int, int, int, int]] = []
    bm_terrain_tiles: list[tuple[int, int, int, int]] = []
    bm_dir_tiles: list[tuple[int, int, int, Path]] = []

    if wants_basemap or regional_count == 0:
        bm_zmax = min(6, max(0, int(max_zoom)))
        if resolved_bm_zim is not None and resolved_bm_idx is not None:
            bm_sel = _select_basemap_tiles_from_idx(poly, resolved_bm_idx, min_zoom=0, max_zoom=bm_zmax)
            bm_basemap_tiles = bm_sel["basemap"]
            existing_base_coords = {(z, x, y) for z, x, y, _ in base_list}
            bm_terrain_tiles = [
                item for item in bm_sel["terrain-base"] if (item[0], item[1], item[2]) not in existing_base_coords
            ]
        if not bm_basemap_tiles and (tdir / "basemap").is_dir():
            bm_dir_tiles = _scan_tier_tiles(tdir / "basemap", poly, zoom_min=0, zoom_max=bm_zmax)

    basemap_count = len(bm_basemap_tiles) + len(bm_dir_tiles)
    terrain_count = len(base_list) + len(lidar_list) + len(bm_terrain_tiles)
    tile_count = terrain_count + basemap_count
    if tile_count == 0:
        raise ValueError("Mission AOI has zero overlap with available terrain tiles.")

    slug = _slugify(mission_name)
    package_uid = str(uuid.uuid4())
    bounds = [round(float(v), 6) for v in poly.bounds]
    bounds_tuple = (float(poly.bounds[0]), float(poly.bounds[1]), float(poly.bounds[2]), float(poly.bounds[3]))

    resolved_pois = _resolve_pois_path(tdir, pois_geojson_path)
    filtered_pois = filter_pois_for_polygon(poly, resolved_pois, buffer_deg=0.005)
    poi_count = len(filtered_pois["features"])

    if output_zip is None:
        out_zip = Path(tempfile.gettempdir()) / f"terrazim_{slug}_mission.zip"
    else:
        out_zip = Path(output_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    zim_bytes = 0
    mbtiles_bytes = 0
    kml_bytes = 0
    alerts_payload: dict[str, Any] | None = None
    if include_alerts:
        if alerts_fetcher is not None:
            alerts_payload = alerts_fetcher(bounds_tuple)
        else:
            alerts_payload = fetch_pre_mission_alerts(bounds_tuple)

    data_only = not bool(bundle_viewer)

    with tempfile.TemporaryDirectory(prefix=f"terrazim_mission_{slug}_") as tmp_raw:
        tmp_dir = Path(tmp_raw)
        package_files: list[tuple[str, Path]] = []
        manifest_entries: list[str] = []

        tiles_stage = tmp_dir / "tiles_stage"
        base_stage, lidar_stage = _stage_selected_tiles(selected, tiles_stage)
        basemap_stage: Path | None = None

        # Extract any basemap & hybrid terrain-base tiles from openmapzim_world_base.zim
        extracted_terrain_items: list[tuple[int, int, int, Path]] = []
        if bm_terrain_tiles and resolved_bm_zim is not None and resolved_bm_idx is not None:
            if base_stage is None:
                base_stage = tiles_stage / "terrain-base"
            for z, x, y, _ in bm_terrain_tiles:
                raw_t = read_tile_by_zim_index(resolved_bm_zim, resolved_bm_idx, "terrain-base", z, x, y)
                if raw_t is None:
                    continue
                dst = base_stage / str(z) / str(x) / f"{y}.webp"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(raw_t)
                extracted_terrain_items.append((z, x, y, dst))

        if bm_basemap_tiles and resolved_bm_zim is not None and resolved_bm_idx is not None:
            basemap_stage = tiles_stage / "basemap"
            for z, x, y, _ in bm_basemap_tiles:
                raw_b = read_tile_by_zim_index(resolved_bm_zim, resolved_bm_idx, "basemap", z, x, y)
                if raw_b is None:
                    continue
                dst = basemap_stage / str(z) / str(x) / f"{y}.webp"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(raw_b)
        elif bm_dir_tiles:
            basemap_stage = tiles_stage / "basemap"
            for z, x, y, src_path in bm_dir_tiles:
                dst = basemap_stage / str(z) / str(x) / f"{y}.webp"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, dst)

        if include_zim:
            stage_viewer = tmp_dir / "viewer_stage"
            stage_viewer.mkdir(parents=True, exist_ok=True)
            if not data_only:
                resolved_viewer = _resolve_viewer_dir(tdir, viewer_dir)
                _copy_viewer_assets(resolved_viewer, stage_viewer)

            stage_data = tmp_dir / "data_stage"
            stage_data.mkdir(parents=True, exist_ok=True)
            poi_file = stage_data / "backcountry_pois.geojson"
            poi_file.write_text(json.dumps(filtered_pois, indent=2), encoding="utf-8")

            centroid = poly.centroid
            zoom_guess = 13.5 if lidar_list else (12.0 if (base_list or extracted_terrain_items) else min(6.0, float(max_zoom)))
            base_cfg = build_map_config(
                region=f"mission-{slug}",
                title=f"TerraZIM {mission_name}",
                bounds=bounds_tuple,
                center=(round(float(centroid.x), 5), round(float(centroid.y), 5)),
                zoom=zoom_guess,
                has_lidar=bool(lidar_list),
                has_compare_30m=False,
                has_bundled_vector=False,
                pmtiles_rel=None,
            )
            merged_cfg = merge_streetzim_layer(
                map_config=base_cfg,
                bundled_poi_paths=[poi_file],
                staging_dir=stage_viewer,
            )
            if basemap_stage is not None:
                merged_cfg.setdefault("sources", {})["basemap"] = "tiles/basemap/{z}/{x}/{y}.webp"
            if data_only:
                merged_cfg["dataOnly"] = True
                merged_cfg["project"] = "terrazim"
            if layers is not None:
                merged_cfg["selectedLayers"] = list(layers)
            if archives is not None:
                merged_cfg["selectedArchives"] = list(archives)

            zim_title = f"TerraZIM {mission_name}"[:30].strip() or "TerraZIM Mission"
            zim_desc = f"Mission terrain slice: {mission_name}"[:80]
            zim_meta = ZimMetadata(
                name=f"terrazim_mission_{slug}"[:64],
                title=zim_title,
                description=zim_desc,
                long_description=(
                    f"Polygon-clipped TerraZIM offline relief archive for {mission_name} "
                    f"({tile_count} tiles, {poi_count} POIs, bounds={bounds})."
                ),
            )

            zim_name = f"mission_{slug}.zim"
            zim_path = tmp_dir / zim_name
            if basemap_stage is not None:
                _pack_mission_zim_with_basemap(
                    zim_path,
                    zim_meta,
                    viewer_staging_dir=None if data_only else stage_viewer,
                    terrain_base_dir=base_stage,
                    terrain_lidar_dir=lidar_stage,
                    basemap_dir=basemap_stage,
                    data_dir=stage_data,
                    map_config=merged_cfg,
                    data_only=data_only,
                    workers=workers,
                )
            else:
                pack_zim_archive(
                    zim_path,
                    zim_meta,
                    viewer_staging_dir=None if data_only else stage_viewer,
                    terrain_base_dir=base_stage,
                    terrain_lidar_dir=lidar_stage,
                    data_dir=stage_data,
                    map_config=merged_cfg,
                    data_only=data_only,
                    workers=workers,
                )
            zim_bytes = zim_path.stat().st_size
            package_files.append((zim_name, zim_path))
            manifest_entries.append(zim_name)

        mbtiles_terrain_input = {
            "terrain-base": list(base_list) + extracted_terrain_items,
            "terrain-lidar": list(lidar_list),
        }
        has_terrain_for_mbtiles = bool(mbtiles_terrain_input["terrain-base"] or mbtiles_terrain_input["terrain-lidar"])
        if include_mbtiles and has_terrain_for_mbtiles:
            mbtiles_name = f"mission_{slug}.mbtiles"
            mbtiles_path = tmp_dir / mbtiles_name
            render_shaded_mbtiles(
                mbtiles_terrain_input,
                mbtiles_path,
                render_mode=render_mode,
                sun_azimuth=sun_azimuth,
                sun_elevation=sun_elevation,
                exaggeration=exaggeration,
                mission_name=mission_name,
                bounds=bounds_tuple,
            )
            mbtiles_bytes = mbtiles_path.stat().st_size
            package_files.append((mbtiles_name, mbtiles_path))
            manifest_entries.append(mbtiles_name)

        if include_kml:
            kml_name = f"mission_{slug}.kml"
            kml_path = tmp_dir / kml_name
            kml_xml = build_mission_kml(poly, filtered_pois, mission_name)
            kml_path.write_text(kml_xml, encoding="utf-8")
            kml_bytes = kml_path.stat().st_size
            package_files.append((kml_name, kml_path))
            manifest_entries.append(kml_name)

        if alerts_payload is not None:
            alerts_rel = "alerts/nifc_forest_alerts.json"
            alerts_path = tmp_dir / "nifc_forest_alerts.json"
            alerts_path.write_text(json.dumps(alerts_payload, indent=2), encoding="utf-8")
            package_files.append((alerts_rel, alerts_path))
            manifest_entries.append(alerts_rel)

        mission_meta: dict[str, Any] = {
            "schema": "terrazim.mission.v1",
            "mission_name": mission_name,
            "slug": slug,
            "package_uid": package_uid,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "bounds": bounds,
            "area_km2": _geodesic_area_km2(poly),
            "tile_count": tile_count,
            "base_tiles": len(base_list) + len(extracted_terrain_items),
            "lidar_tiles": len(lidar_list),
            "basemap_tiles": basemap_count,
            "poi_count": poi_count,
            "render_mode": render_mode,
            "bundle_viewer": bool(bundle_viewer),
            "data_only": data_only,
            "include_alerts": bool(include_alerts),
            "layers": list(layers) if layers is not None else [],
            "archives": list(archives) if archives is not None else [],
            "contents": list(manifest_entries),
        }
        mission_json_path = tmp_dir / "terrazim_mission.json"
        mission_json_path.write_text(json.dumps(mission_meta, indent=2), encoding="utf-8")
        package_files.append(("terrazim_mission.json", mission_json_path))
        manifest_entries.append("terrazim_mission.json")

        manifest_xml = build_tak_manifest_xml(package_uid, mission_name, manifest_entries)
        manifest_path = tmp_dir / "manifest.xml"
        manifest_path.write_text(manifest_xml, encoding="utf-8")
        package_files.append(("MANIFEST/manifest.xml", manifest_path))

        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arcname, src_file in package_files:
                zf.write(src_file, arcname=arcname)

    sha256_hash = hashlib.sha256()
    with open(out_zip, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha256_hash.update(chunk)

    return {
        "zip_path": str(out_zip),
        "sha256": sha256_hash.hexdigest(),
        "size_bytes": out_zip.stat().st_size,
        "tile_count": tile_count,
        "base_tiles": len(base_list) + len(extracted_terrain_items),
        "lidar_tiles": len(lidar_list),
        "basemap_tiles": basemap_count,
        "zim_bytes": zim_bytes,
        "mbtiles_bytes": mbtiles_bytes,
        "kml_bytes": kml_bytes,
        "poi_count": poi_count,
        "bounds": bounds,
        "slug": slug,
        "package_uid": package_uid,
        "bundle_viewer": bool(bundle_viewer),
        "data_only": data_only,
        "include_alerts": bool(include_alerts),
        "layers": list(layers) if layers is not None else [],
        "archives": list(archives) if archives is not None else [],
    }
