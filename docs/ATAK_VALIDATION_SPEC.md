# TerraZIM ATAK 5.3+ & iTAK/MBTiles — Validation Specification (`ATK-01`–`ATK-24`)

> **Companion Documents:** [`ATAK_TDD_PLAN.md`](ATAK_TDD_PLAN.md) · [`SPEC.md`](SPEC.md) · [`ANDROID_APP_VALIDATION_SPEC.md`](ANDROID_APP_VALIDATION_SPEC.md) · [`UHD_LIDAR_CLOUD_VALIDATION_SPEC.md`](UHD_LIDAR_CLOUD_VALIDATION_SPEC.md) · [`plugins/atak-terrazim/README.md`](../plugins/atak-terrazim/README.md)
> **Status:** Canonical Validation & Acceptance Contract v1.0 (Red/Green TDD Baseline)
> **Scope:** Quantified pass/fail acceptance matrix, runnable verification suites, and hardware E2E criteria for TerraZIM's native Android **ATAK 5.3+–5.6+ plugin (`plugins/atak-terrazim/`)**, air-gapped **`https://terrazim.local/`** ZIM WebView interceptor, **`TerraZimElevationSource`** (`0.1 m` Terrain-RGB via `ElevationManager`), **`AtakBridge`** bidirectional CoT sync, **`MissionPackageZimListener`** (`/sdcard/atak/tools/datapackage/`), **TAK Server Marti / CoT 2.0**, and the **pure-TypeScript SQLite3 `.mbtiles` baker** (`viewer/src/tools/atak_mbtiles_exporter.ts`) for ATAK and App Store iTAK.

---

## 1. Execution Commands & Test Suites

| Suite | Working Directory | Command | Gate Coverage |
| :--- | :--- | :--- | :--- |
| **Python ATAK Validation & TDD Suite** | `<repo-root>` | `.venv/bin/pytest -v tests/test_atak_validation_tdd.py` | `ATK-01`–`ATK-03`, `ATK-05`, `ATK-12`, `ATK-18`–`ATK-22` |
| **Plugin & Companion Scaffold Regressions** | `<repo-root>` | `.venv/bin/pytest -v tests/test_mobile_and_plugin_scaffolds.py tests/test_mission_slicer.py` | `ATK-01`, `ATK-18`, `ATK-19` |
| **Public-Release Hygiene Gate** | `<repo-root>` | `.venv/bin/pytest -v tests/test_public_repo_hygiene.py` | All Gates |
| **Viewer Pure-TS MBTiles & AtakBridge Suite** | `viewer` | `node tests/run_atak_tests.mjs` | `ATK-14`–`ATK-16`, `ATK-20`–`ATK-23` |
| **Viewer Existing UHD & Typecheck Gate** | `viewer` | `npm run typecheck && npm test` | `ATK-14`, `ATK-22` |
| **Kotlin JVM Elevation & Plugin Contract Suite** | `plugins/atak-terrazim` | `gradle :elevation-core:test --no-daemon` *(or `./gradlew :elevation-core:test` once wrapper lands)* | `ATK-04`, `ATK-06`–`ATK-17` |
| **16 KB ELF Page-Alignment Verifier** | `<repo-root>` | `python3 scripts/verify_atak_16kb_alignment.py <artifact.apk\|.aar\|.so>` | `ATK-03` |
| **Physical Sonim XP10 + Containerized TAK E2E** | `<repo-root>` | Hardware & Docker runbook (§4 & `ATAK_TDD_PLAN.md` §5) | `ATK-19`, `ATK-24` |

---

## 2. Acceptance Matrix Overview (`ATK-01`–`ATK-24`)

