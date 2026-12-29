import { Capacitor } from '@capacitor/core';
import * as maplibregl from 'maplibre-gl';
import {
  collectElevationPatchForBounds,
  type CompareTier,
} from '../../../../viewer/src/protocol/terrain_relief_proto';
import {
  computeViewshedBitmap,
  type ViewshedComputeInput,
  type ViewshedComputeOutput,
  type ViewshedMode,
} from '../../../../viewer/src/tools/viewshed_core';

export type { ViewshedComputeInput, ViewshedComputeOutput, ViewshedMode };

export const MOBILE_VIEWSHED_RADII_KM = [5, 10, 20] as const;
export type MobileViewshedRadiusKm = (typeof MOBILE_VIEWSHED_RADII_KM)[number];

export const DEFAULT_MOBILE_VIEWSHED_AZIMUTHS = 360;
export const DEFAULT_MOBILE_VIEWSHED_OUT_SIZE = 256;
export const DEFAULT_MOBILE_VIEWSHED_GRID_SIZE = 256;

const SPEED_OF_LIGHT = 299_792_458;
const EFFECTIVE_EARTH_RADIUS_M = 8_495_000;

export interface MobileViewshedParams {
  obsLon: number;
  obsLat: number;
  obsHeightM: number;
  targetHeightM: number;
  radiusKm: number;
  mode: ViewshedMode;
  azimuthCount?: number;
  outSize?: number;
  showObstructedRed?: boolean;
  compareTier?: CompareTier;
}

export interface ViewshedElevationPatch {
  grid: Float32Array;
  width: number;
  height: number;
  bounds: [number, number, number, number];
  tileZoom: number;
}

export type ViewshedPatchLoader = (
  bounds: [number, number, number, number],
  compareTier: CompareTier,
  preferredZoom: number,
  gridSize: number,
) => Promise<ViewshedElevationPatch>;

