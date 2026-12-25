import { Capacitor } from '@capacitor/core';
import { Directory, Filesystem } from '@capacitor/filesystem';
import { Share } from '@capacitor/share';
import { NoSignalNativeBridge, type StreamingDownloadStatus } from './native_bridge';

export interface ZimMissionEntry {
  id: string;
  filename: string;
  missionName: string;
  bounds?: [number, number, number, number];
  sizeBytes: number;
  createdAtIso: string;
  relativePath: string;
  uri: string;
  source: 'mission-slicer' | 'tak-marti' | 'sideload' | 'origin-catalog';
  storageBackend?: 'native-stream' | 'opfs-stream' | 'capacitor-fs';
}

const CATALOG_PATH = 'nosignalmaps/catalog.json';
const ZIM_DIR = 'nosignalmaps/missions';
/** Threshold above which Web fallback strictly uses OPFS WritableStream instead of base64. */
export const LARGE_PACK_STREAM_THRESHOLD_BYTES = 100 * 1024 * 1024;
const SMALL_BASE64_CHUNK_BYTES = 4 * 1024 * 1024;

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, i + chunkSize);
    binary += String.fromCharCode(...slice);
  }
  return btoa(binary);
}

async function hasOpfs(): Promise<boolean> {
  return (
    typeof navigator !== 'undefined' &&
    Boolean(navigator.storage && typeof navigator.storage.getDirectory === 'function')
  );
}

async function writeStreamToOpfs(
  safeFile: string,
  stream: ReadableStream<Uint8Array>,
): Promise<{ uri: string; sizeBytes: number }> {
  const root = await navigator.storage.getDirectory();
  const appDir = await root.getDirectoryHandle('nosignalmaps', { create: true });
  const missionsDir = await appDir.getDirectoryHandle('missions', { create: true });
  const fileHandle = await missionsDir.getFileHandle(safeFile, { create: true });
  const writable = await fileHandle.createWritable();
  const reader = stream.getReader();
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.byteLength > 0) {
        const copy = new Uint8Array(value.byteLength);
        copy.set(value);
        await writable.write(copy);
        total += value.byteLength;
      }
    }
    await writable.close();
  } catch (err) {
    await writable.abort();
    throw err;
  }
  return { uri: `opfs://nosignalmaps/missions/${safeFile}`, sizeBytes: total };
}

/**
 * Local `.zim` mission archive catalog backed by `NoSignalNativeBridge` streaming
 * (`URLSessionDownloadTask` on iOS / `WorkManager` on Android) + OPFS `WritableStream`
 * fallback on Web, avoiding full-buffer `Uint8Array -> base64` conversions on >100 MB packs.
 */
export class ZimStorageCatalog {
  private readonly nativeBridge = new NoSignalNativeBridge();

  async ensureDirs(): Promise<void> {
    try {
      await Filesystem.mkdir({
        path: ZIM_DIR,
        directory: Directory.Data,
        recursive: true,
      });
    } catch {
      // Directory already exists
    }
  }

  async listMissions(): Promise<ZimMissionEntry[]> {
    try {
      const res = await Filesystem.readFile({
        path: CATALOG_PATH,
        directory: Directory.Data,
      });
      const text = typeof res.data === 'string' ? res.data : await res.data.text();
      const parsed = JSON.parse(text) as ZimMissionEntry[];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      if (typeof localStorage !== 'undefined') {
        try {
          const raw = localStorage.getItem('nosignalmaps_catalog_v1');
          if (raw) {
            const parsed = JSON.parse(raw) as ZimMissionEntry[];
            return Array.isArray(parsed) ? parsed : [];
          }
        } catch {
          // Ignore invalid cache
        }
      }
      return [];
    }
  }

