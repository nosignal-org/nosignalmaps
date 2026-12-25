"""Canonical schemas, validators, v1/v2 compatibility, and MarineZIM overlay mapping."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from terrazim.fieldnotes.security import (
    reject_personal_tracks,
    validate_safe_markdown,
)

SCHEMA_V2 = "nosignal.fieldnotes.v2"
SCHEMA_V1 = "nosignal.fieldnotes.v1"
NON_SOLAS_NOTICE = "Field Report — Verify Locally / Non-SOLAS"

TRUST_TIERS: tuple[str, ...] = ("personal", "community", "curated", "official")
TRUST_TIER_RANK: dict[str, int] = {tier: idx for idx, tier in enumerate(TRUST_TIERS)}

DOMAINS: tuple[str, ...] = ("backcountry", "overland", "marine", "ham", "general")
RECORD_TYPES: tuple[str, ...] = (
    "poi",
    "review",
    "condition",
    "hazard",
    "hazard_confirm",
    "hazard_clear",
    "field_edit",
    "trail_report",
    "vote",
    "mod_label",
)

HOLDING_RATINGS: tuple[str, ...] = ("excellent", "good", "fair", "poor", "untenable", "unknown")
HOLDING_SCORE: dict[str, float] = {
    "excellent": 1.0,
    "good": 0.75,
    "fair": 0.5,
    "poor": 0.25,
    "untenable": 0.0,
}

BOTTOM_TYPES: tuple[str, ...] = (
    "sand",
    "mud",
    "clay",
    "gravel",
    "rock",
    "coral",
    "weed",
    "kelp",
    "mixed",
    "unknown",
)

HAZARD_SEVERITIES: tuple[str, ...] = ("info", "caution", "warning", "danger", "critical")
HIGH_SEVERITY_HAZARDS: frozenset[str] = frozenset({"danger", "critical"})

TIDAL_DATUMS: tuple[str, ...] = (
    "MLLW",
    "MLW",
    "LAT",
    "MSL",
    "MHW",
    "MHHW",
    "chart_datum",
    "local_gauge",
    "unknown",
)

WIND_SECTORS_8: tuple[str, ...] = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
WIND_SECTORS_16: tuple[str, ...] = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)

MOD_LABELS: tuple[str, ...] = (
    "verify",
    "duplicate_of",
    "cleared",
    "spam",
    "vandalism",
    "hide_author",
)

MARINEZIM_CANONICAL_LAYERS: tuple[str, ...] = (
    "chart_coverage",
    "land_coastline",
    "depth_areas",
    "depth_contours",
    "soundings",
    "hazards",
    "atons",
    "bridges_overhead",
    "routes_fairways",
    "anchorages_areas",
    "places",
)

_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"


def encode_geohash(lat: float, lon: float, precision: int = 7) -> str:
    """Encode `(lat, lon)` into a lowercase base32 geohash string."""
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"latitude out of range: {lat}")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"longitude out of range: {lon}")
    lat_lo, lat_hi = -90.0, 90.0
    lon_lo, lon_hi = -180.0, 180.0
    bits = (16, 8, 4, 2, 1)
    is_lon = True
    bit = 0
    ch = 0
    out: list[str] = []
    while len(out) < precision:
        if is_lon:
            mid = (lon_lo + lon_hi) / 2.0
            if lon >= mid:
                ch |= bits[bit]
                lon_lo = mid
            else:
                lon_hi = mid
        else:
            mid = (lat_lo + lat_hi) / 2.0
            if lat >= mid:
                ch |= bits[bit]
                lat_lo = mid
            else:
                lat_hi = mid
        is_lon = not is_lon
        if bit < 4:
            bit += 1
        else:
            out.append(_BASE32[ch])
            bit = 0
            ch = 0
    return "".join(out)


def geohash4(lat: float, lon: float) -> str:
    """Return 4-char shard geohash (~39x19 km at equator)."""
    return encode_geohash(lat, lon, precision=4)


# ---------------------------------------------------------------------------
# Structured Attribute Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class MediaRef:
    """Reference to an out-of-band content-addressed media asset."""

    thumb_hash: str
    renditions: dict[str, str]
    aspect_ratio: float
    mime: str = "image/webp"
    byte_len: int = 0

    def validate(self) -> None:
        raw_len = len(self.thumb_hash.encode("utf-8"))
        if not self.thumb_hash or raw_len > 48:
            raise ValueError(f"thumb_hash must be 1..48 bytes, got {raw_len}")
        if self.aspect_ratio <= 0:
            raise ValueError("aspect_ratio must be > 0")
        for key, digest in self.renditions.items():
            if key not in ("w160", "w320", "w640", "w1024", "w1600", "orig"):
                raise ValueError(f"invalid rendition key: {key}")
            if not (isinstance(digest, str) and len(digest) == 64):
                raise ValueError(f"rendition {key} digest must be 64-hex BLAKE3")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProtectionRose:
    """8- or 16-sector wind/swell protection rose (`0.0` exposed .. `1.0` sheltered)."""

    sectors: dict[str, float]

    def validate(self) -> None:
        keys = tuple(self.sectors.keys())
        if len(keys) == 8:
            valid = set(WIND_SECTORS_8)
        elif len(keys) == 16:
            valid = set(WIND_SECTORS_16)
        else:
            raise ValueError(f"protection rose must have 8 or 16 sectors, got {len(keys)}")
        if set(keys) != valid:
            raise ValueError(f"protection rose sectors mismatch: {sorted(keys)}")
        for sector, val in self.sectors.items():
            if not isinstance(val, (int, float)) or not (0.0 <= float(val) <= 1.0):
                raise ValueError(f"sector {sector} value must be in [0.0, 1.0], got {val}")

    def to_dict(self) -> dict[str, float]:
        self.validate()
        return {k: round(float(v), 4) for k, v in self.sectors.items()}

    @classmethod
    def from_dict(cls, data: dict[str, float]) -> "ProtectionRose":
        rose = cls(sectors={k: float(v) for k, v in data.items()})
        rose.validate()
        return rose


@dataclass
class AnchorageAttributes:
    """Marine anchorage attributes aligned with NoForeignLand / Navily / ActiveCaptain."""

    wind_rose: dict[str, float]
    swell_rose: dict[str, float]
    holding: str = "good"
    bottom_type: str = "sand"
    min_depth_m: float = 0.0
    max_depth_m: float = 0.0
    depth_datum: str = "MLLW"
    swing_room_m: float = 50.0
    dinghy_dock: bool = False
    shore_access: str = "beach"
    mooring_buoys: int = 0

    def validate(self) -> None:
        ProtectionRose.from_dict(self.wind_rose)
        ProtectionRose.from_dict(self.swell_rose)
        if self.holding not in HOLDING_RATINGS:
            raise ValueError(f"invalid holding rating: {self.holding}")
        if self.bottom_type not in BOTTOM_TYPES:
            raise ValueError(f"invalid bottom_type: {self.bottom_type}")
        if self.depth_datum not in TIDAL_DATUMS:
            raise ValueError(f"invalid depth_datum: {self.depth_datum}")
        if self.min_depth_m < 0 or self.max_depth_m < self.min_depth_m:
            raise ValueError("depth bounds invalid: require 0 <= min_depth_m <= max_depth_m")
        if self.swing_room_m < 0:
            raise ValueError("swing_room_m must be >= 0")
        if self.mooring_buoys < 0:
            raise ValueError("mooring_buoys must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


@dataclass
class MarinaAttributes:
    """Marine marina attributes (VHF, fuels, utilities, slips, transient rates)."""

    vhf_ch: str = "16"
    diesel: bool = False
    gas: bool = False
    water: bool = False
    pumpout: bool = False
    shore_power: tuple[str, ...] = ()
    slips: int = 0
    transient_rate_usd: float | None = None
    max_loa_m: float | None = None
    max_draft_m: float | None = None
    haulout: bool = False
    wifi: bool = False

    def validate(self) -> None:
        if not self.vhf_ch or not isinstance(self.vhf_ch, str):
            raise ValueError("vhf_ch must be a non-empty string")
        if self.slips < 0:
            raise ValueError("slips must be >= 0")
        if self.transient_rate_usd is not None and self.transient_rate_usd < 0:
            raise ValueError("transient_rate_usd must be >= 0")
        if self.max_loa_m is not None and self.max_loa_m <= 0:
            raise ValueError("max_loa_m must be > 0")
        if self.max_draft_m is not None and self.max_draft_m <= 0:
            raise ValueError("max_draft_m must be > 0")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        data = asdict(self)
        data["shore_power"] = list(self.shore_power)
        return data


@dataclass
class OverlandAttributes:
    """Overland campsite / dispersed camping / water / road access attributes."""

    surface: str = "gravel"
    clearance_cm: int | None = None
    vehicle_class: str = "4wd"
    water_source: str | None = None
    water_treatment_required: bool = True
    camp_sites: int = 1
    fire_ring: bool = False
    cell_signal: str = "none"
    permit_required: bool = False
    max_rig_length_m: float | None = None

    def validate(self) -> None:
        if self.camp_sites < 0:
            raise ValueError("camp_sites must be >= 0")
        if self.clearance_cm is not None and self.clearance_cm < 0:
            raise ValueError("clearance_cm must be >= 0")
        if self.max_rig_length_m is not None and self.max_rig_length_m <= 0:
            raise ValueError("max_rig_length_m must be > 0")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


@dataclass
class BackcountryAttributes:
    """Backcountry trail, camp, water cache, and alpine condition attributes."""

    elevation_m: float = 0.0
    trail_condition: str = "clear"
    snow_depth_cm: float = 0.0
    water_reliability: str = "seasonal"
    bear_canister_required: bool = False
    exposure: str = "moderate"

    def validate(self) -> None:
        if self.snow_depth_cm < 0:
            raise ValueError("snow_depth_cm must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


@dataclass
class HamAttributes:
    """Amateur radio repeater / simplex / emcomm node attributes (no personal PII)."""

    frequency_mhz: float
    mode: str = "FM"
    offset_mhz: float | None = None
    tone_hz: float | None = None
    status: str = "operational"
    emcomm_role: str = "relay"
    repeater_call: str | None = None

    def validate(self) -> None:
        if self.frequency_mhz <= 0:
            raise ValueError("frequency_mhz must be > 0")
        if self.tone_hz is not None and self.tone_hz <= 0:
            raise ValueError("tone_hz must be > 0")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


@dataclass
class HazardAttributes:
    """Marine/overland/trail hazard attributes with mandatory Non-SOLAS disclaimer."""

    hazard_type: str
    severity: str = "caution"
    verified_status: str = "unverified"
    clearance_m: float | None = None
    datum: str = "MLLW"
    notice: str = NON_SOLAS_NOTICE

    def validate(self) -> None:
        if self.severity not in HAZARD_SEVERITIES:
            raise ValueError(f"invalid hazard severity: {self.severity}")
        if self.verified_status not in ("unverified", "community_confirmed", "official", "cleared"):
            raise ValueError(f"invalid verified_status: {self.verified_status}")
        if self.datum not in TIDAL_DATUMS:
            raise ValueError(f"invalid datum: {self.datum}")
        if not self.notice or "Non-SOLAS" not in self.notice:
            raise ValueError("hazard notice must include Non-SOLAS disclaimer")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


@dataclass
class ReviewAttributes:
    """Review payload attributes."""

    rating: int
    visit_date: str | None = None
    holding_observed: str | None = None
    wind_rose_observed: dict[str, float] | None = None
    swell_rose_observed: dict[str, float] | None = None
    depth_observed_m: float | None = None
    depth_datum: str = "MLLW"

    def validate(self) -> None:
        if not (1 <= int(self.rating) <= 5):
            raise ValueError(f"review rating must be 1..5, got {self.rating}")
        if self.holding_observed is not None and self.holding_observed not in HOLDING_RATINGS:
            raise ValueError(f"invalid holding_observed: {self.holding_observed}")
        if self.wind_rose_observed is not None:
            ProtectionRose.from_dict(self.wind_rose_observed)
        if self.swell_rose_observed is not None:
            ProtectionRose.from_dict(self.swell_rose_observed)
        if self.depth_datum not in TIDAL_DATUMS:
            raise ValueError(f"invalid depth_datum: {self.depth_datum}")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


@dataclass
class ModLabel:
    """NIP-32-style subjective moderation label event (`kind:1985` equivalent)."""

    target_event_id: str
    label: str
    namespace: str = "nosignal.mod"
    reason: str = ""
    duplicate_of_id: str | None = None

    def validate(self) -> None:
        if self.label not in MOD_LABELS:
            raise ValueError(f"invalid mod label: {self.label}")
        if not (isinstance(self.target_event_id, str) and len(self.target_event_id) == 64):
            raise ValueError("target_event_id must be 64-hex BLAKE3 event_id")
        if self.label == "duplicate_of" and not self.duplicate_of_id:
            raise ValueError("duplicate_of label requires duplicate_of_id")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


# ---------------------------------------------------------------------------
# Canonical FieldNoteRecord (nosignal.fieldnotes.v2)
# ---------------------------------------------------------------------------


@dataclass
class FieldNoteRecord:
    """Canonical `nosignal.fieldnotes.v2` record (superset compatible with `v1`)."""

    id: str
    poi_id: str
    record_type: str
    domain: str
    category: str
    lat: float
    lon: float
    title: str
    body_md: str
    observed_at: float
    attributes: dict[str, Any] = field(default_factory=dict)
    schema: str = SCHEMA_V2
    geohash: str = ""
    ttl_seconds: int | None = None
    license: str = "CC0-1.0"
    source_feed_id: str = "local"
    trust_tier: str = "community"
    author_pubkey: str = ""
    signature_alg: str = "ed25519"
    signature: str = ""
    parent_ids: list[str] = field(default_factory=list)
    media: list[dict[str, Any]] = field(default_factory=list)
    notice: str | None = None
    field_patch: dict[str, Any] | None = None
    target_event_id: str | None = None
    vote_value: int | None = None

    def __post_init__(self) -> None:
        if not self.geohash:
            self.geohash = encode_geohash(self.lat, self.lon, precision=7)
        if self.record_type == "hazard" and not self.notice:
            self.notice = NON_SOLAS_NOTICE

    def validate(self) -> None:
        if self.schema != SCHEMA_V2:
            raise ValueError(f"unsupported schema: {self.schema}")
        if self.record_type not in RECORD_TYPES:
            raise ValueError(f"invalid record_type: {self.record_type}")
        if self.domain not in DOMAINS:
            raise ValueError(f"invalid domain: {self.domain}")
        if self.trust_tier not in TRUST_TIERS:
            raise ValueError(f"invalid trust_tier: {self.trust_tier}")
        if not (-90.0 <= self.lat <= 90.0 and -180.0 <= self.lon <= 180.0):
            raise ValueError("lat/lon out of bounds")
        if self.ttl_seconds is not None and self.ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be > 0")
        ok_md, findings = validate_safe_markdown(self.body_md)
        if not ok_md:
            raise ValueError(f"unsafe markdown content: {findings}")
        ok_title, title_findings = validate_safe_markdown(self.title)
        if not ok_title:
            raise ValueError(f"unsafe title content: {title_findings}")
        if self.record_type == "hazard":
            if self.ttl_seconds is None:
                raise ValueError("hazard records require ttl_seconds")
            if not self.notice or "Non-SOLAS" not in self.notice:
                raise ValueError("hazard records require Non-SOLAS notice")
            if "severity" in self.attributes:
                if self.attributes["severity"] not in HAZARD_SEVERITIES:
                    raise ValueError(f"invalid hazard severity: {self.attributes['severity']}")
        for m in self.media:
            MediaRef(**m).validate()
        reject_personal_tracks(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FieldNoteRecord":
        if data.get("schema") == SCHEMA_V1:
            data = upgrade_v1_to_v2(data)
        rec = cls(
            id=data["id"],
            poi_id=data.get("poi_id", data["id"]),
            record_type=data["record_type"],
            domain=data["domain"],
            category=data["category"],
            lat=float(data["lat"]),
            lon=float(data["lon"]),
            title=data["title"],
            body_md=data["body_md"],
            observed_at=float(data["observed_at"]),
            attributes=dict(data.get("attributes", {})),
            schema=data.get("schema", SCHEMA_V2),
            geohash=data.get("geohash", ""),
            ttl_seconds=data.get("ttl_seconds"),
            license=data.get("license", "CC0-1.0"),
            source_feed_id=data.get("source_feed_id", "local"),
            trust_tier=data.get("trust_tier", "community"),
            author_pubkey=data.get("author_pubkey", ""),
            signature_alg=data.get("signature_alg", "ed25519"),
            signature=data.get("signature", ""),
            parent_ids=list(data.get("parent_ids", [])),
            media=list(data.get("media", [])),
            notice=data.get("notice"),
            field_patch=data.get("field_patch"),
            target_event_id=data.get("target_event_id"),
            vote_value=data.get("vote_value"),
        )
        rec.validate()
        return rec


# ---------------------------------------------------------------------------
# v1 <-> v2 Compatibility, Hazard Staleness, & MarineZIM Overlay Contract
# ---------------------------------------------------------------------------


def upgrade_v1_to_v2(record: dict[str, Any]) -> dict[str, Any]:
    """Upgrade a `nosignal.fieldnotes.v1` dict cleanly into `nosignal.fieldnotes.v2`."""
    if record.get("schema") not in (SCHEMA_V1, SCHEMA_V2):
        raise ValueError(f"cannot upgrade unknown schema: {record.get('schema')}")
    upgraded = dict(record)
    upgraded["schema"] = SCHEMA_V2
    upgraded.setdefault("poi_id", record["id"])
    upgraded.setdefault("parent_ids", [])
    upgraded.setdefault("media", [])
    upgraded.setdefault("attributes", {})
    if not upgraded.get("geohash"):
        upgraded["geohash"] = encode_geohash(float(record["lat"]), float(record["lon"]), precision=7)
    if upgraded.get("record_type") == "hazard" and not upgraded.get("notice"):
        upgraded["notice"] = NON_SOLAS_NOTICE
    return upgraded


def downgrade_v2_to_v1_compat(record: dict[str, Any]) -> dict[str, Any]:
    """Project a `v2` record onto the canonical `nosignal.fieldnotes.v1` field subset."""
    v1_keys = (
        "id",
        "record_type",
        "domain",
        "category",
        "lat",
        "lon",
        "geohash",
        "title",
        "body_md",
        "attributes",
        "observed_at",
        "ttl_seconds",
        "license",
        "source_feed_id",
        "trust_tier",
        "author_pubkey",
        "signature_alg",
        "signature",
    )
    out = {k: record[k] for k in v1_keys if k in record}
    out["schema"] = SCHEMA_V1
    return out


def evaluate_hazard_staleness(record: dict[str, Any], now_ts: float) -> dict[str, Any]:
    """Evaluate TTL expiration & staleness badge for a hazard or transient condition."""
    observed_at = float(record["observed_at"])
    ttl_seconds = record.get("ttl_seconds")
    age_s = max(0.0, float(now_ts) - observed_at)
    if ttl_seconds is None:
        return {
            "age_seconds": age_s,
            "is_stale": age_s > 30 * 86_400,
            "is_expired": False,
            "badge": "aging" if age_s > 30 * 86_400 else "fresh",
            "notice": NON_SOLAS_NOTICE,
        }
    ttl = float(ttl_seconds)
    is_expired = age_s >= ttl
    is_stale = age_s >= (ttl * 0.5)
    badge = "expired" if is_expired else ("stale" if is_stale else "fresh")
    return {
        "age_seconds": age_s,
        "ttl_seconds": ttl,
        "is_stale": is_stale,
        "is_expired": is_expired,
        "badge": badge,
        "notice": NON_SOLAS_NOTICE,
    }


def map_to_marinezim_overlay(record: dict[str, Any]) -> dict[str, Any]:
    """Map a marine FieldNote into a MarineZIM non-mutating overlay feature dict.

    Preserves base chart immutability (`overlay_only: True`), maps onto one of
    MarineZIM's 11 canonical S-101 layers, attaches tidal datum (`verdat`), and
    includes the mandatory Non-SOLAS disclaimer.
    """
    rec_type = record.get("record_type", "")
    category = str(record.get("category", "")).lower()
    attrs = dict(record.get("attributes", {}))

    if rec_type == "hazard":
        if "bridge" in category or "cable" in category or "clearance" in category:
            layer = "bridges_overhead"
            verdat = attrs.get("datum", "MHW")
        elif "aton" in category or "buoy" in category or "light" in category:
            layer = "atons"
            verdat = attrs.get("datum", "MLLW")
        else:
            layer = "hazards"
            verdat = attrs.get("datum", "MLLW")
    elif "anchorage" in category or "mooring" in category:
        layer = "anchorages_areas"
        verdat = attrs.get("depth_datum", "MLLW")
    else:
        layer = "places"
        verdat = attrs.get("depth_datum", "MLLW")

    assert layer in MARINEZIM_CANONICAL_LAYERS
    return {
        "overlay_only": True,
        "mutates_base_zim": False,
        "target_s101_layer": layer,
        "feature_id": f"fn:{record['poi_id']}",
        "event_id": record.get("event_id", record.get("id")),
        "lat": float(record["lat"]),
        "lon": float(record["lon"]),
        "name": record["title"],
        "verdat": verdat,
        "datum_warning": f"Community field report referenced to {verdat}; verify against official tide predictions.",
        "notice": NON_SOLAS_NOTICE,
        "trust_tier": record.get("trust_tier", "community"),
        "observed_at": float(record["observed_at"]),
        "ttl_seconds": record.get("ttl_seconds"),
        "attributes": attrs,
        "media": list(record.get("media", [])),
    }
