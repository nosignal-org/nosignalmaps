import * as maplibregl from 'maplibre-gl';
import {
  registerMemoryImage,
  sampleElevationAndSlope,
  unregisterMemoryImage,
  type CompareTier,
} from '../protocol/terrain_relief_proto';
import { unpackZipEntries } from './zip_lite';

export const MAX_OVERLAY_DIM = 2048;
export const MAX_OVERLAY_PIXELS = 4_194_304;

export const KML_VECTOR_SOURCE_ID = 'terrazim-kml-vectors';
export const KML_VECTOR_LAYER_IDS = [
  'terrazim-kml-polygons',
  'terrazim-kml-polygons-outline',
  'terrazim-kml-extrusion',
  'terrazim-kml-lines',
  'terrazim-kml-points',
  'terrazim-kml-points-label',
] as const;

export interface KmlFolderEntry {
  id: string;
  name: string;
  visible: boolean;
  placemarkCount: number;
  overlayCount: number;
}

export interface KmlGroundOverlayItem {
  id: string;
  name: string;
  folderId: string;
  folderName: string;
  dataUrl: string;
  imageBytes?: Uint8Array;
  opacity: number;
  coordinates: [[number, number], [number, number], [number, number], [number, number]];
  width: number;
  height: number;
}

export interface KmlImportSummary {
  filename: string;
  placemarkCount: number;
  overlayCount: number;
  folders: KmlFolderEntry[];
  warnings: string[];
}

interface ParsedStyle {
  iconColor: string;
  lineColor: string;
  lineOpacity: number;
  lineWidth: number;
  polyColor: string;
  polyOpacity: number;
  polyFill: boolean;
  polyOutline: boolean;
}

const DEFAULT_STYLE: ParsedStyle = {
  iconColor: '#f2b234',
  lineColor: '#38bdf8',
  lineOpacity: 0.92,
  lineWidth: 2.6,
  polyColor: '#2fd180',
  polyOpacity: 0.28,
  polyFill: true,
  polyOutline: true,
};

