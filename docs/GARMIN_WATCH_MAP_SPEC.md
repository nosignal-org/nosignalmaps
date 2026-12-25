# Garmin Watch & Handheld Map Export Specification

**Scope:** Exporting offline terrain relief, slope, and imagery overlays from `NoSignalMaps` into Garmin-compatible **Custom Maps (`.kmz`)** (Phase 1), plus forward roadmaps for **native vector `.img`** (Phase 2) and **optional USB/OTG sync helpers** (Phase 3).

---

## 1. Architecture & Transport Constraints

Garmin restricts third-party apps from transferring raster or vector map layers over Bluetooth Low Energy (BLE). Consequently, map delivery splits cleanly by artifact type:

| Artifact | Transport | Device Destination | Purpose |
| :--- | :--- | :--- | :--- |
| **`.gpx` / `.kml`** (routes, tracks, waypoints) | BLE via Garmin Explore (existing `viewer/src/tools/gpx_kml_io.ts`) | Synced into device courses/waypoints | Lightweight navigation vectors |
| **`.kmz` Custom Maps** (Phase 1) | USB mass storage / MTP | `GARMIN/CustomMaps/` | High-detail LiDAR hillshade, slope, or imagery overlays |
| **`.img` Vector Maps** (Phase 2) | USB mass storage / MTP | `GARMIN/` | Multi-zoom contours, trails, roads, and hydrography |

This capability extends the existing offline bake/slice engine — Mission Slicer (`.zip` / `.mbtiles` / `.zim`), PACE concentric Bullseye rings, `.zim` + `.zim.idx` zero-duplication byte-offset sidecars, and pure-JS zip packaging (`viewer/src/tools/zip_lite.ts`) — so watch and handheld tiles are rendered on demand from the same immutable source archives with zero duplicate pre-baked raster storage.

---

## 2. Phase 1 — Garmin Custom Maps (`.kmz`) Contract

### 2.1 Device Profiles & Hard Limits

| Profile | `max_tiles` | `max_px` (per tile edge) | `max_tile_bytes` | Target Folder | Notes |
| :--- | :---: | :---: | :---: | :--- | :--- |
| **`watch`** (default) | `100` | `1024` | `3,000,000` | `GARMIN/CustomMaps/` | Garmin outdoor watches (e.g., Fenix / Epix / Tactix / Enduro class) |
| **`handheld`** | `500` | `1024` | `3,000,000` | `GARMIN/CustomMaps/` | Garmin handheld GPS units (e.g., GPSMAP / Montana / inReach class) |

### 2.2 JPEG Tile Encoding Rules

Every image tile embedded inside the `.kmz` archive **must** satisfy Garmin's Custom Maps decoder constraints:

- **Baseline non-progressive JPEG only:** Start-of-Frame marker `SOF0` (`0xFFC0`) must be present. Progressive JPEG (`SOF2`, `0xFFC2`) is **strictly forbidden** because Garmin firmware rejects or skips progressive images.
- **Colorspace:** Standard 8-bit `RGB` (no alpha channel, no CMYK, no WebP/PNG).
- **Dimensions:** `width <= 1024` px and `height <= 1024` px (typically `256×256`, `512×512`, or stitched `1024×1024`).
- **Per-tile byte cap:** `<= 3,000,000` bytes (`~2.86 MiB`). If an encoded tile exceeds `3,000,000` bytes at the initial quality, step JPEG quality downward until it fits or fail explicitly.
- **No external references:** Zero HTTP URLs or remote `<href>` targets inside `doc.kml`.

### 2.3 `.kmz` Archive Layout & KML Schema

A `.kmz` output is a standard ZIP archive containing:

- `doc.kml` at the archive root (UTF-8 XML, KML 2.2 namespace `http://www.opengis.net/kml/2.2`).
- `files/<tile_name>.jpg` flat under `files/` (no nested subdirectories).

Each tile has a corresponding `<GroundOverlay>` inside `<Document>`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>NoSignalMaps Export</name>
    <GroundOverlay>
      <name>tile_z13_x1234_y3120</name>
      <drawOrder>50</drawOrder>
      <Icon>
        <href>files/tile_z13_x1234_y3120.jpg</href>
      </Icon>
      <LatLonBox>
        <north>37.289900</north>
        <south>37.256410</south>
        <east>-112.939453</east>
        <west>-112.983398</west>
      </LatLonBox>
    </GroundOverlay>
  </Document>
