// Collector 1.19.0's deep part: what a page can measure of the hardware and the system, beyond what it can ask. It
// runs once per capture, after the three runs (and after they are saved), one probe at a time (timings must not share the machine); a probe of an
// API that answers the same every time ("api") is read twice, and its note says whether both readings agree.
import { observe, probe } from '../catalog'
import type { Probe } from '../catalog'
import type { Category, Json, Observation } from '../../types'
import { audioBuffers, renderSamples, waveTables } from './audio.js'
import { devicesBefore, languageFonts, loadTiming, quirks, readDevicesEarly, requestHeaders, workerHints } from './answers.js'
import { behaviour } from './behaviour.js'
import { coreTimes, cssMath, engineLimits, instructionCosts, instructionSet, mathBits, mathDense, memoryCurve } from './cpu.js'
import { aiAvailability, cryptoRates, engineSurface, icu, interfaces, scopeInterfaces, uiStrings, webCrypto } from './engine.js'
import { computeBits, extraParameters, fixedFunction, floatBits, rasterOrder, shaderText } from './gpu.js'
import { inputEvents, motionSamples, watchInput } from './input.js'
import { audioEncoder, emePolicy, mediaGrid, rtcCodecs, rtcOffer, rtcPorts, rtcSent, rtcStats, videoEncoder } from './media.js'
import { drawGeometry, drawText } from '../render'
import { canvasPixels, colorConversion, encodedImages, imageDecode, nativeControls, pathGeometry, textPixels } from './pixels.js'
import { optionMembers } from './members.js'
import { errorMessages } from './messages.js'
import { decodedFiles } from './sounds.js'
import { fontMetrics, hyphenation } from './text.js'
import { framePacing, timers } from './timing.js'
import { wasmFeatures } from './wasm.js'

export { readDevicesEarly, watchInput }

export interface DeepOptions {
  /** instruction-set.js: a worker whose own CSP allows WebAssembly */
  instructionSetUrl: string
  /** the capture server's endpoint that notes request headers, or '' (a static page has no server) */
  headersUrl: string
  /** the person allowed the camera in this capture and the page still has it: the WebRTC codec names need a live one */
  camera: boolean
}

type DeepProbe = [Category, string, Probe]

/** Every deep observation, in the order they run: timings while the page is quiet, then the rest; last those that start
 *  the system's services (encoders, a call, built-in models). */
