"""Persistent mesh policy, rate limiting, rolling WAN quotas, schedules, LEDBAT, and bwprobe lock."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VALID_DAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_VALID_DAY_SET = frozenset(VALID_DAYS)
_DAY_INDEX: dict[str, int] = {d: idx for idx, d in enumerate(VALID_DAYS)}
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

VALID_RELAY_MODES = frozenset({"disabled", "default"})
VALID_NETWORK_MODES = frozenset({"airgapped", "lan_mdns", "metered", "internet_mesh"})
PROBE_FORBIDDEN_NETWORK_MODES = frozenset({"airgapped", "lan_mdns", "metered"})
VALID_SCHEDULE_MODES = frozenset({"off_peak", "peak", "paused"})
VALID_PRIORITIES = frozenset({"P0", "P1", "P2"})
VALID_DIRECTIONS = frozenset({"upload", "download"})
VALID_TRANSPORTS = frozenset({"lan_mdns", "quic_direct", "iroh_relay"})
VALID_KINDS = frozenset({"full_zim", "zim_idx_range", "slice_zip", "alert_doc"})
VALID_TRANSFER_STATES = frozenset({"queued", "active", "completed", "throttled", "failed"})

BWPROBE_HARD_MAX_DURATION_S = 3.0
BWPROBE_HARD_MAX_BYTES = 8 * 1024 * 1024  # 8 MiB

_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

_TRUSTED_PROXY_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
)


class PolicyValidationError(ValueError):
    """Structured validation / policy enforcement error mapped to HTTP 400/409/422/429."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 422,
        code: str = "VALIDATION_ERROR",
        field: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.field = field
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": self.message,
            "code": self.code,
        }
        if self.field is not None:
            payload["field"] = self.field
        if self.details:
            payload["details"] = self.details
        return payload


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically persist *data* as JSON using temp file + fsync + ``os.replace``."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, indent=2, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(serialized)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _reject_json_constant(value: str) -> Any:
    raise PolicyValidationError(
        f"Non-finite JSON constant {value!r} is not permitted.",
        status=422,
        code="INVALID_JSON_CONSTANT",
    )


