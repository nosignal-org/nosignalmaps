/**
 * Layer Cart & Named Presets Store (`nosignalmaps.layer-preset.v1`)
 * with Capacitor Filesystem mirror + Offline NoSignalDrop QR Codec (`nosignalmaps://p?v=1&d=...`).
 */

import { Directory, Encoding, Filesystem } from '@capacitor/filesystem';
import {
  LAYER_BY_ID,
  type CartLayerSelection,
  type PaceRingId,
  type StoreLayerId,
} from './layer_store_catalog';
import { encodeQrSvg } from './qr_lite';

export const LAYER_PRESET_SCHEMA = 'nosignalmaps.layer-preset.v1' as const;
const LOCAL_STORAGE_KEY = 'nosignal.layer_presets.v1';
const CAPACITOR_MIRROR_PATH = 'nosignalmaps/layer_presets.json';

export interface LayerCartItem {
  layerId: StoreLayerId;
  enabled: boolean;
  maxZoomOverride?: number;
  clampCenter1Mi?: boolean;
  paceRings?: PaceRingId[];
}

export interface DownloadCartPreset {
  schema: typeof LAYER_PRESET_SCHEMA;
  id: string;
  name: string;
  description?: string;
  builtIn?: boolean;
  isDefault: boolean;
  items: LayerCartItem[];
  bundleViewer: boolean;
  includeAlerts: boolean;
  preferRangeSlice: boolean;
  wifiOnlyThresholdMb: number;
  createdAtIso: string;
  updatedAtIso: string;
}

export interface QueuedWifiJob {
  id: string;
  createdAtIso: string;
  areaLabel: string;
  layers: StoreLayerId[];
  estimatedBytes: number;
  requiresUnmetered: boolean;
  status: 'queued_wifi' | 'downloading' | 'completed';
}

export interface LayerPresetStoreState {
  activeCart: LayerCartItem[];
  activePresetId: string | null;
  defaultPresetId: string;
  presets: DownloadCartPreset[];
  bundleViewer: boolean;
  includeAlerts: boolean;
  preferRangeSlice: boolean;
  wifiQueue: QueuedWifiJob[];
}

function makeItems(
  ids: StoreLayerId[],
  overrides?: Partial<Record<StoreLayerId, Partial<LayerCartItem>>>,
): LayerCartItem[] {
  return ids.map((layerId) => ({
    layerId,
    enabled: true,
    ...(overrides?.[layerId] ?? {}),
  }));
}

const NOW_ISO = '2026-12-24T00:00:00Z';

