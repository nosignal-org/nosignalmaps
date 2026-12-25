"""PACE Multi-Location Concentric "Bullseye" Pack Slicer.

Selects and deduplicates Terrain-RGB and optional imagery tiles across 1-4 PACE
locations (Primary, Alternate, Contingency, Emergency) with tiered concentric
rings (1 mi / 5 mi / 25 mi / 100 mi), extracting bytes directly from
`<seed>.zim` + `<seed>.zim.idx` (local or HTTP Range) with `tiles_dir` fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import html
import io
import json
import math
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any, Callable, Sequence
import uuid
import zipfile

from libzim.writer import Compression, Creator, Hint
import mercantile
from PIL import Image
import requests
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import unary_union

from terrazim.config import PILOT_DATA_DIR, PILOT_DIST_DIR, PILOT_TILES_DIR, VIEWER_DIR
from terrazim.mission.slicer import (
    _copy_viewer_assets,
    _estimate_viewer_compressed_bytes,
    _geodesic_area_km2,
    _render_terrain_rgb_tile_to_png,
    _resolve_pois_path,
    _resolve_viewer_dir,
    build_mission_kml,
    build_tak_manifest_xml,
    filter_pois_for_polygon,
    normalize_render_mode,
)
from terrazim.zim.pack import (
    ZimMetadata,
    _TerraZimItem,
    _extract_html_title,
    _guess_mimetype,
    _iter_files,
    should_compress_entry,
)
from terrazim.zim.streetzim_merge import build_map_config, merge_streetzim_layer
from terrazim.zim.tile_alias import TileAliaser
from terrazim.zim.zim_index import read_tile_by_zim_index

PACE_ROLES: tuple[str, ...] = ("primary", "alternate", "contingency", "emergency")
MAX_PACE_LOCATIONS = 4
MILE_TO_METERS = 1609.344
EARTH_RADIUS_M = 6371007.181

USGS_UHD_IMAGERY_URL = (
    "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}"
)


@dataclass(frozen=True)
class BullseyeRing:
    """Concentric ring specification for a PACE location."""

    radius_mi: float
    min_zoom: int
    max_zoom: int
    layers: tuple[str, ...] = ("terrain-base", "terrain-lidar")
    imagery_min_zoom: int | None = None
    imagery_max_zoom: int | None = None
    label: str = ""

    def __post_init__(self) -> None:
        if not math.isfinite(self.radius_mi) or self.radius_mi <= 0:
            raise ValueError(f"Ring radius_mi must be finite and > 0, got {self.radius_mi!r}")
        if self.min_zoom < 0 or self.max_zoom > 22 or self.min_zoom > self.max_zoom:
            raise ValueError(
                f"Invalid ring zoom range {self.min_zoom}..{self.max_zoom} (expected 0 <= min <= max <= 22)"
            )
        if (self.imagery_min_zoom is None) != (self.imagery_max_zoom is None):
            raise ValueError("imagery_min_zoom and imagery_max_zoom must both be set or both None")
        if self.imagery_min_zoom is not None and self.imagery_max_zoom is not None:
            if (
                self.imagery_min_zoom < 0
                or self.imagery_max_zoom > 22
                or self.imagery_min_zoom > self.imagery_max_zoom
            ):
                raise ValueError(
                    f"Invalid imagery zoom range {self.imagery_min_zoom}..{self.imagery_max_zoom}"
                )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "radius_mi": float(self.radius_mi),
            "min_zoom": int(self.min_zoom),
            "max_zoom": int(self.max_zoom),
            "layers": list(self.layers),
        }
        if self.imagery_min_zoom is not None and self.imagery_max_zoom is not None:
            payload["imagery_min_zoom"] = int(self.imagery_min_zoom)
            payload["imagery_max_zoom"] = int(self.imagery_max_zoom)
        if self.label:
            payload["label"] = self.label
        return payload


DEFAULT_BULLSEYE_RINGS: tuple[BullseyeRing, ...] = (
    BullseyeRing(
        radius_mi=1.0,
        min_zoom=15,
        max_zoom=16,
        layers=("terrain-lidar", "imagery"),
        imagery_min_zoom=18,
        imagery_max_zoom=19,
        label="1 mi core (1m LiDAR z15-16, 30cm imagery z18-19)",
    ),
    BullseyeRing(
        radius_mi=5.0,
        min_zoom=14,
        max_zoom=15,
        layers=("terrain-lidar", "imagery"),
        imagery_min_zoom=17,
        imagery_max_zoom=17,
        label="5 mi inner ring (1m LiDAR z14-15, 60cm imagery z17)",
    ),
    BullseyeRing(
        radius_mi=25.0,
        min_zoom=12,
        max_zoom=13,
        layers=("terrain-base", "trails", "hydrography"),
        label="25 mi operational ring (10m terrain z12-13, trails & NHD)",
    ),
    BullseyeRing(
        radius_mi=100.0,
        min_zoom=8,
        max_zoom=11,
        layers=("terrain-base", "streetzim"),
        label="100 mi regional surround (30m terrain z8-11, StreetZIM)",
    ),
)


@dataclass(frozen=True)
class BullseyeLocation:
    """Validated PACE pin location with concentric ring profile."""

    lon: float
    lat: float
    role: str = "primary"
    name: str = ""
    rings: tuple[BullseyeRing, ...] = DEFAULT_BULLSEYE_RINGS

    def __post_init__(self) -> None:
        if isinstance(self.lon, bool) or isinstance(self.lat, bool):
            raise ValueError("Coordinates lon/lat must be numeric, not boolean.")
        if not (math.isfinite(self.lon) and math.isfinite(self.lat)):
            raise ValueError(f"Coordinates must be finite, got lon={self.lon!r}, lat={self.lat!r}")
        if self.lon < -180.0 or self.lon > 180.0 or self.lat < -90.0 or self.lat > 90.0:
            raise ValueError(
                f"Coordinates out of WGS84 bounds [-180..180, -90..90]: lon={self.lon}, lat={self.lat}"
            )
        norm_role = str(self.role or "").strip().lower()
        if norm_role not in PACE_ROLES:
            raise ValueError(f"Invalid PACE role {self.role!r}; expected one of {PACE_ROLES}")
        if not self.rings:
            raise ValueError("BullseyeLocation must define at least one ring.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name or f"{self.role.title()} Site",
            "role": self.role,
            "lon": float(self.lon),
            "lat": float(self.lat),
            "rings": [r.to_dict() for r in self.rings],
        }


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "bullseye"


def _parse_single_ring(raw: Any) -> BullseyeRing:
    if isinstance(raw, BullseyeRing):
        return raw
    if not isinstance(raw, dict):
        raise ValueError(f"Ring specification must be a dict or BullseyeRing, got {type(raw).__name__}")
    radius_mi = raw.get("radius_mi")
    min_zoom = raw.get("min_zoom")
    max_zoom = raw.get("max_zoom")
    if radius_mi is None or min_zoom is None or max_zoom is None:
        raise ValueError("Each ring requires 'radius_mi', 'min_zoom', and 'max_zoom'.")
    if isinstance(radius_mi, bool) or isinstance(min_zoom, bool) or isinstance(max_zoom, bool):
        raise ValueError("Ring numeric fields cannot be booleans.")
    layers_raw = raw.get("layers")
    if layers_raw is None:
        inferred: list[str] = []
        if int(min_zoom) <= 13:
            inferred.append("terrain-base")
        if int(max_zoom) >= 14:
            inferred.append("terrain-lidar")
        layers = tuple(inferred or ["terrain-base", "terrain-lidar"])
    elif isinstance(layers_raw, (list, tuple)):
        layers = tuple(str(x).strip().lower() for x in layers_raw if str(x).strip())
    else:
        raise ValueError("Ring 'layers' must be a list of layer names.")
    img_min = raw.get("imagery_min_zoom")
    img_max = raw.get("imagery_max_zoom")
    return BullseyeRing(
        radius_mi=float(radius_mi),
        min_zoom=int(min_zoom),
        max_zoom=int(max_zoom),
        layers=layers,
        imagery_min_zoom=int(img_min) if img_min is not None else None,
        imagery_max_zoom=int(img_max) if img_max is not None else None,
        label=str(raw.get("label") or ""),
    )


def parse_rings_spec(spec: str | Sequence[BullseyeRing | dict[str, Any]] | None) -> tuple[BullseyeRing, ...]:
    """Parse ``'1:15-16,5:14-15,25:12-13,100:8-11'`` or list of ring dicts into ``BullseyeRing`` tuple."""
    if spec is None:
        return DEFAULT_BULLSEYE_RINGS
    if isinstance(spec, str):
        text = spec.strip()
        if not text:
            return DEFAULT_BULLSEYE_RINGS
        parsed: list[BullseyeRing] = []
        for token in text.split(","):
            item = token.strip()
            if not item:
                continue
            if ":" not in item:
                raise ValueError(f"Invalid ring token {item!r}; expected '<radius_mi>:<min_zoom>-<max_zoom>'")
            rad_s, z_s = item.split(":", 1)
            if "-" in z_s:
                zmin_s, zmax_s = z_s.split("-", 1)
                zmin, zmax = int(zmin_s), int(zmax_s)
            else:
                zmin = zmax = int(z_s)
            rad = float(rad_s)
            layers: list[str] = []
            if zmin <= 13:
                layers.append("terrain-base")
            if zmax >= 14:
                layers.append("terrain-lidar")
            img_min, img_max = None, None
            if rad <= 1.0:
                img_min, img_max = 18, 19
                layers.append("imagery")
            elif rad <= 5.0:
                img_min, img_max = 17, 17
                layers.append("imagery")
            parsed.append(
                BullseyeRing(
                    radius_mi=rad,
                    min_zoom=zmin,
                    max_zoom=zmax,
                    layers=tuple(layers or ["terrain-base", "terrain-lidar"]),
                    imagery_min_zoom=img_min,
                    imagery_max_zoom=img_max,
                )
            )
        if not parsed:
            raise ValueError("Rings specification parsed to zero rings.")
        return tuple(parsed)
    if isinstance(spec, (list, tuple)):
        rings = tuple(_parse_single_ring(r) for r in spec)
        if not rings:
            raise ValueError("Rings list cannot be empty.")
        return rings
    raise ValueError(f"Unsupported rings specification type: {type(spec).__name__}")


def validate_pace_locations(
    locations: Sequence[BullseyeLocation | dict[str, Any]],
    *,
    default_rings: Sequence[BullseyeRing | dict[str, Any]] | str | None = None,
) -> list[BullseyeLocation]:
    """Validate 1-4 PACE locations with WGS84 coordinates, roles, and ring profiles."""
    if not isinstance(locations, (list, tuple)):
        raise ValueError("PACE locations must be a list of 1 to 4 location objects.")
    if len(locations) == 0:
        raise ValueError("At least 1 PACE location is required.")
    if len(locations) > MAX_PACE_LOCATIONS:
        raise ValueError(
            f"At most {MAX_PACE_LOCATIONS} PACE locations {PACE_ROLES} are allowed, got {len(locations)}."
        )

    fallback_rings = parse_rings_spec(default_rings) if default_rings is not None else DEFAULT_BULLSEYE_RINGS
    validated: list[BullseyeLocation] = []
    for idx, item in enumerate(locations):
        if isinstance(item, BullseyeLocation):
            loc = BullseyeLocation(
                lon=item.lon,
                lat=item.lat,
                role=item.role or PACE_ROLES[idx],
                name=item.name or f"{(item.role or PACE_ROLES[idx]).title()} Site",
                rings=item.rings or fallback_rings,
            )
            validated.append(loc)
            continue

        if not isinstance(item, dict):
            raise ValueError(f"PACE location at index {idx} must be an object, got {type(item).__name__}")
        if "lon" not in item or "lat" not in item:
            raise ValueError(f"PACE location at index {idx} requires 'lon' and 'lat'.")
        raw_lon = item["lon"]
        raw_lat = item["lat"]
        if isinstance(raw_lon, bool) or isinstance(raw_lat, bool):
            raise ValueError(f"PACE location at index {idx} has boolean coordinates.")
        try:
            lon = float(raw_lon)
            lat = float(raw_lat)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"PACE location at index {idx} has non-numeric coordinates: {exc}") from exc

        raw_role = item.get("role")
        role = str(raw_role).strip().lower() if raw_role is not None and str(raw_role).strip() else PACE_ROLES[idx]
        name = str(item.get("name") or "").strip() or f"{role.title()} Site"
        rings = parse_rings_spec(item.get("rings")) if item.get("rings") is not None else fallback_rings
        validated.append(BullseyeLocation(lon=lon, lat=lat, role=role, name=name, rings=rings))

    return validated


def geodesic_circle_polygon(
    lon: float,
    lat: float,
    radius_mi: float,
    *,
    num_points: int = 72,
) -> Polygon:
    """Build a WGS84 geodesic circle polygon for ``(lon, lat)`` and ``radius_mi``."""
    if not (math.isfinite(lon) and math.isfinite(lat)):
        raise ValueError("Center coordinates must be finite.")
    if not math.isfinite(radius_mi) or radius_mi <= 0:
        raise ValueError(f"radius_mi must be > 0, got {radius_mi!r}")
    dist_m = float(radius_mi) * MILE_TO_METERS
    delta = dist_m / EARTH_RADIUS_M
    lat1 = math.radians(float(lat))
    lon1 = math.radians(float(lon))

    pts: list[tuple[float, float]] = []
    for i in range(max(16, int(num_points))):
        bearing = (2.0 * math.pi * i) / max(16, int(num_points))
        sin_lat2 = math.sin(lat1) * math.cos(delta) + math.cos(lat1) * math.sin(delta) * math.cos(bearing)
        lat2 = math.asin(max(-1.0, min(1.0, sin_lat2)))
        lon2 = lon1 + math.atan2(
            math.sin(bearing) * math.sin(delta) * math.cos(lat1),
            math.cos(delta) - math.sin(lat1) * math.sin(lat2),
        )
        lat_deg = max(-85.0511, min(85.0511, math.degrees(lat2)))
        lon_deg = math.degrees(lon2)
        # Normalize relative to [-180, 180]
        lon_deg = ((lon_deg + 180.0) % 360.0) - 180.0
        pts.append((lon_deg, lat_deg))
    pts.append(pts[0])
    poly = Polygon(pts)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return poly  # type: ignore[return-value]


def _is_basemap_archive_name(name: str) -> bool:
    low = name.lower()
    return low.startswith("openmapzim_world_base") or low.startswith("openmapzim_basemap")


def _resolve_seed_sources(
    *,
    seed_zim: Path | None,
    idx_path: Path | None,
    idx_data: dict[str, Any] | None,
    range_fetcher: Callable[[int, int], bytes] | None,
    seed_url: str | None,
    downloads_dir: Path | None,
    session: Any | None,
    include_basemap: bool = False,
) -> list[dict[str, Any]]:
    """Build ordered list of `.zim` + `.zim.idx` sources for tile extraction."""
    sources: list[dict[str, Any]] = []

    def _make_url_fetcher(url: str) -> Callable[[int, int], bytes]:
        http = session or requests

        def _fetch(offset: int, length: int) -> bytes:
            end = offset + length - 1
            resp = http.get(url, headers={"Range": f"bytes={offset}-{end}"}, timeout=20)
            status = getattr(resp, "status_code", 200)
            if status >= 400:
                resp.raise_for_status()
            data = resp.content
            if status == 200 and len(data) >= offset + length:
                return data[offset : offset + length]
            return data[:length]

        return _fetch

    if idx_data is not None or idx_path is not None or seed_zim is not None or seed_url is not None:
        loaded_idx = idx_data
        if loaded_idx is None:
            cand_idx = Path(idx_path) if idx_path is not None else (Path(f"{seed_zim}.idx") if seed_zim is not None else None)
            if cand_idx is not None and cand_idx.is_file():
                loaded_idx = json.loads(cand_idx.read_text(encoding="utf-8"))
        if loaded_idx is not None:
            fetcher = range_fetcher
            if fetcher is None and seed_url is not None:
                fetcher = _make_url_fetcher(seed_url)
            sources.append(
                {
                    "seed_zim": Path(seed_zim) if seed_zim is not None else None,
                    "idx_data": loaded_idx,
                    "range_fetcher": fetcher,
                }
            )

    if downloads_dir is not None and Path(downloads_dir).is_dir():
        ddir = Path(downloads_dir)
        for zf in sorted(ddir.glob("*.zim")):
            if zf.name.startswith("personal_tracks") or zf.name.startswith("openmapzim_viewer"):
                continue
            if not include_basemap and _is_basemap_archive_name(zf.name):
                continue
            if seed_zim is not None and zf.resolve() == Path(seed_zim).resolve():
                continue
            ix = Path(f"{zf}.idx")
            if ix.is_file():
                try:
                    ix_data = json.loads(ix.read_text(encoding="utf-8"))
                except Exception:
                    continue
                sources.append(
                    {
                        "seed_zim": zf,
                        "idx_data": ix_data,
                        "range_fetcher": None,
                    }
                )

    return sources


def _ring_target_tiers(
    ring: BullseyeRing,
    *,
    layers_filter: set[str] | None,
    include_imagery_zooms: bool,
) -> list[tuple[str, int, int]]:
    """Return ``[(tier_name, zmin, zmax), ...]`` covered by ``ring``."""
    ring_layers = {x.lower() for x in ring.layers}
    active = ring_layers if layers_filter is None else (ring_layers & layers_filter)
    # If caller specified a custom ring without matching explicit filter, allow terrain when filter permits
    allow_base = ("terrain-base" in active) or ("terrain" in active) or (
        layers_filter is None and ring.min_zoom <= 13 and "terrain-lidar" not in ring_layers
    )
    allow_lidar = ("terrain-lidar" in active) or ("terrain" in active) or (
        layers_filter is None and ring.max_zoom >= 14 and "terrain-base" not in ring_layers
    )
    if layers_filter is not None:
        if "terrain-base" in layers_filter or "terrain" in layers_filter:
            allow_base = allow_base or ring.min_zoom <= 13
        if "terrain-lidar" in layers_filter or "terrain" in layers_filter:
            allow_lidar = allow_lidar or ring.max_zoom >= 14

    targets: list[tuple[str, int, int]] = []
    if allow_base and ring.min_zoom <= 13:
        targets.append(("terrain-base", ring.min_zoom, min(13, ring.max_zoom)))
    if allow_lidar and ring.max_zoom >= 14:
        targets.append(("terrain-lidar", max(14, ring.min_zoom), ring.max_zoom))
    if include_imagery_zooms and ring.imagery_min_zoom is not None and ring.imagery_max_zoom is not None:
        if layers_filter is None or "imagery" in layers_filter:
            targets.append(("imagery", ring.imagery_min_zoom, ring.imagery_max_zoom))
    elif "imagery" in active and ring.imagery_min_zoom is None:
        targets.append(("imagery", ring.min_zoom, ring.max_zoom))
    if "land-tiles" in active or "streetzim" in active:
        targets.append(("land-tiles", ring.min_zoom, min(14, ring.max_zoom)))
    if "basemap" in active or (layers_filter is not None and "basemap" in layers_filter):
        bm_zmin = ring.min_zoom if ring.min_zoom <= 6 else 0
        bm_zmax = min(6, ring.max_zoom)
        if bm_zmin <= bm_zmax:
            targets.append(("basemap", bm_zmin, bm_zmax))
    return targets


def _tiles_intersecting_circle_in_idx(
    circle_poly: Polygon,
    idx_data: dict[str, Any],
    tier: str,
    zmin: int,
    zmax: int,
) -> list[tuple[int, int, int, int]]:
    """Find ``(z, x, y, byte_length)`` in ``idx_data['tiers'][tier]`` intersecting ``circle_poly``."""
    tier_map = (idx_data.get("tiers") or {}).get(tier)
    if not isinstance(tier_map, dict) or not tier_map:
        return []
    minx, miny, maxx, maxy = circle_poly.bounds
    matches: list[tuple[int, int, int, int]] = []

    # Estimate bbox tile count across zmin..zmax; if small, use O(1) dict lookup via mercantile.tiles
    est_bbox_tiles = 0
    for z in range(zmin, zmax + 1):
        try:
            ul = mercantile.tile(minx, maxy, z)
            lr = mercantile.tile(maxx, miny, z)
            est_bbox_tiles += max(1, (lr.x - ul.x + 1) * (lr.y - ul.y + 1))
        except Exception:
            est_bbox_tiles += len(tier_map) + 1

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
                if circle_poly.intersects(box(b.west, b.south, b.east, b.north)):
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
            if circle_poly.intersects(box(b.west, b.south, b.east, b.north)):
                matches.append((z, x, y, length))

    matches.sort()
    return matches


def _tiles_intersecting_circle_in_dir(
    circle_poly: Polygon,
    tiles_dir: Path,
    tier: str,
    zmin: int,
    zmax: int,
) -> list[tuple[int, int, int, Path]]:
    tier_dir = Path(tiles_dir) / tier
    if not tier_dir.is_dir():
        return []
    minx, miny, maxx, maxy = circle_poly.bounds
    ext = ".pbf" if tier == "land-tiles" else ".webp"
    matches: list[tuple[int, int, int, Path]] = []
    for z_dir in tier_dir.iterdir():
        if not z_dir.is_dir():
            continue
        try:
            z = int(z_dir.name)
        except ValueError:
            continue
        if z < zmin or z > zmax:
            continue
        # Quick zoom-level filter via mercantile
        ul = mercantile.tile(minx, maxy, z)
        lr = mercantile.tile(maxx, miny, z)
        x_lo, x_hi = min(ul.x, lr.x), max(ul.x, lr.x)
        y_lo, y_hi = min(ul.y, lr.y), max(ul.y, lr.y)
        for x_dir in z_dir.iterdir():
            if not x_dir.is_dir():
                continue
            try:
                x = int(x_dir.name)
            except ValueError:
                continue
            if x < x_lo or x > x_hi:
                continue
            for tile_path in x_dir.iterdir():
                if not tile_path.is_file() or tile_path.suffix.lower() != ext:
                    continue
                try:
                    y = int(tile_path.stem)
                except ValueError:
                    continue
                if y < y_lo or y > y_hi:
                    continue
                b = mercantile.bounds(x, y, z)
                if circle_poly.intersects(box(b.west, b.south, b.east, b.north)):
                    matches.append((z, x, y, tile_path))
    matches.sort()
    return matches


def select_bullseye_tiles(
    locations: Sequence[BullseyeLocation | dict[str, Any]],
    *,
    seed_zim: Path | None = None,
    idx_path: Path | None = None,
    idx_data: dict[str, Any] | None = None,
    range_fetcher: Callable[[int, int], bytes] | None = None,
    seed_url: str | None = None,
    downloads_dir: Path | None = None,
    tiles_dir: Path = PILOT_TILES_DIR,
    layers: Sequence[str] | None = None,
    include_imagery: bool = False,
) -> dict[str, Any]:
    """Select & deduplicate ``(tier, z, x, y)`` tiles across 1-4 concentric PACE locations.

    Extraction priority:
      1. ``<seed>.zim`` + ``<seed>.zim.idx`` (via ``read_tile_by_zim_index`` or ``range_fetcher``)
      2. ``tiles_dir`` fallback for any tiles missing from ``.zim`` + ``.zim.idx``
    """
    validated = validate_pace_locations(locations)
    layers_filter = {str(l).strip().lower() for l in layers if str(l).strip()} if layers else None
    wants_basemap = layers_filter is not None and "basemap" in layers_filter

    seed_sources = _resolve_seed_sources(
        seed_zim=seed_zim,
        idx_path=idx_path,
        idx_data=idx_data,
        range_fetcher=range_fetcher,
        seed_url=seed_url,
        downloads_dir=downloads_dir,
        session=None,
        include_basemap=wants_basemap,
    )

    # Keyed by (tier, z, x, y) -> descriptor dict
    selected_map: dict[tuple[str, int, int, int], dict[str, Any]] = {}
    raw_hits = 0
    ring_stats: list[dict[str, Any]] = []
    ring_polys: list[Polygon] = []

    def _run_selection(
        active_sources: list[dict[str, Any]],
        *,
        effective_layers_filter: set[str] | None,
        record_polys: bool,
    ) -> None:
        nonlocal raw_hits
        for loc_idx, loc in enumerate(validated):
            for ring_idx, ring in enumerate(loc.rings):
                cpoly = geodesic_circle_polygon(loc.lon, loc.lat, ring.radius_mi)
                if record_polys:
                    ring_polys.append(cpoly)
                targets = _ring_target_tiers(
                    ring,
                    layers_filter=effective_layers_filter,
                    include_imagery_zooms=include_imagery,
                )
                ring_raw = 0
                ring_new = 0
                ring_bytes = 0
                for tier, zmin, zmax in targets:
                    found_in_seed: set[tuple[int, int, int]] = set()
                    # Priority (a): .zim + .zim.idx
                    for src in active_sources:
                        idx_matches = _tiles_intersecting_circle_in_idx(
                            cpoly, src["idx_data"], tier, zmin, zmax
                        )
                        for z, x, y, length in idx_matches:
                            found_in_seed.add((z, x, y))
                            ring_raw += 1
                            key = (tier, z, x, y)
                            if key not in selected_map:
                                selected_map[key] = {
                                    "tier": tier,
                                    "z": z,
                                    "x": x,
                                    "y": y,
                                    "source": "range_fetcher" if src["range_fetcher"] is not None else "zim_idx",
                                    "seed_zim": src["seed_zim"],
                                    "idx_data": src["idx_data"],
                                    "range_fetcher": src["range_fetcher"],
                                    "tile_path": None,
                                    "byte_length": length,
                                }
                                ring_new += 1
                                ring_bytes += length

                    # Priority (b): tiles_dir fallback for any coordinates not resolved from seed
                    if tiles_dir is not None and Path(tiles_dir).exists():
                        dir_matches = _tiles_intersecting_circle_in_dir(
                            cpoly, Path(tiles_dir), tier, zmin, zmax
                        )
                        for z, x, y, tile_path in dir_matches:
                            if (z, x, y) in found_in_seed:
                                continue
                            ring_raw += 1
                            key = (tier, z, x, y)
                            if key not in selected_map:
                                sz = tile_path.stat().st_size
                                selected_map[key] = {
                                    "tier": tier,
                                    "z": z,
                                    "x": x,
                                    "y": y,
                                    "source": "tiles_dir",
                                    "seed_zim": None,
                                    "idx_data": None,
                                    "range_fetcher": None,
                                    "tile_path": tile_path,
                                    "byte_length": sz,
                                }
                                ring_new += 1
                                ring_bytes += sz

                raw_hits += ring_raw
                if record_polys:
                    ring_stats.append(
                        {
                            "location_index": loc_idx,
                            "role": loc.role,
                            "name": loc.name,
                            "ring_index": ring_idx,
                            "radius_mi": float(ring.radius_mi),
                            "min_zoom": int(ring.min_zoom),
                            "max_zoom": int(ring.max_zoom),
                            "raw_tiles": ring_raw,
                            "unique_added_tiles": ring_new,
                            "unique_added_bytes": ring_bytes,
                        }
                    )
                else:
                    # Merge fallback basemap hits into existing ring_stats entry
                    for st in ring_stats:
                        if st["location_index"] == loc_idx and st["ring_index"] == ring_idx:
                            st["raw_tiles"] += ring_raw
                            st["unique_added_tiles"] += ring_new
                            st["unique_added_bytes"] += ring_bytes
                            break

    _run_selection(seed_sources, effective_layers_filter=layers_filter, record_polys=True)

    # Global basemap fallback when regional tiles/ZIMs have zero overlap and layers was not restricted away from basemap
    if not selected_map and layers_filter is None:
        fallback_sources = _resolve_seed_sources(
            seed_zim=seed_zim,
            idx_path=idx_path,
            idx_data=idx_data,
            range_fetcher=range_fetcher,
            seed_url=seed_url,
            downloads_dir=downloads_dir,
            session=None,
            include_basemap=True,
        )
        _run_selection(fallback_sources, effective_layers_filter={"basemap"}, record_polys=False)

    union_geom: Polygon | MultiPolygon = unary_union(ring_polys)  # type: ignore[assignment]
    if not union_geom.is_valid:
        union_geom = union_geom.buffer(0)  # type: ignore[assignment]

    by_tier: dict[str, list[dict[str, Any]]] = {}
    for key in sorted(selected_map.keys()):
        rec = selected_map[key]
        by_tier.setdefault(rec["tier"], []).append(rec)

    dedup_saved = max(0, raw_hits - len(selected_map))
    return {
        "locations": validated,
        "selected": selected_map,
        "by_tier": by_tier,
        "ring_stats": ring_stats,
        "raw_tile_hits": raw_hits,
        "dedup_saved_tiles": dedup_saved,
        "union_geometry": union_geom,
    }


def _extract_tile_bytes(rec: dict[str, Any]) -> bytes:
    src = rec["source"]
    if src == "range_fetcher" and rec["range_fetcher"] is not None:
        entry = (rec["idx_data"].get("tiers") or {}).get(rec["tier"], {}).get(
            f"{rec['z']}/{rec['x']}/{rec['y']}"
        )
        if not isinstance(entry, list) or len(entry) != 2:
            raise KeyError(f"Missing .zim.idx entry for {rec['tier']} {rec['z']}/{rec['x']}/{rec['y']}")
        off, length = int(entry[0]), int(entry[1])
        data = rec["range_fetcher"](off, length)
        if len(data) != length:
            raise IOError(f"Range fetch length mismatch: expected {length}, got {len(data)}")
        return bytes(data)
    if src == "zim_idx" and rec["seed_zim"] is not None and rec["idx_data"] is not None:
        data = read_tile_by_zim_index(
            rec["seed_zim"],
            rec["idx_data"],
            rec["tier"],
            rec["z"],
            rec["x"],
            rec["y"],
        )
        if data is None:
            raise IOError(
                f"Failed to read {rec['tier']} {rec['z']}/{rec['x']}/{rec['y']} from {rec['seed_zim']}"
            )
        return data
    if rec["tile_path"] is not None:
        return Path(rec["tile_path"]).read_bytes()
    raise ValueError(f"Unsupported tile source descriptor: {src!r}")


def _collect_uhd_topup_coords(
    validated: Sequence[BullseyeLocation],
    existing_keys: set[tuple[str, int, int, int]],
) -> list[tuple[int, int, int]]:
    """Collect deduplicated `(z, x, y)` imagery coordinates for 1-5 mi inner rings."""
    coords: set[tuple[int, int, int]] = set()
    for loc in validated:
        for ring in loc.rings:
            if ring.radius_mi > 5.0 and ring.imagery_min_zoom is None:
                continue
            zmin = ring.imagery_min_zoom if ring.imagery_min_zoom is not None else 17
            zmax = ring.imagery_max_zoom if ring.imagery_max_zoom is not None else 18
            cpoly = geodesic_circle_polygon(loc.lon, loc.lat, min(ring.radius_mi, 5.0))
            minx, miny, maxx, maxy = cpoly.bounds
            for z in range(zmin, zmax + 1):
                for t in mercantile.tiles(minx, miny, maxx, maxy, [z]):
                    if ("imagery", t.z, t.x, t.y) in existing_keys:
                        continue
                    b = mercantile.bounds(t.x, t.y, t.z)
                    if cpoly.intersects(box(b.west, b.south, b.east, b.north)):
                        coords.add((t.z, t.x, t.y))
    return sorted(coords)


def _fetch_uhd_topup_tiles(
    coords: Sequence[tuple[int, int, int]],
    *,
    uhd_fetcher: Callable[[int, int, int], bytes | None] | None = None,
    session: Any | None = None,
    url_template: str = USGS_UHD_IMAGERY_URL,
) -> dict[tuple[int, int, int], bytes]:
    """Fetch optional inner-core UHD imagery tiles using mockable ``uhd_fetcher`` or ``session``."""
    fetched: dict[tuple[int, int, int], bytes] = {}
    if not coords:
        return fetched
    http = session if session is not None else requests

    for z, x, y in coords:
        raw: bytes | None = None
        if uhd_fetcher is not None:
            raw = uhd_fetcher(z, x, y)
        else:
            url = url_template.format(z=z, x=x, y=y)
            resp = http.get(url, timeout=15)
            status = getattr(resp, "status_code", 200)
            if status == 404:
                continue
            if status >= 400:
                resp.raise_for_status()
            raw = resp.content
        if not raw:
            continue
        # Ensure WebP payload
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            fetched[(z, x, y)] = raw
        else:
            with Image.open(io.BytesIO(raw)) as img:
                rgb = img.convert("RGB") if img.mode != "RGB" else img
                buf = io.BytesIO()
                rgb.save(buf, format="WEBP", lossless=False, quality=78, method=4)
                fetched[(z, x, y)] = buf.getvalue()
    return fetched


def _render_data_only_stub_html(
    mission_name: str,
    locations: Sequence[BullseyeLocation],
    tile_count: int,
    bounds: Sequence[float],
) -> str:
    """Emit a lightweight (< 4096 B) data-only fallback stub pointing to openmapzim_viewer."""
    safe_name = html.escape(mission_name)
    roles = ", ".join(html.escape(f"{loc.role}: {loc.name}") for loc in locations)
    stub = (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n"
        f"<title>{safe_name}</title>\n"
        "<style>body{font-family:system-ui,sans-serif;background:#111513;color:#f2efe9;"
        "padding:1.5rem;max-width:640px;margin:auto}a{color:#5ec296}</style>\n"
        "</head>\n<body>\n"
        f"<h1>{safe_name}</h1>\n"
        f"<p>Data-only TerraZIM PACE Bullseye archive ({tile_count} tiles, bounds {list(bounds)}).</p>\n"
        f"<p>PACE sites: {roles}</p>\n"
        "<p><a href=\"../openmapzim_viewer/index.html\">Open in OpenMapZIM Field Viewer</a></p>\n"
        "</body>\n</html>\n"
    )
    assert len(stub.encode("utf-8")) < 4096
    return stub


def _estimate_mbtiles_bytes(tile_records: Sequence[dict[str, Any]]) -> int:
    if not tile_records:
        return 0
    total = 16_384  # SQLite metadata + schema + root pages
    for rec in tile_records:
        webp_len = int(rec.get("byte_length") or 0)
        # Shaded RGBA PNG size tracks WebP terrain entropy (~2.25x for real terrain, >= 1,400 B floor)
        est_png = max(1_400, int(webp_len * 2.25))
        total += est_png + 64
    return total


def _estimate_viewer_zim_bytes(viewer_dir: Path, data_only: bool) -> int:
    if data_only:
        return 2_400  # lightweight <4KB HTML stub + map-config.json Zstd-compressed
    # Empirical Zstd ratio on viewer/dist (~1.3-1.43 MB raw) inside libzim is ~0.255x
    if not viewer_dir.exists():
        return 345_000
    raw_text = 0
    raw_bin = 0
    for p in viewer_dir.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(viewer_dir).as_posix()
        if rel.startswith("tiles/") or rel.endswith(".pmtiles") or rel.endswith(".zim"):
            continue
        sz = p.stat().st_size
        if p.suffix.lower() in (".js", ".css", ".html", ".svg", ".json", ".geojson"):
            raw_text += sz
        else:
            raw_bin += sz
    return max(12_000, int(raw_text * 0.255) + raw_bin)


def estimate_bullseye_slice(
    locations: Sequence[BullseyeLocation | dict[str, Any]],
    *,
    seed_zim: Path | None = None,
    idx_path: Path | None = None,
    idx_data: dict[str, Any] | None = None,
    range_fetcher: Callable[[int, int], bytes] | None = None,
    seed_url: str | None = None,
    downloads_dir: Path | None = None,
    tiles_dir: Path = PILOT_TILES_DIR,
    pois_geojson_path: Path | None = None,
    viewer_dir: Path | None = None,
    data_only: bool = False,
    bundle_viewer: bool | None = None,
    include_mbtiles: bool = False,
    include_kml: bool = True,
    uhd_topup: bool = False,
    layers: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Fast dry-run estimate for a 1-4 PACE Bullseye slice (< 10% error vs actual `.zip`)."""
    effective_data_only = (not bundle_viewer) if bundle_viewer is not None else bool(data_only)
    sel = select_bullseye_tiles(
        locations,
        seed_zim=seed_zim,
        idx_path=idx_path,
        idx_data=idx_data,
        range_fetcher=range_fetcher,
        seed_url=seed_url,
        downloads_dir=downloads_dir,
        tiles_dir=tiles_dir,
        layers=layers,
        include_imagery=False,
    )
    validated: list[BullseyeLocation] = sel["locations"]
    selected_map: dict[tuple[str, int, int, int], dict[str, Any]] = sel["selected"]
    by_tier: dict[str, list[dict[str, Any]]] = sel["by_tier"]
    union_geom: Polygon | MultiPolygon = sel["union_geometry"]

    base_list = by_tier.get("terrain-base", [])
    lidar_list = by_tier.get("terrain-lidar", [])
    imagery_list = by_tier.get("imagery", [])
    land_list = by_tier.get("land-tiles", [])
    basemap_list = by_tier.get("basemap", [])
    terrain_records = base_list + lidar_list

    uhd_coords = _collect_uhd_topup_coords(validated, set(selected_map.keys())) if uhd_topup else []
    uhd_tile_count = len(uhd_coords)
    est_uhd_bytes = uhd_tile_count * 24_000

    tile_count = len(selected_map) + uhd_tile_count
    raw_tile_bytes = sum(int(rec["byte_length"]) for rec in selected_map.values()) + est_uhd_bytes

    tdir = Path(tiles_dir)
    resolved_pois = _resolve_pois_path(tdir, pois_geojson_path)
    filtered_pois = filter_pois_for_polygon(union_geom, resolved_pois, buffer_deg=0.005)
    poi_count = len(filtered_pois["features"])

    resolved_viewer = _resolve_viewer_dir(tdir, viewer_dir)
    viewer_zim_bytes = _estimate_viewer_zim_bytes(resolved_viewer, effective_data_only)
    # ZIM container overhead: header + metadata + 48x48 icon + URL/title/cluster tables (~20 KB + ~110 B/entry)
    zim_container_overhead = 20_480 + tile_count * 115 + (poi_count * 64)
    est_zim = viewer_zim_bytes + raw_tile_bytes + zim_container_overhead

    est_mbtiles = _estimate_mbtiles_bytes(terrain_records) if (include_mbtiles and terrain_records) else 0
    est_kml = (1_800 + poi_count * 420) if include_kml else 0
    est_meta = 2_400 + len(validated) * 512

    # WebP/Zstd inside .zim and PNG inside .mbtiles barely compress under Zip DEFLATE (~0.988),
    # while KML/JSON/XML compress to ~0.35.
    est_zip = int(est_zim * 0.992 + est_mbtiles * 0.99 + (est_kml + est_meta) * 0.38) + 1_200
    est_build_seconds = round(
        max(0.3, tile_count * 0.03 + (0.9 if not effective_data_only else 0.25) + (0.8 if include_mbtiles else 0.0)),
        1,
    )

    minx, miny, maxx, maxy = union_geom.bounds
    sources_used = sorted({rec["source"] for rec in selected_map.values()})
    if uhd_topup and uhd_tile_count > 0:
        sources_used.append("uhd_topup")

    return {
        "mode": "bullseye",
        "locations": [loc.to_dict() for loc in validated],
        "rings": [r.to_dict() for r in validated[0].rings],
        "tile_count": tile_count,
        "base_tiles": len(base_list),
        "lidar_tiles": len(lidar_list),
        "imagery_tiles": len(imagery_list) + uhd_tile_count,
        "uhd_tiles": uhd_tile_count,
        "land_tiles": len(land_list),
        "basemap_tiles": len(basemap_list),
        "dedup_saved_tiles": sel["dedup_saved_tiles"],
        "tier_counts": {k: len(v) for k, v in by_tier.items()},
        "ring_breakdown": sel["ring_stats"],
        "poi_count": poi_count,
        "area_km2": _geodesic_area_km2(union_geom),
        "bounds": [round(float(minx), 6), round(float(miny), 6), round(float(maxx), 6), round(float(maxy), 6)],
        "data_only": effective_data_only,
        "bundle_viewer": not effective_data_only,
        "include_mbtiles": bool(include_mbtiles),
        "uhd_topup": bool(uhd_topup),
        "sources_used": sources_used,
        "estimated_zim_bytes": est_zim,
        "estimated_mbtiles_bytes": est_mbtiles,
        "estimated_kml_bytes": est_kml,
        "estimated_zip_bytes": est_zip,
        "estimated_bytes": est_zip,
        "zim_bytes": est_zim,
        "mbtiles_bytes": est_mbtiles,
        "kml_bytes": est_kml,
        "estimated_build_seconds": est_build_seconds,
    }


