import * as maplibregl from 'maplibre-gl';

export const AIRSPACE_SOURCE_ID = 'terrazim-airspace';
export const AIRSPACE_EXTRUSION_LAYER_ID = 'terrazim-airspace-extrusion';
export const AIRSPACE_OUTLINE_LAYER_ID = 'terrazim-airspace-outline';
export const AIRSPACE_LAYER_IDS = [
  AIRSPACE_EXTRUSION_LAYER_ID,
  AIRSPACE_OUTLINE_LAYER_ID,
] as const;

export type AirspaceClass = 'ROZ' | 'TFR' | 'LZ' | 'CLASS_D' | 'CORRIDOR';

export interface AirspaceCylinderSpec {
  id: string;
  name: string;
  airspaceClass: 'ROZ' | 'TFR' | 'LZ' | 'CLASS_D';
  center: [number, number];
  radiusM: number;
  floorM: number;
  ceilingM: number;
  color?: string;
  note?: string;
}

export interface AirspaceCorridorSpec {
  id: string;
  name: string;
  path: Array<[number, number]>;
  halfWidthM: number;
  floorM: number;
  ceilingM: number;
  color?: string;
  note?: string;
}

const DEFAULT_COLORS: Record<AirspaceClass, string> = {
  ROZ: '#f59e0b',
  TFR: '#ef5350',
  LZ: '#2fd180',
  CLASS_D: '#38bdf8',
  CORRIDOR: '#a855f7',
};

function offsetLonLat(
  origin: [number, number],
  eastM: number,
  northM: number,
): [number, number] {
  const latRad = (origin[1] * Math.PI) / 180;
  const dLat = northM / 111_132.92;
  const dLon = eastM / Math.max(1000, 111_412.84 * Math.cos(latRad));
  return [origin[0] + dLon, origin[1] + dLat];
}

/**
 * Generates a 48-vertex geodesic cylinder footprint polygon suitable for
 * MapLibre `fill-extrusion` 3D airspace rendering (`floor_m` .. `ceiling_m`).
 */
export function createAirspaceCylinder(spec: AirspaceCylinderSpec): GeoJSON.Feature<GeoJSON.Polygon> {
  const vertices = 48;
  const ring: Array<[number, number]> = [];
  for (let i = 0; i <= vertices; i++) {
    const theta = (i / vertices) * Math.PI * 2;
    ring.push(
      offsetLonLat(
        spec.center,
        Math.sin(theta) * spec.radiusM,
        Math.cos(theta) * spec.radiusM,
      ),
    );
  }
  return {
    type: 'Feature',
    properties: {
      id: spec.id,
      name: spec.name,
      airspace_class: spec.airspaceClass,
      floor_m: Math.max(0, spec.floorM),
      ceiling_m: Math.max(spec.floorM + 10, spec.ceilingM),
      radius_m: spec.radiusM,
      color: spec.color ?? DEFAULT_COLORS[spec.airspaceClass],
      note: spec.note ?? '',
    },
    geometry: {
      type: 'Polygon',
      coordinates: [ring],
    },
  };
}

/**
 * Generates an extruded flight corridor polygon around a multi-segment path.
 */
export function createAirspaceCorridor(spec: AirspaceCorridorSpec): GeoJSON.Feature<GeoJSON.Polygon> {
  const pts = spec.path;
  if (pts.length < 2) {
    return createAirspaceCylinder({
      id: spec.id,
      name: spec.name,
      airspaceClass: 'ROZ',
      center: pts[0] ?? [0, 0],
      radiusM: spec.halfWidthM,
      floorM: spec.floorM,
      ceilingM: spec.ceilingM,
      color: spec.color ?? DEFAULT_COLORS.CORRIDOR,
      note: spec.note,
    });
  }

  const leftSide: Array<[number, number]> = [];
  const rightSide: Array<[number, number]> = [];

  for (let i = 0; i < pts.length; i++) {
    const prev = pts[Math.max(0, i - 1)];
    const next = pts[Math.min(pts.length - 1, i + 1)];
    const latRad = (pts[i][1] * Math.PI) / 180;
    const mPerLon = Math.max(1000, 111_412.84 * Math.cos(latRad));
    const dx = (next[0] - prev[0]) * mPerLon;
    const dy = (next[1] - prev[1]) * 111_132.92;
    const len = Math.max(1e-3, Math.hypot(dx, dy));
    // Perpendicular unit normal (left = (-dy, dx))
    const nx = -dy / len;
    const ny = dx / len;
    leftSide.push(offsetLonLat(pts[i], nx * spec.halfWidthM, ny * spec.halfWidthM));
    rightSide.push(offsetLonLat(pts[i], -nx * spec.halfWidthM, -ny * spec.halfWidthM));
  }

  const ring: Array<[number, number]> = [...leftSide, ...rightSide.reverse(), leftSide[0]];
  return {
    type: 'Feature',
    properties: {
      id: spec.id,
      name: spec.name,
      airspace_class: 'CORRIDOR',
      floor_m: Math.max(0, spec.floorM),
      ceiling_m: Math.max(spec.floorM + 10, spec.ceilingM),
      half_width_m: spec.halfWidthM,
      color: spec.color ?? DEFAULT_COLORS.CORRIDOR,
      note: spec.note ?? '',
    },
    geometry: {
      type: 'Polygon',
      coordinates: [ring],
    },
  };
}

