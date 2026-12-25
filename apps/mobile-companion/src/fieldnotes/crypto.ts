/**
 * FieldNotes v2.0 Cryptography & Canonical Event Envelopes
 *
 * Byte-for-byte interoperable with `terrazim/fieldnotes/security.py`:
 * - Canonical JSON (`sort_keys=True`, compact UTF-8)
 * - BLAKE3 256-bit `event_id` (64 lowercase hex chars)
 * - RFC 8032 Ed25519 signing & strict verification (WebCrypto `Ed25519` primary,
 *   pure-TS RFC 8032 BigInt fallback for older WebViews)
 * - Per-device persistent Ed25519 identity with human-readable fingerprint
 */

export interface FieldNotesKeypair {
  seedHex: string;
  publicKeyHex: string;
  fingerprint: string;
}

export interface VerifyEventResult {
  ok: boolean;
  reason: string;
  eventId?: string;
}

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

const DEVICE_KEY_STORAGE_KEY = 'nosignal.fieldnotes.device_key.v2';

// ASN.1 DER prefixes for Ed25519 keys (RFC 8410)
const ED25519_PKCS8_PREFIX = new Uint8Array([
  0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20,
]);
const ED25519_SPKI_PREFIX = new Uint8Array([
  0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
]);

const UNSIGNED_EXCLUDED_KEYS = new Set([
  'event_id',
  'signature',
  'clock_skewed',
  'ingested_at',
]);

// ---------------------------------------------------------------------------
// Hex & Byte Helpers
// ---------------------------------------------------------------------------

export function bytesToHex(bytes: Uint8Array): string {
  let out = '';
  for (let i = 0; i < bytes.length; i += 1) {
    out += bytes[i].toString(16).padStart(2, '0');
  }
  return out;
}

export function hexToBytesStrict(hex: string, expectedLen?: number): Uint8Array | null {
  if (typeof hex !== 'string') return null;
  const clean = hex.trim().toLowerCase();
  if (clean.length === 0 || clean.length % 2 !== 0) return null;
  if (!/^[0-9a-f]+$/.test(clean)) return null;
  if (expectedLen !== undefined && clean.length !== expectedLen * 2) return null;
  const out = new Uint8Array(clean.length / 2);
  for (let i = 0; i < out.length; i += 1) {
    out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

function concatBytes(...chunks: Uint8Array[]): Uint8Array {
  const total = chunks.reduce((acc, c) => acc + c.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const c of chunks) {
    out.set(c, offset);
    offset += c.length;
  }
  return out;
}

function randomBytes(len: number): Uint8Array {
  const buf = new Uint8Array(len);
  const cryptoObj = globalThis.crypto;
  if (!cryptoObj || typeof cryptoObj.getRandomValues !== 'function') {
    throw new Error('Secure random generator unavailable (crypto.getRandomValues missing).');
  }
  cryptoObj.getRandomValues(buf);
  return buf;
}

function base64UrlToBytes(b64u: string): Uint8Array {
  const padded = b64u.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((b64u.length + 3) % 4);
  if (typeof atob === 'function') {
    const bin = atob(padded);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
    return out;
  }
  // Node fallback when atob is absent
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  const clean = padded.replace(/=+$/, '');
  const bytes: number[] = [];
  let acc = 0;
  let bits = 0;
  for (let i = 0; i < clean.length; i += 1) {
    const idx = alphabet.indexOf(clean[i]);
    if (idx < 0) continue;
    acc = (acc << 6) | idx;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      bytes.push((acc >>> bits) & 0xff);
    }
  }
  return new Uint8Array(bytes);
}

// ---------------------------------------------------------------------------
// Canonical JSON (matches `terrazim/fieldnotes/security.py::canonical_json`)
// ---------------------------------------------------------------------------

export function canonicalizeValue(val: unknown): unknown {
  if (val === null || typeof val !== 'object') return val;
  if (Array.isArray(val)) return val.map(canonicalizeValue);
  const rec = val as Record<string, unknown>;
  const sorted: Record<string, unknown> = {};
  for (const key of Object.keys(rec).sort()) {
    const v = rec[key];
    if (v !== undefined) {
      sorted[key] = canonicalizeValue(v);
    }
  }
  return sorted;
}

export function canonicalJsonString(obj: unknown): string {
  return JSON.stringify(canonicalizeValue(obj));
}

export function canonicalJsonBytes(obj: unknown): Uint8Array {
  return new TextEncoder().encode(canonicalJsonString(obj));
}

export function unsignedEventBody(event: Record<string, unknown>): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(event)) {
    if (!UNSIGNED_EXCLUDED_KEYS.has(k) && v !== undefined) {
      body[k] = v;
    }
  }
  return body;
}