export const BUILTIN_PRESETS: readonly DownloadCartPreset[] = [
  {
    schema: LAYER_PRESET_SCHEMA,
    id: 'backcountry-hiker',
    name: 'Backcountry Hiker',
    description: '1m LiDAR + 1m UHD core + Federal Trails/MVUM + Core POIs + Public Lands.',
    builtIn: true,
    isDefault: true,
    items: makeItems(['terrain_base', 'terrain_lidar', 'terrain_uhd', 'trails_fed', 'pois_core', 'boundaries'], {
      terrain_uhd: { paceRings: ['P'] },
    }),
    bundleViewer: true,
    includeAlerts: false,
    preferRangeSlice: true,
    wifiOnlyThresholdMb: 250,
    createdAtIso: NOW_ISO,
    updatedAtIso: NOW_ISO,
  },
  {
    schema: LAYER_PRESET_SCHEMA,
    id: 'trailrig-overland',
    name: 'TrailRig Overland',
    description: '3D Terrain + MVUM & OSM Trails + Vector StreetZIM + Offline Road Routing & Addresses + Satellite/NAIP + Public Lands.',
    builtIn: true,
    isDefault: false,
    items: makeItems([
      'terrain_base',
      'terrain_lidar',
      'trails_fed',
      'trails_osm',
      'streetzim',
      'routing',
      'addresses',
      'imagery',
      'boundaries',
      'pois_core',
    ]),
    bundleViewer: true,
    includeAlerts: true,
    preferRangeSlice: true,
    wifiOnlyThresholdMb: 250,
    createdAtIso: NOW_ISO,
    updatedAtIso: NOW_ISO,
  },
  {
    schema: LAYER_PRESET_SCHEMA,
    id: 'helm-marine',
    name: 'Helm Marine',
    description: 'World Base + NOAA S-57 ENCs + BlueTopo HD Bathymetry + S-102 UHD Reefs & Wrecks.',
    builtIn: true,
    isDefault: false,
    items: makeItems(['basemap', 'marine_charts', 'marine_bathy', 'marine_s102_uhd', 'pois_core'], {
      marine_s102_uhd: { paceRings: ['P'] },
    }),
    bundleViewer: true,
    includeAlerts: false,
    preferRangeSlice: true,
    wifiOnlyThresholdMb: 250,
    createdAtIso: NOW_ISO,
    updatedAtIso: NOW_ISO,
  },
  {
    schema: LAYER_PRESET_SCHEMA,
    id: 'ham-emcomm-rf',
    name: 'HAM EmComm RF',
    description: '3D 1m LiDAR + ITU-R P.833 RF Clutter + WorldCover + Repeaters/Callsigns + POIs.',
    builtIn: true,
    isDefault: false,
    items: makeItems(['terrain_base', 'terrain_lidar', 'landcover', 'rf_clutter', 'ham', 'pois_core']),
    bundleViewer: true,
    includeAlerts: true,
    preferRangeSlice: true,
    wifiOnlyThresholdMb: 250,
    createdAtIso: NOW_ISO,
    updatedAtIso: NOW_ISO,
  },
  {
    schema: LAYER_PRESET_SCHEMA,
    id: 'sar-atak-full',
    name: 'SAR / ATAK Full',
    description: 'Complete tactical stack: World Base, 1m LiDAR + UHD, Satellite, Trails, Streets, Offline Road Routing & Addresses, Lands & POIs.',
    builtIn: true,
    isDefault: false,
    items: makeItems([
      'basemap',
      'terrain_base',
      'terrain_lidar',
      'terrain_uhd',
      'trails_fed',
      'pois_core',
      'imagery',
      'streetzim',
      'routing',
      'addresses',
      'boundaries',
      'landcover',
    ], {
      terrain_uhd: { paceRings: ['P'] },
    }),
    bundleViewer: true,
    includeAlerts: true,
    preferRangeSlice: true,
    wifiOnlyThresholdMb: 250,
    createdAtIso: NOW_ISO,
    updatedAtIso: NOW_ISO,
  },
];

// Compact 2-char codes for ultra-short QR URIs (< 160 bytes)
const LAYER_SHORT_CODE: Record<StoreLayerId, string> = {
  basemap: 'wb',
  terrain_base: 'tb',
  terrain_lidar: 'tl',
  terrain_uhd: 'tu',
  trails_fed: 'tf',
  trails_osm: 'to',
  pois_core: 'pc',
  pois_osm: 'po',
  streetzim: 'sz',
  routing: 'rt',
  addresses: 'ad',
  imagery: 'im',
  boundaries: 'bd',
  landcover: 'lc',
  marine_charts: 'mc',
  marine_bathy: 'mb',
  marine_s102_uhd: 'mu',
  ham: 'hm',
  rf_clutter: 'rf',
  ui_pack: 'ui',
};

const CODE_TO_LAYER: Record<string, StoreLayerId> = Object.fromEntries(
  Object.entries(LAYER_SHORT_CODE).map(([k, v]) => [v, k as StoreLayerId]),
);

