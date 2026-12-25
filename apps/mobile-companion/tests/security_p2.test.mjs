import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appRoot = path.resolve(__dirname, '..');

async function loadModules() {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'nsm-p2-sec-'));
  const registryOut = path.join(outDir, 'custom_ui_registry.mjs');
  const guardOut = path.join(outDir, 'deep_link_guard.mjs');
  await build({
    entryPoints: [
      path.join(appRoot, 'src/custom_ui_registry.ts'),
      path.join(appRoot, 'src/deep_link_guard.ts'),
    ],
    outdir: outDir,
    outExtension: { '.js': '.mjs' },
    bundle: true,
    format: 'esm',
    platform: 'neutral',
    target: 'es2022',
    plugins: [
      {
        name: 'stub-maplibre',
        setup(b) {
          b.onResolve({ filter: /^maplibre-gl$/ }, () => ({ path: 'maplibre-gl', namespace: 'stub' }));
          b.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
            contents: 'export default {}; export const addProtocol = () => {};',
            loader: 'js',
          }));
        },
      },
    ],
    logLevel: 'silent',
  });
  const registry = await import(pathToFileURL(registryOut).href);
  const guard = await import(pathToFileURL(guardOut).href);
  return { registry, guard, cleanup: () => fs.rmSync(outDir, { recursive: true, force: true }) };
}

function makeMemoryLocalStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v));
    },
    removeItem: (k) => {
      map.delete(k);
    },
    clear: () => map.clear(),
  };
}

function signDirectoryDoc(doc, privateKey, publicKey) {
  const spki = publicKey.export({ type: 'spki', format: 'der' });
  const pubHex = spki.subarray(spki.length - 32).toString('hex');

  const canonicalize = (val) => {
    if (Array.isArray(val)) return val.map(canonicalize);
    if (val && typeof val === 'object') {
      const out = {};
      for (const k of Object.keys(val).sort()) out[k] = canonicalize(val[k]);
      return out;
    }
    return val;
  };

  const unsigned = { ...doc };
  delete unsigned.signature;
  delete unsigned.signatureAlg;
  delete unsigned.publisherPubkey;

  const payload = Buffer.from(JSON.stringify(canonicalize(unsigned)), 'utf8');
  const sigHex = crypto.sign(null, payload, privateKey).toString('hex');

  return {
    signed: {
      ...unsigned,
      publisherPubkey: pubHex,
      signatureAlg: 'ed25519',
      signature: sigHex,
    },
    pubHex,
  };
}

function makeSampleDirectory(seq = 1) {
  return {
    schema: 'nosignalmaps.ui-directory.v1',
    directorySeq: seq,
    generatedAt: '2026-12-24T00:00:00Z',
    entries: [
      {
        id: 'alpine-rescue-hud',
        name: 'Alpine Rescue HUD',
        version: '1.2.0',
        author: 'NoSignal SAR',
        description: 'High-contrast alpine SAR layout',
        tags: ['sar', 'alpine'],
        profile: {
          schema: 'nosignalmaps.ui-profile.v1',
          id: 'alpine-rescue-hud',
          name: 'Alpine Rescue HUD',
          version: '1.2.0',
          baseProfile: 'hiking',
          display: {
            defaultTheme: 'dim-night',
            oledMode: true,
            batterySaver: false,
            disableBackdropBlur: false,
          },
          touch: { glovedMode: true, minTargetPx: 56 },
          tokens: {
            accent: '#38c985',
            accentContrast: '#0b0f14',
            bgPanel: '#0f1419',
            bgElevated: '#18212a',
            border: '#334155',
            textPrimary: '#f1f5f9',
            textMuted: '#cbd5e1',
            radiusPx: 12,
            fontScale: 1.0,
          },
          widgets: ['trail_card'],
        },
      },
    ],
  };
}

const loaded = await loadModules();

test.after(() => {
  loaded.cleanup();
});

test('UI directory Ed25519 verification: valid, tamper, wrong pubkey, unsigned fail-closed', async () => {
  const { verifyDirectorySignature } = loaded.registry;
  const kp1 = crypto.generateKeyPairSync('ed25519');
  const kp2 = crypto.generateKeyPairSync('ed25519');

  const base = makeSampleDirectory(5);
  const { signed, pubHex } = signDirectoryDoc(base, kp1.privateKey, kp1.publicKey);
  const wrongPubHex = kp2.publicKey.export({ type: 'spki', format: 'der' }).subarray(-32).toString('hex');

  // 1. Valid signature + pinned key passes
  const ok = await verifyDirectorySignature(signed, {
    expectedPubkeyHex: pubHex,
    requireSignature: true,
    minDirectorySeq: 5,
  });
  assert.equal(ok.ok, true);
  assert.equal(ok.verified, true);
  assert.equal(ok.publisherPubkey, pubHex);
  assert.equal(ok.directorySeq, 5);

  // 2. Tampered entry fails closed
  const tampered = structuredClone(signed);
  tampered.entries[0].name = 'Tampered HUD';
  const badTamper = await verifyDirectorySignature(tampered, {
    expectedPubkeyHex: pubHex,
    requireSignature: true,
  });
  assert.equal(badTamper.ok, false);

  // 3. Wrong pinned pubkey fails closed
  const badKey = await verifyDirectorySignature(signed, {
    expectedPubkeyHex: wrongPubHex,
    requireSignature: true,
  });
  assert.equal(badKey.ok, false);
  assert.match(badKey.error ?? '', /does not match pinned key/i);

  // 4. Unsigned directory fails closed when signature is required
  const badUnsigned = await verifyDirectorySignature(base, {
    requireSignature: true,
  });
  assert.equal(badUnsigned.ok, false);

  // 5. Rollback (directorySeq < minDirectorySeq) fails closed even with valid signature
  const { signed: olderSigned } = signDirectoryDoc(makeSampleDirectory(4), kp1.privateKey, kp1.publicKey);
  const rollback = await verifyDirectorySignature(olderSigned, {
    expectedPubkeyHex: pubHex,
    requireSignature: true,
    minDirectorySeq: 5,
  });
  assert.equal(rollback.ok, false);
  assert.match(rollback.error ?? '', /rollback/i);
});

