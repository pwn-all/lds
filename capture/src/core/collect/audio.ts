import { none, ok, once, probe } from './catalog'
import type { Probes } from './catalog'

type AC = typeof AudioContext
const AudioCtx = (): AC | undefined =>
  window.AudioContext ?? (window as unknown as { webkitAudioContext?: AC }).webkitAudioContext
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

export const OFFLINE_RATES = [8000, 16000, 22050, 44100, 48000, 96000, 192000]

/** A fixed offline graph: two oscillators → biquad → compressor → convolver (seeded impulse). */
export function buildGraph(ctx: OfflineAudioContext, seconds: number): void {
  const a = ctx.createOscillator()
  a.type = 'triangle'
  a.frequency.setValueAtTime(440, 0)
  a.frequency.linearRampToValueAtTime(880, seconds)
  const b = ctx.createOscillator()
  b.type = 'sawtooth'
  b.frequency.value = 1000
  const gain = ctx.createGain()
  gain.gain.value = 0.4
  const filter = ctx.createBiquadFilter()
  filter.type = 'lowpass'
  filter.frequency.value = 2000
  filter.Q.value = 4
  const comp = ctx.createDynamicsCompressor()
  comp.threshold.value = -30
  comp.ratio.value = 8
  const conv = ctx.createConvolver()
  const ir = ctx.createBuffer(2, Math.floor(ctx.sampleRate * 0.25), ctx.sampleRate)
  let x = 0x2545f491
  for (let c = 0; c < 2; c++) {
    const d = ir.getChannelData(c)
    for (let i = 0; i < d.length; i++) {
      x ^= x << 13
      x ^= x >>> 17
      x ^= x << 5
      d[i] = ((x >>> 0) / 0x100000000 - 0.5) * Math.exp((-6 * i) / d.length)
    }
  }
  conv.buffer = ir
  a.connect(gain)
  b.connect(gain)
  gain.connect(filter).connect(comp).connect(conv).connect(ctx.destination)
  a.start(0)
  b.start(0)
}

/** Peak magnitude, or NaN when any sample is not finite. */
export function peak(buf: AudioBuffer): number {
  let max = 0
  for (let c = 0; c < buf.numberOfChannels; c++) {
    for (const v of buf.getChannelData(c)) {
      if (!Number.isFinite(v)) return NaN
      if (Math.abs(v) > max) max = Math.abs(v)
    }
  }
  return max
}

/** SHA-256 hex of the rendered samples, each float32's bits ANDed with `mask`; null without crypto.subtle (insecure
 *  context). */
export async function hashBuffer(buf: AudioBuffer, mask = 0xffffffff): Promise<string | null> {
  if (!globalThis.crypto?.subtle) return null
  const all = new Float32Array(buf.length * buf.numberOfChannels)
  for (let c = 0; c < buf.numberOfChannels; c++) all.set(buf.getChannelData(c), c * buf.length)
  if (mask !== 0xffffffff) {
    const bits = new Uint32Array(all.buffer)
    for (let i = 0; i < bits.length; i++) bits[i] = bits[i]! & mask
  }
  const d = await crypto.subtle.digest('SHA-256', all)
  return [...new Uint8Array(d)].map((v) => v.toString(16).padStart(2, '0')).join('')
}

/** The common audio recipe: a 10 kHz triangle through a dynamics compressor, the sum of |samples| 4500..4999. */
export async function compressorSum(): Promise<number> {
  const ctx = new OfflineAudioContext(1, 5000, 44100)
  const osc = ctx.createOscillator()
  osc.type = 'triangle'
  osc.frequency.value = 10000
  const comp = ctx.createDynamicsCompressor()
  comp.threshold.value = -50
  comp.knee.value = 40
  comp.ratio.value = 12
  comp.attack.value = 0
  comp.release.value = 0.25
  osc.connect(comp).connect(ctx.destination)
  osc.start(0)
  const d = (await ctx.startRendering()).getChannelData(0)
  let sum = 0
  for (let i = 4500; i < d.length; i++) sum += Math.abs(d[i]!)
  return sum
}

/** A constant 0.5 rendered offline must read back as exactly 0.5 in every engine, unless the browser noises audio
 *  readouts (Safari's fingerprinting protection, Brave's farbling); also whether the recipe repeats in the page. */
