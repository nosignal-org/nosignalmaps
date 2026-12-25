/**
 * On-Demand Online HTTP 206 Range ZIM v6 Address Lookup (`apps/mobile-companion`).
 *
 * Strictly gated on online mode AND `!isStrictOfflineAirGap()`: produces ZERO
 * network traffic whenever offline, air-gapped, or when the target US state's
 * Overture Addresses ZIM is already downloaded locally.
 *
 * Reads per-state `nosignal_addresses_us_<st>_2026-12.zim` archives directly over
 * HTTPS via HTTP/2 206 byte-range slices (`Accept-Encoding: identity`) and
 * pure-TS Zstd cluster decompression (`fzstd`), fetching only the single shard
 * or postcode cluster needed (~20–120 KB) instead of the entire state archive.
 */

import { decompress as zstdDecompress } from 'fzstd';
import type { GeocodeResult } from '../../../viewer/src/tools/drive/drive_geocoder';
import {
  inferStatesFromQuery,
  normalizeAddressText,
  parseUsAddressQuery,
  resolveAddressShardPrefix,
  scoreOvertureAddressShard,
  type OvertureAddressManifest,
  type OvertureAddressShard,
  type OverturePostcodeShard,
} from './gazetteer';

export const DEFAULT_REMOTE_ADDRESSES_BASE =
  'https://packs.nosignalmaps.com/packs/maps/addresses/2026-12';

const ZIM_MAGIC = 0x44d495a; // "ZIM\x04" little-endian
const ZIM_HEADER_BYTES = 80;
const MAX_INLINE_DIR_SPAN_BYTES = 512 * 1024;
const MAX_CACHED_CLUSTERS = 24;
const MAX_READERS_PER_SESSION = 8;

interface ZimHeaderMeta {
  articleCount: number;
  clusterCount: number;
  urlPtrPos: number;
  clusterPtrPos: number;
  totalSize: number;
}

interface ZimDirTarget {
  clusterNum: number;
  blobNum: number;
}

interface ParsedDirEntry {
  namespace: string;
  url: string;
  isRedirect: boolean;
  redirectIdx?: number;
  clusterNum?: number;
  blobNum?: number;
}

function readU64AsNumber(view: DataView, offset: number): number {
  const lo = view.getUint32(offset, true);
  const hi = view.getUint32(offset + 4, true);
  return hi * 4294967296 + lo;
}

function parseContentRangeTotal(headerVal: string | null): number | null {
  if (!headerVal) return null;
  const m = /\/(\d+)\s*$/.exec(headerVal);
  if (!m) return null;
  const n = Number(m[1]);
  return Number.isFinite(n) && n > 0 ? n : null;
}

const textDecoder = new TextDecoder('utf-8');

function decodeNullTerminatedUtf8(bytes: Uint8Array, start: number): { text: string; nextOffset: number } {
  let end = start;
  while (end < bytes.length && bytes[end] !== 0) end++;
  const text = textDecoder.decode(bytes.subarray(start, end));
  return { text, nextOffset: Math.min(end + 1, bytes.length) };
}

function parseDirEntryAt(bytes: Uint8Array, offset: number): ParsedDirEntry | null {
  if (offset + 12 > bytes.length) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset + offset, bytes.byteLength - offset);
  const mimeType = view.getUint16(0, true);
  const namespace = String.fromCharCode(bytes[offset + 3]);
  if (mimeType === 0xffff) {
    // Redirect entry: mime(2) + paramLen(1) + ns(1) + rev(4) + redirectIdx(4) + url\0
    if (offset + 13 > bytes.length) return null;
    const redirectIdx = view.getUint32(8, true);
    const { text: url } = decodeNullTerminatedUtf8(bytes, offset + 12);
    return { namespace, url, isRedirect: true, redirectIdx };
  }
  // Content entry: mime(2) + paramLen(1) + ns(1) + rev(4) + cluster(4) + blob(4) + url\0
  if (offset + 17 > bytes.length) return null;
  const clusterNum = view.getUint32(8, true);
  const blobNum = view.getUint32(12, true);
  const { text: url } = decodeNullTerminatedUtf8(bytes, offset + 16);
  return { namespace, url, isRedirect: false, clusterNum, blobNum };
}

