import { lanFetch } from './native_bridge';
import {
  createRemoteRangeReader,
  validateRemoteProviderConfig,
  type RemoteProviderConfig,
} from './remote_range_reader';

export type OriginSourceKind = 'loopback' | 'lan_nomad' | 'testflight' | 'archive_org' | 'byo_cloud';

export type ArchiveProjectKind =
  | 'viewer'
  | 'terrain'
  | 'trails'
  | 'imagery'
  | 'streetzim'
  | 'routing'
  | 'addresses'
  | 'pois'
  | 'boundaries'
  | 'landcover'
  | 'ham'
  | 'marinezim'
  | 'knowledge';

export interface ArchiveProjectMetadata {
  id: ArchiveProjectKind;
  label: string;
  shortLabel: string;
  licenseBadge: string;
  packPattern: string;
  description: string;
}

export const ARCHIVE_PROJECT_METADATA: Readonly<Record<ArchiveProjectKind, ArchiveProjectMetadata>> = {
  viewer: {
    id: 'viewer',
    label: 'Standalone Field Viewer & UI Packs',
    shortLabel: 'Viewer / UI',
    licenseBadge: 'Apache-2.0',
    packPattern: 'nosignal_viewer_core.zim',
    description: 'Decoupled offline viewer shell and swappable field UI profile archives.',
  },
  terrain: {
    id: 'terrain',
    label: '3D Terrain & 1m LiDAR',
    shortLabel: 'Terrain',
    licenseBadge: 'US Gov PD',
    packPattern: 'nosignal_terrain_<region>.zim',
    description: 'Copernicus 30m, USGS 3DEP 10m & 1m bare-earth LiDAR elevation pyramids.',
  },
  trails: {
    id: 'trails',
    label: 'Trails, MVUM & Backcountry Routes',
    shortLabel: 'Trails',
    licenseBadge: 'US Gov PD / ODbL',
    packPattern: 'nosignal_trails_<region>.zim',
    description: 'USFS MVUM, BLM, NPS, and license-isolated OSM backcountry trail packs.',
  },
  imagery: {
    id: 'imagery',
    label: 'Satellite & NAIP Aerial Imagery',
    shortLabel: 'Imagery',
    licenseBadge: 'CC-BY / PD',
    packPattern: 'nosignal_imagery_<region>.zim',
    description: 'Dedicated Sentinel-2 cloudless and sub-meter NAIP aerial orthoimagery archives.',
  },
  streetzim: {
    id: 'streetzim',
    label: 'OSM Streets & Waterways (Vector-Only)',
    shortLabel: 'Streets',
    licenseBadge: 'ODbL 1.0',
    packPattern: 'nosignal_streets_us_<state>_*.zim',
    description: 'Per-state vector-only OpenMapTiles roads, waterways, and 3D buildings (satellite imagery lives in ImageryZIM).',
  },
  routing: {
    id: 'routing',
    label: 'Offline Road Routing (SZCI v3)',
    shortLabel: 'Road Routing',
    licenseBadge: 'ODbL 1.0',
    packPattern: 'nosignal_routing_us_<state|highways>_*.zim',
    description: 'Per-state SZCI v3 drive/walk/bike road graphs plus optional CONUS us_highways arterial backbone.',
  },
  addresses: {
    id: 'addresses',
    label: 'Offline Street Addresses (Overture)',
    shortLabel: 'Addresses',
    licenseBadge: 'CDLA-Permissive-2.0',
    packPattern: 'nosignal_addresses_us_<state>_*.zim',
    description: 'Per-state Overture Maps prefix-sharded street addresses and ZIP5 postcodes with zero ODbL taint.',
  },
  pois: {
    id: 'pois',
    label: 'POIs & Emergency Gazetteer',
    shortLabel: 'POIs',
    licenseBadge: 'Permissive / ODbL',
    packPattern: 'nosignal_pois_{core,osm}_<region>.zim',
    description: 'Offline searchable peaks, trailheads, campgrounds, water sources, clinics, and helispots.',
  },
  boundaries: {
    id: 'boundaries',
    label: 'Public Lands & Open Parcels',
    shortLabel: 'Public Lands',
    licenseBadge: 'US Gov PD',
    packPattern: 'nosignal_lands_<region>.zim',
    description: 'BLM, USFS, NPS, State, and Tribal/DoD stewardship boundaries with PII-stripped open parcels.',
  },
  landcover: {
    id: 'landcover',
    label: 'Land Cover & RF Clutter (ESA 10m)',
    shortLabel: 'Land Cover',
    licenseBadge: 'CC-BY 4.0',
    packPattern: 'nosignal_landcover_<region>.zim',
    description: '10m ESA WorldCover woodland/rock shading and ITU-R P.833 canopy RF attenuation.',
  },
  ham: {
    id: 'ham',
    label: 'HamZIM Repeaters & Callsigns',
    shortLabel: 'HAM / RF',
    licenseBadge: 'Open Gov',
    packPattern: 'ham_{live,static,callsigns}_<region>.zim',
    description: 'Offline amateur radio repeaters, SOTA/POTA, Winlink RMS gateways, and FCC/ISED callsign lookup.',
  },
  marinezim: {
    id: 'marinezim',
    label: 'MarineZIM ENCs & Bathymetry',
    shortLabel: 'Marine',
    licenseBadge: 'US Gov PD',
    packPattern: 'nosignal_marine_<region>.zim',
    description: 'NOAA S-57 ENCs, GEBCO + BlueTopo HD bathymetry, and S-102 UHD seabed overlays.',
  },
  knowledge: {
    id: 'knowledge',
    label: 'Offline Knowledge & Field Manuals',
    shortLabel: 'Knowledge',
    licenseBadge: 'Open / CC-BY-SA',
    packPattern: '*.zim',
    description: 'Kiwix-compatible reference, medical, survival, and repair ZIM archives.',
  },
};

