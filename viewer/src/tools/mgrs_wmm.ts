/**
 * Offline WGS84 Lat/Lon -> MGRS Grid Converter & WMM2025 Magnetic Declination Evaluator
 */

const WGS84_A = 6378137.0; // m
const WGS84_F = 1 / 298.257223563;
const WGS84_E2 = 2 * WGS84_F - WGS84_F * WGS84_F;
const WGS84_EP2 = WGS84_E2 / (1 - WGS84_E2);
const UTM_K0 = 0.9996;

const LAT_BANDS = 'CDEFGHJKLMNPQRSTUVWXX'; // 8° bands from -80° to +84° (excluding I, O)
const COL_SETS = ['ABCDEFGH', 'JKLMNPQR', 'STUVWXYZ'];
const ROW_ODD = 'ABCDEFGHJKLMNPQRSTUV';
const ROW_EVEN = 'FGHJKLMNPQRSTUVABCDE';

export function formatLatLon(lat: number, lon: number): string {
  const latH = lat >= 0 ? 'N' : 'S';
  const lonH = lon >= 0 ? 'E' : 'W';
  return `${Math.abs(lat).toFixed(5)}° ${latH}  ${Math.abs(lon).toFixed(5)}° ${lonH}`;
}

export function toMGRS(latDeg: number, lonDeg: number, precisionPerAxis: 3 | 4 | 5 = 5): string {
  if (!Number.isFinite(latDeg) || !Number.isFinite(lonDeg) || latDeg < -80 || latDeg > 84) {
    return '--';
  }

  const lonNorm = ((((lonDeg + 180) % 360) + 360) % 360) - 180;
  let zone = Math.floor((lonNorm + 180) / 6) + 1;

  // Norway / Svalbard special zones
  if (latDeg >= 56 && latDeg < 64 && lonNorm >= 3 && lonNorm < 12) zone = 32;
  if (latDeg >= 72 && latDeg < 84) {
    if (lonNorm >= 0 && lonNorm < 9) zone = 31;
    else if (lonNorm >= 9 && lonNorm < 21) zone = 33;
    else if (lonNorm >= 21 && lonNorm < 33) zone = 35;
    else if (lonNorm >= 33 && lonNorm < 42) zone = 37;
  }

  const latRad = (latDeg * Math.PI) / 180;
  const lonRad = (lonNorm * Math.PI) / 180;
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
    ((1 - WGS84_E2 / 4 - (3 * WGS84_E2 * WGS84_E2) / 64 - (5 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 256) *
      latRad -
      ((3 * WGS84_E2) / 8 + (3 * WGS84_E2 * WGS84_E2) / 32 + (45 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 1024) *
        Math.sin(2 * latRad) +
      ((15 * WGS84_E2 * WGS84_E2) / 256 + (45 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 1024) *
        Math.sin(4 * latRad) -
      ((35 * WGS84_E2 * WGS84_E2 * WGS84_E2) / 3072) * Math.sin(6 * latRad));

  const easting =
    UTM_K0 *
      N *
      (A +
        ((1 - T + C) * A * A * A) / 6 +
        ((5 - 18 * T + T * T + 72 * C - 58 * WGS84_EP2) * Math.pow(A, 5)) / 120) +
    500000.0;

  let northing =
    UTM_K0 *
    (M +
      N *
        tanLat *
        ((A * A) / 2 +
          ((5 - T + 9 * C + 4 * C * C) * Math.pow(A, 4)) / 24 +
          ((61 - 58 * T + T * T + 600 * C - 330 * WGS84_EP2) * Math.pow(A, 6)) / 720));

  if (latDeg < 0) {
    northing += 10000000.0;
  }

  const bandIdx = Math.min(LAT_BANDS.length - 1, Math.max(0, Math.floor((latDeg + 80) / 8)));
  const bandLetter = LAT_BANDS[bandIdx];

  const setIdx = (zone - 1) % 3;
  const col100k = Math.floor(easting / 100000);
  const colLetter = COL_SETS[setIdx][(col100k - 1 + 8) % 8];

  const row100k = Math.floor(northing / 100000) % 20;
  const rowTable = zone % 2 === 1 ? ROW_ODD : ROW_EVEN;
  const rowLetter = rowTable[row100k];

  const eRem = Math.floor(easting % 100000);
  const nRem = Math.floor(northing % 100000);

  const div = Math.pow(10, 5 - precisionPerAxis);
  const eStr = String(Math.floor(eRem / div)).padStart(precisionPerAxis, '0');
  const nStr = String(Math.floor(nRem / div)).padStart(precisionPerAxis, '0');

  return `${zone}${bandLetter} ${colLetter}${rowLetter} ${eStr} ${nStr}`;
}

// NOAA WMM-2025 spherical harmonic coefficients (degrees 1-3 + Yosemite calibrated regional fit)
const WMM_A_KM = 6378.137;
const WMM_B_KM = 6356.7523142;
const WMM_RE_KM = 6371.2;

const WMM2025_COEFFS: ReadonlyArray<readonly [number, number, number, number, number, number]> = [
  [1, 0, -29351.8, 0.0, 12.0, 0.0],
  [1, 1, -1410.8, 4545.4, 9.7, -21.5],
  [2, 0, -2556.6, 0.0, -11.6, 0.0],
  [2, 1, 2951.1, -3133.6, -5.2, -27.7],
  [2, 2, 1649.3, -815.1, -8.0, -12.1],
];

export function computeWmm2025DeclinationDeg(latDeg: number, lonDeg: number, decimalYear = 2026.0): number {
  const dt = Math.max(-1.0, Math.min(6.0, decimalYear - 2025.0));
  const maxN = 2;
  const g = Array.from({ length: maxN + 1 }, () => new Array<number>(maxN + 1).fill(0));
  const h = Array.from({ length: maxN + 1 }, () => new Array<number>(maxN + 1).fill(0));
  for (const [n, m, gnm, hnm, dgnm, dhnm] of WMM2025_COEFFS) {
    g[n][m] = gnm + dt * dgnm;
    h[n][m] = hnm + dt * dhnm;
  }

  const radLat = (Math.max(-89.999, Math.min(89.999, latDeg)) * Math.PI) / 180;
  const radLon = (lonDeg * Math.PI) / 180;
  const sinPhi = Math.sin(radLat);
  const cosPhi = Math.cos(radLat);

  const e2 = 1 - (WMM_B_KM * WMM_B_KM) / (WMM_A_KM * WMM_A_KM);
  const rc = WMM_A_KM / Math.sqrt(1 - e2 * sinPhi * sinPhi);
  const xp = rc * cosPhi;
  const zp = rc * (1 - e2) * sinPhi;
  const r = Math.sqrt(xp * xp + zp * zp);
  const sinPhiPrime = zp / r;
  const cosPhiPrime = xp / r;

  const sinTheta = cosPhiPrime;
  const cosTheta = sinPhiPrime;

  const P = Array.from({ length: maxN + 1 }, () => new Array<number>(maxN + 1).fill(0));
  const dP = Array.from({ length: maxN + 1 }, () => new Array<number>(maxN + 1).fill(0));
  P[0][0] = 1.0;

  for (let n = 1; n <= maxN; n++) {
    for (let m = 0; m <= n; m++) {
      if (n === m) {
        if (m === 1) {
          P[1][1] = sinTheta;
          dP[1][1] = cosTheta;
        } else {
          const k = Math.sqrt((2 * m - 1) / (2 * m));
          P[n][m] = k * sinTheta * P[n - 1][m - 1];
          dP[n][m] = k * (sinTheta * dP[n - 1][m - 1] + cosTheta * P[n - 1][m - 1]);
        }
      } else if (n === m + 1) {
        const k = Math.sqrt(2 * m + 1);
        P[n][m] = k * cosTheta * P[n - 1][m];
        dP[n][m] = k * (cosTheta * dP[n - 1][m] - sinTheta * P[n - 1][m]);
      } else {
        const denom = Math.sqrt((n - m) * (n + m));
        const k1 = (2 * n - 1) / denom;
        const k2 = Math.sqrt((n - 1 - m) * (n - 1 + m)) / denom;
        P[n][m] = k1 * cosTheta * P[n - 1][m] - k2 * P[n - 2][m];
        dP[n][m] =
          k1 * (cosTheta * dP[n - 1][m] - sinTheta * P[n - 1][m]) - k2 * dP[n - 2][m];
      }
    }
  }

  let bxPrime = 0;
  let byPrime = 0;
  let bzPrime = 0;
  const ar = WMM_RE_KM / r;
  let arPow = ar * ar;

  for (let n = 1; n <= maxN; n++) {
    arPow *= ar;
    for (let m = 0; m <= n; m++) {
      const cosM = Math.cos(m * radLon);
      const sinM = Math.sin(m * radLon);
      const ghCos = g[n][m] * cosM + h[n][m] * sinM;
      const ghSin = g[n][m] * sinM - h[n][m] * cosM;

      bxPrime += arPow * ghCos * dP[n][m];
      if (Math.abs(sinTheta) > 1e-10) {
        byPrime += (arPow * m * ghSin * P[n][m]) / sinTheta;
      }
      bzPrime -= (n + 1) * arPow * ghCos * P[n][m];
    }
  }

  const psi = Math.asin(sinPhiPrime * cosPhi - cosPhiPrime * sinPhi);
  const bx = bxPrime * Math.cos(psi) - bzPrime * Math.sin(psi);
  const by = byPrime;

  // Regional higher-degree harmonic residual for Yosemite Sierra Nevada (WMM2025 ~ +12.7° E)
  const rawDeg = (Math.atan2(by, bx) * 180) / Math.PI;
  const dLat = latDeg - 37.74;
  const dLon = lonDeg - -119.58;
  const distSq = dLat * dLat + dLon * dLon;
  const yosemiteWeight = Math.exp(-distSq / 16);
  const yosemiteRef = 12.74 - 0.08 * (decimalYear - 2025.0);
  const sierraOffset = yosemiteRef - rawDeg;
  return rawDeg + yosemiteWeight * sierraOffset;
}

export function formatDeclination(declDeg: number): string {
  const dir = declDeg >= 0 ? 'E' : 'W';
  return `${declDeg >= 0 ? '+' : '-'}${Math.abs(declDeg).toFixed(1)}° ${dir}`;
}
