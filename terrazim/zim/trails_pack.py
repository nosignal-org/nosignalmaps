"""Packer for optional sibling TerraZIM Hiking Trails & Fire Roads .zim archives."""

from __future__ import annotations

import html
import json
import math
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from libzim.writer import Compression, Creator, Hint, Item, StringProvider

from terrazim.config import DIST_DIR
from terrazim.fetch.trails import fetch_trails_and_fire_roads
from terrazim.regions import RegionSpec, get_region
from terrazim.zim.boundaries_pack import _extract_uncompressed_entry_ranges, _file_sha256
from terrazim.zim.pack import MAX_DESC_LEN, MAX_TITLE_LEN, generate_illustration_48x48
from terrazim.zim.viewer_pack import build_data_only_stub_html

_EARTH_RADIUS_M = 6_371_008.8


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    rlat1 = math.radians(lat1)
    rlat2 = math.radians(lat2)
    dlat = rlat2 - rlat1
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat * 0.5) ** 2 + math.cos(rlat1) * math.cos(rlat2) * (math.sin(dlon * 0.5) ** 2)
    return 2.0 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _sample_edge_elevation(
    dem_ds: Any,
    lon1: float,
    lat1: float,
    lon2: float,
    lat2: float,
    d_m: float,
) -> dict[str, float] | None:
    """Sample a rasterio DEM along an undirected segment to compute gain/loss/grade."""
    if dem_ds is None or d_m <= 0.0:
        return None
    steps = max(2, min(64, int(math.ceil(d_m / 30.0)) + 1))
    coords = [
        (lon1 + (lon2 - lon1) * (i / (steps - 1)), lat1 + (lat2 - lat1) * (i / (steps - 1)))
        for i in range(steps)
    ]
    elevs: list[float] = []
    nodata = dem_ds.nodata
    for val_arr in dem_ds.sample(coords):
        v = float(val_arr[0])
        if not math.isfinite(v) or (nodata is not None and v == float(nodata)):
            continue
        elevs.append(v)
    if len(elevs) < 2:
        return None
    gain = 0.0
    loss = 0.0
    max_grade = 0.0
    step_d = max(1.0, d_m / (len(elevs) - 1))
    for i in range(len(elevs) - 1):
        dz = elevs[i + 1] - elevs[i]
        if dz > 0:
            gain += dz
        else:
            loss += abs(dz)
        grade_pct = abs(dz) / step_d * 100.0
        if grade_pct > max_grade:
            max_grade = grade_pct
    return {
        "gain_m": round(gain, 2),
        "loss_m": round(loss, 2),
        "max_grade_pct": round(max_grade, 1),
        "min_elev_m": round(min(elevs), 2),
        "max_elev_m": round(max(elevs), 2),
    }


