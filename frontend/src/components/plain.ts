// Server texts as the UI shows them: what applies and why, without the engine's patch names and numbers (those stay
// in the API's JSON, the logs and the build manifests).
const RULES: [RegExp, string][] = [
  [/\s*\([^()]*\bpatch(?:es)?\b[^()]*\)/gi, ''], // "(LDS patch)", "(patch 0028)", "(patches 0056 and 0116)"
  [/\bLDS-patched\b/g, 'LDS'],
  [/,? patches \d{4}\s*[-–]\s*\d{4}/g, ''], // a build's series range
  [/\b(?:LDS |Chromium |WebKit )?patch(?:es)? (?:(?:mac|win)-)?\d{4}(?:\s*(?:[-–,/]|and)\s*(?:(?:mac|win)-)?\d{4})*'s\b/gi, "the LDS build's"],
  [/\b(?:LDS |Chromium |WebKit )?patch(?:es)? (?:(?:mac|win)-)?\d{4}(?:\s*(?:[-–,/]|and)\s*(?:(?:mac|win)-)?\d{4})*/gi, 'the LDS build'],
  [/\bLDS patch(?:es)?\b/g, 'the LDS build'],
  [/ {2,}/g, ' '],
  [/ ([,.;:)])/g, '$1'],
]

export function plain(text: string): string {
  let s = text
  for (const [re, to] of RULES) s = s.replace(re, to)
  return s.trim()
}

// The keys of API answers whose texts are explanations for people (never values a form sends back).
const TEXT_KEYS = new Set(['reason', 'alternative', 'hint', 'problem', 'why', 'status_reason', 'caveat', 'detail'])

/** Deep copy of an API answer with its explanation texts made plain. */
export function plainTexts<T>(v: T, key = ''): T {
  if (typeof v === 'string') return (TEXT_KEYS.has(key) ? plain(v) : v) as T
  if (Array.isArray(v)) return v.map((x) => plainTexts(x, key)) as T
  if (v && typeof v === 'object') {
    const out: Record<string, unknown> = {}
    for (const [k, x] of Object.entries(v)) out[k] = plainTexts(x, k)
    return out as T
  }
  return v
}
