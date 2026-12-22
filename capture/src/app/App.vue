<script setup lang="ts">
// lds-capture: the browser's fingerprint as the public check sites read it, a verdict with every signal explained,
// three runs with AVG ± threshold, and exports for LDS's Device Lab. Static mode keeps everything in the browser;
// server mode adds what only a server sees (TLS, HTTP/2, header order, TCP/p0f, STUN).
import { computed, onMounted, reactive, ref, shallowRef, watchEffect } from 'vue'
import { hasLocalFontAccess, requestLocalFonts } from '../core/fontCandidates'
import { COLLECTOR_VERSION } from '../core/types'
import type { DeviceHint, Json } from '../core/types'
import { uaOs } from './checks'
import type { Group, Signal } from './checks'
import OptionsPanel from './components/OptionsPanel.vue'
import Tip from './components/Tip.vue'
import StatusIcon from './components/StatusIcon.vue'
import { exportName } from '../core/capture'
import { readIceEarly } from '../core/collect/capabilities'
import { readDevicesEarly, watchInput } from '../core/collect/deep'
import { download, ldsSnapshot, report, submission } from './export'
import { firstGesturePlan } from './gesture'
import { detectMode } from './mode'
import { PUBLIC_STUN } from './net'
import { capture, RUNS, withLocalFonts } from './session'
import type { CaptureResult, Progress } from './session'

const mode = detectMode()
watchInput()
const server = mode.mode === 'server' ? mode.server : null

// ---- theme: the system's, or the visitor's choice (kept in this browser only) -----------------------------------
type Theme = 'auto' | 'light' | 'dark'
const theme = ref<Theme>('auto')
try {
  const savedTheme = localStorage.getItem('lds-capture-theme')
  if (savedTheme === 'light' || savedTheme === 'dark') theme.value = savedTheme
} catch { /* storage can be disabled */ }
watchEffect(() => {
  document.documentElement.dataset.theme = theme.value
  try {
    if (theme.value === 'auto') localStorage.removeItem('lds-capture-theme')
    else localStorage.setItem('lds-capture-theme', theme.value)
  } catch { /* keep the theme for this visit */ }
})
const nextTheme = () => (theme.value = theme.value === 'auto' ? 'dark' : theme.value === 'dark' ? 'light' : 'auto')

