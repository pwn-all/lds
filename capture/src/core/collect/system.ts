// Collector 1.5.0: what the device's browser answers about its media stack, system colors and
// platform UI, read without a prompt: MediaCapabilities and WebCodecs hardware answers, EME key systems, CSS system
// colors in both schemes, the scrollbar's room, the editing behaviour (Selection.modify), window.chrome, the
// BarcodeDetector's formats, WebXR modes, V8's heap limit, Intl's locale data, permission states and, when the person
// scrolled during the capture, one wheel notch.
import { none, probe } from './catalog'
import type { Probe } from './catalog'
import type { Json } from '../types'

type Any = Record<string, unknown>
const W = window as unknown as Any

// The video codecs MediaCapabilities and WebCodecs are asked about, by Chromium's names (media::GetCodecName)
const CODECS: [string, string, string][] = [
  ['h264', 'video/mp4; codecs="avc1.640028"', 'avc1.640028'],
  ['hevc', 'video/mp4; codecs="hvc1.1.6.L93.B0"', 'hvc1.1.6.L93.B0'],
  ['vp8', 'video/webm; codecs="vp8"', 'vp8'],
  ['vp9', 'video/webm; codecs="vp09.00.10.08"', 'vp09.00.10.08'],
  ['av1', 'video/mp4; codecs="av01.0.05M.08"', 'av01.0.05M.08'],
]

/** decodingInfo() for 1080p30 media-source, and VideoDecoder.isConfigSupported() with prefer-hardware. */
async function mediaCaps(): Promise<unknown> {
  if (!navigator.mediaCapabilities) return undefined
  const out: Record<string, Json> = {}
  for (const [name, contentType, codec] of CODECS) {
    const r = await navigator.mediaCapabilities.decodingInfo({ type: 'media-source',
      video: { contentType, width: 1920, height: 1080, bitrate: 8_000_000, framerate: 30 } }).catch(() => null)
    const VD = W.VideoDecoder as { isConfigSupported?: (c: object) => Promise<{ supported: boolean }> } | undefined
    const hw = VD?.isConfigSupported
      ? await VD.isConfigSupported({ codec, hardwareAcceleration: 'prefer-hardware' }).then((s) => s.supported, () => null)
      : null
    out[name] = r ? { supported: r.supported, smooth: r.smooth, power_efficient: r.powerEfficient, hardware: hw } : null
  }
  return out
}

const KEY_SYSTEMS = ['com.widevine.alpha', 'com.microsoft.playready.recommendation', 'com.apple.fps', 'org.w3.clearkey']
const ROBUSTNESS = ['SW_SECURE_CRYPTO', 'SW_SECURE_DECODE', 'HW_SECURE_CRYPTO', 'HW_SECURE_DECODE', 'HW_SECURE_ALL']

/** requestMediaKeySystemAccess() per key system: the robustness levels it grants for H.264 video, or null. */
async function eme(): Promise<unknown> {
  if (typeof navigator.requestMediaKeySystemAccess !== 'function') return undefined
  const out: Record<string, Json> = {}
  for (const ks of KEY_SYSTEMS) {
    const levels = ks === 'com.widevine.alpha' ? ROBUSTNESS : ['']
    const got: string[] = []
    for (const robustness of levels) {
      const ok = await navigator.requestMediaKeySystemAccess(ks, [{ initDataTypes: ['cenc'],
        videoCapabilities: [{ contentType: 'video/mp4; codecs="avc1.42E01E"', robustness }] }]).then(() => true, () => false)
      if (ok) got.push(robustness)
    }
    out[ks] = got.length ? got : null
  }
  return out
}

const SYSTEM_COLORS = ['canvas', 'canvastext', 'linktext', 'visitedtext', 'activetext', 'buttonface', 'buttontext',
  'buttonborder', 'field', 'fieldtext', 'highlight', 'highlighttext', 'selecteditem', 'selecteditemtext', 'mark',
  'marktext', 'graytext', 'accentcolor', 'accentcolortext', 'activeborder', 'activecaption', 'appworkspace',
  'background', 'buttonhighlight', 'buttonshadow', 'captiontext', 'inactiveborder', 'inactivecaption',
  'inactivecaptiontext', 'infobackground', 'infotext', 'menu', 'menutext', 'scrollbar', 'threeddarkshadow',
  'threedface', 'threedhighlight', 'threedlightshadow', 'threedshadow', 'window', 'windowframe', 'windowtext']

/** rgb()/rgba() as RRGGBBAA (lowercase hex), else null. */
function hex(css: string): string | null {
  const m = css.match(/^rgba?\((\d+), (\d+), (\d+)(?:, ([\d.]+))?\)$/)
  if (!m) return null
  const a = m[4] === undefined ? 255 : Math.round(Number(m[4]) * 255)
  return [m[1], m[2], m[3], a].map((x) => Number(x).toString(16).padStart(2, '0')).join('')
}

