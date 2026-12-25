import { lanFetch } from './native_bridge';
import type { MobileRecordedTrack } from './track_recorder';

/**
 * Mirrors the NoSignalMesh UniFFI record & object interfaces
 * for mobile bindings + local HTTP sidecar / self-hosted node private-tracks ingest.
 */
export interface LanDropResult {
  blake3_root: string;
  size_bytes: number;
  blob_ticket: string;
  compact_uri: string;
  qr_uri: string;
}

export interface RangePullResult {
  blake3_root: string;
  tiles_extracted: number;
  bytes_extracted: number;
  out_dir: string;
}

export interface SyncSummary {
  private_sync_endpoint_id: string;
  total_segments: number;
  merged_json: string;
}

export interface TrackSegmentPayload {
  track_id: string;
  seq: number;
  name: string;
  recorded_at_ms: number;
  points: Array<{
    lat: number;
    lon: number;
    ele_m: number;
    timestamp_ms: number;
  }>;
  gpx_xml?: string;
}

export interface LiveBeaconInput {
  lat: number;
  lon: number;
  altM: number;
  speedMps: number;
  headingDeg: number;
  batteryPct: number;
  callsign: string;
  timestampMs?: number;
}

export interface NoSignalMeshIrohBridge {
  getEndpointId(): Promise<string>;
  getPrivateSyncEndpointId(): Promise<string>;
  startLanDrop(zimPath: string, missionName?: string): Promise<LanDropResult>;
  pullZimIdxRanges(params: {
    ticketOrUri: string;
    zimIdxJson: string;
    west: number;
    south: number;
    east: number;
    north: number;
    maxZoom?: number;
    outDir: string;
  }): Promise<RangePullResult>;
  syncPrivateTracks(segments: TrackSegmentPayload[]): Promise<SyncSummary>;
  sendLiveBeacon(beacon: LiveBeaconInput): Promise<Uint8Array>;
}

export const MAX_LIVE_BEACON_FRAME_BYTES = 128;

/**
 * Compact binary live-beacon encoder (`<= 128 B`, 39–55 B typical) matching
 * `LiveBeacon::encode` / `LiveBeacon::decode` byte-for-byte in
 * `rust/openmapzim-iroh/src/private_sync.rs`.
 *
 * Layout (little-endian):
 *   [0..4]   magic "TZB1"
 *   [4]      version = 1 (u8)
 *   [5..13]  sender_short_id (8 bytes)
 *   [13..21] timestamp_ms (i64 LE)
 *   [21..25] lat_e7 (i32 LE)
 *   [25..29] lon_e7 (i32 LE)
 *   [29..33] alt_dm (i32 LE)
 *   [33..35] speed_cms (u16 LE)
 *   [35..37] heading_cdeg (u16 LE)
 *   [37]     battery_pct (u8, 0..100)
 *   [38]     callsign_len (u8, <= 16 UTF-8 bytes)
 *   [39..]   callsign UTF-8 bytes
 */
export function encodeCompactBeaconFrame(
  senderShortIdHex: string,
  beacon: LiveBeaconInput,
): Uint8Array {
  const utf8 = new TextEncoder();
  const fullCallsign = utf8.encode(beacon.callsign);
  const callsignBytes = fullCallsign.slice(0, 16);
  const buf = new ArrayBuffer(39 + callsignBytes.length);
  const view = new DataView(buf);
  const out = new Uint8Array(buf);

  // Magic "TZB1" (4 bytes)
  out[0] = 0x54;
  out[1] = 0x5a;
  out[2] = 0x42;
  out[3] = 0x31;
  // Version (1 byte)
  out[4] = 1;

  // 8-byte sender short ID
  const cleanHex = senderShortIdHex.replace(/[^0-9a-fA-F]/g, '').padEnd(16, '0');
  for (let i = 0; i < 8; i++) {
    out[5 + i] = parseInt(cleanHex.slice(i * 2, i * 2 + 2), 16) || 0;
  }

  const tsMs = BigInt(Math.round(beacon.timestampMs ?? Date.now()));
  view.setBigInt64(13, tsMs, true);

  const latE7 = Math.round(beacon.lat * 1e7) | 0;
  const lonE7 = Math.round(beacon.lon * 1e7) | 0;
  const altDm = Math.round(beacon.altM * 10) | 0;
  const speedCms = Math.min(0xffff, Math.max(0, Math.round(Math.max(0, beacon.speedMps) * 100)));
  const normHeading = ((beacon.headingDeg % 360) + 360) % 360;
  const headingCdeg = Math.min(0xffff, Math.max(0, Math.round(normHeading * 100)));

  view.setInt32(21, latE7, true);
  view.setInt32(25, lonE7, true);
  view.setInt32(29, altDm, true);
  view.setUint16(33, speedCms, true);
  view.setUint16(35, headingCdeg, true);
  out[37] = Math.max(0, Math.min(100, Math.round(beacon.batteryPct)));
  out[38] = callsignBytes.length;
  out.set(callsignBytes, 39);

  if (out.byteLength > MAX_LIVE_BEACON_FRAME_BYTES) {
    throw new Error(`Beacon frame exceeded ${MAX_LIVE_BEACON_FRAME_BYTES} bytes`);
  }
  return out;
}

