/**
 * Pure WGS84 Maidenhead Grid Locator encoder/decoder, viewport grid overlay,
 * and rover edge/4-corner proximity calculator.
 */

export type MaidenheadLength = 2 | 4 | 6 | 8 | 10;

export interface MaidenheadDecoded {
  locator: string;
  length: MaidenheadLength;
  lat: number;
  lon: number;
  center: [number, number];
  bounds: [number, number, number, number];
}

export interface MaidenheadEdgeProximity {
  locator: string;
  level: MaidenheadLength;
  northM: number;
  southM: number;
  eastM: number;
  westM: number;
  nearestEdge: 'N' | 'S' | 'E' | 'W';
  nearestEdgeM: number;
  nearestCorner: [number, number];
  nearestCornerM: number;
  hysteresisWarn: boolean;
}

const WGS84_A = 6378137.0;
const WGS84_F = 1 / 298.257223563;
const WGS84_E2 = 2 * WGS84_F - WGS84_F * WGS84_F;
const DEG2RAD = Math.PI / 180;

function normalizeLon(lon: number): number {
  let l = lon;
  while (l < -180) l += 360;
  while (l >= 180) l -= 360;
  return l;
}

function clampLat(lat: number): number {
  return Math.max(-90, Math.min(89.9999999, lat));
}

function metersPerDegLat(latDeg: number): number {
  const phi = latDeg * DEG2RAD;
  const sinPhi = Math.sin(phi);
  const denom = Math.pow(1 - WGS84_E2 * sinPhi * sinPhi, 1.5);
  return ((WGS84_A * (1 - WGS84_E2)) / denom) * DEG2RAD;
}

function metersPerDegLon(latDeg: number): number {
  const phi = latDeg * DEG2RAD;
  const sinPhi = Math.sin(phi);
  const n = WGS84_A / Math.sqrt(1 - WGS84_E2 * sinPhi * sinPhi);
  return n * Math.cos(phi) * DEG2RAD;
}

export function geodesicDistanceM(
  lonA: number,
  latA: number,
  lonB: number,
  latB: number,
): number {
  const midLat = (latA + latB) * 0.5;
  const dLatM = (latB - latA) * metersPerDegLat(midLat);
  let dLon = lonB - lonA;
  if (dLon > 180) dLon -= 360;
  if (dLon < -180) dLon += 360;
  const dLonM = dLon * metersPerDegLon(midLat);
  return Math.hypot(dLonM, dLatM);
}

export function encodeMaidenhead(
  lat: number,
  lon: number,
  len: MaidenheadLength = 8,
): string {
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
    throw new RangeError('Latitude and longitude must be finite numbers');
  }
  const normLon = normalizeLon(lon) + 180;
  const normLat = clampLat(lat) + 90;

  let remLon = normLon;
  let remLat = normLat;

  const fLon = Math.min(17, Math.floor(remLon / 20));
  const fLat = Math.min(17, Math.floor(remLat / 10));
  remLon -= fLon * 20;
  remLat -= fLat * 10;

  let out = String.fromCharCode(65 + fLon) + String.fromCharCode(65 + fLat);
  if (len === 2) return out;

  const sLon = Math.min(9, Math.floor(remLon / 2));
  const sLat = Math.min(9, Math.floor(remLat / 1));
  remLon -= sLon * 2;
  remLat -= sLat * 1;
  out += String(sLon) + String(sLat);
  if (len === 4) return out;

  const subLonStep = 2 / 24;
  const subLatStep = 1 / 24;
  const ssLon = Math.min(23, Math.floor(remLon / subLonStep));
  const ssLat = Math.min(23, Math.floor(remLat / subLatStep));
  remLon -= ssLon * subLonStep;
  remLat -= ssLat * subLatStep;
  out += String.fromCharCode(97 + ssLon) + String.fromCharCode(97 + ssLat);
  if (len === 6) return out;

  const extLonStep = subLonStep / 10;
  const extLatStep = subLatStep / 10;
  const exLon = Math.min(9, Math.floor(remLon / extLonStep));
  const exLat = Math.min(9, Math.floor(remLat / extLatStep));
  remLon -= exLon * extLonStep;
  remLat -= exLat * extLatStep;
  out += String(exLon) + String(exLat);
  if (len === 8) return out;

  const deepLonStep = extLonStep / 24;
  const deepLatStep = extLatStep / 24;
  const dLon = Math.min(23, Math.floor(remLon / deepLonStep));
  const dLat = Math.min(23, Math.floor(remLat / deepLatStep));
  out += String.fromCharCode(97 + dLon) + String.fromCharCode(97 + dLat);
  return out;
}

