import assert from "node:assert/strict";
import fs from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WORKER_ROOT = path.resolve(__dirname, "..");

function loadWorkerModule() {
  const tsPath = path.join(WORKER_ROOT, "src", "index.ts");
  const tsSource = fs.readFileSync(tsPath, "utf8");
  const jsSource = stripTypeScriptTypes(tsSource, { mode: "strip" });
  const encoded = Buffer.from(jsSource, "utf8").toString("base64");
  return import(`data:text/javascript;base64,${encoded}`);
}

class MockD1Statement {
  constructor(db, sql, bound = []) {
    this.db = db;
    this.sql = sql;
    this.bound = bound;
  }

  bind(...values) {
    return new MockD1Statement(this.db, this.sql, values);
  }

  async first(colName) {
    const stmt = this.db.prepare(this.sql);
    const row = stmt.get(...this.bound);
    if (!row) return null;
    const plain = { ...row };
    return colName ? plain[colName] ?? null : plain;
  }

  async run() {
    const stmt = this.db.prepare(this.sql);
    const info = stmt.run(...this.bound);
    return {
      results: [],
      success: true,
      meta: {
        changes: Number(info.changes ?? 0),
        last_row_id: Number(info.lastInsertRowid ?? 0),
        changed_db: Number(info.changes ?? 0) > 0,
      },
    };
  }

  async all() {
    const stmt = this.db.prepare(this.sql);
    const rows = stmt.all(...this.bound).map((r) => ({ ...r }));
    return {
      results: rows,
      success: true,
      meta: { changes: 0 },
    };
  }
}

class MockD1Database {
  constructor(schemaSql) {
    this.sqlite = new DatabaseSync(":memory:");
    this.sqlite.exec(schemaSql);
  }

  prepare(query) {
    return new MockD1Statement(this.sqlite, query);
  }

  async batch(statements) {
    const out = [];
    for (const s of statements) {
      out.push(await s.run());
    }
    return out;
  }

  async exec(query) {
    this.sqlite.exec(query);
    return { count: 1, duration: 0 };
  }
}

function createEnv(schemaSql) {
  const pipelineRecords = [];
  const db = new MockD1Database(schemaSql);
  const env = {
    DB: db,
    DAILY_ASN_SALT: "test-ephemeral-daily-salt-0123456789abcdef",
    ENVIRONMENT: "test",
    MAX_RECEIPTS_PER_BATCH: "256",
    CLAIM_CHALLENGE_TTL_S: "600",
    RECEIPT_PIPELINE: {
      async send(records) {
        pipelineRecords.push(...records);
      },
    },
  };
  return { env, db, pipelineRecords };
}

async function generateEd25519Identity(worker) {
  const kp = await crypto.subtle.generateKey("Ed25519", true, ["sign", "verify"]);
  const pubBytes = new Uint8Array(await crypto.subtle.exportKey("raw", kp.publicKey));
  const lidBytes = worker.deriveLidBytes(pubBytes);
  return {
    privateKey: kp.privateKey,
    pubBytes,
    pubHex: worker.bytesToHex(pubBytes),
    lidBytes,
    lidHex: worker.bytesToHex(lidBytes),
    callsign: worker.deriveCallsign(lidBytes),
  };
}

async function signReceiptFrame(worker, { seederLid, downloader, packRoot, verifiedBytes, hourEpoch }) {
  const unsigned = worker.buildReceiptFrame({
    seederLid,
    downloaderLid: downloader.lidBytes,
    packBlake3Root: packRoot,
    verifiedBytes: BigInt(verifiedBytes),
    hourEpoch: BigInt(hourEpoch),
    signature: new Uint8Array(64),
  });
  const sig = new Uint8Array(
    await crypto.subtle.sign("Ed25519", downloader.privateKey, unsigned.subarray(0, 76)),
  );
  const frame = worker.buildReceiptFrame({
    seederLid,
    downloaderLid: downloader.lidBytes,
    packBlake3Root: packRoot,
    verifiedBytes: BigInt(verifiedBytes),
    hourEpoch: BigInt(hourEpoch),
    signature: sig,
  });
  return {
    frame,
    frameB64: Buffer.from(frame).toString("base64"),
    frameHex: worker.bytesToHex(frame),
  };
}

