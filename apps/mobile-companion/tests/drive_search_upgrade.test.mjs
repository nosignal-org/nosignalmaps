import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const APP_ROOT = path.resolve(__dirname, '..');

async function loadTsModule(relPath) {
  const res = buildSync({
    entryPoints: [path.join(APP_ROOT, relPath)],
    bundle: true,
    format: 'esm',
    platform: 'node',
    write: false,
  });
  const code = res.outputFiles[0].text;
  return import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
}

/**
 * Build a minimal, spec-compliant ZIM v6 binary buffer with uncompressed cluster 0
 * containing arbitrary UTF-8 JSON entries under namespace 'C'.
 */
function buildMinimalZimV6(entriesMap) {
  const encoder = new TextEncoder();
  const sortedPaths = Object.keys(entriesMap).sort((a, b) => (`C${a}` < `C${b}` ? -1 : `C${a}` > `C${b}` ? 1 : 0));
  const payloads = sortedPaths.map((p) => encoder.encode(JSON.stringify(entriesMap[p])));

  // Cluster 0: [flags=0x01 (uncompressed, 32-bit offsets)] + uint32[N+1] offsets + blob bytes
  const offsetTableBytes = (payloads.length + 1) * 4;
  let totalPayloadBytes = 0;
  for (const buf of payloads) totalPayloadBytes += buf.length;
  const cluster0 = new Uint8Array(1 + offsetTableBytes + totalPayloadBytes);
  cluster0[0] = 0x01; // comp=1 (uncompressed), extended=false
  const cView = new DataView(cluster0.buffer);
  let cursor = offsetTableBytes;
  for (let i = 0; i < payloads.length; i++) {
    cView.setUint32(1 + i * 4, cursor, true);
    cluster0.set(payloads[i], 1 + cursor);
    cursor += payloads[i].length;
  }
  cView.setUint32(1 + payloads.length * 4, cursor, true);

  // Mime list at byte 80: "application/json\0\0"
  const mimeList = encoder.encode('application/json\0\0');
  const mimeListPos = 80;
  const cluster0Pos = mimeListPos + mimeList.length;

  // Directory entries immediately after cluster 0
  const dirEntryBufs = sortedPaths.map((relPath, blobIdx) => {
    const urlBytes = encoder.encode(`${relPath}\0\0`); // url\0title\0
    const buf = new Uint8Array(16 + urlBytes.length);
    const dv = new DataView(buf.buffer);
    dv.setUint16(0, 0, true); // mime index 0
    buf[2] = 0; // paramLen
    buf[3] = 'C'.charCodeAt(0);
    dv.setUint32(4, 0, true); // revision
    dv.setUint32(8, 0, true); // cluster 0
    dv.setUint32(12, blobIdx, true); // blob index
    buf.set(urlBytes, 16);
    return buf;
  });

  const dirStartPos = cluster0Pos + cluster0.length;
  const urlPtrOffsets = [];
  let dirCursor = dirStartPos;
  for (const eb of dirEntryBufs) {
    urlPtrOffsets.push(dirCursor);
    dirCursor += eb.length;
  }

  const urlPtrPos = dirCursor;
  const urlPtrBytes = new Uint8Array(sortedPaths.length * 8);
  const uView = new DataView(urlPtrBytes.buffer);
  for (let i = 0; i < urlPtrOffsets.length; i++) {
    uView.setUint32(i * 8, urlPtrOffsets[i] >>> 0, true);
    uView.setUint32(i * 8 + 4, Math.floor(urlPtrOffsets[i] / 4294967296), true);
  }

  const clusterPtrPos = urlPtrPos + urlPtrBytes.length;
  const clusterPtrBytes = new Uint8Array(8);
  const cpView = new DataView(clusterPtrBytes.buffer);
  cpView.setUint32(0, cluster0Pos >>> 0, true);
  cpView.setUint32(4, Math.floor(cluster0Pos / 4294967296), true);

  const totalSize = clusterPtrPos + clusterPtrBytes.length;
  const out = new Uint8Array(totalSize);
  const hView = new DataView(out.buffer);
  hView.setUint32(0, 0x44d495a, true); // ZIM magic
  hView.setUint16(4, 6, true); // major
  hView.setUint16(6, 2, true); // minor
  hView.setUint32(24, sortedPaths.length, true); // articleCount
  hView.setUint32(28, 1, true); // clusterCount
  hView.setUint32(32, urlPtrPos >>> 0, true);
  hView.setUint32(36, Math.floor(urlPtrPos / 4294967296), true);
  hView.setUint32(40, urlPtrPos >>> 0, true); // titlePtrPos
  hView.setUint32(48, clusterPtrPos >>> 0, true);
  hView.setUint32(52, Math.floor(clusterPtrPos / 4294967296), true);
  hView.setUint32(56, mimeListPos >>> 0, true);

  out.set(mimeList, mimeListPos);
  out.set(cluster0, cluster0Pos);
  let pos = dirStartPos;
  for (const eb of dirEntryBufs) {
    out.set(eb, pos);
    pos += eb.length;
  }
  out.set(urlPtrBytes, urlPtrPos);
  out.set(clusterPtrBytes, clusterPtrPos);
  return out;
}

