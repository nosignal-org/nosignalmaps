import * as maplibregl from 'maplibre-gl';
import './tactical.css';
import {
  MOBILE_LOS_FREQ_PRESETS,
  MobileLosToolController,
  renderMobileLosSvg,
  type LosControllerState,
  type MobileLosFreqId,
} from './los_tool';
import {
  MOBILE_VIEWSHED_RADII_KM,
  MobileViewshedToolController,
  type MobileViewshedRadiusKm,
  type ViewshedControllerState,
  type ViewshedMode,
} from './viewshed_tool';
import {
  MobileRouteToolController,
  renderRouteProfileSvg,
  type MobileRouteMode,
  type RouteControllerState,
} from './route_tool';

export type TacticalTabId = 'los' | 'viewshed' | 'route';

export interface TacticalToolsOptions {
  getTrailsGeoJson?: () => GeoJSON.FeatureCollection | undefined;
  onToast?: (msg: string) => void;
  onToggle?: (open: boolean) => void;
  railContainer?: HTMLElement | null;
  sheetContainer?: HTMLElement | null;
}

export interface TacticalToolsHandle {
  open: (tab?: TacticalTabId) => void;
  close: () => void;
  isOpen: () => boolean;
  isPicking: () => boolean;
  syncMapLayers: () => void;
  notifyTrailsUpdated: () => void;
  destroy: () => void;
}

function fmtCoord(pt: [number, number]): string {
  return `${pt[1].toFixed(4)}, ${pt[0].toFixed(4)}`;
}

function fmtDuration(min: number): string {
  const rounded = Math.max(1, Math.round(min));
  if (rounded < 60) return `${rounded}m`;
  const h = Math.floor(rounded / 60);
  const m = rounded % 60;
  return m > 0 ? `${h}h ${m}m` : `${h}h`;
}

