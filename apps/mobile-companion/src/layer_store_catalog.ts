/**
 * Canonical Layer Store Catalog, Unified Area Scope Estimator,
 * and Capacity / Cellular Guardrail Policy Engine (Proposal 2).
 *
 * Shared data contract matching:
 * - POST /api/mission/estimate (nosignalmaps.mission-estimate.v1)
 * - NoSignalNativeBridge.getDeviceStorageInfo() & getNetworkStatus()
 * - Verified WebP previews in public/assets/layers/*.webp
 */

export type StoreLayerId =
  | 'basemap'
  | 'terrain_base'
  | 'terrain_lidar'
  | 'terrain_uhd'
  | 'trails_fed'
  | 'trails_osm'
  | 'pois_core'
  | 'pois_osm'
  | 'streetzim'
  | 'routing'
  | 'addresses'
  | 'imagery'
  | 'boundaries'
  | 'landcover'
  | 'marine_charts'
  | 'marine_bathy'
  | 'marine_s102_uhd'
  | 'ham'
  | 'rf_clutter'
  | 'ui_pack';

export type LayerCategoryId =
  | 'all'
  | 'terrain'
  | 'navigation'
  | 'imagery'
  | 'marine'
  | 'rf'
  | 'boundaries'
  | 'ui';

export type AreaScopeMode =
  | 'current_view'
  | 'pace'
  | 'polygon'
  | 'pace_polygon'
  | 'full_region';

export type PaceRingId = 'P' | 'A' | 'C' | 'E';

export interface LayerStoreDescriptor {
  id: StoreLayerId;
  name: string;
  shortName: string;
  category: Exclude<LayerCategoryId, 'all'>;
  zoomRange: string;
  zoomBadge: string;
  isUhd?: boolean;
  shortDescription: string;
  contains: string[];
  bestFor: string[];
  sourceData: string;
  licenseBadge: string;
  stackOrder: number;
  requiresLayers: StoreLayerId[];
  previewAsset: string;
  heavyOptional: boolean;
  /** Default PACE ring scope */
  canonicalPaceRings: PaceRingId[];
  /** Legacy #sheet-maps checkbox id to keep synced */
  legacyCheckboxId?: string;
  /** Calibrated density at 38°N (bytes per km² for uniform polygon/view slicing) */
  baseBPerKm2: number;
  /** Optional UHD z16-only density vs z16-17 density (bytes per km²) */
  z16BPerKm2?: number;
  /** Optional fixed overhead bytes (e.g. world base or SQLite index) */
  fixedBytes?: number;
  /** Full California / regional state archive baseline bytes */
  fullRegionBytes: number;
  /** Whether full-region archive can be >= 4 GiB */
  packPattern: string;
}

export interface FullRegionOption {
  id: string;
  name: string;
  subtitle: string;
  areaKm2: number;
  scaleFactor: number;
}

export const STACK_HERO_ASSET = './assets/layers/18-stack-multi-layer-tactical.webp';
export const FAT32_MAX_SINGLE_FILE_BYTES = 4_294_967_295; // 4 GiB - 1
export const CELLULAR_TIER1_BYTES = 50 * 1024 * 1024;     // 50 MB
export const CELLULAR_TIER2_BYTES = 250 * 1024 * 1024;    // 250 MB
export const LOW_DATA_TIER2_BYTES = 25 * 1024 * 1024;     // 25 MB
export const WIFI_LARGE_ADVISORY_BYTES = 2 * 1024 * 1024 * 1024; // 2 GiB
export const CURRENT_VIEW_UHD_GUARD_KM2 = 100;

export const FULL_REGION_OPTIONS: readonly FullRegionOption[] = [
  { id: 'us-ca', name: 'California (CA)', subtitle: 'Full State · Sierra, Coast & Desert', areaKm2: 423_970, scaleFactor: 1.0 },
  { id: 'us-ca-yosemite', name: 'Yosemite & High Sierra', subtitle: 'Regional Alpine Pilot Pack', areaKm2: 14_200, scaleFactor: 0.14 },
  { id: 'us-fl-keys', name: 'Florida & Keys (D7)', subtitle: 'Coastal ENC + S-102 Bathymetry', areaKm2: 170_312, scaleFactor: 0.52 },
  { id: 'us-co', name: 'Colorado Rockies (CO)', subtitle: 'Full State · 14ers & USFS MVUM', areaKm2: 269_601, scaleFactor: 0.72 },
];

export const LAYER_CATEGORIES: ReadonlyArray<{ id: LayerCategoryId; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'terrain', label: 'Terrain' },
  { id: 'navigation', label: 'Trails & Roads' },
  { id: 'imagery', label: 'Imagery' },
  { id: 'boundaries', label: 'Public Lands' },
  { id: 'marine', label: 'Marine' },
  { id: 'rf', label: 'HAM / RF' },
  { id: 'ui', label: 'UI Packs' },
];

