/**
 * Proposal 2: Offline 3D Web Viewer — Dynamic Layer Store & Pack Studio Overlay
 * Served same-origin at /api/catalog/store-ui.js (keeps viewer/dist/ < 1.5 MB!).
 * Integrates live with:
 * - GET /api/catalog/layers-manifest.json
 * - GET /api/catalog/previews/<file>.webp
 * - POST /api/mission/estimate (nosignalmaps.mission-estimate.v1)
 * - window.__nsMissionSlicer (map.getBounds(), bullseye, activeRing, drawerEl)
 */

const PRESET_KEY = 'nosignal.layer_presets.v1';

const CATALOG = [
  { id: 'basemap', name: 'Global World Base Map', cat: 'terrain', zoom: 'z0–z6', preview: '01-world-base.webp', heavy: false, req: [], desc: 'Global shaded-relief basemap with Natural Earth borders, highways, lakes, and cities.', fixed: 12_500_000, perKm2: 0, full: 12_500_000 },
  { id: 'terrain_base', name: '3D Terrain Base (30m & 10m)', cat: 'terrain', zoom: 'z8–z13', preview: '02-terrain-base-z8-z13.webp', heavy: false, req: [], desc: 'Lossless 0.1m Terrain-RGB elevation pyramid (30m Copernicus + 10m USGS 3DEP + NHD water).', fixed: 420_000, perKm2: 4_550, full: 1_920_000_000 },
  { id: 'terrain_lidar', name: '1m Bare-Earth LiDAR', cat: 'terrain', zoom: 'z14–z15 1m', preview: '03-terrain-lidar-1m-z14-z15.webp', heavy: false, req: ['terrain_base'], desc: 'True 1m bare-earth USGS 3DEP LiDAR revealing sub-canopy cliffs, gullies, and solar cast shadows.', fixed: 180_000, perKm2: 46_000, full: 4_850_000_000 },
  { id: 'terrain_uhd', name: '1m UHD LiDAR (z16–z17)', cat: 'terrain', zoom: 'z16–z17 UHD', uhd: true, preview: '04-terrain-uhd-z16-z17.webp', heavy: true, req: ['terrain_base', 'terrain_lidar'], desc: 'High-magnification 1m LiDAR overlay resolving boulder fields, talus chutes, and 5 ft contours (4×/zoom).', fixed: 120_000, perKm2: 880_000, full: 5_400_000_000 },
  { id: 'trails_fed', name: 'Federal Trails & USFS MVUM', cat: 'navigation', zoom: 'MVT · PD', preview: '06-trails-mvum.webp', heavy: false, req: [], desc: 'USFS NFST/MVUM, BLM, and NPS trails & forest roads with seasonal closures and A* routing.', fixed: 140_000, perKm2: 750, full: 240_000_000 },
  { id: 'trails_osm', name: 'OSM Hiking & MTB Trails', cat: 'navigation', zoom: 'MVT · ODbL', preview: '06-trails-mvum.webp', heavy: false, req: [], desc: 'License-isolated OpenStreetMap singletrack, MTB grades, and OHV trail networks.', fixed: 110_000, perKm2: 620, full: 195_000_000 },
  { id: 'pois_core', name: 'Core POIs & Gazetteer', cat: 'navigation', zoom: 'SQLite FTS5', preview: '07-pois-gazetteer.webp', heavy: false, req: [], desc: 'Offline searchable peaks, trailheads, campgrounds, clinics, and FAA helispots.', fixed: 220_000, perKm2: 320, full: 98_000_000 },
  { id: 'streetzim', name: 'OSM Streets, Waterways & 3D Bldgs', cat: 'navigation', zoom: 'MVT · ODbL', preview: '05-streetzim-vectors.webp', heavy: false, req: [], desc: 'Vector-only per-state OpenMapTiles roads, waterways & 3D buildings (10.77 GB all 51 states; imagery in ImageryZIM).', fixed: 256_000, perKm2: 3_500, full: 1_100_000_000 },
  { id: 'routing', name: 'Offline Road Routing (SZCI v3)', cat: 'navigation', zoom: 'SZCI v3 · ODbL', preview: '05-streetzim-vectors.webp', heavy: false, req: [], desc: 'Per-state turn-by-turn drive/walk/bike routing (0.1° cells) + CONUS us_highways arterial backbone.', fixed: 1_200_000, perKm2: 900, full: 180_000_000 },
  { id: 'addresses', name: 'Offline Street Addresses (Overture)', cat: 'navigation', zoom: 'ZIP5 · CDLA', preview: '07-pois-gazetteer.webp', heavy: false, req: [], desc: 'Per-state Overture Maps street address & ZIP5 lookup (< 5 ms prefix shards, 802 MB all 51 states, CDLA-Permissive-2.0).', fixed: 380_000, perKm2: 140, full: 48_000_000 },
  { id: 'imagery', name: 'Satellite & NAIP Imagery', cat: 'imagery', zoom: 'z12–19 HVY', uhd: true, preview: '08-imagery-satellite.webp', heavy: true, req: [], desc: 'Cloud-free Sentinel-2 + 0.6m USGS NAIP orthoimagery draped live over 3D LiDAR.', fixed: 240_000, perKm2: 650_000, full: 6_200_000_000 },
  { id: 'landcover', name: 'ESA WorldCover Land Cover', cat: 'imagery', zoom: 'z6–z13 10m', preview: '09-landcover-worldcover.webp', heavy: false, req: [], desc: 'Compact 10m 9-class woodland/rock/water topo shading and ITU-R P.833 RF clutter.', fixed: 95_000, perKm2: 3_100, full: 42_000_000 },
  { id: 'boundaries', name: 'Public Lands & Parcels', cat: 'boundaries', zoom: 'PAD-US · PD', preview: '10-boundaries-public-lands.webp', heavy: false, req: [], desc: 'Color-coded BLM, USFS, NPS, State, and Tribal/DoD stewardship with PII-stripped parcels.', fixed: 120_000, perKm2: 850, full: 78_000_000 },
  { id: 'marine_charts', name: 'MarineZIM NOAA ENCs', cat: 'marine', zoom: 'ENC · S-57', preview: '11-marinezim-charts.webp', heavy: false, req: [], desc: 'Offline NOAA S-57 charts with shoal soundings, wrecks, AtoNs, tides, and Coast Pilot.', fixed: 550_000, perKm2: 1_800, full: 112_000_000 },
  { id: 'marine_bathy', name: 'MarineZIM HD Bathymetry', cat: 'marine', zoom: 'Bathy z0–15', preview: '12-marinezim-bathy-uhd.webp', heavy: false, req: [], desc: 'GPU-shaded GEBCO + NOAA BlueTopo seabed relief with 3D seabed mesh.', fixed: 420_000, perKm2: 18_500, full: 280_000_000 },
  { id: 'marine_s102_uhd', name: 'Marine S-102 UHD (z16–17)', cat: 'marine', zoom: 'S-102 UHD', uhd: true, preview: '12-marinezim-bathy-uhd.webp', heavy: true, req: ['marine_bathy'], desc: 'Sub-meter NOAA S-102 HDF5 seabed relief exposing reefs, ledges, and shipwrecks.', fixed: 180_000, perKm2: 720_000, full: 1_850_000_000 },
  { id: 'ham', name: 'HamZIM Repeaters & Callsigns', cat: 'rf', zoom: 'HAM · RF', preview: '13-hamzim-rf-workbench.webp', heavy: false, req: [], desc: 'SOTA/POTA, Winlink RMS, HIFLD towers, FCC/ISED callsigns, and 3D Fresnel LOS.', fixed: 6_200_000, perKm2: 95, full: 28_000_000 },
  { id: 'ui_pack', name: 'Field UI Profile Packs', cat: 'ui', zoom: '< 2 MB UI', preview: '15-ui-profile-topo-2d.webp', heavy: false, req: [], desc: 'Swappable Topo 2D, TrailRig Overland, and RidgeLine Alpine UI packs (0 B map duplication).', fixed: 1_170_000, perKm2: 0, full: 1_170_000 },
];

