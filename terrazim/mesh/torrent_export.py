"""Pure-Python deterministic BitTorrent v1/v2 hybrid (BEP 3 + BEP 52 + BEP 19 + BEP 47) exporter.

Generates standards-compliant hybrid ``.torrent`` metainfo descriptors for
immutable ``.zim`` archives (single-file) or bundles such as ``.zim`` +
``.zim.idx`` (multi-file with BEP 47 padding alignment), with zero external
dependencies beyond the Python standard library.

Design highlights:
- Strict canonical bencoding (``bencode`` / ``bdecode``) with sorted byte keys.
- Single-pass streaming hashing computing v1 SHA-1 pieces and v2 SHA-256
  16 KiB Merkle trees (``pieces root`` + ``piece layers``) simultaneously.
- Deterministic output by default (omits wall-clock ``creation date`` unless
  explicitly provided) so identical inputs yield bit-for-bit identical
  ``.torrent`` descriptors and info hashes.
- BEP 19 HTTP/HTTPS WebSeeding (``url-list``) and hybrid Magnet URIs
  (``xt=urn:btih:...&xt=urn:btmh:1220...&ws=...``).
- Optional top-level ``nosignalmesh`` cross-reference metadata (kept outside
  ``info`` so standard v1/v2 info hashes remain 100% compatible with
  libtorrent, qBittorrent, Transmission, and aria2c).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
from typing import Any, BinaryIO, Iterable, Sequence
from urllib.parse import quote, urlparse

BLOCK_SIZE = 16_384  # Fixed BEP 52 Merkle leaf block size (16 KiB)
MIN_PIECE_LENGTH = BLOCK_SIZE
ZERO_HASH = b"\x00" * 32
DEFAULT_CREATED_BY = "NoSignalMesh Hybrid Torrent Exporter (terrazim)"
NOSIGNALMESH_META_SCHEMA = "nosignalmesh.hybrid-torrent.v1"

_MAX_BENCODE_DEPTH = 256
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_WEBSEED_SCHEMES = frozenset({"http", "https"})
_VALID_TRACKER_SCHEMES = frozenset({"http", "https", "udp", "ws", "wss"})


class BencodeError(ValueError):
    """Raised when bencoded input is malformed or violates canonical ordering."""


class TorrentExportError(ValueError):
    """Raised when torrent inputs or metadata violate BEP 3/19/47/52 rules."""


# ---------------------------------------------------------------------------
# Canonical Bencoding (BEP 3 / BEP 52)
# ---------------------------------------------------------------------------


def _encode_into(value: Any, out: list[bytes], depth: int) -> None:
    if depth > _MAX_BENCODE_DEPTH:
        raise BencodeError(f"Bencode nesting exceeds maximum depth {_MAX_BENCODE_DEPTH}")
    if isinstance(value, bool):
        raise TypeError("Booleans cannot be bencoded directly; use int (0 or 1)")
    if isinstance(value, int):
        out.append(b"i" + str(value).encode("ascii") + b"e")
        return
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        out.append(str(len(raw)).encode("ascii") + b":" + raw)
        return
    if isinstance(value, str):
        raw = value.encode("utf-8")
        out.append(str(len(raw)).encode("ascii") + b":" + raw)
        return
    if isinstance(value, (list, tuple)):
        out.append(b"l")
        for item in value:
            _encode_into(item, out, depth + 1)
        out.append(b"e")
        return
    if isinstance(value, dict):
        normalized: list[tuple[bytes, Any]] = []
        seen_keys: set[bytes] = set()
        for k, v in value.items():
            if isinstance(k, bytes):
                kb = k
            elif isinstance(k, str):
                kb = k.encode("utf-8")
            else:
                raise TypeError(f"Bencode dict keys must be bytes or str, got {type(k).__name__}")
            if kb in seen_keys:
                raise BencodeError(f"Duplicate bencode dict key after UTF-8 normalization: {kb!r}")
            seen_keys.add(kb)
            normalized.append((kb, v))
        normalized.sort(key=lambda item: item[0])
        out.append(b"d")
        for kb, v in normalized:
            out.append(str(len(kb)).encode("ascii") + b":" + kb)
            _encode_into(v, out, depth + 1)
        out.append(b"e")
        return
    raise TypeError(f"Unsupported type for bencode: {type(value).__name__}")


def bencode(value: Any) -> bytes:
    """Encode *value* into canonical BitTorrent bencode bytes with sorted dict keys."""
    out: list[bytes] = []
    _encode_into(value, out, 0)
    return b"".join(out)


def _decode_at(buf: bytes, idx: int, *, strict: bool, depth: int) -> tuple[Any, int]:
    if depth > _MAX_BENCODE_DEPTH:
        raise BencodeError(f"Bencode nesting exceeds maximum depth {_MAX_BENCODE_DEPTH}")
    n = len(buf)
    if idx >= n:
        raise BencodeError("Unexpected end of bencoded data")

    token = buf[idx : idx + 1]
    if token == b"i":
        end = buf.find(b"e", idx + 1)
        if end == -1:
            raise BencodeError("Unterminated bencoded integer")
        num_bytes = buf[idx + 1 : end]
        if not num_bytes:
            raise BencodeError("Empty bencoded integer")
        if num_bytes == b"-0":
            raise BencodeError("Negative zero is forbidden in canonical bencode")
        if num_bytes.startswith(b"-"):
            digits = num_bytes[1:]
            if not digits or not digits.isdigit():
                raise BencodeError(f"Invalid bencoded integer: {num_bytes!r}")
            if strict and digits.startswith(b"0"):
                raise BencodeError(f"Leading zero in bencoded integer: {num_bytes!r}")
        else:
            if not num_bytes.isdigit():
                raise BencodeError(f"Invalid bencoded integer: {num_bytes!r}")
            if strict and len(num_bytes) > 1 and num_bytes.startswith(b"0"):
                raise BencodeError(f"Leading zero in bencoded integer: {num_bytes!r}")
        return int(num_bytes.decode("ascii")), end + 1

    if token == b"l":
        items: list[Any] = []
        pos = idx + 1
        while pos < n and buf[pos : pos + 1] != b"e":
            item, pos = _decode_at(buf, pos, strict=strict, depth=depth + 1)
            items.append(item)
        if pos >= n:
            raise BencodeError("Unterminated bencoded list")
        return items, pos + 1

    if token == b"d":
        result: dict[bytes, Any] = {}
        pos = idx + 1
        prev_key: bytes | None = None
        while pos < n and buf[pos : pos + 1] != b"e":
            if not buf[pos : pos + 1].isdigit():
                raise BencodeError(f"Bencoded dict key must be a byte string at offset {pos}")
            key, pos = _decode_at(buf, pos, strict=strict, depth=depth + 1)
            if not isinstance(key, bytes):
                raise BencodeError("Bencoded dict key must be bytes")
            if prev_key is not None:
                if key == prev_key:
                    raise BencodeError(f"Duplicate bencoded dict key: {key!r}")
                if strict and key < prev_key:
                    raise BencodeError(
                        f"Bencoded dict keys not in canonical sorted order: {prev_key!r} > {key!r}"
                    )
            prev_key = key
            val, pos = _decode_at(buf, pos, strict=strict, depth=depth + 1)
            result[key] = val
        if pos >= n:
            raise BencodeError("Unterminated bencoded dict")
        return result, pos + 1

    if token.isdigit():
        colon = buf.find(b":", idx)
        if colon == -1:
            raise BencodeError("Missing ':' in bencoded byte string")
        len_bytes = buf[idx:colon]
        if not len_bytes.isdigit():
            raise BencodeError(f"Invalid byte string length: {len_bytes!r}")
        if strict and len(len_bytes) > 1 and len_bytes.startswith(b"0"):
            raise BencodeError(f"Leading zero in byte string length: {len_bytes!r}")
        length = int(len_bytes.decode("ascii"))
        start = colon + 1
        end = start + length
        if end > n:
            raise BencodeError(
                f"Truncated bencoded byte string: expected {length} bytes at offset {start}"
            )
        return buf[start:end], end

    raise BencodeError(f"Unexpected bencode token {token!r} at offset {idx}")


def bdecode(data: bytes | bytearray | memoryview, *, strict: bool = True) -> Any:
    """Decode canonical BitTorrent bencoded bytes into Python primitives.

    Byte strings are returned as ``bytes`` (never coerced to ``str``) because
    BitTorrent fields like ``pieces``, ``pieces root``, and ``piece layers``
    contain arbitrary binary SHA-1/SHA-256 digests.
    """
    buf = bytes(data)
    if not buf:
        raise BencodeError("Cannot decode empty bencode buffer")
    value, next_pos = _decode_at(buf, 0, strict=strict, depth=0)
    if next_pos != len(buf):
        raise BencodeError(f"Trailing bytes after bencoded value starting at offset {next_pos}")
    return value


# ---------------------------------------------------------------------------
# Piece Length & BEP 52 Merkle Tree Primitives
# ---------------------------------------------------------------------------


def is_power_of_two(value: int) -> bool:
    """Return True if *value* is a positive integer power of two."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0 and (value & (value - 1)) == 0


