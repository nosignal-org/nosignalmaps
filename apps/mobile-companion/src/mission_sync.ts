import { Capacitor } from '@capacitor/core';
import { Directory, Filesystem } from '@capacitor/filesystem';
import { Share } from '@capacitor/share';
import { parseCotXml, type CotSnapshotFeatureCollection } from './cot_snapshot';
import { parseKmlToGeoJson, type SimpleKmlFeatureCollection } from './kml_snapshot';
import { lanFetch, NoSignalNativeBridge } from './native_bridge';
import {
  buildRemoteSlicePlan,
  createRemoteRangeReader,
  SidecarRemoteBridge,
  ZimIdxCache,
  type RemoteProviderConfig,
  type RemoteSlicePlan,
  type SidecarEstimateResponse,
  type SidecarPullResponse,
  type ZimSpatialIndex,
} from './remote_range_reader';
import { TakMartiClient } from './tak_marti_client';
import {
  LARGE_PACK_STREAM_THRESHOLD_BYTES,
  ZimStorageCatalog,
  type ZimMissionEntry,
} from './zim_storage';

export interface BullseyeLocationInput {
  name?: string;
  role: 'primary' | 'alternate' | 'contingency' | 'emergency';
  lon: number;
  lat: number;
  rings?: Array<{
    radius_mi: number;
    min_zoom: number;
    max_zoom: number;
    layers?: string[];
  }>;
}

export interface MissionSliceRequest {
  slicerBaseUrl: string;
  missionName: string;
  /** [west, south, east, north] in WGS84 degrees */
  bbox: [number, number, number, number];
  /** Optional closed GeoJSON polygon ring [[lon, lat], ...] */
  polygon?: Array<[number, number]>;
  maxZoom?: number;
  shaderMode?: 'topo_sun' | 'slope' | 'bare_mono';
  bundleViewer?: boolean;
  layers?: string[];
  archives?: string[];
  locations?: BullseyeLocationInput[];
  includeAlerts?: boolean;
}

export interface MissionEstimateResponse {
  tile_count: number;
  estimated_zim_bytes: number;
  estimated_mbtiles_bytes: number;
  estimated_zip_bytes: number;
  estimated_build_seconds: number;
}

export interface ExtractedPackageArtifacts {
  mbtilesFiles: Array<{ filename: string; uri: string }>;
  kmlFiles: Array<{ filename: string; uri: string }>;
  zimEntries: ZimMissionEntry[];
  cotFiles: Array<{ filename: string; eventCount: number }>;
  cotSnapshot: CotSnapshotFeatureCollection;
  kmlPreviewFeatures: SimpleKmlFeatureCollection;
}

