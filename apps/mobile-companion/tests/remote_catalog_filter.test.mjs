import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appRoot = path.resolve(__dirname, '..');

async function loadModules() {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'nsm-remote-catalog-'));
  await build({
    entryPoints: [
      path.join(appRoot, 'src/remote_catalog_filter.ts'),
      path.join(appRoot, 'src/layer_store_catalog.ts'),
      path.join(appRoot, 'src/origin_catalog.ts'),
    ],
    outdir: outDir,
    outExtension: { '.js': '.mjs' },
    bundle: true,
    format: 'esm',
    platform: 'neutral',
    target: 'es2022',
    plugins: [
      {
        name: 'stub-capacitor',
        setup(b) {
          b.onResolve({ filter: /^@capacitor\// }, (args) => ({
            path: args.path,
            namespace: 'stub-cap',
          }));
          b.onLoad({ filter: /.*/, namespace: 'stub-cap' }, () => ({
            contents: `
              export const Capacitor = { isNativePlatform: () => false, getPlatform: () => 'web' };
              export const registerPlugin = () => ({});
            `,
            loader: 'js',
          }));
        },
      },
    ],
    logLevel: 'silent',
  });

  const filterMod = await import(pathToFileURL(path.join(outDir, 'remote_catalog_filter.mjs')).href);
  const storeMod = await import(pathToFileURL(path.join(outDir, 'layer_store_catalog.mjs')).href);
  const originMod = await import(pathToFileURL(path.join(outDir, 'origin_catalog.mjs')).href);
  return {
    filterMod,
    storeMod,
    originMod,
    cleanup: () => fs.rmSync(outDir, { recursive: true, force: true }),
  };
}

const loaded = await loadModules();
test.after(() => loaded.cleanup());

const US_STATES = [
  'ak', 'al', 'ar', 'az', 'ca', 'co', 'ct', 'dc', 'de', 'fl',
  'ga', 'hi', 'ia', 'id', 'il', 'in', 'ks', 'ky', 'la', 'ma',
  'md', 'me', 'mi', 'mn', 'mo', 'ms', 'mt', 'nc', 'nd', 'ne',
  'nh', 'nj', 'nm', 'nv', 'ny', 'oh', 'ok', 'or', 'pa', 'ri',
  'sc', 'sd', 'tn', 'tx', 'ut', 'va', 'vt', 'wa', 'wi', 'wv', 'wy',
];

const UT_BOUNDS = [-114.053, 36.9979, -109.0411, 42.0016];
const ZION_BBOX = [-113.22, 37.14, -112.82, 37.50];
const ZION_FOCUS = [-113.0263, 37.2982];

function stateBounds(st, idx) {
  if (st === 'ut') return UT_BOUNDS;
  const lon = -104 + (idx % 10) * 3.5;
  const lat = 25 + Math.floor(idx / 10) * 3.5;
  return [lon, lat, lon + 3.0, lat + 3.0];
}

/**
 * Builds a realistic 655-pack R2 `catalog.json` fixture matching the live schema:
 * 112 pois, 105 trails, 56 imagery, 56 landcover, 56 terrain, 52 routing (51 states + us_highways),
 * 51 addresses, 51 streets (raw `project: "streets"`), 49 lands (`layer_kind: "boundaries"`),
 * 27 terrain-uhd, 18 marinezim, 10 marine-uhd, 5 knowledge, 3 ham, 3 viewer, 1 basemap = 655.
 */
