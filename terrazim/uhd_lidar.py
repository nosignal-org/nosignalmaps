"""Modular USGS 3DEP 1m bare-earth LiDAR UHD Terrain-RGB overlay pipeline.

Implements the canonical 27-pack registry, strict 1m-only source validation,
pre-flight static GeoTIFF manifest generation, deterministic chunking & sharding,
lossless WebP (method=6, quality=100) encoding, dual BLAKE3/SHA-256 atomic chunk
checkpointing with preemption-safe resume, and deterministic data-only ZIM assembly.
"""

from __future__ import annotations

import atexit
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import tarfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import blake3
import mercantile
import numpy as np
import rasterio
import requests
from libzim.reader import Archive
from PIL import Image
from rasterio.enums import Resampling
from shapely.geometry import box

from terrazim.fetch.dem import GDAL_VSICURL_ENV, NODATA_ELEV, fetch_and_clip_geotiff
from terrazim.fetch.region_dem import (
    DATASET_USGS_1M,
    TNM_PRODUCTS_URL,
    deduplicate_tnm_items,
    discover_usgs_tnm_products,
)
from terrazim.tiles.chunked_builder import (
    _atomic_write_json,
    _safe_extract_checkpoint_tar,
    assign_tiles_to_chunks,
    compute_buf_max_slope_deg,
    split_bbox_into_chunks,
)
from terrazim.tiles.terrain_rgb import (
    BUF,
    HALO,
    LAND_MAX_ELEV,
    LAND_MIN_ELEV,
    TERRAIN_OFFSET,
    TERRAIN_STEP,
    TILE_SIZE,
    _fill_border_nodata,
    _halo_window_3857,
    clear_raster_cache,
    composite_sources_into_buffer,
    decode_terrain_rgb,
    encode_terrain_rgb,
)
from terrazim.zim.pack import ZimMetadata, pack_zim_archive
from terrazim.zim.zim_index import build_zim_spatial_index

logger = logging.getLogger(__name__)

CHUNK_MANIFEST_SCHEMA = "nosignal.uhd-chunk-manifest.v1"
SOURCE_MANIFEST_SCHEMA = "nosignal.uhd-source-manifest.v1"
PACK_MANIFEST_SCHEMA = "nosignal.uhd-pack-manifest.v1"

DEFAULT_CHUNK_DEG = 0.15
DEFAULT_SLOPE_DEG = 8.0
DEFAULT_WEBP_METHOD = 6
DEFAULT_WEBP_QUALITY = 100
DEFAULT_VALID_FRACTION = 0.99

# Hard-reject patterns for non-1m DEM sources inside UHD z16-z17 packs
_FORBIDDEN_SOURCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"copernicus[-_]?dem[-_]?30", re.IGNORECASE),
    re.compile(r"copernicus_dsm_cog_10", re.IGNORECASE),
    re.compile(r"/elevation/13/", re.IGNORECASE),
    re.compile(r"usgs_13_", re.IGNORECASE),
    re.compile(r"ned\s*1/3", re.IGNORECASE),
    re.compile(r"ifsar", re.IGNORECASE),
    re.compile(r"/elevation/5/", re.IGNORECASE),
)

# Tuned GDAL/HTTP environment for parallel UHD worker processes
UHD_GDAL_ENV: dict[str, str] = {
    **GDAL_VSICURL_ENV,
    "GDAL_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": os.environ.get("UHD_VSI_CACHE_SIZE", "16777216"),
    "CPL_VSIL_CURL_CACHE_SIZE": os.environ.get("UHD_CURL_CACHE_SIZE", "67108864"),
    "GDAL_HTTP_MULTIPLEX": "YES",
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
    "GDAL_HTTP_TIMEOUT": "45",
    "GDAL_HTTP_MAX_RETRY": "6",
    "GDAL_HTTP_RETRY_DELAY": "3",
    "GDAL_HTTP_TCP_KEEPALIVE": "YES",
}


@dataclass(frozen=True)
class UhdPackSpec:
    """Canonical specification for a modular USGS 3DEP 1m LiDAR UHD overlay ZIM."""

    id: str
    title: str
    description: str
    group: str
    boxes: tuple[tuple[float, float, float, float], ...]
    zooms: tuple[int, ...]
    parent_states: tuple[str, ...]
    rec_shards: int = 1
    full_shards: int = 1
    slope_deg: float = DEFAULT_SLOPE_DEG
    deferred: bool = False
    deferred_reason: str = ""

    @property
    def zim_name(self) -> str:
        return f"nosignal_terrain_uhd_{self.id}.zim"

    @property
    def idx_name(self) -> str:
        return f"{self.zim_name}.idx"

    @property
    def max_zoom(self) -> int:
        return max(self.zooms)

    @property
    def min_zoom(self) -> int:
        return min(self.zooms)

    @property
    def envelope_bbox(self) -> tuple[float, float, float, float]:
        return (
            min(b[0] for b in self.boxes),
            min(b[1] for b in self.boxes),
            max(b[2] for b in self.boxes),
            max(b[3] for b in self.boxes),
        )


def _mk(
    pid: str,
    title: str,
    desc: str,
    group: str,
    boxes: list[tuple[float, float, float, float]],
    tier: str,
    parents: list[str],
    rec_shards: int,
    full_shards: int,
    *,
    deferred: bool = False,
    deferred_reason: str = "",
) -> UhdPackSpec:
    zooms = (16, 17) if tier == "z16+z17" else (16,)
    assert 1 <= len(title) <= 30, f"{pid} title len {len(title)} > 30: {title!r}"
    assert 1 <= len(desc) <= 80, f"{pid} desc len {len(desc)} > 80: {desc!r}"
    return UhdPackSpec(
        id=pid,
        title=title,
        description=desc,
        group=group,
        boxes=tuple(boxes),
        zooms=zooms,
        parent_states=tuple(parents),
        rec_shards=rec_shards,
        full_shards=full_shards,
        deferred=deferred,
        deferred_reason=deferred_reason,
    )


