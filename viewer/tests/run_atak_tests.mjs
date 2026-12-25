import { build } from 'esbuild';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = resolve(fileURLToPath(new URL('.', import.meta.url)));
const outDir = mkdtempSync(join(tmpdir(), 'nosignal-atak-test-'));
const outFile = join(outDir, 'atak_mbtiles_and_bridge.test.mjs');

const mockTerrainProtoPlugin = {
  name: 'mock-terrain-proto',
  setup(b) {
    b.onResolve({ filter: /terrain_relief_proto$/ }, () => ({
      path: 'terrain_relief_proto',
      namespace: 'mock-relief',
    }));
    b.onLoad({ filter: /.*/, namespace: 'mock-relief' }, () => ({
      contents: `
        export async function renderStyledReliefTilePng(z, x, y) {
          const buf = new Uint8Array(64);
          buf.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], 0);
          buf[8] = z & 0xff;
          buf[9] = x & 0xff;
          buf[10] = y & 0xff;
          return buf.buffer;
        }
      `,
      loader: 'js',
    }));
  },
};

try {
  await build({
    entryPoints: [join(__dirname, 'atak_mbtiles_and_bridge.ts')],
    outfile: outFile,
    bundle: true,
    format: 'esm',
    platform: 'node',
    target: 'node22',
    plugins: [mockTerrainProtoPlugin],
  });
  execFileSync(process.execPath, ['--test', outFile], {
    stdio: 'inherit',
    env: { ...process.env, TERRAZIM_VIEWER_ROOT: resolve(__dirname, '..') },
  });
} finally {
  rmSync(outDir, { recursive: true, force: true });
}
