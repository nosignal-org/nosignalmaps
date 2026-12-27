export const PACE_ROLES = ['primary', 'alternate', 'contingency', 'emergency'] as const;
export type PaceRole = (typeof PACE_ROLES)[number];

export interface BullseyeRingPreset {
  radius_mi: number;
  min_zoom: number;
  max_zoom: number;
  layers: string[];
  imagery_min_zoom?: number;
  imagery_max_zoom?: number;
  label: string;
  enabled: boolean;
}

export interface BullseyePin {
  role: PaceRole;
  name: string;
  lon: number;
  lat: number;
}

export interface BullseyeEstimateLocation {
  name: string;
  role: PaceRole;
  lon: number;
  lat: number;
  rings: Array<{
    radius_mi: number;
    min_zoom: number;
    max_zoom: number;
    layers: string[];
    imagery_min_zoom?: number;
    imagery_max_zoom?: number;
  }>;
}

export interface BullseyeEstimatePayload {
  locations: BullseyeEstimateLocation[];
  uhd_topup: boolean;
}

export interface BullseyeLocalBudget {
  pinCount: number;
  estimatedTiles: number;
  estimatedMb: number;
  activeRingsMi: number[];
}

export const DEFAULT_BULLSEYE_RING_PRESETS: readonly BullseyeRingPreset[] = [
  {
    radius_mi: 1,
    min_zoom: 15,
    max_zoom: 16,
    imagery_min_zoom: 18,
    imagery_max_zoom: 19,
    layers: ['terrain-lidar', 'imagery'],
    label: '1 mi Core (30 cm + 1 m LiDAR)',
    enabled: true,
  },
  {
    radius_mi: 5,
    min_zoom: 14,
    max_zoom: 15,
    imagery_min_zoom: 17,
    imagery_max_zoom: 17,
    layers: ['terrain-lidar', 'imagery'],
    label: '5 mi Inner (60 cm + 1 m LiDAR)',
    enabled: true,
  },
  {
    radius_mi: 25,
    min_zoom: 12,
    max_zoom: 13,
    layers: ['terrain-base', 'trails', 'hydrography'],
    label: '25 mi Ops (10 m + Trails/Hydro)',
    enabled: true,
  },
  {
    radius_mi: 100,
    min_zoom: 8,
    max_zoom: 11,
    layers: ['terrain-base', 'streetzim'],
    label: '100 mi Region (30 m + StreetZIM)',
    enabled: true,
  },
];

const ROLE_INDEX: Record<PaceRole, number> = {
  primary: 0,
  alternate: 1,
  contingency: 2,
  emergency: 3,
};

const RING_BIT_BY_MI: Record<number, number> = {
  1: 1 << 0,
  5: 1 << 1,
  25: 1 << 2,
  100: 1 << 3,
};
const RING_BIT_UHD19 = 1 << 4;

const ROLE_LABELS: Record<PaceRole, string> = {
  primary: 'P · Primary',
  alternate: 'A · Alternate',
  contingency: 'C · Contingency',
  emergency: 'E · Emergency',
};

const MILE_TO_METERS = 1609.344;
const EARTH_R = 6_371_007.181;

function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

export function circleRing(lon: number, lat: number, radiusMi: number, segments = 48): Array<[number, number]> {
  const latR = (lat * Math.PI) / 180;
  const lonR = (lon * Math.PI) / 180;
  const ang = (radiusMi * MILE_TO_METERS) / EARTH_R;
  const sinLat = Math.sin(latR);
  const cosLat = Math.cos(latR);
  const sinAng = Math.sin(ang);
  const cosAng = Math.cos(ang);

  const pts: Array<[number, number]> = [];
  for (let i = 0; i <= segments; i++) {
    const brg = (2 * Math.PI * i) / segments;
    const pLat = Math.asin(sinLat * cosAng + cosLat * sinAng * Math.cos(brg));
    const pLon =
      lonR +
      Math.atan2(
        Math.sin(brg) * sinAng * cosLat,
        cosAng - sinLat * Math.sin(pLat),
      );
    pts.push([Number(((pLon * 180) / Math.PI).toFixed(5)), Number(((pLat * 180) / Math.PI).toFixed(5))]);
  }
  return pts;
}

export interface BullseyeCallbacks {
  onChange?: (state: {
    enabled: boolean;
    pins: BullseyePin[];
    uhdTopup: boolean;
    budget: BullseyeLocalBudget;
  }) => void;
  onRequestMapDrop?: (role: PaceRole) => void;
}

