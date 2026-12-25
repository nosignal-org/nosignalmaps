# Public Lands, Open Parcels & Boundaries Plan

## 1. Purpose

This document defines the architecture and delivery plan for optional **Public Lands, Open-Data State Parcels, and Administrative/Special-Use/Maritime Boundaries** `.zim` archives (`nosignal_lands_<region>.zim`) in **NoSignalMaps**.

The boundaries subsystem answers one critical field question offline, with zero cellular connectivity and zero recurring subscription: *"Whose land is this, what agency manages it, and is public access allowed?"*

## 2. Core Principles

1. **Public-domain & open-data first:** Only ingest datasets whose licenses allow redistribution inside offline open-source `.zim` archives. Commercial, scraped, or redistribution-restricted parcel aggregators are explicitly rejected at ingestion time.
2. **Privacy by default (PII stripping):** Residential owner names, mailing addresses, taxpayer records, deed holders, phone numbers, and email addresses are stripped during normalization before any feature is serialized or packed.
3. **Not a legal survey:** Every dataset, archive manifest, legend, and click popup states clearly that boundaries are generalized situational-awareness layers—never legal property surveys or boundary determinations.
4. **Zero duplicate vector/raster archives:** Boundary `.zim` packs are `--data-only` archives containing normalized GeoJSON, a compact spatial grid index, and a `.zim.idx` byte-offset sidecar—never duplicate `.pmtiles` pyramids or bundled viewer copies.
5. **Air-gapped field rendering:** All stewardship colors, diagonal hatch patterns (canvas-generated), legends, and popups render offline inside `viewer/` with zero external network requests and full Red-Light OLED compatibility.

## 3. Three-Tier Source Strategy

| Tier | Scope | Included Sources | Typical License |
| :--- | :--- | :--- | :--- |
| **Tier 1 — Federal Public Lands** | National surface management, protected areas, and federal access easements | BLM Surface Management Agency (SMA), USGS PAD-US, Federal MAPLand Act easements & rights-of-way | Public Domain (US Federal) |
| **Tier 2 — Open-Data State Parcels** | State-published cadastral parcels with residential PII stripped by default | Utah (UGRC), Montana (Cadastral), North Carolina (NC OneMap), Colorado, Minnesota, Arkansas, Wisconsin, Massachusetts | Open State Data / Public Domain / CC-BY |
| **Tier 3 — Admin, Special-Use & Maritime** | Jurisdictional, conservation, hunting, airspace, and coastal boundaries | County & municipal boundaries, National Park / Wilderness / Roadless areas, Wildlife / GMU hunt units, FAA Special-Use Airspace (SUA), NOAA/IHO territorial waters & MPAs | Public Domain / Open Government |

## 4. Architecture & Data Flow

```text
Open-Data GeoJSON (Tier 1 / 2 / 3)
        │
        ▼
terrazim/fetch/boundaries.py
  • Commercial aggregator blocklist (rejects ValueError)
  • Strict recursive PII field stripping (default on)
  • Unified schema normalization + geodesic WGS84 acreage
  • Optional bbox clipping & feature deduplication
        │
        ▼
terrazim/zim/boundaries_pack.py
  • --data-only nosignal_lands_<region>.zim (openZIM 6.3, Compression.none on data)
  • map-config.json (layerKind: "boundaries", notLegalSurvey: true, piiStripped: true)
  • data/boundaries.geojson + data/boundaries_index.json
  • Compact .zim.idx byte-offset sidecar (zero .pmtiles)
        │
        ▼
viewer/src/tools/catalog_composer.ts (layerKind: "boundaries")
        │
        ▼
viewer/src/tools/boundaries_bridge.ts
  • Color-coded public-land stewardship fill & outline styling + offline canvas hatch
  • Collapsible WCAG AA stewardship legend + visibility toggle
  • Click popup (agency, designation, access, acreage, parcel ID, "Not a legal survey")
  • Red-Light OLED (#000000, zero backdrop-filter)
```

## 5. Deliverables

1. **Documentation:** `docs/BOUNDARIES_PLAN.md`, `docs/BOUNDARIES_SPEC.md`, `docs/BOUNDARIES_VALIDATION_SPEC.md`.
2. **Python Ingestion & Packing:** `terrazim/fetch/boundaries.py`, `terrazim/zim/boundaries_pack.py`, and `build-boundaries` CLI command in `terrazim/cli.py`.
3. **Viewer Integration:** `viewer/src/tools/boundaries_bridge.ts`, `layerKind: "boundaries"` classification in `viewer/src/tools/catalog_composer.ts`, and minimal wiring in `viewer/src/main.ts` and `viewer/src/styles.css`.
4. **Validation Suite:** `tests/test_boundaries_zim.py` covering offline Tier 1–3 fixtures, PII stripping, aggregator rejection, `.zim` + `.zim.idx` integrity, CLI invocation, and air-gapped Playwright E2E checks.