// ---- options and the device's name for the LDS export -----------------------------------------------------------
const ua = navigator.userAgent
const os = uaOs(ua, navigator.maxTouchPoints)
const PLATFORM: Record<string, DeviceHint['platform']> = { windows: 'windows', macos: 'macos', ios: /iPad|Macintosh/.test(ua) ? 'ipados' : 'ios', android: 'android', linux: 'linux', chromeos: 'chromeos' }
const browserName = ([
  [/(?:Firefox|FxiOS)\//, 'Firefox'],
  [/(?:Edg|EdgA|EdgiOS|Edge)\//, 'Edge'],
  [/(?:OPR|OPiOS|Opera)\//, 'Opera'],
  [/SamsungBrowser\//, 'Samsung Internet'],
  [/Vivaldi\//, 'Vivaldi'],
  [/YaBrowser\//, 'Yandex Browser'],
  [/Chromium\//, 'Chromium'],
  [/(?:Chrome|CriOS)\//, 'Chrome'],
  [/Safari\//, 'Safari'],
] as const).find(([pattern]) => pattern.test(ua))?.[1] ?? 'Browser'
// every installed font is on wherever the browser has Local Font Access (desktop Chromium); the switch is hidden elsewhere
const lfaSupported = hasLocalFontAccess()
const opts = reactive({ benchmarks: true, media: true, deep: true, lfa: lfaSupported, publicStun: false })
const device = reactive<DeviceHint>({
  name: `${{ windows: 'Windows', macos: 'macOS', ios: 'iOS', android: 'Android', linux: 'Linux', chromeos: 'ChromeOS' }[os as string] ?? 'Device'}; ${browserName}`,
  // an iPad in its default desktop mode says Macintosh; no Mac has a touch screen
  device_type: /iPad|Tablet/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1) ? 'tablet' : /Mobi|iPhone/.test(ua) ? 'phone' : /Android/.test(ua) ? 'tablet' : 'desktop',
  platform: PLATFORM[os] ?? 'other',
  description: '',
})

// ---- capture ----------------------------------------------------------------------------------------------------
const phase = ref<'idle' | 'running' | 'done' | 'error'>('idle')
const progress = ref<Progress | null>(null)
const error = ref('')
const result = shallowRef<CaptureResult | null>(null)

// ---- autosave (a server started with --autosave): capture on open, store it, and say so ------------------------------
const autosave = server?.autosave === true
const banner = ref(autosave)
const saved = ref('')
let autoStarted = false
let savedId = ''
// queryLocalFonts() needs a user gesture. Autosave starts the capture by itself 8 s after load when nobody has tapped yet;
// the first tap after that asks for the fonts, and once both the capture and the list are there, the first run's fonts
// are read again with the list and the whole capture is saved a second time, naming the run it replaces (the inbox is
// append-only: the server never rewrites a stored file, so a merge there would need its own write path).
let lateFonts: Promise<unknown[]> | null = null
async function addLateFonts(): Promise<void> {
  const fonts = lateFonts
  lateFonts = null
  const r = result.value
  if (!fonts || !r) return
  const list = await fonts.catch(() => null)
  const had = r.docs[0]?.observations.find((o) => o.category === 'fonts' && o.name === 'method')?.value === 'local_font_access'
  if (!list?.length || had) return // the capture already had the list (a permission granted earlier needs no gesture)
  result.value = await withLocalFonts(r, Promise.resolve(list))
  await autoSave(result.value, 'fonts')
}
function autoStart(): void {
  if (!autoStarted) void start()
}
/** The start without a tap: in a tab that nobody looks at the browser holds frames, timers and the camera back, so it
 *  waits until the tab is in front. */
function autoStartVisible(): void {
  if (document.visibilityState !== 'hidden') autoStart()
  else document.addEventListener('visibilitychange', autoStartVisible, { once: true })
}
// iOS gives motion and orientation events only after DeviceMotionEvent/DeviceOrientationEvent.requestPermission(), which
// works only inside a user gesture: the first tap anywhere (closing the banner, say) asks, then the capture starts. A
// click, not pointerdown: a touch's pointerdown gives no user activation, the click after it does.
let asked: Promise<unknown> | null = null
function askInGesture(): void {
  const w = window as unknown as Record<string, unknown>
  const motion = (c: unknown) => (c as { requestPermission?: () => Promise<string> } | undefined)?.requestPermission?.().catch(() => 'denied')
  // desktop Chromium: the screens by name (window management), asked only with the deep measurements on
  const screens = opts.deep && typeof w.getScreenDetails === 'function' ? (w.getScreenDetails as () => Promise<unknown>)().catch(() => 'denied') : null
  asked = Promise.all([motion(w.DeviceMotionEvent), motion(w.DeviceOrientationEvent), screens])
}
function startFromButton(): void {
  askInGesture()
  void start()
}
function firstGesture(): void {
  removeEventListener('click', firstGesture, true)
  removeEventListener('keydown', firstGesture, true)
  askInGesture()
  const plan = firstGesturePlan({ autoStarted, lfa: opts.lfa, supported: lfaSupported, done: phase.value === 'done' })
  if (plan.askFonts) lateFonts = requestLocalFonts() // the capture began without a gesture: ask now, inside this one
  if (plan.addNow) void addLateFonts()
  if (plan.start) autoStart() // before any await: its queryLocalFonts() call is still inside this gesture
}
onMounted(() => {
  if (!autosave) return
  addEventListener('click', firstGesture, { once: true, capture: true })
  addEventListener('keydown', firstGesture, { once: true, capture: true })
  // the camera and microphone at once, as the banner says; the capture starts at the first tap, or after 8 s without one
  void Promise.all([readIceEarly(RUNS), readDevicesEarly()]).then(() => navigator.mediaDevices?.getUserMedia({ video: true, audio: true })).then((s) => s?.getTracks().forEach((t) => t.stop()), () => {})
  setTimeout(autoStartVisible, 8000)
})
/** What the runs' save (before the hardware detail), the complete one and the one with late fonts share: the server
 *  stores each stage of a capture once, whatever a lost answer makes the page send again, and links them. */
let captureId = ''
type Stage = 'runs' | 'complete' | 'fonts'
const SAVED: Record<Stage, string> = {
  runs: 'The three runs are saved. The hardware detail is still being measured: please keep this page open.',
  complete: 'Saved on the server. You can close this page.',
  fonts: 'Saved on the server, with the fonts. You can close this page.',
}
/** One POST with a deadline over the whole exchange: HTTP status, or 0 without an answer. */
async function post(body: string, ms: number): Promise<[number, string]> {
  const stop = new AbortController()
  const timer = setTimeout(() => stop.abort(), ms)
  try {
    const res = await fetch('./api/autosave', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body, credentials: 'omit', signal: stop.signal })
    if (res.status === 201) savedId = String(((await res.json()) as { id?: string }).id ?? '')
    return [res.status, `HTTP ${res.status}`]
  } catch (e) {
    return [0, stop.signal.aborted ? 'no answer from the server' : e instanceof Error ? e.message : String(e)]
  } finally {
    clearTimeout(timer)
  }
}
async function autoSave(r: CaptureResult, stage: Stage): Promise<void> {
  const body = JSON.stringify({ ...submission(r), capture: captureId, stage, ...(savedId ? { replaces: savedId } : {}) })
  // the first save must not hold the hardware detail up: one try, the complete capture follows
  for (let left = stage === 'runs' ? 1 : 4; left > 0; left--) {
    const [status, why] = await post(body, stage === 'runs' ? 30000 : 60000)
    if (status === 201) {
      saved.value = SAVED[stage]
      return
    }
    saved.value = left > 1 ? `Not saved yet (${why}): trying again. Please keep this page open.` : `Not saved: ${why}.`
    if (status >= 400 && status < 500) return // the same body gets the same answer
    if (left > 1) await new Promise((next) => setTimeout(next, 3000))
  }
}

async function start(): Promise<void> {
  if (phase.value === 'running') return // the first click can also reach the Capture button
  autoStarted = true
  const localFonts = opts.lfa && lfaSupported ? requestLocalFonts() : null // inside the click: the permission needs it
  phase.value = 'running'
  error.value = ''
  sent.value = ''
  captureId = [...crypto.getRandomValues(new Uint8Array(16))].map((v) => v.toString(16).padStart(2, '0')).join('')
  savedId = ''
  progress.value = { run: 1, runs: RUNS, label: 'starting', share: 0 }
  try {
    result.value = await capture(mode, {
      benchmarks: opts.benchmarks, media: opts.media, deep: opts.deep, localFonts, asked, publicStun: opts.publicStun && !server,
      device: { ...device, name: device.name.trim() || 'Device' }, cpuModel: '',
      beforeDeep: autosave ? (r) => autoSave(r, 'runs') : undefined,
    }, (p) => (progress.value = p))
    if (autosave) {
      await autoSave(result.value, 'complete')
      await addLateFonts()
    }
    phase.value = 'done'
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
    phase.value = 'error'
  }
}

// ---- exports and sending ------------------------------------------------------------------------------------------
const token = ref('')
const hashToken = /(?:^#|&)token=([A-Za-z0-9_-]{16,128})/.exec(location.hash)?.[1]
if (hashToken) {
  token.value = hashToken
  history.replaceState(null, '', location.pathname + location.search) // the token stays out of shared links
}
const sending = ref(false)
const sent = ref('')
async function send(): Promise<void> {
  if (!result.value) return
  sending.value = true
  sent.value = ''
  try {
    const r = await fetch('./api/submit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token.value.trim()}` },
      body: JSON.stringify(submission(result.value)),
      credentials: 'omit',
    })
    sent.value = r.status === 201 ? 'Sent. The server stored this capture.' : `The server refused it (HTTP ${r.status}): ${(await r.text()).slice(0, 200)}`
  } catch (e) {
    sent.value = `Could not reach the server: ${e instanceof Error ? e.message : String(e)}`
  } finally {
    sending.value = false
  }
}
const exportLds = () => result.value && download(exportName(result.value.docs[0]!), ldsSnapshot(result.value))
const exportJson = () => result.value && download(exportName(result.value.docs[0]!).replace(/^lds-device-/, 'lds-capture-report-'), report(result.value))

// ---- views of the result ------------------------------------------------------------------------------------------
const VERDICT = {
  consistent: ['Consistent', 'Every surface tells the same story.'],
  attention: ['Needs attention', 'Some signals are unusual; open them for why.'],
  inconsistent: ['Inconsistent', 'Some surfaces contradict each other or were tampered with.'],
} as const
const GROUPS: [Group, string, string][] = [
  ['consistency', 'Consistency', 'Whether the surfaces agree: user agent, Client Hints, platform, GPU, fonts, voices, time zone, languages, screen, workers and frames.'],
  ['device', 'Device hardware', 'Whether the hardware fits the claimed device: cameras, microphones and speakers, motion sensors, speed against real devices of the class, real cores, the timer.'],
  ['tampering', 'Tampering', 'Whether a script overrides browser APIs, checked in eleven realms: the page, frames and workers; and answers a native engine never gives (WebGL, getter cost).'],
  ['automation', 'Automation', 'Traces of automated or headless browsers.'],
  ['noise', 'Noise', 'Whether values that should be stable change between runs or readouts.'],
  ['network', 'Network', 'What the server saw of the connection: TLS, HTTP/2, TCP, headers, the public address.'],
]
const groups = computed(() => {
  const a = result.value?.analysis
  if (!a) return []
  return GROUPS.map(([g, title, help]) => ({ g, title, help, items: a.signals.filter((s: Signal) => s.group === g) })).filter((x) => x.items.length)
})
const fmt = (n: number) => (Math.abs(n) >= 1000 || Number.isInteger(n) ? String(Math.round(n * 100) / 100) : n.toPrecision(4))
// every number, those that varied first: they are what the ± is for
const measured = computed(() => (result.value?.runs.rows.filter((r) => r.numeric) ?? []).sort((a, b) => Number(b.changed) - Number(a.changed)))
const varied = computed(() => measured.value.filter((r) => r.changed).length)
const noisy = computed(() => result.value?.runs.rows.filter((r) => r.changed && !r.expected) ?? [])
const showAllMeasured = ref(false)
const realmRows = computed(() => {
  const r = result.value
  if (!r) return []
  return Object.entries(r.lies.realms).map(([name, x]) => ({
    name,
    error: x.error ?? '',
    lies: r.lies.lies.filter((l) => l.realm === name).length,
    checked: x.checked ?? 0,
  }))
})
const REALM_NAME: Record<string, string> = {
  top: 'Page', frame: 'Frame', frame_nested: 'Frame in a frame', frame_worker: "Frame's worker", frame_srcdoc: 'srcdoc frame', frame_sandbox: 'Sandboxed frame',
  dedicated: 'Worker', dedicated_nested: 'Nested worker', dedicated_blob: 'Blob worker', shared: 'Shared worker', service: 'Service worker',
}
const echoRow = (k: string): Json | undefined => {
  const o = result.value?.docs[0]?.observations.find((x) => `${x.category}.${x.name}` === k)
  return o?.status === 'available' ? o.value : undefined
}
const net = computed(() => {
  const tls = echoRow('browser.tls_hello') as Record<string, Json> | undefined
  const h2 = echoRow('browser.http2') as Record<string, Json> | undefined
  const syn = echoRow('browser.tcp_syn') as Record<string, Json> | undefined
  return { tls, h2, syn }
})
const surfaces = computed(() => {
  const a = result.value?.analysis
  if (!a) return []
  return Object.entries(a.hashes).map(([cat, h]) => ({ cat, hash: h.hash, items: Object.entries(h.items) }))
})
const rawOf = (cat: string, name: string) => {
  const o = result.value?.docs[0]?.observations.find((x) => x.category === cat && x.name === name)
  return o ? JSON.stringify(o.value, null, 1) : ''
}
const short = (v: unknown) => {
  const s = typeof v === 'string' ? v : JSON.stringify(v)
  return s.length > 64 ? `${s.slice(0, 61)}…` : s
}
const copied = ref(false)
async function copyId(): Promise<void> {
  if (!result.value) return
  await navigator.clipboard?.writeText(result.value.analysis.stableId.id).catch(() => {})
  copied.value = true
  setTimeout(() => (copied.value = false), 1500)
}
const seconds = computed(() => (result.value ? Math.round((Date.parse(result.value.finishedAt) - Date.parse(result.value.startedAt)) / 1000) : 0))
</script>

<template>
  <header class="topbar">
    <div class="wrap topbar-in">
      <span class="brand">LDS Capture</span>
      <span class="chip" :data-kind="server ? 'accent' : ''">{{ server ? 'Server mode' : 'Static mode' }}</span>
      <Tip v-if="autosave" label="mode" text="This server automatically saves each capture, including the report, stable ID and connection details." />
      <Tip v-else-if="server" label="mode" text="This page shows what the server saw of the connection. No capture is stored unless you send it with a token." />
      <Tip v-else label="mode" text="Your capture stays in this browser. If you enable public STUN, that service sees your IP address." />
      <span class="grow" />
      <button type="button" class="btn btn-text" :aria-label="`Theme: ${theme}`" @click="nextTheme">
        {{ theme === 'auto' ? 'Auto' : theme === 'dark' ? 'Dark' : 'Light' }}
      </button>
    </div>
  </header>

  <main class="wrap stack">
    <section class="card hero" aria-labelledby="h-capture">
      <div class="row">
        <h1 id="h-capture">Browser fingerprint</h1>
        <Tip label="what this page does" text="The page reads browser and device details three times and checks whether they agree. You can inspect each signal and see why it counts. No analytics or cookies." />
      </div>
      <p class="muted">Capture runs the collection {{ RUNS }} times and compares the runs.</p>
      <div class="row actions">
        <button type="button" class="btn btn-filled btn-lg" :disabled="phase === 'running'" @click="startFromButton">
          {{ phase === 'running' ? 'Capturing…' : phase === 'done' ? 'Capture again' : 'Capture' }}
        </button>
        <OptionsPanel :opts="opts" :device="device" :lfa-supported="lfaSupported" :static-mode="!server" :autosave="autosave" :disabled="phase === 'running'" :stun-host="PUBLIC_STUN.replace('stun:', '')" />
      </div>
      <div v-if="phase === 'running' && progress" class="stack-sm" role="status" aria-live="polite">
        <div class="bar" role="progressbar" aria-label="Capture progress" :aria-valuenow="Math.round(progress.share * 100)" aria-valuemin="0" aria-valuemax="100">
          <i :style="{ width: `${Math.round(progress.share * 100)}%` }" />
        </div>
        <p class="muted small">Run {{ Math.min(progress.run, progress.runs) }} of {{ progress.runs }} · <span class="mono">{{ progress.label }}</span></p>
      </div>
      <p v-if="phase === 'error'" class="note" data-kind="bad" role="alert">The capture failed: {{ error }}</p>
    </section>

    <template v-if="result">
      <section class="card verdict" :data-verdict="result.analysis.verdict" aria-labelledby="h-verdict">
        <div class="verdict-head">
          <StatusIcon :status="result.analysis.verdict === 'consistent' ? 'pass' : result.analysis.verdict === 'attention' ? 'warn' : 'fail'" />
          <div>
            <h2 id="h-verdict" class="verdict-title">{{ VERDICT[result.analysis.verdict][0] }}</h2>
            <p class="muted">{{ VERDICT[result.analysis.verdict][1] }}</p>
          </div>
        </div>
        <div class="chips" aria-label="Signal counts">
          <span class="chip" data-kind="ok">{{ result.analysis.counts.pass }} pass</span>
          <span class="chip" data-kind="warn">{{ result.analysis.counts.warn }} warning</span>
          <span class="chip" data-kind="bad">{{ result.analysis.counts.fail }} fail</span>
          <span class="chip">{{ result.runs.runs }} runs · {{ seconds }} s</span>
        </div>
        <div class="id-row">
          <span class="muted small">Stable ID</span>
          <code class="mono id">{{ result.analysis.stableId.id }}</code>
          <button type="button" class="btn btn-text small" @click="copyId">{{ copied ? 'Copied' : 'Copy' }}</button>
          <Tip label="stable ID" :text="`A hash of ${result.analysis.stableId.components.length} components that agreed across runs, such as screen size, fonts and default form controls.${result.analysis.stableId.excluded.length ? ' Excluded because they changed: ' + result.analysis.stableId.excluded.join(', ') + '.' : ''} The page computes this ID locally and includes it in the report when a capture is saved or sent.`" />
        </div>
        <div class="row actions">
          <button type="button" class="btn btn-tonal" @click="exportLds">Export for LDS</button>
          <Tip label="export for LDS" text="The first run's snapshot (lds.device-snapshot), as LDS's Device Lab imports it: Device Lab → Import." />
          <button type="button" class="btn btn-outlined" @click="exportJson">Export JSON</button>
          <Tip label="export JSON" text="Everything: the three runs, the realms, the server's view and the analysis." />
        </div>
        <div v-if="server?.submit && !autosave" class="stack-sm send">
          <div class="row">
            <label class="field grow">Server token<input v-model="token" type="password" autocomplete="off" spellcheck="false" placeholder="from the server's operator"></label>
            <button type="button" class="btn btn-filled" :disabled="sending || token.trim().length < 16" @click="send">Send to server</button>
            <Tip label="send to server" text="Off until you press it: the capture stays in this browser otherwise. The server stores the run in its inbox for LDS; the token comes from whoever runs the server." />
          </div>
          <p v-if="sent" class="small" role="status">{{ sent }}</p>
        </div>
      </section>

      <section v-for="grp in groups" :key="grp.g" class="card" :aria-labelledby="`h-${grp.g}`">
        <div class="row">
          <h2 :id="`h-${grp.g}`">{{ grp.title }}</h2>
          <Tip :label="grp.title" :text="grp.help" />
        </div>
        <ul class="signals">
          <li v-for="s in grp.items" :key="s.id" class="signal">
            <StatusIcon :status="s.status" />
            <div class="signal-main">
              <span class="signal-title">{{ s.title }}</span>
              <span class="signal-value mono">{{ s.value }}</span>
            </div>
            <Tip :label="s.title" :text="s.help" />
          </li>
        </ul>
      </section>

      <section class="card" aria-labelledby="h-runs">
        <div class="row">
          <h2 id="h-runs">Three runs</h2>
          <Tip label="three runs" text="AVG is the mean of the runs; ± is the allowed threshold, the farther Tukey fence (Q1 − 1.5·IQR, Q3 + 1.5·IQR) from the mean, and stability follows LDS Device Lab's rule for benchmarks (unstable above 15 % variation). Values that must not change and did are listed as noise." />
        </div>
        <p class="muted small">{{ result.runs.rows.length }} values compared · {{ result.runs.rows.filter((r) => !r.changed).length }} identical · {{ noisy.length }} changed by noise · measurements that vary: {{ result.runs.varying.length }}</p>
        <div v-if="noisy.length" class="stack-sm">
          <h3>Noise or randomisation detected</h3>
          <div class="table-wrap" tabindex="0" role="region" aria-label="Values that changed between runs">
            <table>
              <thead><tr><th scope="col">Value</th><th v-for="i in result.runs.runs" :key="i" scope="col">Run {{ i }}</th></tr></thead>
              <tbody>
                <tr v-for="r in noisy.slice(0, 40)" :key="r.path"><td class="mono">{{ r.path }}</td><td v-for="(x, i) in r.values" :key="i" class="mono">{{ short(x) }}</td></tr>
              </tbody>
            </table>
          </div>
          <p v-if="noisy.length > 40" class="muted small">and {{ noisy.length - 40 }} more in Export JSON</p>
        </div>
        <div v-if="measured.length" class="stack-sm">
          <h3>Numbers: AVG ± threshold</h3>
          <p class="muted small">{{ varied }} of {{ measured.length }} numbers varied between the runs</p>
          <div class="table-wrap" tabindex="0" role="region" aria-label="Numbers: average and threshold">
            <table>
              <thead><tr><th scope="col">Value</th><th scope="col">AVG</th><th scope="col">±</th><th scope="col">Median</th><th scope="col">CV</th><th scope="col">Stability</th></tr></thead>
              <tbody>
                <tr v-for="r in measured.slice(0, showAllMeasured ? 500 : Math.max(varied, 8))" :key="r.path">
                  <td class="mono">{{ r.path }}</td>
                  <td class="mono num">{{ fmt(r.numeric!.avg) }}</td>
                  <td class="mono num">{{ fmt(r.numeric!.threshold) }}</td>
                  <td class="mono num">{{ fmt(r.numeric!.median) }}</td>
                  <td class="mono num">{{ (r.numeric!.cv * 100).toFixed(1) }} %</td>
                  <td><span class="chip" :data-kind="r.numeric!.stability === 'stable' ? 'ok' : 'warn'">{{ r.numeric!.stability }}</span></td>
                </tr>
              </tbody>
            </table>
          </div>
          <button v-if="measured.length > Math.max(varied, 8)" type="button" class="btn btn-text small" @click="showAllMeasured = !showAllMeasured">
            {{ showAllMeasured ? 'Show fewer' : `Show all ${measured.length}${measured.length > 500 ? ' (first 500; all in Export JSON)' : ''}` }}
          </button>
        </div>
      </section>

      <section class="card" aria-labelledby="h-realms">
        <div class="row">
          <h2 id="h-realms">Realms</h2>
          <Tip label="realms" text="The same tampering checks in the page, three frames, a frame's worker and five workers. An override has to reach and hide in each one; one that misses a realm shows there." />
        </div>
        <ul class="realms">
          <li v-for="r in realmRows" :key="r.name" class="realm" :data-state="r.error ? 'na' : r.lies ? 'bad' : 'ok'">
            <span class="realm-name">{{ REALM_NAME[r.name] ?? r.name }}</span>
            <span class="small muted">{{ r.error ? 'not available' : r.lies ? `${r.lies} lies` : `${r.checked} APIs clean` }}</span>
            <Tip v-if="r.error" :label="`${REALM_NAME[r.name] ?? r.name} unavailable`" :text="r.error" />
          </li>
        </ul>
        <div v-if="result.lies.lies.length" class="table-wrap" tabindex="0" role="region" aria-label="Lies by realm">
          <table>
            <thead><tr><th scope="col">Realm</th><th scope="col">API</th><th scope="col">What a native one never shows</th></tr></thead>
            <tbody><tr v-for="l in result.lies.lies.slice(0, 60)" :key="l.realm + l.api"><td>{{ REALM_NAME[l.realm] ?? l.realm }}</td><td class="mono">{{ l.api }}</td><td class="mono">{{ l.flags.join(', ') }}</td></tr></tbody>
          </table>
        </div>
      </section>

      <section class="card" aria-labelledby="h-net">
        <div class="row">
          <h2 id="h-net">Connection</h2>
          <Tip label="connection" text="TLS (JA3, JA4), HTTP/2 (Akamai), HTTP header order, the TCP SYN (p0f) and the public address only a server sees. GitHub Pages cannot show them; your own lds-capture server can." />
        </div>
        <p v-if="!server" class="note">These checks need your own server. <span class="muted">Your capture stays in this browser.</span></p>
        <dl v-else class="facts">
          <template v-if="result.server">
            <dt>Address</dt><dd class="mono">{{ result.server.ip }}</dd>
            <template v-if="result.server.p0f"><dt>p0f</dt><dd class="mono">{{ result.server.p0f.os ?? '?' }} {{ result.server.p0f.flavor ?? '' }} · {{ result.server.p0f.link ?? '?' }} · distance {{ result.server.p0f.distance ?? '?' }}{{ result.server.p0f.uptime_min ? ` · up ${Math.round(result.server.p0f.uptime_min / 60)} h` : '' }}</dd></template>
            <template v-else><dt>p0f</dt><dd class="muted">{{ result.server.p0f_note }}</dd></template>
            <dt>Header order</dt><dd class="mono">{{ result.server.headers.map(([k]) => k).join(', ') }}</dd>
          </template>
          <template v-else><dt>Server</dt><dd class="muted">{{ result.serverError || 'no answer' }}</dd></template>
          <template v-if="net.tls"><dt>JA4</dt><dd class="mono">{{ net.tls.ja4 }}</dd><dt>JA3</dt><dd class="mono">{{ net.tls.ja3_hash }}</dd></template>
          <template v-else><dt>TLS</dt><dd class="muted">no network echo on this server</dd></template>
          <template v-if="net.h2"><dt>HTTP/2</dt><dd class="mono">{{ net.h2.akamai_fingerprint }}</dd></template>
          <template v-if="net.syn"><dt>TCP SYN</dt><dd class="mono">{{ net.syn.p0f }}</dd></template>
        </dl>
        <dl v-if="result.stun" class="facts">
          <dt>WebRTC address</dt><dd class="mono">{{ result.stun.public.join(', ') || result.stun.error }}</dd>
        </dl>
      </section>

      <section class="card" aria-labelledby="h-surfaces">
        <div class="row">
          <h2 id="h-surfaces">Surfaces</h2>
          <Tip label="surfaces" text="Every value the page read, by area, with a hash per value and per area. Open a value for the raw reading of the first run." />
        </div>
        <details v-for="s in surfaces" :key="s.cat" class="surface">
          <summary><span class="surface-name">{{ s.cat }}</span><code class="mono small muted">{{ s.hash }}</code></summary>
          <ul class="items">
            <li v-for="[name, h] in s.items" :key="name">
              <details>
                <summary><span class="mono">{{ name }}</span><code class="mono small muted">{{ h }}</code></summary>
                <pre class="raw">{{ rawOf(s.cat, name) }}</pre>
              </details>
            </li>
          </ul>
        </details>
      </section>
    </template>

    <p v-if="saved" class="small muted" role="status">{{ saved }}</p>
    <footer class="muted small foot">
      lds-capture · collector {{ COLLECTOR_VERSION }} · no analytics, no cookies<template v-if="!server">, no capture uploads</template>
    </footer>
  </main>

  <aside v-if="banner" class="banner" role="region" aria-label="Notice">
    <p>This page is for authorized persons only. All data collected on this page is stored automatically on this server. Your browser may ask for camera and microphone access on opening the page. If you don't know what this is, please leave.</p>
    <button type="button" class="btn btn-filled" @click="banner = false">Close</button>
  </aside>
</template>
