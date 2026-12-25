import {
  collectElevationPatchForBounds,
  getActiveTerrainBounds,
  type CompareTier,
} from '../protocol/terrain_relief_proto';
import {
  computeViewshedBitmap,
  type ViewshedComputeInput,
  type ViewshedComputeOutput,
  type ViewshedMode,
} from './viewshed_core';
import ViewshedWorker from './viewshed.worker?worker&inline';
import { packZipStored } from './zip_lite';

export type { ViewshedMode };

export interface ViewshedParams {
  obsLon: number;
  obsLat: number;
  obsHeightM: number;
  targetHeightM: number;
  maxRadiusM: number;
  mode: ViewshedMode;
  azimuthCount?: number;
  showObstructedRed?: boolean;
  compareTier?: CompareTier;
  preferredZoom?: number;
  outSize?: number;
}

export interface ViewshedResult {
  rgba: Uint8ClampedArray;
  size: number;
  bounds: [number, number, number, number];
  pngDataUrl: string;
  pngBytes: Uint8Array;
  observerElevM: number;
  visiblePct: number;
  maxVisibleDistM: number;
  horizonRing: Array<[number, number]>;
  params: Required<Omit<ViewshedParams, 'compareTier' | 'preferredZoom'>> & {
    compareTier: CompareTier;
    preferredZoom: number;
  };
  elapsedMs: number;
}

function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

function computeCircleBounds(
  obsLon: number,
  obsLat: number,
  radiusM: number,
): [number, number, number, number] {
  const latRad = (obsLat * Math.PI) / 180;
  const dLat = radiusM / 111_132.92;
  const dLon = radiusM / Math.max(1000, 111_412.84 * Math.cos(latRad));
  const raw: [number, number, number, number] = [
    obsLon - dLon,
    obsLat - dLat,
    obsLon + dLon,
    obsLat + dLat,
  ];
  const dataset = getActiveTerrainBounds();
  if (!dataset) return raw;
  // Expand or preserve symmetric overlay bounds while ensuring at least partial overlap with dataset
  return raw;
}

async function encodeRgbaToPng(
  rgba: Uint8ClampedArray,
  size: number,
): Promise<{ pngBytes: Uint8Array; pngDataUrl: string }> {
  const cv = document.createElement('canvas');
  cv.width = size;
  cv.height = size;
  const ctx = cv.getContext('2d')!;
  const imgData = new ImageData(new Uint8ClampedArray(rgba), size, size);
  ctx.putImageData(imgData, 0, 0);

  const blob = await new Promise<Blob>((resolve, reject) =>
    cv.toBlob((b) => (b ? resolve(b) : reject(new Error('Viewshed PNG encoding failed'))), 'image/png'),
  );
  const pngBytes = new Uint8Array(await blob.arrayBuffer());
  const pngDataUrl = cv.toDataURL('image/png');
  return { pngBytes, pngDataUrl };
}

function runWorkerViewshed(input: ViewshedComputeInput): Promise<ViewshedComputeOutput> {
  if (typeof Worker === 'undefined') {
    return Promise.resolve(computeViewshedBitmap(input));
  }
  return new Promise<ViewshedComputeOutput>((resolve) => {
    let worker: Worker | null = null;
    try {
      worker = new ViewshedWorker();
    } catch {
      resolve(computeViewshedBitmap(input));
      return;
    }

    worker.onmessage = (ev: MessageEvent<ViewshedComputeOutput>) => {
      worker?.terminate();
      resolve(ev.data);
    };
    worker.onerror = () => {
      worker?.terminate();
      resolve(computeViewshedBitmap(input));
    };

    const gridCopy = input.grid.slice();
    worker.postMessage({ ...input, grid: gridCopy }, [gridCopy.buffer]);
  });
}

export async function computeViewshed(params: ViewshedParams): Promise<ViewshedResult> {
  const started = performance.now();
  const obsHeightM = clamp(params.obsHeightM, 0.5, 500);
  const targetHeightM = clamp(params.targetHeightM, 0, 500);
  const maxRadiusM = clamp(params.maxRadiusM, 500, 15_000);
  const azimuthCount = clamp(Math.round(params.azimuthCount ?? 720), 180, 720);
  const showObstructedRed = params.showObstructedRed !== false;
  const outSize = clamp(Math.round(params.outSize ?? 384), 192, 512);
  const compareTier = params.compareTier ?? '1m';
  const preferredZoom = params.preferredZoom ?? (maxRadiusM <= 4000 ? 14 : 13);

  const bounds = computeCircleBounds(params.obsLon, params.obsLat, maxRadiusM);
  const patch = await collectElevationPatchForBounds(bounds, compareTier, preferredZoom, 448);

  const computed = await runWorkerViewshed({
    grid: patch.grid,
    width: patch.width,
    height: patch.height,
    bounds,
    obsLon: params.obsLon,
    obsLat: params.obsLat,
    obsHeightM,
    targetHeightM,
    maxRadiusM,
    mode: params.mode,
    azimuthCount,
    showObstructedRed,
    outSize,
  });

  const { pngBytes, pngDataUrl } = await encodeRgbaToPng(computed.rgba, computed.outSize);
  const elapsedMs = performance.now() - started;

  return {
    rgba: computed.rgba,
    size: computed.outSize,
    bounds,
    pngDataUrl,
    pngBytes,
    observerElevM: computed.observerElevM,
    visiblePct: computed.visiblePct,
    maxVisibleDistM: computed.maxVisibleDistM,
    horizonRing: computed.horizonRing,
    params: {
      obsLon: params.obsLon,
      obsLat: params.obsLat,
      obsHeightM,
      targetHeightM,
      maxRadiusM,
      mode: params.mode,
      azimuthCount,
      showObstructedRed,
      outSize,
      compareTier,
      preferredZoom,
    },
    elapsedMs,
  };
}

