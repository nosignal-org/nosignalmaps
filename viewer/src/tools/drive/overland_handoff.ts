/**
 * Hybrid Paved-to-Offroad (4x4 High-Clearance) Routing, Elevation Enrichment,
 * and Blocked-Road Detour Edge Collection for NoSignalMaps Drive.
 *
 * Reuses:
 *   - `RoutePlanner`, `buildTrailGraphFromGeoJson`, `parsePrecomputedTrailsGraph`
 *     from `../route_planner`
 *   - `sampleElevationAndSlope` from `../../protocol/terrain_relief_proto`
 *   - `MultiArchiveSzciRouter` and turn-maneuver utilities from `./szci_router`
 *
 * Zero external dependencies and zero `blob:` worker requirements.
 */

import {
  sampleElevationAndSlope,
  type CompareTier,
  type ElevationSample,
} from '../../protocol/terrain_relief_proto';
import {
  buildTrailGraphFromGeoJson,
  parsePrecomputedTrailsGraph,
  RoutePlanner,
  type RouteGraph,
  type RouteGraphEdge,
  type TrailEdgeKind,
  type TrailsGraphV1Json,
} from '../route_planner';
import {
  bearingDeg,
  buildDriveRouteGeoJson,
  classifyTurnAngle,
  formatManeuverText,
  formatOffroadTransitionText,
  haversineMeters,
  isTrackHighwayClass,
  makeRouteEdgeKey,
  MultiArchiveSzciRouter,
  signedAngleDiffDeg,
  type DriveManeuver,
  type DriveRouteResult,
  type DriveTravelMode,
  type DriveWaypoint,
  type ManeuverKind,
  type PlanRouteOptions,
  type RoutedEdgeRecord,
  type RouteGeoJsonLeg,
} from './szci_router';

export interface HybridOverlandOptions {
  /** Maximum distance (m) between an SZCI road node and a trail node to form a trailhead junction. Default: 250 m. */
  junctionSnapRadiusM?: number;
  /** Maximum distance (m) to snap a waypoint onto an open trail node. Default: 1500 m. */
  trailSnapRadiusM?: number;
  /** Maximum distance (m) to snap a waypoint onto the SZCI road graph. Default: 25000 m. */
  roadSnapRadiusM?: number;
  /** Distance threshold (m) under which a point on a road stays on-road unless closer to a trail. Default: 35 m. */
  roadProximityThresholdM?: number;
  /** Average off-road 4x4 speed (km/h) on fire roads / MVUM tracks. Default: 18 km/h. */
  offroadSpeedKph?: number;
  /** Automatically enrich routes with TerraZIM DEM elevation gain / max grade %. Default: true. */
  enrichElevation?: boolean;
  /** DEM compare tier used for elevation sampling. Default: '1m'. */
  compareTier?: CompareTier;
  /** Maximum elevation sample points along the route. Default: 64. */
  elevationMaxSamples?: number;
}

export interface OverlandTrailStats {
  nodeCount: number;
  edgeCount: number;
  closedFilteredCount: number;
  ready: boolean;
}

export interface TrailheadJunction {
  trailNodeId: number;
  trailCoord: [number, number];
  roadCoord: [number, number];
  junctionGapM: number;
  trailDistM: number;
  trailName: string;
}

export interface ElevationEnrichOptions {
  maxSamples?: number;
  preferredZoom?: number;
  sampler?: (
    lon: number,
    lat: number,
    tier: CompareTier,
    zoom: number,
  ) => Promise<ElevationSample>;
}

const DEFAULT_OVERLAND_OPTIONS: Required<HybridOverlandOptions> = {
  junctionSnapRadiusM: 250,
  trailSnapRadiusM: 1500,
  roadSnapRadiusM: 25_000,
  roadProximityThresholdM: 35,
  offroadSpeedKph: 18,
  enrichElevation: true,
  compareTier: '1m',
  elevationMaxSamples: 64,
};

function isTruthyFlag(val: unknown): boolean {
  if (val === true || val === 1) return true;
  if (typeof val === 'string') {
    const s = val.trim().toLowerCase();
    return s === 'true' || s === '1' || s === 'yes';
  }
  return false;
}

function isFalsyMotorized(val: unknown): boolean {
  if (val === false || val === 0) return true;
  if (typeof val === 'string') {
    const s = val.trim().toLowerCase();
    return s === 'false' || s === '0' || s === 'no' || s === 'private' || s === 'none';
  }
  return false;
}

/**
 * Checks whether a trail/MVUM GeoJSON feature is closed or prohibited for 4x4 overland travel.
 * Excludes USFS Maintenance Level-1 closed roads (`level1_closed`), seasonal MVUM closures
 * (`out_of_season`), explicitly closed/private access roads, and non-motorized exclusions.
 */
export function isTrailFeatureClosedForOverland(props: Record<string, unknown> | null | undefined): boolean {
  if (!props) return false;
  if (isTruthyFlag(props.level1_closed)) return true;
  if (isTruthyFlag(props.out_of_season)) return true;
  if (isTruthyFlag(props.closed)) return true;

  const status = typeof props.status === 'string' ? props.status.trim().toLowerCase() : '';
  if (status === 'closed' || status === 'out_of_season' || status === 'out-of-season') return true;

  const access = typeof props.access === 'string' ? props.access.trim().toLowerCase() : '';
  if (access === 'no' || access === 'closed' || access === 'private') return true;

  if (props.motorized !== undefined && isFalsyMotorized(props.motorized)) return true;
  if (props.motor_vehicle !== undefined && isFalsyMotorized(props.motor_vehicle)) return true;

  const maint = typeof props.maint_level === 'string' ? props.maint_level.trim().toLowerCase() : '';
  if (maint.includes('level 1') || maint.includes('basic custodial') || maint === '1') return true;

  return false;
}

/**
 * Filters a Trails/MVUM GeoJSON FeatureCollection down to legal, open motorized/4x4 trails
 * (`fire_road` or `trail`, excluding Level-1 closed, out-of-season, and highway features).
 */
export function filterOpenMotorizedTrailsGeoJson(
  fc: GeoJSON.FeatureCollection,
): { filtered: GeoJSON.FeatureCollection; excludedCount: number } {
  const kept: GeoJSON.Feature[] = [];
  let excludedCount = 0;

  for (const feat of fc.features ?? []) {
    if (!feat?.geometry) continue;
    if (feat.geometry.type !== 'LineString' && feat.geometry.type !== 'MultiLineString') continue;
    const props = (feat.properties ?? {}) as Record<string, unknown>;
    const rawKind = typeof props.kind === 'string' ? props.kind.trim().toLowerCase() : '';
    if (rawKind === 'highway') {
      continue;
    }
    if (isTrailFeatureClosedForOverland(props)) {
      excludedCount++;
      continue;
    }
    kept.push(feat);
  }

  return {
    filtered: { type: 'FeatureCollection', features: kept },
    excludedCount,
  };
}

/**
 * Collects canonical edge keys ahead of `distAlongM` within `[distAlongM, distAlongM + lookaheadM]`
 * so a 1-tap `Detour / Road Blocked` button can blacklist upcoming road/trail edges and force an alternate route.
 */
export function collectUpcomingEdgeKeys(
  route: DriveRouteResult,
  distAlongM: number,
  lookaheadM = 400,
): string[] {
  const winStart = Math.max(0, Number.isFinite(distAlongM) ? distAlongM : 0);
  const spanM = Math.max(50, Number.isFinite(lookaheadM) ? lookaheadM : 400);
  const winEnd = winStart + spanM;

  const keys: string[] = [];
  const seen = new Set<string>();
  const pushKey = (key: string) => {
    if (key && !seen.has(key)) {
      seen.add(key);
      keys.push(key);
    }
  };

  if (route.edges && route.edges.length > 0) {
    let accum = 0;
    for (const edge of route.edges) {
      const len = Math.max(
        edge.distM,
        haversineMeters(edge.fromCoord[1], edge.fromCoord[0], edge.toCoord[1], edge.toCoord[0]),
      );
      const eStart = accum;
      const eEnd = accum + len;
      accum = eEnd;
      if (eEnd > winStart + 5 && eStart < winEnd) {
        pushKey(edge.edgeKey ?? makeRouteEdgeKey(edge.fromCoord, edge.toCoord));
      }
      if (eStart >= winEnd) break;
    }
    if (keys.length > 0) return keys;
  }

  // Fallback for routes without explicit edge records: derive keys from coordinate segments
  const coords = route.coordinates;
  let accum = 0;
  for (let i = 0; i < coords.length - 1; i++) {
    const a = coords[i];
    const b = coords[i + 1];
    const len = haversineMeters(a[1], a[0], b[1], b[0]);
    if (len < 0.01) continue;
    const sStart = accum;
    const sEnd = accum + len;
    accum = sEnd;
    if (sEnd > winStart + 5 && sStart < winEnd) {
      pushKey(makeRouteEdgeKey(a, b));
    }
    if (sStart >= winEnd) break;
  }

  return keys;
}

