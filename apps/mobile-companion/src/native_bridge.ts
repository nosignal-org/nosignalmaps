import { Capacitor, registerPlugin } from '@capacitor/core';
import { normalizeRemoteCatalogProject } from './remote_catalog_filter';

export interface LoopbackArchiveSummary {
  archiveId: string;
  filename: string;
  title: string;
  region: string;
  sizeBytes: number;
  bounds?: [number, number, number, number];
  tileCount?: number;
  sha256?: string;
  hasSpatialIndex: boolean;
  tiers: string[];
  tierZooms?: Record<string, [number, number]>;
  layerKind?: string;
  hasRouting?: boolean;
  routingModes?: string[];
  coverageUrl?: string;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  isUiPack?: boolean;
  storageOrigin?: 'internal' | 'microsd_saf' | 'microsd_app' | string;
  localPath?: string;
  addendumOf?: string;
  addendumSeq?: number;
}

export interface SafDirectoryEntry {
  treeUri: string;
  displayName: string;
  zimCount: number;
  idxCount?: number;
  isFat32?: boolean;
  storageOrigin?: 'microsd_saf' | 'microsd_app' | string;
  addedAtIso?: string;
}

export interface SafDirectoryPickResult {
  picked: boolean;
  cancelled?: boolean;
  directory?: SafDirectoryEntry;
  registeredCount: number;
  isFat32?: boolean;
  warning?: string;
  error?: string;
}

export interface SafDirectoryListResult {
  directories: SafDirectoryEntry[];
}

export interface SafDirectoryRemoveResult {
  removed: boolean;
  unregisteredCount?: number;
}

export interface LoopbackServerStatus {
  loopbackBaseUrl: string;
  archiveCount: number;
  libzimLinked: boolean;
  rustZimEngine?: boolean;
  archives?: LoopbackArchiveSummary[];
}

export interface DiscoveredLanServer {
  baseUrl: string;
  host: string;
  port: number;
  label: string;
  source: string;
  kind: 'catalog' | 'downloads' | 'mesh_node' | 'bonjour' | string;
  packCount?: number;
  authRequired: boolean;
}

export interface BootstrapMeshSeed {
  endpointId: string;
  relayUrl?: string;
  directAddrs?: string[];
  role: string;
}

export interface MeshBlobPullSeed {
  endpointId: string;
  relayUrl?: string;
  directAddrs?: string[];
}

export interface PullMeshBlobRequest {
  id: string;
  blake3Root: string;
  filename: string;
  sizeBytes: number;
  meshSeeds: MeshBlobPullSeed[];
}

export interface PullMeshBlobResult {
  id: string;
  status: string;
}

export interface TrackRecordingStatus {
  recording: boolean;
  pointCount: number;
  durationSeconds: number;
  distanceMeters: number;
  trackId?: string;
  gpxPath?: string;
}

export interface ExportTrackGpxResult {
  ok: boolean;
  gpxPath?: string;
  gpx?: string;
  pointCount?: number;
  error?: string;
}

export interface BootstrapSeedGate {
  url: string;
  requiresToken: boolean;
}

export interface BootstrapHttpMirror {
  id: string;
  label: string;
  url: string;
  priority: number;
}

export interface SeedNetworkBootstrap {
  schema: string;
  channel: string;
  catalogSeq: number;
  issuedAt: string;
  expiresAt: string;
  meshSeeds: BootstrapMeshSeed[];
  seedGate?: BootstrapSeedGate;
  httpMirrors: BootstrapHttpMirror[];
  catalogUrl?: string;
  transferPolicy?: {
    p2p_piece_size_bytes?: number;
    wan_max_per_peer_inflight?: number;
    lan_max_per_peer_inflight?: number;
    lan_prefer_http_range?: boolean;
    lan_max_rtt_ms?: number;
    hybrid_r2_webseed_enabled?: boolean;
    r2_range_chunk_bytes?: number;
    r2_max_concurrent_streams?: number;
    stall_timeout_s?: number;
    allow_r2_for_metered?: boolean;
  };
  clientVersions?: {
    mesh_node?: {
      latest: string;
      min_recommended: string;
      min_seed_gate: string;
      release_url?: string | null;
      manifest_url?: string | null;
      notes?: string | null;
    } | null;
    map_ios?: {
      latest: string;
      min_recommended: string;
      min_seed_gate: string;
      release_url?: string | null;
      manifest_url?: string | null;
      notes?: string | null;
    } | null;
    map_android?: {
      latest: string;
      min_recommended: string;
      min_seed_gate: string;
      release_url?: string | null;
      manifest_url?: string | null;
      notes?: string | null;
    } | null;
  };
  publisherPubkey: string;
  signatureAlg: string;
  signature: string;
}

export interface SeedBootstrapFetchResult {
  bootstrapUrl: string;
  bootstrap: SeedNetworkBootstrap;
  catalogPacks: RemoteCatalogPack[];
}

export interface SeedGateLeaseResult {
  status: 'granted' | 'swarm_healthy' | 'denied';
  presignedUrl?: string;
  expiresInSeconds?: number;
  stage?: string;
  leaseId?: string;
  reason?: string;
  message?: string;
  activePeers: BootstrapMeshSeed[];
}

export interface RemoteCatalogPack {
  id: string;
  filename: string;
  title: string;
  region: string;
  project: string;
  url: string;
  idxUrl?: string | null;
  sizeBytes?: number;
  bounds?: [number, number, number, number];
  tileCount?: number;
  blake3Root?: string;
  sourceKind?: 'lan' | 'bootstrap' | 'mirror';
  layerKind?: string;
  hasRouting?: boolean;
  routingModes?: string[];
  coverageUrl?: string;
  uhdCoverageBoxes?: Array<[number, number, number, number]>;
  overlaysBasePacks?: string[];
  tierZooms?: Record<string, [number, number]>;
  r2Key?: string;
  sliceable?: boolean;
}

export function normalizeCoverageBoxes(raw: unknown): Array<[number, number, number, number]> | undefined {
  if (!Array.isArray(raw) || raw.length === 0) return undefined;
  // Support both single 4-number box `[w, s, e, n]` and multi-box array `[[w, s, e, n], ...]`
  if (raw.length === 4 && raw.every((v) => typeof v === 'number' && Number.isFinite(v))) {
    return [[raw[0] as number, raw[1] as number, raw[2] as number, raw[3] as number]];
  }
  const out: Array<[number, number, number, number]> = [];
  for (const item of raw) {
    if (Array.isArray(item) && item.length === 4) {
      const nums = item.map((v) => Number(v));
      if (nums.every((n) => Number.isFinite(n))) {
        out.push([nums[0], nums[1], nums[2], nums[3]]);
      }
    }
  }
  return out.length > 0 ? out : undefined;
}

export function isMarineUhdOverlayArchive(item: {
  filename?: string;
  layerKind?: string;
  layer_kind?: string;
  tiers?: string[];
}): boolean {
  const lk = String(item.layerKind ?? item.layer_kind ?? '').trim().toLowerCase();
  if (lk === 'marine-s102-uhd' || lk === 'marine_s102_uhd' || lk === 's102-uhd') return true;
  if (Array.isArray(item.tiers) && item.tiers.includes('marine-s102-uhd')) return true;
  return /(?:marinezim_s102_uhd_|nosignal_marine_(?:s102|bathy)_uhd_)/i.test(String(item.filename ?? ''));
}

