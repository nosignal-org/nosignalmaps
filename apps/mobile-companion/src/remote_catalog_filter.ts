/**
 * Canonical Remote Catalog Normalization, Complete Layer Store Cart -> Pack Matching,
 * Smart `defaultChecked` Selection, and Server Catalog Search / Category Filtering / Pagination.
 *
 * Keeps R2 bootstrap manifests (`project: "streets"`, `"lands"`, `"routing"`, `"addresses"`, ...),
 * LAN NoSignalMesh catalogs (`project: "streetzim"`, ...), and all 20 `StoreLayerId` cards in
 * `layer_store_catalog.ts` in 100% alignment.
 */

import type { StoreLayerId } from './layer_store_catalog';
import type { RemoteCatalogPack } from './native_bridge';
import type { ArchiveProjectKind } from './origin_catalog';

export type CatalogFilterCategoryId =
  | 'all'
  | 'routing'
  | 'streetzim'
  | 'addresses'
  | 'terrain'
  | 'terrain-uhd'
  | 'imagery'
  | 'trails'
  | 'pois'
  | 'boundaries'
  | 'landcover'
  | 'marinezim'
  | 'marine-uhd'
  | 'ham'
  | 'basemap'
  | 'viewer';

export type NormalizedCatalogProject = CatalogFilterCategoryId | 'knowledge';

export interface CatalogFilterChipDef {
  id: CatalogFilterCategoryId;
  label: string;
  shortLabel: string;
}

export const CATALOG_FILTER_CHIPS: readonly CatalogFilterChipDef[] = [
  { id: 'all', label: 'All', shortLabel: 'All' },
  { id: 'routing', label: 'Routing', shortLabel: 'Routing' },
  { id: 'streetzim', label: 'Streets', shortLabel: 'Streets' },
  { id: 'addresses', label: 'Addresses', shortLabel: 'Addresses' },
  { id: 'terrain', label: 'Terrain', shortLabel: 'Terrain' },
  { id: 'terrain-uhd', label: '1m UHD', shortLabel: '1m UHD' },
  { id: 'imagery', label: 'Imagery', shortLabel: 'Imagery' },
  { id: 'trails', label: 'Trails', shortLabel: 'Trails' },
  { id: 'pois', label: 'POIs', shortLabel: 'POIs' },
  { id: 'boundaries', label: 'Public Lands', shortLabel: 'Lands' },
  { id: 'landcover', label: 'Land Cover / RF', shortLabel: 'Landcover' },
  { id: 'marinezim', label: 'Marine', shortLabel: 'Marine' },
  { id: 'marine-uhd', label: 'Marine UHD', shortLabel: 'S-102' },
  { id: 'ham', label: 'HAM / RF', shortLabel: 'HAM' },
  { id: 'basemap', label: 'Basemap', shortLabel: 'Basemap' },
  { id: 'viewer', label: 'UI Packs', shortLabel: 'UI' },
];

export const CATALOG_PROJECT_LABELS: Readonly<Record<NormalizedCatalogProject, string>> = {
  all: 'All',
  routing: 'Road Routing',
  streetzim: 'Streets',
  addresses: 'Addresses',
  terrain: 'Terrain',
  'terrain-uhd': '1m UHD Terrain',
  imagery: 'Imagery',
  trails: 'Trails',
  pois: 'POIs',
  boundaries: 'Public Lands',
  landcover: 'Land Cover / RF',
  marinezim: 'Marine',
  'marine-uhd': 'Marine S-102 UHD',
  ham: 'HAM / RF',
  basemap: 'Basemap',
  viewer: 'UI / Viewer',
  knowledge: 'Knowledge',
};

export const DEFAULT_CATALOG_PAGE_SIZE = 60;

const KNOWLEDGE_HINTS = [
  'ifixit', 'wikipedia', 'wiktionary', 'wikivoyage', 'wikibooks',
  'wikimed', 'gutenberg', 'field_manual', 'field-manual', 'vault',
  'zimgit', 'kiwix', 'khan', 'mdwiki', 'medical', 'medicine',
  'stack', 'survival', 'ted_',
];

