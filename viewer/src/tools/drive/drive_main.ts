/**
 * NoSignalMaps Drive — Standalone `< 2.0 MB` offline turn-by-turn navigation UI (`nosignal_ui_drive.zim`).
 *
 * Composes dynamically over immutable `--data-only` ZIM packs discovered by CatalogComposer:
 *   - openmapzim_world_base.zim (global z0-z6 basemap)
 *   - terrazim_*.zim / nosignal_terrain_*.zim (0.1 m Terrain-RGB -> 3D DEM + subtle shaded relief + route elevation)
 *   - nosignal_imagery_*.zim / terrazim_imagery_*.zim (1-tap Satellite overlay in 2D & 3D, auto-off in Red OLED)
 *   - nosignal_trails_*.zim / terrazim_trails_*.zim (USFS MVUM / OSM 4x4 trails overlay + hybrid 4x4 routing)
 *   - nosignal_streets_us_*.zim / streetzim_*.zim / osm-*.zim (multi-state OpenMapTiles vector roads & buildings)
 *   - nosignal_routing_us_*.zim / nosignal_routing_us_highways_*.zim (SZCI v3 multi-state border-stitching router)
 *   - nosignal_addresses_us_*.zim (CDLA-Permissive-2.0 Overture Maps Addresses)
 *   - Optional `/api/catalog/gazetteer.json` (auto-skips on 404 in standalone Kiwix mode)
 */

import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import './poi_tour_styles.css';
import type { FeatureCollection } from 'geojson';

import {
  buildTerrainDemUrl,
  buildTerrainReliefUrl,
  registerTerrainArchives,
  setReliefThemeMode,
  type TerrainProtocolOpts,
} from '../../protocol/terrain_relief_proto';
import { CatalogComposer, type CatalogLayerEntry } from '../catalog_composer';
import {
  attachOnlineOsmStarter,
  OSM_STARTER_LAYER_ID,
  type OnlineOsmStarterHandle,
} from '../osm_starter_basemap';
import { ImageryZimBridge } from '../imagery_bridge';
import { PoisZimBridge } from '../pois_bridge';
import type { TrailsGraphV1Json } from '../route_planner';
import { attachStreetZimVectorSource } from '../streetzim_bridge';
import { TrailsZimBridge } from '../trails_bridge';
import { DriveNavController, type DriveTheme, type DriveVehicleIcon } from './drive_ui';
import type { GeocoderArchiveSource, GeocodeResult } from './drive_geocoder';
import {
  attachDrivePoiTour,
  type DrivePoiTourController,
  type DriveTourWaypoint,
} from './poi_tour_panel';
import type { RoutingArchiveSource } from './szci_router';

interface SimpleGazEntry {
  n?: string;
  name?: string;
  s?: string;
  state?: string;
  lat: number;
  lon: number;
}

const THEME_BG: Record<DriveTheme, string> = {
  day: '#e2e8f0',
  'dim-night': '#0b1220',
  'red-light': '#000000',
};

const DRIVE_DEM_SOURCE_ID = 'drive-dem';
const DRIVE_RELIEF_SOURCE_ID = 'drive-relief';
const DRIVE_RELIEF_LAYER_ID = 'drive-relief-layer';
const DRIVE_IMAGERY_SOURCE_ID = 'drive-imagery';
const DRIVE_IMAGERY_LAYER_ID = 'drive-imagery-layer';
const DRIVE_TRAILS_SOURCE_ID = 'drive-trails';

const DRIVE_TRAIL_LAYER_IDS = [
  'trails-fireroad-casing',
  'trails-fireroad',
  'trails-fireroad-closed',
  'trails-path-casing',
  'trails-path',
] as const;

const DRIVE_TERRAIN_EXAGGERATION = 1.35;
const DRIVE_IMAGERY_OPACITY = 0.78;

function resolveStreetTileTemplate(entry: CatalogLayerEntry): string {
  const base = entry.contentBase.endsWith('/') ? entry.contentBase : `${entry.contentBase}/`;
  const raw =
    entry.sources?.streets ??
    entry.sources?.vector ??
    entry.sources?.openmaptiles ??
    'tiles/{z}/{x}/{y}.pbf';
  return new URL(raw, base).href
    .replace(/%7Bz%7D/gi, '{z}')
    .replace(/%7Bx%7D/gi, '{x}')
    .replace(/%7By%7D/gi, '{y}');
}

function createLazyCatalogGazetteerSearcher(baseHref: string) {
  let cache: SimpleGazEntry[] | null = null;
  let failed = false;

  return async (query: string, limit: number): Promise<GeocodeResult[]> => {
    if (failed) return [];
    if (!cache) {
      try {
        const u = new URL('/api/catalog/gazetteer.json', baseHref);
        if (u.origin !== window.location.origin) {
          failed = true;
          return [];
        }
        const r = await fetch(u.href);
        if (!r.ok) {
          failed = true;
          return [];
        }
        const raw = await r.json();
        cache = Array.isArray(raw) ? raw : Array.isArray(raw?.entries) ? raw.entries : [];
      } catch {
        failed = true;
        return [];
      }
    }
    const q = query.trim().toLowerCase();
    if (!q || !cache) return [];
    const out: GeocodeResult[] = [];
    for (const item of cache) {
      const name = String(item.n ?? item.name ?? '').trim();
      if (!name) continue;
      const st = String(item.s ?? item.state ?? '').trim();
      const hay = `${name} ${st}`.toLowerCase();
      if (!hay.includes(q)) continue;
      out.push({
        id: `gaz:${name}:${item.lat}:${item.lon}`,
        label: st ? `${name}, ${st}` : name,
        subtitle: 'US Place',
        lat: Number(item.lat),
        lon: Number(item.lon),
        kind: 'place',
        score: name.toLowerCase().startsWith(q) ? 88 : 62,
        sourceId: 'gazetteer',
      });
      if (out.length >= limit) break;
    }
    return out;
  };
}

