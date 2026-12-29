/**
 * Zero-dependency MapLibre GL JS v5 WebGL2 3D CustomLayerInterface for
 * terrain-occluded LOS, 60%/100% 1st-Fresnel ellipsoid, diffraction pinch ring,
 * 3D SOTA AZ collar, foxhunt bearing curtains, and 3D horizon sky-dome.
 */
import * as maplibregl from 'maplibre-gl';
import type { CustomLayerInterface, CustomRenderMethodInput } from 'maplibre-gl';
import { computeEarthBulgeM, computeFirstFresnelRadiusM, haversineMeters, DEFAULT_K_FACTOR } from './rf_physics';

export interface Fresnel3dPathSpec {
  start: [number, number];
  end: [number, number];
  startGroundM: number;
  endGroundM: number;
  startAglM: number;
  endAglM: number;
  freqMhz: number;
  kFactor?: number;
  pinchFraction?: number | null;
  pinchGroundM?: number;
}

export interface Fresnel3dConfig {
  path: Fresnel3dPathSpec | null;
  trueScaleLock: boolean;
  redLightOled: boolean;
  sotaCollarRing?: Array<[number, number]> | null;
  sotaCollarElevM?: number;
  foxhuntCurtains?: Array<{ origin: [number, number]; target: [number, number]; elevM: number }>;
  horizonDome?: Array<{ lon: number; lat: number; elevDeg: number; distM: number; obsElevM: number }>;
}

export interface FresnelGeometryDiagnostics {
  vertexCount: number;
  centerPoints: Array<{ frac: number; worldAltM: number; bulgeM: number; f1M: number; f60M: number }>;
  exaggerationUsed: number;
}

const VS = `#version 300 es
precision highp float;
uniform mat4 u_matrix;
in vec3 a_pos;
in float a_kind;
out float v_kind;
void main(){
  gl_Position = u_matrix * vec4(a_pos, 1.0);
  v_kind = a_kind;
}`;

const FS = `#version 300 es
precision mediump float;
uniform float u_red;
in float v_kind;
out vec4 outColor;
void main(){
  bool red = u_red > 0.5;
  if (v_kind < 0.5) {
    outColor = red ? vec4(1.0, 0.24, 0.24, 1.0) : vec4(1.0, 0.72, 0.14, 1.0);
  } else if (v_kind < 1.5) {
    outColor = red ? vec4(1.0, 0.36, 0.36, 0.98) : vec4(0.06, 0.90, 0.58, 1.0);
  } else if (v_kind < 2.5) {
    outColor = red ? vec4(1.0, 0.16, 0.16, 0.96) : vec4(0.98, 0.24, 0.18, 1.0);
  } else if (v_kind < 3.5) {
    outColor = red ? vec4(0.92, 0.14, 0.14, 0.24) : vec4(0.04, 0.80, 1.0, 0.44);
  } else if (v_kind < 4.5) {
    outColor = red ? vec4(0.75, 0.10, 0.10, 0.12) : vec4(0.32, 0.88, 1.0, 0.24);
  } else {
    outColor = red ? vec4(0.98, 0.22, 0.22, 0.36) : vec4(0.98, 0.58, 0.06, 0.46);
  }
}`;

function pushSeg(out: number[], a: [number, number, number], b: [number, number, number], kind: number): void {
  out.push(a[0], a[1], a[2], kind, b[0], b[1], b[2], kind);
}

function pushTri(
  out: number[],
  a: [number, number, number],
  b: [number, number, number],
  c: [number, number, number],
  kind: number,
): void {
  out.push(a[0], a[1], a[2], kind, b[0], b[1], b[2], kind, c[0], c[1], c[2], kind);
}

function toMerc(lon: number, lat: number, altM: number): [number, number, number] {
  const m = maplibregl.MercatorCoordinate.fromLngLat([lon, lat], altM);
  return [m.x, m.y, m.z ?? 0];
}

