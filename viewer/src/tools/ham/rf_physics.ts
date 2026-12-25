/**
 * Multi-band RF physics engine: FSPL, Earth curvature bulge, 1st Fresnel radius,
 * ITU-R P.526 single knife-edge & Epstein-Peterson multi-ridge diffraction,
 * optional ITU-R P.833 clutter loss, Dual-Site Relay intersection,
 * Link Budget, and "Reachable from Here" LOS-ranked station analyzer.
 */

export const SPEED_OF_LIGHT_MPS = 299_792_458;
export const EARTH_RADIUS_M = 6_371_000;
export const DEFAULT_K_FACTOR = 4 / 3;

export interface BandPreset {
  id: string;
  label: string;
  freqMhz: number;
}

export const BAND_PRESETS_MHZ: readonly BandPreset[] = [
  { id: '6m', label: '6 m (50.1 MHz)', freqMhz: 50.1 },
  { id: '2m', label: '2 m (146.0 MHz)', freqMhz: 146.0 },
  { id: 'nwr', label: 'NOAA NWR (162.5 MHz)', freqMhz: 162.5 },
  { id: '1.25m', label: '1.25 m (222.0 MHz)', freqMhz: 222.0 },
  { id: '70cm', label: '70 cm (440.0 MHz)', freqMhz: 440.0 },
  { id: '33cm', label: '33 cm / LoRa (915 MHz)', freqMhz: 915.0 },
  { id: '23cm', label: '23 cm (1296 MHz)', freqMhz: 1296.0 },
  { id: 'aredn24', label: 'AREDN 2.4 GHz (2412 MHz)', freqMhz: 2412.0 },
  { id: 'aredn34', label: 'AREDN 3.4 GHz (3400 MHz)', freqMhz: 3400.0 },
  { id: 'aredn58', label: 'AREDN 5.8 GHz (5800 MHz)', freqMhz: 5800.0 },
  { id: '3cm', label: '3 cm (10368 MHz)', freqMhz: 10368.0 },
];

export function clampFrequencyMhz(freqMhz: number): number {
  if (!Number.isFinite(freqMhz)) return 146.0;
  return Math.max(30, Math.min(24000, freqMhz));
}

export function haversineMeters(a: [number, number], b: [number, number]): number {
  const lat1 = (a[1] * Math.PI) / 180;
  const lat2 = (b[1] * Math.PI) / 180;
  const dLat = lat2 - lat1;
  const dLon = ((b[0] - a[0]) * Math.PI) / 180;
  const h =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
  return 2 * EARTH_RADIUS_M * Math.atan2(Math.sqrt(h), Math.sqrt(1 - h));
}

export function trueBearingDeg(from: [number, number], to: [number, number]): number {
  const lat1 = (from[1] * Math.PI) / 180;
  const lat2 = (to[1] * Math.PI) / 180;
  const dLon = ((to[0] - from[0]) * Math.PI) / 180;
  const y = Math.sin(dLon) * Math.cos(lat2);
  const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dLon);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

export function computeEarthBulgeM(
  d1M: number,
  d2M: number,
  kFactor = DEFAULT_K_FACTOR,
): number {
  if (d1M <= 0 || d2M <= 0 || kFactor <= 0) return 0;
  const rEff = kFactor * EARTH_RADIUS_M;
  return (d1M * d2M) / (2 * rEff);
}

export function computeFirstFresnelRadiusM(
  d1M: number,
  d2M: number,
  freqMhz: number,
): number {
  if (d1M <= 0 || d2M <= 0 || freqMhz <= 0) return 0;
  const lambda = SPEED_OF_LIGHT_MPS / (freqMhz * 1_000_000);
  return Math.sqrt((lambda * d1M * d2M) / (d1M + d2M));
}

export function computeFsplDb(distKm: number, freqMhz: number): number {
  const d = Math.max(0.001, distKm);
  const f = Math.max(1, freqMhz);
  return 32.44 + 20 * Math.log10(d) + 20 * Math.log10(f);
}

