"""Dual-tier EOX Sentinel-2 Cloudless + USGS ImageryOnly tile fetcher & lossy WebP transcoder."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import random
import re
import tarfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import mercantile
import numpy as np
import rasterio
import requests
from PIL import Image, features as pil_features
from rasterio.crs import CRS
from rasterio.transform import Affine, from_bounds
from rasterio.warp import Resampling, reproject, transform_bounds
from rasterio.windows import Window, from_bounds as window_from_bounds, transform as window_transform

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


def tile_purity_stats(img: Image.Image) -> dict[str, float | int]:
    """Compute tile purity metrics: `valid_frac`, `mean_luma`, `std_luma`, `dyn_range`."""
    arr = np.asarray(img)
    if arr.size == 0:
        return {"valid_frac": 0.0, "mean_luma": 0.0, "std_luma": 0.0, "dyn_range": 0}
    if arr.ndim == 2:
        valid_mask = arr > 0
        gray = arr.astype(np.float32)
    else:
        rgb = arr[..., :3]
        valid_mask = np.any(rgb > 0, axis=-1)
        if arr.shape[-1] >= 4:
            valid_mask = valid_mask & (arr[..., 3] >= 250)
        gray = np.asarray(img.convert("L"), dtype=np.float32)
    valid_frac = float(np.mean(valid_mask))
    mean_luma = float(np.mean(gray))
    std_luma = float(np.std(gray))
    dyn_range = int(np.max(gray) - np.min(gray))
    return {
        "valid_frac": round(valid_frac, 6),
        "mean_luma": round(mean_luma, 3),
        "std_luma": round(std_luma, 3),
        "dyn_range": dyn_range,
    }


def evaluate_tile_purity(
    img: Image.Image,
    z: int,
    *,
    min_zoom: int | None = 11,
    min_valid_frac: float | None = 0.99,
    cloud_luma_threshold: float = 240.0,
    cloud_std_threshold: float = 10.0,
    std_threshold: float | None = None,
    range_threshold: int = 18,
    coastal_mode: bool = False,
) -> tuple[bool, str | None, dict[str, float | int]]:
    """Run purity gates on a candidate tile.

    Rejects:
      1. Partial / black-border tiles (`valid_frac < min_valid_frac`, default `0.99`).
      2. Cloud-white tiles (`mean_luma > 240` and `std < 10`).
      3. Low-entropy uniform tiles (`std < 4.5` and `dyn_range < 18`; relaxed default
         `std < 3.0` when `coastal_mode=True`).
    """
    stats = tile_purity_stats(img)
    if min_valid_frac is not None and float(stats["valid_frac"]) < float(min_valid_frac):
        return (True, "partial_border", stats)

    if min_zoom is not None and int(z) >= int(min_zoom):
        mean_luma = float(stats["mean_luma"])
        std_luma = float(stats["std_luma"])
        dyn_range = int(stats["dyn_range"])
        if mean_luma > float(cloud_luma_threshold) and std_luma < float(cloud_std_threshold):
            return (True, "cloud_white", stats)
        eff_std = (3.0 if coastal_mode else 4.5) if std_threshold is None else float(std_threshold)
        if std_luma < eff_std and dyn_range < int(range_threshold):
            return (True, "low_entropy", stats)

    return (False, None, stats)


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


def _write_telemetry_json(path: Path | None, payload: dict[str, Any]) -> None:
    if path is None:
        return
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(dest)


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
    telemetry_path: Path | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    rate_limiter: AdaptiveRateLimiter | None = None,
    session: Any | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Download satellite/aerial tiles with optional tapering, entropy gating, AVIF, and 429 pacing."""
    t_start = time.monotonic()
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

    elapsed_s = max(1e-6, time.monotonic() - t_start)
    total_done = eox_tiles + usgs_tiles
    attribution = EOX_ATTRIBUTION if str(source_mode).lower() == "eox" else COMBINED_ATTRIBUTION
    summary: dict[str, Any] = {
        "eox_tiles": eox_tiles,
        "usgs_tiles": usgs_tiles,
        "total_tiles": total_done,
        "failed_tiles": failed_tiles,
        "gated_tiles": gated_tiles,
        "gated_bytes_saved": gated_bytes_saved,
        "skipped_existing": skipped_existing,
        "rate_limit_hits": limiter.rate_limit_hits,
        "effective_rps": round(limiter.current_rps, 2),
        "elapsed_s": round(elapsed_s, 3),
        "tiles_per_sec": round(total_done / elapsed_s, 2),
        "bytes_per_tile": round(total_bytes / total_done, 1) if total_done > 0 else 0.0,
        "tile_format": fmt,
        "taper_quality": bool(taper_quality),
        "total_bytes": total_bytes,
        "webp_quality": int(webp_quality),
        "attribution": attribution,
        "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
    }
    _write_telemetry_json(telemetry_path, summary)
    return summary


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


_SAS_QUERY_KEYS = frozenset({"sv", "st", "se", "sr", "sp", "sig", "si", "ske", "skoid", "sks", "skt", "sktid", "skv"})


def _parse_sas_expiry_epoch(token: str, json_payload: dict[str, Any] | None = None) -> float | None:
    """Extract UTC epoch expiry from Planetary Computer SAS JSON (`expiry`/`msft:expiry`) or `se=`."""
    candidates: list[str] = []
    if json_payload:
        for key in ("msft:expiry", "expiry"):
            val = json_payload.get(key)
            if val:
                candidates.append(str(val))
    for k, v in parse_qsl(token.lstrip("?"), keep_blank_values=True):
        if k == "se" and v:
            candidates.append(v)
    for raw in candidates:
        txt = raw.strip()
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(txt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    return None


def _merge_sas_token(href: str, token: str) -> str:
    """Strip any prior SAS parameters from *href* and attach *token* cleanly."""
    clean_tok = token.strip().lstrip("?")
    if not clean_tok:
        return href
    parts = urlsplit(href)
    kept_q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _SAS_QUERY_KEYS]
    tok_q = parse_qsl(clean_tok, keep_blank_values=True)
    merged_q = urlencode(kept_q + tok_q, safe=":/")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, merged_q, parts.fragment))


