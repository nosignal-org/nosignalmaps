import { Directory, Filesystem } from '@capacitor/filesystem';
import { Share } from '@capacitor/share';
import { NoSignalNativeBridge } from './native_bridge';

export interface MobileTrackPoint {
  lat: number;
  lon: number;
  altM: number;
  lidarEleM: number | null;
  gradePct: number | null;
  timestampIso: string;
  accuracyM?: number;
}

export interface MobileRecordedTrack {
  id: string;
  name: string;
  createdAtIso: string;
  updatedAtIso: string;
  ascentM: number;
  descentM: number;
  distanceM: number;
  points: MobileTrackPoint[];
}

export type LidarElevationSampler = (lat: number, lon: number) => number | null;

const TRACKS_DIR = 'nosignalmaps/tracks';
const TRACKS_STORAGE_KEY = 'nosignalmaps_mobile_tracks_v1';

function haversineMeters(a: [number, number], b: [number, number]): number {
  const R = 6_371_008.8;
  const dLat = ((b[1] - a[1]) * Math.PI) / 180;
  const dLon = ((b[0] - a[0]) * Math.PI) / 180;
  const lat1 = (a[1] * Math.PI) / 180;
  const lat2 = (b[1] * Math.PI) / 180;
  const h =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
  return 2 * R * Math.atan2(Math.sqrt(h), Math.sqrt(1 - h));
}

