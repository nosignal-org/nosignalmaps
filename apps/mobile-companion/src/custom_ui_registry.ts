/**
 * Community Custom UI Registry, Validator & Offline QR Share Codec.
 *
 * Manages declarative `nosignalmaps.ui-profile.v1` / `openmapzim.ui-profile.v1`
 * UI profiles installed from:
 *   - Built-in / remote signed Community Directory (`directory.json`)
 *   - Creator-owned GitHub repositories (`owner/repo`, `owner/repo@ref`, or blob URL)
 *   - Direct HTTPS or LAN `.json` manifest URLs
 *   - Local `.json` file import
 *   - Compact offline QR codes (`nosignalmaps://ui?v=1&c=...`, `d=...`, `src=...`)
 *
 * Zero executable code loading — strictly App Store Guideline 2.5.2 compliant.
 */

import {
  computeContrastRatio,
  decodeProfileQrPayload,
  encodeProfileQrPayload,
  exportProfileJson,
  importProfileJson,
  NOSIGNAL_UI_PROFILE_SCHEMA,
  validateUiProfile,
  type UiProfile,
  type UiProfileBaseProfile,
  type UiProfileLandMode,
  type UiProfileLayerKey,
  type UiWidgetId,
} from '../../../viewer/src/tools/ui_profile';
import { normalizeMarinePresetId } from '../../../viewer/src/protocol/terrain_relief_proto';

export const DEFAULT_COMMUNITY_DIRECTORY_URL = 'https://ui.nosignalmaps.com/v1/directory.json';
export const OFFICIAL_COMMUNITY_DIRECTORY_HOST = 'ui.nosignalmaps.com';
const STORAGE_INSTALLED_KEY = 'nosignal.custom_uis.v1';
const STORAGE_DIR_CACHE_KEY = 'nosignal.custom_ui_dir_cache.v1';
const MAX_DIR_ENTRIES = 120;
const MAX_DIR_PAYLOAD_BYTES = 2 * 1024 * 1024;
// Standard ASN.1 DER SubjectPublicKeyInfo prefix for raw 32-byte Ed25519 keys.
const ED25519_SPKI_PREFIX = new Uint8Array([
  0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
]);

export interface DirectoryVerifyOptions {
  expectedPubkeyHex?: string;
  requireSignature?: boolean;
  minDirectorySeq?: number;
}

export interface DirectoryVerifyResult {
  ok: boolean;
  verified: boolean;
  publisherPubkey?: string;
  directorySeq?: number;
  error?: string;
}

export function canonicalizeDirectoryPayload(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(canonicalizeDirectoryPayload);
  }
  if (value && typeof value === 'object') {
    const src = value as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const k of Object.keys(src).sort()) {
      out[k] = canonicalizeDirectoryPayload(src[k]);
    }
    return out;
  }
  return value;
}

