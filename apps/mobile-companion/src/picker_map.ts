import { Capacitor } from '@capacitor/core';
import * as maplibregl from 'maplibre-gl';
import {
  buildMarineContourTextField,
  buildMarineSoundingSortKey,
  buildMarineSoundingTextField,
  buildTerrainDemUrl,
  buildTerrainReliefUrl,
  createDefaultMarineShaderConfig,
  DEFAULT_LAND_3D_EXAG,
  estimateViewportMarineDepthRange,
  getActiveMarineUhdStatusAt,
  getActiveTerrainUhdStatusAt,
  getElevCache,
  getMarineSoundingMinZoom,
  getMarineSoundingPadding,
  isGpuReliefMode,
  marineShaderConfigFromPreset,
  normalizeMarinePresetId,
  normalizeMarineSoundingDensity,
  registerTerrainArchives,
  setGpuReliefMode,
  setReliefThemeMode,
  type LandMode,
  type MarineBathymetryOpts,
  type MarineDepthUnit,
  type MarineReliefPresetId,
  type MarineShaderConfig,
  type MarineSoundingDensity,
  type TerrainProtocolOpts,
} from '../../../viewer/src/protocol/terrain_relief_proto';
import {
  buildNativeColorReliefExpression,
  buildNativeHillshadePaint,
  resolveDemSourceConfig,
} from '../../../viewer/src/shaders/gpu_relief_layer';
import {
  buildContourTileUrl,
  ensureTopoContourDemSource,
  getContourPalette,
} from '../../../viewer/src/tools/topo/topo_contours';
import { resolveImageryLayerRank } from '../../../viewer/src/tools/imagery_bridge';

export type MobileViewMode = 'streets' | 'topo' | '3d-hybrid' | '3d-lidar' | 'marine';

const MAX_MOBILE_TRAILS_GEOJSON_BYTES = 15 * 1024 * 1024;
const MAX_MOBILE_TRAILS_FEATURES = 150_000;
import type { GazetteerEntry } from './gazetteer';
import type { BullseyeLocationInput } from './mission_sync';
import {
  isAddressesArchive,
  isMarineUhdOverlayArchive,
  isRoutingArchive,
  isTerrainUhdOverlayArchive,
  type LoopbackArchiveSummary,
  type RemoteCatalogPack,
} from './native_bridge';
import {
  mountMobileDriveNav,
  mountTacticalTools,
  type MobileDriveHandle,
  type TacticalToolsHandle,
} from './tactical';

export interface TerrainUhdOverlayStatus {
  hasMountedUhd: boolean;
  hasVisibleUhd: boolean;
  insideActiveBox: boolean;
  maxZoom: number;
  badgeLabel: string;
  insideAvailableBox: boolean;
  pillLabel: string;
  availablePack?: RemoteCatalogPack;
  hiddenArchiveId?: string;
  missingParentStates?: string[];
  needsZoomIn?: boolean;
  targetCenter?: [number, number];
}
import type { ArchiveProjectKind } from './origin_catalog';

export interface MarineUhdOverlayStatus {
  hasMountedUhd: boolean;
  hasVisibleUhd: boolean;
  insideActiveBox: boolean;
  maxZoom: number;
  badgeLabel: string;
  insideAvailableBox: boolean;
  pillLabel: string;
  availablePack?: RemoteCatalogPack;
  hiddenArchiveId?: string;
}

function pointInBox(lon: number, lat: number, b?: [number, number, number, number]): boolean {
  return Boolean(b && b.length === 4 && lon >= b[0] && lon <= b[2] && lat >= b[1] && lat <= b[3]);
}

function pointInAnyBox(
  lon: number,
  lat: number,
  boxes?: Array<[number, number, number, number]>,
  fallback?: [number, number, number, number],
): boolean {
  if (boxes && boxes.length > 0) {
    return boxes.some((b) => pointInBox(lon, lat, b));
  }
  return pointInBox(lon, lat, fallback);
}

export const OPENFREEMAP_LIBERTY_STYLE_URL = 'https://tiles.openfreemap.org/styles/liberty';
export const OFFLINE_PMTILES_ASSET_URL = './data/overview_z0_6.pmtiles';

export type PickerBasemapMode = 'offline' | 'online';
export type PaceLidarScope = 'core_5mi' | 'wide_25mi';
export type LandSurfaceMode = 'satellite' | 'topo_sun' | 'lidar_mono';

export interface LayerVisibilityState {
  landSurface: LandSurfaceMode;
  imagery: boolean;
  imageryOpacity: number; // 0.1 .. 1.0 (default 0.85)
  terrain: boolean;
  contours: boolean;
  land3dExag: number; // 1.0 .. 3.0 (default 1.6)
  landReliefExag: number; // 1.0 .. 4.0 (default 2.6)
  landSunElevationDeg: number; // 10 .. 70 (default 26)
  landCastShadows: boolean;
  slopeOverlay: boolean;
  elevBandOverlay: boolean;
  elevBandMinM: number;
  elevBandMaxM: number;
  marine: boolean;
  terrain3d: boolean;
  view3d: boolean;
  trails: boolean;
  streets: boolean;
  rfClutter: boolean;
  reliefMode: LandMode;
  marinePreset?: MarineReliefPresetId;
  marineDepthUnit?: MarineDepthUnit;
  marineSoundingDensity?: MarineSoundingDensity;
  marineShader: MarineShaderConfig;
  footprints: boolean;
  cot: boolean;
  aoi: boolean;
  hiddenArchives: string[];
}

const MAX_IMAGERY_CACHE = 96;
let imageryProtocolRegistered = false;
let transparentTilePromise: Promise<ArrayBuffer> | null = null;
const activeImageryArchives = new Map<
  string,
  { baseUrl: string; minZoom: number; maxZoom: number; bounds?: [number, number, number, number]; tileExt?: 'webp' | 'avif' }
>();
const imageryBitmapCache = new Map<string, ImageBitmap | null>();

function getTransparentTilePng(): Promise<ArrayBuffer> {
  if (!transparentTilePromise) {
    transparentTilePromise = (async () => {
      const cv = document.createElement('canvas');
      cv.width = 1;
      cv.height = 1;
      const blob = await new Promise<Blob>((resolve, reject) =>
        cv.toBlob((b) => (b ? resolve(b) : reject(new Error('toBlob failed'))), 'image/png'),
      );
      return blob.arrayBuffer();
    })();
  }
  return transparentTilePromise;
}

function setImageryBitmapCache(key: string, bmp: ImageBitmap | null): void {
  if (imageryBitmapCache.has(key)) imageryBitmapCache.delete(key);
  imageryBitmapCache.set(key, bmp);
  if (imageryBitmapCache.size > MAX_IMAGERY_CACHE) {
    const oldest = imageryBitmapCache.keys().next().value;
    if (oldest !== undefined) {
      const oldBmp = imageryBitmapCache.get(oldest);
      oldBmp?.close?.();
      imageryBitmapCache.delete(oldest);
    }
  }
}

async function fetchImageryTileOrParent(
  archiveId: string,
  z: number,
  x: number,
  y: number,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const arch = activeImageryArchives.get(archiveId);
  if (!arch) return getTransparentTilePng();

  const tryUrl = async (url: string): Promise<ArrayBuffer | null> => {
    try {
      const resp = await fetch(url, signal ? { signal } : undefined);
      if (!resp.ok) return null;
      return await resp.arrayBuffer();
    } catch (err) {
      if ((err as { name?: string })?.name === 'AbortError' || signal?.aborted) throw err;
      return null;
    }
  };

  const ext = arch.tileExt ?? 'webp';
  const tryDirect = async (tz: number, tx: number, ty: number): Promise<ArrayBuffer | null> => {
    const tiered = await tryUrl(`${arch.baseUrl}tiles/imagery/${tz}/${tx}/${ty}.${ext}`);
    if (tiered) return tiered;
    // Fallback for standalone 4-segment imagery ZIMs (`tiles/{z}/{x}/{y}.webp|avif`)
    return tryUrl(`${arch.baseUrl}tiles/${tz}/${tx}/${ty}.${ext}`);
  };

  // Fast path: exact tile exists
  if (z >= arch.minZoom && z <= arch.maxZoom) {
    const direct = await tryDirect(z, x, y);
    if (direct) return direct;
  }

  // Fallback path: upsample nearest parent tile (keeps PACE-sliced imagery seamless outside the core ring)
  const startPz = Math.min(z - 1, arch.maxZoom);
  const minPz = Math.max(arch.minZoom, z - 6);
  for (let pz = startPz; pz >= minPz; pz--) {
    const dz = z - pz;
    const px = x >> dz;
    const py = y >> dz;
    const cacheKey = `${arch.baseUrl}|${pz}/${px}/${py}`;
    let bmp = imageryBitmapCache.get(cacheKey);
    if (bmp === undefined) {
      const buf = await tryDirect(pz, px, py);
      if (!buf) {
        setImageryBitmapCache(cacheKey, null);
        continue;
      }
      try {
        bmp = await createImageBitmap(new Blob([buf], { type: 'image/webp' }));
        setImageryBitmapCache(cacheKey, bmp);
      } catch {
        setImageryBitmapCache(cacheKey, null);
        continue;
      }
    }
    if (!bmp) continue;

    const scale = 1 << dz;
    const sw = bmp.width / scale;
    const sh = bmp.height / scale;
    const sx = (x - (px << dz)) * sw;
    const sy = (y - (py << dz)) * sh;
    const cv = document.createElement('canvas');
    cv.width = 256;
    cv.height = 256;
    const ctx = cv.getContext('2d');
    if (!ctx) continue;
    ctx.drawImage(bmp, sx, sy, sw, sh, 0, 0, 256, 256);
    const blob = await new Promise<Blob | null>((resolve) => cv.toBlob((b) => resolve(b), 'image/png'));
    if (blob) return blob.arrayBuffer();
  }

  return getTransparentTilePng();
}

