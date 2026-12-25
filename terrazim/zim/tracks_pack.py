"""Standalone read-only personal GPS tracks `.zim` packer."""

from __future__ import annotations

from datetime import datetime, timezone
import html
import json
import math
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

from libzim.writer import Compression, Creator, Hint

from terrazim.zim.pack import (
    MAX_DESC_LEN,
    MAX_TITLE_LEN,
    _TerraZimItem,
    generate_illustration_48x48,
)
from terrazim.zim.viewer_pack import build_data_only_stub_html

_EARTH_RADIUS_M = 6_371_008.8


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    rlat1 = math.radians(lat1)
    rlat2 = math.radians(lat2)
    dlat = rlat2 - rlat1
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat * 0.5) ** 2 + math.cos(rlat1) * math.cos(rlat2) * (math.sin(dlon * 0.5) ** 2)
    return 2.0 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _compute_line_stats(coords: list[list[float]]) -> dict[str, float]:
    dist_m = 0.0
    ascent_m = 0.0
    descent_m = 0.0
    for i in range(1, len(coords)):
        lon1, lat1 = coords[i - 1][0], coords[i - 1][1]
        lon2, lat2 = coords[i][0], coords[i][1]
        dist_m += _haversine_m(lon1, lat1, lon2, lat2)
        if len(coords[i - 1]) > 2 and len(coords[i]) > 2:
            dz = coords[i][2] - coords[i - 1][2]
            if dz > 0:
                ascent_m += dz
            else:
                descent_m += abs(dz)
    return {
        "distance_m": round(dist_m, 2),
        "ascent_m": round(ascent_m, 2),
        "descent_m": round(descent_m, 2),
    }


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(el: ET.Element, name: str) -> str:
    for child in el:
        if _strip_ns(child.tag) == name and child.text:
            return child.text.strip()
    return ""


def _parse_gpx_to_features(raw_text: str) -> list[dict[str, Any]]:
    from terrazim.xml_safety import safe_xml_fromstring

    root = safe_xml_fromstring(raw_text)
    if _strip_ns(root.tag).lower() != "gpx":
        raise ValueError(f"Expected GPX root element, got {root.tag!r}")

    features: list[dict[str, Any]] = []

    for child in root:
        tag = _strip_ns(child.tag)
        if tag == "wpt":
            lat = float(child.attrib["lat"])
            lon = float(child.attrib["lon"])
            ele_s = _child_text(child, "ele")
            coord: list[float] = [round(lon, 6), round(lat, 6)]
            if ele_s:
                coord.append(round(float(ele_s), 2))
            name = _child_text(child, "name") or "Waypoint"
            desc = _child_text(child, "desc") or _child_text(child, "cmt")
            time_s = _child_text(child, "time")
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": coord},
                    "properties": {
                        "kind": "waypoint",
                        "name": name,
                        "description": desc,
                        "time": time_s,
                        "source_format": "gpx",
                    },
                }
            )
        elif tag == "trk":
            trk_name = _child_text(child, "name") or "Personal Track"
            trk_desc = _child_text(child, "desc")
            segments: list[list[list[float]]] = []
            for sub in child:
                if _strip_ns(sub.tag) != "trkseg":
                    continue
                pts: list[list[float]] = []
                for pt in sub:
                    if _strip_ns(pt.tag) != "trkpt":
                        continue
                    lat = float(pt.attrib["lat"])
                    lon = float(pt.attrib["lon"])
                    ele_s = _child_text(pt, "ele")
                    coord = [round(lon, 6), round(lat, 6)]
                    if ele_s:
                        coord.append(round(float(ele_s), 2))
                    pts.append(coord)
                if len(pts) >= 2:
                    segments.append(pts)
                elif len(pts) == 1:
                    features.append(
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": pts[0]},
                            "properties": {
                                "kind": "waypoint",
                                "name": trk_name,
                                "description": trk_desc,
                                "source_format": "gpx",
                            },
                        }
                    )
            if len(segments) == 1:
                stats = _compute_line_stats(segments[0])
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": segments[0]},
                        "properties": {
                            "kind": "track",
                            "name": trk_name,
                            "description": trk_desc,
                            "point_count": len(segments[0]),
                            "source_format": "gpx",
                            **stats,
                        },
                    }
                )
            elif len(segments) > 1:
                total_stats = {"distance_m": 0.0, "ascent_m": 0.0, "descent_m": 0.0}
                for seg in segments:
                    st = _compute_line_stats(seg)
                    total_stats["distance_m"] = round(total_stats["distance_m"] + st["distance_m"], 2)
                    total_stats["ascent_m"] = round(total_stats["ascent_m"] + st["ascent_m"], 2)
                    total_stats["descent_m"] = round(total_stats["descent_m"] + st["descent_m"], 2)
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "MultiLineString", "coordinates": segments},
                        "properties": {
                            "kind": "track",
                            "name": trk_name,
                            "description": trk_desc,
                            "point_count": sum(len(s) for s in segments),
                            "source_format": "gpx",
                            **total_stats,
                        },
                    }
                )
        elif tag == "rte":
            rte_name = _child_text(child, "name") or "Personal Route"
            pts = []
            for pt in child:
                if _strip_ns(pt.tag) != "rtept":
                    continue
                lat = float(pt.attrib["lat"])
                lon = float(pt.attrib["lon"])
                ele_s = _child_text(pt, "ele")
                coord = [round(lon, 6), round(lat, 6)]
                if ele_s:
                    coord.append(round(float(ele_s), 2))
                pts.append(coord)
            if len(pts) >= 2:
                stats = _compute_line_stats(pts)
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": pts},
                        "properties": {
                            "kind": "route",
                            "name": rte_name,
                            "point_count": len(pts),
                            "source_format": "gpx",
                            **stats,
                        },
                    }
                )

    return features