interface RawZipEntry {
  name: string;
  data: Uint8Array;
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

async function writeLargeArtifactToOpfs(
  slug: string,
  filename: string,
  bytes: Uint8Array,
): Promise<string | null> {
  if (
    typeof navigator === 'undefined' ||
    !navigator.storage ||
    typeof navigator.storage.getDirectory !== 'function'
  ) {
    return null;
  }
  const root = await navigator.storage.getDirectory();
  const appDir = await root.getDirectoryHandle('nosignalmaps_exports', { create: true });
  const missionDir = await appDir.getDirectoryHandle(slug, { create: true });
  const fh = await missionDir.getFileHandle(filename, { create: true });
  const writable = await fh.createWritable();
  const chunkBytes = 4 * 1024 * 1024;
  for (let i = 0; i < bytes.byteLength; i += chunkBytes) {
    const slice = bytes.subarray(i, Math.min(bytes.byteLength, i + chunkBytes));
    const copy = new Uint8Array(slice.byteLength);
    copy.set(slice);
    await writable.write(copy);
  }
  await writable.close();
  return `opfs://nosignalmaps_exports/${slug}/${filename}`;
}

/**
 * Minimal zero-dependency ZIP central-directory extractor supporting STORED (method 0)
 * and DEFLATE (method 8, via standard Web `DecompressionStream('deflate-raw')`).
 */
export async function unpackZipEntries(zipBytes: Uint8Array): Promise<RawZipEntry[]> {
  const view = new DataView(zipBytes.buffer, zipBytes.byteOffset, zipBytes.byteLength);
  const decoder = new TextDecoder('utf-8');
  const entries: RawZipEntry[] = [];

  // Locate End of Central Directory (0x06054b50)
  let eocdOffset = -1;
  const minOffset = Math.max(0, zipBytes.length - 65557);
  for (let i = zipBytes.length - 22; i >= minOffset; i--) {
    if (view.getUint32(i, true) === 0x06054b50) {
      eocdOffset = i;
      break;
    }
  }
  if (eocdOffset < 0) {
    throw new Error('Invalid ZIP Data Package: EOCD signature not found');
  }

  const totalEntries = view.getUint16(eocdOffset + 10, true);
  let cdOffset = view.getUint32(eocdOffset + 16, true);

  for (let idx = 0; idx < totalEntries; idx++) {
    if (view.getUint32(cdOffset, true) !== 0x02014b50) {
      throw new Error('Corrupt ZIP Central Directory header');
    }
    const method = view.getUint16(cdOffset + 10, true);
    const compressedSize = view.getUint32(cdOffset + 20, true);
    const nameLen = view.getUint16(cdOffset + 28, true);
    const extraLen = view.getUint16(cdOffset + 30, true);
    const commentLen = view.getUint16(cdOffset + 32, true);
    const localHeaderOffset = view.getUint32(cdOffset + 42, true);

    const name = decoder.decode(zipBytes.subarray(cdOffset + 46, cdOffset + 46 + nameLen));
    cdOffset += 46 + nameLen + extraLen + commentLen;

    if (name.endsWith('/')) continue;

    if (view.getUint32(localHeaderOffset, true) !== 0x04034b50) {
      throw new Error(`Invalid ZIP local file header for ${name}`);
    }
    const lfhNameLen = view.getUint16(localHeaderOffset + 26, true);
    const lfhExtraLen = view.getUint16(localHeaderOffset + 28, true);
    const dataStart = localHeaderOffset + 30 + lfhNameLen + lfhExtraLen;
    const compressed = zipBytes.subarray(dataStart, dataStart + compressedSize);

    let data: Uint8Array;
    if (method === 0) {
      data = compressed;
    } else if (method === 8) {
      const ds = new DecompressionStream('deflate-raw');
      const writer = ds.writable.getWriter();
      writer.write(new Uint8Array(compressed));
      writer.close();
      const outBuf = await new Response(ds.readable).arrayBuffer();
      data = new Uint8Array(outBuf);
    } else {
      throw new Error(`Unsupported ZIP compression method ${method} for ${name}`);
    }

    entries.push({ name, data });
  }

  return entries;
}

/**
 * Coordinates pre-mission polygon / PACE Bullseye slicing (`POST /api/mission/slice`),
 * TAK Server Marti `.zip` Data Package downloads, native streaming `.zim` downloads,
 * and platform-appropriate handoff to iTAK / ATAK / Kiwix.
 */
export class MissionSyncCoordinator {
  private readonly nativeBridge = new NoSignalNativeBridge();
  private readonly remoteIdxCache = new ZimIdxCache();

  constructor(private readonly zimCatalog: ZimStorageCatalog) {}

  async planRemoteCloudSlice(params: {
    cacheKey: string;
    zimConfig: RemoteProviderConfig;
    idxConfig: RemoteProviderConfig;
    bbox?: [number, number, number, number];
    maxZoom?: number;
    bullseye?: BullseyeLocationInput[];
  }): Promise<{ index: ZimSpatialIndex; plan: RemoteSlicePlan }> {
    const zimReader = createRemoteRangeReader(params.zimConfig);
    const idxReader = createRemoteRangeReader(params.idxConfig);
    const [remoteTotalSizeBytes, index] = await Promise.all([
      zimReader.headSize(),
      this.remoteIdxCache.fetchAndCache(params.cacheKey, idxReader),
    ]);
    const plan = buildRemoteSlicePlan({
      idx: index,
      remoteTotalSizeBytes,
      bbox: params.bbox,
      maxZoom: params.maxZoom,
      bullseye: params.bullseye,
    });
    return { index, plan };
  }

  async estimateRemoteCloudSlice(params: {
    sidecarBaseUrl?: string;
    source: RemoteProviderConfig;
    bbox?: [number, number, number, number];
    maxZoom?: number;
    bullseye?: BullseyeLocationInput[];
    index?: ZimSpatialIndex;
  }): Promise<SidecarEstimateResponse> {
    const bridge = new SidecarRemoteBridge(params.sidecarBaseUrl);
    return bridge.estimateSlice(params);
  }