/**
 * Enforces strict Drive z-order:
 *   drive-bg -> drive-basemap-layer -> drive-relief-layer -> drive-imagery-layer (and addenda/uhd)
 *   -> streetzim-*-water/waterway -> trails-* -> streetzim-*-roads-casing/roads
 *   -> streetzim-*-buildings -> ns-drive-route-* (paved + offroad)
 *   -> streetzim-*-road-labels -> ns-drive-wp-*
 */
function enforceDriveZOrder(map: maplibregl.Map): void {
  const styleLayers = map.getStyle()?.layers ?? [];
  if (styleLayers.length === 0) return;

  const ids = styleLayers.map((l) => l.id);
  const exists = (id: string) => Boolean(map.getLayer(id));

  const imageryIds = ids.filter(
    (id) => id === DRIVE_IMAGERY_LAYER_ID || id.startsWith(`${DRIVE_IMAGERY_LAYER_ID}-`),
  );
  const waterIds = ids.filter(
    (id) => id.startsWith('streetzim-') && (id.endsWith('-water') || id.endsWith('-waterway')),
  );
  const trailIds = DRIVE_TRAIL_LAYER_IDS.filter((id) => exists(id));
  const roadCasingIds = ids.filter((id) => id.startsWith('streetzim-') && id.endsWith('-roads-casing'));
  const roadIds = ids.filter((id) => id.startsWith('streetzim-') && id.endsWith('-roads'));
  const buildingIds = ids.filter((id) => id.startsWith('streetzim-') && id.endsWith('-buildings'));
  const routeLineIds = [
    'ns-drive-route-casing',
    'ns-drive-route-line',
    'ns-drive-route-offroad-casing',
    'ns-drive-route-offroad-line',
  ].filter((id) => exists(id));
  const roadLabelIds = ids.filter((id) => id.startsWith('streetzim-') && id.endsWith('-road-labels'));
  const wpIds = ['ns-drive-wp-circle', 'ns-drive-wp-label'].filter((id) => exists(id));
  const tourIds = ids.filter((id) => id.startsWith('ns-drive-tour-'));
  const poiIds = ids.filter((id) => id.startsWith('ns-drive-pois-'));

  const ordered: string[] = [
    ...(exists('drive-bg') ? ['drive-bg'] : []),
    ...(exists('drive-basemap-layer') ? ['drive-basemap-layer'] : []),
    ...(exists(OSM_STARTER_LAYER_ID) ? [OSM_STARTER_LAYER_ID] : []),
    ...(exists(DRIVE_RELIEF_LAYER_ID) ? [DRIVE_RELIEF_LAYER_ID] : []),
    ...imageryIds,
    ...waterIds,
    ...trailIds,
    ...roadCasingIds,
    ...roadIds,
    ...buildingIds,
    ...routeLineIds,
    ...roadLabelIds,
    ...wpIds,
    ...tourIds,
    ...poiIds,
  ];

  for (const id of ordered) {
    try {
      map.moveLayer(id);
    } catch {
      // ignore if layer disappeared mid-style update
    }
  }
}

