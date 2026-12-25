import type { NoSignalNativeBridge } from './native_bridge';
import type { ZimStorageCatalog } from './zim_storage';

export const MAX_QR_URI_BYTES = 520;
export const INLINE_QR_PIVOT_BYTES = 260;
export const MAX_MANIFEST_BYTES = 4096;

export const MISSION_MANIFEST_SCHEMA = 'nosignalmaps.mission-manifest.v1';
export const MISSION_MANIFEST_SHARE_SCOPE = 'manifest_only';

export const QR_SCHEME_PRIMARY = 'nosignalmaps://m?v=1&d=';
export const QR_SCHEME_LEGACY = 'terrazim://m?v=1&d=';

export const MOBILE_IDLE_AUTO_STOP_SECONDS = 600;
export const MOBILE_MIN_BATTERY_PCT = 20;

export const ALLOWED_WIFI_SECURITY = ['WPA2', 'WPA3', 'WPA', 'nopass'] as const;
export const ALLOWED_AOI_MODES = ['full_pack', 'polygon', 'pace_bullseye'] as const;
export const ALLOWED_PACK_FORMATS = ['zim', 'mbtiles', 'tak_zip', 'gpx', 'kml'] as const;

const HEAVY_OPTIONAL_LAYERS = new Set(['imagery', 'streetzim', 'satellite', 'aerial']);
const HEAVY_PACK_BYTE_THRESHOLD = 250 * 1024 * 1024;

export type WifiSecurity = (typeof ALLOWED_WIFI_SECURITY)[number];

export interface WifiHotspotSpec {
  ssid: string;
  password: string;
  security: WifiSecurity;
}

export interface ParsedMissionDropQr {
  scheme: 'nosignalmaps' | 'terrazim';
  rawUri: string;
  uriBytes: number;
  iroh: string;
  m?: string;
  p?: Array<[number, number, number, number]>;
  w?: WifiHotspotSpec;
  s?: string;
  t?: string;
  n?: string;
  b?: [number, number, number, number];
  g?: string;
  l?: string[];
  z?: number;
  r?: string;
  wifiQrString?: string;
}

export interface MissionManifestAoi {
  mode: (typeof ALLOWED_AOI_MODES)[number];
  bbox?: [number, number, number, number];
  pace_locations?: Array<{
    role_idx: number;
    lat: number;
    lon: number;
    name?: string;
    rings_bitmask?: number;
  }>;
}

export interface MissionManifestPack {
  filename: string;
  format: (typeof ALLOWED_PACK_FORMATS)[number];
  blake3_root: string;
  size_bytes: number;
  layer?: string;
  required?: boolean;
  idx_blake3_root?: string;
  idx_filename?: string;
  idx_size_bytes?: number;
  url?: string;
  bounds?: [number, number, number, number];
}

export interface MissionManifestV1 {
  schema: string;
  manifest_version: number;
  mission_name: string;
  created_at: string;
  expires_at?: string;
  share_scope: string;
  aoi: MissionManifestAoi;
  packs: MissionManifestPack[];
  routes?: unknown[];
  alerts?: unknown;
  fallback_http_url?: string;
}

export interface FieldTransportPlan {
  platform: 'server' | 'android' | 'ios';
  transport: 'lan_direct' | 'android_local_only_hotspot' | 'ios_guided_hotspot_or_multipeer';
  discovery: 'lan_mdns' | 'wifi_network_specifier' | 'multipeer_or_guided_wifi';
  hotspot_api?: string;
  peer_fallback?: string;
  requires_cell_signal?: boolean;
  requires_hotspot: boolean;
  embed_wifi_tuple: boolean;
  personal_hotspot_available?: boolean;
  supports_one_scan_qr: boolean;
  fallback_http_path: string;
  stock_camera_fallback: boolean;
  has_cell_signal: boolean;
}

export interface ShareGuardrailResult {
  allow_seeding: boolean;
  should_stop: boolean;
  reasons: string[];
  warnings: string[];
  idle_seconds: number;
  battery_pct: number;
  charging: boolean;
  idle_limit_seconds: number;
  min_battery_pct: number;
}

export interface ReceiverLayerChecklistItem {
  filename: string;
  layer: string;
  format: string;
  sizeBytes: number;
  idxSizeBytes: number;
  blake3Root: string;
  idxBlake3Root?: string;
  required: boolean;
  lockedOn: boolean;
  selected: boolean;
  heavyOptional: boolean;
  autoUncheckedReason?: string;
  pack: MissionManifestPack;
}