// Safari's own color keywords (WebKit's CSSValueKeywords.in: Cocoa's, iOS's and macOS's), which no standard lists
const APPLE_COLORS = ['-apple-system-header-text', '-apple-system-text-background', '-apple-system-control-background',
  '-apple-system-placeholder-text', '-apple-system-label', '-apple-system-secondary-label',
  '-apple-system-tertiary-label', '-apple-system-tertiary-fill', '-apple-system-quaternary-label',
  '-apple-system-quinary-label', '-apple-system-grid', '-apple-system-separator', '-apple-system-container-border',
  '-apple-system-background', '-apple-system-secondary-background', '-apple-system-tertiary-background',
  '-apple-system-grouped-background', '-apple-system-secondary-grouped-background',
  '-apple-system-tertiary-grouped-background', '-apple-system-selected-content-background',
  '-apple-system-unemphasized-selected-content-background', '-apple-wireless-playback-target-active',
  '-apple-system-blue', '-apple-system-brown', '-apple-system-gray', '-apple-system-green', '-apple-system-orange',
  '-apple-system-pink', '-apple-system-purple', '-apple-system-red', '-apple-system-yellow',
  '-apple-system-app-highlight-background', '-apple-system-alternate-selected-text', '-apple-system-control-accent',
  '-apple-system-even-alternating-content-background', '-apple-system-odd-alternating-content-background',
  '-apple-system-selected-text', '-apple-system-unemphasized-selected-text', '-apple-system-selected-text-background',
  '-apple-system-unemphasized-selected-text-background', '-apple-system-find-highlight-background',
  '-apple-system-indigo', '-apple-system-teal', '-apple-system-opaque-fill', '-apple-system-opaque-secondary-fill',
  '-apple-system-opaque-secondary-fill-disabled', '-apple-system-opaque-tertiary-fill',
  '-apple-system-quaternary-fill', '-apple-system-opaque-separator', '-webkit-control-background', '-webkit-link',
  '-webkit-activelink', '-webkit-focus-ring-color']

/** Each of `keywords` the engine parses as a color, in the light and the dark color scheme (RRGGBBAA). */
function colorsOf(keywords: string[]): Record<string, Record<string, Json>> {
  const out: Record<string, Record<string, Json>> = {}
  for (const scheme of ['light', 'dark']) {
    const el = document.createElement('div')
    el.style.colorScheme = scheme
    document.body.append(el)
    const colors: Record<string, Json> = {}
    for (const k of keywords) {
      el.style.color = ''
      el.style.color = k
      const h = el.style.color ? hex(getComputedStyle(el).color) : null
      if (h) colors[k] = h
    }
    el.remove()
    out[scheme] = colors
  }
  return out
}

/** Every CSS system color the engine knows, in the light and the dark color scheme. */
function systemColors(): unknown {
  return colorsOf(SYSTEM_COLORS)
}

/** Safari's -apple-* colors as its pages see them (a keyword the engine does not parse is left out), light and dark;
 * none outside WebKit. */
function appleSystemColors(): unknown {
  const out = colorsOf(APPLE_COLORS)
  return Object.values(out).some((c) => Object.keys(c).length) ? out : undefined
}

/** The room a classic scrollbar takes (offsetWidth - clientWidth of a scrolling box): 0 with overlay scrollbars. */
function scrollbar(): unknown {
  const el = document.createElement('div')
  el.style.cssText = 'position:absolute;top:-500px;width:100px;height:100px;overflow:scroll'
  document.body.append(el)
  const room = el.offsetWidth - el.clientWidth
  el.remove()
  return room
}

/** Selection.modify() where Blink's editing behaviours differ: a word forward (Windows skips the space) and extending
 * backward to the line's start (a Mac grows the selection instead of moving its end). */
function editing(): unknown {
  const ed = document.createElement('div')
  ed.contentEditable = 'true'
  // 16 px: iOS zooms the page in to a focused editable under 16 px (the page's 15 px: 16/15), which narrows innerWidth
  ed.style.cssText = 'position:absolute;left:-9999px;top:0;white-space:nowrap;font-size:16px'
  ed.textContent = 'hello world again'
  document.body.append(ed)
  const s = getSelection()
  const t = ed.firstChild
  if (!s || !t || typeof (s as unknown as Any).modify !== 'function') return (ed.remove(), undefined)
  const modify = (s as unknown as { modify: (a: string, d: string, g: string) => void }).modify.bind(s)
  s.collapse(t, 0)
  modify('move', 'forward', 'word')
  const word = s.focusOffset
  s.setBaseAndExtent(t, 6, t, 11)
  modify('extend', 'backward', 'lineboundary')
  const boundary = [s.anchorOffset, s.focusOffset]
  s.removeAllRanges()
  ed.remove()
  return { word, boundary }
}

async function barcodeFormats(): Promise<unknown> {
  const B = W.BarcodeDetector as { getSupportedFormats?: () => Promise<string[]> } | undefined
  if (!B?.getSupportedFormats) return undefined
  return await B.getSupportedFormats()
}

async function xr(): Promise<unknown> {
  const x = (navigator as unknown as { xr?: { isSessionSupported: (m: string) => Promise<boolean> } }).xr
  if (!x) return undefined
  const out: Record<string, Json> = {}
  for (const mode of ['inline', 'immersive-vr', 'immersive-ar'])
    out[mode] = await x.isSessionSupported(mode).catch((e: unknown) => (e instanceof Error ? e.name : 'error'))
  return out
}

