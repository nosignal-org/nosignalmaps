/**
 * NoSignalMaps Drive Phase 2:
 * - Toggleable POIs MapLibre overlay (`PoisZimBridge` + GeoJSON + category filter chips)
 * - Offline Wikivoyage/Wikipedia Popout Side Pane (Clean Reader View + sandboxed iframe + TTS)
 * - Guided Tour Builder (`localStorage` persistence, Wikivoyage itinerary import, JSON/GPX export)
 * - Proximity Audio Guide (`onGpsFix` 800 m trigger + >10 mph Passenger Mode safety lock)
 */

import type { Feature, FeatureCollection, Point } from 'geojson';
import type * as maplibregl from 'maplibre-gl';
import { exportGpx } from '../gpx_kml_io';
import { PoisZimBridge } from '../pois_bridge';
import {
  WikiGuideService,
  isGenericPoiTitle,
  resolveSameOriginUrl,
  type ParsedWikivoyageItinerary,
  type WikiGuideArticle,
} from './wiki_guide';

export type DrivePoiCategory = 'landmarks' | 'trailheads' | 'campgrounds' | 'fuel' | 'towns';

export type DrivePoiTheme = 'day' | 'dim-night' | 'red-light';

export interface DriveTourWaypoint {
  id: string;
  name: string;
  lat: number;
  lon: number;
  category?: DrivePoiCategory;
  elevM?: number | null;
  description?: string;
  wikivoyage?: string;
  wikipedia?: string;
  articleUrl?: string | null;
}

export interface DrivePoiFeature {
  id: string;
  name: string;
  lat: number;
  lon: number;
  category: DrivePoiCategory;
  rawCategory: string;
  subcategory: string;
  elevM: number | null;
  sourceDataset: string;
  attribution: string;
  wikivoyage?: string;
  wikipedia?: string;
  tags?: Record<string, unknown>;
  tags_json?: string;
  description?: string;
}

export interface SavedDriveTour {
  id: string;
  name: string;
  createdAt: string;
  updatedAt: string;
  sourceArticleUrl?: string | null;
  stops: DriveTourWaypoint[];
}

export interface ProximityTriggerEvent {
  stopId: string;
  name: string;
  lat: number;
  lon: number;
  distanceM: number;
  summary: string;
  source: 'tour-stop' | 'poi';
  spoke: boolean;
  articleUrl: string | null;
}

export interface GpsFixProximityResult {
  speedMph: number;
  motionLocked: boolean;
  triggered: ProximityTriggerEvent | null;
}

export interface DrivePoiTourOptions {
  onRouteHere?: (wp: DriveTourWaypoint) => void;
  onAddTourStop?: (wp: DriveTourWaypoint) => void;
  onStartTour?: (waypoints: DriveTourWaypoint[]) => void;
  speakText?: (text: string, meta?: { title?: string; kind?: 'manual' | 'proximity' }) => void;
  poisBridge?: PoisZimBridge;
  poiGeoJson?: FeatureCollection;
  poiMapConfigUrls?: string[];
  wikiGuide?: WikiGuideService;
  baseUrl?: string;
  theme?: DrivePoiTheme;
  proximityRadiusM?: number;
  passengerLockSpeedMph?: number;
  autoSpeakProximity?: boolean;
  storageKey?: string;
  initialVisible?: boolean;
  itineraryPresets?: string[];
}

export const DRIVE_TOURS_STORAGE_KEY = 'nosignalmaps.drive.tours.v1';

export const DRIVE_POI_CATEGORIES: ReadonlyArray<{ id: DrivePoiCategory; label: string }> = [
  { id: 'landmarks', label: 'Landmarks' },
  { id: 'trailheads', label: 'Trailheads' },
  { id: 'campgrounds', label: 'Campgrounds' },
  { id: 'fuel', label: 'Fuel' },
  { id: 'towns', label: 'Towns' },
];

const POIS_SOURCE_ID = 'ns-drive-pois-source';
const POIS_CIRCLE_LAYER_ID = 'ns-drive-pois-circle';
const POIS_SELECTED_LAYER_ID = 'ns-drive-pois-selected';
const POIS_LABEL_LAYER_ID = 'ns-drive-pois-label';
const TOUR_SOURCE_ID = 'ns-drive-tour-source';
const TOUR_LINE_LAYER_ID = 'ns-drive-tour-line';
const TOUR_STOPS_LAYER_ID = 'ns-drive-tour-stops';

const MPS_TO_MPH = 2.2369362920544;

export function classifyDrivePoiCategory(rawCategory: string, rawSubcategory = ''): DrivePoiCategory {
  const joined = `${rawCategory} ${rawSubcategory}`.toLowerCase();
  if (/(fuel|gas_station|gas|petrol|diesel|ev_charging|charging_station|propane|automotive)/.test(joined)) {
    return 'fuel';
  }
  if (/(campground|campsite|camp\b|developed_camp|dispersed_camp|shelter|wilderness_hut|rv_park|lodging|cabin)/.test(joined)) {
    return 'campgrounds';
  }
  if (/(trailhead|trail\b|ohv|4x4|outdoor_supply|backcountry|parking|recreation)/.test(joined)) {
    return 'trailheads';
  }
  if (/(town|city|village|hamlet|settlement|locality|municipality|post_office|emergency|hospital|clinic|water|spring|civic)/.test(joined)) {
    return 'towns';
  }
  return 'landmarks';
}