export interface ReceiverLayerChecklist {
  missionName: string;
  items: ReceiverLayerChecklistItem[];
  filteredOutCount: number;
  availableBytes: number | null;
  totalRequiredBytes: number;
  totalSelectedBytes: number;
  exceedsAvailableSpace: boolean;
}

export interface DownloadedDropPack {
  filename: string;
  format: string;
  sizeBytes: number;
  url?: string;
  idxUrl?: string;
  uri?: string;
  idxUri?: string;
  status: 'queued' | 'streamed' | 'skipped' | 'error';
  error?: string;
}

export interface OneScanReceiveOptions {
  baseUrl?: string;
  manifestUrl?: string;
  availableBytes?: number | null;
  selectedLayers?: string[];
  catalog?: ZimStorageCatalog;
  fetchImpl?: typeof fetch;
  onProgress?: (filename: string, bytesWritten: number, totalBytes: number) => void;
}

export interface OneScanReceiveResult {
  qr: ParsedMissionDropQr;
  hotspotJoined: boolean;
  hotspotError?: string;
  manifest: MissionManifestV1 | null;
  manifestUrl?: string;
  dropUrl?: string;
  checklist: ReceiverLayerChecklist | null;
  downloadedPacks: DownloadedDropPack[];
  zipCreated: false;
  warnings: string[];
}

export interface ExportForAtakParams {
  manifest: MissionManifestV1;
  confirmed: boolean;
  exportFn?: (allowedPacks: MissionManifestPack[]) => Promise<{ zipUri?: string; filename: string }>;
}

const utf8Encoder = new TextEncoder();
const utf8Decoder = new TextDecoder('utf-8');

function isValidHex64(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-fA-F]{64}$/.test(value);
}

function hasDisallowedWifiChars(value: string): boolean {
  for (let i = 0; i < value.length; i++) {
    const code = value.charCodeAt(i);
    if (code < 32 || code === 127 || value[i] === ';') return true;
  }
  return false;
}

function escapeWifiQrField(value: string): string {
  return value.replace(/\\/g, '\\\\').replace(/,/g, '\\,').replace(/:/g, '\\:');
}

export function isForbiddenPackFilename(name: unknown): boolean {
  if (typeof name !== 'string') return true;
  const trimmed = name.trim();
  if (
    !trimmed ||
    trimmed.includes('/') ||
    trimmed.includes('\\') ||
    trimmed.includes('..') ||
    trimmed.includes('\0')
  ) {
    return true;
  }
  return trimmed.toLowerCase().startsWith('personal_tracks');
}

export function validateWifiHotspotSpec(raw: unknown): WifiHotspotSpec {
  let ssid: unknown;
  let password: unknown = '';
  let security: unknown = 'WPA2';

  if (Array.isArray(raw)) {
    if (raw.length !== 2 && raw.length !== 3) {
      throw new Error('Wi-Fi hotspot tuple `w` must have 2 or 3 elements');
    }
    ssid = raw[0];
    password = raw[1];
    security = raw.length === 3 ? raw[2] : 'WPA2';
  } else if (raw && typeof raw === 'object') {
    const obj = raw as Record<string, unknown>;
    ssid = obj.ssid;
    password = obj.password ?? '';
    security = obj.security ?? 'WPA2';
  } else {
    throw new Error('Wi-Fi hotspot tuple `w` must be an array or object');
  }

  if (typeof ssid !== 'string' || !ssid) {
    throw new Error('Wi-Fi SSID must be non-empty');
  }
  if (ssid.length > 32 || utf8Encoder.encode(ssid).byteLength > 32) {
    throw new Error('Wi-Fi SSID must be <= 32 characters/bytes');
  }
  if (hasDisallowedWifiChars(ssid)) {
    throw new Error('Wi-Fi SSID contains disallowed control characters or semicolon');
  }
  if (typeof password !== 'string') {
    throw new Error('Wi-Fi password must be a string');
  }
  if (hasDisallowedWifiChars(password)) {
    throw new Error('Wi-Fi password contains disallowed control characters or semicolon');
  }
  if (typeof security !== 'string' || !(ALLOWED_WIFI_SECURITY as readonly string[]).includes(security)) {
    throw new Error(`Unsupported Wi-Fi security: ${String(security)}`);
  }
  if (security === 'nopass') {
    if (password !== '') {
      throw new Error("Wi-Fi password must be empty when security is 'nopass'");
    }
  } else if (password.length !== 0 && (password.length < 8 || password.length > 63)) {
    throw new Error('Wi-Fi password must be empty or 8..63 characters');
  }

  return { ssid, password, security: security as WifiSecurity };
}

