/**
 * Built-in Mobile Companion Driving Navigation Bridge (iOS & Android).
 *
 * Compiled directly into the signed Capacitor bundle (zero downloaded executable code,
 * 100% Apple App Store Guideline 2.5.2 compliant) while reading `--data-only`
 * `nosignal_routing_us_*.zim`, `nosignal_addresses_us_*.zim`, `nosignal_trails_*.zim`,
 * `nosignal_imagery_*.zim`, `terrazim_*.zim`, and `osm-*.zim` archives served over the
 * local loopback server.
 */

import type * as maplibregl from 'maplibre-gl';
import '../../../../viewer/src/tools/drive/poi_tour_styles.css';
import { DriveNavController, type DriveTheme } from '../../../../viewer/src/tools/drive/drive_ui';
import type {
  ExternalPlaceSearcher,
  GeocoderArchiveSource,
  GeocodeResult,
} from '../../../../viewer/src/tools/drive/drive_geocoder';
import {
  attachDrivePoiTour,
  type DrivePoiTourController,
  type DriveTourWaypoint,
} from '../../../../viewer/src/tools/drive/poi_tour_panel';
import { PoisZimBridge } from '../../../../viewer/src/tools/pois_bridge';
import type { RoutingArchiveSource } from '../../../../viewer/src/tools/drive/szci_router';
import type { LoopbackArchiveSummary } from '../native_bridge';

export interface MobileDriveBridgeOptions {
  getLoopbackBaseUrl: () => string;
  getRoutingArchives: () => LoopbackArchiveSummary[];
  getAddressesArchives: () => LoopbackArchiveSummary[];
  /** Optional mounted POIs archives (`nosignal_pois_core_*` / `nosignal_pois_osm_*`). */
  getPoiArchives?: () => LoopbackArchiveSummary[];
  /** Optional preloaded POI GeoJSON for the Mobile Companion Drive POI overlay. */
  getPoiGeoJson?: () => GeoJSON.FeatureCollection | undefined;
  /** Mounted MVUM/OSM trails GeoJSON for 4x4 High-Clearance hybrid routing. */
  getTrailsGeoJson?: () => GeoJSON.FeatureCollection | undefined;
  /** Returns true when at least one ImageryZIM pack is mounted. */
  hasImagery?: () => boolean;
  /** Current satellite overlay state in Mobile Companion. */
  isSatelliteEnabled?: () => boolean;
  /** Syncs Satellite overlay toggle from Drive HUD/planner back into Mobile Companion. */
  onSatelliteToggle?: (enabled: boolean) => void;
  /** Current 3D terrain state in Mobile Companion. */
  isTerrain3dEnabled?: () => boolean;
  /** Syncs 3D/2D toggle from Drive HUD/planner back into Mobile Companion terrain. */
  onTerrain3dToggle?: (enabled: boolean) => void;
  searchPlaces?: ExternalPlaceSearcher;
  /** Opens Layer Store / Pack Manager when Drive search has no offline match. */
  onRequestPacks?: (hint?: string) => void;
  /** Optional hook notified whenever Drive Nav opens or closes. */
  onToggle?: (open: boolean) => void;
  railContainer?: HTMLElement | null;
  onToast?: (msg: string) => void;
}

export interface MobileDriveHandle {
  open: () => void;
  close: () => void;
  isOpen: () => boolean;
  isNavigating: () => boolean;
  setEnabled: (enabled: boolean) => void;
  isEnabled: () => boolean;
  syncArchives: () => void;
  syncMapLayers: () => void;
  notifyTrailsUpdated: () => void;
  setSatelliteAvailable: (available: boolean) => void;
  setSatelliteEnabled: (enabled: boolean) => void;
  getController: () => DriveNavController;
  getPoiTourController: () => DrivePoiTourController | null;
  destroy: () => void;
}

const MOBILE_DRIVE_ENABLED_KEY = 'nosignalmaps.drive.enabled.v1';

function detectMobileTheme(): DriveTheme {
  if (typeof document === 'undefined') return 'dim-night';
  const cl = document.body.classList;
  if (cl.contains('theme-red-light') || document.body.dataset.theme === 'red-light') {
    return 'red-light';
  }
  if (cl.contains('theme-light') || document.body.dataset.theme === 'day') {
    return 'day';
  }
  return 'dim-night';
}

