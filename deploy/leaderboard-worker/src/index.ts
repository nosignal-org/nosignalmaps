/**
 * NoSignalMesh Seeder Leaderboard Cloudflare Worker Blueprint.
 *
 * Pure erasable TypeScript targeting Node 22 `--experimental-strip-types` and Cloudflare Workers.
 * Implements:
 * - Ed25519 verification of 140-byte `NSR1` downloader-signed 16 KiB BAO milestone receipts
 * - BLAKE3-256 `nosignal-lid-v1:` callsign & LID binding
 * - Self-seeding rejection, hourly epoch dedup, and 1x per-pack caps
 * - Daily-salted HMAC-SHA256 ASN diversity with zero raw IP persistence
 * - `/nosignalmesh/bao-range/1` spot-check rarity multipliers
 * - Cryptographic `nosignal-claim-v1:` handle claiming with zero shipping PII
 */

export const RECEIPT_MAGIC = "NSR1";
export const RECEIPT_FRAME_BYTES = 140;
export const RECEIPT_SIGNED_PREFIX_BYTES = 76;
export const BAO_CHUNK_GROUP_BYTES = 16384;
export const LID_DOMAIN_PREFIX = "nosignal-lid-v1:";
export const CLAIM_DOMAIN_PREFIX = "nosignal-claim-v1:";
export const DEFAULT_PACK_SIZE_BYTES = 64 * 1024 * 1024;
export const DEFAULT_CHALLENGE_TTL_S = 600;
export const DEFAULT_MAX_BATCH = 256;

const UTF8_ENCODER = new TextEncoder();

// ---------------------------------------------------------------------------
// Pure-TS BLAKE3-256 (spec-exact single/multi-chunk Merkle compression)
// ---------------------------------------------------------------------------

const B3_OUT_LEN = 32;
const B3_BLOCK_LEN = 64;
const B3_CHUNK_LEN = 1024;
const B3_CHUNK_START = 1 << 0;
const B3_CHUNK_END = 1 << 1;
const B3_PARENT = 1 << 2;
const B3_ROOT = 1 << 3;

const B3_IV = new Uint32Array([
  0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
  0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
]);

const B3_MSG_PERM = [2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8];

const CALLSIGN_ADJECTIVES = [
  "Ridge", "Alpine", "Granite", "Timber", "Canyon", "Summit", "Beacon", "Valley",
  "Harbor", "Sierra", "Basalt", "Glacier", "Cedar", "Prairie", "Horizon", "Meadow",
];

const CALLSIGN_NOUNS = [
  "Relay", "Beacon", "Trail", "Signal", "Anchor", "Pass", "Cairn", "Lookout",
  "Spire", "Bridge", "Compass", "Outpost", "Channel", "Crest", "Range", "Station",
];

function rotr32(x: number, n: number): number {
  return ((x >>> n) | (x << (32 - n))) >>> 0;
}

function b3G(
  state: Uint32Array,
  a: number,
  b: number,
  c: number,
  d: number,
  mx: number,
  my: number,
): void {
  state[a] = (state[a] + state[b] + mx) >>> 0;
  state[d] = rotr32(state[d] ^ state[a], 16);
  state[c] = (state[c] + state[d]) >>> 0;
  state[b] = rotr32(state[b] ^ state[c], 12);
  state[a] = (state[a] + state[b] + my) >>> 0;
  state[d] = rotr32(state[d] ^ state[a], 8);
  state[c] = (state[c] + state[d]) >>> 0;
  state[b] = rotr32(state[b] ^ state[c], 7);
}

function b3Compress(
  cv: Uint32Array,
  blockWords: Uint32Array,
  counter: bigint,
  blockLen: number,
  flags: number,
): Uint32Array {
  const state = new Uint32Array(16);
  for (let i = 0; i < 8; i++) {
    state[i] = cv[i];
    state[8 + i] = B3_IV[i];
  }
  state[12] = Number(counter & 0xffffffffn) >>> 0;
  state[13] = Number((counter >> 32n) & 0xffffffffn) >>> 0;
  state[14] = blockLen >>> 0;
  state[15] = flags >>> 0;

  let m = new Uint32Array(blockWords);
  for (let r = 0; r < 7; r++) {
    b3G(state, 0, 4, 8, 12, m[0], m[1]);
    b3G(state, 1, 5, 9, 13, m[2], m[3]);
    b3G(state, 2, 6, 10, 14, m[4], m[5]);
    b3G(state, 3, 7, 11, 15, m[6], m[7]);
    b3G(state, 0, 5, 10, 15, m[8], m[9]);
    b3G(state, 1, 6, 11, 12, m[10], m[11]);
    b3G(state, 2, 7, 8, 13, m[12], m[13]);
    b3G(state, 3, 4, 9, 14, m[14], m[15]);
    if (r < 6) {
      const next = new Uint32Array(16);
      for (let i = 0; i < 16; i++) {
        next[i] = m[B3_MSG_PERM[i]];
      }
      m = next;
    }
  }
  for (let i = 0; i < 8; i++) {
    state[i] = (state[i] ^ state[i + 8]) >>> 0;
    state[i + 8] = (state[i + 8] ^ cv[i]) >>> 0;
  }
  return state;
}

