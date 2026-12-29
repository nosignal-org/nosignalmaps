import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import {
  buildFsr1EasuFragmentShader,
  buildFsr1RcasFragmentShader,
  buildGpuReliefFragmentShader,
  buildGpuReliefVertexShader,
  buildNativeColorReliefExpression,
  buildNativeHillshadePaint,
  buildRasterBlendMode,
  decodeElevationRgba,
  encodeElevationRgbaV2,
  encodeElevationMapboxRgb,
  resolveDemSourceConfig,
  resolveVectorSourceEncoding,
  applyReliefGlobalState,
  type V2TerrainManifest,
} from '../src/shaders/gpu_relief_layer';
import {
  createPerfTelemetry,
  computePercentile,
} from '../src/tools/perf_telemetry';
import {
  decodeTerrainRgbaPixels,
  getElevCache,
  isGpuReliefMode,
  setGpuReliefMode,
} from '../src/protocol/terrain_relief_proto';
import {
  cropHaloInRgbaBuffer,
  shouldStripDemAlpha,
  stripAlphaInRgbaBuffer,
  UNPREMULTIPLIED_BITMAP_OPTIONS,
} from '../src/protocol/dem_alpha';

test('resolveDemSourceConfig handles legacy mapbox and v2 rgba-cm-v2 manifests', () => {
  const legacy = resolveDemSourceConfig(undefined);
  assert.equal(legacy.terrainEncoding, 'mapbox');
  assert.equal(legacy.maplibreEncoding, 'mapbox');
  assert.equal(legacy.baseShift, -10000);
  assert.equal(legacy.maplibreBaseShift, 10000);
  assert.equal(legacy.redFactor, 6553.6);
  assert.equal(legacy.greenFactor, 25.6);
  assert.equal(legacy.blueFactor, 0.1);
  assert.equal(legacy.tileSize, 256);
  assert.equal(legacy.tileHaloPx, 0);
  assert.equal(legacy.hasUncertaintyBand, false);

  const v2Manifest: V2TerrainManifest = {
    schemaVersion: 2,
    terrainEncoding: 'rgba-cm-v2',
    terrainBaseShift: -12000,
    terrainStepM: 0.01,
    tileSize: 256,
    tileHaloPx: 2,
    hasUncertaintyBand: true,
    uncertaintyStepM: 0.05,
    verticalDatum: 'MLLW',
    elevationConvention: 'up',
    vectorEncoding: 'mlt',
  };
  const v2 = resolveDemSourceConfig(v2Manifest);
  assert.equal(v2.terrainEncoding, 'rgba-cm-v2');
  assert.equal(v2.maplibreEncoding, 'custom');
  assert.equal(v2.redFactor, 655.36);
  assert.equal(v2.greenFactor, 2.56);
  assert.equal(v2.blueFactor, 0.01);
  assert.equal(v2.baseShift, -12000);
  assert.equal(v2.maplibreBaseShift, 12000);
  assert.equal(v2.tileSize, 256);
  assert.equal(v2.tileHaloPx, 2);
  assert.equal(v2.hasUncertaintyBand, true);
  assert.equal(v2.uncertaintyStepM, 0.05);
  assert.equal(v2.paddedSize, 260);
});

test('decodeElevationRgba round-trips rgba-cm-v2 (Mariana Trench, 0.01m shoal, nodata, uncertainty) and mapbox', () => {
  const v2Cfg = resolveDemSourceConfig({
    schemaVersion: 2,
    terrainEncoding: 'rgba-cm-v2',
    tileHaloPx: 2,
    hasUncertaintyBand: true,
    uncertaintyStepM: 0.05,
  });

  // Mariana Trench -10984.00 m (would clip on mapbox -10000!)
  const trenchPx = encodeElevationRgbaV2(-10984.0, 0.35);
  const trench = decodeElevationRgba(trenchPx[0], trenchPx[1], trenchPx[2], trenchPx[3], v2Cfg);
  assert.equal(trench.valid, true);
  assert.ok(Math.abs(trench.elevM - -10984.0) < 0.005, `expected -10984.0, got ${trench.elevM}`);
  assert.ok(Math.abs(trench.uncertaintyM - 0.35) < 0.001, `expected 0.35, got ${trench.uncertaintyM}`);

  // Shallow shoal -0.01 m
  const shoalPx = encodeElevationRgbaV2(-0.01, 0.0);
  const shoal = decodeElevationRgba(shoalPx[0], shoalPx[1], shoalPx[2], shoalPx[3], v2Cfg);
  assert.equal(shoal.valid, true);
  assert.equal(shoalPx[3], 1, 'A=1 represents valid pixel with 0.00m uncertainty');
  assert.ok(Math.abs(shoal.elevM - -0.01) < 0.005);
  assert.equal(shoal.uncertaintyM, 0);

  // Drying height +2.50 m
  const dryPx = encodeElevationRgbaV2(2.5, 0.1);
  const dry = decodeElevationRgba(dryPx[0], dryPx[1], dryPx[2], dryPx[3], v2Cfg);
  assert.equal(dry.valid, true);
  assert.ok(Math.abs(dry.elevM - 2.5) < 0.005);

  // Nodata A=0
  const nodata = decodeElevationRgba(128, 128, 128, 0, v2Cfg);
  assert.equal(nodata.valid, false);

  // Legacy mapbox Terrain-RGB
  const mbCfg = resolveDemSourceConfig({ terrainEncoding: 'mapbox' });
  const mbPx = encodeElevationMapboxRgb(2693.4); // Half Dome approx
  const mb = decodeElevationRgba(mbPx[0], mbPx[1], mbPx[2], 255, mbCfg);
  assert.equal(mb.valid, true);
  assert.ok(Math.abs(mb.elevM - 2693.4) < 0.06, `expected ~2693.4, got ${mb.elevM}`);
});

