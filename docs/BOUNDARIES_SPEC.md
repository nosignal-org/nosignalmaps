# Public Lands, Open Parcels & Boundaries Specification

## 1. Unified Open Schema (`nosignal.boundaries.v1`)

Every normalized GeoJSON `Feature` emitted by `terrazim/fetch/boundaries.py` carries a Polygon or MultiPolygon geometry and the following canonical `properties`:

| Field | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `parcel_id` | `string` | Yes | Stable source-scoped identifier (e.g., `BLM-UT-00142` or synthesized deterministic hash if omitted). |
| `acreage` | `number` | Yes | Surface area in US international acres (computed geodesically on WGS84 when absent or invalid). |
| `ownership_class` | `string` | Yes | Canonical class: `blm`, `usfs`, `nps`, `usfws`, `state`, `state_trust`, `tribal`, `dod`, `local`, `private`, `easement`, `wildlife_gmu`, `airspace`, `water_mpa`, `admin`. |
| `managing_agency` | `string` | Yes | Human-readable steward or agency name (e.g., `Bureau of Land Management`, `U.S. Forest Service`). |
| `public_access` | `string` | Yes | Access classification: `open`, `permitted`, `restricted`, `closed`, `seasonal`, `unknown`. |
| `designation` | `string` | Yes | Unit or land designation (e.g., `Wilderness Study Area`, `National Forest`, `State Trust Land`, `Private Parcel`). |
| `source_updated_at` | `string` | Yes | ISO-8601 date or timestamp reported by the upstream source (or UTC ingestion date when omitted). |
| `not_legal_survey` | `boolean` | Yes | Always `true`. |
| `pii_stripped` | `boolean` | Yes | Always `true`. |
| `license_class` | `string` | Yes | One of `public_domain`, `cc0`, `cc_by`, `open_state_data`. |
| `source_tier` | `string` | Yes | One of `tier1`, `tier2`, `tier3`. |
| `source_id` | `string` | Yes | Adapter identifier (e.g., `blm_sma`, `utah_ugrc`, `faa_sua`). |

`geometry` is restricted to GeoJSON `Polygon` or `MultiPolygon` with valid finite `[lon, lat]` coordinates in WGS84 (`EPSG:4326`). Features with unsupported or empty geometries are dropped and counted in metadata.

### Collection Metadata

The top-level `FeatureCollection.metadata` object records:

```json
{
  "schema": "nosignal.boundaries.v1",
  "layer_kind": "boundaries",
  "not_legal_survey": true,
  "disclaimer": "Not a legal survey. Boundaries are generalized for offline situational awareness and navigation only.",
  "pii_stripped": true,
  "feature_count": 42,
  "dropped_invalid_geometry": 0,
  "stripped_pii_field_count": 12,
  "stripped_pii_fields": ["mail_addr", "owner_name", "phone"],
  "counts_by_ownership_class": { "blm": 10, "usfs": 8, "private": 24 },
  "counts_by_public_access": { "open": 18, "closed": 24 },
  "counts_by_source_tier": { "tier1": 18, "tier2": 24 },
  "license_classes": ["open_state_data", "public_domain"],
  "source_ids": ["blm_sma", "utah_ugrc"],
  "bounds": [-112.1, 37.1, -111.9, 37.3]
}
```

## 2. Commercial Aggregator Blocklist

Ingestion unconditionally raises `ValueError` if a provider name, adapter ID, source URL, or collection metadata references any commercial or redistribution-restricted parcel aggregator:

- `regrid` (including `landgrid` / `loveland`)
- `reportall`
- `lightbox`
- `corelogic`
- `attom`

No CLI flag or environment variable disables this check.

## 3. Privacy & PII Stripping Policy

By default (`strip_pii=True`), all parcel and boundary records remove personally identifiable and mailing/contact keys before serialization. Stripped key names (never values) are recorded for auditability.

Exact and pattern-matched forbidden keys (case-insensitive):

- Ownership names: `owner`, `owner_name`, `owner1`, `owner2`, `own_name`, `parcel_owner`, `assessed_owner`, `deed_holder`, `grantee`, `grantor`, `taxpayer`, `tax_payer`, `resident`, `occupant`, `contact_name`, `care_of`, `c_o`
- Mailing & situs addresses: `mail_addr`, `mail_address`, `mailing_address`, `mail_street`, `mail_city`, `mail_state`, `mail_zip`, `mail_line1`, `mail_line2`, `mailing_city`, `mailing_state`, `mailing_zip`, `billing_addr`, `billing_address`, `street_address`, `situs_addr`, `situs_address`
- Direct contact & tax IDs: `phone`, `telephone`, `phone_number`, `email`, `e_mail`, `ssn`, `tax_id`, `ein`

Nested dictionary values inside `properties` are sanitized recursively.

## 4. Supported Source Adapters

### Tier 1 — Federal Public Lands & Easements

- `blm_sma`: BLM Surface Management Agency (`public_domain`)
- `usgs_padus`: USGS Protected Areas Database of the United States (`public_domain`)
- `mapland_easements`: Federal MAPLand Act easements and public-access rights-of-way (`public_domain`)