// ---------------------------------------------------------------------------
// Pure-TS BLAKE3 (256-bit default mode, zero dependencies)
// ---------------------------------------------------------------------------

const BLAKE3_IV = new Uint32Array([
  0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
  0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
]);

const BLAKE3_MSG_PERM = [2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8];
const BLAKE3_CHUNK_START = 1;
const BLAKE3_CHUNK_END = 2;
const BLAKE3_PARENT = 4;
const BLAKE3_ROOT = 8;

function rotr32(x: number, n: number): number {
  return ((x >>> n) | (x << (32 - n))) >>> 0;
}

function blake3G(
  s: Uint32Array,
  a: number,
  b: number,
  c: number,
  d: number,
  mx: number,
  my: number,
): void {
  s[a] = (s[a] + s[b] + mx) >>> 0;
  s[d] = rotr32(s[d] ^ s[a], 16);
  s[c] = (s[c] + s[d]) >>> 0;
  s[b] = rotr32(s[b] ^ s[c], 12);
  s[a] = (s[a] + s[b] + my) >>> 0;
  s[d] = rotr32(s[d] ^ s[a], 8);
  s[c] = (s[c] + s[d]) >>> 0;
  s[b] = rotr32(s[b] ^ s[c], 7);
}

function blake3Round(s: Uint32Array, m: Uint32Array): void {
  blake3G(s, 0, 4, 8, 12, m[0], m[1]);
  blake3G(s, 1, 5, 9, 13, m[2], m[3]);
  blake3G(s, 2, 6, 10, 14, m[4], m[5]);
  blake3G(s, 3, 7, 11, 15, m[6], m[7]);
  blake3G(s, 0, 5, 10, 15, m[8], m[9]);
  blake3G(s, 1, 6, 11, 12, m[10], m[11]);
  blake3G(s, 2, 7, 8, 13, m[12], m[13]);
  blake3G(s, 3, 4, 9, 14, m[14], m[15]);
}

function blake3Compress(
  cv: Uint32Array,
  blockWords: Uint32Array,
  counter: number,
  blockLen: number,
  flags: number,
): Uint32Array {
  const s = new Uint32Array(16);
  s.set(cv.subarray(0, 8), 0);
  s[8] = BLAKE3_IV[0];
  s[9] = BLAKE3_IV[1];
  s[10] = BLAKE3_IV[2];
  s[11] = BLAKE3_IV[3];
  s[12] = counter >>> 0;
  s[13] = Math.floor(counter / 0x100000000) >>> 0;
  s[14] = blockLen >>> 0;
  s[15] = flags >>> 0;

  let m = new Uint32Array(blockWords);
  for (let r = 0; r < 7; r += 1) {
    blake3Round(s, m);
    if (r < 6) {
      const next = new Uint32Array(16);
      for (let i = 0; i < 16; i += 1) {
        next[i] = m[BLAKE3_MSG_PERM[i]];
      }
      m = next;
    }
  }
  for (let i = 0; i < 8; i += 1) {
    s[i] = (s[i] ^ s[i + 8]) >>> 0;
    s[i + 8] = (s[i + 8] ^ cv[i]) >>> 0;
  }
  return s;
}

function bytesToWordsLE(bytes: Uint8Array, offset: number, len: number): Uint32Array {
  const words = new Uint32Array(16);
  for (let i = 0; i < len; i += 1) {
    words[i >>> 2] |= bytes[offset + i] << ((i & 3) * 8);
  }
  return words;
}