export const LAYER_STORE_CATALOG: readonly LayerStoreDescriptor[] = [
  {
    id: 'basemap',
    name: 'Global World Base Map',
    shortName: 'World Base',
    category: 'terrain',
    zoomRange: 'z0–z6 Global Relief',
    zoomBadge: 'z0–z6',
    shortDescription: 'Lightweight global shaded-relief basemap with Natural Earth borders, highways, waterbodies, and cities.',
    contains: [
      'Global 256×256 WebP overview relief tiles (5,461 tiles z0–z6)',
      'Natural Earth country/state borders, major highways, lakes & cities',
      'Pinned cleanly at bottom of stack for seamless zoom-out context',
    ],
    bestFor: ['Global Orientation', 'Multi-State Travel', 'Always-On Base'],
    sourceData: 'Natural Earth 1:50m / 1:10m (CC0)',
    licenseBadge: 'CC0',
    stackOrder: 0,
    requiresLayers: [],
    previewAsset: './assets/layers/01-world-base.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    baseBPerKm2: 0,
    fixedBytes: 12_500_000,
    fullRegionBytes: 12_500_000,
    packPattern: 'openmapzim_world_base.zim',
  },
  {
    id: 'terrain_base',
    name: '3D Terrain Base (30m & 10m)',
    shortName: 'Terrain Base',
    category: 'terrain',
    zoomRange: 'z8–z13 · 30m + 10m DEM',
    zoomBadge: 'z8–z13',
    shortDescription: 'Lossless 0.1m Terrain-RGB regional elevation pyramid driving live 3D mesh, hillshade, slope, and NHD water.',
    contains: [
      'Copernicus 30m DEM (z8–z11) + USGS 3DEP 10m DEM (z12–z13)',
      'Bit-exact lossless WebP Terrain-RGB with 2 px seam-free halos',
      'USGS NHD rivers, creeks, and waterbodies included',
    ],
    bestFor: ['3D Backcountry Nav', 'Regional Route Planning', 'RF Line-of-Sight'],
    sourceData: 'Copernicus DEM GLO-30 + USGS 3DEP 10m + USGS NHD',
    licenseBadge: 'US Gov PD',
    stackOrder: 10,
    requiresLayers: [],
    previewAsset: './assets/layers/02-terrain-base-z8-z13.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    legacyCheckboxId: 'layer-terrain',
    baseBPerKm2: 4_550,
    fixedBytes: 420_000,
    fullRegionBytes: 1_920_000_000,
    packPattern: 'terrazim_<region>.zim',
  },
  {
    id: 'terrain_lidar',
    name: '1m Bare-Earth LiDAR',
    shortName: '1m LiDAR',
    category: 'terrain',
    zoomRange: 'z14–z15 · 1m Bare-Earth',
    zoomBadge: 'z14–z15 1m',
    shortDescription: 'True 1-meter bare-earth USGS 3DEP LiDAR revealing sub-canopy cliffs, gullies, old road grades, and cast shadows.',
    contains: [
      'Lossless 0.1m vertical-step USGS 3DEP 1m bare-earth Terrain-RGB',
      'Real-time Horn 3×3 hillshade & horizon-raymarched solar shadows',
      'Avalanche 27°–45°+ slope shading & precision A* trail routing',
    ],
    bestFor: ['Off-Trail Hiking', 'Avalanche Touring', 'Dense Canopy Reading'],
    sourceData: 'USGS 3DEP 1-meter Bare-Earth LiDAR DEM',
    licenseBadge: 'US Gov PD',
    stackOrder: 20,
    requiresLayers: ['terrain_base'],
    previewAsset: './assets/layers/03-terrain-lidar-1m-z14-z15.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A'],
    legacyCheckboxId: 'layer-terrain',
    baseBPerKm2: 46_000,
    fixedBytes: 180_000,
    fullRegionBytes: 4_850_000_000,
    packPattern: 'terrazim_<region>.zim (terrain-lidar)',
  },
  {
    id: 'terrain_uhd',
    name: '1m UHD LiDAR Overlay (z16–z17)',
    shortName: '1m UHD z16–17',
    category: 'terrain',
    zoomRange: 'z16–z17 · 1m UHD (4×/zoom)',
    zoomBadge: 'z16–z17 UHD',
    isUhd: true,
    shortDescription: 'High-magnification 1m LiDAR overlay resolving boulder fields, talus chutes, cliff ledges, and 5 ft contours.',
    contains: [
      'Strict 1m-only USGS 3DEP lossless tiles at z16 (~2.4m/px) & z17 (~1.2m/px)',
      'Multi-box coverage metadata & .zim.idx spatial byte-range sidecar',
      '4× tile multiplier per zoom — defaults to 1 mi P-ring core in PACE',
    ],
    bestFor: ['Technical Climbing', 'SAR Micro-Terrain', 'Slot Canyons'],
    sourceData: 'USGS 3DEP 1-meter Bare-Earth LiDAR (strict 1m validated)',
    licenseBadge: 'US Gov PD',
    stackOrder: 30,
    requiresLayers: ['terrain_base', 'terrain_lidar'],
    previewAsset: './assets/layers/04-terrain-uhd-z16-z17.webp',
    heavyOptional: true,
    canonicalPaceRings: ['P'],
    legacyCheckboxId: 'layer-terrain-uhd',
    baseBPerKm2: 880_000,
    z16BPerKm2: 185_000,
    fixedBytes: 120_000,
    fullRegionBytes: 5_400_000_000,
    packPattern: 'nosignal_terrain_uhd_<slug>.zim',
  },
  {
    id: 'trails_fed',
    name: 'Federal Trails & USFS MVUM',
    shortName: 'Fed Trails/MVUM',
    category: 'navigation',
    zoomRange: 'z8–z19 · MVT + A* Graph',
    zoomBadge: 'MVT · PD',
    shortDescription: 'USFS NFST/MVUM, BLM, and NPS trail & forest road network with seasonal closures and offline A* routing.',
    contains: [
      'USFS Motor Vehicle Use Map (MVUM) roads & seasonal closure dates',
      'BLM GTLF, NPS, USFWS, and USGS National Trails vectors',
      '20m-snapped DEM-elevated A* offline routing graph',
    ],
    bestFor: ['4×4 Overlanding', 'Backcountry Hiking', 'Legal Road Checks'],
    sourceData: 'USFS EDW/MVUM, BLM GTLF, NPS, USFWS (Public Domain)',
    licenseBadge: 'US Gov PD',
    stackOrder: 60,
    requiresLayers: [],
    previewAsset: './assets/layers/06-trails-mvum.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C'],
    legacyCheckboxId: 'layer-trails',
    baseBPerKm2: 750,
    fixedBytes: 140_000,
    fullRegionBytes: 240_000_000,
    packPattern: 'nosignal_trails_fed_<region>.zim',
  },
  {
    id: 'trails_osm',
    name: 'OSM Hiking, MTB & OHV Trails',
    shortName: 'OSM Trails',
    category: 'navigation',
    zoomRange: 'z8–z19 · MVT (ODbL)',
    zoomBadge: 'MVT · ODbL',
    shortDescription: 'License-isolated OpenStreetMap singletrack, mountain bike trails, social paths, and OHV tracks.',
    contains: [
      'Community-mapped footways, singletrack, SAC scale & MTB grades',
      'Strictly license-isolated ODbL 1.0 archive (never mixed with PD)',
      'Elev-aware trail junction graph for offline route calculation',
    ],
    bestFor: ['Mountain Biking', 'Trail Running', 'Connector Paths'],
    sourceData: 'OpenStreetMap Contributors (Isolated ODbL 1.0)',
    licenseBadge: 'ODbL 1.0',
    stackOrder: 62,
    requiresLayers: [],
    previewAsset: './assets/layers/06-trails-mvum.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C'],
    legacyCheckboxId: 'layer-trails',
    baseBPerKm2: 620,
    fixedBytes: 110_000,
    fullRegionBytes: 195_000_000,
    packPattern: 'nosignal_trails_osm_<region>.zim',
  },
  {
    id: 'pois_core',
    name: 'Core POIs & Emergency Gazetteer',
    shortName: 'Core POIs',
    category: 'navigation',
    zoomRange: 'z8–z19 · SQLite FTS5',
    zoomBadge: 'SQLite FTS5',
    shortDescription: 'Offline searchable peaks, trailheads, campgrounds, clinics, ranger stations, and helispots.',
    contains: [
      'Overture Places, USGS GNIS summits, RIDB campgrounds & trailheads',
      'USGS NSD emergency clinics, fire stations & FAA NASR landing zones',
      'Instant SQLite R*Tree + FTS5 prefix search completely offline',
    ],
    bestFor: ['Offline Search', 'Emergency Clinics/LZs', 'Campground Lookup'],
    sourceData: 'Overture Maps, USGS GNIS/NSD, RIDB, FAA NASR',
    licenseBadge: 'Permissive',
    stackOrder: 70,
    requiresLayers: [],
    previewAsset: './assets/layers/07-pois-gazetteer.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    baseBPerKm2: 320,
    fixedBytes: 220_000,
    fullRegionBytes: 98_000_000,
    packPattern: 'nosignal_pois_core_<region>.zim',
  },
  {
    id: 'pois_osm',
    name: 'OSM Water, Shelters & Camps',
    shortName: 'OSM POIs',
    category: 'navigation',
    zoomRange: 'z8–z19 · MVT + SQLite',
    zoomBadge: 'POIs · ODbL',
    shortDescription: 'Isolated OpenStreetMap backcountry springs, alpine huts, bivouacs, and dispersed camp clearings.',
    contains: [
      'Backcountry springs, drinking water taps & seasonal water caches',
      'Alpine huts, lean-tos, fire lookouts & dispersed camp spots',
      'License-isolated ODbL 1.0 archive with delta update support',
    ],
    bestFor: ['Thru-Hiking', 'Water Resupply', 'Bikepacking'],
    sourceData: 'OpenStreetMap Contributors (Isolated ODbL 1.0)',
    licenseBadge: 'ODbL 1.0',
    stackOrder: 72,
    requiresLayers: [],
    previewAsset: './assets/layers/07-pois-gazetteer.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C'],
    baseBPerKm2: 260,
    fixedBytes: 150_000,
    fullRegionBytes: 76_000_000,
    packPattern: 'nosignal_pois_osm_<region>.zim',
  },
  {
    id: 'streetzim',
    name: 'OSM Streets, Waterways & 3D Buildings',
    shortName: 'OSM Streets & Water',
    category: 'navigation',
    zoomRange: 'z0–z14 · Vector-Only MVT + 3D',
    zoomBadge: 'MVT · 3D',
    shortDescription: 'Lean vector-only OpenStreetMap roads, highways, creeks, rivers, lakes, street labels, and 3D buildings across 51/51 US states (10.77 GB total; satellite imagery lives separately in ImageryZIM).',
    contains: [
      'Lean vector-only per-state archives: 51/51 US states (10.77 GB .zim + 145.4 MB .zim.idx total)',
      'Paved & unpaved roads, highways, creeks, rivers, lakes, street labels & height-extruded 3D buildings',
      'Satellite imagery removed (lives strictly in ImageryZIM) for compact state footprints (~1.1 GB CA)',
      'Seamless multi-state border compositing pairing with SZCI v3 Road Routing & Overture Addresses',
    ],
    bestFor: ['Urban-to-Wilderness', 'Road Approaches', 'Waterways & Creeks', 'Offline Routing & Addresses'],
    sourceData: 'OpenStreetMap via OpenMapTiles / Vector-Only StreetZIM',
    licenseBadge: 'ODbL 1.0',
    stackOrder: 55,
    requiresLayers: [],
    previewAsset: './assets/layers/05-streetzim-vectors.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    legacyCheckboxId: 'layer-streetzim',
    baseBPerKm2: 3_500,
    fixedBytes: 240_000,
    fullRegionBytes: 1_100_000_000,
    packPattern: 'nosignal_streets_us_<state>_*.zim',
  },
  {
    id: 'routing',
    name: 'Offline Road Routing (SZCI v3)',
    shortName: 'Road Routing',
    category: 'navigation',
    zoomRange: 'SZCI v3 · Drive / Walk / Bike',
    zoomBadge: 'SZCI v3',
    shortDescription: 'Offline turn-by-turn road routing (SZCI v3) for driving, walking, and cycling via per-state Zstd archives plus optional CONUS us_highways arterial backbone.',
    contains: [
      'Contracted SZCI v3 road graph supporting drive, walk, and bike turn-by-turn navigation',
      'Per-state Zstd archives (nosignal_routing_us_<state>_*.zim) with street & intersection search',
      'Optional CONUS us_highways arterial backbone for seamless multi-state highway routing',
      'Strictly license-isolated ODbL 1.0 routing pack pairing cleanly with vector-only StreetZIM',
    ],
    bestFor: ['Turn-by-Turn Driving', 'Overland Approaches', 'Multi-State Highways', 'Bike & Walk Routing'],
    sourceData: 'OpenStreetMap Road Graph via SZCI v3 (Isolated ODbL 1.0)',
    licenseBadge: 'ODbL 1.0',
    stackOrder: 56,
    requiresLayers: [],
    previewAsset: './assets/layers/05-streetzim-vectors.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    baseBPerKm2: 680,
    fixedBytes: 2_500_000,
    fullRegionBytes: 280_000_000,
    packPattern: 'nosignal_routing_us_<state|highways>_*.zim',
  },
  {
    id: 'addresses',
    name: 'Offline Street Addresses (Overture)',
    shortName: 'Street Addresses',
    category: 'navigation',
    zoomRange: '51 States · <5 ms Shards',
    zoomBadge: 'Overture · CDLA',
    shortDescription: 'Per-state Overture Maps offline street address and ZIP5 postcode lookup (802 MB across all 51 US states) with < 5 ms adaptive prefix-sharded search and zero ODbL taint.',
    contains: [
      'All 51 US states in 802 MB total (nosignal_addresses_us_<state>_*.zim)',
      '< 5 ms offline street address & ZIP5 postcode lookup via adaptive 2/3-char prefix shards',
      'Pure CDLA-Permissive-2.0 Overture Maps dataset with zero ODbL or non-commercial taint',
    ],
    bestFor: ['Offline Address Search', 'ZIP5 Postcode Lookup', 'Turn-by-Turn Destinations', 'SAR / Dispatch'],
    sourceData: 'Overture Maps Foundation Addresses (CDLA-Permissive-2.0)',
    licenseBadge: 'CDLA-Permissive-2.0',
    stackOrder: 57,
    requiresLayers: [],
    previewAsset: './assets/layers/07-pois-gazetteer.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    baseBPerKm2: 220,
    fixedBytes: 1_200_000,
    fullRegionBytes: 92_000_000,
    packPattern: 'nosignal_addresses_us_<state>_*.zim',
  },
  {
    id: 'imagery',
    name: 'Satellite & NAIP Aerial Imagery',
    shortName: 'Satellite/NAIP',
    category: 'imagery',
    zoomRange: 'z12–z17 S2 / z18–19 NAIP',
    zoomBadge: 'z12–19 HVY',
    isUhd: true,
    shortDescription: 'Cloud-free Sentinel-2 satellite and sub-meter USGS NAIP aerial photography draped live over 3D LiDAR.',
    contains: [
      '10m EOX Sentinel-2 Cloudless (z12–z15) regional context',
      '0.6m–1.0m USGS NAIP orthoimagery (z16–z17/z19) for core rings',
      'Live opacity slider & hillshade blending over 3D terrain mesh',
    ],
    bestFor: ['Spotting Clearings', 'Scree & Snow Checks', 'Visual Recon'],
    sourceData: 'EOX Sentinel-2 Cloudless (CC-BY-NC-SA) + USGS NAIP (PD)',
    licenseBadge: 'CC-BY / PD',
    stackOrder: 40,
    requiresLayers: [],
    previewAsset: './assets/layers/08-imagery-satellite.webp',
    heavyOptional: true,
    canonicalPaceRings: ['P', 'A'],
    legacyCheckboxId: 'layer-imagery',
    baseBPerKm2: 650_000,
    z16BPerKm2: 240_000,
    fixedBytes: 240_000,
    fullRegionBytes: 6_200_000_000,
    packPattern: 'terrazim_imagery_<region>.zim',
  },
  {
    id: 'landcover',
    name: 'Land Cover (ESA WorldCover 10m)',
    shortName: 'Land Cover',
    category: 'imagery',
    zoomRange: 'z6–z13 · 10m 9-Class',
    zoomBadge: 'z6–z13 10m',
    shortDescription: 'Ultra-compact 10m woodland, granite rock, wetland, and snow/ice shading for archival 2D Topo sheets.',
    contains: [
      '4-bit indexed PNG tiles encoding 9 ESA WorldCover 2021 classes',
      'Drives USGS-style forest canopy green vs. open alpine granite',
      'Tiny storage footprint (~3 KB/km²; < 45 MB for an entire state)',
    ],
    bestFor: ['2D Topo Shading', 'Timberline Reading', 'Low-Storage Context'],
    sourceData: 'ESA WorldCover 2021 v200 10m',
    licenseBadge: 'CC-BY 4.0',
    stackOrder: 35,
    requiresLayers: [],
    previewAsset: './assets/layers/09-landcover-worldcover.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    baseBPerKm2: 3_100,
    fixedBytes: 95_000,
    fullRegionBytes: 42_000_000,
    packPattern: 'nosignal_landcover_<region>.zim',
  },
  {
    id: 'boundaries',
    name: 'Public Lands & Open Parcels',
    shortName: 'Public Lands',
    category: 'boundaries',
    zoomRange: 'z6–z19 · MVT Stewardship',
    zoomBadge: 'PAD-US · PD',
    shortDescription: 'Color-coded BLM, USFS, NPS, State, and Tribal/DoD stewardship boundaries with PII-stripped open parcels.',
    contains: [
      'BLM SMA, USGS PAD-US, USFS, NPS & State public land polygons',
      'Diagonal Tribal/DoD hatching + click-to-inspect acreage popups',
      'Strict PII stripping & mandatory "Not a legal survey" badge',
    ],
    bestFor: ['Dispersed Camping', 'Hunting Access', 'Boundary Respect'],
    sourceData: 'BLM SMA, USGS PAD-US, State Open Cadastral Portals',
    licenseBadge: 'US Gov PD',
    stackOrder: 50,
    requiresLayers: [],
    previewAsset: './assets/layers/10-boundaries-public-lands.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C'],
    baseBPerKm2: 850,
    fixedBytes: 120_000,
    fullRegionBytes: 78_000_000,
    packPattern: 'nosignal_lands_<region>.zim',
  },
  {
    id: 'marine_charts',
    name: 'MarineZIM NOAA ENC Charts',
    shortName: 'NOAA ENCs',
    category: 'marine',
    zoomRange: 'z6–z15 · Band 1–6 ENCs',
    zoomBadge: 'ENC · S-57',
    shortDescription: 'Offline NOAA S-57 Electronic Navigational Charts with shoal soundings, AtoNs, hazards, tides & Coast Pilot.',
    contains: [
      'Usage-band quilted ENC vectors (MLLW soundings, MHW clearances)',
      'Zero-drop wrecks, rocks, buoys, beacons & USCG Light List',
      'NOAA CO-OPS tide/current harmonics & WMM2025 (Non-SOLAS)',
    ],
    bestFor: ['Coastal Cruising', 'Anchoring & Passages', 'Offline Tides'],
    sourceData: 'NOAA S-57 ENCs, USCG Light List, NOAA CO-OPS (PD)',
    licenseBadge: 'US Gov PD',
    stackOrder: 65,
    requiresLayers: [],
    previewAsset: './assets/layers/11-marinezim-charts.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    legacyCheckboxId: 'layer-marine',
    baseBPerKm2: 1_800,
    fixedBytes: 550_000,
    fullRegionBytes: 112_000_000,
    packPattern: 'nosignal_marine_charts_<region>.zim',
  },
  {
    id: 'marine_bathy',
    name: 'MarineZIM HD Bathymetry',
    shortName: 'HD Bathymetry',
    category: 'marine',
    zoomRange: 'z0–z15 · GEBCO + BlueTopo',
    zoomBadge: 'Bathy z0–15',
    shortDescription: 'GPU-shaded seabed relief fusing GEBCO 2024 and NOAA BlueTopo with live depth-band ramps & 3D seabed.',
    contains: [
      'Tiered lossless WebP Terrain-RGB bathymetry (GEBCO + BlueTopo)',
      'Live GPU depth-band color ramps & auto-fit stretch shaders',
      'Interactive 3D seabed topography & vertical drop highlight',
    ],
    bestFor: ['Offshore Fishing', 'Dive Site Scouting', 'Reef Relief'],
    sourceData: 'GEBCO 2024 + NOAA BlueTopo (Public Domain)',
    licenseBadge: 'US Gov PD',
    stackOrder: 25,
    requiresLayers: [],
    previewAsset: './assets/layers/12-marinezim-bathy-uhd.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C'],
    legacyCheckboxId: 'layer-marine',
    baseBPerKm2: 18_500,
    fixedBytes: 420_000,
    fullRegionBytes: 280_000_000,
    packPattern: 'nosignal_marine_bathy_<region>.zim',
  },
  {
    id: 'marine_s102_uhd',
    name: 'Marine S-102 UHD (z16–z17)',
    shortName: 'S-102 UHD',
    category: 'marine',
    zoomRange: 'z16–z17 · Sub-Meter Reefs',
    zoomBadge: 'S-102 UHD',
    isUhd: true,
    shortDescription: 'Sub-meter NOAA S-102 HDF5 high-definition seabed overlay exposing coral spurs, ledges, and wrecks.',
    contains: [
      'NOAA S-102 Ed. 3.0.0 high-definition bathymetry at z16–z17',
      'Pinpoints shipwreck hulls, reef spurs, grooves & channel drops',
      'Requires MarineZIM HD Bathymetry base layer (Non-SOLAS)',
    ],
    bestFor: ['Wreck Diving', 'Reef Fishing', 'Inlet Scouting'],
    sourceData: 'NOAA S-102 Ed. 3.0.0 HDF5 Bathymetry (PD)',
    licenseBadge: 'US Gov PD',
    stackOrder: 32,
    requiresLayers: ['marine_bathy'],
    previewAsset: './assets/layers/12-marinezim-bathy-uhd.webp',
    heavyOptional: true,
    canonicalPaceRings: ['P'],
    legacyCheckboxId: 'layer-marine-uhd',
    baseBPerKm2: 720_000,
    z16BPerKm2: 165_000,
    fixedBytes: 180_000,
    fullRegionBytes: 1_850_000_000,
    packPattern: 'marinezim_s102_uhd_<slug>.zim',
  },
  {
    id: 'ham',
    name: 'HamZIM Repeaters & Callsigns',
    shortName: 'HamZIM Radio',
    category: 'rf',
    zoomRange: 'z4–z16 · SQLite + Fresnel',
    zoomBadge: 'HAM · RF',
    shortDescription: 'Offline amateur radio & EmComm pack with SOTA/POTA, Winlink RMS, HIFLD towers, and FCC/ISED callsigns.',
    contains: [
      'SOTA summits, POTA parks, Winlink RMS gateways & HIFLD towers',
      'Prefix-sharded FCC ULS & ISED Canada offline callsign lookup',
      'Maidenhead grid, NCDXF beacons & CISA NIFOG EmComm reference',
    ],
    bestFor: ['SOTA / POTA', 'EmComm VHF/UHF', 'Meshtastic Relay Siting'],
    sourceData: 'SOTA, POTA, Winlink, HIFLD, FCC ULS, ISED Canada',
    licenseBadge: 'Open Gov',
    stackOrder: 80,
    requiresLayers: [],
    previewAsset: './assets/layers/13-hamzim-rf-workbench.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    legacyCheckboxId: 'layer-ham',
    baseBPerKm2: 95,
    fixedBytes: 6_200_000,
    fullRegionBytes: 28_000_000,
    packPattern: 'ham_{live,callsigns}_<region>.zim',
  },
  {
    id: 'rf_clutter',
    name: 'RF Clutter Attenuation (ITU-R P.833)',
    shortName: 'RF Clutter',
    category: 'rf',
    zoomRange: 'z6–z13 · 4-bit Canopy Loss',
    zoomBadge: 'ITU-R P.833',
    shortDescription: '4-bit vegetation & urban clutter grid powering accurate VHF/UHF/LoRa foliage signal-loss math.',
    contains: [
      '4-bit ITU-R P.833 canopy height & urban clutter attenuation tiles',
      'Feeds WebGL2 3D Fresnel zone & 360° RF viewshed propagation',
      'Ultra-compact regional pack pairing seamlessly with 1m LiDAR',
    ],
    bestFor: ['Meshtastic Links', 'VHF/UHF Viewsheds', 'SAR Comms Plans'],
    sourceData: 'ESA WorldCover 10m derived ITU-R P.833 Clutter',
    licenseBadge: 'CC-BY 4.0',
    stackOrder: 36,
    requiresLayers: ['terrain_base'],
    previewAsset: './assets/layers/09-landcover-worldcover.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C'],
    baseBPerKm2: 3_400,
    fixedBytes: 85_000,
    fullRegionBytes: 38_000_000,
    packPattern: 'rf_clutter_<region>.zim',
  },
  {
    id: 'ui_pack',
    name: 'Field UI Profile Packs (< 2 MB)',
    shortName: 'UI Profiles',
    category: 'ui',
    zoomRange: 'Topo 2D · TrailRig · RidgeLine',
    zoomBadge: '< 2 MB UI',
    shortDescription: 'Swappable archival 2D Topo, TrailRig Overland, RidgeLine Avalanche & HAM OLED interfaces with 0 B map duplication.',
    contains: [
      'Topo 2D Field Sheet (387 KB): live contours, MGRS & declination',
      'TrailRig Overland (391 KB): 56px gloved OLED Red + inclinometer',
      'RidgeLine Backcountry (391 KB): 5-band avalanche slope heatmap',
    ],
    bestFor: ['2D Paper Topo', 'Dash-Mount 4×4', 'Ski Mountaineering'],
    sourceData: 'NoSignalMaps openmapzim.ui-profile.v1 (Apache-2.0)',
    licenseBadge: 'Apache-2.0',
    stackOrder: 95,
    requiresLayers: [],
    previewAsset: './assets/layers/15-ui-profile-topo-2d.webp',
    heavyOptional: false,
    canonicalPaceRings: ['P', 'A', 'C', 'E'],
    baseBPerKm2: 0,
    fixedBytes: 1_170_000,
    fullRegionBytes: 1_170_000,
    packPattern: 'nosignal_ui_{topo,trailrig,ridgeline}.zim',
  },
];