export function decodeMaidenhead(rawLocator: string): MaidenheadDecoded {
  const loc = rawLocator.trim();
  const len = loc.length;
  if (len !== 2 && len !== 4 && len !== 6 && len !== 8 && len !== 10) {
    throw new Error(`Invalid Maidenhead locator length (${len}): ${rawLocator}`);
  }

  const u0 = loc.charCodeAt(0) & ~32;
  const u1 = loc.charCodeAt(1) & ~32;
  if (u0 < 65 || u0 > 82 || u1 < 65 || u1 > 82) {
    throw new Error(`Invalid Maidenhead field characters: ${rawLocator}`);
  }

  let lon = (u0 - 65) * 20 - 180;
  let lat = (u1 - 65) * 10 - 90;
  let dLon = 20;
  let dLat = 10;
  let canonical = String.fromCharCode(u0) + String.fromCharCode(u1);

  if (len >= 4) {
    const d0 = Number(loc[2]);
    const d1 = Number(loc[3]);
    if (!Number.isInteger(d0) || !Number.isInteger(d1) || loc[2] < '0' || loc[2] > '9' || loc[3] < '0' || loc[3] > '9') {
      throw new Error(`Invalid Maidenhead square digits: ${rawLocator}`);
    }
    dLon = 2;
    dLat = 1;
    lon += d0 * dLon;
    lat += d1 * dLat;
    canonical += loc.slice(2, 4);
  }

  if (len >= 6) {
    const c0 = loc.charCodeAt(4) | 32;
    const c1 = loc.charCodeAt(5) | 32;
    if (c0 < 97 || c0 > 120 || c1 < 97 || c1 > 120) {
      throw new Error(`Invalid Maidenhead subsquare characters: ${rawLocator}`);
    }
    dLon = 2 / 24;
    dLat = 1 / 24;
    lon += (c0 - 97) * dLon;
    lat += (c1 - 97) * dLat;
    canonical += String.fromCharCode(c0) + String.fromCharCode(c1);
  }

  if (len >= 8) {
    const d0 = Number(loc[6]);
    const d1 = Number(loc[7]);
    if (!Number.isInteger(d0) || !Number.isInteger(d1) || loc[6] < '0' || loc[6] > '9' || loc[7] < '0' || loc[7] > '9') {
      throw new Error(`Invalid Maidenhead extended digits: ${rawLocator}`);
    }
    dLon = 2 / 240;
    dLat = 1 / 240;
    lon += d0 * dLon;
    lat += d1 * dLat;
    canonical += loc.slice(6, 8);
  }

  if (len === 10) {
    const c0 = loc.charCodeAt(8) | 32;
    const c1 = loc.charCodeAt(9) | 32;
    if (c0 < 97 || c0 > 120 || c1 < 97 || c1 > 120) {
      throw new Error(`Invalid Maidenhead 10-char suffix: ${rawLocator}`);
    }
    dLon = 2 / 5760;
    dLat = 1 / 5760;
    lon += (c0 - 97) * dLon;
    lat += (c1 - 97) * dLat;
    canonical += String.fromCharCode(c0) + String.fromCharCode(c1);
  }

  const centerLon = lon + dLon * 0.5;
  const centerLat = lat + dLat * 0.5;

  return {
    locator: canonical,
    length: len as MaidenheadLength,
    lat: centerLat,
    lon: centerLon,
    center: [centerLon, centerLat],
    bounds: [lon, lat, lon + dLon, lat + dLat],
  };
}

export function maidenheadCellSizeDeg(level: MaidenheadLength): [number, number] {
  switch (level) {
    case 2:
      return [20, 10];
    case 4:
      return [2, 1];
    case 6:
      return [2 / 24, 1 / 24];
    case 8:
      return [2 / 240, 1 / 240];
    case 10:
      return [2 / 5760, 1 / 5760];
  }
}

export const MAX_MAIDENHEAD_VIEWPORT_LINES = 400;

