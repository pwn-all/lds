// Collector 1.11.0: the engine's surface as public fingerprinting tools list it (CreepJS's window, navigator, HTML
// element, document and computed-style keys), the WebRTC codecs, Intl's formatted output in the default locale, and
// storage flags.
import { none, probe } from './catalog'
import type { Probe } from './catalog'
import type { Json } from '../types'

type Any = Record<string, unknown>
const names = (o: object | undefined) => (o ? Object.getOwnPropertyNames(o).sort() : [])

function globalKeys(): Json {
  const lists: Record<string, string[]> = {
    // collector 1.15.0: without array indices, the page's child frames of the moment ("0" while a probe's frame exists)
    window: names(window).filter((k) => !/^\d+$/.test(k)),
    navigator: names((window as unknown as { Navigator?: { prototype: object } }).Navigator?.prototype),
    html_element: names(HTMLElement.prototype),
    document: names(Document.prototype),
    // collector 1.17.1: without custom properties (--*), the page's own stylesheet, not the engine's surface
    computed_style: [...getComputedStyle(document.documentElement)].filter((k) => !k.startsWith('--')).sort(),
  }
  return { ...lists, counts: Object.fromEntries(Object.entries(lists).map(([k, v]) => [k, v.length])) }
}

interface Caps {
  codecs: { mimeType: string; clockRate: number; channels?: number; sdpFmtpLine?: string }[]
  headerExtensions?: { uri: string }[]
}
type GetCaps = { getCapabilities?: (kind: string) => Caps | null }

/** RTCRtpSender/RTCRtpReceiver.getCapabilities for audio and video: codecs and header extension URIs, sorted. */
function webrtcCodecs(): unknown {
  const w = window as unknown as { RTCRtpSender?: GetCaps; RTCRtpReceiver?: GetCaps }
  if (!w.RTCRtpSender?.getCapabilities || !w.RTCRtpReceiver?.getCapabilities) {
    return none('unsupported', 'RTCRtpSender.getCapabilities is not exposed')
  }
  const out: Record<string, Json> = {}
  for (const [side, api] of [['sender', w.RTCRtpSender], ['receiver', w.RTCRtpReceiver]] as const) {
    for (const kind of ['audio', 'video']) {
      const c = api.getCapabilities!(kind)
      const codecs = (c?.codecs ?? []).map((x) => ({
        mime_type: x.mimeType, clock_rate: x.clockRate, channels: x.channels ?? null, sdp_fmtp_line: x.sdpFmtpLine ?? null,
      }))
      out[`${side}.${kind}`] = {
        codecs: codecs.map((x) => JSON.stringify(x)).sort().map((x) => JSON.parse(x) as Json),
        header_extensions: (c?.headerExtensions ?? []).map((h) => h.uri).sort(),
      }
    }
  }
  return out
}

// A fixed instant and inputs; formatted in the browser's default locale and time zone
const DATE = new Date(Date.UTC(2024, 2, 9, 17, 45, 30, 123))
const WORDS = ['a', 'A', 'á', 'ä', 'b', 'c', 'ç', 'ch', 'cz', 'i', 'ı', 'İ', 'o', 'ö', 'ø', 's', 'ß', 'ss', 'z', 'Z', 'æ', 'å', 'ő', '1', '10', '2']

/** What Intl formats beyond capabilities.intl (which lists the locale data): dates, numbers, relative times, plural
 *  categories, lists, display names and collation. */
