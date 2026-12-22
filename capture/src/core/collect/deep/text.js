// Fonts and language data: which font files answer, which languages the system can hyphenate.
import { guard } from './util.js'

/** Text metrics that tell which font file answers: per family [width, ascent, descent, left, right, font ascent, font descent], generic
 *  families over 13 sizes (tracking, optical size, hinted advances), one letter per script (the fallback font). */
export async function fontMetrics(
  families = [
    'Arial',
    'Helvetica',
    'Helvetica Neue',
    'Times New Roman',
    'Courier New',
    'Georgia',
    'Verdana',
    'Tahoma',
    'Segoe UI',
    'Calibri',
    'Consolas',
    'Menlo',
    'Monaco',
    'Roboto',
    'Noto Sans',
    'Noto Serif',
    'Droid Sans Mono',
    'Google Sans',
    'SamsungOne',
    'SamsungSans',
    'MiSans',
    'OPPOSans',
    'HarmonyOS Sans',
    'DejaVu Sans',
    'Liberation Sans',
    'Ubuntu',
    'Cantarell',
    'PingFang SC',
    'Hiragino Sans',
    'Yu Gothic',
    'Malgun Gothic',
  ],
) {
  try {
    const g = document.createElement('canvas').getContext('2d')
    if (!g) return null
    const T = 'Hamburgefonstiv 0123 AVToWa'
    const r = (v) => (typeof v === 'number' ? Math.round(v * 1e4) / 1e4 : null)
    const m = (font, t) => {
      g.font = font
      const x = g.measureText(t)
      return [
        x.width,
        x.actualBoundingBoxAscent,
        x.actualBoundingBoxDescent,
        x.actualBoundingBoxLeft,
        x.actualBoundingBoxRight,
        x.fontBoundingBoxAscent,
        x.fontBoundingBoxDescent,
      ].map(r)
    }
    const G = [
      'serif',
      'sans-serif',
      'monospace',
      'system-ui',
      'cursive',
      'fantasy',
      'math',
      'emoji',
      'ui-serif',
      'ui-sans-serif',
      'ui-monospace',
      'ui-rounded',
      '-apple-system',
      'BlinkMacSystemFont',
    ]
    const base = JSON.stringify(m('40px monospace', T)),
      base2 = JSON.stringify(m('40px serif', T))
    const fam = {}
    for (const f of families) {
      const a = m(`40px "${f}", monospace`, T),
        b = m(`40px "${f}", serif`, T)
      if (JSON.stringify(a) !== base || JSON.stringify(b) !== base2) fam[f] = a
    }
    const sizes = {}
    for (const f of G) sizes[f] = [9, 10, 11, 12, 13, 14, 16, 18, 20, 24, 32, 48, 96].map((s) => m(`${s}px ${f}`, T)[0])
    const weights = {}
    for (const f of ['sans-serif', 'system-ui']) weights[f] = [100, 200, 300, 400, 500, 600, 700, 800, 900].map((w) => m(`${w} 40px ${f}`, T)[0])
    const scripts = {}
    for (const ch of 'A\u03a9\u0416\u0531\u10d0\u05d0\u0639\u0710\u0780\u07ca\u0915\u0995\u0a15\u0a95\u0b15\u0b95\u0c15\u0c95\u0d15\u0d9a\u0e01\u0e81\u0f40\u1000\u1780\u1820\u12a0\u13a0\u1401\ud55c\u3042\u30a2\u6f22\ua000\ua984\u2d30\u2211\u2695\u2801\u{1f600}\u{1fae9}\u{1f6d8}\u{10d50}\u{10fffd}')
      scripts[ch.codePointAt(0).toString(16)] = m('40px sans-serif', ch)
    return { families: fam, sizes, weights, scripts }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

const HYPH = {
  en: 'incomprehensibilities',
  'en-GB': 'incomprehensibilities',
  de: 'Geschwindigkeitsbegrenzung',
  fr: 'anticonstitutionnellement',
  es: 'electroencefalografista',
  it: 'precipitevolissimevolmente',
  pt: 'inconstitucionalissimamente',
  nl: 'aansprakelijkheidsverzekering',
  sv: 'realisationsvinstbeskattning',
  nb: 'menneskerettighetsorganisasjon',
  da: 'arbejdsmarkedsuddannelserne',
  fi: 'epäjärjestelmällistyttämättömyydellänsä',
  pl: 'konstantynopolitańczykowianeczka',
  cs: 'nejneobhospodařovávatelnějšími',
  hu: 'megszentségteleníthetetlenségeskedéseitekért',
  tr: 'muvaffakiyetsizleştiricileştiriveremeyebileceklerimizdenmişsinizcesine',
  ru: 'достопримечательность',
  uk: 'дихлордифенілтрихлорметилметан',
  bg: 'непротивоконституционствувателствувайте',
  el: 'ηλεκτροεγκεφαλογράφημα',
  hr: 'prijestolonasljednikovičičinima',
  sk: 'najneobhospodarovateľnejšieho',
  sl: 'starocerkvenoslovanščina',
  ca: 'anticonstitucionalment',
  la: 'honorificabilitudinitatibus',
  hi: 'किंकर्तव्यविमूढ़ताओं',
  ta: 'பல்கலைக்கழகங்களிலிருந்து',
  hy: 'ինքնաբավականություններով',
  cy: 'llanfairpwllgwyngyllgogerychwyrndrobwll',
  und: 'incomprehensibilities',
}

const WIDTHS = [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16] // characters
/** Offsets in the element's text at which a new line starts. */
function lineStarts(d) {
  const t = d.firstChild,
    r = document.createRange()
  const at = []
  let top = null
  for (let i = 0; i < t.length; i++) {
    r.setStart(t, i)
    r.setEnd(t, i + 1)
    const b = r.getBoundingClientRect()
    if (b.width === 0 && b.height === 0) continue // a combining mark
    if (top !== null && b.top > top + 1) at.push(i)
    top = b.top
  }
  return at
}

/** Where `hyphens: auto` breaks one long word per language: the system's dictionaries, or the browser's own. */
export function hyphenation() {
  return guard(() => {
    const host = document.createElement('div')
    const hs = host.style
    hs.position = 'absolute'
    hs.left = '-9999px'
    hs.top = '0'
    hs.width = '7ch'
    hs.font = '16px monospace'
    hs.lineHeight = '20px'
    hs.overflowWrap = 'normal'
    hs.wordBreak = 'normal'
    hs.whiteSpace = 'normal'
    document.body.append(host)
    const out = {
      property: CSS.supports('hyphens', 'auto') ? 'hyphens' : CSS.supports('-webkit-hyphens', 'auto') ? '-webkit-hyphens' : null,
      breaks: {},
      points: {},
    }
    try {
      // a line breaks at the last point that fits: together, lines of many widths show nearly every point. All are laid
      // out at once.
      const words = Object.entries(HYPH).map(([lang, word]) => {
        const lines = WIDTHS.map((ch) => {
          const d = document.createElement('div')
          d.lang = lang
          if (ch !== 7) d.style.width = `${ch}ch` // 7 is the box's own
          d.style.setProperty('hyphens', 'auto')
          d.style.setProperty('-webkit-hyphens', 'auto')
          d.textContent = word
          return d
        })
        host.append(...lines)
        return [lang, lines]
      })
      for (const [lang, lines] of words) {
        const at = lines.map(lineStarts)
        out.breaks[lang] = at[WIDTHS.indexOf(7)] // [] = no dictionary for this language (one overflowing line)
        out.points[lang] = [...new Set(at.flat())].sort((a, b) => a - b)
      }
      // the limits and the hyphen the engine draws
      const d = document.createElement('div')
      d.lang = 'en'
      d.style.setProperty('hyphens', 'auto')
      d.style.setProperty('-webkit-hyphens', 'auto')
      d.textContent = 'ab\u00ADcd\u00ADef\u00ADgh\u00ADij\u00ADkl'
      host.append(d)
      out.soft_hyphen_lines = Math.round(d.getBoundingClientRect().height / 20)
      d.remove()
    } finally {
      host.remove()
    }
    return out
  }, 12000)
}