| Gate | Domain | Target Component(s) | Hard Pass Threshold | Blocking? |
| :--- | :--- | :--- | :--- | :---: |
| **`ATK-01`** | Manifest & SPI | `AndroidManifest.xml`, `assets/plugin.xml` | `gov.tak.api.plugin.IPlugin` -> `TerraZimPluginLifecycle`; `plugin-api` uses `${atakApiVersion}` placeholder (CIV/MIL & 5.3–5.6); no `<manifest package=...>`; `usesCleartextTraffic` disabled via `networkSecurityConfig`; compatible with `libkiwix:2.7.0` manifest merger (`tools:replace` if needed, no `android:extractNativeLibs`) | YES |
| **`ATK-02`** | Gradle & Dependencies | `plugins/atak-terrazim/*.gradle.kts`, `gradlew` | Committed `gradlew` matching AGP `8.5.2`; JDK 17; `minSdk=26`, `targetSdk>=34`; `arm64-v8a`; resolvable Maven Kiwix AAR (`org.kiwix:libkiwix:2.7.0`, NOT missing `org.kiwix:libzim:4.1.0`) | YES |
| **`ATK-03`** | 16 KB ELF & ZIP Alignment | `app/build.gradle.kts`, built APK/AAR `.so` | `useLegacyPackaging = false`; APK `lib/arm64-v8a/*.so` stored uncompressed (`compress_type == 0`) with 16 KB ZIP data offset alignment (`offset % 16384 == 0`); every ELF64 `PT_LOAD` segment has `p_align >= 0x4000` (`16384 B`) | YES |
| **`ATK-04`** | Plugin Lifecycle, JNI Load & Signing | `TerraZimPluginLifecycle.kt`, `TerraZimMapComponent.kt` | Resolves `PluginContextProvider`, calls `PluginNativeLoader.init()` + explicitly loads `c++_shared`, `zim`, `zim_wrapper` (or `JNIKiwix(ctx)`) to prevent `UnsatisfiedLinkError`, passes non-null `Intent` to `onCreate`, uses `AtakBroadcast.DocumentedIntentFilter`, registers `ToolbarItem` launching `ACTION_SHOW_VIEWER`; TAK.gov signing documented for Play Store ATAK CIV `5.6.x` | YES |
| **`ATK-05`** | R8 / ProGuard Retention | `app/proguard-rules.pro` | Retains `com.terrazim.atak.**`, `TerraZimDropDownReceiver$AtakBridge` `@JavascriptInterface` methods, `org.kiwix.libzim.**`, and `org.kiwix.libkiwix.**` | YES |
| **`ATK-06`** | Air-Gap Origin & Native Safety | `TerraZimDropDownReceiver.kt` | Only `https://terrazim.local/...` served from `.zim`; non-local hosts, non-HTTPS schemes, AND null-archive state return non-null `WebResourceResponse` (`403`/`503`) — **NEVER `null`**; `ReentrantReadWriteLock`/refcount prevents `Archive.dispose()` SIGSEGV UAF; disposes `Blob` | YES |
| **`ATK-07`** | ZIM Routing & Path Safety | `TerraZimDropDownReceiver.kt` | Resolves ZIM entries + `TileAliaser` redirects (depth-bounded); rejects `..` / `%2e%2e` traversal (`400`/`403`); strips query strings; supports `/content/<id>/` & `/api/catalog.json` multi-ZIM routing | YES |
| **`ATK-08`** | MIME & Binary Headers | `TerraZimDropDownReceiver.kt` | Accurate MIME map (`.html`, `.js`, `.mjs`, `.css`, `.json`, `.geojson`, `.webp`, `.png`, `.pbf`, `.woff2`, `.svg`, `.wasm`); binary payloads pass `encoding = null` (NOT `"utf-8"`); `Cache-Control: no-store` | YES |
| **`ATK-09`** | WebView Security & Range | `TerraZimDropDownReceiver.kt` | `allowFileAccess = false`, `allowContentAccess = false`, `LOAD_NO_CACHE`; RFC 9110 `Range` (`206`/`416`) for large tile/archive streams | YES |
| **`ATK-10`** | 0.1 m Terrain-RGB Math | `TerrainElevationResolver.kt` | `-10000.0 + (R*65536 + G*256 + B)*0.1` roundtrips within `<= 0.051 m` across `-430.5 m .. 8848.9 m`; filters nodata `<= -9999.0 m` & non-finite coords; clamps polar/antimeridian tiles | YES |
| **`ATK-11`** | Multi-Archive UHD Cascade | `TerrainElevationResolver.kt` | Deterministic `z17 -> z16 -> z15 -> z14 -> z13` priority (retaining `z14` when `lidarMinZoom == 14`); skips inter-box gaps in multi-box `boxes`; prefers tightest coverage box then newest `mountOrder`; computes exact `computeUnionBounds()` | YES |
| **`ATK-12`** | ATAK `ElevationManager` Query & HAE | `TerraZimElevationSource.kt` | `override fun query(params: QueryParameters?): Cursor` returns live `ElevationChunk`s (**MUST NOT stub `return Cursor.EMPTY`**); `getBounds()` returns ATAK `Envelope` (not `GeoBounds`); converts MSL -> WGS84 HAE via `EGM96.getHAE()` | YES |
| **`ATK-13`** | Tile Cache, Bitmap & Disposal | `TerraZimElevationSource.kt` | Bounded LRU cache (`<= 256` decoded tiles); `BitmapFactory.Options(ARGB_8888, inPremultiplied=false)` + 256×256 guard; `Blob.dispose()`; `ReentrantReadWriteLock` prevents `Archive.dispose()` SIGSEGV UAF | YES |
| **`ATK-14`** | Kotlin -> JS CoT Sync | `TerraZimDropDownReceiver.kt`, `viewer/src/main.ts` | Guards `GeoPoint.isAltitudeValid(center.altitude)` & `center.isValid` (prevents `JSONException: Forbidden numeric value: NaN`); thread-safe `MapView` snapshot; JS-safe `JSONObject.quote`/`JSON.parse` escaping; queues early `terrazim:atak-sync` until MapLibre `style.load`; bidirectional `CotEvent`/`CotMapComponent` dispatch | YES |
| **`ATK-15`** | JS -> Kotlin `panAtakTo` | `TerraZimDropDownReceiver.kt`, `viewer/src/main.ts` | Validates finite WGS84 `lat ∈ [-90, 90]`, `lon ∈ [-180, 180]`; dispatches on `view.post {}`; viewer invokes `panAtakTo` OR `panHostTo` (never double-pan); guards `NaN` & `9999999.0` HAE sentinel | YES |
| **`ATK-16`** | Non-ATAK Fallback | `viewer/src/main.ts` | Zero uncaught exceptions when `window.AtakBridge` and `window.TakBridge` are absent; XSS-safe `escapeHtml()` popup formatting | YES |
| **`ATK-17`** | Data Package Watcher | `MissionPackageZimListener.kt` | Uses API 29+ `FileObserver(File, Int)` + ATAK `FileSystemUtils.getItem("tools/datapackage")` + `DocumentedIntentFilter`; recurses into `datapackage/files/<manifest-uid>/`, `incoming/`, `transfer/` (verified live on XP10 ATAK 5.6); deduplicates `FileObserver` vs `AtakBroadcast` | YES |
| **`ATK-18`** | Safe `.zip` Extraction & Manifest v2 | `MissionPackageZimListener.kt`, `terrazim/mission/slicer.py` | Zip Slip defense; **atomic `.tmp` -> rename** (prevents mmap `SIGBUS`); does NOT double-broadcast `ACTION_ZIM_LOADED` (prevents UHD data-only clobber); disconnects `HttpURLConnection`; `MissionPackageManifest version="2"` XML valid | YES |
| **`ATK-19`** | TAK Server Marti & CoT 2.0 | `terrazim/mission/tak_client.py` | `POST /Marti/sync/missionupload` returns SHA-256 hash; `PUT /Marti/api/missions/{name}/contents`; `POST /Marti/api/cot` emits valid CoT 2.0 XML with UTC ISO-8601 `stale > start`, XML-escaped `<contact>`, clamped battery | YES |
| **`ATK-20`** | Pure-TS SQLite3 Integrity | `viewer/src/tools/atak_mbtiles_exporter.ts` | Valid 100-byte SQLite3 header (`page_size=4096`, UTF-8); `PRAGMA integrity_check == 'ok'` via real `sqlite3` CLI & Python `sqlite3` on populated AND **empty (`[]` tiles / `{}` metadata)** tables | YES |
| **`ATK-21`** | MBTiles 1.3 Schema & Index | `viewer/src/tools/atak_mbtiles_exporter.ts` | Creates `metadata(name, value)`, `tiles(zoom_level, tile_column, tile_row, tile_data)`, AND **`CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)`** matching Python slicer & ATAK/iTAK | YES |
| **`ATK-22`** | TMS Y-Flip & Dynamic Metadata | `viewer/src/tools/atak_mbtiles_exporter.ts` | Exact TMS Y-flip `2^z - 1 - yXyz` across `z=0..17`; required metadata keys (`name`, `type`, `version`, `format`, `bounds`, `center`, `minzoom`, `maxzoom`, `description`); non-hardcoded region name/filename | YES |
| **`ATK-23`** | Overflow & Multi-Level B-Tree | `viewer/src/tools/atak_mbtiles_exporter.ts` | Byte-exact BLOB roundtrip across leaf overflow boundaries (`0 B`, `4050..4062 B`, `4581 B`, `8153..8154 B`, `64 KB`, `256 KB`), `> 4 KB` metadata values, UTF-8 diacritics/emoji, and `>= 600`-tile multi-level interior B-tree | YES |
| **`ATK-24`** | Sonim XP10 & TAK Server E2E | Physical XP10 (`ATAK-CIV 5.6.x`) + Docker TAK | Pure-TS `.mbtiles` imported & visually rendered in ATAK on XP10; Data Package delivered to `/sdcard/atak/tools/datapackage/`; CoT flow verified against ephemeral Docker TAK Server; `0` leftover containers | YES |

