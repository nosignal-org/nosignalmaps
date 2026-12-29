import type * as maplibregl from 'maplibre-gl';
import type { CatalogComposer } from './catalog_composer';

export interface GazEntry {
  name: string;
  category?: string;
  state?: string;
  center: [number, number];
  bbox?: [number, number, number, number];
  defaultZoom?: number;
}

export interface DesktopGazetteerHandle {
  search: (query: string) => Promise<GazEntry[]>;
  flyTo: (entry: GazEntry) => void;
}

interface AddrManifest {
  state_abbr?: string;
  prefix_len?: number;
  subshard_len?: number;
  subsharded_prefixes?: string[];
  shards?: Record<string, number>;
}

type AddrGroup = [string, string, string, Array<[string, string, number, number]>];

const DIR_RE = /^([ns][ew]?|[ew])$/;
const ABBR: Record<string, string> = {
  north: 'n', south: 's', east: 'e', west: 'w', northeast: 'ne', northwest: 'nw', southeast: 'se', southwest: 'sw',
  street: 'st', str: 'st', avenue: 'ave', boulevard: 'blvd', road: 'rd', drive: 'dr', lane: 'ln',
  court: 'ct', circle: 'cir', place: 'pl', trail: 'trl', parkway: 'pkwy', highway: 'hwy', terrace: 'ter',
};
const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
const normSt = (s: string) => {
  const t = norm(s).split(' ');
  return t.map((w, i) => (i === 0 || i >= t.length - 2 ? ABBR[w] ?? w : w)).join(' ');
};
const coreSt = (ns: string) => {
  const t = ns.split(' ');
  return (t.length > 1 && DIR_RE.test(t[0]) ? t.slice(1) : t).join('');
};

/**
 * Compact lazy-loaded Desktop Gazetteer + Offline Overture Address search bar.
 * Fetches `/api/catalog/gazetteer.json` on first focus/input and queries mounted
 * `addresses` ZIM packs (`addresses/shards/{prefix}.json`, `addresses/postcodes/{zip5}.json`).
 */