export function getArchiveProjectLabel(project: ArchiveProjectKind): string {
  return ARCHIVE_PROJECT_METADATA[project]?.label ?? project;
}

export interface ByoCloudOriginEntry {
  id: string;
  label: string;
  filename: string;
  title: string;
  region: string;
  project: ArchiveProjectKind;
  remoteConfig: RemoteProviderConfig;
  bounds?: [number, number, number, number];
  sizeBytes?: number;
  tileCount?: number;
  warnings: string[];
}

export interface OriginPackEntry {
  id: string;
  filename: string;
  title: string;
  region: string;
  project: ArchiveProjectKind;
  originKind: OriginSourceKind;
  originLabel: string;
  url: string;
  idxUrl: string | null;
  contentBase?: string;
  viewerUrl?: string;
  bounds?: [number, number, number, number];
  sizeBytes?: number;
  tileCount?: number;
  sha256?: string;
  blake3Root?: string;
  dataOnly?: boolean;
  supportsRange: boolean;
  layerKind?: string;
  hasRouting?: boolean;
  routingModes?: string[];
  license?: string;
  attribution?: string;
  coverageUrl?: string;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  overlaysBasePacks?: string[];
  tierZooms?: Record<string, [number, number]>;
  isUiPack?: boolean;
}

export interface LanOriginProfile {
  id: string;
  label: string;
  baseUrl: string;
  kind: 'lan_nomad' | 'loopback';
  catalogEndpoint: string;
}

export const TESTFLIGHT_RELEASE_CHANNEL = {
  channel: 'private-testflight',
  bundleId: 'org.nosignalmaps.app',
  libzimDay1: true,
  defaultLanOrigins: [
    {
      id: 'seeder-mdns',
      label: 'Local NoSignalMesh Node (mDNS)',
      baseUrl: 'http://nosignalmesh.local:8093',
      kind: 'lan_nomad',
      catalogEndpoint: '/api/catalog.json',
    },
    {
      id: 'nomad-lan',
      label: 'Project NOMAD Local Node',
      baseUrl: 'http://nomad.local:8090',
      kind: 'lan_nomad',
      catalogEndpoint: '/api/catalog.json',
    },
  ] satisfies LanOriginProfile[],
};

/**
 * Curated Archive.org flagship packs + decoupled `nosignal_viewer_core.zim`
 * with HTTP `Range` + `.zim.idx` URLs.
 */
