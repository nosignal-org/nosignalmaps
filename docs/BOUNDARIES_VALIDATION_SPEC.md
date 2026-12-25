# Public Lands, Open Parcels & Boundaries Validation Specification

## 1. Validation Goals

Every release touching the boundaries pipeline or viewer overlay must pass fully offline, air-gapped automated checks with zero live network calls, zero commercial data ingestion, zero leaked PII, and zero external requests in Playwright.

## 2. Automated Test Matrix (`tests/test_boundaries_zim.py`)

| Check ID | Description | Acceptance Criteria |
| :--- | :--- | :--- |
| `BND-01` | Tier 1 normalization (`blm_sma`, `usgs_padus`, `mapland_easements`) | All canonical properties present (`parcel_id`, `acreage`, `ownership_class`, `managing_agency`, `public_access`, `designation`, `source_updated_at`, `not_legal_survey: true`, `pii_stripped: true`, `license_class`, `source_tier`). |
| `BND-02` | Tier 2 open-data state parcel adapters (all 8 states) | Utah UGRC, Montana Cadastral, NC OneMap, Colorado, Minnesota, Arkansas, Wisconsin, and Massachusetts normalize cleanly and strip every injected owner name, mailing address, taxpayer, deed holder, phone, email, and SSN field—including nested dicts. |
| `BND-03` | Tier 3 admin/special-use/maritime adapters | County/municipal, NPS/wilderness/roadless, wildlife/GMU, FAA special-use airspace, and NOAA/IHO MPA normalize to canonical `ownership_class` and `source_tier == "tier3"`. |
| `BND-04` | Commercial aggregator rejection | Passing `regrid`, `reportall`, `lightbox`, `corelogic`, or `attom` via adapter ID, source URL, or metadata raises `ValueError` with a clear message. |
| `BND-05` | Geodesic acreage & bbox clipping | Missing `acreage` is computed geodesically on WGS84 (`> 0`). Out-of-bbox features are excluded when `bbox` is provided. Invalid geometries are counted and dropped cleanly. |
| `BND-06` | `--data-only` `.zim` & `.zim.idx` packaging | `build_boundaries_zim(...)` produces `nosignal_lands_<region>.zim` with `map-config.json` (`layerKind: "boundaries"`, `dataOnly: true`, `notLegalSurvey: true`, `piiStripped: true`), `data/boundaries.geojson`, `data/boundaries_index.json`, `< 4 KB` `index.html`, zero `.pmtiles` files, and a `.zim.idx` whose byte-offset range reads back byte-for-byte identical GeoJSON. |
| `BND-07` | CLI `build-boundaries` | `nosignalmaps-forge build-boundaries` builds a valid `.zim` + `.zim.idx` offline from synthetic GeoJSON fixtures and exits non-zero when given a blocked commercial aggregator. |
| `BND-08` | Viewer catalog classification | `CatalogComposer` classifies `nosignal_lands*`, `terrazim_public_lands*`, and `layerKind: "boundaries"` entries as `'boundaries'`. |
| `BND-09` | Offline Playwright E2E | Serving built `viewer/dist/` over loopback with a synthetic boundaries pack verifies stewardship polygons render, click popup displays agency/designation/access/acreage/parcel ID + `"Not a legal survey"`, legend toggle works, layer toggle works, Red-Light OLED renders `#000000` bg with `backdrop-filter: none`, zero console/page errors, and `external_requests == []`. |
| `BND-10` | Bundle budget & hygiene | `viewer/dist/` stays strictly `< 1.5 MB` (`< 1,572,864` bytes) and `tests/test_public_repo_hygiene.py` passes with zero violations. |

## 3. Verification Commands

```bash
# Typecheck, build, and bundle-size gate
cd viewer && npm run typecheck && npm run build && du -sk dist

# Automated pytest + offline Playwright E2E + public repo hygiene
pytest tests/test_boundaries_zim.py tests/test_public_repo_hygiene.py -v
```
