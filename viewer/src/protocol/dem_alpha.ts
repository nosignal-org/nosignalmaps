import type { TerrainEncodingId } from '../shaders/gpu_relief_layer';

/**
 * Decode options preventing browsers from premultiplying RGB elevation channels
 * by the alpha channel (`A=0` nodata, `A=1..255` vertical uncertainty) or
 * applying color-profile transforms on `rgba-cm-v2` tiles.
 */
export const UNPREMULTIPLIED_BITMAP_OPTIONS: ImageBitmapOptions = {
  premultiplyAlpha: 'none',
  colorSpaceConversion: 'none',
};

export function stripAlphaInRgbaBuffer(rgba: Uint8ClampedArray): Uint8ClampedArray {
  const out = new Uint8ClampedArray(rgba.length);
  out.set(rgba);
  for (let i = 3; i < out.length; i += 4) {
    out[i] = 255;
  }
  return out;
}

/**
 * Crops a symmetric border halo (e.g. 260x260 with 2px halo -> 256x256) from an RGBA buffer
 * so MapLibre `raster-dem` (`tileSize: 256`) has exact tile-edge alignment without halo gridlines.
 */
export function cropHaloInRgbaBuffer(
  rgba: Uint8ClampedArray,
  srcW: number,
  srcH: number,
  dstSize = 256,
  forceOpaqueAlpha = false,
): { width: number; height: number; data: Uint8ClampedArray } {
  if (srcW <= dstSize || srcH <= dstSize || (srcW - dstSize) % 2 !== 0 || (srcH - dstSize) % 2 !== 0) {
    return {
      width: srcW,
      height: srcH,
      data: forceOpaqueAlpha ? stripAlphaInRgbaBuffer(rgba) : rgba,
    };
  }
  const padX = (srcW - dstSize) >> 1;
  const padY = (srcH - dstSize) >> 1;
  const out = new Uint8ClampedArray(dstSize * dstSize * 4);
  for (let y = 0; y < dstSize; y++) {
    const srcOff = ((y + padY) * srcW + padX) * 4;
    const dstOff = y * dstSize * 4;
    out.set(rgba.subarray(srcOff, srcOff + dstSize * 4), dstOff);
    if (forceOpaqueAlpha) {
      for (let i = dstOff + 3; i < dstOff + dstSize * 4; i += 4) {
        out[i] = 255;
      }
    }
  }
  return { width: dstSize, height: dstSize, data: out };
}

export async function decodeUnpremultipliedBitmap(blob: Blob): Promise<ImageBitmap> {
  try {
    return await createImageBitmap(blob, UNPREMULTIPLIED_BITMAP_OPTIONS);
  } catch {
    return await createImageBitmap(blob);
  }
}

interface AlphaStripContext {
  canvas: OffscreenCanvas | HTMLCanvasElement;
  gl: WebGL2RenderingContext;
  srcTex: WebGLTexture;
  dstTex: WebGLTexture;
  fbo: WebGLFramebuffer;
  vao: WebGLVertexArrayObject;
  stripProg: WebGLProgram;
  copyProg: WebGLProgram;
  width: number;
  height: number;
}

let cachedStripCtx: AlphaStripContext | null = null;

function compileProgram(
  gl: WebGL2RenderingContext,
  vertSrc: string,
  fragSrc: string,
): WebGLProgram | null {
  const vs = gl.createShader(gl.VERTEX_SHADER);
  const fs = gl.createShader(gl.FRAGMENT_SHADER);
  if (!vs || !fs) return null;
  gl.shaderSource(vs, vertSrc);
  gl.compileShader(vs);
  if (!gl.getShaderParameter(vs, gl.COMPILE_STATUS)) {
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    return null;
  }
  gl.shaderSource(fs, fragSrc);
  gl.compileShader(fs);
  if (!gl.getShaderParameter(fs, gl.COMPILE_STATUS)) {
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    return null;
  }
  const prog = gl.createProgram();
  if (!prog) return null;
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    gl.deleteProgram(prog);
    return null;
  }
  return prog;
}

