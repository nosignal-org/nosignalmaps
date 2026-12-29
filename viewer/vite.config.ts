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
  'maplibregl-user-location-dot',
  '[dir=rtl]',
  ':fullscreen',
  '::-moz-focus-inner',
  'focus:not(:focus-visible)',
  'focus:focus-visible',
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

function shortenInternalCssVars(css: string, rootDir: string): string {
  const referenced = new Set<string>();
  const scanFile = (file: string) => {
    if (!fs.existsSync(file)) return;
    for (const m of fs.readFileSync(file, 'utf8').matchAll(/--[a-zA-Z0-9_-]+/g)) {
      referenced.add(m[0]);
    }
  };
  scanFile(path.join(rootDir, 'index.html'));
  const walkTs = (dir: string) => {
    if (!fs.existsSync(dir)) return;
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) walkTs(full);
      else if (e.name.endsWith('.ts')) scanFile(full);
    }
  };
  walkTs(path.join(rootDir, 'src'));

  const counts = new Map<string, number>();
  for (const m of css.matchAll(/--[a-zA-Z0-9_-]+/g)) {
    if (!referenced.has(m[0])) counts.set(m[0], (counts.get(m[0]) ?? 0) + 1);
  }
  const renameable = [...counts.entries()]
    .filter(([name]) => name.length > 4)
    .sort((a, b) => b[1] * b[0].length - a[1] * a[0].length);
  const map = new Map<string, string>();
  const alphabet = 'abcdefghijklmnopqrstuvwxyz';
  renameable.forEach(([name], idx) => {
    const short = idx < 26 ? `--${alphabet[idx]}` : `--${alphabet[Math.floor(idx / 26) - 1]}${alphabet[idx % 26]}`;
    map.set(name, short);
  });
  return css.replace(/--[a-zA-Z0-9_-]+/g, (m) => map.get(m) ?? m);
}

const INTERNAL_CSS_CLASSES: readonly string[] = [
  'tool-btn', 'boundaries-popup-grid', 'tactical-drawer', 'mission-pill', 'field-select',
  'slider-row', 'group-label', 'check-row', 'status-hint', 'field-input',
  'uip-incli-toggle-btn', 'panel-group', 'composer-fit-btn', 'mission-title-wrap',
  'uip-section-label', 'mission-btn-row', 'boundaries-legend-toggle', 'uip-trail-card-head',
  'uip-section', 'uip-swatch', 'uip-hud', 'boundaries-popup-badge', 'terracotta-outline',
  'boundaries-legend-disclaimer', 'attr-section-title', 'boundaries-popup-disclaimer',
  'icon-btn', 'mission-stock-qr-toggle', 'boundaries-swatch-label', 'boundaries-popup-agency',
  'attr-tag', 'boundaries-popup-desig', 'boundaries-legend-meta', 'uip-incli-readout',
  'mission-head', 'terrain-3d-badge', 'bullseye-pin-row', 'boundaries-popup',
  'boundaries-layer-chk', 'uip-btn-row', 'mission-qr-meta-row', 'header-mode-row',
  'atak-card', 'los-pill', 'solar-date-row', 'boundaries-legend-header', 'uip-stat-grid',
  'mission-field', 'attr-fab', 'mission-est-grid', 'mission-est-foot', 'bullseye-actions',
  'uip-incli-head-actions', 'boundaries-swatch-list', 'composer-row', 'bullseye-budget',
  'boundaries-popup-head', 'attr-list', 'attr-brand-note', 'tel-item', 'leg-chip',
  'brand-mark', 'boundaries-map-popup', 'uip-incli-wrap', 'bullseye-empty',
  'uip-incli-show-pill', 'bullseye-toggle-row', 'vs-param-grid', 'uip-incli-svg',
  'uip-chip-grid', 'composer-row-right', 'composer-kind', 'bullseye-body', 'atak-head',
  'seg-btn', 'route-filter-grid', 'bullseye-ring-chk', 'vs-num-field', 'atak-actions',
  'bullseye-uhd-row', 'terrain-3d-head', 'over-budget', 'composer-header', 'bullseye-rm-btn',
  'uip-hazard-row', 'mission-checks', 'los-title-wrap', 'header-top-row', 'needs-pack',
  'uip-cache-dot', 'store-cta-btn', 'composer-list', 'compact-chart', 'bullseye-pins',
  'uip-file-btn', 'los-controls', 'attr-card', 'attr-body', 'atak-desc', 'los-header',
  'brand-row', 'uip-head', 'batt-chk', 'bullseye-rings', 'bullseye-ring-row', 'los-metrics',
  'los-metric', 'los-head', 'los-chart-wrap', 'composer-focus-btn',
];

