import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import './styles.css';

import {
  buildMarineContourTextField,
  buildMarineSoundingSortKey,
  buildMarineSoundingTextField,
  buildTerrainDemUrl,
  createDefaultMarineShaderConfig,
  DEFAULT_LAND_3D_EXAG,
  estimateViewportMarineDepthRange,
  getActiveMarineUhdStatusAt,
  getActiveTerrainUhdStatusAt,
  getCastShadows,
  getMarineSoundingMinZoom,
  getMarineSoundingPadding,
  getReliefThemeMode,
  marineShaderConfigFromPreset,
  marineShaderToReliefParams,
  normalizeMarineSoundingDensity,
  registerMemoryImage,
  registerTerrainArchives,
  sampleElevationAndSlope,
  sampleElevationSync,
  setCastShadows,
  setDemTerrainEncoding,
  setGpuReliefMode,
  setReliefThemeMode,
  unregisterMemoryImage,
  type CompareTier,
  type LandMode,
  type MarineBathymetryOpts,
  type MarineDepthUnit,
  type MarineReliefPresetId,
  type MarineShaderConfig,
  type MarineSoundingDensity,
  type ReliefThemeMode,
  type TerrainProtocolOpts,
  type TerrainReliefParams,
} from './protocol/terrain_relief_proto';
import { CatalogComposer, type CatalogLayerEntry } from './tools/catalog_composer';
import {
  attachOnlineOsmStarter,
  OSM_STARTER_LAYER_ID,
  type OnlineOsmStarterHandle,
} from './tools/osm_starter_basemap';
import { computeSolarPosition, formatMinutesHHMM } from './tools/solar';
import {
  parsePrecomputedTrailsGraph,
  RoutePlanner,
  type RouteFilterOptions,
  type RouteLegMode,
  type RoutePlanResult,
  type RouteWaypoint,
} from './tools/route_planner';
import { exportGpx, exportKml } from './tools/gpx_kml_io';
import { TrackStore, type PersonalTrack } from './tools/track_store';
import {
  computeLosProfile,
  renderLosSvg,
  resolveLosPresets,
  type LosFrequencyId,
  type MapConfigLosPreset,
} from './tools/los_profile';
import {
  computeWmm2025DeclinationDeg,
  formatDeclination,
  formatLatLon,
  toMGRS,
} from './tools/mgrs_wmm';
import {
  attachStreetZimVectorSource,
  STREETZIM_MVT_LAYER_IDS,
  STREETZIM_MVT_SOURCE_ID,
  StreetZimBridge,
  type StreetZimVectorMount,
} from './tools/streetzim_bridge';
import {
  TRAILS_LAYER_IDS,
  TRAILS_SOURCE_ID,
  type TrailsStatus,
  TrailsZimBridge,
} from './tools/trails_bridge';
import {
  IMAGERY_LAYER_ID,
  IMAGERY_SOURCE_ID,
  type ImageryStatus,
  ImageryZimBridge,
  resolveImageryLayerRank,
} from './tools/imagery_bridge';
import { getNativeBridge, type MvumFilterId, type TrailDifficultyPalette } from './tools/ui_profile';
import {
  LAYERS_UI_MODE_STORAGE_KEY,
  readLayersUiMode,
  UiProfileHudController,
  writeLayersUiMode,
  type LayersUiMode,
} from './tools/ui_profile_hud';
import { initDesktopGazetteerBar, type DesktopGazetteerHandle } from './tools/gazetteer_bar';
import { createAreaPicker, type AreaPickerResult } from './tools/area_picker';
import { buildContourTileUrl, getContourPalette } from './tools/topo/topo_contours';
import { buildMgrsGridGeoJson } from './tools/topo/mgrs_grid';
import { BoundariesZimBridge } from './tools/boundaries_bridge';
import { PoisZimBridge } from './tools/pois_bridge';
import {
  exportViewportToMbtiles,
  triggerMbtilesDownload,
} from './tools/atak_mbtiles_exporter';
import { MissionSlicerController } from './tools/mission_slicer_ui';
import {
  buildViewshedGeoJson,
  buildViewshedKmz,
  computeViewshed,
  triggerBlobDownload,
  type ViewshedMode,
  type ViewshedResult,
} from './tools/viewshed';
import {
  escapeHtml,
  KmlOverlayManager,
  type KmlImportSummary,
} from './tools/kml_kmz_importer';
import {
  AIRSPACE_EXTRUSION_LAYER_ID,
  AIRSPACE_LAYER_IDS,
  attachAirspaceLayers,
  buildDefaultRegionAirspace,
} from './tools/airspace_layer';
import {
  applyReliefGlobalState,
  buildNativeColorReliefExpression,
  buildNativeHillshadePaint,
  buildRasterBlendMode,
  Fsr1OverzoomLayer,
  GpuReliefLayer,
  resolveDayPansharpenPaint,
  resolveDemSourceConfig,
  resolveVectorSourceEncoding,
  type V2TerrainManifest,
} from './shaders/gpu_relief_layer';
import { createPerfTelemetry } from './tools/perf_telemetry';

interface MapConfigJson extends V2TerrainManifest {
  schema?: string;
  project?: string;
  layerKind?: string;
  tier?: string;
  composerMode?: string;
  catalogEndpoints?: string[];
  region?: string;
  title?: string;
  bounds?: [number, number, number, number];
  center?: [number, number];
  zoom?: number;
  minZoom?: number;
  maxZoom?: number;
  vectorMaxZoom?: number;
  terrainMaxZoom?: number;
  s102MinZoom?: number;
  s102MaxZoom?: number;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  coverageUrl?: string;
  lidarMinZoom?: number;
  lidarMaxZoom?: number;
  uhdBounds?: [number, number, number, number];
  uhdLidarMaxZoom?: number;
  baseMaxZoom?: number;
  losPresets?: MapConfigLosPreset[];
  defaultMissionBbox?: [number, number, number, number];
  defaultMissionName?: string;
  sources?: {
    basemap?: string;
    basemapVectors?: string;
    basemapMvt?: string;
    terrainLidar?: string;
    terrainCompare30m?: string;
    terrainBase?: string;
    terrain?: string;
    terrainS102?: string;
    backcountryPois?: string;
    pois?: string;
    hydrography?: string;
    trails?: string;
    trailsGraph?: string;
    trailsSibling?: string;
    imagerySibling?: string;
    vector?: string;
    openmaptiles?: string;
    tiles?: string;
  };
}

interface HydrographySummary {
  loaded: boolean;
  visible: boolean;
  featureCount: number;
  flowlineCount: number;
  waterbodyCount: number;
}

const HYDROGRAPHY_LAYER_IDS = [
  'terrazim-hydro-waterbody-fill',
  'terrazim-hydro-waterbody-outline',
  'terrazim-hydro-intermittent',
  'terrazim-hydro-stream',
  'terrazim-hydro-river-casing',
  'terrazim-hydro-river',
] as const;

async function loadHydrographyGeoJson(
  baseUrl: string,
  relPath?: string,
): Promise<{ data: GeoJSON.FeatureCollection; summary: HydrographySummary }> {
  const empty: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
  if (!relPath) {
    return {
      data: empty,
      summary: { loaded: false, visible: false, featureCount: 0, flowlineCount: 0, waterbodyCount: 0 },
    };
  }
  try {
    const resp = await fetch(new URL(relPath, baseUrl).href);
    if (!resp.ok) {
      return {
        data: empty,
        summary: { loaded: false, visible: false, featureCount: 0, flowlineCount: 0, waterbodyCount: 0 },
      };
    }
    const fc = (await resp.json()) as GeoJSON.FeatureCollection & {
      metadata?: { flowline_count?: number; waterbody_count?: number };
    };
    const features = Array.isArray(fc.features) ? fc.features : [];
    const flowlineCount =
      typeof fc.metadata?.flowline_count === 'number'
        ? fc.metadata.flowline_count
        : features.filter(
            (f) => f.geometry?.type === 'LineString' || f.geometry?.type === 'MultiLineString',
          ).length;
    const waterbodyCount =
      typeof fc.metadata?.waterbody_count === 'number'
        ? fc.metadata.waterbody_count
        : features.filter(
            (f) => f.geometry?.type === 'Polygon' || f.geometry?.type === 'MultiPolygon',
          ).length;
    return {
      data: { type: 'FeatureCollection', features },
      summary: {
        loaded: features.length > 0,
        visible: features.length > 0,
        featureCount: features.length,
        flowlineCount,
        waterbodyCount,
      },
    };
  } catch {
    return {
      data: empty,
      summary: { loaded: false, visible: false, featureCount: 0, flowlineCount: 0, waterbodyCount: 0 },
    };
  }
}

function deriveDefaultMissionName(cfg: MapConfigJson): string | undefined {
  if (cfg.defaultMissionName?.trim()) {
    return cfg.defaultMissionName.trim();
  }
  const isDefaultYosemite =
    !cfg.defaultMissionBbox && (!cfg.region || cfg.region === 'us-ca-yosemite');
  if (isDefaultYosemite) {
    return undefined;
  }
  if (cfg.title?.trim()) {
    const cleaned = cfg.title
      .replace(/^(?:NoSignalMaps|TerraZIM)\s*[·:-]?\s*/i, '')
      .replace(/\s*\([^)]*LiDAR[^)]*\)\s*$/i, '')
      .replace(/\s*Offline Field Viewer\s*$/i, '')
      .trim();
    if (cleaned) {
      return /\bsector$/i.test(cleaned) ? cleaned : `${cleaned} Sector`;
    }
  }
  if (cfg.region?.trim() && cfg.region !== 'us-ca-yosemite') {
    return `${cfg.region} Sector`;
  }
  return undefined;
}

const DEFAULT_BOUNDS: [number, number, number, number] = [-119.65, 37.70, -119.50, 37.78];
const DEFAULT_CENTER: [number, number] = [-119.585, 37.738];
const DEFAULT_ZOOM = 13.5;
const WORLD_BASEMAP_BOUNDS: [number, number, number, number] = [-180, -85.0511, 180, 85.0511];

const BASEMAP_RASTER_SOURCE_ID = 'terrazim-basemap-raster';
const BASEMAP_RASTER_LAYER_ID = 'terrazim-basemap-raster-layer';
const BASEMAP_VECTORS_SOURCE_ID = 'terrazim-basemap-vectors';
const BASEMAP_MVT_SOURCE_ID = 'terrazim-basemap-mvt';
const BASEMAP_LINE_LAYER_IDS = [
  'terrazim-basemap-waterway',
  'terrazim-basemap-roads',
  'terrazim-basemap-borders',
  'terrazim-basemap-mvt-roads',
  'terrazim-basemap-mvt-boundaries',
] as const;

const TAK_COT_SOURCE_ID = 'terrazim-tak-cot';
const TAK_COT_POINT_LAYER_ID = 'terrazim-tak-cot-points';
const TAK_COT_LABEL_LAYER_ID = 'terrazim-tak-cot-labels';

interface HostTakBridge {
  getMissionOverlayStateJson?: () => string;
  getCotMarkersGeoJson?: () => string;
  panAtakTo?: (lat: number, lon: number) => void;
  panHostTo?: (lat: number, lon: number) => void;
}

function getHostTakBridge(): HostTakBridge | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as {
    AtakBridge?: HostTakBridge;
    TakBridge?: HostTakBridge;
  };
  return w.AtakBridge ?? w.TakBridge ?? null;
}

async function loadMapConfig(baseUrl: string): Promise<MapConfigJson> {
  try {
    const resp = await fetch(new URL('map-config.json', baseUrl).href);
    if (resp.ok) {
      return (await resp.json()) as MapConfigJson;
    }
  } catch {
    // Use defaults
  }
  return {};
}

function waitForIdle(map: maplibregl.Map, timeoutMs = 8000): Promise<void> {
  return new Promise((resolve) => {
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
    };

    const timer = window.setTimeout(done, timeoutMs);

    requestAnimationFrame(() => {
      if (settled) return;
      if (map.loaded() && map.areTilesLoaded() && !map.isMoving()) {
        done();
      } else {
        map.once('idle', done);
      }
    });
  });
}