/**
 * Pure-TS HTTP 206 Range reader for ZIM v6 archives (uncompressed + Zstd clusters).
 */
export class RemoteZimRangeReader {
  private readonly url: string;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;

  private headerPromise: Promise<ZimHeaderMeta> | null = null;
  private tablesPromise: Promise<{
    urlPtrs: number[];
    clusterPtrs: number[];
    minEntryPos: number;
    dirMap: Map<string, ZimDirTarget> | null;
  }> | null = null;
  private readonly clusterCache = new Map<number, Uint8Array>();
  private readonly jsonCache = new Map<string, unknown>();

  constructor(url: string, opts: { fetchImpl?: typeof fetch; timeoutMs?: number } = {}) {
    this.url = url;
    this.fetchImpl = opts.fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
    this.timeoutMs = opts.timeoutMs ?? 4500;
  }

  private async fetchRange(start: number, end: number): Promise<{ bytes: Uint8Array; totalSize: number | null }> {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), this.timeoutMs) : null;
    try {
      const resp = await this.fetchImpl(this.url, {
        method: 'GET',
        headers: {
          Range: `bytes=${start}-${end}`,
          'Accept-Encoding': 'identity',
        },
        signal: controller?.signal,
      });
      if (resp.status !== 206 && resp.status !== 200) {
        throw new Error(`HTTP ${resp.status} for Range bytes=${start}-${end}`);
      }
      const buf = new Uint8Array(await resp.arrayBuffer());
      const totalSize = parseContentRangeTotal(resp.headers.get('Content-Range'));
      // If a server ignored Range and returned 200 full body, slice locally to stay safe.
      if (resp.status === 200 && buf.length > end - start + 1) {
        return {
          bytes: buf.subarray(start, Math.min(end + 1, buf.length)),
          totalSize: buf.length,
        };
      }
      return { bytes: buf, totalSize };
    } finally {
      if (timer !== null) clearTimeout(timer);
    }
  }

  private async loadHeader(): Promise<ZimHeaderMeta> {
    if (!this.headerPromise) {
      this.headerPromise = (async () => {
        const { bytes, totalSize } = await this.fetchRange(0, ZIM_HEADER_BYTES - 1);
        if (bytes.length < ZIM_HEADER_BYTES) {
          throw new Error('Truncated ZIM header');
        }
        const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
        const magic = view.getUint32(0, true);
        if (magic !== ZIM_MAGIC) {
          throw new Error(`Invalid ZIM magic: 0x${magic.toString(16)}`);
        }
        const articleCount = view.getUint32(24, true);
        const clusterCount = view.getUint32(28, true);
        const urlPtrPos = readU64AsNumber(view, 32);
        const clusterPtrPos = readU64AsNumber(view, 48);
        return {
          articleCount,
          clusterCount,
          urlPtrPos,
          clusterPtrPos,
          totalSize: totalSize ?? Math.max(urlPtrPos + articleCount * 8, clusterPtrPos + clusterCount * 8),
        };
      })().catch((err) => {
        this.headerPromise = null;
        throw err;
      });
    }
    return this.headerPromise;
  }

  private async loadTables(): Promise<{
    urlPtrs: number[];
    clusterPtrs: number[];
    minEntryPos: number;
    dirMap: Map<string, ZimDirTarget> | null;
  }> {
    if (!this.tablesPromise) {
      this.tablesPromise = (async () => {
        const hdr = await this.loadHeader();
        const urlTableEnd = hdr.urlPtrPos + hdr.articleCount * 8 - 1;
        const clusterTableEnd = hdr.clusterPtrPos + hdr.clusterCount * 8 - 1;

        let urlPtrBytes: Uint8Array;
        let clusterPtrBytes: Uint8Array;

        // Coalesce adjacent urlPtr + clusterPtr tables into a single Range request
        const combinedStart = Math.min(hdr.urlPtrPos, hdr.clusterPtrPos);
        const combinedEnd = Math.max(urlTableEnd, clusterTableEnd);
        if (combinedEnd - combinedStart + 1 <= 256 * 1024) {
          const { bytes } = await this.fetchRange(combinedStart, combinedEnd);
          const uOff = hdr.urlPtrPos - combinedStart;
          const cOff = hdr.clusterPtrPos - combinedStart;
          urlPtrBytes = bytes.subarray(uOff, uOff + hdr.articleCount * 8);
          clusterPtrBytes = bytes.subarray(cOff, cOff + hdr.clusterCount * 8);
        } else {
          const [uRes, cRes] = await Promise.all([
            this.fetchRange(hdr.urlPtrPos, urlTableEnd),
            this.fetchRange(hdr.clusterPtrPos, clusterTableEnd),
          ]);
          urlPtrBytes = uRes.bytes;
          clusterPtrBytes = cRes.bytes;
        }

        const uView = new DataView(urlPtrBytes.buffer, urlPtrBytes.byteOffset, urlPtrBytes.byteLength);
        const urlPtrs = new Array<number>(hdr.articleCount);
        let minEntryPos = Number.MAX_SAFE_INTEGER;
        let maxEntryPos = 0;
        for (let i = 0; i < hdr.articleCount; i++) {
          const p = readU64AsNumber(uView, i * 8);
          urlPtrs[i] = p;
          if (p < minEntryPos) minEntryPos = p;
          if (p > maxEntryPos) maxEntryPos = p;
        }

        const cView = new DataView(clusterPtrBytes.buffer, clusterPtrBytes.byteOffset, clusterPtrBytes.byteLength);
        const clusterPtrs = new Array<number>(hdr.clusterCount);
        for (let i = 0; i < hdr.clusterCount; i++) {
          clusterPtrs[i] = readU64AsNumber(cView, i * 8);
        }

        // Fast path: fetch contiguous directory entries in ONE Range slice when <= 512 KB
        let dirMap: Map<string, ZimDirTarget> | null = null;
        if (hdr.articleCount > 0 && minEntryPos < hdr.urlPtrPos) {
          const dirEnd = Math.min(hdr.totalSize - 1, Math.max(maxEntryPos + 256, hdr.urlPtrPos - 1));
          const span = dirEnd - minEntryPos + 1;
          if (span > 0 && span <= MAX_INLINE_DIR_SPAN_BYTES) {
            const { bytes: dirBytes } = await this.fetchRange(minEntryPos, dirEnd);
            const parsedEntries: Array<ParsedDirEntry | null> = new Array(hdr.articleCount);
            for (let i = 0; i < hdr.articleCount; i++) {
              const rel = urlPtrs[i] - minEntryPos;
              parsedEntries[i] = rel >= 0 && rel < dirBytes.length ? parseDirEntryAt(dirBytes, rel) : null;
            }
            dirMap = new Map<string, ZimDirTarget>();
            for (let i = 0; i < parsedEntries.length; i++) {
              const e = parsedEntries[i];
              if (!e) continue;
              let resolved: ParsedDirEntry | null = e;
              let hops = 0;
              while (resolved && resolved.isRedirect && resolved.redirectIdx !== undefined && hops < 4) {
                resolved = parsedEntries[resolved.redirectIdx] ?? null;
                hops++;
              }
              if (
                resolved &&
                !resolved.isRedirect &&
                resolved.clusterNum !== undefined &&
                resolved.blobNum !== undefined
              ) {
                dirMap.set(`${e.namespace}${e.url}`, {
                  clusterNum: resolved.clusterNum,
                  blobNum: resolved.blobNum,
                });
              }
            }
          }
        }

        return { urlPtrs, clusterPtrs, minEntryPos, dirMap };
      })().catch((err) => {
        this.tablesPromise = null;
        throw err;
      });
    }
    return this.tablesPromise;
  }

  private async binarySearchEntry(targetKey: string): Promise<ZimDirTarget | null> {
    const hdr = await this.loadHeader();
    const { urlPtrs } = await this.loadTables();
    let lo = 0;
    let hi = urlPtrs.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1;
      const pos = urlPtrs[mid];
      const { bytes } = await this.fetchRange(pos, Math.min(hdr.totalSize - 1, pos + 255));
      const entry = parseDirEntryAt(bytes, 0);
      if (!entry) return null;
      const key = `${entry.namespace}${entry.url}`;
      if (key === targetKey) {
        let resolved: ParsedDirEntry | null = entry;
        let hops = 0;
        while (resolved && resolved.isRedirect && resolved.redirectIdx !== undefined && hops < 4) {
          const rPos = urlPtrs[resolved.redirectIdx];
          if (rPos === undefined) return null;
          const rBuf = await this.fetchRange(rPos, Math.min(hdr.totalSize - 1, rPos + 255));
          resolved = parseDirEntryAt(rBuf.bytes, 0);
          hops++;
        }
        if (
          resolved &&
          !resolved.isRedirect &&
          resolved.clusterNum !== undefined &&
          resolved.blobNum !== undefined
        ) {
          return { clusterNum: resolved.clusterNum, blobNum: resolved.blobNum };
        }
        return null;
      }
      if (key < targetKey) lo = mid + 1;
      else hi = mid - 1;
    }
    return null;
  }

  private async resolveTarget(relPath: string): Promise<ZimDirTarget | null> {
    const clean = relPath.replace(/^\/+/, '');
    const key = `C${clean}`;
    const tables = await this.loadTables();
    if (tables.dirMap) {
      return tables.dirMap.get(key) ?? null;
    }
    return this.binarySearchEntry(key);
  }

  private async loadDecompressedCluster(clusterNum: number): Promise<{ raw: Uint8Array; extended: boolean }> {
    const hdr = await this.loadHeader();
    const { clusterPtrs, minEntryPos } = await this.loadTables();
    if (clusterNum < 0 || clusterNum >= clusterPtrs.length) {
      throw new Error(`Cluster index out of range: ${clusterNum}`);
    }

    const start = clusterPtrs[clusterNum];
    let endExclusive = hdr.totalSize;
    if (clusterNum + 1 < clusterPtrs.length && clusterPtrs[clusterNum + 1] > start) {
      endExclusive = clusterPtrs[clusterNum + 1];
    } else {
      const candidates = [minEntryPos, hdr.urlPtrPos, hdr.clusterPtrPos, hdr.totalSize].filter((p) => p > start);
      if (candidates.length > 0) endExclusive = Math.min(...candidates);
    }

    const cached = this.clusterCache.get(clusterNum);
    if (cached) {
      // Byte 0 of cached buffer stores extended flag (0 or 1), followed by decompressed cluster payload
      return { raw: cached.subarray(1), extended: cached[0] === 1 };
    }

    const { bytes } = await this.fetchRange(start, endExclusive - 1);
    if (bytes.length < 2) {
      throw new Error(`Empty ZIM cluster ${clusterNum}`);
    }
    const flags = bytes[0];
    const comp = flags & 0x0f;
    const extended = (flags & 0x10) !== 0;
    const body = bytes.subarray(1);

    let decompressed: Uint8Array;
    if (comp === 0 || comp === 1) {
      decompressed = body;
    } else if (comp === 5) {
      decompressed = zstdDecompress(body);
    } else {
      throw new Error(`Unsupported ZIM cluster compression ${comp}`);
    }

    // Store [extendedFlag, ...decompressed] in bounded LRU cache
    const packed = new Uint8Array(decompressed.length + 1);
    packed[0] = extended ? 1 : 0;
    packed.set(decompressed, 1);
    if (this.clusterCache.size >= MAX_CACHED_CLUSTERS) {
      const oldestKey = this.clusterCache.keys().next().value;
      if (oldestKey !== undefined) this.clusterCache.delete(oldestKey);
    }
    this.clusterCache.set(clusterNum, packed);

    return { raw: decompressed, extended };
  }

  public async readEntryBytes(relPath: string): Promise<Uint8Array | null> {
    const target = await this.resolveTarget(relPath);
    if (!target) return null;
    const { raw, extended } = await this.loadDecompressedCluster(target.clusterNum);
    const width = extended ? 8 : 4;
    const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
    const offPos = target.blobNum * width;
    if (offPos + width * 2 > raw.byteLength) return null;
    const blobStart = extended ? readU64AsNumber(view, offPos) : view.getUint32(offPos, true);
    const blobEnd = extended ? readU64AsNumber(view, offPos + width) : view.getUint32(offPos + width, true);
    if (blobEnd < blobStart || blobEnd > raw.byteLength) return null;
    return raw.subarray(blobStart, blobEnd);
  }

  public async readEntryJson<T>(relPath: string): Promise<T | null> {
    const clean = relPath.replace(/^\/+/, '');
    if (this.jsonCache.has(clean)) {
      return this.jsonCache.get(clean) as T | null;
    }
    const bytes = await this.readEntryBytes(clean);
    if (!bytes) {
      this.jsonCache.set(clean, null);
      return null;
    }
    const parsed = JSON.parse(textDecoder.decode(bytes)) as T;
    if (this.jsonCache.size >= 64) {
      const oldestKey = this.jsonCache.keys().next().value;
      if (oldestKey !== undefined) this.jsonCache.delete(oldestKey);
    }
    this.jsonCache.set(clean, parsed);
    return parsed;
  }
}

