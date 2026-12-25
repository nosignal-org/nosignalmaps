"""StreetZIM sibling archive inspection and bundled vector/POI map-config integration."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from libzim.reader import Archive

from terrazim.config import PILOT_BBOX, PILOT_REGION, PILOT_TITLE


def inspect_streetzim_archive(streetzim_zim_path: Path) -> dict[str, Any]:
    """Read `map-config.json` and openZIM metadata from a sibling StreetZIM `.zim`."""
    zim_path = Path(streetzim_zim_path)
    if not zim_path.exists():
        raise FileNotFoundError(f"StreetZIM archive not found: {zim_path}")

    archive = Archive(str(zim_path))
    meta: dict[str, str] = {}
    for key in ("Name", "Title", "Description", "Date", "Language", "Creator"):
        try:
            raw = archive.get_metadata(key)
            meta[key] = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        except Exception:
            pass

    map_config: dict[str, Any] = {}
    if archive.has_entry_by_path("map-config.json"):
        entry = archive.get_entry_by_path("map-config.json")
        item = entry.get_item()
        raw_bytes = bytes(item.content)
        map_config = json.loads(raw_bytes.decode("utf-8"))

    sources = map_config.get("sources") or {}
    vector_template = sources.get("vector") or "tiles/{z}/{x}/{y}.pbf"
    zim_name = meta.get("Name") or zim_path.stem
    title = map_config.get("title") or meta.get("Title") or zim_name

    return {
        "found": True,
        "zim_path": str(zim_path),
        "name": zim_name,
        "title": title,
        "region": map_config.get("region"),
        "bounds": map_config.get("bounds"),
        "vector_max_zoom": map_config.get("vectorMaxZoom", 14),
        "vector_tile_template": vector_template,
        "entry_count": int(archive.all_entry_count),
        "size_bytes": zim_path.stat().st_size,
        "metadata": meta,
        "map_config": map_config,
    }


def build_map_config(
    *,
    region: str = PILOT_REGION,
    title: str = PILOT_TITLE,
    bounds: tuple[float, float, float, float] = PILOT_BBOX,
    center: tuple[float, float] | None = None,
    zoom: float = 12.5,
    base_max_zoom: int = 13,
    lidar_min_zoom: int = 14,
    lidar_max_zoom: int = 15,
    has_lidar: bool = True,
    has_compare_30m: bool = True,
    has_bundled_vector: bool = False,
    vector_tile_template: str = "land-tiles/{z}/{x}/{y}.pbf",
    poi_geojson_rel: str = "data/backcountry_pois.geojson",
    hydrography_geojson_rel: str | None = None,
    uhd_bounds: tuple[float, float, float, float] | None = None,
    uhd_lidar_max_zoom: int | None = None,
    pmtiles_rel: str | None = "terrazim_yosemite_terrain.pmtiles",
    streetzim_integration: dict[str, Any] | None = None,
    build_date: str | None = None,
) -> dict[str, Any]:
    """Build TerraZIM `map-config.json` compatible with viewer and StreetZIM sibling discovery."""
    w, s, e, n = bounds
    resolved_center = list(center) if center is not None else [round((w + e) / 2.0, 5), round((s + n) / 2.0, 5)]
    date_str = build_date or datetime.now(timezone.utc).strftime("%Y%m%d")

    sources: dict[str, str] = {
        "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
        "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp",
        "terrainCompare30m": "tiles/terrain-30m-compare/{z}/{x}/{y}.webp",
        "pois": poi_geojson_rel,
        "backcountryPois": poi_geojson_rel,
    }
    if hydrography_geojson_rel:
        sources["hydrography"] = hydrography_geojson_rel
    if pmtiles_rel:
        sources["pmtiles"] = pmtiles_rel
    if has_bundled_vector:
        sources["land"] = vector_tile_template
        sources["vector"] = vector_tile_template

    integration = streetzim_integration or {
        "mode": "bundled" if has_bundled_vector else "sibling_probe",
        "sibling_candidates": [
            "../streetzim_us_ca/map-config.json",
            "../streetzim/map-config.json",
            "/content/streetzim/map-config.json",
        ],
        "bundled_vector": has_bundled_vector,
        "bundled_poi_layers": [poi_geojson_rel],
    }

    cfg_dict: dict[str, Any] = {
        "schema": "terrazim.map-config.v1",
        "region": region,
        "title": title,
        "bounds": [w, s, e, n],
        "center": resolved_center,
        "zoom": zoom,
        "terrainMinZoom": 8,
        "terrainMaxZoom": base_max_zoom,
        "lidarMinZoom": lidar_min_zoom,
        "lidarMaxZoom": lidar_max_zoom,
        "hasLidar": has_lidar,
        "hasCompare30m": has_compare_30m,
        "hasLandTiles": has_bundled_vector,
        "chartBuildDate": date_str,
        "datums": {
            "elevation": "NAVD88 / EGM96",
            "encoding": "mapbox-terrain-rgb",
        },
        "sources": sources,
        "streetzim_integration": integration,
    }
    if uhd_bounds is not None and uhd_lidar_max_zoom is not None:
        cfg_dict["uhdBounds"] = [float(v) for v in uhd_bounds]
        cfg_dict["uhdLidarMaxZoom"] = int(uhd_lidar_max_zoom)
    return cfg_dict


def merge_streetzim_layer(
    *,
    map_config: dict[str, Any] | None = None,
    streetzim_zim_path: Path | None = None,
    bundled_vector_dir: Path | None = None,
    bundled_poi_paths: Sequence[Path] | None = None,
    staging_dir: Path | None = None,
) -> dict[str, Any]:
    """Attach sibling StreetZIM metadata or bundled vector/POI layers into `map-config.json`.

    When `staging_dir` is provided, bundled POI files are copied into `staging_dir/data/`
    and `staging_dir/map-config.json` is written atomically.
    """
    cfg = dict(map_config) if map_config is not None else build_map_config()
    sources = dict(cfg.get("sources") or {})
    poi_layers: list[str] = []
    if sources.get("pois"):
        poi_layers.append(str(sources["pois"]))

    if bundled_poi_paths:
        for p in bundled_poi_paths:
            src = Path(p)
            if not src.exists():
                raise FileNotFoundError(f"Bundled POI file not found: {src}")
            rel = f"data/{src.name}"
            if rel not in poi_layers:
                poi_layers.append(rel)
            if staging_dir is not None:
                dest = Path(staging_dir) / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
        sources["pois"] = poi_layers[0]

    sibling_info: dict[str, Any] | None = None
    sibling_candidates = [
        "../streetzim_us_ca/map-config.json",
        "../streetzim/map-config.json",
        "/content/streetzim/map-config.json",
    ]
    if streetzim_zim_path is not None:
        sibling_info = inspect_streetzim_archive(streetzim_zim_path)
        sib_name = sibling_info["name"]
        cand = f"../{sib_name}/map-config.json"
        if cand not in sibling_candidates:
            sibling_candidates.insert(0, cand)

    has_bundled_vector = bundled_vector_dir is not None and Path(bundled_vector_dir).exists()
    if has_bundled_vector:
        sources["land"] = "land-tiles/{z}/{x}/{y}.pbf"
        sources["vector"] = "land-tiles/{z}/{x}/{y}.pbf"
        cfg["hasLandTiles"] = True

    if sibling_info and has_bundled_vector:
        mode = "sibling_and_bundled"
    elif sibling_info:
        mode = "sibling"
    elif has_bundled_vector:
        mode = "bundled"
    else:
        mode = "sibling_probe"

    integration: dict[str, Any] = {
        "mode": mode,
        "sibling_candidates": sibling_candidates,
        "bundled_vector": has_bundled_vector,
        "bundled_poi_layers": poi_layers,
    }
    if sibling_info is not None:
        integration["sibling_archive"] = {
            "name": sibling_info["name"],
            "title": sibling_info["title"],
            "region": sibling_info["region"],
            "bounds": sibling_info["bounds"],
            "vector_max_zoom": sibling_info["vector_max_zoom"],
            "vector_tile_template": sibling_info["vector_tile_template"],
            "entry_count": sibling_info["entry_count"],
        }

    cfg["sources"] = sources
    cfg["streetzim_integration"] = integration

    if staging_dir is not None:
        sdir = Path(staging_dir)
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "map-config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    return cfg
