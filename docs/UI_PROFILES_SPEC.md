# NoSignalMaps UI Profile Specification (`openmapzim.ui-profile.v1`)

## 1. Overview

A UI profile is a declarative JSON document that customizes the visual theme, touch geometry, display power policy, trail/hazard palettes, and active HUD widget deck of the NoSignalMaps viewer and compatible native shells.

Canonical schema identifier: **`openmapzim.ui-profile.v1`**

Standalone UI `.zim` filename convention: **`nosignal_ui_<profile>[_<YYYY-MM>].zim`**

## 2. JSON Schema

```json
{
  "schema": "openmapzim.ui-profile.v1",
  "id": "trailrig-overland",
  "name": "TrailRig Overland",
  "version": "1.0.0",
  "description": "High-contrast gloved overland rig interface with inclinometer and MVUM filters.",
  "author": "NoSignalMaps",
  "display": {
    "defaultTheme": "red-light",
    "oledMode": true,
    "batterySaver": false,
    "disableBackdropBlur": true
  },
  "touch": {
    "glovedMode": true,
    "minTargetPx": 56
  },
  "tokens": {
    "accent": "#f87171",
    "accentContrast": "#000000",
    "bgPanel": "#000000",
    "bgElevated": "#000000",
    "border": "#b91c1c",
    "textPrimary": "#fca5a5",
    "textMuted": "#f87171",
    "radiusPx": 10,
    "fontScale": 1.05
  },
  "palettes": {
    "trailDifficulty": {
      "easy": "#22c55e",
      "moderate": "#38bdf8",
      "hard": "#ef4444",
      "extreme": "#e2e8f0"
    },
    "slopeHazard": {
      "low": "#34a853",
      "moderate": "#f59e0b",
      "elevated": "#f97316",
      "high": "#ef4444",
      "extreme": "#dc2626"
    }
  },
  "widgets": [
    "inclinometer",
    "mvum_chips",
    "convoy_toggle",
    "rf_los_shortcut",
    "oled_red_light"
  ],
  "defaults": {
    "landMode": "topo_sun",
    "mvumFilter": "all",
    "castShadows": false,
    "convoyPinsVisible": false,
    "trailCardExpanded": false
  }
}
```

### 2.1 Field Constraints

| Field | Type | Constraints |
| :--- | :--- | :--- |
| `schema` | string | Required. Must equal `"openmapzim.ui-profile.v1"`. |
| `id` | string | Required. Lowercase slug matching `^[a-z0-9][a-z0-9_-]{1,47}$`. |
| `name` | string | Required. Non-empty display name, max 64 chars. |
| `version` | string | Required. Semver string matching `^\d+\.\d+\.\d+$`. |
| `description` | string | Optional. Plain text, max 240 chars. |
| `author` | string | Optional. Plain text, max 64 chars. |
| `display.defaultTheme` | enum | `"day" \| "dim-night" \| "red-light"`. |
| `display.oledMode` | boolean | When `true` with `red-light` or `dim-night` or `batterySaver`, enforces `#000000` background and disables `backdrop-filter`. |
| `display.batterySaver` | boolean | Enables viewer battery-saver defaults (defers 3D extrusion & disables blur). |
| `display.disableBackdropBlur` | boolean | Explicitly disables CSS `backdrop-filter` across sidebar, drawers, and HUD deck. |
| `touch.glovedMode` | boolean | When `true`, runtime enforces minimum `56×56 px` interactive controls inside the profile deck and switcher. |
| `touch.minTargetPx` | number | Integer between `44` and `96`. Runtime clamps gloved mode to `>= 56`. |
| `tokens.*` | hex color / number | Colors must match `#RGB`, `#RRGGBB`, or `#RRGGBBAA`. `radiusPx` in `[0, 24]`. `fontScale` in `[0.85, 1.35]`. |
| `palettes.trailDifficulty` | object | Optional 4-tier hex palette (`easy`, `moderate`, `hard`, `extreme`). |
| `palettes.slopeHazard` | object | Optional 5-tier hex palette (`low`, `moderate`, `elevated`, `high`, `extreme`). |
| `widgets` | string[] | Deduplicated subset of registered built-in widget IDs (see Section 3). |
| `defaults` | object | Optional initial state hints for viewer tools. |

### 2.2 Security & Air-Gap Rejection Rules

