import { Capacitor } from '@capacitor/core';
import { Directory, Filesystem } from '@capacitor/filesystem';
import { Share } from '@capacitor/share';
import * as maplibregl from 'maplibre-gl';
import {
  collectElevationPatchForBounds,
  sampleElevationAndSlope,
  type CompareTier,
} from '../../../../viewer/src/protocol/terrain_relief_proto';
import {
  renderLosSvg,
  type LosAnalysisResult,
  type LosSamplePoint,
} from '../../../../viewer/src/tools/los_profile';
import {
  haversineMeters,
  RoutePlanner,
  type RouteFilterOptions,
} from '../../../../viewer/src/tools/route_planner';

export type MobileRouteMode = 'auto' | 'dem-offtrail';

export interface MobileRouteWaypoint {
  lon: number;
  lat: number;
  label?: string;
}

export interface DemElevationPatch {
  grid: Float32Array;
  width: number;
  height: number;
  bounds: [number, number, number, number];
}

export interface MobileRouteOptions {
  mode?: MobileRouteMode;
  trailsGeoJson?: GeoJSON.FeatureCollection;
  snapRadiusM?: number;
  maxSlopeDeg?: number;
  gridSize?: number;
  compareTier?: CompareTier;
  elevationGridLoader?: (
    bounds: [number, number, number, number],
    gridSize: number,
  ) => Promise<DemElevationPatch>;
  elevationSampler?: (
    lon: number,
    lat: number,
  ) => Promise<{ elevM: number | null; slopeDeg: number | null }>;
}

export interface MobileRouteLegInfo {
  index: number;
  engine: 'trail-astar' | 'dem-astar' | 'direct';
  distanceM: number;
  durationMin: number;
  ascentM: number;
  descentM: number;
  maxSlopeDeg: number;
  snappedToTrail: boolean;
  trailNames: string[];
}

