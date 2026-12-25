"""Content-hash tile deduplication matching `streetzim` (`TileAliaser`)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

VECTOR_MAX_ALIAS_BYTES = 128
RASTER_MAX_ALIAS_BYTES = 640


@dataclass
class TileAliaser:
    """Deduplicate small uniform/flat tiles via 88-bit BLAKE2b + byte-length key."""

    vector_max_bytes: int = VECTOR_MAX_ALIAS_BYTES
    raster_max_bytes: int = RASTER_MAX_ALIAS_BYTES
    _canonical_by_key: dict[tuple[bytes, int], str] = field(default_factory=dict)
    total_tiles: int = 0
    canonical_tiles: int = 0
    aliased_tiles: int = 0
    vector_aliased: int = 0
    raster_aliased: int = 0
    bytes_saved: int = 0

    @staticmethod
    def digest_key(data: bytes) -> tuple[bytes, int]:
        """Return `(blake2b_88bit_digest, len(data))`."""
        return (hashlib.blake2b(data, digest_size=11).digest(), len(data))

    def register(self, zim_path: str, data: bytes, *, kind: str) -> tuple[bool, str]:
        """Register a tile and return `(is_alias, canonical_zim_path)`.

        `kind` must be `"vector"` or `"raster"`. Only tiles with `len(data) <= threshold`
        are eligible for aliasing so large detailed terrain tiles bypass hash storage.
        """
        self.total_tiles += 1
        max_bytes = self.vector_max_bytes if kind == "vector" else self.raster_max_bytes
        if len(data) > max_bytes:
            self.canonical_tiles += 1
            return False, zim_path

        key = self.digest_key(data)
        canonical = self._canonical_by_key.get(key)
        if canonical is None:
            self._canonical_by_key[key] = zim_path
            self.canonical_tiles += 1
            return False, zim_path

        self.aliased_tiles += 1
        if kind == "vector":
            self.vector_aliased += 1
        else:
            self.raster_aliased += 1
        self.bytes_saved += len(data)
        return True, canonical

    def stats(self) -> dict[str, int]:
        return {
            "total_tiles": self.total_tiles,
            "canonical_tiles": self.canonical_tiles,
            "aliased_tiles": self.aliased_tiles,
            "vector_aliased": self.vector_aliased,
            "raster_aliased": self.raster_aliased,
            "bytes_saved": self.bytes_saved,
            "unique_small_patterns": len(self._canonical_by_key),
        }