export function ensureImageryUpsampleProtocol(): void {
  if (imageryProtocolRegistered) return;
  imageryProtocolRegistered = true;
  maplibregl.addProtocol('nosignal-imagery', async (req, abortController) => {
    const u = new URL(req.url.replace(/^nosignal-imagery:\/\//, 'http://nosignal-imagery/'));
    const parts = u.pathname.split('/').filter(Boolean);
    const archiveId = decodeURIComponent(parts[0] || '');
    const z = Number(parts[1]);
    const x = Number(parts[2]);
    const y = Number(parts[3]);
    if (!archiveId || ![z, x, y].every(Number.isFinite)) {
      return { data: await getTransparentTilePng() };
    }
    return { data: await fetchImageryTileOrParent(archiveId, z, x, y, abortController?.signal) };
  });
}

export const ONLINE_OPT_IN_STORAGE_KEY = 'nosignal.allow_online_opt_in.v1';

export function isOnlineOptInEnabled(): boolean {
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem(ONLINE_OPT_IN_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

export function setOnlineOptInEnabled(enabled: boolean): void {
  try {
    if (typeof localStorage !== 'undefined') {
      if (enabled) {
        localStorage.setItem(ONLINE_OPT_IN_STORAGE_KEY, '1');
      } else {
        localStorage.removeItem(ONLINE_OPT_IN_STORAGE_KEY);
      }
    }
  } catch {
    // Ignore restricted storage contexts
  }
}

/**
 * D7 Strict Offline Air-Gap Default:
 * - Always `true` when offline (`navigator.onLine === false`) or `?offline=1`.
 * - Defaults to `true` on Android (`Capacitor.getPlatform() === 'android'`) and local web/Playwright
 *   hosts until the operator explicitly enables Online Opt-In (`setOnlineOptInEnabled(true)`).
 *   Ensures zero external network requests on cold launch even when Wi-Fi/cellular is enabled.
 */
export function isStrictOfflineAirGap(platformOverride?: string): boolean {
  if (typeof navigator !== 'undefined' && navigator.onLine === false) return true;
  if (typeof window !== 'undefined') {
    if (window.location.search.includes('offline=1')) return true;
    const host = window.location.hostname;
    if ((host === '127.0.0.1' || host === 'localhost') && !Capacitor.isNativePlatform()) {
      return !isOnlineOptInEnabled();
    }
  }
  const platform = platformOverride ?? Capacitor.getPlatform();
  if (platform === 'android' || platform === 'web') {
    return !isOnlineOptInEnabled();
  }
  return false;
}

export function isWorldBasemapArchive(archive: LoopbackArchiveSummary): boolean {
  const lower = archive.filename.toLowerCase();
  return (
    archive.tiers.includes('basemap') ||
    lower.includes('world_base') ||
    lower.includes('basemap_world')
  );
}

export function buildLoopbackBasemapStyle(
  loopbackBaseUrl: string,
  archive: LoopbackArchiveSummary,
): maplibregl.StyleSpecification {
  const cleanBase = loopbackBaseUrl.replace(/\/+$/, '');
  const tilesUrl = `${cleanBase}/content/${encodeURIComponent(archive.archiveId)}/tiles/basemap/{z}/{x}/{y}.webp`;
  return {
    version: 8,
    sources: {
      'loopback-world-basemap': {
        type: 'raster',
        tiles: [tilesUrl],
        tileSize: 256,
        minzoom: 0,
        maxzoom: 6,
      },
      'picker-aoi': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'picker-bullseye': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'picker-bullseye-fill': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'picker-draft-line': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'companion-kml': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'companion-cot': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'companion-footprints': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
    },
    layers: [
      { id: 'background', type: 'background', paint: { 'background-color': '#0b141a' } },
      {
        id: 'loopback-world-basemap-layer',
        type: 'raster',
        source: 'loopback-world-basemap',
        paint: { 'raster-fade-duration': 150 },
      },
    ],
  };
}

export interface BullseyePinSpec {
  role: 'primary' | 'alternate' | 'contingency' | 'emergency';
  name: string;
  lon: number;
  lat: number;
}

export const DEFAULT_PACE_RINGS_MI = [
  { radius_mi: 1, min_zoom: 15, max_zoom: 16, label: '1 mi Core (30cm + 1m LiDAR)' },
  { radius_mi: 5, min_zoom: 14, max_zoom: 15, label: '5 mi Inner (60cm + 1m LiDAR)' },
  { radius_mi: 25, min_zoom: 12, max_zoom: 13, label: '25 mi Operational (10m + Trails)' },
  { radius_mi: 100, min_zoom: 8, max_zoom: 11, label: '100 mi Regional (30m + StreetZIM)' },
] as const;

export type PaceRingId = 'P' | 'A' | 'C' | 'E';
export type PacePresetId = 'trail' | 'standard' | 'overland';

export interface PaceRingConfig {
  id: PaceRingId;
  name: string;
  radiusMi: number;
  enabled: boolean;
  color: string;
  minZoom: number;
  maxZoom: number;
}

export interface CotMarkerItem {
  callsign: string;
  lon: number;
  lat: number;
  color: string;
  role: string;
  transport?: string;
  remarks?: string;
}

export function createDefaultPaceRings(): PaceRingConfig[] {
  return [
    { id: 'P', name: 'Primary', radiusMi: 1, enabled: true, color: '#22c55e', minZoom: 15, maxZoom: 16 },
    { id: 'A', name: 'Alternate', radiusMi: 5, enabled: true, color: '#38bdf8', minZoom: 14, maxZoom: 15 },
    { id: 'C', name: 'Contingency', radiusMi: 25, enabled: true, color: '#f59e0b', minZoom: 12, maxZoom: 13 },
    { id: 'E', name: 'Emergency', radiusMi: 100, enabled: true, color: '#ef4444', minZoom: 8, maxZoom: 11 },
  ];
}

export function computeGeodesicCircleBbox(
  lon: number,
  lat: number,
  radiusMiles: number,
): [number, number, number, number] {
  const safeR = Math.max(0.25, radiusMiles);
  const dLat = safeR / 69.047;
  const cosLat = Math.max(0.1, Math.cos((lat * Math.PI) / 180));
  const dLon = safeR / (69.047 * cosLat);
  return [lon - dLon, Math.max(-85, lat - dLat), lon + dLon, Math.min(85, lat + dLat)];
}

export function computePaceAreaSqMi(rings: PaceRingConfig[]): number {
  const enabled = rings.filter((r) => r.enabled);
  if (enabled.length === 0) return 0;
  const maxR = Math.max(...enabled.map((r) => r.radiusMi));
  return Math.PI * maxR * maxR;
}

export function computePolygonAreaSqMi(vertices: Array<[number, number]>): number {
  if (vertices.length < 3) return 0;
  const avgLat = vertices.reduce((acc, v) => acc + v[1], 0) / vertices.length;
  const miPerDegLat = 69.047;
  const miPerDegLon = 69.047 * Math.max(0.1, Math.cos((avgLat * Math.PI) / 180));
  let sum = 0;
  for (let i = 0; i < vertices.length; i++) {
    const [x1, y1] = vertices[i];
    const [x2, y2] = vertices[(i + 1) % vertices.length];
    sum += x1 * miPerDegLon * (y2 * miPerDegLat) - x2 * miPerDegLon * (y1 * miPerDegLat);
  }
  return Math.abs(sum) / 2;
}

// ---------------------------------------------------------------------------
// Zero-Dependency Pure-TS PMTiles v3 Protocol for Offline z0-z6 Basemap
// ---------------------------------------------------------------------------

interface PmEntry {
  tileId: number;
  offset: number;
  length: number;
  runLength: number;
}

interface PmHeader {
  rootOffset: number;
  rootLength: number;
  leafOffset: number;
  leafLength: number;
  tileDataOffset: number;
}

let pmtilesProtocolRegistered = false;
const pmtilesArchiveCache = new Map<string, { header: PmHeader; rootEntries: PmEntry[]; bytes: Uint8Array }>();

function readUint64LE(view: DataView, pos: number): number {
  const lo = view.getUint32(pos, true);
  const hi = view.getUint32(pos + 4, true);
  return hi * 4294967296 + lo;
}

function readVarint(buf: Uint8Array, state: { pos: number }): number {
  let result = 0;
  let shift = 0;
  while (state.pos < buf.length) {
    const b = buf[state.pos++];
    result += (b & 0x7f) * Math.pow(2, shift);
    if ((b & 0x80) === 0) break;
    shift += 7;
  }
  return result;
}

async function gunzipBytes(compressed: Uint8Array): Promise<Uint8Array> {
  const ds = new DecompressionStream('gzip');
  const writer = ds.writable.getWriter();
  const copy = new Uint8Array(compressed.byteLength);
  copy.set(compressed);
  writer.write(copy);
  writer.close();
  const out = await new Response(ds.readable).arrayBuffer();
  return new Uint8Array(out);
}

async function parseDirectory(compressedDir: Uint8Array): Promise<PmEntry[]> {
  const raw = await gunzipBytes(compressedDir);
  const st = { pos: 0 };
  const n = readVarint(raw, st);
  const entries: PmEntry[] = [];
  let lastId = 0;
  for (let i = 0; i < n; i++) {
    lastId += readVarint(raw, st);
    entries.push({ tileId: lastId, offset: 0, length: 0, runLength: 0 });
  }
  for (let i = 0; i < n; i++) entries[i].runLength = readVarint(raw, st);
  for (let i = 0; i < n; i++) entries[i].length = readVarint(raw, st);
  for (let i = 0; i < n; i++) {
    const tmp = readVarint(raw, st);
    entries[i].offset =
      i > 0 && tmp === 0 ? entries[i - 1].offset + entries[i - 1].length : tmp - 1;
  }
  return entries;
}

function rotateHilbert(n: number, x: number, y: number, rx: number, ry: number): [number, number] {
  if (ry === 0) {
    if (rx !== 0) {
      x = n - 1 - x;
      y = n - 1 - y;
    }
    return [y, x];
  }
  return [x, y];
}

function zxyToTileId(z: number, x: number, y: number): number {
  let acc = (Math.pow(2, z * 2) - 1) / 3;
  let cx = x;
  let cy = y;
  for (let a = z - 1; a >= 0; a--) {
    const s = 1 << a;
    const rx = s & cx;
    const ry = s & cy;
    acc += ((3 * rx) ^ ry) * Math.pow(2, a);
    [cx, cy] = rotateHilbert(s, cx, cy, rx, ry);
  }
  return acc;
}

function findTileEntry(entries: PmEntry[], tileId: number): PmEntry | null {
  let m = 0;
  let n = entries.length - 1;
  while (m <= n) {
    const k = (m + n) >> 1;
    const diff = tileId - entries[k].tileId;
    if (diff > 0) m = k + 1;
    else if (diff < 0) n = k - 1;
    else return entries[k];
  }
  if (n >= 0) {
    if (entries[n].runLength === 0 || tileId - entries[n].tileId < entries[n].runLength) {
      return entries[n];
    }
  }
  return null;
}

async function loadPmArchive(assetUrl: string) {
  const cached = pmtilesArchiveCache.get(assetUrl);
  if (cached) return cached;
  const resp = await fetch(assetUrl);
  if (!resp.ok) throw new Error(`Failed to load offline PMTiles (${assetUrl}): ${resp.status}`);
  const bytes = new Uint8Array(await resp.arrayBuffer());
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const header: PmHeader = {
    rootOffset: readUint64LE(view, 8),
    rootLength: readUint64LE(view, 16),
    leafOffset: readUint64LE(view, 40),
    leafLength: readUint64LE(view, 48),
    tileDataOffset: readUint64LE(view, 56),
  };
  const rootDir = bytes.subarray(header.rootOffset, header.rootOffset + header.rootLength);
  const rootEntries = await parseDirectory(rootDir);
  const entry = { header, rootEntries, bytes };
  pmtilesArchiveCache.set(assetUrl, entry);
  return entry;
}

export function ensureOfflinePmtilesProtocol(): void {
  if (pmtilesProtocolRegistered) return;
  pmtilesProtocolRegistered = true;

  maplibregl.addProtocol('pmtiles', async (params) => {
    // Format: pmtiles://./data/overview_z0_6.pmtiles/{z}/{x}/{y}
    const stripped = params.url.replace(/^pmtiles:\/\//, '');
    const match = stripped.match(/^(.*)\/(\d+)\/(\d+)\/(\d+)$/);
    if (!match) return { data: new Uint8Array(0) };
    const [, assetUrl, zS, xS, yS] = match;
    const z = Number(zS);
    const x = Number(xS);
    const y = Number(yS);

    try {
      const archive = await loadPmArchive(assetUrl);
      const tileId = zxyToTileId(z, x, y);
      let found = findTileEntry(archive.rootEntries, tileId);
      if (found && found.runLength === 0) {
        const leafStart = archive.header.leafOffset + found.offset;
        const leafDir = archive.bytes.subarray(leafStart, leafStart + found.length);
        const leafEntries = await parseDirectory(leafDir);
        found = findTileEntry(leafEntries, tileId);
      }
      if (!found || found.length === 0) {
        return { data: new Uint8Array(0) };
      }
      const start = archive.header.tileDataOffset + found.offset;
      const gzTile = archive.bytes.subarray(start, start + found.length);
      const mvt = await gunzipBytes(gzTile);
      return { data: mvt };
    } catch {
      return { data: new Uint8Array(0) };
    }
  });
}

// ---------------------------------------------------------------------------
// Geodesic Ring & Picker Controller (PACE Bullseye + Layer Picker)
// ---------------------------------------------------------------------------

export function buildCircleRingGeoJson(
  lon: number,
  lat: number,
  radiusMiles: number,
  steps = 48,
): Array<[number, number]> {
  const radiusKm = radiusMiles * 1.609344;
  const earthKm = 6371.0088;
  const latRad = (lat * Math.PI) / 180;
  const lonRad = (lon * Math.PI) / 180;
  const ang = radiusKm / earthKm;

  const coords: Array<[number, number]> = [];
  for (let i = 0; i <= steps; i++) {
    const bearing = (2 * Math.PI * i) / steps;
    const destLat = Math.asin(
      Math.sin(latRad) * Math.cos(ang) +
        Math.cos(latRad) * Math.sin(ang) * Math.cos(bearing),
    );
    const destLon =
      lonRad +
      Math.atan2(
        Math.sin(bearing) * Math.sin(ang) * Math.cos(latRad),
        Math.cos(ang) - Math.sin(latRad) * Math.sin(destLat),
      );
    coords.push([(destLon * 180) / Math.PI, (destLat * 180) / Math.PI]);
  }
  return coords;
}

export function buildOfflinePickerStyle(pmtilesUrl = OFFLINE_PMTILES_ASSET_URL): maplibregl.StyleSpecification {
  return {
    version: 8,
    sources: {
      'offline-overview': {
        type: 'vector',
        tiles: [`pmtiles://${pmtilesUrl}/{z}/{x}/{y}`],
        minzoom: 0,
        maxzoom: 6,
      },
      'picker-aoi': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'picker-bullseye': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'picker-bullseye-fill': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'picker-draft-line': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'companion-kml': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'companion-cot': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
      'companion-footprints': {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      },
    },
    layers: [
      { id: 'background', type: 'background', paint: { 'background-color': '#0d1412' } },
      {
        id: 'offline-land',
        type: 'fill',
        source: 'offline-overview',
        'source-layer': 'land',
        paint: { 'fill-color': '#18241e', 'fill-opacity': 0.9 },
      },
      {
        id: 'offline-states',
        type: 'line',
        source: 'offline-overview',
        'source-layer': 'boundaries',
        paint: { 'line-color': '#355447', 'line-width': 1.1 },
      },
      {
        id: 'offline-labels',
        type: 'circle',
        source: 'offline-overview',
        'source-layer': 'labels',
        paint: { 'circle-radius': 3.5, 'circle-color': '#2fd180', 'circle-stroke-width': 1, 'circle-stroke-color': '#0b1015' },
      },
      {
        id: 'picker-aoi-fill',
        type: 'fill',
        source: 'picker-aoi',
        paint: { 'fill-color': '#f2b234', 'fill-opacity': 0.18 },
      },
      {
        id: 'picker-aoi-line',
        type: 'line',
        source: 'picker-aoi',
        paint: { 'line-color': '#f2b234', 'line-width': 2 },
      },
      {
        id: 'picker-bullseye-fill',
        type: 'fill',
        source: 'picker-bullseye-fill',
        paint: {
          'fill-color': ['coalesce', ['get', 'color'], '#38bdf8'],
          'fill-opacity': ['coalesce', ['get', 'fillOpacity'], 0.09],
        },
      },
      {
        id: 'picker-bullseye-rings',
        type: 'line',
        source: 'picker-bullseye',
        paint: {
          'line-color': ['coalesce', ['get', 'color'], '#38bdf8'],
          'line-width': 2.2,
          'line-dasharray': [3, 1.5],
        },
      },
      {
        id: 'picker-draft-line',
        type: 'line',
        source: 'picker-draft-line',
        paint: { 'line-color': '#f2b234', 'line-width': 2.4, 'line-dasharray': [2, 1.5] },
      },
      {
        id: 'companion-kml-polygons',
        type: 'fill',
        source: 'companion-kml',
        filter: ['==', ['geometry-type'], 'Polygon'],
        paint: { 'fill-color': '#2fd180', 'fill-opacity': 0.28 },
      },
      {
        id: 'companion-kml-lines',
        type: 'line',
        source: 'companion-kml',
        filter: ['in', ['geometry-type'], ['literal', ['LineString', 'Polygon']]],
        paint: { 'line-color': '#38bdf8', 'line-width': 2.2 },
      },
      {
        id: 'companion-kml-points',
        type: 'circle',
        source: 'companion-kml',
        filter: ['==', ['geometry-type'], 'Point'],
        paint: { 'circle-radius': 5, 'circle-color': '#f2b234', 'circle-stroke-color': '#0b1015', 'circle-stroke-width': 1.5 },
      },
      {
        id: 'companion-cot-points',
        type: 'circle',
        source: 'companion-cot',
        paint: {
          'circle-radius': 6.5,
          'circle-color': ['coalesce', ['get', 'color'], '#38bdf8'],
          'circle-stroke-color': '#0b1015',
          'circle-stroke-width': 2,
        },
      },
    ],
  };
}

export class RegionPickerController {
  private map: maplibregl.Map | null = null;
  private mode: PickerBasemapMode = 'offline';
  private activeBbox: [number, number, number, number] = [-113.22, 37.14, -112.82, 37.50];
  private customPolygon: Array<[number, number]> | undefined;
  private draftPolygonVertices: Array<[number, number]> = [];
  private bullseyePins: BullseyePinSpec[] = [];
  private paceRings: PaceRingConfig[] = createDefaultPaceRings();
  private paceCenterMarker: maplibregl.Marker | null = null;
  private paceLabelMarkers: maplibregl.Marker[] = [];
  private polygonCornerMarkers: maplibregl.Marker[] = [];
  private polygonMidpointMarkers: maplibregl.Marker[] = [];
  private lastMarkerDragEndMs = 0;
  private cotLabelMarkers: maplibregl.Marker[] = [];
  private selfBeaconMarker: maplibregl.Marker | null = null;
  private userGpsMarker: maplibregl.Marker | null = null;
  private onBullseyeDragCb: ((lon: number, lat: number) => void) | null = null;
  private onPolygonChangeCb: ((vertices: Array<[number, number]>, opts?: { pushHistory?: boolean }) => void) | null = null;
  private selectedLayers: Set<ArchiveProjectKind> = new Set(['terrain', 'trails']);
  private bundleViewer = true;
  private loopbackBaseUrl = '';
  private mountedArchives = new Map<string, LoopbackArchiveSummary>();
  private archiveMapConfigs = new Map<
    string,
    {
      terrainEncoding?: 'rgba-cm-v2' | 'mapbox';
      vectorEncoding?: 'mlt' | 'mvt';
      vectorUrl?: string;
      imageryPriorityRank?: number;
      imageryTier?: string;
      imageryLayerType?: string;
      imageryTileExt?: 'webp' | 'avif';
    }
  >();
  private archiveMapConfigInflight = new Set<string>();
  private trailFeaturesByArchive = new Map<string, GeoJSON.Feature[]>();
  private trailFetchInflight = new Set<string>();
  private terrain3dEnabled = false;
  private pendingOverlaySync = false;
  private pendingIdleRetryBound = false;
  private styleReady = false;
  private paceLidarScope: PaceLidarScope = 'core_5mi';
  private paceMarineUhdEnabled = false;
  private paceTerrainUhdEnabled = false;
  private reliefVersion = 1;
  private lastTerrainSignature = '';
  private lastLandReliefMode: 'topo_sun' | 'lidar_mono' = 'topo_sun';
  private lastLandReliefLandOnly = false;
  private isOledRelief = false;
  private activeViewMode: MobileViewMode = 'topo';
  private onViewModeChangeCb: ((mode: MobileViewMode) => void) | null = null;
  private marineEncMounts = new Map<
    string,
    {
      archiveId: string;
      sourceId: string;
      prefix: string;
      layerIds: string[];
      soundingLayerId: string;
      contourLabelLayerId: string;
    }
  >();
  private trailsMvtMounts = new Map<string, { sourceId: string; layerIds: string[] }>();
  private mountedTrailsFeatureCounts = new Map<string, number>();
  private autoMarineTimer: ReturnType<typeof setTimeout> | null = null;
  private autoMarineInflight = false;
  private onMarineShaderChangeCb: ((cfg: MarineShaderConfig) => void) | null = null;
  private onMarineViewChangeCb: (() => void) | null = null;
  private tacticalTools: TacticalToolsHandle | null = null;
  private driveNav: MobileDriveHandle | null = null;
  private driveRequestPacksCb: ((hint?: string) => void) | null = null;
  private tacticalToggleCb: ((open: boolean) => void) | null = null;
  private driveToggleCb: ((open: boolean) => void) | null = null;
  private layerVis: LayerVisibilityState = {
    landSurface: 'satellite',
    imagery: true,
    imageryOpacity: 0.85,
    terrain: true,
    contours: true,
    land3dExag: DEFAULT_LAND_3D_EXAG,
    landReliefExag: 2.6,
    landSunElevationDeg: 26,
    landCastShadows: false,
    slopeOverlay: false,
    elevBandOverlay: false,
    elevBandMinM: 0,
    elevBandMaxM: 3500,
    marine: true,
    terrain3d: false,
    view3d: false,
    trails: true,
    streets: true,
    rfClutter: true,
    reliefMode: 'topo_sun',
    marinePreset: 'auto',
    marineDepthUnit: 'ft',
    marineSoundingDensity: 'balanced',
    marineShader: createDefaultMarineShaderConfig(),
    footprints: true,
    cot: true,
    aoi: true,
    hiddenArchives: [],
  };

  attachMap(map: maplibregl.Map): void {
    // Enable MapLibre GL JS 6.23.1 native GPU relief (color-relief + hillshade) — zero CPU hillshade worker hammering!
    setGpuReliefMode(true);
    this.tacticalTools?.destroy();
    this.tacticalTools = null;
    this.driveNav?.destroy();
    this.driveNav = null;
    this.map = map;
    this.styleReady = Boolean(map.isStyleLoaded() || (map.getStyle()?.layers?.length ?? 0) > 0);
    map.on('style.load', () => {
      this.styleReady = true;
      if (this.pendingOverlaySync) {
        this.pendingOverlaySync = false;
        this.refreshMapOverlays();
      }
    });
    map.on('styledata', () => {
      if ((this.styleReady || map.isStyleLoaded()) && this.pendingOverlaySync) {
        this.pendingOverlaySync = false;
        this.refreshMapOverlays();
      } else {
        this.enforceOverlayZOrder();
      }
    });
    map.on('idle', () => {
      this.enforceOverlayZOrder();
    });
    map.on('load', () => {
      this.styleReady = true;
      this.refreshMapOverlays();
      this.enforceOverlayZOrder();
      this.sync3dSky();
    });
    map.on('zoomend', () => {
      if (this.bullseyePins.length > 0) {
        this.syncPaceRimLabelsOnly();
      }
    });
    map.on('pitchend', () => {
      if (this.bullseyePins.length > 0) {
        this.syncPaceRimLabelsOnly();
      }
      this.sync3dSky();
    });
    map.on('moveend', () => {
      this.scheduleAutoMarineDepthRange();
      this.onMarineViewChangeCb?.();
    });
    this.tacticalTools = mountTacticalTools(map, {
      getTrailsGeoJson: () => this.getMountedTrailsGeoJson(),
      onToggle: (open) => this.tacticalToggleCb?.(open),
    });
    this.driveNav = mountMobileDriveNav(map, {
      getLoopbackBaseUrl: () => this.loopbackBaseUrl,
      getRoutingArchives: () => this.getMountedRoutingArchives(),
      getAddressesArchives: () => this.getMountedAddressesArchives(),
      getTrailsGeoJson: () => this.getMountedTrailsGeoJson(),
      onRequestPacks: (hint) => this.driveRequestPacksCb?.(hint),
      onToggle: (open) => this.driveToggleCb?.(open),
    });
    this.refreshMapOverlays();
  }

  setDriveRequestPacksHandler(cb: ((hint?: string) => void) | null): void {
    this.driveRequestPacksCb = cb;
  }

  setOverlayToggleHandlers(handlers: {
    onTacticalToggle?: (open: boolean) => void;
    onDriveToggle?: (open: boolean) => void;
  }): void {
    this.tacticalToggleCb = handlers.onTacticalToggle ?? null;
    this.driveToggleCb = handlers.onDriveToggle ?? null;
  }

  getTacticalTools(): TacticalToolsHandle | null {
    return this.tacticalTools;
  }

  getDriveNav(): MobileDriveHandle | null {
    return this.driveNav;
  }

  getBasemapMode(): PickerBasemapMode {
    return this.mode;
  }

  getLoopbackBaseUrl(): string {
    return this.loopbackBaseUrl;
  }

  setLoopbackBaseUrl(url: string): void {
    this.loopbackBaseUrl = url.replace(/\/+$/, '');
  }

  getMountedArchives(): LoopbackArchiveSummary[] {
    return Array.from(this.mountedArchives.values());
  }

  getOfflineWorldBasemap(): LoopbackArchiveSummary | undefined {
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch)) return arch;
    }
    return undefined;
  }

  hasOfflineWorldBasemap(): boolean {
    return Boolean(this.getOfflineWorldBasemap());
  }

  hasTerrainArchive(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch)) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (
        isTerrainUhdOverlayArchive(arch) ||
        arch.tiers.includes('terrain-uhd') ||
        arch.tiers.includes('terrain-base') ||
        arch.tiers.includes('terrain-lidar') ||
        arch.tiers.includes('terrain-30m-compare')
      ) {
        return true;
      }
    }
    return false;
  }

  private viewportIntersectsBounds(bounds?: [number, number, number, number]): boolean {
    if (!bounds || bounds.length !== 4) return true;
    if (!this.map) return true;
    try {
      const b = this.map.getBounds();
      return !(
        bounds[2] < b.getWest() ||
        bounds[0] > b.getEast() ||
        bounds[3] < b.getSouth() ||
        bounds[1] > b.getNorth()
      );
    } catch {
      return true;
    }
  }

  hasMountedLandDemInViewport(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch)) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      const hasLandTier =
        isTerrainUhdOverlayArchive(arch) ||
        arch.tiers.includes('terrain-uhd') ||
        arch.tiers.includes('terrain-base') ||
        arch.tiers.includes('terrain-lidar') ||
        arch.tiers.includes('terrain-30m-compare');
      if (!hasLandTier) continue;
      if (this.viewportIntersectsBounds(arch.bounds)) return true;
    }
    return false;
  }

  hasMountedMarineInViewport(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch)) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (!this.isMarineArchive(arch)) continue;
      if (this.viewportIntersectsBounds(arch.bounds)) return true;
    }
    return false;
  }

  hasVisibleLandDem(): boolean {
    return this.layerVis.terrain && this.hasMountedLandDemInViewport();
  }

  hasVisibleMarineBathy(): boolean {
    return this.layerVis.marine && this.hasMountedMarineInViewport();
  }

  hasMountedImageryArchive(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch)) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (arch.tiers.includes('imagery')) return true;
    }
    return false;
  }

  hasMountedStreetsArchive(): boolean {
    return this.getMountedStreetsArchives().length > 0;
  }

  getMountedStreetsArchives(): LoopbackArchiveSummary[] {
    const out: LoopbackArchiveSummary[] = [];
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch) || arch.isUiPack) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (this.isStreetsArchive(arch)) out.push(arch);
    }
    return out;
  }

  getMountedRoutingArchives(): LoopbackArchiveSummary[] {
    const out: LoopbackArchiveSummary[] = [];
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch) || arch.isUiPack) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (isRoutingArchive(arch)) out.push(arch);
    }
    return out;
  }

  getMountedAddressesArchives(): LoopbackArchiveSummary[] {
    const out: LoopbackArchiveSummary[] = [];
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch) || arch.isUiPack) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (isAddressesArchive(arch)) out.push(arch);
    }
    return out;
  }

  hasMountedRfClutterArchive(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch) || arch.isUiPack) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (this.isRfClutterArchive(arch)) return true;
    }
    return false;
  }

  hasMountedImageryInViewport(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch)) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (!arch.tiers.includes('imagery')) continue;
      if (this.viewportIntersectsBounds(arch.bounds)) return true;
    }
    return false;
  }

  getEffectiveLandSurface(): LandSurfaceMode {
    if (this.layerVis.landSurface === 'satellite' && !this.hasMountedImageryArchive()) {
      return 'topo_sun';
    }
    return this.layerVis.landSurface;
  }

  mountLoopbackArchive(loopbackBaseUrl: string, archive: LoopbackArchiveSummary): void {
    this.loopbackBaseUrl = loopbackBaseUrl.replace(/\/+$/, '');
    this.mountedArchives.set(archive.archiveId, archive);
    this.fetchArchiveMapConfig(archive.archiveId);
    this.refreshMapOverlays();
  }

  private teardownMarineEncMounts(): void {
    if (this.map) {
      for (const m of this.marineEncMounts.values()) {
        for (const lid of m.layerIds) {
          if (this.map.getLayer(lid)) {
            try { this.map.removeLayer(lid); } catch { /* ignore */ }
          }
        }
        if (this.map.getSource(m.sourceId)) {
          try { this.map.removeSource(m.sourceId); } catch { /* ignore */ }
        }
      }
    }
    this.marineEncMounts.clear();
  }

  private fetchArchiveMapConfig(archiveId: string): void {
    if (!this.loopbackBaseUrl || this.archiveMapConfigs.has(archiveId) || this.archiveMapConfigInflight.has(archiveId)) {
      return;
    }
    this.archiveMapConfigInflight.add(archiveId);
    const encId = encodeURIComponent(archiveId);
    fetch(`${this.loopbackBaseUrl}/content/${encId}/map-config.json`)
      .then((resp) => (resp.ok ? resp.json() : null))
      .then((cfg: Record<string, unknown> | null) => {
        if (!cfg || typeof cfg !== 'object') {
          this.archiveMapConfigs.set(archiveId, {});
          return;
        }
        const rawTerr = typeof cfg.terrainEncoding === 'string' ? cfg.terrainEncoding.trim().toLowerCase() : '';
        const rawVec = typeof cfg.vectorEncoding === 'string' ? cfg.vectorEncoding.trim().toLowerCase() : '';
        const sources = cfg.sources && typeof cfg.sources === 'object' ? (cfg.sources as Record<string, unknown>) : null;
        const vectorUrl = sources && typeof sources.vector === 'string' && sources.vector.trim() ? sources.vector.trim() : undefined;
        const imgTpl =
          (sources && typeof sources.imagery === 'string' ? sources.imagery : '') ||
          (sources && typeof sources.tiles === 'string' ? sources.tiles : '');
        const imageryTileExt: 'webp' | 'avif' | undefined = /\.avif(\?|$)/i.test(imgTpl)
          ? 'avif'
          : /\.webp(\?|$)/i.test(imgTpl)
            ? 'webp'
            : undefined;
        const rawPriorityRank =
          typeof cfg.priorityRank === 'number'
            ? cfg.priorityRank
            : typeof cfg.priority_rank === 'number'
              ? cfg.priority_rank
              : undefined;
        const imageryTier = typeof cfg.tier === 'string' ? cfg.tier : undefined;
        const imageryLayerType =
          typeof cfg.layerType === 'string'
            ? cfg.layerType
            : typeof cfg.layer_type === 'string'
              ? cfg.layer_type
              : undefined;
        const parsed = {
          terrainEncoding: rawTerr === 'rgba-cm-v2' ? ('rgba-cm-v2' as const) : rawTerr === 'mapbox' ? ('mapbox' as const) : undefined,
          vectorEncoding: rawVec === 'mlt' ? ('mlt' as const) : rawVec === 'mvt' ? ('mvt' as const) : undefined,
          vectorUrl,
          imageryPriorityRank: rawPriorityRank,
          imageryTier,
          imageryLayerType,
          imageryTileExt,
        };
        this.archiveMapConfigs.set(archiveId, parsed);
        if (
          parsed.terrainEncoding === 'rgba-cm-v2' ||
          parsed.vectorEncoding === 'mlt' ||
          parsed.vectorUrl ||
          parsed.imageryTileExt === 'avif' ||
          parsed.imageryPriorityRank !== undefined ||
          parsed.imageryTier !== undefined
        ) {
          this.teardownMarineEncMounts();
          this.refreshMapOverlays();
        }
      })
      .catch(() => {
        this.archiveMapConfigs.set(archiveId, {});
      })
      .finally(() => {
        this.archiveMapConfigInflight.delete(archiveId);
      });
  }

  unmountLoopbackArchive(archiveId: string): void {
    this.mountedArchives.delete(archiveId);
    this.archiveMapConfigs.delete(archiveId);
    this.archiveMapConfigInflight.delete(archiveId);
    this.trailFeaturesByArchive.delete(archiveId);
    this.trailFetchInflight.delete(archiveId);
    this.updateTrailsSourceOnly();
    this.updateMarineUhdCoverageSourceOnly();
    this.updateTerrainUhdCoverageSourceOnly();
    if (!this.map) return;
    const prefix = `zim-${archiveId}`;
    for (const layer of this.map.getStyle()?.layers ?? []) {
      if (layer.id.startsWith(prefix)) {
        try { this.map.removeLayer(layer.id); } catch { /* ignore */ }
      }
    }
    for (const srcId of Object.keys(this.map.getStyle()?.sources ?? {})) {
      if (srcId.startsWith(prefix)) {
        try { this.map.removeSource(srcId); } catch { /* ignore */ }
      }
    }
  }

  setTerrain3dEnabled(enabled: boolean): void {
    this.terrain3dEnabled = Boolean(enabled);
    this.layerVis.terrain3d = this.terrain3dEnabled;
    this.syncTerrain3d();
    if (this.bullseyePins.length > 0) {
      this.syncPaceRimLabelsOnly();
    }
  }

  set3dPitch(deg: number, duration = 250): void {
    const clamped = Math.max(0, Math.min(82, Number.isFinite(deg) ? deg : 0));
    this.layerVis.view3d = clamped > 0;
    this.map?.easeTo({ pitch: clamped, duration });
    this.sync3dSky(clamped);
  }

  onMarineShaderChange(cb: ((cfg: MarineShaderConfig) => void) | null): void {
    this.onMarineShaderChangeCb = cb;
  }

  onMarineViewChange(cb: (() => void) | null): void {
    this.onMarineViewChangeCb = cb;
  }

  getMarineShaderConfig(): MarineShaderConfig {
    return {
      ...this.layerVis.marineShader,
      customColors: [...this.layerVis.marineShader.customColors] as [string, string, string],
    };
  }

  private scheduleAutoMarineDepthRange(delayMs = 450): void {
    if (!this.layerVis.marineShader.autoMode || !this.hasMarineArchive()) return;
    if (this.autoMarineTimer) clearTimeout(this.autoMarineTimer);
    this.autoMarineTimer = setTimeout(() => {
      this.autoMarineTimer = null;
      void this.applyAutoMarineDepthRange(false);
    }, delayMs);
  }

  async applyAutoMarineDepthRange(force = false): Promise<MarineShaderConfig> {
    if (!this.map || !this.hasMarineArchive() || !this.layerVis.marineShader.autoMode) {
      return this.getMarineShaderConfig();
    }
    if (this.autoMarineInflight && !force) {
      return this.getMarineShaderConfig();
    }
    this.autoMarineInflight = true;
    try {
      const b = this.map.getBounds();
      const bbox: [number, number, number, number] = [
        b.getWest(),
        b.getSouth(),
        b.getEast(),
        b.getNorth(),
      ];
      const est = await estimateViewportMarineDepthRange(bbox, this.map.getZoom());
      if (!est || !this.layerVis.marineShader.autoMode) {
        return this.getMarineShaderConfig();
      }
      const cur = this.layerVis.marineShader;
      const dMin = Math.abs(est.minDepthM - cur.minDepthM);
      const dMax = Math.abs(est.maxDepthM - cur.maxDepthM);
      const relMax = cur.maxDepthM > 0 ? dMax / cur.maxDepthM : 1;
      const changed =
        force ||
        dMin >= 3 ||
        dMax >= 4 ||
        relMax >= 0.15 ||
        cur.exaggeration !== est.exaggeration ||
        cur.sunElevationDeg !== est.sunElevationDeg;
      if (changed) {
        this.layerVis.marineShader = {
          ...cur,
          minDepthM: est.minDepthM,
          maxDepthM: est.maxDepthM,
          exaggeration: est.exaggeration,
          sunElevationDeg: est.sunElevationDeg,
        };
        this.updateMarineReliefLayerFast();
        this.onMarineShaderChangeCb?.(this.getMarineShaderConfig());
      }
    } finally {
      this.autoMarineInflight = false;
    }
    return this.getMarineShaderConfig();
  }

  private getContourMaxDemZoom(): number {
    let maxZ = 15;
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch) || arch.isUiPack) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      const tz = arch.tierZooms ?? {};
      const cand = Math.max(
        tz['terrain-uhd']?.[1] ?? 0,
        tz['terrain-lidar']?.[1] ?? 0,
        tz['terrain-base']?.[1] ?? 0,
        isTerrainUhdOverlayArchive(arch) ? 17 : 0,
      );
      if (cand > maxZ) maxZ = cand;
    }
    return Math.max(12, Math.min(17, maxZ));
  }

  private buildLandContourTileUrl(): string {
    const maxDemZoom = this.getContourMaxDemZoom();
    return buildContourTileUrl(
      {
        units: this.layerVis.marineDepthUnit === 'm' ? 'm' : 'ft',
        density: 'standard',
        smoothLidar: true,
        maxDemZoom,
      },
      this.reliefVersion,
    );
  }

  private updateContoursLayerFast(): void {
    if (!this.map) return;
    const src = this.map.getSource('nosignal-contours') as maplibregl.VectorTileSource | undefined;
    if (!src) return;
    this.reliefVersion += 1;
    try {
      src.setTiles([this.buildLandContourTileUrl()]);
      const caches = (this.map.style as unknown as { sourceCaches?: Record<string, { clearTiles?: () => void }> })?.sourceCaches;
      caches?.['nosignal-contours']?.clearTiles?.();
    } catch { /* ignore if style transitioning */ }
  }

  private buildAnalysisTileUrl(): string {
    const mode: LandMode = this.layerVis.slopeOverlay ? 'slope_grade' : 'elev_band';
    return buildTerrainReliefUrl({
      mode,
      compareTier: '1m',
      sunAzimuthDeg: 315,
      sunElevationDeg: 35,
      exaggeration: 2.0,
      multiDir: true,
      minElevM: this.layerVis.elevBandMinM,
      maxElevM: this.layerVis.elevBandMaxM,
      version: this.reliefVersion,
      themeMode: this.effectiveReliefTheme(),
      landOnly: true,
    });
  }

  private updateLandReliefLayerFast(): void {
    if (!this.map) return;
    const themeMode = this.effectiveReliefTheme();
    const effSurface = this.getEffectiveLandSurface();
    const landMode: LandMode = effSurface === 'lidar_mono' ? 'lidar_mono' : 'topo_sun';
    this.lastLandReliefMode = landMode;
    this.lastLandReliefLandOnly = this.hasActiveMarineArchive();

    if (this.map.getLayer('nosignal-color-relief-layer')) {
      try {
        this.map.setPaintProperty(
          'nosignal-color-relief-layer',
          'color-relief-color',
          buildNativeColorReliefExpression({
            mode: landMode,
            themeMode,
            minElevM: this.layerVis.elevBandMinM,
            maxElevM: this.layerVis.elevBandMaxM,
            waterOnly: false,
          }) as unknown as maplibregl.ExpressionSpecification,
        );
      } catch { /* ignore if style transitioning */ }
    }
    if (this.map.getLayer('nosignal-relief-layer')) {
      const hsPaint = buildNativeHillshadePaint({
        method: 'multidirectional',
        azimuthDeg: 315,
        altitudeDeg: this.layerVis.landSunElevationDeg || 26,
        exaggeration: Math.min(1.0, (this.layerVis.landReliefExag || 2.6) * 0.25),
        themeMode,
        multiDir: true,
      });
      for (const [k, v] of Object.entries(hsPaint)) {
        try {
          (this.map.setPaintProperty as (layerId: string, name: string, value: unknown) => void)(
            'nosignal-relief-layer',
            k,
            v,
          );
        } catch { /* ignore */ }
      }
    }
  }

  private updateAnalysisLayerFast(): void {
    if (!this.map) return;
    const src = this.map.getSource('nosignal-analysis') as maplibregl.RasterTileSource | undefined;
    if (!src) return;
    this.reliefVersion += 1;
    try {
      src.setTiles([this.buildAnalysisTileUrl()]);
      const caches = (this.map.style as unknown as { sourceCaches?: Record<string, { clearTiles?: () => void }> })?.sourceCaches;
      caches?.['nosignal-analysis']?.clearTiles?.();
    } catch { /* ignore if style transitioning */ }
  }

  private updateMarineReliefLayerFast(): void {
    if (!this.map) return;
    const ms = this.layerVis.marineShader;
    const themeMode = this.effectiveReliefTheme();
    if (this.map.getLayer('nosignal-marine-relief-layer')) {
      try {
        this.map.setPaintProperty(
          'nosignal-marine-relief-layer',
          'color-relief-color',
          buildNativeColorReliefExpression({
            mode: 'topo_sun',
            themeMode,
            minElevM: 0,
            maxElevM: 100,
            waterOnly: true,
            marinePalette: ms.palette,
            marineMinDepthM: ms.minDepthM,
            marineMaxDepthM: ms.maxDepthM,
          }) as unknown as maplibregl.ExpressionSpecification,
        );
        this.map.setPaintProperty('nosignal-marine-relief-layer', 'color-relief-opacity', ms.opacity);
      } catch { /* ignore if style transitioning */ }
    }
    if (this.map.getLayer('nosignal-marine-hillshade-layer')) {
      const mHsPaint = buildNativeHillshadePaint({
        method: ms.multiDir ? 'multidirectional' : 'igor',
        azimuthDeg: ms.sunAzimuthDeg,
        altitudeDeg: ms.sunElevationDeg,
        exaggeration: Math.min(0.75, ms.exaggeration * 0.16),
        themeMode,
        multiDir: ms.multiDir,
      });
      for (const [k, v] of Object.entries(mHsPaint)) {
        try {
          (this.map.setPaintProperty as (layerId: string, name: string, value: unknown) => void)(
            'nosignal-marine-hillshade-layer',
            k,
            v,
          );
        } catch { /* ignore */ }
      }
    }
  }

  private getMarineDemBathyScale(): number | undefined {
    if (!this.hasActiveMarineArchive()) return undefined;
    const exag = Math.max(1, Math.min(10, this.layerVis.marineShader.terrain3dExag));
    const landExag = Math.max(1.0, Math.min(3.0, this.layerVis.land3dExag || DEFAULT_LAND_3D_EXAG));
    return exag / landExag;
  }

  private updateDemBathyScaleFast(): void {
    if (!this.map || !this.hasActiveMarineArchive()) return;
    this.reliefVersion += 1;
    const nextUrl = buildTerrainDemUrl('1m', this.reliefVersion, this.getMarineDemBathyScale());
    const caches = (this.map.style as unknown as { sourceCaches?: Record<string, { clearTiles?: () => void }> })?.sourceCaches;
    for (const sid of ['nosignal-dem', 'nosignal-relief-dem', 'nosignal-marine-dem']) {
      const demSrc = this.map.getSource(sid) as maplibregl.RasterDEMTileSource | undefined;
      if (!demSrc) continue;
      try {
        demSrc.setTiles([nextUrl]);
        caches?.[sid]?.clearTiles?.();
      } catch { /* ignore if style transitioning */ }
    }
  }

  setMarineShaderConfig(
    patch: Partial<MarineShaderConfig>,
    opts?: { skipAutoTrigger?: boolean },
  ): MarineShaderConfig {
    const prev = this.layerVis.marineShader;
    const prev3d = prev.terrain3dExag;
    const next: MarineShaderConfig = {
      ...prev,
      ...patch,
      ...(patch.preset !== undefined ? { preset: normalizeMarinePresetId(patch.preset) } : {}),
      customColors: patch.customColors
        ? [patch.customColors[0], patch.customColors[1], patch.customColors[2]]
        : ([...prev.customColors] as [string, string, string]),
    };
    next.minDepthM = Math.max(0, Math.min(340, Math.round(next.minDepthM)));
    next.maxDepthM = Math.max(next.minDepthM + 5, Math.min(350, Math.round(next.maxDepthM)));
    next.exaggeration = Math.max(1, Math.min(16, Number(next.exaggeration)));
    next.terrain3dExag = Math.max(1, Math.min(10, Number(next.terrain3dExag)));
    next.sunAzimuthDeg = ((Math.round(next.sunAzimuthDeg) % 360) + 360) % 360;
    next.sunElevationDeg = Math.max(5, Math.min(75, Math.round(next.sunElevationDeg)));
    next.opacity = Math.max(0.25, Math.min(1.0, Number(next.opacity)));
    next.slopeStrength = Math.max(0.2, Math.min(1.5, Number(next.slopeStrength)));

    this.layerVis.marineShader = next;
    this.layerVis.marinePreset = next.preset;
    if (this.map?.getLayer('nosignal-marine-relief-layer')) {
      this.updateMarineReliefLayerFast();
    } else {
      this.lastTerrainSignature = '';
      this.refreshMapOverlays();
    }
    if (Math.abs(next.terrain3dExag - prev3d) > 0.01) {
      this.updateDemBathyScaleFast();
      this.syncTerrain3d();
    }
    if (next.autoMode && !opts?.skipAutoTrigger && this.hasMarineArchive()) {
      void this.applyAutoMarineDepthRange(true);
    }
    this.onMarineShaderChangeCb?.(this.getMarineShaderConfig());
    return this.getMarineShaderConfig();
  }

  setMarinePreset(presetId: MarineReliefPresetId | string): void {
    const normalizedId = normalizeMarinePresetId(presetId);
    const next = marineShaderConfigFromPreset(normalizedId, this.layerVis.marineShader);
    this.layerVis.marineShader = next;
    this.layerVis.marinePreset = next.preset;
    if (this.map?.getLayer('nosignal-marine-relief-layer')) {
      this.updateMarineReliefLayerFast();
      this.syncTerrain3d();
    } else {
      this.lastTerrainSignature = '';
      this.refreshMapOverlays();
    }
    if (next.autoMode && this.hasMarineArchive()) {
      void this.applyAutoMarineDepthRange(true);
    }
    this.onMarineShaderChangeCb?.(this.getMarineShaderConfig());
  }

  setMarineDepthUnit(unit: MarineDepthUnit): void {
    const normalized: MarineDepthUnit = unit === 'm' ? 'm' : 'ft';
    this.layerVis.marineDepthUnit = normalized;
    for (const mount of this.marineEncMounts.values()) {
      if (this.map?.getLayer(mount.soundingLayerId)) {
        try {
          this.map.setLayoutProperty(
            mount.soundingLayerId,
            'text-field',
            buildMarineSoundingTextField(normalized),
          );
        } catch { /* ignore if style transitioning */ }
      }
      if (this.map?.getLayer(mount.contourLabelLayerId)) {
        try {
          this.map.setLayoutProperty(
            mount.contourLabelLayerId,
            'text-field',
            buildMarineContourTextField(normalized),
          );
        } catch { /* ignore if style transitioning */ }
      }
    }
    if (this.map?.getSource('nosignal-contours')) {
      this.updateContoursLayerFast();
    }
  }

  setMarineSoundingDensity(density: MarineSoundingDensity): void {
    const normalized = normalizeMarineSoundingDensity(density);
    this.layerVis.marineSoundingDensity = normalized;
    const showSoundings =
      this.layerVis.marine && this.hasActiveMarineArchive() && normalized !== 'off';
    for (const mount of this.marineEncMounts.values()) {
      if (!this.map?.getLayer(mount.soundingLayerId)) continue;
      const archVisible = !this.layerVis.hiddenArchives.includes(mount.archiveId);
      try {
        this.map.setLayoutProperty(
          mount.soundingLayerId,
          'text-padding',
          getMarineSoundingPadding(normalized),
        );
        this.map.setLayoutProperty(
          mount.soundingLayerId,
          'visibility',
          showSoundings && archVisible ? 'visible' : 'none',
        );
        this.map.setLayerZoomRange(
          mount.soundingLayerId,
          getMarineSoundingMinZoom(normalized),
          24,
        );
      } catch { /* ignore if style transitioning */ }
    }
  }

  onViewModeChange(cb: ((mode: MobileViewMode) => void) | null): void {
    this.onViewModeChangeCb = cb;
  }

  getViewMode(): MobileViewMode {
    return this.activeViewMode;
  }

  getGpuReliefActive(): boolean {
    return isGpuReliefMode();
  }

  getLayerOrder(): string[] {
    return (this.map?.getStyle()?.layers ?? []).map((l) => l.id);
  }

  getMountedMarineEncIds(): string[] {
    return Array.from(this.marineEncMounts.keys());
  }

  resetNorth(duration = 400): void {
    if (!this.map) return;
    try {
      this.map.easeTo({ bearing: 0, pitch: 0, duration });
    } catch { /* ignore */ }
  }

  applyViewMode(mode: MobileViewMode): MobileViewMode {
    this.activeViewMode = mode;
    if (mode === 'streets') {
      this.setLayerVisibility({
        terrain: false,
        imagery: false,
        contours: false,
        streets: true,
        trails: true,
        marine: false,
        terrain3d: false,
        view3d: false,
      });
      this.set3dPitch(0, 350);
    } else if (mode === 'topo') {
      this.setLayerVisibility({
        terrain: true,
        landSurface: 'topo_sun',
        reliefMode: 'topo_sun',
        imagery: false,
        contours: true,
        streets: true,
        trails: true,
        marine: false,
        terrain3d: false,
        view3d: false,
      });
      this.set3dPitch(0, 350);
    } else if (mode === '3d-hybrid') {
      this.setLayerVisibility({
        terrain: true,
        landSurface: 'satellite',
        imagery: true,
        imageryOpacity: 1.0,
        contours: false,
        streets: true,
        trails: true,
        marine: this.hasActiveMarineArchive(),
        terrain3d: true,
        view3d: true,
      });
      this.set3dPitch(55, 450);
    } else if (mode === '3d-lidar') {
      this.setLayerVisibility({
        terrain: true,
        landSurface: 'lidar_mono',
        reliefMode: 'lidar_mono',
        imagery: false,
        contours: true,
        streets: true,
        trails: true,
        marine: false,
        terrain3d: true,
        view3d: true,
      });
      this.set3dPitch(60, 450);
    } else if (mode === 'marine') {
      // Day-first Hero S-102 Marine mode: NEVER forces OLED/Night mode; lifts vivid S-102
      // shaded bathymetry ABOVE flat water fills while preserving onshore streets & 3D buildings!
      const curMs = this.layerVis.marineShader;
      this.setMarineShaderConfig(
        {
          preset: 'auto',
          autoMode: true,
          palette: 'spectrum',
          exaggeration: Math.max(2.5, curMs.exaggeration),
          opacity: Math.max(0.92, curMs.opacity),
        },
        { skipAutoTrigger: true },
      );
      this.setLayerVisibility({
        terrain: true,
        landSurface: 'topo_sun',
        imagery: false,
        contours: false,
        streets: true,
        trails: true,
        marine: true,
        terrain3d: this.hasActiveMarineArchive() || this.hasTerrainArchive(),
        view3d: true,
      });
      this.set3dPitch(52, 450);
      if (this.hasMarineArchive()) {
        void this.applyAutoMarineDepthRange(true);
      }
    }
    this.enforceOverlayZOrder();
    this.onViewModeChangeCb?.(this.activeViewMode);
    return this.activeViewMode;
  }

  hasMarineArchive(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (this.isMarineArchive(arch)) return true;
    }
    return false;
  }

  private hasActiveMarineArchive(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (this.isMarineArchive(arch)) return true;
    }
    return false;
  }

  hasVisibleMarineUhdArchive(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (isMarineUhdOverlayArchive(arch)) return true;
    }
    return false;
  }

  setMarineUhdVisible(visible: boolean): LayerVisibilityState {
    const set = new Set(this.layerVis.hiddenArchives);
    for (const arch of this.mountedArchives.values()) {
      if (!isMarineUhdOverlayArchive(arch)) continue;
      if (visible) set.delete(arch.archiveId);
      else set.add(arch.archiveId);
    }
    this.layerVis.hiddenArchives = Array.from(set);
    if (this.map && this.map.isStyleLoaded()) {
      this.ensureLoopbackZimLayers();
    } else {
      this.applyLayerVisibility();
      this.syncTerrain3d();
    }
    this.onMarineViewChangeCb?.();
    return this.getLayerVisibilityState();
  }

  getMarineUhdOverlayStatus(catalogPacks: RemoteCatalogPack[] = []): MarineUhdOverlayStatus {
    const center = this.map?.getCenter();
    const lon = center?.lng ?? (this.activeBbox[0] + this.activeBbox[2]) / 2;
    const lat = center?.lat ?? (this.activeBbox[1] + this.activeBbox[3]) / 2;
    const zoom = this.map?.getZoom() ?? 10;

    let hasMountedUhd = false;
    let hasVisibleUhd = false;
    let hiddenArchiveId: string | undefined;
    let mountedMaxZ = 0;

    for (const arch of this.mountedArchives.values()) {
      if (!isMarineUhdOverlayArchive(arch)) continue;
      hasMountedUhd = true;
      const archMaxZ = arch.tierZooms?.['marine-s102']?.[1] ?? 17;
      if (archMaxZ > mountedMaxZ) mountedMaxZ = archMaxZ;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) {
        if (pointInAnyBox(lon, lat, arch.uhdCoverageBoxes, arch.bounds)) {
          hiddenArchiveId = arch.archiveId;
        }
      } else {
        hasVisibleUhd = true;
      }
    }

    const protoStatus = getActiveMarineUhdStatusAt(lon, lat, zoom);
    const insideActiveBox = hasVisibleUhd && protoStatus.insideBox;
    const badgeLabel = insideActiveBox
      ? (protoStatus.label || (protoStatus.maxZoom >= 17 ? 'S-102 UHD · 1m' : 'S-102 UHD · 2m'))
      : '';

    let availablePack: RemoteCatalogPack | undefined;
    let insideAvailableBox = false;
    let pillLabel = '';

    if (!insideActiveBox) {
      if (hiddenArchiveId) {
        insideAvailableBox = true;
        pillLabel = mountedMaxZ >= 17 ? '1m HD Bathy · Tap to Enable' : '2m HD Bathy · Tap to Enable';
      } else {
        const mountedNames = new Set(Array.from(this.mountedArchives.values()).map((a) => a.filename));
        for (const p of catalogPacks) {
          if (!isMarineUhdOverlayArchive(p)) continue;
          if (mountedNames.has(p.filename)) continue;
          if (pointInAnyBox(lon, lat, p.uhdCoverageBoxes, p.bounds)) {
            availablePack = p;
            insideAvailableBox = true;
            const pMaxZ = p.tierZooms?.['marine-s102']?.[1] ?? 17;
            const res = pMaxZ >= 17 ? '1m' : '2m';
            const mb = p.sizeBytes ? ` · ${Math.max(1, Math.round(p.sizeBytes / (1024 * 1024)))} MB` : '';
            pillLabel = `${res} HD Bathy Available${mb}`;
            break;
          }
        }
      }
    }

    return {
      hasMountedUhd,
      hasVisibleUhd,
      insideActiveBox,
      maxZoom: protoStatus.maxZoom || mountedMaxZ,
      badgeLabel,
      insideAvailableBox,
      pillLabel,
      availablePack,
      hiddenArchiveId,
    };
  }

  hasVisibleTerrainUhdArchive(): boolean {
    for (const arch of this.mountedArchives.values()) {
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      if (isTerrainUhdOverlayArchive(arch)) return true;
    }
    return false;
  }

  setTerrainUhdVisible(visible: boolean): LayerVisibilityState {
    const set = new Set(this.layerVis.hiddenArchives);
    for (const arch of this.mountedArchives.values()) {
      if (!isTerrainUhdOverlayArchive(arch)) continue;
      if (visible) set.delete(arch.archiveId);
      else set.add(arch.archiveId);
    }
    this.layerVis.hiddenArchives = Array.from(set);
    if (this.map && this.map.isStyleLoaded()) {
      this.ensureLoopbackZimLayers();
    } else {
      this.applyLayerVisibility();
      this.syncTerrain3d();
    }
    this.onMarineViewChangeCb?.();
    return this.getLayerVisibilityState();
  }

  getTerrainUhdOverlayStatus(catalogPacks: RemoteCatalogPack[] = []): TerrainUhdOverlayStatus {
    const center = this.map?.getCenter();
    const lon = center?.lng ?? (this.activeBbox[0] + this.activeBbox[2]) / 2;
    const lat = center?.lat ?? (this.activeBbox[1] + this.activeBbox[3]) / 2;
    const zoom = this.map?.getZoom() ?? 10;

    let hasMountedUhd = false;
    let hasVisibleUhd = false;
    let hiddenArchiveId: string | undefined;
    let mountedMaxZ = 0;

    const mountedRegions = new Set<string>();
    let hasNonUhdBaseTerrain = false;
    let firstVisibleUhdBox: [number, number, number, number] | undefined;
    for (const arch of this.mountedArchives.values()) {
      if (arch.region) mountedRegions.add(arch.region.toLowerCase());
      const hidden = this.layerVis.hiddenArchives.includes(arch.archiveId);
      if (!isTerrainUhdOverlayArchive(arch)) {
        if (!hidden && (arch.tiers.includes('terrain-base') || arch.tiers.includes('terrain-lidar'))) {
          hasNonUhdBaseTerrain = true;
        }
        continue;
      }
      hasMountedUhd = true;
      const archMaxZ = arch.tierZooms?.['terrain-uhd']?.[1] ?? arch.tierZooms?.['terrain-lidar']?.[1] ?? 17;
      if (archMaxZ > mountedMaxZ) mountedMaxZ = archMaxZ;
      if (hidden) {
        if (pointInAnyBox(lon, lat, arch.uhdCoverageBoxes, arch.bounds)) {
          hiddenArchiveId = arch.archiveId;
        }
      } else {
        hasVisibleUhd = true;
        if (!firstVisibleUhdBox) {
          const box = arch.uhdCoverageBoxes?.[0] ?? arch.bounds;
          if (box && box.length === 4 && (box[2] - box[0]) < 180) {
            firstVisibleUhdBox = box;
          }
        }
      }
    }

    const protoStatus = getActiveTerrainUhdStatusAt(lon, lat, zoom);
    const insideActiveBox = hasVisibleUhd && protoStatus.insideBox;
    const effectiveMaxZ = protoStatus.maxZoom || mountedMaxZ || 17;
    const badgeLabel = insideActiveBox
      ? (protoStatus.label || (effectiveMaxZ >= 17 ? '1m UHD · z17' : '1m UHD · z16'))
      : '';

    let availablePack: RemoteCatalogPack | undefined;
    let insideAvailableBox = false;
    let pillLabel = '';
    let missingParentStates: string[] | undefined;
    let needsZoomIn = false;
    let targetCenter: [number, number] | undefined;

    if (insideActiveBox && !hasNonUhdBaseTerrain && zoom < 15.8) {
      needsZoomIn = true;
      insideAvailableBox = true;
      pillLabel = effectiveMaxZ >= 17 ? '1m UHD (z16–17) · Tap to Zoom In' : '1m UHD (z16) · Tap to Zoom In';
      targetCenter = [lon, lat];
    } else if (!insideActiveBox && hasVisibleUhd && !hasNonUhdBaseTerrain && firstVisibleUhdBox && zoom < 15.8) {
      needsZoomIn = true;
      insideAvailableBox = true;
      pillLabel = '1m UHD Loaded · Tap to Fly to z16';
      targetCenter = [
        (firstVisibleUhdBox[0] + firstVisibleUhdBox[2]) / 2,
        (firstVisibleUhdBox[1] + firstVisibleUhdBox[3]) / 2,
      ];
    }

    if (!insideActiveBox && !needsZoomIn) {
      if (hiddenArchiveId) {
        insideAvailableBox = true;
        pillLabel = mountedMaxZ >= 17 ? '1m UHD Terrain · Tap to Enable' : '1m UHD (z16) · Tap to Enable';
      } else {
        const mountedNames = new Set(Array.from(this.mountedArchives.values()).map((a) => a.filename));
        for (const p of catalogPacks) {
          if (!isTerrainUhdOverlayArchive(p)) continue;
          if (mountedNames.has(p.filename)) continue;
          if (pointInAnyBox(lon, lat, p.uhdCoverageBoxes, p.bounds)) {
            availablePack = p;
            insideAvailableBox = true;
            const pMaxZ = p.tierZooms?.['terrain-uhd']?.[1] ?? p.tierZooms?.['terrain-lidar']?.[1] ?? 17;
            const tierStr = pMaxZ >= 17 ? 'z16–17' : 'z16';
            const sizeStr = p.sizeBytes
              ? p.sizeBytes >= 1024 * 1024 * 1024
                ? ` · ${(p.sizeBytes / (1024 * 1024 * 1024)).toFixed(1)} GB`
                : ` · ${Math.max(1, Math.round(p.sizeBytes / (1024 * 1024)))} MB`
              : '';
            pillLabel = `1m UHD Terrain (${tierStr})${sizeStr}`;
            if (Array.isArray(p.overlaysBasePacks) && p.overlaysBasePacks.length > 0) {
              const missing = p.overlaysBasePacks.filter(
                (st) => !mountedRegions.has(st.toLowerCase()) && !mountedRegions.has(st.replace(/-/g, '_').toLowerCase()),
              );
              if (missing.length > 0) missingParentStates = missing;
            }
            break;
          }
        }
      }
    }

    return {
      hasMountedUhd,
      hasVisibleUhd,
      insideActiveBox,
      maxZoom: effectiveMaxZ,
      badgeLabel,
      insideAvailableBox,
      pillLabel,
      availablePack,
      hiddenArchiveId,
      missingParentStates,
      needsZoomIn,
      targetCenter,
    };
  }

  private applyPaceMarineUhdBoost(): void {
    const pRing = this.paceRings.find((r) => r.id === 'P');
    const aRing = this.paceRings.find((r) => r.id === 'A');
    const boostActive = this.paceMarineUhdEnabled || this.paceTerrainUhdEnabled;
    if (boostActive) {
      if (pRing && pRing.maxZoom < 17) pRing.maxZoom = 17;
      if (aRing && aRing.maxZoom < 16) aRing.maxZoom = 16;
    } else {
      if (pRing && pRing.maxZoom > 16) pRing.maxZoom = 16;
      if (aRing && aRing.maxZoom > 15) aRing.maxZoom = 15;
    }
  }

  setPaceMarineUhdEnabled(enabled: boolean): void {
    this.paceMarineUhdEnabled = Boolean(enabled);
    this.applyPaceMarineUhdBoost();
    this.refreshMapOverlays();
  }

  setPaceTerrainUhdEnabled(enabled: boolean): void {
    this.paceTerrainUhdEnabled = Boolean(enabled);
    this.applyPaceMarineUhdBoost();
    this.refreshMapOverlays();
  }

  private isMarineArchive(arch: LoopbackArchiveSummary): boolean {
    return (
      isMarineUhdOverlayArchive(arch) ||
      arch.tiers.includes('marine-s102') ||
      arch.tiers.includes('marine-s102-uhd') ||
      arch.tiers.includes('marine-bathy') ||
      arch.tiers.includes('marine-enc') ||
      /marinezim/i.test(arch.filename)
    );
  }

  private isStreetsArchive(arch: LoopbackArchiveSummary): boolean {
    const lk = String(arch.layerKind ?? '').trim().toLowerCase();
    // Pure standalone routing / address packs do not emit OpenMapTiles street vector layers.
    if (lk === 'routing' || lk === 'addresses' || lk === 'address') return false;
    if (/^(?:nosignal_routing_|nosignal_addresses_)/i.test(arch.filename)) return false;
    return (
      arch.tiers.includes('streets') ||
      arch.tiers.includes('streetzim') ||
      lk === 'streets' ||
      lk === 'streetzim' ||
      /^(?:nosignal_streets_|streetzim|osm-)/i.test(arch.filename)
    );
  }

  private isRfClutterArchive(arch: LoopbackArchiveSummary): boolean {
    const lk = String(arch.layerKind ?? '').trim().toLowerCase();
    return (
      arch.tiers.includes('rf-clutter') ||
      arch.tiers.includes('rf_clutter') ||
      lk === 'rf_clutter' ||
      lk === 'rf-clutter' ||
      /rf[_-]?clutter|landcover/i.test(arch.filename)
    );
  }

  isTerrain3dEnabled(): boolean {
    return this.terrain3dEnabled;
  }

  getPaceLidarScope(): PaceLidarScope {
    return this.paceLidarScope;
  }

  setPaceLidarScope(scope: PaceLidarScope): void {
    this.paceLidarScope = scope;
    const cRing = this.paceRings.find((r) => r.id === 'C');
    if (cRing) {
      cRing.maxZoom = scope === 'wide_25mi' ? 15 : 13;
    }
    this.refreshMapOverlays();
  }

  private effectiveReliefTheme(): 'day' | 'red-light' {
    // Online Liberty tiles are light, so OLED mode applies CSS invert() on the canvas.
    // Keep terrain relief in 'day' palette while online so it inverts to dark crimson instead of pink.
    if (!this.isOledRelief) return 'day';
    return this.mode === 'online' ? 'day' : 'red-light';
  }

  setOledThemeForRelief(oled: boolean): void {
    const next = Boolean(oled);
    if (this.isOledRelief === next) return;
    this.isOledRelief = next;
    setReliefThemeMode(this.effectiveReliefTheme());
    this.sync3dSky();
    if (this.map && this.mountedArchives.size > 0) {
      if (this.map.getSource('nosignal-dem')) {
        this.updateLandReliefLayerFast();
        if (this.map.getSource('nosignal-analysis')) {
          this.updateAnalysisLayerFast();
        }
        if (this.map.getLayer('nosignal-marine-relief-layer')) {
          this.updateMarineReliefLayerFast();
        }
        this.applyLayerVisibility();
      } else {
        this.refreshMapOverlays();
      }
    }
  }

  getLayerVisibilityState(): LayerVisibilityState {
    return {
      ...this.layerVis,
      marineShader: this.getMarineShaderConfig(),
      hiddenArchives: [...this.layerVis.hiddenArchives],
    };
  }

  setLayerVisibility(partial: Partial<LayerVisibilityState>): LayerVisibilityState {
    const prevEffSurface = this.getEffectiveLandSurface();
    const prevSlope = this.layerVis.slopeOverlay;
    const prevElevBand = this.layerVis.elevBandOverlay;
    const prevElevMin = this.layerVis.elevBandMinM;
    const prevElevMax = this.layerVis.elevBandMaxM;
    const prevLand3dExag = this.layerVis.land3dExag;
    const prevLandReliefExag = this.layerVis.landReliefExag;
    const prevLandSunEl = this.layerVis.landSunElevationDeg;
    const prevLandShadows = this.layerVis.landCastShadows;
    const prevHidden = this.layerVis.hiddenArchives.join(',');

    if (
      partial.landSurface === 'satellite' ||
      partial.landSurface === 'topo_sun' ||
      partial.landSurface === 'lidar_mono'
    ) {
      this.layerVis.landSurface = partial.landSurface;
      this.layerVis.imagery = partial.landSurface === 'satellite';
      if (partial.landSurface !== 'satellite' && partial.reliefMode === undefined) {
        this.layerVis.reliefMode = partial.landSurface;
      }
    } else if (typeof partial.imagery === 'boolean') {
      this.layerVis.imagery = partial.imagery;
      if (partial.imagery) {
        this.layerVis.landSurface = 'satellite';
      } else if (this.layerVis.landSurface === 'satellite') {
        this.layerVis.landSurface = this.layerVis.reliefMode === 'lidar_mono' ? 'lidar_mono' : 'topo_sun';
      }
    }

    if (typeof partial.imageryOpacity === 'number' && Number.isFinite(partial.imageryOpacity)) {
      this.layerVis.imageryOpacity = Math.max(0.1, Math.min(1.0, partial.imageryOpacity));
    }
    if (typeof partial.terrain === 'boolean') this.layerVis.terrain = partial.terrain;
    if (typeof partial.contours === 'boolean') this.layerVis.contours = partial.contours;
    if (typeof partial.land3dExag === 'number' && Number.isFinite(partial.land3dExag)) {
      this.layerVis.land3dExag = Math.max(1.0, Math.min(3.0, Number(partial.land3dExag)));
    }
    if (typeof partial.landReliefExag === 'number' && Number.isFinite(partial.landReliefExag)) {
      this.layerVis.landReliefExag = Math.max(1.0, Math.min(4.0, Number(partial.landReliefExag)));
    }
    if (typeof partial.landSunElevationDeg === 'number' && Number.isFinite(partial.landSunElevationDeg)) {
      this.layerVis.landSunElevationDeg = Math.max(10, Math.min(70, Math.round(partial.landSunElevationDeg)));
    }
    if (typeof partial.landCastShadows === 'boolean') {
      this.layerVis.landCastShadows = partial.landCastShadows;
    }
    if (typeof partial.marine === 'boolean') this.layerVis.marine = partial.marine;
    if (typeof partial.terrain3d === 'boolean') {
      this.terrain3dEnabled = partial.terrain3d;
      this.layerVis.terrain3d = partial.terrain3d;
    }
    if (typeof partial.view3d === 'boolean') this.layerVis.view3d = partial.view3d;
    if (typeof partial.trails === 'boolean') this.layerVis.trails = partial.trails;
    if (typeof partial.streets === 'boolean') this.layerVis.streets = partial.streets;
    if (typeof partial.rfClutter === 'boolean') this.layerVis.rfClutter = partial.rfClutter;

    if (
      partial.reliefMode === 'topo_sun' ||
      partial.reliefMode === 'lidar_mono' ||
      partial.reliefMode === 'slope_grade' ||
      partial.reliefMode === 'elev_band'
    ) {
      this.layerVis.reliefMode = partial.reliefMode;
      if (partial.reliefMode === 'topo_sun' || partial.reliefMode === 'lidar_mono') {
        if (partial.landSurface === undefined && partial.imagery === undefined) {
          this.layerVis.landSurface = partial.reliefMode;
          this.layerVis.imagery = false;
        }
      } else if (partial.reliefMode === 'slope_grade') {
        if (partial.slopeOverlay === undefined) this.layerVis.slopeOverlay = true;
        if (partial.elevBandOverlay === undefined) this.layerVis.elevBandOverlay = false;
      } else if (partial.reliefMode === 'elev_band') {
        if (partial.elevBandOverlay === undefined) this.layerVis.elevBandOverlay = true;
        if (partial.slopeOverlay === undefined) this.layerVis.slopeOverlay = false;
      }
    }

    if (typeof partial.slopeOverlay === 'boolean') {
      this.layerVis.slopeOverlay = partial.slopeOverlay;
      if (partial.slopeOverlay && partial.elevBandOverlay === undefined) {
        this.layerVis.elevBandOverlay = false;
      }
    }
    if (typeof partial.elevBandOverlay === 'boolean') {
      this.layerVis.elevBandOverlay = partial.elevBandOverlay;
      if (partial.elevBandOverlay && partial.slopeOverlay === undefined) {
        this.layerVis.slopeOverlay = false;
      }
    }
    if (typeof partial.elevBandMinM === 'number' && Number.isFinite(partial.elevBandMinM)) {
      this.layerVis.elevBandMinM = Math.max(-100, Math.min(4800, Math.round(partial.elevBandMinM)));
    }
    if (typeof partial.elevBandMaxM === 'number' && Number.isFinite(partial.elevBandMaxM)) {
      this.layerVis.elevBandMaxM = Math.max(100, Math.min(6000, Math.round(partial.elevBandMaxM)));
    }
    if (this.layerVis.elevBandMaxM < this.layerVis.elevBandMinM + 100) {
      this.layerVis.elevBandMaxM = Math.min(6000, this.layerVis.elevBandMinM + 100);
    }

    if (
      partial.marineDepthUnit === 'ft' ||
      partial.marineDepthUnit === 'm'
    ) {
      this.setMarineDepthUnit(partial.marineDepthUnit);
    }
    if (typeof partial.marineSoundingDensity === 'string') {
      this.setMarineSoundingDensity(normalizeMarineSoundingDensity(partial.marineSoundingDensity));
    }
    if (partial.marineShader && typeof partial.marineShader === 'object') {
      const merged = {
        ...createDefaultMarineShaderConfig(),
        ...this.layerVis.marineShader,
        ...partial.marineShader,
      };
      merged.preset = normalizeMarinePresetId(merged.preset);
      if (!Array.isArray(merged.customColors) || merged.customColors.length !== 3) {
        merged.customColors = ['#f97316', '#06b6d4', '#1e1b4b'];
      }
      this.layerVis.marineShader = merged;
      this.layerVis.marinePreset = merged.preset;
    } else if (typeof partial.marinePreset === 'string') {
      const norm = normalizeMarinePresetId(partial.marinePreset);
      this.layerVis.marinePreset = norm;
      this.layerVis.marineShader = { ...this.layerVis.marineShader, preset: norm };
    }
    if (typeof partial.footprints === 'boolean') this.layerVis.footprints = partial.footprints;
    if (typeof partial.cot === 'boolean') this.layerVis.cot = partial.cot;
    if (typeof partial.aoi === 'boolean') this.layerVis.aoi = partial.aoi;
    if (Array.isArray(partial.hiddenArchives)) {
      this.layerVis.hiddenArchives = Array.from(new Set(partial.hiddenArchives));
    }
    this.layerVis.imagery = this.layerVis.landSurface === 'satellite';

    const hiddenChanged = prevHidden !== this.layerVis.hiddenArchives.join(',');
    if (hiddenChanged && this.map && this.map.isStyleLoaded()) {
      this.ensureLoopbackZimLayers();
    } else {
      const nextEffSurface = this.getEffectiveLandSurface();
      const landShaderChanged =
        Math.abs(this.layerVis.landReliefExag - prevLandReliefExag) > 0.01 ||
        this.layerVis.landSunElevationDeg !== prevLandSunEl ||
        this.layerVis.landCastShadows !== prevLandShadows;
      if ((nextEffSurface !== prevEffSurface && nextEffSurface !== 'satellite') || landShaderChanged) {
        this.updateLandReliefLayerFast();
      }
      if (Math.abs(this.layerVis.land3dExag - prevLand3dExag) > 0.01) {
        this.updateDemBathyScaleFast();
      }
      const analysisChanged =
        this.layerVis.slopeOverlay !== prevSlope ||
        this.layerVis.elevBandOverlay !== prevElevBand ||
        this.layerVis.elevBandMinM !== prevElevMin ||
        this.layerVis.elevBandMaxM !== prevElevMax;
      if (analysisChanged && (this.layerVis.slopeOverlay || this.layerVis.elevBandOverlay)) {
        this.updateAnalysisLayerFast();
      }
      this.applyLayerVisibility();
      this.syncTerrain3d();
    }
    return this.getLayerVisibilityState();
  }

  setArchiveVisibility(archiveId: string, visible: boolean): LayerVisibilityState {
    const set = new Set(this.layerVis.hiddenArchives);
    if (visible) set.delete(archiveId);
    else set.add(archiveId);
    this.layerVis.hiddenArchives = Array.from(set);
    if (this.map && this.map.isStyleLoaded()) {
      this.ensureLoopbackZimLayers();
    } else {
      this.applyLayerVisibility();
      this.syncTerrain3d();
    }
    return this.getLayerVisibilityState();
  }

  isArchiveVisible(archiveId: string): boolean {
    return !this.layerVis.hiddenArchives.includes(archiveId);
  }

  private applyLayerVisibility(): void {
    if (!this.map) return;

    const setVis = (layerId: string, visible: boolean) => {
      if (!this.map?.getLayer(layerId)) return;
      try {
        this.map.setLayoutProperty(layerId, 'visibility', visible ? 'visible' : 'none');
      } catch { /* ignore if style transitioning */ }
    };

    const effSurface = this.getEffectiveLandSurface();
    const showSatellite = this.layerVis.terrain && effSurface === 'satellite';
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch) || arch.isUiPack) continue;
      const archVisible = !this.layerVis.hiddenArchives.includes(arch.archiveId);
      const imgLayerId = `zim-${arch.archiveId}-imagery-layer`;
      if (this.map.getLayer(imgLayerId)) {
        setVis(imgLayerId, archVisible && showSatellite);
        try {
          this.map.setPaintProperty(imgLayerId, 'raster-opacity', this.layerVis.imageryOpacity);
        } catch { /* ignore */ }
      }
      const rfLayerId = `zim-${arch.archiveId}-rf-clutter-layer`;
      if (this.map.getLayer(rfLayerId)) {
        setVis(rfLayerId, archVisible && this.layerVis.rfClutter);
      }
      const showStreets = archVisible && this.layerVis.streets;
      for (const suffix of ['water', 'waterway-casing', 'waterway', 'roads-casing', 'roads', 'road-labels', 'place-labels']) {
        setVis(`zim-${arch.archiveId}-streets-${suffix}`, showStreets);
      }
    }

    const isDay = this.effectiveReliefTheme() === 'day';
    const hasActiveImagery = Array.from(this.mountedArchives.values()).some(
      (arch) => arch.tiers.includes('imagery') && !this.layerVis.hiddenArchives.includes(arch.archiveId),
    );
    const showLandColorRelief = this.layerVis.terrain && !(showSatellite && hasActiveImagery && this.layerVis.imageryOpacity >= 0.95);
    setVis('nosignal-color-relief-layer', showLandColorRelief);
    setVis('nosignal-relief-layer', this.layerVis.terrain && !showSatellite);
    if (this.map.getLayer('nosignal-color-relief-layer')) {
      const reliefOpacity = effSurface === 'lidar_mono'
        ? (isDay ? 0.98 : 0.95)
        : (isDay ? 0.96 : 0.94);
      try {
        this.map.setPaintProperty('nosignal-color-relief-layer', 'color-relief-opacity', reliefOpacity);
      } catch { /* ignore if style transitioning */ }
    }
    setVis('nosignal-dem-hillshade', showSatellite);
    if (this.map.getLayer('nosignal-dem-hillshade')) {
      try {
        this.map.setPaintProperty('nosignal-dem-hillshade', 'hillshade-exaggeration', 0.45);
      } catch { /* ignore if style transitioning */ }
    }

    const showContours = this.layerVis.terrain && this.layerVis.contours;
    setVis('nosignal-contours-minor', showContours);
    setVis('nosignal-contours-index', showContours);
    setVis('nosignal-contours-label', showContours);
    if (this.map.getLayer('nosignal-contours-minor')) {
      const contourTheme = this.isOledRelief ? 'red-light' : showSatellite ? 'dim-night' : 'day';
      const cPal = getContourPalette(contourTheme);
      const minorColor = showSatellite && !this.isOledRelief ? 'rgba(255, 245, 220, 0.36)' : cPal.minor;
      const indexColor = showSatellite && !this.isOledRelief ? 'rgba(255, 240, 200, 0.78)' : cPal.index;
      try {
        this.map.setPaintProperty('nosignal-contours-minor', 'line-color', minorColor);
        this.map.setPaintProperty('nosignal-contours-index', 'line-color', indexColor);
        if (this.map.getLayer('nosignal-contours-label')) {
          this.map.setPaintProperty('nosignal-contours-label', 'text-color', showSatellite && !this.isOledRelief ? '#fef3c7' : cPal.text);
          this.map.setPaintProperty('nosignal-contours-label', 'text-halo-color', showSatellite && !this.isOledRelief ? 'rgba(11, 16, 14, 0.88)' : cPal.halo);
        }
      } catch { /* ignore if style transitioning */ }
    }

    const showAnalysis = this.layerVis.terrain && (this.layerVis.slopeOverlay || this.layerVis.elevBandOverlay);
    setVis('nosignal-analysis-layer', showAnalysis);
    if (this.map.getLayer('nosignal-analysis-layer')) {
      const analysisOpacity = !isDay ? 0.80 : showSatellite ? 0.56 : 0.64;
      try {
        this.map.setPaintProperty('nosignal-analysis-layer', 'raster-opacity', analysisOpacity);
      } catch { /* ignore if style transitioning */ }
    }

    const showMarine = this.layerVis.marine && this.hasActiveMarineArchive();
    setVis('nosignal-marine-relief-layer', showMarine);
    setVis('nosignal-marine-hillshade-layer', showMarine);
    setVis('nosignal-marine-uhd-coverage', showMarine && this.hasVisibleMarineUhdArchive());
    setVis('nosignal-terrain-uhd-coverage', this.layerVis.terrain && this.hasVisibleTerrainUhdArchive());
    const soundingDensity = normalizeMarineSoundingDensity(this.layerVis.marineSoundingDensity);
    for (const mount of this.marineEncMounts.values()) {
      const archVisible = !this.layerVis.hiddenArchives.includes(mount.archiveId);
      const encVis = showMarine && archVisible;
      for (const lid of mount.layerIds) {
        if (lid === mount.soundingLayerId) {
          setVis(lid, encVis && soundingDensity !== 'off');
          if (this.map.getLayer(lid)) {
            try {
              this.map.setLayoutProperty(lid, 'text-padding', getMarineSoundingPadding(soundingDensity));
              this.map.setLayerZoomRange(lid, getMarineSoundingMinZoom(soundingDensity), 24);
            } catch { /* ignore if style transitioning */ }
          }
        } else {
          setVis(lid, encVis);
        }
      }
    }

    setVis('companion-trails-casing', this.layerVis.trails);
    setVis('companion-trails-line', this.layerVis.trails);
    setVis('companion-trails-label', this.layerVis.trails);
    for (const [archId, mount] of this.trailsMvtMounts.entries()) {
      const tVis = this.layerVis.trails && !this.layerVis.hiddenArchives.includes(archId);
      for (const lid of mount.layerIds) {
        setVis(lid, tVis);
      }
    }

    setVis('companion-footprints-fill', this.layerVis.footprints);
    setVis('companion-footprints-line', this.layerVis.footprints);

    // Keep canvas CoT circle layer hidden while unified DOM markers (dot + callsign pill)
    // render each teammate together — avoids floating sea-level vs terrain-elevation drift in 3D.
    setVis('companion-cot-points', false);
    for (const m of this.cotLabelMarkers) {
      m.getElement().style.display = this.layerVis.cot ? '' : 'none';
    }

    for (const id of [
      'picker-bullseye-fill',
      'picker-bullseye-rings',
      'picker-aoi-fill',
      'picker-aoi-line',
      'picker-draft-line',
    ]) {
      setVis(id, this.layerVis.aoi);
    }
    const aoiDisplay = this.layerVis.aoi ? '' : 'none';
    if (this.paceCenterMarker) this.paceCenterMarker.getElement().style.display = aoiDisplay;
    for (const m of this.paceLabelMarkers) m.getElement().style.display = aoiDisplay;
    for (const m of this.polygonCornerMarkers) m.getElement().style.display = aoiDisplay;
    for (const m of this.polygonMidpointMarkers) m.getElement().style.display = aoiDisplay;
    try { this.map.triggerRepaint(); } catch { /* ignore */ }
  }

  private sync3dSky(pitchOverride?: number): void {
    if (!this.map || !this.map.isStyleLoaded()) return;
    const pitch = pitchOverride ?? this.map.getPitch();
    const enableSky = !this.isOledRelief && (this.terrain3dEnabled || pitch > 20);
    try {
      if (enableSky) {
        this.map.setSky({
          'sky-color': '#183454',
          'horizon-color': '#7ba7c9',
          'fog-color': '#aec7da',
          'sky-horizon-blend': 0.65,
          'horizon-fog-blend': 0.5,
          'fog-ground-blend': 0.35,
          'atmosphere-blend': 0.6,
        });
      } else {
        this.map.setSky({
          'sky-color': '#000000',
          'horizon-color': '#000000',
          'fog-color': '#000000',
          'sky-horizon-blend': 0,
          'horizon-fog-blend': 0,
          'fog-ground-blend': 0,
          'atmosphere-blend': 0,
        });
      }
    } catch { /* ignore if style loading */ }
  }

  private syncTerrain3d(): void {
    if (!this.map) return;
    const hasAnyDemVisible = this.layerVis.terrain || this.layerVis.marine;
    if (!this.terrain3dEnabled || !hasAnyDemVisible) {
      if (this.map.getTerrain()) {
        try { this.map.setTerrain(null); } catch { /* ignore */ }
      }
      this.sync3dSky();
      return;
    }
    const targetExag = Math.max(1.0, Math.min(3.0, this.layerVis.land3dExag || DEFAULT_LAND_3D_EXAG));
    if (this.map.getSource('nosignal-dem')) {
      const cur = this.map.getTerrain();
      if (!cur || cur.source !== 'nosignal-dem' || Math.abs((cur.exaggeration ?? 0) - targetExag) > 0.01) {
        try {
          this.map.setTerrain({ source: 'nosignal-dem', exaggeration: targetExag });
        } catch { /* ignore if style loading */ }
      }
    } else if (this.map.getTerrain()) {
      try { this.map.setTerrain(null); } catch { /* ignore */ }
    }
    this.sync3dSky();
  }

  async setBasemapMode(mode: PickerBasemapMode): Promise<void> {
    this.mode = mode;
    setReliefThemeMode(this.effectiveReliefTheme());
    if (!this.map) return;
    this.styleReady = false;
    this.pendingOverlaySync = true;
    this.marineEncMounts.clear();
    this.trailsMvtMounts.clear();
    const worldZim = this.getOfflineWorldBasemap();
    if (mode === 'online' && !isStrictOfflineAirGap()) {
      this.map.setStyle(OPENFREEMAP_LIBERTY_STYLE_URL);
    } else if (worldZim && this.loopbackBaseUrl) {
      this.map.setStyle(buildLoopbackBasemapStyle(this.loopbackBaseUrl, worldZim));
    } else {
      ensureOfflinePmtilesProtocol();
      this.map.setStyle(buildOfflinePickerStyle());
    }
    this.map.once('styledata', () => {
      if (this.map?.isStyleLoaded()) {
        this.pendingOverlaySync = false;
        this.refreshMapOverlays();
      }
    });
  }

  setBbox(bbox: [number, number, number, number]): void {
    this.activeBbox = bbox;
    this.customPolygon = [
      [bbox[0], bbox[1]],
      [bbox[2], bbox[1]],
      [bbox[2], bbox[3]],
      [bbox[0], bbox[3]],
      [bbox[0], bbox[1]],
    ];
    this.refreshMapOverlays();
  }

  setPolygon(ring: Array<[number, number]>): void {
    this.customPolygon = ring;
    if (ring.length > 0) {
      let w = Infinity;
      let s = Infinity;
      let e = -Infinity;
      let n = -Infinity;
      for (const [lon, lat] of ring) {
        if (lon < w) w = lon;
        if (lon > e) e = lon;
        if (lat < s) s = lat;
        if (lat > n) n = lat;
      }
      this.activeBbox = [w, s, e, n];
    }
    this.refreshMapOverlays();
  }

  setOnPolygonChange(cb: (vertices: Array<[number, number]>, opts?: { pushHistory?: boolean }) => void): void {
    this.onPolygonChangeCb = cb;
  }

  wasRecentlyDraggingMarker(): boolean {
    return Date.now() - this.lastMarkerDragEndMs < 280;
  }

  createStarterBoxForView(): Array<[number, number]> {
    let w: number;
    let s: number;
    let e: number;
    let n: number;
    if (this.map) {
      const b = this.map.getBounds();
      const lonSpan = b.getEast() - b.getWest();
      const latSpan = b.getNorth() - b.getSouth();
      const cLon = (b.getEast() + b.getWest()) / 2;
      // Offset center slightly upward so the box clears the bottom tuner bar nicely
      const cLat = (b.getNorth() + b.getSouth()) / 2 + latSpan * 0.08;
      w = cLon - lonSpan * 0.28;
      e = cLon + lonSpan * 0.28;
      s = cLat - latSpan * 0.17;
      n = cLat + latSpan * 0.17;
    } else {
      [w, s, e, n] = this.activeBbox;
    }
    const box: Array<[number, number]> = [
      [w, n],
      [e, n],
      [e, s],
      [w, s],
    ];
    this.setDraftPolygonVertices(box);
    return box;
  }

  insertPolygonVertexAt(edgeIndex: number, coord: [number, number]): Array<[number, number]> {
    const insertIdx = Math.max(0, Math.min(this.draftPolygonVertices.length, edgeIndex + 1));
    this.draftPolygonVertices.splice(insertIdx, 0, [coord[0], coord[1]]);
    this.setDraftPolygonVertices(this.draftPolygonVertices);
    return this.draftPolygonVertices.map(([lo, la]) => [lo, la]);
  }

  removePolygonVertexAt(index: number): Array<[number, number]> | null {
    if (this.draftPolygonVertices.length <= 3) return null;
    if (index < 0 || index >= this.draftPolygonVertices.length) return null;
    this.draftPolygonVertices.splice(index, 1);
    this.setDraftPolygonVertices(this.draftPolygonVertices);
    return this.draftPolygonVertices.map(([lo, la]) => [lo, la]);
  }

  setOnBullseyeDrag(cb: (lon: number, lat: number) => void): void {
    this.onBullseyeDragCb = cb;
  }

  setDraftPolygonVertices(vertices: Array<[number, number]>): void {
    this.draftPolygonVertices = vertices.map(([lon, lat]) => [lon, lat]);
    this.updateActiveBboxFromDraft();
    this.syncPolygonCornerMarkers();
    this.refreshMapOverlays();
  }

  clearPolygon(): void {
    this.customPolygon = undefined;
    this.draftPolygonVertices = [];
    this.syncPolygonCornerMarkers();
    if (!this.map) return;
    const aoiSrc = this.map.getSource('picker-aoi') as maplibregl.GeoJSONSource | undefined;
    aoiSrc?.setData({ type: 'FeatureCollection', features: [] });
    const draftSrc = this.map.getSource('picker-draft-line') as maplibregl.GeoJSONSource | undefined;
    draftSrc?.setData({ type: 'FeatureCollection', features: [] });
  }

  getBbox(): [number, number, number, number] {
    return this.activeBbox;
  }

  getPaceBbox(): [number, number, number, number] | null {
    const primary = this.bullseyePins[0];
    if (!primary) return null;
    const enabled = this.paceRings.filter((r) => r.enabled);
    if (enabled.length === 0) return null;
    const outerMi = Math.max(...enabled.map((r) => r.radiusMi));
    return computeGeodesicCircleBbox(primary.lon, primary.lat, outerMi);
  }

  getPolygonBbox(): [number, number, number, number] | null {
    if (this.draftPolygonVertices.length < 3) return null;
    let w = Infinity;
    let s = Infinity;
    let e = -Infinity;
    let n = -Infinity;
    for (const [lon, lat] of this.draftPolygonVertices) {
      if (lon < w) w = lon;
      if (lon > e) e = lon;
      if (lat < s) s = lat;
      if (lat > n) n = lat;
    }
    return [w, s, e, n];
  }

  getCombinedBbox(): [number, number, number, number] {
    const paceBbox = this.getPaceBbox();
    const polyBbox = this.getPolygonBbox();
    if (paceBbox && polyBbox) {
      return [
        Math.min(paceBbox[0], polyBbox[0]),
        Math.min(paceBbox[1], polyBbox[1]),
        Math.max(paceBbox[2], polyBbox[2]),
        Math.max(paceBbox[3], polyBbox[3]),
      ];
    }
    return polyBbox ?? paceBbox ?? this.activeBbox;
  }

  getPolygon(): Array<[number, number]> | undefined {
    return this.customPolygon;
  }

  flyToGazetteerEntry(entry: GazetteerEntry): void {
    this.setBbox(entry.bbox);
    if (this.map) {
      this.map.fitBounds(
        [
          [entry.bbox[0], entry.bbox[1]],
          [entry.bbox[2], entry.bbox[3]],
        ],
        { padding: 24, duration: 400 },
      );
    }
  }

  // PACE Bullseye Ring Picker (Interactive + Draggable + Resizable)
  getPaceRings(): PaceRingConfig[] {
    return this.paceRings.map((r) => ({ ...r }));
  }

  setPaceRing(id: PaceRingId, patch: { enabled?: boolean; radiusMi?: number }): void {
    const ring = this.paceRings.find((r) => r.id === id);
    if (!ring) return;
    if (typeof patch.enabled === 'boolean') ring.enabled = patch.enabled;
    if (typeof patch.radiusMi === 'number' && Number.isFinite(patch.radiusMi)) {
      ring.radiusMi = Math.max(0.5, Math.min(250, patch.radiusMi));
    }
    this.syncActiveBboxFromPace();
    this.refreshMapOverlays();
  }

  applyPacePreset(preset: PacePresetId): void {
    if (preset === 'trail') {
      this.paceRings = [
        { id: 'P', name: 'Primary', radiusMi: 1, enabled: true, color: '#22c55e', minZoom: 15, maxZoom: 16 },
        { id: 'A', name: 'Alternate', radiusMi: 3, enabled: true, color: '#38bdf8', minZoom: 14, maxZoom: 15 },
        { id: 'C', name: 'Contingency', radiusMi: 10, enabled: true, color: '#f59e0b', minZoom: 12, maxZoom: 13 },
        { id: 'E', name: 'Emergency', radiusMi: 25, enabled: false, color: '#ef4444', minZoom: 8, maxZoom: 11 },
      ];
    } else if (preset === 'overland') {
      this.paceRings = [
        { id: 'P', name: 'Primary', radiusMi: 5, enabled: true, color: '#22c55e', minZoom: 14, maxZoom: 15 },
        { id: 'A', name: 'Alternate', radiusMi: 25, enabled: true, color: '#38bdf8', minZoom: 12, maxZoom: 13 },
        { id: 'C', name: 'Contingency', radiusMi: 50, enabled: true, color: '#f59e0b', minZoom: 10, maxZoom: 12 },
        { id: 'E', name: 'Emergency', radiusMi: 150, enabled: true, color: '#ef4444', minZoom: 7, maxZoom: 10 },
      ];
    } else {
      this.paceRings = createDefaultPaceRings();
    }
    const cRing = this.paceRings.find((r) => r.id === 'C');
    if (cRing && this.paceLidarScope === 'wide_25mi') {
      cRing.maxZoom = 15;
    }
    this.applyPaceMarineUhdBoost();
    this.syncActiveBboxFromPace();
    this.refreshMapOverlays();
    this.fitToBullseye();
  }

  scalePaceRings(outerRadiusMi: number): void {
    const clamped = Math.max(2, Math.min(200, Math.round(outerRadiusMi)));
    const enabled = this.paceRings.filter((r) => r.enabled);
    if (enabled.length === 0) return;
    const currentMax = Math.max(...enabled.map((r) => r.radiusMi), 1);
    const ratio = clamped / currentMax;
    for (const r of this.paceRings) {
      if (r.id === 'P') r.radiusMi = Math.max(0.5, Number((r.radiusMi * ratio).toFixed(1)));
      else r.radiusMi = Math.max(1, Math.round(r.radiusMi * ratio));
    }
    // Enforce clean outer value on the outermost enabled ring
    const sortedEnabled = [...this.paceRings.filter((r) => r.enabled)].sort((a, b) => a.radiusMi - b.radiusMi);
    if (sortedEnabled.length > 0) {
      sortedEnabled[sortedEnabled.length - 1].radiusMi = clamped;
    }
    this.syncActiveBboxFromPace();
    this.refreshMapOverlays();
  }

  private syncActiveBboxFromPace(): void {
    const primary = this.bullseyePins[0];
    if (!primary) return;
    const enabled = this.paceRings.filter((r) => r.enabled);
    if (enabled.length === 0) return;
    const outerMi = Math.max(...enabled.map((r) => r.radiusMi));
    this.activeBbox = computeGeodesicCircleBbox(primary.lon, primary.lat, outerMi);
  }

  setBullseyePin(pin: BullseyePinSpec): void {
    const filtered = this.bullseyePins.filter((p) => p.role !== pin.role);
    filtered.push(pin);
    this.bullseyePins = filtered.slice(0, 4);
    this.syncActiveBboxFromPace();
    this.refreshMapOverlays();
  }

  moveBullseyePin(lon: number, lat: number): void {
    if (this.bullseyePins.length === 0) {
      this.setBullseyePin({ role: 'primary', name: 'PACE Center', lon, lat });
      return;
    }
    this.bullseyePins[0] = { ...this.bullseyePins[0], lon, lat };
    this.syncActiveBboxFromPace();
    this.refreshMapOverlays();
  }

  fitToBullseye(): void {
    if (!this.map || this.bullseyePins.length === 0) return;
    const enabled = this.paceRings.filter((r) => r.enabled);
    if (enabled.length === 0) return;
    const outerMi = Math.max(...enabled.map((r) => r.radiusMi));
    const bbox = computeGeodesicCircleBbox(this.bullseyePins[0].lon, this.bullseyePins[0].lat, outerMi);
    this.map.fitBounds(
      [
        [bbox[0], bbox[1]],
        [bbox[2], bbox[3]],
      ],
      {
        padding: { top: 96, right: 64, bottom: 265, left: 32 },
        duration: 450,
      },
    );
  }

  clearBullseyePins(): void {
    this.bullseyePins = [];
    this.refreshMapOverlays();
  }

  getBullseyeLocations(): BullseyeLocationInput[] {
    const enabled = this.paceRings.filter((r) => r.enabled);
    const activeRings = enabled.length > 0 ? enabled : this.paceRings;
    return this.bullseyePins.map((pin) => ({
      name: pin.name,
      role: pin.role,
      lon: pin.lon,
      lat: pin.lat,
      rings: activeRings.map((r) => ({
        radius_mi: r.radiusMi,
        min_zoom: r.minZoom,
        max_zoom: r.maxZoom,
        layers: this.getSelectedLayers(),
      })),
    }));
  }

  setCotMarkers(items: CotMarkerItem[]): void {
    for (const m of this.cotLabelMarkers) m.remove();
    this.cotLabelMarkers = [];
    if (!this.map) return;
    for (const item of items) {
      const el = document.createElement('button');
      el.type = 'button';
      el.className = 'cot-pin-marker';
      el.style.setProperty('--pin-color', item.color || '#38bdf8');
      const dot = document.createElement('span');
      dot.className = 'cot-pin-dot';
      const txt = document.createElement('span');
      txt.textContent = item.callsign;
      el.appendChild(dot);
      el.appendChild(txt);
      const marker = new maplibregl.Marker({ element: el, anchor: 'center' })
        .setLngLat([item.lon, item.lat])
        .setPopup(
          new maplibregl.Popup({ offset: 14, closeButton: true }).setHTML(
            `<strong>${item.callsign.replace(/[<>&]/g, '')}</strong><br>` +
              `<span style="color:${item.color}">${item.role.replace(/[<>&]/g, '')}</span>` +
              `${item.transport ? `<br><small>${item.transport.replace(/[<>&]/g, '')}</small>` : ''}` +
              `${item.remarks ? `<br><small>${item.remarks.replace(/[<>&]/g, '')}</small>` : ''}`,
          ),
        )
        .addTo(this.map);
      el.style.display = this.layerVis.cot ? '' : 'none';
      this.cotLabelMarkers.push(marker);
    }
    if (this.bullseyePins.length > 0) {
      this.syncPaceRimLabelsOnly();
    }
  }

  setSelfBeaconMarker(pos: { lon: number; lat: number; callsign: string } | null): void {
    if (!pos || !this.map) {
      this.selfBeaconMarker?.remove();
      this.selfBeaconMarker = null;
      return;
    }
    if (!this.selfBeaconMarker) {
      const el = document.createElement('div');
      el.className = 'self-beacon-marker';
      const dot = document.createElement('span');
      dot.className = 'self-beacon-dot';
      const label = document.createElement('span');
      label.className = 'self-beacon-label';
      label.textContent = pos.callsign;
      el.appendChild(dot);
      el.appendChild(label);
      this.selfBeaconMarker = new maplibregl.Marker({ element: el, anchor: 'center' })
        .setLngLat([pos.lon, pos.lat])
        .addTo(this.map);
    } else {
      const label = this.selfBeaconMarker.getElement().querySelector('.self-beacon-label');
      if (label) label.textContent = pos.callsign;
      this.selfBeaconMarker.setLngLat([pos.lon, pos.lat]);
    }
  }

  setUserGpsMarker(pos: { lon: number; lat: number; accuracyM?: number } | null): void {
    if (!pos || !this.map) {
      this.userGpsMarker?.remove();
      this.userGpsMarker = null;
      return;
    }
    if (!this.userGpsMarker) {
      const el = document.createElement('div');
      el.className = 'user-gps-marker';
      el.setAttribute('aria-label', 'My GPS location');
      const halo = document.createElement('span');
      halo.className = 'user-gps-halo';
      const dot = document.createElement('span');
      dot.className = 'user-gps-dot';
      el.appendChild(halo);
      el.appendChild(dot);
      this.userGpsMarker = new maplibregl.Marker({ element: el, anchor: 'center' })
        .setLngLat([pos.lon, pos.lat])
        .addTo(this.map);
    } else {
      this.userGpsMarker.setLngLat([pos.lon, pos.lat]);
    }
  }

  private syncPaceMarkers(): void {
    for (const m of this.paceLabelMarkers) m.remove();
    this.paceLabelMarkers = [];
    const primary = this.bullseyePins[0];
    if (!primary || !this.map) {
      this.paceCenterMarker?.remove();
      this.paceCenterMarker = null;
      return;
    }

    if (!this.paceCenterMarker) {
      const el = document.createElement('div');
      el.className = 'pace-center-handle';
      el.title = 'Drag to move PACE center';
      el.setAttribute('aria-label', 'Drag to move PACE center');
      el.innerHTML = '<span class="pace-center-ring"></span><span class="pace-center-core"></span>';
      const marker = new maplibregl.Marker({ element: el, draggable: true, anchor: 'center' })
        .setLngLat([primary.lon, primary.lat])
        .addTo(this.map);
      marker.on('drag', () => {
        const ll = marker.getLngLat();
        this.bullseyePins[0] = { ...this.bullseyePins[0], lon: ll.lng, lat: ll.lat };
        this.syncActiveBboxFromPace();
        this.updateBullseyeSourcesOnly();
        this.syncPaceRimLabelsOnly();
        this.onBullseyeDragCb?.(ll.lng, ll.lat);
      });
      marker.on('dragend', () => {
        const ll = marker.getLngLat();
        this.bullseyePins[0] = { ...this.bullseyePins[0], lon: ll.lng, lat: ll.lat };
        this.syncActiveBboxFromPace();
        this.onBullseyeDragCb?.(ll.lng, ll.lat);
      });
      this.paceCenterMarker = marker;
    } else {
      this.paceCenterMarker.setLngLat([primary.lon, primary.lat]);
    }
    this.paceCenterMarker.getElement().style.display = this.layerVis.aoi ? '' : 'none';

    this.syncPaceRimLabelsOnly();
  }

  private syncPaceRimLabelsOnly(): void {
    for (const m of this.paceLabelMarkers) m.remove();
    this.paceLabelMarkers = [];
    const primary = this.bullseyePins[0];
    if (!primary || !this.map) return;

    const sorted = [...this.paceRings.filter((r) => r.enabled)].sort((a, b) => a.radiusMi - b.radiusMi);
    const angleById: Record<PaceRingId, number> = {
      P: (135 * Math.PI) / 180,
      A: (90 * Math.PI) / 180,
      C: (315 * Math.PI) / 180,
      E: 0,
    };
    const centerPx = this.map.project([primary.lon, primary.lat]);
    const cosLat = Math.max(0.1, Math.cos((primary.lat * Math.PI) / 180));

    const isPitched3d = this.terrain3dEnabled && this.map.getPitch() > 25;
    for (let i = 0; i < sorted.length; i++) {
      const ring = sorted[i];
      const ang = angleById[ring.id];
      const dLat = (ring.radiusMi / 69.047) * Math.cos(ang);
      const dLon = (ring.radiusMi / (69.047 * cosLat)) * Math.sin(ang);
      const targetLat = primary.lat + dLat;
      const targetLon = primary.lon + dLon;
      if (Math.abs(targetLat) > 84) continue;

      const rimPx = this.map.project([targetLon, targetLat]);
      const pxDist = Math.hypot(rimPx.x - centerPx.x, rimPx.y - centerPx.y);
      // Hide tiny inner badges when zoomed out, pitched in 3D, or crowded by CoT callsign pills
      const isOuter = i === sorted.length - 1;
      if (!isOuter && (pxDist < 40 || isPitched3d || (this.cotLabelMarkers.length > 0 && pxDist < 120))) continue;

      const el = document.createElement('div');
      el.className = 'pace-ring-badge';
      el.style.borderColor = ring.color;
      el.style.color = '#ffffff';
      el.style.background = 'rgba(11, 16, 14, 0.9)';
      el.textContent = `${ring.id} · ${ring.radiusMi} mi`;
      const m = new maplibregl.Marker({ element: el, anchor: 'center' })
        .setLngLat([targetLon, targetLat])
        .addTo(this.map);
      el.style.display = this.layerVis.aoi ? '' : 'none';
      this.paceLabelMarkers.push(m);
    }
  }

  private updateActiveBboxFromDraft(): void {
    if (this.draftPolygonVertices.length >= 3) {
      this.customPolygon = [...this.draftPolygonVertices, this.draftPolygonVertices[0]];
      let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
      for (const [lon, lat] of this.customPolygon) {
        if (lon < w) w = lon;
        if (lon > e) e = lon;
        if (lat < s) s = lat;
        if (lat > n) n = lat;
      }
      this.activeBbox = [w, s, e, n];
    } else {
      this.customPolygon = undefined;
    }
  }

  private clearMidpointMarkers(): void {
    for (const m of this.polygonMidpointMarkers) m.remove();
    this.polygonMidpointMarkers = [];
  }

  private syncPolygonMidpointMarkers(): void {
    this.clearMidpointMarkers();
    if (!this.map || this.draftPolygonVertices.length < 3) return;
    const count = this.draftPolygonVertices.length;
    for (let edgeIdx = 0; edgeIdx < count; edgeIdx++) {
      const a = this.draftPolygonVertices[edgeIdx];
      const b = this.draftPolygonVertices[(edgeIdx + 1) % count];
      const mid: [number, number] = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];

      const hit = document.createElement('div');
      hit.className = 'poly-mid-hit';
      hit.title = 'Tap or drag + to add a corner on this edge';
      const dot = document.createElement('span');
      dot.className = 'poly-mid-handle';
      dot.textContent = '+';
      hit.appendChild(dot);

      hit.addEventListener('pointerdown', (ev) => ev.stopPropagation());
      let insertedIdx: number | null = null;

      const midMarker = new maplibregl.Marker({ element: hit, draggable: true, anchor: 'center' })
        .setLngLat(mid)
        .addTo(this.map);

      midMarker.on('dragstart', () => {
        const ll = midMarker.getLngLat();
        insertedIdx = edgeIdx + 1;
        this.draftPolygonVertices.splice(insertedIdx, 0, [ll.lng, ll.lat]);
        dot.classList.add('dragging');
        dot.textContent = String(insertedIdx + 1);
      });

      midMarker.on('drag', () => {
        if (insertedIdx === null) return;
        const ll = midMarker.getLngLat();
        this.draftPolygonVertices[insertedIdx] = [ll.lng, ll.lat];
        this.updateActiveBboxFromDraft();
        this.updatePolygonSourcesOnly();
        this.onPolygonChangeCb?.(this.draftPolygonVertices.map(([lo, la]) => [lo, la]), { pushHistory: false });
      });

      midMarker.on('dragend', () => {
        this.lastMarkerDragEndMs = Date.now();
        if (insertedIdx !== null) {
          const ll = midMarker.getLngLat();
          this.draftPolygonVertices[insertedIdx] = [ll.lng, ll.lat];
          this.updateActiveBboxFromDraft();
          this.updatePolygonSourcesOnly();
          const snapshot: Array<[number, number]> = this.draftPolygonVertices.map(([lo, la]) => [lo, la]);
          this.syncPolygonCornerMarkers();
          this.onPolygonChangeCb?.(snapshot, { pushHistory: true });
        }
      });

      hit.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (insertedIdx !== null || this.wasRecentlyDraggingMarker()) return;
        this.lastMarkerDragEndMs = Date.now();
        const updated = this.insertPolygonVertexAt(edgeIdx, mid);
        this.onPolygonChangeCb?.(updated, { pushHistory: true });
      });

      hit.style.display = this.layerVis.aoi ? '' : 'none';
      this.polygonMidpointMarkers.push(midMarker);
    }
  }

  private syncPolygonCornerMarkers(): void {
    for (const m of this.polygonCornerMarkers) m.remove();
    this.polygonCornerMarkers = [];
    this.clearMidpointMarkers();
    if (!this.map) return;

    this.draftPolygonVertices.forEach((coord, idx) => {
      const hit = document.createElement('div');
      hit.className = 'poly-handle-hit';
      hit.title = this.draftPolygonVertices.length > 3
        ? `Corner ${idx + 1} — drag to move, tap to delete`
        : `Corner ${idx + 1} — drag to move`;
      const el = document.createElement('span');
      el.className = 'poly-corner-handle';
      el.textContent = String(idx + 1);
      hit.appendChild(el);

      hit.addEventListener('pointerdown', (ev) => ev.stopPropagation());
      let dragMoved = false;

      const marker = new maplibregl.Marker({ element: hit, draggable: true, anchor: 'center' })
        .setLngLat(coord)
        .addTo(this.map!);

      marker.on('dragstart', () => {
        dragMoved = false;
      });

      marker.on('drag', () => {
        dragMoved = true;
        const ll = marker.getLngLat();
        this.draftPolygonVertices[idx] = [ll.lng, ll.lat];
        this.updateActiveBboxFromDraft();
        this.updatePolygonSourcesOnly();
        this.onPolygonChangeCb?.(this.draftPolygonVertices.map(([lo, la]) => [lo, la]), { pushHistory: false });
      });

      marker.on('dragend', () => {
        this.lastMarkerDragEndMs = Date.now();
        if (dragMoved) {
          this.syncPolygonMidpointMarkers();
          this.onPolygonChangeCb?.(this.draftPolygonVertices.map(([lo, la]) => [lo, la]), { pushHistory: true });
        }
      });

      hit.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (dragMoved || this.wasRecentlyDraggingMarker()) return;
        this.lastMarkerDragEndMs = Date.now();
        const updated = this.removePolygonVertexAt(idx);
        if (updated) {
          this.onPolygonChangeCb?.(updated, { pushHistory: true });
        }
      });

      hit.style.display = this.layerVis.aoi ? '' : 'none';
      this.polygonCornerMarkers.push(marker);
    });

    this.syncPolygonMidpointMarkers();
  }

  // Multi-ZIM Layer Picker
  toggleLayer(kind: ArchiveProjectKind, enabled: boolean): void {
    if (enabled) this.selectedLayers.add(kind);
    else this.selectedLayers.delete(kind);
  }

  getSelectedLayers(): ArchiveProjectKind[] {
    return Array.from(this.selectedLayers);
  }

  setBundleViewer(enabled: boolean): void {
    this.bundleViewer = enabled;
  }

  getBundleViewer(): boolean {
    return this.bundleViewer;
  }

  private ensureGeoJsonOverlayLayers(): void {
    if (!this.map) return;
    const ensureSrc = (id: string) => {
      if (!this.map!.getSource(id)) {
        this.map!.addSource(id, {
          type: 'geojson',
          data: { type: 'FeatureCollection', features: [] },
        });
      }
    };
    ensureSrc('picker-aoi');
    ensureSrc('picker-draft-line');
    ensureSrc('picker-bullseye-fill');
    ensureSrc('picker-bullseye');
    ensureSrc('companion-kml');
    ensureSrc('companion-cot');
    ensureSrc('companion-footprints');
    ensureSrc('companion-trails');
    ensureSrc('nosignal-marine-uhd-coverage');
    ensureSrc('nosignal-terrain-uhd-coverage');

    if (!this.map.getLayer('nosignal-marine-uhd-coverage')) {
      this.map.addLayer({
        id: 'nosignal-marine-uhd-coverage',
        type: 'line',
        source: 'nosignal-marine-uhd-coverage',
        minzoom: 9,
        paint: {
          'line-color': '#22d3ee',
          'line-width': 1.6,
          'line-dasharray': [3, 2],
          'line-opacity': ['interpolate', ['linear'], ['zoom'], 9, 0.0, 10, 0.72, 14.2, 0.65, 15.2, 0.0],
        },
      });
    }

    if (!this.map.getLayer('nosignal-terrain-uhd-coverage')) {
      this.map.addLayer({
        id: 'nosignal-terrain-uhd-coverage',
        type: 'line',
        source: 'nosignal-terrain-uhd-coverage',
        minzoom: 8,
        paint: {
          'line-color': '#34d399',
          'line-width': 1.6,
          'line-dasharray': [3, 2],
          'line-opacity': ['interpolate', ['linear'], ['zoom'], 8, 0.0, 9.5, 0.72, 14.2, 0.65, 15.5, 0.0],
        },
      });
    }

    if (!this.map.getLayer('companion-trails-casing')) {
      this.map.addLayer({
        id: 'companion-trails-casing',
        type: 'line',
        source: 'companion-trails',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': 'rgba(11, 16, 14, 0.85)', 'line-width': 3.6 },
      });
    }
    if (!this.map.getLayer('companion-trails-line')) {
      this.map.addLayer({
        id: 'companion-trails-line',
        type: 'line',
        source: 'companion-trails',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': [
            'match',
            ['coalesce', ['get', 'highway'], ['get', 'kind'], 'path'],
            ['motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential', 'service', 'road'],
            '#e2e8f0',
            '#f97316',
          ],
          'line-width': [
            'match',
            ['coalesce', ['get', 'highway'], ['get', 'kind'], 'path'],
            ['motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential', 'service', 'road'],
            1.8,
            2.2,
          ],
          'line-dasharray': [2.8, 1.6],
        },
      });
    }
    if (!this.map.getLayer('companion-trails-label')) {
      this.map.addLayer({
        id: 'companion-trails-label',
        type: 'symbol',
        source: 'companion-trails',
        layout: {
          'symbol-placement': 'line',
          'text-field': ['coalesce', ['get', 'name'], ''],
          'text-size': 11,
          'text-max-angle': 45,
          'text-keep-upright': true,
        },
        paint: {
          'text-color': '#ffffff',
          'text-halo-color': 'rgba(11, 16, 14, 0.92)',
          'text-halo-width': 1.5,
        },
      });
    }

    if (!this.map.getLayer('companion-footprints-fill')) {
      this.map.addLayer({
        id: 'companion-footprints-fill',
        type: 'fill',
        source: 'companion-footprints',
        paint: { 'fill-color': '#38c985', 'fill-opacity': 0.06 },
      });
    }
    if (!this.map.getLayer('companion-footprints-line')) {
      this.map.addLayer({
        id: 'companion-footprints-line',
        type: 'line',
        source: 'companion-footprints',
        paint: { 'line-color': '#38c985', 'line-width': 1.6, 'line-dasharray': [2, 2] },
      });
    }

    if (!this.map.getLayer('picker-bullseye-fill')) {
      this.map.addLayer({
        id: 'picker-bullseye-fill',
        type: 'fill',
        source: 'picker-bullseye-fill',
        paint: {
          'fill-color': ['coalesce', ['get', 'color'], '#38bdf8'],
          'fill-opacity': ['coalesce', ['get', 'fillOpacity'], 0.09],
        },
      });
    }
    if (!this.map.getLayer('picker-bullseye-rings')) {
      this.map.addLayer({
        id: 'picker-bullseye-rings',
        type: 'line',
        source: 'picker-bullseye',
        paint: {
          'line-color': ['coalesce', ['get', 'color'], '#38bdf8'],
          'line-width': 2.2,
          'line-dasharray': [3, 1.5],
        },
      });
    }
    if (!this.map.getLayer('picker-aoi-fill')) {
      this.map.addLayer({ id: 'picker-aoi-fill', type: 'fill', source: 'picker-aoi', paint: { 'fill-color': '#f2b234', 'fill-opacity': 0.2 } });
    }
    if (!this.map.getLayer('picker-aoi-line')) {
      this.map.addLayer({ id: 'picker-aoi-line', type: 'line', source: 'picker-aoi', paint: { 'line-color': '#f2b234', 'line-width': 2.4 } });
    }
    if (!this.map.getLayer('picker-draft-line')) {
      this.map.addLayer({
        id: 'picker-draft-line',
        type: 'line',
        source: 'picker-draft-line',
        paint: { 'line-color': '#f2b234', 'line-width': 2.4, 'line-dasharray': [2, 1.5] },
      });
    }
    if (!this.map.getLayer('companion-kml-polygons')) {
      this.map.addLayer({ id: 'companion-kml-polygons', type: 'fill', source: 'companion-kml', filter: ['==', ['geometry-type'], 'Polygon'], paint: { 'fill-color': '#2fd180', 'fill-opacity': 0.28 } });
    }
    if (!this.map.getLayer('companion-kml-lines')) {
      this.map.addLayer({ id: 'companion-kml-lines', type: 'line', source: 'companion-kml', filter: ['in', ['geometry-type'], ['literal', ['LineString', 'Polygon']]], paint: { 'line-color': '#38bdf8', 'line-width': 2.2 } });
    }
    if (!this.map.getLayer('companion-kml-points')) {
      this.map.addLayer({ id: 'companion-kml-points', type: 'circle', source: 'companion-kml', filter: ['==', ['geometry-type'], 'Point'], paint: { 'circle-radius': 5, 'circle-color': '#f2b234', 'circle-stroke-color': '#0b1015', 'circle-stroke-width': 1.5 } });
    }
    if (!this.map.getLayer('companion-cot-points')) {
      this.map.addLayer({
        id: 'companion-cot-points',
        type: 'circle',
        source: 'companion-cot',
        paint: {
          'circle-radius': 6.5,
          'circle-color': ['coalesce', ['get', 'color'], '#38bdf8'],
          'circle-stroke-color': '#0b1015',
          'circle-stroke-width': 2,
        },
      });
    }
    this.applyLayerVisibility();
  }

  private updateFootprintsSourceOnly(): void {
    if (!this.map) return;
    const src = this.map.getSource('companion-footprints') as maplibregl.GeoJSONSource | undefined;
    if (!src) return;
    const features: GeoJSON.Feature[] = [];
    for (const arch of this.mountedArchives.values()) {
      if (isWorldBasemapArchive(arch)) continue;
      if (arch.sizeBytes <= 0 || (typeof arch.tileCount === 'number' && arch.tileCount <= 0)) continue;
      const b = arch.bounds;
      if (!b || b.length !== 4) continue;
      const [w, s, e, n] = b;
      // Skip legacy global bounds so slices with z0-z7 overviews don't box the entire world
      if (e - w >= 180) continue;
      features.push({
        type: 'Feature',
        properties: { archiveId: arch.archiveId, title: arch.title },
        geometry: {
          type: 'Polygon',
          coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
        },
      });
    }
    src.setData({ type: 'FeatureCollection', features });
  }

  private updateMarineUhdCoverageSourceOnly(): void {
    if (!this.map) return;
    const src = this.map.getSource('nosignal-marine-uhd-coverage') as maplibregl.GeoJSONSource | undefined;
    if (!src) return;
    const features: GeoJSON.Feature[] = [];
    for (const arch of this.mountedArchives.values()) {
      if (!isMarineUhdOverlayArchive(arch)) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      const boxes =
        arch.uhdCoverageBoxes && arch.uhdCoverageBoxes.length > 0
          ? arch.uhdCoverageBoxes
          : arch.bounds && arch.bounds.length === 4 && (arch.bounds[2] - arch.bounds[0]) < 180
            ? [arch.bounds]
            : [];
      for (let i = 0; i < boxes.length; i++) {
        const [w, s, e, n] = boxes[i];
        features.push({
          type: 'Feature',
          properties: { archiveId: arch.archiveId, boxIndex: i },
          geometry: {
            type: 'Polygon',
            coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
          },
        });
      }
    }
    src.setData({ type: 'FeatureCollection', features });
  }

  private updateTerrainUhdCoverageSourceOnly(): void {
    if (!this.map) return;
    const src = this.map.getSource('nosignal-terrain-uhd-coverage') as maplibregl.GeoJSONSource | undefined;
    if (!src) return;
    const features: GeoJSON.Feature[] = [];
    for (const arch of this.mountedArchives.values()) {
      if (!isTerrainUhdOverlayArchive(arch)) continue;
      if (this.layerVis.hiddenArchives.includes(arch.archiveId)) continue;
      const boxes =
        arch.uhdCoverageBoxes && arch.uhdCoverageBoxes.length > 0
          ? arch.uhdCoverageBoxes
          : arch.bounds && arch.bounds.length === 4 && (arch.bounds[2] - arch.bounds[0]) < 180
            ? [arch.bounds]
            : [];
      for (let i = 0; i < boxes.length; i++) {
        const [w, s, e, n] = boxes[i];
        features.push({
          type: 'Feature',
          properties: { archiveId: arch.archiveId, boxIndex: i },
          geometry: {
            type: 'Polygon',
            coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
          },
        });
      }
    }
    src.setData({ type: 'FeatureCollection', features });
  }

  private ensureLoopbackZimLayers(): void {
    if (!this.map || !this.loopbackBaseUrl) return;
    const beforeId = this.map.getLayer('companion-footprints-fill')
      ? 'companion-footprints-fill'
      : this.map.getLayer('picker-aoi-fill')
        ? 'picker-aoi-fill'
        : undefined;

    const terrainOpts: TerrainProtocolOpts[] = [];
    const terrainSigParts: string[] = [];
    const marineBathys: MarineBathymetryOpts[] = [];
    const marineEncArchives: LoopbackArchiveSummary[] = [];

    for (const arch of this.mountedArchives.values()) {
      const encId = encodeURIComponent(arch.archiveId);
      const bounds = arch.bounds;

      if (isWorldBasemapArchive(arch)) {
        if (this.mode === 'offline' && !this.map.getLayer('loopback-world-basemap-layer')) {
          const srcId = `zim-${arch.archiveId}-basemap`;
          if (!this.map.getSource(srcId)) {
            this.map.addSource(srcId, {
              type: 'raster',
              tiles: [`${this.loopbackBaseUrl}/content/${encId}/tiles/basemap/{z}/{x}/{y}.webp`],
              tileSize: 256,
              minzoom: 0,
              maxzoom: 6,
            });
          }
          const layerId = `zim-${arch.archiveId}-basemap-layer`;
          if (!this.map.getLayer(layerId)) {
            const existingLayers = this.map.getStyle()?.layers ?? [];
            const firstDataLayer = existingLayers.find(
              (l) =>
                l.id === 'nosignal-relief-layer' ||
                /^zim-.*-imagery-layer$/.test(l.id) ||
                l.id === 'nosignal-analysis-layer' ||
                l.id === 'nosignal-marine-relief-layer' ||
                l.id === 'nosignal-dem-hillshade',
            )?.id;
            const bmBefore =
              firstDataLayer ??
              this.findFirstBasemapWaterLayerId() ??
              this.findFirstBasemapRoadOrLabelLayerId() ??
              beforeId;
            this.map.addLayer({ id: layerId, type: 'raster', source: srcId, paint: { 'raster-fade-duration': 120 } }, bmBefore);
          }
        }
        continue;
      }

      if (arch.isUiPack) {
        continue;
      }

      const archHidden = this.layerVis.hiddenArchives.includes(arch.archiveId);
      if (this.isMarineArchive(arch) && !archHidden) {
        const tz = arch.tierZooms ?? {};
        const isUhd = isMarineUhdOverlayArchive(arch);
        const hasBaseBathy = arch.tiers.includes('marine-bathy');
        const hasS102 = arch.tiers.includes('marine-s102') || arch.tiers.includes('marine-s102-uhd');
        const hasEnc = arch.tiers.includes('marine-enc');
        if (hasBaseBathy || hasS102 || !hasEnc) {
          const s102Min = tz['marine-s102-uhd']?.[0] ?? tz['marine-s102']?.[0] ?? (isUhd ? 16 : 14);
          const s102Max = tz['marine-s102-uhd']?.[1] ?? tz['marine-s102']?.[1] ?? (isUhd ? 17 : 15);
          const baseMin = tz['marine-bathy']?.[0] ?? (isUhd ? s102Min : 0);
          const baseMax = tz['marine-bathy']?.[1] ?? (isUhd ? s102Min : 13);
          const archCfg = this.archiveMapConfigs.get(arch.archiveId);
          const terrainEncoding = archCfg?.terrainEncoding ?? 'mapbox';
          marineBathys.push({
            baseUrl: `${this.loopbackBaseUrl}/content/${encId}/`,
            terrainUrl: hasBaseBathy || !isUhd ? 'terrain/{z}/{x}/{y}.webp' : '',
            terrainS102Url: 'terrain-s102/{z}/{x}/{y}.webp',
            s102MinZoom: s102Min,
            s102MaxZoom: s102Max,
            maxZoom: baseMax,
            minZoom: baseMin,
            bounds: bounds && bounds.length === 4 ? bounds : [-180, -85, 180, 85],
            uhdCoverageBoxes: arch.uhdCoverageBoxes,
            layerKind: arch.layerKind ?? (isUhd ? 'marine-s102-uhd' : undefined),
            terrainEncoding,
          });
          terrainSigParts.push(
            `marine:${arch.archiveId}:${isUhd ? 'uhd' : 'base'}:${terrainEncoding}:${baseMin}-${baseMax}/${s102Min}-${s102Max}`,
          );
        }
        // Collect ALL active ENC marine archives so regional US Gulf & FL Keys packs mount simultaneously above broad packs!
        if (hasEnc) {
          marineEncArchives.push(arch);
        }
      }
      const isTerrainUhd = isTerrainUhdOverlayArchive(arch);
      const hasTerrainTier =
        isTerrainUhd ||
        arch.tiers.includes('terrain-uhd') ||
        arch.tiers.includes('terrain-base') ||
        arch.tiers.includes('terrain-lidar') ||
        arch.tiers.includes('terrain-30m-compare');

      if (hasTerrainTier && !archHidden) {
        const tz = arch.tierZooms ?? {};
        const uhdZoom = tz['terrain-uhd'] ?? tz['terrain-lidar'];
        const lidarMinZ = (isTerrainUhd ? uhdZoom?.[0] : tz['terrain-lidar']?.[0]) ?? (isTerrainUhd ? 16 : 14);
        const lidarMaxZ = (isTerrainUhd ? uhdZoom?.[1] : tz['terrain-lidar']?.[1]) ?? (isTerrainUhd ? 17 : 15);
        const minZ = isTerrainUhd
          ? lidarMinZ
          : (tz['terrain-base']?.[0] ?? tz['terrain-lidar']?.[0] ?? 8);
        const baseMaxZ = isTerrainUhd
          ? -1
          : (tz['terrain-base']?.[1] ?? 13);
        const resolvedBoxes =
          arch.uhdCoverageBoxes && arch.uhdCoverageBoxes.length > 0
            ? arch.uhdCoverageBoxes
            : isTerrainUhd && bounds && bounds.length === 4
              ? [bounds]
              : undefined;
        terrainOpts.push({
          baseUrl: `${this.loopbackBaseUrl}/content/${encId}/`,
          bounds: bounds ?? [-180, -85, 180, 85],
          minZoom: minZ,
          baseMaxZoom: baseMaxZ,
          lidarMinZoom: lidarMinZ,
          lidarMaxZoom: lidarMaxZ,
          uhdLidarMaxZoom: lidarMaxZ,
          uhdBounds: resolvedBoxes && resolvedBoxes.length === 1 ? resolvedBoxes[0] : undefined,
          uhdCoverageBoxes: resolvedBoxes,
          layerKind: arch.layerKind ?? (isTerrainUhd ? 'terrain-uhd' : undefined),
        });
        terrainSigParts.push(
          `${arch.archiveId}:${isTerrainUhd ? 'uhd:' : ''}${minZ}-${baseMaxZ}/${lidarMinZ}-${lidarMaxZ}`,
        );
      }

      if (this.isTrailsArchive(arch) && !archHidden) {
        if (
          !this.trailsMvtMounts.has(arch.archiveId) &&
          !this.trailFeaturesByArchive.has(arch.archiveId) &&
          !this.trailFetchInflight.has(arch.archiveId)
        ) {
          this.trailFetchInflight.add(arch.archiveId);
          void this.loadTrailsArchiveSafe(arch)
            .catch(() => { /* optional trails archive */ })
            .finally(() => {
              this.trailFetchInflight.delete(arch.archiveId);
            });
        }
      }

      if (arch.tiers.includes('imagery')) {
        ensureImageryUpsampleProtocol();
        const srcId = `zim-${arch.archiveId}-imagery`;
        const layerId = `zim-${arch.archiveId}-imagery-layer`;
        const imgMinZ = arch.tierZooms?.['imagery']?.[0] ?? 0;
        const imgMaxZ = Math.max(arch.tierZooms?.['imagery']?.[1] ?? 13, 13);
        const nonGlobalBounds = bounds && bounds.length === 4 && (bounds[2] - bounds[0]) < 180 ? bounds : undefined;
        const imgCfg = this.archiveMapConfigs.get(arch.archiveId);
        activeImageryArchives.set(arch.archiveId, {
          baseUrl: `${this.loopbackBaseUrl}/content/${encId}/`,
          minZoom: imgMinZ,
          maxZoom: imgMaxZ,
          bounds: nonGlobalBounds,
          tileExt: imgCfg?.imageryTileExt,
        });
        if (!this.map.getSource(srcId)) {
          this.map.addSource(srcId, {
            type: 'raster',
            tiles: [`nosignal-imagery://${encId}/{z}/{x}/{y}?v=${this.reliefVersion}`],
            tileSize: 256,
            minzoom: imgMinZ,
            maxzoom: imgMaxZ,
            ...(nonGlobalBounds ? { bounds: nonGlobalBounds } : {}),
          });
        }
        if (!this.map.getLayer(layerId)) {
          const roadOrLabelBefore = this.findFirstBasemapRoadOrLabelLayerId();
          const hsBefore = this.map.getLayer('nosignal-dem-hillshade')
            ? 'nosignal-dem-hillshade'
            : (roadOrLabelBefore ?? beforeId);
          this.map.addLayer(
            { id: layerId, type: 'raster', source: srcId, paint: { 'raster-opacity': this.layerVis.imageryOpacity } },
            hsBefore,
          );
        }
      }

      if (this.isRfClutterArchive(arch) && !archHidden) {
        const srcId = `zim-${arch.archiveId}-rf-clutter`;
        const layerId = `zim-${arch.archiveId}-rf-clutter-layer`;
        const rfMinZ = arch.tierZooms?.['rf-clutter']?.[0] ?? arch.tierZooms?.['rf_clutter']?.[0] ?? 0;
        const rfMaxZ = arch.tierZooms?.['rf-clutter']?.[1] ?? arch.tierZooms?.['rf_clutter']?.[1] ?? 14;
        const nonGlobalBounds = bounds && bounds.length === 4 && (bounds[2] - bounds[0]) < 180 ? bounds : undefined;
        if (!this.map.getSource(srcId)) {
          this.map.addSource(srcId, {
            type: 'raster',
            tiles: [`${this.loopbackBaseUrl}/content/${encId}/tiles/rf_clutter/{z}/{x}/{y}.png`],
            tileSize: 256,
            minzoom: rfMinZ,
            maxzoom: rfMaxZ,
            ...(nonGlobalBounds ? { bounds: nonGlobalBounds } : {}),
          });
        }
        if (!this.map.getLayer(layerId)) {
          const roadOrLabelBefore = this.findFirstBasemapRoadOrLabelLayerId();
          this.map.addLayer(
            {
              id: layerId,
              type: 'raster',
              source: srcId,
              layout: { visibility: this.layerVis.rfClutter ? 'visible' : 'none' },
              paint: { 'raster-opacity': 0.48 },
            },
            roadOrLabelBefore ?? beforeId,
          );
        }
      }

      if (this.isStreetsArchive(arch) && !archHidden) {
        const srcId = `zim-${arch.archiveId}-streets`;
        const stMinZ = arch.tierZooms?.['streets']?.[0] ?? arch.tierZooms?.['streetzim']?.[0] ?? 0;
        const stMaxZ = arch.tierZooms?.['streets']?.[1] ?? arch.tierZooms?.['streetzim']?.[1] ?? 14;
        const nonGlobalBounds = bounds && bounds.length === 4 && (bounds[2] - bounds[0]) < 180 ? bounds : undefined;
        if (!this.map.getSource(srcId)) {
          this.map.addSource(srcId, {
            type: 'vector',
            tiles: [`${this.loopbackBaseUrl}/content/${encId}/tiles/{z}/{x}/{y}.pbf`],
            minzoom: stMinZ,
            maxzoom: stMaxZ,
            ...(nonGlobalBounds ? { bounds: nonGlobalBounds } : {}),
          });
        }
        const streetVis: 'visible' | 'none' = this.layerVis.streets ? 'visible' : 'none';
        const addStreetLayer = (spec: maplibregl.LayerSpecification) => {
          if (!this.map?.getLayer(spec.id)) {
            this.map?.addLayer(spec, beforeId);
          }
        };
        addStreetLayer({
          id: `zim-${arch.archiveId}-streets-water`,
          type: 'fill',
          source: srcId,
          'source-layer': 'water',
          layout: { visibility: streetVis },
          paint: { 'fill-color': '#1b4d5c', 'fill-opacity': 0.56 },
        });
        addStreetLayer({
          id: `zim-${arch.archiveId}-streets-waterway-casing`,
          type: 'line',
          source: srcId,
          'source-layer': 'waterway',
          layout: { visibility: streetVis, 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#0b1015',
            'line-width': ['interpolate', ['linear'], ['zoom'], 8, 2.0, 13, 3.8, 16, 5.4],
            'line-opacity': 0.78,
          },
        });
        addStreetLayer({
          id: `zim-${arch.archiveId}-streets-waterway`,
          type: 'line',
          source: srcId,
          'source-layer': 'waterway',
          layout: { visibility: streetVis, 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#38bdf8',
            'line-width': ['interpolate', ['linear'], ['zoom'], 8, 1.0, 13, 2.2, 16, 3.4],
            'line-opacity': 0.88,
          },
        });
        addStreetLayer({
          id: `zim-${arch.archiveId}-streets-roads-casing`,
          type: 'line',
          source: srcId,
          'source-layer': 'transportation',
          layout: { visibility: streetVis, 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#0b1015',
            'line-width': ['interpolate', ['linear'], ['zoom'], 8, 1.4, 13, 3.6, 16, 5.8],
            'line-opacity': 0.72,
          },
        });
        addStreetLayer({
          id: `zim-${arch.archiveId}-streets-roads`,
          type: 'line',
          source: srcId,
          'source-layer': 'transportation',
          layout: { visibility: streetVis, 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': [
              'match',
              ['get', 'class'],
              'motorway', '#fb923c',
              'trunk', '#fbbf24',
              'primary', '#fde68a',
              'path', '#f2a93b',
              'track', '#f2a93b',
              'footway', '#f2a93b',
              '#f5f0e6',
            ],
            'line-width': ['interpolate', ['linear'], ['zoom'], 8, 0.75, 13, 2.1, 16, 3.5],
            'line-opacity': 0.92,
          },
        });
        addStreetLayer({
          id: `zim-${arch.archiveId}-streets-road-labels`,
          type: 'symbol',
          source: srcId,
          'source-layer': 'transportation_name',
          minzoom: 12,
          layout: {
            visibility: streetVis,
            'symbol-placement': 'line',
            'text-field': ['coalesce', ['get', 'name:en'], ['get', 'name'], ''],
            'text-size': ['interpolate', ['linear'], ['zoom'], 12, 10, 14, 11.5, 16, 13],
            'text-max-angle': 40,
            'text-padding': 4,
          },
          paint: {
            'text-color': '#f8fafc',
            'text-halo-color': 'rgba(15, 23, 42, 0.92)',
            'text-halo-width': 1.4,
          },
        });
        addStreetLayer({
          id: `zim-${arch.archiveId}-streets-place-labels`,
          type: 'symbol',
          source: srcId,
          'source-layer': 'place',
          minzoom: 6,
          layout: {
            visibility: streetVis,
            'text-field': ['coalesce', ['get', 'name:en'], ['get', 'name'], ''],
            'text-size': ['interpolate', ['linear'], ['zoom'], 6, 10, 11, 12.5, 14, 14],
            'text-padding': 3,
          },
          paint: {
            'text-color': '#f8fafc',
            'text-halo-color': 'rgba(15, 23, 42, 0.92)',
            'text-halo-width': 1.5,
          },
        });
      }
    }

    const reliefTheme = this.effectiveReliefTheme();
    const ms = this.layerVis.marineShader;
    const hasMarine = marineBathys.length > 0;
    const hasDem = terrainOpts.length > 0 || hasMarine;
    // Intentionally omit landSurface, reliefMode, slopeOverlay, elevBandOverlay, and elevBandMinM/MaxM
    // so switching draped surfaces & analytical overlays uses fast setTiles() with ZERO 3D DEM teardown.
    const nextSig = terrainSigParts.sort().join('|');
    const needsRebuild =
      nextSig !== this.lastTerrainSignature ||
      (hasDem && (!this.map.getSource('nosignal-dem') || !this.map.getLayer('nosignal-color-relief-layer')));

    if (needsRebuild) {
      this.lastTerrainSignature = nextSig;
      this.reliefVersion += 1;
      getElevCache().clear();
      setReliefThemeMode(reliefTheme);
      registerTerrainArchives(terrainOpts, marineBathys);

      // Must clear terrain before removing its raster-dem source
      try { this.map.setTerrain(null); } catch { /* ignore */ }
      for (const lid of [
        'nosignal-contours-label',
        'nosignal-contours-index',
        'nosignal-contours-minor',
        'nosignal-dem-hillshade',
        'nosignal-analysis-layer',
        'nosignal-marine-hillshade-layer',
        'nosignal-marine-relief-layer',
        'nosignal-relief-layer',
        'nosignal-color-relief-layer',
      ]) {
        if (this.map.getLayer(lid)) {
          try { this.map.removeLayer(lid); } catch { /* ignore */ }
        }
      }
      for (const sid of [
        'nosignal-contours',
        'nosignal-dem',
        'nosignal-relief-dem',
        'nosignal-marine-dem',
        'nosignal-analysis',
        'nosignal-marine-relief',
        'nosignal-relief',
      ]) {
        if (this.map.getSource(sid)) {
          try { this.map.removeSource(sid); } catch { /* ignore */ }
        }
      }
    }

    if (hasDem && !this.map.getSource('nosignal-dem')) {
      const allBounds: Array<[number, number, number, number]> = terrainOpts.map((o) => o.bounds);
      for (const mb of marineBathys) allBounds.push(mb.bounds);
      const uW = Math.max(-180, Math.min(...allBounds.map((b) => b[0])));
      const uS = Math.max(-85, Math.min(...allBounds.map((b) => b[1])));
      const uE = Math.min(180, Math.max(...allBounds.map((b) => b[2])));
      const uN = Math.min(85, Math.max(...allBounds.map((b) => b[3])));
      const unionBounds: [number, number, number, number] = [uW, uS, uE, uN];

      const marineMinZ = hasMarine
        ? Math.min(...marineBathys.map((mb) => Math.min(mb.minZoom ?? 0, mb.s102MinZoom ?? 14)))
        : 99;
      const marineMaxZ = hasMarine
        ? Math.max(...marineBathys.map((mb) => Math.max(mb.s102MaxZoom ?? 15, mb.maxZoom ?? 13)))
        : 0;
      const globalMaxZ = Math.max(
        ...(terrainOpts.length > 0
          ? terrainOpts.map((o) => Math.max(o.uhdLidarMaxZoom ?? 0, o.lidarMaxZoom ?? 15, o.baseMaxZoom ?? 13))
          : [13]),
        marineMaxZ,
      );
      const rawMinZ = Math.min(
        ...(terrainOpts.length > 0 ? terrainOpts.map((o) => o.minZoom ?? 8) : [marineMinZ]),
        marineMinZ,
      );
      const globalMinZ = Math.min(rawMinZ, globalMaxZ);

      const reliefBeforeId = (() => {
        const bmWater = this.findFirstBasemapWaterLayerId();
        const bmRoadOrLabel = this.findFirstBasemapRoadOrLabelLayerId();
        const layers = this.map?.getStyle()?.layers ?? [];
        const firstImg = layers.find((l) => /^zim-.*-imagery-layer$/.test(l.id));
        return bmWater ?? bmRoadOrLabel ?? firstImg?.id ?? beforeId;
      })();

      const effSurface = this.getEffectiveLandSurface();
      const landMode: LandMode = effSurface === 'lidar_mono' ? 'lidar_mono' : 'topo_sun';
      this.lastLandReliefMode = landMode;
      this.lastLandReliefLandOnly = hasMarine;

      const marineBathyScale = hasMarine ? this.getMarineDemBathyScale() : undefined;
      const demCfg = resolveDemSourceConfig({
        terrainEncoding: marineBathys.some((mb) => mb.terrainEncoding === 'rgba-cm-v2') ? 'rgba-cm-v2' : 'mapbox',
      });
      const makeDemSpec = (
        bounds: [number, number, number, number],
        minzoom: number,
        maxzoom: number,
      ): maplibregl.RasterDEMSourceSpecification =>
        demCfg.maplibreEncoding === 'custom'
          ? {
              type: 'raster-dem',
              encoding: 'custom',
              redFactor: demCfg.redFactor,
              greenFactor: demCfg.greenFactor,
              blueFactor: demCfg.blueFactor,
              baseShift: demCfg.maplibreBaseShift,
              tiles: [buildTerrainDemUrl('1m', this.reliefVersion, marineBathyScale)],
              tileSize: 256,
              minzoom,
              maxzoom,
              bounds,
            }
          : {
              type: 'raster-dem',
              encoding: 'mapbox',
              tiles: [buildTerrainDemUrl('1m', this.reliefVersion, marineBathyScale)],
              tileSize: 256,
              minzoom,
              maxzoom,
              bounds,
            };

      this.map.addSource('nosignal-dem', makeDemSpec(unionBounds, globalMinZ, globalMaxZ));
      const addedDem = this.map.getSource('nosignal-dem') as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
      addedDem?.setPremultiplyAlpha?.(false);

      // Dedicated relief DEM source avoids MapLibre 6.23.1 `same source for color-relief and 3D terrain` warning
      // and clamps minzoom >= 6 so zoomed-out continental views never paint dark blocks!
      const landBounds: [number, number, number, number] =
        terrainOpts.length > 0
          ? [
              Math.max(-180, Math.min(...terrainOpts.map((o) => o.bounds[0]))),
              Math.max(-85, Math.min(...terrainOpts.map((o) => o.bounds[1]))),
              Math.min(180, Math.max(...terrainOpts.map((o) => o.bounds[2]))),
              Math.min(85, Math.max(...terrainOpts.map((o) => o.bounds[3]))),
            ]
          : unionBounds;
      const reliefMinZ = Math.max(6, Math.min(globalMinZ, globalMaxZ));
      this.map.addSource('nosignal-relief-dem', makeDemSpec(landBounds, reliefMinZ, globalMaxZ));
      const addedReliefDem = this.map.getSource('nosignal-relief-dem') as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
      addedReliefDem?.setPremultiplyAlpha?.(false);

      // MapLibre GL JS 6.23.1 native GPU color-relief + multidirectional hillshade (ZERO CPU hillshade worker!)
      const reliefOpacity = effSurface === 'lidar_mono'
        ? (reliefTheme === 'day' ? 0.98 : 0.95)
        : (reliefTheme === 'day' ? 0.96 : 0.94);

      this.map.addLayer(
        {
          id: 'nosignal-color-relief-layer',
          type: 'color-relief',
          source: 'nosignal-relief-dem',
          paint: {
            'color-relief-color': buildNativeColorReliefExpression({
              mode: landMode,
              themeMode: reliefTheme,
              minElevM: this.layerVis.elevBandMinM,
              maxElevM: this.layerVis.elevBandMaxM,
              waterOnly: false,
            }) as unknown as maplibregl.ExpressionSpecification,
            'color-relief-opacity': reliefOpacity,
          },
        } as unknown as maplibregl.LayerSpecification,
        reliefBeforeId,
      );

      this.map.addLayer(
        {
          id: 'nosignal-relief-layer',
          type: 'hillshade',
          source: 'nosignal-relief-dem',
          paint: buildNativeHillshadePaint({
            method: 'multidirectional',
            azimuthDeg: 315,
            altitudeDeg: this.layerVis.landSunElevationDeg || 26,
            exaggeration: Math.min(1.0, (this.layerVis.landReliefExag || 2.6) * 0.25),
            themeMode: reliefTheme,
            multiDir: true,
          }) as unknown as maplibregl.HillshadeLayerSpecification['paint'],
        },
        reliefBeforeId,
      );

      const overlayBefore =
        this.findFirstBasemapRoadOrLabelLayerId() ??
        (this.map.getLayer('nosignal-marine-enc-contours') ? 'nosignal-marine-enc-contours' : beforeId);

      this.map.addLayer(
        {
          id: 'nosignal-dem-hillshade',
          type: 'hillshade',
          source: 'nosignal-relief-dem',
          paint: buildNativeHillshadePaint({
            method: 'multidirectional',
            azimuthDeg: 315,
            altitudeDeg: 35,
            exaggeration: 0.45,
            themeMode: reliefTheme,
            multiDir: true,
          }) as unknown as maplibregl.HillshadeLayerSpecification['paint'],
        },
        overlayBefore,
      );

      const showAnalysisNow = this.layerVis.terrain && (this.layerVis.slopeOverlay || this.layerVis.elevBandOverlay);
      const analysisOpacity = reliefTheme !== 'day' ? 0.80 : effSurface === 'satellite' ? 0.56 : 0.64;
      this.map.addSource('nosignal-analysis', {
        type: 'raster',
        tiles: [this.buildAnalysisTileUrl()],
        tileSize: 256,
        minzoom: globalMinZ,
        maxzoom: globalMaxZ,
        bounds: unionBounds,
      });
      this.map.addLayer(
        {
          id: 'nosignal-analysis-layer',
          type: 'raster',
          source: 'nosignal-analysis',
          layout: {
            visibility: showAnalysisNow ? 'visible' : 'none',
          },
          paint: {
            'raster-opacity': analysisOpacity,
            'raster-fade-duration': 0,
          },
        },
        overlayBefore,
      );

      if (terrainOpts.length > 0) {
        const contourMaxZ = this.getContourMaxDemZoom();
        const contourMinZ = Math.min(Math.max(9, globalMinZ), contourMaxZ);
        // Initialize contour DemSource at z17 ceiling so mounting a z16-z17 UHD pack later never stays capped at z15.
        ensureTopoContourDemSource(17, true);
        const contourPal = getContourPalette(
          this.isOledRelief ? 'red-light' : effSurface === 'satellite' ? 'dim-night' : 'day',
        );
        const contourVis: 'visible' | 'none' = this.layerVis.terrain && this.layerVis.contours ? 'visible' : 'none';
        this.map.addSource('nosignal-contours', {
          type: 'vector',
          tiles: [this.buildLandContourTileUrl()],
          minzoom: contourMinZ,
          maxzoom: contourMaxZ,
          bounds: unionBounds,
        });
        this.map.addLayer(
          {
            id: 'nosignal-contours-minor',
            type: 'line',
            source: 'nosignal-contours',
            'source-layer': 'contours',
            filter: ['!=', ['get', 'level'], 1],
            layout: { visibility: contourVis },
            paint: {
              'line-color': effSurface === 'satellite' && !this.isOledRelief ? 'rgba(255, 245, 220, 0.36)' : contourPal.minor,
              'line-width': ['interpolate', ['linear'], ['zoom'], 9, 0.55, 14, 0.85, 17, 1.1],
            },
          },
          overlayBefore,
        );
        this.map.addLayer(
          {
            id: 'nosignal-contours-index',
            type: 'line',
            source: 'nosignal-contours',
            'source-layer': 'contours',
            filter: ['==', ['get', 'level'], 1],
            layout: { visibility: contourVis },
            paint: {
              'line-color': effSurface === 'satellite' && !this.isOledRelief ? 'rgba(255, 240, 200, 0.78)' : contourPal.index,
              'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.0, 14, 1.45, 17, 1.85],
            },
          },
          overlayBefore,
        );
        if (this.map.getStyle()?.glyphs) {
          this.map.addLayer(
            {
              id: 'nosignal-contours-label',
              type: 'symbol',
              source: 'nosignal-contours',
              'source-layer': 'contours',
              minzoom: 11,
              filter: ['==', ['get', 'level'], 1],
              layout: {
                visibility: contourVis,
                'symbol-placement': 'line',
                'symbol-spacing': 320,
                'text-field': ['to-string', ['round', ['get', 'ele']]],
                'text-size': 10.5,
                'text-max-angle': 25,
              },
              paint: {
                'text-color': effSurface === 'satellite' && !this.isOledRelief ? '#fef3c7' : contourPal.text,
                'text-halo-color': effSurface === 'satellite' && !this.isOledRelief ? 'rgba(11, 16, 14, 0.88)' : contourPal.halo,
                'text-halo-width': 1.8,
              },
            },
            overlayBefore,
          );
        }
      }

      if (hasMarine) {
        const mW = Math.max(-180, Math.min(...marineBathys.map((mb) => mb.bounds[0])));
        const mS = Math.max(-85, Math.min(...marineBathys.map((mb) => mb.bounds[1])));
        const mE = Math.min(180, Math.max(...marineBathys.map((mb) => mb.bounds[2])));
        const mN = Math.min(85, Math.max(...marineBathys.map((mb) => mb.bounds[3])));
        const marineUnionBounds: [number, number, number, number] = [mW, mS, mE, mN];
        const mMinZ = Math.max(6, Math.min(marineMinZ, marineMaxZ || 15));
        const mMaxZ = Math.max(mMinZ, marineMaxZ || 15);
        this.map.addSource('nosignal-marine-dem', makeDemSpec(marineUnionBounds, mMinZ, mMaxZ));
        const addedMarineDem = this.map.getSource('nosignal-marine-dem') as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
        addedMarineDem?.setPremultiplyAlpha?.(false);

        this.map.addLayer(
          {
            id: 'nosignal-marine-relief-layer',
            type: 'color-relief',
            source: 'nosignal-marine-dem',
            paint: {
              'color-relief-color': buildNativeColorReliefExpression({
                mode: 'topo_sun',
                themeMode: reliefTheme,
                minElevM: 0,
                maxElevM: 100,
                waterOnly: true,
                marinePalette: ms.palette,
                marineMinDepthM: ms.minDepthM,
                marineMaxDepthM: ms.maxDepthM,
              }) as unknown as maplibregl.ExpressionSpecification,
              'color-relief-opacity': ms.opacity,
            },
          } as unknown as maplibregl.LayerSpecification,
          overlayBefore,
        );
        this.map.addLayer(
          {
            id: 'nosignal-marine-hillshade-layer',
            type: 'hillshade',
            source: 'nosignal-marine-dem',
            paint: buildNativeHillshadePaint({
              method: ms.multiDir ? 'multidirectional' : 'igor',
              azimuthDeg: ms.sunAzimuthDeg,
              altitudeDeg: ms.sunElevationDeg,
              exaggeration: Math.min(0.75, ms.exaggeration * 0.16),
              themeMode: reliefTheme,
              multiDir: ms.multiDir,
            }) as unknown as maplibregl.HillshadeLayerSpecification['paint'],
          },
          overlayBefore,
        );
      }
    } else if (hasDem && this.map.getSource('nosignal-dem')) {
      const effSurface = this.getEffectiveLandSurface();
      const expectedMode: 'topo_sun' | 'lidar_mono' = effSurface === 'lidar_mono' ? 'lidar_mono' : 'topo_sun';
      if (expectedMode !== this.lastLandReliefMode || hasMarine !== this.lastLandReliefLandOnly) {
        this.updateLandReliefLayerFast();
      }
    }

    // Composite Multi-MarineZIM ENC Mounting: sort largest-bbox-first -> smallest-bbox-on-top
    // so regional US Gulf & FL Keys NOAA ENC charts draw crisply above broad continental packs!
    const bboxArea = (b?: [number, number, number, number]): number =>
      b && b.length === 4 ? Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]) : Number.POSITIVE_INFINITY;
    const sortedEncs = [...marineEncArchives].sort(
      (a, b) => bboxArea(b.bounds) - bboxArea(a.bounds) || a.archiveId.localeCompare(b.archiveId),
    );
    const encSpecs = sortedEncs.map((arch, idx) => {
      const isMostRegional = idx === sortedEncs.length - 1;
      const safeSlug = arch.archiveId.replace(/[^a-zA-Z0-9_-]/g, '_');
      const prefix = isMostRegional ? 'nosignal-marine-enc' : `nosignal-marine-enc-${safeSlug}`;
      return { arch, prefix, sourceId: prefix };
    });
    const encNeedsRebuild =
      encSpecs.length !== this.marineEncMounts.size ||
      encSpecs.some((s) => {
        const cur = this.marineEncMounts.get(s.arch.archiveId);
        return !cur || cur.sourceId !== s.sourceId || !this.map?.getSource(s.sourceId);
      });

    if (encNeedsRebuild) {
      this.teardownMarineEncMounts();

      const soundingDensity = normalizeMarineSoundingDensity(this.layerVis.marineSoundingDensity);
      const depthUnit = this.layerVis.marineDepthUnit ?? 'ft';
      for (const { arch, prefix, sourceId } of encSpecs) {
        for (const suffix of ['contours', 'contour-labels', 'routes', 'hazards', 'bridges', 'atons', 'soundings', 'places']) {
          const staleLid = `${prefix}-${suffix}`;
          if (this.map.getLayer(staleLid)) {
            try { this.map.removeLayer(staleLid); } catch { /* ignore */ }
          }
        }
        if (this.map.getSource(sourceId)) {
          try { this.map.removeSource(sourceId); } catch { /* ignore */ }
        }
        const encId = encodeURIComponent(arch.archiveId);
        const encCfg = this.archiveMapConfigs.get(arch.archiveId);
        const relVecTpl = (encCfg?.vectorUrl ?? 'tiles/{z}/{x}/{y}.pbf').replace(/^\/+/, '');
        const tpl = `${this.loopbackBaseUrl}/content/${encId}/${relVecTpl}`;
        const isMlt = encCfg?.vectorEncoding === 'mlt' || /\.mlt(?:$|[?#])/i.test(relVecTpl);
        const maxEncZ = arch.tierZooms?.['marine-enc']?.[1] ?? 15;
        this.map.addSource(sourceId, {
          type: 'vector',
          tiles: [tpl],
          ...(isMlt ? { encoding: 'mlt' as const } : {}),
          minzoom: 0,
          maxzoom: maxEncZ,
          ...(arch.bounds && arch.bounds.length === 4 ? { bounds: arch.bounds } : {}),
        });
        const layerIds: string[] = [];
        const pushLayer = (spec: maplibregl.LayerSpecification): string => {
          this.map!.addLayer(spec);
          layerIds.push(spec.id);
          return spec.id;
        };
        pushLayer({
          id: `${prefix}-contours`,
          type: 'line',
          source: sourceId,
          'source-layer': 'depth_contours',
          paint: { 'line-color': 'rgba(224,242,254,0.86)', 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 0.9, 14, 1.5] },
        });
        const contourLabelLayerId = pushLayer({
          id: `${prefix}-contour-labels`,
          type: 'symbol',
          source: sourceId,
          'source-layer': 'depth_contours',
          minzoom: 11,
          layout: {
            'symbol-placement': 'line',
            'symbol-spacing': 260,
            'text-field': buildMarineContourTextField(depthUnit),
            'text-size': 10,
            'text-max-angle': 30,
          },
          paint: { 'text-color': '#e0f2fe', 'text-halo-color': 'rgba(6,14,28,0.92)', 'text-halo-width': 1.4 },
        });
        pushLayer({
          id: `${prefix}-routes`,
          type: 'line',
          source: sourceId,
          'source-layer': 'routes_fairways',
          paint: { 'line-color': '#e879f9', 'line-width': 1.8, 'line-dasharray': [4, 3], 'line-opacity': 0.85 },
        });
        pushLayer({
          id: `${prefix}-hazards`,
          type: 'circle',
          source: sourceId,
          'source-layer': 'hazards',
          minzoom: 12,
          paint: {
            'circle-radius': ['interpolate', ['linear'], ['zoom'], 12, 2.5, 14, 4.5],
            'circle-color': 'rgba(239,68,68,0.28)',
            'circle-stroke-color': '#f87171',
            'circle-stroke-width': 1.5,
          },
        });
        pushLayer({
          id: `${prefix}-bridges`,
          type: 'line',
          source: sourceId,
          'source-layer': 'bridges_overhead',
          minzoom: 11,
          paint: { 'line-color': '#f59e0b', 'line-width': 2.8, 'line-opacity': 0.92 },
        });
        pushLayer({
          id: `${prefix}-atons`,
          type: 'circle',
          source: sourceId,
          'source-layer': 'atons',
          minzoom: 12,
          paint: {
            'circle-radius': ['interpolate', ['linear'], ['zoom'], 12, 2.5, 14, 4.5],
            'circle-color': ['match', ['to-string', ['coalesce', ['get', 'COLOUR'], '']], '3', '#ef4444', '4', '#22c55e', '6', '#facc15', '#fb923c'],
            'circle-stroke-color': '#ffffff',
            'circle-stroke-width': 1.3,
          },
        });
        const soundingLayerId = pushLayer({
          id: `${prefix}-soundings`,
          type: 'symbol',
          source: sourceId,
          'source-layer': 'soundings',
          minzoom: getMarineSoundingMinZoom(soundingDensity),
          layout: {
            visibility: this.layerVis.marine && this.hasActiveMarineArchive() && soundingDensity !== 'off' ? 'visible' : 'none',
            'text-field': buildMarineSoundingTextField(depthUnit),
            'text-size': 11,
            'symbol-sort-key': buildMarineSoundingSortKey(),
            'text-padding': getMarineSoundingPadding(soundingDensity),
            'text-allow-overlap': false,
            'text-ignore-placement': false,
          },
          paint: { 'text-color': '#ffffff', 'text-halo-color': 'rgba(6,14,28,0.92)', 'text-halo-width': 1.6 },
        });
        pushLayer({
          id: `${prefix}-places`,
          type: 'symbol',
          source: sourceId,
          'source-layer': 'places',
          minzoom: 10,
          layout: { 'text-field': ['coalesce', ['get', 'name'], ''], 'text-size': 11, 'text-offset': [0, 0.8] },
          paint: { 'text-color': '#f8fafc', 'text-halo-color': 'rgba(15,23,42,0.92)', 'text-halo-width': 1.4 },
        });
        this.marineEncMounts.set(arch.archiveId, {
          archiveId: arch.archiveId,
          sourceId,
          prefix,
          layerIds,
          soundingLayerId,
          contourLabelLayerId,
        });
      }
    }

    this.updateFootprintsSourceOnly();
    this.updateTrailsSourceOnly();
    this.updateMarineUhdCoverageSourceOnly();
    this.updateTerrainUhdCoverageSourceOnly();
    this.applyLayerVisibility();
    this.enforceOverlayZOrder();
    this.syncTerrain3d();
    this.onMarineViewChangeCb?.();
    try { this.map.triggerRepaint(); } catch { /* ignore */ }
  }

  private isTrailsArchive(arch: LoopbackArchiveSummary): boolean {
    return arch.tiers.includes('trails') || /_trails_/i.test(arch.filename);
  }

  private async loadTrailsArchiveSafe(arch: LoopbackArchiveSummary): Promise<void> {
    if (!this.map || !this.loopbackBaseUrl) return;
    const encId = encodeURIComponent(arch.archiveId);
    const baseDir = `${this.loopbackBaseUrl}/content/${encId}/`;

    let cfg: {
      sources?: { tiles?: string; vector?: string; trails?: string };
      counts?: { hiking_trails?: number; fire_roads?: number; highways?: number };
      bounds?: [number, number, number, number];
      minZoom?: number;
      maxZoom?: number;
    } = {};
    try {
      const cfgResp = await fetch(`${baseDir}map-config.json`, { cache: 'no-store' });
      if (cfgResp.ok) {
        cfg = (await cfgResp.json()) as typeof cfg;
      }
    } catch { /* fallback to GeoJSON probe */ }

    const cfgTotal =
      (cfg.counts?.hiking_trails ?? 0) +
      (cfg.counts?.fire_roads ?? 0) +
      (cfg.counts?.highways ?? 0);

    // 1. Prefer lightweight MVT vector tiles whenever published — prevents 460 MB GeoJSON OOM crash on mobile WebView!
    const tilesRel = cfg.sources?.tiles ?? cfg.sources?.vector;
    if (tilesRel && /\.(pbf|mvt)(\?|$)/i.test(tilesRel)) {
      const tpl = new URL(tilesRel, baseDir).href
        .replace(/%7Bz%7D/gi, '{z}')
        .replace(/%7Bx%7D/gi, '{x}')
        .replace(/%7By%7D/gi, '{y}');
      const safeSlug = arch.archiveId.replace(/[^a-zA-Z0-9_-]/g, '_');
      const sourceId = `zim-${safeSlug}-trails-mvt`;
      if (this.map && !this.map.getSource(sourceId)) {
        const bounds = cfg.bounds ?? arch.bounds;
        this.map.addSource(sourceId, {
          type: 'vector',
          tiles: [tpl],
          minzoom: typeof cfg.minZoom === 'number' ? cfg.minZoom : 6,
          maxzoom: typeof cfg.maxZoom === 'number' ? cfg.maxZoom : 14,
          ...(bounds && bounds.length === 4 ? { bounds } : {}),
        });
        const vis = this.layerVis.trails && !this.layerVis.hiddenArchives.includes(arch.archiveId) ? 'visible' : 'none';
        const layerIds: string[] = [];
        const addLyr = (
          suffix: string,
          filter: maplibregl.FilterSpecification,
          paint: Record<string, unknown>,
        ) => {
          const lid = `${sourceId}-${suffix}`;
          this.map!.addLayer({
            id: lid,
            type: 'line',
            source: sourceId,
            'source-layer': 'trails',
            filter,
            layout: { visibility: vis, 'line-cap': 'round', 'line-join': 'round' },
            paint,
          } as maplibregl.LayerSpecification);
          layerIds.push(lid);
        };
        addLyr('highway-casing', ['==', ['get', 'kind'], 'highway'], { 'line-color': '#14181c', 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 2.2, 14, 4.2], 'line-opacity': 0.78 });
        addLyr('highway', ['==', ['get', 'kind'], 'highway'], { 'line-color': '#f3e6c8', 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.2, 14, 2.6], 'line-opacity': 0.92 });
        addLyr('fireroad-casing', ['==', ['get', 'kind'], 'fire_road'], { 'line-color': '#1a1209', 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.9, 14, 3.6], 'line-opacity': 0.75 });
        addLyr('fireroad', ['==', ['get', 'kind'], 'fire_road'], { 'line-color': '#f59e0b', 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.0, 14, 2.2], 'line-dasharray': [4, 2], 'line-opacity': 0.92 });
        addLyr('path-casing', ['==', ['get', 'kind'], 'trail'], { 'line-color': '#1c0d07', 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.7, 14, 3.0], 'line-opacity': 0.72 });
        addLyr('path', ['==', ['get', 'kind'], 'trail'], { 'line-color': '#ff6b35', 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.0, 14, 2.0], 'line-dasharray': [2, 2], 'line-opacity': 0.95 });
        this.trailsMvtMounts.set(arch.archiveId, { sourceId, layerIds });
        this.mountedTrailsFeatureCounts.set(arch.archiveId, cfgTotal);
        this.enforceOverlayZOrder();
      }
      return;
    }

    // 2. Fallback to GeoJSON ONLY when bounded safely below 15 MB (Content-Length + streaming byte cap, zero HEAD 501s)
    if (cfgTotal > MAX_MOBILE_TRAILS_FEATURES) {
      return;
    }
    const trailsRel = cfg.sources?.trails ?? 'data/trails_roads.geojson';
    const trailsUrl = new URL(trailsRel, baseDir).href;
    const ac = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const resp = await fetch(trailsUrl, ac ? { signal: ac.signal } : undefined);
    if (!resp.ok) return;
    const cl = Number(resp.headers.get('content-length') ?? '');
    if (Number.isFinite(cl) && cl > MAX_MOBILE_TRAILS_GEOJSON_BYTES) {
      try {
        ac?.abort();
        await resp.body?.cancel();
      } catch { /* ignore */ }
      return;
    }
    let data: { features?: GeoJSON.Feature[] } | null = null;
    if (resp.body && typeof resp.body.getReader === 'function') {
      const reader = resp.body.getReader();
      const chunks: Uint8Array[] = [];
      let total = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!value) continue;
        total += value.byteLength;
        if (total > MAX_MOBILE_TRAILS_GEOJSON_BYTES) {
          ac?.abort();
          await reader.cancel().catch(() => {});
          return;
        }
        chunks.push(value);
      }
      const merged = new Uint8Array(total);
      let off = 0;
      for (const c of chunks) {
        merged.set(c, off);
        off += c.byteLength;
      }
      data = JSON.parse(new TextDecoder('utf-8').decode(merged)) as { features?: GeoJSON.Feature[] };
    } else {
      data = (await resp.json()) as { features?: GeoJSON.Feature[] };
    }
    const feats = Array.isArray(data?.features) ? data.features : [];
    this.trailFeaturesByArchive.set(arch.archiveId, feats);
    this.mountedTrailsFeatureCounts.set(arch.archiveId, feats.length);
    this.updateTrailsSourceOnly();
    this.enforceOverlayZOrder();
  }

  private updateTrailsSourceOnly(): void {
    if (!this.map) return;
    const src = this.map.getSource('companion-trails') as maplibregl.GeoJSONSource | undefined;
    if (!src) return;
    src.setData(this.getMountedTrailsGeoJson());
    this.tacticalTools?.notifyTrailsUpdated();
  }

  getMountedTrailsGeoJson(): GeoJSON.FeatureCollection {
    const features: GeoJSON.Feature[] = [];
    for (const [archId, feats] of this.trailFeaturesByArchive.entries()) {
      if (this.layerVis.hiddenArchives.includes(archId)) continue;
      for (const f of feats) features.push(f);
    }
    return { type: 'FeatureCollection', features };
  }

  getMountedTrailStats(): { archives: number; featureCount: number } {
    let featureCount = 0;
    for (const [archId, feats] of this.trailFeaturesByArchive.entries()) {
      if (!this.layerVis.hiddenArchives.includes(archId)) {
        featureCount += feats.length;
      }
    }
    return { archives: this.trailFeaturesByArchive.size, featureCount };
  }

  sampleTrailConvoyPositions(
    centerLon: number,
    centerLat: number,
  ): {
    trailName: string;
    members: Array<{ uid: string; callsign: string; role: string; lon: number; lat: number; type: string; remarks: string }>;
  } | null {
    const candidates: Array<{ name: string; isTrail: boolean; coords: Array<[number, number]>; distDeg: number }> = [];
    for (const [archId, feats] of this.trailFeaturesByArchive.entries()) {
      if (this.layerVis.hiddenArchives.includes(archId)) continue;
      for (const f of feats) {
        if (!f.geometry) continue;
        const props = (f.properties ?? {}) as Record<string, unknown>;
        const name = String(props.name ?? props.ref ?? '').trim();
        const kind = String(props.highway ?? props.kind ?? '').toLowerCase();
        const isTrail = ['path', 'footway', 'track', 'bridleway', 'cycleway', 'trail'].includes(kind);
        const lines: Array<Array<[number, number]>> = [];
        if (f.geometry.type === 'LineString' && Array.isArray(f.geometry.coordinates)) {
          lines.push(f.geometry.coordinates as Array<[number, number]>);
        } else if (f.geometry.type === 'MultiLineString' && Array.isArray(f.geometry.coordinates)) {
          for (const part of f.geometry.coordinates) {
            if (Array.isArray(part)) lines.push(part as Array<[number, number]>);
          }
        }
        for (const coords of lines) {
          if (coords.length < 3) continue;
          const mid = coords[Math.floor(coords.length / 2)];
          const distDeg = Math.hypot(mid[0] - centerLon, mid[1] - centerLat);
          candidates.push({ name, isTrail, coords, distDeg });
        }
      }
    }
    if (candidates.length === 0) return null;

    candidates.sort((a, b) => {
      const score = (c: typeof a) =>
        (c.name ? -2.0 : 0) + (c.isTrail ? -1.0 : 0) + (c.coords.length >= 6 ? -0.5 : 0) + c.distDeg * 8.0;
      return score(a) - score(b);
    });
    const best = candidates[0];
    const pts = best.coords;
    const sampleAt = (frac: number): [number, number] => {
      const idx = Math.max(0, Math.min(pts.length - 1, Math.round(frac * (pts.length - 1))));
      return [pts[idx][0], pts[idx][1]];
    };
    const lead = sampleAt(0.72);
    const mid = sampleAt(0.46);
    const tail = sampleAt(0.20);
    const baseStart = sampleAt(0.06);
    // Offset HAM-BASE onto a clearly separated overlook perpendicular to the trail axis
    const tx = lead[0] - tail[0];
    const ty = lead[1] - tail[1];
    const tLen = Math.hypot(tx, ty) || 1;
    // Choose the normal pointing eastward (or northward when trail runs east-west)
    let nx = -ty / tLen;
    let ny = tx / tLen;
    if (nx < 0 || (Math.abs(nx) < 0.25 && ny < 0)) {
      nx = -nx;
      ny = -ny;
    }
    const hamBase: [number, number] = [
      baseStart[0] + nx * 0.011 + 0.005,
      baseStart[1] + ny * 0.009 + 0.004,
    ];
    const trailName = best.name || 'Backcountry Trail';
    return {
      trailName,
      members: [
        { uid: 'demo-truck-1', callsign: 'RIG-1 LEAD', role: 'Vehicle', lon: lead[0], lat: lead[1], type: 'a-f-G-E-V', remarks: `On ${trailName} · Wi-Fi / NoSignalMesh` },
        { uid: 'demo-truck-2', callsign: 'RIG-2 MID', role: 'Vehicle', lon: mid[0], lat: mid[1], type: 'a-f-G-E-V', remarks: `On ${trailName} · Multipeer` },
        { uid: 'demo-truck-3', callsign: 'HAM-BASE', role: 'HAM', lon: hamBase[0], lat: hamBase[1], type: 'a-f-G-U-C', remarks: `${trailName} overlook · 146.520 MHz` },
        { uid: 'demo-truck-4', callsign: 'SAR-TAIL', role: 'SAR', lon: tail[0], lat: tail[1], type: 'a-f-G-U-C-I', remarks: `Sweep on ${trailName} · Bluetooth Mesh (Planned)` },
      ],
    };
  }

  private isOwnOverlayLayerId(id: string): boolean {
    return (
      id.startsWith('nosignal-') ||
      id.startsWith('zim-') ||
      id.startsWith('companion-') ||
      id.startsWith('picker-') ||
      id.startsWith('tactical-')
    );
  }

  private findFirstBasemapWaterLayerId(): string | undefined {
    const layers = this.map?.getStyle()?.layers ?? [];
    for (const l of layers) {
      if (this.isOwnOverlayLayerId(l.id)) continue;
      if (l.type === 'background') continue;
      if (/(?:water|waterway|ocean|lake)/i.test(l.id)) {
        return l.id;
      }
    }
    return undefined;
  }

  private findFirstBasemapRoadOrLabelLayerId(): string | undefined {
    const layers = this.map?.getStyle()?.layers ?? [];
    for (const l of layers) {
      if (this.isOwnOverlayLayerId(l.id)) continue;
      if (l.type === 'background') continue;
      // Skip water/waterway tunnels (e.g. OpenFreeMap `waterway_tunnel`) and aeroway fill polygons
      // so satellite imagery stays ABOVE opaque water/land fills and BELOW roads/bridges/labels.
      if (/(?:water|waterway|ocean|lake)/i.test(l.id)) continue;
      if (l.type === 'fill' && /aeroway/i.test(l.id)) continue;
      if (
        l.type === 'symbol' ||
        /(?:tunnel|road|bridge|highway|rail|aeroway|boundary|place|poi)/i.test(l.id)
      ) {
        return l.id;
      }
    }
    return undefined;
  }

  private enforceOverlayZOrder(): void {
    if (!this.map) return;
    const layers = this.map.getStyle()?.layers ?? [];
    if (layers.length === 0) return;

    // Canonical bottom -> top rank matching Desktop Viewer v0.1.4:
    // Basemap (10) -> Land GPU Color-Relief (19) & Hillshade (21) -> Analysis (24) ->
    // Imagery (30) & RF Clutter (32) -> Topo Contours (35-37) -> Flat Street Water (48) ->
    // HERO S-102 Marine Bathymetry (51) -> Street Waterways/Roads/Buildings (52-55) ->
    // Multi-MarineZIM ENC Vectors (58) & Soundings/Contour Labels (59) ->
    // Trails GeoJSON & MVT (60) -> Street Road & Place Labels (70-72) ->
    // Footprints, KML, CoT, Tactical Tools & AOI Picker (80-95).
    const rankOf = (id: string): number => {
      if (id === 'background' || id === 'bg-dark') return 0;
      if (id === 'loopback-world-basemap-layer' || /^zim-.*-basemap-layer$/.test(id) || id === 'online-osm-layer' || id.startsWith('basemap-')) return 10;
      if (id === 'nosignal-color-relief-layer') return 19;
      if (id === 'nosignal-relief-layer') return 21;
      if (id === 'nosignal-analysis-layer') return 24;
      if (/^zim-.*-imagery-layer$/.test(id)) {
        const archiveId = id.slice('zim-'.length, -'-imagery-layer'.length);
        const cfg = this.archiveMapConfigs.get(archiveId);
        return resolveImageryLayerRank({
          priorityRank: cfg?.imageryPriorityRank,
          tier: cfg?.imageryTier,
          layerType: cfg?.imageryLayerType,
          layerId: id,
        });
      }
      if (id === 'nosignal-dem-hillshade') return 32;
      if (/^zim-.*-rf-clutter-layer$/.test(id)) return 33;
      if (id === 'nosignal-contours-minor') return 35;
      if (id === 'nosignal-contours-index') return 36;
      if (id === 'nosignal-contours-label') return 37;
      if (/^zim-.*-streets-water$/.test(id)) return 48;
      // HERO S-102 shaded bathymetry (`waterOnly: true`): strictly ABOVE imagery & flat water fills,
      // strictly BELOW roads, buildings, NOAA ENC contours/soundings, trails & labels!
      if (id === 'nosignal-marine-relief-layer') return 50;
      if (id === 'nosignal-marine-hillshade-layer') return 51;
      if (/^zim-.*-streets-waterway/.test(id)) return 52;
      if (/^zim-.*-streets-roads-casing$/.test(id)) return 53;
      if (/^zim-.*-streets-roads$/.test(id)) return 54;
      if (/^zim-.*-streets-buildings/.test(id)) return 55;
      if (id === 'nosignal-terrain-uhd-coverage' || id === 'nosignal-marine-uhd-coverage') return 56;
      if (
        id.startsWith('nosignal-marine-enc') &&
        (id.endsWith('-contour-labels') || id.endsWith('-soundings') || id.endsWith('-places'))
      ) {
        return 59;
      }
      if (id.startsWith('nosignal-marine-enc')) return 58;
      if (id.startsWith('companion-trails-') || /^zim-.*-trails-mvt-/.test(id)) return 60;
      if (/^zim-.*-streets-road-labels$/.test(id)) return 70;
      if (/^zim-.*-streets-place-labels$/.test(id)) return 72;
      if (id.startsWith('companion-footprints-')) return 78;
      if (id.startsWith('companion-kml-') || id.startsWith('companion-cot-') || id.startsWith('tactical-')) return 85;
      if (id.startsWith('picker-')) return 92;
      return 15;
    };

    const indexed = layers.map((l, idx) => ({ id: l.id, rank: rankOf(l.id), idx }));
    let alreadySorted = true;
    for (let i = 1; i < indexed.length; i++) {
      if (indexed[i].rank < indexed[i - 1].rank) {
        alreadySorted = false;
        break;
      }
    }
    if (alreadySorted) return;

    const ordered = [...indexed].sort((a, b) => a.rank - b.rank || a.idx - b.idx);
    for (const item of ordered) {
      if (this.map.getLayer(item.id)) {
        try {
          this.map.moveLayer(item.id);
        } catch { /* ignore during style transition */ }
      }
    }
  }

  private updatePolygonSourcesOnly(): void {
    if (!this.map) return;
    const aoiSrc = this.map.getSource('picker-aoi') as maplibregl.GeoJSONSource | undefined;
    if (aoiSrc) {
      if (this.customPolygon && this.customPolygon.length >= 4) {
        aoiSrc.setData({
          type: 'FeatureCollection',
          features: [
            {
              type: 'Feature',
              properties: {},
              geometry: { type: 'Polygon', coordinates: [this.customPolygon] },
            },
          ],
        });
      } else {
        aoiSrc.setData({ type: 'FeatureCollection', features: [] });
      }
    }
    const draftSrc = this.map.getSource('picker-draft-line') as maplibregl.GeoJSONSource | undefined;
    if (draftSrc) {
      if (this.draftPolygonVertices.length === 2) {
        draftSrc.setData({
          type: 'FeatureCollection',
          features: [
            {
              type: 'Feature',
              properties: {},
              geometry: { type: 'LineString', coordinates: this.draftPolygonVertices },
            },
          ],
        });
      } else {
        draftSrc.setData({ type: 'FeatureCollection', features: [] });
      }
    }
  }

  private updateBullseyeSourcesOnly(): void {
    if (!this.map) return;
    const bullseyeSrc = this.map.getSource('picker-bullseye') as maplibregl.GeoJSONSource | undefined;
    const fillSrc = this.map.getSource('picker-bullseye-fill') as maplibregl.GeoJSONSource | undefined;
    const lineFeatures: GeoJSON.Feature[] = [];
    const fillFeatures: GeoJSON.Feature[] = [];
    const enabled = [...this.paceRings.filter((r) => r.enabled)].sort((a, b) => b.radiusMi - a.radiusMi);
    for (const pin of this.bullseyePins) {
      for (const ring of enabled) {
        const coords = buildCircleRingGeoJson(pin.lon, pin.lat, ring.radiusMi, 64);
        lineFeatures.push({
          type: 'Feature',
          properties: { role: pin.role, name: pin.name, id: ring.id, radius_mi: ring.radiusMi, color: ring.color },
          geometry: { type: 'LineString', coordinates: coords },
        });
        fillFeatures.push({
          type: 'Feature',
          properties: {
            id: ring.id,
            radius_mi: ring.radiusMi,
            color: ring.color,
            fillOpacity: ring.id === 'P' ? 0.16 : ring.id === 'A' ? 0.1 : ring.id === 'C' ? 0.06 : 0.04,
          },
          geometry: { type: 'Polygon', coordinates: [coords] },
        });
      }
    }
    bullseyeSrc?.setData({ type: 'FeatureCollection', features: lineFeatures });
    fillSrc?.setData({ type: 'FeatureCollection', features: fillFeatures });
  }

  refreshMapOverlays(): void {
    if (!this.map) return;
    this.syncPaceMarkers();
    this.syncPolygonCornerMarkers();
    if (!this.styleReady && !this.map.isStyleLoaded()) {
      this.pendingOverlaySync = true;
      if (!this.pendingIdleRetryBound) {
        this.pendingIdleRetryBound = true;
        this.map.once('idle', () => {
          this.pendingIdleRetryBound = false;
          if (this.pendingOverlaySync && (this.styleReady || this.map?.isStyleLoaded())) {
            this.pendingOverlaySync = false;
            this.refreshMapOverlays();
          }
        });
      }
      return;
    }
    this.ensureGeoJsonOverlayLayers();
    this.ensureLoopbackZimLayers();
    this.updatePolygonSourcesOnly();
    this.updateBullseyeSourcesOnly();
    this.tacticalTools?.syncMapLayers();
    this.driveNav?.syncArchives();
    this.driveNav?.syncMapLayers();
    this.enforceOverlayZOrder();
  }
}
