export interface TrackExportPoint {
  lon: number;
  lat: number;
  elevM?: number | null;
  timeIso?: string;
  slopeDeg?: number | null;
}

export interface TrackExportWaypoint {
  lon: number;
  lat: number;
  elevM?: number | null;
  name: string;
  note?: string;
  timeIso?: string;
}

export interface TrackExportInput {
  name: string;
  description?: string;
  points: TrackExportPoint[];
  waypoints?: TrackExportWaypoint[];
}

export interface ParsedTrackImport {
  format: 'gpx' | 'kml' | 'geojson';
  name: string;
  description?: string;
  points: TrackExportPoint[];
  waypoints: TrackExportWaypoint[];
}

function escapeXml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function numOrNull(v: unknown): number | null {
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  if (typeof v === 'string' && v.trim()) {
    const n = Number(v.trim());
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

export function exportGpx(track: TrackExportInput): string {
  const safeName = escapeXml(track.name || 'TerraZIM Track');
  const descTag = track.description ? `<desc>${escapeXml(track.description)}</desc>` : '';
  const wpts = (track.waypoints ?? [])
    .filter((w) => Number.isFinite(w.lon) && Number.isFinite(w.lat))
    .map((w) => {
      const ele = w.elevM !== null && w.elevM !== undefined && Number.isFinite(w.elevM)
        ? `<ele>${w.elevM.toFixed(1)}</ele>`
        : '';
      const time = w.timeIso ? `<time>${escapeXml(w.timeIso)}</time>` : '';
      const desc = w.note ? `<desc>${escapeXml(w.note)}</desc>` : '';
      return `<wpt lat="${w.lat.toFixed(6)}" lon="${w.lon.toFixed(6)}">${ele}${time}<name>${escapeXml(w.name || 'Waypoint')}</name>${desc}</wpt>`;
    })
    .join('');

  const trkpts = track.points
    .filter((p) => Number.isFinite(p.lon) && Number.isFinite(p.lat))
    .map((p) => {
      const ele = p.elevM !== null && p.elevM !== undefined && Number.isFinite(p.elevM)
        ? `<ele>${p.elevM.toFixed(1)}</ele>`
        : '';
      const time = p.timeIso ? `<time>${escapeXml(p.timeIso)}</time>` : '';
      return `<trkpt lat="${p.lat.toFixed(6)}" lon="${p.lon.toFixed(6)}">${ele}${time}</trkpt>`;
    })
    .join('');

  return (
    `<?xml version="1.0" encoding="UTF-8"?>` +
    `<gpx version="1.1" creator="OpenMapZIM / TerraZIM" xmlns="http://www.topografix.com/GPX/1/1">` +
    `<metadata><name>${safeName}</name>${descTag}</metadata>` +
    `${wpts}` +
    `<trk><name>${safeName}</name>${descTag}<trkseg>${trkpts}</trkseg></trk>` +
    `</gpx>`
  );
}

export function exportKml(track: TrackExportInput): string {
  const safeName = escapeXml(track.name || 'TerraZIM Track');
  const descTag = track.description ? `<description>${escapeXml(track.description)}</description>` : '';
  const coordLines = track.points
    .filter((p) => Number.isFinite(p.lon) && Number.isFinite(p.lat))
    .map((p) => {
      const alt = p.elevM !== null && p.elevM !== undefined && Number.isFinite(p.elevM) ? p.elevM.toFixed(1) : '0';
      return `${p.lon.toFixed(6)},${p.lat.toFixed(6)},${alt}`;
    })
    .join(' ');

  const wptMarks = (track.waypoints ?? [])
    .filter((w) => Number.isFinite(w.lon) && Number.isFinite(w.lat))
    .map((w) => {
      const alt = w.elevM !== null && w.elevM !== undefined && Number.isFinite(w.elevM) ? w.elevM.toFixed(1) : '0';
      const note = w.note ? `<description>${escapeXml(w.note)}</description>` : '';
      return (
        `<Placemark><name>${escapeXml(w.name || 'Waypoint')}</name>${note}` +
        `<Point><coordinates>${w.lon.toFixed(6)},${w.lat.toFixed(6)},${alt}</coordinates></Point></Placemark>`
      );
    })
    .join('');

  const trackMark = coordLines
    ? `<Placemark><name>${safeName}</name>${descTag}<LineString><tessellate>1</tessellate><coordinates>${coordLines}</coordinates></LineString></Placemark>`
    : '';

  return (
    `<?xml version="1.0" encoding="UTF-8"?>` +
    `<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>${safeName}</name>${descTag}` +
    `${trackMark}${wptMarks}</Document></kml>`
  );
}

export function exportGeoJson(track: TrackExportInput): GeoJSON.FeatureCollection {
  const features: GeoJSON.Feature[] = [];
  const validPts = track.points.filter((p) => Number.isFinite(p.lon) && Number.isFinite(p.lat));
  if (validPts.length >= 2) {
    features.push({
      type: 'Feature',
      properties: {
        kind: 'track',
        name: track.name || 'TerraZIM Track',
        description: track.description ?? '',
        pointCount: validPts.length,
        times: validPts.map((p) => p.timeIso ?? null),
      },
      geometry: {
        type: 'LineString',
        coordinates: validPts.map((p) =>
          p.elevM !== null && p.elevM !== undefined && Number.isFinite(p.elevM)
            ? [Number(p.lon.toFixed(6)), Number(p.lat.toFixed(6)), Number(p.elevM.toFixed(1))]
            : [Number(p.lon.toFixed(6)), Number(p.lat.toFixed(6))],
        ),
      },
    });
  } else if (validPts.length === 1) {
    const p = validPts[0];
    features.push({
      type: 'Feature',
      properties: { kind: 'track-point', name: track.name || 'TerraZIM Point', timeIso: p.timeIso ?? null },
      geometry: {
        type: 'Point',
        coordinates:
          p.elevM !== null && p.elevM !== undefined && Number.isFinite(p.elevM)
            ? [Number(p.lon.toFixed(6)), Number(p.lat.toFixed(6)), Number(p.elevM.toFixed(1))]
            : [Number(p.lon.toFixed(6)), Number(p.lat.toFixed(6))],
      },
    });
  }

  for (const w of track.waypoints ?? []) {
    if (!Number.isFinite(w.lon) || !Number.isFinite(w.lat)) continue;
    features.push({
      type: 'Feature',
      properties: {
        kind: 'waypoint',
        name: w.name || 'Waypoint',
        note: w.note ?? '',
        timeIso: w.timeIso ?? null,
      },
      geometry: {
        type: 'Point',
        coordinates:
          w.elevM !== null && w.elevM !== undefined && Number.isFinite(w.elevM)
            ? [Number(w.lon.toFixed(6)), Number(w.lat.toFixed(6)), Number(w.elevM.toFixed(1))]
            : [Number(w.lon.toFixed(6)), Number(w.lat.toFixed(6))],
      },
    });
  }

  return { type: 'FeatureCollection', features };
}

function childText(el: Element, localName: string): string | undefined {
  for (let i = 0; i < el.children.length; i++) {
    const c = el.children[i];
    if (c.localName === localName || c.tagName === localName) {
      const txt = c.textContent?.trim();
      return txt || undefined;
    }
  }
  return undefined;
}

function parseKmlCoords(raw: string): TrackExportPoint[] {
  const pts: TrackExportPoint[] = [];
  for (const tok of raw.trim().split(/\s+/)) {
    if (!tok) continue;
    const [lonRaw, latRaw, eleRaw] = tok.split(',');
    const lon = Number(lonRaw);
    const lat = Number(latRaw);
    const elevM = eleRaw !== undefined ? numOrNull(eleRaw) : null;
    if (Number.isFinite(lon) && Number.isFinite(lat)) {
      pts.push({ lon, lat, elevM });
    }
  }
  return pts;
}

export function parseTrackImport(rawText: string, filenameHint?: string): ParsedTrackImport {
  const trimmed = rawText.trim();
  const hint = (filenameHint ?? '').toLowerCase();

  if (hint.endsWith('.geojson') || hint.endsWith('.json') || trimmed.startsWith('{')) {
    const parsed = JSON.parse(trimmed) as GeoJSON.FeatureCollection | GeoJSON.Feature;
    const features =
      parsed.type === 'FeatureCollection'
        ? parsed.features
        : parsed.type === 'Feature'
          ? [parsed]
          : [];
    const points: TrackExportPoint[] = [];
    const waypoints: TrackExportWaypoint[] = [];
    let name = filenameHint?.replace(/\.[^.]+$/, '') || 'Imported Track';

    for (const feat of features) {
      if (!feat?.geometry) continue;
      const props = (feat.properties ?? {}) as Record<string, unknown>;
      const featName = typeof props.name === 'string' && props.name.trim() ? props.name.trim() : undefined;
      if (feat.geometry.type === 'LineString') {
        if (featName) name = featName;
        const times = Array.isArray(props.times) ? props.times : [];
        feat.geometry.coordinates.forEach((coord, idx) => {
          if (coord.length >= 2 && Number.isFinite(coord[0]) && Number.isFinite(coord[1])) {
            points.push({
              lon: coord[0],
              lat: coord[1],
              elevM: numOrNull(coord[2]),
              timeIso: typeof times[idx] === 'string' ? times[idx] : undefined,
            });
          }
        });
      } else if (feat.geometry.type === 'MultiLineString') {
        if (featName) name = featName;
        for (const line of feat.geometry.coordinates) {
          for (const coord of line) {
            if (coord.length >= 2 && Number.isFinite(coord[0]) && Number.isFinite(coord[1])) {
              points.push({ lon: coord[0], lat: coord[1], elevM: numOrNull(coord[2]) });
            }
          }
        }
      } else if (feat.geometry.type === 'Point') {
        const [lon, lat, ele] = feat.geometry.coordinates;
        if (Number.isFinite(lon) && Number.isFinite(lat)) {
          waypoints.push({
            lon,
            lat,
            elevM: numOrNull(ele),
            name: featName ?? 'Waypoint',
            note: typeof props.note === 'string' ? props.note : undefined,
            timeIso: typeof props.timeIso === 'string' ? props.timeIso : undefined,
          });
        }
      }
    }
    return { format: 'geojson', name, points, waypoints };
  }

  const doc = new DOMParser().parseFromString(trimmed, 'application/xml');
  const root = doc.documentElement;
  if (!root || root.localName === 'parsererror') {
    throw new Error('Unable to parse track XML/GeoJSON.');
  }

  if (root.localName === 'gpx' || hint.endsWith('.gpx')) {
    const points: TrackExportPoint[] = [];
    const waypoints: TrackExportWaypoint[] = [];
    const metaEl = Array.from(root.children).find((c) => c.localName === 'metadata');
    const trkEl = Array.from(root.children).find((c) => c.localName === 'trk' || c.localName === 'rte');
    const name =
      (trkEl && childText(trkEl, 'name')) ??
      (metaEl && childText(metaEl, 'name')) ??
      filenameHint?.replace(/\.[^.]+$/, '') ??
      'Imported GPX Track';
    const description = (trkEl && childText(trkEl, 'desc')) ?? (metaEl && childText(metaEl, 'desc'));

    for (const ptEl of Array.from(doc.getElementsByTagName('*'))) {
      if (ptEl.localName === 'trkpt' || ptEl.localName === 'rtept') {
        const lat = Number(ptEl.getAttribute('lat'));
        const lon = Number(ptEl.getAttribute('lon'));
        if (Number.isFinite(lon) && Number.isFinite(lat)) {
          points.push({
            lon,
            lat,
            elevM: numOrNull(childText(ptEl, 'ele')),
            timeIso: childText(ptEl, 'time'),
          });
        }
      } else if (ptEl.localName === 'wpt') {
        const lat = Number(ptEl.getAttribute('lat'));
        const lon = Number(ptEl.getAttribute('lon'));
        if (Number.isFinite(lon) && Number.isFinite(lat)) {
          waypoints.push({
            lon,
            lat,
            elevM: numOrNull(childText(ptEl, 'ele')),
            name: childText(ptEl, 'name') ?? 'Waypoint',
            note: childText(ptEl, 'desc') ?? childText(ptEl, 'cmt'),
            timeIso: childText(ptEl, 'time'),
          });
        }
      }
    }
    return { format: 'gpx', name, description, points, waypoints };
  }

  // KML 2.2
  const docEl = Array.from(doc.getElementsByTagName('*')).find((el) => el.localName === 'Document');
  const name =
    (docEl && childText(docEl, 'name')) ??
    filenameHint?.replace(/\.[^.]+$/, '') ??
    'Imported KML Track';
  const points: TrackExportPoint[] = [];
  const waypoints: TrackExportWaypoint[] = [];

  for (const pm of Array.from(doc.getElementsByTagName('*')).filter((el) => el.localName === 'Placemark')) {
    const pmName = childText(pm, 'name') ?? 'Waypoint';
    const pmDesc = childText(pm, 'description');
    const ls = Array.from(pm.getElementsByTagName('*')).find((el) => el.localName === 'LineString');
    if (ls) {
      const coordsEl = Array.from(ls.getElementsByTagName('*')).find((el) => el.localName === 'coordinates');
      if (coordsEl?.textContent) {
        points.push(...parseKmlCoords(coordsEl.textContent));
      }
    }
    const gxCoords = Array.from(pm.getElementsByTagName('*')).filter((el) => el.localName === 'coord');
    for (const cEl of gxCoords) {
      const parts = (cEl.textContent ?? '').trim().split(/\s+/);
      if (parts.length >= 2) {
        const lon = Number(parts[0]);
        const lat = Number(parts[1]);
        const elevM = parts.length >= 3 ? numOrNull(parts[2]) : null;
        if (Number.isFinite(lon) && Number.isFinite(lat)) {
          points.push({ lon, lat, elevM });
        }
      }
    }
    const pt = Array.from(pm.getElementsByTagName('*')).find((el) => el.localName === 'Point');
    if (pt) {
      const coordsEl = Array.from(pt.getElementsByTagName('*')).find((el) => el.localName === 'coordinates');
      if (coordsEl?.textContent) {
        for (const p of parseKmlCoords(coordsEl.textContent)) {
          waypoints.push({
            lon: p.lon,
            lat: p.lat,
            elevM: p.elevM,
            name: pmName,
            note: pmDesc,
          });
        }
      }
    }
  }

  return { format: 'kml', name, points, waypoints };
}