export class PrivateSyncClient implements NoSignalMeshIrohBridge {
  private readonly sidecarOrNodeUrl: string;
  private readonly publicEndpointId: string;
  private readonly privateSyncEndpointId: string;

  constructor(opts?: {
    nodeBaseUrl?: string;
    publicEndpointId?: string;
    privateSyncEndpointId?: string;
  }) {
    this.sidecarOrNodeUrl = (opts?.nodeBaseUrl ?? 'http://127.0.0.1:8094').replace(/\/+$/, '');
    this.publicEndpointId = opts?.publicEndpointId ?? 'pub-local-uninitialized';
    this.privateSyncEndpointId = opts?.privateSyncEndpointId ?? 'priv-local-uninitialized';
  }

  async getEndpointId(): Promise<string> {
    try {
      const resp = await lanFetch(`${this.sidecarOrNodeUrl}/sidecar/health`);
      if (resp.ok) {
        const data = (await resp.json()) as { endpoint_id?: string };
        if (data.endpoint_id) return data.endpoint_id;
      }
    } catch {
      // Fallback offline
    }
    return this.publicEndpointId;
  }

  async getPrivateSyncEndpointId(): Promise<string> {
    try {
      const resp = await lanFetch(`${this.sidecarOrNodeUrl}/sidecar/health`);
      if (resp.ok) {
        const data = (await resp.json()) as { private_sync_endpoint_id?: string };
        if (data.private_sync_endpoint_id) return data.private_sync_endpoint_id;
      }
    } catch {
      // Fallback offline
    }
    return this.privateSyncEndpointId;
  }

  async startLanDrop(_zimPath: string, _missionName?: string): Promise<LanDropResult> {
    throw new Error('startLanDrop requires native UniFFI NoSignalMeshNode runtime');
  }

  async pullZimIdxRanges(_params: {
    ticketOrUri: string;
    zimIdxJson: string;
    west: number;
    south: number;
    east: number;
    north: number;
    maxZoom?: number;
    outDir: string;
  }): Promise<RangePullResult> {
    throw new Error('pullZimIdxRanges requires native UniFFI NoSignalMeshNode runtime');
  }

  async syncPrivateTracks(segments: TrackSegmentPayload[]): Promise<SyncSummary> {
    const endpoint = `${this.sidecarOrNodeUrl}/api/mesh/private-tracks/ingest`;
    const resp = await lanFetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ segments }),
    });
    if (!resp.ok) {
      throw new Error(`Private track sync failed: HTTP ${resp.status}`);
    }
    const payload = (await resp.json()) as Partial<SyncSummary>;
    return {
      private_sync_endpoint_id:
        payload.private_sync_endpoint_id ?? (await this.getPrivateSyncEndpointId()),
      total_segments: payload.total_segments ?? segments.length,
      merged_json: payload.merged_json ?? JSON.stringify(segments),
    };
  }

  async syncRecordedTrack(track: MobileRecordedTrack, gpxXml?: string): Promise<SyncSummary> {
    const seg: TrackSegmentPayload = {
      track_id: track.id,
      seq: 1,
      name: track.name,
      recorded_at_ms: Date.parse(track.createdAtIso) || Date.now(),
      points: track.points.map((p) => ({
        lat: p.lat,
        lon: p.lon,
        ele_m: p.lidarEleM ?? p.altM,
        timestamp_ms: Date.parse(p.timestampIso) || Date.now(),
      })),
      gpx_xml: gpxXml,
    };
    return this.syncPrivateTracks([seg]);
  }

  async sendLiveBeacon(beacon: LiveBeaconInput): Promise<Uint8Array> {
    const privId = await this.getPrivateSyncEndpointId();
    const frame = encodeCompactBeaconFrame(privId, beacon);
    await lanFetch(`${this.sidecarOrNodeUrl}/api/mesh/private-tracks/ingest`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        beacon: {
          lat: beacon.lat,
          lon: beacon.lon,
          alt_m: beacon.altM,
          speed_mps: beacon.speedMps,
          heading_deg: beacon.headingDeg,
          battery_pct: beacon.batteryPct,
          callsign: beacon.callsign,
          frame_bytes: frame.byteLength,
        },
      }),
    }).catch(() => null);
    return frame;
  }
}
