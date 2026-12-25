"""Same-origin Desktop Viewer extensions API for Mission Slicer (:8092).

Provides lazy-loaded Desktop capabilities while keeping `viewer/dist/` strictly
`< 1,500,000` bytes and air-gap CSP (`connect-src 'self'`) compliant:
  - `GET  /api/catalog/gazetteer.json`       -> offline US gazetteer places index
  - `GET  /api/catalog/ui-directory.json`    -> curated + verified Community UI Directory
  - `GET  /api/catalog/ui-directory.js`      -> lazy-loaded Desktop Community UI drawer JS
  - `GET  /api/catalog/ui-directory.css`     -> lazy-loaded Desktop Community UI drawer CSS
  - `POST /api/catalog/ui-directory/refresh` -> SSRF-guarded, Ed25519-verified directory fetch

Wiring in `terrazim/mission/server.py`:
  - In `do_GET`:  `if handle_desktop_ext_get(self, path): return`
  - In `do_POST`: `if handle_desktop_ext_post(self, path, None): return`
"""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STATIC_EXT_DIR = Path(__file__).resolve().parent / "static" / "desktop-ext"
_GAZETTEER_CANDIDATES: tuple[Path, ...] = (
    _REPO_ROOT / "apps" / "mobile-companion" / "public" / "data" / "us_gazetteer.json",
    _REPO_ROOT / "apps" / "mobile-companion" / "src" / "data" / "us_gazetteer.json",
    Path(__file__).resolve().parent / "static" / "us_gazetteer.json",
)

MAX_REMOTE_DIRECTORY_BYTES = 2 * 1024 * 1024
MAX_DIRECTORY_ENTRIES = 120
OFFICIAL_UI_DIRECTORY_HOST = "ui.nosignalmaps.com"

_CACHE_LOCK = threading.Lock()
_CACHED_VERIFIED_ENTRIES: list[dict[str, Any]] = []
_CACHED_DIRECTORY_SEQ: int = 0
_CACHED_SOURCE_URL: str | None = None

_FALLBACK_GAZETTEER: dict[str, Any] = {
    "schema": "nosignalmaps.us-gazetteer.v1",
    "generated_offline": True,
    "entry_count": 4,
    "entries": [
        {
            "id": "park-zion",
            "name": "Zion National Park",
            "category": "national_park",
            "state": "UT",
            "center": [-113.0263, 37.2982],
            "bbox": [-113.22, 37.14, -112.82, 37.50],
            "defaultZoom": 11,
            "recommendedPacks": ["nosignal_terrain_us-ut-zion"],
        },
        {
            "id": "park-yosemite",
            "name": "Yosemite National Park",
            "category": "national_park",
            "state": "CA",
            "center": [-119.5383, 37.8651],
            "bbox": [-119.89, 37.49, -119.19, 38.19],
            "defaultZoom": 10,
            "recommendedPacks": ["nosignal_terrain_us-ca-yosemite"],
        },
        {
            "id": "park-bryce",
            "name": "Bryce Canyon National Park",
            "category": "national_park",
            "state": "UT",
            "center": [-112.1871, 37.593],
            "bbox": [-112.30, 37.43, -112.08, 37.70],
            "defaultZoom": 11,
            "recommendedPacks": ["nosignal_terrain_us-ut-bryce"],
        },
        {
            "id": "usfs-pisgah",
            "name": "Pisgah National Forest (USFS Pisgah Ranger District)",
            "category": "usfs_district",
            "state": "NC",
            "center": [-82.785, 35.31],
            "bbox": [-82.98, 35.14, -82.45, 35.56],
            "defaultZoom": 11,
            "recommendedPacks": ["nosignal_terrain_us-nc-pisgah"],
        },
    ],
}