export function isTerrainUhdOverlayArchive(item: {
  filename?: string;
  layerKind?: string;
  layer_kind?: string;
  layerType?: string;
  layer_type?: string;
  tiers?: string[];
  tierZooms?: Record<string, [number, number]>;
}): boolean {
  if (isMarineUhdOverlayArchive(item)) return false;
  const lk = String(
    item.layerKind ?? item.layer_kind ?? item.layerType ?? item.layer_type ?? '',
  )
    .trim()
    .toLowerCase();
  if (lk === 'terrain-uhd' || lk === 'terrain_uhd') return true;
  if (/^nosignal_terrain_uhd_/i.test(String(item.filename ?? ''))) return true;
  const lidarZoom = item.tierZooms?.['terrain-lidar'];
  if (Array.isArray(lidarZoom) && lidarZoom.length === 2 && lidarZoom[0] >= 16) {
    return !Array.isArray(item.tiers) || !item.tiers.includes('terrain-base');
  }
  return false;
}

export function isRoutingArchive(item: {
  filename?: string;
  project?: string;
  layerKind?: string;
  layer_kind?: string;
  tiers?: string[];
  hasRouting?: boolean;
  has_routing?: boolean;
}): boolean {
  const lk = String(item.layerKind ?? item.layer_kind ?? '').trim().toLowerCase();
  const proj = String(item.project ?? '').trim().toLowerCase();
  if (lk === 'routing' || proj === 'routing') return true;
  if (Array.isArray(item.tiers) && item.tiers.includes('routing')) return true;
  if (item.hasRouting === true || item.has_routing === true) return true;
  const lower = String(item.filename ?? '').toLowerCase();
  return /^(?:nosignal_routing_|routing_)/.test(lower) || lower.includes('_routing_');
}

export function isAddressesArchive(item: {
  filename?: string;
  project?: string;
  layerKind?: string;
  layer_kind?: string;
  tiers?: string[];
}): boolean {
  const lk = String(item.layerKind ?? item.layer_kind ?? '').trim().toLowerCase();
  const proj = String(item.project ?? '').trim().toLowerCase();
  if (lk === 'addresses' || lk === 'address' || proj === 'addresses' || proj === 'address') return true;
  if (Array.isArray(item.tiers) && (item.tiers.includes('addresses') || item.tiers.includes('address'))) {
    return true;
  }
  const lower = String(item.filename ?? '').toLowerCase();
  return /^(?:nosignal_addresses_|addresses_)/.test(lower) || lower.includes('_addresses_');
}

export function isAndroidPlatform(): boolean {
  try {
    return Capacitor.getPlatform() === 'android';
  } catch {
    return false;
  }
}

export function stripHostBracketsAndScope(rawHost: string): string {
  let h = rawHost.trim().toLowerCase();
  if (h.startsWith('[') && h.endsWith(']') && h.length >= 2) {
    h = h.slice(1, -1);
  }
  const pct = h.indexOf('%');
  if (pct >= 0) {
    h = h.slice(0, pct);
  }
  return h;
}

export function isLoopbackHostname(rawHost: string): boolean {
  const h = stripHostBracketsAndScope(rawHost);
  return h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '::ffff:127.0.0.1';
}

export function isPrivateOrLanHostname(rawHost: string): boolean {
  const h = stripHostBracketsAndScope(rawHost);
  if (!h) return false;
  if (isLoopbackHostname(h)) return true;
  if (h.endsWith('.local') || h.endsWith('.lan') || h.endsWith('.home.arpa')) return true;
  if (/^10\./.test(h) || /^192\.168\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h)) return true;
  // IPv6 ULA (fc00::/7 -> fc/fd) and link-local (fe80::/10 -> fe8/fe9/fea/feb)
  if (h.includes(':')) {
    if (/^(fc|fd)[0-9a-f]{0,2}:/.test(h) || /^fe[89ab][0-9a-f]:/.test(h)) return true;
    if (h.startsWith('::ffff:')) {
      const mapped = h.slice('::ffff:'.length);
      return /^10\./.test(mapped) || /^192\.168\./.test(mapped) || /^172\.(1[6-9]|2\d|3[01])\./.test(mapped);
    }
  }
  return false;
}

export interface LanHttpProxyRequest {
  url: string;
  method?: string;
  headers?: Record<string, string>;
  body?: string;
  timeoutMs?: number;
  binary?: boolean;
}

export interface LanHttpProxyResponse {
  status: number;
  statusText: string;
  ok: boolean;
  headers?: Record<string, string>;
  bodyText?: string;
  bodyBase64?: string;
}

function decodeBase64ToBytes(b64: string): Uint8Array<ArrayBuffer> {
  const bin = atob(b64);
  const bytes = new Uint8Array(new ArrayBuffer(bin.length));
  for (let i = 0; i < bin.length; i += 1) {
    bytes[i] = bin.charCodeAt(i);
  }
  return bytes;
}

/**
 * Fetch helper that preserves Android's loopback-only `network_security_config.xml` and
 * `allowMixedContent: false` WebView posture by routing non-loopback `http://` LAN/NOMAD
 * requests through `NoSignalNative.proxyLanHttpRequest` on Android native, while delegating
 * all other requests (Web, iOS, HTTPS, `127.0.0.1`) directly to `fetch()`.
 */
export async function lanFetch(
  url: string,
  init?: {
    method?: string;
    headers?: Record<string, string>;
    body?: string;
    signal?: AbortSignal;
    timeoutMs?: number;
    binary?: boolean;
  },
): Promise<Response> {
  let shouldProxyOnAndroid = false;
  if (Capacitor.isNativePlatform() && isAndroidPlatform()) {
    try {
      const parsed = new URL(url);
      if (parsed.protocol === 'http:' && !isLoopbackHostname(parsed.hostname) && isPrivateOrLanHostname(parsed.hostname)) {
        shouldProxyOnAndroid = true;
      }
    } catch {
      shouldProxyOnAndroid = false;
    }
  }

  if (shouldProxyOnAndroid) {
    const res = await NativePlugin.proxyLanHttpRequest({
      url,
      method: init?.method ?? 'GET',
      headers: init?.headers,
      body: init?.body,
      timeoutMs: init?.timeoutMs ?? 12_000,
      binary: Boolean(init?.binary),
    });
    const respHeaders = new Headers(res.headers ?? {});
    const status = typeof res.status === 'number' && res.status >= 200 && res.status <= 599 ? res.status : 502;
    if (status === 204 || status === 304) {
      return new Response(null, { status, statusText: res.statusText ?? '', headers: respHeaders });
    }
    if (init?.binary && typeof res.bodyBase64 === 'string') {
      return new Response(decodeBase64ToBytes(res.bodyBase64), {
        status,
        statusText: res.statusText ?? '',
        headers: respHeaders,
      });
    }
    return new Response(res.bodyText ?? '', {
      status,
      statusText: res.statusText ?? '',
      headers: respHeaders,
    });
  }

  return fetch(url, {
    method: init?.method,
    headers: init?.headers,
    body: init?.body,
    signal: init?.signal,
  });
}

