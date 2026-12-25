"""Canonical `nosignal.pois.v1` schema, open-data allowlist, and strict ODbL pack isolation."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from typing import Any

POI_RECORD_SCHEMA = "nosignal.pois.v1"

# Strictly permissive / public-domain / CC0 / CDLA-Permissive-2.0 / OGL-C / CC-BY sources allowed in `core` packs.
PERMISSIVE_POI_SOURCES: frozenset[str] = frozenset(
    {
        "overture_places",
        "ridb",
        "usfs_rec",
        "nps_rec",
        "blm_rec",
        "usfws_rec",
        "usace_rec",
        "usgs_gnis",
        "nrcan_cgndb",
        "geonames",
        "usgs_nsd",
        "faa_nasr",
        "ourairports",
        "nrel_afdc",
        "openchargemap_ccby",
        "noaa_marine_poi",
        "uscg_marine_poi",
    }
)

# Strictly ODbL 1.0 sources allowed ONLY in isolated `osm` horizontal overlay packs.
ODBL_POI_SOURCES: frozenset[str] = frozenset(
    {
        "osm_pois",
        "openseamap_pois",
    }
)

ALLOWED_POI_SOURCES: frozenset[str] = PERMISSIVE_POI_SOURCES | ODBL_POI_SOURCES

PERMISSIVE_LICENSE_CLASSES: frozenset[str] = frozenset(
    {
        "public_domain",
        "cc0",
        "cdla_permissive_2_0",
        "apache_2_0",
        "cc_by_4_0",
        "ogl_canada",
        "open_state_data",
    }
)

ODBL_LICENSE_CLASSES: frozenset[str] = frozenset({"odbl_1_0"})

# Proprietary, scraping-restricted, or Non-Commercial (CC BY-NC) sources unconditionally rejected.
REJECTED_PROPRIETARY_POI_SOURCES: frozenset[str] = frozenset(
    {
        "ioverlander",
        "park4night",
        "campendium",
        "freecampsites",
        "thedyrt",
        "sekr",
        "alltrails",
        "trailforks",
        "onx",
        "gaiagps",
        "activecaptain",
        "navily",
        "waterwayguide",
        "marinas_com",
        "noforeignland",
        "squidd_io",
        "global_fishing_watch_nc",
        "repeaterbook",
        "radioid",
        "regrid",
        "google_places",
        "yelp",
    }
)

DEFAULT_ATTRIBUTION_BY_SOURCE: dict[str, str] = {
    "overture_places": "Overture Maps Foundation (CDLA-Permissive-2.0 / Apache-2.0 / CC0)",
    "ridb": "Recreation.gov RIDB (U.S. Gov Public Domain)",
    "usfs_rec": "USDA Forest Service (U.S. Gov Public Domain)",
    "nps_rec": "National Park Service (U.S. Gov Public Domain)",
    "blm_rec": "Bureau of Land Management (U.S. Gov Public Domain)",
    "usfws_rec": "U.S. Fish & Wildlife Service (U.S. Gov Public Domain)",
    "usace_rec": "U.S. Army Corps of Engineers (U.S. Gov Public Domain)",
    "usgs_gnis": "USGS Geographic Names Information System (U.S. Gov Public Domain)",
    "nrcan_cgndb": "Natural Resources Canada CGNDB (Open Government Licence – Canada)",
    "geonames": "GeoNames (CC-BY 4.0)",
    "usgs_nsd": "USGS National Structures Dataset (U.S. Gov Public Domain)",
    "faa_nasr": "FAA NASR (U.S. Gov Public Domain)",
    "ourairports": "OurAirports (Public Domain)",
    "nrel_afdc": "NREL Alternative Fuels Data Center (U.S. Gov Public Domain)",
    "openchargemap_ccby": "OpenChargeMap Contributors (CC-BY 4.0, opendata=true)",
    "osm_pois": "© OpenStreetMap contributors (ODbL 1.0)",
    "openseamap_pois": "© OpenStreetMap / OpenSeaMap contributors (ODbL 1.0)",
}


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def valid_wgs84(lat: Any, lon: Any) -> tuple[float, float] | None:
    try:
        la = float(lat)
        lo = float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(la) and math.isfinite(lo)):
        return None
    if la < -90.0 or la > 90.0 or lo < -180.0 or lo > 180.0:
        return None
    if la == 0.0 and lo == 0.0:
        return None
    return la, lo


def in_bbox(lat: float, lon: float, bbox: tuple[float, float, float, float] | None) -> bool:
    if bbox is None:
        return True
    w, s, e, n = bbox
    return w <= lon <= e and s <= lat <= n


def validate_poi_source(source_dataset: str, *hints: str) -> str:
    """Validate *source_dataset* against open-data allowlist and reject proprietary/NC sources."""
    norm = (source_dataset or "").strip().lower()
    combined = " ".join([norm, *(str(h).lower() for h in hints if h)])
    for bad in REJECTED_PROPRIETARY_POI_SOURCES:
        if bad in combined:
            raise ValueError(
                f"Proprietary or non-commercial POI source '{source_dataset}' rejected "
                "(local BYO device import only; never redistribute)."
            )
    if norm not in ALLOWED_POI_SOURCES:
        raise ValueError(
            f"Unknown or unapproved POI source '{source_dataset}'; "
            f"allowed: {sorted(ALLOWED_POI_SOURCES)}"
        )
    return norm


def normalize_poi_record(
    *,
    poi_id: str,
    name: str,
    category: str,
    lat: float,
    lon: float,
    source_dataset: str,
    license_class: str,
    subcategory: str = "",
    elev_m: float | None = None,
    attribution: str | None = None,
    updated_at: str | None = None,
    tags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build and validate a canonical `nosignal.pois.v1` record."""
    src = validate_poi_source(source_dataset)
    lic = (license_class or "").strip().lower()
    if src in ODBL_POI_SOURCES and lic not in ODBL_LICENSE_CLASSES:
        raise ValueError(f"ODbL source '{src}' must use license_class='odbl_1_0', got '{lic}'")
    if src in PERMISSIVE_POI_SOURCES and lic not in PERMISSIVE_LICENSE_CLASSES:
        raise ValueError(f"Permissive source '{src}' has invalid license_class='{lic}'")

    coords = valid_wgs84(lat, lon)
    if coords is None:
        raise ValueError(f"Invalid WGS84 coordinates for POI '{poi_id}': ({lat}, {lon})")
    la, lo = coords

    pid = str(poi_id).strip()
    if not pid:
        raise ValueError("poi_id must be non-empty")

    elev_val: float | None = None
    if elev_m is not None and elev_m != "":
        try:
            f = float(elev_m)
            if math.isfinite(f):
                elev_val = round(f, 2)
        except (TypeError, ValueError):
            elev_val = None

    clean_tags = {k: v for k, v in (tags or {}).items() if v is not None and v != ""}
    return {
        "schema": POI_RECORD_SCHEMA,
        "poi_id": pid,
        "name": (str(name).strip() or pid)[:240],
        "category": (str(category).strip().lower() or "landmark")[:64],
        "subcategory": str(subcategory or "").strip().lower()[:64],
        "lat": round(la, 6),
        "lon": round(lo, 6),
        "elev_m": elev_val,
        "source_dataset": src,
        "license_class": lic,
        "attribution": (attribution or DEFAULT_ATTRIBUTION_BY_SOURCE.get(src, src)).strip(),
        "updated_at": str(updated_at or now_utc_iso()),
        "tags_json": json.dumps(clean_tags, separators=(",", ":"), sort_keys=True),
    }