def _make_starter_profile(
    *,
    profile_id: str,
    name: str,
    description: str,
    base_profile: str,
    accent: str,
    accent_contrast: str,
    bg_panel: str,
    bg_elevated: str,
    border: str,
    tags: list[str],
    layers: dict[str, bool],
    widgets: list[str],
    land_mode: str = "topo_sun",
    gloved_mode: bool = True,
    marine_preset: str | None = None,
) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "landMode": land_mode,
        "theme": "dim-night",
        "batterySaver": False,
        "castShadows": False,
        "mvumFilter": "all",
        "convoyVisible": False,
        "trailCardExpanded": False,
    }
    if marine_preset:
        defaults["marinePreset"] = marine_preset
    profile: dict[str, Any] = {
        "schema": "nosignalmaps.ui-profile.v1",
        "id": profile_id,
        "name": name,
        "version": "1.0.0",
        "author": "NoSignalMaps Community",
        "description": description,
        "baseProfile": base_profile,
        "tags": list(tags),
        "display": {
            "defaultTheme": "dim-night",
            "oledMode": True,
            "batterySaver": False,
            "disableBackdropBlur": True,
        },
        "tokens": {
            "bgPanel": bg_panel,
            "bgElevated": bg_elevated,
            "border": border,
            "textPrimary": "#f1f5f9",
            "textMuted": "#94a3b8",
            "accent": accent,
            "accentContrast": accent_contrast,
            "fontScale": 1.0,
            "radiusPx": 10,
            "disableBlur": True,
        },
        "touch": {
            "minTargetPx": 56 if gloved_mode else 44,
            "glovedMode": gloved_mode,
        },
        "oled": {
            "enabled": True,
            "trueBlackBg": "#000000",
            "redLightAccent": "#dc2626",
            "redLightText": "#fca5a5",
        },
        "layers": dict(layers),
        "widgets": list(widgets),
        "defaults": defaults,
    }
    if marine_preset:
        profile["marinePreset"] = marine_preset
    return profile


STARTER_UI_DIRECTORY_ENTRIES: tuple[dict[str, Any], ...] = (
    {
        "id": "sar-incident-command",
        "name": "SAR Incident Command",
        "version": "1.0.0",
        "author": "NoSignalMaps Community",
        "description": (
            "High-visibility amber search & rescue deck with convoy tracking, "
            "inclinometer, RF LOS shortcut, and full satellite/street/trail layers."
        ),
        "tags": ["sar", "team", "tactical"],
        "repoRef": "nosignal-org/nosignal-ui-directory",
        "profile": _make_starter_profile(
            profile_id="sar-incident-command",
            name="SAR Incident Command",
            description=(
                "High-visibility amber search & rescue deck with convoy tracking, "
                "inclinometer, RF LOS shortcut, and full satellite/street/trail layers."
            ),
            base_profile="tactical",
            accent="#f59e0b",
            accent_contrast="#0b0f14",
            bg_panel="#12110d",
            bg_elevated="#1d1a12",
            border="#5c4516",
            tags=["sar", "team", "tactical"],
            layers={
                "terrain": True,
                "trails": True,
                "imagery": True,
                "streetzim": True,
                "ham": True,
                "marine": False,
            },
            widgets=["inclinometer", "convoy_toggle", "rf_los_shortcut", "oled_red_light"],
            land_mode="topo_sun",
            gloved_mode=True,
        ),
    },
    {
        "id": "bluewater-offshore",
        "name": "Bluewater Offshore",
        "version": "1.0.0",
        "author": "NoSignalMaps Community",
        "description": (
            "Wet-hand helm deck tuned for deep drop-offs with shaded bathymetry, "
            "VHF Ch.16 shortcut, WMM25 compass, and red-light night watch."
        ),
        "tags": ["marine", "offshore", "helm"],
        "repoRef": "nosignal-org/nosignal-ui-directory",
        "profile": _make_starter_profile(
            profile_id="bluewater-offshore",
            name="Bluewater Offshore",
            description=(
                "Wet-hand helm deck tuned for deep drop-offs with shaded bathymetry, "
                "VHF Ch.16 shortcut, WMM25 compass, and red-light night watch."
            ),
            base_profile="marine",
            accent="#06b6d4",
            accent_contrast="#041318",
            bg_panel="#08131a",
            bg_elevated="#0f222d",
            border="#1c4d63",
            tags=["marine", "offshore", "helm"],
            layers={
                "marine": True,
                "terrain": False,
                "trails": False,
                "imagery": False,
                "ham": False,
                "streetzim": False,
            },
            widgets=["marine_depth_card", "vhf_ch16_shortcut", "compass_wmm25", "oled_red_light"],
            marine_preset="deep_dropoff",
            gloved_mode=True,
        ),
    },
    {
        "id": "backcountry-ski-avy",
        "name": "Backcountry Ski & Avy",
        "version": "1.0.0",
        "author": "NoSignalMaps Community",
        "description": (
            "Gloved alpine tourer defaulting to slope-grade avalanche shading, "
            "solar aspect scrubber, trail cards, and WMM25 compass."
        ),
        "tags": ["ski", "avalanche", "hiking"],
        "repoRef": "nosignal-org/nosignal-ui-directory",
        "profile": _make_starter_profile(
            profile_id="backcountry-ski-avy",
            name="Backcountry Ski & Avy",
            description=(
                "Gloved alpine tourer defaulting to slope-grade avalanche shading, "
                "solar aspect scrubber, trail cards, and WMM25 compass."
            ),
            base_profile="hiking",
            accent="#38bdf8",
            accent_contrast="#08131e",
            bg_panel="#0b1219",
            bg_elevated="#13202c",
            border="#2b4761",
            tags=["ski", "avalanche", "hiking"],
            layers={
                "terrain": True,
                "trails": True,
                "imagery": False,
                "marine": False,
                "ham": False,
                "streetzim": False,
            },
            widgets=["hazard_legend", "trail_card", "solar_shortcut", "compass_wmm25"],
            land_mode="slope_grade",
            gloved_mode=True,
        ),
    },
    {
        "id": "overland-night-convoy",
        "name": "Overland Night Convoy",
        "version": "1.0.0",
        "author": "NoSignalMaps Community",
        "description": (
            "Dash-mounted 4x4 rig UI pairing pitch/roll inclinometer, MVUM chips, "
            "convoy pins, and true OLED night watch mode."
        ),
        "tags": ["overland", "4x4", "convoy"],
        "repoRef": "nosignal-org/nosignal-ui-directory",
        "profile": _make_starter_profile(
            profile_id="overland-night-convoy",
            name="Overland Night Convoy",
            description=(
                "Dash-mounted 4x4 rig UI pairing pitch/roll inclinometer, MVUM chips, "
                "convoy pins, and true OLED night watch mode."
            ),
            base_profile="offroad",
            accent="#f97316",
            accent_contrast="#140a04",
            bg_panel="#120d0a",
            bg_elevated="#1e1510",
            border="#5e3319",
            tags=["overland", "4x4", "convoy"],
            layers={
                "terrain": True,
                "trails": True,
                "imagery": True,
                "streetzim": True,
                "marine": False,
                "ham": False,
            },
            widgets=["inclinometer", "mvum_chips", "convoy_toggle", "oled_red_light"],
            land_mode="topo_sun",
            gloved_mode=True,
        ),
    },
    {
        "id": "bush-pilot-vfr",
        "name": "Bush Pilot VFR",
        "version": "1.0.0",
        "author": "NoSignalMaps Community",
        "description": (
            "Elevation-band cockpit view with attitude inclinometer, RF LOS shortcut, "
            "WMM25 heading compass, and offline cache pill."
        ),
        "tags": ["aviation", "vfr", "ham"],
        "repoRef": "nosignal-org/nosignal-ui-directory",
        "profile": _make_starter_profile(
            profile_id="bush-pilot-vfr",
            name="Bush Pilot VFR",
            description=(
                "Elevation-band cockpit view with attitude inclinometer, RF LOS shortcut, "
                "WMM25 heading compass, and offline cache pill."
            ),
            base_profile="ham",
            accent="#eab308",
            accent_contrast="#141002",
            bg_panel="#12120c",
            bg_elevated="#1d1c13",
            border="#574e18",
            tags=["aviation", "vfr", "ham"],
            layers={
                "terrain": True,
                "imagery": True,
                "trails": False,
                "marine": False,
                "ham": True,
                "streetzim": False,
            },
            widgets=["inclinometer", "rf_los_shortcut", "compass_wmm25", "cache_pill"],
            land_mode="elev_band",
            gloved_mode=True,
        ),
    },
)


