# Design System: NoSignalMaps & NoSignalMesh

## Creative North Star: "The Field Topographic Instrument Desk"

NoSignalMaps (formerly TerraZIM) and NoSignalMesh pair dark alpine ridge-slate field surfaces with warm USGS quadrangle contour-paper trays for engineering schematics and storage tables. Primary interactive controls, split-slider handles, and ATAK export calls to action glow in high-visibility trail-blaze terracotta (`#e06d3b`), balanced by alpine lichen sage (`#5ec296`) for storage savings, clear line-of-sight verdicts, and passable terrain badges.

## Colors

- **Alpine Basal Slate** (`#111513`): Base page canvas (`body`), command blocks, and comparator backdrops.
- **Timberline Surface** (`#181f1b`): Primary cards, proof deck frames, and calculator shells.
- **Ridge Instrument Surface** (`#202924`): Elevated control headers, table headers, and secondary buttons.
- **Granite Plate** (`#28342e`): Active tab states and selected scale pills.
- **Stone Chalk** (`#f2efe9`): Headlines, primary labels, and tabular totals.
- **Warm Lichen Mist** (`#c9c5bc`): Primary reading prose (`>= 9:1` contrast against `#111513` / `#181f1b`).
- **Muted Feldspar** (`#96948c`): Secondary captions and axis notes (`>= 4.5:1`).
- **Trail-Blaze Terracotta** (`#e06d3b`, hover `#f0804e`, ink `#130b07`): Primary CTAs, interactive split-slider handle/rule, and TerraZIM storage bars.
- **Alpine Sage** (`#5ec296`): Positive storage savings, clear LOS status, and 1m LiDAR verification tags.
- **Quadrangle Paper & Deep Pine Ink** (`#f4f1ea` / `#141b17` / `#1e5c45`): Light diagram trays hosting Archify `.svg` schematics so light-theme technical diagrams maintain `>= 9:1` contrast.

## Typography

Self-hosted variable WOFF2 webfonts under `site/fonts/` (zero external CDN requests):
- **Display (`h1`, `h2`, `h3`):** `Archivo`, weights `600–800`, `-0.025em` tracking.
- **Body (`p`, `li`, `td`):** `IBM Plex Sans`, weights `400–600`, `16px` base, `1.6` line-height, `65–72ch` measure.
- **Data / Telemetry / CLI (`code`, `.mono`, tabular numbers):** `JetBrains Mono`, weights `500–700`, `font-variant-numeric: tabular-nums`.

## Surface Discipline

- Clean `6px` / `10px` radii on controls and frames, `1px` crisp translucent pine borders (`rgba(201, 197, 188, 0.16)`), zero unprompted eyebrow/kicker labels above headings, zero decorative `01/02/03` badges, and zero external network calls.
- All proof screenshots in `site/assets/yosemite-*.webp` are real un-retouched Playwright captures of the offline Yosemite Valley 1m LiDAR build.

---

## NoSignalMesh Operator Console (`site/mesh/`): Daylight + Deep-Indigo Command Shell (ReUI)

Scoped strictly to `body.mesh-page` (and `html:has(body.mesh-page)`) so the `site/index.html` marketing desk remains untouched. Persisted Impeccable surface brief: `.impeccable/surfaces/site-mesh-index-html.md` (`seed:fe4c8c099c04e241`, Operate mode).

### Color Tokens (WCAG AA >= 4.5:1)

