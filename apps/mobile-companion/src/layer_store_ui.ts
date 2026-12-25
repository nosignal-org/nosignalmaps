/**
 * Proposal 2: Dedicated Layer Store & Pack Studio + Persistent Cart +
 * Named/Default Presets + Offline NoSignalDrop QR Share + Smart Split Wi-Fi Queue +
 * Unified Area Scope Switcher (Current View | PACE | Polygon | PACE+Poly | Full Region)
 * for Mobile Companion (`apps/mobile-companion`).
 */

import './layer_store.css';
import { lanFetch } from './native_bridge';
import {
  CURRENT_VIEW_UHD_GUARD_KM2,
  FULL_REGION_OPTIONS,
  LAYER_BY_ID,
  LAYER_CATEGORIES,
  LAYER_STORE_CATALOG,
  STACK_HERO_ASSET,
  UI_PROFILE_EXTRA_PREVIEWS,
  computeBboxDimensionsKm,
  estimateCartForArea,
  evaluateCapacityVerdict,
  evaluateNetworkGuardrail,
  filterLayerStoreCatalog,
  formatBytesHuman,
  type AreaScopeInput,
  type AreaScopeMode,
  type BridgeNetworkStatus,
  type BridgeStorageInfo,
  type LayerCategoryId,
  type PaceRingId,
  type StoreLayerId,
  type UnifiedAreaEstimate,
} from './layer_store_catalog';
import {
  LayerPresetStore,
  decodePresetQrUri,
  encodePresetQrUri,
  renderPresetQrSvg,
} from './layer_presets';

export interface LayerStoreHostAdapter {
  getViewBbox: () => [number, number, number, number];
  getMapZoom: () => number;
  zoomInMap: (targetZoom?: number) => void;
  getPacePins: () => Array<{ lat: number; lon: number; label?: string }>;
  getPaceRings: () => Array<{ id: PaceRingId; radiusMi: number; enabled: boolean }>;
  getPaceWideLidar: () => boolean;
  ensurePacePin: () => void;
  openPaceTuner: () => void;
  getPolygonVertices: () => Array<[number, number]>;
  getPolygonAreaKm2: () => number;
  ensureStarterPolygon: () => void;
  openPolygonTuner: () => void;
  getMapServerUrl: () => string;
  getDeviceStorageInfo: () => Promise<BridgeStorageInfo>;
  getNetworkStatus: () => Promise<BridgeNetworkStatus>;
  onCartChanged: (activeLayerIds: Set<StoreLayerId>, est: UnifiedAreaEstimate, bundleViewer: boolean) => void;
  onStartDownload: (opts: {
    layerIds: StoreLayerId[];
    areaMode: AreaScopeMode;
    requiresUnmetered: boolean;
    est: UnifiedAreaEstimate;
    splitLabel?: string;
  }) => Promise<void>;
  showToast: (msg: string, durationMs?: number) => void;
}

interface RemoteEstimateResponse {
  schema?: string;
  layer_breakdown?: Array<{
    id: string;
    estimated_bytes: number;
    exact_bytes?: number | null;
    full_region_bytes?: number;
    source?: 'zim_idx_exact' | 'analytical_calibrated';
  }>;
  total_bytes?: number;
  dedup_saved_bytes?: number;
  dedup_overlap_pct?: number;
  savings_vs_full_region_pct?: number;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

const DEFAULT_STORAGE: BridgeStorageInfo = {
  availableBytes: 24 * 1024 * 1024 * 1024,
  totalBytes: 128 * 1024 * 1024 * 1024,
  safeReserveBytes: 2 * 1024 * 1024 * 1024,
  isFat32: false,
  maxSingleFileBytes: 128 * 1024 * 1024 * 1024,
  volumeLabel: 'Internal Storage',
  source: 'fallback',
};

const DEFAULT_NETWORK: BridgeNetworkStatus = {
  connectionType: 'wifi',
  isExpensive: false,
  isConstrained: false,
  isMetered: false,
  connected: true,
  downlinkMbps: 65,
};

export class LayerStoreController {
  private readonly store = new LayerPresetStore();
  private readonly host: LayerStoreHostAdapter;
  private readonly mountEl: HTMLElement;
  private modalHostEl: HTMLElement;

  private areaMode: AreaScopeMode = 'current_view';
  private viewBufferMi = 0;
  private selectedRegionId = 'us-ca';
  private activeCategory: LayerCategoryId = 'all';
  private searchQuery = '';

  private storeModalOpen = false;
  private storePresetsMenuOpen = false;
  private detailLayerId: StoreLayerId | null = null;
  private cartModalOpen = false;
  private qrModalOpen = false;
  private waitForWifiToggle = false;
  private showNewPresetForm = false;
  private qrImportError = '';

  private storageInfo: BridgeStorageInfo = { ...DEFAULT_STORAGE };
  private networkStatus: BridgeNetworkStatus = { ...DEFAULT_NETWORK };
  private lastEstimate: UnifiedAreaEstimate;
  private remotePreflightLoading = false;
  private remotePreflightNote = '';

  constructor(mountEl: HTMLElement, host: LayerStoreHostAdapter) {
    this.mountEl = mountEl;
    this.host = host;
    this.mountEl.classList.add('ns-ls-root');

    this.modalHostEl = document.createElement('div');
    this.modalHostEl.id = 'ns-layer-store-modals';
    this.modalHostEl.className = 'ns-ls-root';
    document.body.appendChild(this.modalHostEl);

    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (this.qrModalOpen) this.qrModalOpen = false;
      else if (this.detailLayerId) this.detailLayerId = null;
      else if (this.cartModalOpen) this.cartModalOpen = false;
      else if (this.storePresetsMenuOpen) this.storePresetsMenuOpen = false;
      else if (this.storeModalOpen) this.storeModalOpen = false;
      else return;
      this.renderModals();
    });

    this.lastEstimate = this.recomputeLocalEstimate();

    this.store.subscribe(() => {
      this.syncAndRender();
    });