function wordsFromLeBytes(bytes: Uint8Array): Uint32Array {
  const padded = new Uint8Array(B3_BLOCK_LEN);
  padded.set(bytes.subarray(0, Math.min(bytes.length, B3_BLOCK_LEN)));
  const view = new DataView(padded.buffer);
  const words = new Uint32Array(16);
  for (let i = 0; i < 16; i++) {
    words[i] = view.getUint32(i * 4, true);
  }
  return words;
}

interface B3Output {
  inputCv: Uint32Array;
  blockWords: Uint32Array;
  counter: bigint;
  blockLen: number;
  flags: number;
}

function b3OutputChainingValue(out: B3Output): Uint32Array {
  return b3Compress(out.inputCv, out.blockWords, out.counter, out.blockLen, out.flags).slice(0, 8);
}

function b3OutputRootBytes(out: B3Output): Uint8Array {
  const words = b3Compress(
    out.inputCv,
    out.blockWords,
    out.counter,
    out.blockLen,
    out.flags | B3_ROOT,
  );
  const digest = new Uint8Array(B3_OUT_LEN);
  const view = new DataView(digest.buffer);
  for (let i = 0; i < 8; i++) {
    view.setUint32(i * 4, words[i], true);
  }
  return digest;
}

function b3ParentOutput(leftCv: Uint32Array, rightCv: Uint32Array): B3Output {
  const blockWords = new Uint32Array(16);
  blockWords.set(leftCv.subarray(0, 8), 0);
  blockWords.set(rightCv.subarray(0, 8), 8);
  return {
    inputCv: B3_IV,
    blockWords,
    counter: 0n,
    blockLen: B3_BLOCK_LEN,
    flags: B3_PARENT,
  };
}

export function blake3Hash(input: Uint8Array): Uint8Array {
  const cvStack: Uint32Array[] = [];
  let chunkCounter = 0n;
  let cv = new Uint32Array(B3_IV);
  const block = new Uint8Array(B3_BLOCK_LEN);
  let blockLen = 0;
  let blocksCompressed = 0;

  let pos = 0;
  while (pos < input.length) {
    if (blocksCompressed * B3_BLOCK_LEN + blockLen === B3_CHUNK_LEN) {
      const out: B3Output = {
        inputCv: cv,
        blockWords: wordsFromLeBytes(block.subarray(0, blockLen)),
        counter: chunkCounter,
        blockLen,
        flags: (blocksCompressed === 0 ? B3_CHUNK_START : 0) | B3_CHUNK_END,
      };
      let newCv = b3OutputChainingValue(out);
      chunkCounter += 1n;
      let totalChunks = chunkCounter;
      while ((totalChunks & 1n) === 0n) {
        const leftCv = cvStack.pop();
        if (!leftCv) break;
        newCv = b3OutputChainingValue(b3ParentOutput(leftCv, newCv));
        totalChunks >>= 1n;
      }
      cvStack.push(newCv);
      cv = new Uint32Array(B3_IV);
      block.fill(0);
      blockLen = 0;
      blocksCompressed = 0;
    }

    if (blockLen === B3_BLOCK_LEN) {
      const startFlag = blocksCompressed === 0 ? B3_CHUNK_START : 0;
      cv = b3Compress(cv, wordsFromLeBytes(block), chunkCounter, B3_BLOCK_LEN, startFlag).slice(0, 8);
      blocksCompressed += 1;
      block.fill(0);
      blockLen = 0;
    }

    const chunkRemaining = B3_CHUNK_LEN - (blocksCompressed * B3_BLOCK_LEN + blockLen);
    const take = Math.min(B3_BLOCK_LEN - blockLen, chunkRemaining, input.length - pos);
    block.set(input.subarray(pos, pos + take), blockLen);
    blockLen += take;
    pos += take;
  }

  let output: B3Output = {
    inputCv: cv,
    blockWords: wordsFromLeBytes(block.subarray(0, blockLen)),
    counter: chunkCounter,
    blockLen,
    flags: (blocksCompressed === 0 ? B3_CHUNK_START : 0) | B3_CHUNK_END,
  };
  while (cvStack.length > 0) {
    const leftCv = cvStack.pop()!;
    output = b3ParentOutput(leftCv, b3OutputChainingValue(output));
  }
  return b3OutputRootBytes(output);
}

// ---------------------------------------------------------------------------
// Hex / Base64 / Binary Encoding Helpers
// ---------------------------------------------------------------------------

export function bytesToHex(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i++) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out;
}

export function hexToBytes(hex: string, expectedLen?: number): Uint8Array | null {
  const clean = hex.trim().toLowerCase();
  if (clean.length % 2 !== 0 || !/^[0-9a-f]*$/.test(clean)) {
    return null;
  }
  const len = clean.length / 2;
  if (expectedLen !== undefined && len !== expectedLen) {
    return null;
  }
  const out = new Uint8Array(len);
  for (let i = 0; i < len; i++) {
    out[i] = Number.parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

export function base64ToBytes(b64: string): Uint8Array | null {
  try {
    const normalized = b64.trim().replace(/-/g, "+").replace(/_/g, "/");
    const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
    const bin = atob(padded);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) {
      out[i] = bin.charCodeAt(i);
    }
    return out;
  } catch {
    return null;
  }
}

export function constantTimeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a[i] ^ b[i];
  }
  return diff === 0;
}