function classifyToken(token: string): Exclude<NormalizedCatalogProject, 'all'> | null {
  const t = token.trim().toLowerCase();
  if (!t) return null;

  if (t === 'terrain-uhd' || t === 'terrain_uhd') return 'terrain-uhd';
  if (
    t === 'marine-uhd' ||
    t === 'marine_uhd' ||
    t === 'marine-s102-uhd' ||
    t === 'marine_s102_uhd' ||
    t === 's102-uhd' ||
    t === 's102_uhd'
  ) {
    return 'marine-uhd';
  }
  if (t === 'basemap' || t === 'world_base' || t === 'world-base') return 'basemap';
  if (t === 'viewer' || t === 'ui' || t === 'ui_pack' || t === 'ui-pack' || t === 'apps') return 'viewer';
  if (t === 'knowledge' || t === 'wiki' || t === 'kiwix') return 'knowledge';
  if (
    t === 'routing' ||
    t === 'routing-szci' ||
    t === 'routing_szci' ||
    t === 'szci-routing' ||
    t === 'szci_routing' ||
    t === 'szci' ||
    t.startsWith('routing-') ||
    t.startsWith('routing_')
  ) {
    return 'routing';
  }
  if (
    t === 'addresses' ||
    t === 'address' ||
    t === 'overture-addresses' ||
    t === 'overture_addresses' ||
    t === 'addresses-overture' ||
    t === 'addresses_overture' ||
    t.includes('address')
  ) {
    return 'addresses';
  }
  if (
    t === 'streetzim' ||
    t === 'streets' ||
    t === 'streets-vector' ||
    t === 'streets_vector' ||
    t.startsWith('streets-') ||
    t.startsWith('streets_')
  ) {
    return 'streetzim';
  }
  if (t === 'pois' || t === 'poi' || t === 'pois_core' || t === 'pois_osm' || t.startsWith('pois_') || t.startsWith('pois-')) {
    return 'pois';
  }
  if (
    t === 'boundaries' ||
    t === 'boundary' ||
    t === 'lands' ||
    t === 'public-lands' ||
    t === 'public_lands' ||
    t === 'parcels'
  ) {
    return 'boundaries';
  }
  if (t === 'landcover' || t === 'land-cover' || t === 'land_cover' || t === 'rf_clutter' || t === 'rf-clutter') {
    return 'landcover';
  }
  if (t === 'ham' || t === 'hamzim' || t === 'rf') return 'ham';
  if (t === 'trails' || t === 'trail' || t === 'trailzim' || t.startsWith('trails_') || t.startsWith('trails-')) {
    return 'trails';
  }
  if (t === 'imagery' || t === 'naip' || t === 'satellite' || t === 'ortho') return 'imagery';
  if (t === 'marinezim' || t === 'marine' || t.startsWith('marine')) return 'marinezim';
  if (t === 'terrain' || t === 'terrazim') return 'terrain';
  return null;
}

