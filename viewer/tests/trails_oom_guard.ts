import assert from 'node:assert/strict';
import test from 'node:test';
import type { FeatureCollection } from 'geojson';

import {
  MAX_GEOJSON_TRAILS_BYTES,
  readBoundedJson,
  resolveBoundedTrailsOverlay,
} from '../src/tools/trails_bridge';
import {
  buildTrailGraphFromGeoJson,
  MAX_ROUTE_GRAPH_FEATURES,
} from '../src/tools/route_planner';

test('resolveBoundedTrailsOverlay prefers MVT tiles and never fetches trails_roads.geojson', async () => {
  const fetched: string[] = [];
  const mockFetch = (async (input: string | URL | Request) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    fetched.push(url);
    if (url.endsWith('/map-config.json')) {
      return new Response(
        JSON.stringify({
          schema: 'openmapzim.trails-config.v1',
          bounds: [-87.6, 24.5, -80.0, 31.0],
          minZoom: 6,
          maxZoom: 14,
          sources: {
            tiles: 'tiles/{z}/{x}/{y}.pbf',
            trails: 'data/trails_roads.geojson',
          },
          counts: { hiking_trails: 40000, fire_roads: 90000, highways: 250000 },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } },
      );
    }
    throw new Error(`Unexpected fetch: ${url}`);
  }) as typeof fetch;

  const res = await resolveBoundedTrailsOverlay('http://127.0.0.1:8080/content/trails_fl/', {
    fetchFn: mockFetch,
  });
  assert.equal(res.mode, 'mvt');
  if (res.mode === 'mvt') {
    assert.equal(res.tileUrl, 'http://127.0.0.1:8080/content/trails_fl/tiles/{z}/{x}/{y}.pbf');
    assert.equal(res.sourceLayer, 'trails');
    assert.equal(res.minZoom, 6);
    assert.equal(res.maxZoom, 14);
    assert.deepEqual(res.bounds, [-87.6, 24.5, -80.0, 31.0]);
  }
  assert.equal(fetched.length, 1);
  assert.ok(!fetched.some((u) => u.includes('trails_roads.geojson')));
});

test('resolveBoundedTrailsOverlay aborts 460 MB GeoJSON via Content-Length without reading body', async () => {
  let bodyReadAttempted = false;
  let streamCancelled = false;
  let capturedSignal: AbortSignal | null | undefined;
  const mockFetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (url.endsWith('/map-config.json')) {
      return new Response('not found', { status: 404 });
    }
    capturedSignal = init?.signal;
    const stream = new ReadableStream<Uint8Array>(
      {
        pull() {
          bodyReadAttempted = true;
        },
        cancel() {
          streamCancelled = true;
        },
      },
      { highWaterMark: 0 },
    );
    return new Response(stream, {
      status: 200,
      headers: {
        'content-type': 'application/geo+json',
        'content-length': String(460 * 1024 * 1024),
      },
    });
  }) as typeof fetch;

  const res = await resolveBoundedTrailsOverlay('http://127.0.0.1:8080/content/trails_fl/', {
    fetchFn: mockFetch,
  });
  assert.equal(res.mode, 'none');
  assert.equal(bodyReadAttempted, false, 'Oversized Content-Length response body must not be read');
  assert.equal(streamCancelled, true, 'Oversized Content-Length stream must be cancelled');
  assert.equal(capturedSignal?.aborted, true, 'Oversized Content-Length fetch must be aborted');
});

test('readBoundedJson aborts chunked streaming payload exceeding byte cap', async () => {
  let chunksPulled = 0;
  const chunk = new Uint8Array(64 * 1024).fill(0x20);
  const mockFetch = (async () => {
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        chunksPulled += 1;
        controller.enqueue(chunk);
      },
    });
    return new Response(stream, { status: 200 });
  }) as typeof fetch;

  const res = await readBoundedJson<FeatureCollection>(
    'http://127.0.0.1:8080/content/trails/data/trails_roads.geojson',
    128 * 1024,
    mockFetch,
  );
  assert.equal(res, null);
  assert.ok(chunksPulled <= 4, `Expected early abort on streaming cap, pulled ${chunksPulled} chunks`);
});

