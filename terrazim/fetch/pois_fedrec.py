"""Federal Recreation POI ETL: Recreation.gov RIDB CSV bulk + USFS/NPS/BLM/USFWS/USACE rec sites."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any
import zipfile

from terrazim.fetch.pois_common import in_bbox, normalize_poi_record, valid_wgs84

RIDB_CSV_BULK_URL = "https://ridb.recreation.gov/downloads/RIDBFullExport_V1_CSV.zip"
RIDB_JSON_BULK_URL = "https://ridb.recreation.gov/downloads/RIDBFullExport_V1_JSON.zip"


def _classify_rec_type(raw_type: str) -> tuple[str, str]:
    low = (raw_type or "").strip().lower()
    if "camp" in low:
        return "campground", low or "campground"
    if "trailhead" in low or "permit" in low or "entrance" in low:
        return "trailhead", low or "permit_entrance"
    if "boat" in low or "ramp" in low or "launch" in low or "marina" in low:
        return "marine", low or "boat_ramp"
    if "visitor" in low or "ranger" in low or "info" in low:
        return "visitor_center", low or "visitor_center"
    if "cabin" in low or "lookout" in low or "lodge" in low:
        return "shelter", low or "cabin"
    if "picnic" in low or "day use" in low:
        return "day_use", low or "day_use"
    return "recreation", low or "recreation_site"


def parse_ridb_csv_zip(
    zip_path: Path,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse Recreation.gov `RIDBFullExport_V1_CSV.zip` (Facilities + PermitEntrances + RecAreas)."""
    records: list[dict[str, Any]] = []
    seen: set[str] = set()

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = {Path(n).name.lower(): n for n in zf.namelist()}

        # 1. Facilities (campgrounds, cabins, visitor centers, boat ramps)
        fac_key = next((v for k, v in names.items() if k.startswith("facilities") and k.endswith(".csv")), None)
        if fac_key:
            with zf.open(fac_key) as raw_fh:
                reader = csv.DictReader(io.TextIOWrapper(raw_fh, encoding="utf-8", errors="replace"))
                for row in reader:
                    coords = valid_wgs84(row.get("FacilityLatitude"), row.get("FacilityLongitude"))
                    if coords is None or not in_bbox(coords[0], coords[1], bbox):
                        continue
                    fid = str(row.get("FacilityID") or "").strip()
                    name = str(row.get("FacilityName") or "").strip()
                    if not fid or not name:
                        continue
                    pid = f"ridb:fac-{fid}"
                    if pid in seen:
                        continue
                    seen.add(pid)
                    cat, sub = _classify_rec_type(str(row.get("FacilityTypeDescription") or ""))
                    records.append(
                        normalize_poi_record(
                            poi_id=pid,
                            name=name,
                            category=cat,
                            subcategory=sub,
                            lat=coords[0],
                            lon=coords[1],
                            source_dataset="ridb",
                            license_class="public_domain",
                            tags={
                                "ridb_type": row.get("FacilityTypeDescription"),
                                "reservable": row.get("Reservable"),
                                "phone": row.get("FacilityPhone"),
                            },
                        )
                    )

        # 2. Permit Entrances / Trailheads
        pe_key = next((v for k, v in names.items() if k.startswith("permitentrances") and k.endswith(".csv")), None)
        if pe_key:
            with zf.open(pe_key) as raw_fh:
                reader = csv.DictReader(io.TextIOWrapper(raw_fh, encoding="utf-8", errors="replace"))
                for row in reader:
                    coords = valid_wgs84(row.get("Latitude"), row.get("Longitude"))
                    if coords is None or not in_bbox(coords[0], coords[1], bbox):
                        continue
                    pe_id = str(row.get("PermitEntranceID") or "").strip()
                    name = str(row.get("Name") or "").strip()
                    if not pe_id or not name:
                        continue
                    pid = f"ridb:pe-{pe_id}"
                    if pid in seen:
                        continue
                    seen.add(pid)
                    records.append(
                        normalize_poi_record(
                            poi_id=pid,
                            name=name,
                            category="trailhead",
                            subcategory="permit_entrance",
                            lat=coords[0],
                            lon=coords[1],
                            source_dataset="ridb",
                            license_class="public_domain",
                            tags={"district": row.get("District"), "town": row.get("Town")},
                        )
                    )

        # 3. RecAreas (fallback broad hubs)
        ra_key = next((v for k, v in names.items() if k.startswith("recareas") and k.endswith(".csv")), None)
        if ra_key:
            with zf.open(ra_key) as raw_fh:
                reader = csv.DictReader(io.TextIOWrapper(raw_fh, encoding="utf-8", errors="replace"))
                for row in reader:
                    coords = valid_wgs84(row.get("RecAreaLatitude"), row.get("RecAreaLongitude"))
                    if coords is None or not in_bbox(coords[0], coords[1], bbox):
                        continue
                    rid = str(row.get("RecAreaID") or "").strip()
                    name = str(row.get("RecAreaName") or "").strip()
                    if not rid or not name:
                        continue
                    pid = f"ridb:ra-{rid}"
                    if pid in seen:
                        continue
                    seen.add(pid)
                    records.append(
                        normalize_poi_record(
                            poi_id=pid,
                            name=name,
                            category="park",
                            subcategory="rec_area",
                            lat=coords[0],
                            lon=coords[1],
                            source_dataset="ridb",
                            license_class="public_domain",
                        )
                    )

    return records


def parse_fedrec_geojson(
    fc: dict[str, Any],
    *,
    source_dataset: str = "usfs_rec",
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse USFS / NPS / BLM / USFWS / USACE recreation site GeoJSON into `nosignal.pois.v1`."""
    records: list[dict[str, Any]] = []
    for idx, feat in enumerate(fc.get("features") or []):
        geom = feat.get("geometry") or {}
        if geom.get("type") != "Point":
            continue
        coords_raw = geom.get("coordinates") or []
        if len(coords_raw) < 2:
            continue
        coords = valid_wgs84(coords_raw[1], coords_raw[0])
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue
        props = feat.get("properties") or {}
        name = str(
            props.get("RECAREA_NAME")
            or props.get("SITE_NAME")
            or props.get("POINAME")
            or props.get("NAME")
            or props.get("name")
            or ""
        ).strip()
        if not name:
            continue
        raw_type = str(
            props.get("SITE_TYPE")
            or props.get("POITYPE")
            or props.get("MARKERACTIVITY")
            or props.get("FACILITY_TYPE")
            or ""
        )
        cat, sub = _classify_rec_type(raw_type)
        fid = str(props.get("OBJECTID") or props.get("RECAREAID") or props.get("GLOBALID") or idx)
        records.append(
            normalize_poi_record(
                poi_id=f"{source_dataset}:{fid}",
                name=name,
                category=cat,
                subcategory=sub,
                lat=coords[0],
                lon=coords[1],
                source_dataset=source_dataset,
                license_class="public_domain",
                tags={"agency_type": raw_type, "unit": props.get("UNITCODE") or props.get("FORESTNAME")},
            )
        )
    return records
