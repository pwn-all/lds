import { errText, none, ok, once, probe, withTimeout } from './catalog'
import type { CollectOptions, Probes } from './catalog'
import { FONT_CANDIDATES, probeFonts } from '../fontCandidates'
import type { LocalFont } from '../fontCandidates'
import type { Json } from '../types'

interface FontScan {
  method: 'local_font_access' | 'probe'
  families: string[]
  faces: Json[] | null
  /** The candidates a page finds by name. Beside a Local Font Access list too: a list leaves out names that work
   *  (Windows lists Segoe UI Semibold as a style of Segoe UI; a Mac lists neither Courier nor Times). */
  named: string[]
  lfa: 'used' | 'denied' | 'unavailable' | 'not_requested' | 'failed'
  note: string
}

const PROBE_NOTE =
  'canvas probe of a fixed candidate list: fonts outside the list are not seen, and a system may substitute a ' +
  'metric-compatible font (e.g. Liberation Sans for Arial on Linux)'

// The permission prompt waits for the user; every fonts probe reads this one settled scan, so they stay consistent.
const LFA_WAIT_MS = 60000
// Font files hashed for the manifest: a desktop has a few hundred, some of them tens of MB.
const HASH_BUDGET_MS = 120000
const PROBE_TIMEOUT_MS = LFA_WAIT_MS + HASH_BUDGET_MS + 60000

/** SHA-256 hex of each face's file (FontData.blob()), within the time budget; null for a face left unhashed. */
async function fileHashes(fonts: LocalFont[]): Promise<(string | null)[]> {
  const end = Date.now() + HASH_BUDGET_MS
  const out: (string | null)[] = []
  for (const f of fonts) {
    if (!f.blob || !globalThis.crypto?.subtle || Date.now() > end) {
      out.push(null)
      continue
    }
    try {
      const d = await crypto.subtle.digest('SHA-256', await (await f.blob()).arrayBuffer())
      out.push([...new Uint8Array(d)].map((v) => v.toString(16).padStart(2, '0')).join(''))
    } catch {
      out.push(null)
    }
  }
  return out
}

async function scan(opts: CollectOptions): Promise<FontScan> {
  let lfa: FontScan['lfa'] = 'not_requested'
  let note = ''
  if (opts.localFonts) {
    let answered = false
    try {
      const fonts = (await withTimeout(opts.localFonts.finally(() => (answered = true)), LFA_WAIT_MS)) as LocalFont[]
      // Chrome answers an empty list when the site's font permission is blocked: that is a refusal, not a machine without fonts
      if (!fonts.length) throw new DOMException('queryLocalFonts() gave an empty list', 'NotAllowedError')
      const sha = await fileHashes(fonts)
      const faces = fonts.map((f, i) => ({ family: f.family, style: f.style, postscript_name: f.postscriptName, sha256: sha[i] ?? null }))
      const families = [...new Set(fonts.map((f) => f.family))].sort()
      const left = sha.filter((h) => h === null).length
      return { method: 'local_font_access', families, faces, named: await probeFonts(), lfa: 'used', note: left ? `${left} font files not hashed` : '' }
    } catch (e) {
      // SecurityError: no user activation and no granted permission; nobody refused anything.
      const name = e instanceof DOMException ? e.name : ''
      lfa = name === 'NotAllowedError' ? 'denied' : name === 'SecurityError' || !answered ? 'unavailable' : 'failed'
      note = answered
        ? `Local Font Access ${lfa}: ${errText(e)}; fell back to the probe`
        : `Local Font Access was not answered within ${LFA_WAIT_MS / 1000} s; fell back to the probe`
    }
  }
  const named = await probeFonts()
  return { method: 'probe', families: named, faces: null, named, lfa, note }
}

// One letter of each script (and emoji): whether the browser has a font for it, in its default fonts and fallback.
export const SCRIPTS: Record<string, string> = {
  latin: 'A', greek: 'Ω', cyrillic: 'Ж', armenian: 'Ա', georgian: 'ა', hebrew: 'א', arabic: 'ع', syriac: 'ܐ',
  thaana: 'ހ', nko: 'ߊ', devanagari: 'क', bengali: 'ক', gurmukhi: 'ਕ', gujarati: 'ક', oriya: 'କ', tamil: 'க',
  telugu: 'క', kannada: 'ಕ', malayalam: 'ക', sinhala: 'ක', thai: 'ก', lao: 'ກ', tibetan: 'ཀ', myanmar: 'က',
  khmer: 'ក', mongolian: 'ᠠ', ethiopic: 'አ', cherokee: 'Ꭰ', canadian: 'ᐁ', hangul: '한', hiragana: 'あ',
  katakana: 'ア', han: '漢', yi: 'ꀀ', javanese: 'ꦄ', tifinagh: 'ⴰ', math: '∑', symbols: '⚕', braille: '⠁',
}
const MISSING = '\u{10FFFD}' // a private-use code point no font has: the .notdef box

/** The pixels of `text` at 20px on a fresh 2D canvas, as a string, and whether any pixel is coloured. */
function render(text: string, family: string): [string, boolean] {
  const c = document.createElement('canvas')
  c.width = 32
  c.height = 32
  const g = c.getContext('2d', { willReadFrequently: true })
  if (!g) throw new Error('no 2D canvas context')
  g.font = `20px ${family}`
  g.textBaseline = 'middle'
  g.fillStyle = '#000'
  g.fillText(text, 2, 16)
  const d = g.getImageData(0, 0, 32, 32).data
  let color = false
  for (let i = 0; i < d.length; i += 4) if (d[i] !== d[i + 1] || d[i + 1] !== d[i + 2]) color = true
  return [Array.from(d, (v) => v.toString(36)).join(''), color]
}

