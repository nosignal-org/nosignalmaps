/**
 * Zero-dependency QR Code encoder (Byte mode, ECC Level L, Versions 1–15)
 * for air-gapped `nosignalmaps://m?v=1&d=...` Mission QR (legacy `terrazim://` accepted by decoders) and `WIFI:...` bootstrap codes.
 * Matches ISO/IEC 18004 V1–V15 ECC Level L spec tables in `site/mesh/qr_lite.js` and `terrazim/mesh/qr_svg.py`.
 */

export const MAX_QR_URI_BYTES = 520;
export const INLINE_QR_PIVOT_BYTES = 260;

interface QrVersionSpec {
  version: number;
  size: number;
  totalCodewords: number;
  ecPerBlock: number;
  blocksGroup1: number;
  dataPerBlock1: number;
  blocksGroup2: number;
  dataPerBlock2: number;
  alignCenters: number[];
}

// ISO/IEC 18004 ECC Level L parameters (supports up to 520 bytes at V15)
const QR_SPECS_L: readonly QrVersionSpec[] = [
  { version: 1, size: 21, totalCodewords: 26, ecPerBlock: 7, blocksGroup1: 1, dataPerBlock1: 19, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [] },
  { version: 2, size: 25, totalCodewords: 44, ecPerBlock: 10, blocksGroup1: 1, dataPerBlock1: 34, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 18] },
  { version: 3, size: 29, totalCodewords: 70, ecPerBlock: 15, blocksGroup1: 1, dataPerBlock1: 55, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 22] },
  { version: 4, size: 33, totalCodewords: 100, ecPerBlock: 20, blocksGroup1: 1, dataPerBlock1: 80, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 26] },
  { version: 5, size: 37, totalCodewords: 134, ecPerBlock: 26, blocksGroup1: 1, dataPerBlock1: 108, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 30] },
  { version: 6, size: 41, totalCodewords: 172, ecPerBlock: 18, blocksGroup1: 2, dataPerBlock1: 68, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 34] },
  { version: 7, size: 45, totalCodewords: 196, ecPerBlock: 20, blocksGroup1: 2, dataPerBlock1: 78, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 22, 38] },
  { version: 8, size: 49, totalCodewords: 242, ecPerBlock: 24, blocksGroup1: 2, dataPerBlock1: 97, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 24, 42] },
  { version: 9, size: 53, totalCodewords: 292, ecPerBlock: 30, blocksGroup1: 2, dataPerBlock1: 116, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 26, 46] },
  { version: 10, size: 57, totalCodewords: 346, ecPerBlock: 18, blocksGroup1: 2, dataPerBlock1: 68, blocksGroup2: 2, dataPerBlock2: 69, alignCenters: [6, 28, 50] },
  { version: 11, size: 61, totalCodewords: 404, ecPerBlock: 20, blocksGroup1: 4, dataPerBlock1: 81, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 30, 54] },
  { version: 12, size: 65, totalCodewords: 466, ecPerBlock: 24, blocksGroup1: 2, dataPerBlock1: 92, blocksGroup2: 2, dataPerBlock2: 93, alignCenters: [6, 32, 58] },
  { version: 13, size: 69, totalCodewords: 532, ecPerBlock: 26, blocksGroup1: 4, dataPerBlock1: 107, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 34, 62] },
  { version: 14, size: 73, totalCodewords: 581, ecPerBlock: 30, blocksGroup1: 3, dataPerBlock1: 115, blocksGroup2: 1, dataPerBlock2: 116, alignCenters: [6, 26, 46, 66] },
  { version: 15, size: 77, totalCodewords: 655, ecPerBlock: 22, blocksGroup1: 5, dataPerBlock1: 87, blocksGroup2: 1, dataPerBlock2: 88, alignCenters: [6, 26, 48, 70] },
];

const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);
(() => {
  let x = 1;
  for (let i = 0; i < 255; i++) {
    GF_EXP[i] = x;
    GF_LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i++) {
    GF_EXP[i] = GF_EXP[i - 255];
  }
})();

function gfMul(a: number, b: number): number {
  if (a === 0 || b === 0) return 0;
  return GF_EXP[GF_LOG[a] + GF_LOG[b]];
}