export const ARCHIVE_ORG_FLAGSHIP_PACKS: OriginPackEntry[] = [
  {
    id: 'archive:nosignal_viewer_core',
    filename: 'nosignal_viewer_core.zim',
    title: 'NoSignalMaps Standalone Field Viewer',
    region: 'global-viewer',
    project: 'viewer',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_viewer_core.zim',
    idxUrl: null,
    sizeBytes: 1_350_000,
    dataOnly: false,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_terrain_us-ut-zion',
    filename: 'nosignal_terrain_us-ut-zion.zim',
    title: 'Zion National Park, UT — 1m LiDAR + 30m Terrain',
    region: 'us-ut-zion',
    project: 'terrain',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-ut-zion.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-ut-zion.zim.idx',
    bounds: [-113.22, 37.14, -112.82, 37.50],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_trails_us-ut-zion',
    filename: 'nosignal_trails_us-ut-zion.zim',
    title: 'Zion National Park — TrailZIM & USFS MVUM',
    region: 'us-ut-zion',
    project: 'trails',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-ut-zion.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-ut-zion.zim.idx',
    bounds: [-113.22, 37.14, -112.82, 37.50],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_imagery_us-ut-zion',
    filename: 'nosignal_imagery_us-ut-zion.zim',
    title: 'Zion National Park — NAIP 60cm Imagery',
    region: 'us-ut-zion',
    project: 'imagery',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_imagery_us-ut-zion.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_imagery_us-ut-zion.zim.idx',
    bounds: [-113.22, 37.14, -112.82, 37.50],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:streetzim_us-ut-zion',
    filename: 'streetzim_us-ut-zion.zim',
    title: 'Zion / Washington County, UT — StreetZIM Vectors',
    region: 'us-ut-zion',
    project: 'streetzim',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/streetzim_us-ut-zion.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/streetzim_us-ut-zion.zim.idx',
    bounds: [-113.22, 37.14, -112.82, 37.50],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_terrain_us-ut-bryce',
    filename: 'nosignal_terrain_us-ut-bryce.zim',
    title: 'Bryce Canyon National Park, UT — 1m LiDAR + Terrain',
    region: 'us-ut-bryce',
    project: 'terrain',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-ut-bryce.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-ut-bryce.zim.idx',
    bounds: [-112.30, 37.43, -112.08, 37.70],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_trails_us-ut-bryce',
    filename: 'nosignal_trails_us-ut-bryce.zim',
    title: 'Bryce Canyon — TrailZIM & USFS MVUM',
    region: 'us-ut-bryce',
    project: 'trails',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-ut-bryce.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-ut-bryce.zim.idx',
    bounds: [-112.30, 37.43, -112.08, 37.70],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_terrain_us-nc-pisgah',
    filename: 'nosignal_terrain_us-nc-pisgah.zim',
    title: 'Pisgah National Forest, NC — 1m LiDAR + Terrain',
    region: 'us-nc-pisgah',
    project: 'terrain',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-nc-pisgah.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-nc-pisgah.zim.idx',
    bounds: [-82.98, 35.14, -82.45, 35.56],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_trails_us-nc-pisgah',
    filename: 'nosignal_trails_us-nc-pisgah.zim',
    title: 'Pisgah Ranger District — TrailZIM & USFS MVUM',
    region: 'us-nc-pisgah',
    project: 'trails',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-nc-pisgah.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-nc-pisgah.zim.idx',
    bounds: [-82.98, 35.14, -82.45, 35.56],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_imagery_us-nc-pisgah',
    filename: 'nosignal_imagery_us-nc-pisgah.zim',
    title: 'Pisgah National Forest — NAIP 60cm Imagery',
    region: 'us-nc-pisgah',
    project: 'imagery',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_imagery_us-nc-pisgah.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_imagery_us-nc-pisgah.zim.idx',
    bounds: [-82.98, 35.14, -82.45, 35.56],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_terrain_us-ca-yosemite',
    filename: 'nosignal_terrain_us-ca-yosemite.zim',
    title: 'Yosemite National Park, CA — 1m LiDAR + Terrain',
    region: 'us-ca-yosemite',
    project: 'terrain',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-ca-yosemite.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_terrain_us-ca-yosemite.zim.idx',
    bounds: [-119.89, 37.49, -119.19, 38.19],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:nosignal_trails_us-ca-yosemite',
    filename: 'nosignal_trails_us-ca-yosemite.zim',
    title: 'Yosemite — TrailZIM & Backcountry Routes',
    region: 'us-ca-yosemite',
    project: 'trails',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-ca-yosemite.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/nosignal_trails_us-ca-yosemite.zim.idx',
    bounds: [-119.89, 37.49, -119.19, 38.19],
    dataOnly: true,
    supportsRange: true,
  },
  {
    id: 'archive:streetzim_us-ca-yosemite',
    filename: 'streetzim_us-ca-yosemite.zim',
    title: 'Yosemite / Mariposa — StreetZIM Vectors',
    region: 'us-ca-yosemite',
    project: 'streetzim',
    originKind: 'archive_org',
    originLabel: 'Archive.org Flagship',
    url: 'https://archive.org/download/nosignalmaps-flagship-packs/streetzim_us-ca-yosemite.zim',
    idxUrl: 'https://archive.org/download/nosignalmaps-flagship-packs/streetzim_us-ca-yosemite.zim.idx',
    bounds: [-119.89, 37.49, -119.19, 38.19],
    dataOnly: true,
    supportsRange: true,
  },
];