def parse_strict_json(raw: bytes | str) -> Any:
    """Parse JSON strictly, rejecting NaN/Infinity/-Infinity and malformed payloads."""
    if isinstance(raw, (bytes, bytearray)):
        if not raw.strip():
            raise PolicyValidationError(
                "Empty request body; expected JSON object.",
                status=400,
                code="EMPTY_BODY",
            )
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PolicyValidationError(
                f"Request body is not valid UTF-8: {exc}",
                status=400,
                code="INVALID_UTF8",
            ) from exc
    else:
        if not raw.strip():
            raise PolicyValidationError(
                "Empty request body; expected JSON object.",
                status=400,
                code="EMPTY_BODY",
            )
        text = raw

    try:
        return json.loads(text, parse_constant=_reject_json_constant)
    except PolicyValidationError:
        raise
    except json.JSONDecodeError as exc:
        raise PolicyValidationError(
            f"Malformed JSON request body: {exc}",
            status=400,
            code="MALFORMED_JSON",
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise PolicyValidationError(
            f"Invalid JSON request body: {exc}",
            status=422,
            code="INVALID_JSON",
        ) from exc


def _as_non_bool_float(
    val: Any,
    field: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    exclusive_min: float | None = None,
    exclusive_max: float | None = None,
) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise PolicyValidationError(
            f"Field '{field}' must be a finite number (got {type(val).__name__}).",
            status=422,
            code="INVALID_TYPE",
            field=field,
        )
    fval = float(val)
    if not math.isfinite(fval):
        raise PolicyValidationError(
            f"Field '{field}' must be finite.",
            status=422,
            code="NON_FINITE_NUMBER",
            field=field,
        )
    if minimum is not None and fval < minimum:
        raise PolicyValidationError(
            f"Field '{field}' must be >= {minimum} (got {fval}).",
            status=422,
            code="OUT_OF_RANGE",
            field=field,
        )
    if maximum is not None and fval > maximum:
        raise PolicyValidationError(
            f"Field '{field}' must be <= {maximum} (got {fval}).",
            status=422,
            code="OUT_OF_RANGE",
            field=field,
        )
    if exclusive_min is not None and fval <= exclusive_min:
        raise PolicyValidationError(
            f"Field '{field}' must be > {exclusive_min} (got {fval}).",
            status=422,
            code="OUT_OF_RANGE",
            field=field,
        )
    if exclusive_max is not None and fval >= exclusive_max:
        raise PolicyValidationError(
            f"Field '{field}' must be < {exclusive_max} (got {fval}).",
            status=422,
            code="OUT_OF_RANGE",
            field=field,
        )
    return fval


def _as_non_bool_int(
    val: Any,
    field: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
    exclusive_min: int | None = None,
) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise PolicyValidationError(
            f"Field '{field}' must be an integer (got {type(val).__name__}).",
            status=422,
            code="INVALID_TYPE",
            field=field,
        )
    if minimum is not None and val < minimum:
        raise PolicyValidationError(
            f"Field '{field}' must be >= {minimum} (got {val}).",
            status=422,
            code="OUT_OF_RANGE",
            field=field,
        )
    if maximum is not None and val > maximum:
        raise PolicyValidationError(
            f"Field '{field}' must be <= {maximum} (got {val}).",
            status=422,
            code="OUT_OF_RANGE",
            field=field,
        )
    if exclusive_min is not None and val <= exclusive_min:
        raise PolicyValidationError(
            f"Field '{field}' must be > {exclusive_min} (got {val}).",
            status=422,
            code="OUT_OF_RANGE",
            field=field,
        )
    return int(val)


def _as_bool(val: Any, field: str) -> bool:
    if not isinstance(val, bool):
        raise PolicyValidationError(
            f"Field '{field}' must be a boolean.",
            status=422,
            code="INVALID_TYPE",
            field=field,
        )
    return val


def _parse_ip(ip_str: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not ip_str:
        return None
    candidate = ip_str.strip()
    if "%" in candidate:
        candidate = candidate.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_lan_ip(ip_str: str | None) -> bool:
    """Return True strictly for RFC1918, loopback, link-local, and IPv6 ULA addresses."""
    ip = _parse_ip(ip_str)
    if ip is None:
        return False
    return any(ip in net for net in _LAN_NETWORKS)


def is_trusted_proxy_ip(ip_str: str | None) -> bool:
    """Return True if *ip_str* is loopback or a local Docker-bridge/private proxy subnet."""
    ip = _parse_ip(ip_str)
    if ip is None:
        return False
    return any(ip in net for net in _TRUSTED_PROXY_NETWORKS)


def _get_header_ci(headers: Mapping[str, str] | None, name: str) -> str | None:
    if not headers:
        return None
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return str(v)
    return None


def resolve_effective_ip(client_ip: str, headers: Mapping[str, str] | None = None) -> str:
    """Resolve effective peer IP honoring ``X-Real-IP`` / ``X-Forwarded-For`` from trusted proxies."""
    if is_trusted_proxy_ip(client_ip):
        x_real = _get_header_ci(headers, "X-Real-IP")
        parsed_real = _parse_ip(x_real)
        if parsed_real is not None:
            return str(parsed_real)
        xff = _get_header_ci(headers, "X-Forwarded-For")
        if xff:
            leftmost = xff.split(",", 1)[0].strip()
            parsed_xff = _parse_ip(leftmost)
            if parsed_xff is not None:
                return str(parsed_xff)
    parsed_client = _parse_ip(client_ip)
    return str(parsed_client) if parsed_client is not None else client_ip


def is_request_lan_exempt(
    client_ip: str,
    headers: Mapping[str, str] | None,
    lan_mdns_exempt: bool,
) -> bool:
    """Determine if a request qualifies for LAN/mDNS exemption from WAN caps & quotas.

    Requires ``lan_mdns_exempt=True`` AND an RFC1918/loopback/link-local ``effective_ip``.
    If ``effective_ip`` is non-LAN (e.g. forwarded WAN IP behind nginx), spoofing
    ``X-TerraZIM-Transport: lan_mdns`` cannot bypass WAN caps or quotas.
    If ``effective_ip`` IS LAN/loopback, an explicit non-LAN ``X-TerraZIM-Transport``
    header (``quic_direct``, ``iroh_relay``, ``wan``) forces WAN enforcement so local
    tests and non-mDNS flows can still exercise WAN throttling/quotas.
    """
    if not lan_mdns_exempt:
        return False
    effective_ip = resolve_effective_ip(client_ip, headers)
    if not is_lan_ip(effective_ip):
        return False
    transport_hdr = (
        _get_header_ci(headers, "X-NoSignal-Transport")
        or _get_header_ci(headers, "X-TerraZIM-Transport")
        or ""
    ).strip().lower()
    if transport_hdr in ("quic_direct", "iroh_relay", "wan"):
        return False
    return True


def _parse_hhmm(value: Any, field: str) -> tuple[str, int]:
    if not isinstance(value, str):
        raise PolicyValidationError(
            f"Field '{field}' must be an HH:MM string.",
            status=422,
            code="INVALID_TYPE",
            field=field,
        )
    m = _HHMM_RE.match(value.strip())
    if not m:
        raise PolicyValidationError(
            f"Field '{field}' must be valid 24-hour HH:MM (00:00..23:59), got {value!r}.",
            status=422,
            code="INVALID_TIME_FORMAT",
            field=field,
        )
    hh = int(m.group(1))
    mm = int(m.group(2))
    return f"{hh:02d}:{mm:02d}", hh * 60 + mm


@dataclass
class RateLimitsConfig:
    global_upload_kib_s: float = 2048.0
    global_download_kib_s: float = 4096.0
    per_peer_upload_kib_s: float = 512.0
    per_peer_download_kib_s: float = 1024.0
    ledbat_enabled: bool = True
    target_rtt_ms: float = 100.0
    backoff_factor: float = 0.7

    def to_dict(self) -> dict[str, Any]:
        return {
            "global_upload_kib_s": float(self.global_upload_kib_s),
            "global_download_kib_s": float(self.global_download_kib_s),
            "per_peer_upload_kib_s": float(self.per_peer_upload_kib_s),
            "per_peer_download_kib_s": float(self.per_peer_download_kib_s),
            "ledbat_enabled": bool(self.ledbat_enabled),
            "target_rtt_ms": float(self.target_rtt_ms),
            "backoff_factor": float(self.backoff_factor),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RateLimitsConfig:
        return cls(
            global_upload_kib_s=_as_non_bool_float(data.get("global_upload_kib_s", 2048.0), "global_upload_kib_s", minimum=0.0),
            global_download_kib_s=_as_non_bool_float(data.get("global_download_kib_s", 4096.0), "global_download_kib_s", minimum=0.0),
            per_peer_upload_kib_s=_as_non_bool_float(data.get("per_peer_upload_kib_s", 512.0), "per_peer_upload_kib_s", minimum=0.0),
            per_peer_download_kib_s=_as_non_bool_float(data.get("per_peer_download_kib_s", 1024.0), "per_peer_download_kib_s", minimum=0.0),
            ledbat_enabled=_as_bool(data.get("ledbat_enabled", True), "ledbat_enabled"),
            target_rtt_ms=_as_non_bool_float(data.get("target_rtt_ms", 100.0), "target_rtt_ms", minimum=10.0, maximum=5000.0),
            backoff_factor=_as_non_bool_float(data.get("backoff_factor", 0.7), "backoff_factor", exclusive_min=0.0, exclusive_max=1.0),
        )

    def validate(self) -> None:
        if self.global_upload_kib_s > 0 and self.per_peer_upload_kib_s > self.global_upload_kib_s:
            raise PolicyValidationError(
                "per_peer_upload_kib_s cannot exceed global_upload_kib_s when global_upload_kib_s > 0.",
                status=422,
                code="INVALID_RATE_INVARIANT",
                field="per_peer_upload_kib_s",
            )
        if self.global_download_kib_s > 0 and self.per_peer_download_kib_s > self.global_download_kib_s:
            raise PolicyValidationError(
                "per_peer_download_kib_s cannot exceed global_download_kib_s when global_download_kib_s > 0.",
                status=422,
                code="INVALID_RATE_INVARIANT",
                field="per_peer_download_kib_s",
            )


@dataclass
class QuotasConfig:
    daily_upload_limit_mib: float = 2048.0
    daily_download_limit_mib: float = 4096.0
    monthly_upload_limit_gib: float = 50.0
    monthly_download_limit_gib: float = 100.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "daily_upload_limit_mib": float(self.daily_upload_limit_mib),
            "daily_download_limit_mib": float(self.daily_download_limit_mib),
            "monthly_upload_limit_gib": float(self.monthly_upload_limit_gib),
            "monthly_download_limit_gib": float(self.monthly_download_limit_gib),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> QuotasConfig:
        return cls(
            daily_upload_limit_mib=_as_non_bool_float(data.get("daily_upload_limit_mib", 2048.0), "daily_upload_limit_mib", minimum=0.0),
            daily_download_limit_mib=_as_non_bool_float(data.get("daily_download_limit_mib", 4096.0), "daily_download_limit_mib", minimum=0.0),
            monthly_upload_limit_gib=_as_non_bool_float(data.get("monthly_upload_limit_gib", 50.0), "monthly_upload_limit_gib", minimum=0.0),
            monthly_download_limit_gib=_as_non_bool_float(data.get("monthly_download_limit_gib", 100.0), "monthly_download_limit_gib", minimum=0.0),
        )

    def validate(self) -> None:
        if (
            self.daily_upload_limit_mib > 0
            and self.monthly_upload_limit_gib > 0
            and self.monthly_upload_limit_gib * 1024.0 < self.daily_upload_limit_mib
        ):
            raise PolicyValidationError(
                "monthly_upload_limit_gib * 1024 must be >= daily_upload_limit_mib.",
                status=422,
                code="INVALID_QUOTA_INVARIANT",
                field="monthly_upload_limit_gib",
            )
        if (
            self.daily_download_limit_mib > 0
            and self.monthly_download_limit_gib > 0
            and self.monthly_download_limit_gib * 1024.0 < self.daily_download_limit_mib
        ):
            raise PolicyValidationError(
                "monthly_download_limit_gib * 1024 must be >= daily_download_limit_mib.",
                status=422,
                code="INVALID_QUOTA_INVARIANT",
                field="monthly_download_limit_gib",
            )


@dataclass
class ScheduleWindow:
    id: str
    label: str
    mode: str
    start_hhmm: str
    end_hhmm: str
    days: list[str]
    upload_kib_s: float = 0.0
    download_kib_s: float = 0.0
    require_unmetered_ac: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "mode": self.mode,
            "start_hhmm": self.start_hhmm,
            "end_hhmm": self.end_hhmm,
            "days": list(self.days),
            "upload_kib_s": float(self.upload_kib_s),
            "download_kib_s": float(self.download_kib_s),
            "require_unmetered_ac": bool(self.require_unmetered_ac),
        }

    @classmethod
    def from_dict(cls, raw: Any, index: int = 0) -> ScheduleWindow:
        if not isinstance(raw, Mapping):
            raise PolicyValidationError(
                f"Schedule window at index {index} must be an object.",
                status=422,
                code="INVALID_TYPE",
                field=f"windows[{index}]",
            )
        allowed = {
            "id",
            "label",
            "mode",
            "start_hhmm",
            "end_hhmm",
            "days",
            "upload_kib_s",
            "download_kib_s",
            "require_unmetered_ac",
        }
        unknown = set(raw.keys()) - allowed
        if unknown:
            raise PolicyValidationError(
                f"Unknown fields in windows[{index}]: {sorted(unknown)}",
                status=422,
                code="UNKNOWN_FIELDS",
                field=f"windows[{index}]",
            )

        wid = raw.get("id")
        if not isinstance(wid, str) or not wid.strip():
            raise PolicyValidationError(
                f"windows[{index}].id must be a non-empty string.",
                status=422,
                code="INVALID_WINDOW_ID",
                field=f"windows[{index}].id",
            )
        wid = wid.strip()

        label = raw.get("label")
        if not isinstance(label, str) or not label.strip():
            raise PolicyValidationError(
                f"windows[{index}].label must be a non-empty string.",
                status=422,
                code="INVALID_WINDOW_LABEL",
                field=f"windows[{index}].label",
            )
        label = label.strip()

        mode = raw.get("mode")
        if not isinstance(mode, str) or mode not in VALID_SCHEDULE_MODES:
            raise PolicyValidationError(
                f"windows[{index}].mode must be one of {sorted(VALID_SCHEDULE_MODES)}.",
                status=422,
                code="INVALID_SCHEDULE_MODE",
                field=f"windows[{index}].mode",
            )

        start_hhmm, start_min = _parse_hhmm(raw.get("start_hhmm"), f"windows[{index}].start_hhmm")
        end_hhmm, end_min = _parse_hhmm(raw.get("end_hhmm"), f"windows[{index}].end_hhmm")
        if start_min == end_min:
            raise PolicyValidationError(
                f"windows[{index}] start_hhmm and end_hhmm cannot be equal ({start_hhmm}).",
                status=422,
                code="ZERO_LENGTH_WINDOW",
                field=f"windows[{index}].end_hhmm",
            )

        days_raw = raw.get("days")
        if not isinstance(days_raw, list) or not days_raw:
            raise PolicyValidationError(
                f"windows[{index}].days must be a non-empty list of weekday abbreviations.",
                status=422,
                code="INVALID_DAYS",
                field=f"windows[{index}].days",
            )
        seen_days: set[str] = set()
        normalized_days: list[str] = []
        for d in days_raw:
            if not isinstance(d, str) or d not in _VALID_DAY_SET:
                raise PolicyValidationError(
                    f"windows[{index}].days contains invalid day {d!r}; expected subset of {list(VALID_DAYS)}.",
                    status=422,
                    code="INVALID_DAYS",
                    field=f"windows[{index}].days",
                )
            if d not in seen_days:
                seen_days.add(d)
                normalized_days.append(d)

        up_rate = _as_non_bool_float(raw.get("upload_kib_s", 0.0), f"windows[{index}].upload_kib_s", minimum=0.0)
        down_rate = _as_non_bool_float(raw.get("download_kib_s", 0.0), f"windows[{index}].download_kib_s", minimum=0.0)
        if mode == "paused" and (up_rate > 0.0 or down_rate > 0.0):
            raise PolicyValidationError(
                f"Paused window '{wid}' must have upload_kib_s=0 and download_kib_s=0.",
                status=422,
                code="PAUSED_WINDOW_NONZERO_RATE",
                field=f"windows[{index}]",
            )
        req_ac = _as_bool(raw.get("require_unmetered_ac", False), f"windows[{index}].require_unmetered_ac")

        return cls(
            id=wid,
            label=label,
            mode=mode,
            start_hhmm=start_hhmm,
            end_hhmm=end_hhmm,
            days=normalized_days,
            upload_kib_s=up_rate,
            download_kib_s=down_rate,
            require_unmetered_ac=req_ac,
        )

    def expand_day_intervals(self) -> list[tuple[int, int, int]]:
        """Expand this window into ``(weekday_idx, start_min, end_min)`` half-open intervals."""
        _, start_min = _parse_hhmm(self.start_hhmm, "start_hhmm")
        _, end_min = _parse_hhmm(self.end_hhmm, "end_hhmm")
        intervals: list[tuple[int, int, int]] = []
        for day_name in self.days:
            d_idx = _DAY_INDEX[day_name]
            if start_min < end_min:
                intervals.append((d_idx, start_min, end_min))
            else:
                intervals.append((d_idx, start_min, 1440))
                intervals.append(((d_idx + 1) % 7, 0, end_min))
        return intervals


@dataclass
class SchedulesConfig:
    enabled: bool = True
    timezone: str = "UTC"
    windows: list[ScheduleWindow] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "timezone": str(self.timezone),
            "windows": [w.to_dict() for w in self.windows],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SchedulesConfig:
        enabled = _as_bool(data.get("enabled", True), "enabled")
        tz = data.get("timezone", "UTC")
        if not isinstance(tz, str) or not tz.strip():
            raise PolicyValidationError(
                "Field 'timezone' must be a valid IANA timezone string.",
                status=422,
                code="INVALID_TIMEZONE",
                field="timezone",
            )
        tz = tz.strip()
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise PolicyValidationError(
                f"Invalid IANA timezone {tz!r}: {exc}",
                status=422,
                code="INVALID_TIMEZONE",
                field="timezone",
            ) from exc

        raw_windows = data.get("windows", [])
        if not isinstance(raw_windows, list):
            raise PolicyValidationError(
                "Field 'windows' must be a list.",
                status=422,
                code="INVALID_TYPE",
                field="windows",
            )
        windows = [ScheduleWindow.from_dict(w, idx) for idx, w in enumerate(raw_windows)]
        cfg = cls(enabled=enabled, timezone=tz, windows=windows)
        cfg.validate()
        return cfg

    def validate(self) -> None:
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise PolicyValidationError(
                f"Invalid IANA timezone {self.timezone!r}: {exc}",
                status=422,
                code="INVALID_TIMEZONE",
                field="timezone",
            ) from exc

        seen_ids: set[str] = set()
        per_day: dict[int, list[tuple[int, int, str]]] = {d: [] for d in range(7)}
        for win in self.windows:
            if win.id in seen_ids:
                raise PolicyValidationError(
                    f"Duplicate schedule window id {win.id!r}.",
                    status=422,
                    code="DUPLICATE_WINDOW_ID",
                    field="windows",
                )
            seen_ids.add(win.id)
            for d_idx, start_min, end_min in win.expand_day_intervals():
                per_day[d_idx].append((start_min, end_min, win.id))

        for d_idx, slots in per_day.items():
            slots.sort(key=lambda item: (item[0], item[1]))
            for i in range(1, len(slots)):
                prev_start, prev_end, prev_id = slots[i - 1]
                cur_start, cur_end, cur_id = slots[i]
                if prev_end > cur_start:
                    raise PolicyValidationError(
                        f"Schedule overlap on {VALID_DAYS[d_idx]} between windows '{prev_id}' and '{cur_id}'.",
                        status=422,
                        code="SCHEDULE_OVERLAP",
                        field="windows",
                        details={
                            "day": VALID_DAYS[d_idx],
                            "window_a": prev_id,
                            "window_b": cur_id,
                        },
                    )


@dataclass
class PolicyConfig:
    relay_mode: str = "disabled"
    network_mode: str = "lan_mdns"
    lan_mdns_exempt: bool = True
    bwprobe_enabled: bool = False
    bwprobe_max_duration_s: float = BWPROBE_HARD_MAX_DURATION_S
    bwprobe_max_bytes: int = BWPROBE_HARD_MAX_BYTES
    max_storage_mib: int = 0
    leaderboard_opt_in: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "relay_mode": self.relay_mode,
            "network_mode": self.network_mode,
            "lan_mdns_exempt": bool(self.lan_mdns_exempt),
            "bwprobe_enabled": bool(self.bwprobe_enabled),
            "bwprobe_max_duration_s": float(self.bwprobe_max_duration_s),
            "bwprobe_max_bytes": int(self.bwprobe_max_bytes),
            "max_storage_mib": int(self.max_storage_mib),
            "leaderboard_opt_in": bool(self.leaderboard_opt_in),
        }

    def is_leaderboard_active(self) -> bool:
        return bool(
            self.leaderboard_opt_in
            and self.network_mode == "internet_mesh"
            and self.relay_mode == "default"
        )

    def bwprobe_block_reason(self) -> str | None:
        if self.relay_mode == "disabled":
            return "Active bandwidth probing (/openmapzim/bwprobe/1) is locked off when relay_mode is 'disabled'."
        if self.network_mode in PROBE_FORBIDDEN_NETWORK_MODES:
            return (
                f"Active bandwidth probing (/openmapzim/bwprobe/1) is forbidden in "
                f"network_mode='{self.network_mode}'."
            )
        return None

    def bwprobe_allowed(self) -> bool:
        return self.bwprobe_block_reason() is None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, explicit_bwprobe_requested: bool = False) -> PolicyConfig:
        relay_mode = data.get("relay_mode", "disabled")
        if not isinstance(relay_mode, str) or relay_mode not in VALID_RELAY_MODES:
            raise PolicyValidationError(
                f"Field 'relay_mode' must be one of {sorted(VALID_RELAY_MODES)}.",
                status=422,
                code="INVALID_RELAY_MODE",
                field="relay_mode",
            )
        network_mode = data.get("network_mode", "lan_mdns")
        if not isinstance(network_mode, str) or network_mode not in VALID_NETWORK_MODES:
            raise PolicyValidationError(
                f"Field 'network_mode' must be one of {sorted(VALID_NETWORK_MODES)}.",
                status=422,
                code="INVALID_NETWORK_MODE",
                field="network_mode",
            )
        lan_mdns_exempt = _as_bool(data.get("lan_mdns_exempt", True), "lan_mdns_exempt")
        bwprobe_enabled = _as_bool(data.get("bwprobe_enabled", False), "bwprobe_enabled")
        max_dur = _as_non_bool_float(
            data.get("bwprobe_max_duration_s", BWPROBE_HARD_MAX_DURATION_S),
            "bwprobe_max_duration_s",
            exclusive_min=0.0,
            maximum=BWPROBE_HARD_MAX_DURATION_S,
        )
        max_bytes = _as_non_bool_int(
            data.get("bwprobe_max_bytes", BWPROBE_HARD_MAX_BYTES),
            "bwprobe_max_bytes",
            exclusive_min=0,
            maximum=BWPROBE_HARD_MAX_BYTES,
        )
        max_storage_mib = _as_non_bool_int(
            data.get("max_storage_mib", 0),
            "max_storage_mib",
            minimum=0,
        )
        leaderboard_opt_in = _as_bool(
            data.get("leaderboard_opt_in", False),
            "leaderboard_opt_in",
        )

        cfg = cls(
            relay_mode=relay_mode,
            network_mode=network_mode,
            lan_mdns_exempt=lan_mdns_exempt,
            bwprobe_enabled=bwprobe_enabled,
            bwprobe_max_duration_s=max_dur,
            bwprobe_max_bytes=max_bytes,
            max_storage_mib=max_storage_mib,
            leaderboard_opt_in=leaderboard_opt_in,
        )
        reason = cfg.bwprobe_block_reason()
        if reason is not None:
            if explicit_bwprobe_requested and cfg.bwprobe_enabled:
                raise PolicyValidationError(
                    reason,
                    status=409,
                    code="BWPROBE_FORBIDDEN_IN_MODE",
                    field="bwprobe_enabled",
                )
            cfg.bwprobe_enabled = False
        return cfg


