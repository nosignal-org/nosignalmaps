"""USFS EDW & USGS National Map Transportation fetcher for hiking trails, fire roads, and backcountry highways."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
import logging
import re
import tempfile
import time
from pathlib import Path
from typing import Any
import zipfile

import numpy as np
import requests
from shapely import force_2d, transform as shapely_transform_coords
from shapely.geometry import box, mapping, shape

from terrazim.fetch.safe_zip import safe_extract_zip

logger = logging.getLogger(__name__)

USFS_TRAILS_URL = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_TrailNFSPublish_01/MapServer/0/query"
USFS_ROADS_URL = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_RoadBasic_01/MapServer/0/query"
# Note: EDW_MVUM_01/MapServer/0 is a non-queryable group layer ("MVUM Symbology").
# Layer 1 is MVUM Roads and Layer 2 is MVUM Motorized Trails.
USFS_MVUM_ROADS_URL = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MVUM_01/MapServer/1/query"
USFS_MVUM_TRAILS_URL = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MVUM_01/MapServer/2/query"
USFS_MVUM_URL = USFS_MVUM_ROADS_URL  # backwards-compatible alias
NPS_TRAILS_URL = (
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/"
    "National_Park_Service_Trails/FeatureServer/0/query"
)
BLM_GTLF_ROADS_URL = (
    "https://gis.blm.gov/arcgis/rest/services/transportation/"
    "BLM_Natl_GTLF_Public_Display/MapServer/0/query"
)
BLM_GTLF_TRAILS_URL = (
    "https://gis.blm.gov/arcgis/rest/services/transportation/"
    "BLM_Natl_GTLF_Public_Display/MapServer/2/query"
)
USFS_TRAILS_GDB_URL = "https://data.fs.usda.gov/geodata/edw/edw_resources/fc/S_USA.TrailNFS_Publish.gdb.zip"
USFS_ROADS_GDB_URL = "https://data.fs.usda.gov/geodata/edw/edw_resources/fc/S_USA.RoadCore_FS.gdb.zip"
USGS_TRAN_STATE_GPKG_TEMPLATE = (
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/Tran/GPKG/TRAN_{state}_State_GPKG.zip"
)
USGS_HIGHWAYS_URL = "https://carto.nationalmap.gov/arcgis/rest/services/transportation/MapServer/30/query"
USGS_CONNECTORS_URL = "https://carto.nationalmap.gov/arcgis/rest/services/transportation/MapServer/31/query"
USGS_4WD_URL = "https://carto.nationalmap.gov/arcgis/rest/services/transportation/MapServer/35/query"
USGS_TRAILS_URL = "https://carto.nationalmap.gov/arcgis/rest/services/transportation/MapServer/37/query"

_SEASON_RE = re.compile(
    r"(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\s*(?:-|–|—|to)\s*(\d{1,2})/(\d{1,2})(?:/\d{2,4})?",
    re.IGNORECASE,
)

_MAX_PAGES = 20
_PAGE_SIZE = 1000


def _strip_z_and_round(geom: Any, decimals: int = 5) -> Any:
    flat = force_2d(geom)
    return shapely_transform_coords(flat, lambda coords: np.round(coords, decimals))


def _clip_line_geometry(
    raw_geom: dict[str, Any] | None,
    clip_box: Any,
    decimals: int = 5,
) -> dict[str, Any] | None:
    if not raw_geom:
        return None
    try:
        geom = shape(raw_geom)
    except Exception:
        return None
    if geom.is_empty:
        return None
    clipped = geom.intersection(clip_box)
    if clipped.is_empty:
        return None
    flat = _strip_z_and_round(clipped, decimals=decimals)
    if flat.is_empty:
        return None
    mapped = mapping(flat)
    if mapped.get("type") not in ("LineString", "MultiLineString"):
        return None
    return mapped


def _pick_str(props: dict[str, Any], *keys: str) -> str:
    lower_map = {str(k).lower(): v for k, v in props.items()}
    for k in keys:
        val = props.get(k)
        if val is None:
            val = lower_map.get(k.lower())
        if val is not None:
            s = str(val).strip()
            if s and s.lower() not in ("none", "null", "<null>"):
                return s
    return ""


def _query_arcgis_geojson(
    url: str,
    geom_arg: str,
    out_fields: str,
    *,
    session: Any,
    timeout: int,
    label: str,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    offset = 0

    for _ in range(_MAX_PAGES):
        params = {
            "geometry": geom_arg,
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "outSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": out_fields,
            "geometryPrecision": 5,
            "f": "geojson",
            "resultRecordCount": _PAGE_SIZE,
            "resultOffset": offset,
        }

        payload: dict[str, Any] | None = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                resp = session.get(url, params=params, timeout=timeout)
                if getattr(resp, "status_code", 200) >= 400:
                    resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and data.get("error"):
                    raise requests.RequestException(f"ArcGIS error: {data.get('error')}")
                if not isinstance(data, dict):
                    raise requests.RequestException("Unexpected non-dict GeoJSON response")
                payload = data
                break
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning("Trails layer %s retry 1/1 after %s", label, exc)
                    time.sleep(1.0)

        if payload is None:
            logger.warning("Trails layer %s unavailable (%s); continuing without it", label, last_exc)
            break

        features = payload.get("features") or []
        if not features:
            break
        collected.extend(features)

        exceeded = bool(payload.get("exceededTransferLimit"))
        props_obj = payload.get("properties") or {}
        if isinstance(props_obj, dict) and props_obj.get("exceededTransferLimit"):
            exceeded = True
        if len(features) < _PAGE_SIZE and not exceeded:
            break
        offset += len(features)

    return collected


def _normalize_road_key(raw: str) -> str:
    cleaned = re.sub(r"^FS\s+", "", raw.strip(), flags=re.IGNORECASE)
    return re.sub(r"[^A-Z0-9]+", "", cleaned.upper())


def _is_level1_closed(maint_level: str) -> bool:
    s = (maint_level or "").strip().lower()
    if not s:
        return False
    return s.startswith("1") or "basic custodial care" in s or "closed" in s


def _parse_mvum_season(open_season: str, check_date: date) -> bool | None:
    """Return True if *check_date* is outside *open_season* (e.g. ``04/01-12/31``), False if inside, None if unparseable."""
    text = (open_season or "").strip()
    if not text:
        return None
    low = text.lower()
    if "yearlong" in low or "year-round" in low or "01/01-12/31" in low or "1/1-12/31" in low:
        return False
    m = _SEASON_RE.search(text)
    if not m:
        return None
    sm, sd, em, ed = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
    if not (1 <= sm <= 12 and 1 <= sd <= 31 and 1 <= em <= 12 and 1 <= ed <= 31):
        return None
    start_md = (sm, sd)
    end_md = (em, ed)
    cur_md = (check_date.month, check_date.day)
    if start_md <= end_md:
        in_season = start_md <= cur_md <= end_md
    else:
        # Wrap-around winter season (e.g. 11/01-03/31)
        in_season = cur_md >= start_md or cur_md <= end_md
    return not in_season


def _build_mvum_lookup(mvum_raw: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    lookup: dict[str, dict[str, str]] = {}
    for feat in mvum_raw:
        p = feat.get("properties") or {}
        if not isinstance(p, dict):
            continue
        open_season = _pick_str(
            p,
            "SEASONAL",
            "OPEN_SEASON",
            "OPER_SEASON",
            "DATESOPEN",
            "SEASON_OPEN_CLOSE",
            "OPEN_FOR_USE_DATES",
        )
        vehicle_class = _pick_str(
            p,
            "VEHICLE_CLASS",
            "MVUM_SYMBOL_DESC",
            "PASSENGER",
            "HIGH_CLEARANCE",
            "OHV_ALLOWED",
            "SYMBOL_NAME",
        )
        if not vehicle_class:
            # Infer from common USFS MVUM boolean/attribute columns if present
            if _pick_str(p, "PASSENGER_VEH").upper() in ("Y", "YES", "1", "TRUE"):
                vehicle_class = "Highway-Legal Vehicles"
            elif _pick_str(p, "HIGH_CLEARANCE").upper() in ("Y", "YES", "1", "TRUE"):
                vehicle_class = "High-Clearance Vehicles"
            elif _pick_str(p, "ATV").upper() in ("Y", "YES", "1", "TRUE") or _pick_str(p, "MOTORCYCLE").upper() in ("Y", "YES", "1", "TRUE"):
                vehicle_class = "OHV / Motorized Trails"
        open_for_use_to = _pick_str(p, "OPENFORUSETO")
        dispersed_camping = _pick_str(
            p,
            "DISPERSED_CAMPING",
            "DISPERSED_CAMP",
            "CAMPING_CORRIDOR",
            "CAMPING_ALLOWED",
            "MVUM_CAMPING",
        )
        info = {
            "open_season": open_season,
            "vehicle_class": vehicle_class,
            "open_for_use_to": open_for_use_to,
            "dispersed_camping": dispersed_camping,
        }
        for key_col in ("ID", "RTE_NO", "ROUTE_NO", "ROAD_NO", "TRAIL_NO", "NAME", "TRAIL_NAME"):
            val = _pick_str(p, key_col)
            if val:
                norm = _normalize_road_key(val)
                if norm and norm not in lookup:
                    lookup[norm] = info
    return lookup


def _trail_dedup_key(name: str, clipped_geom: dict[str, Any]) -> tuple[str, int, int] | None:
    norm = re.sub(r"[^a-z0-9]+", "", (name or "").lower())
    if not norm or norm in ("foresttrail", "backcountrytrail", "trail"):
        return None
    try:
        c = shape(clipped_geom).centroid
        return (norm, int(round(c.x * 100)), int(round(c.y * 100)))
    except Exception:
        return None


def fetch_trails_and_fire_roads(
    bbox: tuple[float, float, float, float],
    *,
    output_path: Path | None = None,
    session: Any | None = None,
    timeout: int = 25,
    include_mvum: bool = True,
    as_of_date: date | datetime | None = None,
) -> dict[str, Any]:
    """Fetch clipped USFS + USGS hiking trails, fire roads, and highways for `(w, s, e, n)`."""
    w, s, e, n = (float(v) for v in bbox)
    if w >= e or s >= n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")

    if isinstance(as_of_date, datetime):
        check_date = as_of_date.date()
    elif isinstance(as_of_date, date):
        check_date = as_of_date
    else:
        check_date = datetime.now(timezone.utc).date()

    http = session or requests.Session()
    clip_box = box(w, s, e, n)
    geom_arg = f"{w},{s},{e},{n}"

    usfs_trails_raw = _query_arcgis_geojson(
        USFS_TRAILS_URL,
        geom_arg,
        "TRAIL_NAME,TRAIL_NO,TRAIL_CLASS,TRAIL_SURFACE,ALLOWED_TERRA_USE",
        session=http,
        timeout=timeout,
        label="usfs_trails",
    )
    # Always query USGS, NPS, and BLM trails alongside USFS (never drop non-USFS trails in USFS bboxes)
    usgs_trails_raw = _query_arcgis_geojson(
        USGS_TRAILS_URL,
        geom_arg,
        "*",
        session=http,
        timeout=timeout,
        label="usgs_trails",
    )
    nps_trails_raw = _query_arcgis_geojson(
        NPS_TRAILS_URL,
        geom_arg,
        "*",
        session=http,
        timeout=timeout,
        label="nps_trails",
    )
    blm_trails_raw = _query_arcgis_geojson(
        BLM_GTLF_TRAILS_URL,
        geom_arg,
        "*",
        session=http,
        timeout=timeout,
        label="blm_gtlf_trails",
    )
    blm_roads_raw = _query_arcgis_geojson(
        BLM_GTLF_ROADS_URL,
        geom_arg,
        "*",
        session=http,
        timeout=timeout,
        label="blm_gtlf_roads",
    )

    usfs_roads_raw = _query_arcgis_geojson(
        USFS_ROADS_URL,
        geom_arg,
        "ID,NAME,OPER_MAINT_LEVEL,SURFACE_TYPE,OPENFORUSETO",
        session=http,
        timeout=timeout,
        label="usfs_roads",
    )
    mvum_roads_raw: list[dict[str, Any]] = []
    mvum_trails_raw: list[dict[str, Any]] = []
    if include_mvum:
        if usfs_roads_raw:
            mvum_roads_raw = _query_arcgis_geojson(
                USFS_MVUM_ROADS_URL,
                geom_arg,
                "*",
                session=http,
                timeout=timeout,
                label="usfs_mvum_roads",
            )
        if usfs_trails_raw:
            mvum_trails_raw = _query_arcgis_geojson(
                USFS_MVUM_TRAILS_URL,
                geom_arg,
                "*",
                session=http,
                timeout=timeout,
                label="usfs_mvum_trails",
            )
    mvum_lookup = _build_mvum_lookup(mvum_roads_raw)
    mvum_trails_lookup = _build_mvum_lookup(mvum_trails_raw)
    usgs_4wd_raw = _query_arcgis_geojson(
        USGS_4WD_URL,
        geom_arg,
        "*",
        session=http,
        timeout=timeout,
        label="usgs_4wd",
    )
    usgs_highways_raw = _query_arcgis_geojson(
        USGS_HIGHWAYS_URL,
        geom_arg,
        "*",
        session=http,
        timeout=timeout,
        label="usgs_highways",
    )
    usgs_connectors_raw = _query_arcgis_geojson(
        USGS_CONNECTORS_URL,
        geom_arg,
        "*",
        session=http,
        timeout=timeout,
        label="usgs_connectors",
    )

    features: list[dict[str, Any]] = []
    trail_count = 0
    fire_road_count = 0
    highway_count = 0
    closed_road_count = 0
    out_of_season_count = 0
    sample_trails: set[str] = set()
    sample_fire_roads: set[str] = set()

    seen_trails: set[tuple[str, int, int]] = set()

    def _add_feature(raw_feat: dict[str, Any], props: dict[str, Any], *, dedup_trail: bool = False) -> bool:
        clipped = _clip_line_geometry(raw_feat.get("geometry"), clip_box, decimals=5)
        if clipped is None:
            return False
        if dedup_trail:
            dkey = _trail_dedup_key(str(props.get("name") or ""), clipped)
            if dkey is not None:
                if dkey in seen_trails:
                    return False
                seen_trails.add(dkey)
        features.append({"type": "Feature", "geometry": clipped, "properties": props})
        return True

    for feat in usfs_trails_raw:
        p = feat.get("properties") or {}
        name = _pick_str(p, "TRAIL_NAME", "name")
        ref = _pick_str(p, "TRAIL_NO")
        surface = _pick_str(p, "TRAIL_SURFACE")
        tclass = _pick_str(p, "TRAIL_CLASS")
        allowed_use = _pick_str(p, "ALLOWED_TERRA_USE")
        mv_match = (
            mvum_trails_lookup.get(_normalize_road_key(ref))
            or mvum_trails_lookup.get(_normalize_road_key(name))
            or {}
        )
        open_season = mv_match.get("open_season", "")
        vehicle_class = mv_match.get("vehicle_class", "")
        dispersed_camping = mv_match.get("dispersed_camping", "")
        parsed_oos = _parse_mvum_season(open_season, check_date)
        out_of_season = bool(parsed_oos) if parsed_oos is not None else False
        if _add_feature(
            feat,
            {
                "name": name or ref or "Forest Trail",
                "ref": ref,
                "kind": "trail",
                "surface": surface,
                "maint_level": f"Trail Class {tclass}" if tclass else "",
                "allowed_terra_use": allowed_use,
                "open_season": open_season,
                "vehicle_class": vehicle_class,
                "dispersed_camping": dispersed_camping,
                "out_of_season": out_of_season,
                "source": "USFS",
                "license_class": "public_domain",
            },
            dedup_trail=True,
        ):
            trail_count += 1
            if name:
                sample_trails.add(name)

    for feat in nps_trails_raw:
        p = feat.get("properties") or {}
        name = _pick_str(p, "TRLNAME", "TRAIL_NAME", "NAME", "name")
        if _add_feature(
            feat,
            {
                "name": name or "National Park Trail",
                "ref": _pick_str(p, "TRLNO", "UNITCODE", "OBJECTID"),
                "kind": "trail",
                "surface": _pick_str(p, "TRLSURFACE", "SURFACE"),
                "maint_level": _pick_str(p, "TRLCLASS"),
                "allowed_terra_use": _pick_str(p, "TRLUSE"),
                "source": "NPS",
                "license_class": "public_domain",
            },
            dedup_trail=True,
        ):
            trail_count += 1
            if name:
                sample_trails.add(name)

    for feat in blm_trails_raw:
        p = feat.get("properties") or {}
        name = _pick_str(p, "ROUTE_NAME", "LOCAL_NAME", "NAME", "name")
        if _add_feature(
            feat,
            {
                "name": name or "BLM Trail",
                "ref": _pick_str(p, "ROUTE_PRMRY_NM", "ROUTE_ID", "OBJECTID"),
                "kind": "trail",
                "surface": _pick_str(p, "OBSRVE_SRFCE_TYPE", "SURFACE"),
                "maint_level": _pick_str(p, "PLAN_OHV_ROUTE_DSGNTN"),
                "allowed_terra_use": _pick_str(p, "PLAN_MODE_TRNSPRT"),
                "source": "BLM",
                "license_class": "public_domain",
            },
            dedup_trail=True,
        ):
            trail_count += 1
            if name:
                sample_trails.add(name)

    for feat in usgs_trails_raw:
        p = feat.get("properties") or {}
        name = _pick_str(p, "name", "fullname", "trailname", "route_name")
        if _add_feature(
            feat,
            {
                "name": name or "Backcountry Trail",
                "ref": _pick_str(p, "trailnumber", "route_no", "id"),
                "kind": "trail",
                "surface": _pick_str(p, "surface", "trail_surface"),
                "maint_level": "",
                "source": "USGS",
                "license_class": "public_domain",
            },
            dedup_trail=True,
        ):
            trail_count += 1
            if name:
                sample_trails.add(name)

    for feat in usfs_roads_raw:
        p = feat.get("properties") or {}
        name = _pick_str(p, "NAME")
        ref_id = _pick_str(p, "ID")
        ref = f"FS {ref_id}" if ref_id and not ref_id.upper().startswith("FS") else ref_id
        surface = _pick_str(p, "SURFACE_TYPE")
        maint = _pick_str(p, "OPER_MAINT_LEVEL")
        open_for_use_to = _pick_str(p, "OPENFORUSETO")

        mvum_match = (
            mvum_lookup.get(_normalize_road_key(ref_id))
            or mvum_lookup.get(_normalize_road_key(ref))
            or mvum_lookup.get(_normalize_road_key(name))
            or {}
        )
        open_season = _pick_str(p, "OPEN_SEASON", "SEASONAL", "OPER_SEASON") or mvum_match.get("open_season", "")
        vehicle_class = (
            _pick_str(p, "VEHICLE_CLASS", "MVUM_SYMBOL_DESC")
            or mvum_match.get("vehicle_class", "")
            or open_for_use_to
        )
        if not open_for_use_to and mvum_match.get("open_for_use_to"):
            open_for_use_to = mvum_match["open_for_use_to"]

        dispersed_camping = _pick_str(p, "DISPERSED_CAMPING") or mvum_match.get("dispersed_camping", "")
        level1_closed = _is_level1_closed(maint)
        parsed_oos = _parse_mvum_season(open_season, check_date)
        out_of_season = bool(parsed_oos) if parsed_oos is not None else False

        if _add_feature(
            feat,
            {
                "name": name or ref or "Forest Road",
                "ref": ref,
                "kind": "fire_road",
                "surface": surface,
                "maint_level": maint,
                "open_for_use_to": open_for_use_to,
                "open_season": open_season,
                "vehicle_class": vehicle_class,
                "dispersed_camping": dispersed_camping,
                "level1_closed": level1_closed,
                "out_of_season": out_of_season,
                "source": "USFS",
                "license_class": "public_domain",
            },
        ):
            fire_road_count += 1
            if level1_closed:
                closed_road_count += 1
            if out_of_season:
                out_of_season_count += 1
            if name or ref:
                sample_fire_roads.add(f"{ref} {name}".strip() if ref and name else (name or ref))

    for feat in blm_roads_raw:
        p = feat.get("properties") or {}
        name = _pick_str(p, "ROUTE_NAME", "LOCAL_NAME", "NAME", "name")
        if _add_feature(
            feat,
            {
                "name": name or "BLM Primitive Road",
                "ref": _pick_str(p, "ROUTE_ID", "OBJECTID"),
                "kind": "fire_road",
                "surface": _pick_str(p, "OBSRVE_SRFCE_TYPE", "SURFACE") or "Unpaved / BLM",
                "maint_level": _pick_str(p, "PLAN_ASSET_CLASS", "PLAN_OHV_ROUTE_DSGNTN") or "Primitive",
                "open_for_use_to": "",
                "open_season": "",
                "vehicle_class": "High-Clearance / 4WD",
                "dispersed_camping": "",
                "level1_closed": False,
                "out_of_season": False,
                "source": "BLM",
                "license_class": "public_domain",
            },
        ):
            fire_road_count += 1
            if name:
                sample_fire_roads.add(name)

    for feat in usgs_4wd_raw:
        p = feat.get("properties") or {}
        name = _pick_str(p, "fullname", "full_street_name", "name", "rd_name", "interstate")
        if _add_feature(
            feat,
            {
                "name": name or "4WD / Unimproved Track",
                "ref": _pick_str(p, "local_id", "route_no"),
                "kind": "fire_road",
                "surface": "Unpaved / 4WD",
                "maint_level": "4WD / High Clearance",
                "open_for_use_to": "",
                "open_season": "",
                "vehicle_class": "High-Clearance / 4WD",
                "level1_closed": False,
                "out_of_season": False,
                "source": "USGS",
            },
        ):
            fire_road_count += 1
            if name:
                sample_fire_roads.add(name)

    for feat in (*usgs_highways_raw, *usgs_connectors_raw):
        p = feat.get("properties") or {}
        name = _pick_str(p, "fullname", "full_street_name", "name", "rd_name", "us_route", "state_route")
        ref = _pick_str(p, "us_route", "state_route", "county_route")
        if _add_feature(
            feat,
            {
                "name": name or ref or "Connecting Road",
                "ref": ref,
                "kind": "highway",
                "surface": "Paved / Connecting",
                "maint_level": "",
                "source": "USGS",
            },
        ):
            highway_count += 1

    named_count = len({f["properties"]["name"] for f in features if f["properties"].get("name")})
    fc: dict[str, Any] = {
        "type": "FeatureCollection",
        "metadata": {
            "source": "USFS EDW + MVUM + USGS National Map Transportation",
            "bbox": [w, s, e, n],
            "trail_count": trail_count,
            "fire_road_count": fire_road_count,
            "highway_count": highway_count,
            "closed_road_count": closed_road_count,
            "out_of_season_count": out_of_season_count,
            "mvum_joined_count": len(mvum_lookup),
            "named_count": named_count,
            "sample_trails": sorted(sample_trails)[:15],
            "sample_fire_roads": sorted(sample_fire_roads)[:15],
        },
        "features": features,
    }

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(fc, separators=(",", ":")), encoding="utf-8")

    return fc


def fetch_trails_bulk(
    bbox: tuple[float, float, float, float],
    bulk_dir: Path,
    *,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Read cached bulk federal trails/roads (Parquet, GeoJSON, GPKG, FGDB) via DuckDB without 20k REST truncation."""
    import duckdb
    from shapely import wkt as shapely_wkt

    w, s, e, n = (float(v) for v in bbox)
    clip_box = box(w, s, e, n)
    bdir = Path(bulk_dir)
    features: list[dict[str, Any]] = []
    seen_trails: set[tuple[str, int, int]] = set()
    trail_count = 0
    fire_road_count = 0
    highway_count = 0
    sample_trails: set[str] = set()
    sample_fire_roads: set[str] = set()

    def _emit_line(geom_dict: dict[str, Any] | None, props: dict[str, Any]) -> None:
        nonlocal trail_count, fire_road_count, highway_count
        clipped = _clip_line_geometry(geom_dict, clip_box, decimals=5)
        if clipped is None:
            return
        kind = str(props.get("kind") or "trail")
        if kind == "trail":
            dkey = _trail_dedup_key(str(props.get("name") or ""), clipped)
            if dkey is not None:
                if dkey in seen_trails:
                    return
                seen_trails.add(dkey)
            trail_count += 1
            if props.get("name"):
                sample_trails.add(str(props["name"]))
        elif kind == "fire_road":
            fire_road_count += 1
            if props.get("name"):
                sample_fire_roads.add(str(props["name"]))
        else:
            highway_count += 1
        features.append({"type": "Feature", "geometry": clipped, "properties": props})

    def _props_from_row(row: dict[str, Any], stem: str) -> dict[str, Any]:
        low_stem = stem.lower()
        is_road = any(k in low_stem for k in ("road", "mvum_road", "4wd"))
        src = "NPS" if "nps" in low_stem else ("BLM" if "blm" in low_stem else ("USGS" if "usgs" in low_stem or "tran" in low_stem else "USFS"))
        name = _pick_str(row, "TRAIL_NAME", "TRLNAME", "ROUTE_NAME", "NAME", "fullname", "name")
        ref = _pick_str(row, "TRAIL_NO", "TRLNO", "ROUTE_ID", "ID", "ref")
        return {
            "name": name or ref or ("Forest Road" if is_road else "Backcountry Trail"),
            "ref": ref,
            "kind": "fire_road" if is_road else "trail",
            "surface": _pick_str(row, "TRAIL_SURFACE", "SURFACE_TYPE", "TRLSURFACE", "surface"),
            "maint_level": _pick_str(row, "OPER_MAINT_LEVEL", "TRAIL_CLASS", "PLAN_OHV_ROUTE_DSGNTN"),
            "allowed_terra_use": _pick_str(row, "ALLOWED_TERRA_USE", "TRLUSE", "PLAN_MODE_TRNSPRT"),
            "source": src,
            "license_class": "public_domain",
        }

    con = duckdb.connect()
    try:
        # 1. Parquet files (fast DuckDB read)
        for pq in sorted(bdir.glob("*.parquet")):
            rel = con.execute("SELECT * FROM read_parquet(?)", [str(pq)])
            cols = [d[0] for d in rel.description]
            for tup in rel.fetchall():
                row = dict(zip(cols, tup))
                wkt_str = row.get("wkt") or row.get("WKT") or row.get("geometry_wkt")
                geom_dict = mapping(shapely_wkt.loads(str(wkt_str))) if wkt_str else None
                _emit_line(geom_dict, _props_from_row(row, pq.stem))

        # 2. Local GeoJSON files
        for gj in sorted(bdir.glob("*.geojson")):
            raw_fc = json.loads(gj.read_text(encoding="utf-8"))
            for feat in raw_fc.get("features") or []:
                _emit_line(feat.get("geometry"), _props_from_row(feat.get("properties") or {}, gj.stem))

        # 3. GPKG / GDB / .gdb.zip / .gpkg.zip files via DuckDB spatial ST_Read (auto-detects "Shape" vs "geom" column)
        spatial_files: list[tuple[Path, str]] = [
            *((p, p.stem) for p in sorted(bdir.glob("*.gpkg"))),
            *((p, p.stem) for p in sorted(bdir.glob("*.gdb"))),
        ]
        zip_files = [*sorted(bdir.glob("*.gdb.zip")), *sorted(bdir.glob("*.gpkg.zip"))]
        tmp_zip_ctx = tempfile.TemporaryDirectory() if zip_files else None
        try:
            if tmp_zip_ctx is not None:
                troot = Path(tmp_zip_ctx.name)
                for zidx, zp in enumerate(zip_files):
                    zdir = troot / f"z{zidx}"
                    zdir.mkdir(parents=True, exist_ok=True)
                    with zipfile.ZipFile(zp, "r") as zf:
                        safe_extract_zip(zf, zdir)
                    stem_hint = zp.name.replace(".gdb.zip", "").replace(".gpkg.zip", "")
                    for g in sorted(zdir.rglob("*.gdb")):
                        if g.is_dir():
                            spatial_files.append((g, stem_hint))
                    for g in sorted(zdir.rglob("*.gpkg")):
                        if g.is_file():
                            spatial_files.append((g, stem_hint))

            if spatial_files:
                try:
                    con.execute("LOAD spatial;")
                except Exception:
                    con.execute("INSTALL spatial; LOAD spatial;")
                for sf, stem_hint in spatial_files:
                    desc = con.execute("DESCRIBE SELECT * FROM ST_Read(?) LIMIT 0", [str(sf)]).fetchall()
                    geom_col: str | None = None
                    attr_cols: list[str] = []
                    for col_name, col_type, *_ in desc:
                        c_name = str(col_name)
                        c_type = str(col_type).upper()
                        if geom_col is None and ("GEOMETRY" in c_type or c_name.lower() in ("shape", "geom", "geometry", "wkb_geometry")):
                            geom_col = c_name
                        else:
                            attr_cols.append(c_name)
                    if not geom_col:
                        continue
                    q_geom = '"' + geom_col.replace('"', '""') + '"'
                    select_attrs = ", ".join('"' + c.replace('"', '""') + '"' for c in attr_cols)
                    select_clause = f"{select_attrs}, ST_AsGeoJSON({q_geom}) AS _geojson" if select_attrs else f"ST_AsGeoJSON({q_geom}) AS _geojson"
                    rel = con.execute(
                        f"""
                        SELECT {select_clause}
                        FROM ST_Read(?)
                        WHERE ST_Intersects({q_geom}, ST_MakeEnvelope(?, ?, ?, ?))
                        """,
                        [str(sf), w, s, e, n],
                    )
                    cols = [d[0] for d in rel.description]
                    for tup in rel.fetchall():
                        row = dict(zip(cols, tup))
                        gj_str = row.pop("_geojson", None)
                        geom_dict = json.loads(str(gj_str)) if gj_str else None
                        _emit_line(geom_dict, _props_from_row(row, stem_hint))
        finally:
            if tmp_zip_ctx is not None:
                tmp_zip_ctx.cleanup()
    finally:
        con.close()

    fc: dict[str, Any] = {
        "type": "FeatureCollection",
        "metadata": {
            "source": "Bulk Federal Trails (USFS + BLM + NPS + USGS)",
            "license_class": "public_domain",
            "bbox": [w, s, e, n],
            "trail_count": trail_count,
            "fire_road_count": fire_road_count,
            "highway_count": highway_count,
            "sample_trails": sorted(sample_trails)[:15],
            "sample_fire_roads": sorted(sample_fire_roads)[:15],
        },
        "features": features,
    }
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(fc, separators=(",", ":")), encoding="utf-8")
    return fc
