"""Automated Android Emulator Offline E2E QA Suite for NoSignalMaps & NoSignalMesh (AND-21..AND-24).

Runs against an `arm64-v8a` Android emulator (default AVD: `Pixel_7_Pro_API35_Play`),
enforces strict Airplane Mode (Wi-Fi & cellular disabled), installs the built APK,
and verifies:
  AND-21  Cold launch in strict offline mode, >= 10s crash-free stability (zero
          FATAL EXCEPTION / UnsatisfiedLinkError / ANR), Rust `libopenmapzim_iroh.so`
          loaded and `MobileLoopbackServer` listening on `127.0.0.1`, no blocking
          permission modal on startup, and emulator screenshot capture.
  AND-22  Real minimal OpenZIM 6.2 `.zim` + `.zim.idx` generation & `adb push` into
          `/sdcard/Android/data/org.nosignalmaps.app/files/zims/`, offline discovery
          via Rust loopback `/api/catalog.json`, HTTP 200 & HTTP 206 byte-exact tile
          serving, and `personal_tracks.zim` privacy isolation.
  AND-23  Zero outbound non-loopback sockets in Airplane Mode and fail-closed `401`/`403`
          on loopback `/api/control/*` without the ephemeral bearer token.
  AND-24  Mock GNSS fix injection (`adb emu geo fix`) and Total PSS memory budget
          `<= 380,000 KB` (`<= 380 MB`).

Invocation:
  # Via pytest (auto-discovers built APK & boots Pixel_7_Pro_API35_Play if none running):
  pytest tests/test_android_emulator_e2e.py -v

  # With explicit APK / AVD / env vars:
  NOSIGNAL_ANDROID_APK=/path/to/app-standard-release.apk NOSIGNAL_BOOT_EMULATOR=1 \
      pytest tests/test_android_emulator_e2e.py -v

  # Or directly as a CLI script supporting --apk and --boot-emulator:
  python3 tests/test_android_emulator_e2e.py --apk /path/to/app-standard-release.apk --boot-emulator

  # Skip explicitly only when requested:
  NOSIGNAL_SKIP_EMULATOR_E2E=1 pytest tests/test_android_emulator_e2e.py -v
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator
import zipfile
import zlib

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ANDROID_APK_DIR = REPO_ROOT / "apps" / "mobile-companion" / "android" / "app" / "build" / "outputs" / "apk"

PACKAGE_NAME = "org.nosignalmaps.app"
MAIN_ACTIVITY = f"{PACKAGE_NAME}/.MainActivity"
REMOTE_ZIMS_DIR = f"/sdcard/Android/data/{PACKAGE_NAME}/files/zims"
PREFERRED_QA_AVD = "NoSignal_QA_API35_arm64"
DEFAULT_AVD = "Pixel_7_Pro_API35_Play"
DEFAULT_SCREENSHOT_PATH = Path(
    os.environ.get(
        "NOSIGNAL_E2E_SCREENSHOT",
        str(Path(tempfile.gettempdir()) / "android_emulator_offline.png"),
    )
)

MAX_TOTAL_PSS_KB = 380_000
STABILITY_HOLD_SECONDS = 10.0
BOOT_TIMEOUT_SECONDS = 180.0


# ---------------------------------------------------------------------------
# Pure-Python OpenZIM 6.2 & .zim.idx Generator (parity with Rust write_minimal_zim)
# ---------------------------------------------------------------------------


def _make_minimal_png_1x1(rgb: tuple[int, int, int] = (94, 194, 150)) -> bytes:
    """Create a valid 1x1 RGB PNG byte payload with zero external dependencies."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = bytes([0, rgb[0], rgb[1], rgb[2]])
    idat = zlib.compress(raw_scanline)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def build_synthetic_openzim_6_2(
    out_path: Path,
    *,
    name: str,
    title: str,
    region: str,
    bounds: list[float],
    tiles: dict[str, bytes],
    description: str = "Synthetic offline E2E test archive",
) -> Path:
    """Write a structurally valid OpenZIM 6.2 archive (`ZIM\\x04`, uncompressed cluster, MD5 checksum).

    Matches `rust/openmapzim-iroh/src/remote_range.rs::write_minimal_zim` and is readable by
    both Rust `zim_reader::ZimArchive` and `libzim.reader.Archive`.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)

    entries: list[tuple[int, str, str, str, bytes]] = []
    seen: set[tuple[int, str]] = set()

    def _add(ns: str, url: str, entry_title: str, mime: str, payload: bytes) -> None:
        key = (ord(ns), url)
        if key not in seen:
            seen.add(key)
            entries.append((ord(ns), url, entry_title, mime, payload))

    # Required M/ metadata entries
    _add("M", "Creator", "", "text/plain", b"NoSignalMaps E2E")
    _add("M", "Date", "", "text/plain", b"2026-12-23")
    _add("M", "Description", "", "text/plain", description.encode("utf-8"))
    _add("M", "Language", "", "text/plain", b"eng")
    _add("M", "Name", "", "text/plain", name.encode("utf-8"))
    _add("M", "Publisher", "", "text/plain", b"NoSignalMaps")
    _add("M", "Title", "", "text/plain", title.encode("utf-8"))

    # C/index.html + C/map-config.json
    stub_html = (
        f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title></head>"
        f"<body><h1>{title}</h1><p>{description}</p></body></html>"
    ).encode("utf-8")
    _add("C", "index.html", title, "text/html", stub_html)

    map_config = {
        "schema": "openmapzim.map-config.v1",
        "dataOnly": True,
        "region": region,
        "title": title,
        "bounds": bounds,
        "tileCount": len(tiles),
        "layerKind": "terrain",
        "tiers": ["standard"],
        "tierZooms": {"standard": [8, 13]},
    }
    _add("C", "map-config.json", "", "application/json", json.dumps(map_config).encode("utf-8"))

    for rel_path, payload in tiles.items():
        clean = rel_path.lstrip("/")
        if clean.endswith(".png"):
            mime = "image/png"
        elif clean.endswith(".webp"):
            mime = "image/webp"
        elif clean.endswith(".json"):
            mime = "application/json"
        else:
            mime = "application/octet-stream"
        _add("C", clean, "", mime, payload)

    # Sort lexicographically by (namespace_byte, url_bytes) for urlPtrPos invariant
    entries.sort(key=lambda e: (e[0], e[1].encode("utf-8")))

    mime_list = sorted({e[3] for e in entries})
    mime_to_idx = {m: idx for idx, m in enumerate(mime_list)}
    mime_blob = b"".join(m.encode("utf-8") + b"\x00" for m in mime_list) + b"\x00"

    entry_count = len(entries)
    mime_list_pos = 80
    dir_start_pos = mime_list_pos + len(mime_blob)

    dir_records: list[bytes] = []
    dir_offsets: list[int] = []
    cursor = dir_start_pos
    for blob_idx, (ns_byte, url, entry_title, mime, _payload) in enumerate(entries):
        dir_offsets.append(cursor)
        rec = bytearray()
        rec.extend(struct.pack("<HBBIII", mime_to_idx[mime], 0, ns_byte, 0, 0, blob_idx))
        rec.extend(url.encode("utf-8") + b"\x00")
        rec.extend(entry_title.encode("utf-8") + b"\x00")
        cursor += len(rec)
        dir_records.append(bytes(rec))

    url_ptr_pos = cursor
    title_ptr_pos = url_ptr_pos + entry_count * 8
    cluster_ptr_pos = title_ptr_pos + entry_count * 4
    cluster_pos = cluster_ptr_pos + 8  # 1 cluster

    cluster_table_bytes = (entry_count + 1) * 4
    total_payload_bytes = sum(len(e[4]) for e in entries)
    checksum_pos = cluster_pos + 1 + cluster_table_bytes + total_payload_bytes

    title_indices = sorted(
        range(entry_count),
        key=lambda i: (
            entries[i][0],
            (entries[i][2] or entries[i][1]).encode("utf-8"),
        ),
    )

    main_page_idx = next(
        (i for i, e in enumerate(entries) if e[0] == ord("C") and e[1] == "index.html"),
        0xFFFFFFFF,
    )
    uuid_bytes = hashlib.sha256(f"{name}:2026-12-23:{entry_count}".encode("utf-8")).digest()[:16]

    buf = bytearray()
    # 80-byte OpenZIM 6.2 header
    buf.extend(b"ZIM\x04")
    buf.extend(struct.pack("<HH", 6, 2))
    buf.extend(uuid_bytes)
    buf.extend(struct.pack("<II", entry_count, 1))
    buf.extend(struct.pack("<QQQQ", url_ptr_pos, title_ptr_pos, cluster_ptr_pos, mime_list_pos))
    buf.extend(struct.pack("<II", main_page_idx, 0xFFFFFFFF))
    buf.extend(struct.pack("<Q", checksum_pos))
    assert len(buf) == 80

    buf.extend(mime_blob)
    for rec in dir_records:
        buf.extend(rec)
    for off in dir_offsets:
        buf.extend(struct.pack("<Q", off))
    for idx in title_indices:
        buf.extend(struct.pack("<I", idx))
    buf.extend(struct.pack("<Q", cluster_pos))
    assert len(buf) == cluster_pos

    # Cluster 0: uncompressed (0x00), 32-bit offsets
    buf.append(0x00)
    rel_off = cluster_table_bytes
    for e in entries:
        buf.extend(struct.pack("<I", rel_off))
        rel_off += len(e[4])
    buf.extend(struct.pack("<I", rel_off))
    for e in entries:
        buf.extend(e[4])
    assert len(buf) == checksum_pos

    md5_digest = hashlib.md5(buf).digest()
    buf.extend(md5_digest)
    out_path.write_bytes(bytes(buf))
    return out_path


def write_synthetic_zim_idx(
    zim_path: Path,
    *,
    region: str,
    title: str,
    bounds: list[float],
    tile_count: int,
) -> Path:
    idx_path = Path(f"{zim_path}.idx")
    idx_payload = {
        "format": "terrazim.zim-idx.v1",
        "region": region,
        "title": title,
        "bounds": bounds,
        "tile_count": tile_count,
        "tiers": {"standard": {"min_zoom": 8, "max_zoom": 13}},
    }
    idx_path.write_text(json.dumps(idx_payload, indent=2), encoding="utf-8")
    return idx_path


# ---------------------------------------------------------------------------
# SDK / ADB / Emulator Helpers
# ---------------------------------------------------------------------------


def _detect_android_sdk() -> Path:
    for cand in (
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        str(Path.home() / "Library" / "Android" / "sdk"),
        str(Path.home() / "Android" / "Sdk"),
    ):
        if cand and Path(cand).is_dir():
            return Path(cand)
    return Path.home() / "Library" / "Android" / "sdk"


def _find_sdk_binary(sdk: Path, rel_subpath: str, name: str) -> Path | None:
    direct = sdk / rel_subpath
    if direct.is_file():
        return direct
    found = shutil.which(name)
    return Path(found) if found else None


def _resolve_apk_path() -> Path | None:
    env_apk = os.environ.get("NOSIGNAL_ANDROID_APK")
    if env_apk:
        return Path(env_apk).expanduser()
    candidates = [
        ANDROID_APK_DIR / "withWorldBasemap" / "release" / "app-withWorldBasemap-release.apk",
        ANDROID_APK_DIR / "standard" / "release" / "app-standard-release.apk",
        ANDROID_APK_DIR / "withWorldBasemap" / "debug" / "app-withWorldBasemap-debug.apk",
        ANDROID_APK_DIR / "standard" / "debug" / "app-standard-debug.apk",
        ANDROID_APK_DIR / "release" / "app-release.apk",
        ANDROID_APK_DIR / "debug" / "app-debug.apk",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _apk_has_bundled_world_basemap(apk_path: Path) -> bool:
    if not apk_path.is_file() or not zipfile.is_zipfile(apk_path):
        return False
    try:
        with zipfile.ZipFile(apk_path, "r") as zf:
            return "assets/bundled_zims/openmapzim_world_base.zim" in zf.namelist()
    except zipfile.BadZipFile:
        return False


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class EmulatorSession:
    adb: Path
    serial: str
    apk_path: Path
    screenshot_path: Path
    spawned_proc: subprocess.Popen[bytes] | None = None
    active_forwards: list[int] | None = None

    def run_adb(self, *args: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.adb), "-s", self.serial, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    def shell(self, cmd: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
        return self.run_adb("shell", cmd, timeout=timeout)

    def exec_out_bytes(self, *args: str, timeout: float = 30.0) -> bytes:
        proc = subprocess.run(
            [str(self.adb), "-s", self.serial, "exec-out", *args],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"adb exec-out {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'ignore')}")
        return proc.stdout

    def enable_strict_airplane_mode(self) -> None:
        self.shell("cmd connectivity airplane-mode enable")
        self.shell("settings put global airplane_mode_on 1")
        self.shell("am broadcast -a android.intent.action.AIRPLANE_MODE --ez state true")
        self.shell("svc wifi disable")
        self.shell("svc data disable")

    def disable_airplane_mode(self) -> None:
        self.shell("cmd connectivity airplane-mode disable")
        self.shell("settings put global airplane_mode_on 0")
        self.shell("svc wifi enable")

    def app_pid(self) -> int | None:
        proc = self.shell(f"pidof {PACKAGE_NAME}")
        out = proc.stdout.strip()
        if not out:
            return None
        try:
            return int(out.split()[0])
        except ValueError:
            return None

    def app_uid(self) -> int | None:
        proc = self.shell(f"dumpsys package {PACKAGE_NAME}")
        m = re.search(r"\b(?:userId|appId)=(\d+)\b", proc.stdout)
        return int(m.group(1)) if m else None

    def forward_loopback(self, remote_port: int) -> int:
        local_port = _free_local_port()
        proc = self.run_adb("forward", f"tcp:{local_port}", f"tcp:{remote_port}")
        if proc.returncode != 0:
            raise RuntimeError(f"adb forward failed: {proc.stderr.strip()}")
        if self.active_forwards is None:
            self.active_forwards = []
        self.active_forwards.append(local_port)
        return local_port

    def remove_forwards(self) -> None:
        if not self.active_forwards:
            return
        for lp in list(self.active_forwards):
            self.run_adb("forward", "--remove", f"tcp:{lp}")
        self.active_forwards.clear()

    def http_get_forwarded(
        self,
        local_port: int,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 5.0,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", local_port, timeout=timeout)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, body
        finally:
            conn.close()

    def discover_rust_loopback_port(self, logcat_text: str) -> tuple[int, int, dict[str, Any]]:
        """Discover the Rust MobileLoopbackServer port on `127.0.0.1` and verify `/api/health`.

        Returns `(remote_port, local_forwarded_port, health_json)`.
        """
        candidates: list[int] = []

        # Strategy 1: Parse logcat for `127.0.0.1:<port>`
        for m in re.finditer(r"127\.0\.0\.1:(\d{4,5})", logcat_text):
            port = int(m.group(1))
            if 1024 <= port <= 65535 and port not in candidates:
                candidates.append(port)

        # Strategy 2: Parse `/proc/net/tcp` for LISTEN (`0A`) sockets bound to 127.0.0.1 (`0100007F`)
        app_uid = self.app_uid()
        tcp_proc = self.shell("cat /proc/net/tcp")
        if tcp_proc.returncode == 0:
            for line in tcp_proc.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) < 8:
                    continue
                local_addr, state, uid_str = parts[1], parts[3], parts[7]
                if state != "0A":  # TCP_LISTEN
                    continue
                ip_hex, port_hex = local_addr.split(":", 1)
                if ip_hex.upper() != "0100007F":
                    continue
                port = int(port_hex, 16)
                if app_uid is not None and uid_str.isdigit() and int(uid_str) == app_uid:
                    if port not in candidates:
                        candidates.insert(0, port)
                elif 1024 <= port <= 65535 and port not in candidates:
                    candidates.append(port)

        # Strategy 3: Parse `ss -tln`
        ss_proc = self.shell("ss -tln")
        if ss_proc.returncode == 0:
            for m in re.finditer(r"127\.0\.0\.1:(\d{4,5})\b", ss_proc.stdout):
                port = int(m.group(1))
                if 1024 <= port <= 65535 and port not in candidates:
                    candidates.append(port)

        last_err: str | None = None
        for remote_port in candidates:
            local_port = self.forward_loopback(remote_port)
            try:
                status, _hdrs, body = self.http_get_forwarded(local_port, "/api/health", timeout=2.0)
                if status == 200:
                    data = json.loads(body.decode("utf-8"))
                    if data.get("ok") is True and (
                        data.get("engine") == "rust_openzim" or "archive_count" in data
                    ):
                        return remote_port, local_port, data
            except Exception as exc:
                last_err = f"port {remote_port}: {exc}"
        raise AssertionError(
            f"Could not verify Rust MobileLoopbackServer /api/health on 127.0.0.1 "
            f"(candidates={candidates}, last_err={last_err})"
        )

    def capture_screenshot(self, dest: Path | None = None) -> Path:
        target = dest or self.screenshot_path
        target.parent.mkdir(parents=True, exist_ok=True)
        png_bytes = self.exec_out_bytes("screencap", "-p")
        assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n"), "Captured screenshot is not a valid PNG"
        assert len(png_bytes) > 5_000, f"Captured screenshot unexpectedly small ({len(png_bytes)} B)"
        target.write_bytes(png_bytes)
        return target


def _list_online_devices(adb: Path) -> list[str]:
    proc = subprocess.run([str(adb), "devices"], capture_output=True, text=True, check=False)
    serials: list[str] = []
    for line in proc.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serials.append(parts[0])
    return serials


def _resolve_avd_name(emulator_bin: Path) -> str:
    """Resolve AVD name: explicit NOSIGNAL_ANDROID_AVD, else prefer NoSignal_QA_API35_arm64, else Pixel_7_Pro_API35_Play."""
    explicit = os.environ.get("NOSIGNAL_ANDROID_AVD", "").strip()
    if explicit:
        return explicit
    avd_check = subprocess.run([str(emulator_bin), "-list-avds"], capture_output=True, text=True, check=False)
    avds = [line.strip() for line in avd_check.stdout.splitlines() if line.strip()]
    if PREFERRED_QA_AVD in avds:
        return PREFERRED_QA_AVD
    if DEFAULT_AVD in avds:
        return DEFAULT_AVD
    return PREFERRED_QA_AVD


def _is_user0_running_locked(dumpsys_user_output: str) -> bool:
    """Return True if Android User 0 is stuck in Direct Boot (`RUNNING_LOCKED`)."""
    if re.search(r"User\s+0\s+State:\s*RUNNING_LOCKED\b", dumpsys_user_output):
        return True
    lines = dumpsys_user_output.splitlines()
    in_user0 = False
    for line in lines:
        if "UserInfo{0:" in line:
            in_user0 = True
            continue
        if in_user0:
            if "UserInfo{" in line:
                break
            if re.search(r"\bState:\s*RUNNING_LOCKED\b", line):
                return True
    return False


def _assert_user0_unlocked(session: EmulatorSession, *, wait_seconds: float = 10.0) -> None:
    """Fail with a clear diagnostic if User 0 is stuck in PIN-locked Direct Boot (`RUNNING_LOCKED`)."""
    deadline = time.monotonic() + wait_seconds
    last_out = ""
    while True:
        proc = session.shell("dumpsys user")
        last_out = proc.stdout
        if not _is_user0_running_locked(last_out):
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(1.5)
    raise AssertionError(
        f"Android emulator {session.serial} booted with User 0 State: RUNNING_LOCKED "
        f"(PIN-locked Direct Boot blocks non-directBootAware activities and /sdcard access). "
        f"Use an unlocked AVD such as {PREFERRED_QA_AVD!r} (set NOSIGNAL_ANDROID_AVD={PREFERRED_QA_AVD} "
        f"or unlock the running emulator before re-running)."
    )


def _boot_headless_emulator(adb: Path, emulator_bin: Path, avd_name: str) -> tuple[str, subprocess.Popen[bytes]]:
    before = set(_list_online_devices(adb))
    avd_check = subprocess.run([str(emulator_bin), "-list-avds"], capture_output=True, text=True, check=False)
    avds = [line.strip() for line in avd_check.stdout.splitlines() if line.strip()]
    if avd_name not in avds:
        raise RuntimeError(f"AVD {avd_name!r} not found (available AVDs: {avds})")

    proc = subprocess.Popen(
        [
            str(emulator_bin),
            "-avd",
            avd_name,
            "-no-window",
            "-no-audio",
            "-gpu",
            "swiftshader_indirect",
            "-no-snapshot-save",
            "-no-boot-anim",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    deadline = time.monotonic() + BOOT_TIMEOUT_SECONDS
    serial: str | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Headless emulator exited prematurely with code {proc.returncode}")
        current = _list_online_devices(adb)
        new_emulators = [s for s in current if s.startswith("emulator-") and s not in before]
        if new_emulators:
            serial = new_emulators[0]
            break
        time.sleep(1.5)

    if serial is None:
        proc.terminate()
        raise RuntimeError(f"Timed out waiting for headless AVD {avd_name!r} to register with adb")

    # Wait cleanly for sys.boot_completed == 1 and PackageManager service readiness
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Headless emulator {serial} crashed during boot (exit={proc.returncode})")
        boot = subprocess.run(
            [str(adb), "-s", serial, "shell", "getprop", "sys.boot_completed"],
            capture_output=True,
            text=True,
            check=False,
        )
        if boot.stdout.strip() == "1":
            pm = subprocess.run(
                [str(adb), "-s", serial, "shell", "pm", "path", "android"],
                capture_output=True,
                text=True,
                check=False,
            )
            if pm.returncode == 0 and "package:" in pm.stdout:
                # Dismiss keyguard / unlock screen for clean launch & screenshot
                subprocess.run([str(adb), "-s", serial, "shell", "wm", "dismiss-keyguard"], capture_output=True, check=False)
                subprocess.run([str(adb), "-s", serial, "shell", "input", "keyevent", "82"], capture_output=True, check=False)
                return serial, proc
        time.sleep(2.0)

    proc.terminate()
    raise RuntimeError(f"Timed out waiting for {serial} sys.boot_completed=1")


# ---------------------------------------------------------------------------
# Pytest Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def emulator_session() -> Iterator[EmulatorSession]:
    if os.environ.get("NOSIGNAL_SKIP_EMULATOR_E2E") == "1":
        pytest.skip("Explicitly skipped via NOSIGNAL_SKIP_EMULATOR_E2E=1")

    apk_path = _resolve_apk_path()
    assert apk_path is not None and apk_path.is_file(), (
        "Android APK not found. Build the APK first or pass NOSIGNAL_ANDROID_APK=/path/to/app.apk "
        "(set NOSIGNAL_SKIP_EMULATOR_E2E=1 to explicitly skip)."
    )

    sdk = _detect_android_sdk()
    adb = _find_sdk_binary(sdk, "platform-tools/adb", "adb")
    emulator_bin = _find_sdk_binary(sdk, "emulator/emulator", "emulator")
    assert adb is not None and adb.is_file(), f"adb not found under {sdk}/platform-tools or PATH"

    requested_serial = os.environ.get("NOSIGNAL_ADB_SERIAL")
    online = _list_online_devices(adb)
    spawned_proc: subprocess.Popen[bytes] | None = None
    serial: str | None = None

    if requested_serial:
        assert requested_serial in online, f"Requested NOSIGNAL_ADB_SERIAL={requested_serial} not online ({online})"
        serial = requested_serial
    else:
        emulators = [s for s in online if s.startswith("emulator-")]
        if emulators:
            serial = emulators[0]
        elif online:
            serial = online[0]
        else:
            boot_flag = os.environ.get("NOSIGNAL_BOOT_EMULATOR", "1")
            assert boot_flag != "0", (
                "No running Android emulator/device found and NOSIGNAL_BOOT_EMULATOR=0. "
                "Start an arm64-v8a emulator or set NOSIGNAL_BOOT_EMULATOR=1."
            )
            assert emulator_bin is not None and emulator_bin.is_file(), (
                f"Android emulator binary not found under {sdk}/emulator or PATH"
            )
            avd_name = _resolve_avd_name(emulator_bin)
            serial, spawned_proc = _boot_headless_emulator(adb, emulator_bin, avd_name)

    screenshot_path = Path(os.environ.get("NOSIGNAL_SCREENSHOT_OUT", str(DEFAULT_SCREENSHOT_PATH)))
    session = EmulatorSession(
        adb=adb,
        serial=serial,
        apk_path=apk_path,
        screenshot_path=screenshot_path,
        spawned_proc=spawned_proc,
        active_forwards=[],
    )

    try:
        # Verify User 0 is unlocked (not stuck in PIN-locked Direct Boot RUNNING_LOCKED)
        _assert_user0_unlocked(session)

        # Verify arm64-v8a ABI
        abi_proc = session.shell("getprop ro.product.cpu.abilist")
        assert "arm64-v8a" in abi_proc.stdout, (
            f"Target device {serial} does not support arm64-v8a (abilist={abi_proc.stdout.strip()!r})"
        )

        # Uninstall prior app state when testing withWorldBasemap so first-boot bundled ZIM
        # provisioning is verified on a genuinely fresh install with zero pre-existing files.
        if _apk_has_bundled_world_basemap(apk_path):
            session.run_adb("uninstall", PACKAGE_NAME, timeout=30.0)

        # Install APK (grant runtime permissions cleanly if supported)
        install_proc = session.run_adb("install", "-r", "-g", str(apk_path), timeout=90.0)
        if install_proc.returncode != 0:
            install_proc = session.run_adb("install", "-r", str(apk_path), timeout=90.0)
        assert install_proc.returncode == 0, (
            f"adb install failed for {apk_path}:\n{install_proc.stdout}\n{install_proc.stderr}"
        )

        # Remove any stale shell-owned zims/ directory before first launch so the app itself creates
        # Android/data/org.nosignalmaps.app/files/zims/ with app UID ownership (u0_aXXX:ext_data_rw),
        # avoiding Android 15 FUSE EACCES on shell-created directories.
        session.shell(f"rm -rf {REMOTE_ZIMS_DIR}")

        # Enforce strict offline / airplane mode before launching tests
        session.enable_strict_airplane_mode()
        time.sleep(1.5)
        yield session
    finally:
        session.remove_forwards()
        session.shell(f"am force-stop {PACKAGE_NAME}")
        session.shell(f"rm -rf {REMOTE_ZIMS_DIR}/test_yosemite_mini.zim* {REMOTE_ZIMS_DIR}/personal_tracks.zim")
        if spawned_proc is not None and os.environ.get("NOSIGNAL_KEEP_EMULATOR") != "1":
            session.run_adb("emu", "kill")
            try:
                spawned_proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                spawned_proc.terminate()
                try:
                    spawned_proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    spawned_proc.kill()
        elif spawned_proc is None:
            session.disable_airplane_mode()


# ---------------------------------------------------------------------------
# Unit Self-Check for Pure-Python OpenZIM 6.2 Generator (no emulator required)
# ---------------------------------------------------------------------------


def test_synthetic_openzim_generator_is_valid(tmp_path: Path) -> None:
    png_bytes = _make_minimal_png_1x1()
    zim_path = build_synthetic_openzim_6_2(
        tmp_path / "test_yosemite_mini.zim",
        name="test_yosemite_mini",
        title="Yosemite E2E Synthetic",
        region="us-ca-yosemite",
        bounds=[-119.89, 37.49, -119.19, 38.19],
        tiles={"tiles/10/172/396.png": png_bytes},
    )
    raw = zim_path.read_bytes()
    assert raw[:4] == b"ZIM\x04"
    major, minor = struct.unpack_from("<HH", raw, 4)
    assert (major, minor) == (6, 2)
    checksum_pos = struct.unpack_from("<Q", raw, 72)[0]
    assert checksum_pos == len(raw) - 16
    assert hashlib.md5(raw[:checksum_pos]).digest() == raw[checksum_pos:]

    # Cross-validate with libzim if installed in the active Python environment
    try:
        from libzim.reader import Archive  # type: ignore[import-not-found]
    except ImportError:
        Archive = None

    if Archive is not None:
        arch = Archive(str(zim_path))
        assert arch.check() is True
        cfg = json.loads(bytes(arch.get_entry_by_path("map-config.json").get_item().content).decode("utf-8"))
        assert cfg["region"] == "us-ca-yosemite"
        tile_item = bytes(arch.get_entry_by_path("tiles/10/172/396.png").get_item().content)
        assert tile_item == png_bytes


# ---------------------------------------------------------------------------
# Live Android Emulator E2E Gates (AND-21 through AND-24)
# ---------------------------------------------------------------------------


def _assert_no_fatal_crashes(logcat_text: str) -> None:
    crash_lines: list[str] = []
    lines = logcat_text.splitlines()
    for idx, line in enumerate(lines):
        if "UnsatisfiedLinkError" in line and ("openmapzim" in line or "jnidispatch" in line or PACKAGE_NAME in line):
            crash_lines.append(line)
        elif "dlopen failed" in line and ("openmapzim" in line or "jnidispatch" in line):
            crash_lines.append(line)
        elif f"ANR in {PACKAGE_NAME}" in line:
            crash_lines.append(line)
        elif "FATAL EXCEPTION" in line:
            window = "\n".join(lines[idx : idx + 6])
            if PACKAGE_NAME in window or "nosignal" in window.lower():
                crash_lines.append(window)
        elif "Fatal signal" in line and (PACKAGE_NAME in line or "openmapzim" in line):
            window = "\n".join(lines[idx : idx + 12])
            crash_lines.append(window)
        elif "Abort message:" in line:
            window = "\n".join(lines[max(0, idx - 6) : idx + 4])
            if PACKAGE_NAME in window or "openmapzim" in window or "android context" in line.lower():
                crash_lines.append(window)
    assert not crash_lines, "Fatal crash / native link error / ANR detected in logcat:\n" + "\n---\n".join(crash_lines)


def test_and21_airplane_mode_cold_launch_and_rust_loopback(emulator_session: EmulatorSession) -> None:
    """AND-21: Airplane-mode cold launch, >= 10s stability, Rust .so + 127.0.0.1 loopback, screenshot."""
    emulator_session.shell(f"am force-stop {PACKAGE_NAME}")
    emulator_session.run_adb("logcat", "-c")

    start_proc = emulator_session.shell(f"am start -W -n {MAIN_ACTIVITY}")
    assert start_proc.returncode == 0, f"am start failed: {start_proc.stderr}"
    assert "Status: ok" in start_proc.stdout, f"Unexpected am start output:\n{start_proc.stdout}"

    # Verify process starts and stays alive cleanly for >= 10 seconds
    initial_pid: int | None = None
    for _ in range(10):
        initial_pid = emulator_session.app_pid()
        if initial_pid is not None:
            break
        time.sleep(0.5)
    assert initial_pid is not None, f"Process {PACKAGE_NAME} not running after am start"

    hold_deadline = time.monotonic() + STABILITY_HOLD_SECONDS
    while time.monotonic() < hold_deadline:
        time.sleep(2.0)
        current_pid = emulator_session.app_pid()
        assert current_pid == initial_pid, (
            f"Process {PACKAGE_NAME} restarted or died during 10s stability hold "
            f"(initial_pid={initial_pid}, current_pid={current_pid})"
        )

    logcat_text = emulator_session.run_adb("logcat", "-d").stdout
    _assert_no_fatal_crashes(logcat_text)

    # Verify Rust libopenmapzim_iroh.so loaded & loopback server initialized on 127.0.0.1
    remote_port, local_port, health = emulator_session.discover_rust_loopback_port(logcat_text)
    assert health.get("ok") is True, f"Unexpected /api/health payload: {health}"
    assert remote_port > 0

    # For withWorldBasemap APKs, verify openmapzim_world_base.zim was auto-provisioned on
    # first launch with ZERO adb push and serves z0 basemap tiles over 127.0.0.1.
    if _apk_has_bundled_world_basemap(emulator_session.apk_path):
        cat_status, _cat_hdrs, cat_body = emulator_session.http_get_forwarded(local_port, "/api/catalog.json")
        assert cat_status == 200, f"Expected 200 from /api/catalog.json, got {cat_status}"
        catalog = json.loads(cat_body.decode("utf-8"))
        archives = catalog if isinstance(catalog, list) else catalog.get("archives", [])
        basemap_entry = next(
            (
                a
                for a in archives
                if "openmapzim_world_base" in str(a.get("filename", ""))
                or "openmapzim_world_base" in str(a.get("id", ""))
                or "openmapzim_world_base" in str(a.get("archive_id", ""))
            ),
            None,
        )
        assert basemap_entry is not None, (
            f"Bundled openmapzim_world_base.zim was not auto-provisioned on first launch: {archives}"
        )
        tile_status, _tile_hdrs, tile_body = emulator_session.http_get_forwarded(
            local_port, "/content/openmapzim_world_base/tiles/basemap/0/0/0.webp"
        )
        assert tile_status == 200, (
            f"Expected 200 for bundled world basemap tile /content/openmapzim_world_base/tiles/basemap/0/0/0.webp, got {tile_status}"
        )
        assert tile_body[:4] == b"RIFF" and tile_body[8:12] == b"WEBP", (
            f"Bundled world basemap tile is not valid WebP (len={len(tile_body)})"
        )

    # Verify no blocking OS permission dialog stole focus from MainActivity
    focus_proc = emulator_session.shell("dumpsys window")
    focused_lines = [
        line.strip()
        for line in focus_proc.stdout.splitlines()
        if "mCurrentFocus" in line or "mFocusedApp" in line
    ]
    joined_focus = "\n".join(focused_lines)
    assert "PermissionController" not in joined_focus and "GrantPermissionsActivity" not in joined_focus, (
        f"Unexpected OS permission modal blocking startup:\n{joined_focus}"
    )

    # Capture cold-launch offline emulator screenshot
    saved_png = emulator_session.capture_screenshot()
    assert saved_png.is_file() and saved_png.stat().st_size > 5_000


def test_and22_offline_synthetic_zim_push_discovery_and_loopback_serving(
    emulator_session: EmulatorSession,
    tmp_path: Path,
) -> None:
    """AND-22: Push synthetic .zim + .zim.idx, verify offline discovery & HTTP 200/206 tile serving."""
    png_bytes = _make_minimal_png_1x1(rgb=(224, 109, 59))
    yosemite_zim = build_synthetic_openzim_6_2(
        tmp_path / "test_yosemite_mini.zim",
        name="test_yosemite_mini",
        title="Yosemite E2E Synthetic",
        region="us-ca-yosemite",
        bounds=[-119.89, 37.49, -119.19, 38.19],
        tiles={"tiles/10/172/396.png": png_bytes},
    )
    yosemite_idx = write_synthetic_zim_idx(
        yosemite_zim,
        region="us-ca-yosemite",
        title="Yosemite E2E Synthetic",
        bounds=[-119.89, 37.49, -119.19, 38.19],
        tile_count=1,
    )
    private_zim = build_synthetic_openzim_6_2(
        tmp_path / "personal_tracks.zim",
        name="personal_tracks",
        title="Private Personal Tracks",
        region="private",
        bounds=[-119.89, 37.49, -119.19, 38.19],
        tiles={"tiles/10/172/396.png": png_bytes},
    )

    # Never create REMOTE_ZIMS_DIR as shell (Android 15 FUSE shell:ext_data_rw causes app EACCES).
    # If test_and22 is invoked standalone without test_and21, launch the app briefly so it creates
    # files/zims/ with app UID ownership.
    dir_check = emulator_session.shell(f"[ -d {REMOTE_ZIMS_DIR} ] && echo exists || echo missing")
    if "exists" not in dir_check.stdout:
        emulator_session.shell(f"am start -W -n {MAIN_ACTIVITY}")
        for _ in range(15):
            if "exists" in emulator_session.shell(f"[ -d {REMOTE_ZIMS_DIR} ] && echo exists || echo missing").stdout:
                break
            time.sleep(0.5)
    assert "exists" in emulator_session.shell(f"[ -d {REMOTE_ZIMS_DIR} ] && echo exists || echo missing").stdout, (
        f"App did not create {REMOTE_ZIMS_DIR} on startup"
    )
    for local_file in (yosemite_zim, yosemite_idx, private_zim):
        push = emulator_session.run_adb("push", str(local_file), f"{REMOTE_ZIMS_DIR}/{local_file.name}")
        assert push.returncode == 0, f"adb push failed for {local_file.name}: {push.stderr}"

    # Restart app in strict Airplane Mode so app-private external ZIM auto-scan mounts the pushed archive
    emulator_session.remove_forwards()
    emulator_session.shell(f"am force-stop {PACKAGE_NAME}")
    emulator_session.run_adb("logcat", "-c")
    start_proc = emulator_session.shell(f"am start -W -n {MAIN_ACTIVITY}")
    assert start_proc.returncode == 0 and "Status: ok" in start_proc.stdout
    time.sleep(5.0)

    logcat_text = emulator_session.run_adb("logcat", "-d").stdout
    _assert_no_fatal_crashes(logcat_text)

    _remote_port, local_port, health = emulator_session.discover_rust_loopback_port(logcat_text)
    assert health.get("ok") is True

    # Query /api/catalog.json and locate test_yosemite_mini.zim
    status, _hdrs, body = emulator_session.http_get_forwarded(local_port, "/api/catalog.json")
    assert status == 200, f"Expected 200 from /api/catalog.json, got {status}"
    catalog = json.loads(body.decode("utf-8"))
    archives = catalog if isinstance(catalog, list) else catalog.get("archives", [])
    assert isinstance(archives, list), f"Unexpected catalog format: {catalog}"

    yosemite_entry = next(
        (
            a
            for a in archives
            if "test_yosemite_mini" in str(a.get("filename", ""))
            or "test_yosemite_mini" in str(a.get("id", ""))
            or "test_yosemite_mini" in str(a.get("archive_id", ""))
        ),
        None,
    )
    assert yosemite_entry is not None, (
        f"Pushed test_yosemite_mini.zim not discovered in /api/catalog.json: {archives}"
    )

    # personal_tracks.zim must NOT leak into public catalog listings
    leaked_private = [
        a for a in archives if "personal_tracks" in str(a.get("filename", "")).lower()
    ]
    assert not leaked_private, f"Private personal_tracks.zim leaked into public catalog: {leaked_private}"

    archive_id = str(yosemite_entry.get("archive_id") or yosemite_entry.get("id"))
    assert archive_id

    # Verify HTTP 200 map-config.json
    cfg_status, _cfg_hdrs, cfg_body = emulator_session.http_get_forwarded(
        local_port, f"/zim/{archive_id}/map-config.json"
    )
    assert cfg_status == 200, f"Expected 200 for map-config.json, got {cfg_status}"
    cfg_json = json.loads(cfg_body.decode("utf-8"))
    assert cfg_json["region"] == "us-ca-yosemite"

    # Verify HTTP 200 full tile fetch matches exact pushed PNG bytes
    t_status, t_hdrs, t_body = emulator_session.http_get_forwarded(
        local_port, f"/zim/{archive_id}/tiles/10/172/396.png"
    )
    assert t_status == 200, f"Expected 200 for tile fetch, got {t_status}"
    assert t_body == png_bytes, "Served tile bytes did not match pushed PNG fixture"

    # Verify HTTP 206 Partial Content Range fetch
    r_status, r_hdrs, r_body = emulator_session.http_get_forwarded(
        local_port,
        f"/zim/{archive_id}/tiles/10/172/396.png",
        headers={"Range": "bytes=0-15"},
    )
    assert r_status == 206, f"Expected 206 Partial Content, got {r_status}"
    assert r_body == png_bytes[:16], "HTTP 206 range slice mismatch"
    assert r_hdrs.get("content-range", "").startswith(f"bytes 0-15/{len(png_bytes)}")

    # Re-capture screenshot after offline archive discovery
    emulator_session.capture_screenshot()


def test_and23_airgap_zero_outbound_sockets_and_control_plane_isolation(
    emulator_session: EmulatorSession,
) -> None:
    """AND-23: Zero outbound non-loopback sockets in Airplane Mode & fail-closed /api/control/* auth."""
    app_uid = emulator_session.app_uid()

    # Check IPv4 & IPv6 sockets for non-loopback ESTABLISHED (01) / SYN_SENT (02) connections
    outbound: list[str] = []
    if app_uid is not None:
        tcp4 = emulator_session.shell("cat /proc/net/tcp")
        if tcp4.returncode == 0:
            for line in tcp4.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) < 8:
                    continue
                rem_addr, state, uid_str = parts[2], parts[3], parts[7]
                if not uid_str.isdigit() or int(uid_str) != app_uid:
                    continue
                if state in {"01", "02"}:  # ESTABLISHED / SYN_SENT
                    rem_ip = rem_addr.split(":", 1)[0].upper()
                    if rem_ip not in {"0100007F", "00000000"}:
                        outbound.append(f"tcp4:{rem_addr}:state={state}")

        tcp6 = emulator_session.shell("cat /proc/net/tcp6")
        if tcp6.returncode == 0:
            loopback_v6 = {
                "00000000000000000000000001000000",
                "0000000000000000FFFF00000100007F",
                "00000000000000000000000000000000",
            }
            for line in tcp6.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) < 8:
                    continue
                rem_addr, state, uid_str = parts[2], parts[3], parts[7]
                if not uid_str.isdigit() or int(uid_str) != app_uid:
                    continue
                if state in {"01", "02"}:
                    rem_ip = rem_addr.split(":", 1)[0].upper()
                    if rem_ip not in loopback_v6:
                        outbound.append(f"tcp6:{rem_addr}:state={state}")

    assert not outbound, f"Detected outbound non-loopback sockets in strict Airplane Mode: {outbound}"

    # Verify loopback /api/control/* fails closed (401/403) without valid bearer token
    logcat_text = emulator_session.run_adb("logcat", "-d").stdout
    _remote_port, local_port, _health = emulator_session.discover_rust_loopback_port(logcat_text)

    status_no_auth, _, _ = emulator_session.http_get_forwarded(local_port, "/api/control/status")
    assert status_no_auth in {401, 403}, (
        f"Expected 401/403 on unauthenticated /api/control/status, got {status_no_auth}"
    )

    status_bad_auth, _, _ = emulator_session.http_get_forwarded(
        local_port,
        "/api/control/status",
        headers={"Authorization": "Bearer 0000000000000000000000000000000000000000000000000000000000000000"},
    )
    assert status_bad_auth in {401, 403}, (
        f"Expected 401/403 on wrong bearer token for /api/control/status, got {status_bad_auth}"
    )


def test_and24_gnss_mock_and_memory_budget(emulator_session: EmulatorSession) -> None:
    """AND-24: Mock GNSS fix in Airplane Mode & Total PSS memory budget <= 380,000 KB."""
    # Inject mock GNSS location (Yosemite Valley: lon -119.5383, lat 37.8651, alt 1200m)
    if emulator_session.serial.startswith("emulator-"):
        geo_proc = emulator_session.run_adb("emu", "geo", "fix", "-119.5383", "37.8651", "1200")
        assert geo_proc.returncode == 0, f"adb emu geo fix failed: {geo_proc.stderr}"
        time.sleep(1.5)

    assert emulator_session.app_pid() is not None, f"{PACKAGE_NAME} not running before meminfo check"

    mem_proc = emulator_session.shell(f"dumpsys meminfo {PACKAGE_NAME}")
    assert mem_proc.returncode == 0, f"dumpsys meminfo failed: {mem_proc.stderr}"

    m_pss = re.search(r"TOTAL\s+PSS:\s*(\d+)", mem_proc.stdout)
    if m_pss is None:
        m_pss = re.search(r"^\s*TOTAL\s+(\d+)\b", mem_proc.stdout, re.MULTILINE)
    assert m_pss is not None, f"Could not parse TOTAL PSS from dumpsys meminfo:\n{mem_proc.stdout[:1200]}"
    total_pss_kb = int(m_pss.group(1))
    assert total_pss_kb <= MAX_TOTAL_PSS_KB, (
        f"Total PSS {total_pss_kb:,} KB exceeds AND-24 budget of {MAX_TOTAL_PSS_KB:,} KB"
    )

    logcat_text = emulator_session.run_adb("logcat", "-d").stdout
    _assert_no_fatal_crashes(logcat_text)


# ---------------------------------------------------------------------------
# Direct CLI Entry Point (--apk / --boot-emulator)
# ---------------------------------------------------------------------------


def _cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run NoSignalMaps Android Emulator Offline E2E suite (AND-21..AND-24).")
    parser.add_argument("--apk", type=Path, default=None, help="Path to Android APK to test.")
    parser.add_argument(
        "--avd",
        default=None,
        help=f"Android AVD name (default: {PREFERRED_QA_AVD} if installed, else {DEFAULT_AVD}).",
    )
    parser.add_argument(
        "--boot-emulator",
        action="store_true",
        help="Boot headless emulator automatically if no device is running.",
    )
    parser.add_argument(
        "--keep-emulator",
        action="store_true",
        help="Leave auto-booted emulator running after tests complete.",
    )
    parser.add_argument(
        "--screenshot-out",
        type=Path,
        default=DEFAULT_SCREENSHOT_PATH,
        help=f"Output PNG path for emulator screenshot (default: {DEFAULT_SCREENSHOT_PATH}).",
    )
    args, pytest_extra = parser.parse_known_args(argv)

    if args.apk is not None:
        os.environ["NOSIGNAL_ANDROID_APK"] = str(args.apk)
    if args.avd is not None:
        os.environ["NOSIGNAL_ANDROID_AVD"] = args.avd
    if args.boot_emulator:
        os.environ["NOSIGNAL_BOOT_EMULATOR"] = "1"
    if args.keep_emulator:
        os.environ["NOSIGNAL_KEEP_EMULATOR"] = "1"
    os.environ["NOSIGNAL_SCREENSHOT_OUT"] = str(args.screenshot_out)

    return int(pytest.main([__file__, "-v", *pytest_extra]))


if __name__ == "__main__":
    sys.exit(_cli_main())
