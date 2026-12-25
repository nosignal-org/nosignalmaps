"""Cryptographic signing, anti-abuse guards, sanitization, license isolation, and budget checks."""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
import hashlib
import hmac
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from blake3 import blake3

try:
    from cryptography.exceptions import InvalidSignature as _CryptoInvalidSignature  # type: ignore[import-not-found]
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # type: ignore[import-not-found]
        Ed25519PrivateKey as _CryptoEd25519PrivateKey,
        Ed25519PublicKey as _CryptoEd25519PublicKey,
    )
    from cryptography.hazmat.primitives.serialization import (  # type: ignore[import-not-found]
        Encoding as _CryptoEncoding,
        PublicFormat as _CryptoPublicFormat,
    )

    ED25519_BACKEND = "cryptography"
except ImportError:
    _CryptoInvalidSignature = Exception  # type: ignore[assignment,misc]
    _CryptoEd25519PrivateKey = None
    _CryptoEd25519PublicKey = None
    _CryptoEncoding = None
    _CryptoPublicFormat = None
    ED25519_BACKEND = "pure_python_consttime"

MAX_FUTURE_SKEW_SECONDS = 86_400  # 24 hours
MAX_EVENT_PAYLOAD_BYTES = 8 * 1024  # 8 KiB
VIEWER_DIST_BUDGET_BYTES = 1_500_000

# ---------------------------------------------------------------------------
# Pure-Python RFC 8032 Ed25519 (zero external dependencies)
# ---------------------------------------------------------------------------

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, -1, _P)) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _modp_inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * _modp_inv(_D * y * y + 1) % _P
    if x2 == 0:
        return 0 if sign == 0 else None
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = (x * _SQRT_M1) % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_BY = (4 * _modp_inv(5)) % _P
_BX = _recover_x(_BY, 0)
assert _BX is not None
_BASE = (_BX, _BY, 1, (_BX * _BY) % _P)
_NEUTRAL = (0, 1, 1, 0)