export async function audioNoise(): Promise<{ exact: boolean; max_deviation: number; repeat_same: boolean }> {
  const ctx = new OfflineAudioContext(1, 512, 44100)
  if (typeof ctx.createConstantSource === 'function') {
    const src = ctx.createConstantSource()
    src.offset.value = 0.5
    src.connect(ctx.destination)
    src.start(0)
  } else {
    const buf = ctx.createBuffer(1, 512, 44100)
    buf.getChannelData(0).fill(0.5)
    const src = ctx.createBufferSource()
    src.buffer = buf
    src.connect(ctx.destination)
    src.start(0)
  }
  let dev = 0
  for (const v of (await ctx.startRendering()).getChannelData(0)) dev = Math.max(dev, Math.abs(v - 0.5))
  const repeat = (await compressorSum()) === (await compressorSum())
  return { exact: dev === 0, max_deviation: dev, repeat_same: repeat }
}

/** Audio integrity checks after an offline render (a triangle through a compressor and an analyser): the
 *  compressor's reduction, getChannelData against copyFromChannel, a written AudioBuffer read back, the analyser's
 *  frequency and time-domain sums (finite bins only, and how many are -Infinity). */
export async function bufferIntegrity(): Promise<unknown> {
  if (typeof OfflineAudioContext === 'undefined') return undefined
  const ctx = new OfflineAudioContext(1, 5000, 44100)
  const osc = ctx.createOscillator()
  osc.type = 'triangle'
  osc.frequency.value = 10000
  const comp = ctx.createDynamicsCompressor()
  comp.threshold.value = -50
  comp.knee.value = 40
  comp.ratio.value = 12
  comp.attack.value = 0
  comp.release.value = 0.25
  const analyser = ctx.createAnalyser()
  osc.connect(comp).connect(analyser).connect(ctx.destination)
  osc.start(0)
  const buf = await ctx.startRendering()
  const data = buf.getChannelData(0)
  const copy = new Float32Array(buf.length)
  buf.copyFromChannel(copy, 0)
  const written = ctx.createBuffer(1, 64, 44100)
  const want = Float32Array.from({ length: 64 }, (_, i) => Math.sin(i) / 3)
  written.copyToChannel(want, 0)
  const freq = new Float32Array(analyser.frequencyBinCount)
  analyser.getFloatFrequencyData(freq)
  const time = new Float32Array(analyser.fftSize)
  analyser.getFloatTimeDomainData(time)
  const sum = (a: Float32Array) => a.reduce((s, v) => (Number.isFinite(v) ? s + v : s), 0)
  return {
    compressor_reduction: comp.reduction,
    channel_data_is_copy: data.every((v, i) => Object.is(v, copy[i])),
    written_read_back: written.getChannelData(0).every((v, i) => v === want[i]),
    frequency_sum: sum(freq),
    frequency_not_finite: freq.filter((v) => !Number.isFinite(v)).length,
    time_domain_sum: sum(time),
  }
}

/** A running context's outputLatency once it has rendered: it plays silence and is read again until it is positive,
 * 1.5 s at most (also the capture page's, while it captures the microphone and a context runs without a tap). */
// A browser starts audio only inside a gesture (iOS each context on its own), and a capture may start without one or
// take longer than the gesture lasts: the first click or key press starts a context that stays for the reading.
let primed: AudioContext | null = null
function prime(): void {
  const C = AudioCtx()
  if (!C || primed) return
  try {
    primed = new C()
    void primed.resume().catch(() => undefined)
  } catch {
    primed = null
  }
}
addEventListener('click', prime, { capture: true, passive: true })
addEventListener('keydown', prime, { capture: true, passive: true })

export async function renderedOutputLatency(ctx: AudioContext): Promise<number> {
  const mute = ctx.createGain()
  mute.gain.value = 0
  const osc = ctx.createOscillator()
  osc.connect(mute).connect(ctx.destination)
  osc.start()
  for (let i = 0; i < 30 && !(ctx.outputLatency > 0); i++) await sleep(50)
  osc.stop()
  return ctx.outputLatency
}

