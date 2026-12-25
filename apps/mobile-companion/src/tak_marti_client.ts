export interface TakMissionSummary {
  name: string;
  description?: string;
  creatorUid?: string;
  createTime?: string;
  groups?: string[];
  contents: TakMissionContentItem[];
}

export interface TakMissionContentItem {
  hash: string;
  name: string;
  mimeType?: string;
  size?: number;
}

export interface TakMartiConfig {
  /** Base URL of TAK Server Marti REST endpoint, e.g. https://tak.example.org:8443/Marti */
  martiBaseUrl: string;
  /** Optional bearer token or client-cert proxy header */
  bearerToken?: string;
}

/**
 * Client for TAK Server Marti Mission Sync API (`/api/missions`, `/api/sync/missionquery`,
 * `/sync/content?hash=...`) to discover active Mission Data Packages and pull `.zip` bundles
 * containing NoSignalMaps `.zim` + `.mbtiles` + `.kml` payloads.
 */
export class TakMartiClient {
  private readonly baseUrl: string;
  private readonly headers: Record<string, string>;

  constructor(config: TakMartiConfig) {
    this.baseUrl = config.martiBaseUrl.replace(/\/+$/, '');
    this.headers = {
      Accept: 'application/json'
    };
    if (config.bearerToken) {
      this.headers.Authorization = `Bearer ${config.bearerToken}`;
    }
  }

  async listMissions(toolFilter = 'public'): Promise<TakMissionSummary[]> {
    const url = `${this.baseUrl}/api/missions?passwordProtected=false&tool=${encodeURIComponent(toolFilter)}`;
    const resp = await fetch(url, { headers: this.headers });
    if (!resp.ok) {
      throw new Error(`TAK Marti mission list failed: HTTP ${resp.status}`);
    }
    const payload = (await resp.json()) as {
      data?: Array<{
        name: string;
        description?: string;
        creatorUid?: string;
        createTime?: string;
        groups?: string[];
        contents?: Array<{
          data?: {
            hash?: string;
            name?: string;
            mimeType?: string;
            size?: number;
          };
        }>;
      }>;
    };

    const rawMissions = payload.data ?? [];
    return rawMissions.map((m) => ({
      name: m.name,
      description: m.description,
      creatorUid: m.creatorUid,
      createTime: m.createTime,
      groups: m.groups,
      contents: (m.contents ?? [])
        .map((c) => c.data)
        .filter((d): d is NonNullable<typeof d> => Boolean(d?.hash && d?.name))
        .map((d) => ({
          hash: d.hash!,
          name: d.name!,
          mimeType: d.mimeType,
          size: d.size
        }))
    }));
  }

  /**
   * Downloads a TAK Server Mission Data Package `.zip` by content SHA-256 hash (`/sync/content?hash=...`)
   * or mission archive endpoint (`/api/missions/{name}/archive`).
   */
  async downloadDataPackageZip(params: {
    hash?: string;
    missionName?: string;
  }): Promise<Uint8Array> {
    const url = params.hash
      ? `${this.baseUrl}/sync/content?hash=${encodeURIComponent(params.hash)}`
      : `${this.baseUrl}/api/missions/${encodeURIComponent(params.missionName ?? '')}/archive`;

    const resp = await fetch(url, {
      headers: {
        ...this.headers,
        Accept: 'application/zip, application/octet-stream'
      }
    });
    if (!resp.ok) {
      throw new Error(`TAK Marti Data Package download failed: HTTP ${resp.status}`);
    }
    const buf = await resp.arrayBuffer();
    return new Uint8Array(buf);
  }

  /**
   * Downloads a read-only KML vector/overlay snapshot for a mission (`GET /api/missions/{name}/kml`).
   */
  async downloadMissionKml(missionName: string): Promise<string> {
    const url = `${this.baseUrl}/api/missions/${encodeURIComponent(missionName)}/kml`;
    const resp = await fetch(url, {
      headers: {
        ...this.headers,
        Accept: 'application/vnd.google-earth.kml+xml, application/xml, text/xml',
      },
    });
    if (!resp.ok) {
      throw new Error(`TAK Marti mission KML fetch failed: HTTP ${resp.status}`);
    }
    return await resp.text();
  }

  /**
   * Downloads a read-only Cursor-on-Target (CoT) XML snapshot for a mission (`GET /api/missions/{name}/cot`).
   */
  async downloadMissionCotSnapshot(missionName: string): Promise<string> {
    const url = `${this.baseUrl}/api/missions/${encodeURIComponent(missionName)}/cot`;
    const resp = await fetch(url, {
      headers: {
        ...this.headers,
        Accept: 'application/xml, text/xml',
      },
    });
    if (!resp.ok) {
      throw new Error(`TAK Marti CoT snapshot fetch failed: HTTP ${resp.status}`);
    }
    return await resp.text();
  }
}
