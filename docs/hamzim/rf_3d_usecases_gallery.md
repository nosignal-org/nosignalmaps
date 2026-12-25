# TerraZIM Live 3D RF Use Cases — Meshtastic, 2 m VHF & Night Mode

Captured live at `1440×900` (`3D Terrain: ON`, `Flyover 62°`, `1m LiDAR`, `60% 1st Fresnel`) using TerraZIM's built-in **360° Viewshed / RF** and **LOS / Fresnel** Web Worker engines.

````carousel
![Zion Canyon 915 MHz Meshtastic 360° Fresnel Viewshed](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/rf_3d_usecases/zion_meshtastic_915_viewshed_3d.png)
### Zion Canyon — `915 MHz` Meshtastic Rim Node
- **Measured readout:** `Obs 2002 m + 6 m AGL` · **`4.7%` visible** within `7.0 km` · computed in **`1,046 ms`** (`z13.8`, `37.26044° N 112.94263° W`).
- **RF takeaway:** Steep Navajo sandstone canyon walls cast massive crimson RF shadows (`95.3%` blocked) even from a `2,002 m` rim—immediately showing why canyon trails need a second **rim-to-rim relay node**.
<!-- slide -->
![Pisgah Looking Glass Rock 915 MHz Meshtastic 360° Fresnel Viewshed](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/rf_3d_usecases/pisgah_meshtastic_915_viewshed_3d.png)
### Pisgah / Looking Glass Rock, NC — `915 MHz` Summit Repeater
- **Measured readout:** `Obs 1146 m + 8 m AGL` · **`12.1%` visible** within `9.0 km` · computed in **`1,439 ms`** (`z14.0`, `35.30304° N 82.79434° W`).
- **RF takeaway:** Even from a prominent Appalachian ridge dome, dense folds block nearly 88% of valley bottoms at `915 MHz`—making it an ideal candidate for **Dual-Site Relay A∩B** and optional `NLCD` foliage clutter attenuation.
<!-- slide -->
![Bryce Canyon Amphitheater 146 MHz 2m VHF 360° Fresnel Viewshed](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/rf_3d_usecases/bryce_vhf_146_viewshed_3d.png)
### Bryce Canyon Amphitheater — `146 MHz` (2 m VHF) Rim Repeater
- **Measured readout:** `Obs 2507 m + 8 m AGL` · **`4.2%` visible** within `7.0 km` · computed in **`1,157 ms`** (`z14.2`, `37.61469° N 112.16994° W`).
- **RF takeaway:** Green coverage sweeps across facing hoodoo walls and the distant eastern rim while deeply recessed gullies sit in crimson shadow—ready for 1-click `.kmz` / `.geojson` export into ATAK/iTAK.
<!-- slide -->
![Yosemite Valley Red-Light Night Mode 915 MHz Meshtastic LOS](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/rf_3d_usecases/yosemite_redlight_meshtastic_los_3d.png)
### Yosemite Valley — Red-Light Night Mode + `915 MHz` LOS
- **Measured readout:** `El Capitan (2307 m) → Half Dome (2692 m)` · **`CLEAR LOS`** (`+7.2 m` clearance over `9.28 km`, relief `1204–2692 m`, max slope `83.9°`).
- **Field takeaway:** Demonstrates the 3D night-vision relief shading alongside the live Fresnel profiler during overnight EmComm/backcountry ops.
````

> [!WARNING]
> **Two Real Bugs Caught During Live Capture**
> 1. **`openmapzim_viewer` Catalog-Mode Viewshed Bug:** In `openmapzim_viewer/` (`"composerMode": "catalog"`, `"sources": {}`), **360° Viewshed / RF** reads `Obs 0 m` (`100.0%` visible degenerate circle) even though **LOS / Fresnel** and the status bar read real elevations. Single-pack endpoints (`terrazim_us-ut-zion/`, `terrazim_us-nc-pisgah/`, `terrazim_us-ut-bryce/`) worked properly.
> 2. **Red-Light Theme CSS Bleed:** In the Yosemite Red-Light screenshot, muted sidebar/status labels inherited a subtle slate-blue highlight background behind crimson text (`rgba` backdrop/selection styling) — worth tightening to pure `#000000` in **HAM-UI**'s OLED theme tokens.
