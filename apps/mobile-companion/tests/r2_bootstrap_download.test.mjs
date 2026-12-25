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
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'nsm-r2-bootstrap-'));
  await build({
    entryPoints: [
      path.join(appRoot, 'src/download_url_resolver.ts'),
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

  const resolver = await import(pathToFileURL(path.join(outDir, 'download_url_resolver.mjs')).href);
  const origin = await import(pathToFileURL(path.join(outDir, 'origin_catalog.mjs')).href);
  return {
    resolver,
    origin,
    cleanup: () => fs.rmSync(outDir, { recursive: true, force: true }),
  };
}

const loaded = await loadModules();

test.after(() => {
  loaded.cleanup();
});

test('isValidDownloadUrl rejects fabricated bootstrap /downloads/ URLs and allows custom R2 mirrors', () => {
  const { isValidDownloadUrl } = loaded.resolver;

  assert.equal(isValidDownloadUrl('https://bootstrap.nosignalmaps.com/downloads/nosignal_streets_us_ut_2026-12.zim'), false);
  assert.equal(isValidDownloadUrl('https://bootstrap.nosignalmaps.com/v1/catalog.json/downloads/foo.zim'), false);
  assert.equal(isValidDownloadUrl(''), false);
  assert.equal(isValidDownloadUrl(undefined), false);
  assert.equal(isValidDownloadUrl('https://maps.nosignalmaps.com/packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim'), true);
  assert.equal(isValidDownloadUrl('http://192.168.1.50:8093/downloads/sample.zim'), true);
});

test('buildPublicHttpMirrorCandidates supports explicit url/idx_url, nested r2Key, and flat httpMirrors without 404 bootstrap fallback', () => {
  const { buildPublicHttpMirrorCandidates } = loaded.resolver;

  const mirrors = [
    { id: 'secondary', label: 'Archive Mirror', url: 'https://archive.example.org/packs/', priority: 30 },
    { id: 'primary-r2', label: 'Cloudflare R2', url: 'https://maps.nosignalmaps.com/', priority: 10 },
  ];

  // Case 1: Pack from bootstrap catalog with r2Key + sliceable, no explicit url
  const nestedPack = {
    filename: 'nosignal_streets_us_ut_2026-12.zim',
    url: 'https://bootstrap.nosignalmaps.com/downloads/nosignal_streets_us_ut_2026-12.zim',
    idxUrl: undefined,
    r2Key: '/packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim',
    sliceable: true,
  };
  const c1 = buildPublicHttpMirrorCandidates(nestedPack, mirrors);
  assert.equal(c1.some((c) => c.url.includes('bootstrap.nosignalmaps.com')), false);
  assert.equal(c1[0].tierLabel, 'Cloudflare R2');
  assert.equal(c1[0].url, 'https://maps.nosignalmaps.com/packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim');
  assert.equal(c1[0].idxUrl, 'https://maps.nosignalmaps.com/packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim.idx');
  assert.equal(c1[1].url, 'https://maps.nosignalmaps.com/nosignal_streets_us_ut_2026-12.zim');
  assert.equal(c1[2].tierLabel, 'Archive Mirror');
  assert.equal(c1[2].url, 'https://archive.example.org/packs/packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim');

  // Case 2: Pack with explicit public url & idxUrl goes first and deduplicates matching mirror URL
  const explicitPack = {
    filename: 'nosignal_terrain_us_ut.zim',
    url: 'https://maps.nosignalmaps.com/nosignal_terrain_us_ut.zim',
    idxUrl: 'https://maps.nosignalmaps.com/nosignal_terrain_us_ut.zim.idx',
    sliceable: true,
  };
  const c2 = buildPublicHttpMirrorCandidates(explicitPack, [mirrors[1]]);
  assert.equal(c2.length, 1);
  assert.equal(c2[0].url, 'https://maps.nosignalmaps.com/nosignal_terrain_us_ut.zim');
  assert.equal(c2[0].idxUrl, 'https://maps.nosignalmaps.com/nosignal_terrain_us_ut.zim.idx');
});

test('packSupportsRangeSlice enables HTTP 206 slicing for both explicit idxUrl and sliceable+httpMirrors', () => {
  const { packSupportsRangeSlice } = loaded.resolver;
  const mirrors = [{ id: 'r2', label: 'R2', url: 'https://maps.nosignalmaps.com', priority: 10 }];

  assert.equal(
    packSupportsRangeSlice(
      { filename: 'a.zim', url: '', idxUrl: undefined, sliceable: true },
      mirrors,
    ),
    true,
  );
  assert.equal(
    packSupportsRangeSlice(
      { filename: 'b.zim', url: 'https://maps.nosignalmaps.com/b.zim', idxUrl: 'https://maps.nosignalmaps.com/b.zim.idx' },
      [],
    ),
    true,
  );
  assert.equal(
    packSupportsRangeSlice(
      { filename: 'c.zim', url: '', idxUrl: undefined, sliceable: false },
      mirrors,
    ),
    false,
  );
  assert.equal(
    packSupportsRangeSlice(
      { filename: 'd.zim', url: '', idxUrl: undefined, sliceable: true },
      [],
    ),
    false,
  );
});

test('resolveOffLanDownloadOrder prefers direct HTTPS R2 mirror before Iroh P2P on full downloads and keeps P2P fallback', () => {
  const { resolveOffLanDownloadOrder } = loaded.resolver;

  // Off-LAN full download with R2 mirrors + meshSeeds: R2 HTTPS first, Iroh P2P fallback
  assert.deepEqual(
    resolveOffLanDownloadOrder({
      hasPublicHttpCandidates: true,
      hasMeshSeeds: true,
      hasBlake3Root: true,
      isRangeSlice: false,
    }),
    ['http_mirror', 'iroh_p2p'],
  );

  // Range slice never runs full-pack Iroh P2P
  assert.deepEqual(
    resolveOffLanDownloadOrder({
      hasPublicHttpCandidates: true,
      hasMeshSeeds: true,
      hasBlake3Root: true,
      isRangeSlice: true,
    }),
    ['http_mirror'],
  );

  // When no public HTTP mirrors exist, falls back cleanly to Iroh P2P
  assert.deepEqual(
    resolveOffLanDownloadOrder({
      hasPublicHttpCandidates: false,
      hasMeshSeeds: true,
      hasBlake3Root: true,
      isRangeSlice: false,
    }),
    ['iroh_p2p'],
  );
});

test('evaluateAppUpdateStatus surfaces updateAvailable when client_versions.map_ios.latest exceeds 0.1.0', () => {
  const { evaluateAppUpdateStatus } = loaded.origin;
  const st = evaluateAppUpdateStatus('0.1.0', {
    latest: '0.1.1',
    min_recommended: '0.1.0',
    min_seed_gate: '0.1.0',
    release_url: 'https://nosignalmaps.com/testflight',
    notes: 'Build 5',
  });
  assert.equal(st.updateAvailable, true);
  assert.equal(st.upgradeRecommended, false);
  assert.equal(st.upgradeRequired, false);
  assert.equal(st.releaseUrl, 'https://nosignalmaps.com/testflight');
});
