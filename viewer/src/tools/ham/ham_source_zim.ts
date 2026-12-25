/**
 * Dual-mode HamZIM data client:
 * - Same-origin `/api/ham/*` loopback API (Mobile Companion / Desktop)
 * - Pure-ZIM sibling fallback via `CatalogComposer` (`ham_live_*`, `ham_callsigns_*`, `ham_static_*`, `rf_clutter_*`)
 * - Merges client-side local BYO CHIRP/RadioID records (`LocalByoStore`).
 */

import type { CatalogComposer, CatalogLayerEntry } from '../catalog_composer';
import { byoChannelsToStations, LocalByoStore } from './chirp_io';
import type { HamStationRecord } from './rf_physics';

export interface CallsignRecord {
  callsign: string;
  country: string;
  name: string;
  licenseClass?: string;
  city?: string;
  state?: string;
  zip?: string;
  grid4?: string;
  status: string;
  source?: string;
}

export interface SatelliteTleEntry {
  noradId: number;
  name: string;
  tle1?: string;
  tle2?: string;
  tle_line1?: string;
  tle_line2?: string;
  uplinkMhz?: number;
  downlinkMhz?: number;
  mode?: string;
}

export interface HamStatusSummary {
  backend: 'loopback' | 'zim' | 'offline-empty';
  packCount: number;
  stationCount: number;
  byoChannelCount: number;
  lastDeltaSeq?: number;
  hasClutterPack: boolean;
}

function featureToStation(f: GeoJSON.Feature): HamStationRecord | null {
  if (!f.geometry || f.geometry.type !== 'Point') return null;
  const coords = f.geometry.coordinates;
  if (!Array.isArray(coords) || coords.length < 2) return null;
  const p = (f.properties ?? {}) as Record<string, unknown>;
  const id = String(p.id ?? f.id ?? `${coords[0]},${coords[1]}`);
  return {
    id,
    callsign: typeof p.callsign === 'string' ? p.callsign : undefined,
    name: typeof p.name === 'string' ? p.name : id,
    kind: typeof p.kind === 'string' ? p.kind : 'repeater',
    mode: typeof p.mode === 'string' ? p.mode : undefined,
    lon: Number(coords[0]),
    lat: Number(coords[1]),
    elevM: typeof p.elevM === 'number' ? p.elevM : typeof p.elev_m === 'number' ? p.elev_m : undefined,
    freqMhz: typeof p.freqMhz === 'number' ? p.freqMhz : typeof p.freq_mhz === 'number' ? p.freq_mhz : undefined,
    offsetMhz: typeof p.offsetMhz === 'number' ? p.offsetMhz : typeof p.offset_mhz === 'number' ? p.offset_mhz : undefined,
    toneCtcss: typeof p.toneCtcss === 'number' ? p.toneCtcss : typeof p.tone_ctcss === 'number' ? p.tone_ctcss : undefined,
    source: typeof p.source === 'string' ? p.source : 'ham_zim',
    pointOnly: typeof p.pointOnly === 'boolean' ? p.pointOnly : typeof p.point_only === 'boolean' ? p.point_only : undefined,
    meta: p,
  };
}

export class HamDataClient {
  private readonly composer: CatalogComposer;
  public readonly byoStore = new LocalByoStore();
  private hamEntries: CatalogLayerEntry[] = [];
  private clutterEntries: CatalogLayerEntry[] = [];
  private cachedStations: HamStationRecord[] = [];
  private cachedSatellites: SatelliteTleEntry[] = [];
  private ulsShardCache = new Map<string, CallsignRecord[]>();
  private loopbackAvailable: boolean | null = null;

  constructor(composer: CatalogComposer) {
    this.composer = composer;
  }

  public syncCatalogEntries(): void {
    const entries = this.composer.getEntries();
    this.hamEntries = entries.filter((e) => e.layerKind === 'ham');
    this.clutterEntries = entries.filter((e) => e.layerKind === 'landcover' || e.layerKind === 'rf_clutter');
  }

  public hasClutterPack(): boolean {
    return this.clutterEntries.length > 0;
  }

  public getClutterEntries(): CatalogLayerEntry[] {
    return [...this.clutterEntries];
  }