export function deepProbes(o: DeepOptions, parts?: DeepParts): DeepProbe[] {
  const api = (source: string, read: () => unknown, ms = 15000) => probe(source, read, 'api', ms)
  const measure = (source: string, read: () => unknown, ms = 15000) => probe(source, read, 'measurement', ms)
  return [
    ['display', 'frame_pacing', measure('requestAnimationFrame: 90 timestamps', () => framePacing())],
    ['cpu', 'timers', measure('performance.now() steps, setTimeout(0..33) delays, MessageChannel', timers, 20000)],
    ['cpu', 'memory_curve', measure('worker: pointer chase over 4 KiB..64 MiB and over pages', memoryCurve, 20000)],
    ['cpu', 'instruction_costs', measure('worker: dependent chains of one operation', instructionCosts)],
    ['cpu', 'core_times', measure('workers: one alone, hardwareConcurrency at once, twice as many', coreTimes, 25000)],
    ['cpu', 'crypto_rates', measure('crypto.subtle: MB/s', cryptoRates)],
    ['cpu', 'instruction_set', api('WebAssembly relaxed SIMD and NaN bits', () => instructionSet(o.instructionSetUrl))],
    ['cpu', 'wasm_features', api('WebAssembly.validate(), names on WebAssembly', wasmFeatures)],
    ['cpu', 'math_bits', api('Math.*: 64 inputs per function', mathBits)],
    ['cpu', 'math_dense', api('Math.*: 8192 inputs per function, two bits each', mathDense)],
    ['cpu', 'css_math', api('CSS calc(): exp, log, pow, hypot, sin, cos, tan', cssMath)],
    ['cpu', 'engine_limits', measure('longest string, buffer and WebAssembly limits, recursion depth', engineLimits)],
    ['gpu', 'float_bits', api('WebGL2: exact bits of 18 functions and 40 special cases', floatBits)],
    ['gpu', 'fixed_function', api('WebGL2: texture filter weights and levels, blending, rounding, sample positions, interpolation', fixedFunction)],
    ['gpu', 'compute_bits', api('WebGPU compute: exact bits of what WGSL leaves to the GPU', computeBits)],
    ['gpu', 'raster_order', measure('WebGPU: atomic counter per fragment and workgroup', rasterOrder)],
    ['gpu', 'extra_parameters', api('WebGL2 getParameter(), compressed and renderable formats', extraParameters)],
    ['gpu', 'shader_text', api('WEBGL_debug_shaders.getTranslatedShaderSource()', shaderText)],
    ['render', 'native_controls', api('SVG foreignObject form controls on a canvas (PNG)', nativeControls)],
    ['render', 'text_pixels', api('fillText() on a transparent and an opaque canvas (PNG)', textPixels)],
    ['render', 'canvas_pixels', api('20 kinds of drawing on a default and a willReadFrequently canvas (PNG)', () => canvasPixels({ geometry: () => drawGeometry(), text: drawText }))],
    ['render', 'encoded_images', api('canvas.toDataURL(image/jpeg, image/webp, image/avif) at four qualities', encodedImages)],
    ['render', 'color_conversion', api('canvas colorSpace display-p3', colorConversion)],
    ['render', 'image_decoders', api('createImageBitmap(), <source type>, ImageDecoder.isTypeSupported()', imageDecode, 30000)],
    ['render', 'path_geometry', api('SVGGeometryElement lengths, points and boxes', pathGeometry)],
    ['fonts', 'metrics', api('measureText() per family, size, weight and script', fontMetrics)],
    ['fonts', 'languages', api('measureText() per lang', languageFonts)],
    ['fonts', 'hyphenation', api('hyphens: auto, one word in 30 languages, lines of 3 to 16 characters', hyphenation)],
    ['audio', 'buffers', measure('AudioContext.baseLatency per latencyHint and sampleRate, currentTime steps', audioBuffers)],
    ['audio', 'render_samples', api('OfflineAudioContext, decodeAudioData()', renderSamples, 25000)],
    ['audio', 'wave_tables', api('OscillatorNode, PeriodicWave, AnalyserNode in an OfflineAudioContext', waveTables, 25000)],
    ['audio', 'decoded_files', api('decodeAudioData() of nine formats', decodedFiles, 30000)],
    ['browser', 'interfaces', api('own members of every global interface', interfaces)],
    ['browser', 'engine_surface', api('built-ins, RegExp, CSS.supports(), entry types, policy features', engineSurface)],
    ['browser', 'option_members', api('which members of its options each call reads, in order', optionMembers, 40000)],
    ['browser', 'icu', api('Intl, \\p{...}, String.prototype.normalize()', icu)],
    ['browser', 'ui_strings', api('validationMessage, <parsererror>, control widths', uiStrings)],
    ['browser', 'load_timing', measure('PerformanceNavigationTiming', loadTiming)],
    ['browser', 'request_headers', api('the headers of 13 kinds of request, 8 of them also with a Referer and a cookie, as the server saw them', () => requestHeaders(o.headersUrl), 30000)],
    ['browser', 'scope_interfaces', api('names and members of a worker, a shared worker and an audio worklet', scopeInterfaces, 8000)],
    ['browser', 'worker_client_hints', api('navigator.userAgentData.getHighEntropyValues() per realm', workerHints)],
    ['capabilities', 'media_devices_before', api('enumerateDevices() before the camera was asked for', devicesBefore)],
    ['capabilities', 'web_crypto', api('crypto.subtle: algorithms and refusals', webCrypto, 25000)],
    ['capabilities', 'quirks', api('platform answers', quirks, 20000)],
    ['browser', 'behaviour', api('one-line answers an engine picks by its operating system', behaviour, 30000)],
    ['browser', 'error_messages', api('the texts of calls that fail', errorMessages, 90000)],
    ['capabilities', 'eme_policy', api('requestMediaKeySystemAccess(), getStatusForPolicy()', emePolicy, 60000)],
    ['capabilities', 'media_grid', api('MediaCapabilities and WebCodecs per codec, size and rate', () => mediaGrid(parts), 25000)],
    ['capabilities', 'rtc_offer', api('RTCPeerConnection.createOffer() without its ids, candidates without addresses', rtcOffer)],
    ['capabilities', 'rtc_sent', api('RTCPeerConnection.createOffer(), createAnswer() with tracks: their stream lines, ids replaced', rtcSent)],
    ['capabilities', 'rtc_stats', measure('RTCPeerConnection.getStats() before and in a loopback call: entries and members, addresses and ids left out', rtcStats, 20000)],
    ['capabilities', 'rtc_ports', measure('local ports of WebRTC host candidates', rtcPorts, 20000)],
    ['capabilities', 'motion_samples', measure('devicemotion, deviceorientation: every sample of 1.5 s', () => motionSamples())],
    ['capabilities', 'video_encoder', measure('VideoEncoder: 12 fixed frames per codec', videoEncoder, 45000)],
    ['capabilities', 'audio_encoder', measure('AudioEncoder: a fixed sound per codec', audioEncoder, 30000)],
    ['capabilities', 'rtc_codecs', measure('RTCPeerConnection.getStats() of a loopback call', () => rtcCodecs(o.camera), 40000)],
    ['capabilities', 'ai_availability', api('LanguageModel.availability() and its siblings', aiAvailability, 25000)],
    ['browser', 'input_events', measure('every pointer, touch and wheel event since the page opened', inputEvents)],
  ]
}

