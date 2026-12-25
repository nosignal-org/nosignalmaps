# NoSignalMaps 1m UHD Bare-Earth LiDAR Add-On Packs: User, Catalog & App Layering Guide

> **Brand & Terminology Alignment:** Canonical product, filename, and URI names (`NoSignalMaps`, `NoSignalMesh`, `nosignal_terrain_uhd_<id>.zim`, `nosignal_viewer_core`, `nosignalmesh-node`) follow [`BRAND_ARCHITECTURE.md`](BRAND_ARCHITECTURE.md). Legacy runtime aliases (`terrazim`, `openmapzim`, `terrazim-dem://`, `terrazim-relief://`) are noted where referenced directly in source code.

This guide serves three audiences:

1. **Users & Field Operators** — what **1m UHD bare-earth LiDAR** actually is, why it transforms wooded and technical terrain navigation, and how to pick packs for a trip without filling a phone.
2. **Catalog & Store Copywriters** — ready-to-publish taglines, 2-sentence descriptions, landmark highlights, parent state pack pairings, zoom tiers, and estimated `m6` lossless WebP download sizes for all **27 staged UHD packs** (plus the deferred Alaska raw point-cloud roadmap note).
3. **App & Viewer Engineers** — exact z-order layer stacks, multi-ZIM fallback resolution, mode-specific tuning presets, and UX recommendations across **NoSignalMaps 3D Terrain Viewer**, **Topo 2D Field Sheet**, and **NoSignalMesh Console / Pack Manager**.

---

## 1. What This Data Is (User & Catalog Overview)

### 1.1 Plain-English Explanation: USGS 3DEP 1m Bare-Earth Airborne LiDAR

Every **NoSignalMaps 1m UHD Terrain Add-On** (`nosignal_terrain_uhd_<id>.zim`) is built strictly from **USGS 3D Elevation Program (3DEP) 1-meter bare-earth airborne LiDAR** digital elevation models (DEMs).

Unlike satellite radar or optical photogrammetry (which measure the *tops* of trees and struggle on steep shaded slopes), airborne LiDAR is flown from low-altitude aircraft firing hundreds of thousands of laser pulses per second straight down through the landscape. Each pulse can produce multiple reflections ("returns"):

- **First returns** bounce off tree crowns, leaves, brush, powerlines, and roofs.
- **Intermediate returns** hit lower branches and understory shrubs.
- **Last returns** slip through tiny gaps in the canopy and strike the actual soil, rock, and trailbed underneath.

USGS processing filters out the canopy, buildings, and noise returns to produce a **bare-earth hydro-flattened DEM** at **1-meter native grid spacing**. Inside NoSignalMaps packs, those elevations are encoded into lossless `Terrain-RGB` WebP tiles (`0.1 m` vertical precision, `method=6`, `quality=100`, `max_abs_error == 0.0 m`)—never upsampled from coarser 10 m USGS NED or 30 m Copernicus GLO-30 datasets.

### 1.2 Why It "Sees Through Forest Canopy"

On satellite imagery or standard hiking maps, dense old-growth spruce, Appalachian hardwoods, Ozark hollows, and rainforest gullies appear as featureless green carpet. A 1m bare-earth LiDAR add-on digitally **strips away the forest** so the ground itself becomes legible:

- **Hidden trails, old logging roads & switchbacks** cut into hillsides show up as crisp 1–3 m shelves beneath intact canopy.
- **Micro-terrain hazards**—karst sinkholes, sandstone undercut cliffs, eroded gullies, talus lobes, and rockslide chutes—stand out clearly before you commit to a line.
- **Historic & backcountry features** such as stone foundations, charcoal hearths, dry ditches, jeep ruts, and spring seeps appear in high-contrast bare-earth hillshade (`lidar_mono`).
- **True ridgelines & drainages** sharpen dramatically for avalanche route-finding, off-trail bushwhacking, and VHF/UHF/915 MHz RF line-of-sight checks.

### 1.3 What `z16` and `z17` Unlock Over Base `z15`

In Web Mercator (`metersPerPx = 156543.03392 * cos(lat) / 2^z`, matching `viewer/src/protocol/terrain_relief_proto.ts`), each zoom level **doubles linear detail** and **quadruples tile count (4×)**. Across the latitude span of the 27 staged packs (`20.6° N` Hawaii to `47.6° N` Washington Cascades):

| Zoom Tier | Ground Sample Distance (`m/px`) | Typical Mid-Lat (`38°–40° N`) | Relative Detail vs. `z15` | What Becomes Legible |
| :--- | :--- | :--- | :--- | :--- |
| **Base `z15`** *(state packs)* | **~3.2–4.5 m/px** | ~3.7 m/px | 1× (baseline) | Major ridges, canyons, drainages, broad switchback zones, primary cliff bands. |
| **UHD `z16`** *(add-on)* | **~1.6–2.2 m/px** | ~1.8 m/px | **2× sharper** (4× pixels) | Secondary gullies, single-track benches, forest roads, karst sinks, alpine bowls, boulder fields, minor saddles. |
| **UHD `z17`** *(add-on)* | **~0.8–1.1 m/px** | ~0.9 m/px | **4× sharper** (16× pixels) | Near-native 1 m micro-relief: individual switchback treads, sandstone ledges/arches, 4×4 shelf-road rims, steep chute spines, rockfall tracks, small foundations, sharp cliff lips. |

*Reference check across latitudes:* At `20.6° N` (HI), `z15 = 4.47`, `z16 = 2.24`, `z17 = 1.12 m/px`; at `35.6° N` (Smokies/Ozarks/AZ), `z15 = 3.88`, `z16 = 1.94`, `z17 = 0.97 m/px`; at `44.5° N` (OR/NH/ID), `z15 = 3.41`, `z16 = 1.70`, `z17 = 0.85 m/px`; at `47.6° N` (WA Cascades), `z15 = 3.22`, `z16 = 1.61`, `z17 = 0.81 m/px`.

> **Note on `z17` value:** Choose `z16+z17` where terrain is ultra-technical, heavily forested, or cliff-bound (Yosemite, Zion/Bryce, Moab, San Juans, Smokies, New River Gorge, Big Sur, White Mountains, Hawaii). For sprawling regional ranges with vast mid-slope terrain (Ozarks, PNW Cascades, Escalante/Swell, Shenandoah, Sawtooths, Glacier), `z16` delivers the overwhelming majority of practical under-canopy benefit at **~25% of the storage**.

### 1.4 Why Ship as Optional Modular Add-Ons?

Bundling `z16` and `z17` inside default state packs would multiply statewide download sizes dramatically—many users touring a single national park or mountain range never need sub-2 m terrain across an entire state. Shipping UHD packs as **optional modular overlays** keeps the ecosystem fast and phone-friendly:

- **Base state packs stay lean** — regional `nosignal_terrain_<state>.zim` packs remain compact at `z8–z15` while covering 100% of a state.
- **Pay storage only where you play** — grab `ca_yosemite` (**1.07 GB** `m6`) or `me_katahdin_acadia` (**0.60 GB** `m6`) for a weekend trip without carrying **80+ GB** of nationwide `z17` tiles.
- **Slope & footprint pruning built in** — flat plains and open water are omitted via footprint clipping and `selective_lidar_slope_deg=8.0` (configured on US regions in `terrazim/regions.py`), so download bytes go exclusively into slopes, cliffs, gorges, and ridges with real vertical structure.
- **Lossless `m6` compression advantage** — WebP `method=6, quality=100` shrinks archives by **~12%** vs. `method=1` with **zero elevation loss** (`max_abs_error == 0.0 m`). For example, the Recommended Hybrid 27-pack catalog drops from `48.22 GB` (`m1`) to **`42.44 GB` (`m6`)**.
- **Independent refresh & P2P sharing** — new USGS 3DEP flights can update a single hotspot pack over NoSignalMesh (`nosignalmesh-node`) without forcing users to re-download multi-gigabyte parent state packs.

---

## 2. Corpus Totals & Catalog Copy (All 27 Staged Packs + Alaska Roadmap)

All slugs, coverage percentages, tile counts, and download sizes below match the verified 28-site coverage audit (`uhd_lidar_coverage_audit.json`). Every staged pack uses the canonical filename **`nosignal_terrain_uhd_<id>.zim`**.

### 2.1 Corpus Totals Summary

