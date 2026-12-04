// Local checks before a capture leaves the page: document shape, statistics recomputed from the samples, catalog
// completeness and obvious contradictions. LDS validates again (backend/lds/devicelab/validator.py) on import.
import { CATALOG } from './collect/catalog'
import { close, computeStats, outliers, stability } from './stats'
import { CATEGORIES, SNAPSHOT_FORMAT } from './types'
import type { DeviceSnapshotDoc, Issue, Json, ValidationStatus } from './types'

const MAX_BYTES = 4 * 1024 * 1024
const NAME = /^[a-z0-9_]+(\.[a-z0-9_]+)*$/
const BENCH = /^(cpu|gpu|audio|runtime)\.[a-z0-9_]{1,48}$/
const STATUSES = ['available', 'unavailable', 'unsupported', 'denied', 'error', 'user_declared']
const METHODS = ['api', 'measurement', 'probe', 'derived', 'user']
const STABILITY = ['stable', 'unstable', 'failed', 'skipped']
const STATS = ['n', 'median', 'min', 'max', 'p95', 'mean', 'variance', 'stdev', 'cv'] as const

export function validateLocal(doc: DeviceSnapshotDoc): { status: ValidationStatus; issues: Issue[] } {
  const issues: Issue[] = []
  const add = (severity: Issue['severity'], area: Issue['area'], code: string, message: string, parameter: string | null = null) =>
    issues.push({ code, severity, area, category: parameter?.split('.')[0] ?? null, parameter, message, hint: '' })

  // structure
  if (doc.format !== SNAPSHOT_FORMAT || doc.schema_version !== 1) add('error', 'structure', 'format', 'not an lds.device-snapshot v1 document')
  if (Number.isNaN(Date.parse(doc.captured_at))) add('error', 'structure', 'captured_at', 'captured_at is not a date')
  if (!doc.device.name.trim() || doc.device.name.length > 128) add('error', 'structure', 'device_name', 'device name must be 1-128 characters')
  if (new TextEncoder().encode(JSON.stringify(doc)).length > MAX_BYTES) add('error', 'structure', 'size', 'document is larger than 4 MiB')
  const seen = new Set<string>()
  for (const o of doc.observations) {
    const key = `${o.category}.${o.name}`
    if (!CATEGORIES.includes(o.category) || !NAME.test(o.name)) add('error', 'structure', 'observation_name', `bad observation name ${key}`, key)
    if (!STATUSES.includes(o.status) || !METHODS.includes(o.method)) add('error', 'structure', 'observation_status', `bad status or method on ${key}`, key)
    if (seen.has(key)) add('error', 'structure', 'duplicate', `${key} appears twice`, key)
    seen.add(key)
  }
  if (doc.observations.length) {
    for (const c of CATEGORIES) {
      for (const n of CATALOG[c]) if (!seen.has(`${c}.${n}`)) add('warning', 'structure', 'missing', `${c}.${n} was not reported`, `${c}.${n}`)
    }
  }
  const names = new Set<string>()
  for (const b of doc.benchmarks) {
    if (!BENCH.test(b.name) || b.name.split('.')[0] !== b.category) add('error', 'structure', 'benchmark_name', `bad benchmark name ${b.name}`, b.name)
    if (names.has(b.name)) add('error', 'structure', 'duplicate', `${b.name} appears twice`, b.name)
    names.add(b.name)
    if (!STABILITY.includes(b.stability)) add('error', 'structure', 'stability', `bad stability on ${b.name}`, b.name)
    if (b.samples.some((x) => !Number.isFinite(x) || x < 0)) add('error', 'structure', 'samples', `${b.name}: samples must be finite, non-negative`, b.name)
    const s = computeStats(b.samples)
    const statsOk = s === null ? b.stats === null : b.stats !== null && STATS.every((k) => close(s[k], b.stats![k]))
    if (!statsOk) add('error', 'structure', 'stats_mismatch', `${b.name}: statistics do not match the samples`, b.name)
    const out = outliers(b.samples)
    if (JSON.stringify(out) !== JSON.stringify(b.outliers)) add('error', 'structure', 'outliers_mismatch', `${b.name}: outliers do not match the samples`, b.name)
    const want = stability(s, out.length, Boolean(b.error) || b.correct === false)
    if (want !== b.stability) add('error', 'structure', 'stability_mismatch', `${b.name}: stability is ${b.stability}, the samples say ${want}`, b.name)
  }

  // logic
  const v = (c: string, n: string): Json | undefined => {
    const o = doc.observations.find((x) => x.category === c && x.name === n)
    return o && (o.status === 'available' || o.status === 'user_declared') ? o.value : undefined
  }
  const model = doc.observations.find((o) => o.category === 'cpu' && o.name === 'model')
  if (model?.status === 'available') add('error', 'logic', 'cpu_model_available', 'a browser cannot read the CPU model', 'cpu.model')
  if (v('fonts', 'complete') === true && v('fonts', 'method') !== 'local_font_access') {
    add('error', 'logic', 'fonts_complete', 'a font list is complete only with Local Font Access', 'fonts.complete')
  }
  if (v('gpu', 'webgl.available') === true && v('gpu', 'webgl.version') === undefined) {
    add('error', 'logic', 'webgl_version', 'WebGL is available but has no version', 'gpu.webgl.version')
  }
  for (const d of ['width', 'height']) {
    const avail = v('display', `avail_${d}`)
    const scr = v('display', `screen_${d}`)
    if (typeof avail === 'number' && typeof scr === 'number' && avail > scr) {
      add('error', 'logic', 'avail_gt_screen', `available ${d} is larger than the screen`, `display.avail_${d}`)
    }
  }
  const os = v('platform', 'os_family')
  const hint = doc.device.platform
  const sameOs = os === hint || (hint === 'ipados' && os === 'ios') || (hint === 'ios' && os === 'ipados')
  if (typeof os === 'string' && os !== 'unknown' && hint !== 'other' && !sameOs) {
    add('error', 'logic', 'platform_contradiction', `the browser reports ${os}, the device is declared as ${hint}`, 'platform.os_family')
  }
  const engine = v('browser', 'engine')
  if ((v('browser', 'family') === 'safari' || os === 'ios' || os === 'ipados') && engine !== undefined && engine !== 'webkit') {
    add('error', 'logic', 'engine_contradiction', `engine ${String(engine)} is impossible for Safari or iOS`, 'browser.engine')
  }
  if (v('platform', 'mobile') === true && v('browser', 'max_touch_points') === 0) {
    add('warning', 'logic', 'mobile_no_touch', 'a mobile device without touch points', 'browser.max_touch_points')
  }
  // the browser's own readout noise (Safari's fingerprinting protection, Brave's farbling): see backend devicelab/noise.py
  for (const [cat, name, what] of [['render', 'canvas_noise', 'canvas'], ['audio', 'noise', 'audio']] as const) {
    const p = v(cat, name) as { exact?: boolean; repeat_same?: boolean } | undefined
    if (p && (p.exact === false || p.repeat_same === false)) {
      add('warning', 'logic', 'browser_noise', `this browser adds noise to ${what} readouts: they are not the device's own values; turn its fingerprinting protection off (Safari) or Shields down (Brave) and capture again`, `${cat}.${name}`)
    }
  }

  // performance
  for (const b of doc.benchmarks) {
    if (b.stability === 'failed') add('warning', 'performance', 'benchmark_failed', `${b.name} failed: ${b.error || 'wrong result'}`, b.name)
    else if (b.stability === 'unstable') add('warning', 'performance', 'benchmark_unstable', `${b.name} is unstable (cv ${b.stats?.cv.toFixed(2)})`, b.name)
  }
  if (doc.benchmarks.length && doc.conditions.visibility === 'hidden') {
    add('warning', 'performance', 'hidden', 'the page was hidden during measurement; browsers throttle hidden pages')
  }
  if (doc.benchmarks.length && doc.conditions.battery?.charging === false) {
    add('warning', 'performance', 'battery', 'running on battery; the OS may throttle the CPU')
  }

  const status: ValidationStatus = issues.some((i) => i.severity === 'error')
    ? 'INVALID'
    : issues.some((i) => i.severity === 'warning')
      ? 'PARTIALLY_VALID'
      : 'VALID'
  return { status, issues }
}
