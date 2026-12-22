// The GPU's own arithmetic, order of work and shader text.
import { b64, limit, packed } from './util.js'

/** Shader results as exact float bits: 18 functions at 64 inputs (highp and mediump) and the special cases GLSL leaves to the GPU. */
export async function floatBits() {
  let gl
  try {
    gl = document.createElement('canvas').getContext('webgl2', { antialias: false })
    if (!gl) return null
    const F = [
      'sin(x)',
      'cos(x)',
      'tan(x)',
      'asin(x / 40.0)',
      'acos(x / 40.0)',
      'atan(x)',
      'atan(x, 1.7)',
      'exp(x * 0.4)',
      'exp2(x * 0.7)',
      'log(abs(x) + 0.03)',
      'log2(abs(x) + 0.03)',
      'pow(abs(x) + 0.1, 2.3)',
      'sqrt(abs(x))',
      'inversesqrt(abs(x) + 0.01)',
      'x / 3.0',
      'fract(x * 1.37)',
      'mod(x, 0.7)',
      'length(vec3(x, 1.3, 0.7))',
    ]
    const S = [
      'z / z',
      'o / z',
      '-o / z',
      'min(z / z, o)',
      'max(z / z, o)',
      'min(o, z / z)',
      'max(o, z / z)',
      'clamp(z / z, z, o)',
      'sign(z / z)',
      'z / z == z / z ? o : z',
      'd * o',
      'd + z',
      'd * 0.5',
      'o * 1.0e-38 * 0.01',
      'sqrt(-o)',
      'log(z)',
      'log(-o)',
      'pow(-2.0 * o, 2.0 * o)',
      'pow(z, z)',
      'atan(z, z)',
      'round(0.5 * o)',
      'round(1.5 * o)',
      'round(2.5 * o)',
      'fract(-1.0e-9 * o)',
      'inversesqrt(z)',
      'exp2(128.0 * o)',
      'mod(-o, 3.0 * o)',
      'smoothstep(o, z, 0.3 * o)',
      'intBitsToFloat(int(z / z))',
      'intBitsToFloat(int(1.0e20 * o))',
      'uintBitsToFloat(uint(-1.0 * o))',
      'uintBitsToFloat(1u << uint(33.0 * o))',
      'intBitsToFloat(7 / int(z))',
      'intBitsToFloat(7 % int(z))',
      'uintBitsToFloat(packHalf2x16(vec2(1.0e-7 * o, 65519.0 * o)))',
      'uintBitsToFloat(packUnorm2x16(vec2(0.5, 1.5 / 65535.0) * o))',
      'dFdx(gl_FragCoord.x * gl_FragCoord.x)',
      'dFdy(gl_FragCoord.x * gl_FragCoord.y)',
      '(o * 16777217.0) - 16777216.0',
      '(o * 0.1) * 10.0 - o',
    ]
    const N = 64,
      sh = (type, src) => {
        const s = gl.createShader(type)
        gl.shaderSource(s, src)
        gl.compileShader(s)
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(String(gl.getShaderInfoLog(s)).slice(0, 150))
        return s
      }
    const draw = (rows, prec, special) => {
      const p = gl.createProgram()
      gl.attachShader(
        p,
        sh(
          gl.VERTEX_SHADER,
          '#version 300 es\nvoid main() { gl_Position = vec4(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0, 0.0, 1.0); }',
        ),
      )
      gl.attachShader(
        p,
        sh(
          gl.FRAGMENT_SHADER,
          `#version 300 es\nprecision highp float; precision highp int; uniform highp float o, z, d; out vec4 c;
void main() { int col = int(gl_FragCoord.x), row = int(gl_FragCoord.y); ${prec} float x = (float(col) - 31.5) * 0.6100001 * o; highp float y = 0.0;
${rows.map((e, i) => `if (${special ? 'col' : 'row'} == ${i}) y = ${e};`).join('\n')}
uint b = floatBitsToUint(y); c = vec4(float(b & 255u), float((b >> 8) & 255u), float((b >> 16) & 255u), float(b >> 24)) / 255.0; }`,
        ),
      )
      gl.linkProgram(p)
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(String(gl.getProgramInfoLog(p)).slice(0, 150))
      gl.useProgram(p)
      gl.uniform1f(gl.getUniformLocation(p, 'o'), 1)
      gl.uniform1f(gl.getUniformLocation(p, 'z'), 0)
      gl.uniform1f(gl.getUniformLocation(p, 'd'), 1e-40)
      const h = special ? 1 : rows.length
      const rb = gl.createRenderbuffer()
      gl.bindRenderbuffer(gl.RENDERBUFFER, rb)
      gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA8, N, h)
      gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer())
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb)
      if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) throw new Error('the framebuffer is not complete')
      gl.viewport(0, 0, N, h)
      gl.disable(gl.DITHER)
      gl.drawArrays(gl.TRIANGLES, 0, 3)
      const px = new Uint8Array(N * h * 4)
      gl.readPixels(0, 0, N, h, gl.RGBA, gl.UNSIGNED_BYTE, px)
      // WebGL throws nothing: a lost context would leave the zeros of a new array
      const err = gl.getError()
      if (err || gl.isContextLost()) throw new Error(gl.isContextLost() ? 'the context was lost' : `WebGL error ${err}`)
      return px
    }
    const sp = new Uint32Array(draw(S, 'highp', true).buffer)
    return {
      functions: F,
      highp: b64(draw(F, 'highp', false)),
      mediump: b64(draw(F, 'mediump', false)),
      special: Object.fromEntries(S.map((e, i) => [e, sp[i].toString(16).padStart(8, '0')])),
    }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (gl) {
      const l = gl.getExtension('WEBGL_lose_context')
      if (l) l.loseContext()
    }
  }
}