def _parse_kml_coords(text: str) -> list[list[float]]:
    coords: list[list[float]] = []
    for token in (text or "").strip().split():
        parts = token.split(",")
        if len(parts) < 2:
            continue
        lon = round(float(parts[0]), 6)
        lat = round(float(parts[1]), 6)
        if len(parts) >= 3 and parts[2].strip():
            coords.append([lon, lat, round(float(parts[2]), 2)])
        else:
            coords.append([lon, lat])
    return coords


def _parse_kml_to_features(raw_text: str) -> list[dict[str, Any]]:
    from terrazim.xml_safety import safe_xml_fromstring

    root = safe_xml_fromstring(raw_text)
    if _strip_ns(root.tag).lower() != "kml":
        raise ValueError(f"Expected KML root element, got {root.tag!r}")

    features: list[dict[str, Any]] = []

    def _extract_geom_from_node(node: ET.Element, name: str, desc: str) -> None:
        tag = _strip_ns(node.tag)
        if tag == "Point":
            c_txt = _child_text(node, "coordinates")
            pts = _parse_kml_coords(c_txt)
            if pts:
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": pts[0]},
                        "properties": {
                            "kind": "waypoint",
                            "name": name or "Waypoint",
                            "description": desc,
                            "source_format": "kml",
                        },
                    }
                )
        elif tag == "LineString":
            c_txt = _child_text(node, "coordinates")
            pts = _parse_kml_coords(c_txt)
            if len(pts) >= 2:
                stats = _compute_line_stats(pts)
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": pts},
                        "properties": {
                            "kind": "track",
                            "name": name or "Personal Track",
                            "description": desc,
                            "point_count": len(pts),
                            "source_format": "kml",
                            **stats,
                        },
                    }
                )
        elif tag == "Track":  # gx:Track
            pts = []
            for sub in node:
                if _strip_ns(sub.tag) == "coord" and sub.text:
                    parts = sub.text.strip().split()
                    if len(parts) >= 2:
                        c = [round(float(parts[0]), 6), round(float(parts[1]), 6)]
                        if len(parts) >= 3:
                            c.append(round(float(parts[2]), 2))
                        pts.append(c)
            if len(pts) >= 2:
                stats = _compute_line_stats(pts)
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": pts},
                        "properties": {
                            "kind": "track",
                            "name": name or "Personal Track",
                            "description": desc,
                            "point_count": len(pts),
                            "source_format": "kml",
                            **stats,
                        },
                    }
                )
        elif tag == "MultiGeometry":
            for sub in node:
                _extract_geom_from_node(sub, name, desc)

    for el in root.iter():
        if _strip_ns(el.tag) == "Placemark":
            pm_name = _child_text(el, "name") or "KML Feature"
            pm_desc = _child_text(el, "description")
            for child in el:
                _extract_geom_from_node(child, pm_name, pm_desc)

    return features


