/**
 * TypeScript BYO Personal Cloud `.zim.idx` HTTP `Range` client & PACE Bullseye span coalescer.
 *
 * Implements:
 * - `RemoteRangeReader` interface
 * - `S3RangeReader` (presigned URLs + WebCrypto AWS SigV4 `AWS4-HMAC-SHA256`)
 * - `GoogleDriveRangeReader` (CASA-safe `drive.file` + Picker fileId + quota error surfacing)
 * - `OneDriveRangeReader` (Microsoft Graph 2-step `@microsoft.graph.downloadUrl` + auth-free CDN Range)
 * - `SidecarRemoteBridge` (`nosignalmesh-node` `/api/remote/{idx/inspect,slice/estimate,slice/pull}`)
 * - `coalesceByteSpans()` & `ZimIdxCache`
 */

import { lanFetch } from './native_bridge';
import {
  GOOGLE_DRIVE_SAFE_SCOPE,
  ONEDRIVE_SAFE_SCOPE,
  validateGoogleDriveConfig,
  validateGoogleDriveScope,
  validateOneDriveConfig,
  validateOneDriveScope,
  validateS3CompatibleConfig,
  type CredentialValidationOutcome,
  type GoogleDriveCredentialInput,
  type OneDriveCredentialInput,
  type S3CredentialInput,
} from './cloud_auth';
import type { BullseyeLocationInput } from './mission_sync';

export const MAX_REMOTE_IDX_BYTES = 64 * 1024 * 1024;
export const DEFAULT_COALESCE_MAX_GAP_BYTES = 64 * 1024;
export const DEFAULT_COALESCE_MAX_SPAN_BYTES = 4 * 1024 * 1024;
export const MAX_REDIRECT_HOPS = 5;

export type RemoteProviderKind = 's3_compatible' | 'google_drive' | 'one_drive';

export interface S3CompatibleConfig extends S3CredentialInput {
  provider: 's3_compatible';
}

export interface GoogleDriveConfig extends GoogleDriveCredentialInput {
  provider: 'google_drive';
}

export interface OneDriveConfig extends OneDriveCredentialInput {
  provider: 'one_drive';
}

export type RemoteProviderConfig = S3CompatibleConfig | GoogleDriveConfig | OneDriveConfig;

export interface ZimSpatialIndex {
  schema: string;
  zim_filename: string;
  size_bytes: number;
  sha256?: string | null;
  region?: string | null;
  title?: string | null;
  bounds?: [number, number, number, number] | null;
  tile_count: number;
  tiers: Record<string, Record<string, [number, number]>>;
}

export interface TileSliceRef {
  tier: string;
  z: number;
  x: number;
  y: number;
  offset: number;
  length: number;
}

export interface CoalescedSpan {
  start: number;
  length: number;
  slices: TileSliceRef[];
}

export interface RemoteSlicePlan {
  remoteTotalSizeBytes: number;
  selectedTiles: TileSliceRef[];
  spans: CoalescedSpan[];
  rawTileBytes: number;
  coalescedTransferBytes: number;
  overheadBytes: number;
  savingsVsFullZimPct: number;
}

export interface RemoteRangeReader {
  readonly providerKind: RemoteProviderKind;
  headSize(): Promise<number>;
  readRange(offset: number, length: number): Promise<Uint8Array>;
}

export class RemoteRangeError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly status?: number,
  ) {
    super(message);
    this.name = 'RemoteRangeError';
  }
}

export function validateRemoteProviderConfig(
  cfg: RemoteProviderConfig,
): CredentialValidationOutcome {
  switch (cfg.provider) {
    case 's3_compatible':
      return validateS3CompatibleConfig(cfg);
    case 'google_drive':
      return validateGoogleDriveConfig(cfg);
    case 'one_drive':
      return validateOneDriveConfig(cfg);
  }
}

export function parseContentRange(headerVal: string): {
  start: number;
  end: number;
  total: number | null;
} {
  const m = /^bytes\s+(\d+)-(\d+)\/(\d+|\*)$/i.exec(headerVal.trim());
  if (!m) {
    throw new RemoteRangeError('INVALID_CONTENT_RANGE', `Invalid Content-Range: ${headerVal}`);
  }
  const start = Number(m[1]);
  const end = Number(m[2]);
  const total = m[3] === '*' ? null : Number(m[3]);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) {
    throw new RemoteRangeError('INVALID_CONTENT_RANGE', `Invalid Content-Range bounds: ${headerVal}`);
  }
  return { start, end, total };
}

function isSameOriginUrl(a: string, b: string): boolean {
  try {
    const ua = new URL(a);
    const ub = new URL(b);
    return ua.origin === ub.origin;
  } catch {
    return false;
  }
}