export function formatWifiQrString(ssid: string, password: string, security: WifiSecurity = 'WPA2'): string {
  const spec = validateWifiHotspotSpec({ ssid, password, security });
  const secToken = spec.security === 'nopass' ? 'nopass' : 'WPA';
  const escSsid = escapeWifiQrField(spec.ssid);
  if (secToken === 'nopass') {
    return `WIFI:T:nopass;S:${escSsid};;`;
  }
  const escPass = escapeWifiQrField(spec.password);
  return `WIFI:T:${secToken};S:${escSsid};P:${escPass};;`;
}

function base64UrlDecode(b64url: string): Uint8Array {
  const normalized = b64url.replace(/-/g, '+').replace(/_/g, '/');
  const padLen = (4 - (normalized.length % 4)) % 4;
  const padded = normalized + '='.repeat(padLen);
  const binary = atob(padded);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    out[i] = binary.charCodeAt(i);
  }
  return out;
}

/**
 * Pure-TS RFC 1950 stored-block zlib decoder fallback (for runtimes without
 * `DecompressionStream('deflate')` reading viewer-generated stored-block QR payloads).
 */
function tryInflateStoredZlib(bytes: Uint8Array): Uint8Array | null {
  if (bytes.length < 11) return null;
  const cmf = bytes[0];
  const flg = bytes[1];
  if ((cmf & 0x0f) !== 8) return null;
  if (((cmf << 8) + flg) % 31 !== 0) return null;
  if ((flg & 0x20) !== 0) return null;

  let pos = 2;
  const endLimit = bytes.length - 4;
  const chunks: Uint8Array[] = [];
  let total = 0;

  while (pos < endLimit) {
    const header = bytes[pos++];
    const bfinal = header & 0x01;
    const btype = (header >> 1) & 0x03;
    if (btype !== 0) return null; // Not a stored DEFLATE block
    if (pos + 4 > endLimit) return null;
    const len = bytes[pos] | (bytes[pos + 1] << 8);
    const nlen = bytes[pos + 2] | (bytes[pos + 3] << 8);
    pos += 4;
    if ((len ^ 0xffff) !== nlen) return null;
    if (pos + len > endLimit) return null;
    const slice = bytes.subarray(pos, pos + len);
    chunks.push(slice);
    total += len;
    pos += len;
    if (bfinal) break;
  }

  if (pos !== endLimit) return null;
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

async function inflateWithStream(
  bytes: Uint8Array,
  format: 'deflate' | 'deflate-raw',
): Promise<Uint8Array> {
  const ds = new DecompressionStream(format);
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const writer = ds.writable.getWriter();
  const outPromise = new Response(ds.readable).arrayBuffer();
  const writePromise = writer.write(copy).then(() => writer.close());
  // Avoid unhandled rejections if readable errors first during format fallback.
  writePromise.catch(() => {});
  const [buf] = await Promise.all([outPromise, writePromise]);
  return new Uint8Array(buf);
}

async function decodeMissionQrPayloadBytes(bytes: Uint8Array): Promise<string> {
  if (typeof DecompressionStream !== 'undefined') {
    try {
      const inflated = await inflateWithStream(bytes, 'deflate');
      return utf8Decoder.decode(inflated);
    } catch {
      // Try stored-block zlib or deflate-raw or raw JSON fallback
    }
  }

  const stored = tryInflateStoredZlib(bytes);
  if (stored) {
    return utf8Decoder.decode(stored);
  }

  if (typeof DecompressionStream !== 'undefined') {
    try {
      const inflatedRaw = await inflateWithStream(bytes, 'deflate-raw');
      return utf8Decoder.decode(inflatedRaw);
    } catch {
      // Fall through to raw JSON check
    }
  }

  const rawText = utf8Decoder.decode(bytes).trim();
  if (rawText.startsWith('{') && rawText.endsWith('}')) {
    return rawText;
  }

  throw new Error('Failed to decompress Mission QR payload (unsupported compression or corrupt URI)');
}

/**
 * Parse a `nosignalmaps://m?v=1&d=...` or legacy `terrazim://m?v=1&d=...` QR URI.
 * Handles zlib deflate / stored-block payloads via `DecompressionStream('deflate')`
 * with pure-TS stored-block and raw-JSON fallbacks.
 */
export async function parseMissionDropQr(uri: string): Promise<ParsedMissionDropQr> {
  const trimmed = uri.trim();
  let scheme: 'nosignalmaps' | 'terrazim';
  let b64 = '';

  if (trimmed.startsWith(QR_SCHEME_PRIMARY)) {
    scheme = 'nosignalmaps';
    b64 = trimmed.slice(QR_SCHEME_PRIMARY.length);
  } else if (trimmed.startsWith(QR_SCHEME_LEGACY)) {
    scheme = 'terrazim';
    b64 = trimmed.slice(QR_SCHEME_LEGACY.length);
  } else {
    throw new Error(
      `QR URI must start with "${QR_SCHEME_PRIMARY}" or legacy "${QR_SCHEME_LEGACY}"`,
    );
  }

  if (!b64) {
    throw new Error('QR URI payload `d` is empty');
  }

  const decodedBytes = base64UrlDecode(b64);
  const jsonText = await decodeMissionQrPayloadBytes(decodedBytes);
  let data: unknown;
  try {
    data = JSON.parse(jsonText);
  } catch {
    throw new Error('Decoded Mission QR payload is not valid JSON');
  }

  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new Error('Decoded Mission QR payload must be a JSON object');
  }
  const obj = data as Record<string, unknown>;

  if (obj.m !== undefined && obj.m !== null && !isValidHex64(obj.m)) {
    throw new Error('Mission manifest root `m` must be 64 hex characters');
  }

  let hotspot: WifiHotspotSpec | undefined;
  let wifiQrString: string | undefined;
  if (obj.w !== undefined && obj.w !== null) {
    hotspot = validateWifiHotspotSpec(obj.w);
    wifiQrString = formatWifiQrString(hotspot.ssid, hotspot.password, hotspot.security);
  }

  let bounds: [number, number, number, number] | undefined;
  if (Array.isArray(obj.b) && obj.b.length === 4) {
    const nums = obj.b.map((v) => Number(v));
    if (nums.every((v) => Number.isFinite(v))) {
      bounds = [nums[0], nums[1], nums[2], nums[3]];
    }
  }

  let pacePins: Array<[number, number, number, number]> | undefined;
  if (Array.isArray(obj.p)) {
    pacePins = obj.p
      .filter((item): item is unknown[] => Array.isArray(item) && item.length === 4)
      .map((item) => [Number(item[0]), Number(item[1]), Number(item[2]), Number(item[3])]);
  }

  const layers = Array.isArray(obj.l) ? obj.l.map((item) => String(item)) : undefined;
  const zoom =
    typeof obj.z === 'number' && Number.isFinite(obj.z) && obj.z >= 0 && obj.z <= 255
      ? Math.round(obj.z)
      : undefined;

  return {
    scheme,
    rawUri: trimmed,
    uriBytes: utf8Encoder.encode(trimmed).byteLength,
    iroh: typeof obj.iroh === 'string' ? obj.iroh : '',
    m: typeof obj.m === 'string' ? obj.m : undefined,
    p: pacePins,
    w: hotspot,
    s: typeof obj.s === 'string' ? obj.s : undefined,
    t: typeof obj.t === 'string' ? obj.t : undefined,
    n: typeof obj.n === 'string' ? obj.n : undefined,
    b: bounds,
    g: typeof obj.g === 'string' ? obj.g : undefined,
    l: layers,
    z: zoom,
    r: typeof obj.r === 'string' ? obj.r : undefined,
    wifiQrString,
  };
}

