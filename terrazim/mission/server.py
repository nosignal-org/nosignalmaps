"""Stdlib ThreadingHTTPServer API for TerraZIM polygon-clipped Mission Slicing, TAK Push, and Mesh Proxy."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.server
import ipaddress
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse
import zipfile

from libzim.reader import Archive
import requests

from terrazim.config import PILOT_DIST_DIR, PILOT_TILES_DIR, VIEWER_DIR
from terrazim.fetch import alerts as _alerts_mod
from terrazim.mesh.blake3 import blake3_file
from terrazim.mesh.inventory import (
    _infer_project,
    _read_idx_header_metadata,
    _read_zim_metadata,
    is_private_track_path,
)
from terrazim.mesh.mission_drop import build_mission_manifest
from terrazim.mesh.node import (
    MeshHTTPResponse,
    MeshNodeService,
    send_mesh_cors_headers,
    write_mesh_http_response,
)
from terrazim.mesh.policy import (
    PolicyValidationError,
    is_lan_ip,
    resolve_effective_ip,
)
from terrazim.mission.bullseye import build_bullseye_package, estimate_bullseye_slice
from terrazim.mission.desktop_extensions_api import (
    handle_desktop_ext_get,
    handle_desktop_ext_post,
)
from terrazim.mission.fieldnotes_api import (
    handle_fieldnotes_get,
    handle_fieldnotes_post,
)
from terrazim.mission.garmin_kmz import (
    GARMIN_DEFAULT_DRAW_ORDER,
    GARMIN_DEFAULT_JPEG_QUALITY,
    GARMIN_DEFAULT_TILE_PX,
    GARMIN_KMZ_CONTENT_TYPE,
    estimate_garmin_kmz,
    export_garmin_kmz,
)
from terrazim.mission.slicer import (
    build_tak_mission_package,
    estimate_mission_package,
    normalize_render_mode,
    parse_mission_geometry,
    select_intersecting_tiles,
)
from terrazim.mission.tak_client import TakMartiClient, TakServerConfig
from terrazim.storage.estimator import estimate_layer_store_cart

logger = logging.getLogger(__name__)

MAX_SLICE_TILES = 250
MAX_BULLSEYE_TILES = 25000
MAX_CACHED_SLICES = 25
_MAX_MESH_BODY_BYTES = 5 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RANGE_PATH_RE = re.compile(r"^/api/mesh/blobs/[^/]+/range$")
_SAFE_PREVIEW_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.webp$")
_MISSION_STATIC_DIR = Path(__file__).resolve().parent / "static"


def _normalize_layer_ids(layers_raw: Any) -> list[str] | None:
    if not isinstance(layers_raw, list):
        return None
    out: list[str] = []
    for item in layers_raw:
        if isinstance(item, dict):
            lid = str(item.get("id") or "").strip()
            if lid:
                out.append(lid)
        else:
            lid = str(item or "").strip()
            if lid:
                out.append(lid)
    return out


def _is_layer_store_estimate_request(opts: dict[str, Any]) -> bool:
    if opts.get("area_mode") is not None:
        return True
    if opts.get("pace_pins") is not None or opts.get("pace_rings") is not None:
        return True
    if opts.get("region_id") is not None and opts.get("locations") is None and opts.get("geometry") is None:
        return True
    layers_raw = opts.get("layers")
    if isinstance(layers_raw, list) and any(isinstance(item, dict) for item in layers_raw):
        return True
    return False


def _is_mesh_routed_path(path: str) -> bool:
    return (
        path.startswith("/api/mesh/")
        or path.startswith("/api/leaderboard/")
        or path == "/drop"
        or path.startswith("/drop/")
    )


def _is_truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val == 1
    return str(val or "").strip().lower() in ("1", "true", "yes")


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _extract_bbox(opts: dict[str, Any]) -> list[float] | None:
    raw_bbox = opts.get("bbox")
    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        try:
            return [float(x) for x in raw_bbox]
        except (TypeError, ValueError):
            pass
    for key in ("geometry", "geojson", "aoi", "polygon"):
        raw = opts.get(key)
        if raw is None:
            continue
        try:
            poly = parse_mission_geometry(raw)
            return [float(x) for x in poly.bounds]
        except Exception:
            continue
    locs = opts.get("locations")
    if isinstance(locs, list) and locs:
        lats: list[float] = []
        lons: list[float] = []
        for item in locs:
            if not isinstance(item, dict):
                continue
            try:
                lat = float(item["lat"])
                lon = float(item["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            lats.append(lat)
            lons.append(lon)
        if lats and lons:
            return [min(lons), min(lats), max(lons), max(lats)]
    return None


def _bboxes_intersect(a: list[float], b: list[float]) -> bool:
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _normalize_pace_locations(raw_locs: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw_locs, list) or not raw_locs:
        return None
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_locs[:4]):
        if not isinstance(item, dict):
            continue
        try:
            lat = float(item["lat"])
            lon = float(item["lon"])
            role_idx = int(item.get("role_idx", idx))
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= role_idx <= 3 and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue
        pin: dict[str, Any] = {"role_idx": role_idx, "lat": lat, "lon": lon}
        if isinstance(item.get("rings_km"), list):
            pin["rings_km"] = [float(r) for r in item["rings_km"]]
        normalized.append(pin)
    return normalized or None


@dataclass(frozen=True)
class MissionServerConfig:
    tiles_dir: Path = PILOT_TILES_DIR
    pois_geojson_path: Path | None = None
    viewer_dir: Path | None = None
    regions_root: Path | None = None
    downloads_dir: Path | None = None
    cache_dir: Path | None = None
    max_tiles: int = MAX_SLICE_TILES
    max_bullseye_tiles: int = MAX_BULLSEYE_TILES
    workers: int = 2
    openmapzim_node_url: str | None = None
    mesh_state_dir: Path | None = None
    alerts_fetcher: Callable[[tuple[float, float, float, float]], dict[str, Any]] | None = None


class SlicerMetricsTracker:
    """Thread-safe tracker for Mission Slicer build, cache-hit, and egress metrics."""

    def __init__(self, config: MissionServerConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._slices_built_total = 0
        self._cache_hits_total = 0
        self._slicer_bytes_served = 0

    def record_slice_built(self, num_bytes: int) -> None:
        with self._lock:
            self._slices_built_total += 1
            self._slicer_bytes_served += max(0, int(num_bytes))

    def record_cache_hit(self, num_bytes: int) -> None:
        with self._lock:
            self._cache_hits_total += 1
            self._slicer_bytes_served += max(0, int(num_bytes))

    def snapshot(self) -> dict[str, Any]:
        cached_count = 0
        cached_bytes = 0
        if self._config.cache_dir is not None:
            cdir = Path(self._config.cache_dir)
            if cdir.is_dir():
                for zfile in cdir.glob("*.zip"):
                    if zfile.is_file():
                        try:
                            cached_bytes += int(zfile.stat().st_size)
                            cached_count += 1
                        except OSError:
                            continue

        regions_available = len(_discover_region_contexts(self._config))
        with self._lock:
            return {
                "cached_slices_count": cached_count,
                "cached_slices_bytes": cached_bytes,
                "slices_built_total": self._slices_built_total,
                "cache_hits_total": self._cache_hits_total,
                "slicer_bytes_served": self._slicer_bytes_served,
                "regions_available": regions_available,
            }


def _extract_geometry_payload(body: Any) -> Any:
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        if body.get("type") in ("Polygon", "MultiPolygon", "Feature", "FeatureCollection"):
            return body
        for key in ("geometry", "geojson", "aoi", "polygon", "bbox"):
            if key in body and body[key] is not None:
                return body[key]
    raise ValueError("Request body must include 'geometry', 'geojson', 'aoi', 'polygon', or 'bbox'.")


def _count_webp_files(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for p in path.rglob("*.webp") if p.is_file())


def _discover_region_contexts(config: MissionServerConfig) -> list[tuple[Path, Path | None, Path | None]]:
    contexts: list[tuple[Path, Path | None, Path | None]] = []
    if config.regions_root is not None:
        rroot = Path(config.regions_root)
        if rroot.is_dir():
            for sub in sorted(rroot.iterdir()):
                tdir = sub / "tiles"
                if sub.is_dir() and tdir.is_dir():
                    pois = sub / "data" / "backcountry_pois.geojson"
                    vdir = sub if (sub / "index.html").is_file() else config.viewer_dir
                    contexts.append((tdir, pois if pois.is_file() else config.pois_geojson_path, vdir))
    base_tiles = Path(config.tiles_dir)
    if base_tiles.is_dir() and all(c[0] != base_tiles for c in contexts):
        contexts.insert(0, (base_tiles, config.pois_geojson_path, config.viewer_dir))
    return contexts or [(base_tiles, config.pois_geojson_path, config.viewer_dir)]


def _resolve_tiles_context(
    poly: Any,
    config: MissionServerConfig,
    *,
    min_zoom: int = 8,
    max_zoom: int = 15,
) -> tuple[Path, Path | None, Path | None]:
    contexts = _discover_region_contexts(config)
    if len(contexts) <= 1:
        return contexts[0]
    best_ctx = contexts[0]
    best_count = -1
    for tdir, ppath, vdir in contexts:
        sel = select_intersecting_tiles(poly, tdir, min_zoom=min_zoom, max_zoom=max_zoom)
        cnt = len(sel["terrain-base"]) + len(sel["terrain-lidar"])
        if cnt > best_count:
            best_count = cnt
            best_ctx = (tdir, ppath, vdir)
    return best_ctx


def _catalog_search_dirs(config: MissionServerConfig) -> list[Path]:
    search_dirs: list[Path] = []
    if config.downloads_dir is not None and Path(config.downloads_dir).is_dir():
        search_dirs.append(Path(config.downloads_dir))
    elif config.regions_root is not None and (Path(config.regions_root) / "downloads").is_dir():
        search_dirs.append(Path(config.regions_root) / "downloads")
    elif Path(config.tiles_dir).parent.is_dir():
        search_dirs.append(Path(config.tiles_dir).parent)
    return search_dirs


def _discover_basemap_zim(config: MissionServerConfig) -> Path | None:
    for sdir in _catalog_search_dirs(config):
        for name in (
            "nosignal_basemap_world_hybrid.zim",
            "nosignal_basemap.zim",
            "openmapzim_world_base.zim",
            "openmapzim_basemap.zim",
        ):
            cand = sdir / name
            if cand.is_file() and Path(f"{cand}.idx").is_file():
                return cand
        for pattern in ("nosignal_basemap*.zim", "openmapzim_basemap*.zim"):
            for cand in sorted(sdir.glob(pattern)):
                if cand.is_file() and Path(f"{cand}.idx").is_file():
                    return cand
    return None


def _resolve_archive_by_id(config: MissionServerConfig, archive_id: str) -> Path | None:
    clean_id = (archive_id or "").strip()
    if not clean_id or "/" in clean_id or "\\" in clean_id or ".." in clean_id:
        return None
    if is_private_track_path(clean_id):
        return None
    low_id = clean_id.lower()
    candidates: list[Path] = []
    for sdir in _catalog_search_dirs(config):
        for zpath in sorted(sdir.glob("*.zim")):
            if not zpath.is_file() or is_private_track_path(zpath):
                continue
            candidates.append(zpath)

    # 1. Exact stem match
    for zpath in candidates:
        if zpath.stem == clean_id:
            return zpath
    # 2. Case-insensitive stem match
    for zpath in candidates:
        if zpath.stem.lower() == low_id:
            return zpath
    # 3. ZIM Metadata "Name" match
    for zpath in candidates:
        try:
            arc = Archive(str(zpath))
            raw_name = arc.get_metadata("Name")
            zname = raw_name.decode("utf-8", errors="replace") if isinstance(raw_name, bytes) else str(raw_name)
            if zname.strip() == clean_id or zname.strip().lower() == low_id:
                return zpath
        except Exception:
            continue
    return None


def _vector_tile_path_aliases(rel: str) -> list[str]:
    parts = [p for p in rel.split("/") if p]
    alts: list[str] = []
    if len(parts) == 5 and parts[0] == "tiles" and parts[1] == "streets":
        _, _, z, x, y_raw = parts
        low = y_raw.lower()
        if low.endswith(".pbf"):
            stem = y_raw[:-4]
            alts.extend([f"tiles/{z}/{x}/{y_raw}", f"tiles/{z}/{x}/{stem}.mvt", f"tiles/streets/{z}/{x}/{stem}.mvt"])
        elif low.endswith(".mvt"):
            stem = y_raw[:-4]
            alts.extend([f"tiles/{z}/{x}/{y_raw}", f"tiles/{z}/{x}/{stem}.pbf", f"tiles/streets/{z}/{x}/{stem}.pbf"])
    elif len(parts) == 4 and parts[0] == "tiles" and parts[1].isdigit():
        _, z, x, y_raw = parts
        low = y_raw.lower()
        if low.endswith(".pbf"):
            stem = y_raw[:-4]
            alts.extend([f"tiles/streets/{z}/{x}/{y_raw}", f"tiles/{z}/{x}/{stem}.mvt", f"tiles/streets/{z}/{x}/{stem}.mvt"])
        elif low.endswith(".mvt"):
            stem = y_raw[:-4]
            alts.extend([f"tiles/streets/{z}/{x}/{y_raw}", f"tiles/{z}/{x}/{stem}.pbf", f"tiles/streets/{z}/{x}/{stem}.pbf"])
    return alts


def _is_gzip_vector_tile(entry_path: str, ctype: str, data: bytes) -> bool:
    low_path = (entry_path or "").lower()
    low_ct = (ctype or "").split(";", 1)[0].strip().lower()
    is_vector = (
        low_path.endswith(".pbf")
        or low_path.endswith(".mvt")
        or low_ct in ("application/x-protobuf", "application/vnd.mapbox-vector-tile")
    )
    return is_vector and len(data) >= 2 and data[0] == 0x1F and data[1] == 0x8B


def _read_zim_entry_bytes(zim_path: Path, entry_path: str) -> tuple[str, bytes] | None:
    rel = (entry_path or "").lstrip("/") or "index.html"
    if ".." in rel.split("/"):
        return None
    if is_private_track_path(rel):
        return None
    try:
        arc = Archive(str(zim_path))
        lookup_rel = rel
        if not arc.has_entry_by_path(lookup_rel):
            found_alt = None
            for alt in _vector_tile_path_aliases(rel):
                if arc.has_entry_by_path(alt):
                    found_alt = alt
                    break
            if found_alt is None:
                return None
            lookup_rel = found_alt
        entry = arc.get_entry_by_path(lookup_rel)
        hops = 0
        while entry.is_redirect and hops < 8:
            entry = entry.get_redirect_entry()
            hops += 1
        item = entry.get_item()
        data = bytes(item.content)
        ctype = item.mimetype or mimetypes.guess_type(lookup_rel)[0] or "application/octet-stream"
        return ctype, data
    except Exception:
        return None


def _load_blake3_roots_by_filename(
    config: MissionServerConfig,
    mesh_service: MeshNodeService | None,
) -> dict[str, str]:
    roots: dict[str, str] = {}
    if mesh_service is not None:
        try:
            with mesh_service.policy.lock:
                for fname, meta in mesh_service.inventory._cache.items():
                    b3 = meta.get("blake3_root")
                    if isinstance(b3, str) and len(b3) == 64:
                        roots[str(fname)] = b3
        except Exception:
            pass
    if not roots:
        cand_dirs: list[Path] = []
        if config.mesh_state_dir is not None:
            cand_dirs.append(Path(config.mesh_state_dir))
        if config.cache_dir is not None:
            cand_dirs.append(Path(config.cache_dir) / "mesh-state")
        for sdir in cand_dirs:
            cache_file = sdir / "blake3_cache.json"
            if cache_file.is_file():
                try:
                    raw = json.loads(cache_file.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        for fname, meta in raw.items():
                            if isinstance(meta, dict) and isinstance(meta.get("blake3_root"), str):
                                roots[str(fname)] = str(meta["blake3_root"])
                except Exception:
                    pass
    return roots


_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_ARCHIVE_META_CACHE: dict[tuple[str, int, int, int | None, int | None], dict[str, Any]] = {}
_CATALOG_PAYLOAD_CACHE: dict[tuple[str, ...], tuple[Any, dict[str, Any]]] = {}


def _clear_catalog_cache() -> None:
    """Clear in-process catalog and per-archive metadata caches (used in tests)."""
    with _CATALOG_CACHE_LOCK:
        _CATALOG_ARCHIVE_META_CACHE.clear()
        _CATALOG_PAYLOAD_CACHE.clear()


def _read_archive_catalog_metadata(
    zpath: Path,
    z_size: int,
    z_mtime_ns: int,
    idx_path: Path | None,
    idx_size: int | None,
    idx_mtime_ns: int | None,
) -> dict[str, Any]:
    """Read and cache per-archive catalog metadata using header-only `.zim.idx` and at most one libzim open."""
    cache_key = (str(zpath), z_size, z_mtime_ns, idx_size, idx_mtime_ns)
    with _CATALOG_CACHE_LOCK:
        cached = _CATALOG_ARCHIVE_META_CACHE.get(cache_key)
        if cached is not None:
            return cached

    idx_meta: dict[str, Any] = {}
    if idx_path is not None and idx_size is not None:
        idx_meta = _read_idx_header_metadata(idx_path, idx_bytes=idx_size)

    project = _infer_project(zpath.name)
    data_only: bool | None = idx_meta.get("data_only") if isinstance(idx_meta.get("data_only"), bool) else None
    z_region = idx_meta.get("region")
    z_title = idx_meta.get("title")
    z_bounds = idx_meta.get("bounds")
    addendum_of = idx_meta.get("addendum_of") or idx_meta.get("addendumOf")
    addendum_seq = (
        idx_meta.get("addendum_seq")
        if idx_meta.get("addendum_seq") is not None
        else idx_meta.get("addendumSeq")
    )
    supersedes = idx_meta.get("supersedes")
    layer_kind = idx_meta.get("layer_kind") or idx_meta.get("layerKind")
    uhd_coverage_boxes = (
        idx_meta.get("uhd_coverage_boxes")
        or idx_meta.get("uhdCoverageBoxes")
        or idx_meta.get("coverage_boxes")
    )
    overlays_base_packs = (
        idx_meta.get("overlays_base_packs")
        or idx_meta.get("overlaysBasePacks")
    )
    tier_zooms = idx_meta.get("tier_zooms") or idx_meta.get("tierZooms")
    tiers = idx_meta.get("tiers_list") if isinstance(idx_meta.get("tiers_list"), list) else None
    has_routing: bool | None = (
        idx_meta.get("has_routing")
        if isinstance(idx_meta.get("has_routing"), bool)
        else (idx_meta.get("hasRouting") if isinstance(idx_meta.get("hasRouting"), bool) else None)
    )
    raw_idx_modes = (
        idx_meta.get("routing_modes")
        if idx_meta.get("routing_modes") is not None
        else idx_meta.get("routingModes")
    )
    routing_modes: list[str] | None = (
        [str(m).strip() for m in raw_idx_modes if str(m).strip()]
        if isinstance(raw_idx_modes, list)
        else None
    )
    if routing_modes == []:
        routing_modes = None
    arterial_backbone: bool | None = (
        idx_meta.get("arterial_backbone")
        if isinstance(idx_meta.get("arterial_backbone"), bool)
        else (
            idx_meta.get("arterialBackbone")
            if isinstance(idx_meta.get("arterialBackbone"), bool)
            else None
        )
    )
    raw_idx_gen = idx_meta.get("generator")
    generator: str | None = (
        raw_idx_gen.strip()
        if isinstance(raw_idx_gen, str) and raw_idx_gen.strip()
        else None
    )

    low_name = zpath.name.lower()
    looks_uhd = (
        "terrain_uhd" in low_name
        or "terrain-uhd" in low_name
        or "s102_uhd" in low_name
        or "s102-uhd" in low_name
        or "bathy_uhd" in low_name
    )

    # Open libzim AT MOST ONCE per cache miss (and cache even when optional addendum fields are None!).
    needs_zim_open = (
        data_only is None
        or z_region is None
        or z_title is None
        or z_bounds is None
        or layer_kind is None
        or (looks_uhd and (uhd_coverage_boxes is None or tier_zooms is None or overlays_base_packs is None))
        or (
            project == "routing"
            and (
                has_routing is None
                or routing_modes is None
                or arterial_backbone is None
                or generator is None
            )
        )
        or (project in ("addresses", "streetzim") and generator is None)
        or (addendum_of is None and addendum_seq is None and supersedes is None)
    )
    if needs_zim_open:
        try:
            arc = Archive(str(zpath))
            if z_region is None:
                try:
                    raw_name = arc.get_metadata("Name")
                    val = raw_name.decode("utf-8", errors="replace") if isinstance(raw_name, bytes) else str(raw_name)
                    if val.strip():
                        z_region = val.strip()
                except Exception:
                    pass
            if z_title is None:
                try:
                    raw_title = arc.get_metadata("Title")
                    val = raw_title.decode("utf-8", errors="replace") if isinstance(raw_title, bytes) else str(raw_title)
                    if val.strip():
                        z_title = val.strip()
                except Exception:
                    pass
            if arc.has_entry_by_path("map-config.json"):
                try:
                    entry = arc.get_entry_by_path("map-config.json")
                    hops = 0
                    while entry.is_redirect and hops < 8:
                        entry = entry.get_redirect_entry()
                        hops += 1
                    mc_obj = json.loads(bytes(entry.get_item().content).decode("utf-8"))
                    if isinstance(mc_obj, dict):
                        if not z_region and isinstance(mc_obj.get("region"), str) and mc_obj["region"].strip():
                            z_region = mc_obj["region"].strip()
                        if not z_title and isinstance(mc_obj.get("title"), str) and mc_obj["title"].strip():
                            z_title = mc_obj["title"].strip()
                        if z_bounds is None and isinstance(mc_obj.get("bounds"), list) and len(mc_obj["bounds"]) == 4:
                            z_bounds = [float(x) for x in mc_obj["bounds"]]
                        if data_only is None and isinstance(mc_obj.get("dataOnly"), bool):
                            data_only = mc_obj["dataOnly"]
                        if addendum_of is None:
                            addendum_of = mc_obj.get("addendum_of") or mc_obj.get("addendumOf")
                        if addendum_seq is None:
                            addendum_seq = (
                                mc_obj.get("addendum_seq")
                                if mc_obj.get("addendum_seq") is not None
                                else mc_obj.get("addendumSeq")
                            )
                        if supersedes is None:
                            supersedes = mc_obj.get("supersedes")
                        if has_routing is None:
                            raw_hr = (
                                mc_obj.get("hasRouting")
                                if "hasRouting" in mc_obj
                                else mc_obj.get("has_routing")
                            )
                            if isinstance(raw_hr, bool):
                                has_routing = raw_hr
                        if routing_modes is None:
                            raw_rm = (
                                mc_obj.get("routingModes")
                                if "routingModes" in mc_obj
                                else mc_obj.get("routing_modes")
                            )
                            if isinstance(raw_rm, list):
                                parsed_modes = [str(m).strip() for m in raw_rm if str(m).strip()]
                                if parsed_modes:
                                    routing_modes = parsed_modes
                        if arterial_backbone is None:
                            raw_ab = (
                                mc_obj.get("arterialBackbone")
                                if "arterialBackbone" in mc_obj
                                else mc_obj.get("arterial_backbone")
                            )
                            if isinstance(raw_ab, bool):
                                arterial_backbone = raw_ab
                        if generator is None:
                            raw_gen = mc_obj.get("generator")
                            if isinstance(raw_gen, str) and raw_gen.strip():
                                generator = raw_gen.strip()
                        mc_layer_type = str(mc_obj.get("layerType") or mc_obj.get("layer_type") or "").strip().lower()
                        mc_layer_kind = mc_obj.get("layerKind") or mc_obj.get("layer_kind")
                        mc_layer_kind_lc = str(mc_layer_kind or "").strip().lower()
                        mc_project_lc = str(mc_obj.get("project") or "").strip().lower()
                        is_mc_terrain_uhd = (
                            mc_layer_type in ("terrain-uhd", "terrain_uhd")
                            or mc_layer_kind_lc in ("terrain-uhd", "terrain_uhd")
                            or "terrain_uhd" in low_name
                            or "terrain-uhd" in low_name
                        )
                        is_mc_marine_uhd = (
                            mc_layer_type in ("marine-s102-uhd", "marine_s102_uhd", "s102-uhd")
                            or mc_layer_kind_lc in ("marine-s102-uhd", "marine_s102_uhd", "s102-uhd")
                            or "s102_uhd" in low_name
                            or "bathy_uhd" in low_name
                        )
                        if is_mc_terrain_uhd:
                            layer_kind = "terrain-uhd"
                        elif is_mc_marine_uhd:
                            layer_kind = "marine-s102-uhd"
                        elif (
                            mc_layer_kind_lc == "routing"
                            or mc_layer_type == "routing"
                            or mc_project_lc == "routing"
                        ):
                            layer_kind = "routing"
                        elif (
                            mc_layer_kind_lc == "addresses"
                            or mc_layer_type == "addresses"
                            or mc_project_lc == "addresses"
                        ):
                            layer_kind = "addresses"
                        elif mc_layer_kind_lc in ("streets", "streetzim") or mc_layer_type in (
                            "streets",
                            "streetzim",
                        ):
                            layer_kind = "streets"
                        elif layer_kind is None and mc_layer_kind:
                            layer_kind = str(mc_layer_kind).strip()
                        elif (
                            layer_kind is None
                            and has_routing is True
                            and project not in ("streetzim", "addresses", "marinezim")
                        ):
                            layer_kind = "routing"
                        if uhd_coverage_boxes is None:
                            raw_boxes = (
                                mc_obj.get("uhdCoverageBoxes")
                                or mc_obj.get("uhd_coverage_boxes")
                                or mc_obj.get("coverage_boxes")
                                or mc_obj.get("boxes")
                                or mc_obj.get("uhdBounds")
                                or mc_obj.get("uhd_bounds")
                            )
                            if isinstance(raw_boxes, list) and raw_boxes:
                                if len(raw_boxes) == 4 and all(isinstance(v, (int, float)) for v in raw_boxes):
                                    uhd_coverage_boxes = [[float(v) for v in raw_boxes]]
                                else:
                                    valid_b = [
                                        [float(v) for v in b]
                                        for b in raw_boxes
                                        if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)
                                    ]
                                    if valid_b:
                                        uhd_coverage_boxes = valid_b
                        if overlays_base_packs is None:
                            raw_ov = mc_obj.get("overlaysBasePacks") or mc_obj.get("overlays_base_packs")
                            if isinstance(raw_ov, list):
                                overlays_base_packs = [str(s) for s in raw_ov if str(s).strip()]
                        if tier_zooms is None:
                            if is_mc_terrain_uhd:
                                z0 = int(mc_obj.get("lidarMinZoom") or mc_obj.get("minZoom") or 16)
                                z1 = int(mc_obj.get("uhdLidarMaxZoom") or mc_obj.get("lidarMaxZoom") or mc_obj.get("maxZoom") or 17)
                                tier_zooms = {"terrain-uhd": [z0, z1], "terrain-lidar": [z0, z1]}
                                tiers = ["terrain-uhd", "terrain-lidar"]
                            elif is_mc_marine_uhd:
                                z0 = int(mc_obj.get("s102MinZoom") or mc_obj.get("minZoom") or 16)
                                z1 = int(mc_obj.get("s102MaxZoom") or mc_obj.get("maxZoom") or 17)
                                tier_zooms = {"marine-s102-uhd": [z0, z1], "marine-s102": [z0, z1]}
                                tiers = ["marine-s102-uhd", "marine-s102"]
                except Exception:
                    pass
        except Exception:
            if data_only is None or z_region is None or z_title is None or z_bounds is None:
                m_region, m_title, m_bounds, m_data_only = _read_zim_metadata(zpath)
                z_region = z_region or m_region
                z_title = z_title or m_title
                z_bounds = z_bounds or m_bounds
                if data_only is None:
                    data_only = m_data_only

    if layer_kind in (None, "terrazim") and ("terrain_uhd" in low_name or "terrain-uhd" in low_name):
        layer_kind = "terrain-uhd"
    elif layer_kind in (None, "marinezim") and ("s102_uhd" in low_name or "s102-uhd" in low_name or "bathy_uhd" in low_name):
        layer_kind = "marine-s102-uhd"
    elif layer_kind is None:
        if project == "routing":
            layer_kind = "routing"
        elif project == "addresses":
            layer_kind = "addresses"
        elif project == "streetzim":
            layer_kind = "streets"

    lk_lc = str(layer_kind or "").strip().lower()
    if lk_lc == "routing":
        project = "routing"
        layer_kind = "routing"
    elif lk_lc == "addresses":
        project = "addresses"
        layer_kind = "addresses"
    elif lk_lc in ("streets", "streetzim"):
        project = "streetzim"
        layer_kind = "streets"

    entry_meta = {
        "project": project,
        "region": z_region or zpath.stem,
        "title": z_title or zpath.stem,
        "bounds": z_bounds,
        "data_only": bool(data_only),
        "tile_count": idx_meta.get("tile_count"),
        "sha256": idx_meta.get("sha256"),
        "idx_blake3_root": idx_meta.get("blake3_root"),
        "addendum_of": addendum_of,
        "addendum_seq": int(addendum_seq) if addendum_seq is not None else None,
        "supersedes": supersedes,
        "layer_kind": layer_kind or project,
        "uhd_coverage_boxes": uhd_coverage_boxes,
        "overlays_base_packs": overlays_base_packs,
        "tier_zooms": tier_zooms,
        "tiers": tiers,
        "has_routing": has_routing,
        "routing_modes": routing_modes,
        "arterial_backbone": arterial_backbone,
        "generator": generator,
    }
    with _CATALOG_CACHE_LOCK:
        _CATALOG_ARCHIVE_META_CACHE[cache_key] = entry_meta
    return entry_meta


def _build_catalog_payload(
    config: MissionServerConfig,
    *,
    mesh_service: MeshNodeService | None = None,
) -> dict[str, Any]:
    search_dirs = _catalog_search_dirs(config)
    dir_keys = tuple(str(d) for d in search_dirs)
    blake3_by_name = _load_blake3_roots_by_filename(config, mesh_service)

    # Single fast os.scandir pass per directory to collect (name, size, mtime_ns) for .zim & .zim.idx.
    scanned_zims: list[tuple[Path, int, int, Path | None, int | None, int | None]] = []
    fingerprint_entries: list[tuple[str, str, int, int, int | None, int | None, str | None]] = []
    seen_names: set[str] = set()

    for sdir in search_dirs:
        idx_stats: dict[str, tuple[Path, int, int]] = {}
        zim_entries: list[tuple[str, Path, int, int]] = []
        try:
            with os.scandir(sdir) as it:
                for de in it:
                    name = de.name
                    if not (name.endswith(".zim") or name.endswith(".zim.idx")):
                        continue
                    try:
                        if not de.is_file():
                            continue
                        st = de.stat()
                    except OSError:
                        continue
                    p = Path(de.path)
                    if name.endswith(".zim.idx"):
                        idx_stats[name] = (p, int(st.st_size), int(st.st_mtime_ns))
                    else:
                        zim_entries.append((name, p, int(st.st_size), int(st.st_mtime_ns)))
        except OSError:
            continue

        zim_entries.sort(key=lambda item: item[0])
        for name, zpath, z_size, z_mtime_ns in zim_entries:
            if name in seen_names or is_private_track_path(zpath):
                continue
            seen_names.add(name)
            idx_info = idx_stats.get(f"{name}.idx")
            idx_path = idx_info[0] if idx_info is not None else None
            idx_size = idx_info[1] if idx_info is not None else None
            idx_mtime_ns = idx_info[2] if idx_info is not None else None
            scanned_zims.append((zpath, z_size, z_mtime_ns, idx_path, idx_size, idx_mtime_ns))
            fingerprint_entries.append(
                (str(sdir), name, z_size, z_mtime_ns, idx_size, idx_mtime_ns, blake3_by_name.get(name))
            )

    snapshot_fingerprint = tuple(fingerprint_entries)
    with _CATALOG_CACHE_LOCK:
        cached_entry = _CATALOG_PAYLOAD_CACHE.get(dir_keys)
        if cached_entry is not None and cached_entry[0] == snapshot_fingerprint:
            return cached_entry[1]

    packs: list[dict[str, Any]] = []
    viewer_url: str | None = None
    for zpath, z_size, z_mtime_ns, idx_path, idx_size, idx_mtime_ns in scanned_zims:
        meta = _read_archive_catalog_metadata(
            zpath, z_size, z_mtime_ns, idx_path, idx_size, idx_mtime_ns
        )
        project = meta["project"]
        if project == "viewer" and viewer_url is None:
            if zpath.stem.startswith("nosignal_viewer") or zpath.stem.startswith("openmapzim_viewer"):
                viewer_url = f"/content/{zpath.stem}/index.html"

        archive_id = zpath.stem
        content_base = f"/content/{archive_id}/"
        b3_root = meta["idx_blake3_root"] or blake3_by_name.get(zpath.name)

        packs.append(
            {
                "filename": zpath.name,
                "size_bytes": z_size,
                "url": f"/downloads/{zpath.name}",
                "idx_url": f"/downloads/{idx_path.name}" if idx_path is not None else None,
                "idx_bytes": idx_size,
                "region": meta["region"],
                "title": meta["title"],
                "bounds": meta["bounds"],
                "tile_count": meta["tile_count"],
                "sha256": meta["sha256"],
                "project": project,
                "layer_kind": meta["layer_kind"],
                "data_only": meta["data_only"],
                "content_base": content_base,
                "viewer_url": None,  # Populated below once viewer ZIM presence is known
                "blake3_root": b3_root,
                "addendum_of": meta["addendum_of"],
                "addendum_seq": meta["addendum_seq"],
                "supersedes": meta["supersedes"],
                **(
                    {"uhd_coverage_boxes": meta["uhd_coverage_boxes"]}
                    if meta.get("uhd_coverage_boxes")
                    else {}
                ),
                **(
                    {"overlays_base_packs": meta["overlays_base_packs"]}
                    if meta.get("overlays_base_packs")
                    else {}
                ),
                **(
                    {"tier_zooms": meta["tier_zooms"]}
                    if meta.get("tier_zooms")
                    else {}
                ),
                **(
                    {"tiers": meta["tiers"]}
                    if meta.get("tiers")
                    else {}
                ),
                **(
                    {"has_routing": meta["has_routing"]}
                    if meta.get("has_routing") is not None
                    else {}
                ),
                **(
                    {"routing_modes": meta["routing_modes"]}
                    if meta.get("routing_modes")
                    else {}
                ),
                **(
                    {"arterial_backbone": meta["arterial_backbone"]}
                    if meta.get("arterial_backbone") is not None
                    else {}
                ),
                **(
                    {"generator": meta["generator"]}
                    if meta.get("generator")
                    else {}
                ),
            }
        )

    for pack in packs:
        if viewer_url is not None:
            pack["viewer_url"] = viewer_url
        elif not pack["data_only"]:
            pack["viewer_url"] = f"{pack['content_base']}index.html"

    payload = {
        "schema": "terrazim.catalog.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "packs": packs,
    }
    with _CATALOG_CACHE_LOCK:
        _CATALOG_PAYLOAD_CACHE[dir_keys] = (snapshot_fingerprint, payload)
    return payload


def _persist_cached_slice(cache_dir: Path | None, sha256_hex: str, zip_bytes: bytes) -> None:
    if cache_dir is None or not _SHA256_RE.match(sha256_hex):
        return
    cdir = Path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    target = cdir / f"{sha256_hex}.zip"
    target.write_bytes(zip_bytes)
    cached_files = sorted(cdir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in cached_files[MAX_CACHED_SLICES:]:
        stale.unlink(missing_ok=True)


def _normalize_node_url(raw_url: str | None) -> str | None:
    if raw_url is None:
        return None
    cleaned = raw_url.strip().rstrip("/")
    return cleaned or None


def _resolve_slice_transport(client_ip: str, headers: dict[str, str]) -> tuple[str, str]:
    effective_ip = resolve_effective_ip(client_ip, headers)
    hdr_transport = ""
    for k, v in headers.items():
        if k.lower() == "x-terrazim-transport":
            hdr_transport = str(v).strip().lower()
            break

    if is_lan_ip(effective_ip) and hdr_transport not in ("quic_direct", "iroh_relay", "wan"):
        return effective_ip, "lan_mdns"
    if hdr_transport == "iroh_relay":
        return effective_ip, "iroh_relay"
    return effective_ip, "quic_direct"


def make_mission_handler(
    config: MissionServerConfig,
    *,
    mesh_service: MeshNodeService | None = None,
    metrics_tracker: SlicerMetricsTracker | None = None,
) -> type[http.server.BaseHTTPRequestHandler]:
    """Create a request handler bound to *config* and optional embedded *mesh_service*."""
    upstream_node_url = _normalize_node_url(config.openmapzim_node_url)
    tracker = metrics_tracker or SlicerMetricsTracker(config)
    started_at = time.monotonic()

    if upstream_node_url is None and mesh_service is None:
        resolved_state = (
            Path(config.mesh_state_dir)
            if config.mesh_state_dir is not None
            else (Path(config.cache_dir) / "mesh-state" if config.cache_dir is not None else None)
        )
        mesh_service = MeshNodeService(
            downloads_dir=config.downloads_dir,
            regions_root=config.regions_root,
            cache_dir=config.cache_dir,
            state_dir=resolved_state,
            service_name="terrazim-slicer",
        )

    class MissionAPIHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.info("%s - %s", self.address_string(), format % args)

        def _is_public_cors_path(self, path: str, method: str) -> bool:
            if method not in ("GET", "HEAD", "OPTIONS"):
                return False
            if path in (
                "/api/mission/health",
                "/api/catalog.json",
                "/api/catalog/layers-manifest.json",
                "/api/mesh/health",
                "/api/mesh/addr",
                "/drop",
            ):
                return True
            if (
                path.startswith("/content/")
                or path.startswith("/zim/")
                or path.startswith("/ui/")
                or path.startswith("/downloads/")
                or path.startswith("/drop/")
                or path.startswith("/api/mission/cache/")
                or path.startswith("/api/catalog/")
                or _RANGE_PATH_RE.match(path) is not None
                or (path.startswith("/api/mesh/manifests/") and len(path) > len("/api/mesh/manifests/"))
            ):
                return True
            return not (path.startswith("/api/mesh/") or path.startswith("/api/leaderboard/") or path.startswith("/api/mission/"))

        def _send_cors_headers(self) -> None:
            path = urlparse(self.path).path
            method = getattr(self, "command", "GET")
            if self._is_public_cors_path(path, method):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Range")
            else:
                self.send_header("Vary", "Origin")
            self.send_header(
                "Access-Control-Expose-Headers",
                "Content-Disposition, X-TerraZIM-Tiles, X-TerraZIM-Zim-Bytes, X-TerraZIM-Mbtiles-Bytes, X-TerraZIM-Sha256, X-NoSignal-Manifest-Root, X-NoSignal-Qr-Uri, X-NoSignal-Drop-Url, X-NoSignal-Garmin-Tiles, X-NoSignal-Garmin-Zoom, X-NoSignal-Garmin-Profile",
            )

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _write_mesh_resp(self, resp: MeshHTTPResponse) -> None:
            path = urlparse(self.path).path
            method = getattr(self, "command", "GET")
            headers = dict(resp.headers)
            if getattr(self, "close_connection", False) and not any(
                k.lower() == "connection" for k in headers
            ):
                headers["Connection"] = "close"
            self.send_response(resp.status)
            if self._is_public_cors_path(path, method):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Range, X-TerraZIM-Transport, X-NoSignal-Transport")
            else:
                self.send_header("Vary", "Origin")
            self.send_header(
                "Access-Control-Expose-Headers",
                "Content-Length, Content-Range, Accept-Ranges, X-TerraZIM-Blake3-Root, X-TerraZIM-Chunk-Size, X-TerraZIM-Range, X-TerraZIM-Exempt-Lan",
            )
            has_content_len = False
            for k, v in headers.items():
                kl = k.lower()
                if kl == "access-control-allow-origin" and not self._is_public_cors_path(path, method):
                    continue
                if kl == "content-length":
                    has_content_len = True
                self.send_header(k, v)
            if not has_content_len:
                self.send_header("Content-Length", str(len(resp.body)))
            self.end_headers()
            if method != "HEAD" and resp.body:
                self.wfile.write(resp.body)

        def _send_mesh_json(self, status: int, payload: dict[str, Any]) -> None:
            self._write_mesh_resp(
                MeshHTTPResponse(
                    status=status,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    body=json.dumps(payload).encode("utf-8"),
                )
            )

        def _read_json_body(self) -> dict[str, Any] | list[Any]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header.") from exc
            if length <= 0:
                raise ValueError("Empty request body; expected JSON payload.")
            if length > _MAX_MESH_BODY_BYTES:
                raise ValueError("Request body exceeds 5 MiB limit.")
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Malformed JSON request body: {exc}") from exc

        def _read_raw_body_bytes(self) -> bytes:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not raw_len.strip():
                return b""
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise PolicyValidationError(
                    "Invalid Content-Length header.",
                    status=400,
                    code="INVALID_CONTENT_LENGTH",
                ) from exc
            if length < 0:
                raise PolicyValidationError(
                    "Negative Content-Length header.",
                    status=400,
                    code="INVALID_CONTENT_LENGTH",
                )
            max_bytes = (
                512 * 1024 * 1024
                if urlparse(self.path).path == "/api/mesh/files/upload"
                else _MAX_MESH_BODY_BYTES
            )
            if length > max_bytes:
                raise PolicyValidationError(
                    "Request body exceeds allowed limit.",
                    status=400,
                    code="BODY_TOO_LARGE",
                )
            return self.rfile.read(length) if length > 0 else b""

        def _record_slice_transfer(self, filename: str, num_bytes: int) -> None:
            headers_map = {k: v for k, v in self.headers.items()}
            effective_ip, transport = _resolve_slice_transport(str(self.client_address[0]), headers_map)
            transfer_payload = {
                "priority": "P1",
                "direction": "upload",
                "peer_node_id": f"peer-{effective_ip}",
                "peer_addr": effective_ip,
                "transport": transport,
                "archive": filename,
                "kind": "slice_zip",
                "bytes_total": int(num_bytes),
                "bytes_done": int(num_bytes),
                "state": "completed",
            }
            if mesh_service is not None:
                try:
                    mesh_service.policy.record_transfer(transfer_payload)
                except Exception as exc:  # pragma: no cover - defensive telemetry
                    logger.debug("Embedded slice transfer telemetry skipped: %s", exc)
            elif upstream_node_url is not None:
                try:
                    requests.post(
                        f"{upstream_node_url}/api/mesh/transfers/record",
                        json=transfer_payload,
                        headers={
                            "X-Real-IP": effective_ip,
                            "X-Forwarded-For": effective_ip,
                            "X-NoSignal-Forwarded": "1",
                            "Connection": "close",
                        },
                        timeout=1.5,
                    )
                except Exception as exc:  # pragma: no cover - best-effort telemetry
                    logger.debug("Paired slice transfer telemetry skipped: %s", exc)

        def _handle_mesh_request(self, method: str) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            headers_map = {k: v for k, v in self.headers.items()}

            body_bytes: bytes | None = None
            if method in ("POST", "PUT", "PATCH"):
                try:
                    body_bytes = self._read_raw_body_bytes()
                except PolicyValidationError as exc:
                    self._send_mesh_json(exc.status, exc.to_dict())
                    return

            # Standalone embedded mode
            if upstream_node_url is None:
                assert mesh_service is not None
                resp = mesh_service.dispatch_request(
                    method,
                    self.path,
                    body_bytes=body_bytes,
                    client_ip=str(self.client_address[0]),
                    headers=headers_map,
                    slicer_metrics_fn=tracker.snapshot,
                )
                if method == "GET" and resp.status == 200 and path in ("/api/mesh/storage", "/api/mesh/stats"):
                    try:
                        payload = json.loads(resp.body.decode("utf-8"))
                        if isinstance(payload, dict):
                            payload["slicer_metrics"] = tracker.snapshot()
                            resp = MeshHTTPResponse(
                                status=resp.status,
                                headers=resp.headers,
                                body=json.dumps(payload).encode("utf-8"),
                            )
                    except Exception:
                        pass
                self._write_mesh_resp(resp)
                return

            # Paired container proxy mode — always tag proxy forwarding headers so upstream
            # loopback listeners cannot mistake proxied requests for direct localhost_trusted.
            effective_ip = resolve_effective_ip(str(self.client_address[0]), headers_map)
            fwd_headers: dict[str, str] = {
                "X-Real-IP": effective_ip,
                "X-Forwarded-For": effective_ip,
                "X-NoSignal-Forwarded": "1",
                "Connection": "close",
            }
            for k, v in headers_map.items():
                low = k.lower()
                if low in (
                    "x-terrazim-transport",
                    "x-nosignal-transport",
                    "x-filename",
                    "x-confirm-delete",
                    "content-type",
                    "cookie",
                    "authorization",
                    "range",
                    "if-range",
                    "accept",
                ):
                    fwd_headers[k] = v

            target_url = f"{upstream_node_url}{self.path}"
            is_range = method == "GET" and (_RANGE_PATH_RE.match(path) is not None or path.startswith("/drop/file/"))
            is_upload = method == "POST" and path == "/api/mesh/files/upload"
            try:
                upstream_resp = requests.request(
                    method,
                    target_url,
                    data=body_bytes if method in ("POST", "PUT", "PATCH") else None,
                    headers=fwd_headers,
                    timeout=120.0 if is_upload else (30.0 if is_range else 15.0),
                )
            except requests.RequestException as exc:
                if method == "GET" and path == "/api/mesh/health":
                    self._send_mesh_json(
                        200,
                        {
                            "status": "degraded",
                            "service": "terrazim-slicer",
                            "schema": "openmapzim.mesh.v1",
                            "node_id": None,
                            "short_id": None,
                            "node_connected": False,
                            "relay_mode": "disabled",
                            "network_mode": "lan_mdns",
                            "bwprobe_allowed": False,
                            "bwprobe_enabled": False,
                            "archive_count": 0,
                            "peer_count": 0,
                            "active_schedule_window": None,
                            "uptime_seconds": round(time.monotonic() - started_at, 3),
                            "error": f"Upstream openmapzim-node unreachable: {exc}",
                        },
                    )
                    return
                self._send_mesh_json(
                    502,
                    {
                        "error": f"Upstream openmapzim-node unreachable: {exc}",
                        "code": "UPSTREAM_NODE_UNREACHABLE",
                    },
                )
                return

            if is_range:
                raw_bytes = upstream_resp.content
                self.send_response(upstream_resp.status_code)
                send_mesh_cors_headers(self)
                for h_name, h_val in upstream_resp.headers.items():
                    h_low = h_name.lower()
                    if (
                        h_low in (
                            "content-type",
                            "accept-ranges",
                            "content-range",
                            "content-disposition",
                            "set-cookie",
                            "cache-control",
                            "etag",
                            "last-modified",
                        )
                        or h_low.startswith("x-terrazim-")
                        or h_low.startswith("x-nosignal-")
                    ):
                        self.send_header(h_name, h_val)
                self.send_header("Content-Length", str(len(raw_bytes)))
                if getattr(self, "close_connection", False):
                    self.send_header("Connection", "close")
                self.end_headers()
                if raw_bytes:
                    self.wfile.write(raw_bytes)
                return

            out_bytes = upstream_resp.content
            if method == "GET" and upstream_resp.status_code == 200 and path in (
                "/api/mesh/health",
                "/api/mesh/summary",
                "/api/mesh/storage",
                "/api/mesh/stats",
            ):
                try:
                    payload = upstream_resp.json()
                    if isinstance(payload, dict):
                        if path == "/api/mesh/health":
                            payload["service"] = "terrazim-slicer"
                            payload["node_connected"] = True
                        else:
                            payload["slicer_metrics"] = tracker.snapshot()
                        out_bytes = json.dumps(payload).encode("utf-8")
                except Exception:
                    pass

            content_type = upstream_resp.headers.get("Content-Type", "application/json; charset=utf-8")
            resp_headers = {"Content-Type": content_type}
            for h_name, h_val in upstream_resp.headers.items():
                h_low = h_name.lower()
                if (
                    h_low in ("set-cookie", "accept-ranges", "content-range", "cache-control")
                    or h_low.startswith("x-terrazim-")
                    or h_low.startswith("x-nosignal-")
                ):
                    resp_headers[h_name] = h_val
            self._write_mesh_resp(
                MeshHTTPResponse(
                    status=upstream_resp.status_code,
                    headers=resp_headers,
                    body=out_bytes,
                )
            )

        def do_OPTIONS(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            acrm = (self.headers.get("Access-Control-Request-Method") or "GET").strip().upper()
            is_public_preflight = acrm in ("GET", "HEAD") and self._is_public_cors_path(path, "GET")
            if is_public_preflight:
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Range, X-TerraZIM-Transport, X-NoSignal-Transport")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(204)
            self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if _is_mesh_routed_path(path):
                self._handle_mesh_request("GET")
                return
            if path == "/api/mission/health":
                contexts = _discover_region_contexts(config)
                base_count = sum(_count_webp_files(t / "terrain-base") for t, _, _ in contexts)
                lidar_count = sum(_count_webp_files(t / "terrain-lidar") for t, _, _ in contexts)
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "service": "terrazim-mission-api",
                        "max_tiles": config.max_tiles,
                        "max_bullseye_tiles": config.max_bullseye_tiles,
                        "tiles_dir": str(config.tiles_dir),
                        "region_count": len(contexts),
                        "tiles_available": (base_count + lidar_count) > 0,
                        "base_tiles_available": base_count,
                        "lidar_tiles_available": lidar_count,
                        "tak_configured": TakServerConfig.from_env() is not None,
                    },
                )
                return
            if path == "/api/catalog.json":
                self._send_json(200, _build_catalog_payload(config, mesh_service=mesh_service))
                return
            if path == "/api/catalog/layers-manifest.json":
                manifest_file = _MISSION_STATIC_DIR / "layers-manifest.json"
                if not manifest_file.is_file():
                    self._send_json(404, {"error": "layers-manifest.json not found."})
                    return
                data = manifest_file.read_bytes()
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path.startswith("/api/catalog/previews/"):
                raw_suffix = path.removeprefix("/api/catalog/previews/")
                decoded = unquote(raw_suffix)
                if (
                    not decoded
                    or "/" in raw_suffix
                    or "\\" in raw_suffix
                    or "/" in decoded
                    or "\\" in decoded
                    or ".." in decoded
                    or not _SAFE_PREVIEW_FILENAME_RE.match(decoded)
                ):
                    self._send_json(400, {"error": "Invalid preview filename."})
                    return
                previews_root = (_MISSION_STATIC_DIR / "previews").resolve()
                target = (previews_root / decoded).resolve()
                if target.parent != previews_root:
                    self._send_json(400, {"error": "Invalid preview path."})
                    return
                if not target.is_file():
                    self._send_json(404, {"error": f"Preview not found: {decoded}"})
                    return
                data = target.read_bytes()
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", "image/webp")
                self.send_header("Cache-Control", "public, max-age=3600")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path in ("/api/catalog/store-ui.js", "/api/catalog/store-ui.css"):
                fname = "store-ui.js" if path.endswith(".js") else "store-ui.css"
                ctype = (
                    "application/javascript; charset=utf-8"
                    if fname.endswith(".js")
                    else "text/css; charset=utf-8"
                )
                asset_path = (_MISSION_STATIC_DIR / "store-ui" / fname).resolve()
                store_root = (_MISSION_STATIC_DIR / "store-ui").resolve()
                if asset_path.parent != store_root or not asset_path.is_file():
                    self._send_json(404, {"error": f"Store UI asset not found: {fname}"})
                    return
                data = asset_path.read_bytes()
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if handle_desktop_ext_get(self, path):
                return
            if handle_fieldnotes_get(self, path):
                return
            if path.startswith("/content/"):
                rest = path.removeprefix("/content/")
                parts = rest.split("/", 1)
                archive_id = unquote(parts[0])
                entry_path = unquote(parts[1]) if len(parts) > 1 else "index.html"
                if not entry_path:
                    entry_path = "index.html"
                zpath = _resolve_archive_by_id(config, archive_id)
                if zpath is None:
                    self._send_json(404, {"error": f"Archive not found: {archive_id}"})
                    return
                resolved_entry = _read_zim_entry_bytes(zpath, entry_path)
                if resolved_entry is None:
                    self._send_json(404, {"error": f"Entry not found in {archive_id}: {entry_path}"})
                    return
                ctype, data = resolved_entry
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", ctype)
                if _is_gzip_vector_tile(entry_path, ctype, data):
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path.startswith("/api/mission/cache/"):
                sha = path.removeprefix("/api/mission/cache/").strip().lower()
                if not _SHA256_RE.match(sha) or config.cache_dir is None:
                    self._send_json(404, {"error": "Cached slice not found."})
                    return
                cached_zip = Path(config.cache_dir) / f"{sha}.zip"
                if not cached_zip.is_file():
                    self._send_json(404, {"error": f"Cached slice {sha} not found."})
                    return
                zip_bytes = cached_zip.read_bytes()
                filename = f"terrazim_{sha[:12]}.zip"
                tracker.record_cache_hit(len(zip_bytes))
                self._record_slice_transfer(filename, len(zip_bytes))
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", "application/zip")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(zip_bytes)))
                self.send_header("X-TerraZIM-Sha256", sha)
                self.end_headers()
                self.wfile.write(zip_bytes)
                return
            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path.startswith("/api/mesh/") or path.startswith("/api/leaderboard/"):
                self._handle_mesh_request("POST")
                return
            if path == "/api/mission/estimate":
                self._handle_estimate()
            elif path == "/api/mission/slice":
                self._handle_slice()
            elif path == "/api/mission/push-tak":
                self._handle_push_tak()
            elif path == "/api/mission/garmin-kmz/estimate":
                self._handle_garmin_kmz_estimate()
            elif path == "/api/mission/garmin-kmz":
                self._handle_garmin_kmz_export()
            elif handle_desktop_ext_post(self, path, None):
                return
            elif handle_fieldnotes_post(self, path, None):
                return
            else:
                self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_PUT(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path.startswith("/api/mesh/") or path.startswith("/api/leaderboard/"):
                self._handle_mesh_request("PUT")
                return
            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_PATCH(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path.startswith("/api/mesh/") or path.startswith("/api/leaderboard/"):
                self._handle_mesh_request("PATCH")
                return
            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_DELETE(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path.startswith("/api/mesh/") or path.startswith("/api/leaderboard/"):
                self._handle_mesh_request("DELETE")
                return
            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def _handle_estimate(self) -> None:
            try:
                body = self._read_json_body()
                opts = body if isinstance(body, dict) else {}
                if isinstance(opts, dict) and _is_layer_store_estimate_request(opts):
                    search_dirs = _catalog_search_dirs(config)
                    est = estimate_layer_store_cart(opts, search_dirs=search_dirs)
                    est["max_tiles"] = (
                        config.max_bullseye_tiles
                        if est.get("area_mode") in ("pace", "pace_polygon", "full_region")
                        else config.max_tiles
                    )
                    est["within_limit"] = int(est.get("tile_count") or 0) <= int(est["max_tiles"])
                    self._send_json(200, est)
                    return

                min_zoom = int(opts.get("min_zoom", 8))
                max_zoom = int(opts.get("max_zoom", 15))
                include_zim = bool(opts.get("include_zim", True))
                include_mbtiles = bool(opts.get("include_mbtiles", True))
                include_kml = bool(opts.get("include_kml", True))
                bundle_viewer = bool(opts.get("bundle_viewer", True))
                layers = _normalize_layer_ids(opts.get("layers"))
                archives_raw = opts.get("archives")
                archives = [str(x) for x in archives_raw] if isinstance(archives_raw, list) else None
                include_alerts = bool(opts.get("include_alerts", False))

                if isinstance(opts, dict) and opts.get("locations") is not None:
                    locations = opts["locations"]
                    seed_zim_raw = opts.get("seed_zim")
                    seed_zim_path = Path(seed_zim_raw) if seed_zim_raw else None
                    uhd_topup = bool(opts.get("uhd_topup", False))
                    dl_dir = config.downloads_dir or (
                        (Path(config.regions_root) / "downloads")
                        if config.regions_root is not None and (Path(config.regions_root) / "downloads").is_dir()
                        else None
                    )
                    est = estimate_bullseye_slice(
                        locations,
                        seed_zim=seed_zim_path,
                        downloads_dir=dl_dir,
                        tiles_dir=config.tiles_dir,
                        pois_geojson_path=config.pois_geojson_path,
                        viewer_dir=config.viewer_dir,
                        bundle_viewer=bundle_viewer,
                        include_mbtiles=bool(opts.get("include_mbtiles", False)),
                        include_kml=include_kml,
                        uhd_topup=uhd_topup,
                        layers=layers,
                    )
                    est["include_alerts"] = include_alerts
                    if archives is not None:
                        est["archives"] = archives
                    est["max_tiles"] = config.max_bullseye_tiles
                    est["max_bullseye_tiles"] = config.max_bullseye_tiles
                    est["within_limit"] = est["tile_count"] <= config.max_bullseye_tiles
                    self._send_json(200, est)
                    return

                geom_raw = _extract_geometry_payload(body)
                poly = parse_mission_geometry(geom_raw)
                tdir, ppath, vdir = _resolve_tiles_context(poly, config, min_zoom=min_zoom, max_zoom=max_zoom)
                basemap_zim = _discover_basemap_zim(config)
                est = estimate_mission_package(
                    poly,
                    tdir,
                    pois_geojson_path=ppath,
                    viewer_dir=vdir,
                    min_zoom=min_zoom,
                    max_zoom=max_zoom,
                    include_zim=include_zim,
                    include_mbtiles=include_mbtiles,
                    include_kml=include_kml,
                    bundle_viewer=bundle_viewer,
                    layers=layers,
                    archives=archives,
                    include_alerts=include_alerts,
                    basemap_zim=basemap_zim,
                )
                est["max_tiles"] = config.max_tiles
                est["within_limit"] = est["tile_count"] <= config.max_tiles
                self._send_json(200, est)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Estimate failed")
                self._send_json(500, {"error": f"Internal error: {exc}"})

        def _slice_from_body(self, body: dict[str, Any] | list[Any], out_zip: Path) -> dict[str, Any]:
            opts = body if isinstance(body, dict) else {}

            mission_name = str(opts.get("mission_name") or "TerraZIM Mission").strip() or "TerraZIM Mission"
            render_mode = normalize_render_mode(opts.get("render_mode") or opts.get("shader_mode"))

            sun_azimuth = float(opts.get("sun_azimuth", 315.0))
            sun_elevation = float(opts.get("sun_elevation", 35.0))
            exaggeration = float(opts.get("exaggeration", 2.0))
            min_zoom = int(opts.get("min_zoom", 8))
            max_zoom = int(opts.get("max_zoom", 15))
            include_zim = bool(opts.get("include_zim", True))
            include_mbtiles = bool(opts.get("include_mbtiles", True))
            include_kml = bool(opts.get("include_kml", True))
            bundle_viewer = bool(opts.get("bundle_viewer", True))
            layers = _normalize_layer_ids(opts.get("layers"))
            archives_raw = opts.get("archives")
            archives = [str(x) for x in archives_raw] if isinstance(archives_raw, list) else None
            include_alerts = bool(opts.get("include_alerts", False))
            alerts_fn = config.alerts_fetcher or _alerts_mod.fetch_pre_mission_alerts

            if isinstance(opts, dict) and (opts.get("locations") is not None or opts.get("pace_pins") is not None):
                locations = opts.get("locations") if opts.get("locations") is not None else opts.get("pace_pins")
                seed_zim_raw = opts.get("seed_zim")
                seed_zim_path = Path(seed_zim_raw) if seed_zim_raw else None
                uhd_topup = bool(opts.get("uhd_topup", False))
                be_mbtiles = bool(opts.get("include_mbtiles", False))
                dl_dir = config.downloads_dir or (
                    (Path(config.regions_root) / "downloads")
                    if config.regions_root is not None and (Path(config.regions_root) / "downloads").is_dir()
                    else None
                )
                est = estimate_bullseye_slice(
                    locations,
                    seed_zim=seed_zim_path,
                    downloads_dir=dl_dir,
                    tiles_dir=config.tiles_dir,
                    pois_geojson_path=config.pois_geojson_path,
                    viewer_dir=config.viewer_dir,
                    bundle_viewer=bundle_viewer,
                    include_mbtiles=be_mbtiles,
                    include_kml=include_kml,
                    uhd_topup=uhd_topup,
                    layers=layers,
                )
                if est["tile_count"] == 0:
                    raise ValueError("Bullseye locations have zero overlap with available terrain or imagery tiles.")
                if est["tile_count"] > config.max_bullseye_tiles:
                    raise ValueError(
                        f"Bullseye selects {est['tile_count']} tiles, exceeding max_bullseye_tiles={config.max_bullseye_tiles}."
                    )
                res = build_bullseye_package(
                    locations,
                    out_zip,
                    seed_zim=seed_zim_path,
                    downloads_dir=dl_dir,
                    tiles_dir=config.tiles_dir,
                    pois_geojson_path=config.pois_geojson_path,
                    viewer_dir=config.viewer_dir,
                    mission_name=mission_name,
                    render_mode=render_mode,
                    sun_azimuth=sun_azimuth,
                    sun_elevation=sun_elevation,
                    exaggeration=exaggeration,
                    bundle_viewer=bundle_viewer,
                    include_mbtiles=be_mbtiles,
                    include_kml=include_kml,
                    uhd_topup=uhd_topup,
                    layers=layers,
                    workers=config.workers,
                )
                if include_alerts or layers is not None or archives is not None:
                    alerts_payload = (
                        alerts_fn(tuple(res["bounds"])) if include_alerts else None  # type: ignore[arg-type]
                    )
                    tmp_zip = out_zip.with_suffix(".tmp.zip")
                    with zipfile.ZipFile(out_zip, "r") as zin, zipfile.ZipFile(
                        tmp_zip, "w", compression=zipfile.ZIP_DEFLATED
                    ) as zout:
                        for item in zin.infolist():
                            raw = zin.read(item.filename)
                            if item.filename == "terrazim_mission.json":
                                m_meta = json.loads(raw.decode("utf-8"))
                                m_meta["include_alerts"] = bool(include_alerts)
                                m_meta["layers"] = list(layers) if layers is not None else []
                                m_meta["archives"] = list(archives) if archives is not None else []
                                if alerts_payload is not None and "alerts/nifc_forest_alerts.json" not in m_meta.get("contents", []):
                                    m_meta.setdefault("contents", []).append("alerts/nifc_forest_alerts.json")
                                raw = json.dumps(m_meta, indent=2).encode("utf-8")
                            zout.writestr(item.filename, raw)
                        if alerts_payload is not None:
                            zout.writestr(
                                "alerts/nifc_forest_alerts.json",
                                json.dumps(alerts_payload, indent=2).encode("utf-8"),
                            )
                    tmp_zip.replace(out_zip)
                    res["sha256"] = hashlib.sha256(out_zip.read_bytes()).hexdigest()
                    res["size_bytes"] = out_zip.stat().st_size
                _persist_cached_slice(config.cache_dir, str(res["sha256"]), out_zip.read_bytes())
                return res

            geom_raw = _extract_geometry_payload(body)
            poly = parse_mission_geometry(geom_raw)
            tdir, ppath, vdir = _resolve_tiles_context(poly, config, min_zoom=min_zoom, max_zoom=max_zoom)
            basemap_zim = _discover_basemap_zim(config)
            est = estimate_mission_package(
                poly,
                tdir,
                pois_geojson_path=ppath,
                viewer_dir=vdir,
                min_zoom=min_zoom,
                max_zoom=max_zoom,
                include_zim=include_zim,
                include_mbtiles=include_mbtiles,
                include_kml=include_kml,
                bundle_viewer=bundle_viewer,
                layers=layers,
                archives=archives,
                include_alerts=include_alerts,
                basemap_zim=basemap_zim,
            )
            tile_count = int(est["tile_count"])
            if tile_count == 0:
                raise ValueError("AOI has zero overlap with available terrain tiles.")
            if tile_count > config.max_tiles:
                raise ValueError(
                    f"AOI selects {tile_count} tiles, exceeding max_tiles={config.max_tiles}. Draw a smaller polygon."
                )

            res = build_tak_mission_package(
                poly,
                tdir,
                out_zip,
                mission_name=mission_name,
                pois_geojson_path=ppath,
                viewer_dir=vdir,
                render_mode=render_mode,
                sun_azimuth=sun_azimuth,
                sun_elevation=sun_elevation,
                exaggeration=exaggeration,
                min_zoom=min_zoom,
                max_zoom=max_zoom,
                include_zim=include_zim,
                include_mbtiles=include_mbtiles,
                include_kml=include_kml,
                bundle_viewer=bundle_viewer,
                layers=layers,
                archives=archives,
                include_alerts=include_alerts,
                alerts_fetcher=alerts_fn,
                workers=config.workers,
                basemap_zim=basemap_zim,
            )
            _persist_cached_slice(config.cache_dir, str(res["sha256"]), out_zip.read_bytes())
            return res

        def _publish_manifest_to_mesh(self, manifest: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            headers_map = {k: v for k, v in self.headers.items()}
            payload_bytes = json.dumps(manifest).encode("utf-8")
            if upstream_node_url is None:
                assert mesh_service is not None
                resp = mesh_service.dispatch_request(
                    "POST",
                    "/api/mesh/manifests",
                    body_bytes=payload_bytes,
                    client_ip=str(self.client_address[0]),
                    headers=headers_map,
                )
                try:
                    data = json.loads(resp.body.decode("utf-8"))
                    if not isinstance(data, dict):
                        data = {"data": data}
                except Exception:
                    data = {"error": resp.body.decode("utf-8", errors="replace")}
                return resp.status, data

            effective_ip = resolve_effective_ip(str(self.client_address[0]), headers_map)
            fwd_headers: dict[str, str] = {
                "Content-Type": "application/json",
                "X-Real-IP": effective_ip,
                "X-Forwarded-For": effective_ip,
                "X-NoSignal-Forwarded": "1",
                "Connection": "close",
            }
            for k, v in headers_map.items():
                if k.lower() in ("authorization", "cookie"):
                    fwd_headers[k] = v
            try:
                upstream_resp = requests.post(
                    f"{upstream_node_url}/api/mesh/manifests",
                    data=payload_bytes,
                    headers=fwd_headers,
                    timeout=15.0,
                )
                try:
                    data = upstream_resp.json()
                    if not isinstance(data, dict):
                        data = {"data": data}
                except Exception:
                    data = {"error": upstream_resp.text}
                return upstream_resp.status_code, data
            except requests.RequestException as exc:
                return 502, {
                    "error": f"Upstream openmapzim-node unreachable: {exc}",
                    "code": "UPSTREAM_NODE_UNREACHABLE",
                }

        def _collect_virtual_packs(self, opts: dict[str, Any]) -> list[dict[str, Any]]:
            search_dirs = _catalog_search_dirs(config)
            raw_archives: list[dict[str, Any]] = []
            if mesh_service is not None:
                try:
                    inv = mesh_service.get_inventory(refresh=False)
                    raw_archives = list(inv.get("archives") or [])
                except Exception as exc:
                    logger.debug("Virtual manifest inventory read failed: %s", exc)
            elif upstream_node_url is not None:
                headers_map = {k: v for k, v in self.headers.items()}
                effective_ip = resolve_effective_ip(str(self.client_address[0]), headers_map)
                fwd_headers = {
                    k: v for k, v in headers_map.items() if k.lower() in ("authorization", "cookie")
                }
                fwd_headers["X-Real-IP"] = effective_ip
                fwd_headers["X-Forwarded-For"] = effective_ip
                fwd_headers["X-NoSignal-Forwarded"] = "1"
                fwd_headers["Connection"] = "close"
                try:
                    r = requests.get(
                        f"{upstream_node_url}/api/mesh/inventory",
                        headers=fwd_headers,
                        timeout=10.0,
                    )
                    if r.status_code == 200:
                        raw_archives = list((r.json() or {}).get("archives") or [])
                except Exception as exc:
                    logger.debug("Paired virtual inventory fetch failed: %s", exc)

            if not raw_archives:
                seen: set[str] = set()
                for sdir in search_dirs:
                    if not sdir.is_dir():
                        continue
                    for zpath in sorted(sdir.glob("*.zim")):
                        if not zpath.is_file() or zpath.name in seen or is_private_track_path(zpath):
                            continue
                        seen.add(zpath.name)
                        idx_path = Path(f"{zpath}.idx")
                        idx_meta: dict[str, Any] = {}
                        if idx_path.is_file():
                            try:
                                idx_meta = json.loads(idx_path.read_text(encoding="utf-8"))
                            except Exception:
                                idx_meta = {}
                        m_region, m_title, m_bounds, _ = _read_zim_metadata(zpath)
                        b3_root, _ = blake3_file(zpath)
                        raw_archives.append(
                            {
                                "filename": zpath.name,
                                "size_bytes": int(zpath.stat().st_size),
                                "blake3_root": b3_root,
                                "project": _infer_project(zpath.name),
                                "region": idx_meta.get("region") or m_region,
                                "title": idx_meta.get("title") or m_title,
                                "bounds": idx_meta.get("bounds") or m_bounds,
                                "idx_present": idx_path.is_file(),
                                "idx_bytes": int(idx_path.stat().st_size) if idx_path.is_file() else None,
                            }
                        )

            req_archives_raw = opts.get("archives")
            req_archives = (
                {str(x).strip().lower() for x in req_archives_raw if str(x).strip()}
                if isinstance(req_archives_raw, list) and req_archives_raw
                else None
            )
            query_bbox = _extract_bbox(opts)

            candidates: list[dict[str, Any]] = []
            for item in raw_archives:
                fname = str(item.get("filename") or "").strip()
                if not fname or is_private_track_path(fname):
                    continue
                stem_low = Path(fname).stem.lower()
                if req_archives is not None:
                    if fname.lower() not in req_archives and stem_low not in req_archives:
                        continue
                candidates.append(item)

            if req_archives is None and query_bbox is not None:
                bounded_matches: list[dict[str, Any]] = []
                any_had_bounds = False
                for item in candidates:
                    b = item.get("bounds")
                    if isinstance(b, (list, tuple)) and len(b) == 4:
                        any_had_bounds = True
                        try:
                            b_floats = [float(x) for x in b]
                        except (TypeError, ValueError):
                            continue
                        if _bboxes_intersect(query_bbox, b_floats):
                            bounded_matches.append(item)
                if bounded_matches:
                    candidates = bounded_matches
                elif any_had_bounds:
                    candidates = []

            packs: list[dict[str, Any]] = []
            for item in candidates:
                fname = str(item.get("filename") or "").strip()
                b3_root = str(item.get("blake3_root") or "").strip().lower()
                size_bytes = int(item.get("size_bytes") or 0)
                local_path: Path | None = None
                for sdir in search_dirs:
                    cand = sdir / fname
                    if cand.is_file():
                        local_path = cand
                        break
                if (len(b3_root) != 64) and local_path is not None:
                    b3_root, _ = blake3_file(local_path)
                    size_bytes = int(local_path.stat().st_size)
                if len(b3_root) != 64:
                    continue
                pack: dict[str, Any] = {
                    "filename": fname,
                    "layer": str(item.get("project") or "mission").strip() or "mission",
                    "format": "zim",
                    "blake3_root": b3_root,
                    "size_bytes": size_bytes,
                    "required": True,
                }
                if local_path is not None:
                    idx_path = Path(f"{local_path}.idx")
                    if idx_path.is_file():
                        try:
                            idx_b3, _ = blake3_file(idx_path)
                            pack["idx_blake3_root"] = idx_b3
                            pack["idx_size_bytes"] = int(idx_path.stat().st_size)
                        except OSError:
                            pass
                packs.append(pack)
            return packs

        def _handle_slice_virtual_publish(self, opts: dict[str, Any]) -> None:
            mission_name = str(opts.get("mission_name") or "NoSignalMaps Mission").strip() or "NoSignalMaps Mission"
            packs = self._collect_virtual_packs(opts)
            if not packs:
                self._send_json(
                    404,
                    {
                        "error": "No matching regional packs found for virtual manifest publish.",
                        "code": "NO_MATCHING_PACKS",
                    },
                )
                return

            pace_pins = _normalize_pace_locations(opts.get("locations"))
            query_bbox = _extract_bbox(opts)
            if pace_pins is not None:
                aoi: dict[str, Any] = {"mode": "pace_bullseye", "pace_locations": pace_pins}
                if query_bbox is not None:
                    aoi["bounds"] = query_bbox
            elif query_bbox is not None:
                aoi = {"mode": "polygon", "bounds": query_bbox}
            else:
                aoi = {"mode": "full_pack"}

            manifest = build_mission_manifest(
                mission_name=mission_name,
                aoi=aoi,
                packs=packs,
                expires_at=opts.get("expires_at") if isinstance(opts.get("expires_at"), str) else None,
            )
            status, pub = self._publish_manifest_to_mesh(manifest)
            if status >= 400:
                self._send_json(status, pub)
                return
            self._send_json(
                200,
                {
                    "status": "published",
                    "mode": "virtual",
                    "manifest_root": pub["manifest_root"],
                    "manifest_uri": pub["manifest_uri"],
                    "qr_uri": pub["qr_uri"],
                    "qr_mode": pub["qr_mode"],
                    "qr_bytes": pub["qr_bytes"],
                    "drop_url": pub["drop_url"],
                    "manifest": pub["manifest"],
                },
            )

        def _handle_slice(self) -> None:
            try:
                qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                body = self._read_json_body()
                opts = body if isinstance(body, dict) else {}
                publish_mesh = _is_truthy_flag((qs.get("publish_mesh") or [""])[0]) or _is_truthy_flag(
                    opts.get("publish_mesh")
                )
                is_virtual = opts.get("mode") == "virtual" or opts.get("virtual") is True
                if publish_mesh and is_virtual:
                    self._handle_slice_virtual_publish(opts)
                    return

                with tempfile.TemporaryDirectory(prefix="terrazim_api_slice_") as tmp:
                    out_zip = Path(tmp) / "mission.zip"
                    res = self._slice_from_body(body, out_zip)
                    zip_bytes = out_zip.read_bytes()

                    filename = f"terrazim_{res['slug']}_mission.zip"
                    pub_info: dict[str, Any] | None = None
                    if publish_mesh:
                        target_dir = (
                            Path(config.downloads_dir)
                            if config.downloads_dir is not None
                            else (Path(config.cache_dir) if config.cache_dir is not None else None)
                        )
                        if target_dir is None:
                            raise ValueError(
                                "publish_mesh requires downloads_dir or cache_dir to be configured."
                            )
                        target_dir.mkdir(parents=True, exist_ok=True)
                        include_zim = bool(opts.get("include_zim", True))
                        sha_short = str(res["sha256"])[:12]
                        persisted_path: Path | None = None
                        pack_fmt = "tak_zip"
                        if include_zim:
                            with zipfile.ZipFile(out_zip, "r") as zf:
                                zim_entry = next(
                                    (n for n in zf.namelist() if n.lower().endswith(".zim")),
                                    None,
                                )
                                if zim_entry is not None:
                                    zim_bytes = zf.read(zim_entry)
                                    persisted_path = target_dir / f"terrazim_{res['slug']}_{sha_short}.zim"
                                    _atomic_write_bytes(persisted_path, zim_bytes)
                                    pack_fmt = "zim"
                        if persisted_path is None:
                            persisted_path = target_dir / f"terrazim_{res['slug']}_{sha_short}.zip"
                            _atomic_write_bytes(persisted_path, zip_bytes)
                            pack_fmt = "tak_zip"

                        b3_root, _ = blake3_file(persisted_path)
                        pace_pins = _normalize_pace_locations(opts.get("locations"))
                        bounds = res.get("bounds")
                        if pace_pins is not None:
                            aoi: dict[str, Any] = {"mode": "pace_bullseye", "pace_locations": pace_pins}
                        else:
                            aoi = {"mode": "polygon"}
                        if isinstance(bounds, (list, tuple)) and len(bounds) == 4:
                            aoi["bounds"] = [float(x) for x in bounds]

                        mission_name = (
                            str(opts.get("mission_name") or res.get("mission_name") or "NoSignalMaps Mission").strip()
                            or "NoSignalMaps Mission"
                        )
                        manifest = build_mission_manifest(
                            mission_name=mission_name,
                            aoi=aoi,
                            packs=[
                                {
                                    "filename": persisted_path.name,
                                    "layer": "mission_slice",
                                    "format": pack_fmt,
                                    "blake3_root": b3_root,
                                    "size_bytes": int(persisted_path.stat().st_size),
                                    "required": True,
                                }
                            ],
                            expires_at=opts.get("expires_at") if isinstance(opts.get("expires_at"), str) else None,
                        )
                        pub_status, pub_data = self._publish_manifest_to_mesh(manifest)
                        if pub_status >= 400:
                            tracker.record_slice_built(len(zip_bytes))
                            self._record_slice_transfer(filename, len(zip_bytes))
                            self._send_json(pub_status, pub_data)
                            return
                        pub_info = pub_data

                tracker.record_slice_built(len(zip_bytes))
                self._record_slice_transfer(filename, len(zip_bytes))
                if pub_info is not None:
                    accept_hdr = str(self.headers.get("Accept") or "").lower()
                    if "application/zip" not in accept_hdr:
                        self._send_json(
                            200,
                            {
                                "status": "published",
                                "mode": "sliced",
                                "manifest_root": pub_info["manifest_root"],
                                "manifest_uri": pub_info["manifest_uri"],
                                "qr_uri": pub_info["qr_uri"],
                                "qr_mode": pub_info["qr_mode"],
                                "qr_bytes": pub_info["qr_bytes"],
                                "drop_url": pub_info["drop_url"],
                                "manifest": pub_info["manifest"],
                            },
                        )
                        return

                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(zip_bytes)))
                self.send_header("X-TerraZIM-Tiles", str(res["tile_count"]))
                self.send_header("X-TerraZIM-Zim-Bytes", str(res["zim_bytes"]))
                self.send_header("X-TerraZIM-Mbtiles-Bytes", str(res["mbtiles_bytes"]))
                self.send_header("X-TerraZIM-Sha256", str(res["sha256"]))
                if pub_info is not None:
                    self.send_header("X-NoSignal-Manifest-Root", str(pub_info["manifest_root"]))
                    self.send_header("X-NoSignal-Qr-Uri", str(pub_info["qr_uri"]))
                    self.send_header("X-NoSignal-Drop-Url", str(pub_info["drop_url"]))
                self.end_headers()
                self.wfile.write(zip_bytes)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Slice failed")
                self._send_json(500, {"error": f"Internal error: {exc}"})

        def _parse_garmin_params(self, body: dict[str, Any] | list[Any]) -> tuple[Any, dict[str, Any]]:
            opts = body if isinstance(body, dict) else {}
            bbox_raw = _extract_geometry_payload(body)
            zoom_raw = opts.get("zoom")
            if zoom_raw is None:
                zoom_raw = opts.get("requested_zoom")
            if zoom_raw is None:
                zoom_raw = opts.get("max_zoom")

            params: dict[str, Any] = {
                "profile": opts.get("profile", "watch"),
                "mode": opts.get("mode", "hillshade"),
                "requested_zoom": zoom_raw,
                "draw_order": opts.get("draw_order", GARMIN_DEFAULT_DRAW_ORDER),
                "tile_px": opts.get("tile_px", GARMIN_DEFAULT_TILE_PX),
                "jpeg_quality": opts.get("jpeg_quality", opts.get("quality", GARMIN_DEFAULT_JPEG_QUALITY)),
                "mission_name": str(
                    opts.get("mission_name") or opts.get("name") or "NoSignalMaps Garmin Custom Map"
                ).strip()
                or "NoSignalMaps Garmin Custom Map",
                "sun_azimuth": float(opts.get("sun_azimuth", 315.0)),
                "sun_elevation": float(opts.get("sun_elevation", 35.0)),
                "exaggeration": float(opts.get("exaggeration", 2.0)),
            }
            archive_id = opts.get("zim_id") or opts.get("archive")
            zim_path: Path | None = None
            if archive_id:
                zim_path = _resolve_archive_by_id(config, str(archive_id))
                if zim_path is None:
                    raise FileNotFoundError(f"Archive not found: {archive_id}")
            params["zim_path"] = zim_path

            try:
                poly = parse_mission_geometry(bbox_raw)
                tdir, _, _ = _resolve_tiles_context(poly, config)
            except Exception:
                tdir = Path(config.tiles_dir)
            params["tiles_dir"] = tdir
            return bbox_raw, params

        def _handle_garmin_kmz_estimate(self) -> None:
            try:
                body = self._read_json_body()
                bbox_raw, p = self._parse_garmin_params(body)
                est = estimate_garmin_kmz(
                    bbox_raw,
                    profile=p["profile"],
                    mode=p["mode"],
                    requested_zoom=p["requested_zoom"],
                    draw_order=p["draw_order"],
                    tile_px=p["tile_px"],
                    jpeg_quality=p["jpeg_quality"],
                    tiles_dir=p["tiles_dir"],
                    zim_path=p["zim_path"],
                )
                self._send_json(200, est)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Garmin KMZ estimate failed")
                self._send_json(500, {"error": f"Internal error: {exc}"})

        def _handle_garmin_kmz_export(self) -> None:
            try:
                body = self._read_json_body()
                bbox_raw, p = self._parse_garmin_params(body)
                res = export_garmin_kmz(
                    bbox_raw,
                    output_path=None,
                    profile=p["profile"],
                    mode=p["mode"],
                    requested_zoom=p["requested_zoom"],
                    draw_order=p["draw_order"],
                    tile_px=p["tile_px"],
                    jpeg_quality=p["jpeg_quality"],
                    mission_name=p["mission_name"],
                    tiles_dir=p["tiles_dir"],
                    zim_path=p["zim_path"],
                    sun_azimuth=p["sun_azimuth"],
                    sun_elevation=p["sun_elevation"],
                    exaggeration=p["exaggeration"],
                )
                kmz_bytes: bytes = res["kmz_bytes"]
                filename = f"nosignal_garmin_{res['profile']}_{res['mode']}_z{res['effective_zoom']}.kmz"
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", GARMIN_KMZ_CONTENT_TYPE)
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(kmz_bytes)))
                self.send_header("X-NoSignal-Garmin-Tiles", str(res["tile_count"]))
                self.send_header("X-NoSignal-Garmin-Zoom", str(res["effective_zoom"]))
                self.send_header("X-NoSignal-Garmin-Profile", str(res["profile"]))
                self.end_headers()
                self.wfile.write(kmz_bytes)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Garmin KMZ export failed")
                self._send_json(500, {"error": f"Internal error: {exc}"})

        def _handle_push_tak(self) -> None:
            tak_cfg = TakServerConfig.from_env()
            if tak_cfg is None:
                self._send_json(
                    501,
                    {
                        "error": "TAK Server integration is not configured (TAK_SERVER_URL is unset).",
                        "required_env": ["TAK_SERVER_URL"],
                        "optional_env": [
                            "TAK_CLIENT_CERT",
                            "TAK_CLIENT_KEY",
                            "TAK_CA_CERT",
                            "TAK_VERIFY_SSL",
                        ],
                        "instructions": (
                            "Set TAK_SERVER_URL (e.g. https://tak.example.org:8443) and optional client mTLS "
                            "credentials (TAK_CLIENT_CERT, TAK_CLIENT_KEY, TAK_CA_CERT) in the environment "
                            "before starting the TerraZIM Mission API server."
                        ),
                    },
                )
                return

            try:
                body = self._read_json_body()
                opts = body if isinstance(body, dict) else {}
                mission_name = str(opts.get("mission_name") or "TerraZIM Mission").strip() or "TerraZIM Mission"
                creator_uid = str(opts.get("creator_uid") or "terrazim-slicer").strip() or "terrazim-slicer"

                with tempfile.TemporaryDirectory(prefix="terrazim_api_tak_") as tmp:
                    out_zip = Path(tmp) / f"terrazim_{mission_name.lower().replace(' ', '_')}.zip"
                    res = self._slice_from_body(body, out_zip)
                    client = TakMartiClient(tak_cfg)
                    pub = client.publish_mission_package(
                        out_zip,
                        mission_name=mission_name,
                        creator_uid=creator_uid,
                    )
                pub["slice"] = {
                    "tile_count": res["tile_count"],
                    "sha256": res["sha256"],
                    "size_bytes": res["size_bytes"],
                }
                self._send_json(200, pub)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                logger.exception("TAK push failed")
                self._send_json(502, {"error": f"TAK Server upload failed: {exc}"})

    return MissionAPIHandler


def _parse_ipv6_host(host: str) -> ipaddress.IPv6Address | None:
    clean = host.strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    if "%" in clean:
        clean = clean.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return None
    return addr if isinstance(addr, ipaddress.IPv6Address) else None


class _MissionThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[http.server.BaseHTTPRequestHandler],
        *,
        mesh_service: MeshNodeService | None = None,
        owns_mesh_service: bool = False,
    ) -> None:
        host, port = server_address
        clean_host = host.strip()[1:-1] if host.strip().startswith("[") and host.strip().endswith("]") else host.strip()
        ipv6_addr = _parse_ipv6_host(clean_host)
        if ipv6_addr is not None:
            self.address_family = socket.AF_INET6
        self._bind_ipv6_unspecified = ipv6_addr is not None and ipv6_addr.is_unspecified
        self.mesh_service = mesh_service
        self._owns_mesh_service = owns_mesh_service
        super().__init__((clean_host, port), RequestHandlerClass)

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6 and self._bind_ipv6_unspecified:
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
        super().server_bind()

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            if self._owns_mesh_service and self.mesh_service is not None:
                self.mesh_service.close()


def create_mission_server(
    host: str = "0.0.0.0",
    port: int = 8092,
    config: MissionServerConfig | None = None,
) -> http.server.ThreadingHTTPServer:
    """Instantiate a ``ThreadingHTTPServer`` for the TerraZIM Mission API."""
    cfg = config or MissionServerConfig()
    upstream_node_url = _normalize_node_url(cfg.openmapzim_node_url)
    mesh_service: MeshNodeService | None = None
    owns_mesh_service = False
    if upstream_node_url is None:
        resolved_state = (
            Path(cfg.mesh_state_dir)
            if cfg.mesh_state_dir is not None
            else (Path(cfg.cache_dir) / "mesh-state" if cfg.cache_dir is not None else None)
        )
        mesh_service = MeshNodeService(
            downloads_dir=cfg.downloads_dir,
            regions_root=cfg.regions_root,
            cache_dir=cfg.cache_dir,
            state_dir=resolved_state,
            service_name="terrazim-slicer",
        )
        owns_mesh_service = True

    tracker = SlicerMetricsTracker(cfg)
    handler_cls = make_mission_handler(
        cfg,
        mesh_service=mesh_service,
        metrics_tracker=tracker,
    )
    return _MissionThreadingHTTPServer(
        (host, port),
        handler_cls,
        mesh_service=mesh_service,
        owns_mesh_service=owns_mesh_service,
    )


def run_mission_server(
    host: str = "0.0.0.0",
    port: int = 8092,
    *,
    tiles_dir: Path | None = None,
    pois_geojson_path: Path | None = None,
    viewer_dir: Path | None = None,
    regions_root: Path | None = None,
    downloads_dir: Path | None = None,
    cache_dir: Path | None = None,
    max_tiles: int = MAX_SLICE_TILES,
    max_bullseye_tiles: int | None = None,
    workers: int = 2,
    openmapzim_node_url: str | None = None,
    mesh_state_dir: Path | None = None,
) -> None:
    """Start the blocking ``ThreadingHTTPServer`` loop."""
    resolved_tiles = Path(tiles_dir or os.environ.get("TERRAZIM_TILES_DIR") or PILOT_TILES_DIR)
    env_pois = os.environ.get("TERRAZIM_POIS_GEOJSON")
    resolved_pois = Path(pois_geojson_path or env_pois) if (pois_geojson_path or env_pois) else None
    env_viewer = os.environ.get("TERRAZIM_VIEWER_DIR")
    resolved_viewer = Path(viewer_dir or env_viewer) if (viewer_dir or env_viewer) else None
    env_regions = os.environ.get("TERRAZIM_REGIONS_ROOT")
    resolved_regions = Path(regions_root or env_regions) if (regions_root or env_regions) else None
    env_downloads = os.environ.get("TERRAZIM_DOWNLOADS_DIR")
    resolved_downloads = Path(downloads_dir or env_downloads) if (downloads_dir or env_downloads) else None
    env_cache = os.environ.get("TERRAZIM_CACHE_DIR")
    resolved_cache = Path(cache_dir or env_cache) if (cache_dir or env_cache) else None
    resolved_node_url = _normalize_node_url(
        openmapzim_node_url if openmapzim_node_url is not None else os.environ.get("OPENMAPZIM_NODE_URL")
    )
    env_mesh_state = os.environ.get("TERRAZIM_MESH_STATE_DIR") or os.environ.get("OPENMAPZIM_STATE_DIR")
    resolved_mesh_state = Path(mesh_state_dir or env_mesh_state) if (mesh_state_dir or env_mesh_state) else None
    resolved_bullseye_max = (
        int(max_bullseye_tiles)
        if max_bullseye_tiles is not None
        else int(os.environ.get("TERRAZIM_MAX_BULLSEYE_TILES", str(MAX_BULLSEYE_TILES)))
    )

    if resolved_viewer is None:
        if (resolved_tiles.parent / "index.html").exists():
            resolved_viewer = resolved_tiles.parent
        elif (VIEWER_DIR / "dist" / "index.html").exists():
            resolved_viewer = VIEWER_DIR / "dist"
        elif (PILOT_DIST_DIR / "index.html").exists():
            resolved_viewer = PILOT_DIST_DIR

    cfg = MissionServerConfig(
        tiles_dir=resolved_tiles,
        pois_geojson_path=resolved_pois,
        viewer_dir=resolved_viewer,
        regions_root=resolved_regions,
        downloads_dir=resolved_downloads,
        cache_dir=resolved_cache,
        max_tiles=max_tiles,
        max_bullseye_tiles=resolved_bullseye_max,
        workers=workers,
        openmapzim_node_url=resolved_node_url,
        mesh_state_dir=resolved_mesh_state,
    )
    server = create_mission_server(host=host, port=port, config=cfg)
    logger.info(
        "TerraZIM Mission API listening on http://%s:%d (tiles=%s, mesh_mode=%s)",
        host,
        port,
        resolved_tiles,
        f"paired:{resolved_node_url}" if resolved_node_url else "embedded",
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="TerraZIM Mission Slicer & TAK HTTP API server")
    parser.add_argument("--host", default=os.environ.get("TERRAZIM_MISSION_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("TERRAZIM_MISSION_PORT", "8092")))
    parser.add_argument("--tiles-dir", type=Path, default=None)
    parser.add_argument("--pois-geojson", type=Path, default=None)
    parser.add_argument("--viewer-dir", type=Path, default=None)
    parser.add_argument("--regions-root", type=Path, default=None)
    parser.add_argument("--downloads-dir", type=Path, default=None)
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--max-tiles", type=int, default=int(os.environ.get("TERRAZIM_MAX_TILES", str(MAX_SLICE_TILES))))
    parser.add_argument(
        "--max-bullseye-tiles",
        type=int,
        default=int(os.environ.get("TERRAZIM_MAX_BULLSEYE_TILES", str(MAX_BULLSEYE_TILES))),
    )
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--openmapzim-node-url", default=os.environ.get("OPENMAPZIM_NODE_URL"))
    parser.add_argument("--mesh-state-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    run_mission_server(
        host=args.host,
        port=args.port,
        tiles_dir=args.tiles_dir,
        pois_geojson_path=args.pois_geojson,
        viewer_dir=args.viewer_dir,
        regions_root=args.regions_root,
        downloads_dir=args.downloads_dir,
        cache_dir=args.cache_dir,
        max_tiles=args.max_tiles,
        max_bullseye_tiles=args.max_bullseye_tiles,
        workers=args.workers,
        openmapzim_node_url=args.openmapzim_node_url,
        mesh_state_dir=args.mesh_state_dir,
    )


if __name__ == "__main__":
    main()