function build655PackR2Fixture() {
  const packs = [];
  const add = (p) => packs.push({ id: p.filename.replace(/\.zim$/, ''), url: `https://packs.nosignalmaps.com/${p.filename}`, ...p });

  // 1 basemap
  add({
    filename: 'openmapzim_world_base.zim',
    title: 'Global World Base Map',
    region: 'world',
    project: 'basemap',
    layerKind: 'basemap',
    bounds: [-180, -85.0511, 180, 85.0511],
    sizeBytes: 12_500_000,
    sliceable: true,
  });

  // 51 US states + 5 extra regions = 56 each for terrain, imagery, landcover, pois_core, pois_osm
  const extra5 = ['ca_ab', 'ca_bc', 'ca_on', 'ca_qc', 'ca_mb'];
  const regions56 = [...US_STATES.map((s) => `us_${s}`), ...extra5];
  regions56.forEach((reg, idx) => {
    const st = reg.startsWith('us_') ? reg.slice(3) : '';
    const b = st ? stateBounds(st, idx) : [-120 + idx * 0.2, 49, -110 + idx * 0.2, 58];
    add({
      filename: `terrazim_${reg}.zim`,
      title: `3D Terrain ${reg.toUpperCase()}`,
      region: reg,
      project: 'terrain',
      layerKind: 'terrazim',
      bounds: b,
      sizeBytes: 620_000_000,
      sliceable: true,
    });
    add({
      filename: `nosignal_imagery_${reg}_z13_2026-12.zim`,
      title: `Imagery ${reg.toUpperCase()}`,
      region: reg,
      project: 'imagery',
      layerKind: 'imagery',
      bounds: b,
      sizeBytes: 910_000_000,
      sliceable: true,
    });
    add({
      filename: `nosignal_landcover_${reg}.zim`,
      title: `Land Cover ${reg.toUpperCase()}`,
      region: reg,
      project: 'landcover',
      layerKind: 'rf_clutter',
      bounds: b,
      sizeBytes: 28_000_000,
      sliceable: true,
    });
    add({
      filename: `nosignal_pois_core_${reg}_2026-12.zim`,
      title: `Core POIs ${reg.toUpperCase()}`,
      region: reg,
      project: 'pois',
      layerKind: 'pois',
      bounds: b,
      sizeBytes: 14_000_000,
      sliceable: true,
    });
    add({
      filename: `nosignal_pois_osm_${reg}_2026-12.zim`,
      title: `OSM POIs ${reg.toUpperCase()}`,
      region: reg,
      project: 'pois',
      layerKind: 'pois',
      bounds: b,
      sizeBytes: 11_000_000,
      sliceable: true,
    });
  });

  // 105 trails (49 fed + 56 osm)
  regions56.forEach((reg, idx) => {
    const st = reg.startsWith('us_') ? reg.slice(3) : '';
    const b = st ? stateBounds(st, idx) : [-120 + idx * 0.2, 49, -110 + idx * 0.2, 58];
    add({
      filename: `nosignal_trails_osm_${reg}_2026-12.zim`,
      title: `OSM Trails ${reg.toUpperCase()}`,
      region: reg,
      project: 'trails',
      layerKind: 'trails',
      bounds: b,
      sizeBytes: 34_000_000,
      sliceable: true,
    });
    if (idx < 49) {
      add({
        filename: `nosignal_trails_fed_${reg}_2026-12.zim`,
        title: `Federal Trails ${reg.toUpperCase()}`,
        region: reg,
        project: 'trails',
        layerKind: 'trails',
        bounds: b,
        sizeBytes: 29_000_000,
        sliceable: true,
      });
    }
  });

  // 51 streets (RAW R2 schema: project="streets"), 51 addresses, 51 state routing + 1 us_highways = 52 routing
  US_STATES.forEach((st, idx) => {
    const b = stateBounds(st, idx);
    add({
      filename: `nosignal_streets_us_${st}_2026-12.zim`,
      title: `US ${st.toUpperCase()} Streets & Waterways`,
      region: `us_${st}`,
      project: 'streets', // Raw R2 value!
      layerKind: 'streets',
      bounds: b,
      sizeBytes: 148_000_000,
      sliceable: true,
    });
    add({
      filename: `nosignal_routing_us_${st}_2026-12.zim`,
      title: `US ${st.toUpperCase()} Offline Road Routing`,
      region: `us_${st}`,
      project: 'routing',
      layerKind: 'routing',
      hasRouting: true,
      routingModes: ['drive', 'walk', 'bike'],
      bounds: b,
      sizeBytes: 80_944_050,
      sliceable: false,
    });
    add({
      filename: `nosignal_addresses_us_${st}_2026-12.zim`,
      title: `US ${st.toUpperCase()} Street Addresses`,
      region: `us_${st}`,
      project: 'addresses',
      layerKind: 'addresses',
      bounds: b,
      sizeBytes: 12_400_000,
      sliceable: false,
    });
  });

  add({
    filename: 'nosignal_routing_us_highways_2026-12.zim',
    title: 'US Highways Arterial Routing Backbone',
    region: 'us_highways',
    project: 'routing',
    layerKind: 'routing',
    hasRouting: true,
    routingModes: ['drive', 'walk', 'bike'],
    bounds: [-161.840931, 19.058111, -67.074243, 70.206516],
    sizeBytes: 132_209_135,
    sliceable: false,
  });

  // 49 lands (RAW R2 schema: project="lands", layerKind="boundaries")
  for (let i = 0; i < 49; i++) {
    const st = US_STATES[i];
    add({
      filename: `nosignal_lands_us_${st}.zim`,
      title: `Public Lands ${st.toUpperCase()}`,
      region: `us_${st}`,
      project: 'lands',
      layerKind: 'boundaries',
      bounds: stateBounds(st, i),
      sizeBytes: 18_000_000,
      sliceable: true,
    });
  }

  // 27 terrain-uhd
  for (let i = 0; i < 27; i++) {
    const isZion = i === 0;
    add({
      filename: isZion ? 'nosignal_terrain_uhd_ut_zion_bryce.zim' : `nosignal_terrain_uhd_park_${i}.zim`,
      title: isZion ? 'UHD 1m: Zion & Bryce' : `UHD 1m Park ${i}`,
      region: isZion ? 'ut_zion_bryce' : `park_${i}`,
      project: 'terrain-uhd',
      layerKind: 'terrain-uhd',
      bounds: isZion ? ZION_BBOX : [-122 + i * 0.5, 36, -121 + i * 0.5, 37],
      uhdCoverageBoxes: isZion ? [ZION_BBOX] : undefined,
      sizeBytes: 420_000_000,
      sliceable: true,
    });
  }

  // 18 marinezim + 10 marine-uhd
  for (let i = 0; i < 18; i++) {
    add({
      filename: i === 0 ? 'marinezim_us_se_fl_keys.zim' : `marinezim_region_${i}.zim`,
      title: i === 0 ? 'MarineZIM FL Keys' : `MarineZIM Region ${i}`,
      region: i === 0 ? 'us_se_fl_keys' : `marine_${i}`,
      project: i === 0 ? 'marine' : 'marinezim',
      layerKind: 'marinezim',
      bounds: i === 0 ? [-82.5, 24.2, -80.0, 25.8] : [-90 + i, 20, -88 + i, 22],
      sizeBytes: 160_000_000,
      sliceable: false,
    });
  }
  for (let i = 0; i < 10; i++) {
    add({
      filename: i === 0 ? 'marinezim_s102_uhd_us_se_fl_keys.zim' : `marinezim_s102_uhd_reg_${i}.zim`,
      title: i === 0 ? 'Marine S-102 UHD FL Keys' : `Marine S-102 UHD ${i}`,
      region: i === 0 ? 'us_se_fl_keys' : `s102_${i}`,
      project: 'marine-uhd',
      layerKind: 'marine-s102-uhd',
      bounds: i === 0 ? [-82.0, 24.3, -80.5, 25.2] : [-90 + i, 20, -89 + i, 21],
      uhdCoverageBoxes: i === 0 ? [[-82.0, 24.3, -80.5, 25.2]] : undefined,
      sizeBytes: 310_000_000,
      sliceable: true,
    });
  }

  // 5 knowledge (hidden from map catalog)
  for (let i = 0; i < 5; i++) {
    add({
      filename: `field-manual-vault_${i}.zim`,
      title: `Field Manual ${i}`,
      region: 'global',
      project: 'knowledge',
      layerKind: 'terrazim',
      sizeBytes: 250_000_000,
      sliceable: false,
    });
  }

  // 3 ham (including bounds-less ham_callsigns_na.zim)
  add({ filename: 'ham_callsigns_na.zim', title: 'HAM Callsigns NA', region: 'na', project: 'ham', layerKind: 'ham', sizeBytes: 18_000_000, sliceable: false });
  add({ filename: 'ham_live_na.zim', title: 'HAM Live Repeaters NA', region: 'na', project: 'ham', layerKind: 'ham', bounds: [-179.4, 14.0, -50.4, 74.7], sizeBytes: 9_000_000, sliceable: true });
  add({ filename: 'ham_static_na.zim', title: 'HAM Static Repeaters NA', region: 'na', project: 'ham', layerKind: 'ham', bounds: [-168.7, 14.0, -53.1, 69.8], sizeBytes: 7_500_000, sliceable: true });

  // 3 viewer / UI packs (bounds-less)
  add({ filename: 'nosignal_ui_drive.zim', title: 'Drive UI Pack', region: 'ui', project: 'viewer', layerKind: 'viewer', sizeBytes: 362_245, sliceable: false });
  add({ filename: 'nosignal_ui_topo.zim', title: 'Topo 2D UI Pack', region: 'ui', project: 'viewer', layerKind: 'viewer', sizeBytes: 387_000, sliceable: false });
  add({ filename: 'openmapzim_viewer.zim', title: 'Core Field Viewer', region: 'ui', project: 'viewer', layerKind: 'viewer', sizeBytes: 416_662, sliceable: false });

  assert.equal(packs.length, 655, `Fixture should have exactly 655 packs, got ${packs.length}`);
  return packs;
}