export interface MobileRouteResult {
  coordinates: Array<[number, number]>;
  waypoints: MobileRouteWaypoint[];
  distanceKm: number;
  distanceMi: number;
  durationMin: number;
  ascentM: number;
  descentM: number;
  maxSlopeDeg: number;
  minElevM: number;
  maxElevM: number;
  legs: MobileRouteLegInfo[];
  samples: LosSamplePoint[];
  usedDemFallback: boolean;
  snappedTrailLegs: number;
  geojson: GeoJSON.FeatureCollection;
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

function toblerSpeedKmh(slopeRatio: number): number {
  return Math.max(0.35, 6.0 * Math.exp(-3.5 * Math.abs(slopeRatio + 0.05)));
}

const MAX_TOBLER_MPS = (6.0 * 1000) / 3600;

function samplePatchBilinear(
  patch: DemElevationPatch,
  lon: number,
  lat: number,
): number | null {
  const [minLon, minLat, maxLon, maxLat] = patch.bounds;
  if (lon < minLon || lon > maxLon || lat < minLat || lat > maxLat) return null;
  const u = ((lon - minLon) / Math.max(1e-9, maxLon - minLon)) * (patch.width - 1);
  const v = ((maxLat - lat) / Math.max(1e-9, maxLat - minLat)) * (patch.height - 1);
  const x0 = Math.max(0, Math.min(patch.width - 2, Math.floor(u)));
  const y0 = Math.max(0, Math.min(patch.height - 2, Math.floor(v)));
  const wx = Math.max(0, Math.min(1, u - x0));
  const wy = Math.max(0, Math.min(1, v - y0));

  const v00 = patch.grid[y0 * patch.width + x0];
  const v10 = patch.grid[y0 * patch.width + x0 + 1];
  const v01 = patch.grid[(y0 + 1) * patch.width + x0];
  const v11 = patch.grid[(y0 + 1) * patch.width + x0 + 1];
  if (v00 <= -9000 || v10 <= -9000 || v01 <= -9000 || v11 <= -9000) {
    const nn = patch.grid[Math.round(v) * patch.width + Math.round(u)];
    return nn > -9000 ? nn : null;
  }
  return (v00 * (1 - wx) + v10 * wx) * (1 - wy) + (v01 * (1 - wx) + v11 * wx) * wy;
}

/**
 * Automatic DEM slope-cost A* grid router for offline backcountry routing
 * when no trail GeoJSON is loaded or waypoints lie off-trail.
 * Minimizes Tobler hiking time + nonlinear steepness penalty so routes
 * naturally contour around cliffs and steep ridges.
 */
export async function computeDemSlopeAStarLeg(
  a: [number, number],
  b: [number, number],
  opts: {
    maxSlopeDeg?: number;
    gridSize?: number;
    compareTier?: CompareTier;
    elevationGridLoader?: MobileRouteOptions['elevationGridLoader'];
    elevationSampler?: MobileRouteOptions['elevationSampler'];
  } = {},
): Promise<{ coords: Array<[number, number]>; engine: 'dem-astar' | 'direct' }> {
  const distM = haversineMeters(a, b);
  if (distM < 30 || distM > 40_000) {
    return { coords: [a, b], engine: 'direct' };
  }

  const N = Math.max(12, Math.min(32, Math.round(opts.gridSize ?? 20)));
  const maxSlopeDeg = opts.maxSlopeDeg ?? 40;
  const compareTier = opts.compareTier ?? '1m';

  const padLon = Math.max(Math.abs(b[0] - a[0]) * 0.4, 0.0028);
  const padLat = Math.max(Math.abs(b[1] - a[1]) * 0.4, 0.0028);
  const minLon = Math.min(a[0], b[0]) - padLon;
  const maxLon = Math.max(a[0], b[0]) + padLon;
  const minLat = Math.min(a[1], b[1]) - padLat;
  const maxLat = Math.max(a[1], b[1]) + padLat;
  const bounds: [number, number, number, number] = [minLon, minLat, maxLon, maxLat];

  const ptOf = (gx: number, gy: number): [number, number] => [
    minLon + (gx / (N - 1)) * (maxLon - minLon),
    maxLat - (gy / (N - 1)) * (maxLat - minLat),
  ];

  const cellElev = new Float32Array(N * N);
  cellElev.fill(-10000);
  let validCells = 0;

  if (opts.elevationGridLoader) {
    const patch = await opts.elevationGridLoader(bounds, N);
    for (let gy = 0; gy < N; gy++) {
      for (let gx = 0; gx < N; gx++) {
        const [lon, lat] = ptOf(gx, gy);
        const e = samplePatchBilinear(patch, lon, lat);
        if (e !== null && Number.isFinite(e)) {
          cellElev[gy * N + gx] = e;
          validCells++;
        }
      }
    }
  } else if (opts.elevationSampler) {
    const tasks: Array<Promise<void>> = [];
    for (let gy = 0; gy < N; gy++) {
      for (let gx = 0; gx < N; gx++) {
        const idx = gy * N + gx;
        const [lon, lat] = ptOf(gx, gy);
        tasks.push(
          opts.elevationSampler(lon, lat).then((s) => {
            if (s.elevM !== null && Number.isFinite(s.elevM)) {
              cellElev[idx] = s.elevM;
              validCells++;
            }
          }),
        );
      }
    }
    await Promise.all(tasks);
  } else {
    const preferredZoom = distM <= 3000 ? 14 : distM <= 10_000 ? 13 : 12;
    const patch = await collectElevationPatchForBounds(bounds, compareTier, preferredZoom, 128);
    for (let gy = 0; gy < N; gy++) {
      for (let gx = 0; gx < N; gx++) {
        const [lon, lat] = ptOf(gx, gy);
        const e = samplePatchBilinear(patch, lon, lat);
        if (e !== null && Number.isFinite(e)) {
          cellElev[gy * N + gx] = e;
          validCells++;
        }
      }
    }
  }

  // If no DEM elevation tiles exist in this area, fall back gracefully to direct leg
  if (validCells < 4) {
    return { coords: [a, b], engine: 'direct' };
  }

  // Fill sparse edge nodata cells with mean valid elevation
  let sumE = 0;
  for (let i = 0; i < cellElev.length; i++) {
    if (cellElev[i] > -9000) sumE += cellElev[i];
  }
  const meanE = sumE / validCells;
  for (let i = 0; i < cellElev.length; i++) {
    if (cellElev[i] <= -9000) cellElev[i] = meanE;
  }

  const nearestCell = (pt: [number, number]): number => {
    const gx = Math.max(
      0,
      Math.min(N - 1, Math.round(((pt[0] - minLon) / Math.max(1e-9, maxLon - minLon)) * (N - 1))),
    );
    const gy = Math.max(
      0,
      Math.min(N - 1, Math.round(((maxLat - pt[1]) / Math.max(1e-9, maxLat - minLat)) * (N - 1))),
    );
    return gy * N + gx;
  };

  const startIdx = nearestCell(a);
  const goalIdx = nearestCell(b);
  if (startIdx === goalIdx) {
    return { coords: [a, b], engine: 'dem-astar' };
  }

  const gScore = new Float64Array(N * N).fill(Infinity);
  const cameFrom = new Int32Array(N * N).fill(-1);
  const closed = new Uint8Array(N * N);
  const open = new MinHeap<number>();

  gScore[startIdx] = 0;
  open.push(distM / MAX_TOBLER_MPS, startIdx);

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
      return { coords: path, engine: 'dem-astar' };
    }
    if (closed[cur]) continue;
    closed[cur] = 1;