// ---------------------------------------------------------------------------
// Identity, Callsign & Receipt Frame Types
// ---------------------------------------------------------------------------

export function deriveLidBytes(pubkeyBytes: Uint8Array): Uint8Array {
  const prefix = UTF8_ENCODER.encode(LID_DOMAIN_PREFIX);
  const combined = new Uint8Array(prefix.length + pubkeyBytes.length);
  combined.set(prefix, 0);
  combined.set(pubkeyBytes, prefix.length);
  return blake3Hash(combined).slice(0, 12);
}

export function deriveLidHex(pubkeyBytes: Uint8Array): string {
  return bytesToHex(deriveLidBytes(pubkeyBytes));
}

export function deriveCallsign(lidBytes: Uint8Array): string {
  const adj = CALLSIGN_ADJECTIVES[lidBytes[0] % CALLSIGN_ADJECTIVES.length];
  const noun = CALLSIGN_NOUNS[lidBytes[1] % CALLSIGN_NOUNS.length];
  const suffix = bytesToHex(lidBytes.subarray(10, 12)).toUpperCase();
  return `${adj}-${noun}-${suffix}`;
}

export interface ParsedReceiptFrame {
  magic: string;
  seederLid: Uint8Array;
  seederLidHex: string;
  downloaderLid: Uint8Array;
  downloaderLidHex: string;
  packBlake3Root: Uint8Array;
  packBlake3RootHex: string;
  verifiedBytes: bigint;
  hourEpoch: bigint;
  signedPrefix: Uint8Array;
  signature: Uint8Array;
}

export function parseReceiptFrame(frame: Uint8Array): ParsedReceiptFrame | null {
  if (frame.length !== RECEIPT_FRAME_BYTES) {
    return null;
  }
  const magic = String.fromCharCode(frame[0], frame[1], frame[2], frame[3]);
  if (magic !== RECEIPT_MAGIC) {
    return null;
  }
  const seederLid = frame.subarray(4, 16);
  const downloaderLid = frame.subarray(16, 28);
  const packBlake3Root = frame.subarray(28, 60);
  const view = new DataView(frame.buffer, frame.byteOffset, frame.byteLength);
  const verifiedBytes = view.getBigUint64(60, true);
  const hourEpoch = view.getBigUint64(68, true);
  const signedPrefix = frame.subarray(0, RECEIPT_SIGNED_PREFIX_BYTES);
  const signature = frame.subarray(RECEIPT_SIGNED_PREFIX_BYTES, RECEIPT_FRAME_BYTES);
  return {
    magic,
    seederLid,
    seederLidHex: bytesToHex(seederLid),
    downloaderLid,
    downloaderLidHex: bytesToHex(downloaderLid),
    packBlake3Root,
    packBlake3RootHex: bytesToHex(packBlake3Root),
    verifiedBytes,
    hourEpoch,
    signedPrefix,
    signature,
  };
}

export function buildReceiptFrame(params: {
  seederLid: Uint8Array;
  downloaderLid: Uint8Array;
  packBlake3Root: Uint8Array;
  verifiedBytes: bigint;
  hourEpoch: bigint;
  signature: Uint8Array;
}): Uint8Array {
  if (params.seederLid.length !== 12) throw new Error("seederLid must be 12 bytes");
  if (params.downloaderLid.length !== 12) throw new Error("downloaderLid must be 12 bytes");
  if (params.packBlake3Root.length !== 32) throw new Error("packBlake3Root must be 32 bytes");
  if (params.signature.length !== 64) throw new Error("signature must be 64 bytes");
  const frame = new Uint8Array(RECEIPT_FRAME_BYTES);
  frame.set(UTF8_ENCODER.encode(RECEIPT_MAGIC), 0);
  frame.set(params.seederLid, 4);
  frame.set(params.downloaderLid, 16);
  frame.set(params.packBlake3Root, 28);
  const view = new DataView(frame.buffer);
  view.setBigUint64(60, params.verifiedBytes, true);
  view.setBigUint64(68, params.hourEpoch, true);
  frame.set(params.signature, RECEIPT_SIGNED_PREFIX_BYTES);
  return frame;
}

export async function verifyEd25519(
  pubkeyBytes: Uint8Array,
  message: Uint8Array,
  signatureBytes: Uint8Array,
): Promise<boolean> {
  if (pubkeyBytes.length !== 32 || signatureBytes.length !== 64) {
    return false;
  }
  try {
    const key = await crypto.subtle.importKey("raw", pubkeyBytes, "Ed25519", false, ["verify"]);
    return await crypto.subtle.verify("Ed25519", key, signatureBytes, message);
  } catch {
    return false;
  }
}

export async function sha256Hex(data: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", data);
  return bytesToHex(new Uint8Array(digest));
}