def next_power_of_two(value: int) -> int:
    """Return the smallest power of two >= *value* (for value >= 1)."""
    if value < 1:
        raise ValueError(f"value must be >= 1, got {value}")
    return 1 << (value - 1).bit_length()


def validate_piece_length(piece_length: int) -> int:
    """Validate that *piece_length* is a power of two >= 16 KiB per BEP 52."""
    if not is_power_of_two(piece_length) or piece_length < MIN_PIECE_LENGTH:
        raise TorrentExportError(
            f"piece_length must be a power of two >= {MIN_PIECE_LENGTH} (16 KiB), got {piece_length!r}"
        )
    return piece_length


def choose_piece_length(total_size_bytes: int) -> int:
    """Select a sensible power-of-two piece length in [256 KiB, 16 MiB] for *total_size_bytes*."""
    if total_size_bytes < 0:
        raise TorrentExportError(f"total_size_bytes must be >= 0, got {total_size_bytes}")
    kib = 1024
    mib = 1024 * 1024
    gib = 1024 * mib
    if total_size_bytes <= 256 * mib:
        return 256 * kib
    if total_size_bytes <= 1 * gib:
        return 512 * kib
    if total_size_bytes <= 2 * gib:
        return 1 * mib
    if total_size_bytes <= 4 * gib:
        return 2 * mib
    if total_size_bytes <= 16 * gib:
        return 4 * mib
    if total_size_bytes <= 32 * gib:
        return 8 * mib
    return 16 * mib


def merkle_pad_hash(height: int) -> bytes:
    """Compute the BEP 52 zero-subtree pad hash at *height* levels above 16 KiB leaves.

    ``height == 0`` is the raw 32-byte all-zero leaf pad ``b"\\x00" * 32``.
    Each higher level hashes ``sha256(prev + prev)``.
    """
    if height < 0:
        raise ValueError(f"height must be >= 0, got {height}")
    h = ZERO_HASH
    for _ in range(height):
        h = hashlib.sha256(h + h).digest()
    return h


def merkle_root_from_hashes(
    hashes: Sequence[bytes],
    *,
    pad_hash: bytes = ZERO_HASH,
    min_leaves: int = 1,
) -> bytes:
    """Reduce a non-empty sequence of 32-byte SHA-256 nodes into a BEP 52 binary Merkle root.

    Pads on the right with *pad_hash* up to ``next_power_of_two(max(len(hashes), min_leaves))``.
    """
    if not hashes:
        raise ValueError("Cannot compute Merkle root of an empty hash list")
    if len(pad_hash) != 32:
        raise ValueError(f"pad_hash must be 32 bytes, got {len(pad_hash)}")
    if min_leaves < 1:
        raise ValueError(f"min_leaves must be >= 1, got {min_leaves}")

    layer = list(hashes)
    for idx, digest in enumerate(layer):
        if not isinstance(digest, (bytes, bytearray)) or len(digest) != 32:
            raise ValueError(f"Hash at index {idx} must be 32 bytes")

    target_leaves = next_power_of_two(max(len(layer), min_leaves))
    if len(layer) < target_leaves:
        layer.extend([pad_hash] * (target_leaves - len(layer)))

    while len(layer) > 1:
        next_layer: list[bytes] = []
        for i in range(0, len(layer), 2):
            next_layer.append(hashlib.sha256(layer[i] + layer[i + 1]).digest())
        layer = next_layer
    return layer[0]


def merkle_root_from_piece_layer(piece_layer: bytes, piece_length: int) -> bytes:
    """Independently reconstruct a file's ``pieces root`` from its BEP 52 ``piece layers`` entry."""
    validate_piece_length(piece_length)
    if not piece_layer or len(piece_layer) % 32 != 0:
        raise TorrentExportError(
            f"piece_layer must be a non-empty multiple of 32 bytes, got {len(piece_layer)}"
        )
    piece_hashes = [piece_layer[i : i + 32] for i in range(0, len(piece_layer), 32)]
    blocks_per_piece = piece_length // BLOCK_SIZE
    height = blocks_per_piece.bit_length() - 1
    return merkle_root_from_hashes(piece_hashes, pad_hash=merkle_pad_hash(height))


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    """Read up to *size* bytes from *stream*, looping through short reads until *size* or EOF."""
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


@dataclass(frozen=True)
class FileMerkleResult:
    """BEP 52 SHA-256 Merkle tree result for a single file."""

    length: int
    leaf_count: int
    piece_count: int
    pieces_root: bytes | None
    piece_layer: bytes | None


def compute_file_merkle_tree(
    source: Path | str | bytes | bytearray | memoryview | BinaryIO,
    piece_length: int,
) -> FileMerkleResult:
    """Compute BEP 52 ``pieces root`` and optional ``piece layer`` for *source*."""
    validate_piece_length(piece_length)
    if isinstance(source, (Path, str)):
        with Path(source).open("rb") as fh:
            result, _ = _hash_stream_v1_and_v2(fh, piece_length, pad_v1_tail=False)
            return result
    if isinstance(source, (bytes, bytearray, memoryview)):
        import io

        result, _ = _hash_stream_v1_and_v2(io.BytesIO(bytes(source)), piece_length, pad_v1_tail=False)
        return result
    result, _ = _hash_stream_v1_and_v2(source, piece_length, pad_v1_tail=False)
    return result