export function buildFresnelTubeGeometry(
  cfg: Fresnel3dConfig,
  mapExaggeration = 1.0,
): { pass1Lines: Float32Array; pass2Tris: Float32Array; diagnostics: FresnelGeometryDiagnostics } {
  const exag = cfg.trueScaleLock ? 1.0 : Math.max(0.5, mapExaggeration || 1.0);
  const lines: number[] = [];
  const tris: number[] = [];
  const centerPoints: FresnelGeometryDiagnostics['centerPoints'] = [];

  const path = cfg.path;
  if (path) {
    const kFactor = path.kFactor ?? DEFAULT_K_FACTOR;
    const distM = Math.max(1, haversineMeters(path.start, path.end));
    const txBase = path.startGroundM * exag;
    const txTop = (path.startGroundM + path.startAglM) * exag;
    const rxBase = path.endGroundM * exag;
    const rxTop = (path.endGroundM + path.endAglM) * exag;

    // Pass 1: Masts + LOS chord
    pushSeg(lines, toMerc(path.start[0], path.start[1], txBase), toMerc(path.start[0], path.start[1], txTop), 0);
    pushSeg(lines, toMerc(path.end[0], path.end[1], rxBase), toMerc(path.end[0], path.end[1], rxTop), 0);

    const steps = 48;
    const segs = 14;
    const dLon = path.end[0] - path.start[0];
    const dLat = path.end[1] - path.start[1];
    const lenDeg = Math.hypot(dLon, dLat) || 1e-9;
    const perpLon = -dLat / lenDeg;
    const perpLat = dLon / lenDeg;
    const midLat = (path.start[1] + path.end[1]) * 0.5;
    const mPerDegLon = 111_412.84 * Math.cos((midLat * Math.PI) / 180);
    const mPerDegLat = 111_132.92;

    let prevChord: [number, number, number] | null = null;
    const ring60Prev: Array<[number, number, number]> = [];
    const ring100Prev: Array<[number, number, number]> = [];

    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      const d1 = t * distM;
      const d2 = (1 - t) * distM;
      const lon = path.start[0] + dLon * t;
      const lat = path.start[1] + dLat * t;
      const bulgeM = computeEarthBulgeM(d1, d2, kFactor);
      const chordRawM = (path.startGroundM + path.startAglM) * (1 - t) + (path.endGroundM + path.endAglM) * t;
      const worldAltM = (chordRawM - bulgeM) * exag;
      const f1M = computeFirstFresnelRadiusM(d1, d2, path.freqMhz);
      const f60M = f1M * 0.6;

      centerPoints.push({ frac: t, worldAltM, bulgeM, f1M, f60M });
      const curChord = toMerc(lon, lat, worldAltM);
      if (prevChord) pushSeg(lines, prevChord, curChord, 1);
      prevChord = curChord;

      const cur60: Array<[number, number, number]> = [];
      const cur100: Array<[number, number, number]> = [];
      for (let j = 0; j <= segs; j++) {
        const ang = (j / segs) * Math.PI * 2;
        const ca = Math.cos(ang);
        const sa = Math.sin(ang);
        const hOffLon60 = (perpLon * ca * f60M) / Math.max(1000, mPerDegLon);
        const hOffLat60 = (perpLat * ca * f60M) / mPerDegLat;
        cur60.push(toMerc(lon + hOffLon60, lat + hOffLat60, worldAltM + sa * f60M * exag));

        const hOffLon100 = (perpLon * ca * f1M) / Math.max(1000, mPerDegLon);
        const hOffLat100 = (perpLat * ca * f1M) / mPerDegLat;
        cur100.push(toMerc(lon + hOffLon100, lat + hOffLat100, worldAltM + sa * f1M * exag));
      }

      if (i > 0) {
        for (let j = 0; j < segs; j++) {
          pushTri(tris, ring60Prev[j], cur60[j], cur60[j + 1], 3);
          pushTri(tris, ring60Prev[j], cur60[j + 1], ring60Prev[j + 1], 3);
          pushTri(tris, ring100Prev[j], cur100[j], cur100[j + 1], 4);
          pushTri(tris, ring100Prev[j], cur100[j + 1], ring100Prev[j + 1], 4);
        }
      }
      ring60Prev.splice(0, ring60Prev.length, ...cur60);
      ring100Prev.splice(0, ring100Prev.length, ...cur100);
    }

    if (path.pinchFraction !== null && path.pinchFraction !== undefined) {
      const pf = Math.max(0.02, Math.min(0.98, path.pinchFraction));
      const pLon = path.start[0] + dLon * pf;
      const pLat = path.start[1] + dLat * pf;
      const pAlt = (path.pinchGroundM ?? path.startGroundM) * exag;
      const radM = Math.max(12, computeFirstFresnelRadiusM(pf * distM, (1 - pf) * distM, path.freqMhz) * 0.6);
      let prevP: [number, number, number] | null = null;
      for (let j = 0; j <= 16; j++) {
        const ang = (j / 16) * Math.PI * 2;
        const pt = toMerc(
          pLon + (Math.cos(ang) * radM) / Math.max(1000, mPerDegLon),
          pLat + (Math.sin(ang) * radM) / mPerDegLat,
          pAlt + 4 * exag,
        );
        if (prevP) pushSeg(lines, prevP, pt, 2);
        prevP = pt;
      }
    }
  }

  // Optional 3D SOTA 25m Activation Zone Collar
  if (cfg.sotaCollarRing && cfg.sotaCollarRing.length >= 3) {
    const zBase = (cfg.sotaCollarElevM ?? 0) * exag;
    const zTop = zBase + 12 * exag;
    for (let i = 0; i < cfg.sotaCollarRing.length - 1; i++) {
      const a0 = toMerc(cfg.sotaCollarRing[i][0], cfg.sotaCollarRing[i][1], zBase);
      const a1 = toMerc(cfg.sotaCollarRing[i][0], cfg.sotaCollarRing[i][1], zTop);
      const b0 = toMerc(cfg.sotaCollarRing[i + 1][0], cfg.sotaCollarRing[i + 1][1], zBase);
      const b1 = toMerc(cfg.sotaCollarRing[i + 1][0], cfg.sotaCollarRing[i + 1][1], zTop);
      pushTri(tris, a0, b0, b1, 5);
      pushTri(tris, a0, b1, a1, 5);
      pushSeg(lines, a1, b1, 0);
    }
  }

  // Optional 3D Foxhunt Bearing Curtains
  if (cfg.foxhuntCurtains) {
    for (const c of cfg.foxhuntCurtains) {
      const z0 = c.elevM * exag;
      const z1 = (c.elevM + 800) * exag;
      const a0 = toMerc(c.origin[0], c.origin[1], z0);
      const a1 = toMerc(c.origin[0], c.origin[1], z1);
      const b0 = toMerc(c.target[0], c.target[1], z0);
      const b1 = toMerc(c.target[0], c.target[1], z1);
      pushTri(tris, a0, b0, b1, 5);
      pushTri(tris, a0, b1, a1, 5);
    }
  }

  // Optional 3D Horizon Sky-Dome Wireframe
  if (cfg.horizonDome && cfg.horizonDome.length >= 3) {
    for (let i = 0; i < cfg.horizonDome.length; i++) {
      const a = cfg.horizonDome[i];
      const b = cfg.horizonDome[(i + 1) % cfg.horizonDome.length];
      const altA = (a.obsElevM + Math.tan((a.elevDeg * Math.PI) / 180) * Math.min(a.distM, 6000)) * exag;
      const altB = (b.obsElevM + Math.tan((b.elevDeg * Math.PI) / 180) * Math.min(b.distM, 6000)) * exag;
      pushSeg(lines, toMerc(a.lon, a.lat, altA), toMerc(b.lon, b.lat, altB), 1);
    }
  }

  return {
    pass1Lines: new Float32Array(lines),
    pass2Tris: new Float32Array(tris),
    diagnostics: {
      vertexCount: lines.length / 4 + tris.length / 4,
      centerPoints,
      exaggerationUsed: exag,
    },
  };
}

