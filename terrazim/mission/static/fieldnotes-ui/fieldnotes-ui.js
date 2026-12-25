/**
 * FieldNotes v2.0 Desktop Lazy-Loaded Extension
 * Served same-origin at /api/catalog/fieldnotes-ui.js (0 B added to viewer/dist/)
 * Strict CSP safe: zero external URLs, zero eval/Function, zero inline handlers,
 * DOM-only rendering via textContent.
 */

const SCHEMA_V2 = 'nosignal.fieldnotes.v2';
const BUNDLE_SCHEMA = 'nosignal.fieldnotes.bundle.v2';
const NON_SOLAS = 'Field Report — Verify Locally / Non-SOLAS';
const KEY_STORAGE = 'nosignal.fieldnotes.desktop_key.v2';
const CACHE_STORAGE = 'nosignal.fieldnotes.desktop_cache.v2';
const CATEGORIES = ['hazard', 'water', 'camp', 'repeater', 'trail', 'marine', 'note'];
const SEV_LABELS = { 1: 'info', 2: 'caution', 3: 'warning', 4: 'danger', 5: 'critical' };
const UNSIGNED_SKIP = new Set(['event_id', 'signature', 'clock_skewed', 'ingested_at']);

const PKCS8_PREFIX = new Uint8Array([
  0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20,
]);
const SPKI_PREFIX = new Uint8Array([
  0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
]);

function bytesToHex(bytes) {
  let out = '';
  for (let i = 0; i < bytes.length; i += 1) out += bytes[i].toString(16).padStart(2, '0');
  return out;
}

function hexToBytes(hex, expectedLen) {
  if (typeof hex !== 'string') return null;
  const s = hex.trim().toLowerCase();
  if (!s || s.length % 2 !== 0 || !/^[0-9a-f]+$/.test(s)) return null;
  if (expectedLen !== undefined && s.length !== expectedLen * 2) return null;
  const out = new Uint8Array(s.length / 2);
  for (let i = 0; i < out.length; i += 1) out[i] = parseInt(s.slice(i * 2, i * 2 + 2), 16);
  return out;
}

function concatBytes(...parts) {
  const total = parts.reduce((n, p) => n + p.length, 0);
  const out = new Uint8Array(total);
  let off = 0;
  for (const p of parts) {
    out.set(p, off);
    off += p.length;
  }
  return out;
}