function classifyFilename(filename: string): Exclude<NormalizedCatalogProject, 'all'> {
  const lower = filename.toLowerCase();
  if (lower.includes('world_base') || lower.includes('basemap')) return 'basemap';
  if (lower.startsWith('nosignal_viewer') || lower.startsWith('nosignal_ui_') || lower.startsWith('openmapzim_viewer') || lower.includes('_ui_')) {
    return 'viewer';
  }
  if (KNOWLEDGE_HINTS.some((h) => lower.includes(h))) return 'knowledge';
  if (lower.startsWith('nosignal_terrain_uhd_') || lower.includes('terrain_uhd') || lower.includes('terrain-uhd')) {
    return 'terrain-uhd';
  }
  if (
    lower.startsWith('marinezim_s102_uhd_') ||
    lower.startsWith('nosignal_marine_s102_uhd_') ||
    lower.startsWith('nosignal_marine_bathy_uhd_') ||
    lower.includes('s102_uhd') ||
    lower.includes('s102-uhd')
  ) {
    return 'marine-uhd';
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
  if (
    lower.startsWith('nosignal_streets') ||
    lower.startsWith('streetzim') ||
    lower.startsWith('osm-') ||
    lower.includes('_streets_')
  ) {
    return 'streetzim';
  }
  if (lower.startsWith('nosignal_pois') || lower.startsWith('pois_') || lower.includes('_pois_')) {
    return 'pois';
  }
  if (
    lower.startsWith('nosignal_lands') ||
    lower.startsWith('nosignal_boundaries') ||
    lower.includes('_lands_') ||
    lower.includes('_boundaries_')
  ) {
    return 'boundaries';
  }
  if (
    lower.startsWith('nosignal_landcover') ||
    lower.startsWith('landcover_') ||
    lower.startsWith('rf_clutter') ||
    lower.includes('_landcover_') ||
    lower.includes('rf_clutter')
  ) {
    return 'landcover';
  }
  if (lower.startsWith('ham_') || lower.startsWith('hamzim_') || lower.startsWith('nosignal_ham')) {
    return 'ham';
  }
  if (lower.startsWith('nosignal_trails') || lower.startsWith('terrazim_trails') || lower.includes('_trails_')) {
    return 'trails';
  }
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
  if (lower.startsWith('marinezim') || lower.startsWith('nosignal_marine') || lower.includes('marine')) {
    return 'marinezim';
  }
  return 'terrain';
}

/**
 * Normalizes a remote catalog pack's `project` field across R2 bootstrap manifests,
 * LAN NoSignalMesh servers, and legacy directory listings.
 *
 * Key normalizations:
 * - `"streets"` -> `"streetzim"`
 * - `"marine"` -> `"marinezim"`
 * - `"lands"` -> `"boundaries"`
 * - `"routing"` & `"addresses"` preserved explicitly
 * - Falls back to `layerKind`, then `filename`, when `rawProject` is empty or generic (`"terrain"`/`"terrazim"`).
 */
export function normalizeRemoteCatalogProject(
  filename: string,
  rawProject?: string,
  rawLayerKind?: string,
): Exclude<NormalizedCatalogProject, 'all'> {
  const fromProj = rawProject ? classifyToken(rawProject) : null;
  const fromLk = rawLayerKind ? classifyToken(rawLayerKind) : null;
  const fromFn = classifyFilename(filename);

  // Explicit UHD/specialized layer kinds or filenames override generic terrain/marinezim tags
  if (fromLk === 'terrain-uhd' || fromFn === 'terrain-uhd') return 'terrain-uhd';
  if (fromLk === 'marine-uhd' || fromFn === 'marine-uhd') return 'marine-uhd';

  // Preserve explicit knowledge classification even when R2 labels layer_kind="terrazim"
  if (fromProj === 'knowledge' || fromFn === 'knowledge') return 'knowledge';

  // When project is explicit and non-generic, trust it
  if (fromProj && fromProj !== 'terrain') return fromProj;

  // When project is missing or generic "terrain"/"terrazim", consult layer_kind first
  if (fromLk && fromLk !== 'terrain') return fromLk;

  // Then check filename heuristics if project was missing/generic
  if (fromFn !== 'terrain') return fromFn;

  return fromProj ?? fromLk ?? 'terrain';
}

export function normalizeRemoteCatalogPack(pack: RemoteCatalogPack): RemoteCatalogPack {
  const normalizedProject = normalizeRemoteCatalogProject(pack.filename, pack.project, pack.layerKind);
  if (pack.project === normalizedProject) return pack;
  return {
    ...pack,
    project: normalizedProject,
  };
}

export function getCatalogProjectLabel(project: string): string {
  const key = project as NormalizedCatalogProject;
  return CATALOG_PROJECT_LABELS[key] ?? project;
}

export function isConusHighwayRoutingPack(pack: Pick<RemoteCatalogPack, 'filename' | 'region' | 'title'>): boolean {
  const hay = `${pack.filename} ${pack.region ?? ''} ${pack.title ?? ''}`.toLowerCase();
  return /highways|arterial|backbone/.test(hay);
}

/**
 * Maps every active `StoreLayerId` card in `LAYER_STORE_CATALOG` to its corresponding
 * canonical `ArchiveProjectKind`s so nothing is ever silently dropped in checkout.
 */
export function mapStoreLayerIdsToProjects(activeIds: ReadonlySet<StoreLayerId>): ArchiveProjectKind[] {
  const out = new Set<ArchiveProjectKind>();
  if (activeIds.has('terrain_base') || activeIds.has('terrain_lidar') || activeIds.has('terrain_uhd')) {
    out.add('terrain');
  }
  if (activeIds.has('trails_fed') || activeIds.has('trails_osm')) out.add('trails');
  if (activeIds.has('pois_core') || activeIds.has('pois_osm')) out.add('pois');
  if (activeIds.has('streetzim')) out.add('streetzim');
  if (activeIds.has('routing')) out.add('routing');
  if (activeIds.has('addresses')) out.add('addresses');
  if (activeIds.has('imagery')) out.add('imagery');
  if (activeIds.has('boundaries')) out.add('boundaries');
  if (activeIds.has('landcover') || activeIds.has('rf_clutter')) out.add('landcover');
  if (activeIds.has('marine_charts') || activeIds.has('marine_bathy') || activeIds.has('marine_s102_uhd')) {
    out.add('marinezim');
  }
  if (activeIds.has('ham')) out.add('ham');
  if (activeIds.has('ui_pack')) out.add('viewer');
  return Array.from(out);
}

export interface AreaDownloadTarget {
  bbox: [number, number, number, number];
  areaSqMi?: number;
}

export interface AreaDownloadSelectionInput {
  packs: RemoteCatalogPack[];
  targets: AreaDownloadTarget[];
  focusPoint: [number, number];
  combinedBbox: [number, number, number, number];
  /** Complete set of selected StoreLayerId cards (authoritative when non-empty) */
  activeStoreLayerIds: ReadonlySet<StoreLayerId>;
  /** Legacy fallback projects (used when user toggles Quick Area checkboxes directly) */
  desiredProjects: ReadonlySet<ArchiveProjectKind>;
  wantsTerrainUhd: boolean;
  wantsMarineUhd: boolean;
  isMarineProfile: boolean;
  packSupportsRangeSlice: (pack: RemoteCatalogPack) => boolean;
}

export interface AreaDownloadSelectionResult {
  sorted: RemoteCatalogPack[];
  defaultChecked: Set<string>;
  tags: Map<string, string>;
  canSlice: boolean;
}

function boxesIntersect(a: [number, number, number, number], b?: [number, number, number, number]): boolean {
  if (!b || b.length !== 4) return false;
  return !(b[2] < a[0] || b[0] > a[2] || b[3] < a[1] || b[1] > a[3]);
}

function boxContainsPoint(b: [number, number, number, number] | undefined, pt: [number, number]): boolean {
  return Boolean(b && b.length === 4 && pt[0] >= b[0] && pt[0] <= b[2] && pt[1] >= b[1] && pt[1] <= b[3]);
}

function boxArea(b?: [number, number, number, number]): number {
  if (!b || b.length !== 4) return Number.POSITIVE_INFINITY;
  return Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]);
}