/** Per script: true when its letter draws a glyph (not the .notdef box); emoji: 'color', 'mono' or 'none'. */
export function coverage(): Json {
  const box = render(MISSING, 'sans-serif')[0]
  const out: Record<string, Json> = {}
  for (const [script, ch] of Object.entries(SCRIPTS)) out[script] = render(ch, 'sans-serif')[0] !== box
  const [emoji, color] = render('\u{1F600}', 'sans-serif')
  out.emoji = emoji === box ? 'none' : color ? 'color' : 'mono'
  return out
}

// Font preferences: one text in each style, in an iframe whose body is 4000px wide over lines of words
const PREFERENCES: Record<string, string> = {
  default: '', apple: 'font:-apple-system-body', serif: 'font-family:serif', sans: 'font-family:sans-serif',
  mono: 'font-family:monospace', min: 'font-size:1px', system: 'font-family:system-ui',
}

export const SYSTEM_KEYWORDS = ['caption', 'icon', 'menu', 'message-box', 'small-caption', 'status-bar'] as const

/** {keyword: {family, size}}: getComputedStyle of `font: <keyword>` (the first family unquoted, the size in CSS px):
 * Chrome on Windows gives menu, status-bar and small-caption the OS's fonts, the others Arial at 16px. */
export function systemKeywords(): Json {
  const s = document.createElement('span')
  document.body.append(s)
  try {
    const out: Record<string, Json> = {}
    for (const k of SYSTEM_KEYWORDS) {
      s.style.font = k
      const cs = getComputedStyle(s)
      const family = (cs.fontFamily.split(',')[0] ?? '').trim().replace(/^["']|["']$/g, '')
      out[k] = { family, size: parseFloat(cs.fontSize) }
    }
    return out
  } finally {
    s.remove()
  }
}

/** {style: width in CSS px} (Chromium's zoom 1/devicePixelRatio, WebKit's zoom reset). */
export function preferences(): Json {
  const f = document.createElement('iframe')
  f.style.cssText = 'position:absolute;left:-9999px;top:0;width:100px;height:100px;border:0;visibility:hidden'
  document.body.append(f)
  try {
    const w = f.contentWindow!
    const d = w.document
    d.open()
    d.write('<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body></body></html>')
    d.close()
    const b = d.body
    b.style.width = '4000px'
    b.style.setProperty('-webkit-text-size-adjust', 'none')
    b.style.setProperty('text-size-adjust', 'none')
    if ('chrome' in window || 'userAgentData' in navigator) b.style.setProperty('zoom', `${1 / w.devicePixelRatio}`)
    else if (/AppleWebKit/.test(navigator.userAgent)) b.style.setProperty('zoom', 'reset')
    const lines = d.createElement('div')
    lines.textContent = Array.from({ length: 200 }, () => 'word').join(' ')
    b.append(lines)
    const spans: Record<string, HTMLSpanElement> = {}
    for (const [k, css] of Object.entries(PREFERENCES)) {
      const s = d.createElement('span')
      s.textContent = 'mmMwWLliI0fiflO&1'
      s.style.cssText = `white-space:nowrap;${css}`
      spans[k] = s
      b.append(d.createElement('br'), s)
    }
    return Object.fromEntries(Object.entries(spans).map(([k, s]) => [k, s.getBoundingClientRect().width]))
  } finally {
    f.remove()
  }
}

export function probes(opts: CollectOptions): Probes<'fonts'> {
  const s = once(() => scan(opts))
  return {
    method: probe('queryLocalFonts() / canvas probe', async () => ok((await s()).method, (await s()).note), 'derived', PROBE_TIMEOUT_MS),
    complete: probe('queryLocalFonts()', async () => ok((await s()).method === 'local_font_access'), 'derived', PROBE_TIMEOUT_MS),
    families: probe('queryLocalFonts() / canvas probe', async () => {
      const r = await s()
      return r.method === 'local_font_access'
        ? ok(r.families, 'the families Local Font Access lists; by_name has the names a page can use besides', 'queryLocalFonts()', 'api')
        : ok(r.families, PROBE_NOTE, 'measureText width probe + FontFace local()', 'probe')
    }, 'api', PROBE_TIMEOUT_MS),
    faces: probe('queryLocalFonts(), FontData.blob() → SHA-256', async () => {
      const r = await s()
      if (r.faces) return ok(r.faces, r.note)
      if (r.lfa === 'denied') return none('denied', 'Local Font Access was refused')
      if (r.lfa === 'failed') return none('error', r.note)
      if (r.lfa === 'unavailable') return none('unavailable', r.note)
      return none('unavailable', 'needs Local Font Access (Chromium, secure context, user permission)')
    }, 'api', PROBE_TIMEOUT_MS),
    candidates: probe('FONT_CANDIDATES', async () => (await s(), FONT_CANDIDATES.length), 'probe', PROBE_TIMEOUT_MS),
    by_name: probe('measureText width probe + FontFace local()', async () => ok((await s()).named, PROBE_NOTE), 'probe', PROBE_TIMEOUT_MS),
    coverage: probe('canvas 2D: one letter per script and an emoji against the .notdef box', coverage, 'measurement'),
    preferences: probe("a text's width per default style", preferences, 'measurement'),
    system_keywords: probe('getComputedStyle of font: caption, icon, menu, message-box, small-caption, status-bar',
      systemKeywords),
  }
}
