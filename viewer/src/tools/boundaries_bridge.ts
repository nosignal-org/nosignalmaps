import * as maplibregl from 'maplibre-gl';
import type { Feature, FeatureCollection, Geometry, MultiPolygon, Polygon } from 'geojson';
import type { CatalogLayerEntry } from './catalog_composer';

export const BOUNDARIES_SOURCE_ID = 'nosignal-boundaries';
export const BOUNDARIES_FILL_LAYER_ID = 'nosignal-boundaries-fill';
export const BOUNDARIES_HATCH_LAYER_ID = 'nosignal-boundaries-hatch';
export const BOUNDARIES_OUTLINE_LAYER_ID = 'nosignal-boundaries-outline';
export const BOUNDARIES_DASHED_OUTLINE_LAYER_ID = 'nosignal-boundaries-dashed-outline';
export const BOUNDARIES_HATCH_IMAGE_ID = 'nosignal-tribal-dod-hatch';

export const BOUNDARIES_LAYER_IDS = [
  BOUNDARIES_FILL_LAYER_ID,
  BOUNDARIES_HATCH_LAYER_ID,
  BOUNDARIES_OUTLINE_LAYER_ID,
  BOUNDARIES_DASHED_OUTLINE_LAYER_ID,
] as const;

export const NOT_LEGAL_SURVEY_TEXT = 'Not a legal survey';

export interface StewardshipStyle {
  key: string;
  label: string;
  fill: string;
  fillOpacity: number;
  outline: string;
  hatched?: boolean;
  dashed?: boolean;
  unshaded?: boolean;
}

export const STEWARDSHIP_LEGEND_ITEMS: readonly StewardshipStyle[] = [
  { key: 'blm', label: 'BLM', fill: '#facc15', fillOpacity: 0.24, outline: '#ca8a04' },
  { key: 'usfs', label: 'USFS', fill: '#22c55e', fillOpacity: 0.24, outline: '#15803d' },
  { key: 'nps', label: 'NPS', fill: '#a855f7', fillOpacity: 0.24, outline: '#7e22ce' },
  { key: 'usfws', label: 'USFWS', fill: '#14b8a6', fillOpacity: 0.24, outline: '#0f766e' },
  { key: 'state', label: 'State / Trust', fill: '#3b82f6', fillOpacity: 0.22, outline: '#1d4ed8' },
  {
    key: 'tribal',
    label: 'Tribal / DoD',
    fill: '#f59e0b',
    fillOpacity: 0.32,
    outline: '#94a3b8',
    hatched: true,
    dashed: true,
  },
  {
    key: 'private',
    label: 'Private',
    fill: 'transparent',
    fillOpacity: 0,
    outline: '#e5e7eb',
    unshaded: true,
  },
] as const;

export interface BoundariesStatus {
  foundSibling: boolean;
  loaded: boolean;
  visible: boolean;
  legendOpen: boolean;
  title: string | null;
  featureCount: number;
  countsByClass: Record<string, number>;
  notLegalSurvey: boolean;
  piiStripped: boolean;
}

interface BoundariesConfigJson {
  schema?: string;
  title?: string;
  region?: string;
  notLegalSurvey?: boolean;
  piiStripped?: boolean;
  sources?: {
    boundaries?: string;
    boundariesIndex?: string;
  };
}

const EMPTY_FC: FeatureCollection = {
  type: 'FeatureCollection',
  features: [],
};

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function isLoopbackHost(hostname: string): boolean {
  const h = hostname.toLowerCase();
  return h === '127.0.0.1' || h === 'localhost' || h === '[::1]' || h === '::1';
}