def _hash_stream_v1_and_v2(
    stream: BinaryIO,
    piece_length: int,
    *,
    pad_v1_tail: bool,
) -> tuple[FileMerkleResult, bytes]:
    """Stream *stream* once, computing both BEP 52 Merkle data and BEP 3 SHA-1 pieces.

    When *pad_v1_tail* is True and the file length is non-zero and not a multiple
    of *piece_length*, trailing zero bytes are fed into the final v1 SHA-1 piece
    to match BEP 47 hybrid alignment padding (while v2 hashes only the real file
    bytes, per BEP 52).
    """
    validate_piece_length(piece_length)
    blocks_per_piece = piece_length // BLOCK_SIZE
    v1_pieces = bytearray()
    v2_piece_hashes: list[bytes] = []

    piece_sha1 = hashlib.sha1()
    piece_bytes_read = 0
    piece_block_hashes: list[bytes] = []
    total_bytes = 0
    leaf_count = 0

    while True:
        block = _read_exact(stream, BLOCK_SIZE)
        if not block:
            break
        total_bytes += len(block)
        leaf_count += 1
        piece_sha1.update(block)
        piece_bytes_read += len(block)
        piece_block_hashes.append(hashlib.sha256(block).digest())

        if piece_bytes_read == piece_length:
            v1_pieces.extend(piece_sha1.digest())
            v2_piece_hashes.append(
                merkle_root_from_hashes(
                    piece_block_hashes,
                    pad_hash=ZERO_HASH,
                    min_leaves=blocks_per_piece,
                )
            )
            piece_sha1 = hashlib.sha1()
            piece_bytes_read = 0
            piece_block_hashes = []

    if total_bytes == 0:
        return (
            FileMerkleResult(
                length=0,
                leaf_count=0,
                piece_count=0,
                pieces_root=None,
                piece_layer=None,
            ),
            b"",
        )

    if piece_bytes_read > 0:
        if pad_v1_tail:
            pad_remaining = piece_length - piece_bytes_read
            zero_chunk = b"\x00" * min(pad_remaining, 65_536)
            while pad_remaining > 0:
                step = min(pad_remaining, len(zero_chunk))
                piece_sha1.update(zero_chunk[:step])
                pad_remaining -= step
        v1_pieces.extend(piece_sha1.digest())

    if total_bytes <= piece_length:
        if v2_piece_hashes:
            # Exact piece_length file: already computed root over blocks_per_piece leaves.
            pieces_root = v2_piece_hashes[0]
        else:
            # Strictly smaller than piece_length: pad only to next_power_of_two(leaf_count).
            pieces_root = merkle_root_from_hashes(
                piece_block_hashes,
                pad_hash=ZERO_HASH,
                min_leaves=1,
            )
        return (
            FileMerkleResult(
                length=total_bytes,
                leaf_count=leaf_count,
                piece_count=1,
                pieces_root=pieces_root,
                piece_layer=None,
            ),
            bytes(v1_pieces),
        )

    # Multi-piece file (total_bytes > piece_length)
    if piece_bytes_read > 0:
        v2_piece_hashes.append(
            merkle_root_from_hashes(
                piece_block_hashes,
                pad_hash=ZERO_HASH,
                min_leaves=blocks_per_piece,
            )
        )
    piece_layer = b"".join(v2_piece_hashes)
    pieces_root = merkle_root_from_piece_layer(piece_layer, piece_length)
    return (
        FileMerkleResult(
            length=total_bytes,
            leaf_count=leaf_count,
            piece_count=len(v2_piece_hashes),
            pieces_root=pieces_root,
            piece_layer=piece_layer,
        ),
        bytes(v1_pieces),
    )


# ---------------------------------------------------------------------------
# URL & Path Validation Helpers
# ---------------------------------------------------------------------------


def _validate_url(url: str, *, allowed_schemes: frozenset[str], label: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        raise TorrentExportError(f"{label} URL must not be empty")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in allowed_schemes or not parsed.netloc:
        raise TorrentExportError(
            f"{label} URL {cleaned!r} must use one of {sorted(allowed_schemes)} with a valid host"
        )
    return cleaned


def _validate_path_component(component: str) -> bytes:
    if not component or component in (".", "..") or "/" in component or "\\" in component or "\x00" in component:
        raise TorrentExportError(f"Invalid torrent path component: {component!r}")
    return component.encode("utf-8")


def _validate_blake3_hex(value: str) -> str:
    cleaned = value.strip().lower()
    if not _HEX64_RE.match(cleaned):
        raise TorrentExportError(f"blake3_root must be 64 lowercase hex chars, got {value!r}")
    return cleaned


# ---------------------------------------------------------------------------
# Magnet URI Builder (BEP 9 + BEP 19 + BEP 52)
# ---------------------------------------------------------------------------


def build_hybrid_magnet_uri(
    *,
    info_hash_v1_hex: str,
    info_hash_v2_hex: str,
    display_name: str | None = None,
    exact_length: int | None = None,
    trackers: Sequence[str] = (),
    webseeds: Sequence[str] = (),
) -> str:
    """Build a canonical hybrid v1+v2 Magnet URI with BEP 19 WebSeeds.

    Format:
    ``magnet:?xt=urn:btih:<40-hex>&xt=urn:btmh:1220<64-hex>[&dn=...][&xl=...][&tr=...][&ws=...]``
    """
    v1 = info_hash_v1_hex.strip().lower()
    v2 = info_hash_v2_hex.strip().lower()
    if len(v1) != 40 or not all(c in "0123456789abcdef" for c in v1):
        raise TorrentExportError(f"Invalid v1 info_hash hex: {info_hash_v1_hex!r}")
    if len(v2) != 64 or not all(c in "0123456789abcdef" for c in v2):
        raise TorrentExportError(f"Invalid v2 info_hash hex: {info_hash_v2_hex!r}")

    params: list[str] = [
        f"xt=urn:btih:{v1}",
        f"xt=urn:btmh:1220{v2}",
    ]
    if display_name:
        params.append(f"dn={quote(display_name, safe='')}")
    if exact_length is not None and exact_length >= 0:
        params.append(f"xl={exact_length}")
    for tracker in trackers:
        cleaned = _validate_url(tracker, allowed_schemes=_VALID_TRACKER_SCHEMES, label="tracker")
        params.append(f"tr={quote(cleaned, safe='')}")
    for ws in webseeds:
        cleaned = _validate_url(ws, allowed_schemes=_VALID_WEBSEED_SCHEMES, label="webseed")
        params.append(f"ws={quote(cleaned, safe='')}")
    return "magnet:?" + "&".join(params)


# ---------------------------------------------------------------------------
# Descriptor Result Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileDescriptorInfo:
    """Metadata summary for a single file inside a generated hybrid torrent."""

    relative_path: str
    length: int
    pieces_root_hex: str | None
    piece_count: int
    has_piece_layer: bool
    blake3_root: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "path": self.relative_path,
            "length": self.length,
            "pieces_root": self.pieces_root_hex,
            "piece_count": self.piece_count,
            "has_piece_layer": self.has_piece_layer,
        }
        if self.blake3_root is not None:
            payload["blake3_root"] = self.blake3_root
        return payload


