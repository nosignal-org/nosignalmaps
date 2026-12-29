/**
 * Client-side vector contour protocol backed by `maplibre-contour` and TerraZIM's
 * composed lossless Terrain-RGB grids (`getComposedElevationGridForContour`).
 *
 * Zero external fetches and zero pre-baked contour tiles required.
 */
import * as maplibregl from 'maplibre-gl';
import mlcontour from 'maplibre-contour';
import {
  encodeElevationTileToTerrainRgbPng,
  getComposedElevationGridForContour,
} from '../../protocol/terrain_relief_proto';

export type ContourUnits = 'ft' | 'm';
export type ContourDensity = 'coarse' | 'standard' | 'fine';

export interface TopoContourOptions {
  units: ContourUnits;
  density: ContourDensity;
  smoothLidar: boolean;
  maxDemZoom: number;
}

const THRESHOLDS_FT: Record<ContourDensity, Record<number, [number, number]>> = {
  coarse: {
    9: [500, 2500],
    10: [200, 1000],
    11: [200, 1000],
    12: [100, 500],
    13: [80, 400],
    14: [40, 200],
    15: [40, 200],
    16: [40, 200],
    17: [20, 100],
  },
  standard: {
    9: [400, 2000],
    10: [200, 1000],
    11: [100, 500],
    12: [80, 400],
    13: [40, 200],
    14: [20, 100],
    15: [20, 100],
    16: [20, 100],
    17: [10, 50],
  },
  fine: {
    9: [200, 1000],
    10: [100, 500],
    11: [80, 400],
    12: [40, 200],
    13: [20, 100],
    14: [10, 50],
    15: [10, 50],
    16: [10, 50],
    17: [5, 25],
  },
};

const THRESHOLDS_M: Record<ContourDensity, Record<number, [number, number]>> = {
  coarse: {
    9: [200, 1000],
    10: [100, 500],
    11: [100, 500],
    12: [50, 250],
    13: [25, 125],
    14: [20, 100],
    15: [20, 100],
    16: [20, 100],
    17: [10, 50],
  },
  standard: {
    9: [100, 500],
    10: [50, 250],
    11: [50, 250],
    12: [20, 100],
    13: [20, 100],
    14: [10, 50],
    15: [10, 50],
    16: [10, 50],
    17: [5, 25],
  },
  fine: {
    9: [100, 500],
    10: [40, 200],
    11: [20, 100],
    12: [10, 50],
    13: [10, 50],
    14: [5, 25],
    15: [5, 25],
    16: [5, 25],
    17: [2.5, 10],
  },
};

let smoothLidarFlag = true;
let activeDemSource: InstanceType<typeof mlcontour.DemSource> | null = null;
let initialized = false;
let flatZeroContourPngPromise: Promise<ArrayBuffer> | null = null;

function getFlatZeroContourPng(): Promise<ArrayBuffer> {
  if (!flatZeroContourPngPromise) {
    flatZeroContourPngPromise = encodeElevationTileToTerrainRgbPng(new Float32Array(256 * 256));
  }
  return flatZeroContourPngPromise;
}

function parseZxyFromUrl(url: string): { z: number; x: number; y: number } | null {
  const m = url.match(/\/(\d+)\/(\d+)\/(\d+)(?:\.[a-z0-9]+)?(?:\?.*)?$/i);
  if (!m) return null;
  return { z: Number(m[1]), x: Number(m[2]), y: Number(m[3]) };
}

export function ensureTopoContourDemSource(
  maxDemZoom = 15,
  smoothLidar = true,
): InstanceType<typeof mlcontour.DemSource> {
  smoothLidarFlag = smoothLidar;
  if (initialized && activeDemSource) {
    return activeDemSource;
  }

  const demSource = new mlcontour.DemSource({
    url: 'terrazim-contour-src://{z}/{x}/{y}.png',
    encoding: 'mapbox',
    maxzoom: Math.max(8, Math.min(17, maxDemZoom)),
    cacheSize: 128,
    id: 'terrazim-topo-dem',
    worker: false,
  });

  const localManager = demSource.manager as unknown as {
    getTile: (
      tileUrl: string,
      abortController?: AbortController,
    ) => Promise<{ data: ArrayBuffer | Blob; expires?: string; cacheControl?: string }>;
  };

  localManager.getTile = async (tileUrl: string, abortController?: AbortController) => {
    const parsed = parseZxyFromUrl(tileUrl);
    if (!parsed) {
      throw new Error(`Invalid contour source URL: ${tileUrl}`);
    }
    const grid = await getComposedElevationGridForContour(
      parsed.z,
      parsed.x,
      parsed.y,
      '1m',
      smoothLidarFlag,
      abortController?.signal,
    );
    if (!grid) {
      const zeroBuf = await getFlatZeroContourPng();
      return { data: new Blob([zeroBuf], { type: 'image/png' }) };
    }
    const pngBuf = await encodeElevationTileToTerrainRgbPng(grid);
    return { data: new Blob([pngBuf], { type: 'image/png' }) };
  };

  demSource.setupMaplibre(maplibregl);
  activeDemSource = demSource;
  initialized = true;
  return demSource;
}

export function setContourSmoothLidar(enabled: boolean): void {
  smoothLidarFlag = Boolean(enabled);
}

export function buildContourTileUrl(opts: TopoContourOptions, version = 1): string {
  const demSource = ensureTopoContourDemSource(opts.maxDemZoom, opts.smoothLidar);
  const multiplier = opts.units === 'ft' ? 3.28084 : 1.0;
  const thresholds = opts.units === 'ft' ? THRESHOLDS_FT[opts.density] : THRESHOLDS_M[opts.density];
  const baseUrl = demSource.contourProtocolUrl({
    multiplier,
    overzoom: 2,
    thresholds,
    contourLayer: 'contours',
    elevationKey: 'ele',
    levelKey: 'level',
    extent: 4096,
    buffer: 2,
  });
  return `${baseUrl}${baseUrl.includes('?') ? '&' : '?'}v=${version}`;
}

export function getContourPalette(theme: 'day' | 'dim-night' | 'red-light'): {
  minor: string;
  index: string;
  text: string;
  halo: string;
} {
  if (theme === 'red-light') {
    return {
      minor: 'rgba(185, 28, 28, 0.50)',
      index: 'rgba(239, 68, 68, 0.88)',
      text: '#fca5a5',
      halo: '#000000',
    };
  }
  if (theme === 'dim-night') {
    return {
      minor: 'rgba(148, 163, 184, 0.34)',
      index: 'rgba(203, 213, 225, 0.68)',
      text: '#cbd5e1',
      halo: '#0e141b',
    };
  }
  // Classic archival USGS / T.REX warm sepia-brown contour ink
  return {
    minor: 'rgba(130, 88, 52, 0.44)',
    index: 'rgba(104, 66, 36, 0.80)',
    text: '#5c3a1e',
    halo: 'rgba(244, 240, 228, 0.90)',
  };
}
