"""Empirical storage estimator & ecosystem comparison matrix for TerraZIM.

Grounded in measured Yosemite pilot lossless WebP Mapbox Terrain-RGB tile sizes
(`dist/yosemite/manifest.json`) and verified Archive.org StreetZIM builds.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from terrazim.config import PILOT_MANIFEST_PATH, STORAGE_ESTIMATES_PATH

# Reference latitude (deg) for Web Mercator tile area density (Yosemite / mid-CONUS ~38 deg N)
REF_LAT_DEG = 38.0
EARTH_CIRCUMFERENCE_KM = 40075.016686
COS_REF_LAT = math.cos(math.radians(REF_LAT_DEG))

# Static WebGL viewer + workers + fonts + sprites + sample POI GeoJSON (~3.5 MB)
DEFAULT_VIEWER_OVERHEAD_BYTES = 3_500_000
# Global z0..z7 world overview pyramid (~21,845 tiles max, sparse/land-filtered ~18 MB)
DEFAULT_GLOBAL_OVERVIEW_BYTES = 18_000_000
# WebP q=75 satellite/aerial imagery (EOX S2 / USGS NAIP) average bytes/tile
IMAGERY_BYTES_PER_TILE = 24_000.0
# Trails + NHD hydrography per 25-mi operational ring (~6 MB)
BULLSEYE_TRAILS_NHD_BYTES_PER_SITE = 6_000_000
# StreetZIM vector-only density calibrated to per-state OpenMapTiles corpus
# (10.77 GB across all 51 US states; ~350 MB typical populated 150,000 km2 state)
STREETZIM_BYTES_PER_KM2 = 350_000_000 / 150_000.0
MILE_TO_KM = 1.609344

# T.REX Map Server hard single-bake limit
TREX_MAX_TILES_PER_BAKE = 40_000
TREX_MAX_AREA_KM2_PER_BAKE = 1_200.0  # ~40,000 tiles at z12..16
TREX_BYTES_PER_JPEG_TILE = 12_288  # ~12 KB JPEG tile
TREX_MAX_BAKE_BYTES = TREX_MAX_TILES_PER_BAKE * TREX_BYTES_PER_JPEG_TILE  # ~491.5 MB (~480 MB)

# Stock ATAK: raster imagery/topo .mbtiles z0..16 + raw CONUS DTED-2 (60-65 GB)
STOCK_ATAK_RASTER_BYTES_PER_TILE = 35_840  # ~35 KB/tile avg (NAIP/Topo JPEG+PNG)
STOCK_ATAK_CONUS_DTED2_BYTES = 62_500_000_000  # 62.5 GB (midpoint of 60-65 GB CONUS DTED-2)
STOCK_ATAK_DTED2_BYTES_PER_KM2 = STOCK_ATAK_CONUS_DTED2_BYTES / 8_000_000.0  # 7,812.5 B/km2

# Default lossless WebP bytes/tile before Yosemite manifest calibration
DEFAULT_BYTES_PER_TILE: dict[str, float] = {
    "z0_11_30m": 22_000.0,
    "z12_10m": 35_458.0,
    "z13_10m": 52_491.0,
    "z14_1m": 38_726.0,
    "z15_1m": 27_162.0,
}


def tiles_per_km2_at_zoom(z: int) -> float:
    """Theoretical Web Mercator tile density (tiles/km2) at `REF_LAT_DEG`."""
    tile_width_km = (EARTH_CIRCUMFERENCE_KM * COS_REF_LAT) / (2**z)
    return 1.0 / (tile_width_km * tile_width_km)


SCALES: dict[str, dict[str, Any]] = {
    "city": {
        "id": "city",
        "label": "City / Metro Core",
        "area_km2": 500.0,
        "example": "San Francisco / Yosemite Corridor",
        "default_lidar_pct": 100.0,
        "streetzim_bytes": 12_000_000,  # ~12 MB vector-only city core
        "nomad_pmtiles_bytes": 22_000_000,  # ~22 MB flat vector
        "overview_factor": 0.15,  # regional overview subset
    },
    "county_forest": {
        "id": "county_forest",
        "label": "County / National Forest",
        "area_km2": 3_500.0,
        "example": "Yosemite NP / District of Columbia",
        "default_lidar_pct": 50.0,
        "streetzim_bytes": 45_000_000,  # ~45 MB vector-only county/forest
        "nomad_pmtiles_bytes": 90_000_000,  # ~90 MB flat vector
        "overview_factor": 0.35,
    },
    "state": {
        "id": "state",
        "label": "State / Province",
        "area_km2": 150_000.0,
        "example": "California / Colorado",
        "default_lidar_pct": 20.0,
        "streetzim_bytes": 350_000_000,  # ~350 MB vector-only state (51-state mean 211 MB; CA ~680 MB)
        "nomad_pmtiles_bytes": 1_400_000_000,  # ~1.4 GB flat vector
        "overview_factor": 0.70,
    },
    "region": {
        "id": "region",
        "label": "Multi-State Region",
        "area_km2": 1_200_000.0,
        "example": "US West / Pacific Northwest",
        "default_lidar_pct": 10.0,
        "streetzim_bytes": 2_400_000_000,  # ~2.40 GB vector-only multi-state region
        "nomad_pmtiles_bytes": 8_500_000_000,  # ~8.5 GB flat vector
        "overview_factor": 0.90,
    },
    "continent": {
        "id": "continent",
        "label": "Continent (CONUS)",
        "area_km2": 8_000_000.0,
        "example": "Contiguous United States (CONUS)",
        "default_lidar_pct": 5.0,
        "streetzim_bytes": 10_770_000_000,  # 10.77 GB measured 51/51 US vector-only StreetZIM corpus
        "nomad_pmtiles_bytes": 24_000_000_000,  # ~24.0 GB flat vector
        "overview_factor": 1.0,
    },
}

SCALE_ORDER: tuple[str, ...] = ("city", "county_forest", "state", "region", "continent")


def calibrate_unit_constants(manifest_path: Path | None = None) -> dict[str, Any]:
    """Derive unit `bytes_per_tile` and `bytes_per_km2` constants from `manifest.json`."""
    m_path = Path(manifest_path) if manifest_path is not None else PILOT_MANIFEST_PATH
    bpt = dict(DEFAULT_BYTES_PER_TILE)
    calibrated = False
    pilot_area_km2 = 117.4
    pilot_manifest_summary: dict[str, Any] | None = None

    if m_path.exists():
        try:
            manifest = json.loads(m_path.read_text(encoding="utf-8"))
            tiers = manifest.get("tiers") or {}
            base_z = (tiers.get("terrain-base") or {}).get("by_zoom") or {}
            lidar_z = (tiers.get("terrain-lidar") or {}).get("by_zoom") or {}

            # Use z11 measured bytes/tile (if full-coverage >= 10 KB/tile) or scaled 30m baseline
            if "11" in base_z and float(base_z["11"].get("bytes_per_tile", 0)) >= 10_000:
                bpt["z0_11_30m"] = float(base_z["11"]["bytes_per_tile"])
            if "12" in base_z and float(base_z["12"].get("bytes_per_tile", 0)) > 0:
                bpt["z12_10m"] = float(base_z["12"]["bytes_per_tile"])
            if "13" in base_z and float(base_z["13"].get("bytes_per_tile", 0)) > 0:
                bpt["z13_10m"] = float(base_z["13"]["bytes_per_tile"])
            if "14" in lidar_z and float(lidar_z["14"].get("bytes_per_tile", 0)) > 0:
                bpt["z14_1m"] = float(lidar_z["14"]["bytes_per_tile"])
            if "15" in lidar_z and float(lidar_z["15"].get("bytes_per_tile", 0)) > 0:
                bpt["z15_1m"] = float(lidar_z["15"]["bytes_per_tile"])

            pilot_area_km2 = float(manifest.get("area_km2") or pilot_area_km2)
            calibrated = True
            pilot_manifest_summary = {
                "region": manifest.get("region"),
                "area_km2": pilot_area_km2,
                "elev_min_m": manifest.get("elev_min_m"),
                "elev_max_m": manifest.get("elev_max_m"),
                "terrain_base": {
                    "tile_count": (tiers.get("terrain-base") or {}).get("tile_count"),
                    "total_bytes": (tiers.get("terrain-base") or {}).get("total_bytes"),
                    "bytes_per_tile": (tiers.get("terrain-base") or {}).get("bytes_per_tile"),
                    "bytes_per_km2": (tiers.get("terrain-base") or {}).get("bytes_per_km2"),
                },
                "terrain_lidar": {
                    "tile_count": (tiers.get("terrain-lidar") or {}).get("tile_count"),
                    "total_bytes": (tiers.get("terrain-lidar") or {}).get("total_bytes"),
                    "bytes_per_tile": (tiers.get("terrain-lidar") or {}).get("bytes_per_tile"),
                    "bytes_per_km2": (tiers.get("terrain-lidar") or {}).get("bytes_per_km2"),
                },
            }
        except Exception:
            pass

    # Effective tiles/km2 per zoom tier (geometric sum for z8..11 = 1.333 * density(z11))
    density_z8_11 = sum(tiles_per_km2_at_zoom(z) for z in (8, 9, 10, 11))
    density_z12 = tiles_per_km2_at_zoom(12)
    density_z13 = tiles_per_km2_at_zoom(13)
    density_z14 = tiles_per_km2_at_zoom(14)
    density_z15 = tiles_per_km2_at_zoom(15)
    density_z12_16 = sum(tiles_per_km2_at_zoom(z) for z in (12, 13, 14, 15, 16))
    density_z0_16 = sum(tiles_per_km2_at_zoom(z) for z in range(8, 17))

    bpk_30m = bpt["z0_11_30m"] * density_z8_11
    bpk_10m = (bpt["z12_10m"] * density_z12) + (bpt["z13_10m"] * density_z13)
    bpk_1m_lidar = (bpt["z14_1m"] * density_z14) + (bpt["z15_1m"] * density_z15)

    return {
        "calibrated_from_manifest": calibrated,
        "manifest_path": str(m_path),
        "pilot_summary": pilot_manifest_summary,
        "ref_lat_deg": REF_LAT_DEG,
        "bytes_per_tile": {k: round(v, 2) for k, v in bpt.items()},
        "tiles_per_km2": {
            "z8_11": round(density_z8_11, 6),
            "z12_13": round(density_z12 + density_z13, 6),
            "z14_15": round(density_z14 + density_z15, 6),
            "z12_16": round(density_z12_16, 6),
            "z8_16": round(density_z0_16, 6),
        },
        "bytes_per_km2": {
            "z0_11_30m": round(bpk_30m, 2),
            "z12_13_10m": round(bpk_10m, 2),
            "z14_15_1m_lidar": round(bpk_1m_lidar, 2),
            "trex_jpeg_z12_16": round(density_z12_16 * TREX_BYTES_PER_JPEG_TILE, 2),
            "stock_atak_raster_z0_16": round(density_z0_16 * STOCK_ATAK_RASTER_BYTES_PER_TILE, 2),
            "stock_atak_dted2": round(STOCK_ATAK_DTED2_BYTES_PER_KM2, 2),
        },
        "viewer_overhead_bytes": DEFAULT_VIEWER_OVERHEAD_BYTES,
        "global_overview_bytes": DEFAULT_GLOBAL_OVERVIEW_BYTES,
        "trex_max_tiles_per_bake": TREX_MAX_TILES_PER_BAKE,
        "trex_max_area_km2_per_bake": TREX_MAX_AREA_KM2_PER_BAKE,
        "trex_max_bake_bytes": TREX_MAX_BAKE_BYTES,
    }


def _human_size(num_bytes: float) -> str:
    if num_bytes < 1_000_000:
        return f"{num_bytes / 1_000.0:.1f} KB"
    if num_bytes < 1_000_000_000:
        return f"{num_bytes / 1_000_000.0:.1f} MB"
    if num_bytes < 1_000_000_000_000:
        return f"{num_bytes / 1_000_000_000.0:.2f} GB"
    return f"{num_bytes / 1_000_000_000_000.0:.2f} TB"


def estimate_terrazim_size(
    scale_id: str,
    *,
    lidar_coverage_pct: float = 100.0,
    include_streetzim: bool = False,
    constants: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute TerraZIM breakdown for `scale_id`, `lidar_coverage_pct` (0..100), and `include_streetzim`."""
    if scale_id not in SCALES:
        raise KeyError(f"Unknown scale_id {scale_id!r}; expected one of {SCALE_ORDER}")
    pct = max(0.0, min(100.0, float(lidar_coverage_pct)))
    c = constants or calibrate_unit_constants()
    s = SCALES[scale_id]
    area = float(s["area_km2"])
    bpk = c["bytes_per_km2"]

    overview_bytes = int(round(c["global_overview_bytes"] * s["overview_factor"]))
    tier_30m_bytes = overview_bytes + int(round(area * bpk["z0_11_30m"]))
    tier_10m_bytes = int(round(area * bpk["z12_13_10m"]))
    tier_lidar_bytes = int(round(area * (pct / 100.0) * bpk["z14_15_1m_lidar"]))
    viewer_bytes = int(c["viewer_overhead_bytes"])
    streetzim_bytes = int(s["streetzim_bytes"]) if include_streetzim else 0

    total_bytes = tier_30m_bytes + tier_10m_bytes + tier_lidar_bytes + viewer_bytes + streetzim_bytes
    return {
        "scale_id": scale_id,
        "area_km2": area,
        "lidar_coverage_pct": pct,
        "include_streetzim": bool(include_streetzim),
        "breakdown_bytes": {
            "tier_30m_z0_11": tier_30m_bytes,
            "tier_10m_z12_13": tier_10m_bytes,
            "tier_1m_lidar_z14_15": tier_lidar_bytes,
            "viewer_and_pois": viewer_bytes,
            "streetzim_addon": streetzim_bytes,
        },
        "total_bytes": total_bytes,
        "total_human": _human_size(total_bytes),
    }


