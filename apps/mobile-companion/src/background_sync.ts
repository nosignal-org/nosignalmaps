import { lanFetch, NoSignalNativeBridge } from './native_bridge';
import {
  fetchAndVerifyRemoteCatalog,
  type RemoteCatalogFetchResult,
  type RemoteCatalogVerifyOptions,
} from './origin_catalog';

export interface MeshScheduleWindow {
  id: string;
  label: string;
  mode: 'allowed' | 'throttled' | 'paused';
  start_hhmm: string;
  end_hhmm: string;
  days: string[];
  upload_kib_s: number;
  download_kib_s: number;
  require_unmetered_ac: boolean;
}

export interface MeshSchedulesConfig {
  enabled: boolean;
  timezone: string;
  windows: MeshScheduleWindow[];
}

export interface MeshConfigSnapshot {
  schedules?: MeshSchedulesConfig;
  policy?: {
    relay_mode: string;
    network_mode: string;
    lan_mdns_exempt: boolean;
    bwprobe_enabled: boolean;
  };
}

const WEEKDAY_ABBR = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'] as const;

function parseHhmmMinutes(hhmm: string): number {
  const [h, m] = hhmm.split(':').map(Number);
  return (h || 0) * 60 + (m || 0);
}

/**
 * Schedule-aware off-peak mobile sync coordinator reading `/api/mesh/config`
 * and scheduling native iOS `BGProcessingTask` / Android `WorkManager` sync jobs.
 */
export class BackgroundSyncManager {
  private readonly bridge = new NoSignalNativeBridge();
  private lastConfig: MeshConfigSnapshot | null = null;

  async fetchMeshConfig(nodeBaseUrl: string): Promise<MeshConfigSnapshot> {
    const clean = nodeBaseUrl.replace(/\/+$/, '');
    const resp = await lanFetch(`${clean}/api/mesh/config`, {
      headers: { Accept: 'application/json' },
    });
    if (!resp.ok) {
      throw new Error(`GET /api/mesh/config failed: HTTP ${resp.status}`);
    }
    const cfg = (await resp.json()) as MeshConfigSnapshot;
    this.lastConfig = cfg;
    return cfg;
  }

  getCachedConfig(): MeshConfigSnapshot | null {
    return this.lastConfig;
  }

  evaluateScheduleAt(
    config: MeshConfigSnapshot,
    now = new Date(),
  ): {
    syncAllowedNow: boolean;
    activeWindow: MeshScheduleWindow | null;
    requiresUnmeteredAc: boolean;
  } {
    const schedules = config.schedules;
    if (!schedules || !schedules.enabled || schedules.windows.length === 0) {
      return { syncAllowedNow: true, activeWindow: null, requiresUnmeteredAc: false };
    }

    const dayAbbr = WEEKDAY_ABBR[now.getDay()];
    const curMin = now.getHours() * 60 + now.getMinutes();

    for (const win of schedules.windows) {
      if (!win.days.includes(dayAbbr)) continue;
      const startMin = parseHhmmMinutes(win.start_hhmm);
      const endMin = parseHhmmMinutes(win.end_hhmm);
      const inRange =
        startMin < endMin
          ? curMin >= startMin && curMin < endMin
          : curMin >= startMin || curMin < endMin;
      if (inRange) {
        return {
          syncAllowedNow: win.mode !== 'paused',
          activeWindow: win,
          requiresUnmeteredAc: Boolean(win.require_unmetered_ac),
        };
      }
    }
    return { syncAllowedNow: true, activeWindow: null, requiresUnmeteredAc: false };
  }

  async scheduleOffPeakPackSync(params: {
    nodeBaseUrl: string;
    packUrl: string;
    filename: string;
    now?: Date;
  }): Promise<{ scheduled: boolean; syncAllowedNow: boolean; requiresUnmeteredAc: boolean }> {
    const cfg = await this.fetchMeshConfig(params.nodeBaseUrl);
    const evalRes = this.evaluateScheduleAt(cfg, params.now ?? new Date());

    const earliest = evalRes.syncAllowedNow
      ? Math.floor(Date.now() / 1000)
      : Math.floor((Date.now() + 3600 * 1000) / 1000);

    await this.bridge.scheduleOffPeakSync({
      earliestBeginEpochSeconds: earliest,
      requiresExternalPower: evalRes.requiresUnmeteredAc,
      requiresUnmeteredNetwork: evalRes.requiresUnmeteredAc,
    });

    if (evalRes.syncAllowedNow) {
      await this.bridge.startBackgroundDownload({
        id: `offpeak_${params.filename}`,
        url: params.packUrl,
        filename: params.filename,
        requiresUnmetered: evalRes.requiresUnmeteredAc,
        requiresCharging: evalRes.requiresUnmeteredAc,
      });
    }

    return {
      scheduled: true,
      syncAllowedNow: evalRes.syncAllowedNow,
      requiresUnmeteredAc: evalRes.requiresUnmeteredAc,
    };
  }

  async checkSignedCatalogUpdates(
    catalogUrl: string,
    verifyOpts: RemoteCatalogVerifyOptions,
  ): Promise<RemoteCatalogFetchResult> {
    return fetchAndVerifyRemoteCatalog(catalogUrl, verifyOpts);
  }
}
