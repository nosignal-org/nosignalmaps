/**
 * Shared automotive Driving Turn-by-Turn Navigation UI (`DriveNavController`).
 *
 * Mounts onto any MapLibre GL v5 map — used by both:
 *   - Standalone `< 2.0 MB` `nosignal_ui_drive.zim` (`viewer/drive.html`)
 *   - Built-in Mobile Companion Drive Mode (`apps/mobile-companion/`, App Store 2.5.2 compliant)
 */

import * as maplibregl from 'maplibre-gl';
import './drive_styles.css';
import {
  OfflineDriveGeocoder,
  type ExternalPlaceSearcher,
  type GeocoderArchiveSource,
  type GeocodeResult,
} from './drive_geocoder';
import {
  buildDriveRouteGpx,
  haversineMeters,
  MultiArchiveSzciRouter,
  projectGpsOntoRoute,
  type DriveRouteResult,
  type DriveTravelMode,
  type DriveWaypoint,
  type GpsRouteProgress,
  type ManeuverKind,
  type RoutingArchiveSource,
} from './szci_router';
import { HybridOverlandRouter } from './overland_handoff';
import type { TrailsGraphV1Json } from '../route_planner';

export type DriveTheme = 'day' | 'dim-night' | 'red-light';
export type DriveUnits = 'imperial' | 'metric';
export type DriveVehicleIcon = 'arrow' | 'jeep' | 'truck' | 'sxs' | 'moto';

export const DRIVE_VEHICLE_ICONS: ReadonlyArray<{ id: DriveVehicleIcon; label: string }> = [
  { id: 'arrow', label: 'Arrow' },
  { id: 'jeep', label: 'Jeep' },
  { id: 'truck', label: 'Truck' },
  { id: 'sxs', label: 'SxS' },
  { id: 'moto', label: 'Moto' },
];

const VALID_VEHICLE_ICONS = new Set<DriveVehicleIcon>(['arrow', 'jeep', 'truck', 'sxs', 'moto']);

export interface DriveNavControllerOptions {
  container?: HTMLElement;
  initialTheme?: DriveTheme;
  initialUnits?: DriveUnits;
  glovedMode?: boolean;
  /** When true, hides the planner until `open()` is called (embedded mobile mode). */
  startClosed?: boolean;
  /** Whether an offline ImageryZIM satellite layer is available. */
  satelliteAvailable?: boolean;
  /** Initial satellite overlay visibility (defaults to false). */
  initialSatellite?: boolean;
  /** Optional close button callback (embedded mobile mode). */
  onClose?: () => void;
  /** Optional theme change sync callback (standalone drive.html map basemap styling). */
  onThemeChange?: (theme: DriveTheme) => void;
  /** Optional Satellite overlay toggle callback (ImageryZIM). */
  onSatelliteToggle?: (enabled: boolean) => void;
  /** Optional 3D/2D terrain toggle callback (TerraZIM 3D DEM). */
  onView3dChange?: (enabled: boolean) => void;
  /** Optional callback invoked after route layers are synchronized (for strict z-order enforcement). */
  onLayersSynced?: () => void;
  /** Optional callback invoked on every GPS position update (e.g. proximity tour audio guide). */
  onGpsUpdate?: (lat: number, lon: number, speedMps: number | null, headingDeg: number | null) => void;
  /** Optional toast callback. */
  onToast?: (message: string) => void;
  /** Optional callback to open Layer Store / Pack Manager (e.g., from Drive search empty state). */
  onRequestPacks?: (hint?: string) => void;
  /** Optional external place/gazetteer searchers. */
  externalSearchers?: ExternalPlaceSearcher[];
}

export const DRIVE_ROUTE_SOURCE_ID = 'ns-drive-route-src';
export const DRIVE_ROUTE_LAYER_IDS = [
  'ns-drive-route-casing',
  'ns-drive-route-line',
  'ns-drive-route-offroad-casing',
  'ns-drive-route-offroad-line',
  'ns-drive-wp-circle',
  'ns-drive-wp-label',
] as const;

const RECENT_STORAGE_KEY = 'nosignalmaps.drive.recents.v1';
const VOICE_STORAGE_KEY = 'nosignalmaps.drive.voice.v1';
export const VEHICLE_ICON_STORAGE_KEY = 'nosignalmaps.drive.vehicleIcon.v1';

export function renderVehicleIconSvg(icon: DriveVehicleIcon): string {
  switch (icon) {
    case 'jeep':
      // Top-down 4x4 SUV silhouette with hood, windshield, roll-bar roof, chunky tires & rear spare tire
      return `<svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
        <rect x="4" y="5.5" width="3.4" height="6.2" rx="1.2" fill="currentColor" opacity="0.88"/>
        <rect x="24.6" y="5.5" width="3.4" height="6.2" rx="1.2" fill="currentColor" opacity="0.88"/>
        <rect x="4" y="18.5" width="3.4" height="6.2" rx="1.2" fill="currentColor" opacity="0.88"/>
        <rect x="24.6" y="18.5" width="3.4" height="6.2" rx="1.2" fill="currentColor" opacity="0.88"/>
        <rect x="7.5" y="3.5" width="17" height="22.5" rx="3.2" fill="currentColor"/>
        <rect x="9.5" y="9.2" width="13" height="4.2" rx="1.1" fill="var(--nsd-puck-cut, #0b1220)" opacity="0.85"/>
        <rect x="9.8" y="14.6" width="12.4" height="7.8" rx="1.2" fill="var(--nsd-puck-cut, #0b1220)" opacity="0.45"/>
        <line x1="9.8" y1="18.5" x2="22.2" y2="18.5" stroke="currentColor" stroke-width="1.4"/>
        <rect x="11.5" y="26.2" width="9" height="3.2" rx="1.2" fill="currentColor"/>
      </svg>`;
    case 'truck':
      // Top-down overland pickup with cab, roof rack & rear bed rack
      return `<svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
        <rect x="4.2" y="5.5" width="3.2" height="6" rx="1.1" fill="currentColor" opacity="0.88"/>
        <rect x="24.6" y="5.5" width="3.2" height="6" rx="1.1" fill="currentColor" opacity="0.88"/>
        <rect x="4.2" y="20" width="3.2" height="6" rx="1.1" fill="currentColor" opacity="0.88"/>
        <rect x="24.6" y="20" width="3.2" height="6" rx="1.1" fill="currentColor" opacity="0.88"/>
        <rect x="7.6" y="2.8" width="16.8" height="26.4" rx="3" fill="currentColor"/>
        <rect x="9.6" y="8.2" width="12.8" height="4.0" rx="1" fill="var(--nsd-puck-cut, #0b1220)" opacity="0.85"/>
        <rect x="9.6" y="17.6" width="12.8" height="9.4" rx="1.1" fill="var(--nsd-puck-cut, #0b1220)" opacity="0.65"/>
        <line x1="9.6" y1="20.6" x2="22.4" y2="20.6" stroke="currentColor" stroke-width="1.4"/>
        <line x1="9.6" y1="24.2" x2="22.4" y2="24.2" stroke="currentColor" stroke-width="1.4"/>
      </svg>`;
    case 'sxs':
      // Top-down side-by-side UTV buggy with narrow nose, open roll cage & knobby outboard wheels
      return `<svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
        <rect x="3" y="4.5" width="4.2" height="6.8" rx="1.6" fill="currentColor"/>
        <rect x="24.8" y="4.5" width="4.2" height="6.8" rx="1.6" fill="currentColor"/>
        <rect x="3" y="19.8" width="4.2" height="7.2" rx="1.6" fill="currentColor"/>
        <rect x="24.8" y="19.8" width="4.2" height="7.2" rx="1.6" fill="currentColor"/>
        <line x1="7.2" y1="7.8" x2="10.5" y2="9.2" stroke="currentColor" stroke-width="2"/>
        <line x1="24.8" y1="7.8" x2="21.5" y2="9.2" stroke="currentColor" stroke-width="2"/>
        <line x1="7.2" y1="23.2" x2="10.5" y2="22.4" stroke="currentColor" stroke-width="2"/>
        <line x1="24.8" y1="23.2" x2="21.5" y2="22.4" stroke="currentColor" stroke-width="2"/>
        <path d="M11 4.5 L21 4.5 L22.5 11 L22.5 26.5 L9.5 26.5 L9.5 11 Z" fill="currentColor"/>
        <rect x="11.4" y="11.2" width="9.2" height="10.2" rx="1.5" fill="var(--nsd-puck-cut, #0b1220)" opacity="0.72"/>
        <line x1="16" y1="11.2" x2="16" y2="21.4" stroke="currentColor" stroke-width="1.5"/>
        <line x1="11.4" y1="16.2" x2="20.6" y2="16.2" stroke="currentColor" stroke-width="1.5"/>
      </svg>`;
    case 'moto':
      // Top-down ADV motorcycle with wide handlebars, fairing, slim chassis & twin panniers
      return `<svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
        <rect x="14" y="2.4" width="4" height="6.8" rx="1.8" fill="currentColor"/>
        <rect x="13.8" y="22.4" width="4.4" height="7.2" rx="1.8" fill="currentColor"/>
        <path d="M6.5 10.6 C10 8.8 22 8.8 25.5 10.6" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/>
        <path d="M12.2 8.8 C12.2 6.8 19.8 6.8 19.8 8.8 L19.2 22.8 L12.8 22.8 Z" fill="currentColor"/>
        <rect x="8.6" y="17.8" width="3.6" height="7.2" rx="1.3" fill="currentColor" opacity="0.9"/>
        <rect x="19.8" y="17.8" width="3.6" height="7.2" rx="1.3" fill="currentColor" opacity="0.9"/>
        <rect x="14.1" y="12.2" width="3.8" height="6.2" rx="1.4" fill="var(--nsd-puck-cut, #0b1220)" opacity="0.72"/>
      </svg>`;
    default:
      return `<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="12,2 21,21 12,16.5 3,21"/></svg>`;
  }
}

