import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import test from 'node:test';

import {
  buildMbtilesSqliteBytes,
  exportViewportToMbtiles,
  type MbtilesTileInput,
} from '../src/tools/atak_mbtiles_exporter';

const VIEWER_ROOT = process.env.TERRAZIM_VIEWER_ROOT
  ? resolve(process.env.TERRAZIM_VIEWER_ROOT)
  : process.cwd();
const VIEWER_MAIN_TS = resolve(VIEWER_ROOT, 'src', 'main.ts');
const VIEWER_MAIN_SRC = readFileSync(VIEWER_MAIN_TS, 'utf8');

function withTempSqlite(bytes: Uint8Array, fn: (dbPath: string) => void): void {
  const dir = mkdtempSync(join(tmpdir(), 'terrazim-mbtiles-test-'));
  const dbPath = join(dir, 'test.mbtiles');
  try {
    writeFileSync(dbPath, bytes);
    fn(dbPath);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

function sqliteQuery(dbPath: string, sql: string): string {
  return execFileSync('sqlite3', [dbPath, sql], { encoding: 'utf8' }).trim();
}

function makeFakePng(seed: number, length = 128): Uint8Array {
  const buf = new Uint8Array(Math.max(8, length));
  buf.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], 0);
  for (let i = 8; i < buf.length; i++) {
    buf[i] = (seed * 31 + i * 17) & 0xff;
  }
  return buf;
}

// ============================================================================
// Group F: Pure-TS SQLite3 .mbtiles Baker Validation (ATK-20 .. ATK-23)
// ============================================================================

test('ATK-20: SQLite3 100-byte header, page size 4096, UTF-8 encoding, and PRAGMA integrity_check', () => {
  const tiles: MbtilesTileInput[] = [
    { z: 12, x: 688, yXyz: 1581, data: makeFakePng(1, 256) },
    { z: 13, x: 1376, yXyz: 3162, data: makeFakePng(2, 512) },
  ];
  const bytes = buildMbtilesSqliteBytes({
    metadata: {
      name: 'TerraZIM Field Sector',
      type: 'baselayer',
      version: '1.0',
      description: 'Offline 1m LiDAR relief',
      format: 'png',
      bounds: '-119.65000,37.70000,-119.50000,37.78000',
      center: '-119.58500,37.73800,13',
      minzoom: '12',
      maxzoom: '13',
    },
    tiles,
  });

  // Verify 100-byte SQLite3 file format header directly
  const magic = new TextDecoder().decode(bytes.subarray(0, 16));
  assert.equal(magic, 'SQLite format 3\0');
  const pageSize = (bytes[16] << 8) | bytes[17];
  assert.equal(pageSize, 4096);
  const textEncoding =
    (bytes[56] << 24) | (bytes[57] << 16) | (bytes[58] << 8) | bytes[59];
  assert.equal(textEncoding, 1, 'Expected UTF-8 text encoding (1)');
  assert.equal(bytes.byteLength % 4096, 0, 'Database file size must be a multiple of page size');

  withTempSqlite(bytes, (dbPath) => {
    assert.equal(sqliteQuery(dbPath, 'PRAGMA integrity_check;'), 'ok');
    assert.equal(sqliteQuery(dbPath, 'PRAGMA quick_check;'), 'ok');
    assert.equal(sqliteQuery(dbPath, 'PRAGMA page_size;'), '4096');
    assert.equal(sqliteQuery(dbPath, 'PRAGMA encoding;'), 'UTF-8');
    assert.equal(sqliteQuery(dbPath, 'SELECT count(*) FROM tiles;'), '2');
    assert.equal(sqliteQuery(dbPath, 'SELECT count(*) FROM metadata;'), '9');
  });
});

test('ATK-20-EDGE [TDD]: Empty tiles array and empty metadata must pass PRAGMA integrity_check without free space corruption', () => {
  const emptyTilesBytes = buildMbtilesSqliteBytes({
    metadata: { name: 'Empty Tiles Test', format: 'png' },
    tiles: [],
  });
  withTempSqlite(emptyTilesBytes, (dbPath) => {
    assert.equal(
      sqliteQuery(dbPath, 'PRAGMA integrity_check;'),
      'ok',
      'Empty tiles table must not write cellContentStart=0 (65536) causing free space corruption',
    );
    assert.equal(sqliteQuery(dbPath, 'SELECT count(*) FROM tiles;'), '0');
  });

  const emptyMetaBytes = buildMbtilesSqliteBytes({
    metadata: {},
    tiles: [{ z: 0, x: 0, yXyz: 0, data: makeFakePng(7, 64) }],
  });
  withTempSqlite(emptyMetaBytes, (dbPath) => {
    assert.equal(
      sqliteQuery(dbPath, 'PRAGMA integrity_check;'),
      'ok',
      'Empty metadata table must not write cellContentStart=0 (65536) causing free space corruption',
    );
    assert.equal(sqliteQuery(dbPath, 'SELECT count(*) FROM metadata;'), '0');
  });
});

