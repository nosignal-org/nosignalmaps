"""Clean-room `SZCI v3` + `SZRC v2` + `SZTR v1` spatial routing compiler, ZIM packer, and multi-archive border-stitching router.

Binary wire format (bit-exact compatible with spatial `SZCI v3` / `SZRC v2` / `SZTR v1`):
- `routing-data/graph-cells-index.bin`:
    Header (32 B): `b"SZCI"`, version=3 (u32 LE), numNodes (u32), numEdges (u32),
                   numNames (u32), namesBytes (u32), numCells (u32), cellScale (i32, default 10).
    Cell table (24 B × numCells, sorted by (latIdx, lonIdx) & contiguous baseNode):
                   (latIdx: i32, lonIdx: i32, baseNode: u32, nodeCount: u32, edgeCount: u32, geomCount: u32).
    String table:  nameOffsets ([u32; numNames + 1]), namesBlob ([u8; namesBytes] UTF-8).
- `routing-data/graph-cell-NNNNN.bin` (5-digit zero-padded cell ID):
    Header (28 B): `b"SZRC"`, version=2 (u32 LE), cellId (u32), nodeCount (u32),
                   edgeCount (u32), geomCount (u32), geomBytes (u32).
    nodesScaled:   [i32; nodeCount * 2] paired `(latE7, lonE7)`.
    cellAdj:       [u32; nodeCount + 1] CSR offsets into `edges`.
    edges:         [u32; edgeCount * 5] = `(targetGlobalNode, speedDist, geomLocalIdx, nameIdx, classAccess)`.
    geomOffsets:   [u32; geomCount + 1].
    geomBlob:      [u8; geomBytes] — each geom starts with `(lon0E7: i32, lat0E7: i32)` + zigzag-varint `(dlon, dlat)`.
    Optional `SZTR v1` trailer: `b"SZTR"`, version=1, r, p, offs[r+1], flags[r] (padded to 4B), pool[p].
- `routing-data/streets-index.json` + `routing-data/streets-shard-<p2>.json`:
    Compact 2-char alphanumeric prefix shards of street midpoints and named intersections.
"""

from __future__ import annotations

from array import array
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import heapq
import json
import math
import os
from pathlib import Path
import re
import struct
from typing import Any, Iterable, Sequence

from libzim.reader import Archive
from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.zim.pack import generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html

SZCI_MAGIC = b"SZCI"
SZRC_MAGIC = b"SZRC"
SZTR_MAGIC = b"SZTR"
SZCI_VERSION = 3
SZRC_VERSION = 2
SZTR_VERSION = 1
DEFAULT_CELL_SCALE = 10  # 0.1 deg x 0.1 deg global cells
NO_GEOM = 0xFFFFFFFF

ROUTING_LICENSE = "Map data: © OpenStreetMap contributors (ODbL 1.0, https://www.openstreetmap.org/copyright)"
ROUTING_ATTRIBUTION = "© OpenStreetMap contributors (ODbL 1.0)"

