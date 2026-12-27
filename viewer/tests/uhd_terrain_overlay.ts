import assert from 'node:assert/strict';
import test from 'node:test';

import { CatalogComposer, classifyLayerKind, isRoutingCapablePack } from '../src/tools/catalog_composer';
import { attachStreetZimVectorSource, STREETZIM_MVT_SOURCE_ID } from '../src/tools/streetzim_bridge';
import { TrailsZimBridge } from '../src/tools/trails_bridge';
import {
  collectElevationPatchForBounds,
  getActiveTerrainUhdStatusAt,
  registerTerrainArchives,
  resolveComposedElevationGrid,
  sampleElevationAndSlope,
  sampleElevationSync,
} from '../src/protocol/terrain_relief_proto';
import {
  buildContourTileUrl,
  ensureTopoContourDemSource,
} from '../src/tools/topo/topo_contours';

function encodeElevToRgba(elevM: number): Uint8ClampedArray {
  const v = Math.round((elevM + 10000.0) / 0.1);
  const r = (v >> 16) & 0xff;
  const g = (v >> 8) & 0xff;
  const b = v & 0xff;
  const out = new Uint8ClampedArray(256 * 256 * 4);
  for (let i = 0; i < 256 * 256; i++) {
    out[i * 4] = r;
    out[i * 4 + 1] = g;
    out[i * 4 + 2] = b;
    out[i * 4 + 3] = 255;
  }
  return out;
}

function lonLatToTile(lon: number, lat: number, z: number): { x: number; y: number } {
  const n = 1 << z;
  const x = Math.floor(((lon + 180) / 360) * n);
  const rad = (lat * Math.PI) / 180;
  const y = Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * n);
  return { x, y };
}

// Minimal Node-safe image decoder stub for Terrain-RGB tiles (256x256 RGBA payload tagged by elevM)
function installMockImagePipeline(tileValues: Map<string, number>): void {
  const blobElev = new WeakMap<Blob, number>();

  (globalThis as Record<string, unknown>).createImageBitmap = async (blob: Blob) => {
    const elev = blobElev.get(blob) ?? Number(await blob.text());
    return {
      width: 256,
      height: 256,
      __elev: elev,
      close() {},
    };
  };

  (globalThis as Record<string, unknown>).OffscreenCanvas = class MockOffscreenCanvas {
    width: number;
    height: number;
    private elev = 0;
    constructor(w: number, h: number) {
      this.width = w;
      this.height = h;
    }
    getContext() {
      return {
        drawImage: (bmp: { __elev: number }) => {
          this.elev = bmp.__elev;
        },
        getImageData: () => ({
          data: encodeElevToRgba(this.elev),
        }),
      };
    }
  };

  (globalThis as Record<string, unknown>).window = {
    location: {
      origin: 'http://127.0.0.1:8092',
      href: 'http://127.0.0.1:8092/content/openmapzim_viewer/index.html',
    },
  };

  (globalThis as Record<string, unknown>).fetch = async (input: string | URL) => {
    const url = String(input);
    if (tileValues.has(url)) {
      const elev = tileValues.get(url)!;
      const b = new Blob([String(elev)], { type: 'image/webp' });
      blobElev.set(b, elev);
      return new Response(b, { status: 200, headers: { 'content-type': 'image/webp' } });
    }
    return new Response('not found', { status: 404 });
  };
}

