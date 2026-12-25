"""Pure-Python Global Basemap fetcher, tile reprojector, and vector compactor.

Supports all three Global Base Map tiers (`relief`, `satellite`, `hybrid`) with
zero external GIS binaries (`tippecanoe`/`gdalwarp`). `rasterio` is lazy-imported
strictly inside the Natural Earth GeoTIFF reprojection helper so container images
without GDAL/rasterio can still import this module safely.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image

from terrazim.fetch.safe_zip import safe_extract_zip

logger = logging.getLogger(__name__)

WORLD_MERCATOR_BOUNDS: tuple[float, float, float, float] = (-180.0, -85.0511, 180.0, 85.0511)

NATURAL_EARTH_RELIEF_URL = "https://naciscdn.org/naturalearth/50m/raster/NE1_50M_SR_W.zip"
NATURAL_EARTH_HYP_URL = "https://naciscdn.org/naturalearth/50m/raster/HYP_50M_SR_W.zip"
EOX_S2_CLOUDLESS_URL = (
    "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2023_3857/default/GoogleMapsCompatible/{z}/{y}/{x}.jpg"
)
TERRARIUM_DEM_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"

NE_VECTOR_SOURCES: dict[str, tuple[str, str]] = {
    "country": (
        "ne_50m_admin_0_countries.geojson",
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_countries.geojson",
    ),
    "state": (
        "ne_50m_admin_1_states_provinces_lines.geojson",
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_1_states_provinces_lines.geojson",
    ),
    "river": (
        "ne_50m_rivers_lake_centerlines.geojson",
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_rivers_lake_centerlines.geojson",
    ),
    "lake": (
        "ne_50m_lakes.geojson",
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_lakes.geojson",
    ),
    "city": (
        "ne_50m_populated_places_simple.geojson",
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_populated_places_simple.geojson",
    ),
    "highway": (
        "ne_10m_roads.geojson",
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_roads.geojson",
    ),
    "park": (
        "ne_10m_parks_and_protected_lands_area.geojson",
        "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_parks_and_protected_lands_area.geojson",
    ),
}

NATURAL_EARTH_ATTRIBUTION = "Natural Earth (CC0)"
EOX_ATTRIBUTION = "Sentinel-2 cloudless 2023 by EOX IT Services GmbH (CC-BY 4.0)"
TERRARIUM_ATTRIBUTION = "Mapzen / Tilezen Global Terrarium DEM (Public Domain)"

TIER_ATTRIBUTIONS: dict[str, str] = {
    "relief": NATURAL_EARTH_ATTRIBUTION,
    "satellite": f"{EOX_ATTRIBUTION} · {NATURAL_EARTH_ATTRIBUTION}",
    "hybrid": f"{TERRARIUM_ATTRIBUTION} · {NATURAL_EARTH_ATTRIBUTION}",
}

_TERRAIN_OFFSET = -10000.0
_TERRAIN_STEP = 0.1
_THREAD_LOCAL = threading.local()


def _get_session(provided: Any | None) -> Any:
    if provided is not None:
        return provided
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update({"User-Agent": "TerraZIM/0.1"})
        _THREAD_LOCAL.session = sess
    return sess


def transcode_to_webp(raw_bytes: bytes, *, quality: int = 75, method: int = 4) -> bytes:
    """Convert raw JPEG/PNG/WebP tile bytes into compact lossy WebP RGB bytes."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        buf = io.BytesIO()
        rgb.save(buf, format="WEBP", lossless=False, quality=int(quality), method=int(method))
        return buf.getvalue()


def encode_terrain_rgb(elev_m: np.ndarray) -> np.ndarray:
    """Encode 2D elevation array (meters) to Mapbox Terrain-RGB uint8 `(H, W, 3)`."""
    clamped = np.clip(np.asarray(elev_m, dtype=np.float64), _TERRAIN_OFFSET, 1667721.5)
    encoded = np.round((clamped - _TERRAIN_OFFSET) / _TERRAIN_STEP).astype(np.int64)
    r = ((encoded >> 16) & 0xFF).astype(np.uint8)
    g = ((encoded >> 8) & 0xFF).astype(np.uint8)
    b = (encoded & 0xFF).astype(np.uint8)
    return np.stack([r, g, b], axis=-1)


