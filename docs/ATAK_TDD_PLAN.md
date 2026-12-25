# TerraZIM ATAK 5.3+ & iTAK/MBTiles — TDD Plan & Test Architecture

> **Companion Documents:** [`ATAK_VALIDATION_SPEC.md`](ATAK_VALIDATION_SPEC.md) · [`SPEC.md`](SPEC.md) · [`ANDROID_APP_TDD.md`](ANDROID_APP_TDD.md)
> **Status:** Canonical Test-Driven Development & CI Gating Plan v1.0
> **Goal:** Establish a strict **Red -> Green -> Refactor** engineering loop and multi-layer automated test architecture covering TerraZIM's native Android ATAK plugin, viewer `AtakBridge`, pure-TypeScript SQLite3 `.mbtiles` baker, TAK Server Marti/CoT integration, and physical Sonim XP10 hardware verification.

---

## 1. Red / Green / Refactor Workflow

Every bug fix or feature addition across `plugins/atak-terrazim/`, `viewer/src/tools/atak_mbtiles_exporter.ts`, `viewer/src/main.ts`, and `terrazim/mission/` MUST follow this 5-step TDD lifecycle:

```mermaid
flowchart LR
    R["1. RED\nWrite/run failing test\nmapped to ATK-XX"] --> V["2. VERIFY FAILURE\nConfirm exact assertion\n(no mock bypass)"]
    V --> G["3. GREEN\nMinimal fix on isolated\nworktree branch"]
    G --> RF["4. REFACTOR\nClean code + hygiene +\nzero warnings"]
    RF --> E2E["5. GATE & E2E\nCI suites + 16 KB ELF +\nXP10 / TAK Server"]
```

### Non-Negotiable TDD Rules
1. **Never weaken a failing assertion** to turn CI green. Every failing assertion in `ATK-01`–`ATK-24` represents a real specification requirement (SQLite integrity, air-gap sovereignty, 16 KB page alignment, ATAK `ElevationManager` compliance).
2. **Isolate fixes per domain in clean git worktrees** branched from `origin/main` so each Forgejo PR carries:
   - Exact root cause and failing test output (Red proof),
   - Minimal production code fix,
   - Full passing test run across Python (`pytest`), Node/TS (`node --test`), Kotlin (`gradle :elevation-core:test`), and `tests/test_public_repo_hygiene.py` (Green proof).
3. **Cross-verify pure-TS binary formats with reference native engines.** Pure-TS SQLite3 output is NEVER trusted solely by self-written JS decoders — every `.mbtiles` test validates output with **real `sqlite3` CLI and Python `sqlite3`** (`PRAGMA integrity_check;`, `PRAGMA quick_check;`, schema introspection, and byte-exact `hex(tile_data)` queries).

---

## 2. Multi-Layer Test Architecture Pyramid

```mermaid
flowchart TB
    L5["Layer 5: Physical Hardware & Containerized TAK Server E2E\n(Sonim XP10 ATAK-CIV 5.6.x + Ephemeral OrbStack TAK Server)\nGate: ATK-19, ATK-24"]
    L4["Layer 4: Android Instrumented & Robolectric Tests (:app)\n(WebViewClient air-gap, ElevationManager.getElevation, FileObserver)\nGate: ATK-04, ATK-06..ATK-18 (requires ATAK SDK main.jar)"]
    L3["Layer 3: Python pytest Validation & Binary Audit Suite\n(tests/test_atak_validation_tdd.py + scripts/verify_atak_16kb_alignment.py)\nGate: ATK-01..ATK-03, ATK-05, ATK-12, ATK-18..ATK-22"]
    L2["Layer 2: Kotlin / JVM Unit Tests (:elevation-core)\n(TerrainElevationResolverTest + AtakValidationSpecTddTest)\nGate: ATK-04, ATK-06..ATK-17 (runs in ~4s without Android SDK)"]
    L1["Layer 1: Viewer TS / Node + Real sqlite3 Verification\n(viewer/tests/atak_mbtiles_and_bridge.ts via esbuild + node --test)\nGate: ATK-14..ATK-16, ATK-20..ATK-23 (runs in <250ms)"]

    L1 --> L2 --> L3 --> L4 --> L5
```

