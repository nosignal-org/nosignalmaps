export interface SolarPositionResult {
  azimuthDeg: number;
  elevationDeg: number;
  sunriseMinutes: number | null;
  solarNoonMinutes: number;
  sunsetMinutes: number | null;
  isCivilTwilight: boolean;
  isNight: boolean;
  statusLabel: string;
}

const DEG2RAD = Math.PI / 180;
const RAD2DEG = 180 / Math.PI;

function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v;
}

function normalizeDeg(deg: number): number {
  const m = deg % 360;
  return m < 0 ? m + 360 : m;
}

function normalizeMinutes(min: number): number {
  const m = min % 1440;
  return m < 0 ? m + 1440 : m;
}

function parseDateParts(date: Date | string): { year: number; month: number; day: number; dObj: Date } {
  if (typeof date === 'string') {
    const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(date.trim());
    if (m) {
      const year = Number(m[1]);
      const month = Number(m[2]);
      const day = Number(m[3]);
      return { year, month, day, dObj: new Date(year, month - 1, day, 12, 0, 0) };
    }
    const parsed = new Date(date);
    if (!Number.isNaN(parsed.getTime())) {
      return {
        year: parsed.getFullYear(),
        month: parsed.getMonth() + 1,
        day: parsed.getDate(),
        dObj: parsed,
      };
    }
  }
  const dObj = date instanceof Date && !Number.isNaN(date.getTime()) ? date : new Date();
  return {
    year: dObj.getFullYear(),
    month: dObj.getMonth() + 1,
    day: dObj.getDate(),
    dObj,
  };
}

function julianDayUtc(year: number, month: number, day: number, utcHours: number): number {
  let y = year;
  let m = month;
  if (m <= 2) {
    y -= 1;
    m += 12;
  }
  const a = Math.floor(y / 100);
  const b = 2 - a + Math.floor(a / 4);
  return Math.floor(365.25 * (y + 4716)) + Math.floor(30.6001 * (m + 1)) + day + utcHours / 24 + b - 1524.5;
}

function atmosphericRefractionDeg(elevDeg: number): number {
  if (elevDeg > 85) return 0;
  const tanE = Math.tan(elevDeg * DEG2RAD);
  if (elevDeg > 5) {
    return (58.1 / tanE - 0.07 / (tanE * tanE * tanE) + 0.000086 / Math.pow(tanE, 5)) / 3600;
  }
  if (elevDeg > -0.575) {
    return (1735 + elevDeg * (-518.2 + elevDeg * (103.4 + elevDeg * (-12.79 + elevDeg * 0.711)))) / 3600;
  }
  return -20.772 / tanE / 3600;
}

export function formatMinutesHHMM(minutes: number | null): string {
  if (minutes === null || !Number.isFinite(minutes)) return '--:--';
  const m = Math.round(normalizeMinutes(minutes)) % 1440;
  const hh = Math.floor(m / 60);
  const mm = m % 60;
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}

/**
 * Pure-TS offline NOAA solar position calculator.
 * When `localMinutes` is supplied without `tzOffsetMinutes`, uses longitudinal
 * solar zone (`Math.round(lon / 15) * 60`) so local solar noon stays ~12:00 regardless of host TZ.
 */