function applyMapThemePaint(
  map: maplibregl.Map,
  theme: DriveTheme,
  satelliteVisible: boolean,
): void {
  if (map.getLayer('drive-bg')) {
    map.setPaintProperty('drive-bg', 'background-color', THEME_BG[theme]);
  }
  if (map.getLayer('drive-basemap-layer')) {
    map.setLayoutProperty(
      'drive-basemap-layer',
      'visibility',
      theme === 'red-light' ? 'none' : 'visible',
    );
    map.setPaintProperty('drive-basemap-layer', 'raster-opacity', theme === 'dim-night' ? 0.55 : 0.88);
  }
  if (map.getLayer(DRIVE_RELIEF_LAYER_ID)) {
    map.setPaintProperty(
      DRIVE_RELIEF_LAYER_ID,
      'raster-opacity',
      theme === 'red-light' ? 0.42 : theme === 'dim-night' ? 0.54 : 0.62,
    );
  }

  const layers = map.getStyle()?.layers ?? [];
  const roadColor =
    theme === 'red-light'
      ? '#7f1d1d'
      : satelliteVisible
        ? '#f8fafc'
        : theme === 'day'
          ? '#ffffff'
          : '#334155';
  const casingColor =
    theme === 'red-light'
      ? '#2b0505'
      : satelliteVisible
        ? '#020617'
        : theme === 'day'
          ? '#64748b'
          : '#0f172a';
  const waterColor = theme === 'day' ? '#bae6fd' : theme === 'dim-night' ? '#0f2942' : '#1a0404';
  const buildingColor = theme === 'day' ? '#cbd5e1' : theme === 'dim-night' ? '#1e293b' : '#220505';
  const buildingOpacity = theme === 'red-light' ? 0.65 : satelliteVisible ? 0.68 : 0.78;
  const labelColor =
    theme === 'red-light'
      ? '#fca5a5'
      : satelliteVisible || theme === 'dim-night'
        ? '#f8fafc'
        : '#0f172a';
  const haloColor =
    theme === 'red-light'
      ? '#000000'
      : satelliteVisible
        ? 'rgba(2, 6, 23, 0.92)'
        : theme === 'day'
          ? 'rgba(255,255,255,0.92)'
          : 'rgba(11,18,32,0.92)';

  for (const lyr of layers) {
    if (lyr.id.startsWith('streetzim-') && lyr.id.endsWith('-roads')) {
      map.setPaintProperty(lyr.id, 'line-color', roadColor);
    } else if (lyr.id.startsWith('streetzim-') && lyr.id.endsWith('-roads-casing')) {
      map.setPaintProperty(lyr.id, 'line-color', casingColor);
    } else if (lyr.id.startsWith('streetzim-') && lyr.id.endsWith('-water')) {
      map.setPaintProperty(lyr.id, 'fill-color', waterColor);
      map.setPaintProperty(lyr.id, 'fill-opacity', satelliteVisible ? 0.22 : 0.45);
    } else if (lyr.id.startsWith('streetzim-') && lyr.id.endsWith('-buildings')) {
      map.setPaintProperty(lyr.id, 'fill-extrusion-color', buildingColor);
      map.setPaintProperty(lyr.id, 'fill-extrusion-opacity', buildingOpacity);
    } else if (lyr.id.startsWith('streetzim-') && lyr.id.endsWith('-road-labels')) {
      map.setPaintProperty(lyr.id, 'text-color', labelColor);
      map.setPaintProperty(lyr.id, 'text-halo-color', haloColor);
    }
  }

  // Trails overlay styling (amber/orange dashed 4x4 trails, red closed MVUM roads, OLED-safe red-light)
  const trailCasing = theme === 'red-light' ? '#000000' : '#1c1208';
  const fireroadColor: maplibregl.ExpressionSpecification =
    theme === 'red-light'
      ? ['case', ['==', ['get', 'level1_closed'], true], '#991b1b', '#ef4444']
      : [
          'case',
          ['==', ['get', 'level1_closed'], true],
          '#ef4444',
          ['==', ['get', 'out_of_season'], true],
          '#f97316',
          theme === 'dim-night' ? '#fbbf24' : '#f59e0b',
        ];
  const pathColor: maplibregl.ExpressionSpecification =
    theme === 'red-light'
      ? ['case', ['==', ['get', 'level1_closed'], true], '#991b1b', '#f87171']
      : [
          'case',
          ['==', ['get', 'level1_closed'], true],
          '#ef4444',
          theme === 'dim-night' ? '#fb923c' : '#ea580c',
        ];

  if (map.getLayer('trails-fireroad-casing')) {
    map.setPaintProperty('trails-fireroad-casing', 'line-color', trailCasing);
  }
  if (map.getLayer('trails-fireroad')) {
    map.setPaintProperty('trails-fireroad', 'line-color', fireroadColor);
  }
  if (map.getLayer('trails-path-casing')) {
    map.setPaintProperty('trails-path-casing', 'line-color', trailCasing);
  }
  if (map.getLayer('trails-path')) {
    map.setPaintProperty('trails-path', 'line-color', pathColor);
  }
}