---

## 3. Detailed Gate Specifications

### 3.1 Group A — Plugin Lifecycle, Build, Signing & 16 KB Alignment (`ATK-01`–`ATK-05`)

1. **ATAK 5.3+–5.6+ API Compatibility (`ATK-01`, `ATK-02`):**
   - `AndroidManifest.xml` MUST declare `<meta-data android:name="plugin-api" android:value="${atakApiVersion}" />` so `civ` and `mil` product flavors inject their respective API tokens (`com.atakmap.app@5.3.0.CIV` or `5.6.0.CIV` / `.MIL`) without hardcoding `.CIV` for all flavors.
   - `plugins/atak-terrazim/` MUST ship a pinned Gradle wrapper (`gradlew`, `gradle/wrapper/gradle-wrapper.properties`) compatible with AGP `8.5.2` (Gradle `8.7`–`8.9`), because host Gradle `9.x` fails on AGP `8.5.2`.
   - Native ZIM dependency MUST resolve from configured Maven repositories. `org.kiwix:libzim:4.1.0` does **not** exist on Google Maven, Maven Central, or JitPack; Maven Central ships **`org.kiwix:libkiwix:2.7.0`** AAR containing `org.kiwix.libzim.*` (`Archive`, `Entry`, `Item`, `Blob`, `FdInput`) and 16 KB-aligned `arm64-v8a` `.so` libraries.
