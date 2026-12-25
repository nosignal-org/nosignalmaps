/**
 * FieldNotes v2.0 Offline-First Local Store, Sanitizer & Signed Export/Import
 *
 * - IndexedDB primary storage with automatic `localStorage` / in-memory fallback
 * - Strict XSS/HTML/Markdown sanitization aligned with `terrazim/fieldnotes/security.py`
 * - Canonical `nosignal.fieldnotes.v2` event records with Ed25519 signatures + BLAKE3 `event_id`
 * - Signed `.fieldnotes.json` bundle export & verified import (rejects tampered signatures!)
 * - Optional Mission Slicer (`:8092`) `/api/fieldnotes` bidirectional sync
 */

import {
  bytesToHex,
  canonicalJsonBytes,
  ed25519SignBytes,
  ed25519VerifyBytes,
  hexToBytesStrict,
  loadOrCreateDeviceKeypair,
  signFieldNoteEvent,
  verifyFieldNoteEvent,
  type FieldNotesKeypair,
  type StorageLike,
} from './crypto';

export const FIELDNOTES_SCHEMA_V2 = 'nosignal.fieldnotes.v2';
export const FIELDNOTES_BUNDLE_SCHEMA = 'nosignal.fieldnotes.bundle.v2';
export const NON_SOLAS_NOTICE = 'Field Report — Verify Locally / Non-SOLAS';
export const DEFAULT_HAZARD_TTL_SECONDS = 7 * 86_400;
export const MAX_EVENT_PAYLOAD_BYTES = 8 * 1024;

export const FIELDNOTE_CATEGORIES = [
  'hazard',
  'water',
  'camp',
  'repeater',
  'trail',
  'marine',
  'note',
] as const;

export type FieldNoteCategory = (typeof FIELDNOTE_CATEGORIES)[number];
export type FieldNoteSeverity = 1 | 2 | 3 | 4 | 5;
export type FieldNoteDomain = 'backcountry' | 'overland' | 'marine' | 'ham' | 'general';

export const SEVERITY_TO_HAZARD_LABEL: Record<FieldNoteSeverity, string> = {
  1: 'info',
  2: 'caution',
  3: 'warning',
  4: 'danger',
  5: 'critical',
};

export interface FieldNoteEvent {
  schema: typeof FIELDNOTES_SCHEMA_V2;
  id: string;
  poi_id: string;
  event_id: string;
  record_type: 'hazard' | 'poi' | 'trail_report' | 'condition';
  domain: FieldNoteDomain;
  category: FieldNoteCategory;
  severity: FieldNoteSeverity;
  title: string;
  body_md: string;
  lat: number;
  lon: number;
  elevation: number | null;
  geohash: string;
  created_at: number;
  observed_at: number;
  ttl_seconds: number | null;
  license: string;
  source_feed_id: string;
  trust_tier: 'personal' | 'community' | 'curated' | 'official';
  author_pubkey: string;
  signature_alg: 'ed25519';
  signature: string;
  attributes: Record<string, unknown>;
  notice: string | null;
  parent_ids: string[];
  media: Array<Record<string, unknown>>;
}

export interface CreateFieldNoteInput {
  id?: string;
  title: string;
  category: FieldNoteCategory;
  severity?: number;
  lat: number;
  lon: number;
  elevation?: number | null;
  body_md?: string;
  body?: string;
  created_at?: number;
  ttl_seconds?: number | null;
  trust_tier?: 'personal' | 'community';
}

export interface FieldNoteFilter {
  category?: FieldNoteCategory | 'all';
  minSeverity?: number;
  query?: string;
}

export interface SignedFieldNotesBundle {
  schema: typeof FIELDNOTES_BUNDLE_SCHEMA;
  exported_at: number;
  author_pubkey: string;
  signature_alg: 'ed25519';
  signature: string;
  events: FieldNoteEvent[];
}

export interface ImportBundleResult {
  ok: boolean;
  imported: number;
  skippedDuplicates: number;
  rejected: number;
  errors: string[];
  bundleVerified: boolean;
}

export interface SyncServerResult {
  ok: boolean;
  pushed: number;
  pulled: number;
  errors: string[];
}

// ---------------------------------------------------------------------------
// Geohash Encoder (matches `terrazim/fieldnotes/schema.py::encode_geohash`)
// ---------------------------------------------------------------------------

