import * as maplibregl from 'maplibre-gl';
import {
  cropHaloInRgbaBuffer,
  decodeUnpremultipliedRgba,
  shouldStripDemAlpha,
  stripAlphaForDemBitmap,
} from './dem_alpha';
import type { TerrainEncodingId } from '../shaders/gpu_relief_layer';

export type LandMode = 'topo_sun' | 'topo_paper' | 'slope_grade' | 'elev_band' | 'lidar_mono';
export type CompareTier = '1m' | '30m';
export type ReliefThemeMode = 'day' | 'dim-night' | 'red-light';
export type MarineDepthUnit = 'ft' | 'm';

export const MARINE_SOUNDING_DENSITY_LEVELS = ['off', 'sparse', 'balanced', 'dense', 'max'] as const;
export type MarineSoundingDensity = (typeof MARINE_SOUNDING_DENSITY_LEVELS)[number];

const MARINE_SOUNDING_PADDING: Record<MarineSoundingDensity, number> = {
  off: 30,
  sparse: 54,
  balanced: 30,
  dense: 14,
  max: 4,
};

const MARINE_SOUNDING_MIN_ZOOM: Record<MarineSoundingDensity, number> = {
  off: 11,
  sparse: 12,
  balanced: 11,
  dense: 10,
  max: 10,
};

const MARINE_SOUNDING_LABELS: Record<MarineSoundingDensity, string> = {
  off: 'Off',
  sparse: 'Sparse',
  balanced: 'Balanced',
  dense: 'Dense',
  max: 'Max',
};

export function normalizeMarineSoundingDensity(v?: string | null): MarineSoundingDensity {
  if (!v) return 'balanced';
  const normalized = v.trim().toLowerCase();
  if ((MARINE_SOUNDING_DENSITY_LEVELS as readonly string[]).includes(normalized)) {
    return normalized as MarineSoundingDensity;
  }
  return 'balanced';
}

export function getMarineSoundingPadding(density: MarineSoundingDensity): number {
  return MARINE_SOUNDING_PADDING[normalizeMarineSoundingDensity(density)];
}

export function getMarineSoundingMinZoom(density: MarineSoundingDensity): number {
  return MARINE_SOUNDING_MIN_ZOOM[normalizeMarineSoundingDensity(density)];
}

export function buildMarineSoundingSortKey(): maplibregl.ExpressionSpecification {
  return ['coalesce', ['to-number', ['get', 'VALSOU']], 9999] as maplibregl.ExpressionSpecification;
}

export function formatMarineSoundingDensityLabel(density: MarineSoundingDensity): string {
  return MARINE_SOUNDING_LABELS[normalizeMarineSoundingDensity(density)];
}

export function buildMarineSoundingTextField(unit: MarineDepthUnit): maplibregl.ExpressionSpecification {
  if (unit === 'm') {
    return [
      'case',
      ['has', 'VALSOU'],
      ['concat', ['to-string', ['/', ['round', ['*', ['to-number', ['get', 'VALSOU']], 10]], 10]], ' m'],
      '',
    ] as maplibregl.ExpressionSpecification;
  }
  return [
    'case',
    ['has', 'VALSOU'],
    ['concat', ['to-string', ['/', ['round', ['*', ['to-number', ['get', 'VALSOU']], 32.8084]], 10]], ' ft'],
    '',
  ] as maplibregl.ExpressionSpecification;
}

export function buildMarineContourTextField(unit: MarineDepthUnit): maplibregl.ExpressionSpecification {
  const valExpr: maplibregl.ExpressionSpecification = [
    'to-number',
    ['coalesce', ['get', 'VALDCO'], ['get', 'depth_m'], ['get', 'depth'], -1],
  ] as maplibregl.ExpressionSpecification;
  if (unit === 'm') {
    return [
      'case',
      ['>', valExpr, 0],
      ['concat', ['to-string', ['/', ['round', ['*', valExpr, 10]], 10]], ' m'],
      '',
    ] as maplibregl.ExpressionSpecification;
  }
  return [
    'case',
    ['>', valExpr, 0],
    ['concat', ['to-string', ['round', ['*', valExpr, 3.28084]]], ' ft'],
    '',
  ] as maplibregl.ExpressionSpecification;
}

export type MarineReliefPaletteId =
  | 'spectrum'
  | 'ocean'
  | 'turquoise'
  | 'copper_slope'
  | 'thermal'
  | 'gray_lidar'
  | 'custom';
export type MarineReliefPresetId =
  | 'auto'
  | 'shallow_reef'
  | 'bay_channel'
  | 'wreck_3d'
  | 'coastal_shelf'
  | 'wreck_ledge'
  | 'deep_dropoff'
  | 'soft_overlay'
  | 'custom';

const VALID_MARINE_RELIEF_PRESETS: ReadonlySet<MarineReliefPresetId> = new Set<MarineReliefPresetId>([
  'auto',
  'shallow_reef',
  'bay_channel',
  'wreck_3d',
  'coastal_shelf',
  'wreck_ledge',
  'deep_dropoff',
  'soft_overlay',
  'custom',
]);
const LEGACY_WRECK_PRESET_ALIAS = ['wreck_', 'cm', 'or'].join('');

export function normalizeMarinePresetId(id?: string | null): MarineReliefPresetId {
  if (!id) return 'auto';
  const normalized = id.trim().toLowerCase();
  if (normalized === LEGACY_WRECK_PRESET_ALIAS) return 'wreck_3d';
  if (VALID_MARINE_RELIEF_PRESETS.has(normalized as MarineReliefPresetId)) {
    return normalized as MarineReliefPresetId;
  }
  return 'auto';
}

export interface MarineShaderConfig {
  preset: MarineReliefPresetId;
  autoMode: boolean;
  palette: MarineReliefPaletteId;
  customColors: [string, string, string];
  minDepthM: number;
  maxDepthM: number;
  exaggeration: number;
  terrain3dExag: number;
  sunAzimuthDeg: number;
  sunElevationDeg: number;
  opacity: number;
  multiDir: boolean;
  slopeHighlight: boolean;
  slopeStrength: number;
}

export interface MarineReliefPreset {
  id: MarineReliefPresetId;
  label: string;
  palette: MarineReliefPaletteId;
  sunAzimuthDeg: number;
  sunElevationDeg: number;
  exaggeration: number;
  minDepthM: number;
  maxDepthM: number;
  opacity: number;
  multiDir: boolean;
  slopeHighlight?: boolean;
  slopeStrength?: number;
}

export const MARINE_RELIEF_PRESETS: readonly MarineReliefPreset[] = [
  {
    id: 'shallow_reef',
    label: 'Shallow Reef (0–60m)',
    palette: 'spectrum',
    sunAzimuthDeg: 335,
    sunElevationDeg: 24,
    exaggeration: 8,
    minDepthM: 0,
    maxDepthM: 60,
    opacity: 0.9,
    multiDir: true,
  },
  {
    id: 'bay_channel',
    label: 'Bay & Channel (0–25m)',
    palette: 'spectrum',
    sunAzimuthDeg: 315,
    sunElevationDeg: 20,
    exaggeration: 10,
    minDepthM: 0,
    maxDepthM: 25,
    opacity: 0.92,
    multiDir: true,
  },
  {
    id: 'wreck_3d',
    label: 'Wreck 3D (12–55m)',
    palette: 'spectrum',
    sunAzimuthDeg: 315,
    sunElevationDeg: 18,
    exaggeration: 10,
    minDepthM: 12,
    maxDepthM: 55,
    opacity: 0.94,
    multiDir: true,
  },
  {
    id: 'coastal_shelf',
    label: 'Coastal Shelf',
    palette: 'spectrum',
    sunAzimuthDeg: 315,
    sunElevationDeg: 35,
    exaggeration: 6,
    minDepthM: 0,
    maxDepthM: 100,
    opacity: 0.88,
    multiDir: true,
  },
  {
    id: 'wreck_ledge',
    label: 'Wreck & Ledge',
    palette: 'copper_slope',
    sunAzimuthDeg: 315,
    sunElevationDeg: 18,
    exaggeration: 12,
    minDepthM: 0,
    maxDepthM: 55,
    opacity: 0.92,
    multiDir: true,
    slopeHighlight: true,
    slopeStrength: 0.9,
  },
  {
    id: 'deep_dropoff',
    label: 'Deep Drop-Off',
    palette: 'spectrum',
    sunAzimuthDeg: 300,
    sunElevationDeg: 28,
    exaggeration: 5,
    minDepthM: 5,
    maxDepthM: 280,
    opacity: 0.9,
    multiDir: true,
  },
  {
    id: 'soft_overlay',
    label: 'Soft Chart',
    palette: 'ocean',
    sunAzimuthDeg: 315,
    sunElevationDeg: 36,
    exaggeration: 5,
    minDepthM: 0,
    maxDepthM: 80,
    opacity: 0.8,
    multiDir: true,
  },
];

export const MARINE_RELIEF_PALETTES: Record<
  MarineReliefPaletteId,
  ReadonlyArray<readonly [number, readonly [number, number, number]]>
> = {
  spectrum: [
    [0.0, [215, 25, 28]],
    [0.14, [244, 109, 35]],
    [0.28, [253, 174, 59]],
    [0.42, [254, 224, 90]],
    [0.56, [65, 199, 125]],
    [0.7, [27, 178, 216]],
    [0.85, [36, 99, 216]],
    [1.0, [43, 30, 120]],
  ],
  ocean: [
    [0.0, [145, 238, 222]],
    [0.22, [68, 198, 210]],
    [0.48, [30, 142, 198]],
    [0.75, [19, 82, 148]],
    [1.0, [8, 32, 74]],
  ],
  turquoise: [
    [0.0, [245, 198, 108]],
    [0.18, [110, 224, 200]],
    [0.42, [34, 176, 206]],
    [0.72, [24, 96, 176]],
    [1.0, [14, 34, 92]],
  ],
  copper_slope: [
    [0.0, [242, 114, 54]],
    [0.2, [245, 200, 88]],
    [0.45, [72, 212, 176]],
    [0.72, [42, 148, 218]],
    [1.0, [24, 52, 126]],
  ],
  thermal: [
    [0.0, [255, 250, 215]],
    [0.18, [255, 200, 52]],
    [0.4, [238, 92, 68]],
    [0.64, [162, 34, 134]],
    [0.84, [66, 20, 118]],
    [1.0, [12, 14, 48]],
  ],
  gray_lidar: [
    [0.0, [232, 236, 240]],
    [0.35, [176, 186, 198]],
    [0.7, [104, 118, 134]],
    [1.0, [34, 46, 62]],
  ],
  custom: [
    [0.0, [249, 115, 22]],
    [0.5, [6, 182, 212]],
    [1.0, [30, 27, 75]],
  ],
};

