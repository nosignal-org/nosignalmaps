/**
 * NoSignalMaps Topo — Minimalist flat-2D offline topographic field sheet (< 2.0 MB UI ZIM).
 *
 * Composes dynamically over immutable `--data-only` ZIM packs discovered by CatalogComposer:
 *   - openmapzim_world_base.zim (z0-z6 global basemap)
 *   - terrazim_*.zim (0.1 m Terrain-RGB -> soft paper hillshade + live vector contours)
 *   - rf_clutter_*.zim (ESA WorldCover 10 m -> pale woodland, wetland, rock, urban tint)
 *   - nosignal_trails_*.zim / terrazim_trails_*.zim (dashed trails & forest roads)
 *   - nosignal_lands_*.zim (public lands & open parcels)
 *   - streetzim_*.zim (flat 2D charcoal roads & buildings)
 *   - terrazim_imagery_*.zim / nosignal_imagery_*.zim (optional satellite toggle)
 */
import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import type { FeatureCollection } from 'geojson';
import './topo_styles.css';

import {
  buildLandcoverTileUrl,
  getLandcoverZoomRange,
  registerLandcoverArchives,
} from '../../protocol/landcover_proto';
import {
  buildTerrainReliefUrl,
  getActiveTerrainUhdStatusAt,
  registerTerrainArchives,
  sampleElevationAndSlope,
  sampleElevationSync,
  setReliefThemeMode,
  type ReliefThemeMode,
  type TerrainProtocolOpts,
} from '../../protocol/terrain_relief_proto';
import { BOUNDARIES_LAYER_IDS, BoundariesZimBridge } from '../boundaries_bridge';
import { CatalogComposer, type CatalogLayerEntry } from '../catalog_composer';
import { exportGpx, parseTrackImport } from '../gpx_kml_io';
import { computeWmm2025DeclinationDeg, formatDeclination, formatLatLon, toMGRS } from '../mgrs_wmm';
import {
  attachStreetZimVectorLayers,
  STREETZIM_MVT_LAYER_IDS,
  StreetZimBridge,
} from '../streetzim_bridge';
import { TRAILS_LAYER_IDS, TrailsZimBridge } from '../trails_bridge';
import { buildMgrsGridGeoJson } from './mgrs_grid';
import {
  buildContourTileUrl,
  ensureTopoContourDemSource,
  getContourPalette,
  setContourSmoothLidar,
  type ContourDensity,
  type ContourUnits,
} from './topo_contours';

const THEMES: ReliefThemeMode[] = ['day', 'dim-night', 'red-light'];
const THEME_LABELS: Record<ReliefThemeMode, string> = {
  day: 'Paper',
  'dim-night': 'Night',
  'red-light': 'Red OLED',
};

type CoordFormat = 'MGRS' | 'DD' | 'DMS' | 'UTM';
const COORD_FORMATS: readonly CoordFormat[] = ['MGRS', 'DD', 'DMS', 'UTM'];

const EMPTY_FC: FeatureCollection = { type: 'FeatureCollection', features: [] };

interface TopoState {
  theme: ReliefThemeMode;
  units: ContourUnits;
  density: ContourDensity;
  coordFormat: CoordFormat;
  smoothLidar: boolean;
  hillshadeOpacity: number;
  woodlandOpacity: number;
  imageryOpacity: number;
  gloved: boolean;
  showContours: boolean;
  showWoodland: boolean;
  showTrails: boolean;
  showWater: boolean;
  showMgrs: boolean;
  showImagery: boolean;
  showBoundaries: boolean;
  showStreetzim: boolean;
  showFootprints: boolean;
  measuring: boolean;
  version: number;
}

const state: TopoState = {
  theme: 'day',
  units: 'ft',
  density: 'standard',
  coordFormat: 'MGRS',
  smoothLidar: true,
  hillshadeOpacity: 0.65,
  woodlandOpacity: 0.55,
  imageryOpacity: 0.75,
  gloved: false,
  showContours: true,
  showWoodland: true,
  showTrails: true,
  showWater: true,
  showMgrs: true,
  showImagery: false,
  showBoundaries: false,
  showStreetzim: true,
  showFootprints: true,
  measuring: false,
  version: 1,
};

function forwardBearingDeg(a: [number, number], b: [number, number]): number {
  const lat1 = (a[1] * Math.PI) / 180;
  const lat2 = (b[1] * Math.PI) / 180;
  const dLon = ((b[0] - a[0]) * Math.PI) / 180;
  const y = Math.sin(dLon) * Math.cos(lat2);
  const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dLon);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

function formatDmsAxis(val: number, posHemi: string, negHemi: string): string {
  const hemi = val >= 0 ? posHemi : negHemi;
  const abs = Math.abs(val);
  const deg = Math.floor(abs);
  const minFloat = (abs - deg) * 60;
  const min = Math.floor(minFloat);
  const sec = (minFloat - min) * 60;
  return `${deg}°${String(min).padStart(2, '0')}'${sec.toFixed(1).padStart(4, '0')}"${hemi}`;
}

function formatDMS(lat: number, lon: number): string {
  return `${formatDmsAxis(lat, 'N', 'S')} ${formatDmsAxis(lon, 'E', 'W')}`;
}

function formatUTM(latDeg: number, lonDeg: number): string {
  if (!Number.isFinite(latDeg) || !Number.isFinite(lonDeg) || latDeg < -80 || latDeg > 84) return '--';
  const WGS84_A = 6378137.0;
  const WGS84_F = 1 / 298.257223563;
  const WGS84_E2 = 2 * WGS84_F - WGS84_F * WGS84_F;
  const WGS84_EP2 = WGS84_E2 / (1 - WGS84_E2);
  const K0 = 0.9996;
  const lonNorm = ((((lonDeg + 180) % 360) + 360) % 360) - 180;
  const zone = Math.max(1, Math.min(60, Math.floor((lonNorm + 180) / 6) + 1));
  const latRad = (latDeg * Math.PI) / 180;
  const lonRad = (lonNorm * Math.PI) / 180;
  const lon0Rad = (((zone - 1) * 6 - 180 + 3) * Math.PI) / 180;
  const sinLat = Math.sin(latRad);
  const cosLat = Math.cos(latRad);
  const tanLat = Math.tan(latRad);
  const N = WGS84_A / Math.sqrt(1 - WGS84_E2 * sinLat * sinLat);
  const T = tanLat * tanLat;
  const C = WGS84_EP2 * cosLat * cosLat;
  const A = cosLat * (lonRad - lon0Rad);
  const M =
    WGS84_A *
    ((1 - WGS84_E2 / 4 - (3 * WGS84_E2 ** 2) / 64 - (5 * WGS84_E2 ** 3) / 256) * latRad -
      ((3 * WGS84_E2) / 8 + (3 * WGS84_E2 ** 2) / 32 + (45 * WGS84_E2 ** 3) / 1024) * Math.sin(2 * latRad) +
      ((15 * WGS84_E2 ** 2) / 256 + (45 * WGS84_E2 ** 3) / 1024) * Math.sin(4 * latRad) -
      ((35 * WGS84_E2 ** 3) / 3072) * Math.sin(6 * latRad));
  const easting =
    K0 * N * (A + ((1 - T + C) * A ** 3) / 6 + ((5 - 18 * T + T * T + 72 * C - 58 * WGS84_EP2) * A ** 5) / 120) + 500000;
  let northing =
    K0 * (M + N * tanLat * ((A * A) / 2 + ((5 - T + 9 * C + 4 * C * C) * A ** 4) / 24 + ((61 - 58 * T + T * T + 600 * C - 330 * WGS84_EP2) * A ** 6) / 720));
  if (latDeg < 0) northing += 10000000;
  const hemi = latDeg >= 0 ? 'N' : 'S';
  return `${zone}${hemi} ${Math.round(easting)}E ${Math.round(northing)}N`;
}