const BASE32 = '0123456789bcdefghjkmnpqrstuvwxyz';

export function encodeGeohash(lat: number, lon: number, precision = 7): string {
  if (!Number.isFinite(lat) || lat < -90 || lat > 90) {
    throw new Error(`Latitude out of range: ${lat}`);
  }
  if (!Number.isFinite(lon) || lon < -180 || lon > 180) {
    throw new Error(`Longitude out of range: ${lon}`);
  }
  let latLo = -90.0;
  let latHi = 90.0;
  let lonLo = -180.0;
  let lonHi = 180.0;
  const bits = [16, 8, 4, 2, 1];
  let isLon = true;
  let bit = 0;
  let ch = 0;
  let out = '';
  while (out.length < precision) {
    if (isLon) {
      const mid = (lonLo + lonHi) / 2.0;
      if (lon >= mid) {
        ch |= bits[bit];
        lonLo = mid;
      } else {
        lonHi = mid;
      }
    } else {
      const mid = (latLo + latHi) / 2.0;
      if (lat >= mid) {
        ch |= bits[bit];
        latLo = mid;
      } else {
        latHi = mid;
      }
    }
    isLon = !isLon;
    if (bit < 4) {
      bit += 1;
    } else {
      out += BASE32[ch];
      bit = 0;
      ch = 0;
    }
  }
  return out;
}

// ---------------------------------------------------------------------------
// Strict HTML / XSS / Markdown Sanitizer (aligned with `security.py`)
// ---------------------------------------------------------------------------

const DANGEROUS_PATTERNS: Array<[string, RegExp]> = [
  ['script_tag', /<\s*\/?\s*script\b/i],
  ['html_tag', /<\s*\/?\s*[a-zA-Z][a-zA-Z0-9:-]*(\s+[^>]*)?>/s],
  ['javascript_uri', /\bjavascript\s*:/i],
  ['vbscript_uri', /\bvbscript\s*:/i],
  ['data_html_uri', /\bdata\s*:\s*text\/html/i],
  ['event_handler', /\bon[a-z]+\s*=/i],
  ['css_import', /@import\b/i],
  ['css_url', /\burl\s*\(/i],
  ['css_expression', /\bexpression\s*\(/i],
  ['remote_markdown_img', /!\[[^\]]*\]\(\s*(?:https?:)?\/\//i],
];

const DROP_SUBTREE_RE = /<\s*(script|style|iframe|object|embed|svg|math|noscript|template)\b[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi;
const ANY_HTML_TAG_RE = /<\s*\/?\s*[a-zA-Z!/?][^>]*>/g;
const REMOTE_MD_IMG_RE = /!\[[^\]]*\]\(\s*(?:https?:)?\/\/[^)]+\)/gi;
const MD_DANGEROUS_LINK_RE = /\[([^\]]*)\]\(\s*(?:javascript|vbscript|data\s*:\s*text\/html)[^)]*\)/gi;
const BAD_SCHEME_RE = /\b(?:javascript|vbscript)\s*:\s*[^\s)\]>]*/gi;
const DATA_HTML_RE = /\bdata\s*:\s*text\/html[^\s)\]>]*/gi;
const EVENT_HANDLER_RE = /\bon[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi;

export function validateSafeMarkdown(text: string): { ok: boolean; findings: string[] } {
  const findings: string[] = [];
  for (const [name, re] of DANGEROUS_PATTERNS) {
    if (re.test(text)) findings.push(name);
  }
  return { ok: findings.length === 0, findings };
}

function stripHtmlFixpoint(raw: string, maxPasses = 5): string {
  let current = raw;
  for (let i = 0; i < maxPasses; i += 1) {
    let next = current.replace(DROP_SUBTREE_RE, '');
    next = next.replace(ANY_HTML_TAG_RE, '');
    // Strip unclosed angle brackets (e.g. `<img src=x onerror=1`)
    next = next.replace(/<[^>]*$/, '');
    next = next.replace(/[<>]/g, '');
    if (next === current) break;
    current = next;
  }
  return current;
}

export function sanitizeFieldNoteText(text: string): string {
  if (typeof text !== 'string') return '';
  let cleaned = text.replace(REMOTE_MD_IMG_RE, '');
  cleaned = stripHtmlFixpoint(cleaned);
  cleaned = cleaned.replace(MD_DANGEROUS_LINK_RE, '$1');
  cleaned = cleaned.replace(BAD_SCHEME_RE, '');
  cleaned = cleaned.replace(DATA_HTML_RE, '');
  cleaned = cleaned.replace(EVENT_HANDLER_RE, '');
  cleaned = cleaned.replace(/@import\b[^;\n]*;?/gi, '');
  cleaned = cleaned.replace(/\bexpression\s*\([^)]*\)/gi, '');
  cleaned = cleaned.replace(/\burl\s*\([^)]*\)/gi, '');
  if (cleaned.includes('<') || cleaned.includes('>')) {
    cleaned = stripHtmlFixpoint(cleaned);
  }
  return cleaned.trim();
}