export class BullseyeController {
  private enabled = false;
  private uhdTopup = false;
  private pins: BullseyePin[] = [];
  private rings: BullseyeRingPreset[] = DEFAULT_BULLSEYE_RING_PRESETS.map((r) => ({
    ...r,
    layers: [...r.layers],
  }));
  private container: HTMLElement | null = null;
  private callbacks: BullseyeCallbacks = {};

  public isEnabled(): boolean {
    return this.enabled;
  }

  public setEnabled(enabled: boolean): void {
    this.enabled = Boolean(enabled);
    this.notifyAndRender();
  }

  public isUhdTopup(): boolean {
    return this.uhdTopup;
  }

  public setUhdTopup(enabled: boolean): void {
    this.uhdTopup = Boolean(enabled);
    this.notifyAndRender();
  }

  public getPins(): BullseyePin[] {
    return this.pins.map((p) => ({ ...p }));
  }

  public getRings(): BullseyeRingPreset[] {
    return this.rings.map((r) => ({ ...r, layers: [...r.layers] }));
  }

  public getCompactPacePins(): Array<[number, number, number, number]> {
    let bitmask = 0;
    for (const r of this.rings) {
      if (r.enabled && RING_BIT_BY_MI[r.radius_mi] !== undefined) {
        bitmask |= RING_BIT_BY_MI[r.radius_mi];
      }
    }
    if (this.uhdTopup) {
      bitmask |= RING_BIT_UHD19;
    }
    return this.pins.map((p) => [
      ROLE_INDEX[p.role],
      Number(p.lat.toFixed(5)),
      Number(p.lon.toFixed(5)),
      bitmask,
    ]);
  }

  public getUnionBounds(): [number, number, number, number] | null {
    if (this.pins.length === 0) return null;
    const active = this.rings.filter((r) => r.enabled);
    const maxRadiusMi = active.reduce((acc, r) => Math.max(acc, r.radius_mi), 0);
    let minLon = Infinity;
    let minLat = Infinity;
    let maxLon = -Infinity;
    let maxLat = -Infinity;

    for (const p of this.pins) {
      if (maxRadiusMi > 0) {
        const ring = circleRing(p.lon, p.lat, maxRadiusMi, 32);
        for (const [lon, lat] of ring) {
          if (lon < minLon) minLon = lon;
          if (lat < minLat) minLat = lat;
          if (lon > maxLon) maxLon = lon;
          if (lat > maxLat) maxLat = lat;
        }
      } else {
        if (p.lon < minLon) minLon = p.lon;
        if (p.lat < minLat) minLat = p.lat;
        if (p.lon > maxLon) maxLon = p.lon;
        if (p.lat > maxLat) maxLat = p.lat;
      }
    }

    if (!Number.isFinite(minLon) || !Number.isFinite(minLat) || !Number.isFinite(maxLon) || !Number.isFinite(maxLat)) {
      return null;
    }
    return [
      Number(Math.max(-180, minLon).toFixed(5)),
      Number(Math.max(-90, minLat).toFixed(5)),
      Number(Math.min(180, maxLon).toFixed(5)),
      Number(Math.min(90, maxLat).toFixed(5)),
    ];
  }

  public setRingEnabled(radiusMi: number, enabled: boolean): void {
    const target = this.rings.find((r) => r.radius_mi === radiusMi);
    if (!target) return;
    target.enabled = enabled;
    if (!this.rings.some((r) => r.enabled)) {
      target.enabled = true;
    }
    this.notifyAndRender();
  }

  public getNextAvailableRole(): PaceRole | null {
    const used = new Set(this.pins.map((p) => p.role));
    return PACE_ROLES.find((r) => !used.has(r)) ?? null;
  }

  public addPin(lon: number, lat: number, role?: PaceRole, name?: string): BullseyePin | null {
    if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
    const assignedRole = role ?? this.getNextAvailableRole();
    if (!assignedRole) return null;
    const cleanName = name?.trim() || ROLE_LABELS[assignedRole].split('·')[1].trim();
    const idx = this.pins.findIndex((p) => p.role === assignedRole);
    const pin: BullseyePin = { role: assignedRole, name: cleanName, lon, lat };
    if (idx >= 0) {
      this.pins[idx] = pin;
    } else if (this.pins.length < 4) {
      this.pins.push(pin);
    } else {
      return null;
    }
    this.notifyAndRender();
    return pin;
  }