function normalizeHexColor(raw: string | undefined | null, fallback: string): string {
  const s = (raw ?? '').trim().replace(/^#/, '');
  return /^[0-9a-fA-F]{6}$/.test(s) ? `#${s.toLowerCase()}` : fallback;
}

function parseHexRgb(raw: string | undefined | null): [number, number, number] | null {
  const s = (raw ?? '').trim().replace(/^#/, '');
  if (!/^[0-9a-fA-F]{6}$/.test(s)) return null;
  return [
    parseInt(s.slice(0, 2), 16),
    parseInt(s.slice(2, 4), 16),
    parseInt(s.slice(4, 6), 16),
  ];
}

export function createDefaultMarineShaderConfig(): MarineShaderConfig {
  return {
    preset: 'auto',
    autoMode: true,
    palette: 'spectrum',
    customColors: ['#f97316', '#06b6d4', '#1e1b4b'],
    minDepthM: 0,
    maxDepthM: 60,
    exaggeration: 9,
    terrain3dExag: 4,
    sunAzimuthDeg: 325,
    sunElevationDeg: 22,
    opacity: 0.92,
    multiDir: true,
    slopeHighlight: false,
    slopeStrength: 0.85,
  };
}

export function marineShaderConfigFromPreset(
  id: MarineReliefPresetId | string,
  current?: MarineShaderConfig,
): MarineShaderConfig {
  const normId = normalizeMarinePresetId(id);
  const base = current ? { ...current, customColors: [...current.customColors] as [string, string, string] } : createDefaultMarineShaderConfig();
  if (normId === 'auto') {
    return { ...base, preset: 'auto', autoMode: true };
  }
  if (normId === 'custom') {
    return { ...base, preset: 'custom', autoMode: false };
  }
  const p = MARINE_RELIEF_PRESETS.find((x) => x.id === normId) ?? MARINE_RELIEF_PRESETS[0];
  return {
    ...base,
    preset: p.id,
    autoMode: false,
    palette: p.palette,
    minDepthM: p.minDepthM,
    maxDepthM: p.maxDepthM,
    exaggeration: p.exaggeration,
    sunAzimuthDeg: p.sunAzimuthDeg,
    sunElevationDeg: p.sunElevationDeg,
    opacity: p.opacity,
    multiDir: p.multiDir,
    slopeHighlight: Boolean(p.slopeHighlight),
    slopeStrength: p.slopeStrength ?? base.slopeStrength,
  };
}

export function buildMarineLegendGradientCss(
  palette: MarineReliefPaletteId,
  customColors?: [string, string, string],
): string {
  if (palette === 'custom' && customColors && customColors.length === 3) {
    const c0 = normalizeHexColor(customColors[0], '#f97316');
    const c1 = normalizeHexColor(customColors[1], '#06b6d4');
    const c2 = normalizeHexColor(customColors[2], '#1e1b4b');
    return `linear-gradient(90deg, ${c0} 0%, ${c1} 50%, ${c2} 100%)`;
  }
  const stops = MARINE_RELIEF_PALETTES[palette] ?? MARINE_RELIEF_PALETTES.spectrum;
  const parts = stops.map(([t, [r, g, b]]) => `rgb(${r},${g},${b}) ${Math.round(t * 100)}%`);
  return `linear-gradient(90deg, ${parts.join(', ')})`;
}

export function marineShaderToReliefParams(cfg: MarineShaderConfig): Partial<TerrainReliefParams> {
  return {
    marinePreset: cfg.preset,
    marinePalette: cfg.palette,
    marineMinDepthM: cfg.minDepthM,
    marineMaxDepthM: Math.max(cfg.minDepthM + 1, cfg.maxDepthM),
    marineExag: cfg.exaggeration,
    marineSunAzimuthDeg: cfg.sunAzimuthDeg,
    marineSunElevationDeg: cfg.sunElevationDeg,
    marineMultiDir: cfg.multiDir,
    marineSlopeHighlight: cfg.slopeHighlight,
    marineSlopeStrength: cfg.slopeStrength,
    marineCustomColors: cfg.customColors,
  };
}

export function getMarineReliefPreset(id?: string | null): MarineReliefPreset {
  const normId = normalizeMarinePresetId(id);
  return (
    MARINE_RELIEF_PRESETS.find((p) => p.id === normId) ?? MARINE_RELIEF_PRESETS[0]
  );
}

export interface TerrainReliefParams {
  mode: LandMode;
  compareTier: CompareTier;
  sunAzimuthDeg: number;
  sunElevationDeg: number;
  exaggeration: number;
  multiDir: boolean;
  minElevM: number;
  maxElevM: number;
  version: number;
  castShadows?: boolean;
  themeMode?: ReliefThemeMode;
  marinePreset?: MarineReliefPresetId;
  marinePalette?: MarineReliefPaletteId;
  marineMinDepthM?: number;
  marineMaxDepthM?: number;
  marineExag?: number;
  marineSunAzimuthDeg?: number;
  marineSunElevationDeg?: number;
  marineMultiDir?: boolean;
  marineSlopeHighlight?: boolean;
  marineSlopeStrength?: number;
  marineCustomColors?: [string, string, string];
  waterOnly?: boolean;
  landOnly?: boolean;
}

export interface MarineBathymetryOpts {
  baseUrl: string;
  terrainUrl?: string;
  terrainS102Url?: string;
  s102MinZoom?: number;
  s102MaxZoom?: number;
  maxZoom?: number;
  minZoom?: number;
  bounds: [number, number, number, number];
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  layerKind?: string;
  terrainEncoding?: TerrainEncodingId;
}

export interface MarineUhdStatus {
  hasUhd: boolean;
  maxZoom: number;
  label: string;
  insideBox: boolean;
}

export interface TerrainProtocolOpts {
  baseUrl: string;
  bounds: [number, number, number, number];
  lidarUrl?: string;
  compare30mUrl?: string;
  baseTerrainUrl?: string;
  lidarMinZoom?: number;
  lidarMaxZoom?: number;
  uhdBounds?: [number, number, number, number];
  uhdBoxes?: Array<[number, number, number, number]>;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  uhdLidarMaxZoom?: number;
  layerKind?: string;
  baseMaxZoom?: number;
  minZoom?: number;
  marineBathymetry?: MarineBathymetryOpts;
}

export interface TerrainUhdStatus {
  hasUhd: boolean;
  active: boolean;
  tileZoom: number;
  maxZoom: number;
  label: string;
  insideBox: boolean;
  tier: 'uhd17' | 'uhd16' | 'base15' | 'baseline30m' | 'none';
}

export interface ElevationSample {
  elevM: number | null;
  slopeDeg: number | null;
  tier: 'lidar' | '30m' | 'base' | 'none';
  tileZoom: number;
}

interface ResolvedMarineBathymetryOpts {
  baseUrl: string;
  terrainUrl: string;
  terrainS102Url: string;
  s102MinZoom: number;
  s102MaxZoom: number;
  maxZoom: number;
  minZoom: number;
  bounds: [number, number, number, number];
  uhdCoverageBoxes: Array<[number, number, number, number]>;
  layerKind: string;
  terrainEncoding: TerrainEncodingId;
}

interface ResolvedProtocolOpts {
  baseUrl: string;
  bounds: [number, number, number, number];
  lidarUrl: string;
  compare30mUrl: string;
  baseTerrainUrl: string;
  lidarMinZoom: number;
  lidarMaxZoom: number;
  uhdBounds: [number, number, number, number] | null;
  uhdCoverageBoxes: Array<[number, number, number, number]>;
  uhdLidarMaxZoom: number;
  layerKind: string;
  baseMaxZoom: number;
  minZoom: number;
  marineBathymetry: ResolvedMarineBathymetryOpts | null;
}

export const DEFAULT_LAND_3D_EXAG = 1.6;

const MAX_CACHE = 256;
const MAX_HORIZON_CACHE = 64;
const elevCache = new Map<string, Float32Array | null>();
const horizonCache = new Map<string, Float32Array>();
const inflightTileFetches = new Map<string, Promise<Float32Array | null>>();

let currentOpts: ResolvedProtocolOpts | null = null;
let activeTerrainArchives: ResolvedProtocolOpts[] = [];
let activeMarineBathymetryArchives: ResolvedMarineBathymetryOpts[] = [];
let reliefRegistered = false;
let demRegistered = false;
let emptyPngPromise: Promise<ArrayBuffer> | null = null;
let flatZeroDemPngPromise: Promise<ArrayBuffer> | null = null;
let castShadowsEnabled = false;
let reliefThemeMode: ReliefThemeMode = 'day';
let gpuReliefMode = false;
let demTerrainEncoding: TerrainEncodingId = 'mapbox';

export function setDemTerrainEncoding(enc: TerrainEncodingId): void {
  demTerrainEncoding = enc;
}

export function getDemTerrainEncoding(): TerrainEncodingId {
  return demTerrainEncoding;
}

export function setGpuReliefMode(enabled: boolean): void {
  gpuReliefMode = Boolean(enabled);
  if (gpuReliefMode) {
    elevCache.clear();
    horizonCache.clear();
  }
}

export function isGpuReliefMode(): boolean {
  return gpuReliefMode;
}

export function setCastShadows(enabled: boolean): void {
  castShadowsEnabled = Boolean(enabled);
}

export function getCastShadows(): boolean {
  return castShadowsEnabled;
}

export function setReliefThemeMode(mode: ReliefThemeMode): void {
  reliefThemeMode = mode;
}

export function getReliefThemeMode(): ReliefThemeMode {
  return reliefThemeMode;
}

const TOPO_STOPS: ReadonlyArray<readonly [number, readonly [number, number, number]]> = [
  [0.0, [202, 198, 174]],         // 0m: soft coastal sand / lowland sage
  [120 / 3500, [138, 168, 122]],  // 120m: warm lowland sage-green
  [800 / 3500, [86, 132, 78]],    // 800m: foothills forest
  [1800 / 3500, [168, 150, 120]], // 1800m: montane / sandstone canyon
  [2600 / 3500, [146, 140, 134]], // 2600m: high rock / granite
  [1.0, [242, 246, 252]],         // 3500m+: alpine crest / snow
];

const ELEV_BAND_STOPS: ReadonlyArray<readonly [number, readonly [number, number, number]]> = [
  [0.0, [36, 214, 184]],
  [0.5, [248, 208, 62]],
  [1.0, [242, 88, 126]],
];

const BATHY_SHALLOW_TURQUOISE: readonly [number, number, number] = [64, 224, 208]; // 0m
const BATHY_CERULEAN: readonly [number, number, number] = [14, 165, 233];          // -3m
const BATHY_COBALT: readonly [number, number, number] = [29, 78, 216];             // -10m
const BATHY_DEEP_NAVY: readonly [number, number, number] = [10, 26, 74];           // <= -25m

function sampleBathymetryColor(depthM: number): [number, number, number] {
  const d = Math.max(0, -depthM);
  if (d <= 3) {
    const f = d / 3;
    return [
      BATHY_SHALLOW_TURQUOISE[0] + (BATHY_CERULEAN[0] - BATHY_SHALLOW_TURQUOISE[0]) * f,
      BATHY_SHALLOW_TURQUOISE[1] + (BATHY_CERULEAN[1] - BATHY_SHALLOW_TURQUOISE[1]) * f,
      BATHY_SHALLOW_TURQUOISE[2] + (BATHY_CERULEAN[2] - BATHY_SHALLOW_TURQUOISE[2]) * f,
    ];
  }
  if (d <= 10) {
    const f = (d - 3) / 7;
    return [
      BATHY_CERULEAN[0] + (BATHY_COBALT[0] - BATHY_CERULEAN[0]) * f,
      BATHY_CERULEAN[1] + (BATHY_COBALT[1] - BATHY_CERULEAN[1]) * f,
      BATHY_CERULEAN[2] + (BATHY_COBALT[2] - BATHY_CERULEAN[2]) * f,
    ];
  }
  const f = Math.min(1, (d - 10) / 15);
  return [
    BATHY_COBALT[0] + (BATHY_DEEP_NAVY[0] - BATHY_COBALT[0]) * f,
    BATHY_COBALT[1] + (BATHY_DEEP_NAVY[1] - BATHY_COBALT[1]) * f,
    BATHY_COBALT[2] + (BATHY_DEEP_NAVY[2] - BATHY_COBALT[2]) * f,
  ];
}

export function getElevCache(): Map<string, Float32Array | null> {
  return elevCache;
}

function setElevCache(key: string, val: Float32Array | null): void {
  if (gpuReliefMode) return;
  if (elevCache.has(key)) elevCache.delete(key);
  elevCache.set(key, val);
  if (elevCache.size > MAX_CACHE) {
    const oldest = elevCache.keys().next().value;
    if (oldest !== undefined) elevCache.delete(oldest);
  }
}

function getElevCacheLRU(key: string): Float32Array | null | undefined {
  if (!elevCache.has(key)) return undefined;
  const val = elevCache.get(key) ?? null;
  elevCache.delete(key);
  elevCache.set(key, val);
  return val;
}

export function buildTerrainReliefUrl(p: TerrainReliefParams): string {
  const sh = (p.castShadows ?? castShadowsEnabled) ? 1 : 0;
  const th = p.themeMode ?? reliefThemeMode;
  let url =
    `terrazim-relief://{z}/{x}/{y}?mode=${p.mode}` +
    `&tier=${p.compareTier}` +
    `&az=${Math.round(p.sunAzimuthDeg)}` +
    `&el=${Math.round(p.sunElevationDeg)}` +
    `&ex=${Number(p.exaggeration).toFixed(1)}` +
    `&md=${p.multiDir ? 1 : 0}` +
    `&min=${Math.round(p.minElevM)}` +
    `&max=${Math.round(p.maxElevM)}` +
    `&sh=${sh}` +
    `&th=${th}` +
    `&v=${p.version}`;
  if (p.marinePreset) url += `&mp=${encodeURIComponent(normalizeMarinePresetId(p.marinePreset))}`;
  if (p.marinePalette) url += `&mpal=${encodeURIComponent(p.marinePalette)}`;
  if (p.marineMinDepthM !== undefined) url += `&mmin=${Number(p.marineMinDepthM).toFixed(1)}`;
  if (p.marineMaxDepthM !== undefined) url += `&mmax=${Number(p.marineMaxDepthM).toFixed(1)}`;
  if (p.marineExag !== undefined) url += `&mex=${Number(p.marineExag).toFixed(1)}`;
  if (p.marineSunAzimuthDeg !== undefined) url += `&maz=${Math.round(p.marineSunAzimuthDeg)}`;
  if (p.marineSunElevationDeg !== undefined) url += `&mel=${Math.round(p.marineSunElevationDeg)}`;
  if (p.marineMultiDir !== undefined) url += `&mmd=${p.marineMultiDir ? 1 : 0}`;
  if (p.marineSlopeHighlight !== undefined) url += `&msh=${p.marineSlopeHighlight ? 1 : 0}`;
  if (p.marineSlopeStrength !== undefined) url += `&mss=${Number(p.marineSlopeStrength).toFixed(2)}`;
  if (p.marineCustomColors && p.marineCustomColors.length === 3) {
    url += `&mc0=${p.marineCustomColors[0].replace(/^#/, '')}`;
    url += `&mc1=${p.marineCustomColors[1].replace(/^#/, '')}`;
    url += `&mc2=${p.marineCustomColors[2].replace(/^#/, '')}`;
  }
  if (p.waterOnly) url += '&wo=1';
  if (p.landOnly) url += '&lo=1';
  return url;
}

export function buildTerrainDemUrl(
  compareTier: CompareTier,
  version = 1,
  bathyScale?: number,
): string {
  let url = `terrazim-dem://{z}/{x}/{y}?tier=${compareTier}&v=${version}`;
  if (typeof bathyScale === 'number' && Number.isFinite(bathyScale) && Math.abs(bathyScale - 1.0) > 0.001) {
    url += `&bs=${Math.max(0.5, Math.min(10.0, bathyScale)).toFixed(3)}`;
  }
  return url;
}

function fillTileTemplate(pattern: string, z: number, x: number, y: number): string {
  return pattern
    .replace('{z}', String(z))
    .replace('{x}', String(x))
    .replace('{y}', String(y));
}

function tileIntersectsBounds(
  z: number,
  x: number,
  y: number,
  bounds: [number, number, number, number],
): boolean {
  const n = 1 << z;
  if (x < 0 || y < 0 || x >= n || y >= n) return false;
  const tileMinLon = (x / n) * 360 - 180;
  const tileMaxLon = ((x + 1) / n) * 360 - 180;
  const tileMaxLat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n))) * 180) / Math.PI;
  const tileMinLat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / n))) * 180) / Math.PI;
  const [minLon, minLat, maxLon, maxLat] = bounds;
  return tileMaxLon >= minLon && tileMinLon <= maxLon && tileMaxLat >= minLat && tileMinLat <= maxLat;
}

function tileContainedInBounds(
  z: number,
  x: number,
  y: number,
  bounds: [number, number, number, number],
): boolean {
  const n = 1 << z;
  if (x < 0 || y < 0 || x >= n || y >= n) return false;
  const tileMinLon = (x / n) * 360 - 180;
  const tileMaxLon = ((x + 1) / n) * 360 - 180;
  const tileMaxLat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n))) * 180) / Math.PI;
  const tileMinLat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / n))) * 180) / Math.PI;
  const [minLon, minLat, maxLon, maxLat] = bounds;
  return tileMinLon >= minLon && tileMaxLon <= maxLon && tileMinLat >= minLat && tileMaxLat <= maxLat;
}

function maskGridToBounds(
  grid: Float32Array,
  z: number,
  x: number,
  y: number,
  bounds: [number, number, number, number],
): Float32Array {
  if (tileContainedInBounds(z, x, y, bounds)) {
    return grid;
  }
  const [minLon, minLat, maxLon, maxLat] = bounds;
  const n = 1 << z;
  const out = new Float32Array(grid);
  const colInside = new Uint8Array(256);
  for (let c = 0; c < 256; c++) {
    const lon = ((x + (c + 0.5) / 256) / n) * 360 - 180;
    if (lon >= minLon && lon <= maxLon) colInside[c] = 1;
  }
  for (let r = 0; r < 256; r++) {
    const yf = (y + (r + 0.5) / 256) / n;
    const lat = (Math.atan(Math.sinh(Math.PI * (1 - 2 * yf))) * 180) / Math.PI;
    const rowIn = lat >= minLat && lat <= maxLat;
    const rowOff = r * 256;
    if (!rowIn) {
      out.fill(-10000, rowOff, rowOff + 256);
      continue;
    }
    for (let c = 0; c < 256; c++) {
      if (!colInside[c]) {
        out[rowOff + c] = -10000;
      }
    }
  }
  return out;
}

