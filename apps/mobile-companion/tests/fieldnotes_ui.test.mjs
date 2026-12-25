import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appRoot = path.resolve(__dirname, '..');

async function loadFieldNotesModules() {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'nsm-fieldnotes-'));
  const cryptoOut = path.join(outDir, 'crypto.mjs');
  const storeOut = path.join(outDir, 'store.mjs');
  await build({
    entryPoints: [
      path.join(appRoot, 'src/fieldnotes/crypto.ts'),
      path.join(appRoot, 'src/fieldnotes/store.ts'),
    ],
    outdir: outDir,
    outExtension: { '.js': '.mjs' },
    bundle: true,
    format: 'esm',
    platform: 'neutral',
    target: 'es2022',
    logLevel: 'silent',
  });
  const fnCrypto = await import(pathToFileURL(cryptoOut).href);
  const fnStore = await import(pathToFileURL(storeOut).href);
  return {
    fnCrypto,
    fnStore,
    cleanup: () => fs.rmSync(outDir, { recursive: true, force: true }),
  };
}

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v));
    },
    removeItem: (k) => {
      map.delete(k);
    },
  };
}

const loaded = await loadFieldNotesModules();

test.after(() => {
  loaded.cleanup();
});

test('BLAKE3 matches official test vectors (empty, short, multi-chunk)', () => {
  const { blake3Hex } = loaded.fnCrypto;
  // Official BLAKE3 empty & short string vectors
  assert.equal(
    blake3Hex(new Uint8Array(0)),
    'af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262',
  );
  assert.equal(
    blake3Hex(new TextEncoder().encode('hello world')),
    'd74981efa70a0c880b8d8c1985d075dbcbf679b99a5f9914e5aaf96b831a9e24',
  );
  // Multi-chunk vectors matching Python `blake3(bytes(i % 251 for i in range(N)))`
  const buf2k = new Uint8Array(2048);
  for (let i = 0; i < buf2k.length; i += 1) buf2k[i] = i % 251;
  assert.equal(
    blake3Hex(buf2k),
    'e776b6028c7cd22a4d0ba182a8bf62205d2ef576467e838ed6f2529b85fba24a',
  );
  const buf3k = new Uint8Array(3072);
  for (let i = 0; i < buf3k.length; i += 1) buf3k[i] = i % 251;
  assert.equal(
    blake3Hex(buf3k),
    'b98cb0ff3623be03326b373de6b9095218513e64f1ee2edd2525c7ad1e5cffd2',
  );
});