  public removePin(role: PaceRole): void {
    this.pins = this.pins.filter((p) => p.role !== role);
    this.notifyAndRender();
  }

  public clearPins(): void {
    this.pins = [];
    this.notifyAndRender();
  }

  public estimateLocalBudget(): BullseyeLocalBudget {
    const active = this.rings.filter((r) => r.enabled);
    const pinCount = this.pins.length;
    if (pinCount === 0) {
      return { pinCount: 0, estimatedTiles: 0, estimatedMb: 0, activeRingsMi: active.map((r) => r.radius_mi) };
    }
    // Lightweight analytical ring-tile approximation (per pin, discounted for multi-pin overlap)
    const overlapFactor = pinCount === 1 ? 1 : 1 + (pinCount - 1) * 0.78;
    let baseTilesPerPin = 0;
    let kbPerPin = 0;
    for (const r of active) {
      const areaKm2 = Math.PI * (r.radius_mi * 1.609344) ** 2;
      for (let z = r.min_zoom; z <= r.max_zoom; z++) {
        const tileWidthKm = 40075 / (1 << z) * 0.79;
        const est = Math.max(1, Math.ceil(areaKm2 / (tileWidthKm * tileWidthKm)) + 2);
        baseTilesPerPin += est;
        kbPerPin += est * 22;
      }
      if (this.uhdTopup && r.imagery_min_zoom !== undefined && r.imagery_max_zoom !== undefined) {
        for (let z = r.imagery_min_zoom; z <= r.imagery_max_zoom; z++) {
          const tileWidthKm = 40075 / (1 << z) * 0.79;
          const est = Math.max(1, Math.ceil(areaKm2 / (tileWidthKm * tileWidthKm)));
          baseTilesPerPin += est;
          kbPerPin += est * 28;
        }
      }
    }
    const estimatedTiles = Math.round(baseTilesPerPin * overlapFactor);
    const estimatedMb = Number(((kbPerPin * overlapFactor) / 1024).toFixed(1));
    return {
      pinCount,
      estimatedTiles,
      estimatedMb,
      activeRingsMi: active.map((r) => r.radius_mi),
    };
  }

  public buildRequestPayload<T extends Record<string, unknown>>(
    basePayload?: T,
  ): (T & BullseyeEstimatePayload) | BullseyeEstimatePayload {
    const activeRings = this.rings
      .filter((r) => r.enabled)
      .map((r) => ({
        radius_mi: r.radius_mi,
        min_zoom: r.min_zoom,
        max_zoom: r.max_zoom,
        layers: [...r.layers],
        ...(this.uhdTopup && r.imagery_min_zoom !== undefined && r.imagery_max_zoom !== undefined
          ? { imagery_min_zoom: r.imagery_min_zoom, imagery_max_zoom: r.imagery_max_zoom }
          : {}),
      }));

    const locations: BullseyeEstimateLocation[] = this.pins.map((p) => ({
      name: p.name,
      role: p.role,
      lon: p.lon,
      lat: p.lat,
      rings: activeRings,
    }));

    return {
      ...(basePayload ?? ({} as T)),
      locations,
      uhd_topup: this.uhdTopup,
    };
  }

  public buildOverlayGeoJson(): GeoJSON.FeatureCollection {
    if (!this.enabled || this.pins.length === 0) {
      return { type: 'FeatureCollection', features: [] };
    }
    const features: GeoJSON.Feature[] = [];
    const activeRings = this.rings.filter((r) => r.enabled);
    for (const pin of this.pins) {
      for (const ring of activeRings) {
        features.push({
          type: 'Feature',
          properties: {
            kind: 'bullseye-ring',
            role: pin.role,
            radiusMi: ring.radius_mi,
          },
          geometry: {
            type: 'Polygon',
            coordinates: [circleRing(pin.lon, pin.lat, ring.radius_mi)],
          },
        });
      }
      features.push({
        type: 'Feature',
        properties: {
          kind: 'bullseye-pin',
          role: pin.role,
          name: pin.name,
        },
        geometry: {
          type: 'Point',
          coordinates: [pin.lon, pin.lat],
        },
      });
    }
    return { type: 'FeatureCollection', features };
  }

  public mount(container: HTMLElement, callbacks: BullseyeCallbacks = {}): void {
    this.container = container;
    this.callbacks = callbacks;
    this.render();
  }

