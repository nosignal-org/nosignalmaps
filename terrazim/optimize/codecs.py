"""Lossless Terrain-RGB / Landcover codec re-encoding and opt-in z15 quantization."""

from __future__ import annotations

from dataclasses import dataclass
import io
import shutil
import subprocess
from typing import Any

import numpy as np
from PIL import Image

from terrazim.tiles.terrain_rgb import decode_terrain_rgb, encode_terrain_rgb

TERRAIN_CODECS: tuple[str, ...] = (
    "keep",
    "webp_lossless_m4_q90",
    "webp_lossless_m5_q95",
    "webp_lossless_m6_q100",
    "oxipng",
)
LANDCOVER_CODECS: tuple[str, ...] = (
    "keep",
    "png_indexed4",
    "png_indexed4_oxipng",
    "png_indexed4_oxipng_max",
    "webp_lossless_m6",
)

_OXIPNG_CLI: str | None = shutil.which("oxipng")
try:
    import oxipng as _pyoxipng  # type: ignore[import-untyped]
except Exception:
    _pyoxipng = None


@dataclass(frozen=True)
class CodecResult:
    """Result of re-encoding or quantizing a single tile blob."""

    data: bytes
    ext: str
    mimetype: str
    codec: str
    bytes_before: int
    bytes_after: int
    max_abs_error_m: float = 0.0
    mismatched_pixels: int = 0


def _optimize_png_bytes(png_bytes: bytes, *, level: int = 4) -> bytes:
    """Optimize PNG bytes via in-process `pyoxipng` or `oxipng` CLI when available."""
    if _pyoxipng is not None:
        try:
            opt = _pyoxipng.optimize_from_memory(png_bytes, level=level)
            if isinstance(opt, (bytes, bytearray)) and len(opt) < len(png_bytes):
                return bytes(opt)
            return png_bytes
        except Exception:
            pass
    if _OXIPNG_CLI is not None:
        try:
            proc = subprocess.run(
                [_OXIPNG_CLI, "-o", str(level), "--stdout", "-"],
                input=png_bytes,
                capture_output=True,
                check=False,
                timeout=30,
            )
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) < len(png_bytes):
                return proc.stdout
        except Exception:
            pass
    return png_bytes


def _ext_and_mime_for_ext(ext: str) -> tuple[str, str]:
    e = ext.lower()
    if e == ".webp":
        return ".webp", "image/webp"
    if e == ".png":
        return ".png", "image/png"
    if e in (".jpg", ".jpeg"):
        return e, "image/jpeg"
    return e, "application/octet-stream"


def reencode_terrain_webp(
    raw_bytes: bytes,
    *,
    codec: str = "webp_lossless_m4_q90",
    src_ext: str = ".webp",
    verify_exact: bool = True,
) -> CodecResult:
    """Losslessly re-encode a Terrain-RGB tile with exact 0.0 m roundtrip verification."""
    if codec not in TERRAIN_CODECS:
        raise ValueError(f"Unsupported terrain codec {codec!r}; expected one of {TERRAIN_CODECS}")

    norm_src_ext, src_mime = _ext_and_mime_for_ext(src_ext)
    if codec == "keep":
        return CodecResult(
            data=raw_bytes,
            ext=norm_src_ext,
            mimetype=src_mime,
            codec=codec,
            bytes_before=len(raw_bytes),
            bytes_after=len(raw_bytes),
            max_abs_error_m=0.0,
            mismatched_pixels=0,
        )

    img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    buf = io.BytesIO()
    if codec == "webp_lossless_m4_q90":
        img.save(buf, format="WEBP", lossless=True, quality=90, method=4)
        candidate = buf.getvalue()
        out_ext, out_mime = ".webp", "image/webp"
    elif codec == "webp_lossless_m5_q95":
        img.save(buf, format="WEBP", lossless=True, quality=95, method=5)
        candidate = buf.getvalue()
        out_ext, out_mime = ".webp", "image/webp"
    elif codec == "webp_lossless_m6_q100":
        img.save(buf, format="WEBP", lossless=True, quality=100, method=6)
        candidate = buf.getvalue()
        out_ext, out_mime = ".webp", "image/webp"
    else:  # oxipng
        img.save(buf, format="PNG", optimize=True, compress_level=9)
        candidate = _optimize_png_bytes(buf.getvalue())
        out_ext, out_mime = ".png", "image/png"

    # Never inflate a tile when container extension is unchanged
    if out_ext == norm_src_ext and len(candidate) >= len(raw_bytes):
        return CodecResult(
            data=raw_bytes,
            ext=norm_src_ext,
            mimetype=src_mime,
            codec=codec,
            bytes_before=len(raw_bytes),
            bytes_after=len(raw_bytes),
            max_abs_error_m=0.0,
            mismatched_pixels=0,
        )

    max_err = 0.0
    mismatched = 0
    if verify_exact:
        orig_rgb = np.asarray(img, dtype=np.uint8)
        cand_rgb = np.asarray(Image.open(io.BytesIO(candidate)).convert("RGB"), dtype=np.uint8)
        if cand_rgb.shape != orig_rgb.shape:
            raise ValueError(f"Decoded terrain shape mismatch for codec {codec!r}: {cand_rgb.shape} != {orig_rgb.shape}")
        mismatched = int(np.count_nonzero(np.any(cand_rgb != orig_rgb, axis=-1)))
        orig_elev = decode_terrain_rgb(orig_rgb)
        cand_elev = decode_terrain_rgb(cand_rgb)
        max_err = float(np.max(np.abs(cand_elev - orig_elev))) if orig_elev.size else 0.0
        if max_err != 0.0 or mismatched != 0:
            raise ValueError(
                f"Lossless terrain verification failed for codec {codec!r}: "
                f"max_abs_error_m={max_err}, mismatched_pixels={mismatched}"
            )

    return CodecResult(
        data=candidate,
        ext=out_ext,
        mimetype=out_mime,
        codec=codec,
        bytes_before=len(raw_bytes),
        bytes_after=len(candidate),
        max_abs_error_m=max_err,
        mismatched_pixels=mismatched,
    )