function buildClassRenameMap(): Map<string, string> {
  const m = new Map<string, string>();
  const first = 'abcdefghijklmnopqrstuvwxyz';
  const second = 'abcdefghijklmnopqrstuvwxyz0123456789';
  INTERNAL_CSS_CLASSES.forEach((cls, idx) => {
    if (idx < 26) m.set(cls, `_${first[idx]}`);
    else if (idx < 52) m.set(cls, `z${first[idx - 26]}`);
    else m.set(cls, `q${second[(idx - 52) % 36]}${idx >= 88 ? Math.floor((idx - 52) / 36) : ''}`);
  });
  return m;
}

const CLASS_RENAME_MAP = buildClassRenameMap();
const CLASS_ALT = INTERNAL_CSS_CLASSES.slice().sort((a, b) => b.length - a.length).join('|');
const CSS_CLASS_RE = new RegExp(`\\.(${CLASS_ALT})(?![a-zA-Z0-9_-])`, 'g');
const TOKEN_CLASS_RE = new RegExp(`(?<![a-zA-Z0-9_-])(${CLASS_ALT})(?![a-zA-Z0-9_-])`, 'g');

function mergeDuplicateCssRules(css: string): string {
  // Merge adjacent/duplicate top-level rules outside @media/@keyframes
  const blocks: string[] = [];
  let i = 0;
  const n = css.length;
  while (i < n) {
    const start = i;
    let depth = 0;
    let quote = '';
    while (i < n) {
      const ch = css[i];
      if (quote) {
        if (ch === '\\') { i += 2; continue; }
        if (ch === quote) quote = '';
        i += 1;
        continue;
      }
      if (ch === '"' || ch === "'") { quote = ch; i += 1; continue; }
      if (ch === '{') depth += 1;
      else if (ch === '}') {
        depth -= 1;
        if (depth === 0) { i += 1; break; }
      } else if (ch === ';' && depth === 0) { i += 1; break; }
      i += 1;
    }
    blocks.push(css.slice(start, i));
  }
  const bodyToIdx = new Map<string, number>();
  const out: Array<{ sel: string; body: string } | { raw: string }> = [];
  for (const b of blocks) {
    const bi = b.indexOf('{');
    if (bi === -1 || b.startsWith('@')) {
      out.push({ raw: b });
      continue;
    }
    const sel = b.slice(0, bi);
    const body = b.slice(bi);
    const prev = bodyToIdx.get(body);
    if (prev !== undefined && 'sel' in out[prev]) {
      // Only merge if no intervening rule overlaps or if safe exact body match at end
      (out[prev] as { sel: string; body: string }).sel += `,${sel}`;
    } else {
      bodyToIdx.set(body, out.length);
      out.push({ sel, body });
    }
  }
  return out.map((x) => ('raw' in x ? x.raw : `${x.sel}${x.body}`)).join('');
}

