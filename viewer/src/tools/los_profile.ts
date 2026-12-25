import { sampleElevationAndSlope, type CompareTier } from '../protocol/terrain_relief_proto';

export type LosFrequencyId = '915' | '146' | 'optical';

export interface LosPreset {
  id: string;
  label: string;
  start: [number, number];
  end: [number, number];
  startLabel: string;
  endLabel: string;
  defaultFreq: LosFrequencyId;
}

export interface MapConfigLosPreset {
  id: string;
  label: string;
  a?: [number, number];
  b?: [number, number];
  start?: [number, number];
  end?: [number, number];
  startLabel?: string;
  endLabel?: string;
  defaultFreq?: LosFrequencyId;
}

export const LOS_PRESETS: readonly LosPreset[] = [
  {
    id: 'el_cap_half_dome',
    label: 'El Capitan → Half Dome (Radio/Visual LOS)',
    start: [-119.6377, 37.7341],
    end: [-119.5332, 37.7459],
    startLabel: 'El Capitan',
    endLabel: 'Half Dome',
    defaultFreq: '915',
  },
  {
    id: 'village_glacier_point',
    label: 'Yosemite Village → Glacier Point (Trail Profile)',
    start: [-119.5885, 37.7485],
    end: [-119.5728, 37.7279],
    startLabel: 'Yosemite Village',
    endLabel: 'Glacier Point',
    defaultFreq: 'optical',
  },
];

function isLonLatTuple(val: unknown): val is [number, number] {
  return (
    Array.isArray(val) &&
    val.length === 2 &&
    typeof val[0] === 'number' &&
    Number.isFinite(val[0]) &&
    typeof val[1] === 'number' &&
    Number.isFinite(val[1])
  );
}

function deriveEndpointLabels(label: string): [string, string] {
  const base = label.replace(/\s*\([^)]*\)\s*$/, '').trim();
  const parts = base.split(/\s*(?:→|->|—|–|\s+to\s+)\s*/i);
  if (parts.length >= 2 && parts[0].trim() && parts[1].trim()) {
    return [parts[0].trim(), parts[1].trim()];
  }
  return ['Point A', 'Point B'];
}

export function resolveLosPresets(rawPresets?: readonly MapConfigLosPreset[]): LosPreset[] {
  if (!Array.isArray(rawPresets) || rawPresets.length === 0) {
    return [...LOS_PRESETS];
  }
  const resolved: LosPreset[] = [];
  for (const item of rawPresets) {
    if (!item || typeof item.id !== 'string' || !item.id.trim()) continue;
    const start = isLonLatTuple(item.a)
      ? item.a
      : isLonLatTuple(item.start)
        ? item.start
        : null;
    const end = isLonLatTuple(item.b)
      ? item.b
      : isLonLatTuple(item.end)
        ? item.end
        : null;
    if (!start || !end) continue;
    const label =
      typeof item.label === 'string' && item.label.trim() ? item.label.trim() : item.id.trim();
    const [fallbackStart, fallbackEnd] = deriveEndpointLabels(label);
    const freq: LosFrequencyId =
      item.defaultFreq === '146' || item.defaultFreq === 'optical' ? item.defaultFreq : '915';
    resolved.push({
      id: item.id.trim(),
      label,
      start: [start[0], start[1]],
      end: [end[0], end[1]],
      startLabel: item.startLabel?.trim() || fallbackStart,
      endLabel: item.endLabel?.trim() || fallbackEnd,
      defaultFreq: freq,
    });
  }
  return resolved.length > 0 ? resolved : [...LOS_PRESETS];
}

export interface LosSamplePoint {
  lon: number;
  lat: number;
  distKm: number;
  terrainElevM: number;
  sightlineElevM: number;
  fresnelRadiusM: number;
}

export interface LosAnalysisResult {
  presetId: string;
  start: [number, number];
  end: [number, number];
  startLabel: string;
  endLabel: string;
  freq: LosFrequencyId;
  clear: boolean;
  clearanceMarginM: number;
  obstructedPct: number;
  distanceKm: number;
  distanceMi: number;
  minElevM: number;
  maxElevM: number;
  elevGainM: number;
  elevLossM: number;
  maxSlopeDeg: number;
  samples: LosSamplePoint[];
}

const SPEED_OF_LIGHT = 299_792_458; // m/s
const EFFECTIVE_EARTH_RADIUS_M = 8_495_000; // 4/3 Earth curvature radius
const SAMPLE_COUNT = 200;
const FRESNEL_CLEARANCE_RATIO = 0.6;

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

