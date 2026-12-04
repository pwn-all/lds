// Device hardware against the claimed device: cameras (how many, which way they face, their names and controls),
// microphones and speakers, motion sensors, processing speed against real devices of the class, real parallel cores
// against hardwareConcurrency, and the timer's resolution. Pure: it reads observations and measurements only.
import type { DeviceSnapshotDoc, Json } from '../core/types'
import type { Parallel } from './parallel'
import RANGES from './speed-ranges.json'

export type Kind = 'android-phone' | 'ios-phone' | 'macos' | 'windows' | 'linux'
export interface Claimed {
  /** a phone or tablet by its user agent (iPadOS Safari presents a Mac UA with touch) */
  phone: boolean
  os: string
  engine: 'chromium' | 'webkit' | 'other'
  kind: Kind | null
}
export interface Bench {
  name: string
  version: number
  /** the median, ms (the runs' average when the collection ran several times) */
  median: number
}
export interface HwSignal {
  id: string
  status: 'pass' | 'warn' | 'fail' | 'info'
  title: string
  value: string
  help: string
}

type Rec = Record<string, Json>
const rec = (v: Json | undefined): Rec | null => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Rec) : null)

// names, not localised: Android's camera2 ids, virtual cameras, desktop webcams
const ANDROID_CAM = /^camera2? \d+, facing (front|back|external)/i
const VIRTUAL_CAM = /OBS|virtual|ManyCam|Snap Camera|XSplit|Camo\b|DroidCam|NDI|mmhmm|e2eSoft|SplitCam|vMix|CamTwist|v4l2loopback|dummy|fake/i
const WEBCAM = /FaceTime|Integrated (Webcam|Camera)|HD (Web)?cam|Webcam|USB|Logitech|Razer|Brio|LifeCam|C9\d\d\b|Insta360|Elgato/i
// benchmarks that measure the display or the browser's timer clamps, not speed
const NOT_SPEED = new Set(['gpu.frame_time', 'runtime.timer_latency', 'runtime.event_loop'])

interface Camera {
  label: string
  facing: string | null
  torch: boolean
  zoom: boolean
  focus: boolean
  fourThree: boolean
}

/** The cameras with what is known of each: media_devices' list, camera_modes' settings and capabilities. */
export function cameras(devices: Json | undefined, modes: Json | undefined): Camera[] {
  const list = Array.isArray(devices) ? (devices as Rec[]).filter((d) => d?.kind === 'videoinput') : []
  const m = rec(modes)
  const detail = [rec(m?.main), ...((Array.isArray(m?.cameras) ? m!.cameras : []) as Json[]).map(rec)].filter(Boolean) as Rec[]
  const out: Camera[] = list.map((d) => ({ label: String(d.label ?? ''), facing: (d.facing as string | null) ?? null, torch: false, zoom: false, focus: false, fourThree: false }))
  for (const c of detail) {
    const s = rec(c.settings) ?? {}
    const caps = rec(c.capabilities) ?? {}
    const label = String(c.label ?? '')
    let cam = out.find((x) => x.label && x.label === label)
    if (!cam) out.push((cam = { label, facing: null, torch: false, zoom: false, focus: false, fourThree: false }))
    cam.facing ??= (s.facingMode as string | undefined) ?? null
    cam.torch ||= caps.torch === true || (Array.isArray(caps.torch) && caps.torch.includes(true as never))
    cam.zoom ||= !!rec(caps.zoom)
    cam.focus ||= !!rec(caps.focusDistance) || (Array.isArray(caps.focusMode) && (caps.focusMode as Json[]).length > 1)
    const ar = Number(s.aspectRatio)
    cam.fourThree ||= Math.abs(ar - 4 / 3) < 0.02 || Math.abs(ar - 3 / 4) < 0.02
  }
  return out
}