function shortenCssClassesInDist(dir: string): void {
  if (!fs.existsSync(dir)) return;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      shortenCssClassesInDist(full);
    } else if (entry.name.endsWith('.css')) {
      const raw = fs.readFileSync(full, 'utf8');
      const out = raw.replace(CSS_CLASS_RE, (_, c) => `.${CLASS_RENAME_MAP.get(c) ?? c}`);
      if (out !== raw) fs.writeFileSync(full, out, 'utf8');
    } else if (entry.name === 'index.html') {
      const raw = fs.readFileSync(full, 'utf8');
      // Only touch class="..." or class=... attributes (NEVER id= or data-testid=)
      const out = raw.replace(/\bclass=(?:"([^"]*)"|([A-Za-z0-9_-]+))/g, (fullMatch, quoted, bare) => {
        const val = (quoted ?? bare) as string;
        const rep = val.replace(TOKEN_CLASS_RE, (m) => CLASS_RENAME_MAP.get(m) ?? m);
        if (rep === val) return fullMatch;
        return quoted !== undefined ? `class="${rep}"` : `class=${rep}`;
      });
      if (out !== raw) fs.writeFileSync(full, out, 'utf8');
    } else if (entry.name.startsWith('index-') && entry.name.endsWith('.js')) {
      const raw = fs.readFileSync(full, 'utf8');
      const out = raw.replace(TOKEN_CLASS_RE, (m) => CLASS_RENAME_MAP.get(m) ?? m);
      if (out !== raw) fs.writeFileSync(full, out, 'utf8');
    }
  }
}

function compactViewerDist(): Plugin {
  let outDir = 'dist';
  let rootDir = process.cwd();
  return {
    name: 'compact-viewer-dist',
    configResolved(config) {
      rootDir = config.root;
      outDir = path.resolve(config.root, config.build.outDir);
    },
    transformIndexHtml(html) {
      return html
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/\s*\n\s*/g, ' ')
        .replace(/>\s+</g, '><')
        .replace(/[ \t]{2,}/g, ' ')
        .replace(/<(input|meta|link|br|hr|img)\b([^>]*?)\s*\/>/gi, '<$1$2>')
        .replace(/\s+>/g, '>')
        .replace(/\s+\/>/g, '/>')
        .replace(
          /\b(id|class|type|for|role|value|min|max|step|maxlength|autocomplete|data-testid|data-theme|data-tier|data-ui-mode|aria-pressed|aria-expanded|aria-hidden|aria-modal|aria-haspopup|aria-controls|aria-labelledby)="([A-Za-z0-9_.-]+)"(?![/])/g,
          '$1=$2',
        )
        .trim();
    },
    generateBundle(_opts, bundle) {
      for (const item of Object.values(bundle)) {
        if (item.type === 'asset' && item.fileName.endsWith('.css') && typeof item.source === 'string') {
          const hex2 = (n: number) => Math.max(0, Math.min(255, Math.round(n))).toString(16).padStart(2, '0');
          const pruned = pruneUnusedMaplibreCss(item.source)
            .replace(/:\s+/g, ':')
            .replace(/,\s+/g, ',')
            .replace(/rgba\((\d+),(\d+),(\d+),([0-9.]+)\)/g, (_, r, g, b, a) => {
              return `#${hex2(+r)}${hex2(+g)}${hex2(+b)}${hex2(+a * 255)}`;
            })
            .replace(/rgb\((\d+),(\d+),(\d+)\)/g, (_, r, g, b) => `#${hex2(+r)}${hex2(+g)}${hex2(+b)}`)
            .replace(/#([0-9a-fA-F])\1([0-9a-fA-F])\2([0-9a-fA-F])\3\b/g, '#$1$2$3');
          item.source = mergeDuplicateCssRules(
            shortenInternalCssVars(pruned, rootDir)
              .replace(/rgb\(0 0 0\/0\)/g, '#0000')
              .replace(/\b0px\b/g, '0')
              .replace(/(?<=[: ,\-(])0\.(\d)/g, '.$1')
              .replace(/\bfont-weight:bold\b/g, 'font-weight:700')
              .replace(/\bborder:none\b/g, 'border:0')
              .replace(/\boutline:none\b/g, 'outline:0')
              .replace(/#([0-9a-fA-F])\1([0-9a-fA-F])\2([0-9a-fA-F])\3([0-9a-fA-F])\4\b/g, '#$1$2$3$4'),
          );
        }
      }
    },
    closeBundle() {
      minifyJsonFilesInDir(outDir);
      shortenCssClassesInDist(outDir);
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