function b64UrlToBytes(b64u) {
  const padded = b64u.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((b64u.length + 3) % 4);
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

function canonicalize(v) {
  if (v === null || typeof v !== 'object') return v;
  if (Array.isArray(v)) return v.map(canonicalize);
  const out = {};
  for (const k of Object.keys(v).sort()) {
    if (v[k] !== undefined) out[k] = canonicalize(v[k]);
  }
  return out;
}

function canonicalJsonBytes(obj) {
  return new TextEncoder().encode(JSON.stringify(canonicalize(obj)));
}

function unsignedBody(ev) {
  const out = {};
  for (const [k, v] of Object.entries(ev)) {
    if (!UNSIGNED_SKIP.has(k) && v !== undefined) out[k] = v;
  }
  return out;
}

// Compact pure-JS BLAKE3 (256-bit)
const B3_IV = new Uint32Array([
  0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
  0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
]);
const B3_PERM = [2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8];

function rotr32(x, n) {
  return ((x >>> n) | (x << (32 - n))) >>> 0;
}

function b3G(s, a, b, c, d, mx, my) {
  s[a] = (s[a] + s[b] + mx) >>> 0;
  s[d] = rotr32(s[d] ^ s[a], 16);
  s[c] = (s[c] + s[d]) >>> 0;
  s[b] = rotr32(s[b] ^ s[c], 12);
  s[a] = (s[a] + s[b] + my) >>> 0;
  s[d] = rotr32(s[d] ^ s[a], 8);
  s[c] = (s[c] + s[d]) >>> 0;
  s[b] = rotr32(s[b] ^ s[c], 7);
}

function b3Compress(cv, blockWords, counter, blockLen, flags) {
  const s = new Uint32Array(16);
  s.set(cv.subarray(0, 8), 0);
  s[8] = B3_IV[0];
  s[9] = B3_IV[1];
  s[10] = B3_IV[2];
  s[11] = B3_IV[3];
  s[12] = counter >>> 0;
  s[13] = Math.floor(counter / 0x100000000) >>> 0;
  s[14] = blockLen >>> 0;
  s[15] = flags >>> 0;
  let m = new Uint32Array(blockWords);
  for (let r = 0; r < 7; r += 1) {
    b3G(s, 0, 4, 8, 12, m[0], m[1]);
    b3G(s, 1, 5, 9, 13, m[2], m[3]);
    b3G(s, 2, 6, 10, 14, m[4], m[5]);
    b3G(s, 3, 7, 11, 15, m[6], m[7]);
    b3G(s, 0, 5, 10, 15, m[8], m[9]);
    b3G(s, 1, 6, 11, 12, m[10], m[11]);
    b3G(s, 2, 7, 8, 13, m[12], m[13]);
    b3G(s, 3, 4, 9, 14, m[14], m[15]);
    if (r < 6) {
      const next = new Uint32Array(16);
      for (let i = 0; i < 16; i += 1) next[i] = m[B3_PERM[i]];
      m = next;
    }
  }
  for (let i = 0; i < 8; i += 1) {
    s[i] = (s[i] ^ s[i + 8]) >>> 0;
    s[i + 8] = (s[i + 8] ^ cv[i]) >>> 0;
  }
  return s;
}

function bytesToWordsLE(bytes, off, len) {
  const w = new Uint32Array(16);
  for (let i = 0; i < len; i += 1) w[i >>> 2] |= bytes[off + i] << ((i & 3) * 8);
  return w;
}

function blake3Hex(data) {
  const stack = [];
  let offset = 0;
  let counter = 0;
  const chunkOut = (start, len, cnt) => {
    let cv = new Uint32Array(B3_IV);
    if (len === 0) return { cv, bw: new Uint32Array(16), cnt, len: 0, fl: 3 };
    let p = 0;
    let bc = 0;
    while (len - p > 64) {
      cv = b3Compress(cv, bytesToWordsLE(data, start + p, 64), cnt, 64, bc === 0 ? 1 : 0).subarray(0, 8);
      p += 64;
      bc += 1;
    }
    const rem = len - p;
    return { cv, bw: bytesToWordsLE(data, start + p, rem), cnt, len: rem, fl: (bc === 0 ? 1 : 0) | 2 };
  };
  const parentOut = (l, r) => {
    const bw = new Uint32Array(16);
    bw.set(l.subarray(0, 8), 0);
    bw.set(r.subarray(0, 8), 8);
    return { cv: new Uint32Array(B3_IV), bw, cnt: 0, len: 64, fl: 4 };
  };
  const cvOf = (o) => b3Compress(o.cv, o.bw, o.cnt, o.len, o.fl).subarray(0, 8);

  let cur;
  if (data.length === 0) {
    cur = chunkOut(0, 0, 0);
  } else {
    while (offset < data.length) {
      const cl = Math.min(1024, data.length - offset);
      const out = chunkOut(offset, cl, counter);
      offset += cl;
      if (offset === data.length) {
        cur = out;
        break;
      }
      let cv = cvOf(out);
      let tc = counter + 1;
      while ((tc & 1) === 0) {
        cv = cvOf(parentOut(stack.pop(), cv));
        tc >>>= 1;
      }
      stack.push(cv);
      counter += 1;
    }
  }
  while (stack.length > 0) {
    cur = parentOut(stack.pop(), cvOf(cur));
  }
  const root = b3Compress(cur.cv, cur.bw, cur.cnt, cur.len, cur.fl | 8);
  const out = new Uint8Array(32);
  for (let i = 0; i < 8; i += 1) {
    out[i * 4] = root[i] & 0xff;
    out[i * 4 + 1] = (root[i] >>> 8) & 0xff;
    out[i * 4 + 2] = (root[i] >>> 16) & 0xff;
    out[i * 4 + 3] = (root[i] >>> 24) & 0xff;
  }
  return bytesToHex(out);
}

// Pure-JS BigInt RFC 8032 Ed25519 fallback
const ED_P = (1n << 255n) - 19n;
const ED_L = (1n << 252n) + 27742317777372353535851937790883648493n;
const mod = (a, m) => {
  const r = a % m;
  return r >= 0n ? r : r + m;
};
const modPow = (b, e, m) => {
  let res = 1n;
  let base = mod(b, m);
  let exp = e;
  while (exp > 0n) {
    if (exp & 1n) res = (res * base) % m;
    base = (base * base) % m;
    exp >>= 1n;
  }
  return res;
};
const modPInv = (x) => modPow(x, ED_P - 2n, ED_P);
const ED_D = mod(-121665n * modPInv(121666n), ED_P);
const ED_SQRT_M1 = modPow(2n, (ED_P - 1n) / 4n, ED_P);
const recoverX = (y, sign) => {
  if (y >= ED_P) return null;
  const y2 = (y * y) % ED_P;
  const x2 = mod((y2 - 1n) * modPInv(mod(ED_D * y2 + 1n, ED_P)), ED_P);
  if (x2 === 0n) return sign === 0n ? 0n : null;
  let x = modPow(x2, (ED_P + 3n) / 8n, ED_P);
  if (mod(x * x - x2, ED_P) !== 0n) x = (x * ED_SQRT_M1) % ED_P;
  if (mod(x * x - x2, ED_P) !== 0n) return null;
  if ((x & 1n) !== sign) x = ED_P - x;
  return x;
};
const ED_BY = (4n * modPInv(5n)) % ED_P;
const ED_BX = recoverX(ED_BY, 0n);
const ED_BASE = [ED_BX, ED_BY, 1n, (ED_BX * ED_BY) % ED_P];
const ED_NEUTRAL = [0n, 1n, 1n, 0n];
const pAdd = (p, q) => {
  const a = mod((p[1] - p[0]) * (q[1] - q[0]), ED_P);
  const b = mod((p[1] + p[0]) * (q[1] + q[0]), ED_P);
  const c = mod(2n * p[3] * q[3] * ED_D, ED_P);
  const d = mod(2n * p[2] * q[2], ED_P);
  const e = mod(b - a, ED_P);
  const f = mod(d - c, ED_P);
  const g = mod(d + c, ED_P);
  const h = mod(b + a, ED_P);
  return [(e * f) % ED_P, (g * h) % ED_P, (f * g) % ED_P, (e * h) % ED_P];
};
const pEq = (p, q) => mod(p[0] * q[2] - q[0] * p[2], ED_P) === 0n && mod(p[1] * q[2] - q[1] * p[2], ED_P) === 0n;
const pMul = (s, p) => {
  let r0 = ED_NEUTRAL;
  let r1 = p;
  for (let i = 255; i >= 0; i -= 1) {
    if ((s >> BigInt(i)) & 1n) {
      r0 = pAdd(r0, r1);
      r1 = pAdd(r1, r1);
    } else {
      r1 = pAdd(r0, r1);
      r0 = pAdd(r0, r0);
    }
  }
  return r0;
};
const b2bi = (b) => {
  let v = 0n;
  for (let i = b.length - 1; i >= 0; i -= 1) v = (v << 8n) | BigInt(b[i]);
  return v;
};
const bi2b = (v, n) => {
  const out = new Uint8Array(n);
  let cur = v;
  for (let i = 0; i < n; i += 1) {
    out[i] = Number(cur & 0xffn);
    cur >>= 8n;
  }
  return out;
};
const pCompress = (p) => {
  const zi = modPInv(p[2]);
  const x = (p[0] * zi) % ED_P;
  const y = (p[1] * zi) % ED_P;
  return bi2b(y | ((x & 1n) << 255n), 32);
};
const pDecompress = (b) => {
  if (b.length !== 32) return null;
  let y = b2bi(b);
  const sign = y >> 255n;
  y &= (1n << 255n) - 1n;
  const x = recoverX(y, sign);
  return x === null ? null : [x, y, 1n, (x * y) % ED_P];
};
const sha512 = async (d) => new Uint8Array(await crypto.subtle.digest('SHA-512', d));

async function ed25519PubFromSeed(seed) {
  try {
    const pk = await crypto.subtle.importKey('pkcs8', concatBytes(PKCS8_PREFIX, seed), { name: 'Ed25519' }, true, ['sign']);
    const jwk = await crypto.subtle.exportKey('jwk', pk);
    if (jwk && typeof jwk.x === 'string') {
      const raw = b64UrlToBytes(jwk.x);
      if (raw.length === 32) return raw;
    }
  } catch { /* fallback below */ }
  const h = await sha512(seed);
  h[0] &= 248;
  h[31] &= 127;
  h[31] |= 64;
  return pCompress(pMul(b2bi(h.subarray(0, 32)), ED_BASE));
}

async function ed25519Sign(seed, msg) {
  try {
    const pk = await crypto.subtle.importKey('pkcs8', concatBytes(PKCS8_PREFIX, seed), { name: 'Ed25519' }, false, ['sign']);
    return new Uint8Array(await crypto.subtle.sign({ name: 'Ed25519' }, pk, msg));
  } catch { /* fallback below */ }
  const h = await sha512(seed);
  h[0] &= 248;
  h[31] &= 127;
  h[31] |= 64;
  const a = b2bi(h.subarray(0, 32));
  const prefix = h.subarray(32, 64);
  const pub = pCompress(pMul(a, ED_BASE));
  const r = mod(b2bi(await sha512(concatBytes(prefix, msg))), ED_L);
  const rBytes = pCompress(pMul(r, ED_BASE));
  const k = mod(b2bi(await sha512(concatBytes(rBytes, pub, msg))), ED_L);
  const s = mod(r + k * a, ED_L);
  return concatBytes(rBytes, bi2b(s, 32));
}

async function ed25519Verify(pub, msg, sig) {
  if (pub.length !== 32 || sig.length !== 64) return false;
  const aPt = pDecompress(pub);
  const rPt = pDecompress(sig.subarray(0, 32));
  const s = b2bi(sig.subarray(32, 64));
  if (!aPt || !rPt || s >= ED_L) return false;
  try {
    const k = await crypto.subtle.importKey('spki', concatBytes(SPKI_PREFIX, pub), { name: 'Ed25519' }, false, ['verify']);
    return await crypto.subtle.verify({ name: 'Ed25519' }, k, sig, msg);
  } catch { /* fallback below */ }
  const k = mod(b2bi(await sha512(concatBytes(sig.subarray(0, 32), pub, msg))), ED_L);
  return pEq(pMul(s, ED_BASE), pAdd(rPt, pMul(k, aPt)));
}

async function loadOrCreateKeypair() {
  try {
    const raw = localStorage.getItem(KEY_STORAGE);
    if (raw) {
      const parsed = JSON.parse(raw);
      const seed = hexToBytes(parsed.seedHex, 32);
      if (seed) {
        const pub = await ed25519PubFromSeed(seed);
        return { seed, pubHex: bytesToHex(pub) };
      }
    }
  } catch { /* generate new */ }
  const seed = new Uint8Array(32);
  crypto.getRandomValues(seed);
  const pub = await ed25519PubFromSeed(seed);
  const pubHex = bytesToHex(pub);
  try {
    localStorage.setItem(KEY_STORAGE, JSON.stringify({ seedHex: bytesToHex(seed), pubHex }));
  } catch { /* ignore */ }
  return { seed, pubHex };
}

function fingerprintOf(pubHex) {
  const fp = blake3Hex(new TextEncoder().encode(pubHex.toLowerCase())).slice(0, 16).toUpperCase();
  return `${fp.slice(0, 4)}-${fp.slice(4, 8)}-${fp.slice(8, 12)}-${fp.slice(12, 16)}`;
}

function sanitizeText(raw) {
  let s = String(raw || '').replace(/!\[[^\]]*\]\(\s*(?:[a-z]+:)?\/\/[^)]+\)/gi, '');
  for (let i = 0; i < 4; i += 1) {
    s = s.replace(/<\s*(script|style|iframe|object|embed|svg)\b[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi, '');
    s = s.replace(/<[^>]*>/g, '').replace(/[<>]/g, '');
  }
  s = s.replace(/\b(?:javascript|vbscript)\s*:[^\s)\]>]*/gi, '');
  s = s.replace(/\bdata\s*:\s*text\/html[^\s)\]>]*/gi, '');
  s = s.replace(/\bon[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, '');
  s = s.replace(/@import\b[^;\n]*;?/gi, '').replace(/\burl\s*\([^)]*\)/gi, '');
  return s.trim();
}