def _pack_bullseye_zim(
    output_zim: Path,
    metadata: ZimMetadata,
    *,
    viewer_staging_dir: Path,
    data_dir: Path,
    map_config: dict[str, Any],
    tile_blobs: dict[str, bytes],
    workers: int = 2,
) -> dict[str, Any]:
    """Pack Bullseye tiles + viewer (or data-only stub) into openZIM 6.3 archive.

    Enforces:
      - 0 `.pmtiles` entries
      - 0 pre-baked hillshade rasters
      - `FRONT_ARTICLE=True` only on `.html`/`.htm`
      - `Compression.none` on `.webp/.png/.jpg/.woff2`
      - `TileAliaser` content-hash deduplication
    """
    output_zim = Path(output_zim)
    output_zim.parent.mkdir(parents=True, exist_ok=True)
    if output_zim.exists():
        output_zim.unlink()

    metadata.validate()
    aliaser = TileAliaser()
    seen_paths: set[str] = set()
    pending_redirects: list[tuple[str, str]] = []
    stats = {
        "html_front_articles": 0,
        "viewer_assets": 0,
        "data_files": 0,
        "terrain_base_tiles": 0,
        "terrain_lidar_tiles": 0,
        "imagery_tiles": 0,
        "basemap_tiles": 0,
        "vector_tiles": 0,
        "pmtiles_bundled": 0,
        "hillshades_bundled": 0,
    }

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

        def _add_file(src_path: Path, zim_rel: str, category: str) -> None:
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
            if is_html:
                stats["html_front_articles"] += 1
            if category in stats:
                stats[category] += 1

        for fpath in _iter_files(viewer_staging_dir):
            rel = fpath.relative_to(viewer_staging_dir).as_posix()
            _add_file(fpath, rel, "viewer_assets")

        if "map-config.json" not in seen_paths:
            seen_paths.add("map-config.json")
            raw_cfg = json.dumps(map_config, indent=2).encode("utf-8")
            creator.add_item(
                _TerraZimItem(
                    "map-config.json",
                    "application/json",
                    "",
                    raw_bytes=raw_cfg,
                    hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
                )
            )
            stats["viewer_assets"] += 1

        if data_dir.exists():
            for fpath in _iter_files(data_dir):
                if fpath.suffix.lower() in (".tif", ".tiff", ".pmtiles"):
                    continue
                rel = f"data/{fpath.relative_to(data_dir).as_posix()}"
                _add_file(fpath, rel, "data_files")

        for zim_path in sorted(tile_blobs.keys()):
            if zim_path in seen_paths:
                continue
            seen_paths.add(zim_path)
            raw = tile_blobs[zim_path]
            is_vector = zim_path.endswith(".pbf")
            kind = "vector" if is_vector else "raster"
            mimetype = "application/x-protobuf" if is_vector else "image/webp"
            is_alias, canonical = aliaser.register(zim_path, raw, kind=kind)
            if is_alias:
                pending_redirects.append((zim_path, canonical))
            else:
                comp = 1 if should_compress_entry(zim_path, len(raw)) else 0
                creator.add_item(
                    _TerraZimItem(
                        zim_path,
                        mimetype,
                        "",
                        raw_bytes=raw,
                        hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: comp},
                    )
                )
            if zim_path.startswith("tiles/terrain-base/"):
                stats["terrain_base_tiles"] += 1
            elif zim_path.startswith("tiles/terrain-lidar/"):
                stats["terrain_lidar_tiles"] += 1
            elif zim_path.startswith("tiles/imagery/"):
                stats["imagery_tiles"] += 1
            elif zim_path.startswith("tiles/basemap/"):
                stats["basemap_tiles"] += 1
            elif zim_path.startswith("land-tiles/"):
                stats["vector_tiles"] += 1

        for alias_path, target_path in pending_redirects:
            creator.add_redirection(alias_path, "", target_path, {Hint.FRONT_ARTICLE: 0})

    return {
        "zim_path": str(output_zim),
        "size_bytes": output_zim.stat().st_size,
        "counts": stats,
        "tile_alias": aliaser.stats(),
    }