function rsGeneratorPoly(degree: number): Uint8Array {
  let poly = new Uint8Array([1]);
  for (let i = 0; i < degree; i++) {
    const next = new Uint8Array(poly.length + 1);
    const root = GF_EXP[i];
    for (let j = 0; j < poly.length; j++) {
      next[j] ^= poly[j];
      next[j + 1] ^= gfMul(poly[j], root);
    }
    poly = next;
  }
  return poly;
}

function rsEncode(data: Uint8Array, ecCount: number): Uint8Array {
  const gen = rsGeneratorPoly(ecCount);
  const res = new Uint8Array(ecCount);
  for (let i = 0; i < data.length; i++) {
    const factor = data[i] ^ res[0];
    res.copyWithin(0, 1);
    res[ecCount - 1] = 0;
    if (factor !== 0) {
      for (let j = 0; j < ecCount; j++) {
        res[j] ^= gfMul(gen[j + 1], factor);
      }
    }
  }
  return res;
}

function computeFormatBits(mask: number): number {
  // ECC L = 0b01; format bits = (01 << 3) | mask = 8 + mask
  const data = (0b01 << 3) | (mask & 0x7);
  let rem = data << 10;
  const gen = 0x537;
  for (let bit = 14; bit >= 10; bit--) {
    if ((rem >>> bit) & 1) {
      rem ^= gen << (bit - 10);
    }
  }
  return ((data << 10) | rem) ^ 0x5412;
}

function computeVersionBits(version: number): number {
  let rem = version << 12;
  const gen = 0x1f25;
  for (let bit = 17; bit >= 12; bit--) {
    if ((rem >>> bit) & 1) {
      rem ^= gen << (bit - 12);
    }
  }
  return (version << 12) | rem;
}

function placeFinder(mat: Int8Array, size: number, r0: number, c0: number): void {
  for (let dr = -1; dr <= 7; dr++) {
    for (let dc = -1; dc <= 7; dc++) {
      const r = r0 + dr;
      const c = c0 + dc;
      if (r < 0 || r >= size || c < 0 || c >= size) continue;
      const inOuter = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
      const dark =
        inOuter &&
        (dr === 0 ||
          dr === 6 ||
          dc === 0 ||
          dc === 6 ||
          (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4));
      mat[r * size + c] = dark ? 2 : -2;
    }
  }
}

function placeAlignment(mat: Int8Array, size: number, r0: number, c0: number): void {
  for (let dr = -2; dr <= 2; dr++) {
    for (let dc = -2; dc <= 2; dc++) {
      const dark =
        Math.abs(dr) === 2 || Math.abs(dc) === 2 || (dr === 0 && dc === 0);
      mat[(r0 + dr) * size + (c0 + dc)] = dark ? 2 : -2;
    }
  }
}

