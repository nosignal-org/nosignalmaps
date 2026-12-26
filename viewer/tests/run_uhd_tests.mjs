import { build } from 'esbuild';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = resolve(fileURLToPath(new URL('.', import.meta.url)));
const outDir = mkdtempSync(join(tmpdir(), 'nosignal-viewer-test-'));
const outFile = join(outDir, 'uhd_terrain_overlay.test.mjs');
const zipSecOutFile = join(outDir, 'zip_lite_security.test.mjs');
const osmStarterOutFile = join(outDir, 'osm_starter.test.mjs');

const mockMaplibrePlugin = {
  name: 'mock-maplibre',
  setup(b) {
    b.onResolve({ filter: /^maplibre-gl$/ }, () => ({
      path: 'maplibre-gl',
      namespace: 'mock',
    }));
    b.onLoad({ filter: /^maplibre-gl$/, namespace: 'mock' }, () => ({
      contents: `
        export const protocols = {};
        export default {
          addProtocol(name, fn) { protocols[name] = fn; },
          removeProtocol(name) { delete protocols[name]; },
        };
      `,
      loader: 'js',
    }));
    b.onResolve({ filter: /^maplibre-contour$/ }, () => ({
      path: 'maplibre-contour',
      namespace: 'mock-contour',
    }));
    b.onLoad({ filter: /^maplibre-contour$/, namespace: 'mock-contour' }, () => ({
      contents: `
        export default {
          DemSource: class DemSource {
            constructor(opts) {
              this.opts = opts;
              this.manager = {};
            }
            setupMaplibre() {}
            contourProtocolUrl(cfg) {
              return 'contour://' + encodeURIComponent(JSON.stringify({ maxzoom: this.opts.maxzoom, thresholds: cfg.thresholds }));
            }
          }
        };
      `,
      loader: 'js',
    }));
  },
};

try {
  await build({
    entryPoints: [join(__dirname, 'uhd_terrain_overlay.ts')],
    outfile: outFile,
    bundle: true,
    format: 'esm',
    platform: 'node',
    target: 'node22',
    plugins: [mockMaplibrePlugin],
  });
  await build({
    entryPoints: [join(__dirname, 'zip_lite_security.ts')],
    outfile: zipSecOutFile,
    bundle: true,
    format: 'esm',
    platform: 'node',
    target: 'node22',
  });
  await build({
    entryPoints: [join(__dirname, 'osm_starter.ts')],
    outfile: osmStarterOutFile,
    bundle: true,
    format: 'esm',
    platform: 'node',
    target: 'node22',
    plugins: [mockMaplibrePlugin],
  });
  execFileSync(process.execPath, ['--test', outFile, zipSecOutFile, osmStarterOutFile], { stdio: 'inherit' });
} finally {
  rmSync(outDir, { recursive: true, force: true });
}
