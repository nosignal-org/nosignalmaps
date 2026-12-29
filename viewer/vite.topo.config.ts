import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';

function renameTopoHtmlToIndex(): Plugin {
  return {
    name: 'rename-topo-html-to-index',
    enforce: 'post',
    generateBundle(_options, bundle) {
      const asset = bundle['topo.html'];
      if (asset) {
        asset.fileName = 'index.html';
        delete bundle['topo.html'];
        bundle['index.html'] = asset;
      }
    },
  };
}

function copyTopoOfflineFonts(): Plugin {
  return {
    name: 'copy-topo-offline-fonts',
    closeBundle() {
      const srcDir = path.resolve(__dirname, 'topo-assets/fonts');
      const dstDir = path.resolve(__dirname, 'dist-topo/fonts');
      if (fs.existsSync(srcDir)) {
        fs.mkdirSync(dstDir, { recursive: true });
        fs.cpSync(srcDir, dstDir, { recursive: true });
      }
      const workerSrc = path.resolve(__dirname, 'node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs');
      if (fs.existsSync(workerSrc)) {
        const assetsDir = path.resolve(__dirname, 'dist-topo/assets');
        fs.mkdirSync(assetsDir, { recursive: true });
        fs.copyFileSync(workerSrc, path.join(assetsDir, 'maplibre-gl-worker.mjs'));
      }
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [renameTopoHtmlToIndex(), copyTopoOfflineFonts()],
  build: {
    outDir: 'dist-topo',
    emptyOutDir: true,
    target: 'es2022',
    sourcemap: false,
    rollupOptions: {
      input: 'topo.html',
      output: {
        manualChunks: {
          maplibre: ['maplibre-gl'],
        },
      },
    },
  },
  server: {
    port: 4175,
    strictPort: true,
  },
});
