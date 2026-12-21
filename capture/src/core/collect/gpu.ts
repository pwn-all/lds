import { none, ok, once, probe, withTimeout } from './catalog'
import type { Probes } from './catalog'
import { sha256 } from './render'
import type { Json } from '../types'

type GL = WebGLRenderingContext | WebGL2RenderingContext

// Integer limits only (getParameter of these returns a GLint or an Int32Array pair).
const LIMITS1 = [
  'MAX_TEXTURE_SIZE', 'MAX_CUBE_MAP_TEXTURE_SIZE', 'MAX_RENDERBUFFER_SIZE', 'MAX_VIEWPORT_DIMS', 'MAX_VERTEX_ATTRIBS',
  'MAX_VERTEX_UNIFORM_VECTORS', 'MAX_VARYING_VECTORS', 'MAX_FRAGMENT_UNIFORM_VECTORS', 'MAX_COMBINED_TEXTURE_IMAGE_UNITS',
  'MAX_TEXTURE_IMAGE_UNITS', 'MAX_VERTEX_TEXTURE_IMAGE_UNITS',
]
const LIMITS2 = [
  ...LIMITS1, 'MAX_3D_TEXTURE_SIZE', 'MAX_ARRAY_TEXTURE_LAYERS', 'MAX_DRAW_BUFFERS', 'MAX_COLOR_ATTACHMENTS', 'MAX_SAMPLES',
  'MAX_ELEMENTS_VERTICES', 'MAX_ELEMENTS_INDICES', 'MAX_ELEMENT_INDEX', 'MAX_UNIFORM_BUFFER_BINDINGS',
  'MAX_UNIFORM_BLOCK_SIZE', 'MAX_VERTEX_UNIFORM_COMPONENTS', 'MAX_VERTEX_UNIFORM_BLOCKS', 'MAX_VERTEX_OUTPUT_COMPONENTS',
  'MAX_FRAGMENT_UNIFORM_COMPONENTS', 'MAX_FRAGMENT_UNIFORM_BLOCKS', 'MAX_FRAGMENT_INPUT_COMPONENTS',
  'MAX_COMBINED_UNIFORM_BLOCKS', 'MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS', 'MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS',
  'MAX_VARYING_COMPONENTS', 'MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS', 'MAX_TRANSFORM_FEEDBACK_SEPARATE_ATTRIBS',
  'MAX_TRANSFORM_FEEDBACK_SEPARATE_COMPONENTS', 'MAX_PROGRAM_TEXEL_OFFSET', 'MIN_PROGRAM_TEXEL_OFFSET',
]

function limits(gl: GL, names: string[]): Record<string, Json> {
  const out: Record<string, Json> = {}
  const read = (name: string, pname: unknown) => {
    if (typeof pname !== 'number') return
    const v: unknown = gl.getParameter(pname)
    if (typeof v === 'number' && Number.isInteger(v)) out[name] = v
    else if (v instanceof Int32Array && v.length === 2) out[name] = [v[0]!, v[1]!]
  }
  for (const n of names) read(n, (gl as unknown as Record<string, unknown>)[n])
  if (typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext) return out
  // WebGL1 has draw buffers only through WEBGL_draw_buffers; recorded under the core names the clamps use.
  const db = gl.getExtension('WEBGL_draw_buffers')
  if (db) {
    read('MAX_DRAW_BUFFERS', db.MAX_DRAW_BUFFERS_WEBGL)
    read('MAX_COLOR_ATTACHMENTS', db.MAX_COLOR_ATTACHMENTS_WEBGL)
  }
  return out
}

// Renderbuffer formats for getInternalformatParameter(SAMPLES) (WebGL2); the float ones are renderable only with
// EXT_color_buffer_float. SAMPLE_FORMATS in backend/lds/schemas/environment.py maps them to GL enums.
const SAMPLE_FORMATS = [
  'R8', 'RG8', 'RGBA8', 'SRGB8_ALPHA8', 'RGB565', 'RGBA4', 'RGB5_A1', 'RGB10_A2', 'DEPTH_COMPONENT16',
  'DEPTH_COMPONENT24', 'DEPTH_COMPONENT32F', 'DEPTH24_STENCIL8', 'DEPTH32F_STENCIL8', 'STENCIL_INDEX8',
]
const FLOAT_SAMPLE_FORMATS = ['R16F', 'RG16F', 'RGBA16F', 'R32F', 'RG32F', 'RGBA32F', 'R11F_G11F_B10F']

function samples(gl: WebGL2RenderingContext): Record<string, Json> {
  const out: Record<string, Json> = {}
  const names = gl.getExtension('EXT_color_buffer_float') ? [...SAMPLE_FORMATS, ...FLOAT_SAMPLE_FORMATS] : SAMPLE_FORMATS
  for (const n of names) {
    const format = (gl as unknown as Record<string, unknown>)[n]
    const v: unknown = typeof format === 'number' ? gl.getInternalformatParameter(gl.RENDERBUFFER, format, gl.SAMPLES) : null
    if (v instanceof Int32Array) out[n] = Array.from(v)
  }
  while (gl.getError() !== gl.NO_ERROR) { /* clear what a format the browser refuses left */ }
  return out
}

/** Active WebGL contexts a page may hold: contexts are made until the first of them is lost (the browser loses the
 * oldest, by last use, over its limit; the earlier probes' contexts go first); the ones still alive are the limit. */
