import type { MapConfigLosPreset } from './los_profile';

export type CatalogLayerKind =
  | 'basemap'
  | 'terrazim'
  | 'streetzim'
  | 'trails'
  | 'imagery'
  | 'boundaries'
  | 'marinezim'
  | 'marine-s102-uhd'
  | 'pois'
  | 'ham'
  | 'landcover'
  | 'rf_clutter'
  | 'routing'
  | 'addresses'
  | 'viewer';

export interface CatalogLayerEntry {
  id: string;
  filename?: string;
  title: string;
  region?: string;
  layerKind: CatalogLayerKind;
  tier?: string;
  contentBase: string;
  mapConfigUrl: string;
  dataOnly: boolean;
  bounds?: [number, number, number, number];
  center?: [number, number];
  zoom?: number;
  minZoom?: number;
  maxZoom?: number;
  lidarMinZoom?: number;
  lidarMaxZoom?: number;
  s102MinZoom?: number;
  s102MaxZoom?: number;
  uhdBounds?: [number, number, number, number];
  uhdBoxes?: Array<[number, number, number, number]>;
  uhdLidarMaxZoom?: number;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  coverageUrl?: string;
  baseMaxZoom?: number;
  layerType?: string;
  overlaysBasePacks?: string[];
  losPresets?: MapConfigLosPreset[];
  sources?: Record<string, string | undefined>;
  mapConfig?: Record<string, unknown>;
  blake3Root?: string;
  sizeBytes?: number;
  addendumOf?: string;
  addendumSeq?: number;
  supersedes?: string;
  hasRouting?: boolean;
  routingModes?: string[];
  generator?: string;
  schemaVersion?: number;
  terrainEncoding?: string;
  terrainBaseShift?: number;
  terrainStepM?: number;
  tileSize?: number;
  tileHaloPx?: number;
  hasUncertaintyBand?: boolean;
  uncertaintyStepM?: number;
  verticalDatum?: string;
  elevationConvention?: string;
  vectorEncoding?: 'mlt' | 'mvt';
  s98CoverageMask?: boolean;
}

export interface PrimaryTerrainSelection {
  entry: CatalogLayerEntry;
  baseUrl: string;
  bounds: [number, number, number, number];
  center: [number, number];
  zoom?: number;
  minZoom?: number;
  maxZoom?: number;
  lidarMinZoom?: number;
  lidarMaxZoom?: number;
  s102MinZoom?: number;
  s102MaxZoom?: number;
  uhdBounds?: [number, number, number, number];
  uhdBoxes?: Array<[number, number, number, number]>;
  uhdLidarMaxZoom?: number;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  coverageUrl?: string;
  baseMaxZoom?: number;
  layerType?: string;
  overlaysBasePacks?: string[];
  losPresets?: MapConfigLosPreset[];
  backcountryPois?: string;
  backcountryPoisUrl?: string;
  hydrographyUrl?: string;
  sources?: Record<string, string | undefined>;
}

interface RawPackCandidate {
  id: string;
  filename?: string;
  title?: string;
  region?: string;
  project?: string;
  layerKind?: string;
  contentBase: string;
  bounds?: [number, number, number, number];
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  coverageUrl?: string;
  dataOnly?: boolean;
  blake3Root?: string;
  sizeBytes?: number;
  addendumOf?: string;
  addendumSeq?: number;
  supersedes?: string;
  hasRouting?: boolean;
  routingModes?: string[];
  generator?: string;
  schemaVersion?: number;
  terrainEncoding?: string;
  terrainBaseShift?: number;
  terrainStepM?: number;
  tileSize?: number;
  tileHaloPx?: number;
  hasUncertaintyBand?: boolean;
  uncertaintyStepM?: number;
  verticalDatum?: string;
  elevationConvention?: string;
  vectorEncoding?: 'mlt' | 'mvt';
  s98CoverageMask?: boolean;
}

const VALID_KINDS = new Set<CatalogLayerKind>([
  'basemap',
  'terrazim',
  'streetzim',
  'trails',
  'imagery',
  'boundaries',
  'marinezim',
  'marine-s102-uhd',
  'pois',
  'ham',
  'landcover',
  'rf_clutter',
  'routing',
  'addresses',
  'viewer',
]);

function resolveSameOriginUrl(raw: string, baseUrl: string): URL | null {
  try {
    const resolved = new URL(raw, baseUrl);
    if (typeof window !== 'undefined' && resolved.origin !== window.location.origin) {
      return null;
    }
    return resolved;
  } catch {
    return null;
  }
}