  private notifyAndRender(): void {
    this.render();
    this.callbacks.onChange?.({
      enabled: this.enabled,
      pins: this.getPins(),
      uhdTopup: this.uhdTopup,
      budget: this.estimateLocalBudget(),
    });
  }

  private render(): void {
    if (!this.container) return;
    const budget = this.estimateLocalBudget();
    const nextRole = this.getNextAvailableRole();

    const pinsHtml = this.pins
      .map(
        (p) =>
          `<div class="bullseye-pin-row" data-role="${p.role}">` +
          `<span class="bullseye-role-badge">${escapeHtml(ROLE_LABELS[p.role])}</span>` +
          `<span class="bullseye-coords">${p.lat.toFixed(4)}, ${p.lon.toFixed(4)}</span>` +
          `<button type="button" class="bullseye-rm-btn" data-remove-role="${p.role}" title="Remove pin">&times;</button>` +
          `</div>`,
      )
      .join('');

    const ringsHtml = this.rings
      .map(
        (r) =>
          `<label class="bullseye-ring-chk">` +
          `<input type="checkbox" data-ring-mi="${r.radius_mi}" ${r.enabled ? 'checked' : ''} />` +
          `<span>${escapeHtml(r.label)}</span>` +
          `</label>`,
      )
      .join('');

    this.container.innerHTML =
      `<div class="bullseye-panel">` +
      `<label class="bullseye-toggle-row">` +
      `<input type="checkbox" id="chk-bullseye-mode" ${this.enabled ? 'checked' : ''} />` +
      `<span>PACE Concentric Bullseye (1–4 pins)</span>` +
      `</label>` +
      `<div class="bullseye-body" ${this.enabled ? '' : 'hidden'}>` +
      `<div class="bullseye-actions">` +
      `<button type="button" id="btn-bullseye-add-pin" ${nextRole ? '' : 'disabled'}>` +
      `${nextRole ? `Drop ${ROLE_LABELS[nextRole]}` : 'Max 4 PACE Pins'}</button>` +
      `<button type="button" id="btn-bullseye-clear" ${this.pins.length ? '' : 'disabled'}>Clear</button>` +
      `</div>` +
      `<div class="bullseye-pins">${pinsHtml || '<div class="bullseye-empty">Drop 1–4 PACE pins on map</div>'}</div>` +
      `<div class="bullseye-rings">${ringsHtml}</div>` +
      `<label class="bullseye-uhd-row">` +
      `<input type="checkbox" id="chk-bullseye-uhd" ${this.uhdTopup ? 'checked' : ''} />` +
      `<span>UHD NAIP 30–60 cm top-up (1–5 mi cores)</span>` +
      `</label>` +
      `<div class="bullseye-budget" id="bullseye-budget-readout">` +
      `${budget.pinCount} pin(s) · ~${budget.estimatedTiles.toLocaleString()} tiles · ~${budget.estimatedMb} MB` +
      `</div>` +
      `</div></div>`;

    const modeChk = this.container.querySelector<HTMLInputElement>('#chk-bullseye-mode');
    modeChk?.addEventListener('change', () => this.setEnabled(modeChk.checked));

    const uhdChk = this.container.querySelector<HTMLInputElement>('#chk-bullseye-uhd');
    uhdChk?.addEventListener('change', () => this.setUhdTopup(uhdChk.checked));

    const addBtn = this.container.querySelector<HTMLButtonElement>('#btn-bullseye-add-pin');
    addBtn?.addEventListener('click', () => {
      const r = this.getNextAvailableRole();
      if (r) this.callbacks.onRequestMapDrop?.(r);
    });

    const clearBtn = this.container.querySelector<HTMLButtonElement>('#btn-bullseye-clear');
    clearBtn?.addEventListener('click', () => this.clearPins());

    this.container.querySelectorAll<HTMLButtonElement>('[data-remove-role]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const role = btn.dataset.removeRole as PaceRole | undefined;
        if (role && PACE_ROLES.includes(role)) this.removePin(role);
      });
    });

    this.container.querySelectorAll<HTMLInputElement>('[data-ring-mi]').forEach((chk) => {
      chk.addEventListener('change', () => {
        const mi = Number(chk.dataset.ringMi);
        if (Number.isFinite(mi)) this.setRingEnabled(mi, chk.checked);
      });
    });
  }
}