export function utcDateParts(epochSeconds: number): { dt: string; hr: string; yyyymmdd: string } {
  const d = new Date(epochSeconds * 1000);
  const yyyy = d.getUTCFullYear().toString().padStart(4, "0");
  const mm = (d.getUTCMonth() + 1).toString().padStart(2, "0");
  const dd = d.getUTCDate().toString().padStart(2, "0");
  const hh = d.getUTCHours().toString().padStart(2, "0");
  return {
    dt: `${yyyy}-${mm}-${dd}`,
    hr: hh,
    yyyymmdd: `${yyyy}${mm}${dd}`,
  };
}

export async function computeDailyAsnHmac(
  env: Env,
  asnString: string,
  epochSeconds: number,
): Promise<string> {
  const { yyyymmdd } = utcDateParts(epochSeconds);
  const explicitDaily = env[`DAILY_ASN_SALT_${yyyymmdd}`];
  let dailyKeyBytes: Uint8Array;
  if (typeof explicitDaily === "string" && explicitDaily.trim().length > 0) {
    dailyKeyBytes = UTF8_ENCODER.encode(explicitDaily.trim());
  } else {
    const baseSalt = typeof env.DAILY_ASN_SALT === "string" ? env.DAILY_ASN_SALT : "";
    if (!baseSalt) {
      throw new Error("DAILY_ASN_SALT secret binding is missing");
    }
    const baseKey = await crypto.subtle.importKey(
      "raw",
      UTF8_ENCODER.encode(baseSalt),
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign"],
    );
    const derived = await crypto.subtle.sign("HMAC", baseKey, UTF8_ENCODER.encode(yyyymmdd));
    dailyKeyBytes = new Uint8Array(derived);
  }
  const hmacKey = await crypto.subtle.importKey(
    "raw",
    dailyKeyBytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const mac = await crypto.subtle.sign("HMAC", hmacKey, UTF8_ENCODER.encode(asnString.trim() || "AS0"));
  return bytesToHex(new Uint8Array(mac));
}

export function computeRarityMultiplier(verifiedSeederCount: number, passed: boolean): number {
  if (!passed) return 1.0;
  const count = Math.max(1, Math.floor(verifiedSeederCount));
  const raw = 1.0 + 1.0 / count;
  return Math.round(Math.min(2.5, Math.max(1.0, raw)) * 1000) / 1000;
}

// ---------------------------------------------------------------------------
// HTTP Helpers & Request Payloads
// ---------------------------------------------------------------------------

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function errorResponse(status: number, reason: string, message: string): Response {
  return jsonResponse({ status: "error", reason, message }, status);
}

interface ReceiptItemInput {
  downloader_pubkey: string;
  receipt_frame_b64?: string;
  receipt_frame_hex?: string;
  receipt_frame_140b?: string;
  pack_size_bytes?: number;
  asn?: string;
}

interface ReceiptBatchInput {
  seeder_pubkey?: string;
  receipts: ReceiptItemInput[];
}

interface ClaimVerifyInput {
  leaderboard_pubkey: string;
  nonce: string;
  handle: string;
  signature: string;
}

interface SpotCheckInput {
  seeder_lid: string;
  pack_blake3_root: string;
  pack_size_bytes: number;
  verified_seeder_count: number;
  passed: boolean;
  alpn?: string;
}

function decodeFrameInput(item: ReceiptItemInput): Uint8Array | null {
  if (typeof item.receipt_frame_hex === "string") {
    return hexToBytes(item.receipt_frame_hex, RECEIPT_FRAME_BYTES);
  }
  const b64 = item.receipt_frame_b64 ?? item.receipt_frame_140b;
  if (typeof b64 === "string") {
    const raw = base64ToBytes(b64);
    if (raw && raw.length === RECEIPT_FRAME_BYTES) return raw;
    return hexToBytes(b64, RECEIPT_FRAME_BYTES);
  }
  return null;
}

function extractAsnString(request: Request, item: ReceiptItemInput): string {
  if (request.cf && request.cf.asn !== undefined && request.cf.asn !== null) {
    return `AS${String(request.cf.asn).replace(/^AS/i, "")}`;
  }
  const headerAsn = request.headers.get("X-NoSignal-ASN");
  if (headerAsn && headerAsn.trim()) {
    return headerAsn.trim().toUpperCase();
  }
  if (typeof item.asn === "string" && item.asn.trim()) {
    return item.asn.trim().toUpperCase();
  }
  return "AS0";
}

// ---------------------------------------------------------------------------
// Endpoint Handlers
// ---------------------------------------------------------------------------

async function handleReceiptsBatch(request: Request, env: Env): Promise<Response> {
  let body: ReceiptBatchInput;
  try {
    body = await request.json<ReceiptBatchInput>();
  } catch {
    return errorResponse(400, "invalid_json", "Request body must be valid JSON");
  }
  if (!body || !Array.isArray(body.receipts)) {
    return errorResponse(400, "invalid_payload", "Missing receipts array");
  }

  const maxBatch = Number.parseInt(env.MAX_RECEIPTS_PER_BATCH ?? `${DEFAULT_MAX_BATCH}`, 10) || DEFAULT_MAX_BATCH;
  if (body.receipts.length === 0 || body.receipts.length > maxBatch) {
    return errorResponse(400, "invalid_batch_size", `receipts length must be between 1 and ${maxBatch}`);
  }

  let declaredSeederPubkeyHex: string | null = null;
  let declaredSeederLidHex: string | null = null;
  let declaredCallsign: string | null = null;
  if (typeof body.seeder_pubkey === "string" && body.seeder_pubkey.trim().length > 0) {
    const pkBytes = hexToBytes(body.seeder_pubkey, 32);
    if (!pkBytes) {
      return errorResponse(400, "invalid_seeder_pubkey", "seeder_pubkey must be 64 hex chars");
    }
    const lidBytes = deriveLidBytes(pkBytes);
    declaredSeederPubkeyHex = bytesToHex(pkBytes);
    declaredSeederLidHex = bytesToHex(lidBytes);
    declaredCallsign = deriveCallsign(lidBytes);
  }

  const nowIso = new Date().toISOString();
  const pipelineBatch: Record<string, unknown>[] = [];
  const results: Array<{ index: number; status: string; credited_bytes?: number; reason?: string }> = [];
  let accepted = 0;
  let duplicates = 0;
  let rejected = 0;

  for (let i = 0; i < body.receipts.length; i++) {
    const item = body.receipts[i];
    const frameBytes = decodeFrameInput(item);
    if (!frameBytes) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "invalid_frame" });
      continue;
    }

    const parsed = parseReceiptFrame(frameBytes);
    if (!parsed) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "invalid_frame_header" });
      continue;
    }

    if (declaredSeederLidHex && parsed.seederLidHex !== declaredSeederLidHex) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "seeder_lid_mismatch" });
      continue;
    }

    if (parsed.seederLidHex === parsed.downloaderLidHex) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "self_seeding_forbidden" });
      continue;
    }

    if (parsed.verifiedBytes <= 0n || parsed.verifiedBytes % BigInt(BAO_CHUNK_GROUP_BYTES) !== 0n) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "unaligned_bao_milestone" });
      continue;
    }

    const dlPubBytes = typeof item.downloader_pubkey === "string"
      ? hexToBytes(item.downloader_pubkey, 32)
      : null;
    if (!dlPubBytes) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "invalid_downloader_pubkey" });
      continue;
    }

    const expectedDlLid = deriveLidBytes(dlPubBytes);
    if (!constantTimeEqual(expectedDlLid, parsed.downloaderLid)) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "downloader_lid_mismatch" });
      continue;
    }

    const sigOk = await verifyEd25519(dlPubBytes, parsed.signedPrefix, parsed.signature);
    if (!sigOk) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "invalid_signature" });
      continue;
    }

    const hourEpochNum = Number(parsed.hourEpoch);
    if (!Number.isSafeInteger(hourEpochNum) || hourEpochNum < 0) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "invalid_hour_epoch" });
      continue;
    }

    const existingDedup = await env.DB.prepare(
      "SELECT 1 AS present FROM receipts_dedup WHERE seeder_lid = ?1 AND downloader_lid = ?2 AND pack_blake3_root = ?3 AND hour_epoch = ?4",
    )
      .bind(parsed.seederLidHex, parsed.downloaderLidHex, parsed.packBlake3RootHex, hourEpochNum)
      .first<{ present: number }>();

    if (existingDedup) {
      duplicates++;
      results.push({ index: i, status: "duplicate", reason: "duplicate_hour_epoch" });
      continue;
    }

    const catalogRow = await env.DB.prepare(
      "SELECT pack_size_bytes, rarity_multiplier FROM packs_catalog WHERE pack_blake3_root = ?1",
    )
      .bind(parsed.packBlake3RootHex)
      .first<{ pack_size_bytes: number; rarity_multiplier: number }>();

    const packSizeBytes = catalogRow?.pack_size_bytes
      ?? (typeof item.pack_size_bytes === "number" && Number.isFinite(item.pack_size_bytes) && item.pack_size_bytes > 0
        ? Math.floor(item.pack_size_bytes)
        : DEFAULT_PACK_SIZE_BYTES);
    const rarityMultiplier = catalogRow?.rarity_multiplier ?? 1.0;

    const capRow = await env.DB.prepare(
      "SELECT credited_bytes_total FROM pack_caps WHERE seeder_lid = ?1 AND downloader_lid = ?2 AND pack_blake3_root = ?3",
    )
      .bind(parsed.seederLidHex, parsed.downloaderLidHex, parsed.packBlake3RootHex)
      .first<{ credited_bytes_total: number }>();

    const alreadyCredited = capRow?.credited_bytes_total ?? 0;
    const remainingCap = Math.max(0, packSizeBytes - alreadyCredited);
    if (remainingCap <= 0) {
      rejected++;
      results.push({ index: i, status: "rejected", reason: "pack_cap_exceeded" });
      continue;
    }

    const verifiedNum = Number(parsed.verifiedBytes);
    const creditedBytes = Math.min(verifiedNum, remainingCap);
    const epochSeconds = hourEpochNum * 3600;
    const asnString = extractAsnString(request, item);
    const asnHmac = await computeDailyAsnHmac(env, asnString, epochSeconds);
    const receiptSha256 = await sha256Hex(frameBytes);
    const { dt, hr } = utcDateParts(epochSeconds);

    const seederPubForRow = declaredSeederPubkeyHex ?? parsed.seederLidHex;
    const seederCallsign = declaredCallsign ?? deriveCallsign(parsed.seederLid);

    await env.DB.prepare(
      `INSERT INTO seeders (seeder_lid, leaderboard_pubkey, callsign, verified_bytes_total, weighted_score, unique_downloaders, unique_asn_hmacs, first_seen_at, last_seen_at)
       VALUES (?1, ?2, ?3, 0, 0.0, 0, 0, ?4, ?4)
       ON CONFLICT(seeder_lid) DO UPDATE SET last_seen_at = ?4`,
    )
      .bind(parsed.seederLidHex, seederPubForRow, seederCallsign, nowIso)
      .run();

    await env.DB.prepare(
      `INSERT INTO receipts_dedup (seeder_lid, downloader_lid, pack_blake3_root, hour_epoch, verified_bytes, credited_bytes, rarity_multiplier, asn_hmac, receipt_sha256, ingested_at)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)`,
    )
      .bind(
        parsed.seederLidHex,
        parsed.downloaderLidHex,
        parsed.packBlake3RootHex,
        hourEpochNum,
        verifiedNum,
        creditedBytes,
        rarityMultiplier,
        asnHmac,
        receiptSha256,
        nowIso,
      )
      .run();

    await env.DB.prepare(
      `INSERT INTO pack_caps (seeder_lid, downloader_lid, pack_blake3_root, pack_size_bytes, credited_bytes_total, updated_at)
       VALUES (?1, ?2, ?3, ?4, ?5, ?6)
       ON CONFLICT(seeder_lid, downloader_lid, pack_blake3_root)
       DO UPDATE SET credited_bytes_total = pack_caps.credited_bytes_total + ?5, updated_at = ?6`,
    )
      .bind(
        parsed.seederLidHex,
        parsed.downloaderLidHex,
        parsed.packBlake3RootHex,
        packSizeBytes,
        creditedBytes,
        nowIso,
      )
      .run();

    const stats = await env.DB.prepare(
      `SELECT
         COALESCE(SUM(credited_bytes), 0) AS total_bytes,
         COALESCE(SUM(credited_bytes * rarity_multiplier), 0.0) AS base_score,
         COUNT(DISTINCT downloader_lid) AS uniq_dl,
         COUNT(DISTINCT asn_hmac) AS uniq_asn
       FROM receipts_dedup
       WHERE seeder_lid = ?1`,
    )
      .bind(parsed.seederLidHex)
      .first<{ total_bytes: number; base_score: number; uniq_dl: number; uniq_asn: number }>();

    const uniqDl = stats?.uniq_dl ?? 1;
    const uniqAsn = stats?.uniq_asn ?? 1;
    const diversityWeight = 1.0 + Math.min(1.0, (uniqDl - 1) * 0.1 + (uniqAsn - 1) * 0.15);
    const weightedScore = Math.round((stats?.base_score ?? creditedBytes) * diversityWeight * 100) / 100;

    await env.DB.prepare(
      `UPDATE seeders
       SET verified_bytes_total = ?2,
           weighted_score = ?3,
           unique_downloaders = ?4,
           unique_asn_hmacs = ?5,
           last_seen_at = ?6
       WHERE seeder_lid = ?1`,
    )
      .bind(parsed.seederLidHex, stats?.total_bytes ?? creditedBytes, weightedScore, uniqDl, uniqAsn, nowIso)
      .run();

    pipelineBatch.push({
      seeder_lid: parsed.seederLidHex,
      downloader_lid: parsed.downloaderLidHex,
      pack_blake3_root: parsed.packBlake3RootHex,
      pack_size_bytes: packSizeBytes,
      verified_bytes: verifiedNum,
      credited_bytes: creditedBytes,
      hour_epoch: hourEpochNum,
      rarity_multiplier: rarityMultiplier,
      asn_hmac: asnHmac,
      receipt_sha256: receiptSha256,
      ingested_at: nowIso,
      dt,
      hr,
    });

    accepted++;
    results.push({ index: i, status: "accepted", credited_bytes: creditedBytes });
  }

  let pipelineSent = 0;
  if (pipelineBatch.length > 0 && env.RECEIPT_PIPELINE) {
    await env.RECEIPT_PIPELINE.send(pipelineBatch);
    pipelineSent = pipelineBatch.length;
  }

  return jsonResponse({
    schema: "nosignalmesh.leaderboard.receipts-batch.v1",
    accepted,
    duplicates,
    rejected,
    pipeline_sent: pipelineSent,
    results,
  });
}