export interface StreamingDownloadRequest {
  id: string;
  url: string;
  filename: string;
  idxUrl?: string;
  requiresUnmetered?: boolean;
  requiresCharging?: boolean;
  initialDelaySeconds?: number;
}

export interface RangeSlicePaceRing {
  id: string;
  radiusMi: number;
  minZoom: number;
  maxZoom: number;
}

export interface RangeSliceDownloadRequest {
  id: string;
  url: string;
  idxUrl: string;
  sliceFilename: string;
  sliceTitle: string;
  paceCenter?: { lon: number; lat: number };
  paceRings?: RangeSlicePaceRing[];
  polygon?: Array<[number, number]>;
  bbox?: [number, number, number, number];
  requiresUnmetered?: boolean;
}

export interface StreamingDownloadStatus {
  id: string;
  filename: string;
  url?: string;
  bytesWritten: number;
  totalBytes: number;
  state: 'queued' | 'starting' | 'running' | 'downloading_index' | 'downloading' | 'completed' | 'failed' | 'cancelled';
  transportPath?: string;
  localPath?: string;
  error?: string;
}

export interface GeoPositionFix {
  lat: number;
  lon: number;
  altM: number | null;
  accuracyM: number;
  speedMps: number | null;
  timestampIso: string;
}

export interface DropHotspotState {
  active: boolean;
  ssid?: string;
  password?: string;
  security?: string;
  gatewayIp?: string;
  dropPort?: number;
  wifiTuple?: [string, string, string] | string[];
  wifiQrString?: string;
  transport?: string;
  error?: string;
}

export interface DropHotspotJoinOptions {
  ssid: string;
  password: string;
  security?: string;
}

export interface DropHotspotJoinResult {
  joined: boolean;
  ssid: string;
  security: string;
  transport: string;
  error?: string;
}

export interface MultipeerDropOptions {
  missionName?: string;
  manifestRoot?: string;
}

export interface MultipeerDropState {
  active: boolean;
  serviceType?: string;
  missionName?: string;
  manifestRoot?: string;
  peerCount: number;
  transport: string;
}

export interface DropTransportState {
  platform: string;
  transport: string;
  onSharedLan: boolean;
  hasCellSignal: boolean;
  hotspotActive: boolean;
  multipeerActive: boolean;
  peerCount: number;
  requiresHotspot: boolean;
  gatewayIp?: string;
}

export interface DropBatteryState {
  batteryPct: number;
  charging: boolean;
  idleSeconds: number;
  lowBatteryWarning: boolean;
  shouldStopSharing: boolean;
  reasons: string[];
}

export interface OperatorAuthResult {
  authenticated: boolean;
  method: string;
  error?: string;
}

export type MeshRelayMode = 'disabled' | 'default' | 'public_relay';

export interface MeshNodeStatus {
  available: boolean;
  running: boolean;
  endpointId?: string;
  privateSyncEndpointId?: string;
  relayMode: string;
  activeDropSession?: boolean;
  error?: string;
}

export interface MeshLanDropResult {
  blake3Root: string;
  sizeBytes: number;
  blobTicket: string;
  compactUri: string;
  qrUri: string;
}

export interface MeshDropSessionState {
  active: boolean;
  sessionId?: string;
  manifestRoot?: string;
  allowedRootsCount?: number;
  dropPort?: number;
  error?: string;
}

export interface MeshRangePullOptions {
  ticketOrUri: string;
  zimIdxJson: string;
  west: number;
  south: number;
  east: number;
  north: number;
  maxZoom?: number;
  outDir?: string;
}

export interface MeshRangePullResult {
  blake3Root: string;
  tilesExtracted: number;
  bytesExtracted: number;
  outDir: string;
  error?: string;
}

export interface DeviceStorageInfo {
  availableBytes: number;
  totalBytes: number;
  safeReserveBytes: number;
  isFat32: boolean;
  maxSingleFileBytes: number;
  volumeLabel: string;
  storageOrigin?: 'internal' | 'microsd_saf' | 'microsd_app' | 'browser_opfs' | string;
  source?: 'ios_important_usage' | 'android_statfs' | 'browser_storage_estimate' | 'fallback';
}

export interface DeviceNetworkStatus {
  connectionType: 'wifi' | 'cellular' | 'ethernet' | 'none' | 'unknown';
  isExpensive: boolean;
  isConstrained: boolean;
  isMetered: boolean;
  connected?: boolean;
  downlinkMbps?: number;
}

export const FAT32_MAX_SINGLE_FILE_BYTES = 4_294_967_295;

export function computeSafeReserveBytes(totalBytes: number): number {
  const minReserve = 500 * 1024 * 1024; // 500 MiB
  const maxReserve = 2 * 1024 * 1024 * 1024; // 2 GiB
  if (!Number.isFinite(totalBytes) || totalBytes <= 0) {
    return minReserve;
  }
  return Math.min(maxReserve, Math.max(minReserve, Math.floor(totalBytes * 0.1)));
}