async function bootDriveApp(): Promise<void> {
  const baseHref = new URL('.', window.location.href).href;
  maplibregl.setWorkerUrl(new URL('./assets/maplibre-gl-worker.mjs', window.location.href).href);
  const map = new maplibregl.Map({
    container: 'drive-map',
    style: {
      version: 8,
      sources: {},
      layers: [
        {
          id: 'drive-bg',
          type: 'background',
          paint: { 'background-color': THEME_BG.day },
        },
      ],
    },
    center: [-111.891, 40.7608],
    zoom: 11,
    maxPitch: 58,
    pixelRatio: Math.min(window.devicePixelRatio || 1, 2.0),
    attributionControl: false,
  });

  map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'bottom-right');

  let currentTheme: DriveTheme = 'day';
  let terrainLoaded = false;
  let terrain3dDesired = true;
  let reliefVersion = 1;
  let imageryLoaded = false;
  let imageryLayerIds: string[] = [];
  let satelliteVisible = false;
  let trailsLoaded = false;
  let trailsVisible = true;
  let trailsFeatureCount = 0;
  let streetsCount = 0;
  let routingCount = 0;
  let addressCount = 0;
  let poiTour: DrivePoiTourController | null = null;

  const refreshReliefTilesForTheme = (): void => {
    setReliefThemeMode(currentTheme);
    if (!terrainLoaded) return;
    const src = map.getSource(DRIVE_RELIEF_SOURCE_ID) as
      | (maplibregl.RasterTileSource & { setTiles?: (tiles: string[]) => void })
      | undefined;
    if (src && typeof src.setTiles === 'function') {
      reliefVersion += 1;
      src.setTiles([
        buildTerrainReliefUrl({
          mode: 'topo_sun',
          compareTier: '1m',
          sunAzimuthDeg: 315,
          sunElevationDeg: 38,
          exaggeration: 1.6,
          multiDir: true,
          minElevM: 0,
          maxElevM: 4200,
          version: reliefVersion,
          castShadows: false,
          themeMode: currentTheme,
        }),
      ]);
    }
  };

  const syncReliefAndImageryVisibility = (): void => {
    const showSat = imageryLoaded && satelliteVisible && currentTheme !== 'red-light';
    const showRelief = terrainLoaded && !showSat;

    if (map.getLayer(DRIVE_RELIEF_LAYER_ID)) {
      map.setLayoutProperty(DRIVE_RELIEF_LAYER_ID, 'visibility', showRelief ? 'visible' : 'none');
    }
    for (const lid of imageryLayerIds) {
      if (map.getLayer(lid)) {
        map.setLayoutProperty(lid, 'visibility', showSat ? 'visible' : 'none');
      }
    }
    applyMapThemePaint(map, currentTheme, showSat);
  };

  const applyTerrain3d = (enabled: boolean): void => {
    terrain3dDesired = Boolean(enabled);
    if (terrain3dDesired && terrainLoaded && map.getSource(DRIVE_DEM_SOURCE_ID)) {
      try {
        map.setTerrain({ source: DRIVE_DEM_SOURCE_ID, exaggeration: DRIVE_TERRAIN_EXAGGERATION });
      } catch {
        // ignore if terrain not yet ready
      }
    } else {
      try {
        map.setTerrain(null);
      } catch {
        // ignore
      }
    }

    const layers = map.getStyle()?.layers ?? [];
    for (const lyr of layers) {
      if (lyr.id.endsWith('-buildings')) {
        map.setLayoutProperty(lyr.id, 'visibility', terrain3dDesired ? 'visible' : 'none');
      }
    }
    if (!terrain3dDesired) {
      try {
        map.setPitch(0);
      } catch {
        // ignore
      }
    }
  };

  const applyTrailsVisibility = (visible: boolean): void => {
    trailsVisible = Boolean(visible);
    const vis = trailsLoaded && trailsVisible ? 'visible' : 'none';
    for (const lid of DRIVE_TRAIL_LAYER_IDS) {
      if (map.getLayer(lid)) {
        map.setLayoutProperty(lid, 'visibility', vis);
      }
    }
  };

  const drive = new DriveNavController(map, {
    initialTheme: 'day',
    initialUnits: 'imperial',
    glovedMode: true,
    externalSearchers: [createLazyCatalogGazetteerSearcher(baseHref)],
    onThemeChange: (next) => {
      currentTheme = next;
      document.body.setAttribute('data-theme', next);
      if (next === 'red-light' && satelliteVisible) {
        satelliteVisible = false;
        drive.setSatelliteEnabled(false, false);
      }
      poiTour?.setTheme(next);
      refreshReliefTilesForTheme();
      syncReliefAndImageryVisibility();
    },
    onSatelliteToggle: (enabled) => {
      if (!imageryLoaded) {
        satelliteVisible = false;
        return;
      }
      if (currentTheme === 'red-light' && enabled) {
        satelliteVisible = false;
        drive.setSatelliteEnabled(false, false);
        syncReliefAndImageryVisibility();
        return;
      }
      satelliteVisible = Boolean(enabled);
      syncReliefAndImageryVisibility();
    },
    onView3dChange: (enabled) => {
      applyTerrain3d(enabled);
    },
    onLayersSynced: () => {
      enforceDriveZOrder(map);
    },
    onGpsUpdate: (lat, lon, speedMps) => {
      void poiTour?.onGpsFix(lat, lon, speedMps ?? 0);
    },
  });

  const tourLooksOffroad = (waypoints: ReadonlyArray<DriveTourWaypoint>): boolean =>
    waypoints.some(
      (w) =>
        w.category === 'trailheads' ||
        /\b(4x4|trailhead|pass|basin|camp bird|mine|mvum|ohv)\b/i.test(
          `${w.name} ${w.description ?? ''}`,
        ),
    );

  const poisBridge = new PoisZimBridge(baseHref);

  const setSatellite = (enabled: boolean): boolean => {
    if (!imageryLoaded) {
      satelliteVisible = false;
      drive.setSatelliteEnabled(false, false);
      syncReliefAndImageryVisibility();
      return false;
    }
    const effective = Boolean(enabled) && currentTheme !== 'red-light';
    satelliteVisible = effective;
    drive.setSatelliteEnabled(effective, false);
    syncReliefAndImageryVisibility();
    return satelliteVisible;
  };

  const setTerrain3d = (enabled: boolean): boolean => {
    drive.setView3d(Boolean(enabled));
    return terrain3dDesired && terrainLoaded && Boolean(map.getTerrain());
  };

  const setTrailsVisible = (visible: boolean): boolean => {
    applyTrailsVisibility(visible);
    return trailsLoaded && trailsVisible;
  };

  const getLayerStatus = () => {
    const layers = map.getStyle()?.layers ?? [];
    const showSat = imageryLoaded && satelliteVisible && currentTheme !== 'red-light';
    const poiStatus = poiTour?.getStatus();
    return {
      terrainLoaded,
      terrain3dActive: Boolean(map.getTerrain()),
      reliefVisible: terrainLoaded && !showSat,
      imageryLoaded,
      satelliteVisible: showSat,
      trailsLoaded,
      trailsVisible: trailsLoaded && trailsVisible,
      trailsFeatureCount,
      streetsCount,
      routingCount,
      addressCount,
      poisLoaded: Boolean(poiStatus && poiStatus.poiCount > 0),
      poisVisible: Boolean(poiStatus?.poisVisible),
      poiCount: poiStatus?.poiCount ?? 0,
      wikiPacks: poiStatus?.wikiPacks ?? 0,
      theme: currentTheme,
      view3d: terrain3dDesired,
      layerOrder: layers.map((l) => l.id),
    };
  };

  const composer = new CatalogComposer(baseHref);
  let osmStarter: OnlineOsmStarterHandle | null = null;

  const attachCatalog = async () => {
    const entries = await composer.discover();
    const unionBounds = new maplibregl.LngLatBounds();
    let hasPrimaryBounds = false;
    const fallbackBounds = new maplibregl.LngLatBounds();
    let hasFallbackBounds = false;

    const extendBounds = (b: [number, number, number, number] | undefined, primary: boolean) => {
      if (!b || b.length !== 4) return;
      if (primary) {
        unionBounds.extend([b[0], b[1]]);
        unionBounds.extend([b[2], b[3]]);
        hasPrimaryBounds = true;
      } else {
        fallbackBounds.extend([b[0], b[1]]);
        fallbackBounds.extend([b[2], b[3]]);
        hasFallbackBounds = true;
      }
    };

    // 1. Mount global basemap at bottom of stack if available
    const basemap = entries.find((e) => e.layerKind === 'basemap');
    if (basemap && !map.getSource('drive-basemap')) {
      const base = basemap.contentBase.endsWith('/') ? basemap.contentBase : `${basemap.contentBase}/`;
      const tileRel = basemap.sources?.basemap ?? basemap.sources?.relief ?? 'tiles/basemap/{z}/{x}/{y}.webp';
      const tmpl = new URL(tileRel, base).href
        .replace(/%7Bz%7D/gi, '{z}')
        .replace(/%7Bx%7D/gi, '{x}')
        .replace(/%7By%7D/gi, '{y}');
      map.addSource('drive-basemap', {
        type: 'raster',
        tiles: [tmpl],
        tileSize: 256,
        minzoom: basemap.minZoom ?? 0,
        maxzoom: basemap.maxZoom ?? 6,
      });
      map.addLayer({
        id: 'drive-basemap-layer',
        type: 'raster',
        source: 'drive-basemap',
        paint: { 'raster-opacity': 0.88, 'raster-fade-duration': 0 },
      });
    }

    // 2. Discover & mount TerraZIM 3D DEM + subtle shaded relief
    const terrainEntries = entries.filter((e) => e.layerKind === 'terrazim' && e.bounds);
    if (terrainEntries.length > 0) {
      const terrainOpts: TerrainProtocolOpts[] = terrainEntries.map((e) => ({
        baseUrl: new URL(e.contentBase, baseHref).href,
        bounds: e.bounds!,
        lidarUrl: e.sources?.terrainLidar ?? e.sources?.lidar ?? 'tiles/terrain-lidar/{z}/{x}/{y}.webp',
        compare30mUrl: e.sources?.terrain30m ?? 'tiles/terrain-30m-compare/{z}/{x}/{y}.webp',
        baseTerrainUrl: e.sources?.terrainBase ?? e.sources?.baseTerrain ?? 'tiles/terrain-base/{z}/{x}/{y}.webp',
        lidarMinZoom: e.lidarMinZoom ?? 14,
        lidarMaxZoom: e.lidarMaxZoom ?? 15,
        uhdBounds: e.uhdBounds,
        uhdBoxes: e.uhdBoxes,
        uhdCoverageBoxes: e.uhdCoverageBoxes,
        uhdLidarMaxZoom: e.uhdLidarMaxZoom,
        layerKind: e.layerType === 'terrain-uhd' || e.tier === 'terrain-uhd' ? 'terrain-uhd' : e.layerKind,
        baseMaxZoom: e.baseMaxZoom ?? 13,
        minZoom: e.minZoom ?? 8,
      }));
      registerTerrainArchives(terrainOpts);
      setReliefThemeMode(currentTheme);

      const minDemZoom = Math.min(...terrainOpts.map((t) => t.minZoom ?? 8));
      const maxDemZoom = Math.max(
        ...terrainOpts.map((t) =>
          Math.max(t.uhdLidarMaxZoom ?? 0, t.lidarMaxZoom ?? 13, t.baseMaxZoom ?? 13),
        ),
      );
      const tBounds = new maplibregl.LngLatBounds();
      for (const te of terrainEntries) {
        extendBounds(te.bounds, false);
        if (te.bounds) {
          tBounds.extend([te.bounds[0], te.bounds[1]]);
          tBounds.extend([te.bounds[2], te.bounds[3]]);
        }
      }
      const demBounds: [number, number, number, number] | undefined = !tBounds.isEmpty()
        ? [tBounds.getWest(), tBounds.getSouth(), tBounds.getEast(), tBounds.getNorth()]
        : undefined;

      if (!map.getSource(DRIVE_DEM_SOURCE_ID)) {
        map.addSource(DRIVE_DEM_SOURCE_ID, {
          type: 'raster-dem',
          tiles: [buildTerrainDemUrl('1m', 1)],
          tileSize: 256,
          encoding: 'mapbox',
          ...(demBounds ? { bounds: demBounds } : {}),
          minzoom: Math.max(0, minDemZoom),
          maxzoom: Math.min(15, Math.max(minDemZoom, maxDemZoom)),
        });
      }

      if (!map.getSource(DRIVE_RELIEF_SOURCE_ID)) {
        map.addSource(DRIVE_RELIEF_SOURCE_ID, {
          type: 'raster',
          tiles: [
            buildTerrainReliefUrl({
              mode: 'topo_sun',
              compareTier: '1m',
              sunAzimuthDeg: 315,
              sunElevationDeg: 38,
              exaggeration: 1.6,
              multiDir: true,
              minElevM: 0,
              maxElevM: 4200,
              version: reliefVersion,
              castShadows: false,
              themeMode: currentTheme,
            }),
          ],
          tileSize: 256,
          ...(demBounds ? { bounds: demBounds } : {}),
          minzoom: Math.max(6, minDemZoom),
          maxzoom: Math.min(16, Math.max(minDemZoom, maxDemZoom)),
        });
      }

      if (!map.getLayer(DRIVE_RELIEF_LAYER_ID)) {
        map.addLayer({
          id: DRIVE_RELIEF_LAYER_ID,
          type: 'raster',
          source: DRIVE_RELIEF_SOURCE_ID,
          layout: { visibility: 'visible' },
          paint: { 'raster-opacity': 0.62, 'raster-fade-duration': 0 },
        });
      }

      terrainLoaded = true;
    }

    // 3. Discover & mount ImageryZIM Satellite Overlay (1-tap Sat toggle)
    const imageryEntries = composer.getEntriesByKind('imagery');
    if (imageryEntries.length > 0) {
      const primaryImg =
        imageryEntries.find((e) => !e.addendumOf && !e.id.includes('slice')) ??
        imageryEntries.find((e) => !e.addendumOf) ??
        imageryEntries[0];
      const addendumUrls = imageryEntries
        .filter((e) => e.id !== primaryImg.id && Boolean(e.addendumOf))
        .map((e) => e.mapConfigUrl);

      const imageryBridge = new ImageryZimBridge(baseHref);
      const imgStatus = await imageryBridge.init({
        region: primaryImg.region,
        siblingConfigUrl: primaryImg.mapConfigUrl,
        addendumConfigUrls: addendumUrls,
        skipSpeculativeProbes: true,
      });

      if (imgStatus.loaded && imgStatus.tileTemplate) {
        const minUhdZ =
          imgStatus.uhdLayers.length > 0
            ? Math.min(...imgStatus.uhdLayers.map((u) => u.zoom))
            : null;
        const baseMaxZ =
          minUhdZ !== null
            ? Math.min(imgStatus.maxZoom, Math.max(12, minUhdZ - 1))
            : Math.min(15, imgStatus.maxZoom);

        if (!map.getSource(DRIVE_IMAGERY_SOURCE_ID)) {
          map.addSource(DRIVE_IMAGERY_SOURCE_ID, {
            type: 'raster',
            tiles: [imgStatus.tileTemplate],
            tileSize: 256,
            ...(imgStatus.bounds ? { bounds: imgStatus.bounds } : {}),
            minzoom: imgStatus.minZoom,
            maxzoom: baseMaxZ,
          });
        }
        if (!map.getLayer(DRIVE_IMAGERY_LAYER_ID)) {
          map.addLayer({
            id: DRIVE_IMAGERY_LAYER_ID,
            type: 'raster',
            source: DRIVE_IMAGERY_SOURCE_ID,
            layout: { visibility: 'none' },
            paint: { 'raster-opacity': DRIVE_IMAGERY_OPACITY, 'raster-fade-duration': 0 },
          });
        }
        imageryLayerIds = [DRIVE_IMAGERY_LAYER_ID];

        for (const uhd of imgStatus.uhdLayers) {
          const srcId = `${DRIVE_IMAGERY_SOURCE_ID}-uhd-z${uhd.zoom}`;
          const lyrId = `${DRIVE_IMAGERY_LAYER_ID}-uhd-z${uhd.zoom}`;
          if (!map.getSource(srcId)) {
            map.addSource(srcId, {
              type: 'raster',
              tiles: [imgStatus.tileTemplate],
              tileSize: 256,
              bounds: uhd.bounds,
              minzoom: uhd.zoom,
              maxzoom: uhd.zoom,
            });
          }
          if (!map.getLayer(lyrId)) {
            map.addLayer({
              id: lyrId,
              type: 'raster',
              source: srcId,
              layout: { visibility: 'none' },
              paint: { 'raster-opacity': DRIVE_IMAGERY_OPACITY, 'raster-fade-duration': 0 },
            });
          }
          imageryLayerIds.push(lyrId);
        }

        for (const add of imgStatus.addendumLayers ?? []) {
          const srcId = `${DRIVE_IMAGERY_SOURCE_ID}-add-${add.addendumSeq}`;
          const lyrId = `${DRIVE_IMAGERY_LAYER_ID}-add-${add.addendumSeq}`;
          if (!map.getSource(srcId)) {
            map.addSource(srcId, {
              type: 'raster',
              tiles: [add.tileTemplate],
              tileSize: 256,
              ...(add.bounds ? { bounds: add.bounds } : {}),
              minzoom: add.minZoom,
              maxzoom: add.maxZoom,
            });
          }
          if (!map.getLayer(lyrId)) {
            map.addLayer({
              id: lyrId,
              type: 'raster',
              source: srcId,
              layout: { visibility: 'none' },
              paint: { 'raster-opacity': DRIVE_IMAGERY_OPACITY, 'raster-fade-duration': 0 },
            });
          }
          imageryLayerIds.push(lyrId);
        }

        imageryLoaded = true;
        extendBounds(imgStatus.bounds ?? primaryImg.bounds, false);
      }
    }
    drive.setSatelliteAvailable(imageryLoaded);

    // 4. Discover & mount USFS MVUM / OSM Trails Overlay + feed 4x4 Overland Router
    const trailEntries = composer.getEntriesByKind('trails');
    const mergedTrailFeatures: FeatureCollection['features'] = [];
    let primaryTrailsGraph: TrailsGraphV1Json | null = null;
    for (const te of trailEntries) {
      try {
        const tb = new TrailsZimBridge(baseHref);
        const st = await tb.init({
          region: te.region,
          siblingConfigUrl: te.mapConfigUrl,
          skipSpeculativeProbes: true,
        });
        if (st.loaded) {
          mergedTrailFeatures.push(...tb.getGeoJson().features);
          if (!primaryTrailsGraph && trailEntries.length === 1) {
            primaryTrailsGraph = tb.getGraph();
          }
          extendBounds(te.bounds, false);
        }
      } catch {
        // Optional offline trails pack
      }
    }

    if (mergedTrailFeatures.length > 0) {
      const trailsFc: FeatureCollection = {
        type: 'FeatureCollection',
        features: mergedTrailFeatures,
      };
      if (!map.getSource(DRIVE_TRAILS_SOURCE_ID)) {
        map.addSource(DRIVE_TRAILS_SOURCE_ID, {
          type: 'geojson',
          data: trailsFc,
        });
      } else {
        (map.getSource(DRIVE_TRAILS_SOURCE_ID) as maplibregl.GeoJSONSource).setData(trailsFc);
      }

      if (!map.getLayer('trails-fireroad-casing')) {
        map.addLayer({
          id: 'trails-fireroad-casing',
          type: 'line',
          source: DRIVE_TRAILS_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'fire_road'],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#1c1208',
            'line-width': ['interpolate', ['linear'], ['zoom'], 9, 2.2, 13, 4.0, 16, 5.8],
            'line-opacity': 0.8,
          },
        });
      }
      if (!map.getLayer('trails-fireroad')) {
        map.addLayer({
          id: 'trails-fireroad',
          type: 'line',
          source: DRIVE_TRAILS_SOURCE_ID,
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
            'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.3, 13, 2.6, 16, 3.8],
            'line-dasharray': [4, 2],
            'line-opacity': 0.94,
          },
        });
      }
      if (!map.getLayer('trails-fireroad-closed')) {
        map.addLayer({
          id: 'trails-fireroad-closed',
          type: 'line',
          source: DRIVE_TRAILS_SOURCE_ID,
          filter: [
            'all',
            ['==', ['get', 'kind'], 'fire_road'],
            ['any', ['==', ['get', 'level1_closed'], true], ['==', ['get', 'out_of_season'], true]],
          ],
          layout: { 'line-cap': 'butt', 'line-join': 'round' },
          paint: {
            'line-color': ['case', ['==', ['get', 'level1_closed'], true], '#b91c1c', '#fbbf24'],
            'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.5, 13, 2.8, 16, 4.0],
            'line-dasharray': [1.2, 2],
            'line-opacity': 0.96,
          },
        });
      }
      if (!map.getLayer('trails-path-casing')) {
        map.addLayer({
          id: 'trails-path-casing',
          type: 'line',
          source: DRIVE_TRAILS_SOURCE_ID,
          filter: ['in', ['get', 'kind'], ['literal', ['trail', 'hiking_trail']]],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': '#1c1208',
            'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.8, 13, 3.2, 16, 4.6],
            'line-opacity': 0.72,
          },
        });
      }
      if (!map.getLayer('trails-path')) {
        map.addLayer({
          id: 'trails-path',
          type: 'line',
          source: DRIVE_TRAILS_SOURCE_ID,
          filter: ['in', ['get', 'kind'], ['literal', ['trail', 'hiking_trail']]],
          layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: {
            'line-color': [
              'case',
              ['==', ['get', 'level1_closed'], true],
              '#ef4444',
              '#ea580c',
            ],
            'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.0, 13, 2.1, 16, 3.0],
            'line-dasharray': [2.5, 2],
            'line-opacity': 0.92,
          },
        });
      }

      trailsLoaded = true;
      trailsFeatureCount = mergedTrailFeatures.length;
      drive.configureTrails(trailsFc, primaryTrailsGraph);
      applyTrailsVisibility(trailsVisible);
    }

    // 5. Mount all state/regional StreetZIM (and upstream osm-* vector+routing) sources simultaneously
    const streets = entries.filter(
      (e) =>
        e.layerKind === 'streetzim' ||
        Boolean(e.sources?.streets || e.sources?.vector || e.sources?.openmaptiles) ||
        /^osm[-_]/i.test(e.id),
    );
    streetsCount = streets.length;

    for (const st of streets) {
      const tmpl = resolveStreetTileTemplate(st);
      attachStreetZimVectorSource(map, tmpl, {
        sourceId: `streetzim-${st.id}`,
        layerPrefix: `streetzim-${st.id}`,
        minzoom: st.minZoom ?? 0,
        maxzoom: st.maxZoom ?? 14,
        bounds: st.bounds,
        visible: true,
      });
      extendBounds(st.bounds, true);
    }

    // 6. Configure SZCI v3 Routing & Offline Address/Street Geocoders
    const routingEntries = composer.getRoutingEntries();
    const addressEntries = composer.getAddressEntries();
    routingCount = routingEntries.length;
    addressCount = addressEntries.length;

    const routingSources: RoutingArchiveSource[] = routingEntries.map((r) => ({
      id: r.id,
      title: r.title,
      contentBase: r.contentBase,
      region: r.region,
      bounds: r.bounds,
      routingModes: r.routingModes,
      arterialBackbone: Boolean(r.mapConfig?.arterialBackbone),
    }));

    const geocoderSources: GeocoderArchiveSource[] = [
      ...addressEntries.map((a) => ({
        id: a.id,
        title: a.title,
        contentBase: a.contentBase,
        kind: 'addresses' as const,
        region: a.region,
        stateAbbr: typeof a.mapConfig?.stateAbbr === 'string' ? a.mapConfig.stateAbbr : undefined,
        bounds: a.bounds,
      })),
      ...routingEntries.map((r) => ({
        id: r.id,
        title: r.title,
        contentBase: r.contentBase,
        kind: 'routing' as const,
        region: r.region,
        bounds: r.bounds,
      })),
    ];

    for (const r of routingEntries) {
      extendBounds(r.bounds, true);
    }

    // 7. Mount offline POIs (nosignal_pois_core_* + nosignal_pois_osm_*) & Wikivoyage/Wikipedia Guide
    const poiEntries = composer.getEntriesByKind('pois');
    if (poiEntries.length > 0) {
      await poisBridge.init(poiEntries.map((p) => p.mapConfigUrl));
    }
    poiTour = attachDrivePoiTour({
      map,
      container: document.body,
      poisBridge,
      baseUrl: baseHref,
      theme: currentTheme,
      initialVisible: false,
      onRouteHere: (wp) => {
        if (trailsLoaded && tourLooksOffroad([wp]) && drive.getTravelMode() === 'drive') {
          drive.setTravelMode('overland', false);
        }
        drive.setDestinationWaypoint(
          {
            lon: wp.lon,
            lat: wp.lat,
            label: wp.name,
            subtitle: wp.category,
          },
          true,
        );
        poiTour?.closePane();
      },
      onAddTourStop: (wp) => {
        drive.addStopWaypoint(
          {
            lon: wp.lon,
            lat: wp.lat,
            label: wp.name,
            subtitle: wp.category,
          },
          false,
        );
      },
      onStartTour: (waypoints) => {
        if (waypoints.length === 0) return;
        if (trailsLoaded && tourLooksOffroad(waypoints)) {
          drive.setTravelMode('overland', false);
        } else if (drive.getTravelMode() !== 'overland' && drive.getTravelMode() !== 'drive') {
          drive.setTravelMode('drive', false);
        }
        drive.setWaypoints(
          waypoints.map((wp) => ({
            lon: wp.lon,
            lat: wp.lat,
            label: wp.name,
            subtitle: wp.category,
          })),
          true,
        );
        poiTour?.closePane();
      },
    });
    await poiTour.init();

    const hasRegionalOfflinePacks =
      terrainLoaded ||
      imageryLoaded ||
      streetsCount > 0 ||
      routingCount > 0 ||
      addressCount > 0 ||
      trailsLoaded;
    if (!osmStarter) {
      osmStarter = attachOnlineOsmStarter(map, {
        hasOfflineMapPacks: hasRegionalOfflinePacks,
        placement: 'bottom-right',
        onOpenPacks: /^https?:$/.test(window.location.protocol)
          ? () => {
              const c = map.getCenter();
              if (window.parent && window.parent !== window) {
                window.parent.postMessage(
                  {
                    type: 'nosignal:open-store',
                    intent: 'default',
                    center: [Number(c.lng.toFixed(5)), Number(c.lat.toFixed(5))],
                    zoom: Number(map.getZoom().toFixed(2)),
                  },
                  '*',
                );
                return;
              }
              window.open('/mesh/?view=store', '_blank', 'noopener');
            }
          : undefined,
      });
    } else {
      osmStarter.setHasOfflinePacks(hasRegionalOfflinePacks);
    }

    syncReliefAndImageryVisibility();
    applyTerrain3d(terrain3dDesired);
    drive.syncRouteLayers();
    enforceDriveZOrder(map);

    const fitTarget = hasPrimaryBounds && !unionBounds.isEmpty()
      ? unionBounds
      : hasFallbackBounds && !fallbackBounds.isEmpty()
        ? fallbackBounds
        : null;
    if (fitTarget) {
      map.fitBounds(fitTarget, {
        padding: { top: 40, right: 40, bottom: 40, left: 430 },
        maxZoom: 12,
        duration: 0,
      });
    }

    await drive.configureSources({ routing: routingSources, geocoder: geocoderSources });
  };

  map.on('load', () => {
    void attachCatalog();
  });

  (window as unknown as Record<string, unknown>).__NOSIGNAL_DRIVE__ = {
    map,
    drive,
    composer,
    get poiTour() {
      return poiTour;
    },
    setSatellite,
    setTerrain3d,
    setTrailsVisible,
    setVehicleIcon: (icon: DriveVehicleIcon) => drive.setVehicleIcon(icon),
    getOnlineOsmStarterState: () => ({
      active: Boolean(osmStarter?.isActive()),
      hasOfflinePacks: Boolean(osmStarter?.hasOfflinePacks()),
      userAirGap: Boolean(osmStarter?.isUserAirGap()),
      attribution: osmStarter?.getAttribution() ?? '',
      layerMounted: Boolean(map.getLayer(OSM_STARTER_LAYER_ID)),
    }),
    setOnlineOsmStarterEnabled: (on: boolean) => Boolean(osmStarter?.setEnabled(Boolean(on))),
    getLayerStatus,
  };
}

void bootDriveApp();
