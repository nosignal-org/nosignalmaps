/**
 * Unified offline multi-archive geocoder for NoSignalMaps Driving Navigation.
 *
 * Queries installed offline archives over same-origin loopback/Kiwix paths:
 *   1. Direct coordinates (`37.205, -112.995`)
 *   2. Per-state Overture Maps Addresses ZIMs (`nosignal_addresses_us_<abbr>_*.zim`,
 *      CDLA-Permissive-2.0): `addresses/manifest.json` + adaptive 2/3-char street shards
 *      (`addresses/shards/{prefix}.json`) + ZIP5 (`addresses/postcodes/{zip5}.json`)
 *   3. Per-state SZCI Routing Street & Intersection shards (`nosignal_routing_us_<abbr>_*.zim`):
 *      `routing-data/streets-index.json` + `routing-data/streets-shard-<p2>.json`
 *   4. Optional injected local gazetteer / POI providers (e.g., Mobile `UsGazetteerIndex`,
 *      Desktop `/api/catalog/gazetteer.json`, `PoisZimBridge`)
 */

import { haversineMeters } from './szci_router';

export interface GeocoderArchiveSource {
  id: string;
  title: string;
  contentBase: string;
  kind: 'addresses' | 'routing' | 'streetzim';
  region?: string;
  stateAbbr?: string;
  bounds?: [number, number, number, number];
}

export interface GeocodeResult {
  id: string;
  label: string;
  subtitle: string;
  lat: number;
  lon: number;
  kind: 'address' | 'street' | 'intersection' | 'postcode' | 'place' | 'coord';
  score: number;
  distanceM?: number;
  sourceId: string;
}

export type ExternalPlaceSearcher = (
  query: string,
  limit: number,
) => Promise<GeocodeResult[]> | GeocodeResult[];

interface AddressManifest {
  state_abbr?: string;
  state?: string;
  prefix_len?: number;
  subshard_len?: number;
  subsharded_prefixes?: string[];
  shards?: Record<string, number>;
}

interface AddressShardPayload {
  p: string;
  /** [streetDisp, cityDisp, zip5, Array<[number, unit, lat, lon]>] */
  g: Array<[string, string, string, Array<[string, string, number, number]>]>;
}

interface PostcodeShardPayload {
  postcode: string;
  cities?: string[];
  count?: number;
  lat: number;
  lon: number;
}

interface RoutingStreetsIndex {
  shards?: Record<string, number>;
}

/** [label, latE7, lonE7, minClass, isIntersection] */
type RoutingStreetRow = [string, number, number, number, number];

const DIRECTIONALS: Record<string, string> = {
  north: 'n',
  n: 'n',
  south: 's',
  s: 's',
  east: 'e',
  e: 'e',
  west: 'w',
  w: 'w',
  northeast: 'ne',
  ne: 'ne',
  northwest: 'nw',
  nw: 'nw',
  southeast: 'se',
  se: 'se',
  southwest: 'sw',
  sw: 'sw',
};

const STREET_SUFFIXES: Record<string, string> = {
  street: 'st',
  str: 'st',
  st: 'st',
  avenue: 'ave',
  ave: 'ave',
  av: 'ave',
  boulevard: 'blvd',
  blvd: 'blvd',
  road: 'rd',
  rd: 'rd',
  drive: 'dr',
  drv: 'dr',
  dr: 'dr',
  lane: 'ln',
  ln: 'ln',
  court: 'ct',
  ct: 'ct',
  circle: 'cir',
  cir: 'cir',
  place: 'pl',
  pl: 'pl',
  trail: 'trl',
  trl: 'trl',
  parkway: 'pkwy',
  pkwy: 'pkwy',
  highway: 'hwy',
  hwy: 'hwy',
  terrace: 'ter',
  ter: 'ter',
  way: 'way',
  loop: 'loop',
  route: 'rte',
  rte: 'rte',
  canyon: 'cyn',
  cyn: 'cyn',
};

const COORD_RE = /^\s*(-?\d{1,2}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)\s*$/;
const ZIP5_RE = /\b(\d{5})(?:-\d{4})?\b/;
const HOUSE_NUM_RE = /^(\d+[a-z0-9/-]*)\s+(.+)$/i;