interface NoSignalNativePlugin {
  startLoopbackServer(opts?: { preferredPort?: number }): Promise<LoopbackServerStatus>;
  registerZimFile(opts: { path: string }): Promise<{ archiveId: string; filename: string }>;
  getRegisteredArchives(): Promise<{ archives: LoopbackArchiveSummary[] }>;
  deleteDownloadedArchive(opts: { archiveId: string }): Promise<{ deleted: boolean }>;
  // Android SAF microSD / USB external ZIM directory management (TDD §3.2)
  pickZimDirectory(): Promise<SafDirectoryPickResult>;
  pickSafDirectory?(): Promise<SafDirectoryPickResult>;
  listSafDirectories(): Promise<SafDirectoryListResult>;
  removeSafDirectory(opts: { treeUri: string }): Promise<SafDirectoryRemoveResult>;
  discoverLanServers(opts?: { timeoutSeconds?: number }): Promise<{ count: number; servers: DiscoveredLanServer[] }>;
  fetchSeedBootstrap(opts: {
    bootstrapUrl: string;
    trustedPubkeyHex?: string;
    trustedPubkeyHexes?: string[];
  }): Promise<SeedBootstrapFetchResult>;
  getCachedSeedBootstrap(): Promise<{ cached: boolean; bootstrapUrl?: string; bootstrap?: SeedNetworkBootstrap }>;
  requestSeedGateLease(opts: {
    seedGateUrl: string;
    filename: string;
    blake3Root: string;
    inviteToken?: string;
    relayUrl?: string;
  }): Promise<SeedGateLeaseResult>;
  fetchRemoteCatalog(opts: { baseUrl: string }): Promise<{ packs: RemoteCatalogPack[] }>;
  startBackgroundDownload(opts: StreamingDownloadRequest): Promise<StreamingDownloadStatus>;
  startRangeSliceDownload(opts: RangeSliceDownloadRequest): Promise<StreamingDownloadStatus>;
  pullMeshBlob(opts: PullMeshBlobRequest): Promise<PullMeshBlobResult>;
  getDownloadStatus(opts: { id: string }): Promise<StreamingDownloadStatus | null>;
  cancelDownload(opts?: { id?: string }): Promise<{ cancelled: boolean; count?: number }>;
  cancelAllDownloads(): Promise<{ cancelled: boolean; count: number }>;
  getActiveDownloadCount(): Promise<{ count: number }>;
  getDeviceStorageInfo(): Promise<DeviceStorageInfo>;
  getNetworkStatus(): Promise<DeviceNetworkStatus>;
  startTrackRecording(opts: { trackId: string }): Promise<{ trackId: string; recording: boolean }>;
  stopTrackRecording(): Promise<{ recording: boolean; gpxPath?: string }>;
  getTrackRecordingStatus(): Promise<TrackRecordingStatus>;
  exportTrackGpx(opts?: { trackId?: string }): Promise<ExportTrackGpxResult & { gpxXml?: string }>;
  scheduleOffPeakSync(opts: {
    earliestBeginEpochSeconds: number;
    requiresExternalPower: boolean;
    requiresUnmeteredNetwork: boolean;
  }): Promise<{ scheduled: boolean; taskIdentifier: string }>;
  startLocalDropHotspot(opts?: { missionName?: string; manifestRoot?: string }): Promise<DropHotspotState>;
  stopLocalDropHotspot(): Promise<{ active: boolean }>;
  joinDropHotspot(opts: DropHotspotJoinOptions): Promise<DropHotspotJoinResult>;
  leaveDropHotspot(): Promise<{ joined: boolean }>;
  startMultipeerDrop(opts?: MultipeerDropOptions): Promise<MultipeerDropState>;
  stopMultipeerDrop(): Promise<{ active: boolean }>;
  getDropTransportState(): Promise<DropTransportState>;
  getDropBatteryState(): Promise<DropBatteryState>;
  authenticateOperator(opts: { reason: string }): Promise<OperatorAuthResult>;
  // Embedded NoSignalMesh (Iroh P2P) UniFFI methods
  startMeshNode(opts?: { relayMode?: MeshRelayMode }): Promise<MeshNodeStatus>;
  stopMeshNode(): Promise<MeshNodeStatus>;
  getMeshStatus(): Promise<MeshNodeStatus>;
  startMeshLanDrop(opts: { zimPath: string; missionName?: string }): Promise<MeshLanDropResult>;
  startMeshDropSession(opts: {
    manifestRoot: string;
    idleTimeoutSecs?: number;
    minBatteryPct?: number;
  }): Promise<MeshDropSessionState>;
  stopMeshDropSession(): Promise<MeshDropSessionState>;
  pullMeshZimIdxRanges(opts: MeshRangePullOptions): Promise<MeshRangePullResult>;
  encodeMeshQr(opts: { payloadJson: string }): Promise<{ uri: string }>;
  decodeMeshQr(opts: { uri: string }): Promise<{ payloadJson: string }>;
  proxyLanHttpRequest(opts: LanHttpProxyRequest): Promise<LanHttpProxyResponse>;
}

interface NoSignalGeolocationPlugin {
  getCurrentPosition(): Promise<GeoPositionFix>;
}

interface NoSignalBarcodePlugin {
  scanQrTicket(): Promise<{ rawValue: string }>;
}

const NativePlugin = registerPlugin<NoSignalNativePlugin>('NoSignalNative');
const GeolocationPlugin = registerPlugin<NoSignalGeolocationPlugin>('NoSignalGeolocation');
const BarcodePlugin = registerPlugin<NoSignalBarcodePlugin>('NoSignalBarcode');

/**
 * Canonical 44-method native bridge contract matching `ANDROID_APP_TDD.md` §3.2 + P0/P1 E2E upgrades
 * (42 `NoSignalNative` + 1 `NoSignalGeolocation` + 1 `NoSignalBarcode`).
 */
export const ANDROID_NATIVE_BRIDGE_CONTRACT = {
  NoSignalNative: [
    // Loopback & ZIMs (7)
    'startLoopbackServer',
    'registerZimFile',
    'getRegisteredArchives',
    'deleteDownloadedArchive',
    'pickZimDirectory',
    'listSafDirectories',
    'removeSafDirectory',
    // Discovery & Online Sync (6)
    'discoverLanServers',
    'fetchSeedBootstrap',
    'getCachedSeedBootstrap',
    'requestSeedGateLease',
    'fetchRemoteCatalog',
    'scheduleOffPeakSync',
    // Downloads & Slicing (7)
    'startBackgroundDownload',
    'startRangeSliceDownload',
    'pullMeshBlob',
    'getDownloadStatus',
    'cancelDownload',
    'cancelAllDownloads',
    'getActiveDownloadCount',
    // Device Storage & Network Guardrails (2)
    'getDeviceStorageInfo',
    'getNetworkStatus',
    // Tracks & Auth (5)
    'startTrackRecording',
    'stopTrackRecording',
    'getTrackRecordingStatus',
    'exportTrackGpx',
    'authenticateOperator',
    // NoSignalDrop Transport (8)
    'startLocalDropHotspot',
    'stopLocalDropHotspot',
    'joinDropHotspot',
    'leaveDropHotspot',
    'startMultipeerDrop',
    'stopMultipeerDrop',
    'getDropTransportState',
    'getDropBatteryState',
    // Embedded Mesh UniFFI (9)
    'startMeshNode',
    'stopMeshNode',
    'getMeshStatus',
    'startMeshLanDrop',
    'startMeshDropSession',
    'stopMeshDropSession',
    'pullMeshZimIdxRanges',
    'encodeMeshQr',
    'decodeMeshQr',
  ] as const,
  NoSignalGeolocation: ['getCurrentPosition'] as const,
  NoSignalBarcode: ['scanQrTicket'] as const,
} as const;

/**
 * Unified TypeScript bridge to Android (`NoSignalNative` + pure-Rust UniFFI `libopenmapzim_iroh.so` +
 * SAF zero-copy microSD + `WorkManager` + `TrackForegroundService` + CameraX/ZXing) and iOS
 * (`NoSignalNative` + `NoSignalMeshFFI` + `URLSessionDownloadTask` + `CoreLocation` + `BGProcessingTask`),
 * with clean offline Web/OPFS fallbacks.
 */
export class NoSignalNativeBridge {
  readonly isNative: boolean;
  readonly platform: string;

  constructor() {
    this.isNative = Capacitor.isNativePlatform();
    this.platform = Capacitor.getPlatform();
  }

  async startLoopbackServer(preferredPort = 0): Promise<LoopbackServerStatus> {
    if (this.isNative) {
      return NativePlugin.startLoopbackServer({ preferredPort });
    }
    return {
      loopbackBaseUrl: window.location.origin,
      archiveCount: 0,
      libzimLinked: false,
      rustZimEngine: false,
      archives: [],
    };
  }

  async registerZimFile(path: string): Promise<{ archiveId: string; filename: string }> {
    if (this.isNative) {
      return NativePlugin.registerZimFile({ path });
    }
    const filename = path.split('/').pop() || path;
    return {
      archiveId: filename.replace(/\.zim$/i, ''),
      filename,
    };
  }

  async getRegisteredArchives(): Promise<LoopbackArchiveSummary[]> {
    if (this.isNative) {
      const res = await NativePlugin.getRegisteredArchives();
      return Array.isArray(res?.archives) ? res.archives : [];
    }
    return [];
  }