export function inferProject(
  filename: string,
  rawProject?: string,
  rawLayerKind?: string,
): ArchiveProjectKind {
  const proj = typeof rawProject === 'string' ? rawProject.trim().toLowerCase() : '';
  const lk = typeof rawLayerKind === 'string' ? rawLayerKind.trim().toLowerCase() : '';

  if (
    proj === 'viewer' ||
    proj === 'terrain' ||
    proj === 'trails' ||
    proj === 'imagery' ||
    proj === 'streetzim' ||
    proj === 'routing' ||
    proj === 'addresses' ||
    proj === 'pois' ||
    proj === 'boundaries' ||
    proj === 'landcover' ||
    proj === 'ham' ||
    proj === 'marinezim' ||
    proj === 'knowledge'
  ) {
    if (proj !== 'terrain') return proj;
  }
  if (proj === 'streets' || proj === 'streets-vector' || proj === 'streets_vector') return 'streetzim';
  if (proj === 'marine' || proj === 'marine-uhd' || proj === 'marine_uhd' || proj === 'marine-s102-uhd') {
    return 'marinezim';
  }
  if (proj === 'lands' || proj === 'public-lands' || proj === 'public_lands' || proj === 'parcels') {
    return 'boundaries';
  }
  if (proj === 'rf_clutter' || proj === 'rf-clutter' || proj === 'land-cover' || proj === 'land_cover') {
    return 'landcover';
  }
  if (proj === 'poi' || proj === 'pois_core' || proj === 'pois_osm') return 'pois';
  if (proj === 'hamzim' || proj === 'rf') return 'ham';
  if (proj === 'ui' || proj === 'ui_pack' || proj === 'apps') return 'viewer';
  if (proj === 'terrain-uhd' || proj === 'terrain_uhd') return 'terrain';
  if (
    proj === 'routing-szci' ||
    proj === 'routing_szci' ||
    proj === 'szci-routing' ||
    proj === 'szci_routing' ||
    proj === 'szci'
  ) {
    return 'routing';
  }
  if (
    proj === 'address' ||
    proj === 'overture-addresses' ||
    proj === 'overture_addresses' ||
    proj === 'addresses-overture' ||
    proj === 'addresses_overture'
  ) {
    return 'addresses';
  }

  if (lk === 'routing' || lk.startsWith('routing-') || lk.startsWith('routing_')) return 'routing';
  if (lk === 'addresses' || lk === 'address' || lk.includes('address')) return 'addresses';
  if (lk === 'streets' || lk === 'streetzim' || lk.startsWith('streets-')) return 'streetzim';
  if (lk === 'pois' || lk === 'poi' || lk.startsWith('pois_')) return 'pois';
  if (lk === 'boundaries' || lk === 'lands') return 'boundaries';
  if (lk === 'landcover' || lk === 'rf_clutter' || lk === 'rf-clutter') return 'landcover';
  if (lk === 'ham' || lk === 'hamzim') return 'ham';
  if (lk === 'viewer' || lk === 'ui') return 'viewer';
  if (lk === 'imagery') return 'imagery';
  if (lk === 'trails') return 'trails';
  if (lk.startsWith('marine')) return 'marinezim';

  // Backward-compatibility alias for external catalogs emitting the legacy project tag.
  if (proj === 'terrazim' || proj === 'terrain') return 'terrain';

  const lower = filename.toLowerCase();
  if (
    lower.startsWith('nosignal_viewer') ||
    lower.startsWith('nosignal_ui_') ||
    lower.startsWith('openmapzim_viewer')
  ) {
    return 'viewer';
  }
  if (lower.startsWith('nosignal_routing') || lower.startsWith('routing_') || lower.includes('_routing_')) {
    return 'routing';
  }
  if (
    lower.startsWith('nosignal_addresses') ||
    lower.startsWith('addresses_') ||
    lower.startsWith('overture_addresses') ||
    lower.includes('_addresses_')
  ) {
    return 'addresses';
  }
  const knowledgeHints = [
    'ifixit', 'wikipedia', 'wiktionary', 'wikivoyage', 'wikibooks',
    'wikimed', 'gutenberg', 'field_manual', 'field-manual', 'vault',
    'zimgit', 'kiwix', 'khan', 'mdwiki', 'medical', 'medicine',
    'stack', 'survival', 'ted_',
  ];
  if (knowledgeHints.some((h) => lower.includes(h))) return 'knowledge';
  if (lower.startsWith('nosignal_trails') || lower.startsWith('terrazim_trails')) return 'trails';
  if (
    lower.startsWith('nosignal_imagery') ||
    lower.startsWith('terrazim_imagery') ||
    lower.includes('imagery') ||
    lower.includes('naip') ||
    lower.includes('ortho') ||
    lower.includes('satellite')
  ) {
    return 'imagery';
  }
  if (
    lower.startsWith('nosignal_streets') ||
    lower.includes('_streets_') ||
    lower.startsWith('streetzim') ||
    lower.startsWith('osm-')
  ) {
    return 'streetzim';
  }
  if (lower.startsWith('nosignal_pois') || lower.includes('_pois_')) return 'pois';
  if (lower.startsWith('nosignal_lands') || lower.startsWith('nosignal_boundaries')) return 'boundaries';
  if (lower.startsWith('nosignal_landcover') || lower.startsWith('rf_clutter')) return 'landcover';
  if (lower.startsWith('ham_') || lower.startsWith('hamzim_') || lower.startsWith('nosignal_ham')) return 'ham';
  if (lower.startsWith('marinezim') || lower.startsWith('nosignal_marine')) return 'marinezim';
  return 'terrain';
}

interface RawCatalogResponse {
  schema?: string;
  packs?: Array<{
    filename: string;
    size_bytes?: number;
    url?: string;
    idx_url?: string | null;
    region?: string;
    title?: string;
    bounds?: [number, number, number, number];
    tile_count?: number;
    sha256?: string;
    blake3_root?: string;
    blake3Root?: string;
    project?: string;
    data_only?: boolean;
    content_base?: string;
    viewer_url?: string;
    layer_kind?: string;
    layerKind?: string;
    has_routing?: boolean;
    hasRouting?: boolean;
    routing_modes?: string[];
    routingModes?: string[];
    license?: string;
    attribution?: string;
    coverage_url?: string;
    coverageUrl?: string;
    uhd_coverage_boxes?: unknown;
    coverage_boxes?: unknown;
    uhdCoverageBoxes?: unknown;
    boxes?: unknown;
    uhdBounds?: unknown;
    uhd_bounds?: unknown;
    overlaysBasePacks?: string[];
    overlays_base_packs?: string[];
    tier_zooms?: Record<string, [number, number]>;
    tierZooms?: Record<string, [number, number]>;
  }>;
}

