/**
 * Pluggable declarative UI Profile engine (`openmapzim.ui-profile.v1`).
 *
 * Strictly declarative JSON/CSS custom-property configuration — zero executable
 * code loading, zero external requests, and full compatibility with offline
 * Kiwix WebViews and App Store Guideline 2.5.2.
 */

import ridgelineRaw from '../ui_profiles/ridgeline_backcountry.json';
import trailrigRaw from '../ui_profiles/trailrig_overland.json';
import hamFieldRaw from '../ui_profiles/ham_field.json';
import helmMarineRaw from '../ui_profiles/helm_marine.json';
import { normalizeMarinePresetId } from '../protocol/terrain_relief_proto';

export const UI_PROFILE_SCHEMA = 'openmapzim.ui-profile.v1' as const;
export const NOSIGNAL_UI_PROFILE_SCHEMA = 'nosignalmaps.ui-profile.v1' as const;
export type UiProfileSchema = typeof UI_PROFILE_SCHEMA | typeof NOSIGNAL_UI_PROFILE_SCHEMA;

export type UiProfileTheme = 'day' | 'dim-night' | 'red-light';
export type MvumFilterId = 'all' | '4x4' | 'high_clearance' | 'moto' | 'open_now';
export type UiProfileLandMode = 'topo_sun' | 'slope_grade' | 'elev_band' | 'lidar_mono';
export type UiProfileBaseProfile = 'hiking' | 'offroad' | 'ham' | 'marine' | 'tactical';
export type UiProfileLayerKey = 'terrain' | 'trails' | 'imagery' | 'marine' | 'ham' | 'streetzim';

export const REGISTERED_WIDGET_IDS = [
  'inclinometer',
  'mvum_chips',
  'convoy_toggle',
  'rf_los_shortcut',
  'oled_red_light',
  'trail_card',
  'hazard_legend',
  'solar_shortcut',
  'cache_pill',
  'oled_battery_saver',
  'marine_depth_card',
  'vhf_ch16_shortcut',
  'compass_wmm25',
] as const;

export type UiWidgetId = (typeof REGISTERED_WIDGET_IDS)[number];

export interface UiProfileDisplay {
  defaultTheme: UiProfileTheme;
  oledMode: boolean;
  batterySaver: boolean;
  disableBackdropBlur: boolean;
}

export interface UiProfileTouch {
  glovedMode: boolean;
  minTargetPx: number;
}

export interface UiProfileTokens {
  accent: string;
  accentContrast: string;
  bgPanel: string;
  bgElevated: string;
  border: string;
  textPrimary: string;
  textMuted: string;
  radiusPx: number;
  fontScale: number;
}

export interface TrailDifficultyPalette {
  easy: string;
  moderate: string;
  hard: string;
  extreme: string;
}

export interface SlopeHazardPalette {
  low: string;
  moderate: string;
  elevated: string;
  high: string;
  extreme: string;
}

export interface UiProfilePalettes {
  trailDifficulty?: TrailDifficultyPalette;
  slopeHazard?: SlopeHazardPalette;
}

export interface UiProfileDefaults {
  landMode?: UiProfileLandMode;
  mvumFilter?: MvumFilterId;
  castShadows?: boolean;
  convoyPinsVisible?: boolean;
  trailCardExpanded?: boolean;
}

export interface UiProfile {
  schema: UiProfileSchema;
  id: string;
  name: string;
  version: string;
  description?: string;
  author?: string;
  baseProfile?: UiProfileBaseProfile;
  layers?: Partial<Record<UiProfileLayerKey, boolean>>;
  marinePreset?: string;
  tags?: string[];
  display: UiProfileDisplay;
  touch: UiProfileTouch;
  tokens: UiProfileTokens;
  palettes?: UiProfilePalettes;
  widgets: UiWidgetId[];
  defaults?: UiProfileDefaults;
}

export interface UiProfileValidationResult {
  valid: boolean;
  profile?: UiProfile;
  errors: string[];
}

export interface NativeAttitudeReading {
  pitchDeg: number;
  rollDeg: number;
  headingDeg?: number;
  source?: string;
}

export interface NativeCacheInfo {
  packCount: number;
  totalBytes?: number;
  offlineReady: boolean;
}

