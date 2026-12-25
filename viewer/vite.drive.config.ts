import { defineConfig, type Plugin } from 'vite';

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
  plugins: [renameDriveHtmlToIndex()],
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
