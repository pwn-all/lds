// The processor and the engine's arithmetic: what the hardware does, whatever the browser says of it.
import { errText, inWorker, limit, sleep, tryv } from './util.js'

/** Per-core speed: chunk times of one worker alone, then of hardwareConcurrency workers at once, raw. */
export async function coreTimes() {
  const hc = Math.min(navigator.hardwareConcurrency || 4, 32)
  const most = Math.min(Math.max(2 * hc, 12), 48) // Safari tells 4 or 8 whatever the chip has: more workers than that find the rest
  const src = `onmessage = (e) => { const n = e.data[0], end = performance.now() + e.data[1], out = []
    let x = 1, t = performance.now()
    while (t < end) { for (let i = 0; i < n; i++) x = (x + Math.imul(x ^ i, 2654435761)) | 0; const u = performance.now(); out.push(Math.round((u - t) * 10) / 10); t = u }
    postMessage([out, x]) }`
  const url = URL.createObjectURL(new Blob([src], { type: 'text/javascript' }))
  const pool = []
  // each worker's chunk times, or null for one that failed; a rejection when one never answers
  const run = (ws, n, ms) =>
    limit(
      Promise.all(
        ws.map(
          (w) =>
            new Promise((r) => {
              w.onmessage = (e) => r(e.data[0])
              w.onerror = () => r(null)
              w.postMessage([n, ms])
            }),
        ),
      ),
      ms + 5000,
    )
  try {
    while (pool.length < most) pool.push(new Worker(url))
    await run(pool, 1e5, 40) // JIT warm-up
    let n = 1e5
    for (let i = 0; i < 12; i++) {
      // a chunk of about 10 ms alone: ten steps of Safari's and Firefox's 1 ms timer
      const [c] = await run(pool.slice(0, 1), n, 30)
      if (!c || !c.length) throw new Error('the worker gave no time') // no time is not a time of 0: n would grow without end
      const m = [...c].sort((a, b) => a - b)[c.length >> 1]
      if (m >= 8 || n >= 2e8) break
      n = Math.min(2e8, Math.round(n * Math.min(8, 10 / Math.max(m, 1.25))))
    }
    const single = await run(pool.slice(0, 1), n, 300)
    const loaded = await run(pool.slice(0, hc), n, 500)
    const over = await run(pool, n, 500)
    // units of work per ms, against one worker's: how many cores of that speed the machine gave
    const speed = (rows) => rows.reduce((s, r) => s + (r && r.length ? r.length / r.reduce((a, b) => a + b, 0) : 0), 0)
    const one = speed(single)
    return {
      hc,
      n,
      single: single[0],
      loaded,
      over,
      cores_loaded: one ? Math.round((speed(loaded) / one) * 100) / 100 : null,
      cores_over: one ? Math.round((speed(over) / one) * 100) / 100 : null,
    }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    for (const w of pool) w.terminate()
    URL.revokeObjectURL(url)
  }
}

/** Memory hierarchy: ns per dependent load over working sets of 4 KiB to 64 MiB (one load per 64-byte line), and over
 *  pages (one load per 4 KiB + 64 B) for the TLB; three rounds each, raw. */