/** WebGPU: the order in which a full-screen triangle's fragments and a dispatch's workgroups run (the GPU's tiles, quads and
 *  scheduler), from an atomic counter in the shader, and the subgroup size compute shaders really get. */
export async function rasterOrder() {
  const gpu = navigator.gpu
  if (!gpu) return null
  let dev
  try {
    const ad = await limit(gpu.requestAdapter(), 4000)
    if (!ad) return null
    const sub = ad.features.has('subgroups')
    dev = await limit(ad.requestDevice({ requiredFeatures: sub ? ['subgroups'] : [] }), 4000)
    const W = 128,
      N = W * W,
      U = GPUBufferUsage
    const buf = dev.createBuffer({ size: 16 + N * 4, usage: U.STORAGE | U.COPY_SRC | U.COPY_DST })
    const read = async (encode) => {
      dev.queue.writeBuffer(buf, 0, new Uint8Array(16 + N * 4))
      const e = dev.createCommandEncoder()
      encode(e)
      const back = dev.createBuffer({ size: 16 + N * 4, usage: U.MAP_READ | U.COPY_DST })
      e.copyBufferToBuffer(buf, 0, back, 0, 16 + N * 4)
      dev.queue.submit([e.finish()])
      await limit(back.mapAsync(GPUMapMode.READ), 4000)
      return new Uint32Array(back.getMappedRange().slice(0))
    }
    const DECL =
      'struct B { n: atomic<u32>, groups: atomic<u32>, b: u32, c: u32, v: array<u32> } @group(0) @binding(0) var<storage, read_write> s: B;'
    const m = dev.createShaderModule({
      code: `${DECL}
@vertex fn vs(@builtin(vertex_index) i: u32) -> @builtin(position) vec4f { return vec4f(select(-1.0, 3.0, i == 1u), select(-1.0, 3.0, i == 2u), 0.0, 1.0); }
@fragment fn fs(@builtin(position) p: vec4f) -> @location(0) vec4f { s.v[u32(p.y) * ${W}u + u32(p.x)] = atomicAdd(&s.n, 1u); return vec4f(1.0); }`,
    })
    const rp = await limit(
      dev.createRenderPipelineAsync({
        layout: 'auto',
        vertex: { module: m, entryPoint: 'vs' },
        fragment: { module: m, entryPoint: 'fs', targets: [{ format: 'rgba8unorm' }] },
      }),
      4000,
    )
    const tex = dev.createTexture({ size: [W, W], format: 'rgba8unorm', usage: GPUTextureUsage.RENDER_ATTACHMENT })
    const bind = (pl) => dev.createBindGroup({ layout: pl.getBindGroupLayout(0), entries: [{ binding: 0, resource: { buffer: buf } }] })
    const passes = []
    for (let i = 0; i < 3; i++)
      passes.push(
        await read((e) => {
          const p = e.beginRenderPass({ colorAttachments: [{ view: tex.createView(), loadOp: 'clear', storeOp: 'store' }] })
          p.setPipeline(rp)
          p.setBindGroup(0, bind(rp))
          p.draw(3)
          p.end()
        }),
      )
    const cm = dev.createShaderModule({
      code: `${sub ? 'enable subgroups;' : ''}${DECL}
@compute @workgroup_size(64) fn cs(@builtin(workgroup_id) g: vec3u, @builtin(local_invocation_index) l: u32${sub ? ', @builtin(subgroup_size) z: u32' : ''}) { let t = atomicAdd(&s.n, 1u); if (l == 0u) { s.v[g.x] = atomicAdd(&s.groups, 1u); ${sub ? 's.v[1024u + g.x] = z;' : ''} } if (g.x == 0u) { s.v[2048u + l] = t; } }`,
    })
    const cp = await limit(dev.createComputePipelineAsync({ layout: 'auto', compute: { module: cm, entryPoint: 'cs' } }), 4000)
    const comp = await read((e) => {
      const p = e.beginComputePass()
      p.setPipeline(cp)
      p.setBindGroup(0, bind(cp))
      p.dispatchWorkgroups(256)
      p.end()
    })
    const c = comp.subarray(4)
    // steps between the pixels visited one after another: a compact view of the tile and quad pattern
    const steps = passes.map((frag) => {
      const at = new Uint32Array(N),
        n = {}
      frag.subarray(4).forEach((v, i) => {
        if (v < N) at[v] = i
      })
      for (let i = 1; i < N; i++) {
        const k = `${(at[i] % W) - (at[i - 1] % W)},${Math.floor(at[i] / W) - Math.floor(at[i - 1] / W)}`
        n[k] = (n[k] || 0) + 1
      }
      return Object.fromEntries(
        Object.entries(n)
          .sort((x, y) => y[1] - x[1])
          .slice(0, 12),
      )
    })
    const order = await packed(new Uint8Array(Uint16Array.from(passes[0].subarray(4)).buffer)) // little-endian uint16 per pixel, rows of 128
    return {
      fragments: passes.map((p) => p[0]),
      order,
      steps,
      workgroup_order: [...c.subarray(0, 256)],
      subgroup_sizes: sub ? [...new Set(c.subarray(1024, 1280))] : null,
      invocation_order: [...c.subarray(2048, 2112)],
    }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (dev) dev.destroy()
  }
}