const BY_ID = Object.fromEntries(CATALOG.map((c) => [c.id, c]));

const PRESETS = [
  { id: 'backcountry', name: '★ Backcountry Hiker', layers: ['terrain_base', 'terrain_lidar', 'terrain_uhd', 'trails_fed', 'pois_core', 'boundaries'] },
  { id: 'overland', name: 'TrailRig Overland', layers: ['terrain_base', 'terrain_lidar', 'trails_fed', 'streetzim', 'routing', 'addresses', 'imagery', 'boundaries'] },
  { id: 'marine', name: 'Helm Marine', layers: ['basemap', 'marine_charts', 'marine_bathy', 'marine_s102_uhd', 'pois_core'] },
  { id: 'ham', name: 'HAM EmComm RF', layers: ['terrain_base', 'terrain_lidar', 'landcover', 'ham', 'pois_core'] },
  { id: 'sar', name: 'SAR / ATAK Full', layers: ['basemap', 'terrain_base', 'terrain_lidar', 'terrain_uhd', 'trails_fed', 'imagery', 'streetzim', 'routing', 'addresses', 'boundaries', 'pois_core'] },
];

const CATEGORIES = [
  { id: 'all', label: 'All (18)' },
  { id: 'terrain', label: 'Terrain' },
  { id: 'navigation', label: 'Trails & Roads' },
  { id: 'imagery', label: 'Imagery' },
  { id: 'boundaries', label: 'Public Lands' },
  { id: 'marine', label: 'Marine' },
  { id: 'rf', label: 'HAM / RF' },
  { id: 'ui', label: 'UI Packs' },
];

