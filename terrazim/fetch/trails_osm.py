"""ODbL-isolated OpenStreetMap Hiking/MTB/OHV/Horseback trails extractor (Geofabrik PBF + osmium)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

import numpy as np
from shapely import force_2d, transform as shapely_transform_coords
from shapely.geometry import box, mapping, shape

OSM_TRAILS_TAGS_FILTER: tuple[str, ...] = (
    "w/highway=path,footway,track,bridleway,cycleway",
    "r/type=route",
)

OSM_TRAIL_ROUTE_TYPES: frozenset[str] = frozenset({"hiking", "foot", "mtb", "bicycle", "horse", "bridleway"})


def _clip_line(raw_geom: dict[str, Any] | None, clip_box: Any | None) -> dict[str, Any] | None:
    if not raw_geom:
        return None
    try:
        geom = shape(raw_geom)
    except Exception:
        return None
    if geom.is_empty:
        return None
    if clip_box is not None:
        geom = geom.intersection(clip_box)
        if geom.is_empty:
            return None
    flat = shapely_transform_coords(force_2d(geom), lambda coords: np.round(coords, 5))
    if flat.is_empty:
        return None
    mapped = mapping(flat)
    if mapped.get("type") not in ("LineString", "MultiLineString"):
        return None
    return mapped


def extract_osm_trails_from_geojsonseq(
    geojsonseq_text: str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """Parse `osmium export --output-format=geojsonseq` lines into ODbL trails GeoJSON FeatureCollection."""
    clip_box = box(*bbox) if bbox is not None else None
    features: list[dict[str, Any]] = []
    trail_count = 0
    fire_road_count = 0
    sample_trails: set[str] = set()

    for raw_line in geojsonseq_text.splitlines():
        line = raw_line.lstrip("\x1e").strip()
        if not line:
            continue
        feat = json.loads(line)
        props = feat.get("properties") or {}
        highway = str(props.get("highway") or "").strip().lower()
        route = str(props.get("route") or "").strip().lower()
        if highway not in ("path", "footway", "track", "bridleway", "cycleway") and route not in OSM_TRAIL_ROUTE_TYPES:
            continue

        clipped = _clip_line(feat.get("geometry"), clip_box)
        if clipped is None:
            continue

        is_track = highway == "track" or str(props.get("4wd_only") or "").lower() in ("yes", "recommended")
        kind = "fire_road" if is_track else "trail"
        name = str(props.get("name") or props.get("ref") or ("OSM Track" if is_track else "OSM Trail")).strip()

        out_props: dict[str, Any] = {
            "name": name,
            "ref": str(props.get("ref") or "").strip(),
            "kind": kind,
            "highway": highway,
            "route": route,
            "sac_scale": str(props.get("sac_scale") or "").strip(),
            "trail_visibility": str(props.get("trail_visibility") or "").strip(),
            "mtb_scale": str(props.get("mtb:scale") or "").strip(),
            "osmc_symbol": str(props.get("osmc:symbol") or "").strip(),
            "surface": str(props.get("surface") or "").strip(),
            "incline": str(props.get("incline") or "").strip(),
            "tracktype": str(props.get("tracktype") or "").strip(),
            "4wd_only": str(props.get("4wd_only") or "").strip(),
            "access": str(props.get("access") or "").strip(),
            "seasonal": str(props.get("seasonal") or "").strip(),
            "source": "OSM",
            "license_class": "odbl_1_0",
            "attribution": "© OpenStreetMap contributors (ODbL 1.0)",
        }
        features.append({"type": "Feature", "geometry": clipped, "properties": out_props})
        if kind == "trail":
            trail_count += 1
            if props.get("name"):
                sample_trails.add(name)
        else:
            fire_road_count += 1

    return {
        "type": "FeatureCollection",
        "metadata": {
            "source": "OpenStreetMap (ODbL 1.0)",
            "license_class": "odbl_1_0",
            "attribution": "© OpenStreetMap contributors (ODbL 1.0)",
            "bbox": list(bbox) if bbox else None,
            "trail_count": trail_count,
            "fire_road_count": fire_road_count,
            "highway_count": 0,
            "sample_trails": sorted(sample_trails)[:15],
        },
        "features": features,
    }


def fetch_osm_trails_from_pbf(
    pbf_path: Path,
    work_dir: Path,
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """Run `osmium extract` + `osmium tags-filter` + `osmium export` on Geofabrik PBF for ODbL trails."""
    osmium_bin = shutil.which("osmium")
    if not osmium_bin:
        raise FileNotFoundError("`osmium` binary is required on PATH to extract OSM trails from PBF")

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    src_pbf = Path(pbf_path)
    if bbox is not None:
        w, s, e, n = bbox
        clipped = work_dir / "trails_bbox.osm.pbf"
        subprocess.run(
            [osmium_bin, "extract", "--bbox", f"{w},{s},{e},{n}", "--overwrite", "-o", str(clipped), str(src_pbf)],
            check=True,
        )
        src_pbf = clipped

    filtered = work_dir / "trails_filtered.osm.pbf"
    subprocess.run(
        [osmium_bin, "tags-filter", "--overwrite", "-o", str(filtered), str(src_pbf), *OSM_TRAILS_TAGS_FILTER],
        check=True,
    )
    seq_path = work_dir / "trails.geojsonl"
    subprocess.run(
        [osmium_bin, "export", "--output-format=geojsonseq", "--overwrite", "-o", str(seq_path), str(filtered)],
        check=True,
    )
    return extract_osm_trails_from_geojsonseq(seq_path.read_text(encoding="utf-8"), bbox=bbox)