_ALL_UHD_SPECS: tuple[UhdPackSpec, ...] = (
    # Group 1 — Original 10 Targets
    _mk(
        "hi_all",
        "UHD 1m LiDAR: Hawaii",
        "USGS 3DEP 1m bare-earth LiDAR z16-z17 overlay for main Hawaiian Islands.",
        "Original Targets",
        [(-160.3, 18.85, -154.75, 22.3)],
        "z16+z17",
        ["us-hi"],
        2,
        2,
    ),
    _mk(
        "smokies_pisgah",
        "UHD 1m: Smokies & Pisgah",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for GSMNP, Pisgah & Blue Ridge.",
        "Original Targets",
        [(-84.1, 35.1, -82.1, 36.15)],
        "z16+z17",
        ["us-nc", "us-tn"],
        3,
        3,
    ),
    _mk(
        "ozarks_ouachitas",
        "UHD 1m: Ozarks & Ouachitas",
        "USGS 3DEP 1m LiDAR z16 overlay for Ozarks, Buffalo River & Ouachitas.",
        "Original Targets",
        [(-94.6, 34.3, -91.8, 36.7)],
        "z16",
        ["us-ar", "us-mo"],
        2,
        6,
    ),
    _mk(
        "pnw_cascades_olympics",
        "UHD 1m: Cascades & Olympics",
        "USGS 3DEP 1m LiDAR z16 overlay for WA Cascades & Olympic Peninsula.",
        "Original Targets",
        [(-124.75, 47.4, -123.0, 48.2), (-122.4, 45.8, -120.2, 49.0)],
        "z16",
        ["us-wa"],
        3,
        8,
    ),
    _mk(
        "rockies_front_range",
        "UHD 1m: CO Front Range",
        "USGS 3DEP 1m LiDAR z16 overlay for Colorado Front Range & Indian Peaks.",
        "Original Targets",
        [(-105.9, 39.5, -105.15, 40.55)],
        "z16",
        ["us-co"],
        1,
        1,
    ),
    _mk(
        "rockies_tetons_yellowstone",
        "UHD 1m: Tetons & S Yellowstone",
        "USGS 3DEP 1m LiDAR z16 overlay for Grand Tetons & South Yellowstone.",
        "Original Targets",
        [(-111.1, 43.35, -110.0, 44.65)],
        "z16",
        ["us-wy"],
        1,
        2,
    ),
    _mk(
        "rockies_wasatch",
        "UHD 1m: Wasatch Range",
        "USGS 3DEP 1m LiDAR z16 overlay for Utah Wasatch Range backcountry.",
        "Original Targets",
        [(-111.95, 40.25, -111.3, 41.05)],
        "z16",
        ["us-ut"],
        1,
        1,
    ),
    _mk(
        "ca_yosemite",
        "UHD 1m: Yosemite NP",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Yosemite Valley & high country.",
        "Original Targets",
        [(-119.9, 37.5, -119.2, 38.18)],
        "z16+z17",
        ["us-ca"],
        1,
        1,
    ),
    _mk(
        "ut_zion_bryce",
        "UHD 1m: Zion & Bryce",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Zion & Bryce Canyon National Parks.",
        "Original Targets",
        [(-113.2, 37.1, -112.05, 37.75)],
        "z16+z17",
        ["us-ut"],
        2,
        1,
    ),
    _mk(
        "ut_moab_canyonlands",
        "UHD 1m: Moab & Canyonlands",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Moab, Arches & Canyonlands.",
        "Original Targets",
        [(-110.15, 38.05, -109.15, 38.9)],
        "z16+z17",
        ["us-ut"],
        2,
        1,
    ),
    # Group 2 — East & Midwest Dense Canopy
    _mk(
        "nh_white_mtns",
        "UHD 1m: White Mountains NH",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for White Mtns & Presidential Range.",
        "East & Midwest Canopy",
        [(-71.85, 43.85, -70.95, 44.55)],
        "z16+z17",
        ["us-nh-vt-me"],
        2,
        1,
    ),
    _mk(
        "me_katahdin_acadia",
        "UHD 1m: Katahdin & Acadia",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Baxter/Katahdin & Acadia NP.",
        "East & Midwest Canopy",
        [(-69.25, 45.75, -68.7, 46.2), (-68.45, 44.2, -68.1, 44.48)],
        "z16+z17",
        ["us-nh-vt-me"],
        1,
        1,
    ),
    _mk(
        "wv_nrg_monongahela",
        "UHD 1m: WV Gorge & Monongahela",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for New River Gorge, Seneca & Dolly Sods.",
        "East & Midwest Canopy",
        [(-81.2, 37.7, -79.2, 39.15)],
        "z16+z17",
        ["us-wv", "us-va"],
        5,
        4,
    ),
    _mk(
        "ny_adk_catskills",
        "UHD 1m: ADK & Catskills",
        "USGS 3DEP 1m LiDAR z16 overlay for Adirondack High Peaks & Catskills.",
        "East & Midwest Canopy",
        [(-74.45, 43.95, -73.6, 44.45), (-74.65, 41.9, -74.0, 42.35)],
        "z16",
        ["us-ny"],
        1,
        1,
    ),
    _mk(
        "ky_tn_rrg_bsf",
        "UHD 1m: Red River & BSF",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Red River Gorge & Big South Fork.",
        "East & Midwest Canopy",
        [(-83.8, 37.65, -83.45, 37.9), (-84.9, 36.25, -84.4, 36.75)],
        "z16+z17",
        ["us-ky", "us-tn"],
        1,
        1,
    ),
    _mk(
        "va_shenandoah",
        "UHD 1m: Shenandoah & GWNF",
        "USGS 3DEP 1m LiDAR z16 overlay for Shenandoah NP & GW/Jefferson NF.",
        "East & Midwest Canopy",
        [(-79.6, 37.5, -78.05, 38.95)],
        "z16",
        ["us-va", "us-wv"],
        1,
        3,
    ),
    _mk(
        "midwest_driftless_up",
        "UHD 1m: Driftless & MI UP",
        "USGS 3DEP 1m LiDAR z16 overlay for Driftless Area, Porcupine & Pictured Rocks.",
        "East & Midwest Canopy",
        [
            (-91.65, 42.9, -90.4, 44.1),
            (-90.05, 46.65, -89.5, 46.88),
            (-86.7, 46.38, -86.0, 46.68),
        ],
        "z16",
        ["us-wi", "us-ia", "us-mn", "us-mi"],
        1,
        2,
    ),
    # Group 3 — Canyons, Deserts & Overland
    _mk(
        "az_grand_canyon_sedona",
        "UHD 1m: Grand Canyon & Sedona",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Grand Canyon corridor & Sedona.",
        "Canyons & Overland",
        [(-112.7, 35.95, -111.75, 36.45), (-112.0, 34.7, -111.6, 35.05)],
        "z16+z17",
        ["us-az"],
        1,
        1,
    ),
    _mk(
        "ut_escalante_swell",
        "UHD 1m: Escalante & Swell",
        "USGS 3DEP 1m LiDAR z16 overlay for Escalante, Capitol Reef & San Rafael.",
        "Canyons & Overland",
        [(-111.8, 37.2, -110.4, 39.2)],
        "z16",
        ["us-ut"],
        1,
        3,
    ),
    _mk(
        "co_san_juans",
        "UHD 1m: CO San Juans",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for San Juans & Alpine Loop 4x4 roads.",
        "Canyons & Overland",
        [(-108.15, 37.55, -107.15, 38.2)],
        "z16+z17",
        ["us-co"],
        2,
        1,
    ),
    _mk(
        "tx_big_bend_guadalupe",
        "UHD 1m: Big Bend & Guadalupe",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Big Bend NP & Guadalupe Mtns.",
        "Canyons & Overland",
        [(-103.85, 29.05, -102.85, 29.65), (-105.05, 31.75, -104.65, 32.05)],
        "z16+z17",
        ["us-tx-west", "us-nm"],
        1,
        1,
    ),
    _mk(
        "sd_black_hills_badlands",
        "UHD 1m: Black Hills & Badlands",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Black Hills & Badlands NP.",
        "Canyons & Overland",
        [(-104.1, 43.45, -101.85, 44.5)],
        "z16+z17",
        ["us-sd"],
        4,
        3,
    ),
    # Group 4 — Western Alpine, Volcanic, Coastal & Deferred AK
    _mk(
        "ca_sierra_core",
        "UHD 1m: Sierra Nevada Core",
        "USGS 3DEP 1m LiDAR z16 overlay for Tahoe/Rubicon & Sequoia-Kings/Whitney.",
        "West Alpine & Coastal",
        [(-120.45, 38.75, -119.85, 39.35), (-119.0, 36.35, -118.1, 37.35)],
        "z16",
        ["us-ca", "us-nv"],
        1,
        2,
    ),
    _mk(
        "or_gorge_hood_crater",
        "UHD 1m: Gorge, Hood & Crater",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Columbia Gorge, Mt. Hood & Crater.",
        "West Alpine & Coastal",
        [(-122.4, 45.2, -121.4, 45.75), (-122.3, 42.8, -121.65, 44.3)],
        "z16+z17",
        ["us-or", "us-wa"],
        2,
        2,
    ),
    _mk(
        "ca_big_sur_lost_coast",
        "UHD 1m: Big Sur & Lost Coast",
        "USGS 3DEP 1m LiDAR z16-z17 overlay for Big Sur/Ventana & Lost Coast.",
        "West Alpine & Coastal",
        [(-121.95, 35.8, -121.3, 36.45), (-124.4, 39.95, -123.95, 40.4)],
        "z16+z17",
        ["us-ca"],
        1,
        1,
    ),
    _mk(
        "id_sawtooth_hells",
        "UHD 1m: Sawtooth & Hells Cyn",
        "USGS 3DEP 1m LiDAR z16 overlay for Sawtooth Range & Hells Canyon.",
        "West Alpine & Coastal",
        [(-115.25, 43.8, -114.6, 44.35), (-117.1, 44.85, -116.4, 45.95)],
        "z16",
        ["us-id", "us-or"],
        1,
        2,
    ),
    _mk(
        "mt_glacier_beartooth",
        "UHD 1m: Glacier & Beartooth",
        "USGS 3DEP 1m LiDAR z16 overlay for Glacier NP & Beartooth Pass.",
        "West Alpine & Coastal",
        [(-114.48, 48.23, -113.24, 49.0), (-110.15, 44.75, -109.1, 45.35)],
        "z16",
        ["us-mt", "us-wy"],
        1,
        3,
    ),
    _mk(
        "ak_chugach_juneau",
        "UHD 1m: Chugach & Juneau AK",
        "Deferred Phase 2: 0 staged 1m DEMs; 8,330 raw LPC point clouds available.",
        "West Alpine & Coastal",
        [(-150.3, 60.5, -148.5, 61.9), (-135.0, 58.15, -134.0, 58.65)],
        "z16+z17",
        ["us-ak-southcentral", "us-ak-southeast"],
        0,
        0,
        deferred=True,
        deferred_reason="0 staged USGS 3DEP 1m GeoTIFF DEMs; 8,330 raw LPC tiles require PDAL Phase 2.",
    ),
)