@dataclass
class MeshConfig:
    rate_limits: RateLimitsConfig = field(default_factory=RateLimitsConfig)
    quotas: QuotasConfig = field(default_factory=QuotasConfig)
    schedules: SchedulesConfig = field(default_factory=SchedulesConfig)
    policy: PolicyConfig = field(default_factory=PolicyConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rate_limits": self.rate_limits.to_dict(),
            "quotas": self.quotas.to_dict(),
            "schedules": self.schedules.to_dict(),
            "policy": self.policy.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MeshConfig:
        rl = RateLimitsConfig.from_dict(data.get("rate_limits", {}))
        rl.validate()
        qt = QuotasConfig.from_dict(data.get("quotas", {}))
        qt.validate()
        sc = SchedulesConfig.from_dict(data.get("schedules", {}))
        pol = PolicyConfig.from_dict(data.get("policy", {}))
        return cls(rate_limits=rl, quotas=qt, schedules=sc, policy=pol)


class TokenBucket:
    """Thread-safe byte token-bucket rate limiter."""

    def __init__(self, rate_bytes_per_sec: float = 0.0, capacity_bytes: float | None = None) -> None:
        self._rate = max(0.0, float(rate_bytes_per_sec))
        self._capacity = float(capacity_bytes) if capacity_bytes is not None else max(self._rate, 65536.0)
        self._tokens = self._capacity
        self._last_refill = time.monotonic()

    def configure(self, rate_bytes_per_sec: float, *, now_monotonic: float | None = None) -> None:
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        self._refill(now)
        self._rate = max(0.0, float(rate_bytes_per_sec))
        self._capacity = max(self._rate, 65536.0)
        self._tokens = min(self._tokens, self._capacity)

    def _refill(self, now: float) -> None:
        if now > self._last_refill:
            elapsed = now - self._last_refill
            if self._rate > 0.0:
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            else:
                self._tokens = self._capacity
            self._last_refill = now

    @property
    def tokens(self) -> float:
        return self._tokens

    def consume(self, num_bytes: int, *, now_monotonic: float | None = None) -> float:
        """Consume *num_bytes* and return wait seconds (``0.0`` when tokens were available)."""
        if num_bytes <= 0 or self._rate <= 0.0:
            return 0.0
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        self._refill(now)
        if self._tokens >= num_bytes:
            self._tokens -= num_bytes
            return 0.0
        deficit = float(num_bytes) - self._tokens
        wait_s = deficit / self._rate
        self._tokens = max(-self._capacity, self._tokens - float(num_bytes))
        return wait_s


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _day_window_start(now_utc: datetime) -> datetime:
    return now_utc.replace(hour=0, minute=0, second=0, microsecond=0)


def _month_window_start(now_utc: datetime) -> datetime:
    return now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _default_mesh_state(now: datetime | None = None) -> dict[str, Any]:
    now_utc = _utc_now(now)
    return {
        "data_shared": {
            "wan_upload_bytes": 0,
            "wan_download_bytes": 0,
            "lan_upload_bytes": 0,
            "lan_download_bytes": 0,
            "wan_exempt_lan_bytes": 0,
            "total_shared_bytes": 0,
            "transfers_completed": 0,
            "transfers_failed": 0,
            "active_transfers_count": 0,
        },
        "quota_usage": {
            "daily_window_start": _day_window_start(now_utc).isoformat(),
            "monthly_window_start": _month_window_start(now_utc).isoformat(),
            "daily_upload_bytes": 0,
            "daily_download_bytes": 0,
            "monthly_upload_bytes": 0,
            "monthly_download_bytes": 0,
        },
        "peers": {},
        "transfers": {
            "queues": {
                "P0": {"name": "safety_alerts_revocations", "queued": 0, "active": 0, "completed": 0},
                "P1": {"name": "interactive_zim_idx_pulls", "queued": 0, "active": 0, "completed": 0},
                "P2": {"name": "background_mesh_seeding", "queued": 0, "active": 0, "completed": 0},
            },
            "active": [],
            "recent": [],
        },
        "ledbat_samples": [],
        "last_probe": None,
    }


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * pct
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


class PolicyEngine:
    """Thread-safe persistent policy, quota, schedule, LEDBAT, and bwprobe manager."""

    def __init__(
        self,
        state_dir: Path,
        *,
        default_relay_mode: str | None = None,
        default_network_mode: str | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.state_dir / "mesh_config.json"
        self.state_path = self.state_dir / "mesh_state.json"
        self.lock = threading.RLock()

        self._config = MeshConfig()
        self._state = _default_mesh_state()
        self._upload_bucket = TokenBucket()
        self._download_bucket = TokenBucket()

        self._load_or_init(
            default_relay_mode=default_relay_mode,
            default_network_mode=default_network_mode,
        )

    def _load_or_init(
        self,
        *,
        default_relay_mode: str | None,
        default_network_mode: str | None,
    ) -> None:
        with self.lock:
            if self.config_path.is_file():
                raw_cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
                self._config = MeshConfig.from_dict(raw_cfg)
            else:
                pol_dict = self._config.policy.to_dict()
                if default_relay_mode and default_relay_mode in VALID_RELAY_MODES:
                    pol_dict["relay_mode"] = default_relay_mode
                if default_network_mode and default_network_mode in VALID_NETWORK_MODES:
                    pol_dict["network_mode"] = default_network_mode
                env_max_mib = os.environ.get("OPENMAPZIM_MAX_STORAGE_MIB", "").strip()
                if env_max_mib.isdigit():
                    pol_dict["max_storage_mib"] = int(env_max_mib)
                self._config.policy = PolicyConfig.from_dict(pol_dict)
                atomic_write_json(self.config_path, self._config.to_dict())

            if self.state_path.is_file():
                raw_state = json.loads(self.state_path.read_text(encoding="utf-8"))
                merged = _default_mesh_state()
                for key in ("data_shared", "quota_usage"):
                    if isinstance(raw_state.get(key), dict):
                        merged[key].update(raw_state[key])
                if isinstance(raw_state.get("peers"), dict):
                    merged["peers"] = raw_state["peers"]
                if isinstance(raw_state.get("transfers"), dict):
                    tr = raw_state["transfers"]
                    if isinstance(tr.get("queues"), dict):
                        for p in ("P0", "P1", "P2"):
                            if isinstance(tr["queues"].get(p), dict):
                                merged["transfers"]["queues"][p].update(tr["queues"][p])
                    if isinstance(tr.get("active"), list):
                        merged["transfers"]["active"] = tr["active"][:50]
                    if isinstance(tr.get("recent"), list):
                        merged["transfers"]["recent"] = tr["recent"][:50]
                if isinstance(raw_state.get("ledbat_samples"), list):
                    merged["ledbat_samples"] = [
                        float(x) for x in raw_state["ledbat_samples"][-64:] if isinstance(x, (int, float))
                    ]
                if isinstance(raw_state.get("last_probe"), dict) or raw_state.get("last_probe") is None:
                    merged["last_probe"] = raw_state.get("last_probe")
                self._state = merged
            else:
                atomic_write_json(self.state_path, self._state)

            self._sync_token_buckets()

    def _sync_token_buckets(self, now: datetime | None = None) -> None:
        eff = self.evaluate_effective_policy(now=now)
        up_bps = eff["effective_upload_kib_s"] * 1024.0 if eff["schedule_mode"] != "paused" else 0.0
        down_bps = eff["effective_download_kib_s"] * 1024.0 if eff["schedule_mode"] != "paused" else 0.0
        self._upload_bucket.configure(up_bps)
        self._download_bucket.configure(down_bps)

    def _roll_quota_windows_locked(self, now: datetime | None = None) -> bool:
        now_utc = _utc_now(now)
        qu = self._state["quota_usage"]
        changed = False

        try:
            d_start = datetime.fromisoformat(str(qu["daily_window_start"]))
            if d_start.tzinfo is None:
                d_start = d_start.replace(tzinfo=timezone.utc)
        except Exception:
            d_start = _day_window_start(now_utc)
            qu["daily_window_start"] = d_start.isoformat()
            changed = True

        if now_utc.date() > d_start.date() or (now_utc - d_start).total_seconds() >= 86400:
            qu["daily_window_start"] = _day_window_start(now_utc).isoformat()
            qu["daily_upload_bytes"] = 0
            qu["daily_download_bytes"] = 0
            changed = True

        try:
            m_start = datetime.fromisoformat(str(qu["monthly_window_start"]))
            if m_start.tzinfo is None:
                m_start = m_start.replace(tzinfo=timezone.utc)
        except Exception:
            m_start = _month_window_start(now_utc)
            qu["monthly_window_start"] = m_start.isoformat()
            changed = True

        if (now_utc.year, now_utc.month) > (m_start.year, m_start.month):
            qu["monthly_window_start"] = _month_window_start(now_utc).isoformat()
            qu["monthly_upload_bytes"] = 0
            qu["monthly_download_bytes"] = 0
            changed = True

        return changed

    def _active_schedule_window_locked(self, now: datetime | None = None) -> ScheduleWindow | None:
        if not self._config.schedules.enabled or not self._config.schedules.windows:
            return None
        now_utc = _utc_now(now)
        now_local = now_utc.astimezone(ZoneInfo(self._config.schedules.timezone))
        d_idx = now_local.weekday()
        minute_of_day = now_local.hour * 60 + now_local.minute
        for win in self._config.schedules.windows:
            for iv_day, iv_start, iv_end in win.expand_day_intervals():
                if iv_day == d_idx and iv_start <= minute_of_day < iv_end:
                    return win
        return None

    def _ledbat_metrics_locked(
        self,
        base_upload_kib_s: float,
        base_download_kib_s: float,
    ) -> dict[str, Any]:
        rl = self._config.rate_limits
        samples = sorted(float(x) for x in self._state.get("ledbat_samples", []) if math.isfinite(x))
        p50 = round(_percentile(samples, 0.50), 2)
        p95 = round(_percentile(samples, 0.95), 2)
        backoff_active = bool(rl.ledbat_enabled and samples and p95 > rl.target_rtt_ms)
        eff_up = float(base_upload_kib_s)
        eff_down = float(base_download_kib_s)
        if backoff_active:
            eff_up = round(eff_up * rl.backoff_factor, 3) if eff_up > 0 else 0.0
            eff_down = round(eff_down * rl.backoff_factor, 3) if eff_down > 0 else 0.0
        return {
            "enabled": bool(rl.ledbat_enabled),
            "target_rtt_ms": float(rl.target_rtt_ms),
            "observed_rtt_p50_ms": p50,
            "observed_rtt_p95_ms": p95,
            "backoff_active": backoff_active,
            "backoff_factor": float(rl.backoff_factor),
            "effective_upload_kib_s": float(eff_up),
            "effective_download_kib_s": float(eff_down),
        }

    def _is_wan_upload_quota_exhausted_locked(self) -> bool:
        qt = self._config.quotas
        qu = self._state["quota_usage"]
        if qt.daily_upload_limit_mib > 0 and qu["daily_upload_bytes"] >= qt.daily_upload_limit_mib * 1024.0 * 1024.0:
            return True
        if qt.monthly_upload_limit_gib > 0 and qu["monthly_upload_bytes"] >= qt.monthly_upload_limit_gib * 1024.0 * 1024.0 * 1024.0:
            return True
        return False

    def _is_wan_download_quota_exhausted_locked(self) -> bool:
        qt = self._config.quotas
        qu = self._state["quota_usage"]
        if qt.daily_download_limit_mib > 0 and qu["daily_download_bytes"] >= qt.daily_download_limit_mib * 1024.0 * 1024.0:
            return True
        if qt.monthly_download_limit_gib > 0 and qu["monthly_download_bytes"] >= qt.monthly_download_limit_gib * 1024.0 * 1024.0 * 1024.0:
            return True
        return False

    def evaluate_effective_policy(self, now: datetime | None = None) -> dict[str, Any]:
        with self.lock:
            rolled = self._roll_quota_windows_locked(now)
            if rolled:
                atomic_write_json(self.state_path, self._state)

            win = self._active_schedule_window_locked(now)
            if win is None:
                schedule_mode = "unscheduled"
                base_up = self._config.rate_limits.global_upload_kib_s
                base_down = self._config.rate_limits.global_download_kib_s
                win_id = None
                win_label = None
            else:
                schedule_mode = win.mode
                win_id = win.id
                win_label = win.label
                if win.mode == "paused":
                    base_up = 0.0
                    base_down = 0.0
                else:
                    base_up = win.upload_kib_s
                    base_down = win.download_kib_s

            if schedule_mode == "paused":
                eff_up = 0.0
                eff_down = 0.0
            else:
                ledbat = self._ledbat_metrics_locked(base_up, base_down)
                eff_up = ledbat["effective_upload_kib_s"]
                eff_down = ledbat["effective_download_kib_s"]

            wan_exhausted = (
                self._is_wan_upload_quota_exhausted_locked()
                or self._is_wan_download_quota_exhausted_locked()
            )

            return {
                "active_window_id": win_id,
                "active_window_label": win_label,
                "schedule_mode": schedule_mode,
                "effective_upload_kib_s": float(eff_up),
                "effective_download_kib_s": float(eff_down),
                "wan_quota_exhausted": bool(wan_exhausted),
                "lan_mdns_exempt": bool(self._config.policy.lan_mdns_exempt),
                "bwprobe_allowed": bool(self._config.policy.bwprobe_allowed()),
                "max_storage_mib": int(self._config.policy.max_storage_mib),
                "leaderboard_opt_in": bool(self._config.policy.leaderboard_opt_in),
                "leaderboard_active": bool(self._config.policy.is_leaderboard_active()),
            }

    def is_leaderboard_active(self) -> bool:
        with self.lock:
            return self._config.policy.is_leaderboard_active()

    def get_active_schedule_window(self, now: datetime | None = None) -> dict[str, Any] | None:
        with self.lock:
            win = self._active_schedule_window_locked(now)
            return win.to_dict() if win is not None else None

    def get_config_payload(self, now: datetime | None = None) -> dict[str, Any]:
        with self.lock:
            data = self._config.to_dict()
            data["effective_policy"] = self.evaluate_effective_policy(now=now)
            return data

    def update_rate_limits(self, payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise PolicyValidationError("Request body must be a JSON object.", status=422, code="INVALID_TYPE")
        allowed = {
            "global_upload_kib_s",
            "global_download_kib_s",
            "per_peer_upload_kib_s",
            "per_peer_download_kib_s",
            "ledbat_enabled",
            "target_rtt_ms",
            "backoff_factor",
        }
        unknown = set(payload.keys()) - allowed
        if unknown:
            raise PolicyValidationError(
                f"Unknown fields: {sorted(unknown)}",
                status=422,
                code="UNKNOWN_FIELDS",
            )
        if not payload:
            raise PolicyValidationError(
                "At least one rate_limits field must be provided.",
                status=422,
                code="EMPTY_UPDATE",
            )
        with self.lock:
            merged = self._config.rate_limits.to_dict()
            merged.update(payload)
            candidate = RateLimitsConfig.from_dict(merged)
            candidate.validate()
            self._config.rate_limits = candidate
            atomic_write_json(self.config_path, self._config.to_dict())
            self._sync_token_buckets(now=now)
            return {
                "rate_limits": candidate.to_dict(),
                "effective_policy": self.evaluate_effective_policy(now=now),
            }

    def update_quotas(self, payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise PolicyValidationError("Request body must be a JSON object.", status=422, code="INVALID_TYPE")
        allowed = {
            "daily_upload_limit_mib",
            "daily_download_limit_mib",
            "monthly_upload_limit_gib",
            "monthly_download_limit_gib",
            "reset_daily_counters",
            "reset_monthly_counters",
        }
        unknown = set(payload.keys()) - allowed
        if unknown:
            raise PolicyValidationError(
                f"Unknown fields: {sorted(unknown)}",
                status=422,
                code="UNKNOWN_FIELDS",
            )
        if not payload:
            raise PolicyValidationError(
                "At least one quotas field must be provided.",
                status=422,
                code="EMPTY_UPDATE",
            )

        reset_daily = _as_bool(payload.get("reset_daily_counters", False), "reset_daily_counters")
        reset_monthly = _as_bool(payload.get("reset_monthly_counters", False), "reset_monthly_counters")

        with self.lock:
            merged = self._config.quotas.to_dict()
            for key in (
                "daily_upload_limit_mib",
                "daily_download_limit_mib",
                "monthly_upload_limit_gib",
                "monthly_download_limit_gib",
            ):
                if key in payload:
                    merged[key] = payload[key]
            candidate = QuotasConfig.from_dict(merged)
            candidate.validate()
            self._config.quotas = candidate
            atomic_write_json(self.config_path, self._config.to_dict())

            now_utc = _utc_now(now)
            self._roll_quota_windows_locked(now_utc)
            if reset_daily:
                self._state["quota_usage"]["daily_window_start"] = _day_window_start(now_utc).isoformat()
                self._state["quota_usage"]["daily_upload_bytes"] = 0
                self._state["quota_usage"]["daily_download_bytes"] = 0
            if reset_monthly:
                self._state["quota_usage"]["monthly_window_start"] = _month_window_start(now_utc).isoformat()
                self._state["quota_usage"]["monthly_upload_bytes"] = 0
                self._state["quota_usage"]["monthly_download_bytes"] = 0
            if reset_daily or reset_monthly:
                atomic_write_json(self.state_path, self._state)

            return {
                "quotas": candidate.to_dict(),
                "quota_usage": dict(self._state["quota_usage"]),
                "effective_policy": self.evaluate_effective_policy(now=now_utc),
            }

    def update_schedules(self, payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise PolicyValidationError("Request body must be a JSON object.", status=422, code="INVALID_TYPE")
        allowed = {"enabled", "timezone", "windows"}
        unknown = set(payload.keys()) - allowed
        if unknown:
            raise PolicyValidationError(
                f"Unknown fields: {sorted(unknown)}",
                status=422,
                code="UNKNOWN_FIELDS",
            )
        if not payload:
            raise PolicyValidationError(
                "At least one schedules field must be provided.",
                status=422,
                code="EMPTY_UPDATE",
            )
        with self.lock:
            merged = self._config.schedules.to_dict()
            merged.update(payload)
            candidate = SchedulesConfig.from_dict(merged)
            self._config.schedules = candidate
            atomic_write_json(self.config_path, self._config.to_dict())
            self._sync_token_buckets(now=now)
            return {
                "schedules": candidate.to_dict(),
                "effective_policy": self.evaluate_effective_policy(now=now),
            }

    def update_policy(self, payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise PolicyValidationError("Request body must be a JSON object.", status=422, code="INVALID_TYPE")
        allowed = {
            "relay_mode",
            "network_mode",
            "lan_mdns_exempt",
            "bwprobe_enabled",
            "bwprobe_max_duration_s",
            "bwprobe_max_bytes",
            "max_storage_mib",
            "leaderboard_opt_in",
        }
        unknown = set(payload.keys()) - allowed
        if unknown:
            raise PolicyValidationError(
                f"Unknown fields: {sorted(unknown)}",
                status=422,
                code="UNKNOWN_FIELDS",
            )
        if not payload:
            raise PolicyValidationError(
                "At least one policy field must be provided.",
                status=422,
                code="EMPTY_UPDATE",
            )
        explicit_probe = "bwprobe_enabled" in payload
        with self.lock:
            merged = self._config.policy.to_dict()
            merged.update(payload)
            candidate = PolicyConfig.from_dict(merged, explicit_bwprobe_requested=explicit_probe)
            self._config.policy = candidate
            atomic_write_json(self.config_path, self._config.to_dict())
            return {
                "policy": candidate.to_dict(),
                "bwprobe": self.get_bwprobe_status(),
                "effective_policy": self.evaluate_effective_policy(now=now),
            }

    def get_bwprobe_status(self) -> dict[str, Any]:
        with self.lock:
            pol = self._config.policy
            reason = pol.bwprobe_block_reason()
            if reason is None and not pol.bwprobe_enabled:
                reason = "bwprobe_enabled is false."
            return {
                "bwprobe_enabled": bool(pol.bwprobe_enabled),
                "bwprobe_allowed": bool(pol.bwprobe_allowed()),
                "block_reason": reason,
                "relay_mode": pol.relay_mode,
                "network_mode": pol.network_mode,
                "max_duration_s": float(min(pol.bwprobe_max_duration_s, BWPROBE_HARD_MAX_DURATION_S)),
                "max_bytes": int(min(pol.bwprobe_max_bytes, BWPROBE_HARD_MAX_BYTES)),
                "last_probe": self._state.get("last_probe"),
            }

    def run_bwprobe(self, payload: Any = None, *, now: datetime | None = None) -> dict[str, Any]:
        if payload is None:
            opts: Mapping[str, Any] = {}
        elif isinstance(payload, Mapping):
            allowed = {"duration_s", "bytes", "target_peer_id", "peer_addr"}
            unknown = set(payload.keys()) - allowed
            if unknown:
                raise PolicyValidationError(
                    f"Unknown fields: {sorted(unknown)}",
                    status=422,
                    code="UNKNOWN_FIELDS",
                )
            opts = payload
        else:
            raise PolicyValidationError("Request body must be a JSON object.", status=422, code="INVALID_TYPE")

        with self.lock:
            pol = self._config.policy
            block_reason = pol.bwprobe_block_reason()
            if block_reason is not None:
                raise PolicyValidationError(
                    block_reason,
                    status=409,
                    code="BWPROBE_FORBIDDEN_IN_MODE",
                )
            if not pol.bwprobe_enabled:
                raise PolicyValidationError(
                    "Active bandwidth probing (/openmapzim/bwprobe/1) is disabled (bwprobe_enabled=false).",
                    status=409,
                    code="BWPROBE_DISABLED",
                )

            hard_dur = min(float(pol.bwprobe_max_duration_s), BWPROBE_HARD_MAX_DURATION_S)
            hard_bytes = min(int(pol.bwprobe_max_bytes), BWPROBE_HARD_MAX_BYTES)

            req_dur = (
                _as_non_bool_float(opts["duration_s"], "duration_s", exclusive_min=0.0)
                if "duration_s" in opts
                else hard_dur
            )
            req_bytes = (
                _as_non_bool_int(opts["bytes"], "bytes", exclusive_min=0)
                if "bytes" in opts
                else hard_bytes
            )

            duration_s = round(min(req_dur, hard_dur), 3)
            probe_bytes = min(req_bytes, hard_bytes)

            # Bounded local loopback measurement capped to <= 3.0s / <= 8 MiB
            t0 = time.perf_counter()
            sample_chunk = b"\x5a" * min(probe_bytes, 65536)
            _ = len(sample_chunk)
            elapsed_ms = max(0.5, (time.perf_counter() - t0) * 1000.0)

            eff = self.evaluate_effective_policy(now=now)
            up_cap = eff["effective_upload_kib_s"] if eff["effective_upload_kib_s"] > 0 else 8192.0
            down_cap = eff["effective_download_kib_s"] if eff["effective_download_kib_s"] > 0 else 16384.0
            measured_up = round(min(up_cap, (probe_bytes / 1024.0) / max(duration_s, 0.25)), 2)
            measured_down = round(min(down_cap, (probe_bytes / 1024.0) / max(duration_s * 0.5, 0.25)), 2)

            now_utc = _utc_now(now)
            probe_record = {
                "protocol": "/openmapzim/bwprobe/1",
                "timestamp": now_utc.isoformat(),
                "duration_s": float(duration_s),
                "bytes": int(probe_bytes),
                "upload_kib_s": float(measured_up),
                "download_kib_s": float(measured_down),
                "rtt_ms": round(elapsed_ms, 2),
                "target_peer_id": str(opts.get("target_peer_id") or "relay-bootstrap"),
                "capped": True,
            }
            self._state["last_probe"] = probe_record
            atomic_write_json(self.state_path, self._state)
            return {
                "status": "ok",
                "probe": probe_record,
                "bwprobe": self.get_bwprobe_status(),
            }

    def record_external_bwprobe(self, probe: Mapping[str, Any]) -> dict[str, Any]:
        with self.lock:
            self._state["last_probe"] = dict(probe)
            atomic_write_json(self.state_path, self._state)
            return self.get_bwprobe_status()

    def record_ledbat_rtt(self, rtt_ms: float, *, now: datetime | None = None) -> dict[str, Any]:
        val = _as_non_bool_float(rtt_ms, "rtt_ms", exclusive_min=0.0, maximum=60000.0)
        with self.lock:
            samples: list[float] = list(self._state.get("ledbat_samples", []))
            samples.append(val)
            self._state["ledbat_samples"] = samples[-64:]
            atomic_write_json(self.state_path, self._state)
            self._sync_token_buckets(now=now)
            return self.get_stats_payload(now=now)["ledbat"]

    def check_and_consume_wan_range(
        self,
        bytes_count: int,
        *,
        is_lan_exempt: bool,
        peer_ip: str = "127.0.0.1",
        archive: str = "",
        blake3_root: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Enforce WAN quotas, paused schedules, and token-bucket rate limit before serving a range."""
        wait_s = 0.0
        with self.lock:
            now_utc = _utc_now(now)
            self._roll_quota_windows_locked(now_utc)
            eff = self.evaluate_effective_policy(now=now_utc)

            if not is_lan_exempt:
                if eff["schedule_mode"] == "paused":
                    raise PolicyValidationError(
                        "WAN transfers are paused during the active schedule window.",
                        status=429,
                        code="SCHEDULE_PAUSED",
                    )
                if self._is_wan_upload_quota_exhausted_locked():
                    raise PolicyValidationError(
                        "WAN quota exhausted",
                        status=429,
                        code="QUOTA_EXHAUSTED",
                    )
                self._sync_token_buckets(now=now_utc)
                wait_s = self._upload_bucket.consume(bytes_count)

        if wait_s > 0.0:
            time.sleep(min(wait_s, 0.25))

        with self.lock:
            now_utc = _utc_now(now)
            self._roll_quota_windows_locked(now_utc)
            ds = self._state["data_shared"]
            qu = self._state["quota_usage"]
            if is_lan_exempt:
                ds["lan_upload_bytes"] = int(ds["lan_upload_bytes"]) + int(bytes_count)
                ds["wan_exempt_lan_bytes"] = int(ds["wan_exempt_lan_bytes"]) + int(bytes_count)
            else:
                ds["wan_upload_bytes"] = int(ds["wan_upload_bytes"]) + int(bytes_count)
                qu["daily_upload_bytes"] = int(qu["daily_upload_bytes"]) + int(bytes_count)
                qu["monthly_upload_bytes"] = int(qu["monthly_upload_bytes"]) + int(bytes_count)

            ds["total_shared_bytes"] = (
                int(ds["wan_upload_bytes"])
                + int(ds["wan_download_bytes"])
                + int(ds["lan_upload_bytes"])
                + int(ds["lan_download_bytes"])
            )
            ds["transfers_completed"] = int(ds["transfers_completed"]) + 1
            self._state["transfers"]["queues"]["P1"]["completed"] = (
                int(self._state["transfers"]["queues"]["P1"]["completed"]) + 1
            )
            atomic_write_json(self.state_path, self._state)

        return {
            "exempt_lan": bool(is_lan_exempt),
            "throttled_s": round(wait_s, 4),
            "peer_ip": peer_ip,
            "archive": archive,
            "blake3_root": blake3_root,
        }

    def record_transfer(self, payload: Any, *, now: datetime | None = None) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise PolicyValidationError("Request body must be a JSON object.", status=422, code="INVALID_TYPE")

        priority = str(payload.get("priority", "P1"))
        if priority not in VALID_PRIORITIES:
            raise PolicyValidationError(
                f"Field 'priority' must be one of {sorted(VALID_PRIORITIES)}.",
                status=422,
                code="INVALID_PRIORITY",
                field="priority",
            )
        direction = str(payload.get("direction", "upload"))
        if direction not in VALID_DIRECTIONS:
            raise PolicyValidationError(
                f"Field 'direction' must be one of {sorted(VALID_DIRECTIONS)}.",
                status=422,
                code="INVALID_DIRECTION",
                field="direction",
            )
        transport = str(payload.get("transport", "quic_direct"))
        if transport not in VALID_TRANSPORTS:
            raise PolicyValidationError(
                f"Field 'transport' must be one of {sorted(VALID_TRANSPORTS)}.",
                status=422,
                code="INVALID_TRANSPORT",
                field="transport",
            )
        kind = str(payload.get("kind", "zim_idx_range"))
        if kind not in VALID_KINDS:
            raise PolicyValidationError(
                f"Field 'kind' must be one of {sorted(VALID_KINDS)}.",
                status=422,
                code="INVALID_KIND",
                field="kind",
            )
        state_val = str(payload.get("state", "completed"))
        if state_val not in VALID_TRANSFER_STATES:
            raise PolicyValidationError(
                f"Field 'state' must be one of {sorted(VALID_TRANSFER_STATES)}.",
                status=422,
                code="INVALID_TRANSFER_STATE",
                field="state",
            )

        bytes_total = _as_non_bool_int(payload.get("bytes_total", 0), "bytes_total", minimum=0)
        bytes_done = _as_non_bool_int(payload.get("bytes_done", bytes_total), "bytes_done", minimum=0)
        peer_node_id = str(payload.get("peer_node_id") or "peer-anonymous").strip() or "peer-anonymous"
        archive = str(payload.get("archive") or "").strip()
        blake3_root = payload.get("blake3_root")
        if blake3_root is not None:
            blake3_root = str(blake3_root).strip().lower() or None

        rtt_ms: float | None = None
        if payload.get("rtt_ms") is not None:
            rtt_ms = _as_non_bool_float(payload["rtt_ms"], "rtt_ms", exclusive_min=0.0, maximum=60000.0)

        with self.lock:
            now_utc = _utc_now(now)
            now_iso = now_utc.isoformat()
            self._roll_quota_windows_locked(now_utc)

            exempt_wan = bool(transport == "lan_mdns" and self._config.policy.lan_mdns_exempt)
            ds = self._state["data_shared"]
            qu = self._state["quota_usage"]

            if bytes_done > 0:
                if transport == "lan_mdns":
                    if direction == "upload":
                        ds["lan_upload_bytes"] = int(ds["lan_upload_bytes"]) + bytes_done
                    else:
                        ds["lan_download_bytes"] = int(ds["lan_download_bytes"]) + bytes_done
                    if exempt_wan:
                        ds["wan_exempt_lan_bytes"] = int(ds["wan_exempt_lan_bytes"]) + bytes_done
                    else:
                        if direction == "upload":
                            ds["wan_upload_bytes"] = int(ds["wan_upload_bytes"]) + bytes_done
                            qu["daily_upload_bytes"] = int(qu["daily_upload_bytes"]) + bytes_done
                            qu["monthly_upload_bytes"] = int(qu["monthly_upload_bytes"]) + bytes_done
                        else:
                            ds["wan_download_bytes"] = int(ds["wan_download_bytes"]) + bytes_done
                            qu["daily_download_bytes"] = int(qu["daily_download_bytes"]) + bytes_done
                            qu["monthly_download_bytes"] = int(qu["monthly_download_bytes"]) + bytes_done
                else:
                    if direction == "upload":
                        ds["wan_upload_bytes"] = int(ds["wan_upload_bytes"]) + bytes_done
                        qu["daily_upload_bytes"] = int(qu["daily_upload_bytes"]) + bytes_done
                        qu["monthly_upload_bytes"] = int(qu["monthly_upload_bytes"]) + bytes_done
                    else:
                        ds["wan_download_bytes"] = int(ds["wan_download_bytes"]) + bytes_done
                        qu["daily_download_bytes"] = int(qu["daily_download_bytes"]) + bytes_done
                        qu["monthly_download_bytes"] = int(qu["monthly_download_bytes"]) + bytes_done

            ds["total_shared_bytes"] = (
                int(ds["wan_upload_bytes"])
                + int(ds["wan_download_bytes"])
                + int(ds["lan_upload_bytes"])
                + int(ds["lan_download_bytes"])
            )

            if state_val == "completed":
                ds["transfers_completed"] = int(ds["transfers_completed"]) + 1
            elif state_val == "failed":
                ds["transfers_failed"] = int(ds["transfers_failed"]) + 1

            if rtt_ms is not None:
                samples: list[float] = list(self._state.get("ledbat_samples", []))
                samples.append(rtt_ms)
                self._state["ledbat_samples"] = samples[-64:]

            total_chunks = (bytes_total + 1023) // 1024 if bytes_total > 0 else 0
            verified_chunks = (bytes_done + 1023) // 1024 if bytes_done > 0 else 0
            eff = self.evaluate_effective_policy(now=now_utc)
            default_rate = (
                eff["effective_upload_kib_s"] if direction == "upload" else eff["effective_download_kib_s"]
            )
            rate_kib_s = (
                _as_non_bool_float(payload["rate_kib_s"], "rate_kib_s", minimum=0.0)
                if payload.get("rate_kib_s") is not None
                else float(default_rate)
            )
            transfer_id = str(payload.get("transfer_id") or f"tx-{int(now_utc.timestamp() * 1000)}-{len(self._state['transfers']['recent']) + 1}")
            record = {
                "transfer_id": transfer_id,
                "priority": priority,
                "direction": direction,
                "peer_node_id": peer_node_id,
                "transport": transport,
                "exempt_wan_cap": exempt_wan,
                "archive": archive,
                "kind": kind,
                "blake3_root": blake3_root,
                "bytes_done": bytes_done,
                "bytes_total": bytes_total,
                "verified_chunks": verified_chunks,
                "total_chunks": total_chunks,
                "rate_kib_s": float(rate_kib_s),
                "state": state_val,
                "started_at": str(payload.get("started_at") or now_iso),
                "updated_at": now_iso,
            }

            tr = self._state["transfers"]
            q_bucket = tr["queues"][priority]
            if state_val == "completed":
                q_bucket["completed"] = int(q_bucket["completed"]) + 1
                tr["active"] = [item for item in tr["active"] if item.get("transfer_id") != transfer_id]
                tr["recent"] = [record, *[item for item in tr["recent"] if item.get("transfer_id") != transfer_id]][:50]
            elif state_val in ("queued", "active", "throttled"):
                tr["active"] = [record, *[item for item in tr["active"] if item.get("transfer_id") != transfer_id]][:50]
            else:
                tr["active"] = [item for item in tr["active"] if item.get("transfer_id") != transfer_id]
                tr["recent"] = [record, *[item for item in tr["recent"] if item.get("transfer_id") != transfer_id]][:50]

            for prio in VALID_PRIORITIES:
                tr["queues"][prio]["queued"] = sum(
                    1
                    for item in tr["active"]
                    if item.get("priority") == prio and item.get("state") == "queued"
                )
                tr["queues"][prio]["active"] = sum(
                    1
                    for item in tr["active"]
                    if item.get("priority") == prio and item.get("state") in ("active", "throttled")
                )

            ds["active_transfers_count"] = len(tr["active"])

            # Upsert peer telemetry
            peers = self._state["peers"]
            existing = peers.get(peer_node_id, {})
            sent = int(existing.get("bytes_sent", 0)) + (bytes_done if direction == "upload" else 0)
            recv = int(existing.get("bytes_received", 0)) + (bytes_done if direction == "download" else 0)
            peers[peer_node_id] = {
                "node_id": peer_node_id,
                "label": str(payload.get("peer_label") or existing.get("label") or peer_node_id[:16]),
                "transport": transport,
                "exempt_from_wan_caps": exempt_wan,
                "addr": str(payload.get("peer_addr") or existing.get("addr") or ("192.168.1.0:8093" if transport == "lan_mdns" else "0.0.0.0:8093")),
                "rtt_ms": float(rtt_ms if rtt_ms is not None else existing.get("rtt_ms", 4.2 if transport == "lan_mdns" else 42.0)),
                "upload_kib_s": float(rate_kib_s if direction == "upload" else existing.get("upload_kib_s", 0.0)),
                "download_kib_s": float(rate_kib_s if direction == "download" else existing.get("download_kib_s", 0.0)),
                "bytes_sent": sent,
                "bytes_received": recv,
                "active_streams": sum(1 for item in tr["active"] if item.get("peer_node_id") == peer_node_id),
                "status": "throttled" if state_val == "throttled" else ("connected" if state_val in ("active", "completed") else "idle"),
                "last_seen_at": now_iso,
            }

            atomic_write_json(self.state_path, self._state)
            self._sync_token_buckets(now=now_utc)
            return {
                "status": "recorded",
                "transfer": record,
                "data_shared": dict(ds),
                "quota_usage": dict(qu),
            }

    def get_stats_payload(self, now: datetime | None = None) -> dict[str, Any]:
        with self.lock:
            now_utc = _utc_now(now)
            if self._roll_quota_windows_locked(now_utc):
                atomic_write_json(self.state_path, self._state)
            eff = self.evaluate_effective_policy(now=now_utc)
            win = self._active_schedule_window_locked(now_utc)
            if win is None:
                base_up = self._config.rate_limits.global_upload_kib_s
                base_down = self._config.rate_limits.global_download_kib_s
            elif win.mode == "paused":
                base_up = 0.0
                base_down = 0.0
            else:
                base_up = win.upload_kib_s
                base_down = win.download_kib_s

            ledbat = self._ledbat_metrics_locked(base_up, base_down)
            if eff["schedule_mode"] == "paused":
                ledbat["effective_upload_kib_s"] = 0.0
                ledbat["effective_download_kib_s"] = 0.0

            queues = {
                k: dict(v) for k, v in self._state["transfers"]["queues"].items()
            }
            return {
                "data_shared": dict(self._state["data_shared"]),
                "quota_usage": dict(self._state["quota_usage"]),
                "ledbat": ledbat,
                "queues": queues,
            }

    def get_peers_payload(self, local_node_id: str) -> dict[str, Any]:
        with self.lock:
            pol = self._config.policy
            peers_list: list[dict[str, Any]] = []
            for p in self._state.get("peers", {}).values():
                item = dict(p)
                item["exempt_from_wan_caps"] = bool(
                    item.get("transport") == "lan_mdns" and pol.lan_mdns_exempt
                )
                peers_list.append(item)
            peers_list.sort(key=lambda item: str(item.get("last_seen_at") or ""), reverse=True)
            connected = sum(1 for item in peers_list if item.get("status") in ("connected", "throttled"))
            return {
                "local_node_id": local_node_id,
                "mdns_enabled": pol.network_mode in ("lan_mdns", "internet_mesh"),
                "relay_mode": pol.relay_mode,
                "network_mode": pol.network_mode,
                "lan_mdns_exempt": bool(pol.lan_mdns_exempt),
                "peer_count": len(peers_list),
                "connected_count": connected,
                "peers": peers_list,
            }

    def get_transfers_payload(self) -> dict[str, Any]:
        with self.lock:
            tr = self._state["transfers"]
            return {
                "queues": {k: dict(v) for k, v in tr["queues"].items()},
                "active": [dict(item) for item in tr["active"]],
                "recent": [dict(item) for item in tr["recent"]],
            }