def _render_mbtiles_from_bytes(
    tiles: Sequence[tuple[int, int, int, bytes]],
    output_mbtiles: Path,
    *,
    render_mode: str,
    sun_azimuth: float,
    sun_elevation: float,
    exaggeration: float,
    mission_name: str,
    bounds: tuple[float, float, float, float],
) -> Path:
    with tempfile.TemporaryDirectory(prefix="terrazim_bullseye_mb_") as tmp_raw:
        tmp = Path(tmp_raw)
        staged: list[tuple[int, int, int, Path]] = []
        for z, x, y, blob in tiles:
            p = tmp / str(z) / str(x) / f"{y}.webp"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(blob)
            staged.append((z, x, y, p))

        # Reuse slicer's exact shaded PNG renderer
        out_path = Path(output_mbtiles)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.exists():
            out_path.unlink()

        zooms = [z for z, _, _, _ in staged]
        min_z, max_z = min(zooms), max(zooms)
        center_z = int(round((min_z + max_z) / 2))
        cx = (bounds[0] + bounds[2]) / 2.0
        cy = (bounds[1] + bounds[3]) / 2.0

        conn = sqlite3.connect(str(out_path))
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("CREATE TABLE metadata (name text, value text)")
            conn.execute(
                "CREATE TABLE tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob)"
            )
            conn.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
            conn.executemany(
                "INSERT INTO metadata (name, value) VALUES (?, ?)",
                [
                    ("name", mission_name),
                    ("type", "baselayer"),
                    ("version", "1.0"),
                    ("description", f"TerraZIM PACE Bullseye relief ({render_mode})"),
                    ("format", "png"),
                    ("bounds", ",".join(f"{v:.5f}" for v in bounds)),
                    ("center", f"{cx:.5f},{cy:.5f},{center_z}"),
                    ("minzoom", str(min_z)),
                    ("maxzoom", str(max_z)),
                ],
            )
            rows = []
            for z, x, y, tile_path in staged:
                png_bytes = _render_terrain_rgb_tile_to_png(
                    tile_path,
                    z,
                    y,
                    render_mode=render_mode,
                    sun_azimuth=sun_azimuth,
                    sun_elevation=sun_elevation,
                    exaggeration=exaggeration,
                )
                tms_y = (1 << z) - 1 - y
                rows.append((z, x, tms_y, sqlite3.Binary(png_bytes)))
            conn.executemany(
                "INSERT INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)",
                rows,
            )
            conn.commit()
        finally:
            conn.close()
        return out_path


