// Three runs of the whole collection, compared value by value. Numbers get Device Lab's statistics (core/stats.ts, the
// same formulas as backend/lds/devicelab/stats.py and its control medians): AVG = mean, the median, and the allowed ±
// threshold = the farther Tukey fence (Q1 − 1.5·IQR, Q3 + 1.5·IQR, quantiles by linear interpolation) from the mean;
// stability as Device Lab's benchmarks (cv > 0.15, or ≥ 25 % outliers with cv > 0.05: unstable). Every other value is
// stable or changing. A value that changes between runs although the API is deterministic is noise: the browser
// randomises it (farbling, canvas/audio noise, an antidetect's per-read jitter).
import { computeStats, outliers, quantile, stability } from '../core/stats'
import type { DeviceSnapshotDoc, Json, Observation, Stability } from '../core/types'
import { hash53, stableJson } from './hash'

export type Leaf = string | number | boolean | null
const COLLAPSE = 64 // longer arrays (font lists, voices) count as one value: their hash

export function flatten(v: Json | undefined, prefix: string, out: Map<string, Leaf>): Map<string, Leaf> {
  if (v === undefined || v === null || typeof v !== 'object') out.set(prefix, v ?? null)
  else if (Array.isArray(v)) {
    if (v.length > COLLAPSE) out.set(prefix, `[${v.length}] ${hash53(stableJson(v))}`)
    else if (!v.length) out.set(prefix, '[]')
    else v.forEach((x, i) => flatten(x, `${prefix}[${i}]`, out))
  } else {
    const keys = Object.keys(v)
    if (!keys.length) out.set(prefix, '{}')
    for (const k of keys) flatten(v[k], `${prefix}.${k}`, out)
  }
  return out
}

export interface NumStats {
  avg: number
  median: number
  min: number
  max: number
  /** the allowed ± around avg: a later reading outside it is an outlier by Device Lab's rule */
  threshold: number
  cv: number
  stability: Stability
}

/** Device Lab's statistics of one value's readings (n ≥ 1). */
export function numStats(xs: number[]): NumStats {
  const s = computeStats(xs)!
  const sorted = [...xs].sort((a, b) => a - b)
  const q1 = quantile(sorted, 0.25)
  const q3 = quantile(sorted, 0.75)
  const lo = q1 - 1.5 * (q3 - q1)
  const hi = q3 + 1.5 * (q3 - q1)
  return {
    avg: s.mean,
    median: s.median,
    min: s.min,
    max: s.max,
    threshold: s.min === s.max ? 0 : Math.max(hi - s.mean, s.mean - lo), // equal readings: exactly 0, no rounding residue
    cv: s.cv,
    stability: stability(s, outliers(xs).length, false),
  }
}

export interface Row {
  /** the observation, "category.name" (benchmarks: "bench.<name>") */
  key: string
  /** the value inside it: "category.name.field[0]" */
  path: string
  values: Leaf[]
  numeric: NumStats | null
  changed: boolean
  /** a measurement or a live reading (battery, network estimate, heap, timings): it may differ run to run */
  expected: boolean
}

export interface RunsSummary {
  runs: number
  rows: Row[]
  /** observations whose deterministic values changed between runs */
  noise: string[]
  /** measured observations that varied, as measurements do */
  varying: string[]
  /** observations whose status differed (available in one run, error in another) */
  statusChanged: string[]
}

// live readings and timings inside API observations (the collectors mark their measurements method "measurement")
// and per-connection values: GREASE and Chrome's extension order in a ClientHello, a SYN's IP ID and timestamps
const VOLATILE = new Set([
  'capabilities.battery', 'capabilities.connection', 'capabilities.js_heap', 'browser.storage_quota_mb', 'browser.tap',
  'cpu.timer_resolution_ms', 'audio.output_latency', 'audio.base_latency', 'browser.tls_hello', 'browser.quic_hello',
  'browser.tcp_syn', 'capabilities.webrtc_ice',
])
const TIMING_LEAF = /(^|[._])(ms|seconds|elapsed|latency|duration|timestamp)$|_ms$/