2. **16 KB ELF Page Alignment (`ATK-03`):**
   - Android 15+ devices with 16 KB kernel page size reject native `.so` libraries whose ELF64 `PT_LOAD` `p_align < 0x4000` or whose APK ZIP entry is compressed.
   - `scripts/verify_atak_16kb_alignment.py` parses ELF64 program headers directly (zero external NDK binary requirement on CI runners) and fails with exit code `1` if any `arm64-v8a`/`x86_64` `.so` has `p_align < 0x4000` or `compress_type != ZIP_STORED` inside an `.apk`.
3. **Play Store ATAK CIV vs SDK Debug Signing Reality (`ATK-04`):**
   - Stock Google Play **ATAK-CIV** (observed on Sonim XP10: `com.atakmap.app.civ` `5.6.0.12 [playstore]`, `targetSdk=35`) enforces TAK.gov cryptographic signature verification and rejects developer-signed plugins.
   - Local developer debugging requires an ATAK SDK debug build (with matching debug keystore) OR submission of `assembleCivRelease` to the **TAK.gov Third-Party Plugin Signing Pipeline**.

### 3.2 Group B — Air-Gapped `https://terrazim.local/` WebView Interceptor (`ATK-06`–`ATK-09`)

- **Zero Network Leakage (`ATK-06`):** `shouldInterceptRequest` MUST NEVER return `null`. When `uri.scheme != "https"` or `uri.host != "terrazim.local"`, return `HTTP 403 Offline Only`. When no `.zim` archive is mounted, return `HTTP 503 No Archive Loaded` (returning `null` causes Android WebView to issue a live external DNS/HTTPS lookup for `terrazim.local`).
- **Path Normalization & Traversal Defense (`ATK-07`):** Decode path segments, strip leading `/`, default empty path to `index.html`, reject any `..` segment or backslash with `HTTP 400`/`403`, follow ZIM redirects up to max depth `8`, and support `/content/<archive_id>/...` + `/api/catalog.json` when multi-ZIM UHD overlays are mounted.
- **Binary Encoding (`ATK-08`):** Pass `encoding = null` (NOT `"utf-8"`) to `WebResourceResponse` for binary MIME types (`image/webp`, `image/png`, `application/x-protobuf`, `font/woff2`, `application/wasm`, `application/octet-stream`).

