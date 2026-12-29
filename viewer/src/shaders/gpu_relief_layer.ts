import type * as maplibregl from 'maplibre-gl';

export type TerrainEncodingId = 'mapbox' | 'rgba-cm-v2';
export type VectorEncodingId = 'mlt' | 'mvt';
export type GpuReliefTheme = 'day' | 'dim-night' | 'red-light';
export type GpuLandMode = 'topo_sun' | 'topo_paper' | 'slope_grade' | 'elev_band' | 'lidar_mono';
export type GpuMarinePalette =
  | 'spectrum'
  | 'ocean'
  | 'turquoise'
  | 'copper_slope'
  | 'thermal'
  | 'gray_lidar'
  | 'custom';

export interface V2TerrainManifest {
  schemaVersion?: number;
  terrainEncoding?: string;
  terrainBaseShift?: number;
  terrainStepM?: number;
  tileSize?: number;
  tileHaloPx?: number;
  hasUncertaintyBand?: boolean;
  uncertaintyStepM?: number;
  verticalDatum?: string;
  elevationConvention?: string;
  vectorEncoding?: string;
  s98CoverageMask?: boolean;
}

export interface DemSourceConfig {
  terrainEncoding: TerrainEncodingId;
  maplibreEncoding: 'mapbox' | 'custom';
  redFactor: number;
  greenFactor: number;
  blueFactor: number;
  baseShift: number;
  /** Positive offset expected by MapLibre DEMData.unpack (`r*red + g*green + b*blue - baseShift`). */
  maplibreBaseShift: number;
  stepM: number;
  tileSize: number;
  tileHaloPx: number;
  paddedSize: number;
  hasUncertaintyBand: boolean;
  uncertaintyStepM: number;
}

export interface GpuReliefUniformState {
  mode: GpuLandMode;
  themeMode: GpuReliefTheme;
  sunAzimuthDeg: number;
  sunElevationDeg: number;
  exaggeration: number;
  multiDir: boolean;
  castShadows: boolean;
  minElevM: number;
  maxElevM: number;
  waterOnly: boolean;
  landOnly: boolean;
  marinePalette: GpuMarinePalette;
  marineMinDepthM: number;
  marineMaxDepthM: number;
  marineExag: number;
  marineOpacity: number;
  safetyContourM: number;
  shallowContourM: number;
  deepContourM: number;
  contourIntervalM: number;
  useUncertainty: boolean;
  s98MaskEnabled: boolean;
  fsr1Enabled: boolean;
  dayPansharpen: boolean;
  pansharpenStrength: number;
}

export interface ReliefGlobalStatePayload {
  reliefTheme?: GpuReliefTheme;
  sunAzimuth?: number;
  sunElevation?: number;
  reliefExag?: number;
  landMode?: GpuLandMode;
  multiDir?: boolean;
  castShadows?: boolean;
  marinePalette?: GpuMarinePalette;
  marineMinDepthM?: number;
  marineMaxDepthM?: number;
  marineExag?: number;
  marineSunAzimuth?: number;
  marineSunElevation?: number;
  marineOpacity?: number;
  safetyContourM?: number;
  shallowContourM?: number;
  deepContourM?: number;
  fourShade?: boolean;
  useUncertainty?: boolean;
  scaminEnabled?: boolean;
  dayPansharpen?: boolean;
  pansharpenStrength?: number;
  fsr1Active?: boolean;
}

export interface Fsr1ActivationState {
  active: boolean;
  scale: number;
  sharpness: number;
}

export function shouldActivateFsr1(opts: {
  enabled: boolean;
  zoom: number;
  activeImageryMaxZoom: number | null;
}): Fsr1ActivationState {
  if (
    !opts.enabled ||
    opts.activeImageryMaxZoom === null ||
    !Number.isFinite(opts.activeImageryMaxZoom) ||
    !Number.isFinite(opts.zoom)
  ) {
    return { active: false, scale: 1.0, sharpness: 0.0 };
  }
  const deltaZ = opts.zoom - opts.activeImageryMaxZoom;
  if (deltaZ <= 0) {
    return { active: false, scale: 1.0, sharpness: 0.0 };
  }
  const scale = Math.min(4.0, Math.pow(2, deltaZ));
  // FSR 1 RCAS sharpness: 0.0 = sharpest, 2.0 = softest
  const sharpness = Number(Math.max(0.1, Math.min(1.2, 0.85 - Math.min(0.65, deltaZ * 0.25))).toFixed(3));
  return { active: true, scale, sharpness };
}

export const MAPBOX_DEM_DEFAULTS: DemSourceConfig = {
  terrainEncoding: 'mapbox',
  maplibreEncoding: 'mapbox',
  redFactor: 6553.6,
  greenFactor: 25.6,
  blueFactor: 0.1,
  baseShift: -10000,
  maplibreBaseShift: 10000,
  stepM: 0.1,
  tileSize: 256,
  tileHaloPx: 0,
  paddedSize: 256,
  hasUncertaintyBand: false,
  uncertaintyStepM: 0,
};

export const RGBA_CM_V2_DEM_DEFAULTS: DemSourceConfig = {
  terrainEncoding: 'rgba-cm-v2',
  maplibreEncoding: 'custom',
  redFactor: 655.36,
  greenFactor: 2.56,
  blueFactor: 0.01,
  baseShift: -12000,
  maplibreBaseShift: 12000,
  stepM: 0.01,
  tileSize: 256,
  tileHaloPx: 2,
  paddedSize: 260,
  hasUncertaintyBand: true,
  uncertaintyStepM: 0.05,
};

export function resolveDemSourceConfig(manifest?: Partial<V2TerrainManifest> | null): DemSourceConfig {
  const enc = (manifest?.terrainEncoding ?? '').trim().toLowerCase();
  if (enc === 'rgba-cm-v2') {
    const stepM =
      typeof manifest?.terrainStepM === 'number' && Number.isFinite(manifest.terrainStepM) && manifest.terrainStepM > 0
        ? manifest.terrainStepM
        : RGBA_CM_V2_DEM_DEFAULTS.stepM;
    const baseShift =
      typeof manifest?.terrainBaseShift === 'number' && Number.isFinite(manifest.terrainBaseShift)
        ? manifest.terrainBaseShift
        : RGBA_CM_V2_DEM_DEFAULTS.baseShift;
    const tileSize =
      typeof manifest?.tileSize === 'number' && Number.isFinite(manifest.tileSize) && manifest.tileSize > 0
        ? Math.round(manifest.tileSize)
        : 256;
    const tileHaloPx =
      typeof manifest?.tileHaloPx === 'number' && Number.isFinite(manifest.tileHaloPx) && manifest.tileHaloPx >= 0
        ? Math.round(manifest.tileHaloPx)
        : 2;
    const hasUncertaintyBand = manifest?.hasUncertaintyBand !== false;
    const uncertaintyStepM =
      typeof manifest?.uncertaintyStepM === 'number' && Number.isFinite(manifest.uncertaintyStepM) && manifest.uncertaintyStepM >= 0
        ? manifest.uncertaintyStepM
        : 0.05;
    return {
      terrainEncoding: 'rgba-cm-v2',
      maplibreEncoding: 'custom',
      redFactor: Number((stepM * 65536).toFixed(6)),
      greenFactor: Number((stepM * 256).toFixed(6)),
      blueFactor: stepM,
      baseShift,
      maplibreBaseShift: -baseShift,
      stepM,
      tileSize,
      tileHaloPx,
      paddedSize: tileSize + tileHaloPx * 2,
      hasUncertaintyBand,
      uncertaintyStepM,
    };
  }
  return { ...MAPBOX_DEM_DEFAULTS };
}