    const cx = cur % N;
    const cy = Math.floor(cur / N);
    const cPt = ptOf(cx, cy);
    const cElev = cellElev[cur];

    for (let dy = -1; dy <= 1; dy++) {
      for (let dx = -1; dx <= 1; dx++) {
        if (dx === 0 && dy === 0) continue;
        const nx = cx + dx;
        const ny = cy + dy;
        if (nx < 0 || ny < 0 || nx >= N || ny >= N) continue;
        const nIdx = ny * N + nx;
        if (closed[nIdx]) continue;

        const nPt = ptOf(nx, ny);
        const ds = Math.max(1, haversineMeters(cPt, nPt));
        const dz = cellElev[nIdx] - cElev;
        const slopeRatio = dz / ds;
        const slopeDeg = Math.atan(Math.abs(slopeRatio)) * (180 / Math.PI);

        const speedMps = (toblerSpeedKmh(slopeRatio) * 1000) / 3600;
        let steepPenalty = 1.0;
        if (slopeDeg > maxSlopeDeg) {
          steepPenalty = 50.0;
        } else if (slopeDeg > 22) {
          const excess = (slopeDeg - 22) / 10;
          steepPenalty = 1.0 + excess * excess * 2.8;
        }

        const stepCost = (ds / speedMps) * steepPenalty;
        const tentative = gScore[cur] + stepCost;
        if (tentative < gScore[nIdx]) {
          gScore[nIdx] = tentative;
          cameFrom[nIdx] = cur;
          const h = haversineMeters(nPt, b) / MAX_TOBLER_MPS;
          open.push(tentative + h, nIdx);
        }
      }
    }
  }

  return { coords: [a, b], engine: 'direct' };
}

/**
 * Plans a multi-waypoint route wrapping `viewer/src/tools/route_planner.ts`:
 * - Uses loaded trails GeoJSON via `RoutePlanner` A* when available & within snap radius.
 * - Automatically falls back to `computeDemSlopeAStarLeg` (DEM slope-cost A* grid)
 *   whenever trails are absent or waypoints lie off-trail.
 */