### 2.1 Layer 1 — Viewer Pure-TS MBTiles & `AtakBridge` (`viewer/tests/atak_mbtiles_and_bridge.ts`)
- **Runner:** `node tests/run_atak_tests.mjs` (bundles TypeScript via `esbuild` with deterministic mock relief tile PNG renderer and runs Node's built-in `node:test` runner — zero Vitest/Jest bloat, keeping `viewer/package.json` lean).
- **Coverage:**
  - 100-byte SQLite3 file format header (`SQLite format 3\0`, `page_size=4096`, `UTF-8`, file size multiple of `4096`).
  - Real `sqlite3` CLI `PRAGMA integrity_check;` and `PRAGMA quick_check;` across normal tiles, **empty tiles `[]`**, **empty metadata `{}`**, exact leaf overflow boundaries (`0 B`, `1 B`, `489 B`, `4050..4062 B`, `4581 B`, `8153..8154 B`, `64 KB`, `256 KB`), `> 4 KB` metadata overflow, UTF-8 diacritics/emoji, and **600-tile multi-level interior B-trees**.
  - MBTiles 1.3 `UNIQUE INDEX tile_index` verification for ATAK & App Store iTAK lookup speed.
  - TMS Y-flip math `(2^z) - 1 - yXyz` across `z=0..17` and `exportViewportToMbtiles()` zoom/tile-cap/dynamic-region naming assertions.
  - `window.AtakBridge` vs `window.TakBridge` vs browser fallback behavior, `terrazim:atak-sync` listener wiring, CoT click single-pan guard, `escapeHtml` XSS safety, and finite/sentinel HAE formatting.

### 2.2 Layer 2 — Kotlin / JVM Unit Tests (`plugins/atak-terrazim/elevation-core`)
- **Runner:** `cd plugins/atak-terrazim && ./gradlew :elevation-core:test --no-daemon` (or `gradle :elevation-core:test` prior to wrapper commit).
- **Architectural Design:** Pure-Kotlin business logic lives in `:elevation-core` (zero Android framework or proprietary TAK SDK `main.jar` compile dependency), enabling sub-5-second JVM execution on any developer machine or CI runner:
  - `TerrainElevationResolverTest.kt`: 8 comprehensive dynamic zoom cascade (`z17 -> z16 -> z15 -> z13`), multi-box disjoint UHD gap skipping, nodata fallback, and union-bounds tests.
  - `AtakValidationSpecTddTest.kt`: full dynamic range `-430.5 m .. 8848.9 m` `0.1 m` precision, polar/antimeridian clamping, non-finite coordinate guards, custom tile templates, Zip-Slip basename sanitization, and contract checks over `:app` Kotlin sources (`TerraZimElevationSource`, `TerraZimDropDownReceiver`, `TerraZimPluginLifecycle`, `MissionPackageZimListener`).
- **Refactor Target (Green Phase):** Extract pure-Kotlin protocol helpers from `:app` into `:elevation-core` so Robolectric/SDK-free JVM tests exercise them directly:
  - `ZimWebViewRouter`: URL scheme/host air-gap guard, path normalization, traversal rejection, MIME & binary charset selection, HTTP `Range` parsing.
  - `AtakBridgeSanitizer`: WGS84 bounds validation, CoT GeoJSON builder, JS-safe payload quoting.
  - `MissionPackageDebouncer`: Zip-Slip validation, atomic `.tmp` staging path resolution, event deduplication window.

### 2.3 Layer 3 — Python `pytest` Validation & 16 KB ELF Verifier (`tests/test_atak_validation_tdd.py`)
- **Runner:** `.venv/bin/pytest -v tests/test_atak_validation_tdd.py`
- **Coverage:**
  - `AndroidManifest.xml` & `assets/plugin.xml` XML schema & security hardening (`ATK-01`).
  - Gradle config, `gradlew` wrapper presence, `arm64-v8a` ABI, `useLegacyPackaging = false`, and resolvable Kiwix Maven coordinates (`ATK-02`).
  - `scripts/verify_atak_16kb_alignment.py` verified against synthetic 16 KB-aligned uncompressed APKs (pass), 4 KB-aligned ELF64 binaries (reject), and compressed `.so` APK entries (reject) (`ATK-03`).
  - `proguard-rules.pro` retention rules (`ATK-05`).
  - CoT 2.0 XML (`terrazim.mission.tak_client.build_cot_beacon_xml`) and `MissionPackageManifest version="2"` (`terrazim.mission.slicer.build_tak_manifest_xml`) XML compliance & escaping (`ATK-18`, `ATK-19`).
  - End-to-end Node/esbuild -> pure-TS `buildMbtilesSqliteBytes` -> **Python `sqlite3`** cross-check and parity comparison against Python's `render_shaded_mbtiles()` (`ATK-20`–`ATK-22`).

### 2.4 Layer 4 — Android Instrumented & Robolectric Tests (`plugins/atak-terrazim/app`)
Once `libs/main.jar` (ATAK 5.3+–5.6+ CIV SDK) or `atak-gradle-takdev` credentials are provisioned in local/CI builds:
1. **Robolectric JVM Tests (`app/src/test/`):**
   - `TerraZimDropDownReceiverTest`: mock `WebResourceRequest` verifying `https://terrazim.local/index.html` returns `200`, `https://evil.example/` returns `403`, unset archive returns `503` (never `null`), `.webp` returns `encoding == null`.
   - `TerraZimElevationSourceTest`: construct `QueryParameters` bbox over a real test `.zim` fixture, call `query(params)`, iterate `ElevationSource.Cursor`, assert `ElevationChunk.sample(lat, lon)` returns within `±0.1 m` of known ground truth.
   - `MissionPackageZimListenerTest`: deliver duplicate `FileObserver` + `IMPORT_COMPLETE` events for a test Mission `.zip`, verify single atomic extraction and `ACTION_ZIM_LOADED` broadcast.
2. **Android Instrumented Tests (`app/src/androidTest/`):**
   - Run on API 31+ / API 35 (16 KB emulator image) device/emulator verifying `org.kiwix.libzim.Archive` JNI load (`UnsatisfiedLinkError == 0`), real WebP `BitmapFactory.decodeByteArray` lossless Terrain-RGB pixel readback, and WebView JS <-> `AtakBridge` roundtrip.

### 2.5 Layer 5 — Physical Sonim XP10 & Ephemeral Containerized TAK Server E2E
- **Device Baseline:** Sonim XP10 (`XP9900`, `arm64-v8a`, Android 12 / API 31, `com.atakmap.app.civ` `5.6.x [playstore]`).
- **MBTiles Native ATAK Test:**
  1. Bake a real Yosemite/AOI `.mbtiles` using TerraZIM's pure-TS exporter (or verified output).
  2. Push via `adb push <file>.mbtiles /sdcard/atak/imagery/`.
  3. Launch ATAK-CIV, open Imagery Overlay / Import Manager, pan/zoom to AOI bounds, confirm crisp tile rendering, and capture `adb exec-out screencap -p`.
- **Containerized TAK Server Harness (Strict Teardown Hygiene):**
  1. Launch TAK Server (e.g., OpenTAKServer / FreeTAKServer) **strictly inside an ephemeral Docker container** (OrbStack on macOS / Docker on Linux CI) on an isolated bridge network.
  2. Route XP10 connectivity via `adb reverse` or LAN IP; test Data Package upload (`/Marti/sync/missionupload`), Mission attachment, Data Package arrival into `/sdcard/atak/tools/datapackage/`, and live CoT 2.0 XML `<event>` roundtrip.
  3. **Mandatory Teardown:** Stop and remove all TAK containers, networks, and temporary volumes (`docker rm -f ... && docker volume prune -f`) immediately after verification; confirm `docker ps -a` shows **zero** leftover TAK containers.

---

## 3. 16 KB ELF Page-Alignment Verification Runbook (`ATK-03`)

Run against any built `.apk`, `.aar`, or extracted `.so`:

```bash
# Pure-Python ELF64 PT_LOAD + uncompressed APK ZIP + 16 KB ZIP data-offset verification (CI-safe, no NDK required)
python3 scripts/verify_atak_16kb_alignment.py --strict-zip-offset --json path/to/atak-terrazim-civ-debug.apk

# Optional Android NDK 27+ llvm-readelf & zipalign cross-check on built APK / extracted arm64-v8a .so
"$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/darwin-x86_64/bin/llvm-readelf" -l libzim.so | grep LOAD
"$ANDROID_HOME/build-tools/34.0.0/zipalign" -c -p -v 4 path/to/atak-terrazim-civ-debug.apk
# Expected: Align 0x4000 (16384) or greater on every LOAD segment, and offset % 16384 == 0 for STORED .so entries
```

---

## 4. CI Gating Rules (`.github/workflows/ci.yml` & Forgejo)

| CI Job | Trigger | Commands | Gate Policy |
| :--- | :--- | :--- | :--- |
| **`hygiene`** | Every PR & `main` | `pytest tests/test_public_repo_hygiene.py -v` | **Blocking** — zero PII, zero `/Users/<user>/`, zero secrets, zero `BL-\d+` |
| **`viewer-atak-tests`** | Every PR touching `viewer/` or `docs/ATAK_*` | `cd viewer && npm ci && npm run typecheck && npm test && node tests/run_atak_tests.mjs` | **Blocking** once `BUG-ATK-01`..`04` fixes land *(Advisory during Red-phase TDD PR)* |
| **`atak-jvm-tests`** | Every PR touching `plugins/atak-terrazim/` | `cd plugins/atak-terrazim && ./gradlew :elevation-core:test --no-daemon` | **Blocking** once `BUG-ATK-05`..`11` fixes land *(Advisory during Red-phase TDD PR)* |
| **`python-atak-tdd`** | Every PR touching `plugins/`, `viewer/`, `terrazim/mission/`, `tests/` | `pytest tests/test_atak_validation_tdd.py tests/test_mobile_and_plugin_scaffolds.py tests/test_mission_slicer.py -v` | **Blocking** once corresponding fix PRs merge |
| **`atak-apk-16kb-gate`** | Release tags / TAK SDK CI secret present | `./gradlew assembleCivRelease && python3 scripts/verify_atak_16kb_alignment.py app/build/outputs/apk/civ/release/*.apk` | **Blocking** prior to TAK.gov Third-Party Signing Pipeline upload |

### Recommended PR Merge Sequencing
1. **PR 1 (`fix/atak-mbtiles-and-bridge`):** Fixes `BUG-ATK-01`..`BUG-ATK-04` -> turns `viewer/tests/run_atak_tests.mjs` and Python `ATK-20`/`ATK-21` (`EXPLAIN QUERY PLAN -> SEARCH tiles USING INDEX tile_index`) **100% GREEN** (verified live on Sonim XP10 ATAK CIV 5.6).
2. **PR 2 (`fix/atak-plugin-build-and-lifecycle`):** Replaces missing `org.kiwix:libzim:4.1.0` with `org.kiwix:libkiwix:2.7.0`, adds Gradle 8.9 wrapper (`gradlew`), hardens `AndroidManifest.xml` (`${atakApiVersion}`, `tools:replace="android:label"`, scoped `networkSecurityConfig`) + `proguard-rules.pro`, and fixes `TerraZimPluginLifecycle.kt` (`PluginContextProvider`, `PluginNativeLoader.init` + explicit `c++_shared`/`zim`/`zim_wrapper` / `JNIKiwix` native load, `ToolbarItem` launcher, `DocumentedIntentFilter`).
3. **PR 3 (`fix/atak-plugin-runtime-features`):** Fixes `TerraZimDropDownReceiver.kt`, `TerraZimElevationSource.kt`, `TerrainElevationResolver.kt` (`z14` fallback), and `MissionPackageZimListener.kt` (recursive `datapackage/files/<uid>/` watching, atomic `.tmp` rename, no UHD clobber).
4. **PR 4 (`test/atak-validation-spec-tdd`):** Lands `docs/ATAK_VALIDATION_SPEC.md`, `docs/ATAK_TDD_PLAN.md`, `scripts/verify_atak_16kb_alignment.py`, and all executable test suites — verified 100% GREEN when combined with PRs 1–3.
