export const IMAGERY_SOURCE_ID = 'terrazim-imagery';
export const IMAGERY_LAYER_ID = 'terrazim-imagery-layer';

export type ImageryTier = 'regional' | 'land-uhd' | 'coastal-uhd';
export type ImageryLayerType = 'imagery-regional' | 'imagery-land-uhd' | 'imagery-coastal-uhd';
export type ImageryDedupOwner = 'coastal' | 'land';

export const IMAGERY_RANK_REGIONAL = 28;
export const IMAGERY_RANK_LAND_UHD = 30;
export const IMAGERY_RANK_COASTAL_UHD = 31;

export interface ImageryUhdZoomLayer {
  zoom: number;
  sourceId: string;
  layerId: string;
  bounds: [number, number, number, number];
}

export interface ImageryAddendumLayer {
  id: string;
  sourceId: string;
  layerId: string;
  tileTemplate: string;
  addendumSeq: number;
  minZoom: number;
  maxZoom: number;
  bounds: [number, number, number, number] | null;
}

export interface ImageryStatus {
  foundSibling: boolean;
  loaded: boolean;
  visible: boolean;
  opacity: number;
  schema: string | null;
  siblingTitle: string | null;
  tileTemplate: string | null;
  minZoom: number;
  maxZoom: number;
  uhdMaxZoom: number | null;
  uhdTileCount: number;
  uhdLayers: ImageryUhdZoomLayer[];
  uhdCoverageBoxes: Array<[number, number, number, number]>;
  addendumLayers?: ImageryAddendumLayer[];
  bounds: [number, number, number, number] | null;
  attribution: string;
  license: string | null;
  commercialUseAllowed: boolean | null;
  tier: ImageryTier | null;
  layerType: ImageryLayerType | null;
  priorityRank: number;
  dedupOwner: ImageryDedupOwner | null;
  eoxTiles: number;
  usgsTiles: number;
}

export interface ImagerySiblingConfig {
  schema?: string;
  region?: string;
  title?: string;
  bounds?: [number, number, number, number];
  minZoom?: number;
  maxZoom?: number;
  attribution?: string;
  eoxAttribution?: string;
  usgsAttribution?: string;
  license?: string;
  commercialUseAllowed?: boolean;
  commercial_use_allowed?: boolean;
  layerKind?: string;
  layer_kind?: string;
  layerType?: string;
  layer_type?: string;
  tier?: string;
  priorityRank?: number;
  priority_rank?: number;
  dedupOwner?: string;
  dedup_owner?: string;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  uhd_coverage_boxes?: Array<[number, number, number, number]>;
  sourcesList?: unknown[];
  sources_list?: unknown[];
  counts?: {
    eox_tiles?: number;
    usgs_tiles?: number;
    total_tiles?: number;
  };
  uhd?: {
    minZoom?: number;
    maxZoom?: number;
    bounds?: [number, number, number, number];
    zoomBounds?: Record<string, [number, number, number, number]>;
    tileCount?: number;
    source?: string;
  };
  sources?: {
    imagery?: string;
    tiles?: string;
  };
  addendumOf?: string;
  addendum_of?: string;
  addendumSeq?: number;
  addendum_seq?: number;
}

function isValidBbox(b: unknown): b is [number, number, number, number] {
  return (
    Array.isArray(b) &&
    b.length === 4 &&
    b.every((v) => typeof v === 'number' && Number.isFinite(v))
  );
}

function normalizeImageryTier(raw?: string | null): ImageryTier | null {
  const s = raw?.trim().toLowerCase();
  if (!s) return null;
  if (s === 'coastal-uhd' || s === 'imagery-coastal-uhd' || s === 'coastal') return 'coastal-uhd';
  if (s === 'land-uhd' || s === 'imagery-land-uhd' || s === 'land' || s === 'uhd') return 'land-uhd';
  if (s === 'regional' || s === 'imagery-regional' || s === 'base') return 'regional';
  return null;
}

function tierToLayerType(tier: ImageryTier | null): ImageryLayerType | null {
  if (tier === 'coastal-uhd') return 'imagery-coastal-uhd';
  if (tier === 'land-uhd') return 'imagery-land-uhd';
  if (tier === 'regional') return 'imagery-regional';
  return null;
}

function normalizeDedupOwner(raw?: string | null): ImageryDedupOwner | null {
  const s = raw?.trim().toLowerCase();
  if (s === 'coastal') return 'coastal';
  if (s === 'land') return 'land';
  return null;
}