function getAlphaStripContext(): AlphaStripContext | null {
  if (cachedStripCtx) {
    if (!cachedStripCtx.gl.isContextLost()) {
      return cachedStripCtx;
    }
    cachedStripCtx = null;
  }

  let canvas: OffscreenCanvas | HTMLCanvasElement | null = null;
  let gl: WebGL2RenderingContext | null = null;
  if (typeof OffscreenCanvas !== 'undefined') {
    canvas = new OffscreenCanvas(260, 260);
    gl = canvas.getContext('webgl2', {
      premultipliedAlpha: false,
      colorSpace: 'srgb',
      preserveDrawingBuffer: false,
    }) as WebGL2RenderingContext | null;
  } else if (typeof document !== 'undefined') {
    canvas = document.createElement('canvas');
    canvas.width = 260;
    canvas.height = 260;
    gl = canvas.getContext('webgl2', {
      premultipliedAlpha: false,
      preserveDrawingBuffer: false,
    }) as WebGL2RenderingContext | null;
  }
  if (!canvas || !gl || typeof gl.createShader !== 'function' || typeof gl.createVertexArray !== 'function') {
    return null;
  }

  const vert = `#version 300 es
precision highp float;
void main() {
  vec2 pos = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  gl_Position = vec4(pos * 2.0 - 1.0, 0.0, 1.0);
}`;
  const stripFrag = `#version 300 es
precision highp float;
uniform sampler2D u_tex;
uniform ivec2 u_offset;
out vec4 fragColor;
void main() {
  vec4 c = texelFetch(u_tex, ivec2(gl_FragCoord.xy) + u_offset, 0);
  fragColor = vec4(c.rgb, 1.0);
}`;
  const copyFrag = `#version 300 es
precision highp float;
uniform sampler2D u_tex;
out vec4 fragColor;
void main() {
  fragColor = texelFetch(u_tex, ivec2(gl_FragCoord.xy), 0);
}`;

  const stripProg = compileProgram(gl, vert, stripFrag);
  const copyProg = compileProgram(gl, vert, copyFrag);
  const srcTex = gl.createTexture();
  const dstTex = gl.createTexture();
  const fbo = gl.createFramebuffer();
  const vao = gl.createVertexArray();
  if (!stripProg || !copyProg || !srcTex || !dstTex || !fbo || !vao) {
    return null;
  }

  for (const tex of [srcTex, dstTex]) {
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  }

  cachedStripCtx = { canvas, gl, srcTex, dstTex, fbo, vao, stripProg, copyProg, width: 0, height: 0 };
  return cachedStripCtx;
}

function readBitmapViaWebGL2(
  bmp: ImageBitmap,
  forceOpaqueAlpha: boolean,
  cropTo256 = false,
): { width: number; height: number; data: Uint8ClampedArray } | null {
  const ctx = getAlphaStripContext();
  if (!ctx) return null;
  const { gl, srcTex, dstTex, fbo, vao } = ctx;
  const w = bmp.width;
  const h = bmp.height;
  const shouldCrop =
    cropTo256 && w > 256 && h > 256 && (w - 256) % 2 === 0 && (h - 256) % 2 === 0;
  const outW = shouldCrop ? 256 : w;
  const outH = shouldCrop ? 256 : h;
  const offX = shouldCrop ? (w - 256) >> 1 : 0;
  const offY = shouldCrop ? (h - 256) >> 1 : 0;

  if (ctx.width !== outW || ctx.height !== outH) {
    ctx.width = outW;
    ctx.height = outH;
    ctx.canvas.width = outW;
    ctx.canvas.height = outH;
    gl.bindTexture(gl.TEXTURE_2D, dstTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, outW, outH, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, dstTex, 0);
  } else {
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
  }

  gl.viewport(0, 0, outW, outH);
  gl.disable(gl.BLEND);
  gl.disable(gl.DEPTH_TEST);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
  gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);

  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, srcTex);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bmp);

  const prog = forceOpaqueAlpha ? ctx.stripProg : ctx.copyProg;
  gl.useProgram(prog);
  gl.uniform1i(gl.getUniformLocation(prog, 'u_tex'), 0);
  if (forceOpaqueAlpha) {
    gl.uniform2i(gl.getUniformLocation(prog, 'u_offset'), offX, offY);
  }
  gl.bindVertexArray(vao);
  gl.drawArrays(gl.TRIANGLES, 0, 3);

  const out = new Uint8Array(outW * outH * 4);
  gl.readPixels(0, 0, outW, outH, gl.RGBA, gl.UNSIGNED_BYTE, out);

  gl.bindVertexArray(null);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  return { width: outW, height: outH, data: new Uint8ClampedArray(out.buffer) };
}

