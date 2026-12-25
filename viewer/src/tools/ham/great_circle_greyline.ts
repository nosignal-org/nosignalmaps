/**
 * Great-Circle Short/Long Path geodesic calculator (True + WMM2025 Magnetic),
 * Solar Terminator / Civil Twilight Greyline builder, and static Auroral Oval contours.
 */

import { computeWmm2025DeclinationDeg } from '../mgrs_wmm';
import { EARTH_RADIUS_M } from './rf_physics';

const DEG2RAD = Math.PI / 180;
const RAD2DEG = 180 / Math.PI;

export interface GreatCirclePathResult {
  from: [number, number];
  to: [number, number];
  distanceKm: number;
  distanceMi: number;
  distanceNm: number;
  shortPathTrueDeg: number;
  shortPathMagDeg: number;
  longPathTrueDeg: number;
  longPathMagDeg: number;
  declinationDeg: number;
  shortPathGeoJson: GeoJSON.Feature<GeoJSON.LineString | GeoJSON.MultiLineString>;
  longPathGeoJson: GeoJSON.Feature<GeoJSON.LineString | GeoJSON.MultiLineString>;
}

function splitAntimeridian(coords: Array<[number, number]>): GeoJSON.LineString | GeoJSON.MultiLineString {
  if (coords.length < 2) {
    return { type: 'LineString', coordinates: coords };
  }
  const segments: Array<Array<[number, number]>> = [[coords[0]]];
  for (let i = 1; i < coords.length; i++) {
    const prev = coords[i - 1];
    const cur = coords[i];
    const dLon = cur[0] - prev[0];
    if (Math.abs(dLon) > 180) {
      const sign = prev[0] >= 0 ? 1 : -1;
      const edgeLonPrev = sign * 180;
      const edgeLonNext = -sign * 180;
      const adjustedCurLon = cur[0] + sign * 360;
      const t = (edgeLonPrev - prev[0]) / (adjustedCurLon - prev[0]);
      const midLat = prev[1] + t * (cur[1] - prev[1]);
      segments[segments.length - 1].push([edgeLonPrev, midLat]);
      segments.push([[edgeLonNext, midLat], cur]);
    } else {
      segments[segments.length - 1].push(cur);
    }
  }
  if (segments.length === 1) {
    return { type: 'LineString', coordinates: segments[0] };
  }
  return { type: 'MultiLineString', coordinates: segments };
}

function toUnitVec(lonDeg: number, latDeg: number): [number, number, number] {
  const lon = lonDeg * DEG2RAD;
  const lat = latDeg * DEG2RAD;
  const cosLat = Math.cos(lat);
  return [cosLat * Math.cos(lon), cosLat * Math.sin(lon), Math.sin(lat)];
}

function fromUnitVec(v: [number, number, number]): [number, number] {
  const len = Math.hypot(v[0], v[1], v[2]) || 1;
  const x = v[0] / len;
  const y = v[1] / len;
  const z = Math.max(-1, Math.min(1, v[2] / len));
  const lat = Math.asin(z) * RAD2DEG;
  const lon = Math.atan2(y, x) * RAD2DEG;
  return [lon, lat];
}