function intlOutput(): Json {
  const I = Intl as unknown as Any
  const safe = (f: () => Json): Json => {
    try {
      return f()
    } catch (e) {
      return e instanceof Error ? `${e.name}: ${e.message}` : String(e)
    }
  }
  const dtf = (o: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(undefined, o).format(DATE)
  const nf = (o: Intl.NumberFormatOptions, n: number) => new Intl.NumberFormat(undefined, o).format(n)
  type Ctor = new (l?: string, o?: object) => Any
  const RTF = I.RelativeTimeFormat as Ctor | undefined
  const LF = I.ListFormat as Ctor | undefined
  const DN = I.DisplayNames as Ctor | undefined
  return {
    date_styles: Object.fromEntries((['full', 'long', 'medium', 'short'] as const).map((s) =>
      [s, safe(() => dtf({ dateStyle: s, timeStyle: s }))])),
    date_parts: new Intl.DateTimeFormat(undefined, { dateStyle: 'full', timeStyle: 'long' }).formatToParts(DATE)
      .map((p) => [p.type, p.value]),
    number: {
      decimal: nf({}, 1234567.891), percent: nf({ style: 'percent' }, 0.256),
      compact_short: safe(() => nf({ notation: 'compact' }, 1234567)),
      compact_long: safe(() => nf({ notation: 'compact', compactDisplay: 'long' }, 1234567)),
      currency_usd: nf({ style: 'currency', currency: 'USD' }, -1234.5),
    },
    relative_time: RTF ? ['-1 day', '2 week', '-3 month'].map((s) => {
      const [n, unit] = s.split(' ')
      return (new RTF(undefined, { numeric: 'auto' }).format as (n: number, u: string) => string)(Number(n), unit!)
    }) : null,
    plural_categories: {
      cardinal: new Intl.PluralRules(undefined).resolvedOptions().pluralCategories,
      ordinal: new Intl.PluralRules(undefined, { type: 'ordinal' }).resolvedOptions().pluralCategories,
    },
    list: LF ? ['conjunction', 'disjunction', 'unit'].map((type) =>
      (new LF(undefined, { type }).format as (l: string[]) => string)(['a', 'b', 'c'])) : null,
    display_names: DN ? Object.fromEntries((
      [['region', ['US', 'DE', 'JP', 'BR', 'UN']], ['language', ['en', 'fr', 'zh-Hant', 'pt-BR']],
        ['currency', ['USD', 'EUR', 'JPY']], ['script', ['Latn', 'Cyrl']]] as const
    ).map(([type, codes]) => [type, safe(() => codes.map((c) => (new DN(undefined, { type }).of as (c: string) => string)(c)))])) : null,
    collation: [...WORDS].sort(new Intl.Collator(undefined).compare),
    date_to_locale_string: DATE.toLocaleString(),
    number_to_locale_string: (1234567.891).toLocaleString(),
  }
}

/** Whether storage works (a write and read where cheap), Safari's Private Click Measurement, cookieStore. */
function storageFlags(): Json {
  const roundTrip = (get: () => Storage) => {
    try {
      const s = get()
      s.setItem('lds-probe', '1')
      const ok = s.getItem('lds-probe') === '1'
      s.removeItem('lds-probe')
      return ok
    } catch (e) {
      return e instanceof Error ? e.name : 'error'
    }
  }
  return {
    local_storage: roundTrip(() => localStorage),
    session_storage: roundTrip(() => sessionStorage),
    indexed_db: typeof indexedDB !== 'undefined',
    open_database: typeof (window as unknown as Any).openDatabase === 'function',
    attribution_source_id: 'attributionSourceId' in document.createElement('a'),
    cookie_store: 'cookieStore' in window,
  }
}

export type GlobalsName = 'global_keys' | 'webrtc_codecs' | 'intl_output' | 'storage_flags'

export function probes(): Record<GlobalsName, Probe> {
  return {
    global_keys: probe('Object.getOwnPropertyNames of window and prototypes, getComputedStyle names', globalKeys),
    webrtc_codecs: probe('RTCRtpSender/RTCRtpReceiver.getCapabilities(audio|video)', webrtcCodecs),
    intl_output: probe('Intl formatters on a fixed date and numbers, default locale', intlOutput),
    storage_flags: probe('localStorage/sessionStorage round trip, indexedDB, openDatabase, attributionSourceId, cookieStore',
      storageFlags),
  }
}