  async deleteDownloadedArchive(archiveId: string): Promise<boolean> {
    if (this.isNative) {
      const res = await NativePlugin.deleteDownloadedArchive({ archiveId });
      return Boolean(res?.deleted);
    }
    return false;
  }

  async pickZimDirectory(): Promise<SafDirectoryPickResult> {
    if (this.isNative && this.platform === 'android') {
      return NativePlugin.pickZimDirectory();
    }
    return {
      picked: false,
      cancelled: true,
      registeredCount: 0,
      error: 'microSD/USB folder mounting requires the Android app.',
    };
  }

  /** Alias for `pickZimDirectory()` so callers using either SAF naming convention work seamlessly. */
  async pickSafDirectory(): Promise<SafDirectoryPickResult> {
    return this.pickZimDirectory();
  }

  async listSafDirectories(): Promise<SafDirectoryEntry[]> {
    if (this.isNative && this.platform === 'android') {
      const res = await NativePlugin.listSafDirectories();
      return Array.isArray(res?.directories) ? res.directories : [];
    }
    return [];
  }

  async removeSafDirectory(treeUri: string): Promise<SafDirectoryRemoveResult> {
    if (this.isNative && this.platform === 'android') {
      return NativePlugin.removeSafDirectory({ treeUri });
    }
    return { removed: false, unregisteredCount: 0 };
  }

  async discoverLanServers(timeoutSeconds = 3.5): Promise<DiscoveredLanServer[]> {
    if (this.isNative) {
      const res = await NativePlugin.discoverLanServers({ timeoutSeconds });
      return Array.isArray(res?.servers) ? res.servers : [];
    }
    return [];
  }

  async fetchSeedBootstrap(opts: {
    bootstrapUrl: string;
    trustedPubkeyHex?: string;
    trustedPubkeyHexes?: string[];
  }): Promise<SeedBootstrapFetchResult> {
    if (this.isNative) {
      const res = await NativePlugin.fetchSeedBootstrap(opts);
      const rawSeeds = Array.isArray(res.bootstrap?.meshSeeds) ? res.bootstrap.meshSeeds : [];
      const normalizedSeeds: BootstrapMeshSeed[] = rawSeeds.map((s) => {
        const rec = s as unknown as Record<string, unknown>;
        const rawAddrs = s.directAddrs ?? rec.direct_addrs;
        const directAddrs = Array.isArray(rawAddrs)
          ? rawAddrs.map((a) => String(a)).filter((a) => a.trim().length > 0)
          : undefined;
        return {
          endpointId: String(s.endpointId ?? rec.endpoint_id ?? ''),
          relayUrl: typeof s.relayUrl === 'string' && s.relayUrl
            ? s.relayUrl
            : typeof rec.relay_url === 'string' && rec.relay_url
              ? rec.relay_url
              : undefined,
          directAddrs: directAddrs && directAddrs.length > 0 ? directAddrs : undefined,
          role: String(s.role ?? 'seed'),
        };
      });
      const rawPacks = Array.isArray(res.catalogPacks) ? res.catalogPacks : [];
      const catalogPacks: RemoteCatalogPack[] = rawPacks.map((p) => {
        const rec = p as unknown as Record<string, unknown>;
        const layerKind = typeof p.layerKind === 'string'
          ? p.layerKind
          : typeof rec.layer_kind === 'string'
            ? rec.layer_kind
            : undefined;
        return {
          ...p,
          project: normalizeRemoteCatalogProject(p.filename, p.project, layerKind),
          blake3Root: typeof p.blake3Root === 'string' && p.blake3Root
            ? p.blake3Root
            : typeof rec.blake3_root === 'string' && rec.blake3_root
              ? rec.blake3_root
              : undefined,
          sizeBytes: typeof p.sizeBytes === 'number'
            ? p.sizeBytes
            : typeof rec.size_bytes === 'number'
              ? rec.size_bytes
              : undefined,
          layerKind,
          hasRouting: typeof p.hasRouting === 'boolean'
            ? p.hasRouting
            : typeof rec.has_routing === 'boolean'
              ? rec.has_routing
              : undefined,
          routingModes: Array.isArray(p.routingModes)
            ? p.routingModes
            : Array.isArray(rec.routing_modes)
              ? (rec.routing_modes as string[])
              : undefined,
          uhdCoverageBoxes: normalizeCoverageBoxes(
            p.uhdCoverageBoxes ?? rec.uhd_coverage_boxes ?? rec.coverage_boxes,
          ),
          tierZooms: (p.tierZooms ?? rec.tier_zooms) as Record<string, [number, number]> | undefined,
          r2Key: typeof p.r2Key === 'string' && p.r2Key
            ? p.r2Key
            : typeof rec.r2_key === 'string' && rec.r2_key
              ? rec.r2_key
              : undefined,
          sliceable: typeof p.sliceable === 'boolean'
            ? p.sliceable
            : typeof rec.sidecar_bytes === 'number' && rec.sidecar_bytes > 0
              ? true
              : undefined,
        };
      });
      return {
        bootstrapUrl: res.bootstrapUrl,
        bootstrap: {
          ...res.bootstrap,
          meshSeeds: normalizedSeeds,
        },
        catalogPacks,
      };
    }
    throw new Error('Signed seed bootstrap verification requires the native iOS/Android app.');
  }

  async getCachedSeedBootstrap(): Promise<{ cached: boolean; bootstrapUrl?: string; bootstrap?: SeedNetworkBootstrap }> {
    if (this.isNative) {
      return NativePlugin.getCachedSeedBootstrap();
    }
    return { cached: false };
  }

  async requestSeedGateLease(opts: {
    seedGateUrl: string;
    filename: string;
    blake3Root: string;
    inviteToken?: string;
    relayUrl?: string;
  }): Promise<SeedGateLeaseResult> {
    if (this.isNative) {
      return NativePlugin.requestSeedGateLease(opts);
    }
    return {
      status: 'denied',
      reason: 'native_required',
      message: 'Seed-Gate R2 leases require the native iOS/Android app.',
      activePeers: [],
    };
  }

