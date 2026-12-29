import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import './ham_styles.css';

import { CatalogComposer } from '../catalog_composer';
import { computeWmm2025DeclinationDeg, formatDeclination } from '../mgrs_wmm';
import {
  buildTerrainDemUrl,
  buildTerrainReliefUrl,
  collectElevationPatchForBounds,
  getElevCache,
  registerTerrainArchives,
  registerTerrainProtocols,
  sampleElevationAndSlope,
  sampleElevationSync,
  setReliefThemeMode,
} from '../../protocol/terrain_relief_proto';
import { applyUiProfileTokens, getBuiltinUiProfile } from '../ui_profile';
import { resolveBoundedTrailsOverlay } from '../trails_bridge';
import { computeViewshedBitmap, type ViewshedMode } from '../viewshed_core';

import {
  byoChannelsToStations,
  buildAtakDataPackageZip,
  exportChirpCsv,
  exportStationsGpx,
  parseChirpCsv,
  parseRadioIdUserCsv,
} from './chirp_io';
import {
  AURORAL_OVAL_GEOJSON,
  buildSolarTerminatorGeoJson,
  computeGreatCirclePath,
} from './great_circle_greyline';
import { HamDataClient } from './ham_source_zim';
import {
  computeHorizonMask,
  exportGpredictHrz,
  exportHftaPro,
  getActiveNcdxfBeacon,
  predictTerrainClippedPasses,
  type HorizonSample,
} from './horizon_mask';
import {
  distanceToEdgesAndCorner,
  decodeMaidenhead,
  encodeMaidenhead,
  generateViewportGrid,
  type MaidenheadLength,
} from './maidenhead';
import { computeFoxhuntHeatmap, type FoxhuntBearing } from './rdf_foxhunt';
import { RfFresnel3dLayer } from './rf_fresnel_3d_layer';
import {
  analyzeReachableStations,
  BAND_PRESETS_MHZ,
  computeClutterLossDb,
  computeEpsteinPetersonDb,
  computeLinkBudget,
  haversineMeters,
  intersectDualSiteViewsheds,
  type HamStationRecord,
} from './rf_physics';
import { computeSotaActivationZone } from './sota_az';

const DEFAULT_CENTER: [number, number] = [-119.585, 37.738];
const DEFAULT_TARGET: [number, number] = [-119.5332, 37.7459];

const ISS_SAMPLE_TLE1 = '1 25544U 98067A   26352.50000000  .00016717  00000-0  10270-3 0  9995';
const ISS_SAMPLE_TLE2 = '2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537';

const SAMPLE_OFFLINE_STATIONS: HamStationRecord[] = [
  {
    id: 'rep:w6yose',
    callsign: 'W6YOS',
    name: 'Half Dome 2m Relay',
    kind: 'repeater',
    mode: 'FM',
    lat: 37.7459,
    lon: -119.5332,
    elevM: 2694,
    freqMhz: 146.88,
    offsetMhz: -0.6,
    toneCtcss: 103.5,
    source: 'hearham',
  },
  {
    id: 'wl:k6mar-10',
    callsign: 'K6MAR-10',
    name: 'Sentinel Ridge Winlink',
    kind: 'winlink_rms',
    mode: 'VARA_FM',
    lat: 37.7279,
    lon: -119.5728,
    elevM: 2475,
    freqMhz: 145.05,
    source: 'winlink',
  },
  {
    id: 'mt:fixed-elcap',
    callsign: 'ELCAP-RTR',
    name: 'El Capitan Meshtastic Router',
    kind: 'meshtastic_router',
    mode: 'LORA_915',
    lat: 37.7341,
    lon: -119.6377,
    elevM: 2307,
    freqMhz: 906.875,
    source: 'meshtastic_mqtt',
  },
];

function syntheticRidgeElev(lon: number, lat: number): number {
  const dx = (lon - DEFAULT_CENTER[0]) * 90000;
  const dy = (lat - DEFAULT_CENTER[1]) * 111000;
  return 1200 + 650 * Math.exp(-(dx * dx + dy * dy) / 2.2e7);
}

function makeSyntheticDemPatch(
  bounds: [number, number, number, number],
  width = 128,
  height = 128,
  peakElevM = 2400,
): Float32Array {
  const [minLon, minLat, maxLon, maxLat] = bounds;
  const cLon = (minLon + maxLon) * 0.5;
  const cLat = (minLat + maxLat) * 0.5;
  const mLat = 111_132.92;
  const mLon = Math.max(1000, 111_412.84 * Math.cos((cLat * Math.PI) / 180));
  const patch = new Float32Array(width * height);
  for (let y = 0; y < height; y++) {
    const lat = maxLat - (y / (height - 1)) * (maxLat - minLat);
    const dy = (lat - cLat) * mLat;
    for (let x = 0; x < width; x++) {
      const lon = minLon + (x / (width - 1)) * (maxLon - minLon);
      const dx = (lon - cLon) * mLon;
      patch[y * width + x] = 1800 + (peakElevM - 1800) * Math.exp(-(dx * dx + dy * dy) / (2 * 250 * 250));
    }
  }
  return patch;
}

function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function triggerDownload(filename: string, content: string | Uint8Array, mime: string): void {
  const blob =
    typeof content === 'string'
      ? new Blob([content], { type: mime })
      : new Blob([new Uint8Array(content)], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function parseTargetCoordInput(raw: string): [number, number] | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const pair = /^(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)$/.exec(trimmed);
  if (pair) {
    const lat = parseFloat(pair[1]);
    const lon = parseFloat(pair[2]);
    if (Number.isFinite(lat) && Number.isFinite(lon) && lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
      return [lon, lat];
    }
    return null;
  }
  try {
    const decoded = decodeMaidenhead(trimmed);
    return decoded.center;
  } catch {
    return null;
  }
}

function makeOverlayCanvas(width = 160, height = 160): HTMLCanvasElement {
  const cv = document.createElement('canvas');
  cv.width = width;
  cv.height = height;
  return cv;
}

function drawRgbaToCanvas(
  cv: HTMLCanvasElement,
  rgba: Uint8ClampedArray,
  width: number,
  height: number,
): boolean {
  try {
    if (cv.width !== width) cv.width = width;
    if (cv.height !== height) cv.height = height;
    const ctx = cv.getContext('2d');
    if (!ctx) return false;
    const img = new ImageData(new Uint8ClampedArray(rgba), width, height);
    ctx.putImageData(img, 0, 0);
    return true;
  } catch {
    return false;
  }
}

function bboxAreaHam(b?: [number, number, number, number]): number {
  if (!b) return Number.MAX_SAFE_INTEGER;
  return Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]);
}

function unionBoundsHam(
  list: Array<[number, number, number, number] | undefined>,
): [number, number, number, number] | null {
  let minW = Infinity;
  let minS = Infinity;
  let maxE = -Infinity;
  let maxN = -Infinity;
  for (const b of list) {
    if (!b || b.length !== 4) continue;
    if (b[0] < minW) minW = b[0];
    if (b[1] < minS) minS = b[1];
    if (b[2] > maxE) maxE = b[2];
    if (b[3] > maxN) maxN = b[3];
  }
  return Number.isFinite(minW) ? [minW, minS, maxE, maxN] : null;
}

function normalizeTileUrlHam(rawTpl: string, contentBase: string): string {
  const href = /^https?:\/\//i.test(rawTpl)
    ? rawTpl
    : new URL(rawTpl.replace(/^\/+/, ''), contentBase.endsWith('/') ? contentBase : `${contentBase}/`).href;
  return href
    .replace(/%7Bz%7D/gi, '{z}')
    .replace(/%7Bx%7D/gi, '{x}')
    .replace(/%7By%7D/gi, '{y}');
}

function resolveImageryTileTemplate(entry: {
  contentBase: string;
  sources?: Record<string, string | undefined>;
  mapConfig?: Record<string, unknown>;
}): string {
  const cfg = (entry.mapConfig ?? {}) as {
    tileTemplate?: string;
    sources?: Record<string, string | undefined>;
  };
  const candidate =
    entry.sources?.imagery ??
    cfg.sources?.imagery ??
    cfg.sources?.tiles ??
    cfg.tileTemplate ??
    'tiles/{z}/{x}/{y}.webp';
  return normalizeTileUrlHam(candidate, entry.contentBase);
}

function makeMarkerPillEl(label: string, variant: 'tx' | 'rx' | 'mid'): HTMLDivElement {
  const el = document.createElement('div');
  el.className = `ham-rf-marker-pill ${variant}`;
  el.textContent = label;
  return el;
}