| Group | Staged Packs | Covered 1m Area (`km²`) | Effective Sloped Area (`km²`) | Source GeoTIFFs | `z16` Tiles | `z17` Tiles | All `z16` (`m6` GB) | Rec. Hybrid (`m6` GB) | All `z16+z17` (`m6` GB) | Rec. Hybrid (`m1` GB ref) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Original 10 Targets** | 10 | 196,706.7 | 139,925.5 | 4,555 | 645,925 | 2,583,707 | 9.87 | **17.47** | 38.66 | 19.85 |
| **Additional 17 Staged** | 17 | 197,704.3 | 149,388.2 | 4,349 | 702,064 | 2,808,255 | 10.70 | **24.97** | 41.92 | 28.37 |
| **Combined 27 Staged** | **27** | **394,411.0** | **289,313.7** | **8,904** | **1,347,989** | **5,391,962** | **20.57** | **42.44** | **80.57** | **48.22** |
| *Deferred Roadmap (`ak_chugach_juneau`)* | *0 staged* | *0.0* | *0.0* | *0 DEM / 8,330 LPC* | *0* | *0* | *0.00* | *0.00* | *0.00* | *0.00* |

*Notes:*
- Exact unrounded `m6` sums across the 27 staged packs: Original 10 = `9.867` / `17.472` / `38.655` GB; Additional 17 = `10.699` / `24.966` / `41.915` GB; Combined 27 = `20.566` / `42.438` / `80.570` GB. Rounding to 2 decimals matches the audit JSON (`20.57` / `42.44` / `80.57` GB, with `z1617_gb_m6` rounding `41.915` to `41.91` in the audit JSON `additional_18` block).
- Recommended Hybrid tier splits the 27 staged packs into **15 `z16+z17` flagship packs (`29.37 GB` `m6`)** and **12 `z16`-only regional packs (`13.07 GB` `m6`)**.
- Parent base state pack names below reference real `RegionSpec` slugs from [`terrazim/regions.py`](../terrazim/regions.py) (e.g., `us-ca` -> `nosignal_terrain_us_ca.zim`, legacy `terrazim_us_ca.zim`).

### 2.2 Master Quick-Reference Table (All 27 Staged + 1 Deferred)

| Pack Filename | Group | Rec. Tier | 1m Cov. | Cov. `km²` | Parent Base Pack(s) (`terrazim/regions.py`) | `z16` `m6` GB | Rec. `m6` GB | `z16+z17` `m6` GB |
| :--- | :--- | :--- | ---: | ---: | :--- | ---: | ---: | ---: |
| `nosignal_terrain_uhd_hi_all.zim` | Original 10 | `z16+z17` | 84.7%* | 14,091.4 | `us-hi` | 0.53 | **2.06** | 2.06 |
| `nosignal_terrain_uhd_smokies_pisgah.zim` | Original 10 | `z16+z17` | 99.9% | 21,088.8 | `us-nc`, `us-tn` (`us-nc-pisgah`) | 1.01 | **3.97** | 3.97 |
| `nosignal_terrain_uhd_ozarks_ouachitas.zim` | Original 10 | `z16` | 99.8% | 67,512.8 | `us-ar`, `us-mo` (opt. `us-ok`) | 2.59 | **2.59** | 10.15 |
| `nosignal_terrain_uhd_pnw_cascades_olympics.zim` | Original 10 | `z16` | 69.0% | 48,835.1 | `us-wa` (`us-wa-olympic`) | 3.23 | **3.23** | 12.66 |
| `nosignal_terrain_uhd_rockies_front_range.zim` | Original 10 | `z16` | 100.0% | 7,463.8 | `us-co` (`us-co-front-range`) | 0.42 | **0.42** | 1.64 |
| `nosignal_terrain_uhd_rockies_tetons_yellowstone.zim` | Original 10 | `z16` | 100.0% | 12,749.6 | `us-wy` (`us-wy-tetons`), opt. `us-id`/`us-mt` | 0.77 | **0.77** | 3.00 |
| `nosignal_terrain_uhd_rockies_wasatch.zim` | Original 10 | `z16` | 97.0% | 4,737.5 | `us-ut` (`us-ut-wasatch`) | 0.25 | **0.25** | 0.99 |
| `nosignal_terrain_uhd_ca_yosemite.zim` | Original 10 | `z16+z17` | 100.0% | 4,650.5 | `us-ca` (`us-ca-yosemite`) | 0.27 | **1.07** | 1.07 |
| `nosignal_terrain_uhd_ut_zion_bryce.zim` | Original 10 | `z16+z17` | 100.0% | 7,340.5 | `us-ut` (`us-ut-zion`, `us-ut-bryce`) | 0.39 | **1.53** | 1.53 |
| `nosignal_terrain_uhd_ut_moab_canyonlands.zim` | Original 10 | `z16+z17` | 100.0% | 8,236.7 | `us-ut` (`us-ut-moab`) | 0.40 | **1.58** | 1.58 |
| `nosignal_terrain_uhd_nh_white_mtns.zim` | East & Midwest | `z16+z17` | 100.0% | 5,594.6 | `us-nh-vt-me` | 0.34 | **1.32** | 1.32 |
| `nosignal_terrain_uhd_me_katahdin_acadia.zim` | East & Midwest | `z16+z17` | 94.3% | 2,827.9 | `us-nh-vt-me` | 0.15 | **0.60** | 0.60 |
| `nosignal_terrain_uhd_wv_nrg_monongahela.zim` | East & Midwest | `z16+z17` | 100.0% | 28,097.0 | `us-wv` (opt. `us-va`) | 1.52 | **5.97** | 5.97 |
| `nosignal_terrain_uhd_ny_adk_catskills.zim` | East & Midwest | `z16` | 100.0% | 6,459.7 | `us-ny` | 0.37 | **0.37** | 1.43 |
| `nosignal_terrain_uhd_ky_tn_rrg_bsf.zim` | East & Midwest | `z16+z17` | 99.7% | 3,332.3 | `us-ky`, `us-tn` | 0.17 | **0.65** | 0.65 |
| `nosignal_terrain_uhd_va_shenandoah.zim` | East & Midwest | `z16` | 100.0% | 21,837.9 | `us-va` (opt. `us-wv`) | 1.06 | **1.06** | 4.16 |
| `nosignal_terrain_uhd_midwest_driftless_up.zim` | East & Midwest | `z16` | 97.7% | 15,968.1 | `us-wi`, `us-ia`, `us-mn`, `us-mi` | 0.77 | **0.77** | 3.01 |
| `nosignal_terrain_uhd_az_grand_canyon_sedona.zim` | Canyons & Overland | `z16+z17` | 95.7% | 5,892.3 | `us-az` | 0.30 | **1.18** | 1.18 |
| `nosignal_terrain_uhd_ut_escalante_swell.zim` | Canyons & Overland | `z16` | 100.0% | 27,222.7 | `us-ut` | 1.32 | **1.32** | 5.18 |
| `nosignal_terrain_uhd_co_san_juans.zim` | Canyons & Overland | `z16+z17` | 100.0% | 6,347.5 | `us-co` | 0.38 | **1.50** | 1.50 |
| `nosignal_terrain_uhd_tx_big_bend_guadalupe.zim` | Canyons & Overland | `z16+z17` | 94.5% | 7,295.4 | `us-tx-west` (opt. `us-nm`) | 0.30 | **1.18** | 1.18 |
| `nosignal_terrain_uhd_sd_black_hills_badlands.zim` | Canyons & Overland | `z16+z17` | 99.9% | 21,041.2 | `us-sd` (opt. `us-wy`) | 1.05 | **4.12** | 4.12 |
| `nosignal_terrain_uhd_ca_sierra_core.zim` | West Alpine & Coastal | `z16` | 100.0% | 12,367.2 | `us-ca` (opt. `us-nv`) | 0.71 | **0.71** | 2.76 |
| `nosignal_terrain_uhd_or_gorge_hood_crater.zim` | West Alpine & Coastal | `z16+z17` | 55.9% | 7,569.4 | `us-or` (opt. `us-wa`) | 0.46 | **1.81** | 1.81 |
| `nosignal_terrain_uhd_ca_big_sur_lost_coast.zim` | West Alpine & Coastal | `z16+z17` | 58.8% | 3,609.1 | `us-ca` | 0.21 | **0.84** | 0.84 |
| `nosignal_terrain_uhd_id_sawtooth_hells.zim` | West Alpine & Coastal | `z16` | 100.0% | 9,880.5 | `us-id`, `us-or` | 0.68 | **0.68** | 2.67 |
| `nosignal_terrain_uhd_mt_glacier_beartooth.zim` | West Alpine & Coastal | `z16` | 92.6% | 12,361.5 | `us-mt`, `us-wy` | 0.90 | **0.90** | 3.54 |
| `ak_chugach_juneau` *(deferred roadmap)* | West Alpine & Coastal | *Deferred* | 0.0% | 0.0 | `us-ak-southcentral`, `us-ak-southeast` | — | — | — |

