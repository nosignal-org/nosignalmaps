/**
 * Compact HUD deck & switcher controller for `openmapzim.ui-profile.v1`.
 *
 * Keeps `main.ts` wiring minimal and isolates widget DOM rendering, attitude
 * readings, MVUM filter chips, expandable trail card state, and JSON import/export.
 */

import {
  buildMarineLegendGradientCss,
  formatMarineSoundingDensityLabel,
  MARINE_SOUNDING_DENSITY_LEVELS,
  normalizeMarinePresetId,
  normalizeMarineSoundingDensity,
  type MarineReliefPaletteId,
  type MarineReliefPresetId,
  type MarineShaderConfig,
  type MarineSoundingDensity,
} from '../protocol/terrain_relief_proto';

export const LAYERS_UI_MODE_STORAGE_KEY = 'nosignal.layers_ui_mode.v1';
export const OFFROAD_TILT_HUD_STORAGE_KEY = 'nosignal.offroad_tilt_hud_enabled.v1';
export type LayersUiMode = 'basic' | 'advanced';

export function readOffroadTiltHudEnabled(): boolean {
  try {
    const raw = window.localStorage.getItem(OFFROAD_TILT_HUD_STORAGE_KEY);
    if (raw === '0' || raw === 'false') return false;
    return true;
  } catch {
    return true;
  }
}

export function writeOffroadTiltHudEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(OFFROAD_TILT_HUD_STORAGE_KEY, enabled ? '1' : '0');
  } catch {
    // Ignore storage quota/privacy restrictions
  }
}

export function readLayersUiMode(): LayersUiMode {
  try {
    return window.localStorage.getItem(LAYERS_UI_MODE_STORAGE_KEY) === 'advanced'
      ? 'advanced'
      : 'basic';
  } catch {
    return 'basic';
  }
}

export function writeLayersUiMode(mode: LayersUiMode): void {
  try {
    window.localStorage.setItem(LAYERS_UI_MODE_STORAGE_KEY, mode);
  } catch {
    // Ignore storage quota/privacy restrictions
  }
}

const RED_LIGHT_MARINE_GRADIENT = 'linear-gradient(90deg, #450a0a 0%, #991b1b 50%, #ef4444 100%)';
import {
  applyUiProfileTokens,
  BUILTIN_UI_PROFILES,
  clearUiProfileTokens,
  exportProfileJson,
  getBuiltinUiProfile,
  getNativeBridge,
  importProfileJson,
  renderInclinometerSvg,
  type MvumFilterId,
  type TrailDifficultyPalette,
  type UiProfile,
  type UiProfileLandMode,
  type UiProfileTheme,
  validateUiProfile,
} from './ui_profile';

export interface UiProfileHudCallbacks {
  setThemeMode: (mode: UiProfileTheme) => void;
  getThemeMode: () => UiProfileTheme;
  setBatterySaver: (on: boolean) => void;
  getBatterySaver: () => boolean;
  setLandMode: (mode: UiProfileLandMode) => void;
  setCastShadows: (on: boolean) => void;
  getCastShadows: () => boolean;
  openLosDrawer: () => void;
  focusSolarScrubber: () => void;
  getSolarSummary: () => string;
  getCacheInfo: () => { packCount: number; offlineReady: boolean; label?: string };
  getActiveElevationLabel: () => string;
  onMvumFilterChange: (filter: MvumFilterId) => void;
  onConvoyToggle: (visible: boolean) => void;
  onTrailPaletteChange: (palette: TrailDifficultyPalette | null) => void;
  setMarinePreset?: (id: string) => void;
  getMarinePreset?: () => string;
  setMarineDepthUnit?: (unit: 'ft' | 'm') => void;
  getMarineDepthUnit?: () => 'ft' | 'm';
  setMarineSoundingDensity?: (density: MarineSoundingDensity) => void;
  getMarineSoundingDensity?: () => MarineSoundingDensity;
  getMarineShader?: () => MarineShaderConfig;
  setMarineShader?: (patch: Partial<MarineShaderConfig>) => void;
  resetMarineShaderAuto?: () => void;
  getMarineUhdStatus?: () => { hasUhd: boolean; maxZoom: number; label: string; insideBox: boolean };
  onLayersUiModeChange?: (mode: LayersUiMode) => void;
  onProfileChange?: (profile: UiProfile | null) => void;
}

const MVUM_CHIPS: readonly { id: MvumFilterId; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: '4x4', label: '4x4' },
  { id: 'high_clearance', label: 'High Clr' },
  { id: 'moto', label: 'Moto' },
  { id: 'open_now', label: 'Open Now' },
];