test('CatalogComposer discovers single-box and multi-box z16-z17 terrain-uhd overlays', async () => {
  const catalogPayload = {
    packs: [
      {
        filename: 'nosignal_terrain_us_ca.zim',
        title: 'California Base Terrain',
        project: 'terrazim',
        content_base: '/content/nosignal_terrain_us_ca/',
        data_only: true,
      },
      {
        filename: 'nosignal_terrain_uhd_ca_yosemite.zim',
        title: 'UHD 1m: Yosemite NP',
        project: 'terrazim',
        content_base: '/content/nosignal_terrain_uhd_ca_yosemite/',
        data_only: true,
      },
      {
        filename: 'nosignal_terrain_uhd_pnw_cascades_olympics.zim',
        title: 'UHD 1m: Cascades & Olympics',
        project: 'terrazim',
        content_base: '/content/nosignal_terrain_uhd_pnw_cascades_olympics/',
        data_only: true,
      },
    ],
  };

  const configs: Record<string, Record<string, unknown>> = {
    'http://127.0.0.1:8092/content/nosignal_terrain_us_ca/map-config.json': {
      schema: 'terrazim.map-config.v1',
      layerKind: 'terrazim',
      region: 'us-ca',
      title: 'California Base Terrain',
      dataOnly: true,
      bounds: [-124.5, 32.5, -114.1, 42.1],
      minZoom: 8,
      maxZoom: 15,
      terrainMaxZoom: 13,
      lidarMinZoom: 14,
      lidarMaxZoom: 15,
      sources: {
        terrainBase: 'tiles/terrain-base/{z}/{x}/{y}.webp',
        terrainLidar: 'tiles/terrain-lidar/{z}/{x}/{y}.webp',
      },
    },
    'http://127.0.0.1:8092/content/nosignal_terrain_uhd_ca_yosemite/map-config.json': {
      schema: 'terrazim.map-config.v1',
      packId: 'nosignal_terrain_uhd_ca_yosemite',
      layerType: 'terrain-uhd',
      layerKind: 'terrazim',
      tier: 'terrain-uhd',
      dataOnly: true,
      region: 'ca_yosemite',
      title: 'UHD 1m: Yosemite NP',
      bounds: [-119.9, 37.5, -119.2, 38.18],
      uhdBounds: [-119.9, 37.5, -119.2, 38.18],
      boxes: [[-119.9, 37.5, -119.2, 38.18]],
      minZoom: 16,
      maxZoom: 17,
      terrainMaxZoom: 15,
      lidarMinZoom: 16,
      lidarMaxZoom: 17,
      uhdLidarMaxZoom: 17,
      overlaysBasePacks: ['us-ca'],
      hasLidar: true,
      sources: { terrainLidar: 'tiles/terrain-lidar/{z}/{x}/{y}.webp' },
    },
    'http://127.0.0.1:8092/content/nosignal_terrain_uhd_pnw_cascades_olympics/map-config.json': {
      schema: 'terrazim.map-config.v1',
      packId: 'nosignal_terrain_uhd_pnw_cascades_olympics',
      layerType: 'terrain-uhd',
      layerKind: 'terrazim',
      dataOnly: true,
      region: 'pnw_cascades_olympics',
      title: 'UHD 1m: Cascades & Olympics',
      bounds: [-124.75, 45.8, -120.2, 49.0],
      uhdBounds: [-124.75, 45.8, -120.2, 49.0],
      boxes: [
        [-124.75, 47.4, -123.0, 48.2],
        [-122.4, 45.8, -120.2, 49.0],
      ],
      minZoom: 16,
      maxZoom: 16,
      terrainMaxZoom: 15,
      lidarMinZoom: 16,
      lidarMaxZoom: 16,
      uhdLidarMaxZoom: 16,
      overlaysBasePacks: ['us-wa'],
      sources: { terrainLidar: 'tiles/terrain-lidar/{z}/{x}/{y}.webp' },
    },
  };

  (globalThis as Record<string, unknown>).window = {
    location: {
      origin: 'http://127.0.0.1:8092',
      href: 'http://127.0.0.1:8092/content/openmapzim_viewer/index.html',
    },
  };
  (globalThis as Record<string, unknown>).fetch = async (input: string | URL) => {
    const url = String(input);
    if (url.endsWith('/api/catalog.json')) {
      return new Response(JSON.stringify(catalogPayload), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (configs[url]) {
      return new Response(JSON.stringify(configs[url]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response('not found', { status: 404 });
  };

  const composer = new CatalogComposer('http://127.0.0.1:8092/content/openmapzim_viewer/index.html');
  const entries = await composer.discover(['/api/catalog.json']);
  assert.equal(entries.length, 3);

  const yos = entries.find((e) => e.id === 'nosignal_terrain_uhd_ca_yosemite')!;
  assert.equal(yos.layerKind, 'terrazim');
  assert.equal(yos.layerType, 'terrain-uhd');
  assert.equal(yos.lidarMinZoom, 16);
  assert.equal(yos.lidarMaxZoom, 17);
  assert.equal(yos.uhdLidarMaxZoom, 17);
  assert.equal(yos.baseMaxZoom, 15);
  assert.deepEqual(yos.uhdBounds, [-119.9, 37.5, -119.2, 38.18]);
  assert.deepEqual(yos.uhdBoxes, [[-119.9, 37.5, -119.2, 38.18]]);
  assert.equal(yos.sources?.terrainLidar, 'tiles/terrain-lidar/{z}/{x}/{y}.webp');

  const pnw = entries.find((e) => e.id === 'nosignal_terrain_uhd_pnw_cascades_olympics')!;
  assert.equal(pnw.uhdBoxes?.length, 2);
  assert.equal(pnw.uhdLidarMaxZoom, 16);
});

test('Multi-ZIM z16-z17 UHD overrides base z15, skips inter-box gaps, and drives live UHD badge', async () => {
  const yosLon = -119.58;
  const yosLat = 37.74;
  const flatLon = -119.35;
  const flatLat = 37.65;

  const yosZ17 = lonLatToTile(yosLon, yosLat, 17);
  const yosZ15 = lonLatToTile(yosLon, yosLat, 15);
  const flatZ15 = lonLatToTile(flatLon, flatLat, 15);

  const pnwBox1Lon = -123.7;
  const pnwBox1Lat = 47.8;
  const pnwGapLon = -122.7; // Puget Sound gap between Olympic box and Cascades box
  const pnwGapLat = 47.8;
  const pnwBox1Z16 = lonLatToTile(pnwBox1Lon, pnwBox1Lat, 16);
  const pnwBox1Z15 = lonLatToTile(pnwBox1Lon, pnwBox1Lat, 15);
  const pnwGapZ16 = lonLatToTile(pnwGapLon, pnwGapLat, 16);
  const pnwGapZ15 = lonLatToTile(pnwGapLon, pnwGapLat, 15);

  const tiles = new Map<string, number>([
    // Base state CA z15
    [`http://127.0.0.1:8092/content/us_ca/tiles/terrain-lidar/15/${yosZ15.x}/${yosZ15.y}.webp`, 1800.0],
    [`http://127.0.0.1:8092/content/us_ca/tiles/terrain-lidar/15/${flatZ15.x}/${flatZ15.y}.webp`, 1450.0],
    // Yosemite UHD z17 (overrides z15 at yosLon/yosLat; absent at flatLon/flatLat -> fallback to z15)
    [`http://127.0.0.1:8092/content/uhd_yosemite/tiles/terrain-lidar/17/${yosZ17.x}/${yosZ17.y}.webp`, 2450.0],
    // Base state WA z15
    [`http://127.0.0.1:8092/content/us_wa/tiles/terrain-lidar/15/${pnwBox1Z15.x}/${pnwBox1Z15.y}.webp`, 900.0],
    [`http://127.0.0.1:8092/content/us_wa/tiles/terrain-lidar/15/${pnwGapZ15.x}/${pnwGapZ15.y}.webp`, 12.0],
    // PNW multi-box UHD z16 (inside Olympic box)
    [`http://127.0.0.1:8092/content/uhd_pnw/tiles/terrain-lidar/16/${pnwBox1Z16.x}/${pnwBox1Z16.y}.webp`, 1320.0],
    // Even if a bogus tile existed at gap coord in UHD, multi-box filter MUST skip it!
    [`http://127.0.0.1:8092/content/uhd_pnw/tiles/terrain-lidar/16/${pnwGapZ16.x}/${pnwGapZ16.y}.webp`, 9999.0],
  ]);
  installMockImagePipeline(tiles);

  registerTerrainArchives([
    {
      baseUrl: 'http://127.0.0.1:8092/content/us_ca/',
      bounds: [-124.5, 32.5, -114.1, 42.1],
      lidarMinZoom: 14,
      lidarMaxZoom: 15,
      baseMaxZoom: 13,
      minZoom: 8,
    },
    {
      baseUrl: 'http://127.0.0.1:8092/content/uhd_yosemite/',
      bounds: [-119.9, 37.5, -119.2, 38.18],
      uhdBounds: [-119.9, 37.5, -119.2, 38.18],
      uhdBoxes: [[-119.9, 37.5, -119.2, 38.18]],
      lidarMinZoom: 16,
      lidarMaxZoom: 17,
      uhdLidarMaxZoom: 17,
      baseMaxZoom: 15,
      minZoom: 16,
    },
    {
      baseUrl: 'http://127.0.0.1:8092/content/us_wa/',
      bounds: [-124.8, 45.5, -116.9, 49.0],
      lidarMinZoom: 14,
      lidarMaxZoom: 15,
      baseMaxZoom: 13,
      minZoom: 8,
    },
    {
      baseUrl: 'http://127.0.0.1:8092/content/uhd_pnw/',
      bounds: [-124.75, 45.8, -120.2, 49.0],
      uhdBounds: [-124.75, 45.8, -120.2, 49.0],
      uhdBoxes: [
        [-124.75, 47.4, -123.0, 48.2],
        [-122.4, 45.8, -120.2, 49.0],
      ],
      lidarMinZoom: 16,
      lidarMaxZoom: 16,
      uhdLidarMaxZoom: 16,
      baseMaxZoom: 15,
      minZoom: 16,
    },
  ]);

  // 1. Inside Yosemite UHD at z17 -> resolves z17 UHD (2450m overrides 1800m base)
  const composedYos = await resolveComposedElevationGrid(17, yosZ17.x, yosZ17.y, '1m');
  assert.ok(composedYos);
  assert.equal(composedYos.tileZoom, 17);
  assert.ok(Math.abs(composedYos.grid[128 * 256 + 128] - 2450.0) < 0.2);

  // 2. sampleElevationSync uses cached z17 UHD tile
  const syncSample = sampleElevationSync(yosLon, yosLat, '1m');
  assert.ok(syncSample.elevM !== null && Math.abs(syncSample.elevM - 2450.0) < 0.2);

  // 3. sampleElevationAndSlope at slope-omitted UHD tile falls back to base state z15 (1450m)
  const fallbackSample = await sampleElevationAndSlope(flatLon, flatLat, '1m', 17);
  assert.equal(fallbackSample.tileZoom, 15);
  assert.ok(fallbackSample.elevM !== null && Math.abs(fallbackSample.elevM - 1450.0) < 0.2);

  // 4. collectElevationPatchForBounds resolves z17 UHD elevation patch
  const patch = await collectElevationPatchForBounds(
    [yosLon - 0.0005, yosLat - 0.0005, yosLon + 0.0005, yosLat + 0.0005],
    '1m',
    17,
    64,
  );
  assert.equal(patch.tileZoom, 17);
  assert.ok(Math.abs(patch.grid[32 * 64 + 32] - 2450.0) < 0.2);

  // 5. Multi-box PNW: inside Olympic box hits z16 UHD (1320m); Puget Sound gap skips UHD and uses base WA z15 (12m)
  const pnwIn = await resolveComposedElevationGrid(16, pnwBox1Z16.x, pnwBox1Z16.y, '1m');
  assert.ok(pnwIn);
  assert.equal(pnwIn.tileZoom, 16);
  assert.ok(Math.abs(pnwIn.grid[128 * 256 + 128] - 1320.0) < 0.2);

  const pnwGap = await resolveComposedElevationGrid(16, pnwGapZ16.x, pnwGapZ16.y, '1m');
  assert.ok(pnwGap);
  assert.equal(pnwGap.tileZoom, 15);
  assert.ok(Math.abs(pnwGap.grid[128 * 256 + 128] - 12.0) < 0.2);

  // 6. Live UHD status badge states
  const stZ17 = getActiveTerrainUhdStatusAt(yosLon, yosLat, 17.2, '1m');
  assert.equal(stZ17.active, true);
  assert.equal(stZ17.label, '1m UHD · z17');
  assert.equal(stZ17.tier, 'uhd17');

  const stZ16 = getActiveTerrainUhdStatusAt(pnwBox1Lon, pnwBox1Lat, 16.4, '1m');
  assert.equal(stZ16.active, true);
  assert.equal(stZ16.label, '1m UHD · z16');
  assert.equal(stZ16.tier, 'uhd16');

  const stGap = getActiveTerrainUhdStatusAt(pnwGapLon, pnwGapLat, 16.8, '1m');
  assert.equal(stGap.hasUhd, false);
  assert.equal(stGap.active, false);
  assert.equal(stGap.label, '1m Base · z15');

  const st30m = getActiveTerrainUhdStatusAt(yosLon, yosLat, 17.2, '30m');
  assert.equal(st30m.tier, 'baseline30m');
  assert.equal(st30m.label, '30m Baseline');
});

test('2D Topo contours lift maxzoom clamp to z17 with z16-z17 thresholds', () => {
  ensureTopoContourDemSource(17, true);
  const url = buildContourTileUrl(
    { units: 'ft', density: 'fine', smoothLidar: true, maxDemZoom: 17 },
    1,
  );
  const payload = JSON.parse(
    decodeURIComponent(url.replace(/^contour:\/\//, '').split('?')[0]),
  ) as {
    maxzoom: number;
    thresholds: Record<string, [number, number]>;
  };
  assert.equal(payload.maxzoom, 17);
  assert.deepEqual(payload.thresholds['16'], [10, 50]);
  assert.deepEqual(payload.thresholds['17'], [5, 25]);
});

test('selectPrimaryTerrainArchive prefers base terrain over alphabetically earlier UHD overlays and classifies pois/marine-bathy-uhd', async () => {
  const catalogPayload = {
    packs: [
      {
        filename: 'nosignal_terrain_uhd_ca_yosemite.zim',
        title: 'UHD 1m: Yosemite NP',
        content_base: '/content/nosignal_terrain_uhd_ca_yosemite/',
        data_only: true,
      },
      {
        filename: 'terrazim_us-ca-yosemite.zim',
        title: 'Yosemite Base Terrain',
        content_base: '/content/terrazim_us-ca-yosemite/',
        data_only: true,
      },
      {
        filename: 'nosignal_pois_us_ca.zim',
        title: 'California POIs',
        content_base: '/content/nosignal_pois_us_ca/',
        data_only: true,
      },
      {
        filename: 'nosignal_marine_bathy_uhd_us_se.zim',
        title: 'SE Bathy UHD',
        content_base: '/content/nosignal_marine_bathy_uhd_us_se/',
        data_only: true,
      },
    ],
  };

  const configs: Record<string, Record<string, unknown>> = {
    'http://127.0.0.1:8092/content/nosignal_terrain_uhd_ca_yosemite/map-config.json': {
      schema: 'terrazim.map-config.v1',
      layerType: 'terrain-uhd',
      layerKind: 'terrazim',
      tier: 'terrain-uhd',
      dataOnly: true,
      bounds: [-119.9, 37.5, -119.2, 38.18],
      minZoom: 16,
      maxZoom: 17,
      lidarMinZoom: 16,
      lidarMaxZoom: 17,
      uhdLidarMaxZoom: 17,
      sources: { terrainLidar: 'tiles/terrain-lidar/{z}/{x}/{y}.webp' },
    },
    'http://127.0.0.1:8092/content/terrazim_us-ca-yosemite/map-config.json': {
      schema: 'terrazim.map-config.v1',
      layerKind: 'terrazim',
      dataOnly: true,
      bounds: [-119.9, 37.5, -119.2, 38.18],
      minZoom: 8,
      maxZoom: 15,
      terrainMaxZoom: 13,
      lidarMinZoom: 14,
      lidarMaxZoom: 15,
      sources: {
        terrainBase: 'tiles/terrain-base/{z}/{x}/{y}.webp',
        terrainLidar: 'tiles/terrain-lidar/{z}/{x}/{y}.webp',
      },
    },
    'http://127.0.0.1:8092/content/nosignal_pois_us_ca/map-config.json': {
      schema: 'terrazim.pois-config.v1',
      layerKind: 'pois',
      dataOnly: true,
      bounds: [-124.5, 32.5, -114.1, 42.1],
      minZoom: 8,
      maxZoom: 16,
      sources: { pois: 'tiles/pois/{z}/{x}/{y}.pbf' },
    },
    'http://127.0.0.1:8092/content/nosignal_marine_bathy_uhd_us_se/map-config.json': {
      schema: 'marinezim.map-config.v1',
      dataOnly: true,
      bounds: [-82.7, 24.4, -80.2, 27.7],
      s102MinZoom: 16,
      s102MaxZoom: 17,
      hasS102: true,
      sources: { terrainS102: 'terrain-s102/{z}/{x}/{y}.webp' },
    },
  };

  (globalThis as Record<string, unknown>).window = {
    location: {
      origin: 'http://127.0.0.1:8092',
      href: 'http://127.0.0.1:8092/content/openmapzim_viewer/index.html',
    },
  };
  (globalThis as Record<string, unknown>).fetch = async (input: string | URL) => {
    const url = String(input);
    if (url.endsWith('/api/catalog.json')) {
      return new Response(JSON.stringify(catalogPayload), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (configs[url]) {
      return new Response(JSON.stringify(configs[url]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response('not found', { status: 404 });
  };

  const composer = new CatalogComposer('http://127.0.0.1:8092/content/openmapzim_viewer/index.html');
  const entries = await composer.discover(['/api/catalog.json']);

  const poisEntry = entries.find((e) => e.id === 'nosignal_pois_us_ca')!;
  assert.equal(poisEntry.layerKind, 'pois');

  const marineUhdEntry = entries.find((e) => e.id === 'nosignal_marine_bathy_uhd_us_se')!;
  assert.equal(marineUhdEntry.layerKind, 'marine-s102-uhd');

  // Primary terrain must select base terrain (minZoom 8), not alphabetically earlier UHD overlay (minZoom 16)
  const primary = composer.selectPrimaryTerrainArchive();
  assert.ok(primary);
  assert.equal(primary.entry.id, 'terrazim_us-ca-yosemite');
  assert.equal(primary.entry.minZoom, 8);
});

test('CatalogComposer classifies routing, addresses, osm-*, generator streetzim, and multi-state nosignal_streets packs', async () => {
  assert.equal(classifyLayerKind({ layerKind: 'routing' }), 'routing');
  assert.equal(classifyLayerKind({ layerKind: 'addresses' }), 'addresses');
  assert.equal(classifyLayerKind({ layerKind: 'streets', filename: 'nosignal_streets_us_ut_2026-12.zim' }), 'streetzim');
  assert.equal(classifyLayerKind({ filename: 'nosignal_routing_us_highways_2026-12.zim' }), 'routing');
  assert.equal(classifyLayerKind({ filename: 'nosignal_addresses_us_ut_2026-12.zim' }), 'addresses');
  assert.equal(classifyLayerKind({ id: 'osm-united-states-2026-11-05' }), 'routing');
  assert.equal(
    classifyLayerKind({ id: 'osm-united-states-2026-11-05', sources: { vector: 'tiles/{z}/{x}/{y}.pbf' } }),
    'streetzim',
  );
  assert.equal(isRoutingCapablePack({ layerKind: 'routing' }), true);
  assert.equal(isRoutingCapablePack({ hasRouting: true }), true);
  assert.equal(isRoutingCapablePack({ generator: 'streetzim 0.4.2' }), true);
  assert.equal(isRoutingCapablePack({ filename: 'osm-united-states-2026-11-05.zim' }), true);
  assert.equal(isRoutingCapablePack({ layerKind: 'addresses', filename: 'nosignal_addresses_us_ut_2026-12.zim' }), false);

  const catalogPayload = {
    schema: 'terrazim.catalog.v1',
    packs: [
      {
        filename: 'terrazim_us-ut-zion.zim',
        title: 'Zion 1m LiDAR',
        content_base: '/content/terrazim_us-ut-zion/',
        layer_kind: 'terrazim',
      },
      {
        filename: 'nosignal_streets_us_ut_2026-12.zim',
        title: 'Utah Streets',
        content_base: '/content/nosignal_streets_us_ut_2026-12/',
        layer_kind: 'streets',
      },
      {
        filename: 'nosignal_streets_us_nv_2026-12.zim',
        title: 'Nevada Streets',
        content_base: '/content/nosignal_streets_us_nv_2026-12/',
        layer_kind: 'streets',
      },
      {
        filename: 'nosignal_routing_us_ut_2026-12.zim',
        title: 'Utah Routing',
        content_base: '/content/nosignal_routing_us_ut_2026-12/',
        layer_kind: 'routing',
      },
      {
        filename: 'nosignal_addresses_us_ut_2026-12.zim',
        title: 'Utah Addresses',
        content_base: '/content/nosignal_addresses_us_ut_2026-12/',
        layer_kind: 'addresses',
      },
      {
        filename: 'osm-united-states-2026-11-05.zim',
        title: 'OSM United States Monolith',
        content_base: '/content/osm-united-states-2026-11-05/',
      },
      {
        filename: 'streetzim_custom_gen.zim',
        title: 'Custom Generator StreetZIM',
        content_base: '/content/streetzim_custom_gen/',
      },
    ],
  };

  const configs: Record<string, unknown> = {
    'http://127.0.0.1:8092/content/terrazim_us-ut-zion/map-config.json': {
      schema: 'terrazim.map-config.v1',
      layerKind: 'terrazim',
      bounds: [-113.02, 37.18, -112.88, 37.31],
      minZoom: 8,
      maxZoom: 15,
      sources: { terrainBase: 'tiles/terrain-base/{z}/{x}/{y}.webp' },
    },
    'http://127.0.0.1:8092/content/nosignal_streets_us_ut_2026-12/map-config.json': {
      schema: 'streetzim.map-config.v1',
      layerKind: 'streets',
      region: 'us_ut',
      bounds: [-114.05, 37.0, -109.04, 42.0],
      minZoom: 0,
      maxZoom: 14,
      sources: { vector: 'tiles/{z}/{x}/{y}.pbf' },
    },
    'http://127.0.0.1:8092/content/nosignal_streets_us_nv_2026-12/map-config.json': {
      schema: 'streetzim.map-config.v1',
      layerKind: 'streets',
      region: 'us_nv',
      bounds: [-120.0, 35.0, -114.04, 42.0],
      minZoom: 0,
      maxZoom: 14,
      sources: { vector: 'tiles/{z}/{x}/{y}.pbf' },
    },
    'http://127.0.0.1:8092/content/nosignal_routing_us_ut_2026-12/map-config.json': {
      schema: 'nosignal.routing-config.v1',
      layerKind: 'routing',
      project: 'routing',
      region: 'us_ut',
      bounds: [-114.05, 37.0, -109.04, 42.0],
      hasRouting: true,
      routingModes: ['drive', 'walk', 'bike'],
    },
    'http://127.0.0.1:8092/content/nosignal_addresses_us_ut_2026-12/map-config.json': {
      schema: 'nosignal.addresses-config.v1',
      layerKind: 'addresses',
      project: 'addresses',
      region: 'us_ut',
      bounds: [-114.05, 37.0, -109.04, 42.0],
    },
    'http://127.0.0.1:8092/content/streetzim_custom_gen/map-config.json': {
      generator: 'streetzim 0.9.1',
      sources: { vector: 'tiles/{z}/{x}/{y}.pbf' },
    },
  };

  (globalThis as Record<string, unknown>).window = {
    location: {
      origin: 'http://127.0.0.1:8092',
      href: 'http://127.0.0.1:8092/content/openmapzim_viewer/index.html',
    },
  };
  (globalThis as Record<string, unknown>).fetch = async (input: string | URL) => {
    const url = String(input);
    if (url.endsWith('/api/catalog.json')) {
      return new Response(JSON.stringify(catalogPayload), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (configs[url]) {
      return new Response(JSON.stringify(configs[url]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response('not found', { status: 404 });
  };

  const composer = new CatalogComposer('http://127.0.0.1:8092/content/openmapzim_viewer/index.html');
  await composer.discover(['/api/catalog.json']);

  const streets = composer.getEntriesByKind('streetzim').map((e) => e.id).sort();
  assert.deepEqual(streets, [
    'nosignal_streets_us_nv_2026-12',
    'nosignal_streets_us_ut_2026-12',
    'streetzim_custom_gen',
  ]);

  const routingIds = composer.getRoutingEntries().map((e) => e.id).sort();
  assert.deepEqual(routingIds, [
    'nosignal_routing_us_ut_2026-12',
    'osm-united-states-2026-11-05',
    'streetzim_custom_gen',
  ]);
  const utRouting = composer.getRoutingEntries().find((e) => e.id === 'nosignal_routing_us_ut_2026-12')!;
  assert.deepEqual(utRouting.routingModes, ['drive', 'walk', 'bike']);

  const addrIds = composer.getAddressEntries().map((e) => e.id);
  assert.deepEqual(addrIds, ['nosignal_addresses_us_ut_2026-12']);

  // Routing/addresses/osm-* must NOT hijack primary terrain archive selection
  const primary = composer.selectPrimaryTerrainArchive();
  assert.equal(primary?.entry.id, 'terrazim_us-ut-zion');
});

test('attachStreetZimVectorSource mounts multiple state vector sources with independent bounds and layer IDs', () => {
  const sources = new Map<string, Record<string, unknown>>();
  const layers = new Map<string, Record<string, unknown>>();
  const fakeMap = {
    getSource: (id: string) => sources.get(id),
    addSource: (id: string, spec: Record<string, unknown>) => {
      sources.set(id, spec);
    },
    getLayer: (id: string) => layers.get(id),
    addLayer: (spec: Record<string, unknown>) => {
      layers.set(String(spec.id), spec);
    },
  };

  const ut = attachStreetZimVectorSource(
    fakeMap as never,
    'http://127.0.0.1:8092/content/nosignal_streets_us_ut_2026-12/tiles/{z}/{x}/{y}.pbf',
    {
      sourceId: STREETZIM_MVT_SOURCE_ID,
      layerPrefix: 'streetzim',
      bounds: [-114.05, 37.0, -109.04, 42.0],
      minzoom: 0,
      maxzoom: 14,
    },
  );
  const nv = attachStreetZimVectorSource(
    fakeMap as never,
    'http://127.0.0.1:8092/content/nosignal_streets_us_nv_2026-12/tiles/{z}/{x}/{y}.pbf',
    {
      sourceId: `${STREETZIM_MVT_SOURCE_ID}-nosignal_streets_us_nv_2026-12`,
      layerPrefix: 'streetzim-nosignal_streets_us_nv_2026-12',
      bounds: [-120.0, 35.0, -114.04, 42.0],
      minzoom: 0,
      maxzoom: 14,
    },
  );

  assert.ok(ut && nv);
  assert.equal(sources.size, 2);
  assert.deepEqual(sources.get(ut.sourceId)?.bounds, [-114.05, 37.0, -109.04, 42.0]);
  assert.deepEqual(sources.get(nv.sourceId)?.bounds, [-120.0, 35.0, -114.04, 42.0]);
  assert.equal(ut.layerIds.length, 6);
  assert.equal(nv.layerIds.length, 6);
  const overlap = ut.layerIds.filter((id) => nv.layerIds.includes(id));
  assert.deepEqual(overlap, []);
});

test('CatalogComposer rescues misclassified slice_nosignal_* imagery/trails/pois/streets packs from generic terrazim tag', async () => {
  const flCatalog = {
    schema: 'terrazim.catalog.v1',
    packs: [
      { id: 'slice_nosignal_imagery_us_fl_z13_2026-12', filename: 'slice_nosignal_imagery_us_fl_z13_2026-12.zim', title: 'Florida · Satellite & Aerial Imagery', project: 'terrazim', layer_kind: 'terrazim', content_base: '/content/slice_nosignal_imagery_us_fl_z13_2026-12/' },
      { id: 'slice_nosignal_pois_core_us_fl_2026-12', filename: 'slice_nosignal_pois_core_us_fl_2026-12.zim', title: 'NoSignal POIs (CORE): us-fl', project: 'terrazim', layer_kind: 'terrazim', content_base: '/content/slice_nosignal_pois_core_us_fl_2026-12/' },
      { id: 'slice_nosignal_pois_osm_us_fl_2026-12', filename: 'slice_nosignal_pois_osm_us_fl_2026-12.zim', title: 'NoSignal POIs (OSM): us-fl', project: 'terrazim', layer_kind: 'terrazim', content_base: '/content/slice_nosignal_pois_osm_us_fl_2026-12/' },
      { id: 'slice_nosignal_trails_fed_us_fl_2026-12', filename: 'slice_nosignal_trails_fed_us_fl_2026-12.zim', title: 'Florida · Trails & Fire Roads', project: 'terrazim', layer_kind: 'terrazim', content_base: '/content/slice_nosignal_trails_fed_us_fl_2026-12/' },
      { id: 'slice_nosignal_trails_osm_us_fl_2026-12', filename: 'slice_nosignal_trails_osm_us_fl_2026-12.zim', title: 'Florida · OSM Trails', project: 'terrazim', layer_kind: 'terrazim', content_base: '/content/slice_nosignal_trails_osm_us_fl_2026-12/' },
      { id: 'slice_nosignal_streets_us_fl_2026-12', filename: 'slice_nosignal_streets_us_fl_2026-12.zim', title: 'OSM Streets & Waterways — Florida', project: 'terrazim', layer_kind: 'terrazim', content_base: '/content/slice_nosignal_streets_us_fl_2026-12/' },
      { id: 'slice_terrazim_us_fl', filename: 'slice_terrazim_us_fl.zim', title: 'Florida', project: 'terrazim', layer_kind: 'terrazim', content_base: '/content/slice_terrazim_us_fl/' },
    ],
  };
  (globalThis as Record<string, unknown>).window = {
    location: { origin: 'http://127.0.0.1:8094', href: 'http://127.0.0.1:8094/content/openmapzim_viewer/index.html' },
  };
  (globalThis as Record<string, unknown>).fetch = async (input: string | URL) => {
    const url = String(input);
    if (url.endsWith('/api/catalog.json')) {
      return new Response(JSON.stringify(flCatalog), { status: 200, headers: { 'content-type': 'application/json' } });
    }
    if (url.endsWith('/map-config.json')) {
      return new Response(JSON.stringify({ schema: 'openmapzim.map-config.v1', bounds: [-87.63, 24.5, -80.03, 31.0], tileCount: 77 }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    return new Response('not found', { status: 404 });
  };
  const composer = new CatalogComposer('http://127.0.0.1:8094/content/openmapzim_viewer/index.html');
  await composer.discover(['/api/catalog.json']);
  assert.deepEqual(composer.getEntriesByKind('imagery').map((e) => e.id), ['slice_nosignal_imagery_us_fl_z13_2026-12']);
  assert.equal(composer.getEntriesByKind('imagery')[0].sources?.imagery, 'tiles/imagery/{z}/{x}/{y}.webp');
  assert.equal(composer.getEntriesByKind('imagery')[0].maxZoom, 13);
  assert.deepEqual(composer.getEntriesByKind('pois').map((e) => e.id).sort(), [
    'slice_nosignal_pois_core_us_fl_2026-12',
    'slice_nosignal_pois_osm_us_fl_2026-12',
  ]);
  assert.deepEqual(composer.getEntriesByKind('trails').map((e) => e.id).sort(), [
    'slice_nosignal_trails_fed_us_fl_2026-12',
    'slice_nosignal_trails_osm_us_fl_2026-12',
  ]);
  assert.deepEqual(composer.getEntriesByKind('streetzim').map((e) => e.id), ['slice_nosignal_streets_us_fl_2026-12']);
  assert.deepEqual(composer.getEntriesByKind('terrazim').map((e) => e.id), ['slice_terrazim_us_fl']);
});

test('TrailsZimBridge prefers MVT vector tiles and never fetches 460MB statewide trails_roads.geojson', async () => {
  const requested: string[] = [];
  (globalThis as Record<string, unknown>).window = {
    location: {
      origin: 'http://127.0.0.1:8094',
      href: 'http://127.0.0.1:8094/content/openmapzim_viewer/index.html',
      protocol: 'http:',
      pathname: '/content/openmapzim_viewer/index.html',
      search: '',
    },
  };
  (globalThis as Record<string, unknown>).fetch = async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    requested.push(`${method} ${url}`);
    if (url.endsWith('/map-config.json')) {
      return new Response(
        JSON.stringify({
          schema: 'terrazim.trails-config.v1',
          title: 'Florida · OSM Trails',
          bounds: [-87.63, 24.5, -80.03, 31.0],
          counts: { hiking_trails: 512000, fire_roads: 140000, highways: 126291 },
          sources: {
            tiles: 'tiles/{z}/{x}/{y}.pbf',
            trails: 'data/trails_roads.geojson',
            trailsGraph: 'data/trails_graph.json',
          },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } },
      );
    }
    if (url.endsWith('/data/trails_graph.json') && method === 'HEAD') {
      return new Response(null, { status: 200, headers: { 'content-length': String(180 * 1024 * 1024) } });
    }
    throw new Error(`Unexpected fetch (OOM hazard!): ${method} ${url}`);
  };

  const bridge = new TrailsZimBridge('http://127.0.0.1:8094/content/openmapzim_viewer/');
  const st = await bridge.init({
    siblingConfigUrl: '/content/nosignal_trails_osm_us_fl_2026-12/map-config.json',
    skipSpeculativeProbes: true,
  });

  assert.equal(st.loaded, true);
  assert.equal(
    st.mvtTileUrl,
    'http://127.0.0.1:8094/content/nosignal_trails_osm_us_fl_2026-12/tiles/{z}/{x}/{y}.pbf',
  );
  assert.equal(st.featureCount, 778291);
  assert.equal(bridge.getGeoJson().features.length, 0);
  assert.equal(requested.some((r) => r.includes('trails_roads.geojson')), false);
});

test('TrailsZimBridge guards oversized >15MB GeoJSON-only trails_roads.geojson via Content-Length abort (zero HEAD 501s)', async () => {
  const requested: string[] = [];
  let aborted = false;
  (globalThis as Record<string, unknown>).window = {
    location: {
      origin: 'http://127.0.0.1:8094',
      href: 'http://127.0.0.1:8094/content/openmapzim_viewer/index.html',
      protocol: 'http:',
      pathname: '/content/openmapzim_viewer/index.html',
      search: '',
    },
  };
  (globalThis as Record<string, unknown>).fetch = async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    requested.push(`${method} ${url}`);
    if (method === 'HEAD') {
      throw new Error('Must NOT issue HEAD requests (causes 501 console errors on static servers)');
    }
    if (url.endsWith('/map-config.json')) {
      return new Response(
        JSON.stringify({
          schema: 'terrazim.trails-config.v1',
          title: 'Oversized Legacy Trails',
          sources: { trails: 'data/trails_roads.geojson' },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } },
      );
    }
    if (url.endsWith('/data/trails_roads.geojson')) {
      init?.signal?.addEventListener('abort', () => {
        aborted = true;
      });
      return new Response('{"type":"FeatureCollection","features":[]}', {
        status: 200,
        headers: { 'content-length': '460253492', 'content-type': 'application/json' },
      });
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  const bridge = new TrailsZimBridge('http://127.0.0.1:8094/content/openmapzim_viewer/');
  const st = await bridge.init({
    siblingConfigUrl: '/content/oversized_trails/map-config.json',
    skipSpeculativeProbes: true,
  });

  assert.equal(st.loaded, false);
  assert.equal(aborted, true);
  assert.equal(requested.some((r) => r.startsWith('HEAD ')), false);
});