function maxContexts(): unknown {
  const made: WebGLRenderingContext[] = []
  try {
    for (let i = 0; i < 33; i++) {
      const gl = document.createElement('canvas').getContext('webgl')
      if (!gl) return none('unavailable', `context ${i + 1} could not be created`)
      gl.clear(gl.COLOR_BUFFER_BIT)
      gl.flush() // its last use: the browser's "oldest" is the least recently flushed
      made.push(gl)
      if (made[0]!.isContextLost()) return made.filter((g) => !g.isContextLost()).length
    }
    return none('unavailable', 'no context was lost with 33 active')
  } finally {
    for (const gl of made) if (!gl.isContextLost()) gl.getExtension('WEBGL_lose_context')?.loseContext()
  }
}

function precision(gl: GL): Record<string, Json> {
  const out: Record<string, Json> = {}
  for (const shader of ['VERTEX_SHADER', 'FRAGMENT_SHADER'] as const) {
    for (const p of ['LOW_FLOAT', 'MEDIUM_FLOAT', 'HIGH_FLOAT', 'LOW_INT', 'MEDIUM_INT', 'HIGH_INT'] as const) {
      const f = gl.getShaderPrecisionFormat(gl[shader], gl[p])
      if (f) out[`${shader}.${p}`] = [f.rangeMin, f.rangeMax, f.precision]
    }
  }
  return out
}

// Mantissa bits each float precision computes with, per shader stage: pixel k of a 32x1 drawing tests
// whether (one + 2^-k) - other is above zero in that precision, both 1.0 from uniforms so no compiler folds it. fp32
// gives 23 (1 + 2^-24 rounds to even), binary16 10: mobile GPUs compute mediump and lowp in binary16, desktop and
// Apple GPUs in fp32, whatever getShaderPrecisionFormat reports.
const PRECISIONS = { LOW_FLOAT: 'lowp', MEDIUM_FLOAT: 'mediump', HIGH_FLOAT: 'highp' } as const

function precisionBits(gl: WebGLRenderingContext, stage: 'VERTEX_SHADER' | 'FRAGMENT_SHADER', p: string): number | null {
  const test = `${p} float k, ${p} float one, ${p} float other) { ${p} float s = one + exp2(-k); return s - other > 0.0 ? 1.0 : 0.0; }`
  const vs = stage === 'VERTEX_SHADER'
    ? `attribute float k; uniform ${p} float one; uniform ${p} float other; varying highp float v; highp float t(${test}
       void main() { v = t(k, one, other); gl_PointSize = 1.0; gl_Position = vec4((k - 0.5) / 16.0 - 1.0, 0.0, 0.0, 1.0); }`
    : `attribute float k; void main() { gl_PointSize = 1.0; gl_Position = vec4((k - 0.5) / 16.0 - 1.0, 0.0, 0.0, 1.0); }`
  const fs = stage === 'VERTEX_SHADER'
    ? 'precision highp float; varying highp float v; void main() { gl_FragColor = vec4(v, 0.0, 0.0, 1.0); }'
    : `precision highp float; uniform ${p} float one; uniform ${p} float other; highp float t(${test}
       void main() { gl_FragColor = vec4(t(floor(gl_FragCoord.x) + 1.0, one, other), 0.0, 0.0, 1.0); }`
  const prog = gl.createProgram()
  for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]] as const) {
    const s = gl.createShader(type)
    if (!s || !prog) return null
    gl.shaderSource(s, src)
    gl.compileShader(s)
    gl.attachShader(prog, s)
  }
  gl.bindAttribLocation(prog!, 0, 'k')
  gl.linkProgram(prog!)
  if (!gl.getProgramParameter(prog!, gl.LINK_STATUS)) return null
  gl.useProgram(prog)
  gl.uniform1f(gl.getUniformLocation(prog!, 'one'), 1)
  gl.uniform1f(gl.getUniformLocation(prog!, 'other'), 1)
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer())
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(Array.from({ length: 32 }, (_, i) => i + 1)), gl.STATIC_DRAW)
  gl.enableVertexAttribArray(0)
  gl.vertexAttribPointer(0, 1, gl.FLOAT, false, 0, 0)
  gl.viewport(0, 0, 32, 1)
  gl.clearColor(0, 0, 0, 1)
  gl.clear(gl.COLOR_BUFFER_BIT)
  gl.drawArrays(gl.POINTS, 0, 32)
  const px = new Uint8Array(32 * 4)
  gl.readPixels(0, 0, 32, 1, gl.RGBA, gl.UNSIGNED_BYTE, px)
  let bits = 0
  while (bits < 32 && px[bits * 4]! > 127) bits++
  return bits
}

/** {"FRAGMENT_SHADER.MEDIUM_FLOAT": 10, ...}: mantissa bits of each stage's lowp, mediump and highp arithmetic. */
export function computedPrecision(): unknown {
  const c = document.createElement('canvas')
  c.width = 32
  c.height = 1
  const gl = c.getContext('webgl', { antialias: false })
  if (!gl) return none('unavailable', 'WebGL is not available')
  const out: Record<string, Json> = {}
  for (const stage of ['VERTEX_SHADER', 'FRAGMENT_SHADER'] as const) {
    for (const [key, p] of Object.entries(PRECISIONS)) {
      const bits = precisionBits(gl, stage, p)
      if (bits === null) return none('error', `the ${stage} ${p} program did not link`)
      out[`${stage}.${key}`] = bits
    }
  }
  gl.getExtension('WEBGL_lose_context')?.loseContext()
  return ok(out, '', undefined, 'measurement')
}