/**
 * Discovers ZIM packs from:
 * 1) Local `127.0.0.1` loopback server
 * 2) Configurable Private TestFlight / Local & NOMAD LAN origins (`/api/catalog.json`)
 * 3) Curated Archive.org flagship packs (`nosignal_terrain_*`, companion layers & `nosignal_viewer_core.zim`).
 */
export class OriginCatalogManager {
  private configuredLanOrigin: string;
  private readonly byoOrigins = new Map<string, ByoCloudOriginEntry>();

  constructor(initialLanOrigin = 'http://nosignalmesh.local:8093') {
    this.configuredLanOrigin = initialLanOrigin.replace(/\/+$/, '');
  }

  registerByoCloudOrigin(params: {
    id?: string;
    label: string;
    filename: string;
    title?: string;
    region?: string;
    project?: ArchiveProjectKind;
    remoteConfig: RemoteProviderConfig;
    bounds?: [number, number, number, number];
    sizeBytes?: number;
    tileCount?: number;
  }): { entry: ByoCloudOriginEntry; catalogPack: OriginPackEntry } {
    const check = validateRemoteProviderConfig(params.remoteConfig);
    if (!check.valid) {
      throw new Error(`Invalid BYO cloud origin configuration: ${check.errors.join(' ')}`);
    }
    const id = params.id?.trim() || `byo:${params.remoteConfig.provider}:${params.filename}`;
    const region = params.region ?? params.filename.replace(/\.zim$/i, '');
    const project = inferProject(params.filename, params.project);
    const entry: ByoCloudOriginEntry = {
      id,
      label: params.label,
      filename: params.filename,
      title: params.title ?? params.filename,
      region,
      project,
      remoteConfig: params.remoteConfig,
      bounds: params.bounds,
      sizeBytes: params.sizeBytes,
      tileCount: params.tileCount,
      warnings: check.warnings,
    };
    this.byoOrigins.set(id, entry);

    const catalogPack: OriginPackEntry = {
      id,
      filename: entry.filename,
      title: entry.title,
      region: entry.region,
      project: entry.project,
      originKind: 'byo_cloud',
      originLabel: entry.label,
      url: `byo://${entry.remoteConfig.provider}/${entry.filename}`,
      idxUrl: `byo://${entry.remoteConfig.provider}/${entry.filename}.idx`,
      bounds: entry.bounds,
      sizeBytes: entry.sizeBytes,
      tileCount: entry.tileCount,
      dataOnly: true,
      supportsRange: true,
    };
    return { entry, catalogPack };
  }

  listByoCloudOrigins(): ByoCloudOriginEntry[] {
    return Array.from(this.byoOrigins.values());
  }

  removeByoCloudOrigin(id: string): boolean {
    return this.byoOrigins.delete(id);
  }

  async fetchByoCloudRange(originId: string, offset: number, length: number): Promise<Uint8Array> {
    const entry = this.byoOrigins.get(originId);
    if (!entry) {
      throw new Error(`Unknown BYO cloud origin: ${originId}`);
    }
    const reader = createRemoteRangeReader(entry.remoteConfig);
    return reader.readRange(offset, length);
  }

  setLanOrigin(baseUrl: string): void {
    this.configuredLanOrigin = baseUrl.trim().replace(/\/+$/, '');
  }

  getLanOrigin(): string {
    return this.configuredLanOrigin;
  }

