"""Modular open-data public lands, state parcels, and boundaries ingestion & normalization.

Supports three open-data tiers:
  - Tier 1: Federal public lands & easements (BLM SMA, USGS PAD-US, MAPLand Act easements)
  - Tier 2: Open-data state cadastral parcels (UT, MT, NC, CO, MN, AR, WI, MA)
  - Tier 3: Administrative, special-use & maritime boundaries (county/municipal,
            NPS/wilderness/roadless, wildlife/GMU, FAA SUA, NOAA/IHO MPA)

Enforces strict default PII stripping on parcel/boundary ingest and unconditionally
rejects commercial or redistribution-restricted parcel aggregators.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pyproj import Geod
from shapely.geometry import MultiPolygon, Polygon, box, mapping, shape
from shapely.geometry.base import BaseGeometry

BOUNDARIES_SCHEMA = "nosignal.boundaries.v1"
BOUNDARIES_DISCLAIMER = (
    "Not a legal survey. Boundaries are generalized for offline situational awareness and navigation only."
)

_WGS84_GEOD = Geod(ellps="WGS84")
_SQM_PER_ACRE = 4046.8564224

# Commercial / redistribution-restricted parcel aggregators (unconditionally rejected).
BLOCKED_COMMERCIAL_AGGREGATORS: tuple[str, ...] = (
    "regrid",
    "landgrid",
    "loveland",
    "reportall",
    "lightbox",
    "corelogic",
    "attom",
)

_BLOCKED_AGGREGATOR_RE = re.compile(
    r"(?:^|[^a-z0-9])(" + "|".join(re.escape(name) for name in BLOCKED_COMMERCIAL_AGGREGATORS) + r")(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)

# Exact lowercase PII field names stripped by default.
PII_EXACT_KEYS: frozenset[str] = frozenset(
    {
        "owner",
        "owner_name",
        "owner1",
        "owner2",
        "owner_1",
        "owner_2",
        "own_name",
        "ownname",
        "own_nm",
        "parcel_owner",
        "assessed_owner",
        "primary_owner",
        "secondary_owner",
        "co_owner",
        "deed_holder",
        "grantee",
        "grantor",
        "taxpayer",
        "tax_payer",
        "taxpayer_name",
        "resident",
        "resident_name",
        "occupant",
        "contact_name",
        "care_of",
        "c_o",
        "mail_addr",
        "mail_addr1",
        "mail_addr2",
        "mail_address",
        "mailing_address",
        "mailing_addr",
        "mail_street",
        "mail_city",
        "mail_state",
        "mail_zip",
        "mail_line1",
        "mail_line2",
        "mailing_city",
        "mailing_state",
        "mailing_zip",
        "mailing_country",
        "billing_addr",
        "billing_address",
        "street_address",
        "street_addr",
        "situs_addr",
        "situs_address",
        "phone",
        "phone_number",
        "telephone",
        "tel",
        "mobile",
        "email",
        "e_mail",
        "email_address",
        "ssn",
        "tax_id",
        "ein",
        "fein",
        "account_holder",
        "homestead_name",
    }
)

# Substring/token patterns matching variant state/county PII column names.
_PII_KEY_RE = re.compile(
    r"(owner|own_nam|ownnam|mail_add|mailing|taxpayer|tax_payer|deed_hold|"
    r"grantee|grantor|street_add|situs_add|billing_add|phone|telephone|"
    r"e_?mail|ssn|social_sec|resident|occupant|care_of)",
    re.IGNORECASE,
)

# Canonical ownership classes aligned with the viewer stewardship palette.
VALID_OWNERSHIP_CLASSES: frozenset[str] = frozenset(
    {
        "blm",
        "usfs",
        "nps",
        "usfws",
        "state",
        "state_trust",
        "tribal",
        "dod",
        "local",
        "private",
        "easement",
        "wildlife_gmu",
        "airspace",
        "water_mpa",
        "admin",
    }
)

VALID_PUBLIC_ACCESS: frozenset[str] = frozenset(
    {"open", "permitted", "restricted", "closed", "seasonal", "unknown"}
)

VALID_LICENSE_CLASSES: frozenset[str] = frozenset(
    {"public_domain", "cc0", "cc_by", "open_state_data"}
)


@dataclass(frozen=True)
class BoundaryAdapterSpec:
    """Metadata and field mapping definition for a single open-data boundary adapter."""

    source_id: str
    title: str
    source_tier: str  # "tier1" | "tier2" | "tier3"
    license_class: str  # "public_domain" | "cc0" | "cc_by" | "open_state_data"
    default_ownership_class: str
    default_managing_agency: str
    default_public_access: str
    default_designation: str
    upstream_url: str
    parcel_id_keys: tuple[str, ...] = ("parcel_id", "PARCEL_ID", "OBJECTID", "UNIT_ID", "id")
    acreage_keys: tuple[str, ...] = ("acreage", "ACRES", "GIS_ACRES", "CALC_ACRES", "SHAPE_Acres", "acres")
    agency_keys: tuple[str, ...] = (
        "managing_agency",
        "ADMIN_AGENCY_CODE",
        "ADMIN_UNIT_NAME",
        "Mang_Name",
        "AGENCY",
        "agency",
        "manager",
    )
    designation_keys: tuple[str, ...] = (
        "designation",
        "Des_Tp",
        "UNIT_NAME",
        "NAME",
        "name",
        "ZONE_NAME",
        "PARCEL_TYPE",
        "type",
    )
    access_keys: tuple[str, ...] = ("public_access", "Pub_Access", "ACCESS", "access", "access_status")
    updated_keys: tuple[str, ...] = (
        "source_updated_at",
        "UPDATED_AT",
        "UPDATE_DATE",
        "EDIT_DATE",
        "Date_Est",
        "MODIFIED",
        "updated_at",
    )
    ownership_keys: tuple[str, ...] = (
        "ownership_class",
        "OWN_TYPE",
        "OWNERSHIP",
        "ADMIN_AGENCY_CODE",
        "Mang_Type",
        "LAND_CLASS",
        "category",
    )


TIER1_ADAPTERS: dict[str, BoundaryAdapterSpec] = {
    "blm_sma": BoundaryAdapterSpec(
        source_id="blm_sma",
        title="BLM Surface Management Agency (SMA)",
        source_tier="tier1",
        license_class="public_domain",
        default_ownership_class="blm",
        default_managing_agency="Bureau of Land Management",
        default_public_access="open",
        default_designation="Federal Public Land",
        upstream_url="https://gbp-blm-egis.hub.arcgis.com/",
        parcel_id_keys=("parcel_id", "SMA_ID", "ADMIN_UNIT_CODE", "OBJECTID", "id"),
        agency_keys=("managing_agency", "ADMIN_AGENCY_CODE", "ADMIN_UNIT_NAME", "AGENCY", "agency"),
        designation_keys=("designation", "ADMIN_UNIT_NAME", "ADM_UNIT_NAME", "UNIT_NAME", "NAME", "name"),
    ),
    "usgs_padus": BoundaryAdapterSpec(
        source_id="usgs_padus",
        title="USGS Protected Areas Database (PAD-US)",
        source_tier="tier1",
        license_class="public_domain",
        default_ownership_class="usfs",
        default_managing_agency="Federal Land Management Agency",
        default_public_access="open",
        default_designation="Protected Area",
        upstream_url="https://www.usgs.gov/programs/gap-analysis-project/science/pad-us-data-overview",
        parcel_id_keys=("parcel_id", "Unit_Nm", "OBJECTID", "FEAT_ID", "id"),
        agency_keys=("managing_agency", "Mang_Name", "Own_Name", "AGENCY", "agency"),
        designation_keys=("designation", "Des_Tp", "Unit_Nm", "Loc_Ds", "NAME", "name"),
        access_keys=("public_access", "Pub_Access", "ACCESS", "access"),
    ),
    "mapland_easements": BoundaryAdapterSpec(
        source_id="mapland_easements",
        title="Federal MAPLand Act Easements & Rights-of-Way",
        source_tier="tier1",
        license_class="public_domain",
        default_ownership_class="easement",
        default_managing_agency="Federal Access Easement",
        default_public_access="permitted",
        default_designation="Public Access Easement / ROW",
        upstream_url="https://www.doi.gov/ocl/mapland-act",
        parcel_id_keys=("parcel_id", "EASEMENT_ID", "ROW_ID", "OBJECTID", "id"),
        agency_keys=("managing_agency", "HOLDER_AGENCY", "AGENCY", "agency"),
        designation_keys=("designation", "EASEMENT_TYPE", "ROW_TYPE", "NAME", "name"),
    ),
}

TIER2_ADAPTERS: dict[str, BoundaryAdapterSpec] = {
    "utah_ugrc": BoundaryAdapterSpec(
        source_id="utah_ugrc",
        title="Utah UGRC Open Parcels",
        source_tier="tier2",
        license_class="open_state_data",
        default_ownership_class="private",
        default_managing_agency="State of Utah / County Recorder",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://gis.utah.gov/products/sgid/cadastre/parcels/",
        parcel_id_keys=("parcel_id", "PARCEL_ID", "PARCEL_NO", "ACCOUNT_NUM", "id"),
        acreage_keys=("acreage", "PARCEL_ACRES", "ACRES", "acres"),
        designation_keys=("designation", "PROP_CLASS", "LANDUSE", "ZONE", "name"),
        ownership_keys=("ownership_class", "OWN_TYPE", "PUBLIC_TYPE", "LAND_CLASS"),
    ),
    "montana_cadastral": BoundaryAdapterSpec(
        source_id="montana_cadastral",
        title="Montana Cadastral Open Parcels",
        source_tier="tier2",
        license_class="public_domain",
        default_ownership_class="private",
        default_managing_agency="Montana State Library",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://msl.mt.gov/geoinfo/landinformation/cadastral/",
        parcel_id_keys=("parcel_id", "PARCELID", "GEOCODE", "id"),
        acreage_keys=("acreage", "TotalAcres", "ACRES", "acres"),
        designation_keys=("designation", "PropType", "LANDUSE", "name"),
        ownership_keys=("ownership_class", "OWN_TYPE", "OwnerType", "LAND_CLASS"),
    ),
    "nc_onemap": BoundaryAdapterSpec(
        source_id="nc_onemap",
        title="North Carolina OneMap Open Parcels",
        source_tier="tier2",
        license_class="open_state_data",
        default_ownership_class="private",
        default_managing_agency="NC OneMap",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://www.nconemap.gov/pages/parcels",
        parcel_id_keys=("parcel_id", "parno", "altparno", "nconemap_id", "id"),
        acreage_keys=("acreage", "gisacres", "ACRES", "acres"),
        designation_keys=("designation", "parusedesc", "struct", "name"),
        ownership_keys=("ownership_class", "owntype", "OWN_TYPE", "LAND_CLASS"),
    ),
    "colorado_parcels": BoundaryAdapterSpec(
        source_id="colorado_parcels",
        title="Colorado Open Parcels",
        source_tier="tier2",
        license_class="open_state_data",
        default_ownership_class="private",
        default_managing_agency="Colorado Open Data Portal",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://data.colorado.gov/",
        parcel_id_keys=("parcel_id", "PARCEL_NUM", "PARCEL_ID", "PIN", "id"),
        acreage_keys=("acreage", "ACRES", "GIS_ACRES", "acres"),
        designation_keys=("designation", "LAND_USE", "CLASS_DESC", "name"),
    ),
    "minnesota_parcels": BoundaryAdapterSpec(
        source_id="minnesota_parcels",
        title="Minnesota Geospatial Commons Open Parcels",
        source_tier="tier2",
        license_class="open_state_data",
        default_ownership_class="private",
        default_managing_agency="Minnesota Geospatial Commons",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://gisdata.mn.gov/",
        parcel_id_keys=("parcel_id", "PIN", "COUNTY_PIN", "PARCEL_ID", "id"),
        acreage_keys=("acreage", "ACRES_DEED", "ACRES_POLY", "ACRES", "acres"),
        designation_keys=("designation", "USECLASS1", "LAND_CLASS", "name"),
    ),
    "arkansas_parcels": BoundaryAdapterSpec(
        source_id="arkansas_parcels",
        title="Arkansas GIS Office Open Parcels",
        source_tier="tier2",
        license_class="public_domain",
        default_ownership_class="private",
        default_managing_agency="Arkansas GIS Office",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://gis.arkansas.gov/",
        parcel_id_keys=("parcel_id", "PARCELID", "PARCEL_NO", "id"),
        acreage_keys=("acreage", "ACREAGE", "ACRES", "acres"),
        designation_keys=("designation", "TYPE", "LANDUSE", "name"),
    ),
    "wisconsin_parcels": BoundaryAdapterSpec(
        source_id="wisconsin_parcels",
        title="Wisconsin Statewide Parcel Map",
        source_tier="tier2",
        license_class="open_state_data",
        default_ownership_class="private",
        default_managing_agency="Wisconsin Land Information Program",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://www.sco.wisc.edu/parcels/",
        parcel_id_keys=("parcel_id", "PARCELID", "STATEID", "TAXPARCELID", "id"),
        acreage_keys=("acreage", "GISACRES", "DEEDACRES", "ACRES", "acres"),
        designation_keys=("designation", "PROPCLASS", "LANDUSE", "name"),
    ),
    "massachusetts_parcels": BoundaryAdapterSpec(
        source_id="massachusetts_parcels",
        title="MassGIS Standardized Open Parcels",
        source_tier="tier2",
        license_class="public_domain",
        default_ownership_class="private",
        default_managing_agency="MassGIS",
        default_public_access="closed",
        default_designation="State Cadastral Parcel",
        upstream_url="https://www.mass.gov/info-details/massgis-data-property-tax-parcels",
        parcel_id_keys=("parcel_id", "LOC_ID", "MAP_PAR_ID", "PROP_ID", "id"),
        acreage_keys=("acreage", "LOT_SIZE", "ACRES", "acres"),
        designation_keys=("designation", "USE_CODE", "STYLE", "name"),
    ),
}

TIER3_ADAPTERS: dict[str, BoundaryAdapterSpec] = {
    "county_municipal": BoundaryAdapterSpec(
        source_id="county_municipal",
        title="County & Municipal Administrative Boundaries",
        source_tier="tier3",
        license_class="public_domain",
        default_ownership_class="admin",
        default_managing_agency="Local / County Government",
        default_public_access="unknown",
        default_designation="Administrative Boundary",
        upstream_url="https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html",
        parcel_id_keys=("parcel_id", "GEOID", "FIPS", "id"),
        designation_keys=("designation", "NAMELSAD", "NAME", "name"),
    ),
    "nps_wilderness_roadless": BoundaryAdapterSpec(
        source_id="nps_wilderness_roadless",
        title="National Park, Wilderness & Roadless Boundaries",
        source_tier="tier3",
        license_class="public_domain",
        default_ownership_class="nps",
        default_managing_agency="National Park Service",
        default_public_access="open",
        default_designation="Wilderness / National Park",
        upstream_url="https://public-nps.opendata.arcgis.com/",
        parcel_id_keys=("parcel_id", "UNIT_CODE", "GLOBALID", "OBJECTID", "id"),
        agency_keys=("managing_agency", "AGENCY", "ADMIN_AGENCY", "agency"),
        designation_keys=("designation", "UNIT_NAME", "UNIT_TYPE", "WILDERNESS_NAME", "NAME", "name"),
    ),
    "wildlife_gmu": BoundaryAdapterSpec(
        source_id="wildlife_gmu",
        title="Wildlife Management Areas & GMU Hunt Units",
        source_tier="tier3",
        license_class="open_state_data",
        default_ownership_class="wildlife_gmu",
        default_managing_agency="State Wildlife Agency",
        default_public_access="seasonal",
        default_designation="Game Management Unit",
        upstream_url="https://www.fws.gov/",
        parcel_id_keys=("parcel_id", "GMU_ID", "UNIT_ID", "UNIT", "id"),
        designation_keys=("designation", "UNIT_NAME", "GMU_NAME", "NAME", "name"),
        access_keys=("public_access", "HUNT_ACCESS", "ACCESS", "access"),
    ),
    "faa_sua": BoundaryAdapterSpec(
        source_id="faa_sua",
        title="FAA Special-Use Airspace (SUA)",
        source_tier="tier3",
        license_class="public_domain",
        default_ownership_class="airspace",
        default_managing_agency="Federal Aviation Administration",
        default_public_access="restricted",
        default_designation="Special-Use Airspace",
        upstream_url="https://adds-faa.opendata.arcgis.com/",
        parcel_id_keys=("parcel_id", "GLOBAL_ID", "IDENT", "SUA_ID", "id"),
        designation_keys=("designation", "NAME", "TYPE_CODE", "DESIGNATOR", "name"),
    ),
    "noaa_iho_mpa": BoundaryAdapterSpec(
        source_id="noaa_iho_mpa",
        title="NOAA / IHO Territorial Waters & MPAs",
        source_tier="tier3",
        license_class="public_domain",
        default_ownership_class="water_mpa",
        default_managing_agency="NOAA Office of National Marine Sanctuaries",
        default_public_access="permitted",
        default_designation="Marine Protected Area",
        upstream_url="https://marineprotectedareas.noaa.gov/",
        parcel_id_keys=("parcel_id", "Site_ID", "MPA_ID", "OBJECTID", "id"),
        agency_keys=("managing_agency", "Gov_Level", "Agency", "AGENCY", "agency"),
        designation_keys=("designation", "Site_Name", "Design", "NAME", "name"),
        access_keys=("public_access", "Constancy", "ACCESS", "access"),
    ),
}

BOUNDARY_ADAPTERS: dict[str, BoundaryAdapterSpec] = {
    **TIER1_ADAPTERS,
    **TIER2_ADAPTERS,
    **TIER3_ADAPTERS,
}


def reject_commercial_aggregator(*values: Any) -> None:
    """Raise ValueError if any supplied identifier, URL, or metadata mentions a blocked aggregator."""
    for raw in values:
        if raw is None:
            continue
        if isinstance(raw, dict):
            text = json.dumps(raw, sort_keys=True, default=str)
        elif isinstance(raw, (list, tuple, set)):
            text = " ".join(str(x) for x in raw)
        else:
            text = str(raw)
        match = _BLOCKED_AGGREGATOR_RE.search(text)
        if match:
            raise ValueError(
                f"Commercial/redistribution-restricted parcel aggregator rejected: '{match.group(1)}'. "
                "Only public-domain and open-data boundary sources are allowed."
            )


def list_boundary_adapters(*, tier: str | None = None) -> list[dict[str, Any]]:
    """Return metadata records for all registered open-data boundary adapters."""
    out: list[dict[str, Any]] = []
    for spec in BOUNDARY_ADAPTERS.values():
        if tier and spec.source_tier != tier:
            continue
        out.append(
            {
                "source_id": spec.source_id,
                "title": spec.title,
                "source_tier": spec.source_tier,
                "license_class": spec.license_class,
                "default_ownership_class": spec.default_ownership_class,
                "default_managing_agency": spec.default_managing_agency,
                "default_public_access": spec.default_public_access,
                "default_designation": spec.default_designation,
                "upstream_url": spec.upstream_url,
            }
        )
    return out


def get_boundary_adapter(source_id: str) -> BoundaryAdapterSpec:
    """Look up a registered adapter by *source_id*, rejecting blocked commercial aggregators."""
    reject_commercial_aggregator(source_id)
    key = source_id.strip().lower()
    if key not in BOUNDARY_ADAPTERS:
        known = ", ".join(sorted(BOUNDARY_ADAPTERS))
        raise KeyError(f"Unknown boundary adapter '{source_id}'. Registered adapters: {known}")
    return BOUNDARY_ADAPTERS[key]


# Non-PII land-classification keys that contain substrings like "owner".
NON_PII_ALLOWLIST_KEYS: frozenset[str] = frozenset(
    {
        "ownership",
        "ownership_class",
        "ownership_type",
        "own_type",
        "owntype",
        "owner_type",
        "ownertype",
        "own_class",
        "own_cat",
        "public_type",
        "land_class",
    }
)


def _is_pii_key(key: str) -> bool:
    low = key.strip().lower()
    if low in NON_PII_ALLOWLIST_KEYS:
        return False
    if low in PII_EXACT_KEYS:
        return True
    return bool(_PII_KEY_RE.search(low))


def strip_pii_fields(props: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Recursively strip PII keys from a feature properties dict.

    Returns `(sanitized_dict, sorted_stripped_field_names)`. Never retains PII values.
    """
    stripped: set[str] = set()

    def _clean(obj: Any) -> Any:
        if isinstance(obj, dict):
            cleaned: dict[str, Any] = {}
            for k, v in obj.items():
                k_str = str(k)
                if _is_pii_key(k_str):
                    stripped.add(k_str)
                    continue
                cleaned[k_str] = _clean(v)
            return cleaned
        if isinstance(obj, list):
            return [_clean(item) for item in obj]
        return obj

    result = _clean(props)
    if not isinstance(result, dict):
        result = {}
    return result, sorted(stripped)


