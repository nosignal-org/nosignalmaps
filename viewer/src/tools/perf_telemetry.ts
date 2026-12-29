export interface PerfExtensionReport {
  extTextureNorm16: boolean;
  oesTextureFloatLinear: boolean;
  extColorBufferHalfFloat: boolean;
}

export interface PerfTileCounts {
  terrainTiles: number;
  demTiles: number;
  vectorTiles: number;
}

export interface PerfSnapshot {
  fps: number;
  frameMs: {
    p50: number;
    p95: number;
    p99: number;
    samples: number;
  };
  sliderLatencyMs: number | null;
  jsHeapMb: number | null;
  shaderMode: 'native-gpu' | 'custom-webgl2' | 'cpu-fallback';
  terrainEncoding: 'rgba-cm-v2' | 'mapbox';
  vectorEncoding: 'mlt' | 'mvt';
  fsr1Enabled: boolean;
  tileCounts: PerfTileCounts;
  extensions: PerfExtensionReport;
}

export interface PerfTelemetryHandle {
  recordFrameMs: (dtMs: number) => void;
  markSliderStart: () => void;
  markSliderRendered: () => void;
  recordSliderLatencyMs: (ms: number) => void;
  setMode: (mode: {
    shaderMode?: PerfSnapshot['shaderMode'];
    terrainEncoding?: PerfSnapshot['terrainEncoding'];
    vectorEncoding?: PerfSnapshot['vectorEncoding'];
    fsr1Enabled?: boolean;
  }) => void;
  setGlContext: (gl?: WebGL2RenderingContext | WebGLRenderingContext | null) => void;
  setTileCounts: (counts: Partial<PerfTileCounts>) => void;
  getSnapshot: () => PerfSnapshot;
  startLoop: (onTick?: () => void) => void;
  stop: () => void;
}

export function computePercentile(values: readonly number[], q: number): number {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.max(0, Math.min(sorted.length - 1, Math.ceil(q * sorted.length) - 1));
  return Number(sorted[idx].toFixed(2));
}

export function probeWebGL2Extensions(gl?: WebGL2RenderingContext | WebGLRenderingContext | null): PerfExtensionReport {
  if (!gl || typeof gl.getExtension !== 'function') {
    return {
      extTextureNorm16: false,
      oesTextureFloatLinear: false,
      extColorBufferHalfFloat: false,
    };
  }
  return {
    extTextureNorm16: Boolean(gl.getExtension('EXT_texture_norm16')),
    oesTextureFloatLinear: Boolean(gl.getExtension('OES_texture_float_linear')),
    extColorBufferHalfFloat: Boolean(gl.getExtension('EXT_color_buffer_half_float')),
  };
}

