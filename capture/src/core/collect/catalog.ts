// Parameter catalog v1: every capture emits every name, with a non-available status when unread.
import type { Availability, Category, Json, Method, Observation } from '../types'

export const CATALOG = {
  platform: [
    'os_family', 'os_version', 'architecture', 'bitness', 'model', 'mobile', 'form_factors', 'navigator_platform',
    'vendor', 'user_agent',
    // collector 1.11.0: what public fingerprinting tools read and earlier collectors did not record
    'ua_data',
  ],
  cpu: [
    'logical_processors', 'device_memory_gb', 'model', 'timer_resolution_ms', 'wasm', 'wasm_simd', 'wasm_threads',
    'shared_array_buffer', 'math', 'nan_sign', 'libm_trig', 'js_engine',
    // collector 1.12.1: navigator.cpuPerformance
    'performance',
  ],
  gpu: [
    'webgl.available', 'webgl.version', 'webgl.glsl_version', 'webgl.vendor', 'webgl.renderer', 'webgl.unmasked_vendor',
    'webgl.unmasked_renderer', 'webgl.extensions', 'webgl.limits', 'webgl.precision', 'webgl2.available',
    'webgl2.version', 'webgl2.glsl_version', 'webgl2.extensions', 'webgl2.limits', 'webgl2.samples', 'webgpu.available',
    'webgpu.adapter', 'webgpu.features', 'webgpu.limits', 'backend', 'webgl.computed_precision', 'webgl.max_contexts',
    'webgl2.msaa_levels', 'webgl.translated_shader', 'webgl.dither', 'webgl.filtering', 'webgl.math',
    'webgpu.canvas_format', 'webgl.context_attributes', 'webgl.extension_parameters', 'webgpu.wgsl_features',
    // collector 1.14.0: every adapter and GPU per powerPreference (webgpu.adapters, webgl.power_preference)
    'webgpu.adapters', 'webgl.power_preference',
  ],
  display: [
    'screen_width', 'screen_height', 'avail_width', 'avail_height', 'inner_width', 'inner_height', 'outer_width',
    'outer_height', 'device_pixel_ratio', 'color_depth', 'pixel_depth', 'orientation', 'refresh_rate_hz', 'color_gamut',
    'dynamic_range', 'extended',
    // collector 1.3.0: where the available area and the window are, the screen's name, the toolbar
    'avail_left', 'avail_top', 'screen_x', 'screen_y', 'screen_label', 'screen_internal', 'viewport_units', 'orientation_angle', 'safe_area',
    'media_features',
    // collector 1.12.0: every screen of getScreenDetails() (window-management permission granted before the capture)
    'screens',
  ],
  audio: [
    'sample_rate', 'base_latency', 'output_latency', 'max_channel_count', 'channel_count', 'state', 'offline_render_hash',
    'offline_rates', 'output_devices', 'compressor_sum', 'noise', 'offline_render_masked', 'buffer_integrity',
  ],
  // collector 1.12.0: system_keywords, the CSS system font keywords (font: menu ...)
  // collector 1.20.0: by_name, the candidates found by name, also where Local Font Access gave the families
  fonts: ['method', 'complete', 'families', 'faces', 'candidates', 'coverage', 'preferences', 'system_keywords', 'by_name'],
  browser: [
    'family', 'version', 'engine', 'languages', 'language', 'timezone', 'locale', 'cookie_enabled', 'pdf_viewer',
    'max_touch_points', 'touch', 'pointer', 'hover', 'color_scheme', 'reduced_motion', 'storage_quota_mb',
    'product_sub', 'vendor_sub', 'oscpu', 'webdriver',
    // collector 1.3.0: every input's pointer and hover, a press on the page, the keyboard layout
    'any_pointer', 'any_hover', 'tap', 'keyboard_layout',
    // collector 1.11.0: what public fingerprinting tools read besides the window, and the network fingerprint from a
    // server echo when the capture server has one
    'navigator_extras', 'headless_inputs', 'worker_scopes', 'iframe_parity', 'timezone_engine',
    'tls_hello', 'http2', 'http_headers', 'tcp_syn', 'quic_hello',
  ],
  capabilities: [
    'apis', 'video_codecs', 'audio_codecs', 'media_decoding', 'answers', 'webrtc_ice',
    // collector 1.4.0: sensors, battery, link, media devices, voices, WebAuthn answers
    'sensors', 'battery', 'connection', 'media_devices', 'speech_voices', 'webauthn',
    // collector 1.5.0: media answers, EME, system colors and the platform's UI
    'media_caps', 'eme', 'system_colors', 'scrollbar', 'editing', 'window_chrome', 'barcode_formats', 'xr', 'js_heap',
    'intl', 'permissions', 'wheel',
    // collector 1.11.0: global keys, WebRTC codecs, Intl's output, storage flags
    'global_keys', 'webrtc_codecs', 'intl_output', 'storage_flags',
    // collector 1.11.2: Safari's -apple-system-* colors
    'apple_system_colors',
    // collector 1.13.0: media-type answers and their hash (collect/mediaTypes.ts); named mixvisit_mime before 1.19.0
    'media_type_answers',
  ],
  render: ['canvas_geometry', 'canvas_text', 'canvas_encoders', 'text_metrics', 'canvas_noise', 'canvas_cpu', 'dom_rects',
    'emoji_metrics', 'text_scripts',
    // collector 1.18.0: the engine's default form controls (UA stylesheet and theme)
    'form_controls'],
} as const satisfies Record<Category, readonly string[]>