async function bootstrap(): Promise<void> {
  const urlParams = new URLSearchParams(window.location.search);
  const isEmbedDesktop = urlParams.get('embed') === 'desktop';
  if (isEmbedDesktop) {
    document.body.classList.add('embed-desktop');
  }
  const sidebarEl = document.getElementById('sidebar')!;
  const btnSidebarToggle = document.getElementById('btn-sidebar-toggle')!;
  const initialMobileCollapsed = window.innerWidth <= 640 || isEmbedDesktop;
  sidebarEl.classList.toggle('collapsed', initialMobileCollapsed);
  btnSidebarToggle.setAttribute('aria-expanded', String(!initialMobileCollapsed));

  const baseUrl = new URL('./', window.location.href).href;
  const rawCfg = await loadMapConfig(baseUrl);
  const isBasemapStandalone =
    rawCfg.layerKind === 'basemap' ||
    rawCfg.project === 'basemap' ||
    (typeof rawCfg.schema === 'string' && rawCfg.schema.includes('basemap-config'));
  const isCatalogMode =
    rawCfg.composerMode === 'catalog' ||
    rawCfg.schema === 'openmapzim.viewer-config.v1' ||
    urlParams.get('catalog') === '1' ||
    (!isBasemapStandalone && !rawCfg.sources?.terrainBase && !rawCfg.sources?.terrainLidar);

  let catalogComposer: CatalogComposer | null = null;
  let catalogEntries: CatalogLayerEntry[] = [];
  let activeTerrainBaseUrl = baseUrl;
  let activeTerrainEntry: CatalogLayerEntry | null = null;
  let standaloneBasemapEntry: CatalogLayerEntry | null = isBasemapStandalone
    ? {
        id: rawCfg.region || 'openmapzim_world_base',
        title: rawCfg.title || 'World Base Map',
        region: rawCfg.region || 'world-base',
        layerKind: 'basemap',
        tier: rawCfg.tier,
        contentBase: baseUrl,
        mapConfigUrl: new URL('map-config.json', baseUrl).href,
        dataOnly: false,
        bounds: rawCfg.bounds ?? WORLD_BASEMAP_BOUNDS,
        center: rawCfg.center ?? [-98.58, 39.83],
        zoom: rawCfg.zoom ?? 3.0,
        minZoom: rawCfg.minZoom ?? 0,
        maxZoom: rawCfg.maxZoom ?? 6,
        baseMaxZoom: rawCfg.baseMaxZoom ?? rawCfg.maxZoom ?? 6,
        sources: rawCfg.sources as Record<string, string | undefined> | undefined,
        mapConfig: rawCfg as unknown as Record<string, unknown>,
      }
    : null;
  let cfg: MapConfigJson = rawCfg;
  let hasTerrainArchive = !isCatalogMode && !isBasemapStandalone;

  if (isCatalogMode) {
    catalogComposer = new CatalogComposer(baseUrl);
    const endpoints =
      Array.isArray(rawCfg.catalogEndpoints) && rawCfg.catalogEndpoints.length > 0
        ? rawCfg.catalogEndpoints
        : ['/api/catalog.json', '/catalog/v2/entries'];
    for (const ep of endpoints) {
      const found = await catalogComposer.discover([ep]);
      if (found.length > 0) break;
    }
    catalogEntries = catalogComposer.getEntries();
    const preferredTerrain = urlParams.get('terrain') ?? urlParams.get('region') ?? undefined;
    const primary = catalogComposer.selectPrimaryTerrainArchive(preferredTerrain);
    if (primary) {
      hasTerrainArchive = true;
      activeTerrainEntry = primary.entry;
      activeTerrainBaseUrl = primary.baseUrl;
      const pCfg = (primary.entry.mapConfig ?? {}) as MapConfigJson;
      cfg = {
        ...rawCfg,
        ...pCfg,
        region: primary.entry.region ?? pCfg.region ?? rawCfg.region,
        title: primary.entry.title ?? pCfg.title ?? rawCfg.title,
        bounds: primary.bounds,
        center: primary.center,
        zoom: primary.zoom ?? rawCfg.zoom,
        minZoom: primary.minZoom ?? rawCfg.minZoom,
        maxZoom: primary.maxZoom ?? rawCfg.maxZoom,
        lidarMinZoom: primary.lidarMinZoom ?? rawCfg.lidarMinZoom,
        lidarMaxZoom: primary.lidarMaxZoom ?? rawCfg.lidarMaxZoom,
        uhdBounds: primary.uhdBounds ?? rawCfg.uhdBounds,
        uhdLidarMaxZoom: primary.uhdLidarMaxZoom ?? rawCfg.uhdLidarMaxZoom,
        baseMaxZoom: primary.baseMaxZoom ?? rawCfg.baseMaxZoom,
        losPresets: primary.losPresets ?? rawCfg.losPresets,
        sources: { ...(rawCfg.sources ?? {}), ...(primary.sources ?? {}) },
      };
    } else {
      const primaryBasemap = catalogComposer.getEntriesByKind('basemap')[0];
      if (primaryBasemap) {
        const bCfg = (primaryBasemap.mapConfig ?? {}) as MapConfigJson;
        cfg = {
          ...rawCfg,
          ...bCfg,
          region: primaryBasemap.region ?? bCfg.region ?? rawCfg.region,
          title: primaryBasemap.title ?? bCfg.title ?? rawCfg.title,
          bounds: primaryBasemap.bounds ?? WORLD_BASEMAP_BOUNDS,
          center: primaryBasemap.center ?? [-98.58, 39.83],
          zoom: primaryBasemap.zoom ?? 3.0,
          minZoom: 0,
          maxZoom: 19,
          baseMaxZoom: primaryBasemap.baseMaxZoom ?? bCfg.baseMaxZoom ?? bCfg.maxZoom ?? 6,
          sources: { ...(rawCfg.sources ?? {}), ...(primaryBasemap.sources ?? {}) },
        };
      } else {
        const fallbackData = catalogEntries.find(
          (e) => e.layerKind !== 'viewer' && (e.bounds || e.center),
        );
        if (fallbackData) {
          cfg = {
            ...rawCfg,
            region: fallbackData.region ?? rawCfg.region,
            title: fallbackData.title ?? rawCfg.title,
            bounds: fallbackData.bounds ?? rawCfg.bounds,
            center: fallbackData.center ?? rawCfg.center,
            zoom: fallbackData.zoom ?? rawCfg.zoom,
          };
        }
      }
    }
  }

  if (cfg.title?.trim()) {
    document.title = cfg.title.trim().replace(/^TerraZIM\b/i, 'NoSignalMaps');
  }
  const LAST_CAMERA_STORAGE_KEY = 'nosignal:last-camera-v1';
  type DesktopViewMode = 'streets' | 'topo' | '3d-hybrid' | '3d-lidar' | 'marine';
  interface SavedCameraState {
    lng: number;
    lat: number;
    zoom: number;
    pitch?: number;
    bearing?: number;
    viewMode?: DesktopViewMode;
  }
  const isRegionalEntry = (e: CatalogLayerEntry): boolean =>
    e.layerKind !== 'basemap' && e.id !== 'openmapzim_world_base' && e.region !== 'world-base';
  const getRegionalEntries = (): CatalogLayerEntry[] =>
    (catalogComposer ? catalogComposer.getEntries() : catalogEntries).filter(isRegionalEntry);
  const isUhdEntry = (e: CatalogLayerEntry): boolean =>
    e.layerType === 'terrain-uhd' ||
    e.tier === 'terrain-uhd' ||
    e.layerKind === 'marine-s102-uhd' ||
    (e.lidarMaxZoom ?? 0) >= 15 ||
    (e.uhdBoxes?.length ?? 0) > 0;
  const buildCoverageOutlinesGeoJson = (): GeoJSON.FeatureCollection => ({
    type: 'FeatureCollection',
    features: getRegionalEntries()
      .filter((e) => Array.isArray(e.bounds) && e.bounds.length === 4)
      .map((e) => {
        const [w, s, east, n] = e.bounds!;
        return {
          type: 'Feature' as const,
          geometry: {
            type: 'Polygon' as const,
            coordinates: [[[w, s], [east, s], [east, n], [w, n], [w, s]]],
          },
          properties: {
            id: e.id,
            title: e.title,
            tier: isUhdEntry(e) ? 'uhd' : 'standard',
          },
        };
      }),
  });
  const pointIntersectsAnyRegional = (lng: number, lat: number, entries: CatalogLayerEntry[]): boolean =>
    entries.some((e) => {
      if (!Array.isArray(e.bounds) || e.bounds.length !== 4) return false;
      const [w, s, east, n] = e.bounds;
      return lng >= w - 1.5 && lng <= east + 1.5 && lat >= s - 1.5 && lat <= n + 1.5;
    });
  const readSavedCamera = (): SavedCameraState | null => {
    try {
      const raw = window.localStorage.getItem(LAST_CAMERA_STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw) as Partial<SavedCameraState>;
      if (
        typeof parsed.lng === 'number' && Number.isFinite(parsed.lng) &&
        typeof parsed.lat === 'number' && Number.isFinite(parsed.lat) &&
        typeof parsed.zoom === 'number' && Number.isFinite(parsed.zoom)
      ) {
        return {
          lng: parsed.lng,
          lat: parsed.lat,
          zoom: parsed.zoom,
          pitch: typeof parsed.pitch === 'number' && Number.isFinite(parsed.pitch) ? parsed.pitch : 0,
          bearing: typeof parsed.bearing === 'number' && Number.isFinite(parsed.bearing) ? parsed.bearing : 0,
          viewMode:
            parsed.viewMode === 'streets' ||
            parsed.viewMode === 'topo' ||
            parsed.viewMode === '3d-hybrid' ||
            parsed.viewMode === '3d-lidar' ||
            parsed.viewMode === 'marine'
              ? parsed.viewMode
              : undefined,
        };
      }
    } catch {
      // ignore storage errors
    }
    return null;
  };

  const hasRegionalOfflinePacks =
    hasTerrainArchive ||
    catalogEntries.some(
      (e) =>
        e.layerKind === 'terrazim' ||
        e.layerKind === 'imagery' ||
        e.layerKind === 'streetzim' ||
        e.layerKind === 'marinezim' ||
        e.layerKind === 'marine-s102-uhd',
    );
  const hasAnyBasemap = Boolean(standaloneBasemapEntry) || catalogEntries.some((e) => e.layerKind === 'basemap');
  let datasetBounds: [number, number, number, number] = cfg.bounds ?? DEFAULT_BOUNDS;

  // 4-Tier Smart Camera Resume:
  // (1) explicit URL ?lat=&lon=&zoom=
  // (2) saved localStorage nosignal:last-camera-v1 (if intersects regional pack or online starter active)
  // (3) union bounds over mounted regional offline packs (excluding world base map)
  // (4) Launch #1 fallback: silent geolocation (3s timeout -> z=10) else North America framing
  const urlLat = Number(urlParams.get('lat'));
  const urlLon = Number(urlParams.get('lon') ?? urlParams.get('lng'));
  const urlZoom = Number(urlParams.get('zoom'));
  const hasUrlCamera =
    urlParams.has('lat') && (urlParams.has('lon') || urlParams.has('lng')) &&
    Number.isFinite(urlLat) && Number.isFinite(urlLon) &&
    Math.abs(urlLat) <= 90 && Math.abs(urlLon) <= 180;
  const savedCam = readSavedCamera();
  const initRegional = catalogEntries.filter(isRegionalEntry);
  const isAirGapUrl = urlParams.get('airgap') === '1';
  const onlineStarterAvailable = !hasRegionalOfflinePacks && !isAirGapUrl && typeof navigator !== 'undefined' && navigator.onLine !== false;
  const savedCamUsable = Boolean(
    savedCam && (pointIntersectsAnyRegional(savedCam.lng, savedCam.lat, initRegional) || onlineStarterAvailable),
  );

  let initialCenter: [number, number] = !hasRegionalOfflinePacks && !hasAnyBasemap && !cfg.center ? [-98.58, 39.83] : (cfg.center ?? DEFAULT_CENTER);
  let initialZoom: number = !hasRegionalOfflinePacks && !hasAnyBasemap && cfg.zoom === undefined ? 4.0 : (cfg.zoom ?? DEFAULT_ZOOM);
  let initialPitch = 0;
  let initialBearing = 0;
  let activeViewMode: DesktopViewMode = hasTerrainArchive ? 'topo' : 'streets';
  let pendingRegionFitBounds: [number, number, number, number] | null = null;
  let shouldAttemptLaunchGeo = false;
  let shouldRestoreSavedViewMode = false;
  let shouldAutoEnable3dOnRegionalResume = false;

  if (hasUrlCamera) {
    initialCenter = [urlLon, urlLat];
    initialZoom = Number.isFinite(urlZoom) && urlParams.has('zoom') ? urlZoom : 11;
  } else if (savedCamUsable && savedCam) {
    initialCenter = [savedCam.lng, savedCam.lat];
    initialZoom = savedCam.zoom;
    initialPitch = savedCam.pitch ?? 0;
    initialBearing = savedCam.bearing ?? 0;
    if (savedCam.viewMode) {
      activeViewMode = savedCam.viewMode;
      shouldRestoreSavedViewMode = true;
    }
  } else if (initRegional.length > 0 && isCatalogMode) {
    const withB = initRegional.filter((e) => Array.isArray(e.bounds) && e.bounds.length === 4);
    // Prefer tighter regional packs (<= 20 deg span) over giant continental catch-all packs
    // (like marinezim_na_canada_mexico) so launch focuses straight on the user's region!
    const tighter = withB.filter((e) => {
      const [w, s, east, n] = e.bounds!;
      return (east - w) <= 20 && (n - s) <= 20;
    });
    const focusEntries = tighter.length > 0 ? tighter : withB;
    if (focusEntries.length > 0) {
      let minW = Infinity, minS = Infinity, maxE = -Infinity, maxN = -Infinity;
      for (const e of focusEntries) {
        const [w, s, east, n] = e.bounds!;
        if (w < minW) minW = w;
        if (s < minS) minS = s;
        if (east > maxE) maxE = east;
        if (n > maxN) maxN = n;
      }
      pendingRegionFitBounds = [minW, minS, maxE, maxN];
      initialCenter = [(minW + maxE) * 0.5, (minS + maxN) * 0.5];
      initialZoom = Math.min(11, cfg.zoom ?? 10);
    }
    if (isEmbedDesktop && hasTerrainArchive) {
      shouldAutoEnable3dOnRegionalResume = true;
    }
  } else if (!hasRegionalOfflinePacks) {
    initialCenter = [-98.58, 39.83];
    initialZoom = 4.0;
    shouldAttemptLaunchGeo = isEmbedDesktop && !isAirGapUrl;
  }

  let activeRegion: string | undefined = cfg.region;
  let activeDefaultZoom: number = initialZoom;
  let activeMinZoom: number = !hasRegionalOfflinePacks ? 0 : (cfg.minZoom ?? 8);
  let activeLosPresets = resolveLosPresets(cfg.losPresets);

  if (catalogComposer) {
    catalogComposer.applyInitialSelection(activeTerrainEntry);
  }

  const getActiveBasemapEntry = (): CatalogLayerEntry | null => {
    if (catalogComposer) {
      const entries = catalogComposer.getEntriesByKind('basemap');
      return entries.find((e) => catalogComposer!.isLayerActive(e.id)) ?? null;
    }
    return standaloneBasemapEntry;
  };
  const isBasemapActive = (): boolean => Boolean(getActiveBasemapEntry());
  const isHybridBasemapEntry = (entry: CatalogLayerEntry | null): boolean =>
    Boolean(entry?.sources?.terrainBase && (entry.tier === 'hybrid' || entry.layerKind === 'basemap'));
  const basemapToHybridTerrainOpts = (entry: CatalogLayerEntry): TerrainProtocolOpts => ({
    baseUrl: entry.contentBase,
    bounds: WORLD_BASEMAP_BOUNDS,
    baseTerrainUrl: entry.sources?.terrainBase,
    lidarMinZoom: 99,
    lidarMaxZoom: 0,
    baseMaxZoom: entry.baseMaxZoom ?? entry.maxZoom ?? 6,
    minZoom: entry.minZoom ?? 0,
  });

  const entryToTerrainOpts = (e: CatalogLayerEntry): TerrainProtocolOpts => ({
    baseUrl: e.contentBase,
    bounds: e.bounds ?? DEFAULT_BOUNDS,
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
  });

  const computeUnionBounds = (list: CatalogLayerEntry[]): [number, number, number, number] | null => {
    const withB = list.filter((e) => Array.isArray(e.bounds) && e.bounds.length === 4);
    if (withB.length === 0) return null;
    let minW = Infinity;
    let minS = Infinity;
    let maxE = -Infinity;
    let maxN = -Infinity;
    for (const e of withB) {
      const [w, s, east, n] = e.bounds!;
      if (w < minW) minW = w;
      if (s < minS) minS = s;
      if (east > maxE) maxE = east;
      if (n > maxN) maxN = n;
    }
    return [minW, minS, maxE, maxN];
  };

  const buildFootprintsGeoJson = (list: CatalogLayerEntry[]): GeoJSON.FeatureCollection => {
    if (list.length === 0 || (catalogComposer?.getEntriesByKind('terrazim').length ?? 0) <= 1) {
      return { type: 'FeatureCollection', features: [] };
    }
    return {
      type: 'FeatureCollection',
      features: list
        .filter((e) => Array.isArray(e.bounds) && e.bounds.length === 4)
        .map((e) => {
          const [w, s, east, n] = e.bounds!;
          return {
            type: 'Feature' as const,
            geometry: {
              type: 'Polygon' as const,
              coordinates: [
                [
                  [w, s],
                  [east, s],
                  [east, n],
                  [w, n],
                  [w, s],
                ],
              ],
            },
            properties: {
              id: e.id,
              label: e.title,
              region: e.region ?? e.id,
            },
          };
        }),
    };
  };

  const pickRegionMatch = (kind: 'streetzim' | 'trails' | 'imagery' | 'marinezim'): CatalogLayerEntry | undefined => {
    if (!catalogComposer) return undefined;
    const candidates = catalogComposer.getEntriesByKind(kind);
    if (candidates.length === 0) return undefined;
    const r = activeRegion?.trim().toLowerCase() ?? '';
    if (r) {
      const regionMatch = candidates.find((e) => (e.region ?? '').trim().toLowerCase() === r);
      if (regionMatch) return regionMatch;
    }
    return candidates.find((e) => catalogComposer!.isLayerActive(e.id)) ?? candidates[0];
  };

  const streetEntry = pickRegionMatch('streetzim');
  const trailsEntry = pickRegionMatch('trails');
  const imageryEntry = pickRegionMatch('imagery');

  const isMarineEntry = (e: CatalogLayerEntry) =>
    e.layerKind === 'marinezim' || e.layerKind === 'marine-s102-uhd';
  const bboxAreaOf = (b?: [number, number, number, number]): number =>
    b && b.length === 4 ? Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]) : Number.POSITIVE_INFINITY;
  const getAllMarineEntries = (): CatalogLayerEntry[] =>
    catalogComposer ? catalogComposer.getEntries().filter(isMarineEntry) : [];
  const getActiveMarineEntries = (): CatalogLayerEntry[] =>
    getAllMarineEntries().filter((e) => catalogComposer!.isLayerActive(e.id));
  // Sort largest bbox FIRST (bottom) -> smallest/most-regional bbox LAST (top) so regional
  // NOAA ENC packs (e.g. US Gulf, FL & Keys) draw crisply over broad continental packs!
  const getAllMarineVectorEntries = (): CatalogLayerEntry[] =>
    getAllMarineEntries()
      .filter((e) => e.layerKind === 'marinezim')
      .sort((a, b) => bboxAreaOf(b.bounds) - bboxAreaOf(a.bounds) || a.id.localeCompare(b.id));
  const getActiveMarineVectorEntries = (): CatalogLayerEntry[] =>
    getAllMarineVectorEntries().filter((e) => !catalogComposer || catalogComposer.isLayerActive(e.id));
  const hasAnyMarineVector = (): boolean => getActiveMarineVectorEntries().length > 0;
  const hasAnyMarineCatalog = (): boolean =>
    getAllMarineVectorEntries().length > 0 || hasMarineBathy();

  const buildMarineBathymetryOpts = (entry: CatalogLayerEntry | undefined): MarineBathymetryOpts | null => {
    if (!entry) return null;
    const mCfg = (entry.mapConfig ?? {}) as MapConfigJson;
    const isUhd = entry.layerKind === 'marine-s102-uhd';
    const terrainUrl = mCfg.sources?.terrain ?? entry.sources?.terrain;
    const terrainS102Url = mCfg.sources?.terrainS102 ?? entry.sources?.terrainS102;
    if (!terrainUrl && !terrainS102Url) return null;
    return {
      baseUrl: entry.contentBase,
      terrainUrl: terrainUrl ?? (isUhd ? '' : 'terrain/{z}/{x}/{y}.webp'),
      terrainS102Url: terrainS102Url ?? 'terrain-s102/{z}/{x}/{y}.webp',
      s102MinZoom: mCfg.s102MinZoom ?? entry.s102MinZoom ?? (isUhd ? 16 : 14),
      s102MaxZoom: mCfg.s102MaxZoom ?? entry.s102MaxZoom ?? (isUhd ? 17 : 15),
      maxZoom: mCfg.terrainMaxZoom ?? entry.maxZoom ?? (isUhd ? 17 : 13),
      minZoom: mCfg.minZoom ?? entry.minZoom ?? 0,
      bounds: entry.bounds ?? mCfg.bounds ?? DEFAULT_BOUNDS,
      uhdCoverageBoxes: mCfg.uhdCoverageBoxes ?? entry.uhdCoverageBoxes,
      layerKind: entry.layerKind,
      terrainEncoding: mCfg.terrainEncoding === 'rgba-cm-v2' ? 'rgba-cm-v2' : 'mapbox',
    };
  };
  const computeActiveMarineBathys = (): MarineBathymetryOpts[] =>
    getActiveMarineEntries()
      .map((e) => buildMarineBathymetryOpts(e))
      .filter((b): b is MarineBathymetryOpts => b !== null);
  let activeMarineBathys: MarineBathymetryOpts[] = computeActiveMarineBathys();
  const hasMarineBathy = (): boolean => activeMarineBathys.length > 0;
  const marineMaxZoom = (): number =>
    activeMarineBathys.length > 0
      ? Math.max(...activeMarineBathys.map((b) => Math.max(b.s102MaxZoom ?? 15, b.maxZoom ?? 13)))
      : 0;
  const marineMinZoom = (): number =>
    activeMarineBathys.length > 0
      ? Math.min(...activeMarineBathys.map((b) => b.minZoom ?? 0))
      : 0;
  const marineBoundsUnion = (): [number, number, number, number] | null =>
    activeMarineBathys.length > 0
      ? [
          Math.min(...activeMarineBathys.map((b) => b.bounds[0])),
          Math.min(...activeMarineBathys.map((b) => b.bounds[1])),
          Math.max(...activeMarineBathys.map((b) => b.bounds[2])),
          Math.max(...activeMarineBathys.map((b) => b.bounds[3])),
        ]
      : null;
  const unionWithMarine = (base: [number, number, number, number]): [number, number, number, number] => {
    const mb = marineBoundsUnion();
    return mb
      ? [Math.min(base[0], mb[0]), Math.min(base[1], mb[1]), Math.max(base[2], mb[2]), Math.max(base[3], mb[3])]
      : base;
  };
  const buildMarineUhdGeoJson = (): GeoJSON.FeatureCollection => {
    const features: GeoJSON.Feature[] = [];
    for (const e of getAllMarineEntries()) {
      const mCfg = (e.mapConfig ?? {}) as MapConfigJson;
      const boxes = mCfg.uhdCoverageBoxes ?? e.uhdCoverageBoxes;
      if (!boxes?.length && e.layerKind !== 'marine-s102-uhd') continue;
      const list = boxes?.length ? boxes : e.bounds ? [e.bounds] : [];
      for (const [w, s, ea, n] of list) {
        features.push({
          type: 'Feature',
          properties: { id: e.id },
          geometry: { type: 'Polygon', coordinates: [[[w, s], [ea, s], [ea, n], [w, n], [w, s]]] },
        });
      }
    }
    return { type: 'FeatureCollection', features };
  };
  let marineShader: MarineShaderConfig = createDefaultMarineShaderConfig();
  const getTerrain3dExaggeration = (): number => DEFAULT_LAND_3D_EXAG;
  const getMarineDemBathyScale = (): number | undefined =>
    hasMarineBathy()
      ? Math.max(1, Math.min(10, marineShader.terrain3dExag)) / DEFAULT_LAND_3D_EXAG
      : undefined;

  const initialActiveTerrains = catalogComposer
    ? catalogComposer
        .getEntriesByKind('terrazim')
        .filter((e) => catalogComposer!.isLayerActive(e.id))
    : [];
  const initialActiveBasemap = getActiveBasemapEntry();
  const initialHybridOpts = isHybridBasemapEntry(initialActiveBasemap)
    ? basemapToHybridTerrainOpts(initialActiveBasemap!)
    : null;

  let effectiveTerrainMaxZ = Math.max(cfg.lidarMaxZoom ?? 15, cfg.uhdLidarMaxZoom ?? 15);
  let effectiveTerrainMinZ = hasMarineBathy()
    ? Math.min(cfg.minZoom ?? 8, marineMinZoom())
    : (cfg.minZoom ?? 8);
  if (initialActiveTerrains.length > 0) {
    const archives = initialActiveTerrains.map(entryToTerrainOpts);
    if (initialHybridOpts) archives.push(initialHybridOpts);
    registerTerrainArchives(archives, activeMarineBathys);
    datasetBounds = computeUnionBounds(initialActiveTerrains) ?? datasetBounds;
    effectiveTerrainMaxZ = Math.max(
      ...initialActiveTerrains.map((e) => Math.max(e.lidarMaxZoom ?? 15, e.uhdLidarMaxZoom ?? 15)),
      marineMaxZoom(),
    );
    effectiveTerrainMinZ = Math.min(
      ...initialActiveTerrains.map((e) => e.minZoom ?? 8),
      ...(hasMarineBathy() ? [marineMinZoom()] : []),
    );
    if (initialActiveBasemap) {
      activeMinZoom = 0;
    } else if ((catalogComposer?.getEntriesByKind('terrazim').length ?? 0) > 1) {
      activeMinZoom = 3;
    } else {
      activeMinZoom = Math.min(8, activeMinZoom);
    }
  } else if (initialHybridOpts) {
    registerTerrainArchives([initialHybridOpts], activeMarineBathys);
    effectiveTerrainMaxZ = Math.max(6, initialHybridOpts.baseMaxZoom ?? 6, marineMaxZoom());
    effectiveTerrainMinZ = 0;
    activeMinZoom = 0;
  } else if (hasTerrainArchive) {
    registerTerrainArchives(
      [
        {
          baseUrl: activeTerrainBaseUrl,
          bounds: datasetBounds,
          lidarUrl: cfg.sources?.terrainLidar,
          compare30mUrl: cfg.sources?.terrainCompare30m,
          baseTerrainUrl: cfg.sources?.terrainBase,
          lidarMinZoom: cfg.lidarMinZoom ?? 14,
          lidarMaxZoom: cfg.lidarMaxZoom ?? 15,
          uhdBounds: cfg.uhdBounds,
          uhdLidarMaxZoom: cfg.uhdLidarMaxZoom,
          baseMaxZoom: cfg.baseMaxZoom ?? 13,
          minZoom: cfg.minZoom ?? 8,
        },
      ],
      activeMarineBathys,
    );
    effectiveTerrainMaxZ = Math.max(effectiveTerrainMaxZ, marineMaxZoom());
    if (initialActiveBasemap) {
      activeMinZoom = 0;
    } else {
      activeMinZoom = Math.min(8, activeMinZoom);
    }
  } else {
    registerTerrainArchives([], activeMarineBathys);
    effectiveTerrainMaxZ = Math.max(effectiveTerrainMaxZ, marineMaxZoom());
    if (hasMarineBathy()) {
      effectiveTerrainMinZ = marineMinZoom();
    }
    if (initialActiveBasemap) {
      activeMinZoom = 0;
    }
  }
  effectiveTerrainMinZ = Math.min(effectiveTerrainMinZ, effectiveTerrainMaxZ);

  const explicitStreetZimUrl = urlParams.get('streetzim_url')?.trim();
  const explicitTrailsUrl = urlParams.get('trails_url')?.trim();
  const explicitImageryUrl = urlParams.get('imagery_url')?.trim();

  const streetZim = new StreetZimBridge(activeTerrainBaseUrl);
  const poisRelPath =
    cfg.sources?.backcountryPois ?? cfg.sources?.pois ?? 'data/backcountry_pois.geojson';
  if (isCatalogMode) {
    if (explicitStreetZimUrl) {
      await streetZim.init(poisRelPath, { region: cfg.region });
    } else {
      if (streetEntry) {
        await streetZim.probeSibling(streetEntry.mapConfigUrl);
      }
      if (hasTerrainArchive) {
        await streetZim.loadBundledPois(poisRelPath);
      }
    }
  } else {
    await streetZim.init(poisRelPath, { region: cfg.region });
  }

  let hydrography = await loadHydrographyGeoJson(activeTerrainBaseUrl, cfg.sources?.hydrography);
  const trailsBridge = new TrailsZimBridge(activeTerrainBaseUrl);
  const bundledTrailsCfgUrl =
    !trailsEntry && cfg.sources?.trails
      ? new URL('map-config.json', activeTerrainBaseUrl).href
      : undefined;
  const shouldLoadTrails =
    !isCatalogMode ||
    Boolean(explicitTrailsUrl) ||
    Boolean(trailsEntry) ||
    Boolean(cfg.sources?.trailsSibling) ||
    Boolean(bundledTrailsCfgUrl);
  const trailsStatusInit = shouldLoadTrails
    ? await trailsBridge.init({
        region: cfg.region,
        siblingConfigUrl: trailsEntry?.mapConfigUrl ?? cfg.sources?.trailsSibling ?? bundledTrailsCfgUrl,
        skipSpeculativeProbes: isCatalogMode,
      })
    : trailsBridge.getStatus();

  const imageryBridge = new ImageryZimBridge(activeTerrainBaseUrl);
  const shouldLoadImagery =
    !isCatalogMode ||
    Boolean(explicitImageryUrl) ||
    Boolean(imageryEntry) ||
    Boolean(cfg.sources?.imagerySibling);
  const imageryStatusInit = shouldLoadImagery
    ? await imageryBridge.init({
        region: cfg.region,
        siblingConfigUrl: imageryEntry?.mapConfigUrl ?? cfg.sources?.imagerySibling,
        skipSpeculativeProbes: isCatalogMode,
      })
    : imageryBridge.getStatus();

  const boundariesBridge = new BoundariesZimBridge(activeTerrainBaseUrl);
  const boundaryCatalogEntries = catalogComposer?.getEntriesByKind('boundaries') ?? [];
  const shouldLoadBoundaries =
    boundaryCatalogEntries.length > 0 ||
    Boolean(urlParams.get('boundaries_url')?.trim());
  if (shouldLoadBoundaries) {
    await boundariesBridge.init({
      catalogEntries: boundaryCatalogEntries,
    });
  }

  const poisBridge = new PoisZimBridge(activeTerrainBaseUrl);
  const explicitPoisUrl = urlParams.get('pois_url')?.trim();
  const poiCatalogUrls = [
    ...(explicitPoisUrl ? [explicitPoisUrl] : []),
    ...(catalogComposer?.getEntries() ?? [])
      .filter((e) => e.mapConfig?.schema === 'nosignal.pois-config.v1')
      .map((e) => e.mapConfigUrl),
  ];
  if (poiCatalogUrls.length > 0) {
    await poisBridge.init(poiCatalogUrls);
  }

  const uhdImageryLayers = imageryStatusInit.loaded && imageryStatusInit.tileTemplate ? imageryStatusInit.uhdLayers : [];
  const imageryLayerRanks = new Map<string, number>();
  const allImageryLayerIds: string[] = [
    ...(imageryStatusInit.loaded ? [IMAGERY_LAYER_ID] : []),
    ...uhdImageryLayers.map((l) => l.layerId),
  ];
  if (imageryStatusInit.loaded) {
    const initRank = resolveImageryLayerRank({
      priorityRank: imageryStatusInit.priorityRank,
      tier: imageryStatusInit.tier,
      layerType: imageryStatusInit.layerType,
      layerId: IMAGERY_LAYER_ID,
    });
    for (const lid of allImageryLayerIds) {
      imageryLayerRanks.set(lid, initRank);
    }
  }
  let activeTrailsStatus: TrailsStatus = trailsStatusInit;
  let activeImageryStatus: ImageryStatus = imageryStatusInit;
  const trailsBridgeCache = new Map<string, TrailsZimBridge>();
  if (trailsEntry && trailsStatusInit.loaded) {
    trailsBridgeCache.set(trailsEntry.id, trailsBridge);
  }
  const imageryBridgeCache = new Map<
    string,
    { bridge: ImageryZimBridge; status: ImageryStatus; layerIds: string[] }
  >();
  if (imageryEntry && imageryStatusInit.loaded) {
    imageryBridgeCache.set(imageryEntry.id, {
      bridge: imageryBridge,
      status: imageryStatusInit,
      layerIds: [...allImageryLayerIds],
    });
  }
  const szStatus = streetZim.getStatus();
  const mvtTileTemplate =
    szStatus.siblingTileTemplate ??
    (cfg.sources?.vector
      ? new URL(cfg.sources.vector, activeTerrainBaseUrl).href
          .replace(/%7Bz%7D/gi, '{z}')
          .replace(/%7Bx%7D/gi, '{x}')
          .replace(/%7By%7D/gi, '{y}')
      : null);

  const reliefState: TerrainReliefParams = {
    mode: 'topo_sun',
    compareTier: '1m',
    sunAzimuthDeg: 315,
    sunElevationDeg: 35,
    exaggeration: 2.0,
    multiDir: true,
    minElevM: 1500,
    maxElevM: 2400,
    version: 1,
    castShadows: getCastShadows(),
    themeMode: getReliefThemeMode(),
    ...(hasMarineBathy() ? marineShaderToReliefParams(marineShader) : {}),
  };

  let terrain3dEnabled = false;
  let batterySaverEnabled = false;
  let projectionMode: 'mercator' | 'globe' = 'mercator';
  let overlayVisible = true;
  let hydrographyVisible = hydrography.summary.loaded;
  let trailsVisible = trailsStatusInit.loaded;
  let imageryVisible = imageryStatusInit.loaded;
  let imageryOpacity = imageryStatusInit.opacity;
  const MARINE_SOUNDING_DENSITY_STORAGE_KEY = 'nosignal.marine_sounding_density.v1';
  let marineVisible = hasAnyMarineVector() || hasMarineBathy();
  let catalogReloadEpoch = 0;
  let marineDepthUnit: MarineDepthUnit = 'ft';
  let marineSoundingDensity: MarineSoundingDensity = 'balanced';
  try {
    marineSoundingDensity = normalizeMarineSoundingDensity(
      window.localStorage.getItem(MARINE_SOUNDING_DENSITY_STORAGE_KEY),
    );
  } catch {
    marineSoundingDensity = 'balanced';
  }
  let airspaceVisible = false;
  let pickModeActive = false;
  let pickedPoints: Array<[number, number]> = [];
  let viewshedPickActive = false;
  let viewshedOpacity = 0.65;
  let lastViewshedResult: ViewshedResult | null = null;
  let takCotCount = 0;
  let pendingTakCotMarkers: GeoJSON.FeatureCollection | null = null;
  const defaultAirspaceData = buildDefaultRegionAirspace(initialCenter, datasetBounds, cfg.region);

  const applyTakSyncPayload = (rawDetail: unknown): number => {
    let payload = rawDetail as {
      center?: { lat?: number; lon?: number };
      cotMarkers?: GeoJSON.FeatureCollection;
    } | null;
    if (typeof rawDetail === 'string') {
      try {
        payload = JSON.parse(rawDetail);
      } catch {
        payload = null;
      }
    }
    if (!payload) return takCotCount;
    const markers = payload.cotMarkers;
    if (markers && markers.type === 'FeatureCollection' && Array.isArray(markers.features)) {
      takCotCount = markers.features.length;
      const cotSrc = map.getSource(TAK_COT_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
      if (cotSrc) {
        pendingTakCotMarkers = null;
        cotSrc.setData(markers);
      } else {
        pendingTakCotMarkers = markers;
      }
    }
    const c = payload.center;
    if (c && typeof c.lon === 'number' && typeof c.lat === 'number' && Number.isFinite(c.lon) && Number.isFinite(c.lat)) {
      const [minLon, minLat, maxLon, maxLat] = datasetBounds;
      if (c.lon >= minLon && c.lon <= maxLon && c.lat >= minLat && c.lat <= maxLat) {
        map.panTo([c.lon, c.lat], { duration: 350 });
      }
    }
    return takCotCount;
  };

  const activeDemCfg = resolveDemSourceConfig(cfg);
  const activeVectorEnc = resolveVectorSourceEncoding(cfg);
  let fsr1Enabled = urlParams.get('fsr1') === '1';
  let dayPansharpenEnabled = urlParams.get('pansharpen') === '1';
  const perfHudEnabled = urlParams.get('perf') === '1';
  const perfTelemetry = createPerfTelemetry({ enabled: perfHudEnabled });
  perfTelemetry.setMode({
    shaderMode: 'native-gpu',
    terrainEncoding: activeDemCfg.terrainEncoding,
    vectorEncoding: activeVectorEnc,
    fsr1Enabled,
  });
  // Drop the 64 MiB Float32 elevCache on the GPU relief path and match DEM alpha handling.
  setGpuReliefMode(true);
  setDemTerrainEncoding(activeDemCfg.terrainEncoding);
  const gpuReliefLayer = new GpuReliefLayer('terrazim-gpu-relief-layer', activeDemCfg, {
    mode: reliefState.mode,
    themeMode: reliefState.themeMode,
    sunAzimuthDeg: reliefState.sunAzimuthDeg,
    sunElevationDeg: reliefState.sunElevationDeg,
    exaggeration: reliefState.exaggeration,
    multiDir: reliefState.multiDir,
    castShadows: getCastShadows(),
    minElevM: reliefState.minElevM,
    maxElevM: reliefState.maxElevM,
    fsr1Enabled,
    dayPansharpen: dayPansharpenEnabled,
  });
  const fsr1OverzoomLayer = new Fsr1OverzoomLayer('terrazim-imagery-fsr1-layer', fsr1Enabled);
  const getActiveImageryMaxZoom = (): number | null => {
    let best: number | null = null;
    if (imageryBridgeCache.size > 0 && catalogComposer) {
      for (const [id, item] of imageryBridgeCache.entries()) {
        if (!catalogComposer.isLayerActive(id) || !item.status.loaded) continue;
        const z = item.status.uhdMaxZoom ?? item.status.maxZoom;
        if (Number.isFinite(z)) best = best === null ? z : Math.max(best, z);
      }
      return best;
    }
    if (activeImageryStatus.loaded) {
      const z = activeImageryStatus.uhdMaxZoom ?? activeImageryStatus.maxZoom;
      return Number.isFinite(z) ? z : null;
    }
    return null;
  };

  const makeDemSourceSpec = (
    bounds: [number, number, number, number],
    minzoom: number,
    maxzoom: number,
  ): maplibregl.RasterDEMSourceSpecification =>
    activeDemCfg.maplibreEncoding === 'custom'
      ? {
          type: 'raster-dem',
          tiles: [buildTerrainDemUrl(reliefState.compareTier, reliefState.version, getMarineDemBathyScale())],
          tileSize: activeDemCfg.tileSize,
          encoding: 'custom',
          redFactor: activeDemCfg.redFactor,
          greenFactor: activeDemCfg.greenFactor,
          blueFactor: activeDemCfg.blueFactor,
          baseShift: activeDemCfg.maplibreBaseShift,
          bounds,
          minzoom,
          maxzoom,
        }
      : {
          type: 'raster-dem',
          tiles: [buildTerrainDemUrl(reliefState.compareTier, reliefState.version, getMarineDemBathyScale())],
          tileSize: activeDemCfg.tileSize,
          encoding: 'mapbox',
          bounds,
          minzoom,
          maxzoom,
        };

  // Dedicated DEM sources eliminate MapLibre 6.23.1's `same source for color-relief and 3D terrain` warning
  // and keep land relief + marine bathymetry strictly scoped to their actual data bounds & minzoom!
  const demSourceSpec = makeDemSourceSpec(
    initialHybridOpts ? WORLD_BASEMAP_BOUNDS : unionWithMarine(datasetBounds),
    initialHybridOpts ? 0 : effectiveTerrainMinZ,
    effectiveTerrainMaxZ,
  );
  const initialReliefMinZ = hasTerrainArchive ? Math.max(6, Math.min(effectiveTerrainMinZ, effectiveTerrainMaxZ)) : 6;
  const reliefDemSourceSpec = makeDemSourceSpec(
    hasTerrainArchive ? datasetBounds : unionWithMarine(datasetBounds),
    initialReliefMinZ,
    effectiveTerrainMaxZ,
  );
  const initialMarineBounds = marineBoundsUnion();
  const initialMarineDemSpec = initialMarineBounds
    ? makeDemSourceSpec(
        initialMarineBounds,
        Math.max(6, Math.min(marineMinZoom(), marineMaxZoom() || 15)),
        Math.max(6, marineMaxZoom() || 15),
      )
    : null;

  maplibregl.setWorkerUrl(new URL('./assets/maplibre-gl-worker.mjs', window.location.href).href);
  const map = new maplibregl.Map({
    container: 'map',
    center: initialCenter,
    zoom: initialZoom,
    minZoom: activeMinZoom,
    maxZoom: Math.max(cfg.maxZoom ?? 19, 19),
    maxPitch: 58,
    pixelRatio: Math.min(window.devicePixelRatio || 1, 2.0),
    pitch: initialPitch,
    bearing: initialBearing,
    canvasContextAttributes: { preserveDrawingBuffer: true },
    attributionControl: false,
    style: {
      version: 8,
      sources: {
        'terrazim-tak-cot': {
          type: 'geojson',
          data: { type: 'FeatureCollection', features: [] },
        },
        'nosignal-coverage-outlines': {
          type: 'geojson',
          data: buildCoverageOutlinesGeoJson(),
        },
        'terrazim-coverage-footprints': {
          type: 'geojson',
          data: buildFootprintsGeoJson(initialActiveTerrains),
        },
        'terrazim-marine-uhd-coverage': {
          type: 'geojson',
          data: buildMarineUhdGeoJson(),
        },
        ...(imageryStatusInit.loaded && imageryStatusInit.tileTemplate
          ? {
              [IMAGERY_SOURCE_ID]: {
                type: 'raster' as const,
                tiles: [imageryStatusInit.tileTemplate],
                tileSize: 256,
                bounds: imageryStatusInit.bounds ?? datasetBounds,
                minzoom: imageryStatusInit.minZoom,
                maxzoom: imageryStatusInit.maxZoom,
              },
              ...Object.fromEntries(
                uhdImageryLayers.map((u) => [
                  u.sourceId,
                  {
                    type: 'raster' as const,
                    tiles: [imageryStatusInit.tileTemplate!],
                    tileSize: 256,
                    bounds: u.bounds,
                    minzoom: u.zoom,
                    maxzoom: u.zoom,
                  },
                ]),
              ),
            }
          : {}),
        'terrazim-dem': demSourceSpec,
        'terrazim-relief-dem': reliefDemSourceSpec,
        ...(initialMarineDemSpec ? { 'terrazim-marine-dem': initialMarineDemSpec } : {}),
        'terrazim-hydrography': {
          type: 'geojson',
          data: hydrography.data,
        },
        [TRAILS_SOURCE_ID]: {
          type: 'geojson',
          data: trailsBridge.getGeoJson(),
        },
        'backcountry-pois': {
          type: 'geojson',
          data: streetZim.getBundledGeoJson(),
        },
        'los-overlay': {
          type: 'geojson',
          data: { type: 'FeatureCollection', features: [] },
        },
        'terrazim-planned-route': {
          type: 'geojson',
          data: { type: 'FeatureCollection', features: [] },
        },
        'terrazim-personal-tracks': {
          type: 'geojson',
          data: { type: 'FeatureCollection', features: [] },
        },
      },
      layers: [
        {
          id: 'bg-dark',
          type: 'background',
          paint: { 'background-color': '#0b1015' },
        },
        {
          id: 'terrazim-color-relief-layer',
          type: 'color-relief',
          source: 'terrazim-relief-dem',
          layout: {
            visibility: hasTerrainArchive ? 'visible' : 'none',
          },
          paint: {
            'color-relief-color': buildNativeColorReliefExpression({
              mode: reliefState.mode,
              themeMode: reliefState.themeMode ?? 'day',
              minElevM: reliefState.minElevM,
              maxElevM: reliefState.maxElevM,
              waterOnly: false,
            }),
            'color-relief-opacity': 1,
          },
        },
        {
          id: 'terrazim-relief-layer',
          type: 'hillshade',
          source: 'terrazim-relief-dem',
          layout: {
            visibility: hasTerrainArchive ? 'visible' : 'none',
          },
          paint: buildNativeHillshadePaint({
            method: reliefState.multiDir ? 'multidirectional' : 'igor',
            azimuthDeg: reliefState.sunAzimuthDeg,
            altitudeDeg: reliefState.sunElevationDeg,
            exaggeration: Math.min(1.0, reliefState.exaggeration * 0.25),
            themeMode: reliefState.themeMode ?? 'day',
            multiDir: reliefState.multiDir,
          }),
        },
        {
          id: 'nosignal-coverage-outlines-line',
          type: 'line',
          source: 'nosignal-coverage-outlines',
          layout: { visibility: 'none' },
          paint: {
            'line-color': ['match', ['get', 'tier'], 'uhd', '#a855f7', '#38bdf8'],
            'line-width': ['match', ['get', 'tier'], 'uhd', 1.8, 1.4],
            'line-dasharray': [5, 3],
            'line-opacity': 0.85,
          },
        },
        {
          id: 'terrazim-marine-uhd-outline',
          type: 'line',
          source: 'terrazim-marine-uhd-coverage',
          minzoom: 9,
          maxzoom: 16.5,
          paint: {
            'line-color': '#22d3ee',
            'line-dasharray': [3, 2],
            'line-width': 1.5,
            'line-opacity': ['interpolate', ['linear'], ['zoom'], 9, 0.72, 14.5, 0.55, 15.5, 0],
          },
        },
        {
          id: 'terrazim-footprints-outline',
          type: 'line',
          source: 'terrazim-coverage-footprints',
          layout: { visibility: 'none' },
          paint: {
            'line-color': '#38bdf8',
            'line-width': ['interpolate', ['linear'], ['zoom'], 4, 1.8, 12, 1.2],
            'line-opacity': 0.8,
          },
        },
        ...(imageryStatusInit.loaded && imageryStatusInit.tileTemplate
          ? [
              {
                id: IMAGERY_LAYER_ID,
                type: 'raster' as const,
                source: IMAGERY_SOURCE_ID,
                paint: {
                  'raster-opacity': imageryOpacity,
                  'raster-fade-duration': 0,
                },
              },
              ...uhdImageryLayers.map((u, idx) => ({
                id: u.layerId,
                type: 'raster' as const,
                source: u.sourceId,
                minzoom: u.zoom,
                maxzoom: idx === uhdImageryLayers.length - 1 ? 20 : u.zoom + 1,
                paint: {
                  'raster-opacity': imageryOpacity,
                  'raster-fade-duration': 0,
                },
              })),
            ]
          : []),
        {
          id: 'terrazim-hydro-waterbody-fill',
          type: 'fill',
          source: 'terrazim-hydrography',
          filter: ['==', ['get', 'kind'], 'waterbody'],
          paint: {
            'fill-color': '#145c78',
            'fill-opacity': 0.58,
          },
        },
        {
          id: 'terrazim-hydro-waterbody-outline',
          type: 'line',
          source: 'terrazim-hydrography',
          filter: ['==', ['get', 'kind'], 'waterbody'],
          paint: {
            'line-color': '#4dd2ff',
            'line-width': 1.2,
            'line-opacity': 0.78,
          },
        },
        {
          id: 'terrazim-hydro-intermittent',
          type: 'line',
          source: 'terrazim-hydrography',
          filter: ['==', ['get', 'kind'], 'intermittent'],
          layout: {
            'line-cap': 'round',
            'line-join': 'round',
          },
          paint: {
            'line-color': '#60a5fa',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 0.7, 14, 1.3, 16, 1.9],
            'line-dasharray': [3, 2],
            'line-opacity': 0.65,
          },
        },
        {
          id: 'terrazim-hydro-stream',
          type: 'line',
          source: 'terrazim-hydrography',
          filter: ['==', ['get', 'kind'], 'stream'],
          layout: {
            'line-cap': 'round',
            'line-join': 'round',
          },
          paint: {
            'line-color': '#38bdf8',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 0.9, 13, 1.6, 15, 2.5],
            'line-opacity': 0.85,
          },
        },
        {
          id: 'terrazim-hydro-river-casing',
          type: 'line',
          source: 'terrazim-hydrography',
          filter: ['==', ['get', 'kind'], 'river'],
          layout: {
            'line-cap': 'round',
            'line-join': 'round',
          },
          paint: {
            'line-color': '#062030',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 2.8, 13, 4.2, 15, 5.8],
            'line-opacity': 0.78,
          },
        },
        {
          id: 'terrazim-hydro-river',
          type: 'line',
          source: 'terrazim-hydrography',
          filter: ['==', ['get', 'kind'], 'river'],
          layout: {
            'line-cap': 'round',
            'line-join': 'round',
          },
          paint: {
            'line-color': '#4dd2ff',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.6, 13, 2.7, 15, 3.8],
            'line-opacity': 0.94,
          },
        },
        {
          id: 'terrazim-trails-highway-casing',
          type: 'line',
          source: TRAILS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'highway'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#14181c',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 2.4, 14, 4.6, 16, 6.2],
            'line-opacity': 0.78,
          },
        },
        {
          id: 'terrazim-trails-highway',
          type: 'line',
          source: TRAILS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'highway'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#f3e6c8',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.3, 14, 2.8, 16, 4.0],
            'line-opacity': 0.92,
          },
        },
        {
          id: 'terrazim-trails-fireroad-casing',
          type: 'line',
          source: TRAILS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'fire_road'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#1a1209',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 2.0, 14, 3.8, 16, 5.2],
            'line-opacity': 0.75,
          },
        },
        {
          id: 'terrazim-trails-fireroad',
          type: 'line',
          source: TRAILS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'fire_road'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': [
              'case',
              ['==', ['get', 'level1_closed'], true],
              '#ef4444',
              ['==', ['get', 'out_of_season'], true],
              '#f97316',
              '#f59e0b',
            ],
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.1, 14, 2.3, 16, 3.3],
            'line-dasharray': [4, 2],
            'line-opacity': 0.92,
          },
        },
        {
          id: 'terrazim-trails-fireroad-closed-overlay',
          type: 'line',
          source: TRAILS_SOURCE_ID,
          filter: [
            'all',
            ['==', ['get', 'kind'], 'fire_road'],
            ['any', ['==', ['get', 'level1_closed'], true], ['==', ['get', 'out_of_season'], true]],
          ],
          layout: { 'line-cap': 'butt', 'line-join': 'round' },
          paint: {
            'line-color': ['case', ['==', ['get', 'level1_closed'], true], '#b91c1c', '#fbbf24'],
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.4, 14, 2.7, 16, 3.8],
            'line-dasharray': [1, 2],
            'line-opacity': 0.95,
          },
        },
        {
          id: 'terrazim-trails-path-casing',
          type: 'line',
          source: TRAILS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'trail'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#1c0d07',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.8, 14, 3.2, 16, 4.4],
            'line-opacity': 0.72,
          },
        },
        {
          id: 'terrazim-trails-path',
          type: 'line',
          source: TRAILS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'trail'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#ff6b35',
            'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.0, 14, 2.0, 16, 2.9],
            'line-dasharray': [2, 2],
            'line-opacity': 0.95,
          },
        },
        {
          id: 'streetzim-roads-layer',
          type: 'line',
          source: 'backcountry-pois',
          filter: ['==', ['get', 'kind'], 'road'],
          paint: {
            'line-color': '#e0b86b',
            'line-width': 2.2,
            'line-opacity': 0.85,
          },
        },
        {
          id: 'streetzim-trails-layer',
          type: 'line',
          source: 'backcountry-pois',
          filter: ['==', ['get', 'kind'], 'trail'],
          paint: {
            'line-color': '#ffcf70',
            'line-width': 1.8,
            'line-dasharray': [3, 2],
            'line-opacity': 0.88,
          },
        },
        {
          id: 'streetzim-poi-circles',
          type: 'circle',
          source: 'backcountry-pois',
          filter: ['==', ['geometry-type'], 'Point'],
          paint: {
            'circle-radius': [
              'match',
              ['get', 'kind'],
              'peak',
              6,
              'repeater',
              6.5,
              5,
            ],
            'circle-color': [
              'match',
              ['get', 'kind'],
              'peak',
              '#f2b234',
              'repeater',
              '#4db8ff',
              'water',
              '#38d9c0',
              'camp',
              '#2fd180',
              'viewpoint',
              '#ff8a65',
              '#e8eef4',
            ],
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 1.8,
          },
        },
        {
          id: 'terrazim-planned-route-line',
          type: 'line',
          source: 'terrazim-planned-route',
          filter: ['==', ['geometry-type'], 'LineString'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': '#2fd180', 'line-width': 3.5, 'line-opacity': 0.95 },
        },
        {
          id: 'terrazim-planned-route-wpts',
          type: 'circle',
          source: 'terrazim-planned-route',
          filter: ['==', ['geometry-type'], 'Point'],
          paint: {
            'circle-radius': 5.5,
            'circle-color': '#f2b234',
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 1.8,
          },
        },
        {
          id: 'terrazim-personal-tracks-line',
          type: 'line',
          source: 'terrazim-personal-tracks',
          filter: ['==', ['geometry-type'], 'LineString'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': '#38bdf8', 'line-width': 3.2, 'line-opacity': 0.92 },
        },
        {
          id: 'terrazim-personal-tracks-pts',
          type: 'circle',
          source: 'terrazim-personal-tracks',
          filter: ['==', ['geometry-type'], 'Point'],
          paint: {
            'circle-radius': 5,
            'circle-color': '#38bdf8',
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 1.6,
          },
        },
        {
          id: 'los-sightline-layer',
          type: 'line',
          source: 'los-overlay',
          filter: ['==', ['geometry-type'], 'LineString'],
          paint: {
            'line-color': ['coalesce', ['get', 'color'], '#2fd180'],
            'line-width': 3,
            'line-dasharray': [2, 1.5],
          },
        },
        {
          id: 'los-endpoints-layer',
          type: 'circle',
          source: 'los-overlay',
          filter: ['==', ['geometry-type'], 'Point'],
          paint: {
            'circle-radius': 6,
            'circle-color': ['coalesce', ['get', 'color'], '#f2b234'],
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 2,
          },
        },
        {
          id: TAK_COT_POINT_LAYER_ID,
          type: 'circle',
          source: TAK_COT_SOURCE_ID,
          paint: {
            'circle-radius': 7,
            'circle-color': [
              'case',
              ['==', ['slice', ['coalesce', ['get', 'cotType'], ''], 0, 4], 'a-f-'],
              '#38bdf8',
              ['==', ['slice', ['coalesce', ['get', 'cotType'], ''], 0, 4], 'a-h-'],
              '#ef5350',
              ['==', ['slice', ['coalesce', ['get', 'cotType'], ''], 0, 4], 'a-n-'],
              '#2fd180',
              ['==', ['slice', ['coalesce', ['get', 'cotType'], ''], 0, 4], 'a-u-'],
              '#f2b234',
              '#e06d3b',
            ],
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 2,
          },
        },
        {
          id: TAK_COT_LABEL_LAYER_ID,
          type: 'symbol',
          source: TAK_COT_SOURCE_ID,
          layout: {
            'text-field': ['coalesce', ['get', 'callsign'], ['get', 'uid'], ''],
            'text-size': 11,
            'text-offset': [0, 1.15],
            'text-anchor': 'top',
          },
          paint: {
            'text-color': '#e8eef4',
            'text-halo-color': '#0b1015',
            'text-halo-width': 1.5,
          },
        },
      ],
    },
  });

  map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'top-right');
  const postParent = (msg: Record<string, unknown>): void => {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(msg, '*');
    }
  };
  const sendOpenStore = (res: AreaPickerResult): void => {
    const payload = {
      type: 'nosignal:open-store',
      ...res,
      zoom: Number(map.getZoom().toFixed(2)),
    };
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(payload, '*');
      return;
    }
    const qs = new URLSearchParams({
      view: 'store',
      step: String(res.step),
      intent: res.intent,
      areaMode: res.areaMode,
      bbox: res.bbox.join(','),
      lon: String(res.center[0]),
      lat: String(res.center[1]),
      radius: String(res.radiusMiles),
    });
    window.open(`/mesh/?${qs.toString()}`, '_blank', 'noopener');
  };
  const areaPicker = createAreaPicker(map, {
    embedDesktop: isEmbedDesktop,
    onConfirm: sendOpenStore,
    onUpdate: (upd) => postParent({ type: 'nosignal:area-updated', ...upd }),
    onCancel: () => postParent({ type: 'nosignal:area-picker-closed' }),
  });
  const osmStarter: OnlineOsmStarterHandle = attachOnlineOsmStarter(map, {
    hasOfflineMapPacks: hasRegionalOfflinePacks,
    beforeLayerId: 'terrazim-relief-layer',
    placement: 'top',
    onOpenPacks: /^https?:$/.test(window.location.protocol)
      ? () => areaPicker.open({ intent: 'default', mode: 'pace' })
      : undefined,
  });

  // DOM References
  const btnLayersDrawerClose = document.getElementById('btn-layers-drawer-close') as HTMLButtonElement | null;
  const toggleTopoContours = document.getElementById('toggle-topo-contours') as HTMLInputElement | null;
  const toggleCoordGrid = document.getElementById('toggle-coord-grid') as HTMLInputElement | null;
  const marineReliefBasicRow = document.getElementById('marine-relief-basic-row') as HTMLElement | null;
  const toggleMarineRelief = document.getElementById('toggle-marine-relief') as HTMLInputElement | null;
  const btnOpenMarineControls = document.getElementById('btn-open-marine-controls') as HTMLButtonElement | null;
  const toggleCoverageOutlines = document.getElementById('toggle-coverage-outlines') as HTMLInputElement | null;
  const toggleNightMode = document.getElementById('toggle-night-mode') as HTMLInputElement | null;
  const toggleAirgapMode = document.getElementById('toggle-airgap-mode') as HTMLInputElement | null;
  const setSidebarCollapsed = (collapsed: boolean, resizeMap = true): void => {
    sidebarEl.classList.toggle('collapsed', collapsed);
    btnSidebarToggle.setAttribute('aria-expanded', String(!collapsed));
    postParent({ type: 'nosignal:layers-panel-state', open: !collapsed });
    if (resizeMap) {
      requestAnimationFrame(() => map.resize());
    }
  };
  btnLayersDrawerClose?.addEventListener('click', () => setSidebarCollapsed(true, false));
  const btnUiModeBasic = document.getElementById('btn-ui-mode-basic') as HTMLButtonElement | null;
  const btnUiModeAdvanced = document.getElementById('btn-ui-mode-advanced') as HTMLButtonElement | null;
  const hillshadeGroup = document.getElementById('hillshade-group');
  const airspaceControlsGroup = document.getElementById('airspace-controls-group');
  const uipJsonIoRow = document.getElementById('uip-json-io-row');
  const tierBadge = document.getElementById('tier-badge')!;
  const btnTier1m = document.getElementById('btn-tier-1m')!;
  const btnTier30m = document.getElementById('btn-tier-30m')!;
  const selectMode = document.getElementById('select-land-mode') as HTMLSelectElement;
  const slopeLegend = document.getElementById('slope-legend')!;
  const elevBandGroup = document.getElementById('elev-band-group')!;
  const inputSunAz = document.getElementById('input-sun-az') as HTMLInputElement;
  const inputSunEl = document.getElementById('input-sun-el') as HTMLInputElement;
  const inputExag = document.getElementById('input-exag') as HTMLInputElement;
  const toggleMultidir = document.getElementById('toggle-multidir') as HTMLInputElement;
  const inputMinElev = document.getElementById('input-min-elev') as HTMLInputElement;
  const inputMaxElev = document.getElementById('input-max-elev') as HTMLInputElement;
  const valSunAz = document.getElementById('val-sun-az')!;
  const valSunEl = document.getElementById('val-sun-el')!;
  const valExag = document.getElementById('val-exag')!;
  const valMinElev = document.getElementById('val-min-elev')!;
  const valMaxElev = document.getElementById('val-max-elev')!;
  const btn3dToggle = document.getElementById('btn-3d-toggle')!;
  const btnFlyover = document.getElementById('btn-flyover')!;
  const btnProjectionToggle = document.getElementById('btn-projection-toggle')!;
  const toggleAirspace = document.getElementById('toggle-airspace') as HTMLInputElement;
  const airspaceStatusEl = document.getElementById('airspace-status')!;
  const toggleStreetZim = document.getElementById('toggle-streetzim') as HTMLInputElement;
  const streetZimStatusEl = document.getElementById('streetzim-status')!;
  const toggleHydrography = document.getElementById('toggle-hydrography') as HTMLInputElement;
  const hydrographyStatusEl = document.getElementById('hydrography-status')!;
  const toggleTrails = document.getElementById('toggle-trails') as HTMLInputElement;
  const trailsStatusEl = document.getElementById('trails-status')!;
  const toggleImagery = document.getElementById('toggle-imagery') as HTMLInputElement;
  const imageryOpacityRow = document.getElementById('imagery-opacity-row')!;
  const inputImageryOpacity = document.getElementById('input-imagery-opacity') as HTMLInputElement;
  const valImageryOpacity = document.getElementById('val-imagery-opacity')!;
  const imageryStatusEl = document.getElementById('imagery-status')!;

  const losDrawer = document.getElementById('los-drawer')!;
  const btnLosToggle = document.getElementById('btn-los-toggle')!;
  const btnLosClose = document.getElementById('btn-los-close')!;
  const selectLosPreset = document.getElementById('select-los-preset') as HTMLSelectElement;
  const selectLosFreq = document.getElementById('select-los-freq') as HTMLSelectElement;
  const btnLosPick = document.getElementById('btn-los-pick')!;
  const losStatusPill = document.getElementById('los-status-pill')!;
  const losDistEl = document.getElementById('los-dist')!;
  const losClearanceEl = document.getElementById('los-clearance')!;
  const losReliefEl = document.getElementById('los-relief')!;
  const losGainLossEl = document.getElementById('los-gain-loss')!;
  const losMaxSlopeEl = document.getElementById('los-max-slope')!;
  const losChartEl = document.getElementById('los-chart')!;

  const atakModal = document.getElementById('atak-modal')!;
  const btnExportAtak = document.getElementById('btn-export-atak')!;
  const btnAtakClose = document.getElementById('btn-atak-close')!;
  const btnAtakStart = document.getElementById('btn-atak-start')!;
  const atakStatusText = document.getElementById('atak-status-text')!;
  const atakMetaEl = document.getElementById('atak-meta')!;

  const btnViewshedToggle = document.getElementById('btn-viewshed-toggle')!;
  const viewshedDrawer = document.getElementById('viewshed-drawer')!;
  const btnVsClose = document.getElementById('btn-vs-close')!;
  const vsVisiblePctEl = document.getElementById('vs-visible-pct')!;
  const selectVsMode = document.getElementById('select-vs-mode') as HTMLSelectElement;
  const inputVsObsH = document.getElementById('input-vs-obs-h') as HTMLInputElement;
  const inputVsTgtH = document.getElementById('input-vs-tgt-h') as HTMLInputElement;
  const inputVsRadius = document.getElementById('input-vs-radius') as HTMLInputElement;
  const valVsRadius = document.getElementById('val-vs-radius')!;
  const inputVsOpacity = document.getElementById('input-vs-opacity') as HTMLInputElement;
  const valVsOpacity = document.getElementById('val-vs-opacity')!;
  const toggleVsObstructedRed = document.getElementById('toggle-vs-obstructed-red') as HTMLInputElement;
  const btnVsPick = document.getElementById('btn-vs-pick')!;
  const btnVsRunCenter = document.getElementById('btn-vs-run-center')!;
  const btnVsClear = document.getElementById('btn-vs-clear')!;
  const vsStatusEl = document.getElementById('vs-status')!;
  const btnVsExportKmz = document.getElementById('btn-vs-export-kmz') as HTMLButtonElement;
  const btnVsExportGeoJson = document.getElementById('btn-vs-export-geojson') as HTMLButtonElement;

  const btnKmlToggle = document.getElementById('btn-kml-toggle')!;
  const kmlDrawer = document.getElementById('kml-drawer')!;
  const btnKmlClose = document.getElementById('btn-kml-close')!;
  const kmlCountPill = document.getElementById('kml-count-pill')!;
  const kmlDropzone = document.getElementById('kml-dropzone')!;
  const inputKmlFile = document.getElementById('input-kml-file') as HTMLInputElement;
  const kmlStatusEl = document.getElementById('kml-status')!;
  const kmlFolderListEl = document.getElementById('kml-folder-list')!;
  const btnKmlClear = document.getElementById('btn-kml-clear') as HTMLButtonElement;

  const btnThemeDay = document.getElementById('btn-theme-day') as HTMLButtonElement;
  const btnThemeDim = document.getElementById('btn-theme-dim-night') as HTMLButtonElement;
  const btnThemeRed = document.getElementById('btn-theme-red-light') as HTMLButtonElement;
  const toggleBatterySaver = document.getElementById('toggle-battery-saver') as HTMLInputElement;
  const layerComposerGroup = document.getElementById('layer-composer-group')!;
  const layerComposerList = document.getElementById('layer-composer-list')!;
  const btnComposerFitAll = document.getElementById('btn-composer-fit-all') as HTMLButtonElement | null;
  const toggleCastShadows = document.getElementById('toggle-cast-shadows') as HTMLInputElement;
  const inputSolarTime = document.getElementById('input-solar-time') as HTMLInputElement;
  const valSolarTime = document.getElementById('val-solar-time')!;
  const inputSolarDate = document.getElementById('input-solar-date') as HTMLInputElement;
  const btnSolarNow = document.getElementById('btn-solar-now') as HTMLButtonElement;
  const solarReadout = document.getElementById('solar-readout')!;

  const btnRouteToggle = document.getElementById('btn-route-toggle') as HTMLButtonElement;
  const routeDrawer = document.getElementById('route-drawer')!;
  const btnRouteClose = document.getElementById('btn-route-close')!;
  const routeGraphPill = document.getElementById('route-graph-pill')!;
  const selectRouteMode = document.getElementById('select-route-mode') as HTMLSelectElement;
  const chkRouteTrails = document.getElementById('chk-route-trails') as HTMLInputElement;
  const chkRouteFireRoads = document.getElementById('chk-route-fireroads') as HTMLInputElement;
  const chkRouteHighways = document.getElementById('chk-route-highways') as HTMLInputElement;
  const chkRouteAvoidCliff = document.getElementById('chk-route-avoid-cliff') as HTMLInputElement;
  const btnRoutePick = document.getElementById('btn-route-pick') as HTMLButtonElement;
  const btnRouteUndo = document.getElementById('btn-route-undo') as HTMLButtonElement;
  const btnRouteClear = document.getElementById('btn-route-clear') as HTMLButtonElement;
  const routeStatusEl = document.getElementById('route-status')!;
  const routeDistEl = document.getElementById('route-dist')!;
  const routeTimeEl = document.getElementById('route-time')!;
  const routeGainEl = document.getElementById('route-gain')!;
  const routeSlopeEl = document.getElementById('route-slope')!;
  const routeChartEl = document.getElementById('route-chart')!;
  const btnRouteExportGpx = document.getElementById('btn-route-export-gpx') as HTMLButtonElement;
  const btnRouteExportKml = document.getElementById('btn-route-export-kml') as HTMLButtonElement;

  const btnTracksToggle = document.getElementById('btn-tracks-toggle') as HTMLButtonElement;
  const tracksDrawer = document.getElementById('tracks-drawer')!;
  const btnTracksClose = document.getElementById('btn-tracks-close')!;
  const tracksCountPill = document.getElementById('tracks-count-pill')!;
  const selectActiveTrack = document.getElementById('select-active-track') as HTMLSelectElement;
  const inputTrackName = document.getElementById('input-track-name') as HTMLInputElement;
  const btnTrackNew = document.getElementById('btn-track-new') as HTMLButtonElement;
  const inputTrackNote = document.getElementById('input-track-note') as HTMLInputElement;
  const btnTrackAddPt = document.getElementById('btn-track-add-pt') as HTMLButtonElement;
  const btnTrackAddCenter = document.getElementById('btn-track-add-center') as HTMLButtonElement;
  const btnTrackAddWpt = document.getElementById('btn-track-add-wpt') as HTMLButtonElement;
  const toggleTracksOverlay = document.getElementById('toggle-tracks-overlay') as HTMLInputElement;
  const tracksStatsEl = document.getElementById('tracks-stats')!;
  const inputTrackImport = document.getElementById('input-track-import') as HTMLInputElement;
  const btnTrackExportGpx = document.getElementById('btn-track-export-gpx') as HTMLButtonElement;
  const btnTrackExportKml = document.getElementById('btn-track-export-kml') as HTMLButtonElement;
  const btnTrackExportGeoJson = document.getElementById('btn-track-export-geojson') as HTMLButtonElement;
  const btnTrackDelete = document.getElementById('btn-track-delete') as HTMLButtonElement;

  const telLatLon = document.getElementById('tel-latlon')!;
  const telMgrs = document.getElementById('tel-mgrs')!;
  const telElev = document.getElementById('tel-elev')!;
  const telSlope = document.getElementById('tel-slope')!;
  const telWmm = document.getElementById('tel-wmm')!;
  const telZoom = document.getElementById('tel-zoom')!;
  const telUhdBadge = document.getElementById('tel-uhd-badge');

  streetZimStatusEl.textContent = streetZim.getStatus().label;

  function formatHydrographyLabel(visible: boolean): string {
    if (!hydrography.summary.loaded) {
      return 'No bundled hydrography';
    }
    const base = `${hydrography.summary.flowlineCount.toLocaleString('en-US')} streams · ${hydrography.summary.waterbodyCount.toLocaleString('en-US')} waterbodies (USGS NHD)`;
    return visible ? base : `${base} (Hidden)`;
  }

  toggleHydrography.checked = hydrography.summary.loaded;
  toggleHydrography.disabled = !hydrography.summary.loaded;
  hydrographyStatusEl.textContent = formatHydrographyLabel(hydrographyVisible);

  function formatTrailsLabel(visible: boolean): string {
    if (!activeTrailsStatus.loaded) {
      return 'Optional Trail ZIM not mounted';
    }
    const base = `${activeTrailsStatus.trailCount.toLocaleString('en-US')} trails · ${activeTrailsStatus.fireRoadCount.toLocaleString('en-US')} fire rds · ${activeTrailsStatus.highwayCount.toLocaleString('en-US')} hwys (Trail ZIM)`;
    return visible ? base : `${base} (Hidden)`;
  }

  toggleTrails.checked = activeTrailsStatus.loaded;
  toggleTrails.disabled = !activeTrailsStatus.loaded;
  trailsStatusEl.textContent = formatTrailsLabel(trailsVisible);

  function formatImageryLabel(visible: boolean): string {
    if (!activeImageryStatus.loaded) {
      return 'Optional Imagery ZIM not mounted';
    }
    const uhdTag = activeImageryStatus.uhdMaxZoom ? ` (UHD z${activeImageryStatus.uhdMaxZoom})` : '';
    const tileTotal = activeImageryStatus.eoxTiles + activeImageryStatus.usgsTiles;
    const tileLabel = tileTotal > 0 ? ` · ${tileTotal.toLocaleString('en-US')} tiles` : '';
    const srcLabel =
      activeImageryStatus.eoxTiles > 0
        ? `EOX S2 (${activeImageryStatus.license ?? 'CC-BY-NC-SA 4.0'}) + USGS/NAIP`
        : `${activeImageryStatus.siblingTitle ?? 'Aerial/Satellite Imagery'} (${activeImageryStatus.license ?? 'Public Domain'})`;
    const base = `${srcLabel}${tileLabel}${uhdTag}`;
    return visible ? base : `${base} (Hidden)`;
  }

  toggleImagery.checked = activeImageryStatus.loaded;
  toggleImagery.disabled = !activeImageryStatus.loaded;
  imageryOpacityRow.hidden = !activeImageryStatus.loaded;
  inputImageryOpacity.value = String(Math.round(imageryOpacity * 100));
  valImageryOpacity.textContent = `${Math.round(imageryOpacity * 100)}%`;
  imageryStatusEl.textContent = formatImageryLabel(imageryVisible);
  if (activeImageryStatus.loaded) {
    imageryStatusEl.title = activeImageryStatus.attribution;
  }

  // Inline Day-mode multiply relief pansharpening & auto-FSR 1 overzoom toggles
  const pansharpenLabel = document.createElement('label');
  pansharpenLabel.className = 'check-row';
  pansharpenLabel.style.marginTop = '4px';
  const toggleDayPansharpen = document.createElement('input');
  toggleDayPansharpen.id = 'toggle-day-pansharpen';
  toggleDayPansharpen.type = 'checkbox';
  toggleDayPansharpen.checked = dayPansharpenEnabled;
  pansharpenLabel.append(toggleDayPansharpen, ' Day Relief Pansharpen (Multiply)');

  const fsr1Label = document.createElement('label');
  fsr1Label.className = 'check-row';
  const toggleFsr1Overzoom = document.createElement('input');
  toggleFsr1Overzoom.id = 'toggle-fsr1-overzoom';
  toggleFsr1Overzoom.type = 'checkbox';
  toggleFsr1Overzoom.checked = fsr1Enabled;
  fsr1Label.append(toggleFsr1Overzoom, ' FSR 1 Auto-Overzoom (EASU+RCAS)');
  imageryOpacityRow.append(pansharpenLabel, fsr1Label);

  const syncFsr1OverzoomState = (): void => {
    const z = map.getZoom();
    const maxImgZ = getActiveImageryMaxZoom();
    const imgShown = activeImageryStatus.loaded && imageryVisible;
    fsr1OverzoomLayer.setEnabled(fsr1Enabled);
    fsr1OverzoomLayer.setImageryVisible(imgShown);
    const st = fsr1OverzoomLayer.updateForZoom(z, maxImgZ);
    gpuReliefLayer.setUniforms({ fsr1Enabled });
    gpuReliefLayer.updateFsr1ForZoom(z, imgShown ? maxImgZ : null);
    perfTelemetry.setMode({ fsr1Enabled: st.active });
    applyReliefGlobalState(map, { fsr1Active: st.active });
  };

  const applyDayPansharpen = (on: boolean): void => {
    dayPansharpenEnabled = Boolean(on);
    toggleDayPansharpen.checked = dayPansharpenEnabled;
    const mode = getReliefThemeMode();
    const ps = resolveDayPansharpenPaint({
      themeMode: mode,
      dayPansharpen: dayPansharpenEnabled,
      baseImageryOpacity: imageryOpacity,
    });
    for (const imgId of allImageryLayerIds) {
      if (map.getLayer(imgId)) {
        map.setPaintProperty(imgId, 'raster-layer-blend', ps.blendMode);
      }
    }
    if (map.getLayer('terrazim-relief-layer') || map.getLayer('terrazim-color-relief-layer')) {
      setLandReliefVisibility(shouldShowTerrainRelief());
    }
    gpuReliefLayer.setUniforms({ dayPansharpen: dayPansharpenEnabled });
    applyReliefGlobalState(map, { dayPansharpen: dayPansharpenEnabled });
  };

  toggleDayPansharpen.addEventListener('change', () => applyDayPansharpen(toggleDayPansharpen.checked));
  toggleFsr1Overzoom.addEventListener('change', () => {
    fsr1Enabled = toggleFsr1Overzoom.checked;
    syncFsr1OverzoomState();
  });

  function populateLosPresetsSelect(): void {
    selectLosPreset.innerHTML = '';
    for (const preset of activeLosPresets) {
      const opt = document.createElement('option');
      opt.value = preset.id;
      opt.textContent = preset.label;
      selectLosPreset.appendChild(opt);
    }
    const customOpt = document.createElement('option');
    customOpt.value = 'custom';
    customOpt.textContent = 'Custom 2-Point Map Click';
    selectLosPreset.appendChild(customOpt);
    selectLosPreset.value = activeLosPresets[0].id;
  }
  populateLosPresetsSelect();

  const kmlManager = new KmlOverlayManager(map, () => reliefState.compareTier);

  const getActiveSelectionBounds = (): [number, number, number, number] | undefined =>
    isBasemapActive() ? WORLD_BASEMAP_BOUNDS : undefined;
  const fallbackBasemapMissionBbox: [number, number, number, number] | undefined =
    !hasTerrainArchive && !cfg.defaultMissionBbox && initialActiveBasemap
      ? [
          Math.max(-175, initialCenter[0] - 2),
          Math.max(-80, initialCenter[1] - 1.5),
          Math.min(175, initialCenter[0] + 2),
          Math.min(80, initialCenter[1] + 1.5),
        ]
      : undefined;

  const missionSlicer = new MissionSlicerController({
    map,
    datasetBounds,
    selectionBounds: getActiveSelectionBounds(),
    defaultMissionBbox: cfg.defaultMissionBbox ?? fallbackBasemapMissionBbox,
    defaultMissionName: deriveDefaultMissionName(cfg),
    getReliefParams: () => ({ ...reliefState }),
    getSelectedLayers: () =>
      catalogComposer
        ? Array.from(
            new Set(
              catalogComposer
                .getSelectedLayers()
                .map((e) => (e.layerKind === 'terrazim' ? 'terrain' : e.layerKind)),
            ),
          )
        : undefined,
    getSelectedArchives: () => catalogComposer?.getSelectedArchiveFilenames(),
    onDrawingStart: () => {
      clearAllPickModes();
    },
  });

  // Offline A* Route Planner
  const routePlanner = new RoutePlanner();
  routePlanner.setWaterPolygons(hydrography.data);
  const syncRouteGraph = (): void => {
    const precomputed = trailsBridge.getGraph();
    if (precomputed) {
      routePlanner.setGraph(parsePrecomputedTrailsGraph(precomputed));
      routeGraphPill.textContent = `Graph ${precomputed.edges.length}e`;
    } else if (trailsBridge.getGeoJson().features.length > 0) {
      const g = routePlanner.loadFromGeoJson(trailsBridge.getGeoJson(), 20);
      routeGraphPill.textContent = `GeoJSON ${g.edges.length}e`;
    } else {
      routeGraphPill.textContent = 'Direct Only';
    }
  };
  syncRouteGraph();

  let routePickActive = false;
  let routeWaypoints: RouteWaypoint[] = [];
  let lastRouteResult: RoutePlanResult | null = null;

  function syncRouteOverlay(): void {
    const src = map.getSource('terrazim-planned-route') as maplibregl.GeoJSONSource | undefined;
    if (!src) return;
    if (lastRouteResult) {
      src.setData(lastRouteResult.geojson);
    } else {
      src.setData({
        type: 'FeatureCollection',
        features: routeWaypoints.map((w, idx) => ({
          type: 'Feature' as const,
          properties: { kind: 'route-waypoint', index: idx },
          geometry: { type: 'Point' as const, coordinates: [w.lon, w.lat] },
        })),
      });
    }
  }

  async function recomputePlannedRoute(
    waypointsOverride?: RouteWaypoint[],
    optsOverride?: RouteFilterOptions,
  ): Promise<RoutePlanResult | null> {
    if (waypointsOverride) routeWaypoints = waypointsOverride.map((w) => ({ ...w }));
    btnRouteUndo.disabled = routeWaypoints.length === 0;
    btnRouteClear.disabled = routeWaypoints.length === 0;
    syncRouteOverlay();

    if (routeWaypoints.length < 2) {
      lastRouteResult = null;
      routeDistEl.textContent = '--';
      routeTimeEl.textContent = '--';
      routeGainEl.textContent = '--';
      routeSlopeEl.textContent = '--';
      routeChartEl.innerHTML = '';
      btnRouteExportGpx.disabled = true;
      btnRouteExportKml.disabled = true;
      routeStatusEl.textContent =
        routeWaypoints.length === 1
          ? '1 waypoint placed. Place at least 1 more waypoint.'
          : 'Click Add Waypoints and place 2+ points on the map.';
      return null;
    }

    const mode = selectRouteMode.value as RouteLegMode;
    const styledWps = routeWaypoints.map((w) => ({ ...w, mode: w.mode ?? mode }));
    const res = await routePlanner.planRoute(styledWps, {
      trails: chkRouteTrails.checked,
      fire_roads: chkRouteFireRoads.checked,
      highways: chkRouteHighways.checked,
      avoidSteepAndWater: chkRouteAvoidCliff.checked,
      maxSlopeDeg: 40,
      compareTier: reliefState.compareTier,
      ...optsOverride,
    });
    lastRouteResult = res;
    syncRouteOverlay();
    routeDistEl.textContent = `${res.distanceKm.toFixed(2)} km (${res.distanceMi.toFixed(2)} mi)`;
    routeTimeEl.textContent = `${Math.round(res.durationMin)} min`;
    routeGainEl.textContent = `+${res.ascentM}m / -${res.descentM}m`;
    routeSlopeEl.textContent = `${res.maxSlopeDeg.toFixed(1)}°`;
    routeChartEl.innerHTML = renderLosSvg(res.losCompatible);
    btnRouteExportGpx.disabled = false;
    btnRouteExportKml.disabled = false;
    const snappedCount = res.legs.filter((l) => l.snappedToTrail).length;
    routeStatusEl.textContent = `${routeWaypoints.length} waypoints · ${snappedCount}/${res.legs.length} trail-snapped leg(s).`;
    return res;
  }

  // Personal GPS Tracks (IndexedDB + OPFS, immutable ZIMs)
  const trackStore = new TrackStore();
  let personalTracks: PersonalTrack[] = [];
  let activeTrackId: string | null = null;
  let trackPickMode: 'point' | 'waypoint' | null = null;
  let suppressNextLayerClick = false;
  const isInteractivePickBusy = (): boolean =>
    areaPicker.isActive() ||
    pickModeActive ||
    viewshedPickActive ||
    routePickActive ||
    Boolean(trackPickMode) ||
    missionSlicer.isDrawing() ||
    suppressNextLayerClick;
  const markPickClickHandled = (): void => {
    suppressNextLayerClick = true;
    queueMicrotask(() => {
      suppressNextLayerClick = false;
    });
  };
  const clearAllPickModes = (): void => {
    pickModeActive = false;
    pickedPoints = [];
    viewshedPickActive = false;
    routePickActive = false;
    trackPickMode = null;
    btnLosPick.classList.remove('active');
    btnVsPick.classList.remove('active');
    btnRoutePick.classList.remove('active');
    btnTrackAddPt.classList.remove('active');
    map.getCanvas().style.cursor = '';
  };

  async function syncTracksOverlay(): Promise<void> {
    const src = map.getSource('terrazim-personal-tracks') as maplibregl.GeoJSONSource | undefined;
    const show = toggleTracksOverlay.checked;
    for (const lid of ['terrazim-personal-tracks-line', 'terrazim-personal-tracks-pts']) {
      if (map.getLayer(lid)) {
        map.setLayoutProperty(lid, 'visibility', show ? 'visible' : 'none');
      }
    }
    if (!src) return;
    const fc = show ? await trackStore.toGeoJsonFeatureCollection() : { type: 'FeatureCollection' as const, features: [] };
    src.setData(fc);
  }

  async function refreshTracksUI(): Promise<PersonalTrack[]> {
    personalTracks = await trackStore.listTracks();
    tracksCountPill.textContent = `${personalTracks.length} track${personalTracks.length === 1 ? '' : 's'}`;
    if (!activeTrackId || !personalTracks.some((t) => t.id === activeTrackId)) {
      activeTrackId = personalTracks[0]?.id ?? null;
    }

    selectActiveTrack.innerHTML = '';
    if (personalTracks.length === 0) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No personal tracks yet';
      selectActiveTrack.appendChild(opt);
    } else {
      for (const t of personalTracks) {
        const opt = document.createElement('option');
        opt.value = t.id;
        opt.textContent = `${t.name} (${t.points.length}pts/${t.waypoints.length}wpt)`;
        selectActiveTrack.appendChild(opt);
      }
      if (activeTrackId) selectActiveTrack.value = activeTrackId;
    }

    const active = personalTracks.find((t) => t.id === activeTrackId) ?? null;
    const hasActive = Boolean(active);
    btnTrackExportGpx.disabled = !hasActive;
    btnTrackExportKml.disabled = !hasActive;
    btnTrackExportGeoJson.disabled = !hasActive;
    btnTrackDelete.disabled = !hasActive;

    if (active) {
      tracksStatsEl.textContent =
        `${active.points.length} pts · ${active.waypoints.length} wpts · ` +
        `${((active.distanceM ?? 0) / 1000).toFixed(2)} km · ` +
        `+${active.ascentM ?? 0}m/-${active.descentM ?? 0}m · max ${active.maxGradePct ?? 0}%`;
    } else {
      tracksStatsEl.textContent = 'No track selected · IndexedDB/OPFS local storage (ZIM immutable)';
    }

    await syncTracksOverlay();
    return personalTracks;
  }

  // NOAA Solar Controls
  const todayLocalIso = (() => {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  })();
  inputSolarDate.value = todayLocalIso;

  function applySolarComputation(applyToRelief: boolean, useSystemNow = false): void {
    const c = map.getCenter();
    const mins = Number(inputSolarTime.value);
    valSolarTime.textContent = formatMinutesHHMM(mins);
    const dateVal = inputSolarDate.value || todayLocalIso;
    const now = new Date();
    const res = computeSolarPosition(
      c.lat,
      c.lng,
      dateVal,
      mins,
      useSystemNow ? -now.getTimezoneOffset() : undefined,
    );
    solarReadout.textContent =
      `Rise ${formatMinutesHHMM(res.sunriseMinutes)} · Noon ${formatMinutesHHMM(res.solarNoonMinutes)} · ` +
      `Set ${formatMinutesHHMM(res.sunsetMinutes)} · ${res.statusLabel}`;

    if (applyToRelief) {
      const az = Math.max(0, Math.min(360, Math.round(res.azimuthDeg)));
      const el = Math.max(-15, Math.min(85, Math.round(res.elevationDeg)));
      reliefState.sunAzimuthDeg = az;
      reliefState.sunElevationDeg = el;
      inputSunAz.value = String(az);
      valSunAz.textContent = `${az}°`;
      inputSunEl.value = String(el);
      valSunEl.textContent = `${el}°`;
      if (!batterySaverEnabled || useSystemNow) {
        syncReliefSource(false);
      }
    }
  }
  applySolarComputation(false);

  function applyBasemapThemePaint(mode: ReliefThemeMode): void {
    if (map.getLayer(BASEMAP_RASTER_LAYER_ID)) {
      map.setPaintProperty(
        BASEMAP_RASTER_LAYER_ID,
        'raster-brightness-max',
        mode === 'day' ? 1.0 : mode === 'dim-night' ? 0.44 : 0.32,
      );
      map.setPaintProperty(
        BASEMAP_RASTER_LAYER_ID,
        'raster-saturation',
        mode === 'day' ? 0 : mode === 'dim-night' ? -0.45 : -0.85,
      );
    }
    const basemapLineOp = mode === 'day' ? 0.65 : mode === 'dim-night' ? 0.38 : 0.30;
    for (const blid of BASEMAP_LINE_LAYER_IDS) {
      if (map.getLayer(blid)) {
        map.setPaintProperty(blid, 'line-opacity', basemapLineOp);
      }
    }
  }

  // Display Mode (Day / Dim Night / Red Light) & Battery Saver
  function applyThemeMode(mode: ReliefThemeMode): void {
    setReliefThemeMode(mode);
    reliefState.themeMode = mode;
    document.body.dataset.theme = mode;
    document.body.classList.remove('theme-dim-night', 'theme-red-light');
    if (mode === 'dim-night') document.body.classList.add('theme-dim-night');
    else if (mode === 'red-light') document.body.classList.add('theme-red-light');
    if (toggleNightMode) toggleNightMode.checked = mode !== 'day';

    btnThemeDay.classList.toggle('active', mode === 'day');
    btnThemeDim.classList.toggle('active', mode === 'dim-night');
    btnThemeRed.classList.toggle('active', mode === 'red-light');

    if (map.getLayer('bg-dark')) {
      map.setPaintProperty('bg-dark', 'background-color', mode === 'day' ? '#132a3c' : '#000000');
    }

    const trailOp = mode === 'day' ? 0.92 : mode === 'dim-night' ? 0.52 : 0.42;
    const hydroOp = mode === 'day' ? 0.85 : mode === 'dim-night' ? 0.48 : 0.36;
    for (const tid of ['terrazim-trails-path', 'terrazim-trails-fireroad', 'terrazim-trails-highway']) {
      if (map.getLayer(tid)) map.setPaintProperty(tid, 'line-opacity', trailOp);
    }
    for (const mount of trailsMvtMounts.values()) {
      for (const lid of mount.layerIds) {
        if (
          map.getLayer(lid) &&
          (lid.endsWith('-path') || lid.endsWith('-fireroad') || lid.endsWith('-highway'))
        ) {
          map.setPaintProperty(lid, 'line-opacity', trailOp);
        }
      }
    }
    for (const hid of ['terrazim-hydro-river', 'terrazim-hydro-stream', 'terrazim-hydro-intermittent']) {
      if (map.getLayer(hid)) {
        map.setPaintProperty(hid, 'line-opacity', hydroOp);
        if (mode === 'red-light') map.setPaintProperty(hid, 'line-color', '#7f1d1d');
        else if (mode === 'dim-night') map.setPaintProperty(hid, 'line-color', '#1f5d78');
        else map.setPaintProperty(hid, 'line-color', hid === 'terrazim-hydro-river' ? '#4dd2ff' : hid === 'terrazim-hydro-stream' ? '#38bdf8' : '#60a5fa');
      }
    }
    for (const imgId of allImageryLayerIds) {
      if (map.getLayer(imgId)) {
        map.setPaintProperty(imgId, 'raster-brightness-max', mode === 'day' ? 1.0 : mode === 'dim-night' ? 0.46 : 0.34);
        map.setPaintProperty(imgId, 'raster-saturation', mode === 'day' ? 0 : mode === 'dim-night' ? -0.45 : -0.85);
        map.setPaintProperty(
          imgId,
          'raster-layer-blend',
          buildRasterBlendMode(mode, 'imagery', { pansharpen: dayPansharpenEnabled }),
        );
      }
    }
    applyBasemapThemePaint(mode);
    const contourPal = getContourPalette(mode);
    if (map.getLayer('terrazim-topo-contours-minor')) {
      map.setPaintProperty('terrazim-topo-contours-minor', 'line-color', contourPal.minor);
    }
    if (map.getLayer('terrazim-topo-contours-index')) {
      map.setPaintProperty('terrazim-topo-contours-index', 'line-color', contourPal.index);
    }
    if (map.getLayer('terrazim-topo-contours-labels')) {
      map.setPaintProperty('terrazim-topo-contours-labels', 'text-color', contourPal.text);
      map.setPaintProperty('terrazim-topo-contours-labels', 'text-halo-color', contourPal.halo);
    }

    syncReliefSource(false);
  }

  function applyBatterySaver(on: boolean): void {
    batterySaverEnabled = Boolean(on);
    toggleBatterySaver.checked = batterySaverEnabled;
    if (batterySaverEnabled) {
      if (terrain3dEnabled) apply3dUI(false);
      btn3dToggle.setAttribute('disabled', 'true');
    } else {
      btn3dToggle.removeAttribute('disabled');
    }
  }

  // Dynamic Multi-ZIM Terrain-RGB Rebinding & Multi-ZIM Layer Composer
  const poisCache = new Map<string, GeoJSON.FeatureCollection>();
  const hydroCache = new Map<string, typeof hydrography>();
  if (activeTerrainEntry) {
    poisCache.set(activeTerrainEntry.id, streetZim.getBundledGeoJson());
    hydroCache.set(activeTerrainEntry.id, hydrography);
  }

  function rebuildReliefAndDemSources(): void {
    const activeBm = getActiveBasemapEntry();
    const hasHybridBm = isHybridBasemapEntry(activeBm);
    const activeTerrs = catalogComposer
      ? catalogComposer.getEntriesByKind('terrazim').filter((e) => catalogComposer!.isLayerActive(e.id))
      : [];
    const maxZ = effectiveTerrainMaxZ;
    const minCandidates: number[] = activeTerrs.map((e) => e.minZoom ?? 8);
    if (hasMarineBathy()) minCandidates.push(marineMinZoom());
    const rawMinZ = minCandidates.length > 0 ? Math.min(...minCandidates) : (cfg.minZoom ?? 8);
    const minZ = Math.min(rawMinZ, maxZ);
    const demMinZ = hasHybridBm ? 0 : minZ;
    const was3d = Boolean(map.getTerrain()) || terrain3dEnabled;
    if (map.getTerrain()) {
      map.setTerrain(null);
    }

    const prevVis = map.getLayer('terrazim-relief-layer')
      ? map.getLayoutProperty('terrazim-relief-layer', 'visibility')
      : undefined;
    const reliefLayerVisible =
      prevVis === 'none' || !shouldShowTerrainRelief() || !hasTerrainArchive ? 'none' : 'visible';
    for (const lid of [
      'terrazim-color-relief-layer',
      'terrazim-relief-layer',
      'terrazim-marine-relief-layer',
      'terrazim-marine-hillshade-layer',
      'terrazim-gpu-relief-layer',
    ]) {
      if (map.getLayer(lid)) map.removeLayer(lid);
    }
    for (const sid of [
      'terrazim-relief',
      'terrazim-marine-relief',
      'terrazim-relief-dem',
      'terrazim-marine-dem',
      'terrazim-dem',
    ]) {
      if (map.getSource(sid)) map.removeSource(sid);
    }

    const reliefSourceBounds = unionWithMarine(datasetBounds);
    const rebuiltDemSpec = makeDemSourceSpec(
      hasHybridBm ? WORLD_BASEMAP_BOUNDS : reliefSourceBounds,
      demMinZ,
      maxZ,
    );
    map.addSource('terrazim-dem', rebuiltDemSpec);
    const rebuiltDem = map.getSource('terrazim-dem') as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
    rebuiltDem?.setPremultiplyAlpha?.(false);

    const rebuiltReliefMinZ = hasTerrainArchive ? Math.max(6, Math.min(demMinZ, maxZ)) : 6;
    map.addSource(
      'terrazim-relief-dem',
      makeDemSourceSpec(hasTerrainArchive ? datasetBounds : reliefSourceBounds, rebuiltReliefMinZ, maxZ),
    );
    const rebuiltReliefDem = map.getSource('terrazim-relief-dem') as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
    rebuiltReliefDem?.setPremultiplyAlpha?.(false);

    const styleLayers = map.getStyle().layers ?? [];
    const beforeId = styleLayers.find(
      (l: maplibregl.LayerSpecification) => l.id !== 'bg-dark' && !l.id.startsWith('terrazim-basemap-'),
    )?.id;
    map.addLayer(
      {
        id: 'terrazim-color-relief-layer',
        type: 'color-relief',
        source: 'terrazim-relief-dem',
        layout: {
          visibility: hasTerrainArchive ? reliefLayerVisible : 'none',
        },
        paint: {
          'color-relief-color': buildNativeColorReliefExpression({
            mode: reliefState.mode,
            themeMode: reliefState.themeMode ?? 'day',
            minElevM: reliefState.minElevM,
            maxElevM: reliefState.maxElevM,
            waterOnly: false,
          }),
          'color-relief-opacity': 1,
        },
      },
      beforeId,
    );
    map.addLayer(
      {
        id: 'terrazim-relief-layer',
        type: 'hillshade',
        source: 'terrazim-relief-dem',
        layout: {
          visibility: hasTerrainArchive ? reliefLayerVisible : 'none',
        },
        paint: buildNativeHillshadePaint({
          method: reliefState.multiDir ? 'multidirectional' : 'igor',
          azimuthDeg: reliefState.sunAzimuthDeg,
          altitudeDeg: reliefState.sunElevationDeg,
          exaggeration: Math.min(1.0, reliefState.exaggeration * 0.25),
          themeMode: reliefState.themeMode ?? 'day',
          multiDir: reliefState.multiDir,
        }),
      },
      beforeId,
    );

    const mb = marineBoundsUnion();
    if (mb) {
      const mMinZ = Math.max(6, Math.min(marineMinZoom(), marineMaxZoom() || 15));
      const mMaxZ = Math.max(mMinZ, marineMaxZoom() || 15);
      map.addSource('terrazim-marine-dem', makeDemSourceSpec(mb, mMinZ, mMaxZ));
      const rebuiltMarineDem = map.getSource('terrazim-marine-dem') as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
      rebuiltMarineDem?.setPremultiplyAlpha?.(false);
      const showMarineRelief = marineVisible && hasMarineBathy() ? 'visible' : 'none';
      map.addLayer({
        id: 'terrazim-marine-relief-layer',
        type: 'color-relief',
        source: 'terrazim-marine-dem',
        layout: { visibility: showMarineRelief },
        paint: {
          'color-relief-color': buildNativeColorReliefExpression({
            mode: 'topo_sun',
            themeMode: reliefState.themeMode ?? 'day',
            minElevM: reliefState.minElevM,
            maxElevM: reliefState.maxElevM,
            waterOnly: true,
            marinePalette: marineShader.palette,
            marineMinDepthM: marineShader.minDepthM,
            marineMaxDepthM: marineShader.maxDepthM,
          }),
          'color-relief-opacity': marineShader.opacity,
        },
      });
      map.addLayer({
        id: 'terrazim-marine-hillshade-layer',
        type: 'hillshade',
        source: 'terrazim-marine-dem',
        layout: { visibility: showMarineRelief },
        paint: buildNativeHillshadePaint({
          method: marineShader.multiDir ? 'multidirectional' : 'igor',
          azimuthDeg: marineShader.sunAzimuthDeg,
          altitudeDeg: marineShader.sunElevationDeg,
          exaggeration: Math.min(0.75, marineShader.exaggeration * 0.16),
          themeMode: reliefState.themeMode ?? 'day',
          multiDir: marineShader.multiDir,
        }),
      });
    }
    if (!map.getLayer(gpuReliefLayer.id)) {
      map.addLayer(gpuReliefLayer);
    }
    if (!map.getLayer(fsr1OverzoomLayer.id)) {
      map.addLayer(fsr1OverzoomLayer);
    }
    setLandReliefVisibility(reliefLayerVisible === 'visible');

    map.setMinZoom(activeBm ? 0 : projectionMode === 'globe' ? 1 : activeMinZoom);
    map.setMaxZoom(Math.max(maxZ, 19));
    if (was3d && !batterySaverEnabled) {
      map.setTerrain({ source: 'terrazim-dem', exaggeration: getTerrain3dExaggeration() });
    }
    sync3dToggleLabel();
    missionSlicer.syncRenderReadout();
    enforceLayerZOrder();
  }

  function focusTerrainEntry(entry: CatalogLayerEntry, flyCamera = false): void {
    activeTerrainEntry = entry;
    activeTerrainBaseUrl = entry.contentBase;
    activeRegion = entry.region;
    const focusBounds = entry.bounds ?? datasetBounds;
    const nextCenter: [number, number] = entry.center ?? [
      (focusBounds[0] + focusBounds[2]) / 2,
      (focusBounds[1] + focusBounds[3]) / 2,
    ];
    activeDefaultZoom = entry.zoom ?? DEFAULT_ZOOM;
    const pCfg = (entry.mapConfig ?? {}) as MapConfigJson;
    activeLosPresets = resolveLosPresets(entry.losPresets ?? pCfg.losPresets);
    populateLosPresetsSelect();
    if (entry.title) document.title = entry.title.replace(/^TerraZIM\b/i, 'NoSignalMaps');

    missionSlicer.updateDatasetContext({
      datasetBounds: focusBounds,
      selectionBounds: getActiveSelectionBounds(),
      defaultMissionBbox: pCfg.defaultMissionBbox,
      defaultMissionName: deriveDefaultMissionName({ ...pCfg, region: entry.region, title: entry.title }),
    });

    if (flyCamera) {
      if (entry.bounds) {
        map.fitBounds(entry.bounds, {
          padding: 40,
          maxZoom: entry.zoom ?? DEFAULT_ZOOM,
          duration: 650,
        });
      } else {
        map.flyTo({ center: nextCenter, zoom: activeDefaultZoom, duration: 650 });
      }
    }
  }

  async function syncComposedTerrain(rebuildSources = true): Promise<void> {
    if (!catalogComposer) return;
    const allTerrains = catalogComposer.getEntriesByKind('terrazim');
    const activeEntries = allTerrains.filter((e) => catalogComposer!.isLayerActive(e.id));
    const activeBasemap = getActiveBasemapEntry();
    const hybridOpts = isHybridBasemapEntry(activeBasemap)
      ? basemapToHybridTerrainOpts(activeBasemap!)
      : null;

    activeMarineBathys = computeActiveMarineBathys();
    const fpSrc = map.getSource('terrazim-coverage-footprints') as maplibregl.GeoJSONSource | undefined;
    fpSrc?.setData(buildFootprintsGeoJson(activeEntries));
    const uhdSrc = map.getSource('terrazim-marine-uhd-coverage') as maplibregl.GeoJSONSource | undefined;
    uhdSrc?.setData(buildMarineUhdGeoJson());

    if (activeEntries.length === 0) {
      hasTerrainArchive = false;
      registerTerrainArchives(hybridOpts ? [hybridOpts] : [], activeMarineBathys);
      if (hybridOpts || hasMarineBathy()) {
        effectiveTerrainMaxZ = Math.max(6, hybridOpts?.baseMaxZoom ?? 6, marineMaxZoom());
        activeMinZoom = hybridOpts ? 0 : marineMinZoom();
        if (rebuildSources) {
          rebuildReliefAndDemSources();
        }
      } else if (terrain3dEnabled) {
        apply3dUI(false);
      }
      setLandReliefVisibility(false);
      const poiSrc = map.getSource('backcountry-pois') as maplibregl.GeoJSONSource | undefined;
      poiSrc?.setData({ type: 'FeatureCollection', features: [] });
      const hydroSrc = map.getSource('terrazim-hydrography') as maplibregl.GeoJSONSource | undefined;
      hydroSrc?.setData({ type: 'FeatureCollection', features: [] });
      toggleHydrography.disabled = true;
      applyHydrographyUI(false);
      routePlanner.setWaterPolygons({ type: 'FeatureCollection', features: [] });
      streetZimStatusEl.textContent = 'Bundled POIs (0)';
      ensureMarineLayerAttached();
      syncMarineBasicControls();
      sync3dTerrainStatusBadge();
      return;
    }

    hasTerrainArchive = true;
    datasetBounds = computeUnionBounds(activeEntries) ?? DEFAULT_BOUNDS;
    activeMinZoom = activeBasemap ? 0 : (allTerrains.length > 1 ? 3 : Math.min(8, activeEntries[0].minZoom ?? 8));
    effectiveTerrainMaxZ = Math.max(
      ...activeEntries.map((e) => Math.max(e.lidarMaxZoom ?? 15, e.uhdLidarMaxZoom ?? 15)),
      marineMaxZoom() || 15,
    );
    effectiveTerrainMinZ = Math.min(
      ...activeEntries.map((e) => e.minZoom ?? 8),
      ...(hasMarineBathy() ? [marineMinZoom()] : []),
      effectiveTerrainMaxZ,
    );

    if (!activeTerrainEntry || !activeEntries.some((e) => e.id === activeTerrainEntry!.id)) {
      focusTerrainEntry(activeEntries[0], false);
    }

    const archives = activeEntries.map(entryToTerrainOpts);
    if (hybridOpts) archives.push(hybridOpts);
    registerTerrainArchives(archives, activeMarineBathys);
    if (rebuildSources) {
      rebuildReliefAndDemSources();
    }
    setLandReliefVisibility(shouldShowTerrainRelief());

    await Promise.all(
      activeEntries.map(async (e) => {
        if (!poisCache.has(e.id)) {
          const poisPath = e.sources?.backcountryPois ?? e.sources?.pois ?? 'data/backcountry_pois.geojson';
          const sz = new StreetZimBridge(e.contentBase);
          await sz.loadBundledPois(poisPath);
          poisCache.set(e.id, sz.getBundledGeoJson());
        }
        if (!hydroCache.has(e.id)) {
          const h = await loadHydrographyGeoJson(e.contentBase, e.sources?.hydrography);
          hydroCache.set(e.id, h);
        }
      }),
    );

    const mergedPoiFeatures = activeEntries.flatMap((e) => poisCache.get(e.id)?.features ?? []);
    const poiSrc = map.getSource('backcountry-pois') as maplibregl.GeoJSONSource | undefined;
    poiSrc?.setData({ type: 'FeatureCollection', features: mergedPoiFeatures });

    const focusRegion = activeTerrainEntry?.region ?? activeEntries[0].region;
    const szLabel =
      activeEntries.length === 1 && (!focusRegion || focusRegion === 'us-ca-yosemite')
        ? `Bundled Yosemite POIs (${mergedPoiFeatures.length})`
        : `Bundled POIs (${mergedPoiFeatures.length})`;
    streetZimStatusEl.textContent = overlayVisible ? szLabel : `${szLabel} (Hidden)`;

    const hydroResults = activeEntries
      .map((e) => hydroCache.get(e.id))
      .filter((h): h is typeof hydrography => Boolean(h && h.summary.loaded));
    const mergedHydroFeatures = hydroResults.flatMap((h) => h.data.features);
    hydrography = {
      data: { type: 'FeatureCollection', features: mergedHydroFeatures },
      summary: {
        loaded: hydroResults.length > 0,
        visible: hydroResults.length > 0,
        featureCount: mergedHydroFeatures.length,
        flowlineCount: hydroResults.reduce((acc, h) => acc + h.summary.flowlineCount, 0),
        waterbodyCount: hydroResults.reduce((acc, h) => acc + h.summary.waterbodyCount, 0),
      },
    };
    const hydroSrc = map.getSource('terrazim-hydrography') as maplibregl.GeoJSONSource | undefined;
    hydroSrc?.setData(hydrography.data);
    toggleHydrography.disabled = !hydrography.summary.loaded;
    applyHydrographyUI(hydrography.summary.loaded);
    routePlanner.setWaterPolygons(hydrography.data);
    ensureMarineLayerAttached();
    syncMarineBasicControls();
    sync3dTerrainStatusBadge();
    enforceLayerZOrder();
  }

  const trailsMvtMounts = new Map<string, { sourceId: string; layerIds: string[]; tileUrl: string }>();

  function syncTrailsMvtMounts(items: Array<{ id: string; bridge: TrailsZimBridge }>): void {
    const desired = new Map<string, { tileUrl: string; sourceLayer: string; minzoom: number; maxzoom: number; bounds?: [number, number, number, number] }>();
    for (const { id, bridge } of items) {
      const st = bridge.getStatus();
      if (!st.loaded || !st.mvtTileUrl) continue;
      const tileUrl =
        catalogReloadEpoch > 0
          ? `${st.mvtTileUrl}${st.mvtTileUrl.includes('?') ? '&' : '?'}v=${catalogReloadEpoch}`
          : st.mvtTileUrl;
      desired.set(id, {
        tileUrl,
        sourceLayer: st.mvtSourceLayer ?? 'trails',
        minzoom: st.mvtMinZoom ?? 6,
        maxzoom: st.mvtMaxZoom ?? 14,
        bounds: st.bounds,
      });
    }

    for (const [id, mount] of Array.from(trailsMvtMounts.entries())) {
      const want = desired.get(id);
      if (!want || want.tileUrl !== mount.tileUrl || !map.getSource(mount.sourceId)) {
        for (const lid of mount.layerIds) {
          if (map.getLayer(lid)) map.removeLayer(lid);
        }
        if (map.getSource(mount.sourceId)) map.removeSource(mount.sourceId);
        trailsMvtMounts.delete(id);
      }
    }

    const vis = trailsVisible ? 'visible' : 'none';
    for (const [id, spec] of desired.entries()) {
      if (trailsMvtMounts.has(id)) continue;
      const safeSlug = id.replace(/[^a-zA-Z0-9_-]/g, '_');
      const sourceId = `terrazim-trails-mvt-${safeSlug}`;
      map.addSource(sourceId, {
        type: 'vector',
        encoding: resolveVectorSourceEncoding(undefined, spec.tileUrl),
        tiles: [spec.tileUrl],
        minzoom: spec.minzoom,
        maxzoom: spec.maxzoom,
        ...(spec.bounds ? { bounds: spec.bounds } : {}),
      });
      const layerIds: string[] = [];
      const addTrailLayer = (
        suffix: string,
        filter: maplibregl.FilterSpecification,
        paint: Record<string, unknown>,
        lineCap: 'round' | 'butt' = 'round',
      ) => {
        const lid = `${sourceId}-${suffix}`;
        map.addLayer({
          id: lid,
          type: 'line',
          source: sourceId,
          'source-layer': spec.sourceLayer,
          filter,
          layout: { visibility: vis, 'line-cap': lineCap, 'line-join': 'round' },
          paint,
        } as maplibregl.LayerSpecification);
        layerIds.push(lid);
      };
      addTrailLayer('highway-casing', ['==', ['get', 'kind'], 'highway'], {
        'line-color': '#14181c',
        'line-width': ['interpolate', ['linear'], ['zoom'], 10, 2.4, 14, 4.6, 16, 6.2],
        'line-opacity': 0.78,
      });
      addTrailLayer('highway', ['==', ['get', 'kind'], 'highway'], {
        'line-color': '#f3e6c8',
        'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.3, 14, 2.8, 16, 4.0],
        'line-opacity': 0.92,
      });
      addTrailLayer('fireroad-casing', ['==', ['get', 'kind'], 'fire_road'], {
        'line-color': '#1a1209',
        'line-width': ['interpolate', ['linear'], ['zoom'], 10, 2.0, 14, 3.8, 16, 5.2],
        'line-opacity': 0.75,
      });
      addTrailLayer('fireroad', ['==', ['get', 'kind'], 'fire_road'], {
        'line-color': [
          'case',
          ['==', ['get', 'level1_closed'], true],
          '#ef4444',
          ['==', ['get', 'out_of_season'], true],
          '#f97316',
          '#f59e0b',
        ],
        'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.1, 14, 2.3, 16, 3.3],
        'line-dasharray': [4, 2],
        'line-opacity': 0.92,
      });
      addTrailLayer(
        'fireroad-closed-overlay',
        [
          'all',
          ['==', ['get', 'kind'], 'fire_road'],
          ['any', ['==', ['get', 'level1_closed'], true], ['==', ['get', 'out_of_season'], true]],
        ],
        {
          'line-color': ['case', ['==', ['get', 'level1_closed'], true], '#b91c1c', '#fbbf24'],
          'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.4, 14, 2.7, 16, 3.8],
          'line-dasharray': [1, 2],
          'line-opacity': 0.95,
        },
        'butt',
      );
      addTrailLayer('path-casing', ['==', ['get', 'kind'], 'trail'], {
        'line-color': '#1c0d07',
        'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.8, 14, 3.2, 16, 4.4],
        'line-opacity': 0.72,
      });
      addTrailLayer('path', ['==', ['get', 'kind'], 'trail'], {
        'line-color': '#ff6b35',
        'line-width': ['interpolate', ['linear'], ['zoom'], 10, 1.0, 14, 2.0, 16, 2.9],
        'line-dasharray': [2, 2],
        'line-opacity': 0.95,
      });
      trailsMvtMounts.set(id, { sourceId, layerIds, tileUrl: spec.tileUrl });
    }
    enforceLayerZOrder();
  }

  async function syncComposedTrails(): Promise<void> {
    if (!catalogComposer) return;
    const activeEntries = catalogComposer
      .getEntriesByKind('trails')
      .filter((e) => catalogComposer!.isLayerActive(e.id));

    if (activeEntries.length === 0) {
      const trailsSrc = map.getSource(TRAILS_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
      trailsSrc?.setData({ type: 'FeatureCollection', features: [] });
      syncTrailsMvtMounts([]);
      activeTrailsStatus = {
        ...activeTrailsStatus,
        loaded: false,
        visible: false,
        featureCount: 0,
        trailCount: 0,
        fireRoadCount: 0,
        highwayCount: 0,
      };
      toggleTrails.disabled = true;
      applyTrailsUI(false);
      routePlanner.loadFromGeoJson({ type: 'FeatureCollection', features: [] }, 20);
      routeGraphPill.textContent = 'Direct Only';
      return;
    }

    const loadedBridges: Array<{ id: string; bridge: TrailsZimBridge }> = [];
    for (const entry of activeEntries) {
      let bridge = trailsBridgeCache.get(entry.id);
      if (!bridge) {
        bridge = new TrailsZimBridge(activeTerrainBaseUrl);
        await bridge.init({
          region: entry.region,
          siblingConfigUrl: entry.mapConfigUrl,
          skipSpeculativeProbes: true,
        });
        if (bridge.getStatus().loaded) {
          trailsBridgeCache.set(entry.id, bridge);
        }
      }
      if (bridge.getStatus().loaded) {
        loadedBridges.push({ id: entry.id, bridge });
      }
    }

    const mergedFeatures = loadedBridges.flatMap(({ bridge }) => bridge.getGeoJson().features);
    const mergedFc: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: mergedFeatures,
    };
    const trailsSrc = map.getSource(TRAILS_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    trailsSrc?.setData(mergedFc);
    syncTrailsMvtMounts(loadedBridges);

    let trailCount = 0;
    let fireRoadCount = 0;
    let highwayCount = 0;
    for (const { bridge } of loadedBridges) {
      const st = bridge.getStatus();
      trailCount += st.trailCount;
      fireRoadCount += st.fireRoadCount;
      highwayCount += st.highwayCount;
    }

    activeTrailsStatus = {
      foundSibling: loadedBridges.length > 0,
      loaded: loadedBridges.length > 0,
      visible: loadedBridges.length > 0,
      siblingTitle:
        loadedBridges.length === 1
          ? loadedBridges[0].bridge.getStatus().siblingTitle
          : `${loadedBridges.length} Trail ZIMs`,
      featureCount: mergedFeatures.length > 0 ? mergedFeatures.length : trailCount + fireRoadCount + highwayCount,
      trailCount,
      fireRoadCount,
      highwayCount,
      hasGraph: loadedBridges.some(({ bridge }) => bridge.getStatus().hasGraph),
    };

    toggleTrails.disabled = !activeTrailsStatus.loaded;
    applyTrailsUI(activeTrailsStatus.loaded);

    if (loadedBridges.length === 1 && loadedBridges[0].bridge.getGraph()) {
      const g = loadedBridges[0].bridge.getGraph()!;
      routePlanner.setGraph(parsePrecomputedTrailsGraph(g));
      routeGraphPill.textContent = `Graph ${g.edges.length}e`;
    } else if (mergedFeatures.length > 0) {
      const g = routePlanner.loadFromGeoJson(mergedFc, 20);
      routeGraphPill.textContent = `GeoJSON ${g.edges.length}e`;
    } else {
      routeGraphPill.textContent = 'Direct Only';
    }
  }

  async function syncComposedImagery(): Promise<void> {
    if (!catalogComposer) return;
    const activeEntries = catalogComposer
      .getEntriesByKind('imagery')
      .filter((e) => catalogComposer!.isLayerActive(e.id));

    const beforeId = map.getLayer('terrazim-hydro-waterbody-fill')
      ? 'terrazim-hydro-waterbody-fill'
      : undefined;

    for (const entry of activeEntries) {
      let cached = imageryBridgeCache.get(entry.id);
      if (!cached) {
        const bridge = new ImageryZimBridge(activeTerrainBaseUrl);
        const st = await bridge.init({
          region: entry.region,
          siblingConfigUrl: entry.mapConfigUrl,
          skipSpeculativeProbes: true,
        });
        if (st.loaded && st.tileTemplate) {
          const safeId = entry.id.replace(/[^a-zA-Z0-9_-]/g, '_');
          const srcId = `${IMAGERY_SOURCE_ID}-${safeId}`;
          const lyrId = `${IMAGERY_LAYER_ID}-${safeId}`;
          const layerIds: string[] = [];

          if (!map.getSource(srcId)) {
            map.addSource(srcId, {
              type: 'raster',
              tiles: [st.tileTemplate],
              tileSize: 256,
              bounds: st.bounds ?? entry.bounds ?? datasetBounds,
              minzoom: st.minZoom,
              maxzoom: st.maxZoom,
            });
          }
          const layerRank = resolveImageryLayerRank({
            priorityRank: st.priorityRank,
            tier: st.tier,
            layerType: st.layerType,
            layerId: lyrId,
          });
          if (!map.getLayer(lyrId)) {
            const curMode = getReliefThemeMode();
            map.addLayer(
              {
                id: lyrId,
                type: 'raster',
                source: srcId,
                paint: {
                  'raster-opacity': imageryOpacity,
                  'raster-fade-duration': 0,
                  'raster-brightness-max': curMode === 'day' ? 1.0 : curMode === 'dim-night' ? 0.46 : 0.34,
                  'raster-saturation': curMode === 'day' ? 0 : curMode === 'dim-night' ? -0.45 : -0.85,
                  'raster-layer-blend': buildRasterBlendMode(curMode, 'imagery', {
                    pansharpen: dayPansharpenEnabled,
                  }),
                },
              },
              beforeId,
            );
          }
          imageryLayerRanks.set(lyrId, layerRank);
          layerIds.push(lyrId);
          if (!allImageryLayerIds.includes(lyrId)) {
            allImageryLayerIds.push(lyrId);
          }

          for (let idx = 0; idx < st.uhdLayers.length; idx += 1) {
            const u = st.uhdLayers[idx];
            const uSrcId = `${srcId}-uhd-z${u.zoom}`;
            const uLyrId = `${lyrId}-uhd-z${u.zoom}`;
            if (!map.getSource(uSrcId)) {
              map.addSource(uSrcId, {
                type: 'raster',
                tiles: [st.tileTemplate],
                tileSize: 256,
                bounds: u.bounds,
                minzoom: u.zoom,
                maxzoom: u.zoom,
              });
            }
            if (!map.getLayer(uLyrId)) {
              const curMode = getReliefThemeMode();
              map.addLayer(
                {
                  id: uLyrId,
                  type: 'raster',
                  source: uSrcId,
                  minzoom: u.zoom,
                  maxzoom: idx === st.uhdLayers.length - 1 ? 20 : u.zoom + 1,
                  paint: {
                    'raster-opacity': imageryOpacity,
                    'raster-fade-duration': 0,
                    'raster-layer-blend': buildRasterBlendMode(curMode, 'imagery', {
                      pansharpen: dayPansharpenEnabled,
                    }),
                  },
                },
                beforeId,
              );
            }
            imageryLayerRanks.set(uLyrId, layerRank);
            layerIds.push(uLyrId);
            if (!allImageryLayerIds.includes(uLyrId)) {
              allImageryLayerIds.push(uLyrId);
            }
          }

          cached = { bridge, status: st, layerIds };
          imageryBridgeCache.set(entry.id, cached);
        }
      }
    }

    const activeIds = new Set(activeEntries.map((e) => e.id));
    let totalEox = 0;
    let totalUsgs = 0;
    let maxUhd: number | null = null;
    let maxImgZoom = 0;
    let loadedAny = false;
    const attributions: string[] = [];
    const licenses: string[] = [];

    for (const [id, item] of imageryBridgeCache.entries()) {
      const isSelected = activeIds.has(id);
      if (isSelected && item.status.loaded) {
        loadedAny = true;
        totalEox += item.status.eoxTiles;
        totalUsgs += item.status.usgsTiles;
        maxImgZoom = Math.max(maxImgZoom, item.status.maxZoom);
        if (item.status.uhdMaxZoom !== null) {
          maxUhd = maxUhd === null ? item.status.uhdMaxZoom : Math.max(maxUhd, item.status.uhdMaxZoom);
        }
        if (item.status.attribution) {
          attributions.push(item.status.attribution);
        }
        if (item.status.license) {
          licenses.push(item.status.license);
        }
      }
      const vis = isSelected && imageryVisible ? 'visible' : 'none';
      for (const lid of item.layerIds) {
        if (map.getLayer(lid)) {
          map.setLayoutProperty(lid, 'visibility', vis);
          map.setPaintProperty(lid, 'raster-opacity', imageryOpacity);
        }
      }
    }

    activeImageryStatus = {
      ...activeImageryStatus,
      foundSibling: loadedAny,
      loaded: loadedAny,
      visible: loadedAny && imageryVisible,
      maxZoom: loadedAny ? maxImgZoom : activeImageryStatus.maxZoom,
      uhdMaxZoom: maxUhd,
      eoxTiles: totalEox,
      usgsTiles: totalUsgs,
      attribution: attributions[0] ?? activeImageryStatus.attribution,
      license: licenses.length > 0 ? Array.from(new Set(licenses)).join(' / ') : activeImageryStatus.license,
    };

    toggleImagery.disabled = !loadedAny;
    imageryOpacityRow.hidden = !loadedAny;
    if (loadedAny && attributions[0]) {
      imageryStatusEl.title = attributions[0];
    }
    applyImageryUI(loadedAny && activeEntries.length > 0 && imageryVisible);
    syncFsr1OverzoomState();
  }

  let basemapLoaded = false;
  let basemapEntryCurrent: CatalogLayerEntry | null = null;
  const basemapVectorsCache = new Map<string, GeoJSON.FeatureCollection>();
  const attachedBasemapLayerIds = new Set<string>();

  function findBasemapBeforeLayerId(): string | undefined {
    const styleLayers = map.getStyle()?.layers ?? [];
    return styleLayers.find(
      (l) => l.id !== 'bg-dark' && !l.id.startsWith('terrazim-basemap-'),
    )?.id;
  }

  function normalizeTileTemplateUrl(rel: string, base: string): string {
    return new URL(rel, base).href
      .replace(/%7Bz%7D/gi, '{z}')
      .replace(/%7Bx%7D/gi, '{x}')
      .replace(/%7By%7D/gi, '{y}');
  }

  function setBasemapLayersVisibility(visible: boolean): void {
    const vis = visible ? 'visible' : 'none';
    for (const lid of attachedBasemapLayerIds) {
      if (map.getLayer(lid)) {
        map.setLayoutProperty(lid, 'visibility', vis);
      }
    }
  }

  async function syncComposedBasemap(): Promise<void> {
    const activeEntry = getActiveBasemapEntry();
    if (!activeEntry) {
      setBasemapLayersVisibility(false);
      return;
    }

    if (basemapLoaded && basemapEntryCurrent?.id === activeEntry.id) {
      setBasemapLayersVisibility(true);
      return;
    }

    basemapEntryCurrent = activeEntry;
    const sources = activeEntry.sources ?? {};
    const addBasemapLayer = (spec: maplibregl.LayerSpecification) => {
      if (!map.getLayer(spec.id)) {
        map.addLayer(spec, findBasemapBeforeLayerId());
      }
      attachedBasemapLayerIds.add(spec.id);
    };

    if (sources.basemap) {
      const rasterTpl = normalizeTileTemplateUrl(sources.basemap, activeEntry.contentBase);
      const rasterSrc = map.getSource(BASEMAP_RASTER_SOURCE_ID) as
        | maplibregl.RasterTileSource
        | undefined;
      if (rasterSrc) {
        rasterSrc.setTiles([rasterTpl]);
      } else {
        map.addSource(BASEMAP_RASTER_SOURCE_ID, {
          type: 'raster',
          tiles: [rasterTpl],
          tileSize: 256,
          bounds: activeEntry.bounds ?? WORLD_BASEMAP_BOUNDS,
          minzoom: activeEntry.minZoom ?? 0,
          maxzoom: activeEntry.maxZoom ?? 6,
        });
      }
      addBasemapLayer({
        id: BASEMAP_RASTER_LAYER_ID,
        type: 'raster',
        source: BASEMAP_RASTER_SOURCE_ID,
        paint: {
          'raster-opacity': 1,
          'raster-fade-duration': 0,
        },
      });
    }

    if (sources.basemapVectors) {
      const vecUrl = new URL(sources.basemapVectors, activeEntry.contentBase).href;
      let fc = basemapVectorsCache.get(vecUrl);
      if (!fc) {
        try {
          const resp = await fetch(vecUrl);
          if (resp.ok) {
            const parsed = (await resp.json()) as GeoJSON.FeatureCollection;
            if (parsed && Array.isArray(parsed.features)) {
              fc = parsed;
              basemapVectorsCache.set(vecUrl, fc);
            }
          }
        } catch {
          // Optional vector overlay fetch failed
        }
      }
      if (fc) {
        const vecSrc = map.getSource(BASEMAP_VECTORS_SOURCE_ID) as
          | maplibregl.GeoJSONSource
          | undefined;
        if (vecSrc) {
          vecSrc.setData(fc);
        } else {
          map.addSource(BASEMAP_VECTORS_SOURCE_ID, {
            type: 'geojson',
            data: fc,
          });
        }
        addBasemapLayer({
          id: 'terrazim-basemap-water-fill',
          type: 'fill',
          source: BASEMAP_VECTORS_SOURCE_ID,
          filter: ['==', ['get', 'layer'], 'lake'],
          paint: { 'fill-color': '#10344a', 'fill-opacity': 0.55 },
        });
        addBasemapLayer({
          id: 'terrazim-basemap-parks-fill',
          type: 'fill',
          source: BASEMAP_VECTORS_SOURCE_ID,
          filter: ['==', ['get', 'layer'], 'park'],
          paint: { 'fill-color': '#1f4d36', 'fill-opacity': 0.28 },
        });
        addBasemapLayer({
          id: 'terrazim-basemap-waterway',
          type: 'line',
          source: BASEMAP_VECTORS_SOURCE_ID,
          filter: ['==', ['get', 'layer'], 'river'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#38bdf8',
            'line-width': ['interpolate', ['linear'], ['zoom'], 0, 0.6, 6, 1.3, 10, 1.8],
            'line-opacity': 0.65,
          },
        });
        addBasemapLayer({
          id: 'terrazim-basemap-roads',
          type: 'line',
          source: BASEMAP_VECTORS_SOURCE_ID,
          filter: ['==', ['get', 'layer'], 'highway'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#d9b46a',
            'line-width': ['interpolate', ['linear'], ['zoom'], 2, 0.5, 6, 1.2, 10, 2.0],
            'line-opacity': 0.62,
          },
        });
        addBasemapLayer({
          id: 'terrazim-basemap-borders',
          type: 'line',
          source: BASEMAP_VECTORS_SOURCE_ID,
          filter: ['in', ['get', 'layer'], ['literal', ['country', 'state']]],
          paint: {
            'line-color': ['case', ['==', ['get', 'layer'], 'country'], '#94a3b8', '#64748b'],
            'line-width': ['case', ['==', ['get', 'layer'], 'country'], 1.2, 0.75],
            'line-opacity': 0.72,
          },
        });
        addBasemapLayer({
          id: 'terrazim-basemap-places-label',
          type: 'symbol',
          source: BASEMAP_VECTORS_SOURCE_ID,
          filter: ['in', ['get', 'layer'], ['literal', ['city', 'park']]],
          layout: {
            'text-field': ['coalesce', ['get', 'name'], ''],
            'text-size': ['interpolate', ['linear'], ['zoom'], 2, 9, 6, 11, 10, 13],
            'text-allow-overlap': false,
          },
          paint: {
            'text-color': '#d8e2ec',
            'text-halo-color': '#0b1015',
            'text-halo-width': 1.4,
            'text-opacity': 0.85,
          },
        });
      }
    }

    if (sources.basemapMvt) {
      const mvtTpl = normalizeTileTemplateUrl(sources.basemapMvt, activeEntry.contentBase);
      const bCfg = (activeEntry.mapConfig ?? {}) as MapConfigJson;
      if (!map.getSource(BASEMAP_MVT_SOURCE_ID)) {
        map.addSource(BASEMAP_MVT_SOURCE_ID, {
          type: 'vector',
          encoding: resolveVectorSourceEncoding(bCfg, mvtTpl),
          tiles: [mvtTpl],
          minzoom: activeEntry.minZoom ?? 0,
          maxzoom: bCfg.vectorMaxZoom ?? activeEntry.maxZoom ?? 8,
        });
      }
      addBasemapLayer({
        id: 'terrazim-basemap-mvt-water',
        type: 'fill',
        source: BASEMAP_MVT_SOURCE_ID,
        'source-layer': 'water',
        paint: { 'fill-color': '#10344a', 'fill-opacity': 0.55 },
      });
      addBasemapLayer({
        id: 'terrazim-basemap-mvt-roads',
        type: 'line',
        source: BASEMAP_MVT_SOURCE_ID,
        'source-layer': 'transportation',
        paint: { 'line-color': '#d9b46a', 'line-width': 1.2, 'line-opacity': 0.65 },
      });
      addBasemapLayer({
        id: 'terrazim-basemap-mvt-boundaries',
        type: 'line',
        source: BASEMAP_MVT_SOURCE_ID,
        'source-layer': 'boundary',
        paint: { 'line-color': '#94a3b8', 'line-width': 1.0, 'line-opacity': 0.65 },
      });
    }

    basemapLoaded = attachedBasemapLayerIds.size > 0;
    applyBasemapThemePaint(getReliefThemeMode());
    setBasemapLayersVisibility(Boolean(getActiveBasemapEntry()));
  }

  interface MarineVectorMount {
    entryId: string;
    sourceId: string;
    prefix: string;
    layerIds: string[];
    soundingLayerId?: string;
    contourLabelLayerId?: string;
    fillLayerId?: string;
    isRaster: boolean;
  }
  const marineVectorMounts = new Map<string, MarineVectorMount>();

  function syncMarineBasicControls(): void {
    const hasAnyMarine = hasAnyMarineVector() || hasMarineBathy();
    if (marineReliefBasicRow) marineReliefBasicRow.hidden = !hasAnyMarine;
    if (toggleMarineRelief) toggleMarineRelief.checked = marineVisible && hasAnyMarine;
    if (marineSoundingsRow) marineSoundingsRow.hidden = !hasAnyMarineVector();
  }

  function setLandReliefVisibility(visible: boolean): void {
    const vis: 'visible' | 'none' = visible && hasTerrainArchive ? 'visible' : 'none';
    const hillshadeVis: 'visible' | 'none' =
      (visible ||
        (dayPansharpenEnabled && imageryVisible && activeImageryStatus.loaded && activeViewMode !== 'streets')) &&
      hasTerrainArchive
        ? 'visible'
        : 'none';
    if (map.getLayer('terrazim-color-relief-layer')) {
      map.setLayoutProperty('terrazim-color-relief-layer', 'visibility', vis);
    }
    if (map.getLayer('terrazim-relief-layer')) {
      map.setLayoutProperty('terrazim-relief-layer', 'visibility', hillshadeVis);
    }
    if (map.getLayer('terrazim-gpu-relief-layer')) {
      map.setLayoutProperty('terrazim-gpu-relief-layer', 'visibility', vis);
    }
  }

  function setMarineReliefLayersVisible(visible: boolean): void {
    const vis: 'visible' | 'none' = visible && hasMarineBathy() ? 'visible' : 'none';
    for (const lid of ['terrazim-marine-relief-layer', 'terrazim-marine-hillshade-layer']) {
      if (map.getLayer(lid)) {
        map.setLayoutProperty(lid, 'visibility', vis);
      }
    }
  }

  function applyMarineVisibility(on: boolean): void {
    const hasAnyMarine = hasAnyMarineVector() || hasMarineBathy();
    marineVisible = on && hasAnyMarine;
    setMarineReliefLayersVisible(marineVisible);
    for (const mount of marineVectorMounts.values()) {
      const entryActive =
        marineVisible && (!catalogComposer || catalogComposer.isLayerActive(mount.entryId));
      for (const lid of mount.layerIds) {
        if (!map.getLayer(lid)) continue;
        if (lid === mount.soundingLayerId) {
          map.setLayoutProperty(
            lid,
            'visibility',
            entryActive && marineSoundingDensity !== 'off' ? 'visible' : 'none',
          );
        } else if (lid === mount.fillLayerId) {
          // Hide flat ENC DEPARE blue when S-102 shaded bathymetry is active so it never washes out relief
          map.setLayoutProperty(
            lid,
            'visibility',
            entryActive && !hasMarineBathy() ? 'visible' : 'none',
          );
        } else {
          map.setLayoutProperty(lid, 'visibility', entryActive ? 'visible' : 'none');
        }
      }
    }
    // Keep compatibility with any standalone legacy terrazim-marine-fill layer if present
    if (map.getLayer('terrazim-marine-fill')) {
      const isTracked = Array.from(marineVectorMounts.values()).some(
        (m) => m.fillLayerId === 'terrazim-marine-fill',
      );
      if (!isTracked) {
        map.setLayoutProperty(
          'terrazim-marine-fill',
          'visibility',
          marineVisible && !hasMarineBathy() ? 'visible' : 'none',
        );
      }
    }
    syncMarineBasicControls();
    sync3dToggleLabel();
    enforceLayerZOrder();
  }

  function setMarineDepthUnit(unit: MarineDepthUnit): void {
    marineDepthUnit = unit === 'm' ? 'm' : 'ft';
    for (const mount of marineVectorMounts.values()) {
      if (mount.soundingLayerId && map.getLayer(mount.soundingLayerId)) {
        map.setLayoutProperty(
          mount.soundingLayerId,
          'text-field',
          buildMarineSoundingTextField(marineDepthUnit),
        );
      }
      if (mount.contourLabelLayerId && map.getLayer(mount.contourLabelLayerId)) {
        map.setLayoutProperty(
          mount.contourLabelLayerId,
          'text-field',
          buildMarineContourTextField(marineDepthUnit),
        );
      }
    }
    const sel = document.getElementById('select-uip-depth-units') as HTMLSelectElement | null;
    if (sel && sel.value !== marineDepthUnit) sel.value = marineDepthUnit;
  }

  function setMarineSoundingDensity(density: MarineSoundingDensity): void {
    marineSoundingDensity = normalizeMarineSoundingDensity(density);
    try {
      window.localStorage.setItem(MARINE_SOUNDING_DENSITY_STORAGE_KEY, marineSoundingDensity);
    } catch {
      // Ignore storage quota/privacy restrictions
    }
    for (const mount of marineVectorMounts.values()) {
      if (!mount.soundingLayerId || !map.getLayer(mount.soundingLayerId)) continue;
      const entryActive =
        marineVisible && (!catalogComposer || catalogComposer.isLayerActive(mount.entryId));
      map.setLayoutProperty(
        mount.soundingLayerId,
        'text-padding',
        getMarineSoundingPadding(marineSoundingDensity),
      );
      map.setLayoutProperty(
        mount.soundingLayerId,
        'visibility',
        entryActive && marineSoundingDensity !== 'off' ? 'visible' : 'none',
      );
      map.setLayerZoomRange(
        mount.soundingLayerId,
        getMarineSoundingMinZoom(marineSoundingDensity),
        24,
      );
    }
    const sidebarSel = document.getElementById('select-marine-sounding-density') as HTMLSelectElement | null;
    if (sidebarSel && sidebarSel.value !== marineSoundingDensity) sidebarSel.value = marineSoundingDensity;
    const hudSel = document.getElementById('select-uip-sounding-density') as HTMLSelectElement | null;
    if (hudSel && hudSel.value !== marineSoundingDensity) hudSel.value = marineSoundingDensity;
  }

  const marineSoundingsRow = document.getElementById('marine-soundings-row');
  const selectMarineSoundingDensity = document.getElementById('select-marine-sounding-density') as HTMLSelectElement | null;
  if (selectMarineSoundingDensity) {
    selectMarineSoundingDensity.value = marineSoundingDensity;
    selectMarineSoundingDensity.addEventListener('change', () => {
      setMarineSoundingDensity(normalizeMarineSoundingDensity(selectMarineSoundingDensity.value));
    });
  }
  if (marineSoundingsRow) {
    marineSoundingsRow.hidden = !hasAnyMarineVector();
  }

  function renderLayerComposer(): void {
    if (!catalogComposer) return;
    const dataEntries = catalogComposer.getEntries().filter((e) => e.layerKind !== 'viewer');
    if (dataEntries.length === 0) {
      layerComposerGroup.hidden = true;
      return;
    }
    layerComposerGroup.hidden = false;
    layerComposerList.innerHTML = '';

    for (const entry of dataEntries) {
      const row = document.createElement('div');
      row.className = 'composer-row';

      const left = document.createElement('label');
      left.style.display = 'inline-flex';
      left.style.alignItems = 'center';
      left.style.gap = '6px';
      left.style.cursor = 'pointer';
      left.style.flex = '1';
      left.style.minWidth = '0';

      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = catalogComposer.isLayerActive(entry.id);
      cb.dataset.layerId = entry.id;
      cb.dataset.layerKind = entry.layerKind;
      cb.setAttribute('data-testid', `composer-layer-${entry.id}`);
      cb.addEventListener('change', async () => {
        catalogComposer!.setLayerActive(entry.id, cb.checked);
        if (entry.layerKind === 'basemap') {
          await syncComposedBasemap();
          if (isHybridBasemapEntry(entry)) {
            await syncComposedTerrain(true);
          }
          missionSlicer.setSelectionBounds(getActiveSelectionBounds());
          applyProjectionUI(projectionMode);
        } else if (entry.layerKind === 'terrazim') {
          if (cb.checked && !activeTerrainEntry) {
            focusTerrainEntry(entry, false);
          }
          await syncComposedTerrain(true);
        } else if (entry.layerKind === 'streetzim') {
          if (cb.checked) overlayVisible = true;
          else if (
            catalogComposer!
              .getEntriesByKind('streetzim')
              .every((e) => !catalogComposer!.isLayerActive(e.id))
          ) {
            overlayVisible = false;
          }
          applyOverlayUI(overlayVisible);
        } else if (entry.layerKind === 'trails') {
          if (cb.checked) trailsVisible = true;
          await syncComposedTrails();
        } else if (entry.layerKind === 'imagery') {
          if (cb.checked) imageryVisible = true;
          await syncComposedImagery();
        } else if (isMarineEntry(entry)) {
          await syncComposedTerrain(true);
          applyMarineVisibility(getActiveMarineEntries().length > 0);
          uiProfileHud?.syncMarineReadout();
        } else if (entry.layerKind === 'boundaries') {
          boundariesBridge.setVisible(cb.checked);
        }
      });

      const title = document.createElement('span');
      title.textContent = entry.title;
      left.append(cb, title);

      const right = document.createElement('span');
      right.className = 'composer-row-right';

      if (entry.bounds || entry.layerKind === 'basemap') {
        const focusBtn = document.createElement('button');
        focusBtn.type = 'button';
        focusBtn.className = 'composer-focus-btn';
        focusBtn.textContent = 'Focus';
        focusBtn.title = `Zoom to ${entry.title}`;
        focusBtn.setAttribute('data-testid', `composer-focus-${entry.id}`);
        focusBtn.addEventListener('click', async () => {
          if (!catalogComposer!.isLayerActive(entry.id)) {
            catalogComposer!.setLayerActive(entry.id, true);
            cb.checked = true;
            if (entry.layerKind === 'basemap') {
              await syncComposedBasemap();
              if (isHybridBasemapEntry(entry)) {
                await syncComposedTerrain(true);
              }
              missionSlicer.setSelectionBounds(getActiveSelectionBounds());
              applyProjectionUI(projectionMode);
            } else if (entry.layerKind === 'terrazim') {
              await syncComposedTerrain(true);
            } else if (entry.layerKind === 'streetzim') {
              applyOverlayUI(true);
            } else if (entry.layerKind === 'trails') {
              trailsVisible = true;
              await syncComposedTrails();
            } else if (entry.layerKind === 'imagery') {
              imageryVisible = true;
              await syncComposedImagery();
            } else if (isMarineEntry(entry)) {
              await syncComposedTerrain(true);
              applyMarineVisibility(getActiveMarineEntries().length > 0);
              uiProfileHud?.syncMarineReadout();
            } else if (entry.layerKind === 'boundaries') {
              boundariesBridge.setVisible(true);
            }
          }
          if (entry.layerKind === 'basemap') {
            const targetCenter: [number, number] =
              entry.center ??
              (entry.bounds
                ? [(entry.bounds[0] + entry.bounds[2]) / 2, (entry.bounds[1] + entry.bounds[3]) / 2]
                : [-98.58, 39.83]);
            map.flyTo({
              center: targetCenter,
              zoom: entry.zoom ?? 3.0,
              duration: 650,
            });
            return;
          }
          if (entry.layerKind === 'terrazim') {
            focusTerrainEntry(entry, true);
          } else if (entry.bounds) {
            map.fitBounds(entry.bounds, { padding: 40, maxZoom: entry.zoom ?? DEFAULT_ZOOM, duration: 650 });
          }
        });
        right.appendChild(focusBtn);
      }

      const badge = document.createElement('span');
      badge.className = 'composer-kind';
      badge.textContent = entry.layerKind;
      right.appendChild(badge);

      row.append(left, right);
      layerComposerList.appendChild(row);
    }
  }
  renderLayerComposer();

  btnComposerFitAll?.addEventListener('click', () => {
    if (!catalogComposer) return;
    const allTerrains = catalogComposer.getEntriesByKind('terrazim');
    const selected = allTerrains.filter((e) => catalogComposer!.isLayerActive(e.id));
    const ub = computeUnionBounds(selected.length > 0 ? selected : allTerrains);
    if (ub) {
      map.fitBounds(ub, { padding: 60, maxZoom: 9.5, duration: 700 });
      return;
    }
    const activeBm = getActiveBasemapEntry();
    if (activeBm) {
      map.flyTo({
        center: activeBm.center ?? [-98.58, 39.83],
        zoom: activeBm.zoom ?? 3.0,
        duration: 700,
      });
    }
  });

  function syncMarineShaderIntoReliefState(): void {
    if (!hasMarineBathy()) return;
    Object.assign(reliefState, marineShaderToReliefParams(marineShader));
  }

  let autoMarineTimer: ReturnType<typeof setTimeout> | null = null;
  let autoMarineInflight = false;
  async function applyAutoMarineDepthRange(force = false): Promise<MarineShaderConfig> {
    if (!hasMarineBathy() || !marineShader.autoMode) return { ...marineShader, customColors: [...marineShader.customColors] as [string, string, string] };
    if (autoMarineInflight && !force) return { ...marineShader, customColors: [...marineShader.customColors] as [string, string, string] };
    autoMarineInflight = true;
    try {
      const b = map.getBounds();
      const est = await estimateViewportMarineDepthRange(
        [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
        map.getZoom(),
      );
      if (est && marineShader.autoMode) {
        const dMin = Math.abs(est.minDepthM - marineShader.minDepthM);
        const dMax = Math.abs(est.maxDepthM - marineShader.maxDepthM);
        const relMax = marineShader.maxDepthM > 0 ? dMax / marineShader.maxDepthM : 1;
        if (
          force ||
          dMin >= 3 ||
          dMax >= 4 ||
          relMax >= 0.15 ||
          marineShader.exaggeration !== est.exaggeration ||
          marineShader.sunElevationDeg !== est.sunElevationDeg
        ) {
          marineShader = {
            ...marineShader,
            minDepthM: est.minDepthM,
            maxDepthM: est.maxDepthM,
            exaggeration: est.exaggeration,
            sunElevationDeg: est.sunElevationDeg,
          };
          syncReliefSource(false);
          uiProfileHud?.syncMarineReadout();
        }
      }
    } finally {
      autoMarineInflight = false;
    }
    return { ...marineShader, customColors: [...marineShader.customColors] as [string, string, string] };
  }

  map.on('moveend', () => {
    if (!hasMarineBathy()) return;
    uiProfileHud?.syncMarineReadout();
    if (!marineShader.autoMode || !marineVisible) return;
    if (autoMarineTimer) clearTimeout(autoMarineTimer);
    autoMarineTimer = setTimeout(() => {
      autoMarineTimer = null;
      void applyAutoMarineDepthRange(false);
    }, 450);
  });

  function applyMarineShaderPatch(patch: Partial<MarineShaderConfig>): MarineShaderConfig {
    const prev3d = marineShader.terrain3dExag;
    const next: MarineShaderConfig = {
      ...marineShader,
      ...patch,
      customColors: patch.customColors
        ? [patch.customColors[0], patch.customColors[1], patch.customColors[2]]
        : ([...marineShader.customColors] as [string, string, string]),
    };
    next.minDepthM = Math.max(0, Math.min(340, Math.round(next.minDepthM)));
    next.maxDepthM = Math.max(next.minDepthM + 5, Math.min(350, Math.round(next.maxDepthM)));
    next.exaggeration = Math.max(1, Math.min(16, Number(next.exaggeration)));
    next.terrain3dExag = Math.max(1, Math.min(10, Number(next.terrain3dExag)));
    next.sunAzimuthDeg = ((Math.round(next.sunAzimuthDeg) % 360) + 360) % 360;
    next.sunElevationDeg = Math.max(5, Math.min(75, Math.round(next.sunElevationDeg)));
    next.opacity = Math.max(0.25, Math.min(1.0, Number(next.opacity)));
    next.slopeStrength = Math.max(0.2, Math.min(1.5, Number(next.slopeStrength)));
    marineShader = next;
    const exagChanged = Math.abs(next.terrain3dExag - prev3d) > 0.01;
    syncReliefSource(exagChanged);
    if (exagChanged && terrain3dEnabled && map.getSource('terrazim-dem')) {
      map.setTerrain({ source: 'terrazim-dem', exaggeration: getTerrain3dExaggeration() });
    }
    if (next.autoMode && patch.autoMode) {
      void applyAutoMarineDepthRange(true);
    }
    uiProfileHud?.syncMarineReadout();
    return { ...marineShader, customColors: [...marineShader.customColors] as [string, string, string] };
  }

  function syncReliefSource(updateDem = false): void {
    perfTelemetry.markSliderStart();
    syncMarineShaderIntoReliefState();
    const themeMode = reliefState.themeMode ?? 'day';

    // Drive land & marine relief/palette sliders via MapLibre global-state (zero tile reload!)
    applyReliefGlobalState(map, {
      reliefTheme: themeMode,
      sunAzimuth: reliefState.sunAzimuthDeg,
      sunElevation: reliefState.sunElevationDeg,
      reliefExag: reliefState.exaggeration,
      landMode: reliefState.mode,
      multiDir: reliefState.multiDir,
      castShadows: getCastShadows(),
      marinePalette: marineShader.palette,
      marineMinDepthM: marineShader.minDepthM,
      marineMaxDepthM: marineShader.maxDepthM,
      marineExag: marineShader.exaggeration,
      marineSunAzimuth: marineShader.sunAzimuthDeg,
      marineSunElevation: marineShader.sunElevationDeg,
      marineOpacity: marineShader.opacity,
      dayPansharpen: dayPansharpenEnabled,
      fsr1Active: fsr1OverzoomLayer.getState().active,
    });

    const setIfChanged = (layerId: string, prop: string, val: unknown) => {
      try {
        const cur = map.getPaintProperty(layerId, prop as never);
        if (JSON.stringify(cur) === JSON.stringify(val)) return;
      } catch {
        // proceed to set
      }
      map.setPaintProperty(layerId, prop as never, val as never);
    };

    if (map.getLayer('terrazim-relief-layer')) {
      const hsPaint = buildNativeHillshadePaint({
        method: reliefState.multiDir ? 'multidirectional' : 'igor',
        azimuthDeg: reliefState.sunAzimuthDeg,
        altitudeDeg: reliefState.sunElevationDeg,
        exaggeration: Math.min(1.0, reliefState.exaggeration * 0.25),
        themeMode,
        multiDir: reliefState.multiDir,
      });
      for (const [k, v] of Object.entries(hsPaint)) {
        setIfChanged('terrazim-relief-layer', k, v);
      }
    }
    if (map.getLayer('terrazim-color-relief-layer')) {
      setIfChanged(
        'terrazim-color-relief-layer',
        'color-relief-color',
        buildNativeColorReliefExpression({
          mode: reliefState.mode,
          themeMode,
          minElevM: reliefState.minElevM,
          maxElevM: reliefState.maxElevM,
          waterOnly: false,
        }),
      );
    }
    if (map.getLayer('terrazim-marine-relief-layer')) {
      setIfChanged(
        'terrazim-marine-relief-layer',
        'color-relief-color',
        buildNativeColorReliefExpression({
          mode: 'topo_sun',
          themeMode,
          minElevM: reliefState.minElevM,
          maxElevM: reliefState.maxElevM,
          waterOnly: true,
          marinePalette: marineShader.palette,
          marineMinDepthM: marineShader.minDepthM,
          marineMaxDepthM: marineShader.maxDepthM,
        }),
      );
      setIfChanged(
        'terrazim-marine-relief-layer',
        'color-relief-opacity',
        marineShader.opacity,
      );
    }
    if (map.getLayer('terrazim-marine-hillshade-layer')) {
      const mHsPaint = buildNativeHillshadePaint({
        method: marineShader.multiDir ? 'multidirectional' : 'igor',
        azimuthDeg: marineShader.sunAzimuthDeg,
        altitudeDeg: marineShader.sunElevationDeg,
        exaggeration: Math.min(0.75, marineShader.exaggeration * 0.16),
        themeMode,
        multiDir: marineShader.multiDir,
      });
      for (const [k, v] of Object.entries(mHsPaint)) {
        setIfChanged('terrazim-marine-hillshade-layer', k, v);
      }
    }
    gpuReliefLayer.setUniforms({
      mode: reliefState.mode,
      themeMode,
      sunAzimuthDeg: reliefState.sunAzimuthDeg,
      sunElevationDeg: reliefState.sunElevationDeg,
      exaggeration: reliefState.exaggeration,
      multiDir: reliefState.multiDir,
      castShadows: getCastShadows(),
      minElevM: reliefState.minElevM,
      maxElevM: reliefState.maxElevM,
      marinePalette: marineShader.palette,
      marineMinDepthM: marineShader.minDepthM,
      marineMaxDepthM: marineShader.maxDepthM,
      marineExag: marineShader.exaggeration,
      marineOpacity: marineShader.opacity,
      dayPansharpen: dayPansharpenEnabled,
      fsr1Enabled,
    });

    if (updateDem) {
      reliefState.version += 1;
      const nextUrl = buildTerrainDemUrl(reliefState.compareTier, reliefState.version, getMarineDemBathyScale());
      const caches = (map.style as unknown as { sourceCaches?: Record<string, { clearTiles?: () => void }> })?.sourceCaches;
      for (const sid of ['terrazim-dem', 'terrazim-relief-dem', 'terrazim-marine-dem']) {
        const demSrc = map.getSource(sid) as maplibregl.RasterDEMTileSource | undefined;
        if (demSrc) {
          demSrc.setTiles([nextUrl]);
          caches?.[sid]?.clearTiles?.();
        }
      }
    }
    missionSlicer.syncRenderReadout();
    requestAnimationFrame(() => perfTelemetry.markSliderRendered());
  }

  let layersUiMode: LayersUiMode = readLayersUiMode();

  function get3dMeshModeCopy(): { label: string; title: string } {
    const marineActive = hasMarineBathy() && marineVisible;
    const isMarineProfile = uiProfileHud?.getActiveProfile()?.id === 'helm-marine';
    if (marineActive && hasTerrainArchive && !isMarineProfile) {
      return {
        label: '3D Topo & Bathy',
        title: 'Extrudes 3D terrain & seabed mesh (uses more GPU/battery)',
      };
    }
    if (marineActive || isMarineProfile) {
      return {
        label: '3D Bathy',
        title: 'Extrudes 3D seabed bathymetry mesh (uses more GPU/battery)',
      };
    }
    return {
      label: '3D Topo',
      title: 'Extrudes 3D LiDAR & elevation mesh (uses more GPU/battery)',
    };
  }

  function sync3dToggleLabel(): void {
    const { label, title } = get3dMeshModeCopy();
    btn3dToggle.textContent = `${label}: ${terrain3dEnabled ? 'ON' : 'OFF'}`;
    btn3dToggle.title = title;
  }

  const btnOpenLayerStore = document.getElementById('btn-open-layer-store') as HTMLButtonElement | null;
  const badge3dTerrainStatus = document.getElementById('badge-3d-terrain-status') as HTMLElement | null;
  const modal3dRequiresTerrain = document.getElementById('modal-3d-requires-terrain') as HTMLElement | null;
  const btn3dModalGoStore = document.getElementById('btn-3d-modal-go-store') as HTMLButtonElement | null;
  const btn3dModalDismiss = document.getElementById('btn-3d-modal-dismiss') as HTMLButtonElement | null;
  const btn3dModalClose = document.getElementById('btn-3d-modal-close') as HTMLButtonElement | null;
  const overlaysExtraGroup = document.getElementById('overlays-extra-group') as HTMLElement | null;

  function hasMountedTerrainPack(): boolean {
    if (hasTerrainArchive || hasMarineBathy()) return true;
    if (catalogComposer) {
      return catalogComposer
        .getEntriesByKind('terrazim')
        .some((e) => catalogComposer!.isLayerActive(e.id));
    }
    return false;
  }

  function sync3dTerrainStatusBadge(): void {
    if (!badge3dTerrainStatus) return;
    const ready = hasMountedTerrainPack();
    badge3dTerrainStatus.textContent = ready ? '3D Ready' : 'Needs Terrain / LiDAR Pack';
    badge3dTerrainStatus.classList.toggle('ready', ready);
    badge3dTerrainStatus.classList.toggle('needs-pack', !ready);
  }

  function applyLayersUiMode(mode: LayersUiMode, persist = true): void {
    layersUiMode = mode;
    if (persist) writeLayersUiMode(mode);
    const isAdvanced = mode === 'advanced';
    if (btnUiModeBasic) {
      btnUiModeBasic.classList.toggle('active', !isAdvanced);
      btnUiModeBasic.setAttribute('aria-pressed', String(!isAdvanced));
    }
    if (btnUiModeAdvanced) {
      btnUiModeAdvanced.classList.toggle('active', isAdvanced);
      btnUiModeAdvanced.setAttribute('aria-pressed', String(isAdvanced));
    }
    document.querySelectorAll<HTMLElement>('[data-adv-only]').forEach((el) => {
      el.hidden = !isAdvanced;
    });
    if (overlaysExtraGroup) {
      overlaysExtraGroup.hidden = !isAdvanced;
      overlaysExtraGroup.style.display = isAdvanced ? 'flex' : 'none';
    }
    if (hillshadeGroup) hillshadeGroup.hidden = !isAdvanced;
    elevBandGroup.hidden = !isAdvanced || reliefState.mode !== 'elev_band';
    slopeLegend.hidden = !isAdvanced || reliefState.mode !== 'slope_grade';
    btnProjectionToggle.hidden = !isAdvanced;
    if (airspaceControlsGroup) {
      airspaceControlsGroup.hidden = !isAdvanced;
      airspaceControlsGroup.style.display = isAdvanced ? 'flex' : 'none';
    }
    if (uipJsonIoRow) {
      uipJsonIoRow.hidden = !isAdvanced;
      uipJsonIoRow.style.display = isAdvanced ? '' : 'none';
    }
    sync3dTerrainStatusBadge();
    uiProfileHud?.syncLayersUiMode(mode);
  }

  function applyModeUI(mode: LandMode): void {
    reliefState.mode = mode;
    selectMode.value = mode;
    slopeLegend.hidden = mode !== 'slope_grade';
    elevBandGroup.hidden = layersUiMode !== 'advanced' || mode !== 'elev_band';
    syncReliefSource(false);
  }

  function applyTierUI(tier: CompareTier): void {
    reliefState.compareTier = tier;
    btnTier1m.classList.toggle('active', tier === '1m');
    btnTier30m.classList.toggle('active', tier === '30m');
    tierBadge.textContent = tier === '1m' ? '1m LiDAR' : '30m Baseline';
    tierBadge.classList.toggle('tier-30m', tier === '30m');
    syncReliefSource(true);
  }

  function apply3dUI(on: boolean, autoTilt = false): void {
    terrain3dEnabled = on;
    btn3dToggle.classList.toggle('active', on);
    sync3dToggleLabel();
    if (on) {
      map.setTerrain({ source: 'terrazim-dem', exaggeration: getTerrain3dExaggeration() });
      if (autoTilt && map.getPitch() < 25) {
        map.easeTo({ pitch: 50, duration: 600 });
      }
    } else {
      map.setTerrain(null);
    }
  }

  function applyProjectionUI(next: 'mercator' | 'globe'): void {
    projectionMode = next;
    btnProjectionToggle.classList.toggle('active', next === 'globe');
    btnProjectionToggle.textContent =
      next === 'globe' ? 'Projection: 3D Globe' : 'Projection: Mercator';
    if (next === 'globe') {
      map.setMinZoom(isBasemapActive() ? 0 : 1);
      map.setProjection({ type: 'globe' });
    } else {
      const baseMinZ = isBasemapActive() ? 0 : activeMinZoom;
      map.setProjection({ type: 'mercator' });
      map.setMinZoom(baseMinZ);
      if (map.getZoom() < baseMinZ) {
        map.setZoom(baseMinZ);
      }
    }
  }

  function applyAirspaceUI(on: boolean): void {
    airspaceVisible = on;
    toggleAirspace.checked = on;
    const vis = on ? 'visible' : 'none';
    for (const id of AIRSPACE_LAYER_IDS) {
      if (map.getLayer(id)) {
        map.setLayoutProperty(id, 'visibility', vis);
      }
    }
    const count = defaultAirspaceData.features.length;
    airspaceStatusEl.textContent = on
      ? `${count} volumes · Floor/Ceiling AGL (3D Extruded)`
      : `${count} volumes · Floor/Ceiling AGL (Hidden)`;
  }

  function applyOverlayUI(on: boolean): void {
    overlayVisible = on;
    toggleStreetZim.checked = on;
    const vis = on ? 'visible' : 'none';
    for (const id of [
      'streetzim-roads-layer',
      'streetzim-trails-layer',
      'streetzim-poi-circles',
      ...STREETZIM_MVT_LAYER_IDS,
    ]) {
      if (map.getLayer(id)) {
        map.setLayoutProperty(id, 'visibility', vis);
      }
    }
    for (const [entryId, mount] of streetZimMounts.entries()) {
      const active = on && (!catalogComposer || entryId === '__primary__' || catalogComposer.isLayerActive(entryId));
      const mVis = active ? 'visible' : 'none';
      for (const lid of mount.layerIds) {
        if (map.getLayer(lid)) {
          map.setLayoutProperty(lid, 'visibility', mVis);
        }
      }
    }
    const baseLabel = streetZim.getStatus().label;
    streetZimStatusEl.textContent = on ? baseLabel : `${baseLabel} (Hidden)`;
  }

  function applyHydrographyUI(on: boolean): void {
    hydrographyVisible = on && hydrography.summary.loaded;
    toggleHydrography.checked = hydrographyVisible;
    const vis = hydrographyVisible ? 'visible' : 'none';
    for (const id of HYDROGRAPHY_LAYER_IDS) {
      if (map.getLayer(id)) {
        map.setLayoutProperty(id, 'visibility', vis);
      }
    }
    hydrographyStatusEl.textContent = formatHydrographyLabel(hydrographyVisible);
  }

  function applyTrailsUI(on: boolean): void {
    trailsVisible = on && activeTrailsStatus.loaded;
    toggleTrails.checked = trailsVisible;
    const vis = trailsVisible ? 'visible' : 'none';
    for (const id of TRAILS_LAYER_IDS) {
      if (map.getLayer(id)) {
        map.setLayoutProperty(id, 'visibility', vis);
      }
    }
    for (const mount of trailsMvtMounts.values()) {
      for (const lid of mount.layerIds) {
        if (map.getLayer(lid)) {
          map.setLayoutProperty(lid, 'visibility', vis);
        }
      }
    }
    trailsStatusEl.textContent = formatTrailsLabel(trailsVisible);
  }

  function applyImageryUI(on: boolean, nextOpacity?: number): void {
    imageryVisible = on && activeImageryStatus.loaded;
    toggleImagery.checked = imageryVisible;
    if (nextOpacity !== undefined) {
      imageryOpacity = Math.max(0, Math.min(1, nextOpacity));
      const pct = Math.round(imageryOpacity * 100);
      inputImageryOpacity.value = String(pct);
      valImageryOpacity.textContent = `${pct}%`;
    }
    if (imageryBridgeCache.size > 0 && catalogComposer) {
      for (const [id, item] of imageryBridgeCache.entries()) {
        const isSelected = catalogComposer.isLayerActive(id);
        const vis = imageryVisible && isSelected ? 'visible' : 'none';
        for (const layerId of item.layerIds) {
          if (map.getLayer(layerId)) {
            map.setLayoutProperty(layerId, 'visibility', vis);
            map.setPaintProperty(layerId, 'raster-opacity', imageryOpacity);
          }
        }
      }
    } else {
      for (const layerId of allImageryLayerIds) {
        if (map.getLayer(layerId)) {
          map.setLayoutProperty(layerId, 'visibility', imageryVisible ? 'visible' : 'none');
          map.setPaintProperty(layerId, 'raster-opacity', imageryOpacity);
        }
      }
    }
    imageryStatusEl.textContent = formatImageryLabel(imageryVisible);
    if (activeViewMode === '3d-hybrid' || activeViewMode === 'marine' || dayPansharpenEnabled) {
      setLandReliefVisibility(shouldShowTerrainRelief());
    }
    syncFsr1OverzoomState();
    enforceLayerZOrder();
  }

  function updateTelemetry(lon: number, lat: number, syncOnly = true): void {
    telLatLon.textContent = formatLatLon(lat, lon);
    telMgrs.textContent = toMGRS(lat, lon, 5);
    const decl = computeWmm2025DeclinationDeg(lat, lon);
    telWmm.textContent = formatDeclination(decl);
    telZoom.textContent = `z${map.getZoom().toFixed(1)}`;
    if (telUhdBadge) {
      const uhdSt = getActiveTerrainUhdStatusAt(lon, lat, map.getZoom(), reliefState.compareTier);
      if (uhdSt.active || uhdSt.tier === 'baseline30m') {
        telUhdBadge.textContent = uhdSt.label;
        telUhdBadge.dataset.tier = uhdSt.tier;
        telUhdBadge.hidden = false;
      } else {
        telUhdBadge.hidden = true;
      }
    }

    if (syncOnly) {
      const s = sampleElevationSync(lon, lat, reliefState.compareTier);
      if (s.elevM !== null) {
        const ft = Math.round(s.elevM * 3.28084);
        telElev.textContent = `${Math.round(s.elevM)}m (${ft}ft)`;
      }
      if (s.slopeDeg !== null) {
        telSlope.textContent = `${s.slopeDeg.toFixed(1)}°`;
      }
    }
  }

  async function runLosAnalysis(
    presetId: string,
    start: [number, number],
    end: [number, number],
    startLabel: string,
    endLabel: string,
    freq: LosFrequencyId,
  ) {
    losDrawer.hidden = false;
    btnLosToggle.classList.add('active');

    const res = await computeLosProfile({
      presetId,
      start,
      end,
      startLabel,
      endLabel,
      freq,
      compareTier: reliefState.compareTier,
    });

    losStatusPill.textContent = res.clear ? 'CLEAR LOS' : 'OBSTRUCTED';
    losStatusPill.className = `los-pill ${res.clear ? 'clear' : 'obstructed'}`;
    losDistEl.textContent = `${res.distanceKm.toFixed(2)} km (${res.distanceMi.toFixed(2)} mi)`;
    losClearanceEl.textContent = `${res.clearanceMarginM >= 0 ? '+' : ''}${res.clearanceMarginM.toFixed(1)} m`;
    losReliefEl.textContent = `${Math.round(res.minElevM)}–${Math.round(res.maxElevM)} m`;
    losGainLossEl.textContent = `+${Math.round(res.elevGainM)}m / -${Math.round(res.elevLossM)}m`;
    losMaxSlopeEl.textContent = `${res.maxSlopeDeg.toFixed(1)}°`;
    losChartEl.innerHTML = renderLosSvg(res);

    const lineColor = res.clear ? '#2fd180' : '#ef5350';
    const losSrc = map.getSource('los-overlay') as maplibregl.GeoJSONSource | undefined;
    if (losSrc) {
      losSrc.setData({
        type: 'FeatureCollection',
        features: [
          {
            type: 'Feature',
            properties: { color: lineColor },
            geometry: { type: 'LineString', coordinates: [start, end] },
          },
          {
            type: 'Feature',
            properties: { color: '#f2b234' },
            geometry: { type: 'Point', coordinates: start },
          },
          {
            type: 'Feature',
            properties: { color: '#4db8ff' },
            geometry: { type: 'Point', coordinates: end },
          },
        ],
      });
    }

    return {
      clear: res.clear,
      minElevM: res.minElevM,
      maxElevM: res.maxElevM,
      distanceKm: res.distanceKm,
      obstructedPct: res.obstructedPct,
      clearanceMarginM: res.clearanceMarginM,
      svgPresent: Boolean(losChartEl.querySelector('svg')),
    };
  }

  async function runLosPresetById(id: string, freqOverride?: LosFrequencyId) {
    const preset = activeLosPresets.find((p) => p.id === id) ?? activeLosPresets[0];
    const freq = freqOverride ?? preset.defaultFreq;
    selectLosPreset.value = preset.id;
    selectLosFreq.value = freq;
    return runLosAnalysis(
      preset.id,
      preset.start,
      preset.end,
      preset.startLabel,
      preset.endLabel,
      freq,
    );
  }

  // Wire UI Events
  btnSidebarToggle.addEventListener('click', () => {
    setSidebarCollapsed(!sidebarEl.classList.contains('collapsed'), true);
  });

  btnTier1m.addEventListener('click', () => applyTierUI('1m'));
  btnTier30m.addEventListener('click', () => applyTierUI('30m'));

  selectMode.addEventListener('change', () => {
    applyModeUI(selectMode.value as LandMode);
  });

  inputSunAz.addEventListener('input', () => {
    reliefState.sunAzimuthDeg = Number(inputSunAz.value);
    valSunAz.textContent = `${reliefState.sunAzimuthDeg}°`;
    if (!batterySaverEnabled) syncReliefSource(false);
  });
  inputSunAz.addEventListener('change', () => {
    if (batterySaverEnabled) syncReliefSource(false);
  });

  inputSunEl.addEventListener('input', () => {
    reliefState.sunElevationDeg = Number(inputSunEl.value);
    valSunEl.textContent = `${reliefState.sunElevationDeg}°`;
    if (!batterySaverEnabled) syncReliefSource(false);
  });
  inputSunEl.addEventListener('change', () => {
    if (batterySaverEnabled) syncReliefSource(false);
  });

  inputExag.addEventListener('input', () => {
    reliefState.exaggeration = Number(inputExag.value);
    valExag.textContent = `${reliefState.exaggeration.toFixed(1)}×`;
    if (!batterySaverEnabled) syncReliefSource(false);
  });
  inputExag.addEventListener('change', () => {
    if (batterySaverEnabled) syncReliefSource(false);
  });

  toggleMultidir.addEventListener('change', () => {
    reliefState.multiDir = toggleMultidir.checked;
    syncReliefSource(false);
  });

  toggleCastShadows.addEventListener('change', () => {
    const on = toggleCastShadows.checked;
    reliefState.castShadows = on;
    setCastShadows(on);
    syncReliefSource(false);
  });

  inputSolarTime.addEventListener('input', () => {
    applySolarComputation(true);
  });
  inputSolarTime.addEventListener('change', () => {
    if (batterySaverEnabled) syncReliefSource(false);
  });
  inputSolarDate.addEventListener('change', () => {
    applySolarComputation(true);
  });
  btnSolarNow.addEventListener('click', () => {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, '0');
    const day = String(now.getDate()).padStart(2, '0');
    inputSolarDate.value = `${y}-${m}-${day}`;
    inputSolarTime.value = String(now.getHours() * 60 + now.getMinutes());
    applySolarComputation(true, true);
  });

  btnThemeDay.addEventListener('click', () => {
    applyThemeMode('day');
    uiProfileHud?.syncExternalThemeChange();
  });
  btnThemeDim.addEventListener('click', () => {
    applyThemeMode('dim-night');
    uiProfileHud?.syncExternalThemeChange();
  });
  btnThemeRed.addEventListener('click', () => {
    applyThemeMode('red-light');
    uiProfileHud?.syncExternalThemeChange();
  });
  toggleNightMode?.addEventListener('change', () => {
    applyThemeMode(toggleNightMode.checked ? 'red-light' : 'day');
    uiProfileHud?.syncExternalThemeChange();
  });
  toggleBatterySaver.addEventListener('change', () => {
    applyBatterySaver(toggleBatterySaver.checked);
    uiProfileHud?.syncExternalThemeChange();
  });

  inputMinElev.addEventListener('input', () => {
    reliefState.minElevM = Number(inputMinElev.value);
    valMinElev.textContent = `${reliefState.minElevM}m`;
    if (!batterySaverEnabled) syncReliefSource(false);
  });
  inputMinElev.addEventListener('change', () => {
    if (batterySaverEnabled) syncReliefSource(false);
  });

  inputMaxElev.addEventListener('input', () => {
    reliefState.maxElevM = Number(inputMaxElev.value);
    valMaxElev.textContent = `${reliefState.maxElevM}m`;
    if (!batterySaverEnabled) syncReliefSource(false);
  });
  inputMaxElev.addEventListener('change', () => {
    if (batterySaverEnabled) syncReliefSource(false);
  });

  const hasMountedLidarPack = (): boolean => {
    const entries = catalogComposer ? catalogComposer.getEntries() : catalogEntries;
    if (entries.some((e) => isUhdEntry(e) && (!catalogComposer || catalogComposer.isLayerActive(e.id)))) {
      return true;
    }
    return Boolean(hasTerrainArchive && activeTerrainEntry && (activeTerrainEntry.lidarMaxZoom ?? 0) >= 15);
  };
  const hasMountedStreetsPack = (): boolean =>
    streetZimMounts.size > 0 ||
    (catalogComposer?.getEntriesByKind('streetzim').some((e) => catalogComposer!.isLayerActive(e.id)) ?? false);

  const shouldShowTerrainRelief = (): boolean => {
    if (!hasTerrainArchive) return false;
    if (activeViewMode === 'streets') {
      return false;
    }
    if ((activeViewMode === '3d-hybrid' || activeViewMode === 'marine') && activeImageryStatus.loaded && imageryVisible) {
      return false;
    }
    return true;
  };

  /**
   * Canonical bottom -> top MapLibre layer z-order so async ZIM mounts and
   * view-mode transitions NEVER wash out streets, trails, bathymetry, imagery, or labels.
   */
  const enforceLayerZOrder = (): void => {
    const layers = map.getStyle()?.layers;
    if (!layers || layers.length === 0) return;
    const rankOf = (id: string): number => {
      if (id === 'bg-dark') return 0;
      if (id === BASEMAP_RASTER_LAYER_ID || id.startsWith('terrazim-basemap-') || id.startsWith('openmapzim-basemap-')) return 10;
      if (id === OSM_STARTER_LAYER_ID) return 15;
      if (id === 'terrazim-color-relief-layer') return 19;
      if (id === 'terrazim-relief-layer') return 20;
      if (id === 'terrazim-gpu-relief-layer') return 21;
      if (id.startsWith('terrazim-marine-') && id.endsWith('-raster')) return 22;
      if (id === 'terrazim-marine-uhd-outline') return 25;
      if (id === IMAGERY_LAYER_ID || id.startsWith(`${IMAGERY_LAYER_ID}-`) || id.startsWith('terrazim-imagery')) {
        if (id === 'terrazim-imagery-fsr1-layer') return 32;
        const explicitRank = imageryLayerRanks.get(id);
        if (explicitRank !== undefined) return explicitRank;
        return resolveImageryLayerRank({ layerId: id });
      }
      if (id === 'terrazim-topo-contours-minor') return 35;
      if (id === 'terrazim-topo-contours-index') return 36;
      if (id === 'terrazim-topo-contours-labels') return 37;
      if (id.startsWith('boundaries-') || id.startsWith('terrazim-boundaries-')) return 40;
      if (id.startsWith('terrazim-hydro-')) return 42;
      if (id.startsWith('terrazim-marine-') && id.endsWith('-fill')) return 46;
      if (id.endsWith('-water') && id.startsWith('streetzim')) return 48;
      // HERO S-102 shaded bathymetry (`waterOnly: true`): 100% transparent over land,
      // strictly ABOVE all flat water fills & imagery so vivid seafloor spectrum pops,
      // and strictly BELOW roads, bridges, buildings, marine chart vectors, trails & labels!
      if (id === 'terrazim-marine-relief-layer') return 50;
      if (id === 'terrazim-marine-hillshade-layer') return 51;
      if (id.endsWith('-waterway') && id.startsWith('streetzim')) return 52;
      if (id.endsWith('-roads-casing') && id.startsWith('streetzim')) return 53;
      if (id.endsWith('-roads') && id.startsWith('streetzim')) return 54;
      if (id.endsWith('-buildings') && id.startsWith('streetzim')) return 55;
      if (
        id.startsWith('terrazim-marine-') &&
        (id.endsWith('-depth-contour-labels') || id.endsWith('-soundings') || id.endsWith('-places'))
      ) {
        return 59;
      }
      if (id.startsWith('terrazim-marine-')) return 58;
      if (id.startsWith('terrazim-trails-') || id === 'streetzim-roads-layer' || id === 'streetzim-trails-layer') return 60;
      if (id.endsWith('-road-labels') && id.startsWith('streetzim')) return 70;
      if (id === 'streetzim-poi-circles' || id === 'streetzim-poi-labels' || id.startsWith('terrazim-pois-') || id.startsWith('nosignal-pois-')) return 72;
      if (id.startsWith('terrazim-kml-') || id.startsWith('terrazim-personal-tracks-') || id.startsWith('terrazim-planned-route-') || id.startsWith('los-') || id.startsWith('terrazim-viewshed-') || id.startsWith('terrazim-airspace-') || id.startsWith('terrazim-tak-cot-') || id === CONVOY_LAYER_ID) return 80;
      if (id === 'nosignal-coord-grid-line') return 84;
      if (id === 'nosignal-coord-grid-label') return 85;
      if (id === 'nosignal-coverage-outlines-line' || id === 'terrazim-footprints-outline') return 90;
      if (id.startsWith('nosignal-area-picker-')) return 95;
      return 65;
    };
    const ordered = layers
      .map((l: maplibregl.LayerSpecification, idx: number) => ({ id: l.id, rank: rankOf(l.id), idx }))
      .sort((a: { rank: number; idx: number }, b: { rank: number; idx: number }) => a.rank - b.rank || a.idx - b.idx);
    for (const item of ordered) {
      if (map.getLayer(item.id)) {
        try {
          map.moveLayer(item.id);
        } catch {
          // ignore if style is mid-transition
        }
      }
    }
  };

  // Client-side vector Topo Contours (maplibre-contour over active TerraZIM DEM)
  let topoContoursVisible = false;
  let topoContourVersion = 1;
  const ensureTopoContourLayers = (): void => {
    if (!hasMountedTerrainPack()) return;
    if (!map.getSource('terrazim-topo-contours')) {
      const tileUrl = buildContourTileUrl(
        { units: 'ft', density: 'standard', smoothLidar: true, maxDemZoom: Math.max(12, effectiveTerrainMaxZ) },
        topoContourVersion,
      );
      map.addSource('terrazim-topo-contours', {
        type: 'vector',
        tiles: [tileUrl],
        minzoom: 9,
        maxzoom: Math.max(15, effectiveTerrainMaxZ),
      });
    }
    const pal = getContourPalette(getReliefThemeMode());
    const vis = topoContoursVisible ? 'visible' : 'none';
    if (!map.getLayer('terrazim-topo-contours-minor')) {
      map.addLayer({
        id: 'terrazim-topo-contours-minor',
        type: 'line',
        source: 'terrazim-topo-contours',
        'source-layer': 'contours',
        filter: ['==', ['get', 'level'], 0],
        layout: { visibility: vis, 'line-join': 'round' },
        paint: { 'line-color': pal.minor, 'line-width': ['interpolate', ['linear'], ['zoom'], 9, 0.5, 14, 0.9, 17, 1.2] },
      });
    }
    if (!map.getLayer('terrazim-topo-contours-index')) {
      map.addLayer({
        id: 'terrazim-topo-contours-index',
        type: 'line',
        source: 'terrazim-topo-contours',
        'source-layer': 'contours',
        filter: ['>', ['get', 'level'], 0],
        layout: { visibility: vis, 'line-join': 'round' },
        paint: { 'line-color': pal.index, 'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.0, 14, 1.6, 17, 2.0] },
      });
    }
    if (!map.getLayer('terrazim-topo-contours-labels')) {
      map.addLayer({
        id: 'terrazim-topo-contours-labels',
        type: 'symbol',
        source: 'terrazim-topo-contours',
        'source-layer': 'contours',
        filter: ['>', ['get', 'level'], 0],
        minzoom: 11,
        layout: {
          visibility: vis,
          'symbol-placement': 'line',
          'text-field': ['concat', ['number-format', ['get', 'ele'], {}], ' ft'],
          'text-size': 10.5,
          'text-padding': 12,
        },
        paint: { 'text-color': pal.text, 'text-halo-color': pal.halo, 'text-halo-width': 1.4 },
      });
    }
  };
  const applyTopoContoursVisible = (on: boolean): void => {
    topoContoursVisible = Boolean(on) && hasMountedTerrainPack();
    if (toggleTopoContours) toggleTopoContours.checked = topoContoursVisible;
    if (topoContoursVisible) ensureTopoContourLayers();
    const vis = topoContoursVisible ? 'visible' : 'none';
    for (const lid of ['terrazim-topo-contours-minor', 'terrazim-topo-contours-index', 'terrazim-topo-contours-labels']) {
      if (map.getLayer(lid)) map.setLayoutProperty(lid, 'visibility', vis);
    }
    enforceLayerZOrder();
  };
  toggleTopoContours?.addEventListener('change', () => applyTopoContoursVisible(toggleTopoContours.checked));

  // Lightweight dynamic viewport-clipped MGRS / Coord Grid
  let coordGridVisible = false;
  const ensureCoordGridLayers = (): void => {
    if (!map.getSource('nosignal-coord-grid-lines')) {
      map.addSource('nosignal-coord-grid-lines', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    }
    if (!map.getSource('nosignal-coord-grid-labels')) {
      map.addSource('nosignal-coord-grid-labels', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
    }
    const vis = coordGridVisible ? 'visible' : 'none';
    if (!map.getLayer('nosignal-coord-grid-line')) {
      map.addLayer({
        id: 'nosignal-coord-grid-line',
        type: 'line',
        source: 'nosignal-coord-grid-lines',
        layout: { visibility: vis },
        paint: { 'line-color': '#38bdf8', 'line-width': 1.0, 'line-opacity': 0.55, 'line-dasharray': [3, 3] },
      });
    }
    if (!map.getLayer('nosignal-coord-grid-label')) {
      map.addLayer({
        id: 'nosignal-coord-grid-label',
        type: 'symbol',
        source: 'nosignal-coord-grid-labels',
        layout: {
          visibility: vis,
          'text-field': ['coalesce', ['get', 'label'], ''],
          'text-size': 10.5,
          'text-allow-overlap': false,
        },
        paint: { 'text-color': '#e0f2fe', 'text-halo-color': '#0b1015', 'text-halo-width': 1.4 },
      });
    }
  };
  const refreshCoordGrid = (): void => {
    if (!coordGridVisible) return;
    ensureCoordGridLayers();
    const b = map.getBounds();
    const z = map.getZoom();
    const res = buildMgrsGridGeoJson([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()], z);
    (map.getSource('nosignal-coord-grid-lines') as maplibregl.GeoJSONSource | undefined)?.setData(res.lines);
    (map.getSource('nosignal-coord-grid-labels') as maplibregl.GeoJSONSource | undefined)?.setData(res.labels);
  };
  const applyCoordGridVisible = (on: boolean): void => {
    coordGridVisible = Boolean(on);
    if (toggleCoordGrid) toggleCoordGrid.checked = coordGridVisible;
    if (coordGridVisible) ensureCoordGridLayers();
    const vis = coordGridVisible ? 'visible' : 'none';
    for (const lid of ['nosignal-coord-grid-line', 'nosignal-coord-grid-label']) {
      if (map.getLayer(lid)) map.setLayoutProperty(lid, 'visibility', vis);
    }
    if (coordGridVisible) refreshCoordGrid();
    enforceLayerZOrder();
  };
  toggleCoordGrid?.addEventListener('change', () => applyCoordGridVisible(toggleCoordGrid.checked));
  map.on('moveend', refreshCoordGrid);

  // Basic Marine Shaded Relief toggle & 1-click Day-mode Helm Marine Controls button
  toggleMarineRelief?.addEventListener('change', () => {
    applyMarineVisibility(toggleMarineRelief.checked);
    if (toggleMarineRelief.checked && hasMarineBathy()) {
      void applyAutoMarineDepthRange(true);
    }
  });
  btnOpenMarineControls?.addEventListener('click', () => {
    if (!uiProfileHud) return;
    if (uiProfileHud.getActiveProfile()?.id === 'helm-marine') {
      uiProfileHud.clearProfile();
    } else {
      uiProfileHud.setProfileById('helm-marine');
      if (hasMarineBathy()) {
        applyMarineVisibility(true);
        void applyAutoMarineDepthRange(true);
      }
    }
  });

  const syncCoverageOutlines = (): void => {
    const fc = buildCoverageOutlinesGeoJson();
    const src = map.getSource('nosignal-coverage-outlines') as maplibregl.GeoJSONSource | undefined;
    src?.setData(fc);
    const show = Boolean(toggleCoverageOutlines?.checked);
    const covVis = show && fc.features.length > 0 ? 'visible' : 'none';
    if (map.getLayer('nosignal-coverage-outlines-line')) {
      map.setLayoutProperty('nosignal-coverage-outlines-line', 'visibility', covVis);
    }
    if (map.getLayer('terrazim-footprints-outline')) {
      map.setLayoutProperty('terrazim-footprints-outline', 'visibility', show ? 'visible' : 'none');
    }
    enforceLayerZOrder();
  };
  toggleCoverageOutlines?.addEventListener('change', syncCoverageOutlines);

  const setAirgapMode = (enabled: boolean): void => {
    osmStarter.setEnabled(!enabled);
    if (toggleAirgapMode) toggleAirgapMode.checked = enabled;
    emitMapState();
  };
  if (toggleAirgapMode) {
    toggleAirgapMode.checked = osmStarter.isUserAirGap() || isAirGapUrl;
    toggleAirgapMode.addEventListener('change', () => setAirgapMode(toggleAirgapMode.checked));
  }

  const getMapStateSnapshot = () => {
    const c = map.getCenter();
    const reg = getRegionalEntries();
    return {
      viewMode: activeViewMode,
      hasTerrain: hasMountedTerrainPack(),
      hasLidar: hasMountedLidarPack(),
      hasImagery: activeImageryStatus.loaded,
      hasStreets: hasMountedStreetsPack(),
      hasMarine: hasAnyMarineVector() || hasMarineBathy(),
      hasRegionalPacks: reg.length > 0 || hasTerrainArchive,
      topoContoursVisible,
      coordGridVisible,
      airgapOnly: !osmStarter.isActive() && (osmStarter.isUserAirGap() || isAirGapUrl),
      center: [Number(c.lng.toFixed(5)), Number(c.lat.toFixed(5))] as [number, number],
      zoom: Number(map.getZoom().toFixed(2)),
      pitch: Math.round(map.getPitch()),
      bearing: Math.round(map.getBearing()),
      regionCount: reg.length,
      layersPanelOpen: !sidebarEl.classList.contains('collapsed'),
    };
  };

  const emitMapState = (): void => {
    postParent({ type: 'nosignal:map-state', ...getMapStateSnapshot() });
  };

  let saveCamTimer: number | null = null;
  let userMovedMap = false;
  const persistLastCamera = (): void => {
    try {
      const c = map.getCenter();
      const payload: SavedCameraState = {
        lng: Number(c.lng.toFixed(5)),
        lat: Number(c.lat.toFixed(5)),
        zoom: Number(map.getZoom().toFixed(2)),
        pitch: Math.round(map.getPitch()),
        bearing: Math.round(map.getBearing()),
        viewMode: activeViewMode,
      };
      window.localStorage.setItem(LAST_CAMERA_STORAGE_KEY, JSON.stringify(payload));
    } catch {
      // ignore storage quota/privacy failures
    }
  };
  map.on('dragstart', () => { userMovedMap = true; });
  map.on('zoomstart', () => { userMovedMap = true; });
  map.on('zoom', () => {
    syncFsr1OverzoomState();
  });
  map.on('moveend', () => {
    emitMapState();
    if (saveCamTimer !== null) window.clearTimeout(saveCamTimer);
    saveCamTimer = window.setTimeout(() => {
      saveCamTimer = null;
      persistLastCamera();
    }, 350);
  });

  const applyViewPreset = (mode: DesktopViewMode): boolean => {
    const c = map.getCenter();
    const center: [number, number] = [Number(c.lng.toFixed(5)), Number(c.lat.toFixed(5))];
    const zoom = Number(map.getZoom().toFixed(2));
    if (mode === 'streets') {
      activeViewMode = 'streets';
      if (terrain3dEnabled) apply3dUI(false, false);
      map.easeTo({ pitch: 0, duration: 450 });
      applyOverlayUI(true);
      applyTopoContoursVisible(false);
      if (activeTrailsStatus.loaded) applyTrailsUI(true);
      if (activeImageryStatus.loaded) applyImageryUI(false);
      setLandReliefVisibility(false);
      setMarineReliefLayersVisible(false);
      enforceLayerZOrder();
      persistLastCamera();
      emitMapState();
      return true;
    }
    if (mode === 'topo') {
      activeViewMode = 'topo';
      if (terrain3dEnabled) apply3dUI(false, false);
      map.easeTo({ pitch: 0, duration: 450 });
      applyOverlayUI(true);
      if (activeImageryStatus.loaded) applyImageryUI(false);
      setLandReliefVisibility(hasTerrainArchive);
      setMarineReliefLayersVisible(false);
      applyModeUI('topo_sun');
      applyTopoContoursVisible(true);
      if (activeTrailsStatus.loaded) applyTrailsUI(true);
      enforceLayerZOrder();
      persistLastCamera();
      emitMapState();
      return true;
    }
    if (mode === 'marine') {
      const hasAnyMarine = hasAnyMarineVector() || hasMarineBathy();
      if (!hasAnyMarine) {
        postParent({
          type: 'nosignal:missing-pack',
          need: 'marine',
          requestedMode: 'marine',
          center,
          zoom,
        });
        emitMapState();
        return false;
      }
      activeViewMode = 'marine';
      ensureMarineLayerAttached();
      applyOverlayUI(true);
      if (activeTrailsStatus.loaded) applyTrailsUI(true);
      if (marineShader.palette !== 'spectrum' || marineShader.exaggeration < 2.5) {
        marineShader = {
          ...marineShader,
          preset: 'auto',
          autoMode: true,
          palette: 'spectrum',
          exaggeration: Math.max(2.5, marineShader.exaggeration),
        };
      }
      applyMarineVisibility(true);
      setMarineReliefLayersVisible(true);
      if (activeImageryStatus.loaded) {
        applyImageryUI(true, 1.0);
        setLandReliefVisibility(false);
      } else {
        setLandReliefVisibility(hasTerrainArchive);
      }
      applyModeUI('topo_sun');
      if (!batterySaverEnabled && hasMountedTerrainPack()) {
        apply3dUI(true, false);
        map.easeTo({
          pitch: 52,
          bearing: Math.abs(map.getBearing()) < 1 ? 25 : map.getBearing(),
          duration: 600,
        });
      }
      // Open Day-mode Helm Marine bathymetry shader bar (never forcing Night/Red-Light!)
      if (uiProfileHud && uiProfileHud.getActiveProfile()?.id !== 'helm-marine') {
        uiProfileHud.setProfileById('helm-marine');
      }
      syncReliefSource(false);
      void applyAutoMarineDepthRange(true);
      enforceLayerZOrder();
      persistLastCamera();
      emitMapState();
      return true;
    }
    if (mode === '3d-hybrid' || mode === '3d-lidar') {
      if (!hasMountedTerrainPack()) {
        postParent({
          type: 'nosignal:missing-pack',
          need: '3d-terrain',
          requestedMode: mode,
          center,
          zoom,
        });
        if (!isEmbedDesktop && modal3dRequiresTerrain) {
          modal3dRequiresTerrain.hidden = false;
        }
        emitMapState();
        return false;
      }
      activeViewMode = mode;
      applyOverlayUI(true);
      if (!batterySaverEnabled) {
        apply3dUI(true, false);
      }
      if (mode === '3d-hybrid') {
        map.easeTo({
          pitch: 58,
          bearing: Math.abs(map.getBearing()) < 1 ? 35 : map.getBearing(),
          duration: 600,
        });
        if (activeImageryStatus.loaded) {
          applyImageryUI(true, 1.0);
          setLandReliefVisibility(false);
        } else {
          setLandReliefVisibility(true);
          postParent({
            type: 'nosignal:missing-pack',
            need: 'imagery',
            requestedMode: '3d-hybrid',
            center,
            zoom,
          });
        }
        // Keep vivid S-102 bathymetry over water when Marine packs are checked ON
        setMarineReliefLayersVisible(hasMarineBathy() && marineVisible);
        if (activeTrailsStatus.loaded) applyTrailsUI(true);
      } else {
        setLandReliefVisibility(true);
        setMarineReliefLayersVisible(false);
        applyTierUI('1m');
        applyModeUI('topo_sun');
        if (activeImageryStatus.loaded) applyImageryUI(false);
        if (activeTrailsStatus.loaded) applyTrailsUI(true);
        map.easeTo({
          pitch: 58,
          bearing: Math.abs(map.getBearing()) < 1 ? 45 : map.getBearing(),
          duration: 600,
        });
      }
      enforceLayerZOrder();
      persistLastCamera();
      emitMapState();
      return true;
    }
    return false;
  };

  let gazetteerHandle: DesktopGazetteerHandle = { search: async () => [], flyTo: () => {} };

  const reloadCatalog = async (opts?: {
    flyToLatest?: boolean;
    switchTo3d?: boolean;
    bbox?: [number, number, number, number];
  }): Promise<void> => {
    if (!catalogComposer) {
      emitMapState();
      return;
    }
    const prevIds = new Set(catalogComposer.getEntries().map((e) => e.id));
    catalogReloadEpoch += 1;
    const endpoints =
      Array.isArray(rawCfg.catalogEndpoints) && rawCfg.catalogEndpoints.length > 0
        ? rawCfg.catalogEndpoints
        : ['/api/catalog.json', '/catalog/v2/entries'];
    await catalogComposer.discover(endpoints);
    const allNow = catalogComposer.getEntries();
    const newlyAdded = allNow.filter((e) => !prevIds.has(e.id) && (isRegionalEntry(e) || isMarineEntry(e)));
    for (const e of newlyAdded) {
      catalogComposer.setLayerActive(e.id, true);
    }
    const newlyAddedMarine = newlyAdded.some(isMarineEntry);
    if (newlyAddedMarine) {
      marineVisible = true;
    }
    await syncComposedBasemap();
    await syncComposedTerrain(true);
    await syncComposedTrails();
    await syncComposedImagery();
    // Tear down & re-mount StreetZIM MVT sources so delta-merged / newly downloaded slices load fresh tiles
    for (const mount of streetZimMounts.values()) {
      for (const lid of mount.layerIds) {
        if (map.getLayer(lid)) map.removeLayer(lid);
      }
      if (map.getSource(mount.sourceId)) map.removeSource(mount.sourceId);
    }
    streetZimMounts.clear();
    streetZimMvtLoaded = false;
    ensureMvtAttached();
    ensureMarineLayerAttached(true);
    if (newlyAddedMarine) {
      applyMarineVisibility(true);
      if (hasMarineBathy() && marineShader.autoMode) {
        void applyAutoMarineDepthRange(true);
      }
    }
    renderLayerComposer();
    syncCoverageOutlines();
    syncMarineBasicControls();
    sync3dTerrainStatusBadge();
    enforceLayerZOrder();
    if (getRegionalEntries().length > 0) {
      osmStarter.setEnabled(false);
    }
    if (opts?.bbox && opts.bbox.length === 4 && opts.bbox.every(Number.isFinite)) {
      map.fitBounds([[opts.bbox[0], opts.bbox[1]], [opts.bbox[2], opts.bbox[3]]], {
        padding: 48,
        maxZoom: 12,
        duration: 650,
      });
    } else if (opts?.flyToLatest) {
      const targetList = newlyAdded.length > 0 ? newlyAdded : getRegionalEntries();
      const ub = computeUnionBounds(targetList);
      if (ub) {
        map.fitBounds([[ub[0], ub[1]], [ub[2], ub[3]]], { padding: 48, maxZoom: 12, duration: 650 });
      }
    }
    if (opts?.switchTo3d && hasMountedTerrainPack()) {
      applyViewPreset(activeImageryStatus.loaded ? '3d-hybrid' : '3d-lidar');
    } else {
      emitMapState();
    }
  };

  window.addEventListener('message', (ev) => {
    if (ev.source !== window.parent && ev.origin !== window.location.origin) return;
    const d = ev.data as Record<string, unknown> | null;
    if (!d || typeof d.type !== 'string') return;
    switch (d.type) {
      case 'nosignal:set-view-mode': {
        const m = d.mode;
        if (m === 'streets' || m === 'topo' || m === '3d-hybrid' || m === '3d-lidar' || m === 'marine') {
          applyViewPreset(m);
        }
        break;
      }
      case 'nosignal:toggle-layers-panel': {
        const wantOpen =
          typeof d.open === 'boolean' ? d.open : sidebarEl.classList.contains('collapsed');
        setSidebarCollapsed(!wantOpen, false);
        emitMapState();
        break;
      }
      case 'nosignal:set-airgap': {
        setAirgapMode(Boolean(d.enabled));
        break;
      }
      case 'nosignal:search-query': {
        const q = typeof d.query === 'string' ? d.query : '';
        const fly = Boolean(d.fly);
        void gazetteerHandle.search(q).then((results) => {
          postParent({ type: 'nosignal:search-results', query: q, results });
          if (fly && results.length > 0) {
            gazetteerHandle.flyTo(results[0]);
          }
        });
        break;
      }
      case 'nosignal:locate-gps': {
        if (!navigator.geolocation) {
          postParent({ type: 'nosignal:locate-result', ok: false, error: 'Geolocation unavailable' });
          break;
        }
        navigator.geolocation.getCurrentPosition(
          (pos) => {
            const c: [number, number] = [Number(pos.coords.longitude.toFixed(5)), Number(pos.coords.latitude.toFixed(5))];
            map.flyTo({ center: c, zoom: Math.max(map.getZoom(), 11), duration: 700 });
            areaPicker.setCenter(c);
            postParent({ type: 'nosignal:locate-result', ok: true, center: c });
          },
          (err) => {
            postParent({ type: 'nosignal:locate-result', ok: false, error: err.message });
          },
          { timeout: 6000, maximumAge: 60_000, enableHighAccuracy: false },
        );
        break;
      }
      case 'nosignal:reset-north': {
        map.easeTo({ bearing: 0, pitch: 0, duration: 450 });
        if (terrain3dEnabled && (activeViewMode === '3d-hybrid' || activeViewMode === '3d-lidar')) {
          apply3dUI(false, false);
          activeViewMode = hasMountedTerrainPack() ? 'topo' : 'streets';
          emitMapState();
        }
        break;
      }
      case 'nosignal:zoom': {
        if (typeof d.delta === 'number' && d.delta !== 0) {
          if (d.delta > 0) map.zoomIn({ duration: 250 });
          else map.zoomOut({ duration: 250 });
        } else if (typeof d.zoom === 'number' && Number.isFinite(d.zoom)) {
          map.easeTo({ zoom: d.zoom, duration: 300 });
        }
        break;
      }
      case 'nosignal:fly-to': {
        if (Array.isArray(d.bbox) && d.bbox.length === 4 && d.bbox.every((v) => typeof v === 'number' && Number.isFinite(v))) {
          const [w, s, e, n] = d.bbox as [number, number, number, number];
          map.fitBounds([[w, s], [e, n]], { padding: 48, maxZoom: typeof d.zoom === 'number' ? d.zoom : 12, duration: 600 });
          areaPicker.setCenter([(w + e) * 0.5, (s + n) * 0.5]);
        } else if (Array.isArray(d.center) && d.center.length === 2 && d.center.every((v) => typeof v === 'number' && Number.isFinite(v))) {
          const c = d.center as [number, number];
          map.flyTo({
            center: c,
            ...(typeof d.zoom === 'number' && Number.isFinite(d.zoom) ? { zoom: d.zoom } : {}),
            ...(typeof d.pitch === 'number' && Number.isFinite(d.pitch) ? { pitch: d.pitch } : {}),
            duration: 600,
          });
          areaPicker.setCenter(c);
        }
        break;
      }
      case 'nosignal:download-complete':
      case 'nosignal:reload-catalog': {
        void reloadCatalog({
          flyToLatest: Boolean(d.flyToLatest),
          switchTo3d: Boolean(d.switchTo3d),
          bbox: Array.isArray(d.bbox) && d.bbox.length === 4 ? (d.bbox as [number, number, number, number]) : undefined,
        });
        break;
      }
      case 'nosignal:pick-area': {
        areaPicker.open({
          intent: d.intent === '3d' ? '3d' : 'default',
          mode: d.mode === 'polygon' ? 'polygon' : 'pace',
          center: Array.isArray(d.center) && d.center.length === 2 ? (d.center as [number, number]) : undefined,
          radiusMiles: typeof d.radiusMiles === 'number' ? d.radiusMiles : undefined,
          innerRadiusMiles: typeof d.innerRadiusMiles === 'number' ? d.innerRadiusMiles : undefined,
          outerRadiusMiles: typeof d.outerRadiusMiles === 'number' ? d.outerRadiusMiles : undefined,
          outerEnabled: typeof d.outerEnabled === 'boolean' ? d.outerEnabled : undefined,
          bbox: Array.isArray(d.bbox) && d.bbox.length === 4 ? (d.bbox as [number, number, number, number]) : undefined,
          hideBar: typeof d.hideBar === 'boolean' ? d.hideBar : undefined,
        });
        break;
      }
      case 'nosignal:cancel-pick-area': {
        areaPicker.close();
        break;
      }
      case 'nosignal:pace-rings-change': {
        areaPicker.setRings({
          innerRadiusMiles: typeof d.innerRadiusMiles === 'number' ? d.innerRadiusMiles : undefined,
          outerRadiusMiles: typeof d.outerRadiusMiles === 'number' ? d.outerRadiusMiles : undefined,
          outerEnabled: typeof d.outerEnabled === 'boolean' ? d.outerEnabled : undefined,
          mode: d.mode === 'pace' || d.mode === 'polygon' ? d.mode : undefined,
        });
        break;
      }
    }
  });

  btnOpenLayerStore?.addEventListener('click', () => areaPicker.open({ intent: 'default', mode: 'pace' }));

  const hide3dGuardModal = () => {
    if (modal3dRequiresTerrain) modal3dRequiresTerrain.hidden = true;
  };
  btn3dModalGoStore?.addEventListener('click', () => {
    hide3dGuardModal();
    areaPicker.open({ intent: '3d', mode: 'pace' });
  });
  btn3dModalDismiss?.addEventListener('click', hide3dGuardModal);
  btn3dModalClose?.addEventListener('click', hide3dGuardModal);
  modal3dRequiresTerrain?.addEventListener('click', (ev) => {
    if (ev.target === modal3dRequiresTerrain) hide3dGuardModal();
  });

  btn3dToggle.addEventListener('click', () => {
    if (batterySaverEnabled) return;
    if (!terrain3dEnabled && !hasMountedTerrainPack()) {
      if (modal3dRequiresTerrain) modal3dRequiresTerrain.hidden = false;
      return;
    }
    apply3dUI(!terrain3dEnabled, true);
  });

  btnUiModeBasic?.addEventListener('click', () => applyLayersUiMode('basic'));
  btnUiModeAdvanced?.addEventListener('click', () => applyLayersUiMode('advanced'));
  window.addEventListener('storage', (ev) => {
    if (ev.key === LAYERS_UI_MODE_STORAGE_KEY) {
      applyLayersUiMode(readLayersUiMode(), false);
    }
  });

  btnProjectionToggle.addEventListener('click', () => {
    applyProjectionUI(projectionMode === 'globe' ? 'mercator' : 'globe');
  });

  toggleAirspace.addEventListener('change', () => {
    applyAirspaceUI(toggleAirspace.checked);
  });

  btnFlyover.addEventListener('click', () => {
    const tilted = map.getPitch() >= 25;
    if (tilted) {
      map.easeTo({ pitch: 0, duration: 700 });
      btnFlyover.classList.remove('active');
    } else {
      if (!hasMountedTerrainPack()) {
        if (modal3dRequiresTerrain) modal3dRequiresTerrain.hidden = false;
        return;
      }
      map.easeTo({
        pitch: 58,
        bearing: Math.abs(map.getBearing()) < 1 ? 68 : map.getBearing(),
        duration: 900,
      });
      btnFlyover.classList.add('active');
    }
  });
  map.on('pitchend', () => {
    btnFlyover.classList.toggle('active', map.getPitch() >= 15);
  });

  toggleStreetZim.addEventListener('change', () => {
    applyOverlayUI(toggleStreetZim.checked);
  });

  toggleHydrography.addEventListener('change', () => {
    applyHydrographyUI(toggleHydrography.checked);
  });

  toggleTrails.addEventListener('change', () => {
    applyTrailsUI(toggleTrails.checked);
  });

  toggleImagery.addEventListener('change', () => {
    applyImageryUI(toggleImagery.checked);
  });

  inputImageryOpacity.addEventListener('input', () => {
    const pct = Number(inputImageryOpacity.value);
    const on = pct > 0 ? true : toggleImagery.checked;
    applyImageryUI(on, pct / 100);
  });

  btnLosToggle.addEventListener('click', () => {
    if (losDrawer.hidden) {
      const id =
        selectLosPreset.value && selectLosPreset.value !== 'custom'
          ? selectLosPreset.value
          : activeLosPresets[0].id;
      void runLosPresetById(id, selectLosFreq.value as LosFrequencyId);
    } else {
      losDrawer.hidden = true;
      btnLosToggle.classList.remove('active');
      if (pickModeActive) clearAllPickModes();
    }
  });

  btnLosClose.addEventListener('click', () => {
    losDrawer.hidden = true;
    btnLosToggle.classList.remove('active');
    if (pickModeActive) clearAllPickModes();
  });

  selectLosPreset.addEventListener('change', () => {
    if (selectLosPreset.value === 'custom') {
      missionSlicer.cancelDrawing();
      clearAllPickModes();
      pickModeActive = true;
      btnLosPick.classList.add('active');
      map.getCanvas().style.cursor = 'crosshair';
      return;
    }
    const id = selectLosPreset.value || activeLosPresets[0].id;
    void runLosPresetById(id);
  });

  selectLosFreq.addEventListener('change', () => {
    if (pickedPoints.length === 2 && selectLosPreset.value === 'custom') {
      void runLosAnalysis(
        'custom',
        pickedPoints[0],
        pickedPoints[1],
        'Point A',
        'Point B',
        selectLosFreq.value as LosFrequencyId,
      );
    } else {
      const id =
        selectLosPreset.value && selectLosPreset.value !== 'custom'
          ? selectLosPreset.value
          : activeLosPresets[0].id;
      void runLosPresetById(id, selectLosFreq.value as LosFrequencyId);
    }
  });

  btnLosPick.addEventListener('click', () => {
    missionSlicer.cancelDrawing();
    const next = !pickModeActive;
    clearAllPickModes();
    pickModeActive = next;
    btnLosPick.classList.toggle('active', pickModeActive);
    map.getCanvas().style.cursor = pickModeActive ? 'crosshair' : '';
    if (pickModeActive) {
      selectLosPreset.value = 'custom';
      losStatusPill.textContent = 'CLICK 2 MAP POINTS';
      losStatusPill.className = 'los-pill';
    }
  });

  btnExportAtak.addEventListener('click', () => {
    atakModal.hidden = false;
    const b = map.getBounds();
    atakMetaEl.textContent = `Mode: ${reliefState.mode} · Tier: ${reliefState.compareTier} · Viewport: [${b.getWest().toFixed(3)}, ${b.getSouth().toFixed(3)}, ${b.getEast().toFixed(3)}, ${b.getNorth().toFixed(3)}]`;
  });

  const VIEWSHED_IMAGE_SOURCE_ID = 'terrazim-viewshed-image';
  const VIEWSHED_IMAGE_LAYER_ID = 'terrazim-viewshed-layer';
  const VIEWSHED_OBS_SOURCE_ID = 'terrazim-viewshed-observer';
  const VIEWSHED_OBS_LAYER_ID = 'terrazim-viewshed-observer-layer';

  function clearViewshedLayers(): void {
    if (map.getLayer(VIEWSHED_OBS_LAYER_ID)) map.removeLayer(VIEWSHED_OBS_LAYER_ID);
    if (map.getSource(VIEWSHED_OBS_SOURCE_ID)) map.removeSource(VIEWSHED_OBS_SOURCE_ID);
    if (map.getLayer(VIEWSHED_IMAGE_LAYER_ID)) map.removeLayer(VIEWSHED_IMAGE_LAYER_ID);
    if (map.getSource(VIEWSHED_IMAGE_SOURCE_ID)) map.removeSource(VIEWSHED_IMAGE_SOURCE_ID);
    unregisterMemoryImage('viewshed');
    lastViewshedResult = null;
    vsVisiblePctEl.textContent = '--';
    btnVsExportKmz.disabled = true;
    btnVsExportGeoJson.disabled = true;
    vsStatusEl.textContent = 'Viewshed cleared.';
  }

  function renderViewshedOnMap(res: ViewshedResult): void {
    const [west, south, east, north] = res.bounds;
    const coords: [[number, number], [number, number], [number, number], [number, number]] = [
      [west, north],
      [east, north],
      [east, south],
      [west, south],
    ];
    if (map.getLayer(VIEWSHED_IMAGE_LAYER_ID)) map.removeLayer(VIEWSHED_IMAGE_LAYER_ID);
    if (map.getSource(VIEWSHED_IMAGE_SOURCE_ID)) map.removeSource(VIEWSHED_IMAGE_SOURCE_ID);

    map.addSource(VIEWSHED_IMAGE_SOURCE_ID, {
      type: 'image',
      url: registerMemoryImage('viewshed', res.pngBytes),
      coordinates: coords,
    });
    const beforeId = map.getLayer('terrazim-hydro-waterbody-fill')
      ? 'terrazim-hydro-waterbody-fill'
      : 'los-sightline-layer';
    map.addLayer(
      {
        id: VIEWSHED_IMAGE_LAYER_ID,
        type: 'raster',
        source: VIEWSHED_IMAGE_SOURCE_ID,
        paint: {
          'raster-opacity': viewshedOpacity,
          'raster-fade-duration': 0,
        },
      },
      beforeId,
    );

    const obsGeo: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          properties: { name: 'Viewshed Observer' },
          geometry: {
            type: 'Point',
            coordinates: [res.params.obsLon, res.params.obsLat],
          },
        },
      ],
    };
    const obsSrc = map.getSource(VIEWSHED_OBS_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (obsSrc) {
      obsSrc.setData(obsGeo);
    } else {
      map.addSource(VIEWSHED_OBS_SOURCE_ID, { type: 'geojson', data: obsGeo });
      map.addLayer({
        id: VIEWSHED_OBS_LAYER_ID,
        type: 'circle',
        source: VIEWSHED_OBS_SOURCE_ID,
        paint: {
          'circle-radius': 7,
          'circle-color': '#f2b234',
          'circle-stroke-color': '#0b1015',
          'circle-stroke-width': 2.2,
        },
      });
    }
  }

  async function executeViewshedAt(opts: {
    obsLon: number;
    obsLat: number;
    obsHeightM?: number;
    targetHeightM?: number;
    maxRadiusM?: number;
    mode?: ViewshedMode;
    showObstructedRed?: boolean;
  }): Promise<ViewshedResult> {
    const obsH = opts.obsHeightM ?? (Number(inputVsObsH.value) || 2);
    const tgtH = opts.targetHeightM ?? (Number(inputVsTgtH.value) || 2);
    const radiusM = opts.maxRadiusM ?? (Number(inputVsRadius.value) || 3000);
    const mode = opts.mode ?? (selectVsMode.value as ViewshedMode);
    const showRed = opts.showObstructedRed ?? toggleVsObstructedRed.checked;

    selectVsMode.value = mode;
    inputVsObsH.value = String(obsH);
    inputVsTgtH.value = String(tgtH);
    inputVsRadius.value = String(radiusM);
    valVsRadius.textContent = `${(radiusM / 1000).toFixed(1)} km`;
    toggleVsObstructedRed.checked = showRed;

    vsStatusEl.textContent = `Computing 720-ray ${mode === 'optical' ? 'optical LOS' : `${mode} MHz 60% Fresnel`} viewshed...`;
    const res = await computeViewshed({
      obsLon: opts.obsLon,
      obsLat: opts.obsLat,
      obsHeightM: obsH,
      targetHeightM: tgtH,
      maxRadiusM: radiusM,
      mode,
      showObstructedRed: showRed,
      compareTier: reliefState.compareTier,
      preferredZoom: Math.max(13, Math.min(15, Math.round(map.getZoom()))),
    });
    lastViewshedResult = res;
    renderViewshedOnMap(res);

    vsVisiblePctEl.textContent = `${res.visiblePct.toFixed(1)}% VIS`;
    vsStatusEl.textContent =
      `Obs ${Math.round(res.observerElevM)}m + ${res.params.obsHeightM}m AGL · ` +
      `${res.visiblePct.toFixed(1)}% visible within ${(res.params.maxRadiusM / 1000).toFixed(1)}km ` +
      `(${res.elapsedMs.toFixed(0)}ms)`;
    btnVsExportKmz.disabled = false;
    btnVsExportGeoJson.disabled = false;
    return res;
  }

  function renderKmlSummaryUI(summary: KmlImportSummary): void {
    const total = summary.placemarkCount + summary.overlayCount;
    kmlCountPill.textContent = `${total} item${total === 1 ? '' : 's'}`;
    btnKmlClear.disabled = total === 0 && summary.folders.length === 0;
    const warnText =
      summary.warnings.length > 0 ? ` Warnings: ${summary.warnings.join(' | ')}` : '';
    kmlStatusEl.textContent = `Loaded ${summary.filename}: ${summary.placemarkCount} placemarks, ${summary.overlayCount} overlays.${warnText}`;

    kmlFolderListEl.innerHTML = '';
    for (const folder of summary.folders) {
      const row = document.createElement('label');
      row.className = 'kml-folder-item';
      row.dataset.folderId = folder.id;

      const left = document.createElement('span');
      left.style.display = 'inline-flex';
      left.style.alignItems = 'center';
      left.style.gap = '6px';

      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = folder.visible;
      cb.setAttribute('data-testid', `kml-folder-${folder.id}`);
      cb.addEventListener('change', () => {
        kmlManager.setFolderVisible(folder.id, cb.checked);
      });

      const title = document.createElement('span');
      title.textContent = folder.name;
      left.append(cb, title);

      const meta = document.createElement('span');
      meta.className = 'kml-folder-meta';
      meta.textContent = `${folder.placemarkCount}p/${folder.overlayCount}ov`;

      row.append(left, meta);
      kmlFolderListEl.appendChild(row);
    }
  }

  async function handleKmlFile(file: File): Promise<void> {
    kmlStatusEl.textContent = `Parsing ${file.name} offline...`;
    try {
      const buf = new Uint8Array(await file.arrayBuffer());
      const summary = await kmlManager.importFileBytes(buf, file.name);
      renderKmlSummaryUI(summary);
    } catch (err) {
      kmlStatusEl.textContent = `Import error: ${(err as Error).message}`;
    }
  }

  const closeAllTacticalDrawers = (except?: HTMLElement) => {
    clearAllPickModes();
    for (const [dr, btn] of [
      [viewshedDrawer, btnViewshedToggle],
      [kmlDrawer, btnKmlToggle],
      [routeDrawer, btnRouteToggle],
      [tracksDrawer, btnTracksToggle],
    ] as const) {
      if (dr !== except) {
        dr.hidden = true;
        btn.classList.remove('active');
      }
    }
  };

  btnViewshedToggle.addEventListener('click', () => {
    const willOpen = viewshedDrawer.hidden;
    if (willOpen) closeAllTacticalDrawers(viewshedDrawer);
    else if (viewshedPickActive) clearAllPickModes();
    viewshedDrawer.hidden = !willOpen;
    btnViewshedToggle.classList.toggle('active', willOpen);
  });

  btnRouteToggle.addEventListener('click', () => {
    const willOpen = routeDrawer.hidden;
    if (willOpen) closeAllTacticalDrawers(routeDrawer);
    else if (routePickActive) clearAllPickModes();
    routeDrawer.hidden = !willOpen;
    btnRouteToggle.classList.toggle('active', willOpen);
  });

  btnRouteClose.addEventListener('click', () => {
    routeDrawer.hidden = true;
    btnRouteToggle.classList.remove('active');
    if (routePickActive) clearAllPickModes();
  });

  btnRoutePick.addEventListener('click', () => {
    missionSlicer.cancelDrawing();
    const next = !routePickActive;
    clearAllPickModes();
    routePickActive = next;
    btnRoutePick.classList.toggle('active', routePickActive);
    map.getCanvas().style.cursor = routePickActive ? 'crosshair' : '';
    if (routePickActive) {
      routeStatusEl.textContent = 'Click on the map to add route waypoints...';
    }
  });

  btnRouteUndo.addEventListener('click', () => {
    if (routeWaypoints.length > 0) {
      routeWaypoints.pop();
      void recomputePlannedRoute();
    }
  });

  btnRouteClear.addEventListener('click', () => {
    routeWaypoints = [];
    lastRouteResult = null;
    void recomputePlannedRoute();
  });

  for (const el of [selectRouteMode, chkRouteTrails, chkRouteFireRoads, chkRouteHighways, chkRouteAvoidCliff]) {
    el.addEventListener('change', () => {
      if (routeWaypoints.length >= 2) void recomputePlannedRoute();
    });
  }

  btnRouteExportGpx.addEventListener('click', () => {
    if (!lastRouteResult) return;
    const gpx = exportGpx({
      name: 'NoSignalMaps Planned Route',
      description: `${lastRouteResult.distanceKm.toFixed(2)} km`,
      points: lastRouteResult.samples.map((s) => ({ lon: s.lon, lat: s.lat, elevM: s.terrainElevM })),
      waypoints: routeWaypoints.map((w, i) => ({ lon: w.lon, lat: w.lat, name: w.label ?? `WP ${i + 1}` })),
    });
    triggerBlobDownload(gpx, 'nosignalmaps_route.gpx', 'application/gpx+xml');
  });

  btnRouteExportKml.addEventListener('click', () => {
    if (!lastRouteResult) return;
    const kml = exportKml({
      name: 'NoSignalMaps Planned Route',
      description: `${lastRouteResult.distanceKm.toFixed(2)} km`,
      points: lastRouteResult.samples.map((s) => ({ lon: s.lon, lat: s.lat, elevM: s.terrainElevM })),
      waypoints: routeWaypoints.map((w, i) => ({ lon: w.lon, lat: w.lat, name: w.label ?? `WP ${i + 1}` })),
    });
    triggerBlobDownload(kml, 'nosignalmaps_route.kml', 'application/vnd.google-earth.kml+xml');
  });

  btnTracksToggle.addEventListener('click', () => {
    const willOpen = tracksDrawer.hidden;
    if (willOpen) closeAllTacticalDrawers(tracksDrawer);
    else if (trackPickMode) clearAllPickModes();
    tracksDrawer.hidden = !willOpen;
    btnTracksToggle.classList.toggle('active', willOpen);
    if (willOpen) void refreshTracksUI();
  });

  btnTracksClose.addEventListener('click', () => {
    tracksDrawer.hidden = true;
    btnTracksToggle.classList.remove('active');
    if (trackPickMode) clearAllPickModes();
  });

  selectActiveTrack.addEventListener('change', () => {
    activeTrackId = selectActiveTrack.value || null;
    void refreshTracksUI();
  });

  btnTrackNew.addEventListener('click', async () => {
    const created = await trackStore.createTrack(inputTrackName.value || 'Field Track', inputTrackNote.value || '');
    inputTrackName.value = '';
    activeTrackId = created.id;
    await refreshTracksUI();
  });

  const ensureActiveTrack = async (): Promise<string> => {
    if (activeTrackId) return activeTrackId;
    const created = await trackStore.createTrack(inputTrackName.value || 'Field Track', inputTrackNote.value || '');
    activeTrackId = created.id;
    return created.id;
  };

  btnTrackAddPt.addEventListener('click', () => {
    missionSlicer.cancelDrawing();
    const next = trackPickMode === 'point' ? null : 'point';
    clearAllPickModes();
    trackPickMode = next;
    btnTrackAddPt.classList.toggle('active', trackPickMode === 'point');
    map.getCanvas().style.cursor = trackPickMode ? 'crosshair' : '';
  });

  btnTrackAddCenter.addEventListener('click', async () => {
    const tid = await ensureActiveTrack();
    const c = map.getCenter();
    await trackStore.addTrackPoint(tid, c.lng, c.lat, { compareTier: reliefState.compareTier });
    await refreshTracksUI();
  });

  btnTrackAddWpt.addEventListener('click', async () => {
    const tid = await ensureActiveTrack();
    const c = map.getCenter();
    const label = inputTrackNote.value.trim() || 'Field Waypoint';
    await trackStore.addWaypoint(tid, c.lng, c.lat, label, inputTrackNote.value.trim() || undefined, reliefState.compareTier);
    await refreshTracksUI();
  });

  toggleTracksOverlay.addEventListener('change', () => {
    void syncTracksOverlay();
  });

  inputTrackImport.addEventListener('change', async () => {
    const file = inputTrackImport.files?.[0];
    if (!file) return;
    try {
      const txt = await file.text();
      const imported = await trackStore.importTrack(txt, file.name, reliefState.compareTier);
      activeTrackId = imported.id;
      await refreshTracksUI();
    } finally {
      inputTrackImport.value = '';
    }
  });

  for (const [btn, fmt, mime] of [
    [btnTrackExportGpx, 'gpx', 'application/gpx+xml'],
    [btnTrackExportKml, 'kml', 'application/vnd.google-earth.kml+xml'],
    [btnTrackExportGeoJson, 'geojson', 'application/geo+json'],
  ] as const) {
    btn.addEventListener('click', async () => {
      if (!activeTrackId) return;
      const out = await trackStore.exportTrack(activeTrackId, fmt);
      triggerBlobDownload(out, `terrazim_track.${fmt}`, mime);
    });
  }

  btnTrackDelete.addEventListener('click', async () => {
    if (!activeTrackId) return;
    await trackStore.deleteTrack(activeTrackId);
    activeTrackId = null;
    await refreshTracksUI();
  });

  btnVsClose.addEventListener('click', () => {
    viewshedDrawer.hidden = true;
    btnViewshedToggle.classList.remove('active');
    if (viewshedPickActive) clearAllPickModes();
  });

  inputVsRadius.addEventListener('input', () => {
    valVsRadius.textContent = `${(Number(inputVsRadius.value) / 1000).toFixed(1)} km`;
  });

  inputVsOpacity.addEventListener('input', () => {
    const pct = Number(inputVsOpacity.value);
    viewshedOpacity = Math.max(0.1, Math.min(1, pct / 100));
    valVsOpacity.textContent = `${pct}%`;
    if (map.getLayer(VIEWSHED_IMAGE_LAYER_ID)) {
      map.setPaintProperty(VIEWSHED_IMAGE_LAYER_ID, 'raster-opacity', viewshedOpacity);
    }
  });

  btnVsPick.addEventListener('click', () => {
    missionSlicer.cancelDrawing();
    const next = !viewshedPickActive;
    clearAllPickModes();
    viewshedPickActive = next;
    btnVsPick.classList.toggle('active', viewshedPickActive);
    map.getCanvas().style.cursor = viewshedPickActive ? 'crosshair' : '';
    if (viewshedPickActive) {
      vsStatusEl.textContent = 'Click any point on the 3D terrain to place observer...';
    }
  });

  btnVsRunCenter.addEventListener('click', () => {
    const c = map.getCenter();
    void executeViewshedAt({ obsLon: c.lng, obsLat: c.lat });
  });

  btnVsClear.addEventListener('click', () => {
    clearViewshedLayers();
  });

  btnVsExportKmz.addEventListener('click', () => {
    if (!lastViewshedResult) return;
    const kmz = buildViewshedKmz(lastViewshedResult);
    triggerBlobDownload(kmz, 'terrazim_viewshed.kmz', 'application/vnd.google-earth.kmz');
  });

  btnVsExportGeoJson.addEventListener('click', () => {
    if (!lastViewshedResult) return;
    const fc = buildViewshedGeoJson(lastViewshedResult);
    triggerBlobDownload(JSON.stringify(fc, null, 2), 'terrazim_viewshed.geojson', 'application/geo+json');
  });

  btnKmlToggle.addEventListener('click', () => {
    const willOpen = kmlDrawer.hidden;
    if (willOpen) closeAllTacticalDrawers(kmlDrawer);
    kmlDrawer.hidden = !willOpen;
    btnKmlToggle.classList.toggle('active', willOpen);
  });

  btnKmlClose.addEventListener('click', () => {
    kmlDrawer.hidden = true;
    btnKmlToggle.classList.remove('active');
  });

  inputKmlFile.addEventListener('change', () => {
    const file = inputKmlFile.files?.[0];
    if (file) {
      void handleKmlFile(file);
      inputKmlFile.value = '';
    }
  });

  kmlDropzone.addEventListener('dragover', (e) => {
    e.preventDefault();
    kmlDropzone.classList.add('dragover');
  });
  kmlDropzone.addEventListener('dragleave', () => {
    kmlDropzone.classList.remove('dragover');
  });
  kmlDropzone.addEventListener('drop', (e) => {
    e.preventDefault();
    kmlDropzone.classList.remove('dragover');
    const file = e.dataTransfer?.files?.[0];
    if (file) void handleKmlFile(file);
  });

  btnKmlClear.addEventListener('click', () => {
    kmlManager.clear();
    kmlFolderListEl.innerHTML = '';
    kmlCountPill.textContent = '0 items';
    btnKmlClear.disabled = true;
    kmlStatusEl.textContent = 'KML/KMZ overlays cleared.';
  });

  btnAtakClose.addEventListener('click', () => {
    atakModal.hidden = true;
  });

  btnAtakStart.addEventListener('click', async () => {
    btnAtakStart.setAttribute('disabled', 'true');
    atakStatusText.textContent = 'Rendering styled tiles & packing SQLite3 .mbtiles...';
    try {
      const b = map.getBounds();
      const c = map.getCenter();
      const res = await exportViewportToMbtiles({
        viewportBounds: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
        datasetBounds,
        center: [c.lng, c.lat],
        currentZoom: map.getZoom(),
        reliefParams: { ...reliefState },
        datasetName: cfg.title || cfg.region,
        maxZoom: cfg.uhdLidarMaxZoom ?? cfg.lidarMaxZoom ?? cfg.maxZoom,
        onProgress: (done, total) => {
          atakStatusText.textContent = `Packing tiles ${done}/${total}...`;
        },
      });
      triggerMbtilesDownload(res.bytes, res.filename);
      atakStatusText.textContent = `Exported ${res.filename} (${res.tileCount} tiles, z${res.minZoom}–z${res.maxZoom}, ${(res.bytes.byteLength / 1024).toFixed(1)} KB)`;
    } finally {
      btnAtakStart.removeAttribute('disabled');
    }
  });

  // Map Interactions
  map.on('mousemove', (e) => {
    updateTelemetry(e.lngLat.lng, e.lngLat.lat, true);
  });

  map.on('moveend', async () => {
    const c = map.getCenter();
    const s = await sampleElevationAndSlope(c.lng, c.lat, reliefState.compareTier, map.getZoom());
    updateTelemetry(c.lng, c.lat, false);
    if (s.elevM !== null) {
      const ft = Math.round(s.elevM * 3.28084);
      telElev.textContent = `${Math.round(s.elevM)}m (${ft}ft)`;
    }
    if (s.slopeDeg !== null) {
      telSlope.textContent = `${s.slopeDeg.toFixed(1)}°`;
    }
  });

  map.on('click', 'streetzim-poi-circles', (e) => {
    if (isInteractivePickBusy()) return;
    const feat = e.features?.[0];
    if (!feat || feat.geometry.type !== 'Point') return;
    const coords = feat.geometry.coordinates as [number, number];
    const props = feat.properties ?? {};
    const elevStr = props.elev_m ? ` · ${props.elev_m}m` : '';
    new maplibregl.Popup({ closeButton: true, maxWidth: '240px' })
      .setLngLat(coords)
      .setHTML(
        `<strong>${String(props.name ?? 'Feature')}</strong><br><span style="color:#93a7ba">${String(props.kind ?? '')}${elevStr}</span><br><span>${String(props.note ?? '')}</span>`,
      )
      .addTo(map);
  });

  map.on('mouseenter', 'streetzim-poi-circles', () => {
    map.getCanvas().style.cursor =
      pickModeActive || missionSlicer.isDrawing() ? 'crosshair' : 'pointer';
  });
  map.on('mouseleave', 'streetzim-poi-circles', () => {
    map.getCanvas().style.cursor =
      pickModeActive || missionSlicer.isDrawing() ? 'crosshair' : '';
  });

  const HYDRO_INTERACTIVE_LAYERS = [
    'terrazim-hydro-river',
    'terrazim-hydro-stream',
    'terrazim-hydro-intermittent',
    'terrazim-hydro-waterbody-fill',
  ] as const;

  const HYDRO_KIND_LABELS: Record<string, string> = {
    river: 'Perennial River (USGS NHD)',
    stream: 'Perennial Creek / Stream (USGS NHD)',
    intermittent: 'Intermittent Creek (USGS NHD)',
    waterbody: 'Lake / Pond / Reservoir (USGS NHD)',
  };

  for (const hydroLayerId of HYDRO_INTERACTIVE_LAYERS) {
    map.on('click', hydroLayerId, (e) => {
      if (isInteractivePickBusy()) return;
      const feat = e.features?.[0];
      if (!feat) return;
      const props = feat.properties ?? {};
      const name = String(props.name ?? '').trim() || 'Unnamed Waterway';
      const kindLabel = HYDRO_KIND_LABELS[String(props.kind ?? '')] ?? 'Hydrography Feature (USGS NHD)';
      new maplibregl.Popup({ closeButton: true, maxWidth: '240px' })
        .setLngLat(e.lngLat)
        .setHTML(
          `<strong>${name}</strong><br><span style="color:#4dd2ff">${kindLabel}</span>`,
        )
        .addTo(map);
    });
    map.on('mouseenter', hydroLayerId, () => {
      map.getCanvas().style.cursor =
        pickModeActive || missionSlicer.isDrawing() ? 'crosshair' : 'pointer';
    });
    map.on('mouseleave', hydroLayerId, () => {
      map.getCanvas().style.cursor =
        pickModeActive || missionSlicer.isDrawing() ? 'crosshair' : '';
    });
  }

  const TRAILS_INTERACTIVE_LAYERS = [
    'terrazim-trails-path',
    'terrazim-trails-fireroad',
    'terrazim-trails-highway',
  ] as const;

  const TRAILS_KIND_LABELS: Record<string, string> = {
    trail: 'Hiking Trail',
    fire_road: 'Fire / Forest Service / 4WD Road',
    highway: 'Highway / Connecting Road',
  };

  for (const trailLayerId of TRAILS_INTERACTIVE_LAYERS) {
    map.on('click', trailLayerId, (e) => {
      if (isInteractivePickBusy()) return;
      const feat = e.features?.[0];
      if (!feat) return;
      const props = feat.properties ?? {};
      const name = String(props.name ?? '').trim() || 'Backcountry Route';
      const ref = String(props.ref ?? '').trim();
      const kindLabel = TRAILS_KIND_LABELS[String(props.kind ?? '')] ?? 'Backcountry Route';
      const srcLabel = String(props.source ?? '').trim();
      const surface = String(props.surface ?? '').trim();
      const maint = String(props.maint_level ?? '').trim();
      const openSeason = String(props.open_season ?? '').trim();
      const vehicleClass = String(props.vehicle_class ?? props.open_for_use_to ?? '').trim();
      const level1Closed = props.level1_closed === true || props.level1_closed === 'true';
      const outOfSeason = props.out_of_season === true || props.out_of_season === 'true';

      const statusBadge = level1Closed
        ? '<br><span style="color:#ef4444;font-weight:700">CLOSED (USFS Level 1)</span>'
        : outOfSeason
          ? '<br><span style="color:#f59e0b;font-weight:700">OUT OF SEASON (MVUM)</span>'
          : openSeason || vehicleClass
            ? '<br><span style="color:#2fd180">OPEN</span>'
            : '';
      const mvumLines = [
        openSeason ? `Open Season: ${escapeHtml(openSeason)}` : '',
        vehicleClass ? `Vehicle Class: ${escapeHtml(vehicleClass)}` : '',
      ]
        .filter(Boolean)
        .join('<br>');

      const titleLine = ref && !name.includes(ref) ? `${name} (${ref})` : name;
      const detailParts = [surface, maint, srcLabel].filter(Boolean).join(' · ');
      new maplibregl.Popup({ closeButton: true, maxWidth: '260px' })
        .setLngLat(e.lngLat)
        .setHTML(
          `<strong>${escapeHtml(titleLine)}</strong><br><span style="color:#ff8a4c">${kindLabel}</span>${statusBadge}${detailParts ? `<br><span>${escapeHtml(detailParts)}</span>` : ''}${mvumLines ? `<br><span style="font-size:11px;color:#93a7ba">${mvumLines}</span>` : ''}`,
        )
        .addTo(map);
    });
    map.on('mouseenter', trailLayerId, () => {
      map.getCanvas().style.cursor = isInteractivePickBusy() ? 'crosshair' : 'pointer';
    });
    map.on('mouseleave', trailLayerId, () => {
      map.getCanvas().style.cursor = isInteractivePickBusy() ? 'crosshair' : '';
    });
  }

  map.on('click', (e) => {
    if (areaPicker.handleMapClick(e.lngLat.lng, e.lngLat.lat)) {
      markPickClickHandled();
      return;
    }
    if (missionSlicer.isDrawing()) return;
    if (trackPickMode) {
      markPickClickHandled();
      const mode = trackPickMode;
      void (async () => {
        const tid = await ensureActiveTrack();
        if (mode === 'point') {
          await trackStore.addTrackPoint(tid, e.lngLat.lng, e.lngLat.lat, { compareTier: reliefState.compareTier });
        } else {
          await trackStore.addWaypoint(
            tid,
            e.lngLat.lng,
            e.lngLat.lat,
            inputTrackNote.value.trim() || 'Field Waypoint',
            inputTrackNote.value.trim() || undefined,
            reliefState.compareTier,
          );
          trackPickMode = null;
          map.getCanvas().style.cursor = '';
        }
        await refreshTracksUI();
      })();
      return;
    }
    if (routePickActive) {
      markPickClickHandled();
      routeWaypoints.push({ lon: e.lngLat.lng, lat: e.lngLat.lat, label: `WP ${routeWaypoints.length + 1}` });
      void recomputePlannedRoute();
      return;
    }
    if (viewshedPickActive) {
      markPickClickHandled();
      viewshedPickActive = false;
      btnVsPick.classList.remove('active');
      map.getCanvas().style.cursor = '';
      void executeViewshedAt({ obsLon: e.lngLat.lng, obsLat: e.lngLat.lat });
      return;
    }
    if (!pickModeActive) return;
    markPickClickHandled();
    pickedPoints.push([e.lngLat.lng, e.lngLat.lat]);
    if (pickedPoints.length === 1) {
      losStatusPill.textContent = 'SELECT POINT B';
    } else if (pickedPoints.length >= 2) {
      const a = pickedPoints[0];
      const b = pickedPoints[1];
      pickModeActive = false;
      btnLosPick.classList.remove('active');
      map.getCanvas().style.cursor = '';
      void runLosAnalysis(
        'custom',
        a,
        b,
        'Point A',
        'Point B',
        selectLosFreq.value as LosFrequencyId,
      );
    }
  });

  map.on('click', AIRSPACE_EXTRUSION_LAYER_ID, (e) => {
    if (isInteractivePickBusy()) return;
    const feat = e.features?.[0];
    if (!feat) return;
    const p = feat.properties ?? {};
    const floorM = Number(p.floor_m ?? 0);
    const ceilM = Number(p.ceiling_m ?? 0);
    new maplibregl.Popup({ closeButton: true, maxWidth: '250px' })
      .setLngLat(e.lngLat)
      .setHTML(
        `<strong>${escapeHtml(String(p.name ?? 'Airspace'))}</strong><br><span style="color:#f59e0b">${escapeHtml(String(p.airspace_class ?? 'ROZ'))} · ${floorM}–${ceilM}m AGL</span>${p.note ? `<br><span>${escapeHtml(String(p.note))}</span>` : ''}`,
      )
      .addTo(map);
  });

  for (const kmlLid of ['terrazim-kml-points', 'terrazim-kml-lines', 'terrazim-kml-polygons', 'terrazim-kml-extrusion']) {
    map.on('click', kmlLid, (e) => {
      if (isInteractivePickBusy()) return;
      const feat = e.features?.[0];
      if (!feat) return;
      const p = feat.properties ?? {};
      const altInfo =
        p.mslM != null
          ? `MSL ${p.mslM}m (${p.aglM ?? 0}m AGL)`
          : escapeHtml(String(p.altitudeMode ?? 'clampToGround'));
      new maplibregl.Popup({ closeButton: true, maxWidth: '250px' })
        .setLngLat(e.lngLat)
        .setHTML(
          `<strong>${escapeHtml(String(p.name ?? 'KML Feature'))}</strong><br><span style="color:#4db8ff">${escapeHtml(String(p.folderName ?? 'KML'))} · ${altInfo}</span>${p.description ? `<br><span>${escapeHtml(String(p.description))}</span>` : ''}`,
        )
        .addTo(map);
    });
  }

  map.on('click', TAK_COT_POINT_LAYER_ID, (e) => {
    if (isInteractivePickBusy()) return;
    const feat = e.features?.[0];
    if (!feat || feat.geometry.type !== 'Point') return;
    const coords = feat.geometry.coordinates as [number, number];
    const p = feat.properties ?? {};
    const callsign = String(p.callsign ?? p.uid ?? 'CoT Track');
    const cotType = String(p.cotType ?? '');
    const rawHae = p.haeM != null ? Number(p.haeM) : NaN;
    const haeStr =
      Number.isFinite(rawHae) && Math.abs(rawHae) < 1_000_000
        ? ` · HAE ${Math.round(rawHae)}m`
        : '';
    const bridge = getHostTakBridge();
    if (bridge?.panAtakTo) {
      bridge.panAtakTo(coords[1], coords[0]);
    } else if (bridge?.panHostTo) {
      bridge.panHostTo(coords[1], coords[0]);
    }
    new maplibregl.Popup({ closeButton: true, maxWidth: '240px' })
      .setLngLat(coords)
      .setHTML(
        `<strong>${escapeHtml(callsign)}</strong><br><span style="color:#38bdf8">${escapeHtml(cotType)}${haeStr}</span>`,
      )
      .addTo(map);
  });

  if (typeof window !== 'undefined') {
    const onTakSync = (ev: Event) => {
      const ce = ev as CustomEvent<unknown>;
      applyTakSyncPayload(ce.detail);
    };
    window.addEventListener('terrazim:atak-sync', onTakSync);
    window.addEventListener('terrazim:tak-sync', onTakSync);
  }

  map.once('style.load', () => {
    for (const sid of ['terrazim-dem', 'terrazim-relief-dem', 'terrazim-marine-dem']) {
      const s = map.getSource(sid) as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
      s?.setPremultiplyAlpha?.(false);
    }
    if (!map.getLayer(gpuReliefLayer.id)) {
      map.addLayer(gpuReliefLayer);
    }
    if (!map.getLayer(fsr1OverzoomLayer.id)) {
      map.addLayer(fsr1OverzoomLayer);
    }
    setLandReliefVisibility(shouldShowTerrainRelief());
    applyReliefGlobalState(map, {
      reliefTheme: reliefState.themeMode ?? 'day',
      sunAzimuth: reliefState.sunAzimuthDeg,
      sunElevation: reliefState.sunElevationDeg,
      reliefExag: reliefState.exaggeration,
      landMode: reliefState.mode,
      multiDir: reliefState.multiDir,
      castShadows: getCastShadows(),
      marinePalette: marineShader.palette,
      marineMinDepthM: marineShader.minDepthM,
      marineMaxDepthM: marineShader.maxDepthM,
      marineExag: marineShader.exaggeration,
      marineSunAzimuth: marineShader.sunAzimuthDeg,
      marineSunElevation: marineShader.sunElevationDeg,
      marineOpacity: marineShader.opacity,
      safetyContourM: 6,
      shallowContourM: 2,
      deepContourM: 10,
      fourShade: true,
      useUncertainty: activeDemCfg.hasUncertaintyBand,
      scaminEnabled: true,
    });
    const gl = (map.painter as unknown as { context?: { gl?: WebGL2RenderingContext } })?.context?.gl ?? null;
    if (gl) {
      perfTelemetry.setGlContext(gl);
      perfTelemetry.setMode({
        shaderMode: gpuReliefLayer.getActiveRenderPath() === 'terrain-tile' ? 'custom-webgl2' : 'native-gpu',
      });
    }
    perfTelemetry.startLoop(() => {
      const caches = (map.style as unknown as {
        sourceCaches?: Record<string, { getVisibleCoordinates?: () => unknown[] }>;
      })?.sourceCaches;
      const demTiles = caches?.['terrazim-dem']?.getVisibleCoordinates?.()?.length ?? 0;
      let vectorTiles = 0;
      if (caches) {
        for (const [sid, sc] of Object.entries(caches)) {
          if (sid.includes('marine') || sid.includes('streetzim') || sid.includes('trails') || sid.includes('mvt')) {
            vectorTiles += sc?.getVisibleCoordinates?.()?.length ?? 0;
          }
        }
      }
      perfTelemetry.setTileCounts({ terrainTiles: demTiles, demTiles, vectorTiles });
    });
    if (pendingTakCotMarkers) {
      const cotSrc = map.getSource(TAK_COT_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
      if (cotSrc) {
        cotSrc.setData(pendingTakCotMarkers);
        pendingTakCotMarkers = null;
      }
    }
  });

  updateTelemetry(initialCenter[0], initialCenter[1], false);

  let streetZimMvtLoaded = false;
  const streetZimMounts = new Map<string, StreetZimVectorMount & { bounds?: [number, number, number, number] }>();
  const resolveStreetZimEntries = () => {
    const entries = catalogComposer?.getEntriesByKind('streetzim') ?? [];
    if (entries.length === 0) {
      return mvtTileTemplate
        ? [{ id: '__primary__', template: mvtTileTemplate, minzoom: szStatus.siblingMinZoom, maxzoom: szStatus.siblingMaxZoom, bounds: undefined as [number, number, number, number] | undefined }]
        : [];
    }
    const ordered = streetEntry ? [streetEntry, ...entries.filter((e) => e.id !== streetEntry.id)] : entries;
    return ordered
      .map((e) => {
        const c = (e.mapConfig ?? {}) as MapConfigJson & { tileTemplate?: string; vectorMinZoom?: number };
        const rel = e.sources?.vector ?? e.sources?.openmaptiles ?? e.sources?.tiles ?? c.tileTemplate ?? 'tiles/{z}/{x}/{y}.pbf';
        return {
          id: e.id,
          template: normalizeTileTemplateUrl(rel, e.contentBase),
          minzoom: c.vectorMinZoom ?? e.minZoom ?? 0,
          maxzoom: c.vectorMaxZoom ?? e.maxZoom ?? 14,
          bounds: e.bounds,
        };
      });
  };
  const ensureMvtAttached = (): void => {
    if (streetZimMvtLoaded) return;
    const specs = resolveStreetZimEntries();
    if (specs.length === 0) return;
    const beforeId = map.getLayer('terrazim-marine-depth-contours')
      ? 'terrazim-marine-depth-contours'
      : map.getLayer('streetzim-roads-layer')
        ? 'streetzim-roads-layer'
        : undefined;
    for (let i = 0; i < specs.length; i++) {
      const s = specs[i];
      const safeSlug = s.id.replace(/[^a-zA-Z0-9_-]/g, '_');
      const sourceId = i === 0 ? STREETZIM_MVT_SOURCE_ID : `${STREETZIM_MVT_SOURCE_ID}-${safeSlug}`;
      const layerPrefix = i === 0 ? 'streetzim' : `streetzim-${safeSlug}`;
      const active =
        overlayVisible && (!catalogComposer || s.id === '__primary__' || catalogComposer.isLayerActive(s.id));
      const tpl =
        catalogReloadEpoch > 0
          ? `${s.template}${s.template.includes('?') ? '&' : '?'}v=${catalogReloadEpoch}`
          : s.template;
      const mount = attachStreetZimVectorSource(map, tpl, {
        sourceId,
        layerPrefix,
        bounds: specs.length > 1 ? s.bounds : undefined,
        minzoom: s.minzoom,
        maxzoom: s.maxzoom,
        beforeId,
        visible: active,
      });
      if (mount) {
        streetZimMounts.set(s.id, { ...mount, bounds: s.bounds });
        streetZimMvtLoaded = true;
      }
    }
    enforceLayerZOrder();
  };
  if (mvtTileTemplate || (catalogComposer?.getEntriesByKind('streetzim').length ?? 0) > 0) {
    if (map.isStyleLoaded()) {
      ensureMvtAttached();
    } else {
      map.once('style.load', ensureMvtAttached);
    }
  }

  const ensureMarineLayerAttached = (forceRebuild = false): void => {
    const reliefVisibility = marineVisible && hasMarineBathy() ? 'visible' : 'none';
    const mb = marineBoundsUnion();
    if (forceRebuild) {
      if (map.getLayer('terrazim-marine-hillshade-layer')) {
        map.removeLayer('terrazim-marine-hillshade-layer');
      }
      if (map.getLayer('terrazim-marine-relief-layer')) {
        map.removeLayer('terrazim-marine-relief-layer');
      }
      if (map.getSource('terrazim-marine-dem')) {
        map.removeSource('terrazim-marine-dem');
      }
      if (map.getSource('terrazim-marine-relief')) {
        map.removeSource('terrazim-marine-relief');
      }
    }
    if (mb && !map.getSource('terrazim-marine-dem')) {
      const mMinZ = Math.max(6, Math.min(marineMinZoom(), marineMaxZoom() || 15));
      const mMaxZ = Math.max(mMinZ, marineMaxZoom() || 15);
      map.addSource('terrazim-marine-dem', makeDemSourceSpec(mb, mMinZ, mMaxZ));
      const mDem = map.getSource('terrazim-marine-dem') as unknown as { setPremultiplyAlpha?: (v: boolean) => void } | undefined;
      mDem?.setPremultiplyAlpha?.(false);
    }
    if (mb && map.getSource('terrazim-marine-dem') && !map.getLayer('terrazim-marine-relief-layer')) {
      map.addLayer({
        id: 'terrazim-marine-relief-layer',
        type: 'color-relief',
        source: 'terrazim-marine-dem',
        layout: { visibility: reliefVisibility },
        paint: {
          'color-relief-color': buildNativeColorReliefExpression({
            mode: 'topo_sun',
            themeMode: reliefState.themeMode ?? 'day',
            minElevM: reliefState.minElevM,
            maxElevM: reliefState.maxElevM,
            waterOnly: true,
            marinePalette: marineShader.palette,
            marineMinDepthM: marineShader.minDepthM,
            marineMaxDepthM: marineShader.maxDepthM,
          }),
          'color-relief-opacity': marineShader.opacity,
        },
      });
    }
    if (mb && map.getSource('terrazim-marine-dem') && !map.getLayer('terrazim-marine-hillshade-layer')) {
      map.addLayer({
        id: 'terrazim-marine-hillshade-layer',
        type: 'hillshade',
        source: 'terrazim-marine-dem',
        layout: { visibility: reliefVisibility },
        paint: buildNativeHillshadePaint({
          method: marineShader.multiDir ? 'multidirectional' : 'igor',
          azimuthDeg: marineShader.sunAzimuthDeg,
          altitudeDeg: marineShader.sunElevationDeg,
          exaggeration: Math.min(0.75, marineShader.exaggeration * 0.16),
          themeMode: reliefState.themeMode ?? 'day',
          multiDir: marineShader.multiDir,
        }),
      });
    }

    // Mount ALL marinezim ENC vector packs simultaneously, sorted largest-bbox-first (bottom)
    // to smallest/most-regional-bbox-last (top), so regional US NOAA ENC packs (e.g. US Gulf,
    // FL & Keys) draw crisply above broad continental packs (e.g. Canada & Mexico)!
    const vectorEntries = getAllMarineVectorEntries();
    const expectedSpecs = vectorEntries.map((entry, idx) => {
      const isMostRegional = idx === vectorEntries.length - 1;
      const safeSlug = entry.id.replace(/[^a-zA-Z0-9_-]/g, '_');
      const prefix = isMostRegional ? 'terrazim-marine' : `terrazim-marine-${safeSlug}`;
      const sourceId = prefix;
      return { entry, prefix, sourceId };
    });

    const needsVectorRebuild =
      forceRebuild ||
      expectedSpecs.length !== marineVectorMounts.size ||
      expectedSpecs.some((spec) => {
        const cur = marineVectorMounts.get(spec.entry.id);
        return !cur || cur.sourceId !== spec.sourceId || !map.getSource(spec.sourceId);
      });

    if (needsVectorRebuild) {
      for (const mount of marineVectorMounts.values()) {
        for (const lid of mount.layerIds) {
          if (map.getLayer(lid)) map.removeLayer(lid);
        }
        if (map.getSource(mount.sourceId)) map.removeSource(mount.sourceId);
      }
      marineVectorMounts.clear();

      for (const { entry, prefix, sourceId } of expectedSpecs) {
        const mCfg = (entry.mapConfig ?? {}) as MapConfigJson & {
          sources?: Record<string, string | undefined>;
        };
        const rel =
          mCfg.sources?.marineVector ??
          mCfg.sources?.vector ??
          mCfg.sources?.openmaptiles ??
          mCfg.sources?.tiles ??
          'tiles/{z}/{x}/{y}.webp';
        const baseTpl = new URL(rel, entry.contentBase).href
          .replace(/%7Bz%7D/gi, '{z}')
          .replace(/%7Bx%7D/gi, '{x}')
          .replace(/%7By%7D/gi, '{y}');
        const tpl =
          catalogReloadEpoch > 0
            ? `${baseTpl}${baseTpl.includes('?') ? '&' : '?'}v=${catalogReloadEpoch}`
            : baseTpl;
        const entryActive =
          marineVisible && (!catalogComposer || catalogComposer.isLayerActive(entry.id));
        const vis = entryActive ? 'visible' : 'none';
        const layerIds: string[] = [];

        if (/\.(pbf|mvt|mlt)(\?|$)/i.test(baseTpl)) {
          map.addSource(sourceId, {
            type: 'vector',
            encoding: resolveVectorSourceEncoding(mCfg, baseTpl),
            tiles: [tpl],
            minzoom: entry.minZoom ?? 0,
            maxzoom: mCfg.vectorMaxZoom ?? entry.maxZoom ?? 15,
            ...(entry.bounds ? { bounds: entry.bounds } : {}),
          });
          const addM = (
            suffix: string,
            type: 'line' | 'circle' | 'symbol',
            sl: string,
            paint: Record<string, unknown>,
            layoutExtra: Record<string, unknown> = {},
            minzoom?: number,
          ): string => {
            const lid = `${prefix}-${suffix}`;
            map.addLayer({
              id: lid,
              type,
              source: sourceId,
              'source-layer': sl,
              ...(minzoom !== undefined ? { minzoom } : {}),
              layout: { visibility: vis, ...layoutExtra },
              paint,
            } as maplibregl.LayerSpecification);
            layerIds.push(lid);
            return lid;
          };
          const zInterp = (a: number, b: number) => ['interpolate', ['linear'], ['zoom'], 10, a, 14, b];
          addM('depth-contours', 'line', 'depth_contours', { 'line-color': 'rgba(186,230,253,.9)', 'line-width': zInterp(0.9, 1.5), 'line-opacity': 0.88 }, { 'line-cap': 'round', 'line-join': 'round' });
          const contourLabelLayerId = addM(
            'depth-contour-labels',
            'symbol',
            'depth_contours',
            { 'text-color': '#e0f2fe', 'text-halo-color': 'rgba(6,14,28,.92)', 'text-halo-width': 1.4 },
            {
              'symbol-placement': 'line',
              'symbol-spacing': 260,
              'text-field': buildMarineContourTextField(marineDepthUnit),
              'text-size': 10,
              'text-max-angle': 30,
            },
            11,
          );
          addM('routes', 'line', 'routes_fairways', { 'line-color': '#e879f9', 'line-width': zInterp(1.2, 2.2), 'line-dasharray': [4, 3], 'line-opacity': 0.85 }, { 'line-cap': 'round', 'line-join': 'round' });
          addM('hazards', 'circle', 'hazards', { 'circle-radius': zInterp(3, 5.5), 'circle-color': 'rgba(239,68,68,.28)', 'circle-stroke-color': '#f87171', 'circle-stroke-width': 1.6 });
          addM('bridges', 'line', 'bridges_overhead', { 'line-color': '#f59e0b', 'line-width': zInterp(2, 3.8), 'line-opacity': 0.92 }, { 'line-cap': 'butt', 'line-join': 'round' });
          addM('atons', 'circle', 'atons', { 'circle-radius': zInterp(3.2, 5.2), 'circle-color': ['match', ['to-string', ['coalesce', ['get', 'COLOUR'], '']], '3', '#ef4444', '4', '#22c55e', '6', '#facc15', '#fb923c'], 'circle-stroke-color': '#fff', 'circle-stroke-width': 1.4 });
          const soundingLayerId = addM(
            'soundings',
            'symbol',
            'soundings',
            { 'text-color': '#fff', 'text-halo-color': 'rgba(6,14,28,.92)', 'text-halo-width': 1.6 },
            {
              visibility: entryActive && marineSoundingDensity !== 'off' ? 'visible' : 'none',
              'text-field': buildMarineSoundingTextField(marineDepthUnit),
              'text-size': 11,
              'symbol-sort-key': buildMarineSoundingSortKey(),
              'text-padding': getMarineSoundingPadding(marineSoundingDensity),
              'text-allow-overlap': false,
              'text-ignore-placement': false,
            },
            getMarineSoundingMinZoom(marineSoundingDensity),
          );
          addM('places', 'symbol', 'places', { 'text-color': '#f8fafc', 'text-halo-color': 'rgba(15,23,42,.92)', 'text-halo-width': 1.5 }, {
            'text-field': ['coalesce', ['get', 'name'], ''],
            'text-size': zInterp(10, 12.5),
            'text-offset': [0, 0.9],
          }, 10);
          marineVectorMounts.set(entry.id, {
            entryId: entry.id,
            sourceId,
            prefix,
            layerIds,
            soundingLayerId,
            contourLabelLayerId,
            isRaster: false,
          });
        } else {
          map.addSource(sourceId, {
            type: 'raster',
            tiles: [tpl],
            tileSize: 256,
            bounds: entry.bounds,
            minzoom: entry.minZoom ?? 0,
            maxzoom: entry.maxZoom ?? 16,
          });
          const lid = `${prefix}-raster`;
          map.addLayer(
            {
              id: lid,
              type: 'raster',
              source: sourceId,
              layout: { visibility: vis },
              paint: { 'raster-opacity': 0.8 },
            },
            map.getLayer('terrazim-hydro-waterbody-fill') ? 'terrazim-hydro-waterbody-fill' : undefined,
          );
          layerIds.push(lid);
          marineVectorMounts.set(entry.id, {
            entryId: entry.id,
            sourceId,
            prefix,
            layerIds,
            isRaster: true,
          });
        }
      }
    }

    syncMarineBasicControls();
    enforceLayerZOrder();
  };

  const mapReadyPromise = new Promise<void>((resolve) => {
    const finishLoad = async () => {
      ensureMvtAttached();
      ensureMarineLayerAttached();
      if (trailsBridge.getMvtTileUrl()) {
        syncTrailsMvtMounts([{ id: trailsEntry?.id ?? '__primary__', bridge: trailsBridge }]);
      }
      boundariesBridge.attachLayers(map, {
        beforeId: 'terrazim-trails-highway-casing',
        shouldIgnoreClick: isInteractivePickBusy,
      });
      attachAirspaceLayers(map, defaultAirspaceData, airspaceVisible);
      kmlManager.ensureVectorLayers();
      void refreshTracksUI();
      await syncComposedBasemap();
      if (catalogComposer) {
        const terrainCount = catalogComposer.getEntriesByKind('terrazim').length;
        const trailsCount = catalogComposer.getEntriesByKind('trails').length;
        const imageryCount = catalogComposer.getEntriesByKind('imagery').length;
        if (terrainCount > 1) await syncComposedTerrain(false);
        if (trailsCount > 1) await syncComposedTrails();
        if (imageryCount > 1) await syncComposedImagery();
      }
      for (const fpLyr of ['terrazim-footprints-outline']) {
        map.on('click', fpLyr, (e) => {
          if (isInteractivePickBusy()) return;
          const id = e.features?.[0]?.properties?.id as string | undefined;
          const entry = id ? catalogComposer?.getEntries().find((item) => item.id === id) : undefined;
          if (entry) focusTerrainEntry(entry, true);
        });
        map.on('mouseenter', fpLyr, () => {
          map.getCanvas().style.cursor = isInteractivePickBusy() ? 'crosshair' : 'pointer';
        });
        map.on('mouseleave', fpLyr, () => {
          map.getCanvas().style.cursor = isInteractivePickBusy() ? 'crosshair' : '';
        });
      }
      const bridge = getHostTakBridge();
      if (bridge?.getMissionOverlayStateJson) {
        try {
          applyTakSyncPayload(bridge.getMissionOverlayStateJson());
        } catch {
          // ignore invalid bridge payload
        }
      } else if (bridge?.getCotMarkersGeoJson) {
        try {
          const fc = JSON.parse(bridge.getCotMarkersGeoJson());
          applyTakSyncPayload({ cotMarkers: fc });
        } catch {
          // ignore
        }
      }
      syncCoverageOutlines();
      syncMarineBasicControls();
      enforceLayerZOrder();
      if (hasMarineBathy() && marineShader.autoMode) {
        void applyAutoMarineDepthRange(true);
      }
      if (pendingRegionFitBounds) {
        const [w, s, e, n] = pendingRegionFitBounds;
        map.fitBounds([[w, s], [e, n]], { padding: 48, maxZoom: 12, duration: 0 });
      }
      if (shouldRestoreSavedViewMode) {
        if ((activeViewMode === '3d-hybrid' || activeViewMode === '3d-lidar') && hasMountedTerrainPack()) {
          applyViewPreset(activeViewMode);
        } else if (activeViewMode === 'marine' && hasAnyMarineCatalog()) {
          applyViewPreset('marine');
        } else if (activeViewMode === 'streets' || activeViewMode === 'topo') {
          applyViewPreset(activeViewMode);
        }
      } else if (shouldAutoEnable3dOnRegionalResume && hasMountedTerrainPack()) {
        applyViewPreset(activeImageryStatus.loaded ? '3d-hybrid' : '3d-lidar');
      } else if (shouldAttemptLaunchGeo && typeof navigator !== 'undefined' && navigator.geolocation) {
        navigator.geolocation.getCurrentPosition(
          (pos) => {
            if (userMovedMap || areaPicker.isActive()) return;
            const lon = Number(pos.coords.longitude.toFixed(5));
            const lat = Number(pos.coords.latitude.toFixed(5));
            map.easeTo({ center: [lon, lat], zoom: 10, duration: 600 });
          },
          () => {
            // silent fallback to North America framing
          },
          { timeout: 3000, maximumAge: 300_000, enableHighAccuracy: false },
        );
      }
      emitMapState();
      void waitForIdle(map).then(resolve);
    };
    if (map.loaded()) {
      void finishLoad();
    } else {
      map.once('load', () => {
        void finishLoad();
      });
    }
  });

  // Expose deterministic demo/test API
  // Pluggable UI Profiles (openmapzim.ui-profile.v1)
  const CONVOY_SOURCE_ID = 'uip-convoy-pins';
  const CONVOY_LAYER_ID = 'uip-convoy-pins-layer';
  let uiProfileHud: UiProfileHudController | null = null;

  function applyMvumTrailFilter(filterId: MvumFilterId): void {
    const fireRoadLayers = ['terrazim-trails-fireroad', 'terrazim-trails-fireroad-casing'];
    const baseFilter: maplibregl.FilterSpecification =
      filterId === 'open_now'
        ? ['all', ['==', ['get', 'kind'], 'fire_road'], ['!=', ['get', 'level1_closed'], true], ['!=', ['get', 'out_of_season'], true]]
        : filterId === '4x4'
          ? ['all', ['==', ['get', 'kind'], 'fire_road'], ['!=', ['get', 'surface'], 'paved']]
          : filterId === 'high_clearance'
            ? ['all', ['==', ['get', 'kind'], 'fire_road'], ['==', ['get', 'high_clearance'], true]]
            : filterId === 'moto'
              ? ['all', ['==', ['get', 'kind'], 'fire_road'], ['==', ['get', 'moto_allowed'], true]]
              : ['==', ['get', 'kind'], 'fire_road'];
    for (const lid of fireRoadLayers) {
      if (map.getLayer(lid)) map.setFilter(lid, baseFilter);
    }
  }

  function applyTrailPalette(palette: TrailDifficultyPalette | null): void {
    if (!map.getLayer('terrazim-trails-path')) return;
    if (!palette) {
      map.setPaintProperty('terrazim-trails-path', 'line-color', '#ff6b35');
      return;
    }
    map.setPaintProperty('terrazim-trails-path', 'line-color', [
      'match',
      ['coalesce', ['get', 'difficulty'], 'moderate'],
      'easy',
      palette.easy,
      'moderate',
      palette.moderate,
      'hard',
      palette.hard,
      'extreme',
      palette.extreme,
      palette.moderate,
    ]);
  }

  function applyConvoyOverlay(visible: boolean): void {
    const pins = getNativeBridge()?.getConvoyPins?.() ?? [];
    const fc: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: pins.map((pin) => ({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [pin.lon, pin.lat] },
        properties: { id: pin.id, label: pin.label },
      })),
    };
    const existing = map.getSource(CONVOY_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (existing) {
      existing.setData(fc);
    } else if (visible && map.isStyleLoaded()) {
      map.addSource(CONVOY_SOURCE_ID, { type: 'geojson', data: fc });
      map.addLayer({
        id: CONVOY_LAYER_ID,
        type: 'circle',
        source: CONVOY_SOURCE_ID,
        paint: {
          'circle-radius': 6,
          'circle-color': '#f87171',
          'circle-stroke-width': 2,
          'circle-stroke-color': '#000000',
        },
      });
    }
    if (map.getLayer(CONVOY_LAYER_ID)) {
      map.setLayoutProperty(CONVOY_LAYER_ID, 'visibility', visible ? 'visible' : 'none');
    }
  }

  gazetteerHandle = initDesktopGazetteerBar(map, catalogComposer, (center) => areaPicker.setCenter(center));

  const btnFieldNotes = document.getElementById('btn-fieldnotes-toggle') as HTMLButtonElement | null;
  if (btnFieldNotes) {
    if (!/^https?:$/.test(window.location.protocol)) {
      btnFieldNotes.hidden = true;
    } else {
      let fnLoaded = false;
      btnFieldNotes.addEventListener('click', () => {
        const w = window as unknown as {
          __nsFieldNotesHost?: Record<string, unknown>;
          __nsFieldNotesUi?: { toggle?: () => void; open?: () => void };
        };
        w.__nsFieldNotesHost = {
          map,
          getCenter: () => map.getCenter(),
          getZoom: () => map.getZoom(),
          flyTo: (lon: number, lat: number, zoom?: number) =>
            map.flyTo({ center: [lon, lat], zoom: zoom ?? Math.max(map.getZoom(), 14) }),
        };
        if (w.__nsFieldNotesUi?.toggle) {
          w.__nsFieldNotesUi.toggle();
          return;
        }
        if (w.__nsFieldNotesUi?.open) {
          w.__nsFieldNotesUi.open();
          return;
        }
        if (fnLoaded) return;
        fnLoaded = true;
        const css = document.createElement('link');
        css.rel = 'stylesheet';
        css.href = '/api/catalog/fieldnotes-ui.css';
        document.head.appendChild(css);
        const js = document.createElement('script');
        js.src = '/api/catalog/fieldnotes-ui.js';
        js.onerror = () => {
          btnFieldNotes.hidden = true;
        };
        document.head.appendChild(js);
      });
    }
  }

  uiProfileHud = new UiProfileHudController({
    setThemeMode: (mode) => applyThemeMode(mode),
    getThemeMode: () => getReliefThemeMode(),
    setBatterySaver: (on) => applyBatterySaver(on),
    getBatterySaver: () => batterySaverEnabled,
    setLandMode: (mode) => {
      selectMode.value = mode;
      applyModeUI(mode as LandMode);
    },
    setCastShadows: (on) => {
      toggleCastShadows.checked = on;
      reliefState.castShadows = on;
      setCastShadows(on);
      syncReliefSource(false);
    },
    getCastShadows: () => getCastShadows(),
    openLosDrawer: () => {
      if (losDrawer.hidden) btnLosToggle.click();
    },
    focusSolarScrubber: () => {
      setSidebarCollapsed(false, true);
      applyLayersUiMode('advanced');
      inputSolarTime.scrollIntoView({ block: 'nearest' });
      inputSolarTime.focus({ preventScroll: true });
    },
    getSolarSummary: () => solarReadout.textContent?.trim() || 'Solar ready',
    getCacheInfo: () => ({
      packCount: Math.max(1, catalogComposer?.getEntries().length ?? 1),
      offlineReady: true,
    }),
    getActiveElevationLabel: () => telElev.textContent?.trim() || '--',
    onMvumFilterChange: applyMvumTrailFilter,
    onConvoyToggle: applyConvoyOverlay,
    onTrailPaletteChange: applyTrailPalette,
    getMarineUhdStatus: () => {
      const c = map.getCenter();
      return getActiveMarineUhdStatusAt(c.lng, c.lat, map.getZoom());
    },
    setMarinePreset: (id: string) => {
      const next = marineShaderConfigFromPreset(id as MarineReliefPresetId, marineShader);
      applyMarineShaderPatch(next);
      if (next.autoMode) void applyAutoMarineDepthRange(true);
    },
    getMarinePreset: () => marineShader.preset,
    setMarineDepthUnit: (unit: 'ft' | 'm') => setMarineDepthUnit(unit),
    getMarineDepthUnit: () => marineDepthUnit,
    setMarineSoundingDensity: (density: MarineSoundingDensity) => setMarineSoundingDensity(density),
    getMarineSoundingDensity: () => marineSoundingDensity,
    getMarineShader: () => ({ ...marineShader, customColors: [...marineShader.customColors] as [string, string, string] }),
    setMarineShader: (patch: Partial<MarineShaderConfig>) => applyMarineShaderPatch(patch),
    resetMarineShaderAuto: () => {
      const next = marineShaderConfigFromPreset('auto', marineShader);
      applyMarineShaderPatch(next);
      void applyAutoMarineDepthRange(true);
    },
    onLayersUiModeChange: (mode) => applyLayersUiMode(mode, false),
    onProfileChange: () => sync3dToggleLabel(),
  });
  applyLayersUiMode(readLayersUiMode(), false);
  sync3dToggleLabel();
  document.body.dataset.theme = getReliefThemeMode();

  const demoApi = {
    map,
    async ready(): Promise<void> {
      await mapReadyPromise;
      await waitForIdle(map);
    },
    async setMode(mode: LandMode): Promise<void> {
      applyModeUI(mode);
      await waitForIdle(map);
    },
    async setCompareTier(tier: CompareTier): Promise<void> {
      applyTierUI(tier);
      await waitForIdle(map);
    },
    async setSun(az: number, el: number, exag?: number): Promise<void> {
      reliefState.sunAzimuthDeg = az;
      reliefState.sunElevationDeg = el;
      inputSunAz.value = String(az);
      valSunAz.textContent = `${az}°`;
      inputSunEl.value = String(el);
      valSunEl.textContent = `${el}°`;
      if (exag !== undefined) {
        reliefState.exaggeration = exag;
        inputExag.value = String(exag);
        valExag.textContent = `${exag.toFixed(1)}×`;
      }
      syncReliefSource(false);
      await waitForIdle(map);
    },
    async setPitch(
      pitch: number,
      bearing = 0,
      center?: [number, number],
      zoom?: number,
    ): Promise<void> {
      apply3dUI(pitch > 5);
      map.jumpTo({
        pitch,
        bearing,
        center: center ?? (map.getCenter().toArray() as [number, number]),
        zoom: zoom ?? map.getZoom(),
      });
      await waitForIdle(map);
    },
    async runLosPreset(id: string, freq?: LosFrequencyId) {
      const res = await runLosPresetById(id, freq);
      await waitForIdle(map);
      return res;
    },
    async exportAtakMbtiles(): Promise<number[]> {
      const b = map.getBounds();
      const c = map.getCenter();
      const res = await exportViewportToMbtiles({
        viewportBounds: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
        datasetBounds,
        center: [c.lng, c.lat],
        currentZoom: map.getZoom(),
        reliefParams: { ...reliefState },
        datasetName: cfg.title || cfg.region,
        maxZoom: cfg.uhdLidarMaxZoom ?? cfg.lidarMaxZoom ?? cfg.maxZoom,
      });
      return Array.from(res.bytes);
    },
    async toggleStreetZimOverlay(on: boolean): Promise<void> {
      applyOverlayUI(on);
      await waitForIdle(map);
    },
    async toggleHydrography(on: boolean): Promise<void> {
      applyHydrographyUI(on);
      await waitForIdle(map);
    },
    getHydrographyInfo(): HydrographySummary {
      return {
        ...hydrography.summary,
        visible: hydrographyVisible,
      };
    },
    async toggleTrails(on: boolean): Promise<void> {
      applyTrailsUI(on);
      await waitForIdle(map);
    },
    getTrailsInfo(): TrailsStatus {
      return trailsBridge.getStatus(trailsVisible);
    },
    async toggleImagery(on: boolean): Promise<void> {
      applyImageryUI(on);
      await waitForIdle(map);
    },
    async setImageryOpacity(opacity: number): Promise<void> {
      applyImageryUI(imageryVisible, opacity);
      await waitForIdle(map);
    },
    getImageryInfo(): ImageryStatus {
      return imageryBridge.getStatus(imageryVisible, imageryOpacity);
    },
    getActiveImageryMaxZoom(): number | null {
      return getActiveImageryMaxZoom();
    },
    async setDayPansharpen(on: boolean): Promise<boolean> {
      applyDayPansharpen(on);
      await waitForIdle(map);
      return dayPansharpenEnabled;
    },
    async setFsr1Enabled(on: boolean): Promise<ReturnType<typeof fsr1OverzoomLayer.getState>> {
      fsr1Enabled = Boolean(on);
      toggleFsr1Overzoom.checked = fsr1Enabled;
      syncFsr1OverzoomState();
      await waitForIdle(map);
      return fsr1OverzoomLayer.getState();
    },
    getFsr1State(): ReturnType<typeof fsr1OverzoomLayer.getState> {
      return fsr1OverzoomLayer.getState();
    },
    getOverlayVisible(): boolean {
      return overlayVisible;
    },
    getStreetZimMvtLoaded(): boolean {
      return streetZimMvtLoaded && Boolean(map.getSource(STREETZIM_MVT_SOURCE_ID));
    },
    getStreetZimBuildingLayerType(): string | null {
      return map.getLayer('streetzim-buildings')?.type ?? null;
    },
    async setProjection(type: 'mercator' | 'globe'): Promise<string> {
      applyProjectionUI(type);
      await waitForIdle(map);
      return this.getProjection();
    },
    getProjection(): string {
      const pType = map.getProjection()?.type;
      return typeof pType === 'string' ? pType : projectionMode;
    },
    async toggleAirspace(on: boolean): Promise<void> {
      applyAirspaceUI(on);
      await waitForIdle(map);
    },
    getAirspaceInfo(): { visible: boolean; count: number; layerType: string | null } {
      const layer = map.getLayer(AIRSPACE_EXTRUSION_LAYER_ID);
      return {
        visible: airspaceVisible,
        count: defaultAirspaceData.features.length,
        layerType: layer ? layer.type : null,
      };
    },
    async runViewshed(opts: {
      lon?: number;
      lat?: number;
      obsHeightM?: number;
      targetHeightM?: number;
      maxRadiusM?: number;
      mode?: ViewshedMode;
      showObstructedRed?: boolean;
    }): Promise<{
      visiblePct: number;
      observerElevM: number;
      elapsedMs: number;
      kmzBytesLen: number;
      geojsonFeatureCount: number;
    }> {
      const c = map.getCenter();
      const res = await executeViewshedAt({
        obsLon: opts.lon ?? c.lng,
        obsLat: opts.lat ?? c.lat,
        obsHeightM: opts.obsHeightM,
        targetHeightM: opts.targetHeightM,
        maxRadiusM: opts.maxRadiusM,
        mode: opts.mode,
        showObstructedRed: opts.showObstructedRed,
      });
      await waitForIdle(map);
      const kmz = buildViewshedKmz(res);
      const fc = buildViewshedGeoJson(res);
      return {
        visiblePct: res.visiblePct,
        observerElevM: res.observerElevM,
        elapsedMs: res.elapsedMs,
        kmzBytesLen: kmz.byteLength,
        geojsonFeatureCount: fc.features.length,
      };
    },
    exportViewshedKmz(): number[] | null {
      if (!lastViewshedResult) return null;
      return Array.from(buildViewshedKmz(lastViewshedResult));
    },
    exportViewshedGeoJson(): GeoJSON.FeatureCollection | null {
      if (!lastViewshedResult) return null;
      return buildViewshedGeoJson(lastViewshedResult);
    },
    async clearViewshed(): Promise<void> {
      clearViewshedLayers();
      await waitForIdle(map);
    },
    async importKmlText(kmlText: string, filename = 'test.kml') {
      const summary = await kmlManager.importKmlText(kmlText, filename);
      renderKmlSummaryUI(summary);
      await waitForIdle(map);
      return {
        placemarkCount: summary.placemarkCount,
        overlayCount: summary.overlayCount,
        folders: summary.folders.map((f) => ({ id: f.id, name: f.name, visible: f.visible })),
        warnings: summary.warnings,
      };
    },
    async importKmzBytes(bytes: number[], filename = 'test.kmz') {
      const summary = await kmlManager.importFileBytes(new Uint8Array(bytes), filename);
      renderKmlSummaryUI(summary);
      await waitForIdle(map);
      return {
        placemarkCount: summary.placemarkCount,
        overlayCount: summary.overlayCount,
        folders: summary.folders.map((f) => ({ id: f.id, name: f.name, visible: f.visible })),
        warnings: summary.warnings,
      };
    },
    async setKmlFolderVisible(folderId: string, visible: boolean): Promise<void> {
      kmlManager.setFolderVisible(folderId, visible);
      await waitForIdle(map);
    },
    async clearKmlOverlays(): Promise<void> {
      kmlManager.clear();
      kmlFolderListEl.innerHTML = '';
      kmlCountPill.textContent = '0 items';
      btnKmlClear.disabled = true;
      await waitForIdle(map);
    },
    getLayerVisibility(layerId: string): string | null {
      if (!map.getLayer(layerId)) return null;
      return (map.getLayoutProperty(layerId, 'visibility') as string | undefined) ?? 'visible';
    },
    getTakCotCount(): number {
      return takCotCount;
    },
    openMissionQr(): { uri: string; svgPresent: boolean } {
      return missionSlicer.renderMissionQr();
    },
    getRegionInfo() {
      return {
        region: cfg.region ?? 'us-ca-yosemite',
        title: cfg.title ?? document.title,
        bounds: datasetBounds,
        center: initialCenter,
        zoom: initialZoom,
        losPresetIds: activeLosPresets.map((p) => p.id),
        defaultMissionBbox: missionSlicer.getDefaultBounds(),
        defaultMissionName: missionSlicer.getDefaultName(),
      };
    },
    // v1.1 / v1.2 Demo & Verification Hooks
    getCatalogEntries() {
      return catalogComposer?.getEntries().map((e) => ({
        id: e.id,
        filename: e.filename,
        title: e.title,
        layerKind: e.layerKind,
        tier: e.tier,
        contentBase: e.contentBase,
        active: catalogComposer!.isLayerActive(e.id),
        hasRouting: Boolean(e.hasRouting),
        routingModes: e.routingModes,
      })) ?? [];
    },
    getRoutingEntries() {
      return catalogComposer?.getRoutingEntries().map((e) => ({
        id: e.id,
        layerKind: e.layerKind,
        hasRouting: Boolean(e.hasRouting),
        routingModes: e.routingModes,
      })) ?? [];
    },
    getAddressEntries() {
      return catalogComposer?.getAddressEntries().map((e) => ({
        id: e.id,
        layerKind: e.layerKind,
        region: e.region,
      })) ?? [];
    },
    getMountedStreetZimSources() {
      return Array.from(streetZimMounts.entries()).map(([id, m]) => ({
        id,
        sourceId: m.sourceId,
        layerIds: [...m.layerIds],
        bounds: m.bounds,
        visible: map.getLayer(m.layerIds[0])
          ? ((map.getLayoutProperty(m.layerIds[0], 'visibility') as string | undefined) ?? 'visible') === 'visible'
          : false,
      }));
    },
    getBasemapInfo() {
      const activeEntry = getActiveBasemapEntry();
      const refEntry = activeEntry ?? basemapEntryCurrent;
      return {
        loaded: basemapLoaded,
        active: Boolean(activeEntry) && basemapLoaded,
        id: refEntry?.id ?? null,
        tier:
          refEntry?.tier ??
          (typeof refEntry?.mapConfig?.tier === 'string' ? refEntry.mapConfig.tier : null),
        layerIds: Array.from(attachedBasemapLayerIds).filter((id) => Boolean(map.getLayer(id))),
        minZoom: refEntry?.minZoom ?? (basemapLoaded ? 0 : null),
        maxZoom: refEntry?.maxZoom ?? (basemapLoaded ? 6 : null),
      };
    },
    getLayerOrder(): string[] {
      return (map.getStyle()?.layers ?? []).map((l) => l.id);
    },
    getActiveTerrainBaseUrl(): string {
      return activeTerrainBaseUrl;
    },
    getUhdStatus() {
      const c = map.getCenter();
      return getActiveTerrainUhdStatusAt(c.lng, c.lat, map.getZoom(), reliefState.compareTier);
    },
    async setCastShadows(on: boolean): Promise<void> {
      toggleCastShadows.checked = on;
      reliefState.castShadows = on;
      setCastShadows(on);
      syncReliefSource(false);
      await waitForIdle(map);
    },
    getCastShadows(): boolean {
      return getCastShadows();
    },
    async setThemeMode(mode: ReliefThemeMode): Promise<void> {
      applyThemeMode(mode);
      await waitForIdle(map);
    },
    getThemeMode(): ReliefThemeMode {
      return getReliefThemeMode();
    },
    setBatterySaver(on: boolean): void {
      applyBatterySaver(on);
    },
    setSolarDateTime(dateIso: string, minutes: number) {
      inputSolarDate.value = dateIso;
      inputSolarTime.value = String(minutes);
      applySolarComputation(true);
      return {
        azimuthDeg: reliefState.sunAzimuthDeg,
        elevationDeg: reliefState.sunElevationDeg,
        readout: solarReadout.textContent,
      };
    },
    async planRoute(waypoints: RouteWaypoint[], opts?: RouteFilterOptions) {
      const res = await recomputePlannedRoute(waypoints, opts);
      await waitForIdle(map);
      return res
        ? {
            distanceKm: res.distanceKm,
            durationMin: res.durationMin,
            ascentM: res.ascentM,
            descentM: res.descentM,
            maxSlopeDeg: res.maxSlopeDeg,
            legs: res.legs,
            svgPresent: Boolean(routeChartEl.querySelector('svg')),
          }
        : null;
    },
    exportRouteFormat(format: 'gpx' | 'kml'): string | null {
      if (!lastRouteResult) return null;
      const input = {
        name: 'NoSignalMaps Planned Route',
        points: lastRouteResult.samples.map((s) => ({ lon: s.lon, lat: s.lat, elevM: s.terrainElevM })),
        waypoints: routeWaypoints.map((w, i) => ({ lon: w.lon, lat: w.lat, name: w.label ?? `WP ${i + 1}` })),
      };
      return format === 'gpx' ? exportGpx(input) : exportKml(input);
    },
    getMissionSlicePayload() {
      return missionSlicer.buildCurrentPayload();
    },
    getBullseyeController() {
      return missionSlicer.getBullseye();
    },
    async createPersonalTrack(name: string, notes = '') {
      const t = await trackStore.createTrack(name, notes);
      activeTrackId = t.id;
      await refreshTracksUI();
      return t;
    },
    async addPersonalTrackPoint(trackId: string, lon: number, lat: number) {
      const t = await trackStore.addTrackPoint(trackId, lon, lat, { compareTier: reliefState.compareTier });
      await refreshTracksUI();
      return t;
    },
    async addPersonalWaypoint(trackId: string, lon: number, lat: number, name: string, note?: string) {
      const t = await trackStore.addWaypoint(trackId, lon, lat, name, note, reliefState.compareTier);
      await refreshTracksUI();
      return t;
    },
    async listPersonalTracks() {
      return trackStore.listTracks();
    },
    async exportPersonalTrack(trackId: string, format: 'gpx' | 'kml' | 'geojson') {
      return trackStore.exportTrack(trackId, format);
    },
    async importPersonalTrack(rawText: string, filenameHint?: string) {
      const t = await trackStore.importTrack(rawText, filenameHint, reliefState.compareTier);
      activeTrackId = t.id;
      await refreshTracksUI();
      return t;
    },
    listUiProfiles() {
      return uiProfileHud?.listProfiles() ?? [];
    },
    getActiveUiProfile() {
      return uiProfileHud?.getActiveProfile() ?? null;
    },
    getPoisInfo() {
      return poisBridge.getStatus();
    },
    async setUiProfile(idOrObj: string | unknown) {
      const res = uiProfileHud?.setProfileById(idOrObj) ?? { ok: false, errors: ['HUD not ready'] };
      await waitForIdle(map);
      return res;
    },
    importUiProfileJson(rawJson: string) {
      return uiProfileHud?.importFromJson(rawJson) ?? { ok: false, errors: ['HUD not ready'] };
    },
    exportUiProfileJson(): string {
      return uiProfileHud?.exportActiveJson() ?? '';
    },
    setUiProfileAttitude(pitchDeg: number, rollDeg: number, source = 'Test IMU'): void {
      uiProfileHud?.setAttitude(pitchDeg, rollDeg, source);
    },
    getUiProfileHudState() {
      return uiProfileHud?.getHudState() ?? null;
    },
    async loadBoundariesGeoJson(fc: GeoJSON.FeatureCollection, title?: string, visible = true) {
      const st = boundariesBridge.loadGeoJson(fc, title, visible);
      await waitForIdle(map);
      return st;
    },
    setBoundariesVisible(on: boolean) {
      return boundariesBridge.setVisible(on);
    },
    setBoundariesLegendOpen(open: boolean) {
      return boundariesBridge.setLegendOpen(open);
    },
    openBoundaryPopup(parcelIdOrIndex: string | number) {
      return boundariesBridge.openPopupForParcel(parcelIdOrIndex);
    },
    getBoundariesStatus() {
      return boundariesBridge.getStatus();
    },
    getBoundariesFeatureCount() {
      return boundariesBridge.getGeoJson().features.length;
    },
    setMarinePreset(id: MarineReliefPresetId) {
      const next = marineShaderConfigFromPreset(id, marineShader);
      applyMarineShaderPatch(next);
      if (next.autoMode) void applyAutoMarineDepthRange(true);
    },
    setMarineShader(patch: Partial<MarineShaderConfig>) {
      return applyMarineShaderPatch(patch);
    },
    getMarineShader() {
      return { ...marineShader, customColors: [...marineShader.customColors] as [string, string, string] };
    },
    async runAutoMarineRange(force = true) {
      marineShader = { ...marineShader, preset: 'auto', autoMode: true };
      const res = await applyAutoMarineDepthRange(force);
      uiProfileHud?.syncMarineReadout();
      return res;
    },
    setMarineDepthUnit(unit: MarineDepthUnit) {
      setMarineDepthUnit(unit);
    },
    setMarineSoundingDensity(density: MarineSoundingDensity) {
      setMarineSoundingDensity(density);
    },
    getMarineSoundingDensity() {
      return marineSoundingDensity;
    },
    getOnlineOsmStarterState() {
      return {
        active: osmStarter.isActive(),
        hasOfflinePacks: osmStarter.hasOfflinePacks(),
        userAirGap: osmStarter.isUserAirGap(),
        attribution: osmStarter.getAttribution(),
        layerMounted: Boolean(map.getLayer(OSM_STARTER_LAYER_ID)),
      };
    },
    setOnlineOsmStarterEnabled(on: boolean) {
      return osmStarter.setEnabled(Boolean(on));
    },
    async setMarineUhdEnabled(on: boolean) {
      for (const e of catalogComposer?.getEntriesByKind('marine-s102-uhd') ?? []) {
        catalogComposer!.setLayerActive(e.id, on);
      }
      await syncComposedTerrain(true);
      applyMarineVisibility(getActiveMarineEntries().length > 0);
      uiProfileHud?.syncMarineReadout();
      await waitForIdle(map);
      const c = map.getCenter();
      return getActiveMarineUhdStatusAt(c.lng, c.lat, map.getZoom());
    },
    getMarineUhdStatus() {
      const c = map.getCenter();
      return getActiveMarineUhdStatusAt(c.lng, c.lat, map.getZoom());
    },
    getMaxPitch() {
      return map.getMaxPitch();
    },
    applyViewPreset(mode: DesktopViewMode) {
      return applyViewPreset(mode);
    },
    getViewMode() {
      return activeViewMode;
    },
    getMapState() {
      return getMapStateSnapshot();
    },
    reloadCatalog(opts?: { flyToLatest?: boolean; switchTo3d?: boolean; bbox?: [number, number, number, number] }) {
      return reloadCatalog(opts);
    },
    getAreaPickerState() {
      return areaPicker.getState();
    },
    setCoverageOutlinesVisible(on: boolean) {
      if (toggleCoverageOutlines) toggleCoverageOutlines.checked = Boolean(on);
      syncCoverageOutlines();
      syncMarineBasicControls();
      enforceLayerZOrder();
      if (hasMarineBathy() && marineShader.autoMode) {
        void applyAutoMarineDepthRange(true);
      }
    },
    enforceLayerZOrder() {
      enforceLayerZOrder();
    },
    setTopoContoursVisible(on: boolean) {
      applyTopoContoursVisible(on);
    },
    setCoordGridVisible(on: boolean) {
      applyCoordGridVisible(on);
    },
    getMountedMarineSources() {
      return Array.from(marineVectorMounts.values()).map((m) => ({
        entryId: m.entryId,
        sourceId: m.sourceId,
        prefix: m.prefix,
        layerIds: m.layerIds,
      }));
    },
  };

  // Compact "i" Map Data Attribution & Open Source Licenses dialog
  const btnAttribution = document.getElementById('btn-attribution');
  const attrModal = document.getElementById('attribution-modal');
  const btnAttrClose = document.getElementById('btn-attribution-close');
  const attrBody = document.getElementById('attribution-body');

  function renderAttributionContent(): void {
    if (!attrBody) return;
    const rows: Array<[string, string, string]> = [
      ['Elevation (Global 30m)', 'Copernicus', 'Copernicus DEM GLO-30: © DLR e.V. 2010–2014 & © Airbus Defence and Space GmbH 2014–2018 provided under COPERNICUS by the EU & ESA; all rights reserved.'],
      ['Elevation (US 10m & 1m LiDAR)', 'Public Domain', 'U.S. Geological Survey (USGS) 3DEP, NHD Hydrography, GNIS & PAD-US.'],
      ['Streets, OSM Trails & OpenSeaMap', 'ODbL 1.0', '© OpenStreetMap contributors (openstreetmap.org/copyright). Isolated in standalone ZIM packs.'],
      ['Federal Trails & Public Lands', 'Public Domain', 'USFS (NFST / MVUM), BLM (SMA / GTLF), NPS, USFWS, Natural Earth & state open-data portals.'],
      ['Overture Maps Places', 'CDLA-Permissive-2.0', '© Overture Maps Foundation (Foursquare Open Source Places, Apache-2.0).'],
      ['Canada Elevation & Gazetteer', 'OGL-Canada', 'Open Government Licence – Canada (NRCan HRDEM / CGNDB / ISED).'],
      ['Land Cover / RF Clutter', 'CC-BY 4.0', '© ESA WorldCover 2021 / modified Copernicus Sentinel data (2021).'],
      activeImageryStatus.loaded && activeImageryStatus.attribution
        ? [
            'Active Imagery Layer',
            activeImageryStatus.license ?? (activeImageryStatus.eoxTiles > 0 ? 'CC-BY-NC-SA 4.0' : 'Public Domain'),
            activeImageryStatus.attribution,
          ]
        : ['Optional Satellite Imagery', 'CC-BY-NC-SA 4.0 / PD', 'Sentinel-2 cloudless (s2maps.eu, EOX IT Services GmbH; Copernicus Sentinel 2023; NC-SA) · USGS ImageryOnly & USDA NAIP (Public Domain).'],
    ];
    const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const dataHtml = rows
      .map(([l, lic, c]) => `<li><strong>${esc(l)}</strong><span class="attr-tag">${esc(lic)}</span><br>${esc(c)}</li>`)
      .join('');
    attrBody.innerHTML =
      `<div class="attr-section-title">Map &amp; Telemetry Data Sources</div><ul class="attr-list">${dataHtml}</ul>` +
      `<div class="attr-section-title">Open Source Software &amp; Fonts</div><ul class="attr-list">` +
      `<li><strong>NoSignalMaps Viewer &amp; Mobile</strong><span class="attr-tag">Apache-2.0</span><br>© 2026 NoSignalMaps Contributors (<code>nosignalmaps.ui-profile.v1</code>).</li>` +
      `<li><strong>NoSignalMesh Node (Iroh / BLAKE3)</strong><span class="attr-tag">MIT OR Apache-2.0</span><br>Iroh QUIC + 16 KiB BLAKE3/BAO (Iroh, redb, axum, rustls, ring, UniFFI MPL-2.0).</li>` +
      `<li><strong>TerraZIM / MarineZIM Forge &amp; ATAK Plugin</strong><span class="attr-tag">GPL-3.0-or-later</span><br>python-libzim / java-libzim &amp; ATAK-CIV SDK.</li>` +
      `<li><strong>MapLibre GL JS &amp; maplibre-contour</strong><span class="attr-tag">BSD-3-Clause</span> · <strong>Capacitor</strong><span class="attr-tag">MIT</span> · <strong>Zstandard</strong><span class="attr-tag">BSD-3-Clause</span></li>` +
      `<li><strong>Fonts: Archivo, IBM Plex Sans, JetBrains Mono</strong><span class="attr-tag">SIL OFL 1.1</span><br>Omnibus-Type, IBM Corp. ("Plex"), JetBrains s.r.o.</li>` +
      `</ul><div class="attr-brand-note"><strong>Trademarks:</strong> NoSignalMaps, NoSignalMesh, NoSignalDrop — All Rights Reserved (TRADEMARKS.md).</div>`;
  }

  btnAttribution?.addEventListener('click', () => {
    renderAttributionContent();
    if (attrModal) attrModal.hidden = false;
  });
  btnAttrClose?.addEventListener('click', () => {
    if (attrModal) attrModal.hidden = true;
  });
  attrModal?.addEventListener('click', (ev) => {
    if (ev.target === attrModal) attrModal.hidden = true;
  });

  // Offline Custom UI Builder & Sharing Guide dialog
  const btnUiGuide = document.getElementById('btn-ui-profile-guide');
  const uiGuideModal = document.getElementById('ui-guide-modal');
  const btnUiGuideClose = document.getElementById('btn-ui-guide-close');
  btnUiGuide?.addEventListener('click', () => {
    if (uiGuideModal) uiGuideModal.hidden = false;
  });
  btnUiGuideClose?.addEventListener('click', () => {
    if (uiGuideModal) uiGuideModal.hidden = true;
  });
  uiGuideModal?.addEventListener('click', (ev) => {
    if (ev.target === uiGuideModal) uiGuideModal.hidden = true;
  });
  window.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape') return;
    if (uiGuideModal && !uiGuideModal.hidden) uiGuideModal.hidden = true;
    if (attrModal && !attrModal.hidden) attrModal.hidden = true;
    if (modal3dRequiresTerrain && !modal3dRequiresTerrain.hidden) modal3dRequiresTerrain.hidden = true;
  });

  const win = window as unknown as {
    __NOSIGNALMAPS_DEMO__: typeof demoApi;
    __TERRAZIM_DEMO__: typeof demoApi;
  };
  win.__NOSIGNALMAPS_DEMO__ = demoApi;
  win.__TERRAZIM_DEMO__ = demoApi;
}

void bootstrap();