test('resolveVectorSourceEncoding selects mlt from manifest or .mlt URL and defaults to mvt', () => {
  assert.equal(resolveVectorSourceEncoding({ vectorEncoding: 'mlt' }, 'tiles/{z}/{x}/{y}.pbf'), 'mlt');
  assert.equal(resolveVectorSourceEncoding(undefined, 'tiles/{z}/{x}/{y}.mlt'), 'mlt');
  assert.equal(resolveVectorSourceEncoding({}, 'tiles/{z}/{x}/{y}.mlt?v=2'), 'mlt');
  assert.equal(resolveVectorSourceEncoding({ vectorEncoding: 'mvt' }, 'tiles/{z}/{x}/{y}.pbf'), 'mvt');
  assert.equal(resolveVectorSourceEncoding(undefined, 'tiles/{z}/{x}/{y}.pbf'), 'mvt');
});

test('native hillshade/color-relief/blend preserve true #000000 OLED blacks in red-light mode', () => {
  const hsDay = buildNativeHillshadePaint({
    method: 'multidirectional',
    azimuthDeg: 315,
    altitudeDeg: 35,
    exaggeration: 0.55,
    themeMode: 'day',
    multiDir: true,
  });
  assert.equal(hsDay['hillshade-method'], 'multidirectional');
  assert.ok(Array.isArray(hsDay['hillshade-illumination-direction']));

  const hsIgor = buildNativeHillshadePaint({
    method: 'igor',
    azimuthDeg: 315,
    altitudeDeg: 35,
    exaggeration: 0.55,
    themeMode: 'red-light',
    multiDir: false,
  });
  assert.equal(hsIgor['hillshade-method'], 'igor');
  assert.equal(hsIgor['hillshade-shadow-color'], '#000000');
  assert.equal(hsIgor['hillshade-accent-color'], '#000000');

  const crRed = buildNativeColorReliefExpression({
    mode: 'elev_band',
    themeMode: 'red-light',
    minElevM: 0,
    maxElevM: 3000,
    waterOnly: false,
  });
  assert.ok(Array.isArray(crRed));
  assert.ok(JSON.stringify(crRed).includes('#000000'), 'red-light color-relief must include true #000000 OLED black');
  assert.ok(JSON.stringify(crRed).includes('rgba(0,0,0,0)'), 'land color-relief must keep <=0m water transparent');

  const crTopoDay = buildNativeColorReliefExpression({
    mode: 'topo_sun',
    themeMode: 'day',
    minElevM: 1500,
    maxElevM: 3600,
    waterOnly: false,
  });
  const topoStr = JSON.stringify(crTopoDay);
  assert.ok(topoStr.includes('rgba(0,0,0,0)'), 'topo_sun day must keep <=0m oceans/lakes transparent');
  assert.ok(topoStr.includes('#dce6d0'), 'topo_sun day must use bright sea-level coastal green (0.5m), not dark #283d32');
  assert.ok(!topoStr.includes('#283d32'), 'topo_sun day must NOT use dark charcoal #283d32');

  const crLidarDay = buildNativeColorReliefExpression({
    mode: 'lidar_mono',
    themeMode: 'day',
    minElevM: 1500,
    maxElevM: 3600,
    waterOnly: false,
  });
  const lidarStr = JSON.stringify(crLidarDay);
  assert.ok(lidarStr.includes('rgba(0,0,0,0)'), 'lidar_mono day must keep <=0m water transparent');
  assert.ok(lidarStr.includes('#d4dbe1'), 'lidar_mono day must use bright silver coastal bare-earth ramp');

  assert.equal(buildRasterBlendMode('day', 'imagery'), 'normal');
  assert.equal(buildRasterBlendMode('red-light', 'imagery'), 'multiply');
  assert.equal(buildRasterBlendMode('dim-night', 'relief'), 'luminosity');
});

