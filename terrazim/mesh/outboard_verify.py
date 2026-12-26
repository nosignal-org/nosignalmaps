"""16 KiB BLAKE3/Bao pre-order `.outboard` generator, verifier, and WebSeed preflight CLI.

Implements exact byte-for-byte parity with Rust `openmapzim-iroh` (`bao-tree 0.17`,
`BAO_CHUNK_GROUP_LOG = 4`, `BAO_CHUNK_GROUP_BYTES = 16_384`, pre-order layout with
zero length prefix) using pure Python stdlib + `terrazim.mesh.blake3`.

WebSeed endpoints (Cloudflare R2 Seed-Gate and Archive.org waves) MUST ship a valid
sibling `<pack>.outboard` alongside every `.zim` archive so HTTP `206` pulls retain
16 KiB streaming anti-poisoning verification parity with P2P `/nosignalmesh/bao-range/1`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
from typing import Any

from terrazim.mesh.blake3 import (
    CHUNK_LEN,
    _IV,
    _ChunkState,
    _parent_cv,
    _parent_output,
    blake3_hex,
)

BAO_CHUNK_GROUP_LOG = 4
BAO_CHUNK_BYTES = CHUNK_LEN  # 1024
BAO_CHUNK_GROUP_CHUNKS = 1 << BAO_CHUNK_GROUP_LOG  # 16
BAO_CHUNK_GROUP_BYTES = BAO_CHUNK_BYTES * BAO_CHUNK_GROUP_CHUNKS  # 16_384
BAO_PAIR_BYTES = 64  # (left_cv: 32B, right_cv: 32B)
ARCHIVE_WAVE_MAX_BYTES = 70_000_000_000  # strict < 70 GB


class OutboardVerificationError(ValueError):
    """Raised when a sibling `.outboard` file fails preflight presence, size, or Merkle checks."""

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(f"[{reason}] {message}")


def chunk_group_count(size_bytes: int, chunk_group_log: int = BAO_CHUNK_GROUP_LOG) -> int:
    """Return the number of Bao chunk-group blocks covering *size_bytes* (at least 1)."""
    if size_bytes < 0:
        raise ValueError(f"size_bytes must be >= 0, got {size_bytes}")
    if chunk_group_log < 0:
        raise ValueError(f"chunk_group_log must be >= 0, got {chunk_group_log}")
    group_bytes = BAO_CHUNK_BYTES << chunk_group_log
    if size_bytes == 0:
        return 1
    return (size_bytes + group_bytes - 1) // group_bytes


def expected_outboard_size(size_bytes: int, chunk_group_log: int = BAO_CHUNK_GROUP_LOG) -> int:
    """Return the exact `bao-tree` pre-order `.outboard` byte length (without size prefix).

    Matches `BaoTree::new(size_bytes, BlockSize::from_chunk_log(4)).outboard_size()`:
    ``(max(1, ceil(size_bytes / 16_384)) - 1) * 64``.
    """
    blocks = chunk_group_count(size_bytes, chunk_group_log)
    return (blocks - 1) * BAO_PAIR_BYTES


def _cv_words_to_bytes(cv: list[int] | tuple[int, ...]) -> bytes:
    return struct.pack("<8I", *cv[:8])


def _cv_bytes_to_words(raw: bytes | bytearray | memoryview) -> list[int]:
    return list(struct.unpack("<8I", raw[:32]))


def _left_subtree_blocks(num_blocks: int) -> int:
    """Return the largest power of two strictly less than *num_blocks* (requires num_blocks >= 2)."""
    return 1 << ((num_blocks - 1).bit_length() - 1)


def _hash_chunk_group_cv(
    group_data: bytes | bytearray | memoryview,
    start_chunk_index: int,
) -> list[int]:
    """Compute the non-root 8-word BLAKE3 chaining value of one 16 KiB chunk group."""
    mv = memoryview(group_data)
    total = len(mv)
    if total == 0:
        cs = _ChunkState(_IV, start_chunk_index, 0)
        return cs.output().chaining_value()

    cv_stack: list[list[int]] = []
    pos = 0
    local_chunk_idx = 0
    while pos < total:
        end = min(pos + BAO_CHUNK_BYTES, total)
        cs = _ChunkState(_IV, start_chunk_index + local_chunk_idx, 0)
        cs.update(mv[pos:end])
        new_cv = cs.output().chaining_value()
        local_chunk_idx += 1
        merge_count = local_chunk_idx
        while (merge_count & 1) == 0:
            new_cv = _parent_cv(cv_stack.pop(), new_cv, _IV, 0)
            merge_count >>= 1
        cv_stack.append(new_cv)
        pos = end

    # Fold remaining right-edge subtrees right-to-left (non-root)
    acc = cv_stack.pop()
    while cv_stack:
        acc = _parent_cv(cv_stack.pop(), acc, _IV, 0)
    return acc


def _build_preorder_from_group_cvs(
    group_cvs: list[list[int]],
) -> tuple[str, bytes]:
    """Assemble pre-order `.outboard` bytes and root hex from >= 2 chunk-group CVs."""
    n = len(group_cvs)
    if n < 2:
        raise ValueError("Pre-order outboard assembly requires at least 2 chunk groups")

    out = bytearray((n - 1) * BAO_PAIR_BYTES)
    write_pos = 0

    def _emit(start: int, count: int, is_root: bool) -> list[int] | bytes:
        nonlocal write_pos
        if count == 1:
            return group_cvs[start]
        left_count = _left_subtree_blocks(count)
        right_count = count - left_count
        slot = write_pos
        write_pos += BAO_PAIR_BYTES

        left_cv = _emit(start, left_count, False)
        right_cv = _emit(start + left_count, right_count, False)
        assert isinstance(left_cv, list) and isinstance(right_cv, list)

        out[slot : slot + 32] = _cv_words_to_bytes(left_cv)
        out[slot + 32 : slot + 64] = _cv_words_to_bytes(right_cv)
        if is_root:
            return _parent_output(left_cv, right_cv, _IV, 0).root_digest()
        return _parent_cv(left_cv, right_cv, _IV, 0)

    root_digest = _emit(0, n, True)
    assert isinstance(root_digest, bytes)
    assert write_pos == len(out)
    return root_digest.hex(), bytes(out)


def build_preorder_outboard_bytes(
    data: bytes | bytearray | memoryview,
) -> tuple[str, bytes]:
    """Compute ``(blake3_root_hex, pre_order_outboard_bytes)`` for *data* at 16 KiB group size."""
    mv = memoryview(data)
    size = len(mv)
    if size <= BAO_CHUNK_GROUP_BYTES:
        return blake3_hex(mv), b""

    group_cvs: list[list[int]] = []
    pos = 0
    group_idx = 0
    while pos < size:
        end = min(pos + BAO_CHUNK_GROUP_BYTES, size)
        group_cvs.append(_hash_chunk_group_cv(mv[pos:end], group_idx * BAO_CHUNK_GROUP_CHUNKS))
        group_idx += 1
        pos = end
    return _build_preorder_from_group_cvs(group_cvs)


def compute_file_outboard_and_root(archive_path: Path | str) -> tuple[str, bytes, int]:
    """Stream *archive_path* in 16 KiB groups and return ``(root_hex, outboard_bytes, size_bytes)``."""
    p = Path(archive_path)
    if not p.is_file():
        raise OutboardVerificationError("missing_archive", f"Archive file not found: {p}")

    size_bytes = p.stat().st_size
    if size_bytes <= BAO_CHUNK_GROUP_BYTES:
        data = p.read_bytes()
        return blake3_hex(data), b"", size_bytes

    group_cvs: list[list[int]] = []
    group_idx = 0
    total_read = 0
    with p.open("rb") as fh:
        while True:
            buf = fh.read(BAO_CHUNK_GROUP_BYTES)
            if not buf:
                break
            total_read += len(buf)
            group_cvs.append(_hash_chunk_group_cv(buf, group_idx * BAO_CHUNK_GROUP_CHUNKS))
            group_idx += 1

    root_hex, ob_bytes = _build_preorder_from_group_cvs(group_cvs)
    return root_hex, ob_bytes, total_read


def default_outboard_path(archive_path: Path | str) -> Path:
    """Return the canonical sibling WebSeed outboard path ``<archive>.outboard``."""
    p = Path(archive_path)
    return p.parent / f"{p.name}.outboard"


def _write_atomic(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.tmp.{os.getpid()}"
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def generate_outboard_file(
    archive_path: Path | str,
    outboard_path: Path | str | None = None,
) -> dict[str, Any]:
    """Generate and atomically write a verified 16 KiB Bao pre-order `.outboard` file."""
    src = Path(archive_path)
    dst = Path(outboard_path) if outboard_path is not None else default_outboard_path(src)
    root_hex, ob_bytes, size_bytes = compute_file_outboard_and_root(src)
    expected_len = expected_outboard_size(size_bytes)
    if len(ob_bytes) != expected_len:
        raise OutboardVerificationError(
            "outboard_size_mismatch",
            f"Generated outboard size {len(ob_bytes)} != expected {expected_len}",
        )
    _write_atomic(dst, ob_bytes)
    return {
        "archive_path": str(src),
        "outboard_path": str(dst),
        "blake3_root": root_hex,
        "size_bytes": size_bytes,
        "chunk_group_log": BAO_CHUNK_GROUP_LOG,
        "chunk_group_bytes": BAO_CHUNK_GROUP_BYTES,
        "num_groups": chunk_group_count(size_bytes),
        "expected_outboard_bytes": expected_len,
        "actual_outboard_bytes": len(ob_bytes),
        "outboard_sha256": hashlib.sha256(ob_bytes).hexdigest(),
        "verified": True,
    }


def verify_outboard_structure(
    outboard_bytes: bytes | bytearray | memoryview,
    size_bytes: int,
    *,
    expected_blake3_root: str | None = None,
) -> dict[str, Any]:
    """Verify exact Bao outboard length, non-emptiness for >16 KiB, and internal parent-node Merkle links."""
    if size_bytes < 0:
        raise OutboardVerificationError("invalid_size", f"size_bytes must be >= 0, got {size_bytes}")

    expected_root_clean: str | None = None
    if expected_blake3_root is not None:
        expected_root_clean = expected_blake3_root.strip().lower()
        if len(expected_root_clean) != 64 or any(c not in "0123456789abcdef" for c in expected_root_clean):
            raise OutboardVerificationError(
                "invalid_blake3_root",
                f"expected_blake3_root must be 64 lowercase hex chars, got {expected_blake3_root!r}",
            )

    mv = memoryview(outboard_bytes)
    actual_len = len(mv)
    exp_len = expected_outboard_size(size_bytes)
    num_groups = chunk_group_count(size_bytes)

    if size_bytes > BAO_CHUNK_GROUP_BYTES and actual_len == 0:
        raise OutboardVerificationError(
            "outboard_empty",
            f"Outboard is empty for {size_bytes}-byte archive (> {BAO_CHUNK_GROUP_BYTES} B); expected {exp_len} bytes",
        )
    if actual_len != exp_len:
        raise OutboardVerificationError(
            "outboard_size_mismatch",
            f"Outboard size mismatch: got {actual_len} bytes, expected {exp_len} bytes for {size_bytes}-byte archive",
        )

    derived_root: str | None = None
    if num_groups >= 2:
        read_pos = 0

        def _check(count: int, is_root: bool) -> list[int] | bytes | None:
            nonlocal read_pos
            if count == 1:
                return None
            slot = read_pos
            read_pos += BAO_PAIR_BYTES
            left_words = _cv_bytes_to_words(mv[slot : slot + 32])
            right_words = _cv_bytes_to_words(mv[slot + 32 : slot + 64])

            left_count = _left_subtree_blocks(count)
            right_count = count - left_count

            left_child = _check(left_count, False)
            right_child = _check(right_count, False)

            if left_child is not None and left_child != left_words:
                raise OutboardVerificationError(
                    "outboard_tree_mismatch",
                    f"Internal left child CV mismatch at pre-order offset {slot}",
                )
            if right_child is not None and right_child != right_words:
                raise OutboardVerificationError(
                    "outboard_tree_mismatch",
                    f"Internal right child CV mismatch at pre-order offset {slot}",
                )

            if is_root:
                return _parent_output(left_words, right_words, _IV, 0).root_digest()
            return _parent_cv(left_words, right_words, _IV, 0)

        root_digest = _check(num_groups, True)
        assert isinstance(root_digest, bytes)
        assert read_pos == actual_len
        derived_root = root_digest.hex()
        if expected_root_clean is not None and derived_root != expected_root_clean:
            raise OutboardVerificationError(
                "outboard_root_mismatch",
                f"Outboard root {derived_root} does not match expected BLAKE3 root {expected_root_clean}",
            )

    return {
        "verified": True,
        "size_bytes": size_bytes,
        "chunk_group_log": BAO_CHUNK_GROUP_LOG,
        "chunk_group_bytes": BAO_CHUNK_GROUP_BYTES,
        "num_groups": num_groups,
        "expected_outboard_bytes": exp_len,
        "actual_outboard_bytes": actual_len,
        "derived_blake3_root": derived_root,
    }


def verify_archive_outboard_pair(
    archive_path: Path | str,
    outboard_path: Path | str | None = None,
    *,
    expected_blake3_root: str | None = None,
    require_file_for_small: bool = True,
) -> dict[str, Any]:
    """Cryptographically verify an archive + sibling `.outboard` pair against BLAKE3 + Bao tree."""
    src = Path(archive_path)
    if not src.is_file():
        raise OutboardVerificationError("missing_archive", f"Archive file not found: {src}")

    ob = Path(outboard_path) if outboard_path is not None else default_outboard_path(src)
    size_bytes = src.stat().st_size
    exp_len = expected_outboard_size(size_bytes)

    if not ob.is_file():
        if size_bytes <= BAO_CHUNK_GROUP_BYTES and not require_file_for_small:
            root_hex, _, _ = compute_file_outboard_and_root(src)
            if expected_blake3_root is not None and root_hex != expected_blake3_root.strip().lower():
                raise OutboardVerificationError(
                    "outboard_root_mismatch",
                    f"Archive BLAKE3 root {root_hex} != expected {expected_blake3_root.strip().lower()}",
                )
            return {
                "verified": True,
                "archive_path": str(src),
                "outboard_path": str(ob),
                "outboard_present": False,
                "blake3_root": root_hex,
                "size_bytes": size_bytes,
                "chunk_group_log": BAO_CHUNK_GROUP_LOG,
                "chunk_group_bytes": BAO_CHUNK_GROUP_BYTES,
                "num_groups": chunk_group_count(size_bytes),
                "expected_outboard_bytes": exp_len,
                "actual_outboard_bytes": 0,
            }
        raise OutboardVerificationError(
            "missing_outboard",
            f"Missing required sibling outboard file '{ob}' for archive '{src}' "
            f"({size_bytes} bytes, expected outboard {exp_len} bytes)",
        )

    actual_ob_bytes = ob.read_bytes()
    # Fast structural & exact size preflight first (gives clear error codes for empty/truncated/corrupt)
    verify_outboard_structure(
        actual_ob_bytes,
        size_bytes,
        expected_blake3_root=expected_blake3_root,
    )

    computed_root, expected_ob_bytes, computed_size = compute_file_outboard_and_root(src)
    if computed_size != size_bytes:
        raise OutboardVerificationError(
            "archive_size_changed",
            f"Archive size changed during read ({size_bytes} -> {computed_size})",
        )
    if expected_blake3_root is not None:
        exp_root = expected_blake3_root.strip().lower()
        if computed_root != exp_root:
            raise OutboardVerificationError(
                "outboard_root_mismatch",
                f"Archive BLAKE3 root {computed_root} != expected {exp_root}",
            )
    if actual_ob_bytes != expected_ob_bytes:
        raise OutboardVerificationError(
            "outboard_content_mismatch",
            f"Sibling outboard '{ob}' does not match computed 16 KiB Bao tree for '{src}'",
        )

    return {
        "verified": True,
        "archive_path": str(src),
        "outboard_path": str(ob),
        "outboard_present": True,
        "blake3_root": computed_root,
        "size_bytes": size_bytes,
        "chunk_group_log": BAO_CHUNK_GROUP_LOG,
        "chunk_group_bytes": BAO_CHUNK_GROUP_BYTES,
        "num_groups": chunk_group_count(size_bytes),
        "expected_outboard_bytes": exp_len,
        "actual_outboard_bytes": len(actual_ob_bytes),
        "outboard_sha256": hashlib.sha256(actual_ob_bytes).hexdigest(),
    }


def preflight_directory(
    directory: Path | str,
    *,
    pattern: str = "*.zim",
    recursive: bool = True,
    auto_generate: bool = False,
    require_small_outboard: bool = True,
) -> dict[str, Any]:
    """Verify (or auto-generate) sibling `.outboard` files for all archives in *directory*."""
    root = Path(directory)
    if not root.is_dir():
        raise OutboardVerificationError("missing_directory", f"Directory not found: {root}")

    candidates = sorted(root.rglob(pattern) if recursive else root.glob(pattern))
    archives = [p for p in candidates if p.is_file() and ".partial" not in p.name]

    verified_items: list[dict[str, Any]] = []
    generated_count = 0
    errors: list[dict[str, str]] = []

    for zim in archives:
        ob = default_outboard_path(zim)
        try:
            if auto_generate and not ob.is_file():
                generate_outboard_file(zim, ob)
                generated_count += 1
            res = verify_archive_outboard_pair(
                zim,
                ob,
                require_file_for_small=require_small_outboard,
            )
            verified_items.append(res)
        except OutboardVerificationError as exc:
            errors.append({"archive": str(zim), "reason": exc.reason, "error": str(exc)})

    if errors:
        joined = "; ".join(e["error"] for e in errors)
        raise OutboardVerificationError(
            "preflight_failed",
            f"{len(errors)} of {len(archives)} archive(s) failed outboard preflight: {joined}",
        )

    return {
        "directory": str(root),
        "archive_count": len(archives),
        "verified_count": len(verified_items),
        "generated_count": generated_count,
        "archives": verified_items,
    }


def build_webseed_upload_plan(
    directory: Path | str,
    *,
    r2_bucket: str = "nosignalmesh-seed-private",
    r2_prefix: str = "packs/maps/terrain/2026-12",
    archive_wave_id: str | None = None,
    auto_generate: bool = False,
    require_idx: bool = False,
) -> dict[str, Any]:
    """Build a verified R2 + Archive.org upload plan guaranteeing `.outboard` alongside every `.zim`."""
    root = Path(directory)
    preflight = preflight_directory(
        root,
        pattern="*.zim",
        recursive=True,
        auto_generate=auto_generate,
        require_small_outboard=True,
    )

    clean_prefix = r2_prefix.strip().strip("/")
    r2_objects: list[dict[str, Any]] = []
    wave_entries: list[dict[str, Any]] = []
    wave_total_bytes = 0

    for item in preflight["archives"]:
        zim = Path(item["archive_path"])
        ob = Path(item["outboard_path"])
        idx = zim.parent / f"{zim.name}.idx"
        has_idx = idx.is_file() and idx.stat().st_size > 0
        if require_idx and not has_idx:
            raise OutboardVerificationError(
                "missing_idx",
                f"Archive '{zim.name}' is missing required non-empty companion '{idx.name}'",
            )

        def _obj_key(filename: str) -> str:
            return f"{clean_prefix}/{filename}" if clean_prefix else filename

        if has_idx:
            idx_size = idx.stat().st_size
            r2_objects.append(
                {
                    "role": "idx",
                    "filename": idx.name,
                    "local_path": str(idx),
                    "object_key": _obj_key(idx.name),
                    "size_bytes": idx_size,
                }
            )
        else:
            idx_size = 0

        r2_objects.append(
            {
                "role": "outboard",
                "filename": ob.name,
                "local_path": str(ob),
                "object_key": _obj_key(ob.name),
                "size_bytes": item["actual_outboard_bytes"],
                "blake3_root": item["blake3_root"],
            }
        )
        r2_objects.append(
            {
                "role": "archive",
                "filename": zim.name,
                "local_path": str(zim),
                "object_key": _obj_key(zim.name),
                "size_bytes": item["size_bytes"],
                "blake3_root": item["blake3_root"],
                "outboard_object_key": _obj_key(ob.name),
            }
        )

        entry: dict[str, Any] = {
            "filename": zim.name,
            "idx_filename": idx.name if has_idx else None,
            "outboard_filename": ob.name,
            "blake3_root": item["blake3_root"],
            "size_bytes": item["size_bytes"],
            "idx_size_bytes": idx_size,
            "outboard_size_bytes": item["actual_outboard_bytes"],
        }
        wave_entries.append(entry)
        wave_total_bytes += item["size_bytes"] + idx_size + item["actual_outboard_bytes"]

    plan: dict[str, Any] = {
        "schema": "nosignal.webseed-upload-plan.v1",
        "r2_bucket": r2_bucket,
        "r2_prefix": clean_prefix,
        "archive_count": preflight["archive_count"],
        "r2_objects": r2_objects,
        "archive_wave": {
            "wave_id": archive_wave_id or "wave-01",
            "entries": wave_entries,
            "total_bytes": wave_total_bytes,
            "under_70gb_limit": wave_total_bytes < ARCHIVE_WAVE_MAX_BYTES,
        },
    }
    return plan


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cmd_generate(args: argparse.Namespace) -> int:
    res = generate_outboard_file(args.archive, args.out)
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True))
    else:
        print(
            f"GENERATED {res['outboard_path']} "
            f"(archive={res['size_bytes']}B, outboard={res['actual_outboard_bytes']}B, "
            f"root={res['blake3_root']})"
        )
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    res = verify_archive_outboard_pair(
        args.archive,
        args.outboard,
        expected_blake3_root=args.expected_root,
        require_file_for_small=not args.allow_missing_small,
    )
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True))
    else:
        print(
            f"VALID {res['archive_path']} + {res['outboard_path']} "
            f"(archive={res['size_bytes']}B, outboard={res['actual_outboard_bytes']}B, "
            f"root={res['blake3_root']})"
        )
    return 0


def _cmd_preflight_dir(args: argparse.Namespace) -> int:
    res = preflight_directory(
        args.directory,
        pattern=args.pattern,
        recursive=not args.no_recursive,
        auto_generate=args.auto_generate,
        require_small_outboard=not args.allow_missing_small,
    )
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True))
    else:
        print(
            f"PREFLIGHT OK dir={res['directory']} archives={res['archive_count']} "
            f"verified={res['verified_count']} generated={res['generated_count']}"
        )
    return 0


def _cmd_upload_plan(args: argparse.Namespace) -> int:
    plan = build_webseed_upload_plan(
        args.directory,
        r2_bucket=args.r2_bucket,
        r2_prefix=args.r2_prefix,
        archive_wave_id=args.wave_id,
        auto_generate=args.auto_generate,
        require_idx=args.require_idx,
    )
    print(json.dumps(plan, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate, verify, and preflight 16 KiB BLAKE3/Bao sibling .outboard files for WebSeeds."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="Generate a verified 16 KiB Bao .outboard file for an archive")
    p_gen.add_argument("archive", help="Path to archive file (e.g. pack.zim)")
    p_gen.add_argument("--out", default=None, help="Output .outboard path (default: <archive>.outboard)")
    p_gen.add_argument("--json", action="store_true")
    p_gen.set_defaults(func=_cmd_generate)

    p_ver = sub.add_parser("verify", help="Verify an archive + sibling .outboard file pair")
    p_ver.add_argument("archive", help="Path to archive file (e.g. pack.zim)")
    p_ver.add_argument("--outboard", default=None, help="Sibling .outboard path (default: <archive>.outboard)")
    p_ver.add_argument("--expected-root", default=None, help="Optional expected 64-hex BLAKE3 root")
    p_ver.add_argument("--allow-missing-small", action="store_true", help="Allow missing .outboard for <=16 KiB files")
    p_ver.add_argument("--json", action="store_true")
    p_ver.set_defaults(func=_cmd_verify)

    p_pre = sub.add_parser("preflight-dir", help="Verify all archives in a directory have valid sibling .outboard files")
    p_pre.add_argument("directory", help="Directory to scan for archives")
    p_pre.add_argument("--pattern", default="*.zim", help="Glob pattern (default: *.zim)")
    p_pre.add_argument("--no-recursive", action="store_true")
    p_pre.add_argument("--auto-generate", action="store_true", help="Generate missing sibling .outboard files")
    p_pre.add_argument("--allow-missing-small", action="store_true")
    p_pre.add_argument("--json", action="store_true")
    p_pre.set_defaults(func=_cmd_preflight_dir)

    p_plan = sub.add_parser("upload-plan", help="Build a verified R2 + Archive.org upload plan with .outboard keys")
    p_plan.add_argument("directory", help="Directory containing release archives")
    p_plan.add_argument("--r2-bucket", default="nosignalmesh-seed-private")
    p_plan.add_argument("--r2-prefix", default="packs/maps/terrain/2026-12")
    p_plan.add_argument("--wave-id", default="wave-01")
    p_plan.add_argument("--auto-generate", action="store_true")
    p_plan.add_argument("--require-idx", action="store_true")
    p_plan.set_defaults(func=_cmd_upload_plan)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except OutboardVerificationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
