# NoSignalMaps UI Profiles Validation Specification

## 1. Validation Matrix

| ID | Verification Check | Acceptance Criteria | Automated Test |
| :--- | :--- | :--- | :--- |
| **V1** | Reference profile schema validity | `trailrig_overland.json` and `ridgeline_backcountry.json` pass both Python and TypeScript `openmapzim.ui-profile.v1` validators with zero errors. | `tests/test_ui_profiles.py` |
| **V2** | Malformed profile rejection | Validators reject unknown schemas, invalid slug IDs, malformed hex colors, unknown widget IDs, touch targets outside `[44, 96]`, external `http(s)://` URLs, and CSS injection strings (`@import`, `url(...)`, `<script`). | `tests/test_ui_profiles.py` |
| **V3** | Standalone UI `.zim` packaging & `< 2.0 MB` cap | `pack_ui_zim` and CLI `pack-ui` produce valid openZIM archives containing `index.html`, `ui-profile.json`, optional `ui-theme.css`, zero `.pmtiles`, and strictly `< 2,097,152` bytes. Exceeding `max_bytes` fails cleanly without leaving an oversized file. | `tests/test_ui_profiles.py` |
| **V4** | Air-gapped packager guard | `pack_ui_zim` rejects missing `index.html`, external URLs inside profile JSON, and external URLs / `@import` inside optional theme CSS. | `tests/test_ui_profiles.py` |
| **V5** | Viewer bundle size budget | `viewer/dist/` remains strictly `< 1,500,000` bytes (also `< 1,572,864` bytes / `< 1536` KB `du -sk`). | `npm run build && du -sk dist` |
| **V6** | TrailRig Overland E2E | Switching to TrailRig Overland renders gloved controls `>= 56×56 px`, pitch/roll inclinometer HUD (updating accurately from attitude hook), MVUM filter chips (`all`, `4x4`, `high_clearance`, `moto`, `open_now`), convoy pins toggle, and 1-tap RF LOS shortcut opening `#los-drawer`. | Playwright in `tests/test_ui_profiles.py` |
| **V7** | RidgeLine Backcountry E2E | Switching to RidgeLine Backcountry renders `27–45°+` slope/avalanche hazard legend, thumb-first expandable trail card (toggles expanded state), offline ZIM cache pill, and NOAA sun & cast-shadow shortcut toggling cast shadows. | Playwright in `tests/test_ui_profiles.py` |
| **V8** | OLED Red-Light & Battery-Saver enforcement | In Red-Light OLED mode and OLED battery-saver mode, computed background of `body`, `#sidebar`, and `#ui-profile-hud` is `rgb(0, 0, 0)` and `backdrop-filter` is `none`. | Playwright in `tests/test_ui_profiles.py` |
| **V9** | WCAG AA contrast | Body/secondary text inside `#ui-profile-hud` achieves `>= 4.5:1` contrast against `#000000` (and active surface background). | Playwright in `tests/test_ui_profiles.py` |
| **V10** | Air-gapped runtime hygiene | Zero console errors, zero uncaught page errors, and `external_requests == []` across all profile switches and interactions. | Playwright in `tests/test_ui_profiles.py` |
| **V11** | JSON & QR import/export round-trip | Exported profile JSON re-imports cleanly; invalid imported JSON surfaces a visible error without clobbering the active profile. | Playwright & unit checks |
| **V12** | Public-repo hygiene | Zero personal handles, homelab identifiers, private IPs, or backlog IDs across all docs, code, JSON profiles, and tests. | `tests/test_public_repo_hygiene.py` |

## 2. Running Verification Offline

```bash
cd viewer && npm run typecheck && npm run build && du -sk dist
cd ..
PYTHONPATH=. pytest tests/test_ui_profiles.py tests/test_public_repo_hygiene.py -v
```

## 3. Visual Inspection Artifacts

During Playwright verification, capture full-window PNGs covering:
- Default viewer with compact UI Profile switcher.
- TrailRig Overland in Red-Light OLED mode (gloved targets, inclinometer, MVUM chips).
- RidgeLine Backcountry in Day mode (hazard legend, expanded trail card, cache pill).
- RidgeLine Backcountry in OLED Battery-Saver mode (`#000000` surfaces, zero blur).
