-- Cloudflare D1 (SQLite) Schema for NoSignalMesh Seeder Leaderboard
-- Privacy invariant: zero raw IP addresses, zero EndpointIds, zero shipping PII.

CREATE TABLE IF NOT EXISTS seeders (
    seeder_lid TEXT PRIMARY KEY,
    leaderboard_pubkey TEXT NOT NULL UNIQUE,
    callsign TEXT NOT NULL,
    verified_bytes_total INTEGER NOT NULL DEFAULT 0,
    weighted_score REAL NOT NULL DEFAULT 0.0,
    unique_downloaders INTEGER NOT NULL DEFAULT 0,
    unique_asn_hmacs INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipts_dedup (
    seeder_lid TEXT NOT NULL,
    downloader_lid TEXT NOT NULL,
    pack_blake3_root TEXT NOT NULL,
    hour_epoch INTEGER NOT NULL,
    verified_bytes INTEGER NOT NULL,
    credited_bytes INTEGER NOT NULL,
    rarity_multiplier REAL NOT NULL DEFAULT 1.0,
    asn_hmac TEXT NOT NULL,
    receipt_sha256 TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (seeder_lid, downloader_lid, pack_blake3_root, hour_epoch)
);

CREATE INDEX IF NOT EXISTS idx_receipts_seeder_epoch
    ON receipts_dedup (seeder_lid, hour_epoch);

CREATE INDEX IF NOT EXISTS idx_receipts_asn_hmac
    ON receipts_dedup (asn_hmac, seeder_lid);

CREATE TABLE IF NOT EXISTS pack_caps (
    seeder_lid TEXT NOT NULL,
    downloader_lid TEXT NOT NULL,
    pack_blake3_root TEXT NOT NULL,
    pack_size_bytes INTEGER NOT NULL,
    credited_bytes_total INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (seeder_lid, downloader_lid, pack_blake3_root)
);

CREATE TABLE IF NOT EXISTS packs_catalog (
    pack_blake3_root TEXT PRIMARY KEY,
    pack_size_bytes INTEGER NOT NULL,
    verified_seeder_count INTEGER NOT NULL DEFAULT 1,
    rarity_multiplier REAL NOT NULL DEFAULT 1.0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bao_spot_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seeder_lid TEXT NOT NULL,
    pack_blake3_root TEXT NOT NULL,
    pack_size_bytes INTEGER NOT NULL,
    verified_seeder_count INTEGER NOT NULL DEFAULT 1,
    rarity_multiplier REAL NOT NULL DEFAULT 1.0,
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    alpn TEXT NOT NULL DEFAULT '/nosignalmesh/bao-range/1',
    checked_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_spot_checks_pack
    ON bao_spot_checks (pack_blake3_root, checked_at);

CREATE TABLE IF NOT EXISTS claim_challenges (
    nonce TEXT PRIMARY KEY,
    seeder_lid TEXT,
    expires_at_epoch INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0 CHECK (used IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claims (
    seeder_lid TEXT PRIMARY KEY,
    leaderboard_pubkey TEXT NOT NULL UNIQUE,
    handle TEXT NOT NULL UNIQUE,
    challenge_nonce TEXT NOT NULL,
    signature_hex TEXT NOT NULL,
    verified_at TEXT NOT NULL
);