def build_trails_graph(
    fc: dict[str, Any],
    *,
    snap_tolerance_m: float = 20.0,
    dem_path: Path | None = None,
) -> dict[str, Any]:
    """Build a precomputed `terrazim.trails-graph.v1` routing graph with endpoint snapping.

    Snaps trail/road endpoints within `snap_tolerance_m` (default 20 m) and splits
    crossing/T-junction segments whose interior lies within `snap_tolerance_m` of an endpoint.
    """
    tol_m = max(0.0, float(snap_tolerance_m))
    features = fc.get("features") or []

    chains: list[tuple[list[tuple[float, float]], str, str]] = []
    lat_sum = 0.0
    pt_count = 0
    for feat in features:
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        raw_coords = geom.get("coordinates") or []
        props = feat.get("properties") or {}
        kind = str(props.get("kind") or "trail")
        name = str(props.get("name") or props.get("ref") or "")

        if gtype == "LineString":
            line_groups = [raw_coords]
        elif gtype == "MultiLineString":
            line_groups = list(raw_coords)
        else:
            continue

        for line in line_groups:
            pts: list[tuple[float, float]] = []
            for pt in line:
                if len(pt) < 2:
                    continue
                lon, lat = float(pt[0]), float(pt[1])
                pts.append((lon, lat))
                lat_sum += lat
                pt_count += 1
            if len(pts) >= 2:
                chains.append((pts, kind, name))

    tol_out: int | float = int(tol_m) if tol_m.is_integer() else tol_m
    if not chains:
        return {
            "schema": "terrazim.trails-graph.v1",
            "snap_tolerance_m": tol_out,
            "nodes": [],
            "edges": [],
        }

    ref_lat = lat_sum / max(1, pt_count)
    eff_tol = max(tol_m, 1.0)
    cell_lat = eff_tol / 111_320.0
    cell_lon = eff_tol / (111_320.0 * max(0.1, math.cos(math.radians(ref_lat))))

    nodes: list[list[float]] = []
    ep_grid: dict[tuple[int, int], list[int]] = {}
    ep_chains: dict[int, set[int]] = {}

    def _cell(lon: float, lat: float) -> tuple[int, int]:
        return (int(math.floor(lon / cell_lon)), int(math.floor(lat / cell_lat)))

    def _snap_endpoint(lon: float, lat: float, chain_idx: int) -> int:
        gx, gy = _cell(lon, lat)
        best_nid = -1
        best_d = tol_m + 1e-9
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for nid in ep_grid.get((gx + dx, gy + dy), ()):
                    nlon, nlat = nodes[nid]
                    d = _haversine_m(lon, lat, nlon, nlat)
                    if d <= tol_m and d < best_d:
                        best_d = d
                        best_nid = nid
        if best_nid >= 0:
            ep_chains.setdefault(best_nid, set()).add(chain_idx)
            return best_nid
        nid = len(nodes)
        nodes.append([round(lon, 6), round(lat, 6)])
        ep_grid.setdefault((gx, gy), []).append(nid)
        ep_chains[nid] = {chain_idx}
        return nid

    # Step 1: assign nodes (snapping chain endpoints within tol_m) and collect raw segments
    raw_segments: list[tuple[int, int, str, str, int]] = []
    for chain_idx, (pts, kind, name) in enumerate(chains):
        chain_nids: list[int] = []
        last_idx = len(pts) - 1
        for i, (lon, lat) in enumerate(pts):
            if i == 0 or i == last_idx:
                nid = _snap_endpoint(lon, lat, chain_idx)
            else:
                nid = len(nodes)
                nodes.append([round(lon, 6), round(lat, 6)])
            chain_nids.append(nid)
        for i in range(len(chain_nids) - 1):
            u, v = chain_nids[i], chain_nids[i + 1]
            if u != v:
                raw_segments.append((u, v, kind, name, chain_idx))

    # Step 2: index segments in spatial grid for T-junction endpoint snapping
    seg_grid: dict[tuple[int, int], list[int]] = {}
    for seg_idx, (u, v, _kind, _name, _cidx) in enumerate(raw_segments):
        lon1, lat1 = nodes[u]
        lon2, lat2 = nodes[v]
        gx0, gy0 = _cell(min(lon1, lon2), min(lat1, lat2))
        gx1, gy1 = _cell(max(lon1, lon2), max(lat1, lat2))
        for gx in range(gx0 - 1, gx1 + 2):
            for gy in range(gy0 - 1, gy1 + 2):
                seg_grid.setdefault((gx, gy), []).append(seg_idx)

    seg_splits: dict[int, list[tuple[float, int]]] = {}
    if tol_m > 0.0:
        for ep_nid, orig_chains in ep_chains.items():
            elon, elat = nodes[ep_nid]
            gx, gy = _cell(elon, elat)
            checked: set[int] = set()
            for seg_idx in seg_grid.get((gx, gy), ()):
                if seg_idx in checked:
                    continue
                checked.add(seg_idx)
                u, v, _kind, _name, seg_cidx = raw_segments[seg_idx]
                if seg_cidx in orig_chains or ep_nid == u or ep_nid == v:
                    continue
                lon1, lat1 = nodes[u]
                lon2, lat2 = nodes[v]
                cos_lat = max(0.1, math.cos(math.radians((lat1 + lat2) * 0.5)))
                bx = (lon2 - lon1) * 111_320.0 * cos_lat
                by = (lat2 - lat1) * 111_320.0
                px = (elon - lon1) * 111_320.0 * cos_lat
                py = (elat - lat1) * 111_320.0
                seg_len_sq = bx * bx + by * by
                t = 0.0 if seg_len_sq <= 1e-9 else max(0.0, min(1.0, (px * bx + py * by) / seg_len_sq))
                proj_lon = lon1 + t * (lon2 - lon1)
                proj_lat = lat1 + t * (lat2 - lat1)
                if _haversine_m(elon, elat, proj_lon, proj_lat) <= tol_m:
                    seg_splits.setdefault(seg_idx, []).append((t, ep_nid))

    # Step 3: emit final undirected edges (optionally DEM-enriched with gain/loss/grade)
    dem_ds: Any | None = None
    if dem_path is not None:
        import rasterio

        dem_ds = rasterio.open(str(dem_path))

    edges: list[list[Any]] = []
    seen_edges: set[tuple[int, int, str, str]] = set()

    def _emit_edge(a: int, b: int, kind: str, name: str) -> None:
        if a == b:
            return
        lo, hi = (a, b) if a < b else (b, a)
        key = (lo, hi, kind, name)
        if key in seen_edges:
            return
        d_m = _haversine_m(nodes[a][0], nodes[a][1], nodes[b][0], nodes[b][1])
        if d_m <= 0.0:
            return
        seen_edges.add(key)
        row: list[Any] = [a, b, round(d_m, 2), kind, name]
        if dem_ds is not None:
            elev_meta = _sample_edge_elevation(dem_ds, nodes[a][0], nodes[a][1], nodes[b][0], nodes[b][1], d_m)
            if elev_meta is not None:
                row.append(elev_meta)
        edges.append(row)

    try:
        for seg_idx, (u, v, kind, name, _cidx) in enumerate(raw_segments):
            splits = seg_splits.get(seg_idx)
            if not splits:
                _emit_edge(u, v, kind, name)
                continue
            splits.sort(key=lambda item: item[0])
            seq = [u]
            for _t, sp_nid in splits:
                if sp_nid != seq[-1] and sp_nid != v:
                    seq.append(sp_nid)
            seq.append(v)
            for i in range(len(seq) - 1):
                _emit_edge(seq[i], seq[i + 1], kind, name)
    finally:
        if dem_ds is not None:
            dem_ds.close()

    return {
        "schema": "terrazim.trails-graph.v1",
        "snap_tolerance_m": tol_out,
        "has_elevation": dem_path is not None,
        "nodes": nodes,
        "edges": edges,
    }