</kml>
```

- **Coordinates:** Strictly WGS84 decimal degrees (`-180 <= west < east <= 180`, `-90 <= south < north <= 90`) derived from Web Mercator tile bounds.
- **`<drawOrder>`:** Configurable integer in `[0, 100]`, defaulting to **`50`** (controls stacking relative to base vector maps on the Garmin device; values `>= 50` render above standard base contours and roads, lower values render beneath).

### 2.4 Rendering Modes

| Mode | Source Input | Output Description |
| :--- | :--- | :--- |
| **`hillshade`** (default) | Terrain-RGB (`PNG`/`WebP`) from `tiles_dir` or `.zim` + `.zim.idx` | Horn 3×3 directional hillshade raster optimized for small-screen contrast |
| **`slope`** | Terrain-RGB (`PNG`/`WebP`) from `tiles_dir` or `.zim` + `.zim.idx` | Slope-angle color ramp highlighting steep / cliff terrain |
| **`imagery`** | RGB/satellite tiles from `tiles_dir` or imagery `.zim` + `.zim.idx` | Pass-through RGB satellite/aerial mosaic converted to baseline JPEG |

*(UI selectors labeled "Satellite" map to the canonical API mode `"imagery"`.)*

### 2.5 Auto-Zoom Downscaling

If the requested `(bbox, zoom)` produces more tiles than `max_tiles` (100 for `watch`, 500 for `handheld`), the exporter automatically decrements `effective_zoom` one level at a time until `tile_count <= max_tiles` (stopping at zoom `0` if needed).

- `effective_zoom` reports the final zoom actually budgeted/exported.
- `fits_device` is `true` when `tile_count <= max_tiles` (and per-tile constraints are satisfiable), `false` otherwise.
- When the requested area still exceeds `max_tiles` even at the minimum supported zoom or contains zero intersecting source tiles, the exporter surfaces a clear error or warning rather than silently emitting a corrupt archive.

---

## 3. HTTP API Contract (`terrazim-slicer`)

Both endpoints live on the Mission Slicer HTTP server (`terrazim/mission/server.py`) and reuse existing WGS84 bounding-box / geometry parsing and source resolution.

### 3.1 Request Body (Shared Schema)

```json
{
  "bbox": [-112.99, 37.18, -112.91, 37.26],
  "profile": "watch",
  "mode": "hillshade",
  "zoom": 13,
  "draw_order": 50,
  "name": "mission_overlay"
}
```

| Field | Type | Required | Default | Constraints |
| :--- | :--- | :---: | :---: | :--- |
| `bbox` | `[west, south, east, north]` | Yes (unless `geometry`/`geojson` provided) | — | Finite WGS84 floats, `west < east`, `south < north` |
| `profile` | string | No | `"watch"` | `"watch"` \| `"handheld"` |
| `mode` | string | No | `"hillshade"` | `"hillshade"` \| `"slope"` \| `"imagery"` |
| `zoom` | int | No | auto / source max | Non-negative integer; downscaled if needed to fit `max_tiles` |
| `draw_order` | int | No | `50` | Integer in `[0, 100]` |
| `name` | string | No | `"nosignal_garmin"` | Sanitized to safe filename slug for `Content-Disposition` |

### 3.2 `POST /api/mission/garmin-kmz/estimate`

Returns a JSON tile and byte budget without rendering or streaming the `.kmz`:

```json
{
  "tile_count": 24,
  "max_tiles": 100,
  "effective_zoom": 13,
  "estimated_bytes": 1440000,
  "fits_device": true,
  "target_folder": "GARMIN/CustomMaps/"
}
```

| Response Field | Type | Contract |
| :--- | :--- | :--- |
| `tile_count` | int | Tile count at `effective_zoom` |
| `max_tiles` | int | `100` (`watch`) or `500` (`handheld`) |
| `effective_zoom` | int | Final zoom after any auto-zoom downscale |
| `estimated_bytes` | int | Conservative byte estimate for the resulting `.kmz` archive |
| `fits_device` | bool | `true` iff the budgeted export fits within device `max_tiles` |
| `target_folder` | string | Always `"GARMIN/CustomMaps/"` |

### 3.3 `POST /api/mission/garmin-kmz`

Streams the generated `.kmz` binary archive directly to the caller:

- **Status:** `200 OK`
- **`Content-Type`:** `application/vnd.google-earth.kmz`
- **`Content-Disposition`:** `attachment; filename="<slug>.kmz"`
- **Custom Response Headers:**
  - `X-NoSignal-Garmin-Tiles`: integer tile count in the archive
  - `X-NoSignal-Garmin-Zoom`: integer `effective_zoom` used to render tiles
  - `X-NoSignal-Garmin-Profile`: `"watch"` or `"handheld"`

### 3.4 Error Responses

Invalid inputs return structured JSON errors (`400 Bad Request` or `422 Unprocessable Entity`):

- Malformed, non-finite, inverted, or out-of-range WGS84 `bbox`
- Unknown `profile` (must be `"watch"` or `"handheld"`)
- Unknown `mode` (must be `"hillshade"`, `"slope"`, or `"imagery"`)
- Out-of-range `draw_order` (must be `0–100`)
- Unauthenticated operator console requests return `401 Unauthorized` when session auth is enabled (handled cleanly by the console's existing auth flow).

---

## 4. CLI & Client-Side Export Surfaces

### 4.1 CLI (`terrazim export-garmin-kmz`)

Provides reproducible headless exports from local `tiles_dir` or `.zim` archives without starting the HTTP server:

```bash
terrazim export-garmin-kmz \
  --bbox -112.99,37.18,-112.91,37.26 \
  --profile watch \
  --mode hillshade \
  --zoom 13 \
  --draw-order 50 \
  --out ./mission_overlay.kmz
