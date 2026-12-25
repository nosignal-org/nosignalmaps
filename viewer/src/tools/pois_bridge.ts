/** Ultra-lean offline POI ZIM bridge (`nosignal.pois-config.v1`, < 2 KB minified). */
import type { FeatureCollection } from 'geojson';

export interface PoisStatus {
  loaded: boolean;
  visible: boolean;
  packCount: number;
  poiCount: number;
  attributions: string[];
  tileTemplates: string[];
}

export interface PoiPackDescriptor {
  id: string;
  mapConfigUrl: string;
  packKind: string;
  licenseClass: string;
  attribution: string;
  poiCount: number;
  geojsonUrl: string | null;
  tileTemplate: string | null;
  searchManifestUrl: string | null;
}

const EMPTY_FC: FeatureCollection = { type: 'FeatureCollection', features: [] };

export class PoisZimBridge {
  private readonly baseUrl: string;
  private packs: PoiPackDescriptor[] = [];
  private fc: FeatureCollection = EMPTY_FC;
  private visible = true;

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  }

  getGeoJson(): FeatureCollection {
    return this.fc;
  }

  getPacks(): PoiPackDescriptor[] {
    return [...this.packs];
  }

  setVisible(next: boolean): void {
    this.visible = Boolean(next);
  }

  getStatus(): PoisStatus {
    return {
      loaded: this.packs.length > 0,
      visible: this.visible && this.packs.length > 0,
      packCount: this.packs.length,
      poiCount: this.packs.reduce((s, p) => s + p.poiCount, 0),
      attributions: Array.from(new Set(this.packs.map((p) => p.attribution).filter(Boolean))),
      tileTemplates: this.packs.map((p) => p.tileTemplate).filter((v): v is string => Boolean(v)),
    };
  }

  async init(urls: string[]): Promise<PoisStatus> {
    this.packs = [];
    const feats: FeatureCollection['features'] = [];
    for (const raw of urls) {
      try {
        const u = new URL(raw, this.baseUrl);
        if (typeof window !== 'undefined' && u.origin !== window.location.origin) continue;
        const r = await fetch(u.href);
        if (!r.ok) continue;
        const cfg = (await r.json()) as Record<string, any>;
        if (cfg?.schema !== 'nosignal.pois-config.v1') continue;
        const dir = new URL('.', u.href).href;
        const srcs = (cfg.sources ?? {}) as Record<string, string | undefined>;
        const geojsonUrl = srcs.poisGeojson ? new URL(srcs.poisGeojson, dir).href : null;
        const tileTemplate = srcs.tiles
          ? new URL(srcs.tiles, dir).href.replace(/%7B([zxy])%7D/gi, '{$1}')
          : null;
        const searchManifestUrl = srcs.searchManifest ? new URL(srcs.searchManifest, dir).href : null;
        if (geojsonUrl && !tileTemplate) {
          const gr = await fetch(geojsonUrl);
          if (gr.ok) {
            const g = (await gr.json()) as FeatureCollection;
            if (Array.isArray(g.features)) feats.push(...g.features);
          }
        }
        this.packs.push({
          id: String(cfg.region ?? raw),
          mapConfigUrl: u.href,
          packKind: String(cfg.packKind ?? 'core'),
          licenseClass: String(cfg.licenseClass ?? 'permissive'),
          attribution: String(cfg.attribution ?? ''),
          poiCount: Number(cfg.counts?.pois ?? feats.length),
          geojsonUrl,
          tileTemplate,
          searchManifestUrl,
        });
      } catch {
        // Ignore unavailable optional POI packs offline
      }
    }
    this.fc = { type: 'FeatureCollection', features: feats };
    return this.getStatus();
  }
}