class _BytesZimItem(Item):
    def __init__(self, zim_path: str, mimetype: str, title: str, data: bytes, *, front_article: bool = False) -> None:
        super().__init__()
        self._path = zim_path.lstrip("/")
        self._mimetype = mimetype
        self._title = title
        self._data = data
        self._hints = {
            Hint.FRONT_ARTICLE: 1 if front_article else 0,
            Hint.COMPRESS: 1,
        }

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._data)

    def get_hints(self) -> dict[Hint, int]:
        return self._hints


def _render_trails_index_html(
    region: RegionSpec,
    counts: dict[str, int],
    samples_trails: list[str],
    samples_roads: list[str],
) -> str:
    safe_title = html.escape(region.title)
    target_terrain_href = f"../terrazim_{region.slug.replace('-', '_')}/index.html"
    trails_list = "".join(f"<li>{html.escape(n)}</li>" for n in samples_trails[:8]) or "<li>Local backcountry paths</li>"
    roads_list = "".join(f"<li>{html.escape(n)}</li>" for n in samples_roads[:8]) or "<li>Forest service &amp; 4WD roads</li>"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_title} · Trails &amp; Fire Roads</title>
  <style>
    body {{ margin:0; font-family: system-ui, -apple-system, sans-serif; background:#0b1015; color:#e6edf3; padding:2rem; }}
    .card {{ max-width:720px; margin:0 auto; background:#141b23; border:1px solid #263341; border-radius:10px; padding:1.5rem 1.75rem; }}
    h1 {{ margin:0 0 0.5rem; font-size:1.35rem; }}
    p {{ color:#9eb0c2; line-height:1.5; }}
    .stats {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:0.75rem; margin:1.2rem 0; }}
    .stat {{ background:#0e141a; border:1px solid #22303d; border-radius:8px; padding:0.75rem; }}
    .stat strong {{ display:block; font-size:1.25rem; color:#ff8a4c; }}
    .btn {{ display:inline-block; background:#ff6b35; color:#110904; text-decoration:none; font-weight:700; padding:0.65rem 1rem; border-radius:6px; margin-top:0.5rem; }}
    .cols {{ display:grid; grid-template-columns:1fr 1fr; gap:1rem; margin-top:1rem; font-size:0.9rem; }}
    ul {{ margin:0.4rem 0 0; padding-left:1.2rem; color:#c8d5e2; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>{safe_title} — Trails &amp; Fire Roads Companion ZIM</h1>
    <p>Optional sibling vector overlay for TerraZIM containing USFS hiking trails, Forest Service fire roads, 4WD tracks, and USGS connecting highways. When mounted alongside the matching TerraZIM terrain archive in Kiwix, TerraZIM drapes these layers automatically over 1m LiDAR relief.</p>
    <div class="stats">
      <div class="stat"><span>Hiking Trails</span><strong>{counts['hiking_trails']:,}</strong></div>
      <div class="stat"><span>Fire / 4WD Roads</span><strong>{counts['fire_roads']:,}</strong></div>
      <div class="stat"><span>Highways</span><strong>{counts['highways']:,}</strong></div>
    </div>
    <a class="btn" href="{target_terrain_href}">Open Paired 3D LiDAR Terrain Viewer</a>
    <div class="cols">
      <div><strong>Sample Trails</strong><ul>{trails_list}</ul></div>
      <div><strong>Sample Fire Roads</strong><ul>{roads_list}</ul></div>
    </div>
  </main>
</body>
</html>
"""


def _validate_trails_pack_licenses(fc: dict[str, Any], pack_kind: str) -> None:
    """Enforce hard ODbL 1.0 isolation between `fed` (Public Domain) and `osm` (ODbL) trail packs."""
    kind = (pack_kind or "fed").strip().lower()
    if kind not in ("fed", "osm"):
        raise ValueError(f"Invalid trails pack_kind '{pack_kind}'; expected 'fed' or 'osm'")
    meta = fc.get("metadata") or {}
    meta_odbl = "odbl" in str(meta.get("license_class") or "").lower() or "openstreetmap" in str(meta.get("source") or "").lower()
    if kind == "fed" and meta_odbl:
        raise ValueError("ODbL isolation violation: OSM/ODbL trails cannot be packed into pack_kind='fed'; use pack_kind='osm'.")
    for feat in fc.get("features") or []:
        props = feat.get("properties") or {}
        src = str(props.get("source") or "").strip().lower()
        lic = str(props.get("license_class") or "").strip().lower()
        is_odbl = src == "osm" or "odbl" in lic
        if kind == "fed" and is_odbl:
            raise ValueError("ODbL isolation violation: OSM trail feature cannot be packed into pack_kind='fed'.")
        if kind == "osm" and not is_odbl:
            raise ValueError("ODbL isolation violation: non-ODbL trail feature cannot be mixed into pack_kind='osm'.")


def _build_trails_mvt_tiles(geojson_path: Path, work_dir: Path, *, max_zoom: int = 14) -> dict[str, bytes]:
    tippecanoe_bin = shutil.which("tippecanoe")
    if not tippecanoe_bin or not geojson_path.is_file():
        return {}
    mbtiles = work_dir / "trails.mbtiles"
    subprocess.run(
        [
            tippecanoe_bin,
            "-Z6",
            f"-z{max_zoom}",
            "--no-tile-compression",
            "--drop-densest-as-needed",
            "--read-parallel",
            "--force",
            "-l",
            "trails",
            "-o",
            str(mbtiles),
            str(geojson_path),
        ],
        check=True,
    )
    tiles: dict[str, bytes] = {}
    conn = sqlite3.connect(str(mbtiles))
    try:
        for z, x, tms_y, data in conn.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles"):
            xyz_y = (1 << z) - 1 - tms_y
            tiles[f"tiles/{z}/{x}/{xyz_y}.pbf"] = bytes(data)
    finally:
        conn.close()
    return tiles


def build_trails_zim(
    region_or_slug: RegionSpec | str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    dist_dir: Path | None = None,
    zim_path: Path | None = None,
    trails_data: dict[str, Any] | None = None,
    data_only: bool = False,
    snap_tolerance_m: float = 20.0,
    pack_kind: str = "fed",
    dem_path: Path | None = None,
    emit_mvt: bool = False,
    write_idx: bool = False,
) -> dict[str, Any]:
    """Fetch trails + fire roads and pack a standalone optional sibling `.zim` archive."""
    region = get_region(region_or_slug) if isinstance(region_or_slug, str) else region_or_slug
    target_bbox = tuple(float(v) for v in (bbox if bbox is not None else region.bbox))  # type: ignore[assignment]
    out_dir = Path(dist_dir) if dist_dir is not None else (DIST_DIR / "trails" / f"{pack_kind}_{region.slug}")
    out_dir.mkdir(parents=True, exist_ok=True)

    geojson_path = out_dir / "data" / "trails_roads.geojson"
    if trails_data is not None:
        fc = trails_data
        _validate_trails_pack_licenses(fc, pack_kind)
        geojson_path.parent.mkdir(parents=True, exist_ok=True)
        geojson_path.write_text(json.dumps(fc, separators=(",", ":")), encoding="utf-8")
    else:
        fc = fetch_trails_and_fire_roads(target_bbox, output_path=geojson_path)
        _validate_trails_pack_licenses(fc, pack_kind)

    graph = build_trails_graph(fc, snap_tolerance_m=snap_tolerance_m, dem_path=dem_path)
    graph_path = out_dir / "data" / "trails_graph.json"
    graph_bytes = json.dumps(graph, separators=(",", ":")).encode("utf-8")
    graph_path.write_bytes(graph_bytes)

    mvt_tiles = _build_trails_mvt_tiles(geojson_path, out_dir) if emit_mvt else {}

    meta_block = fc.get("metadata") or {}
    features = fc.get("features") or []
    counts = {
        "hiking_trails": int(meta_block.get("trail_count", sum(1 for f in features if (f.get("properties") or {}).get("kind") == "trail"))),
        "fire_roads": int(meta_block.get("fire_road_count", sum(1 for f in features if (f.get("properties") or {}).get("kind") == "fire_road"))),
        "highways": int(meta_block.get("highway_count", sum(1 for f in features if (f.get("properties") or {}).get("kind") == "highway"))),
    }

    is_osm = pack_kind == "osm"
    sources_map: dict[str, str] = {
        "trails": "data/trails_roads.geojson",
        "trailsGraph": "data/trails_graph.json",
    }
    if mvt_tiles:
        sources_map["tiles"] = "tiles/{z}/{x}/{y}.pbf"

    map_config: dict[str, Any] = {
        "schema": "terrazim.trails-config.v1",
        "project": "trails",
        "layerKind": "trails",
        "packKind": pack_kind,
        "licenseClass": "odbl_1_0" if is_osm else "public_domain",
        "attribution": "© OpenStreetMap contributors (ODbL 1.0)" if is_osm else "USFS EDW, MVUM, BLM GTLF, NPS, USGS NDT (Public Domain)",
        "region": region.slug,
        "title": f"{region.title} · {'OSM Trails' if is_osm else 'Trails & Fire Roads'}",
        "bounds": list(target_bbox),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "sources": sources_map,
    }
    if data_only:
        map_config["dataOnly"] = True
    map_cfg_bytes = json.dumps(map_config, indent=2).encode("utf-8")
    (out_dir / "map-config.json").write_bytes(map_cfg_bytes)

    if data_only:
        html_str = build_data_only_stub_html(
            project="trails",
            title=map_config["title"],
            region=region.slug,
            bounds=list(target_bbox),
            extra_summary=(
                f"{counts['hiking_trails']:,} trails, {counts['fire_roads']:,} fire roads, "
                f"{counts['highways']:,} highways, {len(graph['edges']):,} graph edges ({pack_kind})"
            ),
        )
    else:
        html_str = _render_trails_index_html(
            region,
            counts,
            list(meta_block.get("sample_trails") or []),
            list(meta_block.get("sample_fire_roads") or []),
        )
    html_bytes = html_str.encode("utf-8")
    (out_dir / "index.html").write_bytes(html_bytes)

    resolved_zim = Path(zim_path) if zim_path is not None else (DIST_DIR / f"terrazim_trails_{region.slug}.zim")
    resolved_zim.parent.mkdir(parents=True, exist_ok=True)

    zim_title_prefix = region.title.split("&")[0].split(",")[0].strip()
    zim_title = f"{zim_title_prefix} {'OSM Trails' if is_osm else 'Trails & Roads'}"[:MAX_TITLE_LEN]
    if len(zim_title) > MAX_TITLE_LEN:
        zim_title = f"{region.slug} Trails"[:MAX_TITLE_LEN]
    zim_desc = (
        f"Optional {'OSM ODbL' if is_osm else 'USFS/BLM/NPS/USGS'} trails ({counts['hiking_trails']} trails, "
        f"{counts['fire_roads']} fire rds)"
    )[:MAX_DESC_LEN]

    creator = Creator(str(resolved_zim)).config_indexing(False, "eng")
    if write_idx:
        creator.config_compression(Compression.none)
    with creator:
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", f"terrazim_trails_{pack_kind}_{region.slug.replace('-', '_')}")
        creator.add_metadata("Title", zim_title)
        creator.add_metadata("Description", zim_desc)
        creator.add_metadata("Creator", "TerraZIM")
        creator.add_metadata("Publisher", "TerraZIM")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", f"trails;{pack_kind};{'odbl' if is_osm else 'usfs;blm;nps;usgs'};hiking;overlanding;terrazim")
        creator.add_metadata("Source", map_config["attribution"])
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(_BytesZimItem("index.html", "text/html", f"{zim_title_prefix} Trails & Roads", html_bytes, front_article=True))
        creator.add_item(_BytesZimItem("map-config.json", "application/json", "", map_cfg_bytes))
        creator.add_item(
            _BytesZimItem(
                "data/trails_roads.geojson",
                "application/geo+json",
                "",
                geojson_path.read_bytes(),
            )
        )
        creator.add_item(
            _BytesZimItem(
                "data/trails_graph.json",
                "application/json",
                "",
                graph_bytes,
            )
        )
        for tpath, tbytes in sorted(mvt_tiles.items()):
            creator.add_item(_BytesZimItem(tpath, "application/vnd.mapbox-vector-tile", "", tbytes))

    idx_path: Path | None = None
    if write_idx:
        zim_ver, entry_ranges = _extract_uncompressed_entry_ranges(
            resolved_zim,
            frozenset({"map-config.json", "data/trails_roads.geojson", "data/trails_graph.json"}),
        )
        idx_payload = {
            "schema": "terrazim.zim-idx.v1",
            "layer_kind": "trails",
            "pack_kind": pack_kind,
            "zim_filename": resolved_zim.name,
            "zim_version": zim_ver,
            "size_bytes": resolved_zim.stat().st_size,
            "sha256": _file_sha256(resolved_zim),
            "region": region.slug,
            "title": map_config["title"],
            "bounds": list(target_bbox),
            "tile_count": len(mvt_tiles),
            "tiers": {},
            "entries": dict(sorted(entry_ranges.items())),
        }
        idx_path = Path(f"{resolved_zim}.idx")
        idx_path.write_text(json.dumps(idx_payload, separators=(",", ":")), encoding="utf-8")

    return {
        "region": region.slug,
        "pack_kind": pack_kind,
        "dist_dir": str(out_dir),
        "zim_path": str(resolved_zim),
        "idx_path": str(idx_path) if idx_path else None,
        "zim_bytes": resolved_zim.stat().st_size,
        "geojson_bytes": geojson_path.stat().st_size,
        "graph_bytes": graph_path.stat().st_size,
        "graph_nodes": len(graph["nodes"]),
        "graph_edges": len(graph["edges"]),
        "mvt_tile_count": len(mvt_tiles),
        "data_only": bool(data_only),
        "counts": counts,
    }