export function encodeQrMatrix(text: string): boolean[][] {
  const bytes = new TextEncoder().encode(text);
  let spec: QrVersionSpec | null = null;
  for (const s of QR_SPECS_L) {
    const capBytes = s.blocksGroup1 * s.dataPerBlock1 + s.blocksGroup2 * s.dataPerBlock2;
    const headerBits = s.version <= 9 ? 12 : 20; // 4 mode + 8/16 char count
    const neededCodewords = Math.ceil((headerBits + bytes.length * 8) / 8);
    if (neededCodewords <= capBytes) {
      spec = s;
      break;
    }
  }
  if (!spec) {
    spec = QR_SPECS_L[QR_SPECS_L.length - 1];
  }

  const totalDataCw = spec.blocksGroup1 * spec.dataPerBlock1 + spec.blocksGroup2 * spec.dataPerBlock2;
  const maxBytes = totalDataCw - (spec.version <= 9 ? 2 : 3);
  const payload = bytes.length <= maxBytes ? bytes : bytes.subarray(0, maxBytes);

  // Bitstream encoding
  const bits: number[] = [];
  const pushBits = (val: number, len: number) => {
    for (let i = len - 1; i >= 0; i--) {
      bits.push((val >>> i) & 1);
    }
  };
  pushBits(0b0100, 4); // Byte mode
  pushBits(payload.length, spec.version <= 9 ? 8 : 16);
  for (let i = 0; i < payload.length; i++) {
    pushBits(payload[i], 8);
  }
  const totalBits = totalDataCw * 8;
  const term = Math.min(4, totalBits - bits.length);
  pushBits(0, term);
  while (bits.length % 8 !== 0) bits.push(0);
  const padBytes = [0xec, 0x11];
  let padIdx = 0;
  while (bits.length < totalBits) {
    pushBits(padBytes[padIdx % 2], 8);
    padIdx++;
  }

  const dataCw = new Uint8Array(totalDataCw);
  for (let i = 0; i < totalDataCw; i++) {
    let b = 0;
    for (let k = 0; k < 8; k++) {
      b = (b << 1) | bits[i * 8 + k];
    }
    dataCw[i] = b;
  }

  // Split into RS blocks & interleave
  const blocks: Uint8Array[] = [];
  const ecBlocks: Uint8Array[] = [];
  let cursor = 0;
  for (let b = 0; b < spec.blocksGroup1; b++) {
    const slice = dataCw.subarray(cursor, cursor + spec.dataPerBlock1);
    cursor += spec.dataPerBlock1;
    blocks.push(slice);
    ecBlocks.push(rsEncode(slice, spec.ecPerBlock));
  }
  for (let b = 0; b < spec.blocksGroup2; b++) {
    const slice = dataCw.subarray(cursor, cursor + spec.dataPerBlock2);
    cursor += spec.dataPerBlock2;
    blocks.push(slice);
    ecBlocks.push(rsEncode(slice, spec.ecPerBlock));
  }

  const interleaved: number[] = [];
  const maxDataLen = Math.max(spec.dataPerBlock1, spec.dataPerBlock2);
  for (let i = 0; i < maxDataLen; i++) {
    for (const blk of blocks) {
      if (i < blk.length) interleaved.push(blk[i]);
    }
  }
  for (let i = 0; i < spec.ecPerBlock; i++) {
    for (const ec of ecBlocks) {
      if (i < ec.length) interleaved.push(ec[i]);
    }
  }

  // Place fixed function patterns (values: +2/-2 = reserved dark/light, +1/-1 = data)
  const size = spec.size;
  const mat = new Int8Array(size * size);
  placeFinder(mat, size, 0, 0);
  placeFinder(mat, size, 0, size - 7);
  placeFinder(mat, size, size - 7, 0);

  for (let i = 8; i < size - 8; i++) {
    const v = i % 2 === 0 ? 2 : -2;
    if (mat[6 * size + i] === 0) mat[6 * size + i] = v;
    if (mat[i * size + 6] === 0) mat[i * size + 6] = v;
  }

  for (const r of spec.alignCenters) {
    for (const c of spec.alignCenters) {
      if (mat[r * size + c] === 0) {
        placeAlignment(mat, size, r, c);
      }
    }
  }

  // Dark module & reserve format/version areas
  mat[(4 * spec.version + 9) * size + 8] = 2;
  for (let i = 0; i < 9; i++) {
    if (mat[8 * size + i] === 0) mat[8 * size + i] = -2;
    if (mat[i * size + 8] === 0) mat[i * size + 8] = -2;
  }
  for (let i = 0; i < 8; i++) {
    if (mat[8 * size + (size - 1 - i)] === 0) mat[8 * size + (size - 1 - i)] = -2;
    if (mat[(size - 1 - i) * size + 8] === 0) mat[(size - 1 - i) * size + 8] = -2;
  }
  if (spec.version >= 7) {
    const vBits = computeVersionBits(spec.version);
    for (let i = 0; i < 18; i++) {
      const bit = ((vBits >>> i) & 1) !== 0 ? 2 : -2;
      const a = Math.floor(i / 3);
      const b = i % 3;
      mat[a * size + (size - 11 + b)] = bit;
      mat[(size - 11 + b) * size + a] = bit;
    }
  }

  // Zigzag data placement
  let bitIdx = 0;
  const totalPayloadBits = interleaved.length * 8;
  let up = true;
  for (let col = size - 1; col >= 1; col -= 2) {
    if (col === 6) col--;
    for (let step = 0; step < size; step++) {
      const row = up ? size - 1 - step : step;
      for (const c of [col, col - 1]) {
        if (mat[row * size + c] !== 0) continue;
        let bitVal = false;
        if (bitIdx < totalPayloadBits) {
          const byte = interleaved[bitIdx >>> 3];
          bitVal = ((byte >>> (7 - (bitIdx & 7))) & 1) !== 0;
        }
        bitIdx++;
        mat[row * size + c] = bitVal ? 1 : -1;
      }
    }
    up = !up;
  }

  // Pick mask 0 (i + j) % 2 === 0 vs mask 2 (j % 3 === 0) by simple balance score
  const tryMask = (maskId: number): { grid: boolean[][]; score: number } => {
    const masked = new Int8Array(mat);
    for (let r = 0; r < size; r++) {
      for (let c = 0; c < size; c++) {
        const cur = masked[r * size + c];
        if (cur === 1 || cur === -1) {
          const flip =
            maskId === 0
              ? (r + c) % 2 === 0
              : maskId === 1
                ? r % 2 === 0
                : maskId === 2
                  ? c % 3 === 0
                  : (r + c) % 3 === 0;
          if (flip) masked[r * size + c] = -cur as -1 | 1;
        }
      }
    }
    const fmt = computeFormatBits(maskId);
    for (let i = 0; i <= 5; i++) {
      const v = ((fmt >>> i) & 1) !== 0 ? 2 : -2;
      masked[8 * size + i] = v;
      masked[(size - 1 - i) * size + 8] = v;
    }
    masked[8 * size + 7] = ((fmt >>> 6) & 1) !== 0 ? 2 : -2;
    masked[(size - 7) * size + 8] = ((fmt >>> 6) & 1) !== 0 ? 2 : -2;
    masked[8 * size + 8] = ((fmt >>> 7) & 1) !== 0 ? 2 : -2;
    masked[7 * size + 8] = ((fmt >>> 8) & 1) !== 0 ? 2 : -2;
    for (let i = 9; i < 15; i++) {
      const v = ((fmt >>> i) & 1) !== 0 ? 2 : -2;
      masked[(14 - i) * size + 8] = v;
      masked[8 * size + (size - 15 + i)] = v;
    }

    const grid: boolean[][] = [];
    let darkCount = 0;
    for (let r = 0; r < size; r++) {
      const rowArr: boolean[] = [];
      for (let c = 0; c < size; c++) {
        const isDark = masked[r * size + c] > 0;
        if (isDark) darkCount++;
        rowArr.push(isDark);
      }
      grid.push(rowArr);
    }
    const ratioPenalty = Math.abs((darkCount * 100) / (size * size) - 50);
    return { grid, score: ratioPenalty };
  };

  let best = tryMask(0);
  for (const m of [1, 2, 3]) {
    const cand = tryMask(m);
    if (cand.score < best.score) best = cand;
  }
  return best.grid;
}