function toBase64Url(bytes: Uint8Array): string {
  let bin = '';
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function fromBase64Url(input: string): Uint8Array {
  const padded = input.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((input.length + 3) % 4);
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function encodePresetQrUri(preset: {
  name: string;
  items: readonly LayerCartItem[];
  bundleViewer?: boolean;
}): string {
  const compact: Record<string, unknown> = {
    n: preset.name.slice(0, 36),
    l: preset.items.filter((i) => i.enabled).map((i) => {
      const c = LAYER_SHORT_CODE[i.layerId] ?? i.layerId;
      return i.maxZoomOverride ? `${c}:${i.maxZoomOverride}` : c;
    }),
  };
  if (preset.bundleViewer === false) compact.v = 0;
  const raw = new TextEncoder().encode(JSON.stringify(compact));
  return `nosignalmaps://p?v=1&d=${toBase64Url(raw)}`;
}

export function renderPresetQrSvg(uri: string, sizePx = 184): string {
  return encodeQrSvg(uri, sizePx);
}

export function decodePresetQrUri(rawInput: string): DownloadCartPreset | null {
  const trimmed = rawInput.trim();
  if (!trimmed) return null;
  try {
    // Support full JSON preset import OR nosignalmaps://p?v=1&d=...
    if (trimmed.startsWith('{')) {
      const parsed = JSON.parse(trimmed) as Partial<DownloadCartPreset>;
      if (!Array.isArray(parsed.items)) return null;
      const validItems = parsed.items
        .filter((i): i is LayerCartItem => Boolean(i && i.layerId && i.layerId in LAYER_BY_ID))
        .map((i) => ({ ...i, enabled: i.enabled !== false }));
      if (validItems.length === 0) return null;
      const now = new Date().toISOString();
      return {
        schema: LAYER_PRESET_SCHEMA,
        id: `imported-${Date.now().toString(36)}`,
        name: String(parsed.name || 'Imported Preset').slice(0, 36),
        description: parsed.description,
        builtIn: false,
        isDefault: false,
        items: validItems,
        bundleViewer: parsed.bundleViewer !== false,
        includeAlerts: Boolean(parsed.includeAlerts),
        preferRangeSlice: parsed.preferRangeSlice !== false,
        wifiOnlyThresholdMb: parsed.wifiOnlyThresholdMb ?? 250,
        createdAtIso: now,
        updatedAtIso: now,
      };
    }

    const qIdx = trimmed.indexOf('d=');
    const b64 = qIdx >= 0 ? trimmed.slice(qIdx + 2).split('&')[0] : trimmed;
    const jsonText = new TextDecoder().decode(fromBase64Url(b64));
    const compact = JSON.parse(jsonText) as { n?: string; l?: string[]; v?: number };
    if (!Array.isArray(compact.l) || compact.l.length === 0) return null;
    const items: LayerCartItem[] = [];
    for (const token of compact.l) {
      const [code, zStr] = String(token).split(':');
      const layerId = CODE_TO_LAYER[code] ?? (code in LAYER_BY_ID ? (code as StoreLayerId) : undefined);
      if (!layerId) continue;
      const maxZoomOverride = zStr ? Number(zStr) : undefined;
      items.push({
        layerId,
        enabled: true,
        ...(Number.isFinite(maxZoomOverride) ? { maxZoomOverride } : {}),
      });
    }
    if (items.length === 0) return null;
    const now = new Date().toISOString();
    return {
      schema: LAYER_PRESET_SCHEMA,
      id: `qr-${Date.now().toString(36)}`,
      name: String(compact.n || 'Shared QR Preset').slice(0, 36),
      description: 'Imported via offline NoSignalDrop Preset QR',
      builtIn: false,
      isDefault: false,
      items,
      bundleViewer: compact.v !== 0,
      includeAlerts: false,
      preferRangeSlice: true,
      wifiOnlyThresholdMb: 250,
      createdAtIso: now,
      updatedAtIso: now,
    };
  } catch {
    return null;
  }
}

function cloneItems(items: readonly LayerCartItem[]): LayerCartItem[] {
  return items.map((i) => ({ ...i, ...(i.paceRings ? { paceRings: [...i.paceRings] } : {}) }));
}

function defaultInitialState(): LayerPresetStoreState {
  const def = BUILTIN_PRESETS[0];
  return {
    activeCart: cloneItems(def.items),
    activePresetId: def.id,
    defaultPresetId: def.id,
    presets: BUILTIN_PRESETS.map((p) => ({ ...p, items: cloneItems(p.items) })),
    bundleViewer: true,
    includeAlerts: false,
    preferRangeSlice: true,
    wifiQueue: [],
  };
}

export class LayerPresetStore {
  private state: LayerPresetStoreState;
  private listeners = new Set<() => void>();

  constructor() {
    this.state = this.loadFromLocalStorage();
    void this.hydrateFromCapacitorMirror();
  }

  public subscribe(fn: () => void): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  private emit(): void {
    this.persist();
    for (const fn of this.listeners) fn();
  }

  private loadFromLocalStorage(): LayerPresetStoreState {
    try {
      const raw = window.localStorage.getItem(LOCAL_STORAGE_KEY);
      if (!raw) return defaultInitialState();
      const parsed = JSON.parse(raw) as Partial<LayerPresetStoreState>;
      const customPresets = (Array.isArray(parsed.presets) ? parsed.presets : []).filter(
        (p) => p && !p.builtIn && p.schema === LAYER_PRESET_SCHEMA && Array.isArray(p.items),
      );
      const defaultId = typeof parsed.defaultPresetId === 'string' ? parsed.defaultPresetId : BUILTIN_PRESETS[0].id;
      const mergedPresets: DownloadCartPreset[] = [
        ...BUILTIN_PRESETS.map((p) => ({ ...p, isDefault: p.id === defaultId, items: cloneItems(p.items) })),
        ...customPresets.map((p) => ({ ...p, builtIn: false, isDefault: p.id === defaultId })),
      ];
      const defPreset = mergedPresets.find((p) => p.id === defaultId) ?? mergedPresets[0];
      const activeCart =
        Array.isArray(parsed.activeCart) && parsed.activeCart.length > 0
          ? parsed.activeCart.filter((i) => i && i.layerId in LAYER_BY_ID)
          : cloneItems(defPreset.items);
      return {
        activeCart,
        activePresetId: typeof parsed.activePresetId === 'string' ? parsed.activePresetId : defPreset.id,
        defaultPresetId: defPreset.id,
        presets: mergedPresets,
        bundleViewer: parsed.bundleViewer !== false,
        includeAlerts: Boolean(parsed.includeAlerts),
        preferRangeSlice: parsed.preferRangeSlice !== false,
        wifiQueue: Array.isArray(parsed.wifiQueue) ? parsed.wifiQueue : [],
      };
    } catch {
      return defaultInitialState();
    }
  }

  private async hydrateFromCapacitorMirror(): Promise<void> {
    try {
      const cap = (window as unknown as { Capacitor?: { isNativePlatform?: () => boolean } }).Capacitor;
      if (!cap?.isNativePlatform?.()) return;
      const res = await Filesystem.readFile({
        path: CAPACITOR_MIRROR_PATH,
        directory: Directory.Data,
        encoding: Encoding.UTF8,
      });
      if (typeof res.data === 'string' && res.data.trim().startsWith('{')) {
        if (!window.localStorage.getItem(LOCAL_STORAGE_KEY)) {
          window.localStorage.setItem(LOCAL_STORAGE_KEY, res.data);
          this.state = this.loadFromLocalStorage();
          for (const fn of this.listeners) fn();
        }
      }
    } catch {
      // Mirror file does not exist yet on first run or running in pure web browser
    }
  }

  private persist(): void {
    const serialized = JSON.stringify(this.state);
    try {
      window.localStorage.setItem(LOCAL_STORAGE_KEY, serialized);
    } catch {
      // Ignore quota errors
    }
    try {
      const cap = (window as unknown as { Capacitor?: { isNativePlatform?: () => boolean } }).Capacitor;
      if (cap?.isNativePlatform?.()) {
        void Filesystem.writeFile({
          path: CAPACITOR_MIRROR_PATH,
          data: serialized,
          directory: Directory.Data,
          encoding: Encoding.UTF8,
          recursive: true,
        }).catch(() => undefined);
      }
    } catch {
      // Ignore outside native Capacitor shell
    }
  }

  public getState(): LayerPresetStoreState {
    return this.state;
  }

  public getActiveSelections(): CartLayerSelection[] {
    return this.state.activeCart
      .filter((i) => i.enabled)
      .map((i) => ({
        layerId: i.layerId,
        maxZoomOverride: i.maxZoomOverride,
        clampCenter1Mi: i.clampCenter1Mi,
        paceRings: i.paceRings,
      }));
  }

  public hasLayer(layerId: StoreLayerId): boolean {
    return this.state.activeCart.some((i) => i.layerId === layerId && i.enabled);
  }

  public getCartItem(layerId: StoreLayerId): LayerCartItem | undefined {
    return this.state.activeCart.find((i) => i.layerId === layerId);
  }

  /**
   * Adds a layer and automatically resolves required base dependencies
   * (e.g., adding terrain_uhd ensures terrain_base + terrain_lidar).
   */
  public addLayer(
    layerId: StoreLayerId,
    opts?: { maxZoomOverride?: number; paceRings?: PaceRingId[]; clampCenter1Mi?: boolean },
  ): { addedDependencies: StoreLayerId[] } {
    const addedDependencies: StoreLayerId[] = [];
    const desc = LAYER_BY_ID[layerId];
    if (!desc) return { addedDependencies };

    const ensure = (id: StoreLayerId, isDep: boolean) => {
      const existing = this.state.activeCart.find((i) => i.layerId === id);
      if (existing) {
        existing.enabled = true;
        if (!isDep && opts) {
          if (opts.maxZoomOverride !== undefined) existing.maxZoomOverride = opts.maxZoomOverride;
          if (opts.paceRings !== undefined) existing.paceRings = [...opts.paceRings];
          if (opts.clampCenter1Mi !== undefined) existing.clampCenter1Mi = opts.clampCenter1Mi;
        }
        return;
      }
      const d = LAYER_BY_ID[id];
      this.state.activeCart.push({
        layerId: id,
        enabled: true,
        paceRings: !isDep && opts?.paceRings ? [...opts.paceRings] : [...d.canonicalPaceRings],
        ...(!isDep && opts?.maxZoomOverride !== undefined ? { maxZoomOverride: opts.maxZoomOverride } : {}),
        ...(!isDep && opts?.clampCenter1Mi !== undefined ? { clampCenter1Mi: opts.clampCenter1Mi } : {}),
      });
      if (isDep) addedDependencies.push(id);
    };

    for (const reqId of desc.requiresLayers) {
      const reqDesc = LAYER_BY_ID[reqId];
      for (const nested of reqDesc.requiresLayers) ensure(nested, true);
      ensure(reqId, true);
    }
    ensure(layerId, false);
    this.state.activePresetId = null;
    this.emit();
    return { addedDependencies };
  }

  public removeLayer(layerId: StoreLayerId, removeDependents = true): { removedDependents: StoreLayerId[] } {
    const removedDependents: StoreLayerId[] = [];
    const toRemove = new Set<StoreLayerId>([layerId]);
    if (removeDependents) {
      for (const item of this.state.activeCart) {
        const d = LAYER_BY_ID[item.layerId];
        if (d.requiresLayers.includes(layerId)) {
          toRemove.add(item.layerId);
          removedDependents.push(item.layerId);
        }
      }
    }
    this.state.activeCart = this.state.activeCart.filter((i) => !toRemove.has(i.layerId));
    this.state.activePresetId = null;
    this.emit();
    return { removedDependents };
  }

  public toggleLayer(layerId: StoreLayerId): { added: boolean; addedDependencies: StoreLayerId[]; removedDependents: StoreLayerId[] } {
    if (this.hasLayer(layerId)) {
      const { removedDependents } = this.removeLayer(layerId, true);
      return { added: false, addedDependencies: [], removedDependents };
    }
    const { addedDependencies } = this.addLayer(layerId);
    return { added: true, addedDependencies, removedDependents: [] };
  }

  public updateLayerOptions(
    layerId: StoreLayerId,
    patch: { maxZoomOverride?: number; clampCenter1Mi?: boolean; paceRings?: PaceRingId[] },
  ): void {
    const item = this.state.activeCart.find((i) => i.layerId === layerId);
    if (!item) return;
    if ('maxZoomOverride' in patch) item.maxZoomOverride = patch.maxZoomOverride;
    if ('clampCenter1Mi' in patch) item.clampCenter1Mi = patch.clampCenter1Mi;
    if ('paceRings' in patch) item.paceRings = patch.paceRings ? [...patch.paceRings] : undefined;
    this.state.activePresetId = null;
    this.emit();
  }

  public clampHeavyUhdToCenter1Mi(): void {
    for (const item of this.state.activeCart) {
      if (item.layerId === 'terrain_uhd' || item.layerId === 'marine_s102_uhd' || item.layerId === 'imagery') {
        item.clampCenter1Mi = true;
      }
    }
    this.emit();
  }

  public clearCenterClamp(): void {
    for (const item of this.state.activeCart) {
      item.clampCenter1Mi = false;
    }
    this.emit();
  }

  public setOptions(patch: { bundleViewer?: boolean; includeAlerts?: boolean; preferRangeSlice?: boolean }): void {
    if (patch.bundleViewer !== undefined) this.state.bundleViewer = patch.bundleViewer;
    if (patch.includeAlerts !== undefined) this.state.includeAlerts = patch.includeAlerts;
    if (patch.preferRangeSlice !== undefined) this.state.preferRangeSlice = patch.preferRangeSlice;
    this.emit();
  }

  public applyPreset(presetId: string): DownloadCartPreset | null {
    const found = this.state.presets.find((p) => p.id === presetId);
    if (!found) return null;
    this.state.activeCart = cloneItems(found.items);
    this.state.activePresetId = found.id;
    this.state.bundleViewer = found.bundleViewer;
    this.state.includeAlerts = found.includeAlerts;
    this.state.preferRangeSlice = found.preferRangeSlice;
    this.emit();
    return found;
  }

  public saveCartAsDefault(): DownloadCartPreset {
    const now = new Date().toISOString();
    let customDefault = this.state.presets.find((p) => p.id === 'my-default-cart');
    if (!customDefault) {
      customDefault = {
        schema: LAYER_PRESET_SCHEMA,
        id: 'my-default-cart',
        name: 'My Default Cart',
        description: 'Saved personal default layer loadout.',
        builtIn: false,
        isDefault: true,
        items: cloneItems(this.state.activeCart),
        bundleViewer: this.state.bundleViewer,
        includeAlerts: this.state.includeAlerts,
        preferRangeSlice: this.state.preferRangeSlice,
        wifiOnlyThresholdMb: 250,
        createdAtIso: now,
        updatedAtIso: now,
      };
      this.state.presets.unshift(customDefault);
    } else {
      customDefault.items = cloneItems(this.state.activeCart);
      customDefault.bundleViewer = this.state.bundleViewer;
      customDefault.includeAlerts = this.state.includeAlerts;
      customDefault.preferRangeSlice = this.state.preferRangeSlice;
      customDefault.updatedAtIso = now;
    }
    for (const p of this.state.presets) p.isDefault = p.id === customDefault.id;
    this.state.defaultPresetId = customDefault.id;
    this.state.activePresetId = customDefault.id;
    this.emit();
    return customDefault;
  }

  public createPreset(name: string, setAsDefault = false): DownloadCartPreset {
    const clean = name.trim().slice(0, 36) || `Custom Loadout ${this.state.presets.length + 1}`;
    const now = new Date().toISOString();
    const id = `custom-${clean.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'preset'}-${Date.now().toString(36).slice(-4)}`;
    const preset: DownloadCartPreset = {
      schema: LAYER_PRESET_SCHEMA,
      id,
      name: clean,
      description: `Custom preset (${this.state.activeCart.length} layers)`,
      builtIn: false,
      isDefault: setAsDefault,
      items: cloneItems(this.state.activeCart),
      bundleViewer: this.state.bundleViewer,
      includeAlerts: this.state.includeAlerts,
      preferRangeSlice: this.state.preferRangeSlice,
      wifiOnlyThresholdMb: 250,
      createdAtIso: now,
      updatedAtIso: now,
    };
    if (setAsDefault) {
      for (const p of this.state.presets) p.isDefault = false;
      this.state.defaultPresetId = preset.id;
    }
    this.state.presets.push(preset);
    this.state.activePresetId = preset.id;
    this.emit();
    return preset;
  }

  public renamePreset(presetId: string, newName: string): boolean {
    const preset = this.state.presets.find((p) => p.id === presetId && !p.builtIn);
    if (!preset) return false;
    const clean = newName.trim().slice(0, 36);
    if (!clean) return false;
    preset.name = clean;
    preset.updatedAtIso = new Date().toISOString();
    this.emit();
    return true;
  }

  public deletePreset(presetId: string): boolean {
    const idx = this.state.presets.findIndex((p) => p.id === presetId && !p.builtIn);
    if (idx < 0) return false;
    const wasDefault = this.state.presets[idx].isDefault;
    this.state.presets.splice(idx, 1);
    if (wasDefault) {
      this.state.presets[0].isDefault = true;
      this.state.defaultPresetId = this.state.presets[0].id;
    }
    if (this.state.activePresetId === presetId) {
      this.state.activePresetId = null;
    }
    this.emit();
    return true;
  }

  public importPreset(preset: DownloadCartPreset): DownloadCartPreset {
    this.state.presets.push(preset);
    this.state.activeCart = cloneItems(preset.items);
    this.state.activePresetId = preset.id;
    this.state.bundleViewer = preset.bundleViewer;
    this.emit();
    return preset;
  }

  public enqueueWifiJob(job: Omit<QueuedWifiJob, 'id' | 'createdAtIso'>): QueuedWifiJob {
    const entry: QueuedWifiJob = {
      ...job,
      id: `wifi-${Date.now().toString(36)}`,
      createdAtIso: new Date().toISOString(),
    };
    this.state.wifiQueue = [entry, ...this.state.wifiQueue].slice(0, 6);
    this.emit();
    return entry;
  }

  public clearWifiQueue(): void {
    this.state.wifiQueue = [];
    this.emit();
  }
}