### 3.3 Group C — `TerraZimElevationSource` & `0.1 m` Elevation Queries (`ATK-10`–`ATK-13`)

- **Formula (`ATK-10`):**
  $$h_{\text{m}} = -10000.0 + (R \cdot 65536 + G \cdot 256 + B) \cdot 0.1$$
- **Resolution Ladder (`ATK-11`):** `z17 -> z16 -> z15 -> z13`, honoring `map-config.json` (`uhdLidarMaxZoom`, `lidarMaxZoom`, `maxZoom`, multi-box `boxes`, `uhdBounds`), falling through on missing tiles or `-10000.0 m` nodata pixels.
- **`ElevationManager` Contract (`ATK-12`):** Registering `TerraZimElevationSource` with `ElevationManager.registerElevationSource()` only supplies elevation to ATAK's cursor readout, DTED tools, and route profiles if `override fun query(params: QueryParameters?): Cursor` yields `ElevationChunk` instances wrapping `sampleElevationMeters(lat, lon)`. Returning `Cursor.EMPTY` is a blocking defect.

### 3.4 Group D — `AtakBridge` Bidirectional CoT Marker Sync (`ATK-14`–`ATK-16`)

- **Thread Safety & Injection Defense (`ATK-14`):** `@JavascriptInterface` methods execute on WebView's JavaBridge background thread; reads of `MapView.centerPoint` and `MapView.rootGroup` must be safely snapshotted without racing GL/UI mutations. `pushAtakStateToViewer()` MUST pass state via `JSONObject.quote(stateJson)` + `JSON.parse(...)` (never raw string interpolation into `evaluateJavascript`) so malicious callsigns containing `</script>`, `\u2028`, or `\u2029` cannot break JS execution.
- **Coordinate & HAE Hygiene (`ATK-15`, `ATK-16`):** `panAtakTo(lat, lon)` MUST reject `NaN`, `Infinity`, `|lat| > 90`, or `|lon| > 180`. Viewer `main.ts` MUST invoke `panAtakTo` preferentially (not both `panAtakTo` and `panHostTo`), guard `Number.isFinite(hae)` and ATAK's `9999999.0` unknown-altitude sentinel, and degrade gracefully with zero errors when `window.AtakBridge` is absent.

### 3.5 Group E — Mission Package Watcher & TAK Server (`ATK-17`–`ATK-19`)