test('ATK-21 [TDD]: MBTiles 1.3 schema must include metadata, tiles, and UNIQUE INDEX tile_index for ATAK/iTAK', () => {
  const bytes = buildMbtilesSqliteBytes({
    metadata: { name: 'Index Check', format: 'png', minzoom: '12', maxzoom: '12' },
    tiles: [{ z: 12, x: 688, yXyz: 1581, data: makeFakePng(3, 128) }],
  });

  withTempSqlite(bytes, (dbPath) => {
    assert.equal(sqliteQuery(dbPath, 'PRAGMA integrity_check;'), 'ok');
    const tables = sqliteQuery(
      dbPath,
      "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name;",
    ).split('\n');
    assert.deepEqual(tables, ['metadata', 'tiles']);

    const tileCols = sqliteQuery(dbPath, 'PRAGMA table_info(tiles);')
      .split('\n')
      .map((row) => row.split('|')[1]);
    assert.deepEqual(tileCols, ['zoom_level', 'tile_column', 'tile_row', 'tile_data']);

    const indexes = sqliteQuery(
      dbPath,
      "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='tiles';",
    );
    assert.ok(
      indexes.includes('tile_index'),
      `MBTiles 1.3 spec & ATAK/iTAK require UNIQUE INDEX tile_index on tiles(zoom_level, tile_column, tile_row); found: ${indexes || 'NONE'}`,
    );
    const queryPlan = sqliteQuery(
      dbPath,
      'EXPLAIN QUERY PLAN SELECT tile_data FROM tiles WHERE zoom_level=12 AND tile_column=688 AND tile_row=2514;',
    );
    assert.match(
      queryPlan,
      /USING (COVERING )?INDEX tile_index/i,
      `Expected SQLite query planner to use tile_index, got: ${queryPlan}`,
    );
  });
});

test('ATK-22: TMS Y-flip math (z=0..17), UTF-8 metadata, and exact BLOB fidelity', () => {
  const cases: Array<{ z: number; x: number; yXyz: number; expectedTmsY: number; payload: Uint8Array }> = [
    { z: 0, x: 0, yXyz: 0, expectedTmsY: 0, payload: makeFakePng(10, 32) },
    { z: 1, x: 1, yXyz: 0, expectedTmsY: 1, payload: makeFakePng(11, 32) },
    { z: 10, x: 172, yXyz: 395, expectedTmsY: 1024 - 1 - 395, payload: makeFakePng(12, 100) },
    { z: 15, x: 5500, yXyz: 12640, expectedTmsY: 32768 - 1 - 12640, payload: makeFakePng(13, 200) },
    { z: 17, x: 22000, yXyz: 50560, expectedTmsY: 131072 - 1 - 50560, payload: makeFakePng(14, 300) },
  ];

  const utf8Desc = 'Sierra Nevada 1m LiDAR — café ridge ⛰️ 日本語';
  const bytes = buildMbtilesSqliteBytes({
    metadata: {
      name: 'UTF-8 Sector α/β',
      description: utf8Desc,
      format: 'png',
      type: 'baselayer',
      version: '1.0',
      bounds: '-119.65,37.70,-119.50,37.78',
      center: '-119.58,37.74,15',
      minzoom: '0',
      maxzoom: '17',
    },
    tiles: cases.map((c) => ({ z: c.z, x: c.x, yXyz: c.yXyz, data: c.payload })),
  });

  withTempSqlite(bytes, (dbPath) => {
    assert.equal(sqliteQuery(dbPath, 'PRAGMA integrity_check;'), 'ok');
    assert.equal(
      sqliteQuery(dbPath, "SELECT value FROM metadata WHERE name='description';"),
      utf8Desc,
    );

    for (const c of cases) {
      const hexOut = sqliteQuery(
        dbPath,
        `SELECT hex(tile_data) FROM tiles WHERE zoom_level=${c.z} AND tile_column=${c.x} AND tile_row=${c.expectedTmsY};`,
      );
      const expectedHex = Buffer.from(c.payload).toString('hex').toUpperCase();
      assert.equal(
        hexOut,
        expectedHex,
        `BLOB mismatch at z=${c.z} x=${c.x} tmsY=${c.expectedTmsY}`,
      );
    }
  });
});

