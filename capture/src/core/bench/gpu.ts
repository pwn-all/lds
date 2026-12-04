// GPU benchmarks (WebGL1, the context every device has). Each sample ends with a synchronous readPixels whose value
// is verified; with EXT_disjoint_timer_query the GPU time is used, else the wall time of draw + readback.
import { nextFrame } from '../collect/display'
import { computeStats } from '../stats'
import type { Json } from '../types'
import { wall, yieldTask } from './runner'
import type { BenchDef, Iteration, Prepared } from './runner'

type GL = WebGLRenderingContext

function context(): GL | null {
  const c = document.createElement('canvas')
  c.width = c.height = 1
  return c.getContext('webgl', { antialias: false, depth: false, stencil: false, alpha: true })
}

function program(gl: GL, vs: string, fs: string): WebGLProgram {
  const p = gl.createProgram()
  for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]] as const) {
    const s = gl.createShader(type)!
    gl.shaderSource(s, src)
    gl.compileShader(s)
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(`shader: ${gl.getShaderInfoLog(s)}`)
    gl.attachShader(p, s)
  }
  gl.linkProgram(p)
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(`program: ${gl.getProgramInfoLog(p)}`)
  gl.useProgram(p)
  return p
}

/** An RGBA8 render target of size×size, bound as the framebuffer. */
function target(gl: GL, size: number): void {
  const tex = gl.createTexture()
  gl.bindTexture(gl.TEXTURE_2D, tex)
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, size, size, 0, gl.RGBA, gl.UNSIGNED_BYTE, null)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST)
  const fb = gl.createFramebuffer()
  gl.bindFramebuffer(gl.FRAMEBUFFER, fb)
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0)
  if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) throw new Error('framebuffer incomplete')
  gl.viewport(0, 0, size, size)
}

function attribute(gl: GL, prog: WebGLProgram, name: string, data: Float32Array): void {
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer())
  gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW)
  const loc = gl.getAttribLocation(prog, name)
  gl.enableVertexAttribArray(loc)
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0)
}

const FULLSCREEN = new Float32Array([-1, -1, 3, -1, -1, 3])
const VS_PASS = 'attribute vec2 p; varying vec2 uv; void main() { uv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }'
const PRECISION = '#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\nprecision mediump float;\n#endif\n'

/** The centre pixel of a size×size framebuffer (a synchronous readback: waits for the GPU). */
function pixel(gl: GL, size: number): number[] {
  const px = new Uint8Array(4)
  gl.readPixels(size >> 1, size >> 1, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px)
  return [...px]
}
const near = (a: number[], b: number[], tol = 3) => a.length === b.length && a.every((v, i) => Math.abs(v - b[i]!) <= tol)

interface TimerExt {
  TIME_ELAPSED_EXT: number
  QUERY_RESULT_EXT: number
  QUERY_RESULT_AVAILABLE_EXT: number
  GPU_DISJOINT_EXT: number
  createQueryEXT(): WebGLQuery
  beginQueryEXT(target: number, q: WebGLQuery): void
  endQueryEXT(target: number): void
  getQueryObjectEXT(q: WebGLQuery, pname: number): unknown
  deleteQueryEXT(q: WebGLQuery): void
}

/** One sample: the drawn pixel and the pixel it must be. */
interface Drawn {
  px: number[]
  want: number[]
}

