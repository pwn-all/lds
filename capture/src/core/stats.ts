// Benchmark statistics; backend/lds/devicelab/stats.py recomputes them with the same formulas.
import { UNSTABLE_CV, UNSTABLE_OUTLIER_MIN_CV, UNSTABLE_OUTLIER_SHARE } from './types'
import type { BenchStats, Stability } from './types'

/** Quantile of sorted data by linear interpolation between closest ranks (position (n-1)·q). */
export function quantile(sorted: number[], q: number): number {
  const pos = (sorted.length - 1) * q
  const lo = Math.floor(pos)
  const hi = Math.ceil(pos)
  return sorted[lo]! + (sorted[hi]! - sorted[lo]!) * (pos - lo)
}

export function computeStats(samples: number[]): BenchStats | null {
  const n = samples.length
  if (!n) return null
  const sorted = [...samples].sort((a, b) => a - b)
  let sum = 0
  for (const x of samples) sum += x
  const mean = sum / n
  let sq = 0
  for (const x of samples) sq += (x - mean) ** 2
  const variance = n > 1 ? sq / (n - 1) : 0
  const stdev = Math.sqrt(variance)
  return {
    n,
    median: quantile(sorted, 0.5),
    min: sorted[0]!,
    max: sorted[n - 1]!,
    p95: sorted[Math.ceil(0.95 * n) - 1]!, // nearest rank
    mean,
    variance,
    stdev,
    cv: mean > 0 ? stdev / mean : 0,
  }
}

/** Indices of samples outside the Tukey fences (Q1 - 1.5·IQR, Q3 + 1.5·IQR). */
export function outliers(samples: number[]): number[] {
  if (!samples.length) return []
  const sorted = [...samples].sort((a, b) => a - b)
  const q1 = quantile(sorted, 0.25)
  const q3 = quantile(sorted, 0.75)
  const lo = q1 - 1.5 * (q3 - q1)
  const hi = q3 + 1.5 * (q3 - q1)
  return samples.flatMap((x, i) => (x < lo || x > hi ? [i] : []))
}

/** failed: wrong result or threw; unstable: cv > 0.15, or ≥ 25 % outliers with cv > 0.05; skipped: nothing measured. */
export function stability(stats: BenchStats | null, outlierCount: number, failed: boolean): Stability {
  if (failed) return 'failed'
  if (!stats) return 'skipped'
  const spread = stats.cv > UNSTABLE_OUTLIER_MIN_CV && outlierCount / stats.n >= UNSTABLE_OUTLIER_SHARE
  return stats.cv > UNSTABLE_CV || spread ? 'unstable' : 'stable'
}

/** True when two numbers agree within the server's recompute tolerance (1e-6 relative). */
export function close(a: number, b: number): boolean {
  return Math.abs(a - b) <= 1e-6 * Math.max(Math.abs(a), Math.abs(b), 1e-12)
}