def _point_add(
    p: tuple[int, int, int, int], q: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * t1 * t2 * _D) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return (e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P


def _point_cswap(
    swap: int,
    p: tuple[int, int, int, int],
    q: tuple[int, int, int, int],
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Branchless arithmetic conditional swap on extended Edwards coordinates."""
    mask = -swap
    inv = ~mask
    p_out = (
        (p[0] & inv) | (q[0] & mask),
        (p[1] & inv) | (q[1] & mask),
        (p[2] & inv) | (q[2] & mask),
        (p[3] & inv) | (q[3] & mask),
    )
    q_out = (
        (q[0] & inv) | (p[0] & mask),
        (q[1] & inv) | (p[1] & mask),
        (q[2] & inv) | (p[2] & mask),
        (q[3] & inv) | (p[3] & mask),
    )
    return p_out, q_out


def _point_mul(s: int, p: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Fixed-iteration constant-time Montgomery ladder scalar multiplication (256 bits)."""
    r0 = _NEUTRAL
    r1 = p
    for bit_idx in range(255, -1, -1):
        bit = (s >> bit_idx) & 1
        r0, r1 = _point_cswap(bit, r0, r1)
        r1 = _point_add(r0, r1)
        r0 = _point_add(r0, r0)
        r0, r1 = _point_cswap(bit, r0, r1)
    return r0


def _is_small_order_point(p: tuple[int, int, int, int]) -> bool:
    """Return True if [8]P == neutral (rejects identity & order 2/4/8 torsion points)."""
    p2 = _point_add(p, p)
    p4 = _point_add(p2, p2)
    p8 = _point_add(p4, p4)
    return _point_equal(p8, _NEUTRAL)


def _point_equal(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> bool:
    if (p[0] * q[2] - q[0] * p[2]) % _P != 0:
        return False
    if (p[1] * q[2] - q[1] * p[2]) % _P != 0:
        return False
    return True


def _point_compress(p: tuple[int, int, int, int]) -> bytes:
    zinv = _modp_inv(p[2])
    x = (p[0] * zinv) % _P
    y = (p[1] * zinv) % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _point_decompress(s: bytes) -> tuple[int, int, int, int] | None:
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, (x * y) % _P)


def _secret_expand(seed: bytes) -> tuple[int, bytes]:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    h = bytearray(_sha512(seed))
    h[0] &= 248
    h[31] &= 127
    h[31] |= 64
    a = int.from_bytes(h[:32], "little")
    return a, bytes(h[32:])


def ed25519_public_key_from_seed(seed: bytes) -> bytes:
    """Derive 32-byte RFC 8032 Ed25519 public key from a 32-byte seed."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    if _CryptoEd25519PrivateKey is not None:
        priv = _CryptoEd25519PrivateKey.from_private_bytes(seed)
        return priv.public_key().public_bytes(_CryptoEncoding.Raw, _CryptoPublicFormat.Raw)
    a, _ = _secret_expand(seed)
    return _point_compress(_point_mul(a, _BASE))


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    """Sign `message` with a 32-byte RFC 8032 Ed25519 seed; returns 64-byte signature."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    if _CryptoEd25519PrivateKey is not None:
        return _CryptoEd25519PrivateKey.from_private_bytes(seed).sign(message)
    a, prefix = _secret_expand(seed)
    pk = _point_compress(_point_mul(a, _BASE))
    r = int.from_bytes(_sha512(prefix + message), "little") % _L
    r_bytes = _point_compress(_point_mul(r, _BASE))
    k = int.from_bytes(_sha512(r_bytes + pk + message), "little") % _L
    s = (r + k * a) % _L
    return r_bytes + int.to_bytes(s, 32, "little")


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify a 64-byte RFC 8032 Ed25519 signature against a 32-byte public key (strict canonical)."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    # Enforce canonical encoding & reject small-order public key / R torsion points
    a_pt = _point_decompress(public_key)
    if a_pt is None or _is_small_order_point(a_pt):
        return False
    r_bytes = signature[:32]
    r_pt = _point_decompress(r_bytes)
    if r_pt is None or _is_small_order_point(r_pt):
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    if _CryptoEd25519PublicKey is not None:
        try:
            _CryptoEd25519PublicKey.from_public_bytes(public_key).verify(signature, message)
            return True
        except (_CryptoInvalidSignature, ValueError):
            return False
    k = int.from_bytes(_sha512(r_bytes + public_key + message), "little") % _L
    lhs = _point_mul(s, _BASE)
    rhs = _point_add(r_pt, _point_mul(k, a_pt))
    return _point_equal(lhs, rhs)


@dataclass(frozen=True)
class Ed25519Keypair:
    """Ed25519 keypair wrapping RFC 8032 pure-Python operations."""

    seed: bytes
    public_key: bytes

    @classmethod
    def from_seed(cls, seed: bytes) -> "Ed25519Keypair":
        return cls(seed=seed, public_key=ed25519_public_key_from_seed(seed))

    @classmethod
    def generate(cls) -> "Ed25519Keypair":
        return cls.from_seed(os.urandom(32))

    @property
    def public_key_hex(self) -> str:
        return self.public_key.hex()

    def sign(self, message: bytes) -> bytes:
        return ed25519_sign(self.seed, message)

    def verify(self, message: bytes, signature: bytes) -> bool:
        return ed25519_verify(self.public_key, message, signature)


# ---------------------------------------------------------------------------
# Canonical JSON, BLAKE3 Event IDs, and Event Envelope Signing
# ---------------------------------------------------------------------------


def canonical_json(obj: Any) -> bytes:
    """Serialize `obj` deterministically to compact UTF-8 JSON bytes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _unsigned_event_body(event: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in event.items() if k not in ("event_id", "signature", "clock_skewed", "ingested_at")}


def compute_event_id(event: dict[str, Any]) -> str:
    """Compute 64-char lowercase hex BLAKE3 event_id over canonical unsigned body."""
    return blake3(canonical_json(_unsigned_event_body(event))).hexdigest()


def sign_event(event: dict[str, Any], keypair: Ed25519Keypair) -> dict[str, Any]:
    """Return a copy of `event` stamped with `author_pubkey`, `signature_alg`, `event_id`, and `signature`."""
    signed = dict(event)
    signed["author_pubkey"] = keypair.public_key_hex
    signed["signature_alg"] = "ed25519"
    unsigned_bytes = canonical_json(_unsigned_event_body(signed))
    signed["event_id"] = blake3(unsigned_bytes).hexdigest()
    signed["signature"] = keypair.sign(unsigned_bytes).hex()
    return signed


def verify_event(event: dict[str, Any]) -> tuple[bool, str]:
    """Verify BLAKE3 `event_id` and Ed25519 `signature` on an event envelope."""
    if event.get("signature_alg", "ed25519") != "ed25519":
        return False, f"unsupported_signature_alg:{event.get('signature_alg')}"
    pubkey_hex = event.get("author_pubkey", "")
    sig_hex = event.get("signature", "")
    event_id = event.get("event_id", "")
    if not isinstance(pubkey_hex, str) or len(pubkey_hex) != 64:
        return False, "invalid_author_pubkey"
    if not isinstance(sig_hex, str) or len(sig_hex) != 128:
        return False, "invalid_signature_encoding"
    if not isinstance(event_id, str) or len(event_id) != 64:
        return False, "invalid_event_id"
    try:
        pubkey = bytes.fromhex(pubkey_hex)
        sig = bytes.fromhex(sig_hex)
    except ValueError:
        return False, "non_hex_crypto_field"
    unsigned_bytes = canonical_json(_unsigned_event_body(event))
    expected_id = blake3(unsigned_bytes).hexdigest()
    if not hmac.compare_digest(event_id, expected_id):
        return False, "event_id_mismatch"
    if not ed25519_verify(pubkey, unsigned_bytes, sig):
        return False, "invalid_signature"
    return True, "ok"


# ---------------------------------------------------------------------------
# Future Clock-Skew Clamp & Replay Guard (FN-V10)
# ---------------------------------------------------------------------------


def clamp_observed_at(
    observed_at_ts: float,
    local_now_ts: float,
    *,
    max_future_skew_s: float = MAX_FUTURE_SKEW_SECONDS,
) -> tuple[float, bool]:
    """Clamp timestamps more than `max_future_skew_s` ahead of `local_now_ts`.

    Returns `(clamped_ts, clock_skewed)`.
    """
    if observed_at_ts > local_now_ts + max_future_skew_s:
        return float(local_now_ts), True
    return float(observed_at_ts), False


class ReplayGuard:
    """Bounded LRU set of seen `event_id` values preventing replay/duplicate ingestion."""

    def __init__(self, max_entries: int = 100_000) -> None:
        self.max_entries = max(1, int(max_entries))
        self._seen: OrderedDict[str, None] = OrderedDict()

    def seen(self, event_id: str) -> bool:
        if event_id in self._seen:
            self._seen.move_to_end(event_id)
            return True
        return False

    def record(self, event_id: str) -> bool:
        """Record `event_id`. Returns True if newly added, False if already seen (replay)."""
        if event_id in self._seen:
            self._seen.move_to_end(event_id)
            return False
        self._seen[event_id] = None
        while len(self._seen) > self.max_entries:
            self._seen.popitem(last=False)
        return True

    def __len__(self) -> int:
        return len(self._seen)


# ---------------------------------------------------------------------------
# Anti-Sybil Rate Limits & 8 KiB Payload Cap (FN-V12)
# ---------------------------------------------------------------------------


def check_event_payload_size(event: dict[str, Any], *, max_bytes: int = MAX_EVENT_PAYLOAD_BYTES) -> int:
    """Return canonical serialized byte length, raising ValueError if > `max_bytes`."""
    size = len(canonical_json(event))
    if size > max_bytes:
        raise ValueError(f"event_payload_too_large: {size} bytes > {max_bytes} byte cap")
    return size


class RateLimiter:
    """Sliding-window rate limiter keyed per `author_pubkey` and `(author_pubkey, geohash4)`."""

    def __init__(
        self,
        *,
        max_per_author_geohash: int = 10,
        max_per_author_global: int = 60,
        window_seconds: float = 3600.0,
    ) -> None:
        self.max_per_author_geohash = max_per_author_geohash
        self.max_per_author_global = max_per_author_global
        self.window_seconds = window_seconds
        self._by_author_geo: dict[tuple[str, str], deque[float]] = {}
        self._by_author: dict[str, deque[float]] = {}

    def _prune(self, q: deque[float], now_ts: float) -> None:
        cutoff = now_ts - self.window_seconds
        while q and q[0] <= cutoff:
            q.popleft()

    def allow(self, author_pubkey: str, geohash4: str, now_ts: float | None = None) -> tuple[bool, str]:
        """Check and record one event submission. Returns `(allowed, reason)`."""
        ts = time.time() if now_ts is None else float(now_ts)
        key = (author_pubkey, geohash4[:4])
        q_geo = self._by_author_geo.setdefault(key, deque())
        q_author = self._by_author.setdefault(author_pubkey, deque())
        self._prune(q_geo, ts)
        self._prune(q_author, ts)
        if len(q_geo) >= self.max_per_author_geohash:
            return False, "rate_limited_author_geohash"
        if len(q_author) >= self.max_per_author_global:
            return False, "rate_limited_author_global"
        q_geo.append(ts)
        q_author.append(ts)
        return True, "ok"


# ---------------------------------------------------------------------------
# Strict Markdown / HTML / CSP Sanitizer (FN-V13)
# ---------------------------------------------------------------------------

_DANGEROUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("script_tag", re.compile(r"<\s*/?\s*script\b", re.IGNORECASE)),
    ("html_tag", re.compile(r"<\s*/?\s*[a-zA-Z][a-zA-Z0-9:-]*(\s+[^>]*)?>", re.DOTALL)),
    ("javascript_uri", re.compile(r"\bjavascript\s*:", re.IGNORECASE)),
    ("vbscript_uri", re.compile(r"\bvbscript\s*:", re.IGNORECASE)),
    ("data_html_uri", re.compile(r"\bdata\s*:\s*text/html", re.IGNORECASE)),
    ("event_handler", re.compile(r"\bon[a-z]+\s*=", re.IGNORECASE)),
    ("css_import", re.compile(r"@import\b", re.IGNORECASE)),
    ("css_url", re.compile(r"\burl\s*\(", re.IGNORECASE)),
    ("css_expression", re.compile(r"\bexpression\s*\(", re.IGNORECASE)),
    ("remote_markdown_img", re.compile(r"!\[[^\]]*\]\(\s*(?:https?:)?//", re.IGNORECASE)),
)

_SCRIPT_BLOCK_RE = re.compile(r"<\s*script\b[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL)
_STYLE_BLOCK_RE = re.compile(r"<\s*style\b[^>]*>.*?<\s*/\s*style\s*>", re.IGNORECASE | re.DOTALL)
_ANY_TAG_RE = re.compile(r"<[^>]+>", re.DOTALL)
_REMOTE_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(\s*(?:https?:)?//[^)]+\)", re.IGNORECASE)
_BAD_SCHEME_RE = re.compile(r"\b(?:javascript|vbscript)\s*:\s*[^\s)\]>]*", re.IGNORECASE)
_DATA_HTML_RE = re.compile(r"\bdata\s*:\s*text/html[^\s)\]>]*", re.IGNORECASE)
_EVENT_HANDLER_RE = re.compile(r"\bon[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)


def validate_safe_markdown(text: str) -> tuple[bool, list[str]]:
    """Inspect Markdown text for forbidden HTML, scripts, handlers, CSS escapes, and remote images."""
    findings: list[str] = []
    for name, pattern in _DANGEROUS_PATTERNS:
        if pattern.search(text):
            findings.append(name)
    return (len(findings) == 0), findings


_DROP_SUBTREE_TAGS: frozenset[str] = frozenset(
    {"script", "style", "iframe", "object", "embed", "svg", "math", "noscript", "template"}
)
_MD_DANGEROUS_LINK_RE = re.compile(
    r"\[([^\]]*)\]\(\s*(?:javascript|vbscript|data\s*:\s*text/html)[^)]*\)",
    re.IGNORECASE,
)


class _StrictHtmlTextExtractor(HTMLParser):
    """HTMLParser-based strict sanitizer dropping all tags and dangerous subtrees."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []
        self._drop_depth: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in _DROP_SUBTREE_TAGS:
            self._drop_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in _DROP_SUBTREE_TAGS and self._drop_depth > 0:
            self._drop_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._drop_depth == 0:
            self._parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._parts.append(html.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._parts.append(html.unescape(f"&#{name};"))

    def get_text(self) -> str:
        return "".join(self._parts)


def _strip_html_fixpoint(text: str, *, max_passes: int = 5) -> str:
    """Iteratively parse & strip HTML tags/entities until fixpoint (defeats nested tags like `<scr<script>ipt>`)."""
    current = text
    for _ in range(max_passes):
        parser = _StrictHtmlTextExtractor()
        parser.feed(current)
        parser.close()
        next_text = parser.get_text()
        # Strip any residual unclosed tag fragments (e.g. `<img src=x onerror=1`)
        next_text = re.sub(r"<[^>]*", "", next_text)
        next_text = next_text.replace(">", "")
        if next_text == current:
            break
        current = next_text
    return current


def sanitize_markdown(text: str) -> str:
    """Strip unsafe HTML, nested tags, scripts, event handlers, dangerous URI schemes, and remote images."""
    cleaned = _REMOTE_MD_IMG_RE.sub("", text)
    cleaned = _strip_html_fixpoint(cleaned)
    cleaned = _MD_DANGEROUS_LINK_RE.sub(r"\1", cleaned)
    cleaned = _BAD_SCHEME_RE.sub("", cleaned)
    cleaned = _DATA_HTML_RE.sub("", cleaned)
    cleaned = _EVENT_HANDLER_RE.sub("", cleaned)
    cleaned = re.sub(r"@import\b[^;\n]*;?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bexpression\s*\([^)]*\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\burl\s*\([^)]*\)", "", cleaned, flags=re.IGNORECASE)
    # Final defense-in-depth pass in case scheme removal exposed a new tag fragment
    if "<" in cleaned:
        cleaned = _strip_html_fixpoint(cleaned)
    return cleaned.strip()


# ---------------------------------------------------------------------------
# License Isolation, Zero-Scraping & Personal Track Exclusion (FN-V14)
# ---------------------------------------------------------------------------

EXCLUDED_REDISTRIBUTION_SOURCES: frozenset[str] = frozenset(
    {
        "activecaptain",
        "active captain",
        "noforeignland",
        "no foreign land",
        "navily",
        "waterway guide",
        "waterwayguide",
        "squidd.io",
        "squiddio",
        "ioverlander",
        "park4night",
        "freecampsites",
        "campendium",
        "the dyrt",
        "thedyrt",
        "trailforks",
        "alltrails",
        "onx",
        "gaia",
        "gaia gps",
        "gfw",
        "global fishing watch",
    }
)

_NON_COMMERCIAL_OR_PROPRIETARY_LICENSES = (
    "cc-by-nc",
    "cc by-nc",
    "proprietary",
    "all rights reserved",
    "no-redist",
    "personal-only",
)

SHAREALIKE_LICENSES: frozenset[str] = frozenset({"ODbL-1.0", "CC-BY-SA-4.0", "CC-BY-SA-3.0"})

PRIVATE_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "device_id",
        "imei",
        "serial",
        "camera_serial",
        "callsign",
        "mmsi",
        "home_start_ts",
        "home_lat",
        "home_lon",
        "endpoint_id",
        "private_endpoint_id",
        "wifi_mac",
        "bt_mac",
        "operator_name",
    }
)


def _normalize_token(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def check_redistribution_allowed(
    source_name: str,
    license_id: str,
    *,
    trust_tier: str = "community",
) -> tuple[bool, str]:
    """Block proprietary / CC-BY-NC sources from redistribution.

    Local-only BYO imports are permitted solely when `trust_tier == "personal"`.
    """
    norm_src = _normalize_token(source_name)
    norm_lic = _normalize_token(license_id)
    is_excluded_src = any(blocked in norm_src for blocked in EXCLUDED_REDISTRIBUTION_SOURCES)
    is_nc_or_prop = any(tok in norm_lic for tok in _NON_COMMERCIAL_OR_PROPRIETARY_LICENSES)
    if is_excluded_src or is_nc_or_prop:
        if trust_tier == "personal":
            return True, "local_only_personal_byo"
        reason = "excluded_source_redistribution" if is_excluded_src else "non_commercial_or_proprietary_license"
        return False, reason
    return True, "ok"


def validate_pack_license_isolation(pack_license: str, records: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    """Enforce OSMF Horizontal Layers separation for ODbL 1.0 and CC-BY-SA packs.

    Prevents mixing ODbL / CC-BY-SA records into packs with a different license or
    including proprietary/NC records in any redistributable pack.
    """
    errors: list[str] = []
    for idx, rec in enumerate(records):
        src = str(rec.get("source_feed_id", "") or rec.get("source", ""))
        lic = str(rec.get("license", ""))
        tier = str(rec.get("trust_tier", "community"))
        ok, reason = check_redistribution_allowed(src, lic, trust_tier="community")
        if not ok:
            errors.append(f"record[{idx}]: {reason} ({src}/{lic})")
            continue
        if tier == "personal":
            errors.append(f"record[{idx}]: personal_tier_not_redistributable")
            continue
        if lic in SHAREALIKE_LICENSES and lic != pack_license:
            errors.append(f"record[{idx}]: sharealike_horizontal_layer_violation ({lic} inside {pack_license} pack)")
        elif pack_license in SHAREALIKE_LICENSES and lic and lic != pack_license:
            errors.append(f"record[{idx}]: mixed_license_in_sharealike_pack ({lic} inside {pack_license} pack)")
    return (len(errors) == 0), errors


def strip_private_metadata(record: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-ish copy of `record` with device IDs, callsigns, and home-start PII stripped."""

    def _clean(val: Any) -> Any:
        if isinstance(val, dict):
            return {
                k: _clean(v)
                for k, v in val.items()
                if k.lower() not in PRIVATE_METADATA_KEYS
            }
        if isinstance(val, list):
            return [_clean(item) for item in val]
        return val

    return _clean(record)


def reject_personal_tracks(obj: str | dict[str, Any]) -> None:
    """Raise ValueError if a path, layer name, scope, or record references `personal_tracks*`."""
    if isinstance(obj, str):
        if "personal_tracks" in obj.lower():
            raise ValueError(f"personal_tracks_forbidden: {obj}")
        return
    for key in ("layer", "layer_kind", "share_scope", "filename", "source_feed_id", "path", "topic"):
        val = obj.get(key)
        if isinstance(val, str) and "personal_tracks" in val.lower():
            raise ValueError(f"personal_tracks_forbidden in {key}: {val}")
    packs = obj.get("packs")
    if isinstance(packs, list):
        for pack in packs:
            if isinstance(pack, dict):
                reject_personal_tracks(pack)


# ---------------------------------------------------------------------------
# Viewer Dist Bundle Budget & Zero-CRDT-WASM Guard (FN-V15)
# ---------------------------------------------------------------------------

_FORBIDDEN_CRDT_TOKENS = ("loro", "automerge", "yjs", "yrs", "ywasm", "cr-sqlite", "crsqlite")


def check_viewer_dist_budget(
    dist_dir: Path | str,
    *,
    budget_bytes: int = VIEWER_DIST_BUDGET_BYTES,
) -> dict[str, Any]:
    """Measure `viewer/dist/` bytes and assert zero CRDT WASM assets and `< budget_bytes`."""
    root = Path(dist_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"viewer dist directory not found: {root}")
    files = sorted(p for p in root.rglob("*") if p.is_file())
    sizes = {str(p.relative_to(root)): p.stat().st_size for p in files}
    total_bytes = sum(sizes.values())
    wasm_files = [rel for rel in sizes if rel.lower().endswith(".wasm")]
    crdt_files = [
        rel
        for rel in sizes
        if any(tok in rel.lower() for tok in _FORBIDDEN_CRDT_TOKENS)
    ]
    return {
        "dist_dir": str(root),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "budget_bytes": budget_bytes,
        "headroom_bytes": budget_bytes - total_bytes,
        "within_budget": total_bytes < budget_bytes,
        "wasm_files": wasm_files,
        "crdt_files": crdt_files,
        "zero_crdt_wasm": (len(wasm_files) == 0 and len(crdt_files) == 0),
        "files": sizes,
    }