@dataclass(frozen=True)
class HybridTorrentDescriptor:
    """Complete result of generating a BEP 3 + BEP 52 hybrid ``.torrent`` descriptor."""

    name: str
    mode: str  # "single" or "multi"
    piece_length: int
    total_content_bytes: int
    v1_piece_count: int
    padding_files_count: int
    padding_bytes: int
    info_hash_v1: bytes
    info_hash_v2: bytes
    magnet_uri: str
    webseeds: tuple[str, ...]
    trackers: tuple[str, ...]
    files: tuple[FileDescriptorInfo, ...]
    torrent_bytes: bytes
    metainfo: dict[bytes, Any]
    blake3_root: str | None = None

    @property
    def info_hash_v1_hex(self) -> str:
        return self.info_hash_v1.hex()

    @property
    def info_hash_v2_hex(self) -> str:
        return self.info_hash_v2.hex()

    @property
    def info_hash_v2_truncated_hex(self) -> str:
        """20-byte truncated v2 info hash used by BEP 52 DHT/tracker announces."""
        return self.info_hash_v2[:20].hex()

    def write(self, destination: Path | str) -> Path:
        """Atomically write ``torrent_bytes`` to *destination*."""
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + f".tmp.{os.getpid()}")
        tmp.write_bytes(self.torrent_bytes)
        tmp.replace(dest)
        return dest

    def to_manifest_entry(
        self,
        *,
        torrent_file: str | None = None,
        source_path: str | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": self.name,
            "mode": self.mode,
            "total_size_bytes": self.total_content_bytes,
            "piece_length": self.piece_length,
            "v1_piece_count": self.v1_piece_count,
            "padding_files_count": self.padding_files_count,
            "padding_bytes": self.padding_bytes,
            "info_hash_v1": self.info_hash_v1_hex,
            "info_hash_v2": self.info_hash_v2_hex,
            "info_hash_v2_truncated": self.info_hash_v2_truncated_hex,
            "pieces_root": self.files[0].pieces_root_hex if self.mode == "single" and self.files else None,
            "url_list": list(self.webseeds),
            "trackers": list(self.trackers),
            "magnet_uri": self.magnet_uri,
            "files": [f.to_dict() for f in self.files],
        }
        if self.blake3_root is not None:
            entry["blake3_root"] = self.blake3_root
        if torrent_file is not None:
            entry["torrent_file"] = torrent_file
        if source_path is not None:
            entry["source_path"] = source_path
        return entry


# ---------------------------------------------------------------------------
# Hybrid Torrent Generation (Single-File & Multi-File)
# ---------------------------------------------------------------------------


def _maybe_compute_blake3(path: Path) -> str:
    """Lazily compute BLAKE3 root using pure-Python ``terrazim.mesh.blake3``."""
    try:
        from terrazim.mesh.blake3 import blake3_file
    except ModuleNotFoundError:
        import importlib.util
        import sys

        mod_name = "_terrazim_standalone_blake3"
        mod = sys.modules.get(mod_name)
        if mod is None:
            blake3_path = Path(__file__).with_name("blake3.py")
            spec = importlib.util.spec_from_file_location(mod_name, blake3_path)
            if spec is None or spec.loader is None:
                raise
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
        blake3_file = mod.blake3_file

    root_hex, _ = blake3_file(path)
    return root_hex


