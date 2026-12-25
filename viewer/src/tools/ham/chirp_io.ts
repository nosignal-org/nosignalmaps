/**
 * Client-side BYO CHIRP CSV, Personal RepeaterBook CSV & RadioID `user.csv`
 * local-only IndexedDB importer/store, plus CHIRP CSV & tactical KML/GPX/GeoJSON/ATAK `.zip` exporters.
 *
 * All imported data is tagged `source: "local_byo"` and never leaves the device.
 */

import { packZipStored } from '../zip_lite';
import type { HamStationRecord } from './rf_physics';

export interface ByoChirpChannel {
  id: string;
  channelNo: number;
  name: string;
  freqMhz: number;
  duplex: string;
  offsetMhz: number;
  toneMode: string;
  rToneFreq: number;
  cToneFreq: number;
  dtcsCode: string;
  dtcsPolarity: string;
  mode: string;
  tStep: number;
  skip: string;
  comment: string;
  urcall: string;
  rpt1call: string;
  rpt2call: string;
  dvcode: string;
  lat: number | null;
  lon: number | null;
  source: 'local_byo';
  importedAt: string;
}

export interface ByoDmrUser {
  radioId: number;
  callsign: string;
  firstName: string;
  lastName: string;
  city: string;
  state: string;
  country: string;
  source: 'local_byo';
  importedAt: string;
}

export const CHIRP_HEADERS = [
  'Location',
  'Name',
  'Frequency',
  'Duplex',
  'Offset',
  'Tone',
  'rToneFreq',
  'cToneFreq',
  'DtcsCode',
  'DtcsPolarity',
  'Mode',
  'TStep',
  'Skip',
  'Comment',
  'URCALL',
  'RPT1CALL',
  'RPT2CALL',
  'DVCODE',
] as const;

function parseCsvRows(raw: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cur = '';
  let inQuotes = false;
  const text = raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"' && text[i + 1] === '"') {
        cur += '"';
        i++;
      } else if (ch === '"') {
        inQuotes = false;
      } else {
        cur += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      row.push(cur);
      cur = '';
    } else if (ch === '\n') {
      row.push(cur);
      if (row.some((c) => c.trim() !== '')) rows.push(row);
      row = [];
      cur = '';
    } else {
      cur += ch;
    }
  }
  if (cur.length > 0 || row.length > 0) {
    row.push(cur);
    if (row.some((c) => c.trim() !== '')) rows.push(row);
  }
  return rows;
}