export class RfFresnel3dLayer implements CustomLayerInterface {
  public readonly id = 'ham-fresnel-3d-layer';
  public readonly type = 'custom' as const;
  public readonly renderingMode = '3d' as const;

  private map: maplibregl.Map | null = null;
  private program: WebGLProgram | null = null;
  private lineVbo: WebGLBuffer | null = null;
  private triVbo: WebGLBuffer | null = null;
  private lineVertCount = 0;
  private triVertCount = 0;
  private uMatrix: WebGLUniformLocation | null = null;
  private uRed: WebGLUniformLocation | null = null;
  private aPos = -1;
  private aKind = -1;
  private dirty = true;
  private lastExag = 1.0;
  private lastDiagnostics: FresnelGeometryDiagnostics | null = null;
  private cfg: Fresnel3dConfig = { path: null, trueScaleLock: false, redLightOled: true };

  public setConfig(next: Partial<Fresnel3dConfig>): void {
    this.cfg = { ...this.cfg, ...next };
    this.dirty = true;
    this.map?.triggerRepaint();
  }

  public getDiagnostics(): FresnelGeometryDiagnostics | null {
    return this.lastDiagnostics;
  }

  public onAdd(map: maplibregl.Map, gl: WebGLRenderingContext): void {
    this.map = map;
    const vs = gl.createShader(gl.VERTEX_SHADER)!;
    gl.shaderSource(vs, VS);
    gl.compileShader(vs);
    const fs = gl.createShader(gl.FRAGMENT_SHADER)!;
    gl.shaderSource(fs, FS);
    gl.compileShader(fs);
    const prog = gl.createProgram()!;
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);