- **Command Shell (sticky top header):** `#141e2e` (`--shell-bg`), `#1c293d` (`--shell-surface`), `#f1f5fa` (`--shell-ink`, `15.29:1`), `#9fb0c8` (`--shell-muted`, `7.58:1`), `rgba(255, 255, 255, 0.12)` border.
- **Daylight Canvas & Surfaces:** Cool Alabaster `#f4f6f3` (`--bg-canvas`), Elevated Cards `#ffffff` (`--bg-surface`, `1px solid #dde2dc`, `0 1px 2px rgba(15, 23, 42, 0.04)`), Recessed Wells / Table Headers `#eef1ec` (`--bg-elevated`), Active Plate `#eaf1ff` (`--bg-plate`), Borders `#dde2dc` / `#c2cbc0`.
- **Ink:** Primary `#111827` (`17.74:1` white / `16.32:1` canvas), Body `#475569` (`7.58:1` white), Muted & Recessed-Well Muted `#526071` (`5.64:1` on `#eef1ec`, `6.38:1` on `#ffffff`).
- **Signal Accents:** Cobalt `#1d5fd6` (hover `#174db3`, tint `#eaf1ff`), Emerald fill `#0f8a5f` / ink `#0b6e4b` (tint `#e6f6ef`), Amber fill `#c27803` / ink `#8f5702` (tint `#fef6e4`), Vermilion fill `#c9362b` / ink `#a62a21` (tint `#fdecec`).
- **Skip Link & Tooltips:** `.skip-link` uses `#ffffff` ink on `#1d5fd6` / `#174db3` (`7.64:1`); `.mesh-tooltip` uses a dark `#141e2e` pill with `#f1f5fa` ink (`15.29:1`) and `var(--font-body)`.
- **Daylight SVG Telemetry:** Radial gauge track `#dde2dc` with `#111827` labels; throughput area chart gridlines `#e2e8f0`, Upload `#1d5fd6`, Download `#0f8a5f`; storage donut track `#eef1ec` with daylight slice palette.

### Typography & Surface Rules

- Same self-hosted WOFF2 fonts under `site/fonts/` (`Archivo` compact headings `1.5rem` / `1.2rem` / `1rem`, `IBM Plex Sans` `15px` UI body, `JetBrains Mono` `tabular-nums` for telemetry/hashes/rates).
- `6px` / `10px` radii, full 1px borders (zero side-stripe accent bars), flat `#eef1ec` recessed wells inside cards (avoiding nested white cards), minimum `0.72rem` (`11.52px`) badge/cursor labels.

### Basic vs. Advanced View & Signature Patterns

- **Segmented View Switch (`[data-view-mode="basic"|"advanced"]`):** Default `basic`, persisted in `localStorage['nosignalmesh.view_mode']`, overridable via `?view=basic|advanced`.
- **Basic View:**
  - `#basic-setup-card`: 1-click presets (`Quiet / Metered`, `Balanced Home`, `Dedicated Seeder`), **3-Burst Speed-Test Calibration Strip** (`POST /api/mesh/bwprobe/run` × 3, median Mbps/KiB/s, auto-applied Balanced Home defaults: 25/35% day, 75/75% overnight, LEDBAT 80 ms / ×0.50), automatic graceful **Manual ISP Speed Entry** fallback (Cable 300/20, Fiber 1000/1000, Starlink 120/15, DSL 50/10 + optional Switch to Internet Mesh & Test), and **24-Hour Time-of-Day Allowance Band** (`#basic-tod-picker` with live `NOW` cursor, Quiet/Boost/Paused spans, quick templates, IANA timezone, and bi-directional sync to Advanced forms).
  - `#leaderboard-card`: ReUI pill toggle (`#leaderboard-toggle-btn`, default OFF), explicit 2-column privacy disclosure (140 B `NSR1` frame + daily-rotating `HMAC-SHA256(daily_salt, ASN)` vs. Never Collected guarantees), and active-only Callsign / copyable Seeder LID / pending receipts / Flush / Claim Handle form.
  - `#basic-overview-card`: 4-tile summary + direct jump links to Advanced Telemetry & Files / Garmin Export.
- **Advanced View:** Full operator console preserving all 6 KPIs, 3 radial gauges, area + donut charts, quota/queue/LEDBAT panels, 5 inline workbench forms, Pack Tool, `#garmin-export-card`, Peers & Transfers tables, Swarm Telemetry, and R2 Seed-Gate.

### Responsive & Touch Contract

- Zero horizontal overflow (`scrollWidth <= innerWidth + 2`) at `390×844` (Mobile), `820×1180` (iPad Portrait), `1024×768` (iPad Landscape), and `1440×900` (Desktop).
- `>= 44×44px` interactive touch targets across `<= 1023px` (covering Mobile and iPad Portrait).
- Single-row horizontally scrollable `.console-nav` at `<= 1023px`; `.gauges-grid` switches to 2-col (last card full width) between `600px` and `959px`, 3-col at `>= 960px`; `.status-chip-node` and `.status-chip-meta` span 2 columns between `560px` and `1079px` to prevent orphan rows.