/**
 * Resolves explicit MapLibre stacking rank for an imagery layer:
 *   28 = imagery-regional (Sentinel-2 cloudless / base z0-z14)
 *   30 = imagery-land-uhd (Land/Shore UHD z15-z18, also legacy v1 default)
 *   31 = imagery-coastal-uhd (Coastal UHD z15-z18, wins shoreline seams)
 */
export function resolveImageryLayerRank(meta?: {
  priorityRank?: number | null;
  tier?: string | null;
  layerType?: string | null;
  layerId?: string | null;
}): number {
  if (
    typeof meta?.priorityRank === 'number' &&
    Number.isFinite(meta.priorityRank) &&
    meta.priorityRank >= IMAGERY_RANK_REGIONAL &&
    meta.priorityRank <= 34
  ) {
    return Math.round(meta.priorityRank);
  }
  const tier = normalizeImageryTier(meta?.tier ?? meta?.layerType);
  if (tier === 'coastal-uhd') return IMAGERY_RANK_COASTAL_UHD;
  if (tier === 'land-uhd') return IMAGERY_RANK_LAND_UHD;
  if (tier === 'regional') return IMAGERY_RANK_REGIONAL;

  const id = (meta?.layerId ?? '').toLowerCase();
  if (id.includes('coastal')) return IMAGERY_RANK_COASTAL_UHD;
  if (id.includes('regional')) return IMAGERY_RANK_REGIONAL;
  return IMAGERY_RANK_LAND_UHD;
}

/**
 * Accurate attribution fallback reflecting source license (never mislabels
 * 2018-2025 EOX Sentinel-2 cloudless as CC-BY 4.0; it is CC-BY-NC-SA 4.0).
 */
export function resolveImageryAttribution(cfg: ImagerySiblingConfig): string {
  const explicit = cfg.attribution?.trim();
  if (explicit) return explicit;

  const parts: string[] = [];
  if (cfg.eoxAttribution?.trim()) parts.push(cfg.eoxAttribution.trim());
  if (cfg.usgsAttribution?.trim()) parts.push(cfg.usgsAttribution.trim());
  if (parts.length > 0) return parts.join(' · ');

  const eoxTiles = cfg.counts?.eox_tiles ?? 0;
  const usgsTiles = cfg.counts?.usgs_tiles ?? 0;
  const license = cfg.license?.trim();

  if (eoxTiles > 0 && usgsTiles === 0) {
    return 'Sentinel-2 cloudless 2023 by EOX IT Services GmbH (CC-BY-NC-SA 4.0)';
  }
  if (eoxTiles === 0 && usgsTiles > 0) {
    return license
      ? `USDA NAIP / USGS / NOAA Imagery (${license})`
      : 'USDA NAIP / USGS Imagery (Public Domain)';
  }
  if (license && eoxTiles === 0) {
    const srcLabel = cfg.uhd?.source?.trim() || cfg.title?.trim() || 'Aerial / Satellite Imagery';
    return `${srcLabel} (${license})`;
  }
  if (license) {
    return `Sentinel-2 cloudless 2023 by EOX IT Services GmbH (CC-BY-NC-SA 4.0) · USDA NAIP / USGS (${license})`;
  }
  return 'Sentinel-2 cloudless 2023 by EOX IT Services GmbH (CC-BY-NC-SA 4.0) · USDA NAIP / USGS (Public Domain)';
}

