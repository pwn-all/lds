// Static mode (GitHub Pages, any static host, file://): everything stays in the browser. Server mode: the page came
// from lds-capture's own server (server/server.py), which writes <meta name="lds-capture-server" content="{json}">
// into it; no request is made to find out.
export interface ServerInfo {
  /** the network echo (TLS ClientHello, HTTP/2, header order, SYN): its URL, also in <meta name="lds-echo"> */
  echo: string | null
  /** the server's own STUN responder, "stun:host:port" */
  stun: string | null
  /** the server takes runs with a token (POST ./api/submit) */
  submit: boolean
  /** p0f answers on the server */
  p0f: boolean
  /** the server stores every capture (--autosave): the page captures on open, saves and says so in a banner */
  autosave: boolean
}
export type Mode = { mode: 'static'; server: null } | { mode: 'server'; server: ServerInfo }

type MetaSource = Pick<Document, 'querySelector'>
const HTTPS = /^https:\/\/[A-Za-z0-9.-]+(:\d{1,5})?\/[A-Za-z0-9/_.-]*$/
const STUN = /^stun:[A-Za-z0-9.-]+:\d{1,5}$/

export function detectMode(doc: MetaSource = document): Mode {
  const raw = doc.querySelector<HTMLMetaElement>('meta[name="lds-capture-server"]')?.content
  if (!raw) return { mode: 'static', server: null }
  let v: Record<string, unknown>
  try {
    v = JSON.parse(raw) as Record<string, unknown>
  } catch {
    return { mode: 'static', server: null }
  }
  if (!v || typeof v !== 'object') return { mode: 'static', server: null }
  return {
    mode: 'server',
    server: {
      echo: typeof v.echo === 'string' && HTTPS.test(v.echo) ? v.echo : null,
      stun: typeof v.stun === 'string' && STUN.test(v.stun) ? v.stun : null,
      submit: v.submit === true,
      p0f: v.p0f === true,
      autosave: v.autosave === true,
    },
  }
}
