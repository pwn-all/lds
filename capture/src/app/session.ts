// One capture: the whole collection three times (each a fresh run: new workers, frames and echo requests), the eleven-realm
// tampering check per run, then the server's view and WebRTC's public address, and the analysis.
import { SUITE_NAMES } from '../core/bench'
import { buildDoc, runBenchmarks, scanDevice, trackConditions } from '../core/capture'
import type { Progress as CoreProgress } from '../core/capture'
import { CATALOG, observe } from '../core/collect/catalog'
import { probes as fontProbes } from '../core/collect/fonts'
import { mediaModes } from '../core/collect/media'
import type { DeviceHint, DeviceSnapshotDoc } from '../core/types'
import { analyze } from './checks'
import { benchAverages } from './hardware'
import type { Analysis } from './checks'
import { checkRealms, summarizeRealms } from './lies'
import type { LieSummary, RealmResult } from './lies'
import type { Mode } from './mode'
import { PUBLIC_STUN, serverNet, stun } from './net'
import { exportNoise } from './noise'
import { pageProbes } from './probes'
import type { PageProbes } from './probes'
import { measureParallel } from './parallel'
import type { Parallel } from './parallel'
import type { ExportNoise } from './noise'
import type { ServerNet, StunResult } from './net'
import { fillFromLaterRuns, summarize } from './runs'
import type { RunsSummary } from './runs'

export const RUNS = 3

export interface CaptureOptions {
  benchmarks: boolean
  /** camera and microphone modes (asks for both once) */
  media: boolean
  /** queryLocalFonts() started inside the click (Chromium desktop), or null */
  localFonts: Promise<unknown[]> | null
  /** static mode: ask a public STUN server for the public address (it sees the visitor's IP) */
  publicStun: boolean
  device: DeviceHint
  cpuModel: string
}
export interface Progress {
  run: number
  runs: number
  label: string
  /** 0..1 over the whole capture */
  share: number
}
export interface CaptureResult {
  mode: Mode['mode']
  startedAt: string
  finishedAt: string
  docs: DeviceSnapshotDoc[]
  realms: Record<string, RealmResult>[]
  lies: LieSummary
  runs: RunsSummary
  server: ServerNet | null
  serverError: string
  stun: StunResult | null
  cdp: number | null
  exportNoise: ExportNoise
  probes: PageProbes
  parallel: Parallel | null
  analysis: Analysis
}

/** Getter hits when the page logs an Error: a DevTools protocol client (automation, or open DevTools) reads it. */
function cdpHits(): number {
  let hits = 0
  const e = new Error('lds-capture: a DevTools client reads this')
  Object.defineProperty(e, 'stack', { configurable: true, get: () => (hits++, '') })
  console.debug(e)
  return hits
}