interface RecentDestination {
  label: string;
  subtitle: string;
  lat: number;
  lon: number;
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function formatDistance(meters: number, units: DriveUnits): string {
  const m = Math.max(0, meters);
  if (units === 'metric') {
    if (m < 950) return `${Math.max(10, Math.round(m / 10) * 10)} m`;
    const km = m / 1000;
    return km < 10 ? `${km.toFixed(1)} km` : `${Math.round(km)} km`;
  }
  const feet = m * 3.28084;
  if (feet < 950) {
    const rounded = feet < 100 ? Math.max(20, Math.round(feet / 10) * 10) : Math.round(feet / 50) * 50;
    return `${rounded} ft`;
  }
  const miles = m / 1609.344;
  return miles < 10 ? `${miles.toFixed(1)} mi` : `${Math.round(miles)} mi`;
}

export function formatDuration(seconds: number): string {
  const mins = Math.max(1, Math.round(seconds / 60));
  if (mins < 60) return `${mins} min`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m > 0 ? `${h} hr ${m} min` : `${h} hr`;
}

export function formatEta(eta: Date): string {
  return eta.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

export function formatElevationDelta(meters: number, units: DriveUnits): string {
  const m = Math.max(0, Math.round(meters));
  if (units === 'metric') {
    return `${m.toLocaleString()} m`;
  }
  const ft = Math.round(m * 3.28084);
  return `${ft.toLocaleString()} ft`;
}

export function renderManeuverSvg(kind: ManeuverKind): string {
  switch (kind) {
    case 'turn-left':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 20V9a3 3 0 0 0-3-3H5"/><path d="M9 2L5 6l4 4"/></svg>`;
    case 'turn-right':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 20V9a3 3 0 0 1 3-3h8"/><path d="M15 2l4 4-4 4"/></svg>`;
    case 'slight-left':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 20v-6l-6-8"/><path d="M9 12V6h6"/></svg>`;
    case 'slight-right':
    case 'ramp':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 20v-6l6-8"/><path d="M15 12V6H9"/></svg>`;
    case 'sharp-left':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 20V8L6 15"/><path d="M7 9l-1 6 6 1"/></svg>`;
    case 'sharp-right':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 20V8l11 7"/><path d="M17 9l1 6-6 1"/></svg>`;
    case 'uturn':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 20V9a4 4 0 0 0-8 0v8"/><path d="M4 13l4 4 4-4"/></svg>`;
    case 'roundabout-enter':
    case 'roundabout-exit':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="11" r="4"/><path d="M12 20v-5"/><path d="M12 7V3"/><path d="M9 6l3-3 3 3"/></svg>`;
    case 'offroad-transition':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 19l5.5-9 4 5.5 3-4.5L21 19H3z"/><path d="M12 3v3"/><path d="M9.5 5.5L12 3l2.5 2.5"/></svg>`;
    case 'arrive':
    case 'stop':
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s-6-5.4-6-10a6 6 0 1 1 12 0c0 4.6-6 10-6 10z"/><circle cx="12" cy="11" r="2.2"/></svg>`;
    default:
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20V4"/><path d="M7 9l5-5 5 5"/></svg>`;
  }
}

export class DriveNavController {
  private readonly map: maplibregl.Map;
  private readonly opts: DriveNavControllerOptions;
  public readonly router = new MultiArchiveSzciRouter();
  public readonly hybridRouter: HybridOverlandRouter;
  public readonly geocoder = new OfflineDriveGeocoder();

  private rootEl!: HTMLDivElement;
  private plannerEl!: HTMLElement;
  private waypointsEl!: HTMLElement;
  private suggestionsEl!: HTMLElement;
  private statusEl!: HTMLElement;
  private summaryEl!: HTMLElement;
  private stepsEl!: HTMLElement;
  private tapCardEl!: HTMLElement;
  private hudEl!: HTMLElement;
  private hudStepsModalEl!: HTMLElement;

  private theme: DriveTheme;
  private units: DriveUnits;
  private view3d = true;
  private satelliteAvailable: boolean;
  private satelliteEnabled: boolean;
  private turnByTurnEnabled = true;
  private glovedMode: boolean;
  private visible: boolean;
  private travelMode: DriveTravelMode = 'drive';
  private vehicleIcon: DriveVehicleIcon = 'arrow';

  /** Always at least 2 slots: [start, ...stops, destination] */
  private slots: Array<DriveWaypoint | null> = [null, null];
  private slotInputs: string[] = ['', ''];
  private pickingSlotIdx: number | null = null;
  private tappedPoint: [number, number] | null = null;
  private searchTimer: ReturnType<typeof setTimeout> | null = null;
  private searchSeq = 0;
  private routeSeq = 0;

  private route: DriveRouteResult | null = null;
  private stepsExpanded = false;
  private hudStepsOpen = false;
  private navActive = false;
  private simulating = false;
  private simTimer: ReturnType<typeof setInterval> | null = null;
  private simDistM = 0;
  private voiceEnabled = true;
  private lastSpokenKey = '';
  private userPanned = false;
  private gpsWatchId: number | null = null;
  private gpsMarker: maplibregl.Marker | null = null;
  private lastGps: { lat: number; lon: number; speedMps: number | null; heading: number | null } | null = null;
  private offRouteSinceMs = 0;
  private rerouteInFlight = false;
  private wakeLock: { release: () => Promise<void> } | null = null;
  private lastProgress: GpsRouteProgress | null = null;

  private readonly onMapClickBound: (e: maplibregl.MapMouseEvent) => void;
  private readonly onUserGestureBound: (e: { originalEvent?: unknown }) => void;
  private readonly onStyleLoadBound: () => void;

  constructor(map: maplibregl.Map, opts: DriveNavControllerOptions = {}) {
    this.map = map;
    this.opts = opts;
    this.hybridRouter = new HybridOverlandRouter(this.router);
    this.theme = opts.initialTheme ?? 'day';
    this.units = opts.initialUnits ?? 'imperial';
    this.glovedMode = opts.glovedMode ?? true;
    this.visible = !opts.startClosed;
    this.satelliteAvailable = Boolean(opts.satelliteAvailable);
    this.satelliteEnabled = Boolean(opts.initialSatellite) && this.satelliteAvailable && this.theme !== 'red-light';
    try {
      this.voiceEnabled = localStorage.getItem(VOICE_STORAGE_KEY) !== 'false';
    } catch {
      this.voiceEnabled = true;
    }
    try {
      const savedIcon = localStorage.getItem(VEHICLE_ICON_STORAGE_KEY) as DriveVehicleIcon | null;
      if (savedIcon && VALID_VEHICLE_ICONS.has(savedIcon)) {
        this.vehicleIcon = savedIcon;
      }
    } catch {
      this.vehicleIcon = 'arrow';
    }

    for (const s of opts.externalSearchers ?? []) {
      this.geocoder.addExternalSearcher(s);
    }

    this.mountDom();
    this.syncSatelliteButtons();

    this.onMapClickBound = (e) => this.handleMapClick(e);
    this.onUserGestureBound = (e) => {
      if (this.navActive && e && e.originalEvent) {
        this.userPanned = true;
        this.syncRecenterBtn();
      }
    };
    this.onStyleLoadBound = () => {
      this.syncRouteLayers();
    };

    this.map.on('click', this.onMapClickBound);
    this.map.on('dragstart', this.onUserGestureBound);
    this.map.on('rotatestart', this.onUserGestureBound);
    this.map.on('pitchstart', this.onUserGestureBound);
    this.map.on('zoomstart', this.onUserGestureBound);
    this.map.on('style.load', this.onStyleLoadBound);

    this.renderWaypointRows();
    this.updateStatusBar();
  }

  async configureSources(sources: {
    routing: RoutingArchiveSource[];
    geocoder: GeocoderArchiveSource[];
  }): Promise<{ routingCount: number; addressCount: number; streetIndexCount: number }> {
    const [routingCount] = await Promise.all([
      this.router.loadArchives(sources.routing),
      this.geocoder.loadArchives(sources.geocoder),
    ]);
    const counts = this.geocoder.getArchiveCounts();
    this.updateStatusBar();
    return {
      routingCount,
      addressCount: counts.addresses,
      streetIndexCount: counts.routingStreets,
    };
  }

  configureTrails(
    geojson?: GeoJSON.FeatureCollection | null,
    precomputedGraph?: TrailsGraphV1Json | null,
  ): { nodeCount: number; edgeCount: number; closedFilteredCount: number; ready: boolean } {
    const stats = this.hybridRouter.setTrailsData({
      geojson: geojson ?? null,
      precomputedGraph: precomputedGraph ?? null,
    });
    this.updateStatusBar();
    return stats;
  }

  setSatelliteAvailable(available: boolean): void {
    this.satelliteAvailable = Boolean(available);
    if (!this.satelliteAvailable) {
      this.satelliteEnabled = false;
    }
    this.syncSatelliteButtons();
  }

  setSatelliteEnabled(enabled: boolean, notify = true): void {
    const effective =
      Boolean(enabled) && this.satelliteAvailable && this.theme !== 'red-light';
    this.satelliteEnabled = effective;
    this.syncSatelliteButtons();
    if (notify) {
      this.opts.onSatelliteToggle?.(this.satelliteEnabled);
    }
  }

  isSatelliteEnabled(): boolean {
    return this.satelliteEnabled && this.satelliteAvailable && this.theme !== 'red-light';
  }

  isView3d(): boolean {
    return this.view3d;
  }

  private syncSatelliteButtons(): void {
    const inRedLight = this.theme === 'red-light';
    const on = this.satelliteEnabled && this.satelliteAvailable && !inRedLight;
    this.rootEl.querySelectorAll<HTMLButtonElement>('[data-action="toggle-sat"]').forEach((b) => {
      b.hidden = !this.satelliteAvailable;
      b.disabled = inRedLight;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', String(on));
      b.title = inRedLight
        ? 'Satellite disabled in Red-Light OLED mode to preserve night vision'
        : 'Toggle offline Satellite imagery overlay';
    });
  }

  open(): void {
    this.visible = true;
    this.rootEl.hidden = false;
    this.plannerEl.hidden = this.navActive;
    this.hudEl.hidden = !this.navActive;
    this.syncRouteLayers();
  }

  close(): void {
    this.stopNavigation();
    this.visible = false;
    this.tappedPoint = null;
    this.pickingSlotIdx = null;
    this.tapCardEl.hidden = true;
    this.rootEl.hidden = true;
    this.opts.onClose?.();
  }

  isOpen(): boolean {
    return this.visible;
  }

  isNavigating(): boolean {
    return this.navActive;
  }

  getRoute(): DriveRouteResult | null {
    return this.route;
  }

  getProgress(): GpsRouteProgress | null {
    return this.lastProgress;
  }

  setTheme(theme: DriveTheme): void {
    this.theme = theme;
    this.rootEl.setAttribute('data-theme', theme);
    const themeBtn = this.rootEl.querySelector<HTMLButtonElement>('[data-action="cycle-theme"]');
    if (themeBtn) {
      themeBtn.textContent = theme === 'day' ? 'Day' : theme === 'dim-night' ? 'Night' : 'Red OLED';
    }
    if (theme === 'red-light' && this.satelliteEnabled) {
      this.satelliteEnabled = false;
      this.opts.onSatelliteToggle?.(false);
    }
    this.syncSatelliteButtons();
    this.opts.onThemeChange?.(theme);
    this.syncRouteLayers();
  }

  setUnits(units: DriveUnits): void {
    this.units = units;
    const uBtn = this.rootEl.querySelector<HTMLButtonElement>('[data-action="toggle-units"]');
    if (uBtn) uBtn.textContent = units === 'imperial' ? 'mi' : 'km';
    this.renderSummary();
    if (this.navActive && this.lastProgress) {
      this.renderHudProgress(this.lastProgress, this.lastGps?.speedMps ?? null);
    }
  }

  setView3d(enabled: boolean, notify = true): void {
    this.view3d = Boolean(enabled);
    this.rootEl.querySelectorAll<HTMLButtonElement>('[data-action="toggle-3d"]').forEach((b) => {
      b.textContent = this.view3d ? '3D' : '2D';
      b.classList.toggle('active', this.view3d);
      b.setAttribute('aria-pressed', String(this.view3d));
    });
    const layers = this.map.getStyle()?.layers ?? [];
    for (const lyr of layers) {
      if (lyr.id.endsWith('-buildings')) {
        this.map.setLayoutProperty(lyr.id, 'visibility', this.view3d ? 'visible' : 'none');
      }
    }
    if (notify) {
      this.opts.onView3dChange?.(this.view3d);
    }
    if (!this.view3d) {
      try {
        this.map.setPitch(0);
      } catch {
        // ignore if map not ready
      }
    } else if (this.navActive && !this.userPanned && this.lastProgress) {
      this.easeChaseCamera(
        this.lastProgress.snappedLon,
        this.lastProgress.snappedLat,
        this.lastProgress.routeBearingDeg,
      );
    }
  }

  setTurnByTurnEnabled(enabled: boolean): void {
    this.turnByTurnEnabled = enabled;
    const topEl = this.rootEl.querySelector<HTMLElement>('.nsd-hud-top');
    if (topEl) topEl.hidden = !enabled;
    const btn = this.rootEl.querySelector<HTMLButtonElement>('[data-action="hud-tbt"]');
    if (btn) {
      btn.textContent = enabled ? 'TBT On' : 'TBT Off';
      btn.classList.toggle('active', enabled);
    }
    if (!enabled && typeof window !== 'undefined' && 'speechSynthesis' in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // ignore
      }
    }
  }

  setVoiceEnabled(enabled: boolean): void {
    this.voiceEnabled = Boolean(enabled);
    try {
      localStorage.setItem(VOICE_STORAGE_KEY, String(this.voiceEnabled));
    } catch {
      // ignore storage errors
    }
    this.rootEl.querySelectorAll<HTMLButtonElement>('[data-action="hud-voice"]').forEach((b) => {
      b.textContent = this.voiceEnabled ? 'Voice On' : 'Muted';
      b.classList.toggle('active', this.voiceEnabled);
      b.setAttribute('aria-pressed', String(this.voiceEnabled));
    });
    if (!this.voiceEnabled && typeof window !== 'undefined' && 'speechSynthesis' in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // ignore
      }
    }
  }