/** GPU state the current lists leave out: buffer offset alignment, default framebuffer, read format, compressed formats, timer bits,
 *  renderable float formats and their per-format sample counts' existence. */
export async function extraParameters() {
  let gl
  try {
    gl = document.createElement('canvas').getContext('webgl2')
    if (!gl) return null
    const out = {}
    for (const k of [
      'UNIFORM_BUFFER_OFFSET_ALIGNMENT',
      'SAMPLES',
      'SAMPLE_BUFFERS',
      'RED_BITS',
      'ALPHA_BITS',
      'DEPTH_BITS',
      'STENCIL_BITS',
      'IMPLEMENTATION_COLOR_READ_FORMAT',
      'IMPLEMENTATION_COLOR_READ_TYPE',
    ])
      out[k] = gl.getParameter(gl[k])
    for (const e of gl.getSupportedExtensions()) gl.getExtension(e)
    out.compressed = [...(gl.getParameter(gl.COMPRESSED_TEXTURE_FORMATS) || [])]
    const q = gl.getExtension('EXT_disjoint_timer_query_webgl2')
    if (q) out.timer_bits = [gl.getQuery(q.TIME_ELAPSED_EXT, q.QUERY_COUNTER_BITS_EXT), gl.getQuery(q.TIMESTAMP_EXT, q.QUERY_COUNTER_BITS_EXT)]
    out.renderable = {}
    for (const [f, a, b] of [
      ['RGBA16F', 'RGBA', 'HALF_FLOAT'],
      ['RGBA32F', 'RGBA', 'FLOAT'],
      ['RGB16F', 'RGB', 'HALF_FLOAT'],
      ['R11F_G11F_B10F', 'RGB', 'HALF_FLOAT'],
      ['RGB9_E5', 'RGB', 'HALF_FLOAT'],
      ['RGB10_A2', 'RGBA', 'UNSIGNED_INT_2_10_10_10_REV'],
      ['RGBA8_SNORM', 'RGBA', 'BYTE'],
      ['RGB565', 'RGB', 'UNSIGNED_SHORT_5_6_5'],
      ['SRGB8', 'RGB', 'UNSIGNED_BYTE'],
    ]) {
      gl.bindTexture(gl.TEXTURE_2D, gl.createTexture())
      gl.texImage2D(gl.TEXTURE_2D, 0, gl[f], 4, 4, 0, gl[a], gl[b], null)
      gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer())
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, gl.getParameter(gl.TEXTURE_BINDING_2D), 0)
      const ok = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE
      out.renderable[f] = ok ? [gl.getParameter(gl.IMPLEMENTATION_COLOR_READ_FORMAT), gl.getParameter(gl.IMPLEMENTATION_COLOR_READ_TYPE)] : false
    }
    while (gl.getError()) {
      /* cleared */
    }
    return out
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (gl) {
      const l = gl.getExtension('WEBGL_lose_context')
      if (l) l.loseContext()
    }
  }
}