def _attach_common_top_level(
    metainfo: dict[bytes, Any],
    *,
    webseeds: Sequence[str],
    trackers: Sequence[str],
    comment: str | None,
    created_by: str | None,
    creation_date: int | None,
    nosignalmesh_meta: dict[bytes, Any] | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    clean_webseeds = tuple(
        _validate_url(ws, allowed_schemes=_VALID_WEBSEED_SCHEMES, label="webseed")
        for ws in webseeds
    )
    clean_trackers = tuple(
        _validate_url(tr, allowed_schemes=_VALID_TRACKER_SCHEMES, label="tracker")
        for tr in trackers
    )
    if clean_trackers:
        metainfo[b"announce"] = clean_trackers[0].encode("utf-8")
        if len(clean_trackers) > 1:
            metainfo[b"announce-list"] = [[tr.encode("utf-8")] for tr in clean_trackers]
    if clean_webseeds:
        metainfo[b"url-list"] = [ws.encode("utf-8") for ws in clean_webseeds]
    if comment is not None and comment != "":
        metainfo[b"comment"] = comment.encode("utf-8")
    if created_by is not None and created_by != "":
        metainfo[b"created by"] = created_by.encode("utf-8")
    if creation_date is not None:
        if isinstance(creation_date, bool) or not isinstance(creation_date, int) or creation_date < 0:
            raise TorrentExportError(f"creation_date must be a non-negative int, got {creation_date!r}")
        metainfo[b"creation date"] = creation_date
    if nosignalmesh_meta:
        metainfo[b"nosignalmesh"] = nosignalmesh_meta
    return clean_webseeds, clean_trackers


def create_single_file_hybrid_torrent(
    file_path: Path | str,
    *,
    name: str | None = None,
    piece_length: int | None = None,
    webseeds: Sequence[str] = (),
    trackers: Sequence[str] = (),
    comment: str | None = None,
    created_by: str | None = DEFAULT_CREATED_BY,
    creation_date: int | None = None,
    private: bool = False,
    blake3_root: str | None = None,
    include_blake3: bool = False,
    extra_nosignalmesh_meta: dict[str, Any] | None = None,
) -> HybridTorrentDescriptor:
    """Create a deterministic BEP 3 + BEP 52 hybrid ``.torrent`` for a single file.

    No padding files are needed in single-file hybrid mode.
    """
    path = Path(file_path)
    if not path.is_file():
        raise TorrentExportError(f"Input path is not a regular file: {path}")

    file_size = path.stat().st_size
    resolved_piece_length = (
        validate_piece_length(piece_length)
        if piece_length is not None
        else choose_piece_length(file_size)
    )
    torrent_name = name if name is not None else path.name
    name_bytes = _validate_path_component(torrent_name)

    with path.open("rb") as fh:
        merkle, v1_pieces = _hash_stream_v1_and_v2(fh, resolved_piece_length, pad_v1_tail=False)

    file_entry: dict[bytes, Any] = {b"length": merkle.length}
    if merkle.pieces_root is not None:
        file_entry[b"pieces root"] = merkle.pieces_root

    info: dict[bytes, Any] = {
        b"file tree": {
            name_bytes: {
                b"": file_entry,
            }
        },
        b"length": merkle.length,
        b"meta version": 2,
        b"name": name_bytes,
        b"piece length": resolved_piece_length,
        b"pieces": v1_pieces,
    }
    if private:
        info[b"private"] = 1

    piece_layers: dict[bytes, bytes] = {}
    if merkle.piece_layer is not None and merkle.pieces_root is not None:
        piece_layers[merkle.pieces_root] = merkle.piece_layer

    resolved_blake3: str | None = None
    if blake3_root is not None:
        resolved_blake3 = _validate_blake3_hex(blake3_root)
    elif include_blake3:
        resolved_blake3 = _maybe_compute_blake3(path)

    nsm_meta: dict[bytes, Any] | None = None
    if resolved_blake3 is not None or extra_nosignalmesh_meta:
        nsm_meta = {b"schema": NOSIGNALMESH_META_SCHEMA.encode("utf-8")}
        if resolved_blake3 is not None:
            nsm_meta[b"blake3_root"] = resolved_blake3.encode("ascii")
        if extra_nosignalmesh_meta:
            for k, v in extra_nosignalmesh_meta.items():
                nsm_meta[k.encode("utf-8")] = v

    metainfo: dict[bytes, Any] = {
        b"info": info,
        b"piece layers": piece_layers,
    }
    clean_webseeds, clean_trackers = _attach_common_top_level(
        metainfo,
        webseeds=webseeds,
        trackers=trackers,
        comment=comment,
        created_by=created_by,
        creation_date=creation_date,
        nosignalmesh_meta=nsm_meta,
    )

    info_bencoded = bencode(info)
    info_hash_v1 = hashlib.sha1(info_bencoded).digest()
    info_hash_v2 = hashlib.sha256(info_bencoded).digest()
    torrent_bytes = bencode(metainfo)

    magnet = build_hybrid_magnet_uri(
        info_hash_v1_hex=info_hash_v1.hex(),
        info_hash_v2_hex=info_hash_v2.hex(),
        display_name=torrent_name,
        exact_length=merkle.length,
        trackers=clean_trackers,
        webseeds=clean_webseeds,
    )

    file_desc = FileDescriptorInfo(
        relative_path=torrent_name,
        length=merkle.length,
        pieces_root_hex=merkle.pieces_root.hex() if merkle.pieces_root is not None else None,
        piece_count=merkle.piece_count,
        has_piece_layer=merkle.piece_layer is not None,
        blake3_root=resolved_blake3,
    )
    return HybridTorrentDescriptor(
        name=torrent_name,
        mode="single",
        piece_length=resolved_piece_length,
        total_content_bytes=merkle.length,
        v1_piece_count=len(v1_pieces) // 20,
        padding_files_count=0,
        padding_bytes=0,
        info_hash_v1=info_hash_v1,
        info_hash_v2=info_hash_v2,
        magnet_uri=magnet,
        webseeds=clean_webseeds,
        trackers=clean_trackers,
        files=(file_desc,),
        torrent_bytes=torrent_bytes,
        metainfo=metainfo,
        blake3_root=resolved_blake3,
    )


def _insert_file_tree_entry(
    tree: dict[bytes, Any],
    path_components: Sequence[bytes],
    entry: dict[bytes, Any],
) -> None:
    node = tree
    for part in path_components[:-1]:
        existing = node.get(part)
        if existing is None:
            existing = {}
            node[part] = existing
        elif b"" in existing:
            raise TorrentExportError(f"Path conflict between file and directory at {part!r}")
        node = existing
    leaf = path_components[-1]
    if leaf in node:
        raise TorrentExportError(f"Duplicate or conflicting path in file tree: {path_components!r}")
    node[leaf] = {b"": entry}


def _collect_multi_file_inputs(
    inputs: Path | str | Sequence[Path | str | tuple[str | Sequence[str], Path | str]],
    *,
    name: str | None,
) -> tuple[str, list[tuple[tuple[bytes, ...], str, Path]]]:
    """Normalize a directory or explicit file list into sorted ``(path_bytes_tuple, rel_str, Path)`` items."""
    items: list[tuple[tuple[bytes, ...], str, Path]] = []

    if isinstance(inputs, (Path, str)):
        root_dir = Path(inputs)
        if not root_dir.is_dir():
            raise TorrentExportError(f"Multi-file root must be a directory: {root_dir}")
        bundle_name = name if name is not None else root_dir.name
        for dirpath, dirnames, filenames in os.walk(root_dir):
            dirnames.sort()
            filenames.sort()
            for fname in filenames:
                fpath = Path(dirpath) / fname
                if not fpath.is_file():
                    continue
                rel = fpath.relative_to(root_dir)
                parts = tuple(_validate_path_component(p) for p in rel.parts)
                items.append((parts, rel.as_posix(), fpath))
    else:
        raw_list = list(inputs)
        if not raw_list:
            raise TorrentExportError("Multi-file torrent requires at least one file")
        bundle_name = name if name is not None else "bundle"
        for entry in raw_list:
            if isinstance(entry, tuple):
                rel_spec, fpath_raw = entry
                fpath = Path(fpath_raw)
                if not fpath.is_file():
                    raise TorrentExportError(f"Input path is not a regular file: {fpath}")
                if isinstance(rel_spec, str):
                    raw_parts = [p for p in rel_spec.split("/") if p]
                else:
                    raw_parts = list(rel_spec)
                if not raw_parts:
                    raise TorrentExportError(f"Relative path cannot be empty for {fpath}")
                parts = tuple(_validate_path_component(p) for p in raw_parts)
                items.append((parts, "/".join(raw_parts), fpath))
            else:
                fpath = Path(entry)
                if not fpath.is_file():
                    raise TorrentExportError(f"Input path is not a regular file: {fpath}")
                parts = (_validate_path_component(fpath.name),)
                items.append((parts, fpath.name, fpath))

    if not items:
        raise TorrentExportError("Multi-file torrent contains no regular files")

    _validate_path_component(bundle_name)
    items.sort(key=lambda x: x[0])

    seen_paths: set[tuple[bytes, ...]] = set()
    for parts, rel_str, _ in items:
        if parts in seen_paths:
            raise TorrentExportError(f"Duplicate relative path in multi-file torrent: {rel_str}")
        seen_paths.add(parts)

    return bundle_name, items


def create_multi_file_hybrid_torrent(
    inputs: Path | str | Sequence[Path | str | tuple[str | Sequence[str], Path | str]],
    *,
    name: str | None = None,
    piece_length: int | None = None,
    webseeds: Sequence[str] = (),
    trackers: Sequence[str] = (),
    comment: str | None = None,
    created_by: str | None = DEFAULT_CREATED_BY,
    creation_date: int | None = None,
    private: bool = False,
    include_blake3: bool = False,
    blake3_roots: dict[str, str] | None = None,
    extra_nosignalmesh_meta: dict[str, Any] | None = None,
) -> HybridTorrentDescriptor:
    """Create a deterministic BEP 3 + BEP 52 + BEP 47 hybrid ``.torrent`` for multiple files.

    Inserts BEP 47 virtual padding files (``attr: "p"``, path ``[".pad", "<len>"]``)
    in the v1 ``files`` list after every non-aligned file followed by another
    non-empty file so that every file starts on a piece boundary (required by BEP 52).
    Padding files are omitted from v2's ``file tree``.
    """
    bundle_name, items = _collect_multi_file_inputs(inputs, name=name)
    name_bytes = _validate_path_component(bundle_name)

    sizes = [fpath.stat().st_size for _, _, fpath in items]
    total_content_bytes = sum(sizes)
    resolved_piece_length = (
        validate_piece_length(piece_length)
        if piece_length is not None
        else choose_piece_length(total_content_bytes)
    )

    # Identify index of the last non-empty file (no trailing BEP 47 padding needed after it).
    last_non_empty_idx = -1
    for idx, sz in enumerate(sizes):
        if sz > 0:
            last_non_empty_idx = idx

    v1_files: list[dict[bytes, Any]] = []
    v1_pieces = bytearray()
    file_tree: dict[bytes, Any] = {}
    piece_layers: dict[bytes, bytes] = {}
    file_descriptors: list[FileDescriptorInfo] = []
    nsm_files_blake3: dict[bytes, bytes] = {}
    padding_files_count = 0
    padding_bytes = 0

    for idx, ((parts, rel_str, fpath), sz) in enumerate(zip(items, sizes)):
        needs_pad = sz > 0 and idx < last_non_empty_idx and (sz % resolved_piece_length) != 0
        with fpath.open("rb") as fh:
            merkle, file_v1_pieces = _hash_stream_v1_and_v2(
                fh,
                resolved_piece_length,
                pad_v1_tail=needs_pad,
            )

        v1_files.append({
            b"length": merkle.length,
            b"path": list(parts),
        })
        v1_pieces.extend(file_v1_pieces)

        if needs_pad:
            pad_len = resolved_piece_length - (merkle.length % resolved_piece_length)
            v1_files.append({
                b"attr": b"p",
                b"length": pad_len,
                b"path": [b".pad", str(pad_len).encode("ascii")],
            })
            padding_files_count += 1
            padding_bytes += pad_len

        tree_entry: dict[bytes, Any] = {b"length": merkle.length}
        if merkle.pieces_root is not None:
            tree_entry[b"pieces root"] = merkle.pieces_root
        _insert_file_tree_entry(file_tree, parts, tree_entry)

        if merkle.piece_layer is not None and merkle.pieces_root is not None:
            piece_layers[merkle.pieces_root] = merkle.piece_layer

        file_b3: str | None = None
        if blake3_roots and rel_str in blake3_roots:
            file_b3 = _validate_blake3_hex(blake3_roots[rel_str])
        elif include_blake3:
            file_b3 = _maybe_compute_blake3(fpath)
        if file_b3 is not None:
            nsm_files_blake3[rel_str.encode("utf-8")] = file_b3.encode("ascii")

        file_descriptors.append(
            FileDescriptorInfo(
                relative_path=rel_str,
                length=merkle.length,
                pieces_root_hex=merkle.pieces_root.hex() if merkle.pieces_root is not None else None,
                piece_count=merkle.piece_count,
                has_piece_layer=merkle.piece_layer is not None,
                blake3_root=file_b3,
            )
        )

    info: dict[bytes, Any] = {
        b"file tree": file_tree,
        b"files": v1_files,
        b"meta version": 2,
        b"name": name_bytes,
        b"piece length": resolved_piece_length,
        b"pieces": bytes(v1_pieces),
    }
    if private:
        info[b"private"] = 1

    nsm_meta: dict[bytes, Any] | None = None
    if nsm_files_blake3 or extra_nosignalmesh_meta:
        nsm_meta = {b"schema": NOSIGNALMESH_META_SCHEMA.encode("utf-8")}
        if nsm_files_blake3:
            nsm_meta[b"files_blake3"] = nsm_files_blake3
        if extra_nosignalmesh_meta:
            for k, v in extra_nosignalmesh_meta.items():
                nsm_meta[k.encode("utf-8")] = v

    metainfo: dict[bytes, Any] = {
        b"info": info,
        b"piece layers": piece_layers,
    }
    clean_webseeds, clean_trackers = _attach_common_top_level(
        metainfo,
        webseeds=webseeds,
        trackers=trackers,
        comment=comment,
        created_by=created_by,
        creation_date=creation_date,
        nosignalmesh_meta=nsm_meta,
    )

    info_bencoded = bencode(info)
    info_hash_v1 = hashlib.sha1(info_bencoded).digest()
    info_hash_v2 = hashlib.sha256(info_bencoded).digest()
    torrent_bytes = bencode(metainfo)

    magnet = build_hybrid_magnet_uri(
        info_hash_v1_hex=info_hash_v1.hex(),
        info_hash_v2_hex=info_hash_v2.hex(),
        display_name=bundle_name,
        exact_length=total_content_bytes,
        trackers=clean_trackers,
        webseeds=clean_webseeds,
    )

    return HybridTorrentDescriptor(
        name=bundle_name,
        mode="multi",
        piece_length=resolved_piece_length,
        total_content_bytes=total_content_bytes,
        v1_piece_count=len(v1_pieces) // 20,
        padding_files_count=padding_files_count,
        padding_bytes=padding_bytes,
        info_hash_v1=info_hash_v1,
        info_hash_v2=info_hash_v2,
        magnet_uri=magnet,
        webseeds=clean_webseeds,
        trackers=clean_trackers,
        files=tuple(file_descriptors),
        torrent_bytes=torrent_bytes,
        metainfo=metainfo,
    )


# ---------------------------------------------------------------------------
# Full Cryptographic Verification Engine (v1 SHA-1 + v2 Merkle + Piece Layers)
# ---------------------------------------------------------------------------


@dataclass
class VerificationResult:
    """Result of cryptographically verifying a hybrid ``.torrent`` against disk content."""

    valid: bool
    mode: str
    info_hash_v1: str
    info_hash_v2: str
    piece_length: int
    total_content_bytes: int
    v1_pieces_checked: int
    v1_pieces_failed: list[int] = field(default_factory=list)
    v2_files_checked: int = 0
    v2_files_failed: list[str] = field(default_factory=list)
    piece_layers_checked: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "mode": self.mode,
            "info_hash_v1": self.info_hash_v1,
            "info_hash_v2": self.info_hash_v2,
            "piece_length": self.piece_length,
            "total_content_bytes": self.total_content_bytes,
            "v1_pieces_checked": self.v1_pieces_checked,
            "v1_pieces_failed": self.v1_pieces_failed,
            "v2_files_checked": self.v2_files_checked,
            "v2_files_failed": self.v2_files_failed,
            "piece_layers_checked": self.piece_layers_checked,
            "errors": self.errors,
        }