export function initDesktopGazetteerBar(
  map: maplibregl.Map,
  catalog?: CatalogComposer | null,
  onSelect?: (center: [number, number]) => void,
): DesktopGazetteerHandle {
  const bar = document.getElementById('gazetteer-bar');
  const input = document.getElementById('input-gazetteer') as HTMLInputElement | null;
  const list = document.getElementById('gazetteer-popover');
  const noop: DesktopGazetteerHandle = { search: async () => [], flyTo: () => {} };
  if (!bar || !input || !list) return noop;
  if (!/^https?:$/.test(location.protocol)) {
    bar.hidden = true;
    return noop;
  }

  let entries: GazEntry[] | null = null;
  let loaded = false;
  let inflight: Promise<void> | null = null;
  let shown: GazEntry[] = [];
  let seq = 0;

  const cache = new Map<string, unknown>();
  const getJson = async <T>(url: string): Promise<T | null> => {
    if (cache.has(url)) return cache.get(url) as T;
    try {
      const r = await fetch(url);
      const d = r.ok ? ((await r.json()) as T) : null;
      if (cache.size > 64) cache.clear();
      cache.set(url, d);
      return d;
    } catch {
      return null;
    }
  };

  const addrPacks = () =>
    catalog ? catalog.getAddressEntries().filter((e) => catalog.isLayerActive(e.id)) : [];

  const hide = () => { list.hidden = true; };

  const flyTo = (e: GazEntry) => {
    hide();
    input.value = e.name;
    if (e.bbox?.length === 4) {
      map.fitBounds([[e.bbox[0], e.bbox[1]], [e.bbox[2], e.bbox[3]]], {
        padding: 48,
        maxZoom: e.defaultZoom ?? 12,
        duration: 750,
      });
      onSelect?.([(e.bbox[0] + e.bbox[2]) * 0.5, (e.bbox[1] + e.bbox[3]) * 0.5]);
    } else if (e.center) {
      map.flyTo({ center: e.center, zoom: e.defaultZoom ?? 11, duration: 750 });
      onSelect?.(e.center);
    }
  };

  const queryAddr = async (raw: string): Promise<Array<[number, GazEntry]>> => {
    const packs = addrPacks();
    if (!packs.length || raw.length < 2) return [];
    const zm = raw.match(/\b(\d{5})(?:-\d{4})?\b/);
    const zip = zm ? zm[1] : '';
    const rest = zip ? raw.replace(zm![0], ' ').trim() : raw;
    const pureZip = Boolean(zip && !rest.replace(/[,.\s]+/g, ''));
    const out: Array<[number, GazEntry]> = [];

    await Promise.all(packs.map(async (p) => {
      const base = p.contentBase;
      const mf = await getJson<AddrManifest>(`${base}addresses/manifest.json`);
      const st = mf?.state_abbr ?? p.region?.split('-')[1]?.toUpperCase() ?? '';
      if (pureZip) {
        const pc = await getJson<{ postcode?: string; cities?: string[]; lat: number; lon: number }>(
          `${base}addresses/postcodes/${zip}.json`,
        );
        if (pc && Number.isFinite(pc.lat) && Number.isFinite(pc.lon)) {
          out.push([140, {
            name: `${pc.cities?.[0] ? `${pc.cities[0]}, ` : ''}${st} ${pc.postcode ?? zip}`.trim(),
            state: st ? `${st} ZIP` : 'ZIP',
            center: [pc.lon, pc.lat],
            defaultZoom: 13,
          }]);
        }
        return;
      }

      const [sRaw = '', cRaw = ''] = rest.split(',').map((x) => x.trim());
      const hm = sRaw.match(/^(\d+[a-z0-9/-]*)\s+(.+)$/i);
      const house = hm ? hm[1].toLowerCase() : '';
      const qSt = normSt(hm ? hm[2] : sRaw);
      const qCore = coreSt(qSt);
      const qCity = norm(cRaw);
      if (qCore.length < 2) return;

      const bPfx = qCore.slice(0, mf?.prefix_len ?? 2);
      const pfx = mf?.subsharded_prefixes?.includes(bPfx)
        ? qCore.slice(0, mf.subshard_len ?? 3)
        : bPfx;
      if (mf?.shards && !(pfx in mf.shards)) return;

      const shard = await getJson<{ g?: AddrGroup[] }>(`${base}addresses/shards/${pfx}.json`);
      if (!shard?.g) return;

      let hits = 0;
      for (const [sD, cD, rZip, rows] of shard.g) {
        const sN = normSt(sD);
        const sC = coreSt(sN);
        const ex = sN === qSt || sC === qCore;
        if (!ex && !sC.startsWith(qCore) && !sN.includes(qSt)) continue;
        if (zip && rZip && rZip !== zip) continue;
        const cN = norm(cD);
        if (qCity && cN && !cN.includes(qCity)) continue;

        const bSc = (ex ? 115 : 82) + (qCity && cN === qCity ? 15 : 0) + (zip && rZip === zip ? 20 : 0);
        for (const [num, unit, lat, lon] of rows) {
          let ns = 0;
          if (house) {
            const nl = (num || '').toLowerCase();
            if (nl === house) ns = 55;
            else if (nl.startsWith(house)) ns = 25;
            else continue;
          }
          out.push([bSc + ns, {
            name: `${num ? `${num} ` : ''}${sD}${unit ? ` #${unit}` : ''}`.trim(),
            state: [cD, st, rZip].filter(Boolean).join(' '),
            center: [lon, lat],
            defaultZoom: 17,
          }]);
          if (++hits >= 8) return;
        }
      }
    }));
    return out;
  };

  const paint = (scored: Array<[number, GazEntry]>) => {
    scored.sort((a, b) => b[0] - a[0] || a[1].name.localeCompare(b[1].name));
    shown = scored.slice(0, 8).map((x) => x[1]);
    list.textContent = '';
    if (!shown.length) return hide();
    for (const e of shown) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'gaz-item';
      const t = document.createElement('span');
      t.textContent = e.name;
      const m = document.createElement('span');
      m.className = 'gaz-meta';
      m.textContent = e.state ?? '';
      btn.append(t, m);
      btn.addEventListener('click', () => flyTo(e));
      list.appendChild(btn);
    }
    list.hidden = false;
  };

  const loadEntries = async (): Promise<void> => {
    if (!loaded) {
      inflight ??= getJson<{ entries?: GazEntry[] }>('/api/catalog/gazetteer.json').then((d) => {
        if (d?.entries?.length) entries = d.entries;
        loaded = true;
      });
      await inflight;
    }
  };

  const scoreBase = (raw: string): Array<[number, GazEntry]> => {
    const q = raw.toLowerCase();
    const base: Array<[number, GazEntry]> = [];
    const coordM = raw.match(/^\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*$/);
    if (coordM) {
      const a = Number(coordM[1]), b = Number(coordM[2]);
      if (Math.abs(a) <= 90 && Math.abs(b) <= 180) {
        base.push([200, { name: `${a.toFixed(4)}, ${b.toFixed(4)}`, state: 'Coordinates', center: [b, a], defaultZoom: 12 }]);
      }
    }
    for (const e of entries ?? []) {
      const n = e.name.toLowerCase();
      const s = (e.state ?? '').toLowerCase();
      const c = (e.category ?? '').toLowerCase();
      const sc = !q
        ? 10
        : n === q || s === q
          ? 100
          : n.startsWith(q)
            ? 80
            : n.includes(q)
              ? 50
              : s.includes(q) || c.includes(q)
                ? 30
                : 0;
      if (sc > 0) base.push([sc, e]);
    }
    return base;
  };

  const render = () => {
    const raw = input.value.trim();
    const base = scoreBase(raw);
    paint(base);
    if (addrPacks().length && raw.length >= 2) {
      const cur = ++seq;
      void queryAddr(raw).then((hits) => {
        if (cur === seq && hits.length) paint([...base, ...hits]);
      });
    }
  };

  const ensure = async () => {
    await loadEntries();
    if (!entries && !addrPacks().length) {
      bar.hidden = true;
      return;
    }
    render();
  };

  const search = async (rawQuery: string): Promise<GazEntry[]> => {
    await loadEntries();
    const raw = rawQuery.trim();
    const scored = scoreBase(raw);
    if (addrPacks().length && raw.length >= 2) {
      scored.push(...(await queryAddr(raw)));
    }
    scored.sort((a, b) => b[0] - a[0] || a[1].name.localeCompare(b[1].name));
    return scored.slice(0, 8).map((x) => x[1]);
  };

  input.addEventListener('focus', () => void ensure());
  input.addEventListener('input', () => void ensure());
  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') hide();
    else if (ev.key === 'Enter' && shown.length) {
      ev.preventDefault();
      flyTo(shown[0]);
    }
  });
  document.addEventListener('click', (ev) => {
    if (!bar.contains(ev.target as Node)) hide();
  });
  return { search, flyTo };
}