/**
 * Samples up to ~64 evenly-spaced points along `route.coordinates` via TerraZIM's
 * `sampleElevationAndSlope()` and populates `ascentM`, `descentM`, `maxGradePct`,
 * `minElevM`, and `maxElevM`.
 *
 * Gracefully returns `route` unmodified if no TerraZIM DEM is registered or fewer
 * than 2 valid elevation samples are returned.
 */
export async function enrichRouteWithElevation(
  route: DriveRouteResult,
  compareTier: CompareTier = '1m',
  options?: ElevationEnrichOptions,
): Promise<DriveRouteResult> {
  const coords = route.coordinates;
  if (!coords || coords.length < 2) return route;

  const cumDists: number[] = [0];
  let totalDistM = 0;
  for (let i = 1; i < coords.length; i++) {
    totalDistM += haversineMeters(coords[i - 1][1], coords[i - 1][0], coords[i][1], coords[i][0]);
    cumDists.push(totalDistM);
  }
  if (totalDistM < 1) return route;

  const maxSamples = Math.max(2, Math.min(128, Math.round(options?.maxSamples ?? 64)));
  const preferredZoom = options?.preferredZoom ?? 14;
  const sampler = options?.sampler ?? sampleElevationAndSlope;

  const targetCount = Math.min(maxSamples, Math.max(2, Math.ceil(totalDistM / 60) + 1));
  const samplePts: Array<{ lon: number; lat: number; distM: number }> = [];

  let segIdx = 0;
  for (let s = 0; s < targetCount; s++) {
    const targetD = s === targetCount - 1 ? totalDistM : (s / (targetCount - 1)) * totalDistM;
    while (segIdx < coords.length - 2 && cumDists[segIdx + 1] < targetD) {
      segIdx++;
    }
    const d0 = cumDists[segIdx];
    const d1 = cumDists[segIdx + 1];
    const segLen = d1 - d0;
    const t = segLen > 1e-6 ? Math.max(0, Math.min(1, (targetD - d0) / segLen)) : 0;
    const p0 = coords[segIdx];
    const p1 = coords[segIdx + 1];
    samplePts.push({
      lon: p0[0] + (p1[0] - p0[0]) * t,
      lat: p0[1] + (p1[1] - p0[1]) * t,
      distM: targetD,
    });
  }

  const samples = await Promise.all(
    samplePts.map(async (pt) => {
      try {
        return await sampler(pt.lon, pt.lat, compareTier, preferredZoom);
      } catch {
        return { elevM: null, slopeDeg: null, tier: 'none' as const, tileZoom: 0 };
      }
    }),
  );

  const valid: Array<{ elevM: number; distM: number }> = [];
  for (let i = 0; i < samples.length; i++) {
    const e = samples[i]?.elevM;
    if (e !== null && e !== undefined && Number.isFinite(e) && e > -9000) {
      valid.push({ elevM: e, distM: samplePts[i].distM });
    }
  }

  if (valid.length < 2) {
    return route;
  }

  let ascentM = 0;
  let descentM = 0;
  let maxGradePct = 0;
  let minElevM = Infinity;
  let maxElevM = -Infinity;
  const minGradeSpanM = totalDistM >= 50 ? 5 : 1;

  for (let i = 0; i < valid.length; i++) {
    const e = valid[i].elevM;
    if (e < minElevM) minElevM = e;
    if (e > maxElevM) maxElevM = e;
    if (i > 0) {
      const dz = e - valid[i - 1].elevM;
      const ds = valid[i].distM - valid[i - 1].distM;
      if (dz > 0) ascentM += dz;
      else descentM += -dz;
      if (ds >= minGradeSpanM) {
        const gradePct = (Math.abs(dz) / ds) * 100;
        if (gradePct > maxGradePct) maxGradePct = gradePct;
      }
    }
  }

  return {
    ...route,
    ascentM: Math.round(ascentM),
    descentM: Math.round(descentM),
    maxGradePct: Number(maxGradePct.toFixed(1)),
    minElevM: Math.round(minElevM),
    maxElevM: Math.round(maxElevM),
  };
}

class MinHeap<T> {
  private items: Array<{ f: number; val: T }> = [];
  get size(): number {
    return this.items.length;
  }
  push(f: number, val: T): void {
    this.items.push({ f, val });
    let i = this.items.length - 1;
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (this.items[p].f <= this.items[i].f) break;
      const tmp = this.items[p];
      this.items[p] = this.items[i];
      this.items[i] = tmp;
      i = p;
    }
  }
  pop(): T | undefined {
    const n = this.items.length;
    if (n === 0) return undefined;
    const top = this.items[0].val;
    const last = this.items.pop()!;
    if (n > 1) {
      this.items[0] = last;
      let i = 0;
      while (true) {
        const l = i * 2 + 1;
        const r = l + 1;
        let sm = i;
        if (l < this.items.length && this.items[l].f < this.items[sm].f) sm = l;
        if (r < this.items.length && this.items[r].f < this.items[sm].f) sm = r;
        if (sm === i) break;
        const tmp = this.items[i];
        this.items[i] = this.items[sm];
        this.items[sm] = tmp;
        i = sm;
      }
    }
    return top;
  }
}

interface InternalSubLeg {
  isOffroad: boolean;
  coords: Array<[number, number]>;
  edges: RoutedEdgeRecord[];
  maneuvers: DriveManeuver[];
  distanceM: number;
  durationS: number;
  roads: string[];
  archivesUsed: string[];
  pops: number;
}

interface TrailPathResult {
  nodeIds: number[];
  edges: RouteGraphEdge[];
  distanceM: number;
  durationS: number;
  pops: number;
}

function isAllowedOffroadKind(kind: TrailEdgeKind): boolean {
  return kind === 'fire_road' || kind === 'trail';
}

function edgeOffroadSpeedMps(kind: TrailEdgeKind, baseKph: number): number {
  const kph = kind === 'fire_road' ? baseKph : Math.max(8, baseKph * 0.78);
  return (kph * 1000) / 3600;
}

function edgeOffroadPenalty(kind: TrailEdgeKind): number {
  return kind === 'fire_road' ? 1.0 : 1.15;
}

function displayTrailName(edge: RouteGraphEdge): string {
  const trimmed = edge.name.trim();
  if (trimmed) return trimmed;
  return edge.kind === 'fire_road' ? 'Forest Road' : '4x4 Trail';
}

function trailEdgeAvoided(
  graph: RouteGraph,
  edge: RouteGraphEdge,
  avoid?: ReadonlySet<string>,
): boolean {
  if (!avoid || avoid.size === 0) return false;
  const a = graph.nodes[edge.u];
  const b = graph.nodes[edge.v];
  if (!a || !b) return false;
  return avoid.has(makeRouteEdgeKey(a, b)) || avoid.has(makeRouteEdgeKey(b, a));
}