export async function planMobileRoute(
  waypoints: ReadonlyArray<MobileRouteWaypoint>,
  opts: MobileRouteOptions = {},
): Promise<MobileRouteResult> {
  if (waypoints.length < 2) {
    throw new Error('At least 2 waypoints are required to plan a route.');
  }

  const mode: MobileRouteMode = opts.mode ?? 'auto';
  const snapRadiusM = opts.snapRadiusM ?? 120;
  const maxSlopeDeg = opts.maxSlopeDeg ?? 40;
  const compareTier = opts.compareTier ?? '1m';

  const planner = new RoutePlanner();
  const hasTrails =
    mode === 'auto' &&
    Boolean(opts.trailsGeoJson && Array.isArray(opts.trailsGeoJson.features) && opts.trailsGeoJson.features.length > 0);
  if (hasTrails && opts.trailsGeoJson) {
    planner.loadFromGeoJson(opts.trailsGeoJson, 20);
  }

  const allCoords: Array<[number, number]> = [];
  const legMeta: Array<{
    startIdx: number;
    endIdx: number;
    engine: 'trail-astar' | 'dem-astar' | 'direct';
    snappedToTrail: boolean;
    trailNames: string[];
  }> = [];
  let usedDemFallback = false;
  let snappedTrailLegs = 0;

  for (let i = 0; i < waypoints.length - 1; i++) {
    const wpA = waypoints[i];
    const wpB = waypoints[i + 1];
    const a: [number, number] = [wpA.lon, wpA.lat];
    const b: [number, number] = [wpB.lon, wpB.lat];

    let legCoords: Array<[number, number]> | null = null;
    let engine: 'trail-astar' | 'dem-astar' | 'direct' = 'direct';
    let snappedToTrail = false;
    let trailNames: string[] = [];

    if (hasTrails && planner.getGraph().nodes.length > 0) {
      const filterOpts: RouteFilterOptions = {
        trails: true,
        fire_roads: true,
        highways: true,
        snapRadiusM,
        compareTier,
      };
      const trailRes = await planner.planRoute(
        [
          { lon: a[0], lat: a[1], mode: 'snap-to-trail', label: wpA.label },
          { lon: b[0], lat: b[1], mode: 'snap-to-trail', label: wpB.label },
        ],
        filterOpts,
      );
      if (trailRes.legs[0]?.snappedToTrail) {
        legCoords = trailRes.coordinates;
        engine = 'trail-astar';
        snappedToTrail = true;
        trailNames = trailRes.legs[0].trailNames;
        snappedTrailLegs++;
      }
    }

    if (!legCoords) {
      const demLeg = await computeDemSlopeAStarLeg(a, b, {
        maxSlopeDeg,
        gridSize: opts.gridSize,
        compareTier,
        elevationGridLoader: opts.elevationGridLoader,
        elevationSampler: opts.elevationSampler,
      });
      legCoords = demLeg.coords;
      engine = demLeg.engine;
      if (demLeg.engine === 'dem-astar') usedDemFallback = true;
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
      engine,
      snappedToTrail,
      trailNames,
    });
  }

  // Densify coordinates for accurate elevation profile + Tobler ETA
  let totalRawDistM = 0;
  for (let i = 0; i < allCoords.length - 1; i++) {
    totalRawDistM += haversineMeters(allCoords[i], allCoords[i + 1]);
  }
  const targetSamples = Math.min(96, Math.max(12, Math.ceil(totalRawDistM / 75)));
  const segStepM = Math.max(15, totalRawDistM / targetSamples);

  const denseCoords: Array<[number, number]> = [allCoords[0]];
  const cumDists: number[] = [0];
  let runningDistM = 0;

  for (let i = 0; i < allCoords.length - 1; i++) {
    const p0 = allCoords[i];
    const p1 = allCoords[i + 1];
    const segD = haversineMeters(p0, p1);
    const subSteps = Math.max(1, Math.ceil(segD / segStepM));
    for (let s = 1; s <= subSteps; s++) {
      const t = s / subSteps;
      const pt: [number, number] = [p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t];
      runningDistM += haversineMeters(denseCoords[denseCoords.length - 1], pt);
      denseCoords.push(pt);
      cumDists.push(runningDistM);
    }
  }

  // Sample elevations along densified route
  let elevFetched: Array<{ elevM: number | null; slopeDeg: number | null }>;
  if (opts.elevationSampler) {
    elevFetched = await Promise.all(
      denseCoords.map(([lon, lat]) => opts.elevationSampler!(lon, lat)),
    );
  } else if (opts.elevationGridLoader) {
    let minLon = Infinity;
    let maxLon = -Infinity;
    let minLat = Infinity;
    let maxLat = -Infinity;
    for (const [lo, la] of denseCoords) {
      if (lo < minLon) minLon = lo;
      if (lo > maxLon) maxLon = lo;
      if (la < minLat) minLat = la;
      if (la > maxLat) maxLat = la;
    }
    const patch = await opts.elevationGridLoader(
      [minLon - 0.001, minLat - 0.001, maxLon + 0.001, maxLat + 0.001],
      64,
    );
    elevFetched = denseCoords.map(([lon, lat]) => ({
      elevM: samplePatchBilinear(patch, lon, lat),
      slopeDeg: null,
    }));
  } else {
    // Deduplicate tile fetches (<=4 concurrent) before dense sampling to avoid loopback socket resets
    const z = 14;
    const n = 1 << z;
    const uniqueReps = new Map<string, [number, number]>();
    for (const [lon, lat] of denseCoords) {
      const latRad = (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180;
      const tx = Math.max(0, Math.min(n - 1, Math.floor(((lon + 180) / 360) * n)));
      const ty = Math.max(
        0,
        Math.min(
          n - 1,
          Math.floor(((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n),
        ),
      );
      const k = `${tx}/${ty}`;
      if (!uniqueReps.has(k)) uniqueReps.set(k, [lon, lat]);
    }
    const reps = Array.from(uniqueReps.values());
    for (let i = 0; i < reps.length; i += 4) {
      await Promise.all(
        reps.slice(i, i + 4).map(([lon, lat]) => sampleElevationAndSlope(lon, lat, compareTier, z)),
      );
    }
    elevFetched = await Promise.all(
      denseCoords.map(([lon, lat]) => sampleElevationAndSlope(lon, lat, compareTier, z)),
    );
  }

  let lastValid = elevFetched.find((e) => e.elevM !== null && Number.isFinite(e.elevM))?.elevM ?? 0;
  const elevs = elevFetched.map((e) => {
    if (e.elevM !== null && Number.isFinite(e.elevM)) {
      lastValid = e.elevM;
      return e.elevM;
    }
    return lastValid;
  });

  let ascentM = 0;
  let descentM = 0;
  let routeMaxSlopeDeg = 0;
  let durationHours = 0;
  let minElevM = Infinity;
  let maxElevM = -Infinity;

  const samples: LosSamplePoint[] = [];
  for (let i = 0; i < denseCoords.length; i++) {
    const e = elevs[i];
    if (e < minElevM) minElevM = e;
    if (e > maxElevM) maxElevM = e;
    const sampleSlope = elevFetched[i].slopeDeg;
    if (sampleSlope !== null && Number.isFinite(sampleSlope) && sampleSlope > routeMaxSlopeDeg) {
      routeMaxSlopeDeg = sampleSlope;
    }

    if (i > 0) {
      const ds = Math.max(1, cumDists[i] - cumDists[i - 1]);
      const dz = elevs[i] - elevs[i - 1];
      if (dz > 0) ascentM += dz;
      else descentM += -dz;
      const segSlopeDeg = Math.atan(Math.abs(dz) / ds) * (180 / Math.PI);
      if (segSlopeDeg > routeMaxSlopeDeg) routeMaxSlopeDeg = segSlopeDeg;
      const speedKmh = toblerSpeedKmh(dz / ds);
      durationHours += ds / 1000 / speedKmh;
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

  const legs: MobileRouteLegInfo[] = legMeta.map((lm, idx) => {
    let legDistM = 0;
    for (let k = lm.startIdx; k < lm.endIdx; k++) {
      legDistM += haversineMeters(allCoords[k], allCoords[k + 1]);
    }
    const frac = totalRawDistM > 0 ? legDistM / totalRawDistM : 1 / legMeta.length;
    return {
      index: idx,
      engine: lm.engine,
      distanceM: Number(legDistM.toFixed(1)),
      durationMin: Number((durationHours * 60 * frac).toFixed(1)),
      ascentM: Number((ascentM * frac).toFixed(1)),
      descentM: Number((descentM * frac).toFixed(1)),
      maxSlopeDeg: Number(routeMaxSlopeDeg.toFixed(1)),
      snappedToTrail: lm.snappedToTrail,
      trailNames: lm.trailNames,
    };
  });

  const distanceKm = runningDistM / 1000;
  const distanceMi = distanceKm * 0.621371;
  const durationMin = Number((durationHours * 60).toFixed(1));

  const geojson: GeoJSON.FeatureCollection = {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        properties: {
          kind: 'tactical-route-line',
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
          kind: 'tactical-route-wp',
          index: idx,
          label: w.label ?? `${idx + 1}`,
        },
        geometry: { type: 'Point' as const, coordinates: [w.lon, w.lat] },
      })),
    ],
  };

  return {
    coordinates: allCoords,
    waypoints: waypoints.map((w, idx) => ({
      lon: w.lon,
      lat: w.lat,
      label: w.label ?? `WP ${idx + 1}`,
    })),
    distanceKm,
    distanceMi,
    durationMin,
    ascentM: Math.round(ascentM),
    descentM: Math.round(descentM),
    maxSlopeDeg: Number(routeMaxSlopeDeg.toFixed(1)),
    minElevM: Number.isFinite(minElevM) ? minElevM : 0,
    maxElevM: Number.isFinite(maxElevM) ? maxElevM : 0,
    legs,
    samples,
    usedDemFallback,
    snappedTrailLegs,
    geojson,
  };
}

