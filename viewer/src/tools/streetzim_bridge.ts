import type { FeatureCollection } from 'geojson';
import type * as maplibregl from 'maplibre-gl';

export const STREETZIM_MVT_SOURCE_ID = 'streetzim-mvt';
export const STREETZIM_MVT_LAYER_IDS = [
  'streetzim-water',
  'streetzim-waterway',
  'streetzim-roads-casing',
  'streetzim-roads',
  'streetzim-buildings',
  'streetzim-road-labels',
] as const;

export interface StreetZimStatus {
  foundSibling: boolean;
  sourceType: 'sibling' | 'bundled' | 'none';
  siblingTileTemplate: string | null;
  siblingMinZoom: number;
  siblingMaxZoom: number;
  siblingTitle: string | null;
  label: string;
  poiCount: number;
}

interface SiblingMapConfig {
  title?: string;
  minZoom?: number;
  maxZoom?: number;
  vectorMinZoom?: number;
  vectorMaxZoom?: number;
  tileTemplate?: string;
  sources?: {
    vector?: string;
    openmaptiles?: string;
    tiles?: string;
  };
}

const EMPTY_FC: FeatureCollection = {
  type: 'FeatureCollection',
  features: [],
};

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

export interface StreetZimVectorMount {
  sourceId: string;
  layerIds: string[];
}