  public async probeBackend(forceLoopbackProbe = false): Promise<HamStatusSummary> {
    this.syncCatalogEntries();
    const byoCount = (await this.byoStore.listChannels()).length;
    const win = window as unknown as { OpenMapZimNative?: unknown };
    let shouldProbeLoopback = forceLoopbackProbe || Boolean(win.OpenMapZimNative);
    const isFileProto = typeof window !== 'undefined' && window.location?.protocol === 'file:';
    if (!shouldProbeLoopback && !isFileProto && this.hamEntries.length === 0) {
      try {
        const hResp = await fetch('/api/health', { signal: AbortSignal.timeout(1000) });
        if (hResp.ok) {
          const hJson = (await hResp.json()) as Record<string, unknown>;
          if (Boolean(hJson.ham || hJson.ham_api || hJson.hamApi)) {
            shouldProbeLoopback = true;
          }
        }
      } catch {
        // Not running behind a loopback API server
      }
    }

    if (shouldProbeLoopback) {
      try {
        const resp = await fetch('/api/ham/status', { signal: AbortSignal.timeout(1500) });
        if (resp.ok) {
          const data = (await resp.json()) as Record<string, unknown>;
          this.loopbackAvailable = true;
          return {
            backend: 'loopback',
            packCount: this.hamEntries.length,
            stationCount: Number(data.station_count ?? data.stationCount ?? 0),
            byoChannelCount: Number(data.byo_channel_count ?? byoCount),
            lastDeltaSeq: typeof data.last_delta_seq === 'number' ? data.last_delta_seq : undefined,
            hasClutterPack: this.clutterEntries.length > 0,
          };
        }
      } catch {
        // Loopback API absent; use pure-ZIM sibling fallback
      }
    }
    this.loopbackAvailable = false;
    await this.preloadZimIndexIfNeeded();
    return {
      backend: this.hamEntries.length > 0 ? 'zim' : 'offline-empty',
      packCount: this.hamEntries.length,
      stationCount: this.cachedStations.length,
      byoChannelCount: byoCount,
      hasClutterPack: this.clutterEntries.length > 0,
    };
  }

  private async preloadZimIndexIfNeeded(): Promise<void> {
    if (this.cachedStations.length > 0 || this.hamEntries.length === 0) return;
    const loaded: HamStationRecord[] = [];
    const sats: SatelliteTleEntry[] = [];

    for (const entry of this.hamEntries) {
      const idxRel = entry.sources?.stationsIndex ?? entry.sources?.hamStations ?? 'index/stations.json';
      try {
        const r = await fetch(new URL(idxRel, entry.contentBase).href);
        if (r.ok) {
          const body = (await r.json()) as { stations?: HamStationRecord[]; features?: GeoJSON.Feature[] };
          if (Array.isArray(body.stations)) {
            loaded.push(...body.stations);
          } else if (Array.isArray(body.features)) {
            for (const f of body.features) {
              const st = featureToStation(f);
              if (st) loaded.push(st);
            }
          }
        }
      } catch {
        // Ignore missing index in non-live packs
      }

      const satRel = entry.sources?.satellites ?? 'satellites/amateur.json';
      try {
        const rSat = await fetch(new URL(satRel, entry.contentBase).href);
        if (rSat.ok) {
          const satBody = (await rSat.json()) as { satellites?: SatelliteTleEntry[] };
          if (Array.isArray(satBody.satellites)) {
            sats.push(...satBody.satellites);
          }
        }
      } catch {
        // Ignore missing satellites file
      }
    }

    this.cachedStations = loaded;
    this.cachedSatellites = sats;
  }

  public getCachedStations(): HamStationRecord[] {
    return [...this.cachedStations];
  }

  public getSatellites(): SatelliteTleEntry[] {
    return [...this.cachedSatellites];
  }

  public addInMemoryStations(stations: readonly HamStationRecord[]): void {
    const existingIds = new Set(this.cachedStations.map((s) => s.id));
    for (const s of stations) {
      if (!existingIds.has(s.id)) {
        this.cachedStations.push(s);
        existingIds.add(s.id);
      }
    }
  }

