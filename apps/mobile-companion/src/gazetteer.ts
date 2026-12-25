export type GazetteerCategory = 'state' | 'national_park' | 'usfs_district' | 'city' | 'town' | 'postcode';

export interface GazetteerEntry {
  id: string;
  name: string;
  category: GazetteerCategory;
  state: string;
  center: [number, number];
  bbox: [number, number, number, number];
  defaultZoom: number;
  recommendedPacks: string[];
  /** Optional primary 5-digit ZIP code or list of ZIP codes for direct offline lookup. */
  zip?: string;
  zips?: string[];
  /** Optional relative importance / address-count weight for search tie-breaking. */
  pop?: number;
}

export const US_STATE_ABBR_TO_NAME: Readonly<Record<string, string>> = {
  AL: 'Alabama', AK: 'Alaska', AZ: 'Arizona', AR: 'Arkansas', CA: 'California',
  CO: 'Colorado', CT: 'Connecticut', DE: 'Delaware', DC: 'District of Columbia', FL: 'Florida',
  GA: 'Georgia', HI: 'Hawaii', ID: 'Idaho', IL: 'Illinois', IN: 'Indiana',
  IA: 'Iowa', KS: 'Kansas', KY: 'Kentucky', LA: 'Louisiana', ME: 'Maine',
  MD: 'Maryland', MA: 'Massachusetts', MI: 'Michigan', MN: 'Minnesota', MS: 'Mississippi',
  MO: 'Missouri', MT: 'Montana', NE: 'Nebraska', NV: 'Nevada', NH: 'New Hampshire',
  NJ: 'New Jersey', NM: 'New Mexico', NY: 'New York', NC: 'North Carolina', ND: 'North Dakota',
  OH: 'Ohio', OK: 'Oklahoma', OR: 'Oregon', PA: 'Pennsylvania', RI: 'Rhode Island',
  SC: 'South Carolina', SD: 'South Dakota', TN: 'Tennessee', TX: 'Texas', UT: 'Utah',
  VT: 'Vermont', VA: 'Virginia', WA: 'Washington', WV: 'West Virginia', WI: 'Wisconsin',
  WY: 'Wyoming',
};

export const US_STATE_NAME_TO_ABBR: Readonly<Record<string, string>> = Object.fromEntries(
  Object.entries(US_STATE_ABBR_TO_NAME).map(([abbr, name]) => [name.toLowerCase(), abbr]),
);

/** Compact USPS 3-digit ZIP prefix ranges -> 2-letter US state abbreviation. */
const ZIP3_STATE_RANGES: ReadonlyArray<readonly [number, number, string]> = [
  [10, 27, 'MA'], [28, 29, 'RI'], [30, 38, 'NH'], [39, 49, 'ME'], [50, 59, 'VT'],
  [60, 69, 'CT'], [70, 89, 'NJ'], [100, 149, 'NY'], [150, 196, 'PA'], [197, 199, 'DE'],
  [200, 200, 'DC'], [201, 201, 'VA'], [202, 205, 'DC'], [206, 219, 'MD'], [220, 246, 'VA'],
  [247, 268, 'WV'], [270, 289, 'NC'], [290, 299, 'SC'], [300, 319, 'GA'], [320, 349, 'FL'],
  [350, 369, 'AL'], [370, 385, 'TN'], [386, 397, 'MS'], [398, 399, 'GA'], [400, 427, 'KY'],
  [430, 459, 'OH'], [460, 479, 'IN'], [480, 499, 'MI'], [500, 528, 'IA'], [530, 549, 'WI'],
  [550, 567, 'MN'], [570, 577, 'SD'], [580, 588, 'ND'], [590, 599, 'MT'], [600, 629, 'IL'],
  [630, 658, 'MO'], [660, 679, 'KS'], [680, 693, 'NE'], [700, 714, 'LA'], [716, 729, 'AR'],
  [730, 731, 'OK'], [733, 733, 'TX'], [734, 749, 'OK'], [750, 799, 'TX'], [800, 816, 'CO'],
  [820, 831, 'WY'], [832, 838, 'ID'], [840, 847, 'UT'], [850, 865, 'AZ'], [870, 884, 'NM'],
  [885, 885, 'TX'], [889, 898, 'NV'], [900, 961, 'CA'], [967, 968, 'HI'], [970, 979, 'OR'],
  [980, 994, 'WA'], [995, 999, 'AK'],
];

export function inferStateFromZip5(zip5: string): string | null {
  const clean = normalizeZip5(zip5);
  if (!clean) return null;
  const p3 = Number(clean.slice(0, 3));
  if (!Number.isFinite(p3)) return null;
  for (const [lo, hi, st] of ZIP3_STATE_RANGES) {
    if (p3 >= lo && p3 <= hi) return st;
  }
  return null;
}