export async function memoryCurve() {
  const body = () => {
    const LINES = [
      4, 8, 16, 24, 32, 40, 48, 64, 96, 128, 160, 192, 256, 384, 512, 768, 1024, 1536, 2048, 3072, 4096, 6144, 8192, 12288, 16384, 24576, 32768,
      65536,
    ]
    const PAGES = [8, 16, 32, 48, 64, 96, 128, 192, 256, 512, 1024, 2048, 3072]
    const a = new Int32Array(1 << 24)
    let seed = 0x2545f491
    const rnd = (n) => {
      seed ^= seed << 13
      seed ^= seed >>> 17
      seed ^= seed << 5
      return (seed >>> 0) % n
    }
    const chain = (count, stride) => {
      // one random cycle (Sattolo) through `count` slots, `stride` ints apart
      const p = new Int32Array(count)
      for (let i = 0; i < count; i++) p[i] = i
      for (let i = count - 1; i > 0; i--) {
        const j = rnd(i)
        const t = p[i]
        p[i] = p[j]
        p[j] = t
      }
      for (let i = 0; i < count; i++) a[p[i] * stride] = p[(i + 1) % count] * stride
    }
    const walk = (i, n) => {
      for (let k = 0; k < n; k++) {
        i = a[i]
        i = a[i]
        i = a[i]
        i = a[i]
        i = a[i]
        i = a[i]
        i = a[i]
        i = a[i]
      }
      return i
    }
    const t00 = performance.now()
    let at = 0
    const measure = (count) => {
      const out = []
      at = walk(0, Math.min(count, 1 << 17) >> 2) // touch it once
      for (let r = 0; r < 3; r++) {
        let n = 0
        const t0 = performance.now()
        let t1 = t0
        while (t1 - t0 < 6) {
          at = walk(at, 2048)
          n += 16384
          t1 = performance.now()
        }
        out.push(Math.round(((t1 - t0) * 1e8) / n) / 100)
      }
      return out
    }
    for (let i = 0; i < 40; i++) {
      chain(64, 16)
      at = walk(0, 2048)
    }
    const lines = {},
      pages = {}
    for (const kb of LINES) {
      if (performance.now() - t00 > 5000) break
      chain(kb * 16, 16)
      lines[kb] = measure(kb * 16)
    }
    for (const n of PAGES) {
      if (performance.now() - t00 > 6000) break
      chain(n, 1040)
      pages[n] = measure(n)
    }
    postMessage({ lines, pages, ms: Math.round(performance.now() - t00), sink: at & 1 })
  }
  let w, url
  try {
    url = URL.createObjectURL(new Blob([`(${body})()`], { type: 'text/javascript' }))
    w = new Worker(url)
    return await new Promise((r) => {
      w.onmessage = (e) => r(e.data)
      w.onerror = (e) => r({ error: String(e.message) })
      setTimeout(() => r({ error: 'timeout' }), 12000)
    })
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (w) w.terminate()
    if (url) URL.revokeObjectURL(url)
  }
}

/** Instruction costs: ns per step of dependent chains (their ratios do not depend on the clock rate), five rounds, raw. */
export async function instructionCosts() {
  const body = () => {
    const N = 4096
    const ops = {
      iadd: (n, s) => {
        let x = s | 0
        const y = (s + 3) | 0
        for (let i = 0; i < n; i++) {
          x = (x + y) | 0
          x = (x ^ i) | 0
          x = (x + y) | 0
          x = (x ^ i) | 0
          x = (x + y) | 0
          x = (x ^ i) | 0
          x = (x + y) | 0
          x = (x ^ i) | 0
        }
        return x
      },
      imul: (n, s) => {
        let x = s | 1
        const y = (s | 1) + 2
        for (let i = 0; i < n; i++) {
          x = Math.imul(x, y)
          x = Math.imul(x, y)
          x = Math.imul(x, y)
          x = Math.imul(x, y)
          x = Math.imul(x, y)
          x = Math.imul(x, y)
          x = Math.imul(x, y)
          x = Math.imul(x, y)
        }
        return x
      },
      idiv: (n, s) => {
        let x = s | 1
        const y = 2147483000 - s
        for (let i = 0; i < n; i++) {
          x = (y / (x | 1)) | 0
          x = (y / (x | 1)) | 0
          x = (y / (x | 1)) | 0
          x = (y / (x | 1)) | 0
          x = (y / (x | 1)) | 0
          x = (y / (x | 1)) | 0
          x = (y / (x | 1)) | 0
          x = (y / (x | 1)) | 0
        }
        return x
      },
      fadd: (n, s) => {
        let x = s + 0.5
        const y = 1.25 + s
        for (let i = 0; i < n; i++) {
          x = x + y
          x = x - y
          x = x + y
          x = x - y
          x = x + y
          x = x - y
          x = x + y
          x = x - y
        }
        return x
      },
      fmul: (n, s) => {
        let x = s + 1.5
        const y = 1.0000000001 + s,
          z = 0.9999999999 - s
        for (let i = 0; i < n; i++) {
          x = x * y
          x = x * z
          x = x * y
          x = x * z
          x = x * y
          x = x * z
          x = x * y
          x = x * z
        }
        return x
      },
      fdiv: (n, s) => {
        let x = s + 1.5
        const y = 3.3 + s
        for (let i = 0; i < n; i++) {
          x = y / x
          x = y / x
          x = y / x
          x = y / x
          x = y / x
          x = y / x
          x = y / x
          x = y / x
        }
        return x
      },
      fsqrt: (n, s) => {
        let x = s + 1.5
        for (let i = 0; i < n; i++) {
          x = Math.sqrt(x)
          x = Math.sqrt(x)
          x = Math.sqrt(x)
          x = Math.sqrt(x)
          x = Math.sqrt(x)
          x = Math.sqrt(x)
          x = Math.sqrt(x)
          x = Math.sqrt(x) + 1.7
        }
        return x
      },
      // subnormal results: x86 cores take a microcode assist or an extra pass, ARM cores none
      denormal: (n, s) => {
        let x = 1e-310 + s
        const h = 0.5 + s,
          y = 3e-310 + s
        for (let i = 0; i < n; i++) {
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
        }
        return x
      },
      normal: (n, s) => {
        let x = 1e-3 + s
        const h = 0.5 + s,
          y = 3e-3 + s
        for (let i = 0; i < n; i++) {
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
          x = x * h + y
        }
        return x
      },
    }
    const bits = new Uint8Array(1 << 16),
      flat = new Uint8Array(1 << 16)
    let seed = 0x1234567
    for (let i = 0; i < bits.length; i++) {
      seed ^= seed << 13
      seed ^= seed >>> 17
      seed ^= seed << 5
      bits[i] = (seed >>> 9) & 1
    }
    const branchy = (d) => (n, s) => {
      let x = s | 0
      for (let i = 0; i < n * 8; i++) {
        if (d[(i + x) & 65535 & ~s]) x = (Math.imul(x, 5) + 1) | 0
        else x = ((x ^ 0x55) + 3) | 0
      }
      return x
    }
    ops.branch_random = branchy(bits)
    ops.branch_same = branchy(flat)
    let sink = 0
    const out = {}
    const t00 = performance.now()
    for (const f of Object.values(ops)) {
      const t = performance.now()
      while (performance.now() - t < 6) sink += f(N, 0)
    }
    for (const [k, f] of Object.entries(ops)) {
      out[k] = []
      for (let r = 0; r < 5 && performance.now() - t00 < 3000; r++) {
        let n = 0
        const t0 = performance.now()
        let t1 = t0
        while (t1 - t0 < 5) {
          sink += f(N, 0)
          n += N * 8
          t1 = performance.now()
        }
        out[k].push(Math.round(((t1 - t0) * 1e9) / n) / 1000)
      }
    }
    postMessage({ ns: out, ms: Math.round(performance.now() - t00), sink: sink === 0 })
  }
  let w, url
  try {
    url = URL.createObjectURL(new Blob([`(${body})()`], { type: 'text/javascript' }))
    w = new Worker(url)
    return await new Promise((r) => {
      w.onmessage = (e) => r(e.data)
      w.onerror = (e) => r({ error: String(e.message) })
      setTimeout(() => r({ error: 'timeout' }), 8000)
    })
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (w) w.terminate()
    if (url) URL.revokeObjectURL(url)
  }
}