function coverageFraction(
  b: [number, number, number, number] | undefined,
  target: [number, number, number, number],
): number {
  if (!b || b.length !== 4) return 0;
  const ixW = Math.max(b[0], target[0]);
  const ixS = Math.max(b[1], target[1]);
  const ixE = Math.min(b[2], target[2]);
  const ixN = Math.min(b[3], target[3]);
  if (ixE <= ixW || ixN <= ixS) return 0;
  const interArea = (ixE - ixW) * (ixN - ixS);
  const targetArea = Math.max(1e-6, (target[2] - target[0]) * (target[3] - target[1]));
  return Math.min(1, interArea / targetArea);
}

function matchesTrailSubLayer(
  filename: string,
  wantsFed: boolean,
  wantsOsm: boolean,
): boolean {
  if (wantsFed && wantsOsm) return true;
  if (!wantsFed && !wantsOsm) return false;
  const low = filename.toLowerCase();
  const isOsm = low.includes('_osm_') || low.includes('-osm-');
  const isFed = low.includes('_fed_') || low.includes('-fed-') || low.includes('mvum');
  if (wantsFed && !wantsOsm) return isFed || !isOsm;
  if (wantsOsm && !wantsFed) return isOsm || !isFed;
  return true;
}

function matchesPoiSubLayer(
  filename: string,
  wantsCore: boolean,
  wantsOsm: boolean,
): boolean {
  if (wantsCore && wantsOsm) return true;
  if (!wantsCore && !wantsOsm) return false;
  const low = filename.toLowerCase();
  const isOsm = low.includes('_osm_') || low.includes('-osm-');
  const isCore = low.includes('_core_') || low.includes('-core-');
  if (wantsCore && !wantsOsm) return isCore || !isOsm;
  if (wantsOsm && !wantsCore) return isOsm || !isCore;
  return true;
}

/**
 * Selects matching remote catalog packs for an area download and computes smart `defaultChecked`
 * auto-selections across EVERY Layer Store card (`routing`, `addresses`, `streetzim`, `terrain`,
 * `terrain_uhd`, `trails_fed`, `trails_osm`, `pois_core`, `pois_osm`, `imagery`, `boundaries`,
 * `landcover`, `rf_clutter`, `marine_charts`, `marine_bathy`, `marine_s102_uhd`, `ham`, `basemap`,
 * and `ui_pack`).
 */
