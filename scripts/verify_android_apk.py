#!/usr/bin/env python3
"""Static Android APK audit script for NoSignalMaps & NoSignalMesh (AND-14 through AND-19).

Verifies:
  AND-14  Release APK exists, is a valid ZIP, and fits within the size budget
          (<= 22.0 MB for standard flavor, <= 32.0 MB for withWorldBasemap).
  AND-15  Native library hygiene: lib/arm64-v8a/libopenmapzim_iroh.so exists and
          <= 15.0 MB; ONLY arm64-v8a ABI present; ZERO libkiwix/libzim/libc++_shared/
          stray libiroh*/libirpc* libraries; ZERO .debug_* ELF sections.
  AND-16  16 KB ELF page alignment (every PT_LOAD Align >= 0x4000) via NDK llvm-readelf,
          AND every .so in the APK is ZIP_STORED (uncompressed) and 4096-byte aligned
          (reporting 16384-byte alignment too) at its exact ZIP local data offset.
  AND-17  Manifest & DEX audit via aapt2 + dexdump: package="org.nosignalmaps.app",
          minSdk >= 26, targetSdk == 34, required permissions present (POST_NOTIFICATIONS,
          NEARBY_WIFI_DEVICES, FOREGROUND_SERVICE_LOCATION,
          FOREGROUND_SERVICE_CONNECTED_DEVICE, ACCESS_FINE_LOCATION, CAMERA), ZERO
          forbidden permissions (ACCESS_BACKGROUND_LOCATION, MANAGE_EXTERNAL_STORAGE,
          READ_CONTACTS, READ_SMS, RECORD_AUDIO, READ_CALL_LOG), allowBackup=false,
          usesCleartextTraffic=false, non-debuggable in release mode,
          network_security_config.xml strictly loopback-only (127.0.0.1/localhost),
          and ZERO com.google.android.gms / com.google.mlkit / com.google.firebase DEX classes.
  AND-18  Bundled offline assets present (assets/public/index.html, overview_z0_6.pmtiles,
          us_gazetteer.json, and for withWorldBasemap: assets/bundled_zims/nosignal_basemap_world.zim
          or legacy openmapzim_world_base.zim with valid OpenZIM magic ZIM\x04 and ZIP_STORED)
          and ZERO external CDN/font URLs.
  AND-19  APK Signature Scheme v2/v3 verification via apksigner when --require-signed is set.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from typing import Any
import zipfile

SCHEMA_VERSION = "nosignal.android-apk-audit.v1"
EXPECTED_PACKAGE = "org.nosignalmaps.app"
MIN_SDK_FLOOR = 26
EXPECTED_TARGET_SDK = 34
ELF_16KB_ALIGN = 0x4000
ZIP_PAGE_ALIGN = 4096
ZIP_16KB_ALIGN = 16384

DEFAULT_MAX_APK_MB_STANDARD = 22.0
DEFAULT_MAX_APK_MB_WORLD = 32.0
DEFAULT_MAX_SO_MB = 15.0

BUNDLED_WORLD_BASEMAP_ASSETS = (
    "assets/bundled_zims/nosignal_basemap_world.zim",
    "assets/bundled_zims/openmapzim_world_base.zim",
)
BUNDLED_WORLD_BASEMAP_ASSET = BUNDLED_WORLD_BASEMAP_ASSETS[0]
OPENZIM_MAGIC = b"ZIM\x04"

REQUIRED_SO_PATH = "lib/arm64-v8a/libopenmapzim_iroh.so"
FORBIDDEN_SO_EXACT = frozenset(
    {
        "libkiwix.so",
        "libzim.so",
        "libzim_wrapper.so",
        "libkiwix_wrapper.so",
        "libc++_shared.so",
    }
)
FORBIDDEN_SO_GLOBS = ("libiroh*.so", "libirpc*.so")

REQUIRED_PERMISSIONS = (
    "android.permission.POST_NOTIFICATIONS",
    "android.permission.NEARBY_WIFI_DEVICES",
    "android.permission.FOREGROUND_SERVICE_LOCATION",
    "android.permission.FOREGROUND_SERVICE_CONNECTED_DEVICE",
    "android.permission.ACCESS_FINE_LOCATION",
    "android.permission.CAMERA",
)
FORBIDDEN_PERMISSIONS = (
    "android.permission.ACCESS_BACKGROUND_LOCATION",
    "android.permission.MANAGE_EXTERNAL_STORAGE",
    "android.permission.READ_CONTACTS",
    "android.permission.READ_SMS",
    "android.permission.RECORD_AUDIO",
    "android.permission.READ_CALL_LOG",
)

ALLOWED_CLEARTEXT_DOMAINS = frozenset({"127.0.0.1", "localhost"})

FORBIDDEN_DEX_PREFIXES = (
    "Lcom/google/android/gms/",
    "Lcom/google/mlkit/",
    "Lcom/google/firebase/",
)

FORBIDDEN_CDN_HOSTS = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "unpkg.com",
    "cdn.jsdelivr.net",
    "cdnjs.cloudflare.com",
    "googletagmanager.com",
    "sentry.io",
)

_HTML_EXT_ASSET_RE = re.compile(
    r"""<(?:script|link|img|iframe)\b[^>]*?\b(?:src|href)\s*=\s*["'](https?://[^"']+)["']""",
    re.IGNORECASE,
)
_CSS_EXT_URL_RE = re.compile(
    r"""(?:@import\s+(?:url\()?["']?|url\(["']?)(https?://[^"')]+)""",
    re.IGNORECASE,
)


@dataclass
class CheckResult:
    gate: str
    name: str
    status: str  # "PASS" | "FAIL" | "SKIP"
    detail: str
    metrics: dict[str, Any] = field(default_factory=dict)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_android_home(override: str | None) -> Path:
    candidates = [
        override,
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        str(Path.home() / "Library" / "Android" / "sdk"),
        str(Path.home() / "Android" / "Sdk"),
    ]
    for c in candidates:
        if c and Path(c).is_dir():
            return Path(c)
    return Path.home() / "Library" / "Android" / "sdk"


def _detect_ndk_home(android_home: Path, override: str | None) -> Path | None:
    for c in (override, os.environ.get("ANDROID_NDK_HOME"), os.environ.get("ANDROID_NDK_ROOT")):
        if c and Path(c).is_dir():
            return Path(c)
    ndk_root = android_home / "ndk"
    if ndk_root.is_dir():
        versions = sorted([p for p in ndk_root.iterdir() if p.is_dir()], reverse=True)
        if versions:
            return versions[0]
    return None


def _find_build_tool(android_home: Path, name: str) -> Path | None:
    bt_dir = android_home / "build-tools"
    if bt_dir.is_dir():
        preferred = bt_dir / "34.0.0" / name
        if preferred.is_file():
            return preferred
        for ver_dir in sorted([p for p in bt_dir.iterdir() if p.is_dir()], reverse=True):
            cand = ver_dir / name
            if cand.is_file():
                return cand
    found = shutil.which(name)
    return Path(found) if found else None


def _find_llvm_readelf(ndk_home: Path | None) -> Path | None:
    if ndk_home is not None:
        prebuilt_root = ndk_home / "toolchains" / "llvm" / "prebuilt"
        for host_tag in ("darwin-x86_64", "darwin-arm64", "linux-x86_64"):
            cand = prebuilt_root / host_tag / "bin" / "llvm-readelf"
            if cand.is_file():
                return cand
        if prebuilt_root.is_dir():
            for cand in sorted(prebuilt_root.glob("*/bin/llvm-readelf")):
                if cand.is_file():
                    return cand
    for fallback in ("llvm-readelf", "readelf"):
        found = shutil.which(fallback)
        if found:
            return Path(found)
    return None


def _java_env() -> dict[str, str]:
    env = os.environ.copy()
    if "JAVA_HOME" not in env:
        hb_jdk17 = Path("/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home")
        if hb_jdk17.is_dir():
            env["JAVA_HOME"] = str(hb_jdk17)
            env["PATH"] = f"/opt/homebrew/opt/openjdk@17/bin:{env.get('PATH', '')}"
    return env


def _run_cmd(cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=env,
    )


def _zip_entry_data_offset(apk_path: Path, info: zipfile.ZipInfo) -> int:
    """Compute the exact byte offset of the payload data in the ZIP file from its Local File Header."""
    with apk_path.open("rb") as fh:
        fh.seek(info.header_offset)
        lfh = fh.read(30)
        if len(lfh) != 30 or lfh[:4] != b"PK\x03\x04":
            raise ValueError(f"Invalid ZIP local file header for {info.filename} at {info.header_offset}")
        fn_len, extra_len = struct.unpack("<HH", lfh[26:30])
        return info.header_offset + 30 + fn_len + extra_len


def _infer_flavor(apk_path: Path, requested: str) -> str:
    if requested != "auto":
        return requested
    if apk_path.is_file() and zipfile.is_zipfile(apk_path):
        try:
            with zipfile.ZipFile(apk_path, "r") as zf:
                if BUNDLED_WORLD_BASEMAP_ASSET in zf.namelist():
                    return "withWorldBasemap"
        except zipfile.BadZipFile:
            pass
    lowered = apk_path.name.lower()
    if "worldbasemap" in lowered or "world_basemap" in lowered or "with-basemap" in lowered:
        return "withWorldBasemap"
    return "standard"


def check_and14_apk_size(apk_path: Path, max_apk_mb: float, flavor: str) -> tuple[CheckResult, str, int]:
    if not apk_path.is_file():
        return (
            CheckResult(
                gate="AND-14",
                name="Release APK existence & size budget",
                status="FAIL",
                detail=f"APK not found: {apk_path}",
            ),
            "",
            0,
        )
    if not zipfile.is_zipfile(apk_path):
        return (
            CheckResult(
                gate="AND-14",
                name="Release APK existence & size budget",
                status="FAIL",
                detail=f"File is not a valid APK/ZIP archive: {apk_path}",
            ),
            "",
            0,
        )

    size_bytes = apk_path.stat().st_size
    size_mb = size_bytes / 1_000_000.0
    max_bytes = int(round(max_apk_mb * 1_000_000))
    sha256 = _sha256_file(apk_path)

    ok = size_bytes <= max_bytes
    detail = (
        f"{size_mb:.2f} MB ({size_bytes:,} B) <= {max_apk_mb:.1f} MB ({flavor})"
        if ok
        else f"{size_mb:.2f} MB ({size_bytes:,} B) EXCEEDS {max_apk_mb:.1f} MB budget ({flavor})"
    )
    return (
        CheckResult(
            gate="AND-14",
            name="Release APK existence & size budget",
            status="PASS" if ok else "FAIL",
            detail=detail,
            metrics={
                "flavor": flavor,
                "size_bytes": size_bytes,
                "size_mb": round(size_mb, 3),
                "max_bytes": max_bytes,
                "sha256": sha256,
            },
        ),
        sha256,
        size_bytes,
    )


def check_and15_native_hygiene(
    zf: zipfile.ZipFile,
    max_so_mb: float,
    llvm_readelf: Path | None,
    extracted_rust_so: Path | None,
) -> CheckResult:
    lib_entries = [info for info in zf.infolist() if info.filename.startswith("lib/") and not info.is_dir()]
    abis = sorted({Path(info.filename).parts[1] for info in lib_entries if len(Path(info.filename).parts) >= 3})
    so_names = sorted({Path(info.filename).name for info in lib_entries if info.filename.endswith(".so")})

    failures: list[str] = []
    if abis != ["arm64-v8a"]:
        failures.append(f"expected only ['arm64-v8a'] ABI, found {abis}")

    rust_info = next((i for i in lib_entries if i.filename == REQUIRED_SO_PATH), None)
    rust_so_bytes = 0
    if rust_info is None:
        failures.append(f"missing {REQUIRED_SO_PATH}")
    else:
        rust_so_bytes = rust_info.file_size
        max_so_bytes = int(round(max_so_mb * 1_000_000))
        if rust_so_bytes > max_so_bytes:
            failures.append(
                f"{REQUIRED_SO_PATH} is {rust_so_bytes / 1_000_000:.2f} MB ({rust_so_bytes:,} B) > {max_so_mb:.1f} MB"
            )

    forbidden_found: list[str] = []
    for name in so_names:
        if name in FORBIDDEN_SO_EXACT or any(fnmatch.fnmatch(name, pat) for pat in FORBIDDEN_SO_GLOBS):
            forbidden_found.append(name)
    if forbidden_found:
        failures.append(f"forbidden native libraries present: {forbidden_found}")

    debug_sections: list[str] = []
    if extracted_rust_so is not None:
        if llvm_readelf is None:
            failures.append("llvm-readelf not found (cannot verify stripped .debug_* sections)")
        else:
            proc = _run_cmd([str(llvm_readelf), "-S", "--wide", str(extracted_rust_so)])
            if proc.returncode != 0:
                failures.append(f"llvm-readelf -S failed: {proc.stderr.strip()}")
            else:
                for line in proc.stdout.splitlines():
                    for tok in line.split():
                        if tok.startswith(".debug_"):
                            debug_sections.append(tok)
                if debug_sections:
                    failures.append(f"unstripped debug sections in libopenmapzim_iroh.so: {sorted(set(debug_sections))[:8]}")

    ok = not failures
    detail = (
        f"arm64-v8a only; libopenmapzim_iroh.so={rust_so_bytes / 1_000_000:.2f} MB; "
        f"stripped; libs={so_names}"
        if ok
        else "; ".join(failures)
    )
    return CheckResult(
        gate="AND-15",
        name="Native ABI, .so size, hygiene & stripped symbols",
        status="PASS" if ok else "FAIL",
        detail=detail,
        metrics={
            "abis": abis,
            "so_files": so_names,
            "rust_so_bytes": rust_so_bytes,
            "rust_so_mb": round(rust_so_bytes / 1_000_000.0, 3),
            "forbidden_found": forbidden_found,
            "debug_sections": sorted(set(debug_sections)),
        },
    )


def _parse_pt_load_alignments(readelf_output: str) -> list[int]:
    """Parse PT_LOAD alignment values from `llvm-readelf -l` output."""
    aligns: list[int] = []
    lines = readelf_output.splitlines()
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("LOAD"):
            continue
        # On 64-bit ELF, `llvm-readelf -l` may emit LOAD on a single line (with --wide)
        # or split across 2 lines where alignment is the final hex token on the next line.
        tokens = stripped.split()
        hex_tokens = [t for t in tokens if t.startswith("0x")]
        if len(hex_tokens) >= 6:
            aligns.append(int(hex_tokens[-1], 16))
        elif idx + 1 < len(lines):
            next_tokens = lines[idx + 1].strip().split()
            next_hex = [t for t in next_tokens if t.startswith("0x")]
            if next_hex:
                aligns.append(int(next_hex[-1], 16))
    return aligns


def check_and16_alignment(
    apk_path: Path,
    zf: zipfile.ZipFile,
    llvm_readelf: Path | None,
    extracted_rust_so: Path | None,
) -> CheckResult:
    failures: list[str] = []
    so_entries = [i for i in zf.infolist() if i.filename.startswith("lib/") and i.filename.endswith(".so")]

    pt_load_aligns: list[str] = []
    if extracted_rust_so is None:
        failures.append(f"{REQUIRED_SO_PATH} not extracted")
    elif llvm_readelf is None:
        failures.append("llvm-readelf not found (cannot verify 16 KB PT_LOAD alignment)")
    else:
        proc = _run_cmd([str(llvm_readelf), "-l", "--wide", str(extracted_rust_so)])
        if proc.returncode != 0:
            failures.append(f"llvm-readelf -l failed: {proc.stderr.strip()}")
        else:
            aligns = _parse_pt_load_alignments(proc.stdout)
            pt_load_aligns = [hex(a) for a in aligns]
            if not aligns:
                failures.append("no PT_LOAD program headers parsed from libopenmapzim_iroh.so")
            else:
                bad_aligns = [hex(a) for a in aligns if a < ELF_16KB_ALIGN]
                if bad_aligns:
                    failures.append(
                        f"libopenmapzim_iroh.so has PT_LOAD align < 0x4000: {bad_aligns} (all={pt_load_aligns})"
                    )

    zip_so_report: list[dict[str, Any]] = []
    for info in so_entries:
        stored = info.compress_type == zipfile.ZIP_STORED
        data_offset = _zip_entry_data_offset(apk_path, info)
        aligned_4k = (data_offset % ZIP_PAGE_ALIGN) == 0
        aligned_16k = (data_offset % ZIP_16KB_ALIGN) == 0
        zip_so_report.append(
            {
                "filename": info.filename,
                "compress_type": info.compress_type,
                "zip_stored": stored,
                "data_offset": data_offset,
                "aligned_4096": aligned_4k,
                "aligned_16384": aligned_16k,
            }
        )
        if not stored:
            failures.append(f"{info.filename} is compressed (compress_type={info.compress_type}, expected ZIP_STORED=0)")
        if not aligned_4k:
            failures.append(f"{info.filename} ZIP data offset {data_offset} is not 4096-byte aligned")

    ok = not failures
    all_16k_zip = all(r["aligned_16384"] for r in zip_so_report) if zip_so_report else False
    detail = (
        f"PT_LOAD={pt_load_aligns} (>=0x4000); all {len(zip_so_report)} .so ZIP_STORED & "
        f"{'16384B' if all_16k_zip else '4096B'}-aligned"
        if ok
        else "; ".join(failures)
    )
    return CheckResult(
        gate="AND-16",
        name="16 KB ELF PT_LOAD alignment & APK ZIP_STORED alignment",
        status="PASS" if ok else "FAIL",
        detail=detail,
        metrics={
            "pt_load_alignments": pt_load_aligns,
            "zip_so_entries": zip_so_report,
        },
    )


def _extract_xmltree_attr(xmltree: str, element_name: str, attr_name: str) -> str | None:
    """Return raw attribute value line for first matching element + attribute in `aapt2 dump xmltree` output."""
    in_elem = False
    elem_re = re.compile(rf"^(\s*)E:\s+{re.escape(element_name)}\b")
    attr_re = re.compile(rf"^\s*A:\s+(?:[^\s=()]+:)?{re.escape(attr_name)}(?:\(0x[0-9a-fA-F]+\))?=(.+)$")

    for line in xmltree.splitlines():
        if not in_elem:
            if elem_re.match(line):
                in_elem = True
            continue
        stripped = line.lstrip()
        if stripped.startswith(("E:", "N:")):
            # Attributes always appear before nested or sibling elements in aapt2 xmltree output.
            in_elem = False
            continue
        m_attr = attr_re.match(line)
        if m_attr:
            return m_attr.group(1).strip()
    return None


def _parse_network_security_xmltree(xmltree: str) -> tuple[bool | None, list[str]]:
    """Parse base-config cleartextTrafficPermitted and all <domain> strings from aapt2 xmltree output."""
    base_cleartext: bool | None = None
    domains: list[str] = []

    raw_base = _extract_xmltree_attr(xmltree, "base-config", "cleartextTrafficPermitted")
    if raw_base is not None:
        if "0x0" in raw_base or "false" in raw_base.lower():
            base_cleartext = False
        elif "0xffffffff" in raw_base.lower() or "0x1" in raw_base or "true" in raw_base.lower():
            base_cleartext = True

    in_domain = False
    domain_indent = -1
    for line in xmltree.splitlines():
        m_dom = re.match(r"^(\s*)E:\s+domain\b", line)
        if m_dom:
            in_domain = True
            domain_indent = len(m_dom.group(1))
            continue
        if in_domain:
            stripped = line.lstrip()
            indent = len(line) - len(stripped)
            if stripped.startswith(("E:", "N:")) and indent <= domain_indent:
                in_domain = False
                continue
            m_text = re.match(r"""^\s*T:\s+['"]([^'"]+)['"]""", line)
            if m_text:
                domains.append(m_text.group(1).strip())
    return base_cleartext, domains


def _scan_dex_forbidden_classes(
    apk_path: Path,
    zf: zipfile.ZipFile,
    dexdump: Path | None,
) -> tuple[list[str], str]:
    """Return (forbidden_classes_found, scan_method)."""
    found: set[str] = set()
    if dexdump is not None:
        proc = _run_cmd([str(dexdump), "-f", str(apk_path)])
        if proc.returncode == 0:
            # dexdump -f prints headers only; run plain dexdump with class descriptor filtering on extracted dex files
            with tempfile.TemporaryDirectory(prefix="nosignal_dex_") as td:
                dex_files = [n for n in zf.namelist() if re.fullmatch(r"classes\d*\.dex", n)]
                for dex_name in dex_files:
                    dex_path = Path(td) / dex_name
                    dex_path.write_bytes(zf.read(dex_name))
                    dproc = _run_cmd([str(dexdump), str(dex_path)])
                    for line in dproc.stdout.splitlines():
                        if "Class descriptor" in line:
                            m = re.search(r"'([^']+)'", line)
                            if m:
                                desc = m.group(1)
                                if any(desc.startswith(pfx) for pfx in FORBIDDEN_DEX_PREFIXES):
                                    found.add(desc)
            return sorted(found), "dexdump"

    # Fallback: scan raw DEX class descriptor strings directly in classes*.dex
    raw_pat = re.compile(rb"L(?:com/google/android/gms|com/google/mlkit|com/google/firebase)/[A-Za-z0-9_/$]+;")
    for name in zf.namelist():
        if re.fullmatch(r"classes\d*\.dex", name):
            blob = zf.read(name)
            for match in raw_pat.findall(blob):
                found.add(match.decode("ascii", errors="replace"))
    return sorted(found), "raw-dex-scan"


def check_and17_manifest_and_dex(
    apk_path: Path,
    zf: zipfile.ZipFile,
    aapt2: Path | None,
    dexdump: Path | None,
    *,
    allow_debuggable: bool,
) -> CheckResult:
    failures: list[str] = []
    metrics: dict[str, Any] = {}

    if aapt2 is None:
        return CheckResult(
            gate="AND-17",
            name="Manifest, permissions, network security & zero Play Services",
            status="FAIL",
            detail="aapt2 not found under ANDROID_HOME/build-tools",
        )

    # 1. aapt2 dump badging
    badging_proc = _run_cmd([str(aapt2), "dump", "badging", str(apk_path)])
    if badging_proc.returncode != 0:
        failures.append(f"aapt2 dump badging failed: {badging_proc.stderr.strip()}")
    else:
        badging = badging_proc.stdout
        m_pkg = re.search(r"package:\s+name='([^']+)'", badging)
        pkg = m_pkg.group(1) if m_pkg else None
        m_min = re.search(r"sdkVersion:'(\d+)'", badging)
        min_sdk = int(m_min.group(1)) if m_min else None
        m_tgt = re.search(r"targetSdkVersion:'(\d+)'", badging)
        target_sdk = int(m_tgt.group(1)) if m_tgt else None
        metrics.update({"package": pkg, "min_sdk": min_sdk, "target_sdk": target_sdk})

        if pkg != EXPECTED_PACKAGE:
            failures.append(f"package={pkg!r}, expected {EXPECTED_PACKAGE!r}")
        if min_sdk is None or min_sdk < MIN_SDK_FLOOR:
            failures.append(f"minSdkVersion={min_sdk}, expected >= {MIN_SDK_FLOOR}")
        if target_sdk != EXPECTED_TARGET_SDK:
            failures.append(f"targetSdkVersion={target_sdk}, expected == {EXPECTED_TARGET_SDK}")

    # 2. aapt2 dump permissions
    perm_proc = _run_cmd([str(aapt2), "dump", "permissions", str(apk_path)])
    if perm_proc.returncode != 0:
        failures.append(f"aapt2 dump permissions failed: {perm_proc.stderr.strip()}")
    else:
        perms = set(re.findall(r"uses-permission:\s+name='([^']+)'", perm_proc.stdout))
        missing_perms = [p for p in REQUIRED_PERMISSIONS if p not in perms]
        forbidden_perms = [p for p in FORBIDDEN_PERMISSIONS if p in perms]
        metrics["permissions_count"] = len(perms)
        metrics["missing_permissions"] = missing_perms
        metrics["forbidden_permissions"] = forbidden_perms
        if missing_perms:
            failures.append(f"missing required permissions: {missing_perms}")
        if forbidden_perms:
            failures.append(f"forbidden permissions declared: {forbidden_perms}")

    # 3. AndroidManifest.xml security attributes
    manifest_proc = _run_cmd([str(aapt2), "dump", "xmltree", str(apk_path), "--file", "AndroidManifest.xml"])
    if manifest_proc.returncode != 0:
        failures.append(f"aapt2 dump xmltree AndroidManifest.xml failed: {manifest_proc.stderr.strip()}")
    else:
        xmltree = manifest_proc.stdout
        allow_backup = _extract_xmltree_attr(xmltree, "application", "allowBackup")
        uses_cleartext = _extract_xmltree_attr(xmltree, "application", "usesCleartextTraffic")
        debuggable = _extract_xmltree_attr(xmltree, "application", "debuggable")
        metrics["allowBackup"] = allow_backup
        metrics["usesCleartextTraffic"] = uses_cleartext
        metrics["debuggable"] = debuggable

        if allow_backup is None or ("0x0" not in allow_backup and "false" not in allow_backup.lower()):
            failures.append(f"android:allowBackup must be false, got {allow_backup!r}")
        if uses_cleartext is None or ("0x0" not in uses_cleartext and "false" not in uses_cleartext.lower()):
            failures.append(f"android:usesCleartextTraffic must be false, got {uses_cleartext!r}")
        if not allow_debuggable and debuggable is not None:
            if "0xffffffff" in debuggable.lower() or "0x1" in debuggable or "true" in debuggable.lower():
                failures.append(f"release APK must not be debuggable (got {debuggable!r})")

    # 4. network_security_config.xml loopback-only verification
    nsc_candidates = [
        n
        for n in zf.namelist()
        if n == "res/xml/network_security_config.xml" or n.endswith("network_security_config.xml")
    ]
    if not nsc_candidates:
        # Resource shrinking / optimization may hash res/xml filenames (e.g. res/xml/xx.xml or res/xx.xml).
        # Inspect all compiled XML resources under res/ for network-security-config root tag.
        for cand in sorted(n for n in zf.namelist() if n.startswith("res/") and n.endswith(".xml")):
            probe = _run_cmd([str(aapt2), "dump", "xmltree", str(apk_path), "--file", cand])
            if probe.returncode == 0 and "E: network-security-config" in probe.stdout:
                nsc_candidates.append(cand)
                break

    if not nsc_candidates:
        failures.append("network_security_config.xml not found in APK resources")
    else:
        nsc_path = nsc_candidates[0]
        nsc_proc = _run_cmd([str(aapt2), "dump", "xmltree", str(apk_path), "--file", nsc_path])
        if nsc_proc.returncode != 0:
            failures.append(f"aapt2 dump xmltree {nsc_path} failed: {nsc_proc.stderr.strip()}")
        else:
            base_clear, domains = _parse_network_security_xmltree(nsc_proc.stdout)
            non_loopback = [d for d in domains if d not in ALLOWED_CLEARTEXT_DOMAINS]
            metrics["network_security_config"] = {
                "resource": nsc_path,
                "base_cleartext_permitted": base_clear,
                "domains": domains,
            }
            if base_clear is not False:
                failures.append(f"network_security_config base-config cleartextTrafficPermitted must be false, got {base_clear!r}")
            if not domains or "127.0.0.1" not in domains:
                failures.append(f"network_security_config must allow loopback 127.0.0.1, got {domains}")
            if non_loopback:
                failures.append(f"network_security_config contains non-loopback cleartext domains: {non_loopback}")

    # 5. Zero Google Play Services / MLKit / Firebase classes in DEX
    forbidden_dex, dex_method = _scan_dex_forbidden_classes(apk_path, zf, dexdump)
    metrics["dex_scan_method"] = dex_method
    metrics["forbidden_dex_classes"] = forbidden_dex[:20]
    if forbidden_dex:
        failures.append(f"forbidden Play Services/MLKit/Firebase DEX classes ({len(forbidden_dex)}): {forbidden_dex[:5]}")

    ok = not failures
    detail = (
        f"pkg={metrics.get('package')} minSdk={metrics.get('min_sdk')} targetSdk={metrics.get('target_sdk')}; "
        f"perms OK; loopback-only NSC; 0 GMS/MLKit/Firebase classes ({dex_method})"
        if ok
        else "; ".join(failures)
    )
    return CheckResult(
        gate="AND-17",
        name="Manifest, permissions, network security & zero Play Services",
        status="PASS" if ok else "FAIL",
        detail=detail,
        metrics=metrics,
    )


def check_and18_offline_assets(zf: zipfile.ZipFile, flavor: str) -> CheckResult:
    names = set(zf.namelist())
    failures: list[str] = []

    index_path = "assets/public/index.html"
    pmtiles_candidates = [n for n in names if n.startswith("assets/public/") and n.endswith("overview_z0_6.pmtiles")]
    gaz_candidates = [n for n in names if n.startswith("assets/public/") and n.endswith("us_gazetteer.json")]

    if index_path not in names:
        failures.append(f"missing {index_path}")
    if not pmtiles_candidates:
        failures.append("missing assets/public/**/overview_z0_6.pmtiles")
    else:
        pm_raw = zf.read(pmtiles_candidates[0])
        if not pm_raw.startswith(b"PMTiles\x03"):
            failures.append(f"{pmtiles_candidates[0]} has invalid PMTiles v3 magic header")
    if not gaz_candidates:
        failures.append("missing assets/public/**/us_gazetteer.json")
    else:
        try:
            gaz = json.loads(zf.read(gaz_candidates[0]).decode("utf-8"))
            if not isinstance(gaz, dict) or not gaz.get("entries"):
                failures.append(f"{gaz_candidates[0]} missing entries array")
        except Exception as exc:
            failures.append(f"invalid JSON in {gaz_candidates[0]}: {exc}")

    bundled_basemap_metrics: dict[str, Any] | None = None
    matched_basemap_asset: str | None = None
    if flavor == "withWorldBasemap":
        matched_basemap_asset = next((p for p in BUNDLED_WORLD_BASEMAP_ASSETS if p in names), None)
        if matched_basemap_asset is None:
            expected_list = " or ".join(BUNDLED_WORLD_BASEMAP_ASSETS)
            failures.append(f"withWorldBasemap flavor missing bundled world basemap ({expected_list})")
        else:
            info = zf.getinfo(matched_basemap_asset)
            with zf.open(matched_basemap_asset, "r") as fh:
                magic = fh.read(4)
            valid_magic = magic == OPENZIM_MAGIC
            is_stored = info.compress_type == zipfile.ZIP_STORED
            bundled_basemap_metrics = {
                "path": matched_basemap_asset,
                "size_bytes": info.file_size,
                "size_mb": round(info.file_size / 1_000_000.0, 3),
                "zip_stored": is_stored,
                "valid_openzim_magic": valid_magic,
            }
            if info.file_size <= 0:
                failures.append(f"{matched_basemap_asset} is empty")
            if not valid_magic:
                failures.append(
                    f"{matched_basemap_asset} has invalid OpenZIM magic {magic!r} (expected {OPENZIM_MAGIC!r})"
                )
            if not is_stored:
                failures.append(
                    f"{matched_basemap_asset} is compressed (compress_type={info.compress_type}, expected ZIP_STORED=0)"
                )
    elif flavor == "standard":
        stray_bundled = sorted(n for n in names if n.startswith("assets/bundled_zims/") and n.endswith(".zim"))
        if stray_bundled:
            failures.append(f"standard flavor unexpectedly bundles world basemap assets: {stray_bundled}")

    cdn_hits: list[str] = []
    ext_asset_hits: list[str] = []
    scanned_count = 0
    for name in sorted(names):
        if not name.startswith("assets/public/"):
            continue
        suffix = Path(name).suffix.lower()
        if suffix not in {".html", ".htm", ".js", ".mjs", ".css"}:
            continue
        scanned_count += 1
        text = zf.read(name).decode("utf-8", errors="ignore")
        lowered = text.lower()
        for host in FORBIDDEN_CDN_HOSTS:
            if host in lowered:
                cdn_hits.append(f"{name}:{host}")
        if suffix in {".html", ".htm"}:
            for url in _HTML_EXT_ASSET_RE.findall(text):
                ext_asset_hits.append(f"{name}:{url}")
        if suffix in {".html", ".htm", ".css"}:
            for url in _CSS_EXT_URL_RE.findall(text):
                ext_asset_hits.append(f"{name}:{url}")

    if cdn_hits:
        failures.append(f"forbidden external CDN URLs found: {cdn_hits[:8]}")
    if ext_asset_hits:
        failures.append(f"external HTML/CSS asset URLs found: {ext_asset_hits[:8]}")

    ok = not failures
    basemap_note = ""
    if bundled_basemap_metrics is not None and bundled_basemap_metrics.get("valid_openzim_magic"):
        basemap_note = (
            f"; {bundled_basemap_metrics['path']} "
            f"({bundled_basemap_metrics['size_mb']:.2f} MB, ZIM\\x04, ZIP_STORED)"
        )
    detail = (
        f"index.html + overview_z0_6.pmtiles + us_gazetteer.json present{basemap_note}; "
        f"scanned {scanned_count} web assets, 0 external CDN/font URLs"
        if ok
        else "; ".join(failures)
    )
    return CheckResult(
        gate="AND-18",
        name="Bundled offline assets & zero external CDN URLs",
        status="PASS" if ok else "FAIL",
        detail=detail,
        metrics={
            "pmtiles": pmtiles_candidates,
            "gazetteer": gaz_candidates,
            "bundled_world_basemap": bundled_basemap_metrics,
            "scanned_web_assets": scanned_count,
            "cdn_hits": cdn_hits,
            "ext_asset_hits": ext_asset_hits,
        },
    )


def check_and19_signature(
    apk_path: Path,
    apksigner: Path | None,
    *,
    require_signed: bool,
) -> CheckResult:
    if apksigner is None:
        return CheckResult(
            gate="AND-19",
            name="APK Signature Scheme v2/v3 verification",
            status="FAIL" if require_signed else "SKIP",
            detail="apksigner not found under ANDROID_HOME/build-tools",
        )

    proc = _run_cmd(
        [str(apksigner), "verify", "--verbose", "--print-certs", str(apk_path)],
        env=_java_env(),
    )
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    v2_ok = "Verified using v2 scheme (APK Signature Scheme v2): true" in combined
    v3_ok = "Verified using v3 scheme (APK Signature Scheme v3): true" in combined

    cert_dn = None
    cert_sha256 = None
    for line in combined.splitlines():
        if "Signer #1 certificate DN:" in line:
            cert_dn = line.split("Signer #1 certificate DN:", 1)[1].strip()
        elif "Signer #1 certificate SHA-256 digest:" in line:
            cert_sha256 = line.split("Signer #1 certificate SHA-256 digest:", 1)[1].strip()

    if proc.returncode == 0 and (v2_ok or v3_ok):
        return CheckResult(
            gate="AND-19",
            name="APK Signature Scheme v2/v3 verification",
            status="PASS",
            detail=f"verified (v2={v2_ok}, v3={v3_ok}, sha256={cert_sha256 or 'n/a'})",
            metrics={"v2": v2_ok, "v3": v3_ok, "cert_dn": cert_dn, "cert_sha256": cert_sha256},
        )

    if not require_signed and ("DOES NOT VERIFY" in combined or "No JAR signatures" in combined or "Missing APK Signature" in combined):
        return CheckResult(
            gate="AND-19",
            name="APK Signature Scheme v2/v3 verification",
            status="SKIP",
            detail="APK is unsigned (pass --require-signed to enforce v2/v3 signature)",
            metrics={"v2": v2_ok, "v3": v3_ok},
        )

    snippet = combined.splitlines()[0] if combined else f"exit={proc.returncode}"
    return CheckResult(
        gate="AND-19",
        name="APK Signature Scheme v2/v3 verification",
        status="FAIL",
        detail=f"apksigner verification failed: {snippet}",
        metrics={"v2": v2_ok, "v3": v3_ok, "output": combined[:1000]},
    )


def _print_table(apk_path: Path, results: list[CheckResult]) -> None:
    print(f"\nNoSignalMaps Android APK Audit — {apk_path}")
    print("=" * 96)
    print(f"{'GATE':<8} {'STATUS':<6} {'CHECK':<46} DETAILS")
    print("-" * 96)
    for r in results:
        print(f"{r.gate:<8} {r.status:<6} {r.name:<46} {r.detail}")
    print("=" * 96)
    failed = [r for r in results if r.status == "FAIL"]
    skipped = [r for r in results if r.status == "SKIP"]
    passed = [r for r in results if r.status == "PASS"]
    verdict = "PASS" if not failed else "FAIL"
    print(f"VERDICT: {verdict} ({len(passed)} passed, {len(failed)} failed, {len(skipped)} skipped)\n")


def audit_apk(
    apk_path: Path,
    *,
    flavor: str = "auto",
    max_apk_mb: float | None = None,
    max_so_mb: float = DEFAULT_MAX_SO_MB,
    require_signed: bool = False,
    allow_debuggable: bool = False,
    android_home_override: str | None = None,
    ndk_home_override: str | None = None,
) -> tuple[bool, dict[str, Any], list[CheckResult]]:
    resolved_flavor = _infer_flavor(apk_path, flavor)
    effective_max_apk_mb = (
        max_apk_mb
        if max_apk_mb is not None
        else (DEFAULT_MAX_APK_MB_WORLD if resolved_flavor == "withWorldBasemap" else DEFAULT_MAX_APK_MB_STANDARD)
    )

    android_home = _detect_android_home(android_home_override)
    ndk_home = _detect_ndk_home(android_home, ndk_home_override)
    aapt2 = _find_build_tool(android_home, "aapt2")
    dexdump = _find_build_tool(android_home, "dexdump")
    apksigner = _find_build_tool(android_home, "apksigner")
    llvm_readelf = _find_llvm_readelf(ndk_home)

    results: list[CheckResult] = []
    and14, sha256, size_bytes = check_and14_apk_size(apk_path, effective_max_apk_mb, resolved_flavor)
    results.append(and14)

    if apk_path.is_file() and zipfile.is_zipfile(apk_path):
        with zipfile.ZipFile(apk_path, "r") as zf, tempfile.TemporaryDirectory(prefix="nosignal_apk_audit_") as td:
            extracted_rust_so: Path | None = None
            if REQUIRED_SO_PATH in zf.namelist():
                extracted_rust_so = Path(td) / "libopenmapzim_iroh.so"
                extracted_rust_so.write_bytes(zf.read(REQUIRED_SO_PATH))

            results.append(check_and15_native_hygiene(zf, max_so_mb, llvm_readelf, extracted_rust_so))
            results.append(check_and16_alignment(apk_path, zf, llvm_readelf, extracted_rust_so))
            results.append(
                check_and17_manifest_and_dex(
                    apk_path,
                    zf,
                    aapt2,
                    dexdump,
                    allow_debuggable=allow_debuggable,
                )
            )
            results.append(check_and18_offline_assets(zf, resolved_flavor))
            results.append(check_and19_signature(apk_path, apksigner, require_signed=require_signed))

    passed = all(r.status != "FAIL" for r in results)
    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "apk_path": str(apk_path.resolve()) if apk_path.exists() else str(apk_path),
        "flavor": resolved_flavor,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "passed": passed,
        "tools": {
            "android_home": str(android_home),
            "ndk_home": str(ndk_home) if ndk_home else None,
            "aapt2": str(aapt2) if aapt2 else None,
            "dexdump": str(dexdump) if dexdump else None,
            "apksigner": str(apksigner) if apksigner else None,
            "llvm_readelf": str(llvm_readelf) if llvm_readelf else None,
        },
        "checks": [asdict(r) for r in results],
    }
    return passed, report, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Static Android APK audit for NoSignalMaps & NoSignalMesh (AND-14 through AND-19)."
    )
    parser.add_argument("apk_pos", nargs="?", type=Path, help="Path to the Android APK file to audit.")
    parser.add_argument("--apk", dest="apk_opt", type=Path, help="Path to the Android APK file to audit.")
    parser.add_argument(
        "--flavor",
        choices=("auto", "standard", "withWorldBasemap"),
        default="auto",
        help="APK product flavor for size/asset expectations (default: auto).",
    )
    parser.add_argument(
        "--max-apk-mb",
        type=float,
        default=None,
        help="Override maximum APK size in decimal MB (default: 22 for standard, 32 for withWorldBasemap).",
    )
    parser.add_argument(
        "--max-so-mb",
        type=float,
        default=DEFAULT_MAX_SO_MB,
        help=f"Maximum libopenmapzim_iroh.so size in decimal MB (default: {DEFAULT_MAX_SO_MB}).",
    )
    parser.add_argument(
        "--require-signed",
        action="store_true",
        help="Fail if APK Signature Scheme v2/v3 verification does not pass.",
    )
    parser.add_argument(
        "--allow-debuggable",
        action="store_true",
        help="Allow android:debuggable=true (for inspecting debug APKs).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write the JSON audit report (nosignal.android-apk-audit.v1).",
    )
    parser.add_argument("--android-home", default=None, help="Override ANDROID_HOME path.")
    parser.add_argument("--ndk-home", default=None, help="Override ANDROID_NDK_HOME path.")
    args = parser.parse_args(argv)

    apk_path = args.apk_opt or args.apk_pos
    if apk_path is None:
        parser.error("Provide an APK path via --apk <path> or positional argument.")

    passed, report, results = audit_apk(
        apk_path,
        flavor=args.flavor,
        max_apk_mb=args.max_apk_mb,
        max_so_mb=args.max_so_mb,
        require_signed=args.require_signed,
        allow_debuggable=args.allow_debuggable,
        android_home_override=args.android_home,
        ndk_home_override=args.ndk_home,
    )
    _print_table(apk_path, results)

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote JSON report: {args.json_out}")

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