// MSAA as the renderer really rasterizes it: for 1 sample and each count RGBA8 renderbuffers list, an
// edge rising across a 256x1 multisampled renderbuffer, resolved by blitFramebuffer; the distinct red values along
// the row are the coverage levels, count + 1 when every sample has its own height (the standard sample locations
// do). A renderer that lists a count it does not rasterize shows fewer.
export function msaaLevels(): unknown {
  const gl = document.createElement('canvas').getContext('webgl2', { antialias: false })
  if (!gl) return none('unavailable', 'WebGL2 is not available')
  const W = 256
  const prog = gl.createProgram()
  const sources = [
    [gl.VERTEX_SHADER, '#version 300 es\nvoid main() { vec2 p[3] = vec2[3](vec2(-1.0, -1.25), vec2(1.0, 1.25), ' +
      'vec2(1.0, -5.0)); gl_Position = vec4(p[gl_VertexID], 0.0, 1.0); }'],
    [gl.FRAGMENT_SHADER, '#version 300 es\nprecision highp float; out vec4 o; void main() { o = vec4(1.0); }'],
  ] as const
  for (const [type, src] of sources) {
    const sh = gl.createShader(type)
    if (!sh || !prog) return none('error', 'no shader')
    gl.shaderSource(sh, src)
    gl.compileShader(sh)
    gl.attachShader(prog, sh)
  }
  gl.linkProgram(prog!)
  if (!gl.getProgramParameter(prog!, gl.LINK_STATUS)) return none('error', 'the edge program did not link')
  gl.useProgram(prog)
  const target = (n: number) => {
    const rb = gl.createRenderbuffer()
    gl.bindRenderbuffer(gl.RENDERBUFFER, rb)
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, n, gl.RGBA8, W, 1)
    const fb = gl.createFramebuffer()
    gl.bindFramebuffer(gl.FRAMEBUFFER, fb)
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb)
    return fb
  }
  const resolved = target(0)
  const listed = gl.getInternalformatParameter(gl.RENDERBUFFER, gl.RGBA8, gl.SAMPLES) as Int32Array | null
  const out: Record<string, Json> = {}
  for (const n of [1, ...Array.from(listed ?? []).sort((a, b) => a - b)]) {
    const fb = target(n === 1 ? 0 : n)
    gl.viewport(0, 0, W, 1)
    gl.clearColor(0, 0, 0, 0)
    gl.clear(gl.COLOR_BUFFER_BIT)
    gl.drawArrays(gl.TRIANGLES, 0, 3)
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, fb)
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, resolved)
    gl.blitFramebuffer(0, 0, W, 1, 0, 0, W, 1, gl.COLOR_BUFFER_BIT, gl.NEAREST)
    gl.bindFramebuffer(gl.FRAMEBUFFER, resolved)
    const px = new Uint8Array(4 * W)
    gl.readPixels(0, 0, W, 1, gl.RGBA, gl.UNSIGNED_BYTE, px)
    out[String(n)] = new Set(Array.from({ length: W }, (_, i) => px[4 * i]!)).size
  }
  gl.getExtension('WEBGL_lose_context')?.loseContext()
  return ok(out, '', undefined, 'measurement')
}

// ---- engine output of the GPU ---------------------------------------------------------------------------------

function compile(gl: GL, type: number, src: string): WebGLShader | null {
  const s = gl.createShader(type)
  if (!s) return null
  gl.shaderSource(s, src)
  gl.compileShader(s)
  return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null
}

/** A program of `vs` and `fs` (attribute 0 is "p"), in use; null when it does not link. */
function program(gl: GL, vs: string, fs: string): WebGLProgram | null {
  const p = gl.createProgram()
  const v = compile(gl, gl.VERTEX_SHADER, vs)
  const f = compile(gl, gl.FRAGMENT_SHADER, fs)
  if (!p || !v || !f) return null
  gl.attachShader(p, v)
  gl.attachShader(p, f)
  gl.bindAttribLocation(p, 0, 'p')
  gl.linkProgram(p)
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) return null
  gl.useProgram(p)
  return p
}

/** A quad over the viewport in attribute 0. */
function quad(gl: GL): void {
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer())
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW)
  gl.enableVertexAttribArray(0)
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0)
}

const QUAD_VS = 'attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }'

/** The language of a translated shader: what the browser's ANGLE backend emits (D3D11 HLSL with its debug markers,
 *  Metal MSL, Vulkan's SPIR-V dump, OpenGL ES or desktop GLSL). */