export function selectAreaDownloadPacks(input: AreaDownloadSelectionInput): AreaDownloadSelectionResult {
  const normalizedPacks = input.packs.map(normalizeRemoteCatalogPack);
  const activeIds = input.activeStoreLayerIds;
  const desired = new Set<ArchiveProjectKind>(input.desiredProjects);
  for (const p of mapStoreLayerIdsToProjects(activeIds)) {
    desired.add(p);
  }

  const wantsBasemap = activeIds.has('basemap');
  const wantsTerrain = activeIds.has('terrain_base') || activeIds.has('terrain_lidar') || desired.has('terrain');
  const wantsTerrainUhd = input.wantsTerrainUhd || activeIds.has('terrain_uhd');
  const wantsTrailsFed = activeIds.has('trails_fed') || (!activeIds.has('trails_osm') && desired.has('trails'));
  const wantsTrailsOsm = activeIds.has('trails_osm') || (!activeIds.has('trails_fed') && desired.has('trails'));
  const wantsTrails = wantsTrailsFed || wantsTrailsOsm;
  const wantsPoisCore = activeIds.has('pois_core') || (!activeIds.has('pois_osm') && desired.has('pois'));
  const wantsPoisOsm = activeIds.has('pois_osm') || (!activeIds.has('pois_core') && desired.has('pois'));
  const wantsPois = wantsPoisCore || wantsPoisOsm;
  const wantsStreets = activeIds.has('streetzim') || desired.has('streetzim');
  const wantsRouting = activeIds.has('routing') || desired.has('routing');
  const wantsAddresses = activeIds.has('addresses') || desired.has('addresses');
  const wantsImagery = activeIds.has('imagery') || desired.has('imagery');
  const wantsBoundaries = activeIds.has('boundaries') || desired.has('boundaries');
  const wantsLandcover = activeIds.has('landcover') || activeIds.has('rf_clutter') || desired.has('landcover');
  const wantsMarine = activeIds.has('marine_charts') || activeIds.has('marine_bathy') || desired.has('marinezim');
  const wantsMarineUhd = input.wantsMarineUhd || activeIds.has('marine_s102_uhd');
  const wantsHam = activeIds.has('ham') || desired.has('ham');
  const wantsUiPack = activeIds.has('ui_pack') || desired.has('viewer');

  const hasExplicitSelection =
    wantsBasemap ||
    wantsTerrain ||
    wantsTerrainUhd ||
    wantsTrails ||
    wantsPois ||
    wantsStreets ||
    wantsRouting ||
    wantsAddresses ||
    wantsImagery ||
    wantsBoundaries ||
    wantsLandcover ||
    wantsMarine ||
    wantsMarineUhd ||
    wantsHam ||
    wantsUiPack;

  const isTerrainUhdPack = (p: RemoteCatalogPack): boolean => p.project === 'terrain-uhd';
  const isMarineUhdPack = (p: RemoteCatalogPack): boolean => p.project === 'marine-uhd';
  const isBaseMarinePack = (p: RemoteCatalogPack): boolean => p.project === 'marinezim';

  const terrainUhdMatchesTarget = (p: RemoteCatalogPack, targetBox: [number, number, number, number]): boolean => {
    if (!isTerrainUhdPack(p)) return false;
    if (Array.isArray(p.uhdCoverageBoxes) && p.uhdCoverageBoxes.length > 0) {
      return p.uhdCoverageBoxes.some((box) => boxesIntersect(targetBox, box));
    }
    return boxesIntersect(targetBox, p.bounds);
  };

  const marineMatchesTarget = (p: RemoteCatalogPack, targetBox: [number, number, number, number]): boolean => {
    if (!isBaseMarinePack(p) && !isMarineUhdPack(p)) return false;
    if (Array.isArray(p.uhdCoverageBoxes) && p.uhdCoverageBoxes.length > 0) {
      return p.uhdCoverageBoxes.some((box) => boxesIntersect(targetBox, box));
    }
    if (Array.isArray(p.bounds) && p.bounds.length === 4) {
      return boxesIntersect(targetBox, p.bounds);
    }
    const key = `${p.filename} ${p.region ?? ''}`.toLowerCase();
    if (/(?:us_se_fl|fl_keys|keys|_fl\b|-fl\b|florida)/.test(key)) {
      return boxesIntersect(targetBox, [-88.0, 24.0, -79.5, 31.2]);
    }
    return input.isMarineProfile;
  };

  const packWantedBySelection = (p: RemoteCatalogPack): boolean => {
    if (!hasExplicitSelection) {
      return !isTerrainUhdPack(p) && !isMarineUhdPack(p) && p.project !== 'basemap' && p.project !== 'viewer';
    }
    switch (p.project) {
      case 'basemap':
        return wantsBasemap;
      case 'terrain':
        return wantsTerrain;
      case 'terrain-uhd':
        return wantsTerrainUhd;
      case 'trails':
        return wantsTrails && matchesTrailSubLayer(p.filename, wantsTrailsFed, wantsTrailsOsm);
      case 'pois':
        return wantsPois && matchesPoiSubLayer(p.filename, wantsPoisCore, wantsPoisOsm);
      case 'streetzim':
        return wantsStreets;
      case 'routing':
        return wantsRouting;
      case 'addresses':
        return wantsAddresses;
      case 'imagery':
        return wantsImagery;
      case 'boundaries':
        return wantsBoundaries;
      case 'landcover':
        return wantsLandcover;
      case 'marinezim':
        return wantsMarine;
      case 'marine-uhd':
        return wantsMarineUhd;
      case 'ham':
        return wantsHam;
      case 'viewer':
        return wantsUiPack;
      default:
        return false;
    }
  };

  const candidatePacks = normalizedPacks.filter((p) => p.project !== 'knowledge');
  const hasAnyBounds = candidatePacks.some((p) => Array.isArray(p.bounds) && p.bounds.length === 4);
  const selectedByName = new Map<string, RemoteCatalogPack>();

  if (hasAnyBounds) {
    for (const target of input.targets) {
      const hits = candidatePacks.filter((p) => {
        // Global/non-bounded packs explicitly requested by cart (`ham_callsigns_na.zim`, `nosignal_ui_*.zim`, `world_base`)
        if ((p.project === 'ham' && wantsHam) || (p.project === 'viewer' && wantsUiPack)) {
          if (!p.bounds || p.bounds.length !== 4) return true;
        }
        if (p.project === 'basemap' && wantsBasemap) return true;
        return (
          boxesIntersect(target.bbox, p.bounds) ||
          marineMatchesTarget(p, target.bbox) ||
          terrainUhdMatchesTarget(p, target.bbox)
        );
      });
      const preferred = hits.filter(packWantedBySelection);
      for (const p of preferred.length > 0 ? preferred : hits.filter((x) => x.project !== 'basemap' && x.project !== 'viewer')) {
        selectedByName.set(p.filename, p);
      }
    }
  }

  // Always include requested non-bounded global packs even if catalog lacked bounds elsewhere
  for (const p of candidatePacks) {
    if (selectedByName.has(p.filename)) continue;
    if (p.project === 'basemap' && wantsBasemap) selectedByName.set(p.filename, p);
    if (p.project === 'viewer' && wantsUiPack) selectedByName.set(p.filename, p);
    if (p.project === 'ham' && wantsHam && (!p.bounds || p.bounds.length !== 4)) {
      selectedByName.set(p.filename, p);
    }
  }

  if (selectedByName.size === 0 && candidatePacks.length > 0) {
    const fallback =
      candidatePacks.find((p) => p.project === 'terrain' && input.targets.some((t) => boxesIntersect(t.bbox, p.bounds))) ||
      candidatePacks.find((p) => p.project === 'terrain') ||
      candidatePacks[0];
    if (fallback) selectedByName.set(fallback.filename, fallback);
  }

  const focusPt = input.focusPoint;
  const targetBox = input.combinedBbox;
  const sorted = Array.from(selectedByName.values()).sort((a, b) => {
    const aHit = boxContainsPoint(a.bounds, focusPt) ? 1 : 0;
    const bHit = boxContainsPoint(b.bounds, focusPt) ? 1 : 0;
    if (aHit !== bHit) return bHit - aHit;

    // Keep state-specific routing packs ahead of broad CONUS us_highways backbone
    if (a.project === 'routing' && b.project === 'routing') {
      const aHwy = isConusHighwayRoutingPack(a) ? 1 : 0;
      const bHwy = isConusHighwayRoutingPack(b) ? 1 : 0;
      if (aHwy !== bHwy) return aHwy - bHwy;
    }

    const covDiff = coverageFraction(b.bounds, targetBox) - coverageFraction(a.bounds, targetBox);
    if (Math.abs(covDiff) > 0.15) return covDiff > 0 ? 1 : -1;

    const areaDiff = boxArea(a.bounds) - boxArea(b.bounds);
    if (Number.isFinite(areaDiff) && Math.abs(areaDiff) > 5) return areaDiff > 0 ? 1 : -1;

    return (a.sizeBytes ?? Number.MAX_SAFE_INTEGER) - (b.sizeBytes ?? Number.MAX_SAFE_INTEGER);
  });

  const tags = new Map<string, string>();
  for (const p of sorted) {
    if (p.project === 'routing' && isConusHighwayRoutingPack(p)) {
      tags.set(p.filename, 'CONUS highway backbone');
    } else if (p.project === 'basemap') {
      tags.set(p.filename, 'Global base');
    } else if (p.project === 'viewer') {
      tags.set(p.filename, 'Offline UI pack');
    } else if (!p.bounds || p.bounds.length !== 4) {
      tags.set(p.filename, 'Regional / Global');
    } else {
      tags.set(p.filename, boxContainsPoint(p.bounds, focusPt) ? 'Covers center' : 'Edge overlap');
    }
  }

  const canSlice = sorted.some((p) => input.packSupportsRangeSlice(p));
  const defaultChecked = new Set<string>();

  const pickBestCovering = (pred: (p: RemoteCatalogPack) => boolean): RemoteCatalogPack | undefined =>
    sorted.find((p) => pred(p) && boxContainsPoint(p.bounds, focusPt)) ?? sorted.find(pred);

  // Auto-check every requested layer's best covering pack(s) cleanly!
  if (wantsBasemap) {
    const base = sorted.find((p) => p.project === 'basemap');
    if (base) defaultChecked.add(base.filename);
  }
  if (wantsTerrain) {
    const bestTerrain =
      sorted.find((p) => p.project === 'terrain' && boxContainsPoint(p.bounds, focusPt) && (p.sizeBytes ?? 0) > 100 * 1024 * 1024) ??
      pickBestCovering((p) => p.project === 'terrain');
    if (bestTerrain) defaultChecked.add(bestTerrain.filename);
    const bestParkTerrain = sorted.find(
      (p) =>
        p.project === 'terrain' &&
        boxContainsPoint(p.bounds, focusPt) &&
        (p.sizeBytes ?? 0) > 0 &&
        (p.sizeBytes ?? 0) <= 100 * 1024 * 1024,
    );
    if (bestParkTerrain) defaultChecked.add(bestParkTerrain.filename);
  }
  if (wantsTerrainUhd) {
    for (const p of sorted) {
      if (isTerrainUhdPack(p) && input.targets.some((t) => terrainUhdMatchesTarget(p, t.bbox))) {
        defaultChecked.add(p.filename);
      }
    }
  }
  if (wantsImagery) {
    const bestImagery =
      sorted.find((p) => p.project === 'imagery' && input.packSupportsRangeSlice(p) && boxContainsPoint(p.bounds, focusPt)) ??
      pickBestCovering((p) => p.project === 'imagery');
    if (bestImagery) defaultChecked.add(bestImagery.filename);
  }
  if (wantsStreets) {
    for (const p of sorted) {
      if (p.project === 'streetzim' && (boxContainsPoint(p.bounds, focusPt) || coverageFraction(p.bounds, targetBox) >= 0.25)) {
        defaultChecked.add(p.filename);
      }
    }
    if (!sorted.some((p) => p.project === 'streetzim' && defaultChecked.has(p.filename))) {
      const firstStreet = sorted.find((p) => p.project === 'streetzim');
      if (firstStreet) defaultChecked.add(firstStreet.filename);
    }
  }
  if (wantsRouting) {
    // Check matching state routing pack(s) covering center (or substantial overlap)
    for (const p of sorted) {
      if (
        p.project === 'routing' &&
        !isConusHighwayRoutingPack(p) &&
        (boxContainsPoint(p.bounds, focusPt) || coverageFraction(p.bounds, targetBox) >= 0.25)
      ) {
        defaultChecked.add(p.filename);
      }
    }
    if (!sorted.some((p) => p.project === 'routing' && !isConusHighwayRoutingPack(p) && defaultChecked.has(p.filename))) {
      const firstStateRouting = sorted.find((p) => p.project === 'routing' && !isConusHighwayRoutingPack(p));
      if (firstStateRouting) defaultChecked.add(firstStateRouting.filename);
    }
    // Also include optional CONUS us_highways arterial backbone when available
    const highwayPack = sorted.find((p) => p.project === 'routing' && isConusHighwayRoutingPack(p));
    if (highwayPack) defaultChecked.add(highwayPack.filename);
  }
  if (wantsAddresses) {
    for (const p of sorted) {
      if (p.project === 'addresses' && (boxContainsPoint(p.bounds, focusPt) || coverageFraction(p.bounds, targetBox) >= 0.25)) {
        defaultChecked.add(p.filename);
      }
    }
    if (!sorted.some((p) => p.project === 'addresses' && defaultChecked.has(p.filename))) {
      const firstAddr = sorted.find((p) => p.project === 'addresses');
      if (firstAddr) defaultChecked.add(firstAddr.filename);
    }
  }
  if (wantsTrails) {
    if (wantsTrailsFed) {
      const bestFed = pickBestCovering((p) => p.project === 'trails' && matchesTrailSubLayer(p.filename, true, false));
      if (bestFed) defaultChecked.add(bestFed.filename);
    }
    if (wantsTrailsOsm) {
      const bestOsm = pickBestCovering((p) => p.project === 'trails' && matchesTrailSubLayer(p.filename, false, true));
      if (bestOsm) defaultChecked.add(bestOsm.filename);
    }
  }
  if (wantsPois) {
    if (wantsPoisCore) {
      const bestCore = pickBestCovering((p) => p.project === 'pois' && matchesPoiSubLayer(p.filename, true, false));
      if (bestCore) defaultChecked.add(bestCore.filename);
    }
    if (wantsPoisOsm) {
      const bestOsm = pickBestCovering((p) => p.project === 'pois' && matchesPoiSubLayer(p.filename, false, true));
      if (bestOsm) defaultChecked.add(bestOsm.filename);
    }
  }
  if (wantsBoundaries) {
    const bestBound = pickBestCovering((p) => p.project === 'boundaries');
    if (bestBound) defaultChecked.add(bestBound.filename);
  }
  if (wantsLandcover) {
    const bestLc = pickBestCovering((p) => p.project === 'landcover');
    if (bestLc) defaultChecked.add(bestLc.filename);
  }
  if (wantsMarine) {
    const bestMarine = pickBestCovering((p) => isBaseMarinePack(p));
    if (bestMarine && (input.isMarineProfile || input.targets.some((t) => marineMatchesTarget(bestMarine, t.bbox)))) {
      defaultChecked.add(bestMarine.filename);
    }
  }
  if (wantsMarineUhd) {
    for (const p of sorted) {
      if (isMarineUhdPack(p) && input.targets.some((t) => marineMatchesTarget(p, t.bbox))) {
        defaultChecked.add(p.filename);
      }
    }
  }
  if (wantsHam) {
    for (const p of sorted) {
      if (p.project === 'ham') defaultChecked.add(p.filename);
    }
  }
  if (wantsUiPack) {
    for (const p of sorted) {
      if (p.project === 'viewer') defaultChecked.add(p.filename);
    }
  }

  if (defaultChecked.size === 0 && sorted[0]) {
    defaultChecked.add(sorted[0].filename);
  }

  return {
    sorted,
    defaultChecked,
    tags,
    canSlice,
  };
}