def decode_terrain_rgb(rgb: np.ndarray) -> np.ndarray:
    """Decode Mapbox Terrain-RGB `(H, W, 3)` uint8 array back to meters."""
    arr = np.asarray(rgb, dtype=np.float64)
    return _TERRAIN_OFFSET + ((arr[..., 0] * 65536.0 + arr[..., 1] * 256.0 + arr[..., 2]) * _TERRAIN_STEP)


def decode_terrarium_rgb(raw_bytes: bytes) -> np.ndarray:
    """Decode Mapzen Terrarium PNG bytes to 2D float64 elevation array in meters."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = np.asarray(img.convert("RGB"), dtype=np.float64)
    return (rgb[..., 0] * 256.0 + rgb[..., 1] + rgb[..., 2] / 256.0) - 32768.0


def _encode_lossless_terrain_webp(elev_m: np.ndarray) -> bytes:
    rgb = encode_terrain_rgb(elev_m)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="WEBP", lossless=True, quality=100)
    return buf.getvalue()


def _hypsometric_webp_from_elev(elev_m: np.ndarray, *, quality: int = 75) -> bytes:
    """Synthesize a clean hypsometric + subtly shaded RGB WebP base tile from elevation."""
    e = np.asarray(elev_m, dtype=np.float64)
    h, w = e.shape
    rgb = np.zeros((h, w, 3), dtype=np.float64)

    ocean = e <= 0.0
    if np.any(ocean):
        depth_t = np.clip(-e[ocean] / 6000.0, 0.0, 1.0)
        rgb[ocean, 0] = 36.0 - 22.0 * depth_t
        rgb[ocean, 1] = 74.0 - 42.0 * depth_t
        rgb[ocean, 2] = 114.0 - 48.0 * depth_t

    land = ~ocean
    if np.any(land):
        t = np.clip(e[land] / 4500.0, 0.0, 1.0)
        stops_t = [0.0, 0.12, 0.35, 0.65, 0.88, 1.0]
        stops_r = [74.0, 118.0, 174.0, 152.0, 186.0, 238.0]
        stops_g = [126.0, 146.0, 160.0, 140.0, 184.0, 242.0]
        stops_b = [86.0, 102.0, 122.0, 126.0, 180.0, 248.0]
        rgb[land, 0] = np.interp(t, stops_t, stops_r)
        rgb[land, 1] = np.interp(t, stops_t, stops_g)
        rgb[land, 2] = np.interp(t, stops_t, stops_b)

    gy, gx = np.gradient(e)
    shade = np.clip(1.0 + (-gx - gy) / 1800.0, 0.78, 1.18)
    shade[ocean] = 1.0
    rgb *= shade[..., None]

    out = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(out, mode="RGB").save(buf, format="WEBP", lossless=False, quality=int(quality), method=4)
    return buf.getvalue()


def _round_coords(coords: Any, precision: int = 4) -> Any:
    if isinstance(coords, (list, tuple)):
        if coords and isinstance(coords[0], (int, float)):
            return [round(float(coords[0]), precision), round(float(coords[1]), precision)]
        return [_round_coords(c, precision) for c in coords]
    return coords


def _compact_geometry(geom: Any, precision: int = 4) -> dict[str, Any] | None:
    if not isinstance(geom, dict):
        return None
    gtype = geom.get("type")
    if gtype == "GeometryCollection":
        geoms = [_compact_geometry(g, precision) for g in (geom.get("geometries") or [])]
        valid = [g for g in geoms if g is not None]
        return {"type": "GeometryCollection", "geometries": valid} if valid else None
    if gtype not in ("Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon"):
        return None
    raw_coords = geom.get("coordinates")
    if not raw_coords:
        return None
    return {
        "type": gtype,
        "coordinates": _round_coords(raw_coords, precision),
    }


def _extract_name(props: dict[str, Any]) -> str:
    for key in ("name", "NAME", "name_en", "NAME_EN", "unit_name", "UNIT_NAME", "label"):
        val = props.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_scalerank(props: dict[str, Any]) -> int | float | None:
    for key in ("scalerank", "SCALERANK"):
        val = props.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(val) if float(val).is_integer() else float(val)
    return None


def _extract_class(props: dict[str, Any]) -> str:
    for key in ("class", "CLASS", "type", "TYPE", "featurecla", "FEATURECLA"):
        val = props.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _keep_highway_feature(props: dict[str, Any]) -> bool:
    sr = _extract_scalerank(props)
    cls_low = _extract_class(props).lower()
    if "major highway" in cls_low or "interstate" in cls_low:
        return True
    if sr is not None:
        return sr <= 5
    # Minimal pre-filtered or synthetic test fixtures without scalerank/class
    return not cls_low


def _compact_feature(feat: dict[str, Any], default_layer: str) -> dict[str, Any] | None:
    if not isinstance(feat, dict):
        return None
    geom = _compact_geometry(feat.get("geometry"), precision=4)
    if geom is None:
        return None
    raw_props = feat.get("properties") or {}
    if not isinstance(raw_props, dict):
        raw_props = {}

    layer = str(raw_props.get("layer") or default_layer).strip().lower()
    if layer == "highway" and not _keep_highway_feature(raw_props):
        return None

    compact_props: dict[str, Any] = {"layer": layer}
    name = _extract_name(raw_props)
    if name:
        compact_props["name"] = name
    sr = _extract_scalerank(raw_props)
    if sr is not None:
        compact_props["scalerank"] = sr
    cls_val = _extract_class(raw_props)
    if cls_val:
        compact_props["class"] = cls_val

    return {
        "type": "Feature",
        "properties": compact_props,
        "geometry": geom,
    }


def _download_bytes(
    url: str,
    *,
    session: Any | None = None,
    timeout: int = 60,
    allow_404: bool = False,
) -> bytes | None:
    http = _get_session(session)
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            resp = http.get(url, timeout=timeout)
            status = getattr(resp, "status_code", 200)
            if allow_404 and status == 404:
                return None
            if status >= 400:
                resp.raise_for_status()
            return bytes(resp.content)
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                time.sleep(0.4)
    assert last_err is not None
    raise last_err


def build_compacted_natural_earth_vectors(
    output_geojson: Path,
    *,
    cache_dir: Path | None = None,
    vectors_dir: Path | None = None,
    session: Any | None = None,
    source_urls: dict[str, str] | None = None,
    layers: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Fetch/load Natural Earth GeoJSONs, strip unused properties, round coords to 4 decimals."""
    out_path = Path(output_geojson)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    urls = source_urls or {}

    if vectors_dir is not None:
        pre_combined = Path(vectors_dir) / "basemap_vectors.geojson"
        if pre_combined.is_file():
            raw_fc = json.loads(pre_combined.read_text(encoding="utf-8"))
            compact_features: list[dict[str, Any]] = []
            by_layer: dict[str, int] = {}
            for feat in raw_fc.get("features") or []:
                lyr = str(((feat.get("properties") or {}).get("layer")) or "country").strip().lower()
                cfeat = _compact_feature(feat, lyr)
                if cfeat is not None:
                    compact_features.append(cfeat)
                    by_layer[cfeat["properties"]["layer"]] = by_layer.get(cfeat["properties"]["layer"], 0) + 1
            out_fc = {"type": "FeatureCollection", "features": compact_features}
            raw_out = json.dumps(out_fc, separators=(",", ":")).encode("utf-8")
            out_path.write_bytes(raw_out)
            return {
                "path": str(out_path),
                "feature_count": len(compact_features),
                "bytes": len(raw_out),
                "by_layer": by_layer,
            }

    target_layers = layers or tuple(NE_VECTOR_SOURCES.keys())
    compact_features = []
    by_layer = {}

    for layer in target_layers:
        if layer not in NE_VECTOR_SOURCES:
            continue
        fname, default_url = NE_VECTOR_SOURCES[layer]
        url = urls.get(layer) or urls.get(fname) or default_url

        raw_fc: dict[str, Any] | None = None
        if vectors_dir is not None:
            vdir = Path(vectors_dir)
            for cand in (vdir / fname, vdir / f"{layer}.geojson"):
                if cand.is_file():
                    raw_fc = json.loads(cand.read_text(encoding="utf-8"))
                    break

        if raw_fc is None and cache_dir is not None:
            cached_path = Path(cache_dir) / fname
            if cached_path.is_file():
                raw_fc = json.loads(cached_path.read_text(encoding="utf-8"))

        if raw_fc is None:
            data = _download_bytes(url, session=session, timeout=60, allow_404=True)
            if not data:
                continue
            if cache_dir is not None:
                cpath = Path(cache_dir) / fname
                cpath.parent.mkdir(parents=True, exist_ok=True)
                cpath.write_bytes(data)
            raw_fc = json.loads(data.decode("utf-8"))

        kept_layer = 0
        for feat in (raw_fc or {}).get("features") or []:
            cfeat = _compact_feature(feat, layer)
            if cfeat is not None:
                compact_features.append(cfeat)
                kept_layer += 1
        by_layer[layer] = kept_layer

    out_fc = {"type": "FeatureCollection", "features": compact_features}
    raw_out = json.dumps(out_fc, separators=(",", ":")).encode("utf-8")
    out_path.write_bytes(raw_out)
    return {
        "path": str(out_path),
        "feature_count": len(compact_features),
        "bytes": len(raw_out),
        "by_layer": by_layer,
    }


