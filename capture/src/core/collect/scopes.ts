// Collector 1.11.0: what public fingerprinting tools read besides the window (CreepJS's worker, iframe, headless and
// stealth modules; FingerprintJS's navigator extras): the worker scopes, a same-origin iframe, the inputs of CreepJS's
// "like headless" and "stealth" scores, the navigator's legacy surface and the engine's time zone data.
import SCOPE_SCRIPT from '../capture-sw.js?raw'
import { errText, none, perRun, probe, withTimeout } from './catalog'
import type { Probe } from './catalog'
import type { Json } from '../types'

type Any = Record<string, unknown>
const SCOPE_MS = 4000
// a registration error names the scope's and the script's URLs (a LAN capture's hold its token): URLs are left out
const noUrl = (s: string) => s.replace(/\b[a-z][a-z0-9+.-]*:\/\/\S+?(?=['")\s]|$)/gi, '<url>')

/** One scope's answer within SCOPE_MS: {status: ok, ms, ...} or {status: unsupported | error, note, ms}. */
async function timed(run: () => Promise<unknown>): Promise<Json> {
  const t0 = performance.now()
  const ms = () => Math.round(performance.now() - t0)
  try {
    const v = (await withTimeout(run(), SCOPE_MS)) as Any | string
    if (typeof v === 'string') return { status: 'unsupported', note: v, ms: ms() }
    if (typeof v.error === 'string') return { status: 'error', note: noUrl(v.error), ms: ms() }
    return { status: 'ok', ...(v as Record<string, Json>), ms: ms() }
  } catch (e) {
    return { status: 'error', note: noUrl(errText(e)), ms: ms() }
  }
}

/** Resolve with the first message, reject on the worker's error event; `stop` ends the worker either way. */
function firstMessage(port: MessagePort | Worker, target: EventTarget, stop: () => void): Promise<unknown> {
  return new Promise((resolve, reject) => {
    port.onmessage = (e: MessageEvent) => (stop(), resolve(e.data))
    target.addEventListener('error', (e) => (stop(), reject(new Error((e as ErrorEvent).message || 'the worker failed to start'))))
    setTimeout(stop, SCOPE_MS)
  })
}

async function dedicated(url: string): Promise<unknown> {
  if (typeof Worker !== 'function') return 'Worker is not exposed'
  const w = new Worker(url)
  return firstMessage(w, w, () => w.terminate())
}

async function shared(url: string): Promise<unknown> {
  const SW = (window as unknown as { SharedWorker?: typeof SharedWorker }).SharedWorker
  if (typeof SW !== 'function') return 'SharedWorker is not exposed'
  const w = new SW(url)
  w.port.start()
  return firstMessage(w.port, w, () => w.port.close())
}

/** capture-sw.js next to the page, scope './', asked over a MessageChannel once active, then unregistered. */
async function service(): Promise<unknown> {
  const c = navigator.serviceWorker as ServiceWorkerContainer | undefined
  if (!c) return isSecureContext ? 'navigator.serviceWorker is not exposed' : 'service workers need a secure context'
  const reg = await c.register('./capture-sw.js', { scope: './' })
  const w = reg.installing ?? reg.waiting ?? reg.active
  if (!w) {
    void reg.unregister().catch(() => {})
    return { error: 'no service worker after register()' }
  }
  const ask = async () => {
    await new Promise<void>((resolve, reject) => {
      const check = () => {
        if (w.state === 'activated') resolve()
        if (w.state === 'redundant') reject(new Error('the service worker became redundant (its script failed)'))
      }
      w.addEventListener('statechange', check)
      check()
    })
    const ch = new MessageChannel()
    const answer = new Promise((resolve) => (ch.port1.onmessage = (e) => resolve(e.data)))
    w.postMessage(null, [ch.port2])
    return answer
  }
  try {
    return await withTimeout(ask(), SCOPE_MS - 500) // unregistered below even when it never activates
  } finally {
    void reg.unregister().catch(() => {})
  }
}

/** The three scopes in parallel, each within SCOPE_MS (shared by worker_scopes and headless_inputs). */
export const scopes = perRun(async (): Promise<Record<string, Json>> => {
  const url = URL.createObjectURL(new Blob([SCOPE_SCRIPT], { type: 'text/javascript' }))
  try {
    const [d, s, sw] = await Promise.all([timed(() => dedicated(url)), timed(() => shared(url)), timed(service)])
    return { dedicated: d, shared: s, service: sw }
  } finally {
    URL.revokeObjectURL(url)
  }
})

const NATIVE = /^function [\w$ ]*\(\) \{\s*\[native code\]\s*\}$/
const getter = (proto: object | undefined, key: string) => (proto ? Object.getOwnPropertyDescriptor(proto, key)?.get : undefined)
const protoOf = (name: string) => ((window as unknown as Any)[name] as { prototype?: Any } | undefined)?.prototype

/** Whether Function.prototype.toString shows these as native code (a page's JS override shows its own source). */
function nativeLooking(): Record<string, Json> {
  const fns: Record<string, unknown> = {
    'Function.prototype.toString': Function.prototype.toString,
    'HTMLCanvasElement.prototype.toDataURL': protoOf('HTMLCanvasElement')?.toDataURL,
    'CanvasRenderingContext2D.prototype.getImageData': protoOf('CanvasRenderingContext2D')?.getImageData,
    'WebGLRenderingContext.prototype.getParameter': protoOf('WebGLRenderingContext')?.getParameter,
    'AudioBuffer.prototype.getChannelData': protoOf('AudioBuffer')?.getChannelData,
    'Element.prototype.getBoundingClientRect': protoOf('Element')?.getBoundingClientRect,
    'Date.prototype.getTimezoneOffset': Date.prototype.getTimezoneOffset,
    'get Navigator.prototype.userAgent': getter(protoOf('Navigator'), 'userAgent'),
    'get Navigator.prototype.hardwareConcurrency': getter(protoOf('Navigator'), 'hardwareConcurrency'),
    'get Screen.prototype.width': getter(protoOf('Screen'), 'width'),
  }
  const out: Record<string, Json> = {}
  for (const [k, f] of Object.entries(fns)) out[k] = typeof f === 'function' ? NATIVE.test(Function.prototype.toString.call(f)) : null
  return out
}

/** new chrome.runtime.sendMessage / connect: a native API function is no constructor (TypeError). */
function constructible(runtime: Any): Record<string, Json> {
  const out: Record<string, Json> = {}
  for (const k of ['sendMessage', 'connect']) {
    const f = runtime[k]
    if (typeof f !== 'function') { out[k] = null; continue }
    try {
      new (f as new () => unknown)()
      out[k] = 'constructed'
    } catch (e) {
      out[k] = e instanceof Error ? e.name : 'thrown'
    }
  }
  return out
}

/** CreepJS's headless and stealth inputs, item by item. */
async function headlessInputs(): Promise<Json> {
  const w = window as unknown as Any
  const keys = Object.keys(window)
  const at = keys.lastIndexOf('chrome')
  const runtime = (w.chrome as Any | undefined)?.runtime as Any | undefined
  const perm = navigator.permissions
    ? await navigator.permissions.query({ name: 'notifications' }).then((s) => s.state as string, (e: unknown) => errText(e))
    : null
  const iframe = document.createElement('iframe')
  const srcdoc = document.createElement('iframe')
  srcdoc.srcdoc = 'lds'
  const marker = document.createElement('div')
  marker.style.background = 'ActiveText'
  document.body.append(marker)
  const activeText = getComputedStyle(marker).backgroundColor
  marker.remove()
  const downlinkMax = ((navigator as unknown as { connection?: Any }).connection ?? {}).downlinkMax
  const s = await scopes()
  const gl = (x: Json | undefined) => ((x as Any | undefined)?.webgl as Any | null | undefined) ?? null
  const renderer = (x: Json | undefined) => (gl(x)?.unmasked_renderer ?? gl(x)?.renderer ?? null) as string | null
  const main = (() => {
    const c = document.createElement('canvas').getContext('webgl')
    const dbg = c?.getExtension('WEBGL_debug_renderer_info')
    const r = c ? String(c.getParameter(dbg ? dbg.UNMASKED_RENDERER_WEBGL : c.RENDERER)) : null
    c?.getExtension('WEBGL_lose_context')?.loseContext()
    return r
  })()
  const worker = renderer(s.dedicated)
  return {
    notification_permission: typeof w.Notification === 'function' ? Notification.permission : null,
    permissions_notifications: perm,
    plugins_length: navigator.plugins?.length ?? null,
    mime_types_length: navigator.mimeTypes?.length ?? null,
    chrome_in_window: 'chrome' in window,
    chrome_index_from_end: at < 0 ? null : keys.length - 1 - at,
    chrome_runtime: typeof runtime,
    chrome_runtime_new: runtime ? constructible(runtime) : null,
    iframe_content_window: iframe.contentWindow !== null,
    srcdoc_iframe_content_window: srcdoc.contentWindow !== null,
    share: 'share' in navigator,
    can_share: 'canShare' in navigator,
    content_index: 'ContentIndex' in window,
    contacts_manager: 'ContactsManager' in window,
    downlink_max: typeof downlinkMax === 'number' ? (Number.isFinite(downlinkMax) ? downlinkMax : 'Infinity') : null,
    screen_is_available_area: screen.width === screen.availWidth && screen.height === screen.availHeight,
    inner_is_screen: innerWidth === screen.width && innerHeight === screen.height,
    active_text: activeText,
    to_string_native: nativeLooking(),
    worker_swiftshader: worker === null ? null : /SwiftShader/i.test(worker),
    worker_renderer_is_window: worker === null || main === null ? null : worker === main,
  }
}

/** A same-origin about:blank iframe's answers against the window's (an override that misses iframes shows here). */
function iframeParity(): Json {
  const f = document.createElement('iframe')
  f.style.cssText = 'position:absolute;width:10px;height:10px;border:0;visibility:hidden'
  document.body.append(f)
  try {
    const read = (w: Window) => ({
      screen_width: w.screen.width, screen_height: w.screen.height,
      avail_width: w.screen.availWidth, avail_height: w.screen.availHeight,
      device_pixel_ratio: w.devicePixelRatio, user_agent: w.navigator.userAgent,
      hardware_concurrency: w.navigator.hardwareConcurrency, languages: [...(w.navigator.languages ?? [])],
      device_width_query: w.matchMedia(`(device-width: ${screen.width}px)`).matches,
    })
    const iframe = read(f.contentWindow!)
    const own = read(window) as Record<string, Json>
    const differs = Object.keys(own).filter((k) => JSON.stringify(own[k]) !== JSON.stringify((iframe as Record<string, Json>)[k]))
    return { iframe, differs }
  } finally {
    f.remove()
  }
}

function navigatorExtras(): Json {
  const n = navigator as unknown as Any
  // the browser's own order of plugins and their types: fingerprinters hash them as listed (fixed per engine)
  const plugins = [...(navigator.plugins ?? [])].map((p) => ({
    name: p.name, filename: p.filename, description: p.description,
    mime_types: Array.from({ length: p.length }, (_, i) => p[i]?.type ?? null),
  }))
  const mimeTypes = [...(navigator.mimeTypes ?? [])].map((m) => ({
    type: m.type, suffixes: m.suffixes, description: m.description, plugin: m.enabledPlugin?.name ?? null,
  }))
  const bar = (b: BarProp | undefined) => (b ? b.visible : null)
  return {
    plugins, mime_types: mimeTypes,
    do_not_track: (n.doNotTrack as string | null | undefined) ?? null,
    global_privacy_control: (n.globalPrivacyControl as boolean | undefined) ?? null,
    on_line: navigator.onLine,
    app_version: navigator.appVersion,
    device_posture: ((n.devicePosture as Any | undefined)?.type as string | undefined) ?? null,
    pdf_viewer_enabled: (n.pdfViewerEnabled as boolean | undefined) ?? null,
    java_enabled: typeof navigator.javaEnabled === 'function' ? navigator.javaEnabled() : null,
    toolbar_visible: bar(window.toolbar),
    locationbar_visible: bar(window.locationbar),
  }
}

/** Offsets of 1 Jan and 1 Jul of this year, the zone names Date.toString shows for them, the local mean time tzdata
 *  gives a date in 1113, and the default DateTimeFormat's resolved options. */
function timezoneEngine(): Json {
  const y = new Date().getFullYear()
  const jan = new Date(y, 0, 1), jul = new Date(y, 6, 1)
  const zone = (d: Date) => /\(([^)]+)\)/.exec(d.toString())?.[1] ?? null
  const r = Intl.DateTimeFormat().resolvedOptions()
  return {
    offset_jan: jan.getTimezoneOffset(), offset_jul: jul.getTimezoneOffset(),
    zone_jan: zone(jan), zone_jul: zone(jul),
    offset_1113: new Date(1113, 0, 1).getTimezoneOffset(),
    calendar: r.calendar, numbering_system: r.numberingSystem, time_zone: r.timeZone, locale: r.locale,
    hour_cycle: Intl.DateTimeFormat(undefined, { hour: 'numeric' }).resolvedOptions().hourCycle ?? null,
  }
}

export type ScopeName = 'navigator_extras' | 'headless_inputs' | 'worker_scopes' | 'iframe_parity' | 'timezone_engine'

export function probes(): Record<ScopeName, Probe> {
  return {
    navigator_extras: probe('navigator.plugins, mimeTypes, doNotTrack, globalPrivacyControl, ...', navigatorExtras),
    worker_scopes: probe('Worker, SharedWorker (blob:) and ServiceWorker (capture-sw.js): navigator, Intl, WebGL',
      async () => (typeof Blob === 'function' ? scopes() : none('unsupported', 'no Blob')), 'api', 3 * SCOPE_MS),
    headless_inputs: probe("CreepJS's headless and stealth inputs", headlessInputs, 'probe', 3 * SCOPE_MS),
    iframe_parity: probe('a same-origin about:blank iframe against the window', iframeParity, 'probe'),
    timezone_engine: probe('Date.getTimezoneOffset, Date.toString, Intl.DateTimeFormat().resolvedOptions()', timezoneEngine),
  }
}