    void this.refreshDeviceTelemetry();
    this.syncAndRender();
  }

  public getAreaMode(): AreaScopeMode {
    return this.areaMode;
  }

  public setAreaMode(mode: AreaScopeMode, opts?: { ensureGeometry?: boolean }): void {
    this.areaMode = mode;
    if (opts?.ensureGeometry !== false) {
      if (mode === 'pace' || mode === 'pace_polygon') {
        if (this.host.getPacePins().length === 0) this.host.ensurePacePin();
      }
      if (mode === 'polygon' || mode === 'pace_polygon') {
        if (this.host.getPolygonVertices().length < 3) this.host.ensureStarterPolygon();
      }
    }
    this.syncAndRender();
    if (this.cartModalOpen) void this.runRemotePreflightEstimate();
  }

  public notifyMapOrAreaChanged(): void {
    // Auto-reflect when user explicitly drew PACE/Polygon from floating tuner bars
    const hasPace = this.host.getPacePins().length > 0;
    const hasPoly = this.host.getPolygonVertices().length >= 3;
    if (this.areaMode !== 'full_region' && this.areaMode !== 'current_view') {
      if (hasPace && hasPoly) this.areaMode = 'pace_polygon';
      else if (hasPace) this.areaMode = 'pace';
      else if (hasPoly) this.areaMode = 'polygon';
      else this.areaMode = 'current_view';
    }
    this.syncAndRender();
  }

  public getEstimate(): UnifiedAreaEstimate {
    return this.lastEstimate;
  }

  public getStore(): LayerPresetStore {
    return this.store;
  }

  public openStoreModal(initialQuery?: string): void {
    if (typeof initialQuery === 'string') {
      this.activeCategory = 'all';
      this.searchQuery = initialQuery;
    }
    this.storeModalOpen = true;
    void this.refreshDeviceTelemetry();
    this.renderModals();
  }

  public openCartCheckoutModal(): void {
    this.cartModalOpen = true;
    void this.refreshDeviceTelemetry();
    void this.runRemotePreflightEstimate();
    this.renderModals();
  }

  public openDetailModal(layerId: StoreLayerId): void {
    this.detailLayerId = layerId;
    this.renderModals();
  }

  public openQrModal(): void {
    this.qrModalOpen = true;
    this.qrImportError = '';
    this.renderModals();
  }

  public closeAllModals(): void {
    this.storeModalOpen = false;
    this.storePresetsMenuOpen = false;
    this.detailLayerId = null;
    this.cartModalOpen = false;
    this.qrModalOpen = false;
    this.renderModals();
  }

  public async refreshDeviceTelemetry(): Promise<void> {
    try {
      const [s, n] = await Promise.all([
        this.host.getDeviceStorageInfo().catch(() => DEFAULT_STORAGE),
        this.host.getNetworkStatus().catch(() => DEFAULT_NETWORK),
      ]);
      this.storageInfo = s;
      this.networkStatus = n;
      this.renderInlineMount();
      this.renderModals();
    } catch {
      // Keep safe defaults
    }
  }

  private buildAreaScopeInput(): AreaScopeInput {
    return {
      mode: this.areaMode,
      viewBbox: this.host.getViewBbox(),
      viewBufferMi: this.viewBufferMi,
      pacePins: this.host.getPacePins(),
      paceRings: this.host.getPaceRings(),
      paceWideLidar: this.host.getPaceWideLidar(),
      polygonVertices: this.host.getPolygonVertices(),
      polygonAreaKm2: this.host.getPolygonAreaKm2(),
      regionId: this.selectedRegionId,
    };
  }

  private recomputeLocalEstimate(): UnifiedAreaEstimate {
    const st = this.store.getState();
    return estimateCartForArea(this.store.getActiveSelections(), this.buildAreaScopeInput(), {
      bundleViewer: st.bundleViewer,
      includeAlerts: st.includeAlerts,
    });
  }

  private syncAndRender(): void {
    this.lastEstimate = this.recomputeLocalEstimate();
    const st = this.store.getState();
    const activeIds = new Set(this.store.getActiveSelections().map((i) => i.layerId));
    this.host.onCartChanged(activeIds, this.lastEstimate, st.bundleViewer);
    this.renderInlineMount();
    this.renderModals();
  }

  private async runRemotePreflightEstimate(): Promise<void> {
    const serverUrl = this.host.getMapServerUrl().replace(/\/+$/, '');
    if (!serverUrl || !/^https?:\/\//i.test(serverUrl)) return;
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      this.remotePreflightNote = 'Calibrated local preflight (offline mode)';
      this.renderModals();
      return;
    }
    this.remotePreflightLoading = true;
    this.remotePreflightNote = 'Querying exact .zim.idx estimate…';
    this.renderModals();

    const input = this.buildAreaScopeInput();
    const st = this.store.getState();
    const enabledRings = input.paceRings.filter((r) => r.enabled).map((r) => r.id);
    const body = {
      area_mode: input.mode,
      bbox: input.viewBbox,
      buffer_km: input.mode === 'current_view' ? Number((input.viewBufferMi * 1.60934).toFixed(2)) : 0,
      pace_pins: input.pacePins.map((p) => ({
        lat: p.lat,
        lon: p.lon,
        label: p.label,
        rings_mi: input.paceRings.filter((r) => r.enabled).map((r) => r.radiusMi),
        wide_25mi: input.paceWideLidar,
      })),
      pace_rings: enabledRings,
      polygon: input.polygonVertices.length >= 3 ? input.polygonVertices : undefined,
      region_id: input.regionId,
      layers: this.store.getActiveSelections().map((s) => ({
        id: s.layerId,
        ...(s.maxZoomOverride ? { max_zoom: s.maxZoomOverride } : {}),
        ...(s.paceRings ? { pace_rings: s.paceRings } : {}),
      })),
      bundle_viewer: st.bundleViewer,
      include_alerts: st.includeAlerts,
    };

    try {
      const ctrl = new AbortController();
      const timer = window.setTimeout(() => ctrl.abort(), 2400);
      const resp = await lanFetch(`${serverUrl}/api/mission/estimate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: ctrl.signal,
        timeoutMs: 2400,
      });
      window.clearTimeout(timer);
      if (resp.ok) {
        const data = (await resp.json()) as RemoteEstimateResponse;
        if (Array.isArray(data.layer_breakdown) && data.layer_breakdown.length > 0) {
          const byId = new Map(data.layer_breakdown.map((b) => [b.id, b]));
          let exactCount = 0;
          for (const row of this.lastEstimate.layerRows) {
            const match = byId.get(row.layerId);
            if (match && typeof match.estimated_bytes === 'number') {
              row.estimatedBytes = match.exact_bytes ?? match.estimated_bytes;
              row.exact = match.source === 'zim_idx_exact';
              row.source = match.source ?? 'analytical_calibrated';
              if (row.exact) exactCount += 1;
            }
          }
          if (typeof data.total_bytes === 'number' && data.total_bytes > 0) {
            this.lastEstimate.totalBytes = data.total_bytes;
          }
          if (typeof data.dedup_saved_bytes === 'number') {
            this.lastEstimate.dedupSavedBytes = data.dedup_saved_bytes;
          }
          if (typeof data.dedup_overlap_pct === 'number') {
            this.lastEstimate.dedupOverlapPct = data.dedup_overlap_pct;
          }
          this.lastEstimate.source = 'api_exact';
          this.remotePreflightNote =
            exactCount > 0
              ? `Exact .zim.idx preflight (${exactCount} archives verified)`
              : 'Live Mission Server preflight verified';
        }
      } else {
        this.remotePreflightNote = 'Calibrated local preflight (server offline)';
      }
    } catch {
      this.remotePreflightNote = 'Calibrated local preflight (offline mode)';
    } finally {
      this.remotePreflightLoading = false;
      this.renderModals();
    }
  }

  private renderScopeSwitcherHtml(compact = false): string {
    const est = this.lastEstimate;
    const scopeTabs: Array<{ id: AreaScopeMode; label: string; sub: string }> = [
      { id: 'current_view', label: 'View', sub: 'Live' },
      { id: 'pace', label: 'PACE', sub: 'Rings' },
      { id: 'polygon', label: 'Poly', sub: 'Draw' },
      { id: 'pace_polygon', label: 'Both', sub: 'Dedup' },
      { id: 'full_region', label: 'Region', sub: 'Full' },
    ];
    const segHtml = `
      <div class="ls-scope-seg" role="tablist" aria-label="Area download scope">
        ${scopeTabs
          .map(
            (t) =>
              `<button type="button" role="tab" aria-selected="${this.areaMode === t.id}" class="ls-scope-btn ${this.areaMode === t.id ? 'active' : ''}" data-ls-scope="${t.id}">` +
              `<span>${t.label}</span><span class="ls-scope-btn-sub">${t.sub}</span></button>`,
          )
          .join('')}
      </div>`;

    if (compact) {
      return `
        <div style="display:flex;flex-direction:column;gap:6px;">
          ${segHtml}
          ${this.renderCompactScopeGuardHtml(est)}
        </div>`;
    }

    const input = this.buildAreaScopeInput();
    const dims = computeBboxDimensionsKm(input.viewBbox, input.mode === 'current_view' ? this.viewBufferMi * 1.60934 : 0);
    let detailHtml = '';

    if (this.areaMode === 'current_view') {
      const z = this.host.getMapZoom();
      const clampedAny = this.store.getActiveSelections().some((s) => s.clampCenter1Mi);
      detailHtml = `
        <div class="ls-scope-telemetry">
          <div class="ls-scope-meta-row">
            <strong>Current Map View (z${z.toFixed(1)})</strong>
            <span class="ls-mono" style="color:var(--ls-sage);">${dims.widthKm.toFixed(1)} × ${dims.heightKm.toFixed(1)} km · ${dims.areaKm2 < 10 ? dims.areaKm2.toFixed(1) : Math.round(dims.areaKm2).toLocaleString()} km²</span>
          </div>
          <div class="ls-scope-actions">
            <button type="button" class="ls-chip-btn ${this.viewBufferMi > 0 ? 'active' : ''}" data-ls-action="toggle-view-buffer">
              ${this.viewBufferMi > 0 ? '✓ +2 mi Buffer On' : '+2 mi Buffer'}
            </button>
            ${
              clampedAny
                ? `<button type="button" class="ls-chip-btn active" data-ls-action="clear-clamp">✓ UHD Clamped 1 mi (Reset)</button>`
                : ''
            }
          </div>
        </div>`;
    } else if (this.areaMode === 'pace') {
      const pins = this.host.getPacePins();
      const rings = this.host.getPaceRings().filter((r) => r.enabled);
      const radii = rings.map((r) => `${r.radiusMi}`).join('/');
      detailHtml = `
        <div class="ls-scope-telemetry">
          <div class="ls-scope-meta-row">
            <strong>PACE Rings · ${Math.max(1, pins.length)} pin${pins.length === 1 ? '' : 's'}</strong>
            <span class="ls-mono" style="color:var(--ls-sage);">${radii || '1/5/25/100'} mi · ${est.savingsVsFullRegionPct.toFixed(1)}% saved</span>
          </div>
          <div style="font-size:11px;color:var(--ls-muted);">
            Canonical allocation: UHD z16–17 → 1 mi P · 1m LiDAR → 5 mi P+A · Trails/Lands → 25 mi C · Base DEM → 100 mi E.
          </div>
          <div class="ls-scope-actions">
            <button type="button" class="ls-chip-btn" data-ls-action="edit-pace">Adjust PACE Rings on Map</button>
          </div>
        </div>`;
    } else if (this.areaMode === 'polygon') {
      const verts = this.host.getPolygonVertices();
      detailHtml = `
        <div class="ls-scope-telemetry">
          <div class="ls-scope-meta-row">
            <strong>Custom Polygon (${verts.length} pts)</strong>
            <span class="ls-mono" style="color:var(--ls-sage);">${Math.round(est.areaKm2).toLocaleString()} km²</span>
          </div>
          <div style="font-size:11px;color:var(--ls-muted);">
            Cart layers apply uniformly inside your drawn corridor/sector footprint.
          </div>
          <div class="ls-scope-actions">
            <button type="button" class="ls-chip-btn" data-ls-action="edit-polygon">Draw / Sculpt Polygon on Map</button>
          </div>
        </div>`;
    } else if (this.areaMode === 'pace_polygon') {
      const rings = this.host.getPaceRings().filter((r) => r.enabled).map((r) => r.radiusMi).join('/');
      const verts = this.host.getPolygonVertices().length;
      detailHtml = `
        <div class="ls-scope-telemetry">
          <div class="ls-scope-meta-row">
            <strong>PACE (${rings} mi) + Polygon (${verts} pts)</strong>
            <span class="ls-pill sage ls-mono">Dedup -${formatBytesHuman(est.dedupSavedBytes)} (${est.dedupOverlapPct}%)</span>
          </div>
          <div class="ls-guard-banner dedup">
            <div class="ls-guard-title">Tile-Union Deduplication Active</div>
            <div>Overlapping tiles between your PACE rings and corridor polygon are fetched once — saving <strong class="ls-mono">${formatBytesHuman(est.dedupSavedBytes)}</strong> (${est.dedupOverlapPct}%).</div>
          </div>
          <div class="ls-scope-actions">
            <button type="button" class="ls-chip-btn" data-ls-action="edit-pace">Edit PACE</button>
            <button type="button" class="ls-chip-btn" data-ls-action="edit-polygon">Edit Polygon</button>
          </div>
        </div>`;
    } else {
      const region = FULL_REGION_OPTIONS.find((r) => r.id === this.selectedRegionId) ?? FULL_REGION_OPTIONS[0];
      detailHtml = `
        <div class="ls-scope-telemetry">
          <div class="ls-scope-meta-row">
            <strong>Full Region Whole-.zim Packs</strong>
            <span class="ls-mono" style="color:var(--ls-amber);">${Math.round(region.areaKm2).toLocaleString()} km²</span>
          </div>
          <select class="ls-region-select" data-ls-region-select aria-label="Select full region archive">
            ${FULL_REGION_OPTIONS.map(
              (r) =>
                `<option value="${r.id}" ${r.id === this.selectedRegionId ? 'selected' : ''}>${escapeHtml(r.name)} — ${escapeHtml(r.subtitle)}</option>`,
            ).join('')}
          </select>
          <div style="font-size:11px;color:var(--ls-muted);">
            Downloads complete archival state/region .zim files (no HTTP 206 range slicing). Watch 4 GiB FAT32 limits on microSD.
          </div>
        </div>`;
    }

    return `
      <div class="ls-scope-card" id="ls-area-scope-switcher">
        <div class="ls-scope-head">
          <span class="ls-scope-head-title">Area Scope · Cart = What, Scope = Where</span>
          <span class="ls-pill ls-mono">${est.mode === 'full_region' ? 'Full .zim' : `${est.savingsVsFullRegionPct.toFixed(1)}% < full`}</span>
        </div>
        ${segHtml}
        ${detailHtml}
        ${this.renderCompactScopeGuardHtml(est)}
      </div>`;
  }

  private renderCompactScopeGuardHtml(est: UnifiedAreaEstimate): string {
    const blocks: string[] = [];
    const wideWarn = est.warnings.find((w) => w.code === 'current_view_too_wide' || w.code === 'uhd_zoom_explosion');
    if (wideWarn) {
      blocks.push(`
        <div class="ls-guard-banner critical" id="ls-uhd-guard-banner" role="alert">
          <div class="ls-guard-title">
            <span>⚠ Zoom-Out UHD Guard (&gt;${CURRENT_VIEW_UHD_GUARD_KM2} km²)</span>
            <span class="ls-pill danger ls-mono">${formatBytesHuman(est.totalBytes)}</span>
          </div>
          <div>${escapeHtml(wideWarn.message)}</div>
          <div class="ls-guard-actions">
            <button type="button" class="ls-chip-btn primary" data-ls-action="clamp-uhd-1mi">Clamp UHD to 1 mi</button>
            <button type="button" class="ls-chip-btn" data-ls-action="switch-to-pace">Switch to PACE</button>
            ${
              this.areaMode === 'current_view'
                ? `<button type="button" class="ls-chip-btn" data-ls-action="zoom-in-map">Zoom In</button>`
                : ''
            }
          </div>
        </div>`);
    }

    const fatWarn = est.warnings.find((w) => w.code === 'fat32_single_file_risk');
    if (fatWarn) {
      blocks.push(`
        <div class="ls-guard-banner critical" id="ls-fat32-guard-banner" role="alert">
          <div class="ls-guard-title">
            <span>⚠ FAT32 4 GiB Single-File Risk</span>
            <span class="ls-pill danger">4 GiB Cap</span>
          </div>
          <div>${escapeHtml(fatWarn.message)}</div>
          <div class="ls-guard-actions">
            <button type="button" class="ls-chip-btn primary" data-ls-action="switch-to-pace">Slice via PACE Rings</button>
          </div>
        </div>`);
    }
    return blocks.join('');
  }

  private renderInlineMount(): void {
    const st = this.store.getState();
    const est = this.lastEstimate;
    const cap = evaluateCapacityVerdict(est, this.storageInfo);
    const net = evaluateNetworkGuardrail(est, this.networkStatus, this.host.getMapServerUrl());
    const activePreset = st.presets.find((p) => p.id === st.activePresetId);
    const presetBadge = activePreset
      ? `${activePreset.isDefault ? '★ ' : ''}${activePreset.name}`
      : 'Custom Cart';
    const netPillClass = net.tier === 0 ? 'sage' : net.tier === 1 ? 'amber' : 'danger';
    const netShort =
      net.isLanExempt
        ? 'LAN / Mesh'
        : this.networkStatus.connectionType === 'cellular'
          ? this.networkStatus.isConstrained
            ? 'Cellular · Low Data'
            : 'Cellular 5G/LTE'
          : this.networkStatus.connectionType === 'none'
            ? 'Offline'
            : 'Wi-Fi';
    const capFillClass = cap.status === 'blocked' ? 'blocked' : cap.status === 'low_space' ? 'warn' : '';

    const queueHtml =
      st.wifiQueue.length > 0
        ? `<div class="ls-wifi-queue-bar">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <strong>Wi-Fi Staging Queue (${st.wifiQueue.length} job${st.wifiQueue.length === 1 ? '' : 's'})</strong>
              <button type="button" class="ls-preset-del" data-ls-action="clear-wifi-queue" aria-label="Clear Wi-Fi queue">Clear</button>
            </div>
            <div>${escapeHtml(st.wifiQueue[0].areaLabel)} · ${st.wifiQueue[0].layers.length} heavy layer(s) (${formatBytesHuman(st.wifiQueue[0].estimatedBytes)}) waiting for unmetered Wi-Fi.</div>
          </div>`
        : '';

    this.mountEl.innerHTML = `
      ${this.renderScopeSwitcherHtml(false)}
      <div class="ls-quick-cart-card" id="ls-quick-cart-card">
        <div class="ls-quick-cart-top">
          <div>
            <h4 class="ls-quick-cart-title">Download Cart (${est.layerRows.length} layers)</h4>
            <div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:4px;">
              <span class="ls-pill sage">${escapeHtml(presetBadge)}</span>
              <span class="ls-pill ${netPillClass}">${escapeHtml(netShort)}</span>
            </div>
          </div>
          <div style="text-align:right;">
            <strong class="ls-mono" style="font-size:16px;color:var(--ls-terracotta);">${formatBytesHuman(est.totalBytes)}</strong>
            <div style="font-size:10px;color:var(--ls-muted);">${est.mode === 'full_region' ? 'Whole archive' : 'Range slice'}</div>
          </div>
        </div>

        <div class="ls-thumb-strip" aria-label="Layers in current download cart">
          ${est.layerRows
            .map((r) => {
              const d = LAYER_BY_ID[r.layerId];
              return `<button type="button" class="ls-mini-thumb" data-ls-open-detail="${r.layerId}" style="cursor:pointer;text-align:left;">
                <img class="ls-thumb-img" src="${d.previewAsset}" alt="${escapeHtml(d.shortName)}" />
                <span class="ls-mini-thumb-txt">
                  <strong>${escapeHtml(d.shortName)}</strong>
                  <span>${formatBytesHuman(r.estimatedBytes)}</span>
                </span>
              </button>`;
            })
            .join('')}
        </div>

        <div class="ls-cap-wrap">
          <div class="ls-cap-head">
            <span class="ls-mono">${escapeHtml(this.storageInfo.volumeLabel)}: ${formatBytesHuman(this.storageInfo.availableBytes)} free${this.storageInfo.isFat32 ? ' (FAT32)' : ''}</span>
            <span class="ls-mono" style="color:${cap.status === 'blocked' ? 'var(--ls-danger)' : cap.status === 'low_space' ? 'var(--ls-amber)' : 'var(--ls-sage)'};">${cap.usagePct}%</span>
          </div>
          <div class="ls-cap-track"><div class="ls-cap-fill ${capFillClass}" style="width:${Math.max(3, cap.usagePct)}%;"></div></div>
        </div>

        ${queueHtml}

        <div class="ls-cta-row">
          <button type="button" class="ls-cta-btn" id="btn-open-layer-store" data-ls-action="open-store">Browse Layer Store</button>
          <button type="button" class="ls-cta-btn" id="btn-open-presets-cart" data-ls-action="open-cart">Presets &amp; QR</button>
        </div>
        <button type="button" class="ls-cta-btn primary" id="btn-quick-checkout" data-ls-action="open-cart">
          Review &amp; Download (${formatBytesHuman(est.totalBytes)})
        </button>
      </div>
    `;

    this.bindContainerEvents(this.mountEl);
  }

  private renderModals(): void {
    const html: string[] = [];
    if (this.storeModalOpen) html.push(this.renderStoreModalHtml());
    if (this.cartModalOpen) html.push(this.renderCartCheckoutModalHtml());
    if (this.detailLayerId) html.push(this.renderDetailModalHtml(this.detailLayerId));
    if (this.qrModalOpen) html.push(this.renderQrModalHtml());
    this.modalHostEl.innerHTML = html.join('');
    this.bindContainerEvents(this.modalHostEl);
  }

  private renderStoreModalHtml(): string {
    const st = this.store.getState();
    const est = this.lastEstimate;
    const cap = evaluateCapacityVerdict(est, this.storageInfo);
    const net = evaluateNetworkGuardrail(est, this.networkStatus, this.host.getMapServerUrl());
    const filtered = filterLayerStoreCatalog(this.searchQuery, this.activeCategory);

    // Compute preview size per layer under active Area Scope
    const input = this.buildAreaScopeInput();
    const rowById = new Map(est.layerRows.map((r) => [r.layerId, r]));
    const cardsHtml = filtered
      .map((l) => {
        const inCart = this.store.hasLayer(l.id);
        let sizeBytes = rowById.get(l.id)?.estimatedBytes;
        if (sizeBytes === undefined) {
          const single = estimateCartForArea([{ layerId: l.id, paceRings: l.canonicalPaceRings }], input, { bundleViewer: false });
          sizeBytes = single.layerRows[0]?.estimatedBytes ?? l.fixedBytes ?? 0;
        }
        return `
          <article class="ls-card ${inCart ? 'in-cart' : ''}" data-layer-card="${l.id}">
            <div class="ls-card-media" data-ls-open-detail="${l.id}">
              <img class="ls-thumb-img" src="${l.previewAsset}" alt="${escapeHtml(l.name)}" loading="lazy" />
              <div class="ls-media-badges">
                <span class="ls-zoom-badge ${l.isUhd ? 'uhd' : ''}">${escapeHtml(l.zoomBadge)}</span>
                <span class="ls-size-badge ${l.heavyOptional ? 'heavy' : ''}">${formatBytesHuman(sizeBytes)}</span>
              </div>
            </div>
            <div class="ls-card-body">
              <div class="ls-card-title" data-ls-open-detail="${l.id}">${escapeHtml(l.name)}</div>
              <div class="ls-card-desc" data-ls-open-detail="${l.id}">${escapeHtml(l.shortDescription)}</div>
              <div class="ls-card-foot">
                <button type="button" class="ls-add-btn ${inCart ? 'added' : ''}" data-ls-toggle-layer="${l.id}">
                  ${inCart ? '✓ In Cart' : '+ Add to Cart'}
                </button>
                <button type="button" class="ls-detail-btn" data-ls-open-detail="${l.id}" aria-label="Details for ${escapeHtml(l.name)}">i</button>
              </div>
            </div>
          </article>`;
      })
      .join('');

    const activePreset = st.presets.find((p) => p.id === st.activePresetId);
    const capFillClass = cap.status === 'blocked' ? 'blocked' : cap.status === 'low_space' ? 'warn' : '';
    const netPillClass = net.tier === 0 ? 'sage' : net.tier === 1 ? 'amber' : 'danger';
    const storePresetsHtml = this.storePresetsMenuOpen
      ? `<div id="ls-store-presets-menu" class="ls-preflight-box" role="menu" aria-label="Layer presets">
          <div class="ls-head-row" style="margin-bottom:6px;">
            <span class="ls-section-h" style="margin:0;">Quick Loadout Presets</span>
            <button type="button" class="ls-chip-btn" style="min-height:30px;padding:2px 8px;" data-ls-action="open-cart">Manage / Save…</button>
          </div>
          <div class="ls-preset-grid">
            ${st.presets
              .map((p) => {
                const active = st.activePresetId === p.id;
                return `<button type="button" role="menuitem" class="ls-preset-chip ${active ? 'active' : ''}" data-ls-apply-preset="${escapeHtml(p.id)}">${p.isDefault ? '★ ' : ''}${escapeHtml(p.name)} (${p.items.length})</button>`;
              })
              .join('')}
          </div>
        </div>`
      : '';

    return `
      <div class="ls-modal-backdrop" id="ns-layer-store-modal" role="dialog" aria-modal="true" aria-label="Layer Store">
        <section class="ls-sheet">
          <header class="ls-sheet-head">
            <div class="ls-head-row">
              <h2 class="ls-head-title">
                <span>Layer Store</span>
                <button type="button" class="ls-pill sage" style="cursor:pointer;" data-ls-action="toggle-presets-menu" aria-haspopup="menu" aria-expanded="${this.storePresetsMenuOpen}">${escapeHtml(activePreset ? activePreset.name : 'Presets')} ▾</button>
              </h2>
              <div style="display:flex;gap:6px;">
                <button type="button" class="ls-icon-btn" data-ls-action="open-qr" title="Share Preset QR">QR</button>
                <button type="button" class="ls-icon-btn" data-ls-action="close-store" aria-label="Close Layer Store">✕</button>
              </div>
            </div>
            ${storePresetsHtml}
            ${this.renderScopeSwitcherHtml(true)}
            <input type="search" class="ls-search-input" id="ls-store-search" value="${escapeHtml(this.searchQuery)}" placeholder="Search ${LAYER_STORE_CATALOG.length} layers (LiDAR, Routing, Addresses, MVUM, Marine, RF…)" aria-label="Search layers" />
            <div class="ls-cat-strip" role="tablist" aria-label="Layer categories">
              ${LAYER_CATEGORIES.map(
                (c) =>
                  `<button type="button" role="tab" aria-selected="${this.activeCategory === c.id}" class="ls-cat-pill ${this.activeCategory === c.id ? 'active' : ''}" data-ls-cat="${c.id}">${escapeHtml(c.label)}</button>`,
              ).join('')}
            </div>
          </header>

          <div class="ls-sheet-scroll">
            <div class="ls-hero-card">
              <img class="ls-thumb-img" src="${STACK_HERO_ASSET}" alt="Multi-layer modular ZIM stack" />
              <div class="ls-hero-txt">
                <strong>Zero-Duplication Modular ZIM Stacking</strong>
                <span>Slice only your selected layers via .zim.idx · ${est.savingsVsFullRegionPct.toFixed(1)}% smaller than full states</span>
              </div>
              <span class="ls-pill uhd">z17 UHD</span>
            </div>

            <div class="ls-grid">${cardsHtml || '<div style="grid-column:1/-1;padding:18px;text-align:center;color:var(--ls-muted);">No matching layers.</div>'}</div>
          </div>

          <footer class="ls-floating-bar" id="ls-floating-cart-bar">
            <div class="ls-cap-wrap">
              <div class="ls-cap-head">
                <span class="ls-mono">${escapeHtml(this.storageInfo.volumeLabel)}: ${formatBytesHuman(this.storageInfo.availableBytes)} free</span>
                <span class="ls-pill ${netPillClass}">${escapeHtml(net.headline)}</span>
              </div>
              <div class="ls-cap-track"><div class="ls-cap-fill ${capFillClass}" style="width:${Math.max(3, cap.usagePct)}%;"></div></div>
            </div>
            <div class="ls-floating-row">
              <div class="ls-floating-meta">
                <strong>${est.layerRows.length} layers · ${formatBytesHuman(est.totalBytes)}</strong>
                <span>${est.mode === 'pace_polygon' ? `Dedup saved ${formatBytesHuman(est.dedupSavedBytes)} · ` : ''}Tap Open Cart for Presets &amp; Preflight</span>
              </div>
              <button type="button" class="ls-cta-btn primary" style="flex:0 0 auto;padding:8px 14px;" data-ls-action="open-cart">
                Open Cart ▸
              </button>
            </div>
          </footer>
        </section>
      </div>`;
  }

  private renderDetailModalHtml(layerId: StoreLayerId): string {
    const desc = LAYER_BY_ID[layerId];
    const inCart = this.store.hasLayer(layerId);
    const cartItem = this.store.getCartItem(layerId);
    const input = this.buildAreaScopeInput();
    const estRow =
      this.lastEstimate.layerRows.find((r) => r.layerId === layerId) ??
      estimateCartForArea([{ layerId, paceRings: desc.canonicalPaceRings }], input, { bundleViewer: false }).layerRows[0];

    const depHtml =
      desc.requiresLayers.length > 0
        ? desc.requiresLayers
            .map((reqId) => {
              const req = LAYER_BY_ID[reqId];
              const ok = this.store.hasLayer(reqId);
              return `<span class="ls-pill ${ok ? 'sage' : 'amber'}">${ok ? '✓' : '+'} Requires ${escapeHtml(req.shortName)}</span>`;
            })
            .join(' ')
        : `<span class="ls-pill sage">Standalone · No prerequisites</span>`;

    const zoomOptionsHtml =
      desc.isUhd
        ? `
          <div class="ls-section-h">Zoom &amp; Footprint Control (${escapeHtml(desc.shortName)})</div>
          <div class="ls-scope-actions">
            <button type="button" class="ls-chip-btn ${!cartItem?.maxZoomOverride && !cartItem?.clampCenter1Mi ? 'active' : ''}" data-ls-detail-opt="${layerId}:full">Full z16–17</button>
            <button type="button" class="ls-chip-btn ${cartItem?.maxZoomOverride === 16 ? 'active' : ''}" data-ls-detail-opt="${layerId}:z16">Cap at z16 (4× smaller)</button>
            <button type="button" class="ls-chip-btn ${cartItem?.clampCenter1Mi ? 'active' : ''}" data-ls-detail-opt="${layerId}:clamp1mi">Clamp Center 1 mi</button>
          </div>`
        : '';

    const extraUiHtml =
      layerId === 'ui_pack'
        ? `
          <div class="ls-section-h">Included Swappable UI Profiles (&lt; 2 MB)</div>
          <div class="ls-thumb-strip">
            ${UI_PROFILE_EXTRA_PREVIEWS.map(
              (p) => `<div class="ls-mini-thumb">
                <img class="ls-thumb-img" src="${p.asset}" alt="${escapeHtml(p.label)}" />
                <span class="ls-mini-thumb-txt"><strong>${escapeHtml(p.label)}</strong><span>&lt; 400 KB</span></span>
              </div>`,
            ).join('')}
          </div>`
        : '';

    return `
      <div class="ls-modal-backdrop z-top" id="ns-layer-detail-modal" role="dialog" aria-modal="true" aria-label="Layer details: ${escapeHtml(desc.name)}">
        <section class="ls-sheet" style="max-width:560px;height:auto;max-height:92vh;">
          <header class="ls-sheet-head">
            <div class="ls-head-row">
              <h2 class="ls-head-title">${escapeHtml(desc.name)}</h2>
              <button type="button" class="ls-icon-btn" data-ls-action="close-detail" aria-label="Close details">✕</button>
            </div>
          </header>

          <div class="ls-sheet-scroll">
            <img class="ls-detail-hero ls-thumb-img" src="${desc.previewAsset}" alt="${escapeHtml(desc.name)}" />

            <div class="ls-kv-grid">
              <div class="ls-kv-box">
                <small>Zoom Ladder</small>
                <strong class="ls-mono">${escapeHtml(desc.zoomRange)}</strong>
              </div>
              <div class="ls-kv-box">
                <small>Est. For Active Scope</small>
                <strong class="ls-mono" style="color:var(--ls-terracotta);">${formatBytesHuman(estRow.estimatedBytes)}</strong>
              </div>
              <div class="ls-kv-box">
                <small>License</small>
                <strong>${escapeHtml(desc.licenseBadge)}</strong>
              </div>
              <div class="ls-kv-box">
                <small>Compositing Stack</small>
                <strong class="ls-mono">Z-Order #${desc.stackOrder}</strong>
              </div>
            </div>

            <div class="ls-section-h">Dependencies</div>
            <div class="ls-tags-row">${depHtml}</div>

            <div class="ls-section-h">What It Contains</div>
            <ul class="ls-bullets">
              ${desc.contains.map((c) => `<li>${escapeHtml(c)}</li>`).join('')}
            </ul>

            <div class="ls-section-h">Best For</div>
            <div class="ls-tags-row">
              ${desc.bestFor.map((b) => `<span class="ls-pill cyan">${escapeHtml(b)}</span>`).join('')}
            </div>

            <div class="ls-section-h">Source Data &amp; Pack Pattern</div>
            <div style="font-size:11.5px;color:var(--ls-prose);">${escapeHtml(desc.sourceData)} · <code class="ls-mono">${escapeHtml(desc.packPattern)}</code></div>

            ${zoomOptionsHtml}
            ${extraUiHtml}
          </div>

          <footer class="ls-floating-bar">
            <div class="ls-cta-row">
              <button type="button" class="ls-cta-btn" data-ls-action="close-detail">Back</button>
              <button type="button" class="ls-cta-btn ${inCart ? 'sage' : 'primary'}" data-ls-toggle-layer="${layerId}">
                ${inCart ? '✓ In Cart (Tap to Remove)' : `+ Add to Cart (${formatBytesHuman(estRow.estimatedBytes)})`}
              </button>
            </div>
          </footer>
        </section>
      </div>`;
  }

  private renderCartCheckoutModalHtml(): string {
    const st = this.store.getState();
    const est = this.lastEstimate;
    const cap = evaluateCapacityVerdict(est, this.storageInfo);
    const net = evaluateNetworkGuardrail(est, this.networkStatus, this.host.getMapServerUrl());
    const heaviest = [...est.layerRows].sort((a, b) => b.estimatedBytes - a.estimatedBytes)[0];

    const presetsHtml = st.presets
      .map((p) => {
        const active = st.activePresetId === p.id;
        return `<span class="ls-preset-chip ${active ? 'active' : ''}">
          <button type="button" style="border:none;background:transparent;color:inherit;font:inherit;cursor:pointer;padding:0;" data-ls-apply-preset="${escapeHtml(p.id)}">
            ${p.isDefault ? '★ ' : ''}${escapeHtml(p.name)}
          </button>
          ${!p.builtIn ? `<button type="button" class="ls-preset-del" data-ls-del-preset="${escapeHtml(p.id)}" aria-label="Delete ${escapeHtml(p.name)}">×</button>` : ''}
        </span>`;
      })
      .join('');

    const capFillClass = cap.status === 'blocked' ? 'blocked' : cap.status === 'low_space' ? 'warn' : '';
    const canStartPrimary = cap.status !== 'blocked' && est.layerRows.length > 0;

    let networkActionHtml = '';
    if (net.tier === 2 && net.canSmartSplit) {
      const nowLabel = net.isCellularOrMetered ? 'Now on LTE/5G (Essentials)' : 'Download Now (Essentials)';
      const queueLabel = net.isCellularOrMetered ? 'Queue for Wi-Fi (Heavy)' : 'Defer Heavy Layers';
      const anywayLabel = net.isCellularOrMetered ? 'Cellular Anyway' : 'Download All';
      networkActionHtml = `
        <div class="ls-split-box" id="ls-smart-split-box">
          <div class="ls-guard-title">
            <span>⚠ ${escapeHtml(net.headline)}</span>
            <span class="ls-pill danger">Tier 2 Guardrail</span>
          </div>
          <div style="font-size:11.5px;color:var(--ls-fg);">${escapeHtml(net.detail)}</div>
          <div class="ls-split-cols">
            <div class="ls-split-col">
              <strong>${nowLabel}</strong>
              <span class="ls-mono" style="color:var(--ls-sage);">${formatBytesHuman(net.essentialBytes)}</span>
              <div style="color:var(--ls-muted);margin-top:2px;">${net.essentialItems.map((i) => LAYER_BY_ID[i.layerId].shortName).join(', ')}</div>
            </div>
            <div class="ls-split-col">
              <strong>${queueLabel}</strong>
              <span class="ls-mono" style="color:var(--ls-amber);">${formatBytesHuman(net.heavyWifiBytes)}</span>
              <div style="color:var(--ls-muted);margin-top:2px;">${net.heavyWifiItems.map((i) => LAYER_BY_ID[i.layerId].shortName).join(', ')}</div>
            </div>
          </div>
          <button type="button" class="ls-cta-btn primary" id="btn-smart-split-download" data-ls-action="smart-split" ${!canStartPrimary ? 'disabled' : ''}>
            Smart Split: ${formatBytesHuman(net.essentialBytes)} Now + ${formatBytesHuman(net.heavyWifiBytes)} Queued
          </button>
          <div class="ls-cta-row">
            <button type="button" class="ls-cta-btn" data-ls-action="queue-all-wifi" ${est.layerRows.length === 0 ? 'disabled' : ''}>Queue All for Wi-Fi</button>
            <button type="button" class="ls-cta-btn" id="btn-checkout-start" data-ls-action="download-anyway" ${!canStartPrimary ? 'disabled' : ''}>${anywayLabel}</button>
          </div>
        </div>`;
    } else if (net.tier >= 1) {
      networkActionHtml = `
        <div class="ls-guard-banner ${net.tier === 2 ? 'critical' : ''}" id="ls-cellular-banner">
          <div class="ls-guard-title">
            <span>⚠ ${escapeHtml(net.headline)}</span>
            <span class="ls-pill ${net.tier === 2 ? 'danger' : 'amber'}">Tier ${net.tier}</span>
          </div>
          <div>${escapeHtml(net.detail)}</div>
          <div class="ls-cta-row">
            ${
              net.isCellularOrMetered
                ? `<button type="button" class="ls-chip-btn ${this.waitForWifiToggle ? 'active' : ''}" style="flex:1;" data-ls-action="toggle-wait-wifi">
                    ${this.waitForWifiToggle ? '✓ Wait for Wi-Fi (Unmetered)' : 'Wait for Wi-Fi'}
                  </button>`
                : ''
            }
            <button type="button" class="ls-cta-btn primary" id="btn-checkout-start" style="flex:1;" data-ls-action="${net.isCellularOrMetered && this.waitForWifiToggle ? 'queue-all-wifi' : 'download-anyway'}" ${!canStartPrimary ? 'disabled' : ''}>
              ${net.isCellularOrMetered && this.waitForWifiToggle ? 'Queue for Wi-Fi' : `Download (${formatBytesHuman(est.totalBytes)})`}
            </button>
          </div>
        </div>`;
    } else {
      networkActionHtml = `
        <div class="ls-preflight-box" style="border-color:var(--ls-sage);">
          <div class="ls-guard-title">
            <span style="color:var(--ls-sage);">✓ ${escapeHtml(net.headline)}</span>
            <span class="ls-pill sage">Tier 0 Clear</span>
          </div>
          <div style="font-size:11.5px;color:var(--ls-prose);">${escapeHtml(net.detail)}</div>
          <button type="button" class="ls-cta-btn primary" id="btn-checkout-start" data-ls-action="download-anyway" ${!canStartPrimary ? 'disabled' : ''}>
            Start Download (${est.layerRows.length} layers · ${formatBytesHuman(est.totalBytes)})
          </button>
        </div>`;
    }

    return `
      <div class="ls-modal-backdrop z-top" id="ns-cart-checkout-modal" role="dialog" aria-modal="true" aria-label="Cart, Presets and Checkout Preflight">
        <section class="ls-sheet">
          <header class="ls-sheet-head">
            <div class="ls-head-row">
              <h2 class="ls-head-title">Cart, Presets &amp; Preflight</h2>
              <div style="display:flex;gap:6px;">
                <button type="button" class="ls-icon-btn" data-ls-action="open-qr">Share QR</button>
                <button type="button" class="ls-icon-btn" data-ls-action="close-cart" aria-label="Close cart">✕</button>
              </div>
            </div>
            ${this.renderScopeSwitcherHtml(true)}
          </header>

          <div class="ls-sheet-scroll">
            <div class="ls-preflight-box">
              <div class="ls-head-row">
                <span class="ls-section-h" style="margin:0;">Saved Presets (nosignalmaps.layer-preset.v1)</span>
                <div style="display:flex;gap:5px;">
                  <button type="button" class="ls-chip-btn active" style="min-height:36px;padding:4px 9px;" data-ls-action="save-default">★ Save Default</button>
                  <button type="button" class="ls-chip-btn" style="min-height:36px;padding:4px 9px;" data-ls-action="toggle-new-preset">+ New</button>
                </div>
              </div>
              ${
                this.showNewPresetForm
                  ? `<div class="ls-inline-form">
                      <input type="text" id="ls-new-preset-name" maxlength="36" placeholder="Preset name (e.g. Yosemite SAR)" />
                      <button type="button" class="ls-chip-btn primary" data-ls-action="create-preset">Save</button>
                    </div>`
                  : ''
              }
              <div class="ls-preset-grid">${presetsHtml}</div>
            </div>

            <div class="ls-preflight-box">
              <div class="ls-head-row">
                <span class="ls-section-h" style="margin:0;">Per-Layer Preflight Breakdown</span>
                <span class="ls-pill ${est.source === 'api_exact' ? 'sage' : 'cyan'}">
                  ${this.remotePreflightLoading ? 'Estimating…' : escapeHtml(this.remotePreflightNote || (est.source === 'api_exact' ? 'Exact .zim.idx' : 'Calibrated Stage 1'))}
                </span>
              </div>
              ${
                est.layerRows.length > 0
                  ? est.layerRows
                      .map((r) => {
                        const d = LAYER_BY_ID[r.layerId];
                        return `<div class="ls-cart-row">
                    <img class="ls-thumb-img" src="${d.previewAsset}" alt="${escapeHtml(d.shortName)}" />
                    <div class="ls-cart-row-info">
                      <strong>${escapeHtml(r.name)}</strong>
                      <span>${escapeHtml(r.scopeSummary)}${r.warnings.length ? ` · ⚠ ${escapeHtml(r.warnings[0])}` : ''}</span>
                    </div>
                    <span class="ls-cart-row-size ${r.heavyOptional ? 'heavy' : ''}">${formatBytesHuman(r.estimatedBytes)}</span>
                    <button type="button" class="ls-cart-rm" data-ls-rm-layer="${r.layerId}" aria-label="Remove ${escapeHtml(r.name)}">×</button>
                  </div>`;
                      })
                      .join('')
                  : `<div style="padding:12px 6px;text-align:center;color:var(--ls-muted);font-size:12px;">
                      Cart is empty. Pick a preset above or browse the Layer Store to add layers.
                      <div style="margin-top:8px;"><button type="button" class="ls-chip-btn primary" data-ls-action="open-store">Browse Layer Store</button></div>
                    </div>`
              }
              <div style="display:flex;justify-content:space-between;align-items:center;padding-top:6px;border-top:1px solid var(--ls-border);">
                <label style="display:flex;align-items:center;gap:8px;font-size:12px;cursor:pointer;">
                  <input type="checkbox" data-ls-opt="bundleViewer" ${st.bundleViewer ? 'checked' : ''} />
                  <span>Bundle Standalone Offline Viewer (+1.3 MB)</span>
                </label>
                <strong class="ls-mono" style="font-size:15px;color:var(--ls-terracotta);">${formatBytesHuman(est.totalBytes)}</strong>
              </div>
              ${
                est.mode === 'pace_polygon' && est.dedupSavedBytes > 0
                  ? `<div style="font-size:11px;color:var(--ls-sage);">✓ Tile-union dedup saved <strong class="ls-mono">${formatBytesHuman(est.dedupSavedBytes)}</strong> (${est.dedupOverlapPct}%) across PACE + Polygon overlap.</div>`
                  : ''
              }
            </div>

            <div class="ls-preflight-box" id="ls-capacity-card" style="border-color:${cap.status === 'blocked' ? 'var(--ls-danger)' : cap.status === 'low_space' ? 'var(--ls-amber)' : 'var(--ls-border-strong)'};">
              <div class="ls-head-row">
                <span class="ls-section-h" style="margin:0;">Device Storage Capacity</span>
                <span class="ls-pill ${cap.status === 'blocked' ? 'danger' : cap.status === 'low_space' ? 'amber' : 'sage'}">${escapeHtml(cap.status === 'ok' ? 'Fits' : cap.status === 'low_space' ? 'Low Space' : 'Blocked')}</span>
              </div>
              <div class="ls-cap-wrap">
                <div class="ls-cap-head">
                  <strong style="font-size:12px;">${escapeHtml(cap.headline)}</strong>
                  <span class="ls-mono">${formatBytesHuman(cap.requiredFootprintBytes)} / ${formatBytesHuman(cap.availableBytes)}</span>
                </div>
                <div class="ls-cap-track"><div class="ls-cap-fill ${capFillClass}" style="width:${Math.max(3, cap.usagePct)}%;"></div></div>
                <div style="font-size:11px;color:var(--ls-muted);">${escapeHtml(cap.detail)}</div>
              </div>
              ${
                cap.status !== 'ok' && heaviest
                  ? `<button type="button" class="ls-chip-btn danger" data-ls-rm-layer="${heaviest.layerId}">
                      Quick-Remove Heaviest: ${escapeHtml(LAYER_BY_ID[heaviest.layerId].shortName)} (-${formatBytesHuman(heaviest.estimatedBytes)})
                    </button>`
                  : ''
              }
            </div>

            ${networkActionHtml}
          </div>
        </section>
      </div>`;
  }

  private renderQrModalHtml(): string {
    const st = this.store.getState();
    const activePreset = st.presets.find((p) => p.id === st.activePresetId);
    const label = activePreset ? activePreset.name : 'Custom Layer Cart';
    const uri = encodePresetQrUri({
      name: label,
      items: st.activeCart,
      bundleViewer: st.bundleViewer,
    });
    const svg = renderPresetQrSvg(uri, 184);
    const bytes = new TextEncoder().encode(uri).length;

    return `
      <div class="ls-modal-backdrop z-qr" id="ns-preset-qr-modal" role="dialog" aria-modal="true" aria-label="Offline NoSignalDrop Preset QR">
        <section class="ls-dialog">
          <header class="ls-sheet-head">
            <div class="ls-head-row">
              <h2 class="ls-head-title">Offline Preset QR Share</h2>
              <button type="button" class="ls-icon-btn" data-ls-action="close-qr" aria-label="Close QR share">✕</button>
            </div>
          </header>

          <div class="ls-sheet-scroll">
            <div class="ls-qr-box">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:center;">
                <strong>${escapeHtml(label)}</strong>
                <span class="ls-pill sage ls-mono">${bytes} / 520 B</span>
                <span class="ls-pill">${st.activeCart.length} layers</span>
              </div>
              <div class="ls-qr-svg-wrap" id="ls-preset-qr-svg">${svg}</div>
              <div style="font-size:11px;color:var(--ls-muted);text-align:center;">
                Scan offline at the trailhead via NoSignalDrop to load this exact layer loadout — zero internet needed.
              </div>
              <div class="ls-qr-uri" id="ls-preset-qr-uri">${escapeHtml(uri)}</div>
              <button type="button" class="ls-cta-btn primary" style="width:100%;" data-ls-action="copy-qr-uri" data-uri="${escapeHtml(uri)}">Copy Preset Link</button>
            </div>

            <div class="ls-section-h">Import Teammate Preset (QR URI or JSON)</div>
            <div class="ls-inline-form">
              <input type="text" id="ls-import-qr-input" placeholder="Paste nosignalmaps://p?v=1&d=… or JSON" />
              <button type="button" class="ls-chip-btn primary" data-ls-action="import-qr">Import</button>
            </div>
            ${this.qrImportError ? `<div style="font-size:11px;color:var(--ls-danger);">${escapeHtml(this.qrImportError)}</div>` : ''}
          </div>
        </section>
      </div>`;
  }

  private bindContainerEvents(root: HTMLElement): void {
    root.querySelectorAll<HTMLButtonElement>('[data-ls-scope]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.dataset.lsScope as AreaScopeMode;
        this.setAreaMode(mode);
      });
    });

    root.querySelectorAll<HTMLSelectElement>('[data-ls-region-select]').forEach((sel) => {
      sel.addEventListener('change', () => {
        this.selectedRegionId = sel.value;
        this.syncAndRender();
        if (this.cartModalOpen) void this.runRemotePreflightEstimate();
      });
    });

    root.querySelectorAll<HTMLElement>('.ls-modal-backdrop').forEach((backdrop) => {
      backdrop.addEventListener('click', (e) => {
        if (e.target !== backdrop) return;
        if (backdrop.id === 'ns-preset-qr-modal') this.qrModalOpen = false;
        else if (backdrop.id === 'ns-layer-detail-modal') this.detailLayerId = null;
        else if (backdrop.id === 'ns-cart-checkout-modal') this.cartModalOpen = false;
        else if (backdrop.id === 'ns-layer-store-modal') {
          this.storeModalOpen = false;
          this.storePresetsMenuOpen = false;
        }
        this.renderModals();
      });
    });

    root.querySelectorAll<HTMLButtonElement>('[data-ls-cat]').forEach((btn) => {
      btn.addEventListener('click', () => {
        this.activeCategory = btn.dataset.lsCat as LayerCategoryId;
        this.renderModals();
      });
    });

    const searchInput = root.querySelector<HTMLInputElement>('#ls-store-search');
    if (searchInput) {
      searchInput.addEventListener('input', () => {
        this.searchQuery = searchInput.value;
        const pos = searchInput.selectionStart ?? this.searchQuery.length;
        this.renderModals();
        const nextInput = this.modalHostEl.querySelector<HTMLInputElement>('#ls-store-search');
        if (nextInput) {
          nextInput.focus();
          nextInput.setSelectionRange(pos, pos);
        }
      });
    }

    root.querySelectorAll<HTMLElement>('[data-ls-open-detail]').forEach((el) => {
      el.addEventListener('click', () => {
        const id = el.dataset.lsOpenDetail as StoreLayerId;
        if (id && id in LAYER_BY_ID) this.openDetailModal(id);
      });
    });

    root.querySelectorAll<HTMLButtonElement>('[data-ls-toggle-layer]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = btn.dataset.lsToggleLayer as StoreLayerId;
        const res = this.store.toggleLayer(id);
        if (res.added && res.addedDependencies.length > 0) {
          const names = res.addedDependencies.map((d) => LAYER_BY_ID[d].shortName).join(' + ');
          this.host.showToast(`Added ${LAYER_BY_ID[id].shortName} (+ required ${names})`);
        } else if (!res.added && res.removedDependents.length > 0) {
          const names = res.removedDependents.map((d) => LAYER_BY_ID[d].shortName).join(', ');
          this.host.showToast(`Removed ${LAYER_BY_ID[id].shortName} & dependent ${names}`);
        }
      });
    });

    root.querySelectorAll<HTMLButtonElement>('[data-ls-rm-layer]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.dataset.lsRmLayer as StoreLayerId;
        this.store.removeLayer(id, true);
        this.host.showToast(`Removed ${LAYER_BY_ID[id].shortName} from cart`);
      });
    });

    root.querySelectorAll<HTMLButtonElement>('[data-ls-detail-opt]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const [id, opt] = (btn.dataset.lsDetailOpt ?? '').split(':') as [StoreLayerId, string];
        if (!this.store.hasLayer(id)) this.store.addLayer(id);
        if (opt === 'full') this.store.updateLayerOptions(id, { maxZoomOverride: undefined, clampCenter1Mi: false });
        else if (opt === 'z16') this.store.updateLayerOptions(id, { maxZoomOverride: 16, clampCenter1Mi: false });
        else if (opt === 'clamp1mi') this.store.updateLayerOptions(id, { clampCenter1Mi: true });
        this.host.showToast(`Updated ${LAYER_BY_ID[id].shortName} zoom scope`);
      });
    });

    root.querySelectorAll<HTMLButtonElement>('[data-ls-apply-preset]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.dataset.lsApplyPreset ?? '';
        this.storePresetsMenuOpen = false;
        const applied = this.store.applyPreset(id);
        if (applied) this.host.showToast(`Loaded preset: ${applied.name}`);
      });
    });

    root.querySelectorAll<HTMLButtonElement>('[data-ls-del-preset]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = btn.dataset.lsDelPreset ?? '';
        if (this.store.deletePreset(id)) this.host.showToast('Deleted custom preset');
      });
    });

    root.querySelectorAll<HTMLInputElement>('[data-ls-opt]').forEach((inp) => {
      inp.addEventListener('change', () => {
        if (inp.dataset.lsOpt === 'bundleViewer') {
          this.store.setOptions({ bundleViewer: inp.checked });
        }
      });
    });

    root.querySelectorAll<HTMLButtonElement>('[data-ls-action]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const act = btn.dataset.lsAction;
        if (act === 'open-store') {
          this.cartModalOpen = false;
          this.openStoreModal();
        } else if (act === 'close-store') {
          this.storeModalOpen = false;
          this.storePresetsMenuOpen = false;
          this.renderModals();
        } else if (act === 'toggle-presets-menu') {
          this.storePresetsMenuOpen = !this.storePresetsMenuOpen;
          this.renderModals();
        } else if (act === 'open-cart') {
          this.storePresetsMenuOpen = false;
          this.openCartCheckoutModal();
        } else if (act === 'close-cart') {
          this.cartModalOpen = false;
          this.renderModals();
        } else if (act === 'close-detail') {
          this.detailLayerId = null;
          this.renderModals();
        } else if (act === 'open-qr') this.openQrModal();
        else if (act === 'close-qr') {
          this.qrModalOpen = false;
          this.renderModals();
        } else if (act === 'toggle-view-buffer') {
          this.viewBufferMi = this.viewBufferMi > 0 ? 0 : 2;
          this.syncAndRender();
        } else if (act === 'clamp-uhd-1mi') {
          this.store.clampHeavyUhdToCenter1Mi();
          this.host.showToast('Clamped UHD / NAIP to center 1 mi core');
        } else if (act === 'clear-clamp') {
          this.store.clearCenterClamp();
        } else if (act === 'switch-to-pace') {
          this.setAreaMode('pace', { ensureGeometry: true });
          this.host.showToast('Switched to PACE Rings (UHD scoped to 1 mi core)');
        } else if (act === 'zoom-in-map') {
          this.host.zoomInMap(14.2);
          this.host.showToast('Zoomed in to local valley view');
        } else if (act === 'edit-pace') {
          this.closeAllModals();
          this.host.openPaceTuner();
        } else if (act === 'edit-polygon') {
          this.closeAllModals();
          this.host.openPolygonTuner();
        } else if (act === 'save-default') {
          const saved = this.store.saveCartAsDefault();
          this.host.showToast(`Saved "${saved.name}" as your default cart`);
        } else if (act === 'toggle-new-preset') {
          this.showNewPresetForm = !this.showNewPresetForm;
          this.renderModals();
        } else if (act === 'create-preset') {
          const inp = this.modalHostEl.querySelector<HTMLInputElement>('#ls-new-preset-name');
          const name = inp?.value || 'Mission Loadout';
          this.showNewPresetForm = false;
          const created = this.store.createPreset(name, false);
          this.host.showToast(`Saved preset "${created.name}"`);
        } else if (act === 'toggle-wait-wifi') {
          this.waitForWifiToggle = !this.waitForWifiToggle;
          this.renderModals();
        } else if (act === 'smart-split') {
          void this.executeSmartSplit();
        } else if (act === 'queue-all-wifi') {
          void this.executeQueueWifiAll();
        } else if (act === 'download-anyway') {
          void this.executeDirectDownload();
        } else if (act === 'clear-wifi-queue') {
          this.store.clearWifiQueue();
          this.host.showToast('Cleared Wi-Fi staging queue');
        } else if (act === 'copy-qr-uri') {
          const uri = btn.dataset.uri ?? '';
          if (uri && navigator.clipboard?.writeText) {
            void navigator.clipboard.writeText(uri).catch(() => undefined);
          }
          this.host.showToast('Copied offline preset link');
        } else if (act === 'import-qr') {
          const inp = this.modalHostEl.querySelector<HTMLInputElement>('#ls-import-qr-input');
          const decoded = decodePresetQrUri(inp?.value ?? '');
          if (!decoded) {
            this.qrImportError = 'Invalid preset URI or JSON payload.';
            this.renderModals();
          } else {
            this.qrModalOpen = false;
            this.qrImportError = '';
            this.store.importPreset(decoded);
            this.host.showToast(`Imported preset "${decoded.name}" (${decoded.items.length} layers)`);
          }
        }
      });
    });
  }

  private async executeSmartSplit(): Promise<void> {
    const est = this.lastEstimate;
    const net = evaluateNetworkGuardrail(est, this.networkStatus, this.host.getMapServerUrl());
    const essentialIds = net.essentialItems.map((i) => i.layerId);
    const heavyIds = net.heavyWifiItems.map((i) => i.layerId);
    if (heavyIds.length > 0) {
      this.store.enqueueWifiJob({
        areaLabel: `${this.areaMode.toUpperCase()} (${Math.round(est.areaKm2).toLocaleString()} km²)`,
        layers: heavyIds,
        estimatedBytes: net.heavyWifiBytes,
        requiresUnmetered: true,
        status: 'queued_wifi',
      });
    }
    this.closeAllModals();
    this.host.showToast(
      `Smart Split active: downloading ${formatBytesHuman(net.essentialBytes)} essentials now + queued ${formatBytesHuman(net.heavyWifiBytes)} for Wi-Fi`,
      4500,
    );
    await this.host.onStartDownload({
      layerIds: essentialIds,
      areaMode: this.areaMode,
      requiresUnmetered: false,
      est,
      splitLabel: `Essentials (${formatBytesHuman(net.essentialBytes)}) now · Heavy queued for Wi-Fi`,
    });
  }

  private async executeQueueWifiAll(): Promise<void> {
    const est = this.lastEstimate;
    const allIds = est.layerRows.map((i) => i.layerId);
    this.store.enqueueWifiJob({
      areaLabel: `${this.areaMode.toUpperCase()} (${Math.round(est.areaKm2).toLocaleString()} km²)`,
      layers: allIds,
      estimatedBytes: est.totalBytes,
      requiresUnmetered: true,
      status: 'queued_wifi',
    });
    this.closeAllModals();
    this.host.showToast(`Queued ${allIds.length} layers (${formatBytesHuman(est.totalBytes)}) for unmetered Wi-Fi`, 4000);
    await this.host.onStartDownload({
      layerIds: allIds,
      areaMode: this.areaMode,
      requiresUnmetered: true,
      est,
    });
  }

  private async executeDirectDownload(): Promise<void> {
    const est = this.lastEstimate;
    const allIds = est.layerRows.map((i) => i.layerId);
    this.closeAllModals();
    await this.host.onStartDownload({
      layerIds: allIds,
      areaMode: this.areaMode,
      requiresUnmetered: false,
      est,
    });
  }
}