export function mapCategoryToDomain(category: FieldNoteCategory): FieldNoteDomain {
  switch (category) {
    case 'marine':
      return 'marine';
    case 'repeater':
      return 'ham';
    case 'camp':
      return 'overland';
    case 'water':
    case 'trail':
      return 'backcountry';
    case 'hazard':
    case 'note':
    default:
      return 'general';
  }
}

export function normalizeCategory(raw: unknown): FieldNoteCategory {
  const s = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  if ((FIELDNOTE_CATEGORIES as readonly string[]).includes(s)) {
    return s as FieldNoteCategory;
  }
  return 'note';
}

export function normalizeSeverity(raw: unknown): FieldNoteSeverity {
  const n = Math.round(Number(raw));
  if (!Number.isFinite(n)) return 2;
  if (n <= 1) return 1;
  if (n >= 5) return 5;
  return n as FieldNoteSeverity;
}

function generateNoteId(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === 'function') {
    return `fn_${c.randomUUID().replace(/-/g, '').slice(0, 16)}`;
  }
  const bytes = new Uint8Array(8);
  c?.getRandomValues?.(bytes);
  return `fn_${bytesToHex(bytes)}`;
}

// ---------------------------------------------------------------------------
// Storage Backends: IndexedDB (browser) + localStorage/Memory Fallback
// ---------------------------------------------------------------------------

interface NotePersistenceBackend {
  loadAll(): Promise<FieldNoteEvent[]>;
  put(note: FieldNoteEvent): Promise<void>;
  remove(id: string): Promise<void>;
  clear(): Promise<void>;
}

const IDB_NAME = 'nosignal_fieldnotes_v2';
const IDB_STORE = 'notes';
const LS_NOTES_KEY = 'nosignal.fieldnotes.notes.v2';

class IndexedDbBackend implements NotePersistenceBackend {
  private dbPromise: Promise<IDBDatabase> | null = null;

  private open(): Promise<IDBDatabase> {
    if (this.dbPromise) return this.dbPromise;
    this.dbPromise = new Promise((resolve, reject) => {
      const req = indexedDB.open(IDB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(IDB_STORE)) {
          db.createObjectStore(IDB_STORE, { keyPath: 'id' });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error ?? new Error('IndexedDB open failed'));
    });
    return this.dbPromise;
  }

  async loadAll(): Promise<FieldNoteEvent[]> {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, 'readonly');
      const req = tx.objectStore(IDB_STORE).getAll();
      req.onsuccess = () => resolve((req.result as FieldNoteEvent[]) ?? []);
      req.onerror = () => reject(req.error ?? new Error('IndexedDB getAll failed'));
    });
  }

  async put(note: FieldNoteEvent): Promise<void> {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, 'readwrite');
      tx.objectStore(IDB_STORE).put(note);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error ?? new Error('IndexedDB put failed'));
    });
  }

  async remove(id: string): Promise<void> {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, 'readwrite');
      tx.objectStore(IDB_STORE).delete(id);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error ?? new Error('IndexedDB delete failed'));
    });
  }

  async clear(): Promise<void> {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, 'readwrite');
      tx.objectStore(IDB_STORE).clear();
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error ?? new Error('IndexedDB clear failed'));
    });
  }
}

class LocalStorageBackend implements NotePersistenceBackend {
  private readonly storage: StorageLike;
  private readonly key: string;

  constructor(storage: StorageLike, key = LS_NOTES_KEY) {
    this.storage = storage;
    this.key = key;
  }

  async loadAll(): Promise<FieldNoteEvent[]> {
    try {
      const raw = this.storage.getItem(this.key);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? (parsed as FieldNoteEvent[]) : [];
    } catch {
      return [];
    }
  }

