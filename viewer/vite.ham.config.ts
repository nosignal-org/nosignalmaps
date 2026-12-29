import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';

function copyMaplibreWorker(): Plugin {
  return {
    name: 'copy-maplibre-worker',
    closeBundle() {
      const workerSrc = path.resolve(__dirname, 'node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs');
      if (fs.existsSync(workerSrc)) {
        const assetsDir = path.resolve(__dirname, 'dist-ham/assets');
        fs.mkdirSync(assetsDir, { recursive: true });
        fs.copyFileSync(workerSrc, path.join(assetsDir, 'maplibre-gl-worker.mjs'));
      }
    },
  };
}

function renameHamHtmlToIndex(): Plugin {
  return {
    name: 'rename-ham-html-to-index',
    enforce: 'post',
    generateBundle(_options, bundle) {
      const hamAsset = bundle['ham.html'];
      if (hamAsset) {
        hamAsset.fileName = 'index.html';
        delete bundle['ham.html'];
        bundle['index.html'] = hamAsset;
      }
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [renameHamHtmlToIndex(), copyMaplibreWorker()],
  esbuild: {
    legalComments: 'none',
  },
  build: {
    outDir: 'dist-ham',
    emptyOutDir: true,
    target: 'es2022',
    sourcemap: false,
    modulePreload: {
      polyfill: false,
    },
    rollupOptions: {
      input: 'ham.html',
      output: {
        manualChunks: {
          maplibre: ['maplibre-gl'],
        },
      },
    },
  },
  server: {
    port: 4174,
    strictPort: true,
  },
});