/** A WebGL1 context, the timer extension, and a per-sample draw (ending in a readback); or a skip reason. */
function gpuBench(expected: Json, build: (gl: GL) => () => Drawn): () => Prepared | string {
  return () => {
    const gl = context()
    if (!gl) return 'WebGL is not available'
    const ext = gl.getExtension('EXT_disjoint_timer_query') as TimerExt | null
    let timer = ext // dropped after the first sample without a result: gpu_timer needs a value for every sample
    const draw = build(gl)
    return {
      expected,
      iterate: async (): Promise<Iteration> => {
        const q = timer?.createQueryEXT()
        if (timer && q) timer.beginQueryEXT(timer.TIME_ELAPSED_EXT, q)
        const [ms, d] = wall(draw)
        let gpuMs: number | null = null
        if (timer && q) {
          timer.endQueryEXT(timer.TIME_ELAPSED_EXT)
          // Query results only become available after control returns to the event loop.
          const until = performance.now() + 200
          while (!timer.getQueryObjectEXT(q, timer.QUERY_RESULT_AVAILABLE_EXT) && performance.now() < until) await yieldTask()
          if (timer.getQueryObjectEXT(q, timer.QUERY_RESULT_AVAILABLE_EXT) && !gl.getParameter(timer.GPU_DISJOINT_EXT)) {
            gpuMs = (timer.getQueryObjectEXT(q, timer.QUERY_RESULT_EXT) as number) / 1e6
          }
          timer.deleteQueryEXT(q)
          if (gpuMs === null) timer = null
        }
        if (gl.isContextLost()) throw new Error('WebGL context lost')
        return { ms, gpuMs, ok: near(d.px, d.want), actual: d.px, expected: d.want }
      },
      extra: () => ({ timer_query: ext !== null }),
      cleanup: () => gl.getExtension('WEBGL_lose_context')?.loseContext(),
    }
  }
}

const FILL_SIZE = 1024
const FILL_DRAWS = 16
const FILL_ITER = 32
const GEO_SIZE = 256
const GEO_VERTS = 999_999 // 333 333 triangles
const GEO_DRAWS = 8
const TEX_SIZE = 2048
const TEX_TARGET = 1024
const TEX_ROUNDS = 3 // uploads per sample; colours alternate across all uploads, so a skipped upload shows
const TEX_COLORS = [[200, 100, 50, 255], [30, 160, 220, 255]]

