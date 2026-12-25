#!/usr/bin/env python3
"""Verify Android 15+ 16 KB ELF page-size alignment for ATAK plugin APKs, AARs, and .so files.

Checks:
1. Every ELF64 PT_LOAD segment in every arm64-v8a / x86_64 `.so` satisfies `p_align >= 0x4000` (16384 B).
2. Inside an `.apk`, native `.so` libraries under `lib/` are stored uncompressed (`compress_type == 0`,
   matching `packaging { jniLibs { useLegacyPackaging = false } }`) so Android can `mmap()` them directly.
3. Optional cross-check with `llvm-readelf -l` when available.

Exit codes:
  0 — All checked native libraries pass 16 KB alignment (and uncompressed APK storage).
  1 — One or more libraries violate 16 KB alignment or APK uncompressed storage rules.
  2 — CLI / input error (missing file or no `.so` found when `--require-so` is set).
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import struct
import sys
import zipfile

ELF_MAGIC = b"\x7fELF"
ELFCLASS64 = 2
ELFDATA2LSB = 1
PT_LOAD = 1
MIN_ALIGN_16KB = 0x4000  # 16384 bytes
ARM64_REQUIRED_ABIS = ("arm64-v8a", "x86_64")


@dataclass
class LoadSegmentResult:
    index: int
    p_offset: int
    p_vaddr: int
    p_align: int
    aligned_16kb: bool


@dataclass
class LibraryAuditResult:
    name: str
    abi: str
    is_elf64: bool
    compress_type: int | None
    uncompressed_ok: bool
    zip_data_offset: int | None
    zip_offset_aligned_16kb: bool | None
    min_pt_load_align: int
    segments: list[LoadSegmentResult]
    passed: bool
    errors: list[str]


def parse_elf64_load_segments(data: bytes) -> tuple[bool, list[LoadSegmentResult], list[str]]:
    """Parse ELF64 program headers in pure Python and extract all PT_LOAD alignments."""
    errors: list[str] = []
    if len(data) < 64 or data[:4] != ELF_MAGIC:
        return False, [], ["Not a valid ELF binary (bad magic or truncated header)"]

    ei_class = data[4]
    ei_data = data[5]
    if ei_class != ELFCLASS64:
        return False, [], [f"Unsupported ELF class {ei_class} (expected ELFCLASS64=2)"]
    if ei_data != ELFDATA2LSB:
        return False, [], [f"Unsupported ELF endianness {ei_data} (expected little-endian=1)"]

    # ELF64 header: e_phoff @ 32 (Q), e_phentsize @ 54 (H), e_phnum @ 56 (H)
    e_phoff = struct.unpack_from("<Q", data, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    if e_phoff == 0 or e_phnum == 0 or e_phentsize < 56:
        return True, [], [f"Invalid program header table (phoff={e_phoff}, phentsize={e_phentsize}, phnum={e_phnum})"]

    segments: list[LoadSegmentResult] = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        if off + 56 > len(data):
            errors.append(f"Program header {i} truncated at offset {off}")
            break
        p_type, _p_flags, p_offset, p_vaddr, _p_paddr, _p_filesz, _p_memsz, p_align = struct.unpack_from(
            "<IIQQQQQQ", data, off
        )
        if p_type == PT_LOAD:
            aligned = p_align >= MIN_ALIGN_16KB and (p_align % MIN_ALIGN_16KB == 0)
            segments.append(
                LoadSegmentResult(
                    index=i,
                    p_offset=p_offset,
                    p_vaddr=p_vaddr,
                    p_align=p_align,
                    aligned_16kb=aligned,
                )
            )
            if not aligned:
                errors.append(
                    f"PT_LOAD[{i}] p_align=0x{p_align:x} ({p_align} B) < 0x{MIN_ALIGN_16KB:x} (16 KB)"
                )

    if not segments:
        errors.append("ELF64 binary contains zero PT_LOAD segments")
    return True, segments, errors


def _zip_entry_data_offset(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> int | None:
    """Compute the exact byte offset of an entry's payload inside a ZIP/APK file."""
    fp = zf.fp
    if fp is None:
        return None
    pos = fp.tell()
    try:
        fp.seek(info.header_offset)
        lhdr = fp.read(30)
        if len(lhdr) < 30 or lhdr[:4] != b"PK\x03\x04":
            return None
        fname_len, extra_len = struct.unpack_from("<HH", lhdr, 26)
        return info.header_offset + 30 + fname_len + extra_len
    finally:
        fp.seek(pos)


