import * as maplibregl from 'maplibre-gl';
import {
  sampleElevationAndSlope,
  type CompareTier,
} from '../../../../viewer/src/protocol/terrain_relief_proto';
import {
  computeLosProfile,
  renderLosSvg,
  type LosAnalysisResult,
  type LosSamplePoint,
} from '../../../../viewer/src/tools/los_profile';

export type MobileLosFreqId = '915' | '146' | '446' | '2400' | 'optical';

export interface LosFreqPreset {
  id: MobileLosFreqId;
  label: string;
  shortLabel: string;
  freqHz: number;
}

export const MOBILE_LOS_FREQ_PRESETS: readonly LosFreqPreset[] = [
  { id: '915', label: '915 MHz LoRa', shortLabel: '915 LoRa', freqHz: 915_000_000 },
  { id: '146', label: '146 MHz 2m', shortLabel: '146 2m', freqHz: 146_000_000 },
  { id: '446', label: '446 MHz 70cm', shortLabel: '446 70cm', freqHz: 446_000_000 },
  { id: '2400', label: '2.4 GHz ISM', shortLabel: '2.4 GHz', freqHz: 2_400_000_000 },
  { id: 'optical', label: 'Optical LOS', shortLabel: 'Optical', freqHz: 0 },
];

export interface MobileLosElevationSample {
  elevM: number | null;
  slopeDeg: number | null;
}

export type MobileElevationSampler = (
  lon: number,
  lat: number,
) => Promise<MobileLosElevationSample>;

export interface MobileLosOptions {
  start: [number, number];
  end: [number, number];
  startLabel?: string;
  endLabel?: string;
  freq: MobileLosFreqId;
  observerHeightM?: number;
  targetHeightM?: number;
  compareTier?: CompareTier;
  sampleCount?: number;
  elevationSampler?: MobileElevationSampler;
}

export interface MobileLosResult extends Omit<LosAnalysisResult, 'freq'> {
  freq: MobileLosFreqId;
  observerHeightM: number;
  targetHeightM: number;
  maxFresnelRadiusM: number;
  hasTerrainData: boolean;
}

const SPEED_OF_LIGHT = 299_792_458; // m/s
const EFFECTIVE_EARTH_RADIUS_M = 8_495_000; // 4/3 Earth curvature radius
const FRESNEL_CLEARANCE_RATIO = 0.6;
const DEFAULT_SAMPLE_COUNT = 200;

export function wavelengthForMobileFreq(freq: MobileLosFreqId): number {
  const preset = MOBILE_LOS_FREQ_PRESETS.find((p) => p.id === freq);
  if (!preset || preset.freqHz <= 0) return 0;
  return SPEED_OF_LIGHT / preset.freqHz;
}

function haversineMeters(a: [number, number], b: [number, number]): number {
  const R = 6_371_000;
  const lat1 = (a[1] * Math.PI) / 180;
  const lat2 = (b[1] * Math.PI) / 180;
  const dLat = lat2 - lat1;
  const dLon = ((b[0] - a[0]) * Math.PI) / 180;
  const h =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
  return 2 * R * Math.atan2(Math.sqrt(h), Math.sqrt(1 - h));
}

function clampHeight(val: number | undefined, fallback: number): number {
  if (typeof val !== 'number' || !Number.isFinite(val)) return fallback;
  return Math.max(0, Math.min(500, val));
}

