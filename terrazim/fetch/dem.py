"""Windowed GeoTIFF DEM fetcher (/vsicurl/ + streaming fallback) and Yosemite POIs."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
import requests
from pyproj import Transformer
from rasterio.crs import CRS
from rasterio.merge import merge
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds

from terrazim.config import (
    COPERNICUS_30M_URL,
    PILOT_BBOX,
    PILOT_DATA_DIR,
    PILOT_PAD_DEG,
    USGS_1M_URLS,
    USGS_10M_URL,
    get_padded_bbox,
)

logger = logging.getLogger(__name__)

NODATA_ELEV: float = -9999.0

GDAL_VSICURL_ENV: dict[str, str] = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    "GDAL_HTTP_TIMEOUT": "30",
    "GDAL_HTTP_MAX_RETRY": "3",
    "GDAL_HTTP_RETRY_DELAY": "2",
}

# MGRS 100km grid column/row letter tables (WGS84 / AA lettering scheme)
_MGRS_SET_COL_ORIGIN = {
    1: "ABCDEFGH",
    2: "JKLMNPQR",
    3: "STUVWXYZ",
    4: "ABCDEFGH",
    5: "JKLMNPQR",
    0: "STUVWXYZ",
}
_MGRS_ROW_ODD = "ABCDEFGHJKLMNPQRSTUV"
_MGRS_ROW_EVEN = "FGHJKLMNPQRSTUVABCDE"
_LAT_BANDS = "CDEFGHJKLMNPQRSTUVWXX"


def lonlat_to_mgrs(lon: float, lat: float, precision: int = 5) -> str:
    """Convert WGS84 `(lon, lat)` to an MGRS coordinate string (default 1m / 5-digit)."""
    zone = int((lon + 180.0) // 6.0) + 1
    band_idx = max(0, min(len(_LAT_BANDS) - 1, int((lat + 80.0) // 8.0)))
    band = _LAT_BANDS[band_idx]

    epsg = 32600 + zone if lat >= 0 else 32700 + zone
    transformer = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    easting, northing = transformer.transform(lon, lat)

    e_100k = int(easting // 100_000)
    n_100k = int(northing // 100_000)

    set_num = zone % 6
    col_letters = _MGRS_SET_COL_ORIGIN[set_num]
    col_letter = col_letters[(e_100k - 1) % 8]

    row_letters = _MGRS_ROW_ODD if (zone % 2 == 1) else _MGRS_ROW_EVEN
    row_letter = row_letters[n_100k % 20]

    e_rem = int(round(easting % 100_000)) % 100_000
    n_rem = int(round(northing % 100_000)) % 100_000
    div = 10 ** (5 - precision)
    e_str = f"{e_rem // div:0{precision}d}"
    n_str = f"{n_rem // div:0{precision}d}"
    return f"{zone}{band}{col_letter}{row_letter}{e_str}{n_str}"


def _clip_dataset_to_bbox(
    ds: rasterio.DatasetReader,
    bbox_4326: tuple[float, float, float, float],
    out_path: Path,
    *,
    nodata: float = NODATA_ELEV,
) -> Path | None:
    """Clip open `ds` to `bbox_4326` and write float32 GeoTIFF to `out_path`.

    Returns `None` if `bbox_4326` does not intersect the dataset.
    """
    src_crs = ds.crs or CRS.from_epsg(4326)
    target_bounds = transform_bounds(CRS.from_epsg(4326), src_crs, *bbox_4326, densify_pts=16)

    full_win = Window(0, 0, ds.width, ds.height)
    req_win = from_bounds(*target_bounds, transform=ds.transform)
    # Pad window by 2 pixels to guarantee full bbox coverage after rounding
    padded_win = Window(
        req_win.col_off - 2.0,
        req_win.row_off - 2.0,
        req_win.width + 4.0,
        req_win.height + 4.0,
    )
    try:
        clipped_win = padded_win.intersection(full_win)
    except rasterio.errors.WindowError:
        return None

    col_off = max(0, int(np.floor(clipped_win.col_off)))
    row_off = max(0, int(np.floor(clipped_win.row_off)))
    width = min(ds.width - col_off, int(np.ceil(clipped_win.width)))
    height = min(ds.height - row_off, int(np.ceil(clipped_win.height)))
    if width <= 0 or height <= 0:
        return None

    win = Window(col_off, row_off, width, height)
    data = ds.read(1, window=win).astype(np.float32)

    src_nodata = ds.nodata
    invalid = ~np.isfinite(data)
    if src_nodata is not None:
        if np.isnan(src_nodata):
            invalid |= np.isnan(data)
        else:
            invalid |= data == np.float32(src_nodata)
    # Guard against extreme sentinel values like -3.4e38
    invalid |= data < -1000.0
    data[invalid] = np.float32(nodata)

    win_transform = ds.window_transform(win)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": "float32",
        "crs": src_crs,
        "transform": win_transform,
        "nodata": nodata,
        "tiled": True,
        "blockxsize": min(256, max(16, (width // 16) * 16 or 16)),
        "blockysize": min(256, max(16, (height // 16) * 16 or 16)),
        "compress": "deflate",
    }
    with rasterio.open(out_path, "w", **profile) as dst:
        dst.write(data, 1)

    return out_path


def _streaming_download(url: str, dest_path: Path, timeout: int = 60) -> Path:
    """Download *url* via streaming HTTP GET to *dest_path*."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(url, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
    return dest_path