def _encode_identity_indexed4_png(arr: np.ndarray) -> bytes:
    """Encode 0..15 class array as 4-bit indexed PNG with identity grayscale palette (c,c,c)."""
    palette: list[int] = []
    for c in range(16):
        palette.extend((c, c, c))
    palette.extend((0, 0, 0) * (256 - 16))
    pal_img = Image.fromarray(arr.astype(np.uint8), mode="P")
    pal_img.putpalette(palette)
    buf = io.BytesIO()
    pal_img.save(buf, format="PNG", bits=4, optimize=True, compress_level=9)
    return buf.getvalue()


def _verify_landcover_exact(arr_expected: np.ndarray, blob: bytes) -> int:
    dec = Image.open(io.BytesIO(blob))
    direct = np.asarray(dec.convert("L"), dtype=np.uint8)
    if direct.shape != arr_expected.shape:
        return int(arr_expected.size)
    mismatched_l = int(np.count_nonzero(direct != arr_expected))
    rgba = np.asarray(dec.convert("RGBA"), dtype=np.uint8)
    mismatched_r = int(np.count_nonzero(rgba[..., 0] != arr_expected))
    return max(mismatched_l, mismatched_r)


def reencode_landcover_tile(
    raw_bytes: bytes,
    *,
    codec: str = "png_indexed4_oxipng",
    verify_exact: bool = True,
) -> CodecResult:
    """Losslessly re-encode a discrete landcover tile (classes 0..15) preserving Red-channel decode."""
    if codec not in LANDCOVER_CODECS:
        raise ValueError(f"Unsupported landcover codec {codec!r}; expected one of {LANDCOVER_CODECS}")

    if codec == "keep":
        return CodecResult(
            data=raw_bytes,
            ext=".png",
            mimetype="image/png",
            codec=codec,
            bytes_before=len(raw_bytes),
            bytes_after=len(raw_bytes),
            max_abs_error_m=0.0,
            mismatched_pixels=0,
        )

    arr = np.asarray(Image.open(io.BytesIO(raw_bytes)).convert("L"), dtype=np.uint8)
    if arr.size and int(arr.max()) > 15:
        raise ValueError(
            f"Landcover pixel value {int(arr.max())} exceeds 4-bit indexed limit (0..15)"
        )

    if codec in ("png_indexed4", "png_indexed4_oxipng", "png_indexed4_oxipng_max"):
        base_png = _encode_identity_indexed4_png(arr)
        candidate = base_png
        if codec in ("png_indexed4_oxipng", "png_indexed4_oxipng_max"):
            opt_level = 6 if codec == "png_indexed4_oxipng_max" else 4
            opt_png = _optimize_png_bytes(base_png, level=opt_level)
            if opt_png != base_png:
                # Guard against any optimizer altering palette or Red-channel decoding
                if _verify_landcover_exact(arr, opt_png) == 0:
                    candidate = opt_png
        out_ext, out_mime = ".png", "image/png"
    else:  # webp_lossless_m6
        rgb = np.repeat(arr[:, :, None], 3, axis=2)
        buf = io.BytesIO()
        Image.fromarray(rgb, mode="RGB").save(
            buf,
            format="WEBP",
            lossless=True,
            quality=100,
            method=6,
        )
        candidate = buf.getvalue()
        out_ext, out_mime = ".webp", "image/webp"

    # Never inflate PNG output when extension stays `.png`
    if out_ext == ".png" and len(candidate) >= len(raw_bytes):
        return CodecResult(
            data=raw_bytes,
            ext=".png",
            mimetype="image/png",
            codec=codec,
            bytes_before=len(raw_bytes),
            bytes_after=len(raw_bytes),
            max_abs_error_m=0.0,
            mismatched_pixels=0,
        )

    mismatched = 0
    if verify_exact:
        mismatched = _verify_landcover_exact(arr, candidate)
        if mismatched != 0:
            raise ValueError(
                f"Lossless landcover verification failed for codec {codec!r}: "
                f"mismatched_pixels={mismatched}"
            )

    return CodecResult(
        data=candidate,
        ext=out_ext,
        mimetype=out_mime,
        codec=codec,
        bytes_before=len(raw_bytes),
        bytes_after=len(candidate),
        max_abs_error_m=0.0,
        mismatched_pixels=mismatched,
    )


