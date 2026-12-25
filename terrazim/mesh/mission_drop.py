"""Field Mission Drop (NoSignalDrop) pure-stdlib protocol contracts and helpers.

Mirrors the Rust `MissionQrPayload` and `MissionManifestV1` schemas in
`rust/openmapzim-iroh/src/ticket.rs`.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import zlib
from typing import Any, Iterable, Mapping, Sequence

MAX_QR_URI_BYTES = 520
INLINE_QR_PIVOT_BYTES = 260
MAX_MANIFEST_BYTES = 4096

MISSION_MANIFEST_SCHEMA = "nosignalmaps.mission-manifest.v1"
MISSION_MANIFEST_SHARE_SCOPE = "manifest_only"

QR_SCHEME_PRIMARY = "nosignalmaps://m?v=1&d="
QR_SCHEME_LEGACY = "terrazim://m?v=1&d="

BAO_CHUNK_GROUP_BYTES = 16 * 1024
MOBILE_IDLE_AUTO_STOP_SECONDS = 600
MOBILE_MIN_BATTERY_PCT = 20

ALLOWED_WIFI_SECURITY: tuple[str, ...] = ("WPA2", "WPA3", "WPA", "nopass")
ALLOWED_AOI_MODES: tuple[str, ...] = ("full_pack", "polygon", "pace_bullseye")
ALLOWED_PACK_FORMATS: tuple[str, ...] = ("zim", "mbtiles", "tak_zip", "gpx", "kml")


def _is_valid_hex_64(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in value)


def _has_disallowed_wifi_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or ch == ";" for ch in value)


def _escape_wifi_qr_field(value: str) -> str:
    return value.replace("\\", "\\\\").replace(",", "\\,").replace(":", "\\:")


def _is_forbidden_pack_filename(name: Any) -> bool:
    if not isinstance(name, str):
        return True
    trimmed = name.strip()
    if (
        not trimmed
        or "/" in trimmed
        or "\\" in trimmed
        or ".." in trimmed
        or "\x00" in trimmed
    ):
        return True
    return trimmed.lower().startswith("personal_tracks")


def _parse_iso_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class WifiHotspotSpec:
    """Ephemeral field hotspot credentials embedded in Mission QR `w`."""

    ssid: str
    password: str = ""
    security: str = "WPA2"

    def validate(self) -> None:
        if not isinstance(self.ssid, str) or not self.ssid:
            raise ValueError("Wi-Fi SSID must be non-empty")
        if len(self.ssid) > 32 or len(self.ssid.encode("utf-8")) > 32:
            raise ValueError("Wi-Fi SSID must be <= 32 characters/bytes")
        if _has_disallowed_wifi_chars(self.ssid):
            raise ValueError("Wi-Fi SSID contains disallowed control characters or semicolon")
        if not isinstance(self.password, str):
            raise ValueError("Wi-Fi password must be a string")
        if _has_disallowed_wifi_chars(self.password):
            raise ValueError("Wi-Fi password contains disallowed control characters or semicolon")
        if self.security not in ALLOWED_WIFI_SECURITY:
            raise ValueError(f"Unsupported Wi-Fi security: {self.security!r}")
        if self.security == "nopass":
            if self.password != "":
                raise ValueError("Wi-Fi password must be empty when security is 'nopass'")
        else:
            pw_len = len(self.password)
            if pw_len != 0 and not (8 <= pw_len <= 63):
                raise ValueError("Wi-Fi password must be empty or 8..63 characters")

    def to_compact_tuple(self, *, include_security: bool = True) -> list[str]:
        self.validate()
        if include_security:
            return [self.ssid, self.password, self.security]
        return [self.ssid, self.password]

    @classmethod
    def from_compact_tuple(cls, raw: Sequence[str] | WifiHotspotSpec) -> WifiHotspotSpec:
        if isinstance(raw, cls):
            raw.validate()
            return raw
        if not isinstance(raw, (list, tuple)) or len(raw) not in (2, 3):
            raise ValueError("Wi-Fi hotspot tuple `w` must have 2 or 3 elements")
        ssid = raw[0]
        password = raw[1]
        security = raw[2] if len(raw) == 3 else "WPA2"
        spec = cls(ssid=ssid, password=password, security=security)
        spec.validate()
        return spec


def format_wifi_qr_string(ssid: str, password: str, security: str = "WPA2") -> str:
    """Format a stock-camera compatible `WIFI:T:...;S:...;P:...;;` fallback QR string."""
    spec = WifiHotspotSpec(ssid=ssid, password=password, security=security)
    spec.validate()
    sec_token = "nopass" if spec.security == "nopass" else "WPA"
    esc_ssid = _escape_wifi_qr_field(spec.ssid)
    if sec_token == "nopass":
        return f"WIFI:T:nopass;S:{esc_ssid};;"
    esc_pass = _escape_wifi_qr_field(spec.password)
    return f"WIFI:T:{sec_token};S:{esc_ssid};P:{esc_pass};;"


def build_mission_qr_uri(
    iroh: str = "",
    *,
    m: str | None = None,
    n: str | None = None,
    b: Sequence[float] | None = None,
    g: str | None = None,
    p: Sequence[Sequence[float]] | None = None,
    l: Sequence[str] | None = None,
    z: int | None = None,
    r: str | None = None,
    w: WifiHotspotSpec | Sequence[str] | None = None,
    s: str | None = None,
    t: str | None = None,
    enforce_budget: bool = True,
) -> str:
    """Encode a Mission QR v1 URI (`nosignalmaps://m?v=1&d=<base64url(zlib-JSON)>`)."""
    payload: dict[str, Any] = {"iroh": iroh}
    if m is not None:
        if not _is_valid_hex_64(m):
            raise ValueError("Mission manifest root `m` must be 64 hex characters")
        payload["m"] = m
    if n is not None:
        payload["n"] = n
    if b is not None:
        if len(b) != 4:
            raise ValueError("Bounds `b` must have 4 elements [west, south, east, north]")
        payload["b"] = [float(x) for x in b]
    if g is not None:
        payload["g"] = g
    if p is not None:
        pins: list[list[float]] = []
        for pin in p:
            if len(pin) != 4:
                raise ValueError("Each PACE pin in `p` must have 4 elements [role_idx, lat, lon, rings_bitmask]")
            pins.append([float(x) for x in pin])
        payload["p"] = pins
    if l is not None:
        payload["l"] = [str(item) for item in l]
    if z is not None:
        if not (0 <= int(z) <= 255):
            raise ValueError("Zoom `z` must be a uint8 (0..255)")
        payload["z"] = int(z)
    if r is not None:
        payload["r"] = r
    if w is not None:
        spec = WifiHotspotSpec.from_compact_tuple(w)
        include_sec = isinstance(w, WifiHotspotSpec) or len(w) == 3
        payload["w"] = spec.to_compact_tuple(include_security=include_sec)
    if s is not None:
        payload["s"] = s
    if t is not None:
        payload["t"] = t

    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw, level=9)
    b64 = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    uri = f"{QR_SCHEME_PRIMARY}{b64}"
    if enforce_budget and len(uri.encode("utf-8")) > MAX_QR_URI_BYTES:
        raise ValueError(
            f"Mission QR URI exceeds hard budget: {len(uri.encode('utf-8'))} > {MAX_QR_URI_BYTES} bytes"
        )
    return uri


def decode_mission_qr_uri(uri: str) -> dict[str, Any]:
    """Decode `nosignalmaps://m?v=1&d=...` (or legacy `terrazim://m?v=1&d=...`)."""
    trimmed = uri.strip()
    if trimmed.startswith(QR_SCHEME_PRIMARY):
        b64 = trimmed[len(QR_SCHEME_PRIMARY) :]
    elif trimmed.startswith(QR_SCHEME_LEGACY):
        b64 = trimmed[len(QR_SCHEME_LEGACY) :]
    else:
        raise ValueError(
            f"URI must start with {QR_SCHEME_PRIMARY!r} or legacy {QR_SCHEME_LEGACY!r}"
        )

    pad = "=" * ((4 - (len(b64) % 4)) % 4)
    compressed = base64.urlsafe_b64decode(b64 + pad)
    raw = zlib.decompress(compressed)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Decoded Mission QR payload must be a JSON object")

    data.setdefault("iroh", "")
    if "w" in data and data["w"] is not None:
        WifiHotspotSpec.from_compact_tuple(data["w"])
    if "m" in data and data["m"] is not None and not _is_valid_hex_64(data["m"]):
        raise ValueError("Mission manifest root `m` must be 64 hex characters")
    return data


def build_mission_manifest(
    *,
    mission_name: str,
    aoi: Mapping[str, Any],
    packs: Sequence[Mapping[str, Any]],
    created_at: str | None = None,
    expires_at: str | None = None,
    routes: Sequence[Any] | None = None,
    alerts: Any | None = None,
    fallback_http_url: str | None = None,
    share_scope: str = MISSION_MANIFEST_SHARE_SCOPE,
    schema: str = MISSION_MANIFEST_SCHEMA,
    manifest_version: int = 1,
) -> dict[str, Any]:
    """Construct and validate a `nosignalmaps.mission-manifest.v1` JSON object."""
    ts = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest: dict[str, Any] = {
        "schema": schema,
        "manifest_version": manifest_version,
        "mission_name": mission_name,
        "created_at": ts,
        "share_scope": share_scope,
        "aoi": dict(aoi),
        "packs": [dict(p) for p in packs],
    }
    if expires_at is not None:
        manifest["expires_at"] = expires_at
    if routes is not None:
        manifest["routes"] = list(routes)
    if alerts is not None:
        manifest["alerts"] = alerts
    if fallback_http_url is not None:
        manifest["fallback_http_url"] = fallback_http_url
    validate_mission_manifest(manifest)
    return manifest


def validate_mission_manifest(
    manifest: Mapping[str, Any],
    *,
    now: datetime | str | None = None,
    check_expiry: bool = False,
) -> int:
    """Validate a Mission Manifest v1 dict and return its compact JSON byte size."""
    if not isinstance(manifest, Mapping):
        raise ValueError("Manifest must be a mapping")
    if manifest.get("schema") != MISSION_MANIFEST_SCHEMA:
        raise ValueError(
            f"Unsupported manifest schema: {manifest.get('schema')!r} "
            f"(expected {MISSION_MANIFEST_SCHEMA!r})"
        )
    if manifest.get("manifest_version") != 1:
        raise ValueError(f"Unsupported manifest_version: {manifest.get('manifest_version')!r}")
    if manifest.get("share_scope") != MISSION_MANIFEST_SHARE_SCOPE:
        raise ValueError(
            f"Invalid share_scope: {manifest.get('share_scope')!r} "
            f"(expected {MISSION_MANIFEST_SHARE_SCOPE!r})"
        )
    mission_name = manifest.get("mission_name")
    if not isinstance(mission_name, str) or not mission_name.strip():
        raise ValueError("mission_name must be a non-empty string")

    aoi = manifest.get("aoi")
    if not isinstance(aoi, Mapping):
        raise ValueError("aoi must be a mapping")
    if aoi.get("mode") not in ALLOWED_AOI_MODES:
        raise ValueError(f"Invalid aoi.mode: {aoi.get('mode')!r}")
    pace_locations = aoi.get("pace_locations")
    if pace_locations is not None:
        if not isinstance(pace_locations, list) or len(pace_locations) > 4:
            raise ValueError("aoi.pace_locations supports at most 4 PACE pins")
        for pin in pace_locations:
            role_idx = pin.get("role_idx")
            lat = pin.get("lat")
            lon = pin.get("lon")
            if not isinstance(role_idx, int) or isinstance(role_idx, bool) or not (0 <= role_idx <= 3):
                raise ValueError(f"Invalid PACE role_idx: {role_idx!r}")
            if not isinstance(lat, (int, float)) or not (-90.0 <= float(lat) <= 90.0):
                raise ValueError(f"Invalid PACE latitude: {lat!r}")
            if not isinstance(lon, (int, float)) or not (-180.0 <= float(lon) <= 180.0):
                raise ValueError(f"Invalid PACE longitude: {lon!r}")

    packs = manifest.get("packs")
    if not isinstance(packs, list) or len(packs) == 0:
        raise ValueError("Mission manifest must include at least one pack")
    for pack in packs:
        if not isinstance(pack, Mapping):
            raise ValueError("Each pack entry must be a mapping")
        filename = pack.get("filename")
        if _is_forbidden_pack_filename(filename):
            raise ValueError(f"Forbidden pack filename in manifest: {filename!r}")
        if pack.get("format") not in ALLOWED_PACK_FORMATS:
            raise ValueError(f"Unsupported pack format: {pack.get('format')!r}")
        if not _is_valid_hex_64(pack.get("blake3_root")):
            raise ValueError(f"Pack {filename!r} blake3_root must be 64 hex characters")
        idx_root = pack.get("idx_blake3_root")
        if idx_root is not None and not _is_valid_hex_64(idx_root):
            raise ValueError(f"Pack {filename!r} idx_blake3_root must be 64 hex characters")
        size_bytes = pack.get("size_bytes")
        if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes < 0:
            raise ValueError(f"Pack {filename!r} size_bytes must be a non-negative integer")

    if manifest.get("expires_at") is not None:
        expires_at = _parse_iso_utc(manifest["expires_at"])
        created_raw = manifest.get("created_at")
        if isinstance(created_raw, str) and created_raw.strip():
            created_at = _parse_iso_utc(created_raw)
            if expires_at <= created_at:
                raise ValueError("Mission manifest expires_at must be after created_at")
        if check_expiry or now is not None:
            ref_now = _parse_iso_utc(now) if now is not None else datetime.now(timezone.utc)
            if expires_at < ref_now:
                raise ValueError(f"Mission manifest expired at {manifest['expires_at']}")

    encoded = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ValueError(
            f"Mission manifest JSON exceeds {MAX_MANIFEST_BYTES} bytes: {len(encoded)} bytes"
        )
    return len(encoded)


def filter_manifest_packs(
    manifest: Mapping[str, Any],
    selected_layers: Iterable[str],
) -> list[dict[str, Any]]:
    """Return packs matching receiver-selected layers (plus any `required=True` packs)."""
    validate_mission_manifest(manifest)
    allowed = {str(layer).strip().lower() for layer in selected_layers}
    result: list[dict[str, Any]] = []
    for pack in manifest["packs"]:
        layer = str(pack.get("layer", "")).strip().lower()
        if pack.get("required", True) or layer in allowed:
            result.append(dict(pack))
    return result


def select_qr_mode(
    *,
    inline_payload: Mapping[str, Any] | None = None,
    packs: Sequence[Mapping[str, Any]] | None = None,
    manifest_root: str | None = None,
    pivot_bytes: int = INLINE_QR_PIVOT_BYTES,
) -> dict[str, Any]:
    """Choose inline QR mode vs. Mission Manifest QR mode (`m`)."""
    inline_bytes = 0
    if inline_payload is not None:
        uri = build_mission_qr_uri(
            iroh=str(inline_payload.get("iroh", "")),
            m=inline_payload.get("m"),
            n=inline_payload.get("n"),
            b=inline_payload.get("b"),
            g=inline_payload.get("g"),
            p=inline_payload.get("p"),
            l=inline_payload.get("l"),
            z=inline_payload.get("z"),
            r=inline_payload.get("r"),
            w=inline_payload.get("w"),
            s=inline_payload.get("s"),
            t=inline_payload.get("t"),
            enforce_budget=False,
        )
        inline_bytes = len(uri.encode("utf-8"))

    pack_count = len(packs) if packs is not None else 0
    if pack_count > 1:
        mode = "manifest"
        reason = "multi_pack"
    elif inline_bytes > pivot_bytes:
        mode = "manifest"
        reason = "exceeds_inline_pivot_bytes"
    else:
        mode = "inline"
        reason = "within_inline_budget"

    return {
        "mode": mode,
        "reason": reason,
        "inline_bytes": inline_bytes,
        "pivot_bytes": pivot_bytes,
        "pack_count": pack_count,
        "manifest_root": manifest_root,
    }


def plan_virtual_range_pull(
    idx_entries: Mapping[Any, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
    aoi_tiles: Iterable[Any],
    local_chunk_hashes: Iterable[str] | None = None,
    *,
    chunk_size: int = BAO_CHUNK_GROUP_BYTES,
) -> dict[str, Any]:
    """Compute minimal coalesced 16 KiB BAO byte ranges for virtual PACE/polygon pulls.

    Performs zero `.zip` creation and skips chunks already present in `local_chunk_hashes`.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    entry_map: dict[Any, Mapping[str, Any]] = {}
    total_archive_bytes = 0
    if isinstance(idx_entries, Mapping):
        for key, entry in idx_entries.items():
            entry_map[key] = entry
            end = int(entry["offset"]) + int(entry["length"])
            if end > total_archive_bytes:
                total_archive_bytes = end
    else:
        for entry in idx_entries:
            key = entry.get("tile", entry.get("key", entry.get("id")))
            entry_map[key] = entry
            end = int(entry["offset"]) + int(entry["length"])
            if end > total_archive_bytes:
                total_archive_bytes = end

    owned = {str(h).lower() for h in (local_chunk_hashes or ())}
    seen_tiles: set[Any] = set()
    tiles_requested: list[Any] = []
    tiles_skipped_local: list[Any] = []
    tiles_missing_index: list[Any] = []
    chunk_intervals: list[tuple[int, int, Any]] = []
    chunks_skipped = 0

    for tile in aoi_tiles:
        if tile in seen_tiles:
            continue
        seen_tiles.add(tile)
        entry = entry_map.get(tile)
        if entry is None:
            tiles_missing_index.append(tile)
            continue
        chunk_hash = entry.get("chunk_hash", entry.get("blake3"))
        if chunk_hash is not None and str(chunk_hash).lower() in owned:
            tiles_skipped_local.append(tile)
            chunks_skipped += 1
            continue
        offset = int(entry["offset"])
        length = int(entry["length"])
        if offset < 0 or length <= 0:
            raise ValueError(f"Invalid tile byte range for {tile!r}: offset={offset}, length={length}")
        aligned_start = (offset // chunk_size) * chunk_size
        aligned_end = ((offset + length + chunk_size - 1) // chunk_size) * chunk_size
        tiles_requested.append(tile)
        chunk_intervals.append((aligned_start, aligned_end, tile))

    chunk_intervals.sort(key=lambda item: (item[0], item[1]))
    missing_ranges: list[dict[str, Any]] = []
    for start, end, tile in chunk_intervals:
        if missing_ranges and start <= missing_ranges[-1]["end"]:
            if end > missing_ranges[-1]["end"]:
                missing_ranges[-1]["end"] = end
                missing_ranges[-1]["length"] = end - missing_ranges[-1]["start"]
            missing_ranges[-1]["tiles"].append(tile)
        else:
            missing_ranges.append(
                {
                    "start": start,
                    "end": end,
                    "length": end - start,
                    "tiles": [tile],
                }
            )

    bytes_to_fetch = sum(r["length"] for r in missing_ranges)
    chunks_needed = sum((r["length"] + chunk_size - 1) // chunk_size for r in missing_ranges)
    bytes_saved = max(0, total_archive_bytes - bytes_to_fetch)

    return {
        "transfer_format": "bao_range_virtual",
        "zip_created": False,
        "chunk_size": chunk_size,
        "missing_ranges": missing_ranges,
        "tiles_requested": tiles_requested,
        "tiles_skipped_local": tiles_skipped_local,
        "tiles_missing_index": tiles_missing_index,
        "chunks_needed": chunks_needed,
        "chunks_skipped": chunks_skipped,
        "bytes_to_fetch": bytes_to_fetch,
        "total_archive_bytes": total_archive_bytes,
        "bytes_saved": bytes_saved,
    }


def select_field_transport(
    platform: str,
    on_shared_lan: bool = False,
    has_cell_signal: bool = False,
) -> dict[str, Any]:
    """Return the canonical guided transport plan for server/Android/iOS field drops."""
    plat = platform.strip().lower()
    if plat == "server" or on_shared_lan:
        if plat not in ("server", "android", "ios"):
            raise ValueError(f"Unsupported platform: {platform!r}")
        return {
            "platform": plat,
            "transport": "lan_direct",
            "discovery": "lan_mdns",
            "requires_hotspot": False,
            "embed_wifi_tuple": False,
            "supports_one_scan_qr": True,
            "fallback_http_path": "/drop",
            "stock_camera_fallback": False,
            "has_cell_signal": bool(has_cell_signal),
        }
    if plat == "android":
        return {
            "platform": "android",
            "transport": "android_local_only_hotspot",
            "discovery": "wifi_network_specifier",
            "hotspot_api": "WifiManager.startLocalOnlyHotspot",
            "requires_cell_signal": False,
            "requires_hotspot": True,
            "embed_wifi_tuple": True,
            "supports_one_scan_qr": True,
            "fallback_http_path": "/drop",
            "stock_camera_fallback": True,
            "has_cell_signal": bool(has_cell_signal),
        }
    if plat == "ios":
        return {
            "platform": "ios",
            "transport": "ios_guided_hotspot_or_multipeer",
            "discovery": "multipeer_or_guided_wifi",
            "hotspot_api": "NEHotspotConfigurationManager",
            "peer_fallback": "MultipeerConnectivity",
            "requires_cell_signal": False,
            "requires_hotspot": True,
            "embed_wifi_tuple": True,
            "personal_hotspot_available": bool(has_cell_signal),
            "supports_one_scan_qr": True,
            "fallback_http_path": "/drop",
            "stock_camera_fallback": True,
            "has_cell_signal": bool(has_cell_signal),
        }
    raise ValueError(f"Unsupported platform: {platform!r}")


def evaluate_mobile_share_guardrails(
    idle_seconds: float,
    battery_pct: float,
    charging: bool = False,
) -> dict[str, Any]:
    """Enforce mobile share idle auto-stop (`600s`) and low-battery cutoff (`< 20%`)."""
    if idle_seconds < 0:
        raise ValueError("idle_seconds must be non-negative")
    if not (0.0 <= battery_pct <= 100.0):
        raise ValueError("battery_pct must be between 0 and 100")

    idle_stop = idle_seconds >= MOBILE_IDLE_AUTO_STOP_SECONDS
    low_battery_stop = (not charging) and (battery_pct < MOBILE_MIN_BATTERY_PCT)
    reasons: list[str] = []
    if idle_stop:
        reasons.append("idle_timeout_600s")
    if low_battery_stop:
        reasons.append("low_battery_under_20pct")

    should_stop = idle_stop or low_battery_stop
    warnings: list[str] = []
    if charging and battery_pct < MOBILE_MIN_BATTERY_PCT:
        warnings.append("low_battery_charging")
    return {
        "allow_seeding": not should_stop,
        "should_stop": should_stop,
        "reasons": reasons,
        "warnings": warnings,
        "idle_seconds": idle_seconds,
        "battery_pct": battery_pct,
        "charging": bool(charging),
        "idle_limit_seconds": MOBILE_IDLE_AUTO_STOP_SECONDS,
        "min_battery_pct": MOBILE_MIN_BATTERY_PCT,
    }