function ownershipLabel(rawClass: string): string {
  switch (rawClass.toLowerCase()) {
    case 'blm':
      return 'BLM';
    case 'usfs':
      return 'USFS';
    case 'nps':
      return 'NPS';
    case 'usfws':
      return 'USFWS';
    case 'state':
      return 'State';
    case 'state_trust':
      return 'State Trust';
    case 'tribal':
      return 'Tribal';
    case 'dod':
      return 'DoD';
    case 'local':
      return 'Local';
    case 'private':
      return 'Private';
    case 'easement':
      return 'Easement';
    case 'wildlife_gmu':
      return 'Wildlife / GMU';
    case 'airspace':
      return 'Airspace';
    case 'water_mpa':
      return 'Water / MPA';
    default:
      return 'Admin';
  }
}

function ownershipAccent(rawClass: string): string {
  switch (rawClass.toLowerCase()) {
    case 'blm':
      return '#facc15';
    case 'usfs':
      return '#22c55e';
    case 'nps':
      return '#c084fc';
    case 'usfws':
      return '#2dd4bf';
    case 'state':
    case 'state_trust':
      return '#60a5fa';
    case 'tribal':
    case 'dod':
      return '#fbbf24';
    case 'private':
      return '#e5e7eb';
    case 'easement':
      return '#38bdf8';
    case 'wildlife_gmu':
      return '#a3e635';
    case 'airspace':
      return '#fb923c';
    case 'water_mpa':
      return '#22d3ee';
    default:
      return '#cbd5e1';
  }
}

function createDiagonalHatchImage(size = 16): ImageData | null {
  if (typeof document === 'undefined') return null;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;

  ctx.clearRect(0, 0, size, size);
  ctx.fillStyle = 'rgba(245, 158, 11, 0.14)';
  ctx.fillRect(0, 0, size, size);

  ctx.strokeStyle = 'rgba(245, 158, 11, 0.72)';
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(-4, size);
  ctx.lineTo(size, -4);
  ctx.moveTo(0, size + 4);
  ctx.lineTo(size + 4, 0);
  ctx.moveTo(-4, 4);
  ctx.lineTo(4, -4);
  ctx.stroke();

  ctx.strokeStyle = 'rgba(148, 163, 184, 0.55)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, size);
  ctx.lineTo(size, 0);
  ctx.stroke();

  return ctx.getImageData(0, 0, size, size);
}

function ensureHatchImage(map: maplibregl.Map): void {
  if (map.hasImage(BOUNDARIES_HATCH_IMAGE_ID)) return;
  const imgData = createDiagonalHatchImage(16);
  if (!imgData) return;
  try {
    map.addImage(BOUNDARIES_HATCH_IMAGE_ID, imgData, { pixelRatio: 1 });
  } catch {
    // Ignore duplicate registration race
  }
}

function featureAnchor(geom: Geometry | null | undefined): [number, number] | null {
  if (!geom) return null;
  const extractRing = (poly: Polygon['coordinates']): Array<[number, number]> => {
    const outer = poly[0];
    if (!Array.isArray(outer)) return [];
    return outer
      .filter((pt): pt is [number, number] => Array.isArray(pt) && pt.length >= 2)
      .map((pt) => [Number(pt[0]), Number(pt[1])]);
  };
  let ring: Array<[number, number]> = [];
  if (geom.type === 'Polygon') {
    ring = extractRing(geom.coordinates);
  } else if (geom.type === 'MultiPolygon') {
    ring = extractRing((geom as MultiPolygon).coordinates[0] ?? []);
  }
  if (ring.length === 0) return null;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const [x, y] of ring) {
    if (Number.isFinite(x) && Number.isFinite(y)) {
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
    }
  }
  if (!Number.isFinite(minX)) return null;
  return [(minX + maxX) / 2, (minY + maxY) / 2];
}

