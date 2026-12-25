"""Spec-exact 32-byte BLAKE3 implementation and 1 KiB chunk verification helpers.

Implements the official BLAKE3 cryptographic hash specification in pure Python
with an optional native fast-path when the ``blake3`` C/Rust extension is
installed. Exposed helpers support streaming archive hashing, 1 KiB chunk count
and Merkle root verification, and chunked byte-range validation.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import struct
from typing import Any

try:
    import blake3 as _native_blake3  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional fast-path
    _native_blake3 = None

OUT_LEN = 32
KEY_LEN = 32
BLOCK_LEN = 64
CHUNK_LEN = 1024
CHUNK_SIZE_BYTES = CHUNK_LEN

_CHUNK_START = 1 << 0
_CHUNK_END = 1 << 1
_PARENT = 1 << 2
_ROOT = 1 << 3

_IV: tuple[int, ...] = (
    0x6A09E667,
    0xBB67AE85,
    0x3C6EF372,
    0xA54FF53A,
    0x510E527F,
    0x9B05688C,
    0x1F83D9AB,
    0x5BE0CD19,
)

_MSG_PERMUTATION: tuple[int, ...] = (
    2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8,
)


def _rotr32(value: int, shift: int) -> int:
    return ((value >> shift) | (value << (32 - shift))) & 0xFFFFFFFF


def _g(
    state: list[int],
    a: int,
    b: int,
    c: int,
    d: int,
    mx: int,
    my: int,
) -> None:
    sa = (state[a] + state[b] + mx) & 0xFFFFFFFF
    sd = _rotr32(state[d] ^ sa, 16)
    sc = (state[c] + sd) & 0xFFFFFFFF
    sb = _rotr32(state[b] ^ sc, 12)
    sa = (sa + sb + my) & 0xFFFFFFFF
    sd = _rotr32(sd ^ sa, 8)
    sc = (sc + sd) & 0xFFFFFFFF
    sb = _rotr32(sb ^ sc, 7)
    state[a] = sa
    state[b] = sb
    state[c] = sc
    state[d] = sd


def _compress(
    chaining_value: list[int] | tuple[int, ...],
    block_words: list[int] | tuple[int, ...],
    counter: int,
    block_len: int,
    flags: int,
) -> list[int]:
    state = [
        chaining_value[0],
        chaining_value[1],
        chaining_value[2],
        chaining_value[3],
        chaining_value[4],
        chaining_value[5],
        chaining_value[6],
        chaining_value[7],
        _IV[0],
        _IV[1],
        _IV[2],
        _IV[3],
        counter & 0xFFFFFFFF,
        (counter >> 32) & 0xFFFFFFFF,
        block_len & 0xFFFFFFFF,
        flags & 0xFFFFFFFF,
    ]
    m = list(block_words)

    for round_idx in range(7):
        _g(state, 0, 4, 8, 12, m[0], m[1])
        _g(state, 1, 5, 9, 13, m[2], m[3])
        _g(state, 2, 6, 10, 14, m[4], m[5])
        _g(state, 3, 7, 11, 15, m[6], m[7])
        _g(state, 0, 5, 10, 15, m[8], m[9])
        _g(state, 1, 6, 11, 12, m[10], m[11])
        _g(state, 2, 7, 8, 13, m[12], m[13])
        _g(state, 3, 4, 9, 14, m[14], m[15])
        if round_idx < 6:
            m = [m[p] for p in _MSG_PERMUTATION]

    for i in range(8):
        state[i] ^= state[i + 8]
        state[i + 8] ^= chaining_value[i]
    return state


def _words_from_le_bytes(data: bytes | bytearray | memoryview) -> tuple[int, ...]:
    if len(data) < BLOCK_LEN:
        padded = bytes(data) + b"\x00" * (BLOCK_LEN - len(data))
        return struct.unpack("<16I", padded)
    return struct.unpack("<16I", data[:BLOCK_LEN])


class _Output:
    __slots__ = ("input_cv", "block_words", "counter", "block_len", "flags")

    def __init__(
        self,
        input_cv: list[int] | tuple[int, ...],
        block_words: tuple[int, ...] | list[int],
        counter: int,
        block_len: int,
        flags: int,
    ) -> None:
        self.input_cv = input_cv
        self.block_words = block_words
        self.counter = counter
        self.block_len = block_len
        self.flags = flags

    def chaining_value(self) -> list[int]:
        return _compress(
            self.input_cv,
            self.block_words,
            self.counter,
            self.block_len,
            self.flags,
        )[:8]

    def root_digest(self) -> bytes:
        words = _compress(
            self.input_cv,
            self.block_words,
            self.counter,
            self.block_len,
            self.flags | _ROOT,
        )[:8]
        return struct.pack("<8I", *words)


class _ChunkState:
    __slots__ = (
        "chaining_value",
        "chunk_counter",
        "block",
        "block_len",
        "blocks_compressed",
        "flags",
    )

    def __init__(
        self,
        key_words: tuple[int, ...] | list[int],
        chunk_counter: int,
        flags: int = 0,
    ) -> None:
        self.chaining_value: list[int] = list(key_words)
        self.chunk_counter = chunk_counter
        self.block = bytearray(BLOCK_LEN)
        self.block_len = 0
        self.blocks_compressed = 0
        self.flags = flags

    def length(self) -> int:
        return BLOCK_LEN * self.blocks_compressed + self.block_len

    def _start_flag(self) -> int:
        return _CHUNK_START if self.blocks_compressed == 0 else 0

    def update(self, data: memoryview) -> int:
        pos = 0
        n = len(data)
        while pos < n:
            if self.block_len == BLOCK_LEN:
                block_words = _words_from_le_bytes(self.block)
                self.chaining_value = _compress(
                    self.chaining_value,
                    block_words,
                    self.chunk_counter,
                    BLOCK_LEN,
                    self.flags | self._start_flag(),
                )[:8]
                self.blocks_compressed += 1
                self.block[:] = b"\x00" * BLOCK_LEN
                self.block_len = 0

            want = BLOCK_LEN - self.block_len
            take = min(want, n - pos)
            self.block[self.block_len : self.block_len + take] = data[pos : pos + take]
            self.block_len += take
            pos += take

            if self.length() == CHUNK_LEN:
                break
        return pos

    def output(self) -> _Output:
        block_words = _words_from_le_bytes(self.block[: self.block_len])
        return _Output(
            self.chaining_value,
            block_words,
            self.chunk_counter,
            self.block_len,
            self.flags | self._start_flag() | _CHUNK_END,
        )


def _parent_output(
    left_cv: list[int],
    right_cv: list[int],
    key_words: tuple[int, ...],
    flags: int,
) -> _Output:
    block_words = tuple(left_cv[:8]) + tuple(right_cv[:8])
    return _Output(key_words, block_words, 0, BLOCK_LEN, _PARENT | flags)


def _parent_cv(
    left_cv: list[int],
    right_cv: list[int],
    key_words: tuple[int, ...],
    flags: int,
) -> list[int]:
    return _parent_output(left_cv, right_cv, key_words, flags).chaining_value()


class PureBlake3Hasher:
    """Streaming pure-Python BLAKE3 32-byte hasher."""

    def __init__(self, data: bytes | bytearray | memoryview | None = None) -> None:
        self._key_words = _IV
        self._flags = 0
        self._chunk_state = _ChunkState(self._key_words, 0, self._flags)
        self._cv_stack: list[list[int]] = []
        if data:
            self.update(data)

    def _push_stack(self, cv: list[int]) -> None:
        self._cv_stack.append(cv)

    def _add_chunk_cv(self, new_cv: list[int], total_chunks: int) -> None:
        while total_chunks & 1 == 0:
            new_cv = _parent_cv(self._cv_stack.pop(), new_cv, self._key_words, self._flags)
            total_chunks >>= 1
        self._push_stack(new_cv)

    def update(self, data: bytes | bytearray | memoryview) -> PureBlake3Hasher:
        mv = memoryview(data)
        pos = 0
        total = len(mv)
        while pos < total:
            if self._chunk_state.length() == CHUNK_LEN:
                chunk_cv = self._chunk_state.output().chaining_value()
                total_chunks = self._chunk_state.chunk_counter + 1
                self._add_chunk_cv(chunk_cv, total_chunks)
                self._chunk_state = _ChunkState(self._key_words, total_chunks, self._flags)
            consumed = self._chunk_state.update(mv[pos:])
            pos += consumed
        return self

    def digest(self) -> bytes:
        output = self._chunk_state.output()
        for parent_cv in reversed(self._cv_stack):
            output = _parent_output(parent_cv, output.chaining_value(), self._key_words, self._flags)
        return output.root_digest()

    def hexdigest(self) -> str:
        return self.digest().hex()


class Blake3Hasher:
    """BLAKE3 streaming hasher using native fast-path when available, else pure Python."""

    def __init__(self, data: bytes | bytearray | memoryview | None = None) -> None:
        if _native_blake3 is not None:  # pragma: no cover - optional native ext
            self._impl: Any = _native_blake3.blake3(data or b"")
        else:
            self._impl = PureBlake3Hasher(data)

    def update(self, data: bytes | bytearray | memoryview) -> Blake3Hasher:
        self._impl.update(data)
        return self

    def digest(self) -> bytes:
        return bytes(self._impl.digest())

    def hexdigest(self) -> str:
        return str(self._impl.hexdigest())


def blake3_digest(data: bytes | bytearray | memoryview) -> bytes:
    """Compute the 32-byte BLAKE3 digest of *data*."""
    return Blake3Hasher(data).digest()


def blake3_hex(data: bytes | bytearray | memoryview) -> str:
    """Compute the 64-char lowercase hex BLAKE3 digest of *data*."""
    return Blake3Hasher(data).hexdigest()


def chunk_count_for_size(size_bytes: int, chunk_size: int = CHUNK_SIZE_BYTES) -> int:
    """Return the number of 1 KiB chunks covering *size_bytes*."""
    if size_bytes < 0:
        raise ValueError(f"size_bytes must be >= 0, got {size_bytes}")
    if chunk_size <= 0:
        raise ValueError(f"chunk_size must be > 0, got {chunk_size}")
    if size_bytes == 0:
        return 0
    return (size_bytes + chunk_size - 1) // chunk_size


def blake3_file(path: Path | str, *, chunk_size: int = CHUNK_SIZE_BYTES) -> tuple[str, int]:
    """Stream *path* in *chunk_size* (default 1 KiB) increments and return ``(root_hex, chunk_count)``."""
    p = Path(path)
    hasher = Blake3Hasher()
    total_bytes = 0
    read_size = max(chunk_size, 64 * 1024)
    with p.open("rb") as f:
        while True:
            buf = f.read(read_size)
            if not buf:
                break
            total_bytes += len(buf)
            hasher.update(buf)
    return hasher.hexdigest(), chunk_count_for_size(total_bytes, chunk_size)


def hash_file_blake3_and_sha256(
    path: Path | str,
    *,
    chunk_size: int = CHUNK_SIZE_BYTES,
) -> dict[str, Any]:
    """Compute BLAKE3 root, SHA-256, size, and 1 KiB chunk count in one streaming pass."""
    p = Path(path)
    b3 = Blake3Hasher()
    s256 = hashlib.sha256()
    total_bytes = 0
    read_size = max(chunk_size, 64 * 1024)
    with p.open("rb") as f:
        while True:
            buf = f.read(read_size)
            if not buf:
                break
            total_bytes += len(buf)
            b3.update(buf)
            s256.update(buf)
    return {
        "blake3_root": b3.hexdigest(),
        "sha256": s256.hexdigest(),
        "size_bytes": total_bytes,
        "chunk_size_bytes": chunk_size,
        "chunk_count": chunk_count_for_size(total_bytes, chunk_size),
    }


def verify_file_blake3(
    path: Path | str,
    expected_root: str,
    *,
    chunk_size: int = CHUNK_SIZE_BYTES,
) -> dict[str, Any]:
    """Re-read *path* in *chunk_size* (1 KiB) chunks and verify against *expected_root*."""
    p = Path(path)
    expected = expected_root.strip().lower()
    b3 = Blake3Hasher()
    total_bytes = 0
    chunks_read = 0
    with p.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            total_bytes += len(chunk)
            chunks_read += 1
            b3.update(chunk)
    computed = b3.hexdigest()
    verified = computed == expected
    return {
        "blake3_root": expected,
        "computed_blake3_root": computed,
        "verified": verified,
        "chunk_size_bytes": chunk_size,
        "chunk_count": chunks_read,
        "verified_chunks": chunks_read if verified else 0,
        "size_bytes": total_bytes,
    }


def verify_chunk_range(
    chunk_bytes: bytes | bytearray | memoryview,
    chunk_index: int,
    expected_chunk_cv: str,
    *,
    is_root: bool = False,
) -> bool:
    """Verify a single 1 KiB chunk slice against its expected 32-byte BLAKE3 chaining value."""
    if chunk_index < 0:
        raise ValueError(f"chunk_index must be >= 0, got {chunk_index}")
    if len(chunk_bytes) > CHUNK_LEN:
        raise ValueError(f"chunk_bytes length {len(chunk_bytes)} exceeds {CHUNK_LEN}")
    cs = _ChunkState(_IV, chunk_index, 0)
    cs.update(memoryview(chunk_bytes))
    out = cs.output()
    actual = out.root_digest().hex() if is_root else struct.pack("<8I", *out.chaining_value()).hex()
    return actual == expected_chunk_cv.strip().lower()