def load_gazetteer_bytes() -> bytes:
    """Return UTF-8 JSON bytes for the offline US Gazetteer."""
    for candidate in _GAZETTEER_CANDIDATES:
        if candidate.is_file():
            return candidate.read_bytes()
    return json.dumps(_FALLBACK_GAZETTEER, separators=(",", ":")).encode("utf-8")


def _canonical_directory_bytes(doc: dict[str, Any]) -> bytes:
    """Canonical unsigned JSON payload matching `nosignal-ui-directory/scripts/sign_directory.mjs`."""
    unsigned = {k: v for k, v in doc.items() if k != "signature"}
    return json.dumps(unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify_directory_document(
    doc: Any,
    *,
    expected_pubkey_hex: str | None = None,
    require_signature: bool = True,
    min_directory_seq: int = 0,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify Ed25519 signature and monotonic `directorySeq` on a Community UI Directory JSON doc."""
    if not isinstance(doc, dict):
        return False, "Directory payload must be a JSON object.", {}

    entries = doc.get("entries")
    if not isinstance(entries, list) or len(entries) > MAX_DIRECTORY_ENTRIES:
        return False, f"Directory entries must be a list of <= {MAX_DIRECTORY_ENTRIES} items.", {}

    seq_raw = doc.get("directorySeq", 0)
    if not isinstance(seq_raw, int) or isinstance(seq_raw, bool) or seq_raw < 0:
        return False, "Invalid directorySeq.", {}
    if seq_raw < min_directory_seq:
        return False, f"Rollback rejected: directorySeq {seq_raw} < {min_directory_seq}.", {}

    sig_alg = doc.get("signatureAlg")
    pub_hex = doc.get("publisherPubkey")
    sig_hex = doc.get("signature")
    has_any_sig = any(v is not None for v in (sig_alg, pub_hex, sig_hex))

    if require_signature or expected_pubkey_hex or has_any_sig:
        if not isinstance(sig_alg, str) or sig_alg.strip().lower() != "ed25519":
            return False, "Missing or unsupported signatureAlg (expected ed25519).", {}
        if not isinstance(pub_hex, str) or len(pub_hex.strip()) != 64:
            return False, "Invalid publisherPubkey (expected 64 hex chars).", {}
        if not isinstance(sig_hex, str) or len(sig_hex.strip()) != 128:
            return False, "Invalid signature (expected 128 hex chars).", {}
        clean_pub = pub_hex.strip().lower()
        clean_sig = sig_hex.strip().lower()
        if expected_pubkey_hex and clean_pub != expected_pubkey_hex.strip().lower():
            return False, "Directory publisherPubkey does not match expected pinned key.", {}
        try:
            pub_bytes = bytes.fromhex(clean_pub)
            sig_bytes = bytes.fromhex(clean_sig)
        except ValueError:
            return False, "Malformed hex in publisherPubkey or signature.", {}

        from terrazim.fieldnotes.security import ed25519_verify

        if not ed25519_verify(pub_bytes, _canonical_directory_bytes(doc), sig_bytes):
            return False, "Ed25519 directory signature verification failed.", {}

    sanitized_entries: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        eid = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not eid or not name:
            continue
        sanitized_entries.append(item)

    return True, "ok", {
        "entries": sanitized_entries,
        "directorySeq": seq_raw,
        "publisherPubkey": pub_hex.strip().lower() if isinstance(pub_hex, str) else None,
        "verified": bool(has_any_sig),
    }


def _is_blocked_ssrf_ip(ip_str: str) -> bool:
    """Block cloud metadata, link-local, loopback, and private IPs for remote HTTPS directory fetch."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_directory_refresh_url(raw_url: str, *, allow_loopback: bool = False) -> tuple[bool, str]:
    """Validate an operator-supplied directory URL against SSRF and cleartext downgrade."""
    trimmed = raw_url.strip()
    if not trimmed:
        return False, "Directory URL is required."
    parsed = urlparse(trimmed)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "Directory URL missing host."
    if scheme not in ("https", "http"):
        return False, f"Unsupported protocol: {scheme}"
    if parsed.username or parsed.password:
        return False, "Userinfo in directory URL is forbidden."
    if host in ("169.254.169.254", "metadata.google.internal"):
        return False, "Cloud metadata endpoints are forbidden."

    is_loopback = host in ("127.0.0.1", "localhost", "::1")
    if scheme == "http":
        if not (allow_loopback and is_loopback):
            return False, "Only HTTPS directory URLs are permitted."
    if not (allow_loopback and is_loopback):
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError as exc:
            return False, f"DNS resolution failed for {host}: {exc}"
        for info in infos:
            ip_s = info[4][0]
            if _is_blocked_ssrf_ip(ip_s):
                return False, f"Directory host {host} resolved to blocked address {ip_s}."
    return True, "ok"


def get_ui_directory_payload() -> dict[str, Any]:
    """Return merged curated starter + verified cached Community UI Directory payload."""
    with _CACHE_LOCK:
        cached = list(_CACHED_VERIFIED_ENTRIES)
        seq = _CACHED_DIRECTORY_SEQ
        source_url = _CACHED_SOURCE_URL

    by_id: dict[str, dict[str, Any]] = {}
    for item in STARTER_UI_DIRECTORY_ENTRIES:
        by_id[str(item["id"])] = dict(item)
    for item in cached:
        by_id[str(item["id"])] = dict(item)

    entries = list(by_id.values())
    return {
        "schema": "nosignalmaps.ui-directory.v1",
        "offlineStarterCount": len(STARTER_UI_DIRECTORY_ENTRIES),
        "directorySeq": seq,
        "sourceUrl": source_url,
        "entries": entries,
    }


def _send_bytes(handler: Any, status: int, ctype: str, data: bytes, cache_control: str = "no-cache") -> None:
    handler.send_response(status)
    if hasattr(handler, "_send_cors_headers"):
        handler._send_cors_headers()
    handler.send_header("Content-Type", ctype)
    handler.send_header("Cache-Control", cache_control)
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _send_json(handler: Any, status: int, payload: dict[str, Any]) -> None:
    if hasattr(handler, "_send_json"):
        handler._send_json(status, payload)
        return
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    _send_bytes(handler, status, "application/json; charset=utf-8", raw, cache_control="no-store")


def _read_post_json(handler: Any, body: dict[str, Any] | None) -> dict[str, Any]:
    if body is not None:
        return body if isinstance(body, dict) else {}
    if hasattr(handler, "_read_json_body"):
        parsed = handler._read_json_body()
        return parsed if isinstance(parsed, dict) else {}
    length = int(handler.headers.get("Content-Length", "0") or "0")
    if length <= 0 or length > MAX_REMOTE_DIRECTORY_BYTES:
        return {}
    raw = handler.rfile.read(length)
    parsed = json.loads(raw.decode("utf-8"))
    return parsed if isinstance(parsed, dict) else {}


def handle_desktop_ext_get(handler: Any, path: str) -> bool:
    """Dispatch Desktop extension GET routes. Returns True if route was handled."""
    if path == "/api/catalog/gazetteer.json":
        data = load_gazetteer_bytes()
        _send_bytes(handler, 200, "application/json; charset=utf-8", data, cache_control="public, max-age=3600")
        return True

    if path == "/api/catalog/ui-directory.json":
        _send_json(handler, 200, get_ui_directory_payload())
        return True

    if path in ("/api/catalog/ui-directory.js", "/api/catalog/ui-directory.css"):
        fname = "ui-directory.js" if path.endswith(".js") else "ui-directory.css"
        ctype = (
            "application/javascript; charset=utf-8"
            if fname.endswith(".js")
            else "text/css; charset=utf-8"
        )
        root = _STATIC_EXT_DIR.resolve()
        asset = (root / fname).resolve()
        if asset.parent != root or not asset.is_file():
            _send_json(handler, 404, {"error": f"Desktop extension asset not found: {fname}"})
            return True
        _send_bytes(handler, 200, ctype, asset.read_bytes(), cache_control="no-cache")
        return True

    return False


def handle_desktop_ext_post(
    handler: Any,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    allow_loopback_for_tests: bool = False,
) -> bool:
    """Dispatch Desktop extension POST routes. Returns True if route was handled."""
    global _CACHED_VERIFIED_ENTRIES, _CACHED_DIRECTORY_SEQ, _CACHED_SOURCE_URL
    if path != "/api/catalog/ui-directory/refresh":
        return False

    try:
        opts = _read_post_json(handler, body)
    except Exception as exc:
        _send_json(handler, 400, {"error": f"Invalid JSON body: {exc}"})
        return True

    url = str(opts.get("url") or "").strip()
    expected_pubkey = str(opts.get("expected_pubkey_hex") or "").strip() or None
    parsed = urlparse(url)
    is_official = (parsed.hostname or "").lower() == OFFICIAL_UI_DIRECTORY_HOST
    require_sig = bool(opts.get("require_signature", True) or is_official or expected_pubkey)

    ok_url, reason = validate_directory_refresh_url(url, allow_loopback=allow_loopback_for_tests)
    if not ok_url:
        _send_json(handler, 422, {"error": reason, "code": "INVALID_DIRECTORY_URL"})
        return True

    try:
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "NoSignalMaps-Desktop/0.1.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read(MAX_REMOTE_DIRECTORY_BYTES + 1)
            if len(raw) > MAX_REMOTE_DIRECTORY_BYTES:
                _send_json(handler, 413, {"error": "Remote directory exceeds 2 MiB size limit."})
                return True
        doc = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        _send_json(handler, 502, {"error": f"Failed to fetch directory: {exc}"})
        return True

    with _CACHE_LOCK:
        min_seq = _CACHED_DIRECTORY_SEQ if _CACHED_SOURCE_URL == url else 0

    valid, err, meta = verify_directory_document(
        doc,
        expected_pubkey_hex=expected_pubkey,
        require_signature=require_sig,
        min_directory_seq=min_seq,
    )
    if not valid:
        _send_json(handler, 422, {"error": err, "code": "DIRECTORY_SIGNATURE_FAILED"})
        return True

    with _CACHE_LOCK:
        _CACHED_VERIFIED_ENTRIES = list(meta["entries"])
        _CACHED_DIRECTORY_SEQ = int(meta["directorySeq"])
        _CACHED_SOURCE_URL = url

    payload = get_ui_directory_payload()
    payload["verified"] = bool(meta["verified"])
    payload["publisherPubkey"] = meta["publisherPubkey"]
    _send_json(handler, 200, payload)
    return True