  /** Programmatic orbit/pan while navigating (reveals Recenter pill while GPS puck keeps advancing). */
  public setFreeCameraMode(free: boolean): void {
    this.userPanned = free;
    this.syncRecenterBtn();
  }

  setWaypoint(index: number, wp: DriveWaypoint, autoRoute = true): void {
    while (this.slots.length <= index) {
      this.slots.push(null);
      this.slotInputs.push('');
    }
    this.slots[index] = wp;
    this.slotInputs[index] = wp.label;
    this.pickingSlotIdx = null;
    this.suggestionsEl.hidden = true;
    this.tapCardEl.hidden = true;
    this.renderWaypointRows();
    if (autoRoute) {
      void this.tryComputeRoute();
    }
  }

  /** Replaces all route waypoints at once (e.g. launching a multi-stop Guided Tour). */
  setWaypoints(wps: ReadonlyArray<DriveWaypoint>, autoRoute = true): void {
    if (wps.length === 0) return;
    if (wps.length === 1) {
      this.setDestinationWaypoint(wps[0], autoRoute);
      return;
    }
    this.slots = wps.map((w) => ({ ...w }));
    this.slotInputs = wps.map((w) => w.label);
    this.pickingSlotIdx = null;
    this.suggestionsEl.hidden = true;
    this.tapCardEl.hidden = true;
    this.renderWaypointRows();
    if (autoRoute) {
      void this.tryComputeRoute();
    }
  }

  /** Sets destination (auto-populating Start from GPS or map center if unset). */
  setDestinationWaypoint(wp: DriveWaypoint, autoRoute = true): void {
    this.ensureDefaultStart();
    this.setWaypoint(this.slots.length - 1, wp, autoRoute);
  }

  /** Adds a stop to the planner without clobbering existing Start/Destination. */
  addStopWaypoint(wp: DriveWaypoint, autoRoute = false): void {
    if (this.slots[0] === null) {
      this.setWaypoint(0, wp, autoRoute);
      return;
    }
    if (this.slots[this.slots.length - 1] === null) {
      this.setWaypoint(this.slots.length - 1, wp, autoRoute);
      return;
    }
    const insertIdx = Math.max(1, this.slots.length - 1);
    this.slots.splice(insertIdx, 0, { ...wp });
    this.slotInputs.splice(insertIdx, 0, wp.label);
    this.pickingSlotIdx = null;
    this.suggestionsEl.hidden = true;
    this.tapCardEl.hidden = true;
    this.renderWaypointRows();
    if (autoRoute) {
      void this.tryComputeRoute();
    }
  }

  getTravelMode(): DriveTravelMode {
    return this.travelMode;
  }

  getVehicleIcon(): DriveVehicleIcon {
    return this.vehicleIcon;
  }

  setVehicleIcon(icon: DriveVehicleIcon): void {
    const next: DriveVehicleIcon = VALID_VEHICLE_ICONS.has(icon) ? icon : 'arrow';
    this.vehicleIcon = next;
    try {
      localStorage.setItem(VEHICLE_ICON_STORAGE_KEY, next);
    } catch {
      // ignore storage errors
    }
    this.rootEl.querySelectorAll<HTMLButtonElement>('[data-vehicle-icon]').forEach((btn) => {
      const on = btn.dataset.vehicleIcon === next;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', String(on));
    });
    if (this.gpsMarker) {
      const el = this.gpsMarker.getElement();
      el.setAttribute('data-vehicle-icon', next);
      el.innerHTML = renderVehicleIconSvg(next);
    }
  }

  setTravelMode(mode: DriveTravelMode, autoRoute = true): void {
    if (this.travelMode === mode) return;
    this.travelMode = mode;
    this.rootEl.querySelectorAll<HTMLButtonElement>('.nsd-mode-btn').forEach((btn) => {
      const on = btn.dataset.mode === mode;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', String(on));
    });
    if (autoRoute && this.slots.every((s) => s !== null)) {
      void this.tryComputeRoute();
    }
  }

  syncRouteLayers(): void {
    const style = this.map.getStyle();
    if (!style) return;

    const emptyFc: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
    const data = this.route?.geojson ?? emptyFc;

    const existing = this.map.getSource(DRIVE_ROUTE_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (existing) {
      existing.setData(data);
    } else {
      this.map.addSource(DRIVE_ROUTE_SOURCE_ID, { type: 'geojson', data });
    }

    const lineColor =
      this.theme === 'red-light' ? '#ef4444' : this.theme === 'dim-night' ? '#38bdf8' : '#0284c7';
    const casingColor = this.theme === 'red-light' ? '#450a0a' : '#0b1220';
    const offroadLineColor =
      this.theme === 'red-light' ? '#f87171' : this.theme === 'dim-night' ? '#fbbf24' : '#f59e0b';
    const offroadCasingColor = this.theme === 'red-light' ? '#450a0a' : '#1c1208';

    if (!this.map.getLayer('ns-drive-route-casing')) {
      this.map.addLayer({
        id: 'ns-drive-route-casing',
        type: 'line',
        source: DRIVE_ROUTE_SOURCE_ID,
        filter: ['==', ['get', 'kind'], 'drive-route-line'],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': casingColor,
          'line-width': ['interpolate', ['linear'], ['zoom'], 6, 5, 12, 9, 16, 13],
          'line-opacity': 0.85,
        },
      });
    } else {
      this.map.setPaintProperty('ns-drive-route-casing', 'line-color', casingColor);
    }

    if (!this.map.getLayer('ns-drive-route-line')) {
      this.map.addLayer({
        id: 'ns-drive-route-line',
        type: 'line',
        source: DRIVE_ROUTE_SOURCE_ID,
        filter: ['==', ['get', 'kind'], 'drive-route-line'],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': lineColor,
          'line-width': ['interpolate', ['linear'], ['zoom'], 6, 3, 12, 5.5, 16, 8.5],
          'line-opacity': 0.96,
        },
      });
    } else {
      this.map.setPaintProperty('ns-drive-route-line', 'line-color', lineColor);
    }

