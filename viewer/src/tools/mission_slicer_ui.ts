import * as maplibregl from 'maplibre-gl';
import {
  renderStyledReliefTilePng,
  type TerrainReliefParams,
} from '../protocol/terrain_relief_proto';
import { BullseyeController, type BullseyeEstimateLocation, type PaceRole } from './bullseye_ui';
import {
  GARMIN_DEFAULT_DRAW_ORDER,
  GARMIN_TARGET_FOLDER,
  clampDrawOrder,
  estimateGarminKmz,
  exportGarminKmzFromTileRenderer,
  type GarminMode,
  type GarminProfile,
} from './garmin_kmz_exporter';
import {
  INLINE_QR_PIVOT_BYTES,
  MAX_QR_URI_BYTES,
  encodeMissionQrUri,
  encodeQrSvg,
  formatWifiQrString,
} from './qr_lite';

export type LngLatTuple = [number, number];
export type BBox4 = [number, number, number, number];

export const EL_CAPITAN_SECTOR_NAME = 'El Capitan Sector';
export const EL_CAPITAN_SECTOR_BOUNDS: BBox4 = [-119.645, 37.725, -119.615, 37.745];

const AOI_SOURCE_ID = 'mission-aoi';
const AOI_FILL_LAYER_ID = 'mission-aoi-fill';
const AOI_OUTLINE_LAYER_ID = 'mission-aoi-outline';
const AOI_DRAFT_LAYER_ID = 'mission-aoi-draft-line';
const AOI_VERTICES_LAYER_ID = 'mission-aoi-vertices';
const BULLSEYE_SOURCE_ID = 'mission-bullseye';
const BULLSEYE_FILL_LAYER_ID = 'mission-bullseye-fill';
const BULLSEYE_LINE_LAYER_ID = 'mission-bullseye-line';
const BULLSEYE_PIN_LAYER_ID = 'mission-bullseye-pins';

const TERRACOTTA = '#e06d3b';
const TERRACOTTA_HOVER = '#f0804e';
const TERRACOTTA_INK = '#130b07';

export interface MissionSlicePayload {
  polygon?: LngLatTuple[];
  locations?: BullseyeEstimateLocation[];
  uhd_topup?: boolean;
  mission_name: string;
  render_mode: TerrainReliefParams['mode'];
  sun_azimuth: number;
  sun_elevation: number;
  exaggeration: number;
  include_zim: boolean;
  include_mbtiles: boolean;
  include_kml: boolean;
  bundle_viewer: boolean;
  include_alerts: boolean;
  layers?: string[];
  archives?: string[];
}

export interface MissionEstimate {
  source: 'api' | 'local';
  areaKm2: number;
  tileCount: number;
  minZoom: number;
  maxZoom: number;
  estimatedBytes: number;
  zimBytes: number;
  mbtilesBytes: number;
  kmlBytes: number;
  note?: string;
}

export interface MissionSlicerOptions {
  map: maplibregl.Map;
  datasetBounds: BBox4;
  selectionBounds?: BBox4;
  defaultMissionBbox?: BBox4;
  defaultMissionName?: string;
  getReliefParams: () => TerrainReliefParams;
  getSelectedLayers?: () => string[] | undefined;
  getSelectedArchives?: () => string[] | undefined;
  onDrawingStart?: () => void;
}

export function boundsToRing(bounds: BBox4): LngLatTuple[] {
  const [w, s, e, n] = bounds;
  return [
    [w, s],
    [e, s],
    [e, n],
    [w, n],
    [w, s],
  ];
}

export function ensureClosedRing(points: ReadonlyArray<LngLatTuple>): LngLatTuple[] {
  if (points.length === 0) return [];
  const ring = points.map(([lng, lat]) => [lng, lat] as LngLatTuple);
  const first = ring[0];
  const last = ring[ring.length - 1];
  if (first[0] !== last[0] || first[1] !== last[1]) {
    ring.push([first[0], first[1]]);
  }
  return ring;
}

export function clampBoundsToDataset(bounds: BBox4, datasetBounds: BBox4): BBox4 {
  const w = Math.max(datasetBounds[0], bounds[0]);
  const s = Math.max(datasetBounds[1], bounds[1]);
  const e = Math.min(datasetBounds[2], bounds[2]);
  const n = Math.min(datasetBounds[3], bounds[3]);
  if (w < e && s < n) {
    return [w, s, e, n];
  }
  return [...datasetBounds] as BBox4;
}

function getRingBBox(ring: ReadonlyArray<LngLatTuple>): BBox4 {
  let minLon = Infinity;
  let minLat = Infinity;
  let maxLon = -Infinity;
  let maxLat = -Infinity;
  for (const [lon, lat] of ring) {
    if (lon < minLon) minLon = lon;
    if (lat < minLat) minLat = lat;
    if (lon > maxLon) maxLon = lon;
    if (lat > maxLat) maxLat = lat;
  }
  return [minLon, minLat, maxLon, maxLat];
}

export function computePolygonAreaKm2(ring: ReadonlyArray<LngLatTuple>): number {
  if (ring.length < 3) return 0;
  const closed = ensureClosedRing(ring);
  let latSum = 0;
  for (let i = 0; i < closed.length - 1; i++) {
    latSum += closed[i][1];
  }
  const meanLatRad = ((latSum / (closed.length - 1)) * Math.PI) / 180;
  const kmPerDegLon = 111.32 * Math.cos(meanLatRad);
  const kmPerDegLat = 110.574;

  let area2 = 0;
  for (let i = 0; i < closed.length - 1; i++) {
    const x1 = closed[i][0] * kmPerDegLon;
    const y1 = closed[i][1] * kmPerDegLat;
    const x2 = closed[i + 1][0] * kmPerDegLon;
    const y2 = closed[i + 1][1] * kmPerDegLat;
    area2 += x1 * y2 - x2 * y1;
  }
  return Math.abs(area2) * 0.5;
}

function lonLatToTile(lon: number, lat: number, z: number): { x: number; y: number } {
  const clampedLat = Math.max(-85.0511, Math.min(85.0511, lat));
  const n = 1 << z;
  const x = Math.max(0, Math.min(n - 1, Math.floor(((lon + 180) / 360) * n)));
  const latRad = (clampedLat * Math.PI) / 180;
  const y = Math.max(
    0,
    Math.min(
      n - 1,
      Math.floor(((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n),
    ),
  );
  return { x, y };
}

function tileToLonLatCenter(x: number, y: number, z: number): LngLatTuple {
  const n = 1 << z;
  const lon = ((x + 0.5) / n) * 360 - 180;
  const mercN = Math.PI - (2 * Math.PI * (y + 0.5)) / n;
  const lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(mercN) - Math.exp(-mercN)));
  return [lon, lat];
}

function pointInRing(pt: LngLatTuple, ring: ReadonlyArray<LngLatTuple>): boolean {
  const [px, py] = pt;
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-15) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

