// Device Lab documents shared by the capture page, the SPA and the backend (backend/lds/devicelab/schemas.py).

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json }

export const SNAPSHOT_FORMAT = 'lds.device-snapshot'
export const SCHEMA_VERSION = 1
// 1.1.0: render, cpu.math, cpu.nan_sign, audio.compressor_sum, audio.noise
// 1.2.0: gpu.webgl2.samples, gpu.webgl.max_contexts, capabilities.media_decoding
// 1.3.0: gpu.webgl.computed_precision
// 1.4.0: gpu.webgl2.msaa_levels
// 1.5.0: gpu.webgl.translated_shader, gpu.webgl.dither, gpu.webgl.filtering, gpu.webgl.math
// 1.6.0: gpu.webgpu.canvas_format, gpu.webgpu.adapter's subgroup_min_size and subgroup_max_size
// 1.7.0: render.canvas_cpu, cpu.libm_trig, fonts.coverage, font file SHA-256, audio.offline_render_masked
// 1.8.0: platform APIs and input, display, sensor, media and system probes (SC1–SC13)
// 1.9.0: ICE candidate types and Safari APIs, orientation and safe area (SD2, SD4–SD8)
// 1.10.0: ApplePaySession and canMakePayments(), the standard Picture-in-Picture API (SD8)
// 1.11.0: what public fingerprinting tools read: UA-CH raw, worker scopes (capture-sw.js), iframe and headless
//         inputs, engine errors, global keys, WebRTC codecs, Intl output, media features, DOM rects, emoji metrics,
//         font preferences, audio integrity, WebGL context and extension parameters, and the network echo
// 1.11.1: a third echo request, which finds the QUIC Initial the second one set off
// 1.11.2: capabilities.apple_system_colors, Safari's -apple-system-* colors (light and dark)
// 1.11.3: webgl.translated_shader names Metal's MSL msl (1.5.0-1.11.2 took its float4 for HLSL)
// 1.11.4: capabilities.speech_voices once the list settles (Chrome on macOS lists Google's voices before the Mac's)
// 1.11.5: capabilities.media_devices' groupId classes (each device's "group", no ids)
// 1.12.0: fonts.system_keywords (font: caption, icon, menu, message-box, small-caption, status-bar) and
//         display.screens (getScreenDetails().screens, with the window-management permission granted)
// 1.12.1: cpu.performance, navigator.cpuPerformance (Chrome's CPU class)
// 1.12.2: audio.output_latency once the context has rendered (earlier collectors read Chrome's 0 right after new
//         AudioContext())
// 1.13.0: capabilities.media_type_answers (mixvisit_mime before 1.19.0), 58 media types (canPlayType, MSE,
//         MediaRecorder) and their hash
// 1.13.1: capabilities.speech_voices settles only once the list has a local voice, else after 4 s (1.11.4-1.13.0
//         pages took Chrome on macOS's first list, Google's network voices only)
// 1.13.2: fonts.families also probes the other names Windows gives its fonts' files (weights, variable fonts' named
//         instances) and Windows 11's newer families; a verify run measures the session's own cameras and microphone
// 1.13.3: render.text_scripts, text_metrics' string measured run by run (Latin, digits, Cyrillic, Han, emoji) per
//         generic family: which script's fallback font differs (Android's cursive Cyrillic)
// 1.14.0: gpu.webgpu.adapters (requestAdapter() per powerPreference, featureLevel compatibility, forceFallbackAdapter)
//         and gpu.webgl.power_preference (a WebGL and WebGL2 context per powerPreference): a second GPU where a page
//         can reach one
// 1.15.0: capabilities.global_keys' window list leaves out array indices: the page's child frames of the moment (a
//         probe's frame made "0" appear in one run of three on real Chrome), not the browser's surface
// 1.16.0: font candidate "GB18030 Bitmap" (a bitmap-only family every Mac has)
// 1.16.1: font candidate "Devanagari MT" (Chrome's serif Devanagari on a Mac; it was missing, so no capture recorded it)
// 1.17.0: the editing probe's element at 16 px, so iOS does not zoom the page in to it (a real iPhone's innerWidth
//         read 16/15 narrower afterwards)
// 1.17.1: capabilities.global_keys' computed_style leaves out custom properties (--*): the capturing page's own
//         stylesheet (the public capture page's and the session page's differ), not the browser's
// 1.17.2: display.safe_area's auto reading with viewport-fit=auto set, whatever the page's own meta says (the public
//         capture page's had cover: its earlier captures read cover's insets as auto); that page's viewport
//         meta is the session page's
// 1.18.0: render.form_controls
// 1.19.0: capabilities.mixvisit_mime is named media_type_answers. The hardware and system detail (collect/deep/,
//         docs/DEEP.md), once per capture. On a clock of 1 ms a benchmark sample is the mean of enough repeats to fill
//         40 ms (its "repeats"). capabilities.webrtc_ice is read before the page asks for the camera (a granted camera
//         makes browsers show local addresses). An iPad that asks for desktop sites is a tablet
// 1.20.0: fonts.by_name (the names a page can use, also beside a Local Font Access list, which leaves some out);
//         fonts.candidates is always there
export const COLLECTOR_VERSION = '1.20.0'