function createRangeMockFetch(zimByUrl) {
  const requests = [];
  const fetchImpl = async (url, init = {}) => {
    const urlStr = String(url);
    const headers = init.headers || {};
    const rangeHdr = headers.Range || headers.range || '';
    requests.push({ url: urlStr, range: rangeHdr, acceptEncoding: headers['Accept-Encoding'] || '' });
    const buf = zimByUrl[urlStr];
    if (!buf) {
      return new Response('Not Found', { status: 404 });
    }
    const m = /^bytes=(\d+)-(\d+)$/.exec(rangeHdr);
    if (!m) {
      return new Response(buf, { status: 200, headers: { 'Content-Length': String(buf.length) } });
    }
    const start = Number(m[1]);
    const end = Math.min(Number(m[2]), buf.length - 1);
    const slice = buf.subarray(start, end + 1);
    return new Response(slice, {
      status: 206,
      headers: {
        'Content-Range': `bytes ${start}-${end}/${buf.length}`,
        'Content-Length': String(slice.length),
        'Accept-Ranges': 'bytes',
      },
    });
  };
  return { fetchImpl, requests };
}

test('UsGazetteerIndex token-normalized search covers expanded US cities, states, parks & ZIP5', async () => {
  const gazMod = await loadTsModule('src/gazetteer.ts');
  const raw = JSON.parse(fs.readFileSync(path.join(APP_ROOT, 'public/data/us_gazetteer.json'), 'utf8'));
  const idx = new gazMod.UsGazetteerIndex();
  idx.loadEntries(raw.entries);

  assert.ok(idx.getAll().length >= 3000, `Expected >=3000 expanded US entries, got ${idx.getAll().length}`);
  for (const e of idx.getAll().slice(0, 200)) {
    assert.ok(Array.isArray(e.bbox) && e.bbox.length === 4, `Entry missing hydrated bbox: ${e.id}`);
    assert.ok(typeof e.category === 'string' && e.category.length > 0);
  }

  const zionHits = idx.search('Zion, UT', 5);
  assert.ok(zionHits.some((h) => h.name.includes('Zion') && h.state === 'UT'), 'Expected Zion, UT match');

  const moabHits = idx.search('Moab UT', 5);
  assert.equal(moabHits[0]?.name, 'Moab');
  assert.equal(moabHits[0]?.state, 'UT');

  const zipHits = idx.search('84532', 5);
  assert.ok(zipHits.some((h) => h.name === 'Moab' && h.state === 'UT'), 'Expected 84532 -> Moab, UT');

  for (const [q, expectedSub, expectedSt] of [
    ['Salt Lake City', 'Salt Lake', 'UT'],
    ['Las Vegas, NV', 'Las Vegas', 'NV'],
    ['Austin TX', 'Austin', 'TX'],
    ['Tahoe', 'Tahoe', 'CA'],
    ['Springdale UT', 'Springdale', 'UT'],
  ]) {
    const hits = idx.search(q, 5);
    assert.ok(
      hits.some((h) => h.name.includes(expectedSub) && h.state === expectedSt),
      `Expected '${q}' to match ${expectedSub}, ${expectedSt}; got ${JSON.stringify(hits.slice(0, 3))}`,
    );
  }

  assert.equal(idx.findNearestStateForCoord(-109.55, 38.57), 'UT');
  assert.equal(idx.findNearestStateForCoord(-97.74, 30.27), 'TX');
  assert.equal(gazMod.inferStateFromZip5('84532'), 'UT');
  assert.equal(gazMod.inferStateFromZip5('78701'), 'TX');
});