/** Relaxed SIMD results and NaN bits from instruction-set.js (its own CSP allows WebAssembly, the page's does not): an
 *  ARM and an x86 processor answer differently, whatever the browser says of itself. */
export async function instructionSet(url) {
  let w
  try {
    w = new Worker(url)
    return await new Promise((r) => {
      w.onmessage = (e) => r(e.data)
      w.onerror = (e) => r({ error: String(e.message || 'worker error') })
      setTimeout(() => r({ error: 'timeout' }), 4000)
      w.postMessage(0)
    })
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (w) w.terminate()
  }
}

/** Math.* over 64 inputs per function, the low 32 bits of each double (JavaScriptCore calls the OS's libm: one input per function, as
 *  cpu.math has, can agree by chance). */
export async function mathBits() {
  const N = 64,
    M = Math
  const F = {
    acos: (i) => M.acos(i / 32 - 0.99),
    acosh: (i) => M.acosh(1.01 + i * 0.77),
    asin: (i) => M.asin(i / 32 - 0.99),
    asinh: (i) => M.asinh(i * 0.83 - 20),
    atan: (i) => M.atan(i * 0.31 - 9),
    atanh: (i) => M.atanh(i / 32 - 0.99),
    atan2: (i) => M.atan2(i * 0.7 - 20, 3.3),
    cbrt: (i) => M.cbrt(i * 7.7 + 0.1),
    cos: (i) => M.cos(i * 1.37 - 40),
    cosh: (i) => M.cosh(i * 0.31 - 9),
    exp: (i) => M.exp(i * 0.71 - 20),
    expm1: (i) => M.expm1(i * 0.11 - 3),
    hypot: (i) => M.hypot(i * 1.1, 4.2, 5.3),
    log: (i) => M.log(i * 3.3 + 0.01),
    log10: (i) => M.log10(i * 3.3 + 0.01),
    log1p: (i) => M.log1p(i * 0.13),
    log2: (i) => M.log2(i * 3.3 + 0.01),
    pow: (i) => M.pow(i * 0.7 + 0.1, 3.7),
    sin: (i) => M.sin(i * 1.37 - 40),
    sinh: (i) => M.sinh(i * 0.31 - 9),
    tan: (i) => M.tan(i * 1.37 - 40),
    tanh: (i) => M.tanh(i * 0.09 - 3),
  }
  const d = new Float64Array(1),
    u = new Uint32Array(d.buffer),
    out = {}
  for (const [k, f] of Object.entries(F)) {
    const b = new Uint32Array(N)
    for (let i = 0; i < N; i++) {
      d[0] = f(i)
      b[i] = u[0]
    }
    out[k] = btoa(String.fromCharCode(...new Uint8Array(b.buffer)))
  }
  return out
}