export function normalizeText(text: string): string {
  return (text || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

export function normalizeStreetName(street: string): string {
  const norm = normalizeText(street);
  if (!norm) return '';
  const tokens = norm.split(' ');
  return tokens
    .map((tok, idx) => {
      if (idx === 0 && tokens.length > 1 && DIRECTIONALS[tok]) return DIRECTIONALS[tok];
      if (idx === tokens.length - 1 && tokens.length > 1 && STREET_SUFFIXES[tok]) {
        return STREET_SUFFIXES[tok];
      }
      if (idx === tokens.length - 1 && tokens.length > 2 && DIRECTIONALS[tok]) {
        return DIRECTIONALS[tok];
      }
      if (idx === tokens.length - 2 && tokens.length > 2 && STREET_SUFFIXES[tok]) {
        return STREET_SUFFIXES[tok];
      }
      return tok;
    })
    .join(' ');
}

export function coreStreetToken(normStreet: string): string {
  if (!normStreet) return '';
  let tokens = normStreet.split(' ');
  if (tokens.length >= 2 && DIRECTIONALS[tokens[0]]) {
    tokens = tokens.slice(1);
  }
  return tokens.join('').replace(/[^a-z0-9]/g, '');
}

export function streetShardPrefix(
  normStreet: string,
  prefixLen = 2,
  subsharded: ReadonlySet<string> = new Set(),
  subshardLen = 3,
): string {
  const core = coreStreetToken(normStreet);
  if (!core) return '_';
  const base = core.slice(0, prefixLen);
  if (subsharded.has(base)) return core.slice(0, subshardLen);
  return base;
}

export function parseAddressQuery(raw: string): {
  houseNumber: string;
  streetNorm: string;
  streetCore: string;
  cityNorm: string;
  zip5: string;
  pureZip: boolean;
} {
  const trimmed = (raw || '').trim();
  const zipMatch = trimmed.match(ZIP5_RE);
  const zip5 = zipMatch ? zipMatch[1] : '';
  const withoutZip = zip5 ? trimmed.replace(ZIP5_RE, ' ').trim() : trimmed;

  if (zip5 && !withoutZip.replace(/[,.\s]+/g, '')) {
    return {
      houseNumber: '',
      streetNorm: '',
      streetCore: '',
      cityNorm: '',
      zip5,
      pureZip: true,
    };
  }

  const parts = withoutZip
    .split(',')
    .map((p) => p.trim())
    .filter(Boolean);
  let streetPart = parts[0] ?? withoutZip;
  const cityPart = parts.length >= 2 ? parts[1] : '';

  let houseNumber = '';
  const hm = streetPart.match(HOUSE_NUM_RE);
  if (hm) {
    houseNumber = hm[1].toLowerCase();
    streetPart = hm[2];
  }

  const streetNorm = normalizeStreetName(streetPart);
  return {
    houseNumber,
    streetNorm,
    streetCore: coreStreetToken(streetNorm),
    cityNorm: normalizeText(cityPart),
    zip5,
    pureZip: false,
  };
}

export function parseLatLonQuery(raw: string): { lat: number; lon: number } | null {
  const m = (raw || '').match(COORD_RE);
  if (!m) return null;
  const lat = Number(m[1]);
  const lon = Number(m[2]);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
  return { lat, lon };
}

function routingStreetPrefix2(query: string): string {
  const clean = query.toLowerCase().replace(/[^a-z0-9]+/g, '');
  if (clean.length >= 2) return clean.slice(0, 2);
  if (clean.length === 1) return `${clean}_`;
  return '__';
}

interface LoadedAddressArchive {
  source: GeocoderArchiveSource;
  baseUrl: string;
  manifest: AddressManifest;
  subshardedSet: Set<string>;
}

interface LoadedRoutingStreetArchive {
  source: GeocoderArchiveSource;
  baseUrl: string;
  shards: Record<string, number>;
}

export class OfflineDriveGeocoder {
  private addressArchives: LoadedAddressArchive[] = [];
  private routingStreetArchives: LoadedRoutingStreetArchive[] = [];
  private shardCache = new Map<string, unknown>();
  private externalSearchers: ExternalPlaceSearcher[] = [];

  addExternalSearcher(fn: ExternalPlaceSearcher): void {
    this.externalSearchers.push(fn);
  }

  clearExternalSearchers(): void {
    this.externalSearchers = [];
  }

  getArchiveCounts(): { addresses: number; routingStreets: number } {
    return {
      addresses: this.addressArchives.length,
      routingStreets: this.routingStreetArchives.length,
    };
  }

  async loadArchives(sources: ReadonlyArray<GeocoderArchiveSource>): Promise<void> {
    this.addressArchives = [];
    this.routingStreetArchives = [];
    this.shardCache.clear();

    await Promise.all(
      sources.map(async (src) => {
        const base = src.contentBase.endsWith('/') ? src.contentBase : `${src.contentBase}/`;
        if (src.kind === 'addresses') {
          try {
            const r = await fetch(`${base}addresses/manifest.json`);
            if (!r.ok) return;
            const manifest = (await r.json()) as AddressManifest;
            this.addressArchives.push({
              source: src,
              baseUrl: base,
              manifest,
              subshardedSet: new Set(manifest.subsharded_prefixes ?? []),
            });
          } catch {
            // ignore missing manifest
          }
        } else if (src.kind === 'routing') {
          try {
            const r = await fetch(`${base}routing-data/streets-index.json`);
            if (!r.ok) return;
            const idx = (await r.json()) as RoutingStreetsIndex;
            if (idx && idx.shards) {
              this.routingStreetArchives.push({
                source: src,
                baseUrl: base,
                shards: idx.shards,
              });
            }
          } catch {
            // optional streets index
          }
        }
      }),
    );
  }

  private async fetchJsonCached<T>(url: string): Promise<T | null> {
    if (this.shardCache.has(url)) {
      return this.shardCache.get(url) as T;
    }
    try {
      const r = await fetch(url);
      if (!r.ok) return null;
      const data = (await r.json()) as T;
      if (this.shardCache.size > 96) {
        const first = this.shardCache.keys().next().value;
        if (first !== undefined) this.shardCache.delete(first);
      }
      this.shardCache.set(url, data);
      return data;
    } catch {
      return null;
    }
  }

  async search(
    rawQuery: string,
    opts: { limit?: number; biasCenter?: [number, number] } = {},
  ): Promise<GeocodeResult[]> {
    const q = (rawQuery || '').trim();
    const limit = opts.limit ?? 10;
    if (q.length < 2) return [];

    // 1. Direct coordinates
    const parsedCoord = parseLatLonQuery(q);
    if (parsedCoord) {
      return [
        {
          id: `coord:${parsedCoord.lat.toFixed(5)},${parsedCoord.lon.toFixed(5)}`,
          label: `${parsedCoord.lat.toFixed(5)}, ${parsedCoord.lon.toFixed(5)}`,
          subtitle: 'GPS Coordinates',
          lat: parsedCoord.lat,
          lon: parsedCoord.lon,
          kind: 'coord',
          score: 1000,
          sourceId: 'direct',
        },
      ];
    }

    const parsed = parseAddressQuery(q);
    const results: GeocodeResult[] = [];

    // 2. Overture Maps Addresses ZIM shards
    const addrTasks = this.addressArchives.map(async (arch) => {
      const stateLabel = arch.manifest.state_abbr ?? arch.source.stateAbbr ?? '';
      if (parsed.pureZip && parsed.zip5) {
        const pc = await this.fetchJsonCached<PostcodeShardPayload>(
          `${arch.baseUrl}addresses/postcodes/${encodeURIComponent(parsed.zip5)}.json`,
        );
        if (pc && Number.isFinite(pc.lat) && Number.isFinite(pc.lon)) {
          const cityStr = pc.cities?.length ? `${pc.cities[0]}, ` : '';
          results.push({
            id: `zip:${arch.source.id}:${pc.postcode}`,
            label: `${cityStr}${stateLabel} ${pc.postcode}`.trim(),
            subtitle: `ZIP Code · ${pc.count ?? 0} addresses`,
            lat: pc.lat,
            lon: pc.lon,
            kind: 'postcode',
            score: 140,
            sourceId: arch.source.id,
          });
        }
        return;
      }

      if (!parsed.streetCore || parsed.streetCore.length < 2) return;
      const prefix = streetShardPrefix(
        parsed.streetNorm,
        arch.manifest.prefix_len ?? 2,
        arch.subshardedSet,
        arch.manifest.subshard_len ?? 3,
      );
      if (arch.manifest.shards && !(prefix in arch.manifest.shards)) return;

      const shard = await this.fetchJsonCached<AddressShardPayload>(
        `${arch.baseUrl}addresses/shards/${encodeURIComponent(prefix)}.json`,
      );
      if (!shard || !Array.isArray(shard.g)) return;

      let matchedInArchive = 0;
      for (const [streetDisp, cityDisp, zip5, entries] of shard.g) {
        const sNorm = normalizeStreetName(streetDisp);
        const sCore = coreStreetToken(sNorm);
        const streetExact = sNorm === parsed.streetNorm || sCore === parsed.streetCore;
        const streetPrefix = sCore.startsWith(parsed.streetCore) || sNorm.includes(parsed.streetNorm);
        if (!streetExact && !streetPrefix) continue;

        if (parsed.zip5 && zip5 && zip5 !== parsed.zip5) continue;
        const cNorm = normalizeText(cityDisp);
        if (parsed.cityNorm && cNorm && !cNorm.includes(parsed.cityNorm)) continue;

        let baseScore = streetExact ? 120 : 82;
        if (parsed.cityNorm && cNorm === parsed.cityNorm) baseScore += 20;
        if (parsed.zip5 && zip5 === parsed.zip5) baseScore += 25;

        for (const [num, unit, lat, lon] of entries) {
          let numScore = 0;
          if (parsed.houseNumber) {
            const nLow = (num || '').toLowerCase();
            if (nLow === parsed.houseNumber) numScore = 60;
            else if (nLow.startsWith(parsed.houseNumber)) numScore = 30;
            else continue;
          }
          const numStr = num ? `${num} ` : '';
          const unitStr = unit ? ` #${unit}` : '';
          const locParts = [cityDisp, stateLabel, zip5].filter(Boolean).join(' ');
          results.push({
            id: `addr:${arch.source.id}:${num}:${streetDisp}:${zip5}:${lat.toFixed(5)}`,
            label: `${numStr}${streetDisp}${unitStr}`.trim(),
            subtitle: locParts ? `${locParts} · Address` : 'Address',
            lat,
            lon,
            kind: 'address',
            score: baseScore + numScore,
            sourceId: arch.source.id,
          });
          matchedInArchive++;
          if (matchedInArchive >= 24) break;
        }
        if (matchedInArchive >= 24) break;
      }
    });

    // 3. SZCI Routing street & intersection shards
    const routeStreetTasks = this.routingStreetArchives.map(async (arch) => {
      const searchStr = parsed.streetNorm || normalizeText(q);
      if (searchStr.length < 2) return;
      const pfx = routingStreetPrefix2(searchStr);
      if (!(pfx in arch.shards)) return;

      const rows = await this.fetchJsonCached<RoutingStreetRow[]>(
        `${arch.baseUrl}routing-data/streets-shard-${encodeURIComponent(pfx)}.json`,
      );
      if (!Array.isArray(rows)) return;

      const qTokens = normalizeText(q).split(' ').filter(Boolean);
      let count = 0;
      for (const [label, latE7, lonE7, _minCls, isInter] of rows) {
        const lNorm = normalizeText(label);
        if (!qTokens.every((t) => lNorm.includes(t))) continue;
        const exact = lNorm === searchStr || lNorm.startsWith(searchStr);
        results.push({
          id: `rstr:${arch.source.id}:${label}:${latE7}`,
          label,
          subtitle: isInter ? `Intersection · ${arch.source.title}` : `Street · ${arch.source.title}`,
          lat: latE7 / 1e7,
          lon: lonE7 / 1e7,
          kind: isInter ? 'intersection' : 'street',
          score: (exact ? 92 : 68) + (isInter ? 6 : 0),
          sourceId: arch.source.id,
        });
        count++;
        if (count >= 16) break;
      }
    });

    // 4. External gazetteer / POI searchers
    const extTasks = this.externalSearchers.map(async (fn) => {
      try {
        const found = await fn(q, limit);
        if (Array.isArray(found)) results.push(...found);
      } catch {
        // ignore failing provider
      }
    });

    await Promise.all([...addrTasks, ...routeStreetTasks, ...extTasks]);

    // Apply distance tie-breaker relative to map center / user GPS
    if (opts.biasCenter) {
      const [bLon, bLat] = opts.biasCenter;
      for (const r of results) {
        r.distanceM = haversineMeters(bLat, bLon, r.lat, r.lon);
        // Gentle proximity boost (up to +18 pts within 10 km, fading smoothly)
        const km = r.distanceM / 1000;
        r.score += Math.max(0, 18 / (1 + km / 25));
      }
    }

    results.sort((a, b) => b.score - a.score);

    // Deduplicate near-identical labels/coords
    const deduped: GeocodeResult[] = [];
    const seen = new Set<string>();
    for (const r of results) {
      const k = `${r.label.toLowerCase()}|${r.lat.toFixed(3)},${r.lon.toFixed(3)}`;
      if (seen.has(k)) continue;
      seen.add(k);
      deduped.push(r);
      if (deduped.length >= limit) break;
    }
    return deduped;
  }
}
