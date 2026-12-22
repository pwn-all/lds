// Shared by the deep probes. Plain JavaScript: they ask for APIs that lib.dom does not declare; index.ts types them.

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
export const errText = (e) => (e && e.name ? `${e.name}: ${e.message}` : String(e)).slice(0, 300)
export const tryv = (f) => {
  try {
    return f()
  } catch (e) {
    return { error: errText(e) }
  }
}
/** The promise, or a rejection after `ms`. */
export function limit(p, ms) {
  let t
  return Promise.race([p, new Promise((_, no) => (t = setTimeout(() => no(new Error('timeout')), ms)))]).finally(() => clearTimeout(t))
}
/** Run `fn` with a deadline: its value, or {error}. */
export const guard = (fn, ms) =>
  limit(Promise.resolve().then(fn), ms).then(
    (v) => (v === undefined ? null : v),
    (e) => ({ error: errText(e) }),
  )

export function b64(u8) {
  let s = ''
  for (let i = 0; i < u8.length; i += 4096) s += String.fromCharCode(...u8.subarray(i, i + 4096))
  return btoa(s)
}
export const hex = (b) => [...new Uint8Array(b)].map((v) => v.toString(16).padStart(2, '0')).join('')
/** FNV-1a of a text's UTF-16 units. */
export function fnv(s) {
  let h = 0x811c9dc5
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 0x01000193)
  return (h >>> 0).toString(16).padStart(8, '0')
}
/** Bytes or a text, compressed where the browser can: {gzip} or {base64} (bytes) or {text}. */
export async function packed(data) {
  if (typeof CompressionStream !== 'function') return typeof data === 'string' ? { text: data } : { base64: b64(data) }
  const z = new Blob([data]).stream().pipeThrough(new CompressionStream('gzip'))
  return { gzip: b64(new Uint8Array(await new Response(z).arrayBuffer())) }
}
/** Run a function's own text in a worker (it posts one message) and give its answer. */
export async function inWorker(body, ms) {
  const url = URL.createObjectURL(new Blob([`(${body})()`], { type: 'text/javascript' }))
  let w
  try {
    w = new Worker(url)
    return await limit(
      new Promise((ok, no) => {
        w.onmessage = (e) => ok(e.data)
        w.onerror = (e) => no(new Error(e.message || 'the worker failed'))
      }),
      ms,
    )
  } finally {
    if (w) w.terminate()
    URL.revokeObjectURL(url)
  }
}