/**
 * Matches `select_field_transport()` in NoSignalMesh mission drop spec.
 */
export function selectFieldTransport(
  platform: string,
  onSharedLan = false,
  hasCellSignal = false,
): FieldTransportPlan {
  const plat = platform.trim().toLowerCase();
  if (plat === 'server' || onSharedLan) {
    if (plat !== 'server' && plat !== 'android' && plat !== 'ios') {
      throw new Error(`Unsupported platform: ${platform}`);
    }
    return {
      platform: plat,
      transport: 'lan_direct',
      discovery: 'lan_mdns',
      requires_hotspot: false,
      embed_wifi_tuple: false,
      supports_one_scan_qr: true,
      fallback_http_path: '/drop',
      stock_camera_fallback: false,
      has_cell_signal: Boolean(hasCellSignal),
    };
  }
  if (plat === 'android') {
    return {
      platform: 'android',
      transport: 'android_local_only_hotspot',
      discovery: 'wifi_network_specifier',
      hotspot_api: 'WifiManager.startLocalOnlyHotspot',
      requires_cell_signal: false,
      requires_hotspot: true,
      embed_wifi_tuple: true,
      supports_one_scan_qr: true,
      fallback_http_path: '/drop',
      stock_camera_fallback: true,
      has_cell_signal: Boolean(hasCellSignal),
    };
  }
  if (plat === 'ios') {
    return {
      platform: 'ios',
      transport: 'ios_guided_hotspot_or_multipeer',
      discovery: 'multipeer_or_guided_wifi',
      hotspot_api: 'NEHotspotConfigurationManager',
      peer_fallback: 'MultipeerConnectivity',
      requires_cell_signal: false,
      requires_hotspot: true,
      embed_wifi_tuple: true,
      personal_hotspot_available: Boolean(hasCellSignal),
      supports_one_scan_qr: true,
      fallback_http_path: '/drop',
      stock_camera_fallback: true,
      has_cell_signal: Boolean(hasCellSignal),
    };
  }
  throw new Error(`Unsupported platform: ${platform}`);
}