export const GPU: BenchDef[] = [
  {
    name: 'gpu.webgl_fill', version: 1, warmup: 3, samples: 30,
    description: `${FILL_DRAWS} full-screen draws of a ${FILL_ITER}-iteration sin/cos fragment shader into a ${FILL_SIZE}² framebuffer, then readPixels`,
    prepare: gpuBench([255, 128, 64, 255], (gl) => {
      const prog = program(gl, VS_PASS, `${PRECISION}uniform float seed;
void main() {
  float acc = 0.0;
  for (int i = 0; i < ${FILL_ITER}; i++) {
    float a = gl_FragCoord.x * 0.013 + gl_FragCoord.y * 0.007 + seed + float(i) * 0.1;
    float s = sin(a); float c = cos(a);
    acc += s * s + c * c;
  }
  gl_FragColor = vec4(acc / ${FILL_ITER}.0, 0.5, 0.25, 1.0);
}`)
      target(gl, FILL_SIZE)
      attribute(gl, prog, 'p', FULLSCREEN)
      const seed = gl.getUniformLocation(prog, 'seed')
      let n = 0
      return () => {
        for (let d = 0; d < FILL_DRAWS; d++) {
          gl.uniform1f(seed, (n++ % 97) * 0.37)
          gl.drawArrays(gl.TRIANGLES, 0, 3)
        }
        return { px: pixel(gl, FILL_SIZE), want: [255, 128, 64, 255] }
      }
    }),
  },
  {
    name: 'gpu.webgl_geometry', version: 1, warmup: 3, samples: 30,
    description: `${GEO_DRAWS} draws of a ${(GEO_VERTS + 1) / 1e6}M-vertex buffer of small triangles into a ${GEO_SIZE}² framebuffer`,
    prepare: gpuBench([0, 255, 0, 255], (gl) => {
      const prog = program(gl, 'attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }',
        'precision mediump float; void main() { gl_FragColor = vec4(0.0, 1.0, 0.0, 1.0); }')
      target(gl, GEO_SIZE)
      const v = new Float32Array(GEO_VERTS * 2)
      v.set(FULLSCREEN) // the first triangle covers the target, so the readback proves the draw ran
      let x = 0x13579bdf
      const rnd = () => ((x ^= x << 13), (x ^= x >>> 17), (x ^= x << 5), (x >>> 0) / 0x100000000)
      for (let t = 1; t < GEO_VERTS / 3; t++) {
        const cx = rnd() * 2 - 1
        const cy = rnd() * 2 - 1
        v.set([cx, cy, cx + 0.004, cy, cx, cy + 0.004], t * 6)
      }
      attribute(gl, prog, 'p', v)
      gl.clearColor(1, 0, 0, 1)
      return () => {
        gl.clear(gl.COLOR_BUFFER_BIT)
        for (let d = 0; d < GEO_DRAWS; d++) gl.drawArrays(gl.TRIANGLES, 0, GEO_VERTS)
        return { px: pixel(gl, GEO_SIZE), want: [0, 255, 0, 255] }
      }
    }),
  },
  {
    name: 'gpu.webgl_texture', version: 1, warmup: 3, samples: 30,
    description: `${TEX_ROUNDS} × (texImage2D upload of a ${TEX_SIZE}² RGBA texture + a sampled full-screen draw into ${TEX_TARGET}²)`,
    prepare: () => {
      const probe = context()
      const max = probe ? (probe.getParameter(probe.MAX_TEXTURE_SIZE) as number) : 0
      probe?.getExtension('WEBGL_lose_context')?.loseContext()
      if (probe && max < TEX_SIZE) return `MAX_TEXTURE_SIZE ${max} is below ${TEX_SIZE}`
      return gpuBench('the colour of the last upload', (gl) => {
        const prog = program(gl, VS_PASS, 'precision mediump float; uniform sampler2D t; varying vec2 uv; void main() { gl_FragColor = texture2D(t, uv); }')
        target(gl, TEX_TARGET)
        attribute(gl, prog, 'p', FULLSCREEN)
        const data = TEX_COLORS.map((c) => {
          const d = new Uint8Array(TEX_SIZE * TEX_SIZE * 4)
          for (let i = 0; i < d.length; i += 4) d.set(c, i)
          return d
        })
        gl.activeTexture(gl.TEXTURE1)
        gl.bindTexture(gl.TEXTURE_2D, gl.createTexture())
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST)
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST)
        gl.uniform1i(gl.getUniformLocation(prog, 't'), 1)
        let n = 0
        return () => {
          for (let r = 0; r < TEX_ROUNDS; r++, n++) {
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, TEX_SIZE, TEX_SIZE, 0, gl.RGBA, gl.UNSIGNED_BYTE, data[n % 2]!)
            gl.drawArrays(gl.TRIANGLES, 0, 3)
          }
          return { px: pixel(gl, TEX_TARGET), want: TEX_COLORS[(n - 1) % 2]! }
        }
      })()
    },
  },
  {
    name: 'gpu.frame_time', version: 1, timing: 'frame', warmup: 10, samples: 120, quickSamples: 60,
    description: 'requestAnimationFrame intervals (frame times) with a WebGL clear + readback each frame; vsync caps them at the display rate, so this is frame pacing, not GPU speed',
    prepare: async () => {
      const gl = context()
      if (!gl) return 'WebGL is not available'
      let prev = await nextFrame()
      let n = 0
      return {
        expected: 'the colour cleared in that frame',
        iterate: async () => {
          const ts = await nextFrame()
          const ms = ts - prev
          prev = ts
          n++
          const want = [n % 256, (n * 7) % 256, (n * 13) % 256, 255]
          gl.clearColor(want[0]! / 255, want[1]! / 255, want[2]! / 255, 1)
          gl.clear(gl.COLOR_BUFFER_BIT)
          const px = pixel(gl, 1)
          return { ms, ok: near(px, want), actual: px, expected: want }
        },
        cleanup: () => gl.getExtension('WEBGL_lose_context')?.loseContext(),
        extra: (s) => {
          let jitter = 0
          for (let i = 1; i < s.length; i++) jitter += Math.abs(s[i]! - s[i - 1]!)
          return { jitter_ms: s.length > 1 ? jitter / (s.length - 1) : 0, fps: 1000 / computeStats(s)!.median }
        },
      }
    },
  },
]