export interface RemoteZimAddressSearcherOptions {
  /** Must return true ONLY when online AND NOT in strict offline air-gap mode. */
  isOnlineAndAllowed: () => boolean;
  /** Uppercase 2-letter state abbreviations that already have a local addresses ZIM mounted. */
  getMountedAddressStates?: () => ReadonlySet<string>;
  /** Resolve HTTPS URL for a given uppercase US state abbreviation (e.g. "UT"). */
  resolveStatePackUrl?: (stateAbbr: string) => string | null;
  /** Infer fallback state from current map center when query omits state & ZIP. */
  getBiasState?: () => string | null;
  /** Injectable fetch implementation (for offline/loopback HTTP 206 tests). */
  fetchImpl?: typeof fetch;
  /** Per-range-request timeout in ms (default 4500). */
  timeoutMs?: number;
}

export function defaultRemoteAddressZimUrl(stateAbbr: string): string {
  const lower = stateAbbr.trim().toLowerCase();
  return `${DEFAULT_REMOTE_ADDRESSES_BASE}/nosignal_addresses_us_${lower}_2026-12.zim`;
}

/**
 * Heuristically determines whether a query looks like a rooftop street address or ZIP5
 * worth querying against the remote per-state Overture Addresses ZIM CDN.
 */
export function shouldQueryRemoteAddressZim(query: string): boolean {
  const parsed = parseUsAddressQuery(query);
  if (parsed.purePostcode && parsed.postcode) return true;
  if (parsed.number && parsed.streetNorm.length >= 2) return true;
  // Also allow street/postcode queries with explicit state or ZIP (e.g. "Main St, Moab, UT")
  if ((parsed.state || parsed.postcode) && parsed.streetNorm.length >= 3) return true;
  // Street suffix without house number (e.g. "Zion Park Blvd", "Main St")
  if (parsed.streetNorm.split(' ').length >= 2 && /\b(st|ave|blvd|rd|dr|ln|ct|cir|pl|trl|pkwy|hwy|way|loop|rte|cyn)$/.test(parsed.streetNorm)) {
    return true;
  }
  return false;
}

