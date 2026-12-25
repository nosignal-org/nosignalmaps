"""Dual-tier EOX Sentinel-2 Cloudless + USGS ImageryOnly tile fetcher & lossy WebP transcoder."""

from __future__ import annotations

import io
import logging
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import mercantile
import numpy as np
import rasterio
import requests
from PIL import Image, features as pil_features
from rasterio.crs import CRS
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject, transform_bounds

logger = logging.getLogger(__name__)

EOX_S2_CLOUDLESS_URL = (
    "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2023_3857/default/GoogleMapsCompatible/{z}/{y}/{x}.jpg"
)
USGS_IMAGERY_ONLY_URL = (
    "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}"
)

EOX_LICENSE_ID = "CC-BY-NC-SA-4.0"
EOX_ATTRIBUTION = (
    "Sentinel-2 cloudless - https://s2maps.eu by EOX IT Services GmbH "
    "(Contains modified Copernicus Sentinel data 2023; CC-BY-NC-SA 4.0 — NonCommercial)"
)
USGS_ATTRIBUTION = "USGS The National Map: Orthoimagery (Public Domain)"
NAIP_COG_ATTRIBUTION = "USDA NAIP 2024 0.6m COG via Planetary Computer (Public Domain)"
COMBINED_ATTRIBUTION = f"{EOX_ATTRIBUTION} · {USGS_ATTRIBUTION}"
PC_STAC_SEARCH_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
PC_NAIP_TOKEN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token/naip"

_THREAD_LOCAL = threading.local()
_SUPPORTED_FORMATS = ("webp", "avif")


def quality_for_zoom(z: int, *, base_quality: int = 75, taper: bool = True) -> int:
    """Return encoding quality for zoom *z* (tapered `80 -> 72 -> 65` when `taper=True`)."""
    if not taper:
        return int(base_quality)
    zi = int(z)
    if zi <= 12:
        return 80
    if zi <= 15:
        return 72
    return 65


def tile_entropy_stats(img: Image.Image) -> tuple[float, int]:
    """Return `(grayscale_std, dynamic_range)` for an image tile."""
    gray = np.asarray(img.convert("L"), dtype=np.float32)
    if gray.size == 0:
        return (0.0, 0)
    std_val = float(np.std(gray))
    dyn_range = int(np.max(gray) - np.min(gray))
    return (std_val, dyn_range)


def should_entropy_gate_tile(
    img: Image.Image,
    z: int,
    *,
    min_zoom: int | None = 11,
    std_threshold: float = 4.5,
    range_threshold: int = 18,
) -> tuple[bool, float]:
    """Return `(skip_tile, grayscale_std)` for uniform tiles at or above `min_zoom`."""
    if min_zoom is None or int(z) < int(min_zoom):
        return (False, 0.0)
    std_val, dyn_range = tile_entropy_stats(img)
    skip = std_val < float(std_threshold) and dyn_range < int(range_threshold)
    return (skip, std_val)


def _avif_supported() -> bool:
    try:
        return bool(pil_features.check("avif"))
    except Exception:
        return "AVIF" in Image.SAVE


def encode_image_tile(
    img: Image.Image,
    *,
    tile_format: str = "webp",
    quality: int = 75,
    method: int = 4,
) -> bytes:
    """Encode a PIL Image into compact lossy WebP or optional AVIF RGB bytes."""
    fmt = str(tile_format or "webp").strip().lower()
    if fmt not in _SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported tile format {tile_format!r}; expected one of {_SUPPORTED_FORMATS}")
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    buf = io.BytesIO()
    if fmt == "avif":
        if not _avif_supported():
            raise RuntimeError(
                "AVIF encoding requested (--format avif), but this Pillow build lacks AVIF codec support."
            )
        rgb.save(buf, format="AVIF", quality=int(quality), speed=6)
    else:
        rgb.save(buf, format="WEBP", lossless=False, quality=int(quality), method=int(method))
    return buf.getvalue()


