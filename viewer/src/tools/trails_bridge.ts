import type { FeatureCollection } from 'geojson';
import type { TrailsGraphV1Json } from './route_planner';

export const TRAILS_SOURCE_ID = 'terrazim-trails';
export const TRAILS_LAYER_IDS = [
  'terrazim-trails-highway-casing',
  'terrazim-trails-highway',
  'terrazim-trails-fireroad-casing',
  'terrazim-trails-fireroad',
  'terrazim-trails-fireroad-closed-overlay',
  'terrazim-trails-path-casing',
  'terrazim-trails-path',
] as const;

export const MAX_GEOJSON_TRAILS_BYTES = 15 * 1024 * 1024;
export const MAX_TRAILS_GRAPH_BYTES = 20 * 1024 * 1024;
export const MAX_GEOJSON_TRAILS_FEATURES = 150_000;

export type BoundedTrailsOverlayResult =
  | {
      mode: 'mvt';
      tileUrl: string;
      sourceLayer: string;
      minZoom: number;
      maxZoom: number;
      bounds?: [number, number, number, number];
    }
  | {
      mode: 'geojson';
      geojson: FeatureCollection;
    }
  | {
      mode: 'none';
    };

/**
 * Fetches JSON with a hard `Content-Length` + streaming byte cap so oversized
 * statewide GeoJSON / graph files (e.g. 460 MB Florida trails) never OOM WebKit.
 */
export async function readBoundedJson<T>(
  url: string,
  maxBytes: number,
  fetchFn: typeof fetch = fetch,
): Promise<T | null> {
  const ac = typeof AbortController !== 'undefined' ? new AbortController() : null;
  let resp: Response;
  try {
    resp = await fetchFn(url, ac ? { signal: ac.signal } : undefined);
  } catch {
    return null;
  }
  if (!resp.ok) return null;
  const rawCl = resp.headers?.get('content-length');
  if (rawCl !== null && rawCl !== undefined && rawCl.trim() !== '') {
    const cl = Number(rawCl);
    if (Number.isFinite(cl) && cl > maxBytes) {
      try {
        ac?.abort();
        await resp.body?.cancel();
      } catch {
        // ignore abort/cancel errors
      }
      return null;
    }
  }
  if (resp.body && typeof resp.body.getReader === 'function') {
    const reader = resp.body.getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!value) continue;
        total += value.byteLength;
        if (total > maxBytes) {
          ac?.abort();
          await reader.cancel().catch(() => {});
          return null;
        }
        chunks.push(value);
      }
    } catch {
      return null;
    }
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const c of chunks) {
      merged.set(c, offset);
      offset += c.byteLength;
    }
    const text = new TextDecoder('utf-8').decode(merged);
    return JSON.parse(text) as T;
  }
  if (typeof resp.text === 'function') {
    const text = await resp.text();
    if (new TextEncoder().encode(text).byteLength > maxBytes) {
      return null;
    }
    return JSON.parse(text) as T;
  }
  return (await resp.json()) as T;
}

/**
 * Resolves a trails archive for overlay rendering (e.g. HAM RF map):
 * 1. Prefers lightweight MVT vector tiles (`sources.tiles` / `sources.vector`) from `map-config.json`.
 * 2. Falls back to `trails_roads.geojson` ONLY when bounded below `maxGeoJsonBytes` (default 15 MiB)
 *    and `MAX_GEOJSON_TRAILS_FEATURES`.
 */