function synthesizeTrailLeg(
  graph: RouteGraph,
  path: TrailPathResult,
  opts: {
    prependCoord?: [number, number];
    appendCoord?: [number, number];
    baseSpeedKph: number;
    startKind: 'depart' | 'offroad-transition';
    destLabel?: string;
    includeArrive: boolean;
  },
): InternalSubLeg {
  const coords: Array<[number, number]> = [];
  const edgeRecords: RoutedEdgeRecord[] = [];
  const roads: string[] = [];

  const firstNodeCoord = graph.nodes[path.nodeIds[0]];
  if (
    opts.prependCoord &&
    haversineMeters(opts.prependCoord[1], opts.prependCoord[0], firstNodeCoord[1], firstNodeCoord[0]) > 1
  ) {
    coords.push([opts.prependCoord[0], opts.prependCoord[1]]);
  }
  coords.push([firstNodeCoord[0], firstNodeCoord[1]]);

  const firstTrailName =
    path.edges.length > 0 ? displayTrailName(path.edges[0]) : '4x4 Trail';

  // Optional bridge edge from prependCoord (e.g. trailhead road node) onto first trail node
  if (coords.length === 2) {
    const gapD = haversineMeters(coords[0][1], coords[0][0], coords[1][1], coords[1][0]);
    const gapDur = gapD / edgeOffroadSpeedMps('fire_road', opts.baseSpeedKph);
    edgeRecords.push({
      fromCoord: coords[0],
      toCoord: coords[1],
      distM: gapD,
      durationS: gapDur,
      roadName: firstTrailName,
      classAccess: 15,
      highwayClass: 15,
      coordStartIdx: 0,
      coordEndIdx: 1,
      archiveId: 'trails',
      edgeKey: makeRouteEdgeKey(coords[0], coords[1]),
      isOffroad: true,
    });
  }

  for (let i = 0; i < path.edges.length; i++) {
    const e = path.edges[i];
    const fromN = path.nodeIds[i];
    const toN = path.nodeIds[i + 1];
    const fromC = graph.nodes[fromN];
    const toC = graph.nodes[toN];
    const name = displayTrailName(e);
    if (name && roads[roads.length - 1] !== name) roads.push(name);

    const coordStartIdx = coords.length - 1;
    coords.push([toC[0], toC[1]]);
    const coordEndIdx = coords.length - 1;
    const distM = e.distM > 0 ? e.distM : haversineMeters(fromC[1], fromC[0], toC[1], toC[0]);
    const durS = distM / edgeOffroadSpeedMps(e.kind, opts.baseSpeedKph);

    edgeRecords.push({
      fromCoord: [fromC[0], fromC[1]],
      toCoord: [toC[0], toC[1]],
      distM,
      durationS: durS,
      roadName: name,
      classAccess: e.kind === 'fire_road' ? 14 : 15,
      highwayClass: e.kind === 'fire_road' ? 14 : 15,
      coordStartIdx,
      coordEndIdx,
      archiveId: 'trails',
      edgeKey: makeRouteEdgeKey(fromC, toC),
      isOffroad: true,
    });
  }

  const lastCoord = coords[coords.length - 1];
  if (
    opts.appendCoord &&
    haversineMeters(lastCoord[1], lastCoord[0], opts.appendCoord[1], opts.appendCoord[0]) > 1
  ) {
    const startIdx = coords.length - 1;
    coords.push([opts.appendCoord[0], opts.appendCoord[1]]);
    const tailD = haversineMeters(lastCoord[1], lastCoord[0], opts.appendCoord[1], opts.appendCoord[0]);
    const tailDur = tailD / edgeOffroadSpeedMps('trail', opts.baseSpeedKph);
    const tailName = roads[roads.length - 1] ?? firstTrailName;
    edgeRecords.push({
      fromCoord: lastCoord,
      toCoord: [opts.appendCoord[0], opts.appendCoord[1]],
      distM: tailD,
      durationS: tailDur,
      roadName: tailName,
      classAccess: 15,
      highwayClass: 15,
      coordStartIdx: startIdx,
      coordEndIdx: coords.length - 1,
      archiveId: 'trails',
      edgeKey: makeRouteEdgeKey(lastCoord, opts.appendCoord),
      isOffroad: true,
    });
  }

  let totalDistM = 0;
  let totalDurS = 0;
  for (const er of edgeRecords) {
    totalDistM += er.distM;
    totalDurS += er.durationS;
  }

  // Synthesize turn-by-turn maneuvers along trail edges
  const maneuvers: DriveManeuver[] = [];
  if (edgeRecords.length > 0) {
    const first = edgeRecords[0];
    const b0 = bearingDeg(first.fromCoord[1], first.fromCoord[0], first.toCoord[1], first.toCoord[0]);
    const startInstruction =
      opts.startKind === 'offroad-transition'
        ? formatOffroadTransitionText('enter-trail', first.roadName)
        : formatManeuverText('depart', first.roadName, b0);

    maneuvers.push({
      index: 0,
      kind: opts.startKind,
      instruction: startInstruction,
      roadName: first.roadName,
      distanceM: first.distM,
      durationS: first.durationS,
      cumulativeDistM: 0,
      coordIdx: first.coordStartIdx,
      lon: coords[first.coordStartIdx][0],
      lat: coords[first.coordStartIdx][1],
      bearingAfterDeg: b0,
      highwayClass: first.highwayClass,
    });

    let cumDist = first.distM;
    let distSinceLastTurn = first.distM;

    for (let i = 1; i < edgeRecords.length; i++) {
      const prev = edgeRecords[i - 1];
      const cur = edgeRecords[i];
      const bIn = bearingDeg(prev.fromCoord[1], prev.fromCoord[0], prev.toCoord[1], prev.toCoord[0]);
      const bOut = bearingDeg(cur.fromCoord[1], cur.fromCoord[0], cur.toCoord[1], cur.toCoord[0]);
      const delta = signedAngleDiffDeg(bIn, bOut);
      const turnKind = classifyTurnAngle(delta);

      const nameChanged =
        Boolean(cur.roadName) &&
        Boolean(prev.roadName) &&
        cur.roadName.toLowerCase() !== prev.roadName.toLowerCase();

      let emitKind: ManeuverKind | null = null;
      if (nameChanged && Math.abs(delta) >= 18) {
        emitKind = turnKind !== 'continue' ? turnKind : 'continue';
      } else if (nameChanged) {
        emitKind = 'continue';
      } else if (turnKind !== 'continue' && Math.abs(delta) >= 52 && distSinceLastTurn >= 45) {
        // Avoid noisy switchback callouts on closely spaced vertices of the same named trail
        emitKind = turnKind;
      }

      if (emitKind) {
        const pt = coords[cur.coordStartIdx];
        maneuvers.push({
          index: maneuvers.length,
          kind: emitKind,
          instruction: formatManeuverText(emitKind, cur.roadName, bOut),
          roadName: cur.roadName,
          distanceM: cur.distM,
          durationS: cur.durationS,
          cumulativeDistM: cumDist,
          coordIdx: cur.coordStartIdx,
          lon: pt[0],
          lat: pt[1],
          bearingAfterDeg: bOut,
          highwayClass: cur.highwayClass,
        });
        distSinceLastTurn = cur.distM;
      } else {
        const last = maneuvers[maneuvers.length - 1];
        last.distanceM += cur.distM;
        last.durationS += cur.durationS;
        distSinceLastTurn += cur.distM;
      }
      cumDist += cur.distM;
    }

    if (opts.includeArrive) {
      const endPt = coords[coords.length - 1];
      const destLabel = opts.destLabel ?? 'Destination';
      maneuvers.push({
        index: maneuvers.length,
        kind: 'arrive',
        instruction: formatManeuverText('arrive', destLabel, 0),
        roadName: destLabel,
        distanceM: 0,
        durationS: 0,
        cumulativeDistM: cumDist,
        coordIdx: coords.length - 1,
        lon: endPt[0],
        lat: endPt[1],
        bearingAfterDeg: 0,
        highwayClass: 0,
      });
    }
  } else if (coords.length > 0 && opts.includeArrive) {
    const endPt = coords[coords.length - 1];
    const destLabel = opts.destLabel ?? 'Destination';
    maneuvers.push({
      index: 0,
      kind: 'arrive',
      instruction: formatManeuverText('arrive', destLabel, 0),
      roadName: destLabel,
      distanceM: 0,
      durationS: 0,
      cumulativeDistM: 0,
      coordIdx: coords.length - 1,
      lon: endPt[0],
      lat: endPt[1],
      bearingAfterDeg: 0,
      highwayClass: 0,
    });
  }

  return {
    isOffroad: true,
    coords,
    edges: edgeRecords,
    maneuvers,
    distanceM: totalDistM,
    durationS: totalDurS,
    roads,
    archivesUsed: ['trails'],
    pops: path.pops,
  };
}

