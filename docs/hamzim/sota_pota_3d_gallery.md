# TerraZIM Live 3D Views — Popular SOTA & POTA Locations

Captured at `1440×900` (`3D Terrain: ON`, `Flyover 62°`, `Hypsometric Topo + Sun`, `1m LiDAR`) from the live TerraZIM Multi-ZIM viewer (`openmapzim_viewer`).

````carousel
![Yosemite Valley — Half Dome & El Capitan (POTA US-0068 / SOTA W6/SN-026) with 915 MHz Fresnel LOS](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/sota_pota_3d/yosemite_half_dome_los_3d.png)
### Yosemite Valley — Half Dome & El Capitan (`POTA US-0068` / `SOTA W6/SN-026`)
- **Active path:** `El Capitan → Half Dome` (`915 MHz Meshtastic`, `9.28 km`, `CLEAR LOS`, `+7.2 m` clearance, `1204–2692 m` relief, max slope `83.9°`).
- **How `rf_fresnel_3d_layer.ts` elevates this:** Replaces the flat dashed green surface line with a true 3D translucent **60%/100% 1st-Fresnel ellipsoid tube** spanning across Yosemite Valley between vertical masts, naturally clipped by any intervening granite spur inside MapLibre's depth buffer.
<!-- slide -->
![Pisgah National Forest & Looking Glass Rock, NC (POTA US-4526 / SOTA W4C/CM-054)](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/sota_pota_3d/pisgah_looking_glass_3d.png)
### Pisgah National Forest & Looking Glass Rock, NC (`POTA US-4526` / `SOTA W4C/CM-054`)
- **View:** `35.30000° N 82.78500° W · z13.5 · 1051 m` with hiking trails, fire roads, and NHD streams draped over `1m LiDAR` relief.
- **How `HAM-UI` elevates this:** Wraps the granite dome summit with a glowing **3D SOTA 25 m Activation Zone collar** and cross-links the `US-4526` POTA pin against open `USFS / PAD-US` park polygons so operators stay legally inside boundaries.
<!-- slide -->
![Zion Canyon & Angels Landing, UT (POTA US-0069 / SOTA W7U/WS)](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/sota_pota_3d/zion_angels_landing_3d.png)
### Zion Canyon & Angels Landing, UT (`POTA US-0069` / `SOTA W7U/WS`)
- **View:** `37.26500° N 112.94800° W · z13.8 · 1315 m` looking straight into the slot walls and narrow fin along the Virgin River.
- **How `HAM-UI` elevates this:** Shows exactly why bare-earth optical viewsheds mislead in steep Navajo sandstone canyons—**3D Foxhunt bearing curtains** and **Dual-Site Relay A∩B** ridge highlighting immediately expose canyon multipath and viable rim relay sites.
<!-- slide -->
![Bryce Canyon Amphitheater, UT (POTA US-0011)](<brain>/2f0b490e-131c-4fb8-a5e3-3cfa9b35f70b/sota_pota_3d/bryce_canyon_amphitheater_3d.png)
### Bryce Canyon Amphitheater, UT (`POTA US-0011`)
- **View:** `37.62400° N 112.16400° W · z14.0 · 2329 m` across the terraced hoodoo amphitheater and rim trails.
- **How `HAM-UI` elevates this:** Ideal terrain for testing the **360° Polar Horizon Mask** (exported to `HFTA .PRO`, `Gpredict`, `SatPC32`, or `SkyRoof`) and **optional 3D Sky-Dome wireframe** from rim vs. below-rim operating spots.
````

> **Capture note:** Only transient `AbortError` messages appeared in the browser console when fast camera flyovers superseded in-flight `.webp` tile requests; all four settled frames rendered cleanly with zero missing tiles.
