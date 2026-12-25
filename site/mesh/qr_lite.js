/**
 * Zero-dependency QR Code encoder (Byte mode, ECC Level L, Versions 1–15)
 * for air-gapped NoSignalMesh Node Pairing, Blob Tickets, and NoSignalDrop Mission QR codes.
 * Matches the ISO/IEC 18004 V1–V15 ECC Level L spec table in terrazim/mesh/qr_svg.py.
 */
(() => {
  'use strict';

  // (version, size, ecPerBlock, blocksG1, dataPerB1, blocksG2, dataPerB2, alignCenters)
  const QR_SPECS_L = [
    { version: 1, size: 21, ecPerBlock: 7, blocksGroup1: 1, dataPerBlock1: 19, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [] },
    { version: 2, size: 25, ecPerBlock: 10, blocksGroup1: 1, dataPerBlock1: 34, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 18] },
    { version: 3, size: 29, ecPerBlock: 15, blocksGroup1: 1, dataPerBlock1: 55, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 22] },
    { version: 4, size: 33, ecPerBlock: 20, blocksGroup1: 1, dataPerBlock1: 80, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 26] },
    { version: 5, size: 37, ecPerBlock: 26, blocksGroup1: 1, dataPerBlock1: 108, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 30] },
    { version: 6, size: 41, ecPerBlock: 18, blocksGroup1: 2, dataPerBlock1: 68, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 34] },
    { version: 7, size: 45, ecPerBlock: 20, blocksGroup1: 2, dataPerBlock1: 78, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 22, 38] },
    { version: 8, size: 49, ecPerBlock: 24, blocksGroup1: 2, dataPerBlock1: 97, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 24, 42] },
    { version: 9, size: 53, ecPerBlock: 30, blocksGroup1: 2, dataPerBlock1: 116, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 26, 46] },
    { version: 10, size: 57, ecPerBlock: 18, blocksGroup1: 2, dataPerBlock1: 68, blocksGroup2: 2, dataPerBlock2: 69, alignCenters: [6, 28, 50] },
    { version: 11, size: 61, ecPerBlock: 20, blocksGroup1: 4, dataPerBlock1: 81, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 30, 54] },
    { version: 12, size: 65, ecPerBlock: 24, blocksGroup1: 2, dataPerBlock1: 92, blocksGroup2: 2, dataPerBlock2: 93, alignCenters: [6, 32, 58] },
    { version: 13, size: 69, ecPerBlock: 26, blocksGroup1: 4, dataPerBlock1: 107, blocksGroup2: 0, dataPerBlock2: 0, alignCenters: [6, 34, 62] },
    { version: 14, size: 73, ecPerBlock: 30, blocksGroup1: 3, dataPerBlock1: 115, blocksGroup2: 1, dataPerBlock2: 116, alignCenters: [6, 26, 46, 66] },
    { version: 15, size: 77, ecPerBlock: 22, blocksGroup1: 5, dataPerBlock1: 87, blocksGroup2: 1, dataPerBlock2: 88, alignCenters: [6, 26, 48, 70] },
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

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return GF_EXP[GF_LOG[a] + GF_LOG[b]];
  }

  function rsGeneratorPoly(degree) {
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

  function rsEncode(data, ecCount) {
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

  function computeFormatBits(mask) {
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

  function computeVersionBits(version) {
    let rem = version << 12;
    const gen = 0x1f25;
    for (let bit = 17; bit >= 12; bit--) {
      if ((rem >>> bit) & 1) {
        rem ^= gen << (bit - 12);
      }
    }
    return (version << 12) | rem;
  }

  function placeFinder(mat, size, r0, c0) {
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

  function placeAlignment(mat, size, r0, c0) {
    for (let dr = -2; dr <= 2; dr++) {
      for (let dc = -2; dc <= 2; dc++) {
        const dark =
          Math.abs(dr) === 2 || Math.abs(dc) === 2 || (dr === 0 && dc === 0);
        mat[(r0 + dr) * size + (c0 + dc)] = dark ? 2 : -2;
      }
    }
  }

  function encodeQrMatrix(text) {
    const bytes = new TextEncoder().encode(String(text || ''));
    let spec = null;
    for (const s of QR_SPECS_L) {
      const capBytes = s.blocksGroup1 * s.dataPerBlock1 + s.blocksGroup2 * s.dataPerBlock2;
      const headerBits = s.version <= 9 ? 12 : 20;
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

    const bits = [];
    const pushBits = (val, len) => {
      for (let i = len - 1; i >= 0; i--) {
        bits.push((val >>> i) & 1);
      }
    };
    pushBits(0b0100, 4);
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

    const blocks = [];
    const ecBlocks = [];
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

    const interleaved = [];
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

    const tryMask = (maskId) => {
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
            if (flip) masked[r * size + c] = -cur;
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

      const grid = [];
      let darkCount = 0;
      for (let r = 0; r < size; r++) {
        const rowArr = [];
        for (let c = 0; c < size; c++) {
          const isDark = masked[r * size + c] > 0;
          if (isDark) darkCount++;
          rowArr.push(isDark);
        }
        grid.push(rowArr);
      }
      const ratioPenalty = Math.abs(Math.floor((darkCount * 100) / (size * size)) - 50);
      return { version: spec.version, grid, score: ratioPenalty };
    };

    let best = tryMask(0);
    for (const m of [1, 2, 3]) {
      const cand = tryMask(m);
      if (cand.score < best.score) best = cand;
    }
    return best;
  }

  function encodeQrSvg(text, sizePx = 240, margin = 4) {
    const px = Number.isFinite(Number(sizePx)) ? Math.max(96, Math.min(1024, Math.round(Number(sizePx)))) : 240;
    const quiet = Number.isFinite(Number(margin)) ? Math.max(0, Math.min(16, Math.round(Number(margin)))) : 4;
    const { grid } = encodeQrMatrix(text);
    const n = grid.length;
    const vb = n + quiet * 2;
    const rects = [];
    for (let r = 0; r < n; r++) {
      for (let c = 0; c < n; c++) {
        if (grid[r][c]) {
          rects.push(`<rect x="${c + quiet}" y="${r + quiet}" width="1" height="1"/>`);
        }
      }
    }
    return (
      `<svg xmlns="http://www.w3.org/2000/svg" width="${px}" height="${px}" ` +
      `viewBox="0 0 ${vb} ${vb}" shape-rendering="crispEdges" role="img" aria-label="NoSignalMesh QR Code">` +
      `<rect width="${vb}" height="${vb}" fill="#ffffff"/>` +
      `<g fill="#0a0e12">${rects.join('')}</g></svg>`
    );
  }

  function toBase64Url(str) {
    const bytes = new TextEncoder().encode(str);
    let bin = '';
    for (let i = 0; i < bytes.length; i++) {
      bin += String.fromCharCode(bytes[i]);
    }
    return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function buildMissionQrUri(payload) {
    const src = payload && typeof payload === 'object' ? payload : {};
    const compact = {};
    if (src.v !== undefined) compact.v = src.v;
    if (src.n !== undefined) compact.n = String(src.n).slice(0, 48);
    if (Array.isArray(src.b)) {
      compact.b = src.b.map((v) => Number(Number(v).toFixed(5)));
    }
    if (Array.isArray(src.l)) compact.l = src.l;
    if (src.z !== undefined) compact.z = src.z;
    if (src.s) compact.s = src.s;
    if (src.iroh) compact.iroh = src.iroh;
    const encoded = toBase64Url(JSON.stringify(compact));
    return `nosignalmaps://m?v=1&d=${encoded}`;
  }

  const root = typeof window !== 'undefined' ? window : globalThis;
  root.NoSignalQr = { encodeQrSvg, buildMissionQrUri };
})();
