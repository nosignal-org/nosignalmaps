"""Full-US Preset B ImageryZIM region registry and open-source mask compiler.

Downloads and caches public-domain US Census TIGER 2020 Urban Areas, Gazetteer,
Population table, Coastline, and optional NOAA S-102 catalog GeoPackage, then
compiles deterministic Morton-ordered Coastal-UHD and Land/Shore-UHD worklists
with strict `(z, x, y)` coastal-wins deduplication (`T_land[z] = T_land_raw[z] - T_coastal[z]`).

All shapefile (`.shp`/`.dbf`), `.xlsx`, and GeoPackage (`.gpkg`) readers work
using only stdlib + `shapely`/`pyproj` (no mandatory `geopandas`/`fiona`/`pyogrio`).
"""

from __future__ import annotations

import csv
import io
import logging
import re
import sqlite3
import struct
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
from shapely import wkb as shapely_wkb
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from terrazim.config import DATA_DIR
from terrazim.fetch.tile_worklist import (
    DEFAULT_COASTAL_CHUNK_DEG,
    DEFAULT_COASTAL_INLAND_BUFFER_M,
    DEFAULT_COASTAL_SEAWARD_BUFFER_M,
    DEFAULT_LAND_CHUNK_DEG,
    DEFAULT_Z18_CHUNK_DEG,
    TileWorklist,
    build_coastal_mask,
    compile_worklist_from_masks,
    deduplicate_worklists,
    load_mask_geometry,
)
from terrazim.uhd_lidar import UHD_PACKS, UhdPackSpec

logger = logging.getLogger(__name__)

# Authoritative public-domain URLs (verified HTTP 200)
CENSUS_UAC20_URL = "https://www2.census.gov/geo/tiger/TIGER2020/UAC/tl_2020_us_uac20.zip"
CENSUS_GAZ_UA_ZIP_URL = (
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2020_Gazetteer/2020_Gaz_ua_national.zip"
)
CENSUS_UA_POP_XLSX_URL = "https://www2.census.gov/geo/docs/reference/ua/2020_Census_ua_list_all.xlsx"
CENSUS_COASTLINE_URL = "https://www2.census.gov/geo/tiger/TIGER2020/COASTLINE/tl_2020_us_coastline.zip"
NOAA_S102_S3_BUCKET_URL = "https://noaa-s102-pds.s3.amazonaws.com"
NOAA_S102_CATALOG_PREFIX = "ed3.0.0/_CATALOG/"

DEFAULT_MASK_CACHE_DIR = DATA_DIR / "imagery_uhd_masks"
SQMI_TO_KM2 = 2.589988110336
Z17_MIN_POP = 50_000
Z17_TOP_N_POP = 100
Z17_MIN_DENSITY_KM2 = 1_000.0

CONUS_48_STATES: tuple[str, ...] = (
    "AL", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI",
    "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY",
    "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN",
    "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
)
ALL_LAND_STATE_CODES: frozenset[str] = frozenset((*CONUS_48_STATES, "DC", "HI"))


@dataclass(frozen=True)
class ImageryUhdRegionSpec:
    """Regional Preset B build specification for Coastal-UHD or Land/Shore-UHD packs."""

    slug: str
    title: str
    kind: str  # "coastal" | "land"
    boxes: tuple[tuple[float, float, float, float], ...]
    states: tuple[str, ...] = field(default_factory=tuple)
    zooms: tuple[int, ...] = (14, 15, 16, 17)
    harbor_zoom: int | None = None
    harbor_z18_boxes: dict[str, tuple[float, float, float, float]] = field(default_factory=dict)
    chunk_deg: float = DEFAULT_COASTAL_CHUNK_DEG
    z18_chunk_deg: float = DEFAULT_Z18_CHUNK_DEG
    inland_buffer_m: float = DEFAULT_COASTAL_INLAND_BUFFER_M
    seaward_buffer_m: float = DEFAULT_COASTAL_SEAWARD_BUFFER_M
    graceful_no_coverage: bool = True

    @property
    def layer_type(self) -> str:
        return "imagery-coastal-uhd" if self.kind == "coastal" else "imagery-land-uhd"

    @property
    def tier(self) -> str:
        return "coastal-uhd" if self.kind == "coastal" else "land-uhd"

    @property
    def priority_rank(self) -> int:
        return 31 if self.kind == "coastal" else 30

    @property
    def filename_prefix(self) -> str:
        safe_slug = self.slug.replace("-", "_")
        if self.kind == "coastal":
            return f"nosignal_imagery_coastal_{safe_slug}"
        return f"nosignal_imagery_uhd_{safe_slug}"

    @property
    def envelope_bbox(self) -> tuple[float, float, float, float]:
        return (
            min(b[0] for b in self.boxes),
            min(b[1] for b in self.boxes),
            max(b[2] for b in self.boxes),
            max(b[3] for b in self.boxes),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "title": self.title,
            "kind": self.kind,
            "layer_type": self.layer_type,
            "tier": self.tier,
            "priority_rank": self.priority_rank,
            "filename_prefix": self.filename_prefix,
            "boxes": [list(b) for b in self.boxes],
            "envelope_bbox": list(self.envelope_bbox),
            "states": list(self.states),
            "zooms": list(self.zooms),
            "harbor_zoom": self.harbor_zoom,
            "harbor_z18_boxes": {k: list(v) for k, v in self.harbor_z18_boxes.items()},
            "chunk_deg": self.chunk_deg,
            "z18_chunk_deg": self.z18_chunk_deg,
            "inland_buffer_m": self.inland_buffer_m,
            "seaward_buffer_m": self.seaward_buffer_m,
        }