function findMapImageryLayerIds(map: maplibregl.Map): string[] {
  const layers = map.getStyle()?.layers ?? [];
  return layers
    .map((l) => l.id)
    .filter(
      (id) =>
        id === 'terrazim-imagery-layer' ||
        id === 'drive-imagery-layer' ||
        (id.startsWith('zim-') && id.endsWith('-imagery-layer')),
    );
}

function findMapDemSourceId(map: maplibregl.Map): string | null {
  const sources = map.getStyle()?.sources ?? {};
  for (const [id, spec] of Object.entries(sources)) {
    if (spec && (spec as { type?: string }).type === 'raster-dem') {
      return id;
    }
  }
  return null;
}

export function mountMobileDriveNav(
  map: maplibregl.Map,
  opts: MobileDriveBridgeOptions,
): MobileDriveHandle {
  if (typeof document === 'undefined') {
    const dummy = new DriveNavController(map, { startClosed: true });
    return {
      open: () => {},
      close: () => {},
      isOpen: () => false,
      isNavigating: () => false,
      setEnabled: () => {},
      isEnabled: () => true,
      syncArchives: () => {},
      syncMapLayers: () => {},
      notifyTrailsUpdated: () => {},
      setSatelliteAvailable: () => {},
      setSatelliteEnabled: () => {},
      getController: () => dummy,
      getPoiTourController: () => null,
      destroy: () => {},
    };
  }

  document.body.classList.add('ns-mobile-companion');

  let enabled = true;
  try {
    enabled = localStorage.getItem(MOBILE_DRIVE_ENABLED_KEY) !== 'false';
  } catch {
    enabled = true;
  }
  let lastArchiveSignature = '';
  let lastTrailsCount = -1;

  const railBtn = document.createElement('button');
  railBtn.type = 'button';
  railBtn.id = 'btn-mobile-drive';
  railBtn.className = 'tactical-rail-pill';
  railBtn.title = 'Offline Turn-by-Turn Driving Navigation';
  railBtn.setAttribute('aria-label', 'Open driving navigation');
  railBtn.setAttribute('aria-expanded', 'false');
  railBtn.innerHTML =
    `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">` +
    `<polygon points="3 11 22 2 13 21 11 13 3 11"></polygon>` +
    `</svg>` +
    `<span class="tactical-rail-pill-label">Drive</span>` +
    `<span class="tactical-rail-dot" hidden aria-hidden="true"></span>`;

  const railDot = railBtn.querySelector<HTMLElement>('.tactical-rail-dot')!;
  const targetRail = opts.railContainer ?? document.querySelector<HTMLElement>('.map-rail');
  if (targetRail) {
    railBtn.hidden = !enabled;
    targetRail.appendChild(railBtn);
  }

  const normalizeQueryTokens = (raw: string): string[] =>
    (raw || '')
      .toLowerCase()
      .replace(/[^a-z0-9\s]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .split(' ')
      .filter(Boolean);

  const extractFeatureCenter = (geom: GeoJSON.Geometry | null | undefined): [number, number] | null => {
    if (!geom) return null;
    if (geom.type === 'Point') {
      const [lon, lat] = geom.coordinates;
      return Number.isFinite(lon) && Number.isFinite(lat) ? [lon, lat] : null;
    }
    if (geom.type === 'LineString' && geom.coordinates.length > 0) {
      const mid = geom.coordinates[Math.floor(geom.coordinates.length / 2)];
      return Number.isFinite(mid[0]) && Number.isFinite(mid[1]) ? [mid[0], mid[1]] : null;
    }
    if (geom.type === 'MultiLineString' && geom.coordinates.length > 0 && geom.coordinates[0].length > 0) {
      const line = geom.coordinates[0];
      const mid = line[Math.floor(line.length / 2)];
      return Number.isFinite(mid[0]) && Number.isFinite(mid[1]) ? [mid[0], mid[1]] : null;
    }
    if (geom.type === 'Polygon' && geom.coordinates[0]?.length > 0) {
      const ring = geom.coordinates[0];
      const mid = ring[Math.floor(ring.length / 2)];
      return Number.isFinite(mid[0]) && Number.isFinite(mid[1]) ? [mid[0], mid[1]] : null;
    }
    return null;
  };

  let poiTour: DrivePoiTourController | null = null;
  let lastPoiBase = '';
  let lastPoiArchiveSig = '';

  const mountedPoiSearcher: ExternalPlaceSearcher = (query: string, limit: number): GeocodeResult[] => {
    const qTokens = normalizeQueryTokens(query);
    if (qTokens.length === 0) return [];
    const pois = poiTour?.getPois() ?? [];
    if (pois.length === 0) return [];
    const out: GeocodeResult[] = [];
    for (const p of pois) {
      const hay = `${p.name} ${p.category} ${p.rawCategory} ${p.subcategory} ${p.description ?? ''}`
        .toLowerCase()
        .replace(/[^a-z0-9\s]+/g, ' ');
      if (!qTokens.every((t) => hay.includes(t))) continue;
      const nameLower = p.name.toLowerCase();
      const qJoined = qTokens.join(' ');
      const exact = nameLower === qJoined || nameLower.startsWith(qJoined);
      out.push({
        id: `mob-poi:${p.id}`,
        label: p.name,
        subtitle: `${p.subcategory || p.category} · Offline POI`,
        lat: p.lat,
        lon: p.lon,
        kind: 'place',
        score: exact ? 86 : 74,
        sourceId: 'mounted-pois',
      });
      if (out.length >= limit) break;
    }
    return out;
  };

  const mountedTrailSearcher: ExternalPlaceSearcher = (query: string, limit: number): GeocodeResult[] => {
    const qTokens = normalizeQueryTokens(query);
    if (qTokens.length === 0) return [];
    const fc = opts.getTrailsGeoJson?.();
    if (!fc || !Array.isArray(fc.features) || fc.features.length === 0) return [];
    const out: GeocodeResult[] = [];
    const seen = new Set<string>();
    for (let i = 0; i < fc.features.length; i++) {
      const feat = fc.features[i];
      const props = (feat.properties ?? {}) as Record<string, unknown>;
      const name = String(props.name ?? props.title ?? props.trail_name ?? '').trim();
      if (!name) continue;
      const normName = name.toLowerCase().replace(/[^a-z0-9\s]+/g, ' ');
      if (seen.has(normName)) continue;
      const hay = `${normName} ${String(props.surface ?? '')} ${String(props.difficulty ?? '')} trail`;
      if (!qTokens.every((t) => hay.includes(t))) continue;
      const center = extractFeatureCenter(feat.geometry);
      if (!center) continue;
      seen.add(normName);
      const qJoined = qTokens.join(' ');
      const exact = normName === qJoined || normName.startsWith(qJoined);
      out.push({
        id: `mob-trail:${i}:${normName}`,
        label: name,
        subtitle: 'Trail · Offline',
        lat: center[1],
        lon: center[0],
        kind: 'place',
        score: exact ? 82 : 70,
        sourceId: 'mounted-trails',
      });
      if (out.length >= limit) break;
    }
    return out;
  };

  const externalSearchers: ExternalPlaceSearcher[] = [mountedPoiSearcher, mountedTrailSearcher];
  if (opts.searchPlaces) {
    externalSearchers.push(opts.searchPlaces);
  }

  const handleSatelliteToggle = (satOn: boolean): void => {
    if (opts.onSatelliteToggle) {
      opts.onSatelliteToggle(satOn);
      return;
    }
    const ids = findMapImageryLayerIds(map);
    for (const lid of ids) {
      if (map.getLayer(lid)) {
        map.setLayoutProperty(lid, 'visibility', satOn ? 'visible' : 'none');
      }
    }
  };

  const handleTerrain3dToggle = (view3dOn: boolean): void => {
    if (opts.onTerrain3dToggle) {
      opts.onTerrain3dToggle(view3dOn);
      return;
    }
    const demId = findMapDemSourceId(map);
    try {
      if (view3dOn && demId) {
        map.setTerrain({ source: demId, exaggeration: 1.35 });
      } else {
        map.setTerrain(null);
      }
    } catch {
      // ignore if map style not ready
    }
  };

  const ctrl = new DriveNavController(map, {
    initialTheme: detectMobileTheme(),
    initialUnits: 'imperial',
    glovedMode: true,
    startClosed: true,
    externalSearchers,
    onToast: opts.onToast,
    onRequestPacks: opts.onRequestPacks,
    onThemeChange: (next) => {
      poiTour?.setTheme(next);
    },
    onSatelliteToggle: handleSatelliteToggle,
    onView3dChange: handleTerrain3dToggle,
    onGpsUpdate: (lat, lon, speedMps) => {
      void poiTour?.onGpsFix(lat, lon, speedMps ?? 0);
    },
    onClose: () => {
      railBtn.setAttribute('aria-expanded', 'false');
      railBtn.classList.remove('active');
      poiTour?.closePane();
      poiTour?.setToolbarVisible(false);
      opts.onToggle?.(false);
    },
  });

  const tourLooksOffroad = (wps: ReadonlyArray<DriveTourWaypoint>): boolean =>
    wps.some(
      (w) =>
        w.category === 'trailheads' ||
        /\b(4x4|trailhead|pass|basin|camp bird|mine|mvum|ohv)\b/i.test(
          `${w.name} ${w.description ?? ''}`,
        ),
    );

  const ensurePoiTourMounted = (loopbackBase: string): void => {
    const normalizedBase = loopbackBase ? `${loopbackBase.replace(/\/+$/, '')}/` : window.location.href;
    if (!poiTour || (loopbackBase && lastPoiBase !== normalizedBase)) {
      poiTour?.destroy();
      lastPoiBase = normalizedBase;
      lastPoiArchiveSig = '';
      const poisBridge = new PoisZimBridge(normalizedBase);
      poiTour = attachDrivePoiTour({
        map,
        container: document.body,
        poisBridge,
        poiGeoJson: opts.getPoiGeoJson?.(),
        baseUrl: normalizedBase,
        theme: detectMobileTheme(),
        initialVisible: false,
        onRouteHere: (wp) => {
          if (ctrl.hybridRouter.hasTrails() && tourLooksOffroad([wp]) && ctrl.getTravelMode() === 'drive') {
            ctrl.setTravelMode('overland', false);
          }
          ctrl.setDestinationWaypoint(
            { lon: wp.lon, lat: wp.lat, label: wp.name, subtitle: wp.category },
            true,
          );
          poiTour?.closePane();
        },
        onAddTourStop: (wp) => {
          ctrl.addStopWaypoint(
            { lon: wp.lon, lat: wp.lat, label: wp.name, subtitle: wp.category },
            false,
          );
        },
        onStartTour: (waypoints) => {
          if (waypoints.length === 0) return;
          if (ctrl.hybridRouter.hasTrails() && tourLooksOffroad(waypoints)) {
            ctrl.setTravelMode('overland', false);
          }
          ctrl.setWaypoints(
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
      poiTour.setToolbarVisible(ctrl.isOpen());
    }

    const poiArchs = opts.getPoiArchives?.() ?? [];
    const poiSig = `${normalizedBase}|${poiArchs.map((a) => a.archiveId).sort().join(',')}`;
    if (poiSig !== lastPoiArchiveSig && poiTour) {
      lastPoiArchiveSig = poiSig;
      const fc = opts.getPoiGeoJson?.();
      if (fc) {
        poiTour.setPoisGeoJson(fc);
      }
      void poiTour.init();
    }
  };

  const syncTrailsAndLayerFlags = (): void => {
    const fc = opts.getTrailsGeoJson?.();
    const count = fc && Array.isArray(fc.features) ? fc.features.length : 0;
    if (fc && count !== lastTrailsCount) {
      lastTrailsCount = count;
      ctrl.configureTrails(fc);
    }

    const hasImg =
      opts.hasImagery !== undefined
        ? opts.hasImagery()
        : findMapImageryLayerIds(map).length > 0;
    ctrl.setSatelliteAvailable(hasImg);
    if (opts.isSatelliteEnabled) {
      ctrl.setSatelliteEnabled(opts.isSatelliteEnabled(), false);
    }
    if (opts.isTerrain3dEnabled && ctrl.isView3d() !== opts.isTerrain3dEnabled()) {
      ctrl.setView3d(opts.isTerrain3dEnabled(), false);
    }
  };

  const syncArchives = (): void => {
    const base = opts.getLoopbackBaseUrl().replace(/\/+$/, '');
    const routingArchs = opts.getRoutingArchives();
    const addrArchs = opts.getAddressesArchives();
    railDot.hidden = routingArchs.length === 0;
    syncTrailsAndLayerFlags();
    if (base) {
      ensurePoiTourMounted(base);
    }

    if (!base) return;
    const sig = [
      base,
      ...routingArchs.map((a) => `r:${a.archiveId}`).sort(),
      ...addrArchs.map((a) => `a:${a.archiveId}`).sort(),
    ].join('|');
    if (sig === lastArchiveSignature) return;
    lastArchiveSignature = sig;

    const routingSources: RoutingArchiveSource[] = routingArchs.map((a) => ({
      id: a.archiveId,
      title: a.title || a.filename,
      contentBase: `${base}/content/${encodeURIComponent(a.archiveId)}/`,
      bounds: a.bounds,
      routingModes: a.routingModes,
    }));

    const geocoderSources: GeocoderArchiveSource[] = [
      ...addrArchs.map((a) => ({
        id: a.archiveId,
        title: a.title || a.filename,
        contentBase: `${base}/content/${encodeURIComponent(a.archiveId)}/`,
        kind: 'addresses' as const,
        bounds: a.bounds,
      })),
      ...routingArchs.map((a) => ({
        id: a.archiveId,
        title: a.title || a.filename,
        contentBase: `${base}/content/${encodeURIComponent(a.archiveId)}/`,
        kind: 'routing' as const,
        bounds: a.bounds,
      })),
    ];

    void ctrl.configureSources({ routing: routingSources, geocoder: geocoderSources });
  };

  const open = () => {
    const theme = detectMobileTheme();
    ctrl.setTheme(theme);
    syncArchives();
    const base = opts.getLoopbackBaseUrl().replace(/\/+$/, '');
    ensurePoiTourMounted(base);
    ctrl.open();
    poiTour?.setTheme(theme);
    poiTour?.setToolbarVisible(true);
    railBtn.setAttribute('aria-expanded', 'true');
    railBtn.classList.add('active');
    opts.onToggle?.(true);
  };

  const close = () => {
    ctrl.close();
  };

  railBtn.addEventListener('click', () => {
    if (ctrl.isOpen()) close();
    else open();
  });

  const setEnabled = (next: boolean) => {
    enabled = Boolean(next);
    railBtn.hidden = !enabled;
    if (!enabled && ctrl.isOpen()) close();
    try {
      localStorage.setItem(MOBILE_DRIVE_ENABLED_KEY, String(enabled));
    } catch {
      // ignore storage restrictions
    }
  };

  const handle: MobileDriveHandle = {
    open,
    close,
    isOpen: () => ctrl.isOpen(),
    isNavigating: () => ctrl.isNavigating(),
    setEnabled,
    isEnabled: () => enabled,
    syncArchives,
    syncMapLayers: () => {
      syncTrailsAndLayerFlags();
      ctrl.syncRouteLayers();
    },
    notifyTrailsUpdated: () => {
      lastTrailsCount = -1;
      syncTrailsAndLayerFlags();
    },
    setSatelliteAvailable: (avail: boolean) => ctrl.setSatelliteAvailable(avail),
    setSatelliteEnabled: (satOn: boolean) => ctrl.setSatelliteEnabled(satOn, false),
    getController: () => ctrl,
    getPoiTourController: () => poiTour,
    destroy: () => {
      document.body.classList.remove('ns-mobile-companion');
      poiTour?.destroy();
      poiTour = null;
      ctrl.destroy();
      railBtn.remove();
    },
  };

  (window as unknown as Record<string, unknown>).__NOSIGNAL_MOBILE_DRIVE__ = handle;
  return handle;
}

export function createGazetteerSearcher(
  searchFn: (
    query: string,
    limit: number,
  ) => Array<{
    name: string;
    state: string;
    center?: [number, number];
    lat?: number;
    lon?: number;
    category?: string;
  }>,
): ExternalPlaceSearcher {
  return (query: string, limit: number): GeocodeResult[] => {
    const out: GeocodeResult[] = [];
    const rows = searchFn(query, limit);
    for (let idx = 0; idx < rows.length; idx++) {
      const e = rows[idx];
      const lon = typeof e.lon === 'number' ? e.lon : e.center?.[0];
      const lat = typeof e.lat === 'number' ? e.lat : e.center?.[1];
      if (typeof lat !== 'number' || typeof lon !== 'number') continue;
      const stateSuffix = e.state ? `, ${e.state}` : '';
      const label =
        stateSuffix && !e.name.toLowerCase().endsWith(stateSuffix.toLowerCase())
          ? `${e.name}${stateSuffix}`
          : e.name;
      out.push({
        id: `mob-gaz:${e.name}:${e.state}:${idx}`,
        label,
        subtitle: e.category ? e.category.replace(/_/g, ' ') : 'US Place',
        lat,
        lon,
        kind: 'place',
        score: 76 - idx,
        sourceId: 'mobile-gazetteer',
      });
    }
    return out;
  };
}
