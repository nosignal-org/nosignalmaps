"""Garmin Custom Maps (.kmz) exporter for watches and handheld GPS units.

Produces standards-compliant KMZ archives containing ``doc.kml`` with WGS84
``<GroundOverlay>`` / ``<LatLonBox>`` entries and baseline non-progressive JPEG
tiles (SOF0 ``0xFFC0``, never SOF2 ``0xFFC2``) sized ``<= 1024x1024`` px and
``<= 3,000,000`` bytes per tile for copy to ``GARMIN/CustomMaps/``.

Designed with zero GDAL/rasterio/pyproj dependencies so it runs inside slim
container images using Terrain-RGB or RGB imagery tiles from directories or
``.zim`` archives.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
from pathlib import Path
import struct
import tempfile
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from libzim.reader import Archive
import mercantile
import numpy as np
from PIL import Image

from terrazim.mission.slicer import (
    _TOPO_STOPS,
    _sample_color_ramp,
    _sun_vector,
    parse_mission_geometry,
)
from terrazim.zim.zim_index import read_tile_by_zim_index

GARMIN_TARGET_FOLDER = "GARMIN/CustomMaps/"
GARMIN_MAX_TILE_PX = 1024
GARMIN_MAX_TILE_BYTES = 3_000_000
GARMIN_DEFAULT_TILE_PX = 512
GARMIN_DEFAULT_DRAW_ORDER = 50
GARMIN_DEFAULT_JPEG_QUALITY = 85
GARMIN_DEFAULT_ZOOM = 13
GARMIN_MIN_ZOOM = 0
GARMIN_MAX_ZOOM = 18
GARMIN_KMZ_CONTENT_TYPE = "application/vnd.google-earth.kmz"

VALID_GARMIN_MODES: tuple[str, ...] = ("hillshade", "slope", "imagery")
_MODE_ALIASES: dict[str, str] = {
    "satellite": "imagery",
}

GARMIN_PROFILES: dict[str, dict[str, Any]] = {
    "watch": {
        "name": "watch",
        "max_tiles": 100,
        "max_px": GARMIN_MAX_TILE_PX,
        "max_tile_bytes": GARMIN_MAX_TILE_BYTES,
        "target_folder": GARMIN_TARGET_FOLDER,
    },
    "handheld": {
        "name": "handheld",
        "max_tiles": 500,
        "max_px": GARMIN_MAX_TILE_PX,
        "max_tile_bytes": GARMIN_MAX_TILE_BYTES,
        "target_folder": GARMIN_TARGET_FOLDER,
    },
}

_TERRAIN_SUBDIRS: tuple[str, ...] = ("terrain-lidar", "terrain-base", "terrain-30m-compare", "terrain")
_IMAGERY_SUBDIRS: tuple[str, ...] = ("imagery", "basemap", "satellite")
_TERRAIN_EXTS: tuple[str, ...] = ("webp", "png")
_IMAGERY_EXTS: tuple[str, ...] = ("webp", "png", "jpg", "jpeg")
_EDGE_EPS = 1e-10
_MAX_DESCENDANT_DELTA = 2
_MAX_ANCESTOR_DELTA = 6


def normalize_garmin_profile(raw: str | None) -> str:
    """Normalize and validate a Garmin device profile (``watch`` or ``handheld``)."""
    val = str(raw if raw is not None else "watch").strip().lower()
    if val not in GARMIN_PROFILES:
        valid = ", ".join(sorted(GARMIN_PROFILES))
        raise ValueError(f"Invalid Garmin profile {raw!r}; expected one of: {valid}.")
    return val


def normalize_garmin_mode(raw: str | None) -> str:
    """Normalize and validate a Garmin render mode (``hillshade``, ``slope``, ``imagery``)."""
    val = str(raw if raw is not None else "hillshade").strip().lower()
    val = _MODE_ALIASES.get(val, val)
    if val not in VALID_GARMIN_MODES:
        valid = ", ".join(VALID_GARMIN_MODES)
        raise ValueError(f"Invalid Garmin mode {raw!r}; expected one of: {valid}.")
    return val


def _validate_draw_order(draw_order: Any) -> int:
    if isinstance(draw_order, bool):
        raise ValueError("draw_order must be an integer between 0 and 100.")
    try:
        val = int(draw_order)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid draw_order {draw_order!r}; expected integer 0..100.") from exc
    if val < 0 or val > 100:
        raise ValueError(f"Invalid draw_order {val}; must be between 0 and 100.")
    return val


def _validate_zoom(zoom: Any, *, default: int = GARMIN_DEFAULT_ZOOM) -> int:
    if zoom is None:
        return default
    if isinstance(zoom, bool):
        raise ValueError("zoom must be an integer between 0 and 18.")
    try:
        val = int(zoom)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid zoom {zoom!r}; expected integer {GARMIN_MIN_ZOOM}..{GARMIN_MAX_ZOOM}.") from exc
    if val < GARMIN_MIN_ZOOM or val > GARMIN_MAX_ZOOM:
        raise ValueError(f"Invalid zoom {val}; must be between {GARMIN_MIN_ZOOM} and {GARMIN_MAX_ZOOM}.")
    return val


def _validate_tile_px(tile_px: Any) -> int:
    if isinstance(tile_px, bool):
        raise ValueError("tile_px must be a positive integer.")
    try:
        val = int(tile_px)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid tile_px {tile_px!r}.") from exc
    if val < 1:
        raise ValueError(f"tile_px must be >= 1, got {val}.")
    return min(val, GARMIN_MAX_TILE_PX)


def _validate_jpeg_quality(jpeg_quality: Any) -> int:
    if isinstance(jpeg_quality, bool):
        raise ValueError("jpeg_quality must be an integer between 1 and 95.")
    try:
        val = int(jpeg_quality)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid jpeg_quality {jpeg_quality!r}.") from exc
    if val < 1 or val > 95:
        raise ValueError(f"jpeg_quality must be between 1 and 95, got {val}.")
    return val


def _normalize_bbox(bbox_or_geom: Any) -> tuple[float, float, float, float]:
    """Validate and normalize bbox list/tuple or GeoJSON geometry into ``(west, south, east, north)``."""
    if isinstance(bbox_or_geom, (list, tuple)):
        if len(bbox_or_geom) != 4:
            raise ValueError(
                f"Invalid bbox: expected 4 elements [west, south, east, north], got {len(bbox_or_geom)}."
            )
        try:
            w, s, e, n = (float(v) for v in bbox_or_geom)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid bbox coordinates: {exc}") from exc
        if not all(math.isfinite(v) for v in (w, s, e, n)):
            raise ValueError("Invalid bbox: coordinates must be finite numbers.")
        if w < -180.0 or e > 180.0 or s < -90.0 or n > 90.0:
            raise ValueError(f"Invalid bbox out of WGS84 range: [{w}, {s}, {e}, {n}].")
        if w >= e or s >= n:
            raise ValueError(f"Invalid bbox ordering (require west < east and south < north): [{w}, {s}, {e}, {n}].")
        return (w, s, e, n)

    poly = parse_mission_geometry(bbox_or_geom)
    w, s, e, n = poly.bounds
    if not all(math.isfinite(v) for v in (w, s, e, n)):
        raise ValueError("Invalid bbox: geometry bounds are non-finite.")
    return (float(w), float(s), float(e), float(n))


def _tile_range_for_bbox(bbox: tuple[float, float, float, float], zoom: int) -> tuple[int, int, int, int]:
    """Return inclusive ``(x_min, x_max, y_min, y_max)`` Web Mercator tile indices for *bbox* at *zoom*."""
    w, s, e, n = bbox
    lat_max_merc = 85.0511287798
    w_clamped = max(-180.0, min(180.0 - _EDGE_EPS, w))
    e_clamped = max(w_clamped, min(180.0 - _EDGE_EPS, e - _EDGE_EPS))
    n_clamped = max(-lat_max_merc, min(lat_max_merc, n))
    s_clamped = max(-lat_max_merc, min(n_clamped, s + _EDGE_EPS))

    ul = mercantile.tile(w_clamped, n_clamped, zoom)
    lr = mercantile.tile(e_clamped, s_clamped, zoom)
    max_idx = (1 << zoom) - 1
    x0 = max(0, min(ul.x, lr.x))
    x1 = min(max_idx, max(ul.x, lr.x))
    y0 = max(0, min(ul.y, lr.y))
    y1 = min(max_idx, max(ul.y, lr.y))
    return (x0, x1, y0, y1)


def count_tiles_for_bbox(bbox: tuple[float, float, float, float], zoom: int) -> int:
    """Count Web Mercator tiles intersecting *bbox* at *zoom* in O(1) time."""
    x0, x1, y0, y1 = _tile_range_for_bbox(bbox, zoom)
    return (x1 - x0 + 1) * (y1 - y0 + 1)


def select_effective_zoom(
    bbox: tuple[float, float, float, float],
    requested_zoom: int,
    max_tiles: int,
) -> tuple[int, int]:
    """Auto-downscale *requested_zoom* until tile count fits ``<= max_tiles``.

    Returns ``(effective_zoom, tile_count)``.
    """
    z = requested_zoom
    while z > GARMIN_MIN_ZOOM:
        cnt = count_tiles_for_bbox(bbox, z)
        if cnt <= max_tiles:
            return z, cnt
        z -= 1
    return GARMIN_MIN_ZOOM, count_tiles_for_bbox(bbox, GARMIN_MIN_ZOOM)


def _estimate_bytes_for_tiles(tile_count: int, tile_px: int, mode: str, jpeg_quality: int) -> tuple[int, int]:
    """Estimate per-tile and total KMZ byte sizes conservatively."""
    base_bpp = 0.24 if mode == "imagery" else (0.18 if mode == "slope" else 0.14)
    q_factor = 0.45 + (jpeg_quality / 100.0) * 0.9
    est_tile = max(2_048, int(tile_px * tile_px * base_bpp * q_factor))
    est_tile = min(est_tile, GARMIN_MAX_TILE_BYTES)
    kml_overhead = 512 + tile_count * 380
    total = tile_count * est_tile + kml_overhead
    return est_tile, total


def is_baseline_jpeg(data: bytes) -> bool:
    """Return True iff *data* is a valid baseline non-progressive JPEG (SOF0 present, no SOF2)."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return False
    pos = 2
    n = len(data)
    has_sof0 = False
    while pos < n:
        if data[pos] != 0xFF:
            return False
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker == 0xC0:  # SOF0 baseline DCT
            has_sof0 = True
        elif marker == 0xC2:  # SOF2 progressive DCT (rejected by Garmin devices)
            return False
        elif marker in (0xDA, 0xD9):  # SOS or EOI
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            return False
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            return False
        pos += seg_len
    return has_sof0


