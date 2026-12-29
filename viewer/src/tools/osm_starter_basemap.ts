import * as maplibregl from 'maplibre-gl';

export const OSM_STARTER_SOURCE_ID = 'osm-online-starter';
export const OSM_STARTER_LAYER_ID = 'osm-online-starter-layer';
export const OSM_STARTER_PROTOCOL = 'osmstarter';
export const OSM_STARTER_TILE_ORIGIN = 'https://tile.openstreetmap.org';
export const OSM_STARTER_ATTRIBUTION = '© OpenStreetMap contributors';
export const OSM_STARTER_STORAGE_KEY = 'nosignal.viewer.osm_starter_airgap.v1';

export interface OnlineOsmStarterGateInput {
  hasOfflineMapPacks: boolean;
  online?: boolean;
  search?: string;
  userAirGap?: boolean;
}

export interface OnlineOsmStarterOptions {
  hasOfflineMapPacks: boolean;
  beforeLayerId?: string;
  placement?: 'top' | 'bottom-right';
  onOpenPacks?: () => void;
  onChange?: (active: boolean) => void;
}

export interface OnlineOsmStarterHandle {
  isActive: () => boolean;
  isUserAirGap: () => boolean;
  hasOfflinePacks: () => boolean;
  setEnabled: (enabled: boolean) => boolean;
  setHasOfflinePacks: (hasOffline: boolean) => boolean;
  getAttribution: () => string;
  destroy: () => void;
}

let protoReady = false;
let cssReady = false;

export const isAirGapQueryParam = (s = typeof window !== 'undefined' ? window.location.search : ''): boolean => {
  if (!s) return false;
  const p = new URLSearchParams(s);
  return p.get('airgap') === '1' || p.get('offline') === '1' || p.get('airgap') === 'true';
};

