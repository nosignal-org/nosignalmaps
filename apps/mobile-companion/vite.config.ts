import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';

function copyMaplibreWorker(): Plugin {
  let rootDir = process.cwd();
  let outDir = 'dist';
  return {
    name: 'copy-maplibre-worker',
    configResolved(config) {
      rootDir = config.root;
      outDir = path.resolve(config.root, config.build.outDir);
    },
    closeBundle() {
      const workerSrc = path.resolve(rootDir, 'node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs');
      if (fs.existsSync(workerSrc)) {
        const assetsDir = path.join(outDir, 'assets');
        fs.mkdirSync(assetsDir, { recursive: true });
        fs.copyFileSync(workerSrc, path.join(assetsDir, 'maplibre-gl-worker.mjs'));
      }
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [copyMaplibreWorker()],
  resolve: {
    dedupe: ['maplibre-gl'],
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
});