export function shaderLanguage(text: string): string {
  if (!text) return 'none'
  if (text.includes('metal_stdlib')) return 'msl'  // before float4: MSL has it too (metal::float4)
  if (text.includes('HLSL BEGIN') || /\bfloat4\b/.test(text)) return 'hlsl'
  if (text.includes('SPIR-V')) return 'spirv'
  if (/^#version \d+ es\b/m.test(text)) return 'essl'
  if (/^#version \d+/m.test(text)) return 'glsl'
  return 'unknown'
}

// A fixed ESSL 3.00 pair: uniforms, a varying, a texture and a built-in function.
const TS_VS = '#version 300 es\nin vec4 p; uniform mat4 m; out vec2 v; void main() { v = p.xy * 0.5 + 0.5; gl_Position = m * p; }'
const TS_FS = '#version 300 es\nprecision mediump float; in vec2 v; uniform sampler2D t; out vec4 o;\n' +
  'void main() { o = texture(t, v) * vec4(v, sin(v.x * 3.0), 1.0); }'

/** WEBGL_debug_shaders' getTranslatedShaderSource of TS_VS and TS_FS right after compiling (a D3D11 link adds more):
 *  {language, vertex, fragment} with SHA-256 hashes of the texts. */
export async function translatedShader(): Promise<unknown> {
  const gl = document.createElement('canvas').getContext('webgl2')
  if (!gl) return none('unavailable', 'WebGL2 is not available')
  try {
    const ext = gl.getExtension('WEBGL_debug_shaders') as { getTranslatedShaderSource(s: WebGLShader): string } | null
    if (!ext) return none('unavailable', 'WEBGL_debug_shaders is not exposed')
    const vs = compile(gl, gl.VERTEX_SHADER, TS_VS)
    const fs = compile(gl, gl.FRAGMENT_SHADER, TS_FS)
    if (!vs || !fs) return none('error', 'the shader pair did not compile')
    const [v, f] = [ext.getTranslatedShaderSource(vs), ext.getTranslatedShaderSource(fs)]
    const [vh, fh] = [await sha256(v), await sha256(f)]
    return ok({ language: shaderLanguage(v), vertex: vh, fragment: fh }, vh === null ? 'no SHA-256 (insecure context)' : '')
  } finally {
    gl.getExtension('WEBGL_lose_context')?.loseContext()
  }
}

// How the GPU draws, as traits a class shares (not the device's own pixels).
const DITHER_FORMATS = ['RGB565', 'RGBA4', 'RGB5_A1'] as const

/** {RGB565, RGBA4, RGB5_A1: whether a gradient into that renderbuffer differs with DITHER on, pattern: SHA-256 of the
 *  dithered RGB565 pixels}. Desktop and Apple GPUs ignore DITHER; Android's dither low-bit targets. */
export async function dither(): Promise<unknown> {
  const gl = document.createElement('canvas').getContext('webgl', { antialias: false })
  if (!gl) return none('unavailable', 'WebGL is not available')
  try {
    // three of the 32 levels of a 5-bit channel across 64 pixels: banding a dither breaks up
    if (!program(gl, QUAD_VS, 'precision highp float; void main() { float v = 0.25 + gl_FragCoord.x / 64.0 * ' +
      '(3.0 / 31.0); gl_FragColor = vec4(v, v * 0.5, 1.0 - v, 0.6); }')) return none('error', 'the program did not link')
    quad(gl)
    gl.viewport(0, 0, 64, 4)
    const out: Record<string, Json> = {}
    let pattern: string | null = null
    for (const f of DITHER_FORMATS) {
      const rb = gl.createRenderbuffer()
      gl.bindRenderbuffer(gl.RENDERBUFFER, rb)
      gl.renderbufferStorage(gl.RENDERBUFFER, gl[f], 64, 4)
      gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer())
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb)
      if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) continue
      const read = (on: boolean) => {
        if (on) gl.enable(gl.DITHER)
        else gl.disable(gl.DITHER)
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
        const px = new Uint8Array(64 * 4 * 4)
        gl.readPixels(0, 0, 64, 4, gl.RGBA, gl.UNSIGNED_BYTE, px)
        return px
      }
      const plain = read(false)
      const dithered = read(true)
      out[f] = dithered.some((v, i) => v !== plain[i])
      if (f === 'RGB565') pattern = await sha256(dithered.join(','))
    }
    return ok({ ...out, pattern })
  } finally {
    gl.getExtension('WEBGL_lose_context')?.loseContext()
  }
}

/** {bits, rounding}: the precision of linear filtering between two texels (0 and 255), from 2048 positions across
 *  one texel; 11 means 11 or more. GPUs have 8-bit weights (Vulkan's subTexelPrecisionBits), rounded or truncated. */
export function filtering(): unknown {
  const W = 2048
  const c = document.createElement('canvas')
  c.width = W
  c.height = 1
  const gl = c.getContext('webgl', { antialias: false })
  if (!gl) return none('unavailable', 'WebGL is not available')
  try {
    // the coordinate from 0.25 to 0.75 (texel centres) in a highp varying: ESSL 1.00's gl_FragCoord is mediump, which
    // a mobile GPU computes in binary16; the sample in 16 bits, as two exact bytes
    const vs = 'attribute vec2 p; varying highp float u; void main() { u = 0.5 + 0.25 * p.x; gl_Position = vec4(p, 0.0, 1.0); }'
    if (!program(gl, vs, `precision highp float; varying highp float u; uniform highp sampler2D t; void main() {
      float v = texture2D(t, vec2(u, 0.5)).r;
      float q = min(floor(v * 65536.0 + 0.5), 65535.0); float hi = floor(q / 256.0);
      gl_FragColor = vec4(hi / 255.0, (q - hi * 256.0) / 255.0, 0.0, 1.0); }`)) return none('error', 'the program did not link')
    quad(gl)
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture())
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 2, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([0, 0, 0, 255, 255, 255, 255, 255]))
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
      [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]] as const) gl.texParameteri(gl.TEXTURE_2D, k, v)
    gl.viewport(0, 0, W, 1)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
    const px = new Uint8Array(W * 4)
    gl.readPixels(0, 0, W, 1, gl.RGBA, gl.UNSIGNED_BYTE, px)
    const q = Array.from({ length: W }, (_, i) => px[4 * i]! * 256 + px[4 * i + 1]!)
    const bits = Math.min(11, Math.round(Math.log2(Math.max(2, new Set(q).size - 1))))
    // the mean offset from the exact weight, in units of the weight's step: about -0.5 truncated, 0 rounded
    const bias = q.reduce((s, v, i) => s + v / 65536 - (i + 0.5) / W, 0) / W * 2 ** bits
    return ok({ bits, rounding: bias < -0.25 ? 'floor' : 'nearest' }, '', undefined, 'measurement')
  } finally {
    gl.getExtension('WEBGL_lose_context')?.loseContext()
  }
}

