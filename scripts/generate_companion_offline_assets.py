#!/usr/bin/env python3
"""Deterministically generate offline companion assets (zero network calls).

Outputs:
  - apps/mobile-companion/public/data/overview_z0_6.pmtiles (PMTiles v3 MVT z0-z6)
  - apps/mobile-companion/public/data/us_gazetteer.json (States, Parks, USFS, Cities)
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path
from typing import Any

from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = ROOT / "apps" / "mobile-companion" / "public" / "data"


# ---------------------------------------------------------------------------
# Minimal Zero-Dependency Mapbox Vector Tile v2 (MVT) Encoder
# ---------------------------------------------------------------------------

def _varint(val: int) -> bytes:
    out = bytearray()
    v = val & 0xFFFFFFFFFFFFFFFF
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _zigzag(n: int) -> int:
    return (n << 1) ^ (n >> 31)


def _pb_field_varint(field_no: int, val: int) -> bytes:
    return _varint((field_no << 3) | 0) + _varint(val)


def _pb_field_bytes(field_no: int, payload: bytes) -> bytes:
    return _varint((field_no << 3) | 2) + _varint(len(payload)) + payload


def _encode_mvt_value(val: Any) -> bytes:
    if isinstance(val, bool):
        return _pb_field_varint(7, 1 if val else 0)
    if isinstance(val, int):
        return _pb_field_varint(4, val)
    if isinstance(val, float):
        import struct
        return _varint((3 << 3) | 1) + struct.pack("<d", val)
    return _pb_field_bytes(1, str(val).encode("utf-8"))


def _mvt_cmd(cmd_id: int, count: int) -> int:
    return (cmd_id & 0x7) | (count << 3)


def _encode_polygon_geom(rings: list[list[tuple[int, int]]]) -> list[int]:
    cmds: list[int] = []
    cx, cy = 0, 0
    for ring in rings:
        if len(ring) < 3:
            continue
        cmds.append(_mvt_cmd(1, 1))  # MoveTo(1)
        x0, y0 = ring[0]
        cmds.append(_zigzag(x0 - cx))
        cmds.append(_zigzag(y0 - cy))
        cx, cy = x0, y0
        pts = ring[1:]
        cmds.append(_mvt_cmd(2, len(pts)))  # LineTo(n)
        for x, y in pts:
            cmds.append(_zigzag(x - cx))
            cmds.append(_zigzag(y - cy))
            cx, cy = x, y
        cmds.append(_mvt_cmd(7, 1))  # ClosePath(1)
    return cmds


def _encode_point_geom(x: int, y: int) -> list[int]:
    return [_mvt_cmd(1, 1), _zigzag(x), _zigzag(y)]


def _encode_mvt_layer(
    name: str,
    features: list[tuple[int, int, list[int], dict[str, Any]]],
    extent: int = 4096,
) -> bytes:
    """Encode a single MVT v2 layer.
    features: list of (feature_id, geom_type [1=Point,2=Line,3=Polygon], geom_cmds, props)
    """
    keys: list[str] = []
    key_idx: dict[str, int] = {}
    values: list[bytes] = []
    val_idx: dict[tuple[type, Any], int] = {}

    feat_bytes_list: list[bytes] = []
    for fid, gtype, gcmds, props in features:
        tags: list[int] = []
        for k, v in props.items():
            if k not in key_idx:
                key_idx[k] = len(keys)
                keys.append(k)
            vt = (type(v), v)
            if vt not in val_idx:
                val_idx[vt] = len(values)
                values.append(_encode_mvt_value(v))
            tags.append(key_idx[k])
            tags.append(val_idx[vt])

        tags_packed = b"".join(_varint(t) for t in tags)
        geom_packed = b"".join(_varint(g) for g in gcmds)
        f_payload = (
            _pb_field_varint(1, fid)
            + (_pb_field_bytes(2, tags_packed) if tags_packed else b"")
            + _pb_field_varint(3, gtype)
            + _pb_field_bytes(4, geom_packed)
        )
        feat_bytes_list.append(_pb_field_bytes(2, f_payload))

    parts: list[bytes] = [
        _pb_field_varint(15, 2),  # version = 2
        _pb_field_bytes(1, name.encode("utf-8")),
        *feat_bytes_list,
        *[_pb_field_bytes(3, k.encode("utf-8")) for k in keys],
        *[_pb_field_bytes(4, v) for v in values],
        _pb_field_varint(5, extent),
    ]
    return b"".join(parts)


def _lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 1 << z
    x = int(math.floor((lon + 180.0) / 360.0 * n))
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat)))
    y = int(
        math.floor(
            (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
        )
    )
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def _tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = 1 << z
    w = x / n * 360.0 - 180.0
    e = (x + 1) / n * 360.0 - 180.0
    lat_n = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    lat_s = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return (w, lat_s, e, lat_n)


def _lonlat_to_local(
    lon: float, lat: float, z: int, x: int, y: int, extent: int = 4096
) -> tuple[int, int]:
    w, s, e, n = _tile_bounds(z, x, y)
    px = round((lon - w) / max(1e-9, e - w) * extent)
    py = round((n - lat) / max(1e-9, n - s) * extent)
    return max(-128, min(extent + 128, px)), max(-128, min(extent + 128, py))


# ---------------------------------------------------------------------------
# US Gazetteer Data (50 States + DC + Flagship Parks + USFS + Key Cities)
# ---------------------------------------------------------------------------

def build_us_gazetteer() -> dict[str, Any]:
    entries: list[dict[str, Any]] = [
        # Flagship Parks & USFS Districts (priority matches for field ops)
        {
            "id": "park-zion",
            "name": "Zion National Park",
            "category": "national_park",
            "state": "UT",
            "center": [-113.0263, 37.2982],
            "bbox": [-113.22, 37.14, -112.82, 37.50],
            "defaultZoom": 11,
            "recommendedPacks": ["terrazim_us-ut-zion", "terrazim_trails_us-ut-zion", "terrazim_imagery_us-ut-zion"],
        },
        {
            "id": "park-bryce",
            "name": "Bryce Canyon National Park",
            "category": "national_park",
            "state": "UT",
            "center": [-112.1871, 37.5930],
            "bbox": [-112.30, 37.43, -112.08, 37.70],
            "defaultZoom": 11,
            "recommendedPacks": ["terrazim_us-ut-bryce", "terrazim_trails_us-ut-bryce", "terrazim_imagery_us-ut-bryce"],
        },
        {
            "id": "usfs-pisgah",
            "name": "Pisgah National Forest (USFS Pisgah Ranger District)",
            "category": "usfs_district",
            "state": "NC",
            "center": [-82.7850, 35.3100],
            "bbox": [-82.98, 35.14, -82.45, 35.56],
            "defaultZoom": 11,
            "recommendedPacks": ["terrazim_us-nc-pisgah", "terrazim_trails_us-nc-pisgah", "terrazim_imagery_us-nc-pisgah"],
        },
        {
            "id": "park-yosemite",
            "name": "Yosemite National Park",
            "category": "national_park",
            "state": "CA",
            "center": [-119.5383, 37.8651],
            "bbox": [-119.89, 37.49, -119.19, 38.19],
            "defaultZoom": 10,
            "recommendedPacks": ["terrazim_us-ca-yosemite", "terrazim_trails_us-ca-yosemite", "terrazim_imagery_us-ca-yosemite"],
        },
        {
            "id": "park-grand-canyon",
            "name": "Grand Canyon National Park",
            "category": "national_park",
            "state": "AZ",
            "center": [-112.1129, 36.1069],
            "bbox": [-113.99, 35.95, -111.73, 36.45],
            "defaultZoom": 10,
            "recommendedPacks": ["terrazim_us-az-grandcanyon"],
        },
        {
            "id": "park-yellowstone",
            "name": "Yellowstone National Park",
            "category": "national_park",
            "state": "WY",
            "center": [-110.5885, 44.4280],
            "bbox": [-111.16, 44.12, -109.82, 45.11],
            "defaultZoom": 9,
            "recommendedPacks": ["terrazim_us-wy-yellowstone"],
        },
        {
            "id": "park-rocky-mountain",
            "name": "Rocky Mountain National Park",
            "category": "national_park",
            "state": "CO",
            "center": [-105.6836, 40.3428],
            "bbox": [-105.92, 40.15, -105.49, 40.55],
            "defaultZoom": 10,
            "recommendedPacks": ["terrazim_us-co-rmnp"],
        },
        {
            "id": "park-olympic",
            "name": "Olympic National Park",
            "category": "national_park",
            "state": "WA",
            "center": [-123.6044, 47.8021],
            "bbox": [-124.73, 47.46, -122.88, 48.10],
            "defaultZoom": 9,
            "recommendedPacks": ["terrazim_us-wa-olympic"],
        },
        {
            "id": "park-glacier",
            "name": "Glacier National Park",
            "category": "national_park",
            "state": "MT",
            "center": [-113.7870, 48.7596],
            "bbox": [-114.50, 48.23, -113.24, 49.00],
            "defaultZoom": 9,
            "recommendedPacks": ["terrazim_us-mt-glacier"],
        },
        {
            "id": "park-smokies",
            "name": "Great Smoky Mountains National Park",
            "category": "national_park",
            "state": "NC",
            "center": [-83.5070, 35.6118],
            "bbox": [-84.02, 35.42, -83.04, 35.79],
            "defaultZoom": 10,
            "recommendedPacks": ["terrazim_us-nc-smokies"],
        },
        {
            "id": "park-joshua-tree",
            "name": "Joshua Tree National Park",
            "category": "national_park",
            "state": "CA",
            "center": [-115.9010, 33.8734],
            "bbox": [-116.38, 33.62, -115.14, 34.14],
            "defaultZoom": 10,
            "recommendedPacks": [],
        },
        {
            "id": "park-denali",
            "name": "Denali National Park",
            "category": "national_park",
            "state": "AK",
            "center": [-151.1926, 63.1148],
            "bbox": [-152.95, 62.32, -148.85, 64.08],
            "defaultZoom": 8,
            "recommendedPacks": [],
        },
        {
            "id": "usfs-deschutes",
            "name": "Deschutes National Forest (USFS Bend-Ft. Rock District)",
            "category": "usfs_district",
            "state": "OR",
            "center": [-121.55, 43.95],
            "bbox": [-122.05, 43.35, -120.85, 44.45],
            "defaultZoom": 9,
            "recommendedPacks": [],
        },
        {
            "id": "usfs-white-mountain",
            "name": "White Mountain National Forest (USFS Pemigewasset District)",
            "category": "usfs_district",
            "state": "NH",
            "center": [-71.45, 44.08],
            "bbox": [-71.95, 43.80, -70.95, 44.45],
            "defaultZoom": 10,
            "recommendedPacks": [],
        },
        {
            "id": "usfs-bridger-teton",
            "name": "Bridger-Teton National Forest (USFS Jackson District)",
            "category": "usfs_district",
            "state": "WY",
            "center": [-110.45, 43.55],
            "bbox": [-111.05, 42.30, -109.25, 44.15],
            "defaultZoom": 9,
            "recommendedPacks": [],
        },
        # Key Gateway Cities
        {"id": "city-st-george", "name": "St. George, UT", "category": "city", "state": "UT", "center": [-113.5684, 37.0965], "bbox": [-113.68, 37.01, -113.45, 37.17], "defaultZoom": 11, "recommendedPacks": ["terrazim_us-ut-zion"]},
        {"id": "city-slc", "name": "Salt Lake City, UT", "category": "city", "state": "UT", "center": [-111.8910, 40.7608], "bbox": [-112.10, 40.65, -111.74, 40.85], "defaultZoom": 10, "recommendedPacks": []},
        {"id": "city-asheville", "name": "Asheville, NC", "category": "city", "state": "NC", "center": [-82.5515, 35.5951], "bbox": [-82.68, 35.48, -82.43, 35.68], "defaultZoom": 11, "recommendedPacks": ["terrazim_us-nc-pisgah"]},
        {"id": "city-fresno", "name": "Fresno, CA", "category": "city", "state": "CA", "center": [-119.7871, 36.7378], "bbox": [-119.93, 36.65, -119.65, 36.88], "defaultZoom": 10, "recommendedPacks": ["terrazim_us-ca-yosemite"]},
        {"id": "city-denver", "name": "Denver, CO", "category": "city", "state": "CO", "center": [-104.9903, 39.7392], "bbox": [-105.11, 39.61, -104.70, 39.91], "defaultZoom": 10, "recommendedPacks": []},
        {"id": "city-seattle", "name": "Seattle, WA", "category": "city", "state": "WA", "center": [-122.3321, 47.6062], "bbox": [-122.44, 47.49, -122.23, 47.73], "defaultZoom": 10, "recommendedPacks": []},
        {"id": "city-bozeman", "name": "Bozeman, MT", "category": "city", "state": "MT", "center": [-111.0429, 45.6770], "bbox": [-111.15, 45.62, -110.95, 45.74], "defaultZoom": 11, "recommendedPacks": []},
        {"id": "city-anchorage", "name": "Anchorage, AK", "category": "city", "state": "AK", "center": [-149.9003, 61.2181], "bbox": [-150.25, 61.02, -149.55, 61.35], "defaultZoom": 10, "recommendedPacks": []},
        {"id": "city-phoenix", "name": "Phoenix, AZ", "category": "city", "state": "AZ", "center": [-112.0740, 33.4484], "bbox": [-112.32, 33.29, -111.92, 33.75], "defaultZoom": 10, "recommendedPacks": []},
        {"id": "city-dc", "name": "Washington, DC", "category": "city", "state": "DC", "center": [-77.0369, 38.9072], "bbox": [-77.12, 38.79, -76.91, 38.99], "defaultZoom": 11, "recommendedPacks": []},
    ]

    states: list[tuple[str, str, list[float], list[float]]] = [
        ("AL", "Alabama", [-86.902, 32.318], [-88.47, 30.14, -84.89, 35.01]),
        ("AK", "Alaska", [-152.404, 64.201], [-179.15, 51.21, -129.97, 71.39]),
        ("AZ", "Arizona", [-111.094, 34.049], [-114.81, 31.33, -109.04, 37.00]),
        ("AR", "Arkansas", [-92.373, 34.970], [-94.62, 33.00, -89.64, 36.50]),
        ("CA", "California", [-119.418, 36.778], [-124.48, 32.53, -114.13, 42.01]),
        ("CO", "Colorado", [-105.782, 39.550], [-109.06, 36.99, -102.04, 41.00]),
        ("CT", "Connecticut", [-72.755, 41.603], [-73.73, 40.95, -71.79, 42.05]),
        ("DE", "Delaware", [-75.528, 38.911], [-75.79, 38.45, -74.98, 39.84]),
        ("DC", "District of Columbia", [-77.037, 38.907], [-77.12, 38.79, -76.91, 38.99]),
        ("FL", "Florida", [-81.516, 27.665], [-87.63, 24.40, -79.97, 31.00]),
        ("GA", "Georgia", [-83.500, 32.166], [-85.61, 30.36, -80.75, 35.00]),
        ("HI", "Hawaii", [-155.583, 19.897], [-160.25, 18.91, -154.81, 22.24]),
        ("ID", "Idaho", [-114.742, 44.068], [-117.24, 41.99, -111.04, 49.00]),
        ("IL", "Illinois", [-89.399, 40.633], [-91.51, 36.97, -87.02, 42.51]),
        ("IN", "Indiana", [-86.135, 40.267], [-88.10, 37.77, -84.78, 41.76]),
        ("IA", "Iowa", [-93.098, 41.878], [-96.64, 40.38, -90.14, 43.50]),
        ("KS", "Kansas", [-98.484, 39.012], [-102.05, 36.99, -94.59, 40.00]),
        ("KY", "Kentucky", [-84.270, 37.839], [-89.57, 36.50, -81.96, 39.15]),
        ("LA", "Louisiana", [-91.962, 30.984], [-94.04, 28.93, -88.82, 33.02]),
        ("ME", "Maine", [-69.445, 45.254], [-71.08, 42.98, -66.95, 47.46]),
        ("MD", "Maryland", [-76.641, 39.046], [-79.49, 37.91, -75.05, 39.72]),
        ("MA", "Massachusetts", [-71.382, 42.407], [-73.51, 41.24, -69.93, 42.89]),
        ("MI", "Michigan", [-85.602, 44.315], [-90.42, 41.70, -82.12, 48.31]),
        ("MN", "Minnesota", [-94.686, 46.730], [-97.24, 43.50, -89.49, 49.38]),
        ("MS", "Mississippi", [-89.399, 32.355], [-91.66, 30.14, -88.10, 35.00]),
        ("MO", "Missouri", [-91.832, 37.964], [-95.77, 35.99, -89.10, 40.61]),
        ("MT", "Montana", [-110.363, 46.880], [-116.05, 44.36, -104.04, 49.00]),
        ("NE", "Nebraska", [-99.902, 41.493], [-104.05, 40.00, -95.31, 43.00]),
        ("NV", "Nevada", [-116.419, 38.803], [-120.01, 35.00, -114.04, 42.00]),
        ("NH", "New Hampshire", [-71.572, 43.194], [-72.56, 42.70, -70.61, 45.31]),
        ("NJ", "New Jersey", [-74.406, 40.058], [-75.56, 38.93, -73.89, 41.36]),
        ("NM", "New Mexico", [-105.870, 34.520], [-109.05, 31.33, -103.00, 37.00]),
        ("NY", "New York", [-74.218, 43.299], [-79.76, 40.50, -71.86, 45.02]),
        ("NC", "North Carolina", [-79.019, 35.760], [-84.32, 33.84, -75.46, 36.59]),
        ("ND", "North Dakota", [-101.002, 47.551], [-104.05, 45.94, -96.55, 49.00]),
        ("OH", "Ohio", [-82.907, 40.417], [-84.82, 38.40, -80.52, 42.33]),
        ("OK", "Oklahoma", [-97.093, 35.008], [-103.00, 33.62, -94.43, 37.00]),
        ("OR", "Oregon", [-120.554, 43.804], [-124.70, 41.99, -116.46, 46.29]),
        ("PA", "Pennsylvania", [-77.195, 41.203], [-80.52, 39.72, -74.69, 42.27]),
        ("RI", "Rhode Island", [-71.477, 41.580], [-71.91, 41.15, -71.12, 42.02]),
        ("SC", "South Carolina", [-81.164, 33.836], [-83.35, 32.03, -78.54, 35.22]),
        ("SD", "South Dakota", [-99.902, 43.969], [-104.06, 42.48, -96.44, 45.95]),
        ("TN", "Tennessee", [-86.580, 35.517], [-90.31, 34.98, -81.65, 36.68]),
        ("TX", "Texas", [-99.902, 31.969], [-106.65, 25.84, -93.51, 36.50]),
        ("UT", "Utah", [-111.094, 39.321], [-114.05, 37.00, -109.04, 42.00]),
        ("VT", "Vermont", [-72.578, 44.559], [-73.44, 42.73, -71.46, 45.02]),
        ("VA", "Virginia", [-78.657, 37.432], [-83.68, 36.54, -75.24, 39.47]),
        ("WA", "Washington", [-120.740, 47.751], [-124.85, 45.54, -116.92, 49.00]),
        ("WV", "West Virginia", [-80.455, 38.598], [-82.64, 37.20, -77.72, 40.64]),
        ("WI", "Wisconsin", [-89.617, 43.784], [-92.89, 42.49, -86.25, 47.31]),
        ("WY", "Wyoming", [-107.290, 43.076], [-111.06, 40.99, -104.05, 45.01]),
    ]

    for code, name, center, bbox in states:
        entries.append(
            {
                "id": f"state-{code.lower()}",
                "name": name,
                "category": "state",
                "state": code,
                "center": center,
                "bbox": bbox,
                "defaultZoom": 6,
                "recommendedPacks": [],
            }
        )

    return {
        "schema": "terrazim.us-gazetteer.v1",
        "generated_offline": True,
        "entry_count": len(entries),
        "entries": entries,
    }


# ---------------------------------------------------------------------------
# Deterministic Offline z0-z6 PMTiles v3 Generator
# ---------------------------------------------------------------------------

def _bbox_intersects(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _make_rect_ring(
    bbox: tuple[float, float, float, float], z: int, x: int, y: int
) -> list[tuple[int, int]]:
    tw, ts, te, tn = _tile_bounds(z, x, y)
    w = max(bbox[0], tw)
    s = max(bbox[1], ts)
    e = min(bbox[2], te)
    n = min(bbox[3], tn)
    p0 = _lonlat_to_local(w, n, z, x, y)
    p1 = _lonlat_to_local(e, n, z, x, y)
    p2 = _lonlat_to_local(e, s, z, x, y)
    p3 = _lonlat_to_local(w, s, z, x, y)
    return [p0, p1, p2, p3]


def generate_overview_pmtiles(out_path: Path, gazetteer: dict[str, Any]) -> dict[str, Any]:
    """Generate a deterministic offline PMTiles v3 (MVT, gzip) covering z0-z6."""
    # Coarse landmass bounding polygons for z0-z6 offline visual orientation (no external scraping)
    landmasses: list[tuple[str, tuple[float, float, float, float]]] = [
        ("North America", (-168.0, 15.0, -52.0, 72.0)),
        ("CONUS", (-125.0, 24.4, -66.9, 49.4)),
        ("Alaska", (-170.0, 51.2, -130.0, 71.4)),
        ("Hawaii", (-160.3, 18.9, -154.8, 22.3)),
        ("South America", (-82.0, -56.0, -34.0, 13.0)),
        ("Europe", (-11.0, 35.0, 40.0, 71.0)),
        ("Africa", (-18.0, -35.0, 52.0, 37.5)),
        ("Asia", (40.0, 1.0, 150.0, 77.0)),
        ("Australia", (112.0, -44.0, 154.0, -10.0)),
    ]

    entries = gazetteer["entries"]
    state_bboxes = [
        (e["state"], e["name"], tuple(e["bbox"]))
        for e in entries
        if e["category"] == "state"
    ]
    park_entries = [
        e for e in entries if e["category"] in ("national_park", "usfs_district", "city")
    ]

    # Collect (tile_id, z, x, y) sorted by Hilbert tile_id for clustered PMTiles
    coords: list[tuple[int, int, int, int]] = []
    # z0-z2 global overview
    for z in range(0, 3):
        dim = 1 << z
        for x in range(dim):
            for y in range(dim):
                coords.append((zxy_to_tileid(z, x, y), z, x, y))

    # z3-z6 US coverage (CONUS + Alaska + Hawaii)
    coverage_boxes = [
        (-125.5, 24.0, -66.5, 49.5),    # CONUS
        (-170.0, 51.0, -129.5, 71.5),   # Alaska
        (-161.0, 18.5, -154.5, 22.5),   # Hawaii
    ]
    seen_zxy: set[tuple[int, int, int]] = {(z, x, y) for _, z, x, y in coords}
    for z in range(3, 7):
        for w, s, e, n in coverage_boxes:
            x0, y0 = _lonlat_to_tile(w, n, z)
            x1, y1 = _lonlat_to_tile(e, s, z)
            for x in range(min(x0, x1), max(x0, x1) + 1):
                for y in range(min(y0, y1), max(y0, y1) + 1):
                    if (z, x, y) not in seen_zxy:
                        seen_zxy.add((z, x, y))
                        coords.append((zxy_to_tileid(z, x, y), z, x, y))

    coords.sort(key=lambda item: item[0])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    w = Writer(out_path.open("wb"))
    try:
        for tile_id, z, x, y in coords:
            tb = _tile_bounds(z, x, y)

            land_feats = []
            for idx, (lname, lb) in enumerate(landmasses, start=1):
                if _bbox_intersects(tb, lb):
                    ring = _make_rect_ring(lb, z, x, y)
                    land_feats.append((idx, 3, _encode_polygon_geom([ring]), {"name": lname}))

            boundary_feats = []
            for idx, (scode, sname, sb) in enumerate(state_bboxes, start=100):
                if _bbox_intersects(tb, sb):
                    ring = _make_rect_ring(sb, z, x, y)
                    boundary_feats.append(
                        (idx, 3, _encode_polygon_geom([ring]), {"state": scode, "name": sname})
                    )

            label_feats = []
            for idx, pe in enumerate(park_entries, start=500):
                lon, lat = pe["center"]
                if tb[0] <= lon <= tb[2] and tb[1] <= lat <= tb[3]:
                    px, py = _lonlat_to_local(lon, lat, z, x, y)
                    label_feats.append(
                        (
                            idx,
                            1,
                            _encode_point_geom(px, py),
                            {
                                "id": pe["id"],
                                "name": pe["name"],
                                "category": pe["category"],
                                "state": pe["state"],
                            },
                        )
                    )

            raw_mvt = b""
            if land_feats:
                raw_mvt += _pb_field_bytes(3, _encode_mvt_layer("land", land_feats))
            if boundary_feats:
                raw_mvt += _pb_field_bytes(3, _encode_mvt_layer("boundaries", boundary_feats))
            if label_feats:
                raw_mvt += _pb_field_bytes(3, _encode_mvt_layer("labels", label_feats))

            gz_tile = gzip.compress(raw_mvt, mtime=0)
            w.write_tile(tile_id, gz_tile)

        header = {
            "clustered": True,
            "internal_compression": Compression.GZIP,
            "tile_compression": Compression.GZIP,
            "tile_type": TileType.MVT,
            "min_zoom": 0,
            "max_zoom": 6,
            "min_lon_e7": int(-180 * 1e7),
            "min_lat_e7": int(-85 * 1e7),
            "max_lon_e7": int(180 * 1e7),
            "max_lat_e7": int(85 * 1e7),
            "center_zoom": 4,
            "center_lon_e7": int(-98.5 * 1e7),
            "center_lat_e7": int(39.5 * 1e7),
        }
        metadata = {
            "name": "TerraZIM Offline Overview z0-z6",
            "description": "Deterministic offline z0-z6 US/World vector overview for mobile picker",
            "format": "pbf",
            "minzoom": "0",
            "maxzoom": "6",
            "vector_layers": [
                {"id": "land", "fields": {"name": "String"}},
                {"id": "boundaries", "fields": {"state": "String", "name": "String"}},
                {"id": "labels", "fields": {"id": "String", "name": "String", "category": "String", "state": "String"}},
            ],
        }
        w.finalize(header, metadata)
    finally:
        w.f.close()

    return {
        "pmtiles_path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "tile_count": len(coords),
        "min_zoom": 0,
        "max_zoom": 6,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate offline companion PMTiles & US gazetteer.")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    gaz = build_us_gazetteer()
    gaz_path = out_dir / "us_gazetteer.json"
    gaz_path.write_text(json.dumps(gaz, indent=2) + "\n", encoding="utf-8")

    pmtiles_path = out_dir / "overview_z0_6.pmtiles"
    info = generate_overview_pmtiles(pmtiles_path, gaz)
    print(
        json.dumps(
            {
                "gazetteer_path": str(gaz_path),
                "gazetteer_entries": gaz["entry_count"],
                **info,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