  /**
   * Streams a `.zim` archive from an HTTP/loopback/origin URL straight to disk using
   * `URLSessionDownloadTask` (iOS), `WorkManager` (Android), or OPFS `WritableStream` (Web).
   */
  async downloadMissionZimStreaming(params: {
    missionName: string;
    filename: string;
    url: string;
    bounds?: [number, number, number, number];
    source: ZimMissionEntry['source'];
    requiresUnmetered?: boolean;
    requiresCharging?: boolean;
    onProgress?: (bytesWritten: number, totalBytes: number) => void;
  }): Promise<{ entry?: ZimMissionEntry; nativeJob?: StreamingDownloadStatus }> {
    const safeFile = params.filename.replace(/[^A-Za-z0-9._-]/g, '_');

    if (Capacitor.isNativePlatform()) {
      const job = await this.nativeBridge.startBackgroundDownload({
        id: `${params.source}_${safeFile}`,
        url: params.url,
        filename: safeFile,
        requiresUnmetered: params.requiresUnmetered,
        requiresCharging: params.requiresCharging,
      });
      return { nativeJob: job };
    }

    const resp = await fetch(params.url);
    if (!resp.ok || !resp.body) {
      throw new Error(`Streaming ZIM download failed: HTTP ${resp.status}`);
    }
    const contentLength = Number(resp.headers.get('content-length') ?? '-1');

    if (await hasOpfs()) {
      let written = 0;
      const onProgress = params.onProgress;
      const progressTransform = new TransformStream<Uint8Array, Uint8Array>({
        transform(chunk, controller) {
          written += chunk.byteLength;
          onProgress?.(written, contentLength);
          controller.enqueue(chunk);
        },
      });
      const { uri, sizeBytes } = await writeStreamToOpfs(
        safeFile,
        resp.body.pipeThrough(progressTransform),
      );
      const entry = await this.recordCatalogEntry({
        missionName: params.missionName,
        filename: safeFile,
        bounds: params.bounds,
        sizeBytes,
        relativePath: `${ZIM_DIR}/${safeFile}`,
        uri,
        source: params.source,
        storageBackend: 'opfs-stream',
      });
      return { entry };
    }

    // Fallback when OPFS is absent in older browsers: chunked stream reader
    const reader = resp.body.getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value) {
        chunks.push(value);
        total += value.byteLength;
        params.onProgress?.(total, contentLength);
      }
    }
    const combined = new Uint8Array(total);
    let offset = 0;
    for (const c of chunks) {
      combined.set(c, offset);
      offset += c.byteLength;
    }
    const entry = await this.saveMissionZim({
      missionName: params.missionName,
      filename: safeFile,
      bytes: combined,
      bounds: params.bounds,
      source: params.source,
    });
    return { entry };
  }

  async saveMissionZim(params: {
    missionName: string;
    filename: string;
    bytes: Uint8Array;
    bounds?: [number, number, number, number];
    source: ZimMissionEntry['source'];
  }): Promise<ZimMissionEntry> {
    await this.ensureDirs();
    const safeFile = params.filename.replace(/[^A-Za-z0-9._-]/g, '_');
    const relativePath = `${ZIM_DIR}/${safeFile}`;

    let uri = `data://${relativePath}`;
    let storageBackend: ZimMissionEntry['storageBackend'] = 'capacitor-fs';

    // Prefer OPFS ReadableStream/WritableStream for >100 MB packs or when available in browser
    if (params.bytes.byteLength > LARGE_PACK_STREAM_THRESHOLD_BYTES || (!Capacitor.isNativePlatform() && (await hasOpfs()))) {
      if (await hasOpfs()) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            const chunkLen = SMALL_BASE64_CHUNK_BYTES;
            for (let i = 0; i < params.bytes.byteLength; i += chunkLen) {
              controller.enqueue(params.bytes.subarray(i, Math.min(params.bytes.byteLength, i + chunkLen)));
            }
            controller.close();
          },
        });
        const written = await writeStreamToOpfs(safeFile, stream);
        uri = written.uri;
        storageBackend = 'opfs-stream';
        return this.recordCatalogEntry({
          missionName: params.missionName,
          filename: safeFile,
          bounds: params.bounds,
          sizeBytes: params.bytes.byteLength,
          relativePath,
          uri,
          source: params.source,
          storageBackend,
        });
      }
      if (params.bytes.byteLength > LARGE_PACK_STREAM_THRESHOLD_BYTES) {
        throw new Error(
          `Pack ${safeFile} (${params.bytes.byteLength} B) exceeds 100 MB; use downloadMissionZimStreaming() instead of full-buffer base64.`,
        );
      }
    }

    const writeRes = await Filesystem.writeFile({
      path: relativePath,
      data: bytesToBase64(params.bytes),
      directory: Directory.Data,
      recursive: true,
    });
    uri = writeRes.uri;

    return this.recordCatalogEntry({
      missionName: params.missionName,
      filename: safeFile,
      bounds: params.bounds,
      sizeBytes: params.bytes.byteLength,
      relativePath,
      uri,
      source: params.source,
      storageBackend,
    });
  }

  private async recordCatalogEntry(opts: {
    missionName: string;
    filename: string;
    bounds?: [number, number, number, number];
    sizeBytes: number;
    relativePath: string;
    uri: string;
    source: ZimMissionEntry['source'];
    storageBackend: ZimMissionEntry['storageBackend'];
  }): Promise<ZimMissionEntry> {
    const entry: ZimMissionEntry = {
      id: `${opts.source}:${opts.filename}:${Date.now()}`,
      filename: opts.filename,
      missionName: opts.missionName,
      bounds: opts.bounds,
      sizeBytes: opts.sizeBytes,
      createdAtIso: new Date().toISOString(),
      relativePath: opts.relativePath,
      uri: opts.uri,
      source: opts.source,
      storageBackend: opts.storageBackend,
    };

    const existing = await this.listMissions();
    const filtered = existing.filter((m) => m.filename !== opts.filename);
    filtered.unshift(entry);
    await this.writeCatalog(filtered);
    return entry;
  }

  async removeMissionZim(filename: string): Promise<void> {
    const existing = await this.listMissions();
    const target = existing.find((m) => m.filename === filename);
    if (target) {
      try {
        await Filesystem.deleteFile({
          path: target.relativePath,
          directory: Directory.Data,
        });
      } catch {
        // Ignore if file already removed
      }
    }
    await this.writeCatalog(existing.filter((m) => m.filename !== filename));
  }

  /**
   * Opens the native iOS Share Sheet / Android Intent chooser to hand off a `.zim` archive
   * to Kiwix iOS (since iOS does not allow third-party plugins inside iTAK) or ATAK.
   */
  async handoffZimToKiwixOrFiles(entry: ZimMissionEntry): Promise<void> {
    await Share.share({
      title: `Open ${entry.missionName} in Kiwix / NoSignalMaps`,
      text: 'Offline 1m LiDAR NoSignalMaps archive (.zim)',
      url: entry.uri,
      dialogTitle: 'Open NoSignalMaps Archive',
    });
  }

  private async writeCatalog(entries: ZimMissionEntry[]): Promise<void> {
    const serialized = JSON.stringify(entries, null, 2);
    if (typeof localStorage !== 'undefined') {
      try {
        localStorage.setItem('nosignalmaps_catalog_v1', serialized);
      } catch {
        // Ignore storage quota errors
      }
    }
    try {
      await Filesystem.writeFile({
        path: CATALOG_PATH,
        data: btoa(unescape(encodeURIComponent(serialized))),
        directory: Directory.Data,
        recursive: true,
      });
    } catch {
      // Web fallback without Capacitor Filesystem
    }
  }
}