const FIXTURE_655 = build655PackR2Fixture();

test('normalizeRemoteCatalogProject normalizes R2 streets/lands/marine and preserves routing/addresses with layerKind fallback', () => {
  const { normalizeRemoteCatalogProject } = loaded.filterMod;

  assert.equal(normalizeRemoteCatalogProject('nosignal_streets_us_ut_2026-12.zim', 'streets', 'streets'), 'streetzim');
  assert.equal(normalizeRemoteCatalogProject('nosignal_routing_us_ut_2026-12.zim', 'routing', 'routing'), 'routing');
  assert.equal(normalizeRemoteCatalogProject('nosignal_addresses_us_ut_2026-12.zim', 'addresses', 'addresses'), 'addresses');
  assert.equal(normalizeRemoteCatalogProject('nosignal_lands_us_ut.zim', 'lands', 'boundaries'), 'boundaries');
  assert.equal(normalizeRemoteCatalogProject('marinezim_us_se_fl_keys.zim', 'marine', 'marinezim'), 'marinezim');
  assert.equal(normalizeRemoteCatalogProject('nosignal_landcover_us_ut.zim', 'landcover', 'rf_clutter'), 'landcover');
  assert.equal(normalizeRemoteCatalogProject('custom.zim', undefined, 'routing'), 'routing');
  assert.equal(normalizeRemoteCatalogProject('custom.zim', 'terrain', 'addresses'), 'addresses');
  assert.equal(normalizeRemoteCatalogProject('custom.zim', '', 'streets'), 'streetzim');
  assert.equal(normalizeRemoteCatalogProject('field-manual-vault_eng_2026-11.zim', 'knowledge', 'terrazim'), 'knowledge');
});