function normalizeContentBase(raw: string, baseUrl: string): string | null {
  const u = resolveSameOriginUrl(raw, baseUrl);
  if (!u) return null;
  let path = u.pathname;
  if (/\/[^/]+\.(html?|xml|json|zim)$/i.test(path)) {
    path = path.replace(/\/[^/]+$/, '/');
  }
  if (!path.endsWith('/')) {
    path += '/';
  }
  u.pathname = path;
  u.search = '';
  u.hash = '';
  return u.href;
}

function isBbox4(v: unknown): v is [number, number, number, number] {
  return (
    Array.isArray(v) &&
    v.length === 4 &&
    v.every((n) => typeof n === 'number' && Number.isFinite(n)) &&
    v[0] < v[2] &&
    v[1] < v[3]
  );
}

function isBboxList(v: unknown): Array<[number, number, number, number]> | undefined {
  if (!Array.isArray(v) || v.length === 0) return undefined;
  const boxes = v.filter((item): item is [number, number, number, number] => isBbox4(item));
  return boxes.length > 0 ? boxes : undefined;
}

function envelopeOfBoxes(
  boxes: Array<[number, number, number, number]>,
): [number, number, number, number] | undefined {
  if (boxes.length === 0) return undefined;
  let minW = Infinity;
  let minS = Infinity;
  let maxE = -Infinity;
  let maxN = -Infinity;
  for (const [w, s, e, n] of boxes) {
    if (w < minW) minW = w;
    if (s < minS) minS = s;
    if (e > maxE) maxE = e;
    if (n > maxN) maxN = n;
  }
  return minW < maxE && minS < maxN ? [minW, minS, maxE, maxN] : undefined;
}

function isLonLat(v: unknown): v is [number, number] {
  return (
    Array.isArray(v) &&
    v.length === 2 &&
    typeof v[0] === 'number' &&
    Number.isFinite(v[0]) &&
    typeof v[1] === 'number' &&
    Number.isFinite(v[1])
  );
}

function numOpt(v: unknown): number | undefined {
  return typeof v === 'number' && Number.isFinite(v) ? v : undefined;
}

export function isRoutingCapablePack(hints: {
  layerKind?: unknown;
  hasRouting?: unknown;
  generator?: unknown;
  id?: unknown;
  filename?: unknown;
}): boolean {
  const lk = typeof hints.layerKind === 'string' ? hints.layerKind.trim().toLowerCase() : '';
  if (lk === 'routing') return true;
  if (hints.hasRouting === true) return true;
  if (typeof hints.generator === 'string' && /^streetzim\b/i.test(hints.generator.trim())) {
    return true;
  }
  for (const v of [hints.id, hints.filename]) {
    if (typeof v === 'string' && /^osm[-_]/i.test(v.trim())) {
      return true;
    }
  }
  return false;
}