export function parseImagerySiblingConfig(
  cfg: ImagerySiblingConfig,
  opts: {
    configUrl: string;
    addendumLayers?: ImageryAddendumLayer[];
  },
): ImageryStatus {
  const u = new URL(opts.configUrl);
  const isSliceArchive = /\/slice[_-]/i.test(u.pathname);
  const relTemplate =
    cfg.sources?.imagery ??
    cfg.sources?.tiles ??
    (isSliceArchive ? 'tiles/imagery/{z}/{x}/{y}.webp' : 'tiles/{z}/{x}/{y}.webp');
  const inferredZoomMatch = /_z(\d{1,2})(?:[_./-]|$)/i.exec(u.pathname);
  const inferredMaxZoom = inferredZoomMatch ? Number(inferredZoomMatch[1]) : undefined;
  const dirHref = new URL('.', u.href).href;
  const tileTemplate = normalizeTileTemplate(relTemplate, dirHref);
  const attribution = resolveImageryAttribution(cfg);

  const uhdLayers: ImageryUhdZoomLayer[] = [];
  if (cfg.uhd?.zoomBounds) {
    for (const zKey of Object.keys(cfg.uhd.zoomBounds).sort((a, b) => Number(a) - Number(b))) {
      const z = Number(zKey);
      const zb = cfg.uhd.zoomBounds[zKey];
      if (Number.isFinite(z) && isValidBbox(zb)) {
        uhdLayers.push({
          zoom: z,
          sourceId: `${IMAGERY_SOURCE_ID}-uhd-z${z}`,
          layerId: `${IMAGERY_LAYER_ID}-uhd-z${z}`,
          bounds: zb,
        });
      }
    }
  }
  const uhdMaxZoom =
    uhdLayers.length > 0 ? Math.max(...uhdLayers.map((l) => l.zoom)) : (cfg.uhd?.maxZoom ?? null);

  const rawBoxes = cfg.uhdCoverageBoxes ?? cfg.uhd_coverage_boxes;
  const uhdCoverageBoxes: Array<[number, number, number, number]> = Array.isArray(rawBoxes)
    ? rawBoxes.filter(isValidBbox)
    : [];

  const rawLayerType = cfg.layerType ?? cfg.layer_type ?? null;
  const tier = normalizeImageryTier(cfg.tier ?? rawLayerType);
  const layerType = tierToLayerType(tier);
  const rawPriority = cfg.priorityRank ?? cfg.priority_rank;
  const priorityRank = resolveImageryLayerRank({
    priorityRank: typeof rawPriority === 'number' ? rawPriority : null,
    tier,
    layerType: rawLayerType,
  });
  const dedupOwner = normalizeDedupOwner(cfg.dedupOwner ?? cfg.dedup_owner);
  const license = cfg.license?.trim() || null;
  const rawCommercial = cfg.commercialUseAllowed ?? cfg.commercial_use_allowed;
  const commercialUseAllowed = typeof rawCommercial === 'boolean' ? rawCommercial : null;

  return {
    foundSibling: true,
    loaded: true,
    visible: true,
    opacity: 0.75,
    schema: cfg.schema?.trim() || null,
    siblingTitle: cfg.title ?? 'Satellite & Aerial Imagery ZIM',
    tileTemplate,
    minZoom: cfg.minZoom ?? 0,
    maxZoom: cfg.maxZoom ?? inferredMaxZoom ?? 15,
    uhdMaxZoom,
    uhdTileCount: cfg.uhd?.tileCount ?? 0,
    uhdLayers,
    uhdCoverageBoxes,
    addendumLayers: opts.addendumLayers ?? [],
    bounds: isValidBbox(cfg.bounds) ? cfg.bounds : null,
    attribution,
    license,
    commercialUseAllowed,
    tier,
    layerType,
    priorityRank,
    dedupOwner,
    eoxTiles: cfg.counts?.eox_tiles ?? 0,
    usgsTiles: cfg.counts?.usgs_tiles ?? 0,
  };
}

function normalizeTileTemplate(relOrUrl: string, dirHref: string): string {
  return new URL(relOrUrl, dirHref).href
    .replace(/%7Bz%7D/gi, '{z}')
    .replace(/%7Bx%7D/gi, '{x}')
    .replace(/%7By%7D/gi, '{y}');
}

function isLoopbackHost(hostname: string): boolean {
  const h = hostname.toLowerCase();
  return h === '127.0.0.1' || h === 'localhost' || h === '[::1]' || h === '::1';
}

