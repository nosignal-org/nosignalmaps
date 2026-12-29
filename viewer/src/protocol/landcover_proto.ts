/**
 * Custom MapLibre GL protocol (`terrazim-clutter://`) decoding 4-bit categorical
 * landcover/RF-clutter PNG tiles (`tiles/rf-clutter/{z}/{x}/{y}.png`) into
 * theme-aware T.REX/USGS-inspired woodland, water, wetland, rock, and urban shading.
 *
 * Classes match `terrazim/zim/ham_pack.py` RF_CLUTTER_CLASSES:
 *   0: open, 1: water, 2: shrub, 3: forest, 4: suburban,
 *   5: urban, 6: wetland, 7: bare_rock_sand, 8: snow_ice
 */
import * as maplibregl from 'maplibre-gl';
import type { ReliefThemeMode } from './terrain_relief_proto';

export interface LandcoverArchiveOpts {
  baseUrl: string;
  bounds?: [number, number, number, number];
  tileTemplate?: string;
  minZoom?: number;
  maxZoom?: number;
}

interface ResolvedLandcoverArchive {
  baseUrl: string;
  bounds: [number, number, number, number];
  tileTemplate: string;
  minZoom: number;
  maxZoom: number;
}

type RgbaTuple = readonly [number, number, number, number];

const LUT_PAPER: ReadonlyArray<RgbaTuple> = [
  [0, 0, 0, 0],           // 0: open (let archival cream paper show through)
  [174, 217, 242, 200],   // 1: water (#aed9f2)
  [214, 228, 192, 138],   // 2: shrub (soft sage-olive)
  [184, 216, 166, 178],   // 3: forest (classic USGS/T.REX pale woodland green)
  [224, 219, 210, 145],   // 4: suburban
  [204, 198, 188, 185],   // 5: urban (muted town-core tint)
  [188, 226, 218, 175],   // 6: wetland (soft blue-green)
  [230, 221, 204, 128],   // 7: bare_rock_sand (warm alpine granite/sand)
  [242, 248, 252, 215],   // 8: snow_ice
];

const LUT_NIGHT: ReadonlyArray<RgbaTuple> = [
  [0, 0, 0, 0],           // 0: open
  [21, 44, 64, 190],      // 1: water
  [28, 44, 34, 140],      // 2: shrub
  [26, 54, 36, 175],      // 3: forest
  [38, 44, 52, 150],      // 4: suburban
  [48, 54, 64, 185],      // 5: urban
  [22, 48, 48, 170],      // 6: wetland
  [40, 36, 32, 125],      // 7: bare_rock_sand
  [46, 59, 70, 195],      // 8: snow_ice
];

const LUT_RED_LIGHT: ReadonlyArray<RgbaTuple> = [
  [0, 0, 0, 0],           // 0: open (true OLED black)
  [32, 4, 4, 170],        // 1: water
  [42, 6, 6, 130],        // 2: shrub
  [59, 8, 8, 165],        // 3: forest
  [72, 10, 10, 150],      // 4: suburban
  [88, 12, 12, 185],      // 5: urban
  [48, 6, 6, 155],        // 6: wetland
  [50, 8, 8, 120],        // 7: bare_rock_sand
  [105, 18, 18, 180],     // 8: snow_ice
];

let archives: ResolvedLandcoverArchive[] = [];
let protocolRegistered = false;
let emptyPngPromise: Promise<ArrayBuffer> | null = null;
const MAX_LC_CACHE = 96;
const rawClassCache = new Map<string, Uint8Array | null>();

function tileIntersectsBounds(
  z: number,
  x: number,
  y: number,
  bounds: [number, number, number, number],
): boolean {
  const n = 1 << z;
  if (x < 0 || y < 0 || x >= n || y >= n) return false;
  const tileMinLon = (x / n) * 360 - 180;
  const tileMaxLon = ((x + 1) / n) * 360 - 180;
  const tileMaxLat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n))) * 180) / Math.PI;
  const tileMinLat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / n))) * 180) / Math.PI;
  const [minLon, minLat, maxLon, maxLat] = bounds;
  return tileMaxLon >= minLon && tileMinLon <= maxLon && tileMaxLat >= minLat && tileMinLat <= maxLat;
}

function fillTemplate(tpl: string, z: number, x: number, y: number): string {
  return tpl
    .replace('{z}', String(z))
    .replace('{x}', String(x))
    .replace('{y}', String(y));
}

async function encodeImageDataPng(img: ImageData): Promise<ArrayBuffer> {
  if (typeof OffscreenCanvas !== 'undefined') {
    const cv = new OffscreenCanvas(img.width, img.height);
    const ctx = cv.getContext('2d')!;
    ctx.putImageData(img, 0, 0);
    const blob = await cv.convertToBlob({ type: 'image/png' });
    return await blob.arrayBuffer();
  }
  const cv = document.createElement('canvas');
  cv.width = img.width;
  cv.height = img.height;
  const ctx = cv.getContext('2d')!;
  ctx.putImageData(img, 0, 0);
  const blob = await new Promise<Blob>((resolve, reject) =>
    cv.toBlob((b) => (b ? resolve(b) : reject(new Error('canvas toBlob failed'))), 'image/png'),
  );
  return await blob.arrayBuffer();
}

function emptyPng(): Promise<ArrayBuffer> {
  if (!emptyPngPromise) {
    emptyPngPromise = encodeImageDataPng(new ImageData(1, 1));
  }
  return emptyPngPromise;
}