def _pc_request_with_retry(
    http: Any,
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    timeout: int = 25,
    max_attempts: int = 6,
    base_backoff_s: float = 1.5,
    max_backoff_s: float = 60.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Any:
    """Perform a Planetary Computer HTTP request with 429/5xx exponential backoff honoring Retry-After."""
    attempts = max(1, int(max_attempts))
    upper_method = str(method or "GET").upper()
    for attempt in range(1, attempts + 1):
        try:
            if upper_method == "POST":
                resp = http.post(url, json=json_body, timeout=timeout)
            else:
                resp = http.get(url, timeout=timeout)
        except requests.RequestException as exc:
            if attempt >= attempts:
                raise
            delay = min(max_backoff_s, base_backoff_s * (2 ** (attempt - 1)))
            if sleep_fn is time.sleep:
                delay += random.uniform(0.0, 0.5)
            logger.warning(
                "Planetary Computer %s %s failed (%s); retrying %d/%d in %.2fs",
                upper_method,
                url,
                exc,
                attempt,
                attempts,
                delay,
            )
            sleep_fn(delay)
            continue

        status = int(getattr(resp, "status_code", 200))
        if status in (429, 500, 502, 503, 504) and attempt < attempts:
            headers = getattr(resp, "headers", None) or {}
            retry_after = _parse_retry_after(
                headers.get("Retry-After") or headers.get("retry-after")
            )
            if retry_after is not None:
                delay = retry_after
            else:
                delay = min(max_backoff_s, base_backoff_s * (2 ** (attempt - 1)))
                if sleep_fn is time.sleep:
                    delay += random.uniform(0.0, 0.5)
            logger.warning(
                "Planetary Computer %s %s returned HTTP %d; retrying %d/%d in %.2fs",
                upper_method,
                url,
                status,
                attempt,
                attempts,
                delay,
            )
            sleep_fn(delay)
            continue

        resp.raise_for_status()
        return resp
    raise RuntimeError(f"Unreachable retry exhaustion for {upper_method} {url}")


class NaipSasTokenManager:
    """Thread-safe Planetary Computer NAIP SAS token cache with proactive pre-expiry refresh."""

    def __init__(
        self,
        token_url: str = PC_NAIP_TOKEN_URL,
        *,
        session: Any | None = None,
        timeout: int = 25,
        refresh_margin_s: float = 180.0,
        now_fn: Callable[[], float] | None = None,
        max_attempts: int = 6,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.token_url = token_url
        self._session = session
        self.timeout = int(timeout)
        self.refresh_margin_s = float(refresh_margin_s)
        self._now = now_fn or time.time
        self._max_attempts = max(1, int(max_attempts))
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._token: str = ""
        self._expires_at: float | None = None
        self.refresh_count: int = 0

    def _fetch_locked(self) -> str:
        http = _get_session(self._session)
        resp = _pc_request_with_retry(
            http,
            "GET",
            self.token_url,
            timeout=self.timeout,
            max_attempts=self._max_attempts,
            sleep_fn=self._sleep,
        )
        payload = resp.json() or {}
        tok = str(payload.get("token") or "")
        self._token = tok
        exp = _parse_sas_expiry_epoch(tok, payload)
        self._expires_at = exp if exp is not None else (self._now() + 2700.0)
        self.refresh_count += 1
        return tok

    def get_token(self) -> str:
        with self._lock:
            now = self._now()
            if (
                not self._token
                or self._expires_at is None
                or now >= (self._expires_at - self.refresh_margin_s)
            ):
                return self._fetch_locked()
            return self._token

    def force_refresh(self) -> str:
        with self._lock:
            return self._fetch_locked()

    def sign_href(self, href: str) -> str:
        return _merge_sas_token(href, self.get_token())


def paginate_pc_naip_stac(
    bbox: tuple[float, float, float, float],
    *,
    session: Any | None = None,
    timeout: int = 25,
    limit: int = 100,
    max_pages: int = 50,
    max_attempts: int = 6,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Query Planetary Computer NAIP STAC following all `rel: "next"` pagination links."""
    http = _get_session(session)
    url: str = PC_STAC_SEARCH_URL
    method: str = "POST"
    body: dict[str, Any] = {
        "collections": ["naip"],
        "bbox": [float(v) for v in bbox],
        "limit": int(limit),
    }
    seen_ids: set[str] = set()
    seen_cursors: set[tuple[str, str, str]] = set()
    all_features: list[dict[str, Any]] = []

    for page_idx in range(max(1, int(max_pages))):
        cursor_sig = (method, url, json.dumps(body, sort_keys=True) if method == "POST" else "")
        if cursor_sig in seen_cursors:
            break
        seen_cursors.add(cursor_sig)

        if page_idx > 0 and sleep_fn is time.sleep:
            sleep_fn(0.15)

        resp = _pc_request_with_retry(
            http,
            method,
            url,
            json_body=body if method == "POST" else None,
            timeout=timeout,
            max_attempts=max_attempts,
            sleep_fn=sleep_fn,
        )
        payload = resp.json() or {}
        features = payload.get("features") or []
        for feat in features:
            fid = str(feat.get("id") or "")
            if fid and fid in seen_ids:
                continue
            if fid:
                seen_ids.add(fid)
            all_features.append(feat)

        next_link: dict[str, Any] | None = None
        for lnk in payload.get("links") or []:
            if isinstance(lnk, dict) and str(lnk.get("rel") or "").lower() == "next" and lnk.get("href"):
                next_link = lnk
                break
        if next_link is None:
            break

        next_href = str(next_link["href"])
        next_method = str(next_link.get("method") or "GET").upper()
        if next_method == "POST":
            next_body = dict(next_link.get("body") or {})
            if bool(next_link.get("merge")):
                merged = dict(body)
                merged.update(next_body)
                body = merged
            else:
                body = next_body
            method = "POST"
            url = next_href
        else:
            method = "GET"
            url = next_href
            body = {}

    return all_features


_NAIP_QUAD_KEY_RE = re.compile(r"^(?:[a-z]{2}_)?(m_\d+_[a-z]{2}_\d+)", re.IGNORECASE)
_NAIP_GSD_RE = re.compile(r"^(?:[a-z]{2}_)?m_\d+_[a-z]{2}_\d+_(\d+)(?:_|$)", re.IGNORECASE)


def normalize_naip_quad_key(item_id: str) -> str:
    """Normalize NAIP item IDs across state prefixes, GSD tokens (`030`/`060`), and multi-date suffixes.

    Examples:
      - `m_2408127_nw_17_030_20251023` -> `m_2408127_nw_17`
      - `fl_m_2408127_nw_17_030_20230116_20230530` -> `m_2408127_nw_17`
      - `fl_m_2408127_nw_17_060_20190402` -> `m_2408127_nw_17`
    """
    raw = str(item_id or "").strip()
    m = _NAIP_QUAD_KEY_RE.match(raw)
    if m:
        return m.group(1).lower()
    parts = raw.split("_")
    return "_".join(parts[:-1]).lower() if len(parts) > 2 else raw.lower()


def _naip_gsd_sort_rank(item_id: str) -> int:
    """Higher rank for finer GSD (`030` -> -30 > `060` -> -60 > `100` -> -100)."""
    m = _NAIP_GSD_RE.match(str(item_id or "").strip())
    if m:
        try:
            return -int(m.group(1))
        except ValueError:
            pass
    return -999


def dedup_naip_items_by_quad(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the newest (finest-GSD on tie) NAIP COG item per normalized quad key with NO cap."""
    sorted_items = sorted(
        items,
        key=lambda it: (
            str((it.get("properties") or {}).get("datetime") or ""),
            _naip_gsd_sort_rank(str(it.get("id") or "")),
        ),
        reverse=True,
    )
    seen_quads: set[str] = set()
    selected: list[dict[str, Any]] = []
    for it in sorted_items:
        item_id = str(it.get("id") or "")
        quad_key = normalize_naip_quad_key(item_id)
        if quad_key and quad_key in seen_quads:
            continue
        href = ((it.get("assets") or {}).get("image") or {}).get("href")
        if not href:
            continue
        if quad_key:
            seen_quads.add(quad_key)
        selected.append(it)
    return selected


def naip_gdal_env_options() -> dict[str, str | int]:
    """GDAL env options tuned for high-RTT `/vsicurl/` COG reads with retries & no negative cache."""
    return {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff",
        "CPL_VSIL_CURL_NON_CACHED": "/vsicurl/",
        "CPL_VSIL_CURL_CHUNK_SIZE": "2097152",  # 2 MiB (up from 16 KiB default)
        "GDAL_INGESTED_BYTES_AT_OPEN": "65536",
        "GDAL_HTTP_MAX_RETRY": "5",
        "GDAL_HTTP_RETRY_DELAY": "2",
        "GDAL_HTTP_MULTIPLEX": "YES",
        "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
        "GDAL_CACHEMAX": 256 * 1024 * 1024,  # rasterio calls GDALSetCacheMax64(int bytes)
        "VSI_CACHE": "TRUE",
        "VSI_CACHE_SIZE": "268435456",  # 256 MiB
    }


def _clear_vsi_curl_cache() -> bool:
    """Clear GDAL `/vsicurl/` stat/data cache so a transient error cannot poison a whole quad."""
    try:
        from osgeo import gdal  # type: ignore[import-not-found]

        if hasattr(gdal, "VSICurlClearCache"):
            gdal.VSICurlClearCache()
            return True
    except Exception:
        pass
    try:
        from rasterio import _env as rio_env  # type: ignore[attr-defined]

        if hasattr(rio_env, "clear_vsi_cache"):
            rio_env.clear_vsi_cache()
            return True
    except Exception:
        pass
    return False


def _is_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("403", "401", "forbidden", "unauthorized", "signature", "authenticationfailed", "expired")
    )


def _is_transient_io_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("429", "500", "502", "503", "504", "err_no=4", "timeout", "timed out", "curl", "connection reset", "temporarily unavailable")
    )


class _BoundedCogCache:
    """Bounded LRU cache for open `/vsicurl/` or local COG datasets."""

    def __init__(
        self,
        *,
        max_open: int = 4,
        opener: Callable[[str], Any] | None = None,
    ) -> None:
        self.max_open = max(1, int(max_open))
        self._opener = opener or rasterio.open
        self._cache: OrderedDict[str, tuple[str, Any]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._cache)

    def get(self, raw_href: str, open_path: str) -> Any:
        cached = self._cache.get(raw_href)
        if cached is not None:
            cached_path, ds = cached
            if cached_path == open_path:
                self._cache.move_to_end(raw_href)
                return ds
            # SAS token rotated or switched local/remote — reopen cleanly
            self._cache.pop(raw_href, None)
            try:
                ds.close()
            except Exception:
                pass
        ds = self._opener(open_path)
        self._cache[raw_href] = (open_path, ds)
        self._cache.move_to_end(raw_href)
        while len(self._cache) > self.max_open:
            _old_key, (_old_url, old_ds) = self._cache.popitem(last=False)
            try:
                old_ds.close()
            except Exception:
                pass
        return ds

    def evict(self, raw_href: str) -> None:
        entry = self._cache.pop(raw_href, None)
        if entry is not None:
            _url, ds = entry
            try:
                ds.close()
            except Exception:
                pass

    def close_all(self) -> None:
        while self._cache:
            _k, (_u, ds) = self._cache.popitem(last=False)
            try:
                ds.close()
            except Exception:
                pass


def _cog_cache_filename(raw_href: str) -> str:
    stem = Path(urlsplit(raw_href).path).name or "naip.tif"
    digest = hashlib.sha256(raw_href.encode("utf-8")).hexdigest()[:12]
    safe_stem = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in stem)
    return f"{digest}_{safe_stem}"