function wordsToBytesLE(words: Uint32Array, wordCount = 8): Uint8Array {
  const out = new Uint8Array(wordCount * 4);
  for (let i = 0; i < wordCount; i += 1) {
    const w = words[i];
    out[i * 4] = w & 0xff;
    out[i * 4 + 1] = (w >>> 8) & 0xff;
    out[i * 4 + 2] = (w >>> 16) & 0xff;
    out[i * 4 + 3] = (w >>> 24) & 0xff;
  }
  return out;
}

interface Blake3Output {
  cv: Uint32Array;
  blockWords: Uint32Array;
  counter: number;
  blockLen: number;
  flags: number;
}

function blake3ChunkOutput(data: Uint8Array, chunkStart: number, chunkLen: number, chunkCounter: number): Blake3Output {
  let cv: Uint32Array = new Uint32Array(BLAKE3_IV);
  if (chunkLen === 0) {
    return {
      cv,
      blockWords: new Uint32Array(16),
      counter: chunkCounter,
      blockLen: 0,
      flags: BLAKE3_CHUNK_START | BLAKE3_CHUNK_END,
    };
  }
  let pos = 0;
  let blocksCompressed = 0;
  while (chunkLen - pos > 64) {
    const words = bytesToWordsLE(data, chunkStart + pos, 64);
    const flags = blocksCompressed === 0 ? BLAKE3_CHUNK_START : 0;
    cv = blake3Compress(cv, words, chunkCounter, 64, flags).subarray(0, 8);
    pos += 64;
    blocksCompressed += 1;
  }
  const rem = chunkLen - pos;
  const lastWords = bytesToWordsLE(data, chunkStart + pos, rem);
  const lastFlags = (blocksCompressed === 0 ? BLAKE3_CHUNK_START : 0) | BLAKE3_CHUNK_END;
  return {
    cv,
    blockWords: lastWords,
    counter: chunkCounter,
    blockLen: rem,
    flags: lastFlags,
  };
}

function blake3ParentOutput(leftCv: Uint32Array, rightCv: Uint32Array): Blake3Output {
  const blockWords = new Uint32Array(16);
  blockWords.set(leftCv.subarray(0, 8), 0);
  blockWords.set(rightCv.subarray(0, 8), 8);
  return {
    cv: new Uint32Array(BLAKE3_IV),
    blockWords,
    counter: 0,
    blockLen: 64,
    flags: BLAKE3_PARENT,
  };
}

function blake3ChainingValue(out: Blake3Output): Uint32Array {
  return blake3Compress(out.cv, out.blockWords, out.counter, out.blockLen, out.flags).subarray(0, 8);
}

export function blake3Bytes(data: Uint8Array): Uint8Array {
  const cvStack: Uint32Array[] = [];
  const totalLen = data.length;
  let offset = 0;
  let chunkCounter = 0;

  if (totalLen === 0) {
    const out = blake3ChunkOutput(data, 0, 0, 0);
    const words = blake3Compress(out.cv, out.blockWords, out.counter, out.blockLen, out.flags | BLAKE3_ROOT);
    return wordsToBytesLE(words, 8);
  }

  let currentOutput: Blake3Output | null = null;
  while (offset < totalLen) {
    const chunkLen = Math.min(1024, totalLen - offset);
    const isLastChunk = offset + chunkLen === totalLen;
    const out = blake3ChunkOutput(data, offset, chunkLen, chunkCounter);
    offset += chunkLen;
    if (isLastChunk) {
      currentOutput = out;
      break;
    }
    let newCv = blake3ChainingValue(out);
    let totalChunks = chunkCounter + 1;
    while ((totalChunks & 1) === 0) {
      const left = cvStack.pop()!;
      newCv = blake3ChainingValue(blake3ParentOutput(left, newCv));
      totalChunks >>>= 1;
    }
    cvStack.push(newCv);
    chunkCounter += 1;
  }

  let rootOut = currentOutput!;
  while (cvStack.length > 0) {
    const left = cvStack.pop()!;
    const right = blake3ChainingValue(rootOut);
    rootOut = blake3ParentOutput(left, right);
  }
  const words = blake3Compress(
    rootOut.cv,
    rootOut.blockWords,
    rootOut.counter,
    rootOut.blockLen,
    rootOut.flags | BLAKE3_ROOT,
  );
  return wordsToBytesLE(words, 8);
}