function xmlEscape(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/**
 * Mobile personal GPS track recorder.
 * Stores recorded breadcrumbs strictly in `Directory.Data/nosignalmaps/tracks/` & local store,
 * never opening or modifying immutable base `.zim` archives.
 */
export class MobileTrackRecorder {
  private readonly bridge = new NoSignalNativeBridge();
  private activeTrack: MobileRecordedTrack | null = null;
  private lidarSampler: LidarElevationSampler | null = null;

  setLidarElevationSampler(sampler: LidarElevationSampler | null): void {
    this.lidarSampler = sampler;
  }

  async startTrack(name: string): Promise<MobileRecordedTrack> {
    const id = `trk_${Date.now()}`;
    const now = new Date().toISOString();
    this.activeTrack = {
      id,
      name,
      createdAtIso: now,
      updatedAtIso: now,
      ascentM: 0,
      descentM: 0,
      distanceM: 0,
      points: [],
    };
    await this.bridge.startTrackRecording(id).catch(() => ({ trackId: id, recording: true }));
    return this.activeTrack;
  }

  recordPoint(params: {
    lat: number;
    lon: number;
    altM?: number;
    accuracyM?: number;
    timestampIso?: string;
  }): MobileTrackPoint {
    if (!this.activeTrack) {
      const now = new Date().toISOString();
      this.activeTrack = {
        id: `trk_${Date.now()}`,
        name: 'Field Track',
        createdAtIso: now,
        updatedAtIso: now,
        ascentM: 0,
        descentM: 0,
        distanceM: 0,
        points: [],
      };
    }

    const sampledEle = this.lidarSampler ? this.lidarSampler(params.lat, params.lon) : null;
    const altM = sampledEle ?? params.altM ?? 0;
    const prev = this.activeTrack.points[this.activeTrack.points.length - 1];
    let gradePct: number | null = null;

    if (prev) {
      const segDist = haversineMeters([prev.lon, prev.lat], [params.lon, params.lat]);
      this.activeTrack.distanceM += segDist;
      const dEle = altM - (prev.lidarEleM ?? prev.altM);
      if (dEle > 0) this.activeTrack.ascentM += dEle;
      else if (dEle < 0) this.activeTrack.descentM += Math.abs(dEle);
      if (segDist >= 1.0) {
        gradePct = Number(((dEle / segDist) * 100).toFixed(1));
      }
    }

    const pt: MobileTrackPoint = {
      lat: params.lat,
      lon: params.lon,
      altM,
      lidarEleM: sampledEle,
      gradePct,
      timestampIso: params.timestampIso ?? new Date().toISOString(),
      accuracyM: params.accuracyM,
    };
    this.activeTrack.points.push(pt);
    this.activeTrack.updatedAtIso = pt.timestampIso;
    return pt;
  }

  async stopAndSaveTrack(): Promise<MobileRecordedTrack | null> {
    await this.bridge.stopTrackRecording().catch(() => ({ recording: false }));
    if (!this.activeTrack) return null;
    const saved = this.activeTrack;
    this.activeTrack = null;

    const existing = this.listTracks();
    existing.unshift(saved);
    if (typeof localStorage !== 'undefined') {
      try {
        localStorage.setItem(TRACKS_STORAGE_KEY, JSON.stringify(existing));
      } catch {
        // Ignore quota errors
      }
    }

    const gpx = this.toGpxXml(saved);
    try {
      await Filesystem.writeFile({
        path: `${TRACKS_DIR}/${saved.id}.gpx`,
        data: btoa(unescape(encodeURIComponent(gpx))),
        directory: Directory.Data,
        recursive: true,
      });
    } catch {
      // Web preview without Capacitor Filesystem
    }
    return saved;
  }

  listTracks(): MobileRecordedTrack[] {
    if (typeof localStorage === 'undefined') return [];
    try {
      const raw = localStorage.getItem(TRACKS_STORAGE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw) as MobileRecordedTrack[];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  toGpxXml(track: MobileRecordedTrack): string {
    const trkpts = track.points
      .map(
        (p) =>
          `      <trkpt lat="${p.lat}" lon="${p.lon}"><ele>${(p.lidarEleM ?? p.altM).toFixed(2)}</ele><time>${xmlEscape(p.timestampIso)}</time></trkpt>`,
      )
      .join('\n');
    return (
      `<?xml version="1.0" encoding="UTF-8"?>\n` +
      `<gpx version="1.1" creator="NoSignalMaps" xmlns="http://www.topografix.com/GPX/1/1">\n` +
      `  <trk>\n    <name>${xmlEscape(track.name)}</name>\n    <trkseg>\n${trkpts}\n    </trkseg>\n  </trk>\n` +
      `</gpx>\n`
    );
  }

  toKmlXml(track: MobileRecordedTrack): string {
    const coords = track.points
      .map((p) => `${p.lon},${p.lat},${(p.lidarEleM ?? p.altM).toFixed(2)}`)
      .join(' ');
    return (
      `<?xml version="1.0" encoding="UTF-8"?>\n` +
      `<kml xmlns="http://www.opengis.net/kml/2.2">\n` +
      `  <Document><Placemark><name>${xmlEscape(track.name)}</name>` +
      `<LineString><altitudeMode>absolute</altitudeMode><coordinates>${coords}</coordinates></LineString>` +
      `</Placemark></Document>\n</kml>\n`
    );
  }

  toGeoJson(track: MobileRecordedTrack): GeoJSON.FeatureCollection {
    return {
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          properties: {
            id: track.id,
            name: track.name,
            ascentM: track.ascentM,
            descentM: track.descentM,
            distanceM: track.distanceM,
          },
          geometry: {
            type: 'LineString',
            coordinates: track.points.map((p) => [p.lon, p.lat, p.lidarEleM ?? p.altM]),
          },
        },
      ],
    };
  }

  async shareTrackExport(
    track: MobileRecordedTrack,
    format: 'gpx' | 'kml' | 'geojson',
  ): Promise<string> {
    const ext = format;
    const content =
      format === 'gpx'
        ? this.toGpxXml(track)
        : format === 'kml'
          ? this.toKmlXml(track)
          : JSON.stringify(this.toGeoJson(track), null, 2);

    const filename = `${track.id}.${ext}`;
    let uri = `documents://NoSignalMaps/tracks/${filename}`;
    try {
      const res = await Filesystem.writeFile({
        path: `NoSignalMaps/tracks/${filename}`,
        data: btoa(unescape(encodeURIComponent(content))),
        directory: Directory.Documents,
        recursive: true,
      });
      uri = res.uri;
    } catch {
      // Web fallback
    }

    await Share.share({
      title: `Export ${track.name} (.${ext})`,
      text: `NoSignalMaps Personal GPS Track (${track.points.length} pts)`,
      files: [uri],
      dialogTitle: `Share .${ext.toUpperCase()} Track`,
    });
    return uri;
  }
}
