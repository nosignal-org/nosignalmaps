import { defineConfig, type Plugin } from 'vite';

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
  plugins: [renameHamHtmlToIndex()],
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
