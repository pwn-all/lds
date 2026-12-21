// The verdict: every signal with its status, value and a plain explanation (shown behind (?)). Consistency across
// surfaces as iphey, Pixelscan and BrowserScan judge it (UA ↔ Client Hints ↔ platform ↔ GPU ↔ fonts ↔ voices ↔ time
// zone ↔ network), tampering (realm-probe in eleven realms, the page probes), automation and headless inputs (CreepJS,
// sannysoft), and noise (the three runs, known-answer paths). docs/SIGNALS.md catalogues every signal with its source
// and the real devices that show it. Pure: it reads the observations, realm results, probes and the server's view.
import { FONT_CANDIDATES } from '../core/fontCandidates'
import type { Json, Observation } from '../core/types'
import { hash53, stableJson } from './hash'
import type { LieSummary } from './lies'
import type { ServerNet, StunResult } from './net'
import { hardware } from './hardware'
import type { Bench, Kind } from './hardware'
import type { ExportNoise } from './noise'
import type { Parallel } from './parallel'
import type { PageProbes } from './probes'
import type { RunsSummary } from './runs'

export type Status = 'pass' | 'warn' | 'fail' | 'info'
export type Group = 'consistency' | 'device' | 'tampering' | 'automation' | 'noise' | 'network'
export interface Signal {
  id: string
  group: Group
  status: Status
  title: string
  value: string
  help: string
}
export interface Inputs {
  observations: Observation[]
  runs: RunsSummary | null
  lies: LieSummary | null
  server: ServerNet | null
  stun: StunResult | null
  /** DevTools protocol clients read console arguments: getter hits of a console.debug(Error) (capture.ts) */
  cdp: number | null
  /** known-answer tests through toDataURL() and an offline render (noise.ts) */
  exportNoise?: ExportNoise | null
  /** benchmark medians (the runs' average) */
  bench?: Bench[]
  /** real parallel cores (parallel.ts) */
  parallel?: Parallel | null
  /** page-side tests: WebGL answers, readback paths, geometry, getter cost (probes.ts) */
  probes?: PageProbes | null
}
export type Verdict = 'consistent' | 'attention' | 'inconsistent'
export interface StableId {
  id: string
  components: string[]
  /** stable components left out because they changed between runs */
  excluded: string[]
}
export interface Analysis {
  verdict: Verdict
  signals: Signal[]
  counts: Record<Status, number>
  stableId: StableId
  /** CreepJS-style hashes: per category and per observation (first run) */
  hashes: Record<string, { hash: string; items: Record<string, string> }>
}

type Os = 'windows' | 'macos' | 'ios' | 'android' | 'linux' | 'chromeos' | 'apple' | 'unknown'
const APPLE = new Set<Os>(['macos', 'ios', 'apple'])
const sameOs = (a: Os, b: Os) =>
  a === 'unknown' || b === 'unknown' || a === b || (APPLE.has(a) && APPLE.has(b)) ||
  ((a === 'linux' && b === 'android') || (a === 'android' && b === 'linux')) // Android's platform and GPU say Linux

export function uaOs(ua: string, touch = 0): Os {
  if (/iPhone|iPod|iPad/.test(ua)) return 'ios'
  if (/Android/.test(ua)) return 'android'
  if (/CrOS/.test(ua)) return 'chromeos'
  if (/Windows/.test(ua)) return 'windows'
  if (/Macintosh|Mac OS X/.test(ua)) return touch > 1 ? 'ios' : 'macos' // iPadOS Safari presents a Mac UA, with touch
  if (/Linux|X11/.test(ua)) return 'linux'
  return 'unknown'
}
const CH_OS: Record<string, Os> = { windows: 'windows', macos: 'macos', android: 'android', linux: 'linux', 'chrome os': 'chromeos', chromeos: 'chromeos', ios: 'ios' }
export function platformOs(p: string): Os {
  if (/^Win/.test(p)) return 'windows'
  if (/^Mac/.test(p)) return 'apple' // MacIntel: a Mac, or an iPad asking for the desktop site
  if (/^(iPhone|iPad|iPod)/.test(p)) return 'ios'
  if (/^Linux (arm|aarch)/i.test(p)) return 'android' // or an ARM Linux: sameOs takes both
  if (/^Linux|^X11/.test(p)) return 'linux'
  if (/CrOS/.test(p)) return 'chromeos'
  return 'unknown'
}
export function gpuOs(renderer: string): Os | 'software' {
  if (/SwiftShader|llvmpipe|softpipe|Microsoft Basic Render/i.test(renderer)) return 'software'
  if (/Direct3D|D3D1[01]/i.test(renderer)) return 'windows'
  if (/Apple (M\d|GPU|A\d)|Metal|Intel Inc\.|ATI Technologies Inc\./i.test(renderer)) return 'apple' // the last two: macOS's GL
  if (/Adreno|Mali|PowerVR|Xclipse|Immortalis|Maleoon/i.test(renderer)) return 'android'
  if (/Mesa/i.test(renderer)) return 'linux' // Linux, ChromeOS, Android-x86; NVIDIA's own GL or Vulkan: any OS
  return 'unknown'
}

/** The UTC offsets (minutes, getTimezoneOffset's sign) a time zone has on 1 Jan and 1 Jul of `year`, by Intl. */
export function zoneOffsets(tz: string, year: number): [number, number] | null {
  try {
    const off = (m: number) => {
      const part = new Intl.DateTimeFormat('en-US', { timeZone: tz, timeZoneName: 'longOffset' })
        .formatToParts(new Date(year, m, 1, 12)).find((p) => p.type === 'timeZoneName')?.value ?? ''
      const x = /GMT([+-])(\d{1,2})(?::(\d{2}))?/.exec(part)
      return x ? -(x[1] === '-' ? -1 : 1) * (Number(x[2]) * 60 + Number(x[3] ?? 0)) : 0
    }
    return [off(0), off(6)]
  } catch {
    return null
  }
}

const STABLE = [
  'platform.os_family', 'platform.architecture', 'platform.bitness', 'platform.navigator_platform',
  'cpu.logical_processors', 'cpu.device_memory_gb', 'cpu.math', 'cpu.libm_trig', 'cpu.nan_sign',
  'gpu.webgl.unmasked_vendor', 'gpu.webgl.unmasked_renderer', 'gpu.webgl.extensions', 'gpu.webgl.limits',
  'gpu.webgl.precision', 'gpu.webgl2.extensions', 'gpu.webgl2.limits',
  'display.screen_width', 'display.screen_height', 'display.color_depth', 'display.device_pixel_ratio', 'display.color_gamut',
  'audio.sample_rate', 'audio.max_channel_count', 'audio.offline_render_hash',
  'fonts.families', 'fonts.coverage', 'browser.timezone', 'browser.languages', 'browser.family', 'browser.engine',
  'capabilities.video_codecs', 'capabilities.audio_codecs',
  'render.canvas_geometry', 'render.canvas_text', 'render.text_metrics', 'render.emoji_metrics', 'render.dom_rects',
  'render.form_controls',
]

