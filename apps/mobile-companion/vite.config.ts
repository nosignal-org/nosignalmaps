import { defineConfig } from 'vite';

export default defineConfig({
  base: './',
  resolve: {
    dedupe: ['maplibre-gl'],
  },
  build: {
    outDir: 'dist',
    sourcemap: false
  }
});