export function classifyLayerKind(hints: {
  layerKind?: unknown;
  project?: unknown;
  schema?: unknown;
  id?: unknown;
  filename?: unknown;
  title?: unknown;
  generator?: unknown;
  hasRouting?: unknown;
  sources?: Record<string, unknown>;
}): CatalogLayerKind {
  const lk = typeof hints.layerKind === 'string' ? hints.layerKind.trim().toLowerCase() : '';
  if (lk === 'streets') return 'streetzim';
  // Only short-circuit immediately on SPECIFIC non-terrazim kinds so a generic/fallback
  // 'terrazim' tag (e.g. from sliced packs) still runs schema/filename/title/sources checks.
  if (lk && lk !== 'terrazim' && VALID_KINDS.has(lk as CatalogLayerKind)) {
    return lk as CatalogLayerKind;
  }

  const proj = typeof hints.project === 'string' ? hints.project.trim().toLowerCase() : '';
  if (proj === 'streets') return 'streetzim';
  if (proj && proj !== 'terrazim' && VALID_KINDS.has(proj as CatalogLayerKind)) {
    return proj as CatalogLayerKind;
  }

  const schema = typeof hints.schema === 'string' ? hints.schema.toLowerCase() : '';
  if (schema.includes('basemap-config')) return 'basemap';
  if (schema.includes('viewer-config')) return 'viewer';
  if (schema.includes('routing-config')) return 'routing';
  if (schema.includes('addresses-config')) return 'addresses';
  if (schema.includes('trails-config')) return 'trails';
  if (schema.includes('pois-config')) return 'pois';
  if (schema.includes('imagery-config')) return 'imagery';
  if (schema.includes('boundaries-config')) return 'boundaries';
  if (schema.includes('rf-clutter-config')) return 'rf_clutter';
  const normToken = (v: unknown): string =>
    typeof v === 'string' ? v.trim().replace(/^(?:slice[_-])+/i, '') : '';
  const joined = [normToken(hints.id), normToken(hints.filename), typeof hints.title === 'string' ? hints.title : '']
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
  const isMarineUhdName =
    joined.includes('s102_uhd') ||
    joined.includes('s102-uhd') ||
    joined.includes('marine-s102-uhd') ||
    joined.includes('nosignal_marine_bathy_uhd');

  if (schema.includes('ham-config')) return 'ham';
  if (schema.includes('streetzim')) return 'streetzim';
  if (schema.includes('marinezim')) return isMarineUhdName ? 'marine-s102-uhd' : 'marinezim';

  if (
    joined.includes('nosignal_basemap') ||
    joined.includes('openmapzim_world_base') ||
    joined.includes('world_base') ||
    joined.includes('world base') ||
    joined.includes('basemap')
  ) {
    return 'basemap';
  }
  if (
    joined.includes('nosignal_viewer') ||
    joined.includes('nosignal_ui_') ||
    joined.includes('openmapzim_viewer') ||
    joined.includes('field viewer')
  ) {
    return 'viewer';
  }
  if (joined.includes('nosignal_routing')) return 'routing';
  if (joined.includes('nosignal_addresses')) return 'addresses';
  if (
    joined.includes('nosignal_streets') ||
    joined.includes('_streets_') ||
    joined.includes('osm streets') ||
    joined.includes('streetzim')
  ) {
    return 'streetzim';
  }
  if (
    joined.includes('s102_uhd') ||
    joined.includes('s102-uhd') ||
    joined.includes('marine-s102-uhd') ||
    joined.includes('nosignal_marine_bathy_uhd')
  ) {
    return 'marine-s102-uhd';
  }
  if (joined.includes('nosignal_marine') || joined.includes('marinezim')) return 'marinezim';
  if (
    joined.includes('nosignal_pois') ||
    joined.includes('nosignal pois') ||
    joined.includes('_pois_')
  ) {
    return 'pois';
  }
  if (joined.includes('nosignal_trails') || joined.includes('trails')) return 'trails';
  if (
    joined.includes('nosignal_imagery') ||
    joined.includes('imagery') ||
    joined.includes('satellite')
  ) {
    return 'imagery';
  }
  if (
    joined.includes('nosignal_lands') ||
    joined.includes('terrazim_public_lands') ||
    joined.includes('public_lands') ||
    joined.includes('public lands') ||
    joined.includes('boundaries') ||
    joined.includes('open parcels')
  ) {
    return 'boundaries';
  }
  if (
    joined.includes('nosignal_landcover') ||
    joined.includes('terrazim_landcover') ||
    joined.includes('landcover')
  ) {
    return 'landcover';
  }
  if (
    joined.includes('rf_clutter') ||
    joined.includes('rf clutter')
  ) {
    return 'rf_clutter';
  }
  if (
    joined.includes('ham_live') ||
    joined.includes('ham_callsigns') ||
    joined.includes('ham_static') ||
    joined.includes('rf_cell_deadzones') ||
    joined.includes('nosignal_ham_')
  ) {
    return 'ham';
  }
  if (joined.includes('nosignal_terrain')) return 'terrazim';

  const src = hints.sources ?? {};
  if (src.basemap || src.basemapVectors || src.basemapMvt) return 'basemap';
  if (src.trails || src.trailsGraph) return 'trails';
  if (src.imagery) return 'imagery';
  if (src.boundaries || src.parcels) return 'boundaries';
  if (src.pois && !src.terrainBase && !src.terrainLidar && !src.basemap) return 'pois';
  if (src.rfClutter || src.clutterTiles) return 'rf_clutter';
  if (src.hamStations || src.hamCallsigns || src.satellites) return 'ham';
  if (src.vector || src.openmaptiles) return 'streetzim';
  if (isRoutingCapablePack(hints)) return 'routing';
  if (src.terrainLidar || src.terrainBase) return 'terrazim';

  return 'terrazim';
}

function deriveArchiveId(rawId: string, contentBase: string, filename?: string): string {
  if (filename) {
    return filename.replace(/\.zim$/i, '');
  }
  const clean = rawId.trim().replace(/^urn:uuid:/i, '');
  try {
    const u = new URL(contentBase);
    const parts = u.pathname.split('/').filter(Boolean);
    if (parts.length > 0) {
      return parts[parts.length - 1];
    }
  } catch {
    // ignore
  }
  return clean || 'archive';
}

