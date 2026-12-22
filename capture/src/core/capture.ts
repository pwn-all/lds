// Capture orchestration: run every catalog probe and the chosen benchmarks with per-probe error isolation.
import { SUITE } from './bench'
import { runBench } from './bench/runner'
import { probes as audio } from './collect/audio'
import { probes as browser } from './collect/browser'
import { probes as capabilities } from './collect/capabilities'
import { CATALOG, errText, newRun, observe, withTimeout } from './collect/catalog'
import type { CollectOptions, Probe } from './collect/catalog'
import { probes as cpu, timerResolution } from './collect/cpu'
import { probes as display } from './collect/display'
import { probes as fonts } from './collect/fonts'
import { probes as gpu } from './collect/gpu'
import { probes as platform } from './collect/platform'
import { probes as render } from './collect/render'
import { CATEGORIES, COLLECTOR_VERSION, SNAPSHOT_FORMAT } from './types'
import type {
  BenchmarkResult,
  Category,
  DeviceHint,
  DeviceSnapshotDoc,
  Json,
  MeasurementConditions,
  Observation,
} from './types'

export type { CollectOptions }
export interface Progress {
  phase: 'scan' | 'bench'
  label: string
  done: number
  total: number
}
export type OnProgress = (p: Progress) => void
export type CollectorError = DeviceSnapshotDoc['errors'][number]

const COLLECTORS: Record<Category, (o: CollectOptions) => Record<string, Probe>> = {
  platform, cpu, gpu, display, audio, fonts, browser, capabilities, render,
}
const CATALOG_SIZE = CATEGORIES.reduce((n, c) => n + CATALOG[c].length, 0)

/** Every catalog name, once: a failing probe or collector yields status "error" plus an entry in errors. Each call is
 *  a fresh run (newRun: its own workers, frames and echo requests). */
export async function scanDevice(
  opts: CollectOptions,
  onProgress: OnProgress = () => {},
): Promise<{ observations: Observation[]; errors: CollectorError[] }> {
  newRun()
  const observations: Observation[] = []
  const errors: CollectorError[] = []
  for (const category of CATEGORIES) {
    let probes: Record<string, Probe> | null = null
    try {
      probes = COLLECTORS[category](opts)
    } catch (e) {
      errors.push({ collector: category, message: errText(e).slice(0, 1000) })
    }
    for (const name of CATALOG[category]) {
      onProgress({ phase: 'scan', label: `${category}.${name}`, done: observations.length, total: CATALOG_SIZE })
      const p = probes?.[name]
      const o: Observation = p
        ? await observe(category, name, p)
        : { category, name, value: null, status: 'error', source: '', method: 'api', note: 'collector failed to start' }
      if (o.status === 'error') errors.push({ collector: `${category}.${name}`, message: o.note || 'error' })
      observations.push(o)
    }
  }
  onProgress({ phase: 'scan', label: 'done', done: CATALOG_SIZE, total: CATALOG_SIZE })
  return { observations, errors }
}

/** Run benchmarks by name in suite order (unknown names are reported in errors). quick: fewer samples, same work. */
export async function runBenchmarks(
  names: string[],
  quick: boolean,
  onProgress: OnProgress = () => {},
): Promise<{ benchmarks: BenchmarkResult[]; errors: CollectorError[] }> {
  const errors: CollectorError[] = names
    .filter((n) => !SUITE.some((b) => b.name === n))
    .map((n) => ({ collector: 'benchmarks', message: `unknown benchmark ${n.slice(0, 64)}` }))
  const defs = SUITE.filter((b) => names.includes(b.name))
  const benchmarks: BenchmarkResult[] = []
  for (const def of defs) {
    onProgress({ phase: 'bench', label: def.name, done: benchmarks.length, total: defs.length })
    benchmarks.push(await runBench(def, quick))
  }
  onProgress({ phase: 'bench', label: 'done', done: defs.length, total: defs.length })
  return { benchmarks, errors }
}

async function battery(): Promise<Record<string, Json> | null> {
  const get = (navigator as unknown as { getBattery?: () => Promise<{ level: number; charging: boolean }> }).getBattery
  if (!get) return null
  try {
    const b = await withTimeout(get.call(navigator), 3000)
    return { level: b.level, charging: b.charging }
  } catch {
    return null
  }
}

/** Start recording measurement conditions; the returned function snapshots them (hidden at any time → "hidden"). */
export function trackConditions(): (userNote?: string) => Promise<MeasurementConditions> {
  const started_at = new Date().toISOString()
  let hidden = document.visibilityState === 'hidden'
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') hidden = true
  })
  const timer = timerResolution()
  return async (userNote = '') => ({
    started_at,
    finished_at: new Date().toISOString(),
    visibility: hidden ? 'hidden' : document.visibilityState,
    focused: document.hasFocus(),
    battery: await battery(),
    timer_resolution_ms: timer,
    secure_context: isSecureContext,
    cross_origin_isolated: crossOriginIsolated,
    hardware_concurrency: navigator.hardwareConcurrency || null,
    user_note: userNote.slice(0, 1000),
    throttling_rate: null, // LDS sessions fill it in
  })
}

export function buildDoc(p: {
  device: DeviceHint
  acceptedAt: string
  conditions: MeasurementConditions
  observations: Observation[]
  benchmarks: BenchmarkResult[]
  errors: CollectorError[]
}): DeviceSnapshotDoc {
  return {
    format: SNAPSHOT_FORMAT,
    schema_version: 1,
    collector_version: COLLECTOR_VERSION,
    captured_at: p.conditions.finished_at ?? new Date().toISOString(),
    device: p.device,
    consent: { accepted_at: p.acceptedAt, categories: [...CATEGORIES], benchmarks: p.benchmarks.length > 0 },
    conditions: p.conditions,
    observations: p.observations,
    benchmarks: p.benchmarks,
    errors: p.errors.slice(0, 200),
  }
}

/** File name for an exported capture: lds-device-<name>-<YYYY-MM-DD>.json */
export function exportName(doc: DeviceSnapshotDoc): string {
  const name = doc.device.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'device'
  return `lds-device-${name.slice(0, 48)}-${doc.captured_at.slice(0, 10)}.json`
}
