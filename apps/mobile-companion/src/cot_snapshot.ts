export type CotAffiliation = 'friendly' | 'hostile' | 'neutral' | 'unknown' | 'waypoint' | 'other';

export interface CotPointProperties {
  uid: string;
  type: string;
  callsign: string;
  affiliation: CotAffiliation;
  color: string;
  how: string;
  time: string;
  stale: string;
  haeM: number | null;
  groupName: string;
  groupRole: string;
  remarks: string;
}

export interface CotSnapshotFeature {
  type: 'Feature';
  properties: CotPointProperties;
  geometry: {
    type: 'Point';
    coordinates: [number, number];
  };
}

export interface CotSnapshotFeatureCollection {
  type: 'FeatureCollection';
  features: CotSnapshotFeature[];
}

export function classifyCotAffiliation(cotType: string): {
  affiliation: CotAffiliation;
  color: string;
} {
  const t = cotType.trim().toLowerCase();
  if (t.startsWith('a-f-')) return { affiliation: 'friendly', color: '#38bdf8' };
  if (t.startsWith('a-h-')) return { affiliation: 'hostile', color: '#ef5350' };
  if (t.startsWith('a-n-')) return { affiliation: 'neutral', color: '#2fd180' };
  if (t.startsWith('a-u-')) return { affiliation: 'unknown', color: '#f2b234' };
  if (t.startsWith('b-m-p-')) return { affiliation: 'waypoint', color: '#e06d3b' };
  return { affiliation: 'other', color: '#cbd5e1' };
}

/**
 * Pure client-side read-only Cursor-on-Target (CoT) XML snapshot parser.
 * Extracts MIL-STD-2525 `<event>` nodes and point coordinates for overlay preview
 * without mutating TAK server or iTAK state.
 */
export function parseCotXml(xmlText: string): CotSnapshotFeatureCollection {
  const features: CotSnapshotFeature[] = [];
  if (!xmlText.trim()) {
    return { type: 'FeatureCollection', features };
  }

  const parser = new DOMParser();
  const wrapped = xmlText.includes('<events') || xmlText.includes('<Marti')
    ? xmlText
    : `<events>${xmlText}</events>`;
  const doc = parser.parseFromString(wrapped, 'application/xml');
  if (doc.getElementsByTagName('parsererror').length > 0) {
    // Fallback: try parsing original text verbatim in case an XML prolog existed
    const singleDoc = parser.parseFromString(xmlText, 'application/xml');
    if (singleDoc.getElementsByTagName('parsererror').length > 0) {
      return { type: 'FeatureCollection', features };
    }
    extractEvents(singleDoc, features);
    return { type: 'FeatureCollection', features };
  }

  extractEvents(doc, features);
  return { type: 'FeatureCollection', features };
}

function extractEvents(doc: Document, out: CotSnapshotFeature[]): void {
  const events = Array.from(doc.getElementsByTagName('event'));
  for (const ev of events) {
    const uid = ev.getAttribute('uid')?.trim() || '';
    const type = ev.getAttribute('type')?.trim() || 'a-u-G';
    const how = ev.getAttribute('how')?.trim() || '';
    const time = ev.getAttribute('time')?.trim() || '';
    const stale = ev.getAttribute('stale')?.trim() || '';

    const pointEl = ev.getElementsByTagName('point')[0];
    if (!pointEl) continue;

    const lat = Number(pointEl.getAttribute('lat'));
    const lon = Number(pointEl.getAttribute('lon'));
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
    const haeRaw = Number(pointEl.getAttribute('hae'));
    const haeM = Number.isFinite(haeRaw) && haeRaw < 999_000 ? haeRaw : null;

    const detailEl = ev.getElementsByTagName('detail')[0];
    const contactEl = detailEl?.getElementsByTagName('contact')[0];
    const groupEl = detailEl?.getElementsByTagName('__group')[0];
    const remarksEl = detailEl?.getElementsByTagName('remarks')[0];

    const callsign =
      contactEl?.getAttribute('callsign')?.trim() || uid || 'CoT Entity';
    const groupName = groupEl?.getAttribute('name')?.trim() || '';
    const groupRole = groupEl?.getAttribute('role')?.trim() || '';
    const remarks = remarksEl?.textContent?.trim() || '';

    const { affiliation, color } = classifyCotAffiliation(type);

    out.push({
      type: 'Feature',
      properties: {
        uid,
        type,
        callsign,
        affiliation,
        color,
        how,
        time,
        stale,
        haeM,
        groupName,
        groupRole,
        remarks,
      },
      geometry: {
        type: 'Point',
        coordinates: [lon, lat],
      },
    });
  }
}