def transcode_imagery_tile(
    raw_bytes: bytes,
    *,
    tile_format: str = "webp",
    quality: int = 75,
    method: int = 4,
) -> bytes:
    """Convert raw JPEG/PNG/WEBP tile bytes into compact lossy WebP or AVIF RGB bytes."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        return encode_image_tile(img, tile_format=tile_format, quality=quality, method=method)


def transcode_to_webp(raw_bytes: bytes, *, quality: int = 75, method: int = 4) -> bytes:
    """Convert raw JPEG/PNG/WEBP tile bytes into compact lossy WebP RGB bytes."""
    return transcode_imagery_tile(raw_bytes, tile_format="webp", quality=quality, method=method)


def _parse_retry_after(raw_val: Any) -> float | None:
    if raw_val is None:
        return None
    s = str(raw_val).strip()
    if not s:
        return None
    try:
        secs = float(s)
        if math.isfinite(secs) and secs >= 0:
            return min(120.0, max(1.0, secs))
    except ValueError:
        return None
    return None


class AdaptiveRateLimiter:
    """Thread-safe adaptive token bucket with multiplicative 429 backoff and slow recovery."""

    def __init__(
        self,
        max_rps: float = 0.0,
        *,
        min_rps: float = 1.0,
        recovery_step: float = 0.5,
        recovery_streak: int = 100,
    ) -> None:
        self.max_rps = float(max_rps)
        self.min_rps = min(float(min_rps), self.max_rps) if self.max_rps > 0 else 0.0
        self.current_rps = self.max_rps
        self.recovery_step = float(recovery_step)
        self.recovery_streak = int(recovery_streak)
        self._lock = threading.Lock()
        self._next_allowed = 0.0
        self._pause_until = 0.0
        self._clean_streak = 0
        self.rate_limit_hits = 0

    @property
    def enabled(self) -> bool:
        return self.max_rps > 0

    def acquire(self) -> None:
        if not self.enabled:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                wait_for = max(self._pause_until, self._next_allowed) - now
                if wait_for <= 0:
                    interval = 1.0 / max(self.current_rps, self.min_rps, 0.1)
                    self._next_allowed = now + interval
                    return
            time.sleep(min(wait_for, 1.0))

    def on_rate_limited(self, retry_after_s: float | None = None, attempt: int = 0) -> float:
        with self._lock:
            self.rate_limit_hits += 1
            self._clean_streak = 0
            if self.enabled:
                self.current_rps = max(self.min_rps, self.current_rps * 0.5)
            delay = (
                min(120.0, max(1.0, float(retry_after_s)))
                if retry_after_s is not None
                else min(60.0, 2.0 ** (attempt + 1))
            )
            now = time.monotonic()
            self._pause_until = max(self._pause_until, now + delay)
            return delay

    def on_success(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._clean_streak += 1
            if self._clean_streak >= self.recovery_streak and self.current_rps < self.max_rps:
                self.current_rps = min(self.max_rps, self.current_rps + self.recovery_step)
                self._clean_streak = 0


def _get_session(provided: Any | None) -> Any:
    if provided is not None:
        return provided
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update({"User-Agent": "NoSignalMaps-Imagery/0.2"})
        _THREAD_LOCAL.session = sess
    return sess


def imagery_url_for_tile(
    z: int,
    x: int,
    y: int,
    *,
    split_zoom: int = 12,
    source_mode: str = "auto",
) -> tuple[str, str]:
    """Return `(source_key, url)` selecting EOX S2 (`source_mode='eox'` or `z <= split_zoom`) or USGS."""
    mode = str(source_mode or "auto").strip().lower()
    if mode == "eox" or z <= split_zoom:
        return ("eox_s2", EOX_S2_CLOUDLESS_URL.format(z=z, x=x, y=y))
    return ("usgs_naip", USGS_IMAGERY_ONLY_URL.format(z=z, x=x, y=y))


def fetch_imagery_tiles(
    bbox: tuple[float, float, float, float],
    output_dir: Path,
    *,
    min_zoom: int = 0,
    max_zoom: int = 15,
    split_zoom: int = 12,
    webp_quality: int = 75,
    webp_method: int = 4,
    workers: int = 16,
    taper_quality: bool = False,
    entropy_gate_min_zoom: int | None = None,
    entropy_gate_std: float = 4.5,
    entropy_gate_range: int = 18,
    tile_format: str = "webp",
    max_rps: float = 0.0,
    source_mode: str = "auto",
    skip_existing: bool = True,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    rate_limiter: AdaptiveRateLimiter | None = None,
    session: Any | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Download satellite/aerial tiles with optional tapering, entropy gating, AVIF, and 429 pacing."""
    w, s, e, n = (float(v) for v in bbox)
    if w >= e or s >= n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")

    fmt = str(tile_format or "webp").strip().lower()
    if fmt not in _SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported tile format {tile_format!r}; expected one of {_SUPPORTED_FORMATS}")
    if fmt == "avif" and not _avif_supported():
        raise RuntimeError(
            "AVIF encoding requested (--format avif), but this Pillow build lacks AVIF codec support."
        )

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    limiter = rate_limiter if rate_limiter is not None else AdaptiveRateLimiter(max_rps=max_rps)

    jobs: list[tuple[int, int, int, str, str]] = []
    for z in range(int(min_zoom), int(max_zoom) + 1):
        for t in mercantile.tiles(w, s, e, n, [z]):
            src_key, url = imagery_url_for_tile(t.z, t.x, t.y, split_zoom=split_zoom, source_mode=source_mode)
            jobs.append((t.z, t.x, t.y, src_key, url))

    total_jobs = len(jobs)
    done_lock = threading.Lock()
    done_count = 0

    def _emit_progress(done_n: int, extra_ok: bool) -> None:
        if progress_callback is None:
            return
        if done_n == total_jobs or done_n % 250 == 0:
            progress_callback(
                {
                    "done": done_n,
                    "total": total_jobs,
                    "effective_rps": round(limiter.current_rps, 2),
                    "rate_limit_hits": limiter.rate_limit_hits,
                    "last_ok": extra_ok,
                }
            )

    def _process_one(job: tuple[int, int, int, str, str]) -> tuple[int, str, int, str]:
        nonlocal done_count
        z, x, y, src_key, url = job
        dest = out_root / str(z) / str(x) / f"{y}.{fmt}"
        if skip_existing and dest.is_file():
            try:
                sz = dest.stat().st_size
                if sz > 0:
                    with done_lock:
                        done_count += 1
                        cur_done = done_count
                    _emit_progress(cur_done, True)
                    return (z, src_key, sz, "skipped_existing")
            except OSError:
                pass

        http = _get_session(session)
        q = quality_for_zoom(z, base_quality=webp_quality, taper=taper_quality)
        last_err: Exception | None = None
        for attempt in range(5):
            try:
                limiter.acquire()
                resp = http.get(url, timeout=timeout)
                status = getattr(resp, "status_code", 200)
                if status == 404:
                    limiter.on_success()
                    with done_lock:
                        done_count += 1
                        cur_done = done_count
                    _emit_progress(cur_done, False)
                    return (z, src_key, 0, "missing")
                if status in (429, 503):
                    hdrs = getattr(resp, "headers", None) or {}
                    retry_after = _parse_retry_after(
                        hdrs.get("Retry-After") if hasattr(hdrs, "get") else None
                    )
                    limiter.on_rate_limited(retry_after_s=retry_after, attempt=attempt)
                    last_err = RuntimeError(f"HTTP {status} rate-limited")
                    continue
                if status >= 400:
                    resp.raise_for_status()
                raw = resp.content
                if not raw:
                    limiter.on_success()
                    with done_lock:
                        done_count += 1
                        cur_done = done_count
                    _emit_progress(cur_done, False)
                    return (z, src_key, 0, "missing")
                limiter.on_success()
                with Image.open(io.BytesIO(raw)) as img:
                    skip_tile, _std = should_entropy_gate_tile(
                        img,
                        z,
                        min_zoom=entropy_gate_min_zoom,
                        std_threshold=entropy_gate_std,
                        range_threshold=entropy_gate_range,
                    )
                    if skip_tile:
                        with done_lock:
                            done_count += 1
                            cur_done = done_count
                        _emit_progress(cur_done, True)
                        return (z, src_key, len(raw), "gated")
                    encoded = encode_image_tile(img, tile_format=fmt, quality=q, method=webp_method)
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp_dest = dest.with_suffix(f".{fmt}.part")
                tmp_dest.write_bytes(encoded)
                tmp_dest.replace(dest)
                with done_lock:
                    done_count += 1
                    cur_done = done_count
                _emit_progress(cur_done, True)
                return (z, src_key, len(encoded), "ok")
            except Exception as exc:
                last_err = exc
                if attempt < 4:
                    time.sleep(min(8.0, 0.5 * (2 ** attempt)))
        logger.warning("Imagery tile z%d/%d/%d (%s) failed: %s", z, x, y, src_key, last_err)
        with done_lock:
            done_count += 1
            cur_done = done_count
        _emit_progress(cur_done, False)
        return (z, src_key, 0, "failed")

    eff_workers = 1 if session is not None or int(workers) <= 1 else min(int(workers), max(1, len(jobs)))
    if eff_workers <= 1:
        results = [_process_one(j) for j in jobs]
    else:
        with ThreadPoolExecutor(max_workers=eff_workers) as pool:
            results = list(pool.map(_process_one, jobs))

    eox_tiles = 0
    usgs_tiles = 0
    failed_tiles = 0
    gated_tiles = 0
    gated_bytes_saved = 0
    skipped_existing = 0
    total_bytes = 0
    by_zoom: dict[str, dict[str, int]] = {}

    for z, src_key, sz, outcome in results:
        if outcome == "gated":
            gated_tiles += 1
            gated_bytes_saved += sz
            continue
        if outcome not in ("ok", "skipped_existing"):
            failed_tiles += 1
            continue
        if outcome == "skipped_existing":
            skipped_existing += 1
        total_bytes += sz
        if src_key == "eox_s2":
            eox_tiles += 1
        else:
            usgs_tiles += 1
        z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
        z_entry["tile_count"] += 1
        z_entry["total_bytes"] += sz

    attribution = EOX_ATTRIBUTION if str(source_mode).lower() == "eox" else COMBINED_ATTRIBUTION
    return {
        "eox_tiles": eox_tiles,
        "usgs_tiles": usgs_tiles,
        "total_tiles": eox_tiles + usgs_tiles,
        "failed_tiles": failed_tiles,
        "gated_tiles": gated_tiles,
        "gated_bytes_saved": gated_bytes_saved,
        "skipped_existing": skipped_existing,
        "rate_limit_hits": limiter.rate_limit_hits,
        "effective_rps": round(limiter.current_rps, 2),
        "tile_format": fmt,
        "taper_quality": bool(taper_quality),
        "total_bytes": total_bytes,
        "webp_quality": int(webp_quality),
        "attribution": attribution,
        "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
    }