    this.program = prog;
    this.uMatrix = gl.getUniformLocation(prog, 'u_matrix');
    this.uRed = gl.getUniformLocation(prog, 'u_red');
    this.aPos = gl.getAttribLocation(prog, 'a_pos');
    this.aKind = gl.getAttribLocation(prog, 'a_kind');
    this.lineVbo = gl.createBuffer();
    this.triVbo = gl.createBuffer();
    this.dirty = true;
  }

  public onRemove(_map: maplibregl.Map, gl: WebGLRenderingContext): void {
    if (this.lineVbo) gl.deleteBuffer(this.lineVbo);
    if (this.triVbo) gl.deleteBuffer(this.triVbo);
    if (this.program) gl.deleteProgram(this.program);
    this.lineVbo = null;
    this.triVbo = null;
    this.program = null;
    this.map = null;
  }

  public render(gl: WebGLRenderingContext, args: CustomRenderMethodInput): void {
    if (!this.program || !this.lineVbo || !this.triVbo) return;
    const curExag = this.cfg.trueScaleLock ? 1.0 : (this.map?.getTerrain()?.exaggeration ?? 1.0);
    if (this.dirty || Math.abs(curExag - this.lastExag) > 1e-4) {
      const built = buildFresnelTubeGeometry(this.cfg, curExag);
      this.lastExag = curExag;
      this.lastDiagnostics = built.diagnostics;
      gl.bindBuffer(gl.ARRAY_BUFFER, this.lineVbo);
      gl.bufferData(gl.ARRAY_BUFFER, built.pass1Lines, gl.STATIC_DRAW);
      this.lineVertCount = built.pass1Lines.length / 4;

      gl.bindBuffer(gl.ARRAY_BUFFER, this.triVbo);
      gl.bufferData(gl.ARRAY_BUFFER, built.pass2Tris, gl.STATIC_DRAW);
      this.triVertCount = built.pass2Tris.length / 4;
      this.dirty = false;
    }

    if (this.lineVertCount === 0 && this.triVertCount === 0) return;
    const matrix = args.defaultProjectionData.mainMatrix;
    gl.useProgram(this.program);
    gl.uniformMatrix4fv(this.uMatrix, false, matrix as Float32Array);
    gl.uniform1f(this.uRed, this.cfg.redLightOled ? 1.0 : 0.0);

    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LEQUAL);

    // Pass 1: Opaque masts + LOS chord + pinch ring
    if (this.lineVertCount > 0) {
      gl.depthMask(true);
      gl.disable(gl.BLEND);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.lineVbo);
      gl.enableVertexAttribArray(this.aPos);
      gl.vertexAttribPointer(this.aPos, 3, gl.FLOAT, false, 16, 0);
      gl.enableVertexAttribArray(this.aKind);
      gl.vertexAttribPointer(this.aKind, 1, gl.FLOAT, false, 16, 12);
      gl.drawArrays(gl.LINES, 0, this.lineVertCount);
    }

    // Pass 2: Translucent 60%/100% Fresnel tube + SOTA collar / foxhunt curtains
    if (this.triVertCount > 0) {
      gl.depthMask(false);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.triVbo);
      gl.enableVertexAttribArray(this.aPos);
      gl.vertexAttribPointer(this.aPos, 3, gl.FLOAT, false, 16, 0);
      gl.enableVertexAttribArray(this.aKind);
      gl.vertexAttribPointer(this.aKind, 1, gl.FLOAT, false, 16, 12);
      gl.drawArrays(gl.TRIANGLES, 0, this.triVertCount);
      gl.depthMask(true);
    }
  }
}