export const readUserAirGapPref = (): boolean => {
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem(OSM_STARTER_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
};

export const writeUserAirGapPref = (airGap: boolean): void => {
  try {
    if (typeof localStorage === 'undefined') return;
    if (airGap) localStorage.setItem(OSM_STARTER_STORAGE_KEY, '1');
    else localStorage.removeItem(OSM_STARTER_STORAGE_KEY);
  } catch {
    // ignore
  }
};

export function shouldEnableOnlineOsmStarter(i: OnlineOsmStarterGateInput): boolean {
  if (i.hasOfflineMapPacks) return false;
  if ((i.online ?? (typeof navigator === 'undefined' || navigator.onLine !== false)) === false) return false;
  if (isAirGapQueryParam(i.search)) return false;
  return !(i.userAirGap ?? readUserAirGapPref());
}

function registerProto(): void {
  if (protoReady) return;
  protoReady = true;
  maplibregl.addProtocol(OSM_STARTER_PROTOCOL, async (params: maplibregl.RequestParameters, ac: AbortController) => {
    const url = `${OSM_STARTER_TILE_ORIGIN}/${params.url.slice(OSM_STARTER_PROTOCOL.length + 3)}`;
    const img = await new Promise<HTMLImageElement>((res, rej) => {
      const el = new Image();
      el.crossOrigin = 'anonymous';
      const sig = ac?.signal;
      const abort = () => {
        el.src = '';
        rej(new DOMException('Aborted', 'AbortError'));
      };
      if (sig?.aborted) return abort();
      sig?.addEventListener('abort', abort, { once: true });
      el.onload = () => {
        sig?.removeEventListener('abort', abort);
        res(el);
      };
      el.onerror = () => {
        sig?.removeEventListener('abort', abort);
        rej(new Error('OSM tile failed'));
      };
      el.src = url;
    });
    return { data: await createImageBitmap(img) };
  });
}

function injectCss(): void {
  if (cssReady || typeof document === 'undefined') return;
  cssReady = true;
  const s = document.createElement('style');
  s.textContent =
    '.ns-osm-pill{position:fixed;z-index:1050;display:flex;align-items:center;gap:7px;flex-wrap:wrap;padding:5px 9px;border-radius:9px;font:600 12px/1.25 system-ui,sans-serif;background:rgba(15,23,42,.92);color:#e2e8f0;border:1px solid rgba(148,163,184,.32);box-shadow:0 6px 18px rgba(0,0,0,.35);max-width:min(92vw,560px)}.ns-osm-pill[hidden]{display:none!important}.ns-osm-pill.pt{top:10px;left:50%;transform:translateX(-50%)}.ns-osm-pill.pbr{bottom:14px;right:14px}.ns-osm-dot{width:8px;height:8px;border-radius:9px;background:#38bdf8}.ns-osm-pill.off .ns-osm-dot{background:#94a3b8}.ns-osm-attr{font:500 11px system-ui,sans-serif;color:#94a3b8}.ns-osm-btn{border:1px solid rgba(148,163,184,.35);background:rgba(30,41,59,.9);color:#f8fafc;border-radius:6px;padding:3px 8px;font:700 11px inherit;cursor:pointer}.ns-osm-btn.pri{background:#0284c7;border-color:#0284c7;color:#fff}';
  document.head.appendChild(s);
}

export function attachOnlineOsmStarter(
  map: maplibregl.Map,
  opts: OnlineOsmStarterOptions,
): OnlineOsmStarterHandle {
  let hasOffline = Boolean(opts.hasOfflineMapPacks);
  let userAirGap = readUserAirGapPref();
  let active = false;
  let gone = false;

  injectCss();
  const pill = document.createElement('div');
  pill.id = 'ns-osm-starter-pill';
  pill.dataset.testid = 'osm-starter-pill';
  pill.setAttribute('role', 'status');
  pill.className = `ns-osm-pill ${opts.placement === 'bottom-right' ? 'pbr' : 'pt'}`;
  pill.hidden = true;
  document.body.appendChild(pill);

  const drop = () => {
    try {
      if (map.getLayer(OSM_STARTER_LAYER_ID)) map.removeLayer(OSM_STARTER_LAYER_ID);
      if (map.getSource(OSM_STARTER_SOURCE_ID)) map.removeSource(OSM_STARTER_SOURCE_ID);
    } catch {
      // ignore
    }
  };

  const mount = () => {
    registerProto();
    if (!map.getSource(OSM_STARTER_SOURCE_ID)) {
      map.addSource(OSM_STARTER_SOURCE_ID, {
        type: 'raster',
        tiles: [`${OSM_STARTER_PROTOCOL}://{z}/{x}/{y}.png`],
        tileSize: 256,
        minzoom: 0,
        maxzoom: 19,
        attribution: OSM_STARTER_ATTRIBUTION,
      });
    }
    if (!map.getLayer(OSM_STARTER_LAYER_ID)) {
      const before =
        (opts.beforeLayerId && map.getLayer(opts.beforeLayerId) && opts.beforeLayerId) ||
        map.getStyle()?.layers?.find(
          (l) =>
            l.type !== 'background' &&
            l.id !== OSM_STARTER_LAYER_ID &&
            l.id !== 'drive-basemap-layer' &&
            !l.id.startsWith('terrazim-basemap-'),
        )?.id;
      map.addLayer(
        {
          id: OSM_STARTER_LAYER_ID,
          type: 'raster',
          source: OSM_STARTER_SOURCE_ID,
          paint: { 'raster-opacity': 0.94, 'raster-fade-duration': 0 },
        },
        before,
      );
    }
  };

  const draw = () => {
    if (gone) return;
    if (hasOffline || isAirGapQueryParam() || (typeof navigator !== 'undefined' && navigator.onLine === false)) {
      pill.hidden = true;
      return;
    }
    pill.hidden = false;
    pill.classList.toggle('off', !active);
    pill.innerHTML = active
      ? `<span class="ns-osm-dot"></span><span>Online OSM Starter · Download offline packs for 100% air-gap</span><span class="ns-osm-attr">${OSM_STARTER_ATTRIBUTION}</span>${opts.onOpenPacks ? '<button type="button" class="ns-osm-btn pri" data-act="packs">Get Packs</button>' : ''}<button type="button" class="ns-osm-btn" data-act="toggle">Air-Gap Off</button>`
      : '<span class="ns-osm-dot"></span><span>Air-Gap Only · Offline Basemap</span><button type="button" class="ns-osm-btn pri" data-act="toggle">Enable Online OSM</button>';
    pill.querySelector('[data-act="toggle"]')?.addEventListener('click', () => setEnabled(!active));
    pill.querySelector('[data-act="packs"]')?.addEventListener('click', () => opts.onOpenPacks?.());
  };

  const sync = (): boolean => {
    if (gone) return false;
    active = shouldEnableOnlineOsmStarter({ hasOfflineMapPacks: hasOffline, userAirGap });
    if (active) {
      if (map.getStyle()) mount();
    } else {
      drop();
    }
    draw();
    opts.onChange?.(active);
    return active;
  };

  const setEnabled = (on: boolean): boolean => {
    userAirGap = !on;
    writeUserAirGapPref(userAirGap);
    return sync();
  };

  const onNet = () => sync();
  const onStyle = () => {
    if (active && map.getStyle() && !map.getSource(OSM_STARTER_SOURCE_ID)) mount();
  };
  window.addEventListener('online', onNet);
  window.addEventListener('offline', onNet);
  map.on('styledata', onStyle);
  if (map.loaded() || map.isStyleLoaded() || map.getStyle()) sync();
  else map.once('load', sync);

  return {
    isActive: () => active,
    isUserAirGap: () => userAirGap,
    hasOfflinePacks: () => hasOffline,
    setEnabled,
    setHasOfflinePacks: (v) => {
      hasOffline = Boolean(v);
      return sync();
    },
    getAttribution: () => OSM_STARTER_ATTRIBUTION,
    destroy: () => {
      gone = true;
      window.removeEventListener('online', onNet);
      window.removeEventListener('offline', onNet);
      map.off('styledata', onStyle);
      drop();
      pill.remove();
    },
  };
}
