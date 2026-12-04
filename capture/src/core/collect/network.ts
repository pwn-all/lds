// Collector 1.11.0: the browser's network fingerprint as a server echo saw it. A capture server that runs an echo puts
// <meta name="lds-echo" content="https://..."> into the page; the page fetches it three times and splits the JSON:
// {http_version, tls, http2, http1, tcp, quic}. 1.11.1: the first answer brings the Alt-Svc; a browser tries QUIC for
// the second request while that request still goes over the HTTP/2 connection it has, so the QUIC Initial may reach
// the echo after it answered: the third request, 1.5 s later, finds it.
import { none, perRun, probe } from './catalog'
import type { Probe } from './catalog'
import type { Json } from '../types'

type Echo = Record<string, Json>
const NO_ECHO = 'no network echo on this capture server'

const echo = perRun(async (): Promise<Echo[] | null> => {
  const url = document.querySelector<HTMLMetaElement>('meta[name="lds-echo"]')?.content
  if (!url) return null
  const get = async () => (await fetch(url, { cache: 'no-store', mode: 'cors', credentials: 'omit' })).json() as Promise<Echo>
  const wait = () => new Promise((r) => setTimeout(r, 1500))
  const first = await get()
  await wait()
  const second = await get().catch(() => ({}))
  await wait()
  return [first, second, await get().catch(() => ({}))]
})

const part = (pick: (answers: Echo[]) => Json | undefined) => async () => {
  const answers = await echo()
  if (!answers) return none('unavailable', NO_ECHO)
  const v = pick(answers)
  return v === null || v === undefined ? none('unavailable', 'the echo returned nothing for it') : v
}
const sub = (o: Json | undefined, k: string) => (o && typeof o === 'object' && !Array.isArray(o) ? o[k] : undefined)

export type NetworkName = 'tls_hello' | 'http2' | 'http_headers' | 'tcp_syn' | 'quic_hello'

export function probes(): Record<NetworkName, Probe> {
  const src = 'fetch(<meta name="lds-echo">) three times'
  return {
    tls_hello: probe(src, part(([a]) => a?.tls), 'api', 15000),
    http2: probe(src, part(([a]) => a?.http2), 'api', 15000),
    http_headers: probe(src, part(([a]) => {
      const headers = sub(a?.http2, 'headers') ?? sub(a?.http1, 'headers')
      return headers === undefined || headers === null ? null : { http_version: a?.http_version ?? null, headers }
    }), 'api', 15000),
    tcp_syn: probe(src, part(([a]) => a?.tcp), 'api', 15000),
    quic_hello: probe(src, part((answers) => answers.map((a) => a.quic).reverse().find((q) => q !== null && q !== undefined)), 'api', 15000),
  }
}