export function encodeQrSvg(text: string, sizePx = 176): string {
  const mat = encodeQrMatrix(text);
  const n = mat.length;
  const quiet = 2;
  const vb = n + quiet * 2;
  const rects: string[] = [];
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (mat[r][c]) {
        rects.push(`<rect x="${c + quiet}" y="${r + quiet}" width="1" height="1"/>`);
      }
    }
  }
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="${sizePx}" height="${sizePx}" ` +
    `viewBox="0 0 ${vb} ${vb}" shape-rendering="crispEdges" role="img" aria-label="Offline Mission QR Code">` +
    `<rect width="${vb}" height="${vb}" fill="#ffffff"/>` +
    `<g fill="#0a0e12">${rects.join('')}</g></svg>`
  );
}

function bytesToBase64Url(bytes: Uint8Array): string {
  let bin = '';
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/**
 * Pure-TS RFC 1950 zlib stream wrapper using uncompressed stored DEFLATE blocks + Adler-32.
 * Decodes identically in Rust `flate2::read::ZlibDecoder` and Python `zlib.decompress`.
 */
function zlibStoredWrap(data: Uint8Array): Uint8Array {
  const MAX_BLOCK = 65535;
  const blockCount = Math.max(1, Math.ceil(data.length / MAX_BLOCK));
  const out = new Uint8Array(2 + blockCount * 5 + data.length + 4);
  // CMF=0x78 (deflate, 32 KiB window), FLG=0x01 (check bits valid, fastest)
  out[0] = 0x78;
  out[1] = 0x01;

  let pos = 2;
  let offset = 0;
  for (let i = 0; i < blockCount; i++) {
    const len = Math.min(MAX_BLOCK, data.length - offset);
    const nlen = (~len) & 0xffff;
    const isFinal = i === blockCount - 1 ? 0x01 : 0x00;
    out[pos++] = isFinal;
    out[pos++] = len & 0xff;
    out[pos++] = (len >>> 8) & 0xff;
    out[pos++] = nlen & 0xff;
    out[pos++] = (nlen >>> 8) & 0xff;
    if (len > 0) {
      out.set(data.subarray(offset, offset + len), pos);
      pos += len;
      offset += len;
    }
  }

  // Adler-32 checksum (big-endian)
  const MOD_ADLER = 65521;
  let s1 = 1;
  let s2 = 0;
  for (let i = 0; i < data.length; i++) {
    s1 = (s1 + data[i]) % MOD_ADLER;
    s2 = (s2 + s1) % MOD_ADLER;
  }
  const adler = ((s2 << 16) | s1) >>> 0;
  out[pos++] = (adler >>> 24) & 0xff;
  out[pos++] = (adler >>> 16) & 0xff;
  out[pos++] = (adler >>> 8) & 0xff;
  out[pos++] = adler & 0xff;
  return out;
}

export interface MissionQrPayloadInput {
  iroh?: string;
  m?: string;
  n?: string;
  b?: [number, number, number, number];
  g?: string;
  p?: Array<[number, number, number, number]>;
  l?: string[];
  z?: number;
  r?: string;
  w?: [string, string] | [string, string, string];
  s?: string;
  t?: string;
}

export function encodeMissionQrUri(payload: MissionQrPayloadInput): string {
  const compact: Record<string, unknown> = {};
  if (payload.iroh !== undefined && payload.iroh !== '') compact.iroh = payload.iroh;
  if (payload.m !== undefined && payload.m !== '') compact.m = payload.m;
  if (payload.n !== undefined && payload.n !== '') compact.n = payload.n.slice(0, 48);
  if (payload.b !== undefined) {
    compact.b = payload.b.map((v) => Number(v.toFixed(5)));
  }
  if (payload.g !== undefined && payload.g !== '') compact.g = payload.g;
  if (payload.p !== undefined && payload.p.length > 0) {
    compact.p = payload.p.map(([roleIdx, lat, lon, mask]) => [
      roleIdx,
      Number(lat.toFixed(5)),
      Number(lon.toFixed(5)),
      mask,
    ]);
  }
  if (payload.l !== undefined) compact.l = payload.l;
  if (payload.z !== undefined) compact.z = payload.z;
  if (payload.r !== undefined && payload.r !== '') compact.r = payload.r;
  if (payload.w !== undefined) compact.w = payload.w;
  if (payload.s !== undefined && payload.s !== '') compact.s = payload.s;
  if (payload.t !== undefined && payload.t !== '') compact.t = payload.t;
  const rawJson = new TextEncoder().encode(JSON.stringify(compact));
  const encoded = bytesToBase64Url(zlibStoredWrap(rawJson));
  return `nosignalmaps://m?v=1&d=${encoded}`;
}

function escapeWifiQrField(value: string): string {
  return value.replace(/([\\;:,])/g, '\\$1');
}

export function formatWifiQrString(
  ssid: string,
  password: string,
  security = 'WPA2',
): string {
  const norm = security.trim();
  const isNoPass = norm.toLowerCase() === 'nopass';
  const secToken = isNoPass ? 'nopass' : norm.toUpperCase() === 'WEP' ? 'WEP' : 'WPA';
  const escSsid = escapeWifiQrField(ssid);
  if (isNoPass) {
    return `WIFI:T:nopass;S:${escSsid};;`;
  }
  const escPass = escapeWifiQrField(password);
  return `WIFI:T:${secToken};S:${escSsid};P:${escPass};;`;
}