  private saveAll(notes: FieldNoteEvent[]): void {
    this.storage.setItem(this.key, JSON.stringify(notes));
  }

  async put(note: FieldNoteEvent): Promise<void> {
    const all = await this.loadAll();
    const idx = all.findIndex((n) => n.id === note.id);
    if (idx >= 0) all[idx] = note;
    else all.push(note);
    this.saveAll(all);
  }

  async remove(id: string): Promise<void> {
    const all = await this.loadAll();
    this.saveAll(all.filter((n) => n.id !== id));
  }

  async clear(): Promise<void> {
    this.storage.removeItem(this.key);
  }
}

class MemoryStorage implements StorageLike {
  private map = new Map<string, string>();
  getItem(k: string): string | null {
    return this.map.has(k) ? this.map.get(k)! : null;
  }
  setItem(k: string, v: string): void {
    this.map.set(k, v);
  }
  removeItem(k: string): void {
    this.map.delete(k);
  }
}

export interface FieldNotesStoreOptions {
  storage?: StorageLike;
  preferLocalStorage?: boolean;
  keypair?: FieldNotesKeypair;
  fetchImpl?: typeof fetch;
}

// ---------------------------------------------------------------------------
// FieldNotesStore (Offline-First CRUD + Signed Export/Import + API Sync)
// ---------------------------------------------------------------------------

export class FieldNotesStore {
  private backend: NotePersistenceBackend;
  private readonly storage: StorageLike;
  private keypair: FieldNotesKeypair | null;
  private readonly fetchImpl: typeof fetch | null;

  constructor(opts: FieldNotesStoreOptions = {}) {
    this.storage = opts.storage ?? this.resolveLocalStorage();
    this.keypair = opts.keypair ?? null;
    this.fetchImpl = opts.fetchImpl ?? (typeof fetch === 'function' ? fetch.bind(globalThis) : null);

    if (!opts.preferLocalStorage && typeof indexedDB !== 'undefined') {
      this.backend = new IndexedDbBackend();
    } else {
      this.backend = new LocalStorageBackend(this.storage);
    }
  }

  private resolveLocalStorage(): StorageLike {
    try {
      if (typeof globalThis.localStorage !== 'undefined' && globalThis.localStorage !== null) {
        return globalThis.localStorage;
      }
    } catch {
      // ignore
    }
    return new MemoryStorage();
  }

  private async runWithFallback<T>(fn: (b: NotePersistenceBackend) => Promise<T>): Promise<T> {
    try {
      return await fn(this.backend);
    } catch {
      if (this.backend instanceof IndexedDbBackend) {
        this.backend = new LocalStorageBackend(this.storage);
        return fn(this.backend);
      }
      throw new Error('FieldNotes storage operation failed.');
    }
  }

  async getKeypair(): Promise<FieldNotesKeypair> {
    if (!this.keypair) {
      this.keypair = await loadOrCreateDeviceKeypair(this.storage);
    }
    return this.keypair;
  }