export function computeFresnelKirchhoffV(
  hM: number,
  d1M: number,
  d2M: number,
  freqMhz: number,
): number {
  if (d1M <= 0 || d2M <= 0 || freqMhz <= 0) return -10;
  const lambda = SPEED_OF_LIGHT_MPS / (freqMhz * 1_000_000);
  return hM * Math.sqrt((2 * (d1M + d2M)) / (lambda * d1M * d2M));
}

export function computeSingleKnifeEdgeDb(v: number): number {
  if (!Number.isFinite(v) || v <= -0.78) return 0;
  const inner = Math.sqrt((v - 0.1) * (v - 0.1) + 1) + v - 0.1;
  return Math.max(0, 6.9 + 20 * Math.log10(Math.max(1e-9, inner)));
}

export interface ProfilePoint {
  distM: number;
  elevM: number;
}

export interface DiffractionRidge {
  idx: number;
  distM: number;
  v: number;
  lossDb: number;
}

export interface EpsteinPetersonResult {
  totalLossDb: number;
  dominantRidgeIdx: number | null;
  dominantV: number;
  fresnel60ClearPct: number;
  ridges: DiffractionRidge[];
}

export function computeEpsteinPetersonDb(
  profile: readonly ProfilePoint[],
  freqMhz: number,
  kFactor = DEFAULT_K_FACTOR,
  minSeparationM = 50,
  txAbsM?: number,
  rxAbsM?: number,
): EpsteinPetersonResult {
  if (profile.length < 3) {
    return {
      totalLossDb: 0,
      dominantRidgeIdx: null,
      dominantV: -10,
      fresnel60ClearPct: 100,
      ridges: [],
    };
  }

  const n = profile.length;
  const startElev = txAbsM ?? profile[0].elevM + 2;
  const endElev = rxAbsM ?? profile[n - 1].elevM + 2;
  const totalDist = Math.max(1, profile[n - 1].distM - profile[0].distM);

  let minClearRatio = 1.0;
  for (let i = 1; i < n - 1; i++) {
    const d1 = profile[i].distM - profile[0].distM;
    const d2 = profile[n - 1].distM - profile[i].distM;
    if (d1 <= 0 || d2 <= 0) continue;
    const chord = startElev + (d1 / totalDist) * (endElev - startElev);
    const bulge = computeEarthBulgeM(d1, d2, kFactor);
    const f60 = 0.6 * computeFirstFresnelRadiusM(d1, d2, freqMhz);
    const effTerr = profile[i].elevM + bulge;
    if (f60 > 0) {
      const clearFrac = (chord - effTerr) / f60;
      if (clearFrac < minClearRatio) minClearRatio = clearFrac;
    } else if (chord - effTerr < 0) {
      minClearRatio = 0;
    }
  }
  const fresnel60ClearPct = Math.max(0, Math.min(100, minClearRatio * 100));

  const ridges: DiffractionRidge[] = [];
  let dominantRidgeIdx: number | null = null;
  let dominantV = -Infinity;

  function recurse(iStart: number, zStart: number, iEnd: number, zEnd: number, depth: number): number {
    if (depth > 4 || iEnd - iStart < 2) return 0;
    const dSpan = profile[iEnd].distM - profile[iStart].distM;
    if (dSpan < minSeparationM * 2) return 0;

    let bestIdx = -1;
    let bestV = -Infinity;
    for (let i = iStart + 1; i < iEnd; i++) {
      const d1 = profile[i].distM - profile[iStart].distM;
      const d2 = profile[iEnd].distM - profile[i].distM;
      if (d1 < minSeparationM || d2 < minSeparationM) continue;
      const chord = zStart + (d1 / dSpan) * (zEnd - zStart);
      const bulge = computeEarthBulgeM(d1, d2, kFactor);
      const h = profile[i].elevM + bulge - chord;
      const v = computeFresnelKirchhoffV(h, d1, d2, freqMhz);
      if (v > bestV) {
        bestV = v;
        bestIdx = i;
      }
    }

    if (bestIdx < 0 || bestV <= -0.78) {
      return 0;
    }

    const edgeLoss = computeSingleKnifeEdgeDb(bestV);
    ridges.push({
      idx: bestIdx,
      distM: profile[bestIdx].distM,
      v: bestV,
      lossDb: edgeLoss,
    });
    if (bestV > dominantV) {
      dominantV = bestV;
      dominantRidgeIdx = bestIdx;
    }

    const zDom = profile[bestIdx].elevM;
    const leftLoss = recurse(iStart, zStart, bestIdx, zDom, depth + 1);
    const rightLoss = recurse(bestIdx, zDom, iEnd, zEnd, depth + 1);
    return edgeLoss + leftLoss + rightLoss;
  }

  const rawTotal = recurse(0, startElev, n - 1, endElev, 0);
  const totalLossDb = Math.min(85, Math.max(0, rawTotal));

  return {
    totalLossDb,
    dominantRidgeIdx,
    dominantV: Number.isFinite(dominantV) ? dominantV : -10,
    fresnel60ClearPct,
    ridges,
  };
}