test('GPU relief & FSR1 shaders use 4x texelFetch (NO textureGather) and include fwidth() contours', () => {
  const vs = buildGpuReliefVertexShader();
  const fs = buildGpuReliefFragmentShader({ terrainEncoding: 'rgba-cm-v2' });
  const easu = buildFsr1EasuFragmentShader();
  const rcas = buildFsr1RcasFragmentShader();

  assert.match(vs, /#version 300 es/);
  assert.match(fs, /#version 300 es/);
  assert.match(fs, /fwidth\(/);
  assert.match(fs, /u_safetyContourM/);
  assert.match(fs, /u_tileHaloPx/);
  assert.match(fs, /u_baseShift/);
  assert.match(fs, /u_redFactor/);
  assert.match(fs, /u_castShadows/);
  assert.match(fs, /u_s98MaskEnabled/);

  assert.match(easu, /#version 300 es/);
  assert.match(easu, /texelFetch\(/);
  assert.doesNotMatch(easu, /textureGather/);
  assert.match(rcas, /#version 300 es/);
  assert.match(rcas, /texelFetch\(/);
  assert.doesNotMatch(rcas, /textureGather/);
});

test('applyReliefGlobalState updates setGlobalStateProperty without calling setTiles or clearTiles', () => {
  const props = new Map<string, unknown>();
  let tileReloads = 0;
  const mockMap = {
    setGlobalStateProperty(k: string, v: unknown) {
      props.set(k, v);
    },
    getSource() {
      return {
        setTiles() {
          tileReloads += 1;
        },
        clearTiles() {
          tileReloads += 1;
        },
      };
    },
  };

  applyReliefGlobalState(mockMap, {
    reliefTheme: 'red-light',
    sunAzimuth: 270,
    sunElevation: 28,
    reliefExag: 2.5,
    landMode: 'topo_sun',
    multiDir: true,
    castShadows: true,
    marinePalette: 'ocean',
    marineMinDepthM: 0,
    marineMaxDepthM: 45,
    safetyContourM: 6,
  });

  assert.equal(tileReloads, 0, 'global-state updates must never reload or clear tiles');
  assert.equal(props.get('reliefTheme'), 'red-light');
  assert.equal(props.get('sunAzimuth'), 270);
  assert.equal(props.get('safetyContourM'), 6);
  assert.equal(props.get('marinePalette'), 'ocean');
});

test('setGpuReliefMode(true) drops the 64 MiB Float32 elevCache on the GPU path', () => {
  const cache = getElevCache();
  cache.set('dummy|base:12/1/2', new Float32Array(256 * 256));
  assert.equal(cache.size, 1);

  setGpuReliefMode(true);
  assert.equal(isGpuReliefMode(), true);
  assert.equal(cache.size, 0, 'elevCache must be cleared when switching to GPU relief mode');

  setGpuReliefMode(false);
  assert.equal(isGpuReliefMode(), false);
});

test('perf_telemetry computes p50/p95/p99 frame percentiles, slider latency, and EXT_texture_norm16 capability', () => {
  assert.equal(computePercentile([10, 20, 30, 40, 50], 0.5), 30);
  assert.equal(computePercentile([10, 20, 30, 40, 50], 0.95), 50);

  const mockGl = {
    getExtension(name: string) {
      return name === 'EXT_texture_norm16' ? {} : null;
    },
  } as unknown as WebGL2RenderingContext;

  const tel = createPerfTelemetry({ enabled: false, gl: mockGl });
  tel.recordFrameMs(16.0);
  tel.recordFrameMs(16.5);
  tel.recordFrameMs(33.0);
  tel.recordSliderLatencyMs(4.2);
  tel.setMode({
    shaderMode: 'custom-webgl2',
    terrainEncoding: 'rgba-cm-v2',
    vectorEncoding: 'mlt',
    fsr1Enabled: true,
  });
  tel.setTileCounts({ terrainTiles: 18, vectorTiles: 12, demTiles: 18 });

  const snap = tel.getSnapshot();
  assert.equal(snap.shaderMode, 'custom-webgl2');
  assert.equal(snap.terrainEncoding, 'rgba-cm-v2');
  assert.equal(snap.vectorEncoding, 'mlt');
  assert.equal(snap.fsr1Enabled, true);
  assert.equal(snap.extensions.extTextureNorm16, true);
  assert.equal(snap.extensions.oesTextureFloatLinear, false);
  assert.equal(snap.tileCounts.terrainTiles, 18);
  assert.ok(snap.frameMs.p50 > 0 && snap.frameMs.p99 >= snap.frameMs.p50);
  assert.equal(snap.sliderLatencyMs, 4.2);
});

test('index.html enforces strict air-gap connect-src self CSP', () => {
  const html = readFileSync(resolve(process.cwd(), 'index.html'), 'utf8');
  assert.match(html, /connect-src 'self'/);
  assert.doesNotMatch(html, /connect-src[^;]*https?:/);
  assert.match(html, /3D View \(58°\)/);
});

test('rgba-cm-v2 decode and WebGL2 upload disable premultiplied alpha, strip alpha for DEM worker, and configure worker URL', () => {
  const protoSrc = readFileSync(resolve(process.cwd(), 'src/protocol/terrain_relief_proto.ts'), 'utf8');
  const alphaSrc = readFileSync(resolve(process.cwd(), 'src/protocol/dem_alpha.ts'), 'utf8');
  const shaderSrc = readFileSync(resolve(process.cwd(), 'src/shaders/gpu_relief_layer.ts'), 'utf8');
  const mainSrc = readFileSync(resolve(process.cwd(), 'src/main.ts'), 'utf8');

  assert.equal(UNPREMULTIPLIED_BITMAP_OPTIONS.premultiplyAlpha, 'none');
  assert.equal(UNPREMULTIPLIED_BITMAP_OPTIONS.colorSpaceConversion, 'none');
  assert.equal(shouldStripDemAlpha('rgba-cm-v2'), true);
  assert.equal(shouldStripDemAlpha('mapbox'), false);

  const stripped = stripAlphaInRgbaBuffer(new Uint8ClampedArray([18, 70, 32, 7, 18, 79, 128, 0]));
  assert.deepEqual(Array.from(stripped), [18, 70, 32, 255, 18, 79, 128, 255]);

  assert.match(alphaSrc, /UNPACK_PREMULTIPLY_ALPHA_WEBGL,\s*false/);
  assert.match(alphaSrc, /UNPACK_COLORSPACE_CONVERSION_WEBGL,\s*gl\.NONE/);
  assert.match(protoSrc, /stripAlphaForDemBitmap/);
  assert.match(protoSrc, /decodeUnpremultipliedRgba/);
  assert.match(shaderSrc, /UNPACK_PREMULTIPLY_ALPHA_WEBGL,\s*false/);
  assert.match(mainSrc, /setPremultiplyAlpha\?\.\(false\)/);
  assert.match(mainSrc, /setDemTerrainEncoding\(activeDemCfg\.terrainEncoding\)/);
  assert.match(mainSrc, /setWorkerUrl\(/);
  assert.match(mainSrc, /baseShift:\s*activeDemCfg\.maplibreBaseShift/);
});

test('decodeTerrainRgbaPixels decodes rgba-cm-v2 (1900m, NOT 129000m!) and crops 260x260 halo to 256x256', () => {
  const px = encodeElevationRgbaV2(1900.0, 0.25);
  const buf260 = new Uint8ClampedArray(260 * 260 * 4);
  for (let i = 0; i < buf260.length; i += 4) {
    buf260[i] = px[0];
    buf260[i + 1] = px[1];
    buf260[i + 2] = px[2];
    buf260[i + 3] = px[3];
  }
  // Mark outer halo pixel to verify cropping removes it
  buf260[0] = 255;
  buf260[1] = 0;
  buf260[2] = 0;
  buf260[3] = 1;

  const grid = decodeTerrainRgbaPixels(buf260, 260, 260, 'rgba-cm-v2');
  assert.equal(grid.length, 256 * 256);
  assert.ok(Math.abs(grid[0] - 1900.0) < 0.01, `expected 1900.0m, got ${grid[0]}`);

  const cropped = cropHaloInRgbaBuffer(buf260, 260, 260, 256, true);
  assert.equal(cropped.width, 256);
  assert.equal(cropped.height, 256);
  assert.equal(cropped.data[0], px[0]);
  assert.equal(cropped.data[3], 255);
});