// Each function at 64 inputs: the GLSL expression of x and the double-precision reference
const MATH: [string, string, (x: number) => number, (i: number) => number][] = [
  ['sin', 'sin(x)', Math.sin, (i) => (i - 32) * 0.19634954 + 0.1],
  ['cos', 'cos(x)', Math.cos, (i) => (i - 32) * 0.19634954 + 0.1],
  ['tan', 'tan(x)', Math.tan, (i) => (i - 32) * 0.0490873 + 0.01],
  ['asin', 'asin(x)', Math.asin, (i) => (i - 31.5) / 32],
  ['acos', 'acos(x)', Math.acos, (i) => (i - 31.5) / 32],
  ['atan', 'atan(x)', Math.atan, (i) => (i - 32) * 0.5 + 0.03],
  ['exp', 'exp(x)', Math.exp, (i) => (i - 32) * 0.25 + 0.01],
  ['exp2', 'exp2(x)', (x) => 2 ** x, (i) => (i - 32) * 0.37 + 0.01],
  ['log', 'log(x)', Math.log, (i) => 0.03 + i * 1.37],
  ['log2', 'log2(x)', Math.log2, (i) => 0.03 + i * 1.37],
  ['pow', 'pow(x, 2.3)', (x) => x ** 2.3, (i) => 0.1 + i * 0.4],
  ['sqrt', 'sqrt(x)', Math.sqrt, (i) => 0.01 + i * 3.1],
  ['inversesqrt', 'inversesqrt(x)', (x) => 1 / Math.sqrt(x), (i) => 0.01 + i * 3.1],
  ['sin_large', 'sin(x)', Math.sin, (i) => 10 + i * 31.7],
]

/** {function: log2 of its largest error at 64 inputs (absolute below 1, relative above; at least -25, fp32's own
 *  rounding)}: highp results read as exact float bits. GPUs: a few ulp (about -21 to -23); SwiftShader's own sin and
 *  cos -12.6. */
export function math(): unknown {
  const gl = document.createElement('canvas').getContext('webgl2', { antialias: false })
  if (!gl) return none('unavailable', 'WebGL2 is not available')
  try {
    const N = 64
    const R = MATH.length
    const xs = new Float32Array(N * R)
    MATH.forEach(([, , , input], r) => { for (let i = 0; i < N; i++) xs[r * N + i] = input(i) })
    const body = MATH.map(([, expr], r) => `if (row == ${r}) y = ${expr};`).join(' ')
    if (!program(gl, '#version 300 es\nin vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }',
      `#version 300 es\nprecision highp float; precision highp int; uniform highp sampler2D xs; out vec4 o;
       void main() { ivec2 c = ivec2(gl_FragCoord.xy); int row = c.y; float x = texelFetch(xs, c, 0).r; float y = 0.0;
       ${body} uint b = floatBitsToUint(y);
       o = vec4(float(b & 255u), float((b >> 8) & 255u), float((b >> 16) & 255u), float(b >> 24)) / 255.0; }`)) {
      return none('error', 'the program did not link')
    }
    quad(gl)
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture())
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.R32F, N, R, 0, gl.RED, gl.FLOAT, xs)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST)
    const rb = gl.createRenderbuffer()
    gl.bindRenderbuffer(gl.RENDERBUFFER, rb)
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA8, N, R)
    gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer())
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb)
    gl.viewport(0, 0, N, R)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
    const px = new Uint8Array(N * R * 4)
    gl.readPixels(0, 0, N, R, gl.RGBA, gl.UNSIGNED_BYTE, px)
    const ys = new Float32Array(px.buffer)
    const out: Record<string, Json> = {}
    MATH.forEach(([name, , ref], r) => {
      let worst = 0
      for (let i = 0; i < N; i++) {
        const want = ref(xs[r * N + i]!)
        worst = Math.max(worst, Math.abs(ys[r * N + i]! - want) / Math.max(1, Math.abs(want)))
      }
      out[name] = Math.round(10 * Math.max(-25, Math.log2(worst))) / 10
    })
    return ok(out, '', undefined, 'measurement')
  } finally {
    gl.getExtension('WEBGL_lose_context')?.loseContext()
  }
}

