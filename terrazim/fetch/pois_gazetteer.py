"""Gazetteer POI ETL: USGS GNIS Domestic Names + NRCan CGNDB + optional GeoNames."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any
import zipfile

from terrazim.fetch.pois_common import in_bbox, normalize_poi_record, valid_wgs84

USGS_GNIS_NATIONAL_TEXT_URL = (
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/"
    "DomesticNames/DomesticNames_National_Text.zip"
)

_GNIS_CLASS_MAP: dict[str, tuple[str, str]] = {
    "summit": ("peak", "summit"),
    "ridge": ("peak", "ridge"),
    "range": ("peak", "range"),
    "pillar": ("landmark", "pillar"),
    "arch": ("landmark", "arch"),
    "cliff": ("landmark", "cliff"),
    "crater": ("landmark", "crater"),
    "gap": ("pass", "gap"),
    "pass": ("pass", "pass"),
    "spring": ("water", "spring"),
    "falls": ("water", "waterfall"),
    "lake": ("water", "lake"),
    "reservoir": ("water", "reservoir"),
    "stream": ("water", "stream"),
    "rapids": ("water", "rapids"),
    "valley": ("landmark", "valley"),
    "basin": ("landmark", "basin"),
    "cave": ("landmark", "cave"),
    "glacier": ("landmark", "glacier"),
    "beach": ("landmark", "beach"),
    "island": ("landmark", "island"),
    "cape": ("landmark", "cape"),
    "bay": ("marine", "bay"),
    "harbor": ("marine", "harbor"),
    "park": ("park", "park"),
    "forest": ("park", "forest"),
    "populated place": ("place", "populated_place"),
    "locale": ("place", "locale"),
}


def parse_gnis_domestic_text(
    text: str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    allowed_classes: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Parse pipe-delimited USGS GNIS DomesticNames text into `nosignal.pois.v1`."""
    records: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter="|")
    for row in reader:
        lower = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k}
        fclass = lower.get("feature_class", "").lower()
        if allowed_classes is not None and fclass not in allowed_classes:
            continue
        coords = valid_wgs84(lower.get("prim_lat_dec"), lower.get("prim_long_dec"))
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue
        fid = lower.get("feature_id")
        name = lower.get("feature_name")
        if not fid or not name:
            continue
        cat, sub = _GNIS_CLASS_MAP.get(fclass, ("landmark", fclass or "feature"))
        elev = lower.get("elev_in_m") or None
        records.append(
            normalize_poi_record(
                poi_id=f"gnis:{fid}",
                name=name,
                category=cat,
                subcategory=sub,
                lat=coords[0],
                lon=coords[1],
                elev_m=float(elev) if elev else None,
                source_dataset="usgs_gnis",
                license_class="public_domain",
                tags={
                    "state": lower.get("state_name") or lower.get("state_alpha"),
                    "county": lower.get("county_name"),
                    "feature_class": fclass,
                },
            )
        )
    return records


def parse_gnis_national_zip(
    zip_path: Path,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    allowed_classes: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Stream-parse `DomesticNames_National_Text.zip` directly from disk."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        txt_member = next((n for n in zf.namelist() if n.lower().endswith(".txt")), None)
        if not txt_member:
            return []
        with zf.open(txt_member) as fh:
            text = fh.read().decode("utf-8-sig", errors="replace")
    return parse_gnis_domestic_text(text, bbox=bbox, allowed_classes=allowed_classes)


def parse_cgndb_csv(
    csv_text: str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse NRCan Canadian Geographical Names Database (CGNDB) CSV (OGL-Canada)."""
    records: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(csv_text)):
        lower = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k}
        coords = valid_wgs84(lower.get("latitude"), lower.get("longitude"))
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue
        cid = lower.get("cgndb key") or lower.get("cgndb_id") or lower.get("id")
        name = lower.get("geographical name") or lower.get("name")
        if not cid or not name:
            continue
        generic = (lower.get("generic term") or lower.get("generic") or "").lower()
        cat = "peak" if any(k in generic for k in ("mountain", "peak", "mount", "ridge")) else (
            "water" if any(k in generic for k in ("lake", "river", "creek", "spring", "falls")) else "landmark"
        )
        records.append(
            normalize_poi_record(
                poi_id=f"cgndb:{cid}",
                name=name,
                category=cat,
                subcategory=generic or "feature",
                lat=coords[0],
                lon=coords[1],
                source_dataset="nrcan_cgndb",
                license_class="ogl_canada",
                tags={"province": lower.get("province - territory") or lower.get("province")},
            )
        )
    return records