/** Infer explicit US state abbreviations mentioned in a free-form query (state abbr, state name, or ZIP5). */
export function inferStatesFromQuery(query: string): string[] {
  const out: string[] = [];
  const push = (st: string | null | undefined): void => {
    const up = (st || '').trim().toUpperCase();
    if (up && up in US_STATE_ABBR_TO_NAME && !out.includes(up)) out.push(up);
  };

  const parsed = parseUsAddressQuery(query);
  if (parsed.state) push(parsed.state);
  if (parsed.postcode) push(inferStateFromZip5(parsed.postcode));

  const norm = normalizeAddressText(query);
  const tokens = norm.split(' ').filter(Boolean);
  // Check trailing 2-letter state abbr even on short city queries like "Moab UT" or "Zion, UT"
  if (tokens.length >= 2) {
    const last = tokens[tokens.length - 1].toUpperCase();
    if (last.length === 2 && last in US_STATE_ABBR_TO_NAME) {
      push(last);
    }
  }
  // Check explicit full state names (1-word and 2-word like "new mexico", "north carolina")
  for (let i = 0; i < tokens.length; i++) {
    const one = US_STATE_NAME_TO_ABBR[tokens[i]];
    if (one) push(one);
    if (i + 1 < tokens.length) {
      const two = US_STATE_NAME_TO_ABBR[`${tokens[i]} ${tokens[i + 1]}`];
      if (two) push(two);
    }
    if (i + 2 < tokens.length) {
      const three = US_STATE_NAME_TO_ABBR[`${tokens[i]} ${tokens[i + 1]} ${tokens[i + 2]}`];
      if (three) push(three);
    }
  }
  return out;
}

export interface UsGazetteerPayload {
  schema: string;
  generated_offline: boolean;
  entry_count: number;
  entries: GazetteerEntry[];
}

const EMBEDDED_FALLBACK_ENTRIES: GazetteerEntry[] = [
  {
    id: 'park-zion',
    name: 'Zion National Park',
    category: 'national_park',
    state: 'UT',
    center: [-113.0263, 37.2982],
    bbox: [-113.22, 37.14, -112.82, 37.50],
    defaultZoom: 11,
    recommendedPacks: ['nosignal_terrain_us-ut-zion'],
  },
  {
    id: 'park-bryce',
    name: 'Bryce Canyon National Park',
    category: 'national_park',
    state: 'UT',
    center: [-112.1871, 37.593],
    bbox: [-112.30, 37.43, -112.08, 37.70],
    defaultZoom: 11,
    recommendedPacks: ['nosignal_terrain_us-ut-bryce'],
  },
  {
    id: 'usfs-pisgah',
    name: 'Pisgah National Forest (USFS Pisgah Ranger District)',
    category: 'usfs_district',
    state: 'NC',
    center: [-82.785, 35.31],
    bbox: [-82.98, 35.14, -82.45, 35.56],
    defaultZoom: 11,
    recommendedPacks: ['nosignal_terrain_us-nc-pisgah'],
  },
  {
    id: 'park-yosemite',
    name: 'Yosemite National Park',
    category: 'national_park',
    state: 'CA',
    center: [-119.5383, 37.8651],
    bbox: [-119.89, 37.49, -119.19, 38.19],
    defaultZoom: 10,
    recommendedPacks: ['nosignal_terrain_us-ca-yosemite'],
  },
];

function hydrateGazetteerEntry(raw: Partial<GazetteerEntry>, idx: number): GazetteerEntry {
  const center: [number, number] =
    Array.isArray(raw.center) && raw.center.length >= 2
      ? [Number(raw.center[0]), Number(raw.center[1])]
      : [-98.5795, 39.8283];
  const [lon, lat] = center;
  const bbox: [number, number, number, number] =
    Array.isArray(raw.bbox) && raw.bbox.length === 4
      ? [Number(raw.bbox[0]), Number(raw.bbox[1]), Number(raw.bbox[2]), Number(raw.bbox[3])]
      : [lon - 0.08, lat - 0.06, lon + 0.08, lat + 0.06];
  return {
    id: raw.id || `gaz-${idx}`,
    name: String(raw.name ?? ''),
    category: raw.category ?? 'city',
    state: String(raw.state ?? ''),
    center,
    bbox,
    defaultZoom: typeof raw.defaultZoom === 'number' && Number.isFinite(raw.defaultZoom) ? raw.defaultZoom : 11,
    recommendedPacks: Array.isArray(raw.recommendedPacks) ? raw.recommendedPacks : [],
    zip: raw.zip,
    zips: raw.zips,
    pop: raw.pop,
  };
}