/** Shader text of the browser's backend, whole (webgl.translated_shader keeps two hashes). */
export async function shaderText() {
  let gl
  try {
    gl = document.createElement('canvas').getContext('webgl2')
    const ext = gl && gl.getExtension('WEBGL_debug_shaders')
    if (!ext) return null
    const f = (type, src) => {
      const s = gl.createShader(type)
      gl.shaderSource(s, src)
      gl.compileShader(s)
      return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? ext.getTranslatedShaderSource(s) : String(gl.getShaderInfoLog(s))
    }
    return await packed(
      JSON.stringify({
        vertex: f(
          gl.VERTEX_SHADER,
          '#version 300 es\nin vec4 p; uniform mat4 m; out vec2 v; void main() { v = p.xy * 0.5 + 0.5; gl_Position = m * p; }',
        ),
        fragment: f(
          gl.FRAGMENT_SHADER,
          '#version 300 es\nprecision mediump float; in vec2 v; uniform sampler2D t; uniform int n; out vec4 o;\nvoid main() { vec4 c = texture(t, v); for (int i = 0; i < n; i++) c = c * 0.5 + vec4(v, sin(v.x * 3.0), 1.0) / float(i % 3 + 1); if (c.x < 0.0) discard; o = pow(abs(c), vec4(2.2)); }',
        ),
      }),
    )
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (gl) {
      const l = gl.getExtension('WEBGL_lose_context')
      if (l) l.loseContext()
    }
  }
}

/** WebGPU compute: the exact bits of what WGSL leaves to the GPU (a fused multiply-add, subnormals, NaN, x/0, functions). */
export async function computeBits() {
  if (!navigator.gpu) return null
  let dev
  try {
    const ad = await limit(navigator.gpu.requestAdapter(), 4000)
    if (!ad) return null
    dev = await limit(ad.requestDevice(), 4000)
    // u = [1 + 2^-23, -(1 + 2^-22), 1e-38, 0]: read at run time, so nothing is folded by the compiler
    const E = [
      'fma(u.x, u.x, u.y)',
      'u.x * u.x + u.y',
      'u.z * 0.01',
      'min(u.w / u.w, u.x)',
      'max(u.w / u.w, u.x)',
      'u.w / u.w',
      'u.x / u.w',
      'sqrt(-u.x)',
      'log(u.w)',
      'pow(u.w, u.w)',
      'atan2(u.w, u.w)',
      'sin(u.x * 123.456)',
      'cos(u.x * 5000.7)',
      'tan(u.x * 1.57)',
      'exp(u.x * 3.3)',
      'exp2(u.x * 0.371)',
      'log2(u.x * 9.7)',
      'inverseSqrt(u.x * 3.1)',
      'pow(u.x * 1.7, 2.3)',
      'atan(u.x * 0.7)',
      'asin(u.x * 0.7)',
      'acos(u.x * 0.7)',
      'tanh(u.x * 90.0)',
      'length(vec3f(u.x, 2.0, 3.0))',
      'normalize(vec3f(u.x, 2.0, 3.0)).y',
      'fract(-u.z)',
      'u.x / 3.0',
      'round(u.x * 2.5)',
      'quantizeToF16(u.x * 0.1)',
      'bitcast<f32>(u32(i32(u.x * 1e20)))',
      'bitcast<f32>(u32(-u.x))',
      'bitcast<f32>(1u << (u32(u.x) * 33u))',
    ]
    const m = dev.createShaderModule({
      code: `@group(0) @binding(0) var<storage, read_write> o: array<u32>; @group(0) @binding(1) var<uniform> u: vec4f;
@compute @workgroup_size(1) fn main() { ${E.map((e, i) => `o[${i}] = bitcast<u32>(${e});`).join('\n')} }`,
    })
    const pipe = await limit(dev.createComputePipelineAsync({ layout: 'auto', compute: { module: m, entryPoint: 'main' } }), 4000)
    const U = GPUBufferUsage,
      size = E.length * 4
    const out = dev.createBuffer({ size, usage: U.STORAGE | U.COPY_SRC }),
      back = dev.createBuffer({ size, usage: U.COPY_DST | U.MAP_READ }),
      u = dev.createBuffer({ size: 16, usage: U.UNIFORM | U.COPY_DST })
    dev.queue.writeBuffer(u, 0, new Float32Array([1 + 2 ** -23, -(1 + 2 ** -22), 1e-38, 0]))
    const e = dev.createCommandEncoder(),
      p = e.beginComputePass()
    p.setPipeline(pipe)
    p.setBindGroup(
      0,
      dev.createBindGroup({
        layout: pipe.getBindGroupLayout(0),
        entries: [
          { binding: 0, resource: { buffer: out } },
          { binding: 1, resource: { buffer: u } },
        ],
      }),
    )
    p.dispatchWorkgroups(1)
    p.end()
    e.copyBufferToBuffer(out, 0, back, 0, size)
    dev.queue.submit([e.finish()])
    await limit(back.mapAsync(GPUMapMode.READ), 4000)
    const bits = new Uint32Array(back.getMappedRange().slice(0))
    return Object.fromEntries(E.map((x, i) => [x, bits[i].toString(16).padStart(8, '0')]))
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (dev) dev.destroy()
  }
}