export function blake3Hex(data: Uint8Array): string {
  return bytesToHex(blake3Bytes(data));
}

// ---------------------------------------------------------------------------
// Pure-TS RFC 8032 Ed25519 Fallback (used if WebCrypto Ed25519 unavailable)
// ---------------------------------------------------------------------------

const ED_P = (1n << 255n) - 19n;
const ED_L = (1n << 252n) + 27742317777372353535851937790883648493n;

function mod(a: bigint, m: bigint): bigint {
  const r = a % m;
  return r >= 0n ? r : r + m;
}

function modPow(base: bigint, exp: bigint, m: bigint): bigint {
  let result = 1n;
  let b = mod(base, m);
  let e = exp;
  while (e > 0n) {
    if (e & 1n) result = (result * b) % m;
    b = (b * b) % m;
    e >>= 1n;
  }
  return result;
}

function modPInv(x: bigint): bigint {
  return modPow(x, ED_P - 2n, ED_P);
}

const ED_D = mod(-121665n * modPInv(121666n), ED_P);
const ED_SQRT_M1 = modPow(2n, (ED_P - 1n) / 4n, ED_P);

type EdPoint = [bigint, bigint, bigint, bigint];

function recoverX(y: bigint, sign: bigint): bigint | null {
  if (y >= ED_P) return null;
  const y2 = (y * y) % ED_P;
  const x2 = mod((y2 - 1n) * modPInv(mod(ED_D * y2 + 1n, ED_P)), ED_P);
  if (x2 === 0n) return sign === 0n ? 0n : null;
  let x = modPow(x2, (ED_P + 3n) / 8n, ED_P);
  if (mod(x * x - x2, ED_P) !== 0n) {
    x = (x * ED_SQRT_M1) % ED_P;
  }
  if (mod(x * x - x2, ED_P) !== 0n) return null;
  if ((x & 1n) !== sign) x = ED_P - x;
  return x;
}

const ED_BY = (4n * modPInv(5n)) % ED_P;
const ED_BX = recoverX(ED_BY, 0n)!;
const ED_BASE: EdPoint = [ED_BX, ED_BY, 1n, (ED_BX * ED_BY) % ED_P];
const ED_NEUTRAL: EdPoint = [0n, 1n, 1n, 0n];

function pointAdd(p: EdPoint, q: EdPoint): EdPoint {
  const [x1, y1, z1, t1] = p;
  const [x2, y2, z2, t2] = q;
  const a = mod((y1 - x1) * (y2 - x2), ED_P);
  const b = mod((y1 + x1) * (y2 + x2), ED_P);
  const c = mod(2n * t1 * t2 * ED_D, ED_P);
  const d = mod(2n * z1 * z2, ED_P);
  const e = mod(b - a, ED_P);
  const f = mod(d - c, ED_P);
  const g = mod(d + c, ED_P);
  const h = mod(b + a, ED_P);
  return [(e * f) % ED_P, (g * h) % ED_P, (f * g) % ED_P, (e * h) % ED_P];
}

function pointEqual(p: EdPoint, q: EdPoint): boolean {
  return (
    mod(p[0] * q[2] - q[0] * p[2], ED_P) === 0n &&
    mod(p[1] * q[2] - q[1] * p[2], ED_P) === 0n
  );
}

function pointMul(s: bigint, p: EdPoint): EdPoint {
  let r0: EdPoint = ED_NEUTRAL;
  let r1: EdPoint = p;
  for (let i = 255; i >= 0; i -= 1) {
    const bit = (s >> BigInt(i)) & 1n;
    if (bit === 1n) {
      r0 = pointAdd(r0, r1);
      r1 = pointAdd(r1, r1);
    } else {
      r1 = pointAdd(r0, r1);
      r0 = pointAdd(r0, r0);
    }
  }
  return r0;
}

function isSmallOrderPoint(p: EdPoint): boolean {
  const p2 = pointAdd(p, p);
  const p4 = pointAdd(p2, p2);
  const p8 = pointAdd(p4, p4);
  return pointEqual(p8, ED_NEUTRAL);
}