async function handleLeaderboard(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const rawLimit = Number.parseInt(url.searchParams.get("limit") ?? "50", 10);
  const limit = Number.isFinite(rawLimit) ? Math.min(200, Math.max(1, rawLimit)) : 50;
  const rawOffset = Number.parseInt(url.searchParams.get("offset") ?? "0", 10);
  const offset = Number.isFinite(rawOffset) ? Math.max(0, rawOffset) : 0;

  const rows = await env.DB.prepare(
    `SELECT
       s.seeder_lid,
       s.callsign,
       c.handle AS claimed_handle,
       s.verified_bytes_total,
       s.weighted_score,
       s.unique_downloaders,
       s.unique_asn_hmacs,
       s.last_seen_at
     FROM seeders s
     LEFT JOIN claims c ON c.seeder_lid = s.seeder_lid
     ORDER BY s.weighted_score DESC, s.verified_bytes_total DESC, s.seeder_lid ASC
     LIMIT ?1 OFFSET ?2`,
  )
    .bind(limit, offset)
    .all();

  return jsonResponse({
    schema: "nosignalmesh.leaderboard.v1",
    generated_at: new Date().toISOString(),
    limit,
    offset,
    entries: rows.results,
  });
}

async function handleClaimChallenge(_request: Request, env: Env): Promise<Response> {
  const ttl = Number.parseInt(env.CLAIM_CHALLENGE_TTL_S ?? `${DEFAULT_CHALLENGE_TTL_S}`, 10) || DEFAULT_CHALLENGE_TTL_S;
  const rand = new Uint8Array(16);
  crypto.getRandomValues(rand);
  const nonce = bytesToHex(rand);
  const nowSec = Math.floor(Date.now() / 1000);
  const expiresAtEpoch = nowSec + ttl;
  const nowIso = new Date(nowSec * 1000).toISOString();

  await env.DB.prepare(
    "INSERT INTO claim_challenges (nonce, seeder_lid, expires_at_epoch, used, created_at) VALUES (?1, NULL, ?2, 0, ?3)",
  )
    .bind(nonce, expiresAtEpoch, nowIso)
    .run();

  return jsonResponse({
    schema: "nosignalmesh.leaderboard.claim-challenge.v1",
    nonce,
    expires_at_epoch: expiresAtEpoch,
    message_prefix: CLAIM_DOMAIN_PREFIX,
  });
}

