"""Open-data HamZIM feed parsers, license allowlist enforcement, and spatial cross-linkers.

Strictly enforces public-domain / CC0 / CC-BY / ODbL / explicitly open community
feeds. Proprietary or permission-gated sources (notably `repeaterbook` and
`radioid` bulk redistribution) are unconditionally rejected with `ValueError`.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import io
import math
import re
from typing import Any

from shapely.geometry import Point, shape

ALLOWED_HAM_SOURCES: frozenset[str] = frozenset(
    {
        "fcc_uls",
        "fcc_uls_daily",
        "ised_ca",
        "acma_rrl",
        "nz_rsm",
        "hifld",
        "hifld_archive",
        "usgs_nsd",
        "faa_nasr",
        "eia_grid",
        "faa_ddof",
        "fcc_bdc",
        "cisa_nifog",
        "noaa_fax",
        "ad1c_cty",
        "fcc_asr",
        "fcc_broadcast",
        "fcc_m3",
        "geomag_aurora",
        "nwr",
        "celestrak_tle",
        "satnogs",
        "boundaries",
        "nlcd",
        "worldcover",
        "osm",
        "hearham",
        "allstar",
        "brandmeister",
        "ncdxf",
        "sota",
        "pota",
        "wwff",
        "arlhs",
        "winlink",
        "meshtastic_mqtt",
        "aredn",
        "meshcore",
        "local_byo",
    }
)

REJECTED_PROPRIETARY_SOURCES: frozenset[str] = frozenset(
    {
        "repeaterbook",
        "repeaterbook_api",
        "repeaterbook_export",
        "repeaterbook_bulk",
        "radioid",
        "radioid_net",
        "radioid_bulk",
    }
)

# Non-OSI program / community ToS feeds: allowed for local BYO imports and
# explicit opt-in (`--allow-noncommercial-or-tos`), but gated off by default
# in automated bulk downloaders until explicit redistribution permission exists.
TOS_RESTRICTED_HAM_SOURCES: frozenset[str] = frozenset(
    {
        "pota",
        "sota",
        "hearham",
        "ad1c_cty",
    }
)

SHAREALIKE_HAM_SOURCES: frozenset[str] = frozenset({"satnogs", "osm"})

MESHTASTIC_ALLOWED_ROLES: frozenset[str] = frozenset(
    {"ROUTER", "ROUTER_LATE", "REPEATER", "CLIENT_BASE"}
)

NCDXF_BEACONS: tuple[dict[str, Any], ...] = (
    {"slot": 0, "callsign": "4U1UN", "location": "New York, NY", "lat": 40.75, "lon": -73.97},
    {"slot": 1, "callsign": "VE8AT", "location": "Inuvik, NT", "lat": 68.36, "lon": -133.72},
    {"slot": 2, "callsign": "W6WX", "location": "Mt. Umunhum, CA", "lat": 37.16, "lon": -121.90},
    {"slot": 3, "callsign": "KH6RS", "location": "Maui, HI", "lat": 20.72, "lon": -156.25},
    {"slot": 4, "callsign": "ZL6B", "location": "Masterton, NZ", "lat": -41.06, "lon": 175.60},
    {"slot": 5, "callsign": "VK6RBP", "location": "Perth, AU", "lat": -31.95, "lon": 115.86},
    {"slot": 6, "callsign": "JA2IGY", "location": "Mt. Asama, JP", "lat": 34.46, "lon": 136.79},
    {"slot": 7, "callsign": "RR9O", "location": "Novosibirsk, RU", "lat": 55.03, "lon": 82.92},
    {"slot": 8, "callsign": "VR2B", "location": "Hong Kong", "lat": 22.28, "lon": 114.16},
    {"slot": 9, "callsign": "4S7B", "location": "Colombo, LK", "lat": 6.93, "lon": 79.85},
    {"slot": 10, "callsign": "ZS6DN", "location": "Johannesburg, ZA", "lat": -26.20, "lon": 28.04},
    {"slot": 11, "callsign": "5Z4B", "location": "Kikuyu, KE", "lat": -1.25, "lon": 36.67},
    {"slot": 12, "callsign": "4X6TU", "location": "Tel Aviv, IL", "lat": 32.08, "lon": 34.78},
    {"slot": 13, "callsign": "OH2B", "location": "Espoo, FI", "lat": 60.21, "lon": 24.66},
    {"slot": 14, "callsign": "CS3B", "location": "Madeira, PT", "lat": 32.65, "lon": -16.91},
    {"slot": 15, "callsign": "LU4AA", "location": "Buenos Aires, AR", "lat": -34.61, "lon": -58.38},
    {"slot": 16, "callsign": "OA4B", "location": "Lima, PE", "lat": -12.05, "lon": -77.04},
    {"slot": 17, "callsign": "YV5B", "location": "Caracas, VE", "lat": 10.48, "lon": -66.90},
)

CISA_NIFOG_POCKET_CARD: dict[str, Any] = {
    "schema": "openmapzim.nifog-card.v1",
    "wilderness_protocol_mhz": [146.52, 446.0, 52.525, 223.5, 1294.5],
    "interoperability_channels": [
        {"name": "VCALL10", "freq_mhz": 155.7525, "ctcss": 156.7},
        {"name": "VTAC11", "freq_mhz": 151.1375, "ctcss": 156.7},
        {"name": "UCALL40", "freq_mhz": 453.2125, "ctcss": 156.7},
        {"name": "UTAC41", "freq_mhz": 453.4625, "ctcss": 156.7},
    ],
}


def validate_ham_source(
    source_id: str,
    *hints: str,
    allow_noncommercial_or_tos: bool = True,
) -> str:
    """Validate that a feed source is explicitly on the open-data allowlist.

    When `allow_noncommercial_or_tos=False`, non-OSI program/ToS feeds
    (`pota`, `sota`, `hearham`, `ad1c_cty`) are blocked unless the operator
    explicitly opts in (e.g., `--allow-noncommercial-or-tos` or local BYO).
    """
    norm = (source_id or "").strip().lower()
    combined = " ".join([norm, *(str(h).lower() for h in hints if h)])
    for bad in REJECTED_PROPRIETARY_SOURCES:
        if bad in combined:
            raise ValueError(
                f"Disallowed proprietary/permission-gated source '{source_id}' rejected "
                "(use client-side BYO CSV import instead)."
            )
    if norm not in ALLOWED_HAM_SOURCES:
        raise ValueError(
            f"Unknown or unapproved HamZIM data source '{source_id}'; "
            f"must be one of {sorted(ALLOWED_HAM_SOURCES)}"
        )
    if not allow_noncommercial_or_tos and norm in TOS_RESTRICTED_HAM_SOURCES:
        raise ValueError(
            f"HamZIM source '{source_id}' is governed by program/community ToS rather than an OSI/CC open license; "
            "pass --allow-noncommercial-or-tos (allow_noncommercial_or_tos=True) for personal/non-commercial use "
            "or load via client-side BYO CSV import."
        )
    return norm


def _valid_wgs84(lat: Any, lon: Any) -> tuple[float, float] | None:
    try:
        la = float(lat)
        lo = float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(la) and math.isfinite(lo)):
        return None
    if la < -90.0 or la > 90.0 or lo < -180.0 or lo > 180.0:
        return None
    return la, lo


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _float_opt(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _norm_station(
    *,
    station_id: str,
    kind: str,
    name: str,
    lat: float,
    lon: float,
    source: str,
    callsign: str | None = None,
    elev_m: float | None = None,
    freq_mhz: float | None = None,
    offset_mhz: float | None = None,
    tone_ctcss: float | None = None,
    mode: str | None = None,
    meta: dict[str, Any] | None = None,
    point_only: bool | None = None,
) -> dict[str, Any]:
    validate_ham_source(source)
    import json

    rec: dict[str, Any] = {
        "id": station_id,
        "kind": kind,
        "callsign": callsign,
        "name": name.strip() or station_id,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "elev_m": elev_m,
        "freq_mhz": freq_mhz,
        "offset_mhz": offset_mhz,
        "tone_ctcss": tone_ctcss,
        "mode": mode,
        "source": source,
        "meta_json": json.dumps(meta or {}, separators=(",", ":"), sort_keys=True),
        "updated_at": _now_iso(),
    }
    if point_only is not None:
        rec["point_only"] = bool(point_only)
    return rec


def parse_hearham_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        if row.get("source"):
            validate_ham_source(str(row["source"]))
        coords = _valid_wgs84(row.get("latitude", row.get("lat")), row.get("longitude", row.get("lon")))
        if coords is None:
            continue
        la, lo = coords
        rid = str(row.get("id") or f"{la:.4f},{lo:.4f}")
        freq_raw = _float_opt(row.get("frequency", row.get("freq_mhz")))
        freq_mhz = freq_raw / 1e6 if freq_raw and freq_raw > 100_000 else freq_raw
        off_raw = _float_opt(row.get("offset", row.get("offset_mhz")))
        off_mhz = off_raw / 1e6 if off_raw and abs(off_raw) > 10_000 else off_raw
        out.append(
            _norm_station(
                station_id=f"hh:{rid}",
                kind="repeater",
                callsign=(str(row.get("callsign") or "").strip().upper() or None),
                name=str(row.get("name") or row.get("callsign") or rid),
                lat=la,
                lon=lo,
                freq_mhz=freq_mhz,
                offset_mhz=off_mhz,
                tone_ctcss=_float_opt(row.get("encode", row.get("tone_ctcss"))),
                mode=str(row.get("mode") or "FM").upper(),
                source="hearham",
                meta={"city": row.get("city"), "state": row.get("state")},
            )
        )
    return out


def parse_osm_repeaters(geojson_fc: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for feat in geojson_fc.get("features") or []:
        geom = feat.get("geometry") or {}
        if geom.get("type") != "Point":
            continue
        coords_raw = geom.get("coordinates") or []
        if len(coords_raw) < 2:
            continue
        coords = _valid_wgs84(coords_raw[1], coords_raw[0])
        if coords is None:
            continue
        la, lo = coords
        props = feat.get("properties") or {}
        oid = str(props.get("osm_id") or feat.get("id") or f"{la:.4f},{lo:.4f}")
        call = str(props.get("callsign") or props.get("ref") or "").strip().upper() or None
        out.append(
            _norm_station(
                station_id=f"osm:{oid}",
                kind="repeater",
                callsign=call,
                name=str(props.get("name") or call or f"OSM Repeater {oid}"),
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(props.get("frequency") or props.get("freq_mhz")),
                mode=str(props.get("mode") or "FM").upper(),
                source="osm",
                meta={"license": "ODbL-1.0"},
            )
        )
    return out


def parse_allstar_nodes(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        nid = str(row.get("node") or row.get("id") or "")
        if not nid:
            continue
        call = str(row.get("callsign") or "").strip().upper() or None
        out.append(
            _norm_station(
                station_id=f"asl:{nid}",
                kind="allstar",
                callsign=call,
                name=str(row.get("location") or call or f"AllStar {nid}"),
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(row.get("freq_mhz")),
                tone_ctcss=_float_opt(row.get("tone_ctcss")),
                mode="ALLSTAR",
                source="allstar",
                meta={"node": nid},
            )
        )
    return out


def parse_brandmeister_repeaters(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lng", row.get("lon")))
        if coords is None:
            continue
        la, lo = coords
        rid = str(row.get("id") or "")
        if not rid:
            continue
        call = str(row.get("callsign") or "").strip().upper() or None
        out.append(
            _norm_station(
                station_id=f"bm:{rid}",
                kind="bm_dmr",
                callsign=call,
                name=str(row.get("city") or call or f"BM {rid}"),
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(row.get("tx")),
                mode="DMR",
                source="brandmeister",
                meta={"rx_mhz": _float_opt(row.get("rx")), "color_code": row.get("colorcode")},
            )
        )
    return out


def parse_winlink_gateways(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("Latitude", row.get("lat")), row.get("Longitude", row.get("lon")))
        if coords is None:
            continue
        la, lo = coords
        call = str(row.get("Callsign") or row.get("callsign") or "").strip().upper()
        if not call:
            continue
        freq_raw = _float_opt(row.get("Frequency", row.get("freq_mhz")))
        freq_mhz = freq_raw / 1e6 if freq_raw and freq_raw > 100_000 else freq_raw
        mode = str(row.get("Mode") or row.get("mode") or "VARA_FM").upper().replace(" ", "_")
        out.append(
            _norm_station(
                station_id=f"wl:{call}",
                kind="winlink_rms",
                callsign=call,
                name=f"Winlink {call}",
                lat=la,
                lon=lo,
                freq_mhz=freq_mhz,
                mode=mode,
                source="winlink",
                meta={"grid": row.get("GridSquare"), "baud": row.get("Baud")},
            )
        )
    return out


def _meshtastic_uncertainty_radius_m(precision_bits: int | None) -> float:
    if precision_bits is None or precision_bits <= 0 or precision_bits >= 32:
        return 0.0
    # Meshtastic precision bits truncate integer lat/lon scaled by 1e7 -> LSB = 2^(32 - precision_bits) * 1e-7 deg
    deg_step = (1 << max(0, 32 - precision_bits)) * 1e-7
    return round(deg_step * 111_132.92 * 0.5, 1)


def parse_meshtastic_mqtt_nodes(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter Meshtastic MQTT telemetry strictly to fixed opt-in infrastructure nodes."""
    out: list[dict[str, Any]] = []
    for row in records:
        role = str(row.get("role") or "").strip().upper()
        if role not in MESHTASTIC_ALLOWED_ROLES:
            continue
        if row.get("ok_to_mqtt") is not True:
            continue
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        nid = str(row.get("id") or row.get("node_id") or "")
        if not nid:
            continue
        p_bits = row.get("precision_bits")
        p_int = int(p_bits) if isinstance(p_bits, (int, float)) else None
        unc_m = _meshtastic_uncertainty_radius_m(p_int)
        out.append(
            _norm_station(
                station_id=f"mt:{nid}",
                kind="meshtastic_router",
                callsign=str(row.get("short_name") or nid).upper(),
                name=str(row.get("long_name") or row.get("short_name") or nid),
                lat=la,
                lon=lo,
                elev_m=_float_opt(row.get("alt_m")),
                freq_mhz=_float_opt(row.get("freq_mhz")) or 906.875,
                mode="LORA_915",
                source="meshtastic_mqtt",
                meta={
                    "role": role,
                    "ok_to_mqtt": True,
                    "precision_bits": p_int,
                    "uncertainty_radius_m": unc_m,
                },
            )
        )
    return out