function hexToBytesStrict(hex: string, expectedBytes: number): Uint8Array<ArrayBuffer> | null {
  const clean = hex.trim().toLowerCase();
  if (clean.length !== expectedBytes * 2 || !/^[0-9a-f]+$/.test(clean)) {
    return null;
  }
  const out = new Uint8Array(new ArrayBuffer(expectedBytes));
  for (let i = 0; i < expectedBytes; i += 1) {
    out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

function isOfficialDirectoryUrl(rawUrl: string): boolean {
  try {
    const u = new URL(rawUrl);
    return u.protocol === 'https:' && u.hostname.toLowerCase() === OFFICIAL_COMMUNITY_DIRECTORY_HOST;
  } catch {
    return false;
  }
}

/**
 * Verifies an Ed25519-signed UI Directory payload matching `nosignal-ui-directory/scripts/sign_directory.mjs`
 * and enforces monotonic `directorySeq` rollback protection.
 *
 * Fails closed whenever:
 *  - `requireSignature` or `expectedPubkeyHex` is set and signature metadata is missing/invalid
 *  - any signature field is present but malformed or verification fails
 *  - `directorySeq` is malformed or lower than `minDirectorySeq`
 *  - WebCrypto Ed25519 verification is unavailable in the runtime
 */
export async function verifyDirectorySignature(
  doc: unknown,
  options: DirectoryVerifyOptions = {},
): Promise<DirectoryVerifyResult> {
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) {
    return { ok: false, verified: false, error: 'Directory payload must be a JSON object.' };
  }
  const rec = doc as Record<string, unknown>;

  let directorySeq: number | undefined;
  if (rec.directorySeq !== undefined) {
    if (
      typeof rec.directorySeq !== 'number' ||
      !Number.isInteger(rec.directorySeq) ||
      !Number.isSafeInteger(rec.directorySeq) ||
      rec.directorySeq < 0
    ) {
      return { ok: false, verified: false, error: 'Invalid directorySeq in UI directory payload.' };
    }
    directorySeq = rec.directorySeq;
  }

  const minSeq = options.minDirectorySeq ?? 0;
  if (minSeq > 0) {
    if (directorySeq === undefined) {
      return {
        ok: false,
        verified: false,
        error: `Directory rollback protection rejected payload missing directorySeq (min ${minSeq}).`,
      };
    }
    if (directorySeq < minSeq) {
      return {
        ok: false,
        verified: false,
        error: `Directory rollback rejected: directorySeq ${directorySeq} < cached ${minSeq}.`,
      };
    }
  }

  const hasSigField =
    rec.signature !== undefined ||
    rec.signatureAlg !== undefined ||
    rec.publisherPubkey !== undefined;
  const expectedPubRaw = options.expectedPubkeyHex?.trim().toLowerCase();
  const requireSig = Boolean(options.requireSignature || expectedPubRaw);

  if (!requireSig && !hasSigField) {
    return { ok: true, verified: false, directorySeq };
  }

  if (typeof rec.signatureAlg !== 'string' || rec.signatureAlg.trim().toLowerCase() !== 'ed25519') {
    return { ok: false, verified: false, error: 'UI directory missing or unsupported signatureAlg (expected ed25519).' };
  }
  if (typeof rec.signature !== 'string') {
    return { ok: false, verified: false, error: 'UI directory missing Ed25519 signature.' };
  }
  const sigBytes = hexToBytesStrict(rec.signature, 64);
  if (!sigBytes) {
    return { ok: false, verified: false, error: 'UI directory signature must be 128 hex characters.' };
  }

  if (expectedPubRaw && !hexToBytesStrict(expectedPubRaw, 32)) {
    return { ok: false, verified: false, error: 'Pinned directory public key is not a valid 64-hex Ed25519 key.' };
  }

  const docPubRaw = typeof rec.publisherPubkey === 'string' ? rec.publisherPubkey.trim().toLowerCase() : '';
  if (docPubRaw && !hexToBytesStrict(docPubRaw, 32)) {
    return { ok: false, verified: false, error: 'UI directory publisherPubkey is not a valid 64-hex Ed25519 key.' };
  }
  if (expectedPubRaw && docPubRaw && expectedPubRaw !== docPubRaw) {
    return { ok: false, verified: false, error: 'UI directory publisherPubkey does not match pinned key.' };
  }

  const pubHex = expectedPubRaw || docPubRaw;
  if (!pubHex) {
    return { ok: false, verified: false, error: 'UI directory missing Ed25519 publisherPubkey.' };
  }
  const pubBytes = hexToBytesStrict(pubHex, 32);
  if (!pubBytes) {
    return { ok: false, verified: false, error: 'Invalid Ed25519 public key bytes.' };
  }

  const subtle = globalThis.crypto?.subtle;
  if (!subtle) {
    return { ok: false, verified: false, error: 'WebCrypto Ed25519 verification unavailable in this runtime.' };
  }

  const unsigned: Record<string, unknown> = { ...rec };
  delete unsigned.signature;
  delete unsigned.signatureAlg;
  delete unsigned.publisherPubkey;
  const canonicalJson = JSON.stringify(canonicalizeDirectoryPayload(unsigned));
  const payloadBytes = new TextEncoder().encode(canonicalJson);

  const spkiBytes = new Uint8Array(ED25519_SPKI_PREFIX.length + pubBytes.length);
  spkiBytes.set(ED25519_SPKI_PREFIX, 0);
  spkiBytes.set(pubBytes, ED25519_SPKI_PREFIX.length);

  try {
    const key = await subtle.importKey(
      'spki',
      spkiBytes,
      { name: 'Ed25519' },
      false,
      ['verify'],
    );
    const valid = await subtle.verify(
      { name: 'Ed25519' },
      key,
      sigBytes,
      payloadBytes,
    );
    if (!valid) {
      return { ok: false, verified: false, error: 'UI directory Ed25519 signature verification failed.' };
    }
    return { ok: true, verified: true, publisherPubkey: pubHex, directorySeq };
  } catch (err) {
    return {
      ok: false,
      verified: false,
      error: `UI directory Ed25519 verification error: ${err instanceof Error ? err.message : String(err)}`,
    };
  }
}

export type CustomUiSourceKind = 'directory' | 'github' | 'url' | 'file' | 'qr';

export interface InstalledCustomUi {
  id: string;
  profile: UiProfile;
  sourceKind: CustomUiSourceKind;
  sourceRef?: string;
  installedAtIso: string;
}

export interface CustomUiDirectoryEntry {
  id: string;
  name: string;
  version: string;
  author: string;
  description: string;
  tags: string[];
  repoRef?: string;
  manifestUrl?: string;
  profile: UiProfile;
}

export interface CustomUiInstallResult {
  ok: true;
  installed: InstalledCustomUi;
  warnings: string[];
}

export interface CustomUiInstallError {
  ok: false;
  errors: string[];
}

const VALID_BASE_SET = new Set<UiProfileBaseProfile>(['hiking', 'offroad', 'ham', 'marine', 'tactical']);
const LAYER_KEY_LIST: readonly UiProfileLayerKey[] = ['terrain', 'trails', 'imagery', 'marine', 'ham', 'streetzim'];

function makeStarterProfile(spec: {
  id: string;
  name: string;
  version: string;
  author: string;
  description: string;
  baseProfile: UiProfileBaseProfile;
  accent: string;
  accentContrast: string;
  bgPanel?: string;
  bgElevated?: string;
  border?: string;
  tags: string[];
  layers: Partial<Record<UiProfileLayerKey, boolean>>;
  widgets: UiWidgetId[];
  landMode?: UiProfileLandMode;
  marinePreset?: string;
  glovedMode?: boolean;
}): UiProfile {
  const candidate: UiProfile = {
    schema: NOSIGNAL_UI_PROFILE_SCHEMA,
    id: spec.id,
    name: spec.name,
    version: spec.version,
    author: spec.author,
    description: spec.description,
    baseProfile: spec.baseProfile,
    layers: spec.layers,
    ...(spec.marinePreset ? { marinePreset: normalizeMarinePresetId(spec.marinePreset) } : {}),
    tags: spec.tags,
    display: {
      defaultTheme: 'dim-night',
      oledMode: true,
      batterySaver: false,
      disableBackdropBlur: false,
    },
    touch: {
      glovedMode: spec.glovedMode ?? true,
      minTargetPx: (spec.glovedMode ?? true) ? 56 : 44,
    },
    tokens: {
      accent: spec.accent,
      accentContrast: spec.accentContrast,
      bgPanel: spec.bgPanel ?? '#0f1419',
      bgElevated: spec.bgElevated ?? '#18212a',
      border: spec.border ?? '#334155',
      textPrimary: '#f1f5f9',
      textMuted: '#cbd5e1',
      radiusPx: 12,
      fontScale: 1.0,
    },
    widgets: spec.widgets,
    defaults: {
      ...(spec.landMode ? { landMode: spec.landMode } : {}),
      convoyPinsVisible: spec.widgets.includes('convoy_toggle'),
      trailCardExpanded: false,
    },
  };
  const checked = validateUiProfile(candidate);
  if (!checked.valid || !checked.profile) {
    throw new Error(`Invalid built-in starter UI "${spec.id}": ${checked.errors.join('; ')}`);
  }
  return checked.profile;
}

export const STARTER_COMMUNITY_UIS: readonly CustomUiDirectoryEntry[] = [
  {
    id: 'sar-incident-command',
    name: 'SAR Incident Command',
    version: '1.0.0',
    author: 'NoSignalMaps Community',
    description: 'High-visibility amber search & rescue deck with convoy tracking, inclinometer, RF LOS shortcut, and full satellite/street/trail layers.',
    tags: ['sar', 'team', 'tactical'],
    repoRef: 'nosignalmaps/ui-directory',
    profile: makeStarterProfile({
      id: 'sar-incident-command',
      name: 'SAR Incident Command',
      version: '1.0.0',
      author: 'NoSignalMaps Community',
      description: 'High-visibility amber search & rescue deck with convoy tracking, inclinometer, RF LOS shortcut, and full satellite/street/trail layers.',
      baseProfile: 'tactical',
      accent: '#f59e0b',
      accentContrast: '#0b0f14',
      bgPanel: '#12110d',
      bgElevated: '#1d1a12',
      border: '#5c4516',
      tags: ['sar', 'team', 'tactical'],
      layers: { terrain: true, trails: true, imagery: true, streetzim: true, ham: true, marine: false },
      widgets: ['inclinometer', 'convoy_toggle', 'rf_los_shortcut', 'oled_red_light'],
      landMode: 'topo_sun',
      glovedMode: true,
    }),
  },
  {
    id: 'bluewater-offshore',
    name: 'Bluewater Offshore',
    version: '1.0.0',
    author: 'NoSignalMaps Community',
    description: 'Wet-hand helm deck tuned for deep drop-offs with shaded bathymetry, VHF Ch.16 shortcut, WMM25 compass, and red-light night watch.',
    tags: ['marine', 'offshore', 'helm'],
    repoRef: 'nosignalmaps/ui-directory',
    profile: makeStarterProfile({
      id: 'bluewater-offshore',
      name: 'Bluewater Offshore',
      version: '1.0.0',
      author: 'NoSignalMaps Community',
      description: 'Wet-hand helm deck tuned for deep drop-offs with shaded bathymetry, VHF Ch.16 shortcut, WMM25 compass, and red-light night watch.',
      baseProfile: 'marine',
      accent: '#06b6d4',
      accentContrast: '#041318',
      bgPanel: '#08131a',
      bgElevated: '#0f222d',
      border: '#1c4d63',
      tags: ['marine', 'offshore', 'helm'],
      layers: { marine: true, terrain: false, trails: false, imagery: false, ham: false, streetzim: false },
      widgets: ['marine_depth_card', 'vhf_ch16_shortcut', 'compass_wmm25', 'oled_red_light'],
      marinePreset: 'deep_dropoff',
      glovedMode: true,
    }),
  },
  {
    id: 'backcountry-ski-avy',
    name: 'Backcountry Ski & Avy',
    version: '1.0.0',
    author: 'NoSignalMaps Community',
    description: 'Gloved alpine tourer defaulting to slope-grade avalanche shading, solar aspect scrubber, trail cards, and WMM25 compass.',
    tags: ['ski', 'avalanche', 'hiking'],
    repoRef: 'nosignalmaps/ui-directory',
    profile: makeStarterProfile({
      id: 'backcountry-ski-avy',
      name: 'Backcountry Ski & Avy',
      version: '1.0.0',
      author: 'NoSignalMaps Community',
      description: 'Gloved alpine tourer defaulting to slope-grade avalanche shading, solar aspect scrubber, trail cards, and WMM25 compass.',
      baseProfile: 'hiking',
      accent: '#38bdf8',
      accentContrast: '#08131e',
      bgPanel: '#0b1219',
      bgElevated: '#13202c',
      border: '#2b4761',
      tags: ['ski', 'avalanche', 'hiking'],
      layers: { terrain: true, trails: true, imagery: false, marine: false, ham: false, streetzim: false },
      widgets: ['hazard_legend', 'trail_card', 'solar_shortcut', 'compass_wmm25'],
      landMode: 'slope_grade',
      glovedMode: true,
    }),
  },
  {
    id: 'overland-night-convoy',
    name: 'Overland Night Convoy',
    version: '1.0.0',
    author: 'NoSignalMaps Community',
    description: 'Dash-mounted 4×4 rig UI pairing pitch/roll inclinometer, MVUM chips, convoy pins, and true OLED night watch mode.',
    tags: ['overland', '4x4', 'convoy'],
    repoRef: 'nosignalmaps/ui-directory',
    profile: makeStarterProfile({
      id: 'overland-night-convoy',
      name: 'Overland Night Convoy',
      version: '1.0.0',
      author: 'NoSignalMaps Community',
      description: 'Dash-mounted 4×4 rig UI pairing pitch/roll inclinometer, MVUM chips, convoy pins, and true OLED night watch mode.',
      baseProfile: 'offroad',
      accent: '#f97316',
      accentContrast: '#140a04',
      bgPanel: '#120d0a',
      bgElevated: '#1e1510',
      border: '#5e3319',
      tags: ['overland', '4x4', 'convoy'],
      layers: { terrain: true, trails: true, imagery: true, streetzim: true, marine: false, ham: false },
      widgets: ['inclinometer', 'mvum_chips', 'convoy_toggle', 'oled_red_light'],
      landMode: 'topo_sun',
      glovedMode: true,
    }),
  },
  {
    id: 'bush-pilot-vfr',
    name: 'Bush Pilot VFR',
    version: '1.0.0',
    author: 'NoSignalMaps Community',
    description: 'Elevation-band cockpit view with attitude inclinometer, RF LOS shortcut, WMM25 heading compass, and offline cache pill.',
    tags: ['aviation', 'vfr', 'ham'],
    repoRef: 'nosignalmaps/ui-directory',
    profile: makeStarterProfile({
      id: 'bush-pilot-vfr',
      name: 'Bush Pilot VFR',
      version: '1.0.0',
      author: 'NoSignalMaps Community',
      description: 'Elevation-band cockpit view with attitude inclinometer, RF LOS shortcut, WMM25 heading compass, and offline cache pill.',
      baseProfile: 'ham',
      accent: '#eab308',
      accentContrast: '#141002',
      bgPanel: '#12120c',
      bgElevated: '#1d1c13',
      border: '#574e18',
      tags: ['aviation', 'vfr', 'ham'],
      layers: { terrain: true, imagery: true, trails: false, marine: false, ham: true, streetzim: false },
      widgets: ['inclinometer', 'rf_los_shortcut', 'compass_wmm25', 'cache_pill'],
      landMode: 'elev_band',
      glovedMode: true,
    }),
  },
];

function isPrivateOrLocalHost(hostname: string): boolean {
  let h = hostname.trim().toLowerCase();
  if (h.startsWith('[') && h.endsWith(']') && h.length >= 2) {
    h = h.slice(1, -1);
  }
  const pct = h.indexOf('%');
  if (pct >= 0) {
    h = h.slice(0, pct);
  }
  if (
    h === 'localhost' ||
    h === '127.0.0.1' ||
    h === '::1' ||
    h === '::ffff:127.0.0.1' ||
    h.endsWith('.local') ||
    h.endsWith('.lan') ||
    h.endsWith('.home.arpa')
  ) {
    return true;
  }
  if (h.includes(':')) {
    if (/^(fc|fd)[0-9a-f]{0,2}:/.test(h) || /^fe[89ab][0-9a-f]:/.test(h)) {
      return true;
    }
    if (h.startsWith('::ffff:')) {
      h = h.slice('::ffff:'.length);
    } else {
      return false;
    }
  }
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(h);
  if (!m) return false;
  const a = Number(m[1]);
  const b = Number(m[2]);
  return a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31);
}