    if (!this.map.getLayer('ns-drive-route-offroad-casing')) {
      this.map.addLayer({
        id: 'ns-drive-route-offroad-casing',
        type: 'line',
        source: DRIVE_ROUTE_SOURCE_ID,
        filter: ['==', ['get', 'kind'], 'drive-route-offroad-line'],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': offroadCasingColor,
          'line-width': ['interpolate', ['linear'], ['zoom'], 6, 5.5, 12, 9.5, 16, 13.5],
          'line-opacity': 0.9,
        },
      });
    } else {
      this.map.setPaintProperty('ns-drive-route-offroad-casing', 'line-color', offroadCasingColor);
    }

    if (!this.map.getLayer('ns-drive-route-offroad-line')) {
      this.map.addLayer({
        id: 'ns-drive-route-offroad-line',
        type: 'line',
        source: DRIVE_ROUTE_SOURCE_ID,
        filter: ['==', ['get', 'kind'], 'drive-route-offroad-line'],
        layout: { 'line-cap': 'butt', 'line-join': 'round' },
        paint: {
          'line-color': offroadLineColor,
          'line-width': ['interpolate', ['linear'], ['zoom'], 6, 3.2, 12, 6.0, 16, 8.8],
          'line-dasharray': [2.2, 1.4],
          'line-opacity': 0.98,
        },
      });
    } else {
      this.map.setPaintProperty('ns-drive-route-offroad-line', 'line-color', offroadLineColor);
    }

    if (!this.map.getLayer('ns-drive-wp-circle')) {
      this.map.addLayer({
        id: 'ns-drive-wp-circle',
        type: 'circle',
        source: DRIVE_ROUTE_SOURCE_ID,
        filter: ['in', ['get', 'kind'], ['literal', ['drive-wp-start', 'drive-wp-stop', 'drive-wp-end']]],
        paint: {
          'circle-radius': 9,
          'circle-color': [
            'match',
            ['get', 'kind'],
            'drive-wp-start',
            '#059669',
            'drive-wp-stop',
            '#d97706',
            '#dc2626',
          ],
          'circle-stroke-color': '#ffffff',
          'circle-stroke-width': 2.5,
        },
      });
    }

    if (!this.map.getLayer('ns-drive-wp-label')) {
      this.map.addLayer({
        id: 'ns-drive-wp-label',
        type: 'symbol',
        source: DRIVE_ROUTE_SOURCE_ID,
        filter: ['in', ['get', 'kind'], ['literal', ['drive-wp-start', 'drive-wp-stop', 'drive-wp-end']]],
        layout: {
          'text-field': ['get', 'label'],
          'text-size': 12,
          'text-offset': [0, 1.35],
          'text-anchor': 'top',
          'text-optional': true,
        },
        paint: {
          'text-color': this.theme === 'red-light' ? '#fca5a5' : '#0f172a',
          'text-halo-color': this.theme === 'red-light' ? '#000000' : '#ffffff',
          'text-halo-width': 1.8,
        },
      });
    } else {
      this.map.setPaintProperty(
        'ns-drive-wp-label',
        'text-color',
        this.theme === 'red-light' ? '#fca5a5' : '#0f172a',
      );
      this.map.setPaintProperty(
        'ns-drive-wp-label',
        'text-halo-color',
        this.theme === 'red-light' ? '#000000' : '#ffffff',
      );
    }

    this.opts.onLayersSynced?.();
  }

  destroy(): void {
    this.stopNavigation();
    this.map.off('click', this.onMapClickBound);
    this.map.off('dragstart', this.onUserGestureBound);
    this.map.off('rotatestart', this.onUserGestureBound);
    this.map.off('pitchstart', this.onUserGestureBound);
    this.map.off('zoomstart', this.onUserGestureBound);
    this.map.off('style.load', this.onStyleLoadBound);
    for (const lid of [...DRIVE_ROUTE_LAYER_IDS].reverse()) {
      if (this.map.getLayer(lid)) this.map.removeLayer(lid);
    }
    if (this.map.getSource(DRIVE_ROUTE_SOURCE_ID)) {
      this.map.removeSource(DRIVE_ROUTE_SOURCE_ID);
    }
    this.rootEl.remove();
  }

  private mountDom(): void {
    this.rootEl = document.createElement('div');
    this.rootEl.id = 'ns-drive-root';
    this.rootEl.className = 'ns-drive-root';
    this.rootEl.setAttribute('data-theme', this.theme);
    this.rootEl.setAttribute('data-gloved', String(this.glovedMode));
    this.rootEl.hidden = !this.visible;

    const closeBtnHtml = this.opts.onClose
      ? `<button type="button" class="nsd-chip-btn" data-action="close-drive" aria-label="Close Driving Mode">✕</button>`
      : '';

    this.rootEl.innerHTML = `
      <aside class="nsd-planner" id="nsd-planner" aria-label="Offline Driving Route Planner">
        <header class="nsd-planner-head">
          <div class="nsd-brand">
            <span class="nsd-brand-dot" aria-hidden="true"></span>
            <span>DRIVE NAV</span>
          </div>
          <div class="nsd-head-actions">
            <button type="button" class="nsd-chip-btn" data-action="toggle-collapse" title="Fold / unfold planner">▾</button>
            <button type="button" class="nsd-chip-btn" data-action="toggle-sat" aria-pressed="false" title="Toggle offline Satellite imagery overlay" hidden>Sat</button>
            <button type="button" class="nsd-chip-btn active" data-action="toggle-3d" aria-pressed="true" title="Toggle 3D terrain & buildings vs battery-saving 2D flat">3D</button>
            <button type="button" class="nsd-chip-btn${this.voiceEnabled ? ' active' : ''}" data-action="hud-voice" aria-pressed="${this.voiceEnabled}" title="Toggle spoken turn-by-turn voice guidance">${this.voiceEnabled ? 'Voice On' : 'Muted'}</button>
            <button type="button" class="nsd-chip-btn" data-action="toggle-units" title="Switch mi / km">${this.units === 'imperial' ? 'mi' : 'km'}</button>
            <button type="button" class="nsd-chip-btn" data-action="cycle-theme" title="Cycle Day / Night / Red OLED">${this.theme === 'day' ? 'Day' : this.theme === 'dim-night' ? 'Night' : 'Red OLED'}</button>
            ${closeBtnHtml}
          </div>
        </header>

        <div class="nsd-body">
          <div class="nsd-modes" role="group" aria-label="Travel mode">
            <button type="button" class="nsd-mode-btn active" data-mode="drive" aria-pressed="true">Drive</button>
            <button type="button" class="nsd-mode-btn" data-mode="overland" aria-pressed="false" title="4x4 High-Clearance paved + MVUM/OSM off-road trail routing">4x4</button>
            <button type="button" class="nsd-mode-btn" data-mode="bike" aria-pressed="false">Bike</button>
            <button type="button" class="nsd-mode-btn" data-mode="walk" aria-pressed="false">Walk</button>
          </div>

          <div class="nsd-vehicle-row" role="group" aria-label="Vehicle icon">
            ${DRIVE_VEHICLE_ICONS.map(
              (v) =>
                `<button type="button" class="nsd-vehicle-btn${this.vehicleIcon === v.id ? ' active' : ''}" data-vehicle-icon="${v.id}" data-testid="vehicle-icon-${v.id}" aria-pressed="${this.vehicleIcon === v.id}" title="Vehicle marker: ${v.label}">${renderVehicleIconSvg(v.id)}<span>${v.label}</span></button>`,
            ).join('')}
          </div>

          <div class="nsd-waypoints" id="nsd-waypoints"></div>

          <div class="nsd-wp-toolbar">
            <button type="button" class="nsd-text-btn" data-action="add-stop">+ Add Stop</button>
            <button type="button" class="nsd-text-btn" data-action="swap">⇅ Swap</button>
            <button type="button" class="nsd-text-btn" data-action="clear">Clear</button>
          </div>

          <div class="nsd-suggestions" id="nsd-suggestions" hidden role="listbox" aria-label="Location matches"></div>

          <div class="nsd-status" id="nsd-status" role="status">Tap map or type Start &amp; Destination</div>

          <section class="nsd-summary" id="nsd-summary" hidden aria-label="Route summary"></section>
          <div class="nsd-steps" id="nsd-steps" hidden aria-label="Turn-by-turn directions"></div>
        </div>
      </aside>

      <div class="nsd-tap-card" id="nsd-tap-card" hidden role="dialog" aria-label="Selected map point">
        <div class="nsd-tap-head">
          <strong style="font-size:14px;">Map Pin Selected</strong>
          <span class="nsd-tap-coord" id="nsd-tap-coord"></span>
          <button type="button" class="nsd-chip-btn" data-action="dismiss-tap" aria-label="Dismiss pin">✕</button>
        </div>
        <div class="nsd-tap-actions">
          <button type="button" class="nsd-btn-go" style="font-size:14px;padding:0 10px;" data-action="tap-dest">Route Here</button>
          <button type="button" class="nsd-btn-secondary" data-action="tap-start">Set Start</button>
          <button type="button" class="nsd-btn-secondary" data-action="tap-stop">+ Stop</button>
        </div>
      </div>

      <section class="nsd-hud" id="nsd-hud" hidden aria-label="Active turn-by-turn navigation">
        <div class="nsd-hud-top">
          <div class="nsd-hud-primary">
            <div class="nsd-hud-arrow" id="nsd-hud-arrow"></div>
            <div class="nsd-hud-main">
              <div class="nsd-hud-dist" id="nsd-hud-dist">—</div>
              <div class="nsd-hud-street" id="nsd-hud-street">Acquiring route…</div>
            </div>
          </div>
          <div class="nsd-hud-then" id="nsd-hud-then" hidden></div>
          <div class="nsd-hud-offroute" id="nsd-hud-offroute" hidden>
            <span id="nsd-hud-offroute-text">Off route</span>
            <button type="button" class="nsd-chip-btn" data-action="hud-reroute">Re-route</button>
          </div>
        </div>

        <div class="nsd-hud-bottom-wrap">
          <div class="nsd-hud-steps-modal" id="nsd-hud-steps-modal" hidden></div>
          <div class="nsd-hud-float-row">
            <div class="nsd-speed-pill" aria-label="Current speed">
              <span class="nsd-speed-val" id="nsd-speed-val">0</span>
              <span class="nsd-speed-unit" id="nsd-speed-unit">${this.units === 'imperial' ? 'mph' : 'km/h'}</span>
            </div>
            <button type="button" class="nsd-recenter-btn" id="nsd-recenter-btn" data-action="hud-recenter" hidden>◎ Recenter</button>
          </div>
          <div class="nsd-hud-dock">
            <div class="nsd-hud-eta-col">
              <span class="nsd-hud-rem-time" id="nsd-hud-rem-time">—</span>
              <span class="nsd-hud-rem-sub" id="nsd-hud-rem-sub">—</span>
            </div>
            <div class="nsd-hud-controls">
              <button type="button" class="nsd-hud-btn" data-action="toggle-sat" aria-pressed="false" title="Toggle offline Satellite imagery overlay" hidden>Sat</button>
              <button type="button" class="nsd-hud-btn active" data-action="toggle-3d" aria-pressed="true" title="Switch 3D terrain chase / 2D flat">3D</button>
              <button type="button" class="nsd-hud-btn${this.voiceEnabled ? ' active' : ''}" id="nsd-hud-voice" data-action="hud-voice" aria-pressed="${this.voiceEnabled}" title="Toggle spoken voice prompts">${this.voiceEnabled ? 'Voice On' : 'Muted'}</button>
              <button type="button" class="nsd-hud-btn warn" data-action="hud-detour" data-testid="btn-drive-detour" title="Road blocked ahead — detour around upcoming edges">Detour</button>
              <button type="button" class="nsd-hud-btn" data-action="hud-steps" title="View all turns">Steps</button>
              <button type="button" class="nsd-hud-btn danger" data-action="hud-exit">Exit</button>
            </div>
          </div>
        </div>
      </section>
    `;

    (this.opts.container ?? document.body).appendChild(this.rootEl);

    this.plannerEl = this.rootEl.querySelector<HTMLElement>('#nsd-planner')!;
    this.waypointsEl = this.rootEl.querySelector<HTMLElement>('#nsd-waypoints')!;
    this.suggestionsEl = this.rootEl.querySelector<HTMLElement>('#nsd-suggestions')!;
    this.statusEl = this.rootEl.querySelector<HTMLElement>('#nsd-status')!;
    this.summaryEl = this.rootEl.querySelector<HTMLElement>('#nsd-summary')!;
    this.stepsEl = this.rootEl.querySelector<HTMLElement>('#nsd-steps')!;
    this.tapCardEl = this.rootEl.querySelector<HTMLElement>('#nsd-tap-card')!;
    this.hudEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud')!;
    this.hudStepsModalEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-steps-modal')!;

    this.bindRootEvents();
  }

  private bindRootEvents(): void {
    this.rootEl.addEventListener('click', (ev) => {
      const btn = (ev.target as HTMLElement).closest<HTMLElement>(
        '[data-action], [data-mode], [data-vehicle-icon]',
      );
      if (!btn) return;

      if (btn.dataset.vehicleIcon) {
        this.setVehicleIcon(btn.dataset.vehicleIcon as DriveVehicleIcon);
        return;
      }

      if (btn.dataset.mode) {
        this.setTravelMode(btn.dataset.mode as DriveTravelMode);
        return;
      }

      switch (btn.dataset.action) {
        case 'close-drive':
          this.close();
          break;
        case 'toggle-collapse': {
          const collapsed = this.plannerEl.classList.toggle('collapsed');
          btn.textContent = collapsed ? '▸' : '▾';
          btn.setAttribute('aria-expanded', String(!collapsed));
          break;
        }
        case 'toggle-units':
          this.setUnits(this.units === 'imperial' ? 'metric' : 'imperial');
          break;
        case 'toggle-sat':
          this.setSatelliteEnabled(!this.satelliteEnabled);
          break;
        case 'toggle-3d':
          this.setView3d(!this.view3d);
          break;
        case 'cycle-theme': {
          const order: DriveTheme[] = ['day', 'dim-night', 'red-light'];
          this.setTheme(order[(order.indexOf(this.theme) + 1) % order.length]);
          break;
        }
        case 'add-stop':
          if (this.slots.length < 6) {
            this.slots.splice(this.slots.length - 1, 0, null);
            this.slotInputs.splice(this.slotInputs.length - 1, 0, '');
            this.renderWaypointRows();
          }
          break;
        case 'swap':
          if (this.slots.length >= 2) {
            this.slots.reverse();
            this.slotInputs.reverse();
            this.renderWaypointRows();
            void this.tryComputeRoute();
          }
          break;
        case 'clear':
          this.clearRoute();
          break;
        case 'dismiss-tap':
          this.tappedPoint = null;
          this.tapCardEl.hidden = true;
          break;
        case 'tap-dest':
          if (this.tappedPoint) {
            const [lon, lat] = this.tappedPoint;
            this.ensureDefaultStart();
            this.setWaypoint(this.slots.length - 1, {
              lon,
              lat,
              label: `${lat.toFixed(4)}, ${lon.toFixed(4)}`,
            });
          }
          break;
        case 'tap-start':
          if (this.tappedPoint) {
            const [lon, lat] = this.tappedPoint;
            this.setWaypoint(0, {
              lon,
              lat,
              label: `${lat.toFixed(4)}, ${lon.toFixed(4)}`,
            });
          }
          break;
        case 'tap-stop':
          if (this.tappedPoint) {
            const [lon, lat] = this.tappedPoint;
            const insertIdx = Math.max(1, this.slots.length - 1);
            if (this.slots[insertIdx - 1] === null) {
              this.setWaypoint(insertIdx - 1, { lon, lat, label: `${lat.toFixed(4)}, ${lon.toFixed(4)}` });
            } else {
              this.slots.splice(insertIdx, 0, { lon, lat, label: `${lat.toFixed(4)}, ${lon.toFixed(4)}` });
              this.slotInputs.splice(insertIdx, 0, `${lat.toFixed(4)}, ${lon.toFixed(4)}`);
              this.tappedPoint = null;
              this.tapCardEl.hidden = true;
              this.renderWaypointRows();
              void this.tryComputeRoute();
            }
          }
          break;
        case 'start-nav':
          this.startNavigation(false);
          break;
        case 'sim-nav':
          this.startNavigation(true);
          break;
        case 'toggle-steps':
          this.stepsExpanded = !this.stepsExpanded;
          this.stepsEl.hidden = !this.stepsExpanded;
          break;
        case 'export-gpx':
          this.downloadGpx();
          break;
        case 'hud-exit':
          this.stopNavigation();
          break;
        case 'hud-recenter':
          this.userPanned = false;
          this.syncRecenterBtn();
          if (this.lastProgress) {
            this.easeChaseCamera(
              this.lastProgress.snappedLon,
              this.lastProgress.snappedLat,
              this.lastProgress.routeBearingDeg,
            );
          }
          break;
        case 'hud-voice':
          this.setVoiceEnabled(!this.voiceEnabled);
          break;
        case 'hud-tbt':
          this.setTurnByTurnEnabled(!this.turnByTurnEnabled);
          break;
        case 'hud-steps':
          this.hudStepsOpen = !this.hudStepsOpen;
          this.hudStepsModalEl.hidden = !this.hudStepsOpen;
          if (this.hudStepsOpen) this.renderStepsInto(this.hudStepsModalEl);
          break;
        case 'hud-reroute':
          void this.performRerouteFromCurrentGps();
          break;
        case 'hud-detour':
          void this.triggerDetour();
          break;
      }
    });
  }

  private ensureDefaultStart(): void {
    if (this.slots[0]) return;
    if (this.lastGps) {
      this.slots[0] = {
        lon: this.lastGps.lon,
        lat: this.lastGps.lat,
        label: 'My Location',
        isCurrentLocation: true,
      };
      this.slotInputs[0] = 'My Location';
    } else {
      const c = this.map.getCenter();
      this.slots[0] = {
        lon: c.lng,
        lat: c.lat,
        label: `Map Center (${c.lat.toFixed(4)}, ${c.lng.toFixed(4)})`,
      };
      this.slotInputs[0] = this.slots[0].label;
    }
  }

  private renderWaypointRows(): void {
    this.waypointsEl.innerHTML = '';
    this.slots.forEach((_wp, idx) => {
      const isStart = idx === 0;
      const isEnd = idx === this.slots.length - 1;
      const badgeClass = isStart ? 'start' : isEnd ? 'end' : 'stop';
      const badgeLabel = isStart ? 'A' : isEnd ? 'B' : String(idx);
      const placeholder = isStart
        ? 'Start — address, place, or tap map'
        : isEnd
          ? 'Destination — address, place, or tap map'
          : `Stop ${idx} — address or tap map`;

      const row = document.createElement('div');
      row.className = `nsd-wp-row${this.pickingSlotIdx === idx ? ' picking' : ''}`;

      const badge = document.createElement('span');
      badge.className = `nsd-wp-badge ${badgeClass}`;
      badge.textContent = badgeLabel;
      row.appendChild(badge);

      const input = document.createElement('input');
      input.type = 'search';
      input.className = 'nsd-wp-input';
      input.placeholder = placeholder;
      input.value = this.slotInputs[idx] ?? '';
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.setAttribute('data-slot-input', String(idx));
      input.setAttribute('aria-label', isStart ? 'Start location' : isEnd ? 'Destination' : `Stop ${idx}`);

      input.addEventListener('focus', () => {
        if (!input.value.trim()) {
          this.renderRecentsDropdown(idx);
        } else {
          this.scheduleSearch(idx, input.value);
        }
      });

      input.addEventListener('input', () => {
        this.slotInputs[idx] = input.value;
        this.slots[idx] = null;
        this.scheduleSearch(idx, input.value);
      });

      input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          const first = this.suggestionsEl.querySelector<HTMLButtonElement>('.nsd-sug-item');
          if (first) first.click();
        }
      });

      row.appendChild(input);

      if (isStart) {
        const gpsBtn = document.createElement('button');
        gpsBtn.type = 'button';
        gpsBtn.className = 'nsd-icon-btn';
        gpsBtn.title = 'Use current GPS location';
        gpsBtn.setAttribute('aria-label', 'Use current GPS location');
        gpsBtn.textContent = '◎';
        gpsBtn.addEventListener('click', () => this.useCurrentGpsForStart());
        row.appendChild(gpsBtn);
      }

      const pinBtn = document.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = `nsd-icon-btn${this.pickingSlotIdx === idx ? ' active' : ''}`;
      pinBtn.title = 'Tap map to set point';
      pinBtn.setAttribute('aria-label', `Pick ${isStart ? 'start' : isEnd ? 'destination' : 'stop'} on map`);
      pinBtn.textContent = '📍';
      pinBtn.addEventListener('click', () => {
        this.pickingSlotIdx = this.pickingSlotIdx === idx ? null : idx;
        this.suggestionsEl.hidden = true;
        this.renderWaypointRows();
        this.updateStatusBar(
          this.pickingSlotIdx !== null
            ? `Tap anywhere on the map to set ${isStart ? 'Start' : isEnd ? 'Destination' : `Stop ${idx}`}`
            : undefined,
        );
      });
      row.appendChild(pinBtn);

      if (!isStart && !isEnd) {
        const remBtn = document.createElement('button');
        remBtn.type = 'button';
        remBtn.className = 'nsd-icon-btn';
        remBtn.title = 'Remove stop';
        remBtn.setAttribute('aria-label', `Remove stop ${idx}`);
        remBtn.textContent = '✕';
        remBtn.addEventListener('click', () => {
          this.slots.splice(idx, 1);
          this.slotInputs.splice(idx, 1);
          this.renderWaypointRows();
          void this.tryComputeRoute();
        });
        row.appendChild(remBtn);
      }

      this.waypointsEl.appendChild(row);
    });
  }

  private useCurrentGpsForStart(): void {
    if (this.lastGps) {
      this.setWaypoint(0, {
        lon: this.lastGps.lon,
        lat: this.lastGps.lat,
        label: 'My Location',
        isCurrentLocation: true,
      });
      return;
    }
    if (typeof navigator === 'undefined' || !navigator.geolocation) {
      this.updateStatusBar('GPS unavailable in this browser — tap map or type Start', 'warn');
      return;
    }
    this.updateStatusBar('Getting GPS fix…');
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        this.lastGps = {
          lat: pos.coords.latitude,
          lon: pos.coords.longitude,
          speedMps: pos.coords.speed,
          heading: pos.coords.heading,
        };
        this.setWaypoint(0, {
          lon: pos.coords.longitude,
          lat: pos.coords.latitude,
          label: 'My Location',
          isCurrentLocation: true,
        });
      },
      () => {
        this.updateStatusBar('Could not get GPS fix — tap map or type Start', 'warn');
      },
      { enableHighAccuracy: true, timeout: 8000 },
    );
  }

  private scheduleSearch(slotIdx: number, raw: string): void {
    if (this.searchTimer) clearTimeout(this.searchTimer);
    const trimmed = raw.trim();
    if (trimmed.length < 2) {
      this.renderRecentsDropdown(slotIdx);
      return;
    }
    this.suggestionsEl.hidden = true;
    this.suggestionsEl.innerHTML = '';
    this.searchTimer = setTimeout(() => {
      void this.executeSearch(slotIdx, trimmed);
    }, 90);
  }

  private async executeSearch(slotIdx: number, query: string): Promise<void> {
    const seq = ++this.searchSeq;
    const center = this.map.getCenter();
    const results = await this.geocoder.search(query, {
      limit: 10,
      biasCenter: [center.lng, center.lat],
    });
    if (seq !== this.searchSeq) return;
    this.renderSuggestions(slotIdx, results, query);
  }

  private renderSuggestions(slotIdx: number, results: GeocodeResult[], query = ''): void {
    this.suggestionsEl.innerHTML = '';
    if (results.length === 0) {
      const cleanQ = query.trim();
      if (!cleanQ) {
        this.suggestionsEl.hidden = true;
        return;
      }
      const empty = document.createElement('div');
      empty.className = 'nsd-sug-empty';
      empty.setAttribute('role', 'status');
      const isStart = slotIdx === 0;
      const isEnd = slotIdx === this.slots.length - 1;
      const slotLabel = isStart ? 'Start' : isEnd ? 'Destination' : `Stop ${slotIdx}`;
      empty.innerHTML = `
        <div class="nsd-sug-empty-title">No offline match for “${escapeHtml(cleanQ)}”</div>
        <div class="nsd-sug-empty-hint">Download a state Addresses or Routing pack in Layer Store, tap 📍 to pick on map, or enter lat, lon.</div>
        <div class="nsd-sug-empty-actions">
          ${this.opts.onRequestPacks ? '<button type="button" class="nsd-sug-cta" data-act="get-packs">Get Packs</button>' : ''}
          <button type="button" class="nsd-sug-cta nsd-sug-cta-secondary" data-act="pick-map">📍 Pick on Map</button>
        </div>
      `;
      empty.querySelector<HTMLButtonElement>('[data-act="get-packs"]')?.addEventListener('click', () => {
        this.suggestionsEl.hidden = true;
        this.opts.onRequestPacks?.('Addresses');
      });
      empty.querySelector<HTMLButtonElement>('[data-act="pick-map"]')?.addEventListener('click', () => {
        this.pickingSlotIdx = slotIdx;
        this.suggestionsEl.hidden = true;
        this.renderWaypointRows();
        this.updateStatusBar(`Tap anywhere on the map to set ${slotLabel}`);
      });
      this.suggestionsEl.appendChild(empty);
      this.suggestionsEl.hidden = false;
      return;
    }
    for (const item of results) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'nsd-sug-item';
      btn.setAttribute('role', 'option');
      const distText =
        typeof item.distanceM === 'number' ? formatDistance(item.distanceM, this.units) : '';
      btn.innerHTML = `
        <div class="nsd-sug-main">
          <div class="nsd-sug-title">${escapeHtml(item.label)}</div>
          <div class="nsd-sug-sub">${escapeHtml(item.subtitle)}</div>
        </div>
        ${distText ? `<span class="nsd-sug-dist">${escapeHtml(distText)}</span>` : ''}
      `;
      btn.addEventListener('click', () => {
        this.saveRecent({ label: item.label, subtitle: item.subtitle, lat: item.lat, lon: item.lon });
        this.setWaypoint(slotIdx, {
          lon: item.lon,
          lat: item.lat,
          label: item.label,
          subtitle: item.subtitle,
        });
      });
      this.suggestionsEl.appendChild(btn);
    }
    this.suggestionsEl.hidden = false;
  }

  private loadRecents(): RecentDestination[] {
    try {
      const raw = localStorage.getItem(RECENT_STORAGE_KEY);
      if (!raw) return [];
      const arr = JSON.parse(raw);
      return Array.isArray(arr) ? arr.slice(0, 6) : [];
    } catch {
      return [];
    }
  }

  private saveRecent(item: RecentDestination): void {
    try {
      const cur = this.loadRecents().filter(
        (r) => !(r.label === item.label && Math.abs(r.lat - item.lat) < 1e-4),
      );
      cur.unshift(item);
      localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(cur.slice(0, 6)));
    } catch {
      // ignore storage quota errors
    }
  }

  private renderRecentsDropdown(slotIdx: number): void {
    const recents = this.loadRecents();
    if (recents.length === 0) {
      this.suggestionsEl.hidden = true;
      return;
    }
    const items: GeocodeResult[] = recents.map((r, i) => ({
      id: `recent:${i}`,
      label: r.label,
      subtitle: r.subtitle || 'Recent',
      lat: r.lat,
      lon: r.lon,
      kind: 'place',
      score: 100 - i,
      sourceId: 'recent',
    }));
    this.renderSuggestions(slotIdx, items);
  }

  private handleMapClick(e: maplibregl.MapMouseEvent): void {
    if (!this.visible || this.navActive) return;
    const lon = e.lngLat.lng;
    const lat = e.lngLat.lat;

    if (this.pickingSlotIdx !== null) {
      const idx = this.pickingSlotIdx;
      this.setWaypoint(idx, {
        lon,
        lat,
        label: `${lat.toFixed(4)}, ${lon.toFixed(4)}`,
      });
      return;
    }

    // Defer to POI Popout Side Pane when the user taps a visible POI marker
    try {
      const poiHitLayers = (this.map.getStyle()?.layers ?? [])
        .map((l) => l.id)
        .filter((id) => id.startsWith('ns-drive-pois-'))
        .filter((id) => this.map.getLayoutProperty(id, 'visibility') !== 'none');
      if (poiHitLayers.length > 0) {
        const pad = 16;
        const hits = this.map.queryRenderedFeatures(
          [
            [e.point.x - pad, e.point.y - pad],
            [e.point.x + pad, e.point.y + pad],
          ],
          { layers: poiHitLayers },
        );
        if (hits.length > 0) {
          this.tappedPoint = null;
          this.tapCardEl.hidden = true;
          return;
        }
      }
    } catch {
      // ignore style query errors
    }

    this.tappedPoint = [lon, lat];
    const coordEl = this.tapCardEl.querySelector<HTMLElement>('#nsd-tap-coord');
    if (coordEl) coordEl.textContent = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
    this.tapCardEl.hidden = false;
  }

  private updateStatusBar(customMsg?: string, tone?: 'warn' | 'error'): void {
    this.statusEl.className = `nsd-status${tone ? ` ${tone}` : ''}`;
    if (customMsg) {
      this.statusEl.textContent = customMsg;
      return;
    }
    const rStats = this.router.getStats();
    const gStats = this.geocoder.getArchiveCounts();
    const tStats = this.hybridRouter.getTrailStats();
    if (rStats.archiveCount === 0 && !tStats.ready) {
      this.statusEl.className = 'nsd-status warn';
      this.statusEl.textContent =
        'No offline routing pack mounted — add a state Routing pack (or StreetZIM) in Layer Store.';
      return;
    }
    const parts: string[] = [];
    if (rStats.archiveCount > 0) parts.push(`${rStats.archiveCount} routing`);
    if (tStats.ready) parts.push(`4x4 trails`);
    if (gStats.addresses > 0) parts.push(`${gStats.addresses} addr`);
    if (rStats.sharedBorderCells > 0) parts.push(`${rStats.sharedBorderCells} border cells`);
    this.statusEl.textContent = `Offline ready · ${parts.join(' · ')} · Tap map or type locations`;
  }

  async tryComputeRoute(): Promise<DriveRouteResult | null> {
    const valid = this.slots.filter((s): s is DriveWaypoint => s !== null);
    if (valid.length < 2) return null;

    if (!this.hybridRouter.isReady) {
      this.updateStatusBar(
        'Cannot route yet — mount a nosignal_routing_us_*.zim or StreetZIM pack first.',
        'warn',
      );
      return null;
    }

    const seq = ++this.routeSeq;
    this.updateStatusBar('Calculating offline route…');
    const result = await this.hybridRouter.planRoute(valid, this.travelMode, (msg) => {
      if (seq === this.routeSeq) {
        this.updateStatusBar(msg);
      }
    });
    if (seq !== this.routeSeq) {
      return null;
    }

    if (!result) {
      this.route = null;
      this.summaryEl.hidden = true;
      this.stepsEl.hidden = true;
      this.syncRouteLayers();
      this.updateStatusBar(
        'No road route found between points (check installed state packs or highway backbone).',
        'error',
      );
      return null;
    }

    this.route = result;
    this.syncRouteLayers();
    this.fitMapToRoute(result);
    this.renderSummary();
    this.updateStatusBar(
      `Route ready in ${result.computeMs} ms · ${result.maneuvers.length} turns · 100% offline`,
    );
    return result;
  }

  private fitMapToRoute(route: DriveRouteResult): void {
    if (route.coordinates.length === 0) return;
    const bounds = new maplibregl.LngLatBounds(route.coordinates[0], route.coordinates[0]);
    for (const c of route.coordinates) bounds.extend(c);
    const isWide = typeof window !== 'undefined' && window.innerWidth > 760;
    this.map.fitBounds(bounds, {
      padding: isWide
        ? { top: 60, right: 60, bottom: 60, left: 440 }
        : { top: 240, right: 40, bottom: 80, left: 40 },
      maxZoom: 16,
      duration: 650,
    });
  }

  private renderSummary(): void {
    if (!this.route) {
      this.summaryEl.hidden = true;
      this.stepsEl.hidden = true;
      return;
    }
    const r = this.route;
    const eta = new Date(Date.now() + r.durationS * 1000);
    const packBadges = r.archivesUsed
      .map((id) => `<span class="nsd-pack-tag">${escapeHtml(id.replace(/^nosignal_routing_/, '').replace(/_20\d\d-\d\d$/, '').toUpperCase())}</span>`)
      .join('');

    const elevParts: string[] = [];
    if (typeof r.ascentM === 'number' && Number.isFinite(r.ascentM)) {
      let gainStr = `+${formatElevationDelta(r.ascentM, this.units)}`;
      if (typeof r.descentM === 'number' && Number.isFinite(r.descentM) && r.descentM > 0) {
        gainStr += ` / -${formatElevationDelta(r.descentM, this.units)}`;
      }
      elevParts.push(gainStr);
    }
    if (typeof r.maxGradePct === 'number' && Number.isFinite(r.maxGradePct) && r.maxGradePct > 0) {
      elevParts.push(`Max ${r.maxGradePct.toFixed(1)}% grade`);
    }
    const elevPillHtml =
      elevParts.length > 0
        ? `<span class="nsd-elev-pill" data-testid="drive-elev-pill">${escapeHtml(elevParts.join(' · '))}</span>`
        : '';
    const offroadBadgeHtml = r.hasOffroadLeg
      ? `<span class="nsd-offroad-badge" data-testid="drive-offroad-badge">Off-Road 4x4${
          typeof r.offroadDistM === 'number' && r.offroadDistM > 0
            ? ` · ${escapeHtml(formatDistance(r.offroadDistM, this.units))}`
            : ''
        }</span>`
      : '';
    const telemetryRowHtml =
      elevPillHtml || offroadBadgeHtml
        ? `<div class="nsd-telemetry-row">${offroadBadgeHtml}${elevPillHtml}</div>`
        : '';

    this.summaryEl.innerHTML = `
      <div class="nsd-summary-metrics">
        <div>
          <div class="nsd-metric-dur">${escapeHtml(formatDuration(r.durationS))}</div>
          <div class="nsd-metric-eta">ETA ${escapeHtml(formatEta(eta))}</div>
        </div>
        <div class="nsd-metric-dist">${escapeHtml(formatDistance(r.distanceM, this.units))}</div>
      </div>
      ${telemetryRowHtml}
      ${packBadges ? `<div class="nsd-pack-tags">${packBadges}</div>` : ''}
      <div class="nsd-cta-row">
        <button type="button" class="nsd-btn-go" data-action="start-nav" data-testid="btn-drive-start">▶ Start Navigation</button>
        <button type="button" class="nsd-btn-secondary" data-action="sim-nav" data-testid="btn-drive-simulate" title="Preview live turn-by-turn simulation">Demo</button>
      </div>
      <div class="nsd-action-strip">
        <button type="button" class="nsd-btn-secondary" style="min-height:44px;" data-action="toggle-steps">Steps (${r.maneuvers.length})</button>
        <button type="button" class="nsd-btn-secondary" style="min-height:44px;" data-action="export-gpx">GPX</button>
        <button type="button" class="nsd-btn-secondary" style="min-height:44px;" data-action="clear">Reset</button>
      </div>
    `;
    this.summaryEl.hidden = false;
    this.renderStepsInto(this.stepsEl);
    this.stepsEl.hidden = !this.stepsExpanded;
  }

  private renderStepsInto(container: HTMLElement): void {
    if (!this.route) {
      container.innerHTML = '';
      return;
    }
    container.innerHTML = '';
    for (const m of this.route.maneuvers) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'nsd-step-row';
      btn.innerHTML = `
        <span class="nsd-step-icon">${renderManeuverSvg(m.kind)}</span>
        <span class="nsd-step-text">${escapeHtml(m.instruction)}</span>
        <span class="nsd-step-dist">${m.distanceM > 0 ? escapeHtml(formatDistance(m.distanceM, this.units)) : ''}</span>
      `;
      btn.addEventListener('click', () => {
        this.map.easeTo({ center: [m.lon, m.lat], zoom: 16.5, duration: 500 });
        if (this.navActive) {
          this.userPanned = true;
          this.syncRecenterBtn();
          this.hudStepsOpen = false;
          this.hudStepsModalEl.hidden = true;
        }
      });
      container.appendChild(btn);
    }
  }

  clearRoute(): void {
    this.routeSeq++;
    this.hybridRouter.cancelActive();
    this.hybridRouter.clearAvoidedEdges();
    this.stopNavigation();
    this.slots = [null, null];
    this.slotInputs = ['', ''];
    this.pickingSlotIdx = null;
    this.tappedPoint = null;
    this.route = null;
    this.stepsExpanded = false;
    this.summaryEl.hidden = true;
    this.stepsEl.hidden = true;
    this.suggestionsEl.hidden = true;
    this.tapCardEl.hidden = true;
    this.renderWaypointRows();
    this.syncRouteLayers();
    this.updateStatusBar();
  }

  startNavigation(simulate = false): void {
    if (!this.route) return;
    this.stopNavigation();

    this.navActive = true;
    this.simulating = simulate;
    this.userPanned = false;
    this.offRouteSinceMs = 0;
    this.lastSpokenKey = '';
    this.plannerEl.hidden = true;
    this.tapCardEl.hidden = true;
    this.hudEl.hidden = false;
    document.body.classList.add('nsd-nav-active');
    this.hudStepsOpen = false;
    this.hudStepsModalEl.hidden = true;
    this.syncRecenterBtn();

    this.ensureGpsMarker();
    void this.acquireWakeLock();

    const startPt = this.route.coordinates[0];
    this.applyGpsFix(startPt[1], startPt[0], simulate ? 16 : 0, this.route.maneuvers[0]?.bearingAfterDeg ?? 0);

    if (simulate) {
      this.simDistM = 0;
      const speedMps =
        this.travelMode === 'drive'
          ? 22
          : this.travelMode === 'overland'
            ? 16
            : this.travelMode === 'bike'
              ? 6
              : 2;
      this.simTimer = setInterval(() => {
        if (!this.navActive || !this.route) return;
        this.simDistM += speedMps * 0.5;
        const sample = this.sampleAlongRoute(this.route, this.simDistM);
        this.applyGpsFix(sample.lat, sample.lon, speedMps, sample.bearingDeg);
        if (this.simDistM >= this.route.distanceM) {
          if (this.simTimer) clearInterval(this.simTimer);
          this.simTimer = null;
        }
      }, 500);
    } else if (typeof navigator !== 'undefined' && navigator.geolocation) {
      this.gpsWatchId = navigator.geolocation.watchPosition(
        (pos) => {
          this.applyGpsFix(
            pos.coords.latitude,
            pos.coords.longitude,
            pos.coords.speed,
            pos.coords.heading,
          );
        },
        () => {
          const offEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-offroute');
          const txtEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-offroute-text');
          if (offEl && txtEl) {
            txtEl.textContent = 'Waiting for GPS signal…';
            offEl.hidden = false;
          }
        },
        { enableHighAccuracy: true, maximumAge: 1000, timeout: 10000 },
      );
    }
  }

  stopNavigation(): void {
    this.navActive = false;
    this.simulating = false;
    if (this.simTimer) {
      clearInterval(this.simTimer);
      this.simTimer = null;
    }
    if (this.gpsWatchId !== null && typeof navigator !== 'undefined' && navigator.geolocation) {
      navigator.geolocation.clearWatch(this.gpsWatchId);
      this.gpsWatchId = null;
    }
    if (this.gpsMarker) {
      this.gpsMarker.remove();
      this.gpsMarker = null;
    }
    if (this.wakeLock) {
      void this.wakeLock.release().catch(() => {});
      this.wakeLock = null;
    }
    this.hudEl.hidden = true;
    document.body.classList.remove('nsd-nav-active');
    this.hudStepsOpen = false;
    this.hudStepsModalEl.hidden = true;
    if (this.visible) {
      this.plannerEl.hidden = false;
    }
    try {
      this.map.easeTo({ pitch: 0, bearing: 0, duration: 400 });
    } catch {
      // ignore if map disposed
    }
  }

  /** External GPS injection hook (for Capacitor Geolocation or automated tests). */
  public applyGpsFix(
    lat: number,
    lon: number,
    speedMps: number | null = null,
    headingDeg: number | null = null,
  ): GpsRouteProgress | null {
    this.lastGps = { lat, lon, speedMps, heading: headingDeg };
    this.opts.onGpsUpdate?.(lat, lon, speedMps, headingDeg);
    if (!this.navActive || !this.route) return null;

    const prog = projectGpsOntoRoute(this.route, lat, lon);
    this.lastProgress = prog;

    const vehicleHeading =
      headingDeg !== null && Number.isFinite(headingDeg) && (speedMps ?? 0) > 0.5
        ? headingDeg
        : prog.routeBearingDeg;

    if (this.gpsMarker) {
      this.gpsMarker.setLngLat([prog.isOffRoute ? lon : prog.snappedLon, prog.isOffRoute ? lat : prog.snappedLat]);
      this.gpsMarker.setRotation(vehicleHeading);
    }

    this.renderHudProgress(prog, speedMps);
    this.maybeSpeakManeuver(prog);

    if (!this.userPanned) {
      const bearing =
        headingDeg !== null && Number.isFinite(headingDeg) && (speedMps ?? 0) > 1.5
          ? headingDeg
          : prog.routeBearingDeg;
      this.easeChaseCamera(
        prog.isOffRoute ? lon : prog.snappedLon,
        prog.isOffRoute ? lat : prog.snappedLat,
        bearing,
      );
    }

    // Off-route banner + 6-second auto-reroute
    const offEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-offroute');
    const txtEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-offroute-text');
    if (prog.isOffRoute && !this.simulating) {
      const now = Date.now();
      if (this.offRouteSinceMs === 0) this.offRouteSinceMs = now;
      if (offEl && txtEl) {
        txtEl.textContent = `Off route (${formatDistance(prog.crossTrackM, this.units)})`;
        offEl.hidden = false;
      }
      if (now - this.offRouteSinceMs > 6000 && !this.rerouteInFlight) {
        void this.performRerouteFromCurrentGps();
      }
    } else {
      this.offRouteSinceMs = 0;
      if (offEl) offEl.hidden = true;
    }

    return prog;
  }

  private renderHudProgress(prog: GpsRouteProgress, speedMps: number | null): void {
    const arrowEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-arrow');
    const distEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-dist');
    const streetEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-street');
    const thenEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-then');
    const remTimeEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-rem-time');
    const remSubEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-rem-sub');
    const speedValEl = this.rootEl.querySelector<HTMLElement>('#nsd-speed-val');
    const speedUnitEl = this.rootEl.querySelector<HTMLElement>('#nsd-speed-unit');

    if (arrowEl) {
      arrowEl.innerHTML = renderManeuverSvg(prog.currentManeuver.kind);
      arrowEl.classList.toggle('offroad', prog.currentManeuver.kind === 'offroad-transition');
    }
    if (distEl) {
      distEl.textContent = prog.hasArrived
        ? 'Arrived'
        : formatDistance(prog.distToNextTurnM, this.units);
    }
    if (streetEl) streetEl.textContent = prog.currentManeuver.instruction;

    if (thenEl) {
      if (prog.nextManeuver && !prog.hasArrived) {
        thenEl.innerHTML = `<span style="opacity:0.75">Then</span><span style="width:18px;height:18px;display:inline-flex;">${renderManeuverSvg(prog.nextManeuver.kind)}</span><span>${escapeHtml(prog.nextManeuver.instruction)}</span>`;
        thenEl.hidden = false;
      } else {
        thenEl.hidden = true;
      }
    }

    if (remTimeEl) {
      remTimeEl.textContent = prog.hasArrived ? 'Arrived' : formatDuration(prog.remainingSec);
    }
    if (remSubEl) {
      remSubEl.textContent = prog.hasArrived
        ? prog.currentManeuver.roadName
        : `${formatDistance(prog.remainingDistM, this.units)} · ETA ${formatEta(prog.eta)}`;
    }
    if (speedValEl && speedUnitEl) {
      const mps = speedMps !== null && Number.isFinite(speedMps) && speedMps >= 0 ? speedMps : 0;
      const val = this.units === 'imperial' ? Math.round(mps * 2.23694) : Math.round(mps * 3.6);
      speedValEl.textContent = String(val);
      speedUnitEl.textContent = this.units === 'imperial' ? 'mph' : 'km/h';
    }
  }

  private maybeSpeakManeuver(prog: GpsRouteProgress): void {
    if (!this.turnByTurnEnabled || !this.voiceEnabled || typeof window === 'undefined' || !('speechSynthesis' in window)) return;
    const m = prog.currentManeuver;
    let bucket = '';
    if (prog.hasArrived) bucket = 'arrived';
    else if (prog.distToNextTurnM < 45) bucket = 'now';
    else if (prog.distToNextTurnM < 320 && prog.distToNextTurnM > 140) bucket = 'near';
    else return;

    const key = `${m.index}:${bucket}`;
    if (key === this.lastSpokenKey) return;
    this.lastSpokenKey = key;

    const phrase =
      bucket === 'arrived'
        ? m.instruction
        : bucket === 'now'
          ? m.instruction
          : `In ${formatDistance(prog.distToNextTurnM, this.units)}, ${m.instruction}`;
    try {
      window.speechSynthesis.cancel();
      const utt = new SpeechSynthesisUtterance(phrase);
      utt.rate = 1.02;
      window.speechSynthesis.speak(utt);
    } catch {
      // ignore speech errors in headless/restricted WebViews
    }
  }

  /**
   * 1-tap `Detour` (Road Blocked) action: blacklists upcoming edges ahead of the
   * vehicle and immediately reroutes while preserving all unvisited intermediate stops.
   */
  public async triggerDetour(lookaheadM = 450): Promise<DriveRouteResult | null> {
    if (!this.route) return null;
    const distAlongM = this.lastProgress?.distAlongM ?? (this.simulating ? this.simDistM : 0);
    const blockedKeys = this.hybridRouter.avoidUpcomingEdges(this.route, distAlongM, lookaheadM);
    if (blockedKeys.length === 0) {
      this.opts.onToast?.('No upcoming road segment to detour');
      return null;
    }

    if (!this.lastGps) {
      const pt = this.route.coordinates[0];
      if (pt) {
        this.lastGps = { lat: pt[1], lon: pt[0], speedMps: 0, heading: 0 };
      }
    }

    const rerouted = await this.performRerouteFromCurrentGps('Calculating detour around blocked road…');
    if (rerouted) {
      if (this.simulating) {
        this.simDistM = 0;
      }
      this.opts.onToast?.('Detour ready — avoiding blocked road ahead');
      return rerouted;
    }
    this.opts.onToast?.('No alternate detour route available');
    return null;
  }

  private collectRemainingWaypoints(route: DriveRouteResult, distAlongM: number): DriveWaypoint[] {
    if (route.waypoints.length <= 2) {
      return [route.waypoints[route.waypoints.length - 1]];
    }
    const intermediates = route.waypoints.slice(1, -1);
    const finalDest = route.waypoints[route.waypoints.length - 1];
    const remaining: DriveWaypoint[] = [];
    const stopManeuvers = route.maneuvers.filter((m) => m.kind === 'stop');

    if (stopManeuvers.length === intermediates.length) {
      for (let i = 0; i < intermediates.length; i++) {
        if (stopManeuvers[i].cumulativeDistM > distAlongM + 35) {
          remaining.push(intermediates[i]);
        }
      }
    } else {
      // Fallback: estimate cumulative distance along route.coordinates for each intermediate stop
      const cumDists: number[] = [0];
      for (let i = 1; i < route.coordinates.length; i++) {
        cumDists.push(
          cumDists[i - 1] +
            haversineMeters(
              route.coordinates[i - 1][1],
              route.coordinates[i - 1][0],
              route.coordinates[i][1],
              route.coordinates[i][0],
            ),
        );
      }
      for (const wp of intermediates) {
        let bestD = Infinity;
        let bestAlong = 0;
        for (let i = 0; i < route.coordinates.length; i++) {
          const d = haversineMeters(wp.lat, wp.lon, route.coordinates[i][1], route.coordinates[i][0]);
          if (d < bestD) {
            bestD = d;
            bestAlong = cumDists[i];
          }
        }
        if (bestAlong > distAlongM + 35) {
          remaining.push(wp);
        }
      }
    }

    remaining.push(finalDest);
    return remaining;
  }

  private async performRerouteFromCurrentGps(
    bannerText = 'Re-routing…',
  ): Promise<DriveRouteResult | null> {
    if (!this.lastGps || !this.route || this.rerouteInFlight) return null;
    this.rerouteInFlight = true;
    const offEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-offroute');
    const txtEl = this.rootEl.querySelector<HTMLElement>('#nsd-hud-offroute-text');
    if (offEl && txtEl) {
      txtEl.textContent = bannerText;
      offEl.hidden = false;
    }
    try {
      const distAlongM = this.lastProgress?.distAlongM ?? (this.simulating ? this.simDistM : 0);
      const remainingTargets = this.collectRemainingWaypoints(this.route, distAlongM);
      const next = await this.hybridRouter.planRoute(
        [
          { lon: this.lastGps.lon, lat: this.lastGps.lat, label: 'My Location', isCurrentLocation: true },
          ...remainingTargets,
        ],
        this.travelMode,
      );
      if (next) {
        this.route = next;
        this.syncRouteLayers();
        this.renderSummary();
        this.offRouteSinceMs = 0;
        this.lastSpokenKey = '';
        if (offEl) offEl.hidden = true;
        this.applyGpsFix(this.lastGps.lat, this.lastGps.lon, this.lastGps.speedMps, this.lastGps.heading);
        return next;
      }
      if (txtEl) txtEl.textContent = 'No alternate route found';
      return null;
    } finally {
      this.rerouteInFlight = false;
    }
  }

  private sampleAlongRoute(
    route: DriveRouteResult,
    targetDistM: number,
  ): { lon: number; lat: number; bearingDeg: number } {
    let accum = 0;
    const coords = route.coordinates;
    for (let i = 0; i < coords.length - 1; i++) {
      const [lon0, lat0] = coords[i];
      const [lon1, lat1] = coords[i + 1];
      const d = haversineMeters(lat0, lon0, lat1, lon1);
      if (accum + d >= targetDistM && d > 0) {
        const t = Math.max(0, Math.min(1, (targetDistM - accum) / d));
        const lon = lon0 + t * (lon1 - lon0);
        const lat = lat0 + t * (lat1 - lat0);
        const b = Math.atan2(
          Math.sin(((lon1 - lon0) * Math.PI) / 180) * Math.cos((lat1 * Math.PI) / 180),
          Math.cos((lat0 * Math.PI) / 180) * Math.sin((lat1 * Math.PI) / 180) -
            Math.sin((lat0 * Math.PI) / 180) *
              Math.cos((lat1 * Math.PI) / 180) *
              Math.cos(((lon1 - lon0) * Math.PI) / 180),
        );
        return { lon, lat, bearingDeg: ((b * 180) / Math.PI + 360) % 360 };
      }
      accum += d;
    }
    const last = coords[coords.length - 1];
    return { lon: last[0], lat: last[1], bearingDeg: 0 };
  }

  private easeChaseCamera(lon: number, lat: number, bearing: number): void {
    const zoom =
      this.travelMode === 'drive'
        ? 16.6
        : this.travelMode === 'overland'
          ? 16.4
          : this.travelMode === 'bike'
            ? 17.2
            : 17.8;
    const pitch = !this.view3d
      ? 0
      : this.travelMode === 'drive' || this.travelMode === 'overland'
        ? 58
        : 48;
    this.map.easeTo({
      center: [lon, lat],
      zoom,
      pitch,
      bearing,
      duration: 450,
      easing: (t) => t,
    });
  }

  private ensureGpsMarker(): void {
    if (this.gpsMarker) return;
    const el = document.createElement('div');
    el.className = 'nsd-gps-puck';
    el.setAttribute('data-testid', 'drive-gps-puck');
    el.setAttribute('data-vehicle-icon', this.vehicleIcon);
    el.innerHTML = renderVehicleIconSvg(this.vehicleIcon);
    const start = this.route?.coordinates[0] ?? [0, 0];
    this.gpsMarker = new maplibregl.Marker({
      element: el,
      rotationAlignment: 'map',
      pitchAlignment: 'map',
    })
      .setLngLat(start)
      .addTo(this.map);
  }

  private syncRecenterBtn(): void {
    const btn = this.rootEl.querySelector<HTMLButtonElement>('#nsd-recenter-btn');
    if (btn) btn.hidden = !this.userPanned;
  }

  private async acquireWakeLock(): Promise<void> {
    try {
      const nav = navigator as unknown as { wakeLock?: { request?: (t: string) => Promise<{ release: () => Promise<void> }> } };
      if (nav.wakeLock?.request) {
        this.wakeLock = await nav.wakeLock.request('screen');
      }
    } catch {
      // optional Wake Lock
    }
  }

  private downloadGpx(): void {
    if (!this.route) return;
    const xml = buildDriveRouteGpx(this.route);
    const blob = new Blob([xml], { type: 'application/gpx+xml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `nosignal-drive-${new Date().toISOString().slice(0, 10)}.gpx`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(url);
      a.remove();
    }, 1000);
    this.opts.onToast?.('Exported GPX route');
  }
}
