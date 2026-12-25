import { sampleElevationAndSlope, type CompareTier } from '../protocol/terrain_relief_proto';
import {
  exportGeoJson,
  exportGpx,
  exportKml,
  parseTrackImport,
} from './gpx_kml_io';
import { haversineMeters } from './route_planner';

export interface RecordedTrackPoint {
  lon: number;
  lat: number;
  elevM: number | null;
  slopeDeg: number | null;
  gradePct: number | null;
  timeIso: string;
  accuracyM?: number;
}

export interface RecordedWaypoint {
  id: string;
  lon: number;
  lat: number;
  elevM: number | null;
  name: string;
  note?: string;
  timeIso: string;
}

export interface PersonalTrack {
  id: string;
  name: string;
  createdAtIso: string;
  updatedAtIso: string;
  points: RecordedTrackPoint[];
  waypoints: RecordedWaypoint[];
  notes: string;
  distanceM?: number;
  ascentM?: number;
  descentM?: number;
  maxGradePct?: number;
}

const DB_NAME = 'terrazim_personal_tracks_v1';
const DB_VERSION = 1;
const STORE_NAME = 'tracks';
const OPFS_DIR = 'terrazim-tracks';

function makeId(prefix: string): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}_${crypto.randomUUID().slice(0, 8)}`;
  }
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

export function computeTrackStats(points: ReadonlyArray<RecordedTrackPoint>): {
  distanceM: number;
  ascentM: number;
  descentM: number;
  maxGradePct: number;
} {
  let distanceM = 0;
  let ascentM = 0;
  let descentM = 0;
  let maxGradePct = 0;

  for (let i = 0; i < points.length; i++) {
    const p = points[i];
    if (p.gradePct !== null && Number.isFinite(p.gradePct)) {
      maxGradePct = Math.max(maxGradePct, Math.abs(p.gradePct));
    }
    if (i === 0) continue;
    const prev = points[i - 1];
    const segM = haversineMeters([prev.lon, prev.lat], [p.lon, p.lat]);
    distanceM += segM;
    if (
      prev.elevM !== null &&
      p.elevM !== null &&
      Number.isFinite(prev.elevM) &&
      Number.isFinite(p.elevM)
    ) {
      const dz = p.elevM - prev.elevM;
      if (dz > 0) ascentM += dz;
      else descentM += -dz;
      if (segM >= 1) {
        const segGrade = (Math.abs(dz) / segM) * 100;
        if (segGrade > maxGradePct) maxGradePct = segGrade;
      }
    }
  }

  return {
    distanceM: Number(distanceM.toFixed(1)),
    ascentM: Number(ascentM.toFixed(1)),
    descentM: Number(descentM.toFixed(1)),
    maxGradePct: Number(maxGradePct.toFixed(1)),
  };
}

export class TrackStore {
  private dbPromise: Promise<IDBDatabase | null> | null = null;
  private memFallback = new Map<string, PersonalTrack>();
  private opfsMirrorEnabled = true;

  private openDb(): Promise<IDBDatabase | null> {
    if (this.dbPromise) return this.dbPromise;
    if (typeof indexedDB === 'undefined') {
      this.dbPromise = Promise.resolve(null);
      return this.dbPromise;
    }
    this.dbPromise = new Promise((resolve) => {
      try {
        const req = indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains(STORE_NAME)) {
            db.createObjectStore(STORE_NAME, { keyPath: 'id' });
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
    return this.dbPromise;
  }

  private async mirrorToOpfs(track: PersonalTrack): Promise<void> {
    if (!this.opfsMirrorEnabled || typeof navigator === 'undefined' || !navigator.storage?.getDirectory) {
      return;
    }
    try {
      const root = await navigator.storage.getDirectory();
      const dir = await root.getDirectoryHandle(OPFS_DIR, { create: true });
      const safeId = track.id.replace(/[^a-zA-Z0-9_-]/g, '_');

      const jsonHandle = await dir.getFileHandle(`${safeId}.json`, { create: true });
      const jw = await jsonHandle.createWritable();
      await jw.write(JSON.stringify(track));
      await jw.close();

      const gpxHandle = await dir.getFileHandle(`${safeId}.gpx`, { create: true });
      const gw = await gpxHandle.createWritable();
      await gw.write(
        exportGpx({
          name: track.name,
          description: track.notes,
          points: track.points,
          waypoints: track.waypoints,
        }),
      );
      await gw.close();
    } catch {
      // Best-effort OPFS mirror; non-fatal in restricted/private contexts
    }
  }

  private async removeOpfsMirror(id: string): Promise<void> {
    if (!this.opfsMirrorEnabled || typeof navigator === 'undefined' || !navigator.storage?.getDirectory) {
      return;
    }
    try {
      const root = await navigator.storage.getDirectory();
      const dir = await root.getDirectoryHandle(OPFS_DIR, { create: false });
      const safeId = id.replace(/[^a-zA-Z0-9_-]/g, '_');
      await dir.removeEntry(`${safeId}.json`).catch(() => {});
      await dir.removeEntry(`${safeId}.gpx`).catch(() => {});
    } catch {
      // ignore
    }
  }

  public async listTracks(): Promise<PersonalTrack[]> {
    const db = await this.openDb();
    let tracks: PersonalTrack[] = [];
    if (db) {
      tracks = await new Promise<PersonalTrack[]>((resolve) => {
        try {
          const tx = db.transaction(STORE_NAME, 'readonly');
          const req = tx.objectStore(STORE_NAME).getAll();
          req.onsuccess = () => resolve(Array.isArray(req.result) ? req.result : []);
          req.onerror = () => resolve(Array.from(this.memFallback.values()));
        } catch {
          resolve(Array.from(this.memFallback.values()));
        }
      });
    } else {
      tracks = Array.from(this.memFallback.values());
    }
    return tracks.sort((a, b) => b.updatedAtIso.localeCompare(a.updatedAtIso));
  }

  public async getTrack(id: string): Promise<PersonalTrack | null> {
    const db = await this.openDb();
    if (!db) {
      return this.memFallback.get(id) ?? null;
    }
    return new Promise<PersonalTrack | null>((resolve) => {
      try {
        const tx = db.transaction(STORE_NAME, 'readonly');
        const req = tx.objectStore(STORE_NAME).get(id);
        req.onsuccess = () => resolve((req.result as PersonalTrack | undefined) ?? null);
        req.onerror = () => resolve(this.memFallback.get(id) ?? null);
      } catch {
        resolve(this.memFallback.get(id) ?? null);
      }
    });
  }

  public async saveTrack(track: PersonalTrack): Promise<PersonalTrack> {
    const stats = computeTrackStats(track.points);
    const enriched: PersonalTrack = {
      ...track,
      updatedAtIso: new Date().toISOString(),
      ...stats,
    };
    this.memFallback.set(enriched.id, enriched);
    const db = await this.openDb();
    if (db) {
      await new Promise<void>((resolve) => {
        try {
          const tx = db.transaction(STORE_NAME, 'readwrite');
          tx.objectStore(STORE_NAME).put(enriched);
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
        } catch {
          resolve();
        }
      });
    }
    await this.mirrorToOpfs(enriched);
    return enriched;
  }

  public async createTrack(name: string, notes = ''): Promise<PersonalTrack> {
    const now = new Date().toISOString();
    const track: PersonalTrack = {
      id: makeId('trk'),
      name: name.trim() || `Field Track ${now.slice(0, 16).replace('T', ' ')}`,
      createdAtIso: now,
      updatedAtIso: now,
      points: [],
      waypoints: [],
      notes,
      distanceM: 0,
      ascentM: 0,
      descentM: 0,
      maxGradePct: 0,
    };
    return this.saveTrack(track);
  }

  public async deleteTrack(id: string): Promise<void> {
    this.memFallback.delete(id);
    const db = await this.openDb();
    if (db) {
      await new Promise<void>((resolve) => {
        try {
          const tx = db.transaction(STORE_NAME, 'readwrite');
          tx.objectStore(STORE_NAME).delete(id);
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
        } catch {
          resolve();
        }
      });
    }
    await this.removeOpfsMirror(id);
  }

  public async addTrackPoint(
    trackId: string,
    lon: number,
    lat: number,
    opts?: { accuracyM?: number; timeIso?: string; compareTier?: CompareTier },
  ): Promise<PersonalTrack> {
    const existing = await this.getTrack(trackId);
    if (!existing) {
      throw new Error(`Track not found: ${trackId}`);
    }
    const sample = await sampleElevationAndSlope(lon, lat, opts?.compareTier ?? '1m', 14);
    const slopeDeg = sample.slopeDeg !== null ? Number(sample.slopeDeg.toFixed(1)) : null;
    const gradePct =
      slopeDeg !== null ? Number((Math.tan((slopeDeg * Math.PI) / 180) * 100).toFixed(1)) : null;
    const pt: RecordedTrackPoint = {
      lon,
      lat,
      elevM: sample.elevM !== null ? Number(sample.elevM.toFixed(1)) : null,
      slopeDeg,
      gradePct,
      timeIso: opts?.timeIso ?? new Date().toISOString(),
      accuracyM: opts?.accuracyM,
    };
    return this.saveTrack({
      ...existing,
      points: [...existing.points, pt],
    });
  }

  public async addWaypoint(
    trackId: string,
    lon: number,
    lat: number,
    name: string,
    note?: string,
    compareTier: CompareTier = '1m',
  ): Promise<PersonalTrack> {
    const existing = await this.getTrack(trackId);
    if (!existing) {
      throw new Error(`Track not found: ${trackId}`);
    }
    const sample = await sampleElevationAndSlope(lon, lat, compareTier, 14);
    const wpt: RecordedWaypoint = {
      id: makeId('wpt'),
      lon,
      lat,
      elevM: sample.elevM !== null ? Number(sample.elevM.toFixed(1)) : null,
      name: name.trim() || 'Field Waypoint',
      note,
      timeIso: new Date().toISOString(),
    };
    return this.saveTrack({
      ...existing,
      waypoints: [...existing.waypoints, wpt],
    });
  }

  public async toGeoJsonFeatureCollection(trackIds?: string[]): Promise<GeoJSON.FeatureCollection> {
    const all = await this.listTracks();
    const filterSet = trackIds ? new Set(trackIds) : null;
    const selected = filterSet ? all.filter((t) => filterSet.has(t.id)) : all;

    const features: GeoJSON.Feature[] = [];
    for (const t of selected) {
      const fc = exportGeoJson({
        name: t.name,
        description: t.notes,
        points: t.points,
        waypoints: t.waypoints,
      });
      for (const f of fc.features) {
        features.push({
          ...f,
          properties: {
            ...(f.properties ?? {}),
            trackId: t.id,
            distanceM: t.distanceM ?? 0,
            ascentM: t.ascentM ?? 0,
            descentM: t.descentM ?? 0,
            maxGradePct: t.maxGradePct ?? 0,
          },
        });
      }
    }
    return { type: 'FeatureCollection', features };
  }

  public async exportTrack(id: string, format: 'gpx' | 'kml' | 'geojson'): Promise<string> {
    const track = await this.getTrack(id);
    if (!track) throw new Error(`Track not found: ${id}`);
    const input = {
      name: track.name,
      description: track.notes,
      points: track.points,
      waypoints: track.waypoints,
    };
    if (format === 'gpx') return exportGpx(input);
    if (format === 'kml') return exportKml(input);
    return JSON.stringify(exportGeoJson(input), null, 2);
  }

  public async importTrack(
    rawText: string,
    filenameHint?: string,
    compareTier: CompareTier = '1m',
  ): Promise<PersonalTrack> {
    const parsed = parseTrackImport(rawText, filenameHint);
    const now = new Date().toISOString();

    const points: RecordedTrackPoint[] = await Promise.all(
      parsed.points.map(async (p) => {
        const hasEle = p.elevM !== null && p.elevM !== undefined && Number.isFinite(p.elevM);
        const s = await sampleElevationAndSlope(p.lon, p.lat, compareTier, 14);
        const slopeDeg = s.slopeDeg !== null ? Number(s.slopeDeg.toFixed(1)) : null;
        const gradePct =
          slopeDeg !== null ? Number((Math.tan((slopeDeg * Math.PI) / 180) * 100).toFixed(1)) : null;
        return {
          lon: p.lon,
          lat: p.lat,
          elevM: hasEle ? Number(p.elevM!.toFixed(1)) : s.elevM !== null ? Number(s.elevM.toFixed(1)) : null,
          slopeDeg,
          gradePct,
          timeIso: p.timeIso ?? now,
        };
      }),
    );

    const waypoints: RecordedWaypoint[] = await Promise.all(
      parsed.waypoints.map(async (w) => {
        let elevM = w.elevM ?? null;
        if (elevM === null) {
          const s = await sampleElevationAndSlope(w.lon, w.lat, compareTier, 14);
          elevM = s.elevM !== null ? Number(s.elevM.toFixed(1)) : null;
        }
        return {
          id: makeId('wpt'),
          lon: w.lon,
          lat: w.lat,
          elevM,
          name: w.name,
          note: w.note,
          timeIso: w.timeIso ?? now,
        };
      }),
    );

    return this.saveTrack({
      id: makeId('trk'),
      name: parsed.name,
      createdAtIso: now,
      updatedAtIso: now,
      points,
      waypoints,
      notes: parsed.description ?? '',
    });
  }
}