export function isAllowedManifestUrl(rawUrl: string): boolean {
  try {
    const u = new URL(rawUrl);
    if (u.protocol === 'https:') return true;
    if (u.protocol === 'http:' && isPrivateOrLocalHost(u.hostname)) return true;
    return false;
  } catch {
    return false;
  }
}

const GH_SHORTHAND_RE = /^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)(?:@([A-Za-z0-9._\/-]+))?$/;

export function resolveCustomUiFetchCandidates(
  rawInput: string,
):
  | { candidates: string[]; canonicalRef: string; sourceKind: 'github' | 'url' }
  | { error: string } {
  const trimmed = rawInput.trim();
  if (!trimmed) return { error: 'Enter a GitHub repo (owner/repo), HTTPS URL, JSON, or nosignalmaps://ui link.' };

  // 1. GitHub shorthand: `owner/repo` or `owner/repo@ref`
  const shortMatch = GH_SHORTHAND_RE.exec(trimmed);
  if (shortMatch && !trimmed.includes('://')) {
    const [, owner, repoRaw, ref] = shortMatch;
    const repo = repoRaw.replace(/\.git$/i, '');
    const refs = ref ? [ref] : ['main', 'master'];
    const candidates: string[] = [];
    for (const r of refs) {
      candidates.push(`https://raw.githubusercontent.com/${owner}/${repo}/${r}/nosignal-ui.json`);
      candidates.push(`https://raw.githubusercontent.com/${owner}/${repo}/${r}/ui-profile.json`);
    }
    return {
      candidates,
      canonicalRef: ref ? `${owner}/${repo}@${ref}` : `${owner}/${repo}`,
      sourceKind: 'github',
    };
  }

  // 2. Full URL (GitHub repo/blob/raw or direct HTTPS / local LAN HTTP)
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { error: 'Invalid URL or GitHub repo. Use "owner/repo", an HTTPS URL, or a nosignalmaps://ui link.' };
  }

  const host = parsed.hostname.toLowerCase();
  if (parsed.protocol === 'http:' && !isPrivateOrLocalHost(host)) {
    return { error: 'Public HTTP URLs are blocked for security. Use HTTPS (or local LAN/mDNS HTTP).' };
  }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    return { error: `Unsupported protocol "${parsed.protocol}". Use HTTPS or nosignalmaps://ui.` };
  }

  if (host === 'github.com' || host === 'www.github.com') {
    const parts = parsed.pathname.split('/').filter(Boolean);
    if (parts.length < 2) {
      return { error: 'GitHub URL must include owner and repo (https://github.com/owner/repo).' };
    }
    const owner = parts[0];
    const repo = parts[1].replace(/\.git$/i, '');
    if (parts[2] === 'blob' && parts.length >= 5) {
      const ref = parts[3];
      const filePath = parts.slice(4).join('/');
      return {
        candidates: [`https://raw.githubusercontent.com/${owner}/${repo}/${ref}/${filePath}`],
        canonicalRef: `${owner}/${repo}@${ref}/${filePath}`,
        sourceKind: 'github',
      };
    }
    if (parts[2] === 'raw' && parts.length >= 5) {
      const ref = parts[3];
      const filePath = parts.slice(4).join('/');
      return {
        candidates: [`https://raw.githubusercontent.com/${owner}/${repo}/${ref}/${filePath}`],
        canonicalRef: `${owner}/${repo}@${ref}/${filePath}`,
        sourceKind: 'github',
      };
    }
    const explicitRef = parts[2] === 'tree' && parts[3] ? parts[3] : undefined;
    const refs = explicitRef ? [explicitRef] : ['main', 'master'];
    const candidates: string[] = [];
    for (const r of refs) {
      candidates.push(`https://raw.githubusercontent.com/${owner}/${repo}/${r}/nosignal-ui.json`);
      candidates.push(`https://raw.githubusercontent.com/${owner}/${repo}/${r}/ui-profile.json`);
    }
    return {
      candidates,
      canonicalRef: explicitRef ? `${owner}/${repo}@${explicitRef}` : `${owner}/${repo}`,
      sourceKind: 'github',
    };
  }

  return {
    candidates: [trimmed],
    canonicalRef: trimmed,
    sourceKind: host === 'raw.githubusercontent.com' ? 'github' : 'url',
  };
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