export type Name<C extends Category> = (typeof CATALOG)[C][number]

/** An explicit reading; a probe may also return a bare value (available), undefined (unsupported) or null. */
export class Reading {
  constructor(
    readonly value: Json,
    readonly status: Availability,
    readonly note = '',
    readonly source?: string,
    readonly method?: Method,
  ) {}
}
export const ok = (value: Json, note = '', source?: string, method?: Method) =>
  new Reading(value, 'available', note, source, method)
export const none = (status: Exclude<Availability, 'available'>, note: string, source?: string) =>
  new Reading(null, status, note, source)

export interface Probe {
  source: string
  method: Method
  read: () => unknown
  timeoutMs?: number
}
export const probe = (source: string, read: () => unknown, method: Method = 'api', timeoutMs?: number): Probe => ({
  source, method, read, timeoutMs,
})
export type Probes<C extends Category> = Record<Name<C>, Probe>

export interface CollectOptions {
  /** queryLocalFonts() started inside a user gesture (or verify mode with the permission granted); null: probe only. */
  localFonts: Promise<unknown[]> | null
  /** What the user typed as the CPU model (stored as user_declared), or ''. */
  cpuModel: string
}

/** Run one probe in isolation: a throw or a timeout becomes status "error", never a lost observation. */
export async function observe(category: Category, name: string, p: Probe, timeoutMs = p.timeoutMs ?? 15000): Promise<Observation> {
  const base = { category, name, source: p.source, method: p.method }
  try {
    const v = await withTimeout(Promise.resolve().then(p.read), timeoutMs)
    if (v instanceof Reading) {
      return { ...base, value: v.value, status: v.status, note: v.note, source: v.source ?? p.source, method: v.method ?? p.method }
    }
    if (v === undefined) return { ...base, value: null, status: 'unsupported', note: 'not exposed by this browser' }
    if (v === null) return { ...base, value: null, status: 'unavailable', note: '' }
    return { ...base, value: v as Json, status: 'available', note: '' }
  } catch (e) {
    return { ...base, value: null, status: 'error', note: errText(e).slice(0, 500) }
  }
}

export function errText(e: unknown): string {
  try {
    return e instanceof Error ? `${e.name}: ${e.message}` : String(e)
  } catch {
    return 'Could not describe the thrown value'
  }
}

export function withTimeout<T>(p: Promise<T>, ms: number): Promise<T> {
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error(`timed out after ${ms} ms`)), ms)
    p.then(
      (v) => (clearTimeout(t), resolve(v)),
      (e: unknown) => (clearTimeout(t), reject(e)),
    )
  })
}

/** Memoise a (possibly async) computation shared by several probes. */
export function once<T>(fn: () => T): () => T {
  let done = false
  let v: T
  return () => {
    if (!done) {
      v = fn()
      done = true
    }
    return v
  }
}

const resets: (() => void)[] = []
/** once() for one capture run: newRun() forgets the value, so the next run reads afresh (its own workers, frames and
 *  requests; the capture app runs the collection three times). */
export function perRun<T>(fn: () => T): () => T {
  let f = once(fn)
  resets.push(() => (f = once(fn)))
  return () => f()
}
export function newRun(): void {
  for (const r of resets) r()
}

export const mq = (q: string) => matchMedia(q).matches