Validators (both TypeScript runtime and Python packager) MUST reject profiles containing:
- Any `http://`, `https://`, or protocol-relative `//` URLs anywhere in the document.
- CSS injection tokens (`@import`, `url(`, `expression(`, `javascript:`, `<script`, `</style`).
- Unknown `schema` versions or unregistered widget IDs.
- Touch targets below `44 px` or above `96 px`.

## 3. Registered Built-In Widget IDs

| Widget ID | Description |
| :--- | :--- |
| `inclinometer` | Live pitch/roll attitude gauge (`OpenMapZimNative.getAttitude()` -> `DeviceOrientationEvent` -> simulated fallback). |
| `mvum_chips` | MVUM seasonal/vehicle filter chips (`all`, `4x4`, `high_clearance`, `moto`, `open_now`). |
| `convoy_toggle` | Toggle for convoy / group position pins overlay. |
| `rf_los_shortcut` | One-tap launcher for the Line-of-Sight & Fresnel profiler drawer. |
| `oled_red_light` | One-tap toggle for true `#000000` Red-Light OLED night-vision mode. |
| `trail_card` | Thumb-first expandable trail summary card (elevation, grade, slope band, quick actions). |
| `hazard_legend` | Compact `27–45°+` slope/avalanche hazard palette legend with instant slope-mode toggle. |
| `solar_shortcut` | One-tap NOAA sun & cast-shadow toggle with azimuth/elevation readout. |
| `cache_pill` | Offline ZIM cache status pill (active pack count and storage/offline readiness). |
| `oled_battery_saver` | One-tap OLED battery-saver toggle (`#000000` surfaces, zero blur, 3D disabled). |

## 4. Native Host Bridge (`window.OpenMapZimNative`)

Compatible native wrappers (iOS/Android WebView, desktop shell) may optionally inject `window.OpenMapZimNative` implementing `OpenMapZimNativeBridge`:

```ts
export interface NativeAttitudeReading {
  pitchDeg: number;
  rollDeg: number;
  headingDeg?: number;
  source?: string;
}

export interface NativeCacheInfo {
  packCount: number;
  totalBytes?: number;
  offlineReady: boolean;
}

export interface NativeConvoyPin {
  id: string;
  label: string;
  lon: number;
  lat: number;
  updatedAtIso?: string;
}

export interface OpenMapZimNativeBridge {
  getAttitude?: () => NativeAttitudeReading | null;
  getOfflineCacheInfo?: () => NativeCacheInfo | null;
  getConvoyPins?: () => NativeConvoyPin[];
  getBatteryPct?: () => number | null;
  triggerHaptic?: (style: 'light' | 'medium' | 'heavy') => void;
  onProfileChanged?: (profileId: string, schema: string) => void;
}
```

When `window.OpenMapZimNative` is absent (e.g., inside Kiwix or a standalone desktop browser), every widget degrades cleanly with zero errors.

## 5. QR & JSON Portability

- **JSON export/import:** Lossless UTF-8 JSON matching `openmapzim.ui-profile.v1`. Invalid files fail with a readable validation summary and leave the active profile unchanged.
- **QR URI format:** `nosignalmaps://ui?v=1&d=<base64url(JSON)>` (legacy read compatibility accepted for `terrazim://ui?v=1&d=...`). Intended for sharing compact profiles device-to-device offline.

## 6. Standalone UI `.zim` Packaging (`pack-ui`)

`terrazim/zim/ui_pack.py` (`nosignalmaps-forge pack-ui` / `terrazim pack-ui`) produces a standalone `< 2.0 MB` (`< 2,097,152` bytes) archive containing:
- `index.html` and built `viewer/dist/` assets (no `.pmtiles`).
- `ui-profile.json` (validated `openmapzim.ui-profile.v1`).
- Optional `ui-theme.css` (scanned for external URLs and `@import` rules).
- `map-config.json` referencing `"uiProfile": "ui-profile.json"` (and `"uiThemeCss": "ui-theme.css"` when present).

## 7. App Store Guideline 2.5.2 Compliance

- Profiles are **strictly declarative JSON/CSS data** customizing built-in viewer widgets and theme tokens—zero downloadable code, zero `eval`, zero remote scripts.
- Web UI `.zim` archives are **user-opened local documents** in standard archive readers (e.g., Kiwix) or via local import, never distributed through an in-app executable plugin store.