export type Category = 'platform' | 'cpu' | 'gpu' | 'display' | 'audio' | 'fonts' | 'browser' | 'capabilities' | 'render'
export const CATEGORIES: Category[] = ['platform', 'cpu', 'gpu', 'display', 'audio', 'fonts', 'browser', 'capabilities', 'render']
export type Availability = 'available' | 'unavailable' | 'unsupported' | 'denied' | 'error' | 'user_declared'
export type Method = 'api' | 'measurement' | 'probe' | 'derived' | 'user'
export type DeviceType = 'desktop' | 'laptop' | 'phone' | 'tablet' | 'other'
export type PlatformName = 'windows' | 'macos' | 'linux' | 'android' | 'ios' | 'ipados' | 'chromeos' | 'other'
export type BenchCategory = 'cpu' | 'gpu' | 'audio' | 'runtime'
export type Stability = 'stable' | 'unstable' | 'failed' | 'skipped'

export interface Observation {
  category: Category
  name: string // ^[a-z0-9_]+(\.[a-z0-9_]+)*$
  value: Json
  status: Availability
  source: string // the API it came from, e.g. "navigator.hardwareConcurrency"
  method: Method
  note: string
}

export interface BenchStats {
  n: number
  median: number
  min: number
  max: number
  p95: number
  mean: number
  variance: number
  stdev: number
  cv: number
}

export interface BenchmarkResult {
  name: string // "<category>.<id>"
  version: number
  category: BenchCategory
  unit: 'ms'
  description: string
  timing: 'wall' | 'gpu_timer' | 'frame'
  warmup: number
  samples: number[]
  stats: BenchStats | null
  outliers: number[]
  stability: Stability
  correct: boolean | null
  check: Record<string, Json>
  error: string
  extra: Record<string, Json>
}

export interface MeasurementConditions {
  started_at: string
  finished_at: string | null
  visibility: string
  focused: boolean | null
  battery: Record<string, Json> | null
  timer_resolution_ms: number | null
  secure_context: boolean | null
  cross_origin_isolated: boolean | null
  hardware_concurrency: number | null
  user_note: string
  throttling_rate: number | null
}

export interface DeviceHint {
  name: string
  device_type: DeviceType
  platform: PlatformName
  description: string
}

export interface DeviceSnapshotDoc {
  format: typeof SNAPSHOT_FORMAT
  schema_version: 1
  collector_version: string
  captured_at: string
  device: DeviceHint
  consent: { accepted_at: string; categories: Category[]; benchmarks: boolean }
  conditions: MeasurementConditions
  observations: Observation[]
  benchmarks: BenchmarkResult[]
  errors: { collector: string; message: string }[]
}

// Benchmarks that run on the main thread, the only thread DevTools CPU throttling slows.
export const CONTROL_SET = ['cpu.int_arith', 'cpu.float_arith', 'cpu.matmul', 'cpu.sort', 'runtime.js_objects']
export const UNSTABLE_CV = 0.15
export const UNSTABLE_OUTLIER_SHARE = 0.25
// Tukey outliers only mark a benchmark unstable when the spread is real: timer-rounded, tight runs have outliers too.
export const UNSTABLE_OUTLIER_MIN_CV = 0.05

// ---- validation and reports (API) ----

export type ValidationStatus = 'VALID' | 'PARTIALLY_VALID' | 'INVALID' | 'UNSUPPORTED'

export interface Issue {
  code: string
  severity: 'error' | 'warning' | 'info'
  area: 'structure' | 'logic' | 'performance' | 'apply'
  category: string | null
  parameter: string | null
  message: string
  hint: string
}

export interface ValidationReport {
  status: ValidationStatus
  issues: Issue[]
  validator_version: string
  checked_at: string
  summary: Record<string, number>
}

export type Adapter = 'browser' | 'display' | 'webgl' | 'audio' | 'fonts' | 'performance'
/** bit_exact (побитово): the device's own value for any input; class (класс): as devices of this platform,
 *  architecture and GPU family; plausible (правдоподобно): realistic, not the device's own value. */
export type Accuracy = 'bit_exact' | 'class' | 'plausible'
export type ReportResult =
  | 'APPLIED'
  | 'UNSUPPORTED'
  | 'MISMATCH'
  | 'WITHIN_TOLERANCE'
  | 'OUT_OF_TOLERANCE'
  | 'NOT_REQUESTED'
  | 'INFO'

export interface ExpectedRow {
  adapter: Adapter
  parameter: string
  source: Json
  requested: Json
  mechanism: string
  accuracy: Accuracy | null
  plan: 'APPLY' | 'UNSUPPORTED' | 'NOT_REQUESTED' | 'INFO'
  reason: string
  alternative: string
}

export interface ReportRow {
  adapter: Adapter
  parameter: string
  source: Json
  requested: Json
  observed: Json
  mechanism: string
  accuracy?: Accuracy | null // reports stored before accuracy have none
  result: ReportResult
  reason: string
  alternative: string
}