test('CustomUiStore.refreshDirectory enforces signature on official URL and monotonic directorySeq', async () => {
  const { CustomUiStore, DEFAULT_COMMUNITY_DIRECTORY_URL } = loaded.registry;
  globalThis.localStorage = makeMemoryLocalStorage();

  const kp = crypto.generateKeyPairSync('ed25519');
  const kpOther = crypto.generateKeyPairSync('ed25519');
  const { signed: dirSeq7, pubHex } = signDirectoryDoc(makeSampleDirectory(7), kp.privateKey, kp.publicKey);
  const { signed: dirSeq6 } = signDirectoryDoc(makeSampleDirectory(6), kp.privateKey, kp.publicKey);
  const { signed: dirSeq8OtherKey } = signDirectoryDoc(
    makeSampleDirectory(8),
    kpOther.privateKey,
    kpOther.publicKey,
  );

  const mockFetch = (payload) => async () => ({
    ok: true,
    status: 200,
    text: async () => JSON.stringify(payload),
  });

  const store = new CustomUiStore({ expectedDirectoryPubkeyHex: pubHex });

  // 1. Unsigned official directory MUST fail closed
  const unsignedRes = await store.refreshDirectory(
    DEFAULT_COMMUNITY_DIRECTORY_URL,
    mockFetch(makeSampleDirectory(7)),
  );
  assert.equal(unsignedRes.ok, false);

  // 2. Signed seq=7 succeeds and persists seq=7
  const okRes = await store.refreshDirectory(DEFAULT_COMMUNITY_DIRECTORY_URL, mockFetch(dirSeq7));
  assert.equal(okRes.ok, true);
  assert.equal(okRes.verified, true);
  assert.equal(okRes.directorySeq, 7);
  assert.equal(store.getLastDirectorySeq(DEFAULT_COMMUNITY_DIRECTORY_URL), 7);

  // 3. Signed seq=6 rollback MUST be rejected
  const rollbackRes = await store.refreshDirectory(DEFAULT_COMMUNITY_DIRECTORY_URL, mockFetch(dirSeq6));
  assert.equal(rollbackRes.ok, false);
  assert.match(rollbackRes.error ?? '', /rollback/i);

  // 4. Signed seq=8 from untrusted key MUST be rejected
  const wrongKeyRes = await store.refreshDirectory(
    DEFAULT_COMMUNITY_DIRECTORY_URL,
    mockFetch(dirSeq8OtherKey),
  );
  assert.equal(wrongKeyRes.ok, false);
});

test('validateIncomingDeepLink validates schemes, payloads, and enforces confirmation', () => {
  const { validateIncomingDeepLink } = loaded.guard;
  const { encodeCompactCustomUiQr } = loaded.registry;

  const sampleProfile = makeSampleDirectory(1).entries[0].profile;
  const compactUri = encodeCompactCustomUiQr(sampleProfile);

  // Valid compact UI link requires confirmation and has no remote fetch
  const r1 = validateIncomingDeepLink(compactUri);
  assert.equal(r1.ok, true);
  assert.equal(r1.kind, 'custom_ui');
  assert.equal(r1.requiresConfirmation, true);
  assert.equal(r1.hasRemoteSource, false);

  // Valid GitHub remote UI source requires confirmation and flags hasRemoteSource
  const r2 = validateIncomingDeepLink('nosignalmaps://ui?v=1&src=nosignal-org%2Fsample-ui');
  assert.equal(r2.ok, true);
  assert.equal(r2.kind, 'custom_ui');
  assert.equal(r2.requiresConfirmation, true);
  assert.equal(r2.hasRemoteSource, true);

  // Public HTTP src= blocked by validator
  const badHttpSrc = validateIncomingDeepLink('nosignalmaps://ui?v=1&src=http%3A%2F%2Fevil.example%2Fui.json');
  assert.equal(badHttpSrc.ok, false);

  // Disallowed schemes rejected
  for (const bad of [
    'javascript:alert(1)',
    'https://evil.example/payload',
    'file:///etc/passwd',
    'nosignalmaps://user:pass@m?v=1',
    'nosignalmaps://ui?v=1&c=bad\nheader',
    `nosignalmaps://m?v=1&x=${'a'.repeat(4200)}`,
  ]) {
    const res = validateIncomingDeepLink(bad);
    assert.equal(res.ok, false, `Expected rejection for ${bad.slice(0, 40)}`);
  }

  // Valid mission drop link
  const m = validateIncomingDeepLink('nosignalmaps://m?v=1&id=abc123');
  assert.equal(m.ok, true);
  assert.equal(m.kind, 'mission_drop');
  assert.equal(m.requiresConfirmation, true);
});
