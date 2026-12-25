"""Emergency, Aviation & Fuel POI ETL: USGS NSD (replaces dead HIFLD Open), FAA NASR, OurAirports & NREL AFDC."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import tempfile
from typing import Any
import urllib.request
import zipfile

from terrazim.fetch.pois_common import in_bbox, normalize_poi_record, valid_wgs84

FAA_NASR_APRA_URL = "https://external-api.faa.gov/apra/nfdc/nasr/chart?edition=current"
OURAIRPORTS_CSV_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
USGS_NSD_STATE_GPKG_TEMPLATE = (
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/Struct/GPKG/STRUCT_{state}_State_GPKG.zip"
)

_NSD_FCODE_MAP: dict[int, tuple[str, str]] = {
    74026: ("emergency", "hospital"),
    74001: ("emergency", "ambulance_ems"),
    74034: ("emergency", "fire_station"),
    74036: ("emergency", "police_station"),
    74038: ("emergency", "prison"),
    80012: ("emergency", "eoc"),
    73002: ("services", "school"),
}

_FT_TO_M = 0.3048


def discover_faa_nasr_current_url(*, timeout: int = 15) -> str:
    """Resolve current 28-day FAA NASR subscriber ZIP URL via APRA API."""
    req = urllib.request.Request(
        FAA_NASR_APRA_URL,
        headers={"Accept": "application/json", "User-Agent": "NoSignalMaps-Forge/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    editions = payload.get("edition") or []
    if editions and isinstance(editions[0], dict):
        prod = editions[0].get("product") or {}
        url = prod.get("url")
        if url:
            return str(url)
    raise RuntimeError("Could not resolve current FAA NASR ZIP URL from APRA API")


def parse_usgs_nsd_records(
    records_in: list[dict[str, Any]],
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse USGS National Structures Dataset (NSD) rows (hospitals, fire/EMS, police, EOCs)."""
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(records_in):
        coords = valid_wgs84(
            row.get("lat", row.get("LATITUDE", row.get("Y"))),
            row.get("lon", row.get("LONGITUDE", row.get("X"))),
        )
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue
        name = str(row.get("NAME") or row.get("name") or "").strip()
        if not name:
            continue
        raw_fc = row.get("FCODE", row.get("fcode"))
        try:
            fcode = int(raw_fc) if raw_fc is not None else 0
        except (TypeError, ValueError):
            fcode = 0
        cat, sub = _NSD_FCODE_MAP.get(
            fcode,
            (
                "emergency",
                str(row.get("fcode_desc") or row.get("FCODE_DESC") or row.get("FTYPE") or row.get("ftype") or "structure").lower(),
            ),
        )
        oid = str(
            row.get("PERMANENT_IDENTIFIER")
            or row.get("permanent_identifier")
            or row.get("GLOBALID")
            or row.get("globalid")
            or row.get("OBJECTID")
            or row.get("objectid")
            or row.get("id")
            or idx
        )
        out.append(
            normalize_poi_record(
                poi_id=f"nsd:{oid}",
                name=name,
                category=cat,
                subcategory=sub,
                lat=coords[0],
                lon=coords[1],
                source_dataset="usgs_nsd",
                license_class="public_domain",
                tags={
                    "fcode": fcode or None,
                    "fcode_desc": row.get("fcode_desc") or row.get("FCODE_DESC"),
                    "state": row.get("STATE") or row.get("state"),
                    "city": row.get("CITY") or row.get("city"),
                },
            )
        )
    return out


def parse_usgs_nsd_gpkg(
    path: Path,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    layer: str = "Struct_Point",
) -> list[dict[str, Any]]:
    """Read USGS NSD `STRUCT_<State>_State_GPKG.zip` or `.gpkg` (`layer='Struct_Point'`) via DuckDB spatial."""
    import duckdb

    src_path = Path(path)
    tmp_ctx = tempfile.TemporaryDirectory() if src_path.suffix.lower() == ".zip" else None
    try:
        if tmp_ctx is not None:
            with zipfile.ZipFile(src_path, "r") as zf:
                gpkg_member = next((n for n in zf.namelist() if n.lower().endswith(".gpkg")), None)
                if not gpkg_member:
                    return []
                gpkg_path = Path(tmp_ctx.name) / Path(gpkg_member).name
                with zf.open(gpkg_member) as rfh, gpkg_path.open("wb") as wfh:
                    wfh.write(rfh.read())
        else:
            gpkg_path = src_path

        con = duckdb.connect()
        try:
            try:
                con.execute("LOAD spatial;")
            except Exception:
                con.execute("INSTALL spatial; LOAD spatial;")

            desc = con.execute("DESCRIBE SELECT * FROM ST_Read(?, layer=?) LIMIT 0", [str(gpkg_path), layer]).fetchall()
            geom_col: str | None = None
            attr_cols: list[str] = []
            for col_name, col_type, *_ in desc:
                c_name = str(col_name)
                c_type = str(col_type).upper()
                if geom_col is None and ("GEOMETRY" in c_type or c_name.lower() in ("shape", "geom", "geometry")):
                    geom_col = c_name
                else:
                    attr_cols.append(c_name)
            if not geom_col:
                return []

            q_geom = '"' + geom_col.replace('"', '""') + '"'
            sel_attrs = ", ".join('"' + c.replace('"', '""') + '"' for c in attr_cols)
            sel = f"{sel_attrs}, ST_Y(ST_Centroid({q_geom})) AS lat, ST_X(ST_Centroid({q_geom})) AS lon" if sel_attrs else f"ST_Y(ST_Centroid({q_geom})) AS lat, ST_X(ST_Centroid({q_geom})) AS lon"
            params: list[Any] = [str(gpkg_path), layer]
            where_sql = ""
            if bbox is not None:
                w, s, e, n = (float(v) for v in bbox)
                where_sql = f" WHERE ST_Intersects({q_geom}, ST_MakeEnvelope(?, ?, ?, ?))"
                params.extend([w, s, e, n])

            rel = con.execute(f"SELECT {sel} FROM ST_Read(?, layer=?){where_sql}", params)
            cols = [d[0] for d in rel.description]
            raw_rows = [dict(zip(cols, tup)) for tup in rel.fetchall()]
        finally:
            con.close()
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    return parse_usgs_nsd_records(raw_rows, bbox=bbox)