test('ATK-23: Overflow page boundaries (0B, 4050..4062B, 4581B, 8153..8154B, 64KB, 256KB) and multi-level interior B-tree (600 tiles)', () => {
  // 1. Exact SQLite3 leaf overflow boundaries
  const boundarySizes = [0, 1, 489, 4050, 4055, 4061, 4062, 4581, 8153, 8154, 65536, 262144];
  const boundaryTiles: MbtilesTileInput[] = boundarySizes.map((sz, idx) => ({
    z: 14,
    x: 2700 + idx,
    yXyz: 6300,
    data: new Uint8Array(sz).map((_, i) => (idx * 29 + i * 7) & 0xff),
  }));

  const boundaryBytes = buildMbtilesSqliteBytes({
    metadata: {
      name: 'Overflow Stress',
      description: 'D'.repeat(5000), // > 4061 bytes forces metadata table overflow chain too
      format: 'png',
    },
    tiles: boundaryTiles,
  });

  withTempSqlite(boundaryBytes, (dbPath) => {
    assert.equal(sqliteQuery(dbPath, 'PRAGMA integrity_check;'), 'ok');
    assert.equal(
      sqliteQuery(dbPath, "SELECT length(value) FROM metadata WHERE name='description';"),
      '5000',
    );
    for (let idx = 0; idx < boundarySizes.length; idx++) {
      const t = boundaryTiles[idx];
      const tmsY = (1 << t.z) - 1 - t.yXyz;
      const lenOut = Number(
        sqliteQuery(
          dbPath,
          `SELECT length(tile_data) FROM tiles WHERE zoom_level=${t.z} AND tile_column=${t.x} AND tile_row=${tmsY};`,
        ),
      );
      assert.equal(lenOut, boundarySizes[idx], `Length mismatch for tile size ${boundarySizes[idx]}`);
    }
    // Spot-check byte-exact 256 KB overflow blob via hex comparison
    const bigIdx = boundarySizes.length - 1;
    const bigT = boundaryTiles[bigIdx];
    const bigTmsY = (1 << bigT.z) - 1 - bigT.yXyz;
    const bigHex = sqliteQuery(
      dbPath,
      `SELECT hex(tile_data) FROM tiles WHERE zoom_level=${bigT.z} AND tile_column=${bigT.x} AND tile_row=${bigTmsY};`,
    );
    assert.equal(bigHex, Buffer.from(bigT.data).toString('hex').toUpperCase());
  });

  // 2. Multi-level interior B-tree (600 tiles x 3500 B -> 600 leaf pages -> 2+ interior pages -> root interior page)
  const manyTiles: MbtilesTileInput[] = Array.from({ length: 600 }, (_, i) => ({
    z: 15,
    x: 5000 + (i % 30),
    yXyz: 12000 + Math.floor(i / 30),
    data: makeFakePng(i, 3500),
  }));
  const manyBytes = buildMbtilesSqliteBytes({
    metadata: { name: 'Multi-level B-Tree', format: 'png', minzoom: '15', maxzoom: '15' },
    tiles: manyTiles,
  });

  withTempSqlite(manyBytes, (dbPath) => {
    assert.equal(sqliteQuery(dbPath, 'PRAGMA integrity_check;'), 'ok');
    assert.equal(sqliteQuery(dbPath, 'SELECT count(*) FROM tiles;'), '600');
    const last = manyTiles[599];
    const lastTmsY = (1 << last.z) - 1 - last.yXyz;
    const lastHex = sqliteQuery(
      dbPath,
      `SELECT hex(tile_data) FROM tiles WHERE zoom_level=15 AND tile_column=${last.x} AND tile_row=${lastTmsY};`,
    );
    assert.equal(lastHex, Buffer.from(last.data).toString('hex').toUpperCase());
  });
});

test('ATK-22-EXPORT [TDD]: exportViewportToMbtiles must honor maxTiles, progress callbacks, and non-Yosemite region naming', async () => {
  const progressCalls: Array<[number, number]> = [];
  const res = await exportViewportToMbtiles({
    viewportBounds: [-107.72, 37.78, -107.62, 37.85], // San Juans, Colorado (NOT Yosemite!)
    datasetBounds: [-109.1, 36.9, -102.0, 41.1],
    center: [-107.67, 37.81],
    currentZoom: 12,
    reliefParams: {
      mode: 'topo_sun',
      azimuthDeg: 315,
      altitudeDeg: 35,
      zFactor: 2.0,
      compareTier: 'lidar',
    } as never,
    maxTiles: 8,
    onProgress: (done, total) => progressCalls.push([done, total]),
  });

  assert.ok(res.tileCount > 0 && res.tileCount <= 8, `Expected 1..8 tiles, got ${res.tileCount}`);
  assert.ok(progressCalls.length >= res.tileCount);
  assert.ok(res.minZoom >= 10 && res.maxZoom <= 15);

  withTempSqlite(res.bytes, (dbPath) => {
    assert.equal(sqliteQuery(dbPath, 'PRAGMA integrity_check;'), 'ok');
    const name = sqliteQuery(dbPath, "SELECT value FROM metadata WHERE name='name';");
    assert.ok(
      !name.toLowerCase().includes('yosemite') && !res.filename.toLowerCase().includes('yosemite'),
      `Export for Colorado San Juans must not hardcode Yosemite metadata/filename (got name=${name!}, filename=${res.filename})`,
    );
  });
});