export const UI_PROFILE_EXTRA_PREVIEWS = [
  { id: 'topo', label: 'Topo 2D Sheet', asset: './assets/layers/15-ui-profile-topo-2d.webp' },
  { id: 'trailrig', label: 'TrailRig Overland', asset: './assets/layers/16-ui-profile-trailrig-overland.webp' },
  { id: 'ridgeline', label: 'RidgeLine Alpine', asset: './assets/layers/17-ui-profile-ridgeline-backcountry.webp' },
  { id: 'fieldnotes', label: 'FieldNotes Tracks', asset: './assets/layers/14-fieldnotes-personal-tracks.webp' },
] as const;

export const LAYER_BY_ID: Readonly<Record<StoreLayerId, LayerStoreDescriptor>> = Object.fromEntries(
  LAYER_STORE_CATALOG.map((l) => [l.id, l]),
) as Record<StoreLayerId, LayerStoreDescriptor>;

export function filterLayerStoreCatalog(
  query: string,
  category: LayerCategoryId = 'all',
): LayerStoreDescriptor[] {
  const q = query.trim().toLowerCase();
  return LAYER_STORE_CATALOG.filter((l) => {
    if (category !== 'all' && l.category !== category) return false;
    if (!q) return true;
    return (
      l.id.toLowerCase().includes(q) ||
      l.name.toLowerCase().includes(q) ||
      l.shortName.toLowerCase().includes(q) ||
      l.shortDescription.toLowerCase().includes(q) ||
      l.zoomRange.toLowerCase().includes(q) ||
      l.zoomBadge.toLowerCase().includes(q) ||
      l.sourceData.toLowerCase().includes(q) ||
      l.licenseBadge.toLowerCase().includes(q) ||
      l.packPattern.toLowerCase().includes(q) ||
      l.bestFor.some((b) => b.toLowerCase().includes(q)) ||
      l.contains.some((c) => c.toLowerCase().includes(q))
    );
  });
}