### Tier 2 — Open-Data State Cadastral Parcels

- `utah_ugrc`: Utah Geospatial Resource Center open parcels (`open_state_data`)
- `montana_cadastral`: Montana Cadastral open parcels (`public_domain`)
- `nc_onemap`: North Carolina OneMap open parcels (`open_state_data`)
- `colorado_parcels`: Colorado open county/state parcel aggregations (`open_state_data`)
- `minnesota_parcels`: Minnesota open parcel datasets (`open_state_data`)
- `arkansas_parcels`: Arkansas GIS Office open parcels (`public_domain`)
- `wisconsin_parcels`: Wisconsin Statewide Parcel Map (`open_state_data`)
- `massachusetts_parcels`: MassGIS standardized open parcels (`public_domain`)

### Tier 3 — Administrative, Special-Use & Maritime

- `county_municipal`: County and municipal administrative boundaries (`public_domain`)
- `nps_wilderness_roadless`: National Park Service, Wilderness, and Inventoried Roadless Areas (`public_domain`)
- `wildlife_gmu`: State wildlife management areas and Game Management Units (`open_state_data`)
- `faa_sua`: FAA Special-Use Airspace (MOA, Restricted, Prohibited, Warning) (`public_domain`)
- `noaa_iho_mpa`: NOAA / IHO territorial waters, EEZ, and Marine Protected Areas (`public_domain`)

## 5. ZIM Archive Layout (`nosignal_lands_<region>.zim`)

- **Canonical filename:** `nosignal_lands_<region>_<YYYY-MM>.zim` or `nosignal_lands_<region>.zim` (legacy alias accepted by viewer: `terrazim_public_lands*.zim`).
- **Default mode:** `--data-only` (lightweight `< 4 KB` HTML stub, zero duplicate viewer bundle, zero `.pmtiles`).
- **Entries:**
  - `index.html` — `< 4 KB` fallback status page pointing users to open the pack inside NoSignalMaps.
  - `map-config.json` — `schema: "nosignal.boundaries-config.v1"`, `layerKind: "boundaries"`, `dataOnly: true`, `notLegalSurvey: true`, `piiStripped: true`, `bounds`, `center`, `counts`, `disclaimer`, `sources`.
  - `data/boundaries.geojson` — uncompressed (`Compression.none`) normalized GeoJSON so `.zim.idx` supports zero-copy HTTP `Range` / Iroh slice extraction.
  - `data/boundaries_index.json` — coarse spatial cell index mapping `cell_id -> {bounds, count, parcel_ids}` for fast client pre-filtering.
- **Sidecar (`<archive>.zim.idx`):** Records `schema: "terrazim.zim-idx.v1"`, `layer_kind: "boundaries"`, `not_legal_survey: true`, `pii_stripped: true`, `feature_count`, `size_bytes`, `sha256`, `bounds`, `tiers: {}`, and `entries["data/boundaries.geojson"] = [offset, length]`.

## 6. Viewer Stewardship Palette & Accessibility

| Ownership Class | Fill | Outline | Style |
| :--- | :--- | :--- | :--- |
| BLM (`blm`) | `#facc15` (yellow, 0.24 alpha) | `#ca8a04` | Solid |
| USFS (`usfs`) | `#22c55e` (green, 0.24 alpha) | `#15803d` | Solid |
| NPS (`nps`) | `#a855f7` (purple, 0.24 alpha) | `#7e22ce` | Solid |
| USFWS (`usfws`) | `#14b8a6` (teal, 0.24 alpha) | `#0f766e` | Solid |
| State / State Trust (`state`, `state_trust`) | `#3b82f6` (blue, 0.22 alpha) | `#1d4ed8` | Solid |
| Tribal / DoD (`tribal`, `dod`) | `#f59e0b` diagonal hatch (offline canvas) | `#94a3b8` | Dashed |
| Private (`private`) | Transparent (unshaded, 0.0 alpha) | `#e5e7eb` | Thin crisp line |
| Easement (`easement`) | None | `#38bdf8` | Dashed |
| Wildlife / GMU (`wildlife_gmu`) | `#84cc16` (0.14 alpha) | `#65a30d` | Dashed |
| FAA Airspace (`airspace`) | `#f97316` (0.14 alpha) | `#ea580c` | Dashed |
| Maritime / MPA (`water_mpa`) | `#06b6d4` (0.18 alpha) | `#0891b2` | Solid |
| Admin (`admin`, `local`) | None | `#cbd5e1` | Dotted/dashed |

### Accessibility & OLED Requirements

- Legend and popup text enforce WCAG AA contrast (`>= 4.5:1` for body text, `>= 3:1` for non-text swatches/chrome).
- All interactive controls (`toggle-boundaries-layer`, `btn-boundaries-legend`, popup close button) support keyboard focus outlines.
- In `body.theme-red-light` and `body.theme-dim-night`, `.boundaries-legend` and `.boundaries-popup` use solid `#000000` background with `backdrop-filter: none !important` and `box-shadow: none !important`.
- Every click popup displays `managing_agency`, `designation`, `public_access`, `acreage`, `parcel_id`, and the explicit `"Not a legal survey"` notice.