/** The low two bits of Math.* over 8192 inputs per function: enough to tell which results a maths library rounds another
 *  way, and by which formula. */
export async function mathDense() {
  const N = 8192,
    M = Math
  const half = (i, near, far) => (i < N / 2 ? near(i - N / 4) : far(i - (N * 3) / 4))
  const F = {
    acos: (i) => M.acos((i - 4096) / 4097),
    acosh: (i) => M.acosh(1 + i / 512),
    asin: (i) => M.asin((i - 4096) / 4097),
    asinh: (i) => M.asinh((i - 4096) / 512),
    atan: (i) => M.atan(half(i, (k) => k / 1500, (k) => k * 0.043)),
    atanh: (i) => M.atanh((i - 4096) / 4097),
    atan2: (i) => M.atan2((i - 4096) * 0.01, 1.7),
    cbrt: (i) => M.cbrt(half(i, (k) => 4.5 + k / 586, (k) => k * 977.3)),
    cos: (i) => M.cos(half(i, (k) => k / 2600, (k) => k * 0.0371)),
    cosh: (i) => M.cosh((i - 4096) / 1024),
    exp: (i) => M.exp((i - 4096) / 512),
    expm1: (i) => M.expm1((i - 4096) / 2048),
    hypot: (i) => M.hypot((i - 4096) * 0.37, 4.2),
    log: (i) => M.log(half(i, (k) => 1.1 + k / 2100, (k) => 800 + k * 0.37)),
    log10: (i) => M.log10(half(i, (k) => 1.1 + k / 2100, (k) => 800 + k * 0.37)),
    log1p: (i) => M.log1p((i - 2048) / 4096),
    log2: (i) => M.log2(half(i, (k) => 1.1 + k / 2100, (k) => 800 + k * 0.37)),
    pow: (i) => M.pow(0.5 + i / 5461, 3.7),
    sin: (i) => M.sin(half(i, (k) => k / 2600, (k) => k * 0.0371)),
    sinh: (i) => M.sinh((i - 4096) / 1024),
    tan: (i) => M.tan(half(i, (k) => k / 2600, (k) => k * 0.0371)),
    tanh: (i) => M.tanh((i - 4096) / 1024),
  }
  const d = new Float64Array(1),
    u = new Uint32Array(d.buffer),
    out = {}
  for (const [k, f] of Object.entries(F)) {
    const b = new Uint8Array(N / 4)
    for (let i = 0; i < N; i++) {
      d[0] = f(i)
      b[i >> 2] |= (u[0] & 3) << ((i & 3) * 2)
    }
    out[k] = btoa(String.fromCharCode(...b))
    await sleep(0)
  }
  return out
}

/** The C library's exp, log, pow, hypot, sin, cos and tan through CSS calc(), as the difference from JavaScript's Math in units of
 *  2^-52 relative (Chromium: std:: functions of the platform's libm; V8's Math is its own fdlibm). */
