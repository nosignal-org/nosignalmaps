import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appRoot = path.resolve(__dirname, '..');

async function loadTacticalModules() {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'nsm-tactical-test-'));
  const entryOut = path.join(outDir, 'index.mjs');
  await build({
    entryPoints: [path.join(appRoot, 'src/tactical/index.ts')],
    outfile: entryOut,
    bundle: true,
    format: 'esm',
    platform: 'neutral',
    target: 'es2022',
    plugins: [
      {
        name: 'stub-browser-and-capacitor',
        setup(b) {
          b.onResolve({ filter: /^maplibre-gl$/ }, () => ({
            path: 'maplibre-gl',
            namespace: 'stub',
          }));
          b.onResolve({ filter: /^@capacitor\// }, (args) => ({
            path: args.path,
            namespace: 'stub-cap',
          }));
          b.onResolve({ filter: /\.css$/ }, (args) => ({
            path: args.path,
            namespace: 'stub-css',
          }));
          b.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
            contents: 'export default {}; export const addProtocol = () => {};',
            loader: 'js',
          }));
          b.onLoad({ filter: /.*/, namespace: 'stub-cap' }, () => ({
            contents: `
              export const Capacitor = { isNativePlatform: () => false, getPlatform: () => 'web' };
              export const Directory = { Documents: 'DOCUMENTS', Data: 'DATA' };
              export const Filesystem = { writeFile: async () => ({ uri: 'file:///tmp/test.gpx' }) };
              export const Share = { share: async () => ({}) };
            `,
            loader: 'js',
          }));
          b.onLoad({ filter: /.*/, namespace: 'stub-css' }, () => ({
            contents: '',
            loader: 'js',
          }));
        },
      },
    ],
    logLevel: 'silent',
  });

  const mod = await import(pathToFileURL(entryOut).href);
  return {
    mod,
    cleanup: () => fs.rmSync(outDir, { recursive: true, force: true }),
  };
}

const loaded = await loadTacticalModules();

test.after(() => {
  loaded.cleanup();
});

// ---------------------------------------------------------------------------
// 1. Fresnel LOS Profile Tests
// ---------------------------------------------------------------------------