*\*`hi_all` coverage percentage is measured against the 16,635.0 km² Hawaiian main-island land area rather than the ~221,096.1 km² ocean bounding box.*

---

### 2.3 Original 10 Target Packs (Ready-to-Use Catalog Cards)

#### `nosignal_terrain_uhd_hi_all.zim` — Hawaii (All Main Islands)
- **Tagline:** Sub-meter volcanic ridges, sea cliffs, and jungle valleys across Hawaii's main islands.
- **Description:** Covers Oahu, Kauai, Maui, Big Island, Molokai, and Lanai with 1m USGS 3DEP bare-earth LiDAR that strips away dense tropical forest and cloud cover. Essential for navigating steep fluted ridgelines, lava tubes/flows, and coastal pali trails where GPS signals bounce and cell coverage vanishes.
- **Landmarks / Trails / Use Cases:** Kalalau Trail & Waimea Canyon (Kauai), Ko'olau Range (Oahu), Haleakala & Hana coast (Maui), Mauna Kea/Loa lava shields & Pololu Valley (Big Island); ridge hiking, SAR, off-grid RF/VHF link planning.
- **Parent Base Pack(s):** `us-hi`
- **Zoom Tier & Coverage:** `z16+z17` · **84.7%** land coverage (`14,091.4 / 16,635.0 km²`; 3 projects, 360 TIFFs) — *per-island audit:* Oahu **83.3%** (`1,286.7 km²`), Kauai **92.3%** (`1,321.4 km²`), Maui **75.6%** (`1,423.1 km²`), Big Island **100.0%** (`10,433.0 km²`), Molokai + Lanai **100.0%** (`1,039.0 km²` clamped to `1,035.0 km²` land).
- **Estimated Download Size (`m6`):** **2.06 GB** (`z16+z17` rec.; `0.53 GB` `z16`-only)

#### `nosignal_terrain_uhd_smokies_pisgah.zim` — Smokies + Pisgah / Blue Ridge (NC/TN)
- **Tagline:** Strip away Appalachian hardwood canopy across Great Smoky Mountains and Pisgah National Forest.
- **Description:** Delivers full `z17` bare-earth detail across the Blue Ridge escarpment, GSMNP, and Pisgah's tangled creek drainages where heavy tree cover hides trails and cliff bands. Switch to `lidar_mono` to reveal old logging grades, rock outcrops, and steep waterfall gorges under dense rhododendron.
- **Landmarks / Trails / Use Cases:** Appalachian Trail, Art Loeb Trail, Linville Gorge, Clingmans Dome/Kuwohi, Shining Rock, Dupont/Pisgah singletrack; mountain biking, backpacking, bushwhacking, SOTA/EmComm ridge relays.
- **Parent Base Pack(s):** `us-nc`, `us-tn` (modular overlap: `us-nc-pisgah`)
- **Zoom Tier & Coverage:** `z16+z17` · **99.9%** (`21,088.8 / 21,106.8 km²`; 6 projects, 440 TIFFs)
- **Estimated Download Size (`m6`):** **3.97 GB** (`z16+z17` rec.; `1.01 GB` `z16`-only)