  async fetchRemoteCatalog(baseUrl: string): Promise<RemoteCatalogPack[]> {
    const cleanBase = baseUrl.trim().replace(/\/+$/, '');
    if (this.isNative) {
      const res = await NativePlugin.fetchRemoteCatalog({ baseUrl: cleanBase });
      const raw = Array.isArray(res?.packs) ? res.packs : [];
      return raw.map((p) => {
        const rec = p as unknown as Record<string, unknown>;
        const layerKind = typeof p.layerKind === 'string'
          ? p.layerKind
          : typeof rec.layer_kind === 'string'
            ? rec.layer_kind
            : undefined;
        return {
          ...p,
          project: normalizeRemoteCatalogProject(p.filename, p.project, layerKind),
          layerKind,
          hasRouting: typeof p.hasRouting === 'boolean'
            ? p.hasRouting
            : typeof rec.has_routing === 'boolean'
              ? rec.has_routing
              : undefined,
          routingModes: Array.isArray(p.routingModes)
            ? p.routingModes
            : Array.isArray(rec.routing_modes)
              ? (rec.routing_modes as string[])
              : undefined,
          coverageUrl: typeof p.coverageUrl === 'string'
            ? p.coverageUrl
            : typeof rec.coverage_url === 'string'
              ? rec.coverage_url
              : undefined,
          uhdCoverageBoxes: normalizeCoverageBoxes(
            p.uhdCoverageBoxes ?? rec.uhd_coverage_boxes ?? rec.coverage_boxes,
          ),
          tierZooms: (p.tierZooms ?? rec.tier_zooms) as Record<string, [number, number]> | undefined,
          r2Key: typeof p.r2Key === 'string' && p.r2Key
            ? p.r2Key
            : typeof rec.r2_key === 'string' && rec.r2_key
              ? rec.r2_key
              : undefined,
          sliceable: typeof p.sliceable === 'boolean'
            ? p.sliceable
            : typeof rec.sidecar_bytes === 'number' && rec.sidecar_bytes > 0
              ? true
              : undefined,
        };
      });
    }
    // Web fallback: try /api/catalog.json directly
    const resp = await fetch(`${cleanBase}/api/catalog.json`, {
      headers: { Accept: 'application/json' },
    });
    if (!resp.ok) {
      throw new Error(`Catalog unavailable (${resp.status})`);
    }
    const payload = (await resp.json()) as {
      packs?: Array<{
        filename: string;
        title?: string;
        region?: string;
        project?: string;
        url?: string;
        idx_url?: string | null;
        size_bytes?: number;
        bounds?: [number, number, number, number];
        tile_count?: number;
        layer_kind?: string;
        layerKind?: string;
        has_routing?: boolean;
        hasRouting?: boolean;
        routing_modes?: string[];
        routingModes?: string[];
        coverage_url?: string;
        coverageUrl?: string;
        uhd_coverage_boxes?: unknown;
        coverage_boxes?: unknown;
        uhdCoverageBoxes?: unknown;
        tier_zooms?: Record<string, [number, number]>;
        tierZooms?: Record<string, [number, number]>;
      }>;
    };
    const items = Array.isArray(payload.packs) ? payload.packs : [];
    return items.map((p) => {
      const relUrl = p.url ?? `/downloads/${p.filename}`;
      const absUrl = relUrl.startsWith('http') ? relUrl : `${cleanBase}${relUrl}`;
      const absIdx = p.idx_url
        ? p.idx_url.startsWith('http')
          ? p.idx_url
          : `${cleanBase}${p.idx_url}`
        : null;
      const rawCovUrl = p.coverageUrl ?? p.coverage_url;
      const absCovUrl = rawCovUrl
        ? rawCovUrl.startsWith('http')
          ? rawCovUrl
          : `${cleanBase}${rawCovUrl.startsWith('/') ? '' : '/'}${rawCovUrl}`
        : undefined;
      const layerKind = p.layerKind ?? p.layer_kind;
      return {
        id: p.filename.replace(/\.zim$/i, ''),
        filename: p.filename,
        title: p.title ?? p.filename,
        region: p.region ?? p.filename.replace(/\.zim$/i, ''),
        project: normalizeRemoteCatalogProject(p.filename, p.project, layerKind),
        url: absUrl,
        idxUrl: absIdx,
        sizeBytes: p.size_bytes,
        bounds: p.bounds,
        tileCount: p.tile_count,
        layerKind,
        hasRouting: p.hasRouting ?? p.has_routing,
        routingModes: p.routingModes ?? p.routing_modes,
        coverageUrl: absCovUrl,
        uhdCoverageBoxes: normalizeCoverageBoxes(
          p.uhdCoverageBoxes ?? p.uhd_coverage_boxes ?? p.coverage_boxes,
        ),
        tierZooms: p.tierZooms ?? p.tier_zooms,
        r2Key: typeof (p as Record<string, unknown>).r2_key === 'string'
          ? ((p as Record<string, unknown>).r2_key as string).replace(/^\/+/, '') || undefined
          : typeof (p as Record<string, unknown>).r2Key === 'string'
            ? ((p as Record<string, unknown>).r2Key as string).replace(/^\/+/, '') || undefined
            : undefined,
        sliceable: typeof (p as Record<string, unknown>).sliceable === 'boolean'
          ? ((p as Record<string, unknown>).sliceable as boolean)
          : undefined,
      };
    });
  }

  async startBackgroundDownload(req: StreamingDownloadRequest): Promise<StreamingDownloadStatus> {
    if (this.isNative) {
      return NativePlugin.startBackgroundDownload(req);
    }
    return {
      id: req.id,
      filename: req.filename,
      url: req.url,
      bytesWritten: 0,
      totalBytes: -1,
      state: 'queued',
    };
  }

  async startRangeSliceDownload(req: RangeSliceDownloadRequest): Promise<StreamingDownloadStatus> {
    if (this.isNative) {
      return NativePlugin.startRangeSliceDownload(req);
    }
    return {
      id: req.id,
      filename: req.sliceFilename,
      url: req.url,
      bytesWritten: 0,
      totalBytes: 0,
      state: 'queued',
    };
  }

  async pullMeshBlob(opts: PullMeshBlobRequest): Promise<PullMeshBlobResult> {
    if (this.isNative) {
      return NativePlugin.pullMeshBlob(opts);
    }
    return {
      id: opts.id,
      status: 'unsupported_web',
    };
  }

  async getDownloadStatus(id: string): Promise<StreamingDownloadStatus | null> {
    if (this.isNative) {
      return NativePlugin.getDownloadStatus({ id });
    }
    return null;
  }

  async cancelDownload(id?: string): Promise<boolean> {
    if (this.isNative) {
      const res = await NativePlugin.cancelDownload(id ? { id } : {});
      return Boolean(res?.cancelled);
    }
    return false;
  }

  async cancelAllDownloads(): Promise<number> {
    if (this.isNative) {
      const res = await NativePlugin.cancelAllDownloads();
      return Number(res?.count ?? 0);
    }
    return 0;
  }

  async getActiveDownloadCount(): Promise<number> {
    if (this.isNative) {
      const res = await NativePlugin.getActiveDownloadCount();
      return Number(res?.count ?? 0);
    }
    return 0;
  }

