// A status code as a label (design/SPEC.md §7.2): the leading all-caps or lower-case words ("_" → " ", lower-cased,
// first letter capitalised); the rest is kept but for patch references (plain). NOT IMPLEMENTED → Not implemented.
import { plain } from './plain'

const LABEL: Record<string, string> = { ok: 'OK', user_declared: 'User declared' }

export function humanise(s: string): string {
  if (LABEL[s]) return LABEL[s]
  const m = /^(?:[A-Z][A-Z0-9_]*(?: [A-Z][A-Z0-9_]*)*|[a-z][a-z0-9_]*)(?=$|[\s(,])/.exec(s)
  if (!m) return plain(s)
  const head = m[0].replace(/_/g, ' ').toLowerCase()
  return plain(head.charAt(0).toUpperCase() + head.slice(1) + s.slice(m[0].length))
}