def _first_present(props: dict[str, Any], keys: tuple[str, ...]) -> Any:
    lower_map = {k.lower(): v for k, v in props.items()}
    for key in keys:
        if key in props and props[key] not in (None, ""):
            return props[key]
        low = key.lower()
        if low in lower_map and lower_map[low] not in (None, ""):
            return lower_map[low]
    return None


def _normalize_ownership_class(raw: Any, agency: str, default: str) -> str:
    if raw is not None:
        raw_low = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
        if raw_low in VALID_OWNERSHIP_CLASSES:
            return raw_low
    # If upstream gave no explicit ownership_class and caller chose a specialized Tier 3
    # adapter (e.g. admin, wildlife_gmu, airspace, water_mpa), trust its default directly.
    if raw is None and default in {"admin", "local", "wildlife_gmu", "airspace", "water_mpa", "easement"}:
        return default
    combined = f"{raw or ''} {agency}".strip().lower()
    if re.search(r"\b(blm|bureau of land management)\b", combined):
        return "blm"
    if re.search(r"\b(usfs|forest service|u\.s\. forest|national forest|nfs)\b", combined):
        return "usfs"
    if re.search(r"\b(nps|national park|national monument)\b", combined):
        return "nps"
    if re.search(r"\b(usfws|fish and wildlife|fish & wildlife|wildlife refuge|fws)\b", combined):
        return "usfws"
    if re.search(r"\b(state trust|sitla|school trust|trust land)\b", combined):
        return "state_trust"
    if re.search(r"\b(tribal|bia|indian reservation|reservation|tribal nation)\b", combined):
        return "tribal"
    if re.search(r"\b(dod|department of defense|military|army|navy|air force|usmc|corps of engineers)\b", combined):
        return "dod"
    if re.search(r"\b(easement|right-of-way|right of way|mapland)\b", combined):
        return "easement"
    if re.search(r"\b(gmu|game management|hunt unit|wildlife management area)\b", combined):
        return "wildlife_gmu"
    if re.search(r"\b(faa|airspace|moa|restricted area|sua)\b", combined):
        return "airspace"
    if re.search(r"\b(noaa|iho|marine protected|mpa|territorial water|marine sanctuar)\b", combined):
        return "water_mpa"
    if re.search(r"\b(state park|state dnr|state dot|state land|state of)\b", combined):
        return "state"
    if re.search(r"\b(county|city|municipal|township|local government)\b", combined):
        return "local"
    if re.search(r"\b(private|priv|fee simple)\b", combined):
        return "private"
    return default if default in VALID_OWNERSHIP_CLASSES else "admin"