/**
 * Matches `evaluate_mobile_share_guardrails()` in NoSignalMesh mission drop spec.
 */
export function evaluateShareGuardrails(
  idleSeconds: number,
  batteryPct: number,
  charging = false,
): ShareGuardrailResult {
  if (idleSeconds < 0) {
    throw new Error('idleSeconds must be non-negative');
  }
  if (batteryPct < 0 || batteryPct > 100) {
    throw new Error('batteryPct must be between 0 and 100');
  }
  const idleStop = idleSeconds >= MOBILE_IDLE_AUTO_STOP_SECONDS;
  const lowBatteryStop = !charging && batteryPct < MOBILE_MIN_BATTERY_PCT;
  const reasons: string[] = [];
  if (idleStop) reasons.push('idle_timeout_600s');
  if (lowBatteryStop) reasons.push('low_battery_under_20pct');

  const warnings: string[] = [];
  if (charging && batteryPct < MOBILE_MIN_BATTERY_PCT) {
    warnings.push('low_battery_charging');
  }
  const shouldStop = idleStop || lowBatteryStop;

  return {
    allow_seeding: !shouldStop,
    should_stop: shouldStop,
    reasons,
    warnings,
    idle_seconds: idleSeconds,
    battery_pct: batteryPct,
    charging: Boolean(charging),
    idle_limit_seconds: MOBILE_IDLE_AUTO_STOP_SECONDS,
    min_battery_pct: MOBILE_MIN_BATTERY_PCT,
  };
}

export function validateMissionManifest(manifest: unknown, nowMs = Date.now()): MissionManifestV1 {
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
    throw new Error('Mission manifest must be an object');
  }
  const m = manifest as Record<string, unknown>;
  if (m.schema !== MISSION_MANIFEST_SCHEMA) {
    throw new Error(`Unsupported manifest schema: ${String(m.schema)}`);
  }
  if (m.manifest_version !== 1) {
    throw new Error(`Unsupported manifest_version: ${String(m.manifest_version)}`);
  }
  if (m.share_scope !== MISSION_MANIFEST_SHARE_SCOPE) {
    throw new Error(`Invalid share_scope: ${String(m.share_scope)}`);
  }
  if (typeof m.mission_name !== 'string' || !m.mission_name.trim()) {
    throw new Error('mission_name must be a non-empty string');
  }
  const aoi = m.aoi as Record<string, unknown> | undefined;
  if (!aoi || typeof aoi !== 'object' || !(ALLOWED_AOI_MODES as readonly string[]).includes(String(aoi.mode))) {
    throw new Error(`Invalid aoi.mode: ${String(aoi?.mode)}`);
  }
  if (!Array.isArray(m.packs) || m.packs.length === 0) {
    throw new Error('Mission manifest must include at least one pack');
  }
  for (const rawPack of m.packs) {
    if (!rawPack || typeof rawPack !== 'object') {
      throw new Error('Each manifest pack entry must be an object');
    }
    const p = rawPack as Record<string, unknown>;
    if (isForbiddenPackFilename(p.filename)) {
      throw new Error(`Forbidden pack filename in manifest: ${String(p.filename)}`);
    }
    if (typeof p.format !== 'string' || !(ALLOWED_PACK_FORMATS as readonly string[]).includes(p.format)) {
      throw new Error(`Unsupported pack format: ${String(p.format)}`);
    }
    if (!isValidHex64(p.blake3_root)) {
      throw new Error(`Pack ${String(p.filename)} blake3_root must be 64 hex characters`);
    }
    if (p.idx_blake3_root !== undefined && p.idx_blake3_root !== null && !isValidHex64(p.idx_blake3_root)) {
      throw new Error(`Pack ${String(p.filename)} idx_blake3_root must be 64 hex characters`);
    }
    if (typeof p.size_bytes !== 'number' || !Number.isInteger(p.size_bytes) || p.size_bytes < 0) {
      throw new Error(`Pack ${String(p.filename)} size_bytes must be a non-negative integer`);
    }
  }
  if (typeof m.expires_at === 'string' && m.expires_at.trim()) {
    const expMs = Date.parse(m.expires_at);
    if (!Number.isNaN(expMs) && expMs < nowMs) {
      throw new Error(`Mission manifest expired at ${m.expires_at}`);
    }
  }
  const encodedBytes = utf8Encoder.encode(JSON.stringify(manifest)).byteLength;
  if (encodedBytes > MAX_MANIFEST_BYTES) {
    throw new Error(`Mission manifest exceeds ${MAX_MANIFEST_BYTES} bytes (${encodedBytes} B)`);
  }
  return manifest as MissionManifestV1;
}

