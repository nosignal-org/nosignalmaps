# HamZIM & HAM-UI — Validation Specification

> **Status:** Canonical Offline Verification Specification  
> **Companion Docs:** [`HAMZIM_PRD.md`](HAMZIM_PRD.md) · [`HAMZIM_SPEC.md`](HAMZIM_SPEC.md) · [`UI_PROFILES_SPEC.md`](UI_PROFILES_SPEC.md)

---

## 1. Scope & Offline Execution Policy

All validation checks run 100% offline using local fixture data, synthetic DEM rasters, local HTTP servers, and headless Chromium Playwright—with zero external HTTP calls (`external_requests == []`), zero billable cloud VMs, and zero proprietary data redistribution.

---

## 2. Canonical Build & Budget Commands

```sh
# 1. Core viewer TypeScript check, build & < 1.5 MB budget check
cd viewer && npm run typecheck && npm run build && du -sk dist

# 2. Standalone HAM-UI build (< 2.0 MB dist-ham)
cd viewer && npm run build:ham && du -sk dist-ham

# 3. Standalone HAM-UI ZIM packaging (< 2.0 MB nosignal_ui_ham.zim)
PYTHONPATH=. .venv/bin/python -m terrazim.cli pack-ham-ui -o /tmp/nosignal_ui_ham.zim

# 4. Offline pytest + Playwright suites
PYTHONPATH=. .venv/bin/pytest \
  tests/test_hamzim_builders.py \
  tests/test_ham_ui_e2e.py \
  tests/test_ui_profiles.py \
  tests/test_m5_viewer_split.py \
  tests/test_public_repo_hygiene.py -v
```

---

## 3. Verification Matrix (`V1`–`V14`)

| ID | Target Module / Surface | Verification Method | Objective Pass Criteria |
| :--- | :--- | :--- | :--- |
| **V1** | `viewer/src/tools/ham/maidenhead.ts` | Round-trip & geodesic edge/4-corner math | 2/4/6/8/10-char round-trips, antimeridian wraparound, and edge/corner distances match reference WGS84 coordinates within `<= 1 m`; viewport grid caps `<= 400` lines. |
| **V2** | `viewer/src/tools/ham/rf_physics.ts` | Reference ITU-R P.526 & link-budget comparison | FSPL, $F_1$ radius, $v$, and $J(v)$ match ITU-R P.526 within `±0.5 dB` (`50 MHz–10.368 GHz`); Dual-Site Relay intersection matches brute-force pixel truth `100%`; `"Reachable from Here"` ranks `CLEAR -> DIFFRACTION -> BLOCKED`; ITU-R P.833 clutter adds repeatable delta when present and `0 dB` when absent. |
| **V3** | `viewer/src/tools/ham/horizon_mask.ts` | Synthetic cone/ridge DEM & `.PRO`/`.hrz` parser | Horizon elevation angles match analytical slope within `±0.1°`; HFTA `.PRO` emits 72 × 5° radials with monotonic distances; Gpredict `.hrz` & SatPC32 tables parse cleanly. |
| **V4** | `viewer/src/tools/ham/great_circle_greyline.ts` | Spherical geodesic, WMM2025 & solar terminator | Short/Long path True & Magnetic headings match reference vectors within `±0.2°`; antimeridian split emits valid GeoJSON; terminator splits day/night hemispheres at equinox/solstice UTC timestamps; static `AURORAL_OVAL_GEOJSON` `< 100 KB`. |
| **V5** | `viewer/src/tools/ham/rdf_foxhunt.ts` | 3-bearing synthetic foxhunt + terrain-mask toggle | Three clean bearings converge within `<= 100 m` of true transmitter with 1-sigma covariance ellipse; terrain-mask toggle suppresses blocked-LOS false bearing peak. |
| **V6** | `viewer/src/tools/ham/sota_az.ts` | Gaussian summit DEM patch (`1 m` resolution) | 4-connected BFS flood-fill + marching squares emits closed GeoJSON `Polygon` whose boundary elevations satisfy `peak - 25.5 <= elev <= peak - 24.5` m. |
| **V7** | Bundle size & air-gap gate | Byte-size assertions & Playwright route interception | `viewer/dist/` `< 1,500,000` B & `< 1.5 MiB`; `viewer/dist-ham/` `< 2,000,000` B; `nosignal_ui_ham.zim` `< 2,000,000` B; Playwright records `external_requests == []` and zero console/page errors. |
| **V8** | Red-Light OLED & touch ergonomics | Computed CSS & bounding-box audit in Playwright | `red-light` mode enforces `rgb(0, 0, 0)` background on `body`, `#ham-strip`, `#ham-workbench`, cards; `backdrop-filter: none`; WCAG AA `>= 4.5:1` text & `>= 3:1` borders; `>= 44×44 px` standard / `>= 56×56 px` gloved interactive targets; 5-tab workbench accessible. |
| **V9** | Licensing, privacy & repo hygiene | Feed allowlist unit tests & `test_public_repo_hygiene.py` | `validate_ham_source()` unconditionally rejects `repeaterbook` & `radioid` bulk redistribution with `ValueError`; Meshtastic parser keeps `ROUTER`/`ROUTER_LATE`/`REPEATER`/`CLIENT_BASE` with `ok_to_mqtt=True` only and preserves `precision_bits` uncertainty radius; POTA cross-links public lands or flags `point_only=True`; hygiene test reports `0` violations. |
| **V10** | Batch sanity gates & Ed25519 signing | Simulated feed drop/surge & tampered `.hamdelta.json.gz` | `> 15%` row drop or `> 200%` surge aborts publish cleanly without overwriting output; tampered `.hamdelta.json.gz` fails Ed25519/SHA-256 verification and rolls back `BEGIN IMMEDIATE` SQLite transaction. |
| **V11** | SQLite delta parity & BYO preservation | Snapshot + delta vs full rebuild comparison | Applying `.hamdelta.json.gz` matches full `build_ham_sqlite` rebuild `row-for-row` for `stations` and `callsigns` while leaving `user_chirp_channels` & `user_dmr_ids` untouched; typical daily delta `< 50 KB`. |
| **V12** | Query latency (`SQLite` & ZIM shards) | Indexed lookup benchmarks | `callsigns_fts` prefix query `< 5 ms`; `stations_rtree` bbox query `< 2 ms`; pure-ZIM prefix shard (`uls/{c0}/{c1}{c2}.json`) lookup `< 5 ms`. |
| **V13** | `viewer/src/tools/ham/rf_fresnel_3d_layer.ts` | Geometry & WebGL2 Playwright verification | `buildFresnelTubeGeometry()` matches `rf_physics.ts` clearance heights (`exaggeration` sync + `-h_bulge` on `20–120 km`) within `±0.5 m`; layer minified delta `< 10 KB`; Playwright renders zero WebGL/shader errors. |
| **V14** | Offline SGP4 pass clip & NCDXF clock | Reference ISS TLE + horizon mask & 18-slot UTC sweep | `predictTerrainClippedPasses()` matches reference AOS/MAX/LOS within `±2 s` and clips segments below synthetic ridge `HorizonSample[]`; `getActiveNcdxfBeacon()` selects the exact beacon across all `18 × 10 s` slots (`t mod 180 s`). |
