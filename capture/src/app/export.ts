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
 *  first run's document is the snapshot: it is sent once, null in the report, and the server stores the report whole. */
export function submission(r: CaptureResult): Record<string, unknown> {
  const whole = report(r) as { runs: { docs: unknown[] } }
  return { snapshot: ldsSnapshot(r), report: { ...whole, runs: { ...whole.runs, docs: [null, ...whole.runs.docs.slice(1)] } } }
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