export interface CartLayerSelection {
  layerId: StoreLayerId;
  maxZoomOverride?: number;
  /** For UHD/Imagery in Current View: clamp UHD to center 1 mi radius */
  clampCenter1Mi?: boolean;
  paceRings?: PaceRingId[];
}

export interface AreaScopeInput {
  mode: AreaScopeMode;
  /** Current map viewport [w, s, e, n] */
  viewBbox: [number, number, number, number];
  /** Optional +2 mi (3.22 km) buffer around Current View */
  viewBufferMi: number;
  /** Active PACE pins */
  pacePins: Array<{ lat: number; lon: number; label?: string }>;
  /** Enabled PACE rings and radii in miles */
  paceRings: Array<{ id: PaceRingId; radiusMi: number; enabled: boolean }>;
  /** Whether 1m LiDAR extends to 25 mi C-ring */
  paceWideLidar: boolean;
  /** Active custom polygon vertices [lon, lat][] */
  polygonVertices: Array<[number, number]>;
  /** Polygon area in km² */
  polygonAreaKm2: number;
  /** Selected region ID for full_region mode */
  regionId: string;
}

export interface LayerEstimateRow {
  layerId: StoreLayerId;
  name: string;
  zoomBadge: string;
  estimatedBytes: number;
  fullRegionBytes: number;
  exact: boolean;
  source: 'zim_idx_exact' | 'analytical_calibrated';
  heavyOptional: boolean;
  scopeSummary: string;
  warnings: string[];
}