def parse_aredn_nodes(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        name = str(row.get("node") or row.get("name") or "").strip()
        if not name:
            continue
        band = str(row.get("band") or "5G").upper()
        freq = 2412.0 if "2" in band else 3400.0 if "3" in band else 5800.0
        mode = f"AREDN_{band}"
        out.append(
            _norm_station(
                station_id=f"ar:{name}",
                kind="aredn_node",
                callsign=name.split("-")[0].upper(),
                name=name,
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(row.get("freq_mhz")) or freq,
                mode=mode,
                source="aredn",
                meta={"links": row.get("links") or [], "model": row.get("model")},
            )
        )
    return out


def parse_meshcore_repeaters(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        role = str(row.get("role") or "REPEATER").strip().upper()
        if role not in ("REPEATER", "ROOM_SERVER"):
            continue
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        rid = str(row.get("id") or row.get("name") or "")
        out.append(
            _norm_station(
                station_id=f"mc:{rid}",
                kind="meshcore_repeater",
                callsign=str(row.get("name") or rid).upper()[:12],
                name=str(row.get("name") or rid),
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(row.get("freq_mhz")) or 910.525,
                mode="LORA_915",
                source="meshcore",
                meta={"role": role},
            )
        )
    return out


def parse_celestrak_tle_text(
    tle_text: str,
    satnogs_transponders: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lines = [ln.rstrip("\r\n") for ln in tle_text.splitlines() if ln.strip()]
    sats: list[dict[str, Any]] = []
    i = 0
    while i + 2 < len(lines):
        if lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            name = lines[i].strip()
            l1 = lines[i + 1]
            l2 = lines[i + 2]
            norad = int(l1[2:7].strip())
            sats.append(
                {
                    "norad_id": norad,
                    "name": name,
                    "tle_line1": l1,
                    "tle_line2": l2,
                    "epoch_iso": _now_iso(),
                    "status": "active",
                }
            )
            i += 3
        else:
            i += 1
    transponders: list[dict[str, Any]] = []
    for idx, t in enumerate(satnogs_transponders or []):
        nid = t.get("norad_cat_id") or t.get("norad_id")
        if nid is None:
            continue
        down_hz = _float_opt(t.get("downlink_low"))
        up_hz = _float_opt(t.get("uplink_low"))
        transponders.append(
            {
                "id": str(t.get("uuid") or f"satnogs:{nid}:{idx}"),
                "norad_id": int(nid),
                "description": str(t.get("description") or ""),
                "uplink_mhz": round(up_hz / 1e6, 4) if up_hz and up_hz > 1e5 else up_hz,
                "downlink_mhz": round(down_hz / 1e6, 4) if down_hz and down_hz > 1e5 else down_hz,
                "mode": str(t.get("mode") or "FM").upper(),
                "ctcss_hz": _float_opt(t.get("ctcss")),
                "invert": 1 if t.get("invert") else 0,
                "source": "satnogs",
            }
        )
    return sats, transponders


def parse_sota_summits_csv(csv_text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        coords = _valid_wgs84(row.get("Latitude", row.get("lat")), row.get("Longitude", row.get("lon")))
        if coords is None:
            continue
        la, lo = coords
        code = str(row.get("SummitCode") or "").strip()
        if not code:
            continue
        out.append(
            _norm_station(
                station_id=f"sota:{code}",
                kind="sota",
                callsign=code,
                name=str(row.get("SummitName") or code),
                lat=la,
                lon=lo,
                elev_m=_float_opt(row.get("AltM")),
                source="sota",
                meta={"points": row.get("Points"), "association": row.get("AssociationName")},
            )
        )
    return out


def parse_pota_parks_csv(
    csv_text: str,
    public_lands_fc: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Parse POTA `all_parks_ext.csv` and cross-link polygons against BLM SMA / PAD-US."""
    polys: list[tuple[str, Any]] = []
    if public_lands_fc:
        for feat in public_lands_fc.get("features") or []:
            geom_raw = feat.get("geometry")
            if not geom_raw:
                continue
            try:
                g = shape(geom_raw)
                props = feat.get("properties") or {}
                pid = str(props.get("parcel_id") or props.get("unit_name") or feat.get("id") or "public_land")
                polys.append((pid, g))
            except Exception:
                continue

    out: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        coords = _valid_wgs84(row.get("latitude", row.get("lat")), row.get("longitude", row.get("lon")))
        if coords is None:
            continue
        la, lo = coords
        ref = str(row.get("reference") or "").strip()
        if not ref:
            continue
        pt = Point(lo, la)
        matched_id: str | None = None
        for pid, geom in polys:
            if geom.contains(pt):
                matched_id = pid
                break
        point_only = matched_id is None
        out.append(
            _norm_station(
                station_id=f"pota:{ref}",
                kind="pota",
                callsign=ref,
                name=str(row.get("name") or ref),
                lat=la,
                lon=lo,
                source="pota",
                point_only=point_only,
                meta={
                    "boundary_id": matched_id,
                    "point_only": point_only,
                    "badge": "Point-Only (Verify Locally)" if point_only else "Verified Public-Land Polygon",
                },
            )
        )
    return out


def parse_wwff_csv(csv_text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(csv_text)):
        coords = _valid_wgs84(row.get("latitude", row.get("lat")), row.get("longitude", row.get("lon")))
        if coords is None:
            continue
        la, lo = coords
        ref = str(row.get("reference") or "").strip()
        if not ref:
            continue
        out.append(
            _norm_station(
                station_id=f"wwff:{ref}",
                kind="wwff",
                callsign=ref,
                name=str(row.get("name") or ref),
                lat=la,
                lon=lo,
                source="wwff",
            )
        )
    return out


def parse_arlhs_lighthouses(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        code = str(row.get("arlhs") or row.get("id") or "").strip()
        if not code:
            continue
        out.append(
            _norm_station(
                station_id=f"arlhs:{code}",
                kind="arlhs_lighthouse",
                callsign=code,
                name=str(row.get("name") or code),
                lat=la,
                lon=lo,
                source="arlhs",
                meta={"iota": row.get("iota")},
            )
        )
    return out


def parse_hifld_facilities(
    records: list[dict[str, Any]],
    facility_kind: str = "emcomm_eoc",
    *,
    archive_snapshot: bool = False,
) -> list[dict[str, Any]]:
    """Parse legacy HIFLD EmComm facilities.

    Note: DHS decommissioned the public HIFLD Open portal in Aug/Sep 2025. Pass
    `archive_snapshot=True` when ingesting frozen community mirrors (Source Coop /
    Data Rescue Project) so records are explicitly badged `stale_snapshot=True`.
    For active hospitals/fire/police/helipads/grid, use `parse_usgs_nsd_emcomm`,
    `parse_faa_nasr_facilities`, and `parse_eia_grid_facilities`.
    """
    src = "hifld_archive" if archive_snapshot else "hifld"
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(records):
        coords = _valid_wgs84(row.get("lat", row.get("Y")), row.get("lon", row.get("X")))
        if coords is None:
            continue
        la, lo = coords
        fid = str(row.get("id") or row.get("OBJECTID") or idx)
        meta: dict[str, Any] = {"voltage_kv": row.get("VOLTAGE")} if facility_kind == "power_substation" else {}
        if archive_snapshot:
            meta["stale_snapshot"] = True
            meta["snapshot_year"] = 2025
        out.append(
            _norm_station(
                station_id=f"{facility_kind}:{fid}",
                kind=facility_kind,
                name=str(row.get("name") or row.get("NAME") or fid),
                lat=la,
                lon=lo,
                source=src,
                meta=meta,
            )
        )
    return out


def parse_usgs_nsd_emcomm(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse USGS National Structures Dataset (NSD) hospitals, fire/EMS, police, and EOCs."""
    fcode_kind = {
        74026: "emcomm_hospital",
        74001: "emcomm_ems",
        74034: "emcomm_fire",
        74036: "emcomm_police",
        80012: "emcomm_eoc",
    }
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(records):
        coords = _valid_wgs84(
            row.get("lat", row.get("LATITUDE", row.get("Y"))),
            row.get("lon", row.get("LONGITUDE", row.get("X"))),
        )
        if coords is None:
            continue
        la, lo = coords
        raw_fc = row.get("FCODE", row.get("fcode"))
        try:
            fcode = int(raw_fc) if raw_fc is not None else 0
        except (TypeError, ValueError):
            fcode = 0
        kind = fcode_kind.get(fcode, "emcomm_facility")
        fid = str(row.get("PERMANENT_IDENTIFIER") or row.get("OBJECTID") or row.get("id") or idx)
        out.append(
            _norm_station(
                station_id=f"nsd:{fid}",
                kind=kind,
                name=str(row.get("NAME") or row.get("name") or f"NSD {fid}"),
                lat=la,
                lon=lo,
                source="usgs_nsd",
                meta={"fcode": fcode or None, "state": row.get("STATE")},
            )
        )
    return out


def parse_faa_nasr_facilities(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse FAA NASR `APT` landing facilities (airports, helipads, seaplane bases) for SAR/EmComm."""
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(records):
        coords = _valid_wgs84(
            row.get("LAT_DECIMAL", row.get("lat")),
            row.get("LONG_DECIMAL", row.get("lon")),
        )
        if coords is None:
            continue
        la, lo = coords
        aid = str(row.get("ARPT_ID") or row.get("LOCID") or idx).strip().upper()
        st = str(row.get("SITE_TYPE_CODE") or "A").strip().upper()
        out.append(
            _norm_station(
                station_id=f"nasr:{aid}",
                kind="emcomm_helipad_airport",
                callsign=aid,
                name=str(row.get("ARPT_NAME") or aid),
                lat=la,
                lon=lo,
                source="faa_nasr",
                meta={"site_type": st},
            )
        )
    return out


def parse_eia_grid_facilities(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse EIA / open grid HV power substations & lines (RFI avoidance, replacing dead HIFLD Open)."""
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(records):
        coords = _valid_wgs84(row.get("lat", row.get("Y")), row.get("lon", row.get("X")))
        if coords is None:
            continue
        la, lo = coords
        fid = str(row.get("id") or row.get("OBJECTID") or idx)
        out.append(
            _norm_station(
                station_id=f"eia:{fid}",
                kind="power_substation",
                name=str(row.get("name") or row.get("NAME") or f"Substation {fid}"),
                lat=la,
                lon=lo,
                source="eia_grid",
                meta={"voltage_kv": _float_opt(row.get("voltage_kv", row.get("VOLTAGE")))},
            )
        )
    return out


def parse_faa_ddof_csv(csv_text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(csv.DictReader(io.StringIO(csv_text))):
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        agl_ft = _float_opt(row.get("agl_ft")) or 0.0
        if agl_ft < 200.0:
            continue
        oid = str(row.get("oas") or idx)
        out.append(
            _norm_station(
                station_id=f"dof:{oid}",
                kind="faa_obstacle",
                name=str(row.get("obstacle_type") or f"Obstacle {oid}"),
                lat=la,
                lon=lo,
                elev_m=_float_opt(row.get("amsl_m")),
                source="faa_ddof",
                meta={"agl_ft": agl_ft},
            )
        )
    return out


def parse_fcc_asr_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        reg = str(row.get("registration") or row.get("id") or "")
        if not reg:
            continue
        out.append(
            _norm_station(
                station_id=f"asr:{reg}",
                kind="asr_tower",
                callsign=reg,
                name=str(row.get("entity") or f"ASR {reg}"),
                lat=la,
                lon=lo,
                elev_m=_float_opt(row.get("elev_m")),
                source="fcc_asr",
                meta={"height_agl_m": _float_opt(row.get("height_agl_m"))},
            )
        )
    return out


def parse_fcc_broadcast_rfi(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        call = str(row.get("callsign") or "").strip().upper()
        if not call:
            continue
        out.append(
            _norm_station(
                station_id=f"rfi:{call}",
                kind="broadcast_rfi",
                callsign=call,
                name=f"Broadcast RFI {call}",
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(row.get("freq_mhz")),
                mode=str(row.get("service") or "FM").upper(),
                source="fcc_broadcast",
                meta={"erp_kw": _float_opt(row.get("erp_kw"))},
            )
        )
    return out


def parse_noaa_nwr_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        call = str(row.get("callsign") or "").strip().upper()
        if not call:
            continue
        out.append(
            _norm_station(
                station_id=f"nwr:{call}",
                kind="nwr",
                callsign=call,
                name=str(row.get("site") or call),
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(row.get("freq_mhz")) or 162.55,
                mode="NFM",
                source="nwr",
                meta={"same_codes": row.get("same_codes") or []},
            )
        )
    return out


def parse_radiofax_navtex(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in records:
        coords = _valid_wgs84(row.get("lat"), row.get("lon"))
        if coords is None:
            continue
        la, lo = coords
        call = str(row.get("callsign") or "").strip().upper()
        if not call:
            continue
        out.append(
            _norm_station(
                station_id=f"fax:{call}",
                kind="radiofax_navtex",
                callsign=call,
                name=str(row.get("station") or call),
                lat=la,
                lon=lo,
                freq_mhz=_float_opt(row.get("freq_mhz")),
                mode=str(row.get("mode") or "RADIOFAX").upper(),
                source="noaa_fax",
                meta={"utc_schedule": row.get("utc_schedule") or []},
            )
        )
    return out


def parse_fcc_uls_lines(
    hd_lines: list[str],
    en_lines: list[str],
    am_lines: list[str],
    *,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    """Parse pipe-delimited FCC ULS `HD.dat`, `EN.dat`, and `AM.dat` lines."""
    hd_map: dict[str, dict[str, str]] = {}
    for ln in hd_lines:
        parts = ln.rstrip("\r\n").split("|")
        if len(parts) < 6 or parts[0] != "HD":
            continue
        usi = parts[1].strip()
        call = parts[4].strip().upper()
        status = parts[5].strip().upper() or "A"
        if active_only and status != "A":
            continue
        if call:
            hd_map[usi] = {"callsign": call, "status": status}

    am_map: dict[str, str] = {}
    for ln in am_lines:
        parts = ln.rstrip("\r\n").split("|")
        if len(parts) >= 6 and parts[0] == "AM":
            am_map[parts[1].strip()] = parts[5].strip().upper()

    out: list[dict[str, Any]] = []
    for ln in en_lines:
        parts = ln.rstrip("\r\n").split("|")
        if len(parts) < 19 or parts[0] != "EN":
            continue
        usi = parts[1].strip()
        hd = hd_map.get(usi)
        if not hd:
            continue
        name = parts[7].strip() or f"{parts[8].strip()} {parts[10].strip()}".strip()
        out.append(
            {
                "callsign": hd["callsign"],
                "country": "US",
                "name": name or hd["callsign"],
                "license_class": am_map.get(usi, ""),
                "city": parts[16].strip(),
                "state": parts[17].strip(),
                "zip": parts[18].strip()[:10],
                "grid4": "",
                "status": hd["status"],
                "source": "fcc_uls",
                "updated_at": _now_iso(),
            }
        )
    return out


def parse_ised_canada_delim(csv_text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(csv_text), delimiter=";"):
        call = str(row.get("callsign") or row.get("CALLSIGN") or "").strip().upper()
        if not call:
            continue
        first = str(row.get("first_name") or row.get("FIRST_NAME") or "").strip()
        last = str(row.get("surname") or row.get("SURNAME") or "").strip()
        out.append(
            {
                "callsign": call,
                "country": "CA",
                "name": f"{first} {last}".strip() or call,
                "license_class": str(row.get("qual_a") or "B").strip(),
                "city": str(row.get("city") or "").strip(),
                "state": str(row.get("prov_cd") or "").strip(),
                "zip": str(row.get("postal_code") or "").strip(),
                "grid4": "",
                "status": "A",
                "source": "ised_ca",
                "updated_at": _now_iso(),
            }
        )
    return out


def parse_acma_nz_rsm_records(records: list[dict[str, Any]], country: str = "AU") -> list[dict[str, Any]]:
    src = "acma_rrl" if country.upper() == "AU" else "nz_rsm"
    out: list[dict[str, Any]] = []
    for row in records:
        call = str(row.get("callsign") or "").strip().upper()
        if not call:
            continue
        out.append(
            {
                "callsign": call,
                "country": country.upper(),
                "name": str(row.get("name") or call),
                "license_class": str(row.get("license_class") or ""),
                "city": str(row.get("city") or ""),
                "state": str(row.get("state") or ""),
                "zip": str(row.get("postcode") or ""),
                "grid4": "",
                "status": "A",
                "source": src,
                "updated_at": _now_iso(),
            }
        )
    return out


def parse_ad1c_cty_dat(cty_text: str) -> list[dict[str, Any]]:
    """Parse AD1C `cty.dat` entity blocks into normalized DXCC/CQ/ITU prefix entries."""
    entities: list[dict[str, Any]] = []
    cur_header: list[str] | None = None
    cur_prefixes: list[str] = []

    for raw in cty_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if ":" in line and cur_header is None:
            cur_header = [p.strip() for p in line.split(":")]
            cur_prefixes = []
        elif cur_header is not None:
            ends = line.endswith(";")
            clean = line.rstrip(";").strip()
            for tok in clean.split(","):
                t = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", tok).strip()
                if t:
                    cur_prefixes.append(t.lstrip("="))
            if ends:
                if len(cur_header) >= 8:
                    entities.append(
                        {
                            "entity": cur_header[0],
                            "cq_zone": int(cur_header[1]),
                            "itu_zone": int(cur_header[2]),
                            "continent": cur_header[3],
                            "lat": float(cur_header[4]),
                            "lon": -float(cur_header[5]),  # cty.dat uses +West longitude
                            "primary_prefix": cur_header[7].lstrip("*"),
                            "prefixes": cur_prefixes,
                        }
                    )
                cur_header = None
                cur_prefixes = []
    return entities


def build_geomagnetic_auroral_contours() -> dict[str, Any]:
    """Static WMM2025/IGRF geomagnetic reference contours for HF/VHF auroral scatter."""
    pole_lat = math.radians(80.8)
    pole_lon = math.radians(-72.8)
    features: list[dict[str, Any]] = []
    for mlat in (67, 60):
        ang = math.radians(90 - mlat)
        ring: list[list[float]] = []
        for az_deg in range(0, 361, 10):
            brg = math.radians(az_deg)
            lat2 = math.asin(math.sin(pole_lat) * math.cos(ang) + math.cos(pole_lat) * math.sin(ang) * math.cos(brg))
            lon2 = pole_lon + math.atan2(
                math.sin(brg) * math.sin(ang) * math.cos(pole_lat),
                math.cos(ang) - math.sin(pole_lat) * math.sin(lat2),
            )
            lon_d = math.degrees(lon2)
            while lon_d > 180:
                lon_d -= 360
            while lon_d < -180:
                lon_d += 360
            ring.append([round(lon_d, 3), round(math.degrees(lat2), 3)])
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": ring},
                "properties": {"kind": "auroral_oval", "mlat_deg": mlat},
            }
        )
    return {"type": "FeatureCollection", "features": features}
