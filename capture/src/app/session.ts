// One capture: the whole collection three times (each a fresh run: new workers, frames and echo requests), the eleven-realm
// tampering check per run, then the server's view and WebRTC's public address, and the analysis.
import { SUITE_NAMES } from '../core/bench'
import { buildDoc, runBenchmarks, scanDevice, trackConditions } from '../core/capture'
import type { Progress as CoreProgress } from '../core/capture'
import { CATALOG, observe, withTimeout } from '../core/collect/catalog'
import { probes as fontProbes } from '../core/collect/fonts'
import { collectDeep, readDevicesEarly } from '../core/collect/deep'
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
import { beginLog } from './resume'
import type { DeepLog, Pending } from './resume'
import type { Kept } from './keep'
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
  /** the once-per-capture measurements of the hardware and the system (collect/deep), about 25 s */
  deep: boolean
  /** queryLocalFonts() started inside the click (Chromium desktop), or null */
  localFonts: Promise<unknown[]> | null
  /** what else the click asked for (motion sensors, the list of screens): the runs wait for the answers */
  asked: Promise<unknown> | null
  /** static mode: ask a public STUN server for the public address (it sees the visitor's IP) */
  publicStun: boolean
  device: DeviceHint
  cpuModel: string
  /** the capture as it stands before the deep part: kept somewhere, a page that dies there loses only that part */
  beforeDeep?: (r: CaptureResult) => Promise<void>
  /** the saves of this capture, for the page that goes on with it (resume.ts) */
  kept?: Kept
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

/** The screen stays on where the browser can: a phone that dims stops the frames and the timers. The browser drops the
 *  lock when the page is hidden: it is taken again each time the page is back. The answer lets go of it. */
function stayAwake(): () => void {
  let lock: WakeLockSentinel | null = null
  let over = false
  const drop = (l: WakeLockSentinel | null) => void l?.release().catch(() => null)
  const take = () => {
    if (over || document.visibilityState !== 'visible') return
    navigator.wakeLock?.request('screen').then((l) => (over ? drop(l) : (lock = l)), () => null)
  }
  document.addEventListener('visibilitychange', take)
  take()
  return () => {
    over = true
    document.removeEventListener('visibilitychange', take)
    drop(lock)
  }
}

/** One question for the camera and the microphone, its stream stopped at once, also when the answer comes too late. */
async function askCapture(ms: number): Promise<boolean> {
  const stop = (s: MediaStream) => s.getTracks().forEach((t) => t.stop())
  let answer: Promise<MediaStream> | undefined
  try {
    answer = navigator.mediaDevices.getUserMedia({ video: true, audio: true })
    stop(await withTimeout(answer, ms))
    return true
  } catch {
    answer?.then(stop, () => null)
    return false // refused, no devices or no answer: mediaModes records them as not granted
  }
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
  const letGo = stayAwake()
  try {
    return await captureAwake(mode, opts, onProgress)
  } finally {
    letGo()
  }
}

// every step after the runs has a deadline: one that never answers must not lose the three runs behind it
async function captureAwake(mode: Mode, opts: CaptureOptions, onProgress: (p: Progress) => void): Promise<CaptureResult> {
  const startedAt = new Date().toISOString()
  if (opts.deep) await readDevicesEarly() // before the camera part asks
  await withTimeout(opts.asked ?? Promise.resolve(), 20000).catch(() => null)
  const docs: DeviceSnapshotDoc[] = []
  const realms: Record<string, RealmResult>[] = []
  const runsShare = opts.deep ? 0.75 : 0.99
  const report = (run: number, label: string, part: number) => onProgress({ run: run + 1, runs: RUNS, label, share: ((run + part) / RUNS) * runsShare })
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
  let camera = false
  if (opts.media) {
    onProgress({ run: RUNS, runs: RUNS, label: 'camera and microphone', share: runsShare })
    const first = docs[0]!
    camera = await askCapture(60000)
    first.observations.push(...(await withTimeout(mediaModes(first.observations), 150000).catch(() => [])))
  }
  let server: ServerNet | null = null
  let serverError = ''
  let stunResult: StunResult | null = null
  if (mode.mode === 'server') {
    onProgress({ run: RUNS, runs: RUNS, label: 'server', share: runsShare })
    try {
      server = await withTimeout(serverNet(), 15000)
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
  onProgress({ run: RUNS, runs: RUNS, label: 'cores', share: runsShare })
  const parallel = await measureParallel()
  const analysis = analyze({ observations: docs[0]!.observations, runs, lies: merged, server, stun: stunResult, cdp, exportNoise: noise, bench: benchAverages(docs), parallel, probes })
  const result: CaptureResult = { mode: mode.mode, startedAt, finishedAt: new Date().toISOString(), docs, realms, lies: merged, runs, server, serverError, stun: stunResult, cdp, exportNoise: noise, probes, parallel, analysis }
  if (opts.deep) {
    // after the runs, so that nothing here changes what they read
    await Promise.resolve(opts.beforeDeep?.(result)).catch(() => null)
    const log = await beginLog({ result, camera, kept: opts.kept ?? null })
    await hardwareDetail(mode, result, camera, onProgress, runsShare, log)
  }
  return result
}

async function hardwareDetail(mode: Mode, result: CaptureResult, camera: boolean, onProgress: (p: Progress) => void, from: number, log: DeepLog | null, had?: Pending['observations']): Promise<void> {
  const at = (path: string) => new URL(path, document.baseURI).href
  result.docs[0]!.observations.push(...(await collectDeep({
    instructionSetUrl: at('./instruction-set.js'), headersUrl: mode.mode === 'server' ? at('./api/headers') : '', camera,
  }, (label, part) => onProgress({ run: RUNS, runs: RUNS, label, share: from + (0.99 - from) * part }), log, had)))
  result.finishedAt = new Date().toISOString()
  await log?.clear()
}

/** The rest of a capture whose page died in the hardware detail: everything but the measurement that ended it. */
export async function resumeCapture(mode: Mode, was: Pending, log: DeepLog, onProgress: (p: Progress) => void): Promise<CaptureResult> {
  const letGo = stayAwake()
  try {
    await readDevicesEarly()
    await hardwareDetail(mode, was.result, was.camera, onProgress, 0.75, log, was.observations)
    return was.result
  } finally {
    letGo()
  }
}

/** The capture with the first run's fonts read again with a Local Font Access list that arrived after the runs (the
 *  autosave page's first tap), and the analysis made again. */
export async function withLocalFonts(r: CaptureResult, localFonts: Promise<unknown[]>): Promise<CaptureResult> {
  const fp = fontProbes({ localFonts, cpuModel: '' })
  const fresh = await Promise.all(CATALOG.fonts.map((name) => observe('fonts', name, fp[name])))
  const first = r.docs[0]!
  const names = new Set<string>(CATALOG.fonts) // the hardware detail's font measurements stay
  const doc = { ...first, observations: [...first.observations.filter((o) => o.category !== 'fonts' || !names.has(o.name)), ...fresh] }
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
