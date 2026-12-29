import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const viewerDir = path.resolve(__dirname, '..');
const MAX_DIST_BYTES = 3_145_728; // 3.0 MiB uncompressed

function dirBytes(dir) {
  let total = 0;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) total += dirBytes(full);
    else if (entry.isFile()) total += fs.statSync(full).size;
  }
  return total;
}

const targets = [
  { name: 'dist', html: 'index.html' },
  { name: 'dist-ham', html: 'ham.html' },
  { name: 'dist-topo', html: 'topo.html' },
  { name: 'dist-drive', html: 'drive.html' },
];

let failed = false;
for (const t of targets) {
  const dir = path.join(viewerDir, t.name);
  if (!fs.existsSync(dir)) {
    console.error(`FAIL: missing build output ${t.name}`);
    failed = true;
    continue;
  }
  const bytes = dirBytes(dir);
  const okSize = bytes < MAX_DIST_BYTES;
  const htmlPath = path.join(dir, fs.existsSync(path.join(dir, t.html)) ? t.html : 'index.html');
  let okCsp = true;
  if (fs.existsSync(htmlPath)) {
    const html = fs.readFileSync(htmlPath, 'utf8');
    if (t.name === 'dist') {
      okCsp = /connect-src 'self'/.test(html) && !/connect-src[^;]*https?:/.test(html);
    }
  }
  const workerPath = path.join(dir, 'assets', 'maplibre-gl-worker.mjs');
  const okWorker = fs.existsSync(workerPath) && fs.statSync(workerPath).size > 100_000;
  const status = okSize && okCsp && okWorker ? 'PASS' : 'FAIL';
  if (!okSize || !okCsp || !okWorker) failed = true;
  console.log(
    `${status} ${t.name}: ${bytes.toLocaleString()} B (${(bytes / 1048576).toFixed(2)} MiB) / limit ${MAX_DIST_BYTES.toLocaleString()} B | worker=${okWorker ? 'OK' : 'MISSING'} | CSP=${okCsp ? 'OK' : 'FAIL'}`,
  );
}

process.exit(failed ? 1 : 0);
