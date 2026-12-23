// Collector 1.4.0: the device's motion sensors, battery, network link, media devices, speech voices
// and WebAuthn answers, read without a prompt (a sensor or device the browser keeps behind a permission is recorded as
// such). Infinity (a battery time, downlinkMax) is stored as null.
import { none, ok, probe } from './catalog'
import type { Probe } from './catalog'
import type { Json } from '../types'

type Any = Record<string, unknown>
const finite = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : null)
const round = (v: number, step: number) => Math.round(v / step) * step

function listen(type: string, ms: number): Promise<Event[]> {
  return new Promise((resolve) => {
    const got: Event[] = []
    const f = (e: Event) => got.push(e)
    addEventListener(type, f)
    setTimeout(() => (removeEventListener(type, f), resolve(got)), ms)
  })
}

/** A Generic Sensor class: 'reading' (it delivered one), its error's name, 'timeout', or 'unsupported'. */
function genericSensor(name: string): Promise<string> {
  const S = (window as unknown as Any)[name] as (new (o: object) => Any) | undefined
  if (typeof S !== 'function') return Promise.resolve('unsupported')
  return new Promise((resolve) => {
    try {
      const s = new S({ frequency: 10 })
      const t = setTimeout(() => ((s.stop as () => void)(), resolve('timeout')), 1500)
      s.onreading = () => (clearTimeout(t), (s.stop as () => void)(), resolve('reading'))
      s.onerror = (e: Any) => (clearTimeout(t), resolve(((e.error as Any | undefined)?.name as string) ?? 'error'))
      ;(s.start as () => void)()
    } catch (e) {
      resolve(e instanceof Error ? e.name : 'error')
    }
  })
}

const GENERIC = ['Accelerometer', 'LinearAccelerationSensor', 'GravitySensor', 'Gyroscope', 'Magnetometer',
  'AbsoluteOrientationSensor', 'RelativeOrientationSensor']

/** One second of devicemotion/deviceorientation/deviceorientationabsolute: the rate, what is null, |g| (m/s^2). */
async function sensors(): Promise<unknown> {
  const w = window as unknown as Any
  if (typeof w.DeviceMotionEvent === 'undefined') return none('unsupported', 'DeviceMotionEvent is not exposed')
  // Safari asks a person first (DeviceMotionEvent.requestPermission): no event reaches a page that did not ask
  const permission = typeof (w.DeviceMotionEvent as Any).requestPermission === 'function'
  const [motion, orientation, absolute] = await Promise.all([
    listen('devicemotion', 1000), listen('deviceorientation', 1000), listen('deviceorientationabsolute', 1000)])
  const m = motion[motion.length - 1] as DeviceMotionEvent | undefined
  const g = m?.accelerationIncludingGravity
  const o = orientation[orientation.length - 1] as DeviceOrientationEvent | undefined
  const a = absolute[absolute.length - 1] as DeviceOrientationEvent | undefined
  const generic: Record<string, string> = {}
  for (const name of GENERIC) generic[name] = await genericSensor(name)
  return ok({
    permission_required: permission,
    motion: {
      events: motion.length,
      interval: m ? finite(m.interval) : null,
      gravity: g && g.x !== null && g.y !== null && g.z !== null ? round(Math.hypot(g.x, g.y, g.z), 0.01) : null,
      acceleration: m?.acceleration?.x != null,
      rotation: m?.rotationRate?.alpha != null,
    },
    orientation: {
      events: orientation.length,
      alpha: o?.alpha != null, beta: o?.beta != null, gamma: o?.gamma != null, absolute: o?.absolute ?? null,
    },
    absolute: { events: absolute.length, alpha: a?.alpha != null },
    generic,
  } as unknown as Json, permission ? 'Safari: no events before a person allows motion access' : '')
}

async function battery(): Promise<unknown> {
  const n = navigator as unknown as { getBattery?: () => Promise<Any> }
  if (!n.getBattery) return undefined
  const b = await n.getBattery()
  return {
    level: b.level as number, charging: b.charging as boolean,
    charging_time: finite(b.chargingTime), discharging_time: finite(b.dischargingTime),
  }
}