export async function cssMath() {
  const el = document.createElement('div')
  try {
    if (!CSS.supports('flex-grow', 'calc(exp(1))')) return null
    document.body.append(el)
    const xs = [0.1234567, 0.5, 0.7853981, 1.1, 1.9, 2.718, 3.3, 4.56789, 6.1, 7.77, 9.81, 12.3456, 17.3, 23.99, 31.4159, 42.42]
    const F = {
      exp: ['exp(X)', Math.exp],
      log: ['log(X)', Math.log],
      pow: ['pow(X, 2.3)', (x) => Math.pow(x, 2.3)],
      pow_neg: ['pow(X, -1.7)', (x) => Math.pow(x, -1.7)],
      hypot: ['hypot(X, 1.7)', (x) => Math.hypot(x, 1.7)],
      sqrt: ['sqrt(X)', Math.sqrt],
      sin: ['sin(X)', Math.sin],
      cos: ['cos(X)', Math.cos],
      tan: ['tan(X)', Math.tan],
    }
    const out = {}
    for (const [k, [css, f]] of Object.entries(F)) {
      out[k] = xs.map((x) => {
        const want = f(x)
        el.style.flexGrow = ''
        // (F / want - 1) * 2^52 + 100000: a number property holds the small integer exactly
        el.style.flexGrow = `calc((${css.replace('X', String(x))} / ${want.toPrecision(17)} - 1) * 4503599627370496 + 100000)`
        const v = el.style.flexGrow === '' ? NaN : parseFloat(getComputedStyle(el).flexGrow)
        return Number.isFinite(v) ? Math.round((v - 100000) * 100) / 100 : null
      })
    }
    if (out.exp.some((v) => v === null || Math.abs(v) > 9e4)) return { calc: 'float32' } // Gecko: calc() has 24 bits, no libm digits to see
    return out
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    el.remove()
  }
}

/** Recursion depth of three frame shapes, three times each (the JIT tier changes a frame's size). Self-contained: a
 *  worker runs its text. */
function depths() {
  const out = { closure: [], plain: [], args8: [], message: '' }
  for (let r = 0; r < 3; r++) {
    let n = 0
    const a = () => {
      n++
      return 1 + a()
    }
    try {
      a()
    } catch (e) {
      out.message = String(e && e.message)
    }
    out.closure.push(n)
    n = 0
    const b = function b() {
      n++
      return 1 + b()
    }
    try {
      b()
    } catch {
      /* the stack's end */
    }
    out.plain.push(n)
    n = 0
    const c = function c(p, q, s, t, u, v, w, x) {
      n++
      const y = p + q,
        z = s + t,
        i = u + v,
        j = w + x
      return y + z + i + j + c(x, w, v, u, t, s, q, p)
    }
    try {
      c(1, 2, 3, 4, 5, 6, 7, 8)
    } catch {
      /* the stack's end */
    }
    out.args8.push(n)
  }
  return out
}

/** Limits that follow the build (32 or 64 bit, pointer compression) and the thread's stack. Nothing large is allocated:
 *  a string of ropes nobody reads, address space only for a resizable buffer. */
export async function engineLimits() {
  const out = {}
  out.string = tryv(() => {
    const pieces = ['ab']
    let error = null
    while (!error && pieces.length < 34) {
      try {
        pieces.push(pieces[pieces.length - 1] + pieces[pieces.length - 1])
      } catch (e) {
        error = errText(e)
      }
    }
    let all = ''
    for (const p of [...pieces.reverse(), 'a']) {
      try {
        all += p
      } catch {
        /* too long with this piece */
      }
    }
    return { max_length: all.length, error }
  })
  const refusal = (f) => {
    try {
      return f()
    } catch (e) {
      return errText(e)
    }
  }
  out.buffer = Object.fromEntries(
    [
      ['2^53-1', 2 ** 53 - 1],
      ['2^47', 2 ** 47],
      ['2^40', 2 ** 40],
    ].map(([k, n]) => [k, refusal(() => new ArrayBuffer(0, { maxByteLength: n }).maxByteLength ?? null)]),
  )
  out.resizable_log2 = tryv(() => {
    if (!('resizable' in ArrayBuffer.prototype)) return null
    const top = /Mobi|Android|iPhone|iPad/.test(navigator.userAgent) || navigator.maxTouchPoints > 1 ? 33 : 37
    let last = null
    for (let k = 24; k <= top; k++) {
      try {
        if (new ArrayBuffer(0, { maxByteLength: 2 ** k }).resizable) last = k
      } catch (e) {
        return [last, errText(e)]
      }
    }
    return [last, null]
  })
  out.typed_array = refusal(() => new Uint8Array(2 ** 53 - 1).length)
  out.array = refusal(() => new Array(2 ** 32).length)
  out.wasm_memory =
    typeof WebAssembly !== 'object'
      ? null
      : Object.fromEntries([
          ...[32768, 65536, 65537].map((maximum) => [maximum, refusal(() => new WebAssembly.Memory({ initial: 0, maximum }) && true)]),
          ['i64', refusal(() => new WebAssembly.Memory({ address: 'i64', initial: 0n, maximum: 2n ** 40n }) && true)],
        ])
  out.stack_page = tryv(depths)
  out.stack_worker = await inWorker(`() => { const depths = ${depths}; postMessage(depths()) }`, 4000).catch((e) => ({ error: errText(e) }))
  return out
}