function formatCoordByMode(lat: number, lon: number, mode: CoordFormat): string {
  if (mode === 'DD') return formatLatLon(lat, lon);
  if (mode === 'DMS') return formatDMS(lat, lon);
  if (mode === 'UTM') return formatUTM(lat, lon);
  return toMGRS(lat, lon, 4);
}

function haversineMeters(a: [number, number], b: [number, number]): number {
  const R = 6371008.8;
  const dLat = ((b[1] - a[1]) * Math.PI) / 180;
  const dLon = ((b[0] - a[0]) * Math.PI) / 180;
  const lat1 = (a[1] * Math.PI) / 180;
  const lat2 = (b[1] * Math.PI) / 180;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
}

function showToast(msg: string): void {
  const el = document.getElementById('topo-toast');
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
  window.setTimeout(() => {
    if (el.textContent === msg) el.hidden = true;
  }, 2200);
}

function bgColorForTheme(theme: ReliefThemeMode): string {
  if (theme === 'red-light') return '#000000';
  if (theme === 'dim-night') return '#0e141b';
  return '#ede9dc';
}

function waterColorForTheme(theme: ReliefThemeMode): string {
  if (theme === 'red-light') return '#450a0a';
  if (theme === 'dim-night') return '#1e3a5f';
  return '#4b9bd1';
}

function trailPaletteForTheme(theme: ReliefThemeMode): {
  highway: string;
  fireroad: string;
  path: string;
  casing: string;
} {
  if (theme === 'red-light') {
    return { highway: '#fca5a5', fireroad: '#ef4444', path: '#dc2626', casing: '#000000' };
  }
  if (theme === 'dim-night') {
    return { highway: '#e2e8f0', fireroad: '#cbd5e1', path: '#f59e0b', casing: '#0e141b' };
  }
  return { highway: '#4b443b', fireroad: '#5c5246', path: '#2e2720', casing: '#faf7f0' };
}

function mgrsColorForTheme(theme: ReliefThemeMode): { line: string; text: string; halo: string } {
  if (theme === 'red-light') {
    return { line: 'rgba(220, 38, 38, 0.28)', text: '#ef4444', halo: '#000000' };
  }
  if (theme === 'dim-night') {
    return { line: 'rgba(148, 163, 184, 0.22)', text: '#94a3b8', halo: '#0e141b' };
  }
  return { line: 'rgba(34, 72, 112, 0.25)', text: '#244b75', halo: 'rgba(250, 248, 242, 0.86)' };
}

function buildFootprintsFc(entries: CatalogLayerEntry[]): FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: entries
      .filter((e) => e.layerKind === 'terrazim' && e.bounds)
      .map((e) => {
        const [w, s, ex, n] = e.bounds!;
        return {
          type: 'Feature' as const,
          properties: { title: e.title, region: e.region ?? e.id },
          geometry: {
            type: 'Polygon' as const,
            coordinates: [[[w, s], [ex, s], [ex, n], [w, n], [w, s]]],
          },
        };
      }),
  };
}

function formatElev(elevM: number | null): string {
  if (elevM === null || !Number.isFinite(elevM)) return '--';
  if (state.units === 'ft') return `${Math.round(elevM * 3.28084).toLocaleString()} ft`;
  return `${Math.round(elevM).toLocaleString()} m`;
}