/**
 * Offline US Gazetteer search engine backed by bundled `./data/us_gazetteer.json`.
 */
export class UsGazetteerIndex {
  private entries: GazetteerEntry[] = [...EMBEDDED_FALLBACK_ENTRIES];
  private loaded = false;

  loadEntries(rawEntries: ReadonlyArray<Partial<GazetteerEntry>>): GazetteerEntry[] {
    if (Array.isArray(rawEntries) && rawEntries.length > 0) {
      this.entries = rawEntries.map((e, i) => hydrateGazetteerEntry(e, i));
      this.loaded = true;
    }
    return this.entries;
  }

  async load(url = './data/us_gazetteer.json'): Promise<GazetteerEntry[]> {
    try {
      const resp = await fetch(url);
      if (resp.ok) {
        const data = (await resp.json()) as UsGazetteerPayload;
        if (Array.isArray(data.entries) && data.entries.length > 0) {
          this.loadEntries(data.entries);
        }
      }
    } catch {
      // Retain embedded fallback if fetched outside web root
    }
    return this.entries;
  }

  isLoadedFromAsset(): boolean {
    return this.loaded;
  }

  getAll(): GazetteerEntry[] {
    return this.entries;
  }

  search(query: string, limit = 12): GazetteerEntry[] {
    const qNorm = normalizeAddressText(query);
    if (!qNorm) {
      return this.entries.slice(0, limit);
    }
    const qTokens = qNorm.split(' ').filter(Boolean);
    const qZip5 = /^\d{5}$/.test(qNorm) ? qNorm : '';
    const scored: Array<{ score: number; entry: GazetteerEntry }> = [];

    for (const entry of this.entries) {
      const nameNorm = normalizeAddressText(entry.name);
      const stateUp = (entry.state || '').trim().toUpperCase();
      const stateNorm = stateUp.toLowerCase();
      const stateFullNorm = normalizeAddressText(US_STATE_ABBR_TO_NAME[stateUp] ?? '');
      const catNorm = normalizeAddressText(entry.category.replace(/_/g, ' '));
      const zipList: string[] = [];
      if (entry.zip) zipList.push(entry.zip);
      if (Array.isArray(entry.zips)) {
        for (const z of entry.zips) {
          if (z) zipList.push(z);
        }
      }

      // Direct 5-digit ZIP lookup when entry carries ZIP metadata
      if (qZip5 && zipList.length > 0 && zipList.includes(qZip5)) {
        const popBoost = typeof entry.pop === 'number' ? Math.min(8, Math.log10(Math.max(1, entry.pop))) : 0;
        scored.push({ score: 125 + popBoost, entry });
        continue;
      }

      const combined = `${nameNorm} ${stateNorm} ${stateFullNorm} ${zipList.join(' ')} ${catNorm}`.trim();
      const nameTokens = nameNorm.split(' ').filter(Boolean);
      const allWords = combined.split(' ').filter(Boolean);

      // Every query token must match either a word prefix, exact state/zip, or substring in name
      let allMatched = true;
      let prefixHits = 0;
      let exactWordHits = 0;
      let nameHits = 0;
      for (const tok of qTokens) {
        let tokMatched = false;
        let tokExact = false;
        let tokPrefix = false;
        if (tok === stateNorm || (stateFullNorm && stateFullNorm.split(' ').includes(tok)) || zipList.includes(tok)) {
          tokMatched = true;
          tokExact = true;
        }
        if (nameTokens.includes(tok)) {
          tokMatched = true;
          tokExact = true;
          nameHits++;
        } else if (nameTokens.some((w) => w.startsWith(tok))) {
          tokMatched = true;
          tokPrefix = true;
          nameHits++;
        } else if (nameNorm.includes(tok)) {
          tokMatched = true;
          nameHits++;
        } else if (!tokMatched && allWords.some((w) => w.startsWith(tok))) {
          tokMatched = true;
          tokPrefix = true;
        } else if (!tokMatched && combined.includes(tok)) {
          tokMatched = true;
        }
        if (!tokMatched) {
          allMatched = false;
          break;
        }
        if (tokExact) exactWordHits++;
        else if (tokPrefix) prefixHits++;
      }

      if (!allMatched) continue;

      let score = 0;
      const nameWithState = stateNorm ? `${nameNorm} ${stateNorm}` : nameNorm;
      const nameWithFullState = stateFullNorm ? `${nameNorm} ${stateFullNorm}` : nameNorm;
      if (qNorm === nameNorm || qNorm === nameWithState || qNorm === nameWithFullState) {
        score = 140;
      } else if (qNorm === stateNorm && entry.category === 'state') {
        score = 135;
      } else if (nameNorm.startsWith(qNorm)) {
        score = 105;
      } else if (exactWordHits === qTokens.length && nameHits > 0) {
        score = 96;
      } else if (exactWordHits + prefixHits === qTokens.length && nameHits > 0) {
        score = 86;
      } else if (nameHits > 0) {
        score = 64;
      } else {
        score = 38;
      }

      if (entry.category === 'national_park' || entry.category === 'usfs_district') {
        score += 8;
      } else if (entry.category === 'state' && qTokens.length > 1) {
        score -= 6;
      }
      if (typeof entry.pop === 'number' && entry.pop > 0) {
        score += Math.min(9, Math.log10(entry.pop + 1) * 1.5);
      }
      scored.push({ score, entry });
    }

    scored.sort(
      (a, b) =>
        b.score - a.score ||
        (b.entry.pop ?? 0) - (a.entry.pop ?? 0) ||
        a.entry.name.localeCompare(b.entry.name),
    );
    return scored.slice(0, limit).map((s) => s.entry);
  }

