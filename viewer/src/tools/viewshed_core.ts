export type ViewshedMode = 'optical' | '915' | '146';

export interface ViewshedComputeInput {
  grid: Float32Array;
  width: number;
  height: number;
  bounds: [number, number, number, number];
  obsLon: number;
  obsLat: number;
  obsHeightM: number;
  targetHeightM: number;
  maxRadiusM: number;
  mode: ViewshedMode;
  azimuthCount: number;
  showObstructedRed: boolean;
  outSize: number;
}

export interface ViewshedComputeOutput {
  rgba: Uint8ClampedArray;
  outSize: number;
  observerElevM: number;
  visiblePct: number;
  maxVisibleDistM: number;
  horizonRing: Array<[number, number]>;
}

const SPEED_OF_LIGHT = 299_792_458; // m/s
const EFFECTIVE_EARTH_RADIUS_M = 8_495_000; // 4/3 Earth curvature radius (6,371 km * 4/3)

function wavelengthForMode(mode: ViewshedMode): number {
  if (mode === '915') return SPEED_OF_LIGHT / 915_000_000;
  if (mode === '146') return SPEED_OF_LIGHT / 146_000_000;
  return 0;
}

function sampleElevBilinear(
  grid: Float32Array,
  width: number,
  height: number,
  bounds: [number, number, number, number],
  lon: number,
  lat: number,
): number {
  const [minLon, minLat, maxLon, maxLat] = bounds;
  if (lon < minLon || lon > maxLon || lat < minLat || lat > maxLat) {
    return -10000;
  }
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

/**
 * Pure radial ray-marching 360° Viewshed & 60% 1st-Fresnel RF coverage engine.
 * Executed inside a Web Worker (`viewshed.worker.ts`) with a seamless polar-to-raster pass
 * so output bitmaps have zero radial gaps or moiré spokes.
 */
export function computeViewshedBitmap(input: ViewshedComputeInput): ViewshedComputeOutput {
  const {
    grid,
    width,
    height,
    bounds,
    obsLon,
    obsLat,
    obsHeightM,
    targetHeightM,
    maxRadiusM,
    mode,
    showObstructedRed,
    outSize,
  } = input;

  const azCount = Math.max(180, Math.min(720, Math.round(input.azimuthCount || 720)));
  const radialSteps = 160;
  const latRad = (obsLat * Math.PI) / 180;
  const metersPerDegLat = 111_132.92;
  const metersPerDegLon = Math.max(1000, 111_412.84 * Math.cos(latRad));

  const obsGroundM = sampleElevBilinear(grid, width, height, bounds, obsLon, obsLat);
  const validObsGround = obsGroundM > -9000 ? obsGroundM : 0;
  const obsAbsM = validObsGround + Math.max(0.1, obsHeightM);
  const tgtOffsetM = Math.max(0, targetHeightM);
  const lambda = wavelengthForMode(mode);

  // visPolar: 1 = visible, 0 = obstructed, 2 = nodata/out-of-dataset
  const visPolar = new Uint8Array(azCount * radialSteps);
  const rayTerr = new Float32Array(radialSteps);
  const horizonRing: Array<[number, number]> = [];
  let maxVisibleDistM = 0;

  const ringAzStep = Math.max(1, Math.floor(azCount / 180));

  for (let a = 0; a < azCount; a++) {
    const theta = (a / azCount) * Math.PI * 2;
    const sinA = Math.sin(theta);
    const cosA = Math.cos(theta);

    // Sample terrain elevation along ray
    for (let s = 0; s < radialSteps; s++) {
      const r = ((s + 1) / radialSteps) * maxRadiusM;
      const dLon = (sinA * r) / metersPerDegLon;
      const dLat = (cosA * r) / metersPerDegLat;
      rayTerr[s] = sampleElevBilinear(grid, width, height, bounds, obsLon + dLon, obsLat + dLat);
    }

    let furthestVisibleStep = -1;

    if (mode === 'optical') {
      // Running maximum horizon slope angle (exact O(radialSteps) per azimuth)
      let maxHorizonSlope = -Infinity;
      for (let s = 0; s < radialSteps; s++) {
        const d = ((s + 1) / radialSteps) * maxRadiusM;
        const terr = rayTerr[s];
        if (terr <= -9000) {
          visPolar[a * radialSteps + s] = 2;
          continue;
        }
        const earthDrop = (d * d) / (2 * EFFECTIVE_EARTH_RADIUS_M);
        const effTerrainSlope = (terr - earthDrop - obsAbsM) / d;
        const targetSlope = (terr + tgtOffsetM - earthDrop - obsAbsM) / d;
        const visible = targetSlope >= maxHorizonSlope - 1e-6;
        visPolar[a * radialSteps + s] = visible ? 1 : 0;
        if (effTerrainSlope > maxHorizonSlope) {
          maxHorizonSlope = effTerrainSlope;
        }
        if (visible) {
          furthestVisibleStep = s;
          if (d > maxVisibleDistM) maxVisibleDistM = d;
        }
      }
    } else {
      // 60% 1st Fresnel Zone clearance check along ray (matches los_profile.ts physics)
      for (let s = 0; s < radialSteps; s++) {
        const dTotal = ((s + 1) / radialSteps) * maxRadiusM;
        const terrTarget = rayTerr[s];
        if (terrTarget <= -9000) {
          visPolar[a * radialSteps + s] = 2;
          continue;
        }
        const tgtAbs = terrTarget + tgtOffsetM;
        let clear = true;
        for (let k = 0; k < s; k++) {
          const tElev = rayTerr[k];
          if (tElev <= -9000) continue;
          const d1 = ((k + 1) / radialSteps) * maxRadiusM;
          const d2 = dTotal - d1;
          const chordZ = obsAbsM + (d1 / dTotal) * (tgtAbs - obsAbsM);
          const earthBulge = (d1 * d2) / (2 * EFFECTIVE_EARTH_RADIUS_M);
          const fresnel60 = 0.6 * Math.sqrt((lambda * d1 * d2) / dTotal);
          if (chordZ - (tElev + earthBulge) - fresnel60 < 0) {
            clear = false;
            break;
          }
        }
        visPolar[a * radialSteps + s] = clear ? 1 : 0;
        if (clear) {
          furthestVisibleStep = s;
          if (dTotal > maxVisibleDistM) maxVisibleDistM = dTotal;
        }
      }
    }

    if (a % ringAzStep === 0) {
      const rRing =
        furthestVisibleStep >= 0
          ? ((furthestVisibleStep + 1) / radialSteps) * maxRadiusM
          : Math.min(50, maxRadiusM * 0.02);
      horizonRing.push([
        obsLon + (sinA * rRing) / metersPerDegLon,
        obsLat + (cosA * rRing) / metersPerDegLat,
      ]);
    }
  }

  if (horizonRing.length > 0) {
    horizonRing.push([horizonRing[0][0], horizonRing[0][1]]);
  }

  // Polar-to-raster projection into RGBA bitmap
  const [bMinLon, bMinLat, bMaxLon, bMaxLat] = bounds;
  const rgba = new Uint8ClampedArray(outSize * outSize * 4);
  let validPixels = 0;
  let visiblePixels = 0;

  for (let py = 0; py < outSize; py++) {
    const v = outSize > 1 ? py / (outSize - 1) : 0;
    const lat = bMaxLat - v * (bMaxLat - bMinLat);
    const dy = (lat - obsLat) * metersPerDegLat;

    for (let px = 0; px < outSize; px++) {
      const u = outSize > 1 ? px / (outSize - 1) : 0;
      const lon = bMinLon + u * (bMaxLon - bMinLon);
      const dx = (lon - obsLon) * metersPerDegLon;
      const r = Math.hypot(dx, dy);
      if (r > maxRadiusM) continue;

      const idx4 = (py * outSize + px) * 4;
      if (r < (maxRadiusM / radialSteps) * 0.85) {
        validPixels++;
        visiblePixels++;
        rgba[idx4] = 47;
        rgba[idx4 + 1] = 209;
        rgba[idx4 + 2] = 128;
        rgba[idx4 + 3] = 225;
        continue;
      }

      let az = Math.atan2(dx, dy);
      if (az < 0) az += Math.PI * 2;
      const azIdx = Math.min(azCount - 1, Math.floor((az / (Math.PI * 2)) * azCount));
      const rIdx = Math.min(radialSteps - 1, Math.floor((r / maxRadiusM) * radialSteps));
      const state = visPolar[azIdx * radialSteps + rIdx];
      if (state === 2) continue;

      validPixels++;
      if (state === 1) {
        visiblePixels++;
        rgba[idx4] = 47;
        rgba[idx4 + 1] = 209;
        rgba[idx4 + 2] = 128;
        rgba[idx4 + 3] = 205;
      } else if (showObstructedRed) {
        rgba[idx4] = 239;
        rgba[idx4 + 1] = 83;
        rgba[idx4 + 2] = 80;
        rgba[idx4 + 3] = 120;
      }
    }
  }

  const visiblePct = validPixels > 0 ? (visiblePixels / validPixels) * 100 : 0;
  return {
    rgba,
    outSize,
    observerElevM: validObsGround,
    visiblePct,
    maxVisibleDistM,
    horizonRing,
  };
}