export interface AreaWarningBanner {
  code: 'uhd_zoom_explosion' | 'current_view_too_wide' | 'fat32_single_file_risk' | 'missing_dependency';
  severity: 'warning' | 'critical';
  layerId?: StoreLayerId;
  message: string;
  suggestedActions: string[];
}

export interface UnifiedAreaEstimate {
  mode: AreaScopeMode;
  areaKm2: number;
  viewportWidthKm: number;
  viewportHeightKm: number;
  bufferKm: number;
  layerRows: LayerEstimateRow[];
  totalBytes: number;
  bundleViewerBytes: number;
  dedupSavedBytes: number;
  dedupOverlapPct: number;
  fullRegionTotalBytes: number;
  savingsVsFullRegionPct: number;
  maxSingleLayerBytes: number;
  warnings: AreaWarningBanner[];
  source: 'api_exact' | 'local_calibrated';
}

export interface BridgeStorageInfo {
  availableBytes: number;
  totalBytes: number;
  safeReserveBytes: number;
  isFat32: boolean;
  maxSingleFileBytes: number;
  volumeLabel: string;
  source?: string;
}

export interface BridgeNetworkStatus {
  connectionType: 'wifi' | 'cellular' | 'ethernet' | 'none' | 'unknown';
  isExpensive: boolean;
  isConstrained: boolean;
  isMetered: boolean;
  connected?: boolean;
  downlinkMbps?: number;
}

export interface CapacityVerdict {
  status: 'ok' | 'low_space' | 'blocked';
  requiredFootprintBytes: number;
  availableBytes: number;
  safeAvailableBytes: number;
  usagePct: number;
  fat32Blocked: boolean;
  fat32OffendingLayer?: StoreLayerId;
  headline: string;
  detail: string;
}

export interface NetworkGuardrailVerdict {
  tier: 0 | 1 | 2;
  isLanExempt: boolean;
  isCellularOrMetered: boolean;
  headline: string;
  detail: string;
  etaText: string;
  /** Partition for Smart Split Wi-Fi Queue */
  essentialItems: LayerEstimateRow[];
  essentialBytes: number;
  heavyWifiItems: LayerEstimateRow[];
  heavyWifiBytes: number;
  canSmartSplit: boolean;
}