export function decodeTerrainRgbaPixels(
  rgba: Uint8ClampedArray,
  w: number,
  h: number,
  encoding: TerrainEncodingId = demTerrainEncoding,
): Float32Array {
  const cropped =
    encoding === 'rgba-cm-v2'
      ? cropHaloInRgbaBuffer(rgba, w, h, 256, false)
      : { width: w, height: h, data: rgba };
  const px = cropped.data;
  const out = new Float32Array(cropped.width * cropped.height);
  if (encoding === 'rgba-cm-v2') {
    for (let i = 0, p = 0; i < out.length; i++, p += 4) {
      if (px[p + 3] === 0) {
        out[i] = -10000;
      } else {
        out[i] = -12000 + (px[p] * 655.36 + px[p + 1] * 2.56 + px[p + 2] * 0.01);
      }
    }
    return out;
  }
  for (let i = 0, p = 0; i < out.length; i++, p += 4) {
    if (px[p + 3] === 0) {
      out[i] = -10000;
    } else {
      out[i] = -10000 + (px[p] * 65536 + px[p + 1] * 256 + px[p + 2]) * 0.1;
    }
  }
  return out;
}

async function decodeTerrainBlob(
  blob: Blob,
  encoding: TerrainEncodingId = demTerrainEncoding,
): Promise<Float32Array> {
  // Only preserve non-255 uncertainty alpha via WebGL2 for rgba-cm-v2; mapbox opaque RGB skips ReadPixels!
  const { width: w, height: h, data: rgba } = await decodeUnpremultipliedRgba(
    blob,
    encoding === 'rgba-cm-v2',
  );
  return decodeTerrainRgbaPixels(rgba, w, h, encoding);
}

async function fetchRawTileBuffer(
  sourcePattern: string,
  baseUrl: string,
  z: number,
  x: number,
  y: number,
  signal?: AbortSignal,
): Promise<ArrayBuffer | null> {
  const rel = fillTileTemplate(sourcePattern, z, x, y);
  const url = new URL(rel, baseUrl).href;
  try {
    const resp = await fetch(url, signal ? { signal } : undefined);
    if (!resp.ok) return null;
    return await resp.arrayBuffer();
  } catch (err) {
    if ((err as { name?: string })?.name === 'AbortError' || signal?.aborted) {
      throw err;
    }
    return null;
  }
}

async function fetchElevTile(
  kind: 'lidar' | '30m' | 'base',
  sourcePattern: string,
  opts: ResolvedProtocolOpts,
  z: number,
  x: number,
  y: number,
  signal?: AbortSignal,
): Promise<Float32Array | null> {
  if (!tileIntersectsBounds(z, x, y, opts.bounds)) {
    return null;
  }

  const key = `${opts.baseUrl}|${kind}:${z}/${x}/${y}`;
  const cached = getElevCacheLRU(key);
  if (cached !== undefined) {
    return cached;
  }

  if (signal?.aborted) {
    throw new DOMException('Aborted', 'AbortError');
  }

  let task = inflightTileFetches.get(key);
  if (!task) {
    task = (async (): Promise<Float32Array | null> => {
      try {
        const rel = fillTileTemplate(sourcePattern, z, x, y);
        const url = new URL(rel, opts.baseUrl).href;
        // Do NOT forward caller AbortSignal into the shared inflight fetch, otherwise
        // aborting one layer (e.g. DEM) poisons another layer awaiting the same tile.
        const resp = await fetch(url);
        if (!resp.ok) {
          if (resp.status === 404 || resp.status === 204 || resp.status === 410) {
            setElevCache(key, null);
          }
          return null;
        }
        const blob = await resp.blob();
        const decoded = await decodeTerrainBlob(blob);
        setElevCache(key, decoded);
        return decoded;
      } catch {
        // Do NOT negatively cache transient network/decode errors as missing tiles.
        return null;
      } finally {
        inflightTileFetches.delete(key);
      }
    })();

    inflightTileFetches.set(key, task);
  }

  const res = await task;
  if (signal?.aborted) {
    throw new DOMException('Aborted', 'AbortError');
  }
  return res;
}

function isNodata(v: number): boolean {
  return v <= -9000 || !Number.isFinite(v);
}

function upsampleParentTile(
  parent: Float32Array,
  dz: number,
  x: number,
  y: number,
  px: number,
  py: number,
): Float32Array {
  const scale = 1 << dz;
  const ox = (x - (px << dz)) * (256 / scale);
  const oy = (y - (py << dz)) * (256 / scale);
  const out = new Float32Array(256 * 256);

  for (let r = 0; r < 256; r++) {
    const sy = oy + (r + 0.5) / scale - 0.5;
    const y0 = Math.max(0, Math.min(255, Math.floor(sy)));
    const y1 = Math.max(0, Math.min(255, y0 + 1));
    const wy = Math.max(0, Math.min(1, sy - y0));
    for (let c = 0; c < 256; c++) {
      const sx = ox + (c + 0.5) / scale - 0.5;
      const x0 = Math.max(0, Math.min(255, Math.floor(sx)));
      const x1 = Math.max(0, Math.min(255, x0 + 1));
      const wx = Math.max(0, Math.min(1, sx - x0));

      const v00 = parent[y0 * 256 + x0];
      const v10 = parent[y0 * 256 + x1];
      const v01 = parent[y1 * 256 + x0];
      const v11 = parent[y1 * 256 + x1];

      if (isNodata(v00) || isNodata(v10) || isNodata(v01) || isNodata(v11)) {
        const valid = [v00, v10, v01, v11].find((v) => !isNodata(v));
        out[r * 256 + c] = valid ?? -10000;
      } else {
        out[r * 256 + c] =
          (v00 * (1 - wx) + v10 * wx) * (1 - wy) + (v01 * (1 - wx) + v11 * wx) * wy;
      }
    }
  }
  return out;
}

function tileIntersectsTerrainUhd(
  opts: ResolvedProtocolOpts,
  z: number,
  x: number,
  y: number,
): boolean {
  if (opts.uhdCoverageBoxes.length > 0) {
    return tileIntersectsAnyBox(z, x, y, opts.uhdCoverageBoxes);
  }
  if (opts.uhdBounds) {
    return tileIntersectsBounds(z, x, y, opts.uhdBounds);
  }
  if (opts.layerKind === 'terrain-uhd') {
    return tileIntersectsBounds(z, x, y, opts.bounds);
  }
  return false;
}

function pointInTerrainUhd(opts: ResolvedProtocolOpts, lon: number, lat: number): boolean {
  const boxes =
    opts.uhdCoverageBoxes.length > 0
      ? opts.uhdCoverageBoxes
      : opts.uhdBounds
        ? [opts.uhdBounds]
        : opts.layerKind === 'terrain-uhd'
          ? [opts.bounds]
          : [];
  for (const bx of boxes) {
    if (lon >= bx[0] && lon <= bx[2] && lat >= bx[1] && lat <= bx[3]) {
      return true;
    }
  }
  return false;
}

async function resolveElevationGrid(
  opts: ResolvedProtocolOpts,
  z: number,
  x: number,
  y: number,
  compareTier: CompareTier,
  signal?: AbortSignal,
): Promise<{ grid: Float32Array; tier: 'lidar' | '30m' | 'base'; tileZoom: number } | null> {
  if (z < opts.minZoom || !tileIntersectsBounds(z, x, y, opts.bounds)) {
    return null;
  }

  const insideUhd = tileIntersectsTerrainUhd(opts, z, x, y);
  if ((opts.layerKind === 'terrain-uhd' || opts.minZoom >= 16) && opts.uhdCoverageBoxes.length > 0 && !insideUhd) {
    return null;
  }

  if (z >= opts.lidarMinZoom) {
    const maxLidarZ = insideUhd ? Math.max(opts.lidarMaxZoom, opts.uhdLidarMaxZoom) : opts.lidarMaxZoom;
    const startLidarZ = Math.min(z, maxLidarZ);
    const kind: 'lidar' | '30m' = compareTier === '30m' ? '30m' : 'lidar';
    const tpl = compareTier === '30m' ? opts.compare30mUrl : opts.lidarUrl;
    for (let pz = startLidarZ; pz >= opts.lidarMinZoom; pz--) {
      if (pz > opts.lidarMaxZoom && !insideUhd) continue;
      const dz = z - pz;
      const px = x >> dz;
      const py = y >> dz;
      const grid = await fetchElevTile(kind, tpl, opts, pz, px, py, signal);
      if (grid) {
        return {
          grid: dz === 0 ? grid : upsampleParentTile(grid, dz, x, y, px, py),
          tier: kind,
          tileZoom: pz,
        };
      }
    }
  }

  if (opts.baseMaxZoom >= opts.minZoom && opts.baseTerrainUrl) {
    const startBaseZ = Math.min(z, opts.baseMaxZoom);
    for (let pz = startBaseZ; pz >= opts.minZoom; pz--) {
      const dz = z - pz;
      const px = x >> dz;
      const py = y >> dz;
      const grid = await fetchElevTile('base', opts.baseTerrainUrl, opts, pz, px, py, signal);
      if (grid) {
        return {
          grid: dz === 0 ? grid : upsampleParentTile(grid, dz, x, y, px, py),
          tier: 'base',
          tileZoom: pz,
        };
      }
    }
  }

  return null;
}

function bboxArea(bounds: [number, number, number, number]): number {
  return Math.max(0, bounds[2] - bounds[0]) * Math.max(0, bounds[3] - bounds[1]);
}

function tileIntersectsAnyBox(
  z: number,
  x: number,
  y: number,
  boxes: Array<[number, number, number, number]>,
): boolean {
  for (let i = 0; i < boxes.length; i++) {
    if (tileIntersectsBounds(z, x, y, boxes[i])) return true;
  }
  return false;
}

function bathyPriority(b: ResolvedMarineBathymetryOpts): number {
  return Math.max(b.s102MaxZoom, b.maxZoom) * 10 + (b.layerKind === 'marine-s102-uhd' ? 1 : 0);
}

function toResolvedBathyOpts(opts: MarineBathymetryOpts): ResolvedMarineBathymetryOpts {
  const baseUrl = opts.baseUrl.endsWith('/') ? opts.baseUrl : `${opts.baseUrl}/`;
  const isUhd = opts.layerKind === 'marine-s102-uhd';
  const boxes = Array.isArray(opts.uhdCoverageBoxes)
    ? opts.uhdCoverageBoxes.filter(
        (b): b is [number, number, number, number] =>
          Array.isArray(b) && b.length === 4 && b.every(Number.isFinite) && b[0] < b[2] && b[1] < b[3],
      )
    : [];
  return {
    baseUrl,
    terrainUrl: opts.terrainUrl !== undefined ? opts.terrainUrl : isUhd ? '' : 'terrain/{z}/{x}/{y}.webp',
    terrainS102Url: opts.terrainS102Url ?? 'terrain-s102/{z}/{x}/{y}.webp',
    s102MinZoom: opts.s102MinZoom ?? (isUhd ? 16 : 14),
    s102MaxZoom: opts.s102MaxZoom ?? (isUhd ? 17 : 15),
    maxZoom: opts.maxZoom ?? (isUhd ? 17 : 13),
    minZoom: opts.minZoom ?? 0,
    bounds: opts.bounds,
    uhdCoverageBoxes: boxes,
    layerKind: opts.layerKind ?? 'marinezim',
    terrainEncoding: opts.terrainEncoding === 'rgba-cm-v2' ? 'rgba-cm-v2' : 'mapbox',
  };
}

export function getActiveTerrainUhdStatusAt(
  lon: number,
  lat: number,
  zoom = 0,
  compareTier: CompareTier = '1m',
): TerrainUhdStatus {
  if (compareTier === '30m') {
    return {
      hasUhd: false,
      active: false,
      tileZoom: Math.min(15, Math.max(0, Math.floor(zoom))),
      maxZoom: 15,
      label: '30m Baseline',
      insideBox: false,
      tier: 'baseline30m',
    };
  }
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
    return { hasUhd: false, active: false, tileZoom: 0, maxZoom: 0, label: '', insideBox: false, tier: 'none' };
  }

  let bestUhdMax = 0;
  let hasBaseLidar = false;

  for (const a of activeTerrainArchives) {
    const [w, s, e, n] = a.bounds;
    if (lon < w || lon > e || lat < s || lat > n) continue;
    const effMax = Math.max(a.uhdLidarMaxZoom, a.lidarMaxZoom);
    if ((a.layerKind === 'terrain-uhd' || effMax >= 16) && pointInTerrainUhd(a, lon, lat)) {
      if (effMax > bestUhdMax) bestUhdMax = effMax;
    }
    if (a.lidarMaxZoom >= 14) {
      hasBaseLidar = true;
    }
  }

  if (bestUhdMax >= 16) {
    if (Number.isFinite(zoom) && zoom >= 16.0) {
      const zTile = zoom >= 17.0 && bestUhdMax >= 17 ? 17 : 16;
      return {
        hasUhd: true,
        active: true,
        tileZoom: zTile,
        maxZoom: bestUhdMax,
        label: `1m UHD · z${zTile}`,
        insideBox: true,
        tier: zTile >= 17 ? 'uhd17' : 'uhd16',
      };
    }
    return {
      hasUhd: true,
      active: false,
      tileZoom: 15,
      maxZoom: bestUhdMax,
      label: bestUhdMax >= 17 ? '1m UHD · z17' : '1m UHD · z16',
      insideBox: true,
      tier: 'base15',
    };
  }

  if (hasBaseLidar) {
    return {
      hasUhd: false,
      active: false,
      tileZoom: 15,
      maxZoom: 15,
      label: '1m Base · z15',
      insideBox: false,
      tier: 'base15',
    };
  }

  return { hasUhd: false, active: false, tileZoom: 0, maxZoom: 0, label: '', insideBox: false, tier: 'none' };
}