test('Bug A: selecting Routing + Addresses + Streets in Layer Store returns and auto-checks all matching packs including us_highways and R2 streets', () => {
  const { selectAreaDownloadPacks } = loaded.filterMod;

  const res = selectAreaDownloadPacks({
    packs: FIXTURE_655,
    targets: [{ bbox: ZION_BBOX, areaSqMi: 350 }],
    focusPoint: ZION_FOCUS,
    combinedBbox: ZION_BBOX,
    activeStoreLayerIds: new Set(['routing', 'addresses', 'streetzim']),
    desiredProjects: new Set(['routing', 'addresses', 'streetzim']),
    wantsTerrainUhd: false,
    wantsMarineUhd: false,
    isMarineProfile: false,
    packSupportsRangeSlice: (p) => Boolean(p.sliceable),
  });

  const filenames = res.sorted.map((p) => p.filename);
  assert.ok(filenames.includes('nosignal_routing_us_ut_2026-12.zim'), 'State routing pack included');
  assert.ok(filenames.includes('nosignal_routing_us_highways_2026-12.zim'), 'CONUS us_highways routing backbone included');
  assert.ok(filenames.includes('nosignal_addresses_us_ut_2026-12.zim'), 'State addresses pack included');
  assert.ok(filenames.includes('nosignal_streets_us_ut_2026-12.zim'), 'R2 project="streets" pack included as streetzim');

  // State routing sorts ahead of broad CONUS us_highways backbone
  assert.ok(
    filenames.indexOf('nosignal_routing_us_ut_2026-12.zim') <
      filenames.indexOf('nosignal_routing_us_highways_2026-12.zim'),
    'State routing pack must sort ahead of us_highways',
  );

  // All 4 must be auto-checked in Confirm Download!
  assert.ok(res.defaultChecked.has('nosignal_routing_us_ut_2026-12.zim'));
  assert.ok(res.defaultChecked.has('nosignal_routing_us_highways_2026-12.zim'));
  assert.ok(res.defaultChecked.has('nosignal_addresses_us_ut_2026-12.zim'));
  assert.ok(res.defaultChecked.has('nosignal_streets_us_ut_2026-12.zim'));
  assert.equal(res.tags.get('nosignal_routing_us_highways_2026-12.zim'), 'CONUS highway backbone');
});