interface CompactUiPayload {
  i: string;
  n: string;
  v: string;
  a: string;
  b?: UiProfileBaseProfile;
  g?: 0 | 1;
  l?: UiProfileLandMode;
  m?: string;
  w?: UiWidgetId[];
  L?: UiProfileLayerKey[];
}

/**
 * Encodes a Custom UI profile into a compact offline QR URI (`nosignalmaps://ui?v=1&c=...`)
 * designed to stay comfortably below `qr_lite.ts`'s `MAX_QR_URI_BYTES` (520 B).
 */
export function encodeCompactCustomUiQr(profile: UiProfile): string {
  const enabledLayers: UiProfileLayerKey[] = [];
  if (profile.layers) {
    for (const k of LAYER_KEY_LIST) {
      if (profile.layers[k]) enabledLayers.push(k);
    }
  }
  const compact: CompactUiPayload = {
    i: profile.id,
    n: profile.name.slice(0, 48),
    v: profile.version,
    a: profile.tokens.accent,
    ...(profile.baseProfile ? { b: profile.baseProfile } : {}),
    g: profile.touch.glovedMode ? 1 : 0,
    ...(profile.defaults?.landMode ? { l: profile.defaults.landMode } : {}),
    ...(profile.marinePreset ? { m: normalizeMarinePresetId(profile.marinePreset) } : {}),
    ...(profile.widgets.length > 0 ? { w: profile.widgets.slice(0, 6) } : {}),
    ...(profile.layers ? { L: enabledLayers } : {}),
  };
  const bytes = new TextEncoder().encode(JSON.stringify(compact));
  return `nosignalmaps://ui?v=1&c=${bytesToBase64Url(bytes)}`;
}