def encode_baseline_jpeg(
    img: Image.Image,
    *,
    quality: int = GARMIN_DEFAULT_JPEG_QUALITY,
    max_bytes: int = GARMIN_MAX_TILE_BYTES,
) -> bytes:
    """Encode a PIL image to baseline non-progressive JPEG within *max_bytes*."""
    rgb = img.convert("RGB")
    q_candidates = [quality]
    for fallback_q in (72, 58, 44, 32, 20, 12):
        if fallback_q < quality:
            q_candidates.append(fallback_q)

    current = rgb
    for _scale_attempt in range(4):
        for q in q_candidates:
            buf = io.BytesIO()
            current.save(
                buf,
                format="JPEG",
                quality=q,
                progressive=False,
                optimize=True,
                subsampling="4:2:0",
            )
            raw = buf.getvalue()
            if len(raw) <= max_bytes:
                if not is_baseline_jpeg(raw):
                    raise RuntimeError("Encoded JPEG failed baseline SOF0 verification.")
                return raw
        new_w = max(64, int(current.width * 0.75))
        new_h = max(64, int(current.height * 0.75))
        if new_w == current.width and new_h == current.height:
            break
        current = current.resize((new_w, new_h), Image.Resampling.LANCZOS)

    raise ValueError(f"Unable to encode baseline JPEG within max_tile_bytes={max_bytes}.")


