# NoSignalMaps Pluggable UI Profiles Plan

## Goal

Enable community-authored, air-gapped field interface themes and HUD layouts on top of the decoupled `nosignal_viewer_core` web viewer and `NoSignalMaps` native clients without shipping executable plugins or bloating the core viewer archive.

## Core Design Principles

1. **Declarative Only (Zero Arbitrary Code Execution):** Every UI profile conforms to the `openmapzim.ui-profile.v1` JSON schema. Profiles configure color tokens, typography scale, touch-target geometry, display/OLED policies, and the arrangement of built-in HUD widgets. Profiles never contain JavaScript or remote asset references.
2. **Air-Gapped & Self-Contained:** Zero external fonts, CDNs, or network fetches. Both `viewer/dist/` and standalone `nosignal_ui_<profile>.zim` packs run fully offline inside Kiwix, loopback servers, and native WebViews.
3. **Strict Size Budgets:**
   - Core viewer bundle (`viewer/dist/`): strictly `< 1.5 MB` (`< 1,500,000` bytes for `pack-viewer`, `< 1,572,864` bytes hard ceiling).
   - Standalone community UI `.zim` pack (`nosignal_ui_<profile>.zim`): strictly `< 2.0 MB` (`< 2,097,152` bytes).
4. **Field Ergonomics & Accessibility:**
   - WCAG AA contrast (`>= 4.5:1` for body/secondary text, `>= 3.0:1` for UI chrome and borders).
   - Touch targets `>= 44×44 px` in handheld mode and `>= 56×56 px` in gloved/vehicle-mount mode.
   - True `#000000` OLED Red-Light mode with zero `backdrop-filter: blur(...)` and zero soft drop shadows when OLED or battery-saver mode is active.

## Store & Platform Compliance (Apple App Store Guideline 2.5.2)

- **Native iOS / Android apps:** Declarative `openmapzim.ui-profile.v1` JSON profiles and safe CSS custom-property tokens are pure data configuration, not executable code. They comply with Apple App Store Guideline 2.5.2 because they do not download, install, or execute arbitrary code that changes app features beyond built-in native/viewer capabilities.
- **Standalone UI `.zim` packs:** Community `.zim` archives (`nosignal_ui_<profile>.zim`) are loaded strictly as **user-opened local documents** (e.g., via Files, Kiwix library, or peer transfer), never fetched from an in-app downloadable plugin store.

## Reference Profiles (Phase 1)

| Profile | Target Use Case | Key Features |
| :--- | :--- | :--- |
| **TrailRig Overland** (`trailrig-overland`) | Off-road rigs, dash/tablet mounts, gloved night driving | `>= 56 px` gloved touch targets, green/blue/red/black trail difficulty palette, MVUM seasonal/vehicle filter chips, live pitch/roll inclinometer HUD widget, convoy pins toggle, 1-tap RF LOS shortcut, Red-Light OLED mode |
| **RidgeLine Backcountry** (`ridgeline-backcountry`) | Hiking, mountaineering, ski touring, low-battery handheld | Thumb-first expandable trail card, `27–45°+` slope/avalanche hazard palette highlight, NOAA sun & cast-shadow scrubber shortcut, offline ZIM cache status pill, OLED battery saver |

## Deliverables

1. Specification documents (`docs/UI_PROFILES_PLAN.md`, `docs/UI_PROFILES_SPEC.md`, `docs/UI_PROFILES_VALIDATION_SPEC.md`).
2. Viewer profile engine (`viewer/src/tools/ui_profile.ts`) with schema validation, `OpenMapZimNativeBridge` interface, CSS token applier, OLED/gloved enforcement, and JSON/QR import-export helpers.
3. Reference profiles (`viewer/src/ui_profiles/trailrig_overland.json`, `viewer/src/ui_profiles/ridgeline_backcountry.json`).
4. Minimal switcher & HUD deck wiring in `viewer/index.html`, `viewer/src/styles.css`, and `viewer/src/main.ts`.
5. Python packager (`terrazim/zim/ui_pack.py`) and CLI command (`pack-ui` on `nosignalmaps-forge` / `terrazim`).
6. Automated unit, CLI, hygiene, and offline Playwright E2E test suite (`tests/test_ui_profiles.py`).

## Future Profiles

Additional profiles following the same schema—such as *Marine (Helm)*, *Tactical*, and *Ham*—can be packaged into `< 2.0 MB` `nosignal_ui_<profile>_<YYYY-MM>.zim` archives without modifying the viewer runtime.