async function fetchWithRangeRedirects(
  method: 'HEAD' | 'GET',
  initialUrl: string,
  range: [number, number] | null,
  headersInit: Record<string, string>,
): Promise<Response> {
  let currentUrl = initialUrl;
  let keepAuth = true;

  for (let hop = 0; hop <= MAX_REDIRECT_HOPS; hop++) {
    const hdrs = new Headers();
    if (range) {
      hdrs.set('Range', `bytes=${range[0]}-${range[1]}`);
    }
    for (const [k, v] of Object.entries(headersInit)) {
      const lower = k.toLowerCase();
      if (!keepAuth && (lower === 'authorization' || lower.startsWith('x-amz-'))) {
        continue;
      }
      hdrs.set(k, v);
    }

    const resp = await fetch(currentUrl, {
      method,
      headers: hdrs,
      redirect: 'manual',
    });

    if (resp.status === 301 || resp.status === 302 || resp.status === 303 || resp.status === 307 || resp.status === 308) {
      if (hop >= MAX_REDIRECT_HOPS) {
        throw new RemoteRangeError('REDIRECT_LIMIT_EXCEEDED', 'Exceeded 5 HTTP redirect hops');
      }
      const loc = resp.headers.get('location');
      if (!loc) {
        throw new RemoteRangeError(
          'MISSING_REDIRECT_LOCATION',
          `Redirect HTTP ${resp.status} missing Location header`,
          resp.status,
        );
      }
      const nextUrl = new URL(loc, currentUrl).toString();
      if (!isSameOriginUrl(initialUrl, nextUrl)) {
        keepAuth = false;
      }
      currentUrl = nextUrl;
      continue;
    }

    return resp;
  }

  throw new RemoteRangeError('REDIRECT_LIMIT_EXCEEDED', 'Exceeded 5 HTTP redirect hops');
}

async function executePartialGet(
  provider: RemoteProviderKind,
  url: string,
  offset: number,
  length: number,
  headers: Record<string, string>,
): Promise<Uint8Array> {
  if (!Number.isFinite(offset) || !Number.isFinite(length) || offset < 0 || length <= 0) {
    throw new RemoteRangeError('INVALID_RANGE', 'Range offset >= 0 and length > 0 required');
  }
  const endIncl = offset + length - 1;
  const resp = await fetchWithRangeRedirects('GET', url, [offset, endIncl], headers);

  if (resp.status === 200) {
    throw new RemoteRangeError(
      'PARTIAL_CONTENT_REQUIRED',
      'Server returned HTTP 200 full-file payload when HTTP 206 Partial Content was requested',
      200,
    );
  }
  if (resp.status === 416) {
    throw new RemoteRangeError('OUT_OF_BOUNDS_SLICE', 'HTTP 416 Range Not Satisfiable', 416);
  }
  if (resp.status !== 206) {
    const bodyText = await resp.text().catch(() => '');
    const lower = bodyText.toLowerCase();
    if (provider === 'google_drive' && lower.includes('downloadquotaexceeded')) {
      throw new RemoteRangeError(
        'downloadQuotaExceeded',
        'Google Drive 24-hour downloadQuotaExceeded lock on file',
        403,
      );
    }
    if (
      provider === 'google_drive' &&
      (lower.includes('insufficient_scope') || lower.includes('insufficientpermissions'))
    ) {
      throw new RemoteRangeError(
        'insufficient_scope',
        'Google Drive OAuth token lacks drive.file permission',
        403,
      );
    }
    throw new RemoteRangeError(
      resp.status === 401 ? 'unauthorized' : resp.status === 403 ? 'forbidden' : 'REMOTE_HTTP_ERROR',
      `${provider} HTTP ${resp.status}`,
      resp.status,
    );
  }

  const cr = resp.headers.get('content-range');
  if (cr) {
    const parsed = parseContentRange(cr);
    if (parsed.start !== offset || parsed.end !== endIncl) {
      throw new RemoteRangeError(
        'INVALID_CONTENT_RANGE',
        `Expected Content-Range bytes ${offset}-${endIncl}, got ${parsed.start}-${parsed.end}`,
      );
    }
  }

  const bytes = new Uint8Array(await resp.arrayBuffer());
  if (bytes.byteLength !== length) {
    throw new RemoteRangeError(
      'INVALID_CONTENT_RANGE',
      `Expected ${length} bytes in HTTP 206 response, got ${bytes.byteLength}`,
    );
  }
  return bytes;
}

// ---------------------------------------------------------------------------
// WebCrypto AWS SigV4 Helper for S3 / R2 / B2 / MinIO / Wasabi
// ---------------------------------------------------------------------------

function awsUriEncode(input: string, encodeSlash: boolean): string {
  const bytes = new TextEncoder().encode(input);
  let out = '';
  for (const b of bytes) {
    const ch = String.fromCharCode(b);
    const unreserved =
      (b >= 0x41 && b <= 0x5a) ||
      (b >= 0x61 && b <= 0x7a) ||
      (b >= 0x30 && b <= 0x39) ||
      ch === '-' ||
      ch === '_' ||
      ch === '.' ||
      ch === '~';
    if (unreserved || (!encodeSlash && ch === '/')) {
      out += ch;
    } else {
      out += `%${b.toString(16).toUpperCase().padStart(2, '0')}`;
    }
  }
  return out;
}

