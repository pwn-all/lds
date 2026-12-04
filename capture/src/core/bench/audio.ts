import { buildGraph, hashBuffer, peak } from '../collect/audio'
import { computeStats } from '../stats'
import type { BenchDef } from './runner'

const RATE = 48000
const SECONDS = 10

export const AUDIO: BenchDef[] = [
  {
    name: 'audio.offline_render', version: 1, warmup: 2, samples: 12, quickSamples: 5,
    description: `OfflineAudioContext ${RATE / 1000} kHz, 2 ch, ${SECONDS} s: oscillators, biquad, compressor, convolver`,
    prepare: () => {
      if (typeof OfflineAudioContext === 'undefined') return 'OfflineAudioContext is not available'
      let hash: string | null = null
      return {
        expected: 'non-silent, finite output',
        iterate: async () => {
          const ctx = new OfflineAudioContext(2, RATE * SECONDS, RATE)
          buildGraph(ctx, SECONDS)
          const t0 = performance.now()
          const buf = await ctx.startRendering()
          const ms = performance.now() - t0
          const p = peak(buf)
          hash ??= await hashBuffer(buf)
          return { ms, ok: p > 1e-4, actual: Number.isFinite(p) ? `peak ${p.toFixed(4)}` : 'non-finite samples' }
        },
        extra: (s) => ({ realtime_factor: (SECONDS * 1000) / computeStats(s)!.median, hash }),
      }
    },
  },
]
