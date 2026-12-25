import { packZipStored } from './zip_lite';

export type GarminProfile = 'watch' | 'handheld';
export type GarminMode = 'hillshade' | 'slope' | 'imagery';
export type GarminBBox = [number, number, number, number];

export interface GarminProfileSpec {
  id: GarminProfile;
  label: string;
  maxTiles: number;
  maxPx: number;
  maxTileBytes: number;
}

export const GARMIN_TARGET_FOLDER = 'GARMIN/CustomMaps/';
export const GARMIN_MAX_TILE_PX = 1024;
export const GARMIN_MAX_TILE_BYTES = 3_000_000;
export const GARMIN_DEFAULT_DRAW_ORDER = 50;

export const GARMIN_PROFILES: Record<GarminProfile, GarminProfileSpec> = {
  watch: {
    id: 'watch',
    label: 'Watch (100 tiles)',
    maxTiles: 100,
    maxPx: GARMIN_MAX_TILE_PX,
    maxTileBytes: GARMIN_MAX_TILE_BYTES,
  },
  handheld: {
    id: 'handheld',
    label: 'Handheld (500 tiles)',
    maxTiles: 500,
    maxPx: GARMIN_MAX_TILE_PX,
    maxTileBytes: GARMIN_MAX_TILE_BYTES,
  },
};

export interface GarminEstimate {
  profile: GarminProfile;
  mode: GarminMode;
  drawOrder: number;
  tileCount: number;
  maxTiles: number;
  effectiveZoom: number;
  estimatedBytes: number;
  fitsDevice: boolean;
  targetFolder: string;
}

export interface LatLonBox {
  north: number;
  south: number;
  east: number;
  west: number;
}

export interface GarminTileOverlay {
  filename: string;
  box: LatLonBox;
  jpeg: Uint8Array;
}

export interface GarminKmzResult {
  bytes: Uint8Array;
  filename: string;
  metadata: GarminEstimate;
  overlays: number;
}

export function clampDrawOrder(value: number): number {
  if (!Number.isFinite(value)) return GARMIN_DEFAULT_DRAW_ORDER;
  return Math.max(0, Math.min(100, Math.round(value)));
}

export function mercatorTileToLon(x: number, z: number): number {
  return (x / (1 << z)) * 360 - 180;
}

export function mercatorTileToLat(y: number, z: number): number {
  const n = Math.PI - (2 * Math.PI * y) / (1 << z);
  return (180 / Math.PI) * Math.atan(Math.sinh(n));
}

export function lonLatToMercatorTile(lon: number, lat: number, z: number): { x: number; y: number } {
  const cLat = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const n = 1 << z;
  const x = Math.max(0, Math.min(n - 1, Math.floor(((lon + 180) / 360) * n)));
  const r = (cLat * Math.PI) / 180;
  const y = Math.max(
    0,
    Math.min(n - 1, Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * n)),
  );
  return { x, y };
}

export function tileRangeToLatLonBox(
  x0: number,
  y0: number,
  x1: number,
  y1: number,
  z: number,
): LatLonBox {
  return {
    west: mercatorTileToLon(x0, z),
    east: mercatorTileToLon(x1 + 1, z),
    north: mercatorTileToLat(y0, z),
    south: mercatorTileToLat(y1 + 1, z),
  };
}

/** Auto-selects the highest zoom whose stitched <=1024px JPEG grid fits maxTiles. */
export function estimateGarminKmz(
  bbox: GarminBBox,
  profile: GarminProfile = 'watch',
  mode: GarminMode = 'hillshade',
  drawOrder = GARMIN_DEFAULT_DRAW_ORDER,
  requestedZoom = 14,
): GarminEstimate {
  const spec = GARMIN_PROFILES[profile] ?? GARMIN_PROFILES.watch;
  const safeDrawOrder = clampDrawOrder(drawOrder);
  const [w, s, e, n] = bbox;
  const maxZ = Math.max(6, Math.min(16, Math.round(requestedZoom)));
  const blockSpan = Math.max(1, Math.floor(spec.maxPx / 256)); // 4x4 of 256px tiles -> 1024x1024
  const avgBytesPerKmzTile = mode === 'imagery' ? 145_000 : mode === 'slope' ? 92_000 : 88_000;

  let chosenZ = 6;
  let chosenTiles = 1;
  for (let z = maxZ; z >= 6; z--) {
    const tl = lonLatToMercatorTile(w, n, z);
    const br = lonLatToMercatorTile(e, s, z);
    const cols = Math.max(1, Math.ceil((br.x - tl.x + 1) / blockSpan));
    const rows = Math.max(1, Math.ceil((br.y - tl.y + 1) / blockSpan));
    const count = cols * rows;
    if (count <= spec.maxTiles || z === 6) {
      chosenZ = z;
      chosenTiles = count;
      break;
    }
  }

  return {
    profile: spec.id,
    mode,
    drawOrder: safeDrawOrder,
    tileCount: chosenTiles,
    maxTiles: spec.maxTiles,
    effectiveZoom: chosenZ,
    estimatedBytes: 1024 + chosenTiles * avgBytesPerKmzTile,
    fitsDevice: chosenTiles <= spec.maxTiles,
    targetFolder: GARMIN_TARGET_FOLDER,
  };
}

function escapeXml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