export function formatBytesHuman(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb >= 100 ? Math.round(kb) : kb.toFixed(1)} KB`;
  const mb = kb / 1024;
  if (mb < 1024) return `${mb >= 100 ? Math.round(mb) : mb.toFixed(1)} MB`;
  const gb = mb / 1024;
  return `${gb >= 10 ? gb.toFixed(1) : gb.toFixed(2)} GB`;
}

export function computeBboxDimensionsKm(
  bbox: [number, number, number, number],
  bufferKm = 0,
): { widthKm: number; heightKm: number; areaKm2: number; meanLat: number } {
  const [w, s, e, n] = bbox;
  const meanLat = Math.max(-80, Math.min(80, (s + n) * 0.5));
  const cosLat = Math.max(0.15, Math.cos((meanLat * Math.PI) / 180));
  const rawW = Math.max(0.2, Math.abs(e - w) * 111.32 * cosLat);
  const rawH = Math.max(0.2, Math.abs(n - s) * 110.574);
  const widthKm = rawW + bufferKm * 2;
  const heightKm = rawH + bufferKm * 2;
  return {
    widthKm,
    heightKm,
    areaKm2: widthKm * heightKm,
    meanLat,
  };
}

function latScale(meanLat: number): number {
  const cos38 = Math.cos((38 * Math.PI) / 180);
  const cosLat = Math.max(0.2, Math.cos((Math.min(78, Math.abs(meanLat)) * Math.PI) / 180));
  return cos38 / cosLat;
}

function estimateSingleLayerPaceBytes(
  desc: LayerStoreDescriptor,
  sel: CartLayerSelection,
  input: AreaScopeInput,
  meanLat: number,
): { bytes: number; scopeSummary: string } {
  if (desc.baseBPerKm2 === 0) {
    return { bytes: desc.fixedBytes ?? 0, scopeSummary: 'Global / Fixed pack' };
  }
  const pins = Math.max(1, input.pacePins.length);
  const enabledRings = input.paceRings.filter((r) => r.enabled).sort((a, b) => a.radiusMi - b.radiusMi);
  const activeSet = new Set<PaceRingId>(sel.paceRings && sel.paceRings.length > 0 ? sel.paceRings : desc.canonicalPaceRings);
  const scale = latScale(meanLat);
  const effectiveDensity =
    sel.maxZoomOverride && sel.maxZoomOverride <= 16 && desc.z16BPerKm2
      ? desc.z16BPerKm2
      : desc.baseBPerKm2;

  const ringAreasKm2: Record<PaceRingId, number> = { P: 0, A: 0, C: 0, E: 0 };
  let prevR = 0;
  for (const ring of enabledRings) {
    const rKm = ring.radiusMi * 1.60934;
    const prevKm = prevR * 1.60934;
    ringAreasKm2[ring.id] = Math.max(0, Math.PI * (rKm * rKm - prevKm * prevKm));
    prevR = ring.radiusMi;
  }

  // Multi-pin overlap dedup: 1 pin=1.0, 2 pins=1.78, 3 pins=2.45, 4 pins=3.05
  const pinFactor = pins === 1 ? 1.0 : pins === 2 ? 1.78 : pins === 3 ? 2.45 : 3.05;
  let bytes = desc.fixedBytes ?? 0;
  const usedRings: PaceRingId[] = [];

  for (const ring of enabledRings) {
    const areaKm2 = ringAreasKm2[ring.id];
    if (areaKm2 <= 0) continue;

    if (desc.id === 'terrain_lidar') {
      const lidarAllowed = ring.id === 'P' || ring.id === 'A' || (ring.id === 'C' && input.paceWideLidar);
      if (!lidarAllowed) continue;
      bytes += areaKm2 * effectiveDensity * scale * (ring.id === 'C' ? 0.55 : 0.85);
      usedRings.push(ring.id);
      continue;
    }

    if (desc.id === 'terrain_uhd' || desc.id === 'marine_s102_uhd') {
      if (!activeSet.has(ring.id)) continue;
      bytes += areaKm2 * effectiveDensity * scale * (ring.id === 'P' ? 0.95 : ring.id === 'A' ? 0.88 : 0.72);
      usedRings.push(ring.id);
      continue;
    }

    if (desc.id === 'imagery') {
      if (!activeSet.has(ring.id) && ring.id !== 'C') continue;
      const mult = ring.id === 'P' ? 1.15 : ring.id === 'A' ? 0.65 : ring.id === 'C' ? 0.022 : 0;
      if (mult > 0) {
        bytes += areaKm2 * effectiveDensity * scale * mult;
        usedRings.push(ring.id);
      }
      continue;
    }

    if (desc.id === 'terrain_base') {
      const mult = ring.id === 'E' ? 0.045 : 1.0;
      bytes += areaKm2 * effectiveDensity * scale * mult;
      usedRings.push(ring.id);
      continue;
    }

    if (desc.id === 'streetzim') {
      const mult = ring.id === 'E' ? 0.08 : 0.65;
      bytes += areaKm2 * effectiveDensity * scale * mult;
      usedRings.push(ring.id);
      continue;
    }

    if (desc.id === 'routing') {
      if (!activeSet.has(ring.id)) continue;
      const mult = ring.id === 'E' ? 0.18 : 0.75;
      bytes += areaKm2 * effectiveDensity * scale * mult;
      usedRings.push(ring.id);
      continue;
    }

    if (desc.id === 'addresses') {
      if (!activeSet.has(ring.id)) continue;
      const mult = ring.id === 'E' ? 0.15 : 0.75;
      bytes += areaKm2 * effectiveDensity * scale * mult;
      usedRings.push(ring.id);
      continue;
    }

    if (!activeSet.has(ring.id)) continue;
    const mult = ring.id === 'E' ? 0.25 : 0.9;
    bytes += areaKm2 * effectiveDensity * scale * mult;
    usedRings.push(ring.id);
  }

  bytes *= pinFactor;
  const ringText = usedRings.length > 0 ? usedRings.join('+') : 'P';
  const zoomNote = sel.maxZoomOverride ? ` · z≤${sel.maxZoomOverride}` : '';
  return {
    bytes: Math.round(bytes),
    scopeSummary: `PACE ${ringText} (${pins} pin${pins === 1 ? '' : 's'})${zoomNote}`,
  };
}

function estimateSingleLayerUniformAreaBytes(
  desc: LayerStoreDescriptor,
  sel: CartLayerSelection,
  areaKm2: number,
  meanLat: number,
  modeLabel: string,
): { bytes: number; scopeSummary: string } {
  if (desc.baseBPerKm2 === 0) {
    return { bytes: desc.fixedBytes ?? 0, scopeSummary: 'Fixed pack' };
  }
  const scale = latScale(meanLat);
  const effectiveAreaKm2 =
    sel.clampCenter1Mi && (desc.id === 'terrain_uhd' || desc.id === 'marine_s102_uhd' || desc.id === 'imagery')
      ? Math.min(areaKm2, 8.14) // π * (1.609 km)^2
      : areaKm2;
  const effectiveDensity =
    sel.maxZoomOverride && sel.maxZoomOverride <= 16 && desc.z16BPerKm2
      ? desc.z16BPerKm2
      : desc.baseBPerKm2;

  const bytes = Math.round((desc.fixedBytes ?? 0) + effectiveAreaKm2 * effectiveDensity * scale);
  if (sel.clampCenter1Mi && effectiveAreaKm2 < areaKm2) {
    return {
      bytes,
      scopeSummary: `Clamped center 1 mi (8.1 km²)`,
    };
  }
  const zoomNote = sel.maxZoomOverride ? ` · z≤${sel.maxZoomOverride}` : '';
  return {
    bytes,
    scopeSummary: `${modeLabel} (${areaKm2 < 10 ? areaKm2.toFixed(1) : Math.round(areaKm2).toLocaleString()} km²)${zoomNote}`,
  };
}

export function estimateCartForArea(
  cart: readonly CartLayerSelection[],
  input: AreaScopeInput,
  options: { bundleViewer: boolean; includeAlerts?: boolean } = { bundleViewer: true },
): UnifiedAreaEstimate {
  const bufferKm = input.mode === 'current_view' ? input.viewBufferMi * 1.60934 : 0;
  const viewDims = computeBboxDimensionsKm(input.viewBbox, bufferKm);
  const region = FULL_REGION_OPTIONS.find((r) => r.id === input.regionId) ?? FULL_REGION_OPTIONS[0];

  const enabledRings = input.paceRings.filter((r) => r.enabled);
  const outerMi = enabledRings.length > 0 ? Math.max(...enabledRings.map((r) => r.radiusMi)) : 25;
  const paceAreaKm2 = Math.PI * (outerMi * 1.60934) ** 2 * Math.max(1, input.pacePins.length);
  const polyAreaKm2 = Math.max(12, input.polygonAreaKm2 || 145);

  let areaKm2 = viewDims.areaKm2;
  if (input.mode === 'pace') areaKm2 = paceAreaKm2;
  else if (input.mode === 'polygon') areaKm2 = polyAreaKm2;
  else if (input.mode === 'pace_polygon') areaKm2 = paceAreaKm2 + polyAreaKm2 * 0.82;
  else if (input.mode === 'full_region') areaKm2 = region.areaKm2;

  const warnings: AreaWarningBanner[] = [];
  const selectedIds = new Set(cart.map((c) => c.layerId));
  let dedupSavedBytes = 0;
  let dedupOverlapPct = 0;

  const layerRows: LayerEstimateRow[] = cart.map((sel) => {
    const desc = LAYER_BY_ID[sel.layerId];
    const fullBytes = Math.round(
      desc.id === 'basemap' || desc.id === 'ui_pack'
        ? desc.fullRegionBytes
        : desc.fullRegionBytes * region.scaleFactor,
    );
    const rowWarnings: string[] = [];

    // Dependency check
    for (const req of desc.requiresLayers) {
      if (!selectedIds.has(req)) {
        const reqDesc = LAYER_BY_ID[req];
        rowWarnings.push(`Needs ${reqDesc.shortName}`);
        warnings.push({
          code: 'missing_dependency',
          severity: 'warning',
          layerId: desc.id,
          message: `${desc.shortName} requires ${reqDesc.shortName} so map stays visible below high zoom.`,
          suggestedActions: [`Add ${reqDesc.shortName}`],
        });
      }
    }

    let bytes = 0;
    let scopeSummary = '';

    if (input.mode === 'full_region') {
      bytes = fullBytes;
      scopeSummary = `Full ${region.name} .zim`;
    } else if (input.mode === 'current_view') {
      const res = estimateSingleLayerUniformAreaBytes(desc, sel, viewDims.areaKm2, viewDims.meanLat, 'View');
      bytes = res.bytes;
      scopeSummary = res.scopeSummary;
    } else if (input.mode === 'pace') {
      const res = estimateSingleLayerPaceBytes(desc, sel, input, viewDims.meanLat);
      bytes = res.bytes;
      scopeSummary = res.scopeSummary;
    } else if (input.mode === 'polygon') {
      const res = estimateSingleLayerUniformAreaBytes(desc, sel, polyAreaKm2, viewDims.meanLat, 'Polygon');
      bytes = res.bytes;
      scopeSummary = res.scopeSummary;
    } else {
      // pace_polygon: union PACE + Polygon with realistic overlap dedup (18–28%)
      const paceRes = estimateSingleLayerPaceBytes(desc, sel, input, viewDims.meanLat);
      const polyRes = estimateSingleLayerUniformAreaBytes(desc, sel, polyAreaKm2, viewDims.meanLat, 'Poly');
      const rawSum = desc.baseBPerKm2 === 0 ? paceRes.bytes : paceRes.bytes + polyRes.bytes;
      const overlapFrac = desc.baseBPerKm2 === 0 ? 0 : 0.22;
      const overlap = Math.round(Math.min(paceRes.bytes, polyRes.bytes) * overlapFrac + rawSum * (overlapFrac * 0.35));
      dedupSavedBytes += overlap;
      bytes = Math.max(desc.fixedBytes ?? 0, rawSum - overlap);
      scopeSummary = desc.baseBPerKm2 === 0 ? 'Shared once (deduped)' : `PACE ∪ Polygon (-${Math.round((overlap / Math.max(1, rawSum)) * 100)}% dedup)`;
    }

    // UHD / Wide-area warnings
    if (
      (desc.id === 'terrain_uhd' || desc.id === 'marine_s102_uhd' || desc.id === 'imagery') &&
      !sel.clampCenter1Mi
    ) {
      if (input.mode === 'current_view' && viewDims.areaKm2 > CURRENT_VIEW_UHD_GUARD_KM2) {
        rowWarnings.push(`Wide view (${Math.round(viewDims.areaKm2).toLocaleString()} km²)`);
      } else if (input.mode === 'polygon' && polyAreaKm2 > CURRENT_VIEW_UHD_GUARD_KM2) {
        rowWarnings.push(`Large polygon (${Math.round(polyAreaKm2).toLocaleString()} km²)`);
      } else if (bytes > 500 * 1024 * 1024) {
        rowWarnings.push('Large UHD slice');
      }
    }

    if (bytes > FAT32_MAX_SINGLE_FILE_BYTES) {
      rowWarnings.push('Exceeds 4 GiB FAT32');
      warnings.push({
        code: 'fat32_single_file_risk',
        severity: 'critical',
        layerId: desc.id,
        message: `${desc.name} (${formatBytesHuman(bytes)}) exceeds the 4 GiB FAT32 single-file cap. Use exFAT/internal storage or slice a smaller area.`,
        suggestedActions: ['Switch to PACE Rings', 'Use Internal / exFAT'],
      });
    }

    return {
      layerId: desc.id,
      name: desc.name,
      zoomBadge: desc.zoomBadge,
      estimatedBytes: bytes,
      fullRegionBytes: fullBytes,
      exact: false,
      source: 'analytical_calibrated',
      heavyOptional: desc.heavyOptional,
      scopeSummary,
      warnings: rowWarnings,
    };
  });

  // Aggregate Current View Zoom-Out UHD Guard
  const hasUnclampedUhd = cart.some(
    (c) =>
      (c.layerId === 'terrain_uhd' || c.layerId === 'marine_s102_uhd' || c.layerId === 'imagery') &&
      !c.clampCenter1Mi,
  );
  if (input.mode === 'current_view' && viewDims.areaKm2 > CURRENT_VIEW_UHD_GUARD_KM2 && hasUnclampedUhd) {
    warnings.unshift({
      code: 'current_view_too_wide',
      severity: 'critical',
      message: `Current view covers ${Math.round(viewDims.areaKm2).toLocaleString()} km² with UHD / NAIP in cart — z16–17 tiles expand 4× per zoom level.`,
      suggestedActions: ['Clamp UHD to center 1 mi', 'Switch to PACE', 'Zoom In'],
    });
  } else if (input.mode === 'polygon' && polyAreaKm2 > CURRENT_VIEW_UHD_GUARD_KM2 && hasUnclampedUhd) {
    warnings.unshift({
      code: 'uhd_zoom_explosion',
      severity: 'warning',
      message: `Polygon covers ${Math.round(polyAreaKm2).toLocaleString()} km² with UHD / NAIP enabled — consider clamping UHD to 1 mi core or switching to PACE concentric rings.`,
      suggestedActions: ['Clamp UHD to center 1 mi', 'Switch to PACE'],
    });
  }

  const bundleViewerBytes = options.bundleViewer ? 1_320_000 : 0;
  const alertsBytes = options.includeAlerts ? 280_000 : 0;
  const rawLayerTotal = layerRows.reduce((acc, r) => acc + r.estimatedBytes, 0);
  const totalBytes = rawLayerTotal + bundleViewerBytes + alertsBytes;
  const fullRegionTotalBytes = layerRows.reduce((acc, r) => acc + r.fullRegionBytes, 0) + bundleViewerBytes;
  const maxSingleLayerBytes = layerRows.reduce((m, r) => Math.max(m, r.estimatedBytes), 0);
  const savingsVsFullRegionPct =
    fullRegionTotalBytes > 0
      ? Math.max(0, Math.min(99.9, ((fullRegionTotalBytes - totalBytes) / fullRegionTotalBytes) * 100))
      : 0;
  if (input.mode === 'pace_polygon' && rawLayerTotal + dedupSavedBytes > 0) {
    dedupOverlapPct = Math.round((dedupSavedBytes / (rawLayerTotal + dedupSavedBytes)) * 100);
  }

  return {
    mode: input.mode,
    areaKm2,
    viewportWidthKm: viewDims.widthKm,
    viewportHeightKm: viewDims.heightKm,
    bufferKm,
    layerRows,
    totalBytes,
    bundleViewerBytes,
    dedupSavedBytes,
    dedupOverlapPct,
    fullRegionTotalBytes,
    savingsVsFullRegionPct,
    maxSingleLayerBytes,
    warnings,
    source: 'local_calibrated',
  };
}

export function evaluateCapacityVerdict(
  est: UnifiedAreaEstimate,
  storage: BridgeStorageInfo,
): CapacityVerdict {
  const requiredFootprintBytes = Math.round(est.totalBytes * 1.1);
  const avail = Math.max(0, storage.availableBytes);
  const reserve = Math.max(0, storage.safeReserveBytes);
  const safeAvailableBytes = Math.max(0, avail - reserve);
  const usagePct = avail > 0 ? Math.min(100, Math.round((requiredFootprintBytes / avail) * 100)) : 100;

  const fat32Row = storage.isFat32
    ? est.layerRows.find((r) => r.estimatedBytes > storage.maxSingleFileBytes)
    : undefined;
  const fat32Blocked = Boolean(fat32Row);

  if (fat32Blocked && fat32Row) {
    return {
      status: 'blocked',
      requiredFootprintBytes,
      availableBytes: avail,
      safeAvailableBytes,
      usagePct,
      fat32Blocked: true,
      fat32OffendingLayer: fat32Row.layerId,
      headline: `Blocked: FAT32 4 GiB single-file limit`,
      detail: `${fat32Row.name} (${formatBytesHuman(fat32Row.estimatedBytes)}) exceeds ${storage.volumeLabel}'s 4 GiB FAT32 cap. Format exFAT, use internal storage, or switch to PACE slicing.`,
    };
  }

  const hardFloor = Math.max(0, avail - 200 * 1024 * 1024);
  if (requiredFootprintBytes > hardFloor) {
    const deficit = Math.max(0, requiredFootprintBytes - hardFloor);
    return {
      status: 'blocked',
      requiredFootprintBytes,
      availableBytes: avail,
      safeAvailableBytes,
      usagePct: 100,
      fat32Blocked: false,
      headline: `Insufficient space on ${storage.volumeLabel}`,
      detail: `Needs ${formatBytesHuman(requiredFootprintBytes)} (incl. 10% slice headroom), but only ${formatBytesHuman(avail)} free. Free ${formatBytesHuman(deficit)} or drop heavy layers.`,
    };
  }

  if (requiredFootprintBytes > safeAvailableBytes) {
    return {
      status: 'low_space',
      requiredFootprintBytes,
      availableBytes: avail,
      safeAvailableBytes,
      usagePct,
      fat32Blocked: false,
      headline: `Tight storage (${formatBytesHuman(avail - requiredFootprintBytes)} left after download)`,
      detail: `Dips into ${formatBytesHuman(reserve)} OS safety reserve on ${storage.volumeLabel}. Consider trimming UHD or Satellite.`,
    };
  }

  return {
    status: 'ok',
    requiredFootprintBytes,
    availableBytes: avail,
    safeAvailableBytes,
    usagePct,
    fat32Blocked: false,
    headline: `Fits comfortably on ${storage.volumeLabel}`,
    detail: `${formatBytesHuman(requiredFootprintBytes)} needed · leaves ${formatBytesHuman(Math.max(0, avail - requiredFootprintBytes))} free.`,
  };
}