# 13 Coastal-UHD regional sub-jobs (disjoint envelopes, tight z18 harbor boxes, ~20-45 min/VM)
COASTAL_UHD_REGIONS: tuple[ImageryUhdRegionSpec, ...] = (
    ImageryUhdRegionSpec(
        slug="us-se-fl-keys",
        title="Florida Keys & South FL Coastal UHD",
        kind="coastal",
        boxes=((-82.20, 24.40, -79.80, 26.35),),
        states=("FL",),
        harbor_zoom=18,
        harbor_z18_boxes={
            "key_west_bight": (-81.805, 24.557, -81.797, 24.565),
            "marathon_boot_key": (-81.112, 24.696, -81.078, 24.714),
            "government_cut_portmiami": (-80.162, 25.761, -80.125, 25.779),
            "port_everglades": (-80.130, 26.082, -80.098, 26.103),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-se-atlantic",
        title="SE Atlantic Coastal UHD (FL/GA/SC/NC)",
        kind="coastal",
        boxes=(
            (-81.65, 26.35, -79.80, 31.00),
            (-81.65, 31.00, -75.20, 36.59),
        ),
        states=("FL", "GA", "SC", "NC"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "port_canaveral": (-80.640, 28.404, -80.585, 28.422),
            "jacksonville_mayport": (-81.430, 30.382, -81.385, 30.412),
            "savannah_river_entrance": (-80.915, 32.020, -80.835, 32.055),
            "charleston_harbor": (-79.955, 32.752, -79.865, 32.798),
            "morehead_city_beaufort": (-76.720, 34.700, -76.645, 34.732),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-ne-midatl",
        title="Mid-Atlantic Coastal UHD (VA to NY)",
        kind="coastal",
        boxes=((-77.40, 36.59, -73.70, 41.00),),
        states=("VA", "MD", "DE", "NJ", "NY"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "norfolk_hampton_roads": (-76.360, 36.845, -76.275, 36.960),
            "annapolis_severn": (-76.505, 38.965, -76.455, 38.995),
            "ny_upper_bay": (-74.060, 40.660, -73.985, 40.725),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-ne-north",
        title="New England Coastal UHD (LI/CT to ME)",
        kind="coastal",
        boxes=((-73.70, 40.50, -66.85, 45.20),),
        states=("NY", "CT", "RI", "MA", "NH", "ME"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "newport_narragansett": (-71.345, 41.470, -71.300, 41.515),
            "boston_inner_harbor": (-71.060, 42.330, -70.985, 42.385),
            "portland_maine_harbor": (-70.275, 43.640, -70.220, 43.672),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-gulf-east",
        title="East Gulf Coastal UHD (FL/AL/MS)",
        kind="coastal",
        boxes=((-89.10, 26.35, -81.65, 30.85),),
        states=("FL", "AL", "MS"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "tampa_st_pete": (-82.640, 27.755, -82.580, 27.795),
            "pensacola_pass": (-87.315, 30.310, -87.255, 30.350),
            "mobile_bay_port": (-88.060, 30.655, -88.005, 30.710),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-gulf-west",
        title="West Gulf Coastal UHD (LA/TX)",
        kind="coastal",
        boxes=((-97.50, 25.84, -89.10, 30.60),),
        states=("LA", "TX"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "galveston_bolivar_roads": (-94.815, 29.305, -94.745, 29.355),
            "corpus_christi_ship": (-97.080, 27.820, -97.020, 27.855),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-gl-west",
        title="Great Lakes West Coastal UHD (Sup/Mich)",
        kind="coastal",
        boxes=((-92.30, 41.55, -84.70, 48.35),),
        states=("MN", "WI", "IL", "IN", "MI"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "duluth_superior": (-92.115, 46.755, -92.065, 46.795),
            "chicago_monroe_navy_pier": (-87.630, 41.870, -87.585, 41.905),
            "milwaukee_harbor": (-87.915, 43.005, -87.875, 43.040),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-gl-east",
        title="Great Lakes East Coastal UHD (Huron/Erie/Ont)",
        kind="coastal",
        boxes=((-84.70, 41.20, -75.80, 46.70),),
        states=("MI", "OH", "PA", "NY"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "cleveland_harbor": (-81.720, 41.490, -81.670, 41.525),
            "buffalo_outer_harbor": (-78.910, 42.855, -78.865, 42.890),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-west-socal",
        title="Southern CA Coastal UHD",
        kind="coastal",
        boxes=((-120.70, 32.50, -117.05, 34.60),),
        states=("CA",),
        harbor_zoom=18,
        harbor_z18_boxes={
            "san_diego_bay": (-117.245, 32.685, -117.160, 32.735),
            "la_long_beach_harbor": (-118.285, 33.715, -118.180, 33.770),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-west-norcal",
        title="Central & Northern CA Coastal UHD",
        kind="coastal",
        boxes=((-124.60, 34.60, -120.70, 42.00),),
        states=("CA",),
        harbor_zoom=18,
        harbor_z18_boxes={
            "sf_golden_gate_bay": (-122.495, 37.790, -122.375, 37.845),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-west-pnw",
        title="PNW Coastal UHD (OR/WA/Puget)",
        kind="coastal",
        boxes=((-124.85, 42.00, -122.00, 49.02),),
        states=("OR", "WA"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "astoria_columbia_bar": (-124.095, 46.185, -123.815, 46.235),
            "seattle_elliott_bay": (-122.420, 47.580, -122.330, 47.635),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-caribbean-pr-usvi",
        title="Puerto Rico & USVI Coastal UHD",
        kind="coastal",
        boxes=((-67.98, 17.65, -64.55, 18.55),),
        states=("PR", "VI"),
        harbor_zoom=18,
        harbor_z18_boxes={
            "san_juan_bay": (-66.135, 18.435, -66.085, 18.475),
            "charlotte_amalie_st_thomas": (-64.960, 18.322, -64.915, 18.352),
        },
    ),
    ImageryUhdRegionSpec(
        slug="us-pacific-hawaii",
        title="Hawaii & Pacific Islands Coastal UHD",
        kind="coastal",
        boxes=((-160.30, 18.85, -154.75, 22.30),),
        states=("HI",),
        harbor_zoom=18,
        harbor_z18_boxes={
            "honolulu_pearl_harbor": (-157.995, 21.295, -157.855, 21.355),
            "kahului_harbor": (-156.485, 20.885, -156.450, 20.910),
            "hilo_bay": (-155.095, 19.720, -155.050, 19.750),
        },
    ),
)


# 40 balanced Land/Shore-UHD sub-jobs (13 Coastal + 40 Land = 53 total jobs,
# ~150k-300k tiles / ~1.5-3.0 GiB / ~20-45 min per VM; exact coverage of 48 CONUS + DC + HI)
LAND_UHD_REGIONS: tuple[ImageryUhdRegionSpec, ...] = (
    ImageryUhdRegionSpec(slug="us-land-me-nh-vt", title="ME/NH/VT Land UHD", kind="land", boxes=((-73.44, 42.70, -66.95, 47.46),), states=("ME", "NH", "VT"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ma-ct-ri", title="MA/CT/RI Land UHD", kind="land", boxes=((-73.73, 40.98, -69.93, 42.89),), states=("MA", "CT", "RI"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ny-south", title="NY South/NYC Land UHD", kind="land", boxes=((-79.76, 40.48, -71.86, 42.30),), states=("NY",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ny-north", title="NY North/Upstate Land UHD", kind="land", boxes=((-79.76, 42.30, -71.86, 45.02),), states=("NY",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-nj", title="New Jersey Land UHD", kind="land", boxes=((-75.56, 38.93, -73.89, 41.36),), states=("NJ",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-pa", title="Pennsylvania Land UHD", kind="land", boxes=((-80.52, 39.72, -74.69, 42.27),), states=("PA",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-md-de-dc", title="MD/DE/DC Land UHD", kind="land", boxes=((-79.49, 37.91, -75.05, 39.72),), states=("MD", "DE", "DC"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-va", title="Virginia Land UHD", kind="land", boxes=((-83.68, 36.54, -75.24, 39.47),), states=("VA",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-wv", title="West Virginia Land UHD", kind="land", boxes=((-82.64, 37.20, -77.72, 40.64),), states=("WV",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-nc", title="North Carolina Land UHD", kind="land", boxes=((-84.32, 33.84, -75.46, 36.59),), states=("NC",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-sc", title="South Carolina Land UHD", kind="land", boxes=((-83.35, 32.03, -78.54, 35.22),), states=("SC",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ga", title="Georgia Land UHD", kind="land", boxes=((-85.61, 30.36, -80.84, 35.00),), states=("GA",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-fl-north", title="Florida North Land UHD", kind="land", boxes=((-87.63, 28.00, -80.03, 31.00),), states=("FL",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-fl-south", title="Florida South Land UHD", kind="land", boxes=((-83.20, 24.50, -80.03, 28.00),), states=("FL",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ky", title="Kentucky Land UHD", kind="land", boxes=((-89.57, 36.50, -81.96, 39.15),), states=("KY",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-tn", title="Tennessee Land UHD", kind="land", boxes=((-90.31, 34.98, -81.65, 36.68),), states=("TN",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-al-ms", title="AL/MS Land UHD", kind="land", boxes=((-91.66, 30.17, -84.89, 35.01),), states=("AL", "MS"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-oh", title="Ohio Land UHD", kind="land", boxes=((-84.82, 38.40, -80.52, 41.98),), states=("OH",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-in", title="Indiana Land UHD", kind="land", boxes=((-88.10, 37.77, -84.78, 41.76),), states=("IN",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-mi", title="Michigan Land UHD", kind="land", boxes=((-90.42, 41.70, -82.41, 48.20),), states=("MI",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-il", title="Illinois Land UHD", kind="land", boxes=((-91.51, 36.97, -87.49, 42.51),), states=("IL",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-wi", title="Wisconsin Land UHD", kind="land", boxes=((-92.89, 42.49, -86.80, 47.08),), states=("WI",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-mn-ia", title="MN/IA Land UHD", kind="land", boxes=((-97.24, 40.37, -89.49, 49.38),), states=("MN", "IA"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-mo", title="Missouri Land UHD", kind="land", boxes=((-95.77, 35.99, -89.10, 40.62),), states=("MO",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-nd-sd", title="ND/SD Land UHD", kind="land", boxes=((-104.06, 42.48, -96.44, 49.00),), states=("ND", "SD"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ne-ks", title="NE/KS Land UHD", kind="land", boxes=((-104.06, 36.99, -94.59, 43.01),), states=("NE", "KS"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ar-ok", title="AR/OK Land UHD", kind="land", boxes=((-103.00, 33.00, -89.64, 37.00),), states=("AR", "OK"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-la", title="Louisiana Land UHD", kind="land", boxes=((-94.04, 28.93, -88.82, 33.02),), states=("LA",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-tx-east", title="Texas East Land UHD", kind="land", boxes=((-98.00, 25.84, -93.51, 36.50),), states=("TX",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-tx-west", title="Texas West Land UHD", kind="land", boxes=((-106.65, 25.84, -98.00, 36.50),), states=("TX",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-co", title="Colorado Land UHD", kind="land", boxes=((-109.06, 36.99, -102.04, 41.00),), states=("CO",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ut", title="Utah Land UHD", kind="land", boxes=((-114.05, 36.99, -109.04, 42.00),), states=("UT",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-wy-mt-id", title="WY/MT/ID Land UHD", kind="land", boxes=((-117.24, 40.99, -104.04, 49.00),), states=("WY", "MT", "ID"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-az-nm", title="AZ/NM Land UHD", kind="land", boxes=((-114.82, 31.33, -103.00, 37.00),), states=("AZ", "NM"), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-nv", title="Nevada Land UHD", kind="land", boxes=((-120.01, 35.00, -114.04, 42.00),), states=("NV",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ca-north", title="California North Land UHD", kind="land", boxes=((-124.48, 36.20, -114.13, 42.01),), states=("CA",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-ca-south", title="California South Land UHD", kind="land", boxes=((-124.48, 32.53, -114.13, 36.20),), states=("CA",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-or", title="Oregon Land UHD", kind="land", boxes=((-124.70, 41.99, -116.46, 46.29),), states=("OR",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-wa", title="Washington Land UHD", kind="land", boxes=((-124.85, 45.54, -116.92, 49.00),), states=("WA",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
    ImageryUhdRegionSpec(slug="us-land-hi", title="Hawaii Land UHD", kind="land", boxes=((-160.30, 18.85, -154.75, 22.30),), states=("HI",), chunk_deg=DEFAULT_LAND_CHUNK_DEG),
)

COASTAL_UHD_BY_SLUG: dict[str, ImageryUhdRegionSpec] = {r.slug: r for r in COASTAL_UHD_REGIONS}
LAND_UHD_BY_SLUG: dict[str, ImageryUhdRegionSpec] = {r.slug: r for r in LAND_UHD_REGIONS}

_STATE_TO_LAND_SLUGS: dict[str, list[str]] = {}
for _reg in LAND_UHD_REGIONS:
    for _st in _reg.states:
        _STATE_TO_LAND_SLUGS.setdefault(_st, []).append(_reg.slug)


def get_uhd_imagery_region(kind: str, slug: str) -> ImageryUhdRegionSpec:
    k = str(kind or "").strip().lower()
    if k == "coastal":
        if slug not in COASTAL_UHD_BY_SLUG:
            raise KeyError(
                f"Unknown coastal region {slug!r}. Available: {', '.join(sorted(COASTAL_UHD_BY_SLUG))}"
            )
        return COASTAL_UHD_BY_SLUG[slug]
    if k == "land":
        if slug not in LAND_UHD_BY_SLUG:
            raise KeyError(
                f"Unknown land region {slug!r}. Available: {', '.join(sorted(LAND_UHD_BY_SLUG))}"
            )
        return LAND_UHD_BY_SLUG[slug]
    raise ValueError(f"Unknown imagery region kind {kind!r}; expected 'coastal' or 'land'")


def list_uhd_imagery_regions(kind: str | None = None) -> list[ImageryUhdRegionSpec]:
    k = str(kind or "").strip().lower()
    if k == "coastal":
        return list(COASTAL_UHD_REGIONS)
    if k == "land":
        return list(LAND_UHD_REGIONS)
    if not k or k == "all":
        return [*COASTAL_UHD_REGIONS, *LAND_UHD_REGIONS]
    raise ValueError(f"Unknown imagery region kind {kind!r}; expected 'coastal', 'land', or 'all'")


def _parent_region_to_state(parent_region: str) -> str | None:
    parts = str(parent_region or "").lower().split("-")
    if len(parts) >= 2 and parts[0] == "us":
        st = parts[1].upper()
        if st in _STATE_TO_LAND_SLUGS:
            return st
    return None


def _point_in_region_boxes(lon: float, lat: float, reg: ImageryUhdRegionSpec) -> bool:
    return any(b[0] <= lon <= b[2] and b[1] <= lat <= b[3] for b in reg.boxes)


def assign_uhd_packs_to_land_regions() -> dict[str, list[UhdPackSpec]]:
    """Assign each of the 27 active `UHD_PACKS` deterministically to exactly one Land sub-job."""
    mapping: dict[str, list[UhdPackSpec]] = {r.slug: [] for r in LAND_UHD_REGIONS}
    for pack_id in sorted(UHD_PACKS):
        spec = UHD_PACKS[pack_id]
        w, s, e, n = spec.envelope_bbox
        cx, cy = (w + e) * 0.5, (s + n) * 0.5
        target_slug: str | None = None
        for parent in spec.parent_states:
            st = _parent_region_to_state(parent)
            if st is None:
                continue
            candidates = _STATE_TO_LAND_SLUGS[st]
            if len(candidates) == 1:
                target_slug = candidates[0]
                break
            # Split state (NY/FL/TX/CA): match by pack centroid inside sub-region box
            for cslug in candidates:
                if _point_in_region_boxes(cx, cy, LAND_UHD_BY_SLUG[cslug]):
                    target_slug = cslug
                    break
            target_slug = target_slug or candidates[0]
            break
        if target_slug is None:
            for reg in LAND_UHD_REGIONS:
                if _point_in_region_boxes(cx, cy, reg):
                    target_slug = reg.slug
                    break
        if target_slug is None:
            target_slug = LAND_UHD_REGIONS[0].slug
        mapping[target_slug].append(spec)
    return mapping


def get_uhd_packs_for_land_region(slug: str) -> list[UhdPackSpec]:
    return assign_uhd_packs_to_land_regions().get(slug, [])


# ---------------------------------------------------------------------------
# Pure-Python download & format parsers (SHP/DBF, XLSX, GeoPackage)
# ---------------------------------------------------------------------------


def _download_file_atomic(url: str, dest: Path, *, timeout: int = 120) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_suffix(dest.suffix + ".part")
    logger.info("Downloading %s -> %s", url, dest)
    with requests.get(
        url,
        stream=True,
        timeout=timeout,
        headers={"User-Agent": "NoSignalMaps-ImageryUHD/1.0"},
    ) as resp:
        resp.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    fh.write(chunk)
    tmp.replace(dest)
    return dest


def ensure_census_uac_zip(cache_dir: Path = DEFAULT_MASK_CACHE_DIR, *, timeout: int = 180) -> Path:
    return _download_file_atomic(CENSUS_UAC20_URL, Path(cache_dir) / "tl_2020_us_uac20.zip", timeout=timeout)


def ensure_census_coastline_zip(cache_dir: Path = DEFAULT_MASK_CACHE_DIR, *, timeout: int = 180) -> Path:
    return _download_file_atomic(
        CENSUS_COASTLINE_URL,
        Path(cache_dir) / "tl_2020_us_coastline.zip",
        timeout=timeout,
    )


def ensure_census_gazetteer_txt(cache_dir: Path = DEFAULT_MASK_CACHE_DIR, *, timeout: int = 120) -> Path:
    cdir = Path(cache_dir)
    txt_path = cdir / "2020_Gaz_ua_national.txt"
    if txt_path.is_file() and txt_path.stat().st_size > 0:
        return txt_path
    zip_path = _download_file_atomic(CENSUS_GAZ_UA_ZIP_URL, cdir / "2020_Gaz_ua_national.zip", timeout=timeout)
    with zipfile.ZipFile(zip_path, "r") as zf:
        txt_members = [n for n in zf.namelist() if n.lower().endswith(".txt")]
        if not txt_members:
            raise ValueError(f"No .txt file found inside {zip_path}")
        raw = zf.read(txt_members[0])
    txt_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = txt_path.with_suffix(".txt.part")
    tmp.write_bytes(raw)
    tmp.replace(txt_path)
    return txt_path


def ensure_census_ua_pop_xlsx(cache_dir: Path = DEFAULT_MASK_CACHE_DIR, *, timeout: int = 120) -> Path | None:
    try:
        return _download_file_atomic(
            CENSUS_UA_POP_XLSX_URL,
            Path(cache_dir) / "2020_Census_ua_list_all.xlsx",
            timeout=timeout,
        )
    except Exception as exc:
        logger.warning("Optional Census 2020 UA population XLSX unavailable (%s); continuing with Gazetteer only.", exc)
        return None


def ensure_noaa_s102_catalog_gpkg(
    cache_dir: Path = DEFAULT_MASK_CACHE_DIR,
    *,
    timeout: int = 60,
) -> Path | None:
    """Download the latest NOAA S-102 ed3.0.0 catalog `.gpkg` anonymously over HTTPS."""
    cdir = Path(cache_dir)
    existing = sorted(cdir.glob("s102_catalog_*.gpkg"))
    if existing and existing[-1].stat().st_size > 0:
        return existing[-1]
    try:
        list_url = f"{NOAA_S102_S3_BUCKET_URL}/?list-type=2&prefix={NOAA_S102_CATALOG_PREFIX}"
        resp = requests.get(list_url, timeout=timeout, headers={"User-Agent": "NoSignalMaps-ImageryUHD/1.0"})
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        gpkg_keys: list[str] = []
        for elem in root.iter():
            if elem.tag.endswith("Key") and elem.text and elem.text.lower().endswith(".gpkg"):
                gpkg_keys.append(elem.text.strip())
        if not gpkg_keys:
            logger.warning("No .gpkg found under %s; using coastline buffer fallback.", list_url)
            return None
        latest_key = sorted(gpkg_keys)[-1]
        filename = f"s102_catalog_{Path(latest_key).name}"
        return _download_file_atomic(f"{NOAA_S102_S3_BUCKET_URL}/{latest_key}", cdir / filename, timeout=timeout)
    except Exception as exc:
        logger.warning("NOAA S-102 catalog unavailable (%s); falling back to coastline buffer.", exc)
        return None


def _bbox_overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _read_dbf_records(dbf_bytes: bytes) -> list[dict[str, str]]:
    if len(dbf_bytes) < 32:
        return []
    num_records, header_len, record_len = struct.unpack("<IHH", dbf_bytes[4:12])
    fields: list[tuple[str, int]] = []
    pos = 32
    while pos + 32 <= len(dbf_bytes) and dbf_bytes[pos] != 0x0D:
        raw_name = dbf_bytes[pos : pos + 11].split(b"\x00", 1)[0]
        name = raw_name.decode("latin-1", errors="replace").strip()
        flen = dbf_bytes[pos + 16]
        fields.append((name, flen))
        pos += 32

    records: list[dict[str, str]] = []
    rec_start = header_len
    for _ in range(num_records):
        if rec_start + record_len > len(dbf_bytes):
            break
        raw = dbf_bytes[rec_start : rec_start + record_len]
        rec_start += record_len
        if raw[:1] == b"*":  # deleted record
            records.append({})
            continue
        off = 1
        row: dict[str, str] = {}
        for name, flen in fields:
            val = raw[off : off + flen].decode("latin-1", errors="replace").strip()
            row[name] = val
            off += flen
        records.append(row)
    return records


def _parse_shp_geometry(rec_bytes: bytes) -> BaseGeometry | None:
    if len(rec_bytes) < 4:
        return None
    shape_type = struct.unpack("<I", rec_bytes[:4])[0]
    if shape_type == 0:
        return None

    # PolyLine (3), PolyLineZ (13), PolyLineM (23)
    if shape_type in (3, 13, 23):
        if len(rec_bytes) < 44:
            return None
        num_parts, num_points = struct.unpack("<II", rec_bytes[36:44])
        parts_off = 44
        pts_off = parts_off + num_parts * 4
        if pts_off + num_points * 16 > len(rec_bytes):
            return None
        parts = list(struct.unpack(f"<{num_parts}I", rec_bytes[parts_off:pts_off])) if num_parts else []
        coords = [
            struct.unpack("<dd", rec_bytes[pts_off + i * 16 : pts_off + (i + 1) * 16])
            for i in range(num_points)
        ]
        lines: list[LineString] = []
        for idx, start in enumerate(parts):
            end = parts[idx + 1] if idx + 1 < len(parts) else num_points
            seg = coords[start:end]
            if len(seg) >= 2:
                lines.append(LineString(seg))
        if not lines:
            return None
        return lines[0] if len(lines) == 1 else MultiLineString(lines)

    # Polygon (5), PolygonZ (15), PolygonM (25)
    if shape_type in (5, 15, 25):
        if len(rec_bytes) < 44:
            return None
        num_parts, num_points = struct.unpack("<II", rec_bytes[36:44])
        parts_off = 44
        pts_off = parts_off + num_parts * 4
        if pts_off + num_points * 16 > len(rec_bytes):
            return None
        parts = list(struct.unpack(f"<{num_parts}I", rec_bytes[parts_off:pts_off])) if num_parts else []
        coords = [
            struct.unpack("<dd", rec_bytes[pts_off + i * 16 : pts_off + (i + 1) * 16])
            for i in range(num_points)
        ]
        rings: list[list[tuple[float, float]]] = []
        for idx, start in enumerate(parts):
            end = parts[idx + 1] if idx + 1 < len(parts) else num_points
            ring = coords[start:end]
            if len(ring) >= 4:
                if ring[0] != ring[-1]:
                    ring.append(ring[0])
                rings.append(ring)
        if not rings:
            return None
        if len(rings) == 1:
            poly = Polygon(rings[0])
            return poly if poly.is_valid else poly.buffer(0)

        # In ESRI Shapefile Polygon spec, CW rings (signed area < 0) are exteriors, CCW are holes.
        def _signed_area(r: list[tuple[float, float]]) -> float:
            s = 0.0
            for i in range(len(r) - 1):
                s += r[i][0] * r[i + 1][1] - r[i + 1][0] * r[i][1]
            return 0.5 * s

        outers: list[Polygon] = []
        holes: list[list[tuple[float, float]]] = []
        for r in rings:
            if _signed_area(r) < 0:
                outers.append(Polygon(r))
            else:
                holes.append(r)
        if not outers:
            polys = [Polygon(r).buffer(0) for r in rings]
            return unary_union(polys)
        if holes:
            # Attach each hole to the smallest valid outer ring that contains its interior point
            outer_holes: list[list[list[tuple[float, float]]]] = [[] for _ in outers]
            for h in holes:
                hp = Polygon(h)
                pt = hp.representative_point()
                best_idx: int | None = None
                best_area = float("inf")
                for oi, op in enumerate(outers):
                    if op.contains(pt) and op.area < best_area:
                        best_area = op.area
                        best_idx = oi
                if best_idx is not None:
                    outer_holes[best_idx].append(h)
            built = [Polygon(outers[i].exterior.coords, outer_holes[i]) for i in range(len(outers))]
        else:
            built = outers
        cleaned = [p if p.is_valid else p.buffer(0) for p in built]
        return cleaned[0] if len(cleaned) == 1 else unary_union(cleaned)

    return None


def read_shapefile_zip_features(
    path: Path | str,
    *,
    bbox_filters: Sequence[tuple[float, float, float, float]] | None = None,
) -> list[tuple[dict[str, str], BaseGeometry]]:
    """Read `(properties, geometry)` features from a `.zip` shapefile or `.shp` without extra deps."""
    src = Path(path)
    if src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src, "r") as zf:
            shp_names = [n for n in zf.namelist() if n.lower().endswith(".shp")]
            if not shp_names:
                raise ValueError(f"No .shp found inside {src}")
            shp_name = shp_names[0]
            dbf_name = shp_name[:-4] + ".dbf"
            shp_bytes = zf.read(shp_name)
            dbf_bytes = zf.read(dbf_name) if dbf_name in zf.namelist() else b""
    else:
        shp_bytes = src.read_bytes()
        dbf_path = src.with_suffix(".dbf")
        dbf_bytes = dbf_path.read_bytes() if dbf_path.is_file() else b""

    dbf_rows = _read_dbf_records(dbf_bytes) if dbf_bytes else []
    features: list[tuple[dict[str, str], BaseGeometry]] = []
    pos = 100
    rec_idx = 0
    total_len = len(shp_bytes)
    while pos + 8 <= total_len:
        _rec_num, content_words = struct.unpack(">II", shp_bytes[pos : pos + 8])
        rec_len = content_words * 2
        pos += 8
        if rec_len <= 0 or pos + rec_len > total_len:
            break
        rec_bytes = shp_bytes[pos : pos + rec_len]
        pos += rec_len
        props = dbf_rows[rec_idx] if rec_idx < len(dbf_rows) else {}
        rec_idx += 1

        if bbox_filters and len(rec_bytes) >= 36:
            stype = struct.unpack("<I", rec_bytes[:4])[0]
            if stype in (3, 5, 13, 15, 23, 25):
                rec_bbox = struct.unpack("<dddd", rec_bytes[4:36])
                if not any(_bbox_overlaps(rec_bbox, bf) for bf in bbox_filters):
                    continue

        geom = _parse_shp_geometry(rec_bytes)
        if geom is None or geom.is_empty:
            continue
        features.append((props, geom))
    return features


def _parse_gpkg_geom(blob: bytes) -> BaseGeometry | None:
    """Decode a GeoPackage standard binary geometry header + WKB payload."""
    if len(blob) < 8 or blob[:2] != b"GP":
        return None
    flags = blob[3]
    env_ind = (flags >> 1) & 0x07
    env_sizes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
    hdr_len = 8 + env_sizes.get(env_ind, 0)
    if hdr_len >= len(blob):
        return None
    try:
        return shapely_wkb.loads(blob[hdr_len:])
    except Exception:
        return None


def read_gpkg_polygons(
    gpkg_path: Path | str,
    *,
    bbox_filters: Sequence[tuple[float, float, float, float]] | None = None,
) -> list[BaseGeometry]:
    """Read polygon geometries from a NOAA S-102 catalog `.gpkg` using stdlib `sqlite3`."""
    path = Path(gpkg_path)
    if not path.is_file():
        return []
    geoms: list[BaseGeometry] = []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        cur = con.cursor()
        rows = cur.execute(
            "SELECT table_name, column_name FROM gpkg_geometry_columns"
        ).fetchall()
        for tbl, col in rows:
            safe_tbl = str(tbl).replace('"', '""')
            safe_col = str(col).replace('"', '""')
            for (blob,) in cur.execute(f'SELECT "{safe_col}" FROM "{safe_tbl}" WHERE "{safe_col}" IS NOT NULL'):
                if not isinstance(blob, (bytes, bytearray)):
                    continue
                g = _parse_gpkg_geom(bytes(blob))
                if g is None or g.is_empty:
                    continue
                if bbox_filters and not any(_bbox_overlaps(g.bounds, bf) for bf in bbox_filters):
                    continue
                geoms.append(g if g.is_valid else g.buffer(0))
    finally:
        con.close()
    return geoms


def _parse_ua_pop_xlsx(xlsx_path: Path) -> dict[str, dict[str, Any]]:
    """Extract `{geoid: {"pop": int, "pop_density_km2": float, "area_km2": float}}` from Census XLSX."""
    ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    result: dict[str, dict[str, Any]] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.findall("x:si", ns):
                parts = [t.text or "" for t in si.findall(".//x:t", ns)]
                shared.append("".join(parts))

        sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_names:
            return result
        root = ET.fromstring(zf.read(sheet_names[0]))

        def _col_idx(cell_ref: str) -> int:
            letters = "".join(ch for ch in cell_ref if ch.isalpha())
            idx = 0
            for ch in letters:
                idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
            return idx - 1

        headers: list[str] = []
        for r_idx, row_el in enumerate(root.findall(".//x:sheetData/x:row", ns)):
            cells: dict[int, str] = {}
            for c_el in row_el.findall("x:c", ns):
                ref = c_el.attrib.get("r", "")
                ctype = c_el.attrib.get("t", "")
                v_el = c_el.find("x:v", ns)
                is_el = c_el.find("x:is/x:t", ns)
                val = ""
                if is_el is not None and is_el.text:
                    val = is_el.text
                elif v_el is not None and v_el.text is not None:
                    raw_v = v_el.text
                    if ctype == "s":
                        try:
                            val = shared[int(raw_v)]
                        except (ValueError, IndexError):
                            val = raw_v
                    else:
                        val = raw_v
                cells[_col_idx(ref)] = val.strip()
            if not cells:
                continue
            max_c = max(cells)
            row_vals = [cells.get(i, "") for i in range(max_c + 1)]
            if r_idx == 0:
                headers = [h.upper() for h in row_vals]
                continue
            row_map = {headers[i]: row_vals[i] for i in range(min(len(headers), len(row_vals)))}
            geoid = (row_map.get("UACE") or row_map.get("GEOID") or "").strip().zfill(5)
            if not geoid or geoid == "00000":
                continue
            pop = _safe_int(row_map.get("POP"))
            area_km2 = _safe_float(row_map.get("ALAND"))
            if area_km2 > 1000.0:  # ALAND in m^2
                area_km2 /= 1_000_000.0
            else:
                area_sqmi = _safe_float(row_map.get("ALAND_SQMI"))
                if area_sqmi > 0:
                    area_km2 = area_sqmi * SQMI_TO_KM2
            dens = _safe_float(row_map.get("POPDEN"))
            if dens > 0:
                # Census POPDEN in xlsx is persons per sq mi
                dens_km2 = dens / SQMI_TO_KM2
            elif area_km2 > 0 and pop > 0:
                dens_km2 = pop / area_km2
            else:
                dens_km2 = 0.0
            result[geoid] = {
                "pop": pop,
                "area_km2": area_km2,
                "pop_density_km2": dens_km2,
            }
    return result


def _safe_int(val: Any) -> int:
    try:
        return int(float(str(val).replace(",", "").strip()))
    except (ValueError, TypeError):
        return 0


def _safe_float(val: Any) -> float:
    try:
        return float(str(val).replace(",", "").strip())
    except (ValueError, TypeError):
        return 0.0


def extract_primary_state_from_ua_name(name: str) -> str | None:
    """Extract primary 2-letter state code from Census UA name (e.g. 'Miami--Fort Lauderdale, FL')."""
    if "," not in name:
        return None
    suffix = name.rsplit(",", 1)[1].strip()
    m = re.search(r"\b([A-Z]{2})\b", suffix)
    return m.group(1) if m else None


def load_census_gazetteer(
    gazetteer_txt_path: Path | str,
    *,
    pop_xlsx_path: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """Parse `2020_Gaz_ua_national.txt` (optionally enriched by `2020_Census_ua_list_all.xlsx`)."""
    txt = Path(gazetteer_txt_path).read_text(encoding="utf-8", errors="replace")
    pop_data = _parse_ua_pop_xlsx(Path(pop_xlsx_path)) if pop_xlsx_path and Path(pop_xlsx_path).is_file() else {}
    records: dict[str, dict[str, Any]] = {}

    reader = csv.DictReader(io.StringIO(txt), delimiter="\t")
    for raw_row in reader:
        row = {str(k).strip().upper(): str(v or "").strip() for k, v in raw_row.items() if k is not None}
        geoid = (row.get("GEOID") or row.get("UACE20") or row.get("UACE") or "").zfill(5)
        if not geoid or geoid == "00000":
            continue
        name = row.get("NAME") or ""
        aland_m2 = _safe_float(row.get("ALAND"))
        aland_sqmi = _safe_float(row.get("ALAND_SQMI"))
        area_km2 = (aland_m2 / 1_000_000.0) if aland_m2 > 0 else (aland_sqmi * SQMI_TO_KM2)
        pop = _safe_int(row.get("POP") or row.get("POP20") or row.get("P1_001N"))
        dens_km2 = _safe_float(row.get("POP_DENSITY_KM2"))

        extra = pop_data.get(geoid)
        if extra:
            if pop <= 0:
                pop = int(extra["pop"])
            if area_km2 <= 0:
                area_km2 = float(extra["area_km2"])
            if dens_km2 <= 0:
                dens_km2 = float(extra["pop_density_km2"])
        if dens_km2 <= 0 and pop > 0 and area_km2 > 0:
            dens_km2 = pop / area_km2

        records[geoid] = {
            "geoid": geoid,
            "name": name,
            "primary_state": extract_primary_state_from_ua_name(name),
            "pop": pop,
            "area_km2": round(area_km2, 4),
            "pop_density_km2": round(dens_km2, 2),
            "lat": _safe_float(row.get("INTPTLAT")),
            "lon": _safe_float(row.get("INTPTLONG")),
        }
    return records


def select_z17_urban_geoids(
    gaz_records: Mapping[str, Mapping[str, Any]],
    *,
    min_pop: int = Z17_MIN_POP,
    top_n: int = Z17_TOP_N_POP,
    min_density_km2: float = Z17_MIN_DENSITY_KM2,
) -> set[str]:
    """Return GEOIDs qualifying for `z17`: `pop >= 50k` OR Top-100 pop OR density `>= 1,000/km²`."""
    ranked = sorted(
        gaz_records.values(),
        key=lambda r: int(r.get("pop", 0)),
        reverse=True,
    )
    top_ids = {str(r["geoid"]) for r in ranked[:top_n] if int(r.get("pop", 0)) > 0}
    selected: set[str] = set(top_ids)
    for geoid, rec in gaz_records.items():
        if int(rec.get("pop", 0)) >= int(min_pop):
            selected.add(str(geoid))
        elif float(rec.get("pop_density_km2", 0.0)) >= float(min_density_km2):
            selected.add(str(geoid))
    return selected


# ---------------------------------------------------------------------------
# High-level regional worklist builders (Coastal-UHD & Land/Shore-UHD)
# ---------------------------------------------------------------------------


def _expand_boxes(
    boxes: Sequence[tuple[float, float, float, float]],
    pad_deg: float = 0.06,
) -> list[tuple[float, float, float, float]]:
    return [(b[0] - pad_deg, b[1] - pad_deg, b[2] + pad_deg, b[3] + pad_deg) for b in boxes]


def build_region_coastal_mask(
    region_boxes: Sequence[tuple[float, float, float, float]],
    *,
    coastline_source: Path | str | BaseGeometry,
    s102_catalog_path: Path | str | None = None,
    inland_buffer_m: float = DEFAULT_COASTAL_INLAND_BUFFER_M,
    seaward_buffer_m: float = DEFAULT_COASTAL_SEAWARD_BUFFER_M,
) -> BaseGeometry:
    """Build coastal mask clipped to *region_boxes* from coastline (+ optional S-102 catalog)."""
    raw_shore: BaseGeometry | None = None
    if isinstance(coastline_source, BaseGeometry):
        raw_shore = coastline_source
    else:
        cp = Path(coastline_source)
        if cp.suffix.lower() in (".geojson", ".json"):
            raw_shore = load_mask_geometry(cp)
        else:
            padded = _expand_boxes(region_boxes, pad_deg=0.06)
            feats = read_shapefile_zip_features(cp, bbox_filters=padded)
            raw_shore = unary_union([g for _p, g in feats]) if feats else Polygon()

    raw_s102: BaseGeometry | None = None
    if s102_catalog_path is not None and Path(s102_catalog_path).is_file():
        padded = _expand_boxes(region_boxes, pad_deg=0.06)
        s102_geoms = read_gpkg_polygons(s102_catalog_path, bbox_filters=padded)
        if s102_geoms:
            raw_s102 = unary_union(s102_geoms)

    # Buffer per region box so multi-part regions (e.g. OR/WA + HI) keep accurate local AEQD centroids
    parts: list[BaseGeometry] = []
    for rb in region_boxes:
        rb_poly = box(*rb)
        rb_pad = box(rb[0] - 0.06, rb[1] - 0.06, rb[2] + 0.06, rb[3] + 0.06)
        box_shore = raw_shore.intersection(rb_pad) if raw_shore is not None and not raw_shore.is_empty else Polygon()
        box_s102 = raw_s102.intersection(rb_pad) if raw_s102 is not None and not raw_s102.is_empty else None
        if box_shore.is_empty and (box_s102 is None or box_s102.is_empty):
            continue
        bmask = build_coastal_mask(
            box_shore,
            shallow_geom_4326=box_s102,
            inland_buffer_m=inland_buffer_m,
            seaward_buffer_m=seaward_buffer_m,
        )
        if not bmask.is_empty:
            clipped = bmask.intersection(rb_poly)
            if not clipped.is_empty:
                parts.append(clipped)
    if not parts:
        return Polygon()
    return unary_union(parts)


def _assign_ua_to_land_region(
    rec: Mapping[str, Any],
    geom: BaseGeometry,
    target_region: ImageryUhdRegionSpec,
) -> bool:
    st = rec.get("primary_state")
    lon = float(rec.get("lon") or 0.0)
    lat = float(rec.get("lat") or 0.0)
    if lon == 0.0 and lat == 0.0:
        c = geom.centroid
        lon, lat = c.x, c.y
    if st and st in _STATE_TO_LAND_SLUGS:
        candidates = _STATE_TO_LAND_SLUGS[st]
        if target_region.slug not in candidates:
            return False
        if len(candidates) == 1:
            return True
        return _point_in_region_boxes(lon, lat, target_region)
    return _point_in_region_boxes(lon, lat, target_region)


def build_us_imagery_region_worklist(
    kind: str,
    slug: str,
    *,
    mask_cache_dir: Path | str = DEFAULT_MASK_CACHE_DIR,
    uac_zip_path: Path | str | None = None,
    gazetteer_txt_path: Path | str | None = None,
    pop_xlsx_path: Path | str | None = None,
    coastline_zip_path: Path | str | None = None,
    s102_catalog_path: Path | str | None = None,
    use_s102: bool = True,
    coastal_mask_override: Path | str | BaseGeometry | None = None,
    land_mask_override: Path | str | BaseGeometry | None = None,
    uhd_packs_override: Sequence[UhdPackSpec] | None = None,
) -> TileWorklist:
    """Compile a single Coastal-UHD or deduplicated Land/Shore-UHD Preset B `TileWorklist`."""
    spec = get_uhd_imagery_region(kind, slug)
    cdir = Path(mask_cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    clip_union = unary_union([box(*b) for b in spec.boxes])

    # Resolve coastline & optional S-102 catalog (shared across coastal & land dedup!)
    if coastal_mask_override is not None:
        raw_override = (
            coastal_mask_override
            if isinstance(coastal_mask_override, BaseGeometry)
            else load_mask_geometry(coastal_mask_override)
        )
        # If override is a raw shoreline LineString/MultiLineString, apply coastal buffers cleanly
        if raw_override.geom_type in ("LineString", "MultiLineString"):
            coastal_geom = build_region_coastal_mask(
                spec.boxes,
                coastline_source=raw_override,
                s102_catalog_path=None,
                inland_buffer_m=spec.inland_buffer_m,
                seaward_buffer_m=spec.seaward_buffer_m,
            )
        else:
            coastal_geom = raw_override.intersection(clip_union) if not raw_override.is_empty else Polygon()
        resolved_s102 = None
    else:
        resolved_coast = Path(coastline_zip_path) if coastline_zip_path else ensure_census_coastline_zip(cdir)
        resolved_s102 = (
            Path(s102_catalog_path)
            if s102_catalog_path is not None
            else (ensure_noaa_s102_catalog_gpkg(cdir) if use_s102 else None)
        )
        coastal_geom = build_region_coastal_mask(
            spec.boxes,
            coastline_source=resolved_coast,
            s102_catalog_path=resolved_s102,
            inland_buffer_m=spec.inland_buffer_m,
            seaward_buffer_m=spec.seaward_buffer_m,
        )

    if spec.kind == "coastal":
        zooms = list(spec.zooms)
        zoom_geoms: dict[int, BaseGeometry] = {}
        uhd_boxes: list[list[float]] = [list(b) for b in spec.boxes]
        if spec.harbor_zoom is not None and spec.harbor_z18_boxes:
            zooms = sorted({*zooms, int(spec.harbor_zoom)})
            zoom_geoms[int(spec.harbor_zoom)] = unary_union([box(*b) for b in spec.harbor_z18_boxes.values()])
            uhd_boxes.extend(list(b) for b in spec.harbor_z18_boxes.values())

        return compile_worklist_from_masks(
            name=f"{spec.slug}_coastal",
            tier="coastal-uhd",
            base_geom_4326=coastal_geom,
            zooms=zooms,
            chunk_deg=spec.chunk_deg,
            z18_chunk_deg=spec.z18_chunk_deg,
            dedup_owner="coastal",
            zoom_geoms=zoom_geoms or None,
            uhd_boxes=uhd_boxes,
            metadata={
                "preset": "us-preset-b",
                "kind": "coastal",
                "region_slug": spec.slug,
                "states": list(spec.states),
                "inland_buffer_m": spec.inland_buffer_m,
                "seaward_buffer_m": spec.seaward_buffer_m,
                "s102_catalog_used": bool(resolved_s102 is not None and Path(resolved_s102).is_file()),
                "harbor_z18_boxes": {k: list(v) for k, v in spec.harbor_z18_boxes.items()},
            },
        )

    # Land/Shore-UHD: Census 2020 Urban Areas + assigned 27 active UHD_PACKS
    z14_16_geoms: list[BaseGeometry] = []
    z17_geoms: list[BaseGeometry] = []
    ua_count_all = 0
    ua_count_z17 = 0

    if land_mask_override is not None:
        override_g = (
            land_mask_override
            if isinstance(land_mask_override, BaseGeometry)
            else load_mask_geometry(land_mask_override)
        )
        if not override_g.is_empty:
            z14_16_geoms.append(override_g)
            z17_geoms.append(override_g)
    else:
        resolved_uac = Path(uac_zip_path) if uac_zip_path else ensure_census_uac_zip(cdir)
        resolved_gaz = Path(gazetteer_txt_path) if gazetteer_txt_path else ensure_census_gazetteer_txt(cdir)
        resolved_pop = Path(pop_xlsx_path) if pop_xlsx_path else ensure_census_ua_pop_xlsx(cdir)
        gaz = load_census_gazetteer(resolved_gaz, pop_xlsx_path=resolved_pop)
        z17_ids = select_z17_urban_geoids(gaz)

        ua_feats = read_shapefile_zip_features(resolved_uac, bbox_filters=_expand_boxes(spec.boxes, pad_deg=0.05))
        for props, geom in ua_feats:
            geoid = (props.get("GEOID20") or props.get("UACE20") or props.get("GEOID") or "").strip().zfill(5)
            rec = gaz.get(geoid, {"geoid": geoid, "name": props.get("NAMELSAD20") or props.get("NAME20") or ""})
            if not _assign_ua_to_land_region(rec, geom, spec):
                continue
            ua_count_all += 1
            z14_16_geoms.append(geom)
            if geoid in z17_ids:
                ua_count_z17 += 1
                z17_geoms.append(geom)

    assigned_packs = list(uhd_packs_override) if uhd_packs_override is not None else get_uhd_packs_for_land_region(spec.slug)
    uhd_boxes_list: list[list[float]] = []
    uhd_z17_ids: list[str] = []
    for pspec in assigned_packs:
        pgeom = unary_union([box(*b) for b in pspec.boxes])
        z14_16_geoms.append(pgeom)
        uhd_boxes_list.extend(list(b) for b in pspec.boxes)
        if 17 in pspec.zooms:
            z17_geoms.append(pgeom)
            uhd_z17_ids.append(pspec.id)

    base_land_geom = unary_union(z14_16_geoms).intersection(clip_union) if z14_16_geoms else Polygon()
    z17_land_geom = unary_union(z17_geoms).intersection(clip_union) if z17_geoms else Polygon()

    raw_land_wl = compile_worklist_from_masks(
        name=f"{spec.slug}_land",
        tier="land-uhd",
        base_geom_4326=base_land_geom,
        zooms=list(spec.zooms),
        chunk_deg=spec.chunk_deg,
        z18_chunk_deg=spec.z18_chunk_deg,
        dedup_owner="coastal",
        zoom_geoms={17: z17_land_geom},
        uhd_boxes=uhd_boxes_list or None,
        metadata={
            "preset": "us-preset-b",
            "kind": "land",
            "region_slug": spec.slug,
            "states": list(spec.states),
            "urban_areas_z14_16": ua_count_all,
            "urban_areas_z17": ua_count_z17,
            "uhd_lidar_packs": [p.id for p in assigned_packs],
            "uhd_lidar_z17_packs": uhd_z17_ids,
            "s102_catalog_used": bool(resolved_s102 is not None and Path(resolved_s102).is_file()),
        },
    )

    # Strict coastal-wins `(z, x, y)` tile-key subtraction: T_land[z] = T_land_raw[z] - T_coastal[z]
    coastal_dedup_wl = compile_worklist_from_masks(
        name=f"{spec.slug}_coastal_dedup_mask",
        tier="coastal-uhd",
        base_geom_4326=coastal_geom,
        zooms=list(spec.zooms),
        chunk_deg=DEFAULT_COASTAL_CHUNK_DEG,
        z18_chunk_deg=spec.z18_chunk_deg,
        dedup_owner="coastal",
    )
    _coastal_kept, deduped_land_wl = deduplicate_worklists(coastal_dedup_wl, raw_land_wl)
    return deduped_land_wl