// ---------------------------------------------------------------------------
// Server Catalog Browse Search, Category Filter & Pagination (Bug B)
// ---------------------------------------------------------------------------

const US_STATE_CENTROIDS: Record<string, [number, number]> = {
  al: [32.8, -86.8], ak: [64.2, -152.5], az: [34.0, -111.1], ar: [34.8, -92.2],
  ca: [36.8, -119.4], co: [39.1, -105.4], ct: [41.6, -72.7], de: [38.9, -75.5],
  fl: [27.7, -81.5], ga: [32.2, -82.9], hi: [19.9, -155.6], id: [44.1, -114.7],
  il: [40.6, -89.4], in: [40.3, -86.1], ia: [41.9, -93.1], ks: [39.0, -98.5],
  ky: [37.8, -84.3], la: [30.9, -91.9], me: [45.3, -69.4], md: [39.0, -76.6],
  ma: [42.4, -71.4], mi: [44.3, -85.6], mn: [46.7, -94.7], ms: [32.4, -89.4],
  mo: [37.9, -91.8], mt: [46.9, -110.4], ne: [41.5, -99.9], nv: [38.8, -116.4],
  nh: [43.2, -71.6], nj: [40.1, -74.4], nm: [34.5, -105.9], ny: [43.3, -74.2],
  nc: [35.8, -79.0], nd: [47.5, -101.0], oh: [40.4, -82.9], ok: [35.0, -97.1],
  or: [43.8, -120.6], pa: [41.2, -77.2], ri: [41.6, -71.5], sc: [33.8, -81.2],
  sd: [43.9, -99.9], tn: [35.5, -86.6], tx: [31.9, -99.9], ut: [39.3, -111.1],
  vt: [44.6, -72.6], va: [37.4, -78.7], wa: [47.8, -120.7], wv: [38.6, -80.5],
  wi: [43.8, -88.8], wy: [43.1, -107.6], dc: [38.9, -77.0],
};