/**
 * 4-bit RF clutter class codes (Phase H5 `rf_clutter_*.zim`):
 * 0: bare/open, 1: water, 2: shrub/scrub, 3: forest/canopy, 4: suburban, 5: urban/dense
 */
export type RfClutterClass = 0 | 1 | 2 | 3 | 4 | 5;

const CLUTTER_BASE_LOSS_DB: Record<number, number> = {
  0: 0,
  1: 0,
  2: 2.5,
  3: 7.5,
  4: 9.0,
  5: 14.5,
};

/**
 * ITU-R P.833-inspired foliage/urban clutter attenuation along obstructed path segments.
 * Returns 0 dB cleanly when clutterSamples is empty / clutter pack is absent.
 */
export function computeClutterLossDb(
  clutterSamples: readonly number[],
  freqMhz: number,
  clutterSegmentDepthKm = 0.25,
): number {
  if (!clutterSamples || clutterSamples.length === 0) return 0;
  let weightedSum = 0;
  let nonOpenCount = 0;
  for (const cls of clutterSamples) {
    const base = CLUTTER_BASE_LOSS_DB[cls] ?? 0;
    if (base > 0) {
      weightedSum += base;
      nonOpenCount++;
    }
  }
  if (nonOpenCount === 0) return 0;
  const meanBase = weightedSum / clutterSamples.length;
  const fGhz = Math.max(0.05, freqMhz / 1000);
  const freqScale = Math.pow(fGhz, 0.38);
  const depthFactor = 1 - Math.exp(-Math.max(0.05, clutterSegmentDepthKm) / 0.15);
  const overCanopyCeilingDb = 24.0;
  return Math.min(overCanopyCeilingDb, Math.max(0, meanBase * freqScale * depthFactor));
}

export interface LinkBudgetParams {
  distKm: number;
  freqMhz: number;
  txPowerDbm: number;
  txCoaxLossDb?: number;
  txGainDbi?: number;
  rxGainDbi?: number;
  rxCoaxLossDb?: number;
  rxSensitivityDbm: number;
  diffractionLossDb?: number;
  clutterLossDb?: number;
}

export interface LinkBudgetResult {
  fsplDb: number;
  diffractionLossDb: number;
  clutterLossDb: number;
  totalPathLossDb: number;
  rxPowerDbm: number;
  fadeMarginDb: number;
}

