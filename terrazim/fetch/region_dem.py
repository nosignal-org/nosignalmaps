"""Multi-region DEM discovery (Copernicus GLO-30 S3 + USGS TNM 10m/1m) and region POIs."""

from __future__ import annotations

import json
import logging
import math
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import requests
from pyproj import Transformer

from terrazim.fetch.dem import lonlat_to_mgrs
from terrazim.regions import RegionSpec

logger = logging.getLogger(__name__)

TNM_PRODUCTS_URL = "https://tnmaccess.nationalmap.gov/api/v1/products"
TNM_INDEX_1M_QUERY_URL = (
    "https://index.nationalmap.gov/arcgis/rest/services/3DEPElevationIndex/MapServer/18/query"
)
_PRD_TNM_S3_URL = "https://prd-tnm.s3.amazonaws.com"
_S3_NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
DATASET_USGS_10M = "National Elevation Dataset (NED) 1/3 arc-second"
DATASET_USGS_1M = "Digital Elevation Model (DEM) 1 meter"

_COP30_BASE_URL = "https://copernicus-dem-30m.s3.amazonaws.com"
_RE_10M_CELL = re.compile(r"([ns]\d{2}[ew]\d{3})", re.IGNORECASE)
_RE_1M_ZONE_CELL = re.compile(r"(?:^|[^a-z0-9])1m[_-](\d{1,2})[_-](x\d+y\d+)(?:[^a-z0-9]|$)", re.IGNORECASE)
_RE_1M_CELL = re.compile(r"(x\d+y\d+)", re.IGNORECASE)
_RE_1M_ZONE_FALLBACK = re.compile(r"(?:utm[_ -]*zone|zone)[_ -]*(\d{1,2})\b", re.IGNORECASE)
_RE_YYYYMMDD = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_]?([01]\d)[-_]?([0-3]\d)(?!\d)")
_RE_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def discover_copernicus_30m_urls(
    bbox: tuple[float, float, float, float],
) -> list[str]:
    """Return deterministic 1°×1° Copernicus GLO-30 COG URLs intersecting `bbox`.

    Copernicus tiles are named by their South-West corner, e.g.
    `Copernicus_DSM_COG_10_N35_00_W083_00_DEM` covers lat `[35, 36)` and lon `[-83, -82)`.
    """
    w, s, e, n = bbox
    if w > e or s > n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")

    lat_min = max(-90, min(89, math.floor(s)))
    lat_max_raw = lat_min if n <= s else max(lat_min, math.ceil(n) - 1)
    lat_max = max(-90, min(89, lat_max_raw))

    lon_min = math.floor(w)
    lon_max = lon_min if e <= w else max(lon_min, math.ceil(e) - 1)

    urls: list[str] = []
    seen: set[str] = set()
    for lat_sw in range(lat_min, lat_max + 1):
        ns = "N" if lat_sw >= 0 else "S"
        lat_str = f"{abs(lat_sw):02d}"
        for raw_lon in range(lon_min, lon_max + 1):
            # Wrap across antimeridian into [-180, 179]
            lon_sw = ((raw_lon + 180) % 360) - 180
            ew = "E" if lon_sw >= 0 else "W"
            lon_str = f"{abs(lon_sw):03d}"
            stem = f"Copernicus_DSM_COG_10_{ns}{lat_str}_00_{ew}{lon_str}_00_DEM"
            url = f"{_COP30_BASE_URL}/{stem}/{stem}.tif"
            if url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def discover_usgs_tnm_products(
    bbox: tuple[float, float, float, float],
    dataset: str,
    *,
    max_pages: int = 20,
    session: Any | None = None,
) -> list[dict[str, Any]]:
    """Query USGS TNM `/api/v1/products` with automatic `offset` pagination."""
    w, s, e, n = bbox
    if w >= e or s >= n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")

    http = session or requests
    page_size = 100
    offset = 0
    items: list[dict[str, Any]] = []

    for _ in range(max_pages):
        params = {
            "datasets": dataset,
            "bbox": f"{w},{s},{e},{n}",
            "prodFormats": "GeoTIFF",
            "max": page_size,
            "offset": offset,
        }
        payload: dict[str, Any] | None = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                resp = http.get(TNM_PRODUCTS_URL, params=params, timeout=15)
                if getattr(resp, "status_code", 200) in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(
                        f"{getattr(resp, 'status_code', 504)} transient error for {TNM_PRODUCTS_URL}",
                        response=resp,
                    )
                resp.raise_for_status()
                payload = resp.json()
                if isinstance(payload, dict) and payload.get("error") and not payload.get("items"):
                    raise requests.RequestException(f"TNM API error payload: {payload.get('error')}")
                break
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt == 1:
                    raise
                wait_s = 1.5 * (2**attempt)
                logger.warning(
                    "USGS TNM query retry %d/1 after %s (sleeping %.1fs)",
                    attempt + 1,
                    exc,
                    wait_s,
                )
                time.sleep(wait_s)
        assert payload is not None or last_exc is not None
        page_items = (payload or {}).get("items") or []
        if not page_items:
            break
        items.extend(page_items)

        total = payload.get("total")
        if isinstance(total, int) and len(items) >= total:
            break
        if len(page_items) < page_size:
            break
        offset += len(page_items)

    return items


