// Network form state: every kind's section is kept while editing, only the matching one is sent.
import type {
  Network,
  NetworkBody,
  NetworkKind,
  OpenVpnSettings,
  ProxySettings,
  SshSettings,
  WireGuardSettings,
} from '../../api/types'
import { clone } from '../../util'

export type Section = 'proxy' | 'ssh' | 'wireguard' | 'openvpn'

export interface NetworkDraft {
  name: string
  kind: NetworkKind
  check_on_start: boolean
  dns_servers: string[]
  expected_exit_ipv4: string
  expected_exit_ipv6: string
  notes: string
  proxy: ProxySettings
  ssh: SshSettings
  wireguard: WireGuardSettings
  openvpn: OpenVpnSettings
}

export const KINDS: { kind: NetworkKind; label: string }[] = [
  { kind: 'direct', label: 'Direct (host network)' },
  { kind: 'http', label: 'HTTP proxy' },
  { kind: 'https', label: 'HTTPS proxy (TLS to the proxy)' },
  { kind: 'socks4', label: 'SOCKS4' },
  { kind: 'socks4a', label: 'SOCKS4a' },
  { kind: 'socks5', label: 'SOCKS5' },
  { kind: 'ssh', label: 'SSH tunnel (dynamic forwarding)' },
  { kind: 'wireguard', label: 'WireGuard / AmneziaWG' },
  { kind: 'openvpn', label: 'OpenVPN' },
]

export function sectionOf(kind: NetworkKind): Section | null {
  if (kind === 'direct') return null
  if (kind === 'ssh' || kind === 'wireguard' || kind === 'openvpn') return kind
  return 'proxy'
}

export function newPeer(): WireGuardSettings['peers'][number] {
  return { public_key: '', endpoint: null, allowed_ips: ['0.0.0.0/0', '::/0'], persistent_keepalive: null }
}

function emptyDraft(): NetworkDraft {
  return {
    name: '',
    kind: 'socks5',
    check_on_start: false,
    dns_servers: [],
    expected_exit_ipv4: '',
    expected_exit_ipv6: '',
    notes: '',
    proxy: { host: '', port: 1080, username: null, verify_tls: true, ca_file: null, udp_associate: false },
    ssh: { host: '', port: 22, username: '', auth: 'key', known_hosts: '', keepalive_s: 15 },
    wireguard: { addresses: [], dns: [], mtu: null, listen_port: null, peers: [newPeer()] },
    openvpn: { config: '', username: null, inline_refs: {}, remotes: [] },
  }
}

/** Secret references are server-managed: the form never shows or sends them. */
function withoutRefs<T>(v: T): T {
  if (Array.isArray(v)) return v.map(withoutRefs) as T
  if (v && typeof v === 'object') {
    return Object.fromEntries(
      Object.entries(v).filter(([k]) => !k.endsWith('_ref')).map(([k, x]) => [k, withoutRefs(x)]),
    ) as T
  }
  return v
}

export function draftFrom(n?: Network): NetworkDraft {
  const d = emptyDraft()
  if (!n) return d
  const c = clone(n.config)
  const sec = sectionOf(n.kind)
  const merged: NetworkDraft = {
    ...d,
    name: n.name,
    kind: n.kind,
    check_on_start: c.check_on_start ?? false,
    dns_servers: c.dns_servers ?? [],
    expected_exit_ipv4: c.expected_exit_ipv4 ?? '',
    expected_exit_ipv6: c.expected_exit_ipv6 ?? '',
    notes: n.notes,
  }
  if (sec && c[sec]) Object.assign(merged[sec], withoutRefs(c[sec]))
  return merged
}

/** Is a write-only secret stored for this dotted path (e.g. "ssh.private_key_ref")? */
export function hasStoredSecret(n: Network | undefined, path: string): boolean {
  let cur: unknown = n?.config
  for (const part of path.split('.')) cur = cur && typeof cur === 'object' ? (cur as Record<string, unknown>)[part] : undefined
  return typeof cur === 'string' && cur.length > 0
}

/** Drops "" values: empty secret inputs mean "keep the stored one", empty optional text means unset. */
function dropEmpty<T>(v: T): T {
  if (Array.isArray(v)) return v.map(dropEmpty) as T
  if (v && typeof v === 'object') {
    return Object.fromEntries(Object.entries(v).filter(([, x]) => x !== '').map(([k, x]) => [k, dropEmpty(x)])) as T
  }
  return v
}

export function toBody(d: NetworkDraft): NetworkBody {
  const body: NetworkBody = {
    name: d.name.trim(),
    kind: d.kind,
    check_on_start: d.check_on_start && !['direct', 'wireguard', 'openvpn'].includes(d.kind), // proxies and SSH only
    dns_servers: d.dns_servers,
    expected_exit_ipv4: d.expected_exit_ipv4.trim() || undefined,
    expected_exit_ipv6: d.expected_exit_ipv6.trim() || undefined,
    notes: d.notes,
  }
  const sec = sectionOf(d.kind)
  if (sec === 'ssh') {
    const ssh = dropEmpty(clone(d.ssh))
    if (ssh.auth !== 'password') delete ssh.password
    if (ssh.auth !== 'key') {
      delete ssh.private_key
      delete ssh.passphrase
    }
    body.ssh = ssh
  } else if (sec === 'proxy') body.proxy = dropEmpty(clone(d.proxy))
  else if (sec === 'wireguard') body.wireguard = dropEmpty(clone(d.wireguard))
  else if (sec === 'openvpn') body.openvpn = dropEmpty(clone(d.openvpn))
  return body
}