function csvCell(v: string | number | null | undefined): string {
  const s = v === null || v === undefined ? '' : String(v);
  if (/[",\n\r]/.test(s)) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

export function parseChirpCsv(rawCsv: string): ByoChirpChannel[] {
  const rows = parseCsvRows(rawCsv);
  if (rows.length < 2) return [];
  const headers = rows[0].map((h) => h.trim().toLowerCase());
  const col = (names: readonly string[]) => {
    for (const n of names) {
      const idx = headers.indexOf(n);
      if (idx >= 0) return idx;
    }
    return -1;
  };

  const iLoc = col(['location', 'channel', '#']);
  const iName = col(['name', 'callsign', 'alpha']);
  const iFreq = col(['frequency', 'freq', 'rx frequency', 'rx_freq']);
  const iDup = col(['duplex']);
  const iOff = col(['offset']);
  const iTone = col(['tone', 'tone mode']);
  const iRtone = col(['rtonefreq', 'tone freq', 'ctcss']);
  const iCtone = col(['ctonefreq']);
  const iDtcs = col(['dtcscode']);
  const iDtcsPol = col(['dtcspolarity']);
  const iMode = col(['mode']);
  const iStep = col(['tstep']);
  const iSkip = col(['skip']);
  const iComment = col(['comment', 'notes']);
  const iUr = col(['urcall']);
  const iR1 = col(['rpt1call']);
  const iR2 = col(['rpt2call']);
  const iDv = col(['dvcode']);
  const iLat = col(['latitude', 'lat']);
  const iLon = col(['longitude', 'lon', 'lng']);

  const nowIso = new Date().toISOString();
  const out: ByoChirpChannel[] = [];

  for (let r = 1; r < rows.length; r++) {
    const cells = rows[r];
    const get = (idx: number) => (idx >= 0 && idx < cells.length ? cells[idx].trim() : '');
    const freqMhz = parseFloat(get(iFreq));
    if (!Number.isFinite(freqMhz) || freqMhz <= 0) continue;

    const chanNo = parseInt(get(iLoc), 10);
    const name = get(iName) || `CH-${Number.isFinite(chanNo) ? chanNo : r}`;
    const latRaw = parseFloat(get(iLat));
    const lonRaw = parseFloat(get(iLon));
    const lat = Number.isFinite(latRaw) && latRaw >= -90 && latRaw <= 90 ? latRaw : null;
    const lon = Number.isFinite(lonRaw) && lonRaw >= -180 && lonRaw <= 180 ? lonRaw : null;

    const duplex = get(iDup);
    const rawOffset = parseFloat(get(iOff));
    let signedOffset = Number.isFinite(rawOffset) ? rawOffset : 0;
    if (duplex === '-' && signedOffset > 0) signedOffset = -signedOffset;

    out.push({
      id: `byo:chirp:${Number.isFinite(chanNo) ? chanNo : r}:${name}:${freqMhz.toFixed(4)}`,
      channelNo: Number.isFinite(chanNo) ? chanNo : r,
      name,
      freqMhz,
      duplex,
      offsetMhz: Number.isFinite(rawOffset) ? Math.abs(rawOffset) : 0,
      toneMode: get(iTone),
      rToneFreq: parseFloat(get(iRtone)) || 88.5,
      cToneFreq: parseFloat(get(iCtone)) || 88.5,
      dtcsCode: get(iDtcs) || '023',
      dtcsPolarity: get(iDtcsPol) || 'NN',
      mode: get(iMode) || 'FM',
      tStep: parseFloat(get(iStep)) || 5.0,
      skip: get(iSkip),
      comment: get(iComment),
      urcall: get(iUr),
      rpt1call: get(iR1),
      rpt2call: get(iR2),
      dvcode: get(iDv),
      lat,
      lon,
      source: 'local_byo',
      importedAt: nowIso,
    });
  }
  return out;
}

export function parseRadioIdUserCsv(rawCsv: string): ByoDmrUser[] {
  const rows = parseCsvRows(rawCsv);
  if (rows.length < 2) return [];
  const headers = rows[0].map((h) => h.trim().toUpperCase());
  const iId = headers.indexOf('RADIO_ID');
  const iCall = headers.indexOf('CALLSIGN');
  if (iId < 0 || iCall < 0) return [];
  const iFirst = headers.indexOf('FIRST_NAME');
  const iLast = headers.indexOf('LAST_NAME');
  const iCity = headers.indexOf('CITY');
  const iState = headers.indexOf('STATE');
  const iCountry = headers.indexOf('COUNTRY');

  const nowIso = new Date().toISOString();
  const out: ByoDmrUser[] = [];
  for (let r = 1; r < rows.length; r++) {
    const cells = rows[r];
    const get = (idx: number) => (idx >= 0 && idx < cells.length ? cells[idx].trim() : '');
    const radioId = parseInt(get(iId), 10);
    const callsign = get(iCall).toUpperCase();
    if (!Number.isFinite(radioId) || !callsign) continue;
    out.push({
      radioId,
      callsign,
      firstName: get(iFirst),
      lastName: get(iLast),
      city: get(iCity),
      state: get(iState),
      country: get(iCountry),
      source: 'local_byo',
      importedAt: nowIso,
    });
  }
  return out;
}

export function exportChirpCsv(channels: readonly (Partial<Omit<ByoChirpChannel, 'source'>> & Partial<HamStationRecord>)[]): string {
  const lines: string[] = [CHIRP_HEADERS.join(',')];
  channels.forEach((ch, idx) => {
    const loc = ch.channelNo ?? idx + 1;
    const name = (ch.callsign || ch.name || `CH${loc}`).slice(0, 16);
    const freq = (ch.freqMhz ?? 146.52).toFixed(6);
    const signedOff = ch.offsetMhz ?? 0;
    const duplex =
      ch.duplex !== undefined
        ? ch.duplex
        : signedOff > 0
          ? '+'
          : signedOff < 0
            ? '-'
            : '';
    const offsetAbs = Math.abs(signedOff).toFixed(6);
    const toneVal = ch.toneCtcss ?? ch.rToneFreq ?? 88.5;
    const toneMode = ch.toneMode ?? (ch.toneCtcss ? 'Tone' : '');
    const row = [
      loc,
      name,
      freq,
      duplex,
      offsetAbs,
      toneMode,
      toneVal.toFixed(1),
      (ch.cToneFreq ?? toneVal).toFixed(1),
      ch.dtcsCode ?? '023',
      ch.dtcsPolarity ?? 'NN',
      ch.mode ?? 'FM',
      (ch.tStep ?? 5.0).toFixed(2),
      ch.skip ?? '',
      ch.comment ?? ch.name ?? '',
      ch.urcall ?? '',
      ch.rpt1call ?? '',
      ch.rpt2call ?? '',
      ch.dvcode ?? '',
    ];
    lines.push(row.map(csvCell).join(','));
  });
  return lines.join('\n') + '\n';
}

export function byoChannelsToStations(channels: readonly ByoChirpChannel[]): HamStationRecord[] {
  const out: HamStationRecord[] = [];
  for (const ch of channels) {
    if (ch.lat === null || ch.lon === null) continue;
    const signedOff = ch.duplex === '-' ? -Math.abs(ch.offsetMhz) : ch.duplex === '+' ? Math.abs(ch.offsetMhz) : 0;
    out.push({
      id: ch.id,
      callsign: ch.name,
      name: ch.comment ? `${ch.name} (${ch.comment})` : ch.name,
      kind: 'local_byo',
      mode: ch.mode || 'FM',
      lat: ch.lat,
      lon: ch.lon,
      freqMhz: ch.freqMhz,
      offsetMhz: signedOff,
      toneCtcss: ch.toneMode ? ch.rToneFreq : undefined,
      source: 'local_byo',
    });
  }
  return out;
}

export function exportStationsGeoJson(stations: readonly HamStationRecord[]): GeoJSON.FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: stations.map((s) => ({
      type: 'Feature',
      id: s.id,
      geometry: { type: 'Point', coordinates: [s.lon, s.lat] },
      properties: { ...s },
    })),
  };
}

export function exportStationsKml(stations: readonly HamStationRecord[], docName = 'NoSignalMaps HAM Stations'): string {
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const marks = stations
    .map(
      (s) =>
        `<Placemark><name>${esc(s.callsign || s.name)}</name>` +
        `<description>${esc(`${s.kind} · ${s.mode ?? ''} · ${s.freqMhz ? s.freqMhz.toFixed(4) + ' MHz' : ''}`)}</description>` +
        `<Point><coordinates>${s.lon.toFixed(6)},${s.lat.toFixed(6)},${Math.round(s.elevM ?? 0)}</coordinates></Point></Placemark>`,
    )
    .join('\n');
  return `<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>${esc(docName)}</name>\n${marks}\n</Document></kml>`;
}

export function exportStationsGpx(stations: readonly HamStationRecord[]): string {
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const wpts = stations
    .map(
      (s) =>
        `<wpt lat="${s.lat.toFixed(6)}" lon="${s.lon.toFixed(6)}"><name>${esc(s.callsign || s.name)}</name><desc>${esc(s.kind)}</desc></wpt>`,
    )
    .join('\n');
  return `<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="NoSignalMaps HAM-UI" xmlns="http://www.topografix.com/GPX/1/1">\n${wpts}\n</gpx>`;
}

export function buildAtakDataPackageZip(stations: readonly HamStationRecord[], missionName = 'NoSignalMaps HAM'): Uint8Array {
  const enc = new TextEncoder();
  const kml = exportStationsKml(stations, missionName);
  const manifest = `<?xml version="1.0" encoding="UTF-8"?>
<MissionPackageManifest version="2">
  <Configuration>
    <Parameter name="name" value="${missionName.replace(/"/g, '')}.zip"/>
  </Configuration>
  <Contents>
    <Content ignore="false" zipEntry="ham_stations.kml"/>
  </Contents>
</MissionPackageManifest>`;
  return packZipStored([
    { name: 'MANIFEST/manifest.xml', data: enc.encode(manifest) },
    { name: 'ham_stations.kml', data: enc.encode(kml) },
  ]);
}

// =============================================================================
// Local-Only IndexedDB Store (Zero Outbound Sync)
// =============================================================================

const DB_NAME = 'nosignalmaps-ham-byo';
const DB_VERSION = 1;
const STORE_CHANNELS = 'chirp_channels';
const STORE_DMR = 'dmr_users';

export class LocalByoStore {
  private memChannels = new Map<string, ByoChirpChannel>();
  private memDmr = new Map<number, ByoDmrUser>();

  private openDb(): Promise<IDBDatabase | null> {
    if (typeof indexedDB === 'undefined') return Promise.resolve(null);
    return new Promise((resolve) => {
      try {
        const req = indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains(STORE_CHANNELS)) {
            db.createObjectStore(STORE_CHANNELS, { keyPath: 'id' });
          }
          if (!db.objectStoreNames.contains(STORE_DMR)) {
            db.createObjectStore(STORE_DMR, { keyPath: 'radioId' });
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
  }

  public async saveChannels(channels: readonly ByoChirpChannel[]): Promise<number> {
    for (const ch of channels) this.memChannels.set(ch.id, ch);
    const db = await this.openDb();
    if (!db) return channels.length;
    await new Promise<void>((resolve) => {
      const tx = db.transaction(STORE_CHANNELS, 'readwrite');
      const store = tx.objectStore(STORE_CHANNELS);
      for (const ch of channels) store.put(ch);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
    db.close();
    return channels.length;
  }

  public async listChannels(): Promise<ByoChirpChannel[]> {
    const db = await this.openDb();
    if (!db) return Array.from(this.memChannels.values());
    const rows = await new Promise<ByoChirpChannel[]>((resolve) => {
      const tx = db.transaction(STORE_CHANNELS, 'readonly');
      const req = tx.objectStore(STORE_CHANNELS).getAll();
      req.onsuccess = () => resolve((req.result as ByoChirpChannel[]) ?? []);
      req.onerror = () => resolve(Array.from(this.memChannels.values()));
    });
    db.close();
    return rows.length > 0 ? rows : Array.from(this.memChannels.values());
  }

  public async saveDmrUsers(users: readonly ByoDmrUser[]): Promise<number> {
    for (const u of users) this.memDmr.set(u.radioId, u);
    const db = await this.openDb();
    if (!db) return users.length;
    await new Promise<void>((resolve) => {
      const tx = db.transaction(STORE_DMR, 'readwrite');
      const store = tx.objectStore(STORE_DMR);
      for (const u of users) store.put(u);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
    db.close();
    return users.length;
  }

  public async lookupDmrCallsign(query: string): Promise<ByoDmrUser[]> {
    const q = query.trim().toUpperCase();
    if (!q) return [];
    const db = await this.openDb();
    let all: ByoDmrUser[];
    if (!db) {
      all = Array.from(this.memDmr.values());
    } else {
      all = await new Promise<ByoDmrUser[]>((resolve) => {
        const tx = db.transaction(STORE_DMR, 'readonly');
        const req = tx.objectStore(STORE_DMR).getAll();
        req.onsuccess = () => resolve((req.result as ByoDmrUser[]) ?? []);
        req.onerror = () => resolve(Array.from(this.memDmr.values()));
      });
      db.close();
    }
    return all
      .filter((u) => u.callsign.startsWith(q) || String(u.radioId) === q)
      .slice(0, 25);
  }

  public async clearAll(): Promise<void> {
    this.memChannels.clear();
    this.memDmr.clear();
    const db = await this.openDb();
    if (!db) return;
    await new Promise<void>((resolve) => {
      const tx = db.transaction([STORE_CHANNELS, STORE_DMR], 'readwrite');
      tx.objectStore(STORE_CHANNELS).clear();
      tx.objectStore(STORE_DMR).clear();
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
    db.close();
  }
}