function toHex(buf: ArrayBuffer | Uint8Array): string {
  const arr = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
  let hex = '';
  for (const b of arr) hex += b.toString(16).padStart(2, '0');
  return hex;
}

async function sha256Hex(data: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(data));
  return toHex(digest);
}

async function hmacSha256(key: Uint8Array | string, data: string): Promise<Uint8Array> {
  const rawKey = typeof key === 'string' ? new TextEncoder().encode(key) : key;
  const keyBuf = rawKey.buffer.slice(rawKey.byteOffset, rawKey.byteOffset + rawKey.byteLength) as ArrayBuffer;
  const cryptoKey = await crypto.subtle.importKey(
    'raw',
    keyBuf,
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  );
  const sig = await crypto.subtle.sign('HMAC', cryptoKey, new TextEncoder().encode(data));
  return new Uint8Array(sig);
}

export async function buildAwsSigV4Headers(params: {
  method: 'HEAD' | 'GET';
  url: string;
  region: string;
  accessKeyId: string;
  secretAccessKey: string;
  sessionToken?: string;
  now?: Date;
}): Promise<Record<string, string>> {
  const u = new URL(params.url);
  const now = params.now ?? new Date();
  const yyyy = now.getUTCFullYear().toString().padStart(4, '0');
  const mm = (now.getUTCMonth() + 1).toString().padStart(2, '0');
  const dd = now.getUTCDate().toString().padStart(2, '0');
  const hh = now.getUTCHours().toString().padStart(2, '0');
  const mi = now.getUTCMinutes().toString().padStart(2, '0');
  const ss = now.getUTCSeconds().toString().padStart(2, '0');
  const dateStamp = `${yyyy}${mm}${dd}`;
  const amzDate = `${dateStamp}T${hh}${mi}${ss}Z`;
  const credentialScope = `${dateStamp}/${params.region}/s3/aws4_request`;

  const canonicalUri = awsUriEncode(u.pathname || '/', false);
  const queryEntries = Array.from(u.searchParams.entries())
    .map(([k, v]) => [awsUriEncode(k, true), awsUriEncode(v, true)] as const)
    .sort((a, b) => (a[0] === b[0] ? a[1].localeCompare(b[1]) : a[0].localeCompare(b[0])));
  const canonicalQuery = queryEntries.map(([k, v]) => `${k}=${v}`).join('&');

  const signedList: Array<[string, string]> = [
    ['host', u.host],
    ['x-amz-content-sha256', 'UNSIGNED-PAYLOAD'],
    ['x-amz-date', amzDate],
  ];
  if (params.sessionToken?.trim()) {
    signedList.push(['x-amz-security-token', params.sessionToken.trim()]);
  }
  signedList.sort((a, b) => a[0].localeCompare(b[0]));

  const canonicalHeaders = signedList.map(([k, v]) => `${k}:${v}\n`).join('');
  const signedHeaders = signedList.map(([k]) => k).join(';');
  const canonicalRequest = `${params.method}\n${canonicalUri}\n${canonicalQuery}\n${canonicalHeaders}\n${signedHeaders}\nUNSIGNED-PAYLOAD`;

  const canonicalHash = await sha256Hex(canonicalRequest);
  const stringToSign = `AWS4-HMAC-SHA256\n${amzDate}\n${credentialScope}\n${canonicalHash}`;

  const kDate = await hmacSha256(`AWS4${params.secretAccessKey}`, dateStamp);
  const kRegion = await hmacSha256(kDate, params.region);
  const kService = await hmacSha256(kRegion, 's3');
  const kSigning = await hmacSha256(kService, 'aws4_request');
  const signature = toHex(await hmacSha256(kSigning, stringToSign));

  const out: Record<string, string> = {
    'x-amz-content-sha256': 'UNSIGNED-PAYLOAD',
    'x-amz-date': amzDate,
    Authorization: `AWS4-HMAC-SHA256 Credential=${params.accessKeyId}/${credentialScope}, SignedHeaders=${signedHeaders}, Signature=${signature}`,
  };
  if (params.sessionToken?.trim()) {
    out['x-amz-security-token'] = params.sessionToken.trim();
  }
  return out;
}

export class S3RangeReader implements RemoteRangeReader {
  readonly providerKind: RemoteProviderKind = 's3_compatible';
  private readonly targetUrl: string;
  private readonly sigV4Config?: {
    region: string;
    accessKeyId: string;
    secretAccessKey: string;
    sessionToken?: string;
  };

