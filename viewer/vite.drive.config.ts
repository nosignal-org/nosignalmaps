import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';

function copyMaplibreWorker(): Plugin {
  return {
    name: 'copy-maplibre-worker',
    closeBundle() {
      const workerSrc = path.resolve(__dirname, 'node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs');
      if (fs.existsSync(workerSrc)) {
        const assetsDir = path.resolve(__dirname, 'dist-drive/assets');
        fs.mkdirSync(assetsDir, { recursive: true });
        fs.copyFileSync(workerSrc, path.join(assetsDir, 'maplibre-gl-worker.mjs'));
      }
    },
  };
}

function renameDriveHtmlToIndex(): Plugin {
  return {
    name: 'rename-drive-html-to-index',
    enforce: 'post',
    generateBundle(_options, bundle) {
      const asset = bundle['drive.html'];
      if (asset) {
        asset.fileName = 'index.html';
        delete bundle['drive.html'];
        bundle['index.html'] = asset;
      }
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [renameDriveHtmlToIndex(), copyMaplibreWorker()],
  build: {
    outDir: 'dist-drive',
    emptyOutDir: true,
    target: 'es2022',
    sourcemap: false,
    rollupOptions: {
      input: 'drive.html',
      output: {
        manualChunks: {
          maplibre: ['maplibre-gl'],
        },
      },
    },
  },
  server: {
    port: 4176,
    strictPort: true,
  },
});
