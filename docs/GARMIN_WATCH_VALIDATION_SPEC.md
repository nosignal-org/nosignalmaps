# Garmin Watch & Handheld Map Export Validation Specification

Maps every requirement in `docs/GARMIN_WATCH_MAP_SPEC.md` to deterministic offline unit, API, and CLI gates (`GW-01`–`GW-09`) and browser/console UI widget gates (`GW-10`–`GW-12`).

---

## 1. Backend Unit, API & CLI Gates (`GW-01`–`GW-09`)

Executed via `pytest -q tests/test_garmin_kmz.py`:

| Gate | Requirement | Verification Scope | Pass Criteria |
| :--- | :--- | :--- | :--- |
| **`GW-01`** | Watch & handheld profile caps | Unit (`estimate_garmin_kmz` / `export_garmin_kmz`) | `watch` enforces `max_tiles=100`, `max_px=1024`, `max_tile_bytes=3_000_000`; `handheld` enforces `max_tiles=500`, `max_px=1024`, `max_tile_bytes=3_000_000`. |
| **`GW-02`** | Baseline non-progressive JPEG encoding | Unit (binary marker scan on every `files/*.jpg` in `.kmz`) | Every embedded JPEG contains baseline `SOF0` (`0xFFC0`), contains zero progressive `SOF2` (`0xFFC2`) markers, is `<= 1024×1024` px, and is `<= 3,000,000` bytes. |
| **`GW-03`** | Valid `.kmz` ZIP & WGS84 `doc.kml` | Unit (ZIP extraction + XML parsing) | `.kmz` is a valid ZIP containing root `doc.kml` and `files/*.jpg`; every `<GroundOverlay>` has a resolving `<Icon><href>files/...</href></Icon>`, valid WGS84 `<LatLonBox>` (`-180 <= west < east <= 180`, `-90 <= south < north <= 90`), and `<drawOrder>` defaulting to `50` (and honoring custom `0–100` overrides). |
| **`GW-04`** | Auto-zoom downscaling | Unit (oversized bbox + high requested zoom) | When requested `(bbox, zoom)` exceeds `max_tiles`, `effective_zoom` decreases automatically until `tile_count <= max_tiles` and `fits_device` is `True`. |
| **`GW-05`** | Rendering modes (`hillshade`, `slope`, `imagery`) | Unit (synthetic Terrain-RGB PNG/WebP + RGB tiles from tile dir and/or `.zim`) | All three modes render non-empty, valid baseline JPEG tiles with distinct mode output characteristics and accurate georeferencing. |
| **`GW-06`** | `POST /api/mission/garmin-kmz/estimate` contract | API integration test | Returns `200 OK` JSON containing `tile_count`, `max_tiles`, `effective_zoom`, `estimated_bytes`, `fits_device`, and `target_folder == "GARMIN/CustomMaps/"`. |
| **`GW-07`** | `POST /api/mission/garmin-kmz` contract | API integration test | Returns `200 OK` streaming valid `.kmz` bytes with `Content-Type: application/vnd.google-earth.kmz` and headers `X-NoSignal-Garmin-Tiles`, `X-NoSignal-Garmin-Zoom`, and `X-NoSignal-Garmin-Profile`. |
| **`GW-08`** | CLI `terrazim export-garmin-kmz` | CLI subprocess / entrypoint test | Exits `0`, writes a valid `.kmz` satisfying `GW-02`/`GW-03` to the requested `--out` path, and honors `--profile`, `--mode`, `--zoom`, and `--draw-order`. |
| **`GW-09`** | Input validation & error handling | Unit + API negative tests | Rejects malformed, non-finite, inverted (`west >= east` / `south >= north`), or out-of-range WGS84 bboxes, unknown `profile`, unknown `mode`, and out-of-range `draw_order` with explicit error status (`400`/`422`) or `ValueError`. |

---

## 2. Client-Side & UI Widget Gates (`GW-10`–`GW-12`)

Executed via `pytest -q tests/test_garmin_ui_widgets.py`, `cd viewer && npm run typecheck && npm run build`, and `node --check site/mesh/mesh.js`:

| Gate | Requirement | Verification Scope | Pass Criteria |
| :--- | :--- | :--- | :--- |
| **`GW-10`** | Pure client-side `.kmz` exporter | Static/unit checks on `viewer/src/tools/garmin_kmz_exporter.ts` | Reuses `viewer/src/tools/zip_lite.ts`, implements Web Mercator tile-to-WGS84 `<LatLonBox>` conversion, caps canvas stitching at `<= 1024×1024` baseline JPEG, enforces `100` (`watch`) / `500` (`handheld`) auto-zoom budget cap, and defaults `drawOrder` to `50`. |
| **`GW-11`** | Viewer Mission Slicer Garmin Watch Export panel | `viewer/src/tools/mission_slicer_ui.ts` + build budget | Exposes profile selector (`Watch: 100` / `Handheld: 500`), mode selector (`Hillshade` / `Slope` / `Satellite`), DrawOrder (`0–100`, default `50`), live tile-budget/size badge, export button targeting `POST /api/mission/garmin-kmz` with client fallback, USB `GARMIN/CustomMaps/` copy note + Garmin Explore `.gpx` BLE reminder, and keeps `viewer/dist/` strictly `< 1,500,000` bytes. |
| **`GW-12`** | Operator Console (`/mesh/`) Garmin export card | `site/mesh/{index.html,mesh.css,mesh.js}` + syntax/hygiene checks | Provides AOI preset or `bbox [W,S,E,N]`, profile, mode, DrawOrder (`0–100`, default `50`), estimate (`POST /api/mission/garmin-kmz/estimate`) and export (`POST /api/mission/garmin-kmz`) buttons honoring existing auth/`401` handling, preserves `>= 44 px` mobile touch targets and cache-busting query versions, passes `node --check site/mesh/mesh.js`, and contains zero PII, homelab hostnames/site labels, or internal backlog IDs. |

---

## 3. Public Hygiene & Offline Invariants

- All checks run 100% offline with synthetic fixtures (zero network calls, zero billable cloud resources).
- `tests/test_public_repo_hygiene.py` passes with zero PII, homelab labels, or internal backlog IDs across `docs/GARMIN_WATCH_MAP_SPEC.md`, `docs/GARMIN_WATCH_VALIDATION_SPEC.md`, `terrazim/`, `viewer/`, and `site/`.