def validate_poi_pack_licenses(records: list[dict[str, Any]], *, pack_kind: str) -> list[str]:
    """Enforce hard ODbL 1.0 isolation between `core` (permissive) and `osm` (ODbL) POI packs.

    Raises `ValueError` unconditionally if any ODbL record enters a `core` pack or vice versa.
    Returns sorted unique `source_dataset` list.
    """
    kind = (pack_kind or "").strip().lower()
    if kind not in ("core", "osm"):
        raise ValueError(f"Invalid pack_kind '{pack_kind}'; expected 'core' or 'osm'")

    sources: set[str] = set()
    for rec in records:
        src = validate_poi_source(str(rec.get("source_dataset") or ""), str(rec.get("attribution") or ""))
        lic = str(rec.get("license_class") or "").strip().lower()
        is_odbl = src in ODBL_POI_SOURCES or lic in ODBL_LICENSE_CLASSES

        if kind == "core" and is_odbl:
            raise ValueError(
                f"ODbL isolation violation: ODbL source '{src}' (license '{lic}') "
                "cannot be packed into permissive 'core' POI ZIM; use pack_kind='osm'."
            )
        if kind == "osm" and not is_odbl:
            raise ValueError(
                f"ODbL isolation violation: non-ODbL source '{src}' (license '{lic}') "
                "cannot be mixed into isolated 'osm' ODbL POI ZIM; use pack_kind='core'."
            )
        sources.add(src)

    return sorted(sources)