# Exact highway class ordinals (bits 0..4 of classAccess)
HIGHWAY_CLASS_ORDINAL: dict[str, int] = {
    "motorway": 1,
    "motorway_link": 2,
    "trunk": 3,
    "trunk_link": 4,
    "primary": 5,
    "primary_link": 6,
    "secondary": 7,
    "secondary_link": 8,
    "tertiary": 9,
    "tertiary_link": 10,
    "unclassified": 11,
    "residential": 12,
    "living_street": 13,
    "service": 14,
    "track": 15,
    "path": 16,
    "footway": 17,
    "cycleway": 18,
    "pedestrian": 19,
    "steps": 20,
}
ARTERIAL_HIGHWAY_TYPES: frozenset[str] = frozenset(
    {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"}
)
HIGHWAY_ORD_MAX = 6

DEFAULT_SPEED_KPH: dict[int, int] = {
    1: 105,
    2: 65,
    3: 85,
    4: 55,
    5: 70,
    6: 45,
    7: 60,
    8: 40,
    9: 50,
    10: 35,
    11: 45,
    12: 35,
    13: 15,
    14: 20,
    15: 20,
    16: 5,
    17: 5,
    18: 18,
    19: 5,
    20: 3,
}

# classAccess bit masks (exact match with SZCI v3 / SZRC v2 wire protocol)
NO_WALK_BIT = 0x20
NO_BIKE_BIT = 0x40
ROUNDABOUT_BIT = 0x100
NO_MOTOR_BIT = 0x200
GEOM_REVERSED_BIT = 0x800
BIKE_PUSH_BIT = 0x1000
WALK_BUSY_BIT = 0x20000
WALK_FORBIDDEN_BIT = 0x40000
WALK_SEPARATE_SIDEWALK_BIT = 0x80000
WALK_PRIVATE_BIT = 0x100000
BIKE_PRIVATE_BIT = 0x200000

TURN_ONLY_BIT = 1
TURN_CAR_BIT = 2
TURN_BIKE_BIT = 4

_SURFACE_ROUGH = frozenset({"cobblestone", "sand", "mud", "rock", "grass", "earth", "dirt", "ground", "pebblestone"})
_SURFACE_GRAVEL = frozenset({"gravel", "fine_gravel", "unpaved", "compacted", "woodchips"})
_SURFACE_FIRM = frozenset({"paved", "paving_stones", "sett", "wood", "metal"})
_MAXSPEED_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(mph|km/h|kph|knots)?\s*$", re.I)
_PREFIX_CLEAN_RE = re.compile(r"[^a-z0-9]+")

_DEG2RAD = math.pi / 180.0
_EARTH_R2 = 2.0 * 6_371_000.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = (lat2 - lat1) * _DEG2RAD
    dlon = (lon2 - lon1) * _DEG2RAD
    slat = math.sin(dlat * 0.5)
    slon = math.sin(dlon * 0.5)
    a = slat * slat + math.cos(lat1 * _DEG2RAD) * math.cos(lat2 * _DEG2RAD) * slon * slon
    if a < 0.0:
        a = 0.0
    elif a > 1.0:
        a = 1.0
    return _EARTH_R2 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def cell_key_for_e7(lat_e7: int, lon_e7: int, cell_scale: int = DEFAULT_CELL_SCALE) -> tuple[int, int]:
    return (
        math.floor((lat_e7 * cell_scale) / 10_000_000),
        math.floor((lon_e7 * cell_scale) / 10_000_000),
    )


def coord_key_e7(lat_e7: int, lon_e7: int) -> int:
    return ((lat_e7 & 0xFFFFFFFF) << 32) | (lon_e7 & 0xFFFFFFFF)


def is_highway_class(class_access: int) -> bool:
    cls = class_access & 0x1F
    return 1 <= cls <= HIGHWAY_ORD_MAX


def is_no_motor(class_access: int) -> bool:
    if class_access & NO_MOTOR_BIT:
        return True
    cls = class_access & 0x1F
    return 16 <= cls <= 20


def edge_cost_wb(mode: str, speed_dist: int, ca: int) -> tuple[float, float]:
    """Return `(search_cost_s, plain_time_s)` for walk/bike, or `(-1.0, -1.0)` if forbidden."""
    dist_m = (speed_dist & 0xFFFFFF) / 10.0
    cls = ca & 0x1F
    surface = (ca >> 15) & 3
    if mode == "walk":
        if (ca & NO_WALK_BIT) or (ca & WALK_FORBIDDEN_BIT) or cls in (1, 2):
            return (-1.0, -1.0)
        kph = 2.5 if cls == 20 else (4.5 if surface in (2, 3) else 5.0)
        t = dist_m / (kph / 3.6)
        mult = 1.5 if cls in (3, 4) else 1.0
        if (ca & WALK_BUSY_BIT) and 3 <= cls <= 8:
            mult *= 1.5
        if (ca & WALK_SEPARATE_SIDEWALK_BIT) and 1 <= cls <= 14:
            mult *= 1.2
        if ca & WALK_PRIVATE_BIT:
            mult *= 3.0
        return (t * mult, t)
    # bike
    if (ca & NO_BIKE_BIT) or cls in (1, 2):
        return (-1.0, -1.0)
    priv = 3.0 if (ca & BIKE_PRIVATE_BIT) else 1.0
    if (ca & BIKE_PUSH_BIT) or cls == 20:
        t = dist_m / (4.0 / 3.6)
        return (t * priv * (3.0 if cls == 20 else 1.5), t)
    if surface == 3:
        bkph = 8.0
    elif surface == 2:
        bkph = 14.0
    elif cls == 15:
        bkph = 12.0
    else:
        bkph = 18.0
    t = dist_m / (bkph / 3.6)
    mult = 1.6 if cls in (3, 4) else (1.3 if cls in (5, 6) else 1.0)
    return (t * mult * priv, t)


def edge_cost_for_mode(travel: str, speed_dist: int, ca: int) -> tuple[float, float]:
    if travel == "drive":
        if is_no_motor(ca):
            return (-1.0, -1.0)
        speed = speed_dist >> 24
        if speed == 0:
            return (-1.0, -1.0)
        dist_m = (speed_dist & 0xFFFFFF) / 10.0
        t = dist_m / (speed / 3.6)
        return (t, t)
    return edge_cost_wb(travel, speed_dist, ca)


def _parse_maxspeed_kph(raw: str | None, default_kph: int) -> int:
    if not raw:
        return default_kph
    m = _MAXSPEED_RE.match(raw)
    if not m:
        return default_kph
    val = float(m.group(1))
    unit = (m.group(2) or "km/h").lower()
    if unit == "mph":
        val *= 1.60934
    elif unit == "knots":
        val *= 1.852
    return max(5, min(130, int(round(val))))


def _encode_varint_zigzag(buf: bytearray, delta: int) -> None:
    zz = (delta << 1) ^ (delta >> 31) if delta >= 0 else ((-delta << 1) - 1)
    zz &= 0xFFFFFFFF
    while True:
        b = zz & 0x7F
        zz >>= 7
        if zz:
            buf.append(b | 0x80)
        else:
            buf.append(b)
            break


def encode_geom_points(pts_lon_lat_e7: Sequence[tuple[int, int]]) -> bytes:
    """Encode intermediate `(lonE7, latE7)` points matching `SZRC v2` `decodeGeomLocal`."""
    if not pts_lon_lat_e7:
        return b""
    lon0, lat0 = pts_lon_lat_e7[0]
    out = bytearray(struct.pack("<ii", lon0, lat0))
    prev_lon, prev_lat = lon0, lat0
    for lon, lat in pts_lon_lat_e7[1:]:
        _encode_varint_zigzag(out, lon - prev_lon)
        _encode_varint_zigzag(out, lat - prev_lat)
        prev_lon, prev_lat = lon, lat
    return bytes(out)


def decode_geom_points(blob: bytes | memoryview) -> list[tuple[float, float]]:
    """Decode `SZRC v2` geometry bytes into `[(lon, lat), ...]`."""
    n = len(blob)
    if n < 8:
        return []
    lon, lat = struct.unpack_from("<ii", blob, 0)
    coords = [(lon / 1e7, lat / 1e7)]
    i = 8
    while i < n:
        raw = 0
        shift = 0
        while i < n:
            b = blob[i]
            i += 1
            raw |= (b & 0x7F) << shift
            shift += 7
            if not (b & 0x80):
                break
        dlon = (raw >> 1) ^ -(raw & 1)
        raw = 0
        shift = 0
        while i < n:
            b = blob[i]
            i += 1
            raw |= (b & 0x7F) << shift
            shift += 7
            if not (b & 0x80):
                break
        dlat = (raw >> 1) ^ -(raw & 1)
        lon += dlon
        lat += dlat
        coords.append((lon / 1e7, lat / 1e7))
    return coords


@dataclass
class RawOsmWay:
    way_id: int
    node_ids: tuple[int, ...]
    highway: str
    name: str = ""
    ref: str = ""
    oneway: str = ""
    maxspeed: str = ""
    surface: str = ""
    access: str = ""
    motor_vehicle: str = ""
    foot: str = ""
    bicycle: str = ""
    junction: str = ""
    sidewalk: str = ""


@dataclass
class RawTurnRestriction:
    from_node: int
    via_node: int
    to_node: int
    flags: int = TURN_CAR_BIT  # TURN_ONLY_BIT | TURN_CAR_BIT | TURN_BIKE_BIT


def classify_way_access(way: RawOsmWay) -> tuple[int, int, int, int, str] | None:
    """Return `(speed_kph, class_access, forward_dir, reverse_dir, display_name)` or `None`.

    `forward_dir` / `reverse_dir`:
      0 = forbidden for all modes
      1 = motor + walk/bike (if permitted)
      2 = walk/bike only (motor speed=0)
    """
    cls = HIGHWAY_CLASS_ORDINAL.get(way.highway)
    if cls is None:
        return None

    access_lc = way.access.lower()
    if access_lc == "no" and way.foot.lower() != "yes" and way.bicycle.lower() != "yes":
        return None

    ca = cls & 0x1F
    if way.junction.lower() in ("roundabout", "circular"):
        ca |= ROUNDABOUT_BIT

    surf_lc = way.surface.lower()
    if surf_lc in _SURFACE_ROUGH:
        ca |= 3 << 15
    elif surf_lc in _SURFACE_GRAVEL:
        ca |= 2 << 15
    elif surf_lc in _SURFACE_FIRM:
        ca |= 1 << 15

    if cls >= 16 or way.motor_vehicle.lower() in ("no", "private") or access_lc in ("no", "private"):
        ca |= NO_MOTOR_BIT

    foot_lc = way.foot.lower()
    bike_lc = way.bicycle.lower()
    if foot_lc == "no" or cls in (1, 2):
        ca |= NO_WALK_BIT
    if bike_lc == "no" or cls in (1, 2):
        ca |= NO_BIKE_BIT
    elif bike_lc == "dismount":
        ca |= BIKE_PUSH_BIT
    if way.sidewalk.lower() == "separate":
        ca |= WALK_SEPARATE_SIDEWALK_BIT
    if access_lc == "private":
        ca |= WALK_PRIVATE_BIT | BIKE_PRIVATE_BIT

    speed_kph = 0 if (ca & NO_MOTOR_BIT) else _parse_maxspeed_kph(way.maxspeed, DEFAULT_SPEED_KPH[cls])

    ow = way.oneway.lower()
    is_motor_oneway_fwd = (
        ow in ("yes", "1", "true")
        or (cls in (1, 2) and ow != "no")
        or (bool(ca & ROUNDABOUT_BIT) and ow != "no")
    )
    is_motor_oneway_rev = ow == "-1"
    wb_ok = (not (ca & NO_WALK_BIT)) or (not (ca & NO_BIKE_BIT))

    if is_motor_oneway_fwd:
        fwd_dir = 1 if speed_kph > 0 else (2 if wb_ok else 0)
        rev_dir = 2 if wb_ok else 0
    elif is_motor_oneway_rev:
        fwd_dir = 2 if wb_ok else 0
        rev_dir = 1 if speed_kph > 0 else (2 if wb_ok else 0)
    else:
        fwd_dir = 1 if speed_kph > 0 else (2 if wb_ok else 0)
        rev_dir = fwd_dir

    if fwd_dir == 0 and rev_dir == 0:
        return None

    name = way.name.strip()
    ref = way.ref.strip()
    if name and ref and cls <= HIGHWAY_ORD_MAX and ref not in name:
        display_name = f"{ref} / {name}"
    else:
        display_name = name or ref

    return (speed_kph, ca, fwd_dir, rev_dir, display_name)


@dataclass
class CompiledSzciArtifacts:
    index_bin: bytes
    cell_bins: dict[int, bytes]
    streets_index_json: bytes
    street_shards_json: dict[str, bytes]
    num_nodes: int
    num_edges: int
    num_names: int
    num_cells: int
    street_count: int
    intersection_count: int
    bounds: list[float]


def compile_szci_v3_artifacts(
    nodes_e7: dict[int, tuple[int, int]],
    ways: Iterable[RawOsmWay],
    *,
    turn_restrictions: Sequence[RawTurnRestriction] = (),
    cell_scale: int = DEFAULT_CELL_SCALE,
    bounds_fallback: tuple[float, float, float, float] | None = None,
) -> CompiledSzciArtifacts:
    """Contract OSM ways into bit-exact `SZCI v3` + `SZRC v2` + `SZTR v1` + prefix-sharded streets."""
    classified_ways: list[tuple[list[int], int, int, int, int, str]] = []
    node_ref_count: dict[int, int] = defaultdict(int)
    turn_nodes: set[int] = set()
    for tr in turn_restrictions:
        turn_nodes.add(tr.from_node)
        turn_nodes.add(tr.via_node)
        turn_nodes.add(tr.to_node)

    for way in ways:
        cl = classify_way_access(way)
        if cl is None:
            continue
        valid_nids = [nid for nid in way.node_ids if nid in nodes_e7]
        if len(valid_nids) < 2:
            continue
        speed_kph, ca, fwd_dir, rev_dir, display_name = cl
        classified_ways.append((valid_nids, speed_kph, ca, fwd_dir, rev_dir, display_name))
        for nid in valid_nids:
            node_ref_count[nid] += 1
        # Way endpoints are always kept as routing vertices (preserves border endpoints!)
        node_ref_count[valid_nids[0]] += 2
        node_ref_count[valid_nids[-1]] += 2

    if not classified_ways:
        raise ValueError("No routable ways found to compile into SZCI v3 graph.")

    # Determine kept vertices & build contracted edges
    kept_osm_nodes: set[int] = set()
    # raw_edges_by_src: src_osm_id -> list[(dst_osm_id, speed_dist, geom_pts_lon_lat, name_idx, ca)]
    name_to_idx: dict[str, int] = {"": 0}
    names_list: list[str] = [""]

    def _intern_name(s: str) -> int:
        idx = name_to_idx.get(s)
        if idx is None:
            idx = len(names_list)
            name_to_idx[s] = idx
            names_list.append(s)
        return idx

    raw_edges: dict[int, list[tuple[int, int, list[tuple[int, int]], int, int]]] = defaultdict(list)
    street_coords_accum: dict[str, tuple[int, int, int, int]] = {}  # name -> (sum_lat, sum_lon, count, min_cls)
    node_street_names: dict[int, set[str]] = defaultdict(set)

    for nids, speed_kph, ca, fwd_dir, rev_dir, display_name in classified_ways:
        name_idx = _intern_name(display_name)
        cls = ca & 0x1F
        seg_start = 0
        last_i = len(nids) - 1
        for i in range(1, len(nids)):
            nid = nids[i]
            is_junction = (i == last_i) or (node_ref_count[nid] >= 2) or (nid in turn_nodes)
            if not is_junction:
                continue

            u_osm = nids[seg_start]
            v_osm = nid
            if u_osm == v_osm and (i - seg_start) == 1:
                seg_start = i
                continue

            kept_osm_nodes.add(u_osm)
            kept_osm_nodes.add(v_osm)

            # Sum geodesic distance along the segment and gather intermediate shape points
            dist_m = 0.0
            prev_lat_e7, prev_lon_e7 = nodes_e7[u_osm]
            geom_pts: list[tuple[int, int]] = []
            for k in range(seg_start + 1, i + 1):
                cur_lat_e7, cur_lon_e7 = nodes_e7[nids[k]]
                dist_m += haversine_m(
                    prev_lat_e7 / 1e7, prev_lon_e7 / 1e7, cur_lat_e7 / 1e7, cur_lon_e7 / 1e7
                )
                if k < i:
                    geom_pts.append((cur_lon_e7, cur_lat_e7))
                prev_lat_e7, prev_lon_e7 = cur_lat_e7, cur_lon_e7

            dist_dm = max(1, min(0xFFFFFF, int(round(dist_m * 10.0))))

            if fwd_dir:
                fwd_spd = speed_kph if fwd_dir == 1 else 0
                raw_edges[u_osm].append(
                    (v_osm, ((fwd_spd & 0xFF) << 24) | dist_dm, geom_pts, name_idx, ca)
                )
            if rev_dir:
                rev_spd = speed_kph if rev_dir == 1 else 0
                rev_pts = list(reversed(geom_pts)) if geom_pts else []
                rev_ca = ca | (GEOM_REVERSED_BIT if (fwd_dir == 1 and rev_dir == 2 and geom_pts) else 0)
                raw_edges[v_osm].append(
                    (u_osm, ((rev_spd & 0xFF) << 24) | dist_dm, rev_pts, name_idx, rev_ca)
                )

            if display_name:
                u_lat, u_lon = nodes_e7[u_osm]
                v_lat, v_lon = nodes_e7[v_osm]
                mid_lat = (u_lat + v_lat) // 2
                mid_lon = (u_lon + v_lon) // 2
                acc = street_coords_accum.get(display_name)
                if acc is None:
                    street_coords_accum[display_name] = (mid_lat, mid_lon, 1, cls)
                else:
                    street_coords_accum[display_name] = (
                        acc[0] + mid_lat,
                        acc[1] + mid_lon,
                        acc[2] + 1,
                        min(acc[3], cls),
                    )
                node_street_names[u_osm].add(display_name)
                node_street_names[v_osm].add(display_name)

            seg_start = i

    # Partition kept vertices into global 0.1° x 0.1° spatial cells
    cells_nodes: dict[tuple[int, int], list[int]] = defaultdict(list)
    min_lat_e7 = 900_000_000
    max_lat_e7 = -900_000_000
    min_lon_e7 = 1_800_000_000
    max_lon_e7 = -1_800_000_000

    for osm_id in kept_osm_nodes:
        lat_e7, lon_e7 = nodes_e7[osm_id]
        if lat_e7 < min_lat_e7:
            min_lat_e7 = lat_e7
        if lat_e7 > max_lat_e7:
            max_lat_e7 = lat_e7
        if lon_e7 < min_lon_e7:
            min_lon_e7 = lon_e7
        if lon_e7 > max_lon_e7:
            max_lon_e7 = lon_e7
        ck = cell_key_for_e7(lat_e7, lon_e7, cell_scale)
        cells_nodes[ck].append(osm_id)

    sorted_cell_keys = sorted(cells_nodes.keys())
    osm_to_global: dict[int, int] = {}
    cell_meta: list[tuple[int, int, int, int]] = []  # (latIdx, lonIdx, baseNode, nodeCount)
    next_global = 0
    for ck in sorted_cell_keys:
        nlist = cells_nodes[ck]
        # Deterministic ordering within cell by (latE7, lonE7, osm_id)
        nlist.sort(key=lambda nid: (nodes_e7[nid][0], nodes_e7[nid][1], nid))
        base = next_global
        for nid in nlist:
            osm_to_global[nid] = next_global
            next_global += 1
        cell_meta.append((ck[0], ck[1], base, len(nlist)))

    # Group turn restrictions by via-node's cell
    turns_by_cell: dict[int, list[tuple[int, int, int, int]]] = defaultdict(list)
    if turn_restrictions:
        cell_key_to_cid = {ck: i for i, ck in enumerate(sorted_cell_keys)}
        for tr in turn_restrictions:
            gf = osm_to_global.get(tr.from_node)
            gv = osm_to_global.get(tr.via_node)
            gt = osm_to_global.get(tr.to_node)
            if gf is None or gv is None or gt is None:
                continue
            v_lat, v_lon = nodes_e7[tr.via_node]
            cid = cell_key_to_cid.get(cell_key_for_e7(v_lat, v_lon, cell_scale))
            if cid is not None:
                turns_by_cell[cid].append((tr.flags, gf, gv, gt))

    # Build SZRC v2 cell binaries & collect counts for SZCI v3 header/directory
    cell_bins: dict[int, bytes] = {}
    cell_dir_entries: list[tuple[int, int, int, int, int, int]] = []
    total_edges = 0

    for cid, (la, lo, base_node, node_count) in enumerate(cell_meta):
        nlist = cells_nodes[(la, lo)]
        nodes_scaled = array("i")
        cell_adj = array("I")
        edges_arr = array("I")
        geom_offsets = array("I", [0])
        geom_blob = bytearray()
        edge_count = 0
        geom_count = 0

        for osm_id in nlist:
            lat_e7, lon_e7 = nodes_e7[osm_id]
            nodes_scaled.append(lat_e7)
            nodes_scaled.append(lon_e7)
            cell_adj.append(edge_count)
            for dst_osm, speed_dist, geom_pts, name_idx, ca in raw_edges.get(osm_id, ()):
                dst_global = osm_to_global.get(dst_osm)
                if dst_global is None:
                    continue
                if geom_pts:
                    enc = encode_geom_points(geom_pts)
                    geom_idx = geom_count
                    geom_blob.extend(enc)
                    geom_offsets.append(len(geom_blob))
                    geom_count += 1
                else:
                    geom_idx = NO_GEOM
                edges_arr.append(dst_global)
                edges_arr.append(speed_dist)
                edges_arr.append(geom_idx)
                edges_arr.append(name_idx)
                edges_arr.append(ca)
                edge_count += 1

        cell_adj.append(edge_count)
        total_edges += edge_count
        cell_dir_entries.append((la, lo, base_node, node_count, edge_count, geom_count))

        # Assemble SZRC v2 binary
        buf = bytearray(
            struct.pack(
                "<4sIIIIII",
                SZRC_MAGIC,
                SZRC_VERSION,
                cid,
                node_count,
                edge_count,
                geom_count,
                len(geom_blob),
            )
        )
        buf.extend(nodes_scaled.tobytes())
        buf.extend(cell_adj.tobytes())
        buf.extend(edges_arr.tobytes())
        buf.extend(geom_offsets.tobytes())
        buf.extend(geom_blob)

        # Optional SZTR v1 turn restriction trailer
        cturns = turns_by_cell.get(cid)
        if cturns:
            r = len(cturns)
            offs = array("I", [0])
            flags_b = bytearray()
            pool = array("I")
            for fl, gf, gv, gt in cturns:
                pool.append(gf)
                pool.append(gv)
                pool.append(gt)
                offs.append(len(pool))
                flags_b.append(fl & 0xFF)
            pad_len = (4 - (r % 4)) % 4
            buf.extend(struct.pack("<4sIII", SZTR_MAGIC, SZTR_VERSION, r, len(pool)))
            buf.extend(offs.tobytes())
            buf.extend(flags_b)
            if pad_len:
                buf.extend(b"\x00" * pad_len)
            buf.extend(pool.tobytes())

        cell_bins[cid] = bytes(buf)

    # Assemble SZCI v3 index binary
    name_offsets = array("I", [0])
    names_blob = bytearray()
    for nm in names_list:
        names_blob.extend(nm.encode("utf-8"))
        name_offsets.append(len(names_blob))

    idx_buf = bytearray(
        struct.pack(
            "<4sIIIIIIi",
            SZCI_MAGIC,
            SZCI_VERSION,
            next_global,
            total_edges,
            len(names_list),
            len(names_blob),
            len(cell_dir_entries),
            cell_scale,
        )
    )
    for la, lo, base_node, nc, ec, gc in cell_dir_entries:
        idx_buf.extend(struct.pack("<iiIIII", la, lo, base_node, nc, ec, gc))
    idx_buf.extend(name_offsets.tobytes())
    idx_buf.extend(names_blob)

    # Build compact prefix-sharded street & intersection lookup shards
    shards: dict[str, list[list[Any]]] = defaultdict(list)

    def _prefix2(label: str) -> str:
        clean = _PREFIX_CLEAN_RE.sub("", label.lower())
        if len(clean) >= 2:
            return clean[:2]
        if len(clean) == 1:
            return clean + "_"
        return "__"

    for sname, (slat, slon, cnt, min_cls) in sorted(street_coords_accum.items()):
        shards[_prefix2(sname)].append([sname, slat // cnt, slon // cnt, min_cls, 0])

    # Named intersections (cap per-pair deduplication to keep shards compact)
    seen_intersections: set[tuple[str, str]] = set()
    intersection_count = 0
    for osm_id, snames in node_street_names.items():
        if len(snames) < 2:
            continue
        sorted_sn = sorted(snames)
        a_name, b_name = sorted_sn[0], sorted_sn[1]
        pair = (a_name, b_name)
        if pair in seen_intersections:
            continue
        seen_intersections.add(pair)
        lat_e7, lon_e7 = nodes_e7[osm_id]
        label = f"{a_name} & {b_name}"
        shards[_prefix2(a_name)].append([label, lat_e7, lon_e7, 0, 1])
        intersection_count += 1

    street_shards_json: dict[str, bytes] = {}
    shard_counts: dict[str, int] = {}
    for pfx in sorted(shards.keys()):
        entries = shards[pfx]
        shard_counts[pfx] = len(entries)
        street_shards_json[pfx] = json.dumps(entries, separators=(",", ":")).encode("utf-8")

    streets_index_payload = {
        "schema": "nosignalmaps.routing-streets.v1",
        "streetCount": len(street_coords_accum),
        "intersectionCount": intersection_count,
        "shardPrefixLength": 2,
        "shards": shard_counts,
    }
    streets_index_json = json.dumps(streets_index_payload, separators=(",", ":")).encode("utf-8")

    if min_lat_e7 <= max_lat_e7 and min_lon_e7 <= max_lon_e7:
        bounds = [
            round(min_lon_e7 / 1e7, 6),
            round(min_lat_e7 / 1e7, 6),
            round(max_lon_e7 / 1e7, 6),
            round(max_lat_e7 / 1e7, 6),
        ]
    elif bounds_fallback is not None:
        bounds = [round(v, 6) for v in bounds_fallback]
    else:
        bounds = [-180.0, -85.0, 180.0, 85.0]

    return CompiledSzciArtifacts(
        index_bin=bytes(idx_buf),
        cell_bins=cell_bins,
        streets_index_json=streets_index_json,
        street_shards_json=street_shards_json,
        num_nodes=next_global,
        num_edges=total_edges,
        num_names=len(names_list),
        num_cells=len(cell_dir_entries),
        street_count=len(street_coords_accum),
        intersection_count=intersection_count,
        bounds=bounds,
    )


class _ZimBytesItem(Item):
    def __init__(
        self,
        path: str,
        data: bytes,
        mimetype: str,
        *,
        title: str = "",
        front: bool = False,
        compress: bool = True,
    ) -> None:
        super().__init__()
        self._path = path
        self._data = data
        self._mimetype = mimetype
        self._title = title
        self._front = front
        self._compress = compress

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> Any:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return {
            Hint.FRONT_ARTICLE: 1 if self._front else 0,
            Hint.COMPRESS: 1 if self._compress else 0,
        }


def pack_szci_artifacts_to_zim(
    artifacts: CompiledSzciArtifacts,
    output_zim_path: Path,
    *,
    zim_name: str,
    title: str,
    region: str,
    bounds: Sequence[float] | None = None,
    version_tag: str = "2026-12",
    build_date: str | None = None,
    arterial_only: bool = False,
    compression: Compression = Compression.zstd,
) -> dict[str, Any]:
    """Pack `CompiledSzciArtifacts` into a clean `nosignal_routing_*.zim` archive."""
    output_zim_path = Path(output_zim_path)
    output_zim_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zim = output_zim_path.with_name(f".{output_zim_path.name}.tmp")
    if tmp_zim.exists():
        tmp_zim.unlink()

    iso_date = build_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    resolved_bounds = [round(float(v), 6) for v in (bounds or artifacts.bounds)]
    center = [
        round((resolved_bounds[0] + resolved_bounds[2]) / 2.0, 5),
        round((resolved_bounds[1] + resolved_bounds[3]) / 2.0, 5),
    ]
    modes = ["drive"] if arterial_only else ["drive", "walk", "bike"]
    desc = (
        f"Offline OSM SZCI v3 spatial routing graph ({', '.join(modes)}) for {title} "
        f"({artifacts.num_nodes:,} nodes, {artifacts.num_edges:,} edges, {artifacts.num_cells:,} cells, ODbL 1.0)."
    )

    map_config: dict[str, Any] = {
        "schema": "nosignalmaps.routing-szci.v3",
        "layerKind": "routing",
        "layerType": "routing",
        "project": "routing",
        "region": region,
        "title": title,
        "description": desc,
        "bounds": resolved_bounds,
        "center": center,
        "dataOnly": True,
        "hasRouting": True,
        "routingFormat": "SZCI-v3",
        "routingModes": modes,
        "arterialBackbone": arterial_only,
        "cellScale": DEFAULT_CELL_SCALE,
        "numNodes": artifacts.num_nodes,
        "numEdges": artifacts.num_edges,
        "numCells": artifacts.num_cells,
        "streetCount": artifacts.street_count,
        "intersectionCount": artifacts.intersection_count,
        "versionTag": version_tag,
        "buildDate": iso_date,
        "generator": "nosignalmaps-routing-szci/1.0",
        "license": ROUTING_LICENSE,
        "attribution": ROUTING_ATTRIBUTION,
        "sources": {
            "routingIndex": "routing-data/graph-cells-index.bin",
            "routingCellTemplate": "routing-data/graph-cell-{cellId}.bin",
            "streetsIndex": "routing-data/streets-index.json",
        },
    }

    stub_html = build_data_only_stub_html(
        "routing",
        title,
        region,
        resolved_bounds,
        extra_summary=f"SZCI v3 Spatial Routing ({', '.join(modes)}) · {ROUTING_ATTRIBUTION}",
    )

    compress_items = compression != Compression.none
    try:
        with (
            Creator(tmp_zim)
            .config_compression(compression)
            .config_clustersize(2 * 1024 * 1024)
            .config_indexing(False, "eng") as creator
        ):
            creator.set_mainpath("index.html")
            creator.add_metadata("Name", zim_name)
            creator.add_metadata("Title", title[:60])
            creator.add_metadata("Description", desc[:120])
            creator.add_metadata("Language", "eng")
            creator.add_metadata("Date", iso_date)
            creator.add_metadata("Creator", "OpenStreetMap contributors")
            creator.add_metadata("Publisher", "NoSignalMaps")
            creator.add_metadata("License", ROUTING_LICENSE)
            creator.add_metadata("Scraper", "nosignalmaps-routing-szci/1.0")
            creator.add_metadata("Tags", "maps;osm;routing;szci;offline;_pictures:no;_ftindex:no")
            try:
                creator.add_illustration(48, generate_illustration_48x48())
            except Exception:
                pass

            creator.add_item(
                _ZimBytesItem(
                    "index.html",
                    stub_html.encode("utf-8"),
                    "text/html",
                    title=title,
                    front=True,
                    compress=compress_items,
                )
            )
            creator.add_item(
                _ZimBytesItem(
                    "map-config.json",
                    json.dumps(map_config, indent=2).encode("utf-8"),
                    "application/json",
                    compress=compress_items,
                )
            )
            creator.add_item(
                _ZimBytesItem(
                    "routing-data/graph-cells-index.bin",
                    artifacts.index_bin,
                    "application/octet-stream",
                    compress=compress_items,
                )
            )
            for cid in sorted(artifacts.cell_bins.keys()):
                creator.add_item(
                    _ZimBytesItem(
                        f"routing-data/graph-cell-{cid:05d}.bin",
                        artifacts.cell_bins[cid],
                        "application/octet-stream",
                        compress=compress_items,
                    )
                )
            creator.add_item(
                _ZimBytesItem(
                    "routing-data/streets-index.json",
                    artifacts.streets_index_json,
                    "application/json",
                    compress=compress_items,
                )
            )
            for pfx, shard_bytes in sorted(artifacts.street_shards_json.items()):
                creator.add_item(
                    _ZimBytesItem(
                        f"routing-data/streets-shard-{pfx}.json",
                        shard_bytes,
                        "application/json",
                        compress=compress_items,
                    )
                )
    except Exception:
        tmp_zim.unlink(missing_ok=True)
        raise

    os.replace(tmp_zim, output_zim_path)
    return {
        "zim_path": str(output_zim_path),
        "zim_size_bytes": output_zim_path.stat().st_size,
        "region": region,
        "title": title,
        "layer_kind": "routing",
        "bounds": resolved_bounds,
        "num_nodes": artifacts.num_nodes,
        "num_edges": artifacts.num_edges,
        "num_cells": artifacts.num_cells,
        "num_names": artifacts.num_names,
        "street_count": artifacts.street_count,
        "intersection_count": artifacts.intersection_count,
        "arterial_backbone": arterial_only,
    }


# ---------------------------------------------------------------------------
# Fast C++ libosmium (`pyosmium`) 2-Pass Streaming PBF Extractor
# ---------------------------------------------------------------------------


def extract_osm_pbf_graph(
    pbf_path: Path,
    *,
    arterial_only: bool = False,
    bounds: tuple[float, float, float, float] | None = None,
) -> tuple[dict[int, tuple[int, int]], list[RawOsmWay], list[RawTurnRestriction]]:
    """Stream-extract routable ways, junction coordinates, and turn restrictions from `.osm.pbf`."""
    import osmium  # type: ignore[import-not-found]

    pbf_path = Path(pbf_path)
    if not pbf_path.is_file():
        raise FileNotFoundError(f"OSM PBF not found: {pbf_path}")

    allowed_highways = ARTERIAL_HIGHWAY_TYPES if arterial_only else frozenset(HIGHWAY_CLASS_ORDINAL.keys())

    ways: list[RawOsmWay] = []
    needed_nodes: set[int] = set()
    raw_rel_turns: list[tuple[int, int, int, int]] = []  # (from_way, via_node, to_way, flags)
    way_nodes_by_id: dict[int, tuple[int, ...]] = {}

    class _Pass1Handler(osmium.SimpleHandler):
        def way(self, w: Any) -> None:
            hw = w.tags.get("highway")
            if hw not in allowed_highways:
                return
            if len(w.nodes) < 2:
                return
            nids = tuple(int(n.ref) for n in w.nodes)
            raw_w = RawOsmWay(
                way_id=int(w.id),
                node_ids=nids,
                highway=hw,
                name=w.tags.get("name", ""),
                ref=w.tags.get("ref", ""),
                oneway=w.tags.get("oneway", ""),
                maxspeed=w.tags.get("maxspeed", ""),
                surface=w.tags.get("surface", ""),
                access=w.tags.get("access", ""),
                motor_vehicle=w.tags.get("motor_vehicle", w.tags.get("vehicle", "")),
                foot=w.tags.get("foot", ""),
                bicycle=w.tags.get("bicycle", ""),
                junction=w.tags.get("junction", ""),
                sidewalk=w.tags.get("sidewalk", ""),
            )
            if classify_way_access(raw_w) is None:
                return
            ways.append(raw_w)
            way_nodes_by_id[raw_w.way_id] = nids
            needed_nodes.update(nids)

        def relation(self, r: Any) -> None:
            if r.tags.get("type") != "restriction":
                return
            restr = r.tags.get("restriction", "")
            if not (restr.startswith("no_") or restr.startswith("only_")):
                return
            from_w: int | None = None
            to_w: int | None = None
            via_n: int | None = None
            for m in r.members:
                if m.role == "from" and m.type == "w":
                    from_w = int(m.ref)
                elif m.role == "to" and m.type == "w":
                    to_w = int(m.ref)
                elif m.role == "via" and m.type == "n":
                    via_n = int(m.ref)
            if from_w is not None and to_w is not None and via_n is not None:
                flags = (TURN_ONLY_BIT if restr.startswith("only_") else 0) | TURN_CAR_BIT
                if r.tags.get("except", "").lower() != "bicycle":
                    flags |= TURN_BIKE_BIT
                raw_rel_turns.append((from_w, via_n, to_w, flags))

    _Pass1Handler().apply_file(str(pbf_path), locations=False)

    # Resolve turn restriction relations to (from_node, via_node, to_node)
    turn_restrictions: list[RawTurnRestriction] = []
    for from_w, via_n, to_w, flags in raw_rel_turns:
        fnodes = way_nodes_by_id.get(from_w)
        tnodes = way_nodes_by_id.get(to_w)
        if not fnodes or not tnodes:
            continue
        if via_n not in fnodes or via_n not in tnodes:
            continue
        f_idx = fnodes.index(via_n)
        t_idx = tnodes.index(via_n)
        from_adj = fnodes[f_idx - 1] if f_idx > 0 else (fnodes[1] if len(fnodes) > 1 else None)
        to_adj = tnodes[t_idx + 1] if t_idx + 1 < len(tnodes) else (tnodes[t_idx - 1] if t_idx > 0 else None)
        if from_adj is not None and to_adj is not None and from_adj != via_n and to_adj != via_n:
            turn_restrictions.append(RawTurnRestriction(from_adj, via_n, to_adj, flags))

    way_nodes_by_id.clear()

    # Pass 2: stream node locations ONLY for needed_nodes (low RAM!)
    nodes_e7: dict[int, tuple[int, int]] = {}
    b_w = int(round(bounds[0] * 1e7)) if bounds is not None else None
    b_s = int(round(bounds[1] * 1e7)) if bounds is not None else None
    b_e = int(round(bounds[2] * 1e7)) if bounds is not None else None
    b_n = int(round(bounds[3] * 1e7)) if bounds is not None else None

    class _Pass2Nodes(osmium.SimpleHandler):
        def node(self, n: Any) -> None:
            nid = int(n.id)
            if nid not in needed_nodes:
                return
            if not n.location.valid():
                return
            lat_e7 = int(round(n.location.lat * 1e7))
            lon_e7 = int(round(n.location.lon * 1e7))
            if b_w is not None and (lon_e7 < b_w or lon_e7 > b_e or lat_e7 < b_s or lat_e7 > b_n):
                return
            nodes_e7[nid] = (lat_e7, lon_e7)

    _Pass2Nodes().apply_file(str(pbf_path), locations=False)
    return nodes_e7, ways, turn_restrictions


# ---------------------------------------------------------------------------
# SZCI v3 / SZRC v2 Reader & Multi-Archive Border-Stitching Router
# ---------------------------------------------------------------------------


@dataclass
class ParsedSzciIndex:
    archive_id: str
    version: int
    num_nodes: int
    num_edges: int
    num_names: int
    num_cells: int
    cell_scale: int
    cell_lat_idx: list[int]
    cell_lon_idx: list[int]
    cell_base_node: list[int]
    cell_node_count: list[int]
    cell_edge_count: list[int]
    cell_geom_count: list[int]
    name_offsets: array
    names_blob: bytes
    cell_key_to_id: dict[tuple[int, int], int] = field(default_factory=dict)

    def get_name(self, idx: int) -> str:
        if idx <= 0 or idx >= self.num_names:
            return ""
        s = self.name_offsets[idx]
        e = self.name_offsets[idx + 1]
        return self.names_blob[s:e].decode("utf-8", errors="replace") if e > s else ""

    def cell_for_node(self, global_node: int) -> int:
        lo, hi = 0, self.num_cells
        bases = self.cell_base_node
        while lo < hi:
            mid = (lo + hi) >> 1
            if bases[mid] <= global_node:
                lo = mid + 1
            else:
                hi = mid
        cid = lo - 1
        if cid >= 0 and global_node < bases[cid] + self.cell_node_count[cid]:
            return cid
        return -1


@dataclass
class ParsedSzrcCell:
    cell_id: int
    base_node: int
    node_count: int
    edge_count: int
    geom_count: int
    nodes_scaled: array  # i32 pairs [latE7, lonE7]
    cell_adj: array  # u32 [node_count + 1]
    edges: array  # u32 [edge_count * 5]
    geom_offsets: array  # u32 [geom_count + 1]
    geom_blob: bytes
    coord_to_local: dict[int, int]  # coord_key_e7 -> local_idx


def parse_szci_v3_index(buf: bytes, archive_id: str = "") -> ParsedSzciIndex:
    if len(buf) < 32 or buf[:4] != SZCI_MAGIC:
        raise ValueError("Invalid SZCI magic")
    version, num_nodes, num_edges, num_names, names_bytes, num_cells, cell_scale = struct.unpack_from(
        "<IIIIIIi", buf, 4
    )
    if version != 3:
        raise ValueError(f"Expected SZCI v3, got v{version}")
    off = 32
    la_list: list[int] = []
    lo_list: list[int] = []
    bn_list: list[int] = []
    nc_list: list[int] = []
    ec_list: list[int] = []
    gc_list: list[int] = []
    key_to_id: dict[tuple[int, int], int] = {}
    for cid in range(num_cells):
        la, lo, bn, nc, ec, gc = struct.unpack_from("<iiIIII", buf, off)
        off += 24
        la_list.append(la)
        lo_list.append(lo)
        bn_list.append(bn)
        nc_list.append(nc)
        ec_list.append(ec)
        gc_list.append(gc)
        key_to_id[(la, lo)] = cid
    name_offsets = array("I")
    no_len = (num_names + 1) * 4
    name_offsets.frombytes(buf[off : off + no_len])
    off += no_len
    names_blob = buf[off : off + names_bytes]
    return ParsedSzciIndex(
        archive_id=archive_id,
        version=version,
        num_nodes=num_nodes,
        num_edges=num_edges,
        num_names=num_names,
        num_cells=num_cells,
        cell_scale=cell_scale,
        cell_lat_idx=la_list,
        cell_lon_idx=lo_list,
        cell_base_node=bn_list,
        cell_node_count=nc_list,
        cell_edge_count=ec_list,
        cell_geom_count=gc_list,
        name_offsets=name_offsets,
        names_blob=names_blob,
        cell_key_to_id=key_to_id,
    )


def parse_szrc_v2_cell(index: ParsedSzciIndex, cid: int, buf: bytes) -> ParsedSzrcCell:
    if len(buf) < 28 or buf[:4] != SZRC_MAGIC:
        raise ValueError("Invalid SZRC magic")
    version, cell_id, node_count, edge_count, geom_count, geom_bytes = struct.unpack_from("<IIIIII", buf, 4)
    if version != 2:
        raise ValueError(f"Expected SZRC v2, got v{version}")
    off = 28
    nodes_scaled = array("i")
    ns_bytes = node_count * 8
    nodes_scaled.frombytes(buf[off : off + ns_bytes])
    off += ns_bytes

    cell_adj = array("I")
    adj_bytes = (node_count + 1) * 4
    cell_adj.frombytes(buf[off : off + adj_bytes])
    off += adj_bytes

    edges = array("I")
    edge_bytes = edge_count * 20
    edges.frombytes(buf[off : off + edge_bytes])
    off += edge_bytes

    geom_offsets = array("I")
    go_bytes = (geom_count + 1) * 4
    geom_offsets.frombytes(buf[off : off + go_bytes])
    off += go_bytes

    geom_blob = buf[off : off + geom_bytes]
    coord_to_local: dict[int, int] = {}
    for li in range(node_count):
        ck = coord_key_e7(nodes_scaled[li * 2], nodes_scaled[li * 2 + 1])
        coord_to_local[ck] = li

    return ParsedSzrcCell(
        cell_id=cell_id,
        base_node=index.cell_base_node[cid],
        node_count=node_count,
        edge_count=edge_count,
        geom_count=geom_count,
        nodes_scaled=nodes_scaled,
        cell_adj=cell_adj,
        edges=edges,
        geom_offsets=geom_offsets,
        geom_blob=geom_blob,
        coord_to_local=coord_to_local,
    )


@dataclass
class RouteResult:
    distance_m: float
    duration_s: float
    coords: list[tuple[float, float]]
    roads: list[str]
    archives_used: list[str]
    pops: int


class MultiArchiveSzciRouter:
    """Multi-pack `SZCI v3` spatial router that seamlessly stitches neighboring states & `us_highways`.

    Never overwrites shared border cells: every global `(latIdx, lonIdx)` maps to ALL mounted
    archives covering that cell, and node expansions merge outgoing edges across all archives
    sharing the exact quantized coordinate `(latE7, lonE7)`.
    """

    def __init__(self, zim_paths: Sequence[Path], *, max_cached_cells: int = 512) -> None:
        if not zim_paths:
            raise ValueError("At least one routing ZIM path is required.")
        self._archives: list[Archive] = []
        self._indices: list[ParsedSzciIndex] = []
        self._archive_ids: list[str] = []
        self._cell_cache: OrderedDict[tuple[int, int], ParsedSzrcCell] = OrderedDict()
        self._max_cached_cells = max_cached_cells
        self._spatial_cells: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)

        for a_idx, p in enumerate(zim_paths):
            p = Path(p)
            arc = Archive(str(p))
            idx_bytes = bytes(arc.get_entry_by_path("routing-data/graph-cells-index.bin").get_item().content)
            idx = parse_szci_v3_index(idx_bytes, archive_id=p.stem)
            self._archives.append(arc)
            self._indices.append(idx)
            self._archive_ids.append(p.stem)
            for ck, cid in idx.cell_key_to_id.items():
                self._spatial_cells[ck].append((a_idx, cid))

    @property
    def archive_ids(self) -> list[str]:
        return list(self._archive_ids)

    @property
    def shared_border_cells(self) -> int:
        return sum(1 for v in self._spatial_cells.values() if len(v) > 1)

    def _get_cell(self, archive_idx: int, cid: int) -> ParsedSzrcCell:
        key = (archive_idx, cid)
        cached = self._cell_cache.get(key)
        if cached is not None:
            self._cell_cache.move_to_end(key)
            return cached
        raw = bytes(
            self._archives[archive_idx]
            .get_entry_by_path(f"routing-data/graph-cell-{cid:05d}.bin")
            .get_item()
            .content
        )
        cell = parse_szrc_v2_cell(self._indices[archive_idx], cid, raw)
        self._cell_cache[key] = cell
        while len(self._cell_cache) > self._max_cached_cells:
            self._cell_cache.popitem(last=False)
        return cell

    def _node_coords_e7(self, archive_idx: int, global_node: int) -> tuple[int, int]:
        idx = self._indices[archive_idx]
        cid = idx.cell_for_node(global_node)
        cell = self._get_cell(archive_idx, cid)
        local = global_node - cell.base_node
        return (cell.nodes_scaled[local * 2], cell.nodes_scaled[local * 2 + 1])

    def merged_edges_at(
        self,
        lat_e7: int,
        lon_e7: int,
        *,
        travel: str = "drive",
        highway_only: bool = False,
    ) -> list[tuple[int, int, int, int, int, int, int, str]]:
        """Return deduplicated outgoing edges across ALL mounted packs at `(lat_e7, lon_e7)`.

        Each tuple: `(dst_lat_e7, dst_lon_e7, speed_dist, ca, archive_idx, cid, geom_local, road_name)`.
        """
        ck = cell_key_for_e7(lat_e7, lon_e7, DEFAULT_CELL_SCALE)
        target_ckey = coord_key_e7(lat_e7, lon_e7)
        out: list[tuple[int, int, int, int, int, int, int, str]] = []
        seen: set[tuple[int, int, int, int]] = set()

        for a_idx, cid in self._spatial_cells.get(ck, ()):
            cell = self._get_cell(a_idx, cid)
            li = cell.coord_to_local.get(target_ckey)
            if li is None:
                continue
            start_e = cell.cell_adj[li]
            end_e = cell.cell_adj[li + 1]
            idx = self._indices[a_idx]
            edges = cell.edges
            for ei in range(start_e, end_e):
                b = ei * 5
                ca = edges[b + 4]
                if highway_only and not is_highway_class(ca):
                    continue
                speed_dist = edges[b + 1]
                cost, _ = edge_cost_for_mode(travel, speed_dist, ca)
                if cost < 0.0:
                    continue
                dst_global = edges[b]
                dlat, dlon = self._node_coords_e7(a_idx, dst_global)
                dedup_key = (dlat, dlon, speed_dist, ca & 0x1F)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                out.append(
                    (
                        dlat,
                        dlon,
                        speed_dist,
                        ca,
                        a_idx,
                        cid,
                        edges[b + 2],
                        idx.get_name(edges[b + 3]),
                    )
                )
        return out

    def snap_nearest(
        self,
        lat: float,
        lon: float,
        *,
        travel: str = "drive",
        is_dest: bool = False,
        max_radius_m: float = 25_000.0,
    ) -> tuple[int, int] | None:
        lat_e7 = int(round(lat * 1e7))
        lon_e7 = int(round(lon * 1e7))
        la0, lo0 = cell_key_for_e7(lat_e7, lon_e7, DEFAULT_CELL_SCALE)

        best_d = max_radius_m
        best_coord: tuple[int, int] | None = None
        for radius in (0, 1, 2):
            for dla in range(-radius, radius + 1):
                for dlo in range(-radius, radius + 1):
                    if radius > 0 and max(abs(dla), abs(dlo)) < radius:
                        continue
                    for a_idx, cid in self._spatial_cells.get((la0 + dla, lo0 + dlo), ()):
                        cell = self._get_cell(a_idx, cid)
                        ns = cell.nodes_scaled
                        adj = cell.cell_adj
                        edges = cell.edges
                        for li in range(cell.node_count):
                            # Origin requires an outgoing usable edge; destination also allows
                            # arrival at one-way dead ends (motor-class edge with speed=0 or incoming edge).
                            usable = False
                            for ei in range(adj[li], adj[li + 1]):
                                sd = edges[ei * 5 + 1]
                                ca = edges[ei * 5 + 4]
                                c, _ = edge_cost_for_mode(travel, sd, ca)
                                if c >= 0.0 or (is_dest and travel == "drive" and not is_no_motor(ca)):
                                    usable = True
                                    break
                            if not usable and is_dest and adj[li] == adj[li + 1]:
                                # Pure sink node (e.g. oneway motorway endpoint with no reverse walk/bike edge)
                                usable = True
                            if not usable:
                                continue
                            nlat = ns[li * 2]
                            nlon = ns[li * 2 + 1]
                            d = haversine_m(lat, lon, nlat / 1e7, nlon / 1e7)
                            if d < best_d:
                                best_d = d
                                best_coord = (nlat, nlon)
            if best_coord is not None:
                return best_coord
        return best_coord

    def _find_nearest_highway_coord(
        self,
        seed: tuple[int, int],
        *,
        travel: str = "drive",
        max_pops: int = 8000,
    ) -> tuple[int, int] | None:
        visited: set[tuple[int, int]] = {seed}
        q: list[tuple[int, int]] = [seed]
        head = 0
        while head < len(q) and head < max_pops:
            cur = q[head]
            head += 1
            edges = self.merged_edges_at(cur[0], cur[1], travel=travel, highway_only=False)
            for _, _, _, ca, _, _, _, _ in edges:
                if is_highway_class(ca):
                    return cur
            for dlat, dlon, _, _, _, _, _, _ in edges:
                nxt = (dlat, dlon)
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        return None

    def _astar(
        self,
        start: tuple[int, int],
        end: tuple[int, int],
        *,
        travel: str = "drive",
        highway_only: bool = False,
        greedy_weight: float = 1.0,
        pop_limit: int = 250_000,
    ) -> RouteResult | None:
        if start == end:
            return RouteResult(
                distance_m=0.0,
                duration_s=0.0,
                coords=[(start[1] / 1e7, start[0] / 1e7)],
                roads=[],
                archives_used=[],
                pops=0,
            )
        heur_mps = (120.0 if travel == "drive" else (18.0 if travel == "bike" else 5.0)) / 3.6
        end_lat, end_lon = end[0] / 1e7, end[1] / 1e7
        g_cost: dict[tuple[int, int], float] = {start: 0.0}
        g_time: dict[tuple[int, int], float] = {start: 0.0}
        prev: dict[tuple[int, int], tuple[tuple[int, int], int, int, int, int, int, str]] = {}
        closed: set[tuple[int, int]] = set()
        h0 = (haversine_m(start[0] / 1e7, start[1] / 1e7, end_lat, end_lon) / heur_mps) * greedy_weight
        heap: list[tuple[float, tuple[int, int]]] = [(h0, start)]
        pops = 0

        while heap and pops < pop_limit:
            _, cur = heapq.heappop(heap)
            if cur in closed:
                continue
            closed.add(cur)
            pops += 1
            if cur == end:
                break
            cur_g = g_cost[cur]
            cur_t = g_time[cur]
            for dlat, dlon, speed_dist, ca, a_idx, cid, geom_local, road_name in self.merged_edges_at(
                cur[0], cur[1], travel=travel, highway_only=highway_only
            ):
                nxt = (dlat, dlon)
                if nxt in closed:
                    continue
                ecost, etime = edge_cost_for_mode(travel, speed_dist, ca)
                if ecost < 0.0:
                    continue
                ng = cur_g + ecost
                if ng < g_cost.get(nxt, math.inf):
                    g_cost[nxt] = ng
                    g_time[nxt] = cur_t + etime
                    prev[nxt] = (cur, speed_dist, ca, a_idx, cid, geom_local, road_name)
                    h = (haversine_m(dlat / 1e7, dlon / 1e7, end_lat, end_lon) / heur_mps) * greedy_weight
                    heapq.heappush(heap, (ng + h, nxt))

        if end not in prev:
            return None

        # Reconstruct path with decoded intermediate geometries & archives used
        segs: list[tuple[tuple[int, int], tuple[int, int], int, int, int, int, int, str]] = []
        node = end
        while node != start:
            src, speed_dist, ca, a_idx, cid, geom_local, road_name = prev[node]
            segs.append((src, node, speed_dist, ca, a_idx, cid, geom_local, road_name))
            node = src
        segs.reverse()

        coords: list[tuple[float, float]] = [(start[1] / 1e7, start[0] / 1e7)]
        roads: list[str] = []
        archives_used: list[str] = []
        total_dist = 0.0
        for src, dst, speed_dist, ca, a_idx, cid, geom_local, road_name in segs:
            total_dist += (speed_dist & 0xFFFFFF) / 10.0
            aid = self._archive_ids[a_idx]
            if aid not in archives_used:
                archives_used.append(aid)
            if road_name and (not roads or roads[-1] != road_name):
                roads.append(road_name)
            if geom_local != NO_GEOM:
                cell = self._get_cell(a_idx, cid)
                gs = cell.geom_offsets[geom_local]
                ge = cell.geom_offsets[geom_local + 1]
                pts = decode_geom_points(cell.geom_blob[gs:ge])
                if ca & GEOM_REVERSED_BIT:
                    pts.reverse()
                coords.extend(pts)
            coords.append((dst[1] / 1e7, dst[0] / 1e7))

        return RouteResult(
            distance_m=round(total_dist, 1),
            duration_s=round(g_time[end], 1),
            coords=coords,
            roads=roads,
            archives_used=archives_used,
            pops=pops,
        )

    def route(
        self,
        start_lat: float,
        start_lon: float,
        end_lat: float,
        end_lon: float,
        *,
        travel: str = "drive",
        two_phase_km: float = 80.0,
    ) -> RouteResult | None:
        src = self.snap_nearest(start_lat, start_lon, travel=travel, is_dest=False)
        dst = self.snap_nearest(end_lat, end_lon, travel=travel, is_dest=True)
        if src is None or dst is None:
            return None

        crow_km = haversine_m(src[0] / 1e7, src[1] / 1e7, dst[0] / 1e7, dst[1] / 1e7) / 1000.0
        if travel == "drive" and crow_km >= two_phase_km:
            hw_src = self._find_nearest_highway_coord(src, travel="drive")
            hw_dst = self._find_nearest_highway_coord(dst, travel="drive")
            if hw_src is not None and hw_dst is not None:
                leg_a = self._astar(src, hw_src, travel="drive", highway_only=False)
                leg_b = self._astar(hw_src, hw_dst, travel="drive", highway_only=True, greedy_weight=1.15)
                leg_c = self._astar(hw_dst, dst, travel="drive", highway_only=False)
                if leg_a is not None and leg_b is not None and leg_c is not None:
                    merged_coords = list(leg_a.coords)
                    for leg in (leg_b, leg_c):
                        merged_coords.extend(leg.coords[1:] if merged_coords else leg.coords)
                    merged_roads: list[str] = []
                    for leg in (leg_a, leg_b, leg_c):
                        for rn in leg.roads:
                            if not merged_roads or merged_roads[-1] != rn:
                                merged_roads.append(rn)
                    merged_archives: list[str] = []
                    for leg in (leg_a, leg_b, leg_c):
                        for aid in leg.archives_used:
                            if aid not in merged_archives:
                                merged_archives.append(aid)
                    return RouteResult(
                        distance_m=round(leg_a.distance_m + leg_b.distance_m + leg_c.distance_m, 1),
                        duration_s=round(leg_a.duration_s + leg_b.duration_s + leg_c.duration_s, 1),
                        coords=merged_coords,
                        roads=merged_roads,
                        archives_used=merged_archives,
                        pops=leg_a.pops + leg_b.pops + leg_c.pops,
                    )

        res = self._astar(src, dst, travel=travel, highway_only=False, greedy_weight=1.0)
        if res is not None:
            return res
        return self._astar(src, dst, travel=travel, highway_only=False, greedy_weight=1.35)