test('Bug A audit: EVERY ONE of the 20 StoreLayerId cards in LAYER_STORE_CATALOG matches and auto-checks real packs (zero silently dropped)', () => {
  const { selectAreaDownloadPacks } = loaded.filterMod;
  const { LAYER_STORE_CATALOG } = loaded.storeMod;

  assert.equal(LAYER_STORE_CATALOG.length, 20);

  const FL_KEYS_BBOX = [-81.9, 24.4, -80.9, 25.0];
  const FL_KEYS_FOCUS = [-81.4, 24.7];

  const expectations = {
    basemap: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'openmapzim_world_base.zim' },
    terrain_base: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'terrazim_us_ut.zim' },
    terrain_lidar: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'terrazim_us_ut.zim' },
    terrain_uhd: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_terrain_uhd_ut_zion_bryce.zim' },
    trails_fed: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_trails_fed_us_ut_2026-12.zim' },
    trails_osm: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_trails_osm_us_ut_2026-12.zim' },
    pois_core: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_pois_core_us_ut_2026-12.zim' },
    pois_osm: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_pois_osm_us_ut_2026-12.zim' },
    streetzim: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_streets_us_ut_2026-12.zim' },
    routing: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_routing_us_ut_2026-12.zim' },
    addresses: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_addresses_us_ut_2026-12.zim' },
    imagery: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_imagery_us_ut_z13_2026-12.zim' },
    boundaries: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_lands_us_ut.zim' },
    landcover: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_landcover_us_ut.zim' },
    marine_charts: { bbox: FL_KEYS_BBOX, focus: FL_KEYS_FOCUS, expectFile: 'marinezim_us_se_fl_keys.zim', marine: true },
    marine_bathy: { bbox: FL_KEYS_BBOX, focus: FL_KEYS_FOCUS, expectFile: 'marinezim_us_se_fl_keys.zim', marine: true },
    marine_s102_uhd: { bbox: FL_KEYS_BBOX, focus: FL_KEYS_FOCUS, expectFile: 'marinezim_s102_uhd_us_se_fl_keys.zim', marine: true },
    ham: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'ham_callsigns_na.zim' },
    rf_clutter: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_landcover_us_ut.zim' },
    ui_pack: { bbox: ZION_BBOX, focus: ZION_FOCUS, expectFile: 'nosignal_ui_drive.zim' },
  };

  for (const desc of LAYER_STORE_CATALOG) {
    const exp = expectations[desc.id];
    assert.ok(exp, `Missing expectation for StoreLayerId '${desc.id}'`);
    const res = selectAreaDownloadPacks({
      packs: FIXTURE_655,
      targets: [{ bbox: exp.bbox, areaSqMi: 200 }],
      focusPoint: exp.focus,
      combinedBbox: exp.bbox,
      activeStoreLayerIds: new Set([desc.id]),
      desiredProjects: new Set(),
      wantsTerrainUhd: desc.id === 'terrain_uhd',
      wantsMarineUhd: desc.id === 'marine_s102_uhd',
      isMarineProfile: Boolean(exp.marine),
      packSupportsRangeSlice: (p) => Boolean(p.sliceable),
    });
    assert.ok(
      res.sorted.some((p) => p.filename === exp.expectFile),
      `Layer '${desc.id}' failed to include ${exp.expectFile}; got [${res.sorted.map((p) => p.filename).join(', ')}]`,
    );
    assert.ok(
      res.defaultChecked.has(exp.expectFile),
      `Layer '${desc.id}' failed to auto-check ${exp.expectFile}; checked=[${Array.from(res.defaultChecked).join(', ')}]`,
    );
  }
});