  constructor(config: S3CompatibleConfig) {
    const check = validateS3CompatibleConfig(config);
    if (!check.valid) {
      throw new RemoteRangeError('INVALID_REMOTE_CONFIG', check.errors.join(' '));
    }
    if (config.presignedUrl?.trim()) {
      this.targetUrl = config.presignedUrl.trim();
    } else {
      const ep = new URL(config.endpoint!.trim());
      const bucket = config.bucket!.trim().replace(/^\/+|\/+$/g, '');
      const key = config.objectKey!.trim().replace(/^\/+/, '');
      const basePath = ep.pathname.replace(/\/+$/, '');
      if (config.pathStyle ?? true) {
        ep.pathname = `${basePath}/${bucket}/${key}`;
      } else {
        ep.hostname = `${bucket}.${ep.hostname}`;
        ep.pathname = `${basePath}/${key}`;
      }
      this.targetUrl = ep.toString();
      this.sigV4Config = {
        region: config.region?.trim() || 'us-east-1',
        accessKeyId: config.accessKeyId!.trim(),
        secretAccessKey: config.secretAccessKey!.trim(),
        sessionToken: config.sessionToken,
      };
    }
  }

  private async headersFor(method: 'HEAD' | 'GET'): Promise<Record<string, string>> {
    if (!this.sigV4Config) return {};
    return buildAwsSigV4Headers({
      method,
      url: this.targetUrl,
      ...this.sigV4Config,
    });
  }

  async headSize(): Promise<number> {
    const headHdrs = await this.headersFor('HEAD');
    const headResp = await fetchWithRangeRedirects('HEAD', this.targetUrl, null, headHdrs);
    if (headResp.ok) {
      const len = Number(headResp.headers.get('content-length') ?? NaN);
      if (Number.isFinite(len) && len >= 0) return len;
    } else if (headResp.status === 401) {
      throw new RemoteRangeError('unauthorized', 'S3/R2/B2 HEAD returned 401 Unauthorized', 401);
    }

    const getHdrs = await this.headersFor('GET');
    const probe = await fetchWithRangeRedirects('GET', this.targetUrl, [0, 0], getHdrs);
    if (probe.status === 206) {
      const cr = probe.headers.get('content-range');
      if (cr) {
        const parsed = parseContentRange(cr);
        if (parsed.total !== null) return parsed.total;
      }
    }
    throw new RemoteRangeError('REMOTE_HTTP_ERROR', `Unable to determine S3 object size (HTTP ${probe.status})`, probe.status);
  }

  async readRange(offset: number, length: number): Promise<Uint8Array> {
    const hdrs = await this.headersFor('GET');
    return executePartialGet('s3_compatible', this.targetUrl, offset, length, hdrs);
  }
}

export class GoogleDriveRangeReader implements RemoteRangeReader {
  readonly providerKind: RemoteProviderKind = 'google_drive';
  private readonly mediaUrl: string;
  private readonly metaUrl: string;
  private readonly accessToken: string;

  constructor(config: GoogleDriveConfig) {
    const scopeCheck = validateGoogleDriveScope(config.scope ?? GOOGLE_DRIVE_SAFE_SCOPE);
    if (!scopeCheck.valid) {
      throw new RemoteRangeError(scopeCheck.code, scopeCheck.message, 403);
    }
    const validation = validateGoogleDriveConfig(config);
    if (!validation.valid) {
      throw new RemoteRangeError('INVALID_REMOTE_CONFIG', validation.errors.join(' '));
    }
    const base = (config.apiBase ?? 'https://www.googleapis.com').replace(/\/+$/, '');
    const fid = encodeURIComponent(config.fileId.trim());
    this.mediaUrl = `${base}/drive/v3/files/${fid}?alt=media`;
    this.metaUrl = `${base}/drive/v3/files/${fid}?fields=id,name,size`;
    this.accessToken = config.accessToken.trim();
  }

  private authHeaders(): Record<string, string> {
    return { Authorization: `Bearer ${this.accessToken}` };
  }

  async headSize(): Promise<number> {
    const metaResp = await fetchWithRangeRedirects('GET', this.metaUrl, null, this.authHeaders());
    if (metaResp.ok) {
      const payload = (await metaResp.json()) as { size?: string | number };
      const sz = Number(payload.size ?? NaN);
      if (Number.isFinite(sz) && sz >= 0) return sz;
    } else if (metaResp.status === 401 || metaResp.status === 403) {
      const txt = await metaResp.text().catch(() => '');
      if (txt.toLowerCase().includes('downloadquotaexceeded')) {
        throw new RemoteRangeError('downloadQuotaExceeded', 'Google Drive 24h downloadQuotaExceeded lock', 403);
      }
      throw new RemoteRangeError(
        metaResp.status === 401 ? 'unauthorized' : 'insufficient_scope',
        `Google Drive metadata failed: HTTP ${metaResp.status}`,
        metaResp.status,
      );
    }

    const probe = await fetchWithRangeRedirects('GET', this.mediaUrl, [0, 0], this.authHeaders());
    if (probe.status === 206) {
      const cr = probe.headers.get('content-range');
      if (cr) {
        const parsed = parseContentRange(cr);
        if (parsed.total !== null) return parsed.total;
      }
    }
    throw new RemoteRangeError('REMOTE_HTTP_ERROR', `Google Drive headSize failed: HTTP ${probe.status}`, probe.status);
  }

  async readRange(offset: number, length: number): Promise<Uint8Array> {
    return executePartialGet('google_drive', this.mediaUrl, offset, length, this.authHeaders());
  }
}