/**
 * Splits an SZCI-only route in `overland` mode into paved (`<= 14`) and off-road track (`15`)
 * sub-legs when the SZCI graph itself traverses `highway=track` edges without an external trail pack.
 */
function splitSzciRouteByTrackSegments(route: DriveRouteResult): DriveRouteResult {
  const edges = route.edges;
  if (!edges || edges.length === 0) return route;
  const hasTrack = edges.some((e) => isTrackHighwayClass(e.highwayClass));
  if (!hasTrack) return route;

  const coords = route.coordinates;
  const geoLegs: RouteGeoJsonLeg[] = [];
  let offroadDistM = 0;

  let runIsOffroad = isTrackHighwayClass(edges[0].highwayClass);
  let runCoords: Array<[number, number]> = [];
  let runDistM = 0;
  let runDurS = 0;

  const flushRun = () => {
    if (runCoords.length >= 2) {
      geoLegs.push({
        coordinates: runCoords,
        isOffroad: runIsOffroad,
        distanceM: runDistM,
        durationS: runDurS,
      });
    }
  };

  const updatedEdges: RoutedEdgeRecord[] = edges.map((e, idx) => {
    const isOff = isTrackHighwayClass(e.highwayClass);
    if (isOff) offroadDistM += e.distM;
    const segPts = coords.slice(e.coordStartIdx, e.coordEndIdx + 1);
    if (idx === 0) {
      runIsOffroad = isOff;
      runCoords = segPts.map(([lon, lat]) => [lon, lat]);
      runDistM = e.distM;
      runDurS = e.durationS;
    } else if (isOff === runIsOffroad) {
      runCoords.push(...segPts.slice(1).map(([lon, lat]): [number, number] => [lon, lat]));
      runDistM += e.distM;
      runDurS += e.durationS;
    } else {
      flushRun();
      runIsOffroad = isOff;
      runCoords = segPts.map(([lon, lat]) => [lon, lat]);
      runDistM = e.distM;
      runDurS = e.durationS;
    }
    return { ...e, isOffroad: isOff };
  });
  flushRun();

  // Inject 'offroad-transition' maneuvers at paved <-> track transitions
  const maneuvers: DriveManeuver[] = [];
  const origManeuvers = route.maneuvers;
  const transitionEdges: Array<{ coordIdx: number; cumDistM: number; toOffroad: boolean; roadName: string; bearingDeg: number; highwayClass: number }> = [];
  let cumD = 0;
  for (let i = 0; i < updatedEdges.length; i++) {
    const cur = updatedEdges[i];
    if (i > 0) {
      const prev = updatedEdges[i - 1];
      if (Boolean(cur.isOffroad) !== Boolean(prev.isOffroad)) {
        const b = bearingDeg(cur.fromCoord[1], cur.fromCoord[0], cur.toCoord[1], cur.toCoord[0]);
        transitionEdges.push({
          coordIdx: cur.coordStartIdx,
          cumDistM: cumD,
          toOffroad: Boolean(cur.isOffroad),
          roadName: cur.roadName,
          bearingDeg: b,
          highwayClass: cur.highwayClass,
        });
      }
    }
    cumD += cur.distM;
  }

  let tIdx = 0;
  for (const m of origManeuvers) {
    while (tIdx < transitionEdges.length && transitionEdges[tIdx].cumDistM < m.cumulativeDistM - 5) {
      const tr = transitionEdges[tIdx++];
      const pt = coords[tr.coordIdx] ?? [m.lon, m.lat];
      maneuvers.push({
        index: maneuvers.length,
        kind: 'offroad-transition',
        instruction: formatOffroadTransitionText(tr.toOffroad ? 'enter-trail' : 'return-road', tr.roadName),
        roadName: tr.roadName,
        distanceM: 0,
        durationS: 0,
        cumulativeDistM: tr.cumDistM,
        coordIdx: tr.coordIdx,
        lon: pt[0],
        lat: pt[1],
        bearingAfterDeg: tr.bearingDeg,
        highwayClass: tr.highwayClass,
      });
    }
    if (
      tIdx < transitionEdges.length &&
      Math.abs(transitionEdges[tIdx].cumDistM - m.cumulativeDistM) <= 5 &&
      m.kind !== 'depart' &&
      m.kind !== 'arrive'
    ) {
      const tr = transitionEdges[tIdx++];
      maneuvers.push({
        ...m,
        index: maneuvers.length,
        kind: 'offroad-transition',
        instruction: formatOffroadTransitionText(tr.toOffroad ? 'enter-trail' : 'return-road', tr.roadName || m.roadName),
      });
    } else {
      maneuvers.push({ ...m, index: maneuvers.length });
    }
  }

  return {
    ...route,
    edges: updatedEdges,
    maneuvers,
    geojson: buildDriveRouteGeoJson(geoLegs, route.waypoints, route.travelMode),
    offroadDistM: Math.round(offroadDistM),
    hasOffroadLeg: offroadDistM > 0,
  };
}

function subLegFromPavedRoute(
  paved: DriveRouteResult,
  opts: {
    startAsReturnToRoad: boolean;
    includeArrive: boolean;
  },
): InternalSubLeg {
  const rawManeuvers = paved.maneuvers.map((m) => ({ ...m }));
  const maneuvers: DriveManeuver[] = [];

  for (let i = 0; i < rawManeuvers.length; i++) {
    const m = rawManeuvers[i];
    if (!opts.includeArrive && m.kind === 'arrive') continue;
    if (i === 0 && opts.startAsReturnToRoad && m.kind === 'depart') {
      maneuvers.push({
        ...m,
        kind: 'offroad-transition',
        instruction: formatOffroadTransitionText('return-road', m.roadName),
      });
    } else {
      maneuvers.push(m);
    }
  }

  return {
    isOffroad: false,
    coords: paved.coordinates.map(([lon, lat]) => [lon, lat]),
    edges: (paved.edges ?? []).map((e) => ({ ...e, isOffroad: false })),
    maneuvers,
    distanceM: paved.distanceM,
    durationS: paved.durationS,
    roads: [...paved.roads],
    archivesUsed: [...paved.archivesUsed],
    pops: paved.pops,
  };
}

/**
 * Wraps `MultiArchiveSzciRouter` (paved road `SZCI v3` network) and `RoutePlanner`
 * (USFS MVUM + OSM trail graph) to deliver seamless hybrid Paved <-> 4x4 High-Clearance
 * overland routing, TerraZIM DEM elevation enrichment, and blocked-road detour avoidance.
 */
export class HybridOverlandRouter {
  public readonly szciRouter: MultiArchiveSzciRouter;
  public readonly trailPlanner: RoutePlanner;

  private options: Required<HybridOverlandOptions>;
  private rawTrailFeatures: GeoJSON.Feature[] = [];
  private closedFilteredCount = 0;
  private avoidedTrailEdges = new Set<string>();

  constructor(szciRouter?: MultiArchiveSzciRouter, options?: HybridOverlandOptions) {
    this.szciRouter = szciRouter ?? new MultiArchiveSzciRouter();
    this.trailPlanner = new RoutePlanner();
    this.options = { ...DEFAULT_OVERLAND_OPTIONS, ...(options ?? {}) };
  }

  get isReady(): boolean {
    return this.szciRouter.isReady || this.hasTrails();
  }

  setOptions(opts: Partial<HybridOverlandOptions>): void {
    this.options = { ...this.options, ...opts };
  }

  getOptions(): Required<HybridOverlandOptions> {
    return { ...this.options };
  }

  cancelActive(): void {
    this.szciRouter.cancelActive();
  }

  hasTrails(): boolean {
    const g = this.trailPlanner.getGraph();
    return g.nodes.length > 0 && g.edges.length > 0;
  }

  getTrailStats(): OverlandTrailStats {
    const g = this.trailPlanner.getGraph();
    return {
      nodeCount: g.nodes.length,
      edgeCount: g.edges.length,
      closedFilteredCount: this.closedFilteredCount,
      ready: g.nodes.length > 0 && g.edges.length > 0,
    };
  }

  clearTrails(): void {
    this.rawTrailFeatures = [];
    this.closedFilteredCount = 0;
    this.trailPlanner.setGraph({ snapToleranceM: 20, nodes: [], edges: [], adj: new Map() });
  }

