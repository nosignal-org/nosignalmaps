import type * as maplibregl from 'maplibre-gl';
import { circleRing } from './bullseye_ui';

export type AreaPickerIntent = 'default' | '3d';
export type AreaPickerMode = 'pace' | 'polygon';

export interface AreaPickerOpenOpts {
  intent?: AreaPickerIntent;
  mode?: AreaPickerMode;
  center?: [number, number];
  radiusMiles?: number;
  innerRadiusMiles?: number;
  outerRadiusMiles?: number;
  outerEnabled?: boolean;
  bbox?: [number, number, number, number];
  hideBar?: boolean;
}

export interface AreaPickerUpdate {
  areaMode: AreaPickerMode;
  center: [number, number];
  innerRadiusMiles: number;
  outerRadiusMiles: number;
  outerEnabled: boolean;
  innerBbox: [number, number, number, number];
  outerBbox: [number, number, number, number] | null;
  bbox: [number, number, number, number];
  polygon?: Array<[number, number]>;
  areaKm2: number;
  innerAreaKm2: number;
}

export interface AreaPickerResult extends AreaPickerUpdate {
  intent: AreaPickerIntent;
  step: 2;
  radiusMiles: number;
}

export interface PaceRingsChangeOpts {
  innerRadiusMiles?: number;
  outerRadiusMiles?: number;
  outerEnabled?: boolean;
  mode?: AreaPickerMode;
}

export interface AreaPickerHandle {
  open(opts?: AreaPickerOpenOpts): void;
  close(): void;
  isActive(): boolean;
  setCenter(center: [number, number]): void;
  setRings(opts: PaceRingsChangeOpts): void;
  handleMapClick(lng: number, lat: number): boolean;
  getState(): AreaPickerUpdate;
}

const SRC = 'nosignal-area-picker';
const LYR_OUTER_FILL = `${SRC}-outer-fill`;
const LYR_FILL = `${SRC}-fill`;
const LYR_RINGS = `${SRC}-rings`;
const LYR_STROKE = `${SRC}-stroke`;
const LYR_PTS = `${SRC}-pts`;
const LYRS = [LYR_OUTER_FILL, LYR_FILL, LYR_RINGS, LYR_STROKE, LYR_PTS] as const;

const MI_TO_KM = 1.609344;
const r5 = (n: number) => Math.round(n * 1e5) / 1e5;
const clamp = (n: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, n));

function bboxOf(pts: ReadonlyArray<[number, number]>): [number, number, number, number] {
  let w = 180, s = 90, e = -180, n = -90;
  for (const [x, y] of pts) {
    if (x < w) w = x;
    if (x > e) e = x;
    if (y < s) s = y;
    if (y > n) n = y;
  }
  return [r5(w), r5(s), r5(e), r5(n)];
}

function polyKm2(pts: ReadonlyArray<[number, number]>): number {
  if (pts.length < 3) return 0;
  const kx = 111.32 * Math.cos((pts.reduce((a, p) => a + p[1], 0) / pts.length) * Math.PI / 180);
  let s = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i], [x2, y2] = pts[(i + 1) % pts.length];
    s += x1 * kx * (y2 * 110.574) - x2 * kx * (y1 * 110.574);
  }
  return Math.abs(s) * 0.5;
}

export interface CreateAreaPickerOpts {
  embedDesktop?: boolean;
  onConfirm: (res: AreaPickerResult) => void;
  onUpdate?: (upd: AreaPickerUpdate) => void;
  onCancel?: () => void;
}

