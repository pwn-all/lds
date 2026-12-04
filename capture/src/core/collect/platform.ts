import { none, ok, perRun, probe, Reading } from './catalog'
import type { Probes } from './catalog'

interface UAData {
  brands: { brand: string; version: string }[]
  mobile: boolean
  platform: string
  getHighEntropyValues(hints: string[]): Promise<Record<string, unknown>>
}
export const uaData = (): UAData | undefined => (navigator as unknown as { userAgentData?: UAData }).userAgentData

/** User-Agent Client Hints (Chromium, secure contexts only); null where the browser does not expose them. */
export const highEntropy = perRun(async (): Promise<Record<string, unknown> | null> => {
  const d = uaData()
  if (!d) return null
  return d.getHighEntropyValues(['architecture', 'bitness', 'model', 'platformVersion', 'fullVersionList', 'formFactors'])
})

const NO_UACH = 'needs User-Agent Client Hints (Chromium-based browser, secure context)'
const UACH_OS: Record<string, string> = {
  windows: 'windows', macos: 'macos', linux: 'linux', android: 'android', 'chrome os': 'chromeos', chromeos: 'chromeos',
  ios: 'ios',
}

/** OS family from UA-CH platform, then the UA string; iPadOS presents a Mac UA but has touch. */
export function osFamily(): Reading {
  const ua = navigator.userAgent
  const ch = uaData()?.platform
  if (ch && UACH_OS[ch.toLowerCase()]) return ok(UACH_OS[ch.toLowerCase()]!, '', 'navigator.userAgentData.platform', 'derived')
  const src = 'navigator.userAgent'
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return ok('ipados', '', src, 'derived')
  if (/iPhone|iPod/.test(ua)) return ok('ios', '', src, 'derived')
  if (/Android/.test(ua)) return ok('android', '', src, 'derived')
  if (/CrOS/.test(ua)) return ok('chromeos', '', src, 'derived')
  if (/Windows/.test(ua)) return ok('windows', '', src, 'derived')
  if (/Mac OS X|Macintosh/.test(ua)) return ok('macos', '', src, 'derived')
  if (/Linux|X11/.test(ua)) return ok('linux', '', src, 'derived')
  return ok('unknown', 'no OS token in the user agent', src, 'derived')
}

function uaOsVersion(): string | null {
  const ua = navigator.userAgent
  const m =
    /Windows NT ([\d.]+)/.exec(ua) ?? /(?:iPhone OS|CPU OS) ([\d_]+)/.exec(ua) ?? /Mac OS X ([\d_.]+)/.exec(ua) ??
    /Android ([\d.]+)/.exec(ua) ?? /CrOS \S+ ([\d.]+)/.exec(ua)
  return m ? m[1]!.replace(/_/g, '.') : null
}

export function probes(): Probes<'platform'> {
  const hint = (key: string, src: string) =>
    probe(`navigator.userAgentData.getHighEntropyValues(${src})`, async () => {
      const he = await highEntropy()
      if (!he) return none('unavailable', NO_UACH)
      return he[key] === undefined ? none('unsupported', `this browser does not report the "${src}" hint`) : (he[key] as Reading['value'])
    })
  return {
    os_family: probe('navigator.userAgentData.platform / navigator.userAgent', osFamily, 'derived'),
    os_version: probe('navigator.userAgentData.getHighEntropyValues(platformVersion)', async () => {
      const he = await highEntropy()
      if (typeof he?.platformVersion === 'string' && he.platformVersion) return he.platformVersion
      const u = uaOsVersion()
      if (u !== null) {
        return ok(u, 'from the user-agent string, which browsers freeze (e.g. Windows NT 10.0, macOS 10.15.7)',
          'navigator.userAgent', 'derived')
      }
      return none('unavailable', he ? 'the browser reports an empty platformVersion (Chrome does on Linux)' : NO_UACH)
    }),
    architecture: hint('architecture', 'architecture'),
    bitness: hint('bitness', 'bitness'),
    model: hint('model', 'model'),
    mobile: probe('navigator.userAgentData.mobile', () => {
      const d = uaData()
      if (d) return d.mobile
      return ok(/Mobi|iPhone|iPod/.test(navigator.userAgent), '', 'navigator.userAgent', 'derived') // Android tablets omit Mobile
    }),
    form_factors: hint('formFactors', 'formFactors'),
    navigator_platform: probe('navigator.platform', () => navigator.platform),
    vendor: probe('navigator.vendor', () => navigator.vendor),
    user_agent: probe('navigator.userAgent', () => navigator.userAgent),
    // collector 1.11.0: the brands as listed (order and GREASE kept) and every high-entropy hint, as returned
    ua_data: probe('navigator.userAgentData, getHighEntropyValues(every hint)', async () => {
      const d = uaData()
      if (!d) return isSecureContext ? undefined : none('unavailable', NO_UACH)
      const he = await d.getHighEntropyValues(['architecture', 'bitness', 'model', 'platformVersion', 'fullVersionList',
        'uaFullVersion', 'wow64', 'formFactors'])
      return JSON.parse(JSON.stringify({ brands: d.brands, mobile: d.mobile, platform: d.platform, high_entropy: he })) as Reading['value']
    }),
  }
}
