import { errText, none, ok, probe, Reading } from './catalog'
import { sha256 } from './render'
import type { CollectOptions, Probes } from './catalog'
import type { Json } from '../types'

// Minimal modules from wasm-feature-detect: SIMD (i8x16.popcnt) and threads (shared memory + atomic op).
const WASM_MIN = [0, 97, 115, 109, 1, 0, 0, 0]
const WASM_SIMD = [...WASM_MIN, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 10, 1, 8, 0, 65, 0, 253, 15, 253, 98, 11]
const WASM_THREADS = [...WASM_MIN, 1, 4, 1, 96, 0, 0, 3, 2, 1, 0, 5, 4, 1, 3, 1, 1, 10, 11, 1, 9, 0, 65, 0, 254, 16, 2, 0, 26, 11]

function wasmValidates(bytes: number[]): boolean | undefined {
  if (typeof WebAssembly !== 'object') return undefined
  return WebAssembly.validate(new Uint8Array(bytes))
}

/** Smallest step between two distinct performance.now() readings over ~30 ms. */
export function timerResolution(): number {
  let last = performance.now()
  const end = last + 30
  let min = Infinity
  for (;;) {
    const t = performance.now()
    if (t !== last) {
      min = Math.min(min, t - last)
      last = t
      if (t > end) break
    }
  }
  return Math.round(min * 1e6) / 1e6
}

/** Fixed Math inputs (FingerprintJS' set and a few more): the engine's math library, not the CPU's speed. V8 has
 *  its own fdlibm port on every platform; JavaScriptCore calls the OS libm (Apple's, glibc). */
export function mathResults(): Record<string, number> {
  const M = Math
  return {
    acos: M.acos(0.123124234234234242), acosh: M.acosh(1e308), asin: M.asin(0.123124234234234242), asinh: M.asinh(1),
    atan: M.atan(0.5), atanh: M.atanh(0.5), atan2: M.atan2(0.5, -0.3), cbrt: M.cbrt(100), cos: M.cos(10.000000000123),
    cosh: M.cosh(1), exp: M.exp(1), expm1: M.expm1(1), hypot: M.hypot(3.1, 4.2, 5.3), log: M.log(7), log10: M.log10(7),
    log1p: M.log1p(10), log2: M.log2(7), pow: M.pow(M.PI, -100), sin: M.sin(-1e300), sinh: M.sinh(1),
    tan: M.tan(-1e300), tanh: M.tanh(1),
  }
}

/** The high byte of Infinity - Infinity stored as a float32 (FingerprintJS "architecture"): x86's default NaN has
 *  the sign bit set (255), ARM's does not (127). */
export function nanSign(): number {
  const f = new Float32Array(1)
  const u = new Uint8Array(f.buffer)
  f[0] = Infinity
  f[0] = f[0] - f[0]
  return u[3]!
}

/** DOMMatrix.rotate() at fixed angles in (0, 45) degrees: the C library's sin and cos (Chromium's gfx::SinCosDegrees;
 *  bionic, glibc and Apple's libm round differently), hashed. V8's Math is its own and does not show them. */
export async function libmTrig(): Promise<unknown> {
  if (typeof DOMMatrix !== 'function') return none('unsupported', 'no DOMMatrix')
  const values: number[] = []
  for (let k = 1; k <= 120; k++) {
    const m = new DOMMatrix().rotate(Math.round(37 * k) / 100)
    values.push(m.m12, m.m11)
  }
  return (await sha256(JSON.stringify(values))) ?? none('unavailable', 'crypto.subtle needs a secure context')
}

/** The engine's messages for standard errors (CreepJS's engine module, without eval: the LAN page's CSP has no
 *  unsafe-eval) and how deep a plain recursion goes before the stack overflows (once). JavaScriptCore quotes the
 *  failing expression, so each names globals only (a bundler renames locals); inputs come from JSON so none is folded. */