function haversineMeters(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const R = 6371000;
  const toRad = Math.PI / 180;
  const dLat = (lat2 - lat1) * toRad;
  const dLon = (lon2 - lon1) * toRad;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1 * toRad) * Math.cos(lat2 * toRad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatDistance(meters: number): string {
  if (!Number.isFinite(meters)) return '';
  if (meters < 1000) return `${Math.round(meters)} m`;
  return `${(meters / 1000).toFixed(1)} km`;
}

function formatElevation(elevM: number | null | undefined): string {
  if (typeof elevM !== 'number' || !Number.isFinite(elevM)) return '';
  const ft = Math.round(elevM * 3.28084);
  return `${ft.toLocaleString()} ft (${Math.round(elevM)} m)`;
}

function extractPoiFeature(feat: Feature, fallbackIdx: number): DrivePoiFeature | null {
  if (!feat || feat.geometry?.type !== 'Point') return null;
  const coords = (feat.geometry as Point).coordinates;
  if (!Array.isArray(coords) || coords.length < 2) return null;
  const lon = Number(coords[0]);
  const lat = Number(coords[1]);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;

  const props = (feat.properties ?? {}) as Record<string, unknown>;
  const id = String(props.poi_id ?? props.id ?? feat.id ?? `poi-${fallbackIdx}`);
  const name = String(props.name ?? props.title ?? id).trim() || id;
  const rawCategory = String(props.category ?? props.drive_category ?? 'landmark');
  const subcategory = String(props.subcategory ?? '');
  const category = classifyDrivePoiCategory(rawCategory, subcategory);
  const elevRaw = props.elev_m ?? props.elevM ?? props.ele;
  const elevM = typeof elevRaw === 'number' && Number.isFinite(elevRaw) ? elevRaw : null;

  const tags = props.tags && typeof props.tags === 'object' ? (props.tags as Record<string, unknown>) : undefined;
  const tags_json = typeof props.tags_json === 'string' ? props.tags_json : undefined;
  let wikivoyage = typeof props.wikivoyage === 'string' ? props.wikivoyage : undefined;
  let wikipedia = typeof props.wikipedia === 'string' ? props.wikipedia : undefined;
  if (tags) {
    if (!wikivoyage && typeof tags.wikivoyage === 'string') wikivoyage = tags.wikivoyage;
    if (!wikipedia && typeof tags.wikipedia === 'string') wikipedia = tags.wikipedia;
  }
  if ((!wikivoyage || !wikipedia) && tags_json && tags_json.trim().startsWith('{')) {
    try {
      const parsed = JSON.parse(tags_json) as Record<string, unknown>;
      if (!wikivoyage && typeof parsed.wikivoyage === 'string') wikivoyage = parsed.wikivoyage;
      if (!wikipedia && typeof parsed.wikipedia === 'string') wikipedia = parsed.wikipedia;
    } catch {
      // ignore malformed tags_json
    }
  }

  return {
    id,
    name,
    lat,
    lon,
    category,
    rawCategory,
    subcategory,
    elevM,
    sourceDataset: String(props.source_dataset ?? props.source ?? 'offline_pois'),
    attribution: String(props.attribution ?? ''),
    ...(wikivoyage ? { wikivoyage } : {}),
    ...(wikipedia ? { wikipedia } : {}),
    ...(tags ? { tags } : {}),
    ...(tags_json ? { tags_json } : {}),
    ...(typeof props.description === 'string' ? { description: props.description } : {}),
  };
}

function poiToWaypoint(poi: DrivePoiFeature, article?: WikiGuideArticle | null): DriveTourWaypoint {
  return {
    id: poi.id,
    name: poi.name,
    lat: poi.lat,
    lon: poi.lon,
    category: poi.category,
    elevM: poi.elevM,
    description: article?.leadSummary ?? poi.description ?? '',
    wikivoyage: poi.wikivoyage,
    wikipedia: poi.wikipedia,
    articleUrl: article?.articleUrl ?? null,
  };
}

async function discoverPoiConfigUrls(baseUrl: string): Promise<string[]> {
  const urls = new Set<string>();
  const endpoints = ['/api/catalog.json', '/catalog/v2/entries?count=100'];

  for (const ep of endpoints) {
    const resolved = resolveSameOriginUrl(ep, baseUrl);
    if (!resolved) continue;
    try {
      const resp = await fetch(resolved.href);
      if (!resp.ok) continue;
      const ctype = (resp.headers.get('content-type') ?? '').toLowerCase();
      const text = await resp.text();
      if (ctype.includes('xml') || text.trimStart().startsWith('<')) {
        if (typeof DOMParser !== 'undefined') {
          const doc = new DOMParser().parseFromString(text, 'application/xml');
          const entries = Array.from(doc.getElementsByTagName('*')).filter((e) => e.localName === 'entry');
          for (const el of entries) {
            const raw = (el.textContent ?? '').toLowerCase();
            if (!raw.includes('nosignal_pois_')) continue;
            const link = Array.from(el.children).find(
              (c) => c.localName === 'link' && (c.getAttribute('href') ?? '').includes('/content/'),
            );
            const href = link?.getAttribute('href')?.trim();
            if (!href) continue;
            const base = resolveSameOriginUrl(href.replace(/\/[^/]+\.html?$/i, '/'), baseUrl);
            if (base) {
              const cfgUrl = new URL('map-config.json', base.href.endsWith('/') ? base.href : `${base.href}/`);
              urls.add(cfgUrl.href);
            }
          }
        }
      } else {
        const parsed = JSON.parse(text) as { packs?: Array<Record<string, unknown>> };
        for (const p of parsed.packs ?? []) {
          const id = String(p.id ?? p.filename ?? p.title ?? '').toLowerCase();
          const lk = String(p.layerKind ?? p.layer_kind ?? '').toLowerCase();
          if (lk !== 'pois' && !id.includes('nosignal_pois_')) continue;
          const contentBase =
            typeof p.content_base === 'string' && p.content_base.trim()
              ? p.content_base.trim()
              : typeof p.filename === 'string'
                ? `/content/${p.filename.replace(/\.zim$/i, '')}/`
                : null;
          if (!contentBase) continue;
          const base = resolveSameOriginUrl(contentBase.endsWith('/') ? contentBase : `${contentBase}/`, baseUrl);
          if (base) {
            urls.add(new URL('map-config.json', base.href).href);
          }
        }
      }
    } catch {
      // Ignore unavailable optional endpoint
    }
  }
  return Array.from(urls);
}

export class DrivePoiTourController {
  private readonly map: maplibregl.Map;
  private readonly container: HTMLElement;
  private readonly options: DrivePoiTourOptions;
  private readonly baseUrl: string;
  private readonly storageKey: string;
  private readonly proximityRadiusM: number;
  private readonly passengerLockSpeedMph: number;
  private readonly poisBridge: PoisZimBridge;
  private readonly wikiGuide: WikiGuideService;

  private rootEl!: HTMLElement;
  private toolbarEl!: HTMLElement;
  private paneEl!: HTMLElement;
  private paneBodyEl!: HTMLElement;
  private proximityCardEl!: HTMLElement;
  private motionBannerEl!: HTMLElement;
  private tabGuideBtn!: HTMLButtonElement;
  private tabToursBtn!: HTMLButtonElement;
  private poisToggleBtn!: HTMLButtonElement;
  private toursToggleBtn!: HTMLButtonElement;

  private poisVisible: boolean;
  private activeCategories = new Set<DrivePoiCategory>(['landmarks', 'trailheads', 'campgrounds', 'fuel', 'towns']);
  private pois: DrivePoiFeature[] = [];
  private poiById = new Map<string, DrivePoiFeature>();
  private selectedPoi: DrivePoiFeature | null = null;
  private activeArticle: WikiGuideArticle | null = null;
  private articleLoading = false;
  private readerMode: 'clean' | 'iframe' = 'clean';
  private activeTab: 'guide' | 'tours' = 'guide';
  private paneOpen = false;
  private sheetCollapsed = false;

  private activeTourId: string | null = null;
  private activeTourName = 'Scenic Drive Tour';
  private activeTourSourceUrl: string | null = null;
  private tourStops: DriveTourWaypoint[] = [];
  private savedTours: SavedDriveTour[] = [];
  private itineraryStatusText = '';

  private audioGuideEnabled: boolean;
  private passengerMode = false;
  private lastSpeedMph = 0;
  private motionLocked = false;
  private triggeredIds = new Set<string>();
  private activeProximityEvent: ProximityTriggerEvent | null = null;
  private mvtSourceIds: string[] = [];
  private mapLayersInstalled = false;
  private destroyed = false;

  constructor(map: maplibregl.Map, container: HTMLElement, options: DrivePoiTourOptions = {}) {
    this.map = map;
    this.container = container;
    this.options = options;
    this.baseUrl =
      options.baseUrl ??
      (typeof window !== 'undefined' && window.location?.href ? window.location.href : 'http://127.0.0.1/');
    this.storageKey = options.storageKey ?? DRIVE_TOURS_STORAGE_KEY;
    this.proximityRadiusM = options.proximityRadiusM ?? 800;
    this.passengerLockSpeedMph = options.passengerLockSpeedMph ?? 10;
    this.poisVisible = options.initialVisible ?? false;
    this.audioGuideEnabled = options.autoSpeakProximity ?? true;

    this.poisBridge = options.poisBridge ?? new PoisZimBridge(this.baseUrl);
    this.poisBridge.setVisible(this.poisVisible);
    this.wikiGuide = options.wikiGuide ?? new WikiGuideService({ baseUrl: this.baseUrl });

    this.savedTours = this.loadSavedToursFromStorage();
    this.buildDom();
    if (options.theme) {
      this.setTheme(options.theme);
    }

    if (options.poiGeoJson) {
      this.ingestGeoJson(options.poiGeoJson);
    }

    const setupLayers = (): void => {
      if (this.destroyed) return;
      this.ensureMapLayers();
      this.syncMapSourcesAndFilters();
    };
    if (this.map.isStyleLoaded()) {
      setupLayers();
    } else {
      this.map.once('load', setupLayers);
    }
    this.map.on('styledata', this.handleStyleData);
  }

  private readonly handleStyleData = (): void => {
    if (this.destroyed) return;
    if (!this.map.getSource(POIS_SOURCE_ID)) {
      this.mapLayersInstalled = false;
      this.ensureMapLayers();
      this.syncMapSourcesAndFilters();
    }
  };

  /**
   * Discover offline Wikivoyage/Wikipedia ZIMs and `nosignal_pois_core_*` / `nosignal_pois_osm_*`
   * packs from the same origin, populate the POIs layer, and return discovery status.
   */
  public async init(): Promise<{
    poiCount: number;
    wikiPacks: number;
    poisLoaded: boolean;
  }> {
    const [wikiPacks, discoveredPoiUrls] = await Promise.all([
      this.wikiGuide.discover(),
      this.options.poiMapConfigUrls
        ? Promise.resolve(this.options.poiMapConfigUrls)
        : discoverPoiConfigUrls(this.baseUrl),
    ]);

    if (discoveredPoiUrls.length > 0 && !this.poisBridge.getStatus().loaded) {
      await this.poisBridge.init(discoveredPoiUrls);
    }

    const bridgeFc = this.poisBridge.getGeoJson();
    if (bridgeFc.features.length > 0) {
      const merged: Feature[] = [
        ...(this.options.poiGeoJson?.features ?? []),
        ...bridgeFc.features,
      ];
      this.ingestGeoJson({ type: 'FeatureCollection', features: merged });
    }

    if (this.map.isStyleLoaded()) {
      this.ensureMapLayers();
      this.syncMapSourcesAndFilters();
    }

    return {
      poiCount: this.pois.length,
      wikiPacks: wikiPacks.length,
      poisLoaded: this.pois.length > 0 || this.poisBridge.getStatus().loaded,
    };
  }

  public getWikiGuide(): WikiGuideService {
    return this.wikiGuide;
  }

  public getPois(): DrivePoiFeature[] {
    return [...this.pois];
  }

  public getActiveTour(): SavedDriveTour {
    const now = new Date().toISOString();
    return {
      id: this.activeTourId ?? `tour-${Date.now()}`,
      name: this.activeTourName,
      createdAt: now,
      updatedAt: now,
      sourceArticleUrl: this.activeTourSourceUrl,
      stops: [...this.tourStops],
    };
  }

  public getSavedTours(): SavedDriveTour[] {
    return [...this.savedTours];
  }

  public getStatus(): {
    poisVisible: boolean;
    poiCount: number;
    activeCategories: DrivePoiCategory[];
    paneOpen: boolean;
    activeTab: 'guide' | 'tours';
    readerMode: 'clean' | 'iframe';
    selectedPoiId: string | null;
    activeArticleTitle: string | null;
    activeArticleSource: string | null;
    tourStopCount: number;
    savedTourCount: number;
    passengerMode: boolean;
    motionLocked: boolean;
    audioGuideEnabled: boolean;
    wikiPacks: number;
  } {
    return {
      poisVisible: this.poisVisible,
      poiCount: this.pois.length,
      activeCategories: Array.from(this.activeCategories),
      paneOpen: this.paneOpen,
      activeTab: this.activeTab,
      readerMode: this.readerMode,
      selectedPoiId: this.selectedPoi?.id ?? null,
      activeArticleTitle: this.activeArticle?.title ?? null,
      activeArticleSource: this.activeArticle?.sourceKind ?? null,
      tourStopCount: this.tourStops.length,
      savedTourCount: this.savedTours.length,
      passengerMode: this.passengerMode,
      motionLocked: this.motionLocked,
      audioGuideEnabled: this.audioGuideEnabled,
      wikiPacks: this.wikiGuide.getPacks().length,
    };
  }

  public setReaderMode(mode: 'clean' | 'iframe'): void {
    this.readerMode = mode;
    if (this.paneOpen) this.renderPaneBody();
  }

  public setToolbarVisible(visible: boolean): void {
    this.toolbarEl.hidden = !visible;
  }

  public dismissProximityCard(): void {
    this.activeProximityEvent = null;
    this.renderProximityCard();
  }

  public setTheme(theme: DrivePoiTheme): void {
    this.rootEl.setAttribute('data-theme', theme);
    this.updateMapThemeColors(theme);
  }

  public setPoisVisible(visible: boolean): void {
    this.poisVisible = Boolean(visible);
    this.poisBridge.setVisible(this.poisVisible);
    this.poisToggleBtn.setAttribute('aria-pressed', String(this.poisVisible));
    this.rootEl.querySelectorAll<HTMLButtonElement>('.ns-poi-chip-cat').forEach((chip) => {
      chip.hidden = !this.poisVisible;
    });
    this.syncLayerVisibility();
  }

  /** Convenience alias for `setPoisVisible(visible)`. */
  public setVisible(visible: boolean): void {
    this.setPoisVisible(visible);
  }

  public setCategoryEnabled(category: DrivePoiCategory, enabled: boolean): void {
    if (enabled) {
      this.activeCategories.add(category);
    } else {
      this.activeCategories.delete(category);
    }
    const chip = this.rootEl.querySelector<HTMLButtonElement>(`[data-poi-cat="${category}"]`);
    if (chip) chip.setAttribute('aria-pressed', String(enabled));
    this.syncMapSourcesAndFilters();
  }

  public setPoisGeoJson(fc: FeatureCollection): void {
    this.ingestGeoJson(fc);
    if (this.map.isStyleLoaded()) {
      this.ensureMapLayers();
      this.syncMapSourcesAndFilters();
    }
  }

  public setPassengerMode(enabled: boolean): void {
    this.passengerMode = Boolean(enabled);
    this.recomputeMotionLock();
    this.renderPaneBody();
  }

  public setAudioGuideEnabled(enabled: boolean): void {
    this.audioGuideEnabled = Boolean(enabled);
    this.renderPaneBody();
  }

  public resetProximityHistory(): void {
    this.triggeredIds.clear();
  }

  public openPane(tab?: 'guide' | 'tours'): void {
    if (tab) this.activeTab = tab;
    this.paneOpen = true;
    this.sheetCollapsed = false;
    this.paneEl.hidden = false;
    this.paneEl.setAttribute('data-sheet-collapsed', 'false');
    this.syncTabs();
    this.renderPaneBody();
  }

  public closePane(): void {
    this.paneOpen = false;
    this.paneEl.hidden = true;
  }

  public async selectPoi(poi: DrivePoiFeature): Promise<WikiGuideArticle | null> {
    this.selectedPoi = poi;
    this.activeArticle = null;
    this.articleLoading = true;
    this.readerMode = 'clean';
    this.openPane('guide');
    this.syncSelectedPoiHighlight();

    const article = await this.wikiGuide.resolveForPoi({
      name: poi.name,
      wikivoyage: poi.wikivoyage,
      wikipedia: poi.wikipedia,
      tags: poi.tags,
      tags_json: poi.tags_json,
    });

    if (this.selectedPoi?.id === poi.id) {
      this.activeArticle = article;
      this.articleLoading = false;
      this.renderPaneBody();
    }
    return article;
  }

  public async openPoiById(poiId: string): Promise<WikiGuideArticle | null> {
    const found = this.poiById.get(poiId);
    if (!found) return null;
    return this.selectPoi(found);
  }

  public addTourStop(wp: DriveTourWaypoint): void {
    if (!this.tourStops.some((s) => s.id === wp.id)) {
      this.tourStops.push({ ...wp });
    }
    this.options.onAddTourStop?.(wp);
    this.syncTourOverlay();
    this.renderPaneBody();
  }

  public removeTourStop(stopId: string): void {
    this.tourStops = this.tourStops.filter((s) => s.id !== stopId);
    this.syncTourOverlay();
    this.renderPaneBody();
  }

  public saveCurrentTour(name?: string): SavedDriveTour {
    const tourName = (name ?? this.activeTourName).trim() || 'Scenic Drive Tour';
    this.activeTourName = tourName;
    const now = new Date().toISOString();
    const existingIdx = this.activeTourId
      ? this.savedTours.findIndex((t) => t.id === this.activeTourId)
      : this.savedTours.findIndex((t) => t.name.toLowerCase() === tourName.toLowerCase());

    let saved: SavedDriveTour;
    if (existingIdx >= 0) {
      saved = {
        ...this.savedTours[existingIdx],
        name: tourName,
        updatedAt: now,
        sourceArticleUrl: this.activeTourSourceUrl,
        stops: [...this.tourStops],
      };
      this.savedTours[existingIdx] = saved;
    } else {
      saved = {
        id: `tour-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        name: tourName,
        createdAt: now,
        updatedAt: now,
        sourceArticleUrl: this.activeTourSourceUrl,
        stops: [...this.tourStops],
      };
      this.savedTours.unshift(saved);
    }
    this.activeTourId = saved.id;
    this.persistSavedTours();
    this.renderPaneBody();
    return saved;
  }

  public loadTour(tourId: string): SavedDriveTour | null {
    const found = this.savedTours.find((t) => t.id === tourId);
    if (!found) return null;
    this.activeTourId = found.id;
    this.activeTourName = found.name;
    this.activeTourSourceUrl = found.sourceArticleUrl ?? null;
    this.tourStops = found.stops.map((s) => ({ ...s }));
    this.resetProximityHistory();
    this.syncTourOverlay();
    this.renderPaneBody();
    return found;
  }

  public deleteTour(tourId: string): void {
    this.savedTours = this.savedTours.filter((t) => t.id !== tourId);
    if (this.activeTourId === tourId) {
      this.activeTourId = null;
    }
    this.persistSavedTours();
    this.renderPaneBody();
  }

  public async importWikivoyageItinerary(titleOrQuery: string): Promise<ParsedWikivoyageItinerary | null> {
    this.itineraryStatusText = `Searching offline Wikivoyage for "${titleOrQuery}"…`;
    this.renderPaneBody();

    const parsed = await this.wikiGuide.fetchWikivoyageItinerary(titleOrQuery);
    if (!parsed || parsed.stops.length === 0) {
      this.itineraryStatusText = `No geocoded Wikivoyage itinerary stops found for "${titleOrQuery}".`;
      this.renderPaneBody();
      return null;
    }

    this.activeTourId = null;
    this.activeTourName = parsed.title;
    this.activeTourSourceUrl = parsed.articleUrl;
    this.tourStops = parsed.stops.map((s) => ({
      id: s.id,
      name: s.name,
      lat: s.lat,
      lon: s.lon,
      category: classifyDrivePoiCategory(s.category),
      description: s.description,
      wikivoyage: s.wikiTitle,
      articleUrl: parsed.articleUrl,
    }));
    this.itineraryStatusText = `Imported ${parsed.stops.length} stops from ${parsed.title}.`;
    this.resetProximityHistory();
    this.syncTourOverlay();
    this.renderPaneBody();
    return parsed;
  }

  public exportActiveTourJson(): string {
    return JSON.stringify(
      {
        schema: 'nosignalmaps.drive.tour.v1',
        exportedAt: new Date().toISOString(),
        tour: this.getActiveTour(),
      },
      null,
      2,
    );
  }

  public exportActiveTourGpx(): string {
    const tour = this.getActiveTour();
    return exportGpx({
      name: tour.name,
      description: `NoSignalMaps Guided Tour (${tour.stops.length} stops)`,
      points: tour.stops.map((s) => ({
        lat: s.lat,
        lon: s.lon,
        elevM: s.elevM ?? null,
      })),
      waypoints: tour.stops.map((s, idx) => ({
        lat: s.lat,
        lon: s.lon,
        elevM: s.elevM ?? null,
        name: `${idx + 1}. ${s.name}`,
        note: s.description || undefined,
      })),
    });
  }

  public speakSummary(text: string, meta?: { title?: string; kind?: 'manual' | 'proximity' }): boolean {
    const clean = text.trim();
    if (!clean) return false;
    if (this.options.speakText) {
      this.options.speakText(clean, meta);
      return true;
    }
    if (typeof window !== 'undefined' && 'speechSynthesis' in window && typeof SpeechSynthesisUtterance !== 'undefined') {
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(clean);
        utter.rate = 1.0;
        window.speechSynthesis.speak(utter);
        return true;
      } catch {
        return false;
      }
    }
    return false;
  }

  /**
   * GPS fix handler for proximity audio guide & >10 mph driver safety lock.
   * Notifies (and optionally speaks the 1-2 sentence Wikivoyage/Wikipedia summary)
   * when approaching within `proximityRadiusM` (default 800 m) of a tour stop or notable landmark.
   */
  public async onGpsFix(lat: number, lon: number, speedMps = 0): Promise<GpsFixProximityResult> {
    this.lastSpeedMph = Math.max(0, speedMps * MPS_TO_MPH);
    this.recomputeMotionLock();

    // Reset hysteresis for stops/POIs we have moved > 1.4x radius away from
    const resetDistM = Math.max(this.proximityRadiusM * 1.4, this.proximityRadiusM + 300);
    for (const stop of this.tourStops) {
      if (this.triggeredIds.has(stop.id) && haversineMeters(lat, lon, stop.lat, stop.lon) > resetDistM) {
        this.triggeredIds.delete(stop.id);
      }
    }

    // 1. Check active tour stops first (highest priority)
    let bestCandidate: {
      id: string;
      name: string;
      lat: number;
      lon: number;
      distanceM: number;
      description?: string;
      wikivoyage?: string;
      wikipedia?: string;
      tags?: Record<string, unknown>;
      tags_json?: string;
      articleUrl?: string | null;
      source: 'tour-stop' | 'poi';
    } | null = null;

    for (const stop of this.tourStops) {
      if (this.triggeredIds.has(stop.id)) continue;
      const dist = haversineMeters(lat, lon, stop.lat, stop.lon);
      if (dist <= this.proximityRadiusM && (!bestCandidate || dist < bestCandidate.distanceM)) {
        bestCandidate = {
          id: stop.id,
          name: stop.name,
          lat: stop.lat,
          lon: stop.lon,
          distanceM: dist,
          description: stop.description,
          wikivoyage: stop.wikivoyage,
          wikipedia: stop.wikipedia,
          articleUrl: stop.articleUrl,
          source: 'tour-stop',
        };
      }
    }

    // 2. Fallback to notable POIs (landmarks, towns, trailheads), skipping generic unnamed labels
    if (!bestCandidate) {
      for (const poi of this.pois) {
        if (this.triggeredIds.has(poi.id)) continue;
        if (poi.category !== 'landmarks' && poi.category !== 'towns' && poi.category !== 'trailheads') {
          continue;
        }
        if (isGenericPoiTitle(poi.name) && !poi.wikivoyage && !poi.wikipedia) {
          continue;
        }
        const dist = haversineMeters(lat, lon, poi.lat, poi.lon);
        if (dist <= this.proximityRadiusM && (!bestCandidate || dist < bestCandidate.distanceM)) {
          bestCandidate = {
            id: poi.id,
            name: poi.name,
            lat: poi.lat,
            lon: poi.lon,
            distanceM: dist,
            description: poi.description,
            wikivoyage: poi.wikivoyage,
            wikipedia: poi.wikipedia,
            tags: poi.tags,
            tags_json: poi.tags_json,
            source: 'poi',
          };
        }
      }
    }

    if (!bestCandidate) {
      return {
        speedMph: this.lastSpeedMph,
        motionLocked: this.motionLocked,
        triggered: null,
      };
    }

    this.triggeredIds.add(bestCandidate.id);
    let summary = (bestCandidate.description ?? '').trim();
    let articleUrl = bestCandidate.articleUrl ?? null;

    if (!summary) {
      const article = await this.wikiGuide.resolveForPoi({
        name: bestCandidate.name,
        wikivoyage: bestCandidate.wikivoyage,
        wikipedia: bestCandidate.wikipedia,
        tags: bestCandidate.tags,
        tags_json: bestCandidate.tags_json,
      });
      if (article) {
        summary = article.leadSummary;
        articleUrl = article.articleUrl;
      } else {
        summary = `Approaching ${bestCandidate.name} (${formatDistance(bestCandidate.distanceM)} ahead).`;
      }
    }

    const spoke = this.audioGuideEnabled
      ? this.speakSummary(`Approaching ${bestCandidate.name}. ${summary}`, {
          title: bestCandidate.name,
          kind: 'proximity',
        })
      : false;

    const event: ProximityTriggerEvent = {
      stopId: bestCandidate.id,
      name: bestCandidate.name,
      lat: bestCandidate.lat,
      lon: bestCandidate.lon,
      distanceM: Math.round(bestCandidate.distanceM),
      summary,
      source: bestCandidate.source,
      spoke,
      articleUrl,
    };

    this.activeProximityEvent = event;
    this.renderProximityCard();

    return {
      speedMph: this.lastSpeedMph,
      motionLocked: this.motionLocked,
      triggered: event,
    };
  }

  public destroy(): void {
    this.destroyed = true;
    this.map.off('styledata', this.handleStyleData);
    this.map.off('click', this.handleMapTapWithTolerance);
    this.rootEl.remove();
  }

  // -------------------------------------------------------------------------
  // Internal MapLibre Layer & Source Wiring
  // -------------------------------------------------------------------------

  private ingestGeoJson(fc: FeatureCollection): void {
    const nextList: DrivePoiFeature[] = [];
    const nextMap = new Map<string, DrivePoiFeature>();
    let idx = 0;
    for (const feat of fc.features ?? []) {
      const parsed = extractPoiFeature(feat, idx++);
      if (!parsed || nextMap.has(parsed.id)) continue;
      nextMap.set(parsed.id, parsed);
      nextList.push(parsed);
    }
    this.pois = nextList;
    this.poiById = nextMap;
  }

  private buildFilteredPoisGeoJson(): FeatureCollection {
    const features: Feature[] = this.pois
      .filter((p) => this.activeCategories.has(p.category))
      .map((p) => ({
        type: 'Feature',
        id: p.id,
        geometry: { type: 'Point', coordinates: [p.lon, p.lat] },
        properties: {
          poi_id: p.id,
          name: p.name,
          category: p.rawCategory,
          drive_category: p.category,
          subcategory: p.subcategory,
          elev_m: p.elevM,
        },
      }));
    return { type: 'FeatureCollection', features };
  }

  private buildTourOverlayGeoJson(): FeatureCollection {
    const features: Feature[] = [];
    if (this.tourStops.length >= 2) {
      features.push({
        type: 'Feature',
        properties: { kind: 'tour-line' },
        geometry: {
          type: 'LineString',
          coordinates: this.tourStops.map((s) => [s.lon, s.lat]),
        },
      });
    }
    this.tourStops.forEach((s, idx) => {
      features.push({
        type: 'Feature',
        properties: { kind: 'tour-stop', order: idx + 1, name: s.name, stop_id: s.id },
        geometry: { type: 'Point', coordinates: [s.lon, s.lat] },
      });
    });
    return { type: 'FeatureCollection', features };
  }

  private ensureMapLayers(): void {
    if (this.mapLayersInstalled && this.map.getSource(POIS_SOURCE_ID)) return;

    if (!this.map.getSource(POIS_SOURCE_ID)) {
      this.map.addSource(POIS_SOURCE_ID, {
        type: 'geojson',
        data: this.buildFilteredPoisGeoJson(),
      });
    }

    if (!this.map.getLayer(POIS_CIRCLE_LAYER_ID)) {
      this.map.addLayer({
        id: POIS_CIRCLE_LAYER_ID,
        type: 'circle',
        source: POIS_SOURCE_ID,
        layout: {
          visibility: this.poisVisible ? 'visible' : 'none',
        },
        paint: {
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 6, 5, 12, 8, 15, 10],
          'circle-color': [
            'match',
            ['get', 'drive_category'],
            'landmarks', '#e06d3b',
            'trailheads', '#22c55e',
            'campgrounds', '#38bdf8',
            'fuel', '#f59e0b',
            'towns', '#a855f7',
            '#e06d3b',
          ],
          'circle-stroke-width': 2,
          'circle-stroke-color': '#ffffff',
        },
      });
    }

    if (!this.map.getLayer(POIS_SELECTED_LAYER_ID)) {
      this.map.addLayer({
        id: POIS_SELECTED_LAYER_ID,
        type: 'circle',
        source: POIS_SOURCE_ID,
        filter: ['==', ['get', 'poi_id'], ''],
        layout: {
          visibility: this.poisVisible ? 'visible' : 'none',
        },
        paint: {
          'circle-radius': 14,
          'circle-color': 'rgba(224, 109, 59, 0.28)',
          'circle-stroke-width': 3,
          'circle-stroke-color': '#e06d3b',
        },
      });
    }

    const style = this.map.getStyle();
    if (style?.glyphs && !this.map.getLayer(POIS_LABEL_LAYER_ID)) {
      this.map.addLayer({
        id: POIS_LABEL_LAYER_ID,
        type: 'symbol',
        source: POIS_SOURCE_ID,
        minzoom: 9,
        layout: {
          visibility: this.poisVisible ? 'visible' : 'none',
          'text-field': ['get', 'name'],
          'text-size': 12,
          'text-offset': [0, 1.35],
          'text-anchor': 'top',
          'text-optional': true,
        },
        paint: {
          'text-color': '#181d1a',
          'text-halo-color': '#faf8f2',
          'text-halo-width': 1.5,
        },
      });
    }

    // Optional MVT vector tile packs from PoisZimBridge
    const tileTemplates = this.poisBridge.getStatus().tileTemplates;
    tileTemplates.forEach((tpl, idx) => {
      const srcId = `ns-drive-pois-mvt-${idx}`;
      const layerId = `${srcId}-circle`;
      if (!this.map.getSource(srcId)) {
        this.map.addSource(srcId, { type: 'vector', tiles: [tpl], minzoom: 4, maxzoom: 14 });
        this.mvtSourceIds.push(layerId);
      }
      if (!this.map.getLayer(layerId)) {
        this.map.addLayer({
          id: layerId,
          type: 'circle',
          source: srcId,
          'source-layer': 'pois',
          layout: { visibility: this.poisVisible ? 'visible' : 'none' },
          paint: {
            'circle-radius': 6,
            'circle-color': '#e06d3b',
            'circle-stroke-width': 1.5,
            'circle-stroke-color': '#ffffff',
          },
        });
        this.bindPoiLayerInteractions(layerId);
      }
    });

    // Tour Stops & Route Preview Overlay
    if (!this.map.getSource(TOUR_SOURCE_ID)) {
      this.map.addSource(TOUR_SOURCE_ID, {
        type: 'geojson',
        data: this.buildTourOverlayGeoJson(),
      });
    }
    if (!this.map.getLayer(TOUR_LINE_LAYER_ID)) {
      this.map.addLayer({
        id: TOUR_LINE_LAYER_ID,
        type: 'line',
        source: TOUR_SOURCE_ID,
        filter: ['==', ['get', 'kind'], 'tour-line'],
        paint: {
          'line-color': '#e06d3b',
          'line-width': 4,
          'line-dasharray': [2, 1.5],
          'line-opacity': 0.9,
        },
      });
    }
    if (!this.map.getLayer(TOUR_STOPS_LAYER_ID)) {
      this.map.addLayer({
        id: TOUR_STOPS_LAYER_ID,
        type: 'circle',
        source: TOUR_SOURCE_ID,
        filter: ['==', ['get', 'kind'], 'tour-stop'],
        paint: {
          'circle-radius': 9,
          'circle-color': '#1f7a56',
          'circle-stroke-width': 2.5,
          'circle-stroke-color': '#ffffff',
        },
      });
    }

    this.bindPoiLayerInteractions(POIS_CIRCLE_LAYER_ID);
    if (this.map.getLayer(POIS_LABEL_LAYER_ID)) {
      this.bindPoiLayerInteractions(POIS_LABEL_LAYER_ID);
    }
    this.map.on('click', this.handleMapTapWithTolerance);
    this.mapLayersInstalled = true;
  }

  private readonly handleMapTapWithTolerance = (ev: maplibregl.MapMouseEvent): void => {
    if (this.destroyed || !this.poisVisible) return;
    const hitLayers = [POIS_CIRCLE_LAYER_ID, POIS_LABEL_LAYER_ID, ...this.mvtSourceIds].filter((id) =>
      Boolean(this.map.getLayer(id)),
    );
    if (hitLayers.length === 0) return;
    const pad = 16;
    const bbox: [maplibregl.PointLike, maplibregl.PointLike] = [
      [ev.point.x - pad, ev.point.y - pad],
      [ev.point.x + pad, ev.point.y + pad],
    ];
    const feats = this.map.queryRenderedFeatures(bbox, { layers: hitLayers });
    const feat = feats[0];
    if (!feat) return;
    const props = (feat.properties ?? {}) as Record<string, unknown>;
    const id = String(props.poi_id ?? props.id ?? feat.id ?? '');
    const known = this.poiById.get(id);
    if (known) {
      void this.selectPoi(known);
      return;
    }
    if (feat.geometry?.type === 'Point') {
      const parsed = extractPoiFeature(feat as unknown as Feature, 0);
      if (parsed) {
        void this.selectPoi(parsed);
      }
    }
  };

  private bindPoiLayerInteractions(layerId: string): void {
    this.map.on('mouseenter', layerId, () => {
      this.map.getCanvas().style.cursor = 'pointer';
    });
    this.map.on('mouseleave', layerId, () => {
      this.map.getCanvas().style.cursor = '';
    });
  }

  private syncMapSourcesAndFilters(): void {
    const src = this.map.getSource(POIS_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (src) {
      src.setData(this.buildFilteredPoisGeoJson());
    }
    this.syncMvtCategoryFilter();
    this.syncLayerVisibility();
    this.syncSelectedPoiHighlight();
    this.syncTourOverlay();
  }

  private syncMvtCategoryFilter(): void {
    if (this.mvtSourceIds.length === 0) return;
    const allowedRaw: string[] = [];
    if (this.activeCategories.has('landmarks')) {
      allowedRaw.push('landmark', 'viewpoint', 'attraction', 'peak', 'arch', 'summit', 'monument', 'historic', 'waterfall', 'museum', 'tourism', 'natural');
    }
    if (this.activeCategories.has('trailheads')) {
      allowedRaw.push('trailhead', 'trail', 'parking', 'recreation', 'outdoor_supply', 'ohv', 'backcountry');
    }
    if (this.activeCategories.has('campgrounds')) {
      allowedRaw.push('campground', 'campsite', 'camp', 'shelter', 'wilderness_hut', 'rv_park', 'lodging');
    }
    if (this.activeCategories.has('fuel')) {
      allowedRaw.push('fuel', 'gas_station', 'ev_charging', 'charging_station', 'automotive', 'propane');
    }
    if (this.activeCategories.has('towns')) {
      allowedRaw.push('town', 'city', 'village', 'hamlet', 'settlement', 'locality', 'emergency', 'hospital', 'water');
    }
    const filterExpr =
      this.activeCategories.size === DRIVE_POI_CATEGORIES.length
        ? null
        : allowedRaw.length === 0
          ? (['==', ['get', 'category'], '__none__'] as maplibregl.FilterSpecification)
          : (['in', ['downcase', ['coalesce', ['get', 'category'], '']], ['literal', allowedRaw]] as maplibregl.FilterSpecification);
    for (const layerId of this.mvtSourceIds) {
      if (this.map.getLayer(layerId)) {
        this.map.setFilter(layerId, filterExpr);
      }
    }
  }

  private syncLayerVisibility(): void {
    const vis = this.poisVisible ? 'visible' : 'none';
    for (const id of [POIS_CIRCLE_LAYER_ID, POIS_SELECTED_LAYER_ID, POIS_LABEL_LAYER_ID, ...this.mvtSourceIds]) {
      if (this.map.getLayer(id)) {
        this.map.setLayoutProperty(id, 'visibility', vis);
      }
    }
  }

  private syncSelectedPoiHighlight(): void {
    if (!this.map.getLayer(POIS_SELECTED_LAYER_ID)) return;
    const selectedId = this.selectedPoi?.id ?? '';
    this.map.setFilter(POIS_SELECTED_LAYER_ID, ['==', ['get', 'poi_id'], selectedId]);
  }

  private syncTourOverlay(): void {
    const src = this.map.getSource(TOUR_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    if (src) {
      src.setData(this.buildTourOverlayGeoJson());
    }
  }

  private updateMapThemeColors(theme: DrivePoiTheme): void {
    if (!this.map.isStyleLoaded()) return;
    if (this.map.getLayer(POIS_CIRCLE_LAYER_ID)) {
      if (theme === 'red-light') {
        this.map.setPaintProperty(POIS_CIRCLE_LAYER_ID, 'circle-color', '#ef4444');
        this.map.setPaintProperty(POIS_CIRCLE_LAYER_ID, 'circle-stroke-color', '#000000');
      } else {
        this.map.setPaintProperty(POIS_CIRCLE_LAYER_ID, 'circle-color', [
          'match',
          ['get', 'drive_category'],
          'landmarks', '#e06d3b',
          'trailheads', '#22c55e',
          'campgrounds', '#38bdf8',
          'fuel', '#f59e0b',
          'towns', '#a855f7',
          '#e06d3b',
        ]);
        this.map.setPaintProperty(
          POIS_CIRCLE_LAYER_ID,
          'circle-stroke-color',
          theme === 'dim-night' ? '#0f151b' : '#ffffff',
        );
      }
    }
  }

  // -------------------------------------------------------------------------
  // Internal DOM Construction & Rendering
  // -------------------------------------------------------------------------

  private buildDom(): void {
    this.rootEl = document.createElement('div');
    this.rootEl.className = 'ns-poi-root';
    this.rootEl.setAttribute('data-testid', 'drive-poi-tour-root');

    // Floating POI Layer & Category Filter Toolbar
    const toolbar = document.createElement('div');
    this.toolbarEl = toolbar;
    toolbar.className = 'ns-poi-toolbar';
    toolbar.setAttribute('role', 'toolbar');
    toolbar.setAttribute('aria-label', 'POIs and Guided Tours controls');

    const scroll = document.createElement('div');
    scroll.className = 'ns-poi-toolbar-scroll';

    this.poisToggleBtn = document.createElement('button');
    this.poisToggleBtn.type = 'button';
    this.poisToggleBtn.className = 'ns-poi-chip';
    this.poisToggleBtn.setAttribute('data-testid', 'poi-layer-toggle');
    this.poisToggleBtn.setAttribute('aria-pressed', String(this.poisVisible));
    this.poisToggleBtn.textContent = 'POIs';
    this.poisToggleBtn.addEventListener('click', () => {
      this.setPoisVisible(!this.poisVisible);
    });
    scroll.appendChild(this.poisToggleBtn);

    for (const cat of DRIVE_POI_CATEGORIES) {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'ns-poi-chip ns-poi-chip-cat';
      chip.setAttribute('data-poi-cat', cat.id);
      chip.setAttribute('data-testid', `poi-cat-${cat.id}`);
      chip.setAttribute('aria-pressed', String(this.activeCategories.has(cat.id)));
      chip.hidden = !this.poisVisible;
      chip.innerHTML = `<span class="ns-poi-dot" data-cat="${cat.id}" aria-hidden="true"></span><span>${cat.label}</span>`;
      chip.addEventListener('click', () => {
        this.setCategoryEnabled(cat.id, !this.activeCategories.has(cat.id));
      });
      scroll.appendChild(chip);
    }

    this.toursToggleBtn = document.createElement('button');
    this.toursToggleBtn.type = 'button';
    this.toursToggleBtn.className = 'ns-poi-chip';
    this.toursToggleBtn.setAttribute('data-testid', 'poi-open-tours-btn');
    this.toursToggleBtn.textContent = 'Tours';
    this.toursToggleBtn.addEventListener('click', () => {
      if (this.paneOpen && this.activeTab === 'tours') {
        this.closePane();
      } else {
        this.openPane('tours');
      }
    });
    scroll.appendChild(this.toursToggleBtn);

    toolbar.appendChild(scroll);
    this.rootEl.appendChild(toolbar);

    // Proximity Approach Card
    this.proximityCardEl = document.createElement('section');
    this.proximityCardEl.className = 'ns-poi-proximity-card';
    this.proximityCardEl.setAttribute('data-testid', 'poi-proximity-card');
    this.proximityCardEl.setAttribute('role', 'status');
    this.proximityCardEl.setAttribute('aria-live', 'polite');
    this.proximityCardEl.hidden = true;
    this.rootEl.appendChild(this.proximityCardEl);

    // Popout Side Pane (Desktop Right Rail / Mobile Bottom Sheet)
    this.paneEl = document.createElement('aside');
    this.paneEl.className = 'ns-poi-pane';
    this.paneEl.setAttribute('data-testid', 'poi-side-pane');
    this.paneEl.setAttribute('aria-label', 'Offline Guide and Guided Tours');
    this.paneEl.setAttribute('data-motion-locked', 'false');
    this.paneEl.setAttribute('data-sheet-collapsed', 'false');
    this.paneEl.hidden = true;

    const handleBtn = document.createElement('button');
    handleBtn.type = 'button';
    handleBtn.className = 'ns-poi-sheet-handle';
    handleBtn.setAttribute('data-testid', 'poi-sheet-handle');
    handleBtn.setAttribute('aria-label', 'Toggle guide sheet');
    handleBtn.addEventListener('click', () => {
      this.sheetCollapsed = !this.sheetCollapsed;
      this.paneEl.setAttribute('data-sheet-collapsed', String(this.sheetCollapsed));
    });
    this.paneEl.appendChild(handleBtn);

    const header = document.createElement('div');
    header.className = 'ns-poi-pane-header';

    const tabs = document.createElement('div');
    tabs.className = 'ns-poi-tabs';
    tabs.setAttribute('role', 'tablist');

    this.tabGuideBtn = document.createElement('button');
    this.tabGuideBtn.type = 'button';
    this.tabGuideBtn.className = 'ns-poi-tab';
    this.tabGuideBtn.setAttribute('role', 'tab');
    this.tabGuideBtn.setAttribute('data-testid', 'poi-tab-guide');
    this.tabGuideBtn.textContent = 'POI & Guide';
    this.tabGuideBtn.addEventListener('click', () => {
      this.activeTab = 'guide';
      this.syncTabs();
      this.renderPaneBody();
    });

    this.tabToursBtn = document.createElement('button');
    this.tabToursBtn.type = 'button';
    this.tabToursBtn.className = 'ns-poi-tab';
    this.tabToursBtn.setAttribute('role', 'tab');
    this.tabToursBtn.setAttribute('data-testid', 'poi-tab-tours');
    this.tabToursBtn.textContent = 'Guided Tours';
    this.tabToursBtn.addEventListener('click', () => {
      this.activeTab = 'tours';
      this.syncTabs();
      this.renderPaneBody();
    });

    tabs.appendChild(this.tabGuideBtn);
    tabs.appendChild(this.tabToursBtn);

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'ns-poi-btn ns-poi-close-btn';
    closeBtn.setAttribute('data-testid', 'poi-pane-close');
    closeBtn.setAttribute('aria-label', 'Close side pane');
    closeBtn.textContent = '×';
    closeBtn.addEventListener('click', () => this.closePane());

    header.appendChild(tabs);
    header.appendChild(closeBtn);
    this.paneEl.appendChild(header);

    // Driver Safety Motion Lock Banner (> 10 mph)
    this.motionBannerEl = document.createElement('div');
    this.motionBannerEl.className = 'ns-poi-motion-banner';
    this.motionBannerEl.setAttribute('data-testid', 'poi-motion-lock-banner');
    this.motionBannerEl.hidden = true;
    this.motionBannerEl.innerHTML = `
      <div class="ns-poi-motion-copy">
        Reading &amp; tour editing paused above ${this.passengerLockSpeedMph} mph. Audio proximity guide stays active.
      </div>
      <button type="button" class="ns-poi-btn ns-poi-btn-primary" data-testid="poi-passenger-unlock-btn">
        Enable Passenger Mode
      </button>
    `;
    this.motionBannerEl.querySelector('[data-testid="poi-passenger-unlock-btn"]')?.addEventListener('click', () => {
      this.setPassengerMode(true);
    });
    this.paneEl.appendChild(this.motionBannerEl);

    this.paneBodyEl = document.createElement('div');
    this.paneBodyEl.className = 'ns-poi-pane-body';
    this.paneEl.appendChild(this.paneBodyEl);

    this.rootEl.appendChild(this.paneEl);
    this.container.appendChild(this.rootEl);
    this.syncTabs();
  }

  private syncTabs(): void {
    this.tabGuideBtn.setAttribute('aria-selected', String(this.activeTab === 'guide'));
    this.tabToursBtn.setAttribute('aria-selected', String(this.activeTab === 'tours'));
  }

  private recomputeMotionLock(): void {
    this.motionLocked = this.lastSpeedMph >= this.passengerLockSpeedMph && !this.passengerMode;
    this.paneEl.setAttribute('data-motion-locked', String(this.motionLocked));
    this.motionBannerEl.hidden = !this.motionLocked;
  }

  private renderProximityCard(): void {
    const ev = this.activeProximityEvent;
    if (!ev) {
      this.proximityCardEl.hidden = true;
      this.proximityCardEl.innerHTML = '';
      return;
    }

    this.proximityCardEl.hidden = false;
    this.proximityCardEl.innerHTML = `
      <div class="ns-poi-proximity-head">
        <span class="ns-poi-proximity-badge">
          ${ev.source === 'tour-stop' ? 'Tour Stop Ahead' : 'Landmark Nearby'} · ${escapeHtml(formatDistance(ev.distanceM))}
        </span>
        <span class="ns-poi-mono" style="font-size:12px;color:var(--ns-poi-muted);">
          ${ev.spoke ? 'Audio Guide Active' : 'Silent Alert'}
        </span>
      </div>
      <h3 class="ns-poi-proximity-title">${escapeHtml(ev.name)}</h3>
      <p class="ns-poi-proximity-summary" data-testid="poi-proximity-summary">${escapeHtml(ev.summary)}</p>
      <div class="ns-poi-proximity-actions">
        <button type="button" class="ns-poi-btn ns-poi-btn-primary" data-testid="poi-proximity-speak">
          Read Aloud
        </button>
        <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-testid="poi-proximity-dismiss">
          Dismiss
        </button>
      </div>
    `;

    this.proximityCardEl.querySelector('[data-testid="poi-proximity-speak"]')?.addEventListener('click', () => {
      this.speakSummary(`${ev.name}. ${ev.summary}`, { title: ev.name, kind: 'manual' });
    });
    this.proximityCardEl.querySelector('[data-testid="poi-proximity-dismiss"]')?.addEventListener('click', () => {
      this.activeProximityEvent = null;
      this.renderProximityCard();
    });
  }

  private renderPaneBody(): void {
    this.paneBodyEl.innerHTML = '';
    if (this.activeTab === 'guide') {
      this.renderGuideTab();
    } else {
      this.renderToursTab();
    }
  }

  private renderGuideTab(): void {
    const poi = this.selectedPoi;
    if (!poi) {
      const empty = document.createElement('div');
      empty.className = 'ns-poi-card';
      empty.innerHTML = `
        <h3 class="ns-poi-title">Tap a POI on the Map</h3>
        <p class="ns-tour-status">
          Select any Landmark, Trailhead, Campground, Fuel stop, or Town to view offline Wikivoyage/Wikipedia travel guides, route directly, or add to a Guided Tour.
        </p>
      `;
      this.paneBodyEl.appendChild(empty);
      return;
    }

    const elevStr = formatElevation(poi.elevM);
    const wp = poiToWaypoint(poi, this.activeArticle);

    const headerCard = document.createElement('div');
    headerCard.className = 'ns-poi-card';
    headerCard.setAttribute('data-testid', 'poi-detail-card');
    headerCard.innerHTML = `
      <h2 class="ns-poi-title" data-testid="poi-detail-title">${escapeHtml(poi.name)}</h2>
      <div class="ns-poi-meta-row">
        <span class="ns-poi-badge">
          <span class="ns-poi-dot" data-cat="${poi.category}"></span>
          ${escapeHtml(poi.category)}
        </span>
        ${elevStr ? `<span class="ns-poi-mono">${escapeHtml(elevStr)}</span>` : ''}
        <span class="ns-poi-mono">${poi.lat.toFixed(4)}, ${poi.lon.toFixed(4)}</span>
      </div>
      ${poi.attribution ? `<div class="ns-tour-status">${escapeHtml(poi.attribution)}</div>` : ''}
      <div class="ns-poi-actions-grid">
        <button type="button" class="ns-poi-btn ns-poi-btn-primary" data-testid="poi-action-route">
          Route Here
        </button>
        <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-testid="poi-action-add-tour">
          + Add to Tour
        </button>
        <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-testid="poi-action-read-guide" ${
          this.activeArticle ? '' : 'disabled'
        }>
          ${this.readerMode === 'clean' ? 'Full Offline Article' : 'Clean Reader View'}
        </button>
        <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-testid="poi-action-read-aloud">
          Read Aloud
        </button>
      </div>
    `;

    headerCard.querySelector('[data-testid="poi-action-route"]')?.addEventListener('click', () => {
      this.options.onRouteHere?.(wp);
    });
    headerCard.querySelector('[data-testid="poi-action-add-tour"]')?.addEventListener('click', () => {
      this.addTourStop(wp);
    });
    headerCard.querySelector('[data-testid="poi-action-read-guide"]')?.addEventListener('click', () => {
      this.readerMode = this.readerMode === 'clean' ? 'iframe' : 'clean';
      this.renderPaneBody();
    });
    headerCard.querySelector('[data-testid="poi-action-read-aloud"]')?.addEventListener('click', () => {
      const text = this.activeArticle?.leadSummary ?? poi.description ?? `${poi.name}, ${poi.category}.`;
      this.speakSummary(text, { title: poi.name, kind: 'manual' });
    });

    this.paneBodyEl.appendChild(headerCard);

    // Offline Wikivoyage / Wikipedia Guide Container (motion-lockable above 10 mph)
    const guideCard = document.createElement('div');
    guideCard.className = 'ns-poi-card ns-poi-lockable';
    guideCard.setAttribute('data-testid', 'poi-wiki-guide');

    if (this.articleLoading) {
      guideCard.innerHTML = `<p class="ns-tour-status">Loading offline Wikivoyage / Wikipedia guide…</p>`;
      this.paneBodyEl.appendChild(guideCard);
      return;
    }

    const article = this.activeArticle;
    if (!article) {
      guideCard.innerHTML = `
        <p class="ns-tour-status" data-testid="poi-wiki-missing">
          No matching offline Wikivoyage or Wikipedia article found on this server for "${escapeHtml(poi.name)}".
        </p>
      `;
      this.paneBodyEl.appendChild(guideCard);
      return;
    }

    const sourceLabel = article.sourceKind === 'wikivoyage' ? 'Offline Wikivoyage' : 'Offline Wikipedia';
    const metaBar = document.createElement('div');
    metaBar.className = 'ns-wiki-source-pill';
    metaBar.innerHTML = `
      <span class="ns-poi-badge" data-testid="wiki-source-badge">${escapeHtml(sourceLabel)}</span>
      <span class="ns-poi-mono">${escapeHtml(article.resolutionMethod)}</span>
    `;
    guideCard.appendChild(metaBar);

    if (this.readerMode === 'iframe') {
      const safeIframeUrl = resolveSameOriginUrl(article.articleUrl, this.baseUrl);
      if (safeIframeUrl) {
        const iframe = document.createElement('iframe');
        iframe.className = 'ns-wiki-iframe';
        iframe.setAttribute('data-testid', 'wiki-offline-iframe');
        iframe.setAttribute('data-article-url', safeIframeUrl.href);
        iframe.setAttribute('sandbox', 'allow-same-origin');
        iframe.setAttribute('referrerpolicy', 'no-referrer');
        iframe.title = `${article.title} (${sourceLabel})`;
        if (article.sanitizedDocumentHtml) {
          iframe.srcdoc = article.sanitizedDocumentHtml;
        } else {
          iframe.src = safeIframeUrl.href;
        }
        guideCard.appendChild(iframe);
      }
    } else {
      if (article.leadImageUrl) {
        const safeImg = resolveSameOriginUrl(article.leadImageUrl, this.baseUrl);
        if (safeImg) {
          const img = document.createElement('img');
          img.className = 'ns-wiki-lead-img';
          img.setAttribute('data-testid', 'wiki-lead-image');
          img.src = safeImg.href;
          img.alt = article.title;
          img.referrerPolicy = 'no-referrer';
          guideCard.appendChild(img);
        }
      }

      const summaryP = document.createElement('p');
      summaryP.className = 'ns-wiki-summary';
      summaryP.setAttribute('data-testid', 'wiki-lead-summary');
      summaryP.textContent = article.leadSummary;
      guideCard.appendChild(summaryP);

      for (const [idx, sec] of article.sections.entries()) {
        const details = document.createElement('details');
        details.className = 'ns-wiki-section';
        details.setAttribute('data-wiki-section', sec.key);
        if (idx < 2 || sec.key === 'see' || sec.key === 'stay-safe') {
          details.open = true;
        }
        const sumEl = document.createElement('summary');
        sumEl.textContent = sec.heading;
        const bodyEl = document.createElement('div');
        bodyEl.className = 'ns-wiki-section-body';
        bodyEl.innerHTML = sec.sanitizedHtml;

        // Intercept internal same-origin wiki links so they open right inside the Clean Reader View
        bodyEl.addEventListener('click', (ev) => {
          const target = (ev.target as HTMLElement | null)?.closest('a[data-wiki-href]');
          if (!target) return;
          ev.preventDefault();
          const href = target.getAttribute('data-wiki-href');
          if (!href) return;
          void this.wikiGuide.loadSameOriginArticleUrl(href).then((next) => {
            if (next) {
              this.activeArticle = next;
              this.renderPaneBody();
            }
          });
        });

        details.appendChild(sumEl);
        details.appendChild(bodyEl);
        guideCard.appendChild(details);
      }
    }

    this.paneBodyEl.appendChild(guideCard);
  }

  private renderToursTab(): void {
    // 1. Active Tour Builder Card
    const builderCard = document.createElement('div');
    builderCard.className = 'ns-poi-card ns-poi-lockable';
    builderCard.setAttribute('data-testid', 'tour-builder-card');

    const nameRow = document.createElement('div');
    nameRow.className = 'ns-tour-field-row';
    const nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.className = 'ns-tour-input';
    nameInput.setAttribute('data-testid', 'tour-name-input');
    nameInput.placeholder = 'Tour name…';
    nameInput.value = this.activeTourName;
    nameInput.addEventListener('input', () => {
      this.activeTourName = nameInput.value;
    });

    const saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'ns-poi-btn ns-poi-btn-primary';
    saveBtn.setAttribute('data-testid', 'tour-save-btn');
    saveBtn.textContent = 'Save';
    saveBtn.addEventListener('click', () => {
      this.saveCurrentTour(nameInput.value);
    });
    nameRow.appendChild(nameInput);
    nameRow.appendChild(saveBtn);
    builderCard.appendChild(nameRow);

    // Tour Stops List
    const stopList = document.createElement('ol');
    stopList.className = 'ns-tour-stop-list';
    stopList.setAttribute('data-testid', 'tour-stop-list');

    if (this.tourStops.length === 0) {
      const empty = document.createElement('p');
      empty.className = 'ns-tour-status';
      empty.textContent = 'No stops yet. Tap a POI and choose "+ Add to Tour" or import a Wikivoyage itinerary below.';
      builderCard.appendChild(empty);
    } else {
      this.tourStops.forEach((stop, idx) => {
        const li = document.createElement('li');
        li.className = 'ns-tour-stop-item';
        li.setAttribute('data-testid', `tour-stop-${idx}`);
        li.innerHTML = `
          <div class="ns-tour-stop-top">
            <span class="ns-tour-stop-num">${idx + 1}</span>
            <div class="ns-tour-stop-info">
              <div class="ns-tour-stop-name">${escapeHtml(stop.name)}</div>
              <div class="ns-tour-stop-desc">${escapeHtml(stop.description || `${stop.lat.toFixed(4)}, ${stop.lon.toFixed(4)}`)}</div>
            </div>
          </div>
          <div class="ns-tour-stop-controls">
            <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-action="up" ${idx === 0 ? 'disabled' : ''}>Up</button>
            <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-action="down" ${idx === this.tourStops.length - 1 ? 'disabled' : ''}>Down</button>
            <button type="button" class="ns-poi-btn ns-poi-btn-danger" data-action="remove">Remove</button>
          </div>
        `;
        li.querySelector('[data-action="up"]')?.addEventListener('click', () => {
          if (idx > 0) {
            [this.tourStops[idx - 1], this.tourStops[idx]] = [this.tourStops[idx], this.tourStops[idx - 1]];
            this.syncTourOverlay();
            this.renderPaneBody();
          }
        });
        li.querySelector('[data-action="down"]')?.addEventListener('click', () => {
          if (idx < this.tourStops.length - 1) {
            [this.tourStops[idx], this.tourStops[idx + 1]] = [this.tourStops[idx + 1], this.tourStops[idx]];
            this.syncTourOverlay();
            this.renderPaneBody();
          }
        });
        li.querySelector('[data-action="remove"]')?.addEventListener('click', () => {
          this.removeTourStop(stop.id);
        });
        stopList.appendChild(li);
      });
      builderCard.appendChild(stopList);
    }

    // Primary Tour Actions (Start Tour, Clear, Export JSON, Export GPX)
    const actions = document.createElement('div');
    actions.className = 'ns-poi-actions-grid';
    actions.innerHTML = `
      <button type="button" class="ns-poi-btn ns-poi-btn-primary" data-testid="tour-start-btn" ${
        this.tourStops.length === 0 ? 'disabled' : ''
      }>Start Tour (${this.tourStops.length})</button>
      <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-testid="tour-clear-btn" ${
        this.tourStops.length === 0 ? 'disabled' : ''
      }>Clear Stops</button>
      <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-testid="tour-export-json" ${
        this.tourStops.length === 0 ? 'disabled' : ''
      }>Export JSON</button>
      <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-testid="tour-export-gpx" ${
        this.tourStops.length === 0 ? 'disabled' : ''
      }>Export GPX</button>
    `;
    actions.querySelector('[data-testid="tour-start-btn"]')?.addEventListener('click', () => {
      this.options.onStartTour?.([...this.tourStops]);
    });
    actions.querySelector('[data-testid="tour-clear-btn"]')?.addEventListener('click', () => {
      this.tourStops = [];
      this.activeTourId = null;
      this.syncTourOverlay();
      this.renderPaneBody();
    });
    actions.querySelector('[data-testid="tour-export-json"]')?.addEventListener('click', () => {
      this.triggerDownload(`${this.slugify(this.activeTourName)}.json`, this.exportActiveTourJson(), 'application/json');
    });
    actions.querySelector('[data-testid="tour-export-gpx"]')?.addEventListener('click', () => {
      this.triggerDownload(`${this.slugify(this.activeTourName)}.gpx`, this.exportActiveTourGpx(), 'application/gpx+xml');
    });
    builderCard.appendChild(actions);
    this.paneBodyEl.appendChild(builderCard);

    // 2. Import from Wikivoyage Itinerary Card
    const importCard = document.createElement('div');
    importCard.className = 'ns-poi-card ns-poi-lockable';
    importCard.setAttribute('data-testid', 'tour-itinerary-card');
    importCard.innerHTML = `
      <h3 class="ns-poi-title" style="font-size:16px;">Import Wikivoyage Itinerary</h3>
      <div class="ns-tour-field-row">
        <input type="text" class="ns-tour-input" data-testid="tour-itinerary-input" placeholder="e.g. San Juan Skyway" value="San Juan Skyway" />
        <button type="button" class="ns-poi-btn ns-poi-btn-primary" data-testid="tour-itinerary-import-btn">Import</button>
      </div>
      ${this.itineraryStatusText ? `<p class="ns-tour-status" data-testid="tour-itinerary-status">${escapeHtml(this.itineraryStatusText)}</p>` : ''}
    `;
    const itinInput = importCard.querySelector<HTMLInputElement>('[data-testid="tour-itinerary-input"]')!;
    importCard.querySelector('[data-testid="tour-itinerary-import-btn"]')?.addEventListener('click', () => {
      const q = itinInput.value.trim();
      if (q) void this.importWikivoyageItinerary(q);
    });
    this.paneBodyEl.appendChild(importCard);

    // 3. Audio Guide & Passenger Mode Card (always accessible!)
    const safetyCard = document.createElement('div');
    safetyCard.className = 'ns-poi-card';
    safetyCard.innerHTML = `
      <div class="ns-tour-toggle-row">
        <div>
          <div class="ns-tour-stop-name">Proximity Audio Guide (${this.proximityRadiusM} m)</div>
          <div class="ns-tour-stop-desc">Announce 1–2 sentence Wikivoyage/Wikipedia summary on approach</div>
        </div>
        <button type="button" class="ns-poi-chip" data-testid="tour-audio-toggle" aria-pressed="${this.audioGuideEnabled}">
          ${this.audioGuideEnabled ? 'ON' : 'OFF'}
        </button>
      </div>
      <div class="ns-tour-toggle-row">
        <div>
          <div class="ns-tour-stop-name">Passenger Mode</div>
          <div class="ns-tour-stop-desc">Allow reading &amp; editing above ${this.passengerLockSpeedMph} mph</div>
        </div>
        <button type="button" class="ns-poi-chip" data-testid="tour-passenger-toggle" aria-pressed="${this.passengerMode}">
          ${this.passengerMode ? 'ON' : 'OFF'}
        </button>
      </div>
    `;
    safetyCard.querySelector('[data-testid="tour-audio-toggle"]')?.addEventListener('click', () => {
      this.setAudioGuideEnabled(!this.audioGuideEnabled);
    });
    safetyCard.querySelector('[data-testid="tour-passenger-toggle"]')?.addEventListener('click', () => {
      this.setPassengerMode(!this.passengerMode);
    });
    this.paneBodyEl.appendChild(safetyCard);

    // 4. Saved Tours List (`localStorage`)
    const savedCard = document.createElement('div');
    savedCard.className = 'ns-poi-card ns-poi-lockable';
    savedCard.setAttribute('data-testid', 'tour-saved-card');
    const savedHeading = document.createElement('h3');
    savedHeading.className = 'ns-poi-title';
    savedHeading.style.fontSize = '16px';
    savedHeading.textContent = `Saved Tours (${this.savedTours.length})`;
    savedCard.appendChild(savedHeading);

    if (this.savedTours.length === 0) {
      const p = document.createElement('p');
      p.className = 'ns-tour-status';
      p.textContent = 'Saved tours are stored locally offline on this device.';
      savedCard.appendChild(p);
    } else {
      const list = document.createElement('ul');
      list.className = 'ns-tour-saved-list';
      for (const t of this.savedTours) {
        const li = document.createElement('li');
        li.className = 'ns-tour-saved-item';
        li.innerHTML = `
          <div class="ns-tour-stop-name">${escapeHtml(t.name)}</div>
          <div class="ns-tour-stop-desc">${t.stops.length} stops</div>
          <div class="ns-tour-stop-controls">
            <button type="button" class="ns-poi-btn ns-poi-btn-secondary" data-load-tour="${escapeHtml(t.id)}">Load</button>
            <button type="button" class="ns-poi-btn ns-poi-btn-danger" data-delete-tour="${escapeHtml(t.id)}">Delete</button>
          </div>
        `;
        li.querySelector('[data-load-tour]')?.addEventListener('click', () => this.loadTour(t.id));
        li.querySelector('[data-delete-tour]')?.addEventListener('click', () => this.deleteTour(t.id));
        list.appendChild(li);
      }
      savedCard.appendChild(list);
    }
    this.paneBodyEl.appendChild(savedCard);
  }

  private slugify(raw: string): string {
    return raw.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'nosignal-tour';
  }

  private triggerDownload(filename: string, content: string, mime: string): void {
    try {
      const blob = new Blob([content], { type: mime });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      // Ignore in headless environments without Blob download support
    }
  }

  private loadSavedToursFromStorage(): SavedDriveTour[] {
    try {
      if (typeof window === 'undefined' || !window.localStorage) return [];
      const raw = window.localStorage.getItem(this.storageKey);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? (parsed as SavedDriveTour[]) : [];
    } catch {
      return [];
    }
  }

  private persistSavedTours(): void {
    try {
      if (typeof window === 'undefined' || !window.localStorage) return;
      window.localStorage.setItem(this.storageKey, JSON.stringify(this.savedTours));
    } catch {
      // Ignore storage quota errors
    }
  }
}

// ---------------------------------------------------------------------------
// Conflict-free 15-line wiring helper for Phase 1 `drive_main.ts` / `drive_bridge.ts`
// ---------------------------------------------------------------------------

/** Minimal duck-typed handle for Phase 1 `DriveNavController` (zero hard import coupling). */
export interface DriveNavWiringHandle {
  setDestination?: (wp: { lat: number; lon: number; label?: string }) => void;
  addWaypoint?: (wp: { lat: number; lon: number; label?: string }) => void;
  startMultiStopRoute?: (wps: Array<{ lat: number; lon: number; label?: string }>) => void;
  speak?: (text: string) => void;
}

export interface AttachDrivePoiTourOptions {
  map: maplibregl.Map;
  container: HTMLElement;
  driveNav?: DriveNavWiringHandle;
  poisBridge?: PoisZimBridge;
  poiGeoJson?: FeatureCollection;
  baseUrl?: string;
  theme?: DrivePoiTheme;
  initialVisible?: boolean;
  onRouteHere?: (wp: DriveTourWaypoint) => void;
  onAddTourStop?: (wp: DriveTourWaypoint) => void;
  onStartTour?: (waypoints: DriveTourWaypoint[]) => void;
  speakText?: (text: string) => void;
}

/**
 * Drop-in wiring helper for `drive_main.ts` and `apps/mobile-companion/src/tactical/drive_bridge.ts`:
 *
 * ```ts
 * import './poi_tour_styles.css';
 * import { attachDrivePoiTour } from './poi_tour_panel';
 * const poiTours = attachDrivePoiTour({ map, container: appEl, driveNav, poisBridge });
 * // On each GPS fix: void poiTours.onGpsFix(lat, lon, speedMps);
 * ```
 */
export function attachDrivePoiTour(opts: AttachDrivePoiTourOptions): DrivePoiTourController {
  const nav = opts.driveNav;
  const ctrl = new DrivePoiTourController(opts.map, opts.container, {
    poisBridge: opts.poisBridge,
    poiGeoJson: opts.poiGeoJson,
    baseUrl: opts.baseUrl,
    theme: opts.theme,
    initialVisible: opts.initialVisible,
    onRouteHere: opts.onRouteHere ?? ((wp) => nav?.setDestination?.({ lat: wp.lat, lon: wp.lon, label: wp.name })),
    onAddTourStop: opts.onAddTourStop ?? ((wp) => nav?.addWaypoint?.({ lat: wp.lat, lon: wp.lon, label: wp.name })),
    onStartTour:
      opts.onStartTour ??
      ((wps) => nav?.startMultiStopRoute?.(wps.map((w) => ({ lat: w.lat, lon: w.lon, label: w.name })))),
    speakText: opts.speakText ?? (nav?.speak ? (t) => nav.speak!(t) : undefined),
  });
  void ctrl.init();
  return ctrl;
}