function bytesToBigIntLE(bytes: Uint8Array): bigint {
  let val = 0n;
  for (let i = bytes.length - 1; i >= 0; i -= 1) {
    val = (val << 8n) | BigInt(bytes[i]);
  }
  return val;
}

function bigIntToBytesLE(val: bigint, len: number): Uint8Array {
  const out = new Uint8Array(len);
  let v = val;
  for (let i = 0; i < len; i += 1) {
    out[i] = Number(v & 0xffn);
    v >>= 8n;
  }
  return out;
}

function pointCompress(p: EdPoint): Uint8Array {
  const zinv = modPInv(p[2]);
  const x = (p[0] * zinv) % ED_P;
  const y = (p[1] * zinv) % ED_P;
  return bigIntToBytesLE(y | ((x & 1n) << 255n), 32);
}

function pointDecompress(bytes: Uint8Array): EdPoint | null {
  if (bytes.length !== 32) return null;
  let y = bytesToBigIntLE(bytes);
  const sign = y >> 255n;
  y &= (1n << 255n) - 1n;
  const x = recoverX(y, sign);
  if (x === null) return null;
  return [x, y, 1n, (x * y) % ED_P];
}

async function sha512(data: Uint8Array): Promise<Uint8Array> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) {
    throw new Error('SHA-512 requires WebCrypto subtle.digest.');
  }
  const digest = await subtle.digest('SHA-512', data as BufferSource);
  return new Uint8Array(digest);
}

async function secretExpand(seed: Uint8Array): Promise<{ a: bigint; prefix: Uint8Array }> {
  const h = new Uint8Array(await sha512(seed));
  h[0] &= 248;
  h[31] &= 127;
  h[31] |= 64;
  return {
    a: bytesToBigIntLE(h.subarray(0, 32)),
    prefix: h.subarray(32, 64),
  };
}

export async function ed25519FallbackPublicKey(seed: Uint8Array): Promise<Uint8Array> {
  if (seed.length !== 32) throw new Error('Ed25519 seed must be 32 bytes.');
  const { a } = await secretExpand(seed);
  return pointCompress(pointMul(a, ED_BASE));
}

export async function ed25519FallbackSign(seed: Uint8Array, message: Uint8Array): Promise<Uint8Array> {
  if (seed.length !== 32) throw new Error('Ed25519 seed must be 32 bytes.');
  const { a, prefix } = await secretExpand(seed);
  const pk = pointCompress(pointMul(a, ED_BASE));
  const r = mod(bytesToBigIntLE(await sha512(concatBytes(prefix, message))), ED_L);
  const rBytes = pointCompress(pointMul(r, ED_BASE));
  const k = mod(bytesToBigIntLE(await sha512(concatBytes(rBytes, pk, message))), ED_L);
  const s = mod(r + k * a, ED_L);
  return concatBytes(rBytes, bigIntToBytesLE(s, 32));
}

export async function ed25519FallbackVerify(
  publicKey: Uint8Array,
  message: Uint8Array,
  signature: Uint8Array,
): Promise<boolean> {
  if (publicKey.length !== 32 || signature.length !== 64) return false;
  const aPt = pointDecompress(publicKey);
  if (!aPt || isSmallOrderPoint(aPt)) return false;
  const rBytes = signature.subarray(0, 32);
  const rPt = pointDecompress(rBytes);
  if (!rPt || isSmallOrderPoint(rPt)) return false;
  const s = bytesToBigIntLE(signature.subarray(32, 64));
  if (s >= ED_L) return false;
  const k = mod(bytesToBigIntLE(await sha512(concatBytes(rBytes, publicKey, message))), ED_L);
  const lhs = pointMul(s, ED_BASE);
  const rhs = pointAdd(rPt, pointMul(k, aPt));
  return pointEqual(lhs, rhs);
}

// ---------------------------------------------------------------------------
// Primary WebCrypto Ed25519 + Automatic Fallback
// ---------------------------------------------------------------------------