#### `nosignal_terrain_uhd_ozarks_ouachitas.zim` — Ozarks / Buffalo River / Ouachitas (AR/MO)
- **Tagline:** High-contrast karst bluffs, hollows, and hidden forest tracks across the Ozarks.
- **Description:** Replaces soft base terrain across northern Arkansas and southern Missouri with crisp `z16` bare-earth LiDAR that exposes dolomite bluffs, sinkholes, and entrenched creek bends beneath oak-hickory canopy. Ideal for sprawling multi-day overland and paddling routes across zero-service hollows without paying for `z17` storage.
- **Landmarks / Trails / Use Cases:** Buffalo National River, Ozark Highlands Trail, Ouachita Trail, Mark Twain NF, Eagle Rock Loop; overlanding, bikepacking, cave/karst exploration, gravel touring.
- **Parent Base Pack(s):** `us-ar`, `us-mo` (optional edge overlap: `us-ok`)
- **Zoom Tier & Coverage:** `z16` · **99.8%** (`67,512.8 / 67,641.1 km²`; 29 projects, 1,395 TIFFs)
- **Estimated Download Size (`m6`):** **2.59 GB** (`z16` rec.; `10.15 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_pnw_cascades_olympics.zim` — PNW Cascades + Olympic Peninsula (WA)
- **Tagline:** Peer beneath old-growth temperate rainforest across Washington's Cascades and Olympic peaks.
- **Description:** Dual-box coverage targets the Olympic Peninsula and the North/Central Cascades while skipping Puget Sound water to maximize terrain detail per megabyte. At `z16`, glacier moraines, river terraces, avalanche paths, and buried logging spurs emerge clearly through towering Douglas-fir canopy.
- **Landmarks / Trails / Use Cases:** Enchantments, Hoh Rain Forest, Mt. Baker, Glacier Peak, Mt. Adams, Alpine Lakes Wilderness, PCT WA sections; mountaineering, ski touring, overland FS roads, SAR.
- **Parent Base Pack(s):** `us-wa` (modular overlap: `us-wa-olympic`)
- **Zoom Tier & Coverage:** `z16` · **69.0%** (`48,835.1 / 70,731.1 km²`; 15 projects, 1,155 TIFFs — coastal/Canadian/high-elevation gaps strictly un-upsampled)
- **Estimated Download Size (`m6`):** **3.23 GB** (`z16` rec.; `12.66 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_rockies_front_range.zim` — Colorado Front Range (CO)
- **Tagline:** Crisp alpine cirques, gullies, and timberline trails along Colorado's Front Range.
- **Description:** Compact `z16` 1m bare-earth add-on spanning Rocky Mountain National Park south through the Indian Peaks, Boulder foothills, and Mount Blue Sky corridors. Sharpens steep east-slope couloirs, burn-scar debris channels, and technical 4×4 access tracks above and below treeline.
- **Landmarks / Trails / Use Cases:** Longs Peak, RMNP, Indian Peaks, Nederland/Rollins Pass, Flatirons, Cameron Peak burn scar; backcountry skiing, scrambling, SOTA activations, 4×4 trail scouting.
- **Parent Base Pack(s):** `us-co` (modular overlap: `us-co-front-range`)
- **Zoom Tier & Coverage:** `z16` · **100.0%** (`7,463.8 / 7,464.0 km²`; 9 projects, 264 TIFFs)
- **Estimated Download Size (`m6`):** **0.42 GB** (`z16` rec.; `1.64 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_rockies_tetons_yellowstone.zim` — Grand Tetons & S. Yellowstone (WY)
- **Tagline:** Razor-sharp glacial canyons, avalanche chutes, and geothermal basins in northwest Wyoming.
- **Description:** Delivers 100% staged `z16` LiDAR coverage from Jackson Hole and the Teton crest north into southern Yellowstone National Park. Cuts through lodgepole pine stands to delineate steep couloir ramps, lateral moraines, and backcountry river benches with clarity.
- **Landmarks / Trails / Use Cases:** Teton Crest Trail, Cascade & Garnet Canyons, Togwotee Pass, Yellowstone Caldera rim, Jackson Hole backcountry; ski mountaineering, alpine climbing, wildlife/dispersed camping.
- **Parent Base Pack(s):** `us-wy` (modular overlap: `us-wy-tetons`; optional edge overlap: `us-id`, `us-mt`)
- **Zoom Tier & Coverage:** `z16` · **100.0%** (`12,749.6 / 12,743.5 km²`; 8 projects, 268 TIFFs — minor tile-union edge excess clamped to bbox)
- **Estimated Download Size (`m6`):** **0.77 GB** (`z16` rec.; `3.00 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_rockies_wasatch.zim` — Wasatch Range (UT)
- **Tagline:** Lightweight high-precision avalanche and ridge terrain for Utah's Wasatch Front.
- **Description:** Packs 97% 1m LiDAR coverage over the rugged canyons above Salt Lake City, Park City, and Provo into just a quarter of a gigabyte. Sharpens gullies, corniced ridgelines, fault scarps, and steep sub-alpine glades for high-consequence winter and shoulder-season travel.
- **Landmarks / Trails / Use Cases:** Little & Big Cottonwood Canyons, Mt. Timpanogos, Lone Peak, Wasatch Fault scarp, Millcreek; avalanche slope assessment, ski touring, trail running, local RF line-of-sight.
- **Parent Base Pack(s):** `us-ut` (modular overlap: `us-ut-wasatch`)
- **Zoom Tier & Coverage:** `z16` · **97.0%** (`4,737.5 / 4,883.9 km²`; 8 projects, 179 TIFFs)
- **Estimated Download Size (`m6`):** **0.25 GB** (`z16` rec.; `0.99 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_ca_yosemite.zim` — Yosemite NP / Valley (CA)
- **Tagline:** Sub-meter granite domes, talus slopes, and steep valley walls across Yosemite.
- **Description:** Our flagship `z16+z17` alpine showcase brings 100% 1m LiDAR precision to Yosemite Valley, Tuolumne Meadows, and the surrounding High Sierra granite. Pair with `slope_grade` and 3D terrain mesh to inspect rockfall aprons, sheer cliff transitions, and narrow trail ledges in stunning relief.
- **Landmarks / Trails / Use Cases:** El Capitan, Half Dome, Mist Trail, Glacier Point, Clouds Rest, Cathedral Range, Hetch Hetchy; climbing approaches, canyoneering, backcountry permit scouting, LOS checks.
- **Parent Base Pack(s):** `us-ca` (modular overlap: `us-ca-yosemite`)
- **Zoom Tier & Coverage:** `z16+z17` · **100.0%** (`4,650.5 / 4,650.5 km²`; 3 projects, 118 TIFFs)
- **Estimated Download Size (`m6`):** **1.07 GB** (`z16+z17` rec.; `0.27 GB` `z16`-only)

#### `nosignal_terrain_uhd_ut_zion_bryce.zim` — Zion & Bryce Canyon (UT)
- **Tagline:** Fine-grained Navajo sandstone cliffs, slot canyons, and hoodoos in southern Utah.
- **Description:** Captures Zion's vertical monoliths, Bryce's eroded amphitheaters, and the connecting backcountry mesas at full `z16+z17` resolution. Where base `z15` blurs narrow canyon rims and slickrock ramps together, 1m UHD resolves ledges, wash exits, and steep drop-offs cleanly.
- **Landmarks / Trails / Use Cases:** Angels Landing, The Narrows, Kolob Canyons, Observation Point, Bryce Amphitheater, Paunsaugunt Plateau; canyoneering, off-trail slickrock navigation, remote overland camping.
- **Parent Base Pack(s):** `us-ut` (modular overlap: `us-ut-zion`, `us-ut-bryce`)
- **Zoom Tier & Coverage:** `z16+z17` · **100.0%** (`7,340.5 / 7,343.2 km²`; 7 projects, 200 TIFFs)
- **Estimated Download Size (`m6`):** **1.53 GB** (`z16+z17` rec.; `0.39 GB` `z16`-only)

#### `nosignal_terrain_uhd_ut_moab_canyonlands.zim` — Moab & Canyonlands (UT)
- **Tagline:** Every slickrock ledge, pour-off, and 4×4 rim shelf around Moab and Canyonlands.
- **Description:** Unlocks `z16+z17` 1m bare-earth relief across Moab's world-famous slickrock domes, Arches' fins, and the layered mesas of Island in the Sky and The Needles. Gives overlanders and mountain bikers exact visibility into drop-offs, wash benches, and technical canyon rims before driving in.
- **Landmarks / Trails / Use Cases:** White Rim Road, Shafer Trail, Fins & Things, Hell's Revenge, Arches NP, Needles District, La Sal foothills; 4×4 overlanding, moto/MTB, canyoneering, basecamp LOS.
- **Parent Base Pack(s):** `us-ut` (modular overlap: `us-ut-moab`)
- **Zoom Tier & Coverage:** `z16+z17` · **100.0%** (`8,236.7 / 8,233.6 km²`; 6 projects, 176 TIFFs)
- **Estimated Download Size (`m6`):** **1.58 GB** (`z16+z17` rec.; `0.40 GB` `z16`-only)

---

### 2.4 East & Midwest Canopy Packs (7 Additional Staged Packs)

#### `nosignal_terrain_uhd_nh_white_mtns.zim` — White Mtns / Presidentials (NH)
- **Tagline:** Exposed alpine ridges and spruce-cloaked ravines across New Hampshire's Presidential Range.
- **Description:** Brings 100% `z16+z17` bare-earth LiDAR to the steepest relief in New England, revealing glacial ravines, talus bands, and dense sub-alpine trails beneath krummholz and spruce. Invaluable for winter avalanche terrain selection around Tuckerman Ravine and low-visibility ridge navigation above treeline.
- **Landmarks / Trails / Use Cases:** Mt. Washington, Tuckerman & Huntington Ravines, Franconia Ridge, Pemi Loop, Crawford Notch; winter mountaineering, backcountry skiing, hiking, summit radio activations.
- **Parent Base Pack(s):** `us-nh-vt-me`
- **Zoom Tier & Coverage:** `z16+z17` · **100.0%** (`5,594.6 / 5,595.7 km²`; 9 projects, 227 TIFFs)
- **Estimated Download Size (`m6`):** **1.32 GB** (`z16+z17` rec.; `0.34 GB` `z16`-only)

#### `nosignal_terrain_uhd_me_katahdin_acadia.zim` — Katahdin / Baxter & Acadia (ME)
- **Tagline:** Ultra-compact 1m granite ridges of Katahdin paired with Acadia's coastal peaks.
- **Description:** Dual-box `z16+z17` coverage bundles Maine's rugged alpine centerpiece in Baxter State Park with Mount Desert Island's glacier-carved cliffs in just 0.60 GB. Ocean areas outside the coastal LiDAR footprint are omitted cleanly, leaving crisp bare-earth detail along narrow knife-edge ridges and granite coves.
- **Landmarks / Trails / Use Cases:** Knife Edge, Hunt/Abol Trails, Chimney Pond, Precipice & Beehive Trails, Cadillac Mountain; hiking, scrambling, coastal exploration, weekend packs.
- **Parent Base Pack(s):** `us-nh-vt-me`
- **Zoom Tier & Coverage:** `z16+z17` · **94.3%** (`2,827.9 / 3,000.4 km²`; 2 projects, 44 TIFFs — ocean omitted)
- **Estimated Download Size (`m6`):** **0.60 GB** (`z16+z17` rec.; `0.15 GB` `z16`-only)

#### `nosignal_terrain_uhd_wv_nrg_monongahela.zim` — New River Gorge / Seneca / Dolly Sods (WV)
- **Tagline:** Deep sandstone gorges, cliffs, and hidden hollows under West Virginia's forest canopy.
- **Description:** Full `z16+z17` bare-earth detail blankets 28,097 km² of West Virginia's richest climbing, whitewater, and backcountry plateau country. Reveals overhanging cliff bands, abandoned coal-camp rail grades, rock-climbing approaches, and high-altitude bog drainages buried beneath dense Appalachian forest.
- **Landmarks / Trails / Use Cases:** New River Gorge NP, Endless Wall, Seneca Rocks, Spruce Knob, Dolly Sods, Otter Creek, Cranberry Wilderness; climbing approaches, whitewater access, bikepacking, overlanding.
- **Parent Base Pack(s):** `us-wv` (optional edge overlap: `us-va`)
- **Zoom Tier & Coverage:** `z16+z17` · **100.0%** (`28,097.0 / 28,109.3 km²`; 7 projects, 419 TIFFs)
- **Estimated Download Size (`m6`):** **5.97 GB** (`z16+z17` rec.; `1.52 GB` `z16`-only)

#### `nosignal_terrain_uhd_ny_adk_catskills.zim` — Adirondack High Peaks & Catskills (NY)
- **Tagline:** Rock slides, glacial cirques, and unmarked herd paths across New York's peaks.
- **Description:** Combines two tight `z16` boxes over the Adirondack High Peaks and the Catskill Escarpment into a crisp 0.37 GB add-on. Strips thick balsam and hardwood canopy to expose landslide tracks, steep trap-dike gullies, and subtle drainage saddles used on herd-path ascents.
- **Landmarks / Trails / Use Cases:** Mt. Marcy, Algonquin, Trap Dike, Slide Mountain, Devil's Path, Kaaterskill Clove; peak-bagging, bushwhacking, ice/slide climbing, winter hiking.
- **Parent Base Pack(s):** `us-ny`
- **Zoom Tier & Coverage:** `z16` · **100.0%** (`6,459.7 / 6,461.4 km²`; 7 projects, 174 TIFFs)
- **Estimated Download Size (`m6`):** **0.37 GB** (`z16` rec.; `1.43 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_ky_tn_rrg_bsf.zim` — Red River Gorge (KY) & Big South Fork (TN)
- **Tagline:** Compact sub-meter sandstone arches, cliff lines, and gorges across Kentucky and Tennessee.
- **Description:** Pairs two beloved Cumberland Plateau canyon systems into one pocket-sized `z16+z17` pack under 650 MB. Ideal for locating approach trails, cliff-top overlooks, waterfall amphitheaters, and hidden sandstone arches concealed beneath heavy hemlock and hardwood canopy.
- **Landmarks / Trails / Use Cases:** Natural Bridge, Miguel's/Muir Valley/PMRP crags, Auxier Ridge, Twin Arches, Honey Creek Loop; climbing, hiking, off-trail sandstone scrambling, dispersed camping.
- **Parent Base Pack(s):** `us-ky`, `us-tn`
- **Zoom Tier & Coverage:** `z16+z17` · **99.7%** (`3,332.3 / 3,341.0 km²`; 4 projects, 96 TIFFs)
- **Estimated Download Size (`m6`):** **0.65 GB** (`z16+z17` rec.; `0.17 GB` `z16`-only)

#### `nosignal_terrain_uhd_va_shenandoah.zim` — Shenandoah NP & GW/Jefferson NF (VA)
- **Tagline:** Extends Blue Ridge bare-earth coverage north across Shenandoah and George Washington NF.
- **Description:** Covers nearly 22,000 km² of Virginia's Blue Ridge crest and Shenandoah Valley ridge-and-valley terrain at crisp `z16` resolution. Sharpens steep hollow cascades, forest service dirt roads, rock scrambles, and historic stonework concealed under continuous eastern forest.
- **Landmarks / Trails / Use Cases:** Skyline Drive, Old Rag, Whiteoak Canyon, Massanutten Range, Signal Knob, AT Virginia section; hiking, gravel/moto riding, overlanding, VHF/RF ridge coverage checks.
- **Parent Base Pack(s):** `us-va` (optional edge overlap: `us-wv`)
- **Zoom Tier & Coverage:** `z16` · **100.0%** (`21,837.9 / 21,844.0 km²`; 11 projects, 467 TIFFs)
- **Estimated Download Size (`m6`):** **1.06 GB** (`z16` rec.; `4.16 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_midwest_driftless_up.zim` — Driftless Area & MI UP (WI/IA/MN/MI)
- **Tagline:** Limestone coulees of the Driftless Area plus rugged Michigan Upper Peninsula shorelines.
- **Description:** Three compact `z16` windows highlight the Midwest's steepest unglaciated bluffs along the upper Mississippi River alongside Porcupine Mountains and Pictured Rocks along Lake Superior. Turns forested coulees, sandstone sea cliffs, and old logging roads into crystal-clear topo relief while skipping flat farmland.
- **Landmarks / Trails / Use Cases:** Devil's Lake/Wyalusing/Effigy Mounds area, Driftless gravel coulees, Porcupine Mountains, Pictured Rocks National Lakeshore; gravel/bikepacking, hiking, dispersed camping, paddling.
- **Parent Base Pack(s):** `us-wi`, `us-ia`, `us-mn`, `us-mi`
- **Zoom Tier & Coverage:** `z16` · **97.7%** (`15,968.1 / 16,343.1 km²`; 14 projects, 337 TIFFs — Lake Superior water edges omitted)
- **Estimated Download Size (`m6`):** **0.77 GB** (`z16` rec.; `3.01 GB` if full `z16+z17`)

---

### 2.5 Canyons & Overland Packs (5 Additional Staged Packs)

#### `nosignal_terrain_uhd_az_grand_canyon_sedona.zim` — Grand Canyon & Sedona (AZ)
- **Tagline:** Inner-gorge canyon ledges and red-rock slickrock spires across northern Arizona.
- **Description:** Two targeted `z16+z17` boxes capture the core Grand Canyon rim-to-river corridors and Sedona's sandstone buttes at near-meter clarity. Differentiates sheer Redwall cliffs from navigable talus ramps, hidden social trails, and exposed jeep shelves in zero-service canyon country.
- **Landmarks / Trails / Use Cases:** Bright Angel, South/North Kaibab, Rim-to-Rim, Cathedral Rock, Broken Arrow, Schnebly Hill; backpacking, off-trail canyon routes, 4×4/OHV trails, RF canyon-shadow analysis.
- **Parent Base Pack(s):** `us-az`
- **Zoom Tier & Coverage:** `z16+z17` · **95.7%** (`5,892.3 / 6,160.2 km²`; 11 projects, 224 TIFFs)
- **Estimated Download Size (`m6`):** **1.18 GB** (`z16+z17` rec.; `0.30 GB` `z16`-only)

#### `nosignal_terrain_uhd_ut_escalante_swell.zim` — Escalante, Capitol Reef & San Rafael Swell (UT)
- **Tagline:** Vast remote slot canyons, sandstone reefs, and overland tracks across central Utah.
- **Description:** Unlocks 100% `z16` bare-earth detail across more than 27,000 km² of Utah's most isolated desert backcountry from Escalante and Boulder Mountain north through the Waterpocket Fold to the San Rafael Swell. Maps every wash meander, rim exit, and primitive shelf road without bloating your device with `z17` tiles.
- **Landmarks / Trails / Use Cases:** Hole-in-the-Rock Road, Peek-a-Boo/Spooky, Burr Trail, Waterpocket Fold, Cathedral Valley, Wedge Overlook, Devil's Racetrack; multi-day overlanding, canyoneering, bikepacking, desert rescue.
- **Parent Base Pack(s):** `us-ut`
- **Zoom Tier & Coverage:** `z16` · **100.0%** (`27,222.7 / 27,222.5 km²`; 16 projects, 528 TIFFs)
- **Estimated Download Size (`m6`):** **1.32 GB** (`z16` rec.; `5.18 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_co_san_juans.zim` — San Juans / Alpine Loop (CO)
- **Tagline:** Premier 14er avalanche terrain and razor-edge 4×4 shelf roads in southwest Colorado.
- **Description:** Brings full `z16+z17` precision to the steep volcanic peaks surrounding Silverton, Ouray, Lake City, and Telluride where terrain slope dictates both summer driving and winter survival. Clearly distinguishes exposed shelf-road cut-banks, mining tracks, narrow col ramps, and 30–45° avalanche start zones.
- **Landmarks / Trails / Use Cases:** Imogene, Black Bear, Engineer, Cinnamon & Ophir Passes, Ice Lakes Basin, Uncompahgre/Wetterhorn; 4×4 overlanding, backcountry skiing, high-alpine hiking, SOTA.
- **Parent Base Pack(s):** `us-co`
- **Zoom Tier & Coverage:** `z16+z17` · **100.0%** (`6,347.5 / 6,347.5 km²`; 5 projects, 180 TIFFs)
- **Estimated Download Size (`m6`):** **1.50 GB** (`z16+z17` rec.; `0.38 GB` `z16`-only)

#### `nosignal_terrain_uhd_tx_big_bend_guadalupe.zim` — Big Bend & Guadalupe Mtns (TX)
- **Tagline:** Zero-service desert borderlands, limestone escarpments, and deep Rio Grande canyons.
- **Description:** Dual-box `z16+z17` coverage pairs Big Bend's Chisos Mountains and volcanic canyons with West Texas's towering Permian reef escarpment in Guadalupe Mountains National Park. Delivers razor-sharp arroyo walls, scree chutes, and backcountry dirt tracks far beyond cellular coverage.
- **Landmarks / Trails / Use Cases:** Emory Peak, Santa Elena Canyon, Mariscal Rim, River Road, Guadalupe Peak, McKittrick Canyon; desert backpacking, overlanding, borderland SAR, off-grid VHF/LoRa planning.
- **Parent Base Pack(s):** `us-tx-west` (optional edge overlap: `us-nm`)
- **Zoom Tier & Coverage:** `z16+z17` · **94.5%** (`7,295.4 / 7,716.9 km²`; 3 projects, 191 TIFFs)
- **Estimated Download Size (`m6`):** **1.18 GB** (`z16+z17` rec.; `0.30 GB` `z16`-only)

#### `nosignal_terrain_uhd_sd_black_hills_badlands.zim` — Black Hills & Badlands (SD)
- **Tagline:** Granite spires, ponderosa gullies, and razor-sharp eroded Badlands walls across South Dakota.
- **Description:** Covers 21,041 km² at full `z16+z17` resolution, bridging the forested granite needles of the Black Hills east to the labyrinthine mudstone badlands. Exposes every tight wash, knife-edge ridge, singletrack spur, and 4×4 forest trail that lower-resolution terrain smooths away.
- **Landmarks / Trails / Use Cases:** Black Elk Peak, Cathedral Spires, Spearfish Canyon, Centennial Trail, Badlands Wall, Sage Creek Wilderness; hiking, moto/4×4 trails, rock climbing, overland loops.
- **Parent Base Pack(s):** `us-sd` (optional edge overlap: `us-wy`)
- **Zoom Tier & Coverage:** `z16+z17` · **99.9%** (`21,041.2 / 21,061.6 km²`; 4 projects, 419 TIFFs)
- **Estimated Download Size (`m6`):** **4.12 GB** (`z16+z17` rec.; `1.05 GB` `z16`-only)

---

### 2.6 West Alpine & Coastal Packs (5 Additional Staged Packs + 1 Deferred Roadmap Site)

#### `nosignal_terrain_uhd_ca_sierra_core.zim` — Sierra Core (Tahoe/Rubicon + Sequoia/Whitney, CA)
- **Tagline:** High Sierra granite walls, Whitney approaches, and Tahoe's technical Rubicon terrain.
- **Description:** Dual-box `z16` coverage locks onto the two most-visited Sierra corridors outside Yosemite—Lake Tahoe / Rubicon Trail in the north and Sequoia-Kings / Mt. Whitney in the south. Keeps file size under 0.75 GB while sharpening alpine passes, granite slabs, and rock-crawling terrain features.
- **Landmarks / Trails / Use Cases:** Rubicon Trail, Desolation Wilderness, Mt. Whitney, Kearsarge Pass, Rae Lakes, Sequoia-Kings backcountry; 4×4 rock crawling, mountaineering, thru-hiking, ski touring.
- **Parent Base Pack(s):** `us-ca` (optional edge overlap: `us-nv`)
- **Zoom Tier & Coverage:** `z16` · **100.0%** (`12,367.2 / 12,367.2 km²`; 10 projects, 280 TIFFs)
- **Estimated Download Size (`m6`):** **0.71 GB** (`z16` rec.; `2.76 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_or_gorge_hood_crater.zim` — Columbia Gorge, Mt. Hood & Crater Lake (OR)
- **Tagline:** Volcanic calderas, glacial flanks, and basalt waterfall gorges across northern and southern Oregon.
- **Description:** Dual-box `z16+z17` coverage brings sub-meter bare-earth relief to the steep basalt walls of the Columbia River Gorge, Mt. Hood's timbered canyons, and the Cascade crest down to Crater Lake. Only verified staged 1m LiDAR tiles are emitted (`55.9%` coverage inside the raw boxes), avoiding any upsampling of gaps.
- **Landmarks / Trails / Use Cases:** Eagle Creek, Dog Mountain, Timberline Trail, Mt. Hood glaciers, Three Sisters approaches, Crater Lake rim; hiking, mountaineering, waterfall scouting, ski touring.
- **Parent Base Pack(s):** `us-or` (optional edge overlap: `us-wa`)
- **Zoom Tier & Coverage:** `z16+z17` · **55.9%** (`7,569.4 / 13,533.2 km²`; 12 projects, 151 TIFFs — gaps strictly omitted)
- **Estimated Download Size (`m6`):** **1.81 GB** (`z16+z17` rec.; `0.46 GB` `z16`-only)

#### `nosignal_terrain_uhd_ca_big_sur_lost_coast.zim` — Big Sur / Ventana & Lost Coast (CA)
- **Tagline:** Sheer redwood coastal mountains and rugged Pacific cliff trails in California.
- **Description:** Combines Ventana Wilderness / Big Sur with Humboldt's remote Lost Coast Trail at crisp `z16+z17` resolution in under 850 MB. Coastal ocean pixels are excluded strictly by the 1m LiDAR polygon so download bytes concentrate on landslide-prone ridges, redwood canyons, and intertidal headlands.
- **Landmarks / Trails / Use Cases:** Ventana Double Cone, Sykes/Pine Ridge, Cone Peak, King Range, Lost Coast Trail, Mattole-to-Shelter Cove; coastal backpacking, bushwhacking, landslide/road scouting, offshore RF.
- **Parent Base Pack(s):** `us-ca`
- **Zoom Tier & Coverage:** `z16+z17` · **58.8%** (`3,609.1 / 6,135.5 km²`; 2 projects, 60 TIFFs — Pacific Ocean omitted)
- **Estimated Download Size (`m6`):** **0.84 GB** (`z16+z17` rec.; `0.21 GB` `z16`-only)

#### `nosignal_terrain_uhd_id_sawtooth_hells.zim` — Sawtooth Range & Hells Canyon (ID/OR)
- **Tagline:** North America's deepest river gorge paired with granite alpine basins in Idaho.
- **Description:** Delivers 100% staged `z16` coverage across two remote wilderness icons: the jagged Sawtooth peaks around Stanley and the sheer basalt benches of Hells Canyon along the Idaho–Oregon border. Cuts cleanly through lodgepole canopy and canyon shadows to reveal scree passes, switchbacks, and remote river camps.
- **Landmarks / Trails / Use Cases:** Alice–Toxaway Loop, Baron/Thompson Peak, Snake River/Hells Canyon Rim, Seven Devils Mountains; backpacking, backcountry fishing/rafting, scrambling, off-grid hunting/overlanding.
- **Parent Base Pack(s):** `us-id`, `us-or`
- **Zoom Tier & Coverage:** `z16` · **100.0%** (`9,880.5 / 9,882.3 km²`; 15 projects, 250 TIFFs)
- **Estimated Download Size (`m6`):** **0.68 GB** (`z16` rec.; `2.67 GB` if full `z16+z17`)

#### `nosignal_terrain_uhd_mt_glacier_beartooth.zim` — Glacier NP & Beartooth Pass (MT/WY)
- **Tagline:** Glacial U-valleys, hanging cirques, and high-alpine Beartooth plateaus on the northern border.
- **Description:** Two high-elevation `z16` boxes capture Glacier National Park's jagged Divide peaks and the sprawling alpine tundra of Beartooth Pass at 92.6% staged 1m coverage. Sharpens steep couloirs, rock ledges, and forest approaches in a compact 0.90 GB download for northern Rockies expeditions.
- **Landmarks / Trails / Use Cases:** Highline Trail, Going-to-the-Sun corridor, Grinnell Glacier, Beartooth Highway, Granite Peak/Absaroka approaches; alpine hiking, ski touring, climbing, high-altitude overland touring.
- **Parent Base Pack(s):** `us-mt`, `us-wy`
- **Zoom Tier & Coverage:** `z16` · **92.6%** (`12,361.5 / 13,344.0 km²`; 9 projects, 302 TIFFs)
- **Estimated Download Size (`m6`):** **0.90 GB** (`z16` rec.; `3.54 GB` if full `z16+z17`)

#### Future Roadmap Note — `ak_chugach_juneau` (Deferred Raw-LPC Phase 2)
- **Status:** **NOT YET PUBLISHED — 0 staged 1m DEM GeoTIFFs (`0.0%` / `0.0 km²`).**
- **Target Footprint:** Two boxes covering Chugach / Turnagain Arm / Hatcher Pass (`[-150.3, 60.5, -148.5, 61.9]`) and Juneau (`[-135.0, 58.15, -134.0, 58.65]`), totaling `18,352.6 km²` raw bbox area (`lat_mid = 59.8° N`).
- **Why Deferred:** USGS The National Map currently hosts **`8,330` raw LAZ/LPC point-cloud tiles** (`cov_source: "tnm_verified_0_staged_1m_dem_8330_lpc"`) for these Alaska zones rather than pre-gridded 1m bare-earth GeoTIFF DEMs. In keeping with our **strict 1m-only source invariant**, NoSignalMaps refuses to upsample Alaska's interior 5 m IfSAR DEMs into `z16–z17`.
- **Phase 2 Path:** A future PDAL point-cloud pipeline will classify/filter ground returns and rasterize the `8,330` raw LPC tiles directly into 1m bare-earth `Terrain-RGB` tiles. Until then, users should pair `us-ak-southcentral` and `us-ak-southeast` base packs.

---

## 3. How to Layer It in NoSignalMaps Applications

### 3.1 Exact Z-Order & Virtual Layer Stack

All NoSignalMaps viewers run 100% offline over `.zim` archives mounted via `CatalogComposer` (`viewer/src/tools/catalog_composer.ts`). Each viewer composites the UHD LiDAR elevation data inside a deterministic layer stack:

#### A. 3D Terrain Viewer (`nosignal_viewer_core` — `viewer/src/main.ts`)

Rendered bottom-to-top in MapLibre GL JS (plus the `terrazim-dem` raster-DEM mesh source driving 3D pitch & occlusion):

1. `bg-dark` — dark canvas background (`#0b1015`)
2. `terrazim-basemap-raster-layer` — global base map (`nosignal_basemap_world_hybrid_*.zim`, `z0–z6`)
3. `terrazim-relief-layer` — styled hillshade / `slope_grade` / `elev_band` / `lidar_mono` via `terrazim-relief://{z}/{x}/{y}` (reads composed **UHD `z17`/`z16` → Base `z15` → World Base** elevation grid)
4. `terrazim-footprints-fill`, `terrazim-footprints-outline`, `terrazim-footprints-label` — archive footprint outlines fading out by `z12`
5. Imagery layers (`IMAGERY_LAYER_ID` + `uhdImageryLayers`) — optional NAIP / EOX satellite drape
6. Hydrography (`terrazim-hydro-waterbody-fill`, `terrazim-hydro-waterbody-outline`, stream lines)
7. Boundaries / Public Lands (`BoundariesZimBridge`), Trails (`TrailsZimBridge`), StreetZIM (`streetzim-roads-layer`, `streetzim-trails-layer`)
8. Interactive overlays — `los-sightline-layer`, `los-endpoints-layer`, viewshed raster, GPX tracks
9. 3D Custom WebGL2 layer *(in the HAM-UI viewer: `viewer/src/tools/ham/ham_main.ts` + `viewer/src/tools/ham/rf_fresnel_3d_layer.ts`, not `viewer/src/main.ts`)* — `RfFresnel3dLayer` (`ham-fresnel-3d-layer`, 60%/100% Fresnel ellipsoid, diffraction pinch ring, SOTA collar, horizon sky-dome)
10. **Terrain Mesh Source (`terrazim-dem`)** — `terrazim-dem://{z}/{x}/{y}` (`encoding: 'mapbox'`) feeding `map.setTerrain({ source: 'terrazim-dem', exaggeration: 1.35 })`

#### B. Lightweight 2D Topo Viewer (`topo_2d` — `viewer/src/tools/topo/topo_main.ts`)

Flat top-down Mercator (`pitch: 0`, `maxPitch: 0`, `< 2.0 MB` UI ZIM) rendered bottom-to-top:

1. `bg-paper` — archival paper (`#ede9dc`), Night (`#0e141b`), or true OLED Red-Light (`#000000`)
2. `topo-basemap-layer` — desaturated world base (`z0–z6`, opacity `0.55`)
3. `topo-relief-layer` — soft multi-directional `topo_paper` hillshade via `terrazim-relief://` (default opacity `0.65`)
4. `topo-clutter-layer` — ESA WorldCover 10 m woodland/wetland/rock tint (`landcover_proto.ts`, default opacity `0.55`)
5. `topo-imagery-layer` — optional aerial toggle (default off)
6. `topo-hydro-fill` & `topo-hydro-line` — lakes, ponds, streams
7. `topo-contours-minor`, `topo-contours-index`, `topo-contours-label` — live client-side vector contours from `maplibre-contour` backed by `getComposedElevationGridForContour()`
8. `topo-trails-highway-casing` / `topo-trails-highway`, `topo-trails-fireroad-casing` / `topo-trails-fireroad`, `topo-trails-path`
9. `topo-mgrs-lines-layer` & `topo-mgrs-labels-layer` — live WMM2025-annotated MGRS grid (`buildMgrsGridGeoJson`)
10. `topo-footprints-outline` — terrain archive footprints (`maxzoom: 11`)
11. `topo-tracks-line`, `topo-measure-line`, `topo-measure-pts`

#### C. Mobile App & NoSignalMesh Pack Manager (`nosignalmesh-node` console `/mesh/`)

In the pack manager / seeder (see [`NOSIGNALMESH_GUIDE.md`](NOSIGNALMESH_GUIDE.md)), UHD add-ons are managed as independent sibling archives alongside their companion `.zim.idx` tile index:

- **Primary Downloads / Mounted Shares:** `downloads_dir` (writable) and `extra_scan_dirs` (read-only SMB/NFS NAS shares) expose both `.zim` and `.zim.idx` files cleanly.
- **Verified Swarm Pulls:** Distributed over Iroh QUIC (`16 KiB` BAO chunks, BLAKE3-verified) and shareable offline via QR codes (**Mesh Blob Ticket** `mode=blob` or **NoSignalDrop Mission QR** `mode=mission`).
- **Logical Layer Stacking (UI grouping):** Pack Manager should group each UHD add-on visually **nested beneath its parent base state pack** (`World Base` → `State Pack z8–z15` → `UHD Add-On z16/z17`), displaying both the `.zim.idx` badge and storage total for the combined stack.

---

### 3.2 Multi-ZIM Tile Resolution & Seamless Automatic Fallback

The elevation protocol in [`viewer/src/protocol/terrain_relief_proto.ts`](../viewer/src/protocol/terrain_relief_proto.ts) already implements automatic multi-archive composition:

```text
Request (z, x, y) inside terrain viewer / contour engine / LOS sampler
        │
        ▼
┌──────────────────────────────────────────────────────────┐
│ 1. Installed UHD LiDAR Add-On (.zim + .zim.idx)          │
│    • Inside uhdBounds & tile exists at z17? ──► USE z17  │
│    • Else tile exists at z16?               ──► USE z16  │
└──────────────────────────────────────────────────────────┘
        │ miss / nodata / outside UHD footprint
        ▼
┌──────────────────────────────────────────────────────────┐
│ 2. Parent Base State Pack (nosignal_terrain_<state>.zim) │
│    • Native LiDAR z15 -> z14 (if sloped)    ──► USE z14–15│
│    • Else baseTerrain z13 -> z8             ──► USE z8–13 │
└──────────────────────────────────────────────────────────┘
        │ miss / outside state pack
        ▼
┌──────────────────────────────────────────────────────────┐
│ 3. World Hybrid Base (nosignal_basemap_world_hybrid.zim) │
│    • Global bathymetry/relief z6 -> z0      ──► USE z0–6 │
└──────────────────────────────────────────────────────────┘
        │ outside all loaded archives
        ▼
     Transparent / flat 0 m sentinel (never crashes viewer)
```

How **multiple overlapping UHD packs** stitch seamlessly with zero hard seams:

1. **Per-Archive Bounds Filtering:** `resolveComposedElevationGrid()` filters `activeTerrainArchives` to archives where `z >= opts.minZoom && tileIntersectsBounds(z, x, y, opts.bounds)`.
2. **Boundary Masking:** `maskGridToBounds()` sets pixels outside an archive's exact geographic bounding box to the nodata sentinel (`-10000`) when a tile straddles a pack edge, preventing black/zero borders from overwriting neighboring packs.
3. **Resolution-First Painter's Order:** Valid candidate grids are sorted **ascending by `tileZoom`**, tie-breaking by **descending `bboxArea(bounds)`**. Thus, a higher-zoom tile (`z17` or `z16`) or a tighter, higher-detail regional add-on always overwrites coarser statewide (`z15`/`z13`) or global (`z6`) pixels only where valid non-nodata elevation values exist.
4. **Parent Upsampling for Missing Sub-Tiles:** If a UHD pack omits a flat tile (due to `selective_lidar_slope_deg=8.0`), `resolveElevationGrid()` automatically walks down zoom levels (`pz = startLidarZ` down to `lidarMinZoom`, then `baseMaxZoom` down to `minZoom`) and bilinearly upsamples the highest-resolution existing parent tile via `upsampleParentTile()`.
5. **Fast Partial Access via `.zim.idx`:** Companion `.zim.idx` indexes let desktop/mobile slicers and `nosignalmesh-node` inspect tile counts and pull targeted HTTP `206` byte ranges (`<= 64 MiB` index cap) without scanning multi-gigabyte `.zim` files.

> **Current Implementation Alignment Notes (small upgrades recommended for full `z16–z17` parity):**
> - `terrain_relief_proto.ts`: `resolveElevationGrid()`, `terrazim-dem`, and `sampleElevationAndSlope()` already honor `uhdBounds` and `uhdLidarMaxZoom`. Two helper functions still cap at `opts.lidarMaxZoom` and should be extended to respect `uhdLidarMaxZoom` inside `uhdBounds`:
>   1. `sampleElevationSync()` (HUD cursor readout in 2D/3D viewers)
>   2. `collectElevationPatchForBounds()` (used by `viewshed.ts`)
> - `topo_main.ts`: pass `uhdBounds: e.uhdBounds` and `uhdLidarMaxZoom: e.uhdLidarMaxZoom` when constructing `terrainOpts` (matching `viewer/src/main.ts`).
> - `topo_contours.ts`: `ensureTopoContourDemSource()` currently clamps `maxzoom` to `Math.max(8, Math.min(15, maxDemZoom))` with `overzoom: 2`. Raising that clamp to `17` when UHD packs are mounted enables native `z16–z17` contour extraction instead of overzooming `z15`.

---

### 3.3 Mode-Specific Benefits & Recommended Settings

| Mode / Tool | Primary Use Case | Recommended Settings | Why UHD `z16`/`z17` Matters |
| :--- | :--- | :--- | :--- |
| **2D Topo + Fine Contours** (`topo_paper` + `topo_contours.ts`) | Classic paper-style backcountry sheet, route cards, MGRS nav | Theme: `day` (`Paper`), Hillshade opacity `55–70%`, Woodland `40–55%`, Density: `fine`, `smoothLidar: true` (`3×3` binomial kernel) | Today's `THRESHOLDS_FT.fine` renders **`10 ft` minor / `50 ft` index** (`5 m / 25 m` metric) at `z14–z15` overzoomed to `z17`. With native `z16–z17` unlocked, recommend adding **`5 ft / 25 ft`** (or **`10 ft / 50 ft`** on steep walls) and **`2.5 m / 10 m`** metric thresholds for cliff/gully legibility. |
| **Bare-Earth Hillshade** (`lidar_mono`) | Under-canopy archaeology, old logging roads, karst sinks, bushwhack trails | Multi-dir: **ON**, Sun Azimuth `315°` (or perpendicular to target road/ridge), Sun Elevation `25°–35°`, Exaggeration `2.0–2.5×`, Cast Shadows: optional | `lidar_mono` applies high-contrast grayscale stretching (`0.5 + (raw - 0.52) * 1.25`) directly to bare-earth normals—revealing 1–2 m trail cuts, foundations, charcoal hearths, ditches, and sinkholes invisible under trees on satellite imagery. |
| **Slope Hazard / Passability** (`slope_grade`) | Avalanche chutes, cliff bands, 4×4 shelf-road scouting | Sun Elevation `40°`, Multi-dir `ON`, Exaggeration `1.0–1.5×`, pair with **`ridgeline-backcountry`** UI profile (`hazard_legend` widget) | Built-in `slopePassabilityColor()` bands: **`<5°` green** (camp bench), **`5–15°` sage/tan** (overland), **`15–27°` amber** (steep hike), **`27–45°` coral** (avalanche/scramble), **`>45°` crimson** (cliff). At `z17` (~0.9 m/px), narrow cliff bands and 30°+ chute throats stop averaging down to "safe" angles. |
| **3D Terrain Mesh Exaggeration** (`terrazim-dem`) | Visual scouting of passes, basins, and skyline geometry | Default mesh exaggeration **`1.35×`** (`main.ts`); **`1.0×`** for realistic avalanche/climbing pitch; **`1.5–1.8×`** for broad Ozark/Driftless plateaus; disable in OLED battery-saver mode | Relief hillshade defaults to `exaggeration: 2.0` (`reliefState.exaggeration`). In the HAM-UI viewer (`ham_main.ts` / `rf_fresnel_3d_layer.ts`), toggle `trueScaleLock: true` on `RfFresnel3dLayer` when evaluating radio clearance so Fresnel ellipsoids stay geometrically true. |
| **RF / LOS & Viewshed** (`los_profile.ts`, `viewshed.ts`, HAM-UI `RfFresnel3dLayer`) | Meshtastic `915` MHz, VHF `146` MHz, optical sightlines, SOTA/EmComm | `compareTier: '1m'`, Frequencies `915` / `146` / `optical`, 4/3 Earth radius (`8,495,000 m`), **60% 1st-Fresnel clearance** | Knife-edge ridges and narrow saddles mis-sampled at 30 m (or smoothed at `z15`) frequently produce false "clear" Fresnel links. `z16–z17` sharpens the diffraction pinch point and improves 3D horizon sky-dome accuracy. *(Note: `los_profile.ts` samples 200 points along the path; consider allowing 400–600 samples on >10 km UHD paths.)* |

**Recommended UI Profile Pairings** (per [`UI_PROFILES_SPEC.md`](UI_PROFILES_SPEC.md) & `viewer/src/ui_profiles/`):

- **Backcountry / Avalanche:** `ridgeline-backcountry` (default `landMode: "slope_grade"`, `hazard_legend`, `solar_shortcut`, `cache_pill`, `oled_battery_saver`).
- **Paper Topo Navigation:** `topo` (default `landMode: "topo_paper"`, `oled_red_light`, `hazard_legend`, `cache_pill`).
- **Overland / 4×4:** `trailrig-overland` (default `landMode: "topo_sun"`, gloved `56×56 px` targets, `inclinometer`, `mvum_chips`, `convoy_toggle`, `rf_los_shortcut`, OLED Red-Light `#000000`).
- **RF / EmComm / SOTA:** `ham-field` (OLED Red-Light, gloved `56×56 px` targets, `rf_los_shortcut`, `solar_shortcut`, `cache_pill`).

---

### 3.4 UX Recommendations for NoSignalMaps Apps

To make 1m UHD add-ons effortless for non-technical users while staying strictly offline/air-gapped (`openmapzim.ui-profile.v1` compatible — zero remote calls, zero executable downloads):

1. **Smart Pack Pairing Prompts (bidirectional):**
   - When a user selects a **parent state pack** (e.g., `us-ut`), surface a non-blocking chip: *"Optional 1m UHD detail available: Zion & Bryce (1.53 GB), Moab (1.58 GB), Wasatch (0.25 GB), Escalante & Swell (1.32 GB)."*
   - When a user selects a **UHD add-on** without its parent state pack installed, offer a 1-tap toggle: *"Add Utah Base Pack (`z8–z15`) so map coverage stays seamless outside the UHD box."*
   - Never block standalone installation—UHD packs render cleanly over World Base (`z0–z6`) with transparent nodata edges.
2. **`"1m UHD Active"` Status Pill (live zoom + footprint aware):**
   - Display a compact HUD pill next to the elevation readout whenever **both** conditions hold: (a) viewport zoom `>= 16.0`, and (b) the map center or cursor sits inside a loaded UHD archive's `uhdBounds` returning a `z16` or `z17` tile.
   - Suggested pill states:
     - **`1m UHD · z17`** (emerald accent, crisp sub-meter indicator) when serving native `z17` tiles.
     - **`1m UHD · z16`** (sky/cyan accent) when serving `z16` tiles.
     - **`1m Base · z15`** (neutral) when zoomed out or outside a UHD box, inside a state pack.
     - **`30m Baseline`** (amber) when `compareTier === '30m'` is toggled for before/after comparison.
   - Tapping the pill opens a tiny popover showing the active archive slug, native tile zoom, latitude-adjusted `m/px`, and a quick toggle to `Compare 30m`.
3. **Storage-Budget Selector in Pack Manager:**
   Offer three clear presets plus a custom trip picker, showing live device free space vs. required bytes:

| Preset | What It Installs | Total Download (`m6`) | Best For |
| :--- | :--- | ---: | :--- |
| **Trip Picker** | 1–3 chosen UHD packs (e.g., `rockies_wasatch` + `ca_yosemite` + `ut_zion_bryce`) | **0.25–4.0 GB** | Phones with limited storage; single-trip downloads. |
| **Light UHD (`z16` All 27)** | All 27 staged packs capped at `z16` | **20.57 GB** | Tablets, mid-storage phones, overland rigs wanting broad under-canopy coverage. |
| **Recommended Hybrid** | 15 flagship `z16+z17` + 12 regional `z16` packs | **42.44 GB** | Flagship phones (256–512 GB), dedicated vehicle tablets, field seeders. |
| **Full Archive (`z16+z17`)** | All 27 staged packs at maximum `z16+z17` resolution | **80.57 GB** | Home NAS, Primary / Replica seeders, NoSignalMesh relays, Expedition drives. |

4. **Clear Coverage Transparency (Zero Surprise Gaps):**
   - For partial-coverage packs (`or_gorge_hood_crater` **55.9%**, `ca_big_sur_lost_coast` **58.8%**, `pnw_cascades_olympics` **69.0%**, `hi_all` **84.7%** land), show the exact coverage percentage badge and a dashed *"1m LiDAR footprint"* outline layer (`maxzoom: 11–12`) so users never confuse a coastal/data gap with a corrupted download.
   - For `ak_chugach_juneau`, show a *"Coming in Phase 2 (Raw Point Cloud)"* info card explaining that Alaska 1m DEMs are pending PDAL processing of 8,330 raw LPC tiles—never advertise fake `z16–z17` coverage.
5. **Battery & Thermal Guardrails:**
   - Default `smoothLidar` contour generation to `maxzoom: 15` when `batterySaver` is enabled in `ridgeline-backcountry` or `topo` profiles, and automatically disable `backdrop-filter` blur and 3D mesh extrusion on `#000000` OLED Red-Light mode.