async function decodeGrayscaleTile(blob: Blob): Promise<Uint8Array> {
  const bmp = await createImageBitmap(blob);
  const w = bmp.width;
  const h = bmp.height;
  let rgba: Uint8ClampedArray;
  if (typeof OffscreenCanvas !== 'undefined') {
    const cv = new OffscreenCanvas(w, h);
    const ctx = cv.getContext('2d')!;
    ctx.drawImage(bmp, 0, 0);
    rgba = ctx.getImageData(0, 0, w, h).data;
  } else {
    const cv = document.createElement('canvas');
    cv.width = w;
    cv.height = h;
    const ctx = cv.getContext('2d')!;
    ctx.drawImage(bmp, 0, 0);
    rgba = ctx.getImageData(0, 0, w, h).data;
  }
  bmp.close();
  const out = new Uint8Array(w * h);
  for (let i = 0, p = 0; i < out.length; i++, p += 4) {
    out[i] = rgba[p];
  }
  return out;
}

function setCache(key: string, val: Uint8Array | null): void {
  if (rawClassCache.has(key)) rawClassCache.delete(key);
  rawClassCache.set(key, val);
  if (rawClassCache.size > MAX_LC_CACHE) {
    const oldest = rawClassCache.keys().next().value;
    if (oldest !== undefined) rawClassCache.delete(oldest);
  }
}

function getCache(key: string): Uint8Array | null | undefined {
  if (!rawClassCache.has(key)) return undefined;
  const v = rawClassCache.get(key) ?? null;
  rawClassCache.delete(key);
  rawClassCache.set(key, v);
  return v;
}

function pickLut(theme: ReliefThemeMode): ReadonlyArray<RgbaTuple> {
  if (theme === 'red-light') return LUT_RED_LIGHT;
  if (theme === 'dim-night') return LUT_NIGHT;
  return LUT_PAPER;
}

export function buildLandcoverTileUrl(theme: ReliefThemeMode, version = 1): string {
  return `terrazim-clutter://{z}/{x}/{y}?th=${theme}&v=${version}`;
}

export function getLandcoverArchiveCount(): number {
  return archives.length;
}

export function getLandcoverZoomRange(): { minZoom: number; maxZoom: number } {
  if (archives.length === 0) return { minZoom: 6, maxZoom: 13 };
  return {
    minZoom: Math.min(...archives.map((a) => a.minZoom)),
    maxZoom: Math.max(...archives.map((a) => a.maxZoom)),
  };
}

export function registerLandcoverArchives(list: LandcoverArchiveOpts[]): void {
  archives = list.map((a) => ({
    baseUrl: a.baseUrl.endsWith('/') ? a.baseUrl : `${a.baseUrl}/`,
    bounds: a.bounds ?? [-180, -85, 180, 85],
    tileTemplate: a.tileTemplate ?? 'tiles/rf-clutter/{z}/{x}/{y}.png',
    minZoom: a.minZoom ?? 6,
    maxZoom: a.maxZoom ?? 13,
  }));

  if (protocolRegistered) return;
  protocolRegistered = true;

  maplibregl.addProtocol('terrazim-clutter', async (req: maplibregl.RequestParameters, abortController: AbortController) => {
    if (archives.length === 0) return { data: await emptyPng() };
    const u = new URL(req.url.replace(/^terrazim-clutter:\/\//, 'http://terrazim-clutter/'));
    const parts = u.pathname.split('/').filter(Boolean);
    const z = Number(parts[0]);
    const x = Number(parts[1]);
    const y = Number(parts[2]);
    if (![z, x, y].every(Number.isFinite)) return { data: await emptyPng() };

    const thRaw = u.searchParams.get('th');
    const theme: ReliefThemeMode =
      thRaw === 'dim-night' || thRaw === 'red-light' ? thRaw : 'day';
    const lut = pickLut(theme);

    const matching = archives.filter(
      (a) => z >= a.minZoom && z <= a.maxZoom && tileIntersectsBounds(z, x, y, a.bounds),
    );
    if (matching.length === 0) return { data: await emptyPng() };

    // Composite intersecting archives so cross-border views render seamlessly.
    const size = 256;
    const outImg = new ImageData(size, size);
    const out = outImg.data;
    let paintedAny = false;

    for (const arch of matching) {
      const cacheKey = `${arch.baseUrl}|${z}/${x}/${y}`;
      let cls = getCache(cacheKey);
      if (cls === undefined) {
        try {
          const rel = fillTemplate(arch.tileTemplate, z, x, y);
          const url = new URL(rel, arch.baseUrl).href;
          const resp = await fetch(url, abortController.signal ? { signal: abortController.signal } : undefined);
          if (!resp.ok) {
            setCache(cacheKey, null);
            cls = null;
          } else {
            const blob = await resp.blob();
            cls = await decodeGrayscaleTile(blob);
            setCache(cacheKey, cls);
          }
        } catch (err) {
          if ((err as { name?: string })?.name === 'AbortError' || abortController.signal?.aborted) {
            throw err;
          }
          setCache(cacheKey, null);
          cls = null;
        }
      }
      if (!cls || cls.length !== size * size) continue;
      for (let i = 0, p = 0; i < cls.length; i++, p += 4) {
        const c = cls[i];
        if (c === 0) continue;
        const rgba = lut[c] ?? lut[0];
        if (rgba[3] === 0) continue;
        out[p] = rgba[0];
        out[p + 1] = rgba[1];
        out[p + 2] = rgba[2];
        out[p + 3] = rgba[3];
        paintedAny = true;
      }
    }

    if (!paintedAny) return { data: await emptyPng() };
    return { data: await encodeImageDataPng(outImg) };
  });
}