export async function resolveBoundedTrailsOverlay(
  contentBase: string,
  opts?: { maxGeoJsonBytes?: number; fetchFn?: typeof fetch },
): Promise<BoundedTrailsOverlayResult> {
  const maxBytes = opts?.maxGeoJsonBytes ?? MAX_GEOJSON_TRAILS_BYTES;
  const fetchFn = opts?.fetchFn ?? fetch;
  try {
    const base = contentBase.endsWith('/') ? contentBase : `${contentBase}/`;
    const cfgUrl = new URL('map-config.json', base);
    if (typeof window !== 'undefined' && cfgUrl.origin !== window.location.origin) {
      return { mode: 'none' };
    }

    let cfgResp: Response | null = null;
    try {
      cfgResp = await fetchFn(cfgUrl.href, { cache: 'no-store' });
    } catch {
      cfgResp = null;
    }

    if (cfgResp?.ok) {
      const cfg = (await cfgResp.json()) as TrailsSiblingConfig;
      const tilesRel = cfg.sources?.tiles ?? cfg.sources?.vector;
      if (tilesRel && /\.(pbf|mvt)(\?|$)/i.test(tilesRel)) {
        const tileUrl = new URL(tilesRel, base).href
          .replace(/%7Bz%7D/gi, '{z}')
          .replace(/%7Bx%7D/gi, '{x}')
          .replace(/%7By%7D/gi, '{y}');
        return {
          mode: 'mvt',
          tileUrl,
          sourceLayer: 'trails',
          minZoom: typeof cfg.minZoom === 'number' ? cfg.minZoom : 6,
          maxZoom: typeof cfg.maxZoom === 'number' ? cfg.maxZoom : 14,
          ...(Array.isArray(cfg.bounds) && cfg.bounds.length === 4 ? { bounds: cfg.bounds } : {}),
        };
      }

      const cfgTotal =
        (typeof cfg.counts?.hiking_trails === 'number' ? cfg.counts.hiking_trails : 0) +
        (typeof cfg.counts?.fire_roads === 'number' ? cfg.counts.fire_roads : 0) +
        (typeof cfg.counts?.highways === 'number' ? cfg.counts.highways : 0);
      if (cfgTotal > MAX_GEOJSON_TRAILS_FEATURES) {
        return { mode: 'none' };
      }

      const trailsRel = cfg.sources?.trails ?? 'data/trails_roads.geojson';
      const dataUrl = new URL(trailsRel, base);
      if (typeof window !== 'undefined' && dataUrl.origin !== window.location.origin) {
        return { mode: 'none' };
      }
      const fc = await readBoundedJson<FeatureCollection>(dataUrl.href, maxBytes, fetchFn);
      if (fc && Array.isArray(fc.features) && fc.features.length > 0 && fc.features.length <= MAX_GEOJSON_TRAILS_FEATURES) {
        return { mode: 'geojson', geojson: { type: 'FeatureCollection', features: fc.features } };
      }
      return { mode: 'none' };
    }

    // Legacy pack without map-config.json: strictly bounded GeoJSON fallback
    const fallbackUrl = new URL('data/trails_roads.geojson', base);
    if (typeof window !== 'undefined' && fallbackUrl.origin !== window.location.origin) {
      return { mode: 'none' };
    }
    const fc = await readBoundedJson<FeatureCollection>(fallbackUrl.href, maxBytes, fetchFn);
    if (fc && Array.isArray(fc.features) && fc.features.length > 0 && fc.features.length <= MAX_GEOJSON_TRAILS_FEATURES) {
      return { mode: 'geojson', geojson: { type: 'FeatureCollection', features: fc.features } };
    }
  } catch {
    // Trails overlay optional when missing or malformed
  }
  return { mode: 'none' };
}

export interface TrailsStatus {
  foundSibling: boolean;
  loaded: boolean;
  visible: boolean;
  siblingTitle: string | null;
  featureCount: number;
  trailCount: number;
  fireRoadCount: number;
  highwayCount: number;
  hasGraph?: boolean;
  mvtTileUrl?: string | null;
  mvtSourceLayer?: string;
  mvtMinZoom?: number;
  mvtMaxZoom?: number;
  bounds?: [number, number, number, number];
}

interface TrailsSiblingConfig {
  schema?: string;
  region?: string;
  title?: string;
  bounds?: [number, number, number, number];
  minZoom?: number;
  maxZoom?: number;
  sources?: {
    tiles?: string;
    vector?: string;
    trails?: string;
    trailsGraph?: string;
  };
  counts?: {
    hiking_trails?: number;
    fire_roads?: number;
    highways?: number;
  };
}

const EMPTY_FC: FeatureCollection = {
  type: 'FeatureCollection',
  features: [],
};

function isLoopbackHost(hostname: string): boolean {
  const h = hostname.toLowerCase();
  return h === '127.0.0.1' || h === 'localhost' || h === '[::1]' || h === '::1';
}