  async createNote(input: CreateFieldNoteInput): Promise<FieldNoteEvent> {
    const kp = await this.getKeypair();
    const title = sanitizeFieldNoteText(input.title ?? '');
    if (!title) {
      throw new Error('Note title is required (and cannot contain only unsafe HTML).');
    }
    const rawBody = input.body_md ?? input.body ?? '';
    const bodyMd = sanitizeFieldNoteText(rawBody);
    const category = normalizeCategory(input.category);
    const severity = normalizeSeverity(input.severity ?? 2);
    const lat = Number(input.lat);
    const lon = Number(input.lon);
    if (!Number.isFinite(lat) || lat < -90 || lat > 90 || !Number.isFinite(lon) || lon < -180 || lon > 180) {
      throw new Error('Valid latitude (-90..90) and longitude (-180..180) are required.');
    }
    const elevVal =
      input.elevation === null || input.elevation === undefined || Number.isNaN(Number(input.elevation))
        ? null
        : Math.round(Number(input.elevation) * 10) / 10;

    const nowSec =
      typeof input.created_at === 'number' && Number.isFinite(input.created_at)
        ? Math.floor(input.created_at)
        : Math.floor(Date.now() / 1000);

    const id = input.id?.trim() || generateNoteId();
    const isHazard = category === 'hazard';
    const recordType: FieldNoteEvent['record_type'] = isHazard
      ? 'hazard'
      : category === 'trail'
        ? 'trail_report'
        : 'poi';

    const attributes: Record<string, unknown> = {
      severity_level: severity,
    };
    if (isHazard) {
      attributes.severity = SEVERITY_TO_HAZARD_LABEL[severity];
    }
    if (elevVal !== null) {
      attributes.elevation_m = elevVal;
    }

    const unsigned = {
      schema: FIELDNOTES_SCHEMA_V2 as typeof FIELDNOTES_SCHEMA_V2,
      id,
      poi_id: id,
      record_type: recordType,
      domain: mapCategoryToDomain(category),
      category,
      severity,
      title,
      body_md: bodyMd,
      lat: Math.round(lat * 1_000_000) / 1_000_000,
      lon: Math.round(lon * 1_000_000) / 1_000_000,
      elevation: elevVal,
      geohash: encodeGeohash(lat, lon, 7),
      created_at: nowSec,
      observed_at: nowSec,
      ttl_seconds: isHazard ? (input.ttl_seconds ?? DEFAULT_HAZARD_TTL_SECONDS) : (input.ttl_seconds ?? null),
      license: 'CC0-1.0',
      source_feed_id: 'local',
      trust_tier: input.trust_tier ?? 'community',
      attributes,
      notice: isHazard ? NON_SOLAS_NOTICE : null,
      parent_ids: [] as string[],
      media: [] as Array<Record<string, unknown>>,
    };

    const signed = (await signFieldNoteEvent(unsigned, kp)) as FieldNoteEvent;
    const payloadBytes = canonicalJsonBytes(signed).length;
    if (payloadBytes > MAX_EVENT_PAYLOAD_BYTES) {
      throw new Error(`FieldNote exceeds ${MAX_EVENT_PAYLOAD_BYTES} byte payload cap (${payloadBytes} bytes).`);
    }
    await this.runWithFallback((b) => b.put(signed));
    return signed;
  }

  async updateNote(
    id: string,
    patch: Partial<Pick<CreateFieldNoteInput, 'title' | 'category' | 'severity' | 'lat' | 'lon' | 'elevation' | 'body_md' | 'body'>>,
  ): Promise<FieldNoteEvent> {
    const existing = await this.getNote(id);
    if (!existing) {
      throw new Error(`FieldNote not found: ${id}`);
    }
    return this.createNote({
      id: existing.id,
      title: patch.title ?? existing.title,
      category: patch.category ?? existing.category,
      severity: patch.severity ?? existing.severity,
      lat: patch.lat ?? existing.lat,
      lon: patch.lon ?? existing.lon,
      elevation: patch.elevation !== undefined ? patch.elevation : existing.elevation,
      body_md: patch.body_md ?? patch.body ?? existing.body_md,
      ttl_seconds: existing.ttl_seconds,
    });
  }

  async getNote(id: string): Promise<FieldNoteEvent | null> {
    const all = await this.runWithFallback((b) => b.loadAll());
    return all.find((n) => n.id === id || n.event_id === id) ?? null;
  }

  async deleteNote(id: string): Promise<boolean> {
    const existing = await this.getNote(id);
    if (!existing) return false;
    await this.runWithFallback((b) => b.remove(existing.id));
    return true;
  }

  async clearAll(): Promise<void> {
    await this.runWithFallback((b) => b.clear());
  }