export function computeLinkBudget(p: LinkBudgetParams): LinkBudgetResult {
  const fsplDb = computeFsplDb(p.distKm, p.freqMhz);
  const diffractionLossDb = Math.max(0, p.diffractionLossDb ?? 0);
  const clutterLossDb = Math.max(0, p.clutterLossDb ?? 0);
  const totalPathLossDb = fsplDb + diffractionLossDb + clutterLossDb;
  const txGain = p.txGainDbi ?? 0;
  const rxGain = p.rxGainDbi ?? 0;
  const txCoax = p.txCoaxLossDb ?? 0;
  const rxCoax = p.rxCoaxLossDb ?? 0;
  const rxPowerDbm = p.txPowerDbm - txCoax + txGain - totalPathLossDb + rxGain - rxCoax;
  const fadeMarginDb = rxPowerDbm - p.rxSensitivityDbm;
  return {
    fsplDb,
    diffractionLossDb,
    clutterLossDb,
    totalPathLossDb,
    rxPowerDbm,
    fadeMarginDb,
  };
}

export interface DualSiteRelayResult {
  rgba: Uint8ClampedArray;
  mask: Uint8Array;
  mutualCount: number;
  totalPixels: number;
}

function isPixelVisible(buf: Uint8Array | Uint8ClampedArray, pxIdx: number, isRgba: boolean): boolean {
  if (!isRgba) return buf[pxIdx] > 0;
  const off = pxIdx * 4;
  return buf[off + 3] > 0 && buf[off + 1] > buf[off];
}

export function intersectDualSiteViewsheds(
  visA: Uint8Array | Uint8ClampedArray,
  visB: Uint8Array | Uint8ClampedArray,
  width: number,
  height: number,
): DualSiteRelayResult {
  const totalPixels = width * height;
  const isRgbaA = visA.length === totalPixels * 4;
  const isRgbaB = visB.length === totalPixels * 4;
  const mask = new Uint8Array(totalPixels);
  const rgba = new Uint8ClampedArray(totalPixels * 4);
  let mutualCount = 0;

  for (let i = 0; i < totalPixels; i++) {
    if (isPixelVisible(visA, i, isRgbaA) && isPixelVisible(visB, i, isRgbaB)) {
      mask[i] = 1;
      mutualCount++;
      const p = i * 4;
      rgba[p] = 245;
      rgba[p + 1] = 158;
      rgba[p + 2] = 11;
      rgba[p + 3] = 210;
    }
  }
  return { rgba, mask, mutualCount, totalPixels };
}

export type ReachabilityStatus = 'CLEAR' | 'DIFFRACTION' | 'BLOCKED';

export interface HamStationRecord {
  id: string;
  callsign?: string;
  name: string;
  kind: string;
  mode?: string;
  lat: number;
  lon: number;
  elevM?: number;
  freqMhz?: number;
  offsetMhz?: number;
  toneCtcss?: number;
  source: string;
  aglM?: number;
  pointOnly?: boolean;
  meta?: Record<string, unknown>;
}

export interface ReachableStationQuery {
  observerLon: number;
  observerLat: number;
  observerAglM: number;
  radiusKm: number; // clamped 10..150 km
  freqMhz: number;
  kFactor?: number;
  kinds?: string[];
  modes?: string[];
  txPowerDbm?: number;
  rxSensitivityDbm?: number;
  declDeg?: number;
}

export interface ReachableStationResult {
  stationId: string;
  callsign?: string;
  name: string;
  kind: string;
  mode?: string;
  freqMhz?: number;
  offsetMhz?: number;
  toneCtcss?: number;
  distKm: number;
  trueBearingDeg: number;
  magBearingDeg: number;
  status: ReachabilityStatus;
  fresnel60ClearPct: number;
  diffractionLossDb: number;
  totalPathLossDb: number;
  fadeMarginDb: number;
  source: string;
}

const STATUS_ORDER: Record<ReachabilityStatus, number> = {
  CLEAR: 0,
  DIFFRACTION: 1,
  BLOCKED: 2,
};