/**
 * Online-only HTTP 206 Range ZIM address searcher wired as a Drive `ExternalPlaceSearcher`.
 */
export class RemoteZimAddressSearcher {
  private readonly opts: RemoteZimAddressSearcherOptions;
  private readonly readers = new Map<string, RemoteZimRangeReader>();

  constructor(opts: RemoteZimAddressSearcherOptions) {
    this.opts = opts;
  }

  private getReader(url: string): RemoteZimRangeReader {
    let reader = this.readers.get(url);
    if (!reader) {
      if (this.readers.size >= MAX_READERS_PER_SESSION) {
        const oldest = this.readers.keys().next().value;
        if (oldest !== undefined) this.readers.delete(oldest);
      }
      reader = new RemoteZimRangeReader(url, {
        fetchImpl: this.opts.fetchImpl,
        timeoutMs: this.opts.timeoutMs,
      });
      this.readers.set(url, reader);
    }
    return reader;
  }

  private inferTargetStates(query: string): string[] {
    const explicit = inferStatesFromQuery(query);
    if (explicit.length > 0) return explicit.slice(0, 2);
    const bias = this.opts.getBiasState?.();
    if (bias && /^[A-Z]{2}$/i.test(bias)) {
      return [bias.toUpperCase()];
    }
    return [];
  }

