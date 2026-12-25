"""Overture Maps Places ETL via DuckDB HTTPFS/Parquet with spatial bbox pushdown."""

from __future__ import annotations

import logging
import urllib.request
from typing import Any

from terrazim.fetch.pois_common import in_bbox, normalize_poi_record
from terrazim.xml_safety import safe_xml_fromstring

logger = logging.getLogger(__name__)

OVERTURE_S3_BUCKET = "overturemaps-us-west-2"
OVERTURE_S3_LIST_URL = f"https://{OVERTURE_S3_BUCKET}.s3.us-west-2.amazonaws.com/?list-type=2&prefix=release/&delimiter=/"
OVERTURE_DEFAULT_RELEASE = "2026-12-16.0"
MAX_OVERTURE_S3_XML_BYTES = 8 * 1024 * 1024

_OVERTURE_CATEGORY_MAP: dict[str, str] = {
    "gas_station": "fuel",
    "fuel": "fuel",
    "ev_charging_station": "fuel",
    "hospital": "emergency",
    "urgent_care_clinic": "emergency",
    "clinic": "emergency",
    "fire_station": "emergency",
    "police_station": "emergency",
    "pharmacy": "medical",
    "campground": "campground",
    "rv_park": "campground",
    "national_park": "park",
    "state_park": "park",
    "park": "park",
    "trailhead": "trailhead",
    "hiking_trail": "trailhead",
    "marina": "marine",
    "boat_ramp": "marine",
    "harbor": "marine",
    "grocery_store": "provisions",
    "supermarket": "provisions",
    "convenience_store": "provisions",
    "hardware_store": "outdoor_supply",
    "sporting_goods": "outdoor_supply",
    "outdoor_gear": "outdoor_supply",
    "auto_repair": "automotive",
    "tire_shop": "automotive",
    "airport": "aviation",
    "hotel": "lodging",
    "motel": "lodging",
    "cabin": "lodging",
    "post_office": "services",
}