async function derivePublicKeyFromSeed(seed: Uint8Array): Promise<Uint8Array> {
  const subtle = globalThis.crypto?.subtle;
  if (subtle) {
    try {
      const pkcs8 = concatBytes(ED25519_PKCS8_PREFIX, seed);
      const privKey = await subtle.importKey('pkcs8', pkcs8 as BufferSource, { name: 'Ed25519' }, true, ['sign']);
      const jwk = await subtle.exportKey('jwk', privKey);
      if (typeof jwk.x === 'string' && jwk.x.length > 0) {
        const raw = base64UrlToBytes(jwk.x);
        if (raw.length === 32) return raw;
      }
    } catch {
      // Fall through to pure-TS RFC 8032 derivation
    }
  }
  return ed25519FallbackPublicKey(seed);
}

export async function ed25519SignBytes(seed: Uint8Array, message: Uint8Array): Promise<Uint8Array> {
  if (seed.length !== 32) throw new Error('Ed25519 seed must be 32 bytes.');
  const subtle = globalThis.crypto?.subtle;
  if (subtle) {
    try {
      const pkcs8 = concatBytes(ED25519_PKCS8_PREFIX, seed);
      const privKey = await subtle.importKey('pkcs8', pkcs8 as BufferSource, { name: 'Ed25519' }, false, ['sign']);
      const sig = await subtle.sign({ name: 'Ed25519' }, privKey, message as BufferSource);
      return new Uint8Array(sig);
    } catch {
      // Fall through to pure-TS RFC 8032 signing
    }
  }
  return ed25519FallbackSign(seed, message);
}

export async function ed25519VerifyBytes(
  publicKey: Uint8Array,
  message: Uint8Array,
  signature: Uint8Array,
): Promise<boolean> {
  if (publicKey.length !== 32 || signature.length !== 64) return false;
  // Enforce canonical encoding & reject small-order torsion points (matching security.py)
  const aPt = pointDecompress(publicKey);
  if (!aPt || isSmallOrderPoint(aPt)) return false;
  const rPt = pointDecompress(signature.subarray(0, 32));
  if (!rPt || isSmallOrderPoint(rPt)) return false;
  const s = bytesToBigIntLE(signature.subarray(32, 64));
  if (s >= ED_L) return false;

  const subtle = globalThis.crypto?.subtle;
  if (subtle) {
    try {
      const spki = concatBytes(ED25519_SPKI_PREFIX, publicKey);
      const pubKey = await subtle.importKey('spki', spki as BufferSource, { name: 'Ed25519' }, false, ['verify']);
      return await subtle.verify(
        { name: 'Ed25519' },
        pubKey,
        signature as BufferSource,
        message as BufferSource,
      );
    } catch {
      // Fall through to pure-TS RFC 8032 verification
    }
  }
  return ed25519FallbackVerify(publicKey, message, signature);
}

// ---------------------------------------------------------------------------
// Keypair Lifecycle & Fingerprint
// ---------------------------------------------------------------------------

export function formatPubkeyFingerprint(publicKeyHex: string): string {
  const clean = publicKeyHex.trim().toLowerCase();
  if (clean.length < 16) return clean.toUpperCase();
  const fp = blake3Hex(new TextEncoder().encode(clean)).slice(0, 16).toUpperCase();
  return `${fp.slice(0, 4)}-${fp.slice(4, 8)}-${fp.slice(8, 12)}-${fp.slice(12, 16)}`;
}

export async function createKeypairFromSeed(seed: Uint8Array): Promise<FieldNotesKeypair> {
  if (seed.length !== 32) {
    throw new Error('Ed25519 seed must be exactly 32 bytes.');
  }
  const pub = await derivePublicKeyFromSeed(seed);
  const publicKeyHex = bytesToHex(pub);
  return {
    seedHex: bytesToHex(seed),
    publicKeyHex,
    fingerprint: formatPubkeyFingerprint(publicKeyHex),
  };
}

export async function generateKeypair(): Promise<FieldNotesKeypair> {
  return createKeypairFromSeed(randomBytes(32));
}

function getDefaultStorage(): StorageLike | null {
  try {
    if (typeof globalThis.localStorage !== 'undefined' && globalThis.localStorage !== null) {
      return globalThis.localStorage;
    }
  } catch {
    // Restricted storage environment
  }
  return null;
}