  public async search(query: string, limit = 8): Promise<GeocodeResult[]> {
    if (!this.opts.isOnlineAndAllowed()) return [];
    const trimmed = (query || '').trim();
    if (trimmed.length < 3) return [];
    if (!shouldQueryRemoteAddressZim(trimmed)) return [];

    const states = this.inferTargetStates(trimmed);
    if (states.length === 0) return [];

    const mounted = this.opts.getMountedAddressStates?.();
    const candidateStates = states.filter((st) => !mounted?.has(st));
    if (candidateStates.length === 0) return [];

    const parsed = parseUsAddressQuery(trimmed);
    const out: GeocodeResult[] = [];

    await Promise.all(
      candidateStates.map(async (st) => {
        const packUrl = this.opts.resolveStatePackUrl?.(st) ?? defaultRemoteAddressZimUrl(st);
        if (!packUrl) return;
        const reader = this.getReader(packUrl);
        try {
          if (parsed.purePostcode && parsed.postcode) {
            const pc = await reader.readEntryJson<OverturePostcodeShard>(
              `addresses/postcodes/${parsed.postcode}.json`,
            );
            if (!pc || !Number.isFinite(pc.lat) || !Number.isFinite(pc.lon)) return;
            const city = Array.isArray(pc.cities) && pc.cities[0] ? pc.cities[0] : '';
            const label = city ? `${city}, ${st} ${pc.postcode || parsed.postcode}` : `${st} ${parsed.postcode}`;
            out.push({
              id: `cdn-zip:${st}:${parsed.postcode}`,
              label,
              subtitle: `ZIP ${parsed.postcode} · CDN · Get ${st} pack for offline`,
              lat: pc.lat,
              lon: pc.lon,
              kind: 'postcode',
              score: 94,
              sourceId: 'remote-zim-cdn',
            });
            return;
          }

          if (!parsed.streetNorm) return;
          const manifest = await reader.readEntryJson<OvertureAddressManifest>('addresses/manifest.json');
          if (!manifest) return;
          const prefix = resolveAddressShardPrefix(parsed.streetNorm, manifest);
          if (manifest.shards && !(prefix in manifest.shards)) return;

          const shard = await reader.readEntryJson<OvertureAddressShard>(
            `addresses/shards/${prefix}.json`,
          );
          if (!shard || !Array.isArray(shard.g)) return;

          const matches = scoreOvertureAddressShard(shard, parsed, {
            archiveId: `cdn-${st.toLowerCase()}`,
            stateAbbr: String(manifest.state_abbr ?? st).toUpperCase(),
            license: manifest.license ?? 'CDLA-Permissive-2.0',
          });
          for (const m of matches.slice(0, limit)) {
            const addrLine = m.unit ? `${m.number} ${m.street} #${m.unit}`.trim() : `${m.number} ${m.street}`.trim();
            const loc = [m.city, [m.state, m.postcode].filter(Boolean).join(' ')].filter(Boolean).join(', ');
            out.push({
              id: `cdn-addr:${st}:${m.number}:${normalizeAddressText(m.street)}:${m.postcode}:${m.lat.toFixed(5)}`,
              label: addrLine || m.formatted,
              subtitle: loc
                ? `${loc} · CDN · Get ${st} pack for offline`
                : `CDN · Get ${st} pack for offline`,
              lat: m.lat,
              lon: m.lon,
              kind: 'address',
              score: Math.round(72 + m.score * 26),
              sourceId: 'remote-zim-cdn',
            });
          }
        } catch {
          // Graceful fail-closed on network/CORS/timeout errors — never stall Drive UI
        }
      }),
    );

    out.sort((a, b) => b.score - a.score || a.label.localeCompare(b.label));
    return out.slice(0, limit);
  }
}