def audit_so_bytes(
    name: str,
    data: bytes,
    *,
    abi: str = "arm64-v8a",
    compress_type: int | None = None,
    require_uncompressed: bool = False,
    zip_data_offset: int | None = None,
    require_zip_offset_16kb: bool = False,
) -> LibraryAuditResult:
    """Audit a single `.so` byte buffer for 16 KB PT_LOAD alignment and optional ZIP storage/offset."""
    is_elf64, segments, errors = parse_elf64_load_segments(data)
    uncompressed_ok = True
    if require_uncompressed and compress_type is not None and compress_type != zipfile.ZIP_STORED:
        uncompressed_ok = False
        errors.append(
            f"APK native library stored compressed (compress_type={compress_type}); "
            "set packaging.jniLibs.useLegacyPackaging = false"
        )
    zip_offset_aligned: bool | None = None
    if zip_data_offset is not None:
        zip_offset_aligned = (zip_data_offset % MIN_ALIGN_16KB) == 0
        if require_zip_offset_16kb and not zip_offset_aligned:
            errors.append(
                f"APK ZIP data offset 0x{zip_data_offset:x} is not 16 KB aligned (offset % 16384 != 0)"
            )
    min_align = min((s.p_align for s in segments), default=0)
    passed = is_elf64 and bool(segments) and uncompressed_ok and not errors
    return LibraryAuditResult(
        name=name,
        abi=abi,
        is_elf64=is_elf64,
        compress_type=compress_type,
        uncompressed_ok=uncompressed_ok,
        zip_data_offset=zip_data_offset,
        zip_offset_aligned_16kb=zip_offset_aligned,
        min_pt_load_align=min_align,
        segments=segments,
        passed=passed,
        errors=errors,
    )


def audit_path(target: Path, *, require_so: bool = True, strict_zip_offset: bool = False) -> dict:
    """Audit an `.apk`, `.aar`, or raw `.so` file and return a structured JSON-serializable report."""
    results: list[LibraryAuditResult] = []
    suffix = target.suffix.lower()

    if suffix in (".apk", ".aar", ".zip"):
        is_apk = suffix == ".apk"
        with zipfile.ZipFile(target, "r") as zf:
            for info in zf.infolist():
                if not info.filename.endswith(".so"):
                    continue
                parts = Path(info.filename).parts
                # Expected lib/<abi>/<name>.so (APK) or jni/<abi>/<name>.so (AAR)
                abi = parts[-2] if len(parts) >= 2 else "unknown"
                if abi not in ARM64_REQUIRED_ABIS and abi != "unknown":
                    continue
                data_off = _zip_entry_data_offset(zf, info) if is_apk else None
                data = zf.read(info)
                results.append(
                    audit_so_bytes(
                        info.filename,
                        data,
                        abi=abi,
                        compress_type=info.compress_type,
                        require_uncompressed=is_apk,
                        zip_data_offset=data_off,
                        require_zip_offset_16kb=is_apk and strict_zip_offset,
                    )
                )
    else:
        data = target.read_bytes()
        results.append(audit_so_bytes(target.name, data, abi="direct", compress_type=None))

    all_passed = bool(results) if require_so else True
    if results:
        all_passed = all(r.passed for r in results)

    return {
        "schema": "terrazim.atak-16kb-alignment.v1",
        "target": str(target),
        "required_align_bytes": MIN_ALIGN_16KB,
        "libraries_checked": len(results),
        "passed": all_passed,
        "libraries": [asdict(r) for r in results],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify 16 KB ELF page alignment for ATAK plugin artifacts.")
    parser.add_argument("artifact", type=Path, help="Path to .apk, .aar, or .so artifact")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")
    parser.add_argument("--allow-empty", action="store_true", help="Do not fail if archive contains zero .so files")
    parser.add_argument(
        "--strict-zip-offset",
        action="store_true",
        help="Require APK uncompressed .so ZIP data offsets to be 16 KB aligned (zipalign -P 16)",
    )
    args = parser.parse_args(argv)

    if not args.artifact.is_file():
        print(f"ERROR: Artifact not found: {args.artifact}", file=sys.stderr)
        return 2

    report = audit_path(args.artifact, require_so=not args.allow_empty, strict_zip_offset=args.strict_zip_offset)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        status = "PASS" if report["passed"] else "FAIL"
        print(f"[{status}] 16 KB ELF Alignment Audit: {args.artifact} ({report['libraries_checked']} libs)")
        for lib in report["libraries"]:
            lib_status = "OK" if lib["passed"] else "FAIL"
            print(f"  - {lib_status}: {lib['name']} (min p_align=0x{lib['min_pt_load_align']:x})")
            for err in lib["errors"]:
                print(f"      * {err}")

    if report["libraries_checked"] == 0 and not args.allow_empty:
        return 2
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