  async getDeviceStorageInfo(): Promise<DeviceStorageInfo> {
    if (this.isNative) {
      try {
        const res = await NativePlugin.getDeviceStorageInfo();
        const totalBytes = Math.max(0, Number(res?.totalBytes ?? 0));
        const availableBytes = Math.max(0, Number(res?.availableBytes ?? 0));
        const isFat32 = Boolean(res?.isFat32);
        const safeReserveBytes =
          typeof res?.safeReserveBytes === 'number' && Number.isFinite(res.safeReserveBytes)
            ? Math.max(0, res.safeReserveBytes)
            : computeSafeReserveBytes(totalBytes);
        const maxSingleFileBytes =
          typeof res?.maxSingleFileBytes === 'number' && res.maxSingleFileBytes > 0
            ? res.maxSingleFileBytes
            : isFat32
              ? FAT32_MAX_SINGLE_FILE_BYTES
              : Math.max(totalBytes, 1_099_511_627_776);
        return {
          availableBytes,
          totalBytes,
          safeReserveBytes,
          isFat32,
          maxSingleFileBytes,
          volumeLabel: String(res?.volumeLabel || 'Device Storage'),
          storageOrigin: res?.storageOrigin ?? 'internal',
          source: res?.source,
        };
      } catch {
        // Fall through to browser storage estimate
      }
    }

    if (typeof navigator !== 'undefined' && navigator.storage && typeof navigator.storage.estimate === 'function') {
      try {
        const est = await navigator.storage.estimate();
        const totalBytes = Math.max(0, Number(est.quota ?? 0));
        const usageBytes = Math.max(0, Number(est.usage ?? 0));
        const availableBytes = Math.max(0, totalBytes - usageBytes);
        if (totalBytes > 0) {
          return {
            availableBytes,
            totalBytes,
            safeReserveBytes: computeSafeReserveBytes(totalBytes),
            isFat32: false,
            maxSingleFileBytes: Math.max(totalBytes, 1_099_511_627_776),
            volumeLabel: 'Browser Storage (OPFS)',
            storageOrigin: 'browser_opfs',
            source: 'browser_storage_estimate',
          };
        }
      } catch {
        // Fall through to safe fallback
      }
    }

    const fallbackTotal = 16 * 1024 * 1024 * 1024;
    const fallbackAvailable = 8 * 1024 * 1024 * 1024;
    return {
      availableBytes: fallbackAvailable,
      totalBytes: fallbackTotal,
      safeReserveBytes: computeSafeReserveBytes(fallbackTotal),
      isFat32: false,
      maxSingleFileBytes: fallbackTotal,
      volumeLabel: 'Local Browser Storage',
      storageOrigin: 'browser_opfs',
      source: 'fallback',
    };
  }

  async getNetworkStatus(): Promise<DeviceNetworkStatus> {
    if (this.isNative) {
      try {
        const res = await NativePlugin.getNetworkStatus();
        const rawType = String(res?.connectionType ?? 'unknown').toLowerCase();
        const connectionType: DeviceNetworkStatus['connectionType'] =
          rawType === 'wifi' || rawType === 'cellular' || rawType === 'ethernet' || rawType === 'none'
            ? rawType
            : 'unknown';
        const isExpensive = Boolean(res?.isExpensive || connectionType === 'cellular');
        const isConstrained = Boolean(res?.isConstrained);
        const isMetered = Boolean(res?.isMetered || isExpensive || isConstrained);
        return {
          connectionType,
          isExpensive,
          isConstrained,
          isMetered,
          connected: typeof res?.connected === 'boolean' ? res.connected : connectionType !== 'none',
          downlinkMbps: typeof res?.downlinkMbps === 'number' ? res.downlinkMbps : undefined,
        };
      } catch {
        // Fall through to browser connection API
      }
    }

    if (typeof navigator !== 'undefined') {
      if (navigator.onLine === false) {
        return {
          connectionType: 'none',
          isExpensive: false,
          isConstrained: false,
          isMetered: false,
          connected: false,
        };
      }
      const conn = (
        navigator as Navigator & {
          connection?: {
            type?: string;
            effectiveType?: string;
            saveData?: boolean;
            downlink?: number;
          };
        }
      ).connection;
      if (conn) {
        const raw = String(conn.type || '').toLowerCase();
        let connectionType: DeviceNetworkStatus['connectionType'] = 'unknown';
        if (raw === 'wifi') connectionType = 'wifi';
        else if (raw === 'cellular') connectionType = 'cellular';
        else if (raw === 'ethernet') connectionType = 'ethernet';
        else if (raw === 'none') connectionType = 'none';
        else if (conn.effectiveType && ['slow-2g', '2g', '3g', '4g'].includes(conn.effectiveType.toLowerCase())) {
          // On desktop browsers Chromium reports effectiveType='4g' without type; treat only saveData or explicit cellular as metered
          connectionType = 'wifi';
        }
        const isConstrained = Boolean(conn.saveData);
        const isExpensive = connectionType === 'cellular';
        const isMetered = isExpensive || isConstrained;
        return {
          connectionType,
          isExpensive,
          isConstrained,
          isMetered,
          connected: connectionType !== 'none',
          downlinkMbps: typeof conn.downlink === 'number' && Number.isFinite(conn.downlink) ? conn.downlink : undefined,
        };
      }
    }

    return {
      connectionType: 'unknown',
      isExpensive: false,
      isConstrained: false,
      isMetered: false,
      connected: true,
    };
  }

  async startTrackRecording(trackId: string): Promise<{ trackId: string; recording: boolean }> {
    if (this.isNative) {
      return NativePlugin.startTrackRecording({ trackId });
    }
    return { trackId, recording: true };
  }

  async stopTrackRecording(): Promise<{ recording: boolean; gpxPath?: string }> {
    if (this.isNative) {
      return NativePlugin.stopTrackRecording();
    }
    return { recording: false };
  }

  async getTrackRecordingStatus(): Promise<TrackRecordingStatus> {
    if (this.isNative) {
      const res = await NativePlugin.getTrackRecordingStatus();
      return {
        recording: Boolean(res?.recording),
        pointCount: Number(res?.pointCount ?? 0),
        durationSeconds: Number(res?.durationSeconds ?? 0),
        distanceMeters: Number(res?.distanceMeters ?? 0),
        trackId: res?.trackId,
        gpxPath: res?.gpxPath,
      };
    }
    return {
      recording: false,
      pointCount: 0,
      durationSeconds: 0,
      distanceMeters: 0,
    };
  }

  async exportTrackGpx(opts?: { trackId?: string }): Promise<ExportTrackGpxResult> {
    if (this.isNative) {
      try {
        const res = await NativePlugin.exportTrackGpx(opts ?? {});
        const gpx = typeof res?.gpx === 'string' && res.gpx
          ? res.gpx
          : typeof res?.gpxXml === 'string' && res.gpxXml
            ? res.gpxXml
            : undefined;
        const ok = typeof res?.ok === 'boolean' ? res.ok : Boolean(gpx || res?.gpxPath);
        return {
          ok,
          gpxPath: res?.gpxPath,
          gpx,
          pointCount: typeof res?.pointCount === 'number' ? res.pointCount : undefined,
          error: res?.error,
        };
      } catch (err) {
        return {
          ok: false,
          error: err instanceof Error ? err.message : String(err),
        };
      }
    }
    return {
      ok: false,
      error: 'Native GPX export requires the mobile app.',
    };
  }

  async scheduleOffPeakSync(opts: {
    earliestBeginEpochSeconds: number;
    requiresExternalPower: boolean;
    requiresUnmeteredNetwork: boolean;
  }): Promise<{ scheduled: boolean; taskIdentifier: string }> {
    if (this.isNative) {
      return NativePlugin.scheduleOffPeakSync(opts);
    }
    return {
      scheduled: true,
      taskIdentifier: 'web-offpeak-sync',
    };
  }

  async getCurrentPosition(): Promise<GeoPositionFix> {
    if (this.isNative) {
      return GeolocationPlugin.getCurrentPosition();
    }
    if (typeof navigator !== 'undefined' && navigator.geolocation) {
      return new Promise<GeoPositionFix>((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(
          (pos) =>
            resolve({
              lat: pos.coords.latitude,
              lon: pos.coords.longitude,
              altM: pos.coords.altitude,
              accuracyM: pos.coords.accuracy,
              speedMps: pos.coords.speed,
              timestampIso: new Date(pos.timestamp).toISOString(),
            }),
          (err) => reject(new Error(err.message)),
          { enableHighAccuracy: true, timeout: 10_000 },
        );
      });
    }
    throw new Error('Geolocation unavailable');
  }