def _shrink_bbox(bbox: tuple[float, float, float, float], keep_fraction: float) -> tuple[float, float, float, float]:
    w, s, e, n = (float(v) for v in bbox)
    cx = (w + e) * 0.5
    cy = (s + n) * 0.5
    hw = (e - w) * 0.5 * keep_fraction
    hh = (n - s) * 0.5 * keep_fraction
    return (round(cx - hw, 5), round(cy - hh, 5), round(cx + hw, 5), round(cy + hh, 5))


def _expand_bbox(bbox: tuple[float, float, float, float], scale_factor: float) -> tuple[float, float, float, float]:
    return _shrink_bbox(bbox, scale_factor)


def _clamp_bbox(
    bbox: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    return (
        max(outer[0], bbox[0]),
        max(outer[1], bbox[1]),
        min(outer[2], bbox[2]),
        min(outer[3], bbox[3]),
    )


def build_nested_uhd_bboxes(
    focal_bbox: tuple[float, float, float, float],
    outer_bbox: tuple[float, float, float, float] | None = None,
) -> dict[int, tuple[float, float, float, float]]:
    """Build concentric focal UHD bboxes for `z16` (1.7×), `z17` (1.0×), `z18` (0.62×), `z19` (0.38×)."""
    z16 = _expand_bbox(focal_bbox, 1.7)
    z17 = _shrink_bbox(focal_bbox, 1.0)
    z18 = _shrink_bbox(focal_bbox, 0.62)
    z19 = _shrink_bbox(focal_bbox, 0.38)
    if outer_bbox is not None:
        z16 = _clamp_bbox(z16, outer_bbox)
        z17 = _clamp_bbox(z17, outer_bbox)
        z18 = _clamp_bbox(z18, outer_bbox)
        z19 = _clamp_bbox(z19, outer_bbox)
    return {16: z16, 17: z17, 18: z18, 19: z19}


def fetch_naip_cog_uhd_tiles(
    focal_zoom_bboxes: dict[int, tuple[float, float, float, float]],
    output_dir: Path,
    *,
    webp_quality: int = 78,
    webp_method: int = 4,
    session: Any | None = None,
    timeout: int = 25,
) -> dict[str, Any]:
    """Slice 2024 0.6m USDA NAIP COGs (Planetary Computer) into `z16–z19` WebP tiles."""
    if not focal_zoom_bboxes:
        return {"tile_count": 0, "total_bytes": 0, "zoom_bounds": {}, "by_zoom": {}, "source": NAIP_COG_ATTRIBUTION}

    all_boxes = list(focal_zoom_bboxes.values())
    outer = (
        min(b[0] for b in all_boxes),
        min(b[1] for b in all_boxes),
        max(b[2] for b in all_boxes),
        max(b[3] for b in all_boxes),
    )

    http = _get_session(session)
    stac_resp = http.post(
        PC_STAC_SEARCH_URL,
        json={"collections": ["naip"], "bbox": list(outer), "limit": 24},
        timeout=timeout,
    )
    stac_resp.raise_for_status()
    items = (stac_resp.json() or {}).get("features") or []
    # Newest NAIP vintage first
    items.sort(key=lambda it: str((it.get("properties") or {}).get("datetime") or ""), reverse=True)
    # Keep newest mosaic covering distinct quad keys (first 6 newest items is plenty)
    seen_quads: set[str] = set()
    signed_hrefs: list[str] = []
    token_resp = http.get(PC_NAIP_TOKEN_URL, timeout=timeout)
    token_resp.raise_for_status()
    sas_token = str((token_resp.json() or {}).get("token") or "")

    for it in items:
        item_id = str(it.get("id") or "")
        # Quad key like ut_m_3711249_nw_12_060 -> first 5 segments before date
        parts = item_id.split("_")
        quad_key = "_".join(parts[:-1]) if len(parts) > 2 else item_id
        if quad_key in seen_quads:
            continue
        href = ((it.get("assets") or {}).get("image") or {}).get("href")
        if not href:
            continue
        seen_quads.add(quad_key)
        sep = "&" if "?" in href else "?"
        signed_hrefs.append(f"{href}{sep}{sas_token}" if sas_token else href)
        if len(signed_hrefs) >= 8:
            break

    if not signed_hrefs:
        raise RuntimeError(f"No NAIP COG assets found via Planetary Computer for {outer}")

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    dst_crs = CRS.from_epsg(3857)
    by_zoom: dict[str, dict[str, int]] = {}
    actual_zoom_bounds: dict[str, list[float]] = {}
    total_tiles = 0
    total_bytes = 0

    with rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
        CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif,.tiff",
        VSI_CACHE="TRUE",
        VSI_CACHE_SIZE="67108864",
    ):
        datasets = [rasterio.open(u) for u in signed_hrefs]
        try:
            ds_bounds_3857 = [
                transform_bounds(ds.crs, dst_crs, *ds.bounds, densify_pts=8)
                for ds in datasets
            ]
            for z in sorted(focal_zoom_bboxes):
                zb = focal_zoom_bboxes[z]
                tiles = list(mercantile.tiles(*zb, [z]))
                if not tiles:
                    continue
                zw_min, zs_min, ze_max, zn_max = 180.0, 90.0, -180.0, -90.0
                z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
                for t in tiles:
                    xb = mercantile.xy_bounds(t)
                    dst_transform = from_bounds(xb.left, xb.bottom, xb.right, xb.top, 256, 256)
                    canvas = np.zeros((3, 256, 256), dtype=np.uint8)
                    any_painted = False
                    for ds, db in zip(datasets, ds_bounds_3857):
                        if db[2] <= xb.left or db[0] >= xb.right or db[3] <= xb.bottom or db[1] >= xb.top:
                            continue
                        tmp = np.zeros((3, 256, 256), dtype=np.uint8)
                        reproject(
                            source=rasterio.band(ds, [1, 2, 3]),
                            destination=tmp,
                            src_transform=ds.transform,
                            src_crs=ds.crs,
                            dst_transform=dst_transform,
                            dst_crs=dst_crs,
                            src_nodata=0,
                            dst_nodata=0,
                            resampling=Resampling.cubic,
                        )
                        if not any_painted:
                            canvas = tmp
                            any_painted = bool(np.any(canvas > 0))
                        else:
                            fill_mask = (canvas[0] == 0) & (canvas[1] == 0) & (canvas[2] == 0)
                            if np.any(fill_mask):
                                canvas[:, fill_mask] = tmp[:, fill_mask]
                            if not np.any((canvas[0] == 0) & (canvas[1] == 0) & (canvas[2] == 0)):
                                break
                    if not any_painted:
                        continue
                    rgb = np.transpose(canvas, (1, 2, 0))
                    buf = io.BytesIO()
                    Image.fromarray(rgb, mode="RGB").save(
                        buf, format="WEBP", lossless=False, quality=int(webp_quality), method=int(webp_method)
                    )
                    webp_bytes = buf.getvalue()
                    dest = out_root / str(t.z) / str(t.x) / f"{t.y}.webp"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(webp_bytes)

                    ll = mercantile.bounds(t)
                    zw_min = min(zw_min, ll.west)
                    zs_min = min(zs_min, ll.south)
                    ze_max = max(ze_max, ll.east)
                    zn_max = max(zn_max, ll.north)
                    total_tiles += 1
                    total_bytes += len(webp_bytes)
                    z_entry["tile_count"] += 1
                    z_entry["total_bytes"] += len(webp_bytes)
                if z_entry["tile_count"] > 0:
                    actual_zoom_bounds[str(z)] = [
                        round(zw_min, 6),
                        round(zs_min, 6),
                        round(ze_max, 6),
                        round(zn_max, 6),
                    ]
        finally:
            for ds in datasets:
                ds.close()

    return {
        "tile_count": total_tiles,
        "total_bytes": total_bytes,
        "zoom_bounds": actual_zoom_bounds,
        "by_zoom": by_zoom,
        "source": NAIP_COG_ATTRIBUTION,
    }