export function createAreaPicker(
  map: maplibregl.Map,
  optsOrConfirm: CreateAreaPickerOpts | ((res: AreaPickerResult) => void),
): AreaPickerHandle {
  const cfg: CreateAreaPickerOpts =
    typeof optsOrConfirm === 'function' ? { onConfirm: optsOrConfirm } : optsOrConfirm;

  let active = false;
  let intent: AreaPickerIntent = 'default';
  let mode: AreaPickerMode = 'pace';
  let innerRadius = 12;
  let outerRadius = 40;
  let outerEnabled = true;
  let compactPillOnly = Boolean(cfg.embedDesktop);
  let center: [number, number] = [-98.58, 39.83];
  let pts: Array<[number, number]> = [];

  const host = document.getElementById('app') ?? document.body;

  // Standalone full floating Area Picker Bar
  const bar = document.createElement('div');
  bar.id = 'area-picker-bar';
  bar.dataset.testid = 'area-picker-bar';
  bar.className = 'ap-bar';
  bar.hidden = true;
  bar.innerHTML =
    '<div class="ap-r" style="justify-content:space-between">' +
      '<div class="ap-r"><strong style="font-size:13px">Pick Offline Map Area</strong>' +
      '<span class="ap-3d" data-testid="picker-intent-3d-badge" hidden>3D Terrain Setup · Zoom &amp; pick your area</span></div>' +
      '<div class="ap-r">' +
        '<button type="button" id="picker-mode-pace" data-testid="picker-mode-pace" class="ap-m active" aria-pressed="true">PACE Bullseye</button>' +
        '<button type="button" id="picker-mode-polygon" data-testid="picker-mode-polygon" class="ap-m" aria-pressed="false">Draw Polygon</button>' +
      '</div>' +
    '</div>' +
    '<div class="ap-r">' +
      '<div class="ap-r" data-testid="picker-pace-controls">' +
        '<span class="ap-h"><span class="ap-dot-in"></span>3D Core</span>' +
        '<input id="picker-inner-radius-slider" data-testid="picker-inner-radius-slider" type="range" min="5" max="30" step="1" value="12">' +
        '<strong data-testid="picker-inner-radius-value">12 mi</strong>' +
        '<label class="ap-h" style="display:inline-flex;align-items:center;gap:4px;margin-left:6px;cursor:pointer">' +
          '<input id="picker-outer-toggle" data-testid="picker-outer-toggle" type="checkbox" checked>' +
          '<span class="ap-dot-out"></span>Outer' +
        '</label>' +
        '<input id="picker-radius-slider" data-testid="picker-radius-slider" type="range" min="20" max="100" step="5" value="40">' +
        '<strong data-testid="picker-radius-value">40 mi</strong>' +
      '</div>' +
      '<div class="ap-r" data-testid="picker-poly-controls" hidden>' +
        '<span class="ap-h" data-testid="picker-poly-hint">Click 3+ map points</span>' +
        '<button type="button" data-testid="picker-poly-undo" class="ap-m">Undo</button>' +
        '<button type="button" data-testid="picker-poly-clear" class="ap-m">Clear</button>' +
      '</div>' +
      '<div class="ap-s" data-testid="picker-area-summary"></div>' +
    '</div>' +
    '<div class="ap-r" style="justify-content:flex-end">' +
      '<button type="button" id="picker-next-layers" data-testid="picker-next-layers" class="tool-btn primary">Choose Layers for This Area →</button>' +
      '<button type="button" id="picker-cancel" data-testid="picker-cancel" class="tool-btn">Cancel</button>' +
    '</div>';
  host.appendChild(bar);

  // Slim top-center instruction pill for ?embed=desktop (when Desktop's right drawer hosts the sliders)
  const pill = document.createElement('div');
  pill.id = 'area-picker-pill';
  pill.dataset.testid = 'area-picker-pill';
  pill.className = 'ap-pill';
  pill.hidden = true;
  pill.innerHTML =
    '<span class="ap-dot-in"></span>' +
    '<span data-testid="area-picker-pill-text">Click map to move PACE center · Drag/zoom freely</span>' +
    '<span class="ap-pill-meta" data-testid="area-picker-pill-meta"></span>' +
    '<button type="button" data-testid="area-picker-pill-undo" class="ap-m" hidden>Undo</button>' +
    '<button type="button" data-testid="area-picker-pill-clear" class="ap-m" hidden>Clear</button>' +
    '<button type="button" data-testid="area-picker-pill-close" class="ap-m" aria-label="Exit area picker">✕</button>';
  host.appendChild(pill);

  const $ = <T extends HTMLElement>(s: string) => bar.querySelector<T>(s)!;
  const badge3d = $('[data-testid="picker-intent-3d-badge"]');
  const btnPace = $<HTMLButtonElement>('#picker-mode-pace');
  const btnPoly = $<HTMLButtonElement>('#picker-mode-polygon');
  const paceRow = $('[data-testid="picker-pace-controls"]');
  const polyRow = $('[data-testid="picker-poly-controls"]');
  const innerSlider = $<HTMLInputElement>('#picker-inner-radius-slider');
  const innerVal = $('[data-testid="picker-inner-radius-value"]');
  const outerToggle = $<HTMLInputElement>('#picker-outer-toggle');
  const slider = $<HTMLInputElement>('#picker-radius-slider');
  const radVal = $('[data-testid="picker-radius-value"]');
  const polyHint = $('[data-testid="picker-poly-hint"]');
  const btnUndo = $<HTMLButtonElement>('[data-testid="picker-poly-undo"]');
  const btnClear = $<HTMLButtonElement>('[data-testid="picker-poly-clear"]');
  const sumEl = $('[data-testid="picker-area-summary"]');
  const btnNext = $<HTMLButtonElement>('#picker-next-layers');
  const btnCancel = $<HTMLButtonElement>('#picker-cancel');

  const pillText = pill.querySelector<HTMLElement>('[data-testid="area-picker-pill-text"]')!;
  const pillMeta = pill.querySelector<HTMLElement>('[data-testid="area-picker-pill-meta"]')!;
  const pillUndo = pill.querySelector<HTMLButtonElement>('[data-testid="area-picker-pill-undo"]')!;
  const pillClear = pill.querySelector<HTMLButtonElement>('[data-testid="area-picker-pill-clear"]')!;
  const pillClose = pill.querySelector<HTMLButtonElement>('[data-testid="area-picker-pill-close"]')!;

  const feat = (kind: string, type: 'Polygon' | 'LineString' | 'Point', coordinates: unknown): GeoJSON.Feature => ({
    type: 'Feature',
    properties: { kind },
    geometry: { type, coordinates } as GeoJSON.Geometry,
  });

  const computeState = (): AreaPickerUpdate => {
    const effOuter = Math.max(outerRadius, innerRadius + 5);
    if (mode === 'pace') {
      const innerRing = circleRing(center[0], center[1], innerRadius, 56);
      const innerBbox = bboxOf(innerRing);
      const innerAreaKm2 = Math.round(Math.PI * (innerRadius * MI_TO_KM) ** 2);
      const outerBbox = outerEnabled
        ? bboxOf(circleRing(center[0], center[1], effOuter, 64))
        : null;
      const areaKm2 = outerEnabled
        ? Math.round(Math.PI * (effOuter * MI_TO_KM) ** 2)
        : innerAreaKm2;
      return {
        areaMode: 'pace',
        center: [r5(center[0]), r5(center[1])],
        innerRadiusMiles: innerRadius,
        outerRadiusMiles: effOuter,
        outerEnabled,
        innerBbox,
        outerBbox,
        bbox: outerBbox ?? innerBbox,
        areaKm2,
        innerAreaKm2,
      };
    }
    const bb: [number, number, number, number] =
      pts.length >= 2
        ? bboxOf(pts)
        : [r5(center[0] - 0.15), r5(center[1] - 0.15), r5(center[0] + 0.15), r5(center[1] + 0.15)];
    const cx = r5((bb[0] + bb[2]) * 0.5);
    const cy = r5((bb[1] + bb[3]) * 0.5);
    const km2 = pts.length >= 3 ? Math.max(1, Math.round(polyKm2(pts))) : 0;
    return {
      areaMode: 'polygon',
      center: [cx, cy],
      innerRadiusMiles: innerRadius,
      outerRadiusMiles: effOuter,
      outerEnabled: false,
      innerBbox: bb,
      outerBbox: null,
      bbox: bb,
      polygon: pts.map(([x, y]) => [r5(x), r5(y)]),
      areaKm2: km2,
      innerAreaKm2: km2,
    };
  };

  const geojson = (): GeoJSON.FeatureCollection => {
    const f: GeoJSON.Feature[] = [];
    if (mode === 'pace') {
      const effOuter = Math.max(outerRadius, innerRadius + 5);
      const innerRing = circleRing(center[0], center[1], innerRadius, 56);
      if (outerEnabled) {
        const outerRing = circleRing(center[0], center[1], effOuter, 64);
        f.push(
          feat('outer-fill', 'Polygon', [outerRing]),
          feat('outer-ring', 'LineString', outerRing),
        );
      }
      f.push(
        feat('inner-fill', 'Polygon', [innerRing]),
        feat('inner-ring', 'LineString', innerRing),
        feat('pt', 'Point', center),
      );
    } else {
      if (pts.length >= 3) {
        const ring = [...pts, pts[0]];
        f.push(feat('inner-fill', 'Polygon', [ring]), feat('inner-ring', 'LineString', ring));
      } else if (pts.length === 2) {
        f.push(feat('inner-ring', 'LineString', pts));
      }
      pts.forEach((p) => f.push(feat('pt', 'Point', p)));
    }
    return { type: 'FeatureCollection', features: f };
  };

  const draw = () => {
    const data = geojson();
    const src = map.getSource(SRC) as maplibregl.GeoJSONSource | undefined;
    if (src) {
      src.setData(data);
      return;
    }
    map.addSource(SRC, { type: 'geojson', data });
    map.addLayer({
      id: LYR_OUTER_FILL,
      type: 'fill',
      source: SRC,
      filter: ['==', ['get', 'kind'], 'outer-fill'],
      paint: { 'fill-color': '#38bdf8', 'fill-opacity': 0.08 },
    });
    map.addLayer({
      id: LYR_FILL,
      type: 'fill',
      source: SRC,
      filter: ['==', ['get', 'kind'], 'inner-fill'],
      paint: { 'fill-color': '#a855f7', 'fill-opacity': 0.18 },
    });
    map.addLayer({
      id: LYR_RINGS,
      type: 'line',
      source: SRC,
      filter: ['==', ['get', 'kind'], 'outer-ring'],
      paint: { 'line-color': '#38bdf8', 'line-width': 2, 'line-dasharray': [5, 3], 'line-opacity': 0.9 },
    });
    map.addLayer({
      id: LYR_STROKE,
      type: 'line',
      source: SRC,
      filter: ['==', ['get', 'kind'], 'inner-ring'],
      paint: { 'line-color': '#f97316', 'line-width': 2.8 },
    });
    map.addLayer({
      id: LYR_PTS,
      type: 'circle',
      source: SRC,
      filter: ['==', ['geometry-type'], 'Point'],
      paint: { 'circle-radius': 5.5, 'circle-color': '#fff', 'circle-stroke-color': '#f97316', 'circle-stroke-width': 2.5 },
    });
  };

  const sync = (emit = true) => {
    const isPace = mode === 'pace';
    const effOuter = Math.max(outerRadius, innerRadius + 5);
    const state = computeState();

    bar.hidden = !active || compactPillOnly;
    pill.hidden = !active || !compactPillOnly;

    badge3d.hidden = intent !== '3d';
    btnPace.classList.toggle('active', isPace);
    btnPace.setAttribute('aria-pressed', String(isPace));
    btnPoly.classList.toggle('active', !isPace);
    btnPoly.setAttribute('aria-pressed', String(!isPace));
    paceRow.hidden = !isPace;
    polyRow.hidden = isPace;
    innerSlider.value = String(innerRadius);
    innerVal.textContent = `${innerRadius} mi`;
    outerToggle.checked = outerEnabled;
    slider.disabled = !outerEnabled;
    slider.value = String(effOuter);
    radVal.textContent = outerEnabled ? `${effOuter} mi` : 'Off';

    if (isPace) {
      sumEl.textContent = `~${state.areaKm2.toLocaleString()} km² · [${state.bbox.map((v) => v.toFixed(2)).join(', ')}]`;
      btnNext.disabled = false;
      pillText.textContent = 'Click map to move PACE center · Drag/zoom freely';
      pillMeta.textContent = outerEnabled
        ? `3D Core ${innerRadius} mi · Outer ${effOuter} mi`
        : `3D Core ${innerRadius} mi`;
      pillUndo.hidden = true;
      pillClear.hidden = true;
    } else {
      const n = pts.length;
      btnUndo.disabled = btnClear.disabled = pillUndo.disabled = pillClear.disabled = n === 0;
      pillUndo.hidden = false;
      pillClear.hidden = false;
      if (n < 3) {
        polyHint.textContent = `Click ${3 - n}+ map pts (${n}/3)`;
        sumEl.textContent = n ? `${n} pts placed` : 'Pan/zoom & click vertices';
        pillText.textContent = `Click ${3 - n}+ map points to outline area (${n}/3)`;
        pillMeta.textContent = '';
        btnNext.disabled = true;
      } else {
        polyHint.textContent = `${n} vertices`;
        sumEl.textContent = `~${state.areaKm2.toLocaleString()} km² · [${state.bbox.map((v) => v.toFixed(2)).join(', ')}]`;
        pillText.textContent = `Custom Polygon (${n} vertices · ~${state.areaKm2.toLocaleString()} km²)`;
        pillMeta.textContent = 'Click map to add vertices';
        btnNext.disabled = false;
      }
    }
    if (active) {
      draw();
      if (emit) cfg.onUpdate?.(state);
    }
  };

  const close = (notifyCancel = false) => {
    if (!active) return;
    active = false;
    bar.hidden = true;
    pill.hidden = true;
    for (let i = LYRS.length - 1; i >= 0; i--) {
      if (map.getLayer(LYRS[i])) map.removeLayer(LYRS[i]);
    }
    if (map.getSource(SRC)) map.removeSource(SRC);
    map.getCanvas().style.cursor = '';
    if (notifyCancel) cfg.onCancel?.();
  };

  btnPace.onclick = () => { mode = 'pace'; sync(); };
  btnPoly.onclick = () => { mode = 'polygon'; sync(); };
  innerSlider.oninput = () => {
    innerRadius = clamp(+innerSlider.value || 12, 5, 30);
    if (outerRadius < innerRadius + 5) outerRadius = clamp(innerRadius + 10, 20, 100);
    sync();
  };
  outerToggle.onchange = () => { outerEnabled = outerToggle.checked; sync(); };
  slider.oninput = () => {
    outerRadius = clamp(+slider.value || 40, 20, 100);
    if (innerRadius > outerRadius - 5) innerRadius = clamp(outerRadius - 5, 5, 30);
    sync();
  };
  btnUndo.onclick = pillUndo.onclick = () => { pts.pop(); sync(); };
  btnClear.onclick = pillClear.onclick = () => { pts = []; sync(); };
  btnCancel.onclick = pillClose.onclick = () => close(true);
  btnNext.onclick = () => {
    if (!active) return;
    if (mode === 'polygon' && pts.length < 3) return;
    const state = computeState();
    const radiusMiles = mode === 'pace'
      ? (state.outerEnabled ? state.outerRadiusMiles : state.innerRadiusMiles)
      : clamp(
          Math.round(
            Math.max(
              (state.bbox[3] - state.bbox[1]) * 55.287,
              (state.bbox[2] - state.bbox[0]) * 55.66 * Math.cos(state.center[1] * Math.PI / 180),
            ) / MI_TO_KM,
          ),
          5,
          150,
        );
    close(false);
    cfg.onConfirm({ ...state, intent, step: 2, radiusMiles });
  };
  window.addEventListener('keydown', (e) => { if (e.key === 'Escape' && active) close(true); });

  return {
    open(opts) {
      intent = opts?.intent === '3d' ? '3d' : 'default';
      mode = opts?.mode === 'polygon' ? 'polygon' : 'pace';
      compactPillOnly = opts?.hideBar ?? Boolean(cfg.embedDesktop);
      if (typeof opts?.innerRadiusMiles === 'number' && Number.isFinite(opts.innerRadiusMiles)) {
        innerRadius = clamp(Math.round(opts.innerRadiusMiles), 5, 30);
      }
      if (typeof opts?.outerRadiusMiles === 'number' && Number.isFinite(opts.outerRadiusMiles)) {
        outerRadius = clamp(Math.round(opts.outerRadiusMiles), 20, 100);
      } else if (typeof opts?.radiusMiles === 'number' && Number.isFinite(opts.radiusMiles)) {
        outerRadius = clamp(Math.round(opts.radiusMiles), 20, 100);
        if (opts.radiusMiles <= 30) innerRadius = clamp(Math.round(opts.radiusMiles), 5, 30);
      }
      if (typeof opts?.outerEnabled === 'boolean') outerEnabled = opts.outerEnabled;

      if (opts?.center?.length === 2 && opts.center.every(Number.isFinite)) {
        center = [r5(opts.center[0]), r5(opts.center[1])];
        map.easeTo(map.getZoom() < 6.5 ? { center, zoom: 7.5, duration: 450 } : { center, duration: 350 });
      } else if (opts?.bbox?.length === 4 && opts.bbox.every(Number.isFinite)) {
        const [w, s, e, n] = opts.bbox;
        center = [r5((w + e) * 0.5), r5((s + n) * 0.5)];
        map.fitBounds([[w, s], [e, n]], { padding: 64, maxZoom: 11, duration: 450 });
      } else {
        const c = map.getCenter();
        center = [r5(c.lng), r5(c.lat)];
      }
      pts = [];
      active = true;
      map.getCanvas().style.cursor = 'crosshair';
      sync(true);
    },
    close: () => close(false),
    isActive: () => active,
    setCenter(c) {
      if (!active || mode !== 'pace') return;
      center = [r5(c[0]), r5(c[1])];
      sync(true);
    },
    setRings(o) {
      if (typeof o.innerRadiusMiles === 'number' && Number.isFinite(o.innerRadiusMiles)) {
        innerRadius = clamp(Math.round(o.innerRadiusMiles), 5, 30);
      }
      if (typeof o.outerRadiusMiles === 'number' && Number.isFinite(o.outerRadiusMiles)) {
        outerRadius = clamp(Math.round(o.outerRadiusMiles), 20, 100);
      }
      if (typeof o.outerEnabled === 'boolean') outerEnabled = o.outerEnabled;
      if (o.mode === 'pace' || o.mode === 'polygon') mode = o.mode;
      if (active) sync(true);
    },
    handleMapClick(lng, lat) {
      if (!active) return false;
      const p: [number, number] = [r5(lng), r5(lat)];
      if (mode === 'pace') center = p;
      else pts.push(p);
      sync(true);
      return true;
    },
    getState: computeState,
  };
}