function wavelengthMeters(freq: LosFrequencyId): number {
  if (freq === '915') return SPEED_OF_LIGHT / 915_000_000;
  if (freq === '146') return SPEED_OF_LIGHT / 146_000_000;
  return 0;
}

export async function computeLosProfile(opts: {
  presetId: string;
  start: [number, number];
  end: [number, number];
  startLabel?: string;
  endLabel?: string;
  freq: LosFrequencyId;
  compareTier?: CompareTier;
  antennaHeightM?: number;
}): Promise<LosAnalysisResult> {
  const totalDistM = Math.max(1, haversineMeters(opts.start, opts.end));
  const antennaH = opts.antennaHeightM ?? 2.0;
  const lambda = wavelengthMeters(opts.freq);
  const compareTier = opts.compareTier ?? '1m';

  const coords: Array<[number, number]> = [];
  for (let i = 0; i < SAMPLE_COUNT; i++) {
    const t = i / (SAMPLE_COUNT - 1);
    coords.push([
      opts.start[0] + (opts.end[0] - opts.start[0]) * t,
      opts.start[1] + (opts.end[1] - opts.start[1]) * t,
    ]);
  }

  const fetched = await Promise.all(
    coords.map(([lon, lat]) => sampleElevationAndSlope(lon, lat, compareTier, 14)),
  );

  // Fill any edge nodata via nearest valid sample
  const rawElevs = fetched.map((s) => s.elevM);
  let lastValid = rawElevs.find((v): v is number => v !== null) ?? 1200;
  const terrainElevs = rawElevs.map((v) => {
    if (v !== null && Number.isFinite(v)) {
      lastValid = v;
      return v;
    }
    return lastValid;
  });

  const elevStart = terrainElevs[0] + antennaH;
  const elevEnd = terrainElevs[SAMPLE_COUNT - 1] + antennaH;

  let minElevM = Infinity;
  let maxElevM = -Infinity;
  let elevGainM = 0;
  let elevLossM = 0;
  let maxSlopeDeg = 0;
  let minClearanceM = Infinity;
  let obstructedCount = 0;

  const stepM = totalDistM / (SAMPLE_COUNT - 1);
  const samples: LosSamplePoint[] = [];

  for (let i = 0; i < SAMPLE_COUNT; i++) {
    const t = i / (SAMPLE_COUNT - 1);
    const d1 = t * totalDistM;
    const d2 = (1 - t) * totalDistM;
    const terr = terrainElevs[i];
    const sight = elevStart + (elevEnd - elevStart) * t;
    const fresnelFull = lambda > 0 && d1 > 0 && d2 > 0 ? Math.sqrt((lambda * d1 * d2) / totalDistM) : 0;
    const fresnel = fresnelFull * FRESNEL_CLEARANCE_RATIO;
    const earthBulge = (d1 * d2) / (2 * EFFECTIVE_EARTH_RADIUS_M);

    if (terr < minElevM) minElevM = terr;
    if (terr > maxElevM) maxElevM = terr;

    if (i > 0) {
      const dz = terr - terrainElevs[i - 1];
      if (dz > 0) elevGainM += dz;
      else elevLossM += -dz;
      const segSlope = Math.atan(Math.abs(dz) / stepM) * (180 / Math.PI);
      if (segSlope > maxSlopeDeg) maxSlopeDeg = segSlope;
    }
    const sampleSlope = fetched[i].slopeDeg;
    if (sampleSlope !== null && sampleSlope > maxSlopeDeg) {
      maxSlopeDeg = sampleSlope;
    }

    if (i > 0 && i < SAMPLE_COUNT - 1) {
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
  const obstructedPct = (obstructedCount / (SAMPLE_COUNT - 2)) * 100;

  return {
    presetId: opts.presetId,
    start: opts.start,
    end: opts.end,
    startLabel: opts.startLabel ?? 'Point A',
    endLabel: opts.endLabel ?? 'Point B',
    freq: opts.freq,
    clear: minClearanceM >= 0,
    clearanceMarginM: minClearanceM,
    obstructedPct,
    distanceKm,
    distanceMi,
    minElevM,
    maxElevM,
    elevGainM,
    elevLossM,
    maxSlopeDeg,
    samples,
  };
}

export function renderLosSvg(res: LosAnalysisResult): string {
  const w = 680;
  const h = 195;
  const padL = 52;
  const padR = 18;
  const padT = 18;
  const padB = 28;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  let yMin = res.minElevM;
  let yMax = res.maxElevM;
  for (const s of res.samples) {
    yMax = Math.max(yMax, s.sightlineElevM + s.fresnelRadiusM);
    yMin = Math.min(yMin, s.sightlineElevM - s.fresnelRadiusM);
  }
  const span = Math.max(50, yMax - yMin);
  yMin = Math.floor((yMin - span * 0.08) / 50) * 50;
  yMax = Math.ceil((yMax + span * 0.08) / 50) * 50;
  const ySpan = Math.max(1, yMax - yMin);
  const maxD = Math.max(0.01, res.distanceKm);

  const sx = (dKm: number) => padL + (dKm / maxD) * plotW;
  const sy = (elev: number) => padT + (1 - (elev - yMin) / ySpan) * plotH;

  // Terrain area path
  const terrPoints = res.samples.map((s) => `${sx(s.distKm).toFixed(1)},${sy(s.terrainElevM).toFixed(1)}`);
  const terrAreaD = `M ${padL},${padT + plotH} L ${terrPoints.join(' L ')} L ${padL + plotW},${padT + plotH} Z`;
  const terrLineD = `M ${terrPoints.join(' L ')}`;

  // Fresnel envelope path
  let fresnelBandD = '';
  if (res.freq !== 'optical') {
    const upper = res.samples.map(
      (s) => `${sx(s.distKm).toFixed(1)},${sy(s.sightlineElevM + s.fresnelRadiusM).toFixed(1)}`,
    );
    const lower = [...res.samples]
      .reverse()
      .map((s) => `${sx(s.distKm).toFixed(1)},${sy(s.sightlineElevM - s.fresnelRadiusM).toFixed(1)}`);
    fresnelBandD = `M ${upper.join(' L ')} L ${lower.join(' L ')} Z`;
  }

  const p0 = res.samples[0];
  const pN = res.samples[res.samples.length - 1];
  const sightColor = res.clear ? '#2fd180' : '#ef5350';

  // Grid ticks
  const yTicks = 4;
  let gridSvg = '';
  for (let i = 0; i <= yTicks; i++) {
    const val = yMin + (ySpan * i) / yTicks;
    const yy = sy(val).toFixed(1);
    gridSvg += `<line x1="${padL}" y1="${yy}" x2="${padL + plotW}" y2="${yy}" stroke="rgba(148,175,200,0.16)" stroke-dasharray="3,3" />`;
    gridSvg += `<text x="${padL - 6}" y="${Number(yy) + 3}" text-anchor="end" fill="#93a7ba" font-size="10" font-family="monospace">${Math.round(val)}m</text>`;
  }

  const xTicks = 4;
  for (let i = 0; i <= xTicks; i++) {
    const d = (maxD * i) / xTicks;
    const xx = sx(d).toFixed(1);
    gridSvg += `<text x="${xx}" y="${h - 8}" text-anchor="middle" fill="#93a7ba" font-size="10" font-family="monospace">${d.toFixed(1)}km</text>`;
  }

  const escapeXml = (s: string) =>
    s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  return `
<svg class="los-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="los-terr-grad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#8b9d77" stop-opacity="0.72" />
      <stop offset="100%" stop-color="#223026" stop-opacity="0.92" />
    </linearGradient>
  </defs>
  ${gridSvg}
  ${fresnelBandD ? `<path d="${fresnelBandD}" fill="rgba(77,184,255,0.18)" stroke="rgba(77,184,255,0.42)" stroke-width="0.8" />` : ''}
  <path d="${terrAreaD}" fill="url(#los-terr-grad)" />
  <path d="${terrLineD}" fill="none" stroke="#d0d9c8" stroke-width="1.8" />
  <line x1="${sx(p0.distKm).toFixed(1)}" y1="${sy(p0.sightlineElevM).toFixed(1)}" x2="${sx(pN.distKm).toFixed(1)}" y2="${sy(pN.sightlineElevM).toFixed(1)}" stroke="${sightColor}" stroke-width="2" stroke-dasharray="5,3" />
  <circle cx="${sx(p0.distKm).toFixed(1)}" cy="${sy(p0.sightlineElevM).toFixed(1)}" r="4" fill="#f2b234" />
  <circle cx="${sx(pN.distKm).toFixed(1)}" cy="${sy(pN.sightlineElevM).toFixed(1)}" r="4" fill="#4db8ff" />
  <text x="${padL + 6}" y="${padT + 12}" fill="#f2b234" font-size="10.5" font-weight="700" font-family="sans-serif">${escapeXml(res.startLabel)} (${Math.round(p0.terrainElevM)}m)</text>
  <text x="${padL + plotW - 6}" y="${padT + 12}" text-anchor="end" fill="#4db8ff" font-size="10.5" font-weight="700" font-family="sans-serif">${escapeXml(res.endLabel)} (${Math.round(pN.terrainElevM)}m)</text>
</svg>`.trim();
}