export function encodeSourceCustomUiQr(sourceRef: string): string {
  return `nosignalmaps://ui?v=1&src=${encodeURIComponent(sourceRef.trim())}`;
}

export type DecodedCustomUiUri =
  | { kind: 'profile'; profile: UiProfile }
  | { kind: 'source'; sourceRef: string }
  | { kind: 'error'; errors: string[] };

export function decodeCustomUiUri(uri: string): DecodedCustomUiUri {
  const trimmed = uri.trim();
  const cMatch = /^(?:nosignalmaps|terrazim):\/\/ui\?v=1&c=([A-Za-z0-9_-]+)$/.exec(trimmed);
  if (cMatch) {
    try {
      const jsonText = new TextDecoder().decode(base64UrlToBytes(cMatch[1]));
      const raw = JSON.parse(jsonText) as Partial<CompactUiPayload>;
      if (!raw || typeof raw !== 'object') {
        return { kind: 'error', errors: ['Compact UI payload must be a JSON object'] };
      }
      const gloved = Boolean(raw.g);
      const layers: Partial<Record<UiProfileLayerKey, boolean>> | undefined = Array.isArray(raw.L)
        ? Object.fromEntries(LAYER_KEY_LIST.map((k) => [k, raw.L!.includes(k)]))
        : undefined;
      const expanded = {
        schema: NOSIGNAL_UI_PROFILE_SCHEMA,
        id: raw.i,
        name: raw.n,
        version: raw.v ?? '1.0.0',
        ...(raw.b && VALID_BASE_SET.has(raw.b) ? { baseProfile: raw.b } : {}),
        ...(layers ? { layers } : {}),
        ...(raw.m ? { marinePreset: normalizeMarinePresetId(raw.m) } : {}),
        display: {
          defaultTheme: 'dim-night' as const,
          oledMode: true,
          batterySaver: false,
          disableBackdropBlur: false,
        },
        touch: {
          glovedMode: gloved,
          minTargetPx: gloved ? 56 : 44,
        },
        tokens: {
          accent: raw.a ?? '#38c985',
          accentContrast: '#0b0f14',
          bgPanel: '#0f1419',
          bgElevated: '#18212a',
          border: '#334155',
          textPrimary: '#f1f5f9',
          textMuted: '#cbd5e1',
          radiusPx: 12,
          fontScale: 1.0,
        },
        widgets: Array.isArray(raw.w) ? raw.w : [],
        ...(raw.l ? { defaults: { landMode: raw.l } } : {}),
      };
      const res = validateUiProfile(expanded);
      if (!res.valid || !res.profile) {
        return { kind: 'error', errors: res.errors };
      }
      return { kind: 'profile', profile: res.profile };
    } catch (err) {
      return {
        kind: 'error',
        errors: [`Failed to decode compact UI QR: ${err instanceof Error ? err.message : String(err)}`],
      };
    }
  }

  const srcMatch = /^(?:nosignalmaps|terrazim):\/\/ui\?v=1&src=(.+)$/.exec(trimmed);
  if (srcMatch) {
    try {
      const ref = decodeURIComponent(srcMatch[1]).trim();
      if (!ref) return { kind: 'error', errors: ['Empty source reference in UI link'] };
      return { kind: 'source', sourceRef: ref };
    } catch {
      return { kind: 'error', errors: ['Invalid URL encoding in UI link'] };
    }
  }

  const fullRes = decodeProfileQrPayload(trimmed);
  if (fullRes.valid && fullRes.profile) {
    return { kind: 'profile', profile: fullRes.profile };
  }
  return { kind: 'error', errors: fullRes.errors };
}