test('Ed25519 sign/verify round-trip (WebCrypto + RFC 8032 fallback) & device key persistence', async () => {
  const {
    createKeypairFromSeed,
    ed25519FallbackPublicKey,
    ed25519FallbackSign,
    ed25519FallbackVerify,
    hexToBytesStrict,
    loadOrCreateDeviceKeypair,
    signFieldNoteEvent,
    verifyFieldNoteEvent,
  } = loaded.fnCrypto;

  // Persist device keypair across reloads
  const storage = makeMemoryStorage();
  const kp1 = await loadOrCreateDeviceKeypair(storage);
  const kp2 = await loadOrCreateDeviceKeypair(storage);
  assert.equal(kp1.publicKeyHex, kp2.publicKeyHex);
  assert.equal(kp1.seedHex, kp2.seedHex);
  assert.match(kp1.fingerprint, /^[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$/);

  // Verify WebCrypto pubkey & signature match pure-TS RFC 8032 fallback byte-for-byte
  const seedBytes = hexToBytesStrict(kp1.seedHex, 32);
  assert.ok(seedBytes);
  const fbPub = await ed25519FallbackPublicKey(seedBytes);
  const kpFromSeed = await createKeypairFromSeed(seedBytes);
  assert.equal(Buffer.from(fbPub).toString('hex'), kpFromSeed.publicKeyHex);

  const msg = new TextEncoder().encode('nosignal-fieldnotes-v2-interop');
  const fbSig = await ed25519FallbackSign(seedBytes, msg);
  assert.equal(await ed25519FallbackVerify(fbPub, msg, fbSig), true);

  // Event sign & verify round-trip
  const event = {
    schema: 'nosignal.fieldnotes.v2',
    id: 'fn_001',
    poi_id: 'fn_001',
    record_type: 'hazard',
    domain: 'general',
    category: 'hazard',
    severity: 4,
    title: 'Rockslide across Switchback 3',
    body_md: 'Impassable for 4WD, foot passage possible.',
    lat: 37.7459,
    lon: -119.5936,
    elevation: 1320,
    geohash: '9qd6w1b',
    created_at: 1760000000,
    observed_at: 1760000000,
    ttl_seconds: 604800,
    license: 'CC0-1.0',
    source_feed_id: 'local',
    trust_tier: 'community',
    attributes: { severity: 'danger', severity_level: 4 },
    notice: 'Field Report — Verify Locally / Non-SOLAS',
    parent_ids: [],
    media: [],
  };
  const signed = await signFieldNoteEvent(event, kp1);
  assert.equal(signed.event_id.length, 64);
  assert.equal(signed.signature.length, 128);

  const verified = await verifyFieldNoteEvent(signed);
  assert.equal(verified.ok, true);
  assert.equal(verified.eventId, signed.event_id);

  // Tampering with title, body, coordinates, or signature MUST fail closed
  const tamperedTitle = { ...signed, title: 'Tampered Title' };
  assert.equal((await verifyFieldNoteEvent(tamperedTitle)).ok, false);

  const tamperedCoords = { ...signed, lat: 37.8 };
  assert.equal((await verifyFieldNoteEvent(tamperedCoords)).ok, false);

  const tamperedSig = { ...signed, signature: '00'.repeat(64) };
  assert.equal((await verifyFieldNoteEvent(tamperedSig)).ok, false);
});

test('FieldNotesStore CRUD, filtering, and XSS/HTML sanitization', async () => {
  const { FieldNotesStore, sanitizeFieldNoteText, validateSafeMarkdown } = loaded.fnStore;

  // XSS / HTML sanitizer tests
  const xssInputs = [
    '<script>alert(1)</script>Trail washout',
    '<scr<script>ipt>evil()</scr</script>ipt>Safe text',
    '<img src=x onerror=alert(1)>Bridge out',
    '[click](javascript:alert(1)) water flowing',
    '![remote](https://evil.example/track.png) Dry creek',
    'Check data:text/html,<script>alert(1)</script> ok',
  ];
  for (const raw of xssInputs) {
    const clean = sanitizeFieldNoteText(raw);
    const check = validateSafeMarkdown(clean);
    assert.equal(check.ok, true, `Sanitized output still flagged: "${clean}" (${check.findings})`);
    assert.ok(!clean.includes('<'), `Residual "<" in "${clean}"`);
    assert.ok(!/javascript:/i.test(clean), `Residual javascript: in "${clean}"`);
  }

  // CRUD with localStorage fallback
  const storage = makeMemoryStorage();
  const store = new FieldNotesStore({ storage, preferLocalStorage: true });

  const n1 = await store.createNote({
    title: '<script>alert(1)</script>Creek Washout',
    category: 'hazard',
    severity: 5,
    lat: 37.7459,
    lon: -119.5936,
    elevation: 1210,
    body_md: '<img src=x onerror=alert(9)>Bridge plank broken. Use foot log 50m north.',
  });
  assert.equal(n1.title, 'Creek Washout');
  assert.ok(!n1.body_md.includes('<img'));
  assert.equal(n1.category, 'hazard');
  assert.equal(n1.record_type, 'hazard');
  assert.equal(n1.notice, 'Field Report — Verify Locally / Non-SOLAS');
  assert.equal(n1.ttl_seconds, 7 * 86400);

  const n2 = await store.createNote({
    title: 'Reliable Spring',
    category: 'water',
    severity: 1,
    lat: 37.751,
    lon: -119.589,
    elevation: 1450,
    body_md: 'Good flow 2 L/min, filter recommended.',
  });

  const all = await store.listNotes();
  assert.equal(all.length, 2);

  const onlyWater = await store.listNotes({ category: 'water' });
  assert.equal(onlyWater.length, 1);
  assert.equal(onlyWater[0].id, n2.id);

  const highSev = await store.listNotes({ minSeverity: 4 });
  assert.equal(highSev.length, 1);
  assert.equal(highSev[0].id, n1.id);

  const searchRes = await store.listNotes({ query: 'spring' });
  assert.equal(searchRes.length, 1);
  assert.equal(searchRes[0].id, n2.id);

  // Update & re-sign
  const updated = await store.updateNote(n2.id, { title: 'Reliable Alpine Spring', severity: 2 });
  assert.equal(updated.id, n2.id);
  assert.equal(updated.title, 'Reliable Alpine Spring');
  assert.notEqual(updated.event_id, n2.event_id);
  assert.equal((await loaded.fnCrypto.verifyFieldNoteEvent(updated)).ok, true);

  // Delete
  assert.equal(await store.deleteNote(n1.id), true);
  assert.equal((await store.listNotes()).length, 1);
  assert.equal(await store.getNote(n1.id), null);
});

test('Signed .fieldnotes.json export & verified import rejects tampered bundles and events', async () => {
  const { FieldNotesStore } = loaded.fnStore;
  const { signFieldNoteEvent } = loaded.fnCrypto;

  const storeA = new FieldNotesStore({ storage: makeMemoryStorage(), preferLocalStorage: true });
  const storeB = new FieldNotesStore({ storage: makeMemoryStorage(), preferLocalStorage: true });

  await storeA.createNote({
    title: '2m Ridge Repeater',
    category: 'repeater',
    severity: 2,
    lat: 37.76,
    lon: -119.58,
    elevation: 2400,
    body_md: '146.880 MHz -0.600 PL 100.0 Hz operational.',
  });
  await storeA.createNote({
    title: 'Dispersed Camp Flat',
    category: 'camp',
    severity: 1,
    lat: 37.74,
    lon: -119.61,
    elevation: 1680,
    body_md: 'Room for 3 rigs, existing fire ring.',
  });

  const bundle = await storeA.exportSignedBundle();
  assert.equal(bundle.schema, 'nosignal.fieldnotes.bundle.v2');
  assert.equal(bundle.events.length, 2);
  assert.equal(bundle.signature.length, 128);

  // 1. Valid bundle imports cleanly into Store B
  const impOk = await storeB.importSignedBundle(JSON.stringify(bundle));
  assert.equal(impOk.ok, true);
  assert.equal(impOk.bundleVerified, true);
  assert.equal(impOk.imported, 2);
  assert.equal(impOk.rejected, 0);
  assert.equal((await storeB.listNotes()).length, 2);

  // 2. Re-importing same bundle skips duplicates cleanly
  const impDup = await storeB.importSignedBundle(JSON.stringify(bundle));
  assert.equal(impDup.ok, true);
  assert.equal(impDup.imported, 0);
  assert.equal(impDup.skippedDuplicates, 2);

  // 3. Tampering with bundle contents MUST reject entire bundle
  const storeC = new FieldNotesStore({ storage: makeMemoryStorage(), preferLocalStorage: true });
  const tamperedBundle = structuredClone(bundle);
  tamperedBundle.events[0].title = 'Evil Tampered Repeater';
  const impTampered = await storeC.importSignedBundle(JSON.stringify(tamperedBundle));
  assert.equal(impTampered.ok, false);
  assert.equal(impTampered.bundleVerified, false);
  assert.equal(impTampered.imported, 0);
  assert.equal((await storeC.listNotes()).length, 0);

  // 4. Even an unsigned wrapper with an XSS-signed event MUST reject unsafe HTML
  const kpA = await storeA.getKeypair();
  const xssSignedEvent = await signFieldNoteEvent(
    {
      schema: 'nosignal.fieldnotes.v2',
      id: 'fn_xss',
      poi_id: 'fn_xss',
      record_type: 'poi',
      domain: 'general',
      category: 'note',
      severity: 2,
      title: '<script>alert(1)</script>Bad',
      body_md: 'Injected',
      lat: 37.75,
      lon: -119.59,
      elevation: null,
      geohash: '9qd6w1b',
      created_at: 1760000000,
      observed_at: 1760000000,
      ttl_seconds: null,
      license: 'CC0-1.0',
      source_feed_id: 'local',
      trust_tier: 'community',
      attributes: {},
      notice: null,
      parent_ids: [],
      media: [],
    },
    kpA,
  );
  const impXss = await storeC.importSignedBundle({ events: [xssSignedEvent] });
  assert.equal(impXss.ok, false);
  assert.equal(impXss.imported, 0);
  assert.equal(impXss.rejected, 1);
  assert.match(impXss.errors[0], /unsafe HTML/i);
});