// Parameters an extension adds (and core ones webgl.limits leaves out: float ranges, WebGL2's timeouts and LOD bias)
const EXTENSION_PARAMETERS: [string, string[]][] = [
  ['EXT_texture_filter_anisotropic', ['MAX_TEXTURE_MAX_ANISOTROPY_EXT']],
  ['WEBGL_clip_cull_distance', ['MAX_CLIP_DISTANCES_WEBGL', 'MAX_CULL_DISTANCES_WEBGL', 'MAX_COMBINED_CLIP_AND_CULL_DISTANCES_WEBGL']],
  ['OVR_multiview2', ['MAX_VIEWS_OVR']],
  ['EXT_blend_func_extended', ['MAX_DUAL_SOURCE_DRAW_BUFFERS_EXT']],
  ['WEBGL_shader_pixel_local_storage', ['MAX_PIXEL_LOCAL_STORAGE_PLANES_WEBGL',
    'MAX_COLOR_ATTACHMENTS_WITH_ACTIVE_PIXEL_LOCAL_STORAGE_WEBGL', 'MAX_COMBINED_DRAW_BUFFERS_AND_PIXEL_LOCAL_STORAGE_PLANES_WEBGL']],
]
const CORE_PARAMETERS = ['ALIASED_LINE_WIDTH_RANGE', 'ALIASED_POINT_SIZE_RANGE', 'SUBPIXEL_BITS', 'MAX_TEXTURE_LOD_BIAS',
  'MAX_SERVER_WAIT_TIMEOUT', 'MAX_CLIENT_WAIT_TIMEOUT_WEBGL']

/** {"webgl.<extension or core>.<NAME>": value} of a fresh WebGL and WebGL2 context (numbers, ranges as lists). */
export function extensionParameters(): unknown {
  const out: Record<string, Json> = {}
  for (const kind of ['webgl', 'webgl2'] as const) {
    const gl = document.createElement('canvas').getContext(kind) as GL | null
    if (!gl) continue
    const read = (key: string, obj: unknown, name: string) => {
      const pname = (obj as Record<string, unknown>)[name]
      if (typeof pname !== 'number') return
      const v: unknown = gl.getParameter(pname)
      if (typeof v === 'number') out[`${kind}.${key}.${name}`] = v
      else if (v instanceof Float32Array || v instanceof Int32Array) out[`${kind}.${key}.${name}`] = Array.from(v)
    }
    for (const name of CORE_PARAMETERS) read('core', gl, name)
    for (const [ext, names] of EXTENSION_PARAMETERS) {
      const e = gl.getExtension(ext)
      if (e) for (const name of names) read(ext, e, name)
    }
    while (gl.getError() !== gl.NO_ERROR) { /* a parameter this context refuses */ }
    gl.getExtension('WEBGL_lose_context')?.loseContext()
  }
  return Object.keys(out).length ? out : none('unavailable', 'WebGL is not available')
}

/** getContextAttributes() of a default WebGL context. */
function contextAttributes(): unknown {
  const gl = document.createElement('canvas').getContext('webgl')
  if (!gl) return none('unavailable', 'WebGL is not available')
  const a = gl.getContextAttributes()
  gl.getExtension('WEBGL_lose_context')?.loseContext()
  return a ? (JSON.parse(JSON.stringify(a)) as Json) : none('unavailable', 'the context was lost')
}

interface GLInfo {
  gl: GL | null
  unmasked: { vendor: string; renderer: string } | null
}

function context(kind: 'webgl' | 'webgl2'): GLInfo {
  const gl = document.createElement('canvas').getContext(kind) as GL | null
  if (!gl) return { gl: null, unmasked: null }
  const dbg = gl.getExtension('WEBGL_debug_renderer_info')
  const unmasked = dbg
    ? { vendor: String(gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL)), renderer: String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)) }
    : null
  return { gl, unmasked }
}

/** Rendering backend from the renderer string (ANGLE names its backend; Safari reports WebKit/Apple GPU). */
export function backendOf(renderer: string): string {
  if (/SwiftShader|llvmpipe|softpipe|Software/i.test(renderer)) return /SwiftShader/i.test(renderer) ? 'SwiftShader' : 'software'
  if (/ANGLE/.test(renderer)) {
    if (/Direct3D11|D3D11/i.test(renderer)) return 'ANGLE Direct3D11'
    if (/Direct3D9|D3D9/i.test(renderer)) return 'ANGLE Direct3D9'
    if (/Metal/i.test(renderer)) return 'ANGLE Metal'
    if (/Vulkan/i.test(renderer)) return 'ANGLE Vulkan'
    if (/OpenGL/i.test(renderer)) return 'ANGLE OpenGL'
    return 'ANGLE'
  }
  if (/WebKit|^Apple GPU$/.test(renderer)) return 'WebKit'
  return 'native'
}

interface GPUAdapterLike {
  features: Set<string>
  limits: Record<string, number>
  info?: Record<string, unknown>
  isFallbackAdapter?: boolean
  requestAdapterInfo?: () => Promise<Record<string, unknown>>
}

interface GPULike {
  requestAdapter(options?: Record<string, unknown>): Promise<GPUAdapterLike | null>
  getPreferredCanvasFormat?: () => string
}

/** GPUAdapter.info as the capture stores it (webgpu.adapter). */
async function adapterInfo(a: GPUAdapterLike): Promise<Record<string, Json>> {
  const info = a.info ?? (a.requestAdapterInfo ? await a.requestAdapterInfo() : {})
  const s = (k: string) => (typeof info[k] === 'string' ? (info[k] as string) : '')
  const n = (k: string) => (typeof info[k] === 'number' ? (info[k] as number) : null)  // null: not exposed
  return {
    vendor: s('vendor'), architecture: s('architecture'), device: s('device'), description: s('description'),
    subgroup_min_size: n('subgroupMinSize'), subgroup_max_size: n('subgroupMaxSize'),
    // null: the browser exposes neither flag
    is_fallback: typeof info.isFallbackAdapter === 'boolean' ? info.isFallbackAdapter : (a.isFallbackAdapter ?? null),
  }
}