export function buildProfileAccessibilityWarnings(profile: UiProfile): string[] {
  const warnings: string[] = [];
  const textRatio = computeContrastRatio(profile.tokens.textPrimary, profile.tokens.bgPanel);
  if (textRatio > 0 && textRatio < 4.5) {
    warnings.push(`Low text contrast (${textRatio.toFixed(1)}:1, WCAG AA recommends ≥ 4.5:1)`);
  }
  const accentRatio = computeContrastRatio(profile.tokens.accent, profile.tokens.bgPanel);
  if (accentRatio > 0 && accentRatio < 3.0) {
    warnings.push(`Low accent contrast (${accentRatio.toFixed(1)}:1, UI recommends ≥ 3.0:1)`);
  }
  return warnings;
}

export function buildStarterTemplateJson(baseProfile: UiProfileBaseProfile = 'hiking'): string {
  const defaultsByBase: Record<UiProfileBaseProfile, { layers: Partial<Record<UiProfileLayerKey, boolean>>; widgets: UiWidgetId[]; accent: string }> = {
    hiking: {
      layers: { terrain: true, trails: true, imagery: false, marine: false, ham: false, streetzim: false },
      widgets: ['trail_card', 'hazard_legend', 'solar_shortcut'],
      accent: '#2fd180',
    },
    offroad: {
      layers: { terrain: true, trails: true, imagery: true, marine: false, ham: false, streetzim: true },
      widgets: ['inclinometer', 'mvum_chips', 'convoy_toggle', 'oled_red_light'],
      accent: '#f97316',
    },
    ham: {
      layers: { terrain: true, trails: false, imagery: false, marine: false, ham: true, streetzim: false },
      widgets: ['rf_los_shortcut', 'solar_shortcut', 'compass_wmm25'],
      accent: '#eab308',
    },
    marine: {
      layers: { terrain: false, trails: false, imagery: false, marine: true, ham: false, streetzim: false },
      widgets: ['marine_depth_card', 'vhf_ch16_shortcut', 'compass_wmm25'],
      accent: '#38bdf8',
    },
    tactical: {
      layers: { terrain: true, trails: true, imagery: true, marine: false, ham: true, streetzim: true },
      widgets: ['inclinometer', 'convoy_toggle', 'rf_los_shortcut', 'oled_red_light'],
      accent: '#f59e0b',
    },
  };
  const d = defaultsByBase[baseProfile];
  const sample: UiProfile = {
    schema: NOSIGNAL_UI_PROFILE_SCHEMA,
    id: `my-custom-${baseProfile}`,
    name: `My ${baseProfile[0].toUpperCase()}${baseProfile.slice(1)} UI`,
    version: '1.0.0',
    author: 'Your Handle',
    description: 'Custom declarative NoSignalMaps UI profile — safe, offline-ready, shareable via GitHub or QR.',
    baseProfile,
    layers: d.layers,
    tags: [baseProfile, 'custom'],
    display: {
      defaultTheme: 'dim-night',
      oledMode: true,
      batterySaver: false,
      disableBackdropBlur: false,
    },
    touch: {
      glovedMode: true,
      minTargetPx: 56,
    },
    tokens: {
      accent: d.accent,
      accentContrast: '#0b0f14',
      bgPanel: '#0f1419',
      bgElevated: '#18212a',
      border: '#334155',
      textPrimary: '#f1f5f9',
      textMuted: '#cbd5e1',
      radiusPx: 12,
      fontScale: 1.0,
    },
    widgets: d.widgets,
    defaults: {
      landMode: baseProfile === 'hiking' ? 'topo_sun' : 'topo_sun',
      convoyPinsVisible: false,
      trailCardExpanded: false,
    },
  };
  return exportProfileJson(sample);
}

export { encodeProfileQrPayload, exportProfileJson };

export class CustomUiStore {
  private installed = new Map<string, InstalledCustomUi>();
  private cachedRemoteDir: CustomUiDirectoryEntry[] = [];
  private pinnedDirectoryPubkeyHex?: string;
  private lastDirectorySeqByUrl: Record<string, number> = {};
  private lastDirectoryPubkeyByUrl: Record<string, string> = {};

  constructor(options?: { expectedDirectoryPubkeyHex?: string }) {
    if (options?.expectedDirectoryPubkeyHex) {
      this.pinnedDirectoryPubkeyHex = options.expectedDirectoryPubkeyHex.trim().toLowerCase();
    }
    this.loadFromStorage();
  }

  setPinnedDirectoryPubkey(pubkeyHex: string | undefined): void {
    this.pinnedDirectoryPubkeyHex = pubkeyHex ? pubkeyHex.trim().toLowerCase() : undefined;
  }

  getLastDirectorySeq(directoryUrl = DEFAULT_COMMUNITY_DIRECTORY_URL): number {
    return this.lastDirectorySeqByUrl[directoryUrl.trim()] ?? 0;
  }