def _download_cog_to_local(
    raw_href: str,
    dest_path: Path,
    *,
    token_mgr: NaipSasTokenManager,
    session: Any | None = None,
    timeout: int = 60,
    max_retries: int = 4,
    retry_stats: dict[str, int] | None = None,
) -> int:
    """Stream a NAIP COG to *dest_path* atomically with SAS 401/403 refresh retries."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    http = _get_session(session)
    last_err: Exception | None = None

    for attempt in range(max(1, int(max_retries))):
        signed_url = token_mgr.sign_href(raw_href)
        try:
            resp = http.get(signed_url, stream=True, timeout=timeout)
            status = int(getattr(resp, "status_code", 200))
            if status in (401, 403):
                if retry_stats is not None:
                    retry_stats["auth_retries"] = retry_stats.get("auth_retries", 0) + 1
                token_mgr.force_refresh()
                last_err = RuntimeError(f"HTTP {status} downloading {raw_href}")
                continue
            if status in (429, 500, 502, 503, 504):
                if retry_stats is not None:
                    retry_stats["transient_retries"] = retry_stats.get("transient_retries", 0) + 1
                last_err = RuntimeError(f"HTTP {status} downloading {raw_href}")
                time.sleep(min(15.0, 1.0 * (2 ** attempt)))
                continue
            resp.raise_for_status()
            written = 0
            with tmp_path.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=4 * 1024 * 1024):
                    if chunk:
                        fh.write(chunk)
                        written += len(chunk)
            if written <= 0:
                raise RuntimeError(f"Empty response downloading {raw_href}")
            tmp_path.replace(dest_path)
            return written
        except Exception as exc:
            last_err = exc
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            if _is_auth_error(exc):
                if retry_stats is not None:
                    retry_stats["auth_retries"] = retry_stats.get("auth_retries", 0) + 1
                token_mgr.force_refresh()
            elif attempt + 1 < max_retries:
                if retry_stats is not None:
                    retry_stats["transient_retries"] = retry_stats.get("transient_retries", 0) + 1
                time.sleep(min(15.0, 1.0 * (2 ** attempt)))
    raise RuntimeError(f"Failed to prefetch COG {raw_href}: {last_err}")


def _bbox_intersects(
    a: tuple[float, float, float, float] | None,
    b: tuple[float, float, float, float] | None,
) -> bool:
    if a is None or b is None:
        return True
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def target_resolution_for_zoom(
    max_zoom: int,
    bounds_3857: tuple[float, float, float, float] | None = None,
) -> float:
    """Return ground resolution (meters/pixel) at Web Mercator zoom *max_zoom*."""
    earth_r = 6378137.0
    if bounds_3857 is not None:
        cy = (float(bounds_3857[1]) + float(bounds_3857[3])) * 0.5
        lat_rad = 2.0 * math.atan(math.exp(cy / earth_r)) - math.pi * 0.5
        cos_lat = max(0.05, math.cos(lat_rad))
    else:
        cos_lat = 1.0
    return (156543.03392804097 * cos_lat) / float(1 << max(0, int(max_zoom)))


def _prefetch_windowed_rgb_cog(
    raw_href: str,
    dest_path: Path,
    chunk_bounds_3857: tuple[float, float, float, float],
    *,
    max_zoom: int,
    token_mgr: NaipSasTokenManager,
    retry_stats: dict[str, int] | None = None,
    max_retries: int = 3,
    cog_opener: Callable[[str], Any] | None = None,
) -> int:
    """Read ONLY bands `[1, 2, 3]` over the chunk window at target zoom overview res into a local GeoTIFF.

    Avoids downloading full 1.5–1.8 GB 4-band NAIP COGs when a chunk only needs a subset
    window at `z14–z17` (`~1.0–7.6 m/px`) or `z18` (`~0.5 m/px`). Returns written bytes
    (`0` if the COG does not actually overlap *chunk_bounds_3857*).
    """
    opener = cog_opener or rasterio.open
    target_res_m = target_resolution_for_zoom(max_zoom, chunk_bounds_3857)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    last_err: Exception | None = None

    for attempt in range(max(1, int(max_retries))):
        signed_url = token_mgr.sign_href(raw_href)
        try:
            with opener(signed_url) as ds:
                cb_src = transform_bounds(
                    CRS.from_epsg(3857),
                    ds.crs,
                    *chunk_bounds_3857,
                    densify_pts=8,
                )
                ds_l, ds_b, ds_r, ds_t = (float(v) for v in ds.bounds)
                ix0 = max(ds_l, cb_src[0])
                iy0 = max(ds_b, cb_src[1])
                ix1 = min(ds_r, cb_src[2])
                iy1 = min(ds_t, cb_src[3])
                if ix1 <= ix0 or iy1 <= iy0:
                    return 0

                win_raw = window_from_bounds(ix0, iy0, ix1, iy1, transform=ds.transform)
                pad_px = 4
                col_off = max(0, int(math.floor(win_raw.col_off)) - pad_px)
                row_off = max(0, int(math.floor(win_raw.row_off)) - pad_px)
                col_end = min(int(ds.width), int(math.ceil(win_raw.col_off + win_raw.width)) + pad_px)
                row_end = min(int(ds.height), int(math.ceil(win_raw.row_off + win_raw.height)) + pad_px)
                win_w = col_end - col_off
                win_h = row_end - row_off
                if win_w <= 0 or win_h <= 0:
                    return 0
                win = Window(col_off, row_off, win_w, win_h)

                res_x = abs(float(ds.res[0])) if ds.res and ds.res[0] else 1.0
                res_y = abs(float(ds.res[1])) if ds.res and ds.res[1] else 1.0
                src_res = max(1e-6, min(res_x, res_y))
                scale = max(1.0, target_res_m / src_res)
                out_w = max(1, min(win_w, int(math.ceil(win_w / scale))))
                out_h = max(1, min(win_h, int(math.ceil(win_h / scale))))

                # Strictly read RGB bands [1, 2, 3] (drops unused NIR band 4!)
                rgb = ds.read(
                    [1, 2, 3],
                    window=win,
                    out_shape=(3, out_h, out_w),
                    resampling=Resampling.bilinear,
                )
                w_transform = window_transform(win, ds.transform) * Affine.scale(
                    win_w / float(out_w),
                    win_h / float(out_h),
                )
                profile: dict[str, Any] = {
                    "driver": "GTiff",
                    "width": out_w,
                    "height": out_h,
                    "count": 3,
                    "dtype": rgb.dtype,
                    "crs": ds.crs,
                    "transform": w_transform,
                    "compress": "LZW",
                    "nodata": 0,
                }
                if out_w >= 256 and out_h >= 256:
                    profile["tiled"] = True
                    profile["blockxsize"] = 256
                    profile["blockysize"] = 256
                with rasterio.open(tmp_path, "w", **profile) as dst:
                    dst.write(rgb)
                tmp_path.replace(dest_path)
                return int(dest_path.stat().st_size)
        except Exception as exc:
            last_err = exc
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            if attempt + 1 >= max_retries:
                break
            _clear_vsi_curl_cache()
            if _is_auth_error(exc):
                token_mgr.force_refresh()
                if retry_stats is not None:
                    retry_stats["auth_retries"] = retry_stats.get("auth_retries", 0) + 1
            else:
                if retry_stats is not None:
                    retry_stats["transient_retries"] = retry_stats.get("transient_retries", 0) + 1
                time.sleep(min(8.0, 0.75 * (2 ** attempt)))

    raise RuntimeError(f"Failed windowed RGB prefetch for {raw_href}: {last_err}")


def prefetch_chunk_cogs(
    item_entries: list[tuple[str, tuple[float, float, float, float] | None]],
    chunk_bounds_3857: tuple[float, float, float, float] | None,
    cog_cache_dir: Path,
    *,
    token_mgr: NaipSasTokenManager,
    session: Any | None = None,
    prefetch_workers: int = 8,
    skip_existing: bool = True,
    timeout: int = 60,
    chunk_id: str | None = None,
    max_zoom: int | None = None,
    prefetch_mode: str = "windowed_rgb",
    cog_downloader: Callable[[str, str, Path], int] | None = None,
    cog_opener: Callable[[str], Any] | None = None,
) -> tuple[dict[str, Path], dict[str, int | float]]:
    """Prefetch intersecting NAIP COGs once per chunk into *cog_cache_dir*.

    Uses **windowed 3-band RGB overview reads** (`prefetch_mode="windowed_rgb"`, default
    when *cog_downloader* is not provided and *chunk_bounds_3857*/*max_zoom* are known)
    to fetch 10×–30× fewer bytes over HTTP than full 1.5–1.8 GB 4-band raw NAIP COGs.
    """
    cache_dir = Path(cog_cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()

    eff_mode = str(prefetch_mode or "windowed_rgb").strip().lower()
    if cog_downloader is not None:
        eff_mode = "download"
    elif eff_mode == "windowed_rgb" and (chunk_bounds_3857 is None or max_zoom is None):
        eff_mode = "download"

    needed = [
        href for href, db in item_entries
        if _bbox_intersects(db, chunk_bounds_3857)
    ]
    unique_hrefs = list(dict.fromkeys(needed))
    local_paths: dict[str, Path] = {}
    to_download: list[tuple[str, Path]] = []
    reused = 0
    retry_stats: dict[str, int] = {"auth_retries": 0, "transient_retries": 0}
    stats_lock = threading.Lock()

    prefix = f"{chunk_id}_" if (eff_mode == "windowed_rgb" and chunk_id) else ""
    for href in unique_hrefs:
        dest = cache_dir / f"{prefix}{_cog_cache_filename(href)}"
        local_paths[href] = dest
        if skip_existing and dest.is_file() and dest.stat().st_size > 0:
            reused += 1
        else:
            to_download.append((href, dest))

    downloaded = 0
    downloaded_bytes = 0
    failed = 0

    def _fetch_one(pair: tuple[str, Path]) -> tuple[str, int, bool]:
        href, dest = pair
        try:
            if cog_downloader is not None:
                nbytes = int(cog_downloader(href, token_mgr.sign_href(href), dest))
            elif eff_mode == "windowed_rgb" and chunk_bounds_3857 is not None and max_zoom is not None:
                local_retry: dict[str, int] = {"auth_retries": 0, "transient_retries": 0}
                nbytes = _prefetch_windowed_rgb_cog(
                    href,
                    dest,
                    chunk_bounds_3857,
                    max_zoom=max_zoom,
                    token_mgr=token_mgr,
                    retry_stats=local_retry,
                    cog_opener=cog_opener,
                )
                with stats_lock:
                    retry_stats["auth_retries"] += local_retry["auth_retries"]
                    retry_stats["transient_retries"] += local_retry["transient_retries"]
            else:
                local_retry = {"auth_retries": 0, "transient_retries": 0}
                nbytes = _download_cog_to_local(
                    href,
                    dest,
                    token_mgr=token_mgr,
                    session=session,
                    timeout=timeout,
                    retry_stats=local_retry,
                )
                with stats_lock:
                    retry_stats["auth_retries"] += local_retry["auth_retries"]
                    retry_stats["transient_retries"] += local_retry["transient_retries"]
            return (href, nbytes, True)
        except Exception as exc:
            logger.warning("COG prefetch failed for %s (will fall back to /vsicurl/): %s", href, exc)
            return (href, 0, False)

    if to_download:
        eff_w = min(max(1, int(prefetch_workers)), len(to_download))
        if eff_w <= 1:
            results = [_fetch_one(p) for p in to_download]
        else:
            with ThreadPoolExecutor(max_workers=eff_w) as pool:
                results = list(pool.map(_fetch_one, to_download))
        for href, nbytes, ok in results:
            if ok and nbytes > 0:
                downloaded += 1
                downloaded_bytes += nbytes
            elif ok and nbytes == 0:
                local_paths.pop(href, None)
            else:
                failed += 1
                local_paths.pop(href, None)

    elapsed = max(1e-6, time.monotonic() - t0)
    return (
        local_paths,
        {
            "prefetch_mode": eff_mode,
            "prefetched_cogs": downloaded,
            "prefetched_reused": reused,
            "prefetched_failed": failed,
            "prefetched_bytes": downloaded_bytes,
            "prefetch_elapsed_s": round(elapsed, 3),
            "auth_retries": retry_stats["auth_retries"],
            "transient_retries": retry_stats["transient_retries"],
        },
    )


def _item_bounds_3857(item: dict[str, Any], dst_crs: CRS) -> tuple[float, float, float, float] | None:
    raw_bbox = item.get("bbox")
    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) >= 4:
        w, s, e, n = (float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3]))
        return transform_bounds(CRS.from_epsg(4326), dst_crs, w, s, e, n, densify_pts=8)
    return None


def _clip_tile_from_naip_items(
    tile: mercantile.Tile,
    item_entries: list[tuple[str, tuple[float, float, float, float] | None]],
    *,
    cog_cache: _BoundedCogCache,
    token_mgr: NaipSasTokenManager,
    dst_crs: CRS,
    local_cog_paths: dict[str, Path] | None = None,
    retry_stats: dict[str, int] | None = None,
    max_open_retries: int = 3,
    pixel_reader: Callable[[Any, mercantile.Tile, CRS], np.ndarray] | None = None,
) -> tuple[np.ndarray, bool]:
    """Composite a 256×256 RGB tile from local prefetched COGs or retried `/vsicurl/` reads."""
    xb = mercantile.xy_bounds(tile)
    dst_transform = from_bounds(xb.left, xb.bottom, xb.right, xb.top, 256, 256)
    canvas = np.zeros((3, 256, 256), dtype=np.uint8)
    any_painted = False

    for raw_href, db in item_entries:
        if db is not None:
            if db[2] <= xb.left or db[0] >= xb.right or db[3] <= xb.bottom or db[1] >= xb.top:
                continue

        local_path = local_cog_paths.get(raw_href) if local_cog_paths else None
        use_local = bool(local_path is not None and local_path.is_file() and local_path.stat().st_size > 0)

        tmp: np.ndarray | None = None
        last_exc: Exception | None = None
        attempts = 1 if use_local else max(1, int(max_open_retries))

        for attempt in range(attempts):
            open_target = str(local_path) if use_local else token_mgr.sign_href(raw_href)
            try:
                ds = cog_cache.get(raw_href, open_target)
                if db is None:
                    ds_b = transform_bounds(ds.crs, dst_crs, *ds.bounds, densify_pts=8)
                    if ds_b[2] <= xb.left or ds_b[0] >= xb.right or ds_b[3] <= xb.bottom or ds_b[1] >= xb.top:
                        tmp = None
                        last_exc = None
                        break
                if pixel_reader is not None:
                    tmp = pixel_reader(ds, tile, dst_crs)
                else:
                    buf = np.zeros((3, 256, 256), dtype=np.uint8)
                    reproject(
                        source=rasterio.band(ds, [1, 2, 3]),
                        destination=buf,
                        src_transform=ds.transform,
                        src_crs=ds.crs,
                        dst_transform=dst_transform,
                        dst_crs=dst_crs,
                        src_nodata=0,
                        dst_nodata=0,
                        resampling=Resampling.cubic,
                    )
                    tmp = buf
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                cog_cache.evict(raw_href)
                if use_local:
                    break
                if attempt + 1 >= attempts:
                    break
                _clear_vsi_curl_cache()
                if _is_auth_error(exc):
                    token_mgr.force_refresh()
                    if retry_stats is not None:
                        retry_stats["auth_retries"] = retry_stats.get("auth_retries", 0) + 1
                elif _is_transient_io_error(exc):
                    if retry_stats is not None:
                        retry_stats["transient_retries"] = retry_stats.get("transient_retries", 0) + 1
                    time.sleep(min(4.0, 0.5 * (2 ** attempt)))
                else:
                    if retry_stats is not None:
                        retry_stats["transient_retries"] = retry_stats.get("transient_retries", 0) + 1
                    time.sleep(0.25)

        if last_exc is not None:
            raise last_exc
        if tmp is None:
            continue

        if not any_painted:
            canvas = tmp
            any_painted = bool(np.any(canvas > 0))
        else:
            fill_mask = (canvas[0] == 0) & (canvas[1] == 0) & (canvas[2] == 0)
            if np.any(fill_mask):
                canvas[:, fill_mask] = tmp[:, fill_mask]
        if any_painted and not np.any((canvas[0] == 0) & (canvas[1] == 0) & (canvas[2] == 0)):
            break

    return (canvas, any_painted)


def fetch_naip_cog_uhd_tiles(
    focal_zoom_bboxes: dict[int, tuple[float, float, float, float]],
    output_dir: Path,
    *,
    webp_quality: int = 78,
    webp_method: int = 4,
    tile_format: str = "webp",
    max_open_cogs: int = 4,
    min_valid_frac: float | None = 0.99,
    entropy_gate_min_zoom: int | None = None,
    coastal_mode: bool = False,
    session: Any | None = None,
    token_manager: NaipSasTokenManager | None = None,
    timeout: int = 25,
) -> dict[str, Any]:
    """Slice 2024 0.6m USDA NAIP COGs (Planetary Computer) into `z16–z19` tiles with bounded COG clips."""
    if not focal_zoom_bboxes:
        return {"tile_count": 0, "total_bytes": 0, "zoom_bounds": {}, "by_zoom": {}, "source": NAIP_COG_ATTRIBUTION}

    all_boxes = list(focal_zoom_bboxes.values())
    outer = (
        min(b[0] for b in all_boxes),
        min(b[1] for b in all_boxes),
        max(b[2] for b in all_boxes),
        max(b[3] for b in all_boxes),
    )

    items = dedup_naip_items_by_quad(
        paginate_pc_naip_stac(outer, session=session, timeout=timeout)
    )
    if not items:
        raise RuntimeError(f"No NAIP COG assets found via Planetary Computer for {outer}")

    tok_mgr = token_manager or NaipSasTokenManager(session=session, timeout=timeout)
    dst_crs = CRS.from_epsg(3857)
    item_entries = [
        (str(it["assets"]["image"]["href"]), _item_bounds_3857(it, dst_crs))
        for it in items
    ]

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    fmt = str(tile_format or "webp").strip().lower()
    by_zoom: dict[str, dict[str, int]] = {}
    actual_zoom_bounds: dict[str, list[float]] = {}
    total_tiles = 0
    gated_tiles = 0
    total_bytes = 0
    t_start = time.monotonic()

    with rasterio.Env(**naip_gdal_env_options()):
        cog_cache = _BoundedCogCache(max_open=max_open_cogs)
        try:
            for z in sorted(focal_zoom_bboxes):
                zb = focal_zoom_bboxes[z]
                tiles = list(mercantile.tiles(*zb, [z]))
                if not tiles:
                    continue
                zw_min, zs_min, ze_max, zn_max = 180.0, 90.0, -180.0, -90.0
                z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
                for t in tiles:
                    canvas, any_painted = _clip_tile_from_naip_items(
                        t,
                        item_entries,
                        cog_cache=cog_cache,
                        token_mgr=tok_mgr,
                        dst_crs=dst_crs,
                    )
                    if not any_painted:
                        continue
                    img = Image.fromarray(np.transpose(canvas, (1, 2, 0)), mode="RGB")
                    reject, _reason, _pstats = evaluate_tile_purity(
                        img,
                        z,
                        min_zoom=entropy_gate_min_zoom,
                        min_valid_frac=min_valid_frac,
                        coastal_mode=coastal_mode,
                    )
                    if reject:
                        gated_tiles += 1
                        continue
                    encoded = encode_image_tile(img, tile_format=fmt, quality=int(webp_quality), method=int(webp_method))
                    dest = out_root / str(t.z) / str(t.x) / f"{t.y}.{fmt}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp_dest = dest.with_suffix(f".{fmt}.part")
                    tmp_dest.write_bytes(encoded)
                    tmp_dest.replace(dest)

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
            cog_cache.close_all()

    elapsed_s = max(1e-6, time.monotonic() - t_start)
    return {
        "tile_count": total_tiles,
        "gated_tiles": gated_tiles,
        "total_bytes": total_bytes,
        "elapsed_s": round(elapsed_s, 3),
        "tiles_per_sec": round(total_tiles / elapsed_s, 2),
        "bytes_per_tile": round(total_bytes / total_tiles, 1) if total_tiles > 0 else 0.0,
        "sas_refreshes": tok_mgr.refresh_count,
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
    min_valid_frac: float | None = 0.99,
    coastal_mode: bool = False,
    tile_format: str = "webp",
    webp_quality: int = 72,
    webp_method: int = 4,
    max_open_cogs: int = 4,
    skip_existing: bool = True,
    session: Any | None = None,
    token_manager: NaipSasTokenManager | None = None,
    timeout: int = 25,
) -> dict[str, Any]:
    """Slice USDA NAIP COGs via paginated Planetary Computer STAC `/vsicurl/` with bounded handles."""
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

    items = dedup_naip_items_by_quad(
        paginate_pc_naip_stac(bbox, session=session, timeout=timeout)
    )
    if not items:
        raise RuntimeError(f"No NAIP COG assets found via Planetary Computer for {bbox}")

    tok_mgr = token_manager or NaipSasTokenManager(session=session, timeout=timeout)
    dst_crs = CRS.from_epsg(3857)
    item_entries = [
        (str(it["assets"]["image"]["href"]), _item_bounds_3857(it, dst_crs))
        for it in items
    ]

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    by_zoom: dict[str, dict[str, int]] = {}
    actual_zoom_bounds: dict[str, list[float]] = {}
    total_tiles = 0
    gated_tiles = 0
    skipped_existing = 0
    total_bytes = 0
    rejected_by_reason: dict[str, int] = {}
    t_start = time.monotonic()

    with rasterio.Env(**naip_gdal_env_options()):
        cog_cache = _BoundedCogCache(max_open=max_open_cogs)
        try:
            for z in zoom_list:
                tiles = list(mercantile.tiles(*bbox, [z]))
                if not tiles:
                    continue
                q = quality_for_zoom(z, base_quality=webp_quality, taper=taper_quality)
                zw_min, zs_min, ze_max, zn_max = 180.0, 90.0, -180.0, -90.0
                z_entry = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
                for t in tiles:
                    dest = out_root / str(t.z) / str(t.x) / f"{t.y}.{fmt}"
                    if skip_existing and dest.is_file():
                        sz = dest.stat().st_size
                        if sz > 0:
                            skipped_existing += 1
                            total_tiles += 1
                            total_bytes += sz
                            z_entry["tile_count"] += 1
                            z_entry["total_bytes"] += sz
                            continue
                    canvas, any_painted = _clip_tile_from_naip_items(
                        t,
                        item_entries,
                        cog_cache=cog_cache,
                        token_mgr=tok_mgr,
                        dst_crs=dst_crs,
                    )
                    if not any_painted:
                        rejected_by_reason["no_coverage"] = rejected_by_reason.get("no_coverage", 0) + 1
                        continue
                    img = Image.fromarray(np.transpose(canvas, (1, 2, 0)), mode="RGB")
                    reject, reason, _pstats = evaluate_tile_purity(
                        img,
                        z,
                        min_zoom=entropy_gate_min_zoom,
                        min_valid_frac=min_valid_frac,
                        std_threshold=entropy_gate_std,
                        range_threshold=entropy_gate_range,
                        coastal_mode=coastal_mode,
                    )
                    if reject:
                        gated_tiles += 1
                        rkey = reason or "purity"
                        rejected_by_reason[rkey] = rejected_by_reason.get(rkey, 0) + 1
                        continue
                    encoded = encode_image_tile(img, tile_format=fmt, quality=q, method=webp_method)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp_dest = dest.with_suffix(f".{fmt}.part")
                    tmp_dest.write_bytes(encoded)
                    tmp_dest.replace(dest)
                    ll = mercantile.bounds(t)
                    zw_min = min(zw_min, ll.west)
                    zs_min = min(zs_min, ll.south)
                    ze_max = max(ze_max, ll.east)
                    zn_max = max(zn_max, ll.north)
                    total_tiles += 1
                    total_bytes += len(encoded)
                    z_entry["tile_count"] += 1
                    z_entry["total_bytes"] += len(encoded)
                if z_entry["tile_count"] > 0 and zw_min <= ze_max:
                    actual_zoom_bounds[str(z)] = [
                        round(zw_min, 6),
                        round(zs_min, 6),
                        round(ze_max, 6),
                        round(zn_max, 6),
                    ]
        finally:
            cog_cache.close_all()

    elapsed_s = max(1e-6, time.monotonic() - t_start)
    return {
        "tile_count": total_tiles,
        "gated_tiles": gated_tiles,
        "skipped_existing": skipped_existing,
        "rejected_by_reason": rejected_by_reason,
        "total_bytes": total_bytes,
        "elapsed_s": round(elapsed_s, 3),
        "tiles_per_sec": round(total_tiles / elapsed_s, 2),
        "bytes_per_tile": round(total_bytes / total_tiles, 1) if total_tiles > 0 else 0.0,
        "sas_refreshes": tok_mgr.refresh_count,
        "zoom_bounds": actual_zoom_bounds,
        "by_zoom": by_zoom,
        "source": NAIP_COG_ATTRIBUTION,
    }


def fetch_naip_cog_worklist(
    worklist: Any,
    output_dir: Path,
    *,
    tile_format: str = "webp",
    taper_quality: bool = True,
    webp_quality: int = 72,
    webp_method: int = 4,
    entropy_gate_min_zoom: int | None = 11,
    entropy_gate_std: float | None = None,
    entropy_gate_range: int = 18,
    min_valid_frac: float | None = 0.99,
    cloud_luma_threshold: float = 240.0,
    cloud_std_threshold: float = 10.0,
    coastal_mode: bool | None = None,
    max_workers: int = 8,
    max_open_cogs: int = 4,
    skip_existing: bool = True,
    chunk_tarball_dir: Path | None = None,
    cog_cache_dir: Path | None = None,
    prefetch_local_cogs: bool | None = None,
    prefetch_mode: str = "windowed_rgb",
    prefetch_workers: int | None = None,
    cleanup_chunk_cogs: bool = True,
    pipeline_prefetch: bool = True,
    telemetry_path: Path | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    session: Any | None = None,
    token_manager: NaipSasTokenManager | None = None,
    stac_items: list[dict[str, Any]] | None = None,
    cog_opener: Callable[[str], Any] | None = None,
    cog_downloader: Callable[[str, str, Path], int] | None = None,
    pixel_reader: Callable[[Any, mercantile.Tile, CRS], np.ndarray] | None = None,
    timeout: int = 25,
) -> dict[str, Any]:
    """Fetch a compiled Morton-ordered `TileWorklist` chunk-by-chunk with resume & telemetry.

    Prefetches each chunk's intersecting NAIP COGs once into local scratch (`cog_cache_dir`)
    so all `z14–z18` tiles render from local NVMe instead of per-tile transatlantic `/vsicurl/`
    round-trips, cleaning unreferenced chunk COGs after chunk completion to bound disk usage.
    """
    fmt = str(tile_format or "webp").strip().lower()
    if fmt not in _SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported tile format {tile_format!r}; expected one of {_SUPPORTED_FORMATS}")
    if fmt == "avif" and not _avif_supported():
        raise RuntimeError(
            "AVIF encoding requested (--format avif), but this Pillow build lacks AVIF codec support."
        )

    eff_coastal = ("coastal" in str(worklist.tier).lower()) if coastal_mode is None else bool(coastal_mode)
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    tar_dir = Path(chunk_tarball_dir) if chunk_tarball_dir is not None else None
    if tar_dir is not None:
        tar_dir.mkdir(parents=True, exist_ok=True)

    if prefetch_local_cogs is None:
        eff_prefetch = bool(cog_cache_dir is not None or (tar_dir is not None and cog_opener is None))
    else:
        eff_prefetch = bool(prefetch_local_cogs)

    resolved_cog_cache: Path | None = None
    if eff_prefetch:
        resolved_cog_cache = (
            Path(cog_cache_dir)
            if cog_cache_dir is not None
            else (tar_dir.parent / "cog_cache" if tar_dir is not None else out_root.parent / "cog_cache")
        )
        resolved_cog_cache.mkdir(parents=True, exist_ok=True)

    resolved_prefetch_workers = (
        int(prefetch_workers)
        if prefetch_workers is not None
        else min(16, max(8, int(max_workers) * 2))
    )
    resolved_prefetch_workers = max(1, resolved_prefetch_workers)

    dst_crs = CRS.from_epsg(3857)
    tok_mgr = token_manager or NaipSasTokenManager(session=session, timeout=timeout)
    t_start = time.monotonic()

    total_tiles = 0
    total_bytes = 0
    gated_tiles = 0
    skipped_existing = 0
    failed_tiles = 0
    chunks_completed = 0
    chunks_skipped = 0
    chunks_no_coverage = 0
    prefetched_cogs = 0
    prefetched_reused = 0
    prefetched_failed = 0
    prefetched_bytes = 0
    prefetch_elapsed_s = 0.0
    prefetch_pipelined_chunks = 0
    auth_retries = 0
    transient_retries = 0
    rejected_by_reason: dict[str, int] = {}
    by_zoom: dict[str, dict[str, int]] = {}
    lock = threading.Lock()
    local_state = threading.local()
    open_caches: list[_BoundedCogCache] = []
    caches_lock = threading.Lock()

    def _chunk_tile_bounds_3857(chunk_tiles: tuple[tuple[int, int, int], ...]) -> tuple[float, float, float, float] | None:
        if not chunk_tiles:
            return None
        xs0, ys0, xs1, ys1 = [], [], [], []
        for z, x, y in chunk_tiles:
            xb = mercantile.xy_bounds(x, y, z)
            xs0.append(xb.left)
            ys0.append(xb.bottom)
            xs1.append(xb.right)
            ys1.append(xb.top)
        return (min(xs0), min(ys0), max(xs1), max(ys1))

    remaining_chunk_bounds: list[tuple[float, float, float, float] | None] = [
        _chunk_tile_bounds_3857(ch.tiles) for ch in worklist.chunks
    ]

    def _get_worker_cache() -> _BoundedCogCache:
        cache = getattr(local_state, "cog_cache", None)
        if cache is None:
            cache = _BoundedCogCache(max_open=max_open_cogs, opener=cog_opener)
            local_state.cog_cache = cache
            with caches_lock:
                open_caches.append(cache)
        return cache

    def _snapshot(stage: str) -> dict[str, Any]:
        elapsed = max(1e-6, time.monotonic() - t_start)
        return {
            "worklist": str(worklist.name),
            "tier": str(worklist.tier),
            "stage": stage,
            "tile_format": fmt,
            "taper_quality": bool(taper_quality),
            "coastal_mode": eff_coastal,
            "prefetch_mode": ("download" if cog_downloader is not None else prefetch_mode) if eff_prefetch else "vsicurl",
            "prefetch_workers": resolved_prefetch_workers,
            "prefetch_pipelined_chunks": prefetch_pipelined_chunks,
            "prefetched_cogs": prefetched_cogs,
            "prefetched_reused": prefetched_reused,
            "prefetched_failed": prefetched_failed,
            "prefetched_bytes": prefetched_bytes,
            "prefetch_elapsed_s": round(prefetch_elapsed_s, 3),
            "auth_retries": auth_retries,
            "transient_retries": transient_retries,
            "total_tiles": total_tiles,
            "planned_tiles": len(worklist.tiles),
            "total_bytes": total_bytes,
            "bytes_per_tile": round(total_bytes / total_tiles, 1) if total_tiles > 0 else 0.0,
            "elapsed_s": round(elapsed, 3),
            "tiles_per_sec": round(total_tiles / elapsed, 2),
            "gated_tiles": gated_tiles,
            "skipped_existing": skipped_existing,
            "failed_tiles": failed_tiles,
            "rejected_by_reason": dict(rejected_by_reason),
            "chunks_completed": chunks_completed,
            "chunks_skipped": chunks_skipped,
            "chunks_no_coverage": chunks_no_coverage,
            "total_chunks": len(worklist.chunks),
            "sas_refreshes": tok_mgr.refresh_count,
            "by_zoom": dict(sorted(by_zoom.items(), key=lambda kv: int(kv[0]))),
            "source": NAIP_COG_ATTRIBUTION,
            "license": "Public-Domain",
            "commercialUseAllowed": True,
        }

    def _extract_chunk_tarball(tar_path: Path) -> tuple[int, int]:
        count = 0
        nbytes = 0
        with tarfile.open(tar_path, "r") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                target = (out_root / member.name).resolve()
                if not str(target).startswith(str(out_root.resolve())):
                    continue
                if not target.is_file() or target.stat().st_size == 0:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_f = tf.extractfile(member)
                    if src_f is None:
                        continue
                    data = src_f.read()
                    target.write_bytes(data)
                sz = target.stat().st_size
                parts = Path(member.name).parts
                if parts:
                    zk = parts[0]
                    ze = by_zoom.setdefault(zk, {"tile_count": 0, "total_bytes": 0})
                    ze["tile_count"] += 1
                    ze["total_bytes"] += sz
                count += 1
                nbytes += sz
        return (count, nbytes)

    def _chunk_needs_work(idx: int) -> bool:
        if idx < 0 or idx >= len(worklist.chunks):
            return False
        ch = worklist.chunks[idx]
        if not ch.tiles:
            return False
        tp = (tar_dir / f"{ch.chunk_id}.tar") if tar_dir is not None else None
        if skip_existing and tp is not None and tp.is_file() and tp.stat().st_size > 0:
            return False
        return True

    def _prepare_chunk(
        idx: int,
    ) -> tuple[list[tuple[str, tuple[float, float, float, float] | None]], dict[str, Path], dict[str, int | float] | None, str]:
        ch = worklist.chunks[idx]
        with rasterio.Env(**naip_gdal_env_options()):
            raw_items = (
                list(stac_items)
                if stac_items is not None
                else paginate_pc_naip_stac(ch.bbox, session=session, timeout=timeout)
            )
            selected_items = dedup_naip_items_by_quad(raw_items)
            entries = [
                (str(it["assets"]["image"]["href"]), _item_bounds_3857(it, dst_crs))
                for it in selected_items
            ]
            local_paths: dict[str, Path] = {}
            pf_stats: dict[str, int | float] | None = None
            eff_pf_mode = "download" if cog_downloader is not None else prefetch_mode
            if eff_prefetch and resolved_cog_cache is not None and entries:
                chunk_max_zoom = max(t[0] for t in ch.tiles)
                local_paths, pf_stats = prefetch_chunk_cogs(
                    entries,
                    remaining_chunk_bounds[idx],
                    resolved_cog_cache,
                    token_mgr=tok_mgr,
                    session=session,
                    prefetch_workers=resolved_prefetch_workers,
                    skip_existing=skip_existing,
                    timeout=max(timeout, 60),
                    chunk_id=ch.chunk_id,
                    max_zoom=chunk_max_zoom,
                    prefetch_mode=eff_pf_mode,
                    cog_downloader=cog_downloader,
                    cog_opener=cog_opener,
                )
                eff_pf_mode = str(pf_stats.get("prefetch_mode", eff_pf_mode))
            return (entries, local_paths, pf_stats, eff_pf_mode)

    def _find_next_active_chunk(after_idx: int) -> int | None:
        for j in range(after_idx + 1, len(worklist.chunks)):
            if _chunk_needs_work(j):
                return j
        return None

    # Pipelining is strictly race-free for per-chunk prefixed windowed_rgb files
    # (and disabled for shared-filename download mode so chunk N+1 never double-downloads).
    can_pipeline = bool(
        pipeline_prefetch
        and eff_prefetch
        and cog_downloader is None
        and str(prefetch_mode or "windowed_rgb").strip().lower() == "windowed_rgb"
    )
    pipeline_pool: ThreadPoolExecutor | None = ThreadPoolExecutor(max_workers=1) if can_pipeline else None
    prefetched_futures: dict[int, Any] = {}

    try:
        with rasterio.Env(**naip_gdal_env_options()):
            for chunk_idx, chunk in enumerate(worklist.chunks):
                tar_path = (tar_dir / f"{chunk.chunk_id}.tar") if tar_dir is not None else None
                if skip_existing and tar_path is not None and tar_path.is_file() and tar_path.stat().st_size > 0:
                    c_tiles, c_bytes = _extract_chunk_tarball(tar_path)
                    total_tiles += c_tiles
                    total_bytes += c_bytes
                    skipped_existing += c_tiles
                    chunks_skipped += 1
                    chunks_completed += 1
                    snap = _snapshot("running")
                    _write_telemetry_json(telemetry_path, snap)
                    if progress_callback is not None:
                        progress_callback(snap)
                    continue

                if not chunk.tiles:
                    chunks_completed += 1
                    continue

                # Consume pipelined prefetch future for this chunk if already submitted, else prepare now
                fut = prefetched_futures.pop(chunk_idx, None)
                if fut is not None:
                    item_entries, local_cog_paths, pf_stats, eff_prefetch_mode = fut.result()
                else:
                    item_entries, local_cog_paths, pf_stats, eff_prefetch_mode = _prepare_chunk(chunk_idx)

                if pf_stats is not None:
                    prefetched_cogs += int(pf_stats["prefetched_cogs"])
                    prefetched_reused += int(pf_stats["prefetched_reused"])
                    prefetched_failed += int(pf_stats["prefetched_failed"])
                    prefetched_bytes += int(pf_stats["prefetched_bytes"])
                    prefetch_elapsed_s += float(pf_stats["prefetch_elapsed_s"])
                    auth_retries += int(pf_stats["auth_retries"])
                    transient_retries += int(pf_stats["transient_retries"])

                # Overlap prefetch for chunk N+1 in background while chunk N renders locally
                if pipeline_pool is not None:
                    next_idx = _find_next_active_chunk(chunk_idx)
                    if next_idx is not None and next_idx not in prefetched_futures:
                        prefetched_futures[next_idx] = pipeline_pool.submit(_prepare_chunk, next_idx)
                        prefetch_pipelined_chunks += 1

                if not item_entries:
                    chunks_no_coverage += 1
                    rejected_by_reason["no_coverage"] = rejected_by_reason.get("no_coverage", 0) + len(chunk.tiles)
                    chunks_completed += 1
                    snap = _snapshot("running")
                    _write_telemetry_json(telemetry_path, snap)
                    if progress_callback is not None:
                        progress_callback(snap)
                    continue

                chunk_written_relpaths: list[str] = []
                chunk_retry_stats: dict[str, int] = {"auth_retries": 0, "transient_retries": 0}
                retry_lock = threading.Lock()

                def _process_chunk_tile(t_tuple: tuple[int, int, int]) -> tuple[int, int, str, str | None]:
                    z, x, y = t_tuple
                    rel = f"{z}/{x}/{y}.{fmt}"
                    dest = out_root / rel
                    if skip_existing and dest.is_file():
                        sz = dest.stat().st_size
                        if sz > 0:
                            return (z, sz, "skipped_existing", rel)
                    if not item_entries:
                        return (z, 0, "no_coverage", None)
                    local_rs: dict[str, int] = {"auth_retries": 0, "transient_retries": 0}
                    try:
                        cache = _get_worker_cache()
                        tile = mercantile.Tile(x=x, y=y, z=z)
                        canvas, any_painted = _clip_tile_from_naip_items(
                            tile,
                            item_entries,
                            cog_cache=cache,
                            token_mgr=tok_mgr,
                            dst_crs=dst_crs,
                            local_cog_paths=local_cog_paths or None,
                            retry_stats=local_rs,
                            pixel_reader=pixel_reader,
                        )
                        if not any_painted:
                            return (z, 0, "no_coverage", None)
                        img = Image.fromarray(np.transpose(canvas, (1, 2, 0)), mode="RGB")
                        reject, reason, _pstats = evaluate_tile_purity(
                            img,
                            z,
                            min_zoom=entropy_gate_min_zoom,
                            min_valid_frac=min_valid_frac,
                            cloud_luma_threshold=cloud_luma_threshold,
                            cloud_std_threshold=cloud_std_threshold,
                            std_threshold=entropy_gate_std,
                            range_threshold=entropy_gate_range,
                            coastal_mode=eff_coastal,
                        )
                        if reject:
                            return (z, 0, f"reject:{reason or 'purity'}", None)
                        q = quality_for_zoom(z, base_quality=webp_quality, taper=taper_quality)
                        encoded = encode_image_tile(img, tile_format=fmt, quality=q, method=webp_method)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        tmp_dest = dest.with_suffix(f".{fmt}.part")
                        tmp_dest.write_bytes(encoded)
                        tmp_dest.replace(dest)
                        return (z, len(encoded), "ok", rel)
                    except Exception as exc:
                        logger.warning("NAIP chunk tile %s failed: %s", rel, exc)
                        return (z, 0, "failed", None)
                    finally:
                        if local_rs["auth_retries"] or local_rs["transient_retries"]:
                            with retry_lock:
                                chunk_retry_stats["auth_retries"] += local_rs["auth_retries"]
                                chunk_retry_stats["transient_retries"] += local_rs["transient_retries"]

                eff_workers = min(max(1, int(max_workers)), max(1, len(chunk.tiles)))
                if eff_workers <= 1:
                    results = [_process_chunk_tile(t) for t in chunk.tiles]
                else:
                    with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                        results = list(pool.map(_process_chunk_tile, chunk.tiles))

                auth_retries += chunk_retry_stats["auth_retries"]
                transient_retries += chunk_retry_stats["transient_retries"]

                with lock:
                    for z, sz, status, rel in results:
                        if status in ("ok", "skipped_existing"):
                            total_tiles += 1
                            total_bytes += sz
                            if status == "skipped_existing":
                                skipped_existing += 1
                            ze = by_zoom.setdefault(str(z), {"tile_count": 0, "total_bytes": 0})
                            ze["tile_count"] += 1
                            ze["total_bytes"] += sz
                            if rel:
                                chunk_written_relpaths.append(rel)
                        elif status.startswith("reject:"):
                            rkey = status.split(":", 1)[1]
                            gated_tiles += 1
                            rejected_by_reason[rkey] = rejected_by_reason.get(rkey, 0) + 1
                        elif status == "no_coverage":
                            rejected_by_reason["no_coverage"] = rejected_by_reason.get("no_coverage", 0) + 1
                        else:
                            failed_tiles += 1

                if tar_path is not None and chunk_written_relpaths:
                    tmp_tar = tar_path.with_suffix(".tar.tmp")
                    with tarfile.open(tmp_tar, "w") as tf:
                        for rel in chunk_written_relpaths:
                            fpath = out_root / rel
                            if fpath.is_file():
                                tf.add(fpath, arcname=rel)
                    tmp_tar.replace(tar_path)

                # Release open handles and remove local COGs no longer needed by future chunks
                if cleanup_chunk_cogs and local_cog_paths:
                    with caches_lock:
                        for cache in open_caches:
                            cache.close_all()
                    future_bounds = remaining_chunk_bounds[chunk_idx + 1:]
                    bounds_by_href = dict(item_entries)
                    for href, lpath in list(local_cog_paths.items()):
                        db = bounds_by_href.get(href)
                        needed_later = (
                            eff_prefetch_mode == "download"
                            and any(_bbox_intersects(db, fb) for fb in future_bounds)
                        )
                        if not needed_later and lpath.is_file():
                            try:
                                lpath.unlink()
                            except OSError:
                                pass

                chunks_completed += 1
                snap = _snapshot("running")
                _write_telemetry_json(telemetry_path, snap)
                if progress_callback is not None:
                    progress_callback(snap)
    finally:
        if pipeline_pool is not None:
            for fut in prefetched_futures.values():
                fut.cancel()
            pipeline_pool.shutdown(wait=True, cancel_futures=True)
        for cache in open_caches:
            cache.close_all()
        if cleanup_chunk_cogs and resolved_cog_cache is not None and resolved_cog_cache.is_dir():
            for leftover in resolved_cog_cache.glob("*.tif*"):
                try:
                    leftover.unlink()
                except OSError:
                    pass

    final = _snapshot("completed")
    _write_telemetry_json(telemetry_path, final)
    return final