function slerpPoints(
  from: [number, number],
  to: [number, number],
  segments: number,
  longPath: boolean,
): Array<[number, number]> {
  const u = toUnitVec(from[0], from[1]);
  const v = toUnitVec(to[0], to[1]);
  const dot = Math.max(-1, Math.min(1, u[0] * v[0] + u[1] * v[1] + u[2] * v[2]));
  let omega = Math.acos(dot);
  if (omega < 1e-7) return [from, to];

  const coords: Array<[number, number]> = [];
  if (omega > Math.PI - 1e-6) {
    // Antipodal guard: choose deterministic orthogonal unit vector in tangent plane
    const ref: [number, number, number] = Math.abs(u[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
    const cx = u[1] * ref[2] - u[2] * ref[1];
    const cy = u[2] * ref[0] - u[0] * ref[2];
    const cz = u[0] * ref[1] - u[1] * ref[0];
    const cLen = Math.hypot(cx, cy, cz) || 1;
    const ortho: [number, number, number] = [cx / cLen, cy / cLen, cz / cLen];
    const sign = longPath ? -1 : 1;
    for (let i = 0; i <= segments; i++) {
      const angle = sign * (i / segments) * omega;
      const ca = Math.cos(angle);
      const sa = Math.sin(angle);
      coords.push(
        fromUnitVec([
          ca * u[0] + sa * ortho[0],
          ca * u[1] + sa * ortho[1],
          ca * u[2] + sa * ortho[2],
        ]),
      );
    }
    return coords;
  }

  if (!longPath) {
    const sinO = Math.sin(omega);
    for (let i = 0; i <= segments; i++) {
      const t = i / segments;
      const a = Math.sin((1 - t) * omega) / sinO;
      const b = Math.sin(t * omega) / sinO;
      coords.push(fromUnitVec([a * u[0] + b * v[0], a * u[1] + b * v[1], a * u[2] + b * v[2]]));
    }
    return coords;
  }

  // Long path sweeps (2*pi - omega) around the opposite side of the sphere
  const w: [number, number, number] = [
    u[1] * v[2] - u[2] * v[1],
    u[2] * v[0] - u[0] * v[2],
    u[0] * v[1] - u[1] * v[0],
  ];
  const wLen = Math.hypot(w[0], w[1], w[2]) || 1;
  const kx = w[0] / wLen;
  const ky = w[1] / wLen;
  const kz = w[2] / wLen;
  const longOmega = Math.PI * 2 - omega;

  for (let i = 0; i <= segments; i++) {
    const theta = -(i / segments) * longOmega;
    const cosT = Math.cos(theta);
    const sinT = Math.sin(theta);
    const kDotU = kx * u[0] + ky * u[1] + kz * u[2];
    const rx = u[0] * cosT + (ky * u[2] - kz * u[1]) * sinT + kx * kDotU * (1 - cosT);
    const ry = u[1] * cosT + (kz * u[0] - kx * u[2]) * sinT + ky * kDotU * (1 - cosT);
    const rz = u[2] * cosT + (kx * u[1] - ky * u[0]) * sinT + kz * kDotU * (1 - cosT);
    coords.push(fromUnitVec([rx, ry, rz]));
  }
  return coords;
}

export function computeGreatCirclePath(
  from: [number, number],
  to: [number, number],
  declDeg?: number,
  segments = 64,
): GreatCirclePathResult {
  const lat1 = from[1] * DEG2RAD;
  const lon1 = from[0] * DEG2RAD;
  const lat2 = to[1] * DEG2RAD;
  const lon2 = to[0] * DEG2RAD;
  const dLon = lon2 - lon1;

  const cosC = Math.max(
    -1,
    Math.min(1, Math.sin(lat1) * Math.sin(lat2) + Math.cos(lat1) * Math.cos(lat2) * Math.cos(dLon)),
  );
  const centralAngle = Math.acos(cosC);
  const distanceKm = (centralAngle * EARTH_RADIUS_M) / 1000;
  const distanceMi = distanceKm * 0.621371;
  const distanceNm = distanceKm * 0.539957;

  const y = Math.sin(dLon) * Math.cos(lat2);
  const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dLon);
  const shortPathTrueDeg = (Math.atan2(y, x) * RAD2DEG + 360) % 360;
  const longPathTrueDeg = (shortPathTrueDeg + 180) % 360;

  const decl = declDeg ?? computeWmm2025DeclinationDeg(from[1], from[0]);
  const shortPathMagDeg = (shortPathTrueDeg - decl + 360) % 360;
  const longPathMagDeg = (longPathTrueDeg - decl + 360) % 360;

  const spGeom = splitAntimeridian(slerpPoints(from, to, Math.max(16, segments), false));
  const lpGeom = splitAntimeridian(slerpPoints(from, to, Math.max(16, segments), true));

  return {
    from,
    to,
    distanceKm: Number(distanceKm.toFixed(2)),
    distanceMi: Number(distanceMi.toFixed(2)),
    distanceNm: Number(distanceNm.toFixed(2)),
    shortPathTrueDeg: Number(shortPathTrueDeg.toFixed(2)),
    shortPathMagDeg: Number(shortPathMagDeg.toFixed(2)),
    longPathTrueDeg: Number(longPathTrueDeg.toFixed(2)),
    longPathMagDeg: Number(longPathMagDeg.toFixed(2)),
    declinationDeg: Number(decl.toFixed(2)),
    shortPathGeoJson: {
      type: 'Feature',
      geometry: spGeom,
      properties: { kind: 'short_path', bearingTrue: shortPathTrueDeg, bearingMag: shortPathMagDeg },
    },
    longPathGeoJson: {
      type: 'Feature',
      geometry: lpGeom,
      properties: { kind: 'long_path', bearingTrue: longPathTrueDeg, bearingMag: longPathMagDeg },
    },
  };
}

export function computeSubsolarPoint(utcDate: Date | string): { latDeg: number; lonDeg: number } {
  const d = typeof utcDate === 'string' ? new Date(utcDate) : utcDate;
  const jd = d.getTime() / 86_400_000 + 2440587.5;
  const t = (jd - 2451545.0) / 36525.0;

  const l0 = ((280.46646 + t * (36000.76983 + 0.0003032 * t)) % 360 + 360) % 360;
  const m = (357.52911 + t * (35999.05029 - 0.0001537 * t)) * DEG2RAD;
  const e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t);
  const c =
    Math.sin(m) * (1.914602 - t * (0.004817 + 0.000014 * t)) +
    Math.sin(2 * m) * (0.019993 - 0.000101 * t) +
    Math.sin(3 * m) * 0.000289;
  const sunLong = l0 + c;
  const omega = (125.04 - 1934.136 * t) * DEG2RAD;
  const appLong = (sunLong - 0.00569 - 0.00478 * Math.sin(omega)) * DEG2RAD;
  const obliq = (23 + (26 + (21.448 - t * 46.815) / 60) / 60 + 0.00256 * Math.cos(omega)) * DEG2RAD;

  const declRad = Math.asin(Math.sin(obliq) * Math.sin(appLong));
  const y = Math.tan(obliq / 2) ** 2;
  const l0Rad = l0 * DEG2RAD;
  const eqOfTimeMin =
    4 *
    RAD2DEG *
    (y * Math.sin(2 * l0Rad) -
      2 * e * Math.sin(m) +
      4 * e * y * Math.sin(m) * Math.cos(2 * l0Rad) -
      0.5 * y * y * Math.sin(4 * l0Rad) -
      1.25 * e * e * Math.sin(2 * m));

  const utcMin =
    d.getUTCHours() * 60 + d.getUTCMinutes() + d.getUTCSeconds() / 60 + d.getUTCMilliseconds() / 60000;
  let lonDeg = (720 - utcMin - eqOfTimeMin) / 4;
  while (lonDeg > 180) lonDeg -= 360;
  while (lonDeg < -180) lonDeg += 360;

  return { latDeg: declRad * RAD2DEG, lonDeg };
}