def _is_missing_remote_error(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    if resp is not None and getattr(resp, "status_code", None) in (404, 410):
        return True
    msg = str(exc).lower()
    return "http response code: 404" in msg or "404 client error" in msg or "404 not found" in msg or "notfound" in msg


def fetch_and_clip_geotiff(
    url: str,
    bbox_4326: tuple[float, float, float, float],
    out_path: Path,
    *,
    use_vsicurl: bool = True,
    nodata: float = NODATA_ELEV,
    missing_ok: bool = False,
) -> Path | None:
    """Fetch a windowed clip of a remote COG/GeoTIFF via `/vsicurl/` with HTTP fallback."""
    vsi_path = f"/vsicurl/{url}" if use_vsicurl and url.startswith(("http://", "https://")) else url

    if use_vsicurl and url.startswith(("http://", "https://")):
        try:
            with rasterio.Env(**GDAL_VSICURL_ENV):
                with rasterio.open(vsi_path) as ds:
                    return _clip_dataset_to_bbox(ds, bbox_4326, out_path, nodata=nodata)
        except Exception as exc:
            if missing_ok and _is_missing_remote_error(exc):
                logger.debug("Skipping absent remote tile %s (%s)", url, exc)
                return None
            logger.warning("vsicurl failed for %s (%s); falling back to streaming HTTP download", url, exc)

    if url.startswith(("http://", "https://")):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_tif = Path(tmpdir) / "source.tif"
            try:
                _streaming_download(url, tmp_tif)
            except requests.HTTPError as exc:
                if missing_ok and _is_missing_remote_error(exc):
                    logger.debug("Skipping absent remote tile %s (%s)", url, exc)
                    return None
                raise
            with rasterio.open(tmp_tif) as ds:
                return _clip_dataset_to_bbox(ds, bbox_4326, out_path, nodata=nodata)

    with rasterio.open(vsi_path) as ds:
        return _clip_dataset_to_bbox(ds, bbox_4326, out_path, nodata=nodata)


def _merge_geotiffs(part_paths: list[Path], out_path: Path, *, nodata: float = NODATA_ELEV) -> Path:
    """Merge multiple homogeneous-CRS GeoTIFF clips into a single float32 GeoTIFF."""
    if len(part_paths) == 1:
        part_paths[0].replace(out_path)
        return out_path

    datasets = [rasterio.open(p) for p in part_paths]
    try:
        mosaic, out_transform = merge(datasets, nodata=nodata)
        profile = datasets[0].profile.copy()
        height, width = mosaic.shape[1], mosaic.shape[2]
        profile.update(
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype="float32",
            transform=out_transform,
            nodata=nodata,
            tiled=True,
            blockxsize=256,
            blockysize=256,
            compress="deflate",
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(out_path, "w", **profile) as dst:
            dst.write(mosaic[0].astype(np.float32), 1)
    finally:
        for ds in datasets:
            ds.close()
    return out_path


def verify_dem_raster(
    path: Path,
    expected_bbox_4326: tuple[float, float, float, float],
    *,
    min_valid_elev_m: float = 500.0,
    max_valid_elev_m: float = 4500.0,
    require_full_coverage: bool = True,
) -> dict[str, Any]:
    """Verify clipped GeoTIFF covers `expected_bbox_4326` and holds valid elevation data."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"DEM raster missing: {path}")

    with rasterio.open(path) as ds:
        arr = ds.read(1).astype(np.float32)
        nd = ds.nodata if ds.nodata is not None else NODATA_ELEV
        valid = np.isfinite(arr) & (arr != np.float32(nd)) & (arr > -1000.0)
        valid_count = int(np.count_nonzero(valid))
        if valid_count == 0:
            raise ValueError(f"DEM raster {path} contains zero valid pixels")

        elev_min = float(np.min(arr[valid]))
        elev_max = float(np.max(arr[valid]))
        if elev_min < min_valid_elev_m or elev_max > max_valid_elev_m:
            raise ValueError(
                f"DEM raster {path} elevation range [{elev_min:.1f}, {elev_max:.1f}]m "
                f"outside expected [{min_valid_elev_m}, {max_valid_elev_m}]m"
            )

        b4326 = transform_bounds(ds.crs or CRS.from_epsg(4326), CRS.from_epsg(4326), *ds.bounds, densify_pts=16)
        ew, es, ee, en = expected_bbox_4326
        tol = 0.002
        covers = (
            b4326[0] <= ew + tol
            and b4326[1] <= es + tol
            and b4326[2] >= ee - tol
            and b4326[3] >= en - tol
        )
        if require_full_coverage and not covers:
            raise ValueError(
                f"DEM raster {path} bounds {b4326} do not cover expected bbox {expected_bbox_4326}"
            )

        return {
            "path": str(path),
            "crs": ds.crs.to_string() if ds.crs else "EPSG:4326",
            "width": ds.width,
            "height": ds.height,
            "bounds_4326": [round(float(v), 6) for v in b4326],
            "covers_bbox": bool(covers),
            "valid_pixels": valid_count,
            "total_pixels": int(arr.size),
            "min_elev_m": round(elev_min, 2),
            "max_elev_m": round(elev_max, 2),
        }


def generate_backcountry_pois(
    output_path: Path | None = None,
    *,
    dem_probe_path: Path | None = None,
) -> Path:
    """Generate deterministic `backcountry_pois.geojson` for the Yosemite pilot."""
    out = Path(output_path or (PILOT_DATA_DIR / "backcountry_pois.geojson"))
    out.parent.mkdir(parents=True, exist_ok=True)

    # Known verified coordinates & benchmark elevations in meters
    point_specs: list[dict[str, Any]] = [
        {
            "name": "El Capitan",
            "category": "summit_wall",
            "lon": -119.6377,
            "lat": 37.7341,
            "elev_m": 2307.0,
            "notes": "914m vertical granite monolith on north side of Yosemite Valley; classic big-wall landmark.",
        },
        {
            "name": "Half Dome",
            "category": "summit",
            "lon": -119.5332,
            "lat": 37.7459,
            "elev_m": 2694.0,
            "notes": "Iconic granodiorite dome at eastern valley head; cables route and primary LOS benchmark.",
        },
        {
            "name": "Upper Yosemite Falls",
            "category": "waterfall_crest",
            "lon": -119.5973,
            "lat": 37.7568,
            "elev_m": 1978.0,
            "notes": "Brink of Upper Yosemite Fall (435m drop) overlooking Yosemite Village and Sentinel Rock.",
        },
        {
            "name": "Yosemite Village",
            "category": "basecamp_hub",
            "lon": -119.5897,
            "lat": 37.7486,
            "elev_m": 1216.0,
            "notes": "Valley floor visitor center, SAR cache, and primary staging hub.",
        },
        {
            "name": "Camp 4",
            "category": "campground",
            "lon": -119.6025,
            "lat": 37.7418,
            "elev_m": 1218.0,
            "notes": "Historic climbers' walk-in camp below Columbia Boulder and Yosemite Falls.",
        },
        {
            "name": "Glacier Point",
            "category": "overlook",
            "lon": -119.5734,
            "lat": 37.7276,
            "elev_m": 2199.0,
            "notes": "South rim overlook ~975m above Curry Village with unobstructed LOS across Half Dome and Valley.",
        },
        {
            "name": "Sentinel Dome",
            "category": "summit",
            "lon": -119.5844,
            "lat": 37.7229,
            "elev_m": 2476.0,
            "notes": "360-degree granite dome on south rim; prime VHF/UHF/GMRS line-of-sight vantage.",
        },
        {
            "name": "Mirror Lake",
            "category": "water_feature",
            "lon": -119.5493,
            "lat": 37.7487,
            "elev_m": 1248.0,
            "notes": "Tenaya Canyon seasonal lake nestled directly beneath Half Dome's northwest face.",
        },
        {
            "name": "Merced River Flat Camp Bench",
            "category": "bivouac_zone",
            "lon": -119.6150,
            "lat": 37.7225,
            "elev_m": 1198.0,
            "notes": "Low-slope (<5 deg) alluvial bench along Merced River corridor suitable for field staging.",
        },
        {
            "name": "Sentinel Dome GMRS/SAR Repeater",
            "category": "comms_repeater",
            "lon": -119.5840,
            "lat": 37.7232,
            "elev_m": 2472.0,
            "notes": "Sample tactical GMRS Ch 18 / 462.625 MHz (+5 MHz) & 2m ham LOS relay covering Valley floor.",
        },
        {
            "name": "Glacier Point VHF Relay",
            "category": "comms_repeater",
            "lon": -119.5738,
            "lat": 37.7279,
            "elev_m": 2196.0,
            "notes": "Sample secondary VHF/LoRa Meshtastic node covering Tenaya Canyon and Half Dome approach.",
        },
    ]

    trail_specs: list[dict[str, Any]] = [
        {
            "name": "Merced River Valley Floor Corridor",
            "category": "trail",
            "elev_m": 1208.0,
            "notes": "Low-grade valley floor connector from Merced River Bench via Camp 4 to Yosemite Village and Mirror Lake.",
            "coords": [
                [-119.6150, 37.7225],
                [-119.6025, 37.7418],
                [-119.5897, 37.7486],
                [-119.5493, 37.7487],
            ],
        },
        {
            "name": "Four Mile Trail (Valley to Glacier Point)",
            "category": "trail",
            "elev_m": 1705.0,
            "notes": "Steep south-wall switchback corridor climbing 975m from Merced River corridor to Glacier Point & Sentinel Dome.",
            "coords": [
                [-119.6015, 37.7340],
                [-119.5910, 37.7310],
                [-119.5844, 37.7229],
                [-119.5734, 37.7276],
            ],
        },
        {
            "name": "Upper Yosemite Falls Trail",
            "category": "trail",
            "elev_m": 1620.0,
            "notes": "Exposed south-facing granite switchbacks ascending from Camp 4 to Upper Yosemite Falls crest.",
            "coords": [
                [-119.6025, 37.7418],
                [-119.6002, 37.7495],
                [-119.5973, 37.7568],
            ],
        },
        {
            "name": "Mist / Half Dome Approach Segment",
            "category": "trail",
            "elev_m": 1950.0,
            "notes": "Eastern canyon approach linking Mirror Lake basin toward Half Dome sub-dome and summit cables.",
            "coords": [
                [-119.5493, 37.7487],
                [-119.5415, 37.7468],
                [-119.5332, 37.7459],
            ],
        },
    ]

    features: list[dict[str, Any]] = []
    for spec in point_specs:
        lon, lat = spec["lon"], spec["lat"]
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {
                    "name": spec["name"],
                    "category": spec["category"],
                    "elev_m": spec["elev_m"],
                    "mgrs": lonlat_to_mgrs(lon, lat, precision=5),
                    "notes": spec["notes"],
                },
            }
        )

    for trail in trail_specs:
        mid = trail["coords"][len(trail["coords"]) // 2]
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": trail["coords"]},
                "properties": {
                    "name": trail["name"],
                    "category": trail["category"],
                    "elev_m": trail["elev_m"],
                    "mgrs": lonlat_to_mgrs(mid[0], mid[1], precision=5),
                    "notes": trail["notes"],
                },
            }
        )

    fc = {
        "type": "FeatureCollection",
        "name": "yosemite_backcountry_pois",
        "features": features,
    }
    out.write_text(json.dumps(fc, indent=2), encoding="utf-8")
    return out


def fetch_pilot_dem_bundle(
    data_dir: Path | None = None,
    *,
    bbox: tuple[float, float, float, float] = PILOT_BBOX,
    pad_deg: float = PILOT_PAD_DEG,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch & clip Copernicus 30m, USGS 10m, USGS 1m LiDAR, and POIs for Yosemite pilot."""
    out_dir = Path(data_dir or PILOT_DATA_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    padded_bbox = get_padded_bbox(bbox, pad_deg)
    # Expand base 30m/10m clip slightly beyond z12-15 tile edges so outer pilot tiles have 0m-cliff-free edges
    base_bbox = get_padded_bbox(bbox, max(pad_deg, 0.03))

    cop30_path = out_dir / "cop30.tif"
    usgs10m_path = out_dir / "usgs10m.tif"
    usgs1m_path = out_dir / "usgs1m.tif"
    pois_path = out_dir / "backcountry_pois.geojson"

    if force or not cop30_path.exists():
        logger.info("Fetching Copernicus 30m DEM clip -> %s", cop30_path)
        res = fetch_and_clip_geotiff(COPERNICUS_30M_URL, base_bbox, cop30_path)
        if res is None:
            raise RuntimeError("Copernicus 30m DEM failed to intersect padded Yosemite bbox")

    if force or not usgs10m_path.exists():
        logger.info("Fetching USGS 10m DEM clip -> %s", usgs10m_path)
        res = fetch_and_clip_geotiff(USGS_10M_URL, base_bbox, usgs10m_path)
        if res is None:
            raise RuntimeError("USGS 10m DEM failed to intersect padded Yosemite bbox")

    if force or not usgs1m_path.exists():
        logger.info("Fetching USGS 1m LiDAR clips -> %s", usgs1m_path)
        part_paths: list[Path] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            for idx, url in enumerate(USGS_1M_URLS):
                part_path = Path(tmpdir) / f"usgs1m_part_{idx}.tif"
                clipped = fetch_and_clip_geotiff(url, padded_bbox, part_path)
                if clipped is not None:
                    part_paths.append(clipped)
            if not part_paths:
                raise RuntimeError("No USGS 1m LiDAR tiles intersected padded Yosemite bbox")
            _merge_geotiffs(part_paths, usgs1m_path)

    generate_backcountry_pois(pois_path)

    verifications = {
        "cop30": verify_dem_raster(cop30_path, padded_bbox, require_full_coverage=True),
        "usgs10m": verify_dem_raster(usgs10m_path, padded_bbox, require_full_coverage=True),
        "usgs1m": verify_dem_raster(usgs1m_path, padded_bbox, require_full_coverage=False),
        "pois": str(pois_path),
        "padded_bbox": list(padded_bbox),
    }
    return verifications
