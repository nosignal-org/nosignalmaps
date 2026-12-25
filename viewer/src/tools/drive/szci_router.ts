/**
 * Clean-room TypeScript multi-archive `SZCI v3` + `SZRC v2` + `SZTR v1` spatial router,
 * turn-by-turn maneuver generator, and live GPS route tracker.
 *
 * Wire-format compatible with:
 *   - Per-state `nosignal_routing_us_<abbr>_YYYY-MM.zim` (`terrazim/zim/routing_szci.py`)
 *   - CONUS arterial backbone `nosignal_routing_us_highways_YYYY-MM.zim`
 *   - Upstream StreetZIM `osm-united-states-*.zim` (`routing-data/graph-cells-index.bin`)
 *
 * Zero external dependencies and zero `blob:` worker requirements so it runs identically
 * in air-gapped Kiwix WebViews, Desktop/Tauri, Android WebView, and iOS WKWebView.
 */

export type DriveTravelMode = 'drive' | 'overland' | 'bike' | 'walk';

export interface RoutingArchiveSource {
  id: string;
  title: string;
  contentBase: string;
  region?: string;
  bounds?: [number, number, number, number];
  routingModes?: string[];
  arterialBackbone?: boolean;
}

export interface SzciCellMeta {
  cellId: number;
  latIdx: number;
  lonIdx: number;
  baseNode: number;
  nodeCount: number;
  edgeCount: number;
  geomCount: number;
}

export interface ParsedSzciIndex {
  version: number;
  numNodes: number;
  numEdges: number;
  numNames: number;
  numCells: number;
  cellScale: number;
  cells: SzciCellMeta[];
  cellByKey: Map<string, number>;
  getName: (nameIdx: number) => string;
}

export interface ParsedSzrcCell {
  cellId: number;
  nodeCount: number;
  edgeCount: number;
  geomCount: number;
  nodesScaled: Int32Array;
  cellAdj: Uint32Array;
  edges: Uint32Array;
  geomOffsets: Uint32Array;
  geomBlob: Uint8Array;
  /** Map from `${fromLatE7},${fromLonE7}|${viaLatE7},${viaLonE7}` -> restrictions at via node */
  restrictionsByVia: Map<number, Array<{ fromGlobal: number; toGlobal: number; flags: number }>>;
  /** Fast lookup from `${latE7},${lonE7}` -> local node index */
  coordToLocal: Map<string, number>;
}

export type ManeuverKind =
  | 'depart'
  | 'continue'
  | 'slight-left'
  | 'turn-left'
  | 'sharp-left'
  | 'slight-right'
  | 'turn-right'
  | 'sharp-right'
  | 'uturn'
  | 'roundabout-enter'
  | 'roundabout-exit'
  | 'ramp'
  | 'offroad-transition'
  | 'stop'
  | 'arrive';

export interface DriveManeuver {
  index: number;
  kind: ManeuverKind;
  instruction: string;
  roadName: string;
  distanceM: number;
  durationS: number;
  cumulativeDistM: number;
  coordIdx: number;
  lon: number;
  lat: number;
  bearingAfterDeg: number;
  highwayClass: number;
}

export interface DriveWaypoint {
  lon: number;
  lat: number;
  label: string;
  subtitle?: string;
  isCurrentLocation?: boolean;
}

export interface RoutedEdgeRecord {
  fromCoord: [number, number];
  toCoord: [number, number];
  distM: number;
  durationS: number;
  roadName: string;
  classAccess: number;
  highwayClass: number;
  coordStartIdx: number;
  coordEndIdx: number;
  archiveId: string;
  edgeKey?: string;
  isOffroad?: boolean;
}

export interface PlanRouteOptions {
  onProgress?: (status: string) => void;
  avoidEdgeKeys?: ReadonlySet<string>;
}

export interface DriveRouteResult {
  travelMode: DriveTravelMode;
  waypoints: DriveWaypoint[];
  coordinates: Array<[number, number]>;
  distanceM: number;
  durationS: number;
  maneuvers: DriveManeuver[];
  roads: string[];
  archivesUsed: string[];
  computeMs: number;
  pops: number;
  geojson: GeoJSON.FeatureCollection;
  ascentM?: number;
  descentM?: number;
  maxGradePct?: number;
  minElevM?: number;
  maxElevM?: number;
  offroadDistM?: number;
  hasOffroadLeg?: boolean;
  edges?: RoutedEdgeRecord[];
}

export interface GpsRouteProgress {
  distAlongM: number;
  crossTrackM: number;
  remainingDistM: number;
  remainingSec: number;
  eta: Date;
  currentManeuver: DriveManeuver;
  nextManeuver: DriveManeuver | null;
  distToNextTurnM: number;
  routeBearingDeg: number;
  snappedLon: number;
  snappedLat: number;
  isOffRoute: boolean;
  hasArrived: boolean;
}

export const SZCI_MAGIC = 0x535a4349; // "SZCI"
export const SZRC_MAGIC = 0x535a5243; // "SZRC"
export const SZTR_MAGIC = 0x535a5452; // "SZTR"
export const NO_GEOM = 0xffffffff;

// classAccess bit masks (exact match with terrazim/zim/routing_szci.py)
const NO_WALK_BIT = 0x20;
const NO_BIKE_BIT = 0x40;
const ROUNDABOUT_BIT = 0x100;
const NO_MOTOR_BIT = 0x200;
const GEOM_REVERSED_BIT = 0x800;
const BIKE_PUSH_BIT = 0x1000;
const WALK_BUSY_BIT = 0x20000;
const WALK_FORBIDDEN_BIT = 0x40000;
const WALK_SEPARATE_SIDEWALK_BIT = 0x80000;
const WALK_PRIVATE_BIT = 0x100000;
const BIKE_PRIVATE_BIT = 0x200000;

const TURN_ONLY_BIT = 1;
const TURN_CAR_BIT = 2;
const TURN_BIKE_BIT = 4;

const HIGHWAY_ORD_MAX = 6;
const PAVED_ROAD_CLASS_MAX = 14;
const TRACK_HIGHWAY_CLASS = 15;
const DEG2RAD = Math.PI / 180;
const EARTH_R = 6_371_000;

export function isTrackHighwayClass(highwayClass: number): boolean {
  return highwayClass === TRACK_HIGHWAY_CLASS;
}

const UTF8_DECODER = new TextDecoder('utf-8');

