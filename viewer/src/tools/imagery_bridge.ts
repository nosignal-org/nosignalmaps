export const IMAGERY_SOURCE_ID = 'terrazim-imagery';
export const IMAGERY_LAYER_ID = 'terrazim-imagery-layer';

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
  siblingTitle: string | null;
  tileTemplate: string | null;
  minZoom: number;
  maxZoom: number;
  uhdMaxZoom: number | null;
  uhdTileCount: number;
  uhdLayers: ImageryUhdZoomLayer[];
  addendumLayers?: ImageryAddendumLayer[];
  bounds: [number, number, number, number] | null;
  attribution: string;
  eoxTiles: number;
  usgsTiles: number;
}

interface ImagerySiblingConfig {
  schema?: string;
  region?: string;
  title?: string;
  bounds?: [number, number, number, number];
  minZoom?: number;
  maxZoom?: number;
  attribution?: string;
  eoxAttribution?: string;
  usgsAttribution?: string;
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
    siblingTitle: null,
    tileTemplate: null,
    minZoom: 0,
    maxZoom: 15,
    uhdMaxZoom: null,
    uhdTileCount: 0,
    uhdLayers: [],
    bounds: null,
    attribution: '',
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
        const isSliceArchive = /\/slice[_-]/i.test(u.pathname);
        const relTemplate =
          cfg.sources?.imagery ??
          cfg.sources?.tiles ??
          (isSliceArchive ? 'tiles/imagery/{z}/{x}/{y}.webp' : 'tiles/{z}/{x}/{y}.webp');
        const inferredZoomMatch = /_z(\d{1,2})(?:[_./-]|$)/i.exec(u.pathname);
        const inferredMaxZoom = inferredZoomMatch ? Number(inferredZoomMatch[1]) : undefined;
        const dirHref = new URL('.', u.href).href;
        const tileTemplate = normalizeTileTemplate(relTemplate, dirHref);
        const attribution =
          cfg.attribution?.trim() ||
          'Sentinel-2 cloudless 2023 by EOX IT Services GmbH (CC-BY 4.0) · USGS NAIP';

        const uhdLayers: ImageryUhdZoomLayer[] = [];
        if (cfg.uhd?.zoomBounds) {
          for (const zKey of Object.keys(cfg.uhd.zoomBounds).sort((a, b) => Number(a) - Number(b))) {
            const z = Number(zKey);
            const zb = cfg.uhd.zoomBounds[zKey];
            if (Number.isFinite(z) && Array.isArray(zb) && zb.length === 4) {
              uhdLayers.push({
                zoom: z,
                sourceId: `${IMAGERY_SOURCE_ID}-uhd-z${z}`,
                layerId: `${IMAGERY_LAYER_ID}-uhd-z${z}`,
                bounds: zb as [number, number, number, number],
              });
            }
          }
        }
        const uhdMaxZoom =
          uhdLayers.length > 0 ? Math.max(...uhdLayers.map((l) => l.zoom)) : (cfg.uhd?.maxZoom ?? null);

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
              bounds: aCfg.bounds ?? null,
            });
          } catch {
            // Skip unreachable imagery addendum
          }
        }
        addendumLayers.sort((a, b) => b.addendumSeq - a.addendumSeq);

        this.status = {
          foundSibling: true,
          loaded: true,
          visible: true,
          opacity: 0.75,
          siblingTitle: cfg.title ?? 'Satellite & Aerial Imagery ZIM',
          tileTemplate,
          minZoom: cfg.minZoom ?? 0,
          maxZoom: cfg.maxZoom ?? inferredMaxZoom ?? 15,
          uhdMaxZoom,
          uhdTileCount: cfg.uhd?.tileCount ?? 0,
          uhdLayers,
          addendumLayers,
          bounds: cfg.bounds ?? null,
          attribution,
          eoxTiles: cfg.counts?.eox_tiles ?? 0,
          usgsTiles: cfg.counts?.usgs_tiles ?? 0,
        };
        return this.getStatus();
      } catch {
        // try next candidate
      }
    }

    return this.getStatus();
  }
}