def compare_ecosystems(
    scale_id: str,
    *,
    lidar_coverage_pct: float | None = None,
    include_streetzim: bool = True,
    constants: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare TerraZIM against T.REX, Stock ATAK, Project N.O.M.A.D., and StreetZIM Standalone."""
    if scale_id not in SCALES:
        raise KeyError(f"Unknown scale_id {scale_id!r}; expected one of {SCALE_ORDER}")
    c = constants or calibrate_unit_constants()
    s = SCALES[scale_id]
    area = float(s["area_km2"])
    pct = float(s["default_lidar_pct"]) if lidar_coverage_pct is None else float(lidar_coverage_pct)
    bpk = c["bytes_per_km2"]

    tz = estimate_terrazim_size(
        scale_id,
        lidar_coverage_pct=pct,
        include_streetzim=include_streetzim,
        constants=c,
    )

    # 1. T.REX Map Server (ATAK JPEG .mbtiles Bake: hard 40,000-tile cap ≈ 1,200 km2 / ~480 MB)
    trex_raw_tiles = area * c["tiles_per_km2"]["z12_16"]
    bakes_required = max(1, int(math.ceil(max(trex_raw_tiles / TREX_MAX_TILES_PER_BAKE, area / TREX_MAX_AREA_KM2_PER_BAKE))))
    trex_multi_bake_bytes = int(round(area * bpk["trex_jpeg_z12_16"]))
    trex_single_bake_bytes = min(TREX_MAX_BAKE_BYTES, trex_multi_bake_bytes)

    # 2. Stock ATAK (Raster .mbtiles z0..16 + raw CONUS DTED-2 60-65 GB)
    stock_raster_bytes = int(round(area * bpk["stock_atak_raster_z0_16"]))
    stock_dted2_bytes = int(round(area * bpk["stock_atak_dted2"]))
    # Minimum 1-degree DTED-2 cell pack (~85 MB) even for small AOIs
    stock_dted2_bytes = max(85_000_000, stock_dted2_bytes)
    stock_total_bytes = stock_raster_bytes + stock_dted2_bytes

    # 3. Project N.O.M.A.D. (Protomaps flat vector .pmtiles, no elevation)
    nomad_bytes = int(s["nomad_pmtiles_bytes"])

    # 4. StreetZIM Standalone (OSM + 30m DEM, no 1m LiDAR)
    streetzim_standalone_bytes = int(s["streetzim_bytes"])

    return {
        "scale": {
            "id": scale_id,
            "label": s["label"],
            "area_km2": area,
            "example": s["example"],
            "lidar_coverage_pct": pct,
            "include_streetzim": bool(include_streetzim),
        },
        "platforms": {
            "terrazim": {
                "name": "TerraZIM",
                "total_bytes": tz["total_bytes"],
                "total_human": tz["total_human"],
                "breakdown_bytes": tz["breakdown_bytes"],
                "has_elevation": True,
                "elevation_resolution_m": 1.0 if pct > 0 else 10.0,
                "has_1m_lidar": pct > 0,
                "has_3d_relief": True,
                "has_los_profiler": True,
                "has_atak_mbtiles_export": True,
                "has_streetzim_vectors": bool(include_streetzim),
            },
            "trex_map_server": {
                "name": "T.REX Map Server (ATAK JPEG .mbtiles)",
                "single_bake_bytes": trex_single_bake_bytes,
                "single_bake_human": _human_size(trex_single_bake_bytes),
                "multi_bake_total_bytes": trex_multi_bake_bytes,
                "multi_bake_total_human": _human_size(trex_multi_bake_bytes),
                "bakes_required": bakes_required,
                "single_bake_capped": area > TREX_MAX_AREA_KM2_PER_BAKE,
                "max_tiles_per_bake": TREX_MAX_TILES_PER_BAKE,
                "has_elevation": False,
                "has_1m_lidar": False,
                "notes": (
                    f"Single bake capped at {TREX_MAX_TILES_PER_BAKE:,} tiles (~1,200 km2 / ~480 MB); "
                    f"requires {bakes_required:,} manual bakes for full coverage."
                ),
            },
            "stock_atak": {
                "name": "Stock ATAK (Raster .mbtiles z0-16 + DTED-2)",
                "raster_mbtiles_bytes": stock_raster_bytes,
                "dted2_bytes": stock_dted2_bytes,
                "total_bytes": stock_total_bytes,
                "total_human": _human_size(stock_total_bytes),
                "has_elevation": True,
                "elevation_resolution_m": 30.0,
                "has_1m_lidar": False,
                "savings_vs_stock_pct": round(
                    (1.0 - (tz["total_bytes"] / stock_total_bytes)) * 100.0, 2
                ),
            },
            "project_nomad": {
                "name": "Project N.O.M.A.D. (Protomaps .pmtiles)",
                "total_bytes": nomad_bytes,
                "total_human": _human_size(nomad_bytes),
                "has_elevation": False,
                "has_1m_lidar": False,
                "has_streetzim_vectors": True,
                "notes": "Compact flat vector basemap only; no elevation DEM, hillshade, slope, or LOS.",
            },
            "streetzim_standalone": {
                "name": "StreetZIM Standalone (OSM + 30m DEM)",
                "total_bytes": streetzim_standalone_bytes,
                "total_human": _human_size(streetzim_standalone_bytes),
                "has_elevation": True,
                "elevation_resolution_m": 30.0,
                "has_1m_lidar": False,
                "has_streetzim_vectors": True,
                "notes": "Verified Archive.org baseline (DC 137 MB, CA 2.93 GB, CONUS 34.88 GB); 30m DEM only.",
            },
        },
    }


def generate_storage_estimates_json(
    output_path: Path | None = None,
    *,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Generate `docs/storage_estimates.json` with calibrated constants and 5-scale matrix."""
    out = Path(output_path or STORAGE_ESTIMATES_PATH)
    constants = calibrate_unit_constants(manifest_path)

    matrix: dict[str, Any] = {}
    for sid in SCALE_ORDER:
        default_pct = SCALES[sid]["default_lidar_pct"]
        matrix[sid] = {
            "recommended": compare_ecosystems(
                sid,
                lidar_coverage_pct=default_pct,
                include_streetzim=True,
                constants=constants,
            ),
            "lidar_100_elevation_only": compare_ecosystems(
                sid,
                lidar_coverage_pct=100.0,
                include_streetzim=False,
                constants=constants,
            ),
            "lidar_100_with_streetzim": compare_ecosystems(
                sid,
                lidar_coverage_pct=100.0,
                include_streetzim=True,
                constants=constants,
            ),
            "lidar_0_base_only": compare_ecosystems(
                sid,
                lidar_coverage_pct=0.0,
                include_streetzim=False,
                constants=constants,
            ),
        }

    payload: dict[str, Any] = {
        "schema": "terrazim.storage-estimates.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scale_order": list(SCALE_ORDER),
        "scales": SCALES,
        "unit_constants": constants,
        "archive_org_streetzim_benchmarks": {
            "district_of_columbia": {"bytes": 137_000_000, "label": "137 MB"},
            "california": {"bytes": 2_930_000_000, "label": "2.93 GB"},
            "conus": {"bytes": 34_880_000_000, "label": "34.88 GB"},
        },
        "matrix": matrix,
    }

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def estimate_bullseye_profile(
    num_locations: int = 1,
    *,
    include_imagery: bool = True,
    include_streetzim: bool = True,
    include_viewer: bool = False,
    overlap_factor: float = 1.0,
    constants: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare 1-4 PACE Bullseye concentric ring storage vs uniform 1m LiDAR + 30cm imagery coverage.

    Default concentric rings per PACE pin:
      - 1 mi core (8.14 km2): 1m LiDAR (z15-16) + 30cm imagery (z18-19)
      - 5 mi inner (203.42 km2): 1m LiDAR (z14-15) + 60cm imagery (z17)
      - 25 mi operational (5,085.43 km2): 10m terrain (z12-13) + trails & NHD hydrography
      - 100 mi regional (81,366.88 km2): 30m terrain (z8-11) + StreetZIM vectors
    """
    n_locs = int(num_locations)
    if n_locs < 1 or n_locs > 4:
        raise ValueError(f"num_locations must be between 1 and 4 (PACE), got {num_locations!r}")
    ov = float(overlap_factor)
    if not math.isfinite(ov) or ov <= 0.0 or ov > 1.0:
        raise ValueError(f"overlap_factor must be in (0, 1], got {overlap_factor!r}")

    c = constants or calibrate_unit_constants()
    bpt = c["bytes_per_tile"]
    eff_sites = 1.0 + (n_locs - 1) * ov

    area_1mi = math.pi * (1.0 * MILE_TO_KM) ** 2
    area_5mi = math.pi * (5.0 * MILE_TO_KM) ** 2
    area_25mi = math.pi * (25.0 * MILE_TO_KM) ** 2
    area_100mi = math.pi * (100.0 * MILE_TO_KM) ** 2

    # Per-site ring byte calculations
    # 1 mi core: z15-16 1m LiDAR + optional z18-19 30cm imagery
    d_z15_16 = tiles_per_km2_at_zoom(15) + tiles_per_km2_at_zoom(16)
    d_z18_19 = tiles_per_km2_at_zoom(18) + tiles_per_km2_at_zoom(19)
    r1_terrain = area_1mi * d_z15_16 * bpt["z15_1m"]
    r1_imagery = (area_1mi * d_z18_19 * IMAGERY_BYTES_PER_TILE) if include_imagery else 0.0

    # 5 mi inner ring: z14-15 1m LiDAR + optional z17 60cm imagery
    d_z14_15 = tiles_per_km2_at_zoom(14) + tiles_per_km2_at_zoom(15)
    d_z17 = tiles_per_km2_at_zoom(17)
    r5_terrain = area_5mi * d_z14_15 * bpt["z14_1m"]
    r5_imagery = (area_5mi * d_z17 * IMAGERY_BYTES_PER_TILE) if include_imagery else 0.0

    # 25 mi operational ring: z12-13 10m terrain + trails & NHD
    r25_terrain = area_25mi * (
        tiles_per_km2_at_zoom(12) * bpt["z12_10m"] + tiles_per_km2_at_zoom(13) * bpt["z13_10m"]
    )
    r25_vectors = BULLSEYE_TRAILS_NHD_BYTES_PER_SITE if include_streetzim else 0.0

    # 100 mi regional surround: z8-11 30m terrain + StreetZIM regional vectors
    d_z8_11 = sum(tiles_per_km2_at_zoom(z) for z in (8, 9, 10, 11))
    r100_terrain = area_100mi * d_z8_11 * bpt["z0_11_30m"]
    r100_vectors = (area_100mi * STREETZIM_BYTES_PER_KM2) if include_streetzim else 0.0

    rings = [
        {
            "id": "core_1mi",
            "radius_mi": 1,
            "label": "1 mi Core (30cm Imagery + 1m LiDAR z15-16)",
            "area_km2": round(area_1mi * eff_sites, 2),
            "terrain_bytes": int(round(r1_terrain * eff_sites)),
            "imagery_bytes": int(round(r1_imagery * eff_sites)),
            "vector_bytes": 0,
            "total_bytes": int(round((r1_terrain + r1_imagery) * eff_sites)),
        },
        {
            "id": "inner_5mi",
            "radius_mi": 5,
            "label": "5 mi Inner Ring (60cm Imagery + 1m LiDAR z14-15)",
            "area_km2": round(area_5mi * eff_sites, 2),
            "terrain_bytes": int(round(r5_terrain * eff_sites)),
            "imagery_bytes": int(round(r5_imagery * eff_sites)),
            "vector_bytes": 0,
            "total_bytes": int(round((r5_terrain + r5_imagery) * eff_sites)),
        },
        {
            "id": "operational_25mi",
            "radius_mi": 25,
            "label": "25 mi Operational (10m Terrain z12-13 + Trails & NHD)",
            "area_km2": round(area_25mi * eff_sites, 2),
            "terrain_bytes": int(round(r25_terrain * eff_sites)),
            "imagery_bytes": 0,
            "vector_bytes": int(round(r25_vectors * eff_sites)),
            "total_bytes": int(round((r25_terrain + r25_vectors) * eff_sites)),
        },
        {
            "id": "regional_100mi",
            "radius_mi": 100,
            "label": "100 mi Surround (30m Terrain z8-11 + StreetZIM)",
            "area_km2": round(area_100mi * eff_sites, 2),
            "terrain_bytes": int(round(r100_terrain * eff_sites)),
            "imagery_bytes": 0,
            "vector_bytes": int(round(r100_vectors * eff_sites)),
            "total_bytes": int(round((r100_terrain + r100_vectors) * eff_sites)),
        },
    ]
    for r in rings:
        r["total_human"] = _human_size(r["total_bytes"])

    viewer_bytes = int(c["viewer_overhead_bytes"]) if include_viewer else 0
    bullseye_total_bytes = sum(r["total_bytes"] for r in rings) + viewer_bytes

    # Uniform full-resolution comparison across the same operational 100-mi footprint
    total_footprint_km2 = area_100mi * eff_sites
    d_z14_16 = tiles_per_km2_at_zoom(14) + tiles_per_km2_at_zoom(15) + tiles_per_km2_at_zoom(16)
    d_z17_19 = tiles_per_km2_at_zoom(17) + tiles_per_km2_at_zoom(18) + tiles_per_km2_at_zoom(19)
    uniform_30m_10m = total_footprint_km2 * (
        d_z8_11 * bpt["z0_11_30m"]
        + tiles_per_km2_at_zoom(12) * bpt["z12_10m"]
        + tiles_per_km2_at_zoom(13) * bpt["z13_10m"]
    )
    uniform_lidar_1m = total_footprint_km2 * d_z14_16 * bpt["z15_1m"]
    uniform_imagery_30cm = (total_footprint_km2 * d_z17_19 * IMAGERY_BYTES_PER_TILE) if include_imagery else 0.0
    uniform_vectors = (total_footprint_km2 * STREETZIM_BYTES_PER_KM2) if include_streetzim else 0.0
    uniform_total_bytes = int(round(uniform_30m_10m + uniform_lidar_1m + uniform_imagery_30cm + uniform_vectors)) + viewer_bytes

    savings_bytes = max(0, uniform_total_bytes - bullseye_total_bytes)
    savings_pct = round((savings_bytes / uniform_total_bytes) * 100.0, 2) if uniform_total_bytes > 0 else 0.0
    reduction_factor = round(uniform_total_bytes / max(1, bullseye_total_bytes), 1)

    return {
        "schema": "terrazim.bullseye-profile.v1",
        "num_locations": n_locs,
        "pace_roles": ["primary", "alternate", "contingency", "emergency"][:n_locs],
        "overlap_factor": ov,
        "include_imagery": bool(include_imagery),
        "include_streetzim": bool(include_streetzim),
        "include_viewer": bool(include_viewer),
        "total_footprint_km2": round(total_footprint_km2, 2),
        "rings": rings,
        "viewer_overhead_bytes": viewer_bytes,
        "bullseye_total_bytes": bullseye_total_bytes,
        "bullseye_total_human": _human_size(bullseye_total_bytes),
        "uniform_total_bytes": uniform_total_bytes,
        "uniform_total_human": _human_size(uniform_total_bytes),
        "uniform_breakdown_bytes": {
            "terrain_30m_10m": int(round(uniform_30m_10m)),
            "lidar_1m_z14_16": int(round(uniform_lidar_1m)),
            "imagery_30cm_z17_19": int(round(uniform_imagery_30cm)),
            "streetzim_vectors": int(round(uniform_vectors)),
        },
        "savings_bytes": savings_bytes,
        "savings_human": _human_size(savings_bytes),
        "savings_pct": savings_pct,
        "reduction_factor": reduction_factor,
    }


# ---------------------------------------------------------------------------
# Layer Store Cart & Unified Area Scope Estimator (Proposal 2 + Smart Split)
# ---------------------------------------------------------------------------

FAT32_MAX_SINGLE_FILE_BYTES = 4_294_967_295  # 4 GiB - 1 byte
UHD_EXPLOSION_AREA_KM2 = 100.0
CURRENT_VIEW_WIDE_AREA_KM2 = 100.0
CURRENT_VIEW_VERY_WIDE_AREA_KM2 = 2_500.0
DEFAULT_REGION_AREA_KM2 = 150_000.0  # State-scale baseline (e.g. CA / CO)

PACE_RING_RADII_MI: dict[str, float] = {
    "P": 1.0,
    "A": 5.0,
    "C": 25.0,
    "E": 100.0,
}

# Canonical store layer profiles calibrated to Yosemite 1m LiDAR + Archive.org StreetZIM + MarineZIM FL Keys
LAYER_STORE_CATALOG: dict[str, dict[str, Any]] = {
    "basemap": {
        "id": "basemap",
        "name": "Global World Base Map",
        "category": "terrain",
        "zoom_range": "z0–z6",
        "default_max_zoom": 6,
        "min_zoom": 0,
        "fixed_bytes": 12_500_000,
        "bytes_per_km2": 0.0,
        "full_region_bytes": 12_500_000,
        "default_pace_rings": ["P", "A", "C", "E"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("openmapzim_world_base", "nosignal_basemap", "openmapzim_basemap"),
        "idx_tiers": ("basemap",),
    },
    "terrain_base": {
        "id": "terrain_base",
        "name": "Regional Base Elevation (30m & 10m)",
        "category": "terrain",
        "zoom_range": "z8–z13",
        "default_max_zoom": 13,
        "min_zoom": 8,
        "fixed_bytes": 250_000,
        "bytes_per_km2": 4_461.0,  # ~136 B/km2 (z8-11) + ~4,325 B/km2 (z12-13)
        "full_region_bytes": 680_000_000,
        "default_pace_rings": ["P", "A", "C", "E"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("terrazim_", "nosignal_terrain_"),
        "idx_tiers": ("terrain-base",),
    },
    "terrain_lidar": {
        "id": "terrain_lidar",
        "name": "1m Bare-Earth LiDAR Elevation",
        "category": "terrain",
        "zoom_range": "z14–z15",
        "default_max_zoom": 15,
        "min_zoom": 14,
        "fixed_bytes": 150_000,
        "bytes_per_km2": 46_000.0,  # Calibrated 39.7-51.5 KB/km2 at 38N
        "full_region_bytes": 1_850_000_000,
        "default_pace_rings": ["P", "A"],
        "heavy_optional": False,
        "requires_layers": ["terrain_base"],
        "archive_prefixes": ("terrazim_", "nosignal_terrain_"),
        "idx_tiers": ("terrain-lidar",),
    },
    "terrain_uhd": {
        "id": "terrain_uhd",
        "name": "Ultra-HD 1m LiDAR Overlay (z16–z17)",
        "category": "terrain",
        "zoom_range": "z16–z17",
        "default_max_zoom": 17,
        "min_zoom": 16,
        "fixed_bytes": 200_000,
        "bytes_per_km2_z16": 185_000.0,
        "bytes_per_km2": 890_000.0,  # z16 (~185 KB/km2) + z17 (~705 KB/km2)
        "full_region_bytes": 4_850_000_000,  # Exceeds FAT32 4 GiB if unclipped across wide region
        "default_pace_rings": ["P"],
        "heavy_optional": True,
        "requires_layers": ["terrain_base", "terrain_lidar"],
        "archive_prefixes": ("nosignal_terrain_uhd_",),
        "idx_tiers": ("terrain-lidar", "terrain-uhd"),
    },
    "trails_fed": {
        "id": "trails_fed",
        "name": "Federal Trails, Fire Roads & MVUM",
        "category": "navigation",
        "zoom_range": "z8–z19 (MVT)",
        "default_max_zoom": 15,
        "min_zoom": 8,
        "fixed_bytes": 120_000,
        "bytes_per_km2": 700.0,
        "full_region_bytes": 48_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_trails_fed_",),
        "idx_tiers": ("trails", "vector"),
    },
    "trails_osm": {
        "id": "trails_osm",
        "name": "OSM Backcountry Trails (ODbL)",
        "category": "navigation",
        "zoom_range": "z8–z19 (MVT)",
        "default_max_zoom": 15,
        "min_zoom": 8,
        "fixed_bytes": 100_000,
        "bytes_per_km2": 600.0,
        "full_region_bytes": 42_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_trails_osm_",),
        "idx_tiers": ("trails", "vector"),
    },
    "pois_core": {
        "id": "pois_core",
        "name": "Offline POIs & Gazetteer (Permissive)",
        "category": "navigation",
        "zoom_range": "z8–z19 (SQLite+MVT)",
        "default_max_zoom": 15,
        "min_zoom": 8,
        "fixed_bytes": 180_000,
        "bytes_per_km2": 180.0,
        "full_region_bytes": 18_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_pois_core_",),
        "idx_tiers": ("pois",),
    },
    "pois_osm": {
        "id": "pois_osm",
        "name": "OSM Backcountry POIs (ODbL)",
        "category": "navigation",
        "zoom_range": "z8–z19",
        "default_max_zoom": 15,
        "min_zoom": 8,
        "fixed_bytes": 140_000,
        "bytes_per_km2": 140.0,
        "full_region_bytes": 14_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_pois_osm_",),
        "idx_tiers": ("pois",),
    },
    "streetzim": {
        "id": "streetzim",
        "name": "StreetZIM Roads & 3D Buildings",
        "category": "navigation",
        "zoom_range": "z0–z14 (MVT)",
        "default_max_zoom": 14,
        "min_zoom": 0,
        "fixed_bytes": 350_000,
        "bytes_per_km2": STREETZIM_BYTES_PER_KM2,
        "full_region_bytes": 680_000_000,  # Vector-only per-state (CA ~680 MB; 10.77 GB all 51 US states)
        "default_pace_rings": ["P", "A", "C", "E"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_streets_", "streetzim_", "osm-"),
        "idx_tiers": ("streets", "streetzim", "vector"),
    },
    "routing": {
        "id": "routing",
        "name": "Offline Turn-by-Turn Routing (SZCI v3, ODbL)",
        "category": "navigation",
        "zoom_range": "State Graph (SZCI v3)",
        "default_max_zoom": 14,
        "min_zoom": 0,
        "fixed_bytes": 4_000_000,
        "bytes_per_km2": 1_200.0,  # Zstd state-level routing packs (~180 MB typical state / us_highways backbone)
        "full_region_bytes": 180_000_000,
        "default_pace_rings": ["P", "A", "C", "E"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_routing_", "routing_"),
        "idx_tiers": (),
    },
    "addresses": {
        "id": "addresses",
        "name": "Overture Maps Street Addresses (CDLA-Permissive-2.0)",
        "category": "navigation",
        "zoom_range": "State Shards (Overture)",
        "default_max_zoom": 14,
        "min_zoom": 0,
        "fixed_bytes": 1_500_000,
        "bytes_per_km2": 320.0,  # 802 MB across all 51 US states (~25–60 MB CA/large state)
        "full_region_bytes": 50_000_000,
        "default_pace_rings": ["P", "A", "C", "E"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_addresses_", "addresses_", "overture_addresses_"),
        "idx_tiers": (),
    },
    "imagery": {
        "id": "imagery",
        "name": "Satellite & NAIP Aerial Imagery",
        "category": "imagery",
        "zoom_range": "z12–z19 (WebP)",
        "default_max_zoom": 17,
        "min_zoom": 10,
        "fixed_bytes": 250_000,
        "bytes_per_km2_z15": 38_000.0,
        "bytes_per_km2_z16": 165_000.0,
        "bytes_per_km2": 650_000.0,  # z17 NAIP 60cm
        "bytes_per_km2_z18": 2_600_000.0,
        "bytes_per_km2_z19": 10_400_000.0,
        "full_region_bytes": 4_600_000_000,
        "default_pace_rings": ["P", "A"],
        "heavy_optional": True,
        "requires_layers": [],
        "archive_prefixes": ("terrazim_imagery_", "nosignal_imagery_"),
        "idx_tiers": ("imagery",),
    },
    "boundaries": {
        "id": "boundaries",
        "name": "Public Lands & Open Parcels",
        "category": "boundaries",
        "zoom_range": "z6–z19 (MVT)",
        "default_max_zoom": 15,
        "min_zoom": 6,
        "fixed_bytes": 150_000,
        "bytes_per_km2": 850.0,
        "full_region_bytes": 72_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_lands_",),
        "idx_tiers": ("boundaries", "lands"),
    },
    "landcover": {
        "id": "landcover",
        "name": "Land Cover & Canopy (ESA WorldCover)",
        "category": "imagery",
        "zoom_range": "z6–z13 (10m)",
        "default_max_zoom": 13,
        "min_zoom": 6,
        "fixed_bytes": 120_000,
        "bytes_per_km2": 3_400.0,
        "full_region_bytes": 42_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_landcover_",),
        "idx_tiers": ("landcover", "clutter"),
    },
    "marine_charts": {
        "id": "marine_charts",
        "name": "MarineZIM Nautical Charts (NOAA ENCs)",
        "category": "marine",
        "zoom_range": "z6–z15 (ENC)",
        "default_max_zoom": 15,
        "min_zoom": 6,
        "fixed_bytes": 500_000,
        "bytes_per_km2": 1_800.0,
        "full_region_bytes": 106_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_marine_charts_", "marinezim_"),
        "idx_tiers": ("marine-charts", "enc"),
    },
    "marine_bathy": {
        "id": "marine_bathy",
        "name": "MarineZIM Bathymetry (GEBCO / BlueTopo)",
        "category": "marine",
        "zoom_range": "z0–z15",
        "default_max_zoom": 15,
        "min_zoom": 0,
        "fixed_bytes": 400_000,
        "bytes_per_km2": 18_000.0,
        "full_region_bytes": 492_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_marine_bathy_", "marinezim_"),
        "idx_tiers": ("marine-bathy", "bathy"),
    },
    "marine_s102_uhd": {
        "id": "marine_s102_uhd",
        "name": "Marine S-102 UHD Bathymetry (z16–z17)",
        "category": "marine",
        "zoom_range": "z16–z17",
        "default_max_zoom": 17,
        "min_zoom": 16,
        "fixed_bytes": 250_000,
        "bytes_per_km2_z16": 155_000.0,
        "bytes_per_km2": 720_000.0,
        "full_region_bytes": 3_600_000_000,
        "default_pace_rings": ["P"],
        "heavy_optional": True,
        "requires_layers": ["marine_bathy"],
        "archive_prefixes": ("marinezim_s102_uhd_", "nosignal_marine_s102_uhd_"),
        "idx_tiers": ("marine-s102-uhd", "bathy"),
    },
    "ham": {
        "id": "ham",
        "name": "HamZIM Repeaters, SOTA & Callsigns",
        "category": "rf",
        "zoom_range": "Regional DB",
        "default_max_zoom": 14,
        "min_zoom": 4,
        "fixed_bytes": 6_500_000,
        "bytes_per_km2": 40.0,
        "full_region_bytes": 28_000_000,
        "default_pace_rings": ["P", "A", "C", "E"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("ham_",),
        "idx_tiers": ("ham",),
    },
    "rf_clutter": {
        "id": "rf_clutter",
        "name": "RF Clutter Attenuation (ITU-R P.833)",
        "category": "rf",
        "zoom_range": "z6–z13 (4-bit)",
        "default_max_zoom": 13,
        "min_zoom": 6,
        "fixed_bytes": 120_000,
        "bytes_per_km2": 3_200.0,
        "full_region_bytes": 38_000_000,
        "default_pace_rings": ["P", "A", "C"],
        "heavy_optional": False,
        "requires_layers": ["terrain_base"],
        "archive_prefixes": ("rf_clutter_", "nosignal_landcover_"),
        "idx_tiers": ("clutter", "landcover"),
    },
    "ui_pack": {
        "id": "ui_pack",
        "name": "Swappable UI Profile Pack (< 2 MB)",
        "category": "ui",
        "zoom_range": "UI Pack",
        "default_max_zoom": 19,
        "min_zoom": 0,
        "fixed_bytes": 420_000,
        "bytes_per_km2": 0.0,
        "full_region_bytes": 420_000,
        "default_pace_rings": ["P"],
        "heavy_optional": False,
        "requires_layers": [],
        "archive_prefixes": ("nosignal_ui_",),
        "idx_tiers": (),
    },
}

_LAYER_ID_ALIASES: dict[str, str] = {
    "world-base": "basemap",
    "world_base": "basemap",
    "terrain": "terrain_base",
    "terrain-base": "terrain_base",
    "terrain-lidar": "terrain_lidar",
    "terrain-lidar-1m": "terrain_lidar",
    "terrain-uhd": "terrain_uhd",
    "terrain-uhd-z16-z17": "terrain_uhd",
    "trails": "trails_fed",
    "trails-mvum": "trails_fed",
    "trails-fed": "trails_fed",
    "trails-osm": "trails_osm",
    "pois": "pois_core",
    "pois-gazetteer": "pois_core",
    "pois-core": "pois_core",
    "pois-osm": "pois_osm",
    "streetzim-vectors": "streetzim",
    "streets": "streetzim",
    "routing-szci": "routing",
    "szci-routing": "routing",
    "addresses-overture": "addresses",
    "address": "addresses",
    "imagery-satellite": "imagery",
    "satellite": "imagery",
    "landcover-worldcover": "landcover",
    "boundaries-public-lands": "boundaries",
    "lands": "boundaries",
    "marine": "marine_charts",
    "marinezim-charts": "marine_charts",
    "marine-charts": "marine_charts",
    "marinezim-bathy": "marine_bathy",
    "marine-bathy": "marine_bathy",
    "marine-s102-uhd": "marine_s102_uhd",
    "marine-uhd": "marine_s102_uhd",
    "hamzim-rf": "ham",
    "hamzim": "ham",
    "rf-clutter": "rf_clutter",
    "ui-profile-topo": "ui_pack",
    "ui-profile-trailrig": "ui_pack",
    "ui-profile-ridgeline": "ui_pack",
    "ui-pack": "ui_pack",
}

_REGION_SIZE_SCALE: dict[str, float] = {
    "us-ca-yosemite": 0.08,
    "yosemite": 0.08,
    "county_forest": 0.15,
    "city": 0.05,
    "us-ca": 1.0,
    "us-co": 0.85,
    "us-wa": 0.65,
    "us-ut": 0.70,
    "us-fl-keys": 0.35,
    "state": 1.0,
    "region": 2.4,
    "conus": 6.0,
}


def normalize_store_layer_id(raw_id: str) -> str:
    cleaned = str(raw_id or "").strip().lower()
    if cleaned in LAYER_STORE_CATALOG:
        return cleaned
    if cleaned in _LAYER_ID_ALIASES:
        return _LAYER_ID_ALIASES[cleaned]
    underscored = cleaned.replace("-", "_")
    if underscored in LAYER_STORE_CATALOG:
        return underscored
    return underscored


def _bbox_dimensions_and_area_km(bbox: tuple[float, float, float, float]) -> tuple[float, float, float]:
    west, south, east, north = bbox
    mid_lat = max(-85.0, min(85.0, (south + north) * 0.5))
    km_per_deg_lat = 111.132
    km_per_deg_lon = max(0.01, 111.320 * math.cos(math.radians(mid_lat)))
    width_km = abs(east - west) * km_per_deg_lon
    height_km = abs(north - south) * km_per_deg_lat
    return width_km, height_km, width_km * height_km


def _expand_bbox_km(bbox: tuple[float, float, float, float], buffer_km: float) -> tuple[float, float, float, float]:
    west, south, east, north = bbox
    buf = max(0.0, float(buffer_km))
    if buf <= 0.0:
        return bbox
    mid_lat = max(-85.0, min(85.0, (south + north) * 0.5))
    dlat = buf / 111.132
    dlon = buf / max(0.01, 111.320 * math.cos(math.radians(mid_lat)))
    return (
        max(-180.0, west - dlon),
        max(-85.0511, south - dlat),
        min(180.0, east + dlon),
        min(85.0511, north + dlat),
    )


def _approx_circle_polygon(lon: float, lat: float, radius_km: float, segments: int = 32) -> Any:
    from shapely.geometry import Polygon

    dlat = radius_km / 111.132
    dlon = radius_km / max(0.01, 111.320 * math.cos(math.radians(max(-85.0, min(85.0, lat)))))
    coords: list[tuple[float, float]] = []
    for i in range(segments):
        ang = (2.0 * math.pi * i) / segments
        coords.append((lon + dlon * math.cos(ang), lat + dlat * math.sin(ang)))
    coords.append(coords[0])
    return Polygon(coords)


def _shapely_geom_area_km2(geom: Any) -> float:
    if geom is None or geom.is_empty:
        return 0.0
    minx, miny, maxx, maxy = geom.bounds
    mid_lat = max(-85.0, min(85.0, (miny + maxy) * 0.5))
    km_per_deg_lat = 111.132
    km_per_deg_lon = max(0.01, 111.320 * math.cos(math.radians(mid_lat)))
    return float(geom.area) * km_per_deg_lat * km_per_deg_lon


def _parse_optional_polygon(raw_polygon: Any) -> Any | None:
    if raw_polygon is None:
        return None
    from shapely.geometry import Polygon, shape

    if isinstance(raw_polygon, dict):
        gtype = raw_polygon.get("type")
        if gtype == "Feature" and isinstance(raw_polygon.get("geometry"), dict):
            return shape(raw_polygon["geometry"])
        if gtype == "FeatureCollection" and isinstance(raw_polygon.get("features"), list):
            from shapely.ops import unary_union

            geoms = [shape(f["geometry"]) for f in raw_polygon["features"] if isinstance(f, dict) and f.get("geometry")]
            return unary_union(geoms) if geoms else None
        if gtype in ("Polygon", "MultiPolygon"):
            return shape(raw_polygon)
    if isinstance(raw_polygon, list) and len(raw_polygon) >= 3:
        # Either [[lon, lat], ...] or [[[lon, lat], ...]]
        first = raw_polygon[0]
        if isinstance(first, (list, tuple)) and len(first) >= 2 and isinstance(first[0], (int, float)):
            pts = [(float(p[0]), float(p[1])) for p in raw_polygon if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(pts) >= 3:
                if pts[0] != pts[-1]:
                    pts.append(pts[0])
                poly = Polygon(pts)
                return poly if poly.is_valid else poly.buffer(0)
        elif isinstance(first, list) and first:
            pts = [(float(p[0]), float(p[1])) for p in first if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(pts) >= 3:
                if pts[0] != pts[-1]:
                    pts.append(pts[0])
                poly = Polygon(pts)
                return poly if poly.is_valid else poly.buffer(0)
    return None


def _layer_density_for_zoom(spec: dict[str, Any], max_zoom: int, lat_deg: float) -> float:
    lat_scale = max(0.25, min(2.0, math.cos(math.radians(max(-80.0, min(80.0, lat_deg)))) / COS_REF_LAT))
    # Web Mercator tiles/km^2 scales inversely with cos^2(lat) relative to REF_LAT_DEG
    density_scale = 1.0 / (lat_scale * lat_scale)
    layer_id = spec["id"]
    if layer_id == "terrain_uhd":
        base = float(spec["bytes_per_km2_z16"]) if max_zoom <= 16 else float(spec["bytes_per_km2"])
    elif layer_id == "marine_s102_uhd":
        base = float(spec["bytes_per_km2_z16"]) if max_zoom <= 16 else float(spec["bytes_per_km2"])
    elif layer_id == "imagery":
        if max_zoom <= 15:
            base = float(spec["bytes_per_km2_z15"])
        elif max_zoom == 16:
            base = float(spec["bytes_per_km2_z16"])
        elif max_zoom == 17:
            base = float(spec["bytes_per_km2"])
        elif max_zoom == 18:
            base = float(spec["bytes_per_km2_z18"])
        else:
            base = float(spec["bytes_per_km2_z19"])
    else:
        base = float(spec.get("bytes_per_km2", 0.0))
    return base * density_scale


def _estimate_tiles_for_area(area_km2: float, min_zoom: int, max_zoom: int, lat_deg: float) -> int:
    if area_km2 <= 0.0:
        return 0
    cos_lat = max(0.15, math.cos(math.radians(max(-80.0, min(80.0, lat_deg)))))
    total = 0.0
    for z in range(max(0, min_zoom), min(19, max_zoom) + 1):
        tile_w = (EARTH_CIRCUMFERENCE_KM * cos_lat) / (2**z)
        total += area_km2 / (tile_w * tile_w)
    return max(1, int(round(total)))


def _scan_exact_idx_bytes_for_layer(
    spec: dict[str, Any],
    geom: Any,
    max_zoom: int,
    search_dirs: list[Path],
) -> tuple[int, int, set[tuple[str, int, int, int]]] | None:
    """Scan local `.zim.idx` files matching `spec` for exact tile byte sums intersecting `geom`."""
    if geom is None or geom.is_empty or not search_dirs:
        return None
    prefixes: tuple[str, ...] = spec.get("archive_prefixes") or ()
    idx_tiers: tuple[str, ...] = spec.get("idx_tiers") or ()
    if not prefixes or not idx_tiers:
        return None

    import mercantile
    from shapely.geometry import box

    minx, miny, maxx, maxy = geom.bounds
    matched_tiles: dict[tuple[str, int, int, int], int] = {}
    min_zoom = int(spec.get("min_zoom", 0))
    any_matching_idx = False

    for sdir in search_dirs:
        if not sdir.is_dir():
            continue
        for idx_path in sorted(sdir.glob("*.zim.idx")):
            low = idx_path.name.lower()
            if not any(low.startswith(p) for p in prefixes):
                continue
            # Avoid double-matching terrain_uhd archives as terrain_base/lidar
            if spec["id"] in ("terrain_base", "terrain_lidar") and "uhd" in low:
                continue
            try:
                data = json.loads(idx_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            bounds = data.get("bounds")
            if isinstance(bounds, (list, tuple)) and len(bounds) == 4:
                if bounds[2] < minx or bounds[0] > maxx or bounds[3] < miny or bounds[1] > maxy:
                    continue
            tiers = data.get("tiers")
            if not isinstance(tiers, dict):
                continue
            any_matching_idx = True
            for tname in idx_tiers:
                tmap = tiers.get(tname)
                if not isinstance(tmap, dict):
                    continue
                for key, entry in tmap.items():
                    if not isinstance(entry, list) or len(entry) != 2:
                        continue
                    length = int(entry[1])
                    if length <= 0:
                        continue
                    parts = str(key).split("/")
                    if len(parts) != 3:
                        continue
                    try:
                        z, x, y = int(parts[0]), int(parts[1]), int(parts[2])
                    except ValueError:
                        continue
                    if z < min_zoom or z > max_zoom:
                        continue
                    tb = mercantile.bounds(x, y, z)
                    if geom.intersects(box(tb.west, tb.south, tb.east, tb.north)):
                        matched_tiles[(tname, z, x, y)] = max(matched_tiles.get((tname, z, x, y), 0), length)

    if not any_matching_idx or not matched_tiles:
        return None
    total_bytes = sum(matched_tiles.values()) + 32_768  # ZIM header/index overhead
    return total_bytes, len(matched_tiles), set(matched_tiles.keys())


def estimate_layer_store_cart(
    request: dict[str, Any],
    *,
    search_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """Unified Layer Store estimator supporting Current View, PACE Rings, Polygon, PACE+Polygon, and Full Region."""
    from shapely.geometry import box
    from shapely.ops import unary_union

    area_mode = str(request.get("area_mode") or "").strip().lower()
    if area_mode not in ("current_view", "pace", "polygon", "pace_polygon", "full_region"):
        if request.get("pace_pins") and request.get("polygon"):
            area_mode = "pace_polygon"
        elif request.get("pace_pins") or request.get("locations"):
            area_mode = "pace"
        elif request.get("polygon") or request.get("geometry"):
            area_mode = "polygon"
        elif request.get("bbox"):
            area_mode = "current_view"
        elif request.get("region_id"):
            area_mode = "full_region"
        else:
            area_mode = "current_view"

    raw_layers = request.get("layers")
    layer_requests: list[dict[str, Any]] = []
    if isinstance(raw_layers, list) and raw_layers:
        for item in raw_layers:
            if isinstance(item, str):
                lid = normalize_store_layer_id(item)
                layer_requests.append({"id": lid})
            elif isinstance(item, dict) and item.get("id"):
                lid = normalize_store_layer_id(str(item["id"]))
                layer_requests.append(
                    {
                        "id": lid,
                        "max_zoom": int(item["max_zoom"]) if item.get("max_zoom") is not None else None,
                        "pace_rings": [str(r).upper() for r in item["pace_rings"]]
                        if isinstance(item.get("pace_rings"), list)
                        else None,
                    }
                )
    else:
        layer_requests = [{"id": "terrain_base"}, {"id": "terrain_lidar"}, {"id": "trails_fed"}]

    # Deduplicate layer requests preserving order
    seen_ids: set[str] = set()
    normalized_layers: list[dict[str, Any]] = []
    for lr in layer_requests:
        lid = lr["id"]
        if lid in seen_ids:
            continue
        seen_ids.add(lid)
        normalized_layers.append(lr)

    req_pace_rings_raw = request.get("pace_rings")
    global_pace_rings: list[str] = (
        [str(r).upper() for r in req_pace_rings_raw if str(r).upper() in PACE_RING_RADII_MI]
        if isinstance(req_pace_rings_raw, list) and req_pace_rings_raw
        else ["P", "A", "C", "E"]
    )

    buffer_km = max(0.0, float(request.get("buffer_km") or 0.0))
    region_id = str(request.get("region_id") or "").strip() or None
    region_scale = _REGION_SIZE_SCALE.get((region_id or "").lower(), 1.0)

    # Parse bbox / viewport
    raw_bbox = request.get("bbox")
    bbox_tuple: tuple[float, float, float, float] | None = None
    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        try:
            w, s, e, n = (float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3]))
            bbox_tuple = (min(w, e), min(s, n), max(w, e), max(s, n))
        except (TypeError, ValueError):
            bbox_tuple = None

    # Parse PACE pins
    raw_pins = request.get("pace_pins") or request.get("locations") or []
    pace_pins: list[dict[str, Any]] = []
    if isinstance(raw_pins, list):
        for p in raw_pins[:4]:
            if not isinstance(p, dict):
                continue
            try:
                lat = float(p["lat"])
                lon = float(p["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            pace_pins.append({"lat": lat, "lon": lon, "label": p.get("label")})
    if area_mode in ("pace", "pace_polygon") and not pace_pins:
        if bbox_tuple is not None:
            pace_pins = [{"lat": (bbox_tuple[1] + bbox_tuple[3]) * 0.5, "lon": (bbox_tuple[0] + bbox_tuple[2]) * 0.5}]
        else:
            pace_pins = [{"lat": 37.7459, "lon": -119.5332}]  # Yosemite Valley reference default

    # Parse custom polygon
    poly_geom = _parse_optional_polygon(request.get("polygon") or request.get("geometry"))
    if area_mode in ("polygon", "pace_polygon") and poly_geom is None and bbox_tuple is not None:
        poly_geom = box(*bbox_tuple)

    # Build geometries per area mode
    viewport_width_km: float | None = None
    viewport_height_km: float | None = None
    effective_bbox: list[float] | None = None
    primary_geom: Any = None
    pace_ring_geoms: dict[str, Any] = {}
    mid_lat = REF_LAT_DEG

    if area_mode == "current_view":
        if bbox_tuple is None:
            raise ValueError("area_mode='current_view' requires 'bbox' as [west, south, east, north].")
        expanded = _expand_bbox_km(bbox_tuple, buffer_km)
        w_km, h_km, area_km2 = _bbox_dimensions_and_area_km(expanded)
        viewport_width_km = round(w_km, 2)
        viewport_height_km = round(h_km, 2)
        effective_bbox = [round(v, 6) for v in expanded]
        primary_geom = box(*expanded)
        mid_lat = (expanded[1] + expanded[3]) * 0.5
    elif area_mode == "polygon":
        if poly_geom is None or poly_geom.is_empty:
            raise ValueError("area_mode='polygon' requires a valid 'polygon' (GeoJSON or [[lon,lat],...]) or 'bbox'.")
        primary_geom = poly_geom
        area_km2 = _shapely_geom_area_km2(primary_geom)
        effective_bbox = [round(float(v), 6) for v in primary_geom.bounds]
        mid_lat = (effective_bbox[1] + effective_bbox[3]) * 0.5
    elif area_mode in ("pace", "pace_polygon"):
        for rcode in ("P", "A", "C", "E"):
            r_km = PACE_RING_RADII_MI[rcode] * MILE_TO_KM
            circles = [_approx_circle_polygon(p["lon"], p["lat"], r_km) for p in pace_pins]
            pace_ring_geoms[rcode] = unary_union(circles)
        active_ring_geoms = [pace_ring_geoms[r] for r in global_pace_rings if r in pace_ring_geoms]
        pace_union = unary_union(active_ring_geoms) if active_ring_geoms else pace_ring_geoms["E"]
        if area_mode == "pace_polygon" and poly_geom is not None and not poly_geom.is_empty:
            primary_geom = unary_union([pace_union, poly_geom])
        else:
            primary_geom = pace_union
        area_km2 = _shapely_geom_area_km2(primary_geom)
        effective_bbox = [round(float(v), 6) for v in primary_geom.bounds]
        mid_lat = sum(p["lat"] for p in pace_pins) / len(pace_pins)
    else:  # full_region
        area_km2 = DEFAULT_REGION_AREA_KM2 * region_scale
        if bbox_tuple is not None:
            effective_bbox = [round(v, 6) for v in bbox_tuple]
            mid_lat = (bbox_tuple[1] + bbox_tuple[3]) * 0.5
            primary_geom = box(*bbox_tuple)

    sdirs = [Path(d) for d in (search_dirs or []) if Path(d).is_dir()]
    selected_id_set = {lr["id"] for lr in normalized_layers}

    layer_breakdown: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    total_bytes = 0
    total_tiles = 0
    total_dedup_saved = 0
    total_naive_sum = 0
    full_region_total_bytes = 0
    max_single_layer_bytes = 0

    for lr in normalized_layers:
        lid = lr["id"]
        spec = LAYER_STORE_CATALOG.get(lid)
        if spec is None:
            spec = {
                "id": lid,
                "name": lid.replace("_", " ").title(),
                "category": "navigation",
                "zoom_range": "z8–z15",
                "default_max_zoom": 15,
                "min_zoom": 8,
                "fixed_bytes": 150_000,
                "bytes_per_km2": 1_200.0,
                "full_region_bytes": 40_000_000,
                "default_pace_rings": ["P", "A", "C"],
                "heavy_optional": False,
                "requires_layers": [],
                "archive_prefixes": (),
                "idx_tiers": (),
            }

        max_zoom = int(lr["max_zoom"]) if lr.get("max_zoom") is not None else int(spec["default_max_zoom"])
        min_zoom = int(spec.get("min_zoom", 0))
        req_rings = lr.get("pace_rings")
        if req_rings:
            layer_rings = [r for r in req_rings if r in PACE_RING_RADII_MI]
        else:
            layer_rings = [r for r in spec["default_pace_rings"] if r in global_pace_rings] or list(
                spec["default_pace_rings"]
            )

        # Full region comparison size (use local matching archive size if present on disk)
        full_reg_bytes = int(round(float(spec["full_region_bytes"]) * region_scale))
        if spec["id"] in ("basemap", "ui_pack"):
            full_reg_bytes = int(spec["full_region_bytes"])
        elif sdirs and spec.get("archive_prefixes"):
            for sdir in sdirs:
                for zpath in sorted(sdir.glob("*.zim")):
                    low = zpath.name.lower()
                    if any(low.startswith(p) for p in spec["archive_prefixes"]):
                        if spec["id"] in ("terrain_base", "terrain_lidar") and "uhd" in low:
                            continue
                        if region_id and region_id.lower().replace("-", "_") not in low.replace("-", "_"):
                            continue
                        try:
                            full_reg_bytes = max(full_reg_bytes, int(zpath.stat().st_size))
                        except OSError:
                            pass

        full_region_total_bytes += full_reg_bytes

        # Layer effective geometry & area
        layer_geom: Any = primary_geom
        layer_area_km2 = area_km2
        layer_dedup_saved = 0
        layer_naive_bytes = 0
        exact_bytes: int | None = None
        source = "analytical_calibrated"
        tile_count = 0

        if area_mode == "full_region":
            est_bytes = full_reg_bytes
            if lid == "terrain_uhd" and max_zoom <= 16:
                est_bytes = int(round(full_reg_bytes * 0.24))
            elif lid == "marine_s102_uhd" and max_zoom <= 16:
                est_bytes = int(round(full_reg_bytes * 0.24))
            elif lid == "imagery" and max_zoom <= 15:
                est_bytes = int(round(full_reg_bytes * 0.12))
            tile_count = _estimate_tiles_for_area(min(area_km2, 5_000.0), min_zoom, min(max_zoom, 15), mid_lat)
            layer_naive_bytes = est_bytes
        elif area_mode == "pace":
            ring_geoms = [pace_ring_geoms[r] for r in layer_rings if r in pace_ring_geoms]
            layer_geom = unary_union(ring_geoms) if ring_geoms else primary_geom
            layer_area_km2 = _shapely_geom_area_km2(layer_geom)
            # Multi-pin overlap dedup savings
            naive_area = sum(
                math.pi * (max(PACE_RING_RADII_MI[r] for r in layer_rings) * MILE_TO_KM) ** 2
                for _ in pace_pins
            ) if layer_rings else layer_area_km2
            overlap_area = max(0.0, naive_area - layer_area_km2)
            density = _layer_density_for_zoom(spec, max_zoom, mid_lat)
            idx_scan = _scan_exact_idx_bytes_for_layer(spec, layer_geom, max_zoom, sdirs)
            if idx_scan is not None:
                exact_bytes, tile_count, _ = idx_scan
                est_bytes = exact_bytes
                source = "zim_idx_exact"
            else:
                est_bytes = int(round(spec["fixed_bytes"] + layer_area_km2 * density))
                tile_count = _estimate_tiles_for_area(layer_area_km2, min_zoom, max_zoom, mid_lat)
            layer_dedup_saved = int(round(overlap_area * density)) if overlap_area > 0.01 else 0
            layer_naive_bytes = est_bytes + layer_dedup_saved
        elif area_mode == "pace_polygon":
            ring_geoms = [pace_ring_geoms[r] for r in layer_rings if r in pace_ring_geoms]
            pace_layer_geom = unary_union(ring_geoms) if ring_geoms else primary_geom
            if poly_geom is not None and not poly_geom.is_empty:
                union_geom = unary_union([pace_layer_geom, poly_geom])
                inter_geom = pace_layer_geom.intersection(poly_geom)
                pace_area = _shapely_geom_area_km2(pace_layer_geom)
                poly_area = _shapely_geom_area_km2(poly_geom)
                union_area = _shapely_geom_area_km2(union_geom)
                overlap_area = max(0.0, _shapely_geom_area_km2(inter_geom))
                if overlap_area <= 0.0 and (pace_area + poly_area) > union_area:
                    overlap_area = (pace_area + poly_area) - union_area
            else:
                union_geom = pace_layer_geom
                union_area = _shapely_geom_area_km2(union_geom)
                overlap_area = 0.0
            layer_geom = union_geom
            layer_area_km2 = union_area
            density = _layer_density_for_zoom(spec, max_zoom, mid_lat)

            idx_union = _scan_exact_idx_bytes_for_layer(spec, union_geom, max_zoom, sdirs)
            if idx_union is not None:
                exact_bytes, tile_count, _ = idx_union
                est_bytes = exact_bytes
                source = "zim_idx_exact"
                if poly_geom is not None and not poly_geom.is_empty:
                    idx_pace = _scan_exact_idx_bytes_for_layer(spec, pace_layer_geom, max_zoom, sdirs)
                    idx_poly = _scan_exact_idx_bytes_for_layer(spec, poly_geom, max_zoom, sdirs)
                    if idx_pace is not None and idx_poly is not None:
                        naive = (idx_pace[0] - 32_768) + (idx_poly[0] - 32_768) + 32_768
                        layer_dedup_saved = max(0, naive - exact_bytes)
                        layer_naive_bytes = max(exact_bytes, naive)
                    else:
                        layer_naive_bytes = exact_bytes
                else:
                    layer_naive_bytes = exact_bytes
            else:
                est_bytes = int(round(spec["fixed_bytes"] + union_area * density))
                layer_dedup_saved = int(round(overlap_area * density))
                layer_naive_bytes = est_bytes + layer_dedup_saved
                tile_count = _estimate_tiles_for_area(union_area, min_zoom, max_zoom, mid_lat)
        else:  # current_view or polygon
            density = _layer_density_for_zoom(spec, max_zoom, mid_lat)
            idx_scan = _scan_exact_idx_bytes_for_layer(spec, primary_geom, max_zoom, sdirs)
            if idx_scan is not None:
                exact_bytes, tile_count, _ = idx_scan
                est_bytes = exact_bytes
                source = "zim_idx_exact"
            else:
                est_bytes = int(round(spec["fixed_bytes"] + area_km2 * density))
                tile_count = _estimate_tiles_for_area(area_km2, min_zoom, max_zoom, mid_lat)
            layer_naive_bytes = est_bytes

        # Fixed global/UI packs don't scale with area or dedup
        if lid in ("basemap", "ui_pack"):
            est_bytes = int(spec["fixed_bytes"])
            layer_dedup_saved = 0
            layer_naive_bytes = est_bytes

        layer_warn_codes: list[str] = []

        # Warning 1: UHD zoom explosion
        is_uhd_heavy = (
            lid in ("terrain_uhd", "marine_s102_uhd")
            or (lid == "imagery" and max_zoom >= 17)
        )
        if is_uhd_heavy and (layer_area_km2 > UHD_EXPLOSION_AREA_KM2 or est_bytes > 500_000_000):
            layer_warn_codes.append("uhd_zoom_explosion")
            warnings.append(
                {
                    "code": "uhd_zoom_explosion",
                    "severity": "critical" if est_bytes >= 1_000_000_000 else "warning",
                    "layer_id": lid,
                    "message": (
                        f"{spec['name']} (z{max_zoom}) over {layer_area_km2:,.1f} km² expands to "
                        f"{_human_size(est_bytes)} (4× per zoom level). Clamp UHD to 1 mi core or cap at z16."
                    ),
                    "suggested_actions": ["clamp_uhd_1mi", "clamp_z16", "switch_to_pace"],
                }
            )

        # Warning 2: FAT32 4 GiB single-file risk
        if est_bytes > FAT32_MAX_SINGLE_FILE_BYTES:
            layer_warn_codes.append("fat32_single_file_risk")
            warnings.append(
                {
                    "code": "fat32_single_file_risk",
                    "severity": "critical",
                    "layer_id": lid,
                    "message": (
                        f"{spec['name']} ({_human_size(est_bytes)}) exceeds the 4 GiB FAT32 single-file limit "
                        f"on microSD cards. Switch to exFAT/internal storage or slice a smaller area."
                    ),
                    "suggested_actions": ["use_exfat_or_internal", "clamp_z16", "switch_to_pace"],
                }
            )

        # Warning 3: Missing layer dependencies
        missing_deps = [dep for dep in spec.get("requires_layers", []) if dep not in selected_id_set]
        if missing_deps:
            layer_warn_codes.append("missing_dependency")
            warnings.append(
                {
                    "code": "missing_dependency",
                    "severity": "warning",
                    "layer_id": lid,
                    "missing_layers": missing_deps,
                    "message": (
                        f"{spec['name']} requires {', '.join(missing_deps)} to prevent blank terrain below z{min_zoom}."
                    ),
                    "suggested_actions": ["add_dependencies"],
                }
            )

        total_bytes += est_bytes
        total_tiles += tile_count
        total_dedup_saved += layer_dedup_saved
        total_naive_sum += layer_naive_bytes
        max_single_layer_bytes = max(max_single_layer_bytes, est_bytes)

        layer_breakdown.append(
            {
                "id": lid,
                "name": spec["name"],
                "category": spec["category"],
                "zoom_range": f"z{min_zoom}–z{max_zoom}" if lid not in ("ham", "ui_pack", "routing", "addresses") else spec["zoom_range"],
                "max_zoom": max_zoom,
                "pace_rings": layer_rings,
                "tile_count": tile_count,
                "estimated_bytes": est_bytes,
                "exact_bytes": exact_bytes,
                "full_region_bytes": full_reg_bytes,
                "source": source,
                "heavy_optional": bool(spec.get("heavy_optional", False)),
                "requires_layers": list(spec.get("requires_layers", [])),
                "warnings": layer_warn_codes,
            }
        )

    # Warning 4: Current View too wide
    has_uhd_or_imagery = any(
        item["id"] in ("terrain_uhd", "marine_s102_uhd", "imagery") for item in layer_breakdown
    )
    if area_mode == "current_view" and (
        (area_km2 > CURRENT_VIEW_WIDE_AREA_KM2 and has_uhd_or_imagery)
        or area_km2 > CURRENT_VIEW_VERY_WIDE_AREA_KM2
    ):
        warnings.append(
            {
                "code": "current_view_too_wide",
                "severity": "critical" if has_uhd_or_imagery else "warning",
                "message": (
                    f"Current View covers {area_km2:,.1f} km²"
                    + (
                        f" ({viewport_width_km:.1f} × {viewport_height_km:.1f} km)"
                        if viewport_width_km is not None and viewport_height_km is not None
                        else ""
                    )
                    + ". Clamp UHD to center 1 mi, switch to PACE Rings, or zoom in."
                ),
                "suggested_actions": ["clamp_uhd_1mi", "switch_to_pace", "zoom_in"],
            }
        )

    bundle_viewer = bool(request.get("bundle_viewer", False))
    include_alerts = bool(request.get("include_alerts", False))
    include_mbtiles = bool(request.get("include_mbtiles", False))
    viewer_bytes = 1_350_000 if bundle_viewer else 0
    alerts_bytes = 4_096 if include_alerts else 0
    mbtiles_bytes = int(round(total_bytes * 0.35)) if include_mbtiles else 0

    est_zim_bytes = total_bytes + viewer_bytes
    est_zip_bytes = int(round((est_zim_bytes + alerts_bytes + mbtiles_bytes) * 0.98)) + 4_096

    dedup_overlap_pct = (
        round((total_dedup_saved / total_naive_sum) * 100.0, 2) if total_naive_sum > 0 and total_dedup_saved > 0 else 0.0
    )
    savings_vs_full_pct = (
        round(max(0.0, (1.0 - (total_bytes / full_region_total_bytes)) * 100.0), 2)
        if full_region_total_bytes > 0
        else 0.0
    )

    resp: dict[str, Any] = {
        "schema": "nosignalmaps.mission-estimate.v1",
        "area_mode": area_mode,
        "area_km2": round(area_km2, 2),
        "bbox": effective_bbox,
        "region_id": region_id,
        "layer_breakdown": layer_breakdown,
        "total_bytes": est_zim_bytes,
        "estimated_zim_bytes": est_zim_bytes,
        "estimated_zip_bytes": est_zip_bytes,
        "tile_count": total_tiles,
        "dedup_saved_bytes": total_dedup_saved,
        "dedup_overlap_pct": dedup_overlap_pct,
        "full_region_total_bytes": full_region_total_bytes,
        "savings_vs_full_region_pct": savings_vs_full_pct,
        "fat32_max_single_file_bytes": FAT32_MAX_SINGLE_FILE_BYTES,
        "max_single_layer_bytes": max_single_layer_bytes,
        "warnings": warnings,
    }
    if viewport_width_km is not None and viewport_height_km is not None:
        resp["viewport_width_km"] = viewport_width_km
        resp["viewport_height_km"] = viewport_height_km
        resp["buffer_km"] = round(buffer_km, 3)
    return resp