async function handleClaimVerify(request: Request, env: Env): Promise<Response> {
  let body: ClaimVerifyInput;
  try {
    body = await request.json<ClaimVerifyInput>();
  } catch {
    return errorResponse(400, "invalid_json", "Request body must be valid JSON");
  }
  if (!body || typeof body.leaderboard_pubkey !== "string" || typeof body.nonce !== "string"
      || typeof body.handle !== "string" || typeof body.signature !== "string") {
    return errorResponse(400, "invalid_payload", "Missing required claim verification fields");
  }

  const handle = body.handle.trim();
  if (!/^[A-Za-z0-9_-]{3,32}$/.test(handle)) {
    return errorResponse(400, "invalid_handle", "Handle must be 3-32 chars of [A-Za-z0-9_-]");
  }

  const pubBytes = hexToBytes(body.leaderboard_pubkey, 32);
  if (!pubBytes) {
    return errorResponse(400, "invalid_pubkey", "leaderboard_pubkey must be 64 hex chars");
  }

  const sigBytes = hexToBytes(body.signature, 64) ?? base64ToBytes(body.signature);
  if (!sigBytes || sigBytes.length !== 64) {
    return errorResponse(400, "invalid_signature_encoding", "signature must be 64-byte hex or base64");
  }

  const nonce = body.nonce.trim();
  const challenge = await env.DB.prepare(
    "SELECT nonce, expires_at_epoch, used FROM claim_challenges WHERE nonce = ?1",
  )
    .bind(nonce)
    .first<{ nonce: string; expires_at_epoch: number; used: number }>();

  if (!challenge) {
    return errorResponse(404, "challenge_not_found", "Unknown claim challenge nonce");
  }
  if (challenge.used !== 0) {
    return errorResponse(409, "challenge_already_used", "Claim challenge nonce has already been used");
  }
  const nowSec = Math.floor(Date.now() / 1000);
  if (challenge.expires_at_epoch < nowSec) {
    return errorResponse(401, "challenge_expired", "Claim challenge nonce has expired");
  }

  const claimMsg = UTF8_ENCODER.encode(`${CLAIM_DOMAIN_PREFIX}${nonce}\0${handle}`);
  const sigOk = await verifyEd25519(pubBytes, claimMsg, sigBytes);
  if (!sigOk) {
    return errorResponse(401, "invalid_signature", "Claim Ed25519 signature verification failed");
  }

  const lidBytes = deriveLidBytes(pubBytes);
  const seederLid = bytesToHex(lidBytes);
  const callsign = deriveCallsign(lidBytes);
  const pubHex = bytesToHex(pubBytes);
  const sigHex = bytesToHex(sigBytes);
  const nowIso = new Date().toISOString();

  await env.DB.prepare("UPDATE claim_challenges SET used = 1, seeder_lid = ?2 WHERE nonce = ?1")
    .bind(nonce, seederLid)
    .run();

  await env.DB.prepare(
    `INSERT INTO claims (seeder_lid, leaderboard_pubkey, handle, challenge_nonce, signature_hex, verified_at)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6)
     ON CONFLICT(seeder_lid) DO UPDATE SET
       handle = excluded.handle,
       challenge_nonce = excluded.challenge_nonce,
       signature_hex = excluded.signature_hex,
       verified_at = excluded.verified_at`,
  )
    .bind(seederLid, pubHex, handle, nonce, sigHex, nowIso)
    .run();

  return jsonResponse({
    schema: "nosignalmesh.leaderboard.claim-verify.v1",
    status: "verified",
    seeder_lid: seederLid,
    callsign,
    handle,
    verified_at: nowIso,
  });
}