export function getActiveMarineUhdStatusAt(lon: number, lat: number, _zoom = 0): MarineUhdStatus {
  const uhds = activeMarineBathymetryArchives.filter(
    (b) => b.layerKind === 'marine-s102-uhd' || b.s102MaxZoom >= 16,
  );
  if (uhds.length === 0) {
    return { hasUhd: false, maxZoom: 0, label: '', insideBox: false };
  }
  let maxZoom = 0;
  let insideBox = false;
  for (const b of uhds) {
    if (b.s102MaxZoom > maxZoom) maxZoom = b.s102MaxZoom;
    if (!insideBox && Number.isFinite(lon) && Number.isFinite(lat)) {
      const boxes = b.uhdCoverageBoxes.length > 0 ? b.uhdCoverageBoxes : [b.bounds];
      for (const bx of boxes) {
        if (lon >= bx[0] && lon <= bx[2] && lat >= bx[1] && lat <= bx[3]) {
          insideBox = true;
          break;
        }
      }
    }
  }
  return {
    hasUhd: true,
    maxZoom,
    label: maxZoom >= 17 ? 'S-102 UHD · 1m' : 'S-102 UHD · 2m',
    insideBox,
  };
}

async function fetchMarineBathyTile(
  bathy: ResolvedMarineBathymetryOpts,
  kind: 's102' | 'bathy',
  sourcePattern: string,
  z: number,
  x: number,
  y: number,
  signal?: AbortSignal,
): Promise<Float32Array | null> {
  if (!tileIntersectsBounds(z, x, y, bathy.bounds)) {
    return null;
  }
  const key = `${bathy.baseUrl}|${bathy.terrainEncoding}|${kind}:${z}/${x}/${y}`;
  const cached = getElevCacheLRU(key);
  if (cached !== undefined) return cached;

  if (signal?.aborted) {
    throw new DOMException('Aborted', 'AbortError');
  }

  let task = inflightTileFetches.get(key);
  if (!task) {
    task = (async (): Promise<Float32Array | null> => {
      try {
        const rel = fillTileTemplate(sourcePattern, z, x, y);
        const url = new URL(rel, bathy.baseUrl).href;
        // Do NOT forward caller AbortSignal into the shared inflight fetch.
        const resp = await fetch(url);
        if (!resp.ok) {
          if (resp.status === 404 || resp.status === 204 || resp.status === 410) {
            setElevCache(key, null);
          }
          return null;
        }
        const blob = await resp.blob();
        const decoded = await decodeTerrainBlob(blob, bathy.terrainEncoding);
        setElevCache(key, decoded);
        return decoded;
      } catch {
        // Do NOT negatively cache transient network/decode errors as missing tiles.
        return null;
      } finally {
        inflightTileFetches.delete(key);
      }
    })();
    inflightTileFetches.set(key, task);
  }

  const res = await task;
  if (signal?.aborted) {
    throw new DOMException('Aborted', 'AbortError');
  }
  return res;
}

async function resolveMarineBathyGrid(
  bathy: ResolvedMarineBathymetryOpts,
  z: number,
  x: number,
  y: number,
  signal?: AbortSignal,
): Promise<{ grid: Float32Array; tileZoom: number } | null> {
  if (!tileIntersectsBounds(z, x, y, bathy.bounds)) {
    return null;
  }

  const resolveBaseBathy = async (): Promise<{ grid: Float32Array; tileZoom: number } | null> => {
    if (!bathy.terrainUrl) return null;
    const startBaseZ = Math.min(z, bathy.maxZoom);
    const minWalk = Math.min(bathy.minZoom, 0);
    for (let pz = startBaseZ; pz >= Math.max(0, minWalk); pz--) {
      const dz = z - pz;
      const px = x >> dz;
      const py = y >> dz;
      const grid = await fetchMarineBathyTile(bathy, 'bathy', bathy.terrainUrl, pz, px, py, signal);
      if (grid) {
        return {
          grid: dz === 0 ? grid : upsampleParentTile(grid, dz, x, y, px, py),
          tileZoom: pz,
        };
      }
    }
    return null;
  };

  let s102Res: { grid: Float32Array; tileZoom: number } | null = null;
  if (z >= bathy.s102MinZoom && bathy.terrainS102Url) {
    const startZ = Math.min(z, bathy.s102MaxZoom);
    for (let pz = startZ; pz >= bathy.s102MinZoom; pz--) {
      const dz = z - pz;
      const px = x >> dz;
      const py = y >> dz;
      if (
        pz >= 16 &&
        bathy.uhdCoverageBoxes.length > 0 &&
        !tileIntersectsAnyBox(pz, px, py, bathy.uhdCoverageBoxes)
      ) {
        continue;
      }
      const grid = await fetchMarineBathyTile(bathy, 's102', bathy.terrainS102Url, pz, px, py, signal);
      if (grid) {
        s102Res = {
          grid: dz === 0 ? grid : upsampleParentTile(grid, dz, x, y, px, py),
          tileZoom: pz,
        };
        break;
      }
    }
  }

  if (!s102Res) {
    return resolveBaseBathy();
  }

  // If the S-102 survey tile contains any nodata or >= 0 ocean holes, composite it
  // pixel-by-pixel over the base bathymetry parent so partial footprints have zero seams.
  let hasHole = false;
  const sGrid = s102Res.grid;
  for (let i = 0; i < sGrid.length; i++) {
    if (isNodata(sGrid[i]) || sGrid[i] >= 0) {
      hasHole = true;
      break;
    }
  }
  if (!hasHole) {
    return s102Res;
  }

  const baseRes = await resolveBaseBathy();
  if (!baseRes) {
    return s102Res;
  }

  const bGrid = baseRes.grid;
  const merged = new Float32Array(65536);
  for (let i = 0; i < 65536; i++) {
    const sv = sGrid[i];
    const bv = bGrid[i];
    if (!isNodata(sv) && sv < 0) {
      merged[i] = sv;
    } else if (!isNodata(bv) && bv < 0) {
      merged[i] = bv;
    } else if (!isNodata(sv)) {
      merged[i] = sv;
    } else {
      merged[i] = bv;
    }
  }
  return {
    grid: merged,
    tileZoom: s102Res.tileZoom,
  };
}

async function resolveComposedMarineBathyGrid(
  z: number,
  x: number,
  y: number,
  signal?: AbortSignal,
): Promise<{ grid: Float32Array; tileZoom: number; baseUrl: string; bounds: [number, number, number, number] } | null> {
  const cands = activeMarineBathymetryArchives.filter((b) => {
    if (!b.terrainUrl && z < b.s102MinZoom) return false;
    if (!tileIntersectsBounds(z, x, y, b.bounds)) return false;
    if (b.layerKind === 'marine-s102-uhd' && b.uhdCoverageBoxes.length > 0 && !tileIntersectsAnyBox(z, x, y, b.uhdCoverageBoxes)) {
      return false;
    }
    return true;
  });
  if (cands.length === 0) return null;

  const settled = await Promise.all(
    cands.map(async (b) => {
      const r = await resolveMarineBathyGrid(b, z, x, y, signal);
      if (!r) return null;
      return {
        grid: maskGridToBounds(r.grid, z, x, y, b.bounds),
        tileZoom: r.tileZoom,
        baseUrl: b.baseUrl,
        bounds: b.bounds,
        prio: bathyPriority(b),
      };
    }),
  );
  const valid = settled.filter((i): i is NonNullable<typeof i> => i !== null);
  if (valid.length === 0) return null;
  if (valid.length === 1) return valid[0];

  // Composite ascending (base bathy -> base S-102 -> UHD S-102) so UHD underwater pixels win with zero seams.
  valid.sort((a, b) => a.tileZoom - b.tileZoom || a.prio - b.prio);
  const merged = new Float32Array(65536);
  merged.fill(-10000);
  const top = valid[valid.length - 1];
  for (const item of valid) {
    const g = item.grid;
    for (let i = 0; i < 65536; i++) {
      const v = g[i];
      if (!isNodata(v) && (v < 0 || isNodata(merged[i]))) {
        merged[i] = v;
      }
    }
  }
  return { grid: merged, tileZoom: top.tileZoom, baseUrl: top.baseUrl, bounds: top.bounds };
}

export async function resolveComposedElevationGrid(
  z: number,
  x: number,
  y: number,
  compareTier: CompareTier,
  signal?: AbortSignal,
): Promise<{ grid: Float32Array; tier: 'lidar' | '30m' | 'base'; tileZoom: number; baseUrl: string } | null> {
  const candidates = activeTerrainArchives.filter(
    (opts) =>
      z >= opts.minZoom &&
      tileIntersectsBounds(z, x, y, opts.bounds) &&
      ((opts.layerKind !== 'terrain-uhd' && opts.minZoom < 16) ||
        opts.uhdCoverageBoxes.length === 0 ||
        tileIntersectsTerrainUhd(opts, z, x, y)),
  );
  const hasBathy = activeMarineBathymetryArchives.some((b) => tileIntersectsBounds(z, x, y, b.bounds));

  if (candidates.length === 0 && !hasBathy) return null;

  const resolveLandTask = async (): Promise<{
    grid: Float32Array;
    tier: 'lidar' | '30m' | 'base';
    tileZoom: number;
    baseUrl: string;
  } | null> => {
    if (candidates.length === 0) return null;
    if (candidates.length === 1) {
      const opts = candidates[0];
      const res = await resolveElevationGrid(opts, z, x, y, compareTier, signal);
      if (!res) return null;
      return {
        grid: maskGridToBounds(res.grid, z, x, y, opts.bounds),
        tier: res.tier,
        tileZoom: res.tileZoom,
        baseUrl: opts.baseUrl,
      };
    }

    const settled = await Promise.all(
      candidates.map(async (opts) => {
        const res = await resolveElevationGrid(opts, z, x, y, compareTier, signal);
        if (!res) return null;
        return {
          grid: maskGridToBounds(res.grid, z, x, y, opts.bounds),
          tier: res.tier,
          tileZoom: res.tileZoom,
          baseUrl: opts.baseUrl,
          bounds: opts.bounds,
        };
      }),
    );

    const valid = settled.filter(
      (
        item,
      ): item is {
        grid: Float32Array;
        tier: 'lidar' | '30m' | 'base';
        tileZoom: number;
        baseUrl: string;
        bounds: [number, number, number, number];
      } => item !== null,
    );
    if (valid.length === 0) return null;
    if (valid.length === 1) return valid[0];

    // Sort ascending by tileZoom (tie-breaking by larger bbox area first) so higher-zoom
    // regional DEMs always overwrite lower-resolution basemap DEMs during merge.
    valid.sort((a, b) => {
      if (a.tileZoom !== b.tileZoom) return a.tileZoom - b.tileZoom;
      return bboxArea(b.bounds) - bboxArea(a.bounds);
    });

    const merged = new Float32Array(65536);
    merged.fill(-10000);
    let bestTier = valid[0].tier;
    let bestZoom = valid[0].tileZoom;
    for (const item of valid) {
      if (item.tileZoom >= bestZoom) {
        bestZoom = item.tileZoom;
        bestTier = item.tier;
      }
      const g = item.grid;
      for (let i = 0; i < 65536; i++) {
        if (!isNodata(g[i])) {
          merged[i] = g[i];
        }
      }
    }
    return {
      grid: merged,
      tier: bestTier,
      tileZoom: bestZoom,
      baseUrl: valid.map((v) => v.baseUrl).join(','),
    };
  };

  // Run land DEM resolution and marine bathymetry concurrently, awaiting bathy first so
  // 100% submerged offshore tiles skip waiting on land multi-zoom 404 walks.
  const landPromise = resolveLandTask().catch(() => null);
  const bathyPromise = hasBathy ? resolveComposedMarineBathyGrid(z, x, y, signal) : Promise.resolve(null);

  const bathyRes = await bathyPromise;
  if (bathyRes) {
    const bathyGrid = bathyRes.grid;
    let allDeepWater = true;
    for (let i = 0; i < 65536; i++) {
      const bv = bathyGrid[i];
      if (isNodata(bv) || bv >= -0.5) {
        allDeepWater = false;
        break;
      }
    }
    if (allDeepWater || candidates.length === 0) {
      return {
        grid: bathyGrid,
        tier: 'base',
        tileZoom: bathyRes.tileZoom,
        baseUrl: bathyRes.baseUrl,
      };
    }

    const landResult = await landPromise;
    if (!landResult) {
      return {
        grid: bathyGrid,
        tier: 'base',
        tileZoom: bathyRes.tileZoom,
        baseUrl: bathyRes.baseUrl,
      };
    }

    // Pixel-by-pixel fusion: land DEM (> 0.1m) + underwater bathymetry (<= 0.1m)
    const landGrid = landResult.grid;
    const fused = new Float32Array(65536);
    fused.fill(-10000);
    for (let i = 0; i < 65536; i++) {
      const lVal = landGrid[i];
      const bVal = bathyGrid[i];
      const hasL = !isNodata(lVal);
      const hasB = !isNodata(bVal);
      if (hasL && lVal > 0.1) {
        fused[i] = lVal;
      } else if (hasB && bVal <= 0.1) {
        fused[i] = bVal;
      } else if (hasL) {
        fused[i] = lVal;
      } else if (hasB) {
        fused[i] = bVal;
      }
    }
    return {
      grid: fused,
      tier: landResult.tier,
      tileZoom: Math.max(landResult.tileZoom, bathyRes.tileZoom),
      baseUrl: `${landResult.baseUrl},${bathyRes.baseUrl}`,
    };
  }

  return landPromise;
}

function sampleColor(
  stops: ReadonlyArray<readonly [number, readonly [number, number, number]]>,
  t: number,
): [number, number, number] {
  if (t <= 0) return [stops[0][1][0], stops[0][1][1], stops[0][1][2]];
  if (t >= 1) {
    const last = stops[stops.length - 1][1];
    return [last[0], last[1], last[2]];
  }
  for (let i = 0; i < stops.length - 1; i++) {
    const [t0, c0] = stops[i];
    const [t1, c1] = stops[i + 1];
    if (t >= t0 && t <= t1) {
      const f = (t - t0) / (t1 - t0);
      return [
        c0[0] + (c1[0] - c0[0]) * f,
        c0[1] + (c1[1] - c0[1]) * f,
        c0[2] + (c1[2] - c0[2]) * f,
      ];
    }
  }
  return [stops[0][1][0], stops[0][1][1], stops[0][1][2]];
}

