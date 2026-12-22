import { mq, none, ok, probe } from './catalog'
import type { Probes } from './catalog'
import type { Json } from '../types'

/** Resolve with the next requestAnimationFrame timestamp, or reject when no frame comes (hidden page). */
export function nextFrame(timeoutMs = 2000): Promise<number> {
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error('requestAnimationFrame did not fire (page hidden?)')), timeoutMs)
    requestAnimationFrame((ts) => (clearTimeout(t), resolve(ts)))
  })
}

/** Median requestAnimationFrame interval over `frames` frames, as a rate in Hz. */
async function refreshRate(frames = 40): Promise<number> {
  let prev = await nextFrame()
  const dts: number[] = []
  for (let i = 0; i < frames; i++) {
    const ts = await nextFrame()
    dts.push(ts - prev)
    prev = ts
  }
  dts.sort((a, b) => a - b)
  return Math.round((1000 / dts[dts.length >> 1]!) * 10) / 10
}

interface ScreenDetail {
  label: string; isInternal: boolean; isPrimary: boolean; left: number; top: number; width: number; height: number
  availLeft: number; availTop: number; availWidth: number; availHeight: number; devicePixelRatio: number
  colorDepth: number
}
interface ScreenDetails { currentScreen: ScreenDetail; screens: ScreenDetail[] }

/** getScreenDetails() when the window-management permission is already granted: the capture never asks for it
 * (collector 1.3.0). A refusal is not kept: the person can allow it between two runs. */
const screenDetails = (() => {
  let p: Promise<ScreenDetails | 'denied' | undefined> | null = null
  const read = async (): Promise<ScreenDetails | 'denied' | undefined> => {
    const w = window as unknown as { getScreenDetails?: () => Promise<ScreenDetails> }
    if (!w.getScreenDetails) return undefined
    const st = await navigator.permissions.query({ name: 'window-management' as PermissionName }).catch(() => null)
    if (st?.state === 'granted') return w.getScreenDetails()
    p = null
    return 'denied'
  }
  return () => (p ??= read())
})()
const DENIED = 'needs the window-management permission, granted before the capture'

async function screenDetail(key: 'label' | 'isInternal'): Promise<unknown> {
  const s = await screenDetails()
  if (s === 'denied') return none('unavailable', DENIED)
  return s === undefined ? undefined : s.currentScreen[key]
}

/** Every screen (collector 1.12.0): its place, size, available area, ratio, depth, label and kind, which is current. */
async function screens(): Promise<unknown> {
  const s = await screenDetails()
  if (s === 'denied') return none('unavailable', DENIED)
  if (s === undefined) return undefined
  return s.screens.map((x) => ({
    left: x.left, top: x.top, width: x.width, height: x.height, avail_left: x.availLeft, avail_top: x.availTop,
    avail_width: x.availWidth, avail_height: x.availHeight, device_pixel_ratio: x.devicePixelRatio,
    color_depth: x.colorDepth, label: x.label, internal: x.isInternal, primary: x.isPrimary,
    current: x === s.currentScreen,
  }))
}

/** The heights of 100svh, 100lvh and 100dvh in CSS px (a phone's browser toolbar is their difference). */
function viewportUnits(): Record<string, number> {
  const out: Record<string, number> = {}
  for (const u of ['svh', 'lvh', 'dvh']) {
    const d = document.createElement('div')
    d.style.cssText = `position:absolute;top:0;left:0;width:1px;visibility:hidden;height:100${u}`
    document.body.appendChild(d)
    out[u] = Math.round(d.getBoundingClientRect().height * 100) / 100
    d.remove()
  }
  return out
}

/** The viewport meta's content with `viewport-fit=<fit>` in place of the page's own viewport-fit, if any. */
export function withViewportFit(content: string, fit: 'auto' | 'cover'): string {
  const rest = content.split(',').map((x) => x.trim()).filter((x) => x && !/^viewport-fit\s*=/i.test(x))
  return [...rest, `viewport-fit=${fit}`].join(', ')
}

/** env(safe-area-inset-top/right/bottom/left) in CSS px with viewport-fit=auto and with viewport-fit=cover set on the
 * page's viewport meta for a moment, whatever viewport-fit the page has itself (collector 1.17.2: the public capture
 * page's meta had cover, so its "auto" was cover's); the meta is restored before it returns. */
export async function safeArea(): Promise<unknown> {
  const meta = document.querySelector<HTMLMetaElement>('meta[name=viewport]')
  if (!meta) return none('unavailable', 'the page has no viewport meta')
  const inset = () => {
    const d = document.createElement('div')
    d.style.cssText = 'position:fixed;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)'
    document.body.appendChild(d)
    const s = getComputedStyle(d)
    const v = [s.paddingTop, s.paddingRight, s.paddingBottom, s.paddingLeft].map((x) => Math.round(parseFloat(x) || 0))
    d.remove()
    return v
  }
  const own = meta.content
  const under = async (fit: 'auto' | 'cover') => {
    meta.content = withViewportFit(own, fit)
    await nextFrame()
    await nextFrame()
    return inset()
  }
  try {
    const auto = await under('auto')
    return ok({ auto, cover: await under('cover') }, 'top, right, bottom, left in CSS px')
  } finally {
    meta.content = own
  }
}