export function analyze(x: Inputs): Analysis {
  const obs = new Map(x.observations.map((o) => [`${o.category}.${o.name}`, o]))
  const v = (k: string): Json | undefined => {
    const o = obs.get(k)
    return o && (o.status === 'available' || o.status === 'user_declared') ? o.value : undefined
  }
  const str = (k: string) => (typeof v(k) === 'string' ? (v(k) as string) : '')
  const rec = (k: string) => {
    const o = v(k)
    return o && typeof o === 'object' && !Array.isArray(o) ? (o as Record<string, Json>) : null
  }
  const signals: Signal[] = []
  const add = (id: string, group: Group, status: Status, title: string, value: string, help: string) =>
    signals.push({ id, group, status, title, value, help })

  const ua = str('platform.user_agent')
  const touch = Number(v('browser.max_touch_points') ?? 0)
  const os = uaOs(ua, touch)
  const chromium = /Chrome\/|Edg\//.test(ua) && os !== 'ios' // every iOS browser is WebKit
  const webkit = os === 'ios' || (/Safari\//.test(ua) && !/Chrome\/|Chromium\//.test(ua))
  const uad = rec('platform.ua_data')
  const mobileUa = /Mobi|iPhone|iPod|Android.*Mobile/.test(ua)
  // iPadOS Safari's desktop mode: a Mac user agent with touch, MacIntel in windows and "iPad" in every worker
  const platBy = x.lies?.differs['navigator.platform']
  const ipadDesktop = webkit && /Macintosh/.test(ua) && touch > 1 && !!platBy
    && Object.entries(platBy).every(([r, p]) => p === (WINDOW_REALMS.has(r) ? 'MacIntel' : 'iPad'))
  // Chrome on Android asking for desktop sites: a Linux x86_64 user agent and Linux hints, an ARM navigator.platform
  const androidDesktop = os === 'linux' && /^Linux (arm|aarch)/i.test(str('platform.navigator_platform'))

  // ---- consistency ----------------------------------------------------------------------------------------------
  if (uad) {
    const chOs = CH_OS[String(uad.platform ?? '').toLowerCase()] ?? 'unknown'
    const brands = Array.isArray(uad.brands) ? (uad.brands as { brand?: string; version?: string }[]) : []
    const major = /(?:Chrome|Edg)\/(\d+)/.exec(ua)?.[1]
    const brandMajor = brands.find((b) => /Chrom|Edge|Opera|Brave/.test(b.brand ?? ''))?.version
    const bad = [
      !sameOs(os, chOs) && `UA says ${os}, Client Hints say ${chOs}`,
      major && brandMajor && major !== brandMajor && `UA version ${major}, brands ${brandMajor}`,
      typeof uad.mobile === 'boolean' && uad.mobile !== mobileUa && os !== 'ios' && `UA mobile ${mobileUa}, Client Hints mobile ${uad.mobile}`,
    ].filter(Boolean) as string[]
    add('ua_ch', 'consistency', bad.length ? 'fail' : 'pass', 'User agent and Client Hints agree', bad.join('; ') || `${uad.platform}, ${brands.map((b) => `${b.brand} ${b.version}`).join(', ')}`,
      'Chromium browsers report the OS, version and form factor twice: in the user-agent string and in User-Agent Client Hints (navigator.userAgentData). A changed user agent that leaves the Client Hints as they were contradicts itself; every fingerprint site compares the two.')
  } else {
    add('ua_ch', 'consistency', 'info', 'User agent and Client Hints agree', chromium ? 'no Client Hints (an insecure page or a browser that removed them)' : 'not a Chromium browser: no Client Hints',
      'Only Chromium browsers have User-Agent Client Hints, and only on secure (https) pages. Safari never has them.')
  }
  const plat = str('platform.navigator_platform')
  if (plat) {
    const po = platformOs(plat)
    const x86Android = os === 'android' && /x86|i686|amd64/i.test(plat)
    add('ua_platform', 'consistency', !sameOs(os, po) ? 'fail' : x86Android ? 'warn' : 'pass', 'User agent and navigator.platform agree',
      x86Android ? `${plat}: an x86 Android (an emulator, or a desktop with a phone user agent)` : `${plat} with a ${os} user agent`,
      'navigator.platform names the OS build of the browser (Win32, MacIntel, iPhone, Linux armv8l, Linux x86_64). A user agent of another OS next to it is a changed user agent; phones run ARM, so an x86 platform under an Android user agent is an emulator or a desktop.')
  }
  const renderer = str('gpu.webgl.unmasked_renderer') || str('gpu.webgl.renderer')
  if (renderer) {
    const g = gpuOs(renderer)
    const desktopGpu = (os === 'android' || os === 'ios') && /Intel|NVIDIA|GeForce|Radeon|AMD|Mesa|Direct3D/i.test(renderer)
    // software rendering of the OS's own kind (Windows' WARP; SwiftShader or llvmpipe on a Windows or Linux desktop) is a
    // virtual machine, a remote desktop or a missing GPU driver; WARP exists on Windows only, and Macs and phones always
    // have a GPU
    const warp = /Microsoft Basic Render/i.test(renderer)
    const ownSoftware = warp ? os === 'windows' : os === 'windows' || os === 'linux' || os === 'chromeos'
    const status: Status = g === 'software' ? (ownSoftware ? 'info' : warp ? 'fail' : 'warn') : desktopGpu || !sameOs(os, g) ? 'fail' : 'pass'
    add('ua_gpu', 'consistency', status, 'GPU fits the OS', g === 'software' && ownSoftware ? `software rendering: a virtual machine, remote desktop or no GPU driver (${renderer})` : renderer,
      'WebGL names the graphics stack: Direct3D through ANGLE on Windows, Metal or "Apple GPU" on Apple devices, Adreno or Mali on Android phones, Mesa or Vulkan on Linux. A software renderer means no GPU at work: Windows\' WARP (Microsoft Basic Render Driver) in a virtual machine, over remote desktop or without a driver, SwiftShader or llvmpipe on a Windows or Linux desktop without one: information. WARP under another OS, or software rendering under a Mac or phone user agent, which always have a GPU, contradicts the user agent.')
  }
  const fonts = Array.isArray(v('fonts.families')) ? (v('fonts.families') as string[]) : null
  if (fonts) {
    const has = (f: string) => fonts.includes(f)
    const need: Partial<Record<Os, string>> = { windows: 'Segoe UI', macos: 'Helvetica Neue', ios: 'Helvetica Neue', android: 'Roboto' }
    const foreign = [
      os !== 'windows' && has('Segoe UI') && has('Segoe UI Emoji') && 'Windows fonts (Segoe UI, Segoe UI Emoji)',
      !APPLE.has(os) && has('Apple Color Emoji') && 'Apple fonts (Apple Color Emoji)',
    ].filter(Boolean) as string[]
    const missing = need[os] && !has(need[os]!) ? need[os] : null
    // fewest families real devices of each OS found with this page's candidate list (Windows 11 106, macOS 161-163,
    // iOS 97, Android 27-30): an empty or foreign font set finds far fewer (Pixelscan Masking, iphey butterfly)
    const least: Partial<Record<Os, number>> = { windows: 60, macos: 100, ios: 60, android: 15 }
    const few = fonts.length < (least[os] ?? 0) && v('fonts.method') !== 'local_font_access'
    const he = rec('platform.ua_data')?.high_entropy as Record<string, Json> | undefined
    const winMajor = os === 'windows' && typeof he?.platformVersion === 'string' ? Number(he.platformVersion.split('.')[0]) : NaN
    const win11 = has('Segoe UI Variable Display') || has('Segoe Fluent Icons')
    const pref = rec('fonts.preferences')
    const warns = [
      ...foreign,
      (os === 'windows' || APPLE.has(os)) && has('Noto Color Emoji') && 'Noto Color Emoji (Android\'s and Linux\'s emoji font)',
      few && `${fonts.length} families (a real ${os} finds ${least[os]} or more here)`,
      winMajor >= 13 && !win11 && 'Windows 11 Client Hints without Windows 11 fonts (Segoe UI Variable, Segoe Fluent Icons)',
      winMajor > 0 && winMajor < 13 && win11 && 'Windows 11 fonts under Windows 10 Client Hints',
      os === 'windows' && (has('Segoe UI Variable') || has('Sitka')) && 'typographic family names (Chrome on Windows finds "Segoe UI Variable Display", not "Segoe UI Variable")',
      pref && typeof pref.system === 'number' && pref.system === pref.serif && 'system-ui renders as serif (no system font)',
      pref && typeof pref.mono === 'number' && pref.mono === pref.serif && 'monospace renders as serif',
      os === 'ios' && MAC_ONLY_FONTS.filter(has).length >= 3 && `a Mac's fonts under an iOS user agent (${MAC_ONLY_FONTS.filter(has).slice(0, 4).join(', ')})`,
      os === 'ios' && IOS_FONTS.filter((f) => !has(f)).length >= 4 && `no ${IOS_FONTS.filter((f) => !has(f)).slice(0, 4).join(', ')}: fonts every iPhone has`,
      os === 'ios' && appleRelease(ua) >= 27 && has('Kefa') && 'Kefa, which iOS 27 has not (a Mac\'s or an older iOS\'s fonts)',
      os === 'macos' && Number(v('fonts.candidates')) >= FONT_CANDIDATES.length && !has('GB18030 Bitmap') && 'no GB18030 Bitmap (every Mac has it: fonts from another system)',
      os === 'windows' && !has('Mongolian Baiti') && ['Gulim', 'Dotum', 'MingLiU'].some(has) && 'a Windows Server font set (Gulim, Dotum or MingLiU without Mongolian Baiti)',
    ].filter(Boolean) as string[]
    add('ua_fonts', 'consistency', missing ? 'fail' : warns.length ? 'warn' : 'pass', 'Fonts fit the OS',
      missing ? `no ${missing}, every ${os} has it` : warns.length ? warns.join('; ') : `${fonts.length} known families`,
      'Each OS ships its own fonts: Segoe UI on Windows (Segoe UI Variable and Segoe Fluent Icons from Windows 11; Windows Server has Gulim, Dotum and MingLiU but no Mongolian Baiti), Helvetica Neue and Apple Color Emoji on Apple devices (every Mac also GB18030 Bitmap; an iPhone none of a Mac\'s Geneva, Monaco or Tahoma, and on iOS 27 no Kefa), Roboto on Android. A missing system font, far fewer families than the OS has, or another OS\'s emoji font says the fonts come from another system than the user agent claims (Pixelscan "Masking", iphey "butterfly"). Installed fonts (Office, design apps) add families, so extra fonts only warn.')
  }
  const voices = Array.isArray(v('capabilities.speech_voices')) ? (v('capabilities.speech_voices') as { name?: string; uri?: string | null; local?: boolean }[]) : null
  if (voices) {
    const ms = voices.some((x) => /^Microsoft /.test(x.name ?? ''))
    const apple = voices.some((x) => /^com\.apple\./.test(x.uri ?? '') || /^(Samantha|Alex|Daniel|Karen|Moira)$/.test(x.name ?? ''))
    const google = voices.some((x) => x.local === false && /^Google /.test(x.name ?? ''))
    const bad = [ms && os !== 'windows' && `Microsoft voices with a ${os} user agent`, apple && !APPLE.has(os) && `Apple voices with a ${os} user agent`,
      google && (webkit || os === 'android') && 'Google\'s network voices (only Chrome on a desktop lists them)',
      webkit && voices.some((x) => /^(kal|slt|rms|awb)$/i.test(x.name ?? '')) && 'Flite voices (WebKitGTK\'s, not Safari\'s)'].filter(Boolean) as string[]
    const none = webkit && !voices.length
    add('ua_voices', 'consistency', bad.length ? 'fail' : none ? 'warn' : 'pass', 'Speech voices fit the OS', bad.join('; ') || (none ? 'no voices (Safari lists the system\'s, 60 and more)' : `${voices.length} voices`),
      'speechSynthesis lists the voices the OS installed: Microsoft voices on Windows, Apple voices on macOS and iOS (Safari lists 60 and more), the TTS engine\'s on Android; Google Chrome on a desktop adds Google\'s network voices. They cannot be faked without a native change.')
  }
  const tz = str('browser.timezone')
  const te = rec('browser.timezone_engine')
  if (tz && te && typeof te.offset_jan === 'number') {
    const want = zoneOffsets(tz, new Date().getFullYear())
    const got: [number, number] = [te.offset_jan, Number(te.offset_jul)]
    const ok = !want || (want[0] === got[0] && want[1] === got[1])
    add('timezone', 'consistency', ok ? 'pass' : 'fail', 'Time zone and clock offset agree', ok ? tz : `${tz} is UTC${fmtOff(want![0])}, the clock says UTC${fmtOff(got[0])}`,
      'The time zone name (Intl) and the clock\'s offset (Date.getTimezoneOffset) come from the same engine data. A script that changes one of them leaves the other: the time zone then disagrees with the clock.')
  }
  const langs = Array.isArray(v('browser.languages')) ? (v('browser.languages') as string[]) : []
  const lang = str('browser.language')
  const locale = str('browser.locale')
  if (langs.length || lang) {
    const prim = (s: string) => s.split('-')[0]!.toLowerCase()
    const [st, text] = judge([
      !langs.length && ['fail', 'navigator.languages is empty'],
      lang && langs[0] && lang !== langs[0] && ['warn', `language ${lang}, languages[0] ${langs[0]}`],
      chromium && !/Edg(A|iOS)?\//.test(ua) && /-/.test(locale) && !CHROME_REGIONAL.has(locale) && ['warn', `Intl locale ${locale}: Chrome formats in its UI language (${prim(locale)})`],
      locale && langs[0] && prim(locale) !== prim(langs[0]) && ['info', `Intl locale ${locale}`],
    ], langs.join(', '))
    add('languages', 'consistency', st, 'Languages agree', text,
      'navigator.language is the first of navigator.languages; Intl formats in the browser\'s own language. Chromium\'s Intl locale is its UI language, with a region only for its regional translations (en-GB, es-419, pt-BR, zh-TW …): "de-DE" from Chrome was set by a script or emulation. An Intl locale in another language than the first preferred one is normal (the OS or browser in one language, pages preferred in another): information only.')
  }
  const sw = Number(v('display.screen_width') ?? 0), sh = Number(v('display.screen_height') ?? 0)
  const aw = Number(v('display.avail_width') ?? 0), ah = Number(v('display.avail_height') ?? 0)
  if (sw && sh) {
    const ow = Number(v('display.outer_width') ?? 0), oh = Number(v('display.outer_height') ?? 0)
    const iw = Number(v('display.inner_width') ?? 0), ih = Number(v('display.inner_height') ?? 0)
    const desk = !mobileUa && os !== 'ios' && os !== 'android'
    const orient = str('display.orientation')
    // iPadOS keeps the screen in portrait and gives the available area as rotated (a real iPad in landscape)
    const rotated = os === 'ios' && aw === sh && ah === sw && aw !== ah
    const [st, text] = judge([
      rotated && ['info', `available area ${aw}×${ah}: the ${sw}×${sh} screen turned (iPadOS in landscape)`],
      !rotated && aw > sw && ['fail', 'available width > screen'], !rotated && ah > sh && ['fail', 'available height > screen'],
      mobileUa && Math.min(sw, sh) > 1100 && ['fail', 'a phone screen over 1100 px wide'],
      (mobileUa || os === 'ios') && touch === 0 && ['fail', 'a phone or tablet without touch'],
      desk && ow > 0 && (iw > ow || ih > oh) && ['fail', `the page (${iw}×${ih}) is larger than its window (${ow}×${oh})`],
      // Android swaps the screen's sides on rotation; iOS keeps them in portrait
      os === 'android' && orient && (/portrait/.test(orient) ? sw > sh : /landscape/.test(orient) ? sw < sh : false) && ['fail', `${orient} with a ${sw}×${sh} screen`],
      desk && ow > 0 && (ow > sw || oh > sh) && ['warn', `the window (${ow}×${oh}) is larger than the screen`],
      desk && ow > 0 && ow === iw && oh === ih && ['info', 'the window has no frame (fullscreen, kiosk or headless)'],
    ], `${sw}×${sh} @${v('display.device_pixel_ratio')}x, ${touch} touch points`)
    add('screen', 'consistency', st, 'Screen and input are plausible', text,
      'The available area fits inside the screen and the page inside its window; a desktop window has a frame (tabs, toolbar) and fits the screen; a phone\'s orientation matches its screen; phones have narrow screens in CSS pixels and touch input. A window as large as the page is fullscreen or headless.')
  }
  if (x.lies) {
    // Safari's innerWidth is the visual viewport: narrower than the layout width CSS sees while the page is zoomed in
    // (pinch, or iOS zooming a focused editable under 16 px to 16/15). A width query alone, its innerWidth below the
    // collected one by 1-4×, is that zoom; an innerWidth set by a script is the same in both.
    const innerW = Number(v('display.inner_width') ?? 0)
    const zoomed = (q: string) => {
      const m = /^\(min-width: (\d+)px\) and \(max-width: (\d+)px\)$/.exec(q)
      const r = m ? innerW / (Number(m[1]) + 1) : 0
      return webkit && os === 'ios' && r > 1.01 && r < 4
    }
    const cssBad = x.lies.css.filter((q) => !zoomed(q))
    add('css_js', 'consistency', cssBad.length ? 'fail' : x.lies.css.length ? 'info' : 'pass', 'CSS media queries match JavaScript',
      cssBad.join(', ') || (x.lies.css.length ? `${x.lies.css.join(', ')}: the page was zoomed in (Safari's innerWidth is the visual viewport)` : 'screen, resolution and viewport match'),
      'The CSS engine answers media queries (device-width, resolution) from the same values JavaScript reports. A script that changes screen.width, innerWidth or devicePixelRatio does not change what CSS sees (widths within 1 px: phones have fractional CSS sizes).')
    const d = Object.keys(x.lies.differs)
    // Safari's fingerprinting protection gives a frame its own size as the screen and salts canvas per page: privacy
    // features, not lies (a frame's screen in WebKit is information; elsewhere both warn)
    const soft = (k: string) => k.startsWith('screen.') || k === 'canvas' || k === 'text' || (k === 'webgl' && noWebgl(x.lies!.differs.webgl!))
    // iPadOS Safari in its default desktop mode: windows say MacIntel under a Mac user agent, its workers keep "iPad"
    // and send the iPad user agent (a real iPad's capture); without touch a Mac user agent cannot show it
    const ipadKey = (k: string) => ipadDesktop && (k === 'navigator.platform' || (k === 'webgl' && noWebgl(x.lies!.differs.webgl!))
      || (k === 'http' && Object.values(x.lies!.differs.http!).every((h) => h === x.lies!.differs.http!.top || /\(iPad; CPU OS /.test(String(h)))))
    const st: Status = d.some((k) => !soft(k) && !ipadKey(k)) ? 'fail' : d.some((k) => !ipadKey(k) && (!k.startsWith('screen.') || !webkit)) ? 'warn' : d.length ? 'info' : 'pass'
    // each differing value with the realms that report other than the page (or than most realms, without the page)
    const odd = (k: string) => {
      const by = x.lies!.differs[k]!
      const ref = 'top' in by ? JSON.stringify(by.top) : JSON.stringify(Object.values(by)[0])
      return `${k} (${Object.keys(by).filter((r) => JSON.stringify(by[r]) !== ref).join(', ')})`
    }
    add('realm_values', 'consistency', st, 'Workers and frames report the same', d.length ? d.map(odd).join('; ') : `${x.lies.answered} realms agree`,
      'Workers and frames have their own navigator, Intl, WebGL, canvas and window position, and in server mode their requests carry their own User-Agent and Accept-Language headers. An override injected into the page only leaves the worker\'s or frame\'s true values; CreepJS and iphey compare them. Safari\'s fingerprinting protection gives a frame its own size as its screen (information in WebKit) and may salt canvas per realm, and workers have their own font settings, so canvas and text differences warn.')
  }

  if (ipadDesktop) {
    add('device_mode', 'consistency', 'info', 'iPadOS Safari in desktop mode', 'a Mac user agent with touch; its workers say iPad',
      'Safari on an iPad asks for desktop sites by default: the page gets a Mac user agent and MacIntel, but the screen has touch points and an iPad\'s size, and workers keep navigator.platform "iPad" and the iPad user agent. A Mac user agent without touch cannot show that.')
  }

  // ---- device hardware -------------------------------------------------------------------------------------------
  const kind: Kind | null = os === 'android' && mobileUa ? 'android-phone' : os === 'ios' && /iPhone/.test(ua) ? 'ios-phone'
    : os === 'macos' || os === 'windows' || os === 'linux' ? os : null
  const engine = chromium ? 'chromium' : webkit ? 'webkit' : 'other'
  for (const h of hardware({ phone: mobileUa || os === 'ios', os, engine, kind }, v, x.bench ?? [], x.parallel ?? null)) {
    add(h.id, 'device', h.status, h.title, h.value, h.help)
  }

  // ---- tampering ------------------------------------------------------------------------------------------------
  // Chrome on iOS is WebKit with Chrome's own page scripts (WKUserScript): navigator.credentials as an own property (its
  // passkey bridge), __gCrWeb, gcrweb and _injected_* globals. A real iPhone's Chrome shows them; other browsers do not.
  const crios = os === 'ios' && /CriOS\//.test(ua)
  const own = (l: { api: string; flags: string[] }) => CRIOS_OWN.has(l.api) && l.flags.every((f) => f === 'instance-own')
  if (x.lies) {
    const real = x.lies.lies.filter((l) => !(crios && own(l)))
    const n = real.length
    const apis = [...new Set(real.map((l) => l.api))]
    const expected = [...new Set(x.lies.lies.filter((l) => crios && own(l)).map((l) => l.api))]
    add('lies', 'tampering', n ? 'fail' : expected.length ? 'info' : 'pass', 'No API is overridden by a script',
      n ? `${apis.length} APIs: ${apis.slice(0, 6).join(', ')}${apis.length > 6 ? '…' : ''}` : expected.length ? `${expected.join(', ')}: Chrome on iOS defines it itself` : `${x.lies.answered} realms checked`,
      'Native browser functions have a fixed shape: their source reads "[native code]", they have only a length and a name, throw a TypeError on a foreign object and sit on the prototype. A JavaScript override (stealth plugins, extensions, antidetects that inject scripts) breaks one of these in some realm. This is CreepJS\'s "lies" with our own tests. Chrome on iOS runs on WebKit and adds its own scripts to every page; its navigator.credentials (the passkey bridge) is its own, not a lie.')
  }
  const gk0 = rec('capabilities.global_keys')
  const cr = (Array.isArray(gk0?.window) ? gk0.window : []).filter((k): k is string => typeof k === 'string' && CRIOS_GLOBALS.test(k))
  if (crios || cr.length) {
    add('ios_chrome', 'tampering', !crios ? 'warn' : 'info', 'Chrome on iOS\'s own scripts',
      crios ? `${cr.length} of its globals${cr.length ? ` (${cr.slice(0, 3).join(', ')}…)` : ''}: expected for Chrome on iOS` : `Chrome on iOS's globals under another user agent: ${cr.slice(0, 4).join(', ')}`,
      'Chrome on iOS draws pages with WebKit and injects its own scripts: __gCrWeb, gcrweb and _injected_* globals (autofill, passkeys, printing, navigation) and its own navigator.credentials. They are expected under a CriOS user agent; under another one they show a page in Chrome on iOS that hides its name, or copied globals.')
  }
  if (x.cdp !== null) {
    add('cdp', 'automation', x.cdp > 0 ? 'warn' : 'pass', 'No DevTools protocol client reads the console', x.cdp > 0 ? 'console arguments were read' : 'not read',
      'An automation tool on the Chrome DevTools Protocol (Puppeteer, Playwright, Selenium 4) serialises everything the page logs, which runs a getter the page planted. Open DevTools do the same, so this only warns.')
  }

  // ---- automation -----------------------------------------------------------------------------------------------
  const hi = rec('browser.headless_inputs')
  const autos = [
    v('browser.webdriver') === true && 'navigator.webdriver is true',
    /Headless/.test(ua) && 'the user agent says Headless',
    hi && hi.notification_permission === 'denied' && hi.permissions_notifications === 'prompt' && 'notification permission denied but asks',
    chromium && hi && hi.chrome_in_window === false && !/Android/.test(ua) && 'no window.chrome',
    chromium && !mobileUa && !androidDesktop && hi && hi.plugins_length === 0 && 'no plugins in desktop Chrome',
    hi && hi.worker_swiftshader === true && 'the worker renders with SwiftShader',
    Number(v('display.outer_width') ?? 1) === 0 && 'outerWidth is 0',
  ].filter(Boolean) as string[]
  const gk = rec('capabilities.global_keys')
  const driver = [...(Array.isArray(gk?.window) ? gk.window : []), ...(Array.isArray(gk?.document) ? gk.document : [])]
    .filter((k): k is string => typeof k === 'string' && DRIVER_GLOBALS.test(k))
  const runtimeNew = rec('browser.headless_inputs')?.chrome_runtime_new as Record<string, Json> | null | undefined
  const stealth = [
    driver.length > 0 && `automation globals: ${driver.slice(0, 4).join(', ')}`,
    runtimeNew && Object.values(runtimeNew).includes('constructed') && 'chrome.runtime functions are constructible (a stealth plugin\'s)',
    hi && (hi.srcdoc_iframe_content_window === true || hi.iframe_content_window === true) && 'a frame not yet inserted has a contentWindow (an iframe proxy)',
  ].filter(Boolean) as string[]
  add('automation', 'automation', stealth.length || autos.some((a) => /webdriver|Headless/.test(a)) ? 'fail' : autos.length ? 'warn' : 'pass', 'No automation or headless traces',
    [...stealth, ...autos].join('; ') || 'none',
    'What automated and headless browsers show: navigator.webdriver, "HeadlessChrome", globals their drivers leave (cdc_…, __playwright…, callPhantom), stealth plugins\' traces (constructible chrome.runtime functions, an iframe proxy), a denied notification permission that still prompts, no window.chrome or plugins in desktop Chrome, a software renderer in workers, a window without outer size (BotD, sannysoft, CreepJS\'s headless and stealth scores).')

  // ---- noise ----------------------------------------------------------------------------------------------------
  if (x.runs && x.runs.runs > 1) {
    // a person's doing, not randomisation: the window resized (a permission bar, the address bar, DevTools, scrollbars),
    // and a device connected or a permission granted during the capture
    const win = x.runs.noise.filter((k) => WINDOW_STATE.test(k))
    const dev = x.runs.noise.filter((k) => DEVICE_STATE.test(k))
    const focus = x.runs.noise.filter((k) => FOCUS_STATE.test(k))
    const rest = randomised(x.runs.noise)
    const list = (ks: string[]) => `${ks.slice(0, 8).join(', ')}${ks.length > 8 ? '…' : ''}`
    const [st, text] = judge([
      rest.length > 0 && ['warn', `changed: ${list(rest)}`],
      win.length > 0 && ['info', `the window changed size between runs (${list(win)})`],
      dev.length > 0 && ['info', `devices or permissions changed during the capture (${list(dev)})`],
      focus.length > 0 && ['info', `editing answers changed with the page's focus or selection (${list(focus)})`],
    ], `${x.runs.runs} runs, no randomisation`)
    add('noise', 'noise', st, 'Same values in every run', text,
      'The whole collection ran several times in fresh workers and frames. A deterministic surface (canvas, audio, WebGL readback, fonts, lists) that changes between runs is randomised: a browser\'s anti-fingerprinting (Brave, Safari\'s protection) or an antidetect\'s noise. The window\'s size (a permission bar, the address bar, DevTools) and the media devices (one connected, or listed with names once the camera or microphone is allowed) and Safari\'s selection answers (they follow the page\'s focus: a real Mac\'s Safari moved a word by 4 in the first run and by 5 later) change by a person\'s doing: information. Measurements (timings, latency, refresh rate) vary by nature and are shown with their AVG ± threshold instead.')
  }
  const noisy = (k: string) => {
    const n = rec(k)
    return n ? n.exact === false || n.repeat_same === false : null
  }
  for (const [k, id, what] of [['render.canvas_noise', 'canvas_noise', 'canvas'], ['audio.noise', 'audio_noise', 'audio']] as const) {
    const n = noisy(k)
    if (n === null) continue
    add(id, 'noise', n ? 'warn' : 'pass', `No ${what} readout noise`, n ? 'known pixels or samples read back changed' : 'exact',
      `The page draws (or renders) something with a known result and reads it back twice. A browser that adds noise to ${what} readouts returns other values, or different ones each time.`)
  }

  const en = x.exportNoise
  if (en?.canvas) {
    add('canvas_export', 'noise', en.canvas.changed ? 'warn' : 'pass', 'No canvas export noise',
      en.canvas.changed ? `${en.canvas.changed} of 2048 pixels read back changed (up to ${en.canvas.max})` : 'getImageData() and the PNG export return the known image',
      'A known image (every pixel unlike its neighbours) is put on a canvas, read back with getImageData() and through toDataURL() and an <img>. A browser that adds noise to readouts or exports (a per-site or per-profile seed: Brave, Safari\'s protection, antidetects, LDS\'s profile noise) returns other pixels, the same ones every time, so repeated runs cannot see it.')
  }
  if (typeof en?.audio === 'number') {
    add('audio_export', 'noise', en.audio > 0 ? 'warn' : 'pass', 'No offline audio noise', en.audio > 0 ? `a constant 0.1 renders off by up to ${en.audio.toExponential(2)}` : 'a constant 0.1 renders exactly',
      'An offline render of a constant 0.1 must give float32 0.1 in every sample. Audio noise (a per-site or per-profile seed) moves its low bits.')
  }

  // ---- network --------------------------------------------------------------------------------------------------
  const hello = rec('browser.tls_hello')
  if (hello) {
    const ciphers = Array.isArray(hello.ciphers) ? (hello.ciphers as number[]) : []
    const grease = ciphers.some((c) => (c & 0x0f0f) === 0x0a0a)
    const suite = String(hello.ja4 ?? '').split('_')[1] ?? ''
    const groups = Array.isArray(hello.groups) ? (hello.groups as number[]) : []
    const major = Number(/(?:Chrome|Edg)\/(\d+)/.exec(ua)?.[1] ?? 0)
    const [st, text] = judge([
      (chromium || webkit) && !grease && ['fail', 'no GREASE (an HTTP library, not a browser)'],
      chromium && suite && suite !== TLS_SUITES.chromium && ['fail', `cipher list ${suite} is not Chromium's (${TLS_SUITES.chromium})`],
      webkit && suite && suite !== TLS_SUITES.safari && ['warn', `cipher list ${suite} is not Safari's (${TLS_SUITES.safari})`],
      chromium && major >= 131 && groups.length > 0 && !groups.includes(0x11ec) && ['warn', `no X25519MLKEM768 from Chrome ${major}`],
      chromium && hello.ech === false && ['warn', 'no ECH extension (Chrome sends ECH GREASE)'],
    ], `${hello.ja4 ?? ''}${grease ? ', GREASE' : ''}`)
    add('tls', 'network', st, 'TLS handshake fits the browser', text,
      'Chrome and Safari put random GREASE values into their TLS ClientHello; HTTP libraries (curl, Python, Go) do not. Each engine offers its own cipher list (the middle part of JA4: Chromium 8daaf6152771, Safari a09f3c656075); Chrome adds the post-quantum X25519MLKEM768 group (from 131) and an ECH extension. JA4 sorts the extensions, so Chrome\'s shuffled order keeps one JA4.')
  }
  const h2 = rec('browser.http2')
  if (h2 && typeof h2.akamai_fingerprint === 'string') {
    const [settings, window, , order] = h2.akamai_fingerprint.split('|')
    const fam = chromium ? H2.chromium : webkit ? H2.safari : null
    const st: Status = !fam ? 'pass' : order !== fam.order ? 'fail' : settings !== fam.settings || window !== fam.window ? (chromium ? 'fail' : 'warn') : 'pass'
    add('http2', 'network', st, 'HTTP/2 fits the browser', h2.akamai_fingerprint,
      'Each browser engine opens HTTP/2 with its own SETTINGS, window size and pseudo-header order (Akamai\'s fingerprint): Chromium 1:65536;2:0;4:6291456;6:262144, 15663105 and :method, :authority, :scheme, :path; Safari 2:0;3:100;4:2097152;9:1, 10420225 and :method, :scheme, :authority, :path. Another one with the user agent\'s browser is another HTTP stack.')
  }
  const syn = rec('browser.tcp_syn')
  const synOs = (ttl: unknown): Os => (ttl === 128 ? 'windows' : ttl === 64 ? 'linux' : 'unknown')
  if (syn && typeof syn.initial_ttl === 'number') {
    const so = synOs(syn.initial_ttl)
    const fits = so === 'unknown' || (so === 'windows' ? os === 'windows' : os !== 'windows')
    const mss = typeof syn.mss === 'number' && syn.mss < 1460 ? `, MSS ${syn.mss} (a tunnel or VPN takes ${1460 - syn.mss} bytes)` : ''
    add('tcp', 'network', fits ? 'pass' : 'warn', 'TCP/IP stack fits the OS', `initial TTL ${syn.initial_ttl}, ${String(syn.p0f ?? '')}${mss}`,
      'The first TCP packet carries the OS\'s defaults: Windows starts at TTL 128, Linux, Android, macOS and iOS at 64, each with its own window and options (p0f). A proxy or VPN opens its own connection, so a mismatch means the connection is not the device\'s, or the user agent is not.')
  }
  if (x.server) {
    const hdr = (n: string) => x.server!.headers.find(([k]) => k.toLowerCase() === n)?.[1] ?? ''
    const al = hdr('accept-language').split(',')[0]?.split(';')[0]?.trim() ?? ''
    const ne = rec('browser.navigator_extras')
    const secure = obs.get('platform.ua_data')?.status === 'available' // Client Hints go to secure origins only
    const chPlat = hdr('sec-ch-ua-platform').replace(/"/g, '')
    const dnt = typeof ne?.do_not_track === 'string' && ne.do_not_track !== 'unspecified' ? ne.do_not_track : null
    const google = Array.isArray(uad?.brands) && (uad!.brands as Record<string, Json>[]).some((b) => b.brand === 'Google Chrome')
    const [st, text] = judge([
      hdr('user-agent') && ua && hdr('user-agent') !== ua && ['fail', 'the User-Agent header differs from navigator.userAgent'],
      al && langs[0] && al !== langs[0] && ['fail', `Accept-Language ${al}, navigator.languages[0] ${langs[0]}`],
      chromium && secure && !hdr('sec-ch-ua') && ['fail', 'no Sec-CH-UA header from Chromium on a secure page'],
      webkit && hdr('sec-ch-ua') && ['fail', 'Sec-CH-UA headers from Safari (it sends none)'],
      chPlat && uad?.platform && chPlat !== uad.platform && ['fail', `Sec-CH-UA-Platform ${chPlat}, userAgentData ${String(uad.platform)}`],
      ne && (hdr('dnt') || null) !== dnt && ['fail', `DNT header ${hdr('dnt') || 'absent'}, navigator.doNotTrack ${dnt ?? 'null'}`],
      google && (hdr('sec-gpc') === '1' || ne?.global_privacy_control === true) && ['warn', 'Global Privacy Control from Google Chrome (it sends none by default; Brave does)'],
      /q=0\.\d\d/.test(hdr('accept-language')) && ['warn', 'Accept-Language weights with two decimals (q=0.90: WebKitGTK writes them, Safari and Chrome write q=0.9)'],
    ], `${x.server.headers.length} headers`)
    add('headers', 'network', st, 'HTTP headers match JavaScript', text,
      'The browser sends its user agent, languages, Client Hints (Chromium, on secure pages) and Do Not Track in every request. A script that changes navigator.userAgent, languages or userAgentData does not change the headers; Safari sends no Client Hints at all. Global Privacy Control is Brave\'s default, not Chrome\'s.')
    if (x.server.p0f?.os) {
      const p = x.server.p0f.os.toLowerCase()
      const po: Os = /windows/.test(p) ? 'windows' : /mac|ios/.test(p) ? 'apple' : /android/.test(p) ? 'android' : /linux/.test(p) ? 'linux' : 'unknown'
      // a tunnel's MTU (IPIP, SIT, GRE, IPsec, OpenVPN, WireGuard): p0f sees the tunnel's endpoint, not the device
      const tunnel = TUNNEL_LINK.test(x.server.p0f.link ?? '')
      const seen = `${x.server.p0f.os} ${x.server.p0f.flavor ?? ''}, ${x.server.p0f.link ?? ''}, distance ${x.server.p0f.distance ?? '?'}`
      add('p0f', 'network', sameOs(os, po) ? 'pass' : tunnel ? 'info' : 'warn', 'p0f OS fits the user agent',
        sameOs(os, po) || !tunnel ? seen : `behind a tunnel or VPN, p0f sees its endpoint: ${seen}`,
        'p0f reads the OS from the TCP SYN as it reached the server (TTL, window, options, MTU of the link). Behind a proxy or VPN it sees the proxy\'s system; a tunnel\'s link (IPIP, SIT, GRE, IPsec, OpenVPN, WireGuard) says so, and then another OS is information.')
    }
  }
  if (x.stun) {
    const ip = x.server?.ip ?? ''
    const fam = (a: string) => (a.includes(':') ? 6 : 4)
    const same = x.stun.public.filter((a) => !ip || fam(a) === fam(ip))
    const leak = ip !== '' && same.length > 0 && !same.includes(ip)
    add('webrtc', 'network', x.stun.error ? 'info' : leak ? 'warn' : 'pass', 'WebRTC shows the same address',
      x.stun.error || `${x.stun.public.join(', ')}${ip ? ` (HTTP: ${ip})` : ''}`,
      'WebRTC asks a STUN server for the public address of the device. When a proxy or VPN carries the page but not WebRTC\'s UDP, the STUN server sees the real address: a "WebRTC leak".')
  }

  signals.push(...moreSignals({
    v, status: (k) => obs.get(k)?.status, ua, os: androidDesktop ? 'android' : os, chromium, webkit, mobileUa, touch, renderer, uad,
    he: (uad?.high_entropy as Record<string, Json> | undefined) ?? {},
    brave: rec('capabilities.apis')?.brave === true || (Array.isArray(uad?.brands) && (uad!.brands as Record<string, Json>[]).some((b) => b.brand === 'Brave')),
    langs, x,
  }))
  // GrapheneOS's per-app Sensors permission is off by default: a real Pixel then gives no motion readings. Alone it is
  // information; next to another emulation sign (desktop GPU, x86, cameras, touch, speed) it stays a warning.
  // A phone at 44100 Hz (a headset) likewise.
  if (!signals.some((s) => MOBILE_HW.has(s.id) && (s.status === 'warn' || s.status === 'fail'))) {
    for (const s of signals) {
      if (s.id === 'sensors' && s.status === 'warn' && s.value === 'no motion readings') {
        s.status = 'info'
        s.value = 'no motion readings: sensors may be blocked by an OS privacy setting (GrapheneOS\'s Sensors permission)'
      } else if (s.id === 'audio_rate' && s.status === 'warn') s.status = 'info'
    }
  }
  const brand = (re: RegExp) => Array.isArray(uad?.brands) && (uad!.brands as Record<string, Json>[]).some((b) => re.test(String(b.brand)))
  protections(signals, { ua, webkit, x, v, rec, brave: rec('capabilities.apis')?.brave === true || brand(/^Brave$/),
    samsung: /SamsungBrowser\//.test(ua) || brand(/^Samsung (Internet|Browser)$/) })
  const counts: Record<Status, number> = { pass: 0, warn: 0, fail: 0, info: 0 }
  for (const s of signals) counts[s.status]++
  return {
    verdict: counts.fail ? 'inconsistent' : counts.warn ? 'attention' : 'consistent',
    signals,
    counts,
    stableId: stableId(x.observations, x.runs),
    hashes: hashes(x.observations),
  }
}

/** A realm's WebGL that differs only by having no context (null: a worker that got none, as a real iPhone's shared
 *  and service workers in one of two captures), not by naming another GPU. */
const noWebgl = (by: Record<string, Json>) => new Set(Object.values(by).filter((v) => v !== null)).size <= 1
/** The run-to-run changes that are randomisation: without a person's (a resized window, a device connected, a permission,
 *  the page's focus and selection, which Safari's Selection.modify answers depend on in the first run). */
export const randomised = (noise: string[]) => noise.filter((k) => !WINDOW_STATE.test(k) && !DEVICE_STATE.test(k) && !FOCUS_STATE.test(k))
const FOCUS_STATE = /^capabilities\.editing$/
// runs' changes a person causes: the window's size and its viewport, the media devices and permissions
const WINDOW_STATE = /^display\.(inner_|outer_|viewport_units|media_features|screen_x|screen_y|safe_area|orientation)/
// (an audio output switched, a Bluetooth headset: the context's rate and channels follow it)
const DEVICE_STATE = /^(capabilities\.(media_devices|permissions)|audio\.(output_devices|sample_rate|max_channel_count|channel_count))$/
// fonts every real Mac lists and no real iPhone (26 Mac and 15 iPhone captures), and fonts every iPhone lists
// that Macs may lack; Safari shows web pages system fonts only, so an iPhone cannot add a Mac's
const MAC_ONLY_FONTS = ['Geneva', 'Monaco', 'Lucida Grande', 'Tahoma', 'Andale Mono', 'Apple Chancery', 'Arial Black', 'Arial Narrow',
  'Brush Script MT', 'Comic Sans MS', 'Herculanum', 'Skia', 'Webdings', 'Wingdings', 'PT Sans', 'Songti SC']
const IOS_FONTS = ['Noto Sans Adlam', 'Noto Sans Armenian', 'Noto Sans Kannada', 'Noto Sans Myanmar', 'Carlito', 'Microsoft JhengHei', 'STIX Two Text']
/** The iOS or macOS release behind an Apple user agent: Safari from 26 freezes "iPhone OS 18_x" but names its own
 *  version; Chrome and other iOS browsers name the real iOS version. */
export function appleRelease(ua: string): number {
  const safari = /Version\/(\d+)/.exec(ua)
  if (safari && !/CriOS|FxiOS|EdgiOS|OPiOS|GSA\//.test(ua)) return Number(safari[1])
  return Number(/(?:iPhone|CPU) OS (\d+)_/.exec(ua)?.[1] ?? 0)
}
// MixVisit types Safari (AVFoundation) answers on real iPhones and Macs on Safari 27, and the ones it refuses; the types
// a Mac's MediaSource takes
const APPLE_PLAYS = ['audio/3gpp', 'audio/aacp', 'audio/basic', 'audio/vnd.wave', 'video/quicktime', 'video/x-msvideo', 'video/mpeg',
  'video/3gpp2', 'video/mp4; codecs="hvc1"']
const APPLE_REFUSES = ['video/mp4; codecs="hev1"', 'video/ogg', 'video/x-matroska']
const MAC_MSE = ['audio/aacp', 'audio/ogg', 'video/quicktime', 'video/3gpp', 'video/mp2t', 'video/mp4; codecs="hev1"']
// the realms that are windows (the page and its frames); the rest are workers
const WINDOW_REALMS = new Set(['top', 'frame', 'frame_nested', 'frame_srcdoc', 'frame_sandbox'])
// p0f's link types of tunnels and VPNs (their MTU)
const TUNNEL_LINK = /IPIP|SIT|GRE|IPsec|VPN|tunnel|PPTP|L2TP|WireGuard/i
// the mobile-hardware signals that say "not a phone": a desktop GPU, an x86 platform or NaN, cameras, touch, speed
const MOBILE_HW = new Set(['ua_gpu', 'cpu_arch', 'ua_platform', 'cam_count', 'cam_kind', 'screen', 'speed'])
// the cipher-list hash of JA4 (its middle part) per TLS stack
const TLS_SUITES = { chromium: '8daaf6152771', safari: 'a09f3c656075' }
// HTTP/2 SETTINGS, WINDOW_UPDATE and pseudo-header order per engine (Akamai's fingerprint)
const H2 = {
  chromium: { settings: '1:65536;2:0;4:6291456;6:262144', window: '15663105', order: 'm,a,s,p' },
  safari: { settings: '2:0;3:100;4:2097152;9:1', window: '10420225', order: 'm,s,a,p' },
}

/** Privacy protections real browsers apply by design (docs/SIGNALS.md §6): Safari's Advanced Fingerprinting
 *  Protection (Safari 26+, on in all browsing) and Brave's Shields farbling. The signals their noise sets off become
 *  information, each only within the protection's own signature (magnitudes measured on real Safari and Brave), and
 *  one signal names the protection; the same noise in another browser still warns. */
export function protections(signals: Signal[], c: { ua: string; webkit: boolean; brave: boolean; samsung: boolean; x: Inputs;
  v: (k: string) => Json | undefined; rec: (k: string) => Record<string, Json> | null }): void {
  const safari = c.webkit && /Version\/[\d.]+ (Mobile\/\S+ )?Safari\//.test(c.ua) && !/CriOS|FxiOS|EdgiOS|OPiOS|GSA\//.test(c.ua)
  if (!safari && !c.brave && !c.samsung) return
  const p = c.x.probes ?? null
  const en = c.x.exportNoise ?? null
  const bi = c.rec('audio.buffer_integrity')
  const rb = p?.readback
  const cp = p?.canvas
  const noiseKeys = randomised(c.x.runs?.noise ?? [])
  const differs = Object.keys(c.x.lies?.differs ?? {})
  const md = c.rec('display.media_features')
  const near = (a: unknown, b: unknown) => typeof a === 'number' && typeof b === 'number' && Math.abs(a - b) <= 1
  const pdf = ['PDF Viewer', 'Chrome PDF Viewer', 'Chromium PDF Viewer', 'Microsoft Edge PDF Viewer', 'WebKit built-in PDF']
  const plugins = (c.rec('browser.navigator_extras')?.plugins ?? []) as Record<string, Json>[]
  const w = p?.webgl
  // the noise both protections add to readouts, within the magnitudes real Safari 27 and Brave give
  const common: Record<string, () => boolean> = {
    canvas_noise: () => true,
    audio_noise: () => true,
    canvas_export: () => (en?.canvas?.max ?? 0) <= 3,
    audio_export: () => (en?.audio ?? 0) <= 1e-3,
    noise: () => noiseKeys.every((k) => /^(audio|render)\./.test(k)),
  }
  // Samsung Internet noises audio only (real Galaxy phones: a constant 0.5 off by 6e-7 to 8e-7, other each render)
  const audio: Record<string, () => boolean> = { audio_noise: common.audio_noise!, audio_export: common.audio_export!,
    noise: () => noiseKeys.every((k) => k.startsWith('audio.')) }
  const rules: Record<string, () => boolean> = c.samsung ? audio : safari ? {
    ...common,
    // Safari: a salt per tab and site moves each color by −3…2 in readPixels and exports alike, and every audio render
    webgl_readback: () => !!rb && Math.max(rb.flat_changed, rb.png_vs_read, rb.draw_vs_read) <= 64,
    canvas_paths: () => !!cp && cp.subrect_changed === 0 && cp.cleared_nonzero === 0 && (cp.offscreen_changed ?? 0) <= 64 && cp.shift_changed <= 64,
    audio_paths: () => bi?.channel_data_is_copy !== false && bi?.written_read_back !== false,
    realm_values: () => differs.every((k) => k.startsWith('screen.') || k === 'canvas' || (k === 'webgl' && noWebgl(c.x.lies!.differs.webgl!))),
  } : {
    ...common,
    // Brave: farbled readouts on every path, buffers included; PDF plugins among invented ones (a real Brave: 4 of the 5
    // PDF names, "OpenSource document Viewer" and two random names); a shuffled device list;
    // a common screen size in JavaScript and the window as the device in CSS; WebGL extension objects made anew
    webgl_readback: () => true,
    canvas_paths: () => true,
    audio_paths: () => true,
    plugins: () => plugins.length <= 8 && pdf.filter((n) => plugins.some((x) => x.name === n)).length >= 3,
    device_order: () => true,
    webgl_probe: () => !!w && w.early === null && w.over_limit_error !== 0 && !w.listed_null.length && !w.same_object,
    css_js: () => (c.x.lies?.css ?? []).every((q) => /device-(width|height)/.test(q)) && near(md?.device_width, c.v('display.outer_width')) && near(md?.device_height, c.v('display.outer_height')),
  }
  const label = c.samsung ? 'Samsung Internet\'s anti-fingerprinting' : safari ? 'Safari\'s Advanced Fingerprinting Protection' : 'Brave Shields'
  const moved: string[] = []
  for (const s of signals) {
    if ((s.status === 'warn' || s.status === 'fail') && rules[s.id]?.()) {
      s.status = 'info'
      s.value = `${s.value} (${label})`
      moved.push(s.id)
    }
  }
  if (moved.length) {
    signals.push({ id: 'privacy_protection', group: 'noise', status: 'info', title: `Privacy protection: ${c.samsung ? 'Samsung Internet' : safari ? 'Safari AFP' : 'Brave Shields'}`,
      value: `${label}: ${moved.join(', ')}`,
      help: c.samsung
        ? 'Samsung Internet adds noise to Web Audio output against fingerprinting: a rendered constant comes back off in its last bits, differently each render. That is the browser\'s own, so it is information; the same in another browser still warns.'
        : safari
        ? 'Safari 26 and later protect every page from fingerprinting: canvas, WebGL and audio readouts carry noise salted per tab and site, and a frame sees its own size as the screen. These readings are Safari\'s own, within the sizes real Safari gives, so they are information; the same noise in another browser still warns.'
        : 'Brave\'s Shields farble fingerprinting surfaces: canvas, WebGL and audio readouts carry noise, navigator.plugins mixes invented plugins into the PDF ones, the media device list is shuffled, JavaScript reports a common screen size while CSS sees the window, and WebGL extension objects are made anew. These readings are Brave\'s own, so they are information; the same in another browser still fails or warns.',
    })
  }
}

const fmtOff = (m: number) => `${m <= 0 ? '+' : '-'}${String(Math.floor(Math.abs(m) / 60)).padStart(2, '0')}:${String(Math.abs(m) % 60).padStart(2, '0')}`

/** FingerprintJS-like: one hash of the stable components only, without those that changed between runs. */
export function stableId(observations: Observation[], runs: RunsSummary | null): StableId {
  const changed = new Set([...(runs?.noise ?? []), ...(runs?.varying ?? []), ...(runs?.statusChanged ?? [])])
  const picked: Record<string, Json> = {}
  const excluded: string[] = []
  for (const k of STABLE) {
    const o = observations.find((x) => `${x.category}.${x.name}` === k)
    if (!o || o.status !== 'available') continue
    if (changed.has(k)) excluded.push(k)
    else picked[k] = o.value
  }
  return { id: hash53(stableJson(picked)), components: Object.keys(picked), excluded }
}

function hashes(observations: Observation[]): Analysis['hashes'] {
  const out: Analysis['hashes'] = {}
  for (const o of observations) {
    const c = (out[o.category] ??= { hash: '', items: {} })
    c.items[o.name] = o.status === 'available' ? hash53(stableJson(o.value)) : o.status
  }
  for (const c of Object.values(out)) c.hash = hash53(stableJson(c.items))
  return out
}

// ---- signals of docs/SIGNALS.md beyond the cross-surface ones above ----------------------------------------------
type Rec = Record<string, Json>
type Finding = [Status, string] | false | null | undefined | 0 | ''
const RANK: Record<Status, number> = { pass: 0, info: 1, warn: 2, fail: 3 }
const asRec = (o: Json | undefined): Rec | null => (o && typeof o === 'object' && !Array.isArray(o) ? (o as Rec) : null)

/** The worst status of the findings and their texts; `ok` when none. */
export function judge(found: Finding[], ok: string): [Status, string] {
  const bad = found.filter(Boolean) as [Status, string][]
  if (!bad.length) return ['pass', ok]
  const top = bad.reduce((a, b) => (RANK[b[0]] > RANK[a[0]] ? b : a))[0]
  return [top, bad.map(([, t]) => t).join('; ')]
}

export interface Ctx {
  v: (k: string) => Json | undefined
  /** an observation's status (available, unavailable, unsupported, error) */
  status: (k: string) => string | undefined
  ua: string
  os: Os
  chromium: boolean
  webkit: boolean
  mobileUa: boolean
  touch: number
  renderer: string
  uad: Rec | null
  /** userAgentData.getHighEntropyValues() */
  he: Rec
  brave: boolean
  langs: string[]
  x: Inputs
}

// Chromium's Intl locale is its UI locale: a region only where Chrome ships a regional UI translation
const CHROME_REGIONAL = new Set(['en-US', 'en-GB', 'es-419', 'fr-CA', 'pt-BR', 'pt-PT', 'zh-CN', 'zh-HK', 'zh-TW'])
// Chrome on iOS's page scripts (a real iPhone's capture): own properties and globals it defines in every page
const CRIOS_OWN = new Set(['navigator.credentials'])
const CRIOS_GLOBALS = /^(__gCrWeb|gcrweb|_injected_[a-z_]+)$/
// globals automation drivers leave (BotD, sannysoft); Selenium's ChromeDriver also names its cache key cdc_<random>_Array
const DRIVER_GLOBALS = /^(\$?cdc_|\$wdc_|__webdriver|__selenium|__fxdriver|__driver_|_Selenium_IDE_Recorder|callSelenium|_selenium|__nightmare|callPhantom|_phantom$|phantom$|domAutomation|__playwright|__pwInitScripts|__puppeteer)|^[a-z]{3}_.*_(Array|Promise|Symbol)$/
// features each engine version has (the claimed version must have them): [global, Chromium major, Safari version]
const SINCE: [string, number, number][] = [['ViewTransition', 113, 18.2], ['Iterator', 124, 26], ['Float16Array', 137, 26], ['CloseWatcher', 122, 0]]
// the languages of Google Chrome's network voices (Google Deutsch, Google français …), on every desktop OS
const GOOGLE_VOICES = new Set(['de', 'en', 'es', 'fr', 'hi', 'id', 'it', 'ja', 'ko', 'nl', 'pl', 'pt', 'ru', 'zh'])
// classic Microsoft Office families (FingerprintJS reads them): Office installs them together
const OFFICE = ['Agency FB', 'Book Antiqua', 'Bookman Old Style', 'Century', 'Century Gothic', 'Garamond', 'Haettenschweiler',
  'Lucida Bright', 'Lucida Handwriting', 'Lucida Sans', 'Monotype Corsiva', 'MS Outlook', 'MS Reference Specialty']
// system colors' defaults: Highlight in a light scheme
const HIGHLIGHT: [Os, string][] = [['windows', '0078d4ff'], ['macos', '80bcfe99'], ['android', '33b5e566']]
const WEBGPU_VENDOR: Record<string, RegExp> = { apple: /Apple/, intel: /Intel/i, nvidia: /NVIDIA|GeForce/i, amd: /AMD|ATI|Radeon/i,
  arm: /Mali|ARM/, qualcomm: /Adreno|Qualcomm/i, samsung: /Xclipse|Samsung/i, imagination: /PowerVR|Imagination/i, google: /SwiftShader|Google/i }

export function moreSignals(c: Ctx): Signal[] {
  const out: Signal[] = []
  const add = (id: string, group: Group, [status, value]: [Status, string], title: string, help: string) =>
    out.push({ id, group, status, title, value, help })
  const { v, ua, os, chromium, webkit, x } = c
  const apis = asRec(v('capabilities.apis')) ?? {}
  const perm = asRec(v('capabilities.permissions'))
  const ne = asRec(v('browser.navigator_extras'))
  const hi = asRec(v('browser.headless_inputs'))
  const p = x.probes ?? null
  const major = Number(/(?:Chrome|Edg|CriOS)\/(\d+)/.exec(ua)?.[1] ?? 0)
  const desktop = !c.mobileUa && os !== 'ios' && os !== 'android'
  const secure = apis.service_workers === true // [SecureContext] in every engine

  // ---- engine ------------------------------------------------------------------------------------------------
  const errs = asRec(asRec(v('cpu.js_engine'))?.errors)
  const msg = String(errs?.null_property ?? '')
  const js = /Cannot read properties/.test(msg) ? 'V8' : /is not an object/.test(msg) ? 'JavaScriptCore' : ''
  const want = webkit ? 'JavaScriptCore' : chromium ? 'V8' : ''
  const has = (keys: string[]) => keys.filter((k) => apis[k] === true)
  const idle = perm?.['idle-detection']
  add('ua_engine', 'consistency', judge([
    js && want && js !== want && ['fail', `${js} JavaScript under a ${webkit ? 'WebKit' : 'Chromium'} user agent`],
    webkit && has(['device_memory', 'battery', 'user_agent_data']).length > 0 && ['fail', `Chromium-only APIs: ${has(['device_memory', 'battery', 'user_agent_data']).join(', ')}`],
    webkit && apis.gesture_event === false && ['fail', 'no GestureEvent (every Safari has it)'],
    webkit && typeof idle === 'string' && !['TypeError', 'error'].includes(idle) && ['fail', 'idle-detection is a known permission (Safari rejects the name)'],
    webkit && p?.webp === true && ['fail', 'canvas exports WebP (Safari writes PNG)'],
    webkit && /iPhone|iPod/.test(ua) && apis.media_source === true && ['warn', 'MediaSource on an iPhone (it has ManagedMediaSource only)'],
    chromium && has(['gesture_event', 'apple_pay', 'web_page_namespace']).length > 0 && ['fail', `WebKit-only APIs: ${has(['gesture_event', 'apple_pay', 'web_page_namespace']).join(', ')}`],
    chromium && secure && apis.device_memory === false && ['fail', 'no navigator.deviceMemory (every Chromium has it on secure pages)'],
  ], js ? `${js}, the API set of ${webkit ? 'WebKit' : chromium ? 'Chromium' : 'this engine'}` : 'no engine answers'),
  'The JavaScript engine and the API set match the user agent\'s engine',
  'Chromium runs V8 and exposes navigator.deviceMemory, getBattery and userAgentData; Safari (every browser on iOS) runs JavaScriptCore, has GestureEvent, rejects the idle-detection permission name and exports canvas WebP as PNG. Their error messages differ too ("Cannot read properties of null" against "null is not an object"). A user agent of the other engine is a changed user agent: CreepJS, BotD and Device Lab compare them.')

  // ---- user agent strings and Client Hints --------------------------------------------------------------------
  const vendor = typeof v('platform.vendor') === 'string' ? String(v('platform.vendor')) : ''
  const appVersion = typeof ne?.app_version === 'string' ? ne.app_version : ''
  const firefoxPlatform = /Gecko\/\d+ Firefox\//.test(ua)
    ? /^Mozilla\/5\.0 \((X11(?:; Ubuntu)?|Windows|Macintosh|Android [\d.]+)\b/.exec(ua)?.[1] : undefined
  // a distribution's token in the user agent (Ubuntu's) may or may not reach appVersion: either is Firefox's
  const expectedVersions = firefoxPlatform ? [`5.0 (${firefoxPlatform})`, `5.0 (${firefoxPlatform.split(';')[0]})`] : [ua.slice(8)]
  const productSub = typeof v('browser.product_sub') === 'string' ? String(v('browser.product_sub')) : ''
  const fvl = Array.isArray(c.he.fullVersionList) ? (c.he.fullVersionList as Rec[]) : []
  // the engine's version (Chromium's; the user agent's Chrome/ major) and every real brand's: uaFullVersion is the
  // browser's own brand (Edge 158.0.4370.45 beside Chromium 158.0.8127.89 in real Edge), not always Chromium's
  const fullV = (fvl.find((b) => /^(Chromium|Google Chrome)$/.test(String(b.brand))) ?? fvl.find((b) => /Chrom|Edge|Opera|Brave/.test(String(b.brand))))?.version
  const full = typeof fullV === 'string' ? fullV : ''
  const brandVersions = fvl.filter((b) => !/Not.?A.?Brand/i.test(String(b.brand))).map((b) => String(b.version))
  const pv = typeof c.he.platformVersion === 'string' ? c.he.platformVersion : ''
  const pm = pv ? Number(pv.split('.')[0]) : NaN
  const chPlat = String(c.uad?.platform ?? '')
  const pvBad = Number.isFinite(pm) && ((chPlat === 'Windows' && (pm === 11 || pm === 12 || pm > 40))
    || (chPlat === 'macOS' && ((pm > 15 && pm < 26) || pm < 10 || pm > 40)) || (chPlat === 'Android' && (pm < 4 || pm > 30)))
  add('ua_strings', 'consistency', judge([
    vendor && chromium && vendor !== 'Google Inc.' && ['fail', `navigator.vendor "${vendor}" (Chromium: "Google Inc.")`],
    vendor && webkit && vendor !== 'Apple Computer, Inc.' && ['fail', `navigator.vendor "${vendor}" (Safari: "Apple Computer, Inc.")`],
    appVersion && ua.startsWith('Mozilla/') && !expectedVersions.includes(appVersion) && ['fail', 'navigator.appVersion disagrees with the user agent'],
    productSub && (chromium || webkit) && productSub !== '20030107' && ['fail', `productSub ${productSub} (Chromium and Safari: 20030107)`],
    full && major && Number(full.split('.')[0]) !== major && ['fail', `full version ${full} under a ${major} user agent`],
    typeof c.he.uaFullVersion === 'string' && c.he.uaFullVersion && brandVersions.length && !brandVersions.includes(c.he.uaFullVersion) && ['fail', `uaFullVersion ${c.he.uaFullVersion}, fullVersionList ${brandVersions.join(', ')}`],
    pvBad && ['warn', `${chPlat} platformVersion ${pv} is no release's`],
  ], [vendor, full, pv && `${chPlat} ${pv}`].filter(Boolean).join(', ') || 'consistent'),
  'navigator strings agree with the user agent',
  'navigator.vendor names the engine ("Google Inc." in Chromium, "Apple Computer, Inc." in Safari). Firefox reports the version and platform in appVersion. Chromium and Safari report the user agent after "Mozilla/" and productSub 20030107. The Client Hints\' full version carries the user agent\'s major, and platformVersion follows each OS\'s numbering (Windows 1–10 for Windows 10, 13 and above for Windows 11; macOS 10–15 and 26 on).')

  const keys = asRec(v('capabilities.global_keys'))?.window
  const safariVer = webkit ? Number(/Version\/(\d+(?:\.\d+)?)/.exec(ua)?.[1] ?? 0) : 0
  if (Array.isArray(keys) && (major || safariVer)) {
    const set = new Set(keys as string[])
    const missing = SINCE.filter(([k, cr, sf]) => (chromium ? major >= cr : webkit && sf > 0 && safariVer >= sf) && !set.has(k)).map(([k]) => k)
    add('ua_version', 'consistency', judge([missing.length > 0 && ['warn', `no ${missing.join(', ')}: an older engine than ${chromium ? `Chrome ${major}` : `Safari ${safariVer}`}`]],
      `${chromium ? `Chrome ${major}` : `Safari ${safariVer}`} features present`),
    'The engine is as new as the user agent says',
    'Each browser version ships new JavaScript and DOM features (Float16Array in Chrome 135, Iterator helpers in 122). An engine without the features its claimed version has is older than the user agent: CreepJS and Pixelscan estimate the version from features.')
  }

  // ---- CPU, memory and architecture -----------------------------------------------------------------------------
  const nan = v('cpu.nan_sign')
  const arch = typeof c.he.architecture === 'string' ? c.he.architecture : ''
  add('cpu_arch', 'consistency', judge([
    arch === 'arm' && nan === 255 && ['warn', 'an x86 CPU\'s NaN under ARM Client Hints'],
    os === 'ios' && nan === 255 && ['warn', 'an x86 CPU\'s NaN on an iPhone'],
    /Apple M\d/.test(c.renderer) && arch === 'x86' && ['warn', 'an Apple Silicon GPU with x86 Client Hints (an Intel build under Rosetta)'],
  ], `${arch || 'no hints'}, NaN sign byte ${String(nan ?? '?')}`),
  'CPU architecture agrees with the GPU and Client Hints',
  'Infinity − Infinity stored in a Float32Array has the sign bit set on x86 (FingerprintJS reads 255) and clear on ARM (127). Apple Silicon Macs, iPhones and phones are ARM. An x86 value under an ARM identity shows the machine that really runs the browser.')

  const mem = v('cpu.device_memory_gb')
  const hc = v('cpu.logical_processors')
  if (mem !== undefined || hc !== undefined) {
    add('device_memory', 'consistency', judge([
      typeof mem === 'number' && ![0.25, 0.5, 1, 2, 4, 8, 16, 32].includes(mem) && ['fail', `deviceMemory ${mem} is not a value browsers report`],
      typeof hc === 'number' && (!Number.isInteger(hc) || hc < 1 || hc > 256) && ['fail', `hardwareConcurrency ${hc}`],
    ], `${String(hc ?? '?')} threads, ${String(mem ?? '?')} GB`),
    'Memory and thread count are values browsers report',
    'navigator.deviceMemory is rounded to one of 0.25, 0.5, 1, 2, 4, 8, 16 or 32; hardwareConcurrency is a positive whole number. Anything else was typed in (CreepJS "trash").')
  }

  // ---- input and the system's look ------------------------------------------------------------------------------
  const pointer = v('browser.pointer')
  add('inputs', 'consistency', judge([
    desktop && pointer === 'none' && ['warn', 'no pointing device on a desktop (a server console)'],
    c.mobileUa && pointer === 'fine' && ['warn', 'a fine pointer on a phone'],
  ], `pointer ${String(pointer ?? '?')}, ${c.touch} touch points`),
  'Pointer and touch fit the form factor',
  'A desktop has a mouse or touchpad (pointer: fine); a phone a finger (coarse). A desktop browser without any pointer runs on a server console or in a container (iphey noticed it).')

  const sk = asRec(v('fonts.system_keywords'))
  const fam = (k: string) => String(asRec(sk?.[k])?.family ?? '')
  const sc = asRec(asRec(v('capabilities.system_colors'))?.light)
  const hl = String(sc?.highlight ?? '')
  const link = String(sc?.linktext ?? '')
  const foreignHl = HIGHLIGHT.find(([o, color]) => color === hl && !(o === 'macos' ? APPLE.has(os) : o === os))
  if (sk || sc) {
    add('system_look', 'consistency', judge([
      sk && chromium && os === 'windows' && fam('menu') !== 'Segoe UI' && ['warn', `font: menu is ${fam('menu') || '?'} (Chrome on Windows: Segoe UI)`],
      sk && os !== 'windows' && Object.keys(sk).some((k) => fam(k) === 'Segoe UI') && ['warn', 'Windows\' system font in the CSS system font keywords'],
      sk && webkit && os === 'macos' && fam('menu') !== '-apple-menu' && ['warn', `font: menu is ${fam('menu') || '?'} (Safari: -apple-menu)`],
      foreignHl && ['warn', `Highlight is ${foreignHl[0]}'s default color`],
      chromium && os === 'windows' && link === '0000eeff' && ['warn', 'LinkText #0000ee (Chrome on Windows takes the system\'s #0066cc)'],
      os !== 'windows' && link === '0066ccff' && ['warn', 'LinkText is Windows\' #0066cc'],
    ], `font: menu ${fam('menu') || '?'}, Highlight #${hl || '?'}`),
    'System fonts and colors fit the OS',
    'CSS system keywords (font: menu, status-bar) and system colors (Highlight, LinkText) come from the OS: Segoe UI and #0066cc links on Windows, -apple-menu in Safari, #80bcfe highlight on a Mac. A browser that renders another OS\'s defaults runs there; CreepJS reads them as a platform hint.')
  }

  // ---- GPU ------------------------------------------------------------------------------------------------------
  const lang = String(asRec(v('gpu.webgl.translated_shader'))?.language ?? '')
  const gOs = c.renderer ? gpuOs(c.renderer) : 'unknown'
  if (lang && lang !== 'none' && lang !== 'unknown' && gOs !== 'software') {
    add('gpu_backend', 'consistency', judge([
      lang === 'hlsl' && os !== 'windows' && ['fail', 'Direct3D shaders (HLSL) off Windows'],
      lang === 'msl' && !APPLE.has(os) && ['fail', 'Metal shaders (MSL) off Apple devices'],
      os === 'windows' && lang !== 'hlsl' && ['warn', `${lang.toUpperCase()} shaders on Windows (Chrome uses Direct3D)`],
      APPLE.has(os) && lang !== 'msl' && ['warn', `${lang.toUpperCase()} shaders on an Apple device (Metal)`],
    ], lang.toUpperCase()),
    'Shader backend fits the OS',
    'WEBGL_debug_shaders shows the code the browser hands the graphics driver: HLSL for Direct3D on Windows, Metal Shading Language on Macs and iPhones, SPIR-V or GLSL on Android and Linux. Another backend than the claimed OS\'s is another machine, whatever the renderer string says.')
  }
  const l1 = asRec(v('gpu.webgl.limits')) ?? {}
  const l2 = asRec(v('gpu.webgl2.limits')) ?? {}
  const maxSamples = Number(l2.MAX_SAMPLES ?? 0)
  const samples = asRec(v('gpu.webgl2.samples'))
  const top = Math.max(0, ...Object.values(samples ?? {}).flatMap((a) => (Array.isArray(a) ? a.map(Number) : [])))
  const mp = asRec(v('gpu.webgl.precision'))?.['FRAGMENT_SHADER.MEDIUM_FLOAT']
  const ext = Array.isArray(v('gpu.webgl.extensions')) ? (v('gpu.webgl.extensions') as string[]) : null
  const notPow2 = ['MAX_TEXTURE_SIZE', 'MAX_CUBE_MAP_TEXTURE_SIZE', 'MAX_RENDERBUFFER_SIZE'].filter((k) => {
    const n = Number(l1[k] ?? 0)
    return n > 0 && (n & (n - 1)) !== 0
  })
  const noDebug = c.status('gpu.webgl.unmasked_renderer') === 'unavailable' && v('gpu.webgl.available') === true
  const adapter = asRec(v('gpu.webgpu.adapter'))
  const wv = String(adapter?.vendor ?? '')
  if (c.renderer || samples) {
    add('gpu_caps', 'consistency', judge([
      maxSamples > 0 && top > maxSamples && (os === 'android' && !/^ANGLE \(/.test(c.renderer)
        ? ['info', `a format with ${top} samples above MAX_SAMPLES ${maxSamples} (a native GLES driver answers so)`]
        : ['fail', `a format with ${top} samples above MAX_SAMPLES ${maxSamples}`]),
      notPow2.length > 0 && ['fail', `${notPow2.join(', ')} not a power of two`],
      gOs === 'android' && Array.isArray(mp) && mp[2] === 23 && ['warn', 'fp32 mediump on a phone GPU (they compute it in 16 bits)'],
      (/Apple M\d/.test(c.renderer) || (os === 'ios' && /Apple GPU/.test(c.renderer))) && ext && !ext.some((e) => /astc/i.test(e)) && ['warn', 'an Apple GPU without ASTC textures'],
      chromium && !c.brave && noDebug && ['warn', 'no WEBGL_debug_renderer_info (every Chrome has it)'],
      wv && WEBGPU_VENDOR[wv] && c.renderer && !WEBGPU_VENDOR[wv]!.test(c.renderer) && ['warn', `WebGPU adapter "${wv}" beside WebGL "${c.renderer}"`],
    ], `MAX_SAMPLES ${maxSamples || '?'}, ${ext?.length ?? '?'} extensions`),
    'GPU limits and extensions fit the GPU',
    'A GPU\'s limits agree with each other and with its kind: no format offers more samples than MAX_SAMPLES, texture limits are powers of two, Apple GPUs have ASTC textures, phone GPUs compute mediump in 16 bits, WebGPU names the same vendor as WebGL. Limits from two sources (a spoofed name over another GPU) contradict.')
  }
  const w = p?.webgl
  if (w) {
    add('webgl_probe', 'tampering', judge([
      w.early !== null && ['fail', `the renderer was answered before getExtension: "${w.early}"`],
      w.over_limit_error === 0 && ['fail', 'a texture above MAX_TEXTURE_SIZE was accepted'],
      w.listed_null.length > 0 && ['fail', `listed but unavailable: ${w.listed_null.slice(0, 4).join(', ')}`],
      !w.same_object && ['fail', 'getExtension returns a new object each time'],
      chromium && w.rate !== null && w.rate > 100 && ['warn', `${w.rate} renderer reads per ms (Chrome asks the GPU process: about 8)`],
      !w.caveat && gOs !== 'software' && ['warn', 'WebGL is software though the renderer names a GPU (failIfMajorPerformanceCaveat)'],
    ], `native answers${w.rate !== null ? `, ${w.rate} reads/ms` : ''}`),
    'WebGL answers as a native engine',
    'A real engine answers UNMASKED_RENDERER only after WEBGL_debug_renderer_info is requested, refuses textures above its limit, lists only extensions it gives, and fetches the renderer from its GPU process (BrowserScan counts the reads: "WebGL exception"). Answers patched in JavaScript, or limits only reported, break one of these.')
  }

  // ---- noise ----------------------------------------------------------------------------------------------------
  if (p?.readback) {
    const r = p.readback
    add('webgl_readback', 'noise', judge([
      r.flat_changed > 0 && ['warn', `${r.flat_changed} pixels of a flat clear changed`],
      r.png_vs_read > 0 && ['warn', `PNG export differs from readPixels in ${r.png_vs_read} pixels`],
      r.draw_vs_read > 0 && ['warn', `drawImage differs from readPixels in ${r.draw_vs_read} pixels`],
    ], 'readPixels, PNG and drawImage agree'),
    'WebGL reads back the same way on every path',
    'A WebGL drawing read with readPixels, through its PNG export and copied into a 2D canvas gives the same pixels in every browser that does not add noise. Noise on one path only (an antidetect) or on all (Safari\'s protection, Brave) shows here.')
  }
  if (p?.canvas) {
    const k = p.canvas
    add('canvas_paths', 'noise', judge([
      k.subrect_changed > 0 && ['warn', `a sub-rectangle read differs in ${k.subrect_changed} pixels`],
      k.offscreen_changed !== null && k.offscreen_changed > 0 && ['warn', `OffscreenCanvas differs in ${k.offscreen_changed} pixels`],
      k.cleared_nonzero > 0 && ['warn', 'a cleared canvas does not read as zeros'],
      k.shift_changed > 0 && ['warn', `pixel-aligned rectangles moved 64 px differ in ${k.shift_changed} pixels`],
    ], 'every read path agrees'),
    'Canvas reads agree between paths',
    'The same drawing on an element and an OffscreenCanvas, a sub-rectangle against the whole, a cleared canvas, and pixel-aligned rectangles 64 px apart read the same in every browser without noise. Noise keyed to the read or to the pixel\'s position (CreepJS "pixel data modified") changes one of them. Curves are left out of the shift: their anti-aliased edges change with the position in every engine.')
  }
  const bi = asRec(v('audio.buffer_integrity'))
  if (bi || p?.audio_replay !== undefined) {
    add('audio_paths', 'noise', judge([
      bi?.channel_data_is_copy === false && ['fail', 'getChannelData differs from copyFromChannel'],
      bi?.written_read_back === false && ['fail', 'samples written with copyToChannel read back changed'],
      typeof p?.audio_replay === 'number' && p.audio_replay > 0 && ['warn', `a buffer played back changed in ${p.audio_replay} of 256 samples`],
    ], 'buffers read back exactly'),
    'Audio buffers read back exactly',
    'An AudioBuffer returns what was written into it, getChannelData and copyFromChannel return the same samples, and a buffer played through an offline context comes out unchanged. CreepJS calls a hooked buffer "sample noise"; Safari\'s protection changes rendered audio by design.')
  }
  if (p?.geometry) {
    const gm = p.geometry
    // Chromium lays out in device pixels (zoom-for-DSF: DPR times page or accessibility zoom) and truncates to 1/64 of
    // one, so at DPR 2.55 (a real Pixel) a 10.5 px box reads 10.4963. Off-grid means off both grids; float32 slack.
    const dpr = Number(c.v('display.device_pixel_ratio'))
    const off = (z: number) => gm.rect.some((n) => Math.abs(n * z * 64 - Math.round(n * z * 64)) > Math.abs(n * z * 64) * 2.4e-7 + 1e-6)
    const grid = off(1) && (!(dpr > 0) || off(dpr))
    add('text_geometry', 'noise', judge([
      gm.rect_apis_differ.length > 0 && ['fail', `${gm.rect_apis_differ.join(' and ')} disagree with getBoundingClientRect`],
      grid && ['warn', `the box ${gm.rect.map((n) => +n.toFixed(4)).join(', ')} is off the 1/64 px layout grid`],
      gm.empty_metrics.length > 0 && ['warn', `measureText('') has non-zero ${gm.empty_metrics.join(', ')}`],
      gm.canvas_vs_dom !== null && gm.canvas_vs_dom > 1 && (typeof gm.text_scale === 'number'
        ? ['info', `DOM text is ${gm.text_scale.toFixed(3)}× canvas text for two texts alike: a text-size setting (iOS Dynamic Type, Android font scale)`]
        : ['warn', `canvas and DOM widths of one text differ by ${gm.canvas_vs_dom.toFixed(2)} px`]),
    ], 'rects and text metrics agree'),
    'Element and text geometry is exact',
    'Layout positions boxes on a 1/64 px grid, and getBoundingClientRect, getClientRects and IntersectionObserver report the same box. Chromium\'s grid is 1/64 of a device pixel (a fractional device pixel ratio or zoom puts CSS values off the CSS grid, as on a real Pixel at 2.55), so a box counts as off the grid only when it is off both. Noise added to rects (CreepJS DOMRect lies) or text metrics lands off the grid or on one API only; that part only warns.')
  }

  // ---- tampering: getter cost and the stack API ---------------------------------------------------------------
  if (p?.cost) {
    const k = p.cost
    add('getter_cost', 'tampering', judge([
      // real Chrome 2.1-4.3, real Edge 3.2-12 (its user-agent override list): a hooked getter costs more
      k.ratio !== null && k.ratio > 25 && ['warn', `navigator.userAgent costs ${k.ratio}× navigator.onLine`],
      k.prepare_stack_trace && ['warn', 'Error.prepareStackTrace is set'],
      js === 'V8' && k.stack_trace_limit !== null && k.stack_trace_limit !== 10 && ['warn', `Error.stackTraceLimit ${k.stack_trace_limit} (V8's default is 10)`],
    ], k.ratio !== null ? `userAgent ${k.ratio}× onLine` : 'measured'),
    'Native getters cost what native getters cost',
    'Reading navigator.userAgent costs about as much as navigator.onLine (1–3×). A getter replaced by a stub that looks the value up on every call costs 3–100× more, without any reference (an antidetect measured 44–113×). Stack-hiding code also sets Error.prepareStackTrace or changes the stack limit.')
  }

  // ---- Widevine's first message (DRM-1) --------------------------------------------------------------------------
  if (p?.widevine && p.widevine.type !== null) {
    const w = p.widevine
    const vendor = ((c.uad?.brands as Rec[] | undefined) ?? []).map((b) => String(b.brand)).find((b) => b === 'Google Chrome' || b === 'Microsoft Edge')
    const plat = w.client.platform_name ?? ''
    const cdmOs: Os = /win/i.test(plat) ? 'windows' : /mac|darwin|os ?x/i.test(plat) ? 'macos' : /android/i.test(plat) ? 'android' : /linux/i.test(plat) ? 'linux' : /cros|chrome ?os/i.test(plat) ? 'chromeos' : 'unknown'
    const arch = w.client.architecture_name ?? ''
    const chArch = String(c.he.architecture ?? '')
    add('widevine', 'consistency', judge([
      cdmOs !== 'unknown' && !sameOs(cdmOs, os) && ['fail', `Widevine's client says ${plat} under a ${os} user agent`],
      arch && chArch && (/arm|aarch/i.test(arch) !== (chArch === 'arm')) && ['fail', `Widevine's client is ${arch}, Client Hints say ${chArch}`],
      w.type === 1 && !!vendor && ['warn', `the licence request carries the client id in clear (no privacy mode): a Chromium build without ${vendor}'s VMP signature`],
    ], w.type === 4 ? 'service certificate requested (privacy mode)' : `licence request${plat ? `: ${plat}, ${arch}` : ''}`),
    'Widevine fits the browser',
    'A page may ask the Widevine CDM for a licence request (no video, no licence server). Google Chrome and Edge on Windows and macOS are VMP-signed and first ask for the service certificate, keeping their client id private; a Chromium build without that signature sends a licence request whose client info (OS, CPU architecture, CDM) anyone can read. iphey marks that "whale". An OS or architecture there unlike the user agent\'s is another machine. Run only for desktop Chromium under a Windows or macOS user agent; nothing is read when protected content is blocked.')
  }

  // ---- speech, media, permissions ------------------------------------------------------------------------------
  const voices = Array.isArray(v('capabilities.speech_voices')) ? (v('capabilities.speech_voices') as Rec[]) : null
  const def = voices?.find((x) => x.default === true)
  if (voices?.length && c.langs[0]) {
    const prim = (s: string) => s.split(/[-_]/)[0]!.toLowerCase()
    const want = prim(c.langs[0])
    const spoken = new Set(voices.map((x) => prim(String(x.lang ?? ''))))
    const google = desktop && Array.isArray(c.uad?.brands) && (c.uad!.brands as Rec[]).some((b) => b.brand === 'Google Chrome')
    add('voice_language', 'consistency', judge([
      (spoken.size >= 5 || (google && GOOGLE_VOICES.has(want))) && !spoken.has(want) && ['warn', `no ${c.langs[0]} voice among ${[...spoken].slice(0, 6).join(', ')}`],
      def && typeof def.lang === 'string' && prim(def.lang) !== want && ['info', `default voice ${String(def.name)} (${def.lang}), language ${c.langs[0]}`],
    ], def ? `${String(def.name)} (${String(def.lang)})` : `${voices.length} voices`),
    'Voices speak the browser\'s language',
    'The default speech voice follows the OS\'s language, and a voice list of many languages (Safari\'s; Google Chrome on a desktop adds Google\'s network voices in 14 languages) has one for the language the browser asks pages in. CreepJS paints Time zone and Intl red when the default voice differs from the locale, but an OS in another language than the browser is common, so that is information; a many-language list without the browser\'s language at all (English voices only beside German) warns.')
  }
  const vc = asRec(v('capabilities.video_codecs'))
  const av1 = asRec(asRec(v('capabilities.media_decoding'))?.['video/mp4; codecs="av01.0.05M.08"'])
  const mGen = Number(/Apple M(\d)/.exec(c.renderer)?.[1] ?? 0)
  if (vc || av1) {
    add('codecs', 'consistency', judge([
      chromium && ['windows', 'macos', 'android'].includes(os) && vc?.['video/mp4; codecs="avc1.42E01E"'] === false && ['warn', 'no H.264 (a Chromium build without the proprietary codecs Chrome has)'],
      mGen >= 3 && av1?.power_efficient === false && ['warn', `no hardware AV1 on an Apple M${mGen} (M3 and later decode it)`],
      mGen > 0 && mGen <= 2 && av1?.power_efficient === true && ['warn', `hardware AV1 on an Apple M${mGen} (it has none)`],
    ], av1 ? `AV1 ${av1.power_efficient ? 'hardware' : 'software'}` : 'codecs answered'),
    'Codecs fit the browser and GPU',
    'Chrome on Windows, macOS and Android plays H.264; Chromium builds without proprietary codecs do not. MediaCapabilities says whether a codec decodes in hardware (powerEfficient): Apple M3 and later decode AV1 in hardware, M1 and M2 do not.')
  }
  const eme = asRec(v('capabilities.eme'))
  if (eme && (chromium || webkit)) {
    add('eme', 'consistency', judge([
      webkit && os === 'macos' && eme['com.apple.fps'] === null && ['warn', 'no FairPlay (Safari on a Mac has it)'],
      chromium && !c.brave && eme['com.widevine.alpha'] === null && ['info', 'no Widevine: a Chromium build, or protected content blocked in the settings'],
    ], Object.keys(eme).filter((k) => eme[k] !== null).join(', ') || 'none'),
    'Content protection fits the browser',
    'Safari on a Mac offers FairPlay (com.apple.fps); Google Chrome offers Widevine unless the person blocked protected content. iphey shows "whale" for unsigned Chromium builds under Chrome\'s name; this page makes no licence request here.')
  }
  const devs = Array.isArray(v('capabilities.media_devices')) ? (v('capabilities.media_devices') as Rec[]) : null
  if (devs?.length) {
    const order = ['audioinput', 'videoinput', 'audiooutput']
    const kinds = devs.map((d) => order.indexOf(String(d.kind)))
    const sorted = kinds.every((k, i) => i === 0 || k >= kinds[i - 1]!)
    add('device_order', 'consistency', sorted ? ['pass', devs.map((d) => String(d.kind)).join(', ')] : ['warn', `${devs.map((d) => String(d.kind)).join(', ')}: not grouped as browsers list them`],
    'Media devices are listed in the browser\'s order',
    'enumerateDevices lists microphones, then cameras, then speakers. A list in another order was written by a script or an antidetect.')
  }
  if (perm) {
    const states = Object.values(perm).filter((s) => s === 'granted' || s === 'denied' || s === 'prompt')
    add('permissions', 'consistency', judge([
      states.length >= 5 && states.every((s) => s === 'denied') && ['warn', 'every permission denied (an automation tool that granted some denies the rest)'],
      perm['idle-detection'] === 'denied' && ['info', 'idle-detection denied: iphey shows "leopard" for it, and real GrapheneOS Pixels answer so'],
    ], `${states.length} states`),
    'Permission states are plausible',
    'A fresh browser answers "prompt" for most permissions. All denied is what DevTools-driven automation leaves. Some phones deny idle-detection themselves (GrapheneOS), which iphey marks "leopard": that is the device\'s own answer.')
  }

  // ---- languages in workers, like-headless, plugins --------------------------------------------------------------
  const ded = asRec(asRec(v('browser.worker_scopes'))?.dedicated)
  const wLang = Array.isArray(ded?.languages) ? String((ded!.languages as Json[])[0] ?? '') : ''
  const wLoc = typeof ded?.locale === 'string' ? ded.locale : ''
  if (wLang && wLoc) {
    add('worker_language', 'consistency', wLang === wLoc ? ['pass', wLang] : ['info', `worker language ${wLang}, Intl ${wLoc}`],
    'A worker\'s language equals its Intl locale',
    'CreepJS paints "Worker language" red when a worker\'s navigator.language differs from its Intl locale. Real Chrome does that whenever the UI language is not first in the language list (ru-RU listed, Intl "ru"), so it is information only.')
  }
  if (hi) {
    const ch = chromium
    const flags: [string, boolean][] = [
      ['no window.chrome', ch && hi.chrome_in_window === false],
      ['permissions bug', hi.notification_permission === 'denied' && hi.permissions_notifications === 'prompt'],
      ['no plugins', hi.plugins_length === 0], ['no mime types', hi.mime_types_length === 0],
      ['notifications denied', hi.notification_permission === 'denied'],
      ['ActiveText red', hi.active_text === 'rgb(255, 0, 0)'],
      ['light scheme', v('browser.color_scheme') === 'light'],
      ['blank Client Hints platform', ch && c.uad !== null && !c.uad.platform],
      ['no PDF viewer', ne?.pdf_viewer_enabled === false],
      ['no taskbar', hi.screen_is_available_area === true], ['viewport = screen', hi.inner_is_screen === true],
      ['SwiftShader', /SwiftShader/i.test(c.renderer)], ['no Web Share', hi.share === false],
      ['no Content Index', ch && hi.content_index === false], ['no Contacts Manager', ch && hi.contacts_manager === false],
      ['no downlinkMax', ch && hi.downlink_max === null],
    ]
    const on = flags.filter(([, b]) => b).map(([n]) => n)
    add('like_headless', 'automation', on.length ? ['info', `${on.length} of 16: ${on.join(', ')}`] : ['pass', 'none'],
    'Like-headless hints (CreepJS)',
    'CreepJS counts 16 environment hints that headless browsers often show, as "like headless" percent. Real devices score 13–38 % (a Mac\'s Chrome 31 % with a light theme), so this never decides alone.')
  }
  if (ne && typeof ne.pdf_viewer_enabled === 'boolean' && Array.isArray(ne.plugins) && (chromium || webkit)) {
    const n = ne.plugins.length
    const m = Array.isArray(ne.mime_types) ? ne.mime_types.length : -1
    const ok = ne.pdf_viewer_enabled ? n === 5 && m === 2 : n === 0 && m <= 0
    add('plugins', 'automation', ok ? ['pass', `PDF viewer ${ne.pdf_viewer_enabled ? 'on' : 'off'}, ${n} plugins`]
      : ['fail', `pdfViewerEnabled ${ne.pdf_viewer_enabled} with ${n} plugins and ${m} mime types`],
    'Plugins fit the PDF viewer',
    'Chromium and Safari list exactly five PDF plugins and two mime types when their PDF viewer is on, and none when it is off. Other numbers were written by a script (sannysoft, CreepJS "pdfIsDisabled").')
  }

  const fams = Array.isArray(v('fonts.families')) ? (v('fonts.families') as string[]) : null
  if (fams && (os === 'windows' || os === 'android' || os === 'ios' || os === 'linux')) {
    const office = OFFICE.filter((f) => fams.includes(f))
    add('office_fonts', 'consistency', judge([
      os !== 'windows' && office.length > 0 && ['warn', `Windows Office fonts on ${os}: ${office.slice(0, 4).join(', ')}`],
      os === 'windows' && office.length > 0 && office.length < 6 && ['warn', `${office.length} of ${OFFICE.length} classic Office families (${office.join(', ')}): Office installs them together`],
      os === 'windows' && office.length === 0 && ['info', 'no Office fonts (a PC without Office; FingerprintJS may count that against it)'],
    ], `${office.length} of ${OFFICE.length} classic Office families`),
    'Office fonts are all there or none',
    'Microsoft Office installs its classic families together (Century Gothic, Agency FB, Lucida Sans, MS Outlook, Monotype Corsiva …); Windows alone has none of them. A few of them without the rest are fonts picked by hand, and they do not exist on phones or Linux. FingerprintJS reads them; many real PCs have no Office, so none is information.')
  }
  const quota = v('browser.storage_quota_mb')
  if (typeof quota === 'number' && chromium) {
    add('storage_quota', 'consistency', quota < 1024 ? ['warn', `${quota} MB (a private window or a profile in memory)`] : ['pass', `${quota} MB`],
    'Storage quota is a normal profile\'s',
    'Chrome gives a site a share of the disk (gigabytes). A quota of a few hundred megabytes is an Incognito window or a profile kept in memory: Pixelscan writes "Incognito Window", BrowserScan deducts 10 %.')
  }

  // ---- WebRTC without a STUN server ------------------------------------------------------------------------------
  const ice = asRec(v('capabilities.webrtc_ice'))
  if (ice || apis.webrtc === false) {
    const types = Array.isArray(ice?.types) ? (ice!.types as string[]) : []
    const hosts = Array.isArray(ice?.host) ? (ice!.host as string[]) : []
    const protos = Array.isArray(ice?.protocols) ? (ice!.protocols as string[]) : []
    const rawIp = hosts.some((h) => h === 'ipv4' || h === 'ipv6')
    // a page allowed the camera or microphone (now, or kept from an earlier visit: device labels show it)
    const allowed = perm?.camera === 'granted' || perm?.microphone === 'granted'
      || (Array.isArray(v('capabilities.media_devices')) && (v('capabilities.media_devices') as Rec[]).some((d) => d.label))
    add('webrtc_ice', 'network', judge([
      types.includes('srflx') && ['fail', 'server-reflexive candidates without a STUN server'],
      webkit && protos.includes('tcp') && ['warn', 'TCP host candidates (Safari gathers UDP only)'],
      chromium && apis.webrtc === false && ['warn', 'no RTCPeerConnection (every Chrome has it)'],
      rawIp && (allowed ? ['info', 'a raw local IP: the page may use the camera or microphone, and then Chrome and Safari show local addresses']
        : os === 'android' ? ['info', 'a raw local IPv4 (Chrome on Android phones shows them without any permission)']
        : (chromium || webkit) && ['warn', 'a raw local IP where Chrome and Safari show an mDNS name (no camera or microphone permission)']),
    ], types.length ? `${types.join(', ')} (${hosts.join(', ')})` : 'no candidates'),
    'WebRTC candidates are the browser\'s own',
    'With no STUN server a browser gathers host candidates only, named by an mDNS .local name in Chrome and Safari on desktops and iPhones. A server-reflexive candidate then is invented (an antidetect gave two on port 1234). Once the page may use the camera or microphone, Chrome and Safari show the real local addresses instead, and Chrome on Android phones shows them anyway; a raw address without either is an extension, a policy or an invented candidate (an antidetect put the exit\'s public IP there).')
  }

  // ---- Apple devices: what real iPhones and Macs answer ------------------------------------------------------------
  const iphone = /iPhone/.test(ua)
  const crios = /CriOS\//.test(ua)
  const safariUa = webkit && /Version\/\d+/.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS|GSA\//.test(ua)
  const macSafari = safariUa && os === 'macos'
  const release = appleRelease(ua)
  const iosVer = /iPhone OS (\d+)_(\d+)(_\d+)?/.exec(ua)
  if (iphone && iosVer && (safariUa || crios)) {
    const [, osMajor, osMinor, patch] = iosVer
    add('ios_ua', 'consistency', judge([
      safariUa && release >= 26 && osMajor !== '18' && ['fail', `Safari ${release} with iPhone OS ${osMajor}_${osMinor}: Safari from 26 writes a frozen 18_x`],
      safariUa && release > 0 && release < 26 && Number(osMajor) !== release && ['warn', `Safari ${release} on iPhone OS ${osMajor}`],
      crios && osMajor === '18' && Number(osMinor) >= 6 && !patch && ['warn', `Chrome on iOS with Safari's frozen iPhone OS 18_${osMinor} (it writes the real version, as 27_2_1; or an iPhone still on iOS 18.${osMinor}.0)`],
    ], `iPhone OS ${iosVer[0].slice(10)}${safariUa ? `, Safari ${release}` : ''}`),
    'iOS version in the user agent fits the browser',
    'Safari from iOS 26 keeps "iPhone OS 18_x" in its user agent (a real iPhone on iOS 27.2: 18_7 with Version/27.2) and names its own version after Version/; Chrome on iOS writes the real iOS version (27_2_1). A Safari user agent with a recent iOS version, or Chrome on iOS with Safari\'s frozen one, was written by hand.')
  }
  const mime = asRec(asRec(v('capabilities.mixvisit_mime'))?.answers)
  if (mime && webkit && (iphone || macSafari) && release >= 26) {
    const play = (t: string) => typeof asRec(mime[t])?.audioSupport === 'string' && asRec(mime[t])!.audioSupport !== ''
    const ms = (t: string) => asRec(mime[t])?.mediaSourceSupport === true
    const refused = APPLE_PLAYS.filter((t) => t in mime && !play(t))
    const played = APPLE_REFUSES.filter((t) => t in mime && play(t))
    const msRefused = macSafari ? MAC_MSE.filter((t) => t in mime && !ms(t)) : []
    add('media_types', 'consistency', judge([
      refused.length > 0 && ['warn', `no answer for ${refused.join(', ')} (Safari plays them)`],
      played.length > 0 && ['warn', `${played.join(', ')} answered (Safari refuses them)`],
      iphone && Object.keys(mime).some(ms) && ['warn', 'MediaSource answers on an iPhone (it has only ManagedMediaSource)'],
      msRefused.length > 0 && ['warn', `MediaSource refuses ${msRefused.join(', ')} (Safari on a Mac takes them)`],
    ], `${Object.keys(mime).length} types as Safari answers`),
    'Media types fit Safari',
    'canPlayType, MediaSource and MediaRecorder answers for MixVisit\'s 58 types (iphey\'s Mime Types) come from the media stack: Safari (AVFoundation) plays 3GPP, QuickTime, AVI, MPEG, AAC+ and HEVC as hvc1 but not hev1, Ogg video or Matroska; an iPhone has no MediaSource, a Mac\'s takes Ogg, QuickTime, 3GPP, MPEG-TS, AAC+ and hev1. Real iPhones and Macs on Safari 27 answer so in every capture; another media stack (GStreamer, Chromium) answers otherwise.')
  }
  const sent = asRec(v('browser.http_headers'))?.headers
  if (Array.isArray(sent) && ((iphone && (safariUa || crios)) || (macSafari && !c.touch))) {
    const names = (sent as Json[]).map((h) => String((h as Json[])[0]).toLowerCase())
    const cc = names.indexOf('cache-control')
    const dest = names.indexOf('sec-fetch-dest')
    if (cc >= 0 && dest >= 0) {
      const ccFirst = iphone && safariUa // Safari on an iPhone; Chrome on iOS and Safari on a Mac put Sec-Fetch-Dest first
      add('header_order', 'network', judge([
        (cc < dest) !== ccFirst && ['warn', `${cc < dest ? 'Cache-Control before Sec-Fetch-Dest' : 'Sec-Fetch-Dest before Cache-Control'}: ${ccFirst ? 'Chrome on iOS\'s or a Mac\'s order under iPhone Safari' : 'iPhone Safari\'s order under ' + (crios ? 'Chrome on iOS' : 'Safari on a Mac')}`],
      ], cc < dest ? 'Cache-Control, then Sec-Fetch-Dest' : 'Sec-Fetch-Dest, then Cache-Control'),
      'Request header order fits the browser',
      'The same fetch() sends its headers in an order fixed by the browser\'s network code: Safari on an iPhone puts Cache-Control before Sec-Fetch-Dest, Chrome on the same iPhone and Safari on a Mac the other way round (every real capture). A proxy that rewrites headers in another browser\'s order shows here.')
    }
  }
  const depth = Number(asRec(v('cpu.js_engine'))?.recursion_depth ?? 0)
  const stackRef = webkit && iphone ? 9271 : macSafari ? 53232 : 0
  if (depth > 0 && stackRef) {
    const r = depth / stackRef
    add('js_stack', 'consistency', judge([
      (r < 0.7 || r > 1.3) && ['warn', `recursion depth ${depth}, a real ${iphone ? 'iPhone' : 'Mac'} reaches ${stackRef}: another thread stack size or engine`],
      r >= 0.7 && r <= 1.3 && Math.abs(r - 1) > 0.01 && ['info', `recursion depth ${depth}, a real ${iphone ? 'iPhone on iOS 27.2' : 'Mac on Safari 27.2'} reaches ${stackRef} (another JavaScriptCore release)`],
    ], `recursion depth ${depth}`),
    'JavaScript stack fits the device',
    'How deep a plain recursion goes before "Maximum call stack size exceeded" follows the main thread\'s stack and the engine\'s frames (iphey\'s Stack Overflow Counter). JavaScriptCore on an iPhone has a 1 MB stack: 9271 in every real capture on iOS 27.2 (Safari and Chrome); Safari on a Mac 53232. A desktop engine under an iPhone user agent goes far deeper. Chrome varies with its compiler (10 000 to 19 000), so it is not compared.')
  }
  const voiceCount = Array.isArray(v('capabilities.speech_voices')) ? (v('capabilities.speech_voices') as Json[]).length : 0
  if (os === 'android' && chromium && voiceCount > 20) {
    add('android_voices', 'consistency', ['info', `${voiceCount} voices (Chrome on real Android phones lists 0 or 1)`],
      'Voices fit an Android phone',
      'Chrome on real Android phones (Pixel, Samsung, Xiaomi, vivo) lists no voice or one (GrapheneOS); antidetect Android profiles list 76 to 92 voices, a desktop\'s or another device\'s list.')
  }
  return out
}