test('RemoteZimAddressSearcher strictly respects offline/air-gap & performs HTTP 206 Range ZIM lookups', async () => {
  const remoteMod = await loadTsModule('src/remote_zim_address_search.ts');

  const utZim = buildMinimalZimV6({
    'addresses/manifest.json': {
      schema: 'nosignal.addresses.v1',
      state_abbr: 'UT',
      license: 'CDLA-Permissive-2.0',
      prefix_len: 2,
      subshard_len: 3,
      subsharded_prefixes: [],
      shards: { ma: 2 },
    },
    'addresses/shards/ma.json': {
      p: 'ma',
      g: [
        [
          'North Main Street',
          'Moab',
          '84532',
          [
            ['100', '', 38.57513, -109.55106],
            ['150', '', 38.5759, -109.5511],
          ],
        ],
      ],
    },
    'addresses/postcodes/84532.json': {
      postcode: '84532',
      cities: ['Moab'],
      count: 4200,
      lat: 38.5733,
      lon: -109.5498,
    },
  });

  const utUrl = remoteMod.defaultRemoteAddressZimUrl('UT');
  const { fetchImpl, requests } = createRangeMockFetch({ [utUrl]: utZim });

  // 1. Offline / air-gapped: ZERO network requests!
  let online = false;
  let mountedStates = new Set();
  const searcher = new remoteMod.RemoteZimAddressSearcher({
    isOnlineAndAllowed: () => online,
    getMountedAddressStates: () => mountedStates,
    getBiasState: () => 'UT',
    fetchImpl,
  });

  const offlineRes = await searcher.search('100 N Main St, Moab, UT', 5);
  assert.deepEqual(offlineRes, []);
  assert.equal(requests.length, 0, 'Must make ZERO network requests when offline/air-gapped');

  // 2. Online, but UT local addresses pack already mounted: ZERO network requests!
  online = true;
  mountedStates = new Set(['UT']);
  const localWins = await searcher.search('100 N Main St, Moab, UT', 5);
  assert.deepEqual(localWins, []);
  assert.equal(requests.length, 0, 'Must skip remote CDN when state pack is already mounted locally');

  // 3. Online, UT not mounted: HTTP 206 Range ZIM lookup succeeds with CDN badge!
  mountedStates = new Set();
  const hits = await searcher.search('100 N Main St, Moab, UT', 5);
  assert.ok(hits.length >= 1, 'Expected rooftop match from HTTP 206 ZIM lookup');
  assert.equal(hits[0].label, '100 North Main Street');
  assert.match(hits[0].subtitle, /CDN · Get UT pack for offline/);
  assert.ok(Math.abs(hits[0].lat - 38.57513) < 1e-4);
  assert.ok(requests.every((r) => r.range.startsWith('bytes=') && r.acceptEncoding === 'identity'));

  // 4. Warm cache: repeat query + ZIP5 in same cluster make 0 extra requests!
  const reqsAfterFirst = requests.length;
  const warmHits = await searcher.search('150 N Main St, Moab, UT', 5);
  assert.equal(warmHits[0]?.label, '150 North Main Street');
  const zipHits = await searcher.search('84532', 5);
  assert.equal(zipHits[0]?.label, 'Moab, UT 84532');
  assert.match(zipHits[0]?.subtitle ?? '', /CDN · Get UT pack for offline/);
  assert.equal(requests.length, reqsAfterFirst, 'Warm lookups in cached cluster should make 0 extra HTTP requests');

  // 5. Bias state fallback when state/ZIP omitted from street query
  const biasHits = await searcher.search('100 N Main St', 5);
  assert.equal(biasHits[0]?.label, '100 North Main Street');
});