export function estimateMissionLocal(
  ring: ReadonlyArray<LngLatTuple>,
  datasetBounds: BBox4,
  opts: { includeZim: boolean; includeMbtiles: boolean; includeKml: boolean },
): MissionEstimate {
  const closed = ensureClosedRing(ring);
  const rawBbox = getRingBBox(closed);
  const clipped = clampBoundsToDataset(rawBbox, datasetBounds);
  const areaKm2 = computePolygonAreaKm2(closed);

  const minZoom = 10;
  const maxZoom = 15;
  let tileCount = 0;

  const bboxArea = Math.max(
    1e-12,
    (rawBbox[2] - rawBbox[0]) * (rawBbox[3] - rawBbox[1]),
  );
  const areaRatio = Math.min(1, Math.max(0.15, computePolygonAreaKm2(boundsToRing(rawBbox)) > 0 ? areaKm2 / computePolygonAreaKm2(boundsToRing(rawBbox)) : 1));
  const isSimpleRect = closed.length === 5;

  for (let z = minZoom; z <= maxZoom; z++) {
    const tl = lonLatToTile(clipped[0], clipped[3], z);
    const br = lonLatToTile(clipped[2], clipped[1], z);
    const nx = br.x - tl.x + 1;
    const ny = br.y - tl.y + 1;
    const gridTotal = Math.max(0, nx * ny);

    if (isSimpleRect || gridTotal <= 64) {
      tileCount += gridTotal;
    } else if (gridTotal <= 4096) {
      let levelHits = 0;
      for (let x = tl.x; x <= br.x; x++) {
        for (let y = tl.y; y <= br.y; y++) {
          const center = tileToLonLatCenter(x, y, z);
          if (pointInRing(center, closed)) {
            levelHits += 1;
          }
        }
      }
      tileCount += Math.max(1, levelHits);
    } else {
      tileCount += Math.max(1, Math.round(gridTotal * areaRatio * (bboxArea > 0 ? 1 : 1)));
    }
  }

  const zimBytes = opts.includeZim ? 460 * 1024 + tileCount * 22 * 1024 : 0;
  const mbtilesBytes = opts.includeMbtiles ? 16 * 1024 + tileCount * 28 * 1024 : 0;
  const kmlBytes = opts.includeKml ? 4 * 1024 + closed.length * 128 : 0;
  const estimatedBytes = zimBytes + mbtilesBytes + kmlBytes + 8 * 1024;

  return {
    source: 'local',
    areaKm2,
    tileCount,
    minZoom,
    maxZoom,
    estimatedBytes,
    zimBytes,
    mbtilesBytes,
    kmlBytes,
    note: 'Client estimate (Slicer API offline/static mode)',
  };
}