def _decode_image_bytes(raw: bytes) -> Image.Image:
    with Image.open(io.BytesIO(raw)) as im:
        return im.convert("RGBA").copy()


def _composite_rgba_to_rgb(img: Image.Image, bg: tuple[int, int, int] = (232, 236, 240)) -> Image.Image:
    if img.mode != "RGBA":
        return img.convert("RGB")
    base = Image.new("RGB", img.size, bg)
    base.paste(img, mask=img.getchannel("A"))
    return base


def _render_terrain_rgb_image(
    rgba_img: Image.Image,
    z: int,
    y: int,
    *,
    mode: str,
    sun_azimuth: float,
    sun_elevation: float,
    exaggeration: float,
) -> Image.Image:
    """Render a Terrain-RGB RGBA image into an opaque RGB hillshade or slope image."""
    rgba = np.asarray(rgba_img.convert("RGBA"), dtype=np.float64)
    elev = -10000.0 + (rgba[..., 0] * 65536.0 + rgba[..., 1] * 256.0 + rgba[..., 2]) * 0.1
    nodata = (rgba[..., 3] == 0.0) | (elev <= -9000.0) | ~np.isfinite(elev)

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
    tile_scale = 256.0 / max(1.0, float(w))
    meters_per_px = max(1e-6, (156543.03392 * math.cos(lat_rad)) / n) * tile_scale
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
    sx2, sy2, sz2 = _sun_vector((sun_azimuth + 65.0) % 360.0, min(78.0, sun_elevation + 18.0))
    dot2 = np.maximum(0.0, unx * sx2 + uny * sy2 + unz * sz2)
    shade = 0.12 + 0.88 * dot1 + 0.15 * dot2
    slope_mag = 1.0 - unz

    if mode == "hillshade":
        t = (elev - 1100.0) / (2900.0 - 1100.0)
        pr, pg, pb = _sample_color_ramp(_TOPO_STOPS, t)
        contrast = np.clip(shade - slope_mag * 0.08, 0.2, 1.28)
        cr = pr * contrast
        cg = pg * contrast
        cb = pb * contrast
    elif mode == "slope":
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
    else:
        raise ValueError(f"Unsupported terrain render mode: {mode!r}")

    # Fill nodata with neutral light parchment tone for clean JPEG output
    cr = np.where(nodata, 224.0, cr)
    cg = np.where(nodata, 228.0, cg)
    cb = np.where(nodata, 232.0, cb)

    out = np.empty((h, w, 3), dtype=np.uint8)
    out[..., 0] = np.clip(np.rint(cr), 0, 255).astype(np.uint8)
    out[..., 1] = np.clip(np.rint(cg), 0, 255).astype(np.uint8)
    out[..., 2] = np.clip(np.rint(cb), 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode="RGB")