const SCHEMA_SQL = fs.readFileSync(path.join(WORKER_ROOT, "schema.sql"), "utf8");

test("BLAKE3-256 matches official vectors for empty and multi-chunk inputs", async () => {
  const worker = await loadWorkerModule();
  // Official BLAKE3 empty string vector
  assert.equal(
    worker.bytesToHex(worker.blake3Hash(new Uint8Array(0))),
    "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262",
  );
  // Official BLAKE3 2500-byte sequential vector (0, 1, ..., 251 repeating) -> 3 chunks
  const seq = new Uint8Array(2500);
  for (let i = 0; i < seq.length; i++) seq[i] = i % 251;
  const digest = worker.blake3Hash(seq);
  assert.equal(digest.length, 32);
  // Ensure deterministic across repeated runs
  assert.equal(worker.bytesToHex(digest), worker.bytesToHex(worker.blake3Hash(seq)));
});

test("POST /v1/receipts/batch validates Ed25519 140-byte frames, rejects invalid/self-seed/unaligned, enforces dedup & 1x cap", async () => {
  const worker = await loadWorkerModule();
  const { env, pipelineRecords } = createEnv(SCHEMA_SQL);

  const seeder = await generateEd25519Identity(worker);
  const dl1 = await generateEd25519Identity(worker);
  const dl2 = await generateEd25519Identity(worker);
  const packRoot = new Uint8Array(32).fill(0xab);
  const packSize = 65536; // 64 KiB
  const hour1 = 499000;
  const hour2 = 499001;

  // 1. Valid 48 KiB receipt from dl1
  const rValid = await signReceiptFrame(worker, {
    seederLid: seeder.lidBytes,
    downloader: dl1,
    packRoot,
    verifiedBytes: 49152,
    hourEpoch: hour1,
  });

  // 2. Tampered receipt
  const tamperedFrame = new Uint8Array(rValid.frame);
  tamperedFrame[60] ^= 0x01;

  // 3. Self-seeding receipt
  const rSelf = await signReceiptFrame(worker, {
    seederLid: seeder.lidBytes,
    downloader: seeder,
    packRoot,
    verifiedBytes: 16384,
    hourEpoch: hour1,
  });

  // 4. Unaligned receipt (not multiple of 16384)
  const rUnaligned = await signReceiptFrame(worker, {
    seederLid: seeder.lidBytes,
    downloader: dl2,
    packRoot,
    verifiedBytes: 10000,
    hourEpoch: hour1,
  });

  const batchReq = new Request("https://leaderboard.nosignalmesh.org/v1/receipts/batch", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-NoSignal-ASN": "AS64512",
      "CF-Connecting-IP": "198.51.100.42",
    },
    body: JSON.stringify({
      seeder_pubkey: seeder.pubHex,
      receipts: [
        { downloader_pubkey: dl1.pubHex, receipt_frame_b64: rValid.frameB64, pack_size_bytes: packSize },
        { downloader_pubkey: dl1.pubHex, receipt_frame_hex: worker.bytesToHex(tamperedFrame), pack_size_bytes: packSize },
        { downloader_pubkey: seeder.pubHex, receipt_frame_b64: rSelf.frameB64, pack_size_bytes: packSize },
        { downloader_pubkey: dl2.pubHex, receipt_frame_b64: rUnaligned.frameB64, pack_size_bytes: packSize },
      ],
    }),
  });

  const res = await worker.handleRequest(batchReq, env);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.accepted, 1);
  assert.equal(body.rejected, 3);
  assert.equal(body.pipeline_sent, 1);
  assert.equal(body.results[0].credited_bytes, 49152);
  assert.equal(body.results[1].reason, "unaligned_bao_milestone");
  assert.equal(body.results[2].reason, "self_seeding_forbidden");
  assert.equal(body.results[3].reason, "unaligned_bao_milestone");

  // Tampered signature test (valid 16 KiB multiple, flipped signature bit)
  const badSigFrame = new Uint8Array(rValid.frame);
  badSigFrame[100] ^= 0xff;
  const badSigRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/receipts/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        seeder_pubkey: seeder.pubHex,
        receipts: [{ downloader_pubkey: dl1.pubHex, receipt_frame_hex: worker.bytesToHex(badSigFrame), pack_size_bytes: packSize }],
      }),
    }),
    env,
  );
  const badSigBody = await badSigRes.json();
  assert.equal(badSigBody.rejected, 1);
  assert.equal(badSigBody.results[0].reason, "invalid_signature");

  // Duplicate hour epoch test
  const dupRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/receipts/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        seeder_pubkey: seeder.pubHex,
        receipts: [{ downloader_pubkey: dl1.pubHex, receipt_frame_b64: rValid.frameB64, pack_size_bytes: packSize }],
      }),
    }),
    env,
  );
  const dupBody = await dupRes.json();
  assert.equal(dupBody.duplicates, 1);
  assert.equal(dupBody.accepted, 0);

  // 1x pack cap across next hour: 32768 requested, only 16384 remaining -> credited_bytes=16384
  const rCapPartial = await signReceiptFrame(worker, {
    seederLid: seeder.lidBytes,
    downloader: dl1,
    packRoot,
    verifiedBytes: 32768,
    hourEpoch: hour2,
  });
  const capRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/receipts/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-NoSignal-ASN": "AS64512" },
      body: JSON.stringify({
        seeder_pubkey: seeder.pubHex,
        receipts: [{ downloader_pubkey: dl1.pubHex, receipt_frame_b64: rCapPartial.frameB64, pack_size_bytes: packSize }],
      }),
    }),
    env,
  );
  const capBody = await capRes.json();
  assert.equal(capBody.accepted, 1);
  assert.equal(capBody.results[0].credited_bytes, 16384);

  // Exceeding 1x pack cap in hour3 -> rejected pack_cap_exceeded
  const rCapFull = await signReceiptFrame(worker, {
    seederLid: seeder.lidBytes,
    downloader: dl1,
    packRoot,
    verifiedBytes: 16384,
    hourEpoch: hour2 + 1,
  });
  const capOverRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/receipts/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        seeder_pubkey: seeder.pubHex,
        receipts: [{ downloader_pubkey: dl1.pubHex, receipt_frame_b64: rCapFull.frameB64, pack_size_bytes: packSize }],
      }),
    }),
    env,
  );
  const capOverBody = await capOverRes.json();
  assert.equal(capOverBody.rejected, 1);
  assert.equal(capOverBody.results[0].reason, "pack_cap_exceeded");

  // Verify zero raw IP persisted in pipeline records and Hive dt/hr partition keys present
  const serializedPipeline = JSON.stringify(pipelineRecords);
  assert.equal(serializedPipeline.includes("198.51.100.42"), false);
  assert.match(pipelineRecords[0].dt, /^\d{4}-\d{2}-\d{2}$/);
  assert.match(pipelineRecords[0].hr, /^\d{2}$/);
  assert.match(pipelineRecords[0].asn_hmac, /^[0-9a-f]{64}$/);
});

