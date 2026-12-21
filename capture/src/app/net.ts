// The network side: what the page's own server saw (server mode: GET ./api/net) and the public address a STUN server
// sees through WebRTC (the server's own STUN responder, or a public one the visitor opted into in static mode).

export interface P0f {
  os: string | null
  flavor: string | null
  distance: number | null
  link: string | null
  uptime_min: number | null
  match_q: number | null
}
export interface ServerNet {
  ip: string
  http_version: string
  /** request headers in the order the browser sent them (the page server speaks HTTP/1.1) */
  headers: [string, string][]
  p0f: P0f | null
  p0f_note: string
}

export async function serverNet(): Promise<ServerNet> {
  const r = await fetch('./api/net', { cache: 'no-store', credentials: 'omit' })
  if (!r.ok) throw new Error(`the server answered HTTP ${r.status}`)
  return (await r.json()) as ServerNet
}

export interface StunResult {
  server: string
  /** public addresses the STUN server saw (srflx candidates) */
  public: string[]
  /** candidate types the browser gathered: host (mdns/ip), srflx, relay */
  types: string[]
  error: string
}

/** ICE gathering against one STUN server: its server-reflexive candidates carry the address it saw. */
export async function stun(server: string, ms = 6000): Promise<StunResult> {
  const out: StunResult = { server, public: [], types: [], error: '' }
  if (typeof RTCPeerConnection !== 'function') return { ...out, error: 'RTCPeerConnection is not exposed' }
  let pc: RTCPeerConnection | undefined
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    const peer = new RTCPeerConnection({ iceServers: [{ urls: server }] })
    pc = peer
    peer.createDataChannel('stun')
    await new Promise<void>((resolve, reject) => {
      peer.onicecandidate = (e) => {
        if (!e.candidate || e.candidate.candidate === '') return resolve()
        const parts = e.candidate.candidate.split(' ')
        const type = parts[parts.indexOf('typ') + 1] ?? '?'
        if (!out.types.includes(type)) out.types.push(type)
        if (type === 'srflx' && parts[4] && !out.public.includes(parts[4])) out.public.push(parts[4])
      }
      timer = setTimeout(resolve, ms)
      peer.createOffer().then((offer) => peer.setLocalDescription(offer)).catch(reject)
    })
  } catch (e) {
    out.error = e instanceof Error ? e.message : String(e)
  } finally {
    clearTimeout(timer)
    if (pc) {
      pc.onicecandidate = null
      pc.close()
    }
  }
  if (!out.public.length && !out.error) out.error = 'no answer from the STUN server (UDP blocked, or a browser setting hides it)'
  return out
}

/** A public STUN server for static mode's opt-in only (it sees the visitor's IP address). */
export const PUBLIC_STUN = 'stun:stun.cloudflare.com:3478'
