"""Zero-GCS/R2 offline-first media pipeline, BLAKE3 blob store, and on-the-fly resizer."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import io
import math
from pathlib import Path
import re
import time
from typing import Any

from blake3 import blake3
from PIL import Image, ImageOps

ALLOWED_WIDTHS: tuple[int, ...] = (160, 320, 640, 1024, 1600)
ALLOWED_FORMATS: tuple[str, ...] = ("webp", "jpeg", "orig")
QUALITY_BUCKETS: tuple[int, ...] = (65, 75, 82)
BAO_CHUNK_GROUP_BYTES = 16 * 1024  # 16 KiB aligned with iroh-blobs BAO groups

MAX_COMPRESSED_BYTES_P2P = 8 * 1024 * 1024
MAX_COMPRESSED_BYTES_HUB = 16 * 1024 * 1024
MAX_IMAGE_DIM = 6000
MAX_IMAGE_PIXELS = 24_000_000

BLAKE3_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_EXT_TO_MIME: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


# ---------------------------------------------------------------------------
# Magic-Byte MIME Sniffing & Pixel-Bomb Guards (FN-V19)
# ---------------------------------------------------------------------------


def sniff_mime(data: bytes, *, claimed_ext: str | None = None) -> str:
    """Detect image MIME strictly from magic bytes; reject SVG/HTML/XML/PDF and mismatches."""
    if not data:
        raise ValueError("empty_media_payload")
    head = data[:64].lstrip()
    head_low = head.lower()
    if head_low.startswith((b"<svg", b"<?xml", b"<!doctype", b"<html", b"<script")):
        raise ValueError("forbidden_active_document_mime")
    if data.startswith(b"%PDF"):
        raise ValueError("forbidden_pdf_mime")

    if data.startswith(b"\xff\xd8\xff"):
        detected = "image/jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        detected = "image/png"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        detected = "image/webp"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        detected = "image/gif"
    else:
        raise ValueError("unsupported_or_unknown_magic_bytes")

    if claimed_ext is not None:
        ext = claimed_ext.lower() if claimed_ext.startswith(".") else f".{claimed_ext.lower()}"
        expected = _EXT_TO_MIME.get(ext)
        if expected is None:
            raise ValueError(f"forbidden_extension:{ext}")
        if expected != detected:
            raise ValueError(f"mime_extension_mismatch: claimed {ext} ({expected}) != {detected}")
    return detected


def check_pixel_bomb(
    data: bytes,
    *,
    claimed_ext: str | None = None,
    max_bytes: int = MAX_COMPRESSED_BYTES_HUB,
    max_dim: int = MAX_IMAGE_DIM,
    max_pixels: int = MAX_IMAGE_PIXELS,
) -> tuple[int, int, str]:
    """Validate compressed size, magic-byte MIME, and header-only image dimensions."""
    if len(data) > max_bytes:
        raise ValueError(f"compressed_input_too_large: {len(data)} > {max_bytes}")
    mime = sniff_mime(data, claimed_ext=claimed_ext)
    # Header-only inspect without calling .load() so huge images never allocate pixel buffers.
    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit
    if w <= 0 or h <= 0:
        raise ValueError("invalid_image_dimensions")
    if w > max_dim or h > max_dim:
        raise ValueError(f"pixel_bomb_dimension_cap: {w}x{h} exceeds max_dim={max_dim}")
    if (w * h) > max_pixels:
        raise ValueError(f"pixel_bomb_pixel_cap: {w * h} exceeds max_pixels={max_pixels}")
    return w, h, mime


# ---------------------------------------------------------------------------
# EXIF/GPS/Serial Stripping, Orientation Bake-in, ThumbHash Token (FN-V16)
# ---------------------------------------------------------------------------


def strip_metadata_and_orient(
    data: bytes,
    *,
    claimed_ext: str | None = None,
    max_bytes: int = MAX_COMPRESSED_BYTES_P2P,
    max_dim: int = MAX_IMAGE_DIM,
    max_pixels: int = MAX_IMAGE_PIXELS,
) -> Image.Image:
    """Apply EXIF orientation to pixels and return a clean metadata-free RGB/RGBA Image."""
    check_pixel_bomb(
        data,
        claimed_ext=claimed_ext,
        max_bytes=max_bytes,
        max_dim=max_dim,
        max_pixels=max_pixels,
    )
    with Image.open(io.BytesIO(data)) as raw:
        raw.load()
        oriented = ImageOps.exif_transpose(raw)
        mode = "RGBA" if oriented.mode in ("RGBA", "LA") else "RGB"
        converted = oriented.convert(mode)
        # Reconstructing from raw pixel bytes guarantees zero EXIF/GPS/XMP/IPTC/ICC carryover.
        clean = Image.frombytes(mode, converted.size, converted.tobytes())
        return clean


def compute_thumbhash_token(img: Image.Image) -> str:
    """Compute a deterministic compact ThumbHash-style base64url token (<= 48 bytes).

    Layout (22 bytes raw -> 30 chars base64url):
    - byte 0: version (0x01) + flags (alpha bit)
    - bytes 1..3: mean R, G, B (0..255)
    - byte 4: quantized aspect ratio (log2(w/h) clamped to [-2, 2] -> 0..255)
    - bytes 5..12: 4x4 low-frequency luminance nibbles (16 x 4-bit = 8 bytes)
    - bytes 13..20: 4x4 Cb/Cr chroma nibbles packed (8 bytes)
    - byte 21: dynamic range / contrast byte
    """
    w, h = img.size
    has_alpha = 1 if img.mode == "RGBA" else 0
    rgb = img.convert("RGB")
    small = rgb.resize((4, 4), Image.Resampling.LANCZOS)
    pixels = list(small.get_flattened_data())
    mean_r = sum(p[0] for p in pixels) // len(pixels)
    mean_g = sum(p[1] for p in pixels) // len(pixels)
    mean_b = sum(p[2] for p in pixels) // len(pixels)

    ratio = math.log2(max(0.25, min(4.0, w / max(1, h))))
    aspect_byte = int(round(((ratio + 2.0) / 4.0) * 255.0))
    aspect_byte = max(0, min(255, aspect_byte))

    luma = [int(round(0.299 * r + 0.587 * g + 0.114 * b)) for r, g, b in pixels]
    contrast = max(luma) - min(luma)
    luma_nibbles = [max(0, min(15, v // 16)) for v in luma]
    luma_bytes = bytes((luma_nibbles[i] << 4) | luma_nibbles[i + 1] for i in range(0, 16, 2))

    chroma_vals: list[int] = []
    for r, g, b in pixels:
        cb = int(round(128 - 0.1687 * r - 0.3313 * g + 0.5 * b))
        cr = int(round(128 + 0.5 * r - 0.4187 * g - 0.0813 * b))
        chroma_vals.append(max(0, min(15, (cb + cr) // 32)))
    chroma_bytes = bytes((chroma_vals[i] << 4) | chroma_vals[i + 1] for i in range(0, 16, 2))

    raw = bytes([0x01 | (has_alpha << 7), mean_r, mean_g, mean_b, aspect_byte]) + luma_bytes + chroma_bytes + bytes([contrast])
    assert len(raw) == 22
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    assert len(token.encode("utf-8")) <= 48
    return token


def _encode_resized(img: Image.Image, target_w: int, fmt: str, quality: int) -> bytes:
    """Encode `img` without upscaling and with zero metadata attached."""
    src_w, src_h = img.size
    eff_w = min(src_w, target_w)
    if eff_w < src_w:
        eff_h = max(1, int(round(src_h * (eff_w / src_w))))
        work = img.resize((eff_w, eff_h), Image.Resampling.LANCZOS)
    else:
        work = img
    buf = io.BytesIO()
    if fmt == "webp":
        work.save(buf, format="WEBP", quality=quality, method=4)
    elif fmt == "jpeg":
        work.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    else:
        raise ValueError(f"unsupported target encode format: {fmt}")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# BLAKE3 Content-Addressed BlobStore & Mobile LRU Eviction (FN-V17)
# ---------------------------------------------------------------------------


_EVICT_TIER_ORDER: dict[str, int] = {
    "w1600": 0,
    "orig": 0,
    "w1024": 1,
    "w640": 2,
    "w320": 3,
    "w160": 4,
}


class BlobStore:
    """Content-addressed local filesystem blob store aligned with 16 KiB BAO groups."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.meta: dict[str, dict[str, Any]] = {}
        self.rendition_map: dict[str, dict[str, str]] = {}  # orig_hash -> {w320: hash, ...}

    def _path_for_digest(self, digest: str) -> Path:
        if not BLAKE3_HEX_RE.match(digest):
            raise ValueError(f"invalid_blake3_digest: {digest}")
        return self.root_dir / digest[:2] / digest

    def put_bytes(
        self,
        data: bytes,
        *,
        mime: str = "image/webp",
        rendition: str = "orig",
        width: int = 0,
        height: int = 0,
        pinned: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        digest = blake3(data).hexdigest()
        dest = self._path_for_digest(digest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_bytes(data)
        ts = time.time() if now_ts is None else float(now_ts)
        info = {
            "blake3": digest,
            "byte_len": len(data),
            "bao_chunk_groups": math.ceil(len(data) / BAO_CHUNK_GROUP_BYTES) if data else 0,
            "mime": mime,
            "rendition": rendition,
            "width": width,
            "height": height,
            "pinned": pinned or self.meta.get(digest, {}).get("pinned", False),
            "last_access_ts": ts,
        }
        self.meta[digest] = info
        return dict(info)

    def get_bytes(self, digest: str, *, now_ts: float | None = None) -> bytes | None:
        path = self._path_for_digest(digest)
        if not path.is_file():
            return None
        if digest in self.meta:
            self.meta[digest]["last_access_ts"] = time.time() if now_ts is None else float(now_ts)
        return path.read_bytes()

    def exists(self, digest: str) -> bool:
        try:
            return self._path_for_digest(digest).is_file()
        except ValueError:
            return False

    def total_bytes(self) -> int:
        return sum(m["byte_len"] for m in self.meta.values() if self._path_for_digest(m["blake3"]).is_file())

    def ingest_photo(
        self,
        raw_bytes: bytes,
        *,
        claimed_ext: str | None = None,
        pinned: bool = False,
        include_w1600: bool = False,
        quality: int = 75,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Strip EXIF/GPS, bake orientation, generate ThumbHash & P2P `w320`/`w1024` WebP blobs."""
        clean = strip_metadata_and_orient(raw_bytes, claimed_ext=claimed_ext)
        src_w, src_h = clean.size
        thumb_hash = compute_thumbhash_token(clean)

        renditions: dict[str, str] = {}
        details: dict[str, dict[str, Any]] = {}
        targets = [("w320", 320), ("w1024", 1024)]
        if include_w1600:
            targets.append(("w1600", 1600))

        for label, tw in targets:
            encoded = _encode_resized(clean, tw, "webp", quality)
            eff_w = min(src_w, tw)
            eff_h = max(1, int(round(src_h * (eff_w / src_w)))) if eff_w < src_w else src_h
            info = self.put_bytes(
                encoded,
                mime="image/webp",
                rendition=label,
                width=eff_w,
                height=eff_h,
                pinned=pinned,
                now_ts=now_ts,
            )
            renditions[label] = info["blake3"]
            details[label] = info

        # Register reverse lookup so requesting any rendition or hero hash finds siblings.
        primary = renditions["w1024"]
        for d in renditions.values():
            self.rendition_map[d] = dict(renditions)

        return {
            "thumb_hash": thumb_hash,
            "renditions": renditions,
            "primary_blake3": primary,
            "aspect_ratio": round(src_w / max(1, src_h), 4),
            "mime": "image/webp",
            "byte_len": details["w1024"]["byte_len"],
            "details": details,
        }

    def evict_mobile_lru(self, max_bytes: int) -> list[str]:
        """Evict unpinned blobs in tier order `w1600 -> w1024 -> w320` (oldest first)."""
        evicted: list[str] = []
        current = self.total_bytes()
        if current <= max_bytes:
            return evicted
        candidates = [
            m for m in self.meta.values() if not m.get("pinned", False)
        ]
        candidates.sort(
            key=lambda m: (
                _EVICT_TIER_ORDER.get(m.get("rendition", "orig"), 0),
                m.get("last_access_ts", 0.0),
            )
        )
        for m in candidates:
            if current <= max_bytes:
                break
            digest = m["blake3"]
            path = self._path_for_digest(digest)
            if path.is_file():
                path.unlink()
            current -= m["byte_len"]
            self.meta.pop(digest, None)
            evicted.append(digest)
        return evicted


# ---------------------------------------------------------------------------
# Zero-GCS/R2 On-the-Fly Media Resizer HTTP Contract (FN-V18)
# ---------------------------------------------------------------------------


@dataclass
class MediaResponse:
    """HTTP-contract response produced by `MediaResizer.handle_request`."""

    status: int
    headers: dict[str, str]
    body: bytes = b""


def bucket_quality(q: int) -> int:
    """Snap `q` in `[60, 85]` to nearest canonical cache bucket `{65, 75, 82}`."""
    if not (60 <= q <= 85):
        raise ValueError(f"quality_out_of_range: {q} (must be 60..85)")
    return min(QUALITY_BUCKETS, key=lambda b: abs(b - q))


def sign_media_url(
    blake3_hex: str,
    params: dict[str, Any],
    *,
    key: bytes,
    salt: bytes = b"",
) -> str:
    """Compute imgproxy-style base64url-nopad HMAC-SHA256 signature for `/api/media/{blake3}`."""
    canonical_qs = "&".join(
        f"{k}={params[k]}"
        for k in sorted(params)
        if k != "sig" and params[k] is not None
    )
    msg = salt + f"/api/media/{blake3_hex}?{canonical_qs}".encode("utf-8")
    mac = hmac.new(key, msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")


def verify_media_signature(
    blake3_hex: str,
    params: dict[str, Any],
    sig: str,
    *,
    key: bytes,
    salt: bytes = b"",
) -> bool:
    """Constant-time HMAC-SHA256 verification."""
    expected = sign_media_url(blake3_hex, params, key=key, salt=salt)
    return hmac.compare_digest(expected, sig)


class MediaResizer:
    """Local zero-cloud resizer serving `GET /api/media/{blake3_hex}` with disk LRU cache."""

    def __init__(
        self,
        store: BlobStore,
        cache_dir: Path | str,
        *,
        cache_max_bytes: int = 10 * 1024 * 1024,
        signing_key: bytes | None = None,
        signing_salt: bytes = b"",
    ) -> None:
        self.store = store
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_max_bytes = max(1024, int(cache_max_bytes))
        self.signing_key = signing_key
        self.signing_salt = signing_salt
        self._cache_index: dict[str, dict[str, Any]] = {}

    def cache_total_bytes(self) -> int:
        return sum(e["size"] for e in self._cache_index.values() if Path(e["path"]).is_file())

    def _evict_cache_if_needed(self) -> None:
        high_watermark = int(self.cache_max_bytes * 0.9)
        target = int(self.cache_max_bytes * 0.8)
        total = self.cache_total_bytes()
        if total <= high_watermark:
            return
        items = sorted(self._cache_index.items(), key=lambda kv: kv[1]["last_access_ts"])
        for key, entry in items:
            if total <= target:
                break
            p = Path(entry["path"])
            if p.is_file():
                p.unlink()
            total -= entry["size"]
            self._cache_index.pop(key, None)

    def _base_headers(self, *, gated: bool) -> dict[str, str]:
        return {
            "Cache-Control": (
                "private, max-age=31536000, immutable"
                if gated
                else "public, max-age=31536000, immutable"
            ),
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        }

    def handle_request(
        self,
        path: str,
        query: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> MediaResponse:
        """Serve `GET /api/media/{blake3_hex}?w=&fmt=&q=&sig=` per HTTP contract."""
        q_params = {k: str(v) for k, v in (query or {}).items()}
        req_headers = {k.lower(): v for k, v in (headers or {}).items()}

        if "://" in path or ".." in path or "%2f" in path.lower() or "\\" in path:
            return MediaResponse(400, {"Content-Type": "text/plain"}, b"invalid_path")
        prefix = "/api/media/"
        if not path.startswith(prefix):
            return MediaResponse(400, {"Content-Type": "text/plain"}, b"invalid_endpoint")
        digest = path[len(prefix) :]
        if not BLAKE3_HEX_RE.match(digest):
            return MediaResponse(400, {"Content-Type": "text/plain"}, b"invalid_blake3_hex")

        # Validate allowlists.
        try:
            req_w = int(q_params.get("w", "1024"))
        except ValueError:
            return MediaResponse(400, {"Content-Type": "text/plain"}, b"invalid_width")
        if req_w not in ALLOWED_WIDTHS:
            return MediaResponse(400, {"Content-Type": "text/plain"}, b"width_not_allowlisted")

        req_fmt = q_params.get("fmt", "webp").lower()
        if req_fmt not in ALLOWED_FORMATS:
            return MediaResponse(400, {"Content-Type": "text/plain"}, b"format_not_allowlisted")

        try:
            raw_q = int(q_params.get("q", "75"))
            q_bucket = bucket_quality(raw_q)
        except ValueError:
            return MediaResponse(400, {"Content-Type": "text/plain"}, b"quality_not_allowlisted")

        # Optional HMAC verification.
        gated = self.signing_key is not None
        if self.signing_key is not None:
            sig = q_params.get("sig", "")
            if not sig or not verify_media_signature(
                digest, q_params, sig, key=self.signing_key, salt=self.signing_salt
            ):
                return MediaResponse(403, {"Content-Type": "text/plain"}, b"forbidden_bad_signature")

        # Fetch source blob.
        src_bytes = self.store.get_bytes(digest)
        if src_bytes is None:
            return MediaResponse(404, {"Content-Type": "text/plain"}, b"blob_not_found")

        try:
            src_w, _, src_mime = check_pixel_bomb(
                src_bytes, max_bytes=MAX_COMPRESSED_BYTES_HUB
            )
        except ValueError as exc:
            return MediaResponse(422, {"Content-Type": "text/plain"}, str(exc).encode("utf-8"))

        # Never upscale beyond source width.
        eff_w = min(src_w, req_w)
        etag = f'"{digest}-w{eff_w}-{req_fmt}-q{q_bucket}"'
        base_hdr = self._base_headers(gated=gated)
        base_hdr["ETag"] = etag

        if req_headers.get("if-none-match") == etag:
            return MediaResponse(304, base_hdr, b"")

        # Serve original bytes directly.
        if req_fmt == "orig":
            hdr = dict(base_hdr)
            hdr["Content-Type"] = src_mime
            hdr["X-Media-Cache"] = "RENDITION"
            return MediaResponse(200, hdr, src_bytes)

        # Direct P2P rendition hit if exact pre-generated WebP rendition exists.
        if req_fmt == "webp" and q_bucket == 75:
            siblings = self.store.rendition_map.get(digest, {})
            label = f"w{req_w}"
            if label in siblings and self.store.exists(siblings[label]):
                rend_bytes = self.store.get_bytes(siblings[label])
                if rend_bytes is not None:
                    hdr = dict(base_hdr)
                    hdr["Content-Type"] = "image/webp"
                    hdr["X-Media-Cache"] = "RENDITION"
                    return MediaResponse(200, hdr, rend_bytes)

        # Derivative LRU cache lookup.
        cache_key = blake3(f"{digest}|{eff_w}|{req_fmt}|{q_bucket}".encode("utf-8")).hexdigest()
        content_type = "image/webp" if req_fmt == "webp" else "image/jpeg"
        cache_entry = self._cache_index.get(cache_key)
        if cache_entry is not None and Path(cache_entry["path"]).is_file():
            cache_entry["last_access_ts"] = time.time()
            hdr = dict(base_hdr)
            hdr["Content-Type"] = content_type
            hdr["X-Media-Cache"] = "HIT"
            return MediaResponse(200, hdr, Path(cache_entry["path"]).read_bytes())

        # Fresh resize from source (re-stripping metadata as defense in depth).
        clean = strip_metadata_and_orient(src_bytes, max_bytes=MAX_COMPRESSED_BYTES_HUB)
        out_bytes = _encode_resized(clean, eff_w, req_fmt, q_bucket)
        cache_path = self.cache_dir / f"{cache_key}.{req_fmt}"
        cache_path.write_bytes(out_bytes)
        self._cache_index[cache_key] = {
            "path": str(cache_path),
            "size": len(out_bytes),
            "last_access_ts": time.time(),
        }
        self._evict_cache_if_needed()

        hdr = dict(base_hdr)
        hdr["Content-Type"] = content_type
        hdr["X-Media-Cache"] = "MISS"
        return MediaResponse(200, hdr, out_bytes)