export function buildGarminDocKml(
  name: string,
  overlays: ReadonlyArray<Pick<GarminTileOverlay, 'filename' | 'box'>>,
  drawOrder = GARMIN_DEFAULT_DRAW_ORDER,
): string {
  const order = clampDrawOrder(drawOrder);
  const items = overlays
    .map(
      (ov, idx) =>
        `<GroundOverlay><name>${escapeXml(name)} ${idx + 1}</name>` +
        `<drawOrder>${order}</drawOrder>` +
        `<Icon><href>${escapeXml(ov.filename)}</href></Icon>` +
        `<LatLonBox>` +
        `<north>${ov.box.north.toFixed(6)}</north>` +
        `<south>${ov.box.south.toFixed(6)}</south>` +
        `<east>${ov.box.east.toFixed(6)}</east>` +
        `<west>${ov.box.west.toFixed(6)}</west>` +
        `<rotation>0</rotation></LatLonBox></GroundOverlay>`,
    )
    .join('');
  return (
    `<?xml version="1.0" encoding="UTF-8"?>` +
    `<kml xmlns="http://www.opengis.net/kml/2.2"><Folder>` +
    `<name>${escapeXml(name)}</name>${items}</Folder></kml>`
  );
}

/** Stitches up to 1024x1024 baseline JPEG from source tile images/canvases. */
export async function stitchBlockToBaselineJpeg(
  widthPx: number,
  heightPx: number,
  drawTiles: (ctx: CanvasRenderingContext2D) => Promise<void> | void,
  quality = 0.85,
): Promise<Uint8Array> {
  const w = Math.max(1, Math.min(GARMIN_MAX_TILE_PX, Math.round(widthPx)));
  const h = Math.max(1, Math.min(GARMIN_MAX_TILE_PX, Math.round(heightPx)));
  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  if (!ctx) {
    throw new Error('Canvas 2D context unavailable for Garmin KMZ export.');
  }
  ctx.fillStyle = '#182028';
  ctx.fillRect(0, 0, w, h);
  await drawTiles(ctx);

  let q = Math.max(0.45, Math.min(0.95, quality));
  for (let attempt = 0; attempt < 4; attempt++) {
    const blob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, 'image/jpeg', q),
    );
    if (!blob) throw new Error('Failed to encode Garmin JPEG tile.');
    const buf = new Uint8Array(await blob.arrayBuffer());
    if (buf.byteLength <= GARMIN_MAX_TILE_BYTES || attempt === 3) {
      return buf;
    }
    q = Math.max(0.4, q - 0.14);
  }
  throw new Error('Garmin JPEG tile exceeded 3 MB cap.');
}

export function buildGarminKmzBytes(
  name: string,
  overlays: ReadonlyArray<GarminTileOverlay>,
  metadata: GarminEstimate,
): GarminKmzResult {
  const encoder = new TextEncoder();
  const kml = buildGarminDocKml(name, overlays, metadata.drawOrder);
  const entries = [
    { name: 'doc.kml', data: encoder.encode(kml) },
    ...overlays.map((ov) => ({ name: ov.filename, data: ov.jpeg })),
  ];
  const bytes = packZipStored(entries);
  const slug =
    name
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '') || 'garmin_map';
  return {
    bytes,
    filename: `nosignal_garmin_${slug}_${metadata.profile}.kmz`,
    metadata,
    overlays: overlays.length,
  };
}

export async function exportGarminKmzFromTileRenderer(opts: {
  name: string;
  bbox: GarminBBox;
  profile: GarminProfile;
  mode: GarminMode;
  drawOrder?: number;
  requestedZoom?: number;
  renderTilePng: (z: number, x: number, y: number) => Promise<ArrayBuffer | null>;
}): Promise<GarminKmzResult> {
  const est = estimateGarminKmz(
    opts.bbox,
    opts.profile,
    opts.mode,
    opts.drawOrder ?? GARMIN_DEFAULT_DRAW_ORDER,
    opts.requestedZoom ?? 14,
  );
  const z = est.effectiveZoom;
  const tl = lonLatToMercatorTile(opts.bbox[0], opts.bbox[3], z);
  const br = lonLatToMercatorTile(opts.bbox[2], opts.bbox[1], z);
  const blockSpan = 4; // 4 x 256px = 1024px
  const overlays: GarminTileOverlay[] = [];

  for (let bx = tl.x; bx <= br.x; bx += blockSpan) {
    const xEnd = Math.min(br.x, bx + blockSpan - 1);
    for (let by = tl.y; by <= br.y; by += blockSpan) {
      const yEnd = Math.min(br.y, by + blockSpan - 1);
      const cols = xEnd - bx + 1;
      const rows = yEnd - by + 1;
      const jpeg = await stitchBlockToBaselineJpeg(cols * 256, rows * 256, async (ctx) => {
        for (let x = bx; x <= xEnd; x++) {
          for (let y = by; y <= yEnd; y++) {
            const raw = await opts.renderTilePng(z, x, y);
            if (!raw || raw.byteLength === 0) continue;
            const bmp = await createImageBitmap(new Blob([raw], { type: 'image/png' }));
            ctx.drawImage(bmp, (x - bx) * 256, (y - by) * 256, 256, 256);
            bmp.close();
          }
        }
      });
      overlays.push({
        filename: `files/tile_${z}_${bx}_${by}.jpg`,
        box: tileRangeToLatLonBox(bx, by, xEnd, yEnd, z),
        jpeg,
      });
    }
  }

  return buildGarminKmzBytes(opts.name, overlays, {
    ...est,
    tileCount: overlays.length,
    fitsDevice: overlays.length <= est.maxTiles,
  });
}
