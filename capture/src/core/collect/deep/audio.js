// The audio path: the system's buffers and clock, and rendered samples.
import { b64, limit } from './util.js'

/** The audio back end's buffers: baseLatency per latencyHint and sample rate, and (when the context may run) the steps of
 *  currentTime and the audio clock against performance.now(). */
export async function audioBuffers() {
  const C = window.AudioContext || window.webkitAudioContext
  if (!C) return null
  const out = { hints: {}, rates: {} }
  const open = async (o, f) => {
    let c
    try {
      c = new C(o)
      return await f(c)
    } catch (e) {
      return String(e.name || e)
    } finally {
      try {
        if (c) await Promise.race([c.close(), new Promise((r) => setTimeout(r, 300))])
      } catch {
        /* closed */
      }
    }
  }
  for (const latencyHint of ['interactive', 'balanced', 'playback', 0, 0.02, 0.1, 0.5])
    out.hints[latencyHint] = await open({ latencyHint }, (c) => [c.sampleRate, c.baseLatency === undefined ? null : c.baseLatency * c.sampleRate])
  for (const sampleRate of [8000, 16000, 22050, 44100, 48000, 96000, 192000])
    out.rates[sampleRate] = await open({ sampleRate }, (c) => (c.baseLatency === undefined ? null : c.baseLatency * c.sampleRate))
  // the rates an offline context takes: Chromium and WebKit have their own bounds
  out.offline_limits = [2999, 3000, 7999, 8000, 192000, 192001, 384000, 384001, 768000, 768001].filter((r) => {
    try {
      return new OfflineAudioContext(1, 1, r)
    } catch {
      return false
    }
  })
  out.clock = await open(undefined, async (c) => {
    void c.resume().catch(() => {})
    for (let i = 0; i < 10 && c.state !== 'running'; i++) await new Promise((r) => setTimeout(r, 50))
    if (c.state !== 'running') return null
    const g = c.createGain()
    g.gain.value = 0
    const o = c.createOscillator()
    o.connect(g).connect(c.destination)
    o.start()
    await new Promise((r) => setTimeout(r, 300))
    const steps = {},
      pairs = []
    const t0 = performance.now()
    let last = c.currentTime
    while (performance.now() - t0 < 1500) {
      await new Promise((r) => {
        const m = new MessageChannel()
        m.port1.onmessage = () => {
          m.port1.close()
          r()
        }
        m.port2.postMessage(0)
      })
      const t = c.currentTime
      if (t !== last) {
        const k = Math.round((t - last) * c.sampleRate)
        steps[k] = (steps[k] || 0) + 1
        last = t
        if (pairs.length < 400) pairs.push([Math.round((performance.now() - t0) * 100) / 100, Math.round(t * c.sampleRate)])
      }
    }
    const s = c.getOutputTimestamp ? c.getOutputTimestamp() : null
    const a = pairs[0],
      b = pairs[pairs.length - 1]
    return {
      steps,
      ppm: a && b && b !== a ? Math.round(((((b[1] - a[1]) / c.sampleRate) * 1000) / (b[0] - a[0]) - 1) * 1e6) : null,
      pairs: pairs.slice(0, 60),
      output_lag_ms: s && s.performanceTime ? Math.round((performance.now() - s.performanceTime) * 10) / 10 : null,
      output_latency: c.outputLatency === undefined ? null : c.outputLatency,
    }
  })
  return out
}

const floats = (f) => b64(new Uint8Array(f.buffer)) // little-endian float32

/** decodeAudioData() of a 22050 Hz WAV into a 48000 Hz context: how many samples come back, and their values. */
async function decoded() {
  const n = 128,
    wav = new DataView(new ArrayBuffer(44 + n * 2))
  const text = (at, t) => {
    for (let i = 0; i < t.length; i++) wav.setUint8(at + i, t.charCodeAt(i))
  }
  text(0, 'RIFF')
  wav.setUint32(4, 36 + n * 2, true)
  text(8, 'WAVEfmt ')
  wav.setUint32(16, 16, true)
  wav.setUint16(20, 1, true)
  wav.setUint16(22, 1, true)
  wav.setUint32(24, 22050, true)
  wav.setUint32(28, 44100, true)
  wav.setUint16(32, 2, true)
  wav.setUint16(34, 16, true)
  text(36, 'data')
  wav.setUint32(40, n * 2, true)
  for (let i = 0; i < n; i++) wav.setInt16(44 + i * 2, Math.round(12000 * Math.sin(i * 0.4)), true)
  const b = await limit(new OfflineAudioContext(1, 1, 48000).decodeAudioData(wav.buffer), 3000)
  return { length: b.length, samples: floats(Float32Array.from(b.getChannelData(0))) }
}

