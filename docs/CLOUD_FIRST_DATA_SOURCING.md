# Cloud-First Public Dataset Sourcing Policy

**Status:** Mandatory for all NoSignalMaps, NoSignalMesh, MarineZIM, TerraZIM, HamZIM, and StreetZIM data pulls and regional builds.

## 1. Core Rule: AWS / Google Cloud First

Before calling **any** dynamic REST, ArcGIS `ImageServer/exportImage`, WMS, WFS, WCS, or Overpass API endpoint for bulk or regional dataset pulls, **always check cloud object storage and static bulk mirrors first**:

1. **AWS Registry of Open Data** (`s3://` unsigned via `--no-sign-request` or HTTPS `https://<bucket>.s3.amazonaws.com/`)
2. **Google Cloud Public Datasets** (`gs://gcp-public-data-*` / `https://storage.googleapis.com/...` / Earth Engine exports)
3. **Cloud-Optimized Formats & Static Bulk Mirrors** (Source Cooperative `source.coop`, Geofabrik `.osm.pbf`, static `.bag`/`.h5`/COG archives with `Accept-Ranges: bytes`)

Dynamic rendering endpoints (like ArcGIS `exportImage`) serialize server-side mosaicking behind tight rate limits and 90-second timeouts, leaving multi-core build hosts 95%+ idle. Pulling native compressed rasters/vectors directly from S3/GCS/static archives lets local build machines saturate CPU, RAM, and NVMe I/O at order-of-magnitude higher throughput with zero server-side resampling loss.

## 2. Canonical Public Dataset Sources by Domain

| Domain | Primary Cloud / Bulk Sources (USE FIRST) | Avoid for Bulk Builds |
| :--- | :--- | :--- |
| **Bathymetry & Hydrography** | **AWS S3 (unsigned):**<br>• `s3://noaa-ocs-hydrodata-pds` (OCS qualified `.bag`/`.tiff` + `esd_surveys.fgb`)<br>• `s3://noaa-s102-pds` (IHO S-102 Ed. 3.0.0 HDF5, `ed3.0.0/`)<br>• `s3://noaa-ocs-nationalbathymetry-pds` (BlueTopo GeoTIFFs + tile scheme `.gpkg`)<br>• `s3://noaa-nos-coastal-lidar-pds` (1 m Topobathy LiDAR DEMs / STAC / LAZ)<br>• `s3://noaa-dcdb-bathymetry-pds` (Crowdsourced Bathymetry)<br>**Static Bulk Archive:**<br>• `https://data.ngdc.noaa.gov/platforms/ocean/nos/coast/<BUCKET>/<SURVEY_ID>/BAG/*.bag` (supports HTTP/2 + byte ranges; strip synthetic `_interp*m` suffixes for VR BAGs) | ArcGIS `bag_bathymetry/ImageServer/exportImage` (use query API for discovery metadata/footprints only, never bulk raster rendering) |
| **Terrain / LiDAR / DEM** | **AWS S3 (unsigned):**<br>• `s3://usgs-lidar-public` (USGS 3DEP EPT/COG)<br>• `s3://copernicus-dem-30m` & `s3://copernicus-dem-90m` (GLO-30 / GLO-90 COGs)<br>• `s3://elevation-tiles-prod` (Terrain Tiles / Terrarium / Skadi)<br>**Google Cloud:**<br>• `gcp-public-data-*` / Earth Engine bulk GeoTIFF exports | USGS National Map WMS / dynamic `exportImage` endpoints |
| **Satellite & Aerial Imagery** | **AWS S3 (unsigned):**<br>• `s3://sentinel-cogs` (`sentinel-2-l2a-cogs`, COGs)<br>• `s3://naip-analytic` (USDA NAIP, requester-pays/public mirrors as applicable)<br>• `s3://usgs-landsat` (Landsat Collection 2)<br>**Google Cloud:**<br>• `gcp-public-data-sentinel-2` & `gcp-public-data-landsat`<br>**Other Cloud COGs:** EOX Sentinel-2 cloudless COGs | Tile-by-tile XYZ/WMTS scraping of live public viewers |
| **OSM / Streets / Vector Maps** | **AWS S3 (unsigned):**<br>• `s3://osm-pds` (OpenStreetMap Planet/extracts)<br>• `s3://daylight-map-distribution` (Daylight OSM distribution)<br>• `s3://overturemaps-us-west-2` (Overture Maps GeoParquet)<br>**Bulk Mirror:** Geofabrik regional `.osm.pbf` extracts | Overpass API for regional/state/national pulls |
| **POIs / Trails / Public Lands** | **AWS S3 / Cloud GeoParquet:**<br>• `s3://overturemaps-us-west-2` (Places, Transportation, Buildings, Base)<br>• Source Cooperative (`https://source.coop/`)<br>• Direct USGS / USFS / BLM bulk `.gpkg` / `.parquet` / `.zip` downloads | Paginated ArcGIS `FeatureServer` dumps when bulk `.gpkg`/`.parquet` exists |

## 3. Build Host Saturation Discipline (Multi-Core Runners)

When executing pulls and compilations on high-core hosts (e.g., 32 cores, 124 GiB RAM, 1.4 TB NVMe):

1. **High-concurrency bulk fetch:** Pull native compressed objects directly with **`16–32` concurrent HTTP/S3 streams**, atomic `.tmp` → rename writes, resumable skips, and bounded exponential backoff.
2. **Zero redundant intermediate GeoTIFFs:** Open native `.bag` (HDF5 — use `MODE="RESAMPLED_GRID", RESX="1.0", RESY="1.0"` for Variable-Resolution BAGs), S-102 `.h5`, and COGs directly in `rasterio`/GDAL rather than asking a remote server to re-render intermediate rasters.
3. **Cache-local grouped rendering:** Group tile batches by identical sorted source raster list (ordered coarsest → finest so higher-resolution surveys overwrite lower-resolution ones) with bounded per-worker LRU handle caches (`MARINEZIM_MAX_OPEN_HANDLES=32`, `GDAL_CACHEMAX=512`).
4. **Saturate CPU cores:** Default worker pools to `nproc - 2` (e.g., **`30` workers on a 32-core runner**), leaving 2 cores for OS I/O, compression, and network handling.
5. **Antimeridian & nodata safety:** Always guard `transform_bounds(..., EPSG:4326)` against `> 10°` wrap-around jumps (critical for Alaska) and filter BAG `1000000.0` nodata strictly (`np.abs(tmp) < 100000.0`) before compositing.
6. **Discovery fallback check:** When implementing any new dataset fetcher, document in the PR/commit message which AWS Open Data (`https://registry.opendata.aws/`), Google Cloud Public Dataset, and Source Cooperative sources were checked first and why any non-cloud fallback was required.