export function createPerfTelemetry(opts?: {
  enabled?: boolean;
  gl?: WebGL2RenderingContext | WebGLRenderingContext | null;
  maxSamples?: number;
}): PerfTelemetryHandle {
  const maxSamples = opts?.maxSamples ?? 180;
  const samples: number[] = [];
  let extensions = probeWebGL2Extensions(opts?.gl ?? null);
  let sliderStartTs: number | null = null;
  let sliderLatencyMs: number | null = null;
  let shaderMode: PerfSnapshot['shaderMode'] = 'native-gpu';
  let terrainEncoding: PerfSnapshot['terrainEncoding'] = 'mapbox';
  let vectorEncoding: PerfSnapshot['vectorEncoding'] = 'mvt';
  let fsr1Enabled = false;
  let tileCounts: PerfTileCounts = { terrainTiles: 0, demTiles: 0, vectorTiles: 0 };
  let rafId = 0;
  let lastTs = 0;
  let hudEl: HTMLDivElement | null = null;

  const ensureHud = () => {
    if (!opts?.enabled || typeof document === 'undefined' || hudEl) return;
    const el = document.createElement('div');
    el.id = 'nosignal-perf-hud';
    el.setAttribute('data-testid', 'perf-hud');
    el.style.cssText =
      'position:fixed;top:calc(10px + env(safe-area-inset-top, 0px));right:calc(48px + env(safe-area-inset-right, 0px));z-index:9999;padding:6px 8px;font:11px/1.35 ui-monospace,monospace;' +
      'background:rgba(0,0,0,0.82);color:#e2e8f0;border:1px solid rgba(148,163,184,0.35);border-radius:4px;' +
      'pointer-events:none;white-space:pre;max-width:340px;';
    document.body.appendChild(el);
    hudEl = el;
  };

  const getJsHeapMb = (): number | null => {
    const perf = typeof performance !== 'undefined' ? (performance as unknown as { memory?: { usedJSHeapSize?: number } }) : null;
    const bytes = perf?.memory?.usedJSHeapSize;
    return typeof bytes === 'number' && Number.isFinite(bytes)
      ? Number((bytes / (1024 * 1024)).toFixed(1))
      : null;
  };

  const getSnapshot = (): PerfSnapshot => {
    const p50 = computePercentile(samples, 0.5);
    const p95 = computePercentile(samples, 0.95);
    const p99 = computePercentile(samples, 0.99);
    const avg = samples.length > 0 ? samples.reduce((a, b) => a + b, 0) / samples.length : 0;
    const fps = avg > 0 ? Number((1000 / avg).toFixed(1)) : 0;
    return {
      fps,
      frameMs: { p50, p95, p99, samples: samples.length },
      sliderLatencyMs,
      jsHeapMb: getJsHeapMb(),
      shaderMode,
      terrainEncoding,
      vectorEncoding,
      fsr1Enabled,
      tileCounts: { ...tileCounts },
      extensions: { ...extensions },
    };
  };

  const renderHud = () => {
    if (!hudEl) return;
    const s = getSnapshot();
    hudEl.textContent =
      `FPS ${s.fps}  p50:${s.frameMs.p50} p95:${s.frameMs.p95} p99:${s.frameMs.p99}ms\n` +
      `mode:${s.shaderMode} dem:${s.terrainEncoding} vec:${s.vectorEncoding} fsr1:${s.fsr1Enabled ? 'on' : 'off'}\n` +
      `tiles T:${s.tileCounts.terrainTiles} D:${s.tileCounts.demTiles} V:${s.tileCounts.vectorTiles}` +
      `  norm16:${s.extensions.extTextureNorm16 ? 'Y' : 'N'}\n` +
      `slider:${s.sliderLatencyMs !== null ? `${s.sliderLatencyMs}ms` : '-'}  heap:${s.jsHeapMb !== null ? `${s.jsHeapMb}MB` : 'n/a'}`;
  };

  const handle: PerfTelemetryHandle = {
    recordFrameMs(dtMs) {
      if (!Number.isFinite(dtMs) || dtMs <= 0 || dtMs > 5000) return;
      samples.push(dtMs);
      if (samples.length > maxSamples) samples.shift();
    },
    markSliderStart() {
      sliderStartTs = typeof performance !== 'undefined' ? performance.now() : Date.now();
    },
    markSliderRendered() {
      if (sliderStartTs === null) return;
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
      sliderLatencyMs = Number((now - sliderStartTs).toFixed(2));
      sliderStartTs = null;
      renderHud();
    },
    recordSliderLatencyMs(ms) {
      if (Number.isFinite(ms) && ms >= 0) {
        sliderLatencyMs = Number(ms.toFixed(2));
      }
    },
    setMode(mode) {
      if (mode.shaderMode) shaderMode = mode.shaderMode;
      if (mode.terrainEncoding) terrainEncoding = mode.terrainEncoding;
      if (mode.vectorEncoding) vectorEncoding = mode.vectorEncoding;
      if (typeof mode.fsr1Enabled === 'boolean') fsr1Enabled = mode.fsr1Enabled;
      renderHud();
    },
    setGlContext(gl) {
      extensions = probeWebGL2Extensions(gl ?? null);
      renderHud();
    },
    setTileCounts(counts) {
      tileCounts = { ...tileCounts, ...counts };
      renderHud();
    },
    getSnapshot,
    startLoop(onTick) {
      ensureHud();
      if (typeof window !== 'undefined') {
        (window as unknown as Record<string, unknown>).__NOSIGNAL_PERF__ = handle;
      }
      if (!opts?.enabled || typeof requestAnimationFrame === 'undefined' || rafId) return;
      let tickCounter = 0;
      const loop = (ts: number) => {
        if (lastTs > 0) handle.recordFrameMs(ts - lastTs);
        lastTs = ts;
        tickCounter += 1;
        if (tickCounter % 15 === 0) {
          onTick?.();
          renderHud();
        }
        rafId = requestAnimationFrame(loop);
      };
      rafId = requestAnimationFrame(loop);
    },
    stop() {
      if (rafId && typeof cancelAnimationFrame !== 'undefined') {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      hudEl?.remove();
      hudEl = null;
    },
  };

  if (typeof window !== 'undefined') {
    (window as unknown as Record<string, unknown>).__NOSIGNAL_PERF__ = handle;
  }

  return handle;
}
