export interface ZipEntry {
  name: string;
  data: Uint8Array;
}

export interface UnpackZipOptions {
  maxEntries?: number;
  maxEntryBytes?: number;
  maxTotalBytes?: number;
}

export const MAX_ZIP_ENTRIES = 512;
export const MAX_ZIP_ENTRY_BYTES = 32 * 1024 * 1024; // 32 MiB per entry
export const MAX_ZIP_TOTAL_BYTES = 64 * 1024 * 1024; // 64 MiB total uncompressed archive

const CRC32_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) {
      c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[i] = c >>> 0;
  }
  return table;
})();

export function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < bytes.length; i++) {
    c = CRC32_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

function sanitizeZipPath(rawName: string): string | null {
  const normalized = rawName.replace(/\\/g, '/').replace(/^\/+/, '');
  if (!normalized || normalized.endsWith('/')) return null;
  const segments = normalized.split('/');
  if (segments.some((seg) => seg === '..' || seg === '')) {
    const cleaned = segments.filter((seg) => seg && seg !== '.');
    if (cleaned.some((seg) => seg === '..') || cleaned.length === 0) {
      return null;
    }
    return cleaned.join('/');
  }
  return normalized;
}

async function decompressDeflateBounded(
  compressed: Uint8Array,
  maxBytes: number,
  entryName: string,
): Promise<Uint8Array> {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('Browser DecompressionStream is unavailable for DEFLATE ZIP entry');
  }
  const ds = new DecompressionStream('deflate-raw');
  const writer = ds.writable.getWriter();
  const copy = new Uint8Array(compressed.byteLength);
  copy.set(compressed);
  const writePromise = writer.write(copy).then(() => writer.close());
  // Prevent unhandled rejection if reader cancels early on zip-bomb overflow
  writePromise.catch(() => {});

  const reader = ds.readable.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value || value.byteLength === 0) continue;
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel();
        throw new Error(
          `ZIP entry "${entryName}" exceeds maximum decompressed size (${maxBytes} bytes)`,
        );
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }

  await writePromise;
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

/**
 * Pure-TS zero-dependency ZIP central-directory reader supporting STORED (0)
 * and DEFLATE (8, via bounded Web `DecompressionStream('deflate-raw')`).
 */
export async function unpackZipEntries(
  zipBytes: Uint8Array,
  opts?: UnpackZipOptions,
): Promise<ZipEntry[]> {
  const maxEntries = Math.max(1, opts?.maxEntries ?? MAX_ZIP_ENTRIES);
  const maxEntryBytes = Math.max(1, opts?.maxEntryBytes ?? MAX_ZIP_ENTRY_BYTES);
  const maxTotalBytes = Math.max(1, opts?.maxTotalBytes ?? MAX_ZIP_TOTAL_BYTES);

  if (zipBytes.byteLength < 22) {
    throw new Error('Invalid ZIP archive: file too small');
  }
  const view = new DataView(zipBytes.buffer, zipBytes.byteOffset, zipBytes.byteLength);
  const decoder = new TextDecoder('utf-8');
  const entries: ZipEntry[] = [];

  let eocdOffset = -1;
  const minOffset = Math.max(0, zipBytes.length - 65557);
  for (let i = zipBytes.length - 22; i >= minOffset; i--) {
    if (view.getUint32(i, true) === 0x06054b50) {
      eocdOffset = i;
      break;
    }
  }
  if (eocdOffset < 0) {
    throw new Error('Invalid ZIP archive: EOCD signature not found');
  }

  const totalEntries = view.getUint16(eocdOffset + 10, true);
  if (totalEntries > maxEntries) {
    throw new Error(`ZIP archive has ${totalEntries} entries, exceeding cap (${maxEntries})`);
  }
  let cdOffset = view.getUint32(eocdOffset + 16, true);
  let cumulativeBytes = 0;

  for (let idx = 0; idx < totalEntries; idx++) {
    if (cdOffset + 46 > zipBytes.length || view.getUint32(cdOffset, true) !== 0x02014b50) {
      throw new Error('Corrupt ZIP central directory header');
    }
    const method = view.getUint16(cdOffset + 10, true);
    const compressedSize = view.getUint32(cdOffset + 20, true);
    const uncompressedSize = view.getUint32(cdOffset + 24, true);
    const nameLen = view.getUint16(cdOffset + 28, true);
    const extraLen = view.getUint16(cdOffset + 30, true);
    const commentLen = view.getUint16(cdOffset + 32, true);
    const localHeaderOffset = view.getUint32(cdOffset + 42, true);

    const rawName = decoder.decode(zipBytes.subarray(cdOffset + 46, cdOffset + 46 + nameLen));
    cdOffset += 46 + nameLen + extraLen + commentLen;

    const safeName = sanitizeZipPath(rawName);
    if (!safeName) continue;

    if (
      localHeaderOffset + 30 > zipBytes.length ||
      view.getUint32(localHeaderOffset, true) !== 0x04034b50
    ) {
      throw new Error(`Invalid ZIP local header for ${safeName}`);
    }
    const lfhNameLen = view.getUint16(localHeaderOffset + 26, true);
    const lfhExtraLen = view.getUint16(localHeaderOffset + 28, true);
    const dataStart = localHeaderOffset + 30 + lfhNameLen + lfhExtraLen;
    if (dataStart + compressedSize > zipBytes.length) {
      throw new Error(`Truncated ZIP entry for ${safeName}`);
    }
    const compressed = zipBytes.subarray(dataStart, dataStart + compressedSize);
    const remainingBudget = maxTotalBytes - cumulativeBytes;
    const entryBudget = Math.min(maxEntryBytes, remainingBudget);

    if (uncompressedSize > maxEntryBytes) {
      throw new Error(
        `ZIP entry "${safeName}" declared size (${uncompressedSize}) exceeds limit (${maxEntryBytes})`,
      );
    }
    if (uncompressedSize > remainingBudget) {
      throw new Error(
        `ZIP archive declared size exceeds total decompressed limit (${maxTotalBytes} bytes)`,
      );
    }

    let data: Uint8Array;
    if (method === 0) {
      if (compressed.byteLength > entryBudget) {
        throw new Error(
          `ZIP entry "${safeName}" exceeds maximum decompressed size (${entryBudget} bytes)`,
        );
      }
      data = compressed.slice();
    } else if (method === 8) {
      data = await decompressDeflateBounded(compressed, entryBudget, safeName);
    } else {
      throw new Error(`Unsupported ZIP compression method ${method} for ${safeName}`);
    }

    cumulativeBytes += data.byteLength;
    entries.push({ name: safeName, data });
  }

  return entries;
}