```

### 4.2 Browser / Viewer Client (`viewer/src/tools/garmin_kmz_exporter.ts`)

- Reuses `viewer/src/tools/zip_lite.ts` to assemble valid `.kmz` archives fully offline in the browser with zero external requests.
- Implements Web Mercator tile-to-WGS84 `<LatLonBox>` conversion, `<= 1024×1024` canvas stitching to baseline JPEG, `100` (`watch`) / `500` (`handheld`) auto-zoom downscale budgeting, and configurable `drawOrder` (default `50`).
- Mission Slicer UI provides profile selector, mode selector (`Hillshade` / `Slope` / `Satellite`), DrawOrder (`0–100`), live tile-budget/size badge, export button (preferring `POST /api/mission/garmin-kmz` when the slicer API is reachable, with client-side fallback/error guidance), and a concise USB `GARMIN/CustomMaps/` copy note + Garmin Explore `.gpx` BLE reminder.
- **`viewer/dist/` size guardrail:** Remains strictly `< 1,500,000` bytes.

### 4.3 Operator Console (`/mesh/`)

- Compact **"Garmin Watch (.kmz) Export"** card offering AOI preset or explicit `bbox [W, S, E, N]`, profile (`Watch 100` / `Handheld 500`), mode (`Hillshade` / `Slope` / `Satellite`), DrawOrder (`0–100`, default `50`), estimate trigger (`POST /api/mission/garmin-kmz/estimate`), and `.kmz` download (`POST /api/mission/garmin-kmz`).
- Preserves existing auth modal (`401` handling via console API helper), tooltips, `>= 44 px` mobile touch targets, and zero external requests.

---

## 5. Phase 2 Roadmap — Native Vector Garmin `.img`

Native `.img` maps remove the `100`/`500` Custom Map tile ceiling and enable fast panning/zooming across entire regions directly on watches and handhelds:

1. **Contour generation (`gdal_contour`):** Extract elevation contours from source DEM tiles (e.g., `10 m` / `20 m` / `40 ft` minor/major intervals depending on terrain relief) into OSM-compatible XML/PBF.
2. **Tile splitting (`splitter`):** Partition merged contour + trail/road/hydrography vector datasets (`TrailZIM` / OSM extracts) into Garmin-sized sub-tiles (`areas.list`) avoiding node-density overflows.
3. **Compilation (`mkgmap`):** Compile sub-tiles into a single routable/non-routable `gmapsupp.img` or uniquely named `GARMIN/<region>.img` with unique `family-id` (`FID`) and `product-id` (`PID`).
4. **Device styling (`TYP`):** Author a high-contrast custom `.typ` definition tuned for transflective MIP and AMOLED Garmin screens (distinct dashed trail grades, legible contour labels, clear water polygons).
5. **Packaging boundary:** Run `gdal_contour` + `splitter` + `mkgmap` inside an optional containerized builder or desktop CLI tool so the core `< 1.5 MB` offline viewer and lightweight Python slicer container remain dependency-free.

---

## 6. Phase 3 Roadmap — Optional USB/OTG Sync Helper

An optional local helper streamlining USB mass-storage / MTP handoffs without cloud accounts:

- **Volume discovery:** Detect attached Garmin devices by verifying the presence of a root `GARMIN/` directory (and `GarminDevice.xml` metadata when present).
- **Preflight checks:** Verify free storage, existing file counts inside `GARMIN/CustomMaps/` (so combined `.kmz` overlays stay within the device's `100` / `500` total tile budget), and filename collision handling.
- **Atomic copy routing:**
  - `.kmz` → `GARMIN/CustomMaps/`
  - `.img` → `GARMIN/`
  - Optional `.gpx` → `GARMIN/NewFiles/`
- **Surface options:** Desktop CLI (`terrazim garmin-sync`), optional WebUSB / File System Access API helper in supported Chromium browsers, and mobile USB-OTG copy flow on Android handhelds.
- **Safety:** Never delete existing user tracks, activities, or factory basemaps; always report safe-eject readiness after flushing writes.

---

## 7. Security, Privacy & Offline Invariants

- **100% offline capable:** Tile reading, JPEG encoding, KML generation, `.kmz` packaging, and USB handoff require zero outbound internet access.
- **Zero telemetry / PII:** Exported `.kmz` and `doc.kml` contain only map tiles, WGS84 bounds, and user-supplied map title metadata.
- **Auth preserved:** On authenticated `/mesh/` console deployments, export requests route through existing session auth without bypassing access controls.