export function renderRouteProfileSvg(plan: MobileRouteResult): string {
  const compat: LosAnalysisResult = {
    presetId: 'tactical_route',
    start: plan.coordinates[0] ?? [0, 0],
    end: plan.coordinates[plan.coordinates.length - 1] ?? [0, 0],
    startLabel: plan.waypoints[0]?.label ?? 'Start',
    endLabel: plan.waypoints[plan.waypoints.length - 1]?.label ?? 'Finish',
    freq: 'optical',
    clear: true,
    clearanceMarginM: 0,
    obstructedPct: 0,
    distanceKm: plan.distanceKm,
    distanceMi: plan.distanceMi,
    minElevM: plan.minElevM,
    maxElevM: plan.maxElevM,
    elevGainM: plan.ascentM,
    elevLossM: plan.descentM,
    maxSlopeDeg: plan.maxSlopeDeg,
    samples: plan.samples,
  };
  return renderLosSvg(compat);
}

function escapeXml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

export function buildRouteGpxXml(
  plan: MobileRouteResult,
  name = 'NoSignalMaps Planned Route',
): string {
  const isoNow = new Date().toISOString();
  const safeName = escapeXml(name.trim() || 'NoSignalMaps Planned Route');
  const wpts = plan.waypoints
    .map(
      (w, idx) =>
        `  <wpt lat="${w.lat.toFixed(6)}" lon="${w.lon.toFixed(6)}"><name>${escapeXml(w.label ?? `WP ${idx + 1}`)}</name></wpt>`,
    )
    .join('\n');

  const trkpts =
    plan.samples.length > 0
      ? plan.samples
          .map(
            (s) =>
              `      <trkpt lat="${s.lat.toFixed(6)}" lon="${s.lon.toFixed(6)}"><ele>${s.terrainElevM.toFixed(1)}</ele></trkpt>`,
          )
          .join('\n')
      : plan.coordinates
          .map(
            ([lon, lat]) =>
              `      <trkpt lat="${lat.toFixed(6)}" lon="${lon.toFixed(6)}"></trkpt>`,
          )
          .join('\n');

  return (
    `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<gpx version="1.1" creator="NoSignalMaps Mobile Tactical" xmlns="http://www.topografix.com/GPX/1/1">\n` +
    `  <metadata>\n` +
    `    <name>${safeName}</name>\n` +
    `    <desc>${escapeXml(`${plan.distanceKm.toFixed(2)} km · +${plan.ascentM}m / -${plan.descentM}m · ~${Math.round(plan.durationMin)} min`)}</desc>\n` +
    `    <time>${isoNow}</time>\n` +
    `  </metadata>\n` +
    `${wpts}\n` +
    `  <trk>\n` +
    `    <name>${safeName}</name>\n` +
    `    <trkseg>\n` +
    `${trkpts}\n` +
    `    </trkseg>\n` +
    `  </trk>\n` +
    `</gpx>\n`
  );
}

