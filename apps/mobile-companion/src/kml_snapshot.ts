export type SimpleGeometry =
  | { type: 'Point'; coordinates: [number, number] }
  | { type: 'LineString'; coordinates: Array<[number, number]> }
  | { type: 'Polygon'; coordinates: Array<Array<[number, number]>> };

export interface SimpleKmlFeature {
  type: 'Feature';
  properties: {
    name: string;
    description: string;
    altitudeMode: string;
    kind: string;
  };
  geometry: SimpleGeometry;
}

export interface SimpleKmlFeatureCollection {
  type: 'FeatureCollection';
  features: SimpleKmlFeature[];
}

function parseCoords(raw: string): Array<[number, number]> {
  const out: Array<[number, number]> = [];
  for (const tok of raw.trim().split(/\s+/)) {
    if (!tok) continue;
    const p = tok.split(',');
    const lon = Number(p[0]);
    const lat = Number(p[1]);
    if (Number.isFinite(lon) && Number.isFinite(lat)) {
      out.push([lon, lat]);
    }
  }
  return out;
}

function childText(el: Element, tagName: string): string {
  for (let i = 0; i < el.children.length; i++) {
    const c = el.children[i];
    if (c.localName === tagName || c.tagName === tagName) {
      return (c.textContent ?? '').trim();
    }
  }
  return '';
}

/**
 * Lightweight client-side KML parser for previewing Marti / Mission Package
 * overlays on MapLibre before handing off to iTAK.
 */
export function parseKmlToGeoJson(kmlText: string): SimpleKmlFeatureCollection {
  const features: SimpleKmlFeatureCollection['features'] = [];
  if (!kmlText.trim()) return { type: 'FeatureCollection', features };

  const parser = new DOMParser();
  const doc = parser.parseFromString(kmlText, 'application/xml');
  if (doc.getElementsByTagName('parsererror').length > 0) {
    return { type: 'FeatureCollection', features };
  }

  const placemarks = Array.from(doc.getElementsByTagName('Placemark'));
  for (const pm of placemarks) {
    const name = childText(pm, 'name') || 'Placemark';
    const description = childText(pm, 'description').replace(/<[^>]*>/g, ' ').trim();

    const pts = pm.getElementsByTagName('Point');
    for (let i = 0; i < pts.length; i++) {
      const coordEl = pts[i].getElementsByTagName('coordinates')[0];
      const coords = coordEl ? parseCoords(coordEl.textContent ?? '') : [];
      if (coords.length > 0) {
        features.push({
          type: 'Feature',
          properties: {
            name,
            description,
            altitudeMode: childText(pts[i], 'altitudeMode') || 'clampToGround',
            kind: 'kml-point',
          },
          geometry: { type: 'Point', coordinates: coords[0] },
        });
      }
    }

    const lines = pm.getElementsByTagName('LineString');
    for (let i = 0; i < lines.length; i++) {
      const coordEl = lines[i].getElementsByTagName('coordinates')[0];
      const coords = coordEl ? parseCoords(coordEl.textContent ?? '') : [];
      if (coords.length >= 2) {
        features.push({
          type: 'Feature',
          properties: {
            name,
            description,
            altitudeMode: childText(lines[i], 'altitudeMode') || 'clampToGround',
            kind: 'kml-line',
          },
          geometry: { type: 'LineString', coordinates: coords },
        });
      }
    }

    const polys = pm.getElementsByTagName('Polygon');
    for (let i = 0; i < polys.length; i++) {
      const outer = polys[i].getElementsByTagName('outerBoundaryIs')[0];
      const coordEl = outer?.getElementsByTagName('coordinates')[0];
      const ring = coordEl ? parseCoords(coordEl.textContent ?? '') : [];
      if (ring.length >= 3) {
        const first = ring[0];
        const last = ring[ring.length - 1];
        if (first[0] !== last[0] || first[1] !== last[1]) {
          ring.push([first[0], first[1]]);
        }
        features.push({
          type: 'Feature',
          properties: {
            name,
            description,
            altitudeMode: childText(polys[i], 'altitudeMode') || 'clampToGround',
            kind: 'kml-polygon',
          },
          geometry: { type: 'Polygon', coordinates: [ring] },
        });
      }
    }
  }

  return { type: 'FeatureCollection', features };
}