export class ImageryZimBridge {
  private readonly baseUrl: string;
  private status: ImageryStatus = {
    foundSibling: false,
    loaded: false,
    visible: false,
    opacity: 0.75,
    schema: null,
    siblingTitle: null,
    tileTemplate: null,
    minZoom: 0,
    maxZoom: 15,
    uhdMaxZoom: null,
    uhdTileCount: 0,
    uhdLayers: [],
    uhdCoverageBoxes: [],
    bounds: null,
    attribution: '',
    license: null,
    commercialUseAllowed: null,
    tier: null,
    layerType: null,
    priorityRank: IMAGERY_RANK_LAND_UHD,
    dedupOwner: null,
    eoxTiles: 0,
    usgsTiles: 0,
  };

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  }

  getStatus(visibleOverride?: boolean, opacityOverride?: number): ImageryStatus {
    return {
      ...this.status,
      visible:
        visibleOverride !== undefined
          ? visibleOverride && this.status.loaded
          : this.status.visible,
      opacity: opacityOverride !== undefined ? opacityOverride : this.status.opacity,
    };
  }

  private getExplicitUrl(): string | undefined {
    if (typeof window === 'undefined') return undefined;
    const raw = new URLSearchParams(window.location.search).get('imagery_url');
    const trimmed = raw?.trim();
    return trimmed ? trimmed : undefined;
  }

  private isKiwixOrNomadContext(): boolean {
    if (typeof window === 'undefined') return false;
    return (
      window.location.protocol === 'zim:' ||
      window.location.pathname.includes('/content/') ||
      window.location.search.includes('probe_imagery=1')
    );
  }

  async init(opts?: {
    region?: string;
    siblingConfigUrl?: string;
    addendumConfigUrls?: string[];
    skipSpeculativeProbes?: boolean;
  }): Promise<ImageryStatus> {
    const region = opts?.region?.trim() ?? '';
    const regionUnder = region.replace(/-/g, '_');
    const explicitUrl = this.getExplicitUrl();
    const candidates: string[] = [];

    if (explicitUrl) {
      candidates.push(explicitUrl);
    } else if (opts?.siblingConfigUrl) {
      candidates.push(opts.siblingConfigUrl);
      if (!opts.skipSpeculativeProbes && this.isKiwixOrNomadContext()) {
        if (region) {
          candidates.push(`../nosignal_imagery_${region}/map-config.json`);
          candidates.push(`../terrazim_imagery_${region}/map-config.json`);
        }
        if (regionUnder && regionUnder !== region) {
          candidates.push(`../nosignal_imagery_${regionUnder}/map-config.json`);
          candidates.push(`../terrazim_imagery_${regionUnder}/map-config.json`);
        }
        candidates.push('../nosignal_imagery/map-config.json');
        candidates.push('../terrazim_imagery/map-config.json');
      }
    } else if (!opts?.skipSpeculativeProbes && this.isKiwixOrNomadContext()) {
      if (region) {
        candidates.push(`../terrazim_imagery_${region}/map-config.json`);
      }
      if (regionUnder && regionUnder !== region) {
        candidates.push(`../terrazim_imagery_${regionUnder}/map-config.json`);
      }
      candidates.push('../terrazim_imagery/map-config.json');
      candidates.push('/content/terrazim_imagery/map-config.json');
    }

    for (const cand of candidates) {
      try {
        let u = new URL(cand, this.baseUrl);
        if (!u.pathname.endsWith('.json') && u.pathname.endsWith('/')) {
          u = new URL('map-config.json', u.href);
        }
        if (typeof window !== 'undefined') {
          const sameOrigin = u.origin === window.location.origin;
          const explicitLoopback =
            Boolean(explicitUrl) &&
            (u.protocol === 'http:' || u.protocol === 'https:') &&
            isLoopbackHost(u.hostname);
          if (!sameOrigin && !explicitLoopback) {
            continue;
          }
        }
        const cfgResp = await fetch(u.href);
        if (!cfgResp.ok) {
          continue;
        }
        const cfg = (await cfgResp.json()) as ImagerySiblingConfig;

        const addendumLayers: ImageryAddendumLayer[] = [];
        for (const aUrlRaw of opts?.addendumConfigUrls ?? []) {
          try {
            const au = new URL(aUrlRaw, this.baseUrl);
            if (typeof window !== 'undefined' && au.origin !== window.location.origin) continue;
            const aResp = await fetch(au.href);
            if (!aResp.ok) continue;
            const aCfg = (await aResp.json()) as ImagerySiblingConfig;
            const aRel = aCfg.sources?.imagery ?? aCfg.sources?.tiles ?? 'tiles/{z}/{x}/{y}.webp';
            const aSeq = Number(aCfg.addendumSeq ?? aCfg.addendum_seq ?? 0) || 0;
            const aId = `${IMAGERY_SOURCE_ID}-add-${aSeq}-${addendumLayers.length}`;
            addendumLayers.push({
              id: aId,
              sourceId: aId,
              layerId: `${IMAGERY_LAYER_ID}-add-${aSeq}-${addendumLayers.length}`,
              tileTemplate: normalizeTileTemplate(aRel, new URL('.', au.href).href),
              addendumSeq: aSeq,
              minZoom: aCfg.minZoom ?? 0,
              maxZoom: aCfg.maxZoom ?? 15,
              bounds: isValidBbox(aCfg.bounds) ? aCfg.bounds : null,
            });
          } catch {
            // Skip unreachable imagery addendum
          }
        }
        addendumLayers.sort((a, b) => b.addendumSeq - a.addendumSeq);

        this.status = parseImagerySiblingConfig(cfg, {
          configUrl: u.href,
          addendumLayers,
        });
        return this.getStatus();
      } catch {
        // try next candidate
      }
    }

    return this.getStatus();
  }
}