export async function analyzeReachableStations(
  query: ReachableStationQuery,
  stations: readonly HamStationRecord[],
  sampleElevProfile: (
    lonA: number,
    latA: number,
    lonB: number,
    latB: number,
    steps?: number,
  ) => Promise<number[]> | number[],
): Promise<ReachableStationResult[]> {
  const maxRadiusKm = Math.max(10, Math.min(150, query.radiusKm));
  const kFactor = query.kFactor ?? DEFAULT_K_FACTOR;
  const txPowerDbm = query.txPowerDbm ?? 37; // 5W HT default
  const rxSensitivityDbm = query.rxSensitivityDbm ?? -118;
  const declDeg = query.declDeg ?? 0;
  const kindSet = query.kinds?.length ? new Set(query.kinds.map((k) => k.toLowerCase())) : null;
  const modeSet = query.modes?.length ? new Set(query.modes.map((m) => m.toUpperCase())) : null;

  const obs: [number, number] = [query.observerLon, query.observerLat];
  const results: ReachableStationResult[] = [];

  for (const st of stations) {
    if (kindSet && !kindSet.has(st.kind.toLowerCase())) continue;
    if (modeSet && (!st.mode || !modeSet.has(st.mode.toUpperCase()))) continue;

    const distM = haversineMeters(obs, [st.lon, st.lat]);
    const distKm = distM / 1000;
    if (distKm > maxRadiusKm) continue;

    const elevs = await sampleElevProfile(obs[0], obs[1], st.lon, st.lat, 48);
    const n = Math.max(2, elevs.length);
    const stepM = Math.max(1, distM) / (n - 1);
    const profile: ProfilePoint[] = elevs.map((elevM, idx) => ({
      distM: idx * stepM,
      elevM: Number.isFinite(elevM) ? elevM : (st.elevM ?? 0),
    }));

    const txAbsM = (profile[0]?.elevM ?? 0) + Math.max(0.5, query.observerAglM);
    const rxAbsM = (st.elevM ?? profile[n - 1]?.elevM ?? 0) + Math.max(1, st.aglM ?? 10);
    const evalFreq = st.freqMhz && st.freqMhz >= 30 ? st.freqMhz : query.freqMhz;

    const diff = computeEpsteinPetersonDb(profile, evalFreq, kFactor, 50, txAbsM, rxAbsM);
    const lb = computeLinkBudget({
      distKm: Math.max(0.05, distKm),
      freqMhz: evalFreq,
      txPowerDbm,
      rxSensitivityDbm,
      diffractionLossDb: diff.totalLossDb,
    });

    let status: ReachabilityStatus = 'BLOCKED';
    if (diff.fresnel60ClearPct >= 60 && diff.totalLossDb <= 1.0) {
      status = 'CLEAR';
    } else if (diff.totalLossDb <= 20 && lb.fadeMarginDb >= -3) {
      status = 'DIFFRACTION';
    }

    const tBrg = trueBearingDeg(obs, [st.lon, st.lat]);
    const mBrg = (tBrg - declDeg + 360) % 360;

    results.push({
      stationId: st.id,
      callsign: st.callsign,
      name: st.name,
      kind: st.kind,
      mode: st.mode,
      freqMhz: st.freqMhz,
      offsetMhz: st.offsetMhz,
      toneCtcss: st.toneCtcss,
      distKm: Number(distKm.toFixed(2)),
      trueBearingDeg: Number(tBrg.toFixed(1)),
      magBearingDeg: Number(mBrg.toFixed(1)),
      status,
      fresnel60ClearPct: Number(diff.fresnel60ClearPct.toFixed(1)),
      diffractionLossDb: Number(diff.totalLossDb.toFixed(2)),
      totalPathLossDb: Number(lb.totalPathLossDb.toFixed(2)),
      fadeMarginDb: Number(lb.fadeMarginDb.toFixed(2)),
      source: st.source,
    });
  }

  results.sort((a, b) => {
    const s = STATUS_ORDER[a.status] - STATUS_ORDER[b.status];
    if (s !== 0) return s;
    if (Math.abs(b.fadeMarginDb - a.fadeMarginDb) > 0.1) return b.fadeMarginDb - a.fadeMarginDb;
    return a.distKm - b.distKm;
  });

  return results;
}