  async listNotes(filter: FieldNoteFilter = {}): Promise<FieldNoteEvent[]> {
    const all = await this.runWithFallback((b) => b.loadAll());
    const q = (filter.query ?? '').trim().toLowerCase();
    const minSev = filter.minSeverity ?? 1;
    const cat = filter.category ?? 'all';
    return all
      .filter((n) => {
        if (cat !== 'all' && n.category !== cat) return false;
        if ((n.severity ?? 1) < minSev) return false;
        if (q) {
          const hay = `${n.title} ${n.body_md} ${n.category} ${n.geohash}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .sort((a, b) => (b.created_at ?? b.observed_at ?? 0) - (a.created_at ?? a.observed_at ?? 0));
  }

  async exportSignedBundle(filter?: FieldNoteFilter): Promise<SignedFieldNotesBundle> {
    const kp = await this.getKeypair();
    const events = await this.listNotes(filter);
    const unsignedBundle = {
      schema: FIELDNOTES_BUNDLE_SCHEMA as typeof FIELDNOTES_BUNDLE_SCHEMA,
      exported_at: Math.floor(Date.now() / 1000),
      author_pubkey: kp.publicKeyHex,
      signature_alg: 'ed25519' as const,
      events,
    };
    const seedBytes = hexToBytesStrict(kp.seedHex, 32);
    if (!seedBytes) throw new Error('Invalid device seed.');
    const sigBytes = await ed25519SignBytes(seedBytes, canonicalJsonBytes(unsignedBundle));
    return {
      ...unsignedBundle,
      signature: bytesToHex(sigBytes),
    };
  }

  async importSignedBundle(rawJson: string | Record<string, unknown>): Promise<ImportBundleResult> {
    const errors: string[] = [];
    let parsed: unknown;
    try {
      parsed = typeof rawJson === 'string' ? JSON.parse(rawJson) : rawJson;
    } catch (err) {
      return {
        ok: false,
        imported: 0,
        skippedDuplicates: 0,
        rejected: 0,
        errors: [`Malformed JSON: ${err instanceof Error ? err.message : String(err)}`],
        bundleVerified: false,
      };
    }

    let rawEvents: unknown[] = [];
    let bundleVerified = false;

    if (Array.isArray(parsed)) {
      rawEvents = parsed;
    } else if (parsed && typeof parsed === 'object') {
      const obj = parsed as Record<string, unknown>;
      if (Array.isArray(obj.events)) {
        // Verify bundle-level Ed25519 envelope signature when present
        if (obj.signature !== undefined || obj.schema === FIELDNOTES_BUNDLE_SCHEMA) {
          const pubBytes = hexToBytesStrict(String(obj.author_pubkey ?? ''), 32);
          const sigBytes = hexToBytesStrict(String(obj.signature ?? ''), 64);
          if (!pubBytes || !sigBytes || obj.signature_alg !== 'ed25519') {
            return {
              ok: false,
              imported: 0,
              skippedDuplicates: 0,
              rejected: obj.events.length,
              errors: ['Bundle Ed25519 signature envelope is missing or malformed.'],
              bundleVerified: false,
            };
          }
          const unsignedBundle = { ...obj };
          delete unsignedBundle.signature;
          const validBundle = await ed25519VerifyBytes(
            pubBytes,
            canonicalJsonBytes(unsignedBundle),
            sigBytes,
          );
          if (!validBundle) {
            return {
              ok: false,
              imported: 0,
              skippedDuplicates: 0,
              rejected: obj.events.length,
              errors: ['Bundle Ed25519 signature verification failed (tampered bundle rejected).'],
              bundleVerified: false,
            };
          }
          bundleVerified = true;
        }
        rawEvents = obj.events;
      } else if (typeof obj.event_id === 'string' && typeof obj.signature === 'string') {
        rawEvents = [obj];
      } else {
        return {
          ok: false,
          imported: 0,
          skippedDuplicates: 0,
          rejected: 0,
          errors: ['Unrecognized FieldNotes payload format.'],
          bundleVerified: false,
        };
      }
    } else {
      return {
        ok: false,
        imported: 0,
        skippedDuplicates: 0,
        rejected: 0,
        errors: ['FieldNotes payload must be a JSON object or array.'],
        bundleVerified: false,
      };
    }

    const existing = await this.runWithFallback((b) => b.loadAll());
    const seenEventIds = new Set(existing.map((e) => e.event_id));
    let imported = 0;
    let skippedDuplicates = 0;
    let rejected = 0;

    for (let i = 0; i < rawEvents.length; i += 1) {
      const candidate = rawEvents[i];
      if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) {
        rejected += 1;
        errors.push(`events[${i}]: not an object`);
        continue;
      }
      const ev = candidate as Record<string, unknown>;
      // 1. Payload size cap (8 KiB)
      if (canonicalJsonBytes(ev).length > MAX_EVENT_PAYLOAD_BYTES) {
        rejected += 1;
        errors.push(`events[${i}]: exceeds 8 KiB payload limit`);
        continue;
      }
      // 2. Cryptographic BLAKE3 event_id + Ed25519 signature verification FIRST (fail closed)
      const sigRes = await verifyFieldNoteEvent(ev);
      if (!sigRes.ok) {
        rejected += 1;
        errors.push(`events[${i}]: ${sigRes.reason}`);
        continue;
      }
      // 3. Reject unsafe HTML/XSS payloads in signed title/body_md
      const titleCheck = validateSafeMarkdown(String(ev.title ?? ''));
      const bodyCheck = validateSafeMarkdown(String(ev.body_md ?? ''));
      if (!titleCheck.ok || !bodyCheck.ok) {
        rejected += 1;
        errors.push(
          `events[${i}]: unsafe HTML/Markdown (${[...titleCheck.findings, ...bodyCheck.findings].join(',')})`,
        );
        continue;
      }
      // 4. Reject personal tracks
      const srcFeed = String(ev.source_feed_id ?? '').toLowerCase();
      if (srcFeed.includes('personal_tracks')) {
        rejected += 1;
        errors.push(`events[${i}]: personal_tracks_forbidden`);
        continue;
      }
      // 5. Coordinate bounds check
      const lat = Number(ev.lat);
      const lon = Number(ev.lon);
      if (!Number.isFinite(lat) || lat < -90 || lat > 90 || !Number.isFinite(lon) || lon < -180 || lon > 180) {
        rejected += 1;
        errors.push(`events[${i}]: invalid lat/lon`);
        continue;
      }

      if (seenEventIds.has(sigRes.eventId!)) {
        skippedDuplicates += 1;
        continue;
      }

      const normalized: FieldNoteEvent = {
        ...(ev as unknown as FieldNoteEvent),
        id: typeof ev.id === 'string' && ev.id ? ev.id : sigRes.eventId!.slice(0, 16),
        poi_id: typeof ev.poi_id === 'string' && ev.poi_id ? ev.poi_id : String(ev.id ?? sigRes.eventId!.slice(0, 16)),
        category: normalizeCategory(ev.category),
        severity: normalizeSeverity(ev.severity ?? 2),
        created_at: Number(ev.created_at ?? ev.observed_at ?? Math.floor(Date.now() / 1000)),
        observed_at: Number(ev.observed_at ?? ev.created_at ?? Math.floor(Date.now() / 1000)),
        elevation:
          ev.elevation === null || ev.elevation === undefined || Number.isNaN(Number(ev.elevation))
            ? null
            : Number(ev.elevation),
      };

      await this.runWithFallback((b) => b.put(normalized));
      seenEventIds.add(sigRes.eventId!);
      imported += 1;
    }

    return {
      ok: rejected === 0,
      imported,
      skippedDuplicates,
      rejected,
      errors,
      bundleVerified,
    };
  }

  async syncWithServer(serverBaseUrl: string): Promise<SyncServerResult> {
    if (!this.fetchImpl) {
      return { ok: false, pushed: 0, pulled: 0, errors: ['Fetch unavailable in this runtime.'] };
    }
    const base = serverBaseUrl.trim().replace(/\/+$/, '');
    if (!base) {
      return { ok: false, pushed: 0, pulled: 0, errors: ['Mission Slicer server URL is empty.'] };
    }

    const errors: string[] = [];
    let pushed = 0;
    let pulled = 0;

    // 1. Push local signed bundle
    try {
      const localNotes = await this.listNotes();
      if (localNotes.length > 0) {
        const bundle = await this.exportSignedBundle();
        const resp = await this.fetchImpl(`${base}/api/fieldnotes`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(bundle),
        });
        if (!resp.ok) {
          errors.push(`Push failed: HTTP ${resp.status}`);
        } else {
          const resJson = (await resp.json()) as { accepted?: number };
          pushed = Number(resJson.accepted ?? 0);
        }
      }
    } catch (err) {
      errors.push(`Push error: ${err instanceof Error ? err.message : String(err)}`);
    }

    // 2. Pull remote verified notes
    try {
      const resp = await this.fetchImpl(`${base}/api/fieldnotes`, {
        method: 'GET',
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) {
        errors.push(`Pull failed: HTTP ${resp.status}`);
      } else {
        const data = (await resp.json()) as { notes?: unknown[]; events?: unknown[] };
        const incoming = Array.isArray(data.notes)
          ? data.notes
          : Array.isArray(data.events)
            ? data.events
            : [];
        if (incoming.length > 0) {
          const imp = await this.importSignedBundle({ events: incoming });
          pulled = imp.imported;
          if (imp.errors.length > 0) {
            errors.push(...imp.errors);
          }
        }
      }
    } catch (err) {
      errors.push(`Pull error: ${err instanceof Error ? err.message : String(err)}`);
    }

    return { ok: errors.length === 0, pushed, pulled, errors };
  }
}