def _extract_item_url(item: dict[str, Any]) -> str | None:
    url = item.get("downloadURL") or item.get("url")
    if not url and isinstance(item.get("urls"), dict):
        url = item["urls"].get("GeoTIFF") or next(iter(item["urls"].values()), None)
    if isinstance(url, str) and url.strip():
        return url.strip()
    return None


def _parse_date_score(text: str) -> int:
    if not text:
        return 0
    best = 0
    for m in _RE_YYYYMMDD.finditer(text):
        val = int(f"{m.group(1)}{m.group(2)}{m.group(3)}")
        if val > best:
            best = val
    if best:
        return best
    for m in _RE_YEAR.finditer(text):
        val = int(m.group(1)) * 10000
        if val > best:
            best = val
    return best


def _item_version_key(item: dict[str, Any]) -> tuple[int, int, int]:
    pub_raw = str(item.get("publicationDate") or "")
    pub_score = _parse_date_score(pub_raw)
    title_raw = str(item.get("title") or "")
    url_raw = _extract_item_url(item) or ""
    title_score = max(_parse_date_score(title_raw), _parse_date_score(url_raw))
    primary = pub_score if pub_score > 0 else title_score
    return (primary, pub_score, title_score)


def _grid_cell_key(item: dict[str, Any], kind: str, fallback_idx: int) -> str:
    url = _extract_item_url(item) or ""
    title = str(item.get("title") or "")
    source_id = str(item.get("sourceId") or "")
    search_blob = f"{url} {title} {source_id}"

    kind_norm = kind.strip().lower()
    if kind_norm in ("10m", "13", "1/3", "ned13"):
        m = _RE_10M_CELL.search(search_blob)
        if m:
            return m.group(1).lower()
    elif kind_norm in ("1m", "1", "lidar", "1meter", "1-meter"):
        m_zc = _RE_1M_ZONE_CELL.search(search_blob)
        if m_zc:
            return f"z{int(m_zc.group(1)):02d}_{m_zc.group(2).lower()}"
        m_cell = _RE_1M_CELL.search(search_blob)
        if m_cell:
            m_zone = _RE_1M_ZONE_FALLBACK.search(search_blob)
            if m_zone:
                return f"z{int(m_zone.group(1)):02d}_{m_cell.group(1).lower()}"
            return m_cell.group(1).lower()
    else:
        raise ValueError(f"Unsupported TNM item kind {kind!r}; expected '10m' or '1m'.")

    return url or source_id or title or f"item_{fallback_idx}"


def deduplicate_tnm_items(
    items: list[dict[str, Any]],
    kind: str,
) -> list[dict[str, Any]]:
    """Deduplicate TNM items by grid cell key, keeping only the newest revision."""
    winners: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}
    order: list[str] = []

    for idx, item in enumerate(items):
        key = _grid_cell_key(item, kind, idx)
        score = _item_version_key(item)
        if key not in winners:
            winners[key] = (score, item)
            order.append(key)
        else:
            prev_score, _ = winners[key]
            if score > prev_score:
                winners[key] = (score, item)

    return [winners[k][1] for k in order]