export function probes(): Probes<'audio'> {
  const live = once(async () => {
    const C = AudioCtx()
    if (!C) return null
    const ctx = new C()
    const v = {
      sample_rate: ctx.sampleRate, base_latency: ctx.baseLatency, output_latency: ctx.outputLatency,
      max_channel_count: ctx.destination.maxChannelCount, channel_count: ctx.destination.channelCount, state: ctx.state,
      rendered: false,
    }
    // collector 1.12.2: Chrome's outputLatency is 0 until the context has rendered (0.032 after about 500 ms), so a
    // running context plays silence and is read again until it is positive, 1.5 s at most. resume() is asked again
    // for 3 s: a tap may come later (a verify run's press after 1 s)
    if (v.output_latency !== undefined) {
      for (let i = 0; i < 30 && ctx.state !== 'running'; i++) {
        void ctx.resume().catch(() => undefined)
        await sleep(100)
      }
      const running = ctx.state === 'running' ? ctx : primed?.state === 'running' ? primed : null
      if (running) {
        v.output_latency = await renderedOutputLatency(running)
        v.rendered = true
      }
    }
    void ctx.close()
    return v
  })
  const graph = once(async () => {  // rendered once for both hashes
    const ctx = new OfflineAudioContext(2, 44100, 44100)
    buildGraph(ctx, 1)
    return ctx.startRendering()
  })
  const field = (k: 'sample_rate' | 'base_latency' | 'output_latency' | 'max_channel_count' | 'channel_count' | 'state') => async () => {
    const v = await live()
    if (!v) return undefined
    if (k === 'output_latency' && v[k] !== undefined && !v.rendered) {
      return none('unavailable', 'the context did not run (no user gesture); output latency is not meaningful')
    }
    return v[k]
  }
  return {
    sample_rate: probe('AudioContext.sampleRate', field('sample_rate')),
    base_latency: probe('AudioContext.baseLatency', field('base_latency')),
    output_latency: probe('AudioContext.outputLatency', field('output_latency')),
    max_channel_count: probe('AudioContext.destination.maxChannelCount', field('max_channel_count')),
    channel_count: probe('AudioContext.destination.channelCount', field('channel_count')),
    state: probe('AudioContext.state', field('state')),
    offline_render_hash: probe('OfflineAudioContext(2, 44100, 44100) render → SHA-256', async () => {
      if (typeof OfflineAudioContext === 'undefined') return undefined
      const h = await hashBuffer(await graph())
      return h ?? none('unavailable', 'crypto.subtle needs a secure context (https or file)')
    }, 'measurement'),
    // what LDS's static profile noise (the low 8 mantissa bits of each sample) leaves of the same render
    offline_render_masked: probe('the same render, the low 8 bits of each float32 cleared → SHA-256', async () => {
      if (typeof OfflineAudioContext === 'undefined') return undefined
      const h = await hashBuffer(await graph(), 0xffffff00)
      return h ?? none('unavailable', 'crypto.subtle needs a secure context (https or file)')
    }, 'measurement'),
    offline_rates: probe('new OfflineAudioContext(1, 1, rate)', () => {
      if (typeof OfflineAudioContext === 'undefined') return undefined
      return OFFLINE_RATES.filter((rate) => {
        try {
          new OfflineAudioContext(1, 1, rate)
          return true
        } catch {
          return false
        }
      })
    }, 'probe'),
    output_devices: probe('navigator.mediaDevices.enumerateDevices()', async () => {
      if (!navigator.mediaDevices?.enumerateDevices) {
        return none('unavailable', isSecureContext ? 'mediaDevices is not exposed' : 'needs a secure context')
      }
      const n = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'audiooutput').length
      return ok(n, 'without a media permission browsers list at most one device per kind')
    }),
    compressor_sum: probe('OfflineAudioContext(1, 5000, 44100) triangle → compressor → sum |samples|', () =>
      typeof OfflineAudioContext === 'undefined' ? undefined : compressorSum(), 'measurement'),
    noise: probe('OfflineAudioContext constant 0.5 → read back; compressor_sum twice', () =>
      typeof OfflineAudioContext === 'undefined' ? undefined : audioNoise(), 'probe'),
    buffer_integrity: probe('offline render → compressor.reduction, copyFromChannel, AnalyserNode sums', bufferIntegrity,
      'measurement'),
  }
}