export function jsEngine(): Record<string, Json> {
  const [size, radix, open] = JSON.parse('[-1, 1000, "{"]') as [number, number, string]
  const message = (f: () => unknown) => {
    try {
      f()
      return null
    } catch (e) {
      return errText(e)
    }
  }
  type Missing = { lds: { bar: unknown } & (() => void) & number[] }
  const errors: Record<string, Json> = {
    null_property: message(() => (JSON.parse('null') as { bar: unknown }).bar),
    undefined_property: message(() => (JSON as unknown as Missing).lds.bar),
    undefined_call: message(() => (JSON as unknown as Missing).lds()),
    array_length: message(() => new Array(size)),
    to_string_radix: message(() => (1).toString(radix)),
    spread_undefined: message(() => [...(JSON as unknown as Missing).lds]),
    json_parse: message(() => JSON.parse(open)),
    symbol_to_string: message(() => String.prototype.concat.call('', Symbol('x') as unknown as string)),
    bigint_mix: message(() => (BigInt(1) as unknown as number) + size),
    uri_malformed: message(() => decodeURIComponent(open.replace('{', '%'))),
  }
  let depth = 0
  // 1 + dive(): no tail call, which JavaScriptCore (proper tail calls in strict code) would run forever
  const dive = (): number => (depth++, 1 + dive())
  const overflow = message(dive)
  return { errors, recursion_depth: depth, recursion_error: overflow }
}

export function probes(opts: CollectOptions): Probes<'cpu'> {
  return {
    logical_processors: probe('navigator.hardwareConcurrency', () => navigator.hardwareConcurrency),
    device_memory_gb: probe('navigator.deviceMemory', () => {
      const v = (navigator as unknown as { deviceMemory?: number }).deviceMemory
      if (v !== undefined) return v
      return none('unavailable', isSecureContext ? 'not exposed by this browser' : 'needs a secure context (https or file)')
    }),
    model: probe('', () =>
      opts.cpuModel.trim()
        ? new Reading(opts.cpuModel.trim(), 'user_declared', 'typed by the user, not confirmed', 'user input', 'user')
        : none('unavailable', 'browsers do not expose the CPU model; it is never inferred from speed'),
    ),
    timer_resolution_ms: probe('performance.now()', timerResolution, 'measurement'),
    wasm: probe('WebAssembly.validate', () => wasmValidates(WASM_MIN)),
    wasm_simd: probe('WebAssembly.validate (SIMD module)', () => wasmValidates(WASM_SIMD)),
    wasm_threads: probe('WebAssembly.validate (shared memory module)', () => {
      const v = wasmValidates(WASM_THREADS)
      return v === undefined || crossOriginIsolated
        ? v
        : ok(v, 'the module validates, but threads need a cross-origin isolated page (SharedArrayBuffer)')
    }),
    shared_array_buffer: probe('typeof SharedArrayBuffer', () =>
      ok(typeof SharedArrayBuffer === 'function', crossOriginIsolated ? '' : 'page is not cross-origin isolated'),
    ),
    math: probe('Math.* on fixed inputs', mathResults, 'measurement'),
    nan_sign: probe('Float32Array high byte of Infinity - Infinity', nanSign, 'measurement'),
    libm_trig: probe('DOMMatrix.rotate() m12, m11 at 120 angles → SHA-256', libmTrig, 'measurement'),
    js_engine: probe('standard error messages, maximum recursion depth', jsEngine, 'measurement'),
    // collector 1.12.1: Chrome's CPU class from the CPU model and thread count (cpu_performance.cc), 1 low .. 4 ultra
    performance: probe('navigator.cpuPerformance', () => {
      const v = (navigator as unknown as { cpuPerformance?: number }).cpuPerformance
      if (v !== undefined) return v
      return none('unavailable', isSecureContext ? 'not exposed by this browser' : 'needs a secure context (https or file)')
    }),
  }
}