function kmlColorToCss(raw?: string | null): { color: string; opacity: number } | null {
  if (!raw) return null;
  const hex = raw.trim().replace(/^#/, '');
  if (!/^[0-9a-fA-F]{8}$/.test(hex)) return null;
  // KML uses aabbggrr
  const aa = parseInt(hex.slice(0, 2), 16);
  const bb = hex.slice(2, 4);
  const gg = hex.slice(4, 6);
  const rr = hex.slice(6, 8);
  return {
    color: `#${rr}${gg}${bb}`.toLowerCase(),
    opacity: Number((aa / 255).toFixed(3)),
  };
}

function directChild(el: Element, tagName: string): Element | null {
  for (let i = 0; i < el.children.length; i++) {
    const child = el.children[i];
    if (child.localName === tagName || child.tagName === tagName) {
      return child;
    }
  }
  return null;
}

function directChildText(el: Element, tagName: string): string | null {
  const c = directChild(el, tagName);
  return c ? (c.textContent ?? '').trim() : null;
}

function findDescendantByLocalName(el: Element, localName: string): Element | null {
  for (let i = 0; i < el.children.length; i++) {
    const child = el.children[i];
    if (child.localName === localName || child.tagName === localName) {
      return child;
    }
    const nested = findDescendantByLocalName(child, localName);
    if (nested) return nested;
  }
  return null;
}

function extractStyleDef(styleEl: Element): ParsedStyle {
  const out: ParsedStyle = { ...DEFAULT_STYLE };
  const iconStyle = directChild(styleEl, 'IconStyle');
  if (iconStyle) {
    const c = kmlColorToCss(directChildText(iconStyle, 'color'));
    if (c) out.iconColor = c.color;
  }
  const lineStyle = directChild(styleEl, 'LineStyle');
  if (lineStyle) {
    const c = kmlColorToCss(directChildText(lineStyle, 'color'));
    if (c) {
      out.lineColor = c.color;
      out.lineOpacity = c.opacity;
    }
    const wRaw = directChildText(lineStyle, 'width');
    const w = wRaw ? Number(wRaw) : NaN;
    if (Number.isFinite(w) && w > 0) {
      out.lineWidth = Math.min(12, Math.max(1, w));
    }
  }
  const polyStyle = directChild(styleEl, 'PolyStyle');
  if (polyStyle) {
    const c = kmlColorToCss(directChildText(polyStyle, 'color'));
    if (c) {
      out.polyColor = c.color;
      out.polyOpacity = c.opacity;
    }
    const fillRaw = directChildText(polyStyle, 'fill');
    if (fillRaw === '0') out.polyFill = false;
    const outRaw = directChildText(polyStyle, 'outline');
    if (outRaw === '0') out.polyOutline = false;
  }
  return out;
}

function buildStyleRegistry(doc: Document): Map<string, ParsedStyle> {
  const styles = new Map<string, ParsedStyle>();
  const styleEls = Array.from(doc.getElementsByTagName('*')).filter(
    (el) => el.localName === 'Style' && el.getAttribute('id'),
  );
  for (const el of styleEls) {
    const id = el.getAttribute('id')?.trim();
    if (id) {
      styles.set(`#${id}`, extractStyleDef(el));
      styles.set(id, extractStyleDef(el));
    }
  }

  const styleMaps = Array.from(doc.getElementsByTagName('*')).filter(
    (el) => el.localName === 'StyleMap' && el.getAttribute('id'),
  );
  for (const sm of styleMaps) {
    const id = sm.getAttribute('id')?.trim();
    if (!id) continue;
    for (let i = 0; i < sm.children.length; i++) {
      const pair = sm.children[i];
      if (pair.localName !== 'Pair') continue;
      if (directChildText(pair, 'key') === 'normal') {
        const ref = directChildText(pair, 'styleUrl');
        const inlineStyle = directChild(pair, 'Style');
        const resolved = inlineStyle
          ? extractStyleDef(inlineStyle)
          : ref
            ? styles.get(ref) ?? styles.get(ref.replace(/^#/, ''))
            : undefined;
        if (resolved) {
          styles.set(`#${id}`, resolved);
          styles.set(id, resolved);
        }
      }
    }
  }
  return styles;
}

function parseCoordinatesText(raw: string): Array<[number, number, number]> {
  const coords: Array<[number, number, number]> = [];
  const tokens = raw.trim().split(/\s+/);
  for (const tok of tokens) {
    if (!tok) continue;
    const parts = tok.split(',');
    if (parts.length < 2) continue;
    const lon = Number(parts[0]);
    const lat = Number(parts[1]);
    const alt = parts.length >= 3 ? Number(parts[2]) : 0;
    if (Number.isFinite(lon) && Number.isFinite(lat)) {
      coords.push([lon, lat, Number.isFinite(alt) ? alt : 0]);
    }
  }
  return coords;
}

function parseRing2D(el: Element): Array<[number, number]> {
  const lr = findDescendantByLocalName(el, 'LinearRing') ?? el;
  const raw = directChildText(lr, 'coordinates') ?? '';
  const ring = parseCoordinatesText(raw).map(([lon, lat]): [number, number] => [lon, lat]);
  if (ring.length >= 3) {
    const first = ring[0];
    const last = ring[ring.length - 1];
    if (first[0] !== last[0] || first[1] !== last[1]) {
      ring.push([first[0], first[1]]);
    }
  }
  return ring;
}

function parseAltMode(geomEl: Element): { altitudeMode: string; extrude: boolean } {
  const modeRaw =
    directChildText(geomEl, 'altitudeMode') ??
    findDescendantByLocalName(geomEl, 'altitudeMode')?.textContent?.trim() ??
    'clampToGround';
  const extrudeRaw = directChildText(geomEl, 'extrude');
  return {
    altitudeMode: modeRaw || 'clampToGround',
    extrude: extrudeRaw === '1' || extrudeRaw === 'true',
  };
}

function sanitizeHref(raw: string): string {
  return raw.trim().replace(/\\/g, '/').replace(/^\.\//, '').replace(/^\/+/, '');
}

function isRemoteHref(href: string): boolean {
  const lower = href.trim().toLowerCase();
  return (
    lower.startsWith('http://') ||
    lower.startsWith('https://') ||
    lower.startsWith('//') ||
    lower.startsWith('ftp://')
  );
}

function mimeForFilename(name: string): string {
  const lower = name.toLowerCase();
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  if (lower.endsWith('.webp')) return 'image/webp';
  if (lower.endsWith('.gif')) return 'image/gif';
  return 'image/png';
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

async function canvasToPngBytes(cv: HTMLCanvasElement): Promise<Uint8Array> {
  const blob = await new Promise<Blob>((resolve, reject) =>
    cv.toBlob((b) => (b ? resolve(b) : reject(new Error('PNG encode failed'))), 'image/png'),
  );
  return new Uint8Array(await blob.arrayBuffer());
}

/**
 * Decodes embedded KMZ overlay bytes and applies an iOS WebKit memory guard
 * (`MAX_OVERLAY_DIM = 2048`, `MAX_OVERLAY_PIXELS = 4_194_304`), downsampling via canvas
 * whenever an archive embeds oversized textures.
 */
async function decodeAndGuardOverlayImage(
  bytes: Uint8Array,
  filename: string,
  warnings: string[],
): Promise<{ dataUrl: string; imageBytes: Uint8Array; width: number; height: number }> {
  const mime = mimeForFilename(filename);
  const blobCopy = new Uint8Array(bytes.byteLength);
  blobCopy.set(bytes);
  const blob = new Blob([blobCopy.buffer], { type: mime });

  let bmp: ImageBitmap | null = null;
  if (typeof createImageBitmap === 'function') {
    try {
      bmp = await createImageBitmap(blob);
    } catch {
      bmp = null;
    }
  }

  let srcWidth = bmp ? bmp.width : 0;
  let srcHeight = bmp ? bmp.height : 0;

  if (!bmp) {
    const rawDataUrl = `data:${mime};base64,${bytesToBase64(bytes)}`;
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error(`Unable to decode KMZ image ${filename}`));
      el.src = rawDataUrl;
    });
    srcWidth = img.naturalWidth || img.width;
    srcHeight = img.naturalHeight || img.height;

    const needsScale =
      srcWidth > MAX_OVERLAY_DIM ||
      srcHeight > MAX_OVERLAY_DIM ||
      srcWidth * srcHeight > MAX_OVERLAY_PIXELS;

    if (!needsScale) {
      return { dataUrl: rawDataUrl, imageBytes: bytes, width: srcWidth, height: srcHeight };
    }

    const scale = Math.min(
      MAX_OVERLAY_DIM / srcWidth,
      MAX_OVERLAY_DIM / srcHeight,
      Math.sqrt(MAX_OVERLAY_PIXELS / Math.max(1, srcWidth * srcHeight)),
    );
    const tw = Math.max(1, Math.floor(srcWidth * scale));
    const th = Math.max(1, Math.floor(srcHeight * scale));
    const cv = document.createElement('canvas');
    cv.width = tw;
    cv.height = th;
    cv.getContext('2d')!.drawImage(img, 0, 0, tw, th);
    warnings.push(`Downsampled ${filename} (${srcWidth}×${srcHeight} → ${tw}×${th}) for WebKit memory guard.`);
    return { dataUrl: cv.toDataURL('image/png'), imageBytes: await canvasToPngBytes(cv), width: tw, height: th };
  }

  try {
    const needsScale =
      srcWidth > MAX_OVERLAY_DIM ||
      srcHeight > MAX_OVERLAY_DIM ||
      srcWidth * srcHeight > MAX_OVERLAY_PIXELS;

    if (!needsScale) {
      const dataUrl = `data:${mime};base64,${bytesToBase64(bytes)}`;
      return { dataUrl, imageBytes: bytes, width: srcWidth, height: srcHeight };
    }

    const scale = Math.min(
      MAX_OVERLAY_DIM / srcWidth,
      MAX_OVERLAY_DIM / srcHeight,
      Math.sqrt(MAX_OVERLAY_PIXELS / Math.max(1, srcWidth * srcHeight)),
    );
    const tw = Math.max(1, Math.floor(srcWidth * scale));
    const th = Math.max(1, Math.floor(srcHeight * scale));
    const cv = document.createElement('canvas');
    cv.width = tw;
    cv.height = th;
    cv.getContext('2d')!.drawImage(bmp, 0, 0, tw, th);
    warnings.push(`Downsampled ${filename} (${srcWidth}×${srcHeight} → ${tw}×${th}) for WebKit memory guard.`);
    return { dataUrl: cv.toDataURL('image/png'), imageBytes: await canvasToPngBytes(cv), width: tw, height: th };
  } finally {
    bmp.close();
  }
}

export function escapeHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function stripHtmlTags(s: string): string {
  return s.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
}

export class KmlOverlayManager {
  private readonly map: maplibregl.Map;
  private readonly getCompareTier: () => CompareTier;
  private folders: KmlFolderEntry[] = [];
  private features: GeoJSON.Feature[] = [];
  private overlays: KmlGroundOverlayItem[] = [];
  private activeOverlaySourceIds: string[] = [];
  private activeOverlayLayerIds: string[] = [];
  private layersInitialized = false;

  constructor(map: maplibregl.Map, getCompareTier: () => CompareTier) {
    this.map = map;
    this.getCompareTier = getCompareTier;
  }

  ensureVectorLayers(): void {
    if (this.layersInitialized) return;
    if (!this.map.getSource(KML_VECTOR_SOURCE_ID)) {
      this.map.addSource(KML_VECTOR_SOURCE_ID, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
    }

    const addIfMissing = (spec: maplibregl.LayerSpecification) => {
      if (!this.map.getLayer(spec.id)) {
        this.map.addLayer(spec);
      }
    };

    addIfMissing({
      id: 'terrazim-kml-polygons',
      type: 'fill',
      source: KML_VECTOR_SOURCE_ID,
      filter: [
        'all',
        ['in', ['geometry-type'], ['literal', ['Polygon', 'MultiPolygon']]],
        ['!=', ['get', 'extruded'], true],
      ],
      paint: {
        'fill-color': ['coalesce', ['get', 'polyColor'], '#2fd180'],
        'fill-opacity': ['coalesce', ['get', 'polyOpacity'], 0.28],
      },
    });

    addIfMissing({
      id: 'terrazim-kml-polygons-outline',
      type: 'line',
      source: KML_VECTOR_SOURCE_ID,
      filter: ['in', ['geometry-type'], ['literal', ['Polygon', 'MultiPolygon']]],
      paint: {
        'line-color': ['coalesce', ['get', 'lineColor'], '#38bdf8'],
        'line-width': ['coalesce', ['get', 'lineWidth'], 2],
        'line-opacity': ['coalesce', ['get', 'lineOpacity'], 0.9],
      },
    });

    addIfMissing({
      id: 'terrazim-kml-extrusion',
      type: 'fill-extrusion',
      source: KML_VECTOR_SOURCE_ID,
      filter: [
        'all',
        ['in', ['geometry-type'], ['literal', ['Polygon', 'MultiPolygon']]],
        ['==', ['get', 'extruded'], true],
      ],
      paint: {
        'fill-extrusion-color': ['coalesce', ['get', 'polyColor'], '#2fd180'],
        'fill-extrusion-opacity': 0.55,
        'fill-extrusion-base': ['coalesce', ['get', 'baseM'], 0],
        'fill-extrusion-height': ['coalesce', ['get', 'heightM'], 25],
      },
    });

    addIfMissing({
      id: 'terrazim-kml-lines',
      type: 'line',
      source: KML_VECTOR_SOURCE_ID,
      filter: ['in', ['geometry-type'], ['literal', ['LineString', 'MultiLineString']]],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: {
        'line-color': ['coalesce', ['get', 'lineColor'], '#38bdf8'],
        'line-width': ['coalesce', ['get', 'lineWidth'], 2.8],
        'line-opacity': ['coalesce', ['get', 'lineOpacity'], 0.92],
      },
    });

    addIfMissing({
      id: 'terrazim-kml-points',
      type: 'circle',
      source: KML_VECTOR_SOURCE_ID,
      filter: ['in', ['geometry-type'], ['literal', ['Point', 'MultiPoint']]],
      paint: {
        'circle-radius': 6,
        'circle-color': ['coalesce', ['get', 'iconColor'], '#f2b234'],
        'circle-stroke-color': '#0b1015',
        'circle-stroke-width': 2,
      },
    });

    addIfMissing({
      id: 'terrazim-kml-points-label',
      type: 'symbol',
      source: KML_VECTOR_SOURCE_ID,
      filter: ['in', ['geometry-type'], ['literal', ['Point', 'MultiPoint']]],
      layout: {
        'text-field': ['coalesce', ['get', 'name'], ''],
        'text-size': 11,
        'text-offset': [0, 1.1],
        'text-anchor': 'top',
      },
      paint: {
        'text-color': '#f1f5f9',
        'text-halo-color': '#0b1015',
        'text-halo-width': 1.5,
      },
    });

    this.layersInitialized = true;
  }

  getFolders(): KmlFolderEntry[] {
    return this.folders.map((f) => ({ ...f }));
  }

  clear(): void {
    for (const lid of this.activeOverlayLayerIds) {
      if (this.map.getLayer(lid)) this.map.removeLayer(lid);
    }
    for (const sid of this.activeOverlaySourceIds) {
      if (this.map.getSource(sid)) this.map.removeSource(sid);
      unregisterMemoryImage(sid);
    }
    this.activeOverlayLayerIds = [];
    this.activeOverlaySourceIds = [];
    this.overlays = [];
    this.features = [];
    this.folders = [];
    const src = this.map.getSource(KML_VECTOR_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (src) {
      src.setData({ type: 'FeatureCollection', features: [] });
    }
  }

  setFolderVisible(folderId: string, visible: boolean): void {
    const folder = this.folders.find((f) => f.id === folderId);
    if (!folder) return;
    folder.visible = visible;
    this.syncVisibility();
  }

  private syncVisibility(): void {
    const visibleIds = new Set(this.folders.filter((f) => f.visible).map((f) => f.id));
    const visibleFeatures = this.features.filter((feat) =>
      visibleIds.has(String(feat.properties?.folderId ?? '')),
    );
    const src = this.map.getSource(KML_VECTOR_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (src) {
      src.setData({ type: 'FeatureCollection', features: visibleFeatures });
    }

    this.overlays.forEach((ov, idx) => {
      const lid = `terrazim-kml-overlay-layer-${idx}`;
      if (this.map.getLayer(lid)) {
        this.map.setLayoutProperty(
          lid,
          'visibility',
          visibleIds.has(ov.folderId) ? 'visible' : 'none',
        );
      }
    });
  }

  async importFileBytes(bytes: Uint8Array, filename: string): Promise<KmlImportSummary> {
    const lower = filename.toLowerCase();
    const assetMap = new Map<string, Uint8Array>();
    let kmlText = '';

    if (lower.endsWith('.kmz') || (bytes.length >= 2 && bytes[0] === 0x50 && bytes[1] === 0x4b)) {
      const entries = await unpackZipEntries(bytes);
      const docEntry =
        entries.find((e) => e.name.toLowerCase() === 'doc.kml') ??
        entries.find((e) => e.name.toLowerCase().endsWith('.kml'));
      if (!docEntry) {
        throw new Error(`KMZ archive ${filename} does not contain a .kml document`);
      }
      kmlText = new TextDecoder('utf-8').decode(docEntry.data);
      for (const e of entries) {
        assetMap.set(sanitizeHref(e.name).toLowerCase(), e.data);
      }
    } else {
      kmlText = new TextDecoder('utf-8').decode(bytes);
    }

    return this.importKmlText(kmlText, filename, assetMap);
  }

  async importKmlText(
    kmlText: string,
    filename = 'overlay.kml',
    kmzAssets?: Map<string, Uint8Array>,
  ): Promise<KmlImportSummary> {
    this.ensureVectorLayers();
    this.clear();

    const warnings: string[] = [];
    const parser = new DOMParser();
    const xmlDoc = parser.parseFromString(kmlText, 'application/xml');
    if (xmlDoc.getElementsByTagName('parsererror').length > 0) {
      throw new Error(`Invalid KML XML in ${filename}`);
    }

    const styles = buildStyleRegistry(xmlDoc);
    const folderMap = new Map<string, KmlFolderEntry>();
    let folderCounter = 0;

    const ensureFolder = (folderId: string, folderName: string, defaultVisible = true): KmlFolderEntry => {
      let existing = folderMap.get(folderId);
      if (!existing) {
        existing = {
          id: folderId,
          name: folderName,
          visible: defaultVisible,
          placemarkCount: 0,
          overlayCount: 0,
        };
        folderMap.set(folderId, existing);
      }
      return existing;
    };

    const resolveStyleForNode = (el: Element): ParsedStyle => {
      const styleUrl = directChildText(el, 'styleUrl');
      const inlineStyle = directChild(el, 'Style');
      const base =
        (styleUrl ? styles.get(styleUrl) ?? styles.get(styleUrl.replace(/^#/, '')) : undefined) ??
        DEFAULT_STYLE;
      if (!inlineStyle) return base;
      const inlineParsed = extractStyleDef(inlineStyle);
      return { ...base, ...inlineParsed };
    };

    const collectedFeatures: GeoJSON.Feature[] = [];
    const collectedOverlays: Array<{
      el: Element;
      folderId: string;
      folderName: string;
    }> = [];

    const walkContainer = (container: Element, curFolderId: string, curFolderName: string) => {
      for (let i = 0; i < container.children.length; i++) {
        const child = container.children[i];
        const tag = child.localName;

        if (tag === 'Document') {
          const docName = directChildText(child, 'name') || curFolderName;
          walkContainer(child, curFolderId, docName);
        } else if (tag === 'Folder') {
          folderCounter += 1;
          const fname = directChildText(child, 'name') || `Folder ${folderCounter}`;
          const fid = `folder-${folderCounter}`;
          const visRaw = directChildText(child, 'visibility');
          const visible = visRaw !== '0' && visRaw !== 'false';
          ensureFolder(fid, fname, visible);
          walkContainer(child, fid, fname);
        } else if (tag === 'Placemark') {
          const name = directChildText(child, 'name') || 'Placemark';
          const descRaw = directChildText(child, 'description') || '';
          const description = stripHtmlTags(descRaw);
          const visRaw = directChildText(child, 'visibility');
          const style = resolveStyleForNode(child);
          const folder = ensureFolder(
            curFolderId,
            curFolderName,
            visRaw !== '0' && visRaw !== 'false',
          );

          const parsedGeoms = extractPlacemarkGeometries(child);
          for (const g of parsedGeoms) {
            folder.placemarkCount += 1;
            collectedFeatures.push({
              type: 'Feature',
              properties: {
                name,
                description,
                folderId: folder.id,
                folderName: folder.name,
                altitudeMode: g.altitudeMode,
                extruded: g.extrude,
                rawAltM: g.rawAltM,
                baseM: 0,
                heightM: g.extrude ? Math.max(5, g.rawAltM || 20) : 0,
                iconColor: style.iconColor,
                lineColor: style.lineColor,
                lineOpacity: style.lineOpacity,
                lineWidth: style.lineWidth,
                polyColor: style.polyColor,
                polyOpacity: style.polyFill ? style.polyOpacity : 0,
              },
              geometry: g.geometry,
            });
          }
        } else if (tag === 'GroundOverlay') {
          const visRaw = directChildText(child, 'visibility');
          const folder = ensureFolder(
            curFolderId,
            curFolderName,
            visRaw !== '0' && visRaw !== 'false',
          );
          collectedOverlays.push({ el: child, folderId: folder.id, folderName: folder.name });
        }
      }
    };

    const kmlRoot = xmlDoc.documentElement;
    const defaultFolderName =
      directChildText(directChild(kmlRoot, 'Document') ?? kmlRoot, 'name') ||
      filename.replace(/\.(kml|kmz)$/i, '');
    walkContainer(kmlRoot, 'folder-root', defaultFolderName);

    // Sample TerraZIM terrain elevation for relativeToGround / absolute features
    const compareTier = this.getCompareTier();
    await Promise.all(
      collectedFeatures.map(async (feat) => {
        const props = feat.properties!;
        const altMode = String(props.altitudeMode ?? 'clampToGround');
        const rawAltM = Number(props.rawAltM ?? 0);
        if (altMode === 'clampToGround') return;

        const pt = representativeLonLat(feat.geometry);
        if (!pt) return;
        const sampled = await sampleElevationAndSlope(pt[0], pt[1], compareTier, 14);
        const groundM = sampled.elevM;
        props.groundElevM = groundM !== null ? Math.round(groundM) : null;

        if (altMode === 'relativeToGround') {
          props.aglM = Math.round(rawAltM);
          props.mslM = groundM !== null ? Math.round(groundM + rawAltM) : null;
          if (props.extruded) {
            props.baseM = 0;
            props.heightM = Math.max(4, rawAltM || 20);
          }
        } else if (altMode === 'absolute') {
          props.mslM = Math.round(rawAltM);
          const agl = groundM !== null ? Math.max(0, rawAltM - groundM) : rawAltM;
          props.aglM = Math.round(agl);
          if (props.extruded) {
            props.baseM = 0;
            props.heightM = Math.max(4, agl || 20);
          }
        }
      }),
    );

    // Process GroundOverlays (air-gapped href validation + WebKit memory guard)
    const builtOverlays: KmlGroundOverlayItem[] = [];
    for (let idx = 0; idx < collectedOverlays.length; idx++) {
      const ov = collectedOverlays[idx];
      const name = directChildText(ov.el, 'name') || `Overlay ${idx + 1}`;
      const iconEl = directChild(ov.el, 'Icon');
      const hrefRaw = iconEl ? directChildText(iconEl, 'href') : null;
      if (!hrefRaw) {
        warnings.push(`GroundOverlay "${name}" omitted empty Icon/href.`);
        continue;
      }
      if (isRemoteHref(hrefRaw)) {
        warnings.push(`Blocked external GroundOverlay href (${hrefRaw}): air-gapped invariant enforced.`);
        continue;
      }

      const normHref = sanitizeHref(hrefRaw).toLowerCase();
      const assetBytes =
        kmzAssets?.get(normHref) ??
        kmzAssets?.get(normHref.split('/').pop() ?? normHref);
      if (!assetBytes) {
        warnings.push(`GroundOverlay image "${hrefRaw}" not found inside KMZ package.`);
        continue;
      }

      const coordsQuad = parseOverlayQuad(ov.el);
      if (!coordsQuad) {
        warnings.push(`GroundOverlay "${name}" missing valid LatLonBox or gx:LatLonQuad.`);
        continue;
      }

      const colorParsed = kmlColorToCss(directChildText(ov.el, 'color'));
      const opacity = colorParsed ? colorParsed.opacity : 0.85;
      const guarded = await decodeAndGuardOverlayImage(assetBytes, hrefRaw, warnings);

      const folder = folderMap.get(ov.folderId);
      if (folder) folder.overlayCount += 1;

      builtOverlays.push({
        id: `kml-overlay-${idx}`,
        name,
        folderId: ov.folderId,
        folderName: ov.folderName,
        dataUrl: guarded.dataUrl,
        imageBytes: guarded.imageBytes,
        opacity,
        coordinates: coordsQuad,
        width: guarded.width,
        height: guarded.height,
      });
    }

    this.folders = Array.from(folderMap.values()).filter(
      (f) => f.placemarkCount > 0 || f.overlayCount > 0,
    );
    this.features = collectedFeatures;
    this.overlays = builtOverlays;

    const beforeLayer = this.map.getLayer('terrazim-hydro-waterbody-fill')
      ? 'terrazim-hydro-waterbody-fill'
      : 'terrazim-kml-polygons';

    const visibleIds = new Set(this.folders.filter((f) => f.visible).map((f) => f.id));

    for (let idx = 0; idx < this.overlays.length; idx++) {
      const ov = this.overlays[idx];
      const sid = `terrazim-kml-overlay-${idx}`;
      const lid = `terrazim-kml-overlay-layer-${idx}`;
      this.map.addSource(sid, {
        type: 'image',
        url: ov.imageBytes ? registerMemoryImage(sid, ov.imageBytes) : ov.dataUrl,
        coordinates: ov.coordinates,
      });
      this.map.addLayer(
        {
          id: lid,
          type: 'raster',
          source: sid,
          layout: {
            visibility: visibleIds.has(ov.folderId) ? 'visible' : 'none',
          },
          paint: {
            'raster-opacity': ov.opacity,
            'raster-fade-duration': 0,
          },
        },
        beforeLayer,
      );
      this.activeOverlaySourceIds.push(sid);
      this.activeOverlayLayerIds.push(lid);
    }

    this.syncVisibility();

    return {
      filename,
      placemarkCount: collectedFeatures.length,
      overlayCount: builtOverlays.length,
      folders: this.getFolders(),
      warnings,
    };
  }
}

function parseOverlayQuad(
  el: Element,
): [[number, number], [number, number], [number, number], [number, number]] | null {
  const box = directChild(el, 'LatLonBox');
  if (box) {
    const north = Number(directChildText(box, 'north'));
    const south = Number(directChildText(box, 'south'));
    const east = Number(directChildText(box, 'east'));
    const west = Number(directChildText(box, 'west'));
    if ([north, south, east, west].every(Number.isFinite)) {
      return [
        [west, north],
        [east, north],
        [east, south],
        [west, south],
      ];
    }
  }
  const quad = findDescendantByLocalName(el, 'LatLonQuad');
  if (quad) {
    const raw = directChildText(quad, 'coordinates') ?? '';
    const pts = parseCoordinatesText(raw);
    if (pts.length >= 4) {
      // KML LatLonQuad order is SW, SE, NE, NW -> MapLibre image order is NW, NE, SE, SW
      return [
        [pts[3][0], pts[3][1]],
        [pts[2][0], pts[2][1]],
        [pts[1][0], pts[1][1]],
        [pts[0][0], pts[0][1]],
      ];
    }
  }
  return null;
}

function extractPlacemarkGeometries(
  placemark: Element,
): Array<{
  geometry: GeoJSON.Geometry;
  altitudeMode: string;
  extrude: boolean;
  rawAltM: number;
}> {
  const results: Array<{
    geometry: GeoJSON.Geometry;
    altitudeMode: string;
    extrude: boolean;
    rawAltM: number;
  }> = [];

  const handleGeom = (geomEl: Element) => {
    const tag = geomEl.localName;
    if (tag === 'Point') {
      const pts = parseCoordinatesText(directChildText(geomEl, 'coordinates') ?? '');
      if (pts.length > 0) {
        const meta = parseAltMode(geomEl);
        results.push({
          geometry: { type: 'Point', coordinates: [pts[0][0], pts[0][1]] },
          altitudeMode: meta.altitudeMode,
          extrude: meta.extrude,
          rawAltM: pts[0][2],
        });
      }
    } else if (tag === 'LineString') {
      const pts = parseCoordinatesText(directChildText(geomEl, 'coordinates') ?? '');
      if (pts.length >= 2) {
        const meta = parseAltMode(geomEl);
        const avgAlt = pts.reduce((acc, p) => acc + p[2], 0) / pts.length;
        results.push({
          geometry: {
            type: 'LineString',
            coordinates: pts.map(([lon, lat]) => [lon, lat]),
          },
          altitudeMode: meta.altitudeMode,
          extrude: meta.extrude,
          rawAltM: avgAlt,
        });
      }
    } else if (tag === 'Polygon') {
      const outerEl = directChild(geomEl, 'outerBoundaryIs');
      if (outerEl) {
        const outerPts = parseCoordinatesText(
          directChildText(findDescendantByLocalName(outerEl, 'LinearRing') ?? outerEl, 'coordinates') ??
            '',
        );
        const outer = parseRing2D(outerEl);
        if (outer.length >= 4) {
          const rings: Array<Array<[number, number]>> = [outer];
          for (let i = 0; i < geomEl.children.length; i++) {
            const c = geomEl.children[i];
            if (c.localName === 'innerBoundaryIs') {
              const hole = parseRing2D(c);
              if (hole.length >= 4) rings.push(hole);
            }
          }
          const meta = parseAltMode(geomEl);
          const avgAlt =
            outerPts.length > 0
              ? outerPts.reduce((acc, p) => acc + p[2], 0) / outerPts.length
              : 0;
          results.push({
            geometry: { type: 'Polygon', coordinates: rings },
            altitudeMode: meta.altitudeMode,
            extrude: meta.extrude,
            rawAltM: avgAlt,
          });
        }
      }
    } else if (tag === 'MultiGeometry') {
      for (let i = 0; i < geomEl.children.length; i++) {
        handleGeom(geomEl.children[i]);
      }
    }
  };

  for (let i = 0; i < placemark.children.length; i++) {
    handleGeom(placemark.children[i]);
  }
  return results;
}

function representativeLonLat(geom: GeoJSON.Geometry): [number, number] | null {
  if (geom.type === 'Point') {
    return [geom.coordinates[0], geom.coordinates[1]];
  }
  if (geom.type === 'LineString' && geom.coordinates.length > 0) {
    return [geom.coordinates[0][0], geom.coordinates[0][1]];
  }
  if (geom.type === 'Polygon' && geom.coordinates[0]?.length > 0) {
    return [geom.coordinates[0][0][0], geom.coordinates[0][0][1]];
  }
  return null;
}