test('Bug B: filterAndPaginateRemoteCatalog over 655-pack R2 fixture surfaces all 52 routing packs, supports search, and paginates all 650 map packs', () => {
  const { filterAndPaginateRemoteCatalog, DEFAULT_CATALOG_PAGE_SIZE } = loaded.filterMod;

  // 1. Default "All" view hides 5 knowledge packs, counts every category accurately, and reports hasMore
  const allView = filterAndPaginateRemoteCatalog(FIXTURE_655, {
    category: 'all',
    query: '',
    center: { lat: 37.2982, lng: -113.0263 },
    limit: DEFAULT_CATALOG_PAGE_SIZE,
  });
  assert.equal(allView.allMapPacks.length, 650);
  assert.equal(allView.hiddenKnowledgeCount, 5);
  assert.equal(allView.categoryCounts.routing, 52);
  assert.equal(allView.categoryCounts.streetzim, 51);
  assert.equal(allView.categoryCounts.addresses, 51);
  assert.equal(allView.categoryCounts.boundaries, 49);
  assert.equal(allView.categoryCounts.pois, 112);
  assert.equal(allView.categoryCounts.trails, 105);
  assert.equal(allView.categoryCounts.ham, 3);
  assert.equal(allView.categoryCounts.viewer, 3);
  assert.equal(allView.visible.length, DEFAULT_CATALOG_PAGE_SIZE);
  assert.equal(allView.hasMore, true);
  assert.equal(allView.remainingCount, 650 - DEFAULT_CATALOG_PAGE_SIZE);

  // 2. Selecting "Routing" category chip surfaces ALL 52 routing packs on page 1 (NOT truncated at 30!)
  const routingView = filterAndPaginateRemoteCatalog(FIXTURE_655, {
    category: 'routing',
    query: '',
    center: { lat: 37.2982, lng: -113.0263 },
    limit: DEFAULT_CATALOG_PAGE_SIZE,
  });
  assert.equal(routingView.filtered.length, 52);
  assert.equal(routingView.visible.length, 52);
  assert.equal(routingView.hasMore, false);
  // Utah routing pack sorts #1 when centered on Zion, ahead of CONUS us_highways
  assert.equal(routingView.visible[0].filename, 'nosignal_routing_us_ut_2026-12.zim');
  assert.equal(routingView.visible[1].filename, 'nosignal_routing_us_highways_2026-12.zim');

  // 3. Searching "routing ut" finds Utah routing immediately even from "All" category
  const searchView = filterAndPaginateRemoteCatalog(FIXTURE_655, {
    category: 'all',
    query: 'routing ut',
    center: { lat: 37.2982, lng: -113.0263 },
    limit: DEFAULT_CATALOG_PAGE_SIZE,
  });
  assert.ok(searchView.visible.some((p) => p.filename === 'nosignal_routing_us_ut_2026-12.zim'));

  // 4. "Show all" reveals all 650 packs
  const fullView = filterAndPaginateRemoteCatalog(FIXTURE_655, {
    category: 'all',
    query: '',
    center: { lat: 37.2982, lng: -113.0263 },
    limit: allView.filtered.length,
  });
  assert.equal(fullView.visible.length, 650);
  assert.equal(fullView.hasMore, false);
});