function slugifyMissionName(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');
  return slug || 'mission';
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(0)} KB`;
  return `${(kb / 1024).toFixed(2)} MB`;
}

function buildCandidateApiUrls(
  endpoint: 'estimate' | 'slice' | 'garmin-kmz' | 'garmin-kmz/estimate',
  query = '',
): string[] {
  if (typeof window === 'undefined') return [];
  const proto = window.location.protocol;
  if (proto !== 'http:' && proto !== 'https:') return [];

  const path = `api/mission/${endpoint}${query}`;
  const relUrl = new URL(`../${path}`, window.location.href).href;
  const rootUrl = new URL(`/${path}`, window.location.origin).href;
  if (relUrl === rootUrl) return [rootUrl];
  return window.location.pathname.includes('/content/') ? [rootUrl, relUrl] : [relUrl, rootUrl];
}

function parseApiEstimate(
  raw: Record<string, unknown>,
  fallback: MissionEstimate,
): MissionEstimate {
  const num = (v: unknown): number | null =>
    typeof v === 'number' && Number.isFinite(v) ? v : null;

  const tileCount =
    num(raw.tile_count) ??
    num(raw.total_tiles) ??
    num(raw.tiles) ??
    fallback.tileCount;

  const areaKm2 =
    num(raw.area_km2) ??
    num(raw.aoi_area_km2) ??
    fallback.areaKm2;

  const mb = num(raw.estimated_mb) ?? num(raw.size_mb);
  const estimatedBytes =
    num(raw.estimated_zip_bytes) ??
    num(raw.estimated_bytes) ??
    num(raw.total_bytes) ??
    num(raw.estimated_size_bytes) ??
    num(raw.size_bytes) ??
    (mb !== null ? Math.round(mb * 1024 * 1024) : null) ??
    fallback.estimatedBytes;

  const minZoom = num(raw.min_zoom) ?? fallback.minZoom;
  const maxZoom = num(raw.max_zoom) ?? fallback.maxZoom;
  const buildSec = num(raw.estimated_build_seconds);

  return {
    source: 'api',
    areaKm2,
    tileCount,
    minZoom,
    maxZoom,
    estimatedBytes,
    zimBytes: num(raw.estimated_zim_bytes) ?? num(raw.zim_bytes) ?? fallback.zimBytes,
    mbtilesBytes:
      num(raw.estimated_mbtiles_bytes) ?? num(raw.mbtiles_bytes) ?? fallback.mbtilesBytes,
    kmlBytes: num(raw.estimated_kml_bytes) ?? num(raw.kml_bytes) ?? fallback.kmlBytes,
    note:
      typeof raw.note === 'string'
        ? raw.note
        : buildSec !== null
          ? `Live Slicer API (~${buildSec.toFixed(1)}s)`
          : 'Live Mission Slicer API',
  };
}

function extractFilenameFromHeader(header: string | null): string | null {
  if (!header) return null;
  const match = /filename\*?=(?:UTF-8'')?"?([^";\n]+)"?/i.exec(header);
  return match ? match[1].trim() : null;
}

export class MissionSlicerController {
  private readonly map: maplibregl.Map;
  private datasetBounds: BBox4;
  private selectionBounds?: BBox4;
  private defaultBounds: BBox4;
  private defaultName: string;
  private resetBtnLabel: string;
  private readonly getReliefParams: () => TerrainReliefParams;
  private readonly getSelectedLayers?: () => string[] | undefined;
  private readonly getSelectedArchives?: () => string[] | undefined;
  private readonly onDrawingStart?: () => void;
  private readonly bullseye = new BullseyeController();

  private activeRing: LngLatTuple[];
  private aoiLabel: string;
  private drawingActive = false;
  private bullseyeDropRole: PaceRole | null = null;
  private draftPoints: LngLatTuple[] = [];
  private cursorPoint: LngLatTuple | null = null;
  private drawerOpen = false;
  private layersInitialized = false;
  private estimateReqSeq = 0;

  // DOM Elements
  private readonly drawerEl: HTMLElement;
  private readonly btnOpenEl: HTMLButtonElement;
  private readonly btnCloseEl: HTMLButtonElement;
  private readonly apiPillEl: HTMLElement;
  private readonly inputNameEl: HTMLInputElement;
  private readonly aoiSummaryEl: HTMLElement;
  private readonly btnUseViewEl: HTMLButtonElement;
  private readonly btnDrawEl: HTMLButtonElement;
  private readonly btnResetEl: HTMLButtonElement;
  private readonly chkZimEl: HTMLInputElement;
  private readonly chkMbtilesEl: HTMLInputElement;
  private readonly chkKmlEl: HTMLInputElement;
  private readonly chkBundleViewerEl: HTMLInputElement | null;
  private readonly chkAlertsEl: HTMLInputElement | null;
  private readonly bullseyeMountEl: HTMLElement | null;
  private readonly renderReadoutEl: HTMLElement;
  private readonly estAreaEl: HTMLElement;
  private readonly estTilesEl: HTMLElement;
  private readonly estSizeEl: HTMLElement;
  private readonly estSourceEl: HTMLElement;
  private readonly btnEstimateEl: HTMLButtonElement;
  private readonly statusEl: HTMLElement;
  private readonly progressWrapEl: HTMLElement;
  private readonly progressBarEl: HTMLElement;
  private readonly btnSliceEl: HTMLButtonElement;
  private readonly btnPublishMeshEl: HTMLButtonElement | null;
  private readonly btnQrEl: HTMLButtonElement | null;
  private readonly qrPanelEl: HTMLElement | null;
  private readonly qrBudgetEl: HTMLElement | null;
  private readonly btnCopyUriEl: HTMLButtonElement | null;
  private readonly qrSvgEl: HTMLElement | null;
  private readonly qrUriEl: HTMLElement | null;
  private readonly chkStockQrEl: HTMLInputElement | null;
  private readonly stockQrWrapEl: HTMLElement | null;
  private readonly inputWifiSsidEl: HTMLInputElement | null;
  private readonly inputWifiPassEl: HTMLInputElement | null;
  private readonly wifiQrSvgEl: HTMLElement | null;
  private readonly dropQrWrapEl: HTMLElement | null;
  private readonly dropQrSvgEl: HTMLElement | null;
  private readonly dropQrUrlEl: HTMLElement | null;
  private lastQrUri = '';
  private lastDropUrl: string | null = null;
  private storeUiLoaded = false;
  private copyResetTimer: number | null = null;
  private garminProfileEl: HTMLSelectElement | null = null;
  private garminModeEl: HTMLSelectElement | null = null;
  private garminDrawOrderEl: HTMLInputElement | null = null;
  private garminDrawOrderValEl: HTMLElement | null = null;
  private garminBudgetEl: HTMLElement | null = null;
  private garminStatusEl: HTMLElement | null = null;
  private garminExportBtnEl: HTMLButtonElement | null = null;

  constructor(opts: MissionSlicerOptions) {
    this.map = opts.map;
    this.datasetBounds = opts.datasetBounds;
    this.selectionBounds = opts.selectionBounds;
    this.getReliefParams = opts.getReliefParams;
    this.getSelectedLayers = opts.getSelectedLayers;
    this.getSelectedArchives = opts.getSelectedArchives;
    this.onDrawingStart = opts.onDrawingStart;

    this.defaultBounds = this.resolveDefaultBounds(opts.defaultMissionBbox);
    this.defaultName = opts.defaultMissionName?.trim() || EL_CAPITAN_SECTOR_NAME;
    this.resetBtnLabel =
      this.defaultName === EL_CAPITAN_SECTOR_NAME ? 'Reset El Cap' : 'Reset Sector';
    this.activeRing = boundsToRing(this.defaultBounds);
    this.aoiLabel = this.defaultName;

    this.drawerEl = document.getElementById('mission-drawer')!;
    this.btnOpenEl = document.getElementById('btn-mission-pack') as HTMLButtonElement;
    this.btnCloseEl = document.getElementById('btn-mission-close') as HTMLButtonElement;
    this.apiPillEl = document.getElementById('mission-api-pill')!;
    this.inputNameEl = document.getElementById('input-mission-name') as HTMLInputElement;
    this.aoiSummaryEl = document.getElementById('mission-aoi-summary')!;
    this.btnUseViewEl = document.getElementById('btn-mission-use-view') as HTMLButtonElement;
    this.btnDrawEl = document.getElementById('btn-mission-draw') as HTMLButtonElement;
    this.btnResetEl = document.getElementById('btn-mission-reset') as HTMLButtonElement;
    this.chkZimEl = document.getElementById('chk-mission-zim') as HTMLInputElement;
    this.chkMbtilesEl = document.getElementById('chk-mission-mbtiles') as HTMLInputElement;
    this.chkKmlEl = document.getElementById('chk-mission-kml') as HTMLInputElement;
    this.chkBundleViewerEl = document.getElementById('chk-mission-bundle-viewer') as HTMLInputElement | null;
    this.chkAlertsEl = document.getElementById('chk-mission-alerts') as HTMLInputElement | null;
    this.bullseyeMountEl = document.getElementById('mission-bullseye-mount');
    this.renderReadoutEl = document.getElementById('mission-render-readout')!;
    this.estAreaEl = document.getElementById('mission-est-area')!;
    this.estTilesEl = document.getElementById('mission-est-tiles')!;
    this.estSizeEl = document.getElementById('mission-est-size')!;
    this.estSourceEl = document.getElementById('mission-est-source')!;
    this.btnEstimateEl = document.getElementById('btn-mission-estimate') as HTMLButtonElement;
    this.statusEl = document.getElementById('mission-status')!;
    this.progressWrapEl = document.getElementById('mission-progress-wrap')!;
    this.progressBarEl = document.getElementById('mission-progress-bar')!;
    this.btnSliceEl = document.getElementById('btn-mission-slice') as HTMLButtonElement;
    this.btnPublishMeshEl = document.getElementById('btn-mission-publish-mesh') as HTMLButtonElement | null;
    this.btnQrEl = document.getElementById('btn-mission-qr') as HTMLButtonElement | null;
    this.qrPanelEl = document.getElementById('mission-qr-panel');
    this.qrBudgetEl = document.getElementById('mission-qr-budget');
    this.btnCopyUriEl = document.getElementById('btn-mission-copy-uri') as HTMLButtonElement | null;
    this.qrSvgEl = document.getElementById('mission-qr-svg');
    this.qrUriEl = document.getElementById('mission-qr-uri');
    this.chkStockQrEl = document.getElementById('chk-mission-stock-qr') as HTMLInputElement | null;
    this.stockQrWrapEl = document.getElementById('mission-stock-qr-wrap');
    this.inputWifiSsidEl = document.getElementById('input-qr-wifi-ssid') as HTMLInputElement | null;
    this.inputWifiPassEl = document.getElementById('input-qr-wifi-pass') as HTMLInputElement | null;
    this.wifiQrSvgEl = document.getElementById('mission-wifi-qr-svg');
    this.dropQrWrapEl = document.getElementById('mission-drop-qr-wrap');
    this.dropQrSvgEl = document.getElementById('mission-drop-qr-svg');
    this.dropQrUrlEl = document.getElementById('mission-drop-qr-url');

    this.inputNameEl.value = this.defaultName;
    this.inputNameEl.placeholder = this.defaultName;
    this.btnResetEl.textContent = this.resetBtnLabel;
    this.statusEl.textContent = `Ready to slice ${this.defaultName} into a portable offline mission bundle.`;

    if (this.bullseyeMountEl) {
      this.bullseye.mount(this.bullseyeMountEl, {
        onChange: () => {
          if (this.bullseye.isEnabled()) {
            this.cancelDrawing();
          } else {
            this.bullseyeDropRole = null;
          }
          this.ensureMapLayers();
          this.syncMapGeoJson();
          this.updateAoiSummary();
          if (this.drawerOpen) {
            void this.refreshEstimate();
          }
        },
        onRequestMapDrop: (role) => {
          this.onDrawingStart?.();
          this.cancelDrawing();
          this.bullseyeDropRole = role;
          this.map.getCanvas().style.cursor = 'crosshair';
          this.statusEl.textContent = `Click on the map to place ${role.toUpperCase()} Bullseye pin.`;
        },
      });
    }

    this.mountGarminPanel();
    this.bindEvents();
    this.updateAoiSummary();
    this.syncRenderReadout();
  }

  public updateDatasetContext(next: {
    datasetBounds: BBox4;
    selectionBounds?: BBox4;
    defaultMissionBbox?: BBox4;
    defaultMissionName?: string;
  }): void {
    this.datasetBounds = next.datasetBounds;
    if ('selectionBounds' in next) {
      this.selectionBounds = next.selectionBounds;
    }
    this.defaultBounds = this.resolveDefaultBounds(next.defaultMissionBbox);
    this.defaultName = next.defaultMissionName?.trim() || EL_CAPITAN_SECTOR_NAME;
    this.resetBtnLabel =
      this.defaultName === EL_CAPITAN_SECTOR_NAME ? 'Reset El Cap' : 'Reset Sector';
    this.activeRing = boundsToRing(this.defaultBounds);
    this.aoiLabel = this.defaultName;
    this.inputNameEl.value = this.defaultName;
    this.inputNameEl.placeholder = this.defaultName;
    this.btnResetEl.textContent = this.resetBtnLabel;
    this.syncMapGeoJson();
    this.updateAoiSummary();
  }

  public setSelectionBounds(selectionBounds?: BBox4): void {
    this.selectionBounds = selectionBounds;
  }

  public getBullseye(): BullseyeController {
    return this.bullseye;
  }

  public buildCurrentPayload(): MissionSlicePayload {
    return this.buildPayload();
  }

  private resolveDefaultBounds(override?: BBox4): BBox4 {
    if (
      Array.isArray(override) &&
      override.length === 4 &&
      override.every((n) => typeof n === 'number' && Number.isFinite(n)) &&
      override[0] < override[2] &&
      override[1] < override[3]
    ) {
      return clampBoundsToDataset(override, this.datasetBounds);
    }
    const [dw, ds, de, dn] = this.datasetBounds;
    const overlapsElCap =
      dw <= EL_CAPITAN_SECTOR_BOUNDS[2] &&
      de >= EL_CAPITAN_SECTOR_BOUNDS[0] &&
      ds <= EL_CAPITAN_SECTOR_BOUNDS[3] &&
      dn >= EL_CAPITAN_SECTOR_BOUNDS[1];
    if (overlapsElCap) {
      return [...EL_CAPITAN_SECTOR_BOUNDS] as BBox4;
    }
    const padLon = (de - dw) * 0.3;
    const padLat = (dn - ds) * 0.3;
    return [dw + padLon, ds + padLat, de - padLon, dn - padLat];
  }

  public getDefaultBounds(): BBox4 {
    return [...this.defaultBounds] as BBox4;
  }

  public getDefaultName(): string {
    return this.defaultName;
  }

  public isDrawing(): boolean {
    return this.drawingActive || this.bullseyeDropRole !== null;
  }

  public isOpen(): boolean {
    return this.drawerOpen;
  }

  public cancelDrawing(): void {
    if (this.bullseyeDropRole !== null) {
      this.bullseyeDropRole = null;
      this.map.getCanvas().style.cursor = '';
    }
    if (!this.drawingActive) return;
    this.drawingActive = false;
    this.draftPoints = [];
    this.cursorPoint = null;
    this.btnDrawEl.textContent = 'Draw Polygon';
    this.btnDrawEl.classList.remove('active');
    this.btnResetEl.textContent = this.resetBtnLabel;
    this.map.getCanvas().style.cursor = '';
    this.map.doubleClickZoom.enable();
    this.syncMapGeoJson();
    this.updateAoiSummary();
  }

  public open(): void {
    this.drawerOpen = true;
    this.drawerEl.hidden = false;
    this.btnOpenEl.classList.add('active');
    this.ensureMapLayers();
    this.setLayersVisible(true);
    this.syncMapGeoJson();
    this.syncRenderReadout();
    this.loadStoreUi();
    void this.refreshEstimate();
  }

  private loadStoreUi(): void {
    (window as unknown as Record<string, unknown>).__nsMissionSlicer = {
      map: this.map,
      drawerEl: this.drawerEl,
      slicer: this,
    };
    if (this.storeUiLoaded || !/^https?:$/.test(window.location.protocol)) return;
    this.storeUiLoaded = true;
    const css = document.createElement('link');
    css.rel = 'stylesheet';
    css.href = '/api/catalog/store-ui.css';
    document.head.appendChild(css);
    const js = document.createElement('script');
    js.type = 'module';
    js.src = '/api/catalog/store-ui.js';
    document.head.appendChild(js);
  }

  public close(): void {
    this.cancelDrawing();
    this.drawerOpen = false;
    this.drawerEl.hidden = true;
    this.btnOpenEl.classList.remove('active');
    this.setLayersVisible(false);
  }

  public syncRenderReadout(): void {
    const p = this.getReliefParams();
    this.renderReadoutEl.textContent = `Mode: ${p.mode} · Sun ${p.sunAzimuthDeg}°/${p.sunElevationDeg}° · Exag ${p.exaggeration.toFixed(1)}×`;
  }

  public renderMissionQr(override?: {
    qrUri?: string;
    manifestRoot?: string;
    dropUrl?: string;
    qrMode?: 'inline' | 'manifest';
  }): { uri: string; svgPresent: boolean; mode: 'inline' | 'manifest'; bytes: number } {
    if (!this.drawerOpen) {
      this.open();
    }
    const bullseyeEnabled = this.bullseye.isEnabled();
    const compactPins = bullseyeEnabled ? this.bullseye.getCompactPacePins() : [];
    const bbox =
      (bullseyeEnabled ? this.bullseye.getUnionBounds() : null) ?? getRingBBox(this.activeRing);
    const layers: string[] = ['lidar'];
    if (this.chkMbtilesEl.checked) layers.push('mbtiles');
    if (this.chkZimEl.checked) layers.push('zim');
    if (this.chkKmlEl.checked) layers.push('kml');
    const originFallback =
      typeof window !== 'undefined' &&
      (window.location.protocol === 'http:' || window.location.protocol === 'https:')
        ? new URL('./', window.location.href).href
        : undefined;
    const uri =
      override?.qrUri && override.qrUri.trim()
        ? override.qrUri.trim()
        : encodeMissionQrUri({
            n: this.inputNameEl.value.trim() || this.defaultName,
            b: bbox,
            l: layers,
            z: 15,
            ...(override?.manifestRoot ? { m: override.manifestRoot } : {}),
            ...(compactPins.length > 0 ? { p: compactPins } : {}),
            s: originFallback && originFallback.length <= 96 ? originFallback : undefined,
          });
    const bytes = new TextEncoder().encode(uri).length;
    const mode: 'inline' | 'manifest' =
      override?.qrMode === 'manifest' ||
      Boolean(override?.manifestRoot) ||
      bytes > INLINE_QR_PIVOT_BYTES
        ? 'manifest'
        : 'inline';

    this.lastQrUri = uri;
    if (override?.dropUrl) {
      this.lastDropUrl = override.dropUrl;
    } else if (
      !this.lastDropUrl &&
      typeof window !== 'undefined' &&
      (window.location.protocol === 'http:' || window.location.protocol === 'https:')
    ) {
      this.lastDropUrl = new URL('/drop', window.location.origin).href;
    }

    if (this.qrBudgetEl) {
      const modeLabel = mode === 'manifest' ? 'Manifest' : 'Inline';
      this.qrBudgetEl.textContent = `${modeLabel} · ${bytes} / ${MAX_QR_URI_BYTES} B`;
      this.qrBudgetEl.classList.toggle('manifest', mode === 'manifest');
      this.qrBudgetEl.classList.toggle('over-budget', bytes > MAX_QR_URI_BYTES);
    }
    if (this.qrSvgEl) {
      this.qrSvgEl.innerHTML = encodeQrSvg(uri, 176);
    }
    if (this.qrUriEl) {
      this.qrUriEl.textContent = uri;
    }
    if (this.qrPanelEl) {
      this.qrPanelEl.hidden = false;
    }
    this.renderStockCameraFallback();
    return {
      uri,
      svgPresent: Boolean(this.qrSvgEl?.querySelector('svg')),
      mode,
      bytes,
    };
  }

  private renderStockCameraFallback(): void {
    const showStock = Boolean(this.chkStockQrEl?.checked);
    if (this.stockQrWrapEl) {
      this.stockQrWrapEl.hidden = !showStock;
    }
    if (!showStock) return;
    this.renderWifiBootstrapQr();
    this.renderDropUrlQr();
  }

  private renderWifiBootstrapQr(): void {
    if (!this.wifiQrSvgEl) return;
    const ssid = this.inputWifiSsidEl?.value.trim() ?? '';
    if (!ssid) {
      this.wifiQrSvgEl.hidden = true;
      this.wifiQrSvgEl.innerHTML = '';
      return;
    }
    const pass = this.inputWifiPassEl?.value ?? '';
    const wifiStr = formatWifiQrString(ssid, pass, pass ? 'WPA2' : 'nopass');
    this.wifiQrSvgEl.innerHTML = encodeQrSvg(wifiStr, 136);
    this.wifiQrSvgEl.hidden = false;
  }

  private renderDropUrlQr(): void {
    if (!this.dropQrWrapEl || !this.dropQrSvgEl || !this.dropQrUrlEl) return;
    const url = this.lastDropUrl?.trim() ?? '';
    if (!url) {
      this.dropQrWrapEl.hidden = true;
      this.dropQrSvgEl.innerHTML = '';
      this.dropQrUrlEl.textContent = '';
      return;
    }
    this.dropQrSvgEl.innerHTML = encodeQrSvg(url, 136);
    this.dropQrUrlEl.textContent = url;
    this.dropQrWrapEl.hidden = false;
  }

  private async copyMissionUri(): Promise<void> {
    if (!this.lastQrUri) {
      this.renderMissionQr();
    }
    const text = this.lastQrUri;
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch {
      copied = false;
    }
    if (!copied) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        copied = document.execCommand('copy');
        document.body.removeChild(ta);
      } catch {
        copied = false;
      }
    }
    if (this.btnCopyUriEl) {
      if (this.copyResetTimer !== null) {
        window.clearTimeout(this.copyResetTimer);
      }
      this.btnCopyUriEl.textContent = copied ? 'Copied!' : 'Copy failed';
      this.copyResetTimer = window.setTimeout(() => {
        if (this.btnCopyUriEl) {
          this.btnCopyUriEl.textContent = 'Copy URI (SMS / Meshtastic)';
        }
        this.copyResetTimer = null;
      }, 1800);
    }
    this.statusEl.textContent = copied
      ? `Copied Mission QR URI (${new TextEncoder().encode(text).length} B) for SMS / Meshtastic.`
      : 'Clipboard unavailable; select and copy the URI text manually.';
  }

  public async publishToMesh(): Promise<void> {
    const payload = this.buildPayload();
    if (this.btnPublishMeshEl) {
      this.btnPublishMeshEl.disabled = true;
    }
    this.setProgress(true, 45, true);
    this.statusEl.textContent = `Publishing "${payload.mission_name}" manifest to local mesh...`;

    const urls = buildCandidateApiUrls('slice', '?publish_mesh=1');
    try {
      for (const url of urls) {
        try {
          const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          if (!resp.ok) continue;
          const ct = resp.headers.get('content-type') ?? '';
          if (!ct.includes('json')) continue;
          const data = (await resp.json()) as Record<string, unknown>;
          const manifestRoot =
            typeof data.manifest_root === 'string' && data.manifest_root.trim()
              ? data.manifest_root.trim()
              : undefined;
          const serverQrUri =
            typeof data.qr_uri === 'string' && data.qr_uri.trim()
              ? data.qr_uri.trim()
              : undefined;
          const dropUrl =
            typeof data.drop_url === 'string' && data.drop_url.trim()
              ? data.drop_url.trim()
              : typeof data.fallback_http_url === 'string' && data.fallback_http_url.trim()
                ? data.fallback_http_url.trim()
                : undefined;
          const qrMode =
            data.qr_mode === 'manifest' || data.qr_mode === 'inline'
              ? data.qr_mode
              : undefined;

          const res = this.renderMissionQr({
            qrUri: serverQrUri,
            manifestRoot,
            dropUrl,
            qrMode,
          });
          this.setProgress(true, 100, false);
          this.apiPillEl.textContent = 'API LIVE';
          this.apiPillEl.className = 'mission-pill live';
          const rootTag = manifestRoot ? ` · root ${manifestRoot.slice(0, 12)}…` : '';
          this.statusEl.textContent = `Published ${res.mode} Mission QR (${res.bytes} / ${MAX_QR_URI_BYTES} B)${rootTag}.`;
          return;
        } catch {
          // Try next candidate URL or fall back offline
        }
      }

      const fallback = this.renderMissionQr();
      this.setProgress(false);
      this.apiPillEl.textContent = 'LOCAL EST';
      this.apiPillEl.className = 'mission-pill offline';
      this.statusEl.textContent = `Offline preview: rendered local ${fallback.mode} Mission QR (${fallback.bytes} / ${MAX_QR_URI_BYTES} B). Mesh API unavailable.`;
    } finally {
      if (this.btnPublishMeshEl) {
        this.btnPublishMeshEl.disabled = false;
      }
    }
  }

  private bindEvents(): void {
    this.btnOpenEl.addEventListener('click', () => {
      if (this.drawerOpen) {
        this.close();
      } else {
        this.open();
      }
    });

    this.btnCloseEl.addEventListener('click', () => this.close());

    this.btnUseViewEl.addEventListener('click', () => {
      this.cancelDrawing();
      const b = this.map.getBounds();
      const viewBounds: BBox4 = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
      const clamped = clampBoundsToDataset(viewBounds, this.selectionBounds ?? this.datasetBounds);
      this.activeRing = boundsToRing(clamped);
      this.aoiLabel = 'Current Viewport';
      this.syncMapGeoJson();
      this.updateAoiSummary();
      this.statusEl.textContent = this.selectionBounds
        ? 'AOI updated from current map viewport (global basemap bounds).'
        : 'AOI updated from current map viewport (clamped to dataset bounds).';
      void this.refreshEstimate();
    });

    this.btnDrawEl.addEventListener('click', () => {
      if (!this.drawingActive) {
        this.startDrawing();
      } else {
        this.finishDrawing();
      }
    });

    this.btnResetEl.addEventListener('click', () => {
      if (this.drawingActive) {
        this.cancelDrawing();
        this.statusEl.textContent = 'Polygon drawing cancelled.';
        return;
      }
      this.activeRing = boundsToRing(this.defaultBounds);
      this.aoiLabel = this.defaultName;
      if (!this.inputNameEl.value.trim() || this.inputNameEl.value === 'Current Viewport') {
        this.inputNameEl.value = this.defaultName;
      }
      this.syncMapGeoJson();
      this.updateAoiSummary();
      this.statusEl.textContent = `AOI reset to ${this.defaultName}.`;
      void this.refreshEstimate();
    });

    const onIncludeChange = () => {
      void this.refreshEstimate();
    };
    this.chkZimEl.addEventListener('change', onIncludeChange);
    this.chkMbtilesEl.addEventListener('change', onIncludeChange);
    this.chkKmlEl.addEventListener('change', onIncludeChange);
    this.chkBundleViewerEl?.addEventListener('change', onIncludeChange);
    this.chkAlertsEl?.addEventListener('change', onIncludeChange);

    this.btnEstimateEl.addEventListener('click', () => {
      void this.refreshEstimate();
    });

    this.btnSliceEl.addEventListener('click', () => {
      void this.executeSlice();
    });

    this.btnQrEl?.addEventListener('click', () => {
      if (this.qrPanelEl && !this.qrPanelEl.hidden) {
        this.qrPanelEl.hidden = true;
      } else {
        this.renderMissionQr();
      }
    });

    this.btnPublishMeshEl?.addEventListener('click', () => {
      void this.publishToMesh();
    });

    this.btnCopyUriEl?.addEventListener('click', () => {
      void this.copyMissionUri();
    });

    this.chkStockQrEl?.addEventListener('change', () => {
      this.renderStockCameraFallback();
    });

    const updateWifiQr = () => this.renderWifiBootstrapQr();
    this.inputWifiSsidEl?.addEventListener('input', updateWifiQr);
    this.inputWifiPassEl?.addEventListener('input', updateWifiQr);

    // Map drawing listeners (strictly no-op unless drawingActive or bullseyeDropRole)
    this.map.on('click', (e) => {
      if (this.bullseyeDropRole !== null) {
        const role = this.bullseyeDropRole;
        this.bullseyeDropRole = null;
        this.map.getCanvas().style.cursor = '';
        this.bullseye.addPin(e.lngLat.lng, e.lngLat.lat, role);
        this.statusEl.textContent = `Placed ${role.toUpperCase()} Bullseye pin.`;
        return;
      }
      if (!this.drawingActive) return;
      const pt: LngLatTuple = [e.lngLat.lng, e.lngLat.lat];
      const prev = this.draftPoints[this.draftPoints.length - 1];
      if (prev) {
        const dLon = Math.abs(pt[0] - prev[0]);
        const dLat = Math.abs(pt[1] - prev[1]);
        if (dLon < 1e-6 && dLat < 1e-6) {
          return;
        }
      }
      this.draftPoints.push(pt);
      this.btnDrawEl.textContent =
        this.draftPoints.length >= 3
          ? `Finish Polygon (${this.draftPoints.length} pts)`
          : `Drawing (${this.draftPoints.length}/3+ pts)`;
      this.statusEl.textContent =
        this.draftPoints.length >= 3
          ? `${this.draftPoints.length} vertices placed. Click "Finish Polygon" or double-click to close.`
          : `Placed point ${this.draftPoints.length}. Click at least ${3 - this.draftPoints.length} more point(s).`;
      this.syncMapGeoJson();
    });

    this.map.on('mousemove', (e) => {
      if (!this.drawingActive || this.draftPoints.length === 0) return;
      this.cursorPoint = [e.lngLat.lng, e.lngLat.lat];
      this.syncMapGeoJson();
    });

    this.map.on('dblclick', (e) => {
      if (!this.drawingActive) return;
      e.preventDefault();
      if (this.draftPoints.length >= 3) {
        this.finishDrawing();
      }
    });

    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.drawingActive) {
        this.cancelDrawing();
        this.statusEl.textContent = 'Polygon drawing cancelled.';
      }
    });
  }

  private startDrawing(): void {
    if (this.onDrawingStart) {
      this.onDrawingStart();
    }
    this.ensureMapLayers();
    this.setLayersVisible(true);
    this.drawingActive = true;
    this.draftPoints = [];
    this.cursorPoint = null;
    this.btnDrawEl.textContent = 'Drawing (0/3+ pts)';
    this.btnDrawEl.classList.add('active');
    this.btnResetEl.textContent = 'Cancel Draw';
    this.map.getCanvas().style.cursor = 'crosshair';
    this.map.doubleClickZoom.disable();
    this.statusEl.textContent =
      'Click 3+ points on the map to define your AOI, then click "Finish Polygon" or double-click.';
    this.syncMapGeoJson();
  }

  private finishDrawing(): void {
    if (!this.drawingActive) return;
    if (this.draftPoints.length < 3) {
      this.statusEl.textContent = 'Place at least 3 points before closing the polygon.';
      return;
    }
    this.activeRing = ensureClosedRing(this.draftPoints);
    this.aoiLabel = `Custom Polygon (${this.draftPoints.length} pts)`;
    this.drawingActive = false;
    this.draftPoints = [];
    this.cursorPoint = null;
    this.btnDrawEl.textContent = 'Draw Polygon';
    this.btnDrawEl.classList.remove('active');
    this.btnResetEl.textContent = this.resetBtnLabel;
    this.map.getCanvas().style.cursor = '';
    this.map.doubleClickZoom.enable();
    this.syncMapGeoJson();
    this.updateAoiSummary();
    this.statusEl.textContent = 'Custom AOI polygon closed and active.';
    void this.refreshEstimate();
  }

  private ensureMapLayers(): void {
    if (this.layersInitialized) return;
    const attach = () => {
      if (this.layersInitialized) return;
      if (!this.map.getSource(AOI_SOURCE_ID)) {
        this.map.addSource(AOI_SOURCE_ID, {
          type: 'geojson',
          data: { type: 'FeatureCollection', features: [] },
        });
      }
      if (!this.map.getLayer(AOI_FILL_LAYER_ID)) {
        this.map.addLayer({
          id: AOI_FILL_LAYER_ID,
          type: 'fill',
          source: AOI_SOURCE_ID,
          filter: ['==', ['geometry-type'], 'Polygon'],
          paint: {
            'fill-color': TERRACOTTA,
            'fill-opacity': 0.18,
          },
        });
      }
      if (!this.map.getLayer(AOI_OUTLINE_LAYER_ID)) {
        this.map.addLayer({
          id: AOI_OUTLINE_LAYER_ID,
          type: 'line',
          source: AOI_SOURCE_ID,
          filter: ['==', ['geometry-type'], 'Polygon'],
          paint: {
            'line-color': TERRACOTTA,
            'line-width': 2.5,
          },
        });
      }
      if (!this.map.getLayer(AOI_DRAFT_LAYER_ID)) {
        this.map.addLayer({
          id: AOI_DRAFT_LAYER_ID,
          type: 'line',
          source: AOI_SOURCE_ID,
          filter: ['==', ['geometry-type'], 'LineString'],
          paint: {
            'line-color': TERRACOTTA_HOVER,
            'line-width': 2,
            'line-dasharray': [2, 2],
          },
        });
      }
      if (!this.map.getLayer(AOI_VERTICES_LAYER_ID)) {
        this.map.addLayer({
          id: AOI_VERTICES_LAYER_ID,
          type: 'circle',
          source: AOI_SOURCE_ID,
          filter: ['==', ['geometry-type'], 'Point'],
          paint: {
            'circle-radius': 5,
            'circle-color': TERRACOTTA,
            'circle-stroke-color': TERRACOTTA_INK,
            'circle-stroke-width': 1.5,
          },
        });
      }
      if (!this.map.getSource(BULLSEYE_SOURCE_ID)) {
        this.map.addSource(BULLSEYE_SOURCE_ID, {
          type: 'geojson',
          data: { type: 'FeatureCollection', features: [] },
        });
      }
      if (!this.map.getLayer(BULLSEYE_FILL_LAYER_ID)) {
        this.map.addLayer({
          id: BULLSEYE_FILL_LAYER_ID,
          type: 'fill',
          source: BULLSEYE_SOURCE_ID,
          filter: ['==', ['geometry-type'], 'Polygon'],
          paint: { 'fill-color': '#38bdf8', 'fill-opacity': 0.08 },
        });
      }
      if (!this.map.getLayer(BULLSEYE_LINE_LAYER_ID)) {
        this.map.addLayer({
          id: BULLSEYE_LINE_LAYER_ID,
          type: 'line',
          source: BULLSEYE_SOURCE_ID,
          filter: ['==', ['geometry-type'], 'Polygon'],
          paint: { 'line-color': '#38bdf8', 'line-width': 1.8, 'line-dasharray': [3, 2] },
        });
      }
      if (!this.map.getLayer(BULLSEYE_PIN_LAYER_ID)) {
        this.map.addLayer({
          id: BULLSEYE_PIN_LAYER_ID,
          type: 'circle',
          source: BULLSEYE_SOURCE_ID,
          filter: ['==', ['geometry-type'], 'Point'],
          paint: {
            'circle-radius': 6,
            'circle-color': '#38bdf8',
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 2,
          },
        });
      }
      this.layersInitialized = true;
      this.setLayersVisible(this.drawerOpen);
      this.syncMapGeoJson();
    };

    if (this.map.isStyleLoaded()) {
      attach();
    } else {
      this.map.once('load', attach);
    }
  }

  private setLayersVisible(visible: boolean): void {
    if (!this.layersInitialized) return;
    const vis = visible ? 'visible' : 'none';
    const bullseyeVis = visible && this.bullseye.isEnabled() ? 'visible' : 'none';
    for (const layerId of [
      AOI_FILL_LAYER_ID,
      AOI_OUTLINE_LAYER_ID,
      AOI_DRAFT_LAYER_ID,
      AOI_VERTICES_LAYER_ID,
    ]) {
      if (this.map.getLayer(layerId)) {
        this.map.setLayoutProperty(layerId, 'visibility', this.bullseye.isEnabled() ? 'none' : vis);
      }
    }
    for (const layerId of [BULLSEYE_FILL_LAYER_ID, BULLSEYE_LINE_LAYER_ID, BULLSEYE_PIN_LAYER_ID]) {
      if (this.map.getLayer(layerId)) {
        this.map.setLayoutProperty(layerId, 'visibility', bullseyeVis);
      }
    }
  }

  private syncMapGeoJson(): void {
    if (!this.layersInitialized) return;
    const bSrc = this.map.getSource(BULLSEYE_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    bSrc?.setData(this.bullseye.buildOverlayGeoJson());
    this.setLayersVisible(this.drawerOpen);

    const src = this.map.getSource(AOI_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (!src) return;

    const features: GeoJSON.Feature[] = [];

    if (this.drawingActive) {
      for (const pt of this.draftPoints) {
        features.push({
          type: 'Feature',
          properties: { kind: 'vertex' },
          geometry: { type: 'Point', coordinates: pt },
        });
      }
      const lineCoords = [...this.draftPoints];
      if (this.cursorPoint && lineCoords.length > 0) {
        lineCoords.push(this.cursorPoint);
      }
      if (lineCoords.length >= 2) {
        if (this.draftPoints.length >= 3) {
          features.push({
            type: 'Feature',
            properties: { kind: 'draft-preview' },
            geometry: {
              type: 'Polygon',
              coordinates: [ensureClosedRing(this.draftPoints)],
            },
          });
        }
        features.push({
          type: 'Feature',
          properties: { kind: 'draft-line' },
          geometry: { type: 'LineString', coordinates: lineCoords },
        });
      }
    } else if (this.activeRing.length >= 4) {
      features.push({
        type: 'Feature',
        properties: { kind: 'aoi' },
        geometry: {
          type: 'Polygon',
          coordinates: [this.activeRing],
        },
      });
      for (let i = 0; i < this.activeRing.length - 1; i++) {
        features.push({
          type: 'Feature',
          properties: { kind: 'vertex' },
          geometry: { type: 'Point', coordinates: this.activeRing[i] },
        });
      }
    }

    src.setData({ type: 'FeatureCollection', features });
  }

  private updateAoiSummary(): void {
    if (this.bullseye.isEnabled()) {
      const b = this.bullseye.estimateLocalBudget();
      this.aoiSummaryEl.textContent = `PACE Bullseye · ${b.pinCount} pin(s) · rings [${b.activeRingsMi.join('/')} mi]`;
      return;
    }
    const bbox = getRingBBox(this.activeRing);
    const vertexCount = Math.max(0, this.activeRing.length - 1);
    this.aoiSummaryEl.textContent = `${this.aoiLabel} · ${vertexCount} pts · [${bbox.map((v) => v.toFixed(3)).join(', ')}]`;
    this.updateGarminBadge();
  }

  private getGarminBbox(): BBox4 {
    return (this.bullseye.isEnabled() ? this.bullseye.getUnionBounds() : null) ?? getRingBBox(this.activeRing);
  }

  private mountGarminPanel(): void {
    if (document.getElementById('mission-garmin-panel')) return;
    const panel = document.createElement('div');
    panel.id = 'mission-garmin-panel';
    panel.className = 'mission-estimate-box';
    panel.setAttribute('data-testid', 'mission-garmin-panel');
    panel.innerHTML =
      `<div class="mission-est-foot" style="padding-top:0;border-top:none;flex-wrap:wrap;gap:4px">` +
      `<strong class="group-label" style="margin:0;white-space:nowrap">Garmin Watch Export (.kmz)</strong>` +
      `<span id="garmin-budget-badge" data-testid="garmin-budget-badge" class="mission-pill" style="white-space:nowrap;flex-shrink:0">--</span>` +
      `</div>` +
      `<div class="btn-grid">` +
      `<select id="select-garmin-profile" data-testid="select-garmin-profile" class="field-select compact" aria-label="Garmin device profile">` +
      `<option value="watch">Watch (100 tiles)</option>` +
      `<option value="handheld">Handheld (500 tiles)</option>` +
      `</select>` +
      `<select id="select-garmin-mode" data-testid="select-garmin-mode" class="field-select compact" aria-label="Garmin map mode">` +
      `<option value="hillshade">Hillshade</option>` +
      `<option value="slope">Slope</option>` +
      `<option value="imagery">Satellite</option>` +
      `</select>` +
      `</div>` +
      `<div class="slider-row">` +
      `<label for="input-garmin-draw-order">DrawOrder <span id="val-garmin-draw-order">${GARMIN_DEFAULT_DRAW_ORDER}</span></label>` +
      `<input id="input-garmin-draw-order" data-testid="input-garmin-draw-order" type="range" min="0" max="100" step="1" value="${GARMIN_DEFAULT_DRAW_ORDER}" />` +
      `</div>` +
      `<button type="button" id="btn-garmin-export-kmz" data-testid="btn-garmin-export-kmz" class="tool-btn accent full-width">Export Garmin .kmz</button>` +
      `<div id="garmin-export-status" data-testid="garmin-export-status" class="status-hint">USB: copy .kmz to <code>${GARMIN_TARGET_FOLDER}</code>. BLE: .gpx syncs via Garmin Explore (maps require USB).</div>`;

    if (this.qrPanelEl && this.qrPanelEl.parentElement === this.drawerEl) {
      this.drawerEl.insertBefore(panel, this.qrPanelEl);
    } else {
      this.drawerEl.appendChild(panel);
    }

    this.garminProfileEl = panel.querySelector('#select-garmin-profile');
    this.garminModeEl = panel.querySelector('#select-garmin-mode');
    this.garminDrawOrderEl = panel.querySelector('#input-garmin-draw-order');
    this.garminDrawOrderValEl = panel.querySelector('#val-garmin-draw-order');
    this.garminBudgetEl = panel.querySelector('#garmin-budget-badge');
    this.garminStatusEl = panel.querySelector('#garmin-export-status');
    this.garminExportBtnEl = panel.querySelector('#btn-garmin-export-kmz');

    const onCfg = () => this.updateGarminBadge();
    this.garminProfileEl?.addEventListener('change', onCfg);
    this.garminModeEl?.addEventListener('change', onCfg);
    this.garminDrawOrderEl?.addEventListener('input', () => {
      if (this.garminDrawOrderValEl && this.garminDrawOrderEl) {
        this.garminDrawOrderValEl.textContent = String(clampDrawOrder(Number(this.garminDrawOrderEl.value)));
      }
      this.updateGarminBadge();
    });
    this.garminExportBtnEl?.addEventListener('click', () => void this.exportGarminKmz());
    this.updateGarminBadge();
  }

  private updateGarminBadge(): void {
    if (!this.garminBudgetEl) return;
    const profile = (this.garminProfileEl?.value === 'handheld' ? 'handheld' : 'watch') as GarminProfile;
    const mode = (this.garminModeEl?.value || 'hillshade') as GarminMode;
    const drawOrder = clampDrawOrder(Number(this.garminDrawOrderEl?.value ?? GARMIN_DEFAULT_DRAW_ORDER));
    const est = estimateGarminKmz(this.getGarminBbox(), profile, mode, drawOrder);
    this.garminBudgetEl.textContent = `${est.tileCount}/${est.maxTiles} · z${est.effectiveZoom} · ~${formatBytes(est.estimatedBytes)}`;
    this.garminBudgetEl.className = `mission-pill ${est.fitsDevice ? 'live' : 'offline'}`;
  }

  private async exportGarminKmz(): Promise<void> {
    const profile = (this.garminProfileEl?.value === 'handheld' ? 'handheld' : 'watch') as GarminProfile;
    const mode = (this.garminModeEl?.value || 'hillshade') as GarminMode;
    const drawOrder = clampDrawOrder(Number(this.garminDrawOrderEl?.value ?? GARMIN_DEFAULT_DRAW_ORDER));
    const name = this.inputNameEl.value.trim() || this.defaultName;
    const bbox = this.getGarminBbox();
    const payload = {
      name,
      mission_name: name,
      bbox,
      profile,
      mode,
      draw_order: drawOrder,
    };

    if (this.garminExportBtnEl) this.garminExportBtnEl.disabled = true;
    if (this.garminStatusEl) {
      this.garminStatusEl.textContent = `Building ${profile} .kmz (${mode}, drawOrder ${drawOrder})...`;
    }

    const dl = (blob: Blob, filename: string) => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    };

    try {
      for (const url of buildCandidateApiUrls('garmin-kmz')) {
        try {
          const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          if (!resp.ok) continue;
          const blob = await resp.blob();
          const fname =
            extractFilenameFromHeader(resp.headers.get('content-disposition')) ||
            `nosignal_garmin_${slugifyMissionName(name)}_${profile}.kmz`;
          dl(blob, fname);
          const hdrTiles = resp.headers.get('x-nosignal-garmin-tiles') ?? '?';
          const hdrZoom = resp.headers.get('x-nosignal-garmin-zoom') ?? '?';
          if (this.garminStatusEl) {
            this.garminStatusEl.textContent = `Exported ${fname} (${hdrTiles} tiles, z${hdrZoom}, ${formatBytes(blob.size)}). Copy via USB to ${GARMIN_TARGET_FOLDER}`;
          }
          return;
        } catch {
          // Try next endpoint or client-side fallback
        }
      }

      if (mode === 'imagery') {
        if (this.garminStatusEl) {
          this.garminStatusEl.textContent = `Satellite .kmz requires live Slicer API (or switch to Hillshade/Slope for offline export). USB: ${GARMIN_TARGET_FOLDER}`;
        }
        return;
      }

      const rp = this.getReliefParams();
      const reliefParams: TerrainReliefParams = {
        ...rp,
        mode: mode === 'slope' ? 'slope_grade' : 'lidar_mono',
      };
      const result = await exportGarminKmzFromTileRenderer({
        name,
        bbox,
        profile,
        mode,
        drawOrder,
        renderTilePng: (z, x, y) => renderStyledReliefTilePng(z, x, y, reliefParams),
      });
      dl(
        new Blob([result.bytes.slice()], { type: 'application/vnd.google-earth.kmz' }),
        result.filename,
      );
      if (this.garminStatusEl) {
        this.garminStatusEl.textContent = `Client export ${result.filename} (${result.overlays} tiles, z${result.metadata.effectiveZoom}, ${formatBytes(result.bytes.byteLength)}). USB: ${GARMIN_TARGET_FOLDER}`;
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (this.garminStatusEl) {
        this.garminStatusEl.textContent = `Garmin export error: ${msg}. Copy .kmz via USB to ${GARMIN_TARGET_FOLDER}; .gpx syncs via Garmin Explore BLE.`;
      }
    } finally {
      if (this.garminExportBtnEl) this.garminExportBtnEl.disabled = false;
    }
  }

  private buildPayload(): MissionSlicePayload {
    const p = this.getReliefParams();
    const storeLayers = (window as unknown as { __nsStoreLayers?: string[] }).__nsStoreLayers;
    const layers = storeLayers && storeLayers.length > 0 ? storeLayers : this.getSelectedLayers?.();
    const archives = this.getSelectedArchives?.();
    const base: MissionSlicePayload = {
      mission_name: this.inputNameEl.value.trim() || this.defaultName,
      render_mode: p.mode,
      sun_azimuth: p.sunAzimuthDeg,
      sun_elevation: p.sunElevationDeg,
      exaggeration: p.exaggeration,
      include_zim: this.chkZimEl.checked,
      include_mbtiles: this.chkMbtilesEl.checked,
      include_kml: this.chkKmlEl.checked,
      bundle_viewer: this.chkBundleViewerEl ? this.chkBundleViewerEl.checked : true,
      include_alerts: this.chkAlertsEl ? this.chkAlertsEl.checked : false,
      ...(layers && layers.length > 0 ? { layers } : {}),
      ...(archives && archives.length > 0 ? { archives } : {}),
    };
    if (this.bullseye.isEnabled()) {
      return this.bullseye.buildRequestPayload(base as unknown as Record<string, unknown>) as unknown as MissionSlicePayload;
    }
    return {
      ...base,
      polygon: this.activeRing,
    };
  }

  private renderEstimate(est: MissionEstimate): void {
    this.estAreaEl.textContent = `${est.areaKm2.toFixed(2)} km²`;
    this.estTilesEl.textContent = `${est.tileCount.toLocaleString()} (z${est.minZoom}–${est.maxZoom})`;
    this.estSizeEl.textContent = formatBytes(est.estimatedBytes);
    this.estSourceEl.textContent =
      est.source === 'api'
        ? est.note ?? 'Live Slicer API'
        : est.note ?? 'Offline client estimate';

    this.apiPillEl.textContent = est.source === 'api' ? 'API LIVE' : 'LOCAL EST';
    this.apiPillEl.className = `mission-pill ${est.source === 'api' ? 'live' : 'offline'}`;
  }

  public async refreshEstimate(): Promise<MissionEstimate> {
    const seq = ++this.estimateReqSeq;
    const payload = this.buildPayload();
    this.syncRenderReadout();

    let localEst: MissionEstimate;
    if (this.bullseye.isEnabled()) {
      const b = this.bullseye.estimateLocalBudget();
      localEst = {
        source: 'local',
        areaKm2: b.pinCount * 12.5,
        tileCount: b.estimatedTiles,
        minZoom: 8,
        maxZoom: this.bullseye.isUhdTopup() ? 19 : 16,
        estimatedBytes: Math.round(b.estimatedMb * 1024 * 1024) + (payload.bundle_viewer ? 1_320_000 : 8_192),
        zimBytes: Math.round(b.estimatedMb * 1024 * 1024),
        mbtilesBytes: 0,
        kmlBytes: 4096,
        note: 'PACE Bullseye estimate',
      };
      if (b.pinCount === 0) {
        this.renderEstimate(localEst);
        return localEst;
      }
    } else {
      localEst = estimateMissionLocal(this.activeRing, this.selectionBounds ?? this.datasetBounds, {
        includeZim: payload.include_zim,
        includeMbtiles: payload.include_mbtiles,
        includeKml: payload.include_kml,
      });
    }

    this.apiPillEl.textContent = 'ESTIMATING...';
    this.apiPillEl.className = 'mission-pill';

    const urls = buildCandidateApiUrls('estimate');
    for (const url of urls) {
      try {
        const resp = await fetch(url, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!resp.ok) continue;
        const json = (await resp.json()) as Record<string, unknown>;
        if (seq !== this.estimateReqSeq) return localEst;
        const parsed = parseApiEstimate(json, localEst);
        this.renderEstimate(parsed);
        return parsed;
      } catch {
        // Fallback to next candidate URL or local client-side estimate
      }
    }

    if (seq === this.estimateReqSeq) {
      this.renderEstimate(localEst);
    }
    return localEst;
  }

  private setProgress(visible: boolean, pct = 0, indeterminate = false): void {
    this.progressWrapEl.hidden = !visible;
    this.progressBarEl.classList.toggle('indeterminate', indeterminate);
    this.progressBarEl.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  }

  private async executeSlice(): Promise<void> {
    const payload = this.buildPayload();
    if (this.bullseye.isEnabled() && (!payload.locations || payload.locations.length === 0)) {
      this.statusEl.textContent = 'Drop at least 1 PACE Bullseye pin before slicing.';
      return;
    }
    if (!payload.include_zim && !payload.include_mbtiles && !payload.include_kml) {
      this.statusEl.textContent = 'Select at least one output artifact (.zim, .mbtiles, or .kml).';
      return;
    }

    this.btnSliceEl.disabled = true;
    this.setProgress(true, 35, true);
    this.statusEl.textContent = `Slicing "${payload.mission_name}" on Mission Slicer API...`;

    const urls = buildCandidateApiUrls('slice');
    let lastError = 'Mission Slicer API is unavailable in static/offline preview.';

    try {
      for (const url of urls) {
        try {
          const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          if (!resp.ok) {
            const errBody = await resp.text().catch(() => '');
            lastError = `Slicer API returned HTTP ${resp.status}${errBody ? `: ${errBody.slice(0, 120)}` : ''}`;
            continue;
          }

          this.setProgress(true, 85, false);
          this.statusEl.textContent = 'Downloading mission pack archive...';
          const blob = await resp.blob();
          const defaultFilename = `terrazim_${slugifyMissionName(payload.mission_name)}_mission.zip`;
          const headerFilename = extractFilenameFromHeader(
            resp.headers.get('content-disposition'),
          );
          const filename = headerFilename || defaultFilename;

          const dlUrl = URL.createObjectURL(blob);
          const a = document.createElement('a');
          a.href = dlUrl;
          a.download = filename;
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
          setTimeout(() => URL.revokeObjectURL(dlUrl), 1500);

          this.setProgress(true, 100, false);
          this.apiPillEl.textContent = 'API LIVE';
          this.apiPillEl.className = 'mission-pill live';
          this.statusEl.textContent = `Downloaded ${filename} (${formatBytes(blob.size)}).`;
          return;
        } catch (err) {
          lastError = err instanceof Error ? err.message : String(err);
        }
      }

      this.setProgress(false);
      this.apiPillEl.textContent = 'LOCAL EST';
      this.apiPillEl.className = 'mission-pill offline';
      this.statusEl.textContent = `${lastError} Use "ATAK .mbtiles" for pure client-side offline export.`;
    } finally {
      this.btnSliceEl.disabled = false;
    }
  }
}