export function attachStreetZimVectorSource(
  map: maplibregl.Map,
  tileUrlTemplate: string,
  options?: {
    sourceId?: string;
    layerPrefix?: string;
    bounds?: [number, number, number, number];
    minzoom?: number;
    maxzoom?: number;
    beforeId?: string;
    visible?: boolean;
    encoding?: 'mlt' | 'mvt';
  },
): StreetZimVectorMount | null {
  if (!tileUrlTemplate) return null;

  const sourceId = options?.sourceId ?? STREETZIM_MVT_SOURCE_ID;
  const prefix = options?.layerPrefix ?? 'streetzim';
  const encoding: 'mlt' | 'mvt' =
    options?.encoding === 'mlt' || /\.mlt(?:$|[?#])/i.test(tileUrlTemplate) ? 'mlt' : 'mvt';

  if (!map.getSource(sourceId)) {
    map.addSource(sourceId, {
      type: 'vector',
      encoding,
      tiles: [tileUrlTemplate],
      minzoom: options?.minzoom ?? 0,
      maxzoom: options?.maxzoom ?? 14,
      ...(options?.bounds ? { bounds: options.bounds } : {}),
    });
  }

  const beforeId =
    options?.beforeId && map.getLayer(options.beforeId) ? options.beforeId : undefined;
  const visibility = options?.visible === false ? 'none' : 'visible';
  const layerIds: string[] = [];

  const addLayerIfMissing = (spec: maplibregl.LayerSpecification) => {
    layerIds.push(spec.id);
    if (!map.getLayer(spec.id)) {
      map.addLayer(spec, beforeId);
    }
  };

  addLayerIfMissing({
    id: `${prefix}-water`,
    type: 'fill',
    source: sourceId,
    'source-layer': 'water',
    layout: {
      visibility,
    },
    paint: {
      'fill-color': '#1b4d5c',
      'fill-opacity': 0.42,
    },
  });

  addLayerIfMissing({
    id: `${prefix}-waterway`,
    type: 'line',
    source: sourceId,
    'source-layer': 'waterway',
    layout: {
      visibility,
      'line-cap': 'round',
      'line-join': 'round',
    },
    paint: {
      'line-color': '#38bdf8',
      'line-width': ['interpolate', ['linear'], ['zoom'], 10, 0.8, 14, 2.0, 16, 2.8],
      'line-opacity': 0.55,
    },
  });

  addLayerIfMissing({
    id: `${prefix}-roads-casing`,
    type: 'line',
    source: sourceId,
    'source-layer': 'transportation',
    layout: {
      visibility,
      'line-cap': 'round',
      'line-join': 'round',
    },
    paint: {
      'line-color': '#0b1015',
      'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.8, 14, 4.2, 16, 6.0],
      'line-opacity': 0.72,
    },
  });

  addLayerIfMissing({
    id: `${prefix}-roads`,
    type: 'line',
    source: sourceId,
    'source-layer': 'transportation',
    layout: {
      visibility,
      'line-cap': 'round',
      'line-join': 'round',
    },
    paint: {
      'line-color': [
        'match',
        ['get', 'class'],
        'path',
        '#f2a93b',
        'track',
        '#f2a93b',
        'footway',
        '#f2a93b',
        'cycleway',
        '#f2a93b',
        '#f5f0e6',
      ],
      'line-width': ['interpolate', ['linear'], ['zoom'], 10, 0.9, 14, 2.4, 16, 3.6],
      'line-opacity': 0.9,
    },
  });

  addLayerIfMissing({
    id: `${prefix}-buildings`,
    type: 'fill-extrusion',
    source: sourceId,
    'source-layer': 'building',
    minzoom: 14,
    layout: {
      visibility,
    },
    paint: {
      'fill-extrusion-color': '#cbd5e1',
      'fill-extrusion-opacity': 0.78,
      'fill-extrusion-height': [
        'coalesce',
        ['to-number', ['get', 'render_height']],
        ['to-number', ['get', 'height']],
        ['*', ['coalesce', ['to-number', ['get', 'building:levels']], 2], 3.2],
        9,
      ],
      'fill-extrusion-base': [
        'coalesce',
        ['to-number', ['get', 'render_min_height']],
        ['to-number', ['get', 'min_height']],
        0,
      ],
      'fill-extrusion-vertical-gradient': true,
    },
  });

  addLayerIfMissing({
    id: `${prefix}-road-labels`,
    type: 'symbol',
    source: sourceId,
    'source-layer': 'transportation_name',
    minzoom: 12,
    layout: {
      visibility,
      'symbol-placement': 'line',
      'text-field': ['coalesce', ['get', 'name:en'], ['get', 'name'], ''],
      'text-size': ['interpolate', ['linear'], ['zoom'], 12, 10, 14, 12, 16, 13.5],
      'text-max-angle': 40,
      'text-padding': 4,
    },
    paint: {
      'text-color': '#f8fafc',
      'text-halo-color': 'rgba(15, 23, 42, 0.9)',
      'text-halo-width': 1.5,
    },
  });

  return { sourceId, layerIds };
}

export function attachStreetZimVectorLayers(
  map: maplibregl.Map,
  tileUrlTemplate: string,
  options?: {
    minzoom?: number;
    maxzoom?: number;
    beforeId?: string;
    visible?: boolean;
  },
): boolean {
  return Boolean(attachStreetZimVectorSource(map, tileUrlTemplate, options));
}

export class StreetZimBridge {
  private readonly baseUrl: string;
  private regionHint: string | undefined;
  private status: StreetZimStatus = {
    foundSibling: false,
    sourceType: 'none',
    siblingTileTemplate: null,
    siblingMinZoom: 0,
    siblingMaxZoom: 14,
    siblingTitle: null,
    label: 'Uninitialized',
    poiCount: 0,
  };
  private bundledPois: FeatureCollection = EMPTY_FC;

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  }

  getStatus(): StreetZimStatus {
    return { ...this.status };
  }

  getBundledGeoJson(): FeatureCollection {
    return this.bundledPois;
  }

  private getExplicitStreetZimUrl(): string | undefined {
    if (typeof window === 'undefined') return undefined;
    const raw = new URLSearchParams(window.location.search).get('streetzim_url');
    const trimmed = raw?.trim();
    return trimmed ? trimmed : undefined;
  }

  private isKiwixOrNomadContext(): boolean {
    if (typeof window === 'undefined') return false;
    return (
      window.location.protocol === 'zim:' ||
      window.location.pathname.includes('/content/') ||
      window.location.search.includes('probe_streetzim=1') ||
      Boolean(this.getExplicitStreetZimUrl())
    );
  }

  async init(
    bundledAssetPath = 'data/backcountry_pois.geojson',
    opts?: { region?: string },
  ): Promise<StreetZimStatus> {
    this.regionHint = opts?.region;
    const explicitUrl = this.getExplicitStreetZimUrl();
    if (explicitUrl) {
      await this.probeSibling(explicitUrl);
    } else if (this.isKiwixOrNomadContext()) {
      await this.probeSibling();
    }

    await this.loadBundledPois(bundledAssetPath);
    return this.getStatus();
  }

  private formatStatusLabel(poiCount: number): string {
    if (this.status.foundSibling) {
      if (poiCount > 0) {
        return `StreetZIM MVT + POIs (${poiCount})`;
      }
      return `StreetZIM MVT (${this.status.siblingTitle ?? 'OSM Vector'})`;
    }
    const isYosemite = !this.regionHint || this.regionHint === 'us-ca-yosemite';
    return isYosemite
      ? `Bundled Yosemite POIs (${poiCount})`
      : `Bundled POIs (${poiCount})`;
  }

  async loadBundledPois(relPath = 'data/backcountry_pois.geojson'): Promise<FeatureCollection> {
    const candidates = [relPath, 'backcountry_pois.geojson'];
    for (const cand of candidates) {
      try {
        const url = new URL(cand, this.baseUrl).href;
        const resp = await fetch(url);
        if (resp.ok) {
          const fc = (await resp.json()) as FeatureCollection;
          if (fc && fc.type === 'FeatureCollection' && Array.isArray(fc.features)) {
            this.bundledPois = fc;
            this.status = {
              ...this.status,
              sourceType: this.status.foundSibling ? 'sibling' : 'bundled',
              label: this.formatStatusLabel(fc.features.length),
              poiCount: fc.features.length,
            };
            return fc;
          }
        }
      } catch {
        // try next candidate
      }
    }
    return this.bundledPois;
  }

  async probeSibling(customUrl?: string): Promise<StreetZimStatus> {
    const candidates = customUrl
      ? [customUrl]
      : [
          '../streetzim/map-config.json',
          '../streetzim_us_ca/map-config.json',
          '/content/streetzim/map-config.json',
        ];

    for (const cand of candidates) {
      try {
        let u = new URL(cand, this.baseUrl);
        if (!u.pathname.endsWith('.json') && u.pathname.endsWith('/')) {
          u = new URL('map-config.json', u.href);
        }
        if (typeof window !== 'undefined') {
          const sameOrigin = u.origin === window.location.origin;
          const explicitLoopback =
            Boolean(customUrl) &&
            (u.protocol === 'http:' || u.protocol === 'https:') &&
            isLoopbackHost(u.hostname);
          if (!sameOrigin && !explicitLoopback) {
            continue;
          }
        }
        const resp = await fetch(u.href);
        if (resp.ok) {
          const cfg = (await resp.json()) as SiblingMapConfig;
          const dir = new URL('.', u.href).href;
          const tileRel =
            cfg.sources?.vector ??
            cfg.sources?.openmaptiles ??
            cfg.sources?.tiles ??
            cfg.tileTemplate ??
            'tiles/{z}/{x}/{y}.pbf';
          const tileUrlTemplate = normalizeTileTemplate(tileRel, dir);
          const siblingTitle = cfg.title ?? 'OSM Vector';
          this.status = {
            ...this.status,
            foundSibling: true,
            sourceType: 'sibling',
            siblingTileTemplate: tileUrlTemplate,
            siblingMinZoom: cfg.vectorMinZoom ?? cfg.minZoom ?? 0,
            siblingMaxZoom: cfg.vectorMaxZoom ?? cfg.maxZoom ?? 14,
            siblingTitle,
            label: `StreetZIM MVT (${siblingTitle})`,
          };
          return this.getStatus();
        }
      } catch {
        // continue
      }
    }

    return this.getStatus();
  }
}
