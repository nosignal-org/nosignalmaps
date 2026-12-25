/**
 * 360° Polar Horizon Mask, N6BV HFTA `.PRO` / Gpredict `.hrz` / SatPC32 exporters,
 * Offline Terrain-Clipped SGP4 Satellite Pass Predictor, and NCDXF 10-second UTC Beacon Clock.
 */

import { DEFAULT_K_FACTOR, EARTH_RADIUS_M, SPEED_OF_LIGHT_MPS } from './rf_physics';

export interface HorizonSample {
  azDeg: number;
  elevDeg: number;
  distM: number;
  peakElevM: number;
}

export interface HorizonMaskInput {
  grid: Float32Array;
  width: number;
  height: number;
  bounds: [number, number, number, number];
  obsLon: number;
  obsLat: number;
  obsHeightM: number;
  maxRadiusM?: number;
  azCount?: 360 | 720;
  kFactor?: number;
}

function sampleElev(
  grid: Float32Array,
  width: number,
  height: number,
  bounds: [number, number, number, number],
  lon: number,
  lat: number,
): number {
  const [minLon, minLat, maxLon, maxLat] = bounds;
  if (lon < minLon || lon > maxLon || lat < minLat || lat > maxLat) return -10000;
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

export function computeHorizonMask(input: HorizonMaskInput): {
  obsElevM: number;
  samples: HorizonSample[];
} {
  const azCount = input.azCount === 720 ? 720 : 360;
  const maxRadiusM = Math.max(500, input.maxRadiusM ?? 15000);
  const kFactor = input.kFactor ?? DEFAULT_K_FACTOR;
  const rEff = kFactor * EARTH_RADIUS_M;
  const radialSteps = 180;

  const latRad = (input.obsLat * Math.PI) / 180;
  const mLat = 111_132.92;
  const mLon = Math.max(1000, 111_412.84 * Math.cos(latRad));

  const obsGround = sampleElev(
    input.grid,
    input.width,
    input.height,
    input.bounds,
    input.obsLon,
    input.obsLat,
  );
  const obsElevM = obsGround > -9000 ? obsGround : 0;
  const obsAbsM = obsElevM + Math.max(0.5, input.obsHeightM);

  const samples: HorizonSample[] = [];
  for (let a = 0; a < azCount; a++) {
    const azDeg = (a * 360) / azCount;
    const theta = (azDeg * Math.PI) / 180;
    const sinA = Math.sin(theta);
    const cosA = Math.cos(theta);

    let maxElevDeg = 0;
    let bestDistM = maxRadiusM;
    let bestPeakM = obsElevM;

    for (let s = 1; s <= radialSteps; s++) {
      const d = (s / radialSteps) * maxRadiusM;
      const lon = input.obsLon + (sinA * d) / mLon;
      const lat = input.obsLat + (cosA * d) / mLat;
      const terr = sampleElev(input.grid, input.width, input.height, input.bounds, lon, lat);
      if (terr <= -9000) continue;
      const drop = (d * d) / (2 * rEff);
      const angDeg = (Math.atan2(terr - drop - obsAbsM, d) * 180) / Math.PI;
      if (angDeg > maxElevDeg) {
        maxElevDeg = angDeg;
        bestDistM = d;
        bestPeakM = terr;
      }
    }

    samples.push({
      azDeg: Number(azDeg.toFixed(2)),
      elevDeg: Number(maxElevDeg.toFixed(2)),
      distM: Math.round(bestDistM),
      peakElevM: Number(bestPeakM.toFixed(1)),
    });
  }

  return { obsElevM, samples };
}

export function interpolateHorizonElevDeg(
  samples: readonly HorizonSample[],
  azDeg: number,
): number {
  if (samples.length === 0) return 0;
  const normAz = ((azDeg % 360) + 360) % 360;
  const sorted = samples.slice().sort((a, b) => a.azDeg - b.azDeg);
  if (normAz <= sorted[0].azDeg) {
    const prev = sorted[sorted.length - 1];
    const span = sorted[0].azDeg + 360 - prev.azDeg;
    const t = span > 0 ? (normAz + 360 - prev.azDeg) / span : 0;
    return prev.elevDeg + t * (sorted[0].elevDeg - prev.elevDeg);
  }
  for (let i = 0; i < sorted.length - 1; i++) {
    const a = sorted[i];
    const b = sorted[i + 1];
    if (normAz >= a.azDeg && normAz <= b.azDeg) {
      const span = b.azDeg - a.azDeg;
      const t = span > 0 ? (normAz - a.azDeg) / span : 0;
      return a.elevDeg + t * (b.elevDeg - a.elevDeg);
    }
  }
  const last = sorted[sorted.length - 1];
  const first = sorted[0];
  const span = first.azDeg + 360 - last.azDeg;
  const t = span > 0 ? (normAz - last.azDeg) / span : 0;
  return last.elevDeg + t * (first.elevDeg - last.elevDeg);
}

/**
 * Export N6BV HFTA / OpenHFTA `.PRO` radial terrain profiles.
 * Default emits 72 radials at 5° increments (`AZIMUTH <deg>`) or a single selected azimuth.
 */
export function exportHftaPro(
  samples: readonly HorizonSample[],
  obsElevM: number,
  obsHeightM: number,
  units: 'feet' | 'meters' = 'feet',
  singleAzDeg?: number,
): string {
  const factor = units === 'feet' ? 3.280839895 : 1.0;
  const unitTag = units === 'feet' ? 'FEET' : 'METERS';
  const originElev = (obsElevM + obsHeightM) * factor;
  const azimuths =
    singleAzDeg !== undefined
      ? [((Math.round(singleAzDeg) % 360) + 360) % 360]
      : Array.from({ length: 72 }, (_, idx) => idx * 5);

  const lines: string[] = [`; NoSignalMaps HFTA Terrain Profile (${unitTag})`];
  for (const az of azimuths) {
    const nearest = samples.reduce(
      (best, cur) => {
        const dCur = Math.min(Math.abs(cur.azDeg - az), 360 - Math.abs(cur.azDeg - az));
        const dBest = Math.min(Math.abs(best.azDeg - az), 360 - Math.abs(best.azDeg - az));
        return dCur < dBest ? cur : best;
      },
      samples[0] ?? { azDeg: az, elevDeg: 0, distM: 5000, peakElevM: obsElevM },
    );
    const maxDist = Math.max(500, nearest.distM);
    const limAngleRad = (nearest.elevDeg * Math.PI) / 180;
    const ridgeElev = obsElevM + obsHeightM + Math.tan(limAngleRad) * maxDist;

    lines.push(`AZIMUTH ${az}`);
    lines.push(`0 ${originElev.toFixed(1)}`);
    const steps = 6;
    for (let s = 1; s <= steps; s++) {
      const dM = Math.round((s / steps) * maxDist);
      const frac = s / steps;
      const elevM = obsElevM + frac * (ridgeElev - obsElevM);
      lines.push(`${Math.round(dM * factor)} ${(elevM * factor).toFixed(1)}`);
    }
  }
  return lines.join('\n') + '\n';
}

export function exportGpredictHrz(samples: readonly HorizonSample[], stepDeg = 1): string {
  const step = Math.max(1, Math.min(15, Math.round(stepDeg)));
  const lines: string[] = [];
  for (let az = 0; az < 360; az += step) {
    const el = Math.max(0, interpolateHorizonElevDeg(samples, az));
    lines.push(`${az} ${el.toFixed(1)}`);
  }
  return lines.join('\n') + '\n';
}

export function exportSatPc32SkyRoof(samples: readonly HorizonSample[], stepDeg = 5): string {
  const step = Math.max(1, Math.min(15, Math.round(stepDeg)));
  const lines: string[] = ['# Azimuth_deg,Min_Elevation_deg'];
  for (let az = 0; az < 360; az += step) {
    const el = Math.max(0, interpolateHorizonElevDeg(samples, az));
    lines.push(`${az},${el.toFixed(2)}`);
  }
  return lines.join('\n') + '\n';
}

// =============================================================================
// Offline SGP4 Satellite Pass Predictor (Terrain-Clipped)
// =============================================================================

const XKE = 0.07436691613317341; // (GM_earth)^(1/2) in earth-radii^(3/2)/min
const RE_KM = 6378.135;
const J2 = 1.082616e-3;
const J3 = -2.53881e-6;
const J4 = -1.65597e-6;
const CK2 = 0.5 * J2;
const CK4 = -0.375 * J4;
const A3OVK2 = -J3 / CK2;
const DEG2RAD = Math.PI / 180;
const RAD2DEG = 180 / Math.PI;
const TWOPI = Math.PI * 2;
const MIN_PER_DAY = 1440.0;

export interface ParsedTle {
  noradId: number;
  epochJd: number;
  bstar: number;
  inclo: number;
  nodeo: number;
  ecco: number;
  argpo: number;
  mo: number;
  no: number; // Brouwer mean motion (rad/min)
}

function parseTleExponential(field: string): number {
  const clean = field.trim();
  if (!clean) return 0;
  const m = /^([+-]?)(\d+)([+-]\d)$/.exec(clean);
  if (!m) return Number(clean) || 0;
  const sign = m[1] === '-' ? -1 : 1;
  const mant = Number(`0.${m[2]}`);
  const exp = Number(m[3]);
  return sign * mant * Math.pow(10, exp);
}

export function dateToJulianDate(d: Date): number {
  return d.getTime() / 86_400_000 + 2440587.5;
}

export function julianDateToDate(jd: number): Date {
  return new Date(Math.round((jd - 2440587.5) * 86_400_000));
}

function tleEpochToJd(yy: number, doy: number): number {
  const year = yy < 57 ? 2000 + yy : 1900 + yy;
  const jan1 = Date.UTC(year, 0, 1, 0, 0, 0, 0);
  const ms = jan1 + (doy - 1) * 86_400_000;
  return ms / 86_400_000 + 2440587.5;
}

export function parseTle(line1: string, line2: string): ParsedTle {
  const noradId = parseInt(line1.slice(2, 7).trim(), 10) || 0;
  const yy = parseInt(line1.slice(18, 20), 10);
  const doy = parseFloat(line1.slice(20, 32));
  const epochJd = tleEpochToJd(yy, doy);
  const bstar = parseTleExponential(line1.slice(53, 61));

  const inclo = parseFloat(line2.slice(8, 16)) * DEG2RAD;
  const nodeo = parseFloat(line2.slice(17, 25)) * DEG2RAD;
  const ecco = parseFloat(`0.${line2.slice(26, 33).trim()}`);
  const argpo = parseFloat(line2.slice(34, 42)) * DEG2RAD;
  const mo = parseFloat(line2.slice(43, 51)) * DEG2RAD;
  const revPerDay = parseFloat(line2.slice(52, 63));
  const noKozai = (revPerDay * TWOPI) / MIN_PER_DAY;

  // Recover Brouwer mean motion from Kozai mean motion
  const a1 = Math.pow(XKE / noKozai, 2 / 3);
  const cosio = Math.cos(inclo);
  const theta2 = cosio * cosio;
  const x3thm1 = 3 * theta2 - 1;
  const beta02 = 1 - ecco * ecco;
  const beta0 = Math.sqrt(Math.max(1e-8, beta02));
  const del1 = (1.5 * CK2 * x3thm1) / (a1 * a1 * beta0 * beta02);
  const a0 = a1 * (1 - del1 * (1 / 3 + del1 * (1 + (134 / 81) * del1)));
  const del0 = (1.5 * CK2 * x3thm1) / (a0 * a0 * beta0 * beta02);
  const no = noKozai / (1 + del0);

  return { noradId, epochJd, bstar, inclo, nodeo, ecco, argpo, mo, no };
}

export function propagateSgp4Teme(
  sat: ParsedTle,
  tsinceMin: number,
): { rKm: [number, number, number]; vKmS: [number, number, number] } {
  const { inclo, nodeo, ecco, argpo, mo, no, bstar } = sat;
  const aodp = Math.pow(XKE / no, 2 / 3);
  const cosio = Math.cos(inclo);
  const sinio = Math.sin(inclo);
  const theta2 = cosio * cosio;
  const x3thm1 = 3 * theta2 - 1;
  const x1mth2 = 1 - theta2;
  const x7thm1 = 7 * theta2 - 1;
  const eosq = ecco * ecco;
  const betao2 = 1 - eosq;
  const betao = Math.sqrt(Math.max(1e-8, betao2));
  const pinvsq = 1 / (aodp * aodp * betao2 * betao2);

  // Secular rates
  const temp1 = 3 * CK2 * pinvsq * no;
  const temp2 = temp1 * CK2 * pinvsq;
  const temp3 = 1.25 * CK4 * pinvsq * pinvsq * no;
  const xmdot = no + 0.5 * temp1 * betao * x3thm1 + 0.0625 * temp2 * betao * (13 - 78 * theta2 + 137 * theta2 * theta2);
  const omgdot = -0.5 * temp1 * (1 - 5 * theta2) + 0.0625 * temp2 * (7 - 114 * theta2 + 395 * theta2 * theta2) + temp3 * (3 - 36 * theta2 + 49 * theta2 * theta2);
  const xnodot = -temp1 * cosio + (0.5 * temp2 * (4 - 19 * theta2) + 2 * temp3 * (3 - 7 * theta2)) * cosio;

  // Atmospheric drag secular correction
  const perigeeKm = (aodp * (1 - ecco) - 1) * RE_KM;
  const s = perigeeKm < 156 ? Math.max(20, perigeeKm - 78) / RE_KM + 1 : 78 / RE_KM + 1;
  const qoms2t = Math.pow((120 - 78) / RE_KM, 4);
  const coef = qoms2t * Math.pow(1 / Math.max(1e-4, aodp - s), 4);
  const eta = aodp * ecco / Math.max(1e-4, aodp - s);
  const etasq = eta * eta;
  const eeta = ecco * eta;
  const psisq = Math.abs(1 - etasq);
  const c1 = bstar * coef * Math.pow(psisq, -3.5) * no * (aodp * (1 + 1.5 * etasq + eeta * (4 + etasq)) + (0.75 * CK2 / psisq) * x3thm1 * (8 + 3 * etasq * (8 + etasq)));
  const xnodcf = 3.5 * betao2 * (-temp1 * cosio) * c1;
  const t2cof = 1.5 * c1;

  const xmdf = mo + xmdot * tsinceMin;
  const omgadf = argpo + omgdot * tsinceMin;
  const xnoddf = nodeo + xnodot * tsinceMin;
  const tsq = tsinceMin * tsinceMin;
  const xnode = xnoddf + xnodcf * tsq;
  const tempa = 1 - c1 * tsinceMin;
  const tempe = bstar * c1 * tsq * 0.5;
  const templ = t2cof * tsq;

  const a = aodp * tempa * tempa;
  const e = Math.max(1e-6, Math.min(0.999, ecco - tempe));
  const xl = xmdf + omgadf + xnode + no * templ;
  const axn = e * Math.cos(omgadf);
  const xlcof = Math.abs(cosio + 1) > 1.5e-12 ? (0.125 * A3OVK2 * sinio * (3 + 5 * cosio)) / (1 + cosio) : 0;
  const aynl = 0.25 * A3OVK2 * sinio;
  const ayn = e * Math.sin(omgadf) + aynl;
  const xlt = xl + xlcof * axn;
  const capu = ((xlt - xnode) % TWOPI + TWOPI) % TWOPI;

  // Kepler's equation solve
  let epw = capu;
  for (let k = 0; k < 10; k++) {
    const sinepw = Math.sin(epw);
    const cosepw = Math.cos(epw);
    const f = capu - epw + axn * sinepw - ayn * cosepw;
    const fp = 1 - axn * cosepw - ayn * sinepw;
    const delta = f / Math.max(1e-6, fp);
    epw += delta;
    if (Math.abs(delta) < 1e-10) break;
  }

  const sinepw = Math.sin(epw);
  const cosepw = Math.cos(epw);
  const ecose = axn * cosepw + ayn * sinepw;
  const esine = axn * sinepw - ayn * cosepw;
  const elsq = axn * axn + ayn * ayn;
  const pl = a * (1 - elsq);
  const r = a * (1 - ecose);
  const rdot = (XKE * Math.sqrt(a) * esine) / r;
  const rfdot = (XKE * Math.sqrt(pl)) / r;
  const betal = Math.sqrt(Math.max(1e-8, 1 - elsq));
  const temp = esine / (1 + betal);
  const cosu = (a / r) * (cosepw - axn + ayn * temp);
  const sinu = (a / r) * (sinepw - ayn - axn * temp);
  const u = Math.atan2(sinu, cosu);
  const sin2u = 2 * sinu * cosu;
  const cos2u = 2 * cosu * cosu - 1;

  // Short-periodics
  const rk = r * (1 - 1.5 * CK2 * (1 / (pl * pl)) * betal * x3thm1) + 0.5 * (CK2 / pl) * x1mth2 * cos2u;
  const uk = u - 0.25 * (CK2 / (pl * pl)) * x7thm1 * sin2u;
  const xnodek = xnode + 1.5 * (CK2 / (pl * pl)) * cosio * sin2u;
  const xinck = inclo + 1.5 * (CK2 / (pl * pl)) * cosio * sinio * cos2u;
  const rdotk = rdot - ((no * CK2) / pl) * x1mth2 * sin2u;
  const rfdotk = rfdot + ((no * CK2) / pl) * (x1mth2 * cos2u + 1.5 * x3thm1);

  const sinuk = Math.sin(uk);
  const cosuk = Math.cos(uk);
  const sinik = Math.sin(xinck);
  const cosik = Math.cos(xinck);
  const sinnok = Math.sin(xnodek);
  const cosnok = Math.cos(xnodek);

  const mx = -sinnok * cosik;
  const my = cosnok * cosik;
  const ux = mx * sinuk + cosnok * cosuk;
  const uy = my * sinuk + sinnok * cosuk;
  const uz = sinik * sinuk;

  const vx = mx * cosuk - cosnok * sinuk;
  const vy = my * cosuk - sinnok * sinuk;
  const vz = sinik * cosuk;

  const scaleR = RE_KM;
  const scaleV = (RE_KM * MIN_PER_DAY) / 86400; // actually XKE is per min -> km/s = RE_KM / 60
  const vFactor = RE_KM / 60.0;
  void scaleV;

  return {
    rKm: [rk * ux * scaleR, rk * uy * scaleR, rk * uz * scaleR],
    vKmS: [
      (rdotk * ux + rfdotk * vx) * vFactor,
      (rdotk * uy + rfdotk * vy) * vFactor,
      (rdotk * uz + rfdotk * vz) * vFactor,
    ],
  };
}

function gmstRad(jd: number): number {
  const tu = (jd - 2451545.0) / 36525.0;
  const gmstSec =
    67310.54841 +
    (876600 * 3600 + 8640184.812866) * tu +
    0.093104 * tu * tu -
    6.2e-6 * tu * tu * tu;
  const rad = ((gmstSec % 86400) / 86400) * TWOPI;
  return (rad + TWOPI) % TWOPI;
}

export function computeTopocentricLook(
  sat: ParsedTle,
  utcDate: Date,
  observer: { lat: number; lon: number; elevM: number },
  freqMhz = 436.795,
): { azDeg: number; elevDeg: number; rangeKm: number; rangeRateKmS: number; dopplerKhz: number } {
  const jd = dateToJulianDate(utcDate);
  const tsinceMin = (jd - sat.epochJd) * MIN_PER_DAY;
  const { rKm, vKmS } = propagateSgp4Teme(sat, tsinceMin);

  const theta = gmstRad(jd);
  const cosT = Math.cos(theta);
  const sinT = Math.sin(theta);

  // TEME -> ECEF
  const omegaEarth = 7.2921151467e-5; // rad/s
  const rx = rKm[0] * cosT + rKm[1] * sinT;
  const ry = -rKm[0] * sinT + rKm[1] * cosT;
  const rz = rKm[2];

  const vx = vKmS[0] * cosT + vKmS[1] * sinT + omegaEarth * ry;
  const vy = -vKmS[0] * sinT + vKmS[1] * cosT - omegaEarth * rx;
  const vz = vKmS[2];

  // Observer WGS84 ECEF
  const a = 6378.137;
  const f = 1 / 298.257223563;
  const e2 = 2 * f - f * f;
  const latR = observer.lat * DEG2RAD;
  const lonR = observer.lon * DEG2RAD;
  const sinLat = Math.sin(latR);
  const cosLat = Math.cos(latR);
  const sinLon = Math.sin(lonR);
  const cosLon = Math.cos(lonR);
  const n = a / Math.sqrt(1 - e2 * sinLat * sinLat);
  const altKm = observer.elevM / 1000;
  const ox = (n + altKm) * cosLat * cosLon;
  const oy = (n + altKm) * cosLat * sinLon;
  const oz = (n * (1 - e2) + altKm) * sinLat;

  const dx = rx - ox;
  const dy = ry - oy;
  const dz = rz - oz;

  // ECEF -> SEZ
  const s = sinLat * cosLon * dx + sinLat * sinLon * dy - cosLat * dz;
  const e = -sinLon * dx + cosLon * dy;
  const z = cosLat * cosLon * dx + cosLat * sinLon * dy + sinLat * dz;

  const vs = sinLat * cosLon * vx + sinLat * sinLon * vy - cosLat * vz;
  const ve = -sinLon * vx + cosLon * vy;
  const vzTop = cosLat * cosLon * vx + cosLat * sinLon * vy + sinLat * vz;

  const rangeKm = Math.sqrt(s * s + e * e + z * z);
  const rangeRateKmS = (s * vs + e * ve + z * vzTop) / Math.max(1e-6, rangeKm);
  const elevDeg = Math.asin(Math.max(-1, Math.min(1, z / Math.max(1e-6, rangeKm)))) * RAD2DEG;
  const azDeg = (Math.atan2(e, -s) * RAD2DEG + 360) % 360;
  const dopplerKhz = (-freqMhz * 1000 * rangeRateKmS * 1000) / SPEED_OF_LIGHT_MPS;

  return { azDeg, elevDeg, rangeKm, rangeRateKmS, dopplerKhz };
}

export interface SatellitePassPoint {
  utcIso: string;
  azDeg: number;
  elevDeg: number;
  terrainMaskDeg: number;
  visible: boolean;
  dopplerKhz: number;
}

export interface SatellitePassResult {
  noradId: number;
  aosUtc: string;
  maxUtc: string;
  losUtc: string;
  aosAzDeg: number;
  maxElevDeg: number;
  maxAzDeg: number;
  losAzDeg: number;
  durationSec: number;
  dopplerAosKhz: number;
  dopplerLosKhz: number;
  points: SatellitePassPoint[];
}

export function predictTerrainClippedPasses(
  tle1: string,
  tle2: string,
  observer: { lat: number; lon: number; elevM: number },
  horizonSamples: readonly HorizonSample[],
  startUtc: Date | string,
  hours = 24,
  stepSec = 15,
  transponderFreqMhz = 436.795,
): SatellitePassResult[] {
  const sat = parseTle(tle1, tle2);
  const t0 = typeof startUtc === 'string' ? new Date(startUtc) : startUtc;
  const startMs = t0.getTime();
  const totalSec = Math.max(60, Math.round(hours * 3600));
  const dt = Math.max(2, Math.round(stepSec));

  const passes: SatellitePassResult[] = [];
  let inPass = false;
  let pts: SatellitePassPoint[] = [];
  let ptsMs: number[] = [];
  let maxEl = -90;
  let maxIdx = 0;

  const evalStep = (ms: number) => {
    const curDate = new Date(ms);
    const look = computeTopocentricLook(sat, curDate, observer, transponderFreqMhz);
    const maskDeg = Math.max(0, interpolateHorizonElevDeg(horizonSamples, look.azDeg));
    return { ms, curDate, look, maskDeg, marginDeg: look.elevDeg - maskDeg };
  };

  const refinePeak = (loMs: number, hiMs: number) => {
    if (hiMs <= loMs + 1) return evalStep(loMs);
    const phi = (Math.sqrt(5) - 1) / 2;
    let a = loMs;
    let b = hiMs;
    let c = b - phi * (b - a);
    let d = a + phi * (b - a);
    let fc = evalStep(c);
    let fd = evalStep(d);
    for (let i = 0; i < 24; i++) {
      if (fc.look.elevDeg > fd.look.elevDeg) {
        b = d;
        d = c;
        fd = fc;
        c = b - phi * (b - a);
        fc = evalStep(c);
      } else {
        a = c;
        c = d;
        fc = fd;
        d = a + phi * (b - a);
        fd = evalStep(d);
      }
    }
    const mid = evalStep((a + b) * 0.5);
    const edgeA = evalStep(loMs);
    const edgeB = evalStep(hiMs);
    return [mid, fc, fd, edgeA, edgeB].reduce((best, cur) =>
      cur.look.elevDeg > best.look.elevDeg ? cur : best,
    );
  };

  const flushPass = () => {
    if (!inPass || pts.length === 0) return;
    const first = pts[0];
    const last = pts[pts.length - 1];
    const aosMs = ptsMs[0];
    const losMs = ptsMs[ptsMs.length - 1];
    const guessMs = ptsMs[maxIdx];
    const lo = Math.max(aosMs, guessMs - dt * 1000);
    const hi = Math.min(losMs, guessMs + dt * 1000);
    const peakEv = refinePeak(lo, hi);
    const dur = Math.round((losMs - aosMs) / 1000);
    if (peakEv.look.elevDeg > peakEv.maskDeg) {
      passes.push({
        noradId: sat.noradId,
        aosUtc: first.utcIso,
        maxUtc: peakEv.curDate.toISOString(),
        losUtc: last.utcIso,
        aosAzDeg: Number(first.azDeg.toFixed(1)),
        maxElevDeg: Number(peakEv.look.elevDeg.toFixed(1)),
        maxAzDeg: Number(peakEv.look.azDeg.toFixed(1)),
        losAzDeg: Number(last.azDeg.toFixed(1)),
        durationSec: dur,
        dopplerAosKhz: Number(first.dopplerKhz.toFixed(2)),
        dopplerLosKhz: Number(last.dopplerKhz.toFixed(2)),
        points: pts,
      });
    }
    inPass = false;
    pts = [];
    ptsMs = [];
    maxEl = -90;
    maxIdx = 0;
  };

  const bisectCrossing = (loMs: number, hiMs: number, targetRising: boolean) => {
    let a = loMs;
    let b = hiMs;
    for (let iter = 0; iter < 10; iter++) {
      const mid = (a + b) * 0.5;
      const ev = evalStep(mid);
      const isAbove = ev.marginDeg >= 0;
      if (targetRising ? isAbove : !isAbove) {
        b = mid;
      } else {
        a = mid;
      }
    }
    return evalStep(targetRising ? b : a);
  };

  const pushEvalPoint = (ev: ReturnType<typeof evalStep>) => {
    const idx = pts.length;
    pts.push({
      utcIso: ev.curDate.toISOString(),
      azDeg: Number(ev.look.azDeg.toFixed(2)),
      elevDeg: Number(ev.look.elevDeg.toFixed(2)),
      terrainMaskDeg: Number(ev.maskDeg.toFixed(2)),
      visible: true,
      dopplerKhz: Number(ev.look.dopplerKhz.toFixed(3)),
    });
    ptsMs.push(ev.ms);
    if (ev.look.elevDeg > maxEl) {
      maxEl = ev.look.elevDeg;
      maxIdx = idx;
    }
  };

  let prevEv: ReturnType<typeof evalStep> | null = null;
  for (let s = 0; s <= totalSec; s += dt) {
    const ev = evalStep(startMs + s * 1000);
    const visible = ev.marginDeg >= 0;

    if (visible && !inPass) {
      inPass = true;
      if (prevEv && prevEv.marginDeg < 0) {
        pushEvalPoint(bisectCrossing(prevEv.ms, ev.ms, true));
      }
      pushEvalPoint(ev);
    } else if (visible && inPass) {
      pushEvalPoint(ev);
    } else if (!visible && inPass) {
      if (prevEv && prevEv.marginDeg >= 0) {
        pushEvalPoint(bisectCrossing(prevEv.ms, ev.ms, false));
      }
      flushPass();
    }
    prevEv = ev;
  }
  flushPass();
  return passes;
}

// =============================================================================
// NCDXF / IARU 10-Second UTC Beacon Clock (18 Beacons x 5 Bands)
// =============================================================================

export interface NcdxfBeaconInfo {
  slot: number;
  callsign: string;
  location: string;
  lat: number;
  lon: number;
}

export const NCDXF_BEACONS: readonly NcdxfBeaconInfo[] = [
  { slot: 0, callsign: '4U1UN', location: 'New York, NY', lat: 40.75, lon: -73.97 },
  { slot: 1, callsign: 'VE8AT', location: 'Inuvik, NT', lat: 68.36, lon: -133.72 },
  { slot: 2, callsign: 'W6WX', location: 'Mt. Umunhum, CA', lat: 37.16, lon: -121.9 },
  { slot: 3, callsign: 'KH6RS', location: 'Maui, HI', lat: 20.72, lon: -156.25 },
  { slot: 4, callsign: 'ZL6B', location: 'Masterton, NZ', lat: -41.06, lon: 175.6 },
  { slot: 5, callsign: 'VK6RBP', location: 'Perth, AU', lat: -31.95, lon: 115.86 },
  { slot: 6, callsign: 'JA2IGY', location: 'Mt. Asama, JP', lat: 34.46, lon: 136.79 },
  { slot: 7, callsign: 'RR9O', location: 'Novosibirsk, RU', lat: 55.03, lon: 82.92 },
  { slot: 8, callsign: 'VR2B', location: 'Hong Kong', lat: 22.28, lon: 114.16 },
  { slot: 9, callsign: '4S7B', location: 'Colombo, LK', lat: 6.93, lon: 79.85 },
  { slot: 10, callsign: 'ZS6DN', location: 'Johannesburg, ZA', lat: -26.2, lon: 28.04 },
  { slot: 11, callsign: '5Z4B', location: 'Kikuyu, KE', lat: -1.25, lon: 36.67 },
  { slot: 12, callsign: '4X6TU', location: 'Tel Aviv, IL', lat: 32.08, lon: 34.78 },
  { slot: 13, callsign: 'OH2B', location: 'Espoo, FI', lat: 60.21, lon: 24.66 },
  { slot: 14, callsign: 'CS3B', location: 'Madeira, PT', lat: 32.65, lon: -16.91 },
  { slot: 15, callsign: 'LU4AA', location: 'Buenos Aires, AR', lat: -34.61, lon: -58.38 },
  { slot: 16, callsign: 'OA4B', location: 'Lima, PE', lat: -12.05, lon: -77.04 },
  { slot: 17, callsign: 'YV5B', location: 'Caracas, VE', lat: 10.48, lon: -66.9 },
];

export const NCDXF_BANDS_MHZ = [14.1, 18.11, 21.15, 24.93, 28.2] as const;

export interface NcdxfActiveState {
  utcIso: string;
  cycleSecond: number;
  slotIndex: number;
  secondsRemainingInSlot: number;
  bands: Array<{ freqMhz: number; beacon: NcdxfBeaconInfo }>;
}

export function getActiveNcdxfBeacon(utcInput: Date | number | string = new Date()): NcdxfActiveState {
  const d =
    utcInput instanceof Date
      ? utcInput
      : typeof utcInput === 'number'
        ? new Date(utcInput)
        : new Date(utcInput);
  const totalSec = Math.floor(d.getTime() / 1000);
  const cycleSecond = ((totalSec % 180) + 180) % 180;
  const slotIndex = Math.floor(cycleSecond / 10);
  const secondsRemainingInSlot = 10 - (cycleSecond % 10);

  const bands = NCDXF_BANDS_MHZ.map((freqMhz, bandOffset) => {
    const idx = (slotIndex - bandOffset + 18) % 18;
    return {
      freqMhz,
      beacon: NCDXF_BEACONS[idx],
    };
  });

  return {
    utcIso: d.toISOString(),
    cycleSecond,
    slotIndex,
    secondsRemainingInSlot,
    bands,
  };
}
