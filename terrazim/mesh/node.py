"""``openmapzim-node`` HTTP service and embeddable ``MeshNodeService`` engine."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import html
import http.server
import ipaddress
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import shutil
import socket
import tempfile
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import requests

from terrazim.mesh.auth import AuthManager
from terrazim.mesh.blake3 import blake3_hex
from terrazim.mesh import mission_drop as _mission_drop
from terrazim.mesh.inventory import (
    ArchiveInventory,
    _dir_size_and_count,
    is_private_track_path,
    load_or_create_node_key,
)
from terrazim.mesh.leaderboard import (
    LeaderboardContext,
    build_disclosure_metadata,
    decode_receipt_frame_str,
    is_valid_handle,
)
from terrazim.mesh.policy import (
    PolicyEngine,
    PolicyValidationError,
    atomic_write_json,
    is_request_lan_exempt,
    parse_strict_json,
    resolve_effective_ip,
)
from terrazim.mesh.qr_svg import build_mission_qr_uri, encode_qr_svg
from terrazim.mesh.sidecar_bridge import SidecarClient
from terrazim.mesh.track_archive import PrivateTrackArchiver
from terrazim.mission.tak_client import TakServerConfig, forward_cot_beacon

logger = logging.getLogger(__name__)

MAX_RANGE_LENGTH_BYTES = 4 * 1024 * 1024  # 4 MiB max single range request
_MAX_JSON_BODY_BYTES = 5 * 1024 * 1024
_MAX_UPLOAD_BODY_BYTES = 512 * 1024 * 1024  # 512 MiB cap for Python raw upload fallback
_STORAGE_CONFIG_FILENAME = "storage_config.json"
_ALLOWED_PACK_EXTENSIONS = (".zim", ".zim.idx", ".mbtiles", ".kmz", ".zip", ".gguf", ".pdf")
_FORBIDDEN_STORAGE_ROOTS = (
    "/",
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/root",
    "/var/run",
    "/run",
    "/System",
    "/Library",
    "/private/etc",
)

_VERIFY_RE = re.compile(r"^/api/mesh/blobs/([^/]+)/verify$")
_RANGE_RE = re.compile(r"^/api/mesh/blobs/([^/]+)/range$")
_FILE_INSPECT_RE = re.compile(r"^/api/mesh/files/([^/]+)/inspect$")
_FILE_QR_RE = re.compile(r"^/api/mesh/files/([^/]+)/qr$")
_FILE_DELETE_RE = re.compile(r"^/api/mesh/files/([^/]+)$")
_AUTH_KEY_DELETE_RE = re.compile(r"^/api/mesh/auth/keys/([^/]+)$")
_MANIFEST_RE = re.compile(r"^/api/mesh/manifests/([0-9a-fA-F]{64})$")
_DROP_MANIFEST_RE = re.compile(r"^/drop/([0-9a-fA-F]{64})$")
_DROP_FILE_RE = re.compile(r"^/drop/file/([0-9a-fA-F]{64})/(.+)$")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HTTP_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

_DROP_CONTENT_TYPES: dict[str, str] = {
    ".zim": "application/octet-stream",
    ".idx": "application/json; charset=utf-8",
    ".zip": "application/zip",
    ".gpx": "application/gpx+xml",
    ".kml": "application/vnd.google-earth.kml+xml",
    ".mbtiles": "application/vnd.sqlite3",
    ".json": "application/json; charset=utf-8",
}


def _guess_drop_content_type(filename: str) -> str:
    low = filename.lower()
    for ext, ctype in _DROP_CONTENT_TYPES.items():
        if low.endswith(ext):
            return ctype
    guessed = mimetypes.guess_type(filename)[0]
    return guessed or "application/octet-stream"


def _format_bytes_human(num_bytes: int) -> str:
    n = float(max(0, int(num_bytes)))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024.0 or unit == "GiB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{int(num_bytes)} B"


def _parse_http_byte_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parse a single HTTP ``Range: bytes=...`` header.

    Returns ``(start, end)`` inclusive, ``None`` if header does not specify ``bytes=``,
    or raises ``ValueError`` when unsatisfiable (HTTP 416).
    """
    raw = str(range_header or "").strip()
    if not raw or not raw.lower().startswith("bytes="):
        return None
    if "," in raw:
        raise ValueError("Multiple byte ranges are not supported.")
    m = _HTTP_RANGE_RE.match(raw.lower())
    if m is None:
        raise ValueError(f"Malformed byte range header: {raw!r}")
    start_s, end_s = m.group(1), m.group(2)
    if file_size <= 0:
        raise ValueError("File is empty; byte range cannot be satisfied.")
    if start_s == "" and end_s == "":
        raise ValueError("Empty byte range.")
    if start_s == "":
        suffix = int(end_s)
        if suffix <= 0:
            raise ValueError("Suffix byte range must be positive.")
        start = max(0, file_size - suffix)
        return start, file_size - 1
    start = int(start_s)
    if start >= file_size:
        raise ValueError(f"Range start {start} >= file size {file_size}.")
    if end_s == "":
        return start, file_size - 1
    end = int(end_s)
    if end < start:
        raise ValueError(f"Range end {end} < start {start}.")
    return start, min(end, file_size - 1)


def _has_forbidden_manifest_pack(manifest: Mapping[str, Any]) -> str | None:
    packs = manifest.get("packs")
    if not isinstance(packs, list):
        return None
    for pack in packs:
        if not isinstance(pack, Mapping):
            continue
        fname = pack.get("filename")
        if _mission_drop._is_forbidden_pack_filename(fname) or is_private_track_path(str(fname or "")):
            return f"Forbidden pack filename in manifest: {fname!r}"
    return None


def _check_manifest_token(manifest: Mapping[str, Any], qs: Mapping[str, list[str]] | None) -> bool:
    expected = manifest.get("token")
    if not (isinstance(expected, str) and expected.strip()):
        expected = manifest.get("access_token")
    if not (isinstance(expected, str) and expected.strip()):
        return True
    provided = ""
    if qs:
        provided = (qs.get("t") or [""])[0]
    return hmac.compare_digest(provided, expected.strip())


def _validate_directory_path(raw: str, *, create_if_missing: bool = False) -> Path:
    trimmed = str(raw or "").strip()
    if not trimmed:
        raise PolicyValidationError("Directory path must not be empty.", status=422, code="VALIDATION_ERROR")
    if "\x00" in trimmed:
        raise PolicyValidationError("Directory path must not contain NUL bytes.", status=422, code="VALIDATION_ERROR")
    p = Path(trimmed)
    if not p.is_absolute():
        raise PolicyValidationError(f"Directory path must be absolute: {trimmed}", status=422, code="VALIDATION_ERROR")
    if ".." in p.parts:
        raise PolicyValidationError("Directory path must not contain '..' traversal segments.", status=422, code="VALIDATION_ERROR")
    norm_str = os.path.normpath(trimmed)
    for forbidden in _FORBIDDEN_STORAGE_ROOTS:
        if forbidden == "/":
            if norm_str == "/":
                raise PolicyValidationError("System root '/' is not allowed as a storage directory.", status=422, code="VALIDATION_ERROR")
        elif norm_str == forbidden or norm_str.startswith(forbidden + "/"):
            raise PolicyValidationError(f"Sensitive system directory '{forbidden}' is not allowed.", status=422, code="VALIDATION_ERROR")
    if p.exists():
        if not p.is_dir():
            raise PolicyValidationError(f"Path exists but is not a directory: {trimmed}", status=422, code="VALIDATION_ERROR")
        return p.resolve()
    if create_if_missing:
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PolicyValidationError(f"Failed to create directory '{trimmed}': {exc}", status=422, code="VALIDATION_ERROR") from exc
        return p.resolve()
    raise PolicyValidationError(
        f"Directory does not exist: {trimmed} (enable 'Create if missing' to create it)",
        status=422,
        code="VALIDATION_ERROR",
    )


def _validate_safe_pack_filename(raw: str) -> str:
    name = str(raw or "").strip()
    if not name:
        raise PolicyValidationError("Filename must not be empty.", status=422, code="VALIDATION_ERROR")
    if len(name) > 240:
        raise PolicyValidationError("Filename exceeds 240 characters.", status=422, code="VALIDATION_ERROR")
    if "/" in name or "\\" in name or ".." in name or "\x00" in name:
        raise PolicyValidationError("Filename must be a basename without path separators or '..'.", status=422, code="VALIDATION_ERROR")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise PolicyValidationError("Filename contains invalid control characters.", status=422, code="VALIDATION_ERROR")
    if name.startswith("."):
        raise PolicyValidationError("Hidden filenames starting with '.' are not allowed.", status=422, code="VALIDATION_ERROR")
    low = name.lower()
    if low.startswith("personal_tracks"):
        raise PolicyValidationError("Personal track filenames are reserved.", status=422, code="VALIDATION_ERROR")
    if not any(low.endswith(ext) for ext in _ALLOWED_PACK_EXTENSIONS):
        raise PolicyValidationError(
            f"Unsupported file extension. Allowed: {', '.join(_ALLOWED_PACK_EXTENSIONS)}",
            status=422,
            code="VALIDATION_ERROR",
        )
    return name


def _check_dir_writable(path: Path) -> bool:
    if not path.is_dir():
        return False
    probe = path / f".nosignal-write-probe-{os.getpid()}-{threading.get_ident()}-{time.monotonic_ns()}"
    try:
        with probe.open("xb"):
            pass
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _detect_filesystem_hint(path: Path) -> str:
    if not path.exists():
        return "unknown"
    try:
        target = str(path.resolve())
    except OSError:
        target = str(path)
    mounts_file = Path("/proc/mounts")
    if mounts_file.is_file():
        best_len = 0
        best_fs = ""
        try:
            for line in mounts_file.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt_point, fstype = parts[1], parts[2].lower()
                if target.startswith(mnt_point) and len(mnt_point) >= best_len:
                    best_len = len(mnt_point)
                    best_fs = fstype
        except OSError:
            pass
        if best_fs:
            if best_fs.startswith("nfs"):
                return "nfs"
            if best_fs in ("cifs", "smb3", "smbfs"):
                return "smb/cifs"
            if "fuse" in best_fs:
                return "fuse"
            return "local"
    return "local"


@dataclass(frozen=True)
class MeshHTTPResponse:
    """Normalized HTTP response returned by ``MeshNodeService.dispatch_request``."""

    status: int
    headers: dict[str, str]
    body: bytes
    stream_path: Path | None = None
    stream_offset: int = 0
    stream_length: int | None = None


def _json_response(
    status: int,
    payload: Any,
    extra_headers: Mapping[str, str] | None = None,
) -> MeshHTTPResponse:
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if extra_headers:
        headers.update(extra_headers)
    return MeshHTTPResponse(
        status=status,
        headers=headers,
        body=json.dumps(payload).encode("utf-8"),
    )