export function decodeElevationRgba(
  r: number,
  g: number,
  b: number,
  a: number,
  cfg: DemSourceConfig,
): { elevM: number; valid: boolean; uncertaintyM: number } {
  if (cfg.hasUncertaintyBand && a <= 0) {
    return { elevM: NaN, valid: false, uncertaintyM: NaN };
  }
  const elevM = cfg.baseShift + r * cfg.redFactor + g * cfg.greenFactor + b * cfg.blueFactor;
  const uncertaintyM = cfg.hasUncertaintyBand ? Math.max(0, (a - 1) * cfg.uncertaintyStepM) : 0;
  return { elevM, valid: true, uncertaintyM };
}

export function encodeElevationRgbaV2(
  elevM: number,
  uncertaintyM = 0,
  cfg: DemSourceConfig = RGBA_CM_V2_DEM_DEFAULTS,
): [number, number, number, number] {
  if (!Number.isFinite(elevM)) return [0, 0, 0, 0];
  const raw = Math.round((elevM - cfg.baseShift) / cfg.stepM);
  const clamped = Math.max(0, Math.min(0xffffff, raw));
  const r = (clamped >> 16) & 0xff;
  const g = (clamped >> 8) & 0xff;
  const b = clamped & 0xff;
  const step = cfg.uncertaintyStepM > 0 ? cfg.uncertaintyStepM : 0.05;
  const a = Math.max(1, Math.min(255, 1 + Math.round(Math.max(0, uncertaintyM) / step)));
  return [r, g, b, a];
}

export function encodeElevationMapboxRgb(elevM: number): [number, number, number] {
  const raw = Math.round((elevM + 10000) / 0.1);
  const clamped = Math.max(0, Math.min(0xffffff, raw));
  return [(clamped >> 16) & 0xff, (clamped >> 8) & 0xff, clamped & 0xff];
}