// the list of screens, which the person can allow between two runs: then its status differs, not the browser's answer
const PERMITTED = new Set(['display.screens', 'display.screen_label', 'display.screen_internal'])

const isExpected = (o: Observation | undefined, key: string, path: string, statusDiffers: boolean) =>
  (statusDiffers && PERMITTED.has(key)) || o?.method === 'measurement' || VOLATILE.has(key) || TIMING_LEAF.test(path.replace(/\[\d+\]$/, '').split('.').pop() ?? '')

// readings that need the person: a press, a wheel notch, running audio, iOS's motion sensors
const GESTURES = ['browser.tap', 'capabilities.wheel', 'audio.output_latency', 'capabilities.sensors', 'capabilities.sensor_noise',
  'display.screen_label', 'display.screen_internal', 'display.screens']
const answered = (o: Observation | undefined) => o?.status === 'available' &&
  !(o.name === 'sensors' && (o.value as { motion?: { events?: number } } | null)?.motion?.events === 0)

/** The first run is the exported snapshot. What it could not read because nobody had touched the page yet is taken
 *  from the first later run that could, and its note says so. */
export function fillFromLaterRuns(docs: DeviceSnapshotDoc[]): void {
  const first = docs[0]
  if (!first) return
  first.observations = first.observations.map((o) => {
    if (!GESTURES.includes(`${o.category}.${o.name}`) || answered(o)) return o
    for (let i = 1; i < docs.length; i++) {
      const later = docs[i]!.observations.find((x) => x.category === o.category && x.name === o.name)
      if (answered(later)) return { ...later!, note: [`read in run ${i + 1}, after the first touch`, later!.note].filter(Boolean).join('; ') }
    }
    return o
  })
}

export function summarize(docs: DeviceSnapshotDoc[]): RunsSummary {
  const n = docs.length
  const rows: Row[] = []
  const statusChanged: string[] = []
  const keys = new Map<string, Observation[]>()
  docs.forEach((d, i) => {
    for (const o of d.observations) {
      const k = `${o.category}.${o.name}`
      if (!keys.has(k)) keys.set(k, [])
      keys.get(k)![i] = o
    }
  })
  for (const [key, obs] of keys) {
    const statusDiffers = new Set(Array.from({ length: n }, (_, i) => obs[i]?.status ?? 'missing')).size > 1
    if (statusDiffers) statusChanged.push(key)
    const flat = Array.from({ length: n }, (_, i) => flatten(obs[i]?.value ?? null, key, new Map()))
    const paths = [...new Set(flat.flatMap((m) => [...m.keys()]))]
    for (const path of paths) rows.push(row(key, path, flat.map((m) => (m.has(path) ? m.get(path)! : null)), isExpected(obs[0], key, path, statusDiffers)))
  }
  const benches = [...new Set(docs.flatMap((d) => d.benchmarks.map((b) => b.name)))]
  for (const name of benches) {
    const vals = docs.map((d) => d.benchmarks.find((b) => b.name === name)?.stats?.median ?? null)
    rows.push(row(`bench.${name}`, `bench.${name}.median`, vals, true))
  }
  const by = (pick: (r: Row) => boolean) => [...new Set(rows.filter(pick).map((r) => r.key))]
  return {
    runs: n,
    rows,
    noise: by((r) => r.changed && !r.expected),
    varying: by((r) => r.changed && r.expected),
    statusChanged,
  }
}

function row(key: string, path: string, values: Leaf[], expected: boolean): Row {
  const nums = values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
  const numeric = nums.length === values.length && nums.length > 0 ? numStats(nums) : null
  const changed = values.some((v) => v !== values[0])
  return { key, path, values, numeric, changed, expected }
}