export function buildBoundaryPopupHtml(props: Record<string, unknown>): string {
  const parcelId = String(props.parcel_id ?? props.id ?? 'Unknown');
  const agency = String(props.managing_agency ?? 'Unknown Agency');
  const designation = String(props.designation ?? 'Public / Open Boundary');
  const ownClass = String(props.ownership_class ?? 'admin').toLowerCase();
  const ownLabel = ownershipLabel(ownClass);
  const accent = ownershipAccent(ownClass);
  const access = String(props.public_access ?? 'unknown').toLowerCase();
  const accessLabel = access.charAt(0).toUpperCase() + access.slice(1);
  const acresNum = Number(props.acreage);
  const acresText = Number.isFinite(acresNum) && acresNum > 0
    ? `${acresNum.toLocaleString('en-US', { maximumFractionDigits: 1 })} ac`
    : 'N/A';
  const tier = props.source_tier ? String(props.source_tier).toUpperCase() : '';
  const updated = props.source_updated_at ? String(props.source_updated_at) : '';
  const metaTail = [tier, updated].filter(Boolean).join(' · ');

  return (
    `<div class="boundaries-popup" data-testid="boundary-popup">` +
    `<div class="boundaries-popup-head">` +
    `<strong class="boundaries-popup-agency">${escapeHtml(agency)}</strong>` +
    `<span class="boundaries-popup-badge" style="--swatch:${accent}">${escapeHtml(ownLabel)}</span>` +
    `</div>` +
    `<div class="boundaries-popup-desig">${escapeHtml(designation)}</div>` +
    `<dl class="boundaries-popup-grid">` +
    `<dt>Access</dt><dd data-testid="boundary-popup-access" class="access-${escapeHtml(access)}">${escapeHtml(accessLabel)}</dd>` +
    `<dt>Acreage</dt><dd>${escapeHtml(acresText)}</dd>` +
    `<dt>Parcel ID</dt><dd class="mono">${escapeHtml(parcelId)}</dd>` +
    (metaTail ? `<dt>Source</dt><dd class="mono">${escapeHtml(metaTail)}</dd>` : '') +
    `</dl>` +
    `<div class="boundaries-popup-disclaimer" data-testid="boundary-not-legal-survey">${escapeHtml(NOT_LEGAL_SURVEY_TEXT)}</div>` +
    `</div>`
  );
}

function summarizeCounts(fc: FeatureCollection): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const feat of fc.features) {
    const cls = String(feat.properties?.ownership_class ?? 'admin').toLowerCase();
    counts[cls] = (counts[cls] ?? 0) + 1;
  }
  return counts;
}

export class BoundariesZimBridge {
  private readonly baseUrl: string;
  private geojson: FeatureCollection = EMPTY_FC;
  private map: maplibregl.Map | null = null;
  private activePopup: maplibregl.Popup | null = null;
  private legendEl: HTMLElement | null = null;
  private legendToggleBtn: HTMLButtonElement | null = null;
  private legendBodyEl: HTMLElement | null = null;
  private layerToggleInput: HTMLInputElement | null = null;
  private countEl: HTMLElement | null = null;
  private clickBound = false;