export async function exportRouteGpx(
  plan: MobileRouteResult,
  name = 'NoSignalMaps Route',
): Promise<{ method: 'share' | 'download'; filename: string; uri?: string }> {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 32) || 'nosignal-route';
  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 16);
  const filename = `${slug}-${stamp}.gpx`;
  const gpxXml = buildRouteGpxXml(plan, name);

  if (Capacitor.isNativePlatform()) {
    try {
      const res = await Filesystem.writeFile({
        path: `NoSignalMaps/routes/${filename}`,
        data: btoa(unescape(encodeURIComponent(gpxXml))),
        directory: Directory.Documents,
        recursive: true,
      });
      await Share.share({
        title: name,
        text: `NoSignalMaps Route · ${plan.distanceKm.toFixed(2)} km (+${plan.ascentM}m / -${plan.descentM}m)`,
        files: [res.uri],
        dialogTitle: 'Export Route GPX',
      });
      return { method: 'share', filename, uri: res.uri };
    } catch {
      // Fall back to blob download if share sheet unavailable
    }
  }

  if (typeof document !== 'undefined' && typeof URL?.createObjectURL === 'function') {
    const blob = new Blob([gpxXml], { type: 'application/gpx+xml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(url);
      a.remove();
    }, 1500);
  }
  return { method: 'download', filename };
}

// ---------------------------------------------------------------------------
// MapLibre Multi-Tap Waypoint Route Controller
// ---------------------------------------------------------------------------

export const ROUTE_SOURCE_ID = 'tactical-route-source';
export const ROUTE_LAYER_IDS = [
  'tactical-route-casing',
  'tactical-route-line',
  'tactical-route-wp',
  'tactical-route-wp-label',
] as const;

export interface RouteControllerState {
  waypoints: MobileRouteWaypoint[];
  mode: MobileRouteMode;
  computing: boolean;
  result: MobileRouteResult | null;
  trailsFeatureCount: number;
  error: string | null;
}