  private loadFromStorage(): void {
    if (typeof localStorage === 'undefined') return;
    try {
      const raw = localStorage.getItem(STORAGE_INSTALLED_KEY);
      if (raw) {
        const arr = JSON.parse(raw) as unknown;
        if (Array.isArray(arr)) {
          for (const item of arr) {
            if (!item || typeof item !== 'object') continue;
            const rec = item as Partial<InstalledCustomUi>;
            const check = validateUiProfile(rec.profile);
            if (!check.valid || !check.profile) continue;
            if (check.profile.marinePreset) {
              check.profile.marinePreset = normalizeMarinePresetId(check.profile.marinePreset);
            }
            this.installed.set(check.profile.id, {
              id: check.profile.id,
              profile: check.profile,
              sourceKind: rec.sourceKind ?? 'file',
              sourceRef: typeof rec.sourceRef === 'string' ? rec.sourceRef : undefined,
              installedAtIso: typeof rec.installedAtIso === 'string' ? rec.installedAtIso : new Date().toISOString(),
            });
          }
        }
      }
    } catch {
      // Ignore corrupt localStorage entries cleanly
    }

    try {
      const rawDir = localStorage.getItem(STORAGE_DIR_CACHE_KEY);
      if (rawDir) {
        const parsedObj = JSON.parse(rawDir) as unknown;
        const parsed = this.parseDirectoryPayload(parsedObj);
        if (parsed.length > 0) this.cachedRemoteDir = parsed;
        if (parsedObj && typeof parsedObj === 'object' && !Array.isArray(parsedObj)) {
          const meta = parsedObj as {
            lastSeqByUrl?: Record<string, unknown>;
            lastPubkeyByUrl?: Record<string, unknown>;
          };
          if (meta.lastSeqByUrl && typeof meta.lastSeqByUrl === 'object') {
            for (const [k, v] of Object.entries(meta.lastSeqByUrl)) {
              if (typeof v === 'number' && Number.isInteger(v) && v >= 0) {
                this.lastDirectorySeqByUrl[k] = v;
              }
            }
          }
          if (meta.lastPubkeyByUrl && typeof meta.lastPubkeyByUrl === 'object') {
            for (const [k, v] of Object.entries(meta.lastPubkeyByUrl)) {
              if (typeof v === 'string' && /^[0-9a-f]{64}$/i.test(v)) {
                this.lastDirectoryPubkeyByUrl[k] = v.toLowerCase();
              }
            }
          }
        }
      }
    } catch {
      // Ignore corrupt directory cache
    }
  }

  private persistInstalled(): void {
    if (typeof localStorage === 'undefined') return;
    try {
      localStorage.setItem(STORAGE_INSTALLED_KEY, JSON.stringify(Array.from(this.installed.values())));
    } catch {
      // Quota or privacy mode
    }
  }

  listInstalled(): InstalledCustomUi[] {
    return Array.from(this.installed.values()).sort((a, b) => a.profile.name.localeCompare(b.profile.name));
  }

  getById(id: string): InstalledCustomUi | undefined {
    return this.installed.get(id);
  }

  installProfile(
    profile: UiProfile,
    meta: { sourceKind: CustomUiSourceKind; sourceRef?: string },
  ): CustomUiInstallResult | CustomUiInstallError {
    const validated = validateUiProfile(profile);
    if (!validated.valid || !validated.profile) {
      return { ok: false, errors: validated.errors };
    }
    const clean = validated.profile;
    if (clean.marinePreset) {
      clean.marinePreset = normalizeMarinePresetId(clean.marinePreset);
    }
    const entry: InstalledCustomUi = {
      id: clean.id,
      profile: clean,
      sourceKind: meta.sourceKind,
      sourceRef: meta.sourceRef,
      installedAtIso: new Date().toISOString(),
    };
    this.installed.set(clean.id, entry);
    this.persistInstalled();
    return {
      ok: true,
      installed: entry,
      warnings: buildProfileAccessibilityWarnings(clean),
    };
  }

  removeById(id: string): boolean {
    const existed = this.installed.delete(id);
    if (existed) this.persistInstalled();
    return existed;
  }

  async installFromInput(
    rawInput: string,
    fetchImpl: typeof fetch = fetch,
  ): Promise<CustomUiInstallResult | CustomUiInstallError> {
    const trimmed = rawInput.trim();
    if (!trimmed) {
      return { ok: false, errors: ['Enter a GitHub repo, HTTPS URL, JSON manifest, or nosignalmaps://ui link.'] };
    }

    // 1. Raw JSON manifest pasted directly
    if (trimmed.startsWith('{')) {
      const parsed = importProfileJson(trimmed);
      if (!parsed.valid || !parsed.profile) {
        return { ok: false, errors: parsed.errors };
      }
      return this.installProfile(parsed.profile, { sourceKind: 'file' });
    }

    // 2. `nosignalmaps://ui?...` (or legacy `terrazim://ui?...`) link/QR
    if (/^(?:nosignalmaps|terrazim):\/\/ui\?/i.test(trimmed)) {
      const decoded = decodeCustomUiUri(trimmed);
      if (decoded.kind === 'error') {
        return { ok: false, errors: decoded.errors };
      }
      if (decoded.kind === 'profile') {
        return this.installProfile(decoded.profile, { sourceKind: 'qr', sourceRef: 'QR share' });
      }
      // `src=` pointer delegates to GitHub / HTTPS fetch below
      return this.fetchAndInstall(decoded.sourceRef, fetchImpl, 'qr');
    }

    // 3. GitHub shorthand / URL / direct manifest URL
    return this.fetchAndInstall(trimmed, fetchImpl);
  }

  private async fetchAndInstall(
    sourceInput: string,
    fetchImpl: typeof fetch,
    overrideSourceKind?: CustomUiSourceKind,
  ): Promise<CustomUiInstallResult | CustomUiInstallError> {
    const resolved = resolveCustomUiFetchCandidates(sourceInput);
    if ('error' in resolved) {
      return { ok: false, errors: [resolved.error] };
    }
    const attempts: string[] = [];
    for (const candidate of resolved.candidates) {
      try {
        const resp = await fetchImpl(candidate, { headers: { Accept: 'application/json' } });
        if (!resp.ok) {
          attempts.push(`${candidate}: HTTP ${resp.status}`);
          continue;
        }
        const text = await resp.text();
        if (text.length > 262_144) {
          return { ok: false, errors: ['UI manifest exceeds 256 KB safety limit.'] };
        }
        const parsed = importProfileJson(text);
        if (!parsed.valid || !parsed.profile) {
          return { ok: false, errors: parsed.errors };
        }
        return this.installProfile(parsed.profile, {
          sourceKind: overrideSourceKind ?? resolved.sourceKind,
          sourceRef: resolved.canonicalRef,
        });
      } catch (err) {
        attempts.push(`${candidate}: ${err instanceof Error ? err.message : String(err)}`);
      }
    }
    return {
      ok: false,
      errors: [
        `Could not load a valid UI manifest from "${resolved.canonicalRef}".`,
        ...attempts.slice(0, 2),
      ],
    };
  }