def build_region_pois_geojson(
    region_spec: RegionSpec,
    *,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Build a GeoJSON `FeatureCollection` for `region_spec.pois` with 5-digit MGRS."""
    features: list[dict[str, Any]] = []
    for poi in region_spec.pois:
        props: dict[str, Any] = {
            "name": poi.name,
            "category": poi.category,
            "mgrs": lonlat_to_mgrs(poi.lon, poi.lat, precision=5),
            "notes": poi.notes,
        }
        if poi.elev_m is not None:
            props["elev_m"] = poi.elev_m
        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [poi.lon, poi.lat],
                },
                "properties": props,
            }
        )

    fc: dict[str, Any] = {
        "type": "FeatureCollection",
        "name": f"{region_spec.slug}_backcountry_pois",
        "features": features,
    }
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(fc, indent=2), encoding="utf-8")
    return fc


def discover_usgs_10m_s3_urls(
    bbox: tuple[float, float, float, float],
    *,
    session: Any | None = None,
    verify_head: bool = True,
) -> list[str]:
    """Deterministic NW-corner USGS 3DEP 1/3 arc-sec (~10m) S3 URL resolver."""
    w, s, e, n = bbox
    if w >= e or s >= n:
        raise ValueError(f"Invalid bbox ordering: {bbox}")

    http = session or requests
    lat_min = math.ceil(s)
    lat_max = math.ceil(n)
    lon_min = math.floor(w)
    lon_max = math.floor(e)

    urls: list[str] = []
    seen: set[str] = set()
    for lat_nw in range(lat_min, lat_max + 1):
        ns = "n" if lat_nw >= 0 else "s"
        for lon_nw in range(lon_min, lon_max + 1):
            ew = "e" if lon_nw >= 0 else "w"
            cell = f"{ns}{abs(lat_nw):02d}{ew}{abs(lon_nw):03d}"
            url = f"{_PRD_TNM_S3_URL}/StagedProducts/Elevation/13/TIFF/current/{cell}/USGS_13_{cell}.tif"
            if url in seen:
                continue
            if verify_head:
                try:
                    head = http.head(url, timeout=15, allow_redirects=True)
                    if head.status_code != 200:
                        continue
                except requests.RequestException:
                    continue
            seen.add(url)
            urls.append(url)
    return urls


def _utm_zones_for_bbox(bbox: tuple[float, float, float, float]) -> list[int]:
    w, _, e, _ = bbox
    z0 = max(1, min(60, int((w + 180.0) // 6.0) + 1))
    z1 = max(1, min(60, int((e + 180.0) // 6.0) + 1))
    return list(range(z0, z1 + 1))


def _utm_10km_cell_keys(bbox: tuple[float, float, float, float], zone: int) -> set[str]:
    w, s, e, n = bbox
    epsg = 32600 + zone if n >= 0 else 32700 + zone
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    pts = [tr.transform(lon, lat) for lon in (w, e) for lat in (s, n)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0 = int(min(xs) // 10_000)
    x1 = int(max(xs) // 10_000)
    # USGS 1m tile `y` names the northern 10km edge (`ceil`), include +-1 margin for edge tiles
    y0 = int(min(ys) // 10_000)
    y1 = int(max(ys) // 10_000) + 1
    cells: set[str] = set()
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            cells.add(f"x{x:02d}y{y:03d}")
    return cells


def discover_usgs_1m_index_fallback(
    bbox: tuple[float, float, float, float],
    *,
    session: Any | None = None,
) -> list[str]:
    """Discover USGS 1m GeoTIFF S3 URLs via 3DEPElevationIndex ArcGIS REST + S3 XML list."""
    w, s, e, n = bbox
    http = session or requests
    params = {
        "geometry": f"{w},{s},{e},{n}",
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "project,pub_date,product_link",
        "returnGeometry": "false",
        "f": "json",
    }
    resp = http.get(TNM_INDEX_1M_QUERY_URL, params=params, timeout=30)
    resp.raise_for_status()
    feats = (resp.json() or {}).get("features") or []

    # Sort projects newest pub_date first
    projects: list[tuple[int, str]] = []
    seen_proj: set[str] = set()
    for feat in feats:
        attrs = feat.get("attributes") or {}
        proj = str(attrs.get("project") or "").strip()
        if not proj or proj in seen_proj:
            continue
        seen_proj.add(proj)
        pub_raw = str(attrs.get("pub_date") or "")
        m_mdy = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", pub_raw)
        score = (
            int(f"{m_mdy.group(3)}{int(m_mdy.group(1)):02d}{int(m_mdy.group(2)):02d}")
            if m_mdy
            else _parse_date_score(pub_raw)
        )
        projects.append((score, proj))
    projects.sort(key=lambda t: t[0], reverse=True)

    zones = _utm_zones_for_bbox(bbox)
    cells_by_zone = {z: _utm_10km_cell_keys(bbox, z) for z in zones}

    items: list[dict[str, Any]] = []
    for score, proj in projects:
        prefixes_seen: set[str] = set()
        for z in zones:
            x_prefixes = sorted({c.split("y")[0] for c in cells_by_zone[z]})
            for xp in x_prefixes:
                candidate_prefixes = [
                    f"StagedProducts/Elevation/1m/Projects/{proj}/TIFF/USGS_1M_{z:02d}_{xp}",
                    f"StagedProducts/Elevation/1m/Projects/{proj}/TIFF/USGS_one_meter_{xp}",
                ]
                for prefix in candidate_prefixes:
                    if prefix in prefixes_seen:
                        continue
                    prefixes_seen.add(prefix)
                    cont_token: str | None = None
                    while True:
                        s3_params: dict[str, Any] = {"list-type": 2, "prefix": prefix, "max-keys": 1000}
                        if cont_token:
                            s3_params["continuation-token"] = cont_token
                        s3_resp = http.get(_PRD_TNM_S3_URL, params=s3_params, timeout=30)
                        s3_resp.raise_for_status()
                        from terrazim.xml_safety import safe_xml_fromstring

                        root = safe_xml_fromstring(s3_resp.text)
                        for k_el in root.findall(".//s3:Contents/s3:Key", _S3_NS):
                            key = k_el.text or ""
                            if not key.lower().endswith(".tif"):
                                continue
                            m_cell = _RE_1M_CELL.search(key)
                            if m_cell and m_cell.group(1).lower() in cells_by_zone[z]:
                                items.append(
                                    {
                                        "title": f"{proj} z{z:02d} {m_cell.group(1)}",
                                        "publicationDate": str(score),
                                        "downloadURL": f"{_PRD_TNM_S3_URL}/{key}",
                                    }
                                )
                        trunc = root.find("s3:IsTruncated", _S3_NS)
                        tok = root.find("s3:NextContinuationToken", _S3_NS)
                        if trunc is not None and trunc.text == "true" and tok is not None and tok.text:
                            cont_token = tok.text
                        else:
                            break

    dedup = deduplicate_tnm_items(items, kind="1m")
    urls: list[str] = []
    for it in dedup:
        u = _extract_item_url(it)
        if u and u not in urls:
            urls.append(u)
    return urls


def discover_region_sources(
    bbox: tuple[float, float, float, float],
    cache_path: Path | None = None,
    session: Any | None = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Discover Copernicus 30m + deduplicated USGS 10m & 1m URLs, caching to `cache_path`."""
    if cache_path is not None and not force:
        cpath = Path(cache_path)
        if cpath.exists():
            try:
                cached = json.loads(cpath.read_text(encoding="utf-8"))
                if (
                    isinstance(cached, dict)
                    and "cop30_urls" in cached
                    and cached.get("usgs10m_urls")
                    and cached.get("usgs1m_urls")
                ):
                    return cached
            except Exception as exc:
                logger.warning("Ignoring corrupt source cache %s (%s)", cpath, exc)

    cop30_urls = discover_copernicus_30m_urls(bbox)

    usgs10m_urls: list[str] = []
    try:
        raw_10m = discover_usgs_tnm_products(bbox, DATASET_USGS_10M, session=session)
        dedup_10m = deduplicate_tnm_items(raw_10m, kind="10m")
        for item in dedup_10m:
            u = _extract_item_url(item)
            if u and u not in usgs10m_urls:
                usgs10m_urls.append(u)
    except Exception as exc:
        logger.warning("USGS TNM 10m query failed (%s); falling back to direct S3 10m resolver", exc)

    if not usgs10m_urls:
        usgs10m_urls = discover_usgs_10m_s3_urls(bbox, session=session)

    usgs1m_urls: list[str] = []
    try:
        raw_1m = discover_usgs_tnm_products(bbox, DATASET_USGS_1M, session=session)
        dedup_1m = deduplicate_tnm_items(raw_1m, kind="1m")
        for item in dedup_1m:
            u = _extract_item_url(item)
            if u and u not in usgs1m_urls:
                usgs1m_urls.append(u)
    except Exception as exc:
        logger.warning("USGS TNM 1m query failed (%s); falling back to 3DEPElevationIndex + S3", exc)

    if not usgs1m_urls:
        try:
            usgs1m_urls = discover_usgs_1m_index_fallback(bbox, session=session)
        except Exception as exc:
            logger.warning("USGS 1m index fallback also failed (%s)", exc)

    result: dict[str, Any] = {
        "bbox": [float(v) for v in bbox],
        "cop30_urls": cop30_urls,
        "usgs10m_urls": usgs10m_urls,
        "usgs1m_urls": usgs1m_urls,
        "counts": {
            "cop30": len(cop30_urls),
            "usgs10m": len(usgs10m_urls),
            "usgs1m": len(usgs1m_urls),
        },
    }

    if cache_path is not None:
        cpath = Path(cache_path)
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps(result, indent=2), encoding="utf-8")

    return result
