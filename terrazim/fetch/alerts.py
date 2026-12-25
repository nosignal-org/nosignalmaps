"""Pre-mission online alert feeds: NIFC wildfire perimeters, USFS closures, and Forest Orders."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any

from bs4 import BeautifulSoup
import requests

logger = logging.getLogger(__name__)

NIFC_WILDFIRE_URL = (
    "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
    "WFIGS_Interagency_Perimeters_Current/FeatureServer/0/query"
)
USFS_CLOSURES_URL = (
    "https://apps.fs.usda.gov/arcx/rest/services/EDW/"
    "EDW_ForestServiceRoadClosure_01/MapServer/0/query"
)
USFS_FOREST_ORDERS_BASE_URL = "https://www.fs.usda.gov"


def _pick(props: dict[str, Any], *keys: str) -> Any:
    lower_map = {str(k).lower(): v for k, v in props.items()}
    for k in keys:
        v = props.get(k)
        if v is None:
            v = lower_map.get(k.lower())
        if v is not None:
            if isinstance(v, str):
                s = v.strip()
                if s and s.lower() not in ("none", "null", "<null>"):
                    return s
            else:
                return v
    return None


def _normalize_wildfire(feat: dict[str, Any]) -> dict[str, Any]:
    props = feat.get("properties") or {}
    name = str(_pick(props, "poly_IncidentName", "attr_IncidentName", "IncidentName", "NAME") or "Unnamed Incident")
    acres = _pick(props, "poly_GISAcres", "attr_CalculatedAcres", "GISAcres", "acres")
    pct_contained = _pick(props, "attr_PercentContained", "PercentContained", "percent_contained")
    state = _pick(props, "attr_POOState", "POOState", "state")
    updated = _pick(props, "poly_DateCurrent", "attr_ModifiedOnDateTime", "DateCurrent")
    return {
        "name": name,
        "acres": float(acres) if isinstance(acres, (int, float)) else None,
        "percent_contained": float(pct_contained) if isinstance(pct_contained, (int, float)) else None,
        "state": str(state) if state else None,
        "updated_at": str(updated) if updated else None,
        "geometry": feat.get("geometry"),
        "source": "NIFC",
    }


def _normalize_closure(feat: dict[str, Any]) -> dict[str, Any]:
    props = feat.get("properties") or {}
    title = str(_pick(props, "ORDER_NO", "CLOSURE_NAME", "NAME", "TITLE", "REASON") or "Forest Closure")
    reason = str(_pick(props, "REASON", "DESCRIPTION", "CLOSURE_TYPE", "STATUS") or "")
    forest = str(_pick(props, "FORESTNAME", "FOREST", "ADMIN_UNIT") or "")
    effective = _pick(props, "EFFECTIVE_DATE", "START_DATE", "OPENFORUSETO")
    expires = _pick(props, "EXPIRATION_DATE", "END_DATE")
    return {
        "title": title,
        "reason": reason,
        "forest": forest,
        "effective_date": str(effective) if effective else None,
        "expiration_date": str(expires) if expires else None,
        "geometry": feat.get("geometry"),
        "source": "USFS",
    }


def _parse_forest_orders_html(html_text: str, page_url: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html_text, "lxml")
    orders: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for tag in soup.select("a[href]"):
        href = str(tag.get("href") or "").strip()
        text = " ".join(tag.get_text(" ", strip=True).split())
        if not text or len(text) < 4:
            continue
        low_href = href.lower()
        low_txt = text.lower()
        if any(tok in low_href or tok in low_txt for tok in ("order", "closure", "alert", "condition", "fire", "stage")):
            if text in seen_titles:
                continue
            seen_titles.add(text)
            abs_url = href if href.startswith(("http://", "https://")) else f"{USFS_FOREST_ORDERS_BASE_URL}/{href.lstrip('/')}"
            orders.append(
                {
                    "title": text[:200],
                    "url": abs_url,
                    "source": "fs.usda.gov",
                    "page_url": page_url,
                }
            )
            if len(orders) >= 25:
                break
    return orders


def _discover_forest_order_urls(bbox: tuple[float, float, float, float]) -> list[str]:
    """Return regional `fs.usda.gov` alerts/orders URLs relevant to *bbox*."""
    w, s, e, n = bbox
    cx = (w + e) * 0.5
    cy = (s + n) * 0.5
    urls: list[str] = []
    # California / Sierra / Yosemite region
    if -124.5 <= cx <= -114.0 and 32.5 <= cy <= 42.0:
        urls.append(f"{USFS_FOREST_ORDERS_BASE_URL}/alerts/sierra/alerts-notices")
        urls.append(f"{USFS_FOREST_ORDERS_BASE_URL}/alerts/stanislaus/alerts-notices")
    # Western North Carolina / Pisgah
    elif -84.5 <= cx <= -80.5 and 34.5 <= cy <= 36.8:
        urls.append(f"{USFS_FOREST_ORDERS_BASE_URL}/alerts/nfsnc/alerts-notices")
    # Utah / Dixie / Zion / Bryce
    elif -114.2 <= cx <= -109.0 and 36.8 <= cy <= 42.0:
        urls.append(f"{USFS_FOREST_ORDERS_BASE_URL}/alerts/dixie/alerts-notices")
    else:
        urls.append(f"{USFS_FOREST_ORDERS_BASE_URL}/visit/know-before-you-go/fire")
    return urls


def fetch_pre_mission_alerts(
    bbox: tuple[float, float, float, float],
    *,
    session: Any | None = None,
    timeout: int = 20,
    forest_order_urls: list[str] | None = None,
    nifc_url: str = NIFC_WILDFIRE_URL,
    closures_url: str = USFS_CLOSURES_URL,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch and normalize active NIFC wildfires, USFS closures, and `fs.usda.gov` Forest Orders."""
    w, s, e, n = (float(v) for v in bbox)
    if w >= e or s >= n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")

    http = session or requests.Session()
    geom_arg = f"{w},{s},{e},{n}"
    arc_params = {
        "geometry": geom_arg,
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "outSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "*",
        "f": "geojson",
        "resultRecordCount": 250,
    }

    wildfires: list[dict[str, Any]] = []
    closures: list[dict[str, Any]] = []
    forest_orders: list[dict[str, Any]] = []
    errors: list[str] = []

    # 1. NIFC active wildfire perimeters
    try:
        resp = http.get(nifc_url, params=arc_params, timeout=timeout)
        if getattr(resp, "status_code", 200) >= 400:
            resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            for feat in data.get("features") or []:
                if isinstance(feat, dict):
                    wildfires.append(_normalize_wildfire(feat))
    except Exception as exc:
        logger.warning("NIFC wildfire perimeter fetch failed: %s", exc)
        errors.append(f"nifc: {exc}")

    # 2. USFS ArcGIS emergency closure layers
    try:
        resp = http.get(closures_url, params=arc_params, timeout=timeout)
        if getattr(resp, "status_code", 200) >= 400:
            resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            for feat in data.get("features") or []:
                if isinstance(feat, dict):
                    closures.append(_normalize_closure(feat))
    except Exception as exc:
        logger.warning("USFS closure feed fetch failed: %s", exc)
        errors.append(f"usfs_closures: {exc}")

    # 3. fs.usda.gov Forest Orders / Current Conditions summaries
    target_urls = list(forest_order_urls) if forest_order_urls is not None else _discover_forest_order_urls((w, s, e, n))
    for page_url in target_urls:
        try:
            resp = http.get(page_url, timeout=timeout)
            if getattr(resp, "status_code", 200) >= 400:
                resp.raise_for_status()
            ctype = str(getattr(resp, "headers", {}).get("Content-Type", "") or "").lower()
            if "json" in ctype:
                jdata = resp.json()
                if isinstance(jdata, dict):
                    for item in jdata.get("orders") or jdata.get("items") or []:
                        if isinstance(item, dict) and item.get("title"):
                            forest_orders.append(
                                {
                                    "title": str(item["title"])[:200],
                                    "url": str(item.get("url") or page_url),
                                    "summary": str(item.get("summary") or ""),
                                    "source": "fs.usda.gov",
                                    "page_url": page_url,
                                }
                            )
            else:
                text = getattr(resp, "text", "")
                if not text and getattr(resp, "content", None):
                    text = resp.content.decode("utf-8", errors="replace")
                forest_orders.extend(_parse_forest_orders_html(text, page_url))
        except Exception as exc:
            logger.warning("fs.usda.gov orders fetch failed for %s: %s", page_url, exc)
            errors.append(f"forest_orders({page_url}): {exc}")

    payload: dict[str, Any] = {
        "schema": "terrazim.alerts.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "bbox": [round(w, 6), round(s, 6), round(e, 6), round(n, 6)],
        "wildfires": wildfires,
        "closures": closures,
        "forest_orders": forest_orders,
        "counts": {
            "wildfires": len(wildfires),
            "closures": len(closures),
            "forest_orders": len(forest_orders),
        },
        "errors": errors,
    }
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload
