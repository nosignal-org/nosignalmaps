import {
  renderStyledReliefTilePng,
  type TerrainReliefParams,
} from '../protocol/terrain_relief_proto';

const PAGE_SIZE = 4096;
const USABLE_SIZE = PAGE_SIZE;
const MAX_LEAF_PAYLOAD = USABLE_SIZE - 35; // 4061
const MIN_LEAF_PAYLOAD = Math.floor(((USABLE_SIZE - 12) * 32) / 255) - 23; // 489
const OVERFLOW_DATA_BYTES = USABLE_SIZE - 4; // 4092

type SqlValue = null | number | string | Uint8Array;

const textEncoder = new TextEncoder();

function concatBytes(chunks: Uint8Array[]): Uint8Array {
  let total = 0;
  for (const c of chunks) total += c.length;
  const out = new Uint8Array(total);
  let offset = 0;
  for (const c of chunks) {
    out.set(c, offset);
    offset += c.length;
  }
  return out;
}

function encodeVarint(value: number | bigint): Uint8Array {
  let v = typeof value === 'bigint' ? value : BigInt(Math.max(0, Math.floor(value)));
  if (v < 0n) {
    v = BigInt.asUintN(64, v);
  }
  // SQLite 9-byte varint when bit 56..63 is non-zero
  if (v >= 1n << 56n) {
    const out = new Uint8Array(9);
    out[8] = Number(v & 0xffn);
    let hi = v >> 8n;
    for (let i = 7; i >= 0; i--) {
      out[i] = Number(hi & 0x7fn) | 0x80;
      hi >>= 7n;
    }
    return out;
  }

  const tmp: number[] = [];
  do {
    tmp.push(Number(v & 0x7fn));
    v >>= 7n;
  } while (v > 0n);

  const out = new Uint8Array(tmp.length);
  for (let i = 0; i < tmp.length; i++) {
    const rev = tmp[tmp.length - 1 - i];
    out[i] = i < tmp.length - 1 ? rev | 0x80 : rev;
  }
  return out;
}

function encodeIntBE(val: number | bigint, byteLen: number): Uint8Array {
  const out = new Uint8Array(byteLen);
  let v = typeof val === 'bigint' ? val : BigInt(Math.trunc(val));
  for (let i = byteLen - 1; i >= 0; i--) {
    out[i] = Number(v & 0xffn);
    v >>= 8n;
  }
  return out;
}

function encodeFloat64BE(val: number): Uint8Array {
  const out = new Uint8Array(8);
  new DataView(out.buffer).setFloat64(0, val, false);
  return out;
}

function encodeRecord(cols: SqlValue[]): Uint8Array {
  const serialTypes: Uint8Array[] = [];
  const dataChunks: Uint8Array[] = [];

  for (const col of cols) {
    if (col === null) {
      serialTypes.push(encodeVarint(0));
    } else if (typeof col === 'number') {
      if (!Number.isInteger(col)) {
        serialTypes.push(encodeVarint(7));
        dataChunks.push(encodeFloat64BE(col));
      } else if (col === 0) {
        serialTypes.push(encodeVarint(8));
      } else if (col === 1) {
        serialTypes.push(encodeVarint(9));
      } else if (col >= -128 && col <= 127) {
        serialTypes.push(encodeVarint(1));
        dataChunks.push(encodeIntBE(col, 1));
      } else if (col >= -32768 && col <= 32767) {
        serialTypes.push(encodeVarint(2));
        dataChunks.push(encodeIntBE(col, 2));
      } else if (col >= -8388608 && col <= 8388607) {
        serialTypes.push(encodeVarint(3));
        dataChunks.push(encodeIntBE(col, 3));
      } else if (col >= -2147483648 && col <= 2147483647) {
        serialTypes.push(encodeVarint(4));
        dataChunks.push(encodeIntBE(col, 4));
      } else if (col >= -140737488355328 && col <= 140737488355327) {
        serialTypes.push(encodeVarint(5));
        dataChunks.push(encodeIntBE(col, 6));
      } else {
        serialTypes.push(encodeVarint(6));
        dataChunks.push(encodeIntBE(col, 8));
      }
    } else if (typeof col === 'string') {
      const utf8 = textEncoder.encode(col);
      serialTypes.push(encodeVarint(13 + 2 * utf8.length));
      dataChunks.push(utf8);
    } else {
      serialTypes.push(encodeVarint(12 + 2 * col.length));
      dataChunks.push(col);
    }
  }

  const serialHeader = concatBytes(serialTypes);
  let headerLen = 1 + serialHeader.length;
  let headerLenVar = encodeVarint(headerLen);
  while (headerLenVar.length + serialHeader.length !== headerLen) {
    headerLen = headerLenVar.length + serialHeader.length;
    headerLenVar = encodeVarint(headerLen);
  }

  return concatBytes([headerLenVar, serialHeader, ...dataChunks]);
}

function writeU16BE(buf: Uint8Array, off: number, val: number): void {
  buf[off] = (val >>> 8) & 0xff;
  buf[off + 1] = val & 0xff;
}

function writeU32BE(buf: Uint8Array, off: number, val: number): void {
  buf[off] = (val >>> 24) & 0xff;
  buf[off + 1] = (val >>> 16) & 0xff;
  buf[off + 2] = (val >>> 8) & 0xff;
  buf[off + 3] = val & 0xff;
}

interface TableRow {
  rowid: number;
  payload: Uint8Array;
}

interface ChildPageRef {
  pageNum: number;
  maxRowid: number;
}

class SqlitePageAllocator {
  readonly pages: Uint8Array[] = [];

  allocPage(): { pageNum: number; buf: Uint8Array } {
    const buf = new Uint8Array(PAGE_SIZE);
    this.pages.push(buf);
    return { pageNum: this.pages.length, buf };
  }
}

function buildLeafCell(
  allocator: SqlitePageAllocator,
  rowid: number,
  payload: Uint8Array,
): Uint8Array {
  const P = payload.length;
  const pVar = encodeVarint(P);
  const rVar = encodeVarint(rowid);

  if (P <= MAX_LEAF_PAYLOAD) {
    return concatBytes([pVar, rVar, payload]);
  }

  const K = MIN_LEAF_PAYLOAD + ((P - MIN_LEAF_PAYLOAD) % OVERFLOW_DATA_BYTES);
  const inlineSize = K <= MAX_LEAF_PAYLOAD ? K : MIN_LEAF_PAYLOAD;

  const remaining = payload.subarray(inlineSize);
  const numOverflow = Math.ceil(remaining.length / OVERFLOW_DATA_BYTES);
  const overflowPages: Array<{ pageNum: number; buf: Uint8Array }> = [];
  for (let i = 0; i < numOverflow; i++) {
    overflowPages.push(allocator.allocPage());
  }

  for (let i = 0; i < numOverflow; i++) {
    const start = i * OVERFLOW_DATA_BYTES;
    const end = Math.min(remaining.length, start + OVERFLOW_DATA_BYTES);
    const chunk = remaining.subarray(start, end);
    const { buf } = overflowPages[i];
    const nextPage = i + 1 < numOverflow ? overflowPages[i + 1].pageNum : 0;
    writeU32BE(buf, 0, nextPage);
    buf.set(chunk, 4);
  }

  const overflowPtr = new Uint8Array(4);
  writeU32BE(overflowPtr, 0, overflowPages[0].pageNum);

  return concatBytes([pVar, rVar, payload.subarray(0, inlineSize), overflowPtr]);
}

function packBTreeLeafPage(
  pageBuf: Uint8Array,
  headerOffset: number,
  pageType: number,
  cells: Uint8Array[],
): void {
  const ptrArrayStart = headerOffset + 8;
  let contentEnd = PAGE_SIZE;

  for (let i = 0; i < cells.length; i++) {
    const cell = cells[i];
    contentEnd -= cell.length;
    pageBuf.set(cell, contentEnd);
    writeU16BE(pageBuf, ptrArrayStart + i * 2, contentEnd);
  }

  pageBuf[headerOffset] = pageType; // 0x0d = table leaf, 0x0a = index leaf
  writeU16BE(pageBuf, headerOffset + 1, 0); // first freeblock
  writeU16BE(pageBuf, headerOffset + 3, cells.length); // cell count
  // Per SQLite3 file format spec §1.6, 0 in offset+5 denotes 65536 (NOT 4096).
  writeU16BE(pageBuf, headerOffset + 5, contentEnd === 65536 ? 0 : contentEnd);
  pageBuf[headerOffset + 7] = 0; // fragmented free bytes
}

function packLeafPage(
  pageBuf: Uint8Array,
  headerOffset: number,
  cells: Uint8Array[],
): void {
  packBTreeLeafPage(pageBuf, headerOffset, 0x0d, cells);
}

function buildInteriorLayer(
  allocator: SqlitePageAllocator,
  children: ChildPageRef[],
): ChildPageRef[] {
  const parents: ChildPageRef[] = [];
  const headerSize = 12;
  const maxBodyBytes = PAGE_SIZE - headerSize;

  let idx = 0;
  while (idx < children.length) {
    const group: Array<{ child: ChildPageRef; cell?: Uint8Array }> = [];
    let usedBytes = 0;

    while (idx < children.length) {
      const child = children[idx];
      const cell = concatBytes([encodeIntBE(child.pageNum, 4), encodeVarint(child.maxRowid)]);
      const needed = 2 + cell.length;

      // Ensure if another page follows, current group leaves at least 2 children for the next group
      const remainingAfter = children.length - (idx + 1);
      if (group.length >= 1 && usedBytes + needed > maxBodyBytes) {
        break;
      }
      if (remainingAfter === 1 && group.length >= 2 && usedBytes + needed > maxBodyBytes - 16) {
        break;
      }

      group.push({ child, cell });
      usedBytes += needed;
      idx++;

      if (usedBytes >= maxBodyBytes - 16 && children.length - idx >= 2) {
        break;
      }
    }

    const { pageNum, buf } = allocator.allocPage();
    const rightMost = group[group.length - 1].child;
    const interiorCount = group.length - 1;
    let contentEnd = PAGE_SIZE;

    for (let i = 0; i < interiorCount; i++) {
      const cell = group[i].cell!;
      contentEnd -= cell.length;
      buf.set(cell, contentEnd);
      writeU16BE(buf, headerSize + i * 2, contentEnd);
    }

    buf[0] = 0x05; // Interior table B-tree page
    writeU16BE(buf, 1, 0);
    writeU16BE(buf, 3, interiorCount);
    writeU16BE(buf, 5, contentEnd === 65536 ? 0 : contentEnd);
    buf[7] = 0;
    writeU32BE(buf, 8, rightMost.pageNum);

    parents.push({
      pageNum,
      maxRowid: rightMost.maxRowid,
    });
  }

  return parents;
}

function buildTableBTree(allocator: SqlitePageAllocator, rows: TableRow[]): number {
  if (rows.length === 0) {
    const { pageNum, buf } = allocator.allocPage();
    packLeafPage(buf, 0, []);
    return pageNum;
  }

  const leafRefs: ChildPageRef[] = [];
  let currentCells: Uint8Array[] = [];
  let currentMaxRowid = 0;
  let usedBytes = 0;
  const maxBody = PAGE_SIZE - 8;

  const flushLeaf = () => {
    const { pageNum, buf } = allocator.allocPage();
    packLeafPage(buf, 0, currentCells);
    leafRefs.push({ pageNum, maxRowid: currentMaxRowid });
    currentCells = [];
    usedBytes = 0;
  };

  for (const row of rows) {
    const cell = buildLeafCell(allocator, row.rowid, row.payload);
    const needed = 2 + cell.length;
    if (currentCells.length > 0 && usedBytes + needed > maxBody) {
      flushLeaf();
    }
    currentCells.push(cell);
    currentMaxRowid = row.rowid;
    usedBytes += needed;
  }

  if (currentCells.length > 0) {
    flushLeaf();
  }

  let level = leafRefs;
  while (level.length > 1) {
    level = buildInteriorLayer(allocator, level);
  }
  return level[0].pageNum;
}

function makeIndexLeafCell(payload: Uint8Array): Uint8Array {
  return concatBytes([encodeVarint(payload.length), payload]);
}

function makeIndexInteriorCell(leftChildPage: number, payload: Uint8Array): Uint8Array {
  return concatBytes([encodeIntBE(leftChildPage, 4), encodeVarint(payload.length), payload]);
}

/**
 * Builds a SQLite3 Index B-tree (`0x0a` leaf + `0x02` interior with promoted separator keys)
 * from pre-sorted index record payloads (e.g. `[zoom_level, tile_column, tile_row, rowid]`).
 */
function buildIndexBTree(allocator: SqlitePageAllocator, sortedPayloads: Uint8Array[]): number {
  if (sortedPayloads.length === 0) {
    const { pageNum, buf } = allocator.allocPage();
    packBTreeLeafPage(buf, 0, 0x0a, []);
    return pageNum;
  }

  const maxLeafBody = PAGE_SIZE - 8;
  const leafPages: number[] = [];
  const leafSeps: Uint8Array[] = [];
  let curCells: Uint8Array[] = [];
  let curPayloads: Uint8Array[] = [];
  let usedBytes = 0;

  const flushIndexLeaf = () => {
    const { pageNum, buf } = allocator.allocPage();
    packBTreeLeafPage(buf, 0, 0x0a, curCells);
    leafPages.push(pageNum);
    curCells = [];
    curPayloads = [];
    usedBytes = 0;
  };

  for (let i = 0; i < sortedPayloads.length; i++) {
    const payload = sortedPayloads[i];
    const cell = makeIndexLeafCell(payload);
    const needed = 2 + cell.length;
    if (curCells.length > 0 && usedBytes + needed > maxLeafBody) {
      if (i < sortedPayloads.length - 1) {
        flushIndexLeaf();
        leafSeps.push(payload);
        continue;
      } else {
        // Very last entry does not fit: promote last entry from current leaf so final leaf has >= 1 cell
        curCells.pop();
        const promoted = curPayloads.pop()!;
        flushIndexLeaf();
        leafSeps.push(promoted);
      }
    }
    curCells.push(cell);
    curPayloads.push(payload);
    usedBytes += needed;
  }

  if (curCells.length > 0) {
    flushIndexLeaf();
  }

  let nodes = leafPages;
  let seps = leafSeps;
  const maxInteriorBody = PAGE_SIZE - 12;

  while (nodes.length > 1) {
    const nextNodes: number[] = [];
    const nextSeps: Uint8Array[] = [];
    let idx = 0;

    while (idx < seps.length) {
      const pageCells: Uint8Array[] = [];
      let used = 0;
      let rightMostPage = nodes[idx];

      while (idx < seps.length) {
        const cell = makeIndexInteriorCell(nodes[idx], seps[idx]);
        const needed = 2 + cell.length;

        if (pageCells.length >= 1 && used + needed > maxInteriorBody) {
          if (seps.length - idx === 1) {
            // Only one separator remains; unwind previous cell to promote it so next page gets >= 1 cell
            pageCells.pop();
            idx--;
            rightMostPage = nodes[idx];
          }
          break;
        }

        pageCells.push(cell);
        used += needed;
        rightMostPage = nodes[idx + 1];
        idx++;
      }

      const { pageNum, buf } = allocator.allocPage();
      let contentEnd = PAGE_SIZE;
      for (let i = 0; i < pageCells.length; i++) {
        const cell = pageCells[i];
        contentEnd -= cell.length;
        buf.set(cell, contentEnd);
        writeU16BE(buf, 12 + i * 2, contentEnd);
      }
      buf[0] = 0x02; // Interior index B-tree page
      writeU16BE(buf, 1, 0);
      writeU16BE(buf, 3, pageCells.length);
      writeU16BE(buf, 5, contentEnd === 65536 ? 0 : contentEnd);
      buf[7] = 0;
      writeU32BE(buf, 8, rightMostPage);
      nextNodes.push(pageNum);

      if (idx < seps.length) {
        nextSeps.push(seps[idx]);
        idx++;
      }
    }

    nodes = nextNodes;
    seps = nextSeps;
  }

  return nodes[0];
}

export interface MbtilesTileInput {
  z: number;
  x: number;
  yXyz: number;
  data: Uint8Array;
}

export interface MbtilesBuildInput {
  metadata: Record<string, string>;
  tiles: MbtilesTileInput[];
}

export function buildMbtilesSqliteBytes(input: MbtilesBuildInput): Uint8Array {
  const allocator = new SqlitePageAllocator();
  // Page 1 reserved for DB header + sqlite_schema
  const page1 = allocator.allocPage();

  const metaRows: TableRow[] = Object.entries(input.metadata).map(([k, v], i) => ({
    rowid: i + 1,
    payload: encodeRecord([k, v]),
  }));
  const metadataRoot = buildTableBTree(allocator, metaRows);

  // Deduplicate tiles by (z, x, tmsY) with last-write-wins so UNIQUE INDEX tile_index stays valid
  const dedupedByKey = new Map<string, { z: number; x: number; tmsY: number; data: Uint8Array }>();
  for (const t of input.tiles) {
    const tmsY = (1 << t.z) - 1 - t.yXyz;
    dedupedByKey.set(`${t.z}/${t.x}/${tmsY}`, { z: t.z, x: t.x, tmsY, data: t.data });
  }
  const uniqueTiles = Array.from(dedupedByKey.values());

  const tileRows: TableRow[] = uniqueTiles.map((t, i) => ({
    rowid: i + 1,
    payload: encodeRecord([t.z, t.x, t.tmsY, t.data]),
  }));
  const tilesRoot = buildTableBTree(allocator, tileRows);

  // Build MBTiles 1.3 UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)
  const indexEntries = uniqueTiles
    .map((t, i) => ({ z: t.z, x: t.x, tmsY: t.tmsY, rowid: i + 1 }))
    .sort((a, b) => a.z - b.z || a.x - b.x || a.tmsY - b.tmsY || a.rowid - b.rowid)
    .map((e) => encodeRecord([e.z, e.x, e.tmsY, e.rowid]));
  const tileIndexRoot = buildIndexBTree(allocator, indexEntries);

  // Build sqlite_schema rows on Page 1 (offset 100)
  const schemaRows: TableRow[] = [
    {
      rowid: 1,
      payload: encodeRecord([
        'table',
        'metadata',
        'metadata',
        metadataRoot,
        'CREATE TABLE metadata (name text, value text)',
      ]),
    },
    {
      rowid: 2,
      payload: encodeRecord([
        'table',
        'tiles',
        'tiles',
        tilesRoot,
        'CREATE TABLE tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob)',
      ]),
    },
    {
      rowid: 3,
      payload: encodeRecord([
        'index',
        'tile_index',
        'tiles',
        tileIndexRoot,
        'CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)',
      ]),
    },
  ];
  const schemaCells = schemaRows.map((r) => buildLeafCell(allocator, r.rowid, r.payload));
  packLeafPage(page1.buf, 100, schemaCells);

  // Write 100-byte SQLite3 Database Header into Page 1
  const headerMagic = textEncoder.encode('SQLite format 3\0');
  page1.buf.set(headerMagic, 0);
  writeU16BE(page1.buf, 16, PAGE_SIZE);
  page1.buf[18] = 1; // write version
  page1.buf[19] = 1; // read version
  page1.buf[20] = 0; // reserved space
  page1.buf[21] = 64; // max payload fraction
  page1.buf[22] = 32; // min payload fraction
  page1.buf[23] = 32; // leaf payload fraction
  writeU32BE(page1.buf, 24, 1); // file change counter
  writeU32BE(page1.buf, 28, allocator.pages.length); // database size in pages
  writeU32BE(page1.buf, 32, 0); // first freelist trunk
  writeU32BE(page1.buf, 36, 0); // total freelist pages
  writeU32BE(page1.buf, 40, 1); // schema cookie
  writeU32BE(page1.buf, 44, 4); // schema format number (4)
  writeU32BE(page1.buf, 48, 0); // default cache size
  writeU32BE(page1.buf, 52, 0); // largest root b-tree page
  writeU32BE(page1.buf, 56, 1); // UTF-8 encoding
  writeU32BE(page1.buf, 60, 0); // user version
  writeU32BE(page1.buf, 64, 0); // incremental vacuum
  writeU32BE(page1.buf, 68, 0); // application id
  writeU32BE(page1.buf, 92, 1); // version-valid-for
  writeU32BE(page1.buf, 96, 3045000); // SQLITE_VERSION_NUMBER

  return concatBytes(allocator.pages);
}

function lonLatToTile(lon: number, lat: number, z: number): { x: number; y: number } {
  const clampedLat = Math.max(-85.0511, Math.min(85.0511, lat));
  const n = 1 << z;
  const x = Math.max(0, Math.min(n - 1, Math.floor(((lon + 180) / 360) * n)));
  const latRad = (clampedLat * Math.PI) / 180;
  const y = Math.max(
    0,
    Math.min(
      n - 1,
      Math.floor(((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n),
    ),
  );
  return { x, y };
}

export interface AtakExportOptions {
  viewportBounds: [number, number, number, number];
  datasetBounds: [number, number, number, number];
  center: [number, number];
  currentZoom: number;
  reliefParams: TerrainReliefParams;
  maxTiles?: number;
  maxZoom?: number;
  datasetName?: string;
  filename?: string;
  onProgress?: (done: number, total: number) => void;
}

export interface AtakExportResult {
  bytes: Uint8Array;
  tileCount: number;
  minZoom: number;
  maxZoom: number;
  filename: string;
}

function slugifyExportName(raw: string): string {
  const slug = raw
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');
  return slug || 'terrain';
}

function formatCoordTag(lat: number, lon: number): string {
  const ns = lat >= 0 ? 'n' : 's';
  const ew = lon >= 0 ? 'e' : 'w';
  return `${Math.abs(lat).toFixed(2)}${ns}_${Math.abs(lon).toFixed(2)}${ew}`.replace(/\./g, 'p');
}

export async function exportViewportToMbtiles(opts: AtakExportOptions): Promise<AtakExportResult> {
  const maxTiles = opts.maxTiles ?? 400;
  const west = Math.max(opts.datasetBounds[0], opts.viewportBounds[0]);
  const south = Math.max(opts.datasetBounds[1], opts.viewportBounds[1]);
  const east = Math.min(opts.datasetBounds[2], opts.viewportBounds[2]);
  const north = Math.min(opts.datasetBounds[3], opts.viewportBounds[3]);

  const effectiveBounds: [number, number, number, number] =
    west < east && south < north ? [west, south, east, north] : opts.datasetBounds;

  const zoomCap = Math.max(10, Math.min(17, Math.round(opts.maxZoom ?? 17)));
  const baseZ = Math.max(10, Math.min(zoomCap, Math.round(opts.currentZoom)));
  const minZ = Math.max(10, baseZ - 1);
  const maxTargetZ = Math.min(zoomCap, baseZ + 1);

  const coords: Array<{ z: number; x: number; y: number }> = [];
  let actualMaxZ = minZ;

  for (let z = minZ; z <= maxTargetZ; z++) {
    const tl = lonLatToTile(effectiveBounds[0], effectiveBounds[3], z);
    const br = lonLatToTile(effectiveBounds[2], effectiveBounds[1], z);
    const levelCoords: Array<{ z: number; x: number; y: number }> = [];
    for (let x = tl.x; x <= br.x; x++) {
      for (let y = tl.y; y <= br.y; y++) {
        levelCoords.push({ z, x, y });
      }
    }
    if (coords.length > 0 && coords.length + levelCoords.length > maxTiles) {
      break;
    }
    for (const c of levelCoords) {
      if (coords.length >= maxTiles) break;
      coords.push(c);
    }
    actualMaxZ = z;
  }

  const tiles: MbtilesTileInput[] = [];
  for (let i = 0; i < coords.length; i++) {
    const c = coords[i];
    const buf = await renderStyledReliefTilePng(c.z, c.x, c.y, opts.reliefParams);
    if (buf && buf.byteLength > 0) {
      tiles.push({
        z: c.z,
        x: c.x,
        yXyz: c.y,
        data: new Uint8Array(buf),
      });
    }
    if (opts.onProgress) {
      opts.onProgress(i + 1, coords.length);
    }
  }

  const trimmedName = opts.datasetName?.trim();
  const displayName = trimmedName
    ? trimmedName
    : `TerraZIM ATAK Terrain (${opts.center[1].toFixed(3)}, ${opts.center[0].toFixed(3)})`;
  const outFilename = opts.filename?.trim()
    ? opts.filename.trim()
    : trimmedName
      ? `terrazim_${slugifyExportName(trimmedName)}_atak.mbtiles`
      : `terrazim_atak_${formatCoordTag(opts.center[1], opts.center[0])}_z${minZ}-${actualMaxZ}.mbtiles`;

  const metadata: Record<string, string> = {
    name: displayName,
    type: 'baselayer',
    version: '1.0',
    description: `TerraZIM 1m LiDAR styled terrain (${opts.reliefParams.mode}, tier=${opts.reliefParams.compareTier})`,
    format: 'png',
    bounds: effectiveBounds.map((v) => v.toFixed(5)).join(','),
    center: `${opts.center[0].toFixed(5)},${opts.center[1].toFixed(5)},${baseZ}`,
    minzoom: String(minZ),
    maxzoom: String(actualMaxZ),
  };

  const bytes = buildMbtilesSqliteBytes({ metadata, tiles });
  return {
    bytes,
    tileCount: tiles.length,
    minZoom: minZ,
    maxZoom: actualMaxZ,
    filename: outFilename,
  };
}

export function triggerMbtilesDownload(bytes: Uint8Array, filename: string): void {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const blob = new Blob([copy], { type: 'application/vnd.sqlite3' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}
