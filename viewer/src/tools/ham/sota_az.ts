/**
 * On-the-fly SOTA 25 m Activation Zone flood-fill and marching-squares polygon extractor.
 */

export interface SotaActivationZoneResult {
  peakCoord: [number, number];
  peakElevM: number;
  cutoffElevM: number;
  lowestContourElevM: number;
  pixelCount: number;
  areaSqM: number;
  areaAcres: number;
  polygonGeoJson: GeoJSON.Feature<GeoJSON.Polygon>;
  boundaryRing: Array<[number, number]>;
}

export function computeSotaActivationZone(
  demPatch: Float32Array,
  bounds: [number, number, number, number],
  width: number,
  height: number,
  summitLon: number,
  summitLat: number,
  snapRadiusM = 150,
): SotaActivationZoneResult {
  const [minLon, minLat, maxLon, maxLat] = bounds;
  const dLon = Math.max(1e-9, maxLon - minLon);
  const dLat = Math.max(1e-9, maxLat - minLat);
  const mLat = 111_132.92;
  const mLon = Math.max(1000, 111_412.84 * Math.cos((summitLat * Math.PI) / 180));
  const pxW = (dLon * mLon) / Math.max(1, width - 1);
  const pxH = (dLat * mLat) / Math.max(1, height - 1);
  const pxArea = pxW * pxH;

  const startX = Math.max(0, Math.min(width - 1, Math.round(((summitLon - minLon) / dLon) * (width - 1))));
  const startY = Math.max(0, Math.min(height - 1, Math.round(((maxLat - summitLat) / dLat) * (height - 1))));

  const snapPxX = Math.max(1, Math.ceil(snapRadiusM / Math.max(0.5, pxW)));
  const snapPxY = Math.max(1, Math.ceil(snapRadiusM / Math.max(0.5, pxH)));

  let peakX = startX;
  let peakY = startY;
  let peakElevM = demPatch[startY * width + startX];
  if (!Number.isFinite(peakElevM) || peakElevM <= -9000) peakElevM = -Infinity;

  for (let y = Math.max(0, startY - snapPxY); y <= Math.min(height - 1, startY + snapPxY); y++) {
    for (let x = Math.max(0, startX - snapPxX); x <= Math.min(width - 1, startX + snapPxX); x++) {
      const dxM = (x - startX) * pxW;
      const dyM = (y - startY) * pxH;
      if (Math.hypot(dxM, dyM) > snapRadiusM) continue;
      const e = demPatch[y * width + x];
      if (Number.isFinite(e) && e > -9000 && e > peakElevM) {
        peakElevM = e;
        peakX = x;
        peakY = y;
      }
    }
  }

  if (!Number.isFinite(peakElevM)) {
    peakElevM = 0;
  }
  const cutoffElevM = peakElevM - 25.0;

  // 4-connected BFS flood fill
  const mask = new Uint8Array(width * height);
  const queue = new Int32Array(width * height);
  let head = 0;
  let tail = 0;

  const seedIdx = peakY * width + peakX;
  mask[seedIdx] = 1;
  queue[tail++] = seedIdx;

  let pixelCount = 0;
  let lowestContourElevM = peakElevM;

  while (head < tail) {
    const idx = queue[head++];
    pixelCount++;
    const eCur = demPatch[idx];
    if (eCur < lowestContourElevM) lowestContourElevM = eCur;

    const x = idx % width;
    const y = (idx - x) / width;

    const neighbors: Array<[number, number]> = [
      [x - 1, y],
      [x + 1, y],
      [x, y - 1],
      [x, y + 1],
    ];
    for (const [nx, ny] of neighbors) {
      if (nx < 0 || nx >= width || ny < 0 || ny >= height) continue;
      const nIdx = ny * width + nx;
      if (mask[nIdx]) continue;
      const ne = demPatch[nIdx];
      if (Number.isFinite(ne) && ne > -9000 && ne >= cutoffElevM) {
        mask[nIdx] = 1;
        queue[tail++] = nIdx;
      }
    }
  }

  // Marching squares over binary mask (with iso-interpolated boundary coordinates)
  const toLonLat = (fx: number, fy: number): [number, number] => [
    minLon + (fx / Math.max(1, width - 1)) * dLon,
    maxLat - (fy / Math.max(1, height - 1)) * dLat,
  ];

  const interpEdge = (x0: number, y0: number, x1: number, y1: number): [number, number] => {
    const e0 = demPatch[y0 * width + x0];
    const e1 = demPatch[y1 * width + x1];
    let t = 0.5;
    if (Number.isFinite(e0) && Number.isFinite(e1) && Math.abs(e1 - e0) > 1e-4) {
      t = Math.max(0.05, Math.min(0.95, (cutoffElevM - e0) / (e1 - e0)));
    }
    return [x0 + (x1 - x0) * t, y0 + (y1 - y0) * t];
  };

  interface Seg {
    a: [number, number];
    b: [number, number];
  }
  const segs: Seg[] = [];

  for (let y = 0; y < height - 1; y++) {
    for (let x = 0; x < width - 1; x++) {
      const tl = mask[y * width + x];
      const tr = mask[y * width + x + 1];
      const br = mask[(y + 1) * width + x + 1];
      const bl = mask[(y + 1) * width + x];
      const code = (tl << 3) | (tr << 2) | (br << 1) | bl;
      if (code === 0 || code === 15) continue;

      const top = () => interpEdge(x, y, x + 1, y);
      const right = () => interpEdge(x + 1, y, x + 1, y + 1);
      const bottom = () => interpEdge(x, y + 1, x + 1, y + 1);
      const left = () => interpEdge(x, y, x, y + 1);

      switch (code) {
        case 1:
        case 14:
          segs.push({ a: left(), b: bottom() });
          break;
        case 2:
        case 13:
          segs.push({ a: bottom(), b: right() });
          break;
        case 3:
        case 12:
          segs.push({ a: left(), b: right() });
          break;
        case 4:
        case 11:
          segs.push({ a: top(), b: right() });
          break;
        case 5:
          segs.push({ a: left(), b: top() }, { a: bottom(), b: right() });
          break;
        case 6:
        case 9:
          segs.push({ a: top(), b: bottom() });
          break;
        case 7:
        case 8:
          segs.push({ a: left(), b: top() });
          break;
        case 10:
          segs.push({ a: top(), b: right() }, { a: left(), b: bottom() });
          break;
      }
    }
  }

  // Chain segments into closed boundary loop
  let ringGrid: Array<[number, number]> = [];
  if (segs.length > 0) {
    const used = new Uint8Array(segs.length);
    const keyPt = (p: [number, number]) => `${p[0].toFixed(3)},${p[1].toFixed(3)}`;
    let bestLoop: Array<[number, number]> = [];

    for (let sIdx = 0; sIdx < segs.length; sIdx++) {
      if (used[sIdx]) continue;
      used[sIdx] = 1;
      const loop: Array<[number, number]> = [segs[sIdx].a, segs[sIdx].b];
      let advanced = true;
      while (advanced) {
        advanced = false;
        const tailKey = keyPt(loop[loop.length - 1]);
        for (let j = 0; j < segs.length; j++) {
          if (used[j]) continue;
          if (keyPt(segs[j].a) === tailKey) {
            used[j] = 1;
            loop.push(segs[j].b);
            advanced = true;
            break;
          }
          if (keyPt(segs[j].b) === tailKey) {
            used[j] = 1;
            loop.push(segs[j].a);
            advanced = true;
            break;
          }
        }
      }
      if (loop.length > bestLoop.length) bestLoop = loop;
    }
    ringGrid = bestLoop;
  }

  const peakCoord = toLonLat(peakX, peakY);
  let boundaryRing: Array<[number, number]> =
    ringGrid.length >= 3
      ? ringGrid.map(([gx, gy]) => toLonLat(gx, gy))
      : [
          toLonLat(Math.max(0, peakX - 1), Math.max(0, peakY - 1)),
          toLonLat(Math.min(width - 1, peakX + 1), Math.max(0, peakY - 1)),
          toLonLat(Math.min(width - 1, peakX + 1), Math.min(height - 1, peakY + 1)),
          toLonLat(Math.max(0, peakX - 1), Math.min(height - 1, peakY + 1)),
        ];

  if (
    boundaryRing.length > 0 &&
    (boundaryRing[0][0] !== boundaryRing[boundaryRing.length - 1][0] ||
      boundaryRing[0][1] !== boundaryRing[boundaryRing.length - 1][1])
  ) {
    boundaryRing = [...boundaryRing, boundaryRing[0]];
  }

  const areaSqM = pixelCount * pxArea;
  const areaAcres = areaSqM / 4046.8564224;

  return {
    peakCoord,
    peakElevM: Number(peakElevM.toFixed(2)),
    cutoffElevM: Number(cutoffElevM.toFixed(2)),
    lowestContourElevM: Number(lowestContourElevM.toFixed(2)),
    pixelCount,
    areaSqM: Number(areaSqM.toFixed(1)),
    areaAcres: Number(areaAcres.toFixed(2)),
    boundaryRing,
    polygonGeoJson: {
      type: 'Feature',
      geometry: { type: 'Polygon', coordinates: [boundaryRing] },
      properties: {
        kind: 'sota_activation_zone',
        peakElevM: Number(peakElevM.toFixed(2)),
        cutoffElevM: Number(cutoffElevM.toFixed(2)),
        areaSqM: Number(areaSqM.toFixed(1)),
        areaAcres: Number(areaAcres.toFixed(2)),
      },
    },
  };
}