export class OneDriveRangeReader implements RemoteRangeReader {
  readonly providerKind: RemoteProviderKind = 'one_drive';
  private readonly graphUrl: string;
  private readonly accessToken: string;
  private cachedDownloadUrl: string | null = null;
  private cachedSize: number | null = null;

  constructor(config: OneDriveConfig) {
    const scopeCheck = validateOneDriveScope(config.scope ?? ONEDRIVE_SAFE_SCOPE);
    if (!scopeCheck.valid) {
      throw new RemoteRangeError(scopeCheck.code, scopeCheck.message, 403);
    }
    const validation = validateOneDriveConfig(config);
    if (!validation.valid) {
      throw new RemoteRangeError('INVALID_REMOTE_CONFIG', validation.errors.join(' '));
    }
    const base = (config.graphBase ?? 'https://graph.microsoft.com').replace(/\/+$/, '');
    if (config.itemId?.trim()) {
      this.graphUrl = `${base}/v1.0/me/drive/items/${encodeURIComponent(config.itemId.trim())}?$select=id,name,size,@microsoft.graph.downloadUrl`;
    } else {
      this.graphUrl = `${base}/v1.0/shares/${encodeURIComponent(config.shareId!.trim())}/driveItem?$select=id,name,size,@microsoft.graph.downloadUrl`;
    }
    this.accessToken = config.accessToken.trim();
  }

  private async resolveDownloadTarget(forceRefresh = false): Promise<{ downloadUrl: string; size: number | null }> {
    if (!forceRefresh && this.cachedDownloadUrl) {
      return { downloadUrl: this.cachedDownloadUrl, size: this.cachedSize };
    }
    const resp = await fetchWithRangeRedirects('GET', this.graphUrl, null, {
      Authorization: `Bearer ${this.accessToken}`,
    });
    if (!resp.ok) {
      throw new RemoteRangeError(
        resp.status === 401 ? 'unauthorized' : 'REMOTE_HTTP_ERROR',
        `Microsoft Graph resolve failed: HTTP ${resp.status}`,
        resp.status,
      );
    }
    const payload = (await resp.json()) as {
      size?: number;
      '@microsoft.graph.downloadUrl'?: string;
    };
    const dlUrl = payload['@microsoft.graph.downloadUrl'];
    if (!dlUrl) {
      throw new RemoteRangeError(
        'INVALID_REMOTE_CONFIG',
        'OneDrive Graph metadata missing @microsoft.graph.downloadUrl',
      );
    }
    this.cachedDownloadUrl = dlUrl;
    this.cachedSize = typeof payload.size === 'number' ? payload.size : null;
    return { downloadUrl: dlUrl, size: this.cachedSize };
  }

  async headSize(): Promise<number> {
    const resolved = await this.resolveDownloadTarget(false);
    if (resolved.size !== null) return resolved.size;

    const probe = await fetchWithRangeRedirects('GET', resolved.downloadUrl, [0, 0], {});
    if (probe.status === 206) {
      const cr = probe.headers.get('content-range');
      if (cr) {
        const parsed = parseContentRange(cr);
        if (parsed.total !== null) return parsed.total;
      }
    }
    throw new RemoteRangeError('REMOTE_HTTP_ERROR', `OneDrive headSize failed: HTTP ${probe.status}`, probe.status);
  }

  async readRange(offset: number, length: number): Promise<Uint8Array> {
    const target = await this.resolveDownloadTarget(false);
    try {
      // Step 2: NEVER send Authorization header to pre-authenticated @microsoft.graph.downloadUrl
      return await executePartialGet('one_drive', target.downloadUrl, offset, length, {});
    } catch (err) {
      if (err instanceof RemoteRangeError && (err.status === 401 || err.status === 403)) {
        const refreshed = await this.resolveDownloadTarget(true);
        return executePartialGet('one_drive', refreshed.downloadUrl, offset, length, {});
      }
      throw err;
    }
  }
}

export function createRemoteRangeReader(config: RemoteProviderConfig): RemoteRangeReader {
  switch (config.provider) {
    case 's3_compatible':
      return new S3RangeReader(config);
    case 'google_drive':
      return new GoogleDriveRangeReader(config);
    case 'one_drive':
      return new OneDriveRangeReader(config);
  }
}

// ---------------------------------------------------------------------------
// Spatial Index Selection, Bounds Validation, Coalescing & `.zim.idx` Cache
// ---------------------------------------------------------------------------

export function tileCenterLonLat(z: number, x: number, y: number): [number, number] {
  const n = Math.pow(2, z);
  const lon = ((x + 0.5) / n) * 360 - 180;
  const latRad = Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 0.5)) / n)));
  return [lon, (latRad * 180) / Math.PI];
}

