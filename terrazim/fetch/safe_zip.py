"""Safe ZIP extraction helpers preventing Zip Slip path traversal, symlinks, and zip bombs."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

DEFAULT_MAX_TOTAL_BYTES: int = 4 * 1024 * 1024 * 1024  # 4 GiB
DEFAULT_MAX_FILES: int = 10_000
_CHUNK_BYTES: int = 64 * 1024
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _validate_zip_member(member: zipfile.ZipInfo, dest_resolved: Path) -> Path | None:
    """Validate a single `ZipInfo` member and return its safe destination path (or None for dirs)."""
    raw_name = member.filename
    if not raw_name or "\x00" in raw_name:
        raise ValueError(f"Unsafe ZIP member filename: {raw_name!r}")

    unix_mode = (member.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(unix_mode):
        raise ValueError(f"Unsafe symlink entry in ZIP archive: {raw_name!r}")

    normalized = raw_name.replace("\\", "/")
    if normalized.startswith("/") or _WIN_DRIVE_RE.match(normalized):
        raise ValueError(f"Unsafe absolute ZIP member path: {raw_name!r}")

    posix_path = PurePosixPath(normalized)
    if any(part == ".." for part in posix_path.parts):
        raise ValueError(f"Unsafe path traversal in ZIP member: {raw_name!r}")

    clean_parts = [p for p in posix_path.parts if p not in ("", ".")]
    if not clean_parts:
        return None

    target = dest_resolved.joinpath(*clean_parts)
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(dest_resolved):
        raise ValueError(f"ZIP member escapes extraction root: {raw_name!r}")

    if member.is_dir() or normalized.endswith("/"):
        return None

    return target


def _assert_no_symlink_components(target: Path, dest_resolved: Path) -> None:
    """Ensure neither target nor any intermediate directory under `dest_resolved` is a symlink."""
    cur = target
    while True:
        if cur.is_symlink():
            raise ValueError(f"Refusing to write through symlink path: {cur}")
        if cur == dest_resolved:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest_dir: Path | str,
    *,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
) -> list[Path]:
    """Safely extract regular files from `zf` into `dest_dir` with Zip Slip and zip-bomb guards.

    Rejects:
    - absolute paths, Windows drive prefixes, null bytes, and `..` traversal
    - symlink entries (Unix `S_ISLNK` mode bits)
    - archives exceeding `max_files` entries
    - archives whose declared or actual streamed decompressed size exceeds `max_total_bytes`
    """
    if max_total_bytes <= 0:
        raise ValueError("max_total_bytes must be positive")
    if max_files <= 0:
        raise ValueError("max_files must be positive")

    dest_path = Path(dest_dir)
    dest_path.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_path.resolve()

    members = zf.infolist()
    if len(members) > max_files:
        raise ValueError(
            f"ZIP archive contains {len(members)} entries, exceeding max_files={max_files}"
        )

    extracted: list[Path] = []
    total_written = 0

    for member in members:
        target = _validate_zip_member(member, dest_resolved)
        if target is None:
            continue

        if member.file_size < 0 or total_written + member.file_size > max_total_bytes:
            raise ValueError(
                f"ZIP archive exceeds max_total_bytes={max_total_bytes} at member {member.filename!r}"
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        _assert_no_symlink_components(target, dest_resolved)

        try:
            with zf.open(member, "r") as src, target.open("wb") as dst:
                while True:
                    chunk = src.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_total_bytes:
                        raise ValueError(
                            f"ZIP archive exceeded max_total_bytes={max_total_bytes} while decompressing {member.filename!r}"
                        )
                    dst.write(chunk)
        except Exception:
            target.unlink(missing_ok=True)
            raise

        extracted.append(target)

    return extracted