def fetch_naip_cog_tiles(
    bbox: tuple[float, float, float, float],
    zooms: list[int] | range,
    output_dir: Path,
    *,
    taper_quality: bool = True,
    entropy_gate_min_zoom: int | None = 11,
    entropy_gate_std: float = 4.5,
    entropy_gate_range: int = 18,
    tile_format: str = "webp",
    webp_quality: int = 72,
    webp_method: int = 4,
    session: Any | None = None,
    timeout: int = 25,
) -> dict[str, Any]:
    """Slice USDA NAIP COGs via Planetary Computer STAC `/vsicurl/` for arbitrary zooms (e.g. z14-z15)."""
    zoom_list = sorted({int(z) for z in zooms})
    if not zoom_list:
        return {
            "tile_count": 0,
            "gated_tiles": 0,
            "total_bytes": 0,
            "zoom_bounds": {},
            "by_zoom": {},
            "source": NAIP_COG_ATTRIBUTION,
        }
    fmt = str(tile_format or "webp").strip().lower()
    if fmt == "avif" and not _avif_supported():
        raise RuntimeError(
            "AVIF encoding requested (--format avif), but this Pillow build lacks AVIF codec support."
        )

    http = _get_session(session)
    stac_resp = http.post(
        PC_STAC_SEARCH_URL,
        json={"collections": ["naip"], "bbox": list(bbox), "limit": 64},
        timeout=timeout,
    )
    stac_resp.raise_for_status()
    items = (stac_resp.json() or {}).get("features") or []
    items.sort(key=lambda it: str((it.get("properties") or {}).get("datetime") or ""), reverse=True)
    token_resp = http.get(PC_NAIP_TOKEN_URL, timeout=timeout)
    token_resp.raise_for_status()
    sas_token = str((token_resp.json() or {}).get("token") or "")

    seen_quads: set[str] = set()
    signed_hrefs: list[str] = []
    for it in items:
        item_id = str(it.get("id") or "")
        parts = item_id.split("_")
        quad_key = "_".join(parts[:-1]) if len(parts) > 2 else item_id
        if quad_key in seen_quads:
            continue
        href = ((it.get("assets") or {}).get("image") or {}).get("href")
        if not href:
            continue
        seen_quads.add(quad_key)
        sep = "&" if "?" in href else "?"
        signed_hrefs.append(f"{href}{sep}{sas_token}" if sas_token else href)

    if not signed_hrefs:
        raise RuntimeError(f"No NAIP COG assets found via Planetary Computer for {bbox}")

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    dst_crs = CRS.from_epsg(3857)
    by_zoom: dict[str, dict[str, int]] = {}
    actual_zoom_bounds: dict[str, list[float]] = {}
    total_tiles = 0
    gated_tiles = 0
    total_bytes = 0

    with rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
        CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif,.tiff",
        VSI_CACHE="TRUE",
        VSI_CACHE_SIZE="67108864",
    ):
        datasets = [rasterio.open(u) for u in signed_hrefs]
        try:
            ds_bounds_3857 = [
                transform_bounds(ds.crs, dst_crs, *ds.bounds, densify_pts=8)
                for ds in datasets
            ]
            for z in zoom_list:
                tiles = list(mercantile.tiles(*bbox, [z]))
                if not tiles:
                    continue
                q = quality_for_zoom(z, base_quality=webp_quality, taper=taper_quality)
                zw_min, zs_min, ze_max, zn_max = 180.0, 90.0, -180.0, -90.0
                z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
                for t in tiles:
                    xb = mercantile.xy_bounds(t)
                    dst_transform = from_bounds(xb.left, xb.bottom, xb.right, xb.top, 256, 256)
                    canvas = np.zeros((3, 256, 256), dtype=np.uint8)
                    any_painted = False
                    for ds, db in zip(datasets, ds_bounds_3857):
                        if db[2] <= xb.left or db[0] >= xb.right or db[3] <= xb.bottom or db[1] >= xb.top:
                            continue
                        tmp = np.zeros((3, 256, 256), dtype=np.uint8)
                        reproject(
                            source=rasterio.band(ds, [1, 2, 3]),
                            destination=tmp,
                            src_transform=ds.transform,
                            src_crs=ds.crs,
                            dst_transform=dst_transform,
                            dst_crs=dst_crs,
                            src_nodata=0,
                            dst_nodata=0,
                            resampling=Resampling.cubic,
                        )
                        if not any_painted:
                            canvas = tmp
                            any_painted = bool(np.any(canvas > 0))
                        else:
                            fill_mask = (canvas[0] == 0) & (canvas[1] == 0) & (canvas[2] == 0)
                            if np.any(fill_mask):
                                canvas[:, fill_mask] = tmp[:, fill_mask]
                            if not np.any((canvas[0] == 0) & (canvas[1] == 0) & (canvas[2] == 0)):
                                break
                    if not any_painted:
                        continue
                    img = Image.fromarray(np.transpose(canvas, (1, 2, 0)), mode="RGB")
                    skip_tile, _std = should_entropy_gate_tile(
                        img,
                        z,
                        min_zoom=entropy_gate_min_zoom,
                        std_threshold=entropy_gate_std,
                        range_threshold=entropy_gate_range,
                    )
                    if skip_tile:
                        gated_tiles += 1
                        continue
                    encoded = encode_image_tile(img, tile_format=fmt, quality=q, method=webp_method)
                    dest = out_root / str(t.z) / str(t.x) / f"{t.y}.{fmt}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(encoded)
                    ll = mercantile.bounds(t)
                    zw_min = min(zw_min, ll.west)
                    zs_min = min(zs_min, ll.south)
                    ze_max = max(ze_max, ll.east)
                    zn_max = max(zn_max, ll.north)
                    total_tiles += 1
                    total_bytes += len(encoded)
                    z_entry["tile_count"] += 1
                    z_entry["total_bytes"] += len(encoded)
                if z_entry["tile_count"] > 0:
                    actual_zoom_bounds[str(z)] = [
                        round(zw_min, 6),
                        round(zs_min, 6),
                        round(ze_max, 6),
                        round(zn_max, 6),
                    ]
        finally:
            for ds in datasets:
                ds.close()

    return {
        "tile_count": total_tiles,
        "gated_tiles": gated_tiles,
        "total_bytes": total_bytes,
        "zoom_bounds": actual_zoom_bounds,
        "by_zoom": by_zoom,
        "source": NAIP_COG_ATTRIBUTION,
    }