const SVG_ICON_RADIO =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5a9 9 0 0 1 14 0"/><path d="M8.5 16a4.5 4.5 0 0 1 7 0"/><circle cx="12" cy="19" r="1.2"/></svg>';
const SVG_ICON_PIN =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s-6-5.3-6-10a6 6 0 1 1 12 0c0 4.7-6 10-6 10z"/><circle cx="12" cy="11" r="2.2"/></svg>';
const SVG_ICON_SUN =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
const SVG_ICON_MOON =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>';

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export class UiProfileHudController {
  private readonly selectEl: HTMLSelectElement;
  private readonly importInputEl: HTMLInputElement;
  private readonly exportBtnEl: HTMLButtonElement;
  private readonly statusEl: HTMLElement;
  private readonly hudEl: HTMLElement;
  private readonly cb: UiProfileHudCallbacks;

  private activeProfile: UiProfile | null = null;
  private customProfiles = new Map<string, UiProfile>();
  private mvumFilter: MvumFilterId = 'all';
  private convoyVisible = false;
  private trailCardExpanded = false;
  private marineTuningOpen = false;
  private layersUiMode: LayersUiMode = readLayersUiMode();
  private inclinometerVisible: boolean = readOffroadTiltHudEnabled();
  private marineSliderTimer: ReturnType<typeof setTimeout> | null = null;
  private oledOverride = false;
  private uiDirLoaded = false;
  private pitchDeg = 0;
  private rollDeg = 0;
  private attitudeSource = 'Level (sim)';

  constructor(cb: UiProfileHudCallbacks) {
    this.cb = cb;
    this.selectEl = document.getElementById('select-ui-profile') as HTMLSelectElement;
    this.importInputEl = document.getElementById('input-ui-profile-import') as HTMLInputElement;
    this.exportBtnEl = document.getElementById('btn-ui-profile-export') as HTMLButtonElement;
    this.statusEl = document.getElementById('ui-profile-status')!;
    this.hudEl = document.getElementById('ui-profile-hud')!;

    this.selectEl.addEventListener('change', () => {
      const val = this.selectEl.value;
      if (val === 'default') this.clearProfile();
      else this.setProfileById(val);
    });

    this.importInputEl.addEventListener('change', () => {
      const file = this.importInputEl.files?.[0];
      if (!file) return;
      void file.text().then((text) => {
        this.importFromJson(text);
        this.importInputEl.value = '';
      });
    });

    this.exportBtnEl.addEventListener('click', () => {
      const json = this.exportActiveJson();
      const name = `${this.activeProfile?.id ?? 'default-field-viewer'}.ui-profile.json`;
      const blob = new Blob([json], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = name;
      a.click();
      URL.revokeObjectURL(url);
      this.setStatus(`Exported ${name}`, false);
    });

    const dirBtn = document.getElementById('btn-ui-directory') as HTMLButtonElement | null;
    if (dirBtn) {
      if (!/^https?:$/.test(window.location.protocol)) {
        dirBtn.hidden = true;
      } else {
        dirBtn.addEventListener('click', () => this.openCommunityDirectory(dirBtn));
      }
    }

    this.bindDeviceOrientation();
  }

  private openCommunityDirectory(btn: HTMLButtonElement): void {
    const win = window as unknown as {
      __nsDesktopUiDir?: {
        importFromJson: (raw: string) => { ok: boolean; errors: string[] };
        exportActiveJson: () => string;
        getActiveProfile: () => UiProfile | null;
        listProfiles: () => { id: string; name: string; version: string; gloved: boolean }[];
        clearProfile: () => void;
        open?: () => void;
      };
    };
    if (!win.__nsDesktopUiDir) {
      win.__nsDesktopUiDir = {
        importFromJson: (raw) => this.importFromJson(raw),
        exportActiveJson: () => this.exportActiveJson(),
        getActiveProfile: () => this.getActiveProfile(),
        listProfiles: () => this.listProfiles(),
        clearProfile: () => this.clearProfile(),
      };
    }
    if (win.__nsDesktopUiDir.open) {
      win.__nsDesktopUiDir.open();
      return;
    }
    if (this.uiDirLoaded) return;
    this.uiDirLoaded = true;
    const css = document.createElement('link');
    css.rel = 'stylesheet';
    css.href = '/api/catalog/ui-directory.css';
    document.head.appendChild(css);
    const js = document.createElement('script');
    js.src = '/api/catalog/ui-directory.js';
    js.onerror = () => {
      btn.hidden = true;
      this.setStatus('Community UIs require local server (:8092)', false);
    };
    document.head.appendChild(js);
  }

  private bindDeviceOrientation(): void {
    const win = window as unknown as { DeviceOrientationEvent?: unknown };
    if (!win.DeviceOrientationEvent) return;
    window.addEventListener('deviceorientation', (ev) => {
      if (!this.inclinometerVisible || this.activeProfile?.widgets.includes('inclinometer') !== true) return;
      const nativeAtt = getNativeBridge()?.getAttitude?.();
      if (nativeAtt) return;
      if (typeof ev.beta === 'number' && typeof ev.gamma === 'number') {
        this.pitchDeg = Math.max(-90, Math.min(90, ev.beta));
        this.rollDeg = Math.max(-90, Math.min(90, ev.gamma));
        this.attitudeSource = 'Device IMU';
        this.updateInclinometerDom();
      }
    });
  }

  private setStatus(msg: string, isError: boolean): void {
    this.statusEl.textContent = msg;
    this.statusEl.classList.toggle('uip-status-err', isError);
  }

  public listProfiles(): { id: string; name: string; version: string; gloved: boolean }[] {
    const items = [...BUILTIN_UI_PROFILES, ...this.customProfiles.values()];
    return items.map((p) => ({
      id: p.id,
      name: p.name,
      version: p.version,
      gloved: p.touch.glovedMode,
    }));
  }

  public getActiveProfile(): UiProfile | null {
    return this.activeProfile;
  }

  public clearProfile(): void {
    this.activeProfile = null;
    this.oledOverride = false;
    this.selectEl.value = 'default';
    clearUiProfileTokens();
    this.cb.onTrailPaletteChange(null);
    this.cb.onMvumFilterChange('all');
    this.cb.onConvoyToggle(false);
    this.hudEl.hidden = true;
    this.hudEl.innerHTML = '';
    this.cb.onProfileChange?.(null);
    this.setStatus('Declarative profile · offline only', false);
  }

  public setProfileById(idOrObj: string | unknown): { ok: boolean; errors: string[] } {
    if (idOrObj === 'default' || idOrObj === null) {
      this.clearProfile();
      return { ok: true, errors: [] };
    }
    let profile: UiProfile | undefined;
    if (typeof idOrObj === 'string') {
      profile = getBuiltinUiProfile(idOrObj) ?? this.customProfiles.get(idOrObj);
      if (!profile) {
        this.setStatus(`Unknown profile "${idOrObj}"`, true);
        return { ok: false, errors: [`unknown profile "${idOrObj}"`] };
      }
    } else {
      const res = validateUiProfile(idOrObj);
      if (!res.valid || !res.profile) {
        this.setStatus(res.errors[0] ?? 'Invalid UI profile', true);
        return { ok: false, errors: res.errors };
      }
      profile = res.profile;
      this.registerCustomOption(profile);
    }

    this.applyProfile(profile);
    return { ok: true, errors: [] };
  }

  private registerCustomOption(profile: UiProfile): void {
    if (!getBuiltinUiProfile(profile.id)) {
      this.customProfiles.set(profile.id, profile);
      if (!Array.from(this.selectEl.options).some((o) => o.value === profile.id)) {
        const opt = document.createElement('option');
        opt.value = profile.id;
        opt.textContent = `${profile.name} (Custom)`;
        this.selectEl.appendChild(opt);
      }
    }
  }

  private applyProfile(profile: UiProfile): void {
    this.activeProfile = profile;
    this.selectEl.value = profile.id;
    this.oledOverride = false;
    this.inclinometerVisible = readOffroadTiltHudEnabled();
    this.mvumFilter = profile.defaults?.mvumFilter ?? 'all';
    this.convoyVisible = Boolean(profile.defaults?.convoyPinsVisible);
    this.trailCardExpanded = Boolean(profile.defaults?.trailCardExpanded);

    // Never auto-switch the app into Night / Red-Light mode when selecting a UI profile.
    // Preserve the user's current theme (daylight unless user explicitly toggled Night Mode).
    const currentTheme = this.cb.getThemeMode();
    if (profile.display.defaultTheme === 'day' && currentTheme === 'day') {
      this.cb.setThemeMode('day');
    }
    this.cb.setBatterySaver(profile.display.batterySaver);
    if (profile.defaults?.landMode) {
      this.cb.setLandMode(profile.defaults.landMode);
    }
    if (profile.defaults?.castShadows !== undefined) {
      this.cb.setCastShadows(profile.defaults.castShadows);
    }
    this.cb.onTrailPaletteChange(profile.palettes?.trailDifficulty ?? null);
    this.cb.onMvumFilterChange(this.mvumFilter);
    this.cb.onConvoyToggle(this.convoyVisible);

    const nativeAtt = getNativeBridge()?.getAttitude?.();
    if (nativeAtt) {
      this.pitchDeg = nativeAtt.pitchDeg;
      this.rollDeg = nativeAtt.rollDeg;
      this.attitudeSource = nativeAtt.source ?? 'Native IMU';
    }

    this.syncTokenPolicy();
    this.cb.onProfileChange?.(profile);
    this.renderHud();
    this.setStatus(
      `${profile.name} v${profile.version} · ${profile.touch.glovedMode ? '56px gloved' : '44px handheld'}`,
      false,
    );
  }

  private syncTokenPolicy(): void {
    if (!this.activeProfile) return;
    const batterySaver = this.cb.getBatterySaver();
    const activeTheme = this.cb.getThemeMode();
    const forceOled =
      this.oledOverride ||
      (this.activeProfile.display.oledMode &&
        (activeTheme === 'red-light' || activeTheme === 'dim-night'));
    applyUiProfileTokens(this.activeProfile, { forceOled, batterySaver, activeTheme });
  }

  public syncExternalThemeChange(): void {
    if (!this.activeProfile) return;
    this.syncTokenPolicy();
    this.renderHud();
  }

  public syncLayersUiMode(mode?: LayersUiMode): void {
    this.layersUiMode = mode ?? readLayersUiMode();
    if (!this.activeProfile) return;
    this.renderHud();
  }

  public importFromJson(rawJson: string): { ok: boolean; errors: string[]; profileId?: string } {
    const res = importProfileJson(rawJson);
    if (!res.valid || !res.profile) {
      const msg = res.errors[0] ?? 'Malformed UI profile JSON';
      this.setStatus(`Import rejected: ${msg}`, true);
      return { ok: false, errors: res.errors };
    }
    this.registerCustomOption(res.profile);
    this.applyProfile(res.profile);
    return { ok: true, errors: [], profileId: res.profile.id };
  }

  public exportActiveJson(): string {
    const profile = this.activeProfile ?? BUILTIN_UI_PROFILES[0];
    return exportProfileJson(profile);
  }

  public setAttitude(pitchDeg: number, rollDeg: number, source = 'Manual'): void {
    this.pitchDeg = pitchDeg;
    this.rollDeg = rollDeg;
    this.attitudeSource = source;
    this.updateInclinometerDom();
  }

  private updateInclinometerDom(): void {
    const svgWrap = this.hudEl.querySelector('[data-testid="uip-incli-svg-wrap"]');
    const pitchEl = this.hudEl.querySelector('[data-testid="uip-incli-pitch"]');
    const rollEl = this.hudEl.querySelector('[data-testid="uip-incli-roll"]');
    const srcEl = this.hudEl.querySelector('[data-testid="uip-incli-source"]');
    if (svgWrap) svgWrap.innerHTML = renderInclinometerSvg(this.pitchDeg, this.rollDeg);
    if (pitchEl) pitchEl.textContent = `${this.pitchDeg >= 0 ? '+' : ''}${this.pitchDeg.toFixed(1)}°`;
    if (rollEl) rollEl.textContent = `${this.rollDeg >= 0 ? '+' : ''}${this.rollDeg.toFixed(1)}°`;
    if (srcEl) srcEl.textContent = this.attitudeSource;
  }

  public getHudState(): {
    profileId: string | null;
    glovedMode: boolean;
    oledMode: boolean;
    disableBlur: boolean;
    mvumFilter: MvumFilterId;
    convoyVisible: boolean;
    trailCardExpanded: boolean;
    pitchDeg: number;
    rollDeg: number;
    widgetCount: number;
  } {
    return {
      profileId: this.activeProfile?.id ?? null,
      glovedMode: document.body.dataset.glovedMode === 'true',
      oledMode: document.body.dataset.oledMode === 'true',
      disableBlur: document.body.dataset.disableBlur === 'true',
      mvumFilter: this.mvumFilter,
      convoyVisible: this.convoyVisible,
      trailCardExpanded: this.trailCardExpanded,
      pitchDeg: this.pitchDeg,
      rollDeg: this.rollDeg,
      widgetCount: this.activeProfile?.widgets.length ?? 0,
    };
  }

  private renderHud(): void {
    const p = this.activeProfile;
    if (!p) {
      this.hudEl.hidden = true;
      this.hudEl.innerHTML = '';
      return;
    }

    const parts: string[] = [];
    parts.push(
      `<div class="uip-head">` +
        `<h2 class="uip-title">${escapeHtml(p.name)}</h2>` +
        `<span class="uip-meta">v${escapeHtml(p.version)}</span>` +
        `</div>`,
    );

    const w = new Set(p.widgets);

    if (w.has('cache_pill')) {
      const nativeCache = getNativeBridge()?.getOfflineCacheInfo?.();
      const cache = nativeCache ?? this.cb.getCacheInfo();
      const packText = `${cache.packCount} ${cache.packCount === 1 ? 'pack' : 'packs'} offline`;
      parts.push(
        `<div class="uip-section">` +
          `<div class="uip-cache-pill" data-testid="uip-cache-pill">` +
          `<span class="uip-cache-dot" aria-hidden="true"></span>` +
          `<span>${escapeHtml(packText)}</span>` +
          `</div>` +
          `</div>`,
      );
    }

    if (w.has('inclinometer')) {
      if (this.inclinometerVisible) {
        const td = p.palettes?.trailDifficulty;
        const paletteHtml = td
          ? `<div class="uip-palette-row" data-testid="uip-difficulty-palette">` +
            `<span class="uip-swatch"><i style="background:${escapeHtml(td.easy)}"></i>Easy</span>` +
            `<span class="uip-swatch"><i style="background:${escapeHtml(td.moderate)}"></i>Mod</span>` +
            `<span class="uip-swatch"><i style="background:${escapeHtml(td.hard)}"></i>Hard</span>` +
            `<span class="uip-swatch"><i style="background:${escapeHtml(td.extreme)}"></i>Ext</span>` +
            `</div>`
          : '';
        parts.push(
          `<div class="uip-section" data-testid="uip-inclinometer">` +
            `<div class="uip-section-label"><span>Pitch / Roll Inclinometer</span>` +
            `<span class="uip-incli-head-actions">` +
            `<span class="uip-meta" data-testid="uip-incli-source">${escapeHtml(this.attitudeSource)}</span>` +
            `<button type="button" class="uip-incli-toggle-btn" data-testid="uip-incli-hide" aria-label="Hide pitch and roll gauge">Hide</button>` +
            `</span></div>` +
            `<div class="uip-incli-wrap">` +
            `<div data-testid="uip-incli-svg-wrap">${renderInclinometerSvg(this.pitchDeg, this.rollDeg)}</div>` +
            `<div class="uip-incli-readout">` +
            `<span>Pitch <strong data-testid="uip-incli-pitch">${this.pitchDeg >= 0 ? '+' : ''}${this.pitchDeg.toFixed(1)}°</strong></span>` +
            `<span>Roll <strong data-testid="uip-incli-roll">${this.rollDeg >= 0 ? '+' : ''}${this.rollDeg.toFixed(1)}°</strong></span>` +
            `</div></div>` +
            paletteHtml +
            `</div>`,
        );
      } else {
        parts.push(
          `<div class="uip-section" data-testid="uip-inclinometer-collapsed">` +
            `<button type="button" class="uip-btn uip-incli-show-pill" data-testid="uip-incli-show" aria-expanded="false">Show Pitch/Roll Gauge</button>` +
            `</div>`,
        );
      }
    }

    if (w.has('mvum_chips')) {
      const chips = MVUM_CHIPS.map(
        (c) =>
          `<button type="button" class="uip-chip${this.mvumFilter === c.id ? ' active' : ''}" ` +
          `data-mvum-filter="${c.id}" data-testid="uip-mvum-${c.id}" aria-pressed="${this.mvumFilter === c.id}">` +
          `${escapeHtml(c.label)}</button>`,
      ).join('');
      parts.push(
        `<div class="uip-section" data-testid="uip-mvum-chips">` +
          `<div class="uip-section-label"><span>MVUM Trail Filter</span><span class="uip-meta">${escapeHtml(this.mvumFilter)}</span></div>` +
          `<div class="uip-chip-grid">${chips}</div>` +
          `</div>`,
      );
    }

    if (w.has('hazard_legend')) {
      const sh = p.palettes?.slopeHazard ?? {
        low: '#34a853',
        moderate: '#f59e0b',
        elevated: '#f97316',
        high: '#ef4444',
        extreme: '#bc1830',
      };
      parts.push(
        `<div class="uip-section" data-testid="uip-hazard-legend">` +
          `<div class="uip-section-label"><span>Slope / Avalanche Hazard</span><span class="uip-meta">27–45°+</span></div>` +
          `<div class="uip-hazard-row">` +
          `<span class="uip-swatch"><i style="background:${escapeHtml(sh.low)}"></i>&lt;27°</span>` +
          `<span class="uip-swatch"><i style="background:${escapeHtml(sh.moderate)}"></i>27–30°</span>` +
          `<span class="uip-swatch"><i style="background:${escapeHtml(sh.elevated)}"></i>30–35°</span>` +
          `<span class="uip-swatch"><i style="background:${escapeHtml(sh.high)}"></i>35–45°</span>` +
          `<span class="uip-swatch"><i style="background:${escapeHtml(sh.extreme)}"></i>&gt;45°</span>` +
          `</div></div>`,
      );
    }

    if (w.has('marine_depth_card')) {
      const elev = this.cb.getActiveElevationLabel();
      const activeTheme = this.cb.getThemeMode();
      const isRedLight = activeTheme === 'red-light' || document.body.dataset.theme === 'red-light';
      const isAdvanced = this.layersUiMode === 'advanced';
      const curUnit = this.cb.getMarineDepthUnit?.() ?? 'ft';
      const ms = this.cb.getMarineShader?.();
      const curPreset = normalizeMarinePresetId(ms?.preset ?? (this.cb.getMarinePreset?.() ?? 'auto'));
      const fmtD = (m: number) =>
        curUnit === 'ft' ? `${Math.round(m * 3.28084)} ft` : `${Math.round(m)} m`;
      const modeLabel =
        activeTheme === 'day'
          ? 'Day Chart'
          : activeTheme === 'dim-night'
            ? 'Dim Night'
            : 'Night Watch';
      const gradCss = isRedLight
        ? RED_LIGHT_MARINE_GRADIENT
        : ms
          ? buildMarineLegendGradientCss(ms.palette, ms.customColors)
          : buildMarineLegendGradientCss('spectrum');
      const autoLabel = ms
        ? ms.autoMode
          ? `Auto · ${fmtD(ms.minDepthM)}–${fmtD(ms.maxDepthM)}`
          : ms.preset === 'custom'
            ? 'Custom'
            : 'Preset'
        : 'Chart Datum';
      const opt = (val: string, label: string, cur: string) =>
        `<option value="${val}"${cur === val ? ' selected' : ''}>${label}</option>`;
      const rng = (lbl: string, id: string, min: number, max: number, step: number, val: number, txt: string, wPx = 40) =>
        `<label style="display:flex;align-items:center;gap:6px"><span>${lbl}</span><input id="${id}" type="range" min="${min}" max="${max}" step="${step}" value="${val}" style="flex:1"/><strong id="${id}-val" style="min-width:${wPx}px;text-align:right;font-variant-numeric:tabular-nums">${txt}</strong></label>`;
      const clr = (lbl: string, id: string, val: string) =>
        `<label style="flex:1;font-size:10px;display:flex;flex-direction:column;gap:2px">${lbl}<input type="color" id="${id}" value="${escapeHtml(val)}" style="width:100%;height:26px;padding:1px;border-radius:6px"/></label>`;
      const uhd = this.cb.getMarineUhdStatus?.();
      const uhdVis = uhd?.hasUhd && uhd.insideBox;
      const uhdLabelClean = (uhd?.label || '').replace(/^S-102\s+/i, '');
      const uhdStyle = isRedLight
        ? `display:${uhdVis ? 'inline-block' : 'none'};color:#f87171;border:1px solid rgba(248,113,113,.45);border-radius:999px;padding:0 5px`
        : `display:${uhdVis ? 'inline-block' : 'none'};color:#22d3ee;border:1px solid rgba(34,211,238,.45);border-radius:999px;padding:0 5px`;
      parts.push(
        `<div class="uip-section" data-testid="uip-marine-depth-card">` +
          `<div class="uip-section-label"><span>Bathymetry &amp; Anchorage</span><span style="display:flex;gap:4px;align-items:center"><span id="uip-marine-uhd-badge" class="uip-meta" style="${uhdStyle}">${escapeHtml(uhdLabelClean)}</span><span id="uip-marine-auto-badge" class="uip-meta">${escapeHtml(autoLabel)}</span></span></div>` +
          `<div class="uip-stat-grid">` +
          `<span>Depth/Elev<strong>${escapeHtml(elev)}</strong></span>` +
          `<span>Ch 16<strong>156.8 MHz</strong></span>` +
          `<span>Mode<strong>${modeLabel}</strong></span>` +
          `</div>` +
          (this.cb.setMarinePreset
            ? `<label class="uip-meta" for="select-uip-marine-preset" style="margin-top:6px;display:block">Shaded Bathymetry</label>` +
              `<select id="select-uip-marine-preset" data-testid="select-uip-marine-preset" class="field-select" style="width:100%;margin-top:2px">` +
              opt('auto', 'Auto (Smart Depth)', curPreset) +
              opt('shallow_reef', 'Shallow Reef (0–60m)', curPreset) +
              opt('bay_channel', 'Bay &amp; Channel (0–25m)', curPreset) +
              opt('wreck_3d', 'Wreck 3D (12–55m)', curPreset) +
              opt('wreck_ledge', 'Wreck &amp; Ledge', curPreset) +
              opt('coastal_shelf', 'Coastal Shelf', curPreset) +
              opt('deep_dropoff', 'Deep Drop-Off', curPreset) +
              opt('soft_overlay', 'Soft Chart', curPreset) +
              opt('custom', 'Custom', curPreset) +
              `</select>`
            : '') +
          (ms
            ? `<div style="margin-top:6px">` +
              `<div id="uip-marine-legend-bar" style="height:10px;border-radius:999px;border:1px solid ${isRedLight ? 'rgba(248,113,113,.45)' : 'rgba(15,23,42,.2)'};background:${escapeHtml(gradCss)}"></div>` +
              `<div style="display:flex;justify-content:space-between;font-size:10px;opacity:.8;margin-top:2px;font-variant-numeric:tabular-nums">` +
              `<span id="uip-marine-legend-min">${fmtD(ms.minDepthM)}</span>` +
              `<span id="uip-marine-legend-mid">${fmtD((ms.minDepthM + ms.maxDepthM) / 2)}</span>` +
              `<span id="uip-marine-legend-max">${fmtD(ms.maxDepthM)}</span></div></div>`
            : '') +
          (this.cb.setMarineDepthUnit || this.cb.setMarineSoundingDensity
            ? `<div style="display:grid;grid-template-columns:${this.cb.setMarineDepthUnit && this.cb.setMarineSoundingDensity ? '1fr 1fr' : '1fr'};gap:6px;margin-top:6px">` +
              (this.cb.setMarineDepthUnit
                ? `<div><label class="uip-meta" for="select-uip-depth-units" style="display:block">Sounding Units</label>` +
                  `<select id="select-uip-depth-units" data-testid="select-uip-depth-units" class="field-select" style="width:100%;margin-top:2px">` +
                  opt('ft', 'Feet (ft)', curUnit) +
                  opt('m', 'Meters (m)', curUnit) +
                  `</select></div>`
                : '') +
              (this.cb.setMarineSoundingDensity
                ? (() => {
                    const curDensity = normalizeMarineSoundingDensity(this.cb.getMarineSoundingDensity?.());
                    return (
                      `<div><label class="uip-meta" for="select-uip-sounding-density" style="display:block">Soundings</label>` +
                      `<select id="select-uip-sounding-density" data-testid="select-uip-sounding-density" class="field-select" style="width:100%;margin-top:2px">` +
                      MARINE_SOUNDING_DENSITY_LEVELS.map((lvl) =>
                        opt(lvl, formatMarineSoundingDensityLabel(lvl), curDensity),
                      ).join('') +
                      `</select></div>`
                    );
                  })()
                : '') +
              `</div>`
            : '') +
          (ms
            ? `<button type="button" id="btn-uip-marine-ui-mode" data-testid="btn-uip-marine-ui-mode" class="uip-btn" style="width:100%;margin-top:6px;justify-content:space-between" aria-expanded="${isAdvanced}">` +
              `<span>${isAdvanced ? 'Hide Advanced Shading' : 'Advanced Shading…'}</span>` +
              `<span class="uip-meta">${isAdvanced ? 'Advanced' : 'Basic'}</span>` +
              `</button>` +
              `<div id="uip-marine-advanced-wrap" data-testid="uip-marine-advanced-wrap"${isAdvanced ? '' : ' hidden'}>` +
              `<label class="uip-meta" for="select-uip-marine-palette" style="margin-top:6px;display:block">Color Palette</label>` +
              `<select id="select-uip-marine-palette" data-testid="select-uip-marine-palette" class="field-select" style="width:100%;margin-top:2px">` +
              opt('spectrum', 'Bathymetric Spectrum', ms.palette) +
              opt('ocean', 'Ocean Blue-Teal', ms.palette) +
              opt('turquoise', 'Keys Coral-Aqua', ms.palette) +
              opt('copper_slope', 'Wreck / Ledge Copper', ms.palette) +
              opt('thermal', 'Thermal Sonar', ms.palette) +
              opt('gray_lidar', 'Monochrome Relief', ms.palette) +
              opt('custom', 'Custom Colors…', ms.palette) +
              `</select>` +
              (isRedLight
                ? `<div id="uip-marine-custom-row" class="uip-meta" style="display:${ms.palette === 'custom' ? 'block' : 'none'};margin-top:4px">Red-Light mode active (monochrome ramp)</div>`
                : `<div id="uip-marine-custom-row" style="display:${ms.palette === 'custom' ? 'flex' : 'none'};gap:6px;margin-top:5px">` +
                  clr('Shallow', 'uip-marine-c0', ms.customColors[0]) +
                  clr('Mid', 'uip-marine-c1', ms.customColors[1]) +
                  clr('Deep', 'uip-marine-c2', ms.customColors[2]) +
                  `</div>`) +
              `<details id="uip-marine-tuning"${this.marineTuningOpen ? ' open' : ''} style="margin-top:6px;border:1px solid ${isRedLight ? 'rgba(248,113,113,.35)' : 'rgba(15,23,42,.18)'};border-radius:8px;padding:5px 7px">` +
              `<summary style="cursor:pointer;font-size:11px;font-weight:600">Shader Tuning</summary>` +
              `<div style="display:flex;flex-direction:column;gap:4px;margin-top:6px;font-size:11px">` +
              rng('Min', 'uip-m-min', 0, 150, 1, Math.round(ms.minDepthM), fmtD(ms.minDepthM), 44) +
              rng('Max', 'uip-m-max', 10, 350, 1, Math.round(ms.maxDepthM), fmtD(ms.maxDepthM), 44) +
              rng('Shading', 'uip-m-ex', 1, 16, 0.5, ms.exaggeration, `${ms.exaggeration.toFixed(1)}×`) +
              rng('3D Seabed', 'uip-m-3d', 1, 10, 0.5, ms.terrain3dExag, `${ms.terrain3dExag.toFixed(1)}×`) +
              rng('Azim', 'uip-m-az', 0, 360, 5, Math.round(ms.sunAzimuthDeg), `${Math.round(ms.sunAzimuthDeg)}°`, 38) +
              rng('Sun El', 'uip-m-el', 5, 75, 1, Math.round(ms.sunElevationDeg), `${Math.round(ms.sunElevationDeg)}°`, 38) +
              rng('Opacity', 'uip-m-op', 25, 100, 1, Math.round(ms.opacity * 100), `${Math.round(ms.opacity * 100)}%`, 38) +
              `<label style="display:flex;justify-content:space-between;align-items:center"><span>Multi-Dir Fill</span><input id="uip-m-md" type="checkbox"${ms.multiDir ? ' checked' : ''}/></label>` +
              `<label style="display:flex;justify-content:space-between;align-items:center"><span>Ledge Highlight</span><input id="uip-m-sh" type="checkbox"${ms.slopeHighlight ? ' checked' : ''}/></label>` +
              rng('Gain', 'uip-m-ss', 0.2, 1.5, 0.05, ms.slopeStrength, ms.slopeStrength.toFixed(2), 38) +
              `<button type="button" id="uip-marine-reset-auto" class="uip-btn" style="width:100%;margin-top:4px;justify-content:center">Reset to Auto</button>` +
              `</div></details></div>`
            : '') +
          `</div>`,
      );
    }

    if (w.has('compass_wmm25')) {
      const wmm = document.getElementById('tel-wmm')?.textContent?.trim() || '+0.0°';
      const mgrs = document.getElementById('tel-mgrs')?.textContent?.trim() || '--';
      parts.push(
        `<div class="uip-section" data-testid="uip-compass-wmm25">` +
          `<div class="uip-section-label"><span>Compass &amp; WMM25</span><span class="uip-meta">${escapeHtml(wmm)}</span></div>` +
          `<div class="uip-meta">Grid ${escapeHtml(mgrs)} · True / Mag Declination</div>` +
          `</div>`,
      );
    }

    const actionButtons: string[] = [];
    if (w.has('vhf_ch16_shortcut')) {
      actionButtons.push(
        `<button type="button" class="uip-btn" data-testid="uip-vhf-ch16-btn">${SVG_ICON_RADIO}<span>VHF Ch 16</span></button>`,
      );
    }
    if (w.has('convoy_toggle')) {
      const pinLabel = p.id === 'helm-marine' ? 'Vessel Pins' : 'Convoy Pins';
      actionButtons.push(
        `<button type="button" class="uip-btn${this.convoyVisible ? ' active' : ''}" data-testid="uip-convoy-toggle" aria-pressed="${this.convoyVisible}">${SVG_ICON_PIN}<span>${pinLabel}</span></button>`,
      );
    }
    if (w.has('rf_los_shortcut')) {
      actionButtons.push(
        `<button type="button" class="uip-btn" data-testid="uip-rf-los-btn">${SVG_ICON_RADIO}<span>RF LOS</span></button>`,
      );
    }
    if (w.has('solar_shortcut')) {
      const active = this.cb.getCastShadows();
      actionButtons.push(
        `<button type="button" class="uip-btn${active ? ' active' : ''}" data-testid="uip-solar-shortcut" aria-pressed="${active}">${SVG_ICON_SUN}<span>Sun / Shadow</span></button>`,
      );
    }
    if (w.has('oled_red_light')) {
      const active = this.cb.getThemeMode() === 'red-light';
      actionButtons.push(
        `<button type="button" class="uip-btn${active ? ' active' : ''}" data-testid="uip-oled-red-btn" aria-pressed="${active}">${SVG_ICON_MOON}<span>Red OLED</span></button>`,
      );
    }
    if (w.has('oled_battery_saver')) {
      const active = this.oledOverride || this.cb.getThemeMode() === 'red-light';
      actionButtons.push(
        `<button type="button" class="uip-btn${active ? ' active' : ''}" data-testid="uip-oled-saver-btn" aria-pressed="${active}">${SVG_ICON_MOON}<span>OLED Saver</span></button>`,
      );
    }
    if (actionButtons.length > 0) {
      parts.push(`<div class="uip-section"><div class="uip-btn-row">${actionButtons.join('')}</div></div>`);
    }

    if (w.has('trail_card')) {
      const elev = this.cb.getActiveElevationLabel();
      const solar = this.cb.getSolarSummary();
      parts.push(
        `<div class="uip-trail-card" data-testid="uip-trail-card">` +
          `<button type="button" class="uip-trail-card-head" data-testid="uip-trail-card-toggle" aria-expanded="${this.trailCardExpanded}">` +
          `<span>Active Sector Summary</span>` +
          `<span class="uip-meta">${this.trailCardExpanded ? 'Collapse' : 'Expand'}</span>` +
          `</button>` +
          `<div class="uip-trail-card-body" data-testid="uip-trail-card-body"${this.trailCardExpanded ? '' : ' hidden'}>` +
          `<div class="uip-stat-grid">` +
          `<span>Elev<strong>${escapeHtml(elev)}</strong></span>` +
          `<span>Hazard<strong>27–45°+</strong></span>` +
          `<span>Mode<strong>${this.cb.getBatterySaver() ? 'Saver' : 'Full'}</strong></span>` +
          `</div>` +
          `<div class="uip-meta">${escapeHtml(solar)}</div>` +
          `</div></div>`,
      );
    }

    this.hudEl.innerHTML = parts.join('');
    this.hudEl.hidden = false;

    this.hudEl.querySelector('[data-testid="uip-incli-hide"]')?.addEventListener('click', () => {
      this.inclinometerVisible = false;
      writeOffroadTiltHudEnabled(false);
      getNativeBridge()?.triggerHaptic?.('light');
      this.renderHud();
    });

    this.hudEl.querySelector('[data-testid="uip-incli-show"]')?.addEventListener('click', () => {
      this.inclinometerVisible = true;
      writeOffroadTiltHudEnabled(true);
      getNativeBridge()?.triggerHaptic?.('light');
      this.renderHud();
    });

    this.hudEl.querySelectorAll<HTMLButtonElement>('[data-mvum-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const fid = btn.dataset.mvumFilter as MvumFilterId;
        this.mvumFilter = fid;
        getNativeBridge()?.triggerHaptic?.('light');
        this.cb.onMvumFilterChange(fid);
        this.renderHud();
      });
    });

    this.hudEl.querySelector('[data-testid="uip-convoy-toggle"]')?.addEventListener('click', () => {
      this.convoyVisible = !this.convoyVisible;
      getNativeBridge()?.triggerHaptic?.('light');
      this.cb.onConvoyToggle(this.convoyVisible);
      this.renderHud();
    });

    this.hudEl.querySelector('[data-testid="uip-rf-los-btn"]')?.addEventListener('click', () => {
      getNativeBridge()?.triggerHaptic?.('medium');
      this.cb.openLosDrawer();
    });

    this.hudEl.querySelector('[data-testid="uip-vhf-ch16-btn"]')?.addEventListener('click', () => {
      getNativeBridge()?.triggerHaptic?.('medium');
      this.cb.openLosDrawer();
    });

    this.hudEl.querySelector('[data-testid="uip-oled-red-btn"]')?.addEventListener('click', () => {
      const next: UiProfileTheme = this.cb.getThemeMode() === 'red-light' ? 'day' : 'red-light';
      this.oledOverride = next === 'red-light';
      this.cb.setThemeMode(next);
      this.syncTokenPolicy();
      this.renderHud();
    });

    this.hudEl.querySelector('[data-testid="uip-oled-saver-btn"]')?.addEventListener('click', () => {
      this.oledOverride = !this.oledOverride;
      this.cb.setBatterySaver(this.oledOverride ? true : Boolean(p.display.batterySaver));
      this.cb.setThemeMode(this.oledOverride ? 'red-light' : p.display.defaultTheme);
      this.syncTokenPolicy();
      this.renderHud();
    });

    this.hudEl.querySelector('[data-testid="uip-solar-shortcut"]')?.addEventListener('click', () => {
      const next = !this.cb.getCastShadows();
      this.cb.setCastShadows(next);
      this.cb.focusSolarScrubber();
      this.renderHud();
    });

    this.hudEl.querySelector('[data-testid="uip-trail-card-toggle"]')?.addEventListener('click', () => {
      this.trailCardExpanded = !this.trailCardExpanded;
      this.renderHud();
    });

    this.hudEl.querySelector('#select-uip-marine-preset')?.addEventListener('change', (ev) => {
      const val = (ev.currentTarget as HTMLSelectElement).value as MarineReliefPresetId;
      this.cb.setMarinePreset?.(val);
      this.syncMarineReadout();
    });

    this.hudEl.querySelector('#select-uip-depth-units')?.addEventListener('change', (ev) => {
      const val = (ev.currentTarget as HTMLSelectElement).value === 'm' ? 'm' : 'ft';
      this.cb.setMarineDepthUnit?.(val);
      this.syncMarineReadout();
    });

    this.hudEl.querySelector('#select-uip-sounding-density')?.addEventListener('change', (ev) => {
      const val = normalizeMarineSoundingDensity((ev.currentTarget as HTMLSelectElement).value);
      this.cb.setMarineSoundingDensity?.(val);
      this.syncMarineReadout();
    });

    this.hudEl.querySelector('#btn-uip-marine-ui-mode')?.addEventListener('click', () => {
      const next: LayersUiMode = this.layersUiMode === 'advanced' ? 'basic' : 'advanced';
      this.layersUiMode = next;
      writeLayersUiMode(next);
      this.cb.onLayersUiModeChange?.(next);
      this.renderHud();
    });

    const detailsEl = this.hudEl.querySelector('#uip-marine-tuning') as HTMLDetailsElement | null;
    detailsEl?.addEventListener('toggle', () => {
      this.marineTuningOpen = Boolean(detailsEl.open);
    });

    const pushMarine = (patch: Partial<MarineShaderConfig>, immediate = false) => {
      const apply = () => {
        this.cb.setMarineShader?.(patch);
        this.syncMarineReadout();
      };
      if (immediate) {
        if (this.marineSliderTimer) clearTimeout(this.marineSliderTimer);
        this.marineSliderTimer = null;
        apply();
      } else {
        if (this.marineSliderTimer) clearTimeout(this.marineSliderTimer);
        this.marineSliderTimer = setTimeout(apply, 90);
      }
    };

    this.hudEl.querySelector('#select-uip-marine-palette')?.addEventListener('change', (ev) => {
      const pal = (ev.currentTarget as HTMLSelectElement).value as MarineReliefPaletteId;
      pushMarine({ palette: pal, preset: 'custom', autoMode: false }, true);
    });
    const bindColor = (sel: string, idx: 0 | 1 | 2) => {
      this.hudEl.querySelector(sel)?.addEventListener('input', (ev) => {
        const cur = this.cb.getMarineShader?.();
        if (!cur) return;
        const next: [string, string, string] = [...cur.customColors] as [string, string, string];
        next[idx] = (ev.currentTarget as HTMLInputElement).value;
        pushMarine({ palette: 'custom', customColors: next, preset: 'custom', autoMode: false }, true);
      });
    };
    bindColor('#uip-marine-c0', 0);
    bindColor('#uip-marine-c1', 1);
    bindColor('#uip-marine-c2', 2);

    this.hudEl.querySelector('#uip-m-min')?.addEventListener('input', (ev) => {
      const v = Number((ev.currentTarget as HTMLInputElement).value) || 0;
      const maxEl = this.hudEl.querySelector('#uip-m-max') as HTMLInputElement | null;
      const maxV = Math.max(v + 5, Number(maxEl?.value ?? 60));
      if (maxEl) maxEl.value = String(maxV);
      pushMarine({ minDepthM: v, maxDepthM: maxV, preset: 'custom', autoMode: false });
    });
    this.hudEl.querySelector('#uip-m-max')?.addEventListener('input', (ev) => {
      const v = Number((ev.currentTarget as HTMLInputElement).value) || 60;
      const minEl = this.hudEl.querySelector('#uip-m-min') as HTMLInputElement | null;
      const minV = Math.max(0, Math.min(v - 5, Number(minEl?.value ?? 0)));
      if (minEl) minEl.value = String(minV);
      pushMarine({ minDepthM: minV, maxDepthM: v, preset: 'custom', autoMode: false });
    });
    this.hudEl.querySelector('#uip-m-ex')?.addEventListener('input', (ev) => {
      pushMarine({ exaggeration: Number((ev.currentTarget as HTMLInputElement).value) || 9, preset: 'custom', autoMode: false });
    });
    this.hudEl.querySelector('#uip-m-3d')?.addEventListener('input', (ev) => {
      pushMarine({ terrain3dExag: Number((ev.currentTarget as HTMLInputElement).value) || 4 });
    });
    this.hudEl.querySelector('#uip-m-az')?.addEventListener('input', (ev) => {
      pushMarine({ sunAzimuthDeg: Number((ev.currentTarget as HTMLInputElement).value) || 325, preset: 'custom', autoMode: false });
    });
    this.hudEl.querySelector('#uip-m-el')?.addEventListener('input', (ev) => {
      pushMarine({ sunElevationDeg: Number((ev.currentTarget as HTMLInputElement).value) || 22, preset: 'custom', autoMode: false });
    });
    this.hudEl.querySelector('#uip-m-op')?.addEventListener('input', (ev) => {
      pushMarine({ opacity: (Number((ev.currentTarget as HTMLInputElement).value) || 92) / 100 });
    });
    this.hudEl.querySelector('#uip-m-md')?.addEventListener('change', (ev) => {
      pushMarine({ multiDir: (ev.currentTarget as HTMLInputElement).checked, preset: 'custom', autoMode: false }, true);
    });
    this.hudEl.querySelector('#uip-m-sh')?.addEventListener('change', (ev) => {
      pushMarine({ slopeHighlight: (ev.currentTarget as HTMLInputElement).checked, preset: 'custom', autoMode: false }, true);
    });
    this.hudEl.querySelector('#uip-m-ss')?.addEventListener('input', (ev) => {
      pushMarine({ slopeStrength: Number((ev.currentTarget as HTMLInputElement).value) || 0.85, preset: 'custom', autoMode: false });
    });
    this.hudEl.querySelector('#uip-marine-reset-auto')?.addEventListener('click', () => {
      this.cb.resetMarineShaderAuto?.();
      this.syncMarineReadout();
    });
  }

  public syncMarineReadout(): void {
    const ms = this.cb.getMarineShader?.();
    if (!ms) return;
    const unit = this.cb.getMarineDepthUnit?.() ?? 'ft';
    const fmtD = (m: number) =>
      unit === 'ft' ? `${Math.round(m * 3.28084)} ft` : `${Math.round(m)} m`;
    const badge = this.hudEl.querySelector('#uip-marine-auto-badge');
    if (badge) {
      badge.textContent = ms.autoMode
        ? `Auto · ${fmtD(ms.minDepthM)}–${fmtD(ms.maxDepthM)}`
        : ms.preset === 'custom'
          ? 'Custom'
          : 'Preset';
    }
    const uhdBadge = this.hudEl.querySelector('#uip-marine-uhd-badge') as HTMLElement | null;
    if (uhdBadge) {
      const uhd = this.cb.getMarineUhdStatus?.();
      const show = Boolean(uhd?.hasUhd && uhd.insideBox);
      uhdBadge.style.display = show ? 'inline-block' : 'none';
      if (show && uhd) uhdBadge.textContent = uhd.label.replace(/^S-102\s+/i, '');
    }
    const isRedLight = this.cb.getThemeMode() === 'red-light' || document.body.dataset.theme === 'red-light';
    const selPreset = this.hudEl.querySelector('#select-uip-marine-preset') as HTMLSelectElement | null;
    const normPreset = normalizeMarinePresetId(ms.preset);
    if (selPreset && selPreset.value !== normPreset) selPreset.value = normPreset;
    const selDensity = this.hudEl.querySelector('#select-uip-sounding-density') as HTMLSelectElement | null;
    const normDensity = normalizeMarineSoundingDensity(this.cb.getMarineSoundingDensity?.());
    if (selDensity && selDensity.value !== normDensity) selDensity.value = normDensity;
    const selPal = this.hudEl.querySelector('#select-uip-marine-palette') as HTMLSelectElement | null;
    if (selPal && selPal.value !== ms.palette) selPal.value = ms.palette;
    const customRow = this.hudEl.querySelector('#uip-marine-custom-row') as HTMLElement | null;
    if (customRow) {
      customRow.style.display = ms.palette === 'custom' ? (isRedLight ? 'block' : 'flex') : 'none';
    }
    const bar = this.hudEl.querySelector('#uip-marine-legend-bar') as HTMLElement | null;
    if (bar) {
      bar.style.background = isRedLight
        ? RED_LIGHT_MARINE_GRADIENT
        : buildMarineLegendGradientCss(ms.palette, ms.customColors);
    }
    const lMin = this.hudEl.querySelector('#uip-marine-legend-min');
    const lMid = this.hudEl.querySelector('#uip-marine-legend-mid');
    const lMax = this.hudEl.querySelector('#uip-marine-legend-max');
    if (lMin) lMin.textContent = fmtD(ms.minDepthM);
    if (lMid) lMid.textContent = fmtD((ms.minDepthM + ms.maxDepthM) / 2);
    if (lMax) lMax.textContent = fmtD(ms.maxDepthM);
    const setText = (sel: string, txt: string) => {
      const el = this.hudEl.querySelector(sel);
      if (el) el.textContent = txt;
    };
    const setVal = (sel: string, v: string) => {
      const el = this.hudEl.querySelector(sel) as HTMLInputElement | null;
      if (el && el.value !== v) el.value = v;
    };
    setVal('#uip-m-min', String(Math.round(ms.minDepthM)));
    setText('#uip-m-min-val', fmtD(ms.minDepthM));
    setVal('#uip-m-max', String(Math.round(ms.maxDepthM)));
    setText('#uip-m-max-val', fmtD(ms.maxDepthM));
    setVal('#uip-m-ex', String(ms.exaggeration));
    setText('#uip-m-ex-val', `${ms.exaggeration.toFixed(1)}×`);
    setVal('#uip-m-3d', String(ms.terrain3dExag));
    setText('#uip-m-3d-val', `${ms.terrain3dExag.toFixed(1)}×`);
    setVal('#uip-m-az', String(Math.round(ms.sunAzimuthDeg)));
    setText('#uip-m-az-val', `${Math.round(ms.sunAzimuthDeg)}°`);
    setVal('#uip-m-el', String(Math.round(ms.sunElevationDeg)));
    setText('#uip-m-el-val', `${Math.round(ms.sunElevationDeg)}°`);
    setVal('#uip-m-op', String(Math.round(ms.opacity * 100)));
    setText('#uip-m-op-val', `${Math.round(ms.opacity * 100)}%`);
    const md = this.hudEl.querySelector('#uip-m-md') as HTMLInputElement | null;
    if (md) md.checked = ms.multiDir;
    const sh = this.hudEl.querySelector('#uip-m-sh') as HTMLInputElement | null;
    if (sh) sh.checked = ms.slopeHighlight;
    setVal('#uip-m-ss', String(ms.slopeStrength));
    setText('#uip-m-ss-val', ms.slopeStrength.toFixed(2));
  }
}
