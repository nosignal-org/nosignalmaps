"""Deterministic polygon-mask-to-Morton-tile worklist compiler with coastal/land dedup.

Compiles EPSG:4326 vector masks (coastal shoreline/shallow vs urban land/UHD boxes)
into EPSG:3857 Morton-ordered `(z, x, y)` worklists partitioned into resumable geographic
chunks BEFORE issuing any STAC or COG HTTP request.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import mercantile
from pyproj import CRS, Transformer
from shapely.geometry import MultiPolygon, Polygon, box, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shapely_transform, unary_union
from shapely.prepared import prep

NAUTICAL_MILE_M = 1852.0
DEFAULT_COASTAL_INLAND_BUFFER_M = 2000.0
DEFAULT_COASTAL_SEAWARD_BUFFER_M = 1.5 * NAUTICAL_MILE_M  # 2,778 m
DEFAULT_COASTAL_CHUNK_DEG = 0.25
DEFAULT_LAND_CHUNK_DEG = 0.15
DEFAULT_Z18_CHUNK_DEG = 0.05

_EPSG_4326 = CRS.from_epsg(4326)
_EPSG_3857 = CRS.from_epsg(3857)
_TO_3857 = Transformer.from_crs(_EPSG_4326, _EPSG_3857, always_xy=True)


def morton_encode(x: int, y: int) -> int:
    """Interleave bits of non-negative tile coordinates `(x, y)` into a Z-order Morton code."""
    xi = int(x)
    yi = int(y)
    if xi < 0 or yi < 0:
        raise ValueError(f"Morton coordinates must be non-negative, got ({x}, {y})")
    code = 0
    bit = 0
    while xi > 0 or yi > 0:
        code |= ((xi & 1) << (2 * bit)) | ((yi & 1) << (2 * bit + 1))
        xi >>= 1
        yi >>= 1
        bit += 1
    return code


def morton_sort_tiles(tiles: Iterable[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    """Deduplicate and sort `(z, x, y)` tiles deterministically by `(z, morton_encode(x, y))`."""
    unique = {(int(z), int(x), int(y)) for z, x, y in tiles}
    return sorted(unique, key=lambda t: (t[0], morton_encode(t[1], t[2]), t[1], t[2]))


def _clean_geometry(geom: BaseGeometry) -> BaseGeometry:
    if geom.is_empty:
        return geom
    if not geom.is_valid:
        geom = geom.buffer(0)
    return geom


def project_4326_to_3857(geom_4326: BaseGeometry) -> BaseGeometry:
    """Project a Shapely geometry from `EPSG:4326` to Web Mercator `EPSG:3857`."""
    cleaned = _clean_geometry(geom_4326)
    if cleaned.is_empty:
        return cleaned
    return _clean_geometry(shapely_transform(_TO_3857.transform, cleaned))


def buffer_geometry_metric(geom_4326: BaseGeometry, buffer_m: float) -> BaseGeometry:
    """Buffer an `EPSG:4326` geometry in meters using a local AEQD projection."""
    cleaned = _clean_geometry(geom_4326)
    if cleaned.is_empty or buffer_m == 0.0:
        return cleaned
    c = cleaned.centroid
    aeqd = CRS.from_proj4(
        f"+proj=aeqd +lat_0={c.y:.8f} +lon_0={c.x:.8f} +datum=WGS84 +units=m +no_defs"
    )
    to_local = Transformer.from_crs(_EPSG_4326, aeqd, always_xy=True)
    to_wgs = Transformer.from_crs(aeqd, _EPSG_4326, always_xy=True)
    local_geom = shapely_transform(to_local.transform, cleaned)
    buffered = local_geom.buffer(float(buffer_m))
    return _clean_geometry(shapely_transform(to_wgs.transform, buffered))


def build_coastal_mask(
    shoreline_geom_4326: BaseGeometry,
    *,
    shallow_geom_4326: BaseGeometry | None = None,
    inland_buffer_m: float = DEFAULT_COASTAL_INLAND_BUFFER_M,
    seaward_buffer_m: float = DEFAULT_COASTAL_SEAWARD_BUFFER_M,
    water_mask_4326: BaseGeometry | None = None,
) -> BaseGeometry:
    """Build coastal mask: shoreline buffered `+2 km` inland ∪ S-102/shallow or `1.5 NM` seaward.

    When *water_mask_4326* is provided, *seaward_buffer_m* is constrained to water
    while *inland_buffer_m* applies to land; otherwise both radii expand from the
    shoreline symmetrically up to `max(inland_buffer_m, seaward_buffer_m)` and any
    supplied *shallow_geom_4326* (`<= 15 m`) is unioned directly.
    """
    shore = _clean_geometry(shoreline_geom_4326)
    parts: list[BaseGeometry] = []
    if not shore.is_empty:
        if water_mask_4326 is not None and not water_mask_4326.is_empty:
            water = _clean_geometry(water_mask_4326)
            inland_part = buffer_geometry_metric(shore, inland_buffer_m).difference(water)
            seaward_part = buffer_geometry_metric(shore, seaward_buffer_m).intersection(water)
            parts.extend([shore, inland_part, seaward_part])
        else:
            max_buf = max(float(inland_buffer_m), float(seaward_buffer_m))
            parts.append(buffer_geometry_metric(shore, max_buf))
    if shallow_geom_4326 is not None and not shallow_geom_4326.is_empty:
        parts.append(_clean_geometry(shallow_geom_4326))
    if not parts:
        return Polygon()
    return _clean_geometry(unary_union(parts))


def load_mask_geometry(source: Path | str | Mapping[str, Any] | BaseGeometry) -> BaseGeometry:
    """Load an `EPSG:4326` mask from a Shapely geometry, GeoJSON dict/file, or Shapefile."""
    if isinstance(source, BaseGeometry):
        return _clean_geometry(source)
    if isinstance(source, Mapping):
        return _geojson_obj_to_geometry(source)

    path = Path(source)
    suffix = path.suffix.lower()
    if suffix in (".geojson", ".json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        return _geojson_obj_to_geometry(data)
    if suffix == ".shp":
        return _load_shapefile_geometry(path)
    raise ValueError(f"Unsupported mask format {path.suffix!r} for {path}; expected .geojson, .json, or .shp")


def _geojson_obj_to_geometry(obj: Mapping[str, Any]) -> BaseGeometry:
    gtype = str(obj.get("type") or "")
    if gtype == "FeatureCollection":
        geoms = [
            shape(feat["geometry"])
            for feat in (obj.get("features") or [])
            if isinstance(feat, Mapping) and feat.get("geometry")
        ]
        return _clean_geometry(unary_union(geoms)) if geoms else Polygon()
    if gtype == "Feature":
        geom_obj = obj.get("geometry")
        return _clean_geometry(shape(geom_obj)) if geom_obj else Polygon()
    return _clean_geometry(shape(obj))


def _load_shapefile_geometry(path: Path) -> BaseGeometry:
    try:
        import pyogrio  # type: ignore[import-not-found]

        gdf = pyogrio.read_dataframe(path)
        if gdf.crs is not None and CRS.from_user_input(gdf.crs) != _EPSG_4326:
            gdf = gdf.to_crs(epsg=4326)
        geoms = [g for g in gdf.geometry if g is not None and not g.is_empty]
        return _clean_geometry(unary_union(geoms)) if geoms else Polygon()
    except ImportError:
        pass

    try:
        import fiona  # type: ignore[import-not-found]

        geoms: list[BaseGeometry] = []
        with fiona.open(str(path)) as src:
            src_crs = CRS.from_user_input(src.crs_wkt or src.crs) if (src.crs_wkt or src.crs) else _EPSG_4326
            xf = Transformer.from_crs(src_crs, _EPSG_4326, always_xy=True) if src_crs != _EPSG_4326 else None
            for feat in src:
                g_dict = feat.get("geometry")
                if not g_dict:
                    continue
                g = shape(g_dict)
                if xf is not None:
                    g = shapely_transform(xf.transform, g)
                geoms.append(g)
        return _clean_geometry(unary_union(geoms)) if geoms else Polygon()
    except ImportError:
        pass

    try:
        import shapefile  # type: ignore[import-not-found]

        sf = shapefile.Reader(str(path))
        geoms = [shape(s.__geo_interface__) for s in sf.shapes()]
        return _clean_geometry(unary_union(geoms)) if geoms else Polygon()
    except ImportError as exc:
        raise RuntimeError(
            f"Reading Shapefile {path} requires pyogrio, fiona, or pyshp; pass GeoJSON or install a shapefile reader."
        ) from exc


def _tile_center_lonlat(z: int, x: int, y: int) -> tuple[float, float]:
    b = mercantile.bounds(x, y, z)
    return ((b.west + b.east) * 0.5, (b.south + b.north) * 0.5)


def compile_mask_to_tiles(
    geom_4326: BaseGeometry,
    zooms: Sequence[int],
    *,
    zoom_geoms: Mapping[int, BaseGeometry] | None = None,
    clip_bbox: tuple[float, float, float, float] | None = None,
) -> list[tuple[int, int, int]]:
    """Compile `EPSG:4326` polygon mask(s) to Morton-ordered `(z, x, y)` tiles via `EPSG:3857` intersection."""
    clip_poly = box(*clip_bbox) if clip_bbox is not None else None
    all_tiles: set[tuple[int, int, int]] = set()
    zoom_list = sorted({int(z) for z in zooms})

    for z in zoom_list:
        g4326 = _clean_geometry(zoom_geoms[z] if (zoom_geoms and z in zoom_geoms) else geom_4326)
        if clip_poly is not None and not g4326.is_empty:
            g4326 = _clean_geometry(g4326.intersection(clip_poly))
        if g4326.is_empty:
            continue
        sub_geoms = list(g4326.geoms) if isinstance(g4326, MultiPolygon) else [g4326]
        for sub_g in sub_geoms:
            if sub_g.is_empty:
                continue
            sub_3857 = project_4326_to_3857(sub_g)
            if sub_3857.is_empty:
                continue
            prepared = prep(sub_3857)
            w, s, e, n = sub_g.bounds
            w = max(-180.0, w)
            e = min(180.0, e)
            s = max(-85.0511, s)
            n = min(85.0511, n)
            if w >= e or s >= n:
                continue
            for t in mercantile.tiles(w, s, e, n, [z]):
                key = (t.z, t.x, t.y)
                if key in all_tiles:
                    continue
                xb = mercantile.xy_bounds(t)
                if prepared.intersects(box(xb.left, xb.bottom, xb.right, xb.top)):
                    all_tiles.add(key)

    return morton_sort_tiles(all_tiles)


@dataclass(frozen=True)
class TileChunk:
    """Resumable geographic chunk containing Morton-ordered `(z, x, y)` tiles."""

    chunk_id: str
    tier: str
    bbox: tuple[float, float, float, float]
    tiles: tuple[tuple[int, int, int], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "tier": self.tier,
            "bbox": [round(v, 6) for v in self.bbox],
            "tile_count": len(self.tiles),
            "tiles": [[z, x, y] for z, x, y in self.tiles],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TileChunk":
        raw_bbox = data["bbox"]
        return cls(
            chunk_id=str(data["chunk_id"]),
            tier=str(data["tier"]),
            bbox=(float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3])),
            tiles=tuple((int(t[0]), int(t[1]), int(t[2])) for t in (data.get("tiles") or [])),
        )


def _bucket_tiles_to_chunks(
    tiles: Iterable[tuple[int, int, int]],
    step: float,
    tier: str,
    prefix: str,
) -> list[TileChunk]:
    buckets: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
    for z, x, y in morton_sort_tiles(tiles):
        lon, lat = _tile_center_lonlat(z, x, y)
        col = int(math.floor((lon + 180.0) / step))
        row = int(math.floor((lat + 90.0) / step))
        buckets.setdefault((col, row), []).append((z, x, y))

    chunks: list[TileChunk] = []
    for (col, row) in sorted(buckets.keys()):
        west = -180.0 + col * step
        south = -90.0 + row * step
        east = min(180.0, west + step)
        north = min(90.0, south + step)
        chunk_tiles = tuple(morton_sort_tiles(buckets[(col, row)]))
        chunk_id = f"{prefix}_c{col:04d}_r{row:04d}"
        chunks.append(
            TileChunk(
                chunk_id=chunk_id,
                tier=tier,
                bbox=(west, south, east, north),
                tiles=chunk_tiles,
            )
        )
    return chunks


def partition_into_chunks(
    tiles: Iterable[tuple[int, int, int]],
    chunk_deg: float,
    tier: str,
    *,
    z18_chunk_deg: float | None = DEFAULT_Z18_CHUNK_DEG,
) -> list[TileChunk]:
    """Partition Morton-ordered tiles into deterministic grid chunks.

    Separates `z >= 18` tiles into tighter `z18_chunk_deg` (default `0.05°`) sub-chunks
    so `prefetch_chunk_cogs()` never fetches `0.54 m/px` overviews across an entire
    `0.25°` Coastal chunk.
    """
    step = float(chunk_deg)
    if step <= 0:
        raise ValueError(f"chunk_deg must be positive, got {chunk_deg}")

    sorted_tiles = morton_sort_tiles(tiles)
    if z18_chunk_deg is not None and float(z18_chunk_deg) > 0 and float(z18_chunk_deg) < step:
        z18_step = float(z18_chunk_deg)
        main_tiles = [t for t in sorted_tiles if t[0] < 18]
        z18_tiles = [t for t in sorted_tiles if t[0] >= 18]
        chunks = _bucket_tiles_to_chunks(main_tiles, step, tier, tier)
        if z18_tiles:
            chunks.extend(_bucket_tiles_to_chunks(z18_tiles, z18_step, tier, f"{tier}_z18"))
        return chunks

    return _bucket_tiles_to_chunks(sorted_tiles, step, tier, tier)


def _geom_bounds_list(geom: BaseGeometry) -> list[list[float]]:
    if geom.is_empty:
        return []
    if isinstance(geom, MultiPolygon):
        return [[round(v, 6) for v in g.bounds] for g in geom.geoms if not g.is_empty]
    return [[round(v, 6) for v in geom.bounds]]


@dataclass
class TileWorklist:
    """Compiled deterministic tile worklist for one imagery tier."""

    name: str
    tier: str
    dedup_owner: str
    chunk_deg: float
    zooms: list[int]
    tiles: list[tuple[int, int, int]]
    chunks: list[TileChunk]
    coverage_boxes: list[list[float]] = field(default_factory=list)
    uhd_boxes: list[list[float]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        if not self.tiles:
            if self.coverage_boxes:
                return (
                    min(b[0] for b in self.coverage_boxes),
                    min(b[1] for b in self.coverage_boxes),
                    max(b[2] for b in self.coverage_boxes),
                    max(b[3] for b in self.coverage_boxes),
                )
            return (0.0, 0.0, 0.0, 0.0)
        ws, ss, es, ns = [], [], [], []
        for z, x, y in self.tiles:
            b = mercantile.bounds(x, y, z)
            ws.append(b.west)
            ss.append(b.south)
            es.append(b.east)
            ns.append(b.north)
        return (round(min(ws), 6), round(min(ss), 6), round(max(es), 6), round(max(ns), 6))

    def tile_key_set(self) -> set[tuple[int, int, int]]:
        return set(self.tiles)

    def tiles_by_zoom(self) -> dict[int, list[tuple[int, int, int]]]:
        by_z: dict[int, list[tuple[int, int, int]]] = {}
        for t in self.tiles:
            by_z.setdefault(t[0], []).append(t)
        return dict(sorted(by_z.items()))

    def to_dict(self) -> dict[str, Any]:
        counts_by_zoom = {str(z): len(ts) for z, ts in self.tiles_by_zoom().items()}
        return {
            "schema": "terrazim.tile-worklist.v1",
            "name": self.name,
            "tier": self.tier,
            "dedup_owner": self.dedup_owner,
            "chunk_deg": self.chunk_deg,
            "zooms": self.zooms,
            "tile_count": len(self.tiles),
            "chunk_count": len(self.chunks),
            "counts_by_zoom": counts_by_zoom,
            "bounds": list(self.bounds),
            "coverage_boxes": self.coverage_boxes,
            "uhd_boxes": self.uhd_boxes,
            "metadata": self.metadata,
            "chunks": [c.to_dict() for c in self.chunks],
        }

    def save_json(self, path: Path | str) -> Path:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return dest

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TileWorklist":
        chunks = [TileChunk.from_dict(c) for c in (data.get("chunks") or [])]
        tiles = morton_sort_tiles(t for c in chunks for t in c.tiles)
        return cls(
            name=str(data["name"]),
            tier=str(data["tier"]),
            dedup_owner=str(data.get("dedup_owner", "coastal")),
            chunk_deg=float(data["chunk_deg"]),
            zooms=[int(z) for z in (data.get("zooms") or [])],
            tiles=tiles,
            chunks=chunks,
            coverage_boxes=[[float(v) for v in b] for b in (data.get("coverage_boxes") or [])],
            uhd_boxes=[[float(v) for v in b] for b in (data.get("uhd_boxes") or [])],
            metadata=dict(data.get("metadata") or {}),
        )

    @classmethod
    def load_json(cls, path: Path | str) -> "TileWorklist":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def compile_worklist_from_masks(
    name: str,
    tier: str,
    base_geom_4326: BaseGeometry,
    zooms: Sequence[int],
    *,
    chunk_deg: float | None = None,
    z18_chunk_deg: float | None = DEFAULT_Z18_CHUNK_DEG,
    dedup_owner: str = "coastal",
    zoom_geoms: Mapping[int, BaseGeometry] | None = None,
    uhd_boxes: Sequence[Sequence[float]] | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> TileWorklist:
    """Compile a mask geometry (plus optional per-zoom overrides) into a chunked `TileWorklist`."""
    resolved_chunk_deg = float(
        chunk_deg
        if chunk_deg is not None
        else (DEFAULT_COASTAL_CHUNK_DEG if "coastal" in tier else DEFAULT_LAND_CHUNK_DEG)
    )
    zoom_list = sorted({int(z) for z in zooms})
    tiles = compile_mask_to_tiles(base_geom_4326, zoom_list, zoom_geoms=zoom_geoms)
    chunks = partition_into_chunks(tiles, resolved_chunk_deg, tier, z18_chunk_deg=z18_chunk_deg)
    cov_boxes = _geom_bounds_list(base_geom_4326)
    resolved_uhd = [[round(float(v), 6) for v in b] for b in uhd_boxes] if uhd_boxes else cov_boxes
    return TileWorklist(
        name=name,
        tier=tier,
        dedup_owner=dedup_owner,
        chunk_deg=resolved_chunk_deg,
        zooms=zoom_list,
        tiles=tiles,
        chunks=chunks,
        coverage_boxes=cov_boxes,
        uhd_boxes=resolved_uhd,
        metadata=dict(metadata or {}),
    )


def deduplicate_worklists(
    coastal_worklist: TileWorklist,
    land_worklist: TileWorklist,
) -> tuple[TileWorklist, TileWorklist]:
    """Enforce strict disjoint ownership: `T_land[z] = T_land_raw[z] - T_coastal[z]`."""
    coastal_keys = coastal_worklist.tile_key_set()
    raw_land_tiles = land_worklist.tiles
    deduped_land_tiles = morton_sort_tiles(t for t in raw_land_tiles if t not in coastal_keys)
    removed = len(raw_land_tiles) - len(deduped_land_tiles)

    overlap_check = coastal_keys.intersection(deduped_land_tiles)
    if overlap_check:
        raise AssertionError(f"Dedup invariant violated: {len(overlap_check)} overlapping tiles remain")

    deduped_chunks = partition_into_chunks(deduped_land_tiles, land_worklist.chunk_deg, land_worklist.tier)
    deduped_land_meta = dict(land_worklist.metadata)
    deduped_land_meta["dedup_removed_count"] = removed
    deduped_land_meta["raw_tile_count"] = len(raw_land_tiles)
    deduped_land = TileWorklist(
        name=land_worklist.name,
        tier=land_worklist.tier,
        dedup_owner="coastal",
        chunk_deg=land_worklist.chunk_deg,
        zooms=sorted({t[0] for t in deduped_land_tiles}) or list(land_worklist.zooms),
        tiles=deduped_land_tiles,
        chunks=deduped_chunks,
        coverage_boxes=list(land_worklist.coverage_boxes),
        uhd_boxes=list(land_worklist.uhd_boxes),
        metadata=deduped_land_meta,
    )
    return (coastal_worklist, deduped_land)


# Built-in reproducible FL Keys + Miami-Dade seam pilot geometry preset
FL_KEYS_MIAMI_PILOT_PRESET: dict[str, Any] = {
    "id": "fl-keys-miami-pilot",
    "description": (
        "Florida Keys (Key West, Marathon, Upper Keys/Key Largo) + Biscayne Bay shoreline "
        "seam paired with Miami-Dade urban core (z14-z17) and tight z18 harbor boxes for "
        "Key West Bight and Government Cut / PortMiami."
    ),
    "coastal_shoreline_boxes": [
        # Key West shoreline box
        [-81.815, 24.544, -81.750, 24.576],
        # Marathon / Vaca Key
        [-81.125, 24.702, -81.030, 24.736],
        # Upper Keys / Key Largo
        [-80.470, 25.085, -80.355, 25.190],
        # Biscayne Bay & Miami-Dade shoreline seam
        [-80.205, 25.680, -80.125, 25.815],
    ],
    "coastal_shallow_boxes": [
        # Representative S-102 shallow coral/reef shelves (<= 15 m)
        [-81.825, 24.525, -81.735, 24.585],
        [-80.210, 25.675, -80.115, 25.820],
    ],
    "land_urban_boxes": [
        # Miami-Dade urban core overlapping Biscayne shoreline seam (dedup tests seam ownership)
        [-80.310, 25.680, -80.150, 25.820],
    ],
    "harbor_z18_boxes": {
        "key_west_bight": [-81.805, 24.557, -81.797, 24.565],
        "government_cut_portmiami": [-80.162, 25.761, -80.125, 25.779],
    },
    "coastal_zooms": [14, 15, 16, 17],
    "land_zooms": [14, 15, 16, 17],
    "harbor_zoom": 18,
}


def build_fl_keys_miami_pilot_worklists(
    *,
    coastal_zooms: Sequence[int] = (14, 15, 16, 17),
    land_zooms: Sequence[int] = (14, 15, 16, 17),
    harbor_zoom: int = 18,
    coastal_chunk_deg: float = DEFAULT_COASTAL_CHUNK_DEG,
    land_chunk_deg: float = DEFAULT_LAND_CHUNK_DEG,
    inland_buffer_m: float = DEFAULT_COASTAL_INLAND_BUFFER_M,
    seaward_buffer_m: float = DEFAULT_COASTAL_SEAWARD_BUFFER_M,
) -> tuple[TileWorklist, TileWorklist]:
    """Build deterministic coastal & disjoint Miami-Dade land worklists for the FL pilot."""
    shore_geom = unary_union([box(*b) for b in FL_KEYS_MIAMI_PILOT_PRESET["coastal_shoreline_boxes"]])
    shallow_geom = unary_union([box(*b) for b in FL_KEYS_MIAMI_PILOT_PRESET["coastal_shallow_boxes"]])
    coastal_mask = build_coastal_mask(
        shore_geom,
        shallow_geom_4326=shallow_geom,
        inland_buffer_m=inland_buffer_m,
        seaward_buffer_m=seaward_buffer_m,
    )

    harbor_boxes = [list(b) for b in FL_KEYS_MIAMI_PILOT_PRESET["harbor_z18_boxes"].values()]
    harbor_geom = unary_union([box(*b) for b in harbor_boxes])

    all_coastal_zooms = sorted({*(int(z) for z in coastal_zooms), int(harbor_zoom)})
    coastal_zoom_geoms: dict[int, BaseGeometry] = {int(harbor_zoom): harbor_geom}
    coastal_uhd_boxes = [list(b) for b in FL_KEYS_MIAMI_PILOT_PRESET["coastal_shoreline_boxes"]] + harbor_boxes

    coastal_wl = compile_worklist_from_masks(
        name="fl_keys_miami_pilot_coastal",
        tier="coastal-uhd",
        base_geom_4326=coastal_mask,
        zooms=all_coastal_zooms,
        chunk_deg=coastal_chunk_deg,
        dedup_owner="coastal",
        zoom_geoms=coastal_zoom_geoms,
        uhd_boxes=coastal_uhd_boxes,
        metadata={
            "preset": "fl-keys-miami-pilot",
            "inland_buffer_m": inland_buffer_m,
            "seaward_buffer_m": seaward_buffer_m,
            "harbor_z18_boxes": FL_KEYS_MIAMI_PILOT_PRESET["harbor_z18_boxes"],
        },
    )

    land_boxes = [list(b) for b in FL_KEYS_MIAMI_PILOT_PRESET["land_urban_boxes"]]
    land_geom = unary_union([box(*b) for b in land_boxes])
    raw_land_wl = compile_worklist_from_masks(
        name="miami_dade_pilot_land",
        tier="land-uhd",
        base_geom_4326=land_geom,
        zooms=[int(z) for z in land_zooms],
        chunk_deg=land_chunk_deg,
        dedup_owner="coastal",
        uhd_boxes=land_boxes,
        metadata={
            "preset": "fl-keys-miami-pilot",
        },
    )

    return deduplicate_worklists(coastal_wl, raw_land_wl)


def build_imagery_worklists_from_masks(
    coastal_mask_source: Path | str | Mapping[str, Any] | BaseGeometry,
    land_mask_source: Path | str | Mapping[str, Any] | BaseGeometry,
    *,
    coastal_name: str = "coastal_uhd",
    land_name: str = "land_uhd",
    coastal_zooms: Sequence[int] = (14, 15, 16, 17),
    land_zooms: Sequence[int] = (14, 15, 16, 17),
    shallow_mask_source: Path | str | Mapping[str, Any] | BaseGeometry | None = None,
    harbor_boxes: Sequence[Sequence[float]] | None = None,
    harbor_zoom: int = 18,
    inland_buffer_m: float = DEFAULT_COASTAL_INLAND_BUFFER_M,
    seaward_buffer_m: float = DEFAULT_COASTAL_SEAWARD_BUFFER_M,
    coastal_chunk_deg: float = DEFAULT_COASTAL_CHUNK_DEG,
    land_chunk_deg: float = DEFAULT_LAND_CHUNK_DEG,
) -> tuple[TileWorklist, TileWorklist]:
    """Compile arbitrary GeoJSON/Shapefile coastal + land masks into disjoint chunked worklists."""
    shore_geom = load_mask_geometry(coastal_mask_source)
    shallow_geom = load_mask_geometry(shallow_mask_source) if shallow_mask_source is not None else None
    coastal_mask = build_coastal_mask(
        shore_geom,
        shallow_geom_4326=shallow_geom,
        inland_buffer_m=inland_buffer_m,
        seaward_buffer_m=seaward_buffer_m,
    )
    c_zooms = [int(z) for z in coastal_zooms]
    zoom_geoms: dict[int, BaseGeometry] = {}
    if harbor_boxes:
        c_zooms = sorted({*c_zooms, int(harbor_zoom)})
        zoom_geoms[int(harbor_zoom)] = unary_union([box(*b) for b in harbor_boxes])

    coastal_wl = compile_worklist_from_masks(
        name=coastal_name,
        tier="coastal-uhd",
        base_geom_4326=coastal_mask,
        zooms=c_zooms,
        chunk_deg=coastal_chunk_deg,
        dedup_owner="coastal",
        zoom_geoms=zoom_geoms or None,
    )
    land_geom = load_mask_geometry(land_mask_source)
    raw_land_wl = compile_worklist_from_masks(
        name=land_name,
        tier="land-uhd",
        base_geom_4326=land_geom,
        zooms=[int(z) for z in land_zooms],
        chunk_deg=land_chunk_deg,
        dedup_owner="coastal",
    )
    return deduplicate_worklists(coastal_wl, raw_land_wl)