/**
 * Build a receiver layer checklist from a manifest.
 * - Defensively filters out any `personal_tracks*` or traversal filename.
 * - Marks required packs locked-on (`required !== false`).
 * - Auto-unchecks optional heavy layers (e.g. `imagery`) when free storage is tight.
 */
export function buildReceiverLayerChecklist(
  manifest: MissionManifestV1,
  availableBytes: number | null = null,
): ReceiverLayerChecklist {
  let filteredOutCount = 0;
  const validPacks: MissionManifestPack[] = [];

  for (const pack of manifest.packs ?? []) {
    if (isForbiddenPackFilename(pack.filename)) {
      filteredOutCount += 1;
      continue;
    }
    if (typeof pack.layer === 'string' && pack.layer.trim().toLowerCase().startsWith('personal_tracks')) {
      filteredOutCount += 1;
      continue;
    }
    validPacks.push(pack);
  }

  const items: ReceiverLayerChecklistItem[] = validPacks.map((pack) => {
    const layer = (pack.layer ?? pack.format ?? 'pack').trim().toLowerCase();
    const required = pack.required !== false;
    const idxSizeBytes = typeof pack.idx_size_bytes === 'number' && pack.idx_size_bytes > 0 ? pack.idx_size_bytes : 0;
    const heavyOptional =
      !required && (HEAVY_OPTIONAL_LAYERS.has(layer) || pack.size_bytes >= HEAVY_PACK_BYTE_THRESHOLD);

    return {
      filename: pack.filename,
      layer,
      format: pack.format,
      sizeBytes: Math.max(0, pack.size_bytes),
      idxSizeBytes,
      blake3Root: pack.blake3_root,
      idxBlake3Root: pack.idx_blake3_root,
      required,
      lockedOn: required,
      selected: required || !heavyOptional,
      heavyOptional,
      pack,
    };
  });

  const totalRequiredBytes = items
    .filter((i) => i.required)
    .reduce((acc, i) => acc + i.sizeBytes + i.idxSizeBytes, 0);

  if (availableBytes !== null && Number.isFinite(availableBytes) && availableBytes >= 0) {
    // Re-evaluate optional selections against free space:
    // Start with all non-heavy optional packs selected, heavy ones included only if space allows.
    let runningBytes = totalRequiredBytes;
    const optionalItems = [...items]
      .filter((i) => !i.required)
      .sort((a, b) => {
        if (a.heavyOptional !== b.heavyOptional) return a.heavyOptional ? 1 : -1;
        return a.sizeBytes - b.sizeBytes;
      });

    for (const item of optionalItems) {
      const packTotal = item.sizeBytes + item.idxSizeBytes;
      if (runningBytes + packTotal <= availableBytes) {
        item.selected = true;
        item.autoUncheckedReason = undefined;
        runningBytes += packTotal;
      } else {
        item.selected = false;
        item.autoUncheckedReason = item.heavyOptional
          ? 'Auto-unchecked heavy optional layer (low free space)'
          : 'Auto-unchecked (insufficient free space)';
      }
    }
  } else {
    // Unknown free space: leave optional heavy layers unchecked by default to protect mobile storage.
    for (const item of items) {
      if (!item.required && item.heavyOptional) {
        item.selected = false;
        item.autoUncheckedReason = 'Optional heavy layer unchecked by default';
      }
    }
  }

  const totalSelectedBytes = items
    .filter((i) => i.selected)
    .reduce((acc, i) => acc + i.sizeBytes + i.idxSizeBytes, 0);

  return {
    missionName: manifest.mission_name,
    items,
    filteredOutCount,
    availableBytes,
    totalRequiredBytes,
    totalSelectedBytes,
    exceedsAvailableSpace:
      availableBytes !== null && Number.isFinite(availableBytes) && totalRequiredBytes > availableBytes,
  };
}

function resolveOriginBase(qr: ParsedMissionDropQr, explicitBaseUrl?: string): string {
  if (explicitBaseUrl && explicitBaseUrl.trim()) {
    return explicitBaseUrl.trim().replace(/\/+$/, '');
  }
  if (qr.s && /^https?:\/\//i.test(qr.s)) {
    try {
      return new URL(qr.s).origin;
    } catch {
      // Fall through to window origin
    }
  }
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin.replace(/\/+$/, '');
  }
  return '';
}