def _parse_geojson_to_features(raw_text: str) -> list[dict[str, Any]]:
    data = json.loads(raw_text)
    if not isinstance(data, dict):
        raise ValueError("GeoJSON payload must be a JSON object.")
    gtype = data.get("type")
    raw_features: list[dict[str, Any]]
    if gtype == "FeatureCollection":
        raw_features = [f for f in (data.get("features") or []) if isinstance(f, dict)]
    elif gtype == "Feature":
        raw_features = [data]
    elif gtype in ("Point", "LineString", "MultiLineString", "Polygon", "MultiPolygon"):
        raw_features = [{"type": "Feature", "geometry": data, "properties": {}}]
    else:
        raise ValueError(f"Unsupported GeoJSON type: {gtype!r}")

    normalized: list[dict[str, Any]] = []
    for idx, feat in enumerate(raw_features, start=1):
        geom = feat.get("geometry")
        if not isinstance(geom, dict) or not geom.get("type"):
            continue
        props = dict(feat.get("properties") or {})
        gt = geom["type"]
        if "kind" not in props:
            props["kind"] = "waypoint" if gt == "Point" else "track"
        if "name" not in props or not props["name"]:
            props["name"] = f"Feature {idx}"
        props.setdefault("source_format", "geojson")
        if gt == "LineString" and isinstance(geom.get("coordinates"), list) and len(geom["coordinates"]) >= 2:
            pts = [[float(c[0]), float(c[1]), *([float(c[2])] if len(c) > 2 else [])] for c in geom["coordinates"]]
            props.setdefault("point_count", len(pts))
            stats = _compute_line_stats(pts)
            for k, v in stats.items():
                props.setdefault(k, v)
        normalized.append({"type": "Feature", "geometry": geom, "properties": props})
    return normalized


def _compute_bounds(features: list[dict[str, Any]]) -> list[float] | None:
    lons: list[float] = []
    lats: list[float] = []

    def _walk(coords: Any) -> None:
        if not isinstance(coords, (list, tuple)):
            return
        if len(coords) >= 2 and isinstance(coords[0], (int, float)) and isinstance(coords[1], (int, float)):
            lons.append(float(coords[0]))
            lats.append(float(coords[1]))
            return
        for item in coords:
            _walk(item)

    for feat in features:
        geom = feat.get("geometry") or {}
        _walk(geom.get("coordinates"))

    if not lons or not lats:
        return None
    return [round(min(lons), 6), round(min(lats), 6), round(max(lons), 6), round(max(lats), 6)]


def normalize_tracks_file(input_path: Path) -> dict[str, Any]:
    """Parse `.gpx` (1.1), `.kml` (2.2), or `.geojson` into normalized `personal_tracks.geojson`."""
    src = Path(input_path)
    if not src.is_file():
        raise FileNotFoundError(f"Input track file not found: {src}")

    raw_text = src.read_text(encoding="utf-8")
    ext = src.suffix.lower()
    if ext == ".gpx":
        features = _parse_gpx_to_features(raw_text)
    elif ext == ".kml":
        features = _parse_kml_to_features(raw_text)
    elif ext in (".geojson", ".json"):
        features = _parse_geojson_to_features(raw_text)
    else:
        stripped = raw_text.lstrip()
        if stripped.startswith("{"):
            features = _parse_geojson_to_features(raw_text)
        elif "<gpx" in stripped[:300].lower():
            features = _parse_gpx_to_features(raw_text)
        elif "<kml" in stripped[:300].lower():
            features = _parse_kml_to_features(raw_text)
        else:
            raise ValueError(f"Unsupported track file format: {src.name} (expected .gpx, .kml, or .geojson)")

    if not features:
        raise ValueError(f"No track, route, or waypoint features found in {src.name}.")

    track_count = sum(1 for f in features if (f.get("properties") or {}).get("kind") in ("track", "route"))
    waypoint_count = sum(1 for f in features if (f.get("properties") or {}).get("kind") == "waypoint")
    total_distance_m = round(
        sum(float((f.get("properties") or {}).get("distance_m") or 0.0) for f in features),
        2,
    )
    total_ascent_m = round(
        sum(float((f.get("properties") or {}).get("ascent_m") or 0.0) for f in features),
        2,
    )
    bounds = _compute_bounds(features)

    return {
        "type": "FeatureCollection",
        "metadata": {
            "schema": "terrazim.personal-tracks.v1",
            "source_file": src.name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "track_count": track_count,
            "waypoint_count": waypoint_count,
            "feature_count": len(features),
            "total_distance_m": total_distance_m,
            "total_ascent_m": total_ascent_m,
            "bounds": bounds,
        },
        "features": features,
    }