test('LOS profile: clear flat terrain scales 60% Fresnel radius across 146 / 446 / 915 MHz & 2.4 GHz', async () => {
  const { computeMobileLosProfile, renderMobileLosSvg, MOBILE_LOS_FREQ_PRESETS } = loaded.mod;

  const presetIds = MOBILE_LOS_FREQ_PRESETS.map((p) => p.id);
  assert.ok(presetIds.includes('915'));
  assert.ok(presetIds.includes('146'));
  assert.ok(presetIds.includes('446'));
  assert.ok(presetIds.includes('2400'));

  // ~5 km valley path with depressed middle (100m lower) so all RF bands are clear
  const start = [-119.60, 37.74];
  const end = [-119.543, 37.74];
  const valleySampler = async (lon) => {
    const t = (lon - start[0]) / (end[0] - start[0]);
    const dip = Math.sin(Math.max(0, Math.min(1, t)) * Math.PI) * 120;
    return { elevM: 1500 - dip, slopeDeg: 4 };
  };

  const r146 = await computeMobileLosProfile({ start, end, freq: '146', observerHeightM: 5, targetHeightM: 5, elevationSampler: valleySampler });
  const r446 = await computeMobileLosProfile({ start, end, freq: '446', observerHeightM: 5, targetHeightM: 5, elevationSampler: valleySampler });
  const r915 = await computeMobileLosProfile({ start, end, freq: '915', observerHeightM: 5, targetHeightM: 5, elevationSampler: valleySampler });
  const r2400 = await computeMobileLosProfile({ start, end, freq: '2400', observerHeightM: 5, targetHeightM: 5, elevationSampler: valleySampler });

  assert.equal(r146.clear, true);
  assert.equal(r446.clear, true);
  assert.equal(r915.clear, true);
  assert.equal(r2400.clear, true);
  assert.ok(r915.distanceKm > 4.5 && r915.distanceKm < 5.5);

  // Lower frequency MUST have strictly larger Fresnel zone radius
  assert.ok(r146.maxFresnelRadiusM > r446.maxFresnelRadiusM, '146 MHz Fresnel > 446 MHz');
  assert.ok(r446.maxFresnelRadiusM > r915.maxFresnelRadiusM, '446 MHz Fresnel > 915 MHz');
  assert.ok(r915.maxFresnelRadiusM > r2400.maxFresnelRadiusM, '915 MHz Fresnel > 2.4 GHz');
  assert.ok(r2400.maxFresnelRadiusM > 1, '2.4 GHz Fresnel radius > 1m over 5 km');

  // SVG chart renders valid SVG with Fresnel envelope & terrain line
  const svg = renderMobileLosSvg(r446);
  assert.ok(svg.startsWith('<svg') && svg.endsWith('</svg>'));
  assert.match(svg, /los-svg/);
  assert.match(svg, /rgba\(77,184,255/);
});

test('LOS profile: detects ridge obstruction and responds to observer/target height adjustments', async () => {
  const { computeMobileLosProfile } = loaded.mod;
  const start = [-119.60, 37.74];
  const end = [-119.58, 37.74];

  // Ridge in center rising 40m above endpoints
  const ridgeSampler = async (lon) => {
    const t = (lon - start[0]) / (end[0] - start[0]);
    const ridge = Math.exp(-Math.pow((t - 0.5) / 0.1, 2)) * 40;
    return { elevM: 1000 + ridge, slopeDeg: 18 };
  };

  const blocked = await computeMobileLosProfile({
    start,
    end,
    freq: '915',
    observerHeightM: 2,
    targetHeightM: 2,
    elevationSampler: ridgeSampler,
  });
  assert.equal(blocked.clear, false);
  assert.ok(blocked.clearanceMarginM < -20);
  assert.ok(blocked.obstructedPct > 0);

  // Raising observer & target antennas above the 40m ridge clears the 915 MHz 60% Fresnel zone
  const cleared = await computeMobileLosProfile({
    start,
    end,
    freq: '915',
    observerHeightM: 65,
    targetHeightM: 65,
    elevationSampler: ridgeSampler,
  });
  assert.equal(cleared.clear, true);
  assert.ok(cleared.clearanceMarginM > 0);
  assert.equal(cleared.obstructedPct, 0);
});

// ---------------------------------------------------------------------------
// 2. 360° Viewshed Grid & Chunked Fallback Tests
// ---------------------------------------------------------------------------

test('Viewshed grid: flat terrain yields ~100% visibility and tall north ridge casts shadow', async () => {
  const {
    computeViewshedBounds,
    computeViewshedGrid,
    computeViewshedChunked,
    computeMobileViewshed,
    DEFAULT_MOBILE_VIEWSHED_AZIMUTHS,
    MOBILE_VIEWSHED_RADII_KM,
  } = loaded.mod;

  assert.equal(DEFAULT_MOBILE_VIEWSHED_AZIMUTHS, 360);
  assert.deepEqual([...MOBILE_VIEWSHED_RADII_KM], [5, 10, 20]);

  const obsLon = -119.58;
  const obsLat = 37.74;
  const maxRadiusM = 5000;
  const bounds = computeViewshedBounds(obsLon, obsLat, maxRadiusM);
  const w = 96;
  const h = 96;

  // Flat terrain grid (1200m everywhere)
  const flatGrid = new Float32Array(w * h).fill(1200);
  const flatOut = computeViewshedGrid({
    grid: flatGrid,
    width: w,
    height: h,
    bounds,
    obsLon,
    obsLat,
    obsHeightM: 10,
    targetHeightM: 2,
    maxRadiusM,
    mode: 'optical',
    showObstructedRed: false,
    outSize: 128,
  });

  assert.equal(flatOut.rgba.length, 128 * 128 * 4);
  assert.ok(flatOut.visiblePct > 95, `Expected >95% visible on flat terrain, got ${flatOut.visiblePct}`);
  assert.ok(flatOut.horizonRing.length >= 90);
  assert.deepEqual(flatOut.horizonRing[0], flatOut.horizonRing[flatOut.horizonRing.length - 1]);

  // Add a 600m tall east-west wall north of observer (rows 25..36) to block northern sector
  const ridgeGrid = new Float32Array(flatGrid);
  for (let y = 26; y <= 36; y++) {
    for (let x = 0; x < w; x++) {
      ridgeGrid[y * w + x] = 1800;
    }
  }

  const input = {
    grid: ridgeGrid,
    width: w,
    height: h,
    bounds,
    obsLon,
    obsLat,
    obsHeightM: 5,
    targetHeightM: 2,
    maxRadiusM,
    mode: 'optical',
    azimuthCount: 360,
    showObstructedRed: true,
    outSize: 128,
  };

  const syncOut = computeViewshedGrid(input);
  const chunkedOut = await computeViewshedChunked(input, { chunkAzimuths: 45, chunkRows: 32 });

  assert.ok(
    syncOut.visiblePct > 35 && syncOut.visiblePct < 88,
    `Expected partial shadow from ridge, got ${syncOut.visiblePct}%`,
  );
  // Sync core and WKWebView chunked fallback MUST match identically
  assert.equal(chunkedOut.outSize, syncOut.outSize);
  assert.ok(Math.abs(chunkedOut.visiblePct - syncOut.visiblePct) < 0.01);
  assert.equal(chunkedOut.rgba.length, syncOut.rgba.length);
  assert.deepEqual(chunkedOut.rgba, syncOut.rgba);

  // Full mobile runner with injected patchLoader & chunked fallback (915 MHz LoRa tower)
  const mobileRes = await computeMobileViewshed(
    {
      obsLon,
      obsLat,
      obsHeightM: 40,
      targetHeightM: 10,
      radiusKm: 5,
      mode: '915',
      outSize: 128,
    },
    {
      forceChunkedMain: true,
      patchLoader: async (b) => ({ grid: ridgeGrid, width: w, height: h, bounds: b, tileZoom: 13 }),
    },
  );
  assert.equal(mobileRes.engine, 'chunked-main');
  assert.equal(mobileRes.hasTerrainData, true);
  assert.equal(mobileRes.params.azimuthCount, 360);
  assert.ok(
    mobileRes.visiblePct > 25 && mobileRes.visiblePct < 90,
    `Expected 915 MHz viewshed visiblePct between 25% and 90%, got ${mobileRes.visiblePct.toFixed(1)}%`,
  );
});

// ---------------------------------------------------------------------------
// 3. Offline A* Route Planner (Trails + Automatic DEM Slope-Cost Fallback) & GPX
// ---------------------------------------------------------------------------

test('Route planner: snaps to trails GeoJSON when loaded and builds valid GPX 1.1', async () => {
  const { planMobileRoute, buildRouteGpxXml } = loaded.mod;

  const trailsFc = {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        properties: { name: 'Mist Trail', kind: 'trail' },
        geometry: {
          type: 'LineString',
          coordinates: [
            [-119.558, 37.732],
            [-119.555, 37.734],
            [-119.552, 37.733],
            [-119.548, 37.731],
          ],
        },
      },
    ],
  };

  const plan = await planMobileRoute(
    [
      { lon: -119.558, lat: 37.732, label: 'Trailhead' },
      { lon: -119.548, lat: 37.731, label: 'Overlook' },
    ],
    {
      mode: 'auto',
      trailsGeoJson: trailsFc,
      elevationSampler: async (lon) => ({
        elevM: 1200 + (lon + 119.558) * 18000,
        slopeDeg: 8,
      }),
    },
  );

  assert.equal(plan.snappedTrailLegs, 1);
  assert.equal(plan.legs[0].engine, 'trail-astar');
  assert.equal(plan.legs[0].snappedToTrail, true);
  assert.ok(plan.legs[0].trailNames.includes('Mist Trail'));
  assert.ok(plan.distanceKm > 0.8 && plan.distanceKm < 1.5);
  assert.ok(plan.ascentM > 100);
  assert.ok(plan.durationMin > 5);

  const gpx = buildRouteGpxXml(plan, 'Mist & Ridge <Test>');
  assert.ok(gpx.startsWith('<?xml version="1.0" encoding="UTF-8"?>'));
  assert.match(gpx, /<gpx version="1\.1"/);
  assert.match(gpx, /Mist &amp; Ridge &lt;Test&gt;/);
  assert.match(gpx, /<wpt lat="37\.732000" lon="-119\.558000"><name>Trailhead<\/name><\/wpt>/);
  assert.match(gpx, /<trkpt lat="[^"]+" lon="[^"]+"><ele>[0-9.-]+<\/ele><\/trkpt>/);
});