  async pullRemoteCloudSlice(params: {
    sidecarBaseUrl?: string;
    source: RemoteProviderConfig;
    bbox?: [number, number, number, number];
    maxZoom?: number;
    bullseye?: BullseyeLocationInput[];
    outputFilename?: string;
    outPath?: string;
    title?: string;
    region?: string;
    index?: ZimSpatialIndex;
  }): Promise<SidecarPullResponse> {
    const bridge = new SidecarRemoteBridge(params.sidecarBaseUrl);
    return bridge.pullSlice(params);
  }

  async estimateSlice(req: MissionSliceRequest): Promise<MissionEstimateResponse> {
    const base = req.slicerBaseUrl.replace(/\/+$/, '');
    const resp = await lanFetch(`${base}/api/mission/estimate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        mission_name: req.missionName,
        bbox: req.bbox,
        polygon: req.polygon,
        max_zoom: req.maxZoom ?? 15,
        locations: req.locations,
        layers: req.layers,
        archives: req.archives,
      }),
    });
    if (!resp.ok) {
      throw new Error(`Mission Slicer estimate failed: HTTP ${resp.status}`);
    }
    return (await resp.json()) as MissionEstimateResponse;
  }

  async sliceAndIngestMission(req: MissionSliceRequest): Promise<ExtractedPackageArtifacts> {
    const base = req.slicerBaseUrl.replace(/\/+$/, '');
    const resp = await lanFetch(`${base}/api/mission/slice`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/zip',
      },
      binary: true,
      timeoutMs: 45_000,
      body: JSON.stringify({
        mission_name: req.missionName,
        bbox: req.bbox,
        polygon: req.polygon,
        max_zoom: req.maxZoom ?? 15,
        shader_mode: req.shaderMode ?? 'topo_sun',
        bundle_viewer: req.bundleViewer ?? true,
        layers: req.layers,
        archives: req.archives,
        locations: req.locations,
        include_alerts: req.includeAlerts ?? false,
        include_zim: true,
        include_mbtiles: true,
      }),
    });
    if (!resp.ok) {
      throw new Error(`Mission Slicer slice failed: HTTP ${resp.status}`);
    }
    const zipBytes = new Uint8Array(await resp.arrayBuffer());
    return this.ingestMissionZip({
      missionName: req.missionName,
      zipBytes,
      bounds: req.bbox,
      source: 'mission-slicer',
    });
  }

  /**
   * Streams a large `.zim` archive directly via `NoSignalNativeBridge` (native `URLSessionDownloadTask` /
   * `WorkManager`) or Web `ReadableStream` -> OPFS without loading the full archive into base64.
   */
  async streamOriginZimPack(params: {
    missionName: string;
    filename: string;
    url: string;
    bounds?: [number, number, number, number];
    requiresUnmetered?: boolean;
  }) {
    if (this.nativeBridge.isNative) {
      return this.nativeBridge.startBackgroundDownload({
        id: `origin_${params.filename}`,
        url: params.url,
        filename: params.filename,
        requiresUnmetered: params.requiresUnmetered,
      });
    }
    return this.zimCatalog.downloadMissionZimStreaming({
      missionName: params.missionName,
      filename: params.filename,
      url: params.url,
      bounds: params.bounds,
      source: 'origin-catalog',
      requiresUnmetered: params.requiresUnmetered,
    });
  }

  async pullFromTakMartiAndIngest(params: {
    marti: TakMartiClient;
    missionName: string;
    hash?: string;
  }): Promise<ExtractedPackageArtifacts> {
    const zipBytes = await params.marti.downloadDataPackageZip({
      hash: params.hash,
      missionName: params.missionName,
    });
    return this.ingestMissionZip({
      missionName: params.missionName,
      zipBytes,
      source: 'tak-marti',
    });
  }

  async ingestMissionZip(params: {
    missionName: string;
    zipBytes: Uint8Array;
    bounds?: [number, number, number, number];
    source: ZimMissionEntry['source'];
  }): Promise<ExtractedPackageArtifacts> {
    const entries = await unpackZipEntries(params.zipBytes);
    const artifacts: ExtractedPackageArtifacts = {
      mbtilesFiles: [],
      kmlFiles: [],
      zimEntries: [],
      cotFiles: [],
      cotSnapshot: { type: 'FeatureCollection', features: [] },
      kmlPreviewFeatures: { type: 'FeatureCollection', features: [] },
    };

    const slug = params.missionName.replace(/[^A-Za-z0-9._-]/g, '_');
    const utf8 = new TextDecoder('utf-8');

    for (const item of entries) {
      const baseName = item.name.split('/').pop() ?? item.name;
      const lower = baseName.toLowerCase();

      if (lower.endsWith('.zim')) {
        const stored = await this.zimCatalog.saveMissionZim({
          missionName: params.missionName,
          filename: baseName,
          bytes: item.data,
          bounds: params.bounds,
          source: params.source,
        });
        artifacts.zimEntries.push(stored);
      } else if (lower.endsWith('.mbtiles') || lower.endsWith('.kml')) {
        const outPath = `NoSignalMaps/${slug}/${baseName}`;
        let uri = `documents://${outPath}`;
        if (item.data.byteLength > LARGE_PACK_STREAM_THRESHOLD_BYTES) {
          const opfsUri = await writeLargeArtifactToOpfs(slug, baseName, item.data).catch(() => null);
          if (opfsUri) uri = opfsUri;
        } else {
          try {
            const written = await Filesystem.writeFile({
              path: outPath,
              data: bytesToBase64(item.data),
              directory: Directory.Documents,
              recursive: true,
            });
            uri = written.uri;
          } catch {
            // Web preview fallback outside Capacitor native shell
          }
        }
        const record = { filename: baseName, uri };
        if (lower.endsWith('.mbtiles')) {
          artifacts.mbtilesFiles.push(record);
        } else {
          artifacts.kmlFiles.push(record);
          const parsedKml = parseKmlToGeoJson(utf8.decode(item.data));
          artifacts.kmlPreviewFeatures.features.push(...parsedKml.features);
        }
      } else if (lower.endsWith('.kmz')) {
        const inner = await unpackZipEntries(item.data);
        for (const sub of inner) {
          if (sub.name.toLowerCase().endsWith('.kml')) {
            const parsedKml = parseKmlToGeoJson(utf8.decode(sub.data));
            artifacts.kmlPreviewFeatures.features.push(...parsedKml.features);
          }
        }
      } else if (
        lower.endsWith('.cot') ||
        (lower.endsWith('.xml') && lower !== 'manifest.xml')
      ) {
        const parsedCot = parseCotXml(utf8.decode(item.data));
        if (parsedCot.features.length > 0) {
          artifacts.cotFiles.push({
            filename: baseName,
            eventCount: parsedCot.features.length,
          });
          artifacts.cotSnapshot.features.push(...parsedCot.features);
        }
      }
    }

