// Exports. "For LDS": the first run's snapshot, an lds.device-snapshot document exactly as LDS's Device Lab imports it
// (Device Lab → Import; LDS validates it again). "JSON": every run, the realms, the server's view and the analysis.
import { COLLECTOR_VERSION } from '../core/types'
import type { DeviceSnapshotDoc } from '../core/types'
import type { CaptureResult } from './session'

export const REPORT_FORMAT = 'lds-capture.report'
export const REPORT_VERSION = 1

export function ldsSnapshot(r: Pick<CaptureResult, 'docs'>): DeviceSnapshotDoc {
  return structuredClone(r.docs[0]!)
}

export function report(r: CaptureResult): Record<string, unknown> {
  return {
    format: REPORT_FORMAT,
    version: REPORT_VERSION,
    collector_version: COLLECTOR_VERSION,
    mode: r.mode,
    started_at: r.startedAt,
    finished_at: r.finishedAt,
    analysis: r.analysis,
    runs: { summary: { ...r.runs, rows: r.runs.rows.filter((x) => x.changed || x.numeric) }, docs: r.docs },
    realms: r.realms,
    lies: r.lies,
    server: r.server,
    server_error: r.serverError,
    stun: r.stun,
    cdp: r.cdp,
    export_noise: r.exportNoise,
    probes: r.probes,
    parallel: r.parallel,
  }
}

/** What the server's POST ./api/submit takes: a capture run ({snapshot}, which LDS imports as such) and the report. The
 *  first run's document is the snapshot: it is sent once, null in the report, and the server stores the report whole. The
 *  installed fonts, a list that can fill a megabyte, are left out of a later run that has the same ones. */
export function submission(r: CaptureResult): Record<string, unknown> {
  const whole = report(r) as { runs: Record<string, unknown> }
  const faces = (d: DeviceSnapshotDoc | undefined) => d?.observations.find((o) => o.category === 'fonts' && o.name === 'faces' && o.value !== null)
  const first = r.docs[0]!
  const list = JSON.stringify(faces(first)?.value)
  const lean = (d: DeviceSnapshotDoc): DeviceSnapshotDoc => {
    const own = faces(d)
    if (!own || JSON.stringify(own.value) !== list) return d
    return { ...d, observations: d.observations.map((o) => (o === own ? { ...o, value: null, note: 'the same list as in the first run' } : o)) }
  }
  return { snapshot: first, report: { ...whole, runs: { ...whole.runs, docs: [null, ...r.docs.slice(1).map(lean)] } } }
}

/** The server's limit (MAX_BODY), with a little room. */
const MAX_BYTES = 4 * 1024 * 1024 - 4096

/** submission() as the body of a request. One the server would refuse for its size goes without the later runs'
 *  documents, and if that is not enough without the list of installed fonts; the comparison of the runs stays in it. */
export function submissionBody(r: CaptureResult, more: Record<string, unknown> = {}, max = MAX_BYTES): string {
  const all = { ...submission(r), ...more } as { snapshot: DeviceSnapshotDoc; report: { runs: Record<string, unknown> } }
  const fits = (text: string) => new Blob([text]).size <= max
  const whole = JSON.stringify(all)
  if (fits(whole)) return whole
  const report = (left_out: string) => ({ ...all.report, runs: { ...all.report.runs, docs: [null], left_out } })
  const first = JSON.stringify({ ...all, report: report('the later runs\' documents: the capture was too large') })
  if (fits(first)) return first
  const observations = all.snapshot.observations.map((o) => (o.category === 'fonts' && o.name === 'faces' && Array.isArray(o.value)
    ? { ...o, value: null, status: 'unavailable', note: `too large to send: ${o.value.length} fonts` } : o))
  return JSON.stringify({ ...all, snapshot: { ...all.snapshot, observations }, report: report('the later runs\' documents and the installed fonts: the capture was too large') })
}

export function download(name: string, data: unknown): void {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.append(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10000)
}