function slopePassabilityColor(slopeDeg: number): [number, number, number] {
  if (slopeDeg < 5) {
    // <5°: camp bench green
    return [52, 168, 83];
  }
  if (slopeDeg < 15) {
    // 5–15°: overland sage / tan
    const f = (slopeDeg - 5) / 10;
    return [148 + 56 * f, 184 + 8 * f, 108 + 18 * f];
  }
  if (slopeDeg < 27) {
    // 15–27°: steep hike amber
    const f = (slopeDeg - 15) / 12;
    return [234 + 10 * f, 188 - 20 * f, 62 - 14 * f];
  }
  if (slopeDeg < 45) {
    // 27–45°: avalanche / scramble coral
    const f = (slopeDeg - 27) / 18;
    return [240 - 12 * f, 118 - 34 * f, 58 + 8 * f];
  }
  // >45°: vertical cliff crimson
  return [188, 24, 48];
}

function sunVector(azDeg: number, elDeg: number): [number, number, number] {
  const az = (azDeg * Math.PI) / 180;
  const el = (elDeg * Math.PI) / 180;
  const cosEl = Math.cos(el);
  return [Math.sin(az) * cosEl, Math.cos(az) * cosEl, Math.sin(el)];
}

async function encodeImageDataPng(img: ImageData): Promise<ArrayBuffer> {
  if (typeof OffscreenCanvas !== 'undefined') {
    try {
      const cv = new OffscreenCanvas(img.width, img.height);
      const ctx = cv.getContext('2d');
      if (ctx && typeof cv.convertToBlob === 'function') {
        ctx.putImageData(img, 0, 0);
        const blob = await cv.convertToBlob({ type: 'image/png' });
        return await blob.arrayBuffer();
      }
    } catch {
      // Fall back to DOM canvas on WKWebView / older browsers
    }
  }
  const cv = document.createElement('canvas');
  cv.width = img.width;
  cv.height = img.height;
  const ctx = cv.getContext('2d')!;
  ctx.putImageData(img, 0, 0);
  const blob = await new Promise<Blob>((resolve, reject) =>
    cv.toBlob((b) => (b ? resolve(b) : reject(new Error('canvas toBlob failed'))), 'image/png'),
  );
  return await blob.arrayBuffer();
}

function emptyPng(): Promise<ArrayBuffer> {
  if (!emptyPngPromise) {
    emptyPngPromise = encodeImageDataPng(new ImageData(1, 1));
  }
  return emptyPngPromise;
}

async function encodeElevationTerrainRgbPng(
  elev: Float32Array,
  bathyScale = 1.0,
  encoding: TerrainEncodingId = demTerrainEncoding,
): Promise<ArrayBuffer> {
  const img = new ImageData(256, 256);
  const out = img.data;
  const isV2 = encoding === 'rgba-cm-v2';
  for (let i = 0, p = 0; i < 65536; i++, p += 4) {
    const e = elev[i];
    let clamped = isNodata(e) ? 0.0 : e;
    if (clamped < 0 && bathyScale !== 1.0) {
      clamped = Math.max(-9500, clamped * bathyScale);
    }
    const raw = isV2
      ? Math.max(0, Math.min(16777215, Math.round((clamped + 12000) * 100)))
      : Math.max(0, Math.min(16777215, Math.round((clamped + 10000) * 10)));
    out[p] = (raw >> 16) & 255;
    out[p + 1] = (raw >> 8) & 255;
    out[p + 2] = raw & 255;
    out[p + 3] = 255;
  }
  return encodeImageDataPng(img);
}

function flatZeroDemPng(): Promise<ArrayBuffer> {
  if (!flatZeroDemPngPromise) {
    flatZeroDemPngPromise = encodeElevationTerrainRgbPng(new Float32Array(65536));
  }
  return flatZeroDemPngPromise;
}

function getOrComputeHorizonGrid(
  cacheScope: string,
  tier: 'lidar' | '30m' | 'base',
  z: number,
  x: number,
  y: number,
  elev: Float32Array,
  azDeg: number,
  metersPerPx: number,
): Float32Array {
  const azBucket = ((Math.round(azDeg) % 360) + 360) % 360;
  const hKey = `${cacheScope}|${tier}:${z}/${x}/${y}:${azBucket}`;
  const cached = horizonCache.get(hKey);
  if (cached) {
    horizonCache.delete(hKey);
    horizonCache.set(hKey, cached);
    return cached;
  }

  const out = new Float32Array(256 * 256);
  const azRad = (azBucket * Math.PI) / 180;
  const dirCol = Math.sin(azRad);
  const dirRow = -Math.cos(azRad);
  const maxDistM = 3500;
  const steps = 20;
  const stepM = Math.max(metersPerPx * 1.5, maxDistM / steps);
  const stepPx = stepM / metersPerPx;
  const n = 1 << z;

  const sampleCachedElev = (gx: number, gy: number): number | null => {
    const tdx = Math.floor(gx / 256);
    const tdy = Math.floor(gy / 256);
    const lx = gx - tdx * 256;
    const ly = gy - tdy * 256;
    if (tdx === 0 && tdy === 0) {
      return elev[ly * 256 + lx];
    }
    const nx = x + tdx;
    const ny = y + tdy;
    if (nx < 0 || ny < 0 || nx >= n || ny >= n) return null;
    const neighbor =
      elevCache.get(`${cacheScope}|${tier}:${z}/${nx}/${ny}`) ??
      elevCache.get(`${cacheScope}|base:${z}/${nx}/${ny}`);
    return neighbor ? neighbor[ly * 256 + lx] : null;
  };

  for (let r = 0; r < 256; r++) {
    const rowOff = r * 256;
    for (let c = 0; c < 256; c++) {
      const e0 = elev[rowOff + c];
      if (isNodata(e0)) {
        out[rowOff + c] = 0;
        continue;
      }
      let maxSlope = 0;
      for (let s = 1; s <= steps; s++) {
        const distPx = s * stepPx;
        const gx = Math.round(c + dirCol * distPx);
        const gy = Math.round(r + dirRow * distPx);
        const es = sampleCachedElev(gx, gy);
        if (es === null) break;
        if (isNodata(es)) continue;
        const slope = (es - e0) / (s * stepM);
        if (slope > maxSlope) maxSlope = slope;
      }
      out[rowOff + c] = maxSlope;
    }
  }

  if (!gpuReliefMode) {
    horizonCache.set(hKey, out);
    if (horizonCache.size > MAX_HORIZON_CACHE) {
      const oldest = horizonCache.keys().next().value;
      if (oldest !== undefined) horizonCache.delete(oldest);
    }
  }
  return out;
}