export async function capture(mode: Mode, opts: CaptureOptions, onProgress: (p: Progress) => void): Promise<CaptureResult> {
  const startedAt = new Date().toISOString()
  const docs: DeviceSnapshotDoc[] = []
  const realms: Record<string, RealmResult>[] = []
  const report = (run: number, label: string, part: number) => onProgress({ run: run + 1, runs: RUNS, label, share: (run + part) / RUNS })
  for (let run = 0; run < RUNS; run++) {
    const conditions = trackConditions()
    const scale = opts.benchmarks ? 0.6 : 0.85
    const scan = await scanDevice({ localFonts: opts.localFonts, cpuModel: opts.cpuModel }, (p: CoreProgress) =>
      report(run, p.label, (p.done / Math.max(1, p.total)) * scale))
    report(run, 'workers and frames', scale)
    // server mode: every realm also asks the server which headers its requests carried
    const lies = await checkRealms(mode.mode === 'server' ? new URL('./api/net', document.baseURI).href : undefined)
    realms.push(lies.realms)
    let bench = { benchmarks: [] as DeviceSnapshotDoc['benchmarks'], errors: [] as DeviceSnapshotDoc['errors'] }
    if (opts.benchmarks) {
      bench = await runBenchmarks(SUITE_NAMES, true, (p: CoreProgress) => report(run, p.label, 0.7 + 0.3 * (p.done / Math.max(1, p.total))))
    }
    docs.push(buildDoc({
      device: opts.device,
      acceptedAt: startedAt,
      conditions: await conditions(`lds-capture run ${run + 1} of ${RUNS}`),
      observations: scan.observations,
      benchmarks: bench.benchmarks,
      errors: [...scan.errors, ...bench.errors],
    }))
  }
  const runs = summarize(docs) // before the media part, which only the first run has
  fillFromLaterRuns(docs)
  if (opts.media) {
    onProgress({ run: RUNS, runs: RUNS, label: 'camera and microphone', share: 0.99 })
    const first = docs[0]!
    try {
      const s = await navigator.mediaDevices.getUserMedia({ video: true, audio: true })
      s.getTracks().forEach((t) => t.stop())
    } catch {
      // refused or no devices: mediaModes records them as not granted
    }
    first.observations.push(...(await mediaModes(first.observations)))
  }
  let server: ServerNet | null = null
  let serverError = ''
  let stunResult: StunResult | null = null
  if (mode.mode === 'server') {
    onProgress({ run: RUNS, runs: RUNS, label: 'server', share: 0.99 })
    try {
      server = await serverNet()
    } catch (e) {
      serverError = e instanceof Error ? e.message : String(e)
    }
    if (mode.server.stun) stunResult = await stun(mode.server.stun)
  } else if (opts.publicStun) {
    stunResult = await stun(PUBLIC_STUN)
  }
  const merged = mergeRealms(realms)
  const cdp = cdpHits()
  const noise = await exportNoise()
  const probes = await pageProbes()
  onProgress({ run: RUNS, runs: RUNS, label: 'cores', share: 0.99 })
  const parallel = await measureParallel()
  const analysis = analyze({ observations: docs[0]!.observations, runs, lies: merged, server, stun: stunResult, cdp, exportNoise: noise, bench: benchAverages(docs), parallel, probes })
  return { mode: mode.mode, startedAt, finishedAt: new Date().toISOString(), docs, realms, lies: merged, runs, server, serverError, stun: stunResult, cdp, exportNoise: noise, probes, parallel, analysis }
}

/** The capture with the first run's fonts read again with a Local Font Access list that arrived after the runs (the
 *  autosave page's first tap), and the analysis made again. */
export async function withLocalFonts(r: CaptureResult, localFonts: Promise<unknown[]>): Promise<CaptureResult> {
  const fp = fontProbes({ localFonts, cpuModel: '' })
  const fresh = await Promise.all(CATALOG.fonts.map((name) => observe('fonts', name, fp[name])))
  const first = r.docs[0]!
  const doc = { ...first, observations: [...first.observations.filter((o) => o.category !== 'fonts'), ...fresh] }
  const docs = [doc, ...r.docs.slice(1)]
  const analysis = analyze({ observations: doc.observations, runs: r.runs, lies: r.lies, server: r.server, stun: r.stun, cdp: r.cdp,
    exportNoise: r.exportNoise, bench: benchAverages(r.docs), parallel: r.parallel, probes: r.probes })
  return { ...r, docs, analysis }
}

/** The first run's realms, with the lies and differences of every run. */
export function mergeRealms(runs: Record<string, RealmResult>[]): LieSummary {
  const all = runs.map(summarizeRealms)
  const first = all[0]!
  const key = (l: LieSummary['lies'][number]) => `${l.realm} ${l.api} ${l.flags.join()}`
  const lies = [...new Map(all.flatMap((s) => s.lies).map((l) => [key(l), l])).values()]
  return { ...first, lies, differs: Object.assign({}, ...all.map((s) => s.differs)) as LieSummary['differs'], css: [...new Set(all.flatMap((s) => s.css))] }
}