const VERTEX = '#version 300 es\nvoid main() { gl_Position = vec4(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0, 0.0, 1.0); }'

/** What a GPU does in fixed hardware, outside its shaders: the steps of a texture filter's weights and of the mip level, the
 *  level of a turned footprint, the smaller copies of an image, blending and rounding to 8 bits, the positions of a pixel's
 *  samples, interpolation across a triangle, the sRGB tables. */
export async function fixedFunction() {
  let gl, out
  try {
    gl = document.createElement('canvas').getContext('webgl2', { antialias: false })
    if (!gl) return null
    gl.disable(gl.DITHER)
    const program = (fragment, vertex = VERTEX) => {
      const p = gl.createProgram()
      for (const [type, src] of [
        [gl.VERTEX_SHADER, vertex],
        [gl.FRAGMENT_SHADER, fragment],
      ]) {
        const s = gl.createShader(type)
        gl.shaderSource(s, src)
        gl.compileShader(s)
        gl.attachShader(p, s)
      }
      gl.linkProgram(p)
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(String(gl.getProgramInfoLog(p)).slice(0, 150))
      gl.useProgram(p)
      return p
    }
    const target = (w, h, samples = 0, format = gl.RGBA8) => {
      const rb = gl.createRenderbuffer()
      gl.bindRenderbuffer(gl.RENDERBUFFER, rb)
      if (samples) gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, format, w, h)
      else gl.renderbufferStorage(gl.RENDERBUFFER, format, w, h)
      const fb = gl.createFramebuffer()
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb)
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, rb)
      gl.viewport(0, 0, w, h)
      return fb
    }
    const read = (w, h) => {
      const px = new Uint8Array(w * h * 4)
      gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, px)
      return px
    }
    // the exact bits of a float the shader computes for each pixel P
    const floats = (w, h, body) => {
      target(w, h)
      program(`#version 300 es
precision highp float; precision highp int; precision highp sampler2D; uniform sampler2D t; out vec4 c;
void main() { ivec2 P = ivec2(gl_FragCoord.xy); float x = float(P.x), y = 0.0; ${body}
uint b = floatBitsToUint(y); c = vec4(float(b & 255u), float((b >> 8) & 255u), float((b >> 16) & 255u), float(b >> 24)) / 255.0; }`)
      gl.drawArrays(gl.TRIANGLES, 0, 3)
      return b64(read(w, h))
    }
    const texture = (min, mag = gl.LINEAR) => {
      gl.bindTexture(gl.TEXTURE_2D, gl.createTexture())
      for (const [k, v] of [
        ['TEXTURE_MIN_FILTER', min],
        ['TEXTURE_MAG_FILTER', mag],
        ['TEXTURE_WRAP_S', gl.CLAMP_TO_EDGE],
        ['TEXTURE_WRAP_T', gl.CLAMP_TO_EDGE],
      ])
        gl.texParameteri(gl.TEXTURE_2D, gl[k], v)
    }
    const only = (channel) => Uint8Array.from({ length: channel.length / 4 }, (_, i) => channel[i * 4])
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1)
    gl.pixelStorei(gl.PACK_ALIGNMENT, 1)
    out = {}
    // a step the driver refuses is named; the others stay
    const errors = {}
    const checked = (step) => {
      const e = gl.getError()
      if (e) errors[step] = e
    }

    // the weight between two texels, 0 and 1: 256 places of one sixteenth of the way, then the whole way
    texture(gl.LINEAR)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.R16F, 2, 1, 0, gl.RED, gl.FLOAT, new Float32Array([0, 1]))
    out.weight_fine = floats(256, 1, 'y = textureLod(t, vec2(0.25 + (0.25 + (x + 0.5) / 4096.0) * 0.5, 0.5), 0.0).r;')
    out.weight = floats(256, 1, 'y = textureLod(t, vec2(0.25 + (x + 0.5) / 512.0, 0.5), 0.0).r;')
    texture(gl.LINEAR)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, 2, 1, 0, gl.RED, gl.UNSIGNED_BYTE, new Uint8Array([20, 241]))
    out.weight_8bit = floats(256, 1, 'y = textureLod(t, vec2(0.25 + (x + 0.5) / 512.0, 0.5), 0.0).r;')
    checked('weight')

    // where the nearest texel changes: 256 places around the middle of two
    texture(gl.NEAREST, gl.NEAREST)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.R16F, 2, 1, 0, gl.RED, gl.FLOAT, new Float32Array([0, 1]))
    out.nearest = floats(256, 1, 'y = textureLod(t, vec2(0.5 + (x - 127.5) / 65536.0, 0.5), 0.0).r;')

    // the mip level: each level of the texture holds its own number
    const levels = (anisotropy, min = gl.LINEAR_MIPMAP_LINEAR) => {
      texture(min)
      for (let l = 0; l < 9; l++) gl.texImage2D(gl.TEXTURE_2D, l, gl.R16F, 256 >> l, 256 >> l, 0, gl.RED, gl.FLOAT, new Float32Array((256 >> l) ** 2).fill(l))
      if (anisotropy) gl.texParameterf(gl.TEXTURE_2D, anisotropy.TEXTURE_MAX_ANISOTROPY_EXT, 16)
    }
    levels()
    out.level_fine = floats(256, 1, 'y = textureLod(t, vec2(0.5), 2.25 + (x + 0.5) / 4096.0).r;')
    out.level = floats(256, 1, 'y = textureLod(t, vec2(0.5), 2.0 + (x + 0.5) / 256.0).r;')
    // of a square footprint of 1 to 16 texels, of one turned by 0 to 90 degrees, of one stretched, of one sheared
    out.level_scale = floats(256, 1, 'float s = exp2(x / 64.0) / 256.0; y = textureGrad(t, vec2(0.5), vec2(s, 0.0), vec2(0.0, s)).r;')