export async function renderStyledReliefTilePng(
  z: number,
  x: number,
  y: number,
  params: TerrainReliefParams,
  signal?: AbortSignal,
): Promise<ArrayBuffer | null> {
  if (activeTerrainArchives.length === 0 && activeMarineBathymetryArchives.length === 0) return null;

  const resolved = params.waterOnly && activeMarineBathymetryArchives.length > 0
    ? await resolveComposedMarineBathyGrid(z, x, y, signal).then((r) =>
        r ? { grid: r.grid, tier: 'base' as const, tileZoom: r.tileZoom, baseUrl: r.baseUrl } : null,
      )
    : await resolveComposedElevationGrid(z, x, y, params.compareTier, signal);
  if (!resolved) return null;

  const marinePreset = getMarineReliefPreset(params.marinePreset);
  const resolvedPalette = params.marinePalette ?? marinePreset.palette;
  let marineStops: ReadonlyArray<readonly [number, readonly [number, number, number]]> =
    MARINE_RELIEF_PALETTES[resolvedPalette] ?? MARINE_RELIEF_PALETTES.spectrum;
  if (resolvedPalette === 'custom' && params.marineCustomColors) {
    const c0 = parseHexRgb(params.marineCustomColors[0]);
    const c1 = parseHexRgb(params.marineCustomColors[1]);
    const c2 = parseHexRgb(params.marineCustomColors[2]);
    if (c0 && c1 && c2) {
      marineStops = [
        [0.0, c0],
        [0.5, c1],
        [1.0, c2],
      ];
    }
  }
  const marineMinD = params.marineMinDepthM ?? marinePreset.minDepthM;
  const marineMaxD = Math.max(marineMinD + 1, params.marineMaxDepthM ?? marinePreset.maxDepthM);
  const marineDepthSpan = marineMaxD - marineMinD;
  const marineEx = Math.max(1, params.marineExag ?? marinePreset.exaggeration);
  const marineAz = params.marineSunAzimuthDeg ?? marinePreset.sunAzimuthDeg;
  const marineEl = params.marineSunElevationDeg ?? marinePreset.sunElevationDeg;
  const marineMd = params.marineMultiDir ?? marinePreset.multiDir;
  const marineSlopeHi = params.marineSlopeHighlight ?? Boolean(marinePreset.slopeHighlight);
  const marineSlopeStr = Math.max(0.1, Math.min(2.0, params.marineSlopeStrength ?? marinePreset.slopeStrength ?? 0.75));
  const [msx1, msy1, msz1] = sunVector(marineAz, marineEl);
  const [msx2, msy2, msz2] = sunVector(
    (marineAz + 65) % 360,
    Math.min(75, marineEl + 18),
  );
  const isCopperSlope = resolvedPalette === 'copper_slope';
  const ridgeR = isCopperSlope ? 150 : 255;
  const ridgeG = isCopperSlope ? 248 : 232;
  const ridgeB = isCopperSlope ? 255 : 140;

  const elev = resolved.grid;
  const n = 1 << z;
  const latRad = Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 0.5)) / n)));
  const metersPerPx = (156543.03392 * Math.cos(latRad)) / n;

  const useCastShadows = params.castShadows ?? castShadowsEnabled;
  const themeMode = params.themeMode ?? reliefThemeMode;
  const horizonGrid = useCastShadows
    ? getOrComputeHorizonGrid(
        resolved.baseUrl,
        resolved.tier,
        z,
        x,
        y,
        elev,
        params.sunAzimuthDeg,
        metersPerPx,
      )
    : null;
  const sunSlope = Math.tan((Math.max(-85, Math.min(85, params.sunElevationDeg)) * Math.PI) / 180);

  const [sx1, sy1, sz1] = sunVector(params.sunAzimuthDeg, params.sunElevationDeg);
  const [sx2, sy2, sz2] = sunVector(
    (params.sunAzimuthDeg + 65) % 360,
    Math.min(78, params.sunElevationDeg + 18),
  );

  const img = new ImageData(256, 256);
  const out = img.data;
  const invDenom = 1 / (8 * metersPerPx);
  const ex = Math.max(0.5, params.exaggeration);
  const minBand = params.minElevM;
  const maxBand = Math.max(minBand + 10, params.maxElevM);
  const bandSpan = maxBand - minBand;

  // Coastal-to-alpine hypsometric span (0..3500m) for natural lowlands & vivid mountains
  const topoMin = 0;
  const topoMax = 3500;
  const topoSpan = topoMax - topoMin;

  for (let r = 0; r < 256; r++) {
    const rm = Math.max(0, r - 1) * 256;
    const r0 = r * 256;
    const rp = Math.min(255, r + 1) * 256;
    for (let c = 0; c < 256; c++) {
      const idx = r0 + c;
      const e = elev[idx];
      const p = idx * 4;
      if (isNodata(e)) {
        out[p + 3] = 0;
        continue;
      }
      if (params.landOnly && !params.waterOnly && e < -0.05) {
        out[p + 3] = 0;
        continue;
      }

      const cm = Math.max(0, c - 1);
      const cp = Math.min(255, c + 1);
      const g = (off: number): number => {
        const v = elev[off];
        return isNodata(v) ? e : v;
      };

      const tl = g(rm + cm);
      const tc = g(rm + c);
      const tr = g(rm + cp);
      const ml = g(r0 + cm);
      const mr = g(r0 + cp);
      const bl = g(rp + cm);
      const bc = g(rp + c);
      const br = g(rp + cp);

      const dzdxRaw = (tr + 2 * mr + br - (tl + 2 * ml + bl)) * invDenom;
      const dzdyRaw = (tl + 2 * tc + tr - (bl + 2 * bc + br)) * invDenom;

      const dzdx = dzdxRaw * ex;
      const dzdy = dzdyRaw * ex;

      const nx = -dzdx;
      const ny = -dzdy;
      const nz = 1.0;
      const invLen = 1.0 / Math.sqrt(nx * nx + ny * ny + nz * nz);
      const unx = nx * invLen;
      const uny = ny * invLen;
      const unz = nz * invLen;

      const dot1 = Math.max(0, unx * sx1 + uny * sy1 + unz * sz1);
      const dot2 = params.multiDir ? Math.max(0, unx * sx2 + uny * sy2 + unz * sz2) : 0;
      let shade = params.multiDir
        ? 0.12 + 0.88 * dot1 + 0.15 * dot2
        : 0.1 + 0.96 * dot1;
      if (z >= 16) {
        const avgN = (tl + tc + tr + ml + mr + bl + bc + br) * 0.125;
        const micro = Math.max(-1, Math.min(1, (e - avgN) / Math.max(0.28, metersPerPx * 0.42)));
        shade = Math.max(0.08, Math.min(1.24, shade + micro * 0.14));
      }
      if (horizonGrid) {
        if (params.sunElevationDeg <= 0) {
          shade *= 0.35;
        } else {
          const hSlope = horizonGrid[idx];
          if (hSlope > sunSlope) {
            const shadowAtten = Math.max(0.35, 1.0 - Math.min(1.0, (hSlope - sunSlope) * 12) * 0.65);
            shade *= shadowAtten;
          }
        }
      }
      const slopeMag = 1.0 - unz;

      let cr = 128;
      let cg = 128;
      let cb = 128;

      const shadeMarinePixel = (
        depthElevM: number,
        tlV: number, tcV: number, trV: number,
        mlV: number, mrV: number,
        blV: number, bcV: number, brV: number,
        dxRaw: number, dyRaw: number,
      ): [number, number, number] => {
        const bdx = dxRaw * marineEx;
        const bdy = dyRaw * marineEx;
        const bnx = -bdx;
        const bny = -bdy;
        const binv = 1.0 / Math.sqrt(bnx * bnx + bny * bny + 1.0);
        const bunx = bnx * binv;
        const buny = bny * binv;
        const bunz = binv;
        const bdot1 = Math.max(0, bunx * msx1 + buny * msy1 + bunz * msz1);
        const bdot2 = marineMd
          ? Math.max(0, bunx * msx2 + buny * msy2 + bunz * msz2)
          : 0;
        const bShade = marineMd
          ? 0.14 + 0.86 * bdot1 + 0.14 * bdot2
          : 0.14 + 0.96 * bdot1;
        const bSlopeMag = 1.0 - bunz;
        const contrast = Math.min(1.26, Math.max(0.24, bShade - bSlopeMag * 0.1));
        const depthM = -depthElevM;
        const tD = Math.max(0, Math.min(1, (depthM - marineMinD) / marineDepthSpan));
        const [mcR, mcG, mcB] = sampleColor(marineStops, tD);
        let fr = mcR * contrast;
        let fg = mcG * contrast;
        let fb = mcB * contrast;
        if (marineSlopeHi) {
          const rawGrad = Math.hypot(dxRaw, dyRaw);
          const slopeDeg = Math.atan(rawGrad) * (180 / Math.PI);
          const avgNbr = (tlV + tcV + trV + mlV + mrV + blV + bcV + brV) * 0.125;
          const bpiM = Math.abs(depthElevM - avgNbr);
          const slopeScore = Math.max(0, Math.min(1, (slopeDeg - 2.0) / 14.0));
          const ledgeScore = Math.max(0, Math.min(1, bpiM / Math.max(0.35, metersPerPx * 0.08)));
          const featureBoost = Math.min(1, Math.max(slopeScore, ledgeScore * 0.85) * marineSlopeStr);
          const flatDim = 0.84 + 0.16 * Math.min(1, featureBoost * 2.5);
          const ridgeMix = featureBoost * (0.45 + 0.55 * bdot1);
          const shadowCut = 1 - featureBoost * (1 - bdot1) * 0.18;
          fr = (fr * flatDim * shadowCut) * (1 - ridgeMix * 0.65) + ridgeR * (ridgeMix * 0.65);
          fg = (fg * flatDim * shadowCut) * (1 - ridgeMix * 0.65) + ridgeG * (ridgeMix * 0.65);
          fb = (fb * flatDim * shadowCut) * (1 - ridgeMix * 0.65) + ridgeB * (ridgeMix * 0.65);
        }
        return [fr, fg, fb];
      };

      if (params.waterOnly) {
        if (e >= -0.05) {
          out[p + 3] = 0;
          continue;
        }
        [cr, cg, cb] = shadeMarinePixel(e, tl, tc, tr, ml, mr, bl, bc, br, dzdxRaw, dzdyRaw);
        const alpha = e <= -0.5 ? 255 : Math.round(((-0.05 - e) / 0.45) * 255);
        if (themeMode === 'dim-night') {
          const lum = 0.299 * cr + 0.587 * cg + 0.114 * cb;
          cr = (cr * 0.48 + lum * 0.28) * 0.46;
          cg = (cg * 0.52 + lum * 0.30) * 0.50;
          cb = (cb * 0.60 + lum * 0.34) * 0.58;
        } else if (themeMode === 'red-light') {
          const t = Math.max(0, Math.min(1, (0.299 * cr + 0.587 * cg + 0.114 * cb) / 255));
          cr = 153 * t;
          cg = 27 * t;
          cb = 27 * t;
        }
        out[p] = Math.min(255, Math.max(0, Math.round(cr)));
        out[p + 1] = Math.min(255, Math.max(0, Math.round(cg)));
        out[p + 2] = Math.min(255, Math.max(0, Math.round(cb)));
        out[p + 3] = alpha;
        continue;
      }

      if (params.mode === 'topo_sun') {
        const rawSlope = Math.hypot(dzdxRaw, dzdyRaw);
        const hasMarineBathy = activeMarineBathymetryArchives.length > 0;
        if (!hasMarineBathy && e <= 0.05 && rawSlope < 0.004) {
          // Flat sea-level water on land-only DEMs: leave transparent so ocean/bay & satellite water shine through
          out[p + 3] = 0;
          continue;
        }
        const isUnderwater = hasMarineBathy ? e < -0.05 : e < -0.15;
        if (isUnderwater) {
          if (hasMarineBathy) {
            [cr, cg, cb] = shadeMarinePixel(e, tl, tc, tr, ml, mr, bl, bc, br, dzdxRaw, dzdyRaw);
          } else {
            const bEx = Math.max(ex, 4.0);
            const bnx = -dzdxRaw * bEx;
            const bny = -dzdyRaw * bEx;
            const binv = 1.0 / Math.sqrt(bnx * bnx + bny * bny + 1.0);
            const bdot1 = Math.max(0, bnx * binv * sx1 + bny * binv * sy1 + binv * sz1);
            const bdot2 = params.multiDir ? Math.max(0, bnx * binv * sx2 + bny * binv * sy2 + binv * sz2) : 0;
            const bShade = params.multiDir
              ? 0.22 + 0.85 * bdot1 + 0.20 * bdot2
              : 0.20 + 0.94 * bdot1;
            const [br, bg, bb] = sampleBathymetryColor(e);
            const contrast = Math.min(1.32, Math.max(0.32, bShade));
            cr = br * contrast;
            cg = bg * contrast;
            cb = bb * contrast;
          }
        } else {
          const t = Math.max(0, Math.min(1, (e - topoMin) / topoSpan));
          const [pr, pg, pb] = sampleColor(TOPO_STOPS, t);
          const contrast = Math.min(1.28, Math.max(0.2, shade - slopeMag * 0.08));
          cr = pr * contrast;
          cg = pg * contrast;
          cb = pb * contrast;
        }
      } else if (params.mode === 'topo_paper') {
        const raw = Math.max(0, Math.min(1.15, shade - slopeMag * 0.06));
        const soft = 0.72 + (raw - 0.55) * 0.44;
        const clampedSoft = Math.max(0.56, Math.min(1.06, soft));
        const elevLift = Math.max(0, Math.min(1, (e - 0) / 3600)) * 8;
        cr = (242 + elevLift * 0.6) * clampedSoft;
        cg = (238 + elevLift * 0.5) * clampedSoft;
        cb = (226 + elevLift * 0.9) * clampedSoft;
      } else if (params.mode === 'slope_grade') {
        const rawSlope = Math.hypot(dzdxRaw, dzdyRaw);
        if (params.landOnly && e <= 0.05 && rawSlope < 0.004) {
          out[p + 3] = 0;
          continue;
        }
        const slopeDeg = Math.atan(rawSlope) * (180 / Math.PI);
        const [sr, sg, sb] = slopePassabilityColor(slopeDeg);
        const mod = Math.min(1.15, 0.7 + 0.36 * shade);
        cr = sr * mod;
        cg = sg * mod;
        cb = sb * mod;
      } else if (params.mode === 'elev_band') {
        if (params.landOnly && e <= 0.05 && Math.hypot(dzdxRaw, dzdyRaw) < 0.004) {
          out[p + 3] = 0;
          continue;
        }
        const mod = Math.min(1.2, Math.max(0.28, 0.34 + 0.78 * shade));
        if (e >= minBand && e <= maxBand) {
          const t = (e - minBand) / bandSpan;
          const [brCol, bgCol, bbCol] = sampleColor(ELEV_BAND_STOPS, t);
          cr = brCol * mod;
          cg = bgCol * mod;
          cb = bbCol * mod;
        } else {
          const dim = 74 * mod;
          cr = dim * 0.92;
          cg = dim * 0.96;
          cb = dim * 1.05;
        }
      } else {
        // lidar_mono: high-contrast bare-earth grayscale hillshade
        const raw = Math.min(1.18, Math.max(0.05, shade - slopeMag * 0.14));
        const boosted = Math.max(0, Math.min(1, 0.5 + (raw - 0.52) * 1.25));
        const v = 18 + boosted * 230;
        cr = v;
        cg = v * 1.01;
        cb = v * 1.02;
      }

      if (themeMode === 'dim-night') {
        const lum = 0.299 * cr + 0.587 * cg + 0.114 * cb;
        cr = (cr * 0.48 + lum * 0.28) * 0.46;
        cg = (cg * 0.52 + lum * 0.30) * 0.50;
        cb = (cb * 0.60 + lum * 0.34) * 0.58;
      } else if (themeMode === 'red-light') {
        const t = Math.max(0, Math.min(1, (0.299 * cr + 0.587 * cg + 0.114 * cb) / 255));
        cr = 153 * t;
        cg = 27 * t;
        cb = 27 * t;
      }

      out[p] = Math.min(255, Math.max(0, Math.round(cr)));
      out[p + 1] = Math.min(255, Math.max(0, Math.round(cg)));
      out[p + 2] = Math.min(255, Math.max(0, Math.round(cb)));
      out[p + 3] = 255;
    }
  }

  return encodeImageDataPng(img);
}

function lonLatToTilePixel(
  lon: number,
  lat: number,
  z: number,
): { x: number; y: number; px: number; py: number } {
  const clampedLat = Math.max(-85.0511, Math.min(85.0511, lat));
  const n = 1 << z;
  const xf = ((lon + 180) / 360) * n;
  const latRad = (clampedLat * Math.PI) / 180;
  const yf = ((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n;

  const x = Math.max(0, Math.min(n - 1, Math.floor(xf)));
  const y = Math.max(0, Math.min(n - 1, Math.floor(yf)));
  const px = Math.max(0, Math.min(255.999, (xf - x) * 256));
  const py = Math.max(0, Math.min(255.999, (yf - y) * 256));
  return { x, y, px, py };
}

function sampleGridBilinearAndSlope(
  grid: Float32Array,
  px: number,
  py: number,
  z: number,
  latDeg: number,
): { elevM: number | null; slopeDeg: number | null } {
  const x0 = Math.max(0, Math.min(254, Math.floor(px)));
  const y0 = Math.max(0, Math.min(254, Math.floor(py)));
  const wx = Math.max(0, Math.min(1, px - x0));
  const wy = Math.max(0, Math.min(1, py - y0));

  const v00 = grid[y0 * 256 + x0];
  const v10 = grid[y0 * 256 + x0 + 1];
  const v01 = grid[(y0 + 1) * 256 + x0];
  const v11 = grid[(y0 + 1) * 256 + x0 + 1];

  if (isNodata(v00) || isNodata(v10) || isNodata(v01) || isNodata(v11)) {
    const c = grid[Math.round(py) * 256 + Math.round(px)];
    return { elevM: isNodata(c) ? null : c, slopeDeg: null };
  }

  const elevM = (v00 * (1 - wx) + v10 * wx) * (1 - wy) + (v01 * (1 - wx) + v11 * wx) * wy;

  const metersPerPx = (156543.03392 * Math.cos((latDeg * Math.PI) / 180)) / (1 << z);
  const r = Math.min(254, Math.max(1, Math.round(py)));
  const c = Math.min(254, Math.max(1, Math.round(px)));
  const g = (row: number, col: number): number => {
    const val = grid[row * 256 + col];
    return isNodata(val) ? elevM : val;
  };
  const dzdx = (g(r - 1, c + 1) + 2 * g(r, c + 1) + g(r + 1, c + 1) - (g(r - 1, c - 1) + 2 * g(r, c - 1) + g(r + 1, c - 1))) / (8 * metersPerPx);
  const dzdy = (g(r - 1, c - 1) + 2 * g(r - 1, c) + g(r - 1, c + 1) - (g(r + 1, c - 1) + 2 * g(r + 1, c) + g(r + 1, c + 1))) / (8 * metersPerPx);
  const slopeDeg = Math.atan(Math.hypot(dzdx, dzdy)) * (180 / Math.PI);

  return { elevM, slopeDeg };
}

function getMatchingArchivesForCoord(lon: number, lat: number): ResolvedProtocolOpts[] {
  const matched: Array<{ arch: ResolvedProtocolOpts; maxZ: number; area: number }> = [];
  for (const arch of activeTerrainArchives) {
    const [w, s, e, n] = arch.bounds;
    if (lon < w || lon > e || lat < s || lat > n) continue;
    const insideUhd = pointInTerrainUhd(arch, lon, lat);
    if ((arch.layerKind === 'terrain-uhd' || arch.minZoom >= 16) && arch.uhdCoverageBoxes.length > 0 && !insideUhd) {
      continue;
    }
    const effLidarZ = insideUhd ? Math.max(arch.lidarMaxZoom, arch.uhdLidarMaxZoom) : arch.lidarMaxZoom;
    const maxZ = Math.max(effLidarZ, arch.baseMaxZoom);
    matched.push({ arch, maxZ, area: bboxArea(arch.bounds) });
  }
  matched.sort((a, b) => {
    if (a.maxZ !== b.maxZ) return b.maxZ - a.maxZ;
    return a.area - b.area;
  });
  if (matched.length > 0) return matched.map((m) => m.arch);
  return currentOpts ? [currentOpts] : [];
}

function pickArchiveForCoord(lon: number, lat: number): ResolvedProtocolOpts | null {
  return getMatchingArchivesForCoord(lon, lat)[0] ?? null;
}

export function sampleElevationSync(
  lon: number,
  lat: number,
  compareTier: CompareTier = '1m',
): { elevM: number | null; slopeDeg: number | null } {
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
    return { elevM: null, slopeDeg: null };
  }

  let landRes: { elevM: number | null; slopeDeg: number | null } = { elevM: null, slopeDeg: null };
  const archives = getMatchingArchivesForCoord(lon, lat);
  const kind: 'lidar' | '30m' = compareTier === '30m' ? '30m' : 'lidar';
  for (const opts of archives) {
    const insideUhd = pointInTerrainUhd(opts, lon, lat);
    const maxLidarZ = insideUhd ? Math.max(opts.lidarMaxZoom, opts.uhdLidarMaxZoom) : opts.lidarMaxZoom;
    for (let pz = maxLidarZ; pz >= opts.lidarMinZoom; pz--) {
      if (pz > opts.lidarMaxZoom && !insideUhd) continue;
      const { x, y, px, py } = lonLatToTilePixel(lon, lat, pz);
      const cached = elevCache.get(`${opts.baseUrl}|${kind}:${pz}/${x}/${y}`);
      if (cached) {
        landRes = sampleGridBilinearAndSlope(cached, px, py, pz, lat);
        break;
      }
    }
    if (landRes.elevM !== null) break;
  }
  if (landRes.elevM === null) {
    for (const opts of archives) {
      if (opts.baseMaxZoom < opts.minZoom) continue;
      for (let pz = opts.baseMaxZoom; pz >= opts.minZoom; pz--) {
        const { x, y, px, py } = lonLatToTilePixel(lon, lat, pz);
        const cached = elevCache.get(`${opts.baseUrl}|base:${pz}/${x}/${y}`);
        if (cached) {
          landRes = sampleGridBilinearAndSlope(cached, px, py, pz, lat);
          break;
        }
      }
      if (landRes.elevM !== null) break;
    }
  }

  if (landRes.elevM !== null && landRes.elevM > 0.1) {
    return landRes;
  }

  for (const bathy of activeMarineBathymetryArchives) {
    const [w, s, e, n] = bathy.bounds;
    if (lon < w || lon > e || lat < s || lat > n) continue;
    for (let pz = bathy.s102MaxZoom; pz >= bathy.s102MinZoom; pz--) {
      const { x, y, px, py } = lonLatToTilePixel(lon, lat, pz);
      const cached = elevCache.get(`${bathy.baseUrl}|s102:${pz}/${x}/${y}`);
      if (cached) {
        const bRes = sampleGridBilinearAndSlope(cached, px, py, pz, lat);
        if (bRes.elevM !== null && (landRes.elevM === null || bRes.elevM <= 0.1)) return bRes;
      }
    }
    if (bathy.terrainUrl) {
      for (let pz = bathy.maxZoom; pz >= bathy.minZoom; pz--) {
        const { x, y, px, py } = lonLatToTilePixel(lon, lat, pz);
        const cached = elevCache.get(`${bathy.baseUrl}|bathy:${pz}/${x}/${y}`);
        if (cached) {
          const bRes = sampleGridBilinearAndSlope(cached, px, py, pz, lat);
          if (bRes.elevM !== null && (landRes.elevM === null || bRes.elevM <= 0.1)) return bRes;
        }
      }
    }
  }

  return landRes;
}

export async function sampleElevationAndSlope(
  lon: number,
  lat: number,
  compareTier: CompareTier = '1m',
  preferredZoom = 14,
): Promise<ElevationSample> {
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
    return { elevM: null, slopeDeg: null, tier: 'none', tileZoom: 0 };
  }
  const archives = getMatchingArchivesForCoord(lon, lat);
  if (archives.length === 0) {
    return { elevM: null, slopeDeg: null, tier: 'none', tileZoom: 0 };
  }

  const clampedPref = Math.round(preferredZoom);
  const kind: 'lidar' | '30m' = compareTier === '30m' ? '30m' : 'lidar';

  for (const opts of archives) {
    const insideUhd = pointInTerrainUhd(opts, lon, lat);
    const lidarZCap = insideUhd ? Math.max(opts.lidarMaxZoom, opts.uhdLidarMaxZoom) : opts.lidarMaxZoom;
    const maxAvailZ = Math.max(lidarZCap, opts.baseMaxZoom);
    const targetZ = Math.max(opts.minZoom, Math.min(maxAvailZ, clampedPref));

    if (targetZ >= opts.lidarMinZoom && lidarZCap >= opts.lidarMinZoom) {
      const tpl = compareTier === '30m' ? opts.compare30mUrl : opts.lidarUrl;
      for (let pz = Math.min(targetZ, lidarZCap); pz >= opts.lidarMinZoom; pz--) {
        if (pz > opts.lidarMaxZoom && !insideUhd) continue;
        const { x, y, px, py } = lonLatToTilePixel(lon, lat, pz);
        const grid = await fetchElevTile(kind, tpl, opts, pz, x, y);
        if (grid) {
          const res = sampleGridBilinearAndSlope(grid, px, py, pz, lat);
          return { ...res, tier: kind, tileZoom: pz };
        }
      }
    }

    if (opts.baseMaxZoom >= opts.minZoom && opts.baseTerrainUrl) {
      for (let pz = Math.min(targetZ, opts.baseMaxZoom); pz >= opts.minZoom; pz--) {
        const { x, y, px, py } = lonLatToTilePixel(lon, lat, pz);
        const grid = await fetchElevTile('base', opts.baseTerrainUrl, opts, pz, x, y);
        if (grid) {
          const res = sampleGridBilinearAndSlope(grid, px, py, pz, lat);
          return { ...res, tier: 'base', tileZoom: pz };
        }
      }
    }
  }

  return { elevM: null, slopeDeg: null, tier: 'none', tileZoom: 0 };
}