function tileKeyForCoord(lon: number, lat: number, z: number): string {
  const n = 1 << z;
  const clampedLat = Math.max(-85.0511, Math.min(85.0511, lat));
  const latRad = (clampedLat * Math.PI) / 180;
  const x = Math.max(0, Math.min(n - 1, Math.floor(((lon + 180) / 360) * n)));
  const y = Math.max(
    0,
    Math.min(
      n - 1,
      Math.floor(((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n),
    ),
  );
  return `${z}/${x}/${y}`;
}

/**
 * Deduplicates elevation tile fetches along a path and warms `terrain_relief_proto`'s
 * in-memory `elevCache` with bounded concurrency (<= 4) so calling `computeLosProfile`
 * never slams the local loopback server with 200 simultaneous HTTP connections.
 */
async function prewarmPathElevationTiles(
  start: [number, number],
  end: [number, number],
  compareTier: CompareTier,
  preferredZoom = 14,
  sampleCount = DEFAULT_SAMPLE_COUNT,
): Promise<boolean> {
  const uniqueReps = new Map<string, [number, number]>();
  for (let i = 0; i < sampleCount; i++) {
    const t = sampleCount > 1 ? i / (sampleCount - 1) : 0;
    const lon = start[0] + (end[0] - start[0]) * t;
    const lat = start[1] + (end[1] - start[1]) * t;
    const key = tileKeyForCoord(lon, lat, preferredZoom);
    if (!uniqueReps.has(key)) {
      uniqueReps.set(key, [lon, lat]);
    }
  }
  const reps = Array.from(uniqueReps.values());
  let anyValid = false;
  const concurrency = 4;
  for (let i = 0; i < reps.length; i += concurrency) {
    const chunk = reps.slice(i, i + concurrency);
    const res = await Promise.all(
      chunk.map(([lon, lat]) => sampleElevationAndSlope(lon, lat, compareTier, preferredZoom)),
    );
    if (res.some((s) => s.elevM !== null && Number.isFinite(s.elevM))) {
      anyValid = true;
    }
  }
  return anyValid;
}

/**
 * Computes a terrain + 4/3 Earth curvature + 60% 1st-Fresnel LOS profile
 * supporting 915 MHz LoRa, 146 MHz 2m, 446 MHz 70cm, 2.4 GHz, and Optical LOS
 * with independent observer and target antenna heights AGL.
 *
 * Wraps `viewer/src/tools/los_profile.ts` for live terrain sampling while
 * accepting an optional `elevationSampler` for deterministic unit tests.
 */
export async function computeMobileLosProfile(
  opts: MobileLosOptions,
): Promise<MobileLosResult> {
  const observerHeightM = clampHeight(opts.observerHeightM, 2.0);
  const targetHeightM = clampHeight(opts.targetHeightM, 2.0);
  const compareTier = opts.compareTier ?? '1m';
  const startLabel = opts.startLabel?.trim() || 'Point A';
  const endLabel = opts.endLabel?.trim() || 'Point B';
  const lambda = wavelengthForMobileFreq(opts.freq);

  let coords: Array<[number, number]> = [];
  let terrainElevs: number[] = [];
  let sampledSlopes: Array<number | null> = [];
  let hasTerrainData = false;
  let totalDistM = Math.max(1, haversineMeters(opts.start, opts.end));

  if (opts.elevationSampler) {
    const sampleCount = Math.max(12, Math.min(400, Math.round(opts.sampleCount ?? DEFAULT_SAMPLE_COUNT)));
    for (let i = 0; i < sampleCount; i++) {
      const t = i / (sampleCount - 1);
      coords.push([
        opts.start[0] + (opts.end[0] - opts.start[0]) * t,
        opts.start[1] + (opts.end[1] - opts.start[1]) * t,
      ]);
    }
    const fetched = await Promise.all(coords.map(([lon, lat]) => opts.elevationSampler!(lon, lat)));
    const firstValid = fetched.find((s) => s.elevM !== null && Number.isFinite(s.elevM))?.elevM;
    hasTerrainData = firstValid !== undefined;
    let lastValid = firstValid ?? 0;
    terrainElevs = fetched.map((s) => {
      if (s.elevM !== null && Number.isFinite(s.elevM)) {
        lastValid = s.elevM;
        return s.elevM;
      }
      return lastValid;
    });
    sampledSlopes = fetched.map((s) => s.slopeDeg);
  } else {
    // Warm unique tiles first (<=4 concurrent fetches) so computeLosProfile's 200 samples
    // hit elevCache in <1ms with zero loopback connection resets.
    hasTerrainData = await prewarmPathElevationTiles(
      opts.start,
      opts.end,
      compareTier,
      14,
      DEFAULT_SAMPLE_COUNT,
    );
    // Delegate terrain profile sampling directly to viewer/src/tools/los_profile.ts
    const baseFreq =
      opts.freq === 'optical' ? 'optical' : opts.freq === '146' ? '146' : '915';
    const baseRes = await computeLosProfile({
      presetId: 'mobile_los',
      start: opts.start,
      end: opts.end,
      startLabel,
      endLabel,
      freq: baseFreq,
      compareTier,
      antennaHeightM: observerHeightM,
    });
    coords = baseRes.samples.map((s) => [s.lon, s.lat]);
    terrainElevs = baseRes.samples.map((s) => s.terrainElevM);
    sampledSlopes = baseRes.samples.map(() => null);
    totalDistM = Math.max(1, baseRes.distanceKm * 1000);
  }

  const n = terrainElevs.length;
  const elevStart = terrainElevs[0] + observerHeightM;
  const elevEnd = terrainElevs[n - 1] + targetHeightM;
  const stepM = totalDistM / Math.max(1, n - 1);

  let minElevM = Infinity;
  let maxElevM = -Infinity;
  let elevGainM = 0;
  let elevLossM = 0;
  let maxSlopeDeg = 0;
  let minClearanceM = Infinity;
  let maxFresnelRadiusM = 0;
  let obstructedCount = 0;

  const samples: LosSamplePoint[] = [];

  for (let i = 0; i < n; i++) {
    const t = n > 1 ? i / (n - 1) : 0;
    const d1 = t * totalDistM;
    const d2 = (1 - t) * totalDistM;
    const terr = terrainElevs[i];
    const sight = elevStart + (elevEnd - elevStart) * t;
    const fresnelFull =
      lambda > 0 && d1 > 0 && d2 > 0 ? Math.sqrt((lambda * d1 * d2) / totalDistM) : 0;
    const fresnel = fresnelFull * FRESNEL_CLEARANCE_RATIO;
    const earthBulge = (d1 * d2) / (2 * EFFECTIVE_EARTH_RADIUS_M);

    if (fresnel > maxFresnelRadiusM) maxFresnelRadiusM = fresnel;
    if (terr < minElevM) minElevM = terr;
    if (terr > maxElevM) maxElevM = terr;

    if (i > 0) {
      const dz = terr - terrainElevs[i - 1];
      if (dz > 0) elevGainM += dz;
      else elevLossM += -dz;
      const segSlope = Math.atan(Math.abs(dz) / stepM) * (180 / Math.PI);
      if (segSlope > maxSlopeDeg) maxSlopeDeg = segSlope;
    }
    const sampleSlope = sampledSlopes[i];
    if (sampleSlope !== null && Number.isFinite(sampleSlope) && sampleSlope > maxSlopeDeg) {
      maxSlopeDeg = sampleSlope;
    }

    if (i > 0 && i < n - 1) {
      const clearance = sight - (terr + earthBulge) - fresnel;
      if (clearance < minClearanceM) minClearanceM = clearance;
      if (clearance < 0) obstructedCount++;
    }

    samples.push({
      lon: coords[i][0],
      lat: coords[i][1],
      distKm: d1 / 1000,
      terrainElevM: terr,
      sightlineElevM: sight,
      fresnelRadiusM: fresnel,
    });
  }

  if (!Number.isFinite(minClearanceM)) {
    minClearanceM = 0;
  }

  const distanceKm = totalDistM / 1000;
  const distanceMi = distanceKm * 0.621371;
  const innerCount = Math.max(1, n - 2);
  const obstructedPct = (obstructedCount / innerCount) * 100;

  return {
    presetId: 'mobile_los',
    start: opts.start,
    end: opts.end,
    startLabel,
    endLabel,
    freq: opts.freq,
    observerHeightM,
    targetHeightM,
    maxFresnelRadiusM,
    hasTerrainData,
    clear: minClearanceM >= 0,
    clearanceMarginM: minClearanceM,
    obstructedPct,
    distanceKm,
    distanceMi,
    minElevM: Number.isFinite(minElevM) ? minElevM : 0,
    maxElevM: Number.isFinite(maxElevM) ? maxElevM : 0,
    elevGainM,
    elevLossM,
    maxSlopeDeg,
    samples,
  };
}

/**
 * Renders the elevation & 60% Fresnel zone SVG chart by delegating to
 * `viewer/src/tools/los_profile.ts#renderLosSvg`.
 */
export function renderMobileLosSvg(res: MobileLosResult): string {
  const compat: LosAnalysisResult = {
    ...res,
    freq: res.freq === 'optical' ? 'optical' : res.freq === '146' ? '146' : '915',
  };
  return renderLosSvg(compat);
}

// ---------------------------------------------------------------------------
// MapLibre Interactive 2-Tap A->B Controller
// ---------------------------------------------------------------------------

export const LOS_SOURCE_ID = 'tactical-los-source';
export const LOS_LAYER_IDS = [
  'tactical-los-line-casing',
  'tactical-los-line',
  'tactical-los-points',
  'tactical-los-labels',
] as const;

export interface LosControllerState {
  pointA: [number, number] | null;
  pointB: [number, number] | null;
  freq: MobileLosFreqId;
  observerHeightM: number;
  targetHeightM: number;
  computing: boolean;
  result: MobileLosResult | null;
  error: string | null;
}

export class MobileLosToolController {
  private map: maplibregl.Map;
  private onChange: (state: LosControllerState) => void;
  private state: LosControllerState = {
    pointA: null,
    pointB: null,
    freq: '915',
    observerHeightM: 2,
    targetHeightM: 2,
    computing: false,
    result: null,
    error: null,
  };
  private computeSeq = 0;
  private syncRetryBound = false;

  constructor(map: maplibregl.Map, onChange: (state: LosControllerState) => void) {
    this.map = map;
    this.onChange = onChange;
  }

  getState(): LosControllerState {
    return { ...this.state };
  }

  hasOverlay(): boolean {
    return this.state.pointA !== null || this.state.pointB !== null;
  }

  handleMapTap(lon: number, lat: number): 'set-a' | 'set-b' {
    if (!this.state.pointA || (this.state.pointA && this.state.pointB)) {
      this.state = {
        ...this.state,
        pointA: [lon, lat],
        pointB: null,
        result: null,
        error: null,
        computing: false,
      };
      this.computeSeq++;
      this.syncMapLayers();
      this.onChange(this.getState());
      return 'set-a';
    }
    this.state = {
      ...this.state,
      pointB: [lon, lat],
      error: null,
    };
    this.syncMapLayers();
    this.onChange(this.getState());
    void this.recompute();
    return 'set-b';
  }

  setFreq(freq: MobileLosFreqId): void {
    if (this.state.freq === freq) return;
    this.state = { ...this.state, freq };
    this.onChange(this.getState());
    if (this.state.pointA && this.state.pointB) {
      void this.recompute();
    }
  }

  setHeights(observerHeightM: number, targetHeightM: number): void {
    const obs = clampHeight(observerHeightM, this.state.observerHeightM);
    const tgt = clampHeight(targetHeightM, this.state.targetHeightM);
    if (obs === this.state.observerHeightM && tgt === this.state.targetHeightM) return;
    this.state = { ...this.state, observerHeightM: obs, targetHeightM: tgt };
    this.onChange(this.getState());
    if (this.state.pointA && this.state.pointB) {
      void this.recompute();
    }
  }

  reverse(): void {
    if (!this.state.pointA && !this.state.pointB) return;
    const prevA = this.state.pointA;
    const prevB = this.state.pointB;
    const prevObs = this.state.observerHeightM;
    const prevTgt = this.state.targetHeightM;
    this.state = {
      ...this.state,
      pointA: prevB,
      pointB: prevA,
      observerHeightM: prevTgt,
      targetHeightM: prevObs,
      result: null,
      error: null,
    };
    this.syncMapLayers();
    this.onChange(this.getState());
    if (this.state.pointA && this.state.pointB) {
      void this.recompute();
    }
  }

  clear(): void {
    this.computeSeq++;
    this.state = {
      ...this.state,
      pointA: null,
      pointB: null,
      computing: false,
      result: null,
      error: null,
    };
    this.syncMapLayers();
    this.onChange(this.getState());
  }

  async recompute(): Promise<void> {
    const start = this.state.pointA;
    const end = this.state.pointB;
    if (!start || !end) return;
    const seq = ++this.computeSeq;
    this.state = { ...this.state, computing: true, error: null };
    this.syncMapLayers();
    this.onChange(this.getState());

    try {
      const res = await computeMobileLosProfile({
        start,
        end,
        startLabel: 'A',
        endLabel: 'B',
        freq: this.state.freq,
        observerHeightM: this.state.observerHeightM,
        targetHeightM: this.state.targetHeightM,
      });
      if (seq !== this.computeSeq) return;
      this.state = { ...this.state, computing: false, result: res, error: null };
      this.syncMapLayers();
      this.onChange(this.getState());
    } catch (err) {
      if (seq !== this.computeSeq) return;
      this.state = {
        ...this.state,
        computing: false,
        error: err instanceof Error ? err.message : 'LOS calculation failed',
      };
      this.syncMapLayers();
      this.onChange(this.getState());
    }
  }

  private buildGeoJson(): GeoJSON.FeatureCollection {
    const features: GeoJSON.Feature[] = [];
    const { pointA, pointB, result, computing } = this.state;
    if (pointA && pointB) {
      const status = computing ? 'pending' : result ? (result.clear ? 'clear' : 'blocked') : 'pending';
      features.push({
        type: 'Feature',
        properties: { kind: 'los-line', status },
        geometry: { type: 'LineString', coordinates: [pointA, pointB] },
      });
    }
    if (pointA) {
      features.push({
        type: 'Feature',
        properties: { kind: 'los-point', role: 'A', label: 'A' },
        geometry: { type: 'Point', coordinates: pointA },
      });
    }
    if (pointB) {
      features.push({
        type: 'Feature',
        properties: { kind: 'los-point', role: 'B', label: 'B' },
        geometry: { type: 'Point', coordinates: pointB },
      });
    }
    return { type: 'FeatureCollection', features };
  }

  private scheduleSyncRetry(): void {
    if (this.syncRetryBound || !this.map) return;
    this.syncRetryBound = true;
    const retry = () => {
      this.syncRetryBound = false;
      this.syncMapLayers();
    };
    this.map.once('styledata', retry);
  }

  syncMapLayers(): void {
    if (!this.map) return;
    let styleLayers: unknown[] | undefined;
    try {
      styleLayers = this.map.getStyle()?.layers;
    } catch {
      styleLayers = undefined;
    }
    // Note: Do NOT gate on `map.isStyleLoaded()`, which returns `false` whenever
    // 3D DEM / relief / contour tiles are in-flight and silently drops overlays.
    if (!styleLayers || styleLayers.length === 0) {
      if (this.hasOverlay()) this.scheduleSyncRetry();
      return;
    }
    const fc = this.buildGeoJson();
    try {
      const existingSrc = this.map.getSource(LOS_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
      if (existingSrc) {
        existingSrc.setData(fc);
      } else if (fc.features.length > 0) {
        this.map.addSource(LOS_SOURCE_ID, { type: 'geojson', data: fc });
      } else {
        return;
      }

      if (!this.map.getLayer('tactical-los-line-casing')) {
        this.map.addLayer({
          id: 'tactical-los-line-casing',
          type: 'line',
          source: LOS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'los-line'],
          paint: {
            'line-color': '#0b1015',
            'line-width': 6,
            'line-opacity': 0.9,
          },
        });
      }
      if (!this.map.getLayer('tactical-los-line')) {
        this.map.addLayer({
          id: 'tactical-los-line',
          type: 'line',
          source: LOS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'los-line'],
          paint: {
            'line-color': [
              'match',
              ['get', 'status'],
              'clear',
              '#00ebbe',
              'blocked',
              '#ff5252',
              '#f2b234',
            ],
            'line-width': 3.5,
            'line-dasharray': [2.5, 1.5],
          },
        });
      }
      if (!this.map.getLayer('tactical-los-points')) {
        this.map.addLayer({
          id: 'tactical-los-points',
          type: 'circle',
          source: LOS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'los-point'],
          paint: {
            'circle-radius': 9,
            'circle-color': [
              'match',
              ['get', 'role'],
              'A',
              '#f2b234',
              '#38bdf8',
            ],
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 2.5,
          },
        });
      }
      if (!this.map.getLayer('tactical-los-labels')) {
        try {
          this.map.addLayer({
            id: 'tactical-los-labels',
            type: 'symbol',
            source: LOS_SOURCE_ID,
            filter: ['==', ['get', 'kind'], 'los-point'],
            layout: {
              'text-field': ['get', 'label'],
              'text-size': 11,
              'text-allow-overlap': true,
              'text-ignore-placement': true,
            },
            paint: {
              'text-color': '#0b1015',
            },
          });
        } catch {
          // Offline styles without glyphs remain valid with circle markers alone
        }
      }
    } catch {
      if (this.hasOverlay()) this.scheduleSyncRetry();
    }
  }

  destroy(): void {
    this.computeSeq++;
    if (!this.map) return;
    for (const id of [...LOS_LAYER_IDS].reverse()) {
      if (this.map.getLayer(id)) {
        try { this.map.removeLayer(id); } catch { /* ignore */ }
      }
    }
    if (this.map.getSource(LOS_SOURCE_ID)) {
      try { this.map.removeSource(LOS_SOURCE_ID); } catch { /* ignore */ }
    }
  }
}