// the same from a pixel's neighbours, with the shift a 2D canvas adds to keep a smaller copy sharp
    out.level_bias = floats(256, 2, 'float s = exp2(floor(x / 2.0) / 32.0); vec2 q = gl_FragCoord.xy - vec2(P / 2 * 2); y = texture(t, vec2(0.5) + q * s / 256.0, -0.475).r;')
    out.level_turn = floats(64, 1, 'float a = x * 0.0245436926; y = textureGrad(t, vec2(0.5), vec2(cos(a), sin(a)) * 0.025, vec2(-sin(a), cos(a)) * 0.025).r;')
    out.level_stretch = floats(64, 1, 'y = textureGrad(t, vec2(0.5), vec2(0.025, 0.0), vec2(0.0, 0.025 * (1.0 - x / 64.0))).r;')
    out.level_shear = floats(64, 1, 'y = textureGrad(t, vec2(0.5), vec2(0.025, 0.0), vec2(0.025 * x / 64.0, 0.025)).r;')
    checked('level')
    levels(null, gl.NEAREST_MIPMAP_NEAREST)
    out.level_nearest = floats(256, 1, 'y = textureLod(t, vec2(0.5), 0.5 + (x - 127.5) / 4096.0).r;')
    const anisotropy = gl.getExtension('EXT_texture_filter_anisotropic')
    if (anisotropy) {
      levels(anisotropy)
      out.level_anisotropic = floats(64, 2, 'float s = exp2(x / 12.8) / 256.0; y = P.y == 0 ? textureGrad(t, vec2(0.5), vec2(s, 0.0), vec2(0.0, 1.0 / 256.0)).r : textureGrad(t, vec2(0.5), vec2(s, s) * 0.7071, vec2(-1.0, 1.0) * 0.0110485).r;')
    }

    // the smaller copies the driver makes of an image: even and odd sizes, sRGB
    const noise = (n) => Uint8Array.from({ length: n }, (_, i) => ((i * 7919) ^ (i >> 5)) & 255)
    const copies = (w, h, format, read_) => {
      texture(gl.LINEAR_MIPMAP_LINEAR)
      gl.texImage2D(gl.TEXTURE_2D, 0, format, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, noise(w * h * 4))
      gl.generateMipmap(gl.TEXTURE_2D)
      const t = gl.getParameter(gl.TEXTURE_BINDING_2D)
      gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer())
      return read_.map((l) => {
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, l)
        return b64(read(w >> l, h >> l))
      })
    }
    out.copies = copies(32, 32, gl.RGBA8, [1, 2, 3])
    out.copies_odd = copies(37, 21, gl.RGBA8, [1, 2])
    out.copies_srgb = copies(16, 16, gl.SRGB8_ALPHA8, [1])
    checked('copies')

    // blending into 8 bits: 64 colours by 32 opacities over three backgrounds
    const blended = (from, to) => {
      target(64, 32)
      gl.clearColor(37 / 255, 128 / 255, 219 / 255, 1)
      gl.clear(gl.COLOR_BUFFER_BIT)
      program(`#version 300 es
precision highp float; out vec4 c;
void main() { float v = (gl_FragCoord.x - 0.5) * 4.0 / 255.0, a = (gl_FragCoord.y - 0.5) * 8.0 / 255.0; c = vec4(vec3(v)${from === 'ONE' ? ' * a' : ''}, a); }`)
      gl.enable(gl.BLEND)
      gl.blendFunc(gl[from], gl[to])
      gl.drawArrays(gl.TRIANGLES, 0, 3)
      gl.disable(gl.BLEND)
      return b64(read(64, 32))
    }
    out.blend = { over: blended('SRC_ALPHA', 'ONE_MINUS_SRC_ALPHA'), premultiplied: blended('ONE', 'ONE_MINUS_SRC_ALPHA'), multiply: blended('DST_COLOR', 'ONE_MINUS_SRC_ALPHA') }
    checked('blend')

    // where a shader's value becomes the next 8-bit step: the first of 256 places from 0.4375 to 0.5625 of a step
    const steps = () => {
      target(256, 64)
      program(`#version 300 es
precision highp float; out vec4 c;
void main() { ivec2 P = ivec2(gl_FragCoord.xy); c = vec4((float(P.y * 4) + 0.4375 + float(P.x) / 2048.0) / 255.0); }`)
      gl.drawArrays(gl.TRIANGLES, 0, 3)
      const v = only(read(256, 64))
      return Array.from({ length: 64 }, (_, row) => {
        const r = v.subarray(row * 256, row * 256 + 256)
        const i = r.findIndex((q) => q !== r[0])
        return i < 0 ? [r[0]] : [r[0], i]
      })
    }
    out.rounding = steps()
    checked('rounding')

    // a pixel's samples: the share a half-plane covers as its edge moves over the pixel in 64 steps, along x, y and x + y
    out.samples = {}
    for (const n of gl.getInternalformatParameter(gl.RENDERBUFFER, gl.RGBA8, gl.SAMPLES)) {
      const from = target(64, 3, n)
      gl.clearColor(0, 0, 0, 0)
      gl.clear(gl.COLOR_BUFFER_BIT)
      const p = program(
        '#version 300 es\nprecision highp float; out vec4 c; void main() { c = vec4(1.0); }',
        `#version 300 es
uniform vec2 at; uniform float edge; uniform int dir;
void main() { int i = gl_VertexID; vec2 q = vec2(i == 2 ? 16.0 : edge, i == 0 ? -16.0 : i == 1 ? 16.0 : 0.0);
if (dir == 1) q = q.yx;
if (dir == 2) q = i == 2 ? vec2(16.0) : i == 0 ? vec2(edge + 16.0, -16.0) : vec2(edge - 16.0, 16.0);
gl_Position = vec4((at + q) / vec2(64.0, 3.0) * 2.0 - 1.0, 0.0, 1.0); }`,
      )
      const [at, edge, dir] = ['at', 'edge', 'dir'].map((k) => gl.getUniformLocation(p, k))
      gl.enable(gl.SCISSOR_TEST)
      for (let d = 0; d < 3; d++)
        for (let i = 0; i < 64; i++) {
          gl.scissor(i, d, 1, 1)
          gl.uniform2f(at, i, d)
          gl.uniform1f(edge, (i / 64) * (d === 2 ? 2 : 1))
          gl.uniform1i(dir, d)
          gl.drawArrays(gl.TRIANGLES, 0, 3)
        }
      gl.disable(gl.SCISSOR_TEST)
      const to = target(64, 3)
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, from)
      gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, to)
      gl.blitFramebuffer(0, 0, 64, 3, 0, 0, 64, 3, gl.COLOR_BUFFER_BIT, gl.NEAREST)
      gl.bindFramebuffer(gl.FRAMEBUFFER, to)
      out.samples[n] = b64(only(read(64, 3)))
      checked(`samples ${n}`)
    }
    // the samples an opacity turns on, over four rows of 64 opacities
    const coverage = target(64, 4, 4)
    gl.clearColor(0, 0, 0, 0)
    gl.clear(gl.COLOR_BUFFER_BIT)
    program('#version 300 es\nprecision highp float; out vec4 c; void main() { c = vec4(1.0, 1.0, 1.0, gl_FragCoord.x / 64.0); }')
    gl.enable(gl.SAMPLE_ALPHA_TO_COVERAGE)
    gl.drawArrays(gl.TRIANGLES, 0, 3)
    gl.disable(gl.SAMPLE_ALPHA_TO_COVERAGE)
    const covered = target(64, 4)
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, coverage)
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, covered)
    gl.blitFramebuffer(0, 0, 64, 4, 0, 0, 64, 4, gl.COLOR_BUFFER_BIT, gl.NEAREST)
    gl.bindFramebuffer(gl.FRAMEBUFFER, covered)
    out.alpha_to_coverage = b64(only(read(64, 4)))
    checked('alpha_to_coverage')

    // the pixels of a slanted line
    target(16, 16)
    gl.clear(gl.COLOR_BUFFER_BIT)
    program(
      '#version 300 es\nprecision highp float; out vec4 c; void main() { c = vec4(1.0); }',
      '#version 300 es\nvoid main() { gl_Position = vec4((gl_VertexID == 0 ? vec2(1.3, 2.6) : vec2(13.7, 9.2)) / 8.0 - 1.0, 0.0, 1.0); }',
    )
    gl.drawArrays(gl.LINES, 0, 2)
    out.line = Array.from({ length: 16 }, (_, y) => only(read(16, 16)).subarray(y * 16, y * 16 + 16).reduce((n, v, x) => n | (v ? 1 << x : 0), 0))
    checked('line')

    // a value carried across a triangle whose corners are on no pixel, without and with perspective
    target(64, 2)
    program(
      `#version 300 es
precision highp float; precision highp int; in float v; out vec4 c;
void main() { uint b = floatBitsToUint(v); c = vec4(float(b & 255u), float((b >> 8) & 255u), float((b >> 16) & 255u), float(b >> 24)) / 255.0; }`,
      `#version 300 es
out float v;
void main() { int i = gl_VertexID % 3; float w = gl_VertexID < 3 ? 1.0 : 1.0 + float(i) * 0.37; float row = gl_VertexID < 3 ? 0.0 : 1.0;
vec2 q = i == 0 ? vec2(-3.3, -5.7) : i == 1 ? vec2(133.1, -2.9) : vec2(-4.7, 9.3);
v = i == 0 ? 0.1 : i == 1 ? 1.3 : -0.7; gl_Position = vec4((q / vec2(64.0, 2.0) * 2.0 - 1.0) * w, 0.0, w); }`,
    )
    gl.enable(gl.SCISSOR_TEST)
    for (const row of [0, 1]) {
      gl.scissor(0, row, 64, 1)
      gl.drawArrays(gl.TRIANGLES, row * 3, 3)
    }
    gl.disable(gl.SCISSOR_TEST)
    out.varying = b64(read(64, 2))
    checked('varying')

    // the tables: an 8-bit value as a float, an sRGB value as a linear one, a linear value written as sRGB
    const ramp = Uint8Array.from({ length: 1024 }, (_, i) => i >> 2)
    texture(gl.NEAREST, gl.NEAREST)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 256, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, ramp)
    out.unorm = floats(256, 1, 'y = texelFetch(t, ivec2(P.x, 0), 0).r;')
    texture(gl.NEAREST, gl.NEAREST)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.SRGB8_ALPHA8, 256, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, ramp)
    out.srgb = floats(256, 1, 'y = texelFetch(t, ivec2(P.x, 0), 0).r;')
    target(256, 4, 0, gl.SRGB8_ALPHA8)
    program('#version 300 es\nprecision highp float; out vec4 c; void main() { float v = (gl_FragCoord.x - 0.5 + (gl_FragCoord.y - 0.5) * 256.0) / 1023.0; c = vec4(v * v, v * v, v * v, 1.0); }')
    gl.drawArrays(gl.TRIANGLES, 0, 3)
    out.srgb_written = b64(only(read(256, 4)))
    checked('tables')

    if (gl.isContextLost()) throw new Error('the context was lost')
    if (Object.keys(errors).length) out.gl_errors = errors
    return { bytes: JSON.stringify(out).length, ...(await packed(JSON.stringify(out))) }
  } catch (e) {
    const stopped = String(e).slice(0, 200)
    // a lost context would leave the zeros of new arrays
    if (!out || !Object.keys(out).length || gl.isContextLost()) return { error: stopped }
    out.stopped = stopped
    return { bytes: JSON.stringify(out).length, ...(await packed(JSON.stringify(out))) }
  } finally {
    if (gl) {
      const l = gl.getExtension('WEBGL_lose_context')
      if (l) l.loseContext()
    }
  }
}