async function boot(): Promise<void> {
  const baseUrl = window.location.href;
  const composer = new CatalogComposer(baseUrl);
  const catalogEntries = await composer.discover();

  const terrainEntries = catalogEntries.filter((e) => e.layerKind === 'terrazim' && e.bounds);
  const basemapEntry = catalogEntries.find((e) => e.layerKind === 'basemap');
  const clutterEntries = catalogEntries.filter((e) => e.layerKind === 'landcover' || e.layerKind === 'rf_clutter');
  const trailEntries = catalogEntries.filter((e) => e.layerKind === 'trails');
  const imageryEntries = catalogEntries.filter((e) => e.layerKind === 'imagery');
  const boundaryEntries = catalogEntries.filter((e) => e.layerKind === 'boundaries');

  // Register terrain archives (Terrain-RGB source for paper hillshade + vector contours, incl. z16-z17 UHD add-ons)
  const terrainOpts: TerrainProtocolOpts[] = terrainEntries.map((e) => ({
    baseUrl: new URL(e.contentBase, baseUrl).href,
    bounds: e.bounds!,
    lidarUrl: e.sources?.terrainLidar ?? e.sources?.lidar ?? 'tiles/terrain-lidar/{z}/{x}/{y}.webp',
    baseTerrainUrl: e.sources?.terrainBase ?? e.sources?.baseTerrain ?? 'tiles/terrain-base/{z}/{x}/{y}.webp',
    lidarMinZoom: e.lidarMinZoom ?? 14,
    lidarMaxZoom: e.lidarMaxZoom ?? 15,
    uhdBounds: e.uhdBounds,
    uhdBoxes: e.uhdBoxes,
    uhdLidarMaxZoom: e.uhdLidarMaxZoom,
    layerKind: e.layerType === 'terrain-uhd' || e.tier === 'terrain-uhd' ? 'terrain-uhd' : e.layerKind,
    baseMaxZoom: e.baseMaxZoom ?? 13,
    minZoom: e.minZoom ?? 8,
  }));
  registerTerrainArchives(terrainOpts);

  // Register ESA WorldCover landcover archives (also supports legacy rf_clutter)
  registerLandcoverArchives(
    clutterEntries.map((e) => ({
      baseUrl: new URL(e.contentBase, baseUrl).href,
      bounds: e.bounds,
      tileTemplate: e.sources?.landcover ?? e.sources?.rfClutter ?? 'tiles/rf-clutter/{z}/{x}/{y}.png',
      minZoom: e.minZoom ?? 6,
      maxZoom: e.maxZoom ?? 13,
    })),
  );

  const minDemZoom = terrainOpts.length > 0
    ? Math.min(...terrainOpts.map((t) => t.minZoom ?? 8))
    : 8;
  const maxDemZoom = terrainOpts.length > 0
    ? Math.max(
        ...terrainOpts.map((t) =>
          Math.max(t.uhdLidarMaxZoom ?? 0, t.lidarMaxZoom ?? 13, t.baseMaxZoom ?? 13),
        ),
      )
    : 13;
  ensureTopoContourDemSource(maxDemZoom, state.smoothLidar);

  // Initial center: first non-UHD terrain pack or CONUS overview
  let initialCenter: [number, number] = [-98.5, 39.5];
  let initialZoom = 4.2;
  const isUhdEntry = (e: CatalogLayerEntry) =>
    e.layerType === 'terrain-uhd' || e.tier === 'terrain-uhd' || (e.minZoom ?? 8) >= 16;
  const preferredTerrain =
    terrainEntries.find((e) => !isUhdEntry(e) && (e.id.includes('pisgah') || e.id.includes('yosemite'))) ??
    terrainEntries.find((e) => !isUhdEntry(e)) ??
    terrainEntries[0];
  if (preferredTerrain?.center) {
    initialCenter = preferredTerrain.center;
    initialZoom = minDemZoom >= 16
      ? Math.max(16, preferredTerrain.zoom ?? 16)
      : Math.min(13.2, Math.max(10.5, preferredTerrain.zoom ?? 12.2));
  } else if (preferredTerrain?.bounds) {
    const [w, s, e, n] = preferredTerrain.bounds;
    initialCenter = [(w + e) * 0.5, (s + n) * 0.5];
    initialZoom = minDemZoom >= 16
      ? 16
      : Math.max(6.5, Math.min(12.8, Math.abs(e - w) < 1 ? 12.5 : 8.5));
  }

  // Load trails & hydrography from preferred terrain if available
  const trailsBridge = new TrailsZimBridge(baseUrl);
  const combinedTrailsFeatures: FeatureCollection['features'] = [];
  for (const te of trailEntries.slice(0, 4)) {
    try {
      const st = await trailsBridge.init({ siblingConfigUrl: te.mapConfigUrl, skipSpeculativeProbes: true });
      if (st.loaded) combinedTrailsFeatures.push(...trailsBridge.getGeoJson().features);
    } catch {
      // Optional offline layer
    }
  }
  const trailsFc: FeatureCollection = { type: 'FeatureCollection', features: combinedTrailsFeatures };

  // Hydrography from first available terrain packs
  const hydroFeatures: FeatureCollection['features'] = [];
  for (const te of terrainEntries.slice(0, 4)) {
    const hRel = te.sources?.hydrography;
    if (!hRel) continue;
    try {
      const hUrl = new URL(hRel, new URL(te.contentBase, baseUrl).href).href;
      const resp = await fetch(hUrl);
      if (resp.ok) {
        const fc = (await resp.json()) as FeatureCollection;
        if (Array.isArray(fc.features)) hydroFeatures.push(...fc.features);
      }
    } catch {
      // Optional offline layer
    }
  }
  const hydroFc: FeatureCollection = { type: 'FeatureCollection', features: hydroFeatures };

  // Boundaries bridge (optional Public Lands / Open Parcels)
  const boundariesBridge = new BoundariesZimBridge(baseUrl);
  const firstBoundary = boundaryEntries[0];

  const cPal = getContourPalette(state.theme);
  const tPal = trailPaletteForTheme(state.theme);
  const mPal = mgrsColorForTheme(state.theme);
  const lcZoom = getLandcoverZoomRange();

  const reliefUrl = buildTerrainReliefUrl({
    mode: 'topo_paper',
    compareTier: '1m',
    sunAzimuthDeg: 315,
    sunElevationDeg: 42,
    exaggeration: 1.6,
    multiDir: true,
    minElevM: 0,
    maxElevM: 4000,
    version: state.version,
    castShadows: false,
    themeMode: state.theme,
  });

  const contourUrl = buildContourTileUrl(
    { units: state.units, density: state.density, smoothLidar: state.smoothLidar, maxDemZoom },
    state.version,
  );

  const sources: Record<string, maplibregl.SourceSpecification> = {
    'topo-footprints': { type: 'geojson', data: buildFootprintsFc(catalogEntries) },
    'topo-hydro': { type: 'geojson', data: hydroFc },
    'topo-trails': { type: 'geojson', data: trailsFc },
    'topo-mgrs-lines': { type: 'geojson', data: EMPTY_FC },
    'topo-mgrs-labels': { type: 'geojson', data: EMPTY_FC },
    'topo-measure': { type: 'geojson', data: EMPTY_FC },
    'topo-tracks': { type: 'geojson', data: EMPTY_FC },
  };

  if (basemapEntry) {
    const bmBase = new URL(basemapEntry.contentBase, baseUrl).href;
    const bmTpl = basemapEntry.sources?.basemap ?? 'tiles/basemap/{z}/{x}/{y}.webp';
    sources['topo-basemap'] = {
      type: 'raster',
      tiles: [new URL(bmTpl, bmBase).href.replace(/%7B([zxy])%7D/gi, '{$1}')],
      tileSize: 256,
      minzoom: basemapEntry.minZoom ?? 0,
      maxzoom: basemapEntry.maxZoom ?? 6,
    };
  }

  if (terrainOpts.length > 0) {
    const reliefMaxZ = Math.max(16, Math.min(17, maxDemZoom));
    const contourMaxZ = Math.max(15, Math.min(17, maxDemZoom));
    sources['topo-relief'] = {
      type: 'raster',
      tiles: [reliefUrl],
      tileSize: 256,
      minzoom: Math.min(Math.max(6, minDemZoom), reliefMaxZ),
      maxzoom: reliefMaxZ,
    };
    sources['topo-contours'] = {
      type: 'vector',
      tiles: [contourUrl],
      minzoom: Math.min(Math.max(9, minDemZoom), contourMaxZ),
      maxzoom: contourMaxZ,
    };
  }

  if (clutterEntries.length > 0) {
    sources['topo-clutter'] = {
      type: 'raster',
      tiles: [buildLandcoverTileUrl(state.theme, state.version)],
      tileSize: 256,
      minzoom: lcZoom.minZoom,
      maxzoom: lcZoom.maxZoom,
    };
  }

  const firstImagery =
    imageryEntries.find((e) => !e.id.includes('slice')) ?? imageryEntries[0];
  if (firstImagery) {
    const imgBase = new URL(firstImagery.contentBase, baseUrl).href;
    const imgTpl = firstImagery.sources?.imagery ?? 'tiles/{z}/{x}/{y}.webp';
    const uhdCfg = (firstImagery.mapConfig?.uhd ?? null) as { minZoom?: number } | null;
    const clampedMaxZ =
      uhdCfg && typeof uhdCfg.minZoom === 'number'
        ? Math.min(firstImagery.maxZoom ?? 15, Math.max(12, uhdCfg.minZoom - 1))
        : Math.min(15, firstImagery.maxZoom ?? 13);
    sources['topo-imagery'] = {
      type: 'raster',
      tiles: [new URL(imgTpl, imgBase).href.replace(/%7B([zxy])%7D/gi, '{$1}')],
      tileSize: 256,
      bounds: firstImagery.bounds,
      minzoom: firstImagery.minZoom ?? 0,
      maxzoom: clampedMaxZ,
    };
  }

  const layers: maplibregl.LayerSpecification[] = [
    { id: 'bg-paper', type: 'background', paint: { 'background-color': bgColorForTheme(state.theme) } },
  ];

  if (sources['topo-basemap']) {
    layers.push({
      id: 'topo-basemap-layer',
      type: 'raster',
      source: 'topo-basemap',
      paint: { 'raster-opacity': 0.55, 'raster-saturation': -0.55, 'raster-fade-duration': 0 },
    });
  }

  if (sources['topo-relief']) {
    layers.push({
      id: 'topo-relief-layer',
      type: 'raster',
      source: 'topo-relief',
      paint: { 'raster-opacity': state.hillshadeOpacity, 'raster-fade-duration': 0 },
    });
  }

  if (sources['topo-clutter']) {
    layers.push({
      id: 'topo-clutter-layer',
      type: 'raster',
      source: 'topo-clutter',
      layout: { visibility: state.showWoodland ? 'visible' : 'none' },
      paint: { 'raster-opacity': state.woodlandOpacity, 'raster-fade-duration': 0 },
    });
  }

  if (sources['topo-imagery']) {
    layers.push({
      id: 'topo-imagery-layer',
      type: 'raster',
      source: 'topo-imagery',
      layout: { visibility: state.showImagery ? 'visible' : 'none' },
      paint: { 'raster-opacity': state.imageryOpacity, 'raster-fade-duration': 0 },
    });
  }

  layers.push(
    {
      id: 'topo-hydro-fill',
      type: 'fill',
      source: 'topo-hydro',
      filter: ['in', ['geometry-type'], ['literal', ['Polygon', 'MultiPolygon']]],
      paint: { 'fill-color': waterColorForTheme(state.theme), 'fill-opacity': 0.45 },
    },
    {
      id: 'topo-hydro-line',
      type: 'line',
      source: 'topo-hydro',
      filter: ['in', ['geometry-type'], ['literal', ['LineString', 'MultiLineString']]],
      paint: {
        'line-color': waterColorForTheme(state.theme),
        'line-width': ['interpolate', ['linear'], ['zoom'], 9, 0.8, 14, 2.2],
        'line-opacity': 0.85,
      },
    },
  );

  if (sources['topo-contours']) {
    layers.push(
      {
        id: 'topo-contours-minor',
        type: 'line',
        source: 'topo-contours',
        'source-layer': 'contours',
        filter: ['!=', ['get', 'level'], 1],
        paint: {
          'line-color': cPal.minor,
          'line-width': ['interpolate', ['linear'], ['zoom'], 9, 0.55, 14, 0.85],
        },
      },
      {
        id: 'topo-contours-index',
        type: 'line',
        source: 'topo-contours',
        'source-layer': 'contours',
        filter: ['==', ['get', 'level'], 1],
        paint: {
          'line-color': cPal.index,
          'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.0, 14, 1.45],
        },
      },
      {
        id: 'topo-contours-label',
        type: 'symbol',
        source: 'topo-contours',
        'source-layer': 'contours',
        minzoom: 11,
        filter: ['==', ['get', 'level'], 1],
        layout: {
          'symbol-placement': 'line',
          'symbol-spacing': 320,
          'text-field': ['concat', ['to-string', ['round', ['get', 'ele']]], state.units === 'ft' ? ' ft' : ' m'],
          'text-font': ['Noto Sans Bold'],
          'text-size': 10.5,
          'text-max-angle': 25,
        },
        paint: {
          'text-color': cPal.text,
          'text-halo-color': cPal.halo,
          'text-halo-width': 2.0,
        },
      },
    );
  }

  layers.push(
    {
      id: 'topo-trails-highway-casing',
      type: 'line',
      source: 'topo-trails',
      filter: ['==', ['get', 'kind'], 'highway'],
      paint: { 'line-color': tPal.casing, 'line-width': 4.4, 'line-opacity': 0.9 },
    },
    {
      id: 'topo-trails-highway',
      type: 'line',
      source: 'topo-trails',
      filter: ['==', ['get', 'kind'], 'highway'],
      paint: { 'line-color': tPal.highway, 'line-width': 2.2 },
    },
    {
      id: 'topo-trails-fireroad-casing',
      type: 'line',
      source: 'topo-trails',
      filter: ['==', ['get', 'kind'], 'fire_road'],
      paint: { 'line-color': tPal.casing, 'line-width': 3.2, 'line-opacity': 0.85 },
    },
    {
      id: 'topo-trails-fireroad',
      type: 'line',
      source: 'topo-trails',
      filter: ['==', ['get', 'kind'], 'fire_road'],
      paint: { 'line-color': tPal.fireroad, 'line-width': 1.5, 'line-dasharray': [3, 1.5] },
    },
    {
      id: 'topo-trails-path',
      type: 'line',
      source: 'topo-trails',
      filter: ['==', ['get', 'kind'], 'hiking_trail'],
      paint: { 'line-color': tPal.path, 'line-width': 1.4, 'line-dasharray': [2, 1.4] },
    },
    {
      id: 'topo-mgrs-lines-layer',
      type: 'line',
      source: 'topo-mgrs-lines',
      paint: {
        'line-color': mPal.line,
        'line-width': ['case', ['boolean', ['get', 'major'], false], 1.2, 0.7],
      },
    },
    {
      id: 'topo-mgrs-labels-layer',
      type: 'symbol',
      source: 'topo-mgrs-labels',
      layout: {
        'text-field': ['get', 'label'],
        'text-font': ['Noto Sans Bold'],
        'text-size': 10,
        'text-allow-overlap': false,
      },
      paint: {
        'text-color': mPal.text,
        'text-halo-color': mPal.halo,
        'text-halo-width': 1.8,
      },
    },
    {
      id: 'topo-footprints-outline',
      type: 'line',
      source: 'topo-footprints',
      maxzoom: 11,
      paint: {
        'line-color': '#2d5a3d',
        'line-width': 1.1,
        'line-dasharray': [3, 2],
        'line-opacity': 0.5,
      },
    },
    {
      id: 'topo-tracks-line',
      type: 'line',
      source: 'topo-tracks',
      paint: { 'line-color': '#d9480f', 'line-width': 2.6, 'line-opacity': 0.92 },
    },
    {
      id: 'topo-measure-line',
      type: 'line',
      source: 'topo-measure',
      filter: ['==', ['geometry-type'], 'LineString'],
      paint: { 'line-color': '#c92a2a', 'line-width': 2.4, 'line-dasharray': [2, 1] },
    },
    {
      id: 'topo-measure-pts',
      type: 'circle',
      source: 'topo-measure',
      filter: ['==', ['geometry-type'], 'Point'],
      paint: { 'circle-radius': 5, 'circle-color': '#ffffff', 'circle-stroke-color': '#c92a2a', 'circle-stroke-width': 2 },
    },
  );

  // Create flat 2D Mercator MapLibre map with local offline glyphs only!
  maplibregl.setWorkerUrl(new URL('./assets/maplibre-gl-worker.mjs', window.location.href).href);
  const map = new maplibregl.Map({
    container: 'topo-map',
    center: initialCenter,
    zoom: initialZoom,
    minZoom: 1,
    maxZoom: 19,
    pitch: 0,
    maxPitch: 0,
    pixelRatio: Math.min(window.devicePixelRatio || 1, 2.0),
    pitchWithRotate: false,
    dragRotate: false,
    touchPitch: false,
    attributionControl: false,
    style: {
      version: 8,
      glyphs: './fonts/{fontstack}/{range}.pbf',
      sources,
      layers,
    },
  });

  const scaleCtrl = new maplibregl.ScaleControl({ maxWidth: 110, unit: 'imperial' });
  map.addControl(scaleCtrl, 'bottom-left');

  const mapErrors: string[] = [];
  map.on('error', (ev) => {
    const msg = ev?.error?.message ?? '';
    if (msg && !/abort/i.test(msg)) mapErrors.push(msg);
  });

  // Optional StreetZIM flat 2D vector roads & buildings
  const streetzimEntries = catalogEntries.filter((e) => e.layerKind === 'streetzim');
  const firstStreetzim = streetzimEntries[0];
  if (firstStreetzim) {
    const streetBridge = new StreetZimBridge(baseUrl);
    map.once('load', async () => {
      try {
        const st = await streetBridge.probeSibling(firstStreetzim.mapConfigUrl);
        if (st.foundSibling && st.siblingTileTemplate) {
          attachStreetZimVectorLayers(map, st.siblingTileTemplate, {
            minzoom: st.siblingMinZoom,
            maxzoom: st.siblingMaxZoom,
            beforeId: 'topo-mgrs-lines-layer',
            visible: state.showStreetzim,
          });
        }
      } catch {
        // Optional layer
      }
    });
  }

  // Optional boundaries init after style load
  if (firstBoundary) {
    map.once('load', async () => {
      try {
        await boundariesBridge.init({ catalogEntries: [firstBoundary] });
        boundariesBridge.attachLayers(map);
        boundariesBridge.setVisible(state.showBoundaries);
      } catch {
        // Optional layer
      }
    });
  }

  // Silence unused constant warnings if bridges aren't directly referenced
  void BOUNDARIES_LAYER_IDS;
  void TRAILS_LAYER_IDS;

  // Populate pack summary & list in Advanced -> Layers
  const packSummary = document.getElementById('pack-summary');
  const composerList = document.getElementById('composer-list');
  if (packSummary) {
    packSummary.textContent =
      catalogEntries.length === 0
        ? 'No offline map ZIMs mounted yet — open via Kiwix or Mission Slicer.'
        : `${catalogEntries.length} offline archives · ${terrainEntries.length} terrain · ${clutterEntries.length} landcover`;
  }
  if (composerList) {
    composerList.innerHTML = '';
    for (const entry of catalogEntries.filter((e) => e.layerKind !== 'viewer').slice(0, 40)) {
      const row = document.createElement('div');
      row.className = 'topo-pack-row';
      const meta = document.createElement('div');
      meta.className = 'topo-pack-meta';
      const strong = document.createElement('strong');
      strong.textContent = entry.title;
      const small = document.createElement('small');
      small.textContent = entry.layerKind;
      meta.append(strong, small);
      row.appendChild(meta);
      if (entry.bounds) {
        const focusBtn = document.createElement('button');
        focusBtn.type = 'button';
        focusBtn.className = 'topo-pack-focus';
        focusBtn.textContent = 'Focus';
        focusBtn.addEventListener('click', () => {
          const [w, s, ex, n] = entry.bounds!;
          map.fitBounds([[w, s], [ex, n]], { padding: 36, duration: 450 });
        });
        row.appendChild(focusBtn);
      }
      composerList.appendChild(row);
    }
  }

  // Live HUD + MGRS grid refresh
  const hudMgrs = document.getElementById('hud-mgrs')!;
  const hudElev = document.getElementById('hud-elev')!;
  const hudUhdBadge = document.getElementById('hud-uhd-badge');
  const hudDecl = document.getElementById('hud-decl-val')!;
  const coordDetail = document.getElementById('coord-detail')!;

  let lastCursor: [number, number] = initialCenter;
  let lastElevM: number | null = null;

  function updateHud(lon: number, lat: number): void {
    lastCursor = [lon, lat];
    const mgrs = toMGRS(lat, lon, 4);
    hudMgrs.textContent = formatCoordByMode(lat, lon, state.coordFormat);
    const fmtBtn = document.getElementById('btn-coord-format');
    if (fmtBtn) fmtBtn.textContent = state.coordFormat;
    const toolsFmtBtn = document.getElementById('btn-tools-coord-format');
    if (toolsFmtBtn) toolsFmtBtn.textContent = `Format: ${state.coordFormat}`;
    const sample = sampleElevationSync(lon, lat, '1m');
    lastElevM = sample.elevM;
    hudElev.textContent = formatElev(lastElevM);
    if (hudUhdBadge) {
      const uhdSt = getActiveTerrainUhdStatusAt(lon, lat, map.getZoom(), '1m');
      if (uhdSt.active) {
        hudUhdBadge.textContent = uhdSt.label;
        hudUhdBadge.dataset.tier = uhdSt.tier;
        hudUhdBadge.hidden = false;
      } else {
        hudUhdBadge.hidden = true;
      }
    }
    const decl = computeWmm2025DeclinationDeg(lat, lon, 2026.97);
    hudDecl.textContent = formatDeclination(decl);
    coordDetail.textContent =
      `DD: ${formatLatLon(lat, lon)}\nDMS: ${formatDMS(lat, lon)}\nMGRS: ${mgrs}\nUTM: ${formatUTM(lat, lon)}\nElev: ${formatElev(lastElevM)}`;
  }

  function cycleCoordFormat(): void {
    const idx = COORD_FORMATS.indexOf(state.coordFormat);
    state.coordFormat = COORD_FORMATS[(idx + 1) % COORD_FORMATS.length];
    updateHud(lastCursor[0], lastCursor[1]);
    showToast(`Coordinates: ${state.coordFormat}`);
  }

  function refreshMgrsGrid(): void {
    if (!map.getSource('topo-mgrs-lines')) return;
    if (!state.showMgrs) {
      (map.getSource('topo-mgrs-lines') as maplibregl.GeoJSONSource).setData(EMPTY_FC);
      (map.getSource('topo-mgrs-labels') as maplibregl.GeoJSONSource).setData(EMPTY_FC);
      return;
    }
    const b = map.getBounds();
    const res = buildMgrsGridGeoJson([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()], map.getZoom());
    (map.getSource('topo-mgrs-lines') as maplibregl.GeoJSONSource).setData(res.lines);
    (map.getSource('topo-mgrs-labels') as maplibregl.GeoJSONSource).setData(res.labels);
  }

  function refreshDynamicTileSources(): void {
    state.version += 1;
    setReliefThemeMode(state.theme);
    const reliefSrc = map.getSource('topo-relief') as maplibregl.RasterTileSource | undefined;
    if (reliefSrc) {
      reliefSrc.setTiles([
        buildTerrainReliefUrl({
          mode: 'topo_paper',
          compareTier: '1m',
          sunAzimuthDeg: 315,
          sunElevationDeg: 42,
          exaggeration: 1.6,
          multiDir: true,
          minElevM: 0,
          maxElevM: 4000,
          version: state.version,
          castShadows: false,
          themeMode: state.theme,
        }),
      ]);
    }
    const clutterSrc = map.getSource('topo-clutter') as maplibregl.RasterTileSource | undefined;
    if (clutterSrc) {
      clutterSrc.setTiles([buildLandcoverTileUrl(state.theme, state.version)]);
    }
    const contourSrc = map.getSource('topo-contours') as maplibregl.VectorTileSource | undefined;
    if (contourSrc) {
      contourSrc.setTiles([
        buildContourTileUrl(
          { units: state.units, density: state.density, smoothLidar: state.smoothLidar, maxDemZoom },
          state.version,
        ),
      ]);
    }
  }

  function applyTheme(theme: ReliefThemeMode): void {
    state.theme = theme;
    document.body.dataset.theme = theme;
    const lbl = document.getElementById('lbl-theme');
    if (lbl) lbl.textContent = THEME_LABELS[theme];

    if (map.getLayer('bg-paper')) map.setPaintProperty('bg-paper', 'background-color', bgColorForTheme(theme));
    const wc = waterColorForTheme(theme);
    if (map.getLayer('topo-hydro-fill')) map.setPaintProperty('topo-hydro-fill', 'fill-color', wc);
    if (map.getLayer('topo-hydro-line')) map.setPaintProperty('topo-hydro-line', 'line-color', wc);

    const cp = getContourPalette(theme);
    if (map.getLayer('topo-contours-minor')) map.setPaintProperty('topo-contours-minor', 'line-color', cp.minor);
    if (map.getLayer('topo-contours-index')) map.setPaintProperty('topo-contours-index', 'line-color', cp.index);
    if (map.getLayer('topo-contours-label')) {
      map.setPaintProperty('topo-contours-label', 'text-color', cp.text);
      map.setPaintProperty('topo-contours-label', 'text-halo-color', cp.halo);
    }

    const tp = trailPaletteForTheme(theme);
    if (map.getLayer('topo-trails-highway-casing')) map.setPaintProperty('topo-trails-highway-casing', 'line-color', tp.casing);
    if (map.getLayer('topo-trails-highway')) map.setPaintProperty('topo-trails-highway', 'line-color', tp.highway);
    if (map.getLayer('topo-trails-fireroad-casing')) map.setPaintProperty('topo-trails-fireroad-casing', 'line-color', tp.casing);
    if (map.getLayer('topo-trails-fireroad')) map.setPaintProperty('topo-trails-fireroad', 'line-color', tp.fireroad);
    if (map.getLayer('topo-trails-path')) map.setPaintProperty('topo-trails-path', 'line-color', tp.path);

    const mp = mgrsColorForTheme(theme);
    if (map.getLayer('topo-mgrs-lines-layer')) map.setPaintProperty('topo-mgrs-lines-layer', 'line-color', mp.line);
    if (map.getLayer('topo-mgrs-labels-layer')) {
      map.setPaintProperty('topo-mgrs-labels-layer', 'text-color', mp.text);
      map.setPaintProperty('topo-mgrs-labels-layer', 'text-halo-color', mp.halo);
    }

    refreshDynamicTileSources();
  }

  function setVis(layerId: string, on: boolean): void {
    if (map.getLayer(layerId)) map.setLayoutProperty(layerId, 'visibility', on ? 'visible' : 'none');
  }

  map.on('load', () => {
    const c = map.getCenter();
    updateHud(c.lng, c.lat);
    refreshMgrsGrid();
  });
  map.on('mousemove', (e) => updateHud(e.lngLat.lng, e.lngLat.lat));
  map.on('moveend', () => {
    const c = map.getCenter();
    updateHud(c.lng, c.lat);
    refreshMgrsGrid();
  });

  // Measure tool state
  const measurePts: Array<[number, number]> = [];
  const measureStats = document.getElementById('measure-stats')!;
  const measureChart = document.getElementById('measure-chart')!;

  function renderMeasure(): void {
    const fc: FeatureCollection = {
      type: 'FeatureCollection',
      features: [
        ...measurePts.map((pt) => ({
          type: 'Feature' as const,
          properties: {},
          geometry: { type: 'Point' as const, coordinates: pt },
        })),
        ...(measurePts.length >= 2
          ? [
              {
                type: 'Feature' as const,
                properties: {},
                geometry: { type: 'LineString' as const, coordinates: measurePts },
              },
            ]
          : []),
      ],
    };
    (map.getSource('topo-measure') as maplibregl.GeoJSONSource | undefined)?.setData(fc);

    if (measurePts.length < 2) {
      measureStats.textContent = measurePts.length === 1 ? 'Tap next point on map…' : 'Tap map points to measure distance & climb.';
      measureChart.innerHTML = '';
      return;
    }
    let distM = 0;
    const sampleCoords: Array<[number, number]> = [];
    for (let i = 0; i < measurePts.length; i++) {
      if (i > 0) {
        distM += haversineMeters(measurePts[i - 1], measurePts[i]);
        const segSteps = Math.max(4, Math.round(24 / Math.max(1, measurePts.length - 1)));
        for (let s = 1; s <= segSteps; s++) {
          const t = s / segSteps;
          sampleCoords.push([
            measurePts[i - 1][0] + (measurePts[i][0] - measurePts[i - 1][0]) * t,
            measurePts[i - 1][1] + (measurePts[i][1] - measurePts[i - 1][1]) * t,
          ]);
        }
      } else {
        sampleCoords.push(measurePts[0]);
      }
    }

    const paintMeasureStatsAndChart = (elevs: number[]): void => {
      let ascent = 0;
      let descent = 0;
      for (let i = 1; i < elevs.length; i++) {
        const d = elevs[i] - elevs[i - 1];
        if (d > 0) ascent += d;
        else descent += Math.abs(d);
      }
      const distLabel = state.units === 'ft' ? `${(distM / 1609.344).toFixed(2)} mi` : `${(distM / 1000).toFixed(2)} km`;
      const firstPt = measurePts[0];
      const lastPt = measurePts[measurePts.length - 1];
      const trueBrg = forwardBearingDeg(firstPt, lastPt);
      const decl = computeWmm2025DeclinationDeg(firstPt[1], firstPt[0], 2026.97);
      const magBrg = (trueBrg - decl + 360) % 360;
      const brgLabel = `${String(Math.round(trueBrg) % 360).padStart(3, '0')}°T (${String(Math.round(magBrg) % 360).padStart(3, '0')}°M)`;
      measureStats.textContent = `Dist: ${distLabel} · Brg: ${brgLabel} · ↑ ${formatElev(ascent)} · ↓ ${formatElev(descent)} (${measurePts.length} pts)`;

      if (elevs.length >= 2) {
        const minE = Math.min(...elevs);
        const maxE = Math.max(...elevs);
        const span = Math.max(10, maxE - minE);
        const pts = elevs
          .map((e, i) => `${((i / (elevs.length - 1)) * 240 + 8).toFixed(1)},${(86 - ((e - minE) / span) * 70).toFixed(1)}`)
          .join(' ');
        measureChart.innerHTML = `<svg viewBox="0 0 256 96" width="100%" height="96"><polyline fill="none" stroke="currentColor" stroke-width="2" points="${pts}"/></svg>`;
      }
    };

    const syncElevs: number[] = [];
    for (const [lo, la] of sampleCoords) {
      const e = sampleElevationSync(lo, la, '1m').elevM;
      if (e !== null) syncElevs.push(e);
    }
    paintMeasureStatsAndChart(syncElevs);
    if (syncElevs.length < 2 && terrainOpts.length > 0) {
      const snapLen = measurePts.length;
      void Promise.all(sampleCoords.map(([lo, la]) => sampleElevationAndSlope(lo, la, '1m', 13))).then((res) => {
        if (measurePts.length !== snapLen) return;
        const asyncElevs = res.map((r) => r.elevM).filter((v): v is number => v !== null);
        if (asyncElevs.length >= 2) paintMeasureStatsAndChart(asyncElevs);
      });
    }
  }

  function setMeasureMode(on: boolean): void {
    state.measuring = on;
    document.getElementById('btn-measure-fab')?.setAttribute('aria-pressed', String(on));
    const btnStart = document.getElementById('btn-measure-start');
    if (btnStart) btnStart.textContent = on ? 'Measuring… (Stop)' : 'Start Measure';
    map.getCanvas().style.cursor = on ? 'crosshair' : '';
  }

  map.on('click', (e) => {
    if (!state.measuring) return;
    measurePts.push([e.lngLat.lng, e.lngLat.lat]);
    renderMeasure();
  });

  // Search jump (lat,lon or matching archive title/region)
  document.getElementById('topo-search-form')?.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const q = (document.getElementById('topo-search-input') as HTMLInputElement).value.trim();
    if (!q) return;
    const latLonMatch = q.match(/^\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*$/);
    if (latLonMatch) {
      const lat = Number(latLonMatch[1]);
      const lon = Number(latLonMatch[2]);
      if (Math.abs(lat) <= 85 && Math.abs(lon) <= 180) {
        map.flyTo({ center: [lon, lat], zoom: Math.max(12, map.getZoom()), duration: 600 });
        showToast(`Jumped to ${lat.toFixed(4)}, ${lon.toFixed(4)}`);
        return;
      }
    }
    const low = q.toLowerCase();
    const hit = catalogEntries.find(
      (e) => (e.bounds && (e.title.toLowerCase().includes(low) || (e.region ?? '').toLowerCase().includes(low) || e.id.toLowerCase().includes(low))),
    );
    if (hit?.bounds) {
      const [w, s, ex, n] = hit.bounds;
      map.fitBounds([[w, s], [ex, n]], { padding: 36, duration: 600 });
      showToast(`Focused ${hit.title}`);
      return;
    }
    showToast('Try "35.30, -82.79" or a mounted pack name');
  });

  // Theme cycle
  document.getElementById('btn-theme')?.addEventListener('click', () => {
    const next = THEMES[(THEMES.indexOf(state.theme) + 1) % THEMES.length];
    applyTheme(next);
  });

  // Layers popover
  const btnPopover = document.getElementById('btn-layers-popover')!;
  const popover = document.getElementById('layers-popover')!;
  btnPopover.addEventListener('click', () => {
    const open = !popover.hidden;
    popover.hidden = open;
    btnPopover.setAttribute('aria-expanded', String(!open));
  });

  // Advanced drawer
  const btnAdv = document.getElementById('btn-advanced')!;
  const drawer = document.getElementById('advanced-drawer')!;
  const setDrawer = (open: boolean): void => {
    drawer.hidden = !open;
    btnAdv.setAttribute('aria-expanded', String(open));
    if (open) {
      popover.hidden = true;
      btnPopover.setAttribute('aria-expanded', 'false');
    }
  };
  btnAdv.addEventListener('click', () => setDrawer(drawer.hidden));
  document.getElementById('btn-close-advanced')?.addEventListener('click', () => setDrawer(false));

  // Drawer tabs
  const tabs = Array.from(document.querySelectorAll<HTMLButtonElement>('.topo-tab'));
  for (const tab of tabs) {
    tab.addEventListener('click', () => {
      const target = tab.dataset.tab;
      for (const t of tabs) t.setAttribute('aria-selected', String(t === tab));
      for (const panelId of ['carto', 'packs', 'tools']) {
        const el = document.getElementById(`tab-panel-${panelId}`);
        if (el) el.hidden = panelId !== target;
      }
    });
  }

  // Layer toggles
  document.getElementById('chk-contours')?.addEventListener('change', (e) => {
    state.showContours = (e.target as HTMLInputElement).checked;
    for (const id of ['topo-contours-minor', 'topo-contours-index', 'topo-contours-label']) setVis(id, state.showContours);
  });
  document.getElementById('chk-woodland')?.addEventListener('change', (e) => {
    state.showWoodland = (e.target as HTMLInputElement).checked;
    setVis('topo-clutter-layer', state.showWoodland);
  });
  document.getElementById('chk-trails')?.addEventListener('change', (e) => {
    state.showTrails = (e.target as HTMLInputElement).checked;
    for (const id of ['topo-trails-highway-casing', 'topo-trails-highway', 'topo-trails-fireroad-casing', 'topo-trails-fireroad', 'topo-trails-path']) setVis(id, state.showTrails);
  });
  document.getElementById('chk-water')?.addEventListener('change', (e) => {
    state.showWater = (e.target as HTMLInputElement).checked;
    setVis('topo-hydro-fill', state.showWater);
    setVis('topo-hydro-line', state.showWater);
  });
  document.getElementById('chk-mgrs')?.addEventListener('change', (e) => {
    state.showMgrs = (e.target as HTMLInputElement).checked;
    refreshMgrsGrid();
  });
  document.getElementById('chk-imagery')?.addEventListener('change', (e) => {
    state.showImagery = (e.target as HTMLInputElement).checked;
    setVis('topo-imagery-layer', state.showImagery);
  });
  document.getElementById('chk-boundaries')?.addEventListener('change', (e) => {
    state.showBoundaries = (e.target as HTMLInputElement).checked;
    boundariesBridge.setVisible(state.showBoundaries);
  });
  document.getElementById('chk-streetzim')?.addEventListener('change', (e) => {
    state.showStreetzim = (e.target as HTMLInputElement).checked;
    for (const id of STREETZIM_MVT_LAYER_IDS) setVis(id, state.showStreetzim);
  });
  document.getElementById('chk-footprints')?.addEventListener('change', (e) => {
    state.showFootprints = (e.target as HTMLInputElement).checked;
    setVis('topo-footprints-outline', state.showFootprints);
  });

  // Cartography controls
  for (const btn of Array.from(document.querySelectorAll<HTMLButtonElement>('.topo-seg-btn'))) {
    btn.addEventListener('click', () => {
      const unit = btn.dataset.unit as ContourUnits;
      if (!unit) return;
      state.units = unit;
      document.getElementById('btn-unit-ft')?.classList.toggle('active', unit === 'ft');
      document.getElementById('btn-unit-m')?.classList.toggle('active', unit === 'm');
      scaleCtrl.setUnit(unit === 'ft' ? 'imperial' : 'metric');
      if (map.getLayer('topo-contours-label')) {
        map.setLayoutProperty('topo-contours-label', 'text-field', [
          'concat',
          ['to-string', ['round', ['get', 'ele']]],
          unit === 'ft' ? ' ft' : ' m',
        ]);
      }
      updateHud(lastCursor[0], lastCursor[1]);
      renderMeasure();
      refreshDynamicTileSources();
    });
  }
  document.getElementById('sel-contour-density')?.addEventListener('change', (e) => {
    state.density = (e.target as HTMLSelectElement).value as ContourDensity;
    refreshDynamicTileSources();
  });
  document.getElementById('chk-smooth-lidar')?.addEventListener('change', (e) => {
    state.smoothLidar = (e.target as HTMLInputElement).checked;
    setContourSmoothLidar(state.smoothLidar);
    refreshDynamicTileSources();
  });
  document.getElementById('rng-hillshade')?.addEventListener('input', (e) => {
    const v = Number((e.target as HTMLInputElement).value);
    state.hillshadeOpacity = v / 100;
    document.getElementById('val-hillshade')!.textContent = `${v}%`;
    if (map.getLayer('topo-relief-layer')) map.setPaintProperty('topo-relief-layer', 'raster-opacity', state.hillshadeOpacity);
  });
  document.getElementById('rng-woodland')?.addEventListener('input', (e) => {
    const v = Number((e.target as HTMLInputElement).value);
    state.woodlandOpacity = v / 100;
    document.getElementById('val-woodland')!.textContent = `${v}%`;
    if (map.getLayer('topo-clutter-layer')) map.setPaintProperty('topo-clutter-layer', 'raster-opacity', state.woodlandOpacity);
  });
  document.getElementById('rng-imagery')?.addEventListener('input', (e) => {
    const v = Number((e.target as HTMLInputElement).value);
    state.imageryOpacity = v / 100;
    document.getElementById('val-imagery')!.textContent = `${v}%`;
    if (map.getLayer('topo-imagery-layer')) map.setPaintProperty('topo-imagery-layer', 'raster-opacity', state.imageryOpacity);
  });
  document.getElementById('chk-gloved')?.addEventListener('change', (e) => {
    state.gloved = (e.target as HTMLInputElement).checked;
    document.body.dataset.glovedMode = String(state.gloved);
  });

  // Track import / export
  let importedTracksFc: FeatureCollection = EMPTY_FC;
  document.getElementById('input-track-import')?.addEventListener('change', async (e) => {
    const file = (e.target as HTMLInputElement).files?.[0];
    if (!file) return;
    const text = await file.text();
    try {
      const parsed = parseTrackImport(text, file.name);
      const features: FeatureCollection['features'] = [
        {
          type: 'Feature',
          properties: { name: parsed.name },
          geometry: { type: 'LineString', coordinates: parsed.points.map((p) => [p.lon, p.lat]) },
        },
      ];
      importedTracksFc = { type: 'FeatureCollection', features };
      (map.getSource('topo-tracks') as maplibregl.GeoJSONSource | undefined)?.setData(importedTracksFc);
      document.getElementById('track-status')!.textContent = `Loaded ${parsed.name} (${parsed.points.length} pts)`;
      showToast(`Imported ${file.name}`);
    } catch (err) {
      showToast(`Import failed: ${String(err)}`);
    }
  });

  document.getElementById('btn-export-gpx')?.addEventListener('click', () => {
    let pts: Array<{ lon: number; lat: number; elevM: number | null }> = [];
    if (measurePts.length >= 2) {
      pts = measurePts.map((p) => ({
        lon: p[0],
        lat: p[1],
        elevM: sampleElevationSync(p[0], p[1], '1m').elevM,
      }));
    } else if (importedTracksFc.features.length > 0) {
      const geom = importedTracksFc.features[0].geometry;
      if (geom.type === 'LineString') {
        pts = geom.coordinates.map((c) => ({ lon: c[0], lat: c[1], elevM: null }));
      }
    }
    if (pts.length < 2) {
      showToast('Measure 2+ points or import a track first');
      return;
    }
    const gpx = exportGpx({
      name: 'Topo Measure',
      points: pts,
    });
    const blob = new Blob([gpx], { type: 'application/gpx+xml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'nosignal-topo-track.gpx';
    a.click();
    URL.revokeObjectURL(url);
    showToast(`Exported GPX (${pts.length} pts)`);
  });

  document.getElementById('btn-print-sheet')?.addEventListener('click', () => {
    showToast('Opening print dialog…');
    window.print();
  });

  // FABs & copy
  document.getElementById('btn-coord-format')?.addEventListener('click', () => cycleCoordFormat());
  document.getElementById('btn-tools-coord-format')?.addEventListener('click', () => cycleCoordFormat());
  document.getElementById('btn-zoom-in')?.addEventListener('click', () => map.zoomIn({ duration: 200 }));
  document.getElementById('btn-zoom-out')?.addEventListener('click', () => map.zoomOut({ duration: 200 }));
  document.getElementById('btn-north')?.addEventListener('click', () => map.easeTo({ bearing: 0, duration: 250 }));
  document.getElementById('btn-gps')?.addEventListener('click', () => {
    if (!navigator.geolocation) {
      showToast('GPS unavailable');
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => map.flyTo({ center: [pos.coords.longitude, pos.coords.latitude], zoom: Math.max(13, map.getZoom()), duration: 500 }),
      () => showToast('Location permission denied'),
      { enableHighAccuracy: true, timeout: 6000 },
    );
  });
  document.getElementById('btn-measure-fab')?.addEventListener('click', () => setMeasureMode(!state.measuring));
  document.getElementById('btn-measure-start')?.addEventListener('click', () => setMeasureMode(!state.measuring));
  document.getElementById('btn-measure-clear')?.addEventListener('click', () => {
    measurePts.length = 0;
    renderMeasure();
  });
  const copyCoords = async (): Promise<void> => {
    const primary = formatCoordByMode(lastCursor[1], lastCursor[0], state.coordFormat);
    const txt = `${primary} (${lastCursor[1].toFixed(5)}, ${lastCursor[0].toFixed(5)})`;
    try {
      await navigator.clipboard.writeText(txt);
      showToast(`Copied ${txt}`);
    } catch {
      showToast(txt);
    }
  };
  document.getElementById('btn-copy-mgrs')?.addEventListener('click', () => void copyCoords());
  document.getElementById('btn-copy-latlon')?.addEventListener('click', () => void copyCoords());

  // Escape closes popover/drawer
  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      popover.hidden = true;
      btnPopover.setAttribute('aria-expanded', 'false');
      setDrawer(false);
    }
  });

  // Deterministic offline verification hook
  const topoDemo = {
    getState: () => {
      const c = map.getCenter();
      const contourFeatures = map.getLayer('topo-contours-index')
        ? map.queryRenderedFeatures(undefined, { layers: ['topo-contours-minor', 'topo-contours-index'] }).length
        : 0;
      const layerVis = (id: string) =>
        map.getLayer(id) ? map.getLayoutProperty(id, 'visibility') !== 'none' : false;
      return {
        theme: state.theme,
        units: state.units,
        density: state.density,
        coordFormat: state.coordFormat,
        smoothLidar: state.smoothLidar,
        gloved: state.gloved,
        measuring: state.measuring,
        measureCount: measurePts.length,
        center: [c.lng, c.lat],
        zoom: map.getZoom(),
        contourFeatureCount: contourFeatures,
        layers: {
          contours: layerVis('topo-contours-index'),
          woodland: layerVis('topo-clutter-layer'),
          trails: layerVis('topo-trails-path'),
          water: layerVis('topo-hydro-line'),
          mgrs: state.showMgrs,
          imagery: layerVis('topo-imagery-layer'),
          boundaries: state.showBoundaries,
          streetzim: state.showStreetzim,
          footprints: layerVis('topo-footprints-outline'),
        },
        mapErrors: [...mapErrors],
      };
    },
  };
  (window as unknown as { __NOSIGNALMAPS_TOPO_DEMO__: typeof topoDemo }).__NOSIGNALMAPS_TOPO_DEMO__ = topoDemo;
}

void boot();