  private status: BoundariesStatus = {
    foundSibling: false,
    loaded: false,
    visible: false,
    legendOpen: false,
    title: null,
    featureCount: 0,
    countsByClass: {},
    notLegalSurvey: true,
    piiStripped: true,
  };

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  }

  getGeoJson(): FeatureCollection {
    return this.geojson;
  }

  getStatus(): BoundariesStatus {
    return {
      ...this.status,
      countsByClass: { ...this.status.countsByClass },
    };
  }

  private getExplicitUrl(): string | undefined {
    if (typeof window === 'undefined') return undefined;
    const raw = new URLSearchParams(window.location.search).get('boundaries_url');
    const trimmed = raw?.trim();
    return trimmed ? trimmed : undefined;
  }

  async init(opts?: {
    catalogEntries?: CatalogLayerEntry[];
    siblingConfigUrl?: string;
  }): Promise<BoundariesStatus> {
    const candidates: string[] = [];
    const explicitUrl = this.getExplicitUrl();
    if (explicitUrl) candidates.push(explicitUrl);
    if (opts?.siblingConfigUrl) candidates.push(opts.siblingConfigUrl);
    for (const entry of opts?.catalogEntries ?? []) {
      if (entry.layerKind === 'boundaries' && !candidates.includes(entry.mapConfigUrl)) {
        candidates.push(entry.mapConfigUrl);
      }
    }

    const mergedFeatures: Feature[] = [];
    let firstTitle: string | null = null;
    let allPiiStripped = true;

    for (const cand of candidates) {
      try {
        let u = new URL(cand, this.baseUrl);
        if (!u.pathname.endsWith('.json') && u.pathname.endsWith('/')) {
          u = new URL('map-config.json', u.href);
        }
        if (typeof window !== 'undefined') {
          const sameOrigin = u.origin === window.location.origin;
          const explicitLoopback =
            Boolean(explicitUrl) &&
            (u.protocol === 'http:' || u.protocol === 'https:') &&
            isLoopbackHost(u.hostname);
          if (!sameOrigin && !explicitLoopback) continue;
        }
        const cfgResp = await fetch(u.href);
        if (!cfgResp.ok) continue;
        const cfg = (await cfgResp.json()) as BoundariesConfigJson;
        const rel = cfg.sources?.boundaries ?? 'data/boundaries.geojson';
        const dataUrl = new URL(rel, new URL('.', u.href).href).href;
        const dataResp = await fetch(dataUrl);
        if (!dataResp.ok) continue;
        const fc = (await dataResp.json()) as FeatureCollection & {
          metadata?: { pii_stripped?: boolean };
        };
        const features = Array.isArray(fc.features) ? fc.features : [];
        if (features.length === 0) continue;

        mergedFeatures.push(...features);
        if (!firstTitle) firstTitle = cfg.title ?? 'Public Lands & Boundaries';
        if (cfg.piiStripped === false || fc.metadata?.pii_stripped === false) {
          allPiiStripped = false;
        }
      } catch {
        // Ignore unavailable sibling pack and continue checking remaining candidates
      }
    }

    if (mergedFeatures.length > 0) {
      this.setCollection(
        { type: 'FeatureCollection', features: mergedFeatures },
        firstTitle ?? 'Public Lands & Boundaries',
        allPiiStripped,
      );
      this.status.foundSibling = true;
    }

    return this.getStatus();
  }

  public loadGeoJson(
    fc: FeatureCollection,
    title = 'Public Lands & Boundaries',
    visible = true,
  ): BoundariesStatus {
    const features = Array.isArray(fc?.features) ? fc.features : [];
    const meta = (fc as { metadata?: { pii_stripped?: boolean } }).metadata;
    this.setCollection(
      { type: 'FeatureCollection', features },
      title,
      meta?.pii_stripped !== false,
    );
    this.status.foundSibling = features.length > 0;
    this.status.visible = visible && features.length > 0;
    this.syncMapSource();
    this.applyVisibility();
    this.syncLegendUi();
    return this.getStatus();
  }

  private setCollection(fc: FeatureCollection, title: string, piiStripped: boolean): void {
    this.geojson = fc;
    this.status.loaded = fc.features.length > 0;
    this.status.visible = fc.features.length > 0;
    this.status.title = title;
    this.status.featureCount = fc.features.length;
    this.status.countsByClass = summarizeCounts(fc);
    this.status.notLegalSurvey = true;
    this.status.piiStripped = piiStripped;
  }

  public attachLayers(
    map: maplibregl.Map,
    opts?: {
      beforeId?: string;
      visible?: boolean;
      shouldIgnoreClick?: () => boolean;
    },
  ): void {
    this.map = map;
    if (opts?.visible !== undefined) {
      this.status.visible = opts.visible && this.status.loaded;
    }
    ensureHatchImage(map);

    if (!map.getSource(BOUNDARIES_SOURCE_ID)) {
      map.addSource(BOUNDARIES_SOURCE_ID, {
        type: 'geojson',
        data: this.geojson,
      });
    } else {
      this.syncMapSource();
    }

    const vis = this.status.visible ? 'visible' : 'none';
    const beforeId = opts?.beforeId && map.getLayer(opts.beforeId) ? opts.beforeId : undefined;

    if (!map.getLayer(BOUNDARIES_FILL_LAYER_ID)) {
      map.addLayer(
        {
          id: BOUNDARIES_FILL_LAYER_ID,
          type: 'fill',
          source: BOUNDARIES_SOURCE_ID,
          layout: { visibility: vis },
          paint: {
            'fill-color': [
              'match',
              ['downcase', ['coalesce', ['get', 'ownership_class'], 'admin']],
              'blm', '#facc15',
              'usfs', '#22c55e',
              'nps', '#a855f7',
              'usfws', '#14b8a6',
              'state', '#3b82f6',
              'state_trust', '#3b82f6',
              'wildlife_gmu', '#84cc16',
              'airspace', '#f97316',
              'water_mpa', '#06b6d4',
              'tribal', '#f59e0b',
              'dod', '#64748b',
              'private', 'rgba(0,0,0,0)',
              'rgba(148,163,184,0.08)',
            ],
            'fill-opacity': [
              'match',
              ['downcase', ['coalesce', ['get', 'ownership_class'], 'admin']],
              'private', 0,
              'easement', 0,
              'admin', 0.04,
              'local', 0.04,
              'tribal', 0.14,
              'dod', 0.16,
              'wildlife_gmu', 0.14,
              'airspace', 0.14,
              'water_mpa', 0.18,
              0.24,
            ],
          },
        },
        beforeId,
      );
    }

    if (!map.getLayer(BOUNDARIES_HATCH_LAYER_ID)) {
      map.addLayer(
        {
          id: BOUNDARIES_HATCH_LAYER_ID,
          type: 'fill',
          source: BOUNDARIES_SOURCE_ID,
          filter: ['in', ['downcase', ['coalesce', ['get', 'ownership_class'], '']], ['literal', ['tribal', 'dod']]],
          layout: { visibility: vis },
          paint: {
            'fill-pattern': BOUNDARIES_HATCH_IMAGE_ID,
            'fill-opacity': 0.52,
          },
        },
        beforeId,
      );
    }

    if (!map.getLayer(BOUNDARIES_OUTLINE_LAYER_ID)) {
      map.addLayer(
        {
          id: BOUNDARIES_OUTLINE_LAYER_ID,
          type: 'line',
          source: BOUNDARIES_SOURCE_ID,
          filter: [
            '!',
            [
              'in',
              ['downcase', ['coalesce', ['get', 'ownership_class'], '']],
              ['literal', ['tribal', 'dod', 'easement', 'wildlife_gmu', 'airspace', 'admin', 'local']],
            ],
          ],
          layout: { visibility: vis },
          paint: {
            'line-color': [
              'match',
              ['downcase', ['coalesce', ['get', 'ownership_class'], 'admin']],
              'blm', '#ca8a04',
              'usfs', '#15803d',
              'nps', '#7e22ce',
              'usfws', '#0f766e',
              'state', '#1d4ed8',
              'state_trust', '#1d4ed8',
              'private', '#e5e7eb',
              'water_mpa', '#0891b2',
              '#cbd5e1',
            ],
            'line-width': [
              'match',
              ['downcase', ['coalesce', ['get', 'ownership_class'], 'admin']],
              'private', 1.35,
              1.75,
            ],
            'line-opacity': 0.92,
          },
        },
        beforeId,
      );
    }

    if (!map.getLayer(BOUNDARIES_DASHED_OUTLINE_LAYER_ID)) {
      map.addLayer(
        {
          id: BOUNDARIES_DASHED_OUTLINE_LAYER_ID,
          type: 'line',
          source: BOUNDARIES_SOURCE_ID,
          filter: [
            'in',
            ['downcase', ['coalesce', ['get', 'ownership_class'], '']],
            ['literal', ['tribal', 'dod', 'easement', 'wildlife_gmu', 'airspace', 'admin', 'local']],
          ],
          layout: { visibility: vis },
          paint: {
            'line-color': [
              'match',
              ['downcase', ['coalesce', ['get', 'ownership_class'], 'admin']],
              'tribal', '#f59e0b',
              'dod', '#94a3b8',
              'easement', '#38bdf8',
              'wildlife_gmu', '#84cc16',
              'airspace', '#f97316',
              '#cbd5e1',
            ],
            'line-width': 1.75,
            'line-dasharray': [4, 2],
            'line-opacity': 0.92,
          },
        },
        beforeId,
      );
    }

    if (!this.clickBound) {
      this.clickBound = true;
      for (const lid of [BOUNDARIES_FILL_LAYER_ID, BOUNDARIES_HATCH_LAYER_ID]) {
        map.on('click', lid, (e) => {
          if (opts?.shouldIgnoreClick?.()) return;
          const feat = e.features?.[0];
          if (!feat) return;
          const props = (feat.properties ?? {}) as Record<string, unknown>;
          this.showPopup(e.lngLat, props);
        });
        map.on('mouseenter', lid, () => {
          if (this.status.visible) map.getCanvas().style.cursor = 'pointer';
        });
        map.on('mouseleave', lid, () => {
          map.getCanvas().style.cursor = '';
        });
      }
    }

    this.mountLegendUi();
    this.syncLegendUi();
  }

  private syncMapSource(): void {
    const src = this.map?.getSource(BOUNDARIES_SOURCE_ID) as maplibregl.GeoJSONSource | undefined;
    src?.setData(this.geojson);
  }

  private applyVisibility(): void {
    if (!this.map) return;
    const vis = this.status.visible ? 'visible' : 'none';
    for (const lid of BOUNDARIES_LAYER_IDS) {
      if (this.map.getLayer(lid)) {
        this.map.setLayoutProperty(lid, 'visibility', vis);
      }
    }
    if (!this.status.visible) {
      this.activePopup?.remove();
      this.activePopup = null;
    }
  }

  public setVisible(on: boolean): BoundariesStatus {
    this.status.visible = on && this.status.loaded;
    this.applyVisibility();
    this.syncLegendUi();
    return this.getStatus();
  }

  public setLegendOpen(open: boolean): BoundariesStatus {
    this.status.legendOpen = open;
    this.syncLegendUi();
    return this.getStatus();
  }

  public showPopup(lngLat: maplibregl.LngLatLike, props: Record<string, unknown>): void {
    if (!this.map) return;
    this.activePopup?.remove();
    this.activePopup = new maplibregl.Popup({
      closeButton: true,
      maxWidth: '280px',
      className: 'boundaries-map-popup',
    })
      .setLngLat(lngLat)
      .setHTML(buildBoundaryPopupHtml(props))
      .addTo(this.map);
  }

  public openPopupForParcel(parcelIdOrIndex: string | number): Record<string, unknown> | null {
    if (!this.map || this.geojson.features.length === 0) return null;
    let feat: Feature | undefined;
    if (typeof parcelIdOrIndex === 'number') {
      feat = this.geojson.features[parcelIdOrIndex];
    } else {
      const needle = parcelIdOrIndex.trim();
      feat = this.geojson.features.find(
        (f) => String(f.properties?.parcel_id ?? f.id ?? '') === needle,
      );
    }
    if (!feat) return null;
    const anchor = featureAnchor(feat.geometry);
    if (!anchor) return null;
    const props = (feat.properties ?? {}) as Record<string, unknown>;
    this.showPopup(anchor, props);
    return {
      parcel_id: props.parcel_id ?? feat.id ?? null,
      managing_agency: props.managing_agency ?? null,
      designation: props.designation ?? null,
      public_access: props.public_access ?? null,
      ownership_class: props.ownership_class ?? null,
      acreage: props.acreage ?? null,
      not_legal_survey: true,
      lngLat: anchor,
    };
  }

  private mountLegendUi(): void {
    if (typeof document === 'undefined' || this.legendEl) return;
    const host = document.getElementById('app') ?? document.body;

    const wrap = document.createElement('section');
    wrap.id = 'boundaries-legend';
    wrap.className = 'boundaries-legend';
    wrap.setAttribute('data-testid', 'boundaries-legend');
    wrap.setAttribute('aria-label', 'Public lands stewardship legend');
    wrap.hidden = !this.status.loaded;

    const header = document.createElement('div');
    header.className = 'boundaries-legend-header';

    const toggleBtn = document.createElement('button');
    toggleBtn.type = 'button';
    toggleBtn.id = 'btn-boundaries-legend';
    toggleBtn.className = 'boundaries-legend-toggle';
    toggleBtn.setAttribute('data-testid', 'btn-boundaries-legend');
    toggleBtn.setAttribute('aria-expanded', 'false');
    toggleBtn.textContent = 'Lands Legend';
    toggleBtn.addEventListener('click', () => {
      this.setLegendOpen(!this.status.legendOpen);
    });

    const layerLabel = document.createElement('label');
    layerLabel.className = 'boundaries-layer-chk';
    const chk = document.createElement('input');
    chk.type = 'checkbox';
    chk.id = 'toggle-boundaries-layer';
    chk.setAttribute('data-testid', 'toggle-boundaries-layer');
    chk.checked = this.status.visible;
    chk.addEventListener('change', () => {
      this.setVisible(chk.checked);
    });
    const chkText = document.createElement('span');
    chkText.textContent = 'Show';
    layerLabel.append(chk, chkText);

    header.append(toggleBtn, layerLabel);

    const body = document.createElement('div');
    body.className = 'boundaries-legend-body';
    body.setAttribute('data-testid', 'boundaries-legend-body');
    body.hidden = true;

    const list = document.createElement('div');
    list.className = 'boundaries-swatch-list';
    for (const item of STEWARDSHIP_LEGEND_ITEMS) {
      const row = document.createElement('div');
      row.className = 'boundaries-swatch-row';
      row.setAttribute('data-ownership', item.key);

      const chip = document.createElement('span');
      chip.className = 'boundaries-swatch';
      if (item.hatched) chip.classList.add('hatched');
      if (item.unshaded) chip.classList.add('unshaded');
      chip.style.setProperty('--swatch-fill', item.fill);
      chip.style.setProperty('--swatch-outline', item.outline);

      const lbl = document.createElement('span');
      lbl.className = 'boundaries-swatch-label';
      lbl.textContent = item.label;

      row.append(chip, lbl);
      list.append(row);
    }

    const countEl = document.createElement('div');
    countEl.className = 'boundaries-legend-meta';
    countEl.setAttribute('data-testid', 'boundaries-legend-count');

    const notice = document.createElement('div');
    notice.className = 'boundaries-legend-disclaimer';
    notice.textContent = NOT_LEGAL_SURVEY_TEXT;

    body.append(list, countEl, notice);
    wrap.append(header, body);
    host.append(wrap);

    this.legendEl = wrap;
    this.legendToggleBtn = toggleBtn;
    this.legendBodyEl = body;
    this.layerToggleInput = chk;
    this.countEl = countEl;
  }

  private syncLegendUi(): void {
    if (!this.legendEl) return;
    this.legendEl.hidden = !this.status.loaded;
    if (this.legendToggleBtn) {
      this.legendToggleBtn.setAttribute('aria-expanded', String(this.status.legendOpen));
      this.legendToggleBtn.textContent = this.status.legendOpen ? 'Lands Legend ▾' : 'Lands Legend ▸';
    }
    if (this.legendBodyEl) {
      this.legendBodyEl.hidden = !this.status.legendOpen;
    }
    if (this.layerToggleInput) {
      this.layerToggleInput.checked = this.status.visible;
    }
    if (this.countEl) {
      this.countEl.textContent = `${this.status.featureCount.toLocaleString('en-US')} parcels · PII stripped`;
    }
  }
}