export interface NativeConvoyPin {
  id: string;
  label: string;
  lon: number;
  lat: number;
  updatedAtIso?: string;
}

export interface OpenMapZimNativeBridge {
  getAttitude?: () => NativeAttitudeReading | null;
  getOfflineCacheInfo?: () => NativeCacheInfo | null;
  getConvoyPins?: () => NativeConvoyPin[];
  getBatteryPct?: () => number | null;
  triggerHaptic?: (style: 'light' | 'medium' | 'heavy') => void;
  onProfileChanged?: (profileId: string, schema: string) => void;
}

const SLUG_RE = /^[a-z0-9][a-z0-9_-]{1,47}$/;
const SEMVER_RE = /^\d+\.\d+\.\d+$/;
const HEX_COLOR_RE = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
const EXTERNAL_URL_RE = /(?:https?:\/\/|(?<![a-z0-9:])\/\/[a-z0-9.-]+)/i;
const DANGEROUS_CSS_RE = /(@import|url\s*\(|expression\s*\(|javascript:|<script|<\/style)/i;
const VALID_THEMES = new Set<UiProfileTheme>(['day', 'dim-night', 'red-light']);
const VALID_MVUM = new Set<MvumFilterId>(['all', '4x4', 'high_clearance', 'moto', 'open_now']);
const VALID_LAND_MODES = new Set<UiProfileLandMode>(['topo_sun', 'slope_grade', 'elev_band', 'lidar_mono']);
const VALID_WIDGETS = new Set<string>(REGISTERED_WIDGET_IDS);
const VALID_BASE_PROFILES = new Set<UiProfileBaseProfile>(['hiking', 'offroad', 'ham', 'marine', 'tactical']);
const VALID_LAYER_KEYS = new Set<UiProfileLayerKey>(['terrain', 'trails', 'imagery', 'marine', 'ham', 'streetzim']);
const MARINE_PRESET_RE = /^[a-z0-9_]{1,32}$/;
const TAG_RE = /^[a-z0-9-]{1,24}$/;

function scanStringsForForbidden(value: unknown, path: string, errors: string[]): void {
  if (typeof value === 'string') {
    if (EXTERNAL_URL_RE.test(value)) {
      errors.push(`${path}: external URLs are forbidden in air-gapped UI profiles`);
    }
    if (DANGEROUS_CSS_RE.test(value)) {
      errors.push(`${path}: unsafe CSS or script token rejected`);
    }
    return;
  }
  if (Array.isArray(value)) {
    value.forEach((item, idx) => scanStringsForForbidden(item, `${path}[${idx}]`, errors));
    return;
  }
  if (value && typeof value === 'object') {
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      scanStringsForForbidden(v, `${path}.${k}`, errors);
    }
  }
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === 'object' && !Array.isArray(v);
}

function checkHex(obj: Record<string, unknown>, key: string, path: string, errors: string[]): string {
  const val = obj[key];
  if (typeof val !== 'string' || !HEX_COLOR_RE.test(val)) {
    errors.push(`${path}.${key}: expected hex color (#RGB, #RRGGBB, or #RRGGBBAA)`);
    return '#000000';
  }
  return val;
}

export function validateUiProfile(raw: unknown): UiProfileValidationResult {
  const errors: string[] = [];
  if (!isRecord(raw)) {
    return { valid: false, errors: ['profile root must be a JSON object'] };
  }

  scanStringsForForbidden(raw, 'profile', errors);

  const schemaRaw = raw.schema;
  if (schemaRaw !== UI_PROFILE_SCHEMA && schemaRaw !== NOSIGNAL_UI_PROFILE_SCHEMA) {
    errors.push(`schema: must equal "${UI_PROFILE_SCHEMA}" or "${NOSIGNAL_UI_PROFILE_SCHEMA}"`);
  }
  const acceptedSchema: UiProfileSchema =
    schemaRaw === NOSIGNAL_UI_PROFILE_SCHEMA ? NOSIGNAL_UI_PROFILE_SCHEMA : UI_PROFILE_SCHEMA;

  const id = raw.id;
  if (typeof id !== 'string' || !SLUG_RE.test(id)) {
    errors.push('id: must match ^[a-z0-9][a-z0-9_-]{1,47}$');
  }

  const name = raw.name;
  if (typeof name !== 'string' || name.trim().length === 0 || name.length > 64) {
    errors.push('name: must be a non-empty string up to 64 characters');
  }

  const version = raw.version;
  if (typeof version !== 'string' || !SEMVER_RE.test(version)) {
    errors.push('version: must match semver X.Y.Z');
  }

  if (raw.description !== undefined && (typeof raw.description !== 'string' || raw.description.length > 240)) {
    errors.push('description: must be a string up to 240 characters');
  }
  if (raw.author !== undefined && (typeof raw.author !== 'string' || raw.author.length > 64)) {
    errors.push('author: must be a string up to 64 characters');
  }

  let baseProfile: UiProfileBaseProfile | undefined;
  if (raw.baseProfile !== undefined) {
    if (typeof raw.baseProfile !== 'string' || !VALID_BASE_PROFILES.has(raw.baseProfile as UiProfileBaseProfile)) {
      errors.push('baseProfile: must be one of "hiking", "offroad", "ham", "marine", or "tactical"');
    } else {
      baseProfile = raw.baseProfile as UiProfileBaseProfile;
    }
  }

  let layers: Partial<Record<UiProfileLayerKey, boolean>> | undefined;
  if (raw.layers !== undefined) {
    if (!isRecord(raw.layers)) {
      errors.push('layers: must be an object mapping layer keys to booleans');
    } else {
      layers = {};
      for (const [k, v] of Object.entries(raw.layers)) {
        if (!VALID_LAYER_KEYS.has(k as UiProfileLayerKey)) {
          errors.push(`layers.${k}: unknown layer key`);
          continue;
        }
        if (typeof v !== 'boolean') {
          errors.push(`layers.${k}: must be boolean`);
          continue;
        }
        layers[k as UiProfileLayerKey] = v;
      }
    }
  }

  let marinePreset: string | undefined;
  if (raw.marinePreset !== undefined) {
    if (typeof raw.marinePreset !== 'string' || !MARINE_PRESET_RE.test(raw.marinePreset)) {
      errors.push('marinePreset: must match ^[a-z0-9_]{1,32}$');
    } else {
      marinePreset = normalizeMarinePresetId(raw.marinePreset);
    }
  }

  let tags: string[] | undefined;
  if (raw.tags !== undefined) {
    if (!Array.isArray(raw.tags) || raw.tags.length > 6) {
      errors.push('tags: must be an array of up to 6 tag strings');
    } else {
      tags = [];
      for (const t of raw.tags) {
        if (typeof t !== 'string' || !TAG_RE.test(t)) {
          errors.push(`tags: invalid tag "${String(t)}" (expected ^[a-z0-9-]{1,24}$)`);
        } else if (!tags.includes(t)) {
          tags.push(t);
        }
      }
    }
  }

  let display: UiProfileDisplay = {
    defaultTheme: 'day',
    oledMode: false,
    batterySaver: false,
    disableBackdropBlur: false,
  };
  if (!isRecord(raw.display)) {
    errors.push('display: required object missing');
  } else {
    const dt = raw.display.defaultTheme;
    if (typeof dt !== 'string' || !VALID_THEMES.has(dt as UiProfileTheme)) {
      errors.push('display.defaultTheme: must be "day", "dim-night", or "red-light"');
    }
    for (const bk of ['oledMode', 'batterySaver', 'disableBackdropBlur'] as const) {
      if (typeof raw.display[bk] !== 'boolean') {
        errors.push(`display.${bk}: must be boolean`);
      }
    }
    display = {
      defaultTheme: dt as UiProfileTheme,
      oledMode: Boolean(raw.display.oledMode),
      batterySaver: Boolean(raw.display.batterySaver),
      disableBackdropBlur: Boolean(raw.display.disableBackdropBlur),
    };
  }

  let touch: UiProfileTouch = { glovedMode: false, minTargetPx: 44 };
  if (!isRecord(raw.touch)) {
    errors.push('touch: required object missing');
  } else {
    if (typeof raw.touch.glovedMode !== 'boolean') {
      errors.push('touch.glovedMode: must be boolean');
    }
    const mt = raw.touch.minTargetPx;
    if (typeof mt !== 'number' || !Number.isFinite(mt) || mt < 44 || mt > 96) {
      errors.push('touch.minTargetPx: must be a number between 44 and 96');
    }
    const effectiveMin = raw.touch.glovedMode ? Math.max(56, Number(mt) || 56) : Math.max(44, Number(mt) || 44);
    touch = { glovedMode: Boolean(raw.touch.glovedMode), minTargetPx: effectiveMin };
  }

  let tokens: UiProfileTokens = {
    accent: '#2fd180',
    accentContrast: '#07130d',
    bgPanel: '#0d1218',
    bgElevated: '#18212c',
    border: '#3b4e63',
    textPrimary: '#e8eef4',
    textMuted: '#b0c2d4',
    radiusPx: 10,
    fontScale: 1,
  };
  if (!isRecord(raw.tokens)) {
    errors.push('tokens: required object missing');
  } else {
    const t = raw.tokens;
    const radius = t.radiusPx;
    const scale = t.fontScale;
    if (typeof radius !== 'number' || !Number.isFinite(radius) || radius < 0 || radius > 24) {
      errors.push('tokens.radiusPx: must be a number between 0 and 24');
    }
    if (typeof scale !== 'number' || !Number.isFinite(scale) || scale < 0.85 || scale > 1.35) {
      errors.push('tokens.fontScale: must be a number between 0.85 and 1.35');
    }
    tokens = {
      accent: checkHex(t, 'accent', 'tokens', errors),
      accentContrast: checkHex(t, 'accentContrast', 'tokens', errors),
      bgPanel: checkHex(t, 'bgPanel', 'tokens', errors),
      bgElevated: checkHex(t, 'bgElevated', 'tokens', errors),
      border: checkHex(t, 'border', 'tokens', errors),
      textPrimary: checkHex(t, 'textPrimary', 'tokens', errors),
      textMuted: checkHex(t, 'textMuted', 'tokens', errors),
      radiusPx: typeof radius === 'number' ? radius : 10,
      fontScale: typeof scale === 'number' ? scale : 1,
    };
  }

  let palettes: UiProfilePalettes | undefined;
  if (raw.palettes !== undefined) {
    if (!isRecord(raw.palettes)) {
      errors.push('palettes: must be an object');
    } else {
      palettes = {};
      if (raw.palettes.trailDifficulty !== undefined) {
        if (!isRecord(raw.palettes.trailDifficulty)) {
          errors.push('palettes.trailDifficulty: must be an object');
        } else {
          const td = raw.palettes.trailDifficulty;
          palettes.trailDifficulty = {
            easy: checkHex(td, 'easy', 'palettes.trailDifficulty', errors),
            moderate: checkHex(td, 'moderate', 'palettes.trailDifficulty', errors),
            hard: checkHex(td, 'hard', 'palettes.trailDifficulty', errors),
            extreme: checkHex(td, 'extreme', 'palettes.trailDifficulty', errors),
          };
        }
      }
      if (raw.palettes.slopeHazard !== undefined) {
        if (!isRecord(raw.palettes.slopeHazard)) {
          errors.push('palettes.slopeHazard: must be an object');
        } else {
          const sh = raw.palettes.slopeHazard;
          palettes.slopeHazard = {
            low: checkHex(sh, 'low', 'palettes.slopeHazard', errors),
            moderate: checkHex(sh, 'moderate', 'palettes.slopeHazard', errors),
            elevated: checkHex(sh, 'elevated', 'palettes.slopeHazard', errors),
            high: checkHex(sh, 'high', 'palettes.slopeHazard', errors),
            extreme: checkHex(sh, 'extreme', 'palettes.slopeHazard', errors),
          };
        }
      }
    }
  }

  const widgets: UiWidgetId[] = [];
  if (!Array.isArray(raw.widgets)) {
    errors.push('widgets: required array missing');
  } else {
    const seen = new Set<string>();
    for (const w of raw.widgets) {
      if (typeof w !== 'string' || !VALID_WIDGETS.has(w)) {
        errors.push(`widgets: unknown widget id "${String(w)}"`);
        continue;
      }
      if (!seen.has(w)) {
        seen.add(w);
        widgets.push(w as UiWidgetId);
      }
    }
  }

  let defaults: UiProfileDefaults | undefined;
  if (raw.defaults !== undefined) {
    if (!isRecord(raw.defaults)) {
      errors.push('defaults: must be an object');
    } else {
      const d = raw.defaults;
      defaults = {};
      if (d.landMode !== undefined) {
        if (typeof d.landMode !== 'string' || !VALID_LAND_MODES.has(d.landMode as UiProfileLandMode)) {
          errors.push('defaults.landMode: invalid land mode');
        } else {
          defaults.landMode = d.landMode as UiProfileLandMode;
        }
      }
      if (d.mvumFilter !== undefined) {
        if (typeof d.mvumFilter !== 'string' || !VALID_MVUM.has(d.mvumFilter as MvumFilterId)) {
          errors.push('defaults.mvumFilter: invalid MVUM filter');
        } else {
          defaults.mvumFilter = d.mvumFilter as MvumFilterId;
        }
      }
      if (d.castShadows !== undefined) defaults.castShadows = Boolean(d.castShadows);
      if (d.convoyPinsVisible !== undefined) defaults.convoyPinsVisible = Boolean(d.convoyPinsVisible);
      if (d.trailCardExpanded !== undefined) defaults.trailCardExpanded = Boolean(d.trailCardExpanded);
    }
  }

  if (errors.length > 0) {
    return { valid: false, errors };
  }

  return {
    valid: true,
    profile: {
      schema: acceptedSchema,
      id: id as string,
      name: (name as string).trim(),
      version: version as string,
      description: typeof raw.description === 'string' ? raw.description : undefined,
      author: typeof raw.author === 'string' ? raw.author : undefined,
      ...(baseProfile ? { baseProfile } : {}),
      ...(layers ? { layers } : {}),
      ...(marinePreset ? { marinePreset } : {}),
      ...(tags ? { tags } : {}),
      display,
      touch,
      tokens,
      palettes,
      widgets,
      defaults,
    },
    errors: [],
  };
}

export function getNativeBridge(): OpenMapZimNativeBridge | null {
  const win = window as unknown as { OpenMapZimNative?: OpenMapZimNativeBridge };
  return win.OpenMapZimNative ?? null;
}

function parseHexRgb(hex: string): [number, number, number] | null {
  const clean = hex.trim().replace(/^#/, '');
  if (clean.length === 3) {
    const r = parseInt(clean[0] + clean[0], 16);
    const g = parseInt(clean[1] + clean[1], 16);
    const b = parseInt(clean[2] + clean[2], 16);
    return [r, g, b];
  }
  if (clean.length === 6 || clean.length === 8) {
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    return [r, g, b];
  }
  return null;
}

function relativeLuminance(rgb: [number, number, number]): number {
  const ch = rgb.map((c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
}

export function computeContrastRatio(fgHex: string, bgHex: string): number {
  const fg = parseHexRgb(fgHex);
  const bg = parseHexRgb(bgHex);
  if (!fg || !bg) return 0;
  const l1 = relativeLuminance(fg);
  const l2 = relativeLuminance(bg);
  const hi = Math.max(l1, l2);
  const lo = Math.min(l1, l2);
  return (hi + 0.05) / (lo + 0.05);
}

const TOKEN_VAR_NAMES = [
  '--ui-accent',
  '--ui-accent-contrast',
  '--ui-bg-panel',
  '--ui-bg-elevated',
  '--ui-border',
  '--ui-text-primary',
  '--ui-text-muted',
  '--ui-radius',
  '--ui-font-scale',
  '--ui-touch-min',
  '--ui-trail-easy',
  '--ui-trail-mod',
  '--ui-trail-hard',
  '--ui-trail-extreme',
  '--ui-hazard-low',
  '--ui-hazard-mod',
  '--ui-hazard-elev',
  '--ui-hazard-high',
  '--ui-hazard-ext',
] as const;

export function clearUiProfileTokens(): void {
  const body = document.body;
  for (const name of TOKEN_VAR_NAMES) {
    body.style.removeProperty(name);
  }
  delete body.dataset.uiProfile;
  delete body.dataset.glovedMode;
  delete body.dataset.oledMode;
  delete body.dataset.disableBlur;
}

const DAYLIGHT_PROFILE_ACCENTS: Readonly<Record<string, string>> = {
  'trailrig-overland': '#c2410c',
  'ridgeline-backcountry': '#047857',
  'helm-marine': '#0369a1',
  'ham-field': '#0f766e',
};

export function applyUiProfileTokens(
  profile: UiProfile | null,
  opts?: { forceOled?: boolean; batterySaver?: boolean; activeTheme?: UiProfileTheme },
): void {
  const body = document.body;
  if (!profile) {
    clearUiProfileTokens();
    return;
  }

  const effectiveTheme: UiProfileTheme = opts?.activeTheme ?? profile.display.defaultTheme;
  const isRedLight = effectiveTheme === 'red-light';
  const isDay = effectiveTheme === 'day';
  const effectiveOled = isDay
    ? false
    : Boolean(
        opts?.forceOled ||
          (profile.display.oledMode &&
            (opts?.batterySaver || isRedLight || effectiveTheme === 'dim-night')),
      );
  const effectiveNoBlur = isDay
    ? false
    : Boolean(profile.display.disableBackdropBlur || effectiveOled || opts?.batterySaver);
  const effectiveTouchMin = profile.touch.glovedMode
    ? Math.max(56, profile.touch.minTargetPx)
    : Math.max(44, profile.touch.minTargetPx);

  body.dataset.uiProfile = profile.id;
  body.dataset.theme = effectiveTheme;
  body.dataset.glovedMode = profile.touch.glovedMode ? 'true' : 'false';
  body.dataset.oledMode = effectiveOled ? 'true' : 'false';
  body.dataset.disableBlur = effectiveNoBlur ? 'true' : 'false';

  const bgPanel = effectiveOled
    ? '#000000'
    : isDay
      ? 'rgba(252, 250, 246, 0.94)'
      : profile.tokens.bgPanel;
  const bgElevated = effectiveOled
    ? '#000000'
    : isDay
      ? 'rgba(241, 245, 249, 0.96)'
      : profile.tokens.bgElevated;
  const accent = isRedLight
    ? '#f87171'
    : isDay
      ? (DAYLIGHT_PROFILE_ACCENTS[profile.id] ?? '#0f766e')
      : profile.tokens.accent;
  const accentContrast = isRedLight ? '#000000' : isDay ? '#ffffff' : profile.tokens.accentContrast;
  const border = isRedLight ? '#b91c1c' : isDay ? '#cbd5e1' : profile.tokens.border;
  const textPrimary = isRedLight ? '#fca5a5' : isDay ? '#0f172a' : profile.tokens.textPrimary;
  const textMuted = isRedLight ? '#f87171' : isDay ? '#475569' : profile.tokens.textMuted;

  body.style.setProperty('--ui-accent', accent);
  body.style.setProperty('--ui-accent-contrast', accentContrast);
  body.style.setProperty('--ui-bg-panel', bgPanel);
  body.style.setProperty('--ui-bg-elevated', bgElevated);
  body.style.setProperty('--ui-border', border);
  body.style.setProperty('--ui-text-primary', textPrimary);
  body.style.setProperty('--ui-text-muted', textMuted);
  body.style.setProperty('--ui-radius', `${profile.tokens.radiusPx}px`);
  body.style.setProperty('--ui-font-scale', String(profile.tokens.fontScale));
  body.style.setProperty('--ui-touch-min', `${effectiveTouchMin}px`);

  const td = profile.palettes?.trailDifficulty;
  body.style.setProperty('--ui-trail-easy', td?.easy ?? '#22c55e');
  body.style.setProperty('--ui-trail-mod', td?.moderate ?? '#38bdf8');
  body.style.setProperty('--ui-trail-hard', td?.hard ?? '#ef4444');
  body.style.setProperty('--ui-trail-extreme', td?.extreme ?? '#e2e8f0');

  const sh = profile.palettes?.slopeHazard;
  body.style.setProperty('--ui-hazard-low', sh?.low ?? '#34a853');
  body.style.setProperty('--ui-hazard-mod', sh?.moderate ?? '#f59e0b');
  body.style.setProperty('--ui-hazard-elev', sh?.elevated ?? '#f97316');
  body.style.setProperty('--ui-hazard-high', sh?.high ?? '#ef4444');
  body.style.setProperty('--ui-hazard-ext', sh?.extreme ?? '#bc1830');

  getNativeBridge()?.onProfileChanged?.(profile.id, profile.schema);
}

export function exportProfileJson(profile: UiProfile): string {
  return JSON.stringify(profile, null, 2);
}

export function importProfileJson(rawText: string): UiProfileValidationResult {
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawText);
  } catch (err) {
    return {
      valid: false,
      errors: [`invalid JSON: ${err instanceof Error ? err.message : String(err)}`],
    };
  }
  return validateUiProfile(parsed);
}

function bytesToBase64Url(bytes: Uint8Array): string {
  let bin = '';
  for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function base64UrlToBytes(b64u: string): Uint8Array {
  const padded = b64u.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((b64u.length + 3) % 4);
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

export function encodeProfileQrPayload(profile: UiProfile): string {
  const bytes = new TextEncoder().encode(JSON.stringify(profile));
  return `nosignalmaps://ui?v=1&d=${bytesToBase64Url(bytes)}`;
}

export function decodeProfileQrPayload(uri: string): UiProfileValidationResult {
  const trimmed = uri.trim();
  const match = /^(?:nosignalmaps|terrazim):\/\/ui\?v=1&d=([A-Za-z0-9_-]+)$/.exec(trimmed);
  if (!match) {
    return { valid: false, errors: ['URI must match nosignalmaps://ui?v=1&d=<base64url>'] };
  }
  try {
    const json = new TextDecoder().decode(base64UrlToBytes(match[1]));
    return importProfileJson(json);
  } catch (err) {
    return { valid: false, errors: [`failed to decode QR payload: ${err instanceof Error ? err.message : String(err)}`] };
  }
}

export function renderInclinometerSvg(pitchDeg: number, rollDeg: number): string {
  const clampedPitch = Math.max(-45, Math.min(45, pitchDeg));
  const clampedRoll = Math.max(-45, Math.min(45, rollDeg));
  const pitchOffset = (clampedPitch / 45) * 20;
  return (
    `<svg class="uip-incli-svg" viewBox="0 0 112 72" width="112" height="72" aria-hidden="true">` +
    `<rect x="1" y="1" width="110" height="70" rx="8" fill="none" stroke="currentColor" stroke-opacity="0.35" stroke-width="1.2"/>` +
    `<line x1="8" y1="36" x2="104" y2="36" stroke="currentColor" stroke-opacity="0.22" stroke-dasharray="3 3" stroke-width="1"/>` +
    `<g transform="translate(56 36) rotate(${(-clampedRoll).toFixed(1)}) translate(0 ${pitchOffset.toFixed(1)})">` +
    `<line x1="-38" y1="0" x2="38" y2="0" stroke="var(--ui-accent, #f87171)" stroke-width="2.2" stroke-linecap="round"/>` +
    `<circle cx="0" cy="0" r="3" fill="var(--ui-accent, #f87171)"/>` +
    `<line x1="-18" y1="-10" x2="18" y2="-10" stroke="currentColor" stroke-opacity="0.45" stroke-width="1"/>` +
    `<line x1="-18" y1="10" x2="18" y2="10" stroke="currentColor" stroke-opacity="0.45" stroke-width="1"/>` +
    `</g>` +
    `<path d="M46 36h6M60 36h6M56 26v4" stroke="var(--ui-text-primary, #fca5a5)" stroke-width="1.5" stroke-linecap="round"/>` +
    `</svg>`
  );
}

const builtinList: UiProfile[] = [];
for (const raw of [trailrigRaw, ridgelineRaw, hamFieldRaw, helmMarineRaw]) {
  const res = validateUiProfile(raw);
  if (res.valid && res.profile) {
    builtinList.push(res.profile);
  }
}

export const BUILTIN_UI_PROFILES: readonly UiProfile[] = builtinList;

export function getBuiltinUiProfile(id: string): UiProfile | undefined {
  return BUILTIN_UI_PROFILES.find((p) => p.id === id);
}