  /** Infer the most likely US state abbreviation for a `[lon, lat]` map coordinate. */
  findNearestStateForCoord(lon: number, lat: number): string | null {
    if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
    // Reject coordinates far outside US territory bounds
    if (lat < 17 || lat > 73 || lon < -180 || lon > -64) return null;

    let bestContained: { abbr: string; area: number } | null = null;
    let bestNearest: { abbr: string; distSq: number } | null = null;

    for (const entry of this.entries) {
      const abbr = (entry.state || '').trim().toUpperCase();
      if (!abbr || !(abbr in US_STATE_ABBR_TO_NAME)) continue;
      if (entry.category === 'state' && Array.isArray(entry.bbox) && entry.bbox.length === 4) {
        const [minLon, minLat, maxLon, maxLat] = entry.bbox;
        if (lon >= minLon && lon <= maxLon && lat >= minLat && lat <= maxLat) {
          const area = Math.max(0.01, (maxLon - minLon) * (maxLat - minLat));
          if (!bestContained || area < bestContained.area) {
            bestContained = { abbr, area };
          }
        }
      }
      const [cLon, cLat] = entry.center;
      const dLon = (cLon - lon) * Math.cos((lat * Math.PI) / 180);
      const dLat = cLat - lat;
      const distSq = dLon * dLon + dLat * dLat;
      if (!bestNearest || distSq < bestNearest.distSq) {
        bestNearest = { abbr, distSq };
      }
    }
    if (bestContained) return bestContained.abbr;
    return bestNearest && bestNearest.distSq < 100 ? bestNearest.abbr : null;
  }
}

// ---------------------------------------------------------------------------
// Offline Overture Maps Addresses ZIM Lookup (`CDLA-Permissive-2.0`)
// ---------------------------------------------------------------------------

export interface MountedAddressArchive {
  archiveId: string;
  /** Optional explicit archive root (e.g. `http://127.0.0.1:8090/content/<id>/`). */
  contentBase?: string;
  filename?: string;
  title?: string;
  region?: string;
  stateAbbr?: string;
  layerKind?: string;
  project?: string;
  tiers?: string[];
}

export interface OvertureAddressManifest {
  schema?: string;
  region?: string;
  state?: string;
  state_abbr?: string;
  license?: string;
  attribution?: string;
  overture_release?: string;
  address_count?: number;
  shard_count?: number;
  postcode_count?: number;
  prefix_len?: number;
  subshard_len?: number;
  subsharded_prefixes?: string[];
  shards?: Record<string, number>;
  built_at?: string;
}

export interface OvertureAddressShard {
  p: string;
  /** Each group: [streetDisplay, cityDisplay, zip5, Array<[houseNumber, unit, lat, lon]>] */
  g: Array<[string, string, string, Array<[string, string, number, number]>]>;
}

export interface OverturePostcodeShard {
  postcode: string;
  cities?: string[];
  count?: number;
  lat: number;
  lon: number;
  prefixes?: string[];
}

export interface ParsedUsAddressQuery {
  number: string;
  streetNorm: string;
  streetCore: string;
  cityNorm: string;
  state: string;
  postcode: string;
  purePostcode: boolean;
}

export interface AddressSearchResult {
  archiveId: string;
  number: string;
  unit: string;
  street: string;
  city: string;
  state: string;
  postcode: string;
  lat: number;
  lon: number;
  formatted: string;
  score: number;
  kind: 'address' | 'postcode';
  license: string;
}

export interface PostcodeLookupResult {
  archiveId: string;
  postcode: string;
  cities: string[];
  primaryCity: string;
  state: string;
  count: number;
  lat: number;
  lon: number;
  prefixes: string[];
  formatted: string;
  license: string;
}