function connection(): unknown {
  const c = (navigator as unknown as { connection?: Any }).connection
  if (!c) return undefined
  return {
    type: (c.type as string | undefined) ?? null, downlink_max: 'downlinkMax' in c ? finite(c.downlinkMax) : null,
    effective_type: (c.effectiveType as string | undefined) ?? null, rtt: finite(c.rtt), downlink: finite(c.downlink),
    save_data: (c.saveData as boolean | undefined) ?? null,
  }
}

/** enumerateDevices(): kinds (and labels and camera facing only where the page already has the permission), and
 * each device's groupId class (collector 1.11.5): devices of one class share a groupId, numbered in list order; the
 * ids themselves (per origin hashes) are not kept. */
async function mediaDevices(): Promise<unknown> {
  if (!navigator.mediaDevices?.enumerateDevices) return undefined
  const out: Json[] = []
  const groups: string[] = []
  for (const d of await navigator.mediaDevices.enumerateDevices()) {
    const caps = (d as unknown as { getCapabilities?: () => Any }).getCapabilities?.()
    const facing = Array.isArray(caps?.facingMode) && caps.facingMode.length ? String(caps.facingMode[0]) : null
    if (d.groupId && !groups.includes(d.groupId)) groups.push(d.groupId)
    out.push({ kind: d.kind, label: d.label, facing: d.label ? facing : null, group: d.groupId ? groups.indexOf(d.groupId) : null })
  }
  return out
}

/** getVoices() once the list has settled, in the device's order. Chrome fills it asynchronously (voiceschanged), and
 *  on macOS it lists Google's network voices first and the Mac's own later (some captures had only
 *  Google's): a list with a local voice counts after 1.5 s without a change, one without (Google Chrome on Linux's
 *  network voices, or a Mac's still loading) after 4 s. */
async function speechVoices(): Promise<unknown> {
  if (typeof speechSynthesis === 'undefined') return undefined
  const list = await new Promise<SpeechSynthesisVoice[]>((resolve) => {
    const done = () => resolve(speechSynthesis.getVoices())
    const cap = setTimeout(done, 4000)
    let quiet: ReturnType<typeof setTimeout> | undefined
    const settle = () => {
      clearTimeout(quiet)
      if (speechSynthesis.getVoices().some((v) => v.localService))
        quiet = setTimeout(() => (clearTimeout(cap), done()), 1500)
    }
    speechSynthesis.addEventListener('voiceschanged', settle)
    if (speechSynthesis.getVoices().length) settle()
  })
  return list.slice(0, 512).map((v) => ({ name: v.name, lang: v.lang, local: v.localService, default: v.default,
    uri: v.voiceURI === v.name ? null : v.voiceURI }))
}

async function webauthn(): Promise<unknown> {
  const P = (window as unknown as Any).PublicKeyCredential as Any | undefined
  if (!P) return undefined
  const call = async (name: string) => (typeof P[name] === 'function' ? await (P[name] as () => Promise<unknown>)() : null)
  const caps = (await call('getClientCapabilities')) as Record<string, boolean> | null
  return {
    uvpaa: await call('isUserVerifyingPlatformAuthenticatorAvailable'),
    conditional: await call('isConditionalMediationAvailable'),
    capabilities: caps ? Object.fromEntries(Object.entries(caps).filter(([k]) => !k.startsWith('extension:'))) : null,
  } as Json
}

export function probes(): Record<'sensors' | 'battery' | 'connection' | 'media_devices' | 'speech_voices' | 'webauthn',
  Probe> {
  return {
    sensors: probe('devicemotion, deviceorientation(absolute) for 1 s; Generic Sensor classes started', sensors,
      'measurement', 15000),
    battery: probe('navigator.getBattery()', battery),
    connection: probe('navigator.connection', connection),
    media_devices: probe('navigator.mediaDevices.enumerateDevices(), InputDeviceInfo.getCapabilities()', mediaDevices),
    speech_voices: probe('speechSynthesis.getVoices()', speechVoices, 'api', 5000),
    webauthn: probe('PublicKeyCredential: UVPAA, conditional mediation, getClientCapabilities()', webauthn),
  }
}