def _ensure_natural_earth_tif(
    *,
    cache_dir: Path,
    session: Any | None = None,
    source_url: str | None = None,
) -> Path:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    extract_dir = cache_dir / "NE1_50M_SR_W"
    if extract_dir.is_dir():
        existing_tifs = sorted(extract_dir.rglob("*.tif"))
        if existing_tifs:
            return existing_tifs[0]

    zip_path = cache_dir / "NE1_50M_SR_W.zip"
    if not zip_path.is_file():
        url = source_url or NATURAL_EARTH_RELIEF_URL
        http = _get_session(session)
        resp = http.get(url, stream=True, timeout=120)
        status = getattr(resp, "status_code", 200)
        if status >= 400:
            resp.raise_for_status()
        tmp_zip = cache_dir / "NE1_50M_SR_W.zip.part"
        with tmp_zip.open("wb") as f:
            if hasattr(resp, "iter_content"):
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
            else:
                f.write(resp.content)
        tmp_zip.replace(zip_path)

    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        safe_extract_zip(zf, extract_dir)
    tifs = sorted(extract_dir.rglob("*.tif"))
    if not tifs:
        raise FileNotFoundError(f"No .tif file found inside {zip_path}")
    return tifs[0]


def render_natural_earth_relief_tiles(
    output_dir: Path,
    *,
    min_zoom: int = 0,
    max_zoom: int = 6,
    webp_quality: int = 75,
    workers: int = 8,
    cache_dir: Path | None = None,
    tif_path: Path | None = None,
    session: Any | None = None,
    source_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Reproject Natural Earth EPSG:4326 GeoTIFF into Web Mercator 256x256 WebP tiles.

    Uses lazy `rasterio` imports and thread-local `rasterio.open(...)` handles for
    multi-worker thread safety without sharing a single `DatasetReader`.
    """
    import mercantile
    import rasterio
    from rasterio.crs import CRS
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.warp import reproject

    urls = source_urls or {}
    resolved_cache = Path(cache_dir) if cache_dir is not None else (Path(output_dir).parent / "_cache")
    src_tif = (
        Path(tif_path)
        if tif_path is not None
        else _ensure_natural_earth_tif(
            cache_dir=resolved_cache,
            session=session,
            source_url=urls.get("ne_relief") or urls.get("relief"),
        )
    )

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    dst_crs = CRS.from_epsg(3857)
    src_tif_str = str(src_tif)

    jobs: list[tuple[int, int, int]] = []
    for z in range(int(min_zoom), int(max_zoom) + 1):
        dim = 1 << z
        for x in range(dim):
            for y in range(dim):
                jobs.append((z, x, y))

    tls = threading.local()
    opened_lock = threading.Lock()
    opened_handles: list[Any] = []

    def _get_thread_ds() -> Any:
        key = (src_tif_str, os.getpid())
        cached = getattr(tls, "ds_entry", None)
        if cached is not None and cached[0] == key and not cached[1].closed:
            return cached[1]
        ds = rasterio.open(src_tif_str)
        tls.ds_entry = (key, ds)
        with opened_lock:
            opened_handles.append(ds)
        return ds

    def _render_one(job: tuple[int, int, int]) -> tuple[int, int]:
        z, x, y = job
        ds = _get_thread_ds()
        xb = mercantile.xy_bounds(x, y, z)
        dst_transform = from_bounds(xb.left, xb.bottom, xb.right, xb.top, 256, 256)
        src_crs = ds.crs or CRS.from_epsg(4326)
        band_count = min(3, ds.count)
        if band_count >= 3:
            dst = np.zeros((3, 256, 256), dtype=np.uint8)
            reproject(
                source=rasterio.band(ds, [1, 2, 3]),
                destination=dst,
                src_transform=ds.transform,
                src_crs=src_crs,
                dst_transform=dst_transform,
                dst_crs=dst_crs,
                resampling=Resampling.bilinear,
            )
            rgb = np.transpose(dst, (1, 2, 0))
        else:
            dst1 = np.zeros((256, 256), dtype=np.uint8)
            reproject(
                source=rasterio.band(ds, 1),
                destination=dst1,
                src_transform=ds.transform,
                src_crs=src_crs,
                dst_transform=dst_transform,
                dst_crs=dst_crs,
                resampling=Resampling.bilinear,
            )
            rgb = np.stack([dst1, dst1, dst1], axis=-1)

        buf = io.BytesIO()
        Image.fromarray(rgb, mode="RGB").save(
            buf,
            format="WEBP",
            lossless=False,
            quality=int(webp_quality),
            method=4,
        )
        webp_bytes = buf.getvalue()
        dest = out_root / str(z) / str(x) / f"{y}.webp"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(webp_bytes)
        return z, len(webp_bytes)

    try:
        eff_workers = 1 if int(workers) <= 1 else min(int(workers), max(1, len(jobs)))
        if eff_workers <= 1:
            results = [_render_one(j) for j in jobs]
        else:
            with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                results = list(pool.map(_render_one, jobs))
    finally:
        for ds in opened_handles:
            try:
                ds.close()
            except Exception:
                pass

    by_zoom: dict[str, dict[str, int]] = {}
    total_bytes = 0
    for z, sz in results:
        total_bytes += sz
        z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
        z_entry["tile_count"] += 1
        z_entry["total_bytes"] += sz

    return {
        "tile_count": len(results),
        "total_bytes": total_bytes,
        "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
    }


def _stage_existing_raster_tiles(
    src_dir: Path,
    dst_dir: Path,
    *,
    min_zoom: int,
    max_zoom: int,
    webp_quality: int = 75,
) -> dict[str, Any]:
    src_root = Path(src_dir)
    dst_root = Path(dst_dir)
    dst_root.mkdir(parents=True, exist_ok=True)
    tile_count = 0
    total_bytes = 0
    by_zoom: dict[str, dict[str, int]] = {}

    for p in sorted(src_root.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext not in (".webp", ".png", ".jpg", ".jpeg"):
            continue
        parts = p.relative_to(src_root).parts
        if len(parts) != 3:
            continue
        try:
            z = int(parts[0])
            x = int(parts[1])
            y = int(Path(parts[2]).stem)
        except ValueError:
            continue
        if z < min_zoom or z > max_zoom:
            continue
        dest = dst_root / str(z) / str(x) / f"{y}.webp"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if ext == ".webp":
            raw = p.read_bytes()
        else:
            raw = transcode_to_webp(p.read_bytes(), quality=webp_quality, method=4)
        dest.write_bytes(raw)
        sz = len(raw)
        tile_count += 1
        total_bytes += sz
        z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
        z_entry["tile_count"] += 1
        z_entry["total_bytes"] += sz

    return {
        "tile_count": tile_count,
        "total_bytes": total_bytes,
        "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
    }


def fetch_eox_basemap_tiles(
    output_dir: Path,
    *,
    min_zoom: int = 0,
    max_zoom: int = 6,
    webp_quality: int = 75,
    workers: int = 8,
    session: Any | None = None,
    source_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch global `z0..max_zoom` EOX Sentinel-2 Cloudless tiles and transcode to WebP."""
    urls = source_urls or {}
    url_tpl = urls.get("eox") or urls.get("satellite") or EOX_S2_CLOUDLESS_URL
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    jobs: list[tuple[int, int, int, str]] = []
    for z in range(int(min_zoom), int(max_zoom) + 1):
        dim = 1 << z
        for x in range(dim):
            for y in range(dim):
                jobs.append((z, x, y, url_tpl.format(z=z, x=x, y=y)))

    def _fetch_one(job: tuple[int, int, int, str]) -> tuple[int, int, bool]:
        z, x, y, url = job
        data = _download_bytes(url, session=session, timeout=25, allow_404=True)
        if not data:
            return z, 0, False
        webp_bytes = transcode_to_webp(data, quality=webp_quality, method=4)
        dest = out_root / str(z) / str(x) / f"{y}.webp"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(webp_bytes)
        return z, len(webp_bytes), True

    eff_workers = 1 if session is not None or int(workers) <= 1 else min(int(workers), max(1, len(jobs)))
    if eff_workers <= 1:
        results = [_fetch_one(j) for j in jobs]
    else:
        with ThreadPoolExecutor(max_workers=eff_workers) as pool:
            results = list(pool.map(_fetch_one, jobs))

    tile_count = 0
    total_bytes = 0
    failed_tiles = 0
    by_zoom: dict[str, dict[str, int]] = {}
    for z, sz, ok in results:
        if not ok:
            failed_tiles += 1
            continue
        tile_count += 1
        total_bytes += sz
        z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
        z_entry["tile_count"] += 1
        z_entry["total_bytes"] += sz

    return {
        "tile_count": tile_count,
        "failed_tiles": failed_tiles,
        "total_bytes": total_bytes,
        "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
    }


def fetch_hybrid_dem_and_base_tiles(
    terrain_out_dir: Path,
    raster_out_dir: Path,
    *,
    min_zoom: int = 0,
    max_zoom: int = 6,
    webp_quality: int = 75,
    workers: int = 8,
    dem_tiles_dir: Path | None = None,
    tiles_dir: Path | None = None,
    session: Any | None = None,
    source_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build Terrain-RGB DEM tiles (`terrain-base`) and hypsometric/raster base tiles (`basemap`)."""
    urls = source_urls or {}
    t_out = Path(terrain_out_dir)
    r_out = Path(raster_out_dir)
    t_out.mkdir(parents=True, exist_ok=True)
    r_out.mkdir(parents=True, exist_ok=True)

    has_custom_raster = tiles_dir is not None and Path(tiles_dir).exists()
    raster_stats = (
        _stage_existing_raster_tiles(
            Path(tiles_dir),  # type: ignore[arg-type]
            r_out,
            min_zoom=min_zoom,
            max_zoom=max_zoom,
            webp_quality=webp_quality,
        )
        if has_custom_raster
        else {"tile_count": 0, "total_bytes": 0, "by_zoom": {}}
    )

    terrain_count = 0
    terrain_bytes = 0

    if dem_tiles_dir is not None and Path(dem_tiles_dir).exists():
        dem_src = Path(dem_tiles_dir)
        for p in sorted(dem_src.rglob("*")):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext not in (".webp", ".png"):
                continue
            parts = p.relative_to(dem_src).parts
            if len(parts) != 3:
                continue
            try:
                z = int(parts[0])
                x = int(parts[1])
                y = int(Path(parts[2]).stem)
            except ValueError:
                continue
            if z < min_zoom or z > max_zoom:
                continue
            if ext == ".png":
                elev_m = decode_terrarium_rgb(p.read_bytes())
                trgb_bytes = _encode_lossless_terrain_webp(elev_m)
            else:
                trgb_bytes = p.read_bytes()
                with Image.open(io.BytesIO(trgb_bytes)) as img:
                    elev_m = decode_terrain_rgb(np.asarray(img.convert("RGB"), dtype=np.uint8))

            dest_t = t_out / str(z) / str(x) / f"{y}.webp"
            dest_t.parent.mkdir(parents=True, exist_ok=True)
            dest_t.write_bytes(trgb_bytes)
            terrain_count += 1
            terrain_bytes += len(trgb_bytes)

            if not has_custom_raster:
                hyp_bytes = _hypsometric_webp_from_elev(elev_m, quality=webp_quality)
                dest_r = r_out / str(z) / str(x) / f"{y}.webp"
                dest_r.parent.mkdir(parents=True, exist_ok=True)
                dest_r.write_bytes(hyp_bytes)
                raster_stats["tile_count"] += 1
                raster_stats["total_bytes"] += len(hyp_bytes)
    else:
        url_tpl = urls.get("terrarium") or urls.get("dem") or TERRARIUM_DEM_URL
        jobs: list[tuple[int, int, int, str]] = []
        for z in range(int(min_zoom), int(max_zoom) + 1):
            dim = 1 << z
            for x in range(dim):
                for y in range(dim):
                    jobs.append((z, x, y, url_tpl.format(z=z, x=x, y=y)))

        def _fetch_dem_one(job: tuple[int, int, int, str]) -> tuple[int, int, bool]:
            z, x, y, url = job
            raw = _download_bytes(url, session=session, timeout=25, allow_404=True)
            if not raw:
                return 0, 0, False
            elev_m = decode_terrarium_rgb(raw)
            trgb_bytes = _encode_lossless_terrain_webp(elev_m)
            dest_t = t_out / str(z) / str(x) / f"{y}.webp"
            dest_t.parent.mkdir(parents=True, exist_ok=True)
            dest_t.write_bytes(trgb_bytes)
            r_sz = 0
            if not has_custom_raster:
                hyp_bytes = _hypsometric_webp_from_elev(elev_m, quality=webp_quality)
                dest_r = r_out / str(z) / str(x) / f"{y}.webp"
                dest_r.parent.mkdir(parents=True, exist_ok=True)
                dest_r.write_bytes(hyp_bytes)
                r_sz = len(hyp_bytes)
            return len(trgb_bytes), r_sz, True

        eff_workers = 1 if session is not None or int(workers) <= 1 else min(int(workers), max(1, len(jobs)))
        if eff_workers <= 1:
            results = [_fetch_dem_one(j) for j in jobs]
        else:
            with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                results = list(pool.map(_fetch_dem_one, jobs))

        for t_sz, r_sz, ok in results:
            if not ok:
                continue
            terrain_count += 1
            terrain_bytes += t_sz
            if not has_custom_raster:
                raster_stats["tile_count"] += 1
                raster_stats["total_bytes"] += r_sz

    return {
        "terrain_tiles": terrain_count,
        "terrain_bytes": terrain_bytes,
        "raster_tiles": raster_stats["tile_count"],
        "raster_bytes": raster_stats["total_bytes"],
    }


def _stage_mvt_pbf_tiles(
    vectors_dir: Path | None,
    dst_dir: Path,
    *,
    min_zoom: int,
    max_zoom: int,
) -> int:
    if vectors_dir is None or not Path(vectors_dir).exists():
        return 0
    vroot = Path(vectors_dir)
    pbfs = sorted(vroot.rglob("*.pbf"))
    if not pbfs:
        return 0
    dst_root = Path(dst_dir)
    count = 0
    for p in pbfs:
        parts = p.relative_to(vroot).parts
        if len(parts) < 3:
            continue
        z_str, x_str, y_file = parts[-3], parts[-2], parts[-1]
        try:
            z = int(z_str)
            int(x_str)
            int(Path(y_file).stem)
        except ValueError:
            continue
        if z < min_zoom or z > max_zoom:
            continue
        dest = dst_root / str(z) / x_str / y_file
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
        count += 1
    return count


def stage_basemap_assets(
    *,
    tier: str = "relief",
    dist_dir: Path,
    min_zoom: int = 0,
    max_zoom: int | None = None,
    webp_quality: int = 75,
    workers: int = 8,
    cache_dir: Path | None = None,
    tiles_dir: Path | None = None,
    dem_tiles_dir: Path | None = None,
    vectors_dir: Path | None = None,
    session: Any | None = None,
    source_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stage basemap raster, Terrain-RGB DEM, and compacted vector assets into `dist_dir`."""
    norm_tier = str(tier or "relief").strip().lower()
    if norm_tier not in ("relief", "satellite", "hybrid"):
        raise ValueError(f"Unsupported basemap tier {tier!r}; expected 'relief', 'satellite', or 'hybrid'.")

    eff_min_zoom = int(min_zoom)
    eff_max_zoom = 6 if max_zoom is None else int(max_zoom)
    if eff_min_zoom < 0 or eff_max_zoom > 10 or eff_min_zoom > eff_max_zoom:
        raise ValueError(f"Invalid basemap zoom range {eff_min_zoom}..{eff_max_zoom}")

    stage_root = Path(dist_dir)
    stage_root.mkdir(parents=True, exist_ok=True)
    basemap_tiles_out = stage_root / "tiles" / "basemap"
    terrain_tiles_out = stage_root / "tiles" / "terrain-base"
    mvt_tiles_out = stage_root / "tiles" / "basemap-vector"
    vectors_out = stage_root / "data" / "basemap_vectors.geojson"

    # Clean stale staged outputs from prior runs of different tiers
    for stale_dir in (basemap_tiles_out, terrain_tiles_out, mvt_tiles_out):
        if stale_dir.exists():
            shutil.rmtree(stale_dir)

    raster_tiles = 0
    terrain_tiles = 0
    vector_tiles = 0

    if norm_tier == "relief":
        if tiles_dir is not None and Path(tiles_dir).exists():
            r_stats = _stage_existing_raster_tiles(
                Path(tiles_dir),
                basemap_tiles_out,
                min_zoom=eff_min_zoom,
                max_zoom=eff_max_zoom,
                webp_quality=webp_quality,
            )
        else:
            r_stats = render_natural_earth_relief_tiles(
                basemap_tiles_out,
                min_zoom=eff_min_zoom,
                max_zoom=eff_max_zoom,
                webp_quality=webp_quality,
                workers=workers,
                cache_dir=cache_dir,
                session=session,
                source_urls=source_urls,
            )
        raster_tiles = int(r_stats["tile_count"])
    elif norm_tier == "satellite":
        if tiles_dir is not None and Path(tiles_dir).exists():
            r_stats = _stage_existing_raster_tiles(
                Path(tiles_dir),
                basemap_tiles_out,
                min_zoom=eff_min_zoom,
                max_zoom=eff_max_zoom,
                webp_quality=webp_quality,
            )
        else:
            r_stats = fetch_eox_basemap_tiles(
                basemap_tiles_out,
                min_zoom=eff_min_zoom,
                max_zoom=eff_max_zoom,
                webp_quality=webp_quality,
                workers=workers,
                session=session,
                source_urls=source_urls,
            )
        raster_tiles = int(r_stats["tile_count"])
    else:  # hybrid
        h_stats = fetch_hybrid_dem_and_base_tiles(
            terrain_tiles_out,
            basemap_tiles_out,
            min_zoom=eff_min_zoom,
            max_zoom=eff_max_zoom,
            webp_quality=webp_quality,
            workers=workers,
            dem_tiles_dir=dem_tiles_dir,
            tiles_dir=tiles_dir,
            session=session,
            source_urls=source_urls,
        )
        terrain_tiles = int(h_stats["terrain_tiles"])
        raster_tiles = int(h_stats["raster_tiles"])
        vector_tiles = _stage_mvt_pbf_tiles(
            vectors_dir,
            mvt_tiles_out,
            min_zoom=eff_min_zoom,
            max_zoom=max(8, eff_max_zoom),
        )

    vec_stats = build_compacted_natural_earth_vectors(
        vectors_out,
        cache_dir=cache_dir,
        vectors_dir=vectors_dir,
        session=session,
        source_urls=source_urls,
    )

    vector_max_zoom = 8 if norm_tier == "hybrid" else max(6, eff_max_zoom)
    return {
        "tier": norm_tier,
        "dist_dir": str(stage_root),
        "basemap_tiles_dir": str(basemap_tiles_out) if basemap_tiles_out.exists() else None,
        "terrain_base_dir": str(terrain_tiles_out) if terrain_tiles_out.exists() else None,
        "mvt_tiles_dir": str(mvt_tiles_out) if vector_tiles > 0 else None,
        "vectors_geojson_path": str(vectors_out) if vectors_out.is_file() else None,
        "min_zoom": eff_min_zoom,
        "max_zoom": eff_max_zoom,
        "vector_max_zoom": vector_max_zoom,
        "webp_quality": int(webp_quality),
        "attribution": TIER_ATTRIBUTIONS[norm_tier],
        "counts": {
            "raster_tiles": raster_tiles,
            "terrain_tiles": terrain_tiles,
            "vector_tiles": vector_tiles,
            "vector_features": int(vec_stats["feature_count"]),
        },
    }
