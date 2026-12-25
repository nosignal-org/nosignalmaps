"""Automated resumable HTTP bulk fetcher for open-data public lands & boundary sources."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from terrazim.fetch.boundaries import get_boundary_adapter, reject_commercial_aggregator
from terrazim.fetch.ham_download import download_cached_feed

BOUNDARY_DOWNLOAD_URLS: dict[str, str] = {
    "blm_sma": "https://gis.blm.gov/arcgis/rest/services/lands/BLM_Natl_SMA_LimitedScale/MapServer/0/query?where=1%3D1&outFields=*&f=geojson",
    "usgs_padus": "https://www.sciencebase.gov/catalog/item/652d4fc5d34e44db0e2ee45e",
    "mapland_easements": "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_RightOfWay_01/MapServer/0/query?where=1%3D1&outFields=*&f=geojson",
    "county_municipal": "https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_county_500k.zip",
    "nps_wilderness_roadless": "https://services1.arcgis.com/fBc8EJBxQRMcHlei/arcgis/rest/services/NPS_Land_Resources_Division_Boundary_and_Tract_Data_Service/FeatureServer/2/query?where=1%3D1&outFields=*&f=geojson",
    "faa_sua": "https://adds-faa.opendata.arcgis.com/datasets/dd0d1b726e504137ab3c41b21835d05b_0.geojson",
    "noaa_iho_mpa": "https://marineprotectedareas.noaa.gov/dataanalysis/mpainventory/",
}


def fetch_boundary_source(
    source_id: str,
    *,
    cache_dir: Path,
    session: Any | None = None,
    url_override: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Validate against commercial blocklist and download/cache an open boundary dataset with ETag support."""
    reject_commercial_aggregator(source_id, url_override)
    spec = get_boundary_adapter(source_id)
    url = url_override or BOUNDARY_DOWNLOAD_URLS.get(spec.source_id)
    if not url:
        raise KeyError(
            f"No default bulk download URL registered for boundary adapter '{spec.source_id}'; "
            "supply --input <file> or url_override."
        )
    reject_commercial_aggregator(url)
    ext = ".geojson" if "geojson" in url.lower() else (Path(url.split("?", 1)[0]).suffix or ".geojson")
    res = download_cached_feed(url, Path(cache_dir), f"{spec.source_id}{ext}", session=session, force=force)
    res["source_id"] = spec.source_id
    return res