  private parseDirectoryPayload(raw: unknown): CustomUiDirectoryEntry[] {
    const list = Array.isArray(raw)
      ? raw
      : raw && typeof raw === 'object' && Array.isArray((raw as { entries?: unknown }).entries)
        ? (raw as { entries: unknown[] }).entries
        : [];
    const out: CustomUiDirectoryEntry[] = [];
    for (const item of list.slice(0, MAX_DIR_ENTRIES)) {
      if (!item || typeof item !== 'object') continue;
      const rec = item as Record<string, unknown>;
      const checked = validateUiProfile(rec.profile);
      if (!checked.valid || !checked.profile) continue;
      if (checked.profile.marinePreset) {
        checked.profile.marinePreset = normalizeMarinePresetId(checked.profile.marinePreset);
      }
      const manifestUrl =
        typeof rec.manifestUrl === 'string' && isAllowedManifestUrl(rec.manifestUrl)
          ? rec.manifestUrl
          : undefined;
      out.push({
        id: checked.profile.id,
        name: checked.profile.name,
        version: checked.profile.version,
        author: typeof rec.author === 'string' ? rec.author : (checked.profile.author ?? 'Community'),
        description:
          typeof rec.description === 'string'
            ? rec.description
            : (checked.profile.description ?? ''),
        tags: Array.isArray(rec.tags)
          ? rec.tags.filter((t): t is string => typeof t === 'string').slice(0, 6)
          : (checked.profile.tags ?? []),
        repoRef: typeof rec.repoRef === 'string' ? rec.repoRef : undefined,
        manifestUrl,
        profile: checked.profile,
      });
    }
    return out;
  }

  getDirectoryEntries(): CustomUiDirectoryEntry[] {
    const byId = new Map<string, CustomUiDirectoryEntry>();
    for (const starter of STARTER_COMMUNITY_UIS) {
      byId.set(starter.id, starter);
    }
    for (const remote of this.cachedRemoteDir) {
      byId.set(remote.id, remote);
    }
    return Array.from(byId.values());
  }

  async refreshDirectory(
    directoryUrl = DEFAULT_COMMUNITY_DIRECTORY_URL,
    fetchImpl: typeof fetch = fetch,
    verifyOptions?: DirectoryVerifyOptions,
  ): Promise<{
    ok: boolean;
    count: number;
    error?: string;
    fromCache?: boolean;
    verified?: boolean;
    directorySeq?: number;
  }> {
    const clean = directoryUrl.trim();
    if (!isAllowedManifestUrl(clean)) {
      return {
        ok: false,
        count: this.getDirectoryEntries().length,
        error: 'Directory URL must use HTTPS (or local LAN/mDNS HTTP).',
        fromCache: true,
      };
    }
    try {
      const resp = await fetchImpl(clean, { headers: { Accept: 'application/json' } });
      if (!resp.ok) {
        return {
          ok: false,
          count: this.getDirectoryEntries().length,
          error: `HTTP ${resp.status} — showing cached community UIs.`,
          fromCache: true,
        };
      }
      const rawText = await resp.text();
      if (rawText.length > MAX_DIR_PAYLOAD_BYTES) {
        return {
          ok: false,
          count: this.getDirectoryEntries().length,
          error: 'Directory payload exceeds 2 MB safety limit — showing cached community UIs.',
          fromCache: true,
        };
      }
      const data = JSON.parse(rawText) as unknown;

      const official = isOfficialDirectoryUrl(clean);
      const effectivePubkey =
        verifyOptions?.expectedPubkeyHex ??
        this.pinnedDirectoryPubkeyHex ??
        this.lastDirectoryPubkeyByUrl[clean];
      const requireSignature =
        verifyOptions?.requireSignature ?? (official || Boolean(effectivePubkey));
      const minDirectorySeq =
        verifyOptions?.minDirectorySeq ?? this.lastDirectorySeqByUrl[clean] ?? 0;

      const sigResult = await verifyDirectorySignature(data, {
        expectedPubkeyHex: effectivePubkey,
        requireSignature,
        minDirectorySeq,
      });
      if (!sigResult.ok) {
        return {
          ok: false,
          count: this.getDirectoryEntries().length,
          error: sigResult.error ?? 'Directory signature verification failed.',
          fromCache: true,
        };
      }

      const parsed = this.parseDirectoryPayload(data);
      if (parsed.length === 0) {
        return {
          ok: false,
          count: this.getDirectoryEntries().length,
          error: 'Directory returned no valid UI profiles — showing built-in community UIs.',
          fromCache: true,
        };
      }
      this.cachedRemoteDir = parsed;
      if (sigResult.directorySeq !== undefined) {
        this.lastDirectorySeqByUrl[clean] = Math.max(
          this.lastDirectorySeqByUrl[clean] ?? 0,
          sigResult.directorySeq,
        );
      }
      if (sigResult.verified && sigResult.publisherPubkey) {
        this.lastDirectoryPubkeyByUrl[clean] = sigResult.publisherPubkey;
      }
      if (typeof localStorage !== 'undefined') {
        try {
          localStorage.setItem(
            STORAGE_DIR_CACHE_KEY,
            JSON.stringify({
              entries: parsed,
              lastSeqByUrl: this.lastDirectorySeqByUrl,
              lastPubkeyByUrl: this.lastDirectoryPubkeyByUrl,
            }),
          );
        } catch {
          // Ignore quota error
        }
      }
      return {
        ok: true,
        count: this.getDirectoryEntries().length,
        verified: sigResult.verified,
        directorySeq: sigResult.directorySeq,
      };
    } catch (err) {
      return {
        ok: false,
        count: this.getDirectoryEntries().length,
        error: `Offline or unreachable (${err instanceof Error ? err.message : String(err)}) — showing built-in community UIs.`,
        fromCache: true,
      };
    }
  }
}