export interface AddressArchiveQueryOptions {
  /** Base origin prepended to `/content/<archiveId>/` when `archive.contentBase` is omitted. */
  baseUrl?: string;
  limit?: number;
  fetchImpl?: typeof fetch;
  /** Optional shared JSON cache map across repeated lookups (< 5 ms warm reads). */
  cache?: Map<string, unknown>;
}

const DEFAULT_ADDRESSES_LICENSE = 'CDLA-Permissive-2.0';

const ADDRESS_DIRECTIONALS: Readonly<Record<string, string>> = {
  north: 'n',
  south: 's',
  east: 'e',
  west: 'w',
  northeast: 'ne',
  northwest: 'nw',
  southeast: 'se',
  southwest: 'sw',
  n: 'n',
  s: 's',
  e: 'e',
  w: 'w',
  ne: 'ne',
  nw: 'nw',
  se: 'se',
  sw: 'sw',
};

const ADDRESS_STREET_SUFFIXES: Readonly<Record<string, string>> = {
  street: 'st',
  str: 'st',
  st: 'st',
  avenue: 'ave',
  av: 'ave',
  ave: 'ave',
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

const US_STATE_ABBRS = new Set([
  'al', 'ak', 'az', 'ar', 'ca', 'co', 'ct', 'de', 'dc', 'fl',
  'ga', 'hi', 'id', 'il', 'in', 'ia', 'ks', 'ky', 'la', 'me',
  'md', 'ma', 'mi', 'mn', 'ms', 'mo', 'mt', 'ne', 'nv', 'nh',
  'nj', 'nm', 'ny', 'nc', 'nd', 'oh', 'ok', 'or', 'pa', 'ri',
  'sc', 'sd', 'tn', 'tx', 'ut', 'vt', 'va', 'wa', 'wv', 'wi',
  'wy',
]);

const ZIP5_RE = /\b(\d{5})(?:-\d{4})?\b/;
const HOUSE_NUM_RE = /^(\d+[a-z0-9/-]*)\s+(.+)$/i;

export function normalizeAddressText(text: string): string {
  return (text || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

export function normalizeAddressStreetName(street: string): string {
  const norm = normalizeAddressText(street);
  if (!norm) return '';
  const tokens = norm.split(' ');
  return tokens
    .map((tok, idx) => {
      if (idx === 0 && tokens.length > 1 && ADDRESS_DIRECTIONALS[tok]) return ADDRESS_DIRECTIONALS[tok];
      if (idx === tokens.length - 1 && tokens.length > 1 && ADDRESS_STREET_SUFFIXES[tok]) {
        return ADDRESS_STREET_SUFFIXES[tok];
      }
      if (idx === tokens.length - 1 && tokens.length > 2 && ADDRESS_DIRECTIONALS[tok]) {
        return ADDRESS_DIRECTIONALS[tok];
      }
      if (idx === tokens.length - 2 && tokens.length > 2 && ADDRESS_STREET_SUFFIXES[tok]) {
        return ADDRESS_STREET_SUFFIXES[tok];
      }
      return tok;
    })
    .join(' ');
}

export function coreAddressStreetToken(normStreet: string): string {
  if (!normStreet) return '';
  let tokens = normStreet.split(' ');
  if (tokens.length >= 2 && ADDRESS_DIRECTIONALS[tokens[0]]) {
    tokens = tokens.slice(1);
  }
  return tokens.join('').replace(/[^a-z0-9]/g, '');
}

export function resolveAddressShardPrefix(
  normStreet: string,
  manifest?: Pick<OvertureAddressManifest, 'prefix_len' | 'subshard_len' | 'subsharded_prefixes'>,
): string {
  const core = coreAddressStreetToken(normStreet);
  if (!core) return '_';
  const prefixLen = manifest?.prefix_len && manifest.prefix_len > 0 ? manifest.prefix_len : 2;
  const subshardLen = manifest?.subshard_len && manifest.subshard_len > prefixLen ? manifest.subshard_len : 3;
  const base = core.slice(0, prefixLen);
  const subsharded = manifest?.subsharded_prefixes;
  if (Array.isArray(subsharded) && subsharded.includes(base)) {
    return core.slice(0, subshardLen);
  }
  return base;
}

export function normalizeZip5(raw: string): string {
  const trimmed = (raw || '').trim();
  const match = trimmed.match(ZIP5_RE);
  if (match) return match[1];
  const digits = trimmed.replace(/\D+/g, '');
  return digits.length === 5 ? digits : '';
}

export function parseUsAddressQuery(query: string): ParsedUsAddressQuery {
  let raw = (query || '').trim();
  let postcode = '';
  const zipMatch = raw.match(ZIP5_RE);
  if (zipMatch) {
    postcode = zipMatch[1];
    raw = raw.replace(ZIP5_RE, ' ').trim();
  }

  if (postcode && !raw.replace(/[,.\s]+/g, '')) {
    return {
      number: '',
      streetNorm: '',
      streetCore: '',
      cityNorm: '',
      state: '',
      postcode,
      purePostcode: true,
    };
  }

  const parts = raw
    .split(',')
    .map((p) => p.trim())
    .filter(Boolean);
  let streetPart = parts[0] ?? raw;
  let city = '';
  let state = '';

  if (parts.length >= 2) {
    const restTokens = normalizeAddressText(parts.slice(1).join(' ')).split(' ').filter(Boolean);
    if (restTokens.length > 0 && US_STATE_ABBRS.has(restTokens[restTokens.length - 1])) {
      state = restTokens.pop()!.toUpperCase();
    }
    city = restTokens.join(' ');
  } else {
    const toks = normalizeAddressText(streetPart).split(' ').filter(Boolean);
    if (toks.length >= 4 && US_STATE_ABBRS.has(toks[toks.length - 1])) {
      state = toks.pop()!.toUpperCase();
      let suffixIdx = -1;
      for (let i = 1; i < toks.length; i++) {
        if (ADDRESS_STREET_SUFFIXES[toks[i]]) suffixIdx = i;
      }
      if (suffixIdx >= 1 && suffixIdx < toks.length - 1) {
        city = toks.slice(suffixIdx + 1).join(' ');
        streetPart = toks.slice(0, suffixIdx + 1).join(' ');
      }
    }
  }

  let houseNumber = '';
  const numMatch = streetPart.trim().match(HOUSE_NUM_RE);
  if (numMatch) {
    houseNumber = numMatch[1].trim();
    streetPart = numMatch[2].trim();
  }

  const streetNorm = normalizeAddressStreetName(streetPart);
  return {
    number: houseNumber,
    streetNorm,
    streetCore: coreAddressStreetToken(streetNorm),
    cityNorm: normalizeAddressText(city),
    state,
    postcode,
    purePostcode: false,
  };
}

function isCandidateAddressArchive(arch: MountedAddressArchive): boolean {
  const hasHint = Boolean(
    arch.layerKind || arch.project || arch.filename || (Array.isArray(arch.tiers) && arch.tiers.length > 0),
  );
  if (!hasHint) return true;
  const lk = String(arch.layerKind ?? '').trim().toLowerCase();
  const proj = String(arch.project ?? '').trim().toLowerCase();
  if (lk === 'addresses' || lk === 'address' || proj === 'addresses' || proj === 'address') return true;
  if (Array.isArray(arch.tiers) && (arch.tiers.includes('addresses') || arch.tiers.includes('address'))) {
    return true;
  }
  const lower = String(arch.filename ?? '').toLowerCase();
  return /^(?:nosignal_addresses_|addresses_)/.test(lower) || lower.includes('_addresses_');
}

function buildArchiveContentBase(arch: MountedAddressArchive, baseUrl = ''): string {
  if (arch.contentBase) {
    return arch.contentBase.endsWith('/') ? arch.contentBase : `${arch.contentBase}/`;
  }
  const cleanOrigin = baseUrl.replace(/\/+$/, '');
  return `${cleanOrigin}/content/${encodeURIComponent(arch.archiveId)}/`;
}

async function fetchJsonOptional<T>(
  url: string,
  fetchImpl: typeof fetch,
  cache?: Map<string, unknown>,
): Promise<T | null> {
  if (cache?.has(url)) {
    return cache.get(url) as T | null;
  }
  try {
    const resp = await fetchImpl(url, { headers: { Accept: 'application/json' } });
    if (!resp.ok) {
      cache?.set(url, null);
      return null;
    }
    const data = (await resp.json()) as T;
    if (cache) {
      if (cache.size > 128) {
        const firstKey = cache.keys().next().value;
        if (firstKey !== undefined) cache.delete(firstKey);
      }
      cache.set(url, data);
    }
    return data;
  } catch {
    return null;
  }
}

function compareHouseNumbers(a: string, b: string): number {
  const na = /^(\d+)/.exec(a);
  const nb = /^(\d+)/.exec(b);
  const ia = na ? Number(na[1]) : 0;
  const ib = nb ? Number(nb[1]) : 0;
  if (ia !== ib) return ia - ib;
  return a.localeCompare(b);
}

/**
 * Look up a 5-digit US ZIP code across mounted Overture Maps `addresses` ZIM archives
 * via `/content/<id>/addresses/manifest.json` and `/content/<id>/addresses/postcodes/{zip5}.json`.
 */
export async function lookupPostcodeInArchives(
  postcode: string,
  archives: readonly MountedAddressArchive[],
  options: AddressArchiveQueryOptions = {},
): Promise<PostcodeLookupResult[]> {
  const zip5 = normalizeZip5(postcode);
  if (!zip5 || !Array.isArray(archives) || archives.length === 0) return [];

  const fetchImpl = options.fetchImpl ?? fetch;
  const baseUrl = options.baseUrl ?? '';
  const limit = options.limit ?? 10;
  const candidates = archives.filter(isCandidateAddressArchive);

  const hits = await Promise.all(
    candidates.map(async (arch): Promise<PostcodeLookupResult | null> => {
      const root = buildArchiveContentBase(arch, baseUrl);
      const [manifest, pc] = await Promise.all([
        fetchJsonOptional<OvertureAddressManifest>(`${root}addresses/manifest.json`, fetchImpl, options.cache),
        fetchJsonOptional<OverturePostcodeShard>(
          `${root}addresses/postcodes/${encodeURIComponent(zip5)}.json`,
          fetchImpl,
          options.cache,
        ),
      ]);
      if (!pc || !Number.isFinite(pc.lat) || !Number.isFinite(pc.lon)) return null;
      const cities = Array.isArray(pc.cities) ? pc.cities.filter((c) => typeof c === 'string' && c.trim().length > 0) : [];
      const primaryCity = cities[0] ?? '';
      const state = String(manifest?.state_abbr ?? arch.stateAbbr ?? '').toUpperCase();
      const tail = [state, zip5].filter(Boolean).join(' ');
      const formatted = primaryCity ? `${primaryCity}, ${tail}`.trim() : tail;
      return {
        archiveId: arch.archiveId,
        postcode: pc.postcode || zip5,
        cities,
        primaryCity,
        state,
        count: typeof pc.count === 'number' && Number.isFinite(pc.count) ? pc.count : 0,
        lat: pc.lat,
        lon: pc.lon,
        prefixes: Array.isArray(pc.prefixes) ? pc.prefixes : [],
        formatted,
        license: manifest?.license ?? DEFAULT_ADDRESSES_LICENSE,
      };
    }),
  );

  return hits
    .filter((h): h is PostcodeLookupResult => h !== null)
    .sort((a, b) => b.count - a.count || a.archiveId.localeCompare(b.archiveId))
    .slice(0, limit);
}

/**
 * Shared pure Overture Maps address shard scorer used by both offline loopback
 * archives (`searchAddressArchives`) and on-demand HTTPS Range ZIM lookups.
 */
export function scoreOvertureAddressShard(
  shard: OvertureAddressShard,
  parsed: ParsedUsAddressQuery,
  meta: { archiveId: string; stateAbbr: string; license?: string },
): AddressSearchResult[] {
  if (!shard || !Array.isArray(shard.g) || !parsed.streetNorm) return [];
  const qNumLower = parsed.number.toLowerCase();
  const stateAbbr = meta.stateAbbr.toUpperCase();
  const license = meta.license ?? DEFAULT_ADDRESSES_LICENSE;
  const matches: AddressSearchResult[] = [];

  for (const group of shard.g) {
    if (!Array.isArray(group) || group.length < 4) continue;
    const [streetDisp, cityDisp, zip5, entries] = group;
    const stNorm = normalizeAddressStreetName(streetDisp);
    const stCore = coreAddressStreetToken(stNorm);

    let stScore = 0;
    if (stNorm === parsed.streetNorm) {
      stScore = 1.0;
    } else if (parsed.streetCore && stCore === parsed.streetCore) {
      stScore = 0.92;
    } else if (stNorm.startsWith(parsed.streetNorm) || stNorm.includes(parsed.streetNorm)) {
      stScore = 0.78;
    } else if (parsed.streetCore && stCore.startsWith(parsed.streetCore)) {
      stScore = 0.70;
    } else {
      continue;
    }

    const cityNorm = normalizeAddressText(cityDisp);
    if (parsed.cityNorm) {
      if (cityNorm === parsed.cityNorm) stScore += 0.35;
      else if (cityNorm.startsWith(parsed.cityNorm)) stScore += 0.18;
      else stScore -= 0.25;
    }

    if (parsed.postcode) {
      stScore += zip5 === parsed.postcode ? 0.40 : -0.25;
    }

    if (!Array.isArray(entries)) continue;
    for (const entry of entries) {
      if (!Array.isArray(entry) || entry.length < 4) continue;
      const [numRaw, unitRaw, lat, lon] = entry;
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;

      const numStr = String(numRaw ?? '');
      const unitStr = String(unitRaw ?? '');
      const numLower = numStr.toLowerCase();

      let numBonus = 0;
      if (qNumLower) {
        if (numLower === qNumLower) numBonus = 0.50;
        else if (numLower.startsWith(qNumLower)) numBonus = 0.20;
        else continue;
      }

      const score = Math.round((stScore + numBonus) * 10_000) / 10_000;
      const addrLineBase = `${numStr} ${streetDisp}`.trim();
      const addrLine = unitStr ? `${addrLineBase} #${unitStr}` : addrLineBase;
      const stateZip = [stateAbbr, zip5].filter(Boolean).join(' ');
      const tail = [cityDisp, stateZip].filter(Boolean).join(', ');
      const formatted = tail ? `${addrLine}, ${tail}` : addrLine;

      matches.push({
        archiveId: meta.archiveId,
        number: numStr,
        unit: unitStr,
        street: streetDisp,
        city: cityDisp,
        state: stateAbbr,
        postcode: zip5,
        lat,
        lon,
        formatted,
        score,
        kind: 'address',
        license,
      });
    }
  }

  matches.sort(
    (a, b) =>
      b.score - a.score ||
      compareHouseNumbers(a.number, b.number) ||
      a.formatted.localeCompare(b.formatted),
  );
  return matches;
}

/**
 * Search mounted Overture Maps `addresses` ZIM archives offline via:
 *   - `/content/<id>/addresses/manifest.json`
 *   - `/content/<id>/addresses/shards/{prefix}.json` (supports both 2-char and adaptive 3-char subshards)
 *   - `/content/<id>/addresses/postcodes/{zip5}.json` (for pure ZIP5 queries)
 */
export async function searchAddressArchives(
  query: string,
  archives: readonly MountedAddressArchive[],
  options: AddressArchiveQueryOptions = {},
): Promise<AddressSearchResult[]> {
  const trimmed = (query || '').trim();
  if (!trimmed || !Array.isArray(archives) || archives.length === 0) return [];

  const fetchImpl = options.fetchImpl ?? fetch;
  const baseUrl = options.baseUrl ?? '';
  const limit = options.limit ?? 10;
  const parsed = parseUsAddressQuery(trimmed);

  if (parsed.purePostcode && parsed.postcode) {
    const zipHits = await lookupPostcodeInArchives(parsed.postcode, archives, {
      ...options,
      limit,
    });
    return zipHits.map((z) => ({
      archiveId: z.archiveId,
      number: '',
      unit: '',
      street: '',
      city: z.primaryCity,
      state: z.state,
      postcode: z.postcode,
      lat: z.lat,
      lon: z.lon,
      formatted: z.formatted,
      score: 1.0,
      kind: 'postcode',
      license: z.license,
    }));
  }

  if (!parsed.streetNorm) return [];

  const candidates = archives.filter(isCandidateAddressArchive);
  const allMatches: AddressSearchResult[] = [];

  await Promise.all(
    candidates.map(async (arch) => {
      const root = buildArchiveContentBase(arch, baseUrl);
      const manifest = await fetchJsonOptional<OvertureAddressManifest>(
        `${root}addresses/manifest.json`,
        fetchImpl,
        options.cache,
      );
      if (!manifest) return;

      const stateAbbr = String(manifest.state_abbr ?? arch.stateAbbr ?? '').toUpperCase();
      if (parsed.state && stateAbbr && parsed.state !== stateAbbr) return;

      const prefix = resolveAddressShardPrefix(parsed.streetNorm, manifest);
      if (manifest.shards && !(prefix in manifest.shards)) return;

      const shard = await fetchJsonOptional<OvertureAddressShard>(
        `${root}addresses/shards/${encodeURIComponent(prefix)}.json`,
        fetchImpl,
        options.cache,
      );
      if (!shard || !Array.isArray(shard.g)) return;

      const scored = scoreOvertureAddressShard(shard, parsed, {
        archiveId: arch.archiveId,
        stateAbbr,
        license: manifest.license ?? DEFAULT_ADDRESSES_LICENSE,
      });
      allMatches.push(...scored);
    }),
  );

  allMatches.sort(
    (a, b) =>
      b.score - a.score ||
      compareHouseNumbers(a.number, b.number) ||
      a.formatted.localeCompare(b.formatted),
  );

  const deduped: AddressSearchResult[] = [];
  const seen = new Set<string>();
  for (const item of allMatches) {
    const key = `${item.formatted.toLowerCase()}|${item.lat.toFixed(5)},${item.lon.toFixed(5)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    deduped.push(item);
    if (deduped.length >= limit) break;
  }

  return deduped;
}