// ============================================================================
// Group D: Viewer AtakBridge JS/TS Contract & Fallback Validation (ATK-14..16)
// ============================================================================

interface HostTakBridge {
  getMissionOverlayStateJson?: () => string;
  getCotMarkersGeoJson?: () => string;
  panAtakTo?: (lat: number, lon: number) => void;
  panHostTo?: (lat: number, lon: number) => void;
}

function resolveHostBridge(win: { AtakBridge?: HostTakBridge; TakBridge?: HostTakBridge } | undefined): HostTakBridge | null {
  if (!win) return null;
  return win.AtakBridge ?? win.TakBridge ?? null;
}

test('ATK-14 & ATK-16: Viewer main.ts wires window.AtakBridge, TakBridge fallback, terrazim:atak-sync, and MIL-STD-2525 CoT affiliation colors', () => {
  // Verify exact contract markers in viewer/src/main.ts
  assert.match(VIEWER_MAIN_SRC, /AtakBridge\?:\s*HostTakBridge/);
  assert.match(VIEWER_MAIN_SRC, /return w\.AtakBridge \?\? w\.TakBridge \?\? null;/);
  assert.match(VIEWER_MAIN_SRC, /window\.addEventListener\('terrazim:atak-sync'/);
  assert.match(VIEWER_MAIN_SRC, /window\.addEventListener\('terrazim:tak-sync'/);
  assert.match(VIEWER_MAIN_SRC, /bridge\?\.getMissionOverlayStateJson/);
  assert.match(VIEWER_MAIN_SRC, /escapeHtml\(callsign\)/);
  assert.match(VIEWER_MAIN_SRC, /'a-f-'/);

  // Verify runtime bridge selection & safe fallback outside ATAK WebView
  assert.equal(resolveHostBridge(undefined), null);
  assert.equal(resolveHostBridge({}), null);

  const atakBridge: HostTakBridge = {
    getMissionOverlayStateJson: () => JSON.stringify({ center: { lat: 37.74, lon: -119.58 }, cotMarkers: { type: 'FeatureCollection', features: [] } }),
    panAtakTo: () => {},
  };
  const takBridge: HostTakBridge = {
    panHostTo: () => {},
  };
  assert.equal(resolveHostBridge({ AtakBridge: atakBridge, TakBridge: takBridge }), atakBridge);
  assert.equal(resolveHostBridge({ TakBridge: takBridge }), takBridge);
});

test('ATK-15 [TDD]: CoT click handler in viewer/src/main.ts must not double-pan and must guard NaN/sentinel HAE formatting', () => {
  const clickIdx = VIEWER_MAIN_SRC.indexOf("map.on('click', TAK_COT_POINT_LAYER_ID");
  assert.ok(clickIdx > 0, 'Expected TAK_COT_POINT_LAYER_ID click handler in viewer/src/main.ts');
  const clickSnippet = VIEWER_MAIN_SRC.slice(clickIdx, clickIdx + 900);

  // Bug 1: calling BOTH panAtakTo AND panHostTo unconditionally triggers duplicate pans when a bridge exposes both
  const callsBothUnconditionally =
    clickSnippet.includes('bridge?.panAtakTo?.(') &&
    clickSnippet.includes('bridge?.panHostTo?.(') &&
    !clickSnippet.includes('else');
  assert.equal(
    callsBothUnconditionally,
    false,
    'CoT click handler must prefer panAtakTo over panHostTo (not invoke both unconditionally)',
  );

  // Bug 2: HAE formatting must filter NaN and ATAK 9999999.0 unknown-altitude sentinel
  assert.match(
    clickSnippet,
    /Number\.isFinite|isFinite/,
    'CoT popup HAE formatter must guard against NaN / non-finite haeM values',
  );

  // Bug 3: applyTakSyncPayload must queue early CoT markers if MapLibre style has not finished loading
  const syncIdx = VIEWER_MAIN_SRC.indexOf('const applyTakSyncPayload =');
  assert.ok(syncIdx > 0, 'Expected applyTakSyncPayload in viewer/src/main.ts');
  const syncSnippet = VIEWER_MAIN_SRC.slice(syncIdx, syncIdx + 1200);
  assert.match(
    syncSnippet,
    /pendingTak|queuedTak|style\.load|isStyleLoaded/,
    'ATK-14 TDD FAIL: applyTakSyncPayload drops CoT markers when terrazim:atak-sync fires before MapLibre style loads',
  );
});
