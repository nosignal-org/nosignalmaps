import { sampleElevationAndSlope, type CompareTier } from '../protocol/terrain_relief_proto';
import type { LosAnalysisResult, LosSamplePoint } from './los_profile';

export type RouteLegMode = 'snap-to-trail' | 'follow-trail' | 'off-trail';
export type TrailEdgeKind = 'trail' | 'fire_road' | 'highway';

export interface TrailsGraphV1Json {
  schema: 'terrazim.trails-graph.v1';
  snap_tolerance_m?: number;
  nodes: Array<[number, number]>;
  edges: Array<[number, number, number, string, string?]>;
}

export interface RouteGraphEdge {
  id: number;
  u: number;
  v: number;
  distM: number;
  kind: TrailEdgeKind;
  name: string;
}

export interface RouteGraph {
  snapToleranceM: number;
  nodes: Array<[number, number]>;
  edges: RouteGraphEdge[];
  adj: Map<number, RouteGraphEdge[]>;
}

export interface RouteWaypoint {
  lon: number;
  lat: number;
  mode?: RouteLegMode;
  label?: string;
}

export interface RouteFilterOptions {
  trails?: boolean;
  fire_roads?: boolean;
  highways?: boolean;
  snapRadiusM?: number;
  avoidSteepAndWater?: boolean;
  maxSlopeDeg?: number;
  compareTier?: CompareTier;
  waterPolygons?: GeoJSON.FeatureCollection;
}

export interface RouteLegSummary {
  index: number;
  mode: RouteLegMode;
  distanceM: number;
  durationMin: number;
  ascentM: number;
  descentM: number;
  maxSlopeDeg: number;
  snappedToTrail: boolean;
  trailNames: string[];
}

export interface RoutePlanResult {
  coordinates: Array<[number, number]>;
  distanceKm: number;
  distanceMi: number;
  durationMin: number;
  ascentM: number;
  descentM: number;
  maxSlopeDeg: number;
  legs: RouteLegSummary[];
  samples: LosSamplePoint[];
  losCompatible: LosAnalysisResult;
  geojson: GeoJSON.FeatureCollection;
}

const EARTH_R = 6_371_008.8;

/** Hard safety caps for `buildTrailGraphFromGeoJson` to prevent multi-GB OOMs on huge or corrupted GeoJSON. */
export const MAX_ROUTE_GRAPH_FEATURES = 25_000;
export const MAX_SEG_GRID_CELLS_PER_SEGMENT = 200;
export const MAX_SEG_GRID_TOTAL_ENTRIES = 250_000;
export const MAX_ROUTE_GRAPH_SEGMENTS = 250_000;
const MAX_PRECOMPUTED_GRAPH_BYTES = 20 * 1024 * 1024;

export function haversineMeters(a: [number, number], b: [number, number]): number {
  const lat1 = (a[1] * Math.PI) / 180;
  const lat2 = (b[1] * Math.PI) / 180;
  const dLat = lat2 - lat1;
  const dLon = ((b[0] - a[0]) * Math.PI) / 180;
  const h =
    Math.sin(dLat * 0.5) ** 2 +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon * 0.5) ** 2;
  return 2 * EARTH_R * Math.asin(Math.min(1, Math.sqrt(h)));
}

function normalizeKind(raw: unknown): TrailEdgeKind {
  const s = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  if (s === 'fire_road' || s === 'highway') return s;
  return 'trail';
}

function buildAdjacency(nodes: Array<[number, number]>, edges: RouteGraphEdge[]): Map<number, RouteGraphEdge[]> {
  const adj = new Map<number, RouteGraphEdge[]>();
  for (let i = 0; i < nodes.length; i++) adj.set(i, []);
  for (const e of edges) {
    adj.get(e.u)?.push(e);
    adj.get(e.v)?.push(e);
  }
  return adj;
}