test('resolveBoundedTrailsOverlay loads small GeoJSON cleanly under 15 MiB cap', async () => {
  const sampleFc: FeatureCollection = {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        properties: { kind: 'trail', name: 'Ridge Trail' },
        geometry: {
          type: 'LineString',
          coordinates: [
            [-119.58, 37.74],
            [-119.57, 37.75],
          ],
        },
      },
    ],
  };
  const body = JSON.stringify(sampleFc);
  const mockFetch = (async (input: string | URL | Request) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (url.endsWith('/map-config.json')) {
      return new Response(
        JSON.stringify({
          sources: { trails: 'data/trails_roads.geojson' },
          counts: { hiking_trails: 1 },
        }),
        { status: 200 },
      );
    }
    return new Response(body, {
      status: 200,
      headers: { 'content-length': String(body.length) },
    });
  }) as typeof fetch;

  const res = await resolveBoundedTrailsOverlay('http://127.0.0.1:8080/content/trails_small/', {
    maxGeoJsonBytes: MAX_GEOJSON_TRAILS_BYTES,
    fetchFn: mockFetch,
  });
  assert.equal(res.mode, 'geojson');
  if (res.mode === 'geojson') {
    assert.equal(res.geojson.features.length, 1);
  }
});

test('buildTrailGraphFromGeoJson preserves normal T-junctions while surviving continental/corrupt segments', () => {
  const fc: FeatureCollection = {
    type: 'FeatureCollection',
    features: [
      // Normal T-junction: horizontal segment with vertical spur meeting midpoint
      {
        type: 'Feature',
        properties: { kind: 'trail', name: 'Main' },
        geometry: {
          type: 'LineString',
          coordinates: [
            [-119.5800, 37.7400],
            [-119.5790, 37.7400],
          ],
        },
      },
      {
        type: 'Feature',
        properties: { kind: 'trail', name: 'Spur' },
        geometry: {
          type: 'LineString',
          coordinates: [
            [-119.5795, 37.7400],
            [-119.5795, 37.7408],
          ],
        },
      },
      // Pathological continental segment spanning > 2000 km (would allocate billions of 20m cells uncapped!)
      {
        type: 'Feature',
        properties: { kind: 'highway', name: 'Corrupt Cross-Continent' },
        geometry: {
          type: 'LineString',
          coordinates: [
            [-120.0, 25.0],
            [-70.0, 45.0],
          ],
        },
      },
    ],
  };

  const t0 = performance.now();
  const g = buildTrailGraphFromGeoJson(fc, 20);
  const dtMs = performance.now() - t0;

  assert.ok(dtMs < 200, `buildTrailGraphFromGeoJson took ${dtMs.toFixed(1)} ms on pathological segment`);
  // Main split into 2 edges at T-junction + 1 Spur edge + 1 long edge = 4 edges
  assert.equal(g.edges.length, 4);
  assert.ok(g.edges.some((e) => e.name === 'Corrupt Cross-Continent'));
});

test('buildTrailGraphFromGeoJson enforces MAX_ROUTE_GRAPH_FEATURES cap cleanly', () => {
  const totalFeats = MAX_ROUTE_GRAPH_FEATURES + 5_000;
  const features: FeatureCollection['features'] = new Array(totalFeats);
  for (let i = 0; i < totalFeats; i++) {
    const lon = -82.5 + (i % 500) * 0.001;
    const lat = 27.5 + Math.floor(i / 500) * 0.001;
    features[i] = {
      type: 'Feature',
      properties: { kind: 'trail', name: `T${i}` },
      geometry: {
        type: 'LineString',
        coordinates: [
          [lon, lat],
          [lon + 0.0005, lat + 0.0005],
        ],
      },
    };
  }
  const t0 = performance.now();
  const g = buildTrailGraphFromGeoJson({ type: 'FeatureCollection', features }, 20);
  const dtMs = performance.now() - t0;

  assert.ok(dtMs < 3000, `Capped 30k feature build took too long: ${dtMs.toFixed(1)} ms`);
  assert.ok(
    g.edges.length <= MAX_ROUTE_GRAPH_FEATURES,
    `Expected <= ${MAX_ROUTE_GRAPH_FEATURES} edges, got ${g.edges.length}`,
  );
  assert.ok(g.edges.length > 0);
});