class MeshNodeService:
    """Self-contained Iroh/BLAKE3 mesh node service usable in-process or via HTTP."""

    def __init__(
        self,
        *,
        downloads_dir: Path | None = None,
        regions_root: Path | None = None,
        cache_dir: Path | None = None,
        state_dir: Path | None = None,
        advertise_addr: str | None = None,
        relay_mode: str | None = None,
        network_mode: str | None = None,
        service_name: str = "openmapzim-node",
        sidecar_url: str | None = None,
        auth_enabled: bool | None = None,
        admin_init_password: str | None = None,
    ) -> None:
        self.service_name = service_name
        self.started_at = time.monotonic()

        if state_dir is None:
            self._temp_state_dir: tempfile.TemporaryDirectory[str] | None = tempfile.TemporaryDirectory(
                prefix="openmapzim_state_"
            )
            self.state_dir = Path(self._temp_state_dir.name)
        else:
            self._temp_state_dir = None
            self.state_dir = Path(state_dir)
            self.state_dir.mkdir(parents=True, exist_ok=True)

        self.downloads_dir = Path(downloads_dir) if downloads_dir is not None else None
        self.extra_scan_dirs: list[Path] = []
        self._storage_cfg_path = self.state_dir / _STORAGE_CONFIG_FILENAME
        if self._storage_cfg_path.is_file():
            try:
                saved_sc = json.loads(self._storage_cfg_path.read_text(encoding="utf-8"))
                if isinstance(saved_sc, dict):
                    raw_dl = saved_sc.get("downloads_dir")
                    if isinstance(raw_dl, str) and raw_dl.strip():
                        self.downloads_dir = Path(raw_dl.strip())
                    raw_ex = saved_sc.get("extra_scan_dirs")
                    if isinstance(raw_ex, list):
                        self.extra_scan_dirs = [
                            Path(str(x).strip()) for x in raw_ex if str(x).strip()
                        ]
            except Exception:
                pass
        self.regions_root = Path(regions_root) if regions_root is not None else None
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.advertise_addr = (
            advertise_addr
            or os.environ.get("OPENMAPZIM_ADVERTISE_ADDR")
            or "127.0.0.1:8093"
        )

        resolved_relay = relay_mode or os.environ.get("OPENMAPZIM_RELAY_MODE")
        resolved_net = network_mode or os.environ.get("OPENMAPZIM_NETWORK_MODE")

        self.policy = PolicyEngine(
            self.state_dir,
            default_relay_mode=resolved_relay,
            default_network_mode=resolved_net,
        )
        self.identity = load_or_create_node_key(self.state_dir, self.policy.lock)
        self.inventory = ArchiveInventory(
            downloads_dir=self.downloads_dir,
            extra_scan_dirs=self.extra_scan_dirs,
            regions_root=self.regions_root,
            cache_dir=self.cache_dir,
            state_dir=self.state_dir,
            lock=self.policy.lock,
            advertise_addr=self.advertise_addr,
        )
        resolved_auth_enabled = (
            bool(auth_enabled)
            if auth_enabled is not None
            else (os.environ.get("NOSIGNAL_AUTH_ENABLED", "").strip().lower() in ("1", "true", "yes"))
        )
        self.auth = AuthManager(
            self.state_dir,
            enabled=resolved_auth_enabled,
            init_password_override=admin_init_password or os.environ.get("NOSIGNAL_ADMIN_INIT_PASSWORD"),
        )
        self.sidecar = SidecarClient(
            base_url=sidecar_url,
            auth_token_provider=self.auth.mint_service_token,
        )
        self.track_archive = PrivateTrackArchiver(self.state_dir, lock=self.policy.lock)
        self.leaderboard = LeaderboardContext.open_dir(self.state_dir)
        self.manifests_dir = self.state_dir / "manifests"
        self.manifests_dir.mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        """Release temporary per-instance state directories if owned."""
        if self._temp_state_dir is not None:
            self._temp_state_dir.cleanup()
            self._temp_state_dir = None

    def _quick_archive_count(self) -> int:
        ddir = self.inventory._resolve_downloads_dir()
        if ddir is None or not ddir.is_dir():
            return 0
        try:
            with os.scandir(ddir) as it:
                return sum(
                    1
                    for entry in it
                    if entry.name.endswith(".zim")
                    and entry.is_file()
                    and not is_private_track_path(entry.name)
                )
        except OSError:
            return self.inventory.cached_archive_count()

    def get_health(self) -> dict[str, Any]:
        """Non-blocking health snapshot (never acquires archive-hashing I/O)."""
        cfg = self.policy.get_config_payload()
        eff = cfg["effective_policy"]
        peers = self.policy.get_peers_payload(self.identity["node_id"])
        return {
            "status": "ok",
            "service": self.service_name,
            "schema": "openmapzim.mesh.v1",
            "node_id": self.identity["node_id"],
            "short_id": self.identity["short_id"],
            "node_connected": True,
            "relay_mode": cfg["policy"]["relay_mode"],
            "network_mode": cfg["policy"]["network_mode"],
            "bwprobe_allowed": bool(eff["bwprobe_allowed"]),
            "bwprobe_enabled": bool(cfg["policy"]["bwprobe_enabled"]),
            "archive_count": self._quick_archive_count(),
            "peer_count": peers["peer_count"],
            "active_schedule_window": self.policy.get_active_schedule_window(),
            "uptime_seconds": round(time.monotonic() - self.started_at, 3),
        }

    def _merge_sidecar_counters(
        self,
        stats: dict[str, Any],
        metrics: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not metrics:
            return stats
        out = {
            **stats,
            "data_shared": dict(stats["data_shared"]),
            "quota_usage": dict(stats["quota_usage"]),
            "ledbat": dict(stats["ledbat"]),
            "queues": {k: dict(v) for k, v in stats["queues"].items()},
        }
        sc_ds = metrics.get("data_shared") or {}
        ds = out["data_shared"]
        for field in (
            "wan_upload_bytes",
            "wan_download_bytes",
            "lan_upload_bytes",
            "lan_download_bytes",
            "wan_exempt_lan_bytes",
        ):
            ds[field] = int(ds.get(field, 0)) + int(sc_ds.get(field, 0))
        ds["total_shared_bytes"] = (
            ds["wan_upload_bytes"]
            + ds["wan_download_bytes"]
            + ds["lan_upload_bytes"]
            + ds["lan_download_bytes"]
        )

        sc_qu = metrics.get("quota_usage") or {}
        qu = out["quota_usage"]
        for field in (
            "daily_upload_bytes",
            "daily_download_bytes",
            "monthly_upload_bytes",
            "monthly_download_bytes",
        ):
            qu[field] = int(qu.get(field, 0)) + int(sc_qu.get(field, 0))

        sc_lb = metrics.get("ledbat") or {}
        if float(sc_lb.get("observed_rtt_p50_ms") or 0.0) > 0.0 or sc_lb.get("backoff_active"):
            for k in (
                "observed_rtt_p50_ms",
                "observed_rtt_p95_ms",
                "backoff_active",
                "aimd_scale",
                "target_rtt_ms",
                "backoff_factor",
                "effective_upload_kib_s",
                "effective_download_kib_s",
            ):
                if k in sc_lb:
                    out["ledbat"][k] = sc_lb[k]

        sc_jobs = metrics.get("sync_jobs_summary") or {}
        out["queues"]["P1"]["active"] = int(out["queues"]["P1"].get("active", 0)) + int(
            sc_jobs.get("active", 0)
        )
        out["queues"]["P1"]["completed"] = int(out["queues"]["P1"].get("completed", 0)) + int(
            sc_jobs.get("completed", 0)
        )
        ds["active_transfers_count"] = int(ds.get("active_transfers_count", 0)) + int(
            sc_jobs.get("active", 0)
        )
        return out

    def get_summary(
        self,
        *,
        slicer_metrics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        health = self.get_health()
        metrics = self.sidecar.get_metrics()
        addr = self.sidecar.get_addr()
        sync_jobs_payload = self.get_sync_jobs()
        stats = self._merge_sidecar_counters(self.policy.get_stats_payload(), metrics)
        cfg = self.policy.get_config_payload()
        storage = self.get_storage(metrics=metrics)
        transfers = self.get_transfers(sync_jobs_payload=sync_jobs_payload)
        bwprobe = self.policy.get_bwprobe_status()
        if metrics and isinstance(metrics.get("last_probe"), dict):
            bwprobe = {**bwprobe, "last_probe": metrics["last_probe"]}
        peers = self.get_peers(metrics=metrics)
        eff_policy = dict(cfg["effective_policy"])
        if metrics and isinstance(metrics.get("effective_policy"), dict):
            sc_eff = metrics["effective_policy"]
            for k in ("effective_upload_kib_s", "effective_download_kib_s", "schedule_mode", "max_storage_mib"):
                if k in sc_eff:
                    eff_policy[k] = sc_eff[k]
        eff_policy["wan_quota_exhausted"] = bool(
            eff_policy.get("wan_quota_exhausted")
            or (
                cfg["quotas"]["daily_upload_limit_mib"] > 0
                and stats["quota_usage"]["daily_upload_bytes"]
                >= cfg["quotas"]["daily_upload_limit_mib"] * 1024 * 1024
            )
        )
        summary: dict[str, Any] = {
            "schema": "openmapzim.mesh.summary.v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "node": {
                "node_id": self.identity["node_id"],
                "short_id": self.identity["short_id"],
                "service": self.service_name,
                "status": health["status"],
                "node_connected": True,
                "advertise_addr": self.advertise_addr,
                "peer_count": peers["peer_count"],
                "connected_count": peers["connected_count"],
                "archive_count": health["archive_count"],
                "uptime_seconds": health["uptime_seconds"],
                "sidecar_endpoint_id": addr.get("endpoint_id") if addr else None,
                "site_name": addr.get("site_name") if addr else None,
            },
            "data_shared": stats["data_shared"],
            "rate_limits": cfg["rate_limits"],
            "quotas": {**cfg["quotas"], "usage": stats["quota_usage"]},
            "quota_usage": stats["quota_usage"],
            "schedules": cfg["schedules"],
            "effective_policy": eff_policy,
            "storage": storage,
            "queues": transfers["queues"],
            "ledbat": stats["ledbat"],
            "bwprobe": bwprobe,
            "slicer_metrics": slicer_metrics,
            "sync_jobs": sync_jobs_payload.get("jobs", []),
            "leaderboard": self.get_leaderboard_status(),
        }
        if addr is not None:
            summary["sidecar_addr"] = addr
        swarm = (metrics.get("swarm") if metrics else None) or self.sidecar.get_swarm()
        if swarm is not None:
            summary["swarm"] = swarm
        return summary

    def get_stats(self) -> dict[str, Any]:
        metrics = self.sidecar.get_metrics()
        stats = self._merge_sidecar_counters(self.policy.get_stats_payload(), metrics)
        swarm = (metrics.get("swarm") if metrics else None) or self.sidecar.get_swarm()
        if swarm is not None:
            stats["swarm"] = swarm
        return stats

    def get_inventory(self, *, refresh: bool = False) -> dict[str, Any]:
        return self.inventory.scan_inventory(
            refresh=refresh,
            short_id=self.identity["short_id"],
        )

    def get_storage(self, *, metrics: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = self.inventory.get_storage_payload(short_id=self.identity["short_id"])
        sc_m = metrics if metrics is not None else self.sidecar.get_metrics()
        cfg_max_mib = int(self.policy.get_config_payload()["policy"].get("max_storage_mib", 0))
        if sc_m and isinstance(sc_m.get("storage_budget"), dict):
            sb = dict(sc_m["storage_budget"])
            max_mib = int(sb.get("max_storage_mib") or cfg_max_mib)
            used_bytes = max(int(sb.get("used_bytes") or 0), int(payload.get("downloads_bytes") or 0))
        else:
            max_mib = cfg_max_mib
            used_bytes = int(payload.get("downloads_bytes") or 0)
        used_mib = round(used_bytes / (1024 * 1024), 2)
        used_pct = round((used_mib / max_mib) * 100.0, 2) if max_mib > 0 else 0.0
        payload["storage_budget"] = {
            "max_storage_mib": max_mib,
            "used_bytes": used_bytes,
            "used_mib": used_mib,
            "used_pct": used_pct,
        }
        return payload

    def _probe_share_dir(self, path: Path, role: str) -> dict[str, Any]:
        exists = path.is_dir()
        writable = _check_dir_writable(path) if exists else False
        fs_hint = _detect_filesystem_hint(path)
        size_b, _ = _dir_size_and_count(path) if exists else (0, 0)
        archive_cnt = 0
        free_b = 0
        total_b = 0
        if exists:
            try:
                archive_cnt = sum(
                    1
                    for e in os.scandir(path)
                    if e.is_file() and not e.name.startswith(".") and e.name.lower().endswith(".zim") and not is_private_track_path(e.name)
                )
            except OSError:
                pass
            try:
                du = shutil.disk_usage(path)
                free_b, total_b = int(du.free), int(du.total)
            except OSError:
                pass
        return {
            "path": str(path),
            "role": role,
            "exists": exists,
            "writable": writable,
            "filesystem_hint": fs_hint,
            "archive_count": archive_cnt,
            "bytes": int(size_b),
            "disk_free_bytes": free_b,
            "disk_total_bytes": total_b,
        }

    def get_storage_config(self) -> dict[str, Any]:
        with self.policy.lock:
            primary = self.inventory._resolve_downloads_dir()
            extras = list(self.extra_scan_dirs)
        cfg_max_mib = int(self.policy.get_config_payload()["policy"].get("max_storage_mib", 0))
        shares: list[dict[str, Any]] = []
        if primary is not None:
            ps = self._probe_share_dir(primary, "primary_downloads")
            shares.append(ps)
            exists = bool(ps["exists"])
            writable = bool(ps["writable"])
            fs_hint = str(ps["filesystem_hint"])
            free_b = int(ps["disk_free_bytes"])
            total_b = int(ps["disk_total_bytes"])
        else:
            exists, writable, fs_hint, free_b, total_b = False, False, "unconfigured", 0, 0
        for ex in extras:
            shares.append(self._probe_share_dir(ex, "mounted_share"))
        return {
            "downloads_dir": str(primary) if primary is not None else None,
            "extra_scan_dirs": [str(p) for p in extras],
            "max_storage_mib": cfg_max_mib,
            "exists": exists,
            "writable": writable,
            "filesystem_hint": fs_hint,
            "disk_free_bytes": free_b,
            "disk_total_bytes": total_b,
            "shares": shares,
            "mount_guidance": {
                "container_downloads_path": "/srv/downloads",
                "supports_smb_nfs_bind_mounts": True,
            },
        }

    def update_storage_config(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise PolicyValidationError("Expected JSON object.", status=422, code="VALIDATION_ERROR")
        create_if_missing = bool(payload.get("create_if_missing", False))
        with self.policy.lock:
            cur_primary = self.inventory._resolve_downloads_dir()
            cur_extras = list(self.extra_scan_dirs)
        next_primary = cur_primary
        if "downloads_dir" in payload and payload["downloads_dir"] is not None:
            next_primary = _validate_directory_path(str(payload["downloads_dir"]), create_if_missing=create_if_missing)
        next_extras = cur_extras
        if "extra_scan_dirs" in payload and payload["extra_scan_dirs"] is not None:
            raw_list = payload["extra_scan_dirs"]
            if not isinstance(raw_list, list):
                raise PolicyValidationError("extra_scan_dirs must be a list of absolute paths.", status=422, code="VALIDATION_ERROR")
            dedup: set[Path] = set()
            if next_primary is not None:
                dedup.add(next_primary.resolve())
            parsed_extras: list[Path] = []
            for item in raw_list:
                s = str(item or "").strip()
                if not s:
                    continue
                valid_p = _validate_directory_path(s, create_if_missing=False)
                if valid_p not in dedup:
                    dedup.add(valid_p)
                    parsed_extras.append(valid_p)
            next_extras = parsed_extras
        if "max_storage_mib" in payload and payload["max_storage_mib"] is not None:
            raw_mib = payload["max_storage_mib"]
            if isinstance(raw_mib, bool):
                raise PolicyValidationError("max_storage_mib must be a non-negative integer.", status=422, code="VALIDATION_ERROR")
            try:
                max_mib = int(raw_mib)
            except (TypeError, ValueError) as exc:
                raise PolicyValidationError("max_storage_mib must be a non-negative integer.", status=422, code="VALIDATION_ERROR") from exc
            if max_mib < 0:
                raise PolicyValidationError("max_storage_mib must be >= 0.", status=422, code="VALIDATION_ERROR")
            self.policy.update_policy({"max_storage_mib": max_mib})
        with self.policy.lock:
            self.downloads_dir = next_primary
            self.extra_scan_dirs = next_extras
            self.inventory.set_scan_dirs(next_primary, next_extras)
            atomic_write_json(
                self._storage_cfg_path,
                {
                    "downloads_dir": str(next_primary) if next_primary is not None else None,
                    "extra_scan_dirs": [str(p) for p in next_extras],
                },
            )
        self.get_inventory(refresh=True)
        return self.get_storage_config()

    def get_timeseries(self, window: str = "1m", limit: int = 60) -> dict[str, Any]:
        win = str(window or "1m").strip()
        bucket_map = {"1m": 60, "1h": 3600, "1d": 86400}
        if win not in bucket_map:
            raise PolicyValidationError("Query param 'window' must be one of: 1m, 1h, 1d", status=422, code="INVALID_WINDOW")
        bucket_s = bucket_map[win]
        lim = max(1, min(1440, int(limit)))
        transfers = self.get_transfers().get("transfers") or []
        buckets: dict[int, dict[str, int]] = {}
        for tr in transfers:
            ts_raw = tr.get("updated_at") or tr.get("started_at") or tr.get("created_at")
            unix_s = int(time.time())
            if isinstance(ts_raw, str) and ts_raw:
                try:
                    dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                    unix_s = int(dt.timestamp())
                except ValueError:
                    pass
            bkey = (unix_s // bucket_s) * bucket_s
            slot = buckets.setdefault(
                bkey,
                {"wan_upload_bytes": 0, "wan_download_bytes": 0, "lan_upload_bytes": 0, "lan_download_bytes": 0},
            )
            nbytes = int(tr.get("bytes_done") or tr.get("bytes_total") or 0)
            is_up = str(tr.get("direction") or "download").lower() == "upload"
            is_lan = bool(tr.get("exempt_lan", False))
            if is_lan:
                slot["lan_upload_bytes" if is_up else "lan_download_bytes"] += nbytes
            else:
                slot["wan_upload_bytes" if is_up else "wan_download_bytes"] += nbytes
        if not buckets:
            ds = (self.get_stats().get("data_shared") or {})
            w_up = int(ds.get("wan_upload_bytes") or 0)
            w_dn = int(ds.get("wan_download_bytes") or 0)
            l_up = int(ds.get("lan_upload_bytes") or 0)
            l_dn = int(ds.get("lan_download_bytes") or 0)
            if (w_up + w_dn + l_up + l_dn) > 0:
                bkey = (int(time.time()) // bucket_s) * bucket_s
                buckets[bkey] = {
                    "wan_upload_bytes": w_up,
                    "wan_download_bytes": w_dn,
                    "lan_upload_bytes": l_up,
                    "lan_download_bytes": l_dn,
                }
        keys = sorted(buckets.keys())[-lim:]
        points = [{"bucket_unix_s": k, **buckets[k]} for k in keys]
        total_up = sum(p["wan_upload_bytes"] + p["lan_upload_bytes"] for p in points)
        total_dn = sum(p["wan_download_bytes"] + p["lan_download_bytes"] for p in points)
        peak = max((max(p["wan_upload_bytes"] + p["lan_upload_bytes"], p["wan_download_bytes"] + p["lan_download_bytes"]) for p in points), default=0)
        return {
            "window": win,
            "bucket_seconds": bucket_s,
            "points": points,
            "summary": {
                "total_upload_bytes": total_up,
                "total_download_bytes": total_dn,
                "peak_bucket_bytes": peak,
            },
        }

    def upload_pack_file(
        self,
        raw_filename: str,
        data: bytes,
        *,
        overwrite: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        ddir = self.inventory._resolve_downloads_dir()
        if ddir is None:
            raise PolicyValidationError("Primary downloads_dir is not configured.", status=403, code="STORAGE_READ_ONLY")
        if not ddir.is_dir() or not _check_dir_writable(ddir):
            raise PolicyValidationError(f"Primary downloads directory is not writable: {ddir}", status=403, code="STORAGE_READ_ONLY")
        filename = _validate_safe_pack_filename(raw_filename)
        final_path = ddir / filename
        if final_path.exists() and not overwrite:
            raise PolicyValidationError(
                f"File '{filename}' already exists. Enable overwrite to replace it.",
                status=409,
                code="FILE_EXISTS",
            )
        part_path = ddir / f".nosignal-upload-{os.getpid()}-{time.monotonic_ns()}.part"
        try:
            with part_path.open("wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(part_path, final_path)
        except OSError as exc:
            part_path.unlink(missing_ok=True)
            if exc.errno == 28:
                raise PolicyValidationError("Insufficient disk space for upload.", status=507, code="ENOSPC") from exc
            raise PolicyValidationError(f"Failed to store upload: {exc}", status=500, code="IO_ERROR") from exc
        b3_root = ""
        ticket = ""
        if filename.lower().endswith(".zim"):
            inv = self.get_inventory(refresh=True)
            for item in inv.get("archives") or []:
                if item.get("filename") == filename:
                    b3_root = str(item.get("blake3_root") or "")
                    ticket = str(item.get("iroh_ticket") or "")
                    break
        idx_present = (ddir / f"{filename}.idx").is_file() if filename.lower().endswith(".zim") else False
        return 201, {
            "status": "uploaded",
            "filename": filename,
            "size_bytes": len(data),
            "blake3_root": b3_root,
            "ticket": ticket,
            "idx_present": idx_present,
        }

    def inspect_pack_file(self, raw_filename: str) -> tuple[int, dict[str, Any]]:
        filename = _validate_safe_pack_filename(raw_filename)
        ddir = self.inventory._resolve_downloads_dir()
        candidates: list[tuple[Path, bool]] = []
        if ddir is not None:
            candidates.append((ddir, True))
        candidates.extend((p, False) for p in self.extra_scan_dirs)
        found: tuple[Path, Path, bool] | None = None
        for d, is_primary in candidates:
            cand = d / filename
            if cand.is_file():
                found = (d, cand, is_primary)
                break
        if found is None:
            raise PolicyValidationError(f"Archive not found: {filename}", status=404, code="FILE_NOT_FOUND")
        source_dir, file_path, is_primary = found
        st = file_path.stat()
        inv = self.get_inventory(refresh=False)
        inv_match = next((a for a in (inv.get("archives") or []) if a.get("filename") == filename), None)
        idx_path = source_dir / f"{filename}.idx"
        idx_present = bool(inv_match.get("idx_present")) if inv_match else idx_path.is_file()
        idx_bytes = int(inv_match.get("idx_bytes") or 0) if inv_match else (int(idx_path.stat().st_size) if idx_path.is_file() else 0)
        return 200, {
            "filename": filename,
            "path_role": "primary_downloads" if is_primary else "mounted_share",
            "source_dir": str(source_dir),
            "deletable": bool(is_primary and _check_dir_writable(source_dir)),
            "size_bytes": int(st.st_size),
            "mtime_unix_s": int(st.st_mtime),
            "project": str(inv_match.get("project") if inv_match else "other"),
            "title": str(inv_match.get("title") if inv_match else filename),
            "region": str(inv_match.get("region") if inv_match else ""),
            "bounds": inv_match.get("bounds") if inv_match else None,
            "idx_present": idx_present,
            "idx_bytes": idx_bytes,
            "idx_tile_count": inv_match.get("idx_tile_count") if inv_match else None,
            "blake3_root": str(inv_match.get("blake3_root") or "") if inv_match else "",
            "chunk_count": int(inv_match.get("chunk_count") or 0) if inv_match else 0,
            "verified_chunks": int(inv_match.get("verified_chunks") or 0) if inv_match else 0,
            "ticket": str(inv_match.get("iroh_ticket") or "") if inv_match else "",
        }

    def delete_pack_file(
        self,
        raw_filename: str,
        *,
        confirmed: bool,
        delete_idx: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        if not confirmed:
            raise PolicyValidationError("Missing required 'X-Confirm-Delete: true' header.", status=400, code="CONFIRM_REQUIRED")
        filename = _validate_safe_pack_filename(raw_filename)
        ddir = self.inventory._resolve_downloads_dir()
        if ddir is None:
            raise PolicyValidationError("Primary downloads_dir is not configured.", status=403, code="STORAGE_READ_ONLY")
        target = ddir / filename
        if not target.is_file():
            for ex in self.extra_scan_dirs:
                if (ex / filename).is_file():
                    raise PolicyValidationError(
                        f"'{filename}' lives on a read-only mounted share and cannot be deleted from the console.",
                        status=403,
                        code="READ_ONLY_SHARE",
                    )
            raise PolicyValidationError(f"File not found in primary downloads directory: {filename}", status=404, code="FILE_NOT_FOUND")
        if not _check_dir_writable(ddir):
            raise PolicyValidationError("Primary downloads directory is read-only.", status=403, code="STORAGE_READ_ONLY")
        if ddir.resolve() not in target.resolve().parents:
            raise PolicyValidationError("Target path resolves outside primary downloads directory.", status=403, code="PATH_OUTSIDE_DOWNLOADS")
        target.unlink()
        deleted_idx = False
        if delete_idx and not filename.lower().endswith(".idx"):
            idx_path = ddir / f"{filename}.idx"
            if idx_path.is_file():
                idx_path.unlink()
                deleted_idx = True
        self.get_inventory(refresh=True)
        return 200, {"status": "deleted", "filename": filename, "deleted_idx": deleted_idx}

    def get_peers(self, *, metrics: dict[str, Any] | None = None) -> dict[str, Any]:
        res = self.policy.get_peers_payload(self.identity["node_id"])
        sc_m = metrics if metrics is not None else self.sidecar.get_metrics()
        if sc_m and isinstance(sc_m.get("peers"), list):
            by_id: dict[str, dict[str, Any]] = {
                str(p["node_id"]): dict(p) for p in res.get("peers", []) if p.get("node_id")
            }
            for sp in sc_m["peers"]:
                nid = str(sp.get("node_id") or "")
                if not nid:
                    continue
                existing = by_id.get(nid, {})
                by_id[nid] = {
                    **existing,
                    "node_id": nid,
                    "label": existing.get("label") or nid[:12],
                    "transport": sp.get("transport") or existing.get("transport") or "iroh_relay",
                    "exempt_from_wan_caps": bool(sp.get("exempt_from_wan_caps", False)),
                    "addr": sp.get("addr") or existing.get("addr") or "relay",
                    "rtt_ms": float(sp.get("rtt_ms") or existing.get("rtt_ms") or 0.0),
                    "upload_kib_s": float(existing.get("upload_kib_s") or 0.0),
                    "download_kib_s": float(existing.get("download_kib_s") or 0.0),
                    "bytes_sent": int(existing.get("bytes_sent") or 0) + int(sp.get("bytes_sent") or 0),
                    "bytes_received": int(existing.get("bytes_received") or 0)
                    + int(sp.get("bytes_received") or 0),
                    "active_streams": int(existing.get("active_streams") or 0),
                    "status": sp.get("status") or existing.get("status") or "connected",
                    "last_seen_at": sp.get("last_seen_at") or existing.get("last_seen_at") or "",
                }
            merged_peers = sorted(
                by_id.values(),
                key=lambda item: str(item.get("last_seen_at") or ""),
                reverse=True,
            )
            res["peers"] = merged_peers
            res["peer_count"] = len(merged_peers)
            res["connected_count"] = sum(
                1 for item in merged_peers if item.get("status") in ("connected", "throttled")
            )
        return res

    def get_sync_jobs(self) -> dict[str, Any]:
        jobs = self.sidecar.get_sync_jobs()
        if jobs is None:
            return {"total": 0, "jobs": []}
        return jobs

    def get_addr(self) -> dict[str, Any]:
        addr = self.sidecar.get_addr()
        if addr is not None:
            return addr
        cfg = self.policy.get_config_payload()["policy"]
        return {
            "status": "python_only",
            "site_name": "local",
            "endpoint_id": self.identity["node_id"],
            "short_id": self.identity["short_id"],
            "relay_mode": cfg["relay_mode"],
            "network_mode": cfg["network_mode"],
            "strip_private_addrs": False,
            "relay_url": None,
            "public_addrs": [],
            "endpoint_addr": None,
            "max_storage_mib": cfg.get("max_storage_mib", 0),
            "storage_used_bytes": 0,
            "seeded_blobs": [],
        }

    def get_bootstrap(self) -> dict[str, Any]:
        """Return signed/verifiable zero-IP bootstrap catalog and `openmapzim://` tickets."""
        sc_cat = self.sidecar.get_bootstrap()
        if sc_cat is not None:
            return sc_cat

        cfg = self.policy.get_config_payload()["policy"]
        inv = self.get_inventory(refresh=False)
        node_id = self.identity["node_id"]
        short_id = self.identity["short_id"]
        relay_url = cfg.get("custom_relay_url")
        if isinstance(relay_url, str) and relay_url.strip():
            parsed_relay = urlparse(relay_url.strip())
            host = (parsed_relay.hostname or "").strip("[]")
            try:
                ipaddress.ip_address(host)
                relay_url = None
            except ValueError:
                relay_url = relay_url.strip()
        else:
            relay_url = None

        alpn = str(cfg.get("custom_alpn") or "/openmapzim/bao-range/1")
        tickets: list[str] = []
        entries: list[dict[str, Any]] = []
        for item in inv.get("archives") or []:
            fname = str(item.get("filename") or "")
            b3 = str(item.get("blake3_root") or "")
            sz = int(item.get("size_bytes") or 0)
            if not fname or len(b3) != 64:
                continue
            q = f"size={sz}&name={quote(fname, safe='')}"
            if relay_url:
                q += f"&relay={quote(relay_url, safe='')}"
            if alpn:
                q += f"&alpn={quote(alpn, safe='')}"
            ticket = f"openmapzim://blob/{node_id}/{b3}?{q}"
            tickets.append(ticket)
            entries.append(
                {
                    "filename": fname,
                    "blake3_root": b3,
                    "size_bytes": sz,
                    "endpoint_id": node_id,
                    "ticket": ticket,
                }
            )

        addrs = [{"Relay": relay_url}] if relay_url else []
        payload: dict[str, Any] = {
            "schema": "openmapzim.bootstrap.v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "signer_endpoint_id": node_id,
            "site_name": "local",
            "alpn": alpn,
            "bootstrap_peers": [
                {
                    "endpoint_id": node_id,
                    "short_id": short_id,
                    "site_name": "local",
                    "alpn": alpn,
                    "endpoint_addr": {"id": node_id, "addrs": addrs},
                    **({"relay_url": relay_url} if relay_url else {}),
                }
            ],
            "tickets": tickets,
            "entries": entries,
        }
        if relay_url:
            payload["relay_url"] = relay_url
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        return {
            **payload,
            "signature_alg": "sha256-digest",
            "signature": digest,
        }

    def import_bootstrap(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Accept a catalog URL, catalog object, or `openmapzim://` ticket and start a zero-IP peer pull."""
        if not self.sidecar.base_url:
            return 502, {"error": "Rust openmapzim-iroh sidecar unreachable", "code": "SIDECAR_UNAVAILABLE"}

        req_body: dict[str, Any] = {
            k: v
            for k, v in payload.items()
            if k in ("ticket", "catalog", "blake3_root", "filename", "peer_addrs", "force_relay_only", "priority")
            and v is not None
        }
        catalog_url = payload.get("catalog_url")
        if catalog_url is not None:
            if not isinstance(catalog_url, str) or not catalog_url.strip():
                return 422, {"error": "catalog_url must be a non-empty http(s) URL", "code": "INVALID_CATALOG_URL"}
            parsed_url = urlparse(catalog_url.strip())
            if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
                return 422, {"error": "catalog_url must be an http(s) URL", "code": "INVALID_CATALOG_URL"}
            try:
                resp = requests.get(catalog_url.strip(), timeout=5.0)
                if resp.status_code >= 400:
                    return 502, {
                        "error": f"Failed to fetch bootstrap catalog ({resp.status_code})",
                        "code": "CATALOG_FETCH_FAILED",
                    }
                cat_json = resp.json()
            except Exception as exc:
                return 502, {"error": f"Failed to fetch bootstrap catalog: {exc}", "code": "CATALOG_FETCH_FAILED"}
            if not isinstance(cat_json, dict):
                return 422, {"error": "Fetched bootstrap catalog must be a JSON object", "code": "INVALID_CATALOG"}
            req_body["catalog"] = cat_json

            # In offline LAN/disabled-relay mode where bootstrap peers carry zero IPs and no relay URL,
            # resolve the LAN peer's EndpointAddr from the sibling /api/mesh/addr endpoint if not already known.
            cfg = self.policy.get_config_payload()["policy"]
            has_relay = any(
                bool(bp.get("relay_url"))
                for bp in (cat_json.get("bootstrap_peers") or [])
                if isinstance(bp, dict)
            )
            if not req_body.get("peer_addrs") and cfg.get("relay_mode") == "disabled" and not has_relay:
                try:
                    addr_url = f"{parsed_url.scheme}://{parsed_url.netloc}/api/mesh/addr"
                    addr_resp = requests.get(addr_url, timeout=3.0)
                    if addr_resp.status_code == 200:
                        ea = (addr_resp.json() or {}).get("endpoint_addr")
                        if isinstance(ea, dict) and ea.get("id"):
                            req_body["peer_addrs"] = [ea]
                except Exception:
                    pass

        sc_res = self.sidecar.import_bootstrap(req_body)
        if sc_res is None:
            return 502, {"error": "Rust openmapzim-iroh sidecar unreachable", "code": "SIDECAR_UNAVAILABLE"}
        return sc_res

    def verify_release_catalog(
        self,
        catalog: dict[str, Any],
        *,
        trusted_publisher_keys: list[str] | None = None,
        allow_unpinned_community_keys: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        """Verify an Ed25519-signed `nosignal.deltas.v1` release catalog with pinned keys, expiry, and anti-rollback."""
        if self.sidecar.base_url:
            sc_res = self.sidecar._post_json("/api/mesh/catalog/verify", catalog, timeout=10.0)
            if sc_res is not None:
                return sc_res

        if not isinstance(catalog, dict):
            return 422, {"verified": False, "error": "Catalog must be a JSON object", "code": "MALFORMED_CATALOG"}
        if catalog.get("schema") != "nosignal.deltas.v1":
            return 422, {"verified": False, "error": f"Unsupported schema: {catalog.get('schema')!r}", "code": "UNSUPPORTED_SCHEMA"}
        if catalog.get("signature_alg") != "ed25519":
            return 422, {"verified": False, "error": "Unsupported signature_alg", "code": "INVALID_SIGNATURE"}

        pub_hex = str(catalog.get("publisher_pubkey") or "").strip().lower()
        sig_hex = str(catalog.get("signature") or "").strip().lower()
        if len(pub_hex) != 64 or len(sig_hex) != 128:
            return 422, {"verified": False, "error": "Invalid publisher_pubkey or signature hex", "code": "INVALID_SIGNATURE"}
        try:
            pub_bytes = bytes.fromhex(pub_hex)
            sig_bytes = bytes.fromhex(sig_hex)
        except ValueError:
            return 422, {"verified": False, "error": "Malformed hex in publisher_pubkey or signature", "code": "INVALID_SIGNATURE"}

        unsigned = {k: v for k, v in catalog.items() if k not in ("signature_alg", "signature")}
        canonical = json.dumps(unsigned, separators=(",", ":"), sort_keys=True).encode("utf-8")
        try:
            from terrazim.fetch.ham_batch import ed25519_verify

            sig_ok = ed25519_verify(pub_bytes, canonical, sig_bytes)
        except Exception as exc:
            return 422, {"verified": False, "error": f"Signature verification error: {exc}", "code": "INVALID_SIGNATURE"}
        if not sig_ok:
            return 422, {"verified": False, "error": "Ed25519 signature verification failed", "code": "INVALID_SIGNATURE"}

        pins = [k.strip().lower() for k in (trusted_publisher_keys or []) if k.strip()]
        if pub_hex in pins:
            trust_tier = "official"
        elif allow_unpinned_community_keys:
            trust_tier = "community"
        else:
            return 422, {"verified": False, "error": f"Untrusted publisher key: {pub_hex}", "code": "UNTRUSTED_PUBLISHER_KEY"}

        exp_raw = str(catalog.get("expires_at") or "").strip()
        try:
            exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
        except Exception:
            return 422, {"verified": False, "error": f"Invalid expires_at timestamp: {exp_raw!r}", "code": "MALFORMED_CATALOG"}
        if datetime.now(timezone.utc) > exp_dt:
            return 422, {"verified": False, "error": f"Catalog expired at {exp_raw}", "code": "EXPIRED_CATALOG"}

        seq = int(catalog.get("catalog_seq") or 0)
        seq_file = Path(self.policy.state_dir) / "catalog_state.json"
        seq_map: dict[str, int] = {}
        if seq_file.is_file():
            try:
                loaded = json.loads(seq_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    seq_map = {str(k).lower(): int(v) for k, v in loaded.items()}
            except Exception:
                seq_map = {}
        prev_seq = seq_map.get(pub_hex, 0)
        if seq <= 0 or (prev_seq > 0 and seq <= prev_seq):
            return 422, {
                "verified": False,
                "error": f"Stale catalog_seq {seq} <= last accepted {prev_seq}",
                "code": "STALE_CATALOG_SEQ",
            }
        seq_map[pub_hex] = seq
        atomic_write_json(seq_file, seq_map)

        return 200, {
            "verified": True,
            "publisher_pubkey": pub_hex,
            "trust_tier": trust_tier,
            "catalog_seq": seq,
            "expires_at": exp_raw,
            "packs_count": len(catalog.get("packs") or []),
            "addendums_count": len(catalog.get("addendums") or []),
            "structured_deltas_count": len(catalog.get("structured_deltas") or []),
        }

    def get_transfers(self, *, sync_jobs_payload: dict[str, Any] | None = None) -> dict[str, Any]:
        tr = self.policy.get_transfers_payload()
        sj = sync_jobs_payload if sync_jobs_payload is not None else self.get_sync_jobs()
        jobs = list(sj.get("jobs") or [])
        tr["sync_jobs"] = jobs
        if jobs:
            active_jobs = [dict(x) for x in tr.get("active", [])]
            recent_jobs = [dict(x) for x in tr.get("recent", [])]
            for j in jobs:
                j_state = "active" if j.get("status") == "running" else (
                    "completed" if j.get("status") == "completed" else "failed"
                )
                transports = j.get("path_kinds") or ["iroh_relay"]
                contribs = j.get("peer_contributions") or {}
                top_peer = next(iter(contribs.keys()), "swarm-peer")
                rec = {
                    "transfer_id": j.get("job_id"),
                    "priority": "P1",
                    "direction": "download",
                    "peer_node_id": top_peer,
                    "transport": transports[0] if transports else "iroh_relay",
                    "exempt_wan_cap": False,
                    "archive": j.get("filename") or j.get("blake3_root", "")[:16],
                    "kind": "full_zim",
                    "blake3_root": j.get("blake3_root"),
                    "bytes_done": int(j.get("bytes_downloaded") or 0),
                    "bytes_total": int(j.get("size_bytes") or 0),
                    "verified_chunks": int(j.get("pieces_done") or 0),
                    "total_chunks": int(j.get("pieces_total") or 0),
                    "rate_kib_s": float(j.get("throughput_kib_s") or 0.0),
                    "state": j_state,
                    "started_at": j.get("started_at"),
                    "updated_at": j.get("updated_at"),
                }
                if j_state == "active":
                    active_jobs.insert(0, rec)
                else:
                    recent_jobs.insert(0, rec)
            tr["active"] = active_jobs[:50]
            tr["recent"] = recent_jobs[:50]
            tr["queues"]["P1"]["active"] = int(tr["queues"]["P1"].get("active", 0)) + sum(
                1 for j in jobs if j.get("status") == "running"
            )
            tr["queues"]["P1"]["completed"] = int(tr["queues"]["P1"].get("completed", 0)) + sum(
                1 for j in jobs if j.get("status") == "completed"
            )
        return tr

    def get_config(self) -> dict[str, Any]:
        return self.policy.get_config_payload()

    def get_bwprobe_status(self) -> dict[str, Any]:
        return self.policy.get_bwprobe_status()

    def get_leaderboard_status(self) -> dict[str, Any]:
        if self.sidecar.base_url:
            sc_status = self.sidecar.get_leaderboard_status()
            if sc_status is not None:
                if "disclosure" not in sc_status:
                    sc_status = {**sc_status, "disclosure": build_disclosure_metadata()}
                return sc_status
        return self.leaderboard.build_status(self.policy)

    def submit_leaderboard_receipt(self, payload: Any) -> tuple[int, dict[str, Any]]:
        if self.sidecar.base_url:
            sc_res = self.sidecar.post_leaderboard_receipt(payload if isinstance(payload, dict) else {})
            if sc_res is None:
                return 502, {"error": "Sidecar leaderboard unreachable", "code": "SIDECAR_UNAVAILABLE"}
            return sc_res
        if not self.policy.is_leaderboard_active():
            return 409, {
                "error": "leaderboard is inactive (requires leaderboard_opt_in=true, internet_mesh, relay_mode=default)",
                "code": "LEADERBOARD_INACTIVE",
            }
        if not isinstance(payload, dict):
            return 400, {"error": "Expected JSON object", "code": "MALFORMED_JSON"}
        raw_pub = str(payload.get("downloader_pubkey") or "").strip().lower()
        if len(raw_pub) != 64:
            return 422, {"error": "downloader_pubkey must be 64 hex chars", "code": "INVALID_DOWNLOADER_PUBKEY"}
        try:
            dl_pub = bytes.fromhex(raw_pub)
        except ValueError:
            return 422, {"error": "downloader_pubkey must be 64 hex chars", "code": "INVALID_DOWNLOADER_PUBKEY"}
        if len(dl_pub) != 32:
            return 422, {"error": "downloader_pubkey must be 64 hex chars", "code": "INVALID_DOWNLOADER_PUBKEY"}

        raw_frame = (
            payload.get("receipt_frame_hex")
            or payload.get("receipt_frame_b64")
            or payload.get("receipt_frame_140b")
            or ""
        )
        try:
            frame = decode_receipt_frame_str(str(raw_frame))
        except ValueError as exc:
            return 422, {"error": f"invalid receipt frame: {exc}", "code": "INVALID_RECEIPT_FRAME"}

        pack_size = payload.get("pack_size_bytes")
        pack_size_int: int | None = None
        if pack_size is not None:
            if isinstance(pack_size, bool) or not isinstance(pack_size, int) or pack_size < 0:
                return 422, {"error": "pack_size_bytes must be a non-negative integer", "code": "INVALID_RECEIPT"}
            pack_size_int = pack_size

        try:
            queued = self.leaderboard.queue.enqueue_verified_receipt(
                dl_pub,
                frame,
                pack_size_bytes=pack_size_int,
                expected_seeder_lid=self.leaderboard.identity.lid_bytes,
            )
        except ValueError as exc:
            return 422, {"error": str(exc), "code": "INVALID_RECEIPT"}
        return 200, {
            "status": "queued",
            "pending_receipts": self.leaderboard.queue.pending_count(),
            "receipt": queued,
        }

    def flush_leaderboard_receipts(self, payload: Any) -> tuple[int, dict[str, Any]]:
        if self.sidecar.base_url:
            sc_res = self.sidecar.post_leaderboard_flush(payload if isinstance(payload, dict) else {})
            if sc_res is None:
                return 502, {"error": "Sidecar leaderboard unreachable", "code": "SIDECAR_UNAVAILABLE"}
            return sc_res
        if not self.policy.is_leaderboard_active():
            return 409, {
                "error": "leaderboard is inactive; zero outbound telemetry emitted",
                "code": "LEADERBOARD_INACTIVE",
                "sent": 0,
            }
        opts = payload if isinstance(payload, dict) else {}
        endpoint_url = str(opts.get("endpoint_url") or "").strip() or os.environ.get(
            "NOSIGNAL_LEADERBOARD_URL", ""
        ).strip()
        if not endpoint_url:
            return 422, {
                "error": "endpoint_url is required (or set NOSIGNAL_LEADERBOARD_URL)",
                "code": "MISSING_ENDPOINT_URL",
            }
        try:
            summary = self.leaderboard.queue.flush_to_endpoint(
                self.policy,
                self.leaderboard.identity,
                endpoint_url,
            )
        except Exception as exc:
            return 502, {"error": str(exc), "code": "LEADERBOARD_FLUSH_FAILED"}
        return 200, summary

    def sign_leaderboard_claim(self, payload: Any) -> tuple[int, dict[str, Any]]:
        if self.sidecar.base_url:
            sc_res = self.sidecar.post_leaderboard_claim_sign(payload if isinstance(payload, dict) else {})
            if sc_res is None:
                return 502, {"error": "Sidecar leaderboard unreachable", "code": "SIDECAR_UNAVAILABLE"}
            return sc_res
        if not isinstance(payload, dict):
            return 400, {"error": "Expected JSON object", "code": "MALFORMED_JSON"}
        nonce = str(payload.get("nonce") or "").strip()
        if not nonce:
            return 422, {"error": "nonce must not be empty", "code": "INVALID_NONCE"}
        raw_handle = payload.get("handle")
        handle = (
            str(raw_handle).strip()
            if isinstance(raw_handle, str) and raw_handle.strip()
            else self.leaderboard.identity.callsign
        )
        if not is_valid_handle(handle):
            return 422, {
                "error": "handle must be 3-32 chars of [A-Za-z0-9_-]",
                "code": "INVALID_HANDLE",
            }
        return 200, self.leaderboard.identity.sign_claim(nonce, handle)

    def verify_blob(self, blake3_root: str) -> tuple[int, dict[str, Any]]:
        return self.inventory.verify_blob(
            blake3_root,
            short_id=self.identity["short_id"],
        )

    def serve_blob_range(
        self,
        blake3_root: str,
        *,
        offset_raw: str | int | None,
        length_raw: str | int | None,
        client_ip: str = "127.0.0.1",
        headers: Mapping[str, str] | None = None,
    ) -> MeshHTTPResponse:
        try:
            offset = int(offset_raw) if offset_raw is not None else 0
            length = int(length_raw) if length_raw is not None else 65536
        except (TypeError, ValueError):
            return _json_response(
                400,
                {
                    "error": "Query parameters 'offset' and 'length' must be integers.",
                    "code": "INVALID_RANGE_PARAMS",
                },
            )

        if offset < 0 or length <= 0:
            return _json_response(
                400,
                {
                    "error": "Range requires offset >= 0 and length > 0.",
                    "code": "INVALID_RANGE_BOUNDS",
                },
            )
        if length > MAX_RANGE_LENGTH_BYTES:
            return _json_response(
                400,
                {
                    "error": f"Range length {length} exceeds maximum {MAX_RANGE_LENGTH_BYTES} bytes (4 MiB).",
                    "code": "RANGE_TOO_LARGE",
                },
            )

        resolved = self.inventory.resolve_blob(
            blake3_root,
            short_id=self.identity["short_id"],
        )
        if resolved is None:
            return _json_response(
                404,
                {
                    "error": f"Unknown BLAKE3 blob root: {blake3_root}",
                    "code": "BLOB_NOT_FOUND",
                },
            )
        zpath, entry = resolved
        size_bytes = int(zpath.stat().st_size)
        if offset >= size_bytes:
            return _json_response(
                416,
                {
                    "error": f"Requested offset {offset} >= file size {size_bytes}.",
                    "code": "RANGE_NOT_SATISFIABLE",
                },
                extra_headers={"Content-Range": f"bytes */{size_bytes}"},
            )

        actual_length = min(length, size_bytes - offset)
        cfg = self.policy.get_config_payload()
        lan_exempt = is_request_lan_exempt(
            client_ip,
            headers,
            bool(cfg["policy"]["lan_mdns_exempt"]),
        )
        effective_ip = resolve_effective_ip(client_ip, headers)

        try:
            self.policy.check_and_consume_wan_range(
                actual_length,
                is_lan_exempt=lan_exempt,
                peer_ip=effective_ip,
                archive=zpath.name,
                blake3_root=entry["blake3_root"],
            )
        except PolicyValidationError as exc:
            return _json_response(exc.status, exc.to_dict())

        with zpath.open("rb") as f:
            f.seek(offset)
            chunk = f.read(actual_length)

        end_byte = offset + len(chunk) - 1
        byte_range = f"{offset}-{end_byte}/{size_bytes}"
        resp_headers = {
            "Content-Type": "application/octet-stream",
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {byte_range}",
            "X-TerraZIM-Blake3-Root": str(entry["blake3_root"]),
            "X-TerraZIM-Chunk-Size": "1024",
            "X-TerraZIM-Range": byte_range,
            "X-TerraZIM-Exempt-Lan": "true" if lan_exempt else "false",
        }
        return MeshHTTPResponse(status=206, headers=resp_headers, body=chunk)

    def ingest_private_tracks(self, payload: Any) -> dict[str, Any]:
        """Archive private synced track segments/beacons under `<state_dir>/private-tracks/`."""
        if not isinstance(payload, dict):
            raise PolicyValidationError(
                "Private tracks ingest payload must be a JSON object.",
                status=422,
                code="INVALID_TYPE",
            )
        segments_in: list[Any] = []
        if payload.get("segment") is not None:
            segments_in.append(payload["segment"])
        if payload.get("segments") is not None:
            if not isinstance(payload["segments"], list):
                raise PolicyValidationError(
                    "Field 'segments' must be a list.",
                    status=422,
                    code="INVALID_TYPE",
                    field="segments",
                )
            segments_in.extend(payload["segments"])
        beacon_in = payload.get("beacon")

        if not segments_in and beacon_in is None:
            raise PolicyValidationError(
                "Expected 'segment', 'segments', or 'beacon' in private-tracks ingest payload.",
                status=422,
                code="VALIDATION_ERROR",
            )

        archived_segments: list[dict[str, Any]] = []
        for seg in segments_in:
            try:
                archived_segments.append(self.track_archive.archive_segment(seg))
            except (ValueError, TypeError, KeyError) as exc:
                raise PolicyValidationError(
                    f"Invalid track segment: {exc}",
                    status=422,
                    code="INVALID_TRACK_SEGMENT",
                ) from exc

        archived_beacon: dict[str, Any] | None = None
        cot_forwarded: dict[str, Any] | None = None
        if beacon_in is not None:
            try:
                archived_beacon = self.track_archive.archive_beacon(beacon_in)
            except (ValueError, TypeError, KeyError) as exc:
                raise PolicyValidationError(
                    f"Invalid live beacon: {exc}",
                    status=422,
                    code="INVALID_LIVE_BEACON",
                ) from exc
            if bool(payload.get("forward_tak", True)) and TakServerConfig.from_env() is not None:
                try:
                    cot_forwarded = forward_cot_beacon(archived_beacon)
                except Exception as exc:
                    logger.warning("TAK CoT beacon forwarding failed: %s", exc)
                    cot_forwarded = {"status": "error", "error": str(exc)}

        if bool(payload.get("sync_sidecar", True)):
            for seg in segments_in:
                self.sidecar.post_private_tracks_ingest({"segment": seg})
            if beacon_in is not None:
                self.sidecar.post_private_tracks_ingest({"beacon": beacon_in})

        return {
            "status": "archived",
            "archived_segments": archived_segments,
            "archived_beacon": archived_beacon,
            "cot_forwarded": cot_forwarded,
            "archive": self.track_archive.summary(),
        }

    def sync_sidecar_private_tracks(self) -> dict[str, Any]:
        """Pull `GET /sidecar/private-tracks/outbox` and archive any tracks/beacons locally."""
        outbox = self.sidecar.get_private_tracks_outbox()
        archived_segments: list[dict[str, Any]] = []
        archived_beacons: list[dict[str, Any]] = []
        if outbox is not None:
            for seg in outbox.get("tracks") or []:
                try:
                    archived_segments.append(self.track_archive.archive_segment(seg))
                except Exception as exc:
                    logger.warning("Skipping invalid sidecar outbox segment: %s", exc)
            for b in outbox.get("beacons") or []:
                try:
                    archived_beacons.append(self.track_archive.archive_beacon(b))
                except Exception as exc:
                    logger.warning("Skipping invalid sidecar outbox beacon: %s", exc)
        return {
            "sidecar_outbox": outbox,
            "archived_segments": archived_segments,
            "archived_beacons": archived_beacons,
            "archive": self.track_archive.summary(),
        }

    def _build_manifest_qr_uri(self, root: str, manifest: Mapping[str, Any]) -> str:
        node_uri = f"nosignalmesh://node/{self.identity['node_id']}"
        token_raw = manifest.get("token") or manifest.get("access_token")
        token_str = token_raw.strip() if isinstance(token_raw, str) and token_raw.strip() else None
        drop_path = f"/drop/{root}"
        try:
            return _mission_drop.build_mission_qr_uri(
                iroh=node_uri,
                m=root,
                s=drop_path,
                t=token_str,
            )
        except ValueError:
            compact_uri = f"iroh://{self.identity['short_id']}@mesh/{root[:16]}"
            return _mission_drop.build_mission_qr_uri(
                iroh=compact_uri,
                m=root,
                s=drop_path,
                t=token_str,
            )

    def publish_manifest(self, payload: Any) -> tuple[int, dict[str, Any]]:
        """Validate, persist atomically under ``state_dir/manifests``, and return a QR-ready publish payload."""
        if not isinstance(payload, dict):
            return 422, {"error": "Manifest payload must be a JSON object.", "code": "INVALID_TYPE"}

        manifest = dict(payload)
        if (
            "share_scope" in manifest
            and manifest.get("share_scope") != _mission_drop.MISSION_MANIFEST_SHARE_SCOPE
        ):
            return 403, {
                "error": (
                    f"Invalid share_scope: {manifest.get('share_scope')!r} "
                    f"(expected {_mission_drop.MISSION_MANIFEST_SHARE_SCOPE!r})."
                ),
                "code": "FORBIDDEN_SHARE_SCOPE",
            }

        forbidden_reason = _has_forbidden_manifest_pack(manifest)
        if forbidden_reason is not None:
            return 403, {"error": forbidden_reason, "code": "FORBIDDEN_PACK_FILENAME"}

        encoded_bytes = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
        if len(encoded_bytes) > _mission_drop.MAX_MANIFEST_BYTES:
            return 413, {
                "error": (
                    f"Mission manifest JSON exceeds {_mission_drop.MAX_MANIFEST_BYTES} bytes "
                    f"({len(encoded_bytes)} bytes)."
                ),
                "code": "MANIFEST_TOO_LARGE",
            }

        try:
            _mission_drop.validate_mission_manifest(manifest, check_expiry=False)
        except ValueError as exc:
            return 422, {"error": str(exc), "code": "INVALID_MANIFEST"}

        canonical_bytes = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode("utf-8")
        root = blake3_hex(canonical_bytes)
        target = self.manifests_dir / f"{root}.json"
        with self.policy.lock:
            self.manifests_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(target, manifest)

        qr_uri = self._build_manifest_qr_uri(root, manifest)
        return 201, {
            "status": "published",
            "manifest_root": root,
            "manifest_uri": f"/api/mesh/manifests/{root}",
            "qr_uri": qr_uri,
            "qr_mode": "manifest",
            "qr_bytes": len(qr_uri.encode("utf-8")),
            "drop_url": f"/drop/{root}",
            "manifest": manifest,
        }

    def load_manifest(self, root_raw: str) -> tuple[int, dict[str, Any]]:
        """Load and re-validate a published manifest by 64-hex BLAKE3 root."""
        root = str(root_raw or "").strip().lower()
        if not _HEX64_RE.match(root):
            return 404, {"error": f"Invalid manifest root: {root_raw}", "code": "MANIFEST_NOT_FOUND"}

        target = self.manifests_dir / f"{root}.json"
        try:
            base_resolved = self.manifests_dir.resolve()
            target_resolved = target.resolve()
        except OSError:
            return 404, {"error": f"Manifest not found: {root}", "code": "MANIFEST_NOT_FOUND"}
        if base_resolved not in target_resolved.parents:
            return 403, {"error": "Manifest path escapes manifests directory.", "code": "FORBIDDEN_PATH"}
        if not target_resolved.is_file():
            return 404, {"error": f"Manifest not found: {root}", "code": "MANIFEST_NOT_FOUND"}

        try:
            manifest = json.loads(target_resolved.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return 500, {"error": f"Corrupt manifest record: {exc}", "code": "MANIFEST_CORRUPT"}
        if not isinstance(manifest, dict):
            return 500, {"error": "Manifest record must be a JSON object.", "code": "MANIFEST_CORRUPT"}

        if manifest.get("share_scope") != _mission_drop.MISSION_MANIFEST_SHARE_SCOPE:
            return 403, {
                "error": "Manifest share_scope must be 'manifest_only'.",
                "code": "FORBIDDEN_SHARE_SCOPE",
            }
        forbidden_reason = _has_forbidden_manifest_pack(manifest)
        if forbidden_reason is not None:
            return 403, {"error": forbidden_reason, "code": "FORBIDDEN_PACK_FILENAME"}

        try:
            _mission_drop.validate_mission_manifest(manifest, check_expiry=False)
        except ValueError as exc:
            return 422, {"error": str(exc), "code": "INVALID_MANIFEST"}

        expires_raw = manifest.get("expires_at")
        if expires_raw is not None:
            try:
                expires_at = _mission_drop._parse_iso_utc(expires_raw)
            except (TypeError, ValueError) as exc:
                return 422, {"error": f"Invalid expires_at timestamp: {exc}", "code": "INVALID_MANIFEST"}
            if expires_at < datetime.now(timezone.utc):
                return 410, {
                    "error": f"Mission manifest expired at {expires_raw}.",
                    "code": "MANIFEST_EXPIRED",
                }
        return 200, manifest

    def list_active_manifests(self) -> list[tuple[str, dict[str, Any]]]:
        """Return latest non-expired, valid ``manifest_only`` published manifests."""
        if not self.manifests_dir.is_dir():
            return []
        active: list[tuple[str, dict[str, Any]]] = []
        for entry in self.manifests_dir.glob("*.json"):
            stem = entry.stem.lower()
            if not _HEX64_RE.match(stem):
                continue
            status, data = self.load_manifest(stem)
            if status == 200:
                active.append((stem, data))
        active.sort(
            key=lambda item: (str(item[1].get("created_at") or ""), item[0]),
            reverse=True,
        )
        return active

    @staticmethod
    def _wrap_drop_html(title: str, body_html: str, *, status: int = 200) -> MeshHTTPResponse:
        safe_title = html.escape(title)
        doc = (
            "<!doctype html><html lang=\"en\"><head>"
            "<meta charset=\"utf-8\"/>"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"/>"
            f"<title>{safe_title}</title>"
            "<style>"
            "body{margin:0;padding:14px 16px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
            "background:#0b1015;color:#e6edf3;line-height:1.4;}"
            ".wrap{max-width:780px;margin:0 auto;}"
            "h1{font-size:1.25rem;margin:0 0 4px;letter-spacing:.01em;}"
            "h2{font-size:.96rem;margin:0 0 8px;color:#9eb3c8;}"
            ".meta{font-size:.83rem;color:#94a3b8;margin:0 0 6px;}"
            ".back{margin:0 0 8px;}"
            ".card{background:#121922;border:1px solid #243242;border-radius:10px;padding:12px 14px;margin-bottom:10px;}"
            "a{color:#58c4ff;text-decoration:none;}a:hover{text-decoration:underline;}"
            ".btn{display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box;padding:8px 14px;border-radius:6px;background:#1e6ea8;color:#fff;font-size:.86rem;border:0;cursor:pointer;min-height:38px;width:fit-content;}"
            ".btn:hover{background:#2582c4;text-decoration:none;}"
            ".table-wrap{width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;}"
            "table{width:100%;border-collapse:collapse;font-size:.87rem;}"
            "th,td{text-align:left;padding:6px;border-bottom:1px solid #1e2a38;overflow-wrap:anywhere;word-break:break-word;}"
            "th{color:#94a3b8;font-weight:600;}"
            "code,input.uri{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.8rem;}"
            "input.uri{width:100%;box-sizing:border-box;background:#0b1015;color:#cde3f5;border:1px solid #2b3c4f;"
            "border-radius:6px;padding:8px;margin:0;}"
            ".qr-row{display:flex;flex-direction:column;gap:10px;}"
            ".qr-meta{display:flex;flex-direction:column;gap:8px;min-width:0;}"
            ".qr{display:flex;justify-content:center;padding:8px;background:#fff;border-radius:8px;width:fit-content;margin:0;flex-shrink:0;}"
            ".qr svg{display:block;max-width:100%;height:auto;}"
            ".tag{display:inline-block;padding:2px 7px;border-radius:999px;background:#1b2938;color:#9ec5e5;font-size:.76rem;margin-right:4px;}"
            ".hint{font-size:.82rem;color:#b6c6d6;margin:2px 0 0;}"
            "@media (min-width:641px){"
            ".qr-row{flex-direction:row;align-items:center;gap:16px;}"
            ".qr-meta{flex:1;}"
            "}"
            "@media (max-width:640px){"
            "body{padding:14px 12px;}"
            ".card{padding:12px;}"
            "table,tbody,tr,td{display:block;width:100%;box-sizing:border-box;}"
            "thead{display:none;}"
            "tr{padding:10px 0;border-bottom:1px solid #243242;}"
            "tr:last-child{border-bottom:0;padding-bottom:2px;}"
            "td{border-bottom:0;padding:3px 0;display:flex;justify-content:space-between;align-items:center;gap:12px;}"
            "td[data-label]::before{content:attr(data-label);color:#94a3b8;font-size:.8rem;font-weight:600;flex-shrink:0;}"
            "td[data-label=\"Pack\"]{display:block;padding-bottom:6px;}"
            "td[data-label=\"Pack\"]::before{content:none;}"
            "td[data-label=\"File\"]{display:block;padding-top:8px;}"
            "td[data-label=\"File\"]::before{content:none;}"
            "td .btn,.qr-meta .btn{width:100%;min-height:44px;font-size:.92rem;}"
            "}"
            "</style></head><body><div class=\"wrap\">"
            f"{body_html}"
            "</div></body></html>"
        )
        return MeshHTTPResponse(
            status=status,
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": "no-store",
            },
            body=doc.encode("utf-8"),
        )

    def _render_drop_index_html(self) -> MeshHTTPResponse:
        drops = self.list_active_manifests()
        if not drops:
            content = (
                "<div class=\"card\">"
                "<h1>NoSignalDrop</h1>"
                "<p class=\"meta\">Offline captive drop portal — local mesh node "
                f"<code>{html.escape(self.identity['short_id'])}</code></p>"
                "<p>No active drops.</p>"
                "</div>"
            )
            return self._wrap_drop_html("NoSignalDrop — Active Drops", content, status=200)

        rows: list[str] = []
        for root, manifest in drops:
            name = html.escape(str(manifest.get("mission_name") or root[:12]))
            aoi = manifest.get("aoi") or {}
            aoi_mode = html.escape(str(aoi.get("mode") or "full_pack"))
            pack_count = len(manifest.get("packs") or [])
            created = html.escape(str(manifest.get("created_at") or ""))
            expires = manifest.get("expires_at")
            exp_note = f" · expires {html.escape(str(expires))}" if expires else ""
            rows.append(
                "<div class=\"card\">"
                f"<div><a href=\"/drop/{root}\"><strong>{name}</strong></a></div>"
                f"<div class=\"meta\"><span class=\"tag\">{aoi_mode}</span> "
                f"{pack_count} pack(s) · <code>{root[:12]}</code> · {created}{exp_note}</div>"
                f"<a class=\"btn\" href=\"/drop/{root}\">Open drop</a>"
                "</div>"
            )
        body = (
            "<h1>NoSignalDrop</h1>"
            "<p class=\"meta\">Offline captive drop portal — local mesh node "
            f"<code>{html.escape(self.identity['short_id'])}</code></p>"
            + "".join(rows)
        )
        return self._wrap_drop_html("NoSignalDrop — Active Drops", body, status=200)

    def _render_drop_detail_html(
        self,
        root_raw: str,
        qs: Mapping[str, list[str]] | None = None,
    ) -> MeshHTTPResponse:
        status, data = self.load_manifest(root_raw)
        if status != 200:
            err_msg = html.escape(str(data.get("error") or "Drop unavailable."))
            body = (
                "<div class=\"card\">"
                f"<h1>Drop Unavailable ({status})</h1>"
                f"<p>{err_msg}</p>"
                "<p><a href=\"/drop\">Back to active drops</a></p>"
                "</div>"
            )
            return self._wrap_drop_html(f"NoSignalDrop — {status}", body, status=status)

        if not _check_manifest_token(data, qs):
            body = (
                "<div class=\"card\">"
                "<h1>Access Token Required (403)</h1>"
                "<p>This mission drop requires a valid <code>?t=</code> access token.</p>"
                "<p><a href=\"/drop\">Back to active drops</a></p>"
                "</div>"
            )
            return self._wrap_drop_html("NoSignalDrop — Forbidden", body, status=403)

        root = root_raw.lower()
        name = html.escape(str(data.get("mission_name") or root[:12]))
        created = html.escape(str(data.get("created_at") or ""))
        expires = data.get("expires_at")
        exp_html = f" · expires {html.escape(str(expires))}" if expires else ""

        aoi = data.get("aoi") or {}
        aoi_mode = html.escape(str(aoi.get("mode") or "full_pack"))
        aoi_parts = [f"Mode: <strong>{aoi_mode}</strong>"]
        bounds = aoi.get("bounds")
        if isinstance(bounds, list) and len(bounds) == 4:
            aoi_parts.append(
                "Bounds: <code>"
                + html.escape(", ".join(f"{float(x):.4f}" for x in bounds))
                + "</code>"
            )
        pace_locs = aoi.get("pace_locations")
        if isinstance(pace_locs, list) and pace_locs:
            aoi_parts.append(f"PACE pins: <strong>{len(pace_locs)}</strong>")

        pack_rows: list[str] = []
        token_q = ""
        if qs and (qs.get("t") or [""])[0]:
            token_q = f"?t={quote((qs.get('t') or [''])[0], safe='')}"
        for pack in data.get("packs") or []:
            fname = str(pack.get("filename") or "")
            pfmt = html.escape(str(pack.get("format") or "zim"))
            layer = html.escape(str(pack.get("layer") or "mission"))
            sz = _format_bytes_human(int(pack.get("size_bytes") or 0))
            b3_short = html.escape(str(pack.get("blake3_root") or "")[:12])
            dl_href = f"/drop/file/{root}/{quote(fname, safe='')}{token_q}"
            req_badge = "required" if pack.get("required", True) else "optional"
            pack_rows.append(
                "<tr>"
                f"<td data-label=\"Pack\"><code>{html.escape(fname)}</code><div class=\"meta\">{layer} · {req_badge} · b3:{b3_short}</div></td>"
                f"<td data-label=\"Format\">{pfmt}</td>"
                f"<td data-label=\"Size\">{html.escape(sz)}</td>"
                f"<td data-label=\"File\"><a class=\"btn\" href=\"{html.escape(dl_href)}\">Download</a></td>"
                "</tr>"
            )

        qr_uri = self._build_manifest_qr_uri(root, data)
        qr_svg_html = ""
        try:
            _, svg = encode_qr_svg(qr_uri, size_px=184, margin=4)
            qr_svg_html = f"<div class=\"qr\">{svg}</div>"
        except ValueError:
            qr_svg_html = ""

        wifi_hint = (
            "On phones without the NoSignalMaps app, scan the operator's stock-camera "
            "Wi-Fi QR (<code>WIFI:T:...</code>) to join the local field hotspot first, "
            "then open this page directly to pull packs over resumable HTTP."
        )
        wifi_raw = data.get("wifi") or data.get("w")
        if isinstance(wifi_raw, (list, tuple)) and len(wifi_raw) >= 1 and str(wifi_raw[0]).strip():
            wifi_ssid = html.escape(str(wifi_raw[0]).strip())
            wifi_hint = f"Local field hotspot SSID: <code>{wifi_ssid}</code>. " + wifi_hint

        escaped_qr_uri = html.escape(qr_uri, quote=True)
        body = (
            "<p class=\"meta back\"><a href=\"/drop\">&larr; All active drops</a></p>"
            "<div class=\"card\">"
            f"<h1>{name}</h1>"
            f"<p class=\"meta\">Manifest <code>{root[:16]}…</code> · created {created}{exp_html}</p>"
            f"<p class=\"hint\">{' &nbsp;|&nbsp; '.join(aoi_parts)}</p>"
            "</div>"
            "<div class=\"card\">"
            "<h2>Pack Checklist</h2>"
            "<div class=\"table-wrap\">"
            "<table><thead><tr><th>Pack</th><th>Format</th><th>Size</th><th>File</th></tr></thead>"
            f"<tbody>{''.join(pack_rows)}</tbody></table>"
            "</div>"
            "</div>"
            "<div class=\"card\">"
            "<h2>NoSignalMaps App URI</h2>"
            "<div class=\"qr-row\">"
            f"{qr_svg_html}"
            "<div class=\"qr-meta\">"
            f"<input id=\"ns-uri\" class=\"uri\" type=\"text\" readonly value=\"{escaped_qr_uri}\"/>"
            "<button class=\"btn\" type=\"button\" onclick=\""
            "var e=document.getElementById('ns-uri');e.select();"
            "if(navigator.clipboard){navigator.clipboard.writeText(e.value);}else{document.execCommand('copy');}"
            "this.textContent='Copied';\">Copy URI</button>"
            "</div>"
            "</div>"
            "</div>"
            "<div class=\"card\">"
            "<h2>Stock-Camera Wi-Fi QR Hint</h2>"
            f"<p class=\"hint\">{wifi_hint}</p>"
            "</div>"
        )
        return self._wrap_drop_html(f"NoSignalDrop — {str(data.get('mission_name') or root[:12])}", body, status=200)

    def serve_drop_file(
        self,
        root_raw: str,
        filename_raw: str,
        *,
        headers: Mapping[str, str] | None = None,
        qs: Mapping[str, list[str]] | None = None,
    ) -> MeshHTTPResponse:
        """Serve a manifest-listed pack file with full HTTP ``206 Partial Content`` byte-range support."""
        filename = str(filename_raw or "")
        if _mission_drop._is_forbidden_pack_filename(filename) or is_private_track_path(filename):
            return _json_response(
                403,
                {"error": f"Forbidden pack filename: {filename!r}", "code": "FORBIDDEN_PACK_FILENAME"},
            )

        status, data = self.load_manifest(root_raw)
        if status != 200:
            return _json_response(status, data)

        if not _check_manifest_token(data, qs):
            return _json_response(
                403,
                {"error": "Valid access token required for this manifest drop.", "code": "INVALID_DROP_TOKEN"},
            )

        allowed_names = {
            str(p.get("filename") or "")
            for p in (data.get("packs") or [])
            if isinstance(p, Mapping)
        }
        if filename not in allowed_names:
            return _json_response(
                403,
                {
                    "error": f"File '{filename}' is not listed in manifest {root_raw.lower()[:12]}.",
                    "code": "PACK_NOT_IN_MANIFEST",
                },
            )

        search_dirs: list[Path] = []
        ddir = self.inventory._resolve_downloads_dir()
        if ddir is not None:
            search_dirs.append(ddir)
        search_dirs.extend(self.extra_scan_dirs)
        if self.cache_dir is not None:
            search_dirs.append(self.cache_dir)

        target_path: Path | None = None
        for sdir in search_dirs:
            if not sdir.is_dir():
                continue
            cand = sdir / filename
            try:
                if cand.resolve().parent != sdir.resolve():
                    continue
            except OSError:
                continue
            if cand.is_file():
                target_path = cand
                break

        if target_path is None:
            return _json_response(
                404,
                {"error": f"Manifest pack file not found on node: {filename}", "code": "FILE_NOT_FOUND"},
            )

        file_size = int(target_path.stat().st_size)
        range_hdr = ""
        if headers:
            for k, v in headers.items():
                if str(k).lower() == "range":
                    range_hdr = str(v)
                    break

        root = root_raw.lower()
        base_headers = {
            "Content-Type": _guess_drop_content_type(filename),
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-NoSignal-Manifest-Root": root,
            "Cache-Control": "no-store",
        }

        try:
            byte_range = _parse_http_byte_range(range_hdr, file_size)
        except ValueError as exc:
            return _json_response(
                416,
                {"error": str(exc), "code": "RANGE_NOT_SATISFIABLE"},
                extra_headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes */{file_size}",
                },
            )

        if byte_range is not None:
            start, end = byte_range
            length = end - start + 1
            with target_path.open("rb") as fh:
                fh.seek(start)
                body = fh.read(length)
            return MeshHTTPResponse(
                status=206,
                headers={
                    **base_headers,
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                },
                body=body,
            )

        return MeshHTTPResponse(
            status=200,
            headers=base_headers,
            body=target_path.read_bytes(),
        )

    def _infer_public_project(self, filename: str) -> str:
        low = filename.lower()
        if "world_base" in low or "basemap" in low:
            return "basemap"
        if "viewer" in low or "_ui_" in low:
            return "viewer"
        if "imagery" in low:
            return "imagery"
        if "trails" in low:
            return "trails"
        if "marinezim" in low or "marine" in low:
            return "marinezim"
        if "streetzim" in low or "streets" in low:
            return "streetzim"
        return "terrain"

    def _infer_public_region(self, filename: str) -> str:
        stem = filename[:-4] if filename.lower().endswith(".zim") else filename
        for prefix in (
            "nosignal_terrain_",
            "nosignal_imagery_",
            "nosignal_trails_",
            "nosignal_basemap_",
            "nosignal_ui_",
            "openmapzim_",
            "terrazim_imagery_",
            "terrazim_trails_",
            "terrazim_",
            "streetzim_",
            "marinezim_",
        ):
            if stem.lower().startswith(prefix):
                return stem[len(prefix):]
        return stem

    def _read_idx_header_meta(self, idx_path: Path) -> dict[str, Any]:
        """Extract metadata from the first 4 KiB of a ``.zim.idx`` file without loading multi-MB tile maps."""
        meta: dict[str, Any] = {}
        try:
            with idx_path.open("rb") as fh:
                head = fh.read(4096).decode("utf-8", errors="ignore")
        except Exception:
            return meta
        # Trim before huge "tiers" object for cheap field extraction
        prefix = head.split('"tiers"', 1)[0]
        m_title = re.search(r'"title"\s*:\s*"((?:\\.|[^"\\])*)"', prefix)
        if m_title:
            try:
                meta["title"] = json.loads(f'"{m_title.group(1)}"')
            except Exception:
                meta["title"] = m_title.group(1)
        m_region = re.search(r'"region"\s*:\s*"([^"]+)"', prefix)
        if m_region:
            meta["region"] = m_region.group(1)
        m_sha = re.search(r'"sha256"\s*:\s*"([0-9a-fA-F]{64})"', prefix)
        if m_sha:
            meta["sha256"] = m_sha.group(1)
        m_size = re.search(r'"size_bytes"\s*:\s*(\d+)', prefix)
        if m_size:
            meta["size_bytes"] = int(m_size.group(1))
        m_tiles = re.search(r'"tile_count"\s*:\s*(\d+)', prefix)
        if m_tiles:
            meta["tile_count"] = int(m_tiles.group(1))
        m_bounds = re.search(
            r'"bounds"\s*:\s*\[\s*(-?[\d.eE+]+)\s*,\s*(-?[\d.eE+]+)\s*,\s*(-?[\d.eE+]+)\s*,\s*(-?[\d.eE+]+)\s*\]',
            prefix,
        )
        if m_bounds:
            meta["bounds"] = [float(m_bounds.group(i)) for i in range(1, 5)]
        # Also detect the first tier key visible in the header chunk
        m_tier = re.search(r'"tiers"\s*:\s*\{\s*"([^"]+)"', head)
        if m_tier:
            meta["tiers"] = [m_tier.group(1)]
        return meta

    def build_public_catalog(self) -> dict[str, Any]:
        """Build a cached read-only spatial catalog (``nosignal.catalog.v1``) in milliseconds."""
        ddir = self.inventory._resolve_downloads_dir()
        now_ts = time.monotonic()
        dir_key: tuple[str, int, int] = ("", 0, 0)
        zim_files: list[Path] = []
        if ddir is not None and ddir.is_dir():
            zim_files = [
                p for p in sorted(ddir.glob("*.zim"))
                if p.is_file() and not p.name.lower().startswith("personal_tracks")
            ]
            try:
                dir_mtime = ddir.stat().st_mtime_ns
            except OSError:
                dir_mtime = 0
            dir_key = (str(ddir), dir_mtime, len(zim_files))

        cached = getattr(self, "_public_catalog_cache", None)
        if cached is not None and cached[0] == dir_key and (now_ts - cached[1]) < 60.0:
            return cached[2]

        packs: list[dict[str, Any]] = []
        if ddir is not None and ddir.is_dir():
            blake3_by_name: dict[str, str] = {}
            try:
                addr = self.get_addr()
                for blob in addr.get("seeded_blobs", []):
                    fname = str(blob.get("filename") or "")
                    root = str(blob.get("blake3_root") or "")
                    if fname and root:
                        blake3_by_name[fname] = root
            except Exception:
                blake3_by_name = {}

            for zim_path in zim_files:
                filename = zim_path.name
                idx_path = ddir / f"{filename}.idx"
                idx_meta = self._read_idx_header_meta(idx_path) if idx_path.is_file() else {}
                tiers = idx_meta.get("tiers") or []
                size_bytes = idx_meta.get("size_bytes") or zim_path.stat().st_size
                region = str(idx_meta.get("region") or self._infer_public_region(filename))
                title = str(idx_meta.get("title") or (
                    "Offline World Base Map" if "world_base" in filename.lower()
                    else region.replace("_", " ").replace("-", " ").title()
                ))
                entry: dict[str, Any] = {
                    "filename": filename,
                    "title": title,
                    "region": region,
                    "project": self._infer_public_project(filename),
                    "url": f"/downloads/{quote(filename)}",
                    "size_bytes": int(size_bytes),
                    "tiers": tiers,
                }
                if idx_path.is_file():
                    entry["idx_url"] = f"/downloads/{quote(filename)}.idx"
                if "bounds" in idx_meta:
                    entry["bounds"] = idx_meta["bounds"]
                if "tile_count" in idx_meta:
                    entry["tile_count"] = idx_meta["tile_count"]
                if "sha256" in idx_meta:
                    entry["sha256"] = idx_meta["sha256"]
                b3 = blake3_by_name.get(filename)
                if b3:
                    entry["blake3_root"] = b3
                packs.append(entry)

        payload = {
            "schema": "nosignal.catalog.v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "packs": packs,
        }
        self._public_catalog_cache = (dir_key, now_ts, payload)
        return payload

    def render_downloads_index_html(self) -> MeshHTTPResponse:
        """Render a read-only HTML index of flat ``.zim`` and ``.zim.idx`` archives."""
        ddir = self.inventory._resolve_downloads_dir()
        rows: list[str] = []
        if ddir is not None and ddir.is_dir():
            for child in sorted(ddir.iterdir(), key=lambda p: p.name.lower()):
                if not child.is_file():
                    continue
                low = child.name.lower()
                if low.startswith("personal_tracks"):
                    continue
                if not (low.endswith(".zim") or low.endswith(".zim.idx")):
                    continue
                esc = html.escape(child.name)
                rows.append(f'<a href="{quote(child.name)}">{esc}</a><br>')
        doc = "<!doctype html><html><head><title>Downloads</title></head><body><h1>Downloads</h1>\n" + "\n".join(rows) + "\n</body></html>\n"
        return MeshHTTPResponse(
            200,
            {"Content-Type": "text/html; charset=utf-8"},
            doc.encode("utf-8"),
        )

    def serve_public_download_file(
        self,
        filename: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> MeshHTTPResponse:
        """Stream a flat public ``.zim`` or ``.zim.idx`` file with HTTP Range support."""
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            return _json_response(403, {"error": "Invalid download filename.", "code": "FORBIDDEN"})
        low = filename.lower()
        if low.startswith("personal_tracks"):
            return _json_response(403, {"error": "Personal tracks are never shared.", "code": "FORBIDDEN"})
        if not (low.endswith(".zim") or low.endswith(".zim.idx")):
            return _json_response(403, {"error": "Only .zim and .zim.idx downloads are public.", "code": "FORBIDDEN"})

        ddir = self.inventory._resolve_downloads_dir()
        if ddir is None or not ddir.is_dir():
            return _json_response(404, {"error": "Downloads directory unavailable.", "code": "NOT_FOUND"})
        root_dir = ddir.resolve()
        target = (root_dir / filename).resolve()
        if not target.is_relative_to(root_dir) or not target.is_file():
            return _json_response(404, {"error": f"File not found: {filename}", "code": "NOT_FOUND"})

        file_size = target.stat().st_size
        ctype = _guess_drop_content_type(target.name)
        range_hdr = ""
        if headers:
            for k, v in headers.items():
                if k.lower() == "range":
                    range_hdr = str(v)
                    break

        if range_hdr:
            try:
                parsed_range = _parse_http_byte_range(range_hdr, file_size)
            except ValueError as exc:
                return MeshHTTPResponse(
                    416,
                    {
                        "Content-Type": "application/json; charset=utf-8",
                        "Content-Range": f"bytes */{file_size}",
                        "Accept-Ranges": "bytes",
                    },
                    json.dumps({"error": str(exc), "code": "RANGE_NOT_SATISFIABLE"}).encode("utf-8"),
                )
            if parsed_range is not None:
                start, end = parsed_range
                length = end - start + 1
                return MeshHTTPResponse(
                    206,
                    {
                        "Content-Type": ctype,
                        "Accept-Ranges": "bytes",
                        "Content-Range": f"bytes {start}-{end}/{file_size}",
                    },
                    b"",
                    stream_path=target,
                    stream_offset=start,
                    stream_length=length,
                )

        return MeshHTTPResponse(
            200,
            {
                "Content-Type": ctype,
                "Accept-Ranges": "bytes",
            },
            b"",
            stream_path=target,
            stream_offset=0,
            stream_length=file_size,
        )

    def dispatch_request(
        self,
        method: str,
        raw_path: str,
        *,
        body_bytes: bytes | None = None,
        client_ip: str = "127.0.0.1",
        headers: Mapping[str, str] | None = None,
        slicer_metrics_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> MeshHTTPResponse:
        """Dispatch any ``/api/mesh/*`` or ``/drop*`` HTTP request and return a ``MeshHTTPResponse``."""
        parsed = urlparse(raw_path)
        path = parsed.path
        qs = parse_qs(parsed.query, keep_blank_values=True)
        verb = method.upper()

        denied = self.auth.check_access(path, headers, method=verb)
        if denied is not None:
            return _json_response(denied[0], denied[1])

        if verb in ("GET", "HEAD"):
            if path == "/api/catalog.json":
                return _json_response(200, self.build_public_catalog())
            if path in ("/downloads", "/downloads/"):
                return self.render_downloads_index_html()
            if path.startswith("/downloads/"):
                return self.serve_public_download_file(
                    unquote(path.removeprefix("/downloads/")),
                    headers=headers,
                )
            if path in ("/drop", "/drop/"):
                return self._render_drop_index_html()
            m_drop_file = _DROP_FILE_RE.match(path)
            if m_drop_file:
                return self.serve_drop_file(
                    m_drop_file.group(1),
                    unquote(m_drop_file.group(2)),
                    headers=headers,
                    qs=qs,
                )
            m_drop_manifest = _DROP_MANIFEST_RE.match(path)
            if m_drop_manifest:
                return self._render_drop_detail_html(m_drop_manifest.group(1), qs)
            m_manifest = _MANIFEST_RE.match(path)
            if m_manifest:
                status, payload = self.load_manifest(m_manifest.group(1))
                return _json_response(status, payload)
            if path == "/api/mesh/auth/status":
                return _json_response(200, self.auth.get_status(headers))
            if path == "/api/mesh/auth/keys":
                return _json_response(200, {"keys": self.auth.list_operator_keys()})
            if path == "/api/mesh/qr":
                node_id = self.identity["node_id"]
                uri = f"nosignalmesh://node/{node_id}"
                cfg = self.policy.get_config_payload()["policy"]
                relay_url = cfg.get("custom_relay_url")
                if isinstance(relay_url, str) and relay_url.strip():
                    uri = f"{uri}?relay={quote(relay_url.strip(), safe='')}"
                try:
                    size_px = int((qs.get("size") or ["240"])[0])
                except (TypeError, ValueError):
                    size_px = 240
                size_px = max(96, min(1024, size_px))
                fmt = (qs.get("format") or ["svg"])[0].strip().lower()
                try:
                    version, svg = encode_qr_svg(uri, size_px=size_px, margin=4)
                except ValueError as exc:
                    return _json_response(422, {"error": str(exc), "code": "QR_ENCODE_FAILED"})
                if fmt == "json":
                    return _json_response(
                        200,
                        {
                            "mode": "node",
                            "uri": uri,
                            "bytes": len(uri.encode("utf-8")),
                            "qr_version": version,
                            "svg": svg,
                        },
                    )
                return MeshHTTPResponse(
                    200,
                    {"Content-Type": "image/svg+xml; charset=utf-8"},
                    svg.encode("utf-8"),
                )
            if path == "/api/mesh/health":
                return _json_response(200, self.get_health())
            if path == "/api/mesh/summary":
                sm = slicer_metrics_fn() if slicer_metrics_fn is not None else None
                return _json_response(200, self.get_summary(slicer_metrics=sm))
            if path == "/api/mesh/stats":
                return _json_response(200, self.get_stats())
            if path == "/api/mesh/inventory":
                refresh_val = (qs.get("refresh") or [""])[0].strip().lower()
                refresh = refresh_val in ("1", "true", "yes")
                return _json_response(200, self.get_inventory(refresh=refresh))
            if path == "/api/mesh/storage":
                return _json_response(200, self.get_storage())
            if path == "/api/mesh/storage/config":
                return _json_response(200, self.get_storage_config())
            if path == "/api/mesh/timeseries":
                win_val = (qs.get("window") or ["1m"])[0]
                lim_raw = (qs.get("limit") or ["60"])[0]
                try:
                    lim_val = int(lim_raw)
                except ValueError:
                    lim_val = 60
                try:
                    return _json_response(200, self.get_timeseries(window=win_val, limit=lim_val))
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
            m_inspect = _FILE_INSPECT_RE.match(path)
            if m_inspect:
                try:
                    st, payload = self.inspect_pack_file(unquote(m_inspect.group(1)))
                    return _json_response(st, payload)
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
            m_file_qr = _FILE_QR_RE.match(path)
            if m_file_qr:
                try:
                    filename = _validate_safe_pack_filename(unquote(m_file_qr.group(1)))
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                inv = self.get_inventory(refresh=False)
                entry = next(
                    (a for a in (inv.get("archives") or []) if a.get("filename") == filename),
                    None,
                )
                if entry is None:
                    return _json_response(
                        404,
                        {"error": f"Archive not found: {filename}", "code": "FILE_NOT_FOUND"},
                    )
                b3_root = str(entry.get("blake3_root") or "").strip()
                if not b3_root:
                    return _json_response(
                        409,
                        {
                            "error": "Archive has not been indexed with a BLAKE3 root yet.",
                            "code": "BLAKE3_PENDING",
                        },
                    )
                mode = (qs.get("mode") or ["blob"])[0].strip().lower()
                if mode != "mission":
                    mode = "blob"
                try:
                    size_px = int((qs.get("size") or ["240"])[0])
                except (TypeError, ValueError):
                    size_px = 240
                size_px = max(96, min(1024, size_px))
                fmt = (qs.get("format") or ["svg"])[0].strip().lower()
                if mode == "mission":
                    short_id = self.identity["short_id"]
                    compact_ticket = f"iroh://{short_id}@mesh/{b3_root[:16]}"
                    raw_title = str(entry.get("title") or "").strip() or filename
                    mission_payload: dict[str, Any] = {
                        "iroh": compact_ticket,
                        "n": raw_title[:48],
                    }
                    bounds = entry.get("bounds")
                    if isinstance(bounds, (list, tuple)) and len(bounds) == 4:
                        try:
                            mission_payload["b"] = [float(x) for x in bounds]
                        except (TypeError, ValueError):
                            pass
                    project = entry.get("project")
                    if isinstance(project, str) and project.strip():
                        mission_payload["l"] = [project.strip()]
                    uri = build_mission_qr_uri(mission_payload)
                else:
                    cfg = self.policy.get_config_payload()["policy"]
                    size_bytes = int(entry.get("size_bytes") or 0)
                    q_parts = [f"size={size_bytes}", f"name={quote(filename, safe='')}"]
                    relay_url = cfg.get("custom_relay_url")
                    if isinstance(relay_url, str) and relay_url.strip():
                        trimmed_relay = relay_url.strip()
                        host = (urlparse(trimmed_relay).hostname or "").strip("[]")
                        try:
                            ipaddress.ip_address(host)
                        except ValueError:
                            q_parts.append(f"relay={quote(trimmed_relay, safe='')}")
                    alpn = cfg.get("custom_alpn")
                    if isinstance(alpn, str) and alpn.strip():
                        q_parts.append(f"alpn={quote(alpn.strip(), safe='')}")
                    uri = f"nosignalmesh://blob/{self.identity['node_id']}/{b3_root}?{'&'.join(q_parts)}"
                try:
                    version, svg = encode_qr_svg(uri, size_px=size_px, margin=4)
                except ValueError as exc:
                    return _json_response(422, {"error": str(exc), "code": "QR_ENCODE_FAILED"})
                if fmt == "json":
                    return _json_response(
                        200,
                        {
                            "filename": filename,
                            "mode": mode,
                            "uri": uri,
                            "bytes": len(uri.encode("utf-8")),
                            "qr_version": version,
                            "svg": svg,
                        },
                    )
                return MeshHTTPResponse(
                    200,
                    {"Content-Type": "image/svg+xml; charset=utf-8"},
                    svg.encode("utf-8"),
                )
            if path == "/api/mesh/peers":
                return _json_response(200, self.get_peers())
            if path == "/api/mesh/transfers":
                return _json_response(200, self.get_transfers())
            if path == "/api/mesh/config":
                return _json_response(200, self.get_config())
            if path == "/api/mesh/bwprobe/status":
                return _json_response(200, self.get_bwprobe_status())
            if path == "/api/leaderboard/status":
                return _json_response(
                    200,
                    self.get_leaderboard_status(),
                    extra_headers={"Cache-Control": "no-store"},
                )
            if path == "/api/mesh/addr":
                return _json_response(200, self.get_addr())
            if path == "/api/mesh/bootstrap":
                return _json_response(200, self.get_bootstrap())
            if path == "/api/mesh/sync/jobs":
                return _json_response(200, self.get_sync_jobs())
            if path == "/api/mesh/private-tracks/outbox":
                sync_val = (qs.get("sync") or [""])[0].strip().lower()
                if sync_val in ("1", "true", "yes"):
                    return _json_response(200, self.sync_sidecar_private_tracks())
                return _json_response(200, self.track_archive.summary())

            m_verify = _VERIFY_RE.match(path)
            if m_verify:
                root = unquote(m_verify.group(1))
                status, payload = self.verify_blob(root)
                return _json_response(status, payload)

            m_range = _RANGE_RE.match(path)
            if m_range:
                root = unquote(m_range.group(1))
                off_raw = (qs.get("offset") or ["0"])[0]
                len_raw = (qs.get("length") or ["65536"])[0]
                return self.serve_blob_range(
                    root,
                    offset_raw=off_raw,
                    length_raw=len_raw,
                    client_ip=client_ip,
                    headers=headers,
                )

            return _json_response(404, {"error": f"Unknown mesh endpoint: {path}", "code": "NOT_FOUND"})

        if verb in ("PUT", "POST", "PATCH"):
            if path == "/api/mesh/manifests":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                st, body = self.publish_manifest(payload)
                return _json_response(st, body)

            if path == "/api/mesh/auth/login":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                code, body, extra_hdrs = self.auth.login(payload, resolve_effective_ip(client_ip, headers))
                return _json_response(code, body, extra_headers=extra_hdrs)

            if path == "/api/mesh/auth/change-password":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                code, body, extra_hdrs = self.auth.change_password(payload)
                return _json_response(code, body, extra_headers=extra_hdrs)

            if path == "/api/mesh/auth/logout":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                code, body, extra_hdrs = self.auth.logout(headers)
                return _json_response(code, body, extra_headers=extra_hdrs)

            if path == "/api/mesh/auth/keys":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                code, body = self.auth.register_operator_key(payload)
                return _json_response(code, body)

            if path == "/api/mesh/auth/challenge":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                code, body = self.auth.create_challenge(payload)
                return _json_response(code, body)

            if path == "/api/mesh/auth/verify-key":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                code, body, extra_hdrs = self.auth.verify_key_challenge(
                    payload,
                    resolve_effective_ip(client_ip, headers),
                )
                return _json_response(code, body, extra_headers=extra_hdrs)

            if path == "/api/mesh/bwprobe/run":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes) if (body_bytes and body_bytes.strip()) else {}
                    if isinstance(payload, dict) and payload.get("peer_addr") is not None and self.sidecar.base_url:
                        # Enforce local lock first (409 if disabled/restricted)
                        self.policy.run_bwprobe({k: v for k, v in payload.items() if k in ("duration_s", "bytes", "target_peer_id")})
                        sc_res = self.sidecar.run_bwprobe(payload)
                        if sc_res is None:
                            return _json_response(502, {"error": "Sidecar bwprobe unreachable", "code": "SIDECAR_UNAVAILABLE"})
                        sc_status, sc_body = sc_res
                        if sc_status == 200 and isinstance(sc_body.get("probe"), dict):
                            sc_body["bwprobe"] = self.policy.record_external_bwprobe(sc_body["probe"])
                        return _json_response(sc_status, sc_body)
                    return _json_response(200, self.policy.run_bwprobe(payload))
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())

            if path == "/api/mesh/sync/pull":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                if not isinstance(payload, dict):
                    return _json_response(422, {"error": "Sync pull payload must be JSON object", "code": "INVALID_TYPE"})
                sc_res = self.sidecar.start_sync_pull(payload)
                if sc_res is None:
                    return _json_response(502, {"error": "Rust openmapzim-iroh sidecar unreachable", "code": "SIDECAR_UNAVAILABLE"})
                return _json_response(sc_res[0], sc_res[1])

            if path == "/api/mesh/bootstrap/import":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                if not isinstance(payload, dict):
                    return _json_response(422, {"error": "Bootstrap import payload must be JSON object", "code": "INVALID_TYPE"})
                status_code, body = self.import_bootstrap(payload)
                return _json_response(status_code, body)

            if path == "/api/mesh/catalog/verify":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                if not isinstance(payload, dict):
                    return _json_response(422, {"error": "Release catalog payload must be JSON object", "code": "INVALID_TYPE"})
                status_code, body = self.verify_release_catalog(payload)
                return _json_response(status_code, body)

            if path == "/api/mesh/peers/register":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                if not isinstance(payload, dict) or not isinstance(payload.get("endpoint_addr"), dict):
                    return _json_response(422, {"error": "Expected endpoint_addr object", "code": "INVALID_TYPE"})
                sc_res = self.sidecar.register_peer(payload["endpoint_addr"])
                if sc_res is None:
                    return _json_response(502, {"error": "Rust openmapzim-iroh sidecar unreachable", "code": "SIDECAR_UNAVAILABLE"})
                return _json_response(sc_res[0], sc_res[1])

            if path == "/api/mesh/lan-drop/offer":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                if not isinstance(payload, dict):
                    return _json_response(422, {"error": "Expected JSON object", "code": "INVALID_TYPE"})
                sc_res = self.sidecar.lan_drop_offer(payload)
                if sc_res is None:
                    return _json_response(502, {"error": "Rust openmapzim-iroh sidecar unreachable", "code": "SIDECAR_UNAVAILABLE"})
                return _json_response(sc_res[0], sc_res[1])

            if path == "/api/mesh/lan-drop/pull":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                if not isinstance(payload, dict):
                    return _json_response(422, {"error": "Expected JSON object", "code": "INVALID_TYPE"})
                sc_res = self.sidecar.lan_drop_pull(payload)
                if sc_res is None:
                    return _json_response(502, {"error": "Rust openmapzim-iroh sidecar unreachable", "code": "SIDECAR_UNAVAILABLE"})
                return _json_response(sc_res[0], sc_res[1])

            if path == "/api/mesh/files/upload":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                h_lower = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
                raw_fname = h_lower.get("x-filename", "")
                ow_val = (qs.get("overwrite") or [""])[0].strip().lower()
                try:
                    st, payload = self.upload_pack_file(
                        raw_fname,
                        body_bytes or b"",
                        overwrite=ow_val in ("1", "true", "yes"),
                    )
                    return _json_response(st, payload)
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())

            if path == "/api/mesh/storage/config":
                try:
                    payload = parse_strict_json(body_bytes or b"")
                    return _json_response(200, self.update_storage_config(payload))
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())

            if path == "/api/mesh/blobs/import-dir":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                inv = self.get_inventory(refresh=True)
                sc_res = self.sidecar.import_dir()
                if sc_res is None:
                    return _json_response(200, {"status": "ok", "inventory_count": inv.get("archive_count", 0), "sidecar_imported": None})
                sc_status, sc_body = sc_res
                return _json_response(sc_status, {**sc_body, "inventory_count": inv.get("archive_count", 0)})

            if path == "/api/mesh/transfers/record":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                    return _json_response(200, self.policy.record_transfer(payload))
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())

            if path == "/api/mesh/private-tracks/ingest":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                    return _json_response(200, self.ingest_private_tracks(payload))
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())

            if path == "/api/leaderboard/receipt":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                if not self.sidecar.base_url and not self.policy.is_leaderboard_active():
                    st, body = self.submit_leaderboard_receipt({})
                    return _json_response(st, body)
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                st, body = self.submit_leaderboard_receipt(payload)
                return _json_response(st, body)

            if path == "/api/leaderboard/receipts/flush":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                if not self.sidecar.base_url and not self.policy.is_leaderboard_active():
                    st, body = self.flush_leaderboard_receipts({})
                    return _json_response(st, body)
                try:
                    payload = parse_strict_json(body_bytes) if (body_bytes and body_bytes.strip()) else {}
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                st, body = self.flush_leaderboard_receipts(payload)
                return _json_response(st, body)

            if path == "/api/leaderboard/claim-sign":
                if verb != "POST":
                    return _json_response(405, {"error": "Method not allowed; use POST.", "code": "METHOD_NOT_ALLOWED"})
                try:
                    payload = parse_strict_json(body_bytes or b"")
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
                st, body = self.sign_leaderboard_claim(payload)
                return _json_response(st, body)

            config_handlers: dict[str, Callable[[Any], dict[str, Any]]] = {
                "/api/mesh/config/rate-limits": self.policy.update_rate_limits,
                "/api/mesh/config/quotas": self.policy.update_quotas,
                "/api/mesh/config/schedules": self.policy.update_schedules,
                "/api/mesh/config/policy": self.policy.update_policy,
            }
            if path in config_handlers:
                try:
                    payload = parse_strict_json(body_bytes or b"")
                    result = config_handlers[path](payload)
                    if self.sidecar.base_url:
                        sidecar_body: dict[str, Any] = {}
                        if path == "/api/mesh/config/policy":
                            sidecar_body = dict(payload) if isinstance(payload, dict) else {}
                        elif path == "/api/mesh/config/rate-limits" and isinstance(payload, dict):
                            rl_clean = dict(payload)
                            for k in (
                                "global_upload_kib_s",
                                "global_download_kib_s",
                                "per_peer_upload_kib_s",
                                "per_peer_download_kib_s",
                            ):
                                if k in rl_clean and rl_clean[k] is not None and not isinstance(rl_clean[k], bool):
                                    rl_clean[k] = max(0, int(round(float(rl_clean[k]))))
                            sidecar_body = {"rate_limits": rl_clean}
                        elif path == "/api/mesh/config/quotas" and isinstance(payload, dict):
                            q_clean = dict(payload)
                            for k in (
                                "daily_upload_limit_mib",
                                "daily_download_limit_mib",
                                "monthly_upload_limit_gib",
                                "monthly_download_limit_gib",
                            ):
                                if k in q_clean and q_clean[k] is not None and not isinstance(q_clean[k], bool):
                                    q_clean[k] = max(0, int(round(float(q_clean[k]))))
                            sidecar_body = {"quotas": q_clean}
                        elif path in ("/api/mesh/schedules", "/api/mesh/config/schedules"):
                            sched_raw = result.get("schedules", payload)
                            if isinstance(sched_raw, dict):
                                sched_clean = dict(sched_raw)
                                wins_clean = []
                                for w in sched_clean.get("windows") or []:
                                    if isinstance(w, dict):
                                        wc = dict(w)
                                        for k in ("upload_kib_s", "download_kib_s"):
                                            if k in wc and wc[k] is not None and not isinstance(wc[k], bool):
                                                wc[k] = max(0, int(round(float(wc[k]))))
                                        wins_clean.append(wc)
                                sched_clean["windows"] = wins_clean
                                sidecar_body = {"schedules": sched_clean}
                            else:
                                sidecar_body = {"schedules": sched_raw}
                        sc_res = self.sidecar.put_policy(sidecar_body)
                        if sc_res is not None and sc_res[0] == 409:
                            return _json_response(409, sc_res[1])
                    return _json_response(200, result)
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())

            return _json_response(404, {"error": f"Unknown mesh endpoint: {path}", "code": "NOT_FOUND"})

        if verb == "DELETE":
            m_key_del = _AUTH_KEY_DELETE_RE.match(path)
            if m_key_del:
                code, body = self.auth.delete_operator_key(unquote(m_key_del.group(1)))
                return _json_response(code, body)
            m_del = _FILE_DELETE_RE.match(path)
            if m_del:
                h_lower = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
                confirmed = h_lower.get("x-confirm-delete", "").strip().lower() in ("true", "1", "yes")
                del_idx = (qs.get("delete_idx") or [""])[0].strip().lower() in ("1", "true", "yes")
                try:
                    st, payload = self.delete_pack_file(
                        unquote(m_del.group(1)),
                        confirmed=confirmed,
                        delete_idx=del_idx,
                    )
                    return _json_response(st, payload)
                except PolicyValidationError as exc:
                    return _json_response(exc.status, exc.to_dict())
            return _json_response(404, {"error": f"Unknown mesh endpoint: {path}", "code": "NOT_FOUND"})

        return _json_response(405, {"error": f"Method {verb} not supported.", "code": "METHOD_NOT_ALLOWED"})


def send_mesh_cors_headers(handler: http.server.BaseHTTPRequestHandler) -> None:
    """Write standard CORS headers required for ``/api/mesh/*`` responses."""
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
    handler.send_header(
        "Access-Control-Allow-Headers",
        "Content-Type, Authorization, Range, X-NoSignal-Transport, X-TerraZIM-Transport, X-Filename, X-Confirm-Delete",
    )
    handler.send_header(
        "Access-Control-Expose-Headers",
        "Content-Range, Accept-Ranges, X-TerraZIM-Blake3-Root, X-TerraZIM-Chunk-Size, X-TerraZIM-Range, X-TerraZIM-Exempt-Lan, X-NoSignal-Manifest-Root, X-NoSignal-Qr-Uri, X-NoSignal-Drop-Url",
    )


def write_mesh_http_response(
    handler: http.server.BaseHTTPRequestHandler,
    resp: MeshHTTPResponse,
    *,
    head_only: bool = False,
) -> None:
    """Write a ``MeshHTTPResponse`` onto a ``BaseHTTPRequestHandler`` (supports zero-RAM streaming)."""
    handler.send_response(resp.status)
    send_mesh_cors_headers(handler)
    for k, v in resp.headers.items():
        handler.send_header(k, v)
    if getattr(handler, "close_connection", False) and not any(
        k.lower() == "connection" for k in resp.headers
    ):
        handler.send_header("Connection", "close")
    if resp.stream_path is not None:
        total_len = int(resp.stream_length if resp.stream_length is not None else resp.stream_path.stat().st_size)
        handler.send_header("Content-Length", str(total_len))
        handler.end_headers()
        if not head_only and total_len > 0:
            remaining = total_len
            with resp.stream_path.open("rb") as fh:
                if resp.stream_offset > 0:
                    fh.seek(resp.stream_offset)
                while remaining > 0:
                    chunk = fh.read(min(262_144, remaining))
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
                    remaining -= len(chunk)
        return
    handler.send_header("Content-Length", str(len(resp.body)))
    handler.end_headers()
    if resp.body and not head_only:
        handler.wfile.write(resp.body)


def make_mesh_handler(service: MeshNodeService) -> type[http.server.BaseHTTPRequestHandler]:
    """Create a ``BaseHTTPRequestHandler`` subclass bound to *service*."""

    class OpenMapZimNodeHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.info("%s - %s", self.address_string(), format % args)

        def _read_body_bytes(self) -> bytes:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not raw_len.strip():
                return b""
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise PolicyValidationError(
                    "Invalid Content-Length header.",
                    status=400,
                    code="INVALID_CONTENT_LENGTH",
                ) from exc
            if length < 0:
                raise PolicyValidationError(
                    "Negative Content-Length header.",
                    status=400,
                    code="INVALID_CONTENT_LENGTH",
                )
            max_bytes = (
                _MAX_UPLOAD_BODY_BYTES
                if urlparse(self.path).path == "/api/mesh/files/upload"
                else _MAX_JSON_BODY_BYTES
            )
            if length > max_bytes:
                raise PolicyValidationError(
                    "Request body exceeds allowed limit.",
                    status=400,
                    code="BODY_TOO_LARGE",
                )
            return self.rfile.read(length) if length > 0 else b""

        def _dispatch(self, method: str) -> None:
            body_bytes: bytes | None = None
            if method in ("POST", "PUT", "PATCH"):
                try:
                    body_bytes = self._read_body_bytes()
                except PolicyValidationError as exc:
                    write_mesh_http_response(self, _json_response(exc.status, exc.to_dict()))
                    return

            headers_map = {k: v for k, v in self.headers.items()}
            resp = service.dispatch_request(
                method,
                self.path,
                body_bytes=body_bytes,
                client_ip=str(self.client_address[0]),
                headers=headers_map,
            )
            write_mesh_http_response(self, resp, head_only=(method == "HEAD"))

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            send_mesh_cors_headers(self)
            if getattr(self, "close_connection", False):
                self.send_header("Connection", "close")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_HEAD(self) -> None:  # noqa: N802
            self._dispatch("HEAD")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._dispatch("PUT")

        def do_PATCH(self) -> None:  # noqa: N802
            self._dispatch("PATCH")

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch("DELETE")

    return OpenMapZimNodeHandler


def _parse_ipv6_host(host: str) -> ipaddress.IPv6Address | None:
    clean = host.strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    if "%" in clean:
        clean = clean.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return None
    return addr if isinstance(addr, ipaddress.IPv6Address) else None


class _MeshThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[http.server.BaseHTTPRequestHandler],
        *,
        mesh_service: MeshNodeService,
        owns_service: bool,
    ) -> None:
        host, port = server_address
        clean_host = host.strip()[1:-1] if host.strip().startswith("[") and host.strip().endswith("]") else host.strip()
        ipv6_addr = _parse_ipv6_host(clean_host)
        if ipv6_addr is not None:
            self.address_family = socket.AF_INET6
        self._bind_ipv6_unspecified = ipv6_addr is not None and ipv6_addr.is_unspecified
        self.mesh_service = mesh_service
        self._owns_service = owns_service
        super().__init__((clean_host, port), RequestHandlerClass)

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6 and self._bind_ipv6_unspecified:
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
        super().server_bind()

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            if self._owns_service:
                self.mesh_service.close()


def create_mesh_server(
    host: str = "0.0.0.0",
    port: int = 8093,
    *,
    service: MeshNodeService | None = None,
    downloads_dir: Path | None = None,
    regions_root: Path | None = None,
    cache_dir: Path | None = None,
    state_dir: Path | None = None,
    advertise_addr: str | None = None,
    relay_mode: str | None = None,
    network_mode: str | None = None,
    auth_enabled: bool | None = None,
    admin_init_password: str | None = None,
) -> _MeshThreadingHTTPServer:
    """Instantiate a ``ThreadingHTTPServer`` for ``openmapzim-node``."""
    owns_service = service is None
    svc = service or MeshNodeService(
        downloads_dir=downloads_dir,
        regions_root=regions_root,
        cache_dir=cache_dir,
        state_dir=state_dir,
        advertise_addr=advertise_addr,
        relay_mode=relay_mode,
        network_mode=network_mode,
        auth_enabled=auth_enabled,
        admin_init_password=admin_init_password,
    )
    handler_cls = make_mesh_handler(svc)
    return _MeshThreadingHTTPServer(
        (host, port),
        handler_cls,
        mesh_service=svc,
        owns_service=owns_service,
    )


def run_mesh_server(
    host: str = "0.0.0.0",
    port: int = 8093,
    *,
    downloads_dir: Path | None = None,
    regions_root: Path | None = None,
    cache_dir: Path | None = None,
    state_dir: Path | None = None,
    advertise_addr: str | None = None,
    relay_mode: str | None = None,
    network_mode: str | None = None,
    auth_enabled: bool | None = None,
    admin_init_password: str | None = None,
) -> None:
    """Start the blocking ``openmapzim-node`` HTTP server."""
    env_downloads = os.environ.get("OPENMAPZIM_DOWNLOADS_DIR")
    env_regions = os.environ.get("OPENMAPZIM_REGIONS_ROOT")
    env_cache = os.environ.get("OPENMAPZIM_CACHE_DIR")
    env_state = os.environ.get("OPENMAPZIM_STATE_DIR")

    resolved_downloads = Path(downloads_dir or env_downloads) if (downloads_dir or env_downloads) else None
    resolved_regions = Path(regions_root or env_regions) if (regions_root or env_regions) else None
    resolved_cache = Path(cache_dir or env_cache) if (cache_dir or env_cache) else None
    resolved_state = Path(state_dir or env_state) if (state_dir or env_state) else None

    if auth_enabled is None:
        disabled_env = os.environ.get("NOSIGNAL_AUTH_DISABLED", "").strip().lower() in ("1", "true", "yes")
        resolved_auth_enabled = not disabled_env
    else:
        resolved_auth_enabled = bool(auth_enabled)

    server = create_mesh_server(
        host=host,
        port=port,
        downloads_dir=resolved_downloads,
        regions_root=resolved_regions,
        cache_dir=resolved_cache,
        state_dir=resolved_state,
        advertise_addr=advertise_addr,
        relay_mode=relay_mode,
        network_mode=network_mode,
        auth_enabled=resolved_auth_enabled,
        admin_init_password=admin_init_password,
    )
    logger.info(
        "openmapzim-node listening on http://%s:%d (node=%s, state=%s, auth=%s)",
        host,
        server.server_address[1],
        server.mesh_service.identity["short_id"],
        server.mesh_service.state_dir,
        "enabled" if server.mesh_service.auth.enabled else "disabled",
    )
    boot_pw = server.mesh_service.auth.bootstrap_password
    if boot_pw:
        logger.warning("=" * 72)
        logger.warning("NoSignalMesh Operator Console first-boot bootstrap credentials:")
        logger.warning("  Username: admin")
        logger.warning("  Password: %s", boot_pw)
        logger.warning("  (Logged once on first boot; mandatory password change on first login.)")
        logger.warning("=" * 72)

    def _warmup_inventory() -> None:
        try:
            server.mesh_service.inventory.scan_inventory(
                refresh=False,
                short_id=server.mesh_service.identity["short_id"],
            )
        except Exception as exc:  # pragma: no cover - defensive background warmup
            logger.warning("Initial inventory warmup failed: %s", exc)

    threading.Thread(
        target=_warmup_inventory,
        name="openmapzim-inventory-warmup",
        daemon=True,
    ).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="OpenMapZIM Iroh/BLAKE3 mesh node HTTP daemon")
    parser.add_argument("--host", default=os.environ.get("OPENMAPZIM_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("OPENMAPZIM_PORT", "8093")))
    parser.add_argument("--regions-root", type=Path, default=None)
    parser.add_argument("--downloads-dir", type=Path, default=None)
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--advertise-addr", default=None)
    parser.add_argument("--relay-mode", default=None)
    parser.add_argument("--network-mode", default=None)
    parser.add_argument(
        "--auth-disabled",
        action="store_true",
        help="Disable Operator Console authentication (for local development only).",
    )
    args = parser.parse_args(argv)

    run_mesh_server(
        host=args.host,
        port=args.port,
        downloads_dir=args.downloads_dir,
        regions_root=args.regions_root,
        cache_dir=args.cache_dir,
        state_dir=args.state_dir,
        advertise_addr=args.advertise_addr,
        relay_mode=args.relay_mode,
        network_mode=args.network_mode,
        auth_enabled=False if args.auth_disabled else None,
    )


if __name__ == "__main__":
    main()