function adapterLimits(a: GPUAdapterLike): Record<string, number> {
  const out: Record<string, number> = {}
  for (const k in a.limits) if (typeof a.limits[k] === 'number') out[k] = a.limits[k]
  return out
}

/** Each entry but `default` gets same_as_default: whether it equals the default one (null: neither has one). */
function markDefault(out: Record<string, Json>): Record<string, Json> {
  const def = JSON.stringify(out.default)
  for (const [k, v] of Object.entries(out)) {
    if (k !== 'default' && v && typeof v === 'object' && !Array.isArray(v)) v.same_as_default = JSON.stringify(v) === def
  }
  return out
}

// Collector 1.14.0: every adapter a page can reach. Chrome on Windows answers every option with the GPU Windows gives
// the browser (crbug.com/369219127), Chrome and Safari on a Mac with two GPUs (and Chrome's Vulkan WebGPU on Linux)
// sort the GPUs by the preference.
const ADAPTER_OPTIONS: [string, Record<string, unknown> | undefined][] = [
  ['default', undefined], ['low-power', { powerPreference: 'low-power' }],
  ['high-performance', { powerPreference: 'high-performance' }], ['compatibility', { featureLevel: 'compatibility' }],
  ['fallback', { forceFallbackAdapter: true }],
]

/** {default, low-power, high-performance, compatibility, fallback}: what requestAdapter() resolves with each option,
 *  {info..., features, limits, same_as_default} or null (no adapter). */
async function adapters(): Promise<unknown> {
  const gpu = (navigator as unknown as { gpu?: GPULike }).gpu
  if (!gpu) return none('unavailable', isSecureContext ? 'navigator.gpu is not exposed' : 'WebGPU needs a secure context')
  const out: Record<string, Json> = {}
  for (const [key, options] of ADAPTER_OPTIONS) {
    const a = await withTimeout(gpu.requestAdapter(options), 5000)
    out[key] = a ? { ...(await adapterInfo(a)), features: [...a.features].sort(), limits: adapterLimits(a) } : null
  }
  return markDefault(out)
}

/** {webgl: {default, low-power, high-performance}, webgl2: {...}}: a fresh context of each powerPreference, its
 *  unmasked strings, extensions and limits, or null (no context). Chrome switches GPUs per context only on a Mac. */
function powerPreference(): unknown {
  const out: Record<string, Json> = {}
  for (const kind of ['webgl', 'webgl2'] as const) {
    const per: Record<string, Json> = {}
    for (const pref of ['default', 'low-power', 'high-performance'] as const) {
      const attrs = pref === 'default' ? undefined : { powerPreference: pref }
      const gl = document.createElement('canvas').getContext(kind, attrs) as GL | null
      if (!gl) {
        per[pref] = null
        continue
      }
      const dbg = gl.getExtension('WEBGL_debug_renderer_info')
      per[pref] = {
        unmasked_vendor: dbg ? String(gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL)) : null,
        unmasked_renderer: dbg ? String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)) : null,
        extensions: [...(gl.getSupportedExtensions() ?? [])].sort(),
        limits: limits(gl, kind === 'webgl' ? LIMITS1 : LIMITS2),
      }
      gl.getExtension('WEBGL_lose_context')?.loseContext()
    }
    out[kind] = markDefault(per)
  }
  return out
}

async function webgpu(): Promise<{ adapter: GPUAdapterLike | null; note: string } | null> {
  const gpu = (navigator as unknown as { gpu?: GPULike }).gpu
  if (!gpu) return null
  const adapter = await withTimeout(gpu.requestAdapter(), 5000)
  return { adapter, note: adapter ? '' : 'navigator.gpu.requestAdapter() returned null' }
}