  /**
   * Loads trail data from a mounted `TrailsZimBridge` (GeoJSON and/or precomputed `terrazim.trails-graph.v1`).
   * If GeoJSON contains MVUM closed or out-of-season features, rebuilds the graph strictly from open legal trails.
   */
  setTrailsData(data: {
    geojson?: GeoJSON.FeatureCollection | null;
    precomputedGraph?: TrailsGraphV1Json | null;
    snapToleranceM?: number;
  }): OverlandTrailStats {
    const snapTol = data.snapToleranceM ?? 20;
    this.rawTrailFeatures = [];
    this.closedFilteredCount = 0;

    if (data.geojson && Array.isArray(data.geojson.features) && data.geojson.features.length > 0) {
      const { filtered, excludedCount } = filterOpenMotorizedTrailsGeoJson(data.geojson);
      this.rawTrailFeatures = [...filtered.features];
      this.closedFilteredCount = excludedCount;

      if (excludedCount === 0 && data.precomputedGraph?.schema === 'terrazim.trails-graph.v1') {
        const parsed = parsePrecomputedTrailsGraph(data.precomputedGraph);
        this.trailPlanner.setGraph(parsed);
      } else {
        const built = buildTrailGraphFromGeoJson(filtered, snapTol);
        this.trailPlanner.setGraph(built);
      }
      return this.getTrailStats();
    }

    if (data.precomputedGraph?.schema === 'terrazim.trails-graph.v1') {
      const parsed = parsePrecomputedTrailsGraph(data.precomputedGraph);
      this.trailPlanner.setGraph(parsed);
      return this.getTrailStats();
    }

    this.clearTrails();
    return this.getTrailStats();
  }

  setTrailsGeoJson(fc: GeoJSON.FeatureCollection | null, snapToleranceM = 20): OverlandTrailStats {
    return this.setTrailsData({ geojson: fc, snapToleranceM });
  }