def should_strip_coarse_tile(
    z: int,
    *,
    strip_coarse_z_below: int | None = None,
) -> bool:
    """Return True if zoom level *z* should be stripped as redundant coarse basemap data."""
    if strip_coarse_z_below is None:
        return False
    return int(z) < int(strip_coarse_z_below)


def quantize_non_lidar_z15(
    elev_m: np.ndarray,
    lidar_mask: np.ndarray | None,
    *,
    z: int,
    step_m: float = 0.5,
    enabled: bool = False,
) -> tuple[np.ndarray, dict[str, float]]:
    """Opt-in Priority 3 quantization of non-LiDAR z15 elevations to *step_m* increments."""
    out = np.array(elev_m, copy=True)
    if not enabled or int(z) != 15:
        return out, {
            "max_abs_error_m": 0.0,
            "lidar_max_abs_error_m": 0.0,
            "non_lidar_max_abs_error_m": 0.0,
            "quantized_pixels": 0.0,
        }

    if step_m <= 0.0:
        raise ValueError(f"step_m must be > 0, got {step_m}")
    if lidar_mask is None:
        raise ValueError("lidar_mask is required when quantize_non_lidar_z15 is enabled")
    mask = np.asarray(lidar_mask, dtype=bool)
    if mask.shape != elev_m.shape:
        raise ValueError(
            f"lidar_mask shape {mask.shape} does not match elev_m shape {elev_m.shape}"
        )

    non_lidar = ~mask
    quantized_pixels = int(np.count_nonzero(non_lidar))
    if quantized_pixels > 0:
        out[non_lidar] = np.round(elev_m[non_lidar] / step_m) * step_m

    lidar_err = float(np.max(np.abs(out[mask] - elev_m[mask]))) if np.any(mask) else 0.0
    non_lidar_err = (
        float(np.max(np.abs(out[non_lidar] - elev_m[non_lidar]))) if quantized_pixels > 0 else 0.0
    )
    return out, {
        "max_abs_error_m": max(lidar_err, non_lidar_err),
        "lidar_max_abs_error_m": lidar_err,
        "non_lidar_max_abs_error_m": non_lidar_err,
        "quantized_pixels": float(quantized_pixels),
    }


def reencode_quantized_terrain_z15(
    raw_bytes: bytes,
    lidar_mask: np.ndarray,
    *,
    step_m: float = 0.5,
    codec: str = "webp_lossless_m4_q90",
    enabled: bool = False,
) -> CodecResult:
    """Decode, optionally quantize non-LiDAR z15 pixels under *lidar_mask*, and re-encode."""
    if not enabled:
        return reencode_terrain_webp(raw_bytes, codec=codec, verify_exact=True)

    orig_rgb = np.asarray(Image.open(io.BytesIO(raw_bytes)).convert("RGB"), dtype=np.uint8)
    orig_elev = decode_terrain_rgb(orig_rgb)
    q_elev, stats = quantize_non_lidar_z15(
        orig_elev,
        lidar_mask,
        z=15,
        step_m=step_m,
        enabled=True,
    )
    q_rgb = encode_terrain_rgb(q_elev)
    buf = io.BytesIO()
    if codec == "oxipng":
        Image.fromarray(q_rgb, mode="RGB").save(buf, format="PNG", optimize=True, compress_level=9)
        cand = _optimize_png_bytes(buf.getvalue())
        out_ext, out_mime = ".png", "image/png"
    elif codec == "webp_lossless_m6_q100":
        Image.fromarray(q_rgb, mode="RGB").save(buf, format="WEBP", lossless=True, quality=100, method=6)
        cand = buf.getvalue()
        out_ext, out_mime = ".webp", "image/webp"
    else:  # keep or webp_lossless_m4_q90
        Image.fromarray(q_rgb, mode="RGB").save(buf, format="WEBP", lossless=True, quality=90, method=4)
        cand = buf.getvalue()
        out_ext, out_mime = ".webp", "image/webp"

    return CodecResult(
        data=cand,
        ext=out_ext,
        mimetype=out_mime,
        codec=codec,
        bytes_before=len(raw_bytes),
        bytes_after=len(cand),
        max_abs_error_m=stats["max_abs_error_m"],
        mismatched_pixels=int(stats["quantized_pixels"]),
    )
