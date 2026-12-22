import { mq, none, ok, probe } from './catalog'
import type { Probes } from './catalog'
import { highEntropy, osFamily, uaData } from './platform'
import { probes as network } from './network'
import { probes as scopes } from './scopes'

// The first press on the page (collector 1.3.0): a person's tap on a button of the capture page, or the
// one LDS's session makes (diagnostics/browser.py), as the device reports a finger or the mouse.
let firstPress: PointerEvent | null = null
addEventListener('pointerdown', (e) => void (firstPress ??= e), { capture: true, passive: true })

let waited = false // for a press: once per page, not in every run of a capture

async function tap(waitMs = 4000): Promise<unknown> {
  for (let t = 0; !firstPress && !waited && t < waitMs; t += 100) await new Promise((r) => setTimeout(r, 100))
  waited = true
  const e = firstPress
  if (!e) return none('unavailable', 'nobody pressed the page before the scan')
  return {
    pointer_type: e.pointerType, width: e.width, height: e.height, pressure: e.pressure,
    offset_x: Math.round(e.screenX - e.clientX), offset_y: Math.round(e.screenY - e.clientY),
  }
}

interface KeyboardMap { getLayoutMap?: () => Promise<Map<string, string>> }

const BRANDS: [RegExp, string][] = [
  [/Microsoft Edge/, 'edge'], [/Opera/, 'opera'], [/Samsung (Internet|Browser)/, 'samsung'], [/Google Chrome/, 'chrome'],
]
const UA_FAMILIES: [RegExp, string][] = [
  [/Edg(e|A|iOS)?\//, 'edge'], [/OPR\/|Opera/, 'opera'], [/SamsungBrowser\//, 'samsung'], [/Firefox\/|FxiOS\//, 'firefox'],
  [/CriOS\/|Chrome\//, 'chrome'], [/Version\/[\d.]+.*Safari\//, 'safari'],
]
const UA_VERSION: Record<string, RegExp> = {
  edge: /Edg(?:e|A|iOS)?\/([\d.]+)/, opera: /OPR\/([\d.]+)/, samsung: /SamsungBrowser\/([\d.]+)/,
  firefox: /(?:Firefox|FxiOS)\/([\d.]+)/, chrome: /(?:CriOS|Chrome)\/([\d.]+)/, safari: /Version\/([\d.]+)/,
}

/** Browser family from UA-CH brands, then UA tokens; a Chromium build without a vendor brand counts as chrome. */
function family(): { family: string; brand: string | null; source: string } {
  const brands = uaData()?.brands.map((b) => b.brand) ?? []
  for (const [re, f] of BRANDS) {
    const b = brands.find((x) => re.test(x))
    if (b) return { family: f, brand: b, source: 'navigator.userAgentData.brands' }
  }
  if (brands.includes('Chromium')) return { family: 'chrome', brand: 'Chromium', source: 'navigator.userAgentData.brands' }
  const f = UA_FAMILIES.find(([re]) => re.test(navigator.userAgent))?.[1] ?? 'other'
  return { family: f, brand: null, source: 'navigator.userAgent' }
}

export function probes(): Probes<'browser'> {
  return {
    family: probe('navigator.userAgentData.brands / navigator.userAgent', () => {
      const f = family()
      return ok(f.family, f.brand === 'Chromium' ? 'Chromium build (no vendor brand)' : '', f.source, 'derived')
    }, 'derived'),
    version: probe('navigator.userAgentData fullVersionList / navigator.userAgent', async () => {
      const f = family()
      const list = (await highEntropy())?.fullVersionList as { brand: string; version: string }[] | undefined
      const full = f.brand ? list?.find((b) => b.brand === f.brand)?.version : undefined
      if (full) return ok(full, '', 'navigator.userAgentData.getHighEntropyValues(fullVersionList)')
      const m = UA_VERSION[f.family]?.exec(navigator.userAgent)
      return m ? ok(m[1]!, 'from the user-agent string (may be reduced to MAJOR.0.0.0)', 'navigator.userAgent', 'derived')
        : none('unavailable', 'no version token for this browser')
    }),
    engine: probe('derived from the browser family and OS', () => {
      const os = osFamily().value
      if (os === 'ios' || os === 'ipados') return ok('webkit', 'every iOS/iPadOS browser uses WebKit', undefined, 'derived')
      const f = family().family
      if (f === 'firefox') return ok('gecko', '', undefined, 'derived')
      if (f === 'safari') return ok('webkit', '', undefined, 'derived')
      if (uaData() || /Chrome\//.test(navigator.userAgent)) return ok('blink', '', undefined, 'derived')
      return /AppleWebKit/.test(navigator.userAgent) ? ok('webkit', '', undefined, 'derived') : none('unavailable', 'unknown engine')
    }, 'derived'),
    languages: probe('navigator.languages', () => (navigator.languages ? [...navigator.languages] : undefined)),
    language: probe('navigator.language', () => navigator.language),
    timezone: probe('Intl.DateTimeFormat().resolvedOptions().timeZone', () => Intl.DateTimeFormat().resolvedOptions().timeZone),
    locale: probe('Intl.DateTimeFormat().resolvedOptions().locale', () => Intl.DateTimeFormat().resolvedOptions().locale),
    cookie_enabled: probe('navigator.cookieEnabled', () => navigator.cookieEnabled),
    // engine signatures: Chrome/Safari productSub "20030107" (Firefox "20100101"); oscpu is Firefox-only
    product_sub: probe('navigator.productSub', () => navigator.productSub),
    vendor_sub: probe('navigator.vendorSub', () => navigator.vendorSub),
    oscpu: probe('navigator.oscpu', () => (navigator as unknown as { oscpu?: string }).oscpu),
    webdriver: probe('navigator.webdriver', () => navigator.webdriver),
    pdf_viewer: probe('navigator.pdfViewerEnabled', () => navigator.pdfViewerEnabled),
    max_touch_points: probe('navigator.maxTouchPoints', () => navigator.maxTouchPoints),
    touch: probe("'ontouchstart' in window", () => 'ontouchstart' in window),
    pointer: probe('matchMedia(pointer)', () =>
      mq('(pointer: fine)') ? 'fine' : mq('(pointer: coarse)') ? 'coarse' : mq('(pointer: none)') ? 'none' : null),
    hover: probe('matchMedia(hover: hover)', () => mq('(hover: hover)')),
    any_pointer: probe('matchMedia(any-pointer)', () => ['fine', 'coarse'].filter((p) => mq(`(any-pointer: ${p})`))),
    any_hover: probe('matchMedia(any-hover: hover)', () => mq('(any-hover: hover)')),
    keyboard_layout: probe('navigator.keyboard.getLayoutMap()', async () => {
      const k = (navigator as unknown as { keyboard?: KeyboardMap }).keyboard
      if (!k?.getLayoutMap) return isSecureContext ? undefined : none('unavailable', 'needs a secure context')
      return Object.fromEntries(await k.getLayoutMap())
    }),
    tap: probe('the first pointerdown on the page', () => tap(), 'api', 8000),
    color_scheme: probe('matchMedia(prefers-color-scheme)', () => (mq('(prefers-color-scheme: dark)') ? 'dark' : 'light')),
    reduced_motion: probe('matchMedia(prefers-reduced-motion)', () => mq('(prefers-reduced-motion: reduce)')),
    storage_quota_mb: probe('navigator.storage.estimate()', async () => {
      if (!navigator.storage?.estimate) {
        return none('unavailable', isSecureContext ? 'StorageManager is not exposed' : 'needs a secure context')
      }
      const q = (await navigator.storage.estimate()).quota
      return q === undefined ? null : ok(Math.round(q / 1048576), 'quota the browser grants this origin, not the disk size')
    }),
    ...scopes(),
    ...network(),
  }
}