export function generateViewportGrid(
  bounds: [number, number, number, number],
  level: MaidenheadLength,
  maxLines = MAX_MAIDENHEAD_VIEWPORT_LINES,
): GeoJSON.FeatureCollection {
  const [rawMinLon, rawMinLat, rawMaxLon, rawMaxLat] = bounds;
  const minLon = Math.max(-180, Math.min(180, rawMinLon));
  const maxLon = Math.max(-180, Math.min(180, rawMaxLon));
  const minLat = Math.max(-89.9, Math.min(89.9, rawMinLat));
  const maxLat = Math.max(-89.9, Math.min(89.9, rawMaxLat));

  let effectiveLevel: MaidenheadLength = level;
  let [stepLon, stepLat] = maidenheadCellSizeDeg(effectiveLevel);

  const countLines = (sLon: number, sLat: number): number => {
    const nx = Math.max(0, Math.ceil((maxLon - minLon) / sLon)) + 1;
    const ny = Math.max(0, Math.ceil((maxLat - minLat) / sLat)) + 1;
    return nx + ny;
  };

  // Auto-coarsen if requested precision exceeds line budget
  const order: MaidenheadLength[] = [10, 8, 6, 4, 2];
  let idx = order.indexOf(effectiveLevel);
  while (idx < order.length - 1 && countLines(stepLon, stepLat) > maxLines) {
    idx++;
    effectiveLevel = order[idx];
    [stepLon, stepLat] = maidenheadCellSizeDeg(effectiveLevel);
  }

  const startX = Math.floor((minLon + 180) / stepLon) * stepLon - 180;
  const endX = Math.ceil((maxLon + 180) / stepLon) * stepLon - 180;
  const startY = Math.floor((minLat + 90) / stepLat) * stepLat - 90;
  const endY = Math.ceil((maxLat + 90) / stepLat) * stepLat - 90;

  const features: GeoJSON.Feature[] = [];
  let lineCount = 0;

  for (let x = startX; x <= endX + stepLon * 0.01 && lineCount < maxLines; x += stepLon) {
    const clampedX = Math.max(-180, Math.min(180, x));
    features.push({
      type: 'Feature',
      geometry: {
        type: 'LineString',
        coordinates: [
          [clampedX, minLat],
          [clampedX, maxLat],
        ],
      },
      properties: { kind: 'grid_line', axis: 'lon', level: effectiveLevel },
    });
    lineCount++;
  }

  for (let y = startY; y <= endY + stepLat * 0.01 && lineCount < maxLines; y += stepLat) {
    const clampedY = Math.max(-89.9, Math.min(89.9, y));
    features.push({
      type: 'Feature',
      geometry: {
        type: 'LineString',
        coordinates: [
          [minLon, clampedY],
          [maxLon, clampedY],
        ],
      },
      properties: { kind: 'grid_line', axis: 'lat', level: effectiveLevel },
    });
    lineCount++;
  }

  // Labels capped to keep viewport crisp
  const maxLabels = 64;
  const nxCells = Math.max(1, Math.round((endX - startX) / stepLon));
  const nyCells = Math.max(1, Math.round((endY - startY) / stepLat));
  const stride = Math.max(1, Math.ceil(Math.sqrt((nxCells * nyCells) / maxLabels)));

  let labelCount = 0;
  for (let ix = 0; ix < nxCells && labelCount < maxLabels; ix += stride) {
    const cx = startX + (ix + 0.5) * stepLon;
    if (cx < minLon || cx > maxLon) continue;
    for (let iy = 0; iy < nyCells && labelCount < maxLabels; iy += stride) {
      const cy = startY + (iy + 0.5) * stepLat;
      if (cy < minLat || cy > maxLat) continue;
      features.push({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [cx, cy] },
        properties: {
          kind: 'grid_label',
          locator: encodeMaidenhead(cy, cx, effectiveLevel),
          level: effectiveLevel,
        },
      });
      labelCount++;
    }
  }

  return { type: 'FeatureCollection', features };
}

export function distanceToEdgesAndCorner(
  lat: number,
  lon: number,
  level: MaidenheadLength = 6,
  hysteresisM = 50,
): MaidenheadEdgeProximity {
  const locator = encodeMaidenhead(lat, lon, level);
  const { bounds } = decodeMaidenhead(locator);
  const [westLon, southLat, eastLon, northLat] = bounds;

  const mLat = metersPerDegLat(lat);
  const mLon = metersPerDegLon(lat);
  const normLon = normalizeLon(lon);

  const northM = Math.max(0, (northLat - lat) * mLat);
  const southM = Math.max(0, (lat - southLat) * mLat);
  const eastM = Math.max(0, (eastLon - normLon) * mLon);
  const westM = Math.max(0, (normLon - westLon) * mLon);

  const edges: Array<['N' | 'S' | 'E' | 'W', number]> = [
    ['N', northM],
    ['S', southM],
    ['E', eastM],
    ['W', westM],
  ];
  edges.sort((a, b) => a[1] - b[1]);
  const [nearestEdge, nearestEdgeM] = edges[0];

  const corners: Array<[number, number]> = [
    [westLon, southLat],
    [westLon, northLat],
    [eastLon, southLat],
    [eastLon, northLat],
  ];
  let nearestCorner = corners[0];
  let nearestCornerM = Infinity;
  for (const c of corners) {
    const d = geodesicDistanceM(normLon, lat, c[0], c[1]);
    if (d < nearestCornerM) {
      nearestCornerM = d;
      nearestCorner = c;
    }
  }

  return {
    locator,
    level,
    northM,
    southM,
    eastM,
    westM,
    nearestEdge,
    nearestEdgeM,
    nearestCorner,
    nearestCornerM,
    hysteresisWarn: nearestEdgeM <= hysteresisM,
  };
}