function appendToken(url: string, token?: string): string {
  if (!token) return url;
  if (url.includes('t=')) return url;
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}t=${encodeURIComponent(token)}`;
}

function resolveManifestUrl(qr: ParsedMissionDropQr, opts: OneScanReceiveOptions): string | undefined {
  if (opts.manifestUrl) return appendToken(opts.manifestUrl, qr.t);
  const base = resolveOriginBase(qr, opts.baseUrl);
  if (qr.m) {
    const raw = base ? `${base}/api/mesh/manifests/${qr.m}` : `/api/mesh/manifests/${qr.m}`;
    return appendToken(raw, qr.t);
  }
  return undefined;
}

function resolveDropUrl(qr: ParsedMissionDropQr, opts: OneScanReceiveOptions): string | undefined {
  const base = resolveOriginBase(qr, opts.baseUrl);
  if (qr.s) {
    const full = /^https?:\/\//i.test(qr.s)
      ? qr.s
      : base
        ? `${base}${qr.s.startsWith('/') ? '' : '/'}${qr.s}`
        : qr.s;
    return appendToken(full, qr.t);
  }
  if (qr.m) {
    const path = `/drop/${qr.m}`;
    return appendToken(base ? `${base}${path}` : path, qr.t);
  }
  return undefined;
}

function resolvePackDownloadUrl(
  qr: ParsedMissionDropQr,
  manifest: MissionManifestV1,
  pack: MissionManifestPack,
  filename: string,
  opts: OneScanReceiveOptions,
): string | undefined {
  if (pack.url && filename === pack.filename) {
    return appendToken(pack.url, qr.t);
  }
  const base = resolveOriginBase(qr, opts.baseUrl || manifest.fallback_http_url);
  if (qr.m) {
    const path = `/drop/file/${qr.m}/${encodeURIComponent(filename)}`;
    return appendToken(base ? `${base}${path}` : path, qr.t);
  }
  return undefined;
}

/**
 * Orchestrates 1-scan NoSignalDrop receiving:
 *   1. Parse `nosignalmaps://` / legacy `terrazim://` QR URI
 *   2. Optionally join sender's ephemeral hotspot (`w`)
 *   3. Fetch & validate `MissionManifestV1` (rejecting `personal_tracks*`)
 *   4. Build storage-aware receiver layer checklist
 *   5. Stream raw `.zim` + `.zim.idx` files (ATAK `.zip` stays strictly behind `exportForAtak()`)
 */