export class TrailsZimBridge {
  private readonly baseUrl: string;
  private geojson: FeatureCollection = EMPTY_FC;
  private precomputedGraph: TrailsGraphV1Json | null = null;
  private graphUrl: string | null = null;
  private status: TrailsStatus = {
    foundSibling: false,
    loaded: false,
    visible: false,
    siblingTitle: null,
    featureCount: 0,
    trailCount: 0,
    fireRoadCount: 0,
    highwayCount: 0,
    hasGraph: false,
    mvtTileUrl: null,
    mvtSourceLayer: 'trails',
    mvtMinZoom: 6,
    mvtMaxZoom: 14,
  };

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  }

  getGeoJson(): FeatureCollection {
    return this.geojson;
  }

  getMvtTileUrl(): string | null {
    return this.status.mvtTileUrl ?? null;
  }

  getGraph(): TrailsGraphV1Json | null {
    return this.precomputedGraph;
  }

  getGraphUrl(): string | null {
    return this.graphUrl;
  }

  getStatus(visibleOverride?: boolean): TrailsStatus {
    return {
      ...this.status,
      visible: visibleOverride !== undefined ? visibleOverride && this.status.loaded : this.status.visible,
    };
  }

  private getExplicitUrl(): string | undefined {
    if (typeof window === 'undefined') return undefined;
    const raw = new URLSearchParams(window.location.search).get('trails_url');
    const trimmed = raw?.trim();
    return trimmed ? trimmed : undefined;
  }

  private isKiwixOrNomadContext(): boolean {
    if (typeof window === 'undefined') return false;
    return (
      window.location.protocol === 'zim:' ||
      window.location.pathname.includes('/content/') ||
      window.location.search.includes('probe_trails=1')
    );
  }

  async init(opts?: { region?: string; siblingConfigUrl?: string; skipSpeculativeProbes?: boolean }): Promise<TrailsStatus> {
    const region = opts?.region?.trim() ?? '';
    const regionUnder = region.replace(/-/g, '_');
    const explicitUrl = this.getExplicitUrl();
    const candidates: string[] = [];

    if (explicitUrl) {
      candidates.push(explicitUrl);
    } else if (opts?.siblingConfigUrl) {
      candidates.push(opts.siblingConfigUrl);
      if (!opts.skipSpeculativeProbes && this.isKiwixOrNomadContext()) {
        if (region) candidates.push(`../terrazim_trails_${region}/map-config.json`);
        if (regionUnder && regionUnder !== region) candidates.push(`../terrazim_trails_${regionUnder}/map-config.json`);
        candidates.push('../terrazim_trails/map-config.json');
      }
    } else if (!opts?.skipSpeculativeProbes && this.isKiwixOrNomadContext()) {
      if (region) {
        candidates.push(`../terrazim_trails_${region}/map-config.json`);
      }
      if (regionUnder && regionUnder !== region) {
        candidates.push(`../terrazim_trails_${regionUnder}/map-config.json`);
      }
      candidates.push('../terrazim_trails/map-config.json');
      candidates.push('/content/terrazim_trails/map-config.json');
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
        const cfgResp = await fetch(u.href, { cache: 'no-store' });
        if (!cfgResp.ok) {
          continue;
        }
        const cfg = (await cfgResp.json()) as TrailsSiblingConfig;
        const siblingDir = new URL('.', u.href).href;

        const cfgTrails = typeof cfg.counts?.hiking_trails === 'number' ? cfg.counts.hiking_trails : 0;
        const cfgFireRoads = typeof cfg.counts?.fire_roads === 'number' ? cfg.counts.fire_roads : 0;
        const cfgHighways = typeof cfg.counts?.highways === 'number' ? cfg.counts.highways : 0;
        const cfgTotal = cfgTrails + cfgFireRoads + cfgHighways;

        const loadOptionalGraph = async (): Promise<{
          graph: TrailsGraphV1Json | null;
          url: string | null;
        }> => {
          if (!cfg.sources?.trailsGraph) return { graph: null, url: null };
          // Skip huge statewide graph JSONs before even fetching
          if (cfgTotal > 100_000) return { graph: null, url: null };
          try {
            const gUrl = new URL(cfg.sources.trailsGraph, siblingDir);
            if (
              typeof window !== 'undefined' &&
              gUrl.origin !== window.location.origin &&
              !(Boolean(explicitUrl) && isLoopbackHost(gUrl.hostname))
            ) {
              return { graph: null, url: null };
            }
            const gJson = await readBoundedJson<TrailsGraphV1Json>(
              gUrl.href,
              MAX_TRAILS_GRAPH_BYTES,
            );
            if (gJson?.schema === 'terrazim.trails-graph.v1' && Array.isArray(gJson.nodes)) {
              return { graph: gJson, url: gUrl.href };
            }
          } catch {
            // Optional precomputed graph; falls back to GeoJSON graph build
          }
          return { graph: null, url: null };
        };

        // 1. Prefer lightweight MVT vector tiles whenever published by the trails ZIM!
        //    Avoids downloading & JSON.parse()-ing multi-hundred-MB statewide trails_roads.geojson!
        const tilesRel = cfg.sources?.tiles ?? cfg.sources?.vector;
        if (tilesRel && /\.(pbf|mvt)(\?|$)/i.test(tilesRel)) {
          const mvtUrl = new URL(tilesRel, siblingDir).href
            .replace(/%7Bz%7D/gi, '{z}')
            .replace(/%7Bx%7D/gi, '{x}')
            .replace(/%7By%7D/gi, '{y}');
          const { graph: loadedGraph, url: loadedGraphUrl } = await loadOptionalGraph();
          this.geojson = EMPTY_FC;
          this.precomputedGraph = loadedGraph;
          this.graphUrl = loadedGraphUrl;
          this.status = {
            foundSibling: true,
            loaded: true,
            visible: true,
            siblingTitle: cfg.title ?? 'Trails & Fire Roads ZIM',
            featureCount: cfgTotal,
            trailCount: cfgTrails,
            fireRoadCount: cfgFireRoads,
            highwayCount: cfgHighways,
            hasGraph: loadedGraph !== null,
            mvtTileUrl: mvtUrl,
            mvtSourceLayer: 'trails',
            mvtMinZoom: typeof cfg.minZoom === 'number' ? cfg.minZoom : 6,
            mvtMaxZoom: typeof cfg.maxZoom === 'number' ? cfg.maxZoom : 14,
            ...(Array.isArray(cfg.bounds) && cfg.bounds.length === 4 ? { bounds: cfg.bounds } : {}),
          };
          return this.getStatus();
        }

        // 2. Fallback to GeoJSON ONLY when bounded safely below MAX_GEOJSON_TRAILS_BYTES (15 MB)
        if (cfgTotal > MAX_GEOJSON_TRAILS_FEATURES) {
          continue;
        }
        const trailsRel = cfg.sources?.trails ?? 'data/trails_roads.geojson';
        const dataUrl = new URL(trailsRel, siblingDir).href;
        const fc = await readBoundedJson<
          FeatureCollection & {
            metadata?: { trail_count?: number; fire_road_count?: number; highway_count?: number };
          }
        >(dataUrl, MAX_GEOJSON_TRAILS_BYTES);
        if (!fc) {
          continue;
        }
        const features = Array.isArray(fc.features) ? fc.features : [];
        if (features.length === 0) {
          continue;
        }

        const { graph: loadedGraph, url: loadedGraphUrl } = await loadOptionalGraph();

        const trailCount =
          typeof cfg.counts?.hiking_trails === 'number'
            ? cfg.counts.hiking_trails
            : typeof fc.metadata?.trail_count === 'number'
              ? fc.metadata.trail_count
              : features.filter((f) => f.properties?.kind === 'trail').length;
        const fireRoadCount =
          typeof cfg.counts?.fire_roads === 'number'
            ? cfg.counts.fire_roads
            : typeof fc.metadata?.fire_road_count === 'number'
              ? fc.metadata.fire_road_count
              : features.filter((f) => f.properties?.kind === 'fire_road').length;
        const highwayCount =
          typeof cfg.counts?.highways === 'number'
            ? cfg.counts.highways
            : typeof fc.metadata?.highway_count === 'number'
              ? fc.metadata.highway_count
              : features.filter((f) => f.properties?.kind === 'highway').length;

        this.geojson = { type: 'FeatureCollection', features };
        this.precomputedGraph = loadedGraph;
        this.graphUrl = loadedGraphUrl;
        this.status = {
          foundSibling: true,
          loaded: true,
          visible: true,
          siblingTitle: cfg.title ?? 'Trails & Fire Roads ZIM',
          featureCount: features.length,
          trailCount,
          fireRoadCount,
          highwayCount,
          hasGraph: loadedGraph !== null,
          mvtTileUrl: null,
        };
        return this.getStatus();
      } catch {
        // try next sibling candidate
      }
    }

    return this.getStatus();
  }
}