export function parsePrecomputedTrailsGraph(raw: TrailsGraphV1Json): RouteGraph {
  const nodes: Array<[number, number]> = Array.isArray(raw.nodes)
    ? raw.nodes.map(([lon, lat]) => [Number(lon), Number(lat)])
    : [];
  const edges: RouteGraphEdge[] = [];
  if (Array.isArray(raw.edges)) {
    for (let i = 0; i < raw.edges.length; i++) {
      const [u, v, d, k, name] = raw.edges[i];
      if (u >= 0 && v >= 0 && u < nodes.length && v < nodes.length && u !== v) {
        edges.push({
          id: i,
          u,
          v,
          distM: Number.isFinite(d) && d > 0 ? d : haversineMeters(nodes[u], nodes[v]),
          kind: normalizeKind(k),
          name: typeof name === 'string' ? name : '',
        });
      }
    }
  }
  return {
    snapToleranceM: typeof raw.snap_tolerance_m === 'number' ? raw.snap_tolerance_m : 20,
    nodes,
    edges,
    adj: buildAdjacency(nodes, edges),
  };
}

export function buildTrailGraphFromGeoJson(
  fc: GeoJSON.FeatureCollection,
  snapToleranceM = 20,
): RouteGraph {
  const tolM = Math.max(0, snapToleranceM);
  const chains: Array<{ pts: Array<[number, number]>; kind: TrailEdgeKind; name: string }> = [];
  let latSum = 0;
  let ptCount = 0;
  let processedFeatures = 0;
  let totalVerts = 0;

  for (const feat of fc.features ?? []) {
    if (processedFeatures >= MAX_ROUTE_GRAPH_FEATURES || totalVerts >= MAX_ROUTE_GRAPH_SEGMENTS) {
      break;
    }
    processedFeatures += 1;
    if (!feat?.geometry) continue;
    const props = (feat.properties ?? {}) as Record<string, unknown>;
    const kind = normalizeKind(props.kind);
    const name = String(props.name ?? props.ref ?? '');
    const groups =
      feat.geometry.type === 'LineString'
        ? [feat.geometry.coordinates]
        : feat.geometry.type === 'MultiLineString'
          ? feat.geometry.coordinates
          : [];
    for (const line of groups) {
      if (totalVerts >= MAX_ROUTE_GRAPH_SEGMENTS) break;
      const pts: Array<[number, number]> = [];
      for (const c of line) {
        if (totalVerts >= MAX_ROUTE_GRAPH_SEGMENTS) break;
        if (
          c.length >= 2 &&
          Number.isFinite(c[0]) &&
          Number.isFinite(c[1]) &&
          c[0] >= -180 &&
          c[0] <= 180 &&
          c[1] >= -90 &&
          c[1] <= 90
        ) {
          pts.push([c[0], c[1]]);
          latSum += c[1];
          ptCount += 1;
          totalVerts += 1;
        }
      }
      if (pts.length >= 2) chains.push({ pts, kind, name });
    }
  }

  if (chains.length === 0) {
    return { snapToleranceM: tolM, nodes: [], edges: [], adj: new Map() };
  }

  const refLat = latSum / Math.max(1, ptCount);
  const effTol = Math.max(tolM, 1);
  const cellLat = effTol / 111_320;
  const cellLon = effTol / (111_320 * Math.max(0.1, Math.cos((refLat * Math.PI) / 180)));
  const cellKey = (lon: number, lat: number) =>
    `${Math.floor(lon / cellLon)},${Math.floor(lat / cellLat)}`;

  const nodes: Array<[number, number]> = [];
  const epGrid = new Map<string, number[]>();
  const epChains = new Map<number, Set<number>>();

  const snapEndpoint = (lon: number, lat: number, chainIdx: number): number => {
    const gx = Math.floor(lon / cellLon);
    const gy = Math.floor(lat / cellLat);
    let bestId = -1;
    let bestD = tolM + 1e-9;
    for (let dx = -1; dx <= 1; dx++) {
      for (let dy = -1; dy <= 1; dy++) {
        const list = epGrid.get(`${gx + dx},${gy + dy}`);
        if (!list) continue;
        for (const nid of list) {
          const d = haversineMeters([lon, lat], nodes[nid]);
          if (d <= tolM && d < bestD) {
            bestD = d;
            bestId = nid;
          }
        }
      }
    }
    if (bestId >= 0) {
      epChains.get(bestId)?.add(chainIdx);
      return bestId;
    }
    const nid = nodes.length;
    nodes.push([Number(lon.toFixed(6)), Number(lat.toFixed(6))]);
    const k = `${gx},${gy}`;
    const bucket = epGrid.get(k);
    if (bucket) bucket.push(nid);
    else epGrid.set(k, [nid]);
    epChains.set(nid, new Set([chainIdx]));
    return nid;
  };

  interface RawSeg {
    u: number;
    v: number;
    kind: TrailEdgeKind;
    name: string;
    chainIdx: number;
  }
  const rawSegs: RawSeg[] = [];
  chains.forEach((chain, chainIdx) => {
    const nids: number[] = [];
    const last = chain.pts.length - 1;
    chain.pts.forEach(([lon, lat], idx) => {
      if (idx === 0 || idx === last) {
        nids.push(snapEndpoint(lon, lat, chainIdx));
      } else {
        const nid = nodes.length;
        nodes.push([Number(lon.toFixed(6)), Number(lat.toFixed(6))]);
        nids.push(nid);
      }
    });
    for (let i = 0; i < nids.length - 1; i++) {
      if (nids[i] !== nids[i + 1]) {
        rawSegs.push({ u: nids[i], v: nids[i + 1], kind: chain.kind, name: chain.name, chainIdx });
      }
    }
  });

  // T-junction / segment interior splitting within tolM (strictly bounded against OOM)
  const segSplits = new Map<number, Array<{ t: number; nid: number }>>();
  if (tolM > 0) {
    const segGrid = new Map<string, number[]>();
    let segGridEntries = 0;
    for (let segIdx = 0; segIdx < rawSegs.length; segIdx++) {
      if (segGridEntries >= MAX_SEG_GRID_TOTAL_ENTRIES) break;
      const seg = rawSegs[segIdx];
      const [lon1, lat1] = nodes[seg.u];
      const [lon2, lat2] = nodes[seg.v];
      const gx0 = Math.floor(Math.min(lon1, lon2) / cellLon) - 1;
      const gx1 = Math.floor(Math.max(lon1, lon2) / cellLon) + 1;
      const gy0 = Math.floor(Math.min(lat1, lat2) / cellLat) - 1;
      const gy1 = Math.floor(Math.max(lat1, lat2) / cellLat) + 1;
      const spanX = gx1 - gx0 + 1;
      const spanY = gy1 - gy0 + 1;
      if (
        !Number.isFinite(spanX) ||
        !Number.isFinite(spanY) ||
        spanX <= 0 ||
        spanY <= 0 ||
        spanX > MAX_SEG_GRID_CELLS_PER_SEGMENT ||
        spanY > MAX_SEG_GRID_CELLS_PER_SEGMENT ||
        spanX * spanY > MAX_SEG_GRID_CELLS_PER_SEGMENT
      ) {
        // Skip T-junction grid rasterization for overly long/corrupted segments;
        // segment itself is still emitted as a graph edge with snapped endpoints.
        continue;
      }
      const needed = spanX * spanY;
      if (segGridEntries + needed > MAX_SEG_GRID_TOTAL_ENTRIES) {
        break;
      }
      for (let gx = gx0; gx <= gx1; gx++) {
        for (let gy = gy0; gy <= gy1; gy++) {
          const k = `${gx},${gy}`;
          const bucket = segGrid.get(k);
          if (bucket) bucket.push(segIdx);
          else segGrid.set(k, [segIdx]);
          segGridEntries += 1;
        }
      }
    }

    for (const [epNid, origChains] of epChains.entries()) {
      const [elon, elat] = nodes[epNid];
      const list = segGrid.get(cellKey(elon, elat));
      if (!list) continue;
      const checked = new Set<number>();
      for (const segIdx of list) {
        if (checked.has(segIdx)) continue;
        checked.add(segIdx);
        const seg = rawSegs[segIdx];
        if (origChains.has(seg.chainIdx) || epNid === seg.u || epNid === seg.v) continue;
        const [lon1, lat1] = nodes[seg.u];
        const [lon2, lat2] = nodes[seg.v];
        const cosLat = Math.max(0.1, Math.cos((((lat1 + lat2) * 0.5) * Math.PI) / 180));
        const bx = (lon2 - lon1) * 111_320 * cosLat;
        const by = (lat2 - lat1) * 111_320;
        const px = (elon - lon1) * 111_320 * cosLat;
        const py = (elat - lat1) * 111_320;
        const lenSq = bx * bx + by * by;
        const t = lenSq <= 1e-9 ? 0 : Math.max(0, Math.min(1, (px * bx + py * by) / lenSq));
        const projLon = lon1 + t * (lon2 - lon1);
        const projLat = lat1 + t * (lat2 - lat1);
        if (haversineMeters([elon, elat], [projLon, projLat]) <= tolM) {
          const arr = segSplits.get(segIdx);
          if (arr) arr.push({ t, nid: epNid });
          else segSplits.set(segIdx, [{ t, nid: epNid }]);
        }
      }
    }
  }

  const edges: RouteGraphEdge[] = [];
  const seen = new Set<string>();
  const emitEdge = (a: number, b: number, kind: TrailEdgeKind, name: string) => {
    if (a === b) return;
    const lo = a < b ? a : b;
    const hi = a < b ? b : a;
    const key = `${lo}:${hi}:${kind}:${name}`;
    if (seen.has(key)) return;
    const distM = haversineMeters(nodes[a], nodes[b]);
    if (distM <= 0) return;
    seen.add(key);
    edges.push({ id: edges.length, u: a, v: b, distM: Number(distM.toFixed(2)), kind, name });
  };

  rawSegs.forEach((seg, segIdx) => {
    const splits = segSplits.get(segIdx);
    if (!splits || splits.length === 0) {
      emitEdge(seg.u, seg.v, seg.kind, seg.name);
      return;
    }
    splits.sort((a, b) => a.t - b.t);
    const seq = [seg.u];
    for (const sp of splits) {
      if (sp.nid !== seq[seq.length - 1] && sp.nid !== seg.v) {
        seq.push(sp.nid);
      }
    }
    seq.push(seg.v);
    for (let i = 0; i < seq.length - 1; i++) {
      emitEdge(seq[i], seq[i + 1], seg.kind, seg.name);
    }
  });

  return {
    snapToleranceM: tolM,
    nodes,
    edges,
    adj: buildAdjacency(nodes, edges),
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

function pointInRing(pt: [number, number], ring: ReadonlyArray<ReadonlyArray<number>>): boolean {
  const [px, py] = pt;
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-15) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function isInsideWater(pt: [number, number], water?: GeoJSON.FeatureCollection): boolean {
  if (!water) return false;
  for (const feat of water.features ?? []) {
    if (!feat?.geometry) continue;
    const props = (feat.properties ?? {}) as Record<string, unknown>;
    if (props.kind && props.kind !== 'waterbody') continue;
    if (feat.geometry.type === 'Polygon') {
      const rings = feat.geometry.coordinates;
      if (rings[0] && pointInRing(pt, rings[0])) return true;
    } else if (feat.geometry.type === 'MultiPolygon') {
      for (const poly of feat.geometry.coordinates) {
        if (poly[0] && pointInRing(pt, poly[0])) return true;
      }
    }
  }
  return false;
}

function toblerSpeedKmh(slopeRatio: number): number {
  return Math.max(0.4, 6 * Math.exp(-3.5 * Math.abs(slopeRatio + 0.05)));
}

export class RoutePlanner {
  private graph: RouteGraph = { snapToleranceM: 20, nodes: [], edges: [], adj: new Map() };
  private waterPolygons: GeoJSON.FeatureCollection | undefined;

  public setGraph(graph: RouteGraph): void {
    this.graph = graph;
  }

  public getGraph(): RouteGraph {
    return this.graph;
  }

  public setWaterPolygons(fc: GeoJSON.FeatureCollection): void {
    this.waterPolygons = fc;
  }

  public loadFromGeoJson(fc: GeoJSON.FeatureCollection, snapToleranceM = 20): RouteGraph {
    this.graph = buildTrailGraphFromGeoJson(fc, snapToleranceM);
    return this.graph;
  }

  public async loadPrecomputedGraph(url: string, baseUrl: string): Promise<RouteGraph | null> {
    try {
      const u = new URL(url, baseUrl);
      if (typeof window !== 'undefined' && u.origin !== window.location.origin) {
        return null;
      }
      const ac = typeof AbortController !== 'undefined' ? new AbortController() : null;
      const resp = await fetch(u.href, ac ? { signal: ac.signal } : undefined);
      if (!resp.ok) return null;
      const rawCl = resp.headers?.get('content-length');
      if (rawCl !== null && rawCl !== undefined && rawCl.trim() !== '') {
        const cl = Number(rawCl);
        if (Number.isFinite(cl) && cl > MAX_PRECOMPUTED_GRAPH_BYTES) {
          ac?.abort();
          await resp.body?.cancel().catch(() => {});
          return null;
        }
      }
      const json = (await resp.json()) as TrailsGraphV1Json;
      if (json?.schema !== 'terrazim.trails-graph.v1' || !Array.isArray(json.nodes)) {
        return null;
      }
      this.graph = parsePrecomputedTrailsGraph(json);
      return this.graph;
    } catch {
      return null;
    }
  }

  private isKindAllowed(kind: TrailEdgeKind, opts: RouteFilterOptions): boolean {
    if (kind === 'trail') return opts.trails !== false;
    if (kind === 'fire_road') return opts.fire_roads !== false;
    return opts.highways !== false;
  }

  private findNearestNode(
    pt: [number, number],
    maxDistM: number,
    opts: RouteFilterOptions,
  ): { nodeId: number; distM: number; preferredName: string } | null {
    let bestId = -1;
    let bestDist = maxDistM;
    let bestName = '';
    for (let i = 0; i < this.graph.nodes.length; i++) {
      const edges = this.graph.adj.get(i);
      if (!edges || !edges.some((e) => this.isKindAllowed(e.kind, opts))) continue;
      const d = haversineMeters(pt, this.graph.nodes[i]);
      if (d <= bestDist) {
        bestDist = d;
        bestId = i;
        bestName = edges.find((e) => this.isKindAllowed(e.kind, opts) && e.name)?.name ?? '';
      }
    }
    return bestId >= 0 ? { nodeId: bestId, distM: bestDist, preferredName: bestName } : null;
  }

  private runAStar(
    startId: number,
    goalId: number,
    opts: RouteFilterOptions,
    preferTrailName?: string,
  ): { path: number[]; names: string[] } | null {
    if (startId === goalId) return { path: [startId], names: [] };
    const goalPt = this.graph.nodes[goalId];
    const gScore = new Map<number, number>([[startId, 0]]);
    const cameFrom = new Map<number, { prev: number; name: string }>();
    const open = new MinHeap<number>();
    open.push(haversineMeters(this.graph.nodes[startId], goalPt), startId);
    const closed = new Set<number>();

    while (open.size > 0) {
      const cur = open.pop()!;
      if (cur === goalId) {
        const path: number[] = [cur];
        const names: string[] = [];
        let p = cur;
        while (cameFrom.has(p)) {
          const step = cameFrom.get(p)!;
          if (step.name) names.push(step.name);
          path.push(step.prev);
          p = step.prev;
        }
        path.reverse();
        names.reverse();
        return { path, names: Array.from(new Set(names)) };
      }
      if (closed.has(cur)) continue;
      closed.add(cur);

      const curG = gScore.get(cur) ?? Infinity;
      for (const edge of this.graph.adj.get(cur) ?? []) {
        if (!this.isKindAllowed(edge.kind, opts)) continue;
        const nxt = edge.u === cur ? edge.v : edge.u;
        if (closed.has(nxt)) continue;

        let penalty = 1.0;
        if (preferTrailName && edge.name && edge.name !== preferTrailName) {
          penalty = 2.2;
        }
        const tentative = curG + edge.distM * penalty;
        if (tentative < (gScore.get(nxt) ?? Infinity)) {
          cameFrom.set(nxt, { prev: cur, name: edge.name });
          gScore.set(nxt, tentative);
          open.push(tentative + haversineMeters(this.graph.nodes[nxt], goalPt), nxt);
        }
      }
    }
    return null;
  }

  private async routeOffTrailAvoiding(
    a: [number, number],
    b: [number, number],
    opts: RouteFilterOptions,
  ): Promise<Array<[number, number]>> {
    const dist = haversineMeters(a, b);
    if (!opts.avoidSteepAndWater || dist < 40 || dist > 25000) {
      return [a, b];
    }

    const maxSlope = opts.maxSlopeDeg ?? 40;
    const water = opts.waterPolygons ?? this.waterPolygons;
    const tier = opts.compareTier ?? '1m';
    const N = 16;
    const padLon = Math.max(Math.abs(b[0] - a[0]) * 0.35, 0.0025);
    const padLat = Math.max(Math.abs(b[1] - a[1]) * 0.35, 0.0025);
    const minLon = Math.min(a[0], b[0]) - padLon;
    const maxLon = Math.max(a[0], b[0]) + padLon;
    const minLat = Math.min(a[1], b[1]) - padLat;
    const maxLat = Math.max(a[1], b[1]) + padLat;

    const ptOf = (gx: number, gy: number): [number, number] => [
      minLon + (gx / (N - 1)) * (maxLon - minLon),
      minLat + (gy / (N - 1)) * (maxLat - minLat),
    ];
    const nearestCell = (pt: [number, number]): number => {
      const gx = Math.max(0, Math.min(N - 1, Math.round(((pt[0] - minLon) / (maxLon - minLon)) * (N - 1))));
      const gy = Math.max(0, Math.min(N - 1, Math.round(((pt[1] - minLat) / (maxLat - minLat)) * (N - 1))));
      return gy * N + gx;
    };

    const blocked = new Uint8Array(N * N);
    const samples: Array<Promise<void>> = [];
    for (let gy = 0; gy < N; gy++) {
      for (let gx = 0; gx < N; gx++) {
        const idx = gy * N + gx;
        const p = ptOf(gx, gy);
        if (isInsideWater(p, water)) {
          blocked[idx] = 1;
          continue;
        }
        samples.push(
          sampleElevationAndSlope(p[0], p[1], tier, 14).then((s) => {
            if (s.slopeDeg !== null && s.slopeDeg > maxSlope) {
              blocked[idx] = 1;
            }
          }),
        );
      }
    }
    await Promise.all(samples);

    const startIdx = nearestCell(a);
    const goalIdx = nearestCell(b);
    blocked[startIdx] = 0;
    blocked[goalIdx] = 0;

    const gScore = new Float64Array(N * N).fill(Infinity);
    const cameFrom = new Int32Array(N * N).fill(-1);
    const open = new MinHeap<number>();
    gScore[startIdx] = 0;
    open.push(dist, startIdx);

    while (open.size > 0) {
      const cur = open.pop()!;
      if (cur === goalIdx) {
        const path: Array<[number, number]> = [b];
        let p = cur;
        while (cameFrom[p] !== -1 && cameFrom[p] !== startIdx) {
          p = cameFrom[p];
          const gx = p % N;
          const gy = Math.floor(p / N);
          path.push(ptOf(gx, gy));
        }
        path.push(a);
        path.reverse();
        return path;
      }
      const cx = cur % N;
      const cy = Math.floor(cur / N);
      const cPt = ptOf(cx, cy);
      for (let dy = -1; dy <= 1; dy++) {
        for (let dx = -1; dx <= 1; dx++) {
          if (dx === 0 && dy === 0) continue;
          const nx = cx + dx;
          const ny = cy + dy;
          if (nx < 0 || ny < 0 || nx >= N || ny >= N) continue;
          const nIdx = ny * N + nx;
          if (blocked[nIdx]) continue;
          const nPt = ptOf(nx, ny);
          const tent = gScore[cur] + haversineMeters(cPt, nPt);
          if (tent < gScore[nIdx]) {
            gScore[nIdx] = tent;
            cameFrom[nIdx] = cur;
            open.push(tent + haversineMeters(nPt, b), nIdx);
          }
        }
      }
    }
    return [a, b];
  }

  public async planRoute(
    waypoints: ReadonlyArray<RouteWaypoint>,
    opts: RouteFilterOptions = {},
  ): Promise<RoutePlanResult> {
    if (waypoints.length < 2) {
      throw new Error('At least 2 waypoints are required to plan a route.');
    }

    const snapRadius = opts.snapRadiusM ?? 75;
    const compareTier = opts.compareTier ?? '1m';
    const allCoords: Array<[number, number]> = [];
    const legs: RouteLegSummary[] = [];
    const legMeta: Array<{ startIdx: number; endIdx: number; mode: RouteLegMode; snapped: boolean; trailNames: string[] }> = [];

    for (let i = 0; i < waypoints.length - 1; i++) {
      const wpA = waypoints[i];
      const wpB = waypoints[i + 1];
      const a: [number, number] = [wpA.lon, wpA.lat];
      const b: [number, number] = [wpB.lon, wpB.lat];
      const mode: RouteLegMode = wpB.mode ?? wpA.mode ?? 'snap-to-trail';

      let legCoords: Array<[number, number]> | null = null;
      let snapped = false;
      let trailNames: string[] = [];

      if (mode !== 'off-trail' && this.graph.nodes.length > 0) {
        const searchRadius = mode === 'follow-trail' ? Math.max(snapRadius, 150) : snapRadius;
        const nA = this.findNearestNode(a, searchRadius, opts);
        const nB = this.findNearestNode(b, searchRadius, opts);
        if (nA && nB) {
          const preferName = mode === 'follow-trail' ? nA.preferredName || undefined : undefined;
          const res = this.runAStar(nA.nodeId, nB.nodeId, opts, preferName);
          if (res && res.path.length > 0) {
            snapped = true;
            trailNames = res.names;
            legCoords = [a];
            for (const nid of res.path) {
              const pt = this.graph.nodes[nid];
              const last = legCoords[legCoords.length - 1];
              if (haversineMeters(last, pt) > 0.5) legCoords.push(pt);
            }
            if (haversineMeters(legCoords[legCoords.length - 1], b) > 0.5) {
              legCoords.push(b);
            }
          }
        }
      }

      if (!legCoords) {
        legCoords = await this.routeOffTrailAvoiding(a, b, opts);
      }

      const startIdx = allCoords.length === 0 ? 0 : allCoords.length - 1;
      for (const c of legCoords) {
        if (allCoords.length === 0 || haversineMeters(allCoords[allCoords.length - 1], c) > 0.2) {
          allCoords.push(c);
        }
      }
      if (allCoords.length === startIdx) allCoords.push(b);
      legMeta.push({
        startIdx,
        endIdx: allCoords.length - 1,
        mode,
        snapped,
        trailNames,
      });
    }

    // Densify up to ~80 points along route for LiDAR elevation + Tobler duration
    const denseCoords: Array<[number, number]> = [];
    const cumDists: number[] = [0];
    let totalDistM = 0;
    for (let i = 0; i < allCoords.length - 1; i++) {
      totalDistM += haversineMeters(allCoords[i], allCoords[i + 1]);
    }
    const targetSamples = Math.min(96, Math.max(12, Math.ceil(totalDistM / 75)));
    const segStepM = Math.max(15, totalDistM / targetSamples);

    denseCoords.push(allCoords[0]);
    let runningDist = 0;
    for (let i = 0; i < allCoords.length - 1; i++) {
      const p0 = allCoords[i];
      const p1 = allCoords[i + 1];
      const segD = haversineMeters(p0, p1);
      const subSteps = Math.max(1, Math.ceil(segD / segStepM));
      for (let s = 1; s <= subSteps; s++) {
        const t = s / subSteps;
        const pt: [number, number] = [p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t];
        runningDist += haversineMeters(denseCoords[denseCoords.length - 1], pt);
        denseCoords.push(pt);
        cumDists.push(runningDist);
      }
    }

    const elevFetched = await Promise.all(
      denseCoords.map(([lon, lat]) => sampleElevationAndSlope(lon, lat, compareTier, 14)),
    );
    let lastValid = elevFetched.find((e) => e.elevM !== null)?.elevM ?? 0;
    const elevs = elevFetched.map((e) => {
      if (e.elevM !== null && Number.isFinite(e.elevM)) {
        lastValid = e.elevM;
        return e.elevM;
      }
      return lastValid;
    });

    let ascentM = 0;
    let descentM = 0;
    let maxSlopeDeg = 0;
    let durationHours = 0;
    let minElevM = Infinity;
    let maxElevM = -Infinity;

    const samples: LosSamplePoint[] = [];
    for (let i = 0; i < denseCoords.length; i++) {
      const e = elevs[i];
      if (e < minElevM) minElevM = e;
      if (e > maxElevM) maxElevM = e;
      const sampleSlope = elevFetched[i].slopeDeg;
      if (sampleSlope !== null && sampleSlope > maxSlopeDeg) maxSlopeDeg = sampleSlope;

      if (i > 0) {
        const ds = Math.max(1, cumDists[i] - cumDists[i - 1]);
        const dz = elevs[i] - elevs[i - 1];
        if (dz > 0) ascentM += dz;
        else descentM += -dz;
        const segSlopeDeg = Math.atan(Math.abs(dz) / ds) * (180 / Math.PI);
        if (segSlopeDeg > maxSlopeDeg) maxSlopeDeg = segSlopeDeg;
        const speedKmh = toblerSpeedKmh(dz / ds);
        durationHours += (ds / 1000) / speedKmh;
      }

      samples.push({
        lon: denseCoords[i][0],
        lat: denseCoords[i][1],
        distKm: cumDists[i] / 1000,
        terrainElevM: e,
        sightlineElevM: e,
        fresnelRadiusM: 0,
      });
    }

    // Per-leg breakdown
    for (let lIdx = 0; lIdx < legMeta.length; lIdx++) {
      const lm = legMeta[lIdx];
      let legDistM = 0;
      for (let k = lm.startIdx; k < lm.endIdx; k++) {
        legDistM += haversineMeters(allCoords[k], allCoords[k + 1]);
      }
      const frac = totalDistM > 0 ? legDistM / totalDistM : 1 / legMeta.length;
      legs.push({
        index: lIdx,
        mode: lm.mode,
        distanceM: Number(legDistM.toFixed(1)),
        durationMin: Number((durationHours * 60 * frac).toFixed(1)),
        ascentM: Number((ascentM * frac).toFixed(1)),
        descentM: Number((descentM * frac).toFixed(1)),
        maxSlopeDeg: Number(maxSlopeDeg.toFixed(1)),
        snappedToTrail: lm.snapped,
        trailNames: lm.trailNames,
      });
    }

    const distanceKm = runningDist / 1000;
    const distanceMi = distanceKm * 0.621371;
    const durationMin = Number((durationHours * 60).toFixed(1));
    const startLabel = waypoints[0].label ?? 'Start';
    const endLabel = waypoints[waypoints.length - 1].label ?? 'Finish';

    const losCompatible: LosAnalysisResult = {
      presetId: 'planned_route',
      start: allCoords[0],
      end: allCoords[allCoords.length - 1],
      startLabel,
      endLabel,
      freq: 'optical',
      clear: true,
      clearanceMarginM: 0,
      obstructedPct: 0,
      distanceKm,
      distanceMi,
      minElevM: Number.isFinite(minElevM) ? minElevM : 0,
      maxElevM: Number.isFinite(maxElevM) ? maxElevM : 0,
      elevGainM: ascentM,
      elevLossM: descentM,
      maxSlopeDeg,
      samples,
    };

    const geojson: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          properties: {
            kind: 'planned-route',
            distanceKm: Number(distanceKm.toFixed(3)),
            durationMin,
            ascentM: Math.round(ascentM),
            descentM: Math.round(descentM),
          },
          geometry: { type: 'LineString', coordinates: allCoords },
        },
        ...waypoints.map((w, idx) => ({
          type: 'Feature' as const,
          properties: {
            kind: 'route-waypoint',
            index: idx,
            mode: w.mode ?? 'snap-to-trail',
            label: w.label ?? `WP ${idx + 1}`,
          },
          geometry: { type: 'Point' as const, coordinates: [w.lon, w.lat] },
        })),
      ],
    };

    return {
      coordinates: allCoords,
      distanceKm,
      distanceMi,
      durationMin,
      ascentM: Math.round(ascentM),
      descentM: Math.round(descentM),
      maxSlopeDeg: Number(maxSlopeDeg.toFixed(1)),
      legs,
      samples,
      losCompatible,
      geojson,
    };
  }
}