/**
 * Decodes exact unpremultiplied RGBA bytes (preserving A=0 nodata & A=1..255 uncertainty)
 * for custom shader / point sampling without 2D-canvas premultiplication corruption.
 */
export async function decodeUnpremultipliedRgba(
  blob: Blob,
  preserveAlpha = true,
): Promise<{ width: number; height: number; data: Uint8ClampedArray }> {
  const bmp = await decodeUnpremultipliedBitmap(blob);
  const w = bmp.width;
  const h = bmp.height;
  try {
    // Only use WebGL2 readPixels when non-255 uncertainty alpha must be preserved (`rgba-cm-v2`).
    // Standard opaque `mapbox` RGB tiles decode losslessly on 2D OffscreenCanvas with zero GPU ReadPixels stall!
    if (preserveAlpha) {
      const exact = readBitmapViaWebGL2(bmp, false, false);
      if (exact) return exact;
    }
    if (typeof OffscreenCanvas !== 'undefined') {
      const cv = new OffscreenCanvas(w, h);
      const ctx = cv.getContext('2d', { willReadFrequently: true })!;
      ctx.drawImage(bmp, 0, 0);
      return { width: w, height: h, data: ctx.getImageData(0, 0, w, h).data };
    }
    const cv = document.createElement('canvas');
    cv.width = w;
    cv.height = h;
    const ctx = cv.getContext('2d', { willReadFrequently: true })!;
    ctx.drawImage(bmp, 0, 0);
    return { width: w, height: h, data: ctx.getImageData(0, 0, w, h).data };
  } finally {
    if (typeof bmp.close === 'function') bmp.close();
  }
}

/**
 * Converts an `rgba-cm-v2` tile buffer into an opaque (`A = 255`) `ImageBitmap`
 * whose RGB elevation bytes are bit-exact and immune to MapLibre's internal worker
 * 2D-canvas `drawImage()` / `getImageData()` premultiplication across Chromium and WebKit.
 * Symmetric outer halos (e.g. 260x260 -> 256x256) are cropped so MapLibre `raster-dem`
 * (`tileSize: 256`) renders seamlessly without tile-edge gridlines.
 */
export async function stripAlphaForDemBitmap(
  buf: ArrayBuffer,
  contentType = 'image/webp',
): Promise<ImageBitmap> {
  const blob = new Blob([buf], { type: contentType || 'image/webp' });
  const bmp = await decodeUnpremultipliedBitmap(blob);
  try {
    const opaque = readBitmapViaWebGL2(bmp, true, true);
    if (opaque && typeof ImageData !== 'undefined') {
      const copy = new Uint8ClampedArray(opaque.data.length);
      copy.set(opaque.data);
      const imgData = new ImageData(copy, opaque.width, opaque.height);
      return await createImageBitmap(imgData, UNPREMULTIPLIED_BITMAP_OPTIONS);
    }
    return await createImageBitmap(bmp, UNPREMULTIPLIED_BITMAP_OPTIONS);
  } finally {
    if (typeof bmp.close === 'function') bmp.close();
  }
}

export function shouldStripDemAlpha(terrainEncoding?: TerrainEncodingId | null): boolean {
  return terrainEncoding === 'rgba-cm-v2';
}