export function createTacticalToolsPanel(
  map: maplibregl.Map,
  opts: TacticalToolsOptions = {},
): TacticalToolsHandle {
  if (typeof document === 'undefined') {
    return {
      open: () => {},
      close: () => {},
      isOpen: () => false,
      isPicking: () => false,
      syncMapLayers: () => {},
      notifyTrailsUpdated: () => {},
      destroy: () => {},
    };
  }

  let activeTab: TacticalTabId = 'los';
  let sheetOpen = false;
  let pickModeActive = false;

  const getTrails = () => opts.getTrailsGeoJson?.();

  const losCtrl = new MobileLosToolController(map, () => render());
  const viewshedCtrl = new MobileViewshedToolController(map, () => render());
  const routeCtrl = new MobileRouteToolController(map, getTrails, () => render());

  // --- Floating Rail "Tools" Pill ---
  const railBtn = document.createElement('button');
  railBtn.type = 'button';
  railBtn.id = 'btn-tactical-tools';
  railBtn.className = 'tactical-rail-pill';
  railBtn.title = 'Tactical Tools (LOS · Viewshed · Route)';
  railBtn.setAttribute('aria-label', 'Open tactical tools');
  railBtn.setAttribute('aria-expanded', 'false');
  railBtn.innerHTML =
    `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">` +
    `<circle cx="12" cy="12" r="9"></circle>` +
    `<line x1="12" y1="3" x2="12" y2="7"></line>` +
    `<line x1="12" y1="17" x2="12" y2="21"></line>` +
    `<line x1="3" y1="12" x2="7" y2="12"></line>` +
    `<line x1="17" y1="12" x2="21" y2="12"></line>` +
    `</svg>` +
    `<span class="tactical-rail-pill-label">Tools</span>` +
    `<span class="tactical-rail-dot" hidden aria-hidden="true"></span>`;

  const railDot = railBtn.querySelector<HTMLElement>('.tactical-rail-dot')!;
  let fallbackRailWrap: HTMLElement | null = null;
  const targetRail = opts.railContainer ?? document.querySelector<HTMLElement>('.map-rail');
  if (targetRail) {
    targetRail.appendChild(railBtn);
  } else {
    fallbackRailWrap = document.createElement('div');
    fallbackRailWrap.className = 'tactical-rail-fallback';
    fallbackRailWrap.appendChild(railBtn);
    (opts.sheetContainer ?? document.body).appendChild(fallbackRailWrap);
  }

  // --- Floating Compact Pick-Mode Banner ---
  const pickBanner = document.createElement('div');
  pickBanner.className = 'tactical-pick-banner';
  pickBanner.hidden = true;
  pickBanner.innerHTML =
    `<span class="tactical-pick-banner-text"></span>` +
    `<button type="button" class="tactical-pick-banner-btn" data-pick-action="sheet">Sheet</button>` +
    `<button type="button" class="tactical-pick-banner-btn" data-pick-action="done">Done</button>`;
  const pickBannerText = pickBanner.querySelector<HTMLElement>('.tactical-pick-banner-text')!;
  (opts.sheetContainer ?? document.body).appendChild(pickBanner);

  // --- Bottom Sheet ---
  const sheet = document.createElement('section');
  sheet.id = 'tactical-tools-sheet';
  sheet.className = 'tactical-sheet';
  sheet.hidden = true;
  sheet.setAttribute('aria-label', 'Tactical analysis tools');
  sheet.innerHTML = `
    <div class="tactical-sheet-head">
      <div class="tactical-sheet-handle" aria-hidden="true"></div>
      <div class="tactical-tabs" role="tablist" aria-label="Tactical tools">
        <button type="button" class="tactical-tab active" role="tab" data-tab="los" aria-selected="true">LOS</button>
        <button type="button" class="tactical-tab" role="tab" data-tab="viewshed" aria-selected="false">Viewshed</button>
        <button type="button" class="tactical-tab" role="tab" data-tab="route" aria-selected="false">Route</button>
      </div>
      <div class="tactical-head-actions">
        <button type="button" class="tactical-icon-btn" data-action="close" aria-label="Close tactical tools">✕</button>
      </div>
    </div>
    <div class="tactical-sheet-body">
      <div class="tactical-pane" data-pane="los"></div>
      <div class="tactical-pane" data-pane="viewshed" hidden></div>
      <div class="tactical-pane" data-pane="route" hidden></div>
    </div>
  `;
  (opts.sheetContainer ?? document.body).appendChild(sheet);

  const tabBtns = Array.from(sheet.querySelectorAll<HTMLButtonElement>('.tactical-tab'));
  const losPane = sheet.querySelector<HTMLElement>('[data-pane="los"]')!;
  const viewshedPane = sheet.querySelector<HTMLElement>('[data-pane="viewshed"]')!;
  const routePane = sheet.querySelector<HTMLElement>('[data-pane="route"]')!;

  // Build static pane skeletons once so range sliders / number inputs keep smooth interaction
  losPane.innerHTML = `
    <div class="tactical-row-nowrap">
      <button type="button" class="tactical-btn primary" data-los-action="pick">Tap A → B on Map</button>
      <button type="button" class="tactical-btn" data-los-action="center">+ Center</button>
    </div>
    <div class="tactical-chips" role="group" aria-label="Frequency preset">
      ${MOBILE_LOS_FREQ_PRESETS.map(
        (p) =>
          `<button type="button" class="tactical-chip" data-los-freq="${p.id}">${p.shortLabel}</button>`,
      ).join('')}
    </div>
    <div class="tactical-fields">
      <div class="tactical-field">
        <label for="tactical-los-obs-h">Observer H (m)</label>
        <input id="tactical-los-obs-h" class="tactical-input" type="number" min="0" max="500" step="1" value="2" inputmode="decimal" />
      </div>
      <div class="tactical-field">
        <label for="tactical-los-tgt-h">Target H (m)</label>
        <input id="tactical-los-tgt-h" class="tactical-input" type="number" min="0" max="500" step="1" value="2" inputmode="decimal" />
      </div>
    </div>
    <div class="tactical-status-card" data-los-status></div>
    <div class="tactical-chart-wrap" data-los-chart hidden></div>
    <div class="tactical-row-nowrap">
      <button type="button" class="tactical-btn" data-los-action="reverse">Reverse A ↔ B</button>
      <button type="button" class="tactical-btn danger" data-los-action="clear">Clear</button>
    </div>
  `;

  viewshedPane.innerHTML = `
    <div class="tactical-row-nowrap">
      <button type="button" class="tactical-btn primary" data-vs-action="pick">Tap Observer Pin</button>
      <button type="button" class="tactical-btn" data-vs-action="center">At Center</button>
    </div>
    <div class="tactical-chips" role="group" aria-label="Viewshed radius">
      ${MOBILE_VIEWSHED_RADII_KM.map(
        (r) => `<button type="button" class="tactical-chip" data-vs-radius="${r}">${r} km</button>`,
      ).join('')}
    </div>
    <div class="tactical-chips" role="group" aria-label="Viewshed mode">
      <button type="button" class="tactical-chip" data-vs-mode="optical">Optical</button>
      <button type="button" class="tactical-chip" data-vs-mode="915">915 LoRa</button>
      <button type="button" class="tactical-chip" data-vs-mode="146">146 VHF</button>
    </div>
    <div class="tactical-fields">
      <div class="tactical-field">
        <label for="tactical-vs-obs-h">Observer H (m)</label>
        <input id="tactical-vs-obs-h" class="tactical-input" type="number" min="0.5" max="500" step="1" value="2" inputmode="decimal" />
      </div>
      <div class="tactical-field">
        <label for="tactical-vs-tgt-h">Target H (m)</label>
        <input id="tactical-vs-tgt-h" class="tactical-input" type="number" min="0" max="500" step="1" value="2" inputmode="decimal" />
      </div>
    </div>
    <div class="tactical-slider-row">
      <span class="tactical-hint" style="white-space:nowrap;">Opacity</span>
      <input type="range" id="tactical-vs-opacity" min="15" max="95" step="5" value="65" aria-label="Viewshed overlay opacity" />
      <strong data-vs-opacity-val style="font-family:var(--font-mono,monospace);font-size:12px;min-width:38px;text-align:right;">65%</strong>
      <button type="button" class="tactical-btn" data-vs-action="toggle-vis" style="flex:0 0 auto;min-width:68px;">Hide</button>
    </div>
    <div class="tactical-status-card" data-vs-status></div>
    <div class="tactical-row-nowrap">
      <button type="button" class="tactical-btn" data-vs-action="toggle-red">Obstructed: Off</button>
      <button type="button" class="tactical-btn danger" data-vs-action="clear">Clear</button>
    </div>
  `;

  routePane.innerHTML = `
    <div class="tactical-row-nowrap">
      <button type="button" class="tactical-btn primary" data-rt-action="pick">Tap Waypoints</button>
      <button type="button" class="tactical-btn" data-rt-action="center">+ Center WP</button>
    </div>
    <div class="tactical-chips" role="group" aria-label="Routing engine">
      <button type="button" class="tactical-chip" data-rt-mode="auto">Auto (Trails+DEM)</button>
      <button type="button" class="tactical-chip" data-rt-mode="dem-offtrail">DEM Slope A*</button>
    </div>
    <div class="tactical-status-card" data-rt-status></div>
    <div class="tactical-chart-wrap" data-rt-chart hidden></div>
    <div class="tactical-row-nowrap">
      <button type="button" class="tactical-btn" data-rt-action="undo">Undo</button>
      <button type="button" class="tactical-btn" data-rt-action="reverse">Reverse</button>
      <button type="button" class="tactical-btn danger" data-rt-action="clear">Clear</button>
    </div>
    <button type="button" class="tactical-btn primary" data-rt-action="export-gpx" disabled>Export GPX</button>
  `;

  const losObsInput = losPane.querySelector<HTMLInputElement>('#tactical-los-obs-h')!;
  const losTgtInput = losPane.querySelector<HTMLInputElement>('#tactical-los-tgt-h')!;
  const losStatusBox = losPane.querySelector<HTMLElement>('[data-los-status]')!;
  const losChartWrap = losPane.querySelector<HTMLElement>('[data-los-chart]')!;

  const vsObsInput = viewshedPane.querySelector<HTMLInputElement>('#tactical-vs-obs-h')!;
  const vsTgtInput = viewshedPane.querySelector<HTMLInputElement>('#tactical-vs-tgt-h')!;
  const vsOpacitySlider = viewshedPane.querySelector<HTMLInputElement>('#tactical-vs-opacity')!;
  const vsOpacityVal = viewshedPane.querySelector<HTMLElement>('[data-vs-opacity-val]')!;
  const vsToggleVisBtn = viewshedPane.querySelector<HTMLButtonElement>('[data-vs-action="toggle-vis"]')!;
  const vsToggleRedBtn = viewshedPane.querySelector<HTMLButtonElement>('[data-vs-action="toggle-red"]')!;
  const vsStatusBox = viewshedPane.querySelector<HTMLElement>('[data-vs-status]')!;

  const rtStatusBox = routePane.querySelector<HTMLElement>('[data-rt-status]')!;
  const rtChartWrap = routePane.querySelector<HTMLElement>('[data-rt-chart]')!;
  const rtExportBtn = routePane.querySelector<HTMLButtonElement>('[data-rt-action="export-gpx"]')!;

  const setActiveTab = (tab: TacticalTabId) => {
    activeTab = tab;
    for (const btn of tabBtns) {
      const isCur = btn.dataset.tab === tab;
      btn.classList.toggle('active', isCur);
      btn.setAttribute('aria-selected', isCur ? 'true' : 'false');
    }
    losPane.hidden = tab !== 'los';
    viewshedPane.hidden = tab !== 'viewshed';
    routePane.hidden = tab !== 'route';
    render();
  };

  const setSheetOpen = (open: boolean) => {
    const changed = sheetOpen !== open;
    sheetOpen = open;
    sheet.hidden = !open;
    railBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (!open && !pickModeActive) {
      pickBanner.hidden = true;
    }
    if (changed) {
      opts.onToggle?.(open);
    }
    render();
  };

  const startPickMode = () => {
    pickModeActive = true;
    // Collapse sheet while picking so the full map is open for tapping
    sheetOpen = false;
    sheet.hidden = true;
    railBtn.setAttribute('aria-expanded', 'false');
    render();
  };

  const stopPickMode = (reopenSheet: boolean) => {
    pickModeActive = false;
    if (reopenSheet) {
      const changed = !sheetOpen;
      sheetOpen = true;
      sheet.hidden = false;
      railBtn.setAttribute('aria-expanded', 'true');
      if (changed) opts.onToggle?.(true);
    }
    render();
  };

  const renderLosStatus = (st: LosControllerState) => {
    for (const chip of losPane.querySelectorAll<HTMLButtonElement>('[data-los-freq]')) {
      chip.classList.toggle('active', chip.dataset.losFreq === st.freq);
    }
    if (document.activeElement !== losObsInput) losObsInput.value = String(st.observerHeightM);
    if (document.activeElement !== losTgtInput) losTgtInput.value = String(st.targetHeightM);

    const revBtn = losPane.querySelector<HTMLButtonElement>('[data-los-action="reverse"]')!;
    const clrBtn = losPane.querySelector<HTMLButtonElement>('[data-los-action="clear"]')!;
    revBtn.disabled = !st.pointA && !st.pointB;
    clrBtn.disabled = !st.pointA && !st.pointB;

    if (st.computing) {
      losStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge">Computing LOS…</span></div>` +
        `<div class="tactical-hint">Sampling DEM profile and 60% 1st-Fresnel zone…</div>`;
      return;
    }
    if (st.error) {
      losStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge blocked">Error</span></div>` +
        `<div class="tactical-hint"></div>`;
      losStatusBox.querySelector('.tactical-hint')!.textContent = st.error;
      losChartWrap.hidden = true;
      return;
    }
    if (!st.pointA) {
      losStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge">Ready</span></div>` +
        `<div class="tactical-hint">Tap two points directly on the map (or <strong>Tap A → B on Map</strong> for full-screen picking).</div>`;
      losChartWrap.hidden = true;
      return;
    }
    if (!st.pointB || !st.result) {
      losStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge">Point A Set</span></div>` +
        `<div class="tactical-hint">A: ${fmtCoord(st.pointA)} · Tap map or <strong>+ Center</strong> to set Point B.</div>`;
      losChartWrap.hidden = true;
      return;
    }

    const r = st.result;
    const badgeCls = r.clear ? 'clear' : 'blocked';
    const marginStr = `${r.clearanceMarginM >= 0 ? '+' : ''}${r.clearanceMarginM.toFixed(1)}m`;
    const statusText = r.clear ? `CLEAR (${marginStr})` : `OBSTRUCTED (${marginStr})`;
    const freqLabel = MOBILE_LOS_FREQ_PRESETS.find((p) => p.id === r.freq)?.label ?? r.freq;

    losStatusBox.innerHTML = `
      <div class="tactical-status-head">
        <span class="tactical-badge ${badgeCls}">${statusText}</span>
        <span class="tactical-hint">${freqLabel}</span>
      </div>
      <div class="tactical-stats-grid">
        <div class="tactical-stat"><span>Dist</span><strong>${r.distanceKm.toFixed(2)} km</strong></div>
        <div class="tactical-stat"><span>Fresnel</span><strong>${r.maxFresnelRadiusM.toFixed(1)} m</strong></div>
        <div class="tactical-stat"><span>Gain</span><strong>+${Math.round(r.elevGainM)}m</strong></div>
        <div class="tactical-stat"><span>Slope</span><strong>${r.maxSlopeDeg.toFixed(0)}°</strong></div>
      </div>
      ${
        !r.hasTerrainData
          ? `<div class="tactical-hint">No DEM tiles mounted at this location — flat baseline used.</div>`
          : ''
      }
    `;
    losChartWrap.innerHTML = renderMobileLosSvg(r);
    losChartWrap.hidden = false;
  };

  const renderViewshedStatus = (st: ViewshedControllerState) => {
    for (const chip of viewshedPane.querySelectorAll<HTMLButtonElement>('[data-vs-radius]')) {
      chip.classList.toggle('active', Number(chip.dataset.vsRadius) === st.radiusKm);
    }
    for (const chip of viewshedPane.querySelectorAll<HTMLButtonElement>('[data-vs-mode]')) {
      chip.classList.toggle('active', chip.dataset.vsMode === st.mode);
    }
    if (document.activeElement !== vsObsInput) vsObsInput.value = String(st.obsHeightM);
    if (document.activeElement !== vsTgtInput) vsTgtInput.value = String(st.targetHeightM);
    vsOpacitySlider.value = String(Math.round(st.opacity * 100));
    vsOpacityVal.textContent = `${Math.round(st.opacity * 100)}%`;
    vsToggleVisBtn.textContent = st.visible ? 'Hide' : 'Show';
    vsToggleRedBtn.textContent = st.showObstructedRed ? 'Obstructed: Red' : 'Obstructed: Off';
    viewshedPane.querySelector<HTMLButtonElement>('[data-vs-action="clear"]')!.disabled =
      !st.observer && !st.result;

    if (st.computing) {
      vsStatusBox.innerHTML = `
        <div class="tactical-status-head">
          <span class="tactical-badge">Computing ${st.progressPct}%</span>
          <span class="tactical-hint">360 rays · ${st.radiusKm} km</span>
        </div>
        <div class="tactical-progress-track">
          <div class="tactical-progress-fill" style="width:${st.progressPct}%"></div>
        </div>
      `;
      return;
    }
    if (st.error) {
      vsStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge blocked">Error</span></div>` +
        `<div class="tactical-hint"></div>`;
      vsStatusBox.querySelector('.tactical-hint')!.textContent = st.error;
      return;
    }
    if (!st.result) {
      vsStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge">360° Mobile</span><span class="tactical-hint">${st.radiusKm} km · 360 rays</span></div>` +
        `<div class="tactical-hint">Tap directly on the map (or <strong>Tap Observer Pin</strong> / <strong>At Center</strong>) to render visible terrain coverage.</div>`;
      return;
    }
    const r = st.result;
    const engineLabel = r.engine === 'worker' ? 'Worker' : 'Chunked Main';
    vsStatusBox.innerHTML = `
      <div class="tactical-status-head">
        <span class="tactical-badge clear">${r.visiblePct.toFixed(1)}% Visible</span>
        <span class="tactical-hint">${engineLabel} · ${Math.round(r.elapsedMs)}ms</span>
      </div>
      <div class="tactical-stats-grid">
        <div class="tactical-stat"><span>Obs Elev</span><strong>${Math.round(r.observerElevM)}m</strong></div>
        <div class="tactical-stat"><span>Max Range</span><strong>${(r.maxVisibleDistM / 1000).toFixed(1)}km</strong></div>
        <div class="tactical-stat"><span>Radius</span><strong>${r.params.radiusKm} km</strong></div>
        <div class="tactical-stat"><span>Rays</span><strong>${r.params.azimuthCount}</strong></div>
      </div>
      ${
        !r.hasTerrainData
          ? `<div class="tactical-hint">No DEM tiles mounted in viewshed radius — download a Terrain pack for terrain shading.</div>`
          : ''
      }
    `;
  };

  const renderRouteStatus = (st: RouteControllerState) => {
    for (const chip of routePane.querySelectorAll<HTMLButtonElement>('[data-rt-mode]')) {
      chip.classList.toggle('active', chip.dataset.rtMode === st.mode);
    }
    routePane.querySelector<HTMLButtonElement>('[data-rt-action="undo"]')!.disabled =
      st.waypoints.length === 0;
    routePane.querySelector<HTMLButtonElement>('[data-rt-action="reverse"]')!.disabled =
      st.waypoints.length < 2;
    routePane.querySelector<HTMLButtonElement>('[data-rt-action="clear"]')!.disabled =
      st.waypoints.length === 0;
    rtExportBtn.disabled = !st.result;

    if (st.computing) {
      rtStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge">Routing A*…</span><span class="tactical-hint">${st.waypoints.length} waypoints</span></div>` +
        `<div class="tactical-hint">Computing offline trail / DEM slope-cost A* path…</div>`;
      return;
    }
    if (st.error) {
      rtStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge blocked">Error</span></div>` +
        `<div class="tactical-hint"></div>`;
      rtStatusBox.querySelector('.tactical-hint')!.textContent = st.error;
      rtChartWrap.hidden = true;
      return;
    }
    if (st.waypoints.length < 2 || !st.result) {
      const trailHint =
        st.trailsFeatureCount > 0
          ? `${st.trailsFeatureCount} trail segments loaded + DEM slope A* fallback.`
          : 'No trail pack loaded — automatic DEM slope-cost A* fallback active.';
      rtStatusBox.innerHTML =
        `<div class="tactical-status-head"><span class="tactical-badge">${st.waypoints.length} WP</span><span class="tactical-hint">${st.mode === 'auto' ? 'Auto' : 'DEM A*'}</span></div>` +
        `<div class="tactical-hint">${st.waypoints.length === 0 ? 'Tap 2+ waypoints on map to plan an offline route.' : 'Add at least 1 more waypoint to compute route.'} ${trailHint}</div>`;
      rtChartWrap.hidden = true;
      return;
    }

    const r = st.result;
    const engineBadge =
      r.snappedTrailLegs > 0 && r.usedDemFallback
        ? 'Trail + DEM A*'
        : r.snappedTrailLegs > 0
          ? 'Trail A*'
          : r.usedDemFallback
            ? 'DEM Slope A*'
            : 'Direct Offline';

    rtStatusBox.innerHTML = `
      <div class="tactical-status-head">
        <span class="tactical-badge clear">${engineBadge}</span>
        <span class="tactical-hint">${r.waypoints.length} WPs · ${r.distanceMi.toFixed(2)} mi</span>
      </div>
      <div class="tactical-stats-grid">
        <div class="tactical-stat"><span>Dist</span><strong>${r.distanceKm.toFixed(2)}km</strong></div>
        <div class="tactical-stat"><span>Gain</span><strong>+${r.ascentM}m</strong></div>
        <div class="tactical-stat"><span>Loss</span><strong>-${r.descentM}m</strong></div>
        <div class="tactical-stat"><span>ETA</span><strong>${fmtDuration(r.durationMin)}</strong></div>
      </div>
    `;
    rtChartWrap.innerHTML = renderRouteProfileSvg(r);
    rtChartWrap.hidden = false;
  };

  const renderPickBanner = () => {
    if (!pickModeActive) {
      pickBanner.hidden = true;
      return;
    }
    pickBanner.hidden = false;
    if (activeTab === 'los') {
      const st = losCtrl.getState();
      pickBannerText.textContent = !st.pointA
        ? 'LOS: Tap Point A on map'
        : !st.pointB
          ? 'LOS: Tap Point B on map'
          : 'LOS: Tap map to set new A → B';
    } else if (activeTab === 'viewshed') {
      pickBannerText.textContent = 'Viewshed: Tap observer location';
    } else {
      const count = routeCtrl.getState().waypoints.length;
      pickBannerText.textContent = `Route: Tap map to add WP (${count})`;
    }
  };

  const render = () => {
    const anyOverlay = losCtrl.hasOverlay() || viewshedCtrl.hasOverlay() || routeCtrl.hasOverlay();
    railDot.hidden = !anyOverlay;
    railBtn.classList.toggle('active', sheetOpen || pickModeActive || anyOverlay);
    renderPickBanner();
    renderLosStatus(losCtrl.getState());
    renderViewshedStatus(viewshedCtrl.getState());
    renderRouteStatus(routeCtrl.getState());
  };

  // --- Event Wiring ---
  railBtn.addEventListener('click', () => {
    if (pickModeActive) {
      stopPickMode(true);
      return;
    }
    setSheetOpen(!sheetOpen);
  });

  pickBanner.addEventListener('click', (ev) => {
    const btn = (ev.target as HTMLElement).closest<HTMLButtonElement>('[data-pick-action]');
    if (!btn) return;
    if (btn.dataset.pickAction === 'sheet') {
      stopPickMode(true);
    } else {
      stopPickMode(false);
    }
  });

  sheet.addEventListener('click', (ev) => {
    const target = ev.target as HTMLElement;

    const tabBtn = target.closest<HTMLButtonElement>('.tactical-tab');
    if (tabBtn?.dataset.tab) {
      setActiveTab(tabBtn.dataset.tab as TacticalTabId);
      return;
    }
    if (target.closest('[data-action="close"]')) {
      pickModeActive = false;
      setSheetOpen(false);
      return;
    }

    // LOS controls
    const losFreqBtn = target.closest<HTMLButtonElement>('[data-los-freq]');
    if (losFreqBtn?.dataset.losFreq) {
      losCtrl.setFreq(losFreqBtn.dataset.losFreq as MobileLosFreqId);
      return;
    }
    const losAct = target.closest<HTMLButtonElement>('[data-los-action]')?.dataset.losAction;
    if (losAct === 'pick') {
      startPickMode();
      return;
    }
    if (losAct === 'center') {
      const c = map.getCenter();
      losCtrl.handleMapTap(c.lng, c.lat);
      return;
    }
    if (losAct === 'reverse') {
      losCtrl.reverse();
      return;
    }
    if (losAct === 'clear') {
      losCtrl.clear();
      return;
    }

    // Viewshed controls
    const vsRadBtn = target.closest<HTMLButtonElement>('[data-vs-radius]');
    if (vsRadBtn?.dataset.vsRadius) {
      viewshedCtrl.setRadiusKm(Number(vsRadBtn.dataset.vsRadius) as MobileViewshedRadiusKm);
      return;
    }
    const vsModeBtn = target.closest<HTMLButtonElement>('[data-vs-mode]');
    if (vsModeBtn?.dataset.vsMode) {
      viewshedCtrl.setMode(vsModeBtn.dataset.vsMode as ViewshedMode);
      return;
    }
    const vsAct = target.closest<HTMLButtonElement>('[data-vs-action]')?.dataset.vsAction;
    if (vsAct === 'pick') {
      startPickMode();
      return;
    }
    if (vsAct === 'center') {
      const c = map.getCenter();
      viewshedCtrl.setObserver(c.lng, c.lat);
      return;
    }
    if (vsAct === 'toggle-vis') {
      viewshedCtrl.toggleVisibility();
      return;
    }
    if (vsAct === 'toggle-red') {
      viewshedCtrl.setShowObstructedRed(!viewshedCtrl.getState().showObstructedRed);
      return;
    }
    if (vsAct === 'clear') {
      viewshedCtrl.clear();
      return;
    }

    // Route controls
    const rtModeBtn = target.closest<HTMLButtonElement>('[data-rt-mode]');
    if (rtModeBtn?.dataset.rtMode) {
      routeCtrl.setMode(rtModeBtn.dataset.rtMode as MobileRouteMode);
      return;
    }
    const rtAct = target.closest<HTMLButtonElement>('[data-rt-action]')?.dataset.rtAction;
    if (rtAct === 'pick') {
      startPickMode();
      return;
    }
    if (rtAct === 'center') {
      const c = map.getCenter();
      routeCtrl.addWaypoint(c.lng, c.lat);
      return;
    }
    if (rtAct === 'undo') {
      routeCtrl.undoWaypoint();
      return;
    }
    if (rtAct === 'reverse') {
      routeCtrl.reverse();
      return;
    }
    if (rtAct === 'clear') {
      routeCtrl.clear();
      return;
    }
    if (rtAct === 'export-gpx') {
      void routeCtrl.exportGpx().then((res) => {
        if (res) {
          opts.onToast?.(`Exported ${res.filename}`);
        }
      });
    }
  });

  // Numeric height & opacity inputs
  const onLosHeightChange = () => {
    losCtrl.setHeights(Number(losObsInput.value), Number(losTgtInput.value));
  };
  losObsInput.addEventListener('change', onLosHeightChange);
  losTgtInput.addEventListener('change', onLosHeightChange);

  const onVsHeightChange = () => {
    viewshedCtrl.setHeights(Number(vsObsInput.value), Number(vsTgtInput.value));
  };
  vsObsInput.addEventListener('change', onVsHeightChange);
  vsTgtInput.addEventListener('change', onVsHeightChange);

  vsOpacitySlider.addEventListener('input', () => {
    viewshedCtrl.setOpacity(Number(vsOpacitySlider.value) / 100);
  });

  // Map click handler — active when full-screen pick mode OR tactical sheet is open
  const handleMapClick = (e: maplibregl.MapMouseEvent) => {
    if (!pickModeActive && !sheetOpen) return;
    const { lng, lat } = e.lngLat;
    if (activeTab === 'los') {
      const step = losCtrl.handleMapTap(lng, lat);
      if (step === 'set-b' && pickModeActive) {
        // After 2nd tap in full-screen pick mode, reopen sheet to display the live Fresnel SVG chart
        stopPickMode(true);
      }
    } else if (activeTab === 'viewshed') {
      viewshedCtrl.setObserver(lng, lat);
      if (pickModeActive) {
        stopPickMode(true);
      }
    } else {
      routeCtrl.addWaypoint(lng, lat);
    }
  };
  map.on('click', handleMapClick);

  const syncMapLayers = () => {
    viewshedCtrl.syncMapLayers();
    losCtrl.syncMapLayers();
    routeCtrl.syncMapLayers();
  };
  map.on('styledata', syncMapLayers);
  map.on('load', syncMapLayers);

  render();

  return {
    open: (tab) => {
      if (tab) setActiveTab(tab);
      pickModeActive = false;
      setSheetOpen(true);
    },
    close: () => {
      pickModeActive = false;
      setSheetOpen(false);
    },
    isOpen: () => sheetOpen,
    isPicking: () => pickModeActive || sheetOpen,
    syncMapLayers,
    notifyTrailsUpdated: () => {
      routeCtrl.refreshTrailCount();
    },
    destroy: () => {
      map.off('click', handleMapClick);
      map.off('styledata', syncMapLayers);
      map.off('load', syncMapLayers);
      losCtrl.destroy();
      viewshedCtrl.destroy();
      routeCtrl.destroy();
      railBtn.remove();
      fallbackRailWrap?.remove();
      pickBanner.remove();
      sheet.remove();
    },
  };
}
