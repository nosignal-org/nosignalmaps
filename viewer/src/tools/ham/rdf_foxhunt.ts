/**
 * Terrain-Masked ARDF / Foxhunting RDF Triangulation engine,
 * 1-sigma covariance error ellipse generator, and KML/GPX exporter.
 */

import { computeWmm2025DeclinationDeg } from '../mgrs_wmm';
import { trueBearingDeg } from './rf_physics';

export interface FoxhuntBearing {
  id: string;
  lon: number;
  lat: number;
  bearingDeg: number;
  isMagnetic: boolean;
  beamwidthDeg: number;
  weight: number;
  heightM?: number;
}

export interface FoxhuntResult {
  bounds: [number, number, number, number];
  gridSize: number;
  likelihoodGrid: Float32Array;
  rgba: Uint8ClampedArray;
  centroid: [number, number];
  peakLikelihood: number;
  sigmaSemiMajorM: number;
  sigmaSemiMinorM: number;
  ellipseGeoJson: GeoJSON.Feature<GeoJSON.Polygon>;
  normalizedBearings: Array<FoxhuntBearing & { trueBearingDeg: number }>;
}

function angularDiffDeg(a: number, b: number): number {
  let d = ((a - b + 180) % 360 + 360) % 360 - 180;
  if (d < -180) d += 360;
  return Math.abs(d);
}

export function computeFoxhuntHeatmap(
  bearings: readonly FoxhuntBearing[],
  bounds: [number, number, number, number],
  gridSize = 128,
  viewshedMasks?: ReadonlyMap<string, Uint8Array | Uint8ClampedArray>,
  allowDiffractionResidual = false,
  declOverrideDeg?: number,
): FoxhuntResult {
  const size = Math.max(32, Math.min(256, Math.round(gridSize)));
  const [minLon, minLat, maxLon, maxLat] = bounds;
  const likelihoodGrid = new Float32Array(size * size);
  const rgba = new Uint8ClampedArray(size * size * 4);

  const normalizedBearings = bearings.map((b) => {
    const decl = declOverrideDeg ?? computeWmm2025DeclinationDeg(b.lat, b.lon);
    const trueBrg = b.isMagnetic ? (b.bearingDeg + decl + 360) % 360 : ((b.bearingDeg % 360) + 360) % 360;
    return { ...b, trueBearingDeg: trueBrg };
  });

  if (normalizedBearings.length === 0) {
    const c: [number, number] = [(minLon + maxLon) * 0.5, (minLat + maxLat) * 0.5];
    return {
      bounds,
      gridSize: size,
      likelihoodGrid,
      rgba,
      centroid: c,
      peakLikelihood: 0,
      sigmaSemiMajorM: 0,
      sigmaSemiMinorM: 0,
      ellipseGeoJson: { type: 'Feature', geometry: { type: 'Polygon', coordinates: [[c, c, c, c]] }, properties: {} },
      normalizedBearings: [],
    };
  }

  let peakVal = 0;
  let peakLon = (minLon + maxLon) * 0.5;
  let peakLat = (minLat + maxLat) * 0.5;

  for (let py = 0; py < size; py++) {
    const lat = maxLat - (py / (size - 1)) * (maxLat - minLat);
    for (let px = 0; px < size; px++) {
      const lon = minLon + (px / (size - 1)) * (maxLon - minLon);
      const cellIdx = py * size + px;

      let score = 0;
      let weightTotal = 0;
      for (const b of normalizedBearings) {
        const sigma = Math.max(1.5, b.beamwidthDeg * 0.5);
        const brgToCell = trueBearingDeg([b.lon, b.lat], [lon, lat]);
        const dTheta = angularDiffDeg(brgToCell, b.trueBearingDeg);
        let lik = Math.exp(-0.5 * (dTheta / sigma) ** 2) * Math.max(0.1, b.weight);

        const mask = viewshedMasks?.get(b.id);
        if (mask) {
          const isRgba = mask.length === size * size * 4;
          const visible = isRgba
            ? mask[cellIdx * 4 + 3] > 0 && mask[cellIdx * 4 + 1] > mask[cellIdx * 4]
            : mask[cellIdx] > 0;
          if (!visible) {
            lik *= allowDiffractionResidual ? 0.15 : 0.0;
          }
        }
        score += lik;
        weightTotal += Math.max(0.1, b.weight);
      }

      const normScore = weightTotal > 0 ? score / weightTotal : 0;
      likelihoodGrid[cellIdx] = normScore;
      if (normScore > peakVal) {
        peakVal = normScore;
        peakLon = lon;
        peakLat = lat;
      }
    }
  }

  // Weighted centroid around high-likelihood core (>= 70% of peak) & 1-sigma covariance ellipse
  let sumW = 0;
  let sumLon = 0;
  let sumLat = 0;
  const threshold = peakVal * 0.5;
  for (let py = 0; py < size; py++) {
    const lat = maxLat - (py / (size - 1)) * (maxLat - minLat);
    for (let px = 0; px < size; px++) {
      const lon = minLon + (px / (size - 1)) * (maxLon - minLon);
      const val = likelihoodGrid[py * size + px];
      const off = (py * size + px) * 4;
      const rel = peakVal > 0 ? val / peakVal : 0;
      if (rel > 0.12) {
        rgba[off] = Math.round(255 * Math.min(1, rel * 1.4));
        rgba[off + 1] = Math.round(180 * Math.max(0, rel - 0.35));
        rgba[off + 2] = 28;
        rgba[off + 3] = Math.round(215 * Math.pow(rel, 0.85));
      }
      if (val >= threshold && val > 0) {
        sumW += val;
        sumLon += val * lon;
        sumLat += val * lat;
      }
    }
  }

  const centroid: [number, number] =
    sumW > 0 ? [sumLon / sumW, sumLat / sumW] : [peakLon, peakLat];

  const mLat = 111_132.92;
  const mLon = Math.max(1000, 111_412.84 * Math.cos((centroid[1] * Math.PI) / 180));
  let cxx = 0;
  let cyy = 0;
  let cxy = 0;
  if (sumW > 0) {
    for (let py = 0; py < size; py++) {
      const lat = maxLat - (py / (size - 1)) * (maxLat - minLat);
      const dy = (lat - centroid[1]) * mLat;
      for (let px = 0; px < size; px++) {
        const val = likelihoodGrid[py * size + px];
        if (val < threshold) continue;
        const lon = minLon + (px / (size - 1)) * (maxLon - minLon);
        const dx = (lon - centroid[0]) * mLon;
        cxx += val * dx * dx;
        cyy += val * dy * dy;
        cxy += val * dx * dy;
      }
    }
    cxx /= sumW;
    cyy /= sumW;
    cxy /= sumW;
  }

  const tr = cxx + cyy;
  const det = Math.sqrt(Math.max(0, (cxx - cyy) ** 2 + 4 * cxy * cxy));
  const lambda1 = Math.max(25, (tr + det) * 0.5);
  const lambda2 = Math.max(25, (tr - det) * 0.5);
  const semiMajorM = Math.sqrt(lambda1);
  const semiMinorM = Math.sqrt(lambda2);
  const angleRad = 0.5 * Math.atan2(2 * cxy, cxx - cyy);

  const ring: Array<[number, number]> = [];
  for (let i = 0; i <= 36; i++) {
    const t = (i / 36) * Math.PI * 2;
    const lx = semiMajorM * Math.cos(t);
    const ly = semiMinorM * Math.sin(t);
    const rx = lx * Math.cos(angleRad) - ly * Math.sin(angleRad);
    const ry = lx * Math.sin(angleRad) + ly * Math.cos(angleRad);
    ring.push([centroid[0] + rx / mLon, centroid[1] + ry / mLat]);
  }

  return {
    bounds,
    gridSize: size,
    likelihoodGrid,
    rgba,
    centroid,
    peakLikelihood: peakVal,
    sigmaSemiMajorM: Number(semiMajorM.toFixed(1)),
    sigmaSemiMinorM: Number(semiMinorM.toFixed(1)),
    ellipseGeoJson: {
      type: 'Feature',
      geometry: { type: 'Polygon', coordinates: [ring] },
      properties: { kind: 'foxhunt_1sigma_ellipse', semiMajorM, semiMinorM },
    },
    normalizedBearings,
  };
}