export function probes(): Probes<'gpu'> {
  const w1 = once(() => context('webgl'))
  const w2 = once(() => context('webgl2'))
  const gpu = once(webgpu)
  const NO_GPU_API = () => none('unavailable', isSecureContext ? 'navigator.gpu is not exposed' : 'WebGPU needs a secure context')
  const p1 = (read: (gl: GL) => unknown) => () => {
    const { gl } = w1()
    return gl ? read(gl) : none('unavailable', 'WebGL is not available')
  }
  const p2 = (read: (gl: GL) => unknown) => () => {
    const { gl } = w2()
    return gl ? read(gl) : none('unavailable', 'WebGL2 is not available')
  }
  const unmasked = (key: 'vendor' | 'renderer') => () => {
    const { gl, unmasked: u } = w1()
    if (!gl) return none('unavailable', 'WebGL is not available')
    return u ? u[key] : none('unavailable', 'WEBGL_debug_renderer_info is not exposed')
  }
  const adapterPart = (read: (a: GPUAdapterLike) => unknown) => async () => {
    const r = await gpu()
    if (!r) return NO_GPU_API()
    return r.adapter ? read(r.adapter) : none('unavailable', r.note)
  }
  return {
    'webgl.available': probe('canvas.getContext("webgl")', () => w1().gl !== null),
    'webgl.version': probe('gl.getParameter(VERSION)', p1((gl) => gl.getParameter(gl.VERSION))),
    'webgl.glsl_version': probe('gl.getParameter(SHADING_LANGUAGE_VERSION)', p1((gl) => gl.getParameter(gl.SHADING_LANGUAGE_VERSION))),
    'webgl.vendor': probe('gl.getParameter(VENDOR)', p1((gl) => gl.getParameter(gl.VENDOR))),
    'webgl.renderer': probe('gl.getParameter(RENDERER)', p1((gl) => gl.getParameter(gl.RENDERER))),
    'webgl.unmasked_vendor': probe('WEBGL_debug_renderer_info UNMASKED_VENDOR_WEBGL', unmasked('vendor')),
    'webgl.unmasked_renderer': probe('WEBGL_debug_renderer_info UNMASKED_RENDERER_WEBGL', unmasked('renderer')),
    'webgl.extensions': probe('gl.getSupportedExtensions()', p1((gl) => [...(gl.getSupportedExtensions() ?? [])].sort())),
    'webgl.limits': probe('gl.getParameter(MAX_*)', p1((gl) => limits(gl, LIMITS1))),
    'webgl.precision': probe('gl.getShaderPrecisionFormat()', p1(precision)),
    'webgl.computed_precision': probe('(1 + 2^-k) - 1 > 0 in each precision, k = 1..32', computedPrecision, 'measurement'),
    'webgl2.available': probe('canvas.getContext("webgl2")', () => w2().gl !== null),
    'webgl2.version': probe('gl2.getParameter(VERSION)', p2((gl) => gl.getParameter(gl.VERSION))),
    'webgl2.glsl_version': probe('gl2.getParameter(SHADING_LANGUAGE_VERSION)', p2((gl) => gl.getParameter(gl.SHADING_LANGUAGE_VERSION))),
    'webgl2.extensions': probe('gl2.getSupportedExtensions()', p2((gl) => [...(gl.getSupportedExtensions() ?? [])].sort())),
    'webgl2.limits': probe('gl2.getParameter(MAX_*)', p2((gl) => limits(gl, LIMITS2))),
    'webgl2.samples': probe('gl2.getInternalformatParameter(RENDERBUFFER, format, SAMPLES)',
      p2((gl) => samples(gl as WebGL2RenderingContext))),
    'webgl2.msaa_levels': probe('distinct coverage levels of a resolved edge per sample count', msaaLevels, 'measurement'),
    'webgl.translated_shader': probe('WEBGL_debug_shaders.getTranslatedShaderSource() → language, SHA-256', translatedShader),
    'webgl.dither': probe('a gradient into RGB565/RGBA4/RGB5_A1 with DITHER on and off', dither, 'measurement'),
    'webgl.filtering': probe('linear filtering between two texels at 2048 positions', filtering, 'measurement'),
    'webgl.math': probe('highp sin, cos, exp2, ... at 64 inputs → log2 of the largest error', math, 'measurement'),
    'webgpu.available': probe('navigator.gpu.requestAdapter()', async () => {
      const r = await gpu()
      return r ? ok(r.adapter !== null, r.note) : NO_GPU_API()
    }),
    'webgpu.adapter': probe('GPUAdapter.info', adapterPart(adapterInfo)),
    'webgpu.features': probe('GPUAdapter.features', adapterPart((a) => [...a.features].sort())),
    'webgpu.canvas_format': probe('navigator.gpu.getPreferredCanvasFormat()', () => {
      const gpu = (navigator as unknown as { gpu?: GPULike }).gpu
      if (!gpu) return NO_GPU_API()
      if (!gpu.getPreferredCanvasFormat) return none('unsupported', 'getPreferredCanvasFormat is not exposed')
      return gpu.getPreferredCanvasFormat()
    }),
    'webgpu.limits': probe('GPUAdapter.limits', adapterPart(adapterLimits)),
    backend: probe('WEBGL_debug_renderer_info / RENDERER', () => {
      const { gl, unmasked: u } = w1()
      if (!gl) return none('unavailable', 'WebGL is not available')
      return ok(backendOf(u?.renderer ?? String(gl.getParameter(gl.RENDERER))), '', undefined, 'derived')
    }, 'derived'),
    // last of the category (CATALOG order): it loses the contexts the probes above use
    'webgl.max_contexts': probe('canvas.getContext("webgl") until the oldest is lost', maxContexts, 'measurement'),
    // collector 1.11.0: each on a fresh context
    'webgl.context_attributes': probe('canvas.getContext("webgl").getContextAttributes()', contextAttributes),
    'webgl.extension_parameters': probe('gl.getParameter() of what the exposed extensions add', extensionParameters),
    'webgpu.wgsl_features': probe('navigator.gpu.wgslLanguageFeatures', () => {
      const gpu = (navigator as unknown as { gpu?: { wgslLanguageFeatures?: Set<string> } }).gpu
      if (!gpu) return NO_GPU_API()
      return gpu.wgslLanguageFeatures ? [...gpu.wgslLanguageFeatures].sort() : none('unsupported', 'wgslLanguageFeatures is not exposed')
    }),
    // collector 1.14.0: every adapter and GPU a page can reach, per powerPreference
    'webgpu.adapters': probe('navigator.gpu.requestAdapter({powerPreference | featureLevel | forceFallbackAdapter})',
      adapters, 'api', 30000),
    'webgl.power_preference': probe('canvas.getContext("webgl" | "webgl2", {powerPreference})', powerPreference),
  }
}