export function computeSolarPosition(
  lat: number,
  lon: number,
  date: Date | string,
  localMinutes?: number,
  tzOffsetMinutes?: number,
): SolarPositionResult {
  const { year, month, day, dObj } = parseDateParts(date);
  const safeLat = clamp(Number.isFinite(lat) ? lat : 0, -89.9, 89.9);
  const safeLon = Number.isFinite(lon) ? lon : 0;

  const effectiveTz =
    tzOffsetMinutes !== undefined && Number.isFinite(tzOffsetMinutes)
      ? tzOffsetMinutes
      : localMinutes === undefined
        ? -dObj.getTimezoneOffset()
        : Math.round(safeLon / 15) * 60;

  const mins =
    localMinutes !== undefined && Number.isFinite(localMinutes)
      ? localMinutes
      : dObj.getHours() * 60 + dObj.getMinutes() + dObj.getSeconds() / 60;

  const utcHours = (mins - effectiveTz) / 60;
  const jd = julianDayUtc(year, month, day, utcHours);
  const t = (jd - 2451545.0) / 36525.0;

  const geomMeanLongSunDeg = normalizeDeg(280.46646 + t * (36000.76983 + 0.0003032 * t));
  const geomMeanAnomSunDeg = 357.52911 + t * (35999.05029 - 0.0001537 * t);
  const eccentEarthOrbit = 0.016708634 - t * (0.000042037 + 0.0000001267 * t);

  const mRad = geomMeanAnomSunDeg * DEG2RAD;
  const sinM = Math.sin(mRad);
  const sunEqOfCtr =
    sinM * (1.914602 - t * (0.004817 + 0.000014 * t)) +
    Math.sin(2 * mRad) * (0.019993 - 0.000101 * t) +
    Math.sin(3 * mRad) * 0.000289;

  const sunTrueLongDeg = geomMeanLongSunDeg + sunEqOfCtr;
  const omega = 125.04 - 1934.136 * t;
  const sunAppLongDeg = sunTrueLongDeg - 0.00569 - 0.00478 * Math.sin(omega * DEG2RAD);

  const meanObliqEclipticDeg =
    23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60;
  const obliqCorrDeg = meanObliqEclipticDeg + 0.00256 * Math.cos(omega * DEG2RAD);

  const obliqRad = obliqCorrDeg * DEG2RAD;
  const appLongRad = sunAppLongDeg * DEG2RAD;
  const declRad = Math.asin(Math.sin(obliqRad) * Math.sin(appLongRad));

  const y = Math.tan(obliqRad / 2) ** 2;
  const l0Rad = geomMeanLongSunDeg * DEG2RAD;
  const eqOfTimeMin =
    4 *
    RAD2DEG *
    (y * Math.sin(2 * l0Rad) -
      2 * eccentEarthOrbit * sinM +
      4 * eccentEarthOrbit * y * sinM * Math.cos(2 * l0Rad) -
      0.5 * y * y * Math.sin(4 * l0Rad) -
      1.25 * eccentEarthOrbit * eccentEarthOrbit * Math.sin(2 * mRad));

  const solarNoonMinutes = normalizeMinutes(720 - 4 * safeLon - eqOfTimeMin + effectiveTz);

  const latRad = safeLat * DEG2RAD;
  const cosHa =
    Math.cos(90.833 * DEG2RAD) / (Math.cos(latRad) * Math.cos(declRad)) -
    Math.tan(latRad) * Math.tan(declRad);

  let sunriseMinutes: number | null = null;
  let sunsetMinutes: number | null = null;
  if (cosHa >= -1 && cosHa <= 1) {
    const haSunriseDeg = Math.acos(cosHa) * RAD2DEG;
    sunriseMinutes = normalizeMinutes(solarNoonMinutes - haSunriseDeg * 4);
    sunsetMinutes = normalizeMinutes(solarNoonMinutes + haSunriseDeg * 4);
  }

  const trueSolarTimeMin = normalizeMinutes(mins + eqOfTimeMin + 4 * safeLon - effectiveTz);
  const hourAngleDeg = trueSolarTimeMin / 4 < 0 ? trueSolarTimeMin / 4 + 180 : trueSolarTimeMin / 4 - 180;
  const haRad = hourAngleDeg * DEG2RAD;

  const cosZenith = clamp(
    Math.sin(latRad) * Math.sin(declRad) + Math.cos(latRad) * Math.cos(declRad) * Math.cos(haRad),
    -1,
    1,
  );
  const zenithDeg = Math.acos(cosZenith) * RAD2DEG;
  const rawElevDeg = 90 - zenithDeg;
  const elevationDeg = Number((rawElevDeg + atmosphericRefractionDeg(rawElevDeg)).toFixed(2));

  const sinZenith = Math.sin(zenithDeg * DEG2RAD);
  let azimuthDeg = 180;
  if (Math.abs(sinZenith) > 1e-6 && Math.abs(Math.cos(latRad)) > 1e-6) {
    const cosAz = clamp(
      (Math.sin(latRad) * cosZenith - Math.sin(declRad)) / (Math.cos(latRad) * sinZenith),
      -1,
      1,
    );
    const azBase = Math.acos(cosAz) * RAD2DEG;
    azimuthDeg = hourAngleDeg > 0 ? normalizeDeg(azBase + 180) : normalizeDeg(540 - azBase);
  } else {
    azimuthDeg = safeLat >= 0 ? 180 : 0;
  }
  azimuthDeg = Number(azimuthDeg.toFixed(2));

  const isCivilTwilight = elevationDeg >= -6 && elevationDeg < 0;
  const isNight = elevationDeg < -6;

  let statusLabel = 'Daylight';
  if (cosHa > 1 && isNight) {
    statusLabel = 'Polar Night';
  } else if (cosHa < -1 && elevationDeg >= 0) {
    statusLabel = 'Polar Day';
  } else if (isNight) {
    statusLabel = 'Night';
  } else if (isCivilTwilight) {
    statusLabel = 'Civil Twilight';
  } else if (elevationDeg < 6) {
    statusLabel = 'Golden Hour';
  }

  return {
    azimuthDeg,
    elevationDeg,
    sunriseMinutes: sunriseMinutes !== null ? Number(sunriseMinutes.toFixed(1)) : null,
    solarNoonMinutes: Number(solarNoonMinutes.toFixed(1)),
    sunsetMinutes: sunsetMinutes !== null ? Number(sunsetMinutes.toFixed(1)) : null,
    isCivilTwilight,
    isNight,
    statusLabel,
  };
}