/**
 * Synthesizes 2 realistic default tactical airspace volumes anchored inside the active
 * region (a 3D ROZ UAS/Medevac cylinder + an elevated ingress flight corridor).
 */
export function buildDefaultRegionAirspace(
  center: [number, number],
  bounds: [number, number, number, number],
  region?: string,
): GeoJSON.FeatureCollection<GeoJSON.Polygon> {
  const [minLon, minLat, maxLon, maxLat] = bounds;
  const spanLon = Math.max(0.02, maxLon - minLon);
  const spanLat = Math.max(0.02, maxLat - minLat);
  const labelPrefix =
    region && region !== 'us-ca-yosemite'
      ? region.toUpperCase()
      : 'YOSEMITE';

  const rozCenter: [number, number] = [
    center[0] - spanLon * 0.08,
    center[1] - spanLat * 0.04,
  ];
  const corridorStart: [number, number] = [
    minLon + spanLon * 0.16,
    minLat + spanLat * 0.25,
  ];
  const corridorMid: [number, number] = [center[0], center[1] + spanLat * 0.06];
  const corridorEnd: [number, number] = [
    maxLon - spanLon * 0.16,
    maxLat - spanLat * 0.22,
  ];

  const roz = createAirspaceCylinder({
    id: `${labelPrefix.toLowerCase()}-roz-alpha`,
    name: `${labelPrefix} ROZ-ALPHA (SAR / UAS)`,
    airspaceClass: 'ROZ',
    center: rozCenter,
    radiusM: 850,
    floorM: 0,
    ceilingM: 350,
    note: 'SFC to 350m AGL tactical Restricted Operating Zone',
  });

  const corridor = createAirspaceCorridor({
    id: `${labelPrefix.toLowerCase()}-ingress-corridor`,
    name: `${labelPrefix} Ingress Flight Corridor`,
    path: [corridorStart, corridorMid, corridorEnd],
    halfWidthM: 320,
    floorM: 140,
    ceilingM: 420,
    note: '140m–420m AGL elevated transit corridor',
  });

  return {
    type: 'FeatureCollection',
    features: [roz, corridor],
  };
}

export function attachAirspaceLayers(
  map: maplibregl.Map,
  data: GeoJSON.FeatureCollection<GeoJSON.Polygon>,
  visible = false,
): void {
  if (!map.getSource(AIRSPACE_SOURCE_ID)) {
    map.addSource(AIRSPACE_SOURCE_ID, {
      type: 'geojson',
      data,
    });
  } else {
    (map.getSource(AIRSPACE_SOURCE_ID) as maplibregl.GeoJSONSource).setData(data);
  }

  const vis = visible ? 'visible' : 'none';

  if (!map.getLayer(AIRSPACE_OUTLINE_LAYER_ID)) {
    map.addLayer({
      id: AIRSPACE_OUTLINE_LAYER_ID,
      type: 'line',
      source: AIRSPACE_SOURCE_ID,
      layout: { visibility: vis },
      paint: {
        'line-color': ['coalesce', ['get', 'color'], '#f59e0b'],
        'line-width': 2,
        'line-dasharray': [4, 2],
        'line-opacity': 0.88,
      },
    });
  }

  if (!map.getLayer(AIRSPACE_EXTRUSION_LAYER_ID)) {
    map.addLayer({
      id: AIRSPACE_EXTRUSION_LAYER_ID,
      type: 'fill-extrusion',
      source: AIRSPACE_SOURCE_ID,
      layout: { visibility: vis },
      paint: {
        'fill-extrusion-color': ['coalesce', ['get', 'color'], '#f59e0b'],
        'fill-extrusion-opacity': 0.34,
        'fill-extrusion-base': ['coalesce', ['get', 'floor_m'], 0],
        'fill-extrusion-height': ['coalesce', ['get', 'ceiling_m'], 350],
        'fill-extrusion-vertical-gradient': true,
      },
    });
  }
}