  async fetchOriginCatalog(
    baseUrl: string,
    originKind: OriginSourceKind = 'lan_nomad',
    originLabel = 'LAN Node / NOMAD',
  ): Promise<OriginPackEntry[]> {
    const cleanBase = baseUrl.replace(/\/+$/, '');
    const resp = await lanFetch(`${cleanBase}/api/catalog.json`, {
      headers: { Accept: 'application/json' },
    });
    if (!resp.ok) {
      throw new Error(`Origin catalog fetch failed (${cleanBase}): HTTP ${resp.status}`);
    }
    const payload = (await resp.json()) as RawCatalogResponse;
    const rawPacks = Array.isArray(payload.packs) ? payload.packs : [];
    return rawPacks
      .filter((p) => !p.filename.toLowerCase().startsWith('personal_tracks'))
      .map((p) => {
        const relUrl = p.url ?? `/downloads/${p.filename}`;
        const absUrl = relUrl.startsWith('http') ? relUrl : `${cleanBase}${relUrl}`;
        const absIdx = p.idx_url
          ? p.idx_url.startsWith('http')
            ? p.idx_url
            : `${cleanBase}${p.idx_url}`
          : null;
        const inferredProject = inferProject(p.filename, p.project, p.layerKind ?? p.layer_kind);
        return {
          id: `${originKind}:${p.filename}`,
          filename: p.filename,
          title: p.title ?? p.filename,
          region: p.region ?? p.filename.replace(/\.zim$/i, ''),
          project: inferredProject,
          originKind,
          originLabel,
          url: absUrl,
          idxUrl: absIdx,
          contentBase: p.content_base
            ? p.content_base.startsWith('http')
              ? p.content_base
              : `${cleanBase}${p.content_base}`
            : undefined,
          viewerUrl: p.viewer_url
            ? p.viewer_url.startsWith('http')
              ? p.viewer_url
              : `${cleanBase}${p.viewer_url}`
            : undefined,
          bounds: p.bounds,
          sizeBytes: p.size_bytes,
          tileCount: p.tile_count,
          sha256: p.sha256,
          blake3Root: p.blake3Root ?? p.blake3_root,
          dataOnly: p.data_only,
          supportsRange: true,
          layerKind: p.layerKind ?? p.layer_kind,
          hasRouting: p.hasRouting ?? p.has_routing ?? (inferredProject === 'routing' ? true : undefined),
          routingModes: p.routingModes ?? p.routing_modes,
          license: p.license,
          attribution: p.attribution,
          coverageUrl: (() => {
            const rawCov = p.coverageUrl ?? p.coverage_url;
            if (!rawCov) return undefined;
            return rawCov.startsWith('http')
              ? rawCov
              : `${cleanBase}${rawCov.startsWith('/') ? '' : '/'}${rawCov}`;
          })(),
          uhdCoverageBoxes: (() => {
            const raw =
              p.uhdCoverageBoxes ??
              p.uhd_coverage_boxes ??
              p.coverage_boxes ??
              p.boxes ??
              p.uhdBounds ??
              p.uhd_bounds;
            if (!Array.isArray(raw) || raw.length === 0) return undefined;
            if (raw.length === 4 && raw.every((v) => typeof v === 'number' && Number.isFinite(v))) {
              return [[raw[0] as number, raw[1] as number, raw[2] as number, raw[3] as number]];
            }
            const out: Array<[number, number, number, number]> = [];
            for (const item of raw) {
              if (Array.isArray(item) && item.length === 4) {
                const nums = item.map((v) => Number(v));
                if (nums.every((n) => Number.isFinite(n))) {
                  out.push([nums[0], nums[1], nums[2], nums[3]]);
                }
              }
            }
            return out.length > 0 ? out : undefined;
          })(),
          overlaysBasePacks: Array.isArray(p.overlaysBasePacks ?? p.overlays_base_packs)
            ? (p.overlaysBasePacks ?? p.overlays_base_packs)!.filter(
                (s): s is string => typeof s === 'string' && s.trim().length > 0,
              )
            : undefined,
          tierZooms: p.tierZooms ?? p.tier_zooms,
        };
      });
  }

  getArchiveOrgFlagshipPacks(regionFilter?: string): OriginPackEntry[] {
    if (!regionFilter) return [...ARCHIVE_ORG_FLAGSHIP_PACKS];
    const needle = regionFilter.toLowerCase();
    return ARCHIVE_ORG_FLAGSHIP_PACKS.filter(
      (p) => p.region.toLowerCase().includes(needle) || p.project === 'viewer',
    );
  }

  async fetchByteRange(pack: OriginPackEntry, offset: number, length: number): Promise<Uint8Array> {
    if (length <= 0) return new Uint8Array(0);
    const end = offset + length - 1;
    const resp = await fetch(pack.url, {
      headers: { Range: `bytes=${offset}-${end}` },
    });
    if (resp.status !== 206 && resp.status !== 200) {
      throw new Error(`HTTP Range fetch failed for ${pack.filename}: HTTP ${resp.status}`);
    }
    return new Uint8Array(await resp.arrayBuffer());
  }
}

export interface ReleasePackEntry {
  id: string;
  filename: string;
  layer: string;
  region?: string;
  blake3_root: string;
  size_bytes: number;
  idx_filename?: string;
  idx_blake3_root?: string;
  idx_size_bytes?: number;
  outboard_filename?: string;
  object_key?: string;
  outboard_object_key?: string;
  archive_url?: string;
  supersedes?: string;
  bounds?: [number, number, number, number];
}

export interface AddendumPackEntry {
  id: string;
  filename: string;
  layer: string;
  region?: string;
  addendum_of: string;
  addendum_seq: number;
  blake3_root: string;
  size_bytes: number;
  idx_filename?: string;
  bounds?: [number, number, number, number];
  tombstones?: string[];
}

export interface SignedReleaseCatalog {
  schema: 'nosignal.deltas.v1';
  publisher_pubkey: string;
  catalog_seq: number;
  generated_at: string;
  expires_at: string;
  packs: ReleasePackEntry[];
  addendums?: AddendumPackEntry[];
  structured_deltas?: Array<Record<string, unknown>>;
  signature_alg: 'ed25519';
  signature: string;
}

export interface RemoteCatalogVerifyOptions {
  trustedPublisherKeys: string[];
  allowUnpinnedCommunityKeys?: boolean;
  lastAcceptedSeq?: number;
  now?: Date;
  verifyEd25519?: (pubHex: string, message: Uint8Array, sigHex: string) => Promise<boolean> | boolean;
  fetchImpl?: typeof fetch;
}

export interface RemoteCatalogFetchResult {
  source: 'remote_signed' | 'fallback_flagship';
  verified: boolean;
  trustTier?: 'official' | 'community';
  catalogSeq?: number;
  packs: OriginPackEntry[];
  addendums: AddendumPackEntry[];
  errorCode?: string;
}