/** The largest integer in [0, hi] for which `matches(n)` holds (monotone: true up to some n), or null. */
function search(matches: (n: number) => boolean, hi: number): number | null {
  if (!matches(0)) return null
  let lo = 0
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2)
    if (matches(mid)) lo = mid
    else hi = mid - 1
  }
  return lo
}

const FEATURES: Record<string, string[]> = {
  'display-mode': ['browser', 'standalone', 'minimal-ui', 'fullscreen', 'picture-in-picture'],
  'inverted-colors': ['none', 'inverted'], 'forced-colors': ['none', 'active'],
  'prefers-contrast': ['no-preference', 'more', 'less', 'custom'],
  'prefers-reduced-transparency': ['no-preference', 'reduce'], 'prefers-reduced-data': ['no-preference', 'reduce'],
  'video-dynamic-range': ['standard', 'high'], scripting: ['none', 'initial-only', 'enabled'],
  update: ['none', 'slow', 'fast'], 'overflow-block': ['none', 'scroll', 'paged'], 'overflow-inline': ['none', 'scroll'],
}

/** Media features (the value that matches, null where none does: a feature the browser lacks),
 *  monochrome's bit depth, device-width/height and resolution found by search (compared with screen and
 *  devicePixelRatio), and the visual viewport. */
function mediaFeatures(): Record<string, Json> {
  const out: Record<string, Json> = {}
  for (const [f, values] of Object.entries(FEATURES)) out[f] = values.find((v) => mq(`(${f}: ${v})`)) ?? null
  out.monochrome = search((n) => mq(`(min-monochrome: ${n})`), 64)
  out.device_width = search((n) => mq(`(min-device-width: ${n}px)`), 100000)
  out.device_height = search((n) => mq(`(min-device-height: ${n}px)`), 100000)
  // in thousandths of a dppx: the search's step
  const r = search((n) => mq(`(min-resolution: ${n / 1000}dppx)`), 64000)
  out.resolution_dppx = r === null ? null : r / 1000
  const v = window.visualViewport
  out.visual_viewport = v ? { width: v.width, height: v.height, scale: v.scale, offset_top: v.offsetTop } : null
  return out
}

export function probes(): Probes<'display'> {
  const media = (queries: [string, string][]) => () => {
    for (const [q, v] of queries) if (mq(q)) return v
    return none('unavailable', 'no media query value matched')
  }
  return {
    screen_width: probe('screen.width', () => screen.width),
    screen_height: probe('screen.height', () => screen.height),
    avail_width: probe('screen.availWidth', () => screen.availWidth),
    avail_height: probe('screen.availHeight', () => screen.availHeight),
    avail_left: probe('screen.availLeft', () => (screen as unknown as { availLeft?: number }).availLeft),
    avail_top: probe('screen.availTop', () => (screen as unknown as { availTop?: number }).availTop),
    screen_x: probe('window.screenX', () => screenX),
    screen_y: probe('window.screenY', () => screenY),
    screen_label: probe('getScreenDetails().currentScreen.label', () => screenDetail('label')),
    screen_internal: probe('getScreenDetails().currentScreen.isInternal', () => screenDetail('isInternal')),
    viewport_units: probe('100svh / 100lvh / 100dvh', () =>
      CSS.supports('height', '1svh') ? viewportUnits() : none('unsupported', 'no svh/lvh/dvh units')),
    inner_width: probe('window.innerWidth', () => innerWidth),
    inner_height: probe('window.innerHeight', () => innerHeight),
    outer_width: probe('window.outerWidth', () => outerWidth),
    outer_height: probe('window.outerHeight', () => outerHeight),
    device_pixel_ratio: probe('window.devicePixelRatio', () => devicePixelRatio),
    color_depth: probe('screen.colorDepth', () => screen.colorDepth),
    pixel_depth: probe('screen.pixelDepth', () => screen.pixelDepth),
    orientation: probe('screen.orientation.type', () => screen.orientation?.type),
    refresh_rate_hz: probe(
      'requestAnimationFrame intervals (median of 40)',
      async () => ok(await refreshRate(), 'measured; browsers may cap rAF below the panel rate (power saving)'),
      'measurement',
    ),
    color_gamut: probe('matchMedia(color-gamut)', media([['(color-gamut: rec2020)', 'rec2020'], ['(color-gamut: p3)', 'p3'], ['(color-gamut: srgb)', 'srgb']])),
    dynamic_range: probe('matchMedia(dynamic-range)', media([['(dynamic-range: high)', 'high'], ['(dynamic-range: standard)', 'standard']])),
    extended: probe('screen.isExtended', () => {
      const v = (screen as unknown as { isExtended?: boolean }).isExtended
      if (v !== undefined) return v
      return isSecureContext ? none('unsupported', 'screen.isExtended is not exposed') : none('unavailable', 'needs a secure context')
    }),
    // collector 1.3.0: where the available area sits, the orientation's angle, the safe area
    orientation_angle: probe('screen.orientation.angle', () => screen.orientation?.angle),
    safe_area: probe('env(safe-area-inset-*) with viewport-fit auto and cover', safeArea),
    media_features: probe('matchMedia (display-mode, contrast, ... and searches), visualViewport', mediaFeatures),
    screens: probe('getScreenDetails().screens', screens),
  }
}