function jsHeap(): unknown {
  const m = (performance as unknown as { memory?: { jsHeapSizeLimit: number } }).memory
  return m ? m.jsHeapSizeLimit : undefined
}

// Locales whose ICU data Chrome on Android leaves out or adds (third_party/icu/android/icudtl.dat)
const LOCALES = ['en-US', 'de', 'ja', 'zh-Hant', 'th', 'fil', 'ast', 'yue', 'sr-Latn', 'chr', 'haw', 'kok', 'brx',
  'lo', 'ckb', 'mai', 'ff', 'yo', 'gd', 'sc', 'ia', 'om', 'ti', 'ha', 'ig', 'qu', 'cv', 'kgp', 'yrl', 'ks']

/** What Intl's ICU data answers: the locales it has for dates and collation, Japanese word breaks, a locale name. */
function intl(): unknown {
  const Seg = (Intl as unknown as Any).Segmenter as
    | (new (l: string, o: object) => { segment: (s: string) => Iterable<unknown> })
    | undefined
  const DN = (Intl as unknown as Any).DisplayNames as (new (l: string[], o: object) => { of: (c: string) => string })
    | undefined
  return {
    date_locales: Intl.DateTimeFormat.supportedLocalesOf(LOCALES),
    collator_locales: Intl.Collator.supportedLocalesOf(LOCALES),
    ja_words: Seg ? [...new Seg('ja', { granularity: 'word' }).segment('今日は良い天気です')].length : null,
    kok_name: DN ? new DN(['en'], { type: 'language' }).of('kok') : null,
  } as Json
}

const PERMISSIONS = ['geolocation', 'notifications', 'push', 'midi', 'camera', 'microphone', 'background-fetch',
  'background-sync', 'persistent-storage', 'accelerometer', 'gyroscope', 'magnetometer', 'clipboard-read',
  'clipboard-write', 'payment-handler', 'idle-detection', 'periodic-background-sync', 'screen-wake-lock',
  'display-capture', 'storage-access', 'window-management', 'captured-surface-control', 'local-network-access']

/** permissions.query() for each name: its state, or TypeError where the platform lacks the name. */
async function permissions(): Promise<unknown> {
  if (!navigator.permissions) return undefined
  const out: Record<string, Json> = {}
  for (const name of PERMISSIONS) {
    const desc = name === 'push' ? { name, userVisibleOnly: true } : name === 'midi' ? { name, sysex: false } : { name }
    out[name] = await navigator.permissions.query(desc as unknown as PermissionDescriptor)
      .then((s) => s.state as string, (e: unknown) => (e instanceof TypeError ? 'TypeError' : 'error'))
  }
  return out
}

// One wheel notch the person scrolled during the capture (no page can make one): its deltas
let firstWheel: WheelEvent | null = null
addEventListener('wheel', (e) => void (firstWheel ??= e), { capture: true, passive: true })

function wheel(): unknown {
  const e = firstWheel
  if (!e) return none('unavailable', 'nobody scrolled with a wheel during the capture')
  const legacy = (e as unknown as { wheelDeltaY?: number }).wheelDeltaY
  return { delta_y: Math.abs(e.deltaY), delta_mode: e.deltaMode, wheel_delta_y: legacy === undefined ? null : Math.abs(legacy) }
}

export type SystemName = 'media_caps' | 'eme' | 'system_colors' | 'apple_system_colors' | 'scrollbar' | 'editing' |
  'window_chrome' | 'barcode_formats' | 'xr' | 'js_heap' | 'intl' | 'permissions' | 'wheel'

export function probes(): Record<SystemName, Probe> {
  return {
    media_caps: probe('MediaCapabilities.decodingInfo (1080p30), VideoDecoder.isConfigSupported (prefer-hardware)',
      mediaCaps, 'api', 10000),
    eme: probe('navigator.requestMediaKeySystemAccess (H.264, per robustness level)', eme, 'api', 15000),
    system_colors: probe('getComputedStyle of each CSS system color, light and dark color-scheme', systemColors),
    apple_system_colors: probe('getComputedStyle of each -apple-system-* color, light and dark color-scheme',
      appleSystemColors),
    scrollbar: probe('offsetWidth - clientWidth of a scrolling box', scrollbar, 'measurement'),
    editing: probe('Selection.modify (word, lineboundary)', editing, 'probe'),
    window_chrome: probe('Object.keys(window.chrome)', () =>
      (typeof W.chrome === 'object' && W.chrome !== null ? Object.keys(W.chrome as object) : undefined)),
    barcode_formats: probe('BarcodeDetector.getSupportedFormats()', barcodeFormats),
    xr: probe('navigator.xr.isSessionSupported()', xr),
    js_heap: probe('performance.memory.jsHeapSizeLimit', jsHeap),
    intl: probe('Intl supportedLocalesOf, Segmenter, DisplayNames', intl),
    permissions: probe('navigator.permissions.query()', permissions, 'api', 5000),
    wheel: probe('the first WheelEvent of the capture', wheel, 'measurement'),
  }
}