test('Route planner: automatic DEM slope-cost A* fallback detours around steep cliff without trails', async () => {
  const { planMobileRoute, renderRouteProfileSvg } = loaded.mod;

  // Point A (west) -> Point B (east) separated by ~1.8 km
  // Place a steep 500m cliff/spire directly along lat = 37.740 between A and B,
  // with flat valley passages north & south of the spire.
  const start = { lon: -119.60, lat: 37.74, label: 'West Camp' };
  const end = { lon: -119.58, lat: 37.74, label: 'East Pass' };

  const cliffElevation = (lon, lat) => {
    const dx = (lon - -119.59) / 0.0032;
    const dy = (lat - 37.74) / 0.0022;
    const spire = 550 * Math.exp(-(dx * dx + dy * dy));
    return 1400 + spire;
  };

  const plan = await planMobileRoute([start, end], {
    mode: 'auto', // No trailsGeoJson passed -> must automatically fall back to DEM slope-cost A*
    gridSize: 22,
    maxSlopeDeg: 35,
    elevationGridLoader: async (bounds, gridSize) => {
      const [minLon, minLat, maxLon, maxLat] = bounds;
      const grid = new Float32Array(gridSize * gridSize);
      for (let r = 0; r < gridSize; r++) {
        const lat = maxLat - (r / (gridSize - 1)) * (maxLat - minLat);
        for (let c = 0; c < gridSize; c++) {
          const lon = minLon + (c / (gridSize - 1)) * (maxLon - minLon);
          grid[r * gridSize + c] = cliffElevation(lon, lat);
        }
      }
      return { grid, width: gridSize, height: gridSize, bounds };
    },
  });

  assert.equal(plan.snappedTrailLegs, 0);
  assert.equal(plan.usedDemFallback, true);
  assert.equal(plan.legs[0].engine, 'dem-astar');
  assert.ok(plan.coordinates.length > 4, 'DEM slope A* should generate multi-segment detour path');

  // Verify the route detoured in latitude around the 550m central spire rather than climbing straight over it
  const maxLatDeviation = Math.max(...plan.coordinates.map(([, lat]) => Math.abs(lat - 37.74)));
  assert.ok(
    maxLatDeviation > 0.002,
    `Expected DEM A* route to detour around central cliff (maxLatDeviation=${maxLatDeviation})`,
  );
  assert.ok(
    plan.maxElevM < 1850,
    `Expected DEM A* route to stay well below 1950m spire peak (maxElevM=${plan.maxElevM})`,
  );

  const profileSvg = renderRouteProfileSvg(plan);
  assert.ok(profileSvg.startsWith('<svg') && profileSvg.endsWith('</svg>'));
});