async function bootstrapHamUi(): Promise<void> {
  const composer = new CatalogComposer(window.location.href);
  await composer.discover();
  const dataClient = new HamDataClient(composer);
  dataClient.addInMemoryStations(SAMPLE_OFFLINE_STATIONS);
  await dataClient.probeBackend();

  const clutterStatusEl = document.getElementById('ham-clutter-status');
  const syncClutterStatusBadge = (extra?: string) => {
    if (!clutterStatusEl) return;
    if (!dataClient.hasClutterPack()) {
      clutterStatusEl.textContent = extra ? `No Clutter ZIM (${extra})` : 'No Clutter ZIM';
    } else {
      const names = dataClient.getClutterEntries().map((e) => e.id).join(', ');
      clutterStatusEl.textContent = extra ? `${names} · ${extra}` : `Ready (${names})`;
    }
  };
  syncClutterStatusBadge();

  const primaryTerrain = composer.selectPrimaryTerrainArchive();
  const allTerrainEntries = [...composer.getEntriesByKind('terrazim')].sort((a, b) => {
    const aMax = Math.max(a.uhdLidarMaxZoom ?? 0, a.lidarMaxZoom ?? 0, a.baseMaxZoom ?? 0);
    const bMax = Math.max(b.uhdLidarMaxZoom ?? 0, b.lidarMaxZoom ?? 0, b.baseMaxZoom ?? 0);
    if (aMax !== bMax) return bMax - aMax;
    return bboxAreaHam(a.bounds) - bboxAreaHam(b.bounds);
  });
  const terrainUnionBounds =
    unionBoundsHam(allTerrainEntries.map((e) => e.bounds)) ??
    primaryTerrain?.bounds ??
    [-119.65, 37.7, -119.5, 37.78];
  const terrainMinZoom =
    allTerrainEntries.length > 0
      ? Math.min(...allTerrainEntries.map((e) => e.minZoom ?? 8))
      : primaryTerrain?.minZoom ?? 8;
  const terrainMaxZoom =
    allTerrainEntries.length > 0
      ? Math.max(...allTerrainEntries.map((e) => Math.max(e.lidarMaxZoom ?? 15, e.uhdLidarMaxZoom ?? 15, e.baseMaxZoom ?? 13)))
      : Math.max(primaryTerrain?.lidarMaxZoom ?? 15, primaryTerrain?.uhdLidarMaxZoom ?? 15, primaryTerrain?.baseMaxZoom ?? 13);

  if (allTerrainEntries.length > 0) {
    registerTerrainArchives(
      allTerrainEntries.map((e) => ({
        baseUrl: e.contentBase,
        bounds: e.bounds ?? terrainUnionBounds,
        lidarUrl: e.sources?.terrainLidar,
        compare30mUrl: e.sources?.terrainCompare30m,
        baseTerrainUrl: e.sources?.terrainBase,
        lidarMinZoom: e.lidarMinZoom ?? 14,
        lidarMaxZoom: e.lidarMaxZoom ?? 15,
        uhdBounds: e.uhdBounds,
        uhdBoxes: e.uhdBoxes,
        uhdLidarMaxZoom: e.uhdLidarMaxZoom,
        layerKind: e.layerType === 'terrain-uhd' || e.tier === 'terrain-uhd' ? 'terrain-uhd' : e.layerKind,
        baseMaxZoom: e.baseMaxZoom ?? 13,
        minZoom: e.minZoom ?? 8,
      })),
    );
  } else {
    registerTerrainProtocols({
      baseUrl: primaryTerrain?.baseUrl ?? window.location.href,
      bounds: primaryTerrain?.bounds ?? [-119.65, 37.7, -119.5, 37.78],
      lidarUrl: primaryTerrain?.sources?.terrainLidar,
      compare30mUrl: primaryTerrain?.sources?.terrainCompare30m,
      baseTerrainUrl: primaryTerrain?.sources?.terrainBase,
      lidarMinZoom: primaryTerrain?.lidarMinZoom,
      lidarMaxZoom: primaryTerrain?.lidarMaxZoom,
      uhdBounds: primaryTerrain?.uhdBounds,
      uhdBoxes: primaryTerrain?.uhdBoxes,
      uhdLidarMaxZoom: primaryTerrain?.uhdLidarMaxZoom,
      baseMaxZoom: primaryTerrain?.baseMaxZoom,
      minZoom: primaryTerrain?.minZoom,
    });
  }

  const urlParams = new URLSearchParams(window.location.search);
  const initialThemeParam = urlParams.get('theme');
  const initialTheme: 'red-light' | 'day' =
    initialThemeParam === 'red-light' || initialThemeParam === 'night' ? 'red-light' : 'day';

  const hamProfile = getBuiltinUiProfile('ham-field');
  if (hamProfile) {
    applyUiProfileTokens(hamProfile, {
      activeTheme: initialTheme,
      forceOled: initialTheme === 'red-light',
    });
  }
  document.body.dataset.theme = initialTheme;
  document.body.dataset.oledMode = String(initialTheme === 'red-light');
  document.body.dataset.disableBlur = String(initialTheme === 'red-light');
  setReliefThemeMode(initialTheme);

  let reliefVersion = 1;
  let initialCenter: [number, number] = primaryTerrain?.center ?? DEFAULT_CENTER;
  let initialTarget: [number, number] = DEFAULT_TARGET;
  let activeStations: HamStationRecord[] = [...SAMPLE_OFFLINE_STATIONS];

  // When a loaded terrain archive does NOT cover Yosemite DEFAULT_CENTER, center RF demo link & stations inside it.
  if (primaryTerrain?.bounds) {
    const [w, s, e, n] = primaryTerrain.bounds;
    const containsDefault =
      DEFAULT_CENTER[0] >= w && DEFAULT_CENTER[0] <= e && DEFAULT_CENTER[1] >= s && DEFAULT_CENTER[1] <= n;
    if (!containsDefault) {
      const cLon = (w + e) * 0.5;
      const cLat = (s + n) * 0.5;
      const dLon = Math.min(0.055, (e - w) * 0.22);
      const dLat = Math.min(0.032, (n - s) * 0.16);
      initialCenter = [cLon, cLat];
      initialTarget = [cLon + dLon * 0.9, cLat + dLat * 0.55];
      activeStations = [
        {
          id: 'rep:local-ridge',
          callsign: 'K7UT-R',
          name: 'Local Ridge 2m Relay',
          kind: 'repeater',
          mode: 'FM',
          lat: initialTarget[1],
          lon: initialTarget[0],
          elevM: 2150,
          freqMhz: 146.88,
          offsetMhz: -0.6,
          toneCtcss: 103.5,
          source: 'hearham',
        },
        {
          id: 'wl:local-rms',
          callsign: 'W7RMS-10',
          name: 'Canyon Rim Winlink',
          kind: 'winlink_rms',
          mode: 'VARA_FM',
          lat: cLat - dLat * 0.65,
          lon: cLon - dLon * 0.55,
          elevM: 1890,
          freqMhz: 145.05,
          source: 'winlink',
        },
        {
          id: 'mt:local-node',
          callsign: 'MESA-RTR',
          name: 'Mesa Meshtastic Router',
          kind: 'meshtastic_router',
          mode: 'LORA_915',
          lat: cLat + dLat * 0.45,
          lon: cLon - dLon * 0.9,
          elevM: 1980,
          freqMhz: 906.875,
          source: 'meshtastic_mqtt',
        },
      ];
    }
  }

  maplibregl.setWorkerUrl(new URL('./assets/maplibre-gl-worker.mjs', window.location.href).href);
  const map = new maplibregl.Map({
    container: 'ham-map',
    style: {
      version: 8,
      sources: {},
      layers: [
        {
          id: 'ham-bg',
          type: 'background',
          paint: { 'background-color': initialTheme === 'day' ? '#e7e4dc' : '#06090e' },
        },
      ],
    },
    center: initialCenter,
    zoom: primaryTerrain ? Math.max(13.8, terrainMinZoom) : 12.5,
    pitch: primaryTerrain ? 52 : 0,
    maxPitch: 58,
    pixelRatio: Math.min(window.devicePixelRatio || 1, 2.0),
    attributionControl: false,
  });

  const fresnel3d = new RfFresnel3dLayer();
  let fresnel3dEnabled = true;
  let webglErrors: string[] = [];
  let mapErrors: string[] = [];
  let gridLevel: MaidenheadLength = 6;
  let gridVisible = true;
  let greylineVisible = false;
  let auroraVisible = false;
  let lastHorizon: HorizonSample[] = [];
  let lastObsElevM = 1214;
  let foxBearings: FoxhuntBearing[] = [];
  let activeCenter: [number, number] = initialCenter;
  let activeTarget: [number, number] = initialTarget;
  let lastStations: HamStationRecord[] = [...activeStations];
  let pickMode: 'none' | 'viewshed' | 'relay-a' | 'relay-b' = 'none';
  let viewshedRendered = false;
  let relayRendered = false;
  const imageryLayerIds: string[] = [];
  let txMarker: maplibregl.Marker | null = null;
  let rxMarker: maplibregl.Marker | null = null;
  let midMarker: maplibregl.Marker | null = null;
  dataClient.addInMemoryStations(activeStations.filter((s) => !SAMPLE_OFFLINE_STATIONS.some((d) => d.id === s.id)));

  const setPickMode = (mode: 'none' | 'viewshed' | 'relay-a' | 'relay-b'): void => {
    pickMode = mode;
    const btnVs = document.getElementById('btn-rf-viewshed');
    const btnRelay = document.getElementById('btn-rf-relay');
    const statusEl = document.getElementById('ham-rf-pick-status');
    btnVs?.setAttribute('aria-pressed', String(mode === 'viewshed'));
    btnRelay?.setAttribute('aria-pressed', String(mode === 'relay-a' || mode === 'relay-b'));
    map.getCanvas().style.cursor = mode === 'none' ? '' : 'crosshair';
    if (statusEl) {
      if (mode === 'viewshed') {
        statusEl.textContent = 'RF Viewshed active · Tap any ridge/point on map to reposition';
        statusEl.hidden = false;
      } else if (mode === 'relay-a') {
        statusEl.textContent = 'Dual-Site Relay · Tap Site A on map (then Site B)';
        statusEl.hidden = false;
      } else if (mode === 'relay-b') {
        statusEl.textContent = 'Dual-Site Relay · Site A set · Now tap Site B on map';
        statusEl.hidden = false;
      } else {
        statusEl.textContent = '';
        statusEl.hidden = true;
      }
    }
  };

  // Populate Band Presets
  const selectBand = document.getElementById('select-ham-band') as HTMLSelectElement;
  const inputFreq = document.getElementById('input-ham-freq') as HTMLInputElement;
  for (const b of BAND_PRESETS_MHZ) {
    const opt = document.createElement('option');
    opt.value = String(b.freqMhz);
    opt.textContent = b.label;
    if (b.id === '2m') opt.selected = true;
    selectBand.appendChild(opt);
  }
  selectBand.addEventListener('change', () => {
    inputFreq.value = selectBand.value;
    updateTelemetryStrip();
    void runRfPathAnalysis();
  });
  inputFreq.addEventListener('change', () => {
    updateTelemetryStrip();
    void runRfPathAnalysis();
  });
  for (const id of ['select-ham-k', 'input-ham-tx-agl', 'input-ham-tx-dbm', 'input-ham-gain-dbi', 'input-ham-rx-sens']) {
    document.getElementById(id)?.addEventListener('change', () => void runRfPathAnalysis());
  }

  function updateTelemetryStrip(): void {
    const [lon, lat] = activeCenter;
    const grid8 = encodeMaidenhead(lat, lon, 8);
    const elev = sampleElevationSync(lon, lat, '1m').elevM ?? syntheticRidgeElev(lon, lat);
    const decl = computeWmm2025DeclinationDeg(lat, lon);
    const prox = distanceToEdgesAndCorner(lat, lon, gridLevel, 50);
    const freqVal = parseFloat(inputFreq.value) || 146.0;

    document.getElementById('ham-hud-grid')!.textContent = grid8;
    document.getElementById('ham-hud-elev')!.textContent = `${Math.round(elev)} m`;
    document.getElementById('ham-hud-wmm')!.textContent = formatDeclination(decl);
    document.getElementById('ham-hud-edge')!.textContent = `${Math.round(prox.nearestEdgeM)} m ${prox.nearestEdge}`;
    document.getElementById('ham-hud-band')!.textContent = `${freqVal.toFixed(1)} MHz`;
    document.getElementById('ham-rover-hud')!.textContent =
      `Locator ${prox.locator} · N:${Math.round(prox.northM)}m S:${Math.round(prox.southM)}m E:${Math.round(prox.eastM)}m W:${Math.round(prox.westM)}m · Corner:${Math.round(prox.nearestCornerM)}m` +
      (prox.hysteresisWarn ? ' [BOUNDARY JITTER <=50m]' : '');
  }

  function updateGridOverlay(): void {
    const b = map.getBounds();
    const fc = gridVisible
      ? generateViewportGrid([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()], gridLevel)
      : { type: 'FeatureCollection' as const, features: [] };
    const src = map.getSource('ham-maidenhead') as maplibregl.GeoJSONSource | undefined;
    if (src) src.setData(fc);
  }

  map.on('error', (ev) => {
    const msg = ev?.error?.message ?? '';
    if (!msg) return;
    if (/abort/i.test(msg)) return;
    mapErrors.push(msg);
    if (msg.toLowerCase().includes('webgl') || msg.toLowerCase().includes('shader')) {
      webglErrors.push(msg);
    }
  });

  function getReliefTileUrl(mode: 'red-light' | 'day'): string {
    return buildTerrainReliefUrl({
      mode: 'topo_sun',
      compareTier: '1m',
      sunAzimuthDeg: 315,
      sunElevationDeg: 35,
      exaggeration: 2.0,
      multiDir: true,
      minElevM: 900,
      maxElevM: 3400,
      version: reliefVersion,
      themeMode: mode,
    });
  }

  map.on('load', async () => {
    const isDay = document.body.dataset.theme === 'day';

    // 1. Mount real terrain relief & 3D DEM sources when discovered in catalog
    if (allTerrainEntries.length > 0 || primaryTerrain) {
      map.addSource('ham-relief', {
        type: 'raster',
        tiles: [getReliefTileUrl(isDay ? 'day' : 'red-light')],
        tileSize: 256,
        minzoom: terrainMinZoom,
        maxzoom: terrainMaxZoom,
        bounds: terrainUnionBounds,
      });
      map.addLayer({
        id: 'ham-relief-layer',
        type: 'raster',
        source: 'ham-relief',
        paint: { 'raster-opacity': 1, 'raster-fade-duration': 0 },
      });

      map.addSource('ham-dem', {
        type: 'raster-dem',
        encoding: 'mapbox',
        tiles: [buildTerrainDemUrl('1m', reliefVersion)],
        tileSize: 256,
        minzoom: terrainMinZoom,
        maxzoom: terrainMaxZoom,
        bounds: terrainUnionBounds,
      });

      map.addSource('ham-dem-hillshade-src', {
        type: 'raster-dem',
        encoding: 'mapbox',
        tiles: [buildTerrainDemUrl('1m', reliefVersion)],
        tileSize: 256,
        minzoom: terrainMinZoom,
        maxzoom: terrainMaxZoom,
        bounds: terrainUnionBounds,
      });

      // 2. Mount ALL overlapping imagery packs (largest statewide base first, hi-res regional NAIP on top)
      const overlappingImagery = composer
        .getEntriesByKind('imagery')
        .filter((entry) => {
          if (!entry.bounds) return true;
          return !(
            entry.bounds[2] < terrainUnionBounds[0] ||
            entry.bounds[0] > terrainUnionBounds[2] ||
            entry.bounds[3] < terrainUnionBounds[1] ||
            entry.bounds[1] > terrainUnionBounds[3]
          );
        })
        .sort((a, b) => bboxAreaHam(b.bounds) - bboxAreaHam(a.bounds));

      overlappingImagery.forEach((entry, idx) => {
        const absTpl = resolveImageryTileTemplate(entry);
        const srcId = idx === 0 ? 'ham-imagery' : `ham-imagery-${idx}`;
        const lyrId = idx === 0 ? 'ham-imagery-layer' : `ham-imagery-layer-${idx}`;
        const uhdCfg = (entry.mapConfig?.uhd ?? null) as { minZoom?: number } | null;
        const rawMaxZ = entry.maxZoom ?? 15;
        const clampedMaxZ =
          uhdCfg && typeof uhdCfg.minZoom === 'number'
            ? Math.min(rawMaxZ, Math.max(12, uhdCfg.minZoom - 1))
            : Math.min(rawMaxZ, 15);
        map.addSource(srcId, {
          type: 'raster',
          tiles: [absTpl],
          tileSize: 256,
          minzoom: entry.minZoom ?? 6,
          maxzoom: clampedMaxZ,
          ...(entry.bounds ? { bounds: entry.bounds } : {}),
        });
        map.addLayer({
          id: lyrId,
          type: 'raster',
          source: srcId,
          paint: { 'raster-opacity': isDay ? 0.92 : 0.45 },
        });
        imageryLayerIds.push(lyrId);
      });

      map.addLayer({
        id: 'ham-dem-hillshade',
        type: 'hillshade',
        source: 'ham-dem-hillshade-src',
        paint: {
          'hillshade-exaggeration': isDay ? 0.42 : 0.55,
          'hillshade-illumination-direction': 315,
          'hillshade-shadow-color': isDay ? '#0d1812' : '#000000',
          'hillshade-highlight-color': isDay ? '#fff6e0' : '#ff5555',
          'hillshade-accent-color': isDay ? '#1f362c' : '#3a0505',
        },
      });

      try {
        map.setTerrain({ source: 'ham-dem', exaggeration: 1.35 });
      } catch {
        // Keep flat 2D relief if WebGL lacks terrain support
      }
    }

    // 3. Mount matching regional Trails archive (if present) beneath RF overlays
    //    Prefer lightweight MVT vector tiles (via map-config.json) or strictly cap GeoJSON <= 15 MiB
    //    so statewide trails archives (e.g. 460 MB Florida GeoJSON) never OOM WebKit.
    const trailsEntries = composer.getEntriesByKind('trails');
    const matchingTrails = trailsEntries.find((entry) => {
      if (!primaryTerrain?.bounds || !entry.bounds) return true;
      const b = primaryTerrain.bounds;
      return !(
        entry.bounds[2] < b[0] ||
        entry.bounds[0] > b[2] ||
        entry.bounds[3] < b[1] ||
        entry.bounds[1] > b[3]
      );
    });
    const trailsOverlay = matchingTrails
      ? await resolveBoundedTrailsOverlay(matchingTrails.contentBase)
      : { mode: 'none' as const };

    if (trailsOverlay.mode === 'mvt') {
      map.addSource('ham-trails', {
        type: 'vector',
        tiles: [trailsOverlay.tileUrl],
        minzoom: trailsOverlay.minZoom,
        maxzoom: trailsOverlay.maxZoom,
        ...(trailsOverlay.bounds ? { bounds: trailsOverlay.bounds } : {}),
      });
      map.addLayer({
        id: 'ham-trails-casing',
        type: 'line',
        source: 'ham-trails',
        'source-layer': trailsOverlay.sourceLayer,
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': isDay ? 'rgba(15,20,18,0.8)' : 'rgba(0,0,0,0.85)', 'line-width': 3.4 },
      });
      map.addLayer({
        id: 'ham-trails-line',
        type: 'line',
        source: 'ham-trails',
        'source-layer': trailsOverlay.sourceLayer,
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': isDay ? '#f97316' : '#f87171',
          'line-width': 1.9,
          'line-dasharray': [3, 1.8],
        },
      });
    } else {
      map.addSource('ham-trails', {
        type: 'geojson',
        data:
          trailsOverlay.mode === 'geojson'
            ? trailsOverlay.geojson
            : { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: 'ham-trails-casing',
        type: 'line',
        source: 'ham-trails',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': isDay ? 'rgba(15,20,18,0.8)' : 'rgba(0,0,0,0.85)', 'line-width': 3.4 },
      });
      map.addLayer({
        id: 'ham-trails-line',
        type: 'line',
        source: 'ham-trails',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': isDay ? '#f97316' : '#f87171',
          'line-width': 1.9,
          'line-dasharray': [3, 1.8],
        },
      });
    }

    map.addSource('ham-maidenhead', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-maidenhead-lines',
      type: 'line',
      source: 'ham-maidenhead',
      filter: ['==', ['get', 'kind'], 'grid_line'],
      paint: {
        'line-color': isDay ? '#fef08a' : '#ef4444',
        'line-width': isDay ? 1.4 : 1.0,
        'line-opacity': isDay ? 0.78 : 0.55,
      },
    });

    map.addSource('ham-greyline', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-greyline-fill',
      type: 'fill',
      source: 'ham-greyline',
      paint: { 'fill-color': '#7f1d1d', 'fill-opacity': 0.22 },
    });

    map.addSource('ham-aurora', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-aurora-lines',
      type: 'line',
      source: 'ham-aurora',
      paint: { 'line-color': '#f87171', 'line-width': 1.5, 'line-dasharray': [4, 3] },
    });

    map.addSource('ham-sota-az', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-sota-az-fill',
      type: 'fill',
      source: 'ham-sota-az',
      paint: { 'fill-color': '#f59e0b', 'fill-opacity': 0.34 },
    });

    map.addSource('ham-gc', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-gc-lines',
      type: 'line',
      source: 'ham-gc',
      paint: { 'line-color': isDay ? '#38bdf8' : '#fca5a5', 'line-width': 2.4 },
    });

    const viewshedCanvas = makeOverlayCanvas(160, 160);
    const relayCanvas = makeOverlayCanvas(96, 96);
    (map as unknown as { __hamViewshedCanvas?: HTMLCanvasElement }).__hamViewshedCanvas = viewshedCanvas;
    (map as unknown as { __hamRelayCanvas?: HTMLCanvasElement }).__hamRelayCanvas = relayCanvas;

    map.addSource('ham-foxhunt', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-foxhunt-lines',
      type: 'line',
      source: 'ham-foxhunt',
      filter: ['==', ['geometry-type'], 'LineString'],
      paint: { 'line-color': '#f59e0b', 'line-width': 2.0, 'line-dasharray': [4, 2] },
    });
    map.addLayer({
      id: 'ham-foxhunt-centroid',
      type: 'circle',
      source: 'ham-foxhunt',
      filter: ['==', ['geometry-type'], 'Point'],
      paint: {
        'circle-radius': 7,
        'circle-color': '#ef4444',
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 2,
      },
    });

    map.addSource('ham-viewshed-overlay', {
      type: 'canvas',
      canvas: viewshedCanvas,
      animate: false,
      coordinates: [
        [-119.65, 37.78],
        [-119.50, 37.78],
        [-119.50, 37.70],
        [-119.65, 37.70],
      ],
    });
    map.addLayer({
      id: 'ham-viewshed-layer',
      type: 'raster',
      source: 'ham-viewshed-overlay',
      layout: { visibility: 'none' },
      paint: { 'raster-opacity': 0.62, 'raster-fade-duration': 0 },
    });

    map.addSource('ham-relay-overlay', {
      type: 'canvas',
      canvas: relayCanvas,
      animate: false,
      coordinates: [
        [-119.65, 37.78],
        [-119.50, 37.78],
        [-119.50, 37.70],
        [-119.65, 37.70],
      ],
    });
    map.addLayer({
      id: 'ham-relay-layer',
      type: 'raster',
      source: 'ham-relay-overlay',
      layout: { visibility: 'none' },
      paint: { 'raster-opacity': 0.75 },
    });

    map.addSource('ham-rf-path', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-rf-path-casing',
      type: 'line',
      source: 'ham-rf-path',
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: {
        'line-color': isDay ? 'rgba(2, 6, 23, 0.88)' : '#000000',
        'line-width': 7.5,
      },
    });
    map.addLayer({
      id: 'ham-rf-path-line',
      type: 'line',
      source: 'ham-rf-path',
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: {
        'line-color': isDay ? '#00e5ff' : '#ff4444',
        'line-width': 3.6,
        'line-opacity': 0.98,
      },
    });
    map.addSource('ham-rf-endpoints', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    map.addLayer({
      id: 'ham-rf-endpoints',
      type: 'circle',
      source: 'ham-rf-endpoints',
      paint: {
        'circle-radius': 8,
        'circle-color': ['match', ['get', 'role'], 'TX', isDay ? '#10b981' : '#f87171', isDay ? '#f59e0b' : '#ef4444'],
        'circle-stroke-color': isDay ? '#ffffff' : '#000000',
        'circle-stroke-width': 2.5,
      },
    });

    map.addLayer(fresnel3d);
    updateGridOverlay();
    updateTelemetryStrip();
    void runRfPathAnalysis();
  });

  map.on('moveend', () => {
    const c = map.getCenter();
    if (pickMode === 'none') {
      activeCenter = [c.lng, c.lat];
    }
    updateGridOverlay();
    updateTelemetryStrip();
  });

  map.on('click', (e) => {
    const pt: [number, number] = [e.lngLat.lng, e.lngLat.lat];
    if (pickMode === 'viewshed') {
      activeCenter = pt;
      updateTelemetryStrip();
      void runRfPathAnalysis();
      void runSingleSiteViewshed();
      return;
    }
    if (pickMode === 'relay-a') {
      activeCenter = pt;
      updateTelemetryStrip();
      void runRfPathAnalysis();
      setPickMode('relay-b');
      return;
    }
    if (pickMode === 'relay-b') {
      activeTarget = pt;
      void runRfPathAnalysis();
      void runDualSiteRelay();
      setPickMode('relay-a');
    }
  });

  // Tab switcher
  const tabButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('#ham-tablist [role="tab"]'));
  const tabPanels = Array.from(document.querySelectorAll<HTMLElement>('#ham-wb-body [role="tabpanel"]'));
  function selectTab(tabKey: string): void {
    for (const btn of tabButtons) {
      const selected = btn.dataset.tab === tabKey;
      btn.setAttribute('aria-selected', String(selected));
      if (selected) btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    for (const p of tabPanels) {
      p.hidden = p.id !== `panel-${tabKey}`;
    }
  }
  for (const btn of tabButtons) {
    btn.addEventListener('click', () => selectTab(btn.dataset.tab ?? 'rf'));
  }

  // Theme & Settings (Gloved Mode) toggles
  const btnTheme = document.getElementById('btn-ham-theme') as HTMLButtonElement;
  const btnSettings = document.getElementById('btn-ham-settings') as HTMLButtonElement | null;
  const settingsPanel = document.getElementById('ham-settings-panel') as HTMLElement | null;
  const btnGloved = document.getElementById('btn-ham-gloved') as HTMLButtonElement;
  const btnCollapse = document.getElementById('btn-ham-collapse') as HTMLButtonElement;
  const wbEl = document.getElementById('ham-workbench')!;

  function setThemeMode(mode: 'red-light' | 'day'): void {
    const isRed = mode === 'red-light';
    document.body.dataset.theme = mode;
    document.body.dataset.oledMode = String(isRed);
    document.body.dataset.disableBlur = String(isRed);
    btnTheme.setAttribute('aria-pressed', String(isRed));
    btnTheme.textContent = isRed ? 'Red OLED' : 'Off';
    setReliefThemeMode(isRed ? 'red-light' : 'day');
    reliefVersion += 1;
    getElevCache().clear();
    if (map.getLayer('ham-bg')) {
      try { map.setPaintProperty('ham-bg', 'background-color', isRed ? '#06090e' : '#e7e4dc'); } catch { /* ignore */ }
    }
    const reliefSrc = map.getSource('ham-relief') as maplibregl.RasterTileSource | undefined;
    if (reliefSrc) {
      try { reliefSrc.setTiles([getReliefTileUrl(mode)]); } catch { /* ignore */ }
    }
    for (const lyrId of imageryLayerIds) {
      if (map.getLayer(lyrId)) {
        try { map.setPaintProperty(lyrId, 'raster-opacity', isRed ? 0.45 : 0.92); } catch { /* ignore */ }
      }
    }
    if (map.getLayer('ham-dem-hillshade')) {
      try {
        map.setPaintProperty('ham-dem-hillshade', 'hillshade-exaggeration', isRed ? 0.55 : 0.42);
      } catch { /* ignore */ }
    }
    if (map.getLayer('ham-rf-path-casing')) {
      try { map.setPaintProperty('ham-rf-path-casing', 'line-color', isRed ? '#000000' : 'rgba(2, 6, 23, 0.88)'); } catch { /* ignore */ }
    }
    if (map.getLayer('ham-rf-path-line')) {
      try { map.setPaintProperty('ham-rf-path-line', 'line-color', isRed ? '#ff4444' : '#00e5ff'); } catch { /* ignore */ }
    }
    if (map.getLayer('ham-maidenhead-lines')) {
      try {
        map.setPaintProperty('ham-maidenhead-lines', 'line-color', isRed ? '#ef4444' : '#fef08a');
        map.setPaintProperty('ham-maidenhead-lines', 'line-width', isRed ? 1.0 : 1.4);
        map.setPaintProperty('ham-maidenhead-lines', 'line-opacity', isRed ? 0.55 : 0.78);
      } catch { /* ignore */ }
    }
    if (map.getLayer('ham-gc-lines')) {
      try { map.setPaintProperty('ham-gc-lines', 'line-color', isRed ? '#fca5a5' : '#38bdf8'); } catch { /* ignore */ }
    }
    if (map.getLayer('ham-trails-line')) {
      try { map.setPaintProperty('ham-trails-line', 'line-color', isRed ? '#f87171' : '#f97316'); } catch { /* ignore */ }
    }
    fresnel3d.setConfig({ redLightOled: isRed });
  }
  btnTheme.setAttribute('aria-pressed', String(initialTheme === 'red-light'));
  btnTheme.textContent = initialTheme === 'red-light' ? 'Red OLED' : 'Off';

  function setGlovedMode(on: boolean): void {
    document.body.dataset.glovedMode = String(on);
    btnGloved.setAttribute('aria-pressed', String(on));
    btnGloved.textContent = on ? 'Gloved 56px' : 'Std 44px';
  }

  btnSettings?.addEventListener('click', () => {
    if (!settingsPanel) return;
    const nextHidden = !settingsPanel.hidden;
    settingsPanel.hidden = nextHidden;
    btnSettings.setAttribute('aria-expanded', String(!nextHidden));
  });
  btnTheme.addEventListener('click', () => {
    setThemeMode(document.body.dataset.theme === 'red-light' ? 'day' : 'red-light');
  });
  btnGloved.addEventListener('click', () => {
    setGlovedMode(document.body.dataset.glovedMode !== 'true');
  });
  btnCollapse.addEventListener('click', () => {
    const nextCollapsed = !wbEl.classList.contains('collapsed');
    wbEl.classList.toggle('collapsed', nextCollapsed);
    btnCollapse.setAttribute('aria-expanded', String(!nextCollapsed));
    btnCollapse.textContent = nextCollapsed ? 'Open' : 'Hide';
  });

  const setMapLayerVis = (layerId: string, visible: boolean): void => {
    if (map.getLayer(layerId)) {
      map.setLayoutProperty(layerId, 'visibility', visible ? 'visible' : 'none');
    }
  };
  document.getElementById('chk-ham-imagery')?.addEventListener('change', (e) => {
    const on = (e.currentTarget as HTMLInputElement).checked;
    for (const lid of imageryLayerIds) setMapLayerVis(lid, on);
  });
  document.getElementById('chk-ham-trails')?.addEventListener('change', (e) => {
    const on = (e.currentTarget as HTMLInputElement).checked;
    setMapLayerVis('ham-trails-casing', on);
    setMapLayerVis('ham-trails-line', on);
  });
  document.getElementById('chk-ham-relief')?.addEventListener('change', (e) => {
    const on = (e.currentTarget as HTMLInputElement).checked;
    setMapLayerVis('ham-relief-layer', on);
    setMapLayerVis('ham-dem-hillshade', on);
  });

  // Tab 1: RF Path & 3D Fresnel
  async function sampleClutterAlongPath(coords: Array<[number, number]>): Promise<number[]> {
    const clutterEntries = dataClient.getClutterEntries();
    if (clutterEntries.length === 0 || coords.length === 0) return [];
    const entry = clutterEntries[0];
    const z =
      typeof entry.mapConfig?.zoom === 'number'
        ? entry.mapConfig.zoom
        : entry.maxZoom ?? entry.minZoom ?? 10;
    const tpl = entry.sources?.rfClutter ?? 'tiles/rf-clutter/{z}/{x}/{y}.png';
    const tileCache = new Map<string, { w: number; h: number; data: Uint8ClampedArray } | null>();
    const n = 1 << z;
    const classes: number[] = [];

    for (const [lon, lat] of coords) {
      const xFrac = ((lon + 180) / 360) * n;
      const latRad = (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180;
      const yFrac = ((1 - Math.asinh(Math.tan(latRad)) / Math.PI) / 2) * n;
      const tx = Math.max(0, Math.min(n - 1, Math.floor(xFrac)));
      const ty = Math.max(0, Math.min(n - 1, Math.floor(yFrac)));
      const key = `${z}/${tx}/${ty}`;

      if (!tileCache.has(key)) {
        let decoded: { w: number; h: number; data: Uint8ClampedArray } | null = null;
        try {
          const rel = tpl.replace('{z}', String(z)).replace('{x}', String(tx)).replace('{y}', String(ty));
          const resp = await fetch(new URL(rel, entry.contentBase).href);
          if (resp.ok) {
            const blob = await resp.blob();
            const bmp = await createImageBitmap(blob);
            const cv = document.createElement('canvas');
            cv.width = bmp.width;
            cv.height = bmp.height;
            const ctx = cv.getContext('2d');
            if (ctx) {
              ctx.drawImage(bmp, 0, 0);
              decoded = { w: bmp.width, h: bmp.height, data: ctx.getImageData(0, 0, bmp.width, bmp.height).data };
            }
            bmp.close();
          }
        } catch {
          decoded = null;
        }
        tileCache.set(key, decoded);
      }

      const tile = tileCache.get(key);
      if (tile) {
        const px = Math.max(0, Math.min(tile.w - 1, Math.floor((xFrac - tx) * tile.w)));
        const py = Math.max(0, Math.min(tile.h - 1, Math.floor((yFrac - ty) * tile.h)));
        const cls = Math.min(15, tile.data[(py * tile.w + px) * 4]);
        classes.push(cls);
      }
    }
    return classes;
  }

  async function runRfPathAnalysis() {
    const freqMhz = parseFloat(inputFreq.value) || 146.0;
    const kFactor = parseFloat((document.getElementById('select-ham-k') as HTMLSelectElement).value) || 4 / 3;
    const aglM = parseFloat((document.getElementById('input-ham-tx-agl') as HTMLInputElement).value) || 2;
    const txDbm = parseFloat((document.getElementById('input-ham-tx-dbm') as HTMLInputElement).value) || 37;
    const gainInput = document.getElementById('input-ham-gain-dbi') as HTMLInputElement | null;
    const gainDbi = gainInput ? (parseFloat(gainInput.value) || 0) : 0;
    const rxSens = parseFloat((document.getElementById('input-ham-rx-sens') as HTMLInputElement).value) || -118;
    const clutterChecked = (document.getElementById('chk-rf-clutter') as HTMLInputElement).checked;
    const useClutter = clutterChecked && dataClient.hasClutterPack();
    const trueScaleLock = (document.getElementById('chk-rf-truescale') as HTMLInputElement).checked;

    const distM = Math.max(100, haversineMeters(activeCenter, activeTarget));
    const steps = 48;
    const pathCoords: Array<[number, number]> = [];
    const profile: Array<{ distM: number; elevM: number }> = [];
    for (let i = 0; i < steps; i++) {
      const t = i / (steps - 1);
      const lon = activeCenter[0] + (activeTarget[0] - activeCenter[0]) * t;
      const lat = activeCenter[1] + (activeTarget[1] - activeCenter[1]) * t;
      pathCoords.push([lon, lat]);
      const syncElev = sampleElevationSync(lon, lat, '1m').elevM;
      profile.push({ distM: t * distM, elevM: syncElev ?? syntheticRidgeElev(lon, lat) });
    }
    // Backfill real terrain LiDAR elevations when initial sync cache is still cold
    if (allTerrainEntries.length > 0 && profile.every((_, i) => sampleElevationSync(pathCoords[i][0], pathCoords[i][1], '1m').elevM === null)) {
      const sampled = await Promise.all(
        pathCoords.map(([lon, lat]) => sampleElevationAndSlope(lon, lat, '1m', 14)),
      );
      for (let i = 0; i < steps; i++) {
        if (sampled[i].elevM !== null) profile[i].elevM = sampled[i].elevM!;
      }
    }

    const diff = computeEpsteinPetersonDb(profile, freqMhz, kFactor, 50, profile[0].elevM + aglM, profile[steps - 1].elevM + aglM);
    let clutterDb = 0;
    if (useClutter) {
      const clutterSamples = await sampleClutterAlongPath(pathCoords);
      clutterDb = computeClutterLossDb(clutterSamples, freqMhz, Math.max(0.1, distM / 1000));
      syncClutterStatusBadge(`${clutterSamples.length} samples`);
    } else if (clutterChecked) {
      syncClutterStatusBadge('0 dB');
    } else {
      syncClutterStatusBadge();
    }
    const lb = computeLinkBudget({
      distKm: distM / 1000,
      freqMhz,
      txPowerDbm: txDbm,
      txGainDbi: gainDbi,
      rxGainDbi: gainDbi,
      rxSensitivityDbm: rxSens,
      diffractionLossDb: diff.totalLossDb,
      clutterLossDb: clutterDb,
    });

    document.getElementById('val-rf-fspl')!.textContent = `${lb.fsplDb.toFixed(1)} dB`;
    document.getElementById('val-rf-diff')!.textContent = `${lb.diffractionLossDb.toFixed(1)} dB`;
    document.getElementById('val-rf-clutter')!.textContent = `${lb.clutterLossDb.toFixed(1)} dB`;
    document.getElementById('val-rf-margin')!.textContent = `${lb.fadeMarginDb >= 0 ? '+' : ''}${lb.fadeMarginDb.toFixed(1)} dB`;

    // Update bold RF Path map layers + TX / RX / Midpoint summary pill markers
    const pathSrc = map.getSource('ham-rf-path') as maplibregl.GeoJSONSource | undefined;
    pathSrc?.setData({
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          properties: { distKm: Number((distM / 1000).toFixed(2)), marginDb: Number(lb.fadeMarginDb.toFixed(1)) },
          geometry: { type: 'LineString', coordinates: [activeCenter, activeTarget] },
        },
      ],
    });
    const endSrc = map.getSource('ham-rf-endpoints') as maplibregl.GeoJSONSource | undefined;
    endSrc?.setData({
      type: 'FeatureCollection',
      features: [
        { type: 'Feature', properties: { role: 'TX' }, geometry: { type: 'Point', coordinates: activeCenter } },
        { type: 'Feature', properties: { role: 'RX' }, geometry: { type: 'Point', coordinates: activeTarget } },
      ],
    });
    const midCoord: [number, number] = [
      (activeCenter[0] + activeTarget[0]) * 0.5,
      (activeCenter[1] + activeTarget[1]) * 0.5,
    ];
    const midText = `${(distM / 1000).toFixed(1)} km · ${lb.fadeMarginDb >= 0 ? '+' : ''}${lb.fadeMarginDb.toFixed(0)} dB`;
    if (!txMarker) {
      txMarker = new maplibregl.Marker({ element: makeMarkerPillEl('TX', 'tx'), anchor: 'bottom', offset: [0, -10] })
        .setLngLat(activeCenter)
        .addTo(map);
    } else {
      txMarker.setLngLat(activeCenter);
    }
    if (!rxMarker) {
      rxMarker = new maplibregl.Marker({ element: makeMarkerPillEl('RX', 'rx'), anchor: 'bottom', offset: [0, -10] })
        .setLngLat(activeTarget)
        .addTo(map);
    } else {
      rxMarker.setLngLat(activeTarget);
    }
    if (!midMarker) {
      midMarker = new maplibregl.Marker({ element: makeMarkerPillEl(midText, 'mid'), anchor: 'center' })
        .setLngLat(midCoord)
        .addTo(map);
    } else {
      midMarker.getElement().textContent = midText;
      midMarker.setLngLat(midCoord);
    }

    // Rich RF elevation + Fresnel envelope SVG chart
    const chart = document.getElementById('ham-rf-chart')!;
    const txTopM = profile[0].elevM + aglM;
    const rxTopM = profile[steps - 1].elevM + aglM;
    const lambdaM = 299.792458 / Math.max(1, freqMhz);
    const f1Arr = profile.map((p) => {
      const d1 = Math.max(0, p.distM);
      const d2 = Math.max(0, distM - d1);
      return Math.sqrt((lambdaM * d1 * d2) / Math.max(1, distM));
    });
    const maxF1 = Math.max(...f1Arr, 5);
    const minE = Math.min(...profile.map((p) => p.elevM)) - 40;
    const maxE = Math.max(...profile.map((p, i) => Math.max(p.elevM, txTopM + (rxTopM - txTopM) * (i / (steps - 1)) + f1Arr[i] * 1.1))) + 30;
    const sx = (idx: number) => 12 + (idx / (steps - 1)) * 336;
    const sy = (elevM: number) => 124 - ((elevM - minE) / Math.max(1, maxE - minE)) * 102;
    const terrainLine = profile.map((p, i) => `${sx(i).toFixed(1)},${sy(p.elevM).toFixed(1)}`).join(' ');
    const terrainPoly = `12,126 ${terrainLine} 348,126`;
    const losY0 = sy(txTopM);
    const losY1 = sy(rxTopM);
    const fresnelUpper = profile.map((_, i) => {
      const los = txTopM + (rxTopM - txTopM) * (i / (steps - 1));
      return `${sx(i).toFixed(1)},${sy(los + f1Arr[i]).toFixed(1)}`;
    }).join(' ');
    const fresnelLower = profile.map((_, i) => {
      const los = txTopM + (rxTopM - txTopM) * (i / (steps - 1));
      return `${sx(i).toFixed(1)},${sy(los - f1Arr[i]).toFixed(1)}`;
    }).reverse().join(' ');
    const f60Lower = profile.map((_, i) => {
      const los = txTopM + (rxTopM - txTopM) * (i / (steps - 1));
      return `${sx(i).toFixed(1)},${sy(los - f1Arr[i] * 0.6).toFixed(1)}`;
    }).join(' ');
    const isRedChart = document.body.dataset.theme === 'red-light';
    const fillTop = isRedChart ? 'rgba(248,113,113,0.45)' : 'rgba(15,118,110,0.48)';
    const fillBot = isRedChart ? 'rgba(127,29,29,0.08)' : 'rgba(15,118,110,0.06)';
    const losCol = isRedChart ? '#fca5a5' : '#0284c7';
    const fFill = isRedChart ? 'rgba(248,113,113,0.16)' : 'rgba(0,180,216,0.20)';
    chart.innerHTML =
      `<svg viewBox="0 0 360 144" role="img" aria-label="RF Path Elevation and Fresnel Profile">` +
      `<defs><linearGradient id="hamTerrGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${fillTop}"/><stop offset="100%" stop-color="${fillBot}"/></linearGradient></defs>` +
      `<line x1="12" y1="30" x2="348" y2="30" stroke="var(--ham-border)" stroke-opacity="0.45" stroke-width="0.7"/>` +
      `<line x1="12" y1="62" x2="348" y2="62" stroke="var(--ham-border)" stroke-opacity="0.45" stroke-width="0.7"/>` +
      `<line x1="12" y1="94" x2="348" y2="94" stroke="var(--ham-border)" stroke-opacity="0.45" stroke-width="0.7"/>` +
      `<polygon points="${fresnelUpper} ${fresnelLower}" fill="${fFill}" stroke="${losCol}" stroke-opacity="0.5" stroke-width="0.9"/>` +
      `<polyline fill="none" stroke="${losCol}" stroke-opacity="0.75" stroke-dasharray="2 2" stroke-width="1" points="${f60Lower}"/>` +
      `<polygon points="${terrainPoly}" fill="url(#hamTerrGrad)"/>` +
      `<polyline fill="none" stroke="var(--ham-accent)" stroke-width="2" points="${terrainLine}"/>` +
      `<line x1="12" y1="${losY0.toFixed(1)}" x2="348" y2="${losY1.toFixed(1)}" stroke="${losCol}" stroke-dasharray="5 3" stroke-width="1.8"/>` +
      `<circle cx="12" cy="${losY0.toFixed(1)}" r="4" fill="#10b981" stroke="#fff" stroke-width="1.2"/>` +
      `<circle cx="348" cy="${losY1.toFixed(1)}" r="4" fill="#f59e0b" stroke="#fff" stroke-width="1.2"/>` +
      `<text x="16" y="14" font-size="9.5" font-weight="700" fill="var(--ham-text)">TX ${Math.round(profile[0].elevM)}m</text>` +
      `<text x="180" y="14" text-anchor="middle" font-size="9.5" font-weight="700" fill="var(--ham-muted)">${(distM / 1000).toFixed(1)} km · F1 ±${Math.round(maxF1)}m</text>` +
      `<text x="344" y="14" text-anchor="end" font-size="9.5" font-weight="700" fill="var(--ham-text)">RX ${Math.round(profile[steps - 1].elevM)}m</text>` +
      `<text x="12" y="138" font-size="8.5" fill="var(--ham-muted)">0 km</text>` +
      `<text x="348" y="138" text-anchor="end" font-size="8.5" fill="var(--ham-muted)">${(distM / 1000).toFixed(1)} km</text>` +
      `</svg>`;

    fresnel3d.setConfig({
      trueScaleLock,
      redLightOled: document.body.dataset.theme === 'red-light',
      path: fresnel3dEnabled
        ? {
            start: activeCenter,
            end: activeTarget,
            startGroundM: profile[0].elevM,
            endGroundM: profile[steps - 1].elevM,
            startAglM: aglM,
            endAglM: aglM,
            freqMhz,
            kFactor,
            pinchFraction: diff.dominantRidgeIdx !== null ? diff.dominantRidgeIdx / (steps - 1) : null,
            pinchGroundM: diff.dominantRidgeIdx !== null ? profile[diff.dominantRidgeIdx].elevM : undefined,
          }
        : null,
    });

    return { diff, lb };
  }

  async function runDualSiteRelay() {
    const freqMhz = parseFloat(inputFreq.value) || 146.0;
    const aglM = parseFloat((document.getElementById('input-ham-tx-agl') as HTMLInputElement).value) || 2;
    const siteA = activeCenter;
    const siteB = activeTarget;
    const pad = 0.04;
    const bounds: [number, number, number, number] = [
      Math.min(siteA[0], siteB[0]) - pad,
      Math.min(siteA[1], siteB[1]) - pad,
      Math.max(siteA[0], siteB[0]) + pad,
      Math.max(siteA[1], siteB[1]) + pad,
    ];
    const gridSize = 96;
    let demGrid = new Float32Array(gridSize * gridSize);
    if (allTerrainEntries.length > 0) {
      const patch = await collectElevationPatchForBounds(bounds, '1m', 14, gridSize);
      for (let i = 0; i < demGrid.length; i++) {
        const v = patch.grid[i];
        if (v > -9000 && Number.isFinite(v)) {
          demGrid[i] = v;
        } else {
          const r = Math.floor(i / gridSize);
          const c = i % gridSize;
          const lat = bounds[3] - (r / (gridSize - 1)) * (bounds[3] - bounds[1]);
          const lon = bounds[0] + (c / (gridSize - 1)) * (bounds[2] - bounds[0]);
          demGrid[i] = sampleElevationSync(lon, lat, '1m').elevM ?? syntheticRidgeElev(lon, lat);
        }
      }
    } else {
      for (let y = 0; y < gridSize; y++) {
        const lat = bounds[3] - (y / (gridSize - 1)) * (bounds[3] - bounds[1]);
        for (let x = 0; x < gridSize; x++) {
          const lon = bounds[0] + (x / (gridSize - 1)) * (bounds[2] - bounds[0]);
          demGrid[y * gridSize + x] = sampleElevationSync(lon, lat, '1m').elevM ?? syntheticRidgeElev(lon, lat);
        }
      }
    }
    const maxRadiusM = Math.max(5000, haversineMeters(siteA, siteB) * 1.35);
    const vsMode: ViewshedMode = freqMhz >= 500 ? '915' : '146';
    const visA = computeViewshedBitmap({
      grid: demGrid,
      width: gridSize,
      height: gridSize,
      bounds,
      obsLon: siteA[0],
      obsLat: siteA[1],
      obsHeightM: Math.max(2, aglM),
      targetHeightM: Math.max(2, aglM),
      maxRadiusM,
      mode: vsMode,
      azimuthCount: 360,
      showObstructedRed: false,
      outSize: gridSize,
    });
    const visB = computeViewshedBitmap({
      grid: demGrid,
      width: gridSize,
      height: gridSize,
      bounds,
      obsLon: siteB[0],
      obsLat: siteB[1],
      obsHeightM: Math.max(2, aglM),
      targetHeightM: Math.max(2, aglM),
      maxRadiusM,
      mode: vsMode,
      azimuthCount: 360,
      showObstructedRed: false,
      outSize: gridSize,
    });
    const relay = intersectDualSiteViewsheds(visA.rgba, visB.rgba, gridSize, gridSize);
    const pct = ((relay.mutualCount / Math.max(1, relay.totalPixels)) * 100).toFixed(1);
    document.getElementById('val-rf-diff')!.textContent = `Relay ${relay.mutualCount}/${relay.totalPixels} px (${pct}%)`;

    const relaySrc = map.getSource('ham-relay-overlay') as maplibregl.CanvasSource | undefined;
    const relayCv = (map as unknown as { __hamRelayCanvas?: HTMLCanvasElement }).__hamRelayCanvas;
    if (relaySrc && relayCv && drawRgbaToCanvas(relayCv, relay.rgba, gridSize, gridSize)) {
      relaySrc.setCoordinates([
        [bounds[0], bounds[3]],
        [bounds[2], bounds[3]],
        [bounds[2], bounds[1]],
        [bounds[0], bounds[1]],
      ]);
      relaySrc.play();
      relaySrc.pause();
      if (map.getLayer('ham-relay-layer')) {
        map.setLayoutProperty('ham-relay-layer', 'visibility', 'visible');
      }
      relayRendered = true;
      map.triggerRepaint();
    }
    return { mutualCount: relay.mutualCount, totalPixels: relay.totalPixels, bounds };
  }

  async function runSingleSiteViewshed() {
    const freqMhz = parseFloat(inputFreq.value) || 146.0;
    const aglM = parseFloat((document.getElementById('input-ham-tx-agl') as HTMLInputElement).value) || 2;
    const site = activeCenter;
    const halfSpan = 0.045;
    const bounds: [number, number, number, number] = [
      site[0] - halfSpan,
      site[1] - halfSpan * 0.85,
      site[0] + halfSpan,
      site[1] + halfSpan * 0.85,
    ];
    const gridSize = 160;
    let demGrid: Float32Array;
    if (allTerrainEntries.length > 0) {
      const patch = await collectElevationPatchForBounds(bounds, '1m', 14, gridSize);
      demGrid = new Float32Array(gridSize * gridSize);
      for (let i = 0; i < demGrid.length; i++) {
        const v = patch.grid[i];
        if (v > -9000 && Number.isFinite(v)) {
          demGrid[i] = v;
        } else {
          const r = Math.floor(i / gridSize);
          const c = i % gridSize;
          const lat = bounds[3] - (r / (gridSize - 1)) * (bounds[3] - bounds[1]);
          const lon = bounds[0] + (c / (gridSize - 1)) * (bounds[2] - bounds[0]);
          demGrid[i] = sampleElevationSync(lon, lat, '1m').elevM ?? syntheticRidgeElev(lon, lat);
        }
      }
    } else {
      demGrid = new Float32Array(gridSize * gridSize);
      for (let y = 0; y < gridSize; y++) {
        const lat = bounds[3] - (y / (gridSize - 1)) * (bounds[3] - bounds[1]);
        for (let x = 0; x < gridSize; x++) {
          const lon = bounds[0] + (x / (gridSize - 1)) * (bounds[2] - bounds[0]);
          demGrid[y * gridSize + x] = sampleElevationSync(lon, lat, '1m').elevM ?? syntheticRidgeElev(lon, lat);
        }
      }
    }

    const maxRadiusM = Math.max(4500, haversineMeters([bounds[0], site[1]], [bounds[2], site[1]]) * 0.48);
    const vsMode: ViewshedMode = freqMhz >= 500 ? '915' : '146';
    const vs = computeViewshedBitmap({
      grid: demGrid,
      width: gridSize,
      height: gridSize,
      bounds,
      obsLon: site[0],
      obsLat: site[1],
      obsHeightM: Math.max(2, aglM),
      targetHeightM: Math.max(2, aglM),
      maxRadiusM,
      mode: vsMode,
      azimuthCount: 360,
      showObstructedRed: false,
      outSize: gridSize,
    });

    // Vivid emerald/lime coverage + amber fringe + clear shadow
    const tinted = new Uint8ClampedArray(vs.rgba.length);
    const halfPx = (gridSize - 1) * 0.5;
    const radiusPx = halfPx * 0.96;
    let clearPx = 0;
    let totalInRadius = 0;
    for (let y = 0; y < gridSize; y++) {
      const dy = y - halfPx;
      for (let x = 0; x < gridSize; x++) {
        const dx = x - halfPx;
        if (dx * dx + dy * dy > radiusPx * radiusPx) continue;
        totalInRadius += 1;
        const i = (y * gridSize + x) * 4;
        const a = vs.rgba[i + 3];
        if (a === 0) continue;
        const g = vs.rgba[i + 1];
        const r = vs.rgba[i];
        if (g > r + 20) {
          // Strong clear LOS -> emerald/lime
          tinted[i] = 52;
          tinted[i + 1] = 232;
          tinted[i + 2] = 112;
          tinted[i + 3] = 215;
          clearPx += 1;
        } else {
          // Marginal Fresnel fringe -> warm amber
          tinted[i] = 250;
          tinted[i + 1] = 180;
          tinted[i + 2] = 36;
          tinted[i + 3] = 185;
        }
      }
    }
    const covPct = ((clearPx / Math.max(1, totalInRadius)) * 100).toFixed(1);
    document.getElementById('val-rf-diff')!.textContent = `Viewshed ${covPct}% clear`;

    if (map.getLayer('ham-relay-layer')) {
      map.setLayoutProperty('ham-relay-layer', 'visibility', 'none');
    }
    const vsSrc = map.getSource('ham-viewshed-overlay') as maplibregl.CanvasSource | undefined;
    const vsCv = (map as unknown as { __hamViewshedCanvas?: HTMLCanvasElement }).__hamViewshedCanvas;
    if (vsSrc && vsCv && drawRgbaToCanvas(vsCv, tinted, gridSize, gridSize)) {
      vsSrc.setCoordinates([
        [bounds[0], bounds[3]],
        [bounds[2], bounds[3]],
        [bounds[2], bounds[1]],
        [bounds[0], bounds[1]],
      ]);
      vsSrc.play();
      vsSrc.pause();
      if (map.getLayer('ham-viewshed-layer')) {
        map.setLayoutProperty('ham-viewshed-layer', 'visibility', 'visible');
      }
      viewshedRendered = true;
      map.triggerRepaint();
    }
    return { coveragePct: Number(covPct), bounds, gridSize };
  }

  function clearAllOverlays(): void {
    setPickMode('none');
    viewshedRendered = false;
    relayRendered = false;
    setMapLayerVis('ham-viewshed-layer', false);
    setMapLayerVis('ham-relay-layer', false);
    const emptyFc = { type: 'FeatureCollection' as const, features: [] };
    for (const srcId of ['ham-gc', 'ham-sota-az', 'ham-greyline', 'ham-aurora', 'ham-foxhunt']) {
      (map.getSource(srcId) as maplibregl.GeoJSONSource | undefined)?.setData(emptyFc);
    }
    greylineVisible = false;
    auroraVisible = false;
    document.getElementById('btn-greyline-toggle')?.setAttribute('aria-pressed', 'false');
    document.getElementById('btn-aurora-toggle')?.setAttribute('aria-pressed', 'false');
    foxBearings = [];
    const foxReadout = document.getElementById('ham-fox-readout');
    if (foxReadout) foxReadout.textContent = '0 bearings plotted';
    fresnel3d.setConfig({ sotaCollarRing: null });
    void runRfPathAnalysis();
  }

  document.getElementById('btn-rf-analyze')!.addEventListener('click', () => {
    setPickMode('none');
    void runRfPathAnalysis();
  });
  document.getElementById('btn-rf-viewshed')?.addEventListener('click', () => {
    setPickMode(pickMode === 'viewshed' ? 'none' : 'viewshed');
    void runSingleSiteViewshed();
  });
  document.getElementById('btn-rf-3d')!.addEventListener('click', (e) => {
    fresnel3dEnabled = !fresnel3dEnabled;
    (e.currentTarget as HTMLButtonElement).setAttribute('aria-pressed', String(fresnel3dEnabled));
    void runRfPathAnalysis();
  });
  document.getElementById('chk-rf-truescale')!.addEventListener('change', () => void runRfPathAnalysis());
  document.getElementById('chk-rf-clutter')!.addEventListener('change', () => void runRfPathAnalysis());
  document.getElementById('btn-rf-relay')!.addEventListener('click', () => {
    if (map.getLayer('ham-viewshed-layer')) {
      map.setLayoutProperty('ham-viewshed-layer', 'visibility', 'none');
    }
    const nextRelay = pickMode === 'relay-a' || pickMode === 'relay-b' ? 'none' : 'relay-a';
    setPickMode(nextRelay);
    void runDualSiteRelay();
  });
  document.getElementById('btn-rf-clear')?.addEventListener('click', () => clearAllOverlays());

  // Tab 2: Horizon, SGP4, NCDXF, Great-Circle & Greyline
  async function computeHorizonLocal() {
    const span = 0.045;
    const b: [number, number, number, number] = [
      Math.max(terrainUnionBounds[0], activeCenter[0] - span),
      Math.max(terrainUnionBounds[1], activeCenter[1] - span),
      Math.min(terrainUnionBounds[2], activeCenter[0] + span),
      Math.min(terrainUnionBounds[3], activeCenter[1] + span),
    ];
    const validBounds: [number, number, number, number] =
      b[2] - b[0] > 0.004 && b[3] - b[1] > 0.004
        ? b
        : [activeCenter[0] - span, activeCenter[1] - span, activeCenter[0] + span, activeCenter[1] + span];
    let grid: Float32Array;
    if (allTerrainEntries.length > 0) {
      const patch = await collectElevationPatchForBounds(validBounds, '1m', 13, 96);
      grid = new Float32Array(96 * 96);
      for (let i = 0; i < grid.length; i++) {
        const v = patch.grid[i];
        grid[i] = v > -9000 && Number.isFinite(v) ? v : 1400;
      }
    } else {
      grid = makeSyntheticDemPatch(validBounds, 96, 96, 2200);
    }
    const res = computeHorizonMask({
      grid,
      width: 96,
      height: 96,
      bounds: validBounds,
      obsLon: activeCenter[0],
      obsLat: activeCenter[1],
      obsHeightM: 5,
      maxRadiusM: 5000,
      azCount: 360,
    });
    lastHorizon = res.samples;
    lastObsElevM = res.obsElevM;
    const pts = res.samples
      .filter((_, i) => i % 5 === 0)
      .map((s) => {
        const r = Math.max(8, 56 - s.elevDeg * 1.1);
        const rad = ((s.azDeg - 90) * Math.PI) / 180;
        return `${(70 + r * Math.cos(rad)).toFixed(1)},${(70 + r * Math.sin(rad)).toFixed(1)}`;
      })
      .join(' ');
    document.getElementById('ham-horizon-svg')!.innerHTML =
      `<svg viewBox="0 0 140 140" role="img" aria-label="360 degree polar horizon chart"><circle cx="70" cy="70" r="56" fill="none" stroke="var(--ham-border)"/><polygon points="${pts}" fill="rgba(248,113,113,0.28)" stroke="var(--ham-accent)" stroke-width="1.5"/></svg>`;
    return res;
  }

  function updateNcdxfDisplay(utcDate = new Date()) {
    const state = getActiveNcdxfBeacon(utcDate);
    const summary = state.bands.map((b) => `${b.freqMhz.toFixed(2)}:${b.beacon.callsign}`).join(' · ');
    document.getElementById('ham-ncdxf-readout')!.textContent = `Slot ${state.slotIndex + 1}/18 (${state.secondsRemainingInSlot}s) · ${summary}`;
    return state;
  }
  updateNcdxfDisplay();

  document.getElementById('btn-horizon-run')!.addEventListener('click', () => void computeHorizonLocal());
  document.getElementById('btn-export-hfta')!.addEventListener('click', async () => {
    if (lastHorizon.length === 0) await computeHorizonLocal();
    triggerDownload('horizon_hfta.pro', exportHftaPro(lastHorizon, lastObsElevM, 5, 'feet'), 'text/plain');
  });
  document.getElementById('btn-export-gpredict')!.addEventListener('click', async () => {
    if (lastHorizon.length === 0) await computeHorizonLocal();
    triggerDownload('horizon_gpredict.hrz', exportGpredictHrz(lastHorizon), 'text/plain');
  });
  const inputGreylineMin = document.getElementById('input-greyline-min') as HTMLInputElement;
  const valGreylineUtc = document.getElementById('val-greyline-utc')!;
  function getSelectedGreylineUtcDate(): Date {
    const mins = Math.max(0, Math.min(1439, Math.round(Number(inputGreylineMin.value) || 0)));
    const hh = Math.floor(mins / 60);
    const mm = mins % 60;
    valGreylineUtc.textContent = `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
    const now = new Date();
    return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), hh, mm, 0));
  }
  function syncGreylineFromScrubber() {
    const utcDate = getSelectedGreylineUtcDate();
    if (greylineVisible) {
      const src = map.getSource('ham-greyline') as maplibregl.GeoJSONSource | undefined;
      src?.setData(buildSolarTerminatorGeoJson(utcDate));
    }
    return utcDate;
  }
  inputGreylineMin.addEventListener('input', () => syncGreylineFromScrubber());
  inputGreylineMin.addEventListener('change', () => syncGreylineFromScrubber());

  document.getElementById('btn-sgp4-run')!.addEventListener('click', async () => {
    if (lastHorizon.length === 0) await computeHorizonLocal();
    const mountedSats = dataClient.getSatellites();
    const chosen = mountedSats.find((s) => (s.tle1 || s.tle_line1) && (s.tle2 || s.tle_line2));
    const tle1 = chosen?.tle1 ?? chosen?.tle_line1 ?? ISS_SAMPLE_TLE1;
    const tle2 = chosen?.tle2 ?? chosen?.tle_line2 ?? ISS_SAMPLE_TLE2;
    const satName = chosen?.name ?? 'ISS (Fallback TLE)';
    const freqMhz = chosen?.downlinkMhz ?? 436.795;
    const startUtc = getSelectedGreylineUtcDate();
    const passes = predictTerrainClippedPasses(
      tle1,
      tle2,
      { lat: activeCenter[1], lon: activeCenter[0], elevM: lastObsElevM },
      lastHorizon,
      startUtc,
      12,
      30,
      freqMhz,
    );
    document.getElementById('ham-sgp4-list')!.textContent =
      passes.length > 0
        ? `${satName}: ${passes.length} passes · Next MAX ${passes[0].maxElevDeg}° at ${passes[0].maxUtc}`
        : `${satName}: 0 terrain-cleared passes in next 12h`;
  });

  document.getElementById('btn-gc-run')!.addEventListener('click', () => {
    const rawTarget = (document.getElementById('input-gc-grid') as HTMLInputElement).value;
    const parsedTarget = parseTargetCoordInput(rawTarget);
    if (!parsedTarget) {
      document.getElementById('ham-gc-readout')!.textContent =
        'Invalid target: enter Maidenhead (e.g. FN31pr) or lat,lon';
      return;
    }
    const gc = computeGreatCirclePath(activeCenter, parsedTarget);
    document.getElementById('ham-gc-readout')!.textContent =
      `SP ${gc.shortPathTrueDeg.toFixed(1)}°T / ${gc.shortPathMagDeg.toFixed(1)}°M · LP ${gc.longPathTrueDeg.toFixed(1)}°T · ${gc.distanceKm.toFixed(0)} km`;
    const src = map.getSource('ham-gc') as maplibregl.GeoJSONSource | undefined;
    src?.setData({ type: 'FeatureCollection', features: [gc.shortPathGeoJson] });
  });

  document.getElementById('btn-greyline-toggle')!.addEventListener('click', (e) => {
    greylineVisible = !greylineVisible;
    (e.currentTarget as HTMLButtonElement).setAttribute('aria-pressed', String(greylineVisible));
    const utcDate = getSelectedGreylineUtcDate();
    const src = map.getSource('ham-greyline') as maplibregl.GeoJSONSource | undefined;
    src?.setData(greylineVisible ? buildSolarTerminatorGeoJson(utcDate) : { type: 'FeatureCollection', features: [] });
  });

  document.getElementById('btn-aurora-toggle')!.addEventListener('click', (e) => {
    auroraVisible = !auroraVisible;
    (e.currentTarget as HTMLButtonElement).setAttribute('aria-pressed', String(auroraVisible));
    const src = map.getSource('ham-aurora') as maplibregl.GeoJSONSource | undefined;
    src?.setData(auroraVisible ? AURORAL_OVAL_GEOJSON : { type: 'FeatureCollection', features: [] });
  });

  // Tab 3: Grids & SOTA AZ
  document.getElementById('select-grid-level')!.addEventListener('change', (e) => {
    gridLevel = Number((e.currentTarget as HTMLSelectElement).value) as MaidenheadLength;
    updateGridOverlay();
    updateTelemetryStrip();
  });
  document.getElementById('btn-grid-toggle')!.addEventListener('click', (e) => {
    gridVisible = !gridVisible;
    const btn = e.currentTarget as HTMLButtonElement;
    btn.setAttribute('aria-pressed', String(gridVisible));
    btn.textContent = gridVisible ? 'Grid: ON' : 'Grid: OFF';
    updateGridOverlay();
  });
  document.getElementById('btn-sota-az')!.addEventListener('click', async () => {
    const b: [number, number, number, number] = [
      activeCenter[0] - 0.01,
      activeCenter[1] - 0.01,
      activeCenter[0] + 0.01,
      activeCenter[1] + 0.01,
    ];
    let patch: Float32Array;
    if (allTerrainEntries.length > 0) {
      const p = await collectElevationPatchForBounds(b, '1m', 14, 128);
      patch = new Float32Array(128 * 128);
      for (let i = 0; i < patch.length; i++) {
        const v = p.grid[i];
        patch[i] = v > -9000 && Number.isFinite(v) ? v : 1400;
      }
    } else {
      patch = makeSyntheticDemPatch(b, 128, 128, 2400);
    }
    const az = computeSotaActivationZone(patch, b, 128, 128, activeCenter[0], activeCenter[1], 150);
    document.getElementById('ham-sota-readout')!.textContent =
      `Peak ${az.peakElevM.toFixed(1)}m · Cutoff ${az.cutoffElevM.toFixed(1)}m · Area ${Math.round(az.areaSqM)} m² (${az.areaAcres.toFixed(2)} ac)`;
    const src = map.getSource('ham-sota-az') as maplibregl.GeoJSONSource | undefined;
    src?.setData({ type: 'FeatureCollection', features: [az.polygonGeoJson] });
    fresnel3d.setConfig({ sotaCollarRing: az.boundaryRing, sotaCollarElevM: az.cutoffElevM });
  });
  document.getElementById('btn-pota-check')!.addEventListener('click', async () => {
    const potaStations = await dataClient.queryStations({ kinds: ['pota'] });
    const boundaryPacks = composer.getEntriesByKind('boundaries');
    const status = await dataClient.probeBackend();
    if (potaStations.length === 0) {
      document.getElementById('ham-sota-readout')!.textContent =
        `0 POTA parks in active ${status.backend} index · Boundaries packs: ${boundaryPacks.length} · Point-Only (Verify Locally)`;
      return;
    }
    const verifiedCount = potaStations.filter(
      (s) => s.pointOnly === false && boundaryPacks.length > 0,
    ).length;
    const pointOnlyCount = potaStations.length - verifiedCount;
    const sample = potaStations[0];
    const badge =
      pointOnlyCount > 0 || boundaryPacks.length === 0
        ? 'Point-Only (Verify Locally)'
        : 'Verified Public-Land Polygon';
    document.getElementById('ham-sota-readout')!.textContent =
      `POTA ${sample.callsign || sample.name}: ${potaStations.length} parks (${verifiedCount} polygon, ${pointOnlyCount} point-only, ${boundaryPacks.length} boundary packs) · ${badge}`;
  });

  // Tab 4: Reachable from Here & Callsign Lookup
  const inputRadius = document.getElementById('input-reach-radius') as HTMLInputElement;
  inputRadius.addEventListener('input', () => {
    document.getElementById('val-reach-radius')!.textContent = `${inputRadius.value} km`;
  });

  async function runReachableFromHere() {
    const pool = await dataClient.queryStations();
    const mergedPool = pool.length > 0 ? pool : lastStations;
    const decl = computeWmm2025DeclinationDeg(activeCenter[1], activeCenter[0]);
    const res = await analyzeReachableStations(
      {
        observerLon: activeCenter[0],
        observerLat: activeCenter[1],
        observerAglM: 2,
        radiusKm: Number(inputRadius.value) || 50,
        freqMhz: parseFloat(inputFreq.value) || 146.0,
        declDeg: decl,
      },
      mergedPool,
      (lonA, latA, lonB, latB, steps = 32) =>
        Array.from({ length: steps }, (_, i) => {
          const t = i / (steps - 1);
          const lo = lonA + (lonB - lonA) * t;
          const la = latA + (latB - latA) * t;
          return sampleElevationSync(lo, la, '1m').elevM ?? syntheticRidgeElev(lo, la);
        }),
    );
    const tbody = document.getElementById('ham-reachable-tbody')!;
    const rows = res.map((r) => {
      const tr = document.createElement('tr');
      const td1 = document.createElement('td');
      td1.textContent = r.callsign || r.name;
      const td2 = document.createElement('td');
      td2.textContent = r.status;
      const td3 = document.createElement('td');
      td3.textContent = `${r.distKm} km / ${Math.round(r.magBearingDeg)}°M`;
      const td4 = document.createElement('td');
      td4.textContent = `${r.freqMhz ?? '--'} (${r.fadeMarginDb} dB)`;
      tr.replaceChildren(td1, td2, td3, td4);
      return tr;
    });
    tbody.replaceChildren(...rows);
    return res;
  }

  document.getElementById('btn-reachable-run')!.addEventListener('click', () => void runReachableFromHere());
  document.getElementById('btn-callsign-search')!.addEventListener('click', async () => {
    const q = (document.getElementById('input-callsign-q') as HTMLInputElement).value;
    const hits = await dataClient.lookupCallsign(q);
    document.getElementById('ham-callsign-results')!.innerHTML =
      hits.length > 0
        ? hits.map((h) => `<div><strong>${escapeHtml(h.callsign)}</strong> · ${escapeHtml(h.name)} (${escapeHtml(h.country)})</div>`).join('')
        : 'No local matches found';
  });

  // Tab 5: Foxhunt & BYO CHIRP I/O
  document.getElementById('btn-fox-add')!.addEventListener('click', () => {
    const brg = parseFloat((document.getElementById('input-fox-brg') as HTMLInputElement).value) || 0;
    const bw = parseFloat((document.getElementById('input-fox-bw') as HTMLInputElement).value) || 8;
    foxBearings.push({
      id: `OBS-${foxBearings.length + 1}`,
      lon: activeCenter[0] + (foxBearings.length - 1) * 0.015,
      lat: activeCenter[1] - 0.01,
      bearingDeg: brg,
      isMagnetic: false,
      beamwidthDeg: bw,
      weight: 1.0,
    });
    document.getElementById('ham-fox-readout')!.textContent = `${foxBearings.length} bearings plotted`;
  });

  document.getElementById('btn-fox-solve')!.addEventListener('click', async () => {
    if (foxBearings.length === 0) {
      foxBearings = [
        { id: 'OBS-1', lon: activeCenter[0] - 0.02, lat: activeCenter[1] - 0.02, bearingDeg: 45, isMagnetic: false, beamwidthDeg: 8, weight: 1 },
        { id: 'OBS-2', lon: activeCenter[0] + 0.02, lat: activeCenter[1] - 0.02, bearingDeg: 315, isMagnetic: false, beamwidthDeg: 8, weight: 1 },
        { id: 'OBS-3', lon: activeCenter[0] - 0.02, lat: activeCenter[1] + 0.02, bearingDeg: 135, isMagnetic: false, beamwidthDeg: 8, weight: 1 },
      ];
    }
    const rawB: [number, number, number, number] = [
      activeCenter[0] - 0.04,
      activeCenter[1] - 0.04,
      activeCenter[0] + 0.04,
      activeCenter[1] + 0.04,
    ];
    const b: [number, number, number, number] = [
      Math.max(terrainUnionBounds[0], rawB[0]),
      Math.max(terrainUnionBounds[1], rawB[1]),
      Math.min(terrainUnionBounds[2], rawB[2]),
      Math.min(terrainUnionBounds[3], rawB[3]),
    ];
    const foxBounds: [number, number, number, number] =
      b[2] - b[0] > 0.005 && b[3] - b[1] > 0.005 ? b : rawB;
    const useTerrainMask = (document.getElementById('chk-fox-terrain') as HTMLInputElement).checked;
    let terrainMasks: Map<string, Uint8Array> | undefined;
    if (useTerrainMask && allTerrainEntries.length > 0) {
      const gridSize = 64;
      const patch = await collectElevationPatchForBounds(foxBounds, '1m', 13, gridSize);
      const demGrid = new Float32Array(gridSize * gridSize);
      for (let i = 0; i < demGrid.length; i++) {
        const v = patch.grid[i];
        demGrid[i] = v > -9000 && Number.isFinite(v) ? v : 1400;
      }
      terrainMasks = new Map<string, Uint8Array>();
      for (const fb of foxBearings) {
        const vs = computeViewshedBitmap({
          grid: demGrid,
          width: gridSize,
          height: gridSize,
          bounds: foxBounds,
          obsLon: fb.lon,
          obsLat: fb.lat,
          obsHeightM: 5,
          targetHeightM: 5,
          maxRadiusM: 6000,
          mode: '146',
          azimuthCount: 180,
          showObstructedRed: false,
          outSize: gridSize,
        });
        const mask = new Uint8Array(gridSize * gridSize);
        for (let i = 0; i < mask.length; i++) {
          mask[i] = vs.rgba[i * 4 + 3] > 0 ? 1 : 0;
        }
        terrainMasks.set(fb.id, mask);
      }
    }
    const sol = computeFoxhuntHeatmap(foxBearings, foxBounds, terrainMasks ? 64 : 96, terrainMasks, true);
    const maskTag = useTerrainMask ? ' · Terrain-Mask ON' : '';
    document.getElementById('ham-fox-readout')!.textContent =
      `Centroid ${sol.centroid[1].toFixed(4)}, ${sol.centroid[0].toFixed(4)} · 1σ ${sol.sigmaSemiMajorM}m${maskTag}`;
    const foxFeatures: GeoJSON.Feature[] = foxBearings.map((fb) => {
      const rad = (fb.bearingDeg * Math.PI) / 180;
      const endLon = fb.lon + Math.sin(rad) * 0.04;
      const endLat = fb.lat + Math.cos(rad) * 0.04;
      return {
        type: 'Feature',
        properties: { id: fb.id },
        geometry: { type: 'LineString', coordinates: [[fb.lon, fb.lat], [endLon, endLat]] },
      };
    });
    foxFeatures.push({
      type: 'Feature',
      properties: { kind: 'centroid' },
      geometry: { type: 'Point', coordinates: sol.centroid },
    });
    (map.getSource('ham-foxhunt') as maplibregl.GeoJSONSource | undefined)?.setData({
      type: 'FeatureCollection',
      features: foxFeatures,
    });
  });

  document.getElementById('input-byo-csv')!.addEventListener('change', async (e) => {
    const file = (e.currentTarget as HTMLInputElement).files?.[0];
    if (!file) return;
    const text = await file.text();
    if (text.toUpperCase().includes('RADIO_ID')) {
      const users = parseRadioIdUserCsv(text);
      await dataClient.byoStore.saveDmrUsers(users);
      document.getElementById('ham-io-status')!.textContent = `Imported ${users.length} local BYO DMR IDs`;
    } else {
      const chans = parseChirpCsv(text);
      await dataClient.byoStore.saveChannels(chans);
      lastStations = [...activeStations, ...byoChannelsToStations(chans)];
      document.getElementById('ham-io-status')!.textContent = `Imported ${chans.length} local_byo CHIRP channels`;
    }
  });

  document.getElementById('btn-export-chirp')!.addEventListener('click', () => {
    triggerDownload('nosignal_reachable_chirp.csv', exportChirpCsv(lastStations), 'text/csv');
  });
  document.getElementById('btn-export-atak')!.addEventListener('click', () => {
    triggerDownload('nosignal_ham_atak.zip', buildAtakDataPackageZip(lastStations), 'application/zip');
  });
  document.getElementById('btn-export-gpx')!.addEventListener('click', () => {
    triggerDownload('nosignal_ham_stations.gpx', exportStationsGpx(lastStations), 'application/gpx+xml');
  });

  // Deterministic Offline Verification Hook
  const hamDemo = {
    getState: () => {
      const vsCv = (map as unknown as { __hamViewshedCanvas?: HTMLCanvasElement }).__hamViewshedCanvas;
      const rlCv = (map as unknown as { __hamRelayCanvas?: HTMLCanvasElement }).__hamRelayCanvas;
      const countNonZeroAlpha = (cv?: HTMLCanvasElement): number => {
        if (!cv || cv.width <= 1 || cv.height <= 1) return 0;
        const ctx = cv.getContext('2d');
        if (!ctx) return 0;
        const data = ctx.getImageData(0, 0, cv.width, cv.height).data;
        let cnt = 0;
        for (let i = 3; i < data.length; i += 4) if (data[i] > 0) cnt++;
        return cnt;
      };
      return {
        theme: document.body.dataset.theme,
        oledMode: document.body.dataset.oledMode === 'true',
        glovedMode: document.body.dataset.glovedMode === 'true',
        disableBlur: document.body.dataset.disableBlur === 'true',
        grid8: document.getElementById('ham-hud-grid')?.textContent,
        band: document.getElementById('ham-hud-band')?.textContent,
        pickMode,
        activeCenter: [...activeCenter],
        activeTarget: [...activeTarget],
        viewshedRendered,
        viewshedVisible: map.getLayer('ham-viewshed-layer')
          ? map.getLayoutProperty('ham-viewshed-layer', 'visibility') !== 'none'
          : false,
        viewshedNonZeroPixels: countNonZeroAlpha(vsCv),
        relayRendered,
        relayVisible: map.getLayer('ham-relay-layer')
          ? map.getLayoutProperty('ham-relay-layer', 'visibility') !== 'none'
          : false,
        relayNonZeroPixels: countNonZeroAlpha(rlCv),
        imageryVisible: imageryLayerIds.length > 0 && map.getLayer(imageryLayerIds[0])
          ? map.getLayoutProperty(imageryLayerIds[0], 'visibility') !== 'none'
          : false,
        trailsVisible: map.getLayer('ham-trails-line')
          ? map.getLayoutProperty('ham-trails-line', 'visibility') !== 'none'
          : false,
        webglErrors: [...webglErrors],
        mapErrors: [...mapErrors],
      };
    },
    setThemeMode,
    setGlovedMode,
    selectTab,
    analyzeRfPath: runRfPathAnalysis,
    runSingleSiteViewshed,
    runDualSiteRelay,
    clearAllOverlays,
    getFresnel3dDiagnostics: () => fresnel3d.getDiagnostics(),
    computeHorizon: computeHorizonLocal,
    getNcdxfState: (iso?: string) => updateNcdxfDisplay(iso ? new Date(iso) : new Date()),
    runReachableFromHere,
    lookupCallsign: (q: string) => dataClient.lookupCallsign(q),
    importChirpCsv: async (csvText: string) => {
      const chans = parseChirpCsv(csvText);
      await dataClient.byoStore.saveChannels(chans);
      lastStations = [...activeStations, ...byoChannelsToStations(chans)];
      return chans;
    },
    exportChirpCsv: () => exportChirpCsv(lastStations),
    exportAtakZip: () => Array.from(buildAtakDataPackageZip(lastStations)),
    computeSotaAz: () => {
      const b: [number, number, number, number] = [
        activeCenter[0] - 0.01,
        activeCenter[1] - 0.01,
        activeCenter[0] + 0.01,
        activeCenter[1] + 0.01,
      ];
      return computeSotaActivationZone(makeSyntheticDemPatch(b, 128, 128, 2400), b, 128, 128, activeCenter[0], activeCenter[1], 150);
    },
  };

  (window as unknown as { __NOSIGNALMAPS_HAM_DEMO__: typeof hamDemo }).__NOSIGNALMAPS_HAM_DEMO__ = hamDemo;
}

void bootstrapHamUi();