/** Reads that change nothing and cost little are made twice. */
// (not: the ones that take long, and the device list, which is the reading made before the camera was asked for)
const ONCE = new Set(['browser.request_headers', 'capabilities.media_devices_before', 'capabilities.eme_policy', 'capabilities.media_grid', 'capabilities.ai_availability', 'cpu.instruction_set', 'browser.error_messages'])
const failed = (v: Json) => v !== null && typeof v === 'object' && !Array.isArray(v) && typeof v.error === 'string'

/** A measurement of many questions, any of which may end the page: what an earlier page got, and which ones ended it. */
export interface DeepParts {
  had: Record<string, string>
  died: string[]
  start(key: string): Promise<void>
  done(key: string, value: string): Promise<void>
}

/** Where each step is written down, so that a page that dies in one can go on after it (app/resume.ts). */
export interface DeepSteps {
  start(category: Category, name: string): Promise<void>
  done(o: Observation): Promise<void>
  /** the questions of the one measurement that writes down each of them (media_grid) */
  parts?: DeepParts
}

/** `had`: what the page read before it died and was opened again. */
export async function collectDeep(o: DeepOptions, onProgress: (label: string, share: number) => void, steps?: DeepSteps | null, had: Observation[] = []): Promise<Observation[]> {
  const all = deepProbes(o, steps?.parts)
  const out: Observation[] = []
  for (const [category, name, p] of all) {
    const key = `${category}.${name}`
    const before = had.find((x) => x.category === category && x.name === name)
    if (before) {
      out.push({ ...before, source: p.source, method: p.method })
      continue
    }
    onProgress(key, out.length / all.length)
    await steps?.start(category, name)
    const first = await observe(category, name, p)
    // a probe that caught its own failure: an error, with what it did read
    if (failed(first.value)) Object.assign(first, { status: 'error', note: String((first.value as Record<string, Json>).error).slice(0, 500), value: null })
    if (first.status === 'available' && p.method === 'api' && !ONCE.has(key)) {
      await steps?.done(first) // kept, should the page end in the second reading
      const second = await observe(category, name, p)
      first.note = JSON.stringify(first.value) === JSON.stringify(second.value) ? 'read twice: the same' : 'read twice: different'
    }
    await steps?.done(first)
    out.push(first)
  }
  return out
}