export async function loadOrCreateDeviceKeypair(
  storage: StorageLike | null = getDefaultStorage(),
  storageKey = DEVICE_KEY_STORAGE_KEY,
): Promise<FieldNotesKeypair> {
  if (storage) {
    try {
      const raw = storage.getItem(storageKey);
      if (raw) {
        const parsed = JSON.parse(raw) as { seedHex?: string };
        if (typeof parsed.seedHex === 'string') {
          const seedBytes = hexToBytesStrict(parsed.seedHex, 32);
          if (seedBytes) {
            return await createKeypairFromSeed(seedBytes);
          }
        }
      }
    } catch {
      // Regenerate below if corrupt
    }
  }
  const kp = await generateKeypair();
  if (storage) {
    try {
      storage.setItem(
        storageKey,
        JSON.stringify({
          schema: 'nosignal.fieldnotes.device-key.v2',
          seedHex: kp.seedHex,
          publicKeyHex: kp.publicKeyHex,
          createdAt: Math.floor(Date.now() / 1000),
        }),
      );
    } catch {
      // Ignore storage quota errors
    }
  }
  return kp;
}

// ---------------------------------------------------------------------------
// Canonical Event Signing & Verification (FieldNotes v2.0)
// ---------------------------------------------------------------------------

export function computeEventId(event: Record<string, unknown>): string {
  return blake3Hex(canonicalJsonBytes(unsignedEventBody(event)));
}

export async function signFieldNoteEvent<T extends Record<string, unknown>>(
  event: T,
  keypair: FieldNotesKeypair,
): Promise<T & { author_pubkey: string; signature_alg: 'ed25519'; event_id: string; signature: string }> {
  const seedBytes = hexToBytesStrict(keypair.seedHex, 32);
  if (!seedBytes) {
    throw new Error('Invalid keypair seedHex.');
  }
  const staged: Record<string, unknown> = {
    ...event,
    author_pubkey: keypair.publicKeyHex,
    signature_alg: 'ed25519',
  };
  const unsignedBytes = canonicalJsonBytes(unsignedEventBody(staged));
  const eventId = blake3Hex(unsignedBytes);
  const sigBytes = await ed25519SignBytes(seedBytes, unsignedBytes);
  return {
    ...(staged as T),
    author_pubkey: keypair.publicKeyHex,
    signature_alg: 'ed25519',
    event_id: eventId,
    signature: bytesToHex(sigBytes),
  };
}

export async function verifyFieldNoteEvent(event: unknown): Promise<VerifyEventResult> {
  if (!event || typeof event !== 'object' || Array.isArray(event)) {
    return { ok: false, reason: 'invalid_event_object' };
  }
  const rec = event as Record<string, unknown>;
  const alg = rec.signature_alg ?? 'ed25519';
  if (alg !== 'ed25519') {
    return { ok: false, reason: `unsupported_signature_alg:${String(alg)}` };
  }
  const pubHex = typeof rec.author_pubkey === 'string' ? rec.author_pubkey : '';
  const sigHex = typeof rec.signature === 'string' ? rec.signature : '';
  const eventId = typeof rec.event_id === 'string' ? rec.event_id : '';

  const pubBytes = hexToBytesStrict(pubHex, 32);
  if (!pubBytes) return { ok: false, reason: 'invalid_author_pubkey' };
  const sigBytes = hexToBytesStrict(sigHex, 64);
  if (!sigBytes) return { ok: false, reason: 'invalid_signature_encoding' };
  if (!hexToBytesStrict(eventId, 32)) return { ok: false, reason: 'invalid_event_id' };

  const unsignedBytes = canonicalJsonBytes(unsignedEventBody(rec));
  const expectedId = blake3Hex(unsignedBytes);
  if (expectedId !== eventId.toLowerCase()) {
    return { ok: false, reason: 'event_id_mismatch' };
  }
  const valid = await ed25519VerifyBytes(pubBytes, unsignedBytes, sigBytes);
  if (!valid) {
    return { ok: false, reason: 'invalid_signature' };
  }
  return { ok: true, reason: 'ok', eventId: expectedId };
}