export function haversineMiles(lon1: number, lat1: number, lon2: number, lat2: number): number {
  const R = 3958.7613;
  const toRad = (d: number) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

const DEFAULT_PACE_RINGS = [
  { radius_mi: 1, min_zoom: 15, max_zoom: 19 },
  { radius_mi: 5, min_zoom: 14, max_zoom: 17 },
  { radius_mi: 25, min_zoom: 12, max_zoom: 13 },
  { radius_mi: 100, min_zoom: 8, max_zoom: 11 },
];

export function selectTilesForBbox(
  idx: ZimSpatialIndex,
  bbox: [number, number, number, number],
  maxZoom?: number,
): TileSliceRef[] {
  const [west, south, east, north] = bbox;
  const out: TileSliceRef[] = [];
  for (const [tier, coords] of Object.entries(idx.tiers)) {
    for (const [key, [offset, length]] of Object.entries(coords)) {
      const parts = key.split('/');
      if (parts.length !== 3) continue;
      const z = Number(parts[0]);
      const x = Number(parts[1]);
      const y = Number(parts[2]);
      if (!Number.isInteger(z) || !Number.isInteger(x) || !Number.isInteger(y)) continue;
      if (maxZoom !== undefined && z > maxZoom) continue;
      if (length <= 0) continue;
      const [lon, lat] = tileCenterLonLat(z, x, y);
      if (lon >= west && lon <= east && lat >= south && lat <= north) {
        out.push({ tier, z, x, y, offset, length });
      }
    }
  }
  return out;
}

export function selectTilesForBullseye(
  idx: ZimSpatialIndex,
  locations: BullseyeLocationInput[],
): TileSliceRef[] {
  const seen = new Set<string>();
  const out: TileSliceRef[] = [];
  for (const loc of locations.slice(0, 4)) {
    const rings = loc.rings && loc.rings.length > 0 ? loc.rings : DEFAULT_PACE_RINGS;
    for (const [tier, coords] of Object.entries(idx.tiers)) {
      for (const [key, [offset, length]] of Object.entries(coords)) {
        if (length <= 0) continue;
        const parts = key.split('/');
        if (parts.length !== 3) continue;
        const z = Number(parts[0]);
        const x = Number(parts[1]);
        const y = Number(parts[2]);
        const [tlon, tlat] = tileCenterLonLat(z, x, y);
        const distMi = haversineMiles(loc.lon, loc.lat, tlon, tlat);
        const matched = rings.some((r) => {
          const layers = 'layers' in r && Array.isArray(r.layers) ? r.layers : undefined;
          const tierOk = !layers || layers.includes(tier);
          return tierOk && z >= r.min_zoom && z <= r.max_zoom && distMi <= r.radius_mi;
        });
        const id = `${tier}/${z}/${x}/${y}`;
        if (matched && !seen.has(id)) {
          seen.add(id);
          out.push({ tier, z, x, y, offset, length });
        }
      }
    }
  }
  return out;
}

export function validateSliceBounds(slices: TileSliceRef[], remoteTotalSize: number): void {
  for (const s of slices) {
    if (!Number.isFinite(s.offset) || !Number.isFinite(s.length) || s.offset < 0 || s.length <= 0) {
      throw new RemoteRangeError(
        'OUT_OF_BOUNDS_SLICE',
        `Invalid tile slice offset=${s.offset} length=${s.length}`,
      );
    }
    if (s.offset + s.length > remoteTotalSize) {
      throw new RemoteRangeError(
        'OUT_OF_BOUNDS_SLICE',
        `Slice ${s.tier}/${s.z}/${s.x}/${s.y} (${s.offset}+${s.length}) exceeds remote size ${remoteTotalSize}`,
      );
    }
  }
}

export function coalesceByteSpans(
  slices: TileSliceRef[],
  maxGapBytes = DEFAULT_COALESCE_MAX_GAP_BYTES,
  maxSpanBytes = DEFAULT_COALESCE_MAX_SPAN_BYTES,
): CoalescedSpan[] {
  if (slices.length === 0) return [];
  const sorted = [...slices].sort((a, b) => a.offset - b.offset || a.length - b.length);
  const cap = Math.max(1, maxSpanBytes);
  const spans: CoalescedSpan[] = [];

  for (const slice of sorted) {
    if (slice.length <= 0) continue;
    const end = slice.offset + slice.length;
    const last = spans[spans.length - 1];
    if (last) {
      const lastEnd = last.start + last.length;
      const nextEnd = Math.max(lastEnd, end);
      const nextLen = nextEnd - last.start;
      if (slice.offset <= lastEnd + maxGapBytes && nextLen <= cap) {
        last.length = nextLen;
        last.slices.push(slice);
        continue;
      }
    }
    spans.push({
      start: slice.offset,
      length: slice.length,
      slices: [slice],
    });
  }
  return spans;
}

export function buildRemoteSlicePlan(params: {
  idx: ZimSpatialIndex;
  remoteTotalSizeBytes: number;
  bbox?: [number, number, number, number];
  maxZoom?: number;
  bullseye?: BullseyeLocationInput[];
  maxGapBytes?: number;
  maxSpanBytes?: number;
}): RemoteSlicePlan {
  const selectedTiles =
    params.bullseye && params.bullseye.length > 0
      ? selectTilesForBullseye(params.idx, params.bullseye)
      : params.bbox
        ? selectTilesForBbox(params.idx, params.bbox, params.maxZoom)
        : selectTilesForBbox(params.idx, [-180, -90, 180, 90], params.maxZoom);

  validateSliceBounds(selectedTiles, params.remoteTotalSizeBytes);
  const spans = coalesceByteSpans(
    selectedTiles,
    params.maxGapBytes ?? DEFAULT_COALESCE_MAX_GAP_BYTES,
    params.maxSpanBytes ?? DEFAULT_COALESCE_MAX_SPAN_BYTES,
  );
  const rawTileBytes = selectedTiles.reduce((sum, s) => sum + s.length, 0);
  const coalescedTransferBytes = spans.reduce((sum, sp) => sum + sp.length, 0);
  const overheadBytes = Math.max(0, coalescedTransferBytes - rawTileBytes);
  const savingsVsFullZimPct =
    params.remoteTotalSizeBytes > 0
      ? Math.round(
          ((params.remoteTotalSizeBytes - coalescedTransferBytes) /
            params.remoteTotalSizeBytes) *
            10000,
        ) / 100
      : 0;

  return {
    remoteTotalSizeBytes: params.remoteTotalSizeBytes,
    selectedTiles,
    spans,
    rawTileBytes,
    coalescedTransferBytes,
    overheadBytes,
    savingsVsFullZimPct,
  };
}

export class ZimIdxCache {
  private readonly entries = new Map<string, ZimSpatialIndex>();

  constructor(private readonly maxEntries = 24) {}

  get(cacheKey: string): ZimSpatialIndex | undefined {
    const hit = this.entries.get(cacheKey);
    if (hit) {
      this.entries.delete(cacheKey);
      this.entries.set(cacheKey, hit);
    }
    return hit;
  }

  set(cacheKey: string, idx: ZimSpatialIndex): void {
    if (this.entries.has(cacheKey)) {
      this.entries.delete(cacheKey);
    } else if (this.entries.size >= this.maxEntries) {
      const oldest = this.entries.keys().next().value;
      if (oldest !== undefined) this.entries.delete(oldest);
    }
    this.entries.set(cacheKey, idx);
  }

  async fetchAndCache(cacheKey: string, idxReader: RemoteRangeReader): Promise<ZimSpatialIndex> {
    const existing = this.get(cacheKey);
    if (existing) return existing;

    const totalBytes = await idxReader.headSize();
    if (totalBytes <= 0) {
      throw new RemoteRangeError('INVALID_REMOTE_CONFIG', 'Remote .zim.idx is empty');
    }
    if (totalBytes > MAX_REMOTE_IDX_BYTES) {
      throw new RemoteRangeError(
        'REMOTE_IDX_TOO_LARGE',
        `Remote .zim.idx size ${totalBytes} exceeds ${MAX_REMOTE_IDX_BYTES} bytes`,
      );
    }
    const chunks: Uint8Array[] = [];
    for (let off = 0; off < totalBytes; off += DEFAULT_COALESCE_MAX_SPAN_BYTES) {
      const len = Math.min(DEFAULT_COALESCE_MAX_SPAN_BYTES, totalBytes - off);
      chunks.push(await idxReader.readRange(off, len));
    }
    const joined = new Uint8Array(totalBytes);
    let cursor = 0;
    for (const c of chunks) {
      joined.set(c, cursor);
      cursor += c.byteLength;
    }
    const parsed = JSON.parse(new TextDecoder('utf-8').decode(joined)) as ZimSpatialIndex;
    this.set(cacheKey, parsed);
    return parsed;
  }
}

// ---------------------------------------------------------------------------
// Local `nosignalmesh-node` Sidecar HTTP Bridge (`/api/remote/*`)
// ---------------------------------------------------------------------------

function toSidecarSourcePayload(cfg: RemoteProviderConfig): Record<string, unknown> {
  if (cfg.provider === 's3_compatible') {
    return {
      provider: 's3_compatible',
      presigned_url: cfg.presignedUrl,
      idx_presigned_url: cfg.idxPresignedUrl,
      endpoint: cfg.endpoint,
      bucket: cfg.bucket,
      object_key: cfg.objectKey,
      idx_object_key: cfg.idxObjectKey,
      region: cfg.region ?? 'us-east-1',
      access_key_id: cfg.accessKeyId,
      secret_access_key: cfg.secretAccessKey,
      session_token: cfg.sessionToken,
      path_style: cfg.pathStyle ?? true,
    };
  }
  if (cfg.provider === 'google_drive') {
    return {
      provider: 'google_drive',
      file_id: cfg.fileId,
      idx_file_id: cfg.idxFileId,
      api_base: cfg.apiBase ?? 'https://www.googleapis.com',
      access_token: cfg.accessToken,
      scope: cfg.scope ?? GOOGLE_DRIVE_SAFE_SCOPE,
      account_plan_gb: cfg.accountPlanGb,
    };
  }
  return {
    provider: 'one_drive',
    item_id: cfg.itemId,
    idx_item_id: cfg.idxItemId,
    share_id: cfg.shareId,
    idx_share_id: cfg.idxShareId,
    graph_base: cfg.graphBase ?? 'https://graph.microsoft.com',
    access_token: cfg.accessToken,
    scope: cfg.scope ?? ONEDRIVE_SAFE_SCOPE,
  };
}

export interface SidecarInspectResponse {
  status: string;
  provider: string;
  zim_filename: string;
  remote_zim_size_bytes: number;
  tile_count: number;
  bounds?: [number, number, number, number] | null;
  region?: string | null;
  title?: string | null;
  tiers: string[];
  idx_cache_hit: boolean;
  quota_warning_15gb?: string | null;
}

export interface SidecarEstimateResponse {
  status: string;
  provider: string;
  remote_zim_size_bytes: number;
  selected_tile_count: number;
  span_count: number;
  raw_tile_bytes: number;
  coalesced_transfer_bytes: number;
  overhead_bytes: number;
  savings_vs_full_zim_pct: number;
  spans: Array<{ start: number; length: number; tile_count: number }>;
  quota_warning_15gb?: string | null;
}

export interface SidecarPullResponse {
  status: string;
  provider: string;
  output_path: string;
  zim_size_bytes: number;
  tiles_pulled: number;
  span_count: number;
  raw_tile_bytes: number;
  coalesced_transfer_bytes: number;
  transfer_efficiency: number;
  quota_warning_15gb?: string | null;
}

export class SidecarRemoteBridge {
  private readonly baseUrl: string;

  constructor(sidecarBaseUrl = 'http://127.0.0.1:8094') {
    this.baseUrl = sidecarBaseUrl.replace(/\/+$/, '');
  }

  async inspectIdx(
    source: RemoteProviderConfig,
    opts?: { forceRefresh?: boolean; index?: ZimSpatialIndex },
  ): Promise<SidecarInspectResponse> {
    const resp = await lanFetch(`${this.baseUrl}/api/remote/idx/inspect`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        source: toSidecarSourcePayload(source),
        force_refresh: opts?.forceRefresh ?? false,
        index: opts?.index,
      }),
    });
    if (!resp.ok) {
      const err = (await resp.json().catch(() => ({}))) as { code?: string; error?: string };
      throw new RemoteRangeError(
        err.code ?? 'SIDECAR_REMOTE_ERROR',
        err.error ?? `Sidecar inspect failed: HTTP ${resp.status}`,
        resp.status,
      );
    }
    return (await resp.json()) as SidecarInspectResponse;
  }

  async estimateSlice(params: {
    source: RemoteProviderConfig;
    bbox?: [number, number, number, number];
    maxZoom?: number;
    bullseye?: BullseyeLocationInput[];
    maxGapBytes?: number;
    maxSpanBytes?: number;
    index?: ZimSpatialIndex;
  }): Promise<SidecarEstimateResponse> {
    const resp = await lanFetch(`${this.baseUrl}/api/remote/slice/estimate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        source: toSidecarSourcePayload(params.source),
        bbox: params.bbox,
        max_zoom: params.maxZoom,
        bullseye: params.bullseye ?? [],
        max_gap_bytes: params.maxGapBytes,
        max_span_bytes: params.maxSpanBytes,
        index: params.index,
      }),
    });
    if (!resp.ok) {
      const err = (await resp.json().catch(() => ({}))) as { code?: string; error?: string };
      throw new RemoteRangeError(
        err.code ?? 'SIDECAR_REMOTE_ERROR',
        err.error ?? `Sidecar estimate failed: HTTP ${resp.status}`,
        resp.status,
      );
    }
    return (await resp.json()) as SidecarEstimateResponse;
  }

  async pullSlice(params: {
    source: RemoteProviderConfig;
    bbox?: [number, number, number, number];
    maxZoom?: number;
    bullseye?: BullseyeLocationInput[];
    maxGapBytes?: number;
    maxSpanBytes?: number;
    outputFilename?: string;
    outPath?: string;
    title?: string;
    region?: string;
    index?: ZimSpatialIndex;
  }): Promise<SidecarPullResponse> {
    const resp = await lanFetch(`${this.baseUrl}/api/remote/slice/pull`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      timeoutMs: 45_000,
      body: JSON.stringify({
        source: toSidecarSourcePayload(params.source),
        bbox: params.bbox,
        max_zoom: params.maxZoom,
        bullseye: params.bullseye ?? [],
        max_gap_bytes: params.maxGapBytes,
        max_span_bytes: params.maxSpanBytes,
        output_filename: params.outputFilename,
        out_path: params.outPath,
        title: params.title,
        region: params.region,
        index: params.index,
      }),
    });
    if (!resp.ok) {
      const err = (await resp.json().catch(() => ({}))) as { code?: string; error?: string };
      throw new RemoteRangeError(
        err.code ?? 'SIDECAR_REMOTE_ERROR',
        err.error ?? `Sidecar pull failed: HTTP ${resp.status}`,
        resp.status,
      );
    }
    return (await resp.json()) as SidecarPullResponse;
  }
}