def _normalize_public_access(raw: Any, ownership_class: str, default: str) -> str:
    if raw is not None:
        val = str(raw).strip().lower()
        if val in VALID_PUBLIC_ACCESS:
            return val
        if val in {"oa", "open access", "yes", "public", "true", "unrestricted"}:
            return "open"
        if val in {"ra", "restricted access", "limited", "permit", "permit required"}:
            return "permitted" if "permit" in val else "restricted"
        if val in {"xa", "closed", "no", "private", "none", "false", "no public access"}:
            return "closed"
        if val in {"seasonal", "seasonally open"}:
            return "seasonal"
        if val in {"uk", "unknown", "undetermined"}:
            return "unknown"
    if ownership_class == "private":
        return "closed"
    if ownership_class in {"blm", "usfs", "nps", "usfws", "state"}:
        return "open"
    if ownership_class == "dod":
        return "restricted"
    return default if default in VALID_PUBLIC_ACCESS else "unknown"


def _geodesic_acres(geom: BaseGeometry) -> float:
    area_m2, _ = _WGS84_GEOD.geometry_area_perimeter(geom)
    return round(abs(float(area_m2)) / _SQM_PER_ACRE, 2)


def _normalize_timestamp(raw: Any) -> str:
    if raw is not None and str(raw).strip():
        text = str(raw).strip()
        # Keep ISO-8601 date or timestamp verbatim if parseable
        if re.match(r"^\d{4}-\d{2}-\d{2}", text):
            return text
        if re.match(r"^\d{8}$", text):
            return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
        return text
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _synthesize_parcel_id(source_id: str, geom_json: dict[str, Any], index: int) -> str:
    digest = hashlib.blake2b(
        json.dumps(geom_json, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        digest_size=5,
    ).hexdigest()
    return f"{source_id.upper()}-{index:04d}-{digest}"


def _coerce_polygonal(geom: BaseGeometry) -> Polygon | MultiPolygon | None:
    if geom.is_empty:
        return None
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.is_empty:
        return None
    if isinstance(geom, (Polygon, MultiPolygon)):
        return geom
    if geom.geom_type == "GeometryCollection":
        polys = [g for g in geom.geoms if isinstance(g, (Polygon, MultiPolygon)) and not g.is_empty]
        if not polys:
            return None
        flat: list[Polygon] = []
        for g in polys:
            if isinstance(g, Polygon):
                flat.append(g)
            else:
                flat.extend(list(g.geoms))
        return flat[0] if len(flat) == 1 else MultiPolygon(flat)
    return None


def normalize_boundaries_collection(
    raw_fc: dict[str, Any],
    *,
    source_id: str = "blm_sma",
    source_url: str | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    strip_pii: bool = True,
) -> dict[str, Any]:
    """Normalize a GeoJSON FeatureCollection into `nosignal.boundaries.v1`.

    Validates against commercial aggregator blocklist, strips PII fields by default,
    computes WGS84 geodesic acreage when missing, optionally clips to *bbox*, and emits
    collection-level audit metadata.
    """
    meta_in = raw_fc.get("metadata") if isinstance(raw_fc.get("metadata"), dict) else {}
    reject_commercial_aggregator(
        source_id,
        source_url,
        meta_in.get("provider"),
        meta_in.get("source"),
        meta_in.get("source_id"),
        meta_in.get("source_url"),
        meta_in.get("vendor"),
        meta_in.get("license"),
        raw_fc.get("name"),
    )

    spec = get_boundary_adapter(source_id)
    if spec.license_class not in VALID_LICENSE_CLASSES:
        raise ValueError(f"Unsupported license class '{spec.license_class}' on adapter '{source_id}'")

    clip_geom = box(*bbox) if bbox is not None else None
    raw_features = raw_fc.get("features") or []

    out_features: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    all_stripped_fields: set[str] = set()
    dropped_invalid = 0
    dropped_bbox = 0
    minx = float("inf")
    miny = float("inf")
    maxx = float("-inf")
    maxy = float("-inf")

    counts_class: dict[str, int] = {}
    counts_access: dict[str, int] = {}

    for idx, feat in enumerate(raw_features):
        if not isinstance(feat, dict):
            dropped_invalid += 1
            continue
        geom_raw = feat.get("geometry")
        if not isinstance(geom_raw, dict):
            dropped_invalid += 1
            continue
        try:
            geom = _coerce_polygonal(shape(geom_raw))
        except Exception:
            dropped_invalid += 1
            continue
        if geom is None:
            dropped_invalid += 1
            continue

        if clip_geom is not None:
            if not geom.intersects(clip_geom):
                dropped_bbox += 1
                continue
            geom = _coerce_polygonal(geom.intersection(clip_geom))
            if geom is None:
                dropped_bbox += 1
                continue

        raw_props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
        reject_commercial_aggregator(
            raw_props.get("provider"),
            raw_props.get("vendor"),
            raw_props.get("source_vendor"),
        )

        if strip_pii:
            props, stripped = strip_pii_fields(raw_props)
            all_stripped_fields.update(stripped)
        else:
            props = dict(raw_props)

        geom_dict = mapping(geom)
        raw_pid = _first_present(props, spec.parcel_id_keys)
        parcel_id = str(raw_pid).strip() if raw_pid is not None else _synthesize_parcel_id(spec.source_id, geom_dict, idx)

        raw_agency = _first_present(props, spec.agency_keys)
        managing_agency = str(raw_agency).strip() if raw_agency is not None else spec.default_managing_agency

        raw_own = _first_present(props, spec.ownership_keys)
        ownership_class = _normalize_ownership_class(raw_own, managing_agency, spec.default_ownership_class)

        dedupe_key = (parcel_id, ownership_class)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        raw_access = _first_present(props, spec.access_keys)
        public_access = _normalize_public_access(raw_access, ownership_class, spec.default_public_access)

        raw_desig = _first_present(props, spec.designation_keys)
        designation = str(raw_desig).strip() if raw_desig is not None else spec.default_designation

        raw_acres = _first_present(props, spec.acreage_keys)
        acreage: float | None = None
        if raw_acres is not None:
            try:
                parsed = float(raw_acres)
                if parsed > 0:
                    acreage = round(parsed, 2)
            except (TypeError, ValueError):
                acreage = None
        if acreage is None:
            acreage = _geodesic_acres(geom)

        raw_updated = _first_present(props, spec.updated_keys)
        source_updated_at = _normalize_timestamp(raw_updated)

        norm_props: dict[str, Any] = {
            "parcel_id": parcel_id,
            "acreage": acreage,
            "ownership_class": ownership_class,
            "managing_agency": managing_agency,
            "public_access": public_access,
            "designation": designation,
            "source_updated_at": source_updated_at,
            "not_legal_survey": True,
            "pii_stripped": bool(strip_pii),
            "license_class": spec.license_class,
            "source_tier": spec.source_tier,
            "source_id": spec.source_id,
        }

        b = geom.bounds
        minx = min(minx, b[0])
        miny = min(miny, b[1])
        maxx = max(maxx, b[2])
        maxy = max(maxy, b[3])

        counts_class[ownership_class] = counts_class.get(ownership_class, 0) + 1
        counts_access[public_access] = counts_access.get(public_access, 0) + 1

        out_features.append(
            {
                "type": "Feature",
                "id": parcel_id,
                "geometry": geom_dict,
                "properties": norm_props,
            }
        )

    bounds = (
        [round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6)]
        if out_features
        else (list(bbox) if bbox is not None else None)
    )

    return {
        "type": "FeatureCollection",
        "features": out_features,
        "metadata": {
            "schema": BOUNDARIES_SCHEMA,
            "layer_kind": "boundaries",
            "not_legal_survey": True,
            "disclaimer": BOUNDARIES_DISCLAIMER,
            "pii_stripped": bool(strip_pii),
            "feature_count": len(out_features),
            "dropped_invalid_geometry": dropped_invalid,
            "dropped_outside_bbox": dropped_bbox,
            "stripped_pii_field_count": len(all_stripped_fields),
            "stripped_pii_fields": sorted(all_stripped_fields),
            "counts_by_ownership_class": dict(sorted(counts_class.items())),
            "counts_by_public_access": dict(sorted(counts_access.items())),
            "counts_by_source_tier": {spec.source_tier: len(out_features)} if out_features else {},
            "license_classes": [spec.license_class],
            "source_ids": [spec.source_id],
            "bounds": bounds,
        },
    }