  public async queryStations(opts: {
    bbox?: [number, number, number, number];
    kinds?: string[];
    modes?: string[];
    includeByo?: boolean;
    limit?: number;
  } = {}): Promise<HamStationRecord[]> {
    const limit = opts.limit ?? 500;
    const includeByo = opts.includeByo ?? true;
    const results: HamStationRecord[] = [];

    if (this.loopbackAvailable) {
      try {
        const params = new URLSearchParams();
        if (opts.bbox) params.set('bbox', opts.bbox.join(','));
        if (opts.kinds?.length) params.set('kinds', opts.kinds.join(','));
        if (opts.modes?.length) params.set('modes', opts.modes.join(','));
        params.set('include_byo', String(includeByo));
        params.set('limit', String(limit));
        const resp = await fetch(`/api/ham/stations?${params.toString()}`);
        if (resp.ok) {
          const fc = (await resp.json()) as GeoJSON.FeatureCollection;
          for (const f of fc.features ?? []) {
            const st = featureToStation(f);
            if (st) results.push(st);
          }
          return results;
        }
      } catch {
        // fallback below
      }
    }

    await this.preloadZimIndexIfNeeded();
    const byoList = includeByo ? byoChannelsToStations(await this.byoStore.listChannels()) : [];
    const pool = [...this.cachedStations, ...byoList];
    const kindSet = opts.kinds?.length ? new Set(opts.kinds.map((k) => k.toLowerCase())) : null;
    const modeSet = opts.modes?.length ? new Set(opts.modes.map((m) => m.toUpperCase())) : null;

    for (const st of pool) {
      if (kindSet && !kindSet.has(st.kind.toLowerCase())) continue;
      if (modeSet && (!st.mode || !modeSet.has(st.mode.toUpperCase()))) continue;
      if (opts.bbox) {
        const [minLon, minLat, maxLon, maxLat] = opts.bbox;
        if (st.lon < minLon || st.lon > maxLon || st.lat < minLat || st.lat > maxLat) continue;
      }
      results.push(st);
      if (results.length >= limit) break;
    }
    return results;
  }

  public async lookupCallsign(query: string, limit = 25): Promise<CallsignRecord[]> {
    const rawUpper = query.trim().toUpperCase();
    const clean = rawUpper.replace(/[^A-Z0-9]/g, '');
    if (!clean) return [];

    if (this.loopbackAvailable) {
      try {
        const params = new URLSearchParams({ q: rawUpper, limit: String(limit) });
        const resp = await fetch(`/api/ham/callsign?${params.toString()}`);
        if (resp.ok) {
          const data = (await resp.json()) as { results?: CallsignRecord[] };
          if (Array.isArray(data.results)) return data.results;
        }
      } catch {
        // fallback to ZIM shard
      }
    }

    const out: CallsignRecord[] = [];
    // Prefix-sharded pure-ZIM lookup matching ham_pack.py:_shard_path_for_callsign (`uls/{c0}/{c1}{c2}.json`)
    const padded = clean.padEnd(3, '_');
    const shardKey = `${padded[0]}/${padded[1]}${padded[2]}`;
    for (const entry of this.hamEntries) {
      const cacheId = `${entry.contentBase}|${shardKey}`;
      let shard = this.ulsShardCache.get(cacheId);
      if (!shard) {
        try {
          const url = new URL(`uls/${shardKey}.json`, entry.contentBase).href;
          const resp = await fetch(url);
          if (resp.ok) {
            const raw = (await resp.json()) as { records?: CallsignRecord[] } | CallsignRecord[];
            shard = Array.isArray(raw) ? raw : Array.isArray(raw.records) ? raw.records : [];
            this.ulsShardCache.set(cacheId, shard);
          }
        } catch {
          // shard absent in this archive
        }
      }
      if (shard) {
        for (const rec of shard) {
          const recRaw = rec.callsign.toUpperCase();
          const recClean = recRaw.replace(/[^A-Z0-9]/g, '');
          if (recRaw.startsWith(rawUpper) || recClean.startsWith(clean)) {
            out.push(rec);
            if (out.length >= limit) break;
          }
        }
      }
      if (out.length >= limit) break;
    }

    // Merge local BYO DMR user records if any
    const localDmr = await this.byoStore.lookupDmrCallsign(clean);
    for (const d of localDmr) {
      if (!out.some((r) => r.callsign === d.callsign)) {
        out.push({
          callsign: d.callsign,
          country: d.country || 'BYO',
          name: `${d.firstName} ${d.lastName}`.trim() || `DMR #${d.radioId}`,
          city: d.city,
          state: d.state,
          status: 'BYO',
          source: 'local_byo',
        });
      }
    }
    return out.slice(0, limit);
  }
}
