// The engine's exact release: its interfaces, built-ins, language data, own texts and cryptography.
import { errText, fnv, guard, limit, packed, sleep, tryv } from './util.js'

/** Every global interface's own static and prototype members with their kind, gzip + base64 when available. */
export async function interfaces() {
  try {
    const w = window,
      out = {}
    const SKIP = new Set(['length', 'name', 'prototype', 'arguments', 'caller', 'constructor'])
    const members = (o) =>
      Reflect.ownKeys(o)
        .filter((k) => !SKIP.has(k))
        .map((k) => {
          const d = Reflect.getOwnPropertyDescriptor(o, k)
          return (
            (typeof k === 'symbol' ? '@@' + (k.description || '').replace('Symbol.', '') : k) +
            (d.get ? (d.set ? '=' : ':') : typeof d.value === 'function' ? '()' : '')
          )
        })
        .sort()
        .join(' ')
    for (const k of Object.getOwnPropertyNames(w).sort()) {
      const d = Object.getOwnPropertyDescriptor(w, k)
      if (!d || !('value' in d) || d.enumerable) continue // interfaces and namespaces are non-enumerable data properties
      const v = d.value
      if (typeof v === 'function' && v.prototype) {
        const parent = Object.getPrototypeOf(v)
        out[k] = [(parent && parent.name) || '', members(v), members(v.prototype)]
      } else if (v && typeof v === 'object') out[k] = ['', members(v), '']
    }
    const text = JSON.stringify(out)
    const summary = { interfaces: Object.keys(out).length, members: text.split(' ').length, bytes: text.length }
    return { ...summary, ...(await packed(text)) }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

/** The own names of a scope, its interfaces with their members where they differ from the window's by their nature
 *  (each realm has its own set), as text; run inside that scope. */
function scopeNames() {
  const SKIP = new Set(['length', 'name', 'prototype', 'arguments', 'caller', 'constructor'])
  const members = (o) =>
    Reflect.ownKeys(o)
      .filter((k) => !SKIP.has(k))
      .map((k) => (typeof k === 'symbol' ? '@@' + (k.description || '').replace('Symbol.', '') : k))
      .sort()
      .join(' ')
  const out = { chain: [], interfaces: {} }
  for (let o = globalThis; o && o !== Object.prototype; o = Object.getPrototypeOf(o))
    out.chain.push([Object.prototype.toString.call(o), Object.getOwnPropertyNames(o).sort().join(' ')])
  for (const k of Object.getOwnPropertyNames(globalThis).sort()) {
    const d = Object.getOwnPropertyDescriptor(globalThis, k)
    if (d && 'value' in d && !d.enumerable && typeof d.value === 'function' && d.value.prototype)
      out.interfaces[k] = [members(d.value), members(d.value.prototype)]
  }
  return JSON.stringify(out)
}

/** What each other scope has: a worker, a shared worker and an audio worklet. */
export async function scopeInterfaces() {
  const urls = []
  const script = (body) => {
    const url = URL.createObjectURL(new Blob([`const scopeNames = ${scopeNames}\n${body}`], { type: 'text/javascript' }))
    urls.push(url)
    return url
  }
  const answer = (port, failed) =>
    limit(
      new Promise((ok, no) => {
        port.onmessage = (e) => ok(e.data)
        failed((e) => no(new Error((e && e.message) || 'failed')))
      }),
      4000,
    ).then(async (text) => ({ names: text.split(' ').length, ...(await packed(text)) }))
  const each = {
    worker: async () => {
      const w = new Worker(script('postMessage(scopeNames())'))
      return answer(w, (no) => (w.onerror = no)).finally(() => w.terminate())
    },
    shared: async () => {
      if (typeof SharedWorker !== 'function') return null
      const w = new SharedWorker(script('onconnect = (e) => e.ports[0].postMessage(scopeNames())'))
      return answer(w.port, (no) => (w.onerror = no))
    },
    worklet: async () => {
      const Offline = window.OfflineAudioContext
      if (typeof AudioWorkletNode !== 'function' || !Offline) return null
      const c = new Offline(1, 128, 44100)
      await c.audioWorklet.addModule(
        script(`registerProcessor('names', class extends AudioWorkletProcessor {
          constructor() { super(); this.port.postMessage(scopeNames()) }
          process() { return false } })`),
      )
      const node = new AudioWorkletNode(c, 'names')
      node.connect(c.destination)
      const names = answer(node.port, (no) => (node.onprocessorerror = no))
      c.startRendering().catch(() => {})
      return names
    },
  }
  try {
    const entries = Object.entries(each).map(async ([k, f]) => [k, await limit(f(), 6000).catch((e) => ({ error: errText(e) }))])
    return Object.fromEntries(await Promise.all(entries))
  } finally {
    urls.forEach((u) => URL.revokeObjectURL(u))
  }
}

const BUILTINS = [
  'Object',
  'Function.prototype',
  'Array',
  'Array.prototype',
  'String',
  'String.prototype',
  'Number',
  'Number.prototype',
  'Math',
  'JSON',
  'Promise',
  'Promise.prototype',
  'RegExp',
  'RegExp.prototype',
  'Symbol',
  'Map',
  'Map.prototype',
  'Set.prototype',
  'WeakMap.prototype',
  'WeakRef.prototype',
  'Iterator',
  'Iterator.prototype',
  'ArrayBuffer',
  'ArrayBuffer.prototype',
  'SharedArrayBuffer.prototype',
  'DataView.prototype',
  'Uint8Array',
  'Uint8Array.prototype',
  'Atomics',
  'Reflect',
  'Intl',
  'Intl.Locale.prototype',
  'Intl.DateTimeFormat.prototype',
  'Intl.NumberFormat.prototype',
  'Intl.Segmenter.prototype',
  'Date',
  'Date.prototype',
  'Error',
  'Error.prototype',
  'BigInt',
  'Temporal',
  'Temporal.Now',
  'console',
  'Performance.prototype',
  'DisposableStack.prototype',
  'AsyncDisposableStack.prototype',
  'FinalizationRegistry.prototype',
  'Proxy',
  'globalThis.Float16Array',
]

const REGEX = {
  flag_v: ['[\\p{L}--[a-z]]', 'v'],
  flag_d: ['a', 'd'],
  modifiers: ['(?i:a)b', ''],
  dup_groups: ['(?<a>x)|(?<a>y)', ''],
  lookbehind: ['(?<=a)b', ''],
  rgi_emoji: ['\\p{RGI_Emoji}', 'v'],
  script_ext: ['\\p{scx=Kawi}', 'u'],
  script_new: ['\\p{sc=Garay}', 'u'],
  script_17: ['\\p{sc=Sidetic}', 'u'],
  named_class: ['[[:alpha:]]', 'v'],
}

const CSS_TESTS = [
  'font-tech(color-COLRv0)',
  'font-tech(color-COLRv1)',
  'font-tech(color-SVG)',
  'font-tech(color-sbix)',
  'font-tech(color-CBDT)',
  'font-tech(variations)',
  'font-tech(palettes)',
  'font-tech(incremental)',
  'font-tech(features-aat)',
  'font-tech(features-graphite)',
  'font-tech(features-opentype)',
  'font-format(woff2)',
  'font-format(embedded-opentype)',
  'font-format(svg)',
  'font-format(collection)',
  'selector(:has(a))',
  'selector(::scroll-marker)',
  'selector(:open)',
  'selector(::details-content)',
  'selector(:state(a))',
  'selector(::picker(select))',
  'selector(:heading)',
  'selector(::-webkit-scrollbar)',
  'selector(:-moz-focusring)',
  'selector(::search-text)',
  'selector(:target-current)',
  '(color: color(display-p3 1 0 0))',
  '(color: oklch(50% 0.1 0))',
  '(color: color-mix(in oklab, red, blue))',
  '(color: contrast-color(red))',
  '(color: light-dark(red, blue))',
  '(width: calc-size(auto, size))',
  '(width: sibling-index() * 1px)',
  '(width: round(1px, 2px))',
  '(width: calc(1px * sign(1)))',
  '(width: anchor-size(width))',
  '(width: if(style(--a: 1): 1px; else: 2px))',
  '(text-wrap: pretty)',
  '(text-box: trim-both cap alphabetic)',
  '(field-sizing: content)',
  '(interpolate-size: allow-keywords)',
  '(appearance: base-select)',
  '(view-transition-class: a)',
  '(reading-flow: flex-visual)',
  '(corner-shape: squircle)',
  '(dynamic-range-limit: standard)',
  '(hyphenate-limit-chars: 5)',
  '(line-clamp: 2)',
  '(scroll-marker-group: after)',
  '(-webkit-touch-callout: none)',
  '(-webkit-app-region: drag)',
  '(-apple-pay-button-style: black)',
  '(-webkit-backdrop-filter: blur(1px))',
  '(font-size: -webkit-xxx-large)',
  '(display: ruby)',
  '(math-depth: 1)',
  '(text-autospace: normal)',
  '(text-spacing-trim: space-all)',
]

/** Members of the JavaScript built-ins, RegExp and CSS syntax, and the lists the platform publishes. */
export function engineSurface() {
  return guard(() => {
    const out = { builtins: {}, regexp: {}, css: {} }
    for (const path of BUILTINS) {
      out.builtins[path] = tryv(() => {
        const o = path.split('.').reduce((x, p) => (x == null ? x : x[p]), globalThis)
        return o == null
          ? null
          : Object.getOwnPropertyNames(o)
              .filter((k) => !/^\d+$/.test(k))
              .sort()
      })
    }
    out.symbols = Object.getOwnPropertyNames(Symbol)
      .filter((k) => typeof Symbol[k] === 'symbol')
      .sort()
    for (const [k, [src, flags]] of Object.entries(REGEX))
      out.regexp[k] = tryv(() => {
        new RegExp(src, flags)
        return true
      })
    for (const c of CSS_TESTS) out.css[c] = tryv(() => CSS.supports(c))
    out.entry_types = tryv(() => (typeof PerformanceObserver === 'function' ? [...(PerformanceObserver.supportedEntryTypes || [])] : null))
    out.policy_features = tryv(() => {
      const p = document.featurePolicy || document.permissionsPolicy
      return p ? [...p.features()].sort() : null
    })
    out.policy_allowed = tryv(() => {
      const p = document.featurePolicy || document.permissionsPolicy
      return p ? p.allowedFeatures().length : null
    })
    // which ones this page may not use: its header's, and what the system's browser refuses
    out.policy_denied = tryv(() => {
      const p = document.featurePolicy || document.permissionsPolicy
      const allowed = new Set(p?.allowedFeatures())
      return p ? [...p.features()].filter((f) => !allowed.has(f)).sort() : null
    })
    out.media_constraints = tryv(() =>
      navigator.mediaDevices && navigator.mediaDevices.getSupportedConstraints
        ? Object.keys(navigator.mediaDevices.getSupportedConstraints()).sort()
        : null,
    )
    out.script_types = tryv(() =>
      HTMLScriptElement.supports
        ? ['classic', 'module', 'importmap', 'speculationrules', 'webbundle'].filter((t) => HTMLScriptElement.supports(t))
        : null,
    )
    out.rel_list = tryv(() => {
      const l = document.createElement('link').relList
      return [
        'preload',
        'modulepreload',
        'prefetch',
        'prerender',
        'preconnect',
        'dns-prefetch',
        'manifest',
        'compression-dictionary',
        'expect',
        'facilitated-payment',
        'privacy-policy',
        'terms-of-service',
      ].filter((r) => l.supports(r))
    })
    out.sandbox_tokens = tryv(() => {
      const l = document.createElement('iframe').sandbox
      return [
        'allow-downloads',
        'allow-modals',
        'allow-popups-to-escape-sandbox',
        'allow-presentation',
        'allow-storage-access-by-user-activation',
        'allow-top-navigation-by-user-activation',
        'allow-top-navigation-to-custom-protocols',
        'allow-same-site-none-cookies',
        'allow-unsafe-downloads',
      ].filter((r) => l.supports(r))
    })
    out.media_session_actions = tryv(() => {
      if (!navigator.mediaSession) return null
      const ok = []
      for (const a of [
        'play',
        'pause',
        'seekbackward',
        'seekforward',
        'previoustrack',
        'nexttrack',
        'skipad',
        'stop',
        'seekto',
        'togglemicrophone',
        'togglecamera',
        'togglescreenshare',
        'hangup',
        'previousslide',
        'nextslide',
        'enterpictureinpicture',
        'voiceactivity',
      ]) {
        try {
          navigator.mediaSession.setActionHandler(a, null)
          ok.push(a)
        } catch (e) {
          /* unknown action */
        }
      }
      return ok
    })
    out.error_stack = tryv(() => {
      const s = String(new Error('x').stack || '')
      return {
        head: s
          .split('\n')
          .slice(0, 2)
          .map((l) => l.replace(/https?:\/\/[^\s)]+/g, 'URL')),
        has_capture: typeof Error.captureStackTrace === 'function',
      }
    })
    return out
  }, 4000)
}

const TZ_NAMES = [
  'America/Coyhaique',
  'America/Ciudad_Juarez',
  'Europe/Kyiv',
  'Pacific/Kanton',
  'America/Nuuk',
  'Asia/Qostanay',
  'Europe/Saratov',
  'Asia/Famagusta',
  'Asia/Kolkata',
  'Asia/Calcutta',
  'Europe/Kiev',
  'America/Godthab',
  'Asia/Saigon',
  'Asia/Ho_Chi_Minh',
  'Asia/Rangoon',
  'Asia/Yangon',
  'US/Pacific-New',
  'Etc/Unknown',
]

const TZ_RULES = [
  ['America/Asuncion', '2025-07-01T12:00Z'],
  ['Asia/Almaty', '2025-01-01T12:00Z'],
  ['America/Mexico_City', '2025-07-01T12:00Z'],
  ['Asia/Amman', '2025-01-01T12:00Z'],
  ['Africa/Cairo', '2025-07-01T12:00Z'],
  ['America/Nuuk', '2025-07-01T12:00Z'],
  ['Asia/Tehran', '2025-07-01T12:00Z'],
  ['Pacific/Fiji', '2025-01-01T12:00Z'],
  ['Africa/Casablanca', '2025-03-15T12:00Z'],
  ['Asia/Manila', '1942-06-01T12:00Z'],
  ['Antarctica/Vostok', '2025-01-01T12:00Z'],
  ['Europe/Chisinau', '2025-03-30T00:30Z'],
  ['America/Scoresbysund', '2025-01-01T12:00Z'],
]

const UNI_CPS = [
  0x0560, 0x0c77, 0x08be, 0x061d, 0x0870, 0x0cf3, 0x1e030, 0x2ffc, 0x31ef, 0x1c89, 0x1ccd6, 0x10d40, 0x10940, 0xa7ce, 0x16ea0, 0x1e6c0, 0x11db0,
  0x1fae9, 0x1fadc, 0x1faea, 0x1f6d8, 0x1fac8, 0x1fa8e,
]

const CASE_CPS = [0xa7c1, 0xa7d1, 0x10d70, 0x1c8a, 0xa7cd, 0xa7db, 0x16ebb]

/** ICU, CLDR, Unicode and tzdata releases: Safari answers with the system's, Chromium and Firefox with their own. */
export function icu() {
  return guard(() => {
    const out = {}
    const sv = {}
    for (const k of ['calendar', 'collation', 'currency', 'numberingSystem', 'timeZone', 'unit']) {
      sv[k] = tryv(() => {
        const v = Intl.supportedValuesOf(k)
        return k === 'timeZone' || k === 'currency' ? { n: v.length, hash: fnv(v.join(',')), last: v.slice(-3) } : v
      })
    }
    out.supported_values = sv
    out.tz_names = {}
    for (const z of TZ_NAMES) out.tz_names[z] = tryv(() => new Intl.DateTimeFormat('en-US', { timeZone: z }).resolvedOptions().timeZone)
    out.tz_rules = {}
    for (const [z, at] of TZ_RULES) {
      out.tz_rules[z + '@' + at] = tryv(() =>
        new Intl.DateTimeFormat('en-GB', {
          timeZone: z,
          hourCycle: 'h23',
          year: 'numeric',
          month: '2-digit',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
        }).format(new Date(at)),
      )
    }
    out.unicode_assigned = {} // the regexp engine's Unicode tables
    for (const cp of UNI_CPS) {
      out.unicode_assigned[cp.toString(16)] = tryv(() => !new RegExp('\\p{Cn}', 'u').test(String.fromCodePoint(cp)))
    }
    out.case_map = {} // ICU's (or the engine's) case tables
    for (const cp of CASE_CPS) {
      const s = String.fromCodePoint(cp)
      out.case_map[cp.toString(16)] = [s.toUpperCase().codePointAt(0).toString(16), s.toLowerCase().codePointAt(0).toString(16)]
    }
    out.normalize = tryv(() => [...'\u{1CCD6}\u{16D68}\u{105C9}\u{2FA1D}'.normalize('NFKD')].map((c) => c.codePointAt(0).toString(16)))
    const dn = (type, codes, loc = 'en') =>
      tryv(() => {
        const d = new Intl.DisplayNames([loc], { type })
        return Object.fromEntries(codes.map((c) => [c, tryv(() => d.of(c))]))
      })
    out.display_names = {
      region: dn('region', ['TR', 'SZ', 'CZ', 'MK', 'CQ', 'XK']),
      currency: dn('currency', ['XCG', 'ZWG', 'VED', 'SLE', 'MRU']),
      script: dn('script', ['Gara', 'Sidt', 'Tols', 'Kawi', 'Nagm', 'Vith', 'Toto']),
      language: dn('language', ['kok', 'bgc', 'bho', 'kxv', 'vmw', 'xnr', 'ie', 'szl', 'lij', 'blo', 'csw', 'mic']),
    }
    const seg = (s, g) => tryv(() => [...new Intl.Segmenter('en', { granularity: g }).segment(s)].length)
    out.segmenter = {
      // emoji ZWJ sequences of Emoji 13..17 and an Indic conjunct (Unicode 15.1's grapheme rule GB9c)
      graphemes: Object.fromEntries(
        [
          '\u{1F9D1}\u200D\u{1F9AF}\u200D\u27A1\uFE0F',
          '\u{1FAF1}\u{1F3FB}\u200D\u{1FAF2}\u{1F3FF}',
          '\u{1F426}\u200D\u{1F525}',
          '\u0915\u094D\u0937',
          '\u{1F1E8}\u{1F1F6}',
          '\u0D15\u0D4D\u0D30',
        ].map((s) => [[...s].map((c) => c.codePointAt(0).toString(16)).join('-'), seg(s, 'grapheme')]),
      ),
      words: {
        ja: seg('今日は良い天気です', 'word'),
        th: seg('สวัสดีครับวันนี้อากาศดี', 'word'),
        zh: seg('我们今天去北京大学', 'word'),
        km: seg('សួស្តីពិភពលោក', 'word'),
        lo: seg('ສະບາຍດີຊາວໂລກ', 'word'),
        my: seg('မင်္ဂလာပါကမ္ဘာလောက', 'word'),
      },
      sentence: seg('Mr. Smith went to Washington D.C. on Jan. 5. He left at 3 p.m. Really?', 'sentence'),
    }
    out.locale = tryv(() => {
      const l = new Intl.Locale(navigator.language)
      const week = typeof l.getWeekInfo === 'function' ? l.getWeekInfo() : l.weekInfo
      const hc = typeof l.getHourCycles === 'function' ? l.getHourCycles() : l.hourCycles
      return {
        maximized: l.maximize().toString(),
        week: week ? { first: week.firstDay, weekend: week.weekend, minimal: week.minimalDays } : null,
        hour_cycles: hc || null,
      }
    })
    out.formats = tryv(() => ({
      time: new Intl.DateTimeFormat('en-US', { timeStyle: 'short', timeZone: 'UTC' })
        .format(0)
        .split('')
        .map((c) => (c.charCodeAt(0) > 127 ? 'U+' + c.charCodeAt(0).toString(16) : c))
        .join(''),
      compact: new Intl.NumberFormat('en', { notation: 'compact' }).format(1234567),
      unit: tryv(() => new Intl.NumberFormat('en', { style: 'unit', unit: 'microsecond', unitDisplay: 'long' }).format(2)),
      duration: tryv(() => new Intl.DurationFormat('en', { style: 'narrow' }).format({ hours: 1, minutes: 2 })),
      list: new Intl.ListFormat('en', { type: 'unit', style: 'narrow' }).format(['a', 'b', 'c']),
      rtf: new Intl.RelativeTimeFormat('en', { numeric: 'auto' }).format(-2, 'day'),
      plural_gv: tryv(() => new Intl.PluralRules('gv').resolvedOptions().pluralCategories),
      collate: ['a', 'A', 'ä', 'z', 'ż', 'ß', 'ss', '\u{1E030}', '10', '9'].sort(new Intl.Collator('en').compare).join(' '),
      era: tryv(() =>
        new Intl.DateTimeFormat('ja-JP-u-ca-japanese', { era: 'long', year: 'numeric', timeZone: 'UTC' }).format(new Date('2019-05-01T12:00Z')),
      ),
      islamic: tryv(() =>
        new Intl.DateTimeFormat('en-u-ca-islamic-umalqura', { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date('2026-06-01T12:00Z')),
      ),
      chinese: tryv(() => new Intl.DateTimeFormat('en-u-ca-chinese', { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date('2033-12-01T12:00Z'))),
    }))
    const off = (z, t) => {
      try {
        return new Intl.DateTimeFormat('en-US', { timeZone: z, timeZoneName: 'longOffset' })
          .formatToParts(new Date(t))
          .find((p) => p.type === 'timeZoneName').value
      } catch (e) {
        return e.name
      }
    }
    out.offsets = Object.fromEntries(
      [
        ['America/Asuncion', '2025-07-01'],
        ['Asia/Almaty', '2025-01-01'],
        ['America/Coyhaique', '2025-07-01'],
        ['America/Nuuk', '2024-01-01'],
        ['America/Mexico_City', '2023-07-01'],
        ['America/Vancouver', '2026-12-15'],
        ['America/Edmonton', '2026-12-15'],
        ['Africa/Casablanca', '2026-03-01'],
        ['Asia/Manila', '1990-06-01'],
        ['Europe/Chisinau', '2026-03-29T01:30:00Z'],
        ['Antarctica/Vostok', '2024-02-01'],
        ['America/Scoresbysund', '2024-07-01'],
      ].map(([z, t]) => [`${z} ${t}`, off(z, t)]),
    )
    const t = new Date(Date.UTC(2024, 8, 9, 17, 5))
    out.cldr = [
      'en-US',
      'en-GB',
      'de',
      'fr',
      'es-419',
      'pt-BR',
      'ja',
      'zh-Hans',
      'ko',
      'ar-EG',
      'he',
      'hi',
      'th',
      'tr',
      'pl',
      'cs',
      'uk',
      'kk',
      'sr',
    ].map((l) => {
      try {
        return [
          l,
          new Intl.DateTimeFormat(l, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' }).format(t),
          new Intl.NumberFormat(l, { style: 'currency', currency: 'TRY', notation: 'compact' }).format(-1234567.8),
          new Intl.DateTimeFormat(l, { month: 'short', timeZone: 'America/Sao_Paulo', timeZoneName: 'long' }).format(t),
        ]
      } catch (e) {
        return [l, e.name]
      }
    })
    return out
  }, 5000)
}

/** The browser's own texts in its UI language: validation messages, the XML parser's error, default labels' widths. */
export async function uiStrings() {
  try {
    const el = (html) => {
      const d = document.implementation.createHTMLDocument('')
      d.body.innerHTML = html
      return document.importNode(d.body.firstElementChild, true)
    }
    const msg = (html, f) => {
      const i = el(html)
      if (f) f(i)
      return i.validationMessage === undefined ? null : i.validationMessage
    }
    const out = {
      validation: {
        text: msg('<input required>'),
        checkbox: msg('<input type="checkbox" required>'),
        radio: msg('<input type="radio" name="r" required>'),
        file: msg('<input type="file" required>'),
        select: msg('<select required><option value=""></option></select>'),
        email: msg('<input type="email" value="a">'),
        email_at: msg('<input type="email" value="a@">'),
        url: msg('<input type="url" value="a">'),
        pattern: msg('<input pattern="b" value="a">'),
        range_low: msg('<input type="number" min="5" value="1">'),
        range_high: msg('<input type="number" max="5" value="9">'),
        step: msg('<input type="number" step="2" value="3">'),
        date_low: msg('<input type="date" min="2026-02-03" value="2026-01-02">'),
        textarea: msg('<textarea required></textarea>'),
      },
    }
    const err = (s, type) => {
      const e = new DOMParser().parseFromString(s, type).querySelector('parsererror')
      return e ? e.textContent.slice(0, 300) : null
    }
    out.xml_error = [
      err('<a><b></a>', 'application/xml'),
      err('<a>&x;</a>', 'application/xml'),
      err('', 'application/xml'),
      err('<a b=1/>', 'image/svg+xml'),
    ]
    const host = document.createElement('div')
    host.style.cssText = 'position:absolute;left:-9999px;top:0;font:16px serif'
    document.body.append(host)
    try {
      out.widths = Object.fromEntries(
        [
          '<input type="submit">',
          '<input type="reset">',
          '<input type="file">',
          '<input type="file" multiple>',
          '<details><summary></summary></details>',
          '<input type="date">',
          '<input type="month">',
          '<input type="week">',
        ].map((h) => {
          const i = el(h)
          host.append(i)
          return [h, Math.round(i.getBoundingClientRect().width * 1000) / 1000]
        }),
      )
    } finally {
      host.remove()
    }
    return out
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

/** The cryptography library behind crypto.subtle: algorithms, key sizes and the text of each refusal. */
export function webCrypto() {
  return guard(async () => {
    const s = globalThis.crypto && crypto.subtle
    if (!s) return { subtle: false }
    const out = { subtle: true, digest: {}, generate: {}, import_raw: {}, static: {} }
    const short = (p) =>
      Promise.race([
        p.then(
          () => true,
          (e) => errText(e),
        ),
        sleep(1500).then(() => 'timeout'),
      ])
    const data = new Uint8Array(8)
    for (const h of [
      'SHA-1',
      'SHA-256',
      'SHA-384',
      'SHA-512',
      'SHA3-256',
      'SHA3-384',
      'SHA3-512',
      'cSHAKE128',
      'cSHAKE256',
      'TurboSHAKE128',
      'KT128',
      'MD5',
    ]) {
      out.digest[h] = await short(
        Promise.resolve().then(() =>
          s.digest(h.startsWith('cSHAKE') || h.startsWith('Turbo') || h.startsWith('KT') ? { name: h, length: 256, outputLength: 256 } : h, data),
        ),
      )
    }
    const gen = (alg, usages) => short(Promise.resolve().then(() => s.generateKey(alg, true, usages)))
    const sv = ['sign', 'verify'],
      dk = ['deriveBits'],
      ed = ['encrypt', 'decrypt']
    for (const c of ['P-256', 'P-384', 'P-521', 'secp256k1']) {
      out.generate['ECDSA ' + c] = await gen({ name: 'ECDSA', namedCurve: c }, sv)
      out.generate['ECDH ' + c] = await gen({ name: 'ECDH', namedCurve: c }, dk)
    }
    for (const n of ['Ed25519', 'Ed448', 'ML-DSA-44', 'ML-DSA-65', 'ML-DSA-87', 'SLH-DSA-SHA2-128s']) out.generate[n] = await gen({ name: n }, sv)
    for (const n of ['X25519', 'X448']) out.generate[n] = await gen({ name: n }, dk)
    for (const n of ['ML-KEM-512', 'ML-KEM-768', 'ML-KEM-1024']) out.generate[n] = await gen({ name: n }, ['encapsulateBits', 'decapsulateBits'])
    for (const n of ['AES-GCM', 'AES-CBC', 'AES-CTR', 'AES-KW', 'AES-OCB', 'AES-CFB-8', 'AES-CMAC']) {
      for (const length of [128, 192, 256])
        out.generate[n + ' ' + length] = await gen({ name: n, length }, n === 'AES-KW' ? ['wrapKey', 'unwrapKey'] : n === 'AES-CMAC' ? sv : ed)
    }
    out.generate['ChaCha20-Poly1305'] = await gen({ name: 'ChaCha20-Poly1305' }, ed)
    for (const h of ['SHA-1', 'SHA-256', 'SHA3-256']) out.generate['HMAC ' + h] = await gen({ name: 'HMAC', hash: h }, sv)
    out.generate['HMAC SHA-256 length 1'] = await gen({ name: 'HMAC', hash: 'SHA-256', length: 1 }, sv)
    out.generate['KMAC128'] = await gen({ name: 'KMAC128', length: 128 }, sv)
    // small RSA keys: each library has its own lower bound and exponent rules (512 bits is quick to make)
    for (const [bits, e] of [
      [512, [1, 0, 1]],
      [1024, [3]],
      [512, [1]],
    ]) {
      out.generate[`RSASSA-PKCS1-v1_5 ${bits} e=${e.join('.')}`] = await gen(
        { name: 'RSASSA-PKCS1-v1_5', modulusLength: bits, publicExponent: new Uint8Array(e), hash: 'SHA-256' },
        sv,
      )
    }
    out.generate['RSA-OAEP 512 SHA-1'] = await gen(
      { name: 'RSA-OAEP', modulusLength: 512, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-1' },
      ed,
    )
    const imp = (alg, usages, len = 32) => short(Promise.resolve().then(() => s.importKey('raw', new Uint8Array(len), alg, false, usages)))
    for (const n of ['HKDF', 'PBKDF2', 'Argon2id', 'Argon2d', 'scrypt', 'Concat', 'X963KDF']) out.import_raw[n] = await imp(n, ['deriveBits'])
    out.import_raw['PBKDF2 empty'] = await imp('PBKDF2', ['deriveBits'], 0)
    out.import_raw['X25519 zero'] = await imp({ name: 'X25519' }, [])
    out.import_raw['Ed25519 zero'] = await imp({ name: 'Ed25519' }, ['verify'])
    out.import_raw['AES-GCM 24'] = await imp('AES-GCM', ed, 24)
    out.pbkdf2_zero_iterations = await short(
      (async () => {
        const k = await s.importKey('raw', new Uint8Array(8), 'PBKDF2', false, ['deriveBits'])
        await s.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: new Uint8Array(8), iterations: 0 }, k, 128)
      })(),
    )
    out.static.subtle = Object.getOwnPropertyNames(Object.getPrototypeOf(s)).sort()
    out.static.supports = tryv(() =>
      typeof SubtleCrypto.supports === 'function' ? ['generateKey Ed25519', SubtleCrypto.supports('generateKey', 'Ed25519')] : null,
    )
    out.static.crypto = Object.getOwnPropertyNames(Object.getPrototypeOf(crypto)).sort()
    return out
  }, 20000)
}

/** WebCrypto: MB/s of AES-GCM, SHA-1, SHA-256, SHA-512 (their ratios name the CPU's crypto instructions). */
export async function cryptoRates() {
  const s = globalThis.crypto && crypto.subtle
  if (!s) return null
  try {
    const data = new Uint8Array(1 << 21)
    const key = await s.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt'])
    const rate = async (f) => {
      const a = []
      const t00 = performance.now()
      await f()
      while (a.length < 5 && performance.now() - t00 < 600) {
        const t = performance.now()
        let n = 0
        do {
          await f()
          n++
        } while (performance.now() - t < 12)
        a.push(Math.round((n * 2.097152e3) / (performance.now() - t)))
      }
      return a
    }
    const out = {
      mb_per_s: {
        aes_gcm: await rate(() => s.encrypt({ name: 'AES-GCM', iv: new Uint8Array(12) }, key, data)),
        sha1: await rate(() => s.digest('SHA-1', data)),
        sha256: await rate(() => s.digest('SHA-256', data)),
        sha512: await rate(() => s.digest('SHA-512', data)),
      },
    }
    return out
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

/** Chrome's built-in AI: availability() of each API, which depends on the OS, GPU memory and free disk space. Never downloads. */
export async function aiAvailability() {
  const out = {}
  const orTimeout = (p, ms) => Promise.race([p, new Promise((r) => setTimeout(() => r('timeout'), ms))])
  const calls = {
    LanguageModel: [{}],
    Summarizer: [{}],
    Writer: [{}],
    Rewriter: [{}],
    Proofreader: [{}],
    LanguageDetector: [{}],
    Translator: [{ sourceLanguage: 'en', targetLanguage: 'es' }],
  }
  for (const [k, [o]] of Object.entries(calls)) {
    const A = window[k]
    out[k] =
      A && A.availability
        ? await orTimeout(
            Promise.resolve()
              .then(() => A.availability(o))
              .catch((e) => String(e.name)),
            2000,
          )
        : null
  }
  const S = window.SpeechRecognition || window.webkitSpeechRecognition
  out.speech_local =
    S && S.available
      ? await orTimeout(
          Promise.resolve()
            .then(() => S.available({ langs: ['en-US'], processLocally: true }))
            .catch((e) => String(e.name)),
          2000,
        )
      : null
  return out
}
