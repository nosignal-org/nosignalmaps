"""Polygon clipping, tile-halo filtering, and spatial grid shard helpers."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Iterable
import io

import numpy as np
from PIL import Image
import shapely
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from terrazim.regions import REGIONS
from terrazim.tiles.terrain_rgb import decode_terrain_rgb
from terrazim.zim.zim_index import (
    _IMAGERY_TILE_RE,
    _LAND_TILE_RE,
    _S102_MARINE_RE,
    _TERRAIN_MARINE_RE,
    _TILE_RE,
)

DEFAULT_POLYGON_SOURCE = Path("data/boundaries/ne_10m_admin_1_states_provinces.geojson")

# Composite TerraZIM region slugs mapped to ISO 3166-2 member codes
_COMPOSITE_ISO_CODES: dict[str, tuple[str, ...]] = {
    "us-nh-vt-me": ("US-NH", "US-VT", "US-ME"),
    "us-ma-ct-ri": ("US-MA", "US-CT", "US-RI"),
    "us-md-de-dc": ("US-MD", "US-DE", "US-DC"),
    "ca-sk-mb": ("CA-SK", "CA-MB"),
    "ca-atlantic": ("CA-NB", "CA-NS", "CA-PE", "CA-NL"),
    "ca-yt-nt": ("CA-YT", "CA-NT"),
    "us-conus-nw": ("US-WA", "US-OR", "US-ID", "US-MT", "US-WY"),
    "us-conus-sw": ("US-CA", "US-NV", "US-UT", "US-AZ", "US-CO", "US-NM"),
    "us-conus-central": (
        "US-ND",
        "US-SD",
        "US-NE",
        "US-KS",
        "US-OK",
        "US-TX",
        "US-MN",
        "US-IA",
        "US-MO",
        "US-AR",
        "US-LA",
    ),
    "us-conus-ne": (
        "US-WI",
        "US-IL",
        "US-MI",
        "US-IN",
        "US-OH",
        "US-PA",
        "US-NY",
        "US-NJ",
        "US-CT",
        "US-RI",
        "US-MA",
        "US-VT",
        "US-NH",
        "US-ME",
        "US-MD",
        "US-DE",
        "US-DC",
        "US-WV",
    ),
    "us-conus-se": (
        "US-VA",
        "US-KY",
        "US-TN",
        "US-NC",
        "US-SC",
        "US-GA",
        "US-FL",
        "US-AL",
        "US-MS",
    ),
}

# Sub-state TerraZIM region slugs clipped against their parent state/province polygon
_SUBSTATE_PARENT_ISO: dict[str, str] = {
    "us-ak-aleutians": "US-AK",
    "us-ak-interior-west": "US-AK",
    "us-ak-southcentral": "US-AK",
    "us-ak-southeast": "US-AK",
    "us-tx-east": "US-TX",
    "us-tx-west": "US-TX",
    "us-ca-yosemite": "US-CA",
    "us-co-front-range": "US-CO",
    "us-nc-pisgah": "US-NC",
    "us-ut-bryce": "US-UT",
    "us-ut-moab": "US-UT",
    "us-ut-wasatch": "US-UT",
    "us-ut-zion": "US-UT",
    "us-wa-olympic": "US-WA",
    "us-wy-tetons": "US-WY",
}

_US_STATE_FIPS: dict[str, str] = {
    "01": "US-AL", "02": "US-AK", "04": "US-AZ", "05": "US-AR", "06": "US-CA",
    "08": "US-CO", "09": "US-CT", "10": "US-DE", "11": "US-DC", "12": "US-FL",
    "13": "US-GA", "15": "US-HI", "16": "US-ID", "17": "US-IL", "18": "US-IN",
    "19": "US-IA", "20": "US-KS", "21": "US-KY", "22": "US-LA", "23": "US-ME",
    "24": "US-MD", "25": "US-MA", "26": "US-MI", "27": "US-MN", "28": "US-MS",
    "29": "US-MO", "30": "US-MT", "31": "US-NE", "32": "US-NV", "33": "US-NH",
    "34": "US-NJ", "35": "US-NM", "36": "US-NY", "37": "US-NC", "38": "US-ND",
    "39": "US-OH", "40": "US-OK", "41": "US-OR", "42": "US-PA", "44": "US-RI",
    "45": "US-SC", "46": "US-SD", "47": "US-TN", "48": "US-TX", "49": "US-UT",
    "50": "US-VT", "51": "US-VA", "53": "US-WA", "54": "US-WV", "55": "US-WI",
    "56": "US-WY",
}

_MAX_MERCATOR_LAT = 85.0511287798066
_GEOJSON_CACHE: dict[Path, tuple[dict[str, BaseGeometry], dict[str, BaseGeometry]]] = {}


@dataclass(frozen=True)
class PolygonClipConfig:
    """Configuration for polygon-clipping or spatial grid sharding."""

    region_slug: str
    polygon_geojson_path: Path | None = None
    halo_tiles: int = 2
    shard_grid_zoom: int | None = None
    shard_id: str | None = None


def _resolve_polygon_source(polygon_source: Path | None) -> Path:
    if polygon_source is not None:
        resolved = Path(polygon_source)
    else:
        env_path = os.environ.get("TERRAZIM_POLYGON_SOURCE")
        resolved = Path(env_path) if env_path else DEFAULT_POLYGON_SOURCE
    if not resolved.is_file():
        raise FileNotFoundError(
            f"Polygon boundary source not found: {resolved}. "
            "Supply --polygon-source or set TERRAZIM_POLYGON_SOURCE."
        )
    return resolved


def _extract_feature_iso(props: dict[str, Any]) -> str | None:
    iso = props.get("iso_3166_2") or props.get("ISO_3166_2")
    if isinstance(iso, str) and "-" in iso.strip():
        return iso.strip().upper()
    fips = props.get("STATEFP") or props.get("statefp")
    if isinstance(fips, str) and fips.strip() in _US_STATE_FIPS:
        return _US_STATE_FIPS[fips.strip()]
    adm0 = props.get("adm0_a3") or props.get("ADM0_A3") or props.get("iso_a2") or ""
    postal = props.get("postal") or props.get("POSTAL") or props.get("STUSPS") or ""
    if isinstance(postal, str) and len(postal.strip()) == 2:
        a = str(adm0).strip().upper()
        if a in ("USA", "US") or "STUSPS" in props:
            return f"US-{postal.strip().upper()}"
        if a in ("CAN", "CA"):
            return f"CA-{postal.strip().upper()}"
    return None


def _load_polygon_index(source_path: Path) -> tuple[dict[str, BaseGeometry], dict[str, BaseGeometry]]:
    key = source_path.resolve()
    cached = _GEOJSON_CACHE.get(key)
    if cached is not None:
        return cached

    data = json.loads(source_path.read_text(encoding="utf-8"))
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        raise ValueError(f"Expected GeoJSON FeatureCollection in {source_path}")

    slug_geoms: dict[str, list[BaseGeometry]] = defaultdict(list)
    iso_geoms: dict[str, list[BaseGeometry]] = defaultdict(list)

    for feat in features:
        geom_raw = feat.get("geometry")
        if not geom_raw:
            continue
        geom = shapely.make_valid(shape(geom_raw))
        if geom.is_empty:
            continue
        props = feat.get("properties") or {}
        slug_val = props.get("region_slug") or props.get("slug")
        if isinstance(slug_val, str) and slug_val.strip():
            slug_geoms[slug_val.strip().lower()].append(geom)
        iso_val = _extract_feature_iso(props)
        if iso_val:
            iso_geoms[iso_val].append(geom)

    by_slug = {k: shapely.make_valid(unary_union(v)) for k, v in slug_geoms.items()}
    by_iso = {k: shapely.make_valid(unary_union(v)) for k, v in iso_geoms.items()}
    _GEOJSON_CACHE[key] = (by_slug, by_iso)
    return by_slug, by_iso


# Disjoint partition boxes for overlapping sub-state regions (zero dropped territory;
# `halo_tiles` adds seamless 1-2 tile border continuity on top of these disjoint cores).
_AK_SE_BOX: tuple[float, float, float, float] = (-140.6, 54.6, -129.95, 60.5)
_AK_ALEUTIANS_BOX: tuple[float, float, float, float] = (-179.9, 51.2, -156.4, 57.6)
_AK_SOUTHCENTRAL_BOX: tuple[float, float, float, float] = (-156.5, 57.5, -140.5, 64.5)
_TX_EAST_BOX: tuple[float, float, float, float] = (-99.55, 25.84, -93.51, 36.5)

_SUBSTATE_EXCLUSION_BOXES: dict[str, tuple[tuple[float, float, float, float], ...]] = {
    "us-ak-southcentral": (_AK_SE_BOX, _AK_ALEUTIANS_BOX),
    "us-ak-interior-west": (_AK_SOUTHCENTRAL_BOX, _AK_SE_BOX, _AK_ALEUTIANS_BOX),
    "us-tx-west": (_TX_EAST_BOX,),
}

_SUBSTATE_BBOX_OVERRIDES: dict[str, tuple[float, float, float, float]] = {}


def _apply_substate_disjoint_partition(slug: str, parent_geom: BaseGeometry) -> BaseGeometry:
    """Clip a sub-state region to its non-overlapping partition of *parent_geom*."""
    bbox = _SUBSTATE_BBOX_OVERRIDES.get(slug, REGIONS[slug].bbox)
    part = parent_geom.intersection(box(*bbox))
    exclusions = _SUBSTATE_EXCLUSION_BOXES.get(slug, ())
    for ex_bbox in exclusions:
        part = part.difference(box(*ex_bbox))
    return shapely.make_valid(part)


def load_region_polygon(
    region_slug: str,
    *,
    polygon_source: Path | None = None,
) -> BaseGeometry:
    """Load a valid EPSG:4326 Shapely polygon for *region_slug*.

    Supports direct `region_slug`/`slug` properties, ISO 3166-2 admin-1 polygons,
    composite multi-state/province regions (via `unary_union`), and sub-state regions
    (clipped to disjoint partitions of their parent state/province polygon).
    """
    source_path = _resolve_polygon_source(polygon_source)
    by_slug, by_iso = _load_polygon_index(source_path)

    slug = region_slug.strip().lower()
    if slug in by_slug:
        return by_slug[slug]

    if slug in _COMPOSITE_ISO_CODES:
        members: list[BaseGeometry] = []
        missing: list[str] = []
        for code in _COMPOSITE_ISO_CODES[slug]:
            if code in by_iso:
                members.append(by_iso[code])
            else:
                missing.append(code)
        if missing or not members:
            raise KeyError(f"Region '{region_slug}' missing member polygons in {source_path}: {missing}")
        return shapely.make_valid(unary_union(members))

    if slug in _SUBSTATE_PARENT_ISO:
        parent_iso = _SUBSTATE_PARENT_ISO[slug]
        if parent_iso not in by_iso:
            raise KeyError(f"Parent polygon '{parent_iso}' for '{region_slug}' not found in {source_path}")
        if slug not in REGIONS:
            raise KeyError(f"Sub-state region '{region_slug}' missing from REGIONS registry")
        clipped = _apply_substate_disjoint_partition(slug, by_iso[parent_iso])
        if clipped.is_empty:
            raise KeyError(f"Intersection of '{parent_iso}' with bbox for '{region_slug}' is empty")
        return clipped

    # Standard single state/province slug: us-nc -> US-NC, ca-bc -> CA-BC
    parts = slug.split("-")
    if len(parts) == 2 and parts[0] in ("us", "ca", "mx") and len(parts[1]) == 2:
        iso_code = f"{parts[0].upper()}-{parts[1].upper()}"
        if iso_code in by_iso:
            return by_iso[iso_code]

    raise KeyError(f"Polygon for region '{region_slug}' not found in {source_path}")


def _tile_xy_bounds_lonlat(z: int, x_min: int, x_max: int, y_min: int, y_max: int) -> tuple[float, float, float, float]:
    n = float(1 << z)
    west = x_min / n * 360.0 - 180.0
    east = (x_max + 1) / n * 360.0 - 180.0
    north = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * y_min / n))))
    south = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * (y_max + 1) / n))))
    return float(west), float(south), float(east), float(north)


def tile_in_polygon_halo(
    z: int,
    x: int,
    y: int,
    polygon_geom: Any,
    *,
    halo_tiles: int = 2,
) -> bool:
    """Return True if tile `(z, x, y)` or any tile within Chebyshev `halo_tiles` intersects *polygon_geom*."""
    if halo_tiles < 0:
        raise ValueError(f"halo_tiles must be >= 0, got {halo_tiles}")
    if z < 0:
        raise ValueError(f"zoom must be >= 0, got {z}")
    max_idx = (1 << z) - 1
    x_min = max(0, x - halo_tiles)
    x_max = min(max_idx, x + halo_tiles)
    y_min = max(0, y - halo_tiles)
    y_max = min(max_idx, y + halo_tiles)
    west, south, east, north = _tile_xy_bounds_lonlat(z, x_min, x_max, y_min, y_max)
    return bool(shapely.intersects(polygon_geom, box(west, south, east, north)))


def compute_kept_tiles_for_polygon(
    tiles: Iterable[tuple[int, int, int]],
    polygon_geom: Any,
    *,
    halo_tiles: int = 2,
) -> set[tuple[int, int, int]]:
    """Vectorized polygon + Chebyshev tile-halo filter across arbitrary `(z, x, y)` sets."""
    if halo_tiles < 0:
        raise ValueError(f"halo_tiles must be >= 0, got {halo_tiles}")

    by_zoom: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for z, x, y in tiles:
        by_zoom[int(z)].append((int(x), int(y)))

    if not by_zoom:
        return set()

    # Prepare geometry once for fast repeated intersection queries
    shapely.prepare(polygon_geom)
    kept: set[tuple[int, int, int]] = set()
    chunk_size = 65_536

    for z, coords in by_zoom.items():
        if z < 0:
            raise ValueError(f"zoom must be >= 0, got {z}")
        n = float(1 << z)
        max_idx = (1 << z) - 1
        arr = np.asarray(coords, dtype=np.int64)
        xs = arr[:, 0]
        ys = arr[:, 1]

        for start in range(0, len(arr), chunk_size):
            end = min(len(arr), start + chunk_size)
            cx = xs[start:end]
            cy = ys[start:end]

            x_min = np.clip(cx - halo_tiles, 0, max_idx)
            x_max = np.clip(cx + halo_tiles, 0, max_idx)
            y_min = np.clip(cy - halo_tiles, 0, max_idx)
            y_max = np.clip(cy + halo_tiles, 0, max_idx)

            west = x_min / n * 360.0 - 180.0
            east = (x_max + 1) / n * 360.0 - 180.0
            north = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * y_min / n))))
            south = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * (y_max + 1) / n))))

            boxes = shapely.box(west, south, east, north)
            hits = shapely.intersects(polygon_geom, boxes)
            hit_indices = np.flatnonzero(hits)
            for idx in hit_indices.tolist():
                kept.add((z, int(cx[idx]), int(cy[idx])))

    return kept


def tile_to_shard_key(
    z: int,
    x: int,
    y: int,
    *,
    shard_zoom: int = 6,
) -> str:
    """Map a tile `(z, x, y)` to a non-overlapping Option 1B spatial grid shard key."""
    if shard_zoom not in (5, 6):
        raise ValueError(f"shard_zoom must be 5 or 6, got {shard_zoom}")
    if z >= shard_zoom:
        shift = z - shard_zoom
        return f"z{shard_zoom}_{x >> shift}_{y >> shift}"
    return f"global_z{z}"


def compute_residual_overlap_stats(
    pack_tile_sets: dict[str, set[tuple[int, int, int]]],
) -> dict[str, Any]:
    """Compute cross-pack tile duplication statistics across named pack tile sets."""
    names = sorted(pack_tile_sets.keys())
    total_tiles = sum(len(pack_tile_sets[n]) for n in names)
    union_tiles: set[tuple[int, int, int]] = set()
    for n in names:
        union_tiles.update(pack_tile_sets[n])
    unique_tiles = len(union_tiles)
    duplicate_tiles = total_tiles - unique_tiles
    overlap_pct = (duplicate_tiles / total_tiles * 100.0) if total_tiles > 0 else 0.0

    overlapping_pairs = 0
    for i in range(len(names)):
        s1 = pack_tile_sets[names[i]]
        for j in range(i + 1, len(names)):
            s2 = pack_tile_sets[names[j]]
            if not s1.isdisjoint(s2):
                overlapping_pairs += 1

    return {
        "total_tiles": total_tiles,
        "unique_tiles": unique_tiles,
        "duplicate_tiles": duplicate_tiles,
        "overlap_pct": round(overlap_pct, 4),
        "overlapping_pairs": overlapping_pairs,
    }


def _parse_tile_entry_key(path: str) -> tuple[str, int, int, int] | None:
    """Return `(tier, z, x, y)` for recognized tile archive paths, else None."""
    m = _TILE_RE.match(path)
    if m:
        return m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
    mi = _IMAGERY_TILE_RE.match(path)
    if mi:
        return "imagery", int(mi.group(1)), int(mi.group(2)), int(mi.group(3))
    ml = _LAND_TILE_RE.match(path)
    if ml:
        return "land-tiles", int(ml.group(1)), int(ml.group(2)), int(ml.group(3))
    mt = _TERRAIN_MARINE_RE.match(path)
    if mt:
        return "terrain", int(mt.group(1)), int(mt.group(2)), int(mt.group(3))
    ms = _S102_MARINE_RE.match(path)
    if ms:
        return "terrain-s102", int(ms.group(1)), int(ms.group(2)), int(ms.group(3))
    return None


def _read_entry_bytes_follow_redirect(archive: Any, path: str) -> bytes:
    """Read entry content bytes from a libzim Archive, following redirects safely."""
    entry = archive.get_entry_by_path(path)
    hops = 0
    while entry.is_redirect:
        hops += 1
        if hops > 32:
            raise RuntimeError(f"Redirect loop while resolving {path!r}")
        entry = entry.get_redirect_entry()
    return bytes(entry.get_item().content)


def verify_cross_border_seam(
    zim_a: Path,
    zim_b: Path,
    border_geom: Any,
    *,
    layer: str = "terrain",
) -> dict[str, Any]:
    """Verify seam tile presence and decoded pixel/elevation parity along *border_geom*.

    Compares tiles intersecting *border_geom* across all zoom levels shared by *zim_a* and
    *zim_b*. For `layer="terrain"`, compares decoded `decode_terrain_rgb` elevations
    (`max_abs_error_m`). For `layer="landcover"`, compares decoded RGBA Red-channel class
    indices (`mismatched_pixels`). For other layers (e.g., `"imagery"`), compares decoded
    RGB pixels (`mismatched_pixels`).
    """
    from libzim.reader import Archive

    path_a = Path(zim_a)
    path_b = Path(zim_b)
    if not path_a.is_file():
        raise FileNotFoundError(f"ZIM A not found: {path_a}")
    if not path_b.is_file():
        raise FileNotFoundError(f"ZIM B not found: {path_b}")

    arch_a = Archive(str(path_a))
    arch_b = Archive(str(path_b))

    tiles_a: dict[tuple[str, int, int, int], str] = {}
    tiles_b: dict[tuple[str, int, int, int], str] = {}
    for entry in arch_a.iter_by_path():
        key = _parse_tile_entry_key(entry.path)
        if key is not None:
            tiles_a[key] = entry.path
    for entry in arch_b.iter_by_path():
        key = _parse_tile_entry_key(entry.path)
        if key is not None:
            tiles_b[key] = entry.path

    zooms_a = {k[1] for k in tiles_a}
    zooms_b = {k[1] for k in tiles_b}
    shared_zooms = zooms_a & zooms_b

    norm_layer = str(layer or "terrain").strip().lower()
    if not shared_zooms:
        return {
            "ok": False,
            "shared_seam_tiles": 0,
            "missing_in_a": 0,
            "missing_in_b": 0,
            "byte_mismatches": 0,
            "max_abs_error_m": 0.0,
            "mismatched_pixels": 0,
            "layer": norm_layer,
        }

    shapely.prepare(border_geom)
    union_keys = sorted(
        k for k in (set(tiles_a.keys()) | set(tiles_b.keys())) if k[1] in shared_zooms
    )

    shared_seam_tiles = 0
    missing_in_a = 0
    missing_in_b = 0
    byte_mismatches = 0
    max_abs_error_m = 0.0
    mismatched_pixels = 0

    for key in union_keys:
        _tier, z, x, y = key
        west, south, east, north = _tile_xy_bounds_lonlat(z, x, x, y, y)
        if not shapely.intersects(border_geom, box(west, south, east, north)):
            continue

        pa = tiles_a.get(key)
        pb = tiles_b.get(key)
        if pa is None:
            missing_in_a += 1
            continue
        if pb is None:
            missing_in_b += 1
            continue

        shared_seam_tiles += 1
        raw_a = _read_entry_bytes_follow_redirect(arch_a, pa)
        raw_b = _read_entry_bytes_follow_redirect(arch_b, pb)
        if raw_a == raw_b:
            continue

        byte_mismatches += 1
        if norm_layer == "terrain":
            with Image.open(io.BytesIO(raw_a)) as ia, Image.open(io.BytesIO(raw_b)) as ib:
                rgb_a = np.asarray(ia.convert("RGB"), dtype=np.uint8)
                rgb_b = np.asarray(ib.convert("RGB"), dtype=np.uint8)
            if rgb_a.shape != rgb_b.shape:
                mismatched_pixels += int(max(rgb_a.size, rgb_b.size) // 3)
                max_abs_error_m = float("inf")
            else:
                elev_a = decode_terrain_rgb(rgb_a)
                elev_b = decode_terrain_rgb(rgb_b)
                diff = np.abs(elev_a - elev_b)
                max_abs_error_m = max(max_abs_error_m, float(np.max(diff)))
                mismatched_pixels += int(np.count_nonzero(diff > 0.0))
        elif norm_layer == "landcover":
            with Image.open(io.BytesIO(raw_a)) as ia, Image.open(io.BytesIO(raw_b)) as ib:
                ch_a = np.asarray(ia.convert("RGBA"), dtype=np.uint8)[..., 0]
                ch_b = np.asarray(ib.convert("RGBA"), dtype=np.uint8)[..., 0]
            if ch_a.shape != ch_b.shape:
                mismatched_pixels += int(max(ch_a.size, ch_b.size))
            else:
                mismatched_pixels += int(np.count_nonzero(ch_a != ch_b))
        else:
            with Image.open(io.BytesIO(raw_a)) as ia, Image.open(io.BytesIO(raw_b)) as ib:
                rgb_a = np.asarray(ia.convert("RGB"), dtype=np.uint8)
                rgb_b = np.asarray(ib.convert("RGB"), dtype=np.uint8)
            if rgb_a.shape != rgb_b.shape:
                mismatched_pixels += int(max(rgb_a.size, rgb_b.size) // 3)
            else:
                mismatched_pixels += int(np.count_nonzero(np.any(rgb_a != rgb_b, axis=-1)))

    ok = (
        shared_seam_tiles > 0
        and missing_in_a == 0
        and missing_in_b == 0
        and max_abs_error_m == 0.0
        and mismatched_pixels == 0
    )
    return {
        "ok": bool(ok),
        "shared_seam_tiles": shared_seam_tiles,
        "missing_in_a": missing_in_a,
        "missing_in_b": missing_in_b,
        "byte_mismatches": byte_mismatches,
        "max_abs_error_m": (
            float("inf") if max_abs_error_m == float("inf") else round(max_abs_error_m, 6)
        ),
        "mismatched_pixels": mismatched_pixels,
        "layer": norm_layer,
    }
