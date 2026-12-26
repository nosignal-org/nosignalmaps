import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';

const UNUSED_MAPLIBRE_SELECTORS = [
  'maplibregl-ctrl-logo',
  'maplibregl-ctrl-geolocate',
  'maplibregl-user-location',
  'maplibregl-ctrl-globe',
  'maplibregl-ctrl-fullscreen',
  'maplibregl-ctrl-shrink',
  'maplibregl-pseudo-fullscreen',
  'maplibregl-ctrl-terrain',
  'maplibregl-ctrl-attrib',
  'maplibregl-attrib-empty',
  'maplibregl-ctrl-scale',
  'maplibregl-cooperative-gesture',
  'maplibregl-crosshair',
  'maplibregl-popup-track-pointer',
  'maplibregl-boxzoom',
  'maplibregl-ctrl-bottom-left',
  'maplibregl-ctrl-bottom-right',
  'maplibregl-ctrl-top-left',
  'maplibregl-touch-drag-pan',
  'maplibregl-touch-zoom-rotate',
  'maplibregl-spin',
  'maplibregl-popup-anchor-top-left',
  'maplibregl-popup-anchor-top-right',
  'maplibregl-popup-anchor-bottom-left',
  'maplibregl-popup-anchor-bottom-right',
];

function isUnusedMaplibreSelector(selector: string): boolean {
  return UNUSED_MAPLIBRE_SELECTORS.some((token) => selector.includes(token));
}

function pruneUnusedMaplibreCss(css: string): string {
  const out: string[] = [];
  const n = css.length;
  let i = 0;

  while (i < n) {
    const start = i;
    let depth = 0;
    let quote = '';

    while (i < n) {
      const ch = css[i];
      if (quote) {
        if (ch === '\\') {
          i += 2;
          continue;
        }
        if (ch === quote) quote = '';
        i += 1;
        continue;
      }
      if (ch === '"' || ch === "'") {
        quote = ch;
        i += 1;
        continue;
      }
      if (ch === '{') {
        depth += 1;
      } else if (ch === '}') {
        depth -= 1;
        if (depth === 0) {
          i += 1;
          break;
        }
      } else if (ch === ';' && depth === 0) {
        i += 1;
        break;
      }
      i += 1;
    }

    const block = css.slice(start, i);
    const braceIdx = block.indexOf('{');
    if (braceIdx === -1) {
      out.push(block);
      continue;
    }

    const header = block.slice(0, braceIdx);
    const body = block.slice(braceIdx);

    if (header.startsWith('@media')) {
      if (header.includes('forced-colors:active')) continue;
      if (header.trim() === '@media screen' && body.includes('.maplibregl-ctrl-attrib')) continue;
      if (body.includes('.maplibregl-cooperative-gesture-screen')) continue;
      out.push(block);
      continue;
    }

    if (header.startsWith('@keyframes') && (header.includes('maplibregl-user-location') || header.includes('maplibregl-spin'))) {
      continue;
    }

    if (header.startsWith('@')) {
      out.push(block);
      continue;
    }

    if (!isUnusedMaplibreSelector(header)) {
      out.push(block);
      continue;
    }

    const keptSelectors = header
      .split(',')
      .map((s) => s.trim())
      .filter((s) => s.length > 0 && !isUnusedMaplibreSelector(s));

    if (keptSelectors.length > 0) {
      out.push(`${keptSelectors.join(',')}${body}`);
    }
  }

  return out.join('');
}

function minifyJsonFilesInDir(dir: string): void {
  if (!fs.existsSync(dir)) return;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      minifyJsonFilesInDir(full);
    } else if (entry.name.endsWith('.json') || entry.name.endsWith('.geojson')) {
      const raw = fs.readFileSync(full, 'utf8');
      const compact = JSON.stringify(JSON.parse(raw));
      if (compact.length < raw.length) {
        fs.writeFileSync(full, compact, 'utf8');
      }
    }
  }
}

function compactViewerDist(): Plugin {
  let outDir = 'dist';
  return {
    name: 'compact-viewer-dist',
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir);
    },
    transformIndexHtml(html) {
      return html
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/\s*\n\s*/g, ' ')
        .replace(/>\s+</g, '><')
        .replace(/[ \t]{2,}/g, ' ')
        .replace(/\s+>/g, '>')
        .replace(/\s+\/>/g, '/>')
        .trim();
    },
    generateBundle(_opts, bundle) {
      for (const item of Object.values(bundle)) {
        if (item.type === 'asset' && item.fileName.endsWith('.css') && typeof item.source === 'string') {
          item.source = pruneUnusedMaplibreCss(item.source)
            .replace(/:\s+/g, ':')
            .replace(/,\s+/g, ',');
        }
      }
    },
    closeBundle() {
      minifyJsonFilesInDir(outDir);
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [compactViewerDist()],
  esbuild: {
    legalComments: 'none',
    drop: ['debugger'],
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'esnext',
    sourcemap: false,
    modulePreload: {
      polyfill: false,
    },
    rollupOptions: {
      output: {
        manualChunks: {
          maplibre: ['maplibre-gl'],
        },
      },
    },
  },
  server: {
    port: 4173,
    strictPort: true,
  },
});
