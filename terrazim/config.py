"""Configuration constants and verified public DEM URLs for TerraZIM."""

from __future__ import annotations

from pathlib import Path
from typing import Any

PROJECT_ROOT: Path = Path(__file__).resolve().parents[1]
DATA_DIR: Path = PROJECT_ROOT / "data"
DIST_DIR: Path = PROJECT_ROOT / "dist"
DOCS_DIR: Path = PROJECT_ROOT / "docs"
VIEWER_DIR: Path = PROJECT_ROOT / "viewer"

PILOT_REGION: str = "us-ca-yosemite"
PILOT_TITLE: str = "TerraZIM Yosemite Valley"
PILOT_BBOX: tuple[float, float, float, float] = (-119.65, 37.70, -119.50, 37.78)
PILOT_PAD_DEG: float = 0.015

PILOT_DATA_DIR: Path = DATA_DIR / "yosemite"
PILOT_DIST_DIR: Path = DIST_DIR / "yosemite"
PILOT_TILES_DIR: Path = PILOT_DIST_DIR / "tiles"
PILOT_MANIFEST_PATH: Path = PILOT_DIST_DIR / "manifest.json"
PILOT_PMTILES_PATH: Path = PILOT_DIST_DIR / "terrazim_yosemite_terrain.pmtiles"
PILOT_ZIM_PATH: Path = DIST_DIR / f"terrazim_{PILOT_REGION}.zim"
STORAGE_ESTIMATES_PATH: Path = DOCS_DIR / "storage_estimates.json"

COPERNICUS_30M_URL: str = (
    "https://copernicus-dem-30m.s3.amazonaws.com/"
    "Copernicus_DSM_COG_10_N37_00_W120_00_DEM/"
    "Copernicus_DSM_COG_10_N37_00_W120_00_DEM.tif"
)

USGS_10M_URL: str = (
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/"
    "TIFF/historical/n38w120/USGS_13_n38w120_20210701.tif"
)

USGS_1M_URLS: tuple[str, ...] = (
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1m/"
    "Projects/CA_YosemiteNP_2019_D19/TIFF/"
    "USGS_1M_11_x26y418_CA_YosemiteNP_2019_D19.tif",
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1m/"
    "Projects/CA_YosemiteNP_2019_D19/TIFF/"
    "USGS_1M_11_x26y419_CA_YosemiteNP_2019_D19.tif",
)

ELEVATION_SOURCES: dict[str, Any] = {
    "cop30": {
        "name": "Copernicus GLO-30 DEM (30m)",
        "resolution_m": 30.0,
        "zooms": [8, 9, 10, 11],
        "urls": [COPERNICUS_30M_URL],
    },
    "usgs10m": {
        "name": "USGS 3DEP 1/3 arc-second (~10m)",
        "resolution_m": 10.0,
        "zooms": [12, 13],
        "urls": [USGS_10M_URL],
    },
    "usgs1m": {
        "name": "USGS 3DEP 1m Bare-Earth LiDAR (CA_YosemiteNP_2019_D19)",
        "resolution_m": 1.0,
        "zooms": [14, 15],
        "urls": list(USGS_1M_URLS),
    },
}


def get_padded_bbox(
    bbox: tuple[float, float, float, float] = PILOT_BBOX,
    pad_deg: float = PILOT_PAD_DEG,
) -> tuple[float, float, float, float]:
    """Return `(west, south, east, north)` expanded by `pad_deg`."""
    w, s, e, n = bbox
    return (w - pad_deg, s - pad_deg, e + pad_deg, n + pad_deg)