UHD_PACKS: dict[str, UhdPackSpec] = {s.id: s for s in _ALL_UHD_SPECS if not s.deferred}
DEFERRED_UHD_PACKS: dict[str, UhdPackSpec] = {s.id: s for s in _ALL_UHD_SPECS if s.deferred}


def get_uhd_pack(pack_id: str) -> UhdPackSpec:
    if pack_id in DEFERRED_UHD_PACKS:
        raise ValueError(
            f"UHD pack {pack_id!r} is deferred: {DEFERRED_UHD_PACKS[pack_id].deferred_reason}"
        )
    if pack_id not in UHD_PACKS:
        avail = ", ".join(sorted(UHD_PACKS))
        raise KeyError(f"Unknown UHD pack {pack_id!r}. Available: {avail}")
    return UHD_PACKS[pack_id]


def assert_1m_only_sources(sources: list[str | Path]) -> None:
    """Hard-reject any non-1m DEM source (Copernicus 30m, USGS 10m NED, 5m IfSAR)."""
    for src in sources:
        s = str(src)
        for pat in _FORBIDDEN_SOURCE_PATTERNS:
            if pat.search(s):
                raise ValueError(
                    f"Strict 1m-only source invariant violated: non-1m DEM source rejected: {s!r}"
                )


def _hashes_of_file(path: Path) -> tuple[str, str]:
    b3 = blake3.blake3()
    s256 = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(4 * 1024 * 1024)
            if not chunk:
                break
            b3.update(chunk)
            s256.update(chunk)
    return b3.hexdigest(), s256.hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _bboxes_intersect(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _extract_item_bbox(item: dict[str, Any]) -> tuple[float, float, float, float] | None:
    bb = item.get("boundingBox") or {}
    if all(k in bb for k in ("minX", "minY", "maxX", "maxY")):
        return (float(bb["minX"]), float(bb["minY"]), float(bb["maxX"]), float(bb["maxY"]))
    return None


def _extract_item_url(item: dict[str, Any]) -> str | None:
    url = item.get("downloadURL") or item.get("url")
    if not url and isinstance(item.get("urls"), dict):
        url = item["urls"].get("GeoTIFF") or next(iter(item["urls"].values()), None)
    if isinstance(url, str) and url.strip():
        return url.strip()
    return None


def _query_tnm_1m_all_pages(bbox: tuple[float, float, float, float]) -> list[dict[str, Any]]:
    w, s, e, n = bbox
    page_size = 100
    offset = 0
    total: int | None = None
    items: list[dict[str, Any]] = []
    while True:
        payload: dict[str, Any] | None = None
        for attempt in range(5):
            try:
                r = requests.get(
                    TNM_PRODUCTS_URL,
                    params={
                        "datasets": DATASET_USGS_1M,
                        "prodFormats": "GeoTIFF",
                        "bbox": f"{w},{s},{e},{n}",
                        "max": page_size,
                        "offset": offset,
                    },
                    timeout=45,
                )
                if r.status_code in (429, 500, 502, 503, 504):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                r.raise_for_status()
                payload = r.json()
                break
            except Exception as exc:
                if attempt == 4:
                    raise RuntimeError(f"TNM query failed for bbox={bbox} offset={offset}: {exc}") from exc
                time.sleep(1.5 * (attempt + 1))
        assert payload is not None
        if total is None:
            total = int(payload.get("total") or 0)
        page = payload.get("items") or []
        if not page:
            break
        items.extend(page)
        offset += len(page)
        if offset >= total or len(page) < page_size:
            break
    return items


def build_source_manifest(pack_id: str, out_path: Path) -> dict[str, Any]:
    """Discover, deduplicate, and validate all staged USGS 3DEP 1m GeoTIFFs for `pack_id`."""
    spec = get_uhd_pack(pack_id)
    raw_items: list[dict[str, Any]] = []
    for b in spec.boxes:
        raw_items.extend(_query_tnm_1m_all_pages(b))
    dedup = deduplicate_tnm_items(raw_items, kind="1m")

    entries: list[dict[str, Any]] = []
    urls: list[str] = []
    projects: set[str] = set()
    for it in dedup:
        url = _extract_item_url(it)
        if not url:
            continue
        bb = _extract_item_bbox(it)
        if bb is None:
            continue
        urls.append(url)
        title = str(it.get("title") or "")
        parts = title.split()
        proj = " ".join(parts[5:]) if len(parts) >= 6 else ""
        if proj:
            projects.add(proj)
        entries.append(
            {
                "url": url,
                "bbox": [round(bb[0], 6), round(bb[1], 6), round(bb[2], 6), round(bb[3], 6)],
                "project": proj,
                "pub_date": str(it.get("publicationDate") or ""),
                "title": title,
            }
        )
    assert_1m_only_sources(urls)
    entries.sort(key=lambda e: e["url"])

    manifest = {
        "schema": SOURCE_MANIFEST_SCHEMA,
        "pack_id": f"nosignal_terrain_uhd_{spec.id}",
        "slug": spec.id,
        "source_policy": "usgs_3dep_1m_only",
        "boxes": [list(b) for b in spec.boxes],
        "item_count": len(entries),
        "project_count": len(projects),
        "projects": sorted(projects),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": entries,
    }
    _atomic_write_json(Path(out_path), manifest)
    return manifest


def enumerate_active_chunks(
    spec: UhdPackSpec,
    source_items: list[dict[str, Any]],
    *,
    chunk_deg: float = DEFAULT_CHUNK_DEG,
) -> list[dict[str, Any]]:
    """Return deterministic list of chunks intersecting at least one 1m GeoTIFF."""
    active: list[dict[str, Any]] = []
    for b_idx, b in enumerate(spec.boxes):
        chunks = split_bbox_into_chunks(b, chunk_deg)
        for c_idx, cb in enumerate(chunks):
            matched = [
                it
                for it in source_items
                if _bboxes_intersect(cb, tuple(it["bbox"]))  # type: ignore[arg-type]
            ]
            if not matched:
                continue
            active.append(
                {
                    "chunk_id": f"b{b_idx:02d}_c{c_idx:04d}",
                    "box_index": b_idx,
                    "box_bbox": list(b),
                    "bbox": list(cb),
                    "source_urls": [it["url"] for it in matched],
                }
            )
    return active


def _partition_chunks_for_shard(
    active_chunks: list[dict[str, Any]],
    shard_id: int,
    shard_count: int,
) -> list[dict[str, Any]]:
    if shard_count < 1:
        raise ValueError(f"shard_count must be >= 1, got {shard_count}")
    if not (0 <= shard_id < shard_count):
        raise ValueError(f"shard_id {shard_id} out of range [0, {shard_count})")
    # Sort descending by source_urls count for balanced LPT round-robin distribution
    indexed = sorted(
        enumerate(active_chunks),
        key=lambda t: (-len(t[1]["source_urls"]), t[1]["chunk_id"]),
    )
    selected = [ch for rank, (_, ch) in enumerate(indexed) if rank % shard_count == shard_id]
    selected.sort(key=lambda ch: ch["chunk_id"])
    return selected


def _verify_committed_chunk(chunk_dir: Path, chunk_id: str) -> dict[str, Any] | None:
    manifest_p = chunk_dir / f"{chunk_id}.manifest.json"
    tar_p = chunk_dir / f"{chunk_id}.tar"
    b3_p = chunk_dir / f"{chunk_id}.blake3"
    s256_p = chunk_dir / f"{chunk_id}.sha256"
    if not (manifest_p.is_file() and tar_p.is_file() and b3_p.is_file() and s256_p.is_file()):
        return None
    try:
        m = json.loads(manifest_p.read_text(encoding="utf-8"))
        if m.get("schema") != CHUNK_MANIFEST_SCHEMA or m.get("chunk_id") != chunk_id:
            return None
        art = m.get("artifact") or {}
        if tar_p.stat().st_size != int(art.get("tar_bytes", -1)) or tar_p.stat().st_size <= 0:
            return None
        expected_b3 = b3_p.read_text(encoding="utf-8").strip().split()[0].lower()
        expected_s256 = s256_p.read_text(encoding="utf-8").strip().split()[0].lower()
        if expected_b3 != str(art.get("blake3", "")).lower():
            return None
        if expected_s256 != str(art.get("sha256", "")).lower():
            return None
        actual_b3, actual_s256 = _hashes_of_file(tar_p)
        if actual_b3 != expected_b3 or actual_s256 != expected_s256:
            return None
        return m
    except Exception:
        return None


def _quarantine_chunk(chunk_dir: Path, chunk_id: str) -> None:
    for ext in (".manifest.json", ".tar", ".blake3", ".sha256"):
        p = chunk_dir / f"{chunk_id}{ext}"
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass


def _init_uhd_worker(env_overrides: dict[str, str]) -> None:
    for k, v in env_overrides.items():
        os.environ[k] = v
    clear_raster_cache()
    atexit.register(clear_raster_cache)


def _worker_render_uhd_tiles(
    args: tuple[
        list[tuple[int, int, int]],
        list[str],
        str,
        float,
        float,
        int,
        int,
    ],
) -> tuple[int, int, int, int, int, dict[str, int]]:
    """Render assigned `(z, x, y)` tiles strictly from 1m clips into lossless WebP."""
    tiles, clip_strs, out_dir_str, min_slope_deg, min_valid_frac, webp_method, webp_quality = args
    clips = [Path(p) for p in clip_strs]
    out_dir = Path(out_dir_str)

    written = 0
    total_bytes = 0
    skip_no_1m = 0
    skip_partial = 0
    skip_flat = 0
    by_zoom: dict[str, int] = {}

    try:
        for z, x, y in tiles:
            halo_bounds, dst_transform = _halo_window_3857(z, x, y)
            elev_buf, any_data = composite_sources_into_buffer(
                clips,
                halo_bounds,
                dst_transform,
                nodata=NODATA_ELEV,
                resampling=Resampling.cubic,
            )
            if not any_data:
                skip_no_1m += 1
                continue

            interior = elev_buf[HALO : HALO + TILE_SIZE, HALO : HALO + TILE_SIZE]
            valid_int = (
                np.isfinite(interior)
                & (interior != np.float32(NODATA_ELEV))
                & (interior >= np.float32(LAND_MIN_ELEV))
                & (interior <= np.float32(LAND_MAX_ELEV))
            )
            valid_frac = float(np.count_nonzero(valid_int)) / float(TILE_SIZE * TILE_SIZE)
            if valid_frac < min_valid_frac:
                skip_partial += 1
                continue

            missing = (
                (~np.isfinite(elev_buf))
                | (elev_buf == np.float32(NODATA_ELEV))
                | (elev_buf < np.float32(LAND_MIN_ELEV))
                | (elev_buf > np.float32(LAND_MAX_ELEV))
            )
            if np.any(missing):
                elev_buf = _fill_border_nodata(elev_buf, missing)
                still_missing = (~np.isfinite(elev_buf)) | (elev_buf == np.float32(NODATA_ELEV))
                if np.any(still_missing):
                    skip_partial += 1
                    continue

            if min_slope_deg > 0.0:
                tb = mercantile.bounds(x, y, z)
                center_lat = 0.5 * (tb.south + tb.north)
                if compute_buf_max_slope_deg(elev_buf, z, center_lat) < min_slope_deg:
                    skip_flat += 1
                    continue

            cropped = elev_buf[HALO : HALO + TILE_SIZE, HALO : HALO + TILE_SIZE]
            rgb = encode_terrain_rgb(cropped)
            buf = io.BytesIO()
            Image.fromarray(rgb, mode="RGB").save(
                buf,
                format="WEBP",
                lossless=True,
                quality=webp_quality,
                method=webp_method,
            )
            data = buf.getvalue()
            tp = out_dir / "tiles" / "terrain-lidar" / str(z) / str(x) / f"{y}.webp"
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_bytes(data)

            written += 1
            total_bytes += len(data)
            zk = str(z)
            by_zoom[zk] = by_zoom.get(zk, 0) + 1
    finally:
        clear_raster_cache()

    return written, total_bytes, skip_no_1m, skip_partial, skip_flat, by_zoom


def _write_deterministic_tar(tiles_root: Path, tar_path: Path) -> tuple[int, int]:
    """Write uncompressed sorted POSIX tar of `tiles/terrain-lidar/...webp` atomically."""
    rel_files = sorted(
        p.relative_to(tiles_root).as_posix()
        for p in tiles_root.rglob("*.webp")
        if p.is_file()
    )
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = tar_path.with_name(f"{tar_path.name}.tmp.{os.getpid()}")
    try:
        with tmp_path.open("wb") as raw_fh:
            with tarfile.open(fileobj=raw_fh, mode="w") as tf:
                for rel in rel_files:
                    src = tiles_root / rel
                    ti = tarfile.TarInfo(name=rel)
                    ti.size = src.stat().st_size
                    ti.mode = 0o644
                    ti.uid = 0
                    ti.gid = 0
                    ti.mtime = 0
                    with src.open("rb") as sf:
                        tf.addfile(ti, sf)
            raw_fh.flush()
            os.fsync(raw_fh.fileno())
        os.replace(tmp_path, tar_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return len(rel_files), tar_path.stat().st_size


def _upload_chunk_to_gcs(chunk_dir: Path, chunk_id: str, gcs_chunks_prefix: str) -> None:
    """Upload committed chunk artifacts with manifest.json strictly LAST."""
    prefix = gcs_chunks_prefix.rstrip("/")
    order = [
        chunk_dir / f"{chunk_id}.tar",
        chunk_dir / f"{chunk_id}.blake3",
        chunk_dir / f"{chunk_id}.sha256",
        chunk_dir / f"{chunk_id}.manifest.json",
    ]
    for p in order:
        cmd = ["gcloud", "storage", "cp", "--quiet", str(p), f"{prefix}/{p.name}"]
        res = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"GCS upload failed for {p.name}: {res.stderr.strip()}")


def _rss_gib() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for ln in fh:
                if ln.startswith("VmRSS:"):
                    return int(ln.split()[1]) / (1024.0 * 1024.0)
    except OSError:
        pass
    return 0.0


def _clip_chunk_sources(
    urls: list[str],
    clip_bbox: tuple[float, float, float, float],
    scratch_dir: Path,
    *,
    max_fetch_workers: int = 12,
) -> list[Path]:
    """Windowed /vsicurl/ clip of strictly 1m GeoTIFFs intersecting `clip_bbox`."""
    assert_1m_only_sources(urls)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    # Apply UHD GDAL HTTP pooling env for the process
    for k, v in UHD_GDAL_ENV.items():
        os.environ[k] = v

    def _one(idx_url: tuple[int, str]) -> Path | None:
        idx, url = idx_url
        out_tif = scratch_dir / f"u1_{idx:04d}.tif"
        return fetch_and_clip_geotiff(
            url,
            clip_bbox,
            out_tif,
            use_vsicurl=True,
            nodata=NODATA_ELEV,
            missing_ok=True,
        )

    clips: list[Path] = []
    with ThreadPoolExecutor(max_workers=min(max_fetch_workers, max(1, len(urls)))) as ex:
        futs = [ex.submit(_one, (i, u)) for i, u in enumerate(urls)]
        for fut in as_completed(futs):
            p = fut.result()
            if p is not None and p.is_file():
                clips.append(p)
    clips.sort(key=lambda p: p.name)
    return clips


def build_uhd_shard(
    pack_id: str,
    source_manifest_path: Path,
    *,
    shard_id: int,
    shard_count: int,
    out_dir: Path,
    workers: int = 8,
    zooms: tuple[int, ...] | None = None,
    chunk_deg: float = DEFAULT_CHUNK_DEG,
    slope_deg: float | None = None,
    webp_method: int = DEFAULT_WEBP_METHOD,
    webp_quality: int = DEFAULT_WEBP_QUALITY,
    valid_fraction: float = DEFAULT_VALID_FRACTION,
    gcs_prefix: str | None = None,
    max_chunks: int | None = None,
    gdal_cache_mb: int = 256,
) -> dict[str, Any]:
    """Build one deterministic shard of a UHD 1m LiDAR overlay pack with atomic checkpoints."""
    t_start = time.monotonic()
    spec = get_uhd_pack(pack_id)
    eff_zooms = tuple(zooms) if zooms is not None else spec.zooms
    for z in eff_zooms:
        if z not in (16, 17):
            raise ValueError(f"UHD packs support only z16/z17, got zoom {z}")
    eff_slope = spec.slope_deg if slope_deg is None else float(slope_deg)

    src_manifest = json.loads(Path(source_manifest_path).read_text(encoding="utf-8"))
    source_items = src_manifest.get("items") or []
    assert_1m_only_sources([it["url"] for it in source_items])

    active_chunks = enumerate_active_chunks(spec, source_items, chunk_deg=chunk_deg)
    my_chunks = _partition_chunks_for_shard(active_chunks, shard_id, shard_count)
    if max_chunks is not None:
        my_chunks = my_chunks[:max_chunks]

    out_dir = Path(out_dir)
    chunks_dir = out_dir / "chunks"
    scratch_root = out_dir / "_scratch"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)

    worker_env = {**UHD_GDAL_ENV, "GDAL_CACHEMAX": str(int(gdal_cache_mb))}
    for k, v in worker_env.items():
        os.environ[k] = v

    # Pre-assigned tile ownership across ALL chunks per box to prevent double-rendering
    # (compute exact tile lists once per box using assign_tiles_to_chunks)
    tiles_by_cid: dict[str, list[tuple[int, int, int]]] = {}
    my_cids = {ch["chunk_id"] for ch in my_chunks}
    seen_global: set[tuple[int, int, int]] = set()
    for b_idx, b in enumerate(spec.boxes):
        all_box_chunks = split_bbox_into_chunks(b, chunk_deg)
        assigned_per_chunk = assign_tiles_to_chunks(b, all_box_chunks, eff_zooms)
        for c_idx, zmap in enumerate(assigned_per_chunk):
            cid = f"b{b_idx:02d}_c{c_idx:04d}"
            flat: list[tuple[int, int, int]] = []
            for z in sorted(zmap):
                for key in zmap[z]:
                    if key in seen_global:
                        continue
                    seen_global.add(key)
                    flat.append(key)
            if cid in my_cids:
                tiles_by_cid[cid] = flat

    upload_pool = ThreadPoolExecutor(max_workers=2) if gcs_prefix else None
    upload_futs: list[Any] = []
    upload_lock = threading.Lock()

    resumed_chunks = 0
    built_chunks = 0
    total_written = 0
    total_bytes = 0
    chunk_summaries: list[dict[str, Any]] = []

    try:
        # 1. Resume-skip already verified chunks up front; collect remaining work list
        todo_chunks: list[tuple[int, dict[str, Any], list[tuple[int, int, int]]]] = []
        for idx, ch in enumerate(my_chunks, start=1):
            cid = ch["chunk_id"]
            existing = _verify_committed_chunk(chunks_dir, cid)
            if existing is not None:
                resumed_chunks += 1
                w_cnt = int((existing.get("tiles") or {}).get("written", 0))
                t_sz = int((existing.get("artifact") or {}).get("tar_bytes", 0))
                total_written += w_cnt
                total_bytes += t_sz
                chunk_summaries.append({"chunk_id": cid, "status": "resumed", "written": w_cnt})
                print(f"[UHD {spec.id} s{shard_id:02d}] ({idx}/{len(my_chunks)}) RESUME {cid} ({w_cnt} tiles)", flush=True)
                continue
            _quarantine_chunk(chunks_dir, cid)
            tiles = tiles_by_cid.get(cid, [])
            if not tiles:
                continue
            todo_chunks.append((idx, ch, tiles))

        def _prefetch_one(ch_item: dict[str, Any]) -> tuple[list[Path], float]:
            t0p = time.monotonic()
            cb_p = tuple(ch_item["bbox"])
            pad_p = 0.002
            clip_bb_p = (cb_p[0] - pad_p, cb_p[1] - pad_p, cb_p[2] + pad_p, cb_p[3] + pad_p)
            c_sc_p = scratch_root / f"chunk_{ch_item['chunk_id']}"
            clips_p = _clip_chunk_sources(ch_item["source_urls"], clip_bb_p, c_sc_p)
            return clips_p, time.monotonic() - t0p

        with (
            ThreadPoolExecutor(max_workers=1) as prefetch_exec,
            ProcessPoolExecutor(
                max_workers=max(1, workers),
                initializer=_init_uhd_worker,
                initargs=(worker_env,),
            ) as pool,
        ):
            prefetch_fut = prefetch_exec.submit(_prefetch_one, todo_chunks[0][1]) if todo_chunks else None
            for pos, (idx, ch, tiles) in enumerate(todo_chunks):
                cid = ch["chunk_id"]
                tc0 = time.monotonic()
                cb = tuple(ch["bbox"])
                c_scratch = scratch_root / f"chunk_{cid}"
                c_tiles_root = scratch_root / f"tiles_{cid}"
                try:
                    assert prefetch_fut is not None
                    clips, t_fetch = prefetch_fut.result()
                    t_wait = time.monotonic() - tc0
                    # Overlap chunk N+1 /vsicurl/ COG clipping with chunk N CPU WebP encoding!
                    if pos + 1 < len(todo_chunks):
                        prefetch_fut = prefetch_exec.submit(_prefetch_one, todo_chunks[pos + 1][1])
                    else:
                        prefetch_fut = None

                    c_tiles_root.mkdir(parents=True, exist_ok=True)
                    clip_strs = [str(p) for p in clips]
                    written = 0
                    c_bytes = 0
                    skip_no_1m = 0
                    skip_partial = 0
                    skip_flat = 0
                    by_zoom: dict[str, int] = {}

                    if clips:
                        # Split tiles into balanced batches across workers
                        n_batches = min(len(tiles), max(1, workers * 2))
                        batch_sz = math.ceil(len(tiles) / n_batches)
                        batches = [
                            (
                                tiles[i : i + batch_sz],
                                clip_strs,
                                str(c_tiles_root),
                                eff_slope,
                                valid_fraction,
                                webp_method,
                                webp_quality,
                            )
                            for i in range(0, len(tiles), batch_sz)
                        ]
                        for res in pool.map(_worker_render_uhd_tiles, batches):
                            w_i, b_i, s0, sp, sf, bz = res
                            written += w_i
                            c_bytes += b_i
                            skip_no_1m += s0
                            skip_partial += sp
                            skip_flat += sf
                            for zk, cnt in bz.items():
                                by_zoom[zk] = by_zoom.get(zk, 0) + cnt
                    else:
                        skip_no_1m = len(tiles)

                    tar_path = chunks_dir / f"{cid}.tar"
                    tar_files, tar_bytes = _write_deterministic_tar(c_tiles_root, tar_path)
                    b3_hex, s256_hex = _hashes_of_file(tar_path)
                    _atomic_write_text(chunks_dir / f"{cid}.blake3", f"{b3_hex}  {cid}.tar\n")
                    _atomic_write_text(chunks_dir / f"{cid}.sha256", f"{s256_hex}  {cid}.tar\n")

                    manifest = {
                        "schema": CHUNK_MANIFEST_SCHEMA,
                        "pack_id": f"nosignal_terrain_uhd_{spec.id}",
                        "slug": spec.id,
                        "chunk_id": cid,
                        "box_index": ch["box_index"],
                        "bbox": list(cb),
                        "chunk_deg": chunk_deg,
                        "zooms": list(eff_zooms),
                        "selective_lidar_slope_deg": eff_slope,
                        "encoding": {
                            "scheme": "mapbox-terrain-rgb",
                            "format": "webp-lossless",
                            "method": webp_method,
                            "quality": webp_quality,
                            "offset_m": TERRAIN_OFFSET,
                            "step_m": TERRAIN_STEP,
                            "tile_size": TILE_SIZE,
                            "halo_px": HALO,
                        },
                        "source_policy": "usgs_3dep_1m_only",
                        "source_tiffs_used": len(clips),
                        "tiles": {
                            "assigned": len(tiles),
                            "written": written,
                            "tar_files": tar_files,
                            "skipped_no_1m": skip_no_1m,
                            "skipped_partial_edge": skip_partial,
                            "skipped_flat_slope": skip_flat,
                            "by_zoom": by_zoom,
                        },
                        "artifact": {
                            "tar_filename": f"{cid}.tar",
                            "tar_bytes": tar_bytes,
                            "blake3": b3_hex,
                            "sha256": s256_hex,
                        },
                        "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                    # Commit manifest.json strictly LAST
                    _atomic_write_json(chunks_dir / f"{cid}.manifest.json", manifest)

                    if upload_pool is not None and gcs_prefix:
                        with upload_lock:
                            upload_futs.append(
                                upload_pool.submit(_upload_chunk_to_gcs, chunks_dir, cid, f"{gcs_prefix}/chunks")
                            )

                    dt = max(0.01, time.monotonic() - tc0)
                    tps = written / dt
                    built_chunks += 1
                    total_written += written
                    total_bytes += tar_bytes
                    chunk_summaries.append(
                        {"chunk_id": cid, "status": "built", "written": written, "sec": round(dt, 2)}
                    )
                    print(
                        f"[UHD {spec.id} s{shard_id:02d}] ({idx}/{len(my_chunks)}) DONE {cid}: "
                        f"clips={len(clips)} fetch={t_fetch:.1f}s wait={t_wait:.1f}s total={dt:.1f}s "
                        f"written={written}/{len(tiles)} (flat={skip_flat}, part={skip_partial}, no1m={skip_no_1m}) "
                        f"rate={tps:.1f} t/s tar={tar_bytes/1e6:.2f}MB rss={_rss_gib():.2f}GiB",
                        flush=True,
                    )
                finally:
                    shutil.rmtree(c_scratch, ignore_errors=True)
                    shutil.rmtree(c_tiles_root, ignore_errors=True)

        if upload_pool is not None:
            for fut in as_completed(upload_futs):
                fut.result()
            upload_pool.shutdown(wait=True)
            upload_pool = None
    finally:
        if upload_pool is not None:
            upload_pool.shutdown(wait=True)

    elapsed = max(0.01, time.monotonic() - t_start)
    shard_done = {
        "schema": "nosignal.uhd-shard-done.v1",
        "pack_id": f"nosignal_terrain_uhd_{spec.id}",
        "slug": spec.id,
        "shard_id": shard_id,
        "shard_count": shard_count,
        "active_chunks_total": len(active_chunks),
        "shard_chunks": len(my_chunks),
        "built_chunks": built_chunks,
        "resumed_chunks": resumed_chunks,
        "total_tiles_written": total_written,
        "total_tar_bytes": total_bytes,
        "elapsed_s": round(elapsed, 2),
        "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    shard_done_path = out_dir / f"shard_{shard_id:02d}_done.json"
    _atomic_write_json(shard_done_path, shard_done)
    if gcs_prefix:
        res = subprocess.run(
            ["gcloud", "storage", "cp", "--quiet", str(shard_done_path), f"{gcs_prefix.rstrip('/')}/{shard_done_path.name}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed uploading {shard_done_path.name}: {res.stderr.strip()}")
    return shard_done


def assemble_uhd_pack(
    pack_id: str,
    chunks_dir: Path,
    out_dir: Path,
    *,
    workers: int = 8,
    expected_chunks: int | None = None,
    spot_check_samples: int = 25,
) -> dict[str, Any]:
    """Verify all dual-hashed chunks, merge tiles deterministically, pack ZIM+IDX, spot-check pixels."""
    spec = get_uhd_pack(pack_id)
    chunks_dir = Path(chunks_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_files = sorted(chunks_dir.glob("*.manifest.json"))
    if not manifest_files:
        raise FileNotFoundError(f"No chunk manifests found in {chunks_dir}")
    if expected_chunks is not None and len(manifest_files) != expected_chunks:
        raise ValueError(
            f"Expected {expected_chunks} chunk manifests for {spec.id}, found {len(manifest_files)}"
        )

    extract_root = out_dir / f"_assemble_{spec.id}"
    if extract_root.exists():
        shutil.rmtree(extract_root)
    extract_root.mkdir(parents=True, exist_ok=True)

    try:
        total_verified_chunks = 0
        zooms_seen: set[int] = set()
        for mf in manifest_files:
            cid = mf.name[: -len(".manifest.json")]
            verified = _verify_committed_chunk(chunks_dir, cid)
            if verified is None:
                raise ValueError(f"Chunk integrity verification FAILED for {cid} in {chunks_dir}")
            for z in verified.get("zooms") or []:
                zooms_seen.add(int(z))
            _safe_extract_checkpoint_tar(chunks_dir / f"{cid}.tar", extract_root)
            total_verified_chunks += 1

        lidar_dir = extract_root / "tiles" / "terrain-lidar"
        if not lidar_dir.is_dir():
            raise ValueError(f"No tiles/terrain-lidar directory extracted for {spec.id}")
        tile_files = sorted(lidar_dir.rglob("*.webp"))
        if not tile_files:
            raise ValueError(f"Zero WebP tiles extracted for {spec.id}")

        eff_min_z = min(zooms_seen) if zooms_seen else spec.min_zoom
        eff_max_z = max(zooms_seen) if zooms_seen else spec.max_zoom
        env = spec.envelope_bbox
        map_config = {
            "schema": "terrazim.map-config.v1",
            "packId": f"nosignal_terrain_uhd_{spec.id}",
            "layerType": "terrain-uhd",
            "layerKind": "terrazim",
            "tier": "terrain-uhd",
            "dataOnly": True,
            "region": spec.id,
            "title": spec.title,
            "bounds": list(env),
            "uhdBounds": list(env),
            "boxes": [list(b) for b in spec.boxes],
            "minZoom": eff_min_z,
            "maxZoom": eff_max_z,
            "terrainMinZoom": eff_min_z,
            "terrainMaxZoom": 15,
            "lidarMinZoom": eff_min_z,
            "lidarMaxZoom": eff_max_z,
            "uhdLidarMaxZoom": eff_max_z,
            "sourceResolutionM": 1.0,
            "sourceDataset": "USGS_3DEP_1M",
            "selectiveLidarSlopeDeg": spec.slope_deg,
            "overlaysBasePacks": list(spec.parent_states),
            "hasLidar": True,
            "hasCompare30m": False,
            "tilePathTemplate": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
            "sources": {
                "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
            },
        }
        meta = ZimMetadata(
            name=f"nosignal_terrain_uhd_{spec.id}",
            title=spec.title,
            description=spec.description,
            tags="terrain;lidar;uhd;1m;elevation;dem;3dep;offline;maps;terrazim",
            source="USGS 3DEP 1m Bare-Earth LiDAR DEM",
        )

        zim_path = out_dir / spec.zim_name
        idx_path = out_dir / spec.idx_name
        tmp_zim = out_dir / f"{spec.zim_name}.tmp.{os.getpid()}"
        tmp_idx = out_dir / f"{spec.idx_name}.tmp.{os.getpid()}"
        try:
            pack_stats = pack_zim_archive(
                tmp_zim,
                meta,
                terrain_lidar_dir=lidar_dir,
                map_config=map_config,
                data_only=True,
                workers=workers,
            )
            idx_summary = build_zim_spatial_index(tmp_zim, tmp_idx)
            # Validate Archive & index before atomic publish
            arch = Archive(str(tmp_zim))
            if not arch.check():
                raise RuntimeError(f"libzim Archive.check() failed for {spec.zim_name}")
            if idx_summary.get("schema") != "terrazim.zim-idx.v1":
                raise RuntimeError(f"Unexpected .zim.idx schema: {idx_summary.get('schema')}")
            # Fix zim_filename inside idx payload if needed (tmp name -> final name)
            idx_payload = json.loads(tmp_idx.read_text(encoding="utf-8"))
            idx_payload["zim_filename"] = spec.zim_name
            _atomic_write_json(tmp_idx, idx_payload)

            # Gate 1 pixel spot-check directly out of finished ZIM
            rng = random.Random(42)
            sample_rel = [
                f"tiles/terrain-lidar/{p.relative_to(lidar_dir).as_posix()}"
                for p in rng.sample(tile_files, k=min(spot_check_samples, len(tile_files)))
            ]
            for rel in sample_rel:
                raw_webp = bytes(arch.get_entry_by_path(rel).get_item().content)
                if raw_webp[:4] != b"RIFF" or raw_webp[8:12] != b"WEBP":
                    raise RuntimeError(f"Invalid WebP magic in {rel}")
                rgb = np.asarray(Image.open(io.BytesIO(raw_webp)).convert("RGB"), dtype=np.uint8)
                if rgb.shape != (TILE_SIZE, TILE_SIZE, 3):
                    raise RuntimeError(f"Bad tile shape {rgb.shape} in {rel}")
                elev = decode_terrain_rgb(rgb)
                if not np.all(np.isfinite(elev)):
                    raise RuntimeError(f"Non-finite elevation in {rel}")
                if np.min(elev) < LAND_MIN_ELEV or np.max(elev) > LAND_MAX_ELEV:
                    raise RuntimeError(
                        f"Out-of-bounds elevation [{np.min(elev):.1f}, {np.max(elev):.1f}] in {rel}"
                    )

            # Publish .zim.idx strictly BEFORE .zim
            os.replace(tmp_idx, idx_path)
            os.replace(tmp_zim, zim_path)
        finally:
            for p in (tmp_idx, tmp_zim):
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass

        zim_b3, zim_s256 = _hashes_of_file(zim_path)
        idx_b3, idx_s256 = _hashes_of_file(idx_path)
        _atomic_write_text(out_dir / f"{spec.zim_name}.blake3", f"{zim_b3}  {spec.zim_name}\n")
        _atomic_write_text(out_dir / f"{spec.zim_name}.sha256", f"{zim_s256}  {spec.zim_name}\n")
        _atomic_write_text(out_dir / f"{spec.idx_name}.blake3", f"{idx_b3}  {spec.idx_name}\n")
        _atomic_write_text(out_dir / f"{spec.idx_name}.sha256", f"{idx_s256}  {spec.idx_name}\n")

        pack_manifest = {
            "schema": PACK_MANIFEST_SCHEMA,
            "pack_id": f"nosignal_terrain_uhd_{spec.id}",
            "slug": spec.id,
            "title": spec.title,
            "zim_filename": spec.zim_name,
            "idx_filename": spec.idx_name,
            "zim_bytes": zim_path.stat().st_size,
            "idx_bytes": idx_path.stat().st_size,
            "zim_blake3": zim_b3,
            "zim_sha256": zim_s256,
            "idx_blake3": idx_b3,
            "idx_sha256": idx_s256,
            "verified_chunks": total_verified_chunks,
            "tile_count": len(tile_files),
            "idx_tile_count": idx_payload.get("tile_count"),
            "min_zoom": eff_min_z,
            "max_zoom": eff_max_z,
            "overlays_base_packs": list(spec.parent_states),
            "boxes": [list(b) for b in spec.boxes],
            "pixel_spot_checked": len(sample_rel),
            "pack_stats": pack_stats,
            "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _atomic_write_json(out_dir / "pack_manifest.json", pack_manifest)
        return pack_manifest
    finally:
        shutil.rmtree(extract_root, ignore_errors=True)