function encodeGeohash(lat, lon, prec = 7) {
  const b32 = '0123456789bcdefghjkmnpqrstuvwxyz';
  let la0 = -90;
  let la1 = 90;
  let lo0 = -180;
  let lo1 = 180;
  let isLon = true;
  let bit = 0;
  let ch = 0;
  let out = '';
  const bits = [16, 8, 4, 2, 1];
  while (out.length < prec) {
    if (isLon) {
      const m = (lo0 + lo1) / 2;
      if (lon >= m) { ch |= bits[bit]; lo0 = m; } else { lo1 = m; }
    } else {
      const m = (la0 + la1) / 2;
      if (lat >= m) { ch |= bits[bit]; la0 = m; } else { la1 = m; }
    }
    isLon = !isLon;
    if (bit < 4) bit += 1;
    else { out += b32[ch]; bit = 0; ch = 0; }
  }
  return out;
}

function mapDomain(cat) {
  if (cat === 'marine') return 'marine';
  if (cat === 'repeater') return 'ham';
  if (cat === 'camp') return 'overland';
  if (cat === 'water' || cat === 'trail') return 'backcountry';
  return 'general';
}

async function signEvent(ev, kp) {
  const staged = { ...ev, author_pubkey: kp.pubHex, signature_alg: 'ed25519' };
  const bytes = canonicalJsonBytes(unsignedBody(staged));
  const eventId = blake3Hex(bytes);
  const sig = await ed25519Sign(kp.seed, bytes);
  return { ...staged, event_id: eventId, signature: bytesToHex(sig) };
}