- **Storage & Observer Modernization (`ATK-17`):** Replace deprecated `FileObserver(String, Int)` with API 29+ `FileObserver(File, Int)` watching `/sdcard/atak/tools/datapackage/` (and subdirectories `files/`, `incoming/`, `transfer/`). On Android 11+ (`targetSdk >= 30`), leverage ATAK's `FileSystemUtils` / IO provider or `AtakBroadcast` file URIs rather than assuming raw `WRITE_EXTERNAL_STORAGE`. Deduplicate concurrent triggers from `FileObserver` and `AtakBroadcast` (`IMPORT_COMPLETE` / `PACKAGE_RECEIVED`) via per-path lock/debounce (`>= 500 ms`).
- **Atomic Extraction (`ATK-18`):** Never overwrite an active `.zim` in-place while `libzim` has it memory-mapped (`SIGBUS` crash risk). Write extracted `.zim` to `<name>.zim.tmp`, fsync/close, and atomically rename into `/sdcard/atak/terrazim/`.

### 3.6 Group F — Pure-TS SQLite3 `.mbtiles` Baker for iTAK & ATAK (`ATK-20`–`ATK-23`)

- **SQLite3 B-Tree Page Invariants (`ATK-20`):** In SQLite3 format 3, the 2-byte "start of cell content area" header field at offset `+5` interprets `0` as **`65536`**, NOT `page_size` (`4096`). Empty leaf/interior B-tree pages MUST write `4096` (`0x1000`), never `0`; writing `0` produces `Tree N page N: free space corruption` in `PRAGMA integrity_check;`.
- **MBTiles 1.3 Index Parity (`ATK-21`):** Both ATAK and App Store iTAK rely on the MBTiles 1.3 schema:
  ```sql
  CREATE TABLE metadata (name text, value text);
  CREATE TABLE tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob);
  CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);
  ```
- **Dynamic Region Naming (`ATK-22`):** `exportViewportToMbtiles()` MUST derive `metadata.name` and `filename` from the active region/options rather than hardcoding `TerraZIM Yosemite ATAK` / `terrazim_yosemite_atak.mbtiles`.

---

## 4. Red-Phase TDD Defect Register (Verified Failing Assertions)

Every defect below was independently reproduced by executing the automated TDD suites in this branch (zero weakened assertions):

