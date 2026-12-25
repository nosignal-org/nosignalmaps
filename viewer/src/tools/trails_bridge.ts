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
}

interface TrailsSiblingConfig {
  schema?: string;
  region?: string;
  title?: string;
  sources?: {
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
  };

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  }

  getGeoJson(): FeatureCollection {
    return this.geojson;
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
        const cfgResp = await fetch(u.href);
        if (!cfgResp.ok) {
          continue;
        }
        const cfg = (await cfgResp.json()) as TrailsSiblingConfig;
        const trailsRel = cfg.sources?.trails ?? 'data/trails_roads.geojson';
        const siblingDir = new URL('.', u.href).href;
        const dataUrl = new URL(trailsRel, siblingDir).href;
        const dataResp = await fetch(dataUrl);
        if (!dataResp.ok) {
          continue;
        }
        const fc = (await dataResp.json()) as FeatureCollection & {
          metadata?: { trail_count?: number; fire_road_count?: number; highway_count?: number };
        };
        const features = Array.isArray(fc.features) ? fc.features : [];
        if (features.length === 0) {
          continue;
        }

        let loadedGraph: TrailsGraphV1Json | null = null;
        let loadedGraphUrl: string | null = null;
        if (cfg.sources?.trailsGraph) {
          try {
            const gUrl = new URL(cfg.sources.trailsGraph, siblingDir);
            if (
              typeof window === 'undefined' ||
              gUrl.origin === window.location.origin ||
              (Boolean(explicitUrl) && isLoopbackHost(gUrl.hostname))
            ) {
              const gResp = await fetch(gUrl.href);
              if (gResp.ok) {
                const gJson = (await gResp.json()) as TrailsGraphV1Json;
                if (gJson?.schema === 'terrazim.trails-graph.v1' && Array.isArray(gJson.nodes)) {
                  loadedGraph = gJson;
                  loadedGraphUrl = gUrl.href;
                }
              }
            }
          } catch {
            // Optional precomputed graph; falls back to GeoJSON graph build
          }
        }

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
        };
        return this.getStatus();
      } catch {
        // try next sibling candidate
      }
    }

    return this.getStatus();
  }
}