    return artifacts;
  }

  /**
   * Fetches read-only Marti KML mission vectors + CoT snapshot for previewing inside
   * NoSignalMaps without altering TAK Server or iTAK live entity state.
   */
  async ingestMartiOverlays(params: {
    marti: TakMartiClient;
    missionName: string;
  }): Promise<{
    kmlPreviewFeatures: SimpleKmlFeatureCollection;
    cotSnapshot: CotSnapshotFeatureCollection;
  }> {
    const [kmlText, cotXml] = await Promise.all([
      params.marti.downloadMissionKml(params.missionName).catch(() => ''),
      params.marti.downloadMissionCotSnapshot(params.missionName).catch(() => ''),
    ]);
    return {
      kmlPreviewFeatures: parseKmlToGeoJson(kmlText),
      cotSnapshot: parseCotXml(cotXml),
    };
  }

  /**
   * Hands extracted `.mbtiles` and `.kml` tactical overlays to iTAK (iOS Share Sheet)
   * or ATAK (Android Share Intent).
   */
  async handoffOverlaysToTak(artifacts: ExtractedPackageArtifacts): Promise<void> {
    const platform = Capacitor.getPlatform();
    const filesToShare = [
      ...artifacts.mbtilesFiles.map((f) => f.uri),
      ...artifacts.kmlFiles.map((f) => f.uri),
    ];
    if (filesToShare.length === 0) {
      throw new Error('No .mbtiles or .kml overlays found in mission Data Package');
    }

    await Share.share({
      title: platform === 'ios' ? 'Import NoSignalMaps Layers into iTAK' : 'Import NoSignalMaps Layers into ATAK',
      text: 'NoSignalMaps 1m LiDAR MBTiles & Waypoint KML overlay',
      files: filesToShare,
      dialogTitle: platform === 'ios' ? 'Copy to iTAK' : 'Send to ATAK',
    });
  }
}