def parse_faa_nasr_zip(
    zip_path: Path,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse FAA NASR 28-day bulk ZIP (supporting nested `CSV_Data/*_CSV.zip -> APT_BASE.csv` or top-level CSV)."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        top_apt = next((n for n in names if Path(n).name.upper() == "APT_BASE.CSV"), None)
        if top_apt:
            text = zf.read(top_apt).decode("utf-8-sig", errors="replace")
            return parse_faa_nasr_apt_csv(text, bbox=bbox)

        nested_csv_zip = next(
            (n for n in names if "csv_data/" in n.lower() and n.lower().endswith(".zip")),
            None,
        ) or next((n for n in names if n.lower().endswith("_csv.zip")), None)
        if nested_csv_zip:
            nested_bytes = zf.read(nested_csv_zip)
            with zipfile.ZipFile(io.BytesIO(nested_bytes), "r") as inner_zf:
                apt_member = next(
                    (m for m in inner_zf.namelist() if Path(m).name.upper() == "APT_BASE.CSV"),
                    None,
                )
                if apt_member:
                    text = inner_zf.read(apt_member).decode("utf-8-sig", errors="replace")
                    return parse_faa_nasr_apt_csv(text, bbox=bbox)
    return []


def parse_faa_nasr_apt_csv(
    csv_text: str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse FAA NASR `APT_BASE.csv` landing facilities (airports, helipads, seaplane bases)."""
    out: list[dict[str, Any]] = []
    site_map = {"A": "airport", "H": "helipad", "C": "seaplane_base", "U": "ultralight", "G": "gliderport"}
    for row in csv.DictReader(io.StringIO(csv_text)):
        coords = valid_wgs84(row.get("LAT_DECIMAL") or row.get("lat"), row.get("LONG_DECIMAL") or row.get("lon"))
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue
        aid = str(row.get("ARPT_ID") or row.get("LOCID") or "").strip().upper()
        name = str(row.get("ARPT_NAME") or aid).strip()
        if not aid:
            continue
        st_code = str(row.get("SITE_TYPE_CODE") or "A").strip().upper()
        sub = site_map.get(st_code, "airport")
        elev_ft = row.get("ELEV")
        elev_m = round(float(elev_ft) * _FT_TO_M, 2) if elev_ft not in (None, "") else None
        out.append(
            normalize_poi_record(
                poi_id=f"nasr:{aid}",
                name=name,
                category="aviation",
                subcategory=sub,
                lat=coords[0],
                lon=coords[1],
                elev_m=elev_m,
                source_dataset="faa_nasr",
                license_class="public_domain",
                tags={"icao": row.get("ICAO_ID"), "site_type": st_code, "state": row.get("STATE_CODE")},
            )
        )
    return out


def parse_ourairports_csv(
    csv_text: str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse OurAirports `airports.csv` (global public-domain backup for airports/heliports/seaplane bases)."""
    out: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(csv_text)):
        if str(row.get("type") or "").lower() == "closed":
            continue
        coords = valid_wgs84(row.get("latitude_deg"), row.get("longitude_deg"))
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue
        ident = str(row.get("ident") or "").strip().upper()
        name = str(row.get("name") or ident).strip()
        if not ident:
            continue
        atype = str(row.get("type") or "airport").strip().lower()
        sub = "helipad" if "heliport" in atype else ("seaplane_base" if "seaplane" in atype else atype)
        elev_ft = row.get("elevation_ft")
        elev_m = round(float(elev_ft) * _FT_TO_M, 2) if elev_ft not in (None, "") else None
        out.append(
            normalize_poi_record(
                poi_id=f"oa:{ident}",
                name=name,
                category="aviation",
                subcategory=sub,
                lat=coords[0],
                lon=coords[1],
                elev_m=elev_m,
                source_dataset="ourairports",
                license_class="public_domain",
                tags={"iso_country": row.get("iso_country"), "municipality": row.get("municipality")},
            )
        )
    return out


def parse_nrel_afdc_records(
    records_in: list[dict[str, Any]],
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    """Parse NREL Alternative Fuels Data Center (AFDC) EV/propane/CNG stations (US Gov Public Domain)."""
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(records_in):
        coords = valid_wgs84(row.get("latitude", row.get("Latitude")), row.get("longitude", row.get("Longitude")))
        if coords is None or not in_bbox(coords[0], coords[1], bbox):
            continue
        sid = str(row.get("id") or row.get("ID") or idx)
        name = str(row.get("station_name") or row.get("Station Name") or f"AFDC Station {sid}").strip()
        fuel = str(row.get("fuel_type_code") or row.get("Fuel Type Code") or "ELEC").strip().lower()
        sub = "ev_charger" if fuel == "elec" else f"alt_fuel_{fuel}"
        out.append(
            normalize_poi_record(
                poi_id=f"nrel:{sid}",
                name=name,
                category="fuel",
                subcategory=sub,
                lat=coords[0],
                lon=coords[1],
                source_dataset="nrel_afdc",
                license_class="public_domain",
                tags={"fuel_type": fuel.upper(), "network": row.get("ev_network"), "access": row.get("access_code")},
            )
        )
    return out