function fmtBytes(b) {
  if (!Number.isFinite(b) || b <= 0) return '0 B';
  if (b < 1024) return `${Math.round(b)} B`;
  const kb = b / 1024;
  if (kb < 1024) return `${kb >= 100 ? Math.round(kb) : kb.toFixed(1)} KB`;
  const mb = kb / 1024;
  if (mb < 1024) return `${mb >= 100 ? Math.round(mb) : mb.toFixed(1)} MB`;
  return `${(mb / 1024).toFixed(2)} GB`;
}

function esc(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function bootViewerLayerStore() {
  const ctx = window.__nsMissionSlicer;
  if (!ctx || !ctx.drawerEl || document.getElementById('vls-drawer-widget')) return;

  const state = {
    areaMode: 'pace',
    cart: new Set(['terrain_base', 'terrain_lidar', 'terrain_uhd', 'trails_fed', 'pois_core', 'boundaries']),
    activePresetId: 'backcountry',
    category: 'all',
    search: '',
    overlayOpen: false,
    viewBufferKm: 0,
    clampUhd1Mi: false,
    apiEstimate: null,
    apiStatus: 'Connecting…',
    storageAvailBytes: 16 * 1024 ** 3,
    storageTotalBytes: 64 * 1024 ** 3,
    manifestLoaded: false,
  };

  // Restore saved cart from localStorage if present
  try {
    const saved = JSON.parse(localStorage.getItem(PRESET_KEY) || 'null');
    if (saved && Array.isArray(saved.activeCart) && saved.activeCart.length > 0) {
      const valid = saved.activeCart.map((i) => i.layerId).filter((id) => id in BY_ID);
      if (valid.length > 0) state.cart = new Set(valid);
    }
  } catch { /* ignore */ }

  // Probe browser OPFS / storage quota
  if (navigator.storage && navigator.storage.estimate) {
    navigator.storage.estimate().then((est) => {
      if (est && est.quota) {
        state.storageTotalBytes = est.quota;
        state.storageAvailBytes = Math.max(0, est.quota - (est.usage || 0));
        render();
      }
    }).catch(() => undefined);
  }

  // Verify same-origin /api/catalog/layers-manifest.json
  fetch('/api/catalog/layers-manifest.json')
    .then((r) => (r.ok ? r.json() : null))
    .then((data) => {
      if (data && Array.isArray(data.layers)) {
        state.manifestLoaded = true;
        render();
      }
    })
    .catch(() => undefined);

  const widget = document.createElement('div');
  widget.id = 'vls-drawer-widget';
  widget.className = 'vls-root vls-drawer-widget';
  const drawerBody = ctx.drawerEl.querySelector('.mission-body') || ctx.drawerEl;
  drawerBody.insertBefore(widget, drawerBody.firstChild);

  const backdrop = document.createElement('div');
  backdrop.id = 'vls-studio-backdrop';
  backdrop.className = 'vls-root vls-backdrop';
  backdrop.hidden = true;
  document.body.appendChild(backdrop);

  function getMapBbox() {
    try {
      if (ctx.map && typeof ctx.map.getBounds === 'function') {
        const b = ctx.map.getBounds();
        return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
      }
    } catch { /* fallback */ }
    return [-119.68, 37.70, -119.50, 37.80];
  }

  function syncWindowCart() {
    window.__nsStoreLayers = Array.from(state.cart);
  }

  let estSeq = 0;
  async function refreshEstimate() {
    syncWindowCart();
    const seq = ++estSeq;
    const bbox = getMapBbox();
    const centerLat = (bbox[1] + bbox[3]) / 2;
    const centerLon = (bbox[0] + bbox[2]) / 2;
    const body = {
      area_mode: state.areaMode,
      bbox,
      buffer_km: state.areaMode === 'current_view' ? state.viewBufferKm : 0,
      pace_pins: [{ lat: centerLat, lon: centerLon, label: 'Sector Primary', rings_mi: [1, 5, 25, 100] }],
      pace_rings: ['P', 'A', 'C', 'E'],
      polygon: [
        [bbox[0] + 0.02, bbox[1] + 0.02],
        [bbox[2] - 0.02, bbox[1] + 0.02],
        [bbox[2] - 0.02, bbox[3] - 0.02],
        [bbox[0] + 0.02, bbox[3] - 0.02],
        [bbox[0] + 0.02, bbox[1] + 0.02],
      ],
      region_id: 'us-ca-yosemite',
      layers: Array.from(state.cart).map((id) => ({
        id,
        ...(state.clampUhd1Mi && (id === 'terrain_uhd' || id === 'imagery') ? { max_zoom: 16, pace_rings: ['P'] } : {}),
      })),
      bundle_viewer: true,
    };

    try {
      const resp = await fetch('/api/mission/estimate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (resp.ok && seq === estSeq) {
        const json = await resp.json();
        state.apiEstimate = json;
        state.apiStatus = 'Live /api/mission/estimate';
        render();
        return;
      }
    } catch { /* fallback below */ }
    if (seq === estSeq) {
      state.apiStatus = 'Local calibrated estimate';
      render();
    }
  }

  function getRowBytes(layerId) {
    if (state.apiEstimate && Array.isArray(state.apiEstimate.layer_breakdown)) {
      const m = state.apiEstimate.layer_breakdown.find((r) => r.id === layerId);
      if (m && typeof m.estimated_bytes === 'number') return m.exact_bytes || m.estimated_bytes;
    }
    const d = BY_ID[layerId];
    if (!d) return 0;
    if (state.areaMode === 'full_region') return d.full;
    if (d.perKm2 === 0) return d.fixed;
    const areaKm2 = state.areaMode === 'pace' ? 32 : state.areaMode === 'polygon' ? 140 : 120;
    return Math.round(d.fixed + areaKm2 * d.perKm2 * (state.clampUhd1Mi && d.uhd ? 0.12 : 1));
  }

  function getTotalBytes() {
    if (state.apiEstimate && typeof state.apiEstimate.total_bytes === 'number') {
      return state.apiEstimate.total_bytes;
    }
    let sum = 1_320_000;
    for (const id of state.cart) sum += getRowBytes(id);
    return sum;
  }

  function renderScopeSeg() {
    const scopes = [
      ['current_view', 'View'],
      ['pace', 'PACE'],
      ['polygon', 'Poly'],
      ['pace_polygon', 'PACE+P'],
      ['full_region', 'Region'],
    ];
    return `<div class="vls-scope-seg" role="tablist">
      ${scopes.map(([id, lbl]) => `<button type="button" class="vls-scope-btn ${state.areaMode === id ? 'active' : ''}" data-vls-scope="${id}">${lbl}</button>`).join('')}
    </div>`;
  }

  function render() {
    const total = getTotalBytes();
    const dedup = state.apiEstimate && state.apiEstimate.dedup_saved_bytes ? state.apiEstimate.dedup_saved_bytes : 0;
    const warnings = (state.apiEstimate && Array.isArray(state.apiEstimate.warnings)) ? state.apiEstimate.warnings : [];
    const capPct = Math.min(100, Math.max(2, Math.round(((total * 1.1) / Math.max(1, state.storageAvailBytes)) * 100)));

    widget.innerHTML = `
      <div class="vls-drawer-head">
        <strong>Layer Store &amp; Cart</strong>
        <span class="vls-pill sage vls-mono">${state.cart.size} layers · ${fmtBytes(total)}</span>
      </div>
      ${renderScopeSeg()}
      ${dedup > 0 ? `<div class="vls-alert sage">✓ PACE + Polygon tile-union dedup saved <strong class="vls-mono">${fmtBytes(dedup)}</strong></div>` : ''}
      ${warnings.length > 0 ? `<div class="vls-alert critical">⚠ ${esc(warnings[0].message)}</div>` : ''}
      <div style="display:flex;gap:6px;">
        <button type="button" class="vls-btn primary" id="btn-viewer-open-store" style="flex:1;" data-vls-act="open-studio">Open Layer Store &amp; Cart</button>
      </div>
    `;

    if (!state.overlayOpen) {
      backdrop.hidden = true;
      bindEvents(widget);
      return;
    }

    backdrop.hidden = false;
    const q = state.search.trim().toLowerCase();
    const cards = CATALOG.filter((c) => {
      if (state.category !== 'all' && c.cat !== state.category) return false;
      if (!q) return true;
      return c.name.toLowerCase().includes(q) || c.desc.toLowerCase().includes(q) || c.zoom.toLowerCase().includes(q);
    });

    const savingsPct =
      state.apiEstimate && typeof state.apiEstimate.savings_vs_full_region_pct === 'number'
        ? state.apiEstimate.savings_vs_full_region_pct.toFixed(1)
        : '99.1';

    backdrop.innerHTML = `
      <section class="vls-studio" role="dialog" aria-modal="true" aria-label="NoSignalMaps Layer Store Studio">
        <header class="vls-studio-head">
          <div style="display:flex;align-items:center;gap:10px;">
            <strong style="font-size:16px;">Layer Store &amp; Pack Studio</strong>
            <span class="vls-pill sage">${esc(state.apiStatus)}</span>
            <span class="vls-pill cyan vls-mono">${state.areaMode === 'full_region' ? 'Full .zim' : `${savingsPct}% < full state`}</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px;">
            <span class="vls-pill">Dynamic /api/catalog/store-ui.js (&lt;1.5 MB viewer safe)</span>
            <button type="button" class="vls-btn" data-vls-act="close-studio">✕ Close</button>
          </div>
        </header>

        <div class="vls-studio-body">
          <div class="vls-catalog-pane">
            <div class="vls-catalog-toolbar">
              <div style="display:grid;grid-template-columns:1.1fr 1fr;gap:10px;align-items:center;">
                ${renderScopeSeg()}
                <div class="vls-search-row">
                  <input type="search" class="vls-search" id="vls-search" value="${esc(state.search)}" placeholder="Search 18 verified layers (LiDAR, UHD, Routing, Addresses, Marine, RF…)" />
                </div>
              </div>
              <div class="vls-cats">
                ${CATEGORIES.map((c) => `<button type="button" class="vls-cat ${state.category === c.id ? 'active' : ''}" data-vls-cat="${c.id}">${esc(c.label)}</button>`).join('')}
              </div>
            </div>

            <div class="vls-catalog-scroll">
              <div class="vls-grid">
                ${cards.map((c) => {
                  const inCart = state.cart.has(c.id);
                  const sz = getRowBytes(c.id);
                  return `<article class="vls-card ${inCart ? 'in-cart' : ''}">
                    <div class="vls-card-media" data-vls-toggle="${c.id}">
                      <img class="vls-thumb" src="/api/catalog/previews/${c.preview}" alt="${esc(c.name)}" />
                      <div class="vls-media-top">
                        <span class="vls-pill ${c.uhd ? 'uhd' : ''} vls-mono">${esc(c.zoom)}</span>
                        <span class="vls-pill ${c.heavy ? 'amber' : 'sage'} vls-mono">${fmtBytes(sz)}</span>
                      </div>
                    </div>
                    <div class="vls-card-body">
                      <div class="vls-card-title">${esc(c.name)}</div>
                      <div class="vls-card-desc">${esc(c.desc)}</div>
                      <button type="button" class="vls-btn ${inCart ? 'sage' : ''}" style="min-height:34px;font-size:11px;" data-vls-toggle="${c.id}">
                        ${inCart ? '✓ In Cart' : '+ Add to Cart'}
                      </button>
                    </div>
                  </article>`;
                }).join('')}
              </div>
            </div>
          </div>

          <aside class="vls-cart-rail">
            <div class="vls-rail-scroll">
              <div style="display:flex;justify-content:space-between;align-items:center;">
                <strong style="font-size:12px;text-transform:uppercase;color:var(--v-muted);">Saved Presets</strong>
                <span class="vls-pill sage">nosignalmaps.layer-preset.v1</span>
              </div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;">
                ${PRESETS.map((p) => `<button type="button" class="vls-cat ${state.activePresetId === p.id ? 'active' : ''}" data-vls-preset="${p.id}">${esc(p.name)}</button>`).join('')}
              </div>

              ${warnings.map((w) => `<div class="vls-alert critical">
                <strong>⚠ ${esc(w.code.replace(/_/g, ' '))}</strong>
                <div>${esc(w.message)}</div>
                ${w.code === 'current_view_too_wide' || w.code === 'uhd_zoom_explosion'
                  ? `<div style="display:flex;gap:5px;"><button type="button" class="vls-btn primary" style="min-height:30px;font-size:11px;flex:1;" data-vls-act="clamp-uhd">Clamp UHD 1 mi</button><button type="button" class="vls-btn" style="min-height:30px;font-size:11px;flex:1;" data-vls-scope="pace">Switch PACE</button></div>`
                  : ''}
              </div>`).join('')}

              ${dedup > 0 ? `<div class="vls-alert sage"><strong>Tile-Union Dedup Active</strong><div>Overlapping PACE + Polygon tiles saved <strong class="vls-mono">${fmtBytes(dedup)}</strong>.</div></div>` : ''}

              <strong style="font-size:12px;text-transform:uppercase;color:var(--v-muted);">Download Cart (${state.cart.size} layers)</strong>
              <div style="display:flex;flex-direction:column;gap:6px;">
                ${Array.from(state.cart).map((id) => {
                  const d = BY_ID[id];
                  if (!d) return '';
                  return `<div class="vls-cart-item">
                    <img class="vls-thumb" src="/api/catalog/previews/${d.preview}" alt="${esc(d.name)}" />
                    <div class="vls-cart-item-txt">
                      <strong>${esc(d.name)}</strong>
                      <span>${esc(d.zoom)}</span>
                    </div>
                    <span class="vls-mono" style="font-size:11px;color:${d.heavy ? 'var(--v-amber)' : 'var(--v-sage)'};">${fmtBytes(getRowBytes(id))}</span>
                    <button type="button" class="vls-btn" style="min-height:28px;padding:0 8px;" data-vls-toggle="${id}">×</button>
                  </div>`;
                }).join('')}
              </div>
            </div>

            <div class="vls-rail-foot">
              <div style="display:flex;justify-content:space-between;font-size:11px;">
                <span>Browser Storage Quota</span>
                <span class="vls-mono">${fmtBytes(state.storageAvailBytes)} free</span>
              </div>
              <div class="vls-cap-track"><div class="vls-cap-fill" style="width:${capPct}%;"></div></div>
              <div style="display:flex;justify-content:space-between;align-items:baseline;">
                <span style="font-size:12px;color:var(--v-prose);">Preflight Total</span>
                <strong class="vls-mono" style="font-size:17px;color:var(--v-terracotta);">${fmtBytes(total)}</strong>
              </div>
              <button type="button" class="vls-btn primary" data-vls-act="apply-slice">
                Apply Cart &amp; Slice Mission Pack (${fmtBytes(total)})
              </button>
            </div>
          </aside>
        </div>
      </section>
    `;

    bindEvents(widget);
    bindEvents(backdrop);
  }

  function bindEvents(root) {
    root.querySelectorAll('[data-vls-scope]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.areaMode = btn.dataset.vlsScope;
        render();
        void refreshEstimate();
      });
    });
    root.querySelectorAll('[data-vls-cat]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.category = btn.dataset.vlsCat;
        render();
      });
    });
    root.querySelectorAll('[data-vls-toggle]').forEach((el) => {
      el.addEventListener('click', () => {
        const id = el.dataset.vlsToggle;
        if (state.cart.has(id)) {
          state.cart.delete(id);
          for (const item of CATALOG) {
            if (item.req.includes(id)) state.cart.delete(item.id);
          }
        } else {
          const d = BY_ID[id];
          if (d) {
            for (const reqId of d.req) state.cart.add(reqId);
            state.cart.add(id);
          }
        }
        state.activePresetId = '';
        render();
        void refreshEstimate();
      });
    });
    root.querySelectorAll('[data-vls-preset]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const p = PRESETS.find((x) => x.id === btn.dataset.vlsPreset);
        if (!p) return;
        state.cart = new Set(p.layers);
        state.activePresetId = p.id;
        render();
        void refreshEstimate();
      });
    });
    const searchEl = root.querySelector('#vls-search');
    if (searchEl) {
      searchEl.addEventListener('input', () => {
        state.search = searchEl.value;
        const pos = searchEl.selectionStart || state.search.length;
        render();
        const next = backdrop.querySelector('#vls-search');
        if (next) {
          next.focus();
          next.setSelectionRange(pos, pos);
        }
      });
    }
    root.querySelectorAll('[data-vls-act]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const act = btn.dataset.vlsAct;
        if (act === 'open-studio') {
          state.overlayOpen = true;
          render();
          void refreshEstimate();
        } else if (act === 'close-studio') {
          state.overlayOpen = false;
          render();
        } else if (act === 'clamp-uhd') {
          state.clampUhd1Mi = true;
          render();
          void refreshEstimate();
        } else if (act === 'apply-slice') {
          syncWindowCart();
          state.overlayOpen = false;
          render();
          if (ctx.slicer && typeof ctx.slicer.refreshEstimate === 'function') {
            void ctx.slicer.refreshEstimate();
          }
        }
      });
    });
  }

  window.__nsViewerStore = {
    open: () => {
      state.overlayOpen = true;
      render();
      void refreshEstimate();
    },
    setAreaMode: (m) => {
      state.areaMode = m;
      render();
      void refreshEstimate();
    },
    getState: () => ({ ...state, cart: Array.from(state.cart) }),
  };

  syncWindowCart();
  render();
  void refreshEstimate();
}

bootViewerLayerStore();
