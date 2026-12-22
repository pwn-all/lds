import { errText, withTimeout } from '../collect/catalog'
import { timerResolution } from '../collect/cpu'
import { computeStats, outliers, stability } from '../stats'
import type { BenchCategory, BenchmarkResult, Json } from '../types'

/** One timed run: wall ms, the GPU timer value when one was read, and whether its result was right. */
export interface Iteration {
  ms: number
  ok: boolean
  actual: Json
  expected?: Json // when it differs per iteration
  gpuMs?: number | null
}

export interface Prepared {
  iterate: () => Iteration | Promise<Iteration>
  expected: Json
  cleanup?: () => void
  extra?: (samples: number[]) => Record<string, Json>
}

export interface BenchDef {
  name: string
  version: number
  description: string
  timing?: 'wall' | 'frame' // 'wall' becomes 'gpu_timer' when every sample got a GPU timer value
  warmup: number
  samples: number
  averaged?: boolean // its ms is a mean of many already: a coarse clock repeats nothing
  quickSamples?: number // quick mode: fewer samples, the same warm-ups, so a sample measures the same state
  /** Allocate inputs and compute the expected result; a string means "skipped: <reason>". */
  prepare: () => Prepared | string | Promise<Prepared | string>
}

/** Let the page render and handle input between samples (a message task is not clamped like setTimeout). */
export function yieldTask(): Promise<void> {
  return new Promise((resolve) => {
    const ch = new MessageChannel()
    ch.port1.onmessage = () => (ch.port1.close(), resolve())
    ch.port2.postMessage(null)
  })
}

/** Time a synchronous function: wall ms plus its return value. */
export function wall<T>(fn: () => T): [number, T] {
  const t0 = performance.now()
  const v = fn()
  return [performance.now() - t0, v]
}

/** On a clock of whole milliseconds (Safari, Firefox) a sample of 5 ms is 20 % off: there a sample is the mean of as
 *  many repetitions as fill COARSE_MS. The unit stays the same: ms per one repetition of the work. */
const COARSE_STEP = 0.9
const COARSE_MS = 40
const MAX_REPEATS = 64
export const repeatsFor = (step: number, ms: number): number =>
  step < COARSE_STEP || ms >= COARSE_MS ? 1 : Math.min(MAX_REPEATS, Math.ceil(COARSE_MS / Math.max(ms, 0.5)))

export async function runBench(def: BenchDef, quick: boolean): Promise<BenchmarkResult> {
  const warmup = def.warmup
  const want = quick ? (def.quickSamples ?? 7) : def.samples
  const r: BenchmarkResult = {
    name: def.name, version: def.version, category: def.name.split('.')[0] as BenchCategory, unit: 'ms',
    description: def.description, timing: def.timing ?? 'wall', warmup, samples: [], stats: null, outliers: [],
    stability: 'skipped', correct: null, check: {}, error: '', extra: {},
  }
  let prep: Prepared | string
  try {
    prep = await def.prepare()
  } catch (e) {
    return { ...r, stability: 'failed', error: errText(e).slice(0, 1000) }
  }
  if (typeof prep === 'string') return { ...r, extra: { skip_reason: prep } } // error stays empty: skipped, not failed
  const wallMs: number[] = []
  const gpuMs: (number | null | undefined)[] = []
  let last: Iteration | null = null
  let failed = false
  const step = r.timing === 'frame' || def.averaged ? 0 : timerResolution()
  let repeats = 1
  try {
    for (let i = 0; i < warmup + want; i++) {
      const it: Iteration = await withTimeout(Promise.resolve().then(prep.iterate), 60000)
      if (i === Math.max(0, warmup - 1) && typeof it.gpuMs !== 'number') repeats = repeatsFor(step, it.ms)
      for (let k = 1; k < repeats && i >= warmup && it.ok; k++) {
        const more: Iteration = await withTimeout(Promise.resolve().then(prep.iterate), 60000)
        it.ms += more.ms
        it.ok = more.ok
        it.actual = more.actual
        it.expected = more.expected
      }
      if (i >= warmup) it.ms /= repeats
      last = it
      if (!it.ok) {
        failed = true
        break
      }
      if (i >= warmup) {
        wallMs.push(it.ms)
        gpuMs.push(it.gpuMs)
      }
      if (r.timing !== 'frame') await yieldTask()
    }
    r.correct = !failed
  } catch (e) {
    failed = true
    r.error = errText(e).slice(0, 1000)
  } finally {
    prep.cleanup?.()
  }
  const gpu = gpuMs.length > 0 && gpuMs.every((v) => typeof v === 'number')
  r.samples = gpu ? (gpuMs as number[]) : wallMs
  if (repeats > 1) r.extra.repeats = repeats
  if (gpu) {
    r.timing = 'gpu_timer'
    r.extra.wall_samples = wallMs
  }
  r.check = { expected: last?.expected ?? prep.expected, actual: last?.actual ?? null }
  r.stats = computeStats(r.samples)
  r.outliers = outliers(r.samples)
  r.stability = stability(r.stats, r.outliers.length, failed)
  if (prep.extra && r.samples.length) Object.assign(r.extra, prep.extra(r.samples))
  if (failed && !r.error) r.error = 'the result check failed'
  return r
}