/** The offline audio graph's samples themselves: every 97th float32 of two renders (hashes alone cannot show how far two devices are). */
export async function renderSamples() {
  if (typeof OfflineAudioContext === 'undefined') return null
  const render = async (build) => {
    const c = new OfflineAudioContext(1, 44100, 44100)
    build(c)
    const d = (await limit(c.startRendering(), 5000)).getChannelData(0)
    return floats(Float32Array.from({ length: Math.ceil(d.length / 97) }, (_, i) => d[i * 97]))
  }
  try {
    const osc = (c, type, f) => {
      const o = c.createOscillator()
      o.type = type
      o.frequency.value = f
      o.start(0)
      return o
    }
    return {
      compressor: await render((c) => {
        const k = c.createDynamicsCompressor()
        k.threshold.value = -50
        k.knee.value = 40
        k.ratio.value = 12
        k.attack.value = 0
        k.release.value = 0.25
        osc(c, 'triangle', 10000).connect(k).connect(c.destination)
      }),
      filter: await render((c) => {
        const f = c.createBiquadFilter()
        f.type = 'peaking'
        f.frequency.value = 1700
        f.Q.value = 5
        f.gain.value = 12
        osc(c, 'sawtooth', 333).connect(f).connect(c.destination)
      }),
      shaper: await render((c) => {
        const w = c.createWaveShaper()
        w.curve = Float32Array.from({ length: 257 }, (_, i) => Math.fround((i / 128 - 1) ** 3))
        w.oversample = '4x'
        osc(c, 'square', 441).connect(w).connect(c.destination)
      }),
      // the resampler (Chromium: SSE, AVX2 or NEON code by the CPU; Apple: vDSP)
      resampler: await render((c) => {
        const b = c.createBuffer(1, 4096, 22050),
          d = b.getChannelData(0)
        for (let i = 0; i < d.length; i++) d[i] = Math.fround(Math.sin(i * 0.37123) * 0.7 + Math.cos(i * 1.1379) * 0.29)
        const n = c.createBufferSource()
        n.buffer = b
        n.loop = true
        n.playbackRate.value = 0.731
        n.connect(c.destination)
        n.start(0)
      }),
      decoded: await decoded(),
    }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

/** What the engine's Fourier transform gives, value by value: at 8 Hz of 32768 an oscillator reads its table of 4096
 *  entries one by one. And an analyser's spectrum of a known signal. */
export async function waveTables() {
  if (typeof OfflineAudioContext === 'undefined') return null
  const N = 4096,
    RATE = 32768
  const coefficients = (seed) => {
    const f = new Float32Array(N / 2)
    for (let i = 1, x = seed; i < f.length; i++) {
      x = (Math.imul(x, 1103515245) + 12345) & 0x7fffffff
      f[i] = Math.fround((x / 0x40000000 - 1) / 16)
    }
    return f
  }
  const table = async (set) => {
    const c = new OfflineAudioContext(1, N, RATE),
      o = c.createOscillator()
    set(o, c)
    o.frequency.value = RATE / N
    o.connect(c.destination)
    o.start(0)
    return floats(Float32Array.from((await limit(c.startRendering(), 5000)).getChannelData(0)))
  }
  const wave = (real, imag) => (o, c) => o.setPeriodicWave(c.createPeriodicWave(real, imag, { disableNormalization: true }))
  const one = (k) => Float32Array.from({ length: 64 }, (_, i) => +(i === k))
  const each = {
    sawtooth: () => table((o) => (o.type = 'sawtooth')),
    noise: () => table(wave(coefficients(1), coefficients(2))),
    partial: () => table(wave(one(37), one(5))),
    spectrum: async () => {
      const c = new OfflineAudioContext(1, 2048, RATE),
        b = c.createBuffer(1, 2048, RATE),
        a = c.createAnalyser(),
        n = c.createBufferSource()
      b.getChannelData(0).set(coefficients(3))
      a.fftSize = 2048
      a.smoothingTimeConstant = 0
      n.buffer = b
      n.connect(a).connect(c.destination)
      n.start(0)
      await limit(c.startRendering(), 5000)
      const f = new Float32Array(a.frequencyBinCount)
      a.getFloatFrequencyData(f)
      return floats(f)
    },
  }
  const out = {}
  for (const [k, f] of Object.entries(each)) out[k] = await f().catch((e) => ({ error: String(e).slice(0, 200) }))
  return out
}