export function hardware(c: Claimed, v: (k: string) => Json | undefined, bench: Bench[], par: Parallel | null): HwSignal[] {
  const out: HwSignal[] = []
  const add = (id: string, status: HwSignal['status'], title: string, value: string, help: string) => out.push({ id, status, title, value, help })
  const devices = Array.isArray(v('capabilities.media_devices')) ? (v('capabilities.media_devices') as Rec[]) : null
  const perm = rec(v('capabilities.permissions')) ?? {}
  const cams = cameras(v('capabilities.media_devices'), v('capabilities.camera_modes'))
  const labelled = cams.some((x) => x.label)

  // ---- cameras: presence and number -----------------------------------------------------------------------------
  if (devices) {
    const bad: string[] = []
    let status: HwSignal['status'] = 'pass'
    if (c.phone && !cams.length && perm.camera !== 'denied') {
      bad.push('a phone without any camera')
      status = 'fail'
    } else if (c.phone && labelled && cams.length === 1) {
      bad.push('a phone with one camera')
      status = 'warn'
    }
    const count = cams.length ? `${cams.length} camera${cams.length === 1 ? '' : 's'}${labelled ? '' : ' (named after permission only)'}` : 'no camera'
    add('cam_count', status, 'Cameras fit the device', bad.join('; ') || count,
      'Every phone has a front and a back camera; browsers list one camera before the page may use them and all of them after (Android "camera 1, facing front" and "camera 0, facing back", an iPhone up to eight). A phone with none, or with one once all are listed, is a desktop or an emulator with a phone user agent.')
  }

  // ---- cameras: kind, names and controls -------------------------------------------------------------------------
  if (cams.length && (labelled || cams.some((x) => x.facing))) {
    const fail: string[] = []
    const warn: string[] = []
    const back = cams.filter((x) => x.facing === 'environment' || /facing back/i.test(x.label))
    const phoneStyle = cams.filter((x) => x.facing === 'environment' || ANDROID_CAM.test(x.label))
    const webcams = cams.filter((x) => WEBCAM.test(x.label))
    const virtual = cams.filter((x) => VIRTUAL_CAM.test(x.label))
    if (!c.phone && phoneStyle.length) fail.push(`phone cameras on a ${c.os} desktop (${phoneStyle.map((x) => x.label || x.facing).join(', ')})`)
    if (c.phone && webcams.length) fail.push(`desktop webcams on a phone (${webcams.map((x) => x.label).join(', ')})`)
    if (c.os === 'ios' && cams.some((x) => ANDROID_CAM.test(x.label))) fail.push('Android camera names on an iPhone')
    if (virtual.length) warn.push(`a virtual camera (${virtual.map((x) => x.label).join(', ')})`)
    if (c.phone && labelled && cams.length > 1 && cams.some((x) => x.facing) && !back.length) warn.push('no back camera')
    const detailed = back.filter((x) => x.torch || x.zoom || x.focus || x.fourThree)
    if (c.phone && back.length && v('capabilities.camera_modes') !== undefined && !detailed.length) warn.push('the back camera has no torch, zoom, focus or 4:3 mode')
    if (!c.phone && cams.some((x) => x.torch)) warn.push('a camera with a torch on a desktop')
    add('cam_kind', fail.length ? 'fail' : warn.length ? 'warn' : 'pass', 'Camera types fit the device', [...fail, ...warn].join('; ') || cams.map((x) => x.label || x.facing).join(', '),
      'Phone cameras face the user or the world (facingMode user/environment), carry Android\'s "camera N, facing back" names or Apple\'s Front/Back names, and their back camera has a torch, zoom, focus control and 4:3 sensor modes. Laptops and desktops have webcams (FaceTime HD, Integrated Webcam, USB cameras) without a facing. Names of virtual cameras (OBS, ManyCam, Snap Camera …) mean the picture comes from software.')
  }

  // ---- microphones and speakers -----------------------------------------------------------------------------------
  if (devices) {
    const n = (kind: string) => devices.filter((d) => d?.kind === kind).length
    // labels are there only once the page may use a camera or microphone (a grant kept from an earlier visit, too)
    const granted = perm.microphone === 'granted' || perm.camera === 'granted' || devices.some((d) => d?.label)
    const bad: string[] = []
    if (c.phone && n('audioinput') === 0 && perm.microphone !== 'denied') bad.push('a phone without a microphone')
    if (c.engine === 'webkit' && !granted && n('audiooutput') > 0) bad.push('speakers listed before any permission (Chromium does that, WebKit does not)')
    if (c.engine === 'chromium' && c.phone && n('audiooutput') === 0) bad.push('no speaker listed (Chromium lists a phone\'s default one)')
    add('audio_devices', bad.length ? 'warn' : 'pass', 'Microphones and speakers fit the platform', bad.join('; ') || `${n('audioinput')} in, ${n('audiooutput')} out`,
      'Phones have a microphone. Safari (and every iOS browser, WebKit) lists speakers only after the page was allowed the microphone or camera; Chromium lists its default speaker at once. A list that behaves like the other engine\'s says the engine is not the one the user agent names.')
  }

  // ---- motion sensors ------------------------------------------------------------------------------------------------
  const sensors = rec(v('capabilities.sensors'))
  if (c.phone && sensors) {
    const motion = rec(sensors.motion) ?? {}
    const events = Number(motion.events ?? 0)
    const data = motion.acceleration === true || motion.rotation === true
    if (c.os === 'ios' && !data) {
      add('sensors', 'info', 'Motion sensors fit the device', 'iOS asks before a page reads them',
        'iOS gives motion and orientation events only after the person allows them (DeviceMotionEvent.requestPermission), so a page cannot tell without asking.')
    } else if (!data && (perm.accelerometer === 'denied' || perm.gyroscope === 'denied')) {
      add('sensors', 'info', 'Motion sensors fit the device', 'motion sensors are blocked in the browser\'s settings',
        'The person turned motion sensors off for sites (GrapheneOS and Chrome have the setting): the permission says denied and no readings come, as on a real phone with that setting.')
    } else {
      add('sensors', data && events > 5 ? 'pass' : 'warn', 'Motion sensors fit the device', data ? `${events} motion events` : 'no motion readings',
        'Phones report motion and orientation (accelerometer, gyroscope) many times a second. A phone user agent without them is a desktop, an emulator, or a phone whose OS blocks them: GrapheneOS has a per-app Sensors permission that is off by default, so alone this is information; next to another sign of a desktop or emulator (its GPU, an x86 CPU, cameras, touch, speed) it warns.')
    }
  }

  // ---- the audio output's rate ---------------------------------------------------------------------------------------
  if (c.phone && Number(v('audio.sample_rate')) === 44100) {
    add('audio_rate', 'warn', 'Audio output rate fits a phone', '44100 Hz (phones mix at 48000 Hz)',
      'Phones mix audio at 48000 Hz (every real iPhone and Android capture). 44100 Hz is a PC\'s sound card under a phone user agent (every emulated phone profile tested showed it), or a headset at 44.1 kHz; alone it is information, next to another sign of a desktop or emulator a warning.')
  }

  // ---- processing speed against real devices of the class --------------------------------------------------------------
  const cls = c.kind ? (RANGES.classes as Record<string, { runs: number; devices: number; bench: Record<string, number[]> }>)[c.kind] : undefined
  if (!bench.length) {
    add('speed', 'info', 'Processing speed fits the device', 'benchmarks off', 'Turn on Benchmarks (Options) to compare this device\'s speed with real devices of its class.')
  } else if (!cls) {
    add('speed', 'info', 'Processing speed fits the device', 'no reference devices for this class', 'The ranges come from real devices; none of this class has been measured yet.')
  } else {
    // a software renderer (WARP, SwiftShader, llvmpipe) says so itself (ua_gpu): real GPUs' ranges do not apply to it
    const software = /SwiftShader|llvmpipe|softpipe|Microsoft Basic Render/i.test(String(v('gpu.webgl.unmasked_renderer') ?? v('gpu.webgl.renderer') ?? ''))
    const fast: string[] = []
    const slowGpu: string[] = []
    const slow: string[] = []
    let compared = 0
    for (const b of bench) {
      const r = cls.bench[`${b.name}@${b.version}`]
      if (!r || NOT_SPEED.has(b.name) || (software && b.name.startsWith('gpu.'))) continue
      compared++
      if (b.median < 0.6 * r[0]!) fast.push(b.name)
      if (b.median > 3 * r[1]!) (b.name.startsWith('gpu.') ? slowGpu : slow).push(b.name)
    }
    // What real devices do not show: a phone faster than any phone (an emulator on a PC), and a GPU that names hardware
    // but renders several workloads far slower than any real one (software under another GPU's name). A slow CPU or one
    // slow GPU workload is a real device's state (power saving, a background tab, thermal limits, a virtual machine,
    // JavaScript without its optimizing compiler as Edge's enhanced security or Lockdown Mode run it): information.
    const [status, text] = c.phone && fast.length >= 3 ? ['warn', `faster than any phone measured: ${fast.join(', ')}`]
      : slowGpu.length >= 2 ? ['warn', `GPU slower than 3× the slowest measured: ${slowGpu.join(', ')}`]
      : slowGpu.length || slow.length >= 3 ? ['info', [
        slowGpu.length && `one GPU workload slower than 3× the slowest measured (${slowGpu[0]})`,
        slow.length >= 3 && `slower than 3× the slowest measured${software ? ' (with software rendering: a virtual machine)' : ''}: ${slow.join(', ')}`,
      ].filter(Boolean).join('; ')] : ['pass', `${compared} benchmarks within real ${c.kind} devices${software ? ' (software rendering: GPU left out)' : ''}`]
    add('speed', status as HwSignal['status'], 'Processing speed fits the device', text as string,
      `CPU, JavaScript and GPU benchmarks against ranges from ${cls.devices} real ${c.kind} device${cls.devices === 1 ? '' : 's'} (${cls.runs} runs). A phone that computes like a desktop is often an emulator or an antidetect on a PC, and a GPU that names hardware but renders several workloads far slower than any real one is software rendering: these warn. A slow CPU, or one slow GPU workload, is a real device's state (power saving, a background tab, a virtual machine, JavaScript without its optimizing compiler): information. A software renderer is not compared with GPUs.`)
  }

  // ---- real parallel cores ------------------------------------------------------------------------------------------------
  if (par) {
    const hc = par.hardwareConcurrency
    const issues = [
      // WebKit caps hardwareConcurrency at 8 and its fingerprinting protection blurs the timing: only "more" counts there
      c.engine !== 'webkit' && hc >= 4 && par.speedup < hc / 3 && `${hc} cores claimed, about ${par.speedup.toFixed(1)} run in parallel`,
      // ... and a Mac with more cores than that cap (real Safari on a Mac with more cores: 8 claimed, about 12.6 in parallel) is real
      !(c.engine === 'webkit' && hc === 8) && par.speedup > hc * 1.5 + 0.5 && `${hc} cores claimed, about ${par.speedup.toFixed(1)} ran in parallel`,
    ].filter(Boolean) as string[]
    add('cores', issues.length ? 'warn' : 'pass', 'Cores fit hardwareConcurrency', issues.join('; ') || `${hc} claimed, ×${par.speedup.toFixed(1)} with ${par.workers} workers`,
      'The same loop runs in one worker, then in twice hardwareConcurrency workers at once; the speed-up is how many cores really ran in parallel. Far fewer than claimed is a small VM or a changed hardwareConcurrency; far more is a value made smaller than the machine (an identity claiming a phone\'s cores on a large host). Phones mix fast and slow cores, so only big gaps warn.')
  }

  // ---- timer resolution ------------------------------------------------------------------------------------------------------
  const tr = v('cpu.timer_resolution_ms')
  if (typeof tr === 'number' && c.engine !== 'other') {
    const bad = c.engine === 'chromium' ? tr >= 0.5 : tr < 0.5
    add('timer', bad ? 'warn' : 'pass', 'Timer resolution fits the browser', `${tr} ms`,
      'performance.now() is rounded to 0.1 ms in Chromium (5 µs on cross-origin isolated pages) and to 1 ms in Safari and every iOS browser. Another step size says another engine, or a privacy setting that coarsens timers.')
  }
  return out
}

/** Each benchmark's median, averaged over the runs that measured it. */
export function benchAverages(docs: Pick<DeviceSnapshotDoc, 'benchmarks'>[]): Bench[] {
  const by = new Map<string, Bench & { n: number }>()
  for (const d of docs) {
    for (const b of d.benchmarks) {
      if (!b.stats || b.correct === false || b.stability === 'failed') continue
      const k = `${b.name}@${b.version}`
      const e = by.get(k) ?? { name: b.name, version: b.version, median: 0, n: 0 }
      e.median += b.stats.median
      e.n++
      by.set(k, e)
    }
  }
  return [...by.values()].map(({ name, version, median, n }) => ({ name, version, median: median / n }))
}