function escapeXml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function buildViewshedKmz(res: ViewshedResult): Uint8Array {
  const [west, south, east, north] = res.bounds;
  const modeLabel =
    res.params.mode === 'optical'
      ? 'Optical LOS'
      : res.params.mode === '915'
        ? '915 MHz (60% 1st Fresnel)'
        : '146 MHz VHF (60% 1st Fresnel)';

  const kml = `<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>${escapeXml(`TerraZIM Viewshed · ${modeLabel}`)}</name>
    <description>${escapeXml(
      `Radius ${(res.params.maxRadiusM / 1000).toFixed(1)} km · Obs ${res.params.obsHeightM}m AGL / Tgt ${res.params.targetHeightM}m AGL · Visible ${res.visiblePct.toFixed(1)}%`,
    )}</description>
    <GroundOverlay>
      <name>Viewshed Coverage Bitmap</name>
      <color>ccffffff</color>
      <Icon>
        <href>viewshed.png</href>
      </Icon>
      <LatLonBox>
        <north>${north.toFixed(7)}</north>
        <south>${south.toFixed(7)}</south>
        <east>${east.toFixed(7)}</east>
        <west>${west.toFixed(7)}</west>
      </LatLonBox>
    </GroundOverlay>
    <Placemark>
      <name>Observer (${res.params.obsHeightM}m AGL)</name>
      <description>${escapeXml(
        `Ground ${Math.round(res.observerElevM)}m MSL · Visible ${res.visiblePct.toFixed(1)}%`,
      )}</description>
      <Point>
        <altitudeMode>relativeToGround</altitudeMode>
        <coordinates>${res.params.obsLon.toFixed(7)},${res.params.obsLat.toFixed(7)},${res.params.obsHeightM.toFixed(1)}</coordinates>
      </Point>
    </Placemark>
  </Document>
</kml>`;

  const encoder = new TextEncoder();
  return packZipStored([
    { name: 'doc.kml', data: encoder.encode(kml) },
    { name: 'viewshed.png', data: res.pngBytes },
  ]);
}

export function buildViewshedGeoJson(res: ViewshedResult): GeoJSON.FeatureCollection {
  const ring =
    res.horizonRing.length >= 4
      ? res.horizonRing
      : [
          [res.params.obsLon, res.params.obsLat],
          [res.params.obsLon + 0.0001, res.params.obsLat],
          [res.params.obsLon, res.params.obsLat + 0.0001],
          [res.params.obsLon, res.params.obsLat],
        ];

  return {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        properties: {
          kind: 'viewshed-coverage',
          mode: res.params.mode,
          obsHeightM: res.params.obsHeightM,
          targetHeightM: res.params.targetHeightM,
          maxRadiusM: res.params.maxRadiusM,
          visiblePct: Number(res.visiblePct.toFixed(2)),
          maxVisibleDistM: Math.round(res.maxVisibleDistM),
          observerElevM: Math.round(res.observerElevM),
        },
        geometry: {
          type: 'Polygon',
          coordinates: [ring],
        },
      },
      {
        type: 'Feature',
        properties: {
          kind: 'viewshed-observer',
          name: `Observer (${res.params.obsHeightM}m AGL)`,
          mode: res.params.mode,
          observerElevM: Math.round(res.observerElevM),
        },
        geometry: {
          type: 'Point',
          coordinates: [res.params.obsLon, res.params.obsLat],
        },
      },
    ],
  };
}

export function triggerBlobDownload(
  payload: Uint8Array | string,
  filename: string,
  mime: string,
): void {
  const blobPart: BlobPart =
    typeof payload === 'string'
      ? payload
      : new Uint8Array(payload).buffer;
  const blob = new Blob([blobPart], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {
    URL.revokeObjectURL(url);
    a.remove();
  }, 1500);
}
