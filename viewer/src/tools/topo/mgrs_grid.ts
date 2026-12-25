/**
 * Viewport-clipped offline MGRS / UTM grid generator (10 km at z8-z11, 1 km at z12+).
 * Zero external dependencies. Reuses WGS84 constants matching `mgrs_wmm.ts`.
 */
import type { Feature, FeatureCollection, LineString, Point } from 'geojson';
import { toMGRS } from '../mgrs_wmm';

const WGS84_A = 6378137.0;
const WGS84_F = 1 / 298.257223563;
const WGS84_E2 = 2 * WGS84_F - WGS84_F * WGS84_F;
const WGS84_EP2 = WGS84_E2 / (1 - WGS84_E2);
const WGS84_E1 = (1 - Math.sqrt(1 - WGS84_E2)) / (1 + Math.sqrt(1 - WGS84_E2));
const UTM_K0 = 0.9996;

function latLonToUtm(latDeg: number, lonDeg: number, zone: number): { easting: number; northing: number } {
  const latRad = (latDeg * Math.PI) / 180;
  const lonRad = (lonDeg * Math.PI) / 180;
  const lon0Rad = (((zone - 1) * 6 - 180 + 3) * Math.PI) / 180;
  const sinLat = Math.sin(latRad);
  const cosLat = Math.cos(latRad);
  const tanLat = Math.tan(latRad);
  const N = WGS84_A / Math.sqrt(1 - WGS84_E2 * sinLat * sinLat);
  const T = tanLat * tanLat;
  const C = WGS84_EP2 * cosLat * cosLat;
  const A = cosLat * (lonRad - lon0Rad);
  const M =
    WGS84_A *
    ((1 - WGS84_E2 / 4 - (3 * WGS84_E2 * WGS84_E2) / 64 - (5 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 256) * latRad -
      ((3 * WGS84_E2) / 8 + (3 * WGS84_E2 * WGS84_E2) / 32 + (45 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 1024) * Math.sin(2 * latRad) +
      ((15 * WGS84_E2 * WGS84_E2) / 256 + (45 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 1024) * Math.sin(4 * latRad) -
      ((35 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 3072) * Math.sin(6 * latRad));
  const easting =
    UTM_K0 * N * (A + ((1 - T + C) * A ** 3) / 6 + ((5 - 18 * T + T * T + 72 * C - 58 * WGS84_EP2) * A ** 5) / 120) + 500000;
  let northing =
    UTM_K0 * (M + N * tanLat * ((A * A) / 2 + ((5 - T + 9 * C + 4 * C * C) * A ** 4) / 24 + ((61 - 58 * T + T * T + 600 * C - 330 * WGS84_EP2) * A ** 6) / 720));
  if (latDeg < 0) northing += 10000000;
  return { easting, northing };
}

function utmToLatLon(easting: number, northing: number, zone: number, southern: boolean): [number, number] {
  const x = easting - 500000;
  const y = southern ? northing - 10000000 : northing;
  const lon0Deg = (zone - 1) * 6 - 180 + 3;
  const M = y / UTM_K0;
  const mu =
    M /
    (WGS84_A * (1 - WGS84_E2 / 4 - (3 * WGS84_E2 * WGS84_E2) / 64 - (5 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 256));
  const phi1 =
    mu +
    ((3 * WGS84_E1) / 2 - (27 * WGS84_E1 ** 3) / 32) * Math.sin(2 * mu) +
    ((21 * WGS84_E1 ** 2) / 16 - (55 * WGS84_E1 ** 4) / 32) * Math.sin(4 * mu) +
    ((151 * WGS84_E1 ** 3) / 96) * Math.sin(6 * mu) +
    ((1097 * WGS84_E1 ** 4) / 512) * Math.sin(8 * mu);
  const sin1 = Math.sin(phi1);
  const cos1 = Math.cos(phi1);
  const tan1 = Math.tan(phi1);
  const N1 = WGS84_A / Math.sqrt(1 - WGS84_E2 * sin1 * sin1);
  const T1 = tan1 * tan1;
  const C1 = WGS84_EP2 * cos1 * cos1;
  const R1 = (WGS84_A * (1 - WGS84_E2)) / Math.pow(1 - WGS84_E2 * sin1 * sin1, 1.5);
  const D = x / (N1 * UTM_K0);

  const lat =
    phi1 -
    ((N1 * tan1) / R1) *
      ((D * D) / 2 -
        ((5 + 3 * T1 + 10 * C1 - 4 * C1 * C1 - 9 * WGS84_EP2) * D ** 4) / 24 +
        ((61 + 90 * T1 + 298 * C1 + 45 * T1 * T1 - 252 * WGS84_EP2 - 3 * C1 * C1) * D ** 6) / 720);
  const lon =
    (lon0Deg * Math.PI) / 180 +
    (D -
      ((1 + 2 * T1 + C1) * D ** 3) / 6 +
      ((5 - 2 * C1 + 28 * T1 - 3 * C1 * C1 + 8 * WGS84_EP2 + 24 * T1 * T1) * D ** 5) / 120) /
      cos1;

  return [(lon * 180) / Math.PI, (lat * 180) / Math.PI];
}

export interface MgrsGridResult {
  lines: FeatureCollection<LineString>;
  labels: FeatureCollection<Point>;
  spacingMeters: number;
}

export function buildMgrsGridGeoJson(
  bounds: [number, number, number, number],
  zoom: number,
): MgrsGridResult {
  const empty: MgrsGridResult = {
    lines: { type: 'FeatureCollection', features: [] },
    labels: { type: 'FeatureCollection', features: [] },
    spacingMeters: 0,
  };
  if (zoom < 8) return empty;

  const [west, south, east, north] = bounds;
  if (![west, south, east, north].every(Number.isFinite)) return empty;
  if (south < -80 || north > 84) return empty;

  const spacing = zoom >= 12 ? 1000 : zoom >= 10 ? 10000 : 20000;
  const centerLon = (west + east) * 0.5;
  const centerLat = (south + north) * 0.5;
  const zone = Math.max(1, Math.min(60, Math.floor((centerLon + 180) / 6) + 1));
  const southern = centerLat < 0;

  const corners = [
    latLonToUtm(south, west, zone),
    latLonToUtm(south, east, zone),
    latLonToUtm(north, west, zone),
    latLonToUtm(north, east, zone),
  ];
  const minE = Math.min(...corners.map((c) => c.easting));
  const maxE = Math.max(...corners.map((c) => c.easting));
  const minN = Math.min(...corners.map((c) => c.northing));
  const maxN = Math.max(...corners.map((c) => c.northing));

  const eStart = Math.floor(minE / spacing) * spacing;
  const eEnd = Math.ceil(maxE / spacing) * spacing;
  const nStart = Math.floor(minN / spacing) * spacing;
  const nEnd = Math.ceil(maxN / spacing) * spacing;

  const eCount = Math.floor((eEnd - eStart) / spacing);
  const nCount = Math.floor((nEnd - nStart) / spacing);
  // Safety cap so extreme zooms or wide monitors stay silky 60fps
  if (eCount > 60 || nCount > 60) return empty;

  const lines: Feature<LineString>[] = [];
  const labels: Feature<Point>[] = [];

  const nSamples = 8;
  for (let e = eStart; e <= eEnd; e += spacing) {
    const major = e % (spacing * 10) === 0 || (spacing === 1000 && e % 10000 === 0);
    const coords: [number, number][] = [];
    for (let i = 0; i <= nSamples; i++) {
      const n = nStart + ((nEnd - nStart) * i) / nSamples;
      coords.push(utmToLatLon(e, n, zone, southern));
    }
    lines.push({
      type: 'Feature',
      properties: { major, axis: 'e' },
      geometry: { type: 'LineString', coordinates: coords },
    });
    const labelPos = utmToLatLon(e, minN + (maxN - minN) * 0.94, zone, southern);
    const shortVal = String(Math.floor(((e % 100000) + 100000) % 100000 / 1000)).padStart(2, '0');
    labels.push({
      type: 'Feature',
      properties: {
        label: shortVal,
        major,
        full: toMGRS(labelPos[1], labelPos[0], spacing === 1000 ? 3 : 3),
      },
      geometry: { type: 'Point', coordinates: labelPos },
    });
  }

  for (let n = nStart; n <= nEnd; n += spacing) {
    const major = n % (spacing * 10) === 0 || (spacing === 1000 && n % 10000 === 0);
    const coords: [number, number][] = [];
    for (let i = 0; i <= nSamples; i++) {
      const e = eStart + ((eEnd - eStart) * i) / nSamples;
      coords.push(utmToLatLon(e, n, zone, southern));
    }
    lines.push({
      type: 'Feature',
      properties: { major, axis: 'n' },
      geometry: { type: 'LineString', coordinates: coords },
    });
    const labelPos = utmToLatLon(minE + (maxE - minE) * 0.04, n, zone, southern);
    const shortVal = String(Math.floor(((n % 100000) + 100000) % 100000 / 1000)).padStart(2, '0');
    labels.push({
      type: 'Feature',
      properties: { label: shortVal, major },
      geometry: { type: 'Point', coordinates: labelPos },
    });
  }

  return {
    lines: { type: 'FeatureCollection', features: lines },
    labels: { type: 'FeatureCollection', features: labels },
    spacingMeters: spacing,
  };
}
