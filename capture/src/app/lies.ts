// Tampering checks in eleven realms (public/realm-probe.js in each): the page, four frames (about:blank, srcdoc, a
// sandboxed srcdoc frame, a frame in a frame), a worker a frame started, and dedicated (URL, blob:, nested), shared and
// service workers. A script that overrides an API has to reach every realm and hide in each; the probe reads how each
// API is defined and what each realm reports, and here the realms are compared.
import type { Json } from '../core/types'

export interface RealmResult {
  kind?: string
  flagged?: Record<string, string[]>
  checked?: number
  values?: Record<string, Json>
  instanceOwn?: string[]
  crossRealmText?: string[]
  cssMismatch?: string[]
  nested?: RealmResult
  error?: string
  ms?: number
}
export interface Lie {
  realm: string
  api: string
  flags: string[]
}
export interface LieSummary {
  realms: Record<string, RealmResult>
  /** every flagged API per realm, own instance properties and cross-realm toString differences */
  lies: Lie[]
  /** values that differ between realms: key -> realm -> value */
  differs: Record<string, Record<string, Json>>
  /** CSS media queries built from the JavaScript values that the CSS engine does not match */
  css: string[]
  /** realms that answered */
  answered: number
}

const MS = 6000
type ProbeFn = (opts?: Record<string, unknown>) => Promise<RealmResult>
type ProbeWindow = Window & { realmProbe?: ProbeFn; Worker: typeof Worker }

const probeUrl = () => new URL('./realm-probe.js', document.baseURI).href

function timeout<T>(p: Promise<T>, what: string, ms = MS): Promise<T> {
  return Promise.race([p, new Promise<T>((_, rej) => setTimeout(() => rej(new Error(`${what}: no answer in ${ms / 1000} s`)), ms))])
}

/** <script src=realm-probe.js> into a document (CSP-safe: same origin, no inline code). */
function load(doc: Document): Promise<void> {
  return new Promise((resolve, reject) => {
    const s = doc.createElement('script')
    s.src = probeUrl()
    s.onload = () => (s.remove(), resolve())
    s.onerror = () => (s.remove(), reject(new Error('realm-probe.js did not load')))
    ;(doc.head ?? doc.documentElement).append(s)
  })
}

async function inWindow(w: ProbeWindow, opts: Record<string, unknown> = {}): Promise<RealmResult> {
  if (!w.realmProbe) await load(w.document)
  try {
    return await w.realmProbe!(opts)
  } finally {
    delete w.realmProbe // the next run's global-key probes must not see it
  }
}

function frame(srcdoc?: string, parent: Document = document, sandbox?: string): Promise<HTMLIFrameElement> {
  return new Promise((resolve) => {
    const f = parent.createElement('iframe')
    if (sandbox !== undefined) f.setAttribute('sandbox', sandbox)
    f.className = 'realm-frame'
    f.setAttribute('aria-hidden', 'true')
    f.tabIndex = -1
    if (srcdoc === undefined) {
      parent.body.append(f)
      resolve(f) // about:blank is there at once
    } else {
      f.onload = () => resolve(f)
      f.srcdoc = srcdoc
      parent.body.append(f)
    }
  })
}

function viaWorker(w: Worker, opts: Record<string, unknown> = {}): Promise<RealmResult> {
  return new Promise<RealmResult>((resolve, reject) => {
    w.onmessage = (e: MessageEvent<RealmResult>) => resolve(e.data)
    w.onerror = (e) => (e.preventDefault(), reject(new Error(e.message || 'the worker failed')))
    w.postMessage(opts)
  }).finally(() => w.terminate())
}

async function shared(opts: Record<string, unknown>): Promise<RealmResult> {
  if (typeof SharedWorker !== 'function') throw new Error('SharedWorker is not exposed')
  const w = new SharedWorker(probeUrl(), { name: `realm-${Date.now()}-${Math.random()}` }) // a fresh one per run
  w.port.start()
  return new Promise<RealmResult>((resolve) => {
    w.port.onmessage = (e: MessageEvent<RealmResult>) => resolve(e.data)
    w.port.postMessage(opts)
  }).finally(() => w.port.close())
}

/** One service worker's answer. Each registration has a scope of its own: register() on the scope a run just
 *  unregistered can give back the worker the browser is about to stop, which never answers. */
let scopes = 0
async function serviceOnce(c: ServiceWorkerContainer, opts: Record<string, unknown>): Promise<RealmResult> {
  const reg = await c.register(probeUrl(), { scope: `./realm-probe-scope/${Date.now().toString(36)}-${scopes++}/` })
  try {
    const sw = reg.installing ?? reg.waiting ?? reg.active
    if (!sw) throw new Error('no service worker after register()')
    await new Promise<void>((resolve, reject) => {
      const check = () => {
        if (sw.state === 'activated') resolve()
        if (sw.state === 'redundant') reject(new Error('the service worker became redundant'))
      }
      sw.addEventListener('statechange', check)
      check()
    })
    const ch = new MessageChannel()
    return await new Promise<RealmResult>((resolve) => {
      ch.port1.onmessage = (e: MessageEvent<RealmResult>) => resolve(e.data)
      sw.postMessage(opts, [ch.port2])
    })
  } finally {
    void reg.unregister().catch(() => {})
  }
}