export async function executeOneScanReceive(
  uri: string,
  bridge: NoSignalNativeBridge,
  opts: OneScanReceiveOptions = {},
): Promise<OneScanReceiveResult> {
  const qr = await parseMissionDropQr(uri);
  const warnings: string[] = [];
  let hotspotJoined = false;
  let hotspotError: string | undefined;

  if (qr.w) {
    try {
      const joinRes = await bridge.joinDropHotspot({
        ssid: qr.w.ssid,
        password: qr.w.password,
        security: qr.w.security,
      });
      hotspotJoined = joinRes.joined;
      if (!joinRes.joined && joinRes.error) {
        hotspotError = joinRes.error;
        warnings.push(joinRes.error);
      }
    } catch (err) {
      hotspotError = (err as Error).message;
      warnings.push(`Hotspot auto-join skipped: ${hotspotError}`);
    }
  }

  const manifestUrl = resolveManifestUrl(qr, opts);
  const dropUrl = resolveDropUrl(qr, opts);
  const fetchFn = opts.fetchImpl ?? fetch;

  let manifest: MissionManifestV1 | null = null;
  let checklist: ReceiverLayerChecklist | null = null;
  const downloadedPacks: DownloadedDropPack[] = [];

  if (manifestUrl) {
    const resp = await fetchFn(manifestUrl);
    if (!resp.ok) {
      throw new Error(`Manifest fetch failed: HTTP ${resp.status}`);
    }
    const rawJson: unknown = await resp.json();
    manifest = validateMissionManifest(rawJson);
    checklist = buildReceiverLayerChecklist(manifest, opts.availableBytes ?? null);

    if (checklist.filteredOutCount > 0) {
      warnings.push(`Filtered ${checklist.filteredOutCount} disallowed pack(s) defensively.`);
    }

    const explicitLayers = opts.selectedLayers
      ? new Set(opts.selectedLayers.map((l) => l.trim().toLowerCase()))
      : null;

    for (const item of checklist.items) {
      const shouldPull = item.lockedOn || (explicitLayers ? explicitLayers.has(item.layer) : item.selected);
      if (!shouldPull) {
        downloadedPacks.push({
          filename: item.filename,
          format: item.format,
          sizeBytes: item.sizeBytes,
          status: 'skipped',
        });
        continue;
      }

      const packUrl = resolvePackDownloadUrl(qr, manifest, item.pack, item.filename, opts);
      const isZim = item.format === 'zim' || item.filename.toLowerCase().endsWith('.zim');
      const idxFilename =
        item.pack.idx_filename ?? (isZim && item.idxBlake3Root ? `${item.filename}.idx` : undefined);
      const idxUrl = idxFilename && !isForbiddenPackFilename(idxFilename)
        ? resolvePackDownloadUrl(qr, manifest, item.pack, idxFilename, opts)
        : undefined;

      if (!packUrl) {
        downloadedPacks.push({
          filename: item.filename,
          format: item.format,
          sizeBytes: item.sizeBytes,
          status: 'queued',
        });
        continue;
      }

      try {
        let primaryUri: string | undefined;
        let idxUri: string | undefined;

        if (bridge.isNative) {
          const job = await bridge.startBackgroundDownload({
            id: `drop_${qr.m?.slice(0, 12) ?? 'inline'}_${item.filename}`,
            url: packUrl,
            filename: item.filename,
          });
          primaryUri = job.localPath;
          if (idxFilename && idxUrl) {
            const idxJob = await bridge.startBackgroundDownload({
              id: `drop_${qr.m?.slice(0, 12) ?? 'inline'}_${idxFilename}`,
              url: idxUrl,
              filename: idxFilename,
            });
            idxUri = idxJob.localPath;
          }
          downloadedPacks.push({
            filename: item.filename,
            format: item.format,
            sizeBytes: item.sizeBytes,
            url: packUrl,
            idxUrl,
            uri: primaryUri,
            idxUri,
            status: 'queued',
          });
        } else if (opts.catalog && isZim) {
          const res = await opts.catalog.downloadMissionZimStreaming({
            missionName: manifest.mission_name,
            filename: item.filename,
            url: packUrl,
            bounds: item.pack.bounds ?? manifest.aoi.bbox,
            source: 'origin-catalog',
            onProgress: (written, total) => opts.onProgress?.(item.filename, written, total),
          });
          primaryUri = res.entry?.uri;
          if (idxFilename && idxUrl) {
            const idxRes = await opts.catalog.downloadMissionZimStreaming({
              missionName: manifest.mission_name,
              filename: idxFilename,
              url: idxUrl,
              bounds: item.pack.bounds ?? manifest.aoi.bbox,
              source: 'origin-catalog',
              onProgress: (written, total) => opts.onProgress?.(idxFilename, written, total),
            });
            idxUri = idxRes.entry?.uri;
          }
          downloadedPacks.push({
            filename: item.filename,
            format: item.format,
            sizeBytes: item.sizeBytes,
            url: packUrl,
            idxUrl,
            uri: primaryUri,
            idxUri,
            status: 'streamed',
          });
        } else {
          downloadedPacks.push({
            filename: item.filename,
            format: item.format,
            sizeBytes: item.sizeBytes,
            url: packUrl,
            idxUrl,
            status: 'queued',
          });
        }
      } catch (err) {
        downloadedPacks.push({
          filename: item.filename,
          format: item.format,
          sizeBytes: item.sizeBytes,
          url: packUrl,
          idxUrl,
          status: 'error',
          error: (err as Error).message,
        });
      }
    }
  } else {
    warnings.push('QR URI has no manifest root `m`; inline metadata parsed without pack pull.');
  }

  return {
    qr,
    hotspotJoined,
    hotspotError,
    manifest,
    manifestUrl,
    dropUrl,
    checklist,
    downloadedPacks,
    zipCreated: false,
    warnings,
  };
}

/**
 * Explicit opt-in ATAK `.zip` Data Package export boundary.
 * Never invoked automatically during native NoSignalDrop `.zim` + `.zim.idx` transfers.
 */
export async function exportForAtak(params: ExportForAtakParams): Promise<{ zipUri?: string; filename: string }> {
  if (!params.confirmed) {
    throw new Error('ATAK .zip export requires explicit user confirmation');
  }
  const validated = validateMissionManifest(params.manifest);
  const safePacks = validated.packs.filter((p) => !isForbiddenPackFilename(p.filename));
  const slug = validated.mission_name.replace(/[^A-Za-z0-9._-]/g, '_') || 'mission';
  const filename = `${slug}_atak.zip`;
  if (params.exportFn) {
    return params.exportFn(safePacks);
  }
  return { filename };
}
