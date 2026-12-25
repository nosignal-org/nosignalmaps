import test from 'node:test';
import assert from 'node:assert/strict';
import { deflateRawSync } from 'node:zlib';

import { crc32, packZipStored, unpackZipEntries } from '../src/tools/zip_lite.ts';

function buildDeflateZip(
  name: string,
  payload: Uint8Array,
  spoofUncompressedSize?: number,
): Uint8Array {
  const nameBytes = new TextEncoder().encode(name);
  const compressed = new Uint8Array(deflateRawSync(payload));
  const crc = crc32(payload);
  const declaredUncompressed = spoofUncompressedSize ?? payload.byteLength;

  const localSize = 30 + nameBytes.length + compressed.length;
  const cdSize = 46 + nameBytes.length;
  const out = new Uint8Array(localSize + cdSize + 22);
  const view = new DataView(out.buffer);

  // Local file header
  view.setUint32(0, 0x04034b50, true);
  view.setUint16(4, 20, true);
  view.setUint16(6, 0x0800, true);
  view.setUint16(8, 8, true); // DEFLATE
  view.setUint32(14, crc, true);
  view.setUint32(18, compressed.length, true);
  view.setUint32(22, declaredUncompressed, true);
  view.setUint16(26, nameBytes.length, true);
  out.set(nameBytes, 30);
  out.set(compressed, 30 + nameBytes.length);

  // Central directory header
  const cdStart = localSize;
  view.setUint32(cdStart, 0x02014b50, true);
  view.setUint16(cdStart + 4, 20, true);
  view.setUint16(cdStart + 6, 20, true);
  view.setUint16(cdStart + 8, 0x0800, true);
  view.setUint16(cdStart + 10, 8, true); // DEFLATE
  view.setUint32(cdStart + 16, crc, true);
  view.setUint32(cdStart + 20, compressed.length, true);
  view.setUint32(cdStart + 24, declaredUncompressed, true);
  view.setUint16(cdStart + 28, nameBytes.length, true);
  view.setUint32(cdStart + 42, 0, true);
  out.set(nameBytes, cdStart + 46);

  // EOCD
  const eocd = cdStart + cdSize;
  view.setUint32(eocd, 0x06054b50, true);
  view.setUint16(eocd + 8, 1, true);
  view.setUint16(eocd + 10, 1, true);
  view.setUint32(eocd + 12, cdSize, true);
  view.setUint32(eocd + 16, cdStart, true);

  return out;
}

test('unpackZipEntries extracts valid DEFLATE entry cleanly', async () => {
  const payload = new TextEncoder().encode('<kml><Document><name>Safe</name></Document></kml>');
  const archive = buildDeflateZip('doc.kml', payload);
  const entries = await unpackZipEntries(archive);
  assert.equal(entries.length, 1);
  assert.equal(entries[0].name, 'doc.kml');
  assert.deepEqual(entries[0].data, payload);
});

test('unpackZipEntries rejects DEFLATE zip bomb even with spoofed header size', async () => {
  const bombPayload = new Uint8Array(2 * 1024 * 1024); // 2 MiB zeros -> tiny DEFLATE payload
  const archive = buildDeflateZip('doc.kml', bombPayload, 16);
  await assert.rejects(
    () => unpackZipEntries(archive, { maxEntryBytes: 64 * 1024, maxTotalBytes: 128 * 1024 }),
    /exceeds maximum decompressed size/i,
  );
});

test('unpackZipEntries enforces maxEntries cap', async () => {
  const stored = packZipStored([
    { name: 'a.kml', data: new Uint8Array([1]) },
    { name: 'b.kml', data: new Uint8Array([2]) },
    { name: 'c.kml', data: new Uint8Array([3]) },
  ]);
  await assert.rejects(
    () => unpackZipEntries(stored, { maxEntries: 2 }),
    /exceeding cap/i,
  );
});