| Defect ID | Gate | File & Location | Observed Failure / Root Cause | Exposing Test(s) |
| :--- | :--- | :--- | :--- | :--- |
| **`BUG-ATK-01`** | `ATK-20` | `viewer/src/tools/atak_mbtiles_exporter.ts` (`packLeafPage` L179, `buildInteriorLayer` L222) | Writes `0` (meaning `65536`) instead of `PAGE_SIZE` (`4096`) when `contentEnd === PAGE_SIZE`, causing real `sqlite3` `PRAGMA integrity_check` to fail with `Tree 3 page 3: free space corruption` on empty tiles or empty metadata | `viewer/tests/atak_mbtiles_and_bridge.ts` (`ATK-20-EDGE`), `tests/test_atak_validation_tdd.py::test_atk20_edge_*` |
| **`BUG-ATK-02`** | `ATK-21` | `viewer/src/tools/atak_mbtiles_exporter.ts` (`buildMbtilesSqliteBytes`) | Emits zero SQLite indexes (`sqlite_master` has no `tile_index`), violating MBTiles 1.3 spec and forcing full-table scans in ATAK/iTAK | `viewer/tests/atak_mbtiles_and_bridge.ts` (`ATK-21`), `tests/test_atak_validation_tdd.py::test_atk21_*` |
| **`BUG-ATK-03`** | `ATK-22` | `viewer/src/tools/atak_mbtiles_exporter.ts` (`exportViewportToMbtiles` L470–488) | Hardcodes `name: 'TerraZIM Yosemite ATAK'` and `filename: 'terrazim_yosemite_atak.mbtiles'` for all regions | `viewer/tests/atak_mbtiles_and_bridge.ts` (`ATK-22-EXPORT`) |
| **`BUG-ATK-04`** | `ATK-14`–`ATK-15` | `viewer/src/main.ts` (L881–882, L4316–4319) | CoT click invokes BOTH `panAtakTo` and `panHostTo` unconditionally, formats `NaN`/`9999999.0` HAE without finiteness/sentinel guard, and drops early `terrazim:atak-sync` events fired before MapLibre style loads | `viewer/tests/atak_mbtiles_and_bridge.ts` (`ATK-15`) |
| **`BUG-ATK-05`** | `ATK-02`, `ATK-05` | `plugins/atak-terrazim/app/build.gradle.kts` (L129), `proguard-rules.pro`, root dir | References non-existent `org.kiwix:libzim:4.1.0` (Maven Central ships `org.kiwix:libkiwix:2.7.0` with 16 KB `.so`s), omits `gradlew` wrapper, and omits `org.kiwix.libkiwix.**` ProGuard rule | `tests/test_atak_validation_tdd.py::test_atk02_*`, `test_atk05_*` |
| **`BUG-ATK-06`** | `ATK-01` | `plugins/atak-terrazim/app/src/main/AndroidManifest.xml` | Hardcodes `plugin-api="com.atakmap.app@5.3.0.CIV"` instead of `${atakApiVersion}`, keeps deprecated `<manifest package=...>`, and enables `usesCleartextTraffic="true"` | `tests/test_atak_validation_tdd.py::test_atk01_*` |
| **`BUG-ATK-07`** | `ATK-11`–`ATK-13` | `TerraZimElevationSource.kt` (L172–191, L256–262), `TerrainElevationResolver.kt` (L166) | `query()` returns `Cursor.EMPTY` stub; `getBounds()` returns `GeoBounds` instead of `Envelope` (compile error); returns raw MSL instead of `EGM96.getHAE()` (15–50 m error); lacks `inPremultiplied=false` & 256×256 check; `Archive.dispose()` UAF & `Blob.dispose()` leak; `buildLidarZoomLadder` skips `z14` when `maxZ >= 15` | `AtakValidationSpecTddTest.testAtak11*`, `testAtak12*`, `tests/test_atak_validation_tdd.py::test_atk12_*` |
| **`BUG-ATK-08`** | `ATK-04` | `TerraZimPluginLifecycle.kt` & `TerraZimMapComponent.kt` | Unused `ToolbarItem` import; queries `Context::class.java` instead of `PluginContextProvider`; missing `PluginNativeLoader.init()` + explicit `c++_shared`/`zim`/`zim_wrapper` (`JNIKiwix`) native load (reproduced on XP10 as `UnsatisfiedLinkError: Archive.setNativeArchive`); passes `null` `Intent` to `onCreate`; uses `android.content.IntentFilter` instead of `AtakBroadcast.DocumentedIntentFilter` | `AtakValidationSpecTddTest.testAtak04*` |
| **`BUG-ATK-09`** | `ATK-06`–`ATK-09` | `TerraZimDropDownReceiver.kt` | `activeArchive.get() ?: return null` leaks DNS/HTTPS; `prev?.dispose()` UAF SIGSEGV; `Blob.dispose()` leak; zero HTTP `Range` (`206`) support; missing `https` scheme & `..` traversal checks; passes `"utf-8"` charset on binary tiles; `webView?.destroy()` not forced onto UI thread | `AtakValidationSpecTddTest.testAtak06*`, `testAtak08*` |
| **`BUG-ATK-10`** | `ATK-14`–`ATK-15` | `TerraZimDropDownReceiver.kt` (L186–270) | Guaranteed `JSONException` crash on `Double.NaN` altitude in `getMapCenterJson()`; zero `CotEvent` bidirectional dispatch or `MapEventDispatcher` live updates; `panAtakTo` lacks finite WGS84 validation; `pushAtakStateToViewer` lacks JS escaping; `view.mapResolution` mislabeled as `"zoom"` | `AtakValidationSpecTddTest.testAtak14And15*` |
| **`BUG-ATK-11`** | `ATK-17`–`ATK-18` | `MissionPackageZimListener.kt` | Non-recursive deprecated `FileObserver(String)` misses real ATAK `datapackage/{files,incoming,transfer}/`; double-loads & clobbers active viewer with data-only UHD archive via redundant `ACTION_ZIM_LOADED`; in-place `.zim` overwrite (`SIGBUS` risk); `Environment.getExternalStorageDirectory()` instead of `FileSystemUtils.getItem()`; `HttpURLConnection` leak | `AtakValidationSpecTddTest.testAtak17*` |