export class MobileRouteToolController {
  private map: maplibregl.Map;
  private getTrailsGeoJson: () => GeoJSON.FeatureCollection | undefined;
  private onChange: (state: RouteControllerState) => void;
  private computeSeq = 0;
  private syncRetryBound = false;
  private state: RouteControllerState = {
    waypoints: [],
    mode: 'auto',
    computing: false,
    result: null,
    trailsFeatureCount: 0,
    error: null,
  };

  constructor(
    map: maplibregl.Map,
    getTrailsGeoJson: () => GeoJSON.FeatureCollection | undefined,
    onChange: (state: RouteControllerState) => void,
  ) {
    this.map = map;
    this.getTrailsGeoJson = getTrailsGeoJson;
    this.onChange = onChange;
    this.refreshTrailCount();
  }

  getState(): RouteControllerState {
    return {
      ...this.state,
      waypoints: [...this.state.waypoints],
    };
  }

  hasOverlay(): boolean {
    return this.state.waypoints.length > 0;
  }

  refreshTrailCount(): void {
    const fc = this.getTrailsGeoJson();
    const count = fc?.features?.length ?? 0;
    if (count !== this.state.trailsFeatureCount) {
      this.state = { ...this.state, trailsFeatureCount: count };
      this.onChange(this.getState());
    }
  }

  addWaypoint(lon: number, lat: number): void {
    const idx = this.state.waypoints.length + 1;
    const next = [...this.state.waypoints, { lon, lat, label: `WP ${idx}` }];
    this.state = { ...this.state, waypoints: next, error: null };
    this.syncMapLayers();
    this.onChange(this.getState());
    if (next.length >= 2) {
      void this.recompute();
    }
  }

  undoWaypoint(): void {
    if (this.state.waypoints.length === 0) return;
    const next = this.state.waypoints.slice(0, -1);
    this.computeSeq++;
    this.state = {
      ...this.state,
      waypoints: next,
      result: next.length < 2 ? null : this.state.result,
      computing: false,
      error: null,
    };
    this.syncMapLayers();
    this.onChange(this.getState());
    if (next.length >= 2) {
      void this.recompute();
    }
  }

  reverse(): void {
    if (this.state.waypoints.length < 2) return;
    const reversed = [...this.state.waypoints]
      .reverse()
      .map((w, idx) => ({ lon: w.lon, lat: w.lat, label: `WP ${idx + 1}` }));
    this.state = { ...this.state, waypoints: reversed, error: null };
    this.syncMapLayers();
    this.onChange(this.getState());
    void this.recompute();
  }

  setMode(mode: MobileRouteMode): void {
    if (this.state.mode === mode) return;
    this.state = { ...this.state, mode };
    this.onChange(this.getState());
    if (this.state.waypoints.length >= 2) {
      void this.recompute();
    }
  }

  clear(): void {
    this.computeSeq++;
    this.state = {
      ...this.state,
      waypoints: [],
      computing: false,
      result: null,
      error: null,
    };
    this.syncMapLayers();
    this.onChange(this.getState());
  }

  async recompute(): Promise<void> {
    if (this.state.waypoints.length < 2) return;
    const seq = ++this.computeSeq;
    const trailsFc = this.getTrailsGeoJson();
    this.state = {
      ...this.state,
      trailsFeatureCount: trailsFc?.features?.length ?? 0,
      computing: true,
      error: null,
    };
    this.onChange(this.getState());

    try {
      const plan = await planMobileRoute(this.state.waypoints, {
        mode: this.state.mode,
        trailsGeoJson: trailsFc,
      });
      if (seq !== this.computeSeq) return;
      this.state = { ...this.state, computing: false, result: plan, error: null };
      this.syncMapLayers();
      this.onChange(this.getState());
    } catch (err) {
      if (seq !== this.computeSeq) return;
      this.state = {
        ...this.state,
        computing: false,
        error: err instanceof Error ? err.message : 'Route planning failed',
      };
      this.syncMapLayers();
      this.onChange(this.getState());
    }
  }

  async exportGpx(): Promise<{ method: 'share' | 'download'; filename: string; uri?: string } | null> {
    if (!this.state.result) return null;
    return exportRouteGpx(this.state.result, 'NoSignalMaps Tactical Route');
  }