export function getActiveTerrainBounds(): [number, number, number, number] | null {
  if (activeTerrainArchives.length === 0) {
    return currentOpts ? [...currentOpts.bounds] : null;
  }
  let minLon = Infinity;
  let minLat = Infinity;
  let maxLon = -Infinity;
  let maxLat = -Infinity;
  for (const arch of activeTerrainArchives) {
    const [w, s, e, n] = arch.bounds;
    if (w < minLon) minLon = w;
    if (s < minLat) minLat = s;
    if (e > maxLon) maxLon = e;
    if (n > maxLat) maxLat = n;
  }
  if (!Number.isFinite(minLon) || !Number.isFinite(minLat) || !Number.isFinite(maxLon) || !Number.isFinite(maxLat)) {
    return currentOpts ? [...currentOpts.bounds] : null;
  }
  return [minLon, minLat, maxLon, maxLat];
}

export async function collectElevationPatchForBounds(
  bounds: [number, number, number, number],
  compareTier: CompareTier = '1m',
  preferredZoom = 14,
  gridSize = 512,
): Promise<{
  grid: Float32Array;
  width: number;
  height: number;
  bounds: [number, number, number, number];
  tileZoom: number;
}> {
  const width = Math.max(64, Math.min(768, Math.round(gridSize)));
  const height = width;
  const out = new Float32Array(width * height);
  out.fill(-10000);

  const [minLon, minLat, maxLon, maxLat] = bounds;
  const intersecting = activeTerrainArchives.filter((arch) => {
    const [w, s, e, n] = arch.bounds;
    return e >= minLon && w <= maxLon && n >= minLat && s <= maxLat;
  });
  let candidates = intersecting;
  if (candidates.length === 0) {
    const fallback = pickArchiveForCoord((minLon + maxLon) / 2, (minLat + maxLat) / 2);
    if (fallback) {
      candidates = [fallback];
    }
  }
  if (candidates.length === 0) {
    return { grid: out, width, height, bounds, tileZoom: 0 };
  }

  candidates = [...candidates].sort((a, b) => {
    const aMaxZ = Math.max(a.uhdLidarMaxZoom, a.lidarMaxZoom, a.baseMaxZoom);
    const bMaxZ = Math.max(b.uhdLidarMaxZoom, b.lidarMaxZoom, b.baseMaxZoom);
    if (aMaxZ !== bMaxZ) return bMaxZ - aMaxZ;
    return bboxArea(a.bounds) - bboxArea(b.bounds);
  });

  const minCandZoom = Math.min(...candidates.map((c) => c.minZoom));
  const maxCandZoom = Math.max(
    ...candidates.map((c) => Math.max(c.uhdLidarMaxZoom, c.lidarMaxZoom, c.baseMaxZoom)),
  );
  const targetZ = Math.max(minCandZoom, Math.min(maxCandZoom, Math.round(preferredZoom)));
  const nw = lonLatToTilePixel(minLon, maxLat, targetZ);
  const se = lonLatToTilePixel(maxLon, minLat, targetZ);
  const xMin = Math.min(nw.x, se.x);
  const xMax = Math.max(nw.x, se.x);
  const yMin = Math.min(nw.y, se.y);
  const yMax = Math.max(nw.y, se.y);

  const tileGridMap = new Map<string, Float32Array | null>();
  const tasks: Array<Promise<void>> = [];
  let maxTileZoom = minCandZoom;

  for (let ty = yMin; ty <= yMax; ty++) {
    for (let tx = xMin; tx <= xMax; tx++) {
      const k = `${tx}/${ty}`;
      tasks.push(
        resolveComposedElevationGrid(targetZ, tx, ty, compareTier).then((res) => {
          tileGridMap.set(k, res ? res.grid : null);
          if (res && res.tileZoom > maxTileZoom) {
            maxTileZoom = res.tileZoom;
          }
        }),
      );
    }
  }
  await Promise.all(tasks);

  for (let r = 0; r < height; r++) {
    const v = height > 1 ? r / (height - 1) : 0;
    const lat = maxLat - v * (maxLat - minLat);
    const latRad = (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180;
    const n = 1 << targetZ;
    const yf = ((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n;
    const ty = Math.max(0, Math.min(n - 1, Math.floor(yf)));
    const py = Math.max(0, Math.min(255.999, (yf - ty) * 256));
    const y0 = Math.max(0, Math.min(254, Math.floor(py)));
    const wy = Math.max(0, Math.min(1, py - y0));

    for (let c = 0; c < width; c++) {
      const u = width > 1 ? c / (width - 1) : 0;
      const lon = minLon + u * (maxLon - minLon);
      const xf = ((lon + 180) / 360) * n;
      const tx = Math.max(0, Math.min(n - 1, Math.floor(xf)));
      const px = Math.max(0, Math.min(255.999, (xf - tx) * 256));
      const tileGrid = tileGridMap.get(`${tx}/${ty}`);
      if (!tileGrid) continue;

      const x0 = Math.max(0, Math.min(254, Math.floor(px)));
      const wx = Math.max(0, Math.min(1, px - x0));
      const v00 = tileGrid[y0 * 256 + x0];
      const v10 = tileGrid[y0 * 256 + x0 + 1];
      const v01 = tileGrid[(y0 + 1) * 256 + x0];
      const v11 = tileGrid[(y0 + 1) * 256 + x0 + 1];
      if (isNodata(v00) || isNodata(v10) || isNodata(v01) || isNodata(v11)) {
        const fallback = tileGrid[Math.round(py) * 256 + Math.round(px)];
        if (!isNodata(fallback)) {
          out[r * width + c] = fallback;
        }
      } else {
        out[r * width + c] =
          (v00 * (1 - wx) + v10 * wx) * (1 - wy) + (v01 * (1 - wx) + v11 * wx) * wy;
      }
    }
  }

  return {
    grid: out,
    width,
    height,
    bounds,
    tileZoom: maxTileZoom,
  };
}

function toResolvedOpts(opts: TerrainProtocolOpts): ResolvedProtocolOpts {
  const baseUrl = opts.baseUrl.endsWith('/') ? opts.baseUrl : `${opts.baseUrl}/`;
  const rawBoxes = opts.uhdCoverageBoxes ?? opts.uhdBoxes;
  const boxes = Array.isArray(rawBoxes)
    ? rawBoxes.filter(
        (b): b is [number, number, number, number] =>
          Array.isArray(b) && b.length === 4 && b.every((n) => Number.isFinite(n)),
      )
    : [];
  const uhdBounds = opts.uhdBounds ?? (boxes.length === 1 ? boxes[0] : null);
  return {
    baseUrl,
    bounds: opts.bounds,
    lidarUrl: opts.lidarUrl ?? 'tiles/terrain-lidar/{z}/{x}/{y}.webp',
    compare30mUrl: opts.compare30mUrl ?? 'tiles/terrain-30m-compare/{z}/{x}/{y}.webp',
    baseTerrainUrl: opts.baseTerrainUrl ?? 'tiles/terrain-base/{z}/{x}/{y}.webp',
    lidarMinZoom: opts.lidarMinZoom ?? 14,
    lidarMaxZoom: opts.lidarMaxZoom ?? 15,
    uhdBounds,
    uhdCoverageBoxes: boxes.length > 0 ? boxes : uhdBounds ? [uhdBounds] : [],
    uhdLidarMaxZoom: opts.uhdLidarMaxZoom ?? opts.lidarMaxZoom ?? 15,
    layerKind: opts.layerKind ?? 'terrain',
    baseMaxZoom: opts.baseMaxZoom ?? 13,
    minZoom: opts.minZoom ?? 8,
    marineBathymetry: opts.marineBathymetry ? toResolvedBathyOpts(opts.marineBathymetry) : null,
  };
}

function smoothElevationGrid3x3(src: Float32Array): Float32Array {
  const out = new Float32Array(src.length);
  for (let r = 0; r < 256; r++) {
    const rm = Math.max(0, r - 1) * 256;
    const r0 = r * 256;
    const rp = Math.min(255, r + 1) * 256;
    for (let c = 0; c < 256; c++) {
      const center = src[r0 + c];
      if (isNodata(center)) {
        out[r0 + c] = center;
        continue;
      }
      const cm = Math.max(0, c - 1);
      const cp = Math.min(255, c + 1);
      let sum = 0;
      let wsum = 0;
      const samples: Array<[number, number]> = [
        [src[rm + cm], 1],
        [src[rm + c], 2],
        [src[rm + cp], 1],
        [src[r0 + cm], 2],
        [center, 4],
        [src[r0 + cp], 2],
        [src[rp + cm], 1],
        [src[rp + c], 2],
        [src[rp + cp], 1],
      ];
      for (const [v, w] of samples) {
        if (!isNodata(v)) {
          sum += v * w;
          wsum += w;
        }
      }
      out[r0 + c] = wsum > 0 ? sum / wsum : center;
    }
  }
  return out;
}

export async function getComposedElevationGridForContour(
  z: number,
  x: number,
  y: number,
  compareTier: CompareTier = '1m',
  smoothLidar = true,
  signal?: AbortSignal,
): Promise<Float32Array | null> {
  if (activeTerrainArchives.length === 0) return null;
  const resolved = await resolveComposedElevationGrid(z, x, y, compareTier, signal);
  if (!resolved) return null;
  if (smoothLidar && z >= 14) {
    return smoothElevationGrid3x3(resolved.grid);
  }
  return resolved.grid;
}

export async function encodeElevationTileToTerrainRgbPng(grid: Float32Array): Promise<ArrayBuffer> {
  return encodeElevationTerrainRgbPng(grid);
}

export function registerTerrainArchives(
  archives: TerrainProtocolOpts[],
  marineBathymetry?: MarineBathymetryOpts | MarineBathymetryOpts[] | null,
): void {
  activeTerrainArchives = archives.map(toResolvedOpts);
  currentOpts = activeTerrainArchives[0] ?? null;
  const rawBathys =
    marineBathymetry !== undefined
      ? Array.isArray(marineBathymetry)
        ? marineBathymetry
        : marineBathymetry
          ? [marineBathymetry]
          : []
      : activeTerrainArchives.flatMap((a) => (a.marineBathymetry ? [a.marineBathymetry] : []));
  activeMarineBathymetryArchives = rawBathys
    .map((b) => toResolvedBathyOpts(b))
    .sort((a, b) => bathyPriority(b) - bathyPriority(a));

  if (!demRegistered) {
    demRegistered = true;
    maplibregl.addProtocol('terrazim-dem', async (req: maplibregl.RequestParameters, abortController: AbortController) => {
      if (activeTerrainArchives.length === 0 && activeMarineBathymetryArchives.length === 0) {
        return { data: await flatZeroDemPng() };
      }

      const u = new URL(req.url.replace(/^terrazim-dem:\/\//, 'http://terrazim-dem/'));
      const parts = u.pathname.split('/').filter(Boolean);
      const z = Number(parts[0]);
      const x = Number(parts[1]);
      const y = Number(parts[2]);
      if (![z, x, y].every(Number.isFinite)) {
        return { data: await flatZeroDemPng() };
      }

      const matching = activeTerrainArchives.filter((a) => tileIntersectsBounds(z, x, y, a.bounds));
      const bathyIntersects = activeMarineBathymetryArchives.some((b) =>
        tileIntersectsBounds(z, x, y, b.bounds),
      );
      if (matching.length === 0 && !bathyIntersects) {
        return { data: await flatZeroDemPng() };
      }

      const compareTier: CompareTier = u.searchParams.get('tier') === '30m' ? '30m' : '1m';
      if (
        !bathyIntersects &&
        matching.length === 1 &&
        tileContainedInBounds(z, x, y, matching[0].bounds)
      ) {
        const active = matching[0];
        const insideUhd = tileIntersectsTerrainUhd(active, z, x, y);
        const maxNativeLidarZ = insideUhd
          ? Math.max(active.lidarMaxZoom, active.uhdLidarMaxZoom)
          : active.lidarMaxZoom;

        if (z >= active.lidarMinZoom && z <= maxNativeLidarZ) {
          const tpl = compareTier === '30m' ? active.compare30mUrl : active.lidarUrl;
          const buf = await fetchRawTileBuffer(tpl, active.baseUrl, z, x, y, abortController.signal);
          if (buf) {
            return {
              data: shouldStripDemAlpha(demTerrainEncoding)
                ? await stripAlphaForDemBitmap(buf)
                : buf,
            };
          }
        }

        if (active.baseMaxZoom >= active.minZoom && active.baseTerrainUrl && z >= active.minZoom && z <= active.baseMaxZoom) {
          const buf = await fetchRawTileBuffer(
            active.baseTerrainUrl,
            active.baseUrl,
            z,
            x,
            y,
            abortController.signal,
          );
          if (buf) {
            return {
              data: shouldStripDemAlpha(demTerrainEncoding)
                ? await stripAlphaForDemBitmap(buf)
                : buf,
            };
          }
        }
      }

      const resolved = await resolveComposedElevationGrid(
        z,
        x,
        y,
        compareTier,
        abortController.signal,
      );
      if (resolved) {
        // Flipped dual-scale 3D DEM: keep land at exact 1.0x (0.1m precision, raw fast-path safe)
        // and scale only underwater bathymetry (< 0m) on tiles intersecting marine archives.
        const bsParam = u.searchParams.get('bs');
        const parsedBs = bsParam !== null ? Number(bsParam) : NaN;
        const bathyScale = bathyIntersects
          ? (Number.isFinite(parsedBs) ? Math.max(0.5, Math.min(10.0, parsedBs)) : 1.0)
          : 1.0;
        return { data: await encodeElevationTerrainRgbPng(resolved.grid, bathyScale) };
      }
      return { data: await flatZeroDemPng() };
    });
  }

  if (reliefRegistered) return;
  reliefRegistered = true;

  maplibregl.addProtocol('terrazim-relief', async (req: maplibregl.RequestParameters, abortController: AbortController) => {
    if (!currentOpts && activeMarineBathymetryArchives.length === 0) return { data: await emptyPng() };

    const u = new URL(req.url.replace(/^terrazim-relief:\/\//, 'http://terrazim-relief/'));
    const parts = u.pathname.split('/').filter(Boolean);
    const z = Number(parts[0]);
    const x = Number(parts[1]);
    const y = Number(parts[2]);
    if (![z, x, y].every(Number.isFinite)) {
      return { data: await emptyPng() };
    }

    const modeParam = u.searchParams.get('mode');
    const mode: LandMode =
      modeParam === 'slope_grade' ||
      modeParam === 'elev_band' ||
      modeParam === 'lidar_mono' ||
      modeParam === 'topo_paper' ||
      modeParam === 'topo_sun'
        ? modeParam
        : 'topo_sun';

    const thParam = u.searchParams.get('th');
    const themeMode: ReliefThemeMode =
      thParam === 'dim-night' || thParam === 'red-light' ? thParam : reliefThemeMode;
    const shParam = u.searchParams.get('sh');
    const castShadows = shParam !== null ? shParam === '1' : castShadowsEnabled;

    const mpParam = u.searchParams.get('mp');
    const marinePreset: MarineReliefPresetId | undefined = mpParam
      ? normalizeMarinePresetId(mpParam)
      : undefined;
    const mpalParam = u.searchParams.get('mpal');
    const marinePalette: MarineReliefPaletteId | undefined =
      mpalParam === 'spectrum' ||
      mpalParam === 'ocean' ||
      mpalParam === 'turquoise' ||
      mpalParam === 'copper_slope' ||
      mpalParam === 'thermal' ||
      mpalParam === 'gray_lidar' ||
      mpalParam === 'custom'
        ? mpalParam
        : undefined;
    const mc0 = u.searchParams.get('mc0');
    const mc1 = u.searchParams.get('mc1');
    const mc2 = u.searchParams.get('mc2');
    const marineCustomColors: [string, string, string] | undefined =
      mc0 && mc1 && mc2
        ? [
            normalizeHexColor(mc0, '#f97316'),
            normalizeHexColor(mc1, '#06b6d4'),
            normalizeHexColor(mc2, '#1e1b4b'),
          ]
        : undefined;

    const params: TerrainReliefParams = {
      mode,
      compareTier: u.searchParams.get('tier') === '30m' ? '30m' : '1m',
      sunAzimuthDeg: Number(u.searchParams.get('az') ?? 315),
      sunElevationDeg: Number(u.searchParams.get('el') ?? 35),
      exaggeration: Number(u.searchParams.get('ex') ?? 2.0),
      multiDir: u.searchParams.get('md') !== '0',
      minElevM: Number(u.searchParams.get('min') ?? 1500),
      maxElevM: Number(u.searchParams.get('max') ?? 2400),
      version: Number(u.searchParams.get('v') ?? 1),
      castShadows,
      themeMode,
      ...(marinePreset ? { marinePreset } : {}),
      ...(marinePalette ? { marinePalette } : {}),
      ...(u.searchParams.has('mmin') ? { marineMinDepthM: Number(u.searchParams.get('mmin')) } : {}),
      ...(u.searchParams.has('mmax') ? { marineMaxDepthM: Number(u.searchParams.get('mmax')) } : {}),
      ...(u.searchParams.has('mex') ? { marineExag: Number(u.searchParams.get('mex')) } : {}),
      ...(u.searchParams.has('maz') ? { marineSunAzimuthDeg: Number(u.searchParams.get('maz')) } : {}),
      ...(u.searchParams.has('mel') ? { marineSunElevationDeg: Number(u.searchParams.get('mel')) } : {}),
      ...(u.searchParams.has('mmd') ? { marineMultiDir: u.searchParams.get('mmd') !== '0' } : {}),
      ...(u.searchParams.has('msh') ? { marineSlopeHighlight: u.searchParams.get('msh') === '1' } : {}),
      ...(u.searchParams.has('mss') ? { marineSlopeStrength: Number(u.searchParams.get('mss')) } : {}),
      ...(marineCustomColors ? { marineCustomColors } : {}),
      waterOnly: u.searchParams.get('wo') === '1',
      landOnly: u.searchParams.get('lo') === '1',
    };

    const png = await renderStyledReliefTilePng(z, x, y, params, abortController.signal);
    return { data: png ?? (await emptyPng()) };
  });
}

export async function estimateViewportMarineDepthRange(
  bounds: [number, number, number, number],
  currentZoom: number,
): Promise<{
  minDepthM: number;
  maxDepthM: number;
  exaggeration: number;
  sunElevationDeg: number;
  sampleCount: number;
} | null> {
  if (activeMarineBathymetryArchives.length === 0) return null;
  const mb: [number, number, number, number] = [
    Math.min(...activeMarineBathymetryArchives.map((b) => b.bounds[0])),
    Math.min(...activeMarineBathymetryArchives.map((b) => b.bounds[1])),
    Math.max(...activeMarineBathymetryArchives.map((b) => b.bounds[2])),
    Math.max(...activeMarineBathymetryArchives.map((b) => b.bounds[3])),
  ];
  const minLon = Math.max(bounds[0], mb[0]);
  const minLat = Math.max(bounds[1], mb[1]);
  const maxLon = Math.min(bounds[2], mb[2]);
  const maxLat = Math.min(bounds[3], mb[3]);
  if (minLon >= maxLon || minLat >= maxLat) return null;

  const intersecting = activeMarineBathymetryArchives.filter(
    (b) => b.bounds[0] < bounds[2] && b.bounds[2] > bounds[0] && b.bounds[1] < bounds[3] && b.bounds[3] > bounds[1],
  );
  const candidates = intersecting.length > 0 ? intersecting : activeMarineBathymetryArchives;
  const minZ = Math.min(...candidates.map((b) => b.minZoom));
  const s102Archives = candidates.filter((b) => b.s102MaxZoom > 0 && b.s102MinZoom <= b.s102MaxZoom);
  const maxS102Z = s102Archives.length > 0 ? Math.max(...s102Archives.map((b) => b.s102MaxZoom)) : 0;
  const minS102Z = s102Archives.length > 0 ? Math.min(...s102Archives.map((b) => b.s102MinZoom)) : minZ;
  const maxBaseZ = Math.max(...candidates.map((b) => b.maxZoom));
  const targetMaxZ = maxS102Z > 0 && currentZoom >= minS102Z - 1 ? maxS102Z : Math.max(maxBaseZ, maxS102Z);
  let sampleZ = Math.max(minZ, Math.min(targetMaxZ, Math.floor(currentZoom)));
  const countTiles = (z: number): number => {
    const nw = lonLatToTilePixel(minLon, maxLat, z);
    const se = lonLatToTilePixel(maxLon, minLat, z);
    return (Math.abs(se.x - nw.x) + 1) * (Math.abs(se.y - nw.y) + 1);
  };
  while (sampleZ > minZ && countTiles(sampleZ) > 6) {
    sampleZ -= 1;
  }

  const collectAtZoom = async (z: number): Promise<number[]> => {
    const nw = lonLatToTilePixel(minLon, maxLat, z);
    const se = lonLatToTilePixel(maxLon, minLat, z);
    const xMin = Math.min(nw.x, se.x);
    const xMax = Math.max(nw.x, se.x);
    const yMin = Math.min(nw.y, se.y);
    const yMax = Math.max(nw.y, se.y);

    const gridMap = new Map<string, Float32Array | null>();
    const fetches: Array<Promise<void>> = [];
    for (let ty = yMin; ty <= yMax; ty++) {
      for (let tx = xMin; tx <= xMax; tx++) {
        const k = `${tx}/${ty}`;
        fetches.push(
          resolveComposedMarineBathyGrid(z, tx, ty).then((r) => {
            gridMap.set(k, r ? r.grid : null);
          }),
        );
      }
    }
    await Promise.all(fetches);

    const outDepths: number[] = [];
    const N = 13;
    for (let r = 0; r < N; r++) {
      const lat = maxLat - (r / (N - 1)) * (maxLat - minLat);
      for (let c = 0; c < N; c++) {
        const lon = minLon + (c / (N - 1)) * (maxLon - minLon);
        const { x, y, px, py } = lonLatToTilePixel(lon, lat, z);
        const grid = gridMap.get(`${x}/${y}`);
        if (!grid) continue;
        const ix = Math.max(0, Math.min(255, Math.floor(px)));
        const iy = Math.max(0, Math.min(255, Math.floor(py)));
        const e = grid[iy * 256 + ix];
        if (!isNodata(e) && e < -0.15) {
          outDepths.push(-e);
        }
      }
    }
    return outDepths;
  };

  let depths = await collectAtZoom(sampleZ);
  for (let fallbackZ = sampleZ - 1; depths.length < 8 && fallbackZ >= minZ; fallbackZ--) {
    depths = await collectAtZoom(fallbackZ);
  }

  if (depths.length < 6) return null;
  depths.sort((a, b) => a - b);
  const p5 = depths[Math.floor((depths.length - 1) * 0.05)];
  const p95 = depths[Math.floor((depths.length - 1) * 0.95)];
  const minDepthM = p5 < 2.0 ? 0 : Math.floor(p5);
  const maxDepthM = Math.max(minDepthM + 6, Math.min(350, Math.ceil(p95 * 1.1)));

  let exaggeration = 9;
  let sunElevationDeg = 22;
  if (maxDepthM <= 30) {
    exaggeration = 10;
    sunElevationDeg = 20;
  } else if (maxDepthM > 80) {
    exaggeration = 6;
    sunElevationDeg = 28;
  }

  return {
    minDepthM,
    maxDepthM,
    exaggeration,
    sunElevationDeg,
    sampleCount: depths.length,
  };
}

export function registerTerrainProtocols(opts: TerrainProtocolOpts): void {
  registerTerrainArchives([opts]);
}

const memImageRegistry = new Map<string, Uint8Array>();
let memImageProtoRegistered = false;
let memImageSeq = 0;

/**
 * Registers raw PNG/JPEG/WebP image bytes under an in-memory MapLibre custom
 * protocol (`terrazim-mem://`) so `type: 'image'` sources (viewshed, KMZ ground
 * overlays) render without `fetch('data:...')`, staying 100% compliant with
 * strict air-gapped `connect-src 'self'` CSP.
 */
export function registerMemoryImage(key: string, bytes: Uint8Array): string {
  if (!memImageProtoRegistered) {
    memImageProtoRegistered = true;
    maplibregl.addProtocol('terrazim-mem', async (req: maplibregl.RequestParameters) => {
      const k = req.url.slice('terrazim-mem://'.length).split('?')[0];
      const buf = memImageRegistry.get(k);
      if (!buf) throw new Error(`Memory image not found: ${k}`);
      return { data: buf.slice().buffer };
    });
  }
  memImageRegistry.set(key, bytes);
  memImageSeq += 1;
  return `terrazim-mem://${key}?v=${memImageSeq}`;
}

export function unregisterMemoryImage(key: string): void {
  memImageRegistry.delete(key);
}