export class CatalogComposer {
  private readonly baseUrl: string;
  private entries: CatalogLayerEntry[] = [];
  public readonly activeLayerIds = new Set<string>();

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  }

  public getEntries(): CatalogLayerEntry[] {
    return [...this.entries];
  }

  public getEntriesByKind(kind: CatalogLayerKind): CatalogLayerEntry[] {
    return this.entries.filter((e) => e.layerKind === kind);
  }

  public getRoutingEntries(): CatalogLayerEntry[] {
    return this.entries.filter((e) => e.layerKind === 'routing' || e.hasRouting === true);
  }

  public getAddressEntries(): CatalogLayerEntry[] {
    return this.getEntriesByKind('addresses');
  }

  public isLayerActive(id: string): boolean {
    return this.activeLayerIds.has(id);
  }

  public setLayerActive(id: string, active: boolean): boolean {
    const exists = this.entries.some((e) => e.id === id);
    if (!exists) return false;
    if (active) {
      this.activeLayerIds.add(id);
    } else {
      this.activeLayerIds.delete(id);
    }
    return this.activeLayerIds.has(id);
  }

  public toggleLayer(id: string): boolean {
    const next = !this.activeLayerIds.has(id);
    return this.setLayerActive(id, next);
  }

  public setActiveLayers(ids: Iterable<string>): void {
    const known = new Set(this.entries.map((e) => e.id));
    this.activeLayerIds.clear();
    for (const id of ids) {
      if (known.has(id)) this.activeLayerIds.add(id);
    }
  }

  public getSelectedLayers(): CatalogLayerEntry[] {
    return this.entries.filter((e) => e.layerKind !== 'viewer' && this.activeLayerIds.has(e.id));
  }

  public getSelectedArchiveFilenames(): string[] {
    return this.getSelectedLayers().map((e) => e.filename ?? `${e.id}.zim`);
  }

  public async discover(
    endpoints: readonly string[] = ['/api/catalog.json', '/catalog/v2/entries'],
  ): Promise<CatalogLayerEntry[]> {
    const candidateMap = new Map<string, RawPackCandidate>();

    if (typeof window !== 'undefined' && window.location?.protocol === 'file:') {
      return this.getEntries();
    }
    for (const ep of endpoints) {
      const url = resolveSameOriginUrl(ep, this.baseUrl);
      if (!url) continue;
      if (url.pathname === '/catalog/v2/entries' && !url.search) {
        url.search = '?count=100';
      }
      try {
        const resp = await fetch(url.href, { cache: 'no-store' });
        if (!resp.ok) continue;
        const ctype = (resp.headers.get('content-type') ?? '').toLowerCase();
        const text = await resp.text();
        if (ctype.includes('xml') || text.trimStart().startsWith('<')) {
          for (const c of this.parseOpdsCatalogXml(text)) {
            if (!candidateMap.has(c.contentBase)) {
              candidateMap.set(c.contentBase, c);
            }
          }
        } else {
          for (const c of this.parseJsonCatalog(text)) {
            const prev = candidateMap.get(c.contentBase);
            candidateMap.set(c.contentBase, prev ? { ...prev, ...c } : c);
          }
        }
      } catch {
        // Endpoint unavailable; try next same-origin catalog endpoint
      }
    }

    const probed = await Promise.all(
      Array.from(candidateMap.values()).map((cand) => this.probeCandidate(cand)),
    );
    const nonNull = probed.filter((e): e is CatalogLayerEntry => e !== null);
    const supersededSet = new Set(
      nonNull
        .map((e) => e.supersedes?.trim().toLowerCase())
        .filter((s): s is string => Boolean(s)),
    );
    const filtered = nonNull.filter((e) => {
      const idLow = e.id.toLowerCase();
      const fnLow = e.filename?.toLowerCase();
      const b3Low = e.blake3Root?.toLowerCase();
      return !supersededSet.has(idLow) && (!fnLow || !supersededSet.has(fnLow)) && (!b3Low || !supersededSet.has(b3Low));
    });
    const resolved = filtered.sort((a, b) => {
      const aAdd = a.addendumOf ? 1 : 0;
      const bAdd = b.addendumOf ? 1 : 0;
      if (aAdd !== bAdd) return bAdd - aAdd;
      if (aAdd && bAdd) return (b.addendumSeq ?? 0) - (a.addendumSeq ?? 0);
      return a.id.localeCompare(b.id);
    });

    const prevKnown = new Set(this.entries.map((e) => e.id));
    this.entries = resolved;

    for (const entry of resolved) {
      if (entry.layerKind === 'viewer') continue;
      if (prevKnown.size === 0 || !prevKnown.has(entry.id)) {
        this.activeLayerIds.add(entry.id);
      }
    }

    return this.getEntries();
  }

  private parseJsonCatalog(rawText: string): RawPackCandidate[] {
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(rawText) as Record<string, unknown>;
    } catch {
      return [];
    }
    const packs = Array.isArray(parsed.packs) ? parsed.packs : [];
    const out: RawPackCandidate[] = [];
    for (const item of packs) {
      if (!item || typeof item !== 'object') continue;
      const p = item as Record<string, unknown>;
      const filename = typeof p.filename === 'string' ? p.filename.trim() : undefined;
      if (filename && filename.toLowerCase().startsWith('personal_tracks')) continue;
      const stem = filename ? filename.replace(/\.zim$/i, '') : undefined;
      const rawBase =
        typeof p.content_base === 'string' && p.content_base.trim()
          ? p.content_base.trim()
          : stem
            ? `/content/${stem}/`
            : null;
      if (!rawBase) continue;
      const contentBase = normalizeContentBase(rawBase, this.baseUrl);
      if (!contentBase) continue;
      const id = deriveArchiveId(stem ?? contentBase, contentBase, filename);
      if (id.toLowerCase().startsWith('personal_tracks')) continue;

      out.push({
        id,
        filename,
        title: typeof p.title === 'string' ? p.title : undefined,
        region: typeof p.region === 'string' ? p.region : undefined,
        project: typeof p.project === 'string' ? p.project : undefined,
        layerKind:
          typeof p.layerKind === 'string'
            ? p.layerKind
            : typeof p.layer_kind === 'string'
              ? p.layer_kind
              : undefined,
        contentBase,
        bounds: isBbox4(p.bounds) ? p.bounds : undefined,
        uhdCoverageBoxes: isBboxList(p.uhdCoverageBoxes ?? p.uhd_coverage_boxes ?? p.coverage_boxes),
        coverageUrl:
          typeof p.coverageUrl === 'string'
            ? p.coverageUrl
            : typeof p.coverage_url === 'string'
              ? p.coverage_url
              : undefined,
        dataOnly: typeof p.data_only === 'boolean' ? p.data_only : undefined,
        blake3Root: typeof p.blake3_root === 'string' ? p.blake3_root : undefined,
        sizeBytes: numOpt(p.size_bytes),
        addendumOf: typeof p.addendum_of === 'string' ? p.addendum_of : typeof p.addendumOf === 'string' ? p.addendumOf : undefined,
        addendumSeq: numOpt(p.addendum_seq ?? p.addendumSeq),
        supersedes: typeof p.supersedes === 'string' ? p.supersedes : undefined,
        hasRouting:
          typeof p.hasRouting === 'boolean'
            ? p.hasRouting
            : typeof p.has_routing === 'boolean'
              ? p.has_routing
              : undefined,
        routingModes: Array.isArray(p.routingModes ?? p.routing_modes)
          ? ((p.routingModes ?? p.routing_modes) as unknown[]).filter(
              (m): m is string => typeof m === 'string' && m.trim().length > 0,
            )
          : undefined,
        generator: typeof p.generator === 'string' ? p.generator : undefined,
      });
    }
    return out;
  }

  private parseOpdsCatalogXml(rawXml: string): RawPackCandidate[] {
    if (typeof DOMParser === 'undefined') return [];
    const doc = new DOMParser().parseFromString(rawXml, 'application/xml');
    if (doc.documentElement?.localName === 'parsererror') return [];

    const out: RawPackCandidate[] = [];
    const entryEls = Array.from(doc.getElementsByTagName('*')).filter(
      (el) => el.localName === 'entry',
    );
    for (const entryEl of entryEls) {
      let idText = '';
      let titleText = '';
      let nameText = '';
      const links: Array<{ href: string; type: string; rel: string }> = [];

      for (let i = 0; i < entryEl.children.length; i++) {
        const ch = entryEl.children[i];
        if (ch.localName === 'id') idText = (ch.textContent ?? '').trim();
        else if (ch.localName === 'title') titleText = (ch.textContent ?? '').trim();
        else if (ch.localName === 'name') nameText = (ch.textContent ?? '').trim();
        else if (ch.localName === 'link') {
          const href = ch.getAttribute('href')?.trim() ?? '';
          if (href) {
            links.push({
              href,
              type: (ch.getAttribute('type') ?? '').toLowerCase(),
              rel: (ch.getAttribute('rel') ?? '').toLowerCase(),
            });
          }
        }
      }

      const contentLink =
        links.find((l) => l.type.includes('html') && !l.rel.includes('acquisition')) ??
        links.find((l) => l.href.includes('/content/')) ??
        links.find((l) => l.rel === 'alternate') ??
        links[0];
      if (!contentLink) continue;

      const contentBase = normalizeContentBase(contentLink.href, this.baseUrl);
      if (!contentBase) continue;

      const id = deriveArchiveId(nameText || idText, contentBase);
      if (id.toLowerCase().startsWith('personal_tracks')) continue;

      out.push({
        id,
        title: titleText || nameText || id,
        contentBase,
      });
    }
    return out;
  }

  private async probeCandidate(cand: RawPackCandidate): Promise<CatalogLayerEntry | null> {
    const mapCfgUrl = resolveSameOriginUrl('map-config.json', cand.contentBase);
    if (!mapCfgUrl) return null;

    let cfg: Record<string, unknown> = {};
    try {
      const resp = await fetch(mapCfgUrl.href, { cache: 'no-store' });
      if (resp.ok) {
        const parsed = (await resp.json()) as unknown;
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          cfg = parsed as Record<string, unknown>;
        }
      }
    } catch {
      // Missing map-config.json falls back to catalog metadata
    }

    const rawSources =
      cfg.sources && typeof cfg.sources === 'object' && !Array.isArray(cfg.sources)
        ? ({ ...(cfg.sources as Record<string, string | undefined>) })
        : undefined;
    const sources: Record<string, string | undefined> | undefined =
      typeof cfg.tilePathTemplate === 'string' && cfg.tilePathTemplate.trim()
        ? { terrainLidar: cfg.tilePathTemplate.trim(), ...(rawSources ?? {}) }
        : rawSources;

    const generator =
      (typeof cfg.generator === 'string' && cfg.generator.trim()) ||
      (typeof cand.generator === 'string' && cand.generator.trim()) ||
      undefined;
    const rawHasRouting =
      typeof cfg.hasRouting === 'boolean'
        ? cfg.hasRouting
        : typeof cfg.has_routing === 'boolean'
          ? cfg.has_routing
          : cand.hasRouting;
    const layerKind = classifyLayerKind({
      layerKind: cfg.layerKind ?? cand.layerKind,
      project: cfg.project ?? cand.project,
      schema: cfg.schema,
      id: cand.id,
      filename: cand.filename,
      title: cfg.title ?? cand.title,
      generator,
      hasRouting: rawHasRouting,
      sources,
    });
    const hasRouting = isRoutingCapablePack({
      layerKind,
      hasRouting: rawHasRouting,
      generator,
      id: cand.id,
      filename: cand.filename,
    });
    const rawModes = cfg.routingModes ?? cfg.routing_modes ?? cand.routingModes;
    const routingModes = Array.isArray(rawModes)
      ? rawModes.filter((m): m is string => typeof m === 'string' && m.trim().length > 0)
      : undefined;

    const layerType =
      typeof cfg.layerType === 'string' && cfg.layerType.trim()
        ? cfg.layerType.trim().toLowerCase()
        : typeof cfg.layer_type === 'string' && cfg.layer_type.trim()
          ? cfg.layer_type.trim().toLowerCase()
          : undefined;
    const isTerrainUhd =
      layerType === 'terrain-uhd' ||
      (typeof cfg.tier === 'string' && cfg.tier.trim().toLowerCase() === 'terrain-uhd') ||
      cand.id.toLowerCase().includes('terrain_uhd_') ||
      Boolean(cand.filename && cand.filename.toLowerCase().includes('terrain_uhd_'));

    const uhdBoxes =
      isBboxList(cfg.boxes) ??
      isBboxList(cfg.uhdCoverageBoxes) ??
      (Array.isArray(cfg.uhdBounds) && cfg.uhdBounds.length > 0 && Array.isArray(cfg.uhdBounds[0])
        ? isBboxList(cfg.uhdBounds)
        : undefined);
    const uhdBounds = isBbox4(cfg.uhdBounds)
      ? cfg.uhdBounds
      : uhdBoxes
        ? envelopeOfBoxes(uhdBoxes)
        : isTerrainUhd && isBbox4(cfg.bounds)
          ? cfg.bounds
          : undefined;

    const bounds = isBbox4(cfg.bounds) ? cfg.bounds : (uhdBounds ?? cand.bounds);
    const center = isLonLat(cfg.center)
      ? cfg.center
      : bounds
        ? ([(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2] as [number, number])
        : undefined;

    const isSliceArchive =
      /^slice[_-]/i.test(cand.id) || Boolean(cand.filename && /^slice[_-]/i.test(cand.filename));
    let resolvedSources = sources;
    if (isSliceArchive) {
      if (layerKind === 'imagery' && !resolvedSources?.imagery && !resolvedSources?.tiles) {
        resolvedSources = { ...(resolvedSources ?? {}), imagery: 'tiles/imagery/{z}/{x}/{y}.webp' };
      } else if (layerKind === 'streetzim' && !resolvedSources?.vector && !resolvedSources?.openmaptiles && !resolvedSources?.tiles) {
        resolvedSources = { ...(resolvedSources ?? {}), vector: 'tiles/streets/{z}/{x}/{y}.pbf' };
      } else if (layerKind === 'terrazim' && !resolvedSources?.terrainBase && !resolvedSources?.terrainLidar) {
        resolvedSources = {
          ...(resolvedSources ?? {}),
          terrainBase: 'tiles/terrain-base/{z}/{x}/{y}.webp',
          terrainLidar: 'tiles/terrain-lidar/{z}/{x}/{y}.webp',
        };
      }
    }
    const inferredZoomMatch = /_z(\d{1,2})(?:[_.-]|$)/i.exec(cand.filename ?? cand.id);
    const inferredMaxZoom = inferredZoomMatch ? Number(inferredZoomMatch[1]) : undefined;

    const minZoom = numOpt(cfg.minZoom) ?? numOpt(cfg.terrainMinZoom);
    const maxZoom =
      numOpt(cfg.maxZoom) ??
      numOpt(cfg.lidarMaxZoom) ??
      numOpt(cfg.uhdLidarMaxZoom) ??
      (layerKind === 'imagery' ? inferredMaxZoom : undefined);
    const uhdLidarMaxZoom = numOpt(cfg.uhdLidarMaxZoom) ?? (isTerrainUhd ? maxZoom : undefined);
    const lidarMinZoom = numOpt(cfg.lidarMinZoom) ?? (isTerrainUhd ? (minZoom ?? 16) : undefined);
    const lidarMaxZoom = numOpt(cfg.lidarMaxZoom) ?? (isTerrainUhd ? (uhdLidarMaxZoom ?? maxZoom ?? 16) : undefined);
    const baseMaxZoom =
      numOpt(cfg.baseMaxZoom) ?? numOpt(cfg.terrainMaxZoom) ?? (isTerrainUhd ? 15 : undefined);
    const overlaysBasePacks = Array.isArray(cfg.overlaysBasePacks)
      ? cfg.overlaysBasePacks.filter((s): s is string => typeof s === 'string' && s.trim().length > 0)
      : undefined;

    return {
      id: cand.id,
      filename: cand.filename,
      title: (typeof cfg.title === 'string' && cfg.title.trim()) || cand.title || cand.id,
      region: (typeof cfg.region === 'string' && cfg.region.trim()) || cand.region,
      layerKind,
      layerType,
      tier: typeof cfg.tier === 'string' && cfg.tier.trim() ? cfg.tier.trim() : (isTerrainUhd ? 'terrain-uhd' : undefined),
      contentBase: cand.contentBase,
      mapConfigUrl: mapCfgUrl.href,
      dataOnly: typeof cfg.dataOnly === 'boolean' ? cfg.dataOnly : Boolean(cand.dataOnly || isTerrainUhd),
      bounds,
      center,
      zoom: numOpt(cfg.zoom),
      minZoom,
      maxZoom,
      lidarMinZoom,
      lidarMaxZoom,
      s102MinZoom: numOpt(cfg.s102MinZoom),
      s102MaxZoom: numOpt(cfg.s102MaxZoom),
      uhdBounds,
      uhdBoxes,
      uhdLidarMaxZoom,
      uhdCoverageBoxes:
        isBboxList(cfg.uhdCoverageBoxes ?? cfg.coverage_boxes) ?? cand.uhdCoverageBoxes,
      coverageUrl:
        (typeof cfg.coverageUrl === 'string' && cfg.coverageUrl.trim()) || cand.coverageUrl,
      baseMaxZoom,
      overlaysBasePacks,
      losPresets: Array.isArray(cfg.losPresets) ? (cfg.losPresets as MapConfigLosPreset[]) : undefined,
      sources: resolvedSources,
      mapConfig: Object.keys(cfg).length > 0 ? cfg : undefined,
      blake3Root: cand.blake3Root,
      sizeBytes: cand.sizeBytes,
      addendumOf: (typeof cfg.addendumOf === 'string' ? cfg.addendumOf : typeof cfg.addendum_of === 'string' ? cfg.addendum_of : undefined) ?? cand.addendumOf,
      addendumSeq: numOpt(cfg.addendumSeq ?? cfg.addendum_seq) ?? cand.addendumSeq,
      supersedes: (typeof cfg.supersedes === 'string' ? cfg.supersedes : undefined) ?? cand.supersedes,
      ...(hasRouting ? { hasRouting: true } : {}),
      ...(routingModes && routingModes.length > 0 ? { routingModes } : {}),
      ...(generator ? { generator } : {}),
      ...(numOpt(cfg.schemaVersion) !== undefined ? { schemaVersion: numOpt(cfg.schemaVersion) } : {}),
      ...(typeof cfg.terrainEncoding === 'string' && cfg.terrainEncoding.trim()
        ? { terrainEncoding: cfg.terrainEncoding.trim() }
        : {}),
      ...(numOpt(cfg.terrainBaseShift) !== undefined ? { terrainBaseShift: numOpt(cfg.terrainBaseShift) } : {}),
      ...(numOpt(cfg.terrainStepM) !== undefined ? { terrainStepM: numOpt(cfg.terrainStepM) } : {}),
      ...(numOpt(cfg.tileSize) !== undefined ? { tileSize: numOpt(cfg.tileSize) } : {}),
      ...(numOpt(cfg.tileHaloPx) !== undefined ? { tileHaloPx: numOpt(cfg.tileHaloPx) } : {}),
      ...(typeof cfg.hasUncertaintyBand === 'boolean' ? { hasUncertaintyBand: cfg.hasUncertaintyBand } : {}),
      ...(numOpt(cfg.uncertaintyStepM) !== undefined ? { uncertaintyStepM: numOpt(cfg.uncertaintyStepM) } : {}),
      ...(typeof cfg.verticalDatum === 'string' && cfg.verticalDatum.trim()
        ? { verticalDatum: cfg.verticalDatum.trim() }
        : {}),
      ...(typeof cfg.elevationConvention === 'string' && cfg.elevationConvention.trim()
        ? { elevationConvention: cfg.elevationConvention.trim() }
        : {}),
      ...(cfg.vectorEncoding === 'mlt' || cfg.vectorEncoding === 'mvt'
        ? { vectorEncoding: cfg.vectorEncoding }
        : {}),
      ...(typeof cfg.s98CoverageMask === 'boolean' ? { s98CoverageMask: cfg.s98CoverageMask } : {}),
    };
  }

  public applyInitialSelection(_primaryTerrain?: CatalogLayerEntry | null): void {
    for (const entry of this.entries) {
      if (entry.layerKind !== 'viewer') {
        this.activeLayerIds.add(entry.id);
      }
    }
  }

  public selectActiveRegionGroup(primaryTerrain: CatalogLayerEntry): void {
    this.activeLayerIds.add(primaryTerrain.id);
  }

  public selectPrimaryTerrainArchive(preferredIdOrRegion?: string): PrimaryTerrainSelection | null {
    const terrainEntries = this.entries.filter((e) => e.layerKind === 'terrazim');
    if (terrainEntries.length === 0) return null;

    let selected: CatalogLayerEntry | undefined;
    if (preferredIdOrRegion) {
      const q = preferredIdOrRegion.trim().toLowerCase();
      selected = terrainEntries.find(
        (e) => e.id.toLowerCase() === q || (e.region ?? '').toLowerCase() === q,
      );
    }
    if (!selected) {
      const isUhdOverlay = (e: CatalogLayerEntry): boolean =>
        e.layerType === 'terrain-uhd' || e.tier === 'terrain-uhd' || (e.minZoom ?? 8) >= 16;
      selected =
        terrainEntries.find((e) => this.activeLayerIds.has(e.id) && !isUhdOverlay(e) && Boolean(e.bounds)) ??
        terrainEntries.find((e) => !isUhdOverlay(e) && Boolean(e.bounds)) ??
        terrainEntries.find((e) => this.activeLayerIds.has(e.id) && Boolean(e.bounds)) ??
        terrainEntries.find((e) => Boolean(e.bounds)) ??
        terrainEntries[0];
    }

    const bounds: [number, number, number, number] = selected.bounds ?? [-119.65, 37.70, -119.50, 37.78];
    const center: [number, number] = selected.center ?? [
      (bounds[0] + bounds[2]) / 2,
      (bounds[1] + bounds[3]) / 2,
    ];

    const poisRel = selected.sources?.backcountryPois ?? selected.sources?.pois ?? 'data/backcountry_pois.geojson';
    const poisUrl = resolveSameOriginUrl(poisRel, selected.contentBase)?.href;
    const hydroRel = selected.sources?.hydrography;
    const hydroUrl = hydroRel ? resolveSameOriginUrl(hydroRel, selected.contentBase)?.href : undefined;

    return {
      entry: selected,
      baseUrl: selected.contentBase,
      bounds,
      center,
      zoom: selected.zoom,
      minZoom: selected.minZoom,
      maxZoom: selected.maxZoom,
      lidarMinZoom: selected.lidarMinZoom,
      lidarMaxZoom: selected.lidarMaxZoom,
      uhdBounds: selected.uhdBounds,
      uhdBoxes: selected.uhdBoxes,
      uhdLidarMaxZoom: selected.uhdLidarMaxZoom,
      baseMaxZoom: selected.baseMaxZoom,
      layerType: selected.layerType,
      overlaysBasePacks: selected.overlaysBasePacks,
      losPresets: selected.losPresets,
      backcountryPois: poisRel,
      backcountryPoisUrl: poisUrl,
      hydrographyUrl: hydroUrl,
      sources: selected.sources,
    };
  }
}
