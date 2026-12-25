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
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'nsm-streetzim-catalog-'));
  await build({
    entryPoints: [
      path.join(appRoot, 'src/layer_store_catalog.ts'),
      path.join(appRoot, 'src/layer_presets.ts'),
      path.join(appRoot, 'src/origin_catalog.ts'),
      path.join(appRoot, 'src/gazetteer.ts'),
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
              export const Directory = { Data: 'DATA', Documents: 'DOCUMENTS' };
              export const Encoding = { UTF8: 'utf8' };
              export const Filesystem = { readFile: async () => ({ data: '' }), writeFile: async () => ({}) };
            `,
            loader: 'js',
          }));
        },
      },
    ],
    logLevel: 'silent',
  });

  const catalog = await import(pathToFileURL(path.join(outDir, 'layer_store_catalog.mjs')).href);
  const presets = await import(pathToFileURL(path.join(outDir, 'layer_presets.mjs')).href);
  const origin = await import(pathToFileURL(path.join(outDir, 'origin_catalog.mjs')).href);
  const gazetteer = await import(pathToFileURL(path.join(outDir, 'gazetteer.mjs')).href);

  return {
    catalog,
    presets,
    origin,
    gazetteer,
    cleanup: () => fs.rmSync(outDir, { recursive: true, force: true }),
  };
}

const loaded = await loadModules();

test.after(() => {
  loaded.cleanup();
});

// ---------------------------------------------------------------------------
// 1. Layer Store Catalog — StreetZIM recalibration + Routing + Addresses
// ---------------------------------------------------------------------------

test('LAYER_STORE_CATALOG includes recalibrated vector-only streetzim, routing (SZCI v3), and addresses (Overture)', () => {
  const { LAYER_STORE_CATALOG, LAYER_BY_ID } = loaded.catalog;

  assert.equal(LAYER_STORE_CATALOG.length, 20);

  // Recalibrated lean vector-only StreetZIM (51/51 US states, satellite imagery removed)
  const sz = LAYER_BY_ID.streetzim;
  assert.ok(sz);
  assert.equal(sz.category, 'navigation');
  assert.equal(sz.packPattern, 'nosignal_streets_us_<state>_*.zim');
  assert.equal(sz.fullRegionBytes, 1_100_000_000);
  assert.equal(sz.baseBPerKm2, 3_500);
  assert.equal(sz.heavyOptional, false);
  assert.equal(sz.licenseBadge, 'ODbL 1.0');
  assert.match(sz.shortDescription, /10\.77 GB/i);
  assert.match(sz.shortDescription, /ImageryZIM/i);

  // SZCI v3 Road Routing
  const rt = LAYER_BY_ID.routing;
  assert.ok(rt);
  assert.equal(rt.category, 'navigation');
  assert.equal(rt.name, 'Offline Road Routing (SZCI v3)');
  assert.equal(rt.shortName, 'Road Routing');
  assert.equal(rt.packPattern, 'nosignal_routing_us_<state|highways>_*.zim');
  assert.equal(rt.licenseBadge, 'ODbL 1.0');
  assert.equal(rt.heavyOptional, false);
  assert.ok(rt.fullRegionBytes > 50_000_000 && rt.fullRegionBytes < 1_000_000_000);
  assert.ok(rt.baseBPerKm2 > 0);

  // Overture Maps Addresses
  const ad = LAYER_BY_ID.addresses;
  assert.ok(ad);
  assert.equal(ad.category, 'navigation');
  assert.equal(ad.name, 'Offline Street Addresses (Overture)');
  assert.equal(ad.shortName, 'Street Addresses');
  assert.equal(ad.packPattern, 'nosignal_addresses_us_<state>_*.zim');
  assert.equal(ad.licenseBadge, 'CDLA-Permissive-2.0');
  assert.equal(ad.heavyOptional, false);
  assert.match(ad.shortDescription, /802 MB/i);
  assert.match(ad.shortDescription, /5 ms/i);
  assert.ok(ad.fullRegionBytes > 20_000_000 && ad.fullRegionBytes < 200_000_000);
  assert.ok(ad.baseBPerKm2 > 0);

  // Every catalog item points to a real preview asset in public/assets/layers/
  for (const item of LAYER_STORE_CATALOG) {
    const relAsset = item.previewAsset.replace(/^\.\//, '');
    const absAsset = path.join(appRoot, 'public', relAsset);
    assert.ok(
      fs.existsSync(absAsset),
      `Missing preview asset for layer '${item.id}': ${absAsset}`,
    );
  }
});

test('Layer Store search matches routing and addresses keywords cleanly', () => {
  const { filterLayerStoreCatalog } = loaded.catalog;

  for (const kw of ['routing', 'turn-by-turn', 'driving', 'highways', 'szci']) {
    const hits = filterLayerStoreCatalog(kw, 'all').map((l) => l.id);
    assert.ok(hits.includes('routing'), `Expected query "${kw}" to match 'routing', got ${hits.join(',')}`);
  }

  for (const kw of ['address', 'zip', 'overture', 'cdla']) {
    const hits = filterLayerStoreCatalog(kw, 'all').map((l) => l.id);
    assert.ok(hits.includes('addresses'), `Expected query "${kw}" to match 'addresses', got ${hits.join(',')}`);
  }

  const navIds = filterLayerStoreCatalog('', 'navigation').map((l) => l.id);
  assert.ok(navIds.includes('streetzim'));
  assert.ok(navIds.includes('routing'));
  assert.ok(navIds.includes('addresses'));
});

test('estimateCartForArea handles streetzim, routing, and addresses across all 5 area scope modes', () => {
  const { estimateCartForArea, FAT32_MAX_SINGLE_FILE_BYTES } = loaded.catalog;

  const cart = [
    { layerId: 'streetzim' },
    { layerId: 'routing' },
    { layerId: 'addresses' },
  ];

  const baseInput = {
    viewBbox: [-113.22, 37.14, -112.82, 37.50], // ~35x40 km Zion box
    viewBufferMi: 0,
    pacePins: [{ lat: 37.2982, lon: -113.0263, label: 'Zion' }],
    paceRings: [
      { id: 'P', radiusMi: 1, enabled: true },
      { id: 'A', radiusMi: 5, enabled: true },
      { id: 'C', radiusMi: 25, enabled: true },
      { id: 'E', radiusMi: 100, enabled: true },
    ],
    paceWideLidar: false,
    polygonVertices: [
      [-113.15, 37.20],
      [-112.90, 37.20],
      [-112.90, 37.40],
      [-113.15, 37.40],
    ],
    polygonAreaKm2: 480,
    regionId: 'us-ca',
  };

  for (const mode of ['current_view', 'pace', 'polygon', 'pace_polygon', 'full_region']) {
    const est = estimateCartForArea(cart, { ...baseInput, mode }, { bundleViewer: true });
    assert.equal(est.mode, mode);
    assert.equal(est.layerRows.length, 3, `Expected 3 rows for mode=${mode}`);

    const byId = Object.fromEntries(est.layerRows.map((r) => [r.layerId, r]));
    assert.ok(byId.streetzim.estimatedBytes > 0, `streetzim bytes > 0 in ${mode}`);
    assert.ok(byId.routing.estimatedBytes > 0, `routing bytes > 0 in ${mode}`);
    assert.ok(byId.addresses.estimatedBytes > 0, `addresses bytes > 0 in ${mode}`);
    assert.ok(byId.streetzim.estimatedBytes < FAT32_MAX_SINGLE_FILE_BYTES, `streetzim < 4 GiB in ${mode}`);
    assert.ok(byId.routing.estimatedBytes < FAT32_MAX_SINGLE_FILE_BYTES, `routing < 4 GiB in ${mode}`);
    assert.ok(byId.addresses.estimatedBytes < FAT32_MAX_SINGLE_FILE_BYTES, `addresses < 4 GiB in ${mode}`);
    assert.equal(
      est.warnings.some((w) => w.code === 'fat32_single_file_risk'),
      false,
      `No FAT32 warning expected for lean vector/routing/address stack in ${mode}`,
    );

    if (mode === 'full_region') {
      assert.equal(byId.streetzim.estimatedBytes, 1_100_000_000);
      assert.equal(byId.routing.estimatedBytes, 280_000_000);
      assert.equal(byId.addresses.estimatedBytes, 92_000_000);
    } else if (mode === 'pace_polygon') {
      assert.ok(est.dedupSavedBytes > 0, 'pace_polygon should deduplicate overlap bytes');
    } else {
      assert.ok(
        byId.routing.estimatedBytes < byId.routing.fullRegionBytes,
        `sliced routing should be smaller than full CA in ${mode}`,
      );
      assert.ok(
        byId.addresses.estimatedBytes < byId.addresses.fullRegionBytes,
        `sliced addresses should be smaller than full CA in ${mode}`,
      );
    }
  }
});

// ---------------------------------------------------------------------------
// 2. Layer Presets & Compact QR Codec (`rt` / `ad`)
// ---------------------------------------------------------------------------

test('BUILTIN_PRESETS include routing & addresses in trailrig-overland and sar-atak-full with rt/ad QR round-trip', () => {
  const { BUILTIN_PRESETS, encodePresetQrUri, decodePresetQrUri } = loaded.presets;

  const trailrig = BUILTIN_PRESETS.find((p) => p.id === 'trailrig-overland');
  const sar = BUILTIN_PRESETS.find((p) => p.id === 'sar-atak-full');
  assert.ok(trailrig);
  assert.ok(sar);

  for (const preset of [trailrig, sar]) {
    const ids = preset.items.map((i) => i.layerId);
    assert.ok(ids.includes('streetzim'), `${preset.id} includes streetzim`);
    assert.ok(ids.includes('routing'), `${preset.id} includes routing`);
    assert.ok(ids.includes('addresses'), `${preset.id} includes addresses`);

    const uri = encodePresetQrUri(preset);
    assert.ok(uri.startsWith('nosignalmaps://p?v=1&d='));
    assert.ok(uri.length < 180, `Expected compact QR URI < 180 chars for ${preset.id}, got ${uri.length}`);

    // Inspect raw compact base64url JSON to verify exact 2-char codes 'rt' and 'ad'
    const b64 = uri.slice(uri.indexOf('d=') + 2);
    const pad = b64.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((b64.length + 3) % 4);
    const compact = JSON.parse(Buffer.from(pad, 'base64').toString('utf8'));
    assert.ok(compact.l.includes('sz'), `${preset.id} compact QR uses 'sz'`);
    assert.ok(compact.l.includes('rt'), `${preset.id} compact QR uses 'rt'`);
    assert.ok(compact.l.includes('ad'), `${preset.id} compact QR uses 'ad'`);

    // Round-trip decode
    const decoded = decodePresetQrUri(uri);
    assert.ok(decoded);
    const decodedIds = decoded.items.map((i) => i.layerId);
    assert.deepEqual(decodedIds, ids);
  }
});

// ---------------------------------------------------------------------------
// 3. Origin Catalog — Project Inference & Metadata
// ---------------------------------------------------------------------------

test('origin_catalog infers per-state streetzim, routing (state + highways), and addresses + exposes labels', () => {
  const { inferProject, ARCHIVE_PROJECT_METADATA, getArchiveProjectLabel } = loaded.origin;

  assert.equal(inferProject('nosignal_streets_us_ut_2026-12.zim'), 'streetzim');
  assert.equal(inferProject('nosignal_streets.zim'), 'streetzim');
  assert.equal(inferProject('custom_streets_us_ut.zim'), 'streetzim');
  assert.equal(inferProject('nosignal_routing_us_ut_2026-12.zim'), 'routing');
  assert.equal(inferProject('nosignal_routing.zim'), 'routing');
  assert.equal(inferProject('nosignal_routing_us_highways_2026-12.zim'), 'routing');
  assert.equal(inferProject('nosignal_addresses_us_ut_2026-12.zim'), 'addresses');
  assert.equal(inferProject('nosignal_addresses.zim'), 'addresses');
  assert.equal(inferProject('overture_addresses.zim'), 'addresses');
  assert.equal(inferProject('overture_addresses_us_ut_2026-12.zim'), 'addresses');
  assert.equal(inferProject('custom.zim', 'routing-szci'), 'routing');
  assert.equal(inferProject('custom.zim', 'szci-routing'), 'routing');
  assert.equal(inferProject('custom.zim', 'overture-addresses'), 'addresses');
  assert.equal(inferProject('custom.zim', 'addresses-overture'), 'addresses');
  assert.equal(inferProject('custom.zim', 'addresses_overture'), 'addresses');
  assert.equal(inferProject('custom.zim', 'streets-vector'), 'streetzim');
  assert.equal(inferProject('custom.zim', undefined, 'routing'), 'routing');
  assert.equal(inferProject('custom.zim', undefined, 'addresses'), 'addresses');

  assert.equal(ARCHIVE_PROJECT_METADATA.routing.licenseBadge, 'ODbL 1.0');
  assert.equal(ARCHIVE_PROJECT_METADATA.addresses.licenseBadge, 'CDLA-Permissive-2.0');
  assert.match(getArchiveProjectLabel('streetzim'), /Vector-Only/i);
  assert.match(getArchiveProjectLabel('routing'), /SZCI v3/i);
  assert.match(getArchiveProjectLabel('addresses'), /Overture/i);
});

// ---------------------------------------------------------------------------
// 4. Gazetteer — Offline Overture Address & Postcode Lookup (2-char + 3-char subshards)
// ---------------------------------------------------------------------------

test('gazetteer searchAddressArchives & lookupPostcodeInArchives support 2-char shards, 3-char subshards, and postcodes', async () => {
  const {
    searchAddressArchives,
    lookupPostcodeInArchives,
    normalizeAddressStreetName,
    resolveAddressShardPrefix,
  } = loaded.gazetteer;

  // Normalization & adaptive shard prefix unit checks
  assert.equal(normalizeAddressStreetName('North Main Street'), 'n main st');
  assert.equal(normalizeAddressStreetName('Zion Park Boulevard'), 'zion park blvd');
  assert.equal(
    resolveAddressShardPrefix('n main st', { prefix_len: 2, subshard_len: 3, subsharded_prefixes: ['ma'] }),
    'mai',
  );
  assert.equal(
    resolveAddressShardPrefix('zion park blvd', { prefix_len: 2, subshard_len: 3, subsharded_prefixes: ['ma'] }),
    'zi',
  );

  // Mock loopback /content/<id>/addresses/... tree
  const routes = new Map([
    [
      'http://127.0.0.1:8090/content/ut-addr/addresses/manifest.json',
      {
        schema: 'nosignal.addresses.index.v1',
        region: 'us_ut',
        state: 'Utah',
        state_abbr: 'UT',
        license: 'CDLA-Permissive-2.0',
        prefix_len: 2,
        subshard_len: 3,
        subsharded_prefixes: ['ma'],
        shards: { mai: 2, map: 1, zi: 1, ce: 1 },
      },
    ],
    [
      'http://127.0.0.1:8090/content/ut-addr/addresses/shards/mai.json',
      {
        p: 'mai',
        g: [
          [
            'Main Street',
            'Moab',
            '84532',
            [
              ['123', '', 38.57331, -109.54984],
              ['125', 'Suite B', 38.57345, -109.54981],
            ],
          ],
        ],
      },
    ],
    [
      'http://127.0.0.1:8090/content/ut-addr/addresses/shards/map.json',
      {
        p: 'map',
        g: [['Maple Avenue', 'Moab', '84532', [['200', '', 38.5741, -109.5512]]]],
      },
    ],
    [
      'http://127.0.0.1:8090/content/ut-addr/addresses/shards/zi.json',
      {
        p: 'zi',
        g: [['Zion Park Boulevard', 'Springdale', '84767', [['450', '', 37.18887, -112.99855]]]],
      },
    ],
    [
      'http://127.0.0.1:8090/content/ut-addr/addresses/shards/ce.json',
      {
        p: 'ce',
        g: [['East Center Street', 'St George', '84770', [['100', '', 37.10415, -113.58413]]]],
      },
    ],
    [
      'http://127.0.0.1:8090/content/ut-addr/addresses/postcodes/84532.json',
      {
        postcode: '84532',
        cities: ['Moab', 'Spanish Valley'],
        count: 4210,
        lat: 38.5733,
        lon: -109.5498,
        prefixes: ['mai', 'map'],
      },
    ],
    [
      'http://127.0.0.1:8090/content/ca-addr/addresses/manifest.json',
      {
        schema: 'nosignal.addresses.index.v1',
        region: 'us_ca',
        state: 'California',
        state_abbr: 'CA',
        license: 'CDLA-Permissive-2.0',
        prefix_len: 2,
        subshard_len: 3,
        subsharded_prefixes: [],
        shards: { ma: 1 },
      },
    ],
    [
      'http://127.0.0.1:8090/content/ca-addr/addresses/shards/ma.json',
      {
        p: 'ma',
        g: [['Main Street', 'Bishop', '93514', [['123', '', 37.3635, -118.3951]]]],
      },
    ],
  ]);

  const fetchedUrls = [];
  const mockFetch = async (url) => {
    const key = String(url);
    fetchedUrls.push(key);
    if (!routes.has(key)) {
      return { ok: false, status: 404, json: async () => null };
    }
    return { ok: true, status: 200, json: async () => routes.get(key) };
  };

  // Mixed mounted archive list: terrain/routing must be ignored automatically
  const mountedArchives = [
    { archiveId: 'ut-terrain', filename: 'nosignal_terrain_us-ut-zion.zim', layerKind: 'terrain' },
    { archiveId: 'ut-routing', filename: 'nosignal_routing_us_ut_2026-12.zim', layerKind: 'routing' },
    { archiveId: 'ut-addr', filename: 'nosignal_addresses_us_ut_2026-12.zim', layerKind: 'addresses' },
    { archiveId: 'ca-addr', filename: 'nosignal_addresses_us_ca_2026-12.zim', layerKind: 'addresses' },
  ];

  const cache = new Map();
  const opts = { baseUrl: 'http://127.0.0.1:8090', fetchImpl: mockFetch, cache };

  // 1. Adaptive 3-char subshard lookup ("ma" -> "mai.json") with state filter skipping CA shard
  const utMain = await searchAddressArchives('123 Main St, Moab, UT', mountedArchives, opts);
  assert.equal(utMain.length, 1);
  assert.equal(utMain[0].archiveId, 'ut-addr');
  assert.equal(utMain[0].number, '123');
  assert.equal(utMain[0].city, 'Moab');
  assert.equal(utMain[0].state, 'UT');
  assert.equal(utMain[0].postcode, '84532');
  assert.equal(utMain[0].license, 'CDLA-Permissive-2.0');
  assert.ok(Math.abs(utMain[0].lat - 38.57331) < 1e-5);
  assert.ok(fetchedUrls.includes('http://127.0.0.1:8090/content/ut-addr/addresses/shards/mai.json'));
  assert.ok(!fetchedUrls.includes('http://127.0.0.1:8090/content/ca-addr/addresses/shards/ma.json'));
  assert.ok(!fetchedUrls.some((u) => u.includes('ut-terrain') || u.includes('ut-routing')));

  // 2. Sibling 3-char subshard ("map.json") + unit preserved on #Suite B
  const utSuite = await searchAddressArchives('125 Main St, Moab, UT', mountedArchives, opts);
  assert.equal(utSuite.length, 1);
  assert.equal(utSuite[0].unit, 'Suite B');
  assert.match(utSuite[0].formatted, /#Suite B/);

  const utMaple = await searchAddressArchives('200 Maple Ave, Moab, UT', mountedArchives, opts);
  assert.equal(utMaple.length, 1);
  assert.equal(utMaple[0].street, 'Maple Avenue');
  assert.ok(fetchedUrls.includes('http://127.0.0.1:8090/content/ut-addr/addresses/shards/map.json'));

  // 3. Standard 2-char shard ("zi.json") + USPS suffix normalization
  const zionHits = await searchAddressArchives('450 Zion Park Blvd, Springdale, UT', mountedArchives, opts);
  assert.equal(zionHits.length, 1);
  assert.equal(zionHits[0].postcode, '84767');
  assert.ok(fetchedUrls.includes('http://127.0.0.1:8090/content/ut-addr/addresses/shards/zi.json'));

  // 4. Directional-insensitive street lookup + comma-less query
  const centerHits = await searchAddressArchives('100 Center St, St George, UT', mountedArchives, opts);
  assert.equal(centerHits.length, 1);
  assert.equal(centerHits[0].street, 'East Center Street');
  assert.equal(centerHits[0].postcode, '84770');

  const commalessHits = await searchAddressArchives('123 Main St Moab UT', mountedArchives, opts);
  assert.equal(commalessHits.length, 1);
  assert.equal(commalessHits[0].city, 'Moab');

  // 5. Repeat cached query makes zero additional network fetches
  const fetchCountBefore = fetchedUrls.length;
  const cachedRepeat = await searchAddressArchives('123 Main St, Moab, UT', mountedArchives, opts);
  assert.equal(cachedRepeat.length, 1);
  assert.equal(fetchedUrls.length, fetchCountBefore);

  // 6. Direct postcode lookup (with ZIP+4 normalization)
  const zipRes = await lookupPostcodeInArchives('84532-1234', mountedArchives, opts);
  assert.equal(zipRes.length, 1);
  assert.equal(zipRes[0].postcode, '84532');
  assert.equal(zipRes[0].primaryCity, 'Moab');
  assert.equal(zipRes[0].state, 'UT');
  assert.equal(zipRes[0].count, 4210);
  assert.deepEqual(zipRes[0].prefixes, ['mai', 'map']);
  assert.equal(zipRes[0].license, 'CDLA-Permissive-2.0');

  // 7. Pure ZIP5 query through searchAddressArchives
  const pureZip = await searchAddressArchives('84532', mountedArchives, opts);
  assert.equal(pureZip.length, 1);
  assert.equal(pureZip[0].kind, 'postcode');
  assert.equal(pureZip[0].city, 'Moab');
  assert.equal(pureZip[0].state, 'UT');

  // 8. Missing postcode returns empty array cleanly
  const missingZip = await lookupPostcodeInArchives('00000', mountedArchives, opts);
  assert.deepEqual(missingZip, []);
});