  async scanQrTicket(fallbackPromptValue?: string): Promise<string> {
    if (this.isNative) {
      const res = await BarcodePlugin.scanQrTicket();
      return res.rawValue;
    }
    if (fallbackPromptValue) {
      return fallbackPromptValue.trim();
    }
    throw new Error('QR camera scanner requires native iOS/Android shell or pasted ticket URI');
  }

  async startLocalDropHotspot(opts?: {
    missionName?: string;
    manifestRoot?: string;
  }): Promise<DropHotspotState> {
    if (this.isNative) {
      return NativePlugin.startLocalDropHotspot(opts);
    }
    return {
      active: false,
      transport: 'web_offline_fallback',
      error: 'Local-only hotspot requires native Android/iOS shell; use shared LAN or /drop HTTP fallback.',
    };
  }

  async stopLocalDropHotspot(): Promise<{ active: boolean }> {
    if (this.isNative) {
      return NativePlugin.stopLocalDropHotspot();
    }
    return { active: false };
  }

  async joinDropHotspot(opts: DropHotspotJoinOptions): Promise<DropHotspotJoinResult> {
    if (this.isNative) {
      return NativePlugin.joinDropHotspot(opts);
    }
    return {
      joined: false,
      ssid: opts.ssid,
      security: opts.security ?? 'WPA2',
      transport: 'web_offline_fallback',
      error: 'Auto-join hotspot requires native Android/iOS shell; scan the stock-camera Wi-Fi QR fallback.',
    };
  }

  async leaveDropHotspot(): Promise<{ joined: boolean }> {
    if (this.isNative) {
      return NativePlugin.leaveDropHotspot();
    }
    return { joined: false };
  }

  async startMultipeerDrop(opts?: MultipeerDropOptions): Promise<MultipeerDropState> {
    if (this.isNative) {
      return NativePlugin.startMultipeerDrop(opts);
    }
    return {
      active: false,
      serviceType: 'nosignaldrop',
      missionName: opts?.missionName,
      manifestRoot: opts?.manifestRoot,
      peerCount: 0,
      transport: 'web_offline_fallback',
    };
  }

  async stopMultipeerDrop(): Promise<{ active: boolean }> {
    if (this.isNative) {
      return NativePlugin.stopMultipeerDrop();
    }
    return { active: false };
  }

  async getDropTransportState(): Promise<DropTransportState> {
    if (this.isNative) {
      return NativePlugin.getDropTransportState();
    }
    const platform = Capacitor.getPlatform();
    const isMobile = platform === 'android' || platform === 'ios';
    return {
      platform,
      transport: isMobile ? 'guided_hotspot_fallback' : 'lan_direct',
      onSharedLan: !isMobile,
      hasCellSignal: false,
      hotspotActive: false,
      multipeerActive: false,
      peerCount: 0,
      requiresHotspot: isMobile,
    };
  }

  async getDropBatteryState(): Promise<DropBatteryState> {
    if (this.isNative) {
      return NativePlugin.getDropBatteryState();
    }
    let batteryPct = 100;
    let charging = true;
    const nav = typeof navigator !== 'undefined'
      ? (navigator as Navigator & {
          getBattery?: () => Promise<{ level: number; charging: boolean }>;
        })
      : undefined;
    if (nav && typeof nav.getBattery === 'function') {
      try {
        const b = await nav.getBattery();
        batteryPct = Math.round(Math.max(0, Math.min(1, b.level)) * 100);
        charging = Boolean(b.charging);
      } catch {
        // Keep safe desktop/web defaults
      }
    }
    const lowBatteryStop = !charging && batteryPct < 20;
    return {
      batteryPct,
      charging,
      idleSeconds: 0,
      lowBatteryWarning: batteryPct < 20,
      shouldStopSharing: lowBatteryStop,
      reasons: lowBatteryStop ? ['low_battery_under_20pct'] : [],
    };
  }

  async authenticateOperator(opts: { reason: string }): Promise<OperatorAuthResult> {
    if (this.isNative) {
      try {
        return await NativePlugin.authenticateOperator(opts);
      } catch (err) {
        return {
          authenticated: false,
          method: 'native_unavailable',
          error: err instanceof Error ? err.message : String(err),
        };
      }
    }
    return {
      authenticated: true,
      method: 'web_fallback',
    };
  }

  // MARK: - Embedded NoSignalMesh (Iroh P2P)

  async startMeshNode(relayMode: MeshRelayMode = 'disabled'): Promise<MeshNodeStatus> {
    if (this.isNative) {
      return NativePlugin.startMeshNode({ relayMode });
    }
    return {
      available: false,
      running: false,
      relayMode,
      activeDropSession: false,
      error: 'Embedded NoSignalMesh node requires the native iOS/Android app shell.',
    };
  }

  async stopMeshNode(): Promise<MeshNodeStatus> {
    if (this.isNative) {
      return NativePlugin.stopMeshNode();
    }
    return {
      available: false,
      running: false,
      relayMode: 'disabled',
      activeDropSession: false,
    };
  }

  async getMeshStatus(): Promise<MeshNodeStatus> {
    if (this.isNative) {
      return NativePlugin.getMeshStatus();
    }
    return {
      available: false,
      running: false,
      relayMode: 'disabled',
      activeDropSession: false,
    };
  }

  async startMeshLanDrop(zimPath: string, missionName?: string): Promise<MeshLanDropResult> {
    if (this.isNative) {
      return NativePlugin.startMeshLanDrop({ zimPath, missionName });
    }
    throw new Error('LAN Drop via NoSignalMesh requires the native iOS/Android app shell.');
  }

  async startMeshDropSession(opts: {
    manifestRoot: string;
    idleTimeoutSecs?: number;
    minBatteryPct?: number;
  }): Promise<MeshDropSessionState> {
    if (this.isNative) {
      return NativePlugin.startMeshDropSession(opts);
    }
    return {
      active: false,
      manifestRoot: opts.manifestRoot,
      error: 'Mesh drop sessions require the native iOS/Android app shell.',
    };
  }

  async stopMeshDropSession(): Promise<MeshDropSessionState> {
    if (this.isNative) {
      return NativePlugin.stopMeshDropSession();
    }
    return { active: false };
  }

  async pullMeshZimIdxRanges(opts: MeshRangePullOptions): Promise<MeshRangePullResult> {
    if (this.isNative) {
      return NativePlugin.pullMeshZimIdxRanges(opts);
    }
    throw new Error('Verified range pulls via NoSignalMesh require the native iOS/Android app shell.');
  }

  async encodeMeshQr(payloadJson: string): Promise<string> {
    if (this.isNative) {
      const res = await NativePlugin.encodeMeshQr({ payloadJson });
      return res.uri;
    }
    throw new Error('Native mesh QR encoding requires the native iOS/Android app shell.');
  }

  async decodeMeshQr(uri: string): Promise<string> {
    if (this.isNative) {
      const res = await NativePlugin.decodeMeshQr({ uri });
      return res.payloadJson;
    }
    throw new Error('Native mesh QR decoding requires the native iOS/Android app shell.');
  }
}