async function verifyEvent(ev) {
  if (!ev || typeof ev !== 'object') return false;
  const pub = hexToBytes(ev.author_pubkey, 32);
  const sig = hexToBytes(ev.signature, 64);
  if (!pub || !sig || typeof ev.event_id !== 'string') return false;
  const bytes = canonicalJsonBytes(unsignedBody(ev));
  if (blake3Hex(bytes) !== ev.event_id.toLowerCase()) return false;
  return ed25519Verify(pub, bytes, sig);
}

function getViewerMap() {
  return (
    (window.__nsFieldNotesHost && window.__nsFieldNotesHost.map) ||
    (window.__nsMissionSlicer && window.__nsMissionSlicer.map) ||
    window.__nsViewerMap ||
    null
  );
}

function getHostCenter() {
  if (window.__nsFieldNotesHost && typeof window.__nsFieldNotesHost.getCenter === 'function') {
    const c = window.__nsFieldNotesHost.getCenter();
    if (c && Number.isFinite(c.lat) && Number.isFinite(c.lon ?? c.lng)) {
      return { lat: Number(c.lat), lon: Number(c.lon ?? c.lng) };
    }
  }
  const map = getViewerMap();
  if (map && typeof map.getCenter === 'function') {
    const c = map.getCenter();
    return { lat: Number(c.lat), lon: Number(c.lng) };
  }
  return null;
}