function haversineMilesLocal(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 3958.7613 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
}

export interface CatalogBrowseOptions {
  category: CatalogFilterCategoryId;
  query: string;
  center: { lat: number; lng: number };
  limit: number;
}

export interface CatalogBrowseResult {
  allMapPacks: RemoteCatalogPack[];
  hiddenKnowledgeCount: number;
  categoryCounts: Record<CatalogFilterCategoryId, number>;
  filtered: RemoteCatalogPack[];
  visible: RemoteCatalogPack[];
  hasMore: boolean;
  remainingCount: number;
}

const ALL_CATEGORY_RANK: Partial<Record<NormalizedCatalogProject, number>> = {
  basemap: 0,
  terrain: 1,
  'terrain-uhd': 2,
  routing: 3,
  streetzim: 4,
  addresses: 5,
  imagery: 6,
  trails: 7,
  pois: 8,
  boundaries: 9,
  landcover: 10,
  marinezim: 11,
  'marine-uhd': 12,
  ham: 13,
  viewer: 14,
};

export function filterAndPaginateRemoteCatalog(
  rawPacks: RemoteCatalogPack[],
  opts: CatalogBrowseOptions,
): CatalogBrowseResult {
  const normalized = rawPacks.map(normalizeRemoteCatalogPack);
  const allMapPacks = normalized.filter((p) => p.project !== 'knowledge');
  const hiddenKnowledgeCount = normalized.length - allMapPacks.length;

  const categoryCounts = Object.fromEntries(
    CATALOG_FILTER_CHIPS.map((c) => [c.id, 0]),
  ) as Record<CatalogFilterCategoryId, number>;
  categoryCounts.all = allMapPacks.length;
  for (const p of allMapPacks) {
    const key = p.project as CatalogFilterCategoryId;
    if (key in categoryCounts) {
      categoryCounts[key] += 1;
    }
  }

  const q = opts.query.trim().toLowerCase();
  const tokens = q ? q.split(/\s+/).filter(Boolean) : [];

  const matched = allMapPacks.filter((p) => {
    if (opts.category !== 'all' && p.project !== opts.category) return false;
    if (tokens.length === 0) return true;
    const label = getCatalogProjectLabel(p.project).toLowerCase();
    const hay = `${p.title} ${p.filename} ${p.region} ${p.project} ${label} ${p.layerKind ?? ''}`.toLowerCase();
    return tokens.every((tok) => hay.includes(tok));
  });

  const packDistanceMi = (p: RemoteCatalogPack): number => {
    if (p.bounds && p.bounds.length === 4) {
      const [w, s, e, n] = p.bounds;
      if (opts.center.lng >= w && opts.center.lng <= e && opts.center.lat >= s && opts.center.lat <= n) {
        return 0;
      }
      return haversineMilesLocal(opts.center.lat, opts.center.lng, (s + n) / 2, (w + e) / 2);
    }
    const m = `${p.region} ${p.filename}`.toLowerCase().match(/(?:^|[_-])us[_-]([a-z]{2})(?:[_.-]|$)/);
    if (m && m[1] in US_STATE_CENTROIDS) {
      const [lat, lon] = US_STATE_CENTROIDS[m[1]];
      return haversineMilesLocal(opts.center.lat, opts.center.lng, lat, lon);
    }
    return 99999;
  };

  const sorted = [...matched].sort((a, b) => {
    if (opts.category === 'all' && tokens.length === 0) {
      const aBase = a.project === 'basemap' ? 0 : 1;
      const bBase = b.project === 'basemap' ? 0 : 1;
      if (aBase !== bBase) return aBase - bBase;
    }
    const dDiff = packDistanceMi(a) - packDistanceMi(b);
    if (Math.abs(dDiff) > 5) return dDiff;

    if (a.project === 'routing' && b.project === 'routing') {
      const aHwy = isConusHighwayRoutingPack(a) ? 1 : 0;
      const bHwy = isConusHighwayRoutingPack(b) ? 1 : 0;
      if (aHwy !== bHwy) return aHwy - bHwy;
    }

    const rA = ALL_CATEGORY_RANK[a.project as NormalizedCatalogProject] ?? 99;
    const rB = ALL_CATEGORY_RANK[b.project as NormalizedCatalogProject] ?? 99;
    if (rA !== rB) return rA - rB;
    return a.filename.localeCompare(b.filename);
  });

  const safeLimit = Math.max(1, opts.limit);
  const visible = sorted.slice(0, safeLimit);
  const remainingCount = Math.max(0, sorted.length - visible.length);

  return {
    allMapPacks,
    hiddenKnowledgeCount,
    categoryCounts,
    filtered: sorted,
    visible,
    hasMore: remainingCount > 0,
    remainingCount,
  };
}