export function isLanOrLocalServerUrl(url: string): boolean {
  try {
    const u = new URL(url);
    let h = u.hostname.toLowerCase();
    if (h.startsWith('[') && h.endsWith(']') && h.length >= 2) {
      h = h.slice(1, -1);
    }
    const pct = h.indexOf('%');
    if (pct >= 0) {
      h = h.slice(0, pct);
    }
    if (
      h === 'localhost' ||
      h === '127.0.0.1' ||
      h === '::1' ||
      h === '::ffff:127.0.0.1' ||
      h.endsWith('.local') ||
      h.endsWith('.lan') ||
      h.endsWith('.home.arpa') ||
      h.startsWith('192.168.') ||
      h.startsWith('10.') ||
      /^172\.(1[6-9]|2\d|3[01])\./.test(h)
    ) {
      return true;
    }
    if (h.includes(':')) {
      if (/^(fc|fd)[0-9a-f]{0,2}:/.test(h) || /^fe[89ab][0-9a-f]:/.test(h)) {
        return true;
      }
      if (h.startsWith('::ffff:')) {
        const mapped = h.slice('::ffff:'.length);
        return mapped.startsWith('192.168.') || mapped.startsWith('10.') || /^172\.(1[6-9]|2\d|3[01])\./.test(mapped);
      }
    }
    return false;
  } catch {
    return false;
  }
}