export function haversineMeters(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const dLat = (lat2 - lat1) * DEG2RAD;
  const dLon = (lon2 - lon1) * DEG2RAD;
  const sLat = Math.sin(dLat * 0.5);
  const sLon = Math.sin(dLon * 0.5);
  const a = Math.min(
    1,
    Math.max(0, sLat * sLat + Math.cos(lat1 * DEG2RAD) * Math.cos(lat2 * DEG2RAD) * sLon * sLon),
  );
  return 2 * EARTH_R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

export function bearingDeg(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const f1 = lat1 * DEG2RAD;
  const f2 = lat2 * DEG2RAD;
  const dl = (lon2 - lon1) * DEG2RAD;
  const y = Math.sin(dl) * Math.cos(f2);
  const x = Math.cos(f1) * Math.sin(f2) - Math.sin(f1) * Math.cos(f2) * Math.cos(dl);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

export function signedAngleDiffDeg(fromDeg: number, toDeg: number): number {
  let d = ((toDeg - fromDeg + 540) % 360) - 180;
  if (d < -180) d += 360;
  return d;
}

export function compassDirection(deg: number): string {
  const dirs = ['north', 'northeast', 'east', 'southeast', 'south', 'southwest', 'west', 'northwest'];
  return dirs[Math.round((((deg % 360) + 360) % 360) / 45) % 8];
}

function cellKeyForE7(latE7: number, lonE7: number, cellScale: number): [number, number] {
  return [
    Math.floor((latE7 * cellScale) / 10_000_000),
    Math.floor((lonE7 * cellScale) / 10_000_000),
  ];
}

function cellKeyStr(latIdx: number, lonIdx: number): string {
  return `${latIdx}:${lonIdx}`;
}

function coordKeyStr(latE7: number, lonE7: number): string {
  return `${latE7},${lonE7}`;
}

export function makeSzciEdgeKey(
  fromLatE7: number,
  fromLonE7: number,
  toLatE7: number,
  toLonE7: number,
): string {
  return `${fromLatE7},${fromLonE7}->${toLatE7},${toLonE7}`;
}

export function makeRouteEdgeKey(
  fromCoord: readonly [number, number],
  toCoord: readonly [number, number],
): string {
  return makeSzciEdgeKey(
    Math.round(fromCoord[1] * 1e7),
    Math.round(fromCoord[0] * 1e7),
    Math.round(toCoord[1] * 1e7),
    Math.round(toCoord[0] * 1e7),
  );
}

function isHighwayClass(ca: number): boolean {
  const cls = ca & 0x1f;
  return cls >= 1 && cls <= HIGHWAY_ORD_MAX;
}

function isLinkClass(ca: number): boolean {
  const cls = ca & 0x1f;
  return cls === 2 || cls === 4 || cls === 6 || cls === 8 || cls === 10;
}

function isRoundaboutClass(ca: number): boolean {
  return (ca & ROUNDABOUT_BIT) !== 0;
}

export function edgeCostForMode(
  travel: DriveTravelMode,
  speedDist: number,
  ca: number,
): [number, number] {
  const distM = (speedDist & 0xffffff) / 10;
  const speedKph = speedDist >>> 24;
  if (distM <= 0) return [0, 0];

  if (travel === 'drive' || travel === 'overland') {
    if (speedKph === 0 || (ca & NO_MOTOR_BIT) !== 0) return [-1, -1];
    const t = distM / ((speedKph * 1000) / 3600);
    return [t, t];
  }

  if (travel === 'walk') {
    if ((ca & NO_WALK_BIT) !== 0 || (ca & WALK_FORBIDDEN_BIT) !== 0) return [-1, -1];
    const cls = ca & 0x1f;
    if (cls === 1 || cls === 2) return [-1, -1];
    let mult = 1.0;
    if ((ca & WALK_BUSY_BIT) !== 0) mult *= 1.8;
    if ((ca & WALK_SEPARATE_SIDEWALK_BIT) !== 0) mult *= 1.35;
    if ((ca & WALK_PRIVATE_BIT) !== 0) mult *= 4.0;
    const speedMps = cls === 20 ? 0.8 : 1.35;
    const t = distM / speedMps;
    return [t * mult, t];
  }

  // bike
  if ((ca & NO_BIKE_BIT) !== 0) return [-1, -1];
  const cls = ca & 0x1f;
  if (cls === 1 || cls === 2) return [-1, -1];
  let mult = 1.0;
  let speedMps = 4.5;
  if ((ca & BIKE_PUSH_BIT) !== 0 || cls === 20) {
    speedMps = 1.2;
    mult *= 2.0;
  } else if (cls === 18) {
    speedMps = 5.2;
    mult *= 0.85;
  } else if (cls === 3 || cls === 4 || cls === 5) {
    mult *= 1.5;
  }
  if ((ca & BIKE_PRIVATE_BIT) !== 0) mult *= 4.0;
  const t = distM / speedMps;
  return [t * mult, t];
}

export function parseSzciV3Index(buffer: ArrayBuffer): ParsedSzciIndex {
  const view = new DataView(buffer);
  if (buffer.byteLength < 32 || view.getUint32(0, false) !== SZCI_MAGIC) {
    throw new Error('Invalid SZCI magic');
  }
  const version = view.getUint32(4, true);
  if (version !== 1 && version !== 2 && version !== 3) {
    throw new Error(`Unsupported SZCI version: ${version}`);
  }
  const numNodes = view.getUint32(8, true);
  const numEdges = view.getUint32(12, true);
  const numNames = view.getUint32(16, true);
  const namesBytes = view.getUint32(20, true);
  const numCells = view.getUint32(24, true);
  const cellScale = version >= 2 ? view.getInt32(28, true) || 10 : 10;

  let offset = 32;
  const cells: SzciCellMeta[] = new Array(numCells);
  const cellByKey = new Map<string, number>();
  for (let cid = 0; cid < numCells; cid++) {
    const latIdx = view.getInt32(offset, true);
    const lonIdx = view.getInt32(offset + 4, true);
    const baseNode = view.getUint32(offset + 8, true);
    const nodeCount = view.getUint32(offset + 12, true);
    const edgeCount = view.getUint32(offset + 16, true);
    const geomCount = view.getUint32(offset + 20, true);
    offset += 24;
    cells[cid] = { cellId: cid, latIdx, lonIdx, baseNode, nodeCount, edgeCount, geomCount };
    cellByKey.set(cellKeyStr(latIdx, lonIdx), cid);
  }

  const nameOffsets = new Uint32Array(buffer, offset, numNames + 1);
  offset += (numNames + 1) * 4;
  const namesBlob = new Uint8Array(buffer, offset, namesBytes);

  const getName = (nameIdx: number): string => {
    if (nameIdx <= 0 || nameIdx >= numNames) return '';
    const s = nameOffsets[nameIdx];
    const e = nameOffsets[nameIdx + 1];
    if (e <= s) return '';
    return UTF8_DECODER.decode(namesBlob.subarray(s, e));
  };

  return {
    version,
    numNodes,
    numEdges,
    numNames,
    numCells,
    cellScale,
    cells,
    cellByKey,
    getName,
  };
}

export function decodeGeomPoints(blob: Uint8Array, start: number, end: number): Array<[number, number]> {
  if (end - start < 8) return [];
  const dv = new DataView(blob.buffer, blob.byteOffset, blob.byteLength);
  let lon = dv.getInt32(start, true);
  let lat = dv.getInt32(start + 4, true);
  const pts: Array<[number, number]> = [[lon / 1e7, lat / 1e7]];
  let i = start + 8;
  while (i < end) {
    let raw = 0;
    let shift = 0;
    let b = 0;
    do {
      b = blob[i++];
      raw |= (b & 0x7f) << shift;
      shift += 7;
    } while ((b & 0x80) !== 0 && i < end);
    const dlon = (raw >>> 1) ^ -(raw & 1);

    raw = 0;
    shift = 0;
    do {
      b = blob[i++];
      raw |= (b & 0x7f) << shift;
      shift += 7;
    } while ((b & 0x80) !== 0 && i < end);
    const dlat = (raw >>> 1) ^ -(raw & 1);

    lon += dlon;
    lat += dlat;
    pts.push([lon / 1e7, lat / 1e7]);
  }
  return pts;
}

export function parseSzrcV2Cell(buffer: ArrayBuffer, expectedCellId?: number): ParsedSzrcCell {
  const view = new DataView(buffer);
  if (buffer.byteLength < 28 || view.getUint32(0, false) !== SZRC_MAGIC) {
    throw new Error('Invalid SZRC cell magic');
  }
  const version = view.getUint32(4, true);
  if (version !== 1 && version !== 2) {
    throw new Error(`Unsupported SZRC version: ${version}`);
  }
  const cellId = view.getUint32(8, true);
  const nodeCount = view.getUint32(12, true);
  const edgeCount = view.getUint32(16, true);
  const geomCount = view.getUint32(20, true);
  const geomBytes = view.getUint32(24, true);

  let offset = 28;
  const nodesScaled = new Int32Array(buffer, offset, nodeCount * 2);
  offset += nodeCount * 8;
  const cellAdj = new Uint32Array(buffer, offset, nodeCount + 1);
  offset += (nodeCount + 1) * 4;
  const edges = new Uint32Array(buffer, offset, edgeCount * 5);
  offset += edgeCount * 20;
  const geomOffsets = new Uint32Array(buffer, offset, geomCount + 1);
  offset += (geomCount + 1) * 4;
  const geomBlob = new Uint8Array(buffer, offset, geomBytes);
  offset += geomBytes;

  // Optional 4-byte aligned SZTR v1 turn-restriction trailer
  const restrictionsByVia = new Map<number, Array<{ fromGlobal: number; toGlobal: number; flags: number }>>();
  const alignedOff = (offset + 3) & ~3;
  if (alignedOff + 16 <= buffer.byteLength && view.getUint32(alignedOff, false) === SZTR_MAGIC) {
    const trVer = view.getUint32(alignedOff + 4, true);
    if (trVer === 1) {
      const rCount = view.getUint32(alignedOff + 8, true);
      const pCount = view.getUint32(alignedOff + 12, true);
      let toff = alignedOff + 16;
      const offs = new Uint32Array(buffer, toff, rCount + 1);
      toff += (rCount + 1) * 4;
      const flagsArr = new Uint8Array(buffer, toff, rCount);
      toff += (rCount + 3) & ~3;
      const pool = new Uint32Array(buffer, toff, pCount);
      for (let ri = 0; ri < rCount; ri++) {
        const s = offs[ri];
        const e = offs[ri + 1];
        if (e - s >= 3) {
          const fromGlobal = pool[s];
          const viaGlobal = pool[s + 1];
          const toGlobal = pool[s + 2];
          const fl = flagsArr[ri];
          const list = restrictionsByVia.get(viaGlobal);
          if (list) list.push({ fromGlobal, toGlobal, flags: fl });
          else restrictionsByVia.set(viaGlobal, [{ fromGlobal, toGlobal, flags: fl }]);
        }
      }
    }
  }

  const coordToLocal = new Map<string, number>();
  for (let li = 0; li < nodeCount; li++) {
    coordToLocal.set(coordKeyStr(nodesScaled[li * 2], nodesScaled[li * 2 + 1]), li);
  }

  return {
    cellId: expectedCellId ?? cellId,
    nodeCount,
    edgeCount,
    geomCount,
    nodesScaled,
    cellAdj,
    edges,
    geomOffsets,
    geomBlob,
    restrictionsByVia,
    coordToLocal,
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

interface LoadedRoutingArchive {
  source: RoutingArchiveSource;
  baseUrl: string;
  index: ParsedSzciIndex;
}

interface MergedEdge {
  dstLatE7: number;
  dstLonE7: number;
  speedDist: number;
  ca: number;
  archiveIdx: number;
  cellId: number;
  geomLocalIdx: number;
  roadName: string;
  srcGlobalNode: number;
  dstGlobalNode: number;
}

function findCellForGlobalNode(index: ParsedSzciIndex, globalNode: number): number {
  let lo = 0;
  let hi = index.cells.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const c = index.cells[mid];
    if (globalNode < c.baseNode) {
      hi = mid - 1;
    } else if (globalNode >= c.baseNode + c.nodeCount) {
      lo = mid + 1;
    } else {
      return mid;
    }
  }
  return -1;
}

function padCellId(cid: number): string {
  return String(cid).padStart(5, '0');
}

function yieldToEventLoop(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

export class MultiArchiveSzciRouter {
  private archives: LoadedRoutingArchive[] = [];
  private spatialCells = new Map<string, Array<{ archiveIdx: number; cellId: number }>>();
  private cellCache = new Map<string, ParsedSzrcCell>();
  private inflightCells = new Map<string, Promise<ParsedSzrcCell | null>>();
  private maxCachedCells = 256;
  private cellScale = 10;
  private activeRunSeq = 0;
  private avoidedEdges = new Set<string>();

  getArchiveSources(): RoutingArchiveSource[] {
    return this.archives.map((a) => a.source);
  }

  get isReady(): boolean {
    return this.archives.length > 0;
  }

  addAvoidedEdges(keys: Iterable<string>): number {
    for (const k of keys) {
      if (k) this.avoidedEdges.add(k);
    }
    return this.avoidedEdges.size;
  }

  clearAvoidedEdges(): void {
    this.avoidedEdges.clear();
  }

  getAvoidedEdges(): ReadonlySet<string> {
    return this.avoidedEdges;
  }

  hasRoadCellNear(lat: number, lon: number, cellRadius = 1): boolean {
    if (this.archives.length === 0) return false;
    const latE7 = Math.round(lat * 1e7);
    const lonE7 = Math.round(lon * 1e7);
    const [la0, lo0] = cellKeyForE7(latE7, lonE7, this.cellScale);
    for (let dla = -cellRadius; dla <= cellRadius; dla++) {
      for (let dlo = -cellRadius; dlo <= cellRadius; dlo++) {
        if (this.spatialCells.has(cellKeyStr(la0 + dla, lo0 + dlo))) {
          return true;
        }
      }
    }
    return false;
  }

  private resolveAvoidSet(extra?: ReadonlySet<string>): ReadonlySet<string> | undefined {
    const hasOwn = this.avoidedEdges.size > 0;
    const hasExtra = Boolean(extra && extra.size > 0);
    if (!hasOwn && !hasExtra) return undefined;
    if (hasOwn && !hasExtra) return this.avoidedEdges;
    if (!hasOwn && hasExtra) return extra;
    const merged = new Set<string>(this.avoidedEdges);
    for (const k of extra!) merged.add(k);
    return merged;
  }

  getStats(): { archiveCount: number; cellCount: number; sharedBorderCells: number } {
    let shared = 0;
    for (const list of this.spatialCells.values()) {
      if (list.length > 1) shared++;
    }
    return {
      archiveCount: this.archives.length,
      cellCount: this.spatialCells.size,
      sharedBorderCells: shared,
    };
  }

  cancelActive(): void {
    this.activeRunSeq++;
  }

  async loadArchives(sources: ReadonlyArray<RoutingArchiveSource>): Promise<number> {
    this.archives = [];
    this.spatialCells.clear();
    this.cellCache.clear();
    this.inflightCells.clear();

    const loaded = await Promise.all(
      sources.map(async (src): Promise<LoadedRoutingArchive | null> => {
        const base = src.contentBase.endsWith('/') ? src.contentBase : `${src.contentBase}/`;
        const url = `${base}routing-data/graph-cells-index.bin`;
        try {
          const resp = await fetch(url);
          if (!resp.ok) return null;
          const buf = await resp.arrayBuffer();
          const index = parseSzciV3Index(buf);
          return { source: src, baseUrl: base, index };
        } catch {
          return null;
        }
      }),
    );

    for (const item of loaded) {
      if (!item) continue;
      const aIdx = this.archives.length;
      this.archives.push(item);
      this.cellScale = item.index.cellScale || 10;
      for (const cm of item.index.cells) {
        const key = cellKeyStr(cm.latIdx, cm.lonIdx);
        const list = this.spatialCells.get(key);
        if (list) list.push({ archiveIdx: aIdx, cellId: cm.cellId });
        else this.spatialCells.set(key, [{ archiveIdx: aIdx, cellId: cm.cellId }]);
      }
    }

    return this.archives.length;
  }

  /** Direct in-memory registration for unit tests without HTTP fetch. */
  registerParsedArchiveForTest(
    source: RoutingArchiveSource,
    index: ParsedSzciIndex,
    cellsById: Map<number, ParsedSzrcCell>,
  ): void {
    const aIdx = this.archives.length;
    this.archives.push({ source, baseUrl: source.contentBase, index });
    this.cellScale = index.cellScale || 10;
    for (const cm of index.cells) {
      const key = cellKeyStr(cm.latIdx, cm.lonIdx);
      const list = this.spatialCells.get(key);
      if (list) list.push({ archiveIdx: aIdx, cellId: cm.cellId });
      else this.spatialCells.set(key, [{ archiveIdx: aIdx, cellId: cm.cellId }]);
      const cell = cellsById.get(cm.cellId);
      if (cell) {
        this.cellCache.set(`${aIdx}:${cm.cellId}`, cell);
      }
    }
  }

  private async getCell(archiveIdx: number, cellId: number): Promise<ParsedSzrcCell | null> {
    const cacheKey = `${archiveIdx}:${cellId}`;
    const existing = this.cellCache.get(cacheKey);
    if (existing) {
      // LRU touch
      this.cellCache.delete(cacheKey);
      this.cellCache.set(cacheKey, existing);
      return existing;
    }
    const inflight = this.inflightCells.get(cacheKey);
    if (inflight) return inflight;

    const arch = this.archives[archiveIdx];
    if (!arch) return null;
    const url = `${arch.baseUrl}routing-data/graph-cell-${padCellId(cellId)}.bin`;
    const promise = (async () => {
      try {
        const resp = await fetch(url);
        if (!resp.ok) return null;
        const buf = await resp.arrayBuffer();
        const parsed = parseSzrcV2Cell(buf, cellId);
        if (this.cellCache.size >= this.maxCachedCells) {
          const oldest = this.cellCache.keys().next().value;
          if (oldest !== undefined) this.cellCache.delete(oldest);
        }
        this.cellCache.set(cacheKey, parsed);
        return parsed;
      } catch {
        return null;
      } finally {
        this.inflightCells.delete(cacheKey);
      }
    })();

    this.inflightCells.set(cacheKey, promise);
    return promise;
  }

  private async resolveNodeCoord(
    archiveIdx: number,
    globalNode: number,
  ): Promise<[number, number] | null> {
    const arch = this.archives[archiveIdx];
    if (!arch) return null;
    const cid = findCellForGlobalNode(arch.index, globalNode);
    if (cid < 0) return null;
    const cell = await this.getCell(archiveIdx, cid);
    if (!cell) return null;
    const localIdx = globalNode - arch.index.cells[cid].baseNode;
    if (localIdx < 0 || localIdx >= cell.nodeCount) return null;
    return [cell.nodesScaled[localIdx * 2], cell.nodesScaled[localIdx * 2 + 1]];
  }

  private async mergedEdgesAt(
    latE7: number,
    lonE7: number,
    travel: DriveTravelMode,
    highwayOnly: boolean,
    prevCoordKey?: string,
    avoidEdgeKeys?: ReadonlySet<string>,
  ): Promise<MergedEdge[]> {
    const [la, lo] = cellKeyForE7(latE7, lonE7, this.cellScale);
    const owners = this.spatialCells.get(cellKeyStr(la, lo));
    if (!owners || owners.length === 0) return [];

    const ck = coordKeyStr(latE7, lonE7);
    const out: MergedEdge[] = [];
    const seen = new Set<string>();
    const modeBit =
      travel === 'drive' || travel === 'overland' ? TURN_CAR_BIT : travel === 'bike' ? TURN_BIKE_BIT : 0;

    for (const { archiveIdx, cellId } of owners) {
      const cell = await this.getCell(archiveIdx, cellId);
      if (!cell) continue;
      const localIdx = cell.coordToLocal.get(ck);
      if (localIdx === undefined) continue;

      const arch = this.archives[archiveIdx];
      const viaGlobal = arch.index.cells[cellId].baseNode + localIdx;
      const eStart = cell.cellAdj[localIdx];
      const eEnd = cell.cellAdj[localIdx + 1];

      // Check SZTR v1 turn restrictions at this via node if coming from prevCoordKey
      let forbiddenTargets: Set<number> | null = null;
      let onlyTargets: Set<number> | null = null;
      if (prevCoordKey && modeBit !== 0) {
        const trs = cell.restrictionsByVia.get(viaGlobal);
        if (trs && trs.length > 0) {
          for (const tr of trs) {
            if ((tr.flags & modeBit) === 0) continue;
            const fromCoord = await this.resolveNodeCoord(archiveIdx, tr.fromGlobal);
            if (!fromCoord) continue;
            if (coordKeyStr(fromCoord[0], fromCoord[1]) !== prevCoordKey) continue;
            if ((tr.flags & TURN_ONLY_BIT) !== 0) {
              if (!onlyTargets) onlyTargets = new Set();
              onlyTargets.add(tr.toGlobal);
            } else {
              if (!forbiddenTargets) forbiddenTargets = new Set();
              forbiddenTargets.add(tr.toGlobal);
            }
          }
        }
      }

      for (let ei = eStart; ei < eEnd; ei++) {
        const b = ei * 5;
        const dstGlobal = cell.edges[b];
        const speedDist = cell.edges[b + 1];
        const geomLocalIdx = cell.edges[b + 2];
        const nameIdx = cell.edges[b + 3];
        const ca = cell.edges[b + 4];

        if (highwayOnly && !isHighwayClass(ca)) continue;
        if (onlyTargets && !onlyTargets.has(dstGlobal)) continue;
        if (forbiddenTargets && forbiddenTargets.has(dstGlobal)) continue;
        const [cost] = edgeCostForMode(travel, speedDist, ca);
        if (cost < 0) continue;

        const dstCoord = await this.resolveNodeCoord(archiveIdx, dstGlobal);
        if (!dstCoord) continue;

        if (avoidEdgeKeys && avoidEdgeKeys.size > 0) {
          const fwdKey = makeSzciEdgeKey(latE7, lonE7, dstCoord[0], dstCoord[1]);
          const revKey = makeSzciEdgeKey(dstCoord[0], dstCoord[1], latE7, lonE7);
          if (avoidEdgeKeys.has(fwdKey) || avoidEdgeKeys.has(revKey)) {
            continue;
          }
        }

        const dedupKey = `${dstCoord[0]},${dstCoord[1]}|${speedDist}|${ca & 0x3ff}`;
        if (seen.has(dedupKey)) continue;
        seen.add(dedupKey);

        out.push({
          dstLatE7: dstCoord[0],
          dstLonE7: dstCoord[1],
          speedDist,
          ca,
          archiveIdx,
          cellId,
          geomLocalIdx,
          roadName: arch.index.getName(nameIdx),
          srcGlobalNode: viaGlobal,
          dstGlobalNode: dstGlobal,
        });
      }
    }

    return out;
  }

  async snapNearest(
    lat: number,
    lon: number,
    travel: DriveTravelMode = 'drive',
    isDest = false,
    maxRadiusM = 25_000,
    pavedOnly = false,
  ): Promise<[number, number] | null> {
    if (this.archives.length === 0) return null;
    const latE7 = Math.round(lat * 1e7);
    const lonE7 = Math.round(lon * 1e7);
    const [la0, lo0] = cellKeyForE7(latE7, lonE7, this.cellScale);

    let bestDist = maxRadiusM;
    let bestCoord: [number, number] | null = null;
    const maxCellRadius = maxRadiusM <= 1500 ? 1 : 2;

    for (let radius = 0; radius <= maxCellRadius; radius++) {
      for (let dla = -radius; dla <= radius; dla++) {
        for (let dlo = -radius; dlo <= radius; dlo++) {
          if (radius > 0 && Math.max(Math.abs(dla), Math.abs(dlo)) < radius) continue;
          const owners = this.spatialCells.get(cellKeyStr(la0 + dla, lo0 + dlo));
          if (!owners) continue;
          for (const { archiveIdx, cellId } of owners) {
            const cell = await this.getCell(archiveIdx, cellId);
            if (!cell) continue;
            const ns = cell.nodesScaled;
            const adj = cell.cellAdj;
            const edges = cell.edges;
            for (let li = 0; li < cell.nodeCount; li++) {
              let usable = false;
              for (let ei = adj[li]; ei < adj[li + 1]; ei++) {
                const sd = edges[ei * 5 + 1];
                const ca = edges[ei * 5 + 4];
                const cls = ca & 0x1f;
                if (pavedOnly && (cls < 1 || cls > PAVED_ROAD_CLASS_MAX)) continue;
                const [c] = edgeCostForMode(travel, sd, ca);
                if (
                  c >= 0 ||
                  (isDest && (travel === 'drive' || travel === 'overland') && (ca & NO_MOTOR_BIT) === 0)
                ) {
                  usable = true;
                  break;
                }
              }
              if (!usable && isDest && !pavedOnly && adj[li] === adj[li + 1]) {
                usable = true;
              }
              if (!usable) continue;
              const nlat = ns[li * 2];
              const nlon = ns[li * 2 + 1];
              const d = haversineMeters(lat, lon, nlat / 1e7, nlon / 1e7);
              if (d < bestDist) {
                bestDist = d;
                bestCoord = [nlat, nlon];
              }
            }
          }
        }
      }
      if (bestCoord && (radius >= 1 || bestDist <= 100)) return bestCoord;
    }
    return bestCoord;
  }

  private async findNearestHighwayCoord(
    seed: [number, number],
    travel: DriveTravelMode,
    runSeq: number,
    maxPops = 8000,
    avoidEdgeKeys?: ReadonlySet<string>,
  ): Promise<[number, number] | null> {
    const startKey = coordKeyStr(seed[0], seed[1]);
    const visited = new Set<string>([startKey]);
    const q: Array<[number, number]> = [seed];
    let head = 0;
    while (head < q.length && head < maxPops) {
      if (runSeq !== this.activeRunSeq) return null;
      if ((head & 1023) === 1023) await yieldToEventLoop();
      const cur = q[head++];
      const edges = await this.mergedEdgesAt(cur[0], cur[1], travel, false, undefined, avoidEdgeKeys);
      for (const e of edges) {
        if (isHighwayClass(e.ca)) return cur;
      }
      for (const e of edges) {
        const nk = coordKeyStr(e.dstLatE7, e.dstLonE7);
        if (!visited.has(nk)) {
          visited.add(nk);
          q.push([e.dstLatE7, e.dstLonE7]);
        }
      }
    }
    return null;
  }

  private async runAStar(
    start: [number, number],
    end: [number, number],
    opts: {
      travel: DriveTravelMode;
      highwayOnly: boolean;
      greedyWeight: number;
      popLimit: number;
      runSeq: number;
      avoidEdgeKeys?: ReadonlySet<string>;
      onProgress?: (pops: number) => void;
    },
  ): Promise<{
    coords: Array<[number, number]>;
    edges: RoutedEdgeRecord[];
    distanceM: number;
    durationS: number;
    roads: string[];
    archivesUsed: string[];
    pops: number;
  } | null> {
    const startKey = coordKeyStr(start[0], start[1]);
    const endKey = coordKeyStr(end[0], end[1]);
    if (startKey === endKey) {
      return {
        coords: [[start[1] / 1e7, start[0] / 1e7]],
        edges: [],
        distanceM: 0,
        durationS: 0,
        roads: [],
        archivesUsed: [],
        pops: 0,
      };
    }

    const heurMps =
      (opts.travel === 'drive' || opts.travel === 'overland' ? 120 : opts.travel === 'bike' ? 18 : 5) / 3.6;
    const endLat = end[0] / 1e7;
    const endLon = end[1] / 1e7;

    const gCost = new Map<string, number>([[startKey, 0]]);
    const gTime = new Map<string, number>([[startKey, 0]]);
    const coordByKey = new Map<string, [number, number]>([
      [startKey, start],
      [endKey, end],
    ]);
    const prev = new Map<
      string,
      {
        srcKey: string;
        edge: MergedEdge;
        durationS: number;
      }
    >();
    const closed = new Set<string>();
    const heap = new MinHeap<string>();
    const h0 =
      (haversineMeters(start[0] / 1e7, start[1] / 1e7, endLat, endLon) / heurMps) *
      opts.greedyWeight;
    heap.push(h0, startKey);

    let pops = 0;
    while (heap.size > 0 && pops < opts.popLimit) {
      if (opts.runSeq !== this.activeRunSeq) return null;
      if ((pops & 4095) === 4095) {
        opts.onProgress?.(pops);
        await yieldToEventLoop();
      }
      const curKey = heap.pop()!;
      if (closed.has(curKey)) continue;
      closed.add(curKey);
      pops++;
      if (curKey === endKey) break;

      const curCoord = coordByKey.get(curKey)!;
      const curG = gCost.get(curKey) ?? Infinity;
      const curT = gTime.get(curKey) ?? 0;
      const prevStep = prev.get(curKey);
      const edges = await this.mergedEdgesAt(
        curCoord[0],
        curCoord[1],
        opts.travel,
        opts.highwayOnly,
        prevStep?.srcKey,
        opts.avoidEdgeKeys,
      );

      for (const e of edges) {
        const nk = coordKeyStr(e.dstLatE7, e.dstLonE7);
        if (closed.has(nk)) continue;
        const [ecost, etime] = edgeCostForMode(opts.travel, e.speedDist, e.ca);
        if (ecost < 0) continue;
        const ng = curG + ecost;
        if (ng < (gCost.get(nk) ?? Infinity)) {
          gCost.set(nk, ng);
          gTime.set(nk, curT + etime);
          coordByKey.set(nk, [e.dstLatE7, e.dstLonE7]);
          prev.set(nk, { srcKey: curKey, edge: e, durationS: etime });
          const h =
            (haversineMeters(e.dstLatE7 / 1e7, e.dstLonE7 / 1e7, endLat, endLon) / heurMps) *
            opts.greedyWeight;
          heap.push(ng + h, nk);
        }
      }
    }

    if (!prev.has(endKey)) return null;

    const segs: Array<{ srcCoord: [number, number]; dstCoord: [number, number]; edge: MergedEdge; durationS: number }> = [];
    let walkKey = endKey;
    while (walkKey !== startKey) {
      const step = prev.get(walkKey);
      if (!step) return null;
      segs.push({
        srcCoord: coordByKey.get(step.srcKey)!,
        dstCoord: coordByKey.get(walkKey)!,
        edge: step.edge,
        durationS: step.durationS,
      });
      walkKey = step.srcKey;
    }
    segs.reverse();

    const coords: Array<[number, number]> = [[start[1] / 1e7, start[0] / 1e7]];
    const edgeRecords: RoutedEdgeRecord[] = [];
    const roads: string[] = [];
    const archivesUsed: string[] = [];
    let totalDistM = 0;

    for (const seg of segs) {
      const distM = (seg.edge.speedDist & 0xffffff) / 10;
      totalDistM += distM;
      const aid = this.archives[seg.edge.archiveIdx]?.source.id ?? 'routing';
      if (!archivesUsed.includes(aid)) archivesUsed.push(aid);
      if (seg.edge.roadName && roads[roads.length - 1] !== seg.edge.roadName) {
        roads.push(seg.edge.roadName);
      }

      const coordStartIdx = coords.length - 1;
      if (seg.edge.geomLocalIdx !== NO_GEOM) {
        const cell = await this.getCell(seg.edge.archiveIdx, seg.edge.cellId);
        if (cell && seg.edge.geomLocalIdx < cell.geomCount) {
          const gs = cell.geomOffsets[seg.edge.geomLocalIdx];
          const ge = cell.geomOffsets[seg.edge.geomLocalIdx + 1];
          const pts = decodeGeomPoints(cell.geomBlob, gs, ge);
          if ((seg.edge.ca & GEOM_REVERSED_BIT) !== 0) pts.reverse();
          for (const pt of pts) coords.push(pt);
        }
      }
      coords.push([seg.dstCoord[1] / 1e7, seg.dstCoord[0] / 1e7]);
      const coordEndIdx = coords.length - 1;

      edgeRecords.push({
        fromCoord: [seg.srcCoord[1] / 1e7, seg.srcCoord[0] / 1e7],
        toCoord: [seg.dstCoord[1] / 1e7, seg.dstCoord[0] / 1e7],
        distM,
        durationS: seg.durationS,
        roadName: seg.edge.roadName,
        classAccess: seg.edge.ca,
        highwayClass: seg.edge.ca & 0x1f,
        coordStartIdx,
        coordEndIdx,
        archiveId: aid,
        edgeKey: makeSzciEdgeKey(seg.srcCoord[0], seg.srcCoord[1], seg.dstCoord[0], seg.dstCoord[1]),
        isOffroad: false,
      });
    }

    return {
      coords,
      edges: edgeRecords,
      distanceM: totalDistM,
      durationS: gTime.get(endKey) ?? 0,
      roads,
      archivesUsed,
      pops,
    };
  }

  private async routeLeg(
    from: DriveWaypoint,
    to: DriveWaypoint,
    travel: DriveTravelMode,
    runSeq: number,
    onProgress?: (status: string) => void,
    avoidEdgeKeys?: ReadonlySet<string>,
  ): Promise<{
    coords: Array<[number, number]>;
    edges: RoutedEdgeRecord[];
    distanceM: number;
    durationS: number;
    roads: string[];
    archivesUsed: string[];
    pops: number;
  } | null> {
    const src = await this.snapNearest(from.lat, from.lon, travel, false);
    const dst = await this.snapNearest(to.lat, to.lon, travel, true);
    if (!src || !dst) return null;

    const crowKm = haversineMeters(src[0] / 1e7, src[1] / 1e7, dst[0] / 1e7, dst[1] / 1e7) / 1000;

    // Two-phase highway-accelerated routing for long drive/overland legs (>= 80 km)
    if ((travel === 'drive' || travel === 'overland') && crowKm >= 80) {
      onProgress?.('Finding highway corridor…');
      const hwSrc = await this.findNearestHighwayCoord(src, travel, runSeq, 8000, avoidEdgeKeys);
      const hwDst = await this.findNearestHighwayCoord(dst, travel, runSeq, 8000, avoidEdgeKeys);
      if (hwSrc && hwDst) {
        const legA = await this.runAStar(src, hwSrc, {
          travel,
          highwayOnly: false,
          greedyWeight: 1.0,
          popLimit: 120_000,
          runSeq,
          avoidEdgeKeys,
        });
        onProgress?.('Routing interstate backbone…');
        const legB = legA
          ? await this.runAStar(hwSrc, hwDst, {
              travel,
              highwayOnly: true,
              greedyWeight: 1.15,
              popLimit: 300_000,
              runSeq,
              avoidEdgeKeys,
            })
          : null;
        const legC = legB
          ? await this.runAStar(hwDst, dst, {
              travel,
              highwayOnly: false,
              greedyWeight: 1.0,
              popLimit: 120_000,
              runSeq,
              avoidEdgeKeys,
            })
          : null;

        if (legA && legB && legC) {
          const coords: Array<[number, number]> = [...legA.coords];
          const edges: RoutedEdgeRecord[] = [...legA.edges];
          for (const leg of [legB, legC]) {
            const offset = coords.length - 1;
            coords.push(...leg.coords.slice(1));
            for (const er of leg.edges) {
              edges.push({
                ...er,
                coordStartIdx: er.coordStartIdx + offset,
                coordEndIdx: er.coordEndIdx + offset,
              });
            }
          }
          const roads: string[] = [];
          const archivesUsed: string[] = [];
          for (const leg of [legA, legB, legC]) {
            for (const r of leg.roads) if (roads[roads.length - 1] !== r) roads.push(r);
            for (const a of leg.archivesUsed) if (!archivesUsed.includes(a)) archivesUsed.push(a);
          }
          return {
            coords,
            edges,
            distanceM: legA.distanceM + legB.distanceM + legC.distanceM,
            durationS: legA.durationS + legB.durationS + legC.durationS,
            roads,
            archivesUsed,
            pops: legA.pops + legB.pops + legC.pops,
          };
        }
      }
    }

    onProgress?.('Computing optimal route…');
    if (crowKm < 160) {
      const opt = await this.runAStar(src, dst, {
        travel,
        highwayOnly: false,
        greedyWeight: 1.0,
        popLimit: 200_000,
        runSeq,
        avoidEdgeKeys,
      });
      if (opt) return opt;
    }

    onProgress?.('Refining route…');
    const weighted = await this.runAStar(src, dst, {
      travel,
      highwayOnly: false,
      greedyWeight: 1.25,
      popLimit: 250_000,
      runSeq,
      avoidEdgeKeys,
    });
    if (weighted) return weighted;

    return this.runAStar(src, dst, {
      travel,
      highwayOnly: false,
      greedyWeight: 1.65,
      popLimit: 350_000,
      runSeq,
      avoidEdgeKeys,
    });
  }

  async planRoute(
    waypoints: ReadonlyArray<DriveWaypoint>,
    travel: DriveTravelMode = 'drive',
    onProgressOrOpts?: ((status: string) => void) | PlanRouteOptions,
    extraOpts?: PlanRouteOptions,
  ): Promise<DriveRouteResult | null> {
    if (waypoints.length < 2 || this.archives.length === 0) return null;
    const onProgress =
      typeof onProgressOrOpts === 'function'
        ? onProgressOrOpts
        : (onProgressOrOpts?.onProgress ?? extraOpts?.onProgress);
    const avoidOpt =
      typeof onProgressOrOpts === 'function'
        ? extraOpts?.avoidEdgeKeys
        : (onProgressOrOpts?.avoidEdgeKeys ?? extraOpts?.avoidEdgeKeys);
    const effectiveAvoid = this.resolveAvoidSet(avoidOpt);

    const runSeq = ++this.activeRunSeq;
    const t0 = typeof performance !== 'undefined' ? performance.now() : Date.now();

    const allCoords: Array<[number, number]> = [];
    const allEdges: RoutedEdgeRecord[] = [];
    const stopEdgeBreaks: Array<{ edgeIdx: number; label: string }> = [];
    const roads: string[] = [];
    const archivesUsed: string[] = [];
    let totalDistM = 0;
    let totalDurS = 0;
    let totalPops = 0;

    for (let i = 0; i < waypoints.length - 1; i++) {
      const leg = await this.routeLeg(
        waypoints[i],
        waypoints[i + 1],
        travel,
        runSeq,
        onProgress,
        effectiveAvoid,
      );
      if (!leg || runSeq !== this.activeRunSeq) return null;

      const offset = allCoords.length === 0 ? 0 : allCoords.length - 1;
      if (allCoords.length === 0) {
        allCoords.push(...leg.coords);
      } else {
        allCoords.push(...leg.coords.slice(1));
      }
      for (const er of leg.edges) {
        allEdges.push({
          ...er,
          coordStartIdx: er.coordStartIdx + offset,
          coordEndIdx: er.coordEndIdx + offset,
        });
      }
      if (i < waypoints.length - 2) {
        stopEdgeBreaks.push({ edgeIdx: allEdges.length, label: waypoints[i + 1].label });
      }

      totalDistM += leg.distanceM;
      totalDurS += leg.durationS;
      totalPops += leg.pops;
      for (const r of leg.roads) if (roads[roads.length - 1] !== r) roads.push(r);
      for (const a of leg.archivesUsed) if (!archivesUsed.includes(a)) archivesUsed.push(a);
    }

    const maneuvers = buildTurnManeuvers(allCoords, allEdges, waypoints, stopEdgeBreaks);
    const computeMs = Math.round(
      (typeof performance !== 'undefined' ? performance.now() : Date.now()) - t0,
    );

    const geojson = buildDriveRouteGeoJson(
      [
        {
          coordinates: allCoords,
          isOffroad: false,
          distanceM: totalDistM,
          durationS: totalDurS,
        },
      ],
      waypoints,
      travel,
    );

    return {
      travelMode: travel,
      waypoints: [...waypoints],
      coordinates: allCoords,
      distanceM: totalDistM,
      durationS: totalDurS,
      maneuvers,
      roads,
      archivesUsed,
      computeMs,
      pops: totalPops,
      geojson,
      offroadDistM: 0,
      hasOffroadLeg: false,
      edges: allEdges,
    };
  }
}

export interface RouteGeoJsonLeg {
  coordinates: Array<[number, number]>;
  isOffroad: boolean;
  distanceM: number;
  durationS: number;
}

export function buildDriveRouteGeoJson(
  legs: ReadonlyArray<RouteGeoJsonLeg>,
  waypoints: ReadonlyArray<DriveWaypoint>,
  travelMode: DriveTravelMode,
): GeoJSON.FeatureCollection {
  const features: GeoJSON.Feature[] = [];
  for (const leg of legs) {
    if (leg.coordinates.length < 2) continue;
    features.push({
      type: 'Feature',
      properties: {
        kind: leg.isOffroad ? 'drive-route-offroad-line' : 'drive-route-line',
        travelMode,
        isOffroad: leg.isOffroad,
        distanceM: Math.round(leg.distanceM),
        durationS: Math.round(leg.durationS),
      },
      geometry: {
        type: 'LineString',
        coordinates: leg.coordinates,
      },
    });
  }
  waypoints.forEach((wp, idx) => {
    features.push({
      type: 'Feature',
      properties: {
        kind:
          idx === 0
            ? 'drive-wp-start'
            : idx === waypoints.length - 1
              ? 'drive-wp-end'
              : 'drive-wp-stop',
        index: idx,
        label: wp.label,
      },
      geometry: {
        type: 'Point',
        coordinates: [wp.lon, wp.lat],
      },
    });
  });
  return {
    type: 'FeatureCollection',
    features,
  };
}

function edgeInitialBearing(coords: ReadonlyArray<[number, number]>, er: RoutedEdgeRecord): number {
  const i0 = Math.max(0, Math.min(coords.length - 2, er.coordStartIdx));
  const i1 = Math.min(coords.length - 1, Math.max(i0 + 1, Math.min(er.coordEndIdx, i0 + 2)));
  return bearingDeg(coords[i0][1], coords[i0][0], coords[i1][1], coords[i1][0]);
}

function edgeFinalBearing(coords: ReadonlyArray<[number, number]>, er: RoutedEdgeRecord): number {
  const i1 = Math.max(1, Math.min(coords.length - 1, er.coordEndIdx));
  const i0 = Math.max(0, Math.min(i1 - 1, Math.max(er.coordStartIdx, i1 - 2)));
  return bearingDeg(coords[i0][1], coords[i0][0], coords[i1][1], coords[i1][0]);
}

export function classifyTurnAngle(deltaDeg: number): ManeuverKind {
  const abs = Math.abs(deltaDeg);
  if (abs >= 145) return 'uturn';
  if (abs >= 110) return deltaDeg < 0 ? 'sharp-left' : 'sharp-right';
  if (abs >= 42) return deltaDeg < 0 ? 'turn-left' : 'turn-right';
  if (abs >= 20) return deltaDeg < 0 ? 'slight-left' : 'slight-right';
  return 'continue';
}

export function formatOffroadTransitionText(
  direction: 'enter-trail' | 'return-road',
  roadName: string,
): string {
  const clean = roadName.trim();
  if (direction === 'return-road') {
    return clean ? `Return to road onto ${clean}` : 'Return to paved road';
  }
  return clean
    ? `Enter 4x4 high-clearance trail onto ${clean}`
    : 'Enter 4x4 high-clearance trail';
}

export function formatManeuverText(kind: ManeuverKind, roadName: string, bearingAfterDeg: number): string {
  const target = roadName ? ` onto ${roadName}` : '';
  switch (kind) {
    case 'depart':
      return roadName
        ? `Head ${compassDirection(bearingAfterDeg)} on ${roadName}`
        : `Head ${compassDirection(bearingAfterDeg)}`;
    case 'turn-left':
      return `Turn left${target}`;
    case 'turn-right':
      return `Turn right${target}`;
    case 'slight-left':
      return `Keep left${target}`;
    case 'slight-right':
      return `Keep right${target}`;
    case 'sharp-left':
      return `Sharp left${target}`;
    case 'sharp-right':
      return `Sharp right${target}`;
    case 'uturn':
      return `Make a U-turn${target}`;
    case 'roundabout-enter':
      return roadName ? `Enter roundabout toward ${roadName}` : 'Enter roundabout';
    case 'roundabout-exit':
      return roadName ? `Exit roundabout onto ${roadName}` : 'Exit roundabout';
    case 'ramp':
      return roadName ? `Take ramp onto ${roadName}` : 'Take highway ramp';
    case 'offroad-transition':
      return formatOffroadTransitionText('enter-trail', roadName);
    case 'continue':
      return roadName ? `Continue onto ${roadName}` : 'Continue straight';
    case 'stop':
      return roadName ? `Arrive at stop: ${roadName}` : 'Arrive at intermediate stop';
    case 'arrive':
      return roadName ? `Arrive at ${roadName}` : 'Arrive at destination';
  }
}

export function buildTurnManeuvers(
  coords: ReadonlyArray<[number, number]>,
  edges: ReadonlyArray<RoutedEdgeRecord>,
  waypoints: ReadonlyArray<DriveWaypoint>,
  stopEdgeBreaks: ReadonlyArray<{ edgeIdx: number; label: string }> = [],
): DriveManeuver[] {
  if (coords.length === 0) return [];
  const destLabel = waypoints[waypoints.length - 1]?.label ?? 'Destination';

  if (edges.length === 0) {
    const pt = coords[0];
    return [
      {
        index: 0,
        kind: 'arrive',
        instruction: formatManeuverText('arrive', destLabel, 0),
        roadName: destLabel,
        distanceM: 0,
        durationS: 0,
        cumulativeDistM: 0,
        coordIdx: 0,
        lon: pt[0],
        lat: pt[1],
        bearingAfterDeg: 0,
        highwayClass: 0,
      },
    ];
  }

  const stopMap = new Map<number, string>();
  for (const sb of stopEdgeBreaks) stopMap.set(sb.edgeIdx, sb.label);

  const maneuvers: DriveManeuver[] = [];
  const firstEdge = edges[0];
  const initBearing = edgeInitialBearing(coords, firstEdge);
  maneuvers.push({
    index: 0,
    kind: 'depart',
    instruction: formatManeuverText('depart', firstEdge.roadName, initBearing),
    roadName: firstEdge.roadName,
    distanceM: firstEdge.distM,
    durationS: firstEdge.durationS,
    cumulativeDistM: 0,
    coordIdx: firstEdge.coordStartIdx,
    lon: coords[firstEdge.coordStartIdx][0],
    lat: coords[firstEdge.coordStartIdx][1],
    bearingAfterDeg: initBearing,
    highwayClass: firstEdge.highwayClass,
  });

  let cumDist = firstEdge.distM;

  for (let i = 1; i < edges.length; i++) {
    const prev = edges[i - 1];
    const cur = edges[i];

    // Emit intermediate stop maneuver if this edge begins a new waypoint leg
    const stopLabel = stopMap.get(i);
    if (stopLabel) {
      const sp = coords[cur.coordStartIdx];
      const bAfter = edgeInitialBearing(coords, cur);
      maneuvers.push({
        index: maneuvers.length,
        kind: 'stop',
        instruction: formatManeuverText('stop', stopLabel, bAfter),
        roadName: stopLabel,
        distanceM: 0,
        durationS: 0,
        cumulativeDistM: cumDist,
        coordIdx: cur.coordStartIdx,
        lon: sp[0],
        lat: sp[1],
        bearingAfterDeg: bAfter,
        highwayClass: cur.highwayClass,
      });
    }

    const prevRound = isRoundaboutClass(prev.classAccess);
    const curRound = isRoundaboutClass(cur.classAccess);
    const prevLink = isLinkClass(prev.classAccess);
    const curLink = isLinkClass(cur.classAccess);

    const bIn = edgeFinalBearing(coords, prev);
    const bOut = edgeInitialBearing(coords, cur);
    const delta = signedAngleDiffDeg(bIn, bOut);

    let emitKind: ManeuverKind | null = null;
    let displayRoad = cur.roadName;

    if (curRound && !prevRound) {
      emitKind = 'roundabout-enter';
      // Look ahead for the exit road name
      for (let j = i + 1; j < Math.min(edges.length, i + 12); j++) {
        if (!isRoundaboutClass(edges[j].classAccess) && edges[j].roadName) {
          displayRoad = edges[j].roadName;
          break;
        }
      }
    } else if (!curRound && prevRound) {
      emitKind = 'roundabout-exit';
    } else if (curLink && !prevLink && Math.abs(delta) >= 15) {
      emitKind = 'ramp';
      if (!displayRoad) {
        for (let j = i + 1; j < Math.min(edges.length, i + 6); j++) {
          if (edges[j].roadName) {
            displayRoad = edges[j].roadName;
            break;
          }
        }
      }
    } else if (!curRound) {
      const turnKind = classifyTurnAngle(delta);
      const nameChanged =
        Boolean(cur.roadName) &&
        Boolean(prev.roadName) &&
        cur.roadName.toLowerCase() !== prev.roadName.toLowerCase();

      if (turnKind !== 'continue') {
        // Ignore trivial micro-jog under 25m on the same named road unless sharp
        const sameRoadMicro =
          !nameChanged && Math.abs(delta) < 42 && (cur.distM < 25 || prev.distM < 25);
        if (!sameRoadMicro) {
          emitKind = turnKind;
        }
      } else if (nameChanged && Math.abs(delta) >= 14) {
        emitKind = 'continue';
      }
    }

    if (emitKind) {
      const pt = coords[cur.coordStartIdx];
      maneuvers.push({
        index: maneuvers.length,
        kind: emitKind,
        instruction: formatManeuverText(emitKind, displayRoad, bOut),
        roadName: displayRoad,
        distanceM: cur.distM,
        durationS: cur.durationS,
        cumulativeDistM: cumDist,
        coordIdx: cur.coordStartIdx,
        lon: pt[0],
        lat: pt[1],
        bearingAfterDeg: bOut,
        highwayClass: cur.highwayClass,
      });
    } else {
      // Accumulate distance and time onto the active maneuver
      const last = maneuvers[maneuvers.length - 1];
      last.distanceM += cur.distM;
      last.durationS += cur.durationS;
      if (!last.roadName && cur.roadName) {
        last.roadName = cur.roadName;
      }
    }

    cumDist += cur.distM;
  }

  const endPt = coords[coords.length - 1];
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

  return maneuvers;
}

export function projectGpsOntoRoute(
  route: DriveRouteResult,
  lat: number,
  lon: number,
  nowMs = Date.now(),
): GpsRouteProgress {
  const coords = route.coordinates;
  let bestDistM = Infinity;
  let bestAlongM = 0;
  let bestBearing = 0;
  let bestLon = lon;
  let bestLat = lat;

  let accumM = 0;
  const cosLat = Math.max(0.1, Math.cos(lat * DEG2RAD));
  const mPerDegLat = 111_320;
  const mPerDegLon = 111_320 * cosLat;

  for (let i = 0; i < coords.length - 1; i++) {
    const [lon0, lat0] = coords[i];
    const [lon1, lat1] = coords[i + 1];
    const segLen = haversineMeters(lat0, lon0, lat1, lon1);
    if (segLen < 0.01) continue;

    const ax = (lon - lon0) * mPerDegLon;
    const ay = (lat - lat0) * mPerDegLat;
    const bx = (lon1 - lon0) * mPerDegLon;
    const by = (lat1 - lat0) * mPerDegLat;
    const lenSq = bx * bx + by * by;
    const t = lenSq > 1e-6 ? Math.max(0, Math.min(1, (ax * bx + ay * by) / lenSq)) : 0;

    const projLon = lon0 + t * (lon1 - lon0);
    const projLat = lat0 + t * (lat1 - lat0);
    const crossM = haversineMeters(lat, lon, projLat, projLon);

    if (crossM < bestDistM) {
      bestDistM = crossM;
      bestAlongM = accumM + t * segLen;
      bestBearing = bearingDeg(lat0, lon0, lat1, lon1);
      bestLon = projLon;
      bestLat = projLat;
    }
    accumM += segLen;
  }

  const totalDistM = Math.max(route.distanceM, accumM, 1);
  const remainingDistM = Math.max(0, totalDistM - bestAlongM);
  const fracRem = remainingDistM / totalDistM;
  const remainingSec = Math.max(0, route.durationS * fracRem);
  const eta = new Date(nowMs + remainingSec * 1000);

  // Pick the upcoming maneuver strictly ahead of distAlongM + 8m
  let currentIdx = route.maneuvers.length - 1;
  for (let i = 1; i < route.maneuvers.length; i++) {
    if (route.maneuvers[i].cumulativeDistM > bestAlongM + 8) {
      currentIdx = i;
      break;
    }
  }
  const currentManeuver = route.maneuvers[currentIdx] ?? route.maneuvers[0];
  const nextManeuver =
    currentIdx + 1 < route.maneuvers.length ? route.maneuvers[currentIdx + 1] : null;
  const distToNextTurnM = Math.max(0, currentManeuver.cumulativeDistM - bestAlongM);

  const offRouteThresholdM =
    route.travelMode === 'drive' || route.travelMode === 'overland' ? 65 : 45;
  const isOffRoute = bestDistM > offRouteThresholdM;
  const hasArrived = remainingDistM < 35 && bestDistM < 60;

  return {
    distAlongM: bestAlongM,
    crossTrackM: bestDistM,
    remainingDistM,
    remainingSec,
    eta,
    currentManeuver,
    nextManeuver,
    distToNextTurnM,
    routeBearingDeg: bestBearing,
    snappedLon: bestLon,
    snappedLat: bestLat,
    isOffRoute,
    hasArrived,
  };
}

function escapeXml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

export function buildDriveRouteGpx(route: DriveRouteResult, title = 'NoSignalMaps Drive Route'): string {
  const iso = new Date().toISOString();
  const wpts = route.waypoints
    .map(
      (w, idx) =>
        `  <wpt lat="${w.lat.toFixed(6)}" lon="${w.lon.toFixed(6)}"><name>${escapeXml(w.label || `Stop ${idx + 1}`)}</name></wpt>`,
    )
    .join('\n');
  const rtepts = route.maneuvers
    .map(
      (m) =>
        `    <rtept lat="${m.lat.toFixed(6)}" lon="${m.lon.toFixed(6)}"><name>${escapeXml(m.instruction)}</name></rtept>`,
    )
    .join('\n');
  const trkpts = route.coordinates
    .map(([lon, lat]) => `      <trkpt lat="${lat.toFixed(6)}" lon="${lon.toFixed(6)}"/>`)
    .join('\n');

  return (
    `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<gpx version="1.1" creator="NoSignalMaps Drive" xmlns="http://www.topografix.com/GPX/1/1">\n` +
    `  <metadata><name>${escapeXml(title)}</name><time>${iso}</time></metadata>\n` +
    `${wpts}\n` +
    `  <rte>\n    <name>${escapeXml(title)}</name>\n${rtepts}\n  </rte>\n` +
    `  <trk>\n    <name>${escapeXml(title)}</name>\n    <trkseg>\n${trkpts}\n    </trkseg>\n  </trk>\n` +
    `</gpx>\n`
  );
}