async function service(opts: Record<string, unknown>): Promise<RealmResult> {
  const c = navigator.serviceWorker as ServiceWorkerContainer | undefined
  if (!c) throw new Error(isSecureContext ? 'navigator.serviceWorker is not exposed' : 'service workers need a secure context')
  // a worker that does not answer in time is asked once more, as a new one
  return timeout(serviceOnce(c, opts), 'service').catch(() => serviceOnce(c, opts))
}

/** `net`: the server's ./api/net (server mode); each realm fetches it and reports the headers its request carried. */
export async function checkRealms(net?: string): Promise<LieSummary> {
  const url = probeUrl()
  const opts: Record<string, unknown> = net ? { net } : {}
  const realms: Record<string, RealmResult> = {}
  const step = async (name: string, f: () => Promise<RealmResult>, ms = MS) => {
    try {
      realms[name] = await timeout(f(), name, ms)
    } catch (e) {
      realms[name] = { error: e instanceof Error ? e.message : String(e) }
    }
  }
  await step('top', () => inWindow(window as unknown as ProbeWindow, opts))
  const blank = await frame()
  try {
    const fw = blank.contentWindow as unknown as ProbeWindow
    await step('frame', () => inWindow(fw, opts))
    await step('frame_nested', async () => {
      // Firefox resolves the nested frame's CSP 'self' against its parent's URL.
      // Give the parent the page URL after checking its initial about:blank realm.
      fw.document.open()
      fw.document.write('<!doctype html><body>')
      fw.document.close()
      const inner = await frame(undefined, fw.document)
      return inWindow(inner.contentWindow as unknown as ProbeWindow, opts)
    })
    await step('frame_worker', () => viaWorker(new fw.Worker(url), opts))
  } finally {
    blank.remove()
  }
  await step('frame_srcdoc', async () => {
    const f = await frame(`<!doctype html><script src="${url}"></script>`)
    try {
      return await inWindow(f.contentWindow as unknown as ProbeWindow, opts)
    } finally {
      f.remove()
    }
  })
  // a sandboxed frame (scripts, same origin): an override that skips sandboxed frames leaves their window values
  await step('frame_sandbox', async () => {
    const f = await frame(`<!doctype html><script src="${url}"></script>`, document, 'allow-scripts allow-same-origin')
    try {
      return await inWindow(f.contentWindow as unknown as ProbeWindow, opts)
    } finally {
      f.remove()
    }
  })
  let nested: RealmResult | undefined
  await step('dedicated', async () => {
    const r = await viaWorker(new Worker(url), { ...opts, nested: url })
    nested = r.nested
    delete r.nested
    return r
  })
  await step('dedicated_nested', async () => nested ?? { error: 'no nested worker' })
  await step('dedicated_blob', async () => {
    const blob = URL.createObjectURL(new Blob([await (await fetch(url)).text()], { type: 'text/javascript' }))
    try {
      return await viaWorker(new Worker(blob), opts)
    } finally {
      URL.revokeObjectURL(blob)
    }
  })
  await step('shared', () => shared(opts))
  await step('service', () => service(opts), 2 * MS + 1000)
  return summarizeRealms(realms)
}

/** Pure: lies and cross-realm differences of the realms' answers. */
export function summarizeRealms(realms: Record<string, RealmResult>): LieSummary {
  const lies: Lie[] = []
  const seen: Record<string, Record<string, Json>> = {}
  let css: string[] = []
  let answered = 0
  for (const [realm, r] of Object.entries(realms)) {
    if (r.error || !r.flagged) continue
    answered++
    for (const [api, flags] of Object.entries(r.flagged)) lies.push({ realm, api, flags })
    for (const p of r.instanceOwn ?? []) lies.push({ realm, api: p, flags: ['instance-own'] })
    for (const api of r.crossRealmText ?? []) lies.push({ realm, api, flags: ['toString-differs-across-realms'] })
    if (realm === 'top') css = r.cssMismatch ?? []
    for (const [k, v] of Object.entries(r.values ?? {})) (seen[k] ??= {})[realm] = v
  }
  const differs: LieSummary['differs'] = {}
  for (const [k, by] of Object.entries(seen)) {
    if (new Set(Object.values(by).map((v) => JSON.stringify(v))).size > 1) differs[k] = by
  }
  return { realms, lies, differs, css, answered }
}