function constantTimeEqualStrings(a: string, b: string): boolean {
  const ab = UTF8_ENCODER.encode(a);
  const bb = UTF8_ENCODER.encode(b);
  const maxLen = Math.max(ab.length, bb.length);
  let diff = ab.length ^ bb.length;
  for (let i = 0; i < maxLen; i++) {
    diff |= (ab[i] ?? 0) ^ (bb[i] ?? 0);
  }
  return diff === 0;
}

async function handleSpotCheckRecord(request: Request, env: Env): Promise<Response> {
  const configuredToken = (env.SPOT_CHECK_BEARER_TOKEN ?? "").trim();
  if (configuredToken.length === 0) {
    return errorResponse(
      503,
      "spot_check_auth_unconfigured",
      "SPOT_CHECK_BEARER_TOKEN must be configured on the worker",
    );
  }
  const auth = (request.headers.get("Authorization") ?? "").trim();
  if (!constantTimeEqualStrings(auth, `Bearer ${configuredToken}`)) {
    return errorResponse(401, "unauthorized", "Missing or invalid bearer token");
  }

  let body: SpotCheckInput;
  try {
    body = await request.json<SpotCheckInput>();
  } catch {
    return errorResponse(400, "invalid_json", "Request body must be valid JSON");
  }

  if (!body || !hexToBytes(body.seeder_lid ?? "", 12) || !hexToBytes(body.pack_blake3_root ?? "", 32)) {
    return errorResponse(400, "invalid_payload", "seeder_lid (24 hex) and pack_blake3_root (64 hex) required");
  }
  if (!Number.isFinite(body.pack_size_bytes) || body.pack_size_bytes <= 0) {
    return errorResponse(400, "invalid_pack_size", "pack_size_bytes must be > 0");
  }

  const seederLid = body.seeder_lid.trim().toLowerCase();
  const packRoot = body.pack_blake3_root.trim().toLowerCase();
  const packSize = Math.floor(body.pack_size_bytes);
  const seederCount = Math.max(1, Math.floor(body.verified_seeder_count || 1));
  const passed = Boolean(body.passed);
  const alpn = typeof body.alpn === "string" && body.alpn.trim()
    ? body.alpn.trim()
    : "/nosignalmesh/bao-range/1";
  const rarityMultiplier = computeRarityMultiplier(seederCount, passed);
  const nowIso = new Date().toISOString();

  await env.DB.prepare(
    `INSERT INTO bao_spot_checks (seeder_lid, pack_blake3_root, pack_size_bytes, verified_seeder_count, rarity_multiplier, passed, alpn, checked_at)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)`,
  )
    .bind(seederLid, packRoot, packSize, seederCount, rarityMultiplier, passed ? 1 : 0, alpn, nowIso)
    .run();

  await env.DB.prepare(
    `INSERT INTO packs_catalog (pack_blake3_root, pack_size_bytes, verified_seeder_count, rarity_multiplier, updated_at)
     VALUES (?1, ?2, ?3, ?4, ?5)
     ON CONFLICT(pack_blake3_root) DO UPDATE SET
       pack_size_bytes = excluded.pack_size_bytes,
       verified_seeder_count = excluded.verified_seeder_count,
       rarity_multiplier = excluded.rarity_multiplier,
       updated_at = excluded.updated_at`,
  )
    .bind(packRoot, packSize, seederCount, rarityMultiplier, nowIso)
    .run();

  return jsonResponse({
    schema: "nosignalmesh.leaderboard.spot-check.v1",
    status: "recorded",
    seeder_lid: seederLid,
    pack_blake3_root: packRoot,
    rarity_multiplier: rarityMultiplier,
    passed,
  });
}

// ---------------------------------------------------------------------------
// Worker Router Entrypoint
// ---------------------------------------------------------------------------

export async function handleRequest(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;
  const method = request.method.toUpperCase();

  if (method === "GET" && path === "/v1/health") {
    return jsonResponse({
      status: "ok",
      service: "nosignalmesh-leaderboard-worker",
      environment: env.ENVIRONMENT ?? "blueprint",
    });
  }
  if (method === "POST" && path === "/v1/receipts/batch") {
    return handleReceiptsBatch(request, env);
  }
  if (method === "GET" && path === "/v1/leaderboard") {
    return handleLeaderboard(request, env);
  }
  if (method === "GET" && path === "/v1/claim/challenge") {
    return handleClaimChallenge(request, env);
  }
  if (method === "POST" && path === "/v1/claim/verify") {
    return handleClaimVerify(request, env);
  }
  if (method === "POST" && path === "/v1/spot-check/record") {
    return handleSpotCheckRecord(request, env);
  }
  return errorResponse(404, "not_found", `No route for ${method} ${path}`);
}

const worker: ExportedHandler<Env> = {
  async fetch(request: Request, env: Env, _ctx: ExecutionContext): Promise<Response> {
    return handleRequest(request, env);
  },
};

export default worker;