def _render_tracks_index_html(
    title: str,
    fc: dict[str, Any],
) -> str:
    meta = fc.get("metadata") or {}
    features = fc.get("features") or []
    safe_title = html.escape(title)
    rows = []
    for f in features[:25]:
        p = f.get("properties") or {}
        fname = html.escape(str(p.get("name") or "Track"))
        fkind = html.escape(str(p.get("kind") or "track"))
        dist_km = float(p.get("distance_m") or 0.0) / 1000.0
        ascent = float(p.get("ascent_m") or 0.0)
        extra = f"{dist_km:.2f} km · +{ascent:.0f} m" if fkind != "waypoint" else "Waypoint"
        rows.append(f"<li><strong>{fname}</strong> <span class='tag'>{fkind}</span> · {extra}</li>")
    items_html = "".join(rows) or "<li>No tracks</li>"

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_title}</title>
  <style>
    body {{ margin:0; font-family: system-ui, -apple-system, sans-serif; background:#0b1015; color:#e6edf3; padding:1.75rem; }}
    .card {{ max-width:720px; margin:0 auto; background:#141b23; border:1px solid #263341; border-radius:10px; padding:1.5rem; }}
    h1 {{ margin:0 0 0.4rem; font-size:1.3rem; }}
    p {{ color:#9eb0c2; line-height:1.5; }}
    .stats {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:0.75rem; margin:1rem 0; }}
    .stat {{ background:#0e141a; border:1px solid #22303d; border-radius:8px; padding:0.75rem; }}
    .stat strong {{ display:block; font-size:1.15rem; color:#2fd180; }}
    .btn {{ display:inline-block; background:#2fd180; color:#07130d; text-decoration:none; font-weight:700; padding:0.6rem 1rem; border-radius:6px; margin-top:0.5rem; }}
    ul {{ margin:0.6rem 0 0; padding-left:1.2rem; color:#c8d5e2; font-size:0.9rem; }}
    .tag {{ display:inline-block; padding:0.05rem 0.35rem; border-radius:4px; background:#1c2733; color:#8fb3d9; font-size:0.75rem; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>{safe_title}</h1>
    <p>Standalone read-only TerraZIM personal GPS tracks &amp; waypoints overlay (<code>data/personal_tracks.geojson</code>). Base map ZIM archives remain strictly immutable.</p>
    <div class="stats">
      <div class="stat"><span>Tracks / Routes</span><strong>{int(meta.get('track_count', 0)):,}</strong></div>
      <div class="stat"><span>Waypoints</span><strong>{int(meta.get('waypoint_count', 0)):,}</strong></div>
      <div class="stat"><span>Total Distance</span><strong>{float(meta.get('total_distance_m', 0.0))/1000.0:.2f} km</strong></div>
    </div>
    <a class="btn" href="../openmapzim_viewer/index.html">Open in OpenMapZIM Field Viewer</a>
    <ul>{items_html}</ul>
  </main>
</body>
</html>
"""


def build_tracks_zim(
    input_path: Path | str,
    output_zim: Path | str | None = None,
    *,
    title: str | None = None,
    data_only: bool = False,
    workers: int = 2,
) -> dict[str, Any]:
    """Convert `.gpx`/`.kml`/`.geojson` into a standalone read-only `personal_tracks.zim`."""
    src = Path(input_path)
    fc = normalize_tracks_file(src)
    meta = fc["metadata"]

    out_zim = Path(output_zim) if output_zim is not None else src.with_name("personal_tracks.zim")
    out_zim.parent.mkdir(parents=True, exist_ok=True)
    if out_zim.exists():
        out_zim.unlink()

    resolved_title = (title or f"Personal Tracks: {src.stem}").strip() or "Personal Tracks"
    zim_title = resolved_title[:MAX_TITLE_LEN]
    zim_desc = (
        f"Personal GPS tracks overlay ({meta['track_count']} tracks, {meta['waypoint_count']} waypoints)"
    )[:MAX_DESC_LEN]

    map_config: dict[str, Any] = {
        "schema": "terrazim.tracks-config.v1",
        "project": "tracks",
        "title": resolved_title,
        "bounds": meta.get("bounds"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": {
            "tracks": int(meta["track_count"]),
            "waypoints": int(meta["waypoint_count"]),
            "features": int(meta["feature_count"]),
        },
        "sources": {
            "tracks": "data/personal_tracks.geojson",
        },
    }
    if data_only:
        map_config["dataOnly"] = True

    if data_only:
        index_html = build_data_only_stub_html(
            project="tracks",
            title=resolved_title,
            region="personal-tracks",
            bounds=meta.get("bounds"),
            extra_summary=(
                f"{meta['track_count']} tracks, {meta['waypoint_count']} waypoints, "
                f"{meta['total_distance_m']/1000.0:.2f} km"
            ),
        )
    else:
        index_html = _render_tracks_index_html(resolved_title, fc)

    geojson_bytes = json.dumps(fc, separators=(",", ":")).encode("utf-8")
    map_cfg_bytes = json.dumps(map_config, indent=2).encode("utf-8")
    html_bytes = index_html.encode("utf-8")

    with (
        Creator(out_zim)
        .config_compression(Compression.zstd)
        .config_clustersize(1024 * 1024)
        .config_nbworkers(max(1, int(workers)))
        .config_indexing(True, "eng") as creator
    ):
        creator.set_mainpath("index.html")
        creator.add_metadata("Name", "personal_tracks")
        creator.add_metadata("Title", zim_title)
        creator.add_metadata("Description", zim_desc)
        creator.add_metadata("Creator", "TerraZIM")
        creator.add_metadata("Publisher", "TerraZIM")
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        creator.add_metadata("Tags", "tracks;gpx;kml;geojson;personal;terrazim")
        creator.add_metadata("Source", f"Personal GPS export ({src.name})")
        creator.add_illustration(generate_illustration_48x48(), 48, 48)

        creator.add_item(
            _TerraZimItem(
                "index.html",
                "text/html",
                zim_title,
                raw_bytes=html_bytes,
                hints={Hint.FRONT_ARTICLE: 1, Hint.COMPRESS: 1},
            )
        )
        creator.add_item(
            _TerraZimItem(
                "map-config.json",
                "application/json",
                "",
                raw_bytes=map_cfg_bytes,
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )
        creator.add_item(
            _TerraZimItem(
                "data/personal_tracks.geojson",
                "application/geo+json",
                "",
                raw_bytes=geojson_bytes,
                hints={Hint.FRONT_ARTICLE: 0, Hint.COMPRESS: 1},
            )
        )

    return {
        "zim_path": str(out_zim),
        "size_bytes": out_zim.stat().st_size,
        "schema": "terrazim.tracks-config.v1",
        "data_only": bool(data_only),
        "pmtiles_bundled": 0,
        "track_count": int(meta["track_count"]),
        "waypoint_count": int(meta["waypoint_count"]),
        "feature_count": int(meta["feature_count"]),
        "total_distance_m": float(meta["total_distance_m"]),
        "total_ascent_m": float(meta["total_ascent_m"]),
        "bounds": meta.get("bounds"),
    }