def discover_latest_overture_release(*, timeout: int = 15) -> str:
    """Discover the newest Overture Maps S3 release prefix (e.g. `2026-12-16.0`)."""
    req = urllib.request.Request(
        OVERTURE_S3_LIST_URL,
        headers={"User-Agent": "NoSignalMaps-Forge/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_OVERTURE_S3_XML_BYTES + 1)
    if len(raw) > MAX_OVERTURE_S3_XML_BYTES:
        raise ValueError(f"Overture S3 XML response exceeded {MAX_OVERTURE_S3_XML_BYTES} bytes")
    root = safe_xml_fromstring(raw, max_bytes=MAX_OVERTURE_S3_XML_BYTES)
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    releases: list[str] = []
    for node in root.findall(".//s3:CommonPrefixes/s3:Prefix", ns):
        txt = (node.text or "").strip().strip("/")
        if txt.startswith("release/"):
            rel = txt.split("/", 1)[1]
            if rel:
                releases.append(rel)
    return sorted(releases)[-1] if releases else OVERTURE_DEFAULT_RELEASE


def overture_places_s3_glob(release: str | None = None) -> str:
    rel = release or OVERTURE_DEFAULT_RELEASE
    return f"s3://{OVERTURE_S3_BUCKET}/release/{rel}/theme=places/type=place/*.parquet"


def _infer_overture_license(sources_val: Any) -> str:
    if isinstance(sources_val, list):
        datasets = {str((s or {}).get("dataset") or "").lower() for s in sources_val if isinstance(s, dict)}
        if datasets and datasets == {"foursquare"}:
            return "apache_2_0"
    return "cdla_permissive_2_0"


def query_overture_places_parquet(
    *,
    bbox: tuple[float, float, float, float],
    parquet_glob: str | None = None,
    release: str | None = None,
    min_confidence: float = 0.5,
    categories: set[str] | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Query local or S3 Overture Maps Places GeoParquet via DuckDB with bbox row-group pushdown."""
    import duckdb

    w, s, e, n = (float(v) for v in bbox)
    target = parquet_glob or overture_places_s3_glob(release)
    is_remote = target.startswith(("s3://", "http://", "https://"))

    con = duckdb.connect()
    try:
        if is_remote:
            try:
                con.execute("LOAD httpfs;")
            except Exception:
                con.execute("INSTALL httpfs; LOAD httpfs;")
            con.execute("SET s3_region='us-west-2';")

        desc_rows = con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?, hive_partitioning=false) LIMIT 0",
            [target],
        ).fetchall()
        cols = {str(r[0]).lower(): str(r[1]) for r in desc_rows}

        if "taxonomy" in cols and "basic_category" in cols:
            cat_expr = 'COALESCE(taxonomy."primary", basic_category)'
        elif "taxonomy" in cols:
            cat_expr = 'taxonomy."primary"'
        elif "basic_category" in cols:
            cat_expr = "basic_category"
        elif "categories" in cols:
            cat_expr = 'categories."primary"'
        else:
            cat_expr = "'place'"

        sources_expr = "sources" if "sources" in cols else "NULL"
        conf_expr = "COALESCE(confidence, 1.0)" if "confidence" in cols else "1.0"

        if "bbox" in cols:
            lon_expr = "(bbox.xmin + bbox.xmax) * 0.5"
            lat_expr = "(bbox.ymin + bbox.ymax) * 0.5"
            where_spatial = "bbox.xmin <= ? AND bbox.xmax >= ? AND bbox.ymin <= ? AND bbox.ymax >= ?"
        elif "geometry" in cols:
            try:
                con.execute("LOAD spatial;")
            except Exception:
                con.execute("INSTALL spatial; LOAD spatial;")
            geom_type = cols["geometry"].upper()
            g_expr = "ST_GeomFromWKB(geometry)" if "BLOB" in geom_type else "geometry"
            lon_expr = f"ST_X(ST_Centroid({g_expr}))"
            lat_expr = f"ST_Y(ST_Centroid({g_expr}))"
            where_spatial = f"ST_X(ST_Centroid({g_expr})) BETWEEN ? AND ? AND ST_Y(ST_Centroid({g_expr})) BETWEEN ? AND ?"
        else:
            raise ValueError(f"Overture parquet missing both 'bbox' and 'geometry' columns: {sorted(cols)}")

        limit_clause = f"LIMIT {int(limit)}" if limit is not None and limit > 0 else ""
        sql = f"""
            SELECT
                id,
                names."primary" AS primary_name,
                {cat_expr} AS primary_cat,
                {conf_expr} AS conf_val,
                {lon_expr} AS lon,
                {lat_expr} AS lat,
                {sources_expr} AS sources_val
            FROM read_parquet(?, hive_partitioning=false)
            WHERE {where_spatial}
              AND {conf_expr} >= ?
            {limit_clause}
        """
        spatial_params = [e, w, n, s] if "bbox" in cols else [w, e, s, n]
        rows = con.execute(sql, [target, *spatial_params, float(min_confidence)]).fetchall()
    finally:
        con.close()

    records: list[dict[str, Any]] = []
    for oid, pname, pcat, conf, lon, lat, srcs in rows:
        if lat is None or lon is None or not pname:
            continue
        la, lo = float(lat), float(lon)
        if not in_bbox(la, lo, bbox):
            continue
        raw_cat = str(pcat or "place").strip().lower()
        norm_cat = _OVERTURE_CATEGORY_MAP.get(raw_cat, raw_cat)
        if categories and norm_cat not in categories and raw_cat not in categories:
            continue
        lic = _infer_overture_license(srcs)
        tags: dict[str, Any] = {"overture_category": raw_cat}
        if conf is not None:
            tags["confidence"] = round(float(conf), 3)
        records.append(
            normalize_poi_record(
                poi_id=f"ov:{oid}",
                name=str(pname),
                category=norm_cat,
                subcategory=raw_cat,
                lat=la,
                lon=lo,
                source_dataset="overture_places",
                license_class=lic,
                tags=tags,
            )
        )
    return records