function buildTerminatorRing(subLatDeg: number, subLonDeg: number, zenithOffsetDeg = 0): Array<[number, number]> {
  const decl = subLatDeg * DEG2RAD;
  const safeDecl = Math.abs(decl) < 1e-4 ? (decl >= 0 ? 1e-4 : -1e-4) : decl;
  const sinOffset = Math.sin(zenithOffsetDeg * DEG2RAD);
  const cosDecl = Math.cos(safeDecl);
  const sinDecl = Math.sin(safeDecl);

  const pts: Array<[number, number]> = [];
  for (let lon = -180; lon <= 180; lon += 3) {
    const ha = (lon - subLonDeg) * DEG2RAD;
    const cosHa = Math.cos(ha);
    // sin(lat)*sin(decl) + cos(lat)*cos(decl)*cos(ha) = -sinOffset
    let latDeg: number;
    if (Math.abs(sinOffset) < 1e-6) {
      latDeg = Math.atan(-cosHa / Math.tan(safeDecl)) * RAD2DEG;
    } else {
      const a = sinDecl;
      const b = cosDecl * cosHa;
      const r = Math.hypot(a, b);
      const val = Math.max(-1, Math.min(1, -sinOffset / Math.max(1e-9, r)));
      const phi0 = Math.atan2(b, a);
      const cand1 = (Math.asin(val) - phi0) * RAD2DEG;
      const cand2 = (Math.PI - Math.asin(val) - phi0) * RAD2DEG;
      const inRange = (x: number) => ((x + 270) % 360) - 90;
      const c1 = inRange(cand1);
      const c2 = inRange(cand2);
      latDeg = Math.abs(c1) <= 90 ? c1 : Math.max(-89.9, Math.min(89.9, c2));
    }
    pts.push([lon, Math.max(-89.9, Math.min(89.9, latDeg))]);
  }
  return pts;
}