export function resolveVectorSourceEncoding(
  manifest?: { vectorEncoding?: string } | null,
  tileUrl?: string,
): VectorEncodingId {
  const raw = (manifest?.vectorEncoding ?? '').trim().toLowerCase();
  if (raw === 'mlt') return 'mlt';
  if (tileUrl && /\.mlt(?:$|[?#])/i.test(tileUrl)) return 'mlt';
  return 'mvt';
}

export function buildRasterBlendMode(
  themeMode: GpuReliefTheme,
  role: 'relief' | 'imagery' | 'basemap',
  opts?: { pansharpen?: boolean },
): 'normal' | 'multiply' | 'luminosity' {
  if (themeMode === 'red-light') {
    return role === 'relief' ? 'luminosity' : 'multiply';
  }
  if (themeMode === 'dim-night') {
    return role === 'relief' ? 'luminosity' : 'multiply';
  }
  if (opts?.pansharpen && (role === 'relief' || role === 'imagery')) {
    return 'multiply';
  }
  return 'normal';
}

export function resolveDayPansharpenPaint(opts: {
  themeMode: GpuReliefTheme;
  dayPansharpen: boolean;
  strength?: number;
  baseImageryOpacity: number;
}): {
  blendMode: 'normal' | 'multiply' | 'luminosity';
  reliefVisible: boolean;
  reliefOpacity: number;
  imageryOpacity: number;
} {
  const s = Math.max(0, Math.min(1, opts.strength ?? 0.65));
  if (opts.themeMode === 'day' && opts.dayPansharpen) {
    return {
      blendMode: 'multiply',
      reliefVisible: true,
      reliefOpacity: Number(Math.max(0.25, Math.min(1, s)).toFixed(3)),
      imageryOpacity: Math.max(0, Math.min(1, opts.baseImageryOpacity)),
    };
  }
  return {
    blendMode: buildRasterBlendMode(opts.themeMode, 'imagery'),
    reliefVisible: opts.themeMode !== 'day',
    reliefOpacity: 1,
    imageryOpacity: Math.max(0, Math.min(1, opts.baseImageryOpacity)),
  };
}

export function buildNativeHillshadePaint(opts: {
  method?: 'igor' | 'multidirectional' | 'standard' | 'basic' | 'combined';
  azimuthDeg: number;
  altitudeDeg: number;
  exaggeration: number;
  themeMode: GpuReliefTheme;
  multiDir?: boolean;
}): NonNullable<maplibregl.HillshadeLayerSpecification['paint']> {
  const az = ((Math.round(opts.azimuthDeg) % 360) + 360) % 360;
  const alt = Math.max(5, Math.min(85, Math.round(opts.altitudeDeg)));
  const method = opts.method ?? (opts.multiDir ? 'multidirectional' : 'igor');
  const isMulti = method === 'multidirectional';
  const exag = Math.max(0, Math.min(1, opts.exaggeration));

  const dirValue: number | number[] = isMulti
    ? [(az + 315) % 360, az, (az + 45) % 360, (az + 90) % 360]
    : az;
  const altValue: number | number[] = isMulti ? [alt, Math.max(15, alt - 5), alt, Math.min(75, alt + 10)] : alt;

  if (opts.themeMode === 'red-light') {
    return {
      'hillshade-method': method,
      'hillshade-illumination-direction': dirValue,
      'hillshade-illumination-altitude': altValue,
      'hillshade-illumination-anchor': 'map',
      'hillshade-exaggeration': Math.min(0.85, exag),
      'hillshade-shadow-color': isMulti
        ? ['#000000', '#000000', '#000000', '#000000']
        : '#000000',
      'hillshade-highlight-color': isMulti
        ? ['#450a0a', '#7f1d1d', '#5f1111', '#3b0707']
        : '#7f1d1d',
      'hillshade-accent-color': '#000000',
    };
  }
  if (opts.themeMode === 'dim-night') {
    return {
      'hillshade-method': method,
      'hillshade-illumination-direction': dirValue,
      'hillshade-illumination-altitude': altValue,
      'hillshade-illumination-anchor': 'map',
      'hillshade-exaggeration': Math.min(0.8, exag),
      'hillshade-shadow-color': isMulti
        ? ['#020617', '#050811', '#000000', '#020617']
        : '#020617',
      'hillshade-highlight-color': isMulti
        ? ['#334155', '#475569', '#3f4f63', '#273549']
        : '#475569',
      'hillshade-accent-color': '#000000',
    };
  }
  return {
    'hillshade-method': method,
    'hillshade-illumination-direction': dirValue,
    'hillshade-illumination-altitude': altValue,
    'hillshade-illumination-anchor': 'map',
    'hillshade-exaggeration': exag,
    'hillshade-shadow-color': isMulti
      ? ['#1c2836', '#1e293b', '#17202c', '#1a2430']
      : '#1e293b',
    'hillshade-highlight-color': isMulti
      ? ['#f8fafc', '#fef3c7', '#f1f5f9', '#e2e8f0']
      : '#fef9e7',
    'hillshade-accent-color': '#2b3945',
  };
}

export function buildNativeColorReliefExpression(opts: {
  mode: GpuLandMode;
  themeMode: GpuReliefTheme;
  minElevM: number;
  maxElevM: number;
  waterOnly: boolean;
  marinePalette?: GpuMarinePalette;
  marineMinDepthM?: number;
  marineMaxDepthM?: number;
}): maplibregl.ExpressionSpecification {
  if (opts.waterOnly) {
    const minD = Math.max(0, opts.marineMinDepthM ?? 0);
    const maxD = Math.max(minD + 5, opts.marineMaxDepthM ?? 60);
    const span = maxD - minD;
    const d1 = -(minD + span * 0.25);
    const d2 = -(minD + span * 0.55);
    const d3 = -(minD + span * 0.85);
    const d4 = -maxD;
    if (opts.themeMode === 'red-light') {
      return [
        'interpolate',
        ['linear'],
        ['elevation'],
        d4 - 20, '#000000',
        d4, '#000000',
        d2, '#2a0404',
        d1, '#5c0a0a',
        -0.01, '#7f1d1d',
        0, 'rgba(0,0,0,0)',
      ] as unknown as maplibregl.ExpressionSpecification;
    }
    if (opts.marinePalette === 'gray_lidar') {
      return [
        'interpolate',
        ['linear'],
        ['elevation'],
        d4 - 20, '#0b1015',
        d4, '#1e293b',
        d2, '#64748b',
        d1, '#cbd5e1',
        -0.01, '#f1f5f9',
        0, 'rgba(0,0,0,0)',
      ] as unknown as maplibregl.ExpressionSpecification;
    }
    if (opts.marinePalette === 'ocean' || opts.marinePalette === 'turquoise') {
      return [
        'interpolate',
        ['linear'],
        ['elevation'],
        d4 - 20, '#041226',
        d4, '#0a2547',
        d3, '#0e4c75',
        d2, '#0891b2',
        d1, '#22d3ee',
        -0.01, '#a5f3fc',
        0, 'rgba(0,0,0,0)',
      ] as unknown as maplibregl.ExpressionSpecification;
    }
    return [
      'interpolate',
      ['linear'],
      ['elevation'],
      d4 - 20, '#0d1033',
      d4, '#1e3a8a',
      d3, '#0284c7',
      d2, '#10b981',
      d1, '#f59e0b',
      -0.01, '#f97316',
      0, 'rgba(0,0,0,0)',
    ] as unknown as maplibregl.ExpressionSpecification;
  }

  const lo = Math.max(0.5, Math.min(opts.minElevM, opts.maxElevM - 10));
  const hi = Math.max(lo + 10, opts.maxElevM);
  const s = (t: number) => Number((lo + (hi - lo) * t).toFixed(2));

  // ALL land modes keep elevation <= 0m fully transparent so land color-relief NEVER covers oceans/bays/lakes!
  if (opts.themeMode === 'red-light') {
    return [
      'interpolate',
      ['linear'],
      ['elevation'],
      -0.01, 'rgba(0,0,0,0)',
      0, 'rgba(0,0,0,0)',
      0.5, '#000000',
      600, '#1e0303',
      1800, '#450a0a',
      3600, '#7f1d1d',
    ] as unknown as maplibregl.ExpressionSpecification;
  }
  if (opts.themeMode === 'dim-night') {
    return [
      'interpolate',
      ['linear'],
      ['elevation'],
      -0.01, 'rgba(0,0,0,0)',
      0, 'rgba(0,0,0,0)',
      0.5, '#020617',
      600, '#0f172a',
      1800, '#1e293b',
      3600, '#334155',
    ] as unknown as maplibregl.ExpressionSpecification;
  }
  if (opts.mode === 'lidar_mono') {
    return [
      'interpolate',
      ['linear'],
      ['elevation'],
      -0.01, 'rgba(0,0,0,0)',
      0, 'rgba(0,0,0,0)',
      0.5, '#d4dbe1',
      500, '#e1e6eb',
      2500, '#f1f4f7',
    ] as unknown as maplibregl.ExpressionSpecification;
  }
  if (opts.mode === 'topo_paper') {
    return [
      'interpolate',
      ['linear'],
      ['elevation'],
      -0.01, 'rgba(0,0,0,0)',
      0, 'rgba(0,0,0,0)',
      0.5, '#e2e9d8',
      500, '#ece6cf',
      1800, '#e2cdb0',
      3800, '#f4f0e8',
    ] as unknown as maplibregl.ExpressionSpecification;
  }
  if (opts.mode === 'elev_band') {
    return [
      'interpolate',
      ['linear'],
      ['elevation'],
      -0.01, 'rgba(0,0,0,0)',
      0, 'rgba(0,0,0,0)',
      s(0.0), '#1f4e3d',
      s(0.25), '#4d7c4f',
      s(0.5), '#a3a862',
      s(0.75), '#b57b4a',
      s(0.92), '#8c6d62',
      s(1.0), '#e5e7eb',
    ] as unknown as maplibregl.ExpressionSpecification;
  }
  // Default `topo_sun` Day mode: bright sea-level-to-alpine sunlit topographic ramp (never clamped to 1500m!)
  return [
    'interpolate',
    ['linear'],
    ['elevation'],
    -0.01, 'rgba(0,0,0,0)',
    0, 'rgba(0,0,0,0)',
    0.5, '#dce6d0',
    100, '#cee0bd',
    400, '#d7ddb8',
    1000, '#e2d7b8',
    2000, '#d7c2a4',
    3200, '#cfc0b4',
    4200, '#f3f5f7',
  ] as unknown as maplibregl.ExpressionSpecification;
}

export function applyReliefGlobalState(
  map: { setGlobalStateProperty?: (name: string, value: unknown) => unknown },
  state: ReliefGlobalStatePayload,
): void {
  if (typeof map.setGlobalStateProperty !== 'function') return;
  for (const [k, v] of Object.entries(state)) {
    if (v !== undefined) {
      map.setGlobalStateProperty(k, v);
    }
  }
}

export function buildGpuReliefVertexShader(): string {
  return `#version 300 es
precision highp float;
in vec2 a_pos;
out vec2 v_uv;
void main() {
  v_uv = a_pos * 0.5 + 0.5;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}`;
}

export function buildGpuReliefFragmentShader(opts?: {
  terrainEncoding?: TerrainEncodingId;
}): string {
  const defaultIsV2 = opts?.terrainEncoding === 'rgba-cm-v2' ? 1 : 0;
  return `#version 300 es
precision highp float;
uniform sampler2D u_demTex;
uniform vec2 u_texSize;
uniform float u_tileHaloPx;
uniform float u_redFactor;
uniform float u_greenFactor;
uniform float u_blueFactor;
uniform float u_baseShift;
uniform float u_hasUncertainty;
uniform float u_uncertaintyStepM;
uniform float u_exag;
uniform float u_sunAzDeg;
uniform float u_sunElDeg;
uniform float u_multiDir;
uniform float u_castShadows;
uniform float u_themeMode; // 0=day, 1=dim-night, 2=red-light
uniform float u_waterOnly;
uniform float u_minRangeM;
uniform float u_maxRangeM;
uniform float u_contourIntervalM;
uniform float u_safetyContourM;
uniform float u_useUncertainty;
uniform float u_s98MaskEnabled;
uniform float u_pixelSizeM;
in vec2 v_uv;
out vec4 outColor;

vec2 uvWithHalo(vec2 uv) {
  float inset = u_tileHaloPx / max(1.0, u_texSize.x);
  return mix(vec2(inset), vec2(1.0 - inset), clamp(uv, 0.0, 1.0));
}

vec3 unpackDem(vec2 uv) {
  vec4 c = texture(u_demTex, uvWithHalo(uv));
  vec3 rgb = c.rgb * 255.0;
  float elev = u_baseShift + rgb.r * u_redFactor + rgb.g * u_greenFactor + rgb.b * u_blueFactor;
  float valid = (u_hasUncertainty > 0.5) ? step(0.5 / 255.0, c.a) : 1.0;
  float uncert = (u_hasUncertainty > 0.5 && valid > 0.5) ? max(0.0, (c.a * 255.0 - 1.0) * u_uncertaintyStepM) : 0.0;
  return vec3(elev, valid, uncert);
}

float shadeDir(vec3 n, float azDeg, float elDeg) {
  float az = radians(azDeg);
  float el = radians(elDeg);
  vec3 l = normalize(vec3(sin(az) * cos(el), cos(az) * cos(el), sin(el)));
  return clamp(dot(n, l), 0.0, 1.0);
}

void main() {
  // Default encoding mode marker: ${defaultIsV2}
  vec3 sampleC = unpackDem(v_uv);
  if (sampleC.y < 0.5) {
    outColor = vec4(0.0);
    return;
  }
  float elev = sampleC.x;
  float uncert = sampleC.z;
  if (u_waterOnly > 0.5 && elev >= 0.0) {
    outColor = vec4(0.0);
    return;
  }

  vec2 texel = 1.0 / max(vec2(1.0), u_texSize);
  float hL = unpackDem(v_uv - vec2(texel.x, 0.0)).x;
  float hR = unpackDem(v_uv + vec2(texel.x, 0.0)).x;
  float hD = unpackDem(v_uv - vec2(0.0, texel.y)).x;
  float hU = unpackDem(v_uv + vec2(0.0, texel.y)).x;

  float stepM = max(0.25, u_pixelSizeM);
  float dzdx = (hR - hL) * u_exag / (2.0 * stepM);
  float dzdy = (hU - hD) * u_exag / (2.0 * stepM);
  vec3 n = normalize(vec3(-dzdx, -dzdy, 1.0));

  float shade = shadeDir(n, u_sunAzDeg, u_sunElDeg);
  if (u_multiDir > 0.5) {
    shade = 0.40 * shade
      + 0.25 * shadeDir(n, u_sunAzDeg + 45.0, u_sunElDeg)
      + 0.20 * shadeDir(n, u_sunAzDeg - 45.0, u_sunElDeg)
      + 0.15 * shadeDir(n, u_sunAzDeg + 90.0, min(75.0, u_sunElDeg + 12.0));
  }

  // GPU concavity AO
  float avgN = 0.25 * (hL + hR + hD + hU);
  float ao = clamp(1.0 - max(0.0, avgN - elev) * 0.04 * u_exag, 0.65, 1.0);

  // GPU screen-space relief shadow marching (replaces CPU horizonCache)
  float shadow = 1.0;
  if (u_castShadows > 0.5) {
    float az = radians(u_sunAzDeg);
    vec2 dir = vec2(sin(az), cos(az)) * texel * 1.5;
    float tanEl = tan(radians(max(4.0, u_sunElDeg)));
    for (int i = 1; i <= 8; i++) {
      vec3 s = unpackDem(v_uv + dir * float(i));
      float dM = float(i) * stepM * 1.5;
      float rise = (s.x - elev) * u_exag;
      if (s.y > 0.5 && rise > dM * tanEl) {
        shadow = 0.42;
        break;
      }
    }
  }

  float t = clamp((elev - u_minRangeM) / max(1.0, u_maxRangeM - u_minRangeM), 0.0, 1.0);
  vec3 baseCol = mix(vec3(0.06, 0.22, 0.48), vec3(0.14, 0.72, 0.68), smoothstep(0.0, 0.6, t));
  baseCol = mix(baseCol, vec3(0.95, 0.68, 0.22), smoothstep(0.55, 1.0, t));
  if (u_themeMode > 1.5) {
    // Red-Light OLED mode: preserve true #000000 blacks
    baseCol = vec3(0.45 * t, 0.02 * t, 0.02 * t);
  } else if (u_themeMode > 0.5) {
    baseCol *= 0.45;
  }

  vec3 col = baseCol * (0.45 + 0.75 * shade * shadow) * ao;

  // Live fwidth() anti-aliased topo contours
  if (u_contourIntervalM > 0.0) {
    float f = elev / u_contourIntervalM;
    float dist = abs(fract(f - 0.5) - 0.5) / max(1e-4, fwidth(f));
    float line = 1.0 - smoothstep(0.0, 1.35, dist);
    vec3 cCol = (u_themeMode > 1.5) ? vec3(0.55, 0.04, 0.04) : vec3(0.92, 0.96, 1.0);
    col = mix(col, cCol, line * 0.45);
  }

  // Live fwidth() AA S-102 safety contour with optional A-channel uncertainty margin
  if (u_safetyContourM > 0.0 && elev < 0.0) {
    float effDepth = -elev + (u_useUncertainty > 0.5 ? uncert : 0.0);
    float dSafety = abs(effDepth - u_safetyContourM) / max(1e-4, fwidth(effDepth));
    float safetyLine = 1.0 - smoothstep(0.0, 1.6, dSafety);
    vec3 sCol = (u_themeMode > 1.5) ? vec3(0.95, 0.12, 0.12) : vec3(1.0, 0.92, 0.25);
    col = mix(col, sCol, safetyLine * 0.92);
  }

  float alpha = (u_s98MaskEnabled > 0.5) ? sampleC.y : 1.0;
  outColor = vec4(col, alpha);
}`;
}

/**
 * Pure spatial AMD FSR 1 EASU fragment shader (WebGL2 ES 3.00).
 * Strictly uses 4x texelFetch() — NO textureGather() for Safari/WKWebView safety.
 */
export function buildFsr1EasuFragmentShader(): string {
  return `#version 300 es
precision highp float;
uniform sampler2D u_inputTex;
uniform vec2 u_inputSize;
uniform vec2 u_outputSize;
in vec2 v_uv;
out vec4 outColor;

vec3 fetchClamp(ivec2 p, ivec2 maxC) {
  return texelFetch(u_inputTex, clamp(p, ivec2(0), maxC), 0).rgb;
}

float luma(vec3 c) {
  return dot(c, vec3(0.299, 0.587, 0.114));
}

void main() {
  vec2 pp = v_uv * u_inputSize - 0.5;
  vec2 fp = floor(pp);
  vec2 f = pp - fp;
  ivec2 ip = ivec2(fp);
  ivec2 maxC = ivec2(u_inputSize) - ivec2(1);

  // 4x texelFetch quad for Safari/WKWebView compatibility
  vec3 c00 = fetchClamp(ip + ivec2(0, 0), maxC);
  vec3 c10 = fetchClamp(ip + ivec2(1, 0), maxC);
  vec3 c01 = fetchClamp(ip + ivec2(0, 1), maxC);
  vec3 c11 = fetchClamp(ip + ivec2(1, 1), maxC);

  // Directional edge weight
  float l00 = luma(c00), l10 = luma(c10), l01 = luma(c01), l11 = luma(c11);
  float gradX = abs((l10 + l11) - (l00 + l01));
  float gradY = abs((l01 + l11) - (l00 + l10));
  vec2 dir = normalize(vec2(gradY + 1e-4, gradX + 1e-4));

  float w00 = max(0.0, (1.0 - f.x) * (1.0 - f.y) * (1.0 + 0.15 * dir.x));
  float w10 = max(0.0, f.x * (1.0 - f.y) * (1.0 + 0.15 * dir.y));
  float w01 = max(0.0, (1.0 - f.x) * f.y * (1.0 + 0.15 * dir.y));
  float w11 = max(0.0, f.x * f.y * (1.0 + 0.15 * dir.x));
  vec3 blended = (c00 * w00 + c10 * w10 + c01 * w01 + c11 * w11) / max(1e-5, w00 + w10 + w01 + w11);

  vec3 mn = min(min(c00, c10), min(c01, c11));
  vec3 mx = max(max(c00, c10), max(c01, c11));
  float a = texelFetch(u_inputTex, clamp(ip, ivec2(0), maxC), 0).a;
  outColor = vec4(clamp(blended, mn, mx), a);
}`;
}

/**
 * Pure spatial AMD FSR 1 RCAS contrast-adaptive sharpening fragment shader.
 * Strictly uses texelFetch() — NO textureGather().
 */
export function buildFsr1RcasFragmentShader(): string {
  return `#version 300 es
precision highp float;
uniform sampler2D u_easuTex;
uniform vec2 u_outputSize;
uniform float u_sharpness; // 0.0 (sharpest) .. 2.0 (softest)
in vec2 v_uv;
out vec4 outColor;

vec3 fetchC(ivec2 p, ivec2 maxC) {
  return texelFetch(u_easuTex, clamp(p, ivec2(0), maxC), 0).rgb;
}

void main() {
  ivec2 ip = ivec2(gl_FragCoord.xy);
  ivec2 maxC = ivec2(u_outputSize) - ivec2(1);
  vec4 center = texelFetch(u_easuTex, clamp(ip, ivec2(0), maxC), 0);
  vec3 b = fetchC(ip + ivec2(0, -1), maxC);
  vec3 d = fetchC(ip + ivec2(-1, 0), maxC);
  vec3 f = fetchC(ip + ivec2(1, 0), maxC);
  vec3 h = fetchC(ip + ivec2(0, 1), maxC);
  vec3 e = center.rgb;

  vec3 mn = min(min(b, d), min(f, h));
  vec3 mx = max(max(b, d), max(f, h));
  float peak = -1.0 / mix(8.0, 5.0, clamp(1.0 - u_sharpness * 0.5, 0.0, 1.0));
  vec3 limit = clamp(min(mn, 1.0 - mx) / max(vec3(1e-4), 4.0 * max(mx, 1e-4)), 0.0, 1.0);
  float w = clamp(max(max(limit.r, limit.g), limit.b) * peak, -0.1875, 0.0);
  vec3 outRgb = (w * (b + d + f + h) + e) / (1.0 + 4.0 * w);
  outColor = vec4(clamp(outRgb, 0.0, 1.0), center.a);
}`;
}

export class GpuReliefLayer implements maplibregl.CustomLayerInterface {
  public readonly id: string;
  public readonly type = 'custom' as const;
  public readonly renderingMode = '2d' as const;
  public terrainTileRevision = 1;

  private map: maplibregl.Map | null = null;
  private demCfg: DemSourceConfig;
  private uniforms: GpuReliefUniformState;
  private program: WebGLProgram | null = null;
  private easuProgram: WebGLProgram | null = null;
  private rcasProgram: WebGLProgram | null = null;
  private quadVbo: WebGLBuffer | null = null;
  private hasWebGL2 = false;
  private activeRenderPath: 'terrain-tile' | 'fallback' | 'inactive' = 'inactive';
  private activeImageryMaxZoom: number | null = null;
  private currentZoom = 0;
  private fsr1State: Fsr1ActivationState = { active: false, scale: 1.0, sharpness: 0.0 };

  constructor(
    id = 'terrazim-gpu-relief-layer',
    demCfg: DemSourceConfig = MAPBOX_DEM_DEFAULTS,
    initialUniforms?: Partial<GpuReliefUniformState>,
  ) {
    this.id = id;
    this.demCfg = { ...demCfg };
    this.uniforms = {
      mode: 'topo_sun',
      themeMode: 'day',
      sunAzimuthDeg: 315,
      sunElevationDeg: 35,
      exaggeration: 2.0,
      multiDir: true,
      castShadows: false,
      minElevM: 0,
      maxElevM: 3000,
      waterOnly: false,
      landOnly: false,
      marinePalette: 'spectrum',
      marineMinDepthM: 0,
      marineMaxDepthM: 60,
      marineExag: 2.0,
      marineOpacity: 0.9,
      safetyContourM: 0,
      shallowContourM: 2,
      deepContourM: 10,
      contourIntervalM: 0,
      useUncertainty: true,
      s98MaskEnabled: false,
      fsr1Enabled: false,
      dayPansharpen: false,
      pansharpenStrength: 0.65,
      ...(initialUniforms ?? {}),
    };
  }

  public getActiveRenderPath(): 'terrain-tile' | 'fallback' | 'inactive' {
    return this.activeRenderPath;
  }

  public setDemConfig(cfg: DemSourceConfig): void {
    this.demCfg = { ...cfg };
    this.terrainTileRevision += 1;
    this.map?.triggerRepaint();
  }

  public setUniforms(patch: Partial<GpuReliefUniformState>): void {
    this.uniforms = { ...this.uniforms, ...patch };
    if (patch.fsr1Enabled !== undefined) {
      this.fsr1State = shouldActivateFsr1({
        enabled: this.uniforms.fsr1Enabled,
        zoom: this.currentZoom,
        activeImageryMaxZoom: this.activeImageryMaxZoom,
      });
    }
    this.terrainTileRevision += 1;
    this.map?.triggerRepaint();
  }

  public getUniforms(): GpuReliefUniformState {
    return { ...this.uniforms };
  }

  public updateFsr1ForZoom(zoom: number, activeImageryMaxZoom: number | null): Fsr1ActivationState {
    this.currentZoom = zoom;
    this.activeImageryMaxZoom = activeImageryMaxZoom;
    const prev = this.fsr1State;
    const next = shouldActivateFsr1({
      enabled: this.uniforms.fsr1Enabled,
      zoom,
      activeImageryMaxZoom,
    });
    this.fsr1State = next;
    if (prev.active !== next.active || Math.abs(prev.scale - next.scale) > 0.02) {
      this.map?.triggerRepaint();
    }
    return next;
  }

  public getFsr1State(): Fsr1ActivationState & {
    enabled: boolean;
    activeImageryMaxZoom: number | null;
    programsReady: boolean;
  } {
    return {
      ...this.fsr1State,
      enabled: this.uniforms.fsr1Enabled,
      activeImageryMaxZoom: this.activeImageryMaxZoom,
      programsReady: Boolean(this.easuProgram && this.rcasProgram),
    };
  }

  public onAdd(map: maplibregl.Map, gl: WebGLRenderingContext | WebGL2RenderingContext): void {
    this.map = map;
    this.hasWebGL2 = typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext;
    if (!this.hasWebGL2) {
      this.activeRenderPath = 'fallback';
      return;
    }
    const gl2 = gl as WebGL2RenderingContext;
    gl2.pixelStorei(gl2.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    const vs = this.compileShader(gl2, gl2.VERTEX_SHADER, buildGpuReliefVertexShader());
    const fs = this.compileShader(
      gl2,
      gl2.FRAGMENT_SHADER,
      buildGpuReliefFragmentShader({ terrainEncoding: this.demCfg.terrainEncoding }),
    );
    if (!vs || !fs) {
      if (vs) gl2.deleteShader(vs);
      if (fs) gl2.deleteShader(fs);
      this.activeRenderPath = 'fallback';
      return;
    }
    const prog = gl2.createProgram();
    if (!prog) {
      gl2.deleteShader(vs);
      gl2.deleteShader(fs);
      this.activeRenderPath = 'fallback';
      return;
    }
    gl2.attachShader(prog, vs);
    gl2.attachShader(prog, fs);
    gl2.linkProgram(prog);
    gl2.deleteShader(vs);
    gl2.deleteShader(fs);
    if (!gl2.getProgramParameter(prog, gl2.LINK_STATUS)) {
      gl2.deleteProgram(prog);
      this.activeRenderPath = 'fallback';
      return;
    }
    this.program = prog;
    this.easuProgram = this.linkShaderProgram(gl2, buildGpuReliefVertexShader(), buildFsr1EasuFragmentShader());
    this.rcasProgram = this.linkShaderProgram(gl2, buildGpuReliefVertexShader(), buildFsr1RcasFragmentShader());
    this.quadVbo = gl2.createBuffer();
    if (this.quadVbo) {
      gl2.bindBuffer(gl2.ARRAY_BUFFER, this.quadVbo);
      gl2.bufferData(
        gl2.ARRAY_BUFFER,
        new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
        gl2.STATIC_DRAW,
      );
    }
    this.activeRenderPath = 'terrain-tile';
  }

  public onRemove(_map: maplibregl.Map, gl: WebGLRenderingContext | WebGL2RenderingContext): void {
    if (this.quadVbo) gl.deleteBuffer(this.quadVbo);
    if (this.program) gl.deleteProgram(this.program);
    if (this.easuProgram) gl.deleteProgram(this.easuProgram);
    if (this.rcasProgram) gl.deleteProgram(this.rcasProgram);
    this.quadVbo = null;
    this.program = null;
    this.easuProgram = null;
    this.rcasProgram = null;
    this.map = null;
    this.activeRenderPath = 'inactive';
  }

  /**
   * MapLibre v6.23.1 experimental hook: renders per-tile relief directly into
   * the terrain tile framebuffer without CPU Sobel/PNG churn.
   */
  public renderToTerrainTile(
    gl: WebGL2RenderingContext,
    options: maplibregl.CustomTerrainRenderInput,
  ): void {
    if (!this.program || !this.quadVbo || !options) return;
    this.activeRenderPath = 'terrain-tile';
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    gl.useProgram(this.program);
    const set1f = (name: string, val: number) => {
      const loc = gl.getUniformLocation(this.program!, name);
      if (loc) gl.uniform1f(loc, val);
    };
    const set2f = (name: string, a: number, b: number) => {
      const loc = gl.getUniformLocation(this.program!, name);
      if (loc) gl.uniform2f(loc, a, b);
    };
    set2f('u_texSize', this.demCfg.paddedSize, this.demCfg.paddedSize);
    set1f('u_tileHaloPx', this.demCfg.tileHaloPx);
    set1f('u_redFactor', this.demCfg.redFactor);
    set1f('u_greenFactor', this.demCfg.greenFactor);
    set1f('u_blueFactor', this.demCfg.blueFactor);
    set1f('u_baseShift', this.demCfg.baseShift);
    set1f('u_hasUncertainty', this.demCfg.hasUncertaintyBand ? 1.0 : 0.0);
    set1f('u_uncertaintyStepM', this.demCfg.uncertaintyStepM);
    set1f('u_exag', this.uniforms.exaggeration);
    set1f('u_sunAzDeg', this.uniforms.sunAzimuthDeg);
    set1f('u_sunElDeg', this.uniforms.sunElevationDeg);
    set1f('u_multiDir', this.uniforms.multiDir ? 1.0 : 0.0);
    set1f('u_castShadows', this.uniforms.castShadows ? 1.0 : 0.0);
    set1f(
      'u_themeMode',
      this.uniforms.themeMode === 'red-light' ? 2.0 : this.uniforms.themeMode === 'dim-night' ? 1.0 : 0.0,
    );
    set1f('u_waterOnly', this.uniforms.waterOnly ? 1.0 : 0.0);
    set1f('u_minRangeM', this.uniforms.minElevM);
    set1f('u_maxRangeM', this.uniforms.maxElevM);
    set1f('u_contourIntervalM', this.uniforms.contourIntervalM);
    set1f('u_safetyContourM', this.uniforms.safetyContourM);
    set1f('u_useUncertainty', this.uniforms.useUncertainty ? 1.0 : 0.0);
    set1f('u_s98MaskEnabled', this.uniforms.s98MaskEnabled ? 1.0 : 0.0);
    set1f('u_pixelSizeM', Math.max(0.5, 40075016.686 / (256 * Math.pow(2, options.tileID.canonical.z))));
  }

  public render(): void {
    // Native color-relief + hillshade layers handle primary rendering;
    // renderToTerrainTile executes per-tile when invoked by MapLibre v6.23.1.
  }

  private compileShader(
    gl: WebGL2RenderingContext,
    type: number,
    src: string,
  ): WebGLShader | null {
    const sh = gl.createShader(type);
    if (!sh) return null;
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      gl.deleteShader(sh);
      return null;
    }
    return sh;
  }

  private linkShaderProgram(
    gl: WebGL2RenderingContext,
    vsSrc: string,
    fsSrc: string,
  ): WebGLProgram | null {
    const vs = this.compileShader(gl, gl.VERTEX_SHADER, vsSrc);
    const fs = this.compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
    if (!vs || !fs) {
      if (vs) gl.deleteShader(vs);
      if (fs) gl.deleteShader(fs);
      return null;
    }
    const prog = gl.createProgram();
    if (!prog) {
      gl.deleteShader(vs);
      gl.deleteShader(fs);
      return null;
    }
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      gl.deleteProgram(prog);
      return null;
    }
    return prog;
  }
}

/**
 * Post-imagery WebGL2 spatial AMD FSR 1 (EASU + RCAS) overzoom layer.
 * Uses strictly 4x texelFetch() (NO textureGather()) for Safari/WKWebView safety.
 * Automatically activates when enabled AND map zoom > activeImageryMaxZoom;
 * strict zero-cost no-op at <= 1.0x zoom.
 */
export class Fsr1OverzoomLayer implements maplibregl.CustomLayerInterface {
  public readonly id: string;
  public readonly type = 'custom' as const;
  public readonly renderingMode = '2d' as const;

  private map: maplibregl.Map | null = null;
  private easuProgram: WebGLProgram | null = null;
  private rcasProgram: WebGLProgram | null = null;
  private quadVbo: WebGLBuffer | null = null;
  private inTex: WebGLTexture | null = null;
  private easuTex: WebGLTexture | null = null;
  private inFbo: WebGLFramebuffer | null = null;
  private easuFbo: WebGLFramebuffer | null = null;
  private inW = 0;
  private inH = 0;
  private outW = 0;
  private outH = 0;
  private enabled = false;
  private imageryVisible = false;
  private activeImageryMaxZoom: number | null = null;
  private currentZoom = 0;
  private state: Fsr1ActivationState = { active: false, scale: 1.0, sharpness: 0.0 };
  private lastPassExecuted = false;

  constructor(id = 'terrazim-imagery-fsr1-layer', enabled = false) {
    this.id = id;
    this.enabled = enabled;
  }

  public setEnabled(enabled: boolean): Fsr1ActivationState {
    this.enabled = enabled;
    return this.recompute();
  }

  public setImageryVisible(visible: boolean): Fsr1ActivationState {
    this.imageryVisible = visible;
    return this.recompute();
  }

  public updateForZoom(zoom: number, activeImageryMaxZoom: number | null): Fsr1ActivationState {
    this.currentZoom = zoom;
    this.activeImageryMaxZoom = activeImageryMaxZoom;
    return this.recompute();
  }

  public getState(): Fsr1ActivationState & {
    enabled: boolean;
    imageryVisible: boolean;
    activeImageryMaxZoom: number | null;
    lastPassExecuted: boolean;
  } {
    return {
      ...this.state,
      enabled: this.enabled,
      imageryVisible: this.imageryVisible,
      activeImageryMaxZoom: this.activeImageryMaxZoom,
      lastPassExecuted: this.lastPassExecuted,
    };
  }

  private recompute(): Fsr1ActivationState {
    const prev = this.state;
    const next = shouldActivateFsr1({
      enabled: this.enabled && this.imageryVisible,
      zoom: this.currentZoom,
      activeImageryMaxZoom: this.activeImageryMaxZoom,
    });
    this.state = next;
    if (!next.active) {
      this.lastPassExecuted = false;
    }
    if (prev.active !== next.active || Math.abs(prev.scale - next.scale) > 0.02) {
      this.map?.triggerRepaint();
    }
    return next;
  }

  public onAdd(map: maplibregl.Map, gl: WebGLRenderingContext | WebGL2RenderingContext): void {
    this.map = map;
    if (typeof WebGL2RenderingContext === 'undefined' || !(gl instanceof WebGL2RenderingContext)) {
      return;
    }
    const vsSrc = buildGpuReliefVertexShader();
    this.easuProgram = this.linkProgram(gl, vsSrc, buildFsr1EasuFragmentShader());
    this.rcasProgram = this.linkProgram(gl, vsSrc, buildFsr1RcasFragmentShader());
    this.quadVbo = gl.createBuffer();
    if (this.quadVbo) {
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quadVbo);
      gl.bufferData(
        gl.ARRAY_BUFFER,
        new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
        gl.STATIC_DRAW,
      );
    }
  }

  public onRemove(_map: maplibregl.Map, gl: WebGLRenderingContext | WebGL2RenderingContext): void {
    if (this.quadVbo) gl.deleteBuffer(this.quadVbo);
    if (this.easuProgram) gl.deleteProgram(this.easuProgram);
    if (this.rcasProgram) gl.deleteProgram(this.rcasProgram);
    if (this.inTex) gl.deleteTexture(this.inTex);
    if (this.easuTex) gl.deleteTexture(this.easuTex);
    if (this.inFbo) gl.deleteFramebuffer(this.inFbo);
    if (this.easuFbo) gl.deleteFramebuffer(this.easuFbo);
    this.quadVbo = null;
    this.easuProgram = null;
    this.rcasProgram = null;
    this.inTex = null;
    this.easuTex = null;
    this.inFbo = null;
    this.easuFbo = null;
    this.inW = this.inH = this.outW = this.outH = 0;
    this.map = null;
  }

  public render(gl: WebGLRenderingContext | WebGL2RenderingContext): void {
    if (
      !this.state.active ||
      this.state.scale <= 1.0 ||
      !this.easuProgram ||
      !this.rcasProgram ||
      !this.quadVbo ||
      typeof WebGL2RenderingContext === 'undefined' ||
      !(gl instanceof WebGL2RenderingContext)
    ) {
      this.lastPassExecuted = false;
      return;
    }

    const viewport = gl.getParameter(gl.VIEWPORT) as Int32Array;
    const outW = viewport[2];
    const outH = viewport[3];
    if (outW < 4 || outH < 4) {
      this.lastPassExecuted = false;
      return;
    }
    const factor = Math.max(1.05, Math.min(2.5, this.state.scale));
    const inW = Math.max(2, Math.round(outW / factor));
    const inH = Math.max(2, Math.round(outH / factor));

    const prevFbo = gl.getParameter(gl.FRAMEBUFFER_BINDING) as WebGLFramebuffer | null;
    const prevProgram = gl.getParameter(gl.CURRENT_PROGRAM) as WebGLProgram | null;
    const prevActiveTex = gl.getParameter(gl.ACTIVE_TEXTURE) as number;
    const prevTex2d = gl.getParameter(gl.TEXTURE_BINDING_2D) as WebGLTexture | null;
    const prevArrayBuf = gl.getParameter(gl.ARRAY_BUFFER_BINDING) as WebGLBuffer | null;
    const prevBlend = gl.isEnabled(gl.BLEND);
    const prevDepth = gl.isEnabled(gl.DEPTH_TEST);

    try {
      this.ensureTargets(gl, inW, inH, outW, outH);
      if (!this.inFbo || !this.easuFbo || !this.inTex || !this.easuTex) {
        this.lastPassExecuted = false;
        return;
      }

      // Downsample current framebuffer (prevFbo) into logical input resolution (inW x inH)
      // so EASU 4x texelFetch reconstructs edges across the full viewport without corner cropping.
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, prevFbo);
      gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.inFbo);
      if (gl.checkFramebufferStatus(gl.DRAW_FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
        this.lastPassExecuted = false;
        return;
      }
      gl.blitFramebuffer(0, 0, outW, outH, 0, 0, inW, inH, gl.COLOR_BUFFER_BIT, gl.LINEAR);

      gl.disable(gl.BLEND);
      gl.disable(gl.DEPTH_TEST);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quadVbo);

      // Pass 1: EASU (inTex -> easuFbo)
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.easuFbo);
      if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
        this.lastPassExecuted = false;
        return;
      }
      gl.viewport(0, 0, outW, outH);
      gl.useProgram(this.easuProgram);
      const easuPos = gl.getAttribLocation(this.easuProgram, 'a_pos');
      if (easuPos >= 0) {
        gl.enableVertexAttribArray(easuPos);
        gl.vertexAttribPointer(easuPos, 2, gl.FLOAT, false, 0, 0);
      }
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.inTex);
      const uInputTex = gl.getUniformLocation(this.easuProgram, 'u_inputTex');
      const uInputSize = gl.getUniformLocation(this.easuProgram, 'u_inputSize');
      const uOutSize1 = gl.getUniformLocation(this.easuProgram, 'u_outputSize');
      if (uInputTex) gl.uniform1i(uInputTex, 0);
      if (uInputSize) gl.uniform2f(uInputSize, inW, inH);
      if (uOutSize1) gl.uniform2f(uOutSize1, outW, outH);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

      // Pass 2: RCAS (easuTex -> prevFbo)
      gl.bindFramebuffer(gl.FRAMEBUFFER, prevFbo);
      gl.viewport(viewport[0], viewport[1], outW, outH);
      gl.useProgram(this.rcasProgram);
      const rcasPos = gl.getAttribLocation(this.rcasProgram, 'a_pos');
      if (rcasPos >= 0) {
        gl.enableVertexAttribArray(rcasPos);
        gl.vertexAttribPointer(rcasPos, 2, gl.FLOAT, false, 0, 0);
      }
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.easuTex);
      const uEasuTex = gl.getUniformLocation(this.rcasProgram, 'u_easuTex');
      const uOutSize2 = gl.getUniformLocation(this.rcasProgram, 'u_outputSize');
      const uSharpness = gl.getUniformLocation(this.rcasProgram, 'u_sharpness');
      if (uEasuTex) gl.uniform1i(uEasuTex, 0);
      if (uOutSize2) gl.uniform2f(uOutSize2, outW, outH);
      if (uSharpness) gl.uniform1f(uSharpness, this.state.sharpness);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      this.lastPassExecuted = true;
    } finally {
      gl.bindFramebuffer(gl.FRAMEBUFFER, prevFbo);
      gl.viewport(viewport[0], viewport[1], outW, outH);
      gl.useProgram(prevProgram);
      gl.activeTexture(prevActiveTex);
      gl.bindTexture(gl.TEXTURE_2D, prevTex2d);
      gl.bindBuffer(gl.ARRAY_BUFFER, prevArrayBuf);
      if (prevBlend) gl.enable(gl.BLEND);
      else gl.disable(gl.BLEND);
      if (prevDepth) gl.enable(gl.DEPTH_TEST);
      else gl.disable(gl.DEPTH_TEST);
    }
  }

  private ensureTargets(
    gl: WebGL2RenderingContext,
    inW: number,
    inH: number,
    outW: number,
    outH: number,
  ): void {
    const createColorTex = (w: number, h: number): WebGLTexture | null => {
      const tex = gl.createTexture();
      if (!tex) return null;
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      return tex;
    };

    if (this.inW !== inW || this.inH !== inH || !this.inTex || !this.inFbo) {
      if (this.inTex) gl.deleteTexture(this.inTex);
      if (this.inFbo) gl.deleteFramebuffer(this.inFbo);
      this.inTex = createColorTex(inW, inH);
      this.inFbo = gl.createFramebuffer();
      if (this.inTex && this.inFbo) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, this.inFbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.inTex, 0);
      }
      this.inW = inW;
      this.inH = inH;
    }

    if (this.outW !== outW || this.outH !== outH || !this.easuTex || !this.easuFbo) {
      if (this.easuTex) gl.deleteTexture(this.easuTex);
      if (this.easuFbo) gl.deleteFramebuffer(this.easuFbo);
      this.easuTex = createColorTex(outW, outH);
      this.easuFbo = gl.createFramebuffer();
      if (this.easuTex && this.easuFbo) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, this.easuFbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.easuTex, 0);
      }
      this.outW = outW;
      this.outH = outH;
    }
  }

  private linkProgram(
    gl: WebGL2RenderingContext,
    vsSrc: string,
    fsSrc: string,
  ): WebGLProgram | null {
    const compile = (type: number, src: string): WebGLShader | null => {
      const sh = gl.createShader(type);
      if (!sh) return null;
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        gl.deleteShader(sh);
        return null;
      }
      return sh;
    };
    const vs = compile(gl.VERTEX_SHADER, vsSrc);
    const fs = compile(gl.FRAGMENT_SHADER, fsSrc);
    if (!vs || !fs) {
      if (vs) gl.deleteShader(vs);
      if (fs) gl.deleteShader(fs);
      return null;
    }
    const prog = gl.createProgram();
    if (!prog) {
      gl.deleteShader(vs);
      gl.deleteShader(fs);
      return null;
    }
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      gl.deleteProgram(prog);
      return null;
    }
    return prog;
  }
}