  /** Appends an additional trail pack (e.g. Federal MVUM + OSM Trails) into the combined 4x4 graph. */
  addTrailsGeoJson(fc: GeoJSON.FeatureCollection, snapToleranceM = 20): OverlandTrailStats {
    if (!fc || !Array.isArray(fc.features) || fc.features.length === 0) {
      return this.getTrailStats();
    }
    const { filtered, excludedCount } = filterOpenMotorizedTrailsGeoJson(fc);
    this.rawTrailFeatures.push(...filtered.features);
    this.closedFilteredCount += excludedCount;
    const combined: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: this.rawTrailFeatures,
    };
    const built = buildTrailGraphFromGeoJson(combined, snapToleranceM);
    this.trailPlanner.setGraph(built);
    return this.getTrailStats();
  }

  setPrecomputedTrailsGraph(graph: TrailsGraphV1Json | null): OverlandTrailStats {
    return this.setTrailsData({ precomputedGraph: graph });
  }

  addAvoidedEdges(keys: Iterable<string>): number {
    const keyList = Array.from(keys).filter(Boolean);
    for (const k of keyList) this.avoidedTrailEdges.add(k);
    return this.szciRouter.addAvoidedEdges(keyList);
  }

  clearAvoidedEdges(): void {
    this.avoidedTrailEdges.clear();
    this.szciRouter.clearAvoidedEdges();
  }

  getAvoidedEdges(): ReadonlySet<string> {
    const merged = new Set<string>(this.szciRouter.getAvoidedEdges());
    for (const k of this.avoidedTrailEdges) merged.add(k);
    return merged;
  }

  /**
   * 1-tap `Detour / Road Blocked` helper: collects upcoming road/trail edge keys ahead of
   * `distAlongM` within `lookaheadM` and registers them as avoided edges for immediate rerouting.
   */
  avoidUpcomingEdges(route: DriveRouteResult, distAlongM: number, lookaheadM = 400): string[] {
    const keys = collectUpcomingEdgeKeys(route, distAlongM, lookaheadM);
    if (keys.length > 0) {
      this.addAvoidedEdges(keys);
    }
    return keys;
  }

  private resolveAvoidSet(extra?: ReadonlySet<string>): ReadonlySet<string> | undefined {
    const base = this.getAvoidedEdges();
    if (base.size === 0 && (!extra || extra.size === 0)) return undefined;
    if (!extra || extra.size === 0) return base;
    if (base.size === 0) return extra;
    const merged = new Set<string>(base);
    for (const k of extra) merged.add(k);
    return merged;
  }

  private findNearestTrailNode(
    lat: number,
    lon: number,
    maxRadiusM: number,
    avoid?: ReadonlySet<string>,
  ): { nodeId: number; distM: number; coord: [number, number] } | null {
    const graph = this.trailPlanner.getGraph();
    if (graph.nodes.length === 0) return null;

    let bestId = -1;
    let bestDist = maxRadiusM;

    for (let i = 0; i < graph.nodes.length; i++) {
      const adj = graph.adj.get(i);
      if (!adj || adj.length === 0) continue;
      let hasAllowed = false;
      for (const e of adj) {
        if (isAllowedOffroadKind(e.kind) && !trailEdgeAvoided(graph, e, avoid)) {
          hasAllowed = true;
          break;
        }
      }
      if (!hasAllowed) continue;
      const c = graph.nodes[i];
      const d = haversineMeters(lat, lon, c[1], c[0]);
      if (d <= bestDist) {
        bestDist = d;
        bestId = i;
      }
    }

    if (bestId < 0) return null;
    return { nodeId: bestId, distM: bestDist, coord: graph.nodes[bestId] };
  }

  private runTrailAStar(
    startNodeId: number,
    goalNodeId: number,
    avoid?: ReadonlySet<string>,
  ): TrailPathResult | null {
    const graph = this.trailPlanner.getGraph();
    if (startNodeId === goalNodeId) {
      return { nodeIds: [startNodeId], edges: [], distanceM: 0, durationS: 0, pops: 0 };
    }

    const goalPt = graph.nodes[goalNodeId];
    const baseKph = this.options.offroadSpeedKph;
    const maxSpeedMps = edgeOffroadSpeedMps('fire_road', baseKph);

    const gCost = new Map<number, number>([[startNodeId, 0]]);
    const cameFrom = new Map<number, { prev: number; edge: RouteGraphEdge }>();
    const closed = new Set<number>();
    const open = new MinHeap<number>();

    const startPt = graph.nodes[startNodeId];
    open.push(haversineMeters(startPt[1], startPt[0], goalPt[1], goalPt[0]) / maxSpeedMps, startNodeId);

    let pops = 0;
    const popLimit = 120_000;

    while (open.size > 0 && pops < popLimit) {
      const cur = open.pop()!;
      if (cur === goalNodeId) {
        const nodeIds: number[] = [cur];
        const edges: RouteGraphEdge[] = [];
        let distM = 0;
        let durS = 0;
        let walk = cur;
        while (cameFrom.has(walk)) {
          const step = cameFrom.get(walk)!;
          edges.push(step.edge);
          distM += step.edge.distM;
          durS += step.edge.distM / edgeOffroadSpeedMps(step.edge.kind, baseKph);
          nodeIds.push(step.prev);
          walk = step.prev;
        }
        nodeIds.reverse();
        edges.reverse();
        return { nodeIds, edges, distanceM: distM, durationS: durS, pops };
      }
      if (closed.has(cur)) continue;
      closed.add(cur);
      pops++;

      const curG = gCost.get(cur) ?? Infinity;
      for (const edge of graph.adj.get(cur) ?? []) {
        if (!isAllowedOffroadKind(edge.kind)) continue;
        if (trailEdgeAvoided(graph, edge, avoid)) continue;
        const nxt = edge.u === cur ? edge.v : edge.u;
        if (closed.has(nxt)) continue;

        const stepTime = (edge.distM / edgeOffroadSpeedMps(edge.kind, baseKph)) * edgeOffroadPenalty(edge.kind);
        const tent = curG + stepTime;
        if (tent < (gCost.get(nxt) ?? Infinity)) {
          gCost.set(nxt, tent);
          cameFrom.set(nxt, { prev: cur, edge });
          const nxtPt = graph.nodes[nxt];
          const h = haversineMeters(nxtPt[1], nxtPt[0], goalPt[1], goalPt[0]) / maxSpeedMps;
          open.push(tent + h, nxt);
        }
      }
    }

    return null;
  }

  /**
   * Runs Dijkstra from `seedNodeId` across the open trail graph component and finds the best
   * trailhead junctions within `junctionSnapRadiusM` of the `SZCI v3` road network.
   */
  private async findOptimalTrailheads(
    seedNodeId: number,
    otherEndLat: number,
    otherEndLon: number,
    isRoadDest: boolean,
    avoid?: ReadonlySet<string>,
  ): Promise<TrailheadJunction[]> {
    const graph = this.trailPlanner.getGraph();
    const baseKph = this.options.offroadSpeedKph;
    const junctionRadiusM = this.options.junctionSnapRadiusM;

    const costMap = new Map<number, number>([[seedNodeId, 0]]);
    const distMap = new Map<number, number>([[seedNodeId, 0]]);
    const firstEdgeName = new Map<number, string>();
    const open = new MinHeap<number>();
    open.push(0, seedNodeId);

    const visitedOrder: number[] = [];
    const maxComponentNodes = 25_000;

    while (open.size > 0 && visitedOrder.length < maxComponentNodes) {
      const cur = open.pop()!;
      const curCost = costMap.get(cur) ?? Infinity;
      const curDist = distMap.get(cur) ?? 0;
      visitedOrder.push(cur);

      for (const edge of graph.adj.get(cur) ?? []) {
        if (!isAllowedOffroadKind(edge.kind)) continue;
        if (trailEdgeAvoided(graph, edge, avoid)) continue;
        const nxt = edge.u === cur ? edge.v : edge.u;
        const stepCost =
          (edge.distM / edgeOffroadSpeedMps(edge.kind, baseKph)) * edgeOffroadPenalty(edge.kind);
        const tentCost = curCost + stepCost;
        if (tentCost < (costMap.get(nxt) ?? Infinity)) {
          costMap.set(nxt, tentCost);
          distMap.set(nxt, curDist + edge.distM);
          firstEdgeName.set(nxt, displayTrailName(edge));
          open.push(tentCost, nxt);
        }
      }
    }

    // Filter to nodes located near an SZCI routing cell and score by lower-bound total time
    const rawCandidates: Array<{ nodeId: number; lbScore: number; trailDistM: number }> = [];
    for (const nid of visitedOrder) {
      const [lon, lat] = graph.nodes[nid];
      if (!this.szciRouter.hasRoadCellNear(lat, lon, 1)) continue;
      const roadCrowM = haversineMeters(otherEndLat, otherEndLon, lat, lon);
      const tCost = costMap.get(nid) ?? Infinity;
      const lbScore = roadCrowM / 18.0 + tCost; // ~65 km/h road estimate + exact trail time
      rawCandidates.push({ nodeId: nid, lbScore, trailDistM: distMap.get(nid) ?? 0 });
    }

    if (rawCandidates.length === 0) return [];
    rawCandidates.sort((a, b) => a.lbScore - b.lbScore);

    // Prioritize trail endpoints/junctions + spatially thinned intermediate vertices
    const prioritized: typeof rawCandidates = [];
    const keptCoords: Array<[number, number]> = [];
    const thinStepM = Math.max(40, junctionRadiusM * 0.45);

    for (const cand of rawCandidates) {
      const deg = (graph.adj.get(cand.nodeId) ?? []).filter((e) => isAllowedOffroadKind(e.kind)).length;
      const pt = graph.nodes[cand.nodeId];
      const isStructural = deg === 1 || deg >= 3 || cand.nodeId === seedNodeId;
      if (isStructural) {
        prioritized.push(cand);
        keptCoords.push(pt);
      } else {
        let tooClose = false;
        for (let k = keptCoords.length - 1; k >= Math.max(0, keptCoords.length - 24); k--) {
          if (haversineMeters(pt[1], pt[0], keptCoords[k][1], keptCoords[k][0]) < thinStepM) {
            tooClose = true;
            break;
          }
        }
        if (!tooClose) {
          prioritized.push(cand);
          keptCoords.push(pt);
        }
      }
      if (prioritized.length >= 160) break;
    }

    const findWithPavedFilter = async (pavedOnly: boolean): Promise<TrailheadJunction[]> => {
      const found: Array<TrailheadJunction & { score: number; roadKey: string }> = [];
      let bestScore = Infinity;

      for (const cand of prioritized) {
        if (found.length >= 6 && cand.lbScore > bestScore + 120) break;
        const [lon, lat] = graph.nodes[cand.nodeId];
        const snapped = await this.szciRouter.snapNearest(
          lat,
          lon,
          'overland',
          isRoadDest,
          junctionRadiusM,
          pavedOnly,
        );
        if (!snapped) continue;
        const roadLat = snapped[0] / 1e7;
        const roadLon = snapped[1] / 1e7;
        const gapM = haversineMeters(lat, lon, roadLat, roadLon);
        if (gapM > junctionRadiusM) continue;

        const roadCrowM = haversineMeters(otherEndLat, otherEndLon, roadLat, roadLon);
        const tCost = costMap.get(cand.nodeId) ?? 0;
        const score = roadCrowM / 18.0 + tCost + gapM * 0.5;
        if (score < bestScore) bestScore = score;

        const adjEdges = (graph.adj.get(cand.nodeId) ?? []).filter((e) =>
          isAllowedOffroadKind(e.kind),
        );
        const trailName =
          firstEdgeName.get(cand.nodeId) ??
          (adjEdges.length > 0 ? displayTrailName(adjEdges[0]) : '4x4 Trail');

        found.push({
          trailNodeId: cand.nodeId,
          trailCoord: [lon, lat],
          roadCoord: [roadLon, roadLat],
          junctionGapM: gapM,
          trailDistM: cand.trailDistM,
          trailName,
          score,
          roadKey: `${snapped[0]},${snapped[1]}`,
        });
      }

      if (found.length === 0) return [];
      found.sort((a, b) => a.score - b.score);

      const deduped: TrailheadJunction[] = [];
      const seenRoad = new Set<string>();
      for (const item of found) {
        if (seenRoad.has(item.roadKey)) continue;
        seenRoad.add(item.roadKey);
        deduped.push({
          trailNodeId: item.trailNodeId,
          trailCoord: item.trailCoord,
          roadCoord: item.roadCoord,
          junctionGapM: item.junctionGapM,
          trailDistM: item.trailDistM,
          trailName: item.trailName,
        });
        if (deduped.length >= 5) break;
      }
      return deduped;
    };

    // Prefer snapping trailheads to true paved/improved roads (cls <= 14) so overlapping
    // OSM highway=track (cls 15) edges do not mask the real trailhead handoff point.
    const pavedJunctions = await findWithPavedFilter(true);
    if (pavedJunctions.length > 0) return pavedJunctions;
    return findWithPavedFilter(false);
  }

  private isPointOnTrail(
    trailSnap: { nodeId: number; distM: number; coord: [number, number] } | null,
    roadDistM: number,
  ): boolean {
    if (!trailSnap) return false;
    if (!Number.isFinite(roadDistM)) return true;
    const roadThresh = this.options.roadProximityThresholdM;
    if (trailSnap.distM + 5 < roadDistM && roadDistM > roadThresh) return true;
    if (trailSnap.distM <= 80 && roadDistM > Math.max(120, roadThresh * 3)) return true;
    return false;
  }

  private async planSingleOverlandLeg(
    from: DriveWaypoint,
    to: DriveWaypoint,
    isFinalLeg: boolean,
    onProgress?: (status: string) => void,
    avoid?: ReadonlySet<string>,
  ): Promise<InternalSubLeg[] | null> {
    const roadSnapR = this.options.roadSnapRadiusM;
    const trailSnapR = this.options.trailSnapRadiusM;

    const [roadStartSnap, roadEndSnap] = this.szciRouter.isReady
      ? await Promise.all([
          this.szciRouter.snapNearest(from.lat, from.lon, 'overland', false, roadSnapR, true),
          this.szciRouter.snapNearest(to.lat, to.lon, 'overland', true, roadSnapR, true),
        ])
      : [null, null];

    const roadStartDistM = roadStartSnap
      ? haversineMeters(from.lat, from.lon, roadStartSnap[0] / 1e7, roadStartSnap[1] / 1e7)
      : Infinity;
    const roadEndDistM = roadEndSnap
      ? haversineMeters(to.lat, to.lon, roadEndSnap[0] / 1e7, roadEndSnap[1] / 1e7)
      : Infinity;

    const trailStart = this.hasTrails()
      ? this.findNearestTrailNode(from.lat, from.lon, trailSnapR, avoid)
      : null;
    const trailEnd = this.hasTrails()
      ? this.findNearestTrailNode(to.lat, to.lon, trailSnapR, avoid)
      : null;

    const startOnTrail = this.isPointOnTrail(trailStart, roadStartDistM);
    const endOnTrail = this.isPointOnTrail(trailEnd, roadEndDistM);
    const graph = this.trailPlanner.getGraph();

    // Case 1: Both start & end are on the open trail network -> direct trail routing first
    if (startOnTrail && endOnTrail && trailStart && trailEnd) {
      onProgress?.('Routing 4x4 trail network…');
      const directTrail = this.runTrailAStar(trailStart.nodeId, trailEnd.nodeId, avoid);
      if (directTrail) {
        return [
          synthesizeTrailLeg(graph, directTrail, {
            prependCoord: [from.lon, from.lat],
            appendCoord: [to.lon, to.lat],
            baseSpeedKph: this.options.offroadSpeedKph,
            startKind: 'depart',
            destLabel: to.label,
            includeArrive: isFinalLeg,
          }),
        ];
      }

      // Disconnected trail components: bridge via Trail -> Trailhead A -> Paved Road -> Trailhead B -> Trail
      if (this.szciRouter.isReady) {
        onProgress?.('Finding trailhead bridge across road network…');
        const [thStartList, thEndList] = await Promise.all([
          this.findOptimalTrailheads(trailStart.nodeId, to.lat, to.lon, false, avoid),
          this.findOptimalTrailheads(trailEnd.nodeId, from.lat, from.lon, true, avoid),
        ]);
        for (const thA of thStartList.slice(0, 2)) {
          for (const thB of thEndList.slice(0, 2)) {
            const paved = await this.szciRouter.planRoute(
              [
                { lon: thA.roadCoord[0], lat: thA.roadCoord[1], label: thA.trailName },
                { lon: thB.roadCoord[0], lat: thB.roadCoord[1], label: thB.trailName },
              ],
              'overland',
              { onProgress, avoidEdgeKeys: avoid },
            );
            if (!paved) continue;
            const t1 = this.runTrailAStar(trailStart.nodeId, thA.trailNodeId, avoid);
            const t2 = this.runTrailAStar(thB.trailNodeId, trailEnd.nodeId, avoid);
            if (t1 && t2) {
              const pavedStart = paved.coordinates[0];
              const pavedEnd = paved.coordinates[paved.coordinates.length - 1];
              return [
                synthesizeTrailLeg(graph, t1, {
                  prependCoord: [from.lon, from.lat],
                  appendCoord: pavedStart,
                  baseSpeedKph: this.options.offroadSpeedKph,
                  startKind: 'depart',
                  includeArrive: false,
                }),
                subLegFromPavedRoute(paved, {
                  startAsReturnToRoad: true,
                  includeArrive: false,
                }),
                synthesizeTrailLeg(graph, t2, {
                  prependCoord: pavedEnd,
                  appendCoord: [to.lon, to.lat],
                  baseSpeedKph: this.options.offroadSpeedKph,
                  startKind: 'offroad-transition',
                  destLabel: to.label,
                  includeArrive: isFinalLeg,
                }),
              ];
            }
          }
        }
      }
    }

    // Case 2: Paved Road -> Trailhead -> Off-Road 4x4 Trail (classic Ouray -> Camp Bird -> Yankee Boy / Imogene!)
    if (!startOnTrail && endOnTrail && trailEnd && this.szciRouter.isReady) {
      onProgress?.('Finding optimal 4x4 trailhead…');
      const junctions = await this.findOptimalTrailheads(
        trailEnd.nodeId,
        from.lat,
        from.lon,
        true,
        avoid,
      );

      for (const junc of junctions) {
        onProgress?.('Routing paved approach & 4x4 trail…');
        const pavedLeg = await this.szciRouter.planRoute(
          [
            from,
            {
              lon: junc.roadCoord[0],
              lat: junc.roadCoord[1],
              label: junc.trailName || 'Trailhead',
            },
          ],
          'overland',
          { onProgress, avoidEdgeKeys: avoid },
        );
        if (!pavedLeg) continue;

        const trailPath = this.runTrailAStar(junc.trailNodeId, trailEnd.nodeId, avoid);
        if (!trailPath) continue;

        const pavedEndCoord = pavedLeg.coordinates[pavedLeg.coordinates.length - 1];
        const hasPavedTravel = pavedLeg.distanceM > 5 && pavedLeg.coordinates.length >= 2;
        const trailSub = synthesizeTrailLeg(graph, trailPath, {
          prependCoord: hasPavedTravel ? pavedEndCoord : [from.lon, from.lat],
          appendCoord: [to.lon, to.lat],
          baseSpeedKph: this.options.offroadSpeedKph,
          startKind: hasPavedTravel ? 'offroad-transition' : 'depart',
          destLabel: to.label,
          includeArrive: isFinalLeg,
        });

        if (!hasPavedTravel) {
          return [trailSub];
        }
        return [
          subLegFromPavedRoute(pavedLeg, {
            startAsReturnToRoad: false,
            includeArrive: false,
          }),
          trailSub,
        ];
      }
    }

    // Case 3: Off-Road 4x4 Trail -> Trailhead -> Paved Road
    if (startOnTrail && !endOnTrail && trailStart && this.szciRouter.isReady) {
      onProgress?.('Finding trailhead exit to road…');
      const junctions = await this.findOptimalTrailheads(
        trailStart.nodeId,
        to.lat,
        to.lon,
        false,
        avoid,
      );

      for (const junc of junctions) {
        onProgress?.('Routing 4x4 trail & paved return…');
        const trailPath = this.runTrailAStar(trailStart.nodeId, junc.trailNodeId, avoid);
        if (!trailPath) continue;

        const pavedLeg = await this.szciRouter.planRoute(
          [
            {
              lon: junc.roadCoord[0],
              lat: junc.roadCoord[1],
              label: junc.trailName || 'Trailhead',
            },
            to,
          ],
          'overland',
          { onProgress, avoidEdgeKeys: avoid },
        );
        if (!pavedLeg) continue;

        const pavedStartCoord = pavedLeg.coordinates[0];
        const hasPavedTravel = pavedLeg.distanceM > 5 && pavedLeg.coordinates.length >= 2;
        const trailSub = synthesizeTrailLeg(graph, trailPath, {
          prependCoord: [from.lon, from.lat],
          appendCoord: hasPavedTravel ? pavedStartCoord : [to.lon, to.lat],
          baseSpeedKph: this.options.offroadSpeedKph,
          startKind: 'depart',
          destLabel: to.label,
          includeArrive: !hasPavedTravel && isFinalLeg,
        });

        if (!hasPavedTravel) {
          return [trailSub];
        }
        return [
          trailSub,
          subLegFromPavedRoute(pavedLeg, {
            startAsReturnToRoad: true,
            includeArrive: isFinalLeg,
          }),
        ];
      }
    }

    // Case 4: Both points on paved roads -> standard SZCI routing first
    if (this.szciRouter.isReady) {
      const paved = await this.szciRouter.planRoute([from, to], 'overland', {
        onProgress,
        avoidEdgeKeys: avoid,
      });
      if (paved) {
        return [
          subLegFromPavedRoute(paved, {
            startAsReturnToRoad: false,
            includeArrive: isFinalLeg,
          }),
        ];
      }
    }

    // Fallback: if SZCI road routing failed (e.g. disconnected mountain pass) and trails connect them
    if (trailStart && trailEnd) {
      const directTrail = this.runTrailAStar(trailStart.nodeId, trailEnd.nodeId, avoid);
      if (directTrail) {
        return [
          synthesizeTrailLeg(graph, directTrail, {
            prependCoord: [from.lon, from.lat],
            appendCoord: [to.lon, to.lat],
            baseSpeedKph: this.options.offroadSpeedKph,
            startKind: 'depart',
            destLabel: to.label,
            includeArrive: isFinalLeg,
          }),
        ];
      }
    }

    return null;
  }

  /**
   * Plans a route for `'drive' | 'overland' | 'bike' | 'walk'`.
   * - In `'overland'` mode, seamlessly bridges paved `SZCI v3` roads and open 4x4 trails.
   * - In `'drive' | 'bike' | 'walk'` modes, delegates cleanly to `MultiArchiveSzciRouter`.
   * - Enriches resulting routes with TerraZIM DEM elevation telemetry when available.
   */
  async planRoute(
    waypoints: ReadonlyArray<DriveWaypoint>,
    travel: DriveTravelMode = 'drive',
    onProgressOrOpts?: ((status: string) => void) | PlanRouteOptions,
    extraOpts?: PlanRouteOptions,
  ): Promise<DriveRouteResult | null> {
    if (waypoints.length < 2) return null;

    const onProgress =
      typeof onProgressOrOpts === 'function'
        ? onProgressOrOpts
        : (onProgressOrOpts?.onProgress ?? extraOpts?.onProgress);
    const avoidOpt =
      typeof onProgressOrOpts === 'function'
        ? extraOpts?.avoidEdgeKeys
        : (onProgressOrOpts?.avoidEdgeKeys ?? extraOpts?.avoidEdgeKeys);
    const effectiveAvoid = this.resolveAvoidSet(avoidOpt);

    // Non-overland or no trails loaded -> delegate directly to SZCI router
    if (travel !== 'overland' || !this.hasTrails()) {
      const base = await this.szciRouter.planRoute(waypoints, travel, {
        onProgress,
        avoidEdgeKeys: effectiveAvoid,
      });
      if (!base) return null;
      const maybeTagged =
        travel === 'overland' ? splitSzciRouteByTrackSegments(base) : base;
      return this.options.enrichElevation
        ? enrichRouteWithElevation(maybeTagged, this.options.compareTier, {
            maxSamples: this.options.elevationMaxSamples,
          })
        : maybeTagged;
    }

    const t0 = typeof performance !== 'undefined' ? performance.now() : Date.now();
    const allSubLegs: Array<{ sub: InternalSubLeg; stopLabelAfter?: string }> = [];

    for (let i = 0; i < waypoints.length - 1; i++) {
      const isFinalLeg = i === waypoints.length - 2;
      const subs = await this.planSingleOverlandLeg(
        waypoints[i],
        waypoints[i + 1],
        isFinalLeg,
        onProgress,
        effectiveAvoid,
      );
      if (!subs || subs.length === 0) return null;

      for (let s = 0; s < subs.length; s++) {
        allSubLegs.push({
          sub: subs[s],
          stopLabelAfter: !isFinalLeg && s === subs.length - 1 ? waypoints[i + 1].label : undefined,
        });
      }
    }

    // Stitch coordinates, edges, maneuvers, and paved vs off-road GeoJSON features
    const allCoords: Array<[number, number]> = [];
    const allEdges: RoutedEdgeRecord[] = [];
    const allManeuvers: DriveManeuver[] = [];
    const geoLegs: RouteGeoJsonLeg[] = [];
    const roads: string[] = [];
    const archivesUsed: string[] = [];

    let totalDistM = 0;
    let totalDurS = 0;
    let offroadDistM = 0;
    let hasOffroadLeg = false;
    let totalPops = 0;

    for (let idx = 0; idx < allSubLegs.length; idx++) {
      const { sub, stopLabelAfter } = allSubLegs[idx];
      const baseDistM = totalDistM;

      let coordOffset = 0;
      if (allCoords.length === 0) {
        allCoords.push(...sub.coords);
        coordOffset = 0;
      } else if (sub.coords.length > 0) {
        const lastGlobal = allCoords[allCoords.length - 1];
        const firstSub = sub.coords[0];
        if (haversineMeters(lastGlobal[1], lastGlobal[0], firstSub[1], firstSub[0]) <= 0.5) {
          coordOffset = allCoords.length - 1;
          allCoords.push(...sub.coords.slice(1));
        } else {
          coordOffset = allCoords.length;
          allCoords.push(...sub.coords);
        }
      }

      for (const er of sub.edges) {
        allEdges.push({
          ...er,
          coordStartIdx: er.coordStartIdx + coordOffset,
          coordEndIdx: er.coordEndIdx + coordOffset,
        });
      }

      for (let mi = 0; mi < sub.maneuvers.length; mi++) {
        const m = sub.maneuvers[mi];
        // For subsequent waypoint legs, convert repeated 'depart' into 'continue' unless offroad-transition
        let kind = m.kind;
        let instruction = m.instruction;
        if (idx > 0 && mi === 0 && kind === 'depart') {
          kind = 'continue';
          instruction = formatManeuverText('continue', m.roadName, m.bearingAfterDeg);
        }
        allManeuvers.push({
          ...m,
          kind,
          instruction,
          index: allManeuvers.length,
          cumulativeDistM: baseDistM + m.cumulativeDistM,
          coordIdx: Math.min(allCoords.length - 1, m.coordIdx + coordOffset),
        });
      }

      totalDistM += sub.distanceM;
      totalDurS += sub.durationS;
      totalPops += sub.pops;
      if (sub.isOffroad) {
        hasOffroadLeg = true;
        offroadDistM += sub.distanceM;
      }

      // Merge contiguous GeoJSON legs of the same surface type
      const prevGeo = geoLegs[geoLegs.length - 1];
      if (prevGeo && prevGeo.isOffroad === sub.isOffroad && sub.coords.length > 0) {
        const prevLast = prevGeo.coordinates[prevGeo.coordinates.length - 1];
        const firstSub = sub.coords[0];
        if (haversineMeters(prevLast[1], prevLast[0], firstSub[1], firstSub[0]) <= 0.5) {
          prevGeo.coordinates.push(...sub.coords.slice(1));
        } else {
          prevGeo.coordinates.push(...sub.coords);
        }
        prevGeo.distanceM += sub.distanceM;
        prevGeo.durationS += sub.durationS;
      } else {
        geoLegs.push({
          coordinates: sub.coords.map(([lon, lat]) => [lon, lat]),
          isOffroad: sub.isOffroad,
          distanceM: sub.distanceM,
          durationS: sub.durationS,
        });
      }

      for (const r of sub.roads) {
        if (roads[roads.length - 1] !== r) roads.push(r);
      }
      for (const a of sub.archivesUsed) {
        if (!archivesUsed.includes(a)) archivesUsed.push(a);
      }

      if (stopLabelAfter && allCoords.length > 0) {
        const pt = allCoords[allCoords.length - 1];
        allManeuvers.push({
          index: allManeuvers.length,
          kind: 'stop',
          instruction: formatManeuverText('stop', stopLabelAfter, 0),
          roadName: stopLabelAfter,
          distanceM: 0,
          durationS: 0,
          cumulativeDistM: totalDistM,
          coordIdx: allCoords.length - 1,
          lon: pt[0],
          lat: pt[1],
          bearingAfterDeg: 0,
          highwayClass: 0,
        });
      }
    }

    // Ensure sequential maneuver indices
    allManeuvers.forEach((m, i) => {
      m.index = i;
    });

    const computeMs = Math.round(
      (typeof performance !== 'undefined' ? performance.now() : Date.now()) - t0,
    );

    const route: DriveRouteResult = {
      travelMode: 'overland',
      waypoints: [...waypoints],
      coordinates: allCoords,
      distanceM: totalDistM,
      durationS: totalDurS,
      maneuvers: allManeuvers,
      roads,
      archivesUsed,
      computeMs,
      pops: totalPops,
      geojson: buildDriveRouteGeoJson(geoLegs, waypoints, 'overland'),
      offroadDistM: Math.round(offroadDistM),
      hasOffroadLeg,
      edges: allEdges,
    };

    return this.options.enrichElevation
      ? enrichRouteWithElevation(route, this.options.compareTier, {
          maxSamples: this.options.elevationMaxSamples,
        })
      : route;
  }
}