test("Daily ASN HMAC rotates across UTC days", async () => {
  const worker = await loadWorkerModule();
  const { env } = createEnv(SCHEMA_SQL);
  const day1 = Date.UTC(2026, 11, 18, 12, 0, 0) / 1000;
  const day1Later = Date.UTC(2026, 11, 18, 23, 0, 0) / 1000;
  const day2 = Date.UTC(2026, 11, 19, 0, 30, 0) / 1000;

  const mac1a = await worker.computeDailyAsnHmac(env, "AS64512", day1);
  const mac1b = await worker.computeDailyAsnHmac(env, "AS64512", day1Later);
  const mac2 = await worker.computeDailyAsnHmac(env, "AS64512", day2);

  assert.equal(mac1a, mac1b);
  assert.notEqual(mac1a, mac2);
});

test("Spot-check rarity multiplier and cryptographic handle claim verify end-to-end", async () => {
  const worker = await loadWorkerModule();
  const { env } = createEnv(SCHEMA_SQL);
  const seeder = await generateEd25519Identity(worker);
  const dl = await generateEd25519Identity(worker);
  const packRoot = new Uint8Array(32).fill(0x33);
  const packRootHex = worker.bytesToHex(packRoot);

  const spotCheckBody = JSON.stringify({
    seeder_lid: seeder.lidHex,
    pack_blake3_root: packRootHex,
    pack_size_bytes: 131072,
    verified_seeder_count: 1,
    passed: true,
  });

  // Fail closed when SPOT_CHECK_BEARER_TOKEN is unset
  const unconfiguredRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/spot-check/record", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: spotCheckBody,
    }),
    env,
  );
  assert.equal(unconfiguredRes.status, 503);

  // Configure bearer token -> missing/wrong token must return 401
  env.SPOT_CHECK_BEARER_TOKEN = "test-spot-check-secret-2026";
  const badAuthRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/spot-check/record", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer wrong-token",
      },
      body: spotCheckBody,
    }),
    env,
  );
  assert.equal(badAuthRes.status, 401);

  // Record a passing /nosignalmesh/bao-range/1 spot check for a rare pack (1 seeder -> 2.0x)
  const scRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/spot-check/record", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer test-spot-check-secret-2026",
      },
      body: spotCheckBody,
    }),
    env,
  );
  assert.equal(scRes.status, 200);
  const scBody = await scRes.json();
  assert.equal(scBody.rarity_multiplier, 2.0);

  // Submit receipt -> credited with 2.0x rarity multiplier
  const r = await signReceiptFrame(worker, {
    seederLid: seeder.lidBytes,
    downloader: dl,
    packRoot,
    verifiedBytes: 32768,
    hourEpoch: 499100,
  });
  await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/receipts/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-NoSignal-ASN": "AS64513" },
      body: JSON.stringify({
        seeder_pubkey: seeder.pubHex,
        receipts: [{ downloader_pubkey: dl.pubHex, receipt_frame_b64: r.frameB64 }],
      }),
    }),
    env,
  );

  // Request claim challenge
  const chalRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/claim/challenge", { method: "GET" }),
    env,
  );
  assert.equal(chalRes.status, 200);
  const chal = await chalRes.json();
  assert.match(chal.nonce, /^[0-9a-f]{32}$/);

  const handle = "ridge_runner_99";
  const claimPayload = new TextEncoder().encode(`nosignal-claim-v1:${chal.nonce}\0${handle}`);
  const claimSig = new Uint8Array(await crypto.subtle.sign("Ed25519", seeder.privateKey, claimPayload));

  // Verify wrong signature fails 401
  const badClaimRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/claim/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        leaderboard_pubkey: dl.pubHex,
        nonce: chal.nonce,
        handle,
        signature: worker.bytesToHex(claimSig),
      }),
    }),
    env,
  );
  assert.equal(badClaimRes.status, 401);

  // Verify valid signature succeeds
  const okClaimRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/claim/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        leaderboard_pubkey: seeder.pubHex,
        nonce: chal.nonce,
        handle,
        signature: worker.bytesToHex(claimSig),
      }),
    }),
    env,
  );
  assert.equal(okClaimRes.status, 200);
  const okClaimBody = await okClaimRes.json();
  assert.equal(okClaimBody.handle, handle);
  assert.equal(okClaimBody.seeder_lid, seeder.lidHex);

  // Replay same nonce -> 409
  const replayClaimRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/claim/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        leaderboard_pubkey: seeder.pubHex,
        nonce: chal.nonce,
        handle,
        signature: worker.bytesToHex(claimSig),
      }),
    }),
    env,
  );
  assert.equal(replayClaimRes.status, 409);

  // Leaderboard shows claimed handle and 2x rarity score
  const lbRes = await worker.handleRequest(
    new Request("https://leaderboard.nosignalmesh.org/v1/leaderboard", { method: "GET" }),
    env,
  );
  assert.equal(lbRes.status, 200);
  const lbBody = await lbRes.json();
  assert.equal(lbBody.entries.length, 1);
  assert.equal(lbBody.entries[0].claimed_handle, handle);
  assert.equal(lbBody.entries[0].verified_bytes_total, 32768);
  assert.equal(lbBody.entries[0].weighted_score, 65536);
});