def build_bullseye_package(
    locations: Sequence[BullseyeLocation | dict[str, Any]],
    output_path: Path | None = None,
    *,
    seed_zim: Path | None = None,
    idx_path: Path | None = None,
    idx_data: dict[str, Any] | None = None,
    range_fetcher: Callable[[int, int], bytes] | None = None,
    seed_url: str | None = None,
    downloads_dir: Path | None = None,
    tiles_dir: Path = PILOT_TILES_DIR,
    pois_geojson_path: Path | None = None,
    viewer_dir: Path | None = None,
    mission_name: str = "TerraZIM PACE Bullseye",
    render_mode: str = "topo_sun",
    sun_azimuth: float = 315.0,
    sun_elevation: float = 35.0,
    exaggeration: float = 2.0,
    data_only: bool = False,
    bundle_viewer: bool | None = None,
    include_mbtiles: bool = False,
    include_kml: bool = True,
    uhd_topup: bool = False,
    uhd_fetcher: Callable[[int, int, int], bytes | None] | None = None,
    session: Any | None = None,
    layers: Sequence[str] | None = None,
    workers: int = 2,
    output_format: str | None = None,
) -> dict[str, Any]:
    """Build a deduplicated 1-4 PACE Bullseye `.zip` Data Package or standalone `.zim`."""
    norm_mode = normalize_render_mode(render_mode)
    effective_data_only = (not bundle_viewer) if bundle_viewer is not None else bool(data_only)

    sel = select_bullseye_tiles(
        locations,
        seed_zim=seed_zim,
        idx_path=idx_path,
        idx_data=idx_data,
        range_fetcher=range_fetcher,
        seed_url=seed_url,
        downloads_dir=downloads_dir,
        tiles_dir=tiles_dir,
        layers=layers,
        include_imagery=False,
    )
    validated: list[BullseyeLocation] = sel["locations"]
    selected_map: dict[tuple[str, int, int, int], dict[str, Any]] = sel["selected"]
    union_geom: Polygon | MultiPolygon = sel["union_geometry"]

    uhd_blobs: dict[tuple[int, int, int], bytes] = {}
    if uhd_topup:
        uhd_coords = _collect_uhd_topup_coords(validated, set(selected_map.keys()))
        uhd_blobs = _fetch_uhd_topup_tiles(uhd_coords, uhd_fetcher=uhd_fetcher, session=session)

    if not selected_map and not uhd_blobs:
        raise ValueError("Bullseye locations have zero overlap with available terrain or imagery tiles.")

    slug = _slugify(mission_name)
    package_uid = str(uuid.uuid4())
    bounds = [round(float(v), 6) for v in union_geom.bounds]
    bounds_tuple = (
        float(union_geom.bounds[0]),
        float(union_geom.bounds[1]),
        float(union_geom.bounds[2]),
        float(union_geom.bounds[3]),
    )

    if output_path is None:
        ext = ".zim" if output_format == "zim" else ".zip"
        out_path = Path(tempfile.gettempdir()) / f"terrazim_{slug}_bullseye{ext}"
    else:
        out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    is_standalone_zim = (output_format == "zim") or (out_path.suffix.lower() == ".zim")

    tdir = Path(tiles_dir)
    resolved_pois = _resolve_pois_path(tdir, pois_geojson_path)
    filtered_pois = filter_pois_for_polygon(union_geom, resolved_pois, buffer_deg=0.005)
    poi_count = len(filtered_pois["features"])

    # Extract all deduplicated tiles once
    tile_blobs_by_zim_path: dict[str, bytes] = {}
    terrain_tiles_for_mbtiles: dict[tuple[int, int, int], bytes] = {}
    base_count = 0
    lidar_count = 0
    imagery_count = 0
    land_count = 0
    basemap_count = 0
    sources_used: set[str] = set()

    for (tier, z, x, y), rec in sorted(selected_map.items()):
        blob = _extract_tile_bytes(rec)
        sources_used.add(rec["source"])
        if tier == "land-tiles":
            zim_rel = f"land-tiles/{z}/{x}/{y}.pbf"
            land_count += 1
        else:
            zim_rel = f"tiles/{tier}/{z}/{x}/{y}.webp"
            if tier == "terrain-base":
                base_count += 1
                terrain_tiles_for_mbtiles[(z, x, y)] = blob
            elif tier == "terrain-lidar":
                lidar_count += 1
                terrain_tiles_for_mbtiles[(z, x, y)] = blob
            elif tier == "imagery":
                imagery_count += 1
            elif tier == "basemap":
                basemap_count += 1
        tile_blobs_by_zim_path[zim_rel] = blob

    for (z, x, y), blob in sorted(uhd_blobs.items()):
        tile_blobs_by_zim_path[f"tiles/imagery/{z}/{x}/{y}.webp"] = blob
        imagery_count += 1
        sources_used.add("uhd_topup")

    total_tile_count = len(tile_blobs_by_zim_path)
    zim_bytes = 0
    mbtiles_bytes = 0
    kml_bytes = 0

    with tempfile.TemporaryDirectory(prefix=f"terrazim_bullseye_{slug}_") as tmp_raw:
        tmp_dir = Path(tmp_raw)
        stage_viewer = tmp_dir / "viewer_stage"
        stage_viewer.mkdir(parents=True, exist_ok=True)
        if effective_data_only:
            stub = _render_data_only_stub_html(mission_name, validated, total_tile_count, bounds)
            (stage_viewer / "index.html").write_text(stub, encoding="utf-8")
        else:
            resolved_viewer = _resolve_viewer_dir(tdir, viewer_dir)
            _copy_viewer_assets(resolved_viewer, stage_viewer)

        stage_data = tmp_dir / "data_stage"
        stage_data.mkdir(parents=True, exist_ok=True)
        poi_file = stage_data / "backcountry_pois.geojson"
        poi_file.write_text(json.dumps(filtered_pois, indent=2), encoding="utf-8")

        primary_loc = validated[0]
        max_lidar_z = max(
            (int(k.split("/")[2]) for k in tile_blobs_by_zim_path if k.startswith("tiles/terrain-lidar/")),
            default=15,
        )
        base_cfg = build_map_config(
            region=f"bullseye-{slug}",
            title=f"TerraZIM {mission_name}",
            bounds=bounds_tuple,
            center=(round(float(primary_loc.lon), 5), round(float(primary_loc.lat), 5)),
            zoom=13.0 if lidar_count else 11.5,
            lidar_max_zoom=max(15, max_lidar_z),
            has_lidar=lidar_count > 0,
            has_compare_30m=False,
            has_bundled_vector=land_count > 0,
            pmtiles_rel=None,
        )
        merged_cfg = merge_streetzim_layer(
            map_config=base_cfg,
            bundled_poi_paths=[poi_file],
            staging_dir=stage_viewer,
        )
        if imagery_count > 0:
            merged_cfg.setdefault("sources", {})["imagery"] = "tiles/imagery/{z}/{x}/{y}.webp"
        if basemap_count > 0:
            merged_cfg.setdefault("sources", {})["basemap"] = "tiles/basemap/{z}/{x}/{y}.webp"
        merged_cfg["dataOnly"] = effective_data_only
        merged_cfg["bullseye"] = {
            "schema": "terrazim.bullseye.v1",
            "locations": [loc.to_dict() for loc in validated],
            "tile_count": total_tile_count,
            "dedup_saved_tiles": sel["dedup_saved_tiles"],
        }
        (stage_viewer / "map-config.json").write_text(json.dumps(merged_cfg, indent=2), encoding="utf-8")

        zim_title = f"TerraZIM {mission_name}"[:30].strip() or "TerraZIM Bullseye"
        zim_desc = f"PACE Bullseye slice: {mission_name}"[:80]
        zim_meta = ZimMetadata(
            name=f"terrazim_bullseye_{slug}"[:64],
            title=zim_title,
            description=zim_desc,
            long_description=(
                f"Multi-location PACE Concentric Bullseye archive for {mission_name} "
                f"({len(validated)} site(s), {total_tile_count} tiles, bounds={bounds})."
            ),
        )

        zim_name = out_path.name if is_standalone_zim else f"mission_{slug}.zim"
        zim_path = out_path if is_standalone_zim else (tmp_dir / zim_name)
        pack_res = _pack_bullseye_zim(
            zim_path,
            zim_meta,
            viewer_staging_dir=stage_viewer,
            data_dir=stage_data,
            map_config=merged_cfg,
            tile_blobs=tile_blobs_by_zim_path,
            workers=workers,
        )
        zim_bytes = int(pack_res["size_bytes"])

        if not is_standalone_zim:
            package_files: list[tuple[str, Path]] = [(zim_name, zim_path)]
            manifest_entries: list[str] = [zim_name]

            if include_mbtiles and terrain_tiles_for_mbtiles:
                mbtiles_name = f"mission_{slug}.mbtiles"
                mbtiles_path = tmp_dir / mbtiles_name
                mb_items = [(z, x, y, blob) for (z, x, y), blob in sorted(terrain_tiles_for_mbtiles.items())]
                _render_mbtiles_from_bytes(
                    mb_items,
                    mbtiles_path,
                    render_mode=norm_mode,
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
                kml_xml = build_mission_kml(union_geom, filtered_pois, mission_name)
                kml_path.write_text(kml_xml, encoding="utf-8")
                kml_bytes = kml_path.stat().st_size
                package_files.append((kml_name, kml_path))
                manifest_entries.append(kml_name)

            mission_meta = {
                "schema": "terrazim.mission.v1",
                "mode": "bullseye",
                "mission_name": mission_name,
                "slug": slug,
                "package_uid": package_uid,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "locations": [loc.to_dict() for loc in validated],
                "rings": [r.to_dict() for r in validated[0].rings],
                "bounds": bounds,
                "area_km2": _geodesic_area_km2(union_geom),
                "tile_count": total_tile_count,
                "base_tiles": base_count,
                "lidar_tiles": lidar_count,
                "imagery_tiles": imagery_count,
                "uhd_tiles": len(uhd_blobs),
                "land_tiles": land_count,
                "basemap_tiles": basemap_count,
                "dedup_saved_tiles": sel["dedup_saved_tiles"],
                "poi_count": poi_count,
                "data_only": effective_data_only,
                "bundle_viewer": not effective_data_only,
                "include_mbtiles": bool(include_mbtiles and terrain_tiles_for_mbtiles),
                "uhd_topup": bool(uhd_topup),
                "render_mode": norm_mode,
                "sources_used": sorted(sources_used),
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

            with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for arcname, src_file in package_files:
                    zf.write(src_file, arcname=arcname)

    sha256_hash = hashlib.sha256()
    with open(out_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha256_hash.update(chunk)

    return {
        "mode": "bullseye",
        "output_path": str(out_path),
        "zip_path": None if is_standalone_zim else str(out_path),
        "zim_path": str(out_path) if is_standalone_zim else None,
        "sha256": sha256_hash.hexdigest(),
        "size_bytes": out_path.stat().st_size,
        "zim_bytes": zim_bytes,
        "mbtiles_bytes": mbtiles_bytes,
        "kml_bytes": kml_bytes,
        "tile_count": total_tile_count,
        "base_tiles": base_count,
        "lidar_tiles": lidar_count,
        "imagery_tiles": imagery_count,
        "uhd_tiles": len(uhd_blobs),
        "land_tiles": land_count,
        "basemap_tiles": basemap_count,
        "dedup_saved_tiles": sel["dedup_saved_tiles"],
        "poi_count": poi_count,
        "bounds": bounds,
        "area_km2": _geodesic_area_km2(union_geom),
        "slug": slug,
        "package_uid": package_uid,
        "locations": [loc.to_dict() for loc in validated],
        "rings": [r.to_dict() for r in validated[0].rings],
        "data_only": effective_data_only,
        "bundle_viewer": not effective_data_only,
        "include_mbtiles": bool(include_mbtiles and terrain_tiles_for_mbtiles),
        "uhd_topup": bool(uhd_topup),
        "sources_used": sorted(sources_used),
        "pmtiles_bundled": int(pack_res["counts"]["pmtiles_bundled"]),
        "hillshades_in_zim": int(pack_res["counts"]["hillshades_bundled"]),
    }