def merge_boundary_collections(collections: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge multiple normalized `nosignal.boundaries.v1` collections into one unified dataset."""
    merged_features: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    counts_class: dict[str, int] = {}
    counts_access: dict[str, int] = {}
    counts_tier: dict[str, int] = {}
    license_classes: set[str] = set()
    source_ids: set[str] = set()
    stripped_fields: set[str] = set()
    dropped_invalid = 0
    dropped_bbox = 0
    all_pii_stripped = True
    minx = float("inf")
    miny = float("inf")
    maxx = float("-inf")
    maxy = float("-inf")

    for fc in collections:
        meta = fc.get("metadata") if isinstance(fc.get("metadata"), dict) else {}
        reject_commercial_aggregator(meta.get("source_ids"), meta.get("provider"), meta.get("vendor"))
        if not meta.get("pii_stripped", True):
            all_pii_stripped = False
        dropped_invalid += int(meta.get("dropped_invalid_geometry", 0))
        dropped_bbox += int(meta.get("dropped_outside_bbox", 0))
        stripped_fields.update(str(f) for f in (meta.get("stripped_pii_fields") or []))
        license_classes.update(str(c) for c in (meta.get("license_classes") or []))
        source_ids.update(str(s) for s in (meta.get("source_ids") or []))

        for feat in fc.get("features") or []:
            props = feat.get("properties") or {}
            sid = str(props.get("source_id") or "")
            pid = str(props.get("parcel_id") or "")
            own = str(props.get("ownership_class") or "admin")
            acc = str(props.get("public_access") or "unknown")
            tier = str(props.get("source_tier") or "tier1")
            key = (sid, pid, own)
            if key in seen:
                continue
            seen.add(key)
            merged_features.append(feat)
            counts_class[own] = counts_class.get(own, 0) + 1
            counts_access[acc] = counts_access.get(acc, 0) + 1
            counts_tier[tier] = counts_tier.get(tier, 0) + 1
            if props.get("license_class"):
                license_classes.add(str(props["license_class"]))
            if sid:
                source_ids.add(sid)
            geom = feat.get("geometry")
            if geom:
                try:
                    b = shape(geom).bounds
                    minx = min(minx, b[0])
                    miny = min(miny, b[1])
                    maxx = max(maxx, b[2])
                    maxy = max(maxy, b[3])
                except Exception:
                    pass

    bounds = (
        [round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6)]
        if merged_features and minx <= maxx and miny <= maxy
        else None
    )

    return {
        "type": "FeatureCollection",
        "features": merged_features,
        "metadata": {
            "schema": BOUNDARIES_SCHEMA,
            "layer_kind": "boundaries",
            "not_legal_survey": True,
            "disclaimer": BOUNDARIES_DISCLAIMER,
            "pii_stripped": all_pii_stripped,
            "feature_count": len(merged_features),
            "dropped_invalid_geometry": dropped_invalid,
            "dropped_outside_bbox": dropped_bbox,
            "stripped_pii_field_count": len(stripped_fields),
            "stripped_pii_fields": sorted(stripped_fields),
            "counts_by_ownership_class": dict(sorted(counts_class.items())),
            "counts_by_public_access": dict(sorted(counts_access.items())),
            "counts_by_source_tier": dict(sorted(counts_tier.items())),
            "license_classes": sorted(license_classes),
            "source_ids": sorted(source_ids),
            "bounds": bounds,
        },
    }


def load_and_normalize_boundaries_file(
    input_path: Path,
    *,
    source_id: str = "blm_sma",
    bbox: tuple[float, float, float, float] | None = None,
    strip_pii: bool = True,
) -> dict[str, Any]:
    """Read an offline GeoJSON file and normalize it with the selected open-data adapter."""
    reject_commercial_aggregator(source_id, str(input_path))
    raw_text = Path(input_path).read_text(encoding="utf-8")
    raw_fc = json.loads(raw_text)
    if not isinstance(raw_fc, dict) or raw_fc.get("type") != "FeatureCollection":
        raise ValueError(f"Expected GeoJSON FeatureCollection in {input_path}")
    return normalize_boundaries_collection(
        raw_fc,
        source_id=source_id,
        source_url=str(input_path),
        bbox=bbox,
        strip_pii=strip_pii,
    )