  private buildGeoJson(): GeoJSON.FeatureCollection {
    if (this.state.result) {
      return this.state.result.geojson;
    }
    const features: GeoJSON.Feature[] = [];
    if (this.state.waypoints.length >= 2) {
      features.push({
        type: 'Feature',
        properties: { kind: 'tactical-route-line' },
        geometry: {
          type: 'LineString',
          coordinates: this.state.waypoints.map((w) => [w.lon, w.lat]),
        },
      });
    }
    for (let i = 0; i < this.state.waypoints.length; i++) {
      const w = this.state.waypoints[i];
      features.push({
        type: 'Feature',
        properties: { kind: 'tactical-route-wp', index: i, label: `${i + 1}` },
        geometry: { type: 'Point', coordinates: [w.lon, w.lat] },
      });
    }
    return { type: 'FeatureCollection', features };
  }

  private scheduleSyncRetry(): void {
    if (this.syncRetryBound || !this.map) return;
    this.syncRetryBound = true;
    this.map.once('styledata', () => {
      this.syncRetryBound = false;
      this.syncMapLayers();
    });
  }

  syncMapLayers(): void {
    if (!this.map) return;
    let styleLayers: unknown[] | undefined;
    try {
      styleLayers = this.map.getStyle()?.layers;
    } catch {
      styleLayers = undefined;
    }
    // Do NOT gate on `map.isStyleLoaded()`, which returns `false` while 3D DEM/relief tiles stream.
    if (!styleLayers || styleLayers.length === 0) {
      if (this.hasOverlay()) this.scheduleSyncRetry();
      return;
    }
    const fc = this.buildGeoJson();
    try {
      const existingSrc = this.map.getSource(ROUTE_SOURCE_ID) as
        | maplibregl.GeoJSONSource
        | undefined;
      if (existingSrc) {
        existingSrc.setData(fc);
      } else if (fc.features.length > 0) {
        this.map.addSource(ROUTE_SOURCE_ID, { type: 'geojson', data: fc });
      } else {
        return;
      }

      if (!this.map.getLayer('tactical-route-casing')) {
        this.map.addLayer({
          id: 'tactical-route-casing',
          type: 'line',
          source: ROUTE_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'tactical-route-line'],
          layout: { 'line-join': 'round', 'line-cap': 'round' },
          paint: {
            'line-color': '#0b1015',
            'line-width': 6.5,
            'line-opacity': 0.88,
          },
        });
      }
      if (!this.map.getLayer('tactical-route-line')) {
        this.map.addLayer({
          id: 'tactical-route-line',
          type: 'line',
          source: ROUTE_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'tactical-route-line'],
          layout: { 'line-join': 'round', 'line-cap': 'round' },
          paint: {
            'line-color': '#38bdf8',
            'line-width': 3.6,
          },
        });
      }
      if (!this.map.getLayer('tactical-route-wp')) {
        this.map.addLayer({
          id: 'tactical-route-wp',
          type: 'circle',
          source: ROUTE_SOURCE_ID,
          filter: ['==', ['get', 'kind'], 'tactical-route-wp'],
          paint: {
            'circle-radius': 9,
            'circle-color': '#38bdf8',
            'circle-stroke-color': '#0b1015',
            'circle-stroke-width': 2.2,
          },
        });
      }
      if (!this.map.getLayer('tactical-route-wp-label')) {
        try {
          this.map.addLayer({
            id: 'tactical-route-wp-label',
            type: 'symbol',
            source: ROUTE_SOURCE_ID,
            filter: ['==', ['get', 'kind'], 'tactical-route-wp'],
            layout: {
              'text-field': ['get', 'label'],
              'text-size': 10.5,
              'text-allow-overlap': true,
              'text-ignore-placement': true,
            },
            paint: {
              'text-color': '#0b1015',
            },
          });
        } catch {
          // Offline styles without glyphs remain valid with circle markers alone
        }
      }
    } catch {
      if (this.hasOverlay()) this.scheduleSyncRetry();
    }
  }

  destroy(): void {
    this.computeSeq++;
    if (!this.map) return;
    for (const id of [...ROUTE_LAYER_IDS].reverse()) {
      if (this.map.getLayer(id)) {
        try { this.map.removeLayer(id); } catch { /* ignore */ }
      }
    }
    if (this.map.getSource(ROUTE_SOURCE_ID)) {
      try { this.map.removeSource(ROUTE_SOURCE_ID); } catch { /* ignore */ }
    }
  }
}