/**
 * Pure-TS zero-dependency STORED (method 0) ZIP archive builder with IEEE 802.3 CRC32.
 * Ideal for `.kmz` containers holding KML + PNG GroundOverlay assets.
 */
export function packZipStored(entries: ZipEntry[]): Uint8Array {
  const encoder = new TextEncoder();
  const prepared = entries.map((e) => {
    const cleanName = sanitizeZipPath(e.name) ?? 'entry.bin';
    const nameBytes = encoder.encode(cleanName);
    return {
      nameBytes,
      data: e.data,
      crc: crc32(e.data),
    };
  });

  let localTotal = 0;
  let cdTotal = 0;
  for (const item of prepared) {
    localTotal += 30 + item.nameBytes.length + item.data.length;
    cdTotal += 46 + item.nameBytes.length;
  }
  const eocdSize = 22;
  const out = new Uint8Array(localTotal + cdTotal + eocdSize);
  const view = new DataView(out.buffer);

  let offset = 0;
  const offsets: number[] = [];

  for (const item of prepared) {
    offsets.push(offset);
    view.setUint32(offset, 0x04034b50, true);
    view.setUint16(offset + 4, 20, true); // version needed
    view.setUint16(offset + 6, 0x0800, true); // UTF-8 filename flag
    view.setUint16(offset + 8, 0, true); // method STORED
    view.setUint16(offset + 10, 0, true); // mod time
    view.setUint16(offset + 12, 0x5421, true); // mod date
    view.setUint32(offset + 14, item.crc, true);
    view.setUint32(offset + 18, item.data.length, true);
    view.setUint32(offset + 22, item.data.length, true);
    view.setUint16(offset + 26, item.nameBytes.length, true);
    view.setUint16(offset + 28, 0, true); // extra len
    out.set(item.nameBytes, offset + 30);
    out.set(item.data, offset + 30 + item.nameBytes.length);
    offset += 30 + item.nameBytes.length + item.data.length;
  }

  const cdStart = offset;
  for (let i = 0; i < prepared.length; i++) {
    const item = prepared[i];
    view.setUint32(offset, 0x02014b50, true);
    view.setUint16(offset + 4, 20, true); // version made by
    view.setUint16(offset + 6, 20, true); // version needed
    view.setUint16(offset + 8, 0x0800, true); // UTF-8
    view.setUint16(offset + 10, 0, true); // STORED
    view.setUint16(offset + 12, 0, true);
    view.setUint16(offset + 14, 0x5421, true);
    view.setUint32(offset + 16, item.crc, true);
    view.setUint32(offset + 20, item.data.length, true);
    view.setUint32(offset + 24, item.data.length, true);
    view.setUint16(offset + 28, item.nameBytes.length, true);
    view.setUint16(offset + 30, 0, true);
    view.setUint16(offset + 32, 0, true);
    view.setUint16(offset + 34, 0, true);
    view.setUint16(offset + 36, 0, true);
    view.setUint32(offset + 38, 0, true);
    view.setUint32(offset + 42, offsets[i], true);
    out.set(item.nameBytes, offset + 46);
    offset += 46 + item.nameBytes.length;
  }

  view.setUint32(offset, 0x06054b50, true);
  view.setUint16(offset + 4, 0, true);
  view.setUint16(offset + 6, 0, true);
  view.setUint16(offset + 8, prepared.length, true);
  view.setUint16(offset + 10, prepared.length, true);
  view.setUint32(offset + 12, cdTotal, true);
  view.setUint32(offset + 16, cdStart, true);
  view.setUint16(offset + 20, 0, true);

  return out;
}