function flyHostTo(lat, lon, zoom = 14) {
  if (window.__nsFieldNotesHost && typeof window.__nsFieldNotesHost.flyTo === 'function') {
    window.__nsFieldNotesHost.flyTo(lat, lon, zoom);
    return;
  }
  const map = getViewerMap();
  if (map && typeof map.flyTo === 'function') {
    map.flyTo({ center: [lon, lat], zoom, duration: 500 });
  }
}

function bootDesktopFieldNotes() {
  if (window.__nsFieldNotesUi) {
    window.__nsFieldNotesUi.open();
    return;
  }

  let notes = [];
  let filterCat = 'all';
  let search = '';
  let formOpen = false;
  let keypair = null;

  const drawer = document.createElement('aside');
  drawer.id = 'fnd-desktop-drawer';
  drawer.className = 'fnd-root fnd-drawer';
  drawer.setAttribute('aria-label', 'FieldNotes v2.0 Desktop');

  const head = document.createElement('div');
  head.className = 'fnd-head';
  const titleCol = document.createElement('div');
  titleCol.className = 'fnd-title-col';
  const title = document.createElement('h3');
  title.className = 'fnd-title';
  title.textContent = 'FieldNotes v2.0';
  const fpEl = document.createElement('span');
  fpEl.className = 'fnd-fp';
  fpEl.textContent = 'Ed25519 ID: loading…';
  titleCol.append(title, fpEl);

  const btnClose = document.createElement('button');
  btnClose.type = 'button';
  btnClose.className = 'fnd-close';
  btnClose.setAttribute('aria-label', 'Close FieldNotes');
  btnClose.textContent = '✕';
  head.append(titleCol, btnClose);

  const body = document.createElement('div');
  body.className = 'fnd-body';

  const bar = document.createElement('div');
  bar.className = 'fnd-row';
  const btnNew = document.createElement('button');
  btnNew.type = 'button';
  btnNew.className = 'fnd-btn primary';
  btnNew.textContent = '+ New Note';
  const btnExport = document.createElement('button');
  btnExport.type = 'button';
  btnExport.className = 'fnd-btn';
  btnExport.textContent = 'Export Signed';
  const btnImport = document.createElement('button');
  btnImport.type = 'button';
  btnImport.className = 'fnd-btn';
  btnImport.textContent = 'Import';
  const btnRefresh = document.createElement('button');
  btnRefresh.type = 'button';
  btnRefresh.className = 'fnd-btn';
  btnRefresh.textContent = 'Sync';
  const fileIn = document.createElement('input');
  fileIn.type = 'file';
  fileIn.accept = '.json,.fieldnotes.json,application/json';
  fileIn.hidden = true;
  bar.append(btnNew, btnExport, btnImport, btnRefresh, fileIn);

  const statusEl = document.createElement('div');
  statusEl.className = 'fnd-status';
  statusEl.hidden = true;
  const setStatus = (msg, kind = '') => {
    statusEl.hidden = !msg;
    statusEl.textContent = msg;
    statusEl.className = `fnd-status${kind ? ` ${kind}` : ''}`;
  };

  // Form
  const form = document.createElement('form');
  form.className = 'fnd-form';
  form.hidden = true;

  const mkField = (label, el) => {
    const f = document.createElement('label');
    f.className = 'fnd-field';
    f.textContent = label;
    f.appendChild(el);
    return f;
  };

  const titleIn = document.createElement('input');
  titleIn.className = 'fnd-input';
  titleIn.required = true;
  titleIn.placeholder = 'Hazard, water source, camp, or repeater note';

  const catSel = document.createElement('select');
  catSel.className = 'fnd-select';
  for (const c of CATEGORIES) {
    const opt = document.createElement('option');
    opt.value = c;
    opt.textContent = c.charAt(0).toUpperCase() + c.slice(1);
    catSel.appendChild(opt);
  }

  const sevSel = document.createElement('select');
  sevSel.className = 'fnd-select';
  for (let s = 1; s <= 5; s += 1) {
    const opt = document.createElement('option');
    opt.value = String(s);
    opt.textContent = `S${s} (${SEV_LABELS[s]})`;
    if (s === 3) opt.selected = true;
    sevSel.appendChild(opt);
  }

  const latIn = document.createElement('input');
  latIn.type = 'number';
  latIn.step = '0.000001';
  latIn.className = 'fnd-input';
  const lonIn = document.createElement('input');
  lonIn.type = 'number';
  lonIn.step = '0.000001';
  lonIn.className = 'fnd-input';
  const elevIn = document.createElement('input');
  elevIn.type = 'number';
  elevIn.step = '1';
  elevIn.className = 'fnd-input';

  const coordGrid = document.createElement('div');
  coordGrid.className = 'fnd-grid-3';
  coordGrid.append(mkField('Lat', latIn), mkField('Lon', lonIn), mkField('Elev (m)', elevIn));

  const btnCenter = document.createElement('button');
  btnCenter.type = 'button';
  btnCenter.className = 'fnd-btn';
  btnCenter.textContent = 'Use Map Center';

  const bodyIn = document.createElement('textarea');
  bodyIn.className = 'fnd-textarea';
  bodyIn.placeholder = 'Plain-text / safe Markdown observations…';

  const noticeEl = document.createElement('div');
  noticeEl.className = 'fnd-notice';
  noticeEl.textContent = NON_SOLAS;

  const formRow = document.createElement('div');
  formRow.className = 'fnd-row';
  const btnSave = document.createElement('button');
  btnSave.type = 'submit';
  btnSave.className = 'fnd-btn primary';
  btnSave.textContent = 'Sign & Post';
  const btnCancel = document.createElement('button');
  btnCancel.type = 'button';
  btnCancel.className = 'fnd-btn';
  btnCancel.textContent = 'Cancel';
  formRow.append(btnSave, btnCancel);

  form.append(
    mkField('Title', titleIn),
    mkField('Category', catSel),
    mkField('Severity', sevSel),
    noticeEl,
    btnCenter,
    coordGrid,
    mkField('Notes', bodyIn),
    formRow,
  );

  catSel.addEventListener('change', () => {
    noticeEl.hidden = catSel.value !== 'hazard';
  });

  const searchIn = document.createElement('input');
  searchIn.type = 'search';
  searchIn.className = 'fnd-input';
  searchIn.placeholder = 'Search notes…';

  const chipsEl = document.createElement('div');
  chipsEl.className = 'fnd-chips';

  const listEl = document.createElement('div');
  listEl.className = 'fnd-list';

  body.append(bar, statusEl, form, searchIn, chipsEl, listEl);
  drawer.append(head, body);
  document.body.appendChild(drawer);

  const captureMapCenter = () => {
    const c = getHostCenter();
    if (c) {
      latIn.value = c.lat.toFixed(6);
      lonIn.value = c.lon.toFixed(6);
    } else if (!latIn.value) {
      latIn.value = '37.745900';
      lonIn.value = '-119.593600';
    }
  };

  const persistCache = () => {
    try {
      localStorage.setItem(CACHE_STORAGE, JSON.stringify(notes));
    } catch { /* ignore */ }
  };

  const renderChips = () => {
    chipsEl.replaceChildren();
    for (const c of ['all', ...CATEGORIES]) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `fnd-chip${filterCat === c ? ' active' : ''}`;
      b.textContent = c === 'all' ? 'All' : c.charAt(0).toUpperCase() + c.slice(1);
      b.addEventListener('click', () => {
        filterCat = c;
        renderChips();
        renderNotes();
      });
      chipsEl.appendChild(b);
    }
  };

  const renderNotes = () => {
    listEl.replaceChildren();
    const q = search.trim().toLowerCase();
    const filtered = notes.filter((n) => {
      if (filterCat !== 'all' && n.category !== filterCat) return false;
      if (q) {
        const hay = `${n.title || ''} ${n.body_md || ''} ${n.category || ''} ${n.geohash || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    if (filtered.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'fnd-empty';
      empty.textContent = 'No verified FieldNotes yet.';
      listEl.appendChild(empty);
      return;
    }
    for (const n of filtered) {
      const card = document.createElement('article');
      card.className = 'fnd-card';
      const top = document.createElement('div');
      top.className = 'fnd-card-top';
      const t = document.createElement('div');
      t.className = 'fnd-card-title';
      t.textContent = String(n.title || '');
      const badges = document.createElement('div');
      badges.className = 'fnd-row';
      const cb = document.createElement('span');
      cb.className = 'fnd-badge';
      cb.textContent = String(n.category || 'note');
      const sb = document.createElement('span');
      sb.className = `fnd-badge sev-${Number(n.severity || 2)}`;
      sb.textContent = `S${Number(n.severity || 2)}`;
      const vb = document.createElement('span');
      vb.className = 'fnd-badge ok';
      vb.textContent = 'Ed25519 ✓';
      badges.append(cb, sb, vb);
      top.append(t, badges);
      card.appendChild(top);

      if (n.body_md) {
        const bd = document.createElement('div');
        bd.className = 'fnd-card-body';
        bd.textContent = String(n.body_md);
        card.appendChild(bd);
      }

      const meta = document.createElement('div');
      meta.className = 'fnd-meta';
      const coord = document.createElement('span');
      coord.textContent = `${Number(n.lat).toFixed(5)}, ${Number(n.lon).toFixed(5)}`;
      const fp = document.createElement('span');
      fp.textContent = `ID ${fingerprintOf(String(n.author_pubkey || '')).slice(0, 9)}`;
      meta.append(coord, fp);
      card.appendChild(meta);

      if (getViewerMap() || (window.__nsFieldNotesHost && typeof window.__nsFieldNotesHost.flyTo === 'function')) {
        const flyBtn = document.createElement('button');
        flyBtn.type = 'button';
        flyBtn.className = 'fnd-btn';
        flyBtn.textContent = 'Fly To';
        flyBtn.addEventListener('click', () => {
          flyHostTo(Number(n.lat), Number(n.lon), 14);
        });
        card.appendChild(flyBtn);
      }
      listEl.appendChild(card);
    }
  };

  async function refreshFromApi() {
    try {
      const resp = await fetch('/api/fieldnotes', { headers: { Accept: 'application/json' } });
      if (resp.ok) {
        const data = await resp.json();
        if (Array.isArray(data.notes)) {
          const verified = [];
          for (const ev of data.notes) {
            if (await verifyEvent(ev)) verified.push(ev);
          }
          notes = verified;
          persistCache();
          renderNotes();
          setStatus(`Loaded ${notes.length} verified note(s) from Mission Slicer.`, 'ok');
          return;
        }
      }
    } catch { /* fall back to local cache */ }
    try {
      const cached = JSON.parse(localStorage.getItem(CACHE_STORAGE) || '[]');
      if (Array.isArray(cached)) notes = cached;
    } catch { /* ignore */ }
    renderNotes();
  }

  btnClose.addEventListener('click', () => { drawer.hidden = true; });
  btnNew.addEventListener('click', () => {
    formOpen = !formOpen;
    form.hidden = !formOpen;
    if (formOpen) captureMapCenter();
  });
  btnCancel.addEventListener('click', () => {
    formOpen = false;
    form.hidden = true;
  });
  btnCenter.addEventListener('click', captureMapCenter);
  btnRefresh.addEventListener('click', () => { void refreshFromApi(); });
  searchIn.addEventListener('input', () => {
    search = searchIn.value;
    renderNotes();
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!keypair) keypair = await loadOrCreateKeypair();
    const cleanTitle = sanitizeText(titleIn.value);
    const cleanBody = sanitizeText(bodyIn.value);
    const lat = Number(latIn.value);
    const lon = Number(lonIn.value);
    const sev = Math.max(1, Math.min(5, Number(sevSel.value) || 2));
    const cat = catSel.value;
    if (!cleanTitle || !Number.isFinite(lat) || !Number.isFinite(lon)) {
      setStatus('Valid title and coordinates are required.', 'err');
      return;
    }
    const nowSec = Math.floor(Date.now() / 1000);
    const id = `fn_${bytesToHex(crypto.getRandomValues(new Uint8Array(8)))}`;
    const isHazard = cat === 'hazard';
    const elev = elevIn.value.trim() ? Number(elevIn.value) : null;
    const attrs = { severity_level: sev };
    if (isHazard) attrs.severity = SEV_LABELS[sev];
    if (elev !== null && Number.isFinite(elev)) attrs.elevation_m = elev;

    const signed = await signEvent({
      schema: SCHEMA_V2,
      id,
      poi_id: id,
      record_type: isHazard ? 'hazard' : cat === 'trail' ? 'trail_report' : 'poi',
      domain: mapDomain(cat),
      category: cat,
      severity: sev,
      title: cleanTitle,
      body_md: cleanBody,
      lat: Math.round(lat * 1e6) / 1e6,
      lon: Math.round(lon * 1e6) / 1e6,
      elevation: elev,
      geohash: encodeGeohash(lat, lon, 7),
      created_at: nowSec,
      observed_at: nowSec,
      ttl_seconds: isHazard ? 7 * 86400 : null,
      license: 'CC0-1.0',
      source_feed_id: 'local',
      trust_tier: 'community',
      attributes: attrs,
      notice: isHazard ? NON_SOLAS : null,
      parent_ids: [],
      media: [],
    }, keypair);

    notes = [signed, ...notes];
    persistCache();
    renderNotes();
    titleIn.value = '';
    bodyIn.value = '';
    formOpen = false;
    form.hidden = true;

    try {
      const resp = await fetch('/api/fieldnotes', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(signed),
      });
      if (resp.ok) {
        setStatus(`Signed & synced "${cleanTitle}" (${signed.event_id.slice(0, 8)}).`, 'ok');
      } else {
        setStatus(`Saved locally (server HTTP ${resp.status}).`, 'err');
      }
    } catch {
      setStatus(`Saved locally offline (${signed.event_id.slice(0, 8)}).`, 'ok');
    }
  });

  btnExport.addEventListener('click', async () => {
    if (!keypair) keypair = await loadOrCreateKeypair();
    const unsignedBundle = {
      schema: BUNDLE_SCHEMA,
      exported_at: Math.floor(Date.now() / 1000),
      author_pubkey: keypair.pubHex,
      signature_alg: 'ed25519',
      events: notes,
    };
    const sig = await ed25519Sign(keypair.seed, canonicalJsonBytes(unsignedBundle));
    const bundle = { ...unsignedBundle, signature: bytesToHex(sig) };
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `nosignal-desktop.fieldnotes.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 2500);
    setStatus(`Exported ${notes.length} Ed25519-signed note(s).`, 'ok');
  });

  btnImport.addEventListener('click', () => {
    fileIn.value = '';
    fileIn.click();
  });

  fileIn.addEventListener('change', async () => {
    const file = fileIn.files && fileIn.files[0];
    if (!file) return;
    try {
      const raw = JSON.parse(await file.text());
      const isBundle = Boolean(raw && !Array.isArray(raw) && Array.isArray(raw.events));
      const incoming = Array.isArray(raw) ? raw : isBundle ? raw.events : [raw];
      if (isBundle && (raw.signature !== undefined || raw.schema === BUNDLE_SCHEMA)) {
        const pub = hexToBytes(raw.author_pubkey, 32);
        const sig = hexToBytes(raw.signature, 64);
        const unsigned = { ...raw };
        delete unsigned.signature;
        if (!pub || !sig || !(await ed25519Verify(pub, canonicalJsonBytes(unsigned), sig))) {
          setStatus('Import rejected: bundle Ed25519 signature invalid.', 'err');
          return;
        }
      }
      const seen = new Set(notes.map((n) => n.event_id));
      const accepted = [];
      let rejected = 0;
      for (const ev of incoming) {
        const hasUnsafe =
          /<\s*\/?\s*[a-z]/i.test(`${ev?.title || ''} ${ev?.body_md || ''}`) ||
          /\b(?:javascript|vbscript)\s*:/i.test(`${ev?.title || ''} ${ev?.body_md || ''}`);
        if (!hasUnsafe && (await verifyEvent(ev))) {
          if (!seen.has(ev.event_id)) {
            accepted.push(ev);
            seen.add(ev.event_id);
          }
        } else {
          rejected += 1;
        }
      }
      if (accepted.length > 0) {
        notes = [...accepted, ...notes];
        persistCache();
        renderNotes();
        try {
          await fetch('/api/fieldnotes', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ events: accepted }),
          });
        } catch { /* offline ok */ }
      }
      setStatus(
        `Imported ${accepted.length} verified note(s)${rejected ? `, ${rejected} rejected` : ''}.`,
        rejected > 0 ? 'err' : 'ok',
      );
    } catch {
      setStatus('Import failed: invalid JSON file.', 'err');
    }
  });

  const api = {
    open: () => {
      drawer.hidden = false;
      void refreshFromApi();
    },
    close: () => { drawer.hidden = true; },
    toggle: () => {
      drawer.hidden = !drawer.hidden;
      if (!drawer.hidden) void refreshFromApi();
    },
    isOpen: () => !drawer.hidden,
    refresh: () => refreshFromApi(),
  };
  window.__nsFieldNotesUi = api;
  window.__nsFieldNotes = api;

  const triggerBtn = document.getElementById('btn-fieldnotes');
  if (triggerBtn && !triggerBtn.dataset.fnBound) {
    triggerBtn.dataset.fnBound = '1';
    triggerBtn.addEventListener('click', () => api.toggle());
  }

  renderChips();
  void loadOrCreateKeypair().then((kp) => {
    keypair = kp;
    fpEl.textContent = `Ed25519 ID: ${fingerprintOf(kp.pubHex)}`;
  });
  void refreshFromApi();
}

bootDesktopFieldNotes();