export interface MobileViewshedResult {
  rgba: Uint8ClampedArray;
  outSize: number;
  bounds: [number, number, number, number];
  pngDataUrl: string | null;
  observerElevM: number;
  visiblePct: number;
  maxVisibleDistM: number;
  horizonRing: Array<[number, number]>;
  elapsedMs: number;
  engine: 'worker' | 'chunked-main';
  hasTerrainData: boolean;
  params: {
    obsLon: number;
    obsLat: number;
    obsHeightM: number;
    targetHeightM: number;
    radiusKm: number;
    maxRadiusM: number;
    mode: ViewshedMode;
    azimuthCount: number;
    outSize: number;
    showObstructedRed: boolean;
  };
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

export function computeViewshedBounds(
  obsLon: number,
  obsLat: number,
  maxRadiusM: number,
): [number, number, number, number] {
  const latRad = (obsLat * Math.PI) / 180;
  const dLat = maxRadiusM / 111_132.92;
  const dLon = maxRadiusM / Math.max(1000, 111_412.84 * Math.cos(latRad));
  return [obsLon - dLon, obsLat - dLat, obsLon + dLon, obsLat + dLat];
}

function buildViewshedRangeRing(
  obsLon: number,
  obsLat: number,
  maxRadiusM: number,
  steps = 72,
): Array<[number, number]> {
  const latRad = (obsLat * Math.PI) / 180;
  const metersPerDegLat = 111_132.92;
  const metersPerDegLon = Math.max(1000, 111_412.84 * Math.cos(latRad));
  const ring: Array<[number, number]> = [];
  for (let i = 0; i <= steps; i++) {
    const theta = (i / steps) * Math.PI * 2;
    ring.push([
      obsLon + (Math.sin(theta) * maxRadiusM) / metersPerDegLon,
      obsLat + (Math.cos(theta) * maxRadiusM) / metersPerDegLat,
    ]);
  }
  return ring;
}

/**
 * Enhances visible pixels to high-contrast cyan-emerald so the viewshed overlay
 * remains unmistakably legible over green Topo Sun valleys & 3D terrain shadows.
 */
function enhanceViewshedContrastRgba(rgba: Uint8ClampedArray): Uint8ClampedArray {
  const out = new Uint8ClampedArray(rgba);
  for (let i = 0; i < out.length; i += 4) {
    // Visible pixel emitted by viewshed_core.ts is rgb(47, 209, 128)
    if (out[i] === 47 && out[i + 1] === 209 && out[i + 2] === 128 && out[i + 3] > 0) {
      out[i] = 0;
      out[i + 1] = 235;
      out[i + 2] = 190;
      out[i + 3] = Math.max(out[i + 3], 215);
    }
  }
  return out;
}

/**
 * Synchronous viewshed grid wrapper around `viewer/src/tools/viewshed_core.ts`,
 * applying mobile-safe defaults (360 azimuth rays, bounded output resolution).
 */
export function computeViewshedGrid(
  input: Omit<ViewshedComputeInput, 'azimuthCount' | 'outSize'> & {
    azimuthCount?: number;
    outSize?: number;
  },
): ViewshedComputeOutput {
  return computeViewshedBitmap({
    ...input,
    azimuthCount: clamp(Math.round(input.azimuthCount ?? DEFAULT_MOBILE_VIEWSHED_AZIMUTHS), 180, 720),
    outSize: clamp(Math.round(input.outSize ?? DEFAULT_MOBILE_VIEWSHED_OUT_SIZE), 128, 384),
  });
}

function wavelengthForMode(mode: ViewshedMode): number {
  if (mode === '915') return SPEED_OF_LIGHT / 915_000_000;
  if (mode === '146') return SPEED_OF_LIGHT / 146_000_000;
  return 0;
}

function sampleElevBilinear(
  grid: Float32Array,
  width: number,
  height: number,
  bounds: [number, number, number, number],
  lon: number,
  lat: number,
): number {
  const [minLon, minLat, maxLon, maxLat] = bounds;
  if (lon < minLon || lon > maxLon || lat < minLat || lat > maxLat) {
    return -10000;
  }
  const u = ((lon - minLon) / Math.max(1e-9, maxLon - minLon)) * (width - 1);
  const v = ((maxLat - lat) / Math.max(1e-9, maxLat - minLat)) * (height - 1);

  const x0 = Math.max(0, Math.min(width - 2, Math.floor(u)));
  const y0 = Math.max(0, Math.min(height - 2, Math.floor(v)));
  const wx = Math.max(0, Math.min(1, u - x0));
  const wy = Math.max(0, Math.min(1, v - y0));

  const v00 = grid[y0 * width + x0];
  const v10 = grid[y0 * width + x0 + 1];
  const v01 = grid[(y0 + 1) * width + x0];
  const v11 = grid[(y0 + 1) * width + x0 + 1];

  if (v00 <= -9000 || v10 <= -9000 || v01 <= -9000 || v11 <= -9000) {
    const nn = grid[Math.round(v) * width + Math.round(u)];
    return nn > -9000 ? nn : -10000;
  }
  return (v00 * (1 - wx) + v10 * wx) * (1 - wy) + (v01 * (1 - wx) + v11 * wx) * wy;
}

function yieldMainThread(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/**
 * Main-thread chunked viewshed fallback designed for iOS WKWebView when `blob:`
 * or module Web Workers are restricted. Yields periodically to keep touch/pan
 * responsive while producing identical results to `viewshed_core.ts`.
 */
export async function computeViewshedChunked(
  input: ViewshedComputeInput,
  opts?: {
    chunkAzimuths?: number;
    chunkRows?: number;
    onProgress?: (fraction: number) => void;
    signal?: AbortSignal;
  },
): Promise<ViewshedComputeOutput> {
  const {
    grid,
    width,
    height,
    bounds,
    obsLon,
    obsLat,
    obsHeightM,
    targetHeightM,
    maxRadiusM,
    mode,
    showObstructedRed,
    outSize,
  } = input;

  const azCount = clamp(Math.round(input.azimuthCount || DEFAULT_MOBILE_VIEWSHED_AZIMUTHS), 180, 720);
  const radialSteps = 160;
  const chunkAzimuths = Math.max(12, opts?.chunkAzimuths ?? 24);
  const chunkRows = Math.max(16, opts?.chunkRows ?? 32);

  const latRad = (obsLat * Math.PI) / 180;
  const metersPerDegLat = 111_132.92;
  const metersPerDegLon = Math.max(1000, 111_412.84 * Math.cos(latRad));

  const obsGroundM = sampleElevBilinear(grid, width, height, bounds, obsLon, obsLat);
  const validObsGround = obsGroundM > -9000 ? obsGroundM : 0;
  const obsAbsM = validObsGround + Math.max(0.1, obsHeightM);
  const tgtOffsetM = Math.max(0, targetHeightM);
  const lambda = wavelengthForMode(mode);

  const visPolar = new Uint8Array(azCount * radialSteps);
  const rayTerr = new Float32Array(radialSteps);
  const horizonRing: Array<[number, number]> = [];
  let maxVisibleDistM = 0;

  const ringAzStep = Math.max(1, Math.floor(azCount / 180));

  for (let a = 0; a < azCount; a++) {
    if (opts?.signal?.aborted) {
      throw new DOMException('Viewshed aborted', 'AbortError');
    }

    const theta = (a / azCount) * Math.PI * 2;
    const sinA = Math.sin(theta);
    const cosA = Math.cos(theta);

    for (let s = 0; s < radialSteps; s++) {
      const r = ((s + 1) / radialSteps) * maxRadiusM;
      const dLon = (sinA * r) / metersPerDegLon;
      const dLat = (cosA * r) / metersPerDegLat;
      rayTerr[s] = sampleElevBilinear(grid, width, height, bounds, obsLon + dLon, obsLat + dLat);
    }

    let furthestVisibleStep = -1;

    if (mode === 'optical') {
      let maxHorizonSlope = -Infinity;
      for (let s = 0; s < radialSteps; s++) {
        const d = ((s + 1) / radialSteps) * maxRadiusM;
        const terr = rayTerr[s];
        if (terr <= -9000) {
          visPolar[a * radialSteps + s] = 2;
          continue;
        }
        const earthDrop = (d * d) / (2 * EFFECTIVE_EARTH_RADIUS_M);
        const effTerrainSlope = (terr - earthDrop - obsAbsM) / d;
        const targetSlope = (terr + tgtOffsetM - earthDrop - obsAbsM) / d;
        const visible = targetSlope >= maxHorizonSlope - 1e-6;
        visPolar[a * radialSteps + s] = visible ? 1 : 0;
        if (effTerrainSlope > maxHorizonSlope) {
          maxHorizonSlope = effTerrainSlope;
        }
        if (visible) {
          furthestVisibleStep = s;
          if (d > maxVisibleDistM) maxVisibleDistM = d;
        }
      }
    } else {
      for (let s = 0; s < radialSteps; s++) {
        const dTotal = ((s + 1) / radialSteps) * maxRadiusM;
        const terrTarget = rayTerr[s];
        if (terrTarget <= -9000) {
          visPolar[a * radialSteps + s] = 2;
          continue;
        }
        const tgtAbs = terrTarget + tgtOffsetM;
        let clear = true;
        for (let k = 0; k < s; k++) {
          const tElev = rayTerr[k];
          if (tElev <= -9000) continue;
          const d1 = ((k + 1) / radialSteps) * maxRadiusM;
          const d2 = dTotal - d1;
          const chordZ = obsAbsM + (d1 / dTotal) * (tgtAbs - obsAbsM);
          const earthBulge = (d1 * d2) / (2 * EFFECTIVE_EARTH_RADIUS_M);
          const fresnel60 = 0.6 * Math.sqrt((lambda * d1 * d2) / dTotal);
          if (chordZ - (tElev + earthBulge) - fresnel60 < 0) {
            clear = false;
            break;
          }
        }
        visPolar[a * radialSteps + s] = clear ? 1 : 0;
        if (clear) {
          furthestVisibleStep = s;
          if (dTotal > maxVisibleDistM) maxVisibleDistM = dTotal;
        }
      }
    }

    if (a % ringAzStep === 0) {
      const rRing =
        furthestVisibleStep >= 0
          ? ((furthestVisibleStep + 1) / radialSteps) * maxRadiusM
          : Math.min(50, maxRadiusM * 0.02);
      horizonRing.push([
        obsLon + (sinA * rRing) / metersPerDegLon,
        obsLat + (cosA * rRing) / metersPerDegLat,
      ]);
    }

    if ((a + 1) % chunkAzimuths === 0 && a + 1 < azCount) {
      opts?.onProgress?.(((a + 1) / azCount) * 0.75);
      await yieldMainThread();
    }
  }

  if (horizonRing.length > 0) {
    horizonRing.push([horizonRing[0][0], horizonRing[0][1]]);
  }

  const [bMinLon, bMinLat, bMaxLon, bMaxLat] = bounds;
  const rgba = new Uint8ClampedArray(outSize * outSize * 4);
  let validPixels = 0;
  let visiblePixels = 0;

  for (let py = 0; py < outSize; py++) {
    if (opts?.signal?.aborted) {
      throw new DOMException('Viewshed aborted', 'AbortError');
    }
    const v = outSize > 1 ? py / (outSize - 1) : 0;
    const lat = bMaxLat - v * (bMaxLat - bMinLat);
    const dy = (lat - obsLat) * metersPerDegLat;

    for (let px = 0; px < outSize; px++) {
      const u = outSize > 1 ? px / (outSize - 1) : 0;
      const lon = bMinLon + u * (bMaxLon - bMinLon);
      const dx = (lon - obsLon) * metersPerDegLon;
      const r = Math.hypot(dx, dy);
      if (r > maxRadiusM) continue;

      const idx4 = (py * outSize + px) * 4;
      if (r < (maxRadiusM / radialSteps) * 0.85) {
        validPixels++;
        visiblePixels++;
        rgba[idx4] = 47;
        rgba[idx4 + 1] = 209;
        rgba[idx4 + 2] = 128;
        rgba[idx4 + 3] = 225;
        continue;
      }

      let az = Math.atan2(dx, dy);
      if (az < 0) az += Math.PI * 2;
      const azIdx = Math.min(azCount - 1, Math.floor((az / (Math.PI * 2)) * azCount));
      const rIdx = Math.min(radialSteps - 1, Math.floor((r / maxRadiusM) * radialSteps));
      const state = visPolar[azIdx * radialSteps + rIdx];
      if (state === 2) continue;

      validPixels++;
      if (state === 1) {
        visiblePixels++;
        rgba[idx4] = 47;
        rgba[idx4 + 1] = 209;
        rgba[idx4 + 2] = 128;
        rgba[idx4 + 3] = 205;
      } else if (showObstructedRed) {
        rgba[idx4] = 239;
        rgba[idx4 + 1] = 83;
        rgba[idx4 + 2] = 80;
        rgba[idx4 + 3] = 120;
      }
    }

    if ((py + 1) % chunkRows === 0 && py + 1 < outSize) {
      opts?.onProgress?.(0.75 + ((py + 1) / outSize) * 0.25);
      await yieldMainThread();
    }
  }

  opts?.onProgress?.(1);
  const visiblePct = validPixels > 0 ? (visiblePixels / validPixels) * 100 : 0;

  return {
    rgba,
    outSize,
    observerElevM: validObsGround,
    visiblePct,
    maxVisibleDistM,
    horizonRing,
  };
}

let workerBlockedKnown = false;

function shouldBypassWorkerOnPlatform(): boolean {
  if (workerBlockedKnown || typeof Worker === 'undefined') return true;
  try {
    if (Capacitor.getPlatform() === 'ios') return true;
  } catch {
    /* ignore */
  }
  if (typeof window !== 'undefined' && window.location?.protocol === 'capacitor:') {
    return true;
  }
  return false;
}

function tryRunViewshedWorker(
  input: ViewshedComputeInput,
  signal?: AbortSignal,
): Promise<ViewshedComputeOutput | null> {
  if (shouldBypassWorkerOnPlatform()) {
    return Promise.resolve(null);
  }
  return new Promise<ViewshedComputeOutput | null>((resolve) => {
    let worker: Worker | null = null;
    let settled = false;
    const finish = (out: ViewshedComputeOutput | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(watchdog);
      signal?.removeEventListener('abort', onAbort);
      try {
        worker?.terminate();
      } catch {
        /* ignore */
      }
      resolve(out);
    };
    const onAbort = () => finish(null);
    signal?.addEventListener('abort', onAbort, { once: true });

    // Promptly fall back to chunked main-thread execution if WebView blocks/stalls module workers
    const watchdog = setTimeout(() => {
      workerBlockedKnown = true;
      finish(null);
    }, 1500);

    try {
      worker = new Worker(new URL('./viewshed_worker.ts', import.meta.url), {
        type: 'module',
      });
    } catch {
      workerBlockedKnown = true;
      finish(null);
      return;
    }

    worker.onmessage = (ev: MessageEvent<ViewshedComputeOutput>) => {
      finish(ev.data);
    };
    worker.onerror = () => {
      workerBlockedKnown = true;
      finish(null);
    };

    try {
      const gridCopy = input.grid.slice();
      worker.postMessage({ ...input, grid: gridCopy }, [gridCopy.buffer]);
    } catch {
      workerBlockedKnown = true;
      finish(null);
    }
  });
}

function encodeRgbaToDataUrl(rgba: Uint8ClampedArray, size: number): string | null {
  if (typeof document === 'undefined') return null;
  try {
    const cv = document.createElement('canvas');
    cv.width = size;
    cv.height = size;
    const ctx = cv.getContext('2d');
    if (!ctx) return null;
    const imgData = new ImageData(new Uint8ClampedArray(rgba), size, size);
    ctx.putImageData(imgData, 0, 0);
    return cv.toDataURL('image/png');
  } catch {
    return null;
  }
}

export async function computeMobileViewshed(
  params: MobileViewshedParams,
  opts?: {
    onProgress?: (fraction: number) => void;
    signal?: AbortSignal;
    patchLoader?: ViewshedPatchLoader;
    forceChunkedMain?: boolean;
  },
): Promise<MobileViewshedResult> {
  const started = typeof performance !== 'undefined' ? performance.now() : Date.now();
  const radiusKm = clamp(params.radiusKm, 1, 25);
  const maxRadiusM = radiusKm * 1000;
  const obsHeightM = clamp(params.obsHeightM, 0.5, 500);
  const targetHeightM = clamp(params.targetHeightM, 0, 500);
  const azimuthCount = clamp(
    Math.round(params.azimuthCount ?? DEFAULT_MOBILE_VIEWSHED_AZIMUTHS),
    180,
    720,
  );
  const outSize = clamp(Math.round(params.outSize ?? DEFAULT_MOBILE_VIEWSHED_OUT_SIZE), 128, 384);
  const showObstructedRed = Boolean(params.showObstructedRed);
  const compareTier = params.compareTier ?? '1m';
  const preferredZoom = radiusKm <= 5 ? 13 : radiusKm <= 10 ? 12 : 11;

  const bounds = computeViewshedBounds(params.obsLon, params.obsLat, maxRadiusM);
  opts?.onProgress?.(0.05);

  const loader = opts?.patchLoader ?? collectElevationPatchForBounds;
  const patch = await loader(bounds, compareTier, preferredZoom, DEFAULT_MOBILE_VIEWSHED_GRID_SIZE);

  if (opts?.signal?.aborted) {
    throw new DOMException('Viewshed aborted', 'AbortError');
  }

  let hasTerrainData = false;
  for (let i = 0; i < patch.grid.length; i += 7) {
    if (patch.grid[i] > -9000) {
      hasTerrainData = true;
      break;
    }
  }

  const computeInput: ViewshedComputeInput = {
    grid: patch.grid,
    width: patch.width,
    height: patch.height,
    bounds,
    obsLon: params.obsLon,
    obsLat: params.obsLat,
    obsHeightM,
    targetHeightM,
    maxRadiusM,
    mode: params.mode,
    azimuthCount,
    showObstructedRed,
    outSize,
  };

  let engine: 'worker' | 'chunked-main' = 'worker';
  let output: ViewshedComputeOutput | null = null;

  if (!opts?.forceChunkedMain) {
    output = await tryRunViewshedWorker(computeInput, opts?.signal);
  }
  if (!output) {
    if (opts?.signal?.aborted) {
      throw new DOMException('Viewshed aborted', 'AbortError');
    }
    engine = 'chunked-main';
    output = await computeViewshedChunked(computeInput, {
      onProgress: (p) => opts?.onProgress?.(0.1 + p * 0.85),
      signal: opts?.signal,
    });
  }

  const displayRgba = enhanceViewshedContrastRgba(output.rgba);
  const pngDataUrl = encodeRgbaToDataUrl(displayRgba, output.outSize);
  opts?.onProgress?.(1);
  const elapsedMs = (typeof performance !== 'undefined' ? performance.now() : Date.now()) - started;

  return {
    rgba: displayRgba,
    outSize: output.outSize,
    bounds,
    pngDataUrl,
    observerElevM: output.observerElevM,
    visiblePct: output.visiblePct,
    maxVisibleDistM: output.maxVisibleDistM,
    horizonRing: output.horizonRing,
    elapsedMs,
    engine,
    hasTerrainData,
    params: {
      obsLon: params.obsLon,
      obsLat: params.obsLat,
      obsHeightM,
      targetHeightM,
      radiusKm,
      maxRadiusM,
      mode: params.mode,
      azimuthCount,
      outSize,
      showObstructedRed,
    },
  };
}

// ---------------------------------------------------------------------------
// MapLibre 1-Tap Observer + Image Overlay Controller
// ---------------------------------------------------------------------------

export const VIEWSHED_IMAGE_SOURCE_ID = 'tactical-viewshed-image';
export const VIEWSHED_IMAGE_LAYER_ID = 'tactical-viewshed-layer';
export const VIEWSHED_META_SOURCE_ID = 'tactical-viewshed-meta';
export const VIEWSHED_META_LAYER_IDS = [
  'tactical-viewshed-horizon',
  'tactical-viewshed-observer',
] as const;

export interface ViewshedControllerState {
  observer: [number, number] | null;
  radiusKm: MobileViewshedRadiusKm;
  mode: ViewshedMode;
  obsHeightM: number;
  targetHeightM: number;
  opacity: number;
  visible: boolean;
  showObstructedRed: boolean;
  computing: boolean;
  progressPct: number;
  result: MobileViewshedResult | null;
  error: string | null;
}

export class MobileViewshedToolController {
  private map: maplibregl.Map;
  private onChange: (state: ViewshedControllerState) => void;
  private abortCtrl: AbortController | null = null;
  private syncRetryBound = false;
  private state: ViewshedControllerState = {
    observer: null,
    radiusKm: 5,
    mode: 'optical',
    obsHeightM: 2,
    targetHeightM: 2,
    opacity: 0.65,
    visible: true,
    showObstructedRed: false,
    computing: false,
    progressPct: 0,
    result: null,
    error: null,
  };

  constructor(map: maplibregl.Map, onChange: (state: ViewshedControllerState) => void) {
    this.map = map;
    this.onChange = onChange;
  }

  getState(): ViewshedControllerState {
    return { ...this.state };
  }

  hasOverlay(): boolean {
    return this.state.observer !== null || this.state.result !== null;
  }

  setObserver(lon: number, lat: number): void {
    this.state = {
      ...this.state,
      observer: [lon, lat],
      visible: true,
      error: null,
    };
    this.syncMapLayers();
    this.onChange(this.getState());
    void this.recompute();
  }

  setRadiusKm(radiusKm: MobileViewshedRadiusKm): void {
    if (this.state.radiusKm === radiusKm) return;
    this.state = { ...this.state, radiusKm };
    this.onChange(this.getState());
    if (this.state.observer) void this.recompute();
  }

  setMode(mode: ViewshedMode): void {
    if (this.state.mode === mode) return;
    this.state = { ...this.state, mode };
    this.onChange(this.getState());
    if (this.state.observer) void this.recompute();
  }

  setHeights(obsHeightM: number, targetHeightM: number): void {
    const obs = clamp(Number.isFinite(obsHeightM) ? obsHeightM : this.state.obsHeightM, 0.5, 500);
    const tgt = clamp(Number.isFinite(targetHeightM) ? targetHeightM : this.state.targetHeightM, 0, 500);
    if (obs === this.state.obsHeightM && tgt === this.state.targetHeightM) return;
    this.state = { ...this.state, obsHeightM: obs, targetHeightM: tgt };
    this.onChange(this.getState());
    if (this.state.observer) void this.recompute();
  }

  setOpacity(opacity: number): void {
    const next = clamp(Number.isFinite(opacity) ? opacity : 0.65, 0.15, 0.95);
    this.state = { ...this.state, opacity: next, visible: true };
    this.applyOpacityOnly();
    this.onChange(this.getState());
  }

  toggleVisibility(): void {
    this.state = { ...this.state, visible: !this.state.visible };
    this.applyOpacityOnly();
    this.onChange(this.getState());
  }

  setShowObstructedRed(show: boolean): void {
    if (this.state.showObstructedRed === show) return;
    this.state = { ...this.state, showObstructedRed: show };
    this.onChange(this.getState());
    if (this.state.observer) void this.recompute();
  }

  clear(): void {
    this.abortCtrl?.abort();
    this.abortCtrl = null;
    this.state = {
      ...this.state,
      observer: null,
      computing: false,
      progressPct: 0,
      result: null,
      error: null,
    };
    this.removeMapLayers();
    this.onChange(this.getState());
  }

  async recompute(): Promise<void> {
    const observer = this.state.observer;
    if (!observer) return;
    this.abortCtrl?.abort();
    const ctrl = new AbortController();
    this.abortCtrl = ctrl;

    this.state = { ...this.state, computing: true, progressPct: 5, error: null };
    this.onChange(this.getState());

    try {
      const res = await computeMobileViewshed(
        {
          obsLon: observer[0],
          obsLat: observer[1],
          obsHeightM: this.state.obsHeightM,
          targetHeightM: this.state.targetHeightM,
          radiusKm: this.state.radiusKm,
          mode: this.state.mode,
          azimuthCount: DEFAULT_MOBILE_VIEWSHED_AZIMUTHS,
          outSize: DEFAULT_MOBILE_VIEWSHED_OUT_SIZE,
          showObstructedRed: this.state.showObstructedRed,
        },
        {
          signal: ctrl.signal,
          onProgress: (frac) => {
            if (this.abortCtrl !== ctrl) return;
            this.state = { ...this.state, progressPct: Math.round(frac * 100) };
            this.onChange(this.getState());
          },
        },
      );
      if (this.abortCtrl !== ctrl) return;
      this.state = {
        ...this.state,
        computing: false,
        progressPct: 100,
        result: res,
        error: null,
      };
      this.syncMapLayers();
      this.onChange(this.getState());
    } catch (err) {
      if (this.abortCtrl !== ctrl) return;
      if ((err as { name?: string })?.name === 'AbortError') return;
      this.state = {
        ...this.state,
        computing: false,
        progressPct: 0,
        error: err instanceof Error ? err.message : 'Viewshed failed',
      };
      this.onChange(this.getState());
    }
  }

  private hasStyleLayers(): boolean {
    if (!this.map) return false;
    try {
      const layers = this.map.getStyle()?.layers;
      return Boolean(layers && layers.length > 0);
    } catch {
      return false;
    }
  }

  private scheduleSyncRetry(): void {
    if (this.syncRetryBound || !this.map) return;
    this.syncRetryBound = true;
    this.map.once('styledata', () => {
      this.syncRetryBound = false;
      this.syncMapLayers();
    });
  }

  private applyOpacityOnly(): void {
    if (!this.hasStyleLayers()) return;
    if (this.map.getLayer(VIEWSHED_IMAGE_LAYER_ID)) {
      try {
        this.map.setPaintProperty(
          VIEWSHED_IMAGE_LAYER_ID,
          'raster-opacity',
          this.state.visible ? this.state.opacity : 0,
        );
      } catch {
        /* ignore */
      }
    }
    for (const lid of VIEWSHED_META_LAYER_IDS) {
      if (this.map.getLayer(lid)) {
        try {
          this.map.setLayoutProperty(
            lid,
            'visibility',
            this.state.visible ? 'visible' : 'none',
          );
        } catch {
          /* ignore */
        }
      }
    }
  }

  private removeMapLayers(): void {
    if (!this.map) return;
    for (const lid of [VIEWSHED_IMAGE_LAYER_ID, ...VIEWSHED_META_LAYER_IDS]) {
      if (this.map.getLayer(lid)) {
        try { this.map.removeLayer(lid); } catch { /* ignore */ }
      }
    }
    for (const sid of [VIEWSHED_IMAGE_SOURCE_ID, VIEWSHED_META_SOURCE_ID]) {
      if (this.map.getSource(sid)) {
        try { this.map.removeSource(sid); } catch { /* ignore */ }
      }
    }
  }

  syncMapLayers(): void {
    if (!this.map) return;
    const { observer, result, visible, opacity, radiusKm } = this.state;

    if (!observer && !result) {
      this.removeMapLayers();
      return;
    }

    // Do NOT gate on `map.isStyleLoaded()`, which returns `false` while 3D DEM/relief tiles stream.
    if (!this.hasStyleLayers()) {
      this.scheduleSyncRetry();
      return;
    }

    try {
      // 1. Raster image overlay
      if (result?.pngDataUrl) {
        const [west, south, east, north] = result.bounds;
        const coords: [[number, number], [number, number], [number, number], [number, number]] = [
          [west, north],
          [east, north],
          [east, south],
          [west, south],
        ];
        const existingImg = this.map.getSource(VIEWSHED_IMAGE_SOURCE_ID) as
          | maplibregl.ImageSource
          | undefined;
        if (existingImg) {
          try {
            existingImg.updateImage({ url: result.pngDataUrl, coordinates: coords });
          } catch {
            if (this.map.getLayer(VIEWSHED_IMAGE_LAYER_ID)) {
              this.map.removeLayer(VIEWSHED_IMAGE_LAYER_ID);
            }
            this.map.removeSource(VIEWSHED_IMAGE_SOURCE_ID);
            this.map.addSource(VIEWSHED_IMAGE_SOURCE_ID, {
              type: 'image',
              url: result.pngDataUrl,
              coordinates: coords,
            });
          }
        } else {
          this.map.addSource(VIEWSHED_IMAGE_SOURCE_ID, {
            type: 'image',
            url: result.pngDataUrl,
            coordinates: coords,
          });
        }

        if (!this.map.getLayer(VIEWSHED_IMAGE_LAYER_ID)) {
          const beforeId = this.map.getLayer('tactical-los-line-casing')
            ? 'tactical-los-line-casing'
            : this.map.getLayer('tactical-route-casing')
              ? 'tactical-route-casing'
              : undefined;
          this.map.addLayer(
            {
              id: VIEWSHED_IMAGE_LAYER_ID,
              type: 'raster',
              source: VIEWSHED_IMAGE_SOURCE_ID,
              paint: {
                'raster-opacity': visible ? opacity : 0,
                'raster-fade-duration': 0,
              },
            },
            beforeId,
          );
        } else {
          this.map.setPaintProperty(
            VIEWSHED_IMAGE_LAYER_ID,
            'raster-opacity',
            visible ? opacity : 0,
          );
        }
      }

      // 2. Observer pin, range boundary circle & horizon outline
      const metaFeatures: GeoJSON.Feature[] = [];
      if (observer) {
        const activeRadiusM = result ? result.params.maxRadiusM : radiusKm * 1000;
        metaFeatures.push({
          type: 'Feature',
          properties: { kind: 'viewshed-horizon', ring: 'range' },
          geometry: {
            type: 'LineString',
            coordinates: buildViewshedRangeRing(observer[0], observer[1], activeRadiusM),
          },
        });
      }
      if (result && result.horizonRing.length >= 4) {
        metaFeatures.push({
          type: 'Feature',
          properties: { kind: 'viewshed-horizon', ring: 'horizon' },
          geometry: { type: 'LineString', coordinates: result.horizonRing },
        });
      }
      if (observer) {
        metaFeatures.push({
          type: 'Feature',
          properties: { kind: 'viewshed-observer' },
          geometry: { type: 'Point', coordinates: observer },
        });
      }
      const metaFc: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: metaFeatures };
      const existingMeta = this.map.getSource(VIEWSHED_META_SOURCE_ID) as
        | maplibregl.GeoJSONSource
        | undefined;
      if (existingMeta) {
        existingMeta.setData(metaFc);
      } else {
        this.map.addSource(VIEWSHED_META_SOURCE_ID, { type: 'geojson', data: metaFc });
      }

      if (!this.map.getLayer('tactical-viewshed-horizon')) {
        this.map.addLayer({
          id: 'tactical-viewshed-horizon',
          type: 'line',
          source: VIEWSHED_META_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'viewshed-horizon'],
          layout: { visibility: visible ? 'visible' : 'none' },
          paint: {
            'line-color': [
              'match',
              ['get', 'ring'],
              'range',
              '#f2b234',
              '#00ebbe',
            ],
            'line-width': [
              'match',
              ['get', 'ring'],
              'range',
              1.6,
              2.0,
            ],
            'line-opacity': [
              'match',
              ['get', 'ring'],
              'range',
              0.7,
              0.9,
            ],
            'line-dasharray': [3, 2],
          },
        });
      }
      if (!this.map.getLayer('tactical-viewshed-observer')) {
        this.map.addLayer({
          id: 'tactical-viewshed-observer',
          type: 'circle',
          source: VIEWSHED_META_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'viewshed-observer'],
          layout: { visibility: visible ? 'visible' : 'none' },
          paint: {
            'circle-radius': 9,
            'circle-color': '#f2b234',
            'circle-stroke-color': '#ffffff',
            'circle-stroke-width': 2.6,
          },
        });
      }
    } catch {
      this.scheduleSyncRetry();
    }
  }

  destroy(): void {
    this.abortCtrl?.abort();
    this.abortCtrl = null;
    this.removeMapLayers();
  }
}
