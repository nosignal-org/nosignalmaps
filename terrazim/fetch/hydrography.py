"""USGS National Hydrography Dataset (NHD) fetcher for rivers, creeks, and waterbodies."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import numpy as np
import requests
from shapely import force_2d, transform as shapely_transform_coords
from shapely.geometry import box, mapping, shape

logger = logging.getLogger(__name__)

NHD_FLOWLINE_URL = "https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/6/query"
NHD_AREA_URL = "https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/9/query"
NHD_WATERBODY_URL = "https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/12/query"

_MAX_PAGES = 20
_PAGE_SIZE = 2000


def _strip_z_and_round(geom: Any, decimals: int = 5) -> Any:
    """Drop optional Z coordinate and round lon/lat coordinates to fixed precision."""
    flat = force_2d(geom)
    return shapely_transform_coords(flat, lambda coords: np.round(coords, decimals))


def _clip_geojson_geometry(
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
    if not geom.is_valid:
        geom = geom.buffer(0)
        if geom.is_empty:
            return None
    clipped = geom.intersection(clip_box)
    if clipped.is_empty:
        return None
    flat = _strip_z_and_round(clipped, decimals=decimals)
    if flat.is_empty:
        return None
    return mapping(flat)


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _classify_flowline(props: dict[str, Any]) -> dict[str, Any]:
    name = str(props.get("gnis_name") or props.get("GNIS_Name") or "").strip()
    fcode = _coerce_int(props.get("fcode", props.get("FCode")), 0)
    if fcode == 55800 or ("river" in name.lower() and fcode != 46003):
        kind = "river"
    elif fcode == 46003:
        kind = "intermittent"
    else:
        kind = "stream"
    return {
        "name": name,
        "kind": kind,
        "fcode": fcode,
        "perennial": kind != "intermittent",
    }


def _classify_waterbody(props: dict[str, Any]) -> dict[str, Any]:
    name = str(props.get("gnis_name") or props.get("GNIS_Name") or "").strip()
    fcode = _coerce_int(props.get("fcode", props.get("FCode")), 0)
    return {
        "name": name,
        "kind": "waterbody",
        "fcode": fcode,
    }


def _query_nhd_layer_geojson(
    url: str,
    params_base: dict[str, Any],
    *,
    session: Any,
    timeout: int,
    layer_label: str,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    offset = 0

    for _ in range(_MAX_PAGES):
        params = dict(params_base)
        params["resultRecordCount"] = _PAGE_SIZE
        params["resultOffset"] = offset

        payload: dict[str, Any] | None = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                resp = session.get(url, params=params, timeout=timeout)
                if getattr(resp, "status_code", 200) >= 400:
                    resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and data.get("error"):
                    raise requests.RequestException(f"ArcGIS NHD error: {data.get('error')}")
                if not isinstance(data, dict):
                    raise requests.RequestException("Unexpected non-dict NHD response")
                payload = data
                break
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning("USGS NHD %s retry 1/1 after %s", layer_label, exc)
                    time.sleep(1.0)

        if payload is None:
            logger.warning("USGS NHD %s unavailable (%s); continuing without it", layer_label, last_exc)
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


def fetch_nhd_hydrography(
    bbox: tuple[float, float, float, float],
    *,
    output_path: Path | None = None,
    session: Any | None = None,
    include_intermittent_named: bool = True,
    timeout: int = 25,
) -> dict[str, Any]:
    """Fetch clipped USGS NHD rivers, creeks, and waterbodies for `(w, s, e, n)`."""
    w, s, e, n = (float(v) for v in bbox)
    if w >= e or s >= n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")

    http = session or requests.Session()
    clip_box = box(w, s, e, n)
    geom_arg = f"{w},{s},{e},{n}"

    where_flowline = (
        "fcode IN (46006, 55800, 33600) OR gnis_name IS NOT NULL"
        if include_intermittent_named
        else "fcode IN (46006, 55800, 33600)"
    )
    flowline_raw = _query_nhd_layer_geojson(
        NHD_FLOWLINE_URL,
        {
            "geometry": geom_arg,
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "outSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "where": where_flowline,
            "outFields": "gnis_name,fcode,ftype,lengthkm",
            "geometryPrecision": 5,
            "f": "geojson",
        },
        session=http,
        timeout=timeout,
        layer_label="flowline",
    )

    waterbody_raw = _query_nhd_layer_geojson(
        NHD_WATERBODY_URL,
        {
            "geometry": geom_arg,
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "outSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "gnis_name,fcode,areasqkm",
            "geometryPrecision": 5,
            "f": "geojson",
        },
        session=http,
        timeout=timeout,
        layer_label="waterbody",
    )

    area_raw = _query_nhd_layer_geojson(
        NHD_AREA_URL,
        {
            "geometry": geom_arg,
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "outSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "gnis_name,fcode,areasqkm",
            "geometryPrecision": 5,
            "f": "geojson",
        },
        session=http,
        timeout=timeout,
        layer_label="area",
    )

    features: list[dict[str, Any]] = []
    flowline_count = 0
    waterbody_count = 0
    named_waterways: set[str] = set()

    for feat in flowline_raw:
        clipped = _clip_geojson_geometry(feat.get("geometry"), clip_box, decimals=5)
        if clipped is None:
            continue
        gtype = clipped.get("type")
        if gtype not in ("LineString", "MultiLineString"):
            continue
        props = _classify_flowline(feat.get("properties") or {})
        if props["name"]:
            named_waterways.add(props["name"])
        features.append({"type": "Feature", "geometry": clipped, "properties": props})
        flowline_count += 1

    for feat in (*waterbody_raw, *area_raw):
        clipped = _clip_geojson_geometry(feat.get("geometry"), clip_box, decimals=5)
        if clipped is None:
            continue
        gtype = clipped.get("type")
        if gtype not in ("Polygon", "MultiPolygon"):
            continue
        props = _classify_waterbody(feat.get("properties") or {})
        if props["name"]:
            named_waterways.add(props["name"])
        features.append({"type": "Feature", "geometry": clipped, "properties": props})
        waterbody_count += 1

    fc: dict[str, Any] = {
        "type": "FeatureCollection",
        "metadata": {
            "source": "USGS NHD",
            "bbox": [w, s, e, n],
            "flowline_count": flowline_count,
            "waterbody_count": waterbody_count,
            "named_waterways": len(named_waterways),
            "sample_names": sorted(named_waterways)[:20],
        },
        "features": features,
    }

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(fc, separators=(",", ":")), encoding="utf-8")

    return fc