def _flatten_file_tree(
    node: dict[bytes, Any],
    prefix: tuple[bytes, ...] = (),
) -> list[tuple[tuple[bytes, ...], dict[bytes, Any]]]:
    """Flatten a BEP 52 ``file tree`` dict into sorted ``(path_components, file_meta)`` entries."""
    out: list[tuple[tuple[bytes, ...], dict[bytes, Any]]] = []
    for key in sorted(node.keys()):
        val = node[key]
        if not isinstance(val, dict):
            raise TorrentExportError(f"Invalid file tree entry at {prefix + (key,)!r}")
        if key == b"":
            if not prefix:
                raise TorrentExportError("File tree root cannot directly be a file entry")
            out.append((prefix, val))
        else:
            key_str = key.decode("utf-8")
            _validate_path_component(key_str)
            out.extend(_flatten_file_tree(val, prefix + (key,)))
    return out


def _resolve_single_target_file(target_path: Path, expected_name: str) -> Path:
    if target_path.is_file():
        return target_path
    if target_path.is_dir():
        candidate = target_path / expected_name
        if candidate.is_file():
            return candidate
    return target_path


def _resolve_multi_target_root(target_path: Path, torrent_name: str) -> Path:
    if target_path.is_dir():
        nested = target_path / torrent_name
        if nested.is_dir():
            return nested
        return target_path
    return target_path