class _TileLoader:
    """Resolve exact, ancestor-cropped, or descendant-mosaicked tiles from directories and/or a ZIM archive."""

    def __init__(
        self,
        *,
        mode: str,
        tiles_dir: Path | None = None,
        imagery_dir: Path | None = None,
        zim_path: Path | None = None,
    ) -> None:
        self.mode = mode
        self.tiles_dir = Path(tiles_dir) if tiles_dir is not None else None
        self.imagery_dir = Path(imagery_dir) if imagery_dir is not None else None
        self.zim_path = Path(zim_path) if zim_path is not None else None
        self._archive: Archive | None = None
        self._idx_data: dict[str, Any] | None = None

        if self.zim_path is not None:
            if not self.zim_path.is_file():
                raise FileNotFoundError(f"ZIM archive not found: {self.zim_path}")
            self._archive = Archive(str(self.zim_path))
            idx_path = Path(f"{self.zim_path}.idx")
            if idx_path.is_file():
                try:
                    raw_idx = json.loads(idx_path.read_text(encoding="utf-8"))
                    if isinstance(raw_idx, dict):
                        self._idx_data = raw_idx
                except Exception:
                    self._idx_data = None

    def _read_exact_dir(self, z: int, x: int, y: int) -> Image.Image | None:
        if self.mode == "imagery":
            roots: list[Path] = []
            if self.imagery_dir is not None:
                roots.append(self.imagery_dir)
            if self.tiles_dir is not None and self.tiles_dir != self.imagery_dir:
                roots.append(self.tiles_dir)
            subdirs = _IMAGERY_SUBDIRS
            exts = _IMAGERY_EXTS
        else:
            roots = [self.tiles_dir] if self.tiles_dir is not None else []
            subdirs = _TERRAIN_SUBDIRS
            exts = _TERRAIN_EXTS

        for root in roots:
            if not root.is_dir():
                continue
            for sub in subdirs:
                for ext in exts:
                    cand = root / sub / str(z) / str(x) / f"{y}.{ext}"
                    if cand.is_file():
                        return _decode_image_bytes(cand.read_bytes())
            for ext in exts:
                cand = root / str(z) / str(x) / f"{y}.{ext}"
                if cand.is_file():
                    return _decode_image_bytes(cand.read_bytes())
        return None

    def _read_exact_zim(self, z: int, x: int, y: int) -> Image.Image | None:
        if self.zim_path is None or self._archive is None:
            return None

        if self.mode == "imagery":
            tiers = _IMAGERY_SUBDIRS
            exts = _IMAGERY_EXTS
        else:
            tiers = _TERRAIN_SUBDIRS
            exts = _TERRAIN_EXTS

        if self._idx_data is not None:
            for tier in tiers:
                raw = read_tile_by_zim_index(self.zim_path, self._idx_data, tier, z, x, y)
                if raw is not None:
                    return _decode_image_bytes(raw)

        for tier in tiers:
            for ext in exts:
                rel = f"tiles/{tier}/{z}/{x}/{y}.{ext}"
                if self._archive.has_entry_by_path(rel):
                    entry = self._archive.get_entry_by_path(rel)
                    hops = 0
                    while entry.is_redirect and hops < 8:
                        entry = entry.get_redirect_entry()
                        hops += 1
                    return _decode_image_bytes(bytes(entry.get_item().content))

        if self.mode == "imagery":
            for ext in exts:
                rel = f"tiles/{z}/{x}/{y}.{ext}"
                if self._archive.has_entry_by_path(rel):
                    entry = self._archive.get_entry_by_path(rel)
                    hops = 0
                    while entry.is_redirect and hops < 8:
                        entry = entry.get_redirect_entry()
                        hops += 1
                    return _decode_image_bytes(bytes(entry.get_item().content))
        return None

    def _read_exact(self, z: int, x: int, y: int) -> Image.Image | None:
        img = self._read_exact_dir(z, x, y)
        if img is not None:
            return img
        return self._read_exact_zim(z, x, y)

    def load_tile(self, z: int, x: int, y: int) -> Image.Image | None:
        """Load tile image at ``(z, x, y)`` with ancestor-crop and descendant-mosaic fallbacks."""
        exact = self._read_exact(z, x, y)
        if exact is not None:
            return exact

        # Ancestor crop (requested zoom higher than stored tile zoom)
        resample = Image.Resampling.NEAREST if self.mode != "imagery" else Image.Resampling.BILINEAR
        for delta in range(1, _MAX_ANCESTOR_DELTA + 1):
            pz = z - delta
            if pz < 0:
                break
            factor = 1 << delta
            px = x // factor
            py = y // factor
            parent = self._read_exact(pz, px, py)
            if parent is not None:
                pw, ph = parent.size
                sub_w = pw / factor
                sub_h = ph / factor
                ox = (x % factor) * sub_w
                oy = (y % factor) * sub_h
                box = (int(round(ox)), int(round(oy)), int(round(ox + sub_w)), int(round(oy + sub_h)))
                return parent.crop(box).resize((pw, ph), resample)

        # Descendant mosaic (auto-zoom downscaled below stored tile zoom)
        for delta in range(1, _MAX_DESCENDANT_DELTA + 1):
            cz = z + delta
            if cz > GARMIN_MAX_ZOOM:
                break
            factor = 1 << delta
            x0 = x * factor
            y0 = y * factor
            found: list[tuple[int, int, Image.Image]] = []
            for dx in range(factor):
                for dy in range(factor):
                    child = self._read_exact(cz, x0 + dx, y0 + dy)
                    if child is not None:
                        found.append((dx, dy, child))
            if found:
                cell_px = max(32, 256 // factor)
                canvas = Image.new("RGBA", (cell_px * factor, cell_px * factor), (0, 0, 0, 0))
                for dx, dy, child in found:
                    canvas.paste(child.resize((cell_px, cell_px), resample), (dx * cell_px, dy * cell_px))
                return canvas

        return None


def _build_garmin_doc_kml(
    overlays: list[tuple[int, int, int, str]],
    *,
    mission_name: str,
    draw_order: int,
    profile: str,
    mode: str,
) -> bytes:
    kml = ET.Element("kml", {"xmlns": "http://www.opengis.net/kml/2.2"})
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = mission_name
    ET.SubElement(doc, "description").text = (
        f"NoSignalMaps Garmin Custom Map ({profile}, {mode}) - copy to {GARMIN_TARGET_FOLDER}"
    )

    for z, x, y, href in overlays:
        b = mercantile.bounds(x, y, z)
        ov = ET.SubElement(doc, "GroundOverlay")
        ET.SubElement(ov, "name").text = f"tile_z{z}_x{x}_y{y}"
        ET.SubElement(ov, "drawOrder").text = str(draw_order)
        icon = ET.SubElement(ov, "Icon")
        ET.SubElement(icon, "href").text = href
        latlon = ET.SubElement(ov, "LatLonBox")
        ET.SubElement(latlon, "north").text = f"{b.north:.8f}"
        ET.SubElement(latlon, "south").text = f"{b.south:.8f}"
        ET.SubElement(latlon, "east").text = f"{b.east:.8f}"
        ET.SubElement(latlon, "west").text = f"{b.west:.8f}"

    return ET.tostring(kml, encoding="utf-8", xml_declaration=True)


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


def estimate_garmin_kmz(
    bbox: Any,
    *,
    profile: str = "watch",
    mode: str = "hillshade",
    requested_zoom: int | None = None,
    draw_order: int = GARMIN_DEFAULT_DRAW_ORDER,
    tile_px: int = GARMIN_DEFAULT_TILE_PX,
    jpeg_quality: int = GARMIN_DEFAULT_JPEG_QUALITY,
    tiles_dir: Path | None = None,
    zim_path: Path | None = None,
) -> dict[str, Any]:
    """Estimate tile budget, auto-downscaled zoom, and byte size for a Garmin Custom Maps ``.kmz``."""
    norm_bbox = _normalize_bbox(bbox)
    norm_profile = normalize_garmin_profile(profile)
    norm_mode = normalize_garmin_mode(mode)
    norm_draw_order = _validate_draw_order(draw_order)
    req_zoom = _validate_zoom(requested_zoom)
    norm_px = _validate_tile_px(tile_px)
    norm_quality = _validate_jpeg_quality(jpeg_quality)

    if zim_path is not None and not Path(zim_path).is_file():
        raise FileNotFoundError(f"ZIM archive not found: {zim_path}")

    prof = GARMIN_PROFILES[norm_profile]
    max_tiles = int(prof["max_tiles"])
    effective_zoom, tile_count = select_effective_zoom(norm_bbox, req_zoom, max_tiles)
    est_tile_bytes, est_total_bytes = _estimate_bytes_for_tiles(tile_count, norm_px, norm_mode, norm_quality)

    return {
        "profile": norm_profile,
        "mode": norm_mode,
        "bbox": [round(v, 6) for v in norm_bbox],
        "requested_zoom": req_zoom,
        "effective_zoom": effective_zoom,
        "zoom_downscaled": effective_zoom < req_zoom,
        "tile_count": tile_count,
        "max_tiles": max_tiles,
        "max_px": GARMIN_MAX_TILE_PX,
        "max_tile_bytes": GARMIN_MAX_TILE_BYTES,
        "tile_px": norm_px,
        "jpeg_quality": norm_quality,
        "draw_order": norm_draw_order,
        "estimated_tile_bytes": est_tile_bytes,
        "estimated_bytes": est_total_bytes,
        "fits_device": tile_count <= max_tiles,
        "target_folder": GARMIN_TARGET_FOLDER,
        "has_tiles_dir": bool(tiles_dir is not None and Path(tiles_dir).is_dir()),
        "has_zim": bool(zim_path is not None and Path(zim_path).is_file()),
    }


def export_garmin_kmz(
    bbox: Any,
    output_path: Path | str | None = None,
    *,
    profile: str = "watch",
    mode: str = "hillshade",
    requested_zoom: int | None = None,
    draw_order: int = GARMIN_DEFAULT_DRAW_ORDER,
    tile_px: int = GARMIN_DEFAULT_TILE_PX,
    jpeg_quality: int = GARMIN_DEFAULT_JPEG_QUALITY,
    mission_name: str = "NoSignalMaps Garmin Custom Map",
    tiles_dir: Path | None = None,
    imagery_dir: Path | None = None,
    zim_path: Path | None = None,
    sun_azimuth: float = 315.0,
    sun_elevation: float = 35.0,
    exaggeration: float = 2.0,
) -> dict[str, Any]:
    """Build a Garmin Custom Maps ``.kmz`` archive and optionally write it atomically to *output_path*."""
    est = estimate_garmin_kmz(
        bbox,
        profile=profile,
        mode=mode,
        requested_zoom=requested_zoom,
        draw_order=draw_order,
        tile_px=tile_px,
        jpeg_quality=jpeg_quality,
        tiles_dir=tiles_dir,
        zim_path=zim_path,
    )
    norm_bbox = _normalize_bbox(bbox)
    norm_profile = str(est["profile"])
    norm_mode = str(est["mode"])
    norm_draw_order = int(est["draw_order"])
    effective_zoom = int(est["effective_zoom"])
    norm_px = int(est["tile_px"])
    norm_quality = int(est["jpeg_quality"])
    max_tiles = int(est["max_tiles"])

    x0, x1, y0, y1 = _tile_range_for_bbox(norm_bbox, effective_zoom)
    loader = _TileLoader(
        mode=norm_mode,
        tiles_dir=tiles_dir,
        imagery_dir=imagery_dir,
        zim_path=zim_path,
    )

    overlays: list[tuple[int, int, int, str]] = []
    tiles_with_data = 0
    missing_tiles = 0
    neutral_rgb = (224, 228, 232)

    kmz_buf = io.BytesIO()
    with zipfile.ZipFile(kmz_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for tx in range(x0, x1 + 1):
            for ty in range(y0, y1 + 1):
                src_rgba = loader.load_tile(effective_zoom, tx, ty)
                if src_rgba is not None:
                    tiles_with_data += 1
                    if norm_mode == "imagery":
                        rgb_img = _composite_rgba_to_rgb(src_rgba, bg=neutral_rgb)
                    else:
                        rgb_img = _render_terrain_rgb_image(
                            src_rgba,
                            effective_zoom,
                            ty,
                            mode=norm_mode,
                            sun_azimuth=sun_azimuth,
                            sun_elevation=sun_elevation,
                            exaggeration=exaggeration,
                        )
                else:
                    missing_tiles += 1
                    rgb_img = Image.new("RGB", (norm_px, norm_px), neutral_rgb)

                if rgb_img.width != norm_px or rgb_img.height != norm_px:
                    rgb_img = rgb_img.resize((norm_px, norm_px), Image.Resampling.LANCZOS)

                jpg_bytes = encode_baseline_jpeg(
                    rgb_img,
                    quality=norm_quality,
                    max_bytes=GARMIN_MAX_TILE_BYTES,
                )
                href = f"files/tile_z{effective_zoom}_x{tx}_y{ty}.jpg"
                zf.writestr(href, jpg_bytes, compress_type=zipfile.ZIP_STORED)
                overlays.append((effective_zoom, tx, ty, href))

        doc_kml = _build_garmin_doc_kml(
            overlays,
            mission_name=mission_name,
            draw_order=norm_draw_order,
            profile=norm_profile,
            mode=norm_mode,
        )
        zf.writestr("doc.kml", doc_kml, compress_type=zipfile.ZIP_DEFLATED)

    kmz_bytes = kmz_buf.getvalue()
    sha256_hex = hashlib.sha256(kmz_bytes).hexdigest()

    result: dict[str, Any] = {
        "profile": norm_profile,
        "mode": norm_mode,
        "bbox": est["bbox"],
        "requested_zoom": est["requested_zoom"],
        "effective_zoom": effective_zoom,
        "zoom_downscaled": est["zoom_downscaled"],
        "tile_count": len(overlays),
        "tiles_with_data": tiles_with_data,
        "missing_tiles": missing_tiles,
        "max_tiles": max_tiles,
        "max_px": GARMIN_MAX_TILE_PX,
        "max_tile_bytes": GARMIN_MAX_TILE_BYTES,
        "tile_px": norm_px,
        "draw_order": norm_draw_order,
        "size_bytes": len(kmz_bytes),
        "sha256": sha256_hex,
        "fits_device": len(overlays) <= max_tiles,
        "target_folder": GARMIN_TARGET_FOLDER,
    }

    if output_path is not None:
        out = Path(output_path)
        _atomic_write_bytes(out, kmz_bytes)
        result["output_path"] = str(out)
    else:
        result["kmz_bytes"] = kmz_bytes

    return result