---

## 5. Verified Hardware & Containerized TAK Server E2E Baseline (`ATK-24`)

Physical end-to-end validation was executed on a **Sonim XP10** (`Sonimtech XP9900`, Android `12` / API `31`, `arm64-v8a`) running **Google Play ATAK-CIV `5.6.0.12`** (`targetSdk=35`) paired with an ephemeral Docker TAK Server (`adb reverse` TCP `18087` + Marti HTTP, fully torn down after verification):

| Hardware Verification Step | Gate | Verified Result |
| :--- | :---: | :--- |
| **Pure-TS `.mbtiles` -> Native ATAK CIV 5.6** | `ATK-20`–`ATK-24` | **PASS** — 66 Yosemite 1m LiDAR PNG tiles (`z12`–`z14`, overflow tiles up to `120 KB`, `6,012,928 B`); `PRAGMA integrity_check = ok`; `EXPLAIN QUERY PLAN -> SEARCH tiles USING INDEX tile_index`; rendered natively in ATAK with zero TMS Y-inversion |
| **Containerized TAK Server CoT SA & Marker Sync** | `ATK-19`, `ATK-24` | **PASS** — Live TCP CoT SA (`a-f-G-U-C`) + keepalives (`t-x-c-t` <-> `t-x-c-t-r`, green server status) and injected `TerraZIM-LZ-HalfDome` marker rendered on Half Dome |
| **TAK Marti Mission Data Package Delivery** | `ATK-17`, `ATK-18`, `ATK-24` | **PASS** — `12.3 MB` `terrazim_yosemite_mission_dp.zip` (`MANIFEST/manifest.xml` v2 + `.zim` + `.cot`) downloaded over `/Marti/sync/content` (`HTTP 200`); ATAK unpacked payload to `/sdcard/atak/tools/datapackage/files/<manifest-uid>/terrazim_us-ca-yosemite.zim` |
| **16 KB ELF & ZIP-Offset APK Packaging** | `ATK-02`, `ATK-03` | **PASS** — Built APK (`org.kiwix:libkiwix:2.7.0`, AGP `8.5.2`, Gradle `8.9`, `useLegacyPackaging = false`) verified all 5 `arm64-v8a` `.so`s (`libc++_shared.so`, `libkiwix.so`, `libkiwix_wrapper.so`, `libzim.so`, `libzim_wrapper.so`) `STORED`, `zip_offset % 16384 == 0`, `ELF PT_LOAD = 0x4000`, `zipalign -c -p -v 4` PASS |
| **On-Device `libkiwix` + `:elevation-core` + Air-Gapped WebView** | `ATK-04`, `ATK-06`, `ATK-10` | **PASS** — Exposed P0 `UnsatisfiedLinkError` when `Archive(path)` is called without prior `PluginNativeLoader.loadLibrary` / `JNIKiwix(ctx)`; once loaded, opened `terrazim_us-ca-yosemite.zim` (477 entries), queried `0.1 m` z15 LiDAR elevations (**Half Dome `2692.1 m`**, **Yosemite Valley `1209.2 m`**, **Glacier Point `2194.2 m`**), and served 16 WebView assets from `https://terrazim.local/` with zero HTTP daemon |
| **Ephemeral Docker TAK Teardown** | `ATK-24` | **PASS** — Zero leftover TAK containers, networks, or volumes (`docker ps -a`, `docker network ls`, `docker volume ls` clean) |