export function evaluateNetworkGuardrail(
  est: UnifiedAreaEstimate,
  net: BridgeNetworkStatus,
  serverUrl: string,
): NetworkGuardrailVerdict {
  const isLanExempt = isLanOrLocalServerUrl(serverUrl) && net.connectionType !== 'cellular';
  const isCellularOrMetered = !isLanExempt && (net.connectionType === 'cellular' || net.isMetered || net.isExpensive);

  const essentialItems = est.layerRows.filter((r) => !r.heavyOptional);
  const heavyWifiItems = est.layerRows.filter((r) => r.heavyOptional);
  const essentialBytes = essentialItems.reduce((a, r) => a + r.estimatedBytes, 0) + est.bundleViewerBytes;
  const heavyWifiBytes = heavyWifiItems.reduce((a, r) => a + r.estimatedBytes, 0);
  const canSmartSplit = essentialItems.length > 0 && heavyWifiItems.length > 0;

  const mbps = net.downlinkMbps && net.downlinkMbps > 0 ? net.downlinkMbps : net.connectionType === 'cellular' ? 14 : 65;
  const etaSec = Math.max(3, Math.round((est.totalBytes * 8) / (mbps * 1_000_000)));
  const etaText = etaSec < 60 ? `~${etaSec}s` : `~${Math.ceil(etaSec / 60)} min`;

  if (net.connectionType === 'none') {
    return {
      tier: 2,
      isLanExempt: false,
      isCellularOrMetered: true,
      headline: 'Offline — No Active Network',
      detail: 'Queue this cart for automatic Wi-Fi sync once you reach home Wi-Fi or a local NoSignalMesh node.',
      etaText: 'Paused until Wi-Fi',
      essentialItems,
      essentialBytes,
      heavyWifiItems,
      heavyWifiBytes,
      canSmartSplit,
    };
  }

  if (isCellularOrMetered && (est.totalBytes > CELLULAR_TIER2_BYTES || (net.isConstrained && est.totalBytes > LOW_DATA_TIER2_BYTES))) {
    const reason = net.isConstrained
      ? 'Low Data Mode active on metered connection'
      : `Metered ${net.connectionType === 'cellular' ? 'Cellular (5G/LTE)' : 'Hotspot'} · exceeds 250 MB guardrail`;
    return {
      tier: 2,
      isLanExempt: false,
      isCellularOrMetered: true,
      headline: `Cellular Guardrail: ${formatBytesHuman(est.totalBytes)}`,
      detail: `${reason} (${etaText} @ ~${Math.round(mbps)} Mbps). Use Smart Split to get essentials now and defer heavy UHD/Satellite to Wi-Fi.`,
      etaText,
      essentialItems,
      essentialBytes,
      heavyWifiItems,
      heavyWifiBytes,
      canSmartSplit,
    };
  }

  if (isCellularOrMetered && est.totalBytes >= CELLULAR_TIER1_BYTES) {
    return {
      tier: 1,
      isLanExempt: false,
      isCellularOrMetered: true,
      headline: `On Cellular / Metered (${formatBytesHuman(est.totalBytes)})`,
      detail: `Estimated ${etaText} over cellular. Toggle "Wait for Wi-Fi" or split heavy layers to conserve carrier data.`,
      etaText,
      essentialItems,
      essentialBytes,
      heavyWifiItems,
      heavyWifiBytes,
      canSmartSplit,
    };
  }

  if (!isCellularOrMetered && est.totalBytes > WIFI_LARGE_ADVISORY_BYTES) {
    return {
      tier: 2,
      isLanExempt,
      isCellularOrMetered: false,
      headline: `Large Download Advisory (${formatBytesHuman(est.totalBytes)})`,
      detail: `Exceeds 2 GB on Wi-Fi (${etaText}). Keep charger connected or slice smaller PACE rings.`,
      etaText,
      essentialItems,
      essentialBytes,
      heavyWifiItems,
      heavyWifiBytes,
      canSmartSplit,
    };
  }

  return {
    tier: 0,
    isLanExempt,
    isCellularOrMetered,
    headline: isLanExempt
      ? `Local LAN / Mesh (${formatBytesHuman(est.totalBytes)})`
      : isCellularOrMetered
        ? `Cellular OK · Lightweight (${formatBytesHuman(est.totalBytes)})`
        : `Wi-Fi Unmetered (${formatBytesHuman(est.totalBytes)})`,
    detail: isLanExempt
      ? 'Zero cellular data used — transferring directly over local NoSignalMesh / LAN.'
      : `Ready to download immediately (${etaText}).`,
    etaText,
    essentialItems,
    essentialBytes,
    heavyWifiItems,
    heavyWifiBytes,
    canSmartSplit,
  };
}