export function buildSolarTerminatorGeoJson(utcDate: Date | string = new Date()): GeoJSON.FeatureCollection {
  const sub = computeSubsolarPoint(utcDate);
  const nightPoleLat = sub.latDeg >= 0 ? -89.9 : 89.9;
  const term0 = buildTerminatorRing(sub.latDeg, sub.lonDeg, 0);
  const nightPoly: Array<[number, number]> = [
    ...term0,
    [180.001, term0[term0.length - 1][1]],
    [180.001, nightPoleLat],
    [-180.001, nightPoleLat],
    [-180.001, term0[0][1]],
    term0[0],
  ];

  const termTwilight = buildTerminatorRing(sub.latDeg, sub.lonDeg, 6);
  const twilightRibbon: Array<[number, number]> = [...term0, ...termTwilight.slice().reverse(), term0[0]];

  return {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        geometry: { type: 'Polygon', coordinates: [nightPoly] },
        properties: { kind: 'night_hemisphere', subsolarLat: sub.latDeg, subsolarLon: sub.lonDeg },
      },
      {
        type: 'Feature',
        geometry: { type: 'Polygon', coordinates: [twilightRibbon] },
        properties: { kind: 'civil_twilight_greyline', elevationDeg: -6 },
      },
      {
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [sub.lonDeg, sub.latDeg] },
        properties: { kind: 'subsolar_point' },
      },
    ],
  };
}

// Centered magnetic dipole north pole (~80.8° N, -72.8° W) -> static <100 KB Auroral Oval rings
function buildMagneticLatRing(magLatDeg: number, northPole = true): Array<[number, number]> {
  const poleLat = (northPole ? 80.8 : -80.8) * DEG2RAD;
  const poleLon = (northPole ? -72.8 : 107.2) * DEG2RAD;
  const angDist = ((90 - Math.abs(magLatDeg)) * Math.PI) / 180;
  const ring: Array<[number, number]> = [];
  for (let brgDeg = 0; brgDeg <= 360; brgDeg += 6) {
    const brg = brgDeg * DEG2RAD;
    const lat2 = Math.asin(
      Math.sin(poleLat) * Math.cos(angDist) + Math.cos(poleLat) * Math.sin(angDist) * Math.cos(brg),
    );
    const lon2 =
      poleLon +
      Math.atan2(
        Math.sin(brg) * Math.sin(angDist) * Math.cos(poleLat),
        Math.cos(angDist) - Math.sin(poleLat) * Math.sin(lat2),
      );
    let lonDeg = lon2 * RAD2DEG;
    while (lonDeg > 180) lonDeg -= 360;
    while (lonDeg < -180) lonDeg += 360;
    ring.push([Number(lonDeg.toFixed(3)), Number((lat2 * RAD2DEG).toFixed(3))]);
  }
  return ring;
}

export const AURORAL_OVAL_GEOJSON: GeoJSON.FeatureCollection = {
  type: 'FeatureCollection',
  features: [
    {
      type: 'Feature',
      geometry: { type: 'LineString', coordinates: buildMagneticLatRing(67, true) },
      properties: { kind: 'auroral_oval', hemisphere: 'north', mlatDeg: 67, label: 'Aurora Oval 67° MLAT (N)' },
    },
    {
      type: 'Feature',
      geometry: { type: 'LineString', coordinates: buildMagneticLatRing(60, true) },
      properties: { kind: 'auroral_boundary', hemisphere: 'north', mlatDeg: 60, label: 'Kp5 Auroral Ring 60° MLAT (N)' },
    },
    {
      type: 'Feature',
      geometry: { type: 'LineString', coordinates: buildMagneticLatRing(-67, false) },
      properties: { kind: 'auroral_oval', hemisphere: 'south', mlatDeg: -67, label: 'Aurora Oval 67° MLAT (S)' },
    },
  ],
};