def verify_hybrid_torrent(
    torrent_source: Path | str | bytes,
    target_path: Path | str,
    *,
    verify_blake3: bool = False,
) -> VerificationResult:
    """Verify every v1 SHA-1 piece, v2 SHA-256 Merkle root, and ``piece layers`` entry against disk."""
    raw = Path(torrent_source).read_bytes() if isinstance(torrent_source, (Path, str)) else bytes(torrent_source)
    errors: list[str] = []

    try:
        meta = bdecode(raw, strict=True)
    except BencodeError as exc:
        return VerificationResult(
            valid=False,
            mode="unknown",
            info_hash_v1="",
            info_hash_v2="",
            piece_length=0,
            total_content_bytes=0,
            v1_pieces_checked=0,
            errors=[f"Invalid bencode: {exc}"],
        )

    if not isinstance(meta, dict) or not isinstance(meta.get(b"info"), dict):
        return VerificationResult(
            valid=False,
            mode="unknown",
            info_hash_v1="",
            info_hash_v2="",
            piece_length=0,
            total_content_bytes=0,
            v1_pieces_checked=0,
            errors=["Missing or invalid 'info' dictionary"],
        )

    info: dict[bytes, Any] = meta[b"info"]
    info_bencoded = bencode(info)
    info_hash_v1 = hashlib.sha1(info_bencoded).hexdigest()
    info_hash_v2 = hashlib.sha256(info_bencoded).hexdigest()

    if info.get(b"meta version") != 2:
        errors.append(f"Expected meta version == 2, got {info.get(b'meta version')!r}")

    piece_length = info.get(b"piece length")
    if not isinstance(piece_length, int) or not is_power_of_two(piece_length) or piece_length < MIN_PIECE_LENGTH:
        errors.append(f"Invalid piece length: {piece_length!r}")
        return VerificationResult(
            valid=False,
            mode="unknown",
            info_hash_v1=info_hash_v1,
            info_hash_v2=info_hash_v2,
            piece_length=piece_length if isinstance(piece_length, int) else 0,
            total_content_bytes=0,
            v1_pieces_checked=0,
            errors=errors,
        )

    piece_layers = meta.get(b"piece layers")
    if not isinstance(piece_layers, dict):
        errors.append("Missing or invalid top-level 'piece layers' dictionary")
        piece_layers = {}

    v1_pieces_blob = info.get(b"pieces")
    if not isinstance(v1_pieces_blob, bytes) or len(v1_pieces_blob) % 20 != 0:
        errors.append("Missing or invalid v1 'pieces' byte string")
        v1_pieces_blob = b""

    file_tree = info.get(b"file tree")
    if not isinstance(file_tree, dict) or not file_tree:
        errors.append("Missing or invalid v2 'file tree' dictionary")
        return VerificationResult(
            valid=False,
            mode="unknown",
            info_hash_v1=info_hash_v1,
            info_hash_v2=info_hash_v2,
            piece_length=piece_length,
            total_content_bytes=0,
            v1_pieces_checked=0,
            errors=errors,
        )

    is_multi = b"files" in info
    mode = "multi" if is_multi else "single"
    name_raw = info.get(b"name")
    if not isinstance(name_raw, bytes) or not name_raw:
        errors.append("Missing or invalid 'name'")
        torrent_name = ""
    else:
        torrent_name = name_raw.decode("utf-8")

    try:
        tree_entries = _flatten_file_tree(file_tree)
    except TorrentExportError as exc:
        errors.append(str(exc))
        return VerificationResult(
            valid=False,
            mode=mode,
            info_hash_v1=info_hash_v1,
            info_hash_v2=info_hash_v2,
            piece_length=piece_length,
            total_content_bytes=0,
            v1_pieces_checked=0,
            errors=errors,
        )

    target = Path(target_path)
    v2_files_checked = 0
    v2_files_failed: list[str] = []
    piece_layers_checked = 0
    total_content_bytes = 0
    expected_layer_roots: set[bytes] = set()

    # Build map of relative path tuple -> disk Path and validate v2 Merkle trees + piece layers
    disk_paths: dict[tuple[bytes, ...], Path] = {}
    if not is_multi:
        if len(tree_entries) != 1 or tree_entries[0][0] != (name_raw,):
            errors.append("Single-file 'file tree' must contain exactly one entry matching 'name'")
        resolved_file = _resolve_single_target_file(target, torrent_name)
        for path_parts, fmeta in tree_entries:
            disk_paths[path_parts] = resolved_file
    else:
        root_dir = _resolve_multi_target_root(target, torrent_name)
        for path_parts, _ in tree_entries:
            rel_parts = [p.decode("utf-8") for p in path_parts]
            disk_paths[path_parts] = root_dir.joinpath(*rel_parts)

    for path_parts, fmeta in tree_entries:
        rel_display = "/".join(p.decode("utf-8") for p in path_parts)
        expected_len = fmeta.get(b"length")
        expected_root = fmeta.get(b"pieces root")
        if not isinstance(expected_len, int) or expected_len < 0:
            errors.append(f"Invalid length in file tree for {rel_display}")
            v2_files_failed.append(rel_display)
            continue
        total_content_bytes += expected_len
        fpath = disk_paths[path_parts]
        if not fpath.is_file():
            errors.append(f"Missing target file on disk: {fpath}")
            v2_files_failed.append(rel_display)
            continue

        actual_size = fpath.stat().st_size
        if actual_size != expected_len:
            errors.append(
                f"File size mismatch for {rel_display}: expected {expected_len}, found {actual_size}"
            )
            v2_files_failed.append(rel_display)
            continue

        merkle = compute_file_merkle_tree(fpath, piece_length)
        v2_files_checked += 1
        file_ok = True

        if expected_len == 0:
            if expected_root is not None:
                errors.append(f"Empty file {rel_display} must not define 'pieces root'")
                file_ok = False
        else:
            if not isinstance(expected_root, bytes) or len(expected_root) != 32:
                errors.append(f"Missing or invalid 32-byte 'pieces root' for {rel_display}")
                file_ok = False
            elif merkle.pieces_root != expected_root:
                errors.append(
                    f"v2 Merkle root mismatch for {rel_display}: "
                    f"expected {expected_root.hex()}, computed {merkle.pieces_root.hex() if merkle.pieces_root else None}"
                )
                file_ok = False

            if expected_len > piece_length:
                if isinstance(expected_root, bytes):
                    expected_layer_roots.add(expected_root)
                    layer_bytes = piece_layers.get(expected_root)
                    if not isinstance(layer_bytes, bytes):
                        errors.append(f"Missing 'piece layers' entry for {rel_display}")
                        file_ok = False
                    else:
                        piece_layers_checked += 1
                        if layer_bytes != merkle.piece_layer:
                            errors.append(f"'piece layers' hash mismatch for {rel_display}")
                            file_ok = False
                        else:
                            try:
                                derived_root = merkle_root_from_piece_layer(layer_bytes, piece_length)
                                if derived_root != expected_root:
                                    errors.append(
                                        f"'piece layers' Merkle root does not match 'pieces root' for {rel_display}"
                                    )
                                    file_ok = False
                            except TorrentExportError as exc:
                                errors.append(f"Invalid piece layer for {rel_display}: {exc}")
                                file_ok = False
            else:
                if isinstance(expected_root, bytes) and expected_root in piece_layers:
                    errors.append(
                        f"File {rel_display} <= piece_length must not have an entry in 'piece layers'"
                    )
                    file_ok = False

        if not file_ok:
            v2_files_failed.append(rel_display)

    # Check for unexpected/orphan piece layers entries
    for root_key in piece_layers:
        if root_key not in expected_layer_roots:
            errors.append(f"Unexpected orphan key in 'piece layers': {root_key.hex() if isinstance(root_key, bytes) else root_key!r}")

    # Verify v1 SHA-1 pieces across the exact v1 byte layout (including BEP 47 padding)
    v1_pieces_checked = 0
    v1_pieces_failed: list[int] = []
    expected_v1_count = len(v1_pieces_blob) // 20

    v1_stream_entries: list[tuple[str, int, Path | None]] = []  # ("file"|"pad", length, path)
    if not is_multi:
        v1_len = info.get(b"length")
        if v1_len != total_content_bytes:
            errors.append(f"v1 length {v1_len!r} != v2 length {total_content_bytes}")
        if tree_entries:
            v1_stream_entries.append(("file", total_content_bytes, disk_paths[tree_entries[0][0]]))
    else:
        v1_files_list = info.get(b"files")
        if not isinstance(v1_files_list, list):
            errors.append("Missing or invalid v1 'files' list in multi-file torrent")
            v1_files_list = []
        v1_real_paths: list[tuple[tuple[bytes, ...], int]] = []
        running_offset = 0
        for fitem in v1_files_list:
            if not isinstance(fitem, dict):
                errors.append("Invalid entry in v1 'files' list")
                continue
            flen = fitem.get(b"length")
            fpath_parts = fitem.get(b"path")
            attr = fitem.get(b"attr", b"")
            if not isinstance(flen, int) or flen < 0 or not isinstance(fpath_parts, list):
                errors.append(f"Malformed v1 file entry: {fitem!r}")
                continue
            is_pad = isinstance(attr, bytes) and b"p" in attr
            if is_pad:
                v1_stream_entries.append(("pad", flen, None))
                running_offset += flen
            else:
                parts_tuple = tuple(fpath_parts)
                if flen > 0 and (running_offset % piece_length) != 0:
                    errors.append(
                        f"v1 file {parts_tuple!r} starts at non-piece-aligned offset {running_offset}"
                    )
                v1_real_paths.append((parts_tuple, flen))
                v1_stream_entries.append(("file", flen, disk_paths.get(parts_tuple)))
                running_offset += flen

        v2_real_paths = [(parts, int(fmeta.get(b"length", -1))) for parts, fmeta in tree_entries]
        if sorted(v1_real_paths) != sorted(v2_real_paths):
            errors.append("v1 non-padding 'files' entries do not match v2 'file tree'")

    # Stream v1 pieces
    v1_hasher = hashlib.sha1()
    in_piece = 0
    piece_idx = 0
    stream_ok = True

    def _feed_v1(chunk: bytes) -> None:
        nonlocal v1_hasher, in_piece, piece_idx, v1_pieces_checked
        mv = memoryview(chunk)
        pos = 0
        total = len(mv)
        while pos < total:
            take = min(piece_length - in_piece, total - pos)
            v1_hasher.update(mv[pos : pos + take])
            in_piece += take
            pos += take
            if in_piece == piece_length:
                digest = v1_hasher.digest()
                v1_pieces_checked += 1
                if piece_idx >= expected_v1_count or digest != v1_pieces_blob[piece_idx * 20 : (piece_idx + 1) * 20]:
                    v1_pieces_failed.append(piece_idx)
                piece_idx += 1
                v1_hasher = hashlib.sha1()
                in_piece = 0

    for kind, length, fpath in v1_stream_entries:
        if length == 0:
            continue
        if kind == "pad":
            rem = length
            zeros = b"\x00" * min(rem, 65_536)
            while rem > 0:
                step = min(rem, len(zeros))
                _feed_v1(zeros[:step])
                rem -= step
        else:
            if fpath is None or not fpath.is_file():
                stream_ok = False
                break
            if fpath.stat().st_size != length:
                stream_ok = False
                break
            with fpath.open("rb") as fh:
                while True:
                    buf = fh.read(65_536)
                    if not buf:
                        break
                    _feed_v1(buf)

    if stream_ok:
        if in_piece > 0:
            digest = v1_hasher.digest()
            v1_pieces_checked += 1
            if piece_idx >= expected_v1_count or digest != v1_pieces_blob[piece_idx * 20 : (piece_idx + 1) * 20]:
                v1_pieces_failed.append(piece_idx)
            piece_idx += 1

        if piece_idx != expected_v1_count:
            errors.append(
                f"v1 piece count mismatch: torrent defines {expected_v1_count}, disk yielded {piece_idx}"
            )
        if v1_pieces_failed:
            errors.append(f"v1 SHA-1 mismatch in {len(v1_pieces_failed)} piece(s): {v1_pieces_failed[:10]}")

    # Optional NoSignalMesh BLAKE3 cross-reference verification
    if verify_blake3 and isinstance(meta.get(b"nosignalmesh"), dict):
        nsm = meta[b"nosignalmesh"]
        if not is_multi and isinstance(nsm.get(b"blake3_root"), bytes) and tree_entries:
            expected_b3 = nsm[b"blake3_root"].decode("ascii").strip().lower()
            fpath = disk_paths[tree_entries[0][0]]
            if fpath.is_file():
                computed_b3 = _maybe_compute_blake3(fpath)
                if computed_b3 != expected_b3:
                    errors.append(
                        f"NoSignalMesh BLAKE3 mismatch: expected {expected_b3}, computed {computed_b3}"
                    )
        elif is_multi and isinstance(nsm.get(b"files_blake3"), dict):
            for rel_key, expected_b3_raw in nsm[b"files_blake3"].items():
                if not isinstance(rel_key, bytes) or not isinstance(expected_b3_raw, bytes):
                    continue
                parts = tuple(p.encode("utf-8") for p in rel_key.decode("utf-8").split("/"))
                fpath = disk_paths.get(parts)
                if fpath is not None and fpath.is_file():
                    expected_b3 = expected_b3_raw.decode("ascii").strip().lower()
                    computed_b3 = _maybe_compute_blake3(fpath)
                    if computed_b3 != expected_b3:
                        errors.append(
                            f"NoSignalMesh BLAKE3 mismatch for {rel_key.decode('utf-8')}: "
                            f"expected {expected_b3}, computed {computed_b3}"
                        )

    valid = not errors and not v1_pieces_failed and not v2_files_failed
    return VerificationResult(
        valid=valid,
        mode=mode,
        info_hash_v1=info_hash_v1,
        info_hash_v2=info_hash_v2,
        piece_length=piece_length,
        total_content_bytes=total_content_bytes,
        v1_pieces_checked=v1_pieces_checked,
        v1_pieces_failed=v1_pieces_failed,
        v2_files_checked=v2_files_checked,
        v2_files_failed=v2_files_failed,
        piece_layers_checked=piece_layers_checked,
        errors=errors,
    )


__all__ = [
    "BLOCK_SIZE",
    "BencodeError",
    "DEFAULT_CREATED_BY",
    "FileDescriptorInfo",
    "FileMerkleResult",
    "HybridTorrentDescriptor",
    "MIN_PIECE_LENGTH",
    "NOSIGNALMESH_META_SCHEMA",
    "TorrentExportError",
    "VerificationResult",
    "ZERO_HASH",
    "bdecode",
    "bencode",
    "build_hybrid_magnet_uri",
    "choose_piece_length",
    "compute_file_merkle_tree",
    "create_multi_file_hybrid_torrent",
    "create_single_file_hybrid_torrent",
    "is_power_of_two",
    "merkle_pad_hash",
    "merkle_root_from_hashes",
    "merkle_root_from_piece_layer",
    "next_power_of_two",
    "validate_piece_length",
    "verify_hybrid_torrent",
]
