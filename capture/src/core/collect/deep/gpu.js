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
      ['RGBA4', 'RGBA', 'UNSIGNED_SHORT_4_4_4_4'],
      ['RGB5_A1', 'RGBA', 'UNSIGNED_SHORT_5_5_5_1'],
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