export function exportFoxhuntKml(res: FoxhuntResult): string {
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const marks = res.normalizedBearings
    .map(
      (b) =>
        `<Placemark><name>${esc(b.id)} (${b.trueBearingDeg.toFixed(1)}°T)</name><Point><coordinates>${b.lon},${b.lat},0</coordinates></Point></Placemark>`,
    )
    .join('\n');
  const ringCoords = res.ellipseGeoJson.geometry.coordinates[0]
    .map(([lon, lat]) => `${lon.toFixed(6)},${lat.toFixed(6)},0`)
    .join(' ');
  return `<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>NoSignalMaps ARDF Foxhunt Solution</name>
    <Placemark>
      <name>Estimated Transmitter Centroid</name>
      <Point><coordinates>${res.centroid[0].toFixed(6)},${res.centroid[1].toFixed(6)},0</coordinates></Point>
    </Placemark>
    <Placemark>
      <name>1-Sigma Uncertainty Ellipse</name>
      <Polygon><outerBoundaryIs><LinearRing><coordinates>${ringCoords}</coordinates></LinearRing></outerBoundaryIs></Polygon>
    </Placemark>
    ${marks}
  </Document>
</kml>`;
}

export function exportFoxhuntGpx(res: FoxhuntResult): string {
  const wpts = res.normalizedBearings
    .map(
      (b) =>
        `<wpt lat="${b.lat.toFixed(6)}" lon="${b.lon.toFixed(6)}"><name>${b.id}</name><desc>Bearing ${b.trueBearingDeg.toFixed(1)} deg True</desc></wpt>`,
    )
    .join('\n');
  return `<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="NoSignalMaps HAM-UI" xmlns="http://www.topografix.com/GPX/1/1">
  <wpt lat="${res.centroid[1].toFixed(6)}" lon="${res.centroid[0].toFixed(6)}"><name>FOX-CENTROID</name><desc>ARDF Hotspot Peak</desc></wpt>
  ${wpts}
</gpx>`;
}