function canonicalJsonValue(val: unknown): unknown {
  if (Array.isArray(val)) return val.map(canonicalJsonValue);
  if (val && typeof val === 'object') {
    const out: Record<string, unknown> = {};
    for (const k of Object.keys(val as Record<string, unknown>).sort()) {
      out[k] = canonicalJsonValue((val as Record<string, unknown>)[k]);
    }
    return out;
  }
  return val;
}

function hexToBytes(hex: string): Uint8Array {
  const clean = hex.trim().toLowerCase();
  if (clean.length % 2 !== 0 || !/^[0-9a-f]+$/.test(clean)) {
    throw new Error('Invalid hex string');
  }
  const out = new Uint8Array(clean.length / 2);
  for (let i = 0; i < out.length; i++) {
    out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

async function defaultVerifyEd25519(
  pubHex: string,
  message: Uint8Array,
  sigHex: string,
): Promise<boolean> {
  if (typeof crypto === 'undefined' || !crypto.subtle) return false;
  try {
    const pubBytes = hexToBytes(pubHex);
    const sigBytes = hexToBytes(sigHex);
    const key = await crypto.subtle.importKey(
      'raw',
      pubBytes.buffer.slice(pubBytes.byteOffset, pubBytes.byteOffset + pubBytes.byteLength) as ArrayBuffer,
      { name: 'Ed25519' },
      false,
      ['verify'],
    );
    return await crypto.subtle.verify(
      { name: 'Ed25519' },
      key,
      sigBytes.buffer.slice(sigBytes.byteOffset, sigBytes.byteOffset + sigBytes.byteLength) as ArrayBuffer,
      message.buffer.slice(message.byteOffset, message.byteOffset + message.byteLength) as ArrayBuffer,
    );
  } catch {
    return false;
  }
}

export async function verifySignedReleaseCatalog(
  catalog: SignedReleaseCatalog,
  opts: RemoteCatalogVerifyOptions,
): Promise<{ ok: true; trustTier: 'official' | 'community' } | { ok: false; code: string }> {
  if (!catalog || catalog.schema !== 'nosignal.deltas.v1') {
    return { ok: false, code: 'UNSUPPORTED_SCHEMA' };
  }
  if (catalog.signature_alg !== 'ed25519') {
    return { ok: false, code: 'INVALID_SIGNATURE' };
  }
  const pubHex = (catalog.publisher_pubkey || '').trim().toLowerCase();
  const sigHex = (catalog.signature || '').trim().toLowerCase();
  if (pubHex.length !== 64 || sigHex.length !== 128) {
    return { ok: false, code: 'INVALID_SIGNATURE' };
  }

  const unsigned: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(catalog)) {
    if (k !== 'signature_alg' && k !== 'signature') unsigned[k] = v;
  }
  const canonicalBytes = new TextEncoder().encode(JSON.stringify(canonicalJsonValue(unsigned)));
  const verifier = opts.verifyEd25519 ?? defaultVerifyEd25519;
  const sigValid = await verifier(pubHex, canonicalBytes, sigHex);
  if (!sigValid) {
    return { ok: false, code: 'INVALID_SIGNATURE' };
  }

  const pins = opts.trustedPublisherKeys.map((k) => k.trim().toLowerCase());
  let trustTier: 'official' | 'community';
  if (pins.includes(pubHex)) {
    trustTier = 'official';
  } else if (opts.allowUnpinnedCommunityKeys) {
    trustTier = 'community';
  } else {
    return { ok: false, code: 'UNTRUSTED_PUBLISHER_KEY' };
  }

  const expMs = Date.parse(catalog.expires_at);
  const nowMs = (opts.now ?? new Date()).getTime();
  if (!Number.isFinite(expMs) || nowMs > expMs) {
    return { ok: false, code: 'EXPIRED_CATALOG' };
  }

  const prev = opts.lastAcceptedSeq ?? 0;
  if (!Number.isFinite(catalog.catalog_seq) || catalog.catalog_seq <= 0 || (prev > 0 && catalog.catalog_seq <= prev)) {
    return { ok: false, code: 'STALE_CATALOG_SEQ' };
  }

  return { ok: true, trustTier };
}

export async function fetchAndVerifyRemoteCatalog(
  catalogUrl: string,
  opts: RemoteCatalogVerifyOptions,
): Promise<RemoteCatalogFetchResult> {
  const fetcher = opts.fetchImpl ?? fetch;
  try {
    const resp = await fetcher(catalogUrl, { headers: { Accept: 'application/json' } });
    if (!resp.ok) {
      return {
        source: 'fallback_flagship',
        verified: false,
        packs: [...ARCHIVE_ORG_FLAGSHIP_PACKS],
        addendums: [],
        errorCode: `HTTP_${resp.status}`,
      };
    }
    const raw = (await resp.json()) as SignedReleaseCatalog;
    const verdict = await verifySignedReleaseCatalog(raw, opts);
    if (!verdict.ok) {
      return {
        source: 'fallback_flagship',
        verified: false,
        packs: [...ARCHIVE_ORG_FLAGSHIP_PACKS],
        addendums: [],
        errorCode: verdict.code,
      };
    }

    const packs: OriginPackEntry[] = (raw.packs ?? [])
      .filter((p) => !p.filename.toLowerCase().startsWith('personal_tracks'))
      .map((p) => ({
        id: `remote:${p.id || p.filename}`,
        filename: p.filename,
        title: p.id || p.filename,
        region: p.region ?? p.filename.replace(/\.zim$/i, ''),
        project: inferProject(p.filename, p.layer),
        originKind: 'archive_org',
        originLabel: `Signed Catalog (${verdict.trustTier})`,
        url: p.archive_url ?? `https://archive.org/download/terrazim-flagship-packs/${p.filename}`,
        idxUrl: p.idx_filename
          ? p.archive_url
            ? `${p.archive_url}.idx`
            : `https://archive.org/download/terrazim-flagship-packs/${p.idx_filename}`
          : null,
        bounds: p.bounds,
        sizeBytes: p.size_bytes,
        blake3Root: p.blake3_root,
        dataOnly: p.layer !== 'viewer',
        supportsRange: true,
      }));
    const addendums = [...(raw.addendums ?? [])].sort((a, b) => b.addendum_seq - a.addendum_seq);
    return {
      source: 'remote_signed',
      verified: true,
      trustTier: verdict.trustTier,
      catalogSeq: raw.catalog_seq,
      packs: packs.length > 0 ? packs : [...ARCHIVE_ORG_FLAGSHIP_PACKS],
      addendums,
    };
  } catch {
    return {
      source: 'fallback_flagship',
      verified: false,
      packs: [...ARCHIVE_ORG_FLAGSHIP_PACKS],
      addendums: [],
      errorCode: 'NETWORK_OFFLINE',
    };
  }
}

export interface BootstrapTransferPolicy {
  p2p_piece_size_bytes: number;
  wan_max_per_peer_inflight: number;
  lan_max_per_peer_inflight: number;
  lan_prefer_http_range: boolean;
  lan_max_rtt_ms: number;
  hybrid_r2_webseed_enabled: boolean;
  r2_range_chunk_bytes: number;
  r2_max_concurrent_streams: number;
  stall_timeout_s: number;
  allow_r2_for_metered: boolean;
}

export interface ClientVersionPolicy {
  latest: string;
  min_recommended: string;
  min_seed_gate: string;
  release_url?: string | null;
  manifest_url?: string | null;
  notes?: string | null;
}

export interface BootstrapClientVersions {
  mesh_node?: ClientVersionPolicy | null;
  map_ios?: ClientVersionPolicy | null;
  map_android?: ClientVersionPolicy | null;
}

export interface AppUpdateStatus {
  currentVersion: string;
  latestVersion: string | null;
  updateAvailable: boolean;
  upgradeRecommended: boolean;
  upgradeRequired: boolean;
  releaseUrl: string | null;
  notes: string | null;
}

function parseSemverParts(raw: string): { core: [number, number, number]; pre: string | null } | null {
  const m = raw.trim().match(/^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$/);
  if (!m) return null;
  return {
    core: [Number(m[1]), Number(m[2]), Number(m[3])],
    pre: m[4] ?? null,
  };
}

export function compareSemver(a: string, b: string): number | null {
  const pa = parseSemverParts(a);
  const pb = parseSemverParts(b);
  if (!pa || !pb) return null;
  for (let i = 0; i < 3; i += 1) {
    if (pa.core[i] !== pb.core[i]) return pa.core[i] < pb.core[i] ? -1 : 1;
  }
  if (pa.pre === pb.pre) return 0;
  if (pa.pre === null) return 1;
  if (pb.pre === null) return -1;
  const ap = pa.pre.split('.');
  const bp = pb.pre.split('.');
  for (let i = 0; i < Math.max(ap.length, bp.length); i += 1) {
    if (i >= ap.length) return -1;
    if (i >= bp.length) return 1;
    const x = ap[i];
    const y = bp[i];
    if (x === y) continue;
    const xn = /^\d+$/.test(x) ? Number(x) : null;
    const yn = /^\d+$/.test(y) ? Number(y) : null;
    if (xn !== null && yn !== null) return xn < yn ? -1 : 1;
    if (xn !== null) return -1;
    if (yn !== null) return 1;
    return x < y ? -1 : 1;
  }
  return 0;
}

export function evaluateAppUpdateStatus(
  currentVersion: string,
  policy: ClientVersionPolicy | null | undefined,
): AppUpdateStatus {
  if (!policy) {
    return {
      currentVersion,
      latestVersion: null,
      updateAvailable: false,
      upgradeRecommended: false,
      upgradeRequired: false,
      releaseUrl: null,
      notes: null,
    };
  }
  return {
    currentVersion,
    latestVersion: policy.latest,
    updateAvailable: compareSemver(currentVersion, policy.latest) === -1,
    upgradeRecommended: compareSemver(currentVersion, policy.min_recommended) === -1,
    upgradeRequired: compareSemver(currentVersion, policy.min_seed_gate) === -1,
    releaseUrl: policy.release_url ?? null,
    notes: policy.notes ?? null,
  };
}
