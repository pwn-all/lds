"""Built-in UDP through a profile's SOCKS5 proxy (UDP ASSOCIATE, RFC 1928).

Two front-ends share one core: each local UDP socket (source address and port) gets its own association,
like a NAT mapping, so replies find their way back; idle associations are closed.

* TunUdpRelay — OS isolation: the namespace routes everything to a tun device owned by the profile's user;
  TCP never gets there (Chromium uses the profile's gateway on loopback, nftables resets other TCP).
  Only IPv4 is routed into the namespace.
* LoopbackUdpRelay — proxy mode with an LDS-patched Chromium (--lds-udp-relay): WebRTC's UDP sockets send
  SOCKS5-framed datagrams to the profile's runtime on loopback (native/chromium, patch 0003); a WebKit Device Lab
  session's ICE agents do the same (native/webkit 0009, lds.devicelab.tls). Without an association to open
  (`open_session` None: HTTP(S), SOCKS4(a), SSH, SOCKS5 without UDP) it is "resolve only": WebRTC names are
  resolved through the proxy and every datagram is dropped, whatever the browser's settings. With `open_tcp` (a
  WebKit session's route) it also answers a "TCP to an address" request (WebKit 0082, mac 0037: TURN over TCP and
  TLS) with a loopback port whose one connection goes there through the profile's network, on any proxy kind, and
  with `open_tls` a "TLS to an address as a name" request (WebKit 0083: TURN over TLS on GTK and Windows) whose port
  carries the plaintext of the route's TLS connection there (the session's Safari model).
* UdpForward — one loopback port to one destination: a WebKit session's TLS proxy sends its QUIC (HTTP/3) to an
  origin through it, so it leaves through the profile's SOCKS5 relay (lds.runtime.tls_proxy).

Where the network itself carries UDP (direct, or a socket made in the session's network namespace), a flow's
"association" is a plain UDP socket of its own (PlainUdpSession), as a NAT mapping would be.

Both drop datagrams to loopback, link-local and private destinations (Settings → Network,
block_local_destinations): through the proxy they would reach its local network, or this host for a proxy here.
With `ports` (WEB_PORTS: the network check found the proxy relays UDP to 80/443 only) datagrams to other ports are
dropped here, counted as `blocked_port`, instead of waiting at the proxy for a reply that never comes.

With a StunPlan (the profile's webrtc_no_udp "exit_ip") a page's STUN Binding request to a server
(no USERNAME or MESSAGE-INTEGRITY: never an ICE check to a peer) gets an answer however much UDP the proxy carries, its
transaction's retransmissions taking the next tier: 1, the server itself through the proxy (where the proxy carries that
port); 2, a STUN server on a port it carries (StunPlan.servers, Settings → Network), through the same association: the
engine gets that server's real mapped address, from the address of the server it asked; 3, an answer made here with the
session's exit IP (its exit check) and a port that stays the socket's (a tier-2 answer's port where one came).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import ipaddress
import os
import re
import secrets
import socket
import ssl
import struct
import sys
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from lds.core.errors import LdsError
from lds.core.logging import get_logger
from lds.core.tls import client_context
from lds.network import blocklist
from lds.network.gateway import is_local_destination, peer_is_this_user, udp_port_is_this_user
from lds.network.proxies.dialers import Dialer, DialError, encode_socks5_addr, relay
from lds.network.proxies.socks5_udp import Socks5UdpSession, parse_udp_header

log = get_logger(__name__)

_TUNSETIFF = 0x400454CA
_IFF_TUN = 0x0001
_IFF_NO_PI = 0x1000
_RETRY_AFTER_S = 5.0  # a failed association drops that socket's datagrams for a while instead of redialing each
WEB_PORTS = frozenset({80, 443})
WARM_NAMES = ("stun.l.google.com",)  # LoopbackUdpRelay._warm


def open_tun(name: str) -> int:
    """Attach to an existing tun device (lds-helper creates it in the namespace, owned by this user)."""
    import fcntl  # Linux's tun device only: the module itself imports on every host

    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        fcntl.ioctl(fd, _TUNSETIFF, struct.pack("16sH", name.encode(), _IFF_TUN | _IFF_NO_PI))
    except OSError:
        os.close(fd)
        raise
    return fd


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    total: int = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def parse_ipv4_udp(pkt: bytes) -> tuple[str, int, str, int, bytes] | None:
    """(src, sport, dst, dport, payload) of an unfragmented IPv4/UDP packet; None for anything else."""
    if len(pkt) < 28 or pkt[0] >> 4 != 4 or pkt[9] != 17:
        return None
    ihl = (pkt[0] & 0x0F) * 4
    (total,) = struct.unpack("!H", pkt[2:4])
    (frag,) = struct.unpack("!H", pkt[6:8])
    if ihl < 20 or frag & 0x3FFF or total > len(pkt) or total < ihl + 8:  # MF flag or an offset: a fragment
        return None
    sport, dport, ulen = struct.unpack("!HHH", pkt[ihl : ihl + 6])
    if ulen < 8 or ihl + ulen > total:
        return None
    return socket.inet_ntoa(pkt[12:16]), sport, socket.inet_ntoa(pkt[16:20]), dport, pkt[ihl + 8 : ihl + ulen]


def build_ipv4_udp(src: str, sport: int, dst: str, dport: int, payload: bytes) -> bytes:
    s, d = socket.inet_aton(src), socket.inet_aton(dst)
    ulen = 8 + len(payload)
    pseudo = s + d + struct.pack("!BBHHHHH", 0, 17, ulen, sport, dport, ulen, 0)
    udp = struct.pack("!HHHH", sport, dport, ulen, _checksum(pseudo + payload) or 0xFFFF) + payload
    hdr = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + ulen, 0, 0x4000, 64, 17, 0, s, d)
    return hdr[:10] + struct.pack("!H", _checksum(hdr)) + hdr[12:] + udp


_BROADCAST = ipaddress.IPv4Address("255.255.255.255")


def _local_only(dst: str) -> bool:
    """Multicast (mDNS, SSDP), broadcast and 0.0.0.0/8 stay on this machine instead of going to the proxy."""
    try:
        a = ipaddress.ip_address(dst)
    except ValueError:
        return False  # a name: the proxy resolves it
    return a.is_multicast or a.is_unspecified or (a.version == 4 and (a.packed[0] == 0 or a == _BROADCAST))


class _PlainProto(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[str, int, bytes]] = asyncio.Queue(256)

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if not self.queue.full():
            self.queue.put_nowait((str(addr[0]), int(addr[1]), data))


def _bind_apple_udp(sock: socket.socket) -> None:
    """Bind a WebKit relay's direct socket in the Apple ephemeral range, including in a network namespace."""
    if hasattr(socket, "SOL_IP") and sys.platform.startswith("linux"):
        try:
            # Linux 6.3 IP_LOCAL_PORT_RANGE. The option only narrows the namespace's range.
            sock.setsockopt(socket.SOL_IP, getattr(socket, "IP_LOCAL_PORT_RANGE", 51), struct.pack("=HH", 49152, 65535))
            sock.bind(("", 0))
        except OSError:
            pass
        else:
            if sock.getsockname()[1] < 49152:
                raise OSError(errno.EADDRNOTAVAIL, "UDP port outside the requested range")
            return
    for _ in range(64):
        try:
            sock.bind(("", 49152 + secrets.randbelow(16384)))
        except OSError as error:
            if error.errno not in (errno.EADDRINUSE, errno.EACCES):
                raise
        else:
            return
    raise OSError(errno.EADDRINUSE, "no available UDP port in the requested range")


class PlainUdpSession:
    """A flow's UDP socket on a network that carries UDP itself: Socks5UdpSession's interface without a proxy. Only
    IPv4 address destinations are sent (shortcut: IPv6 destinations are dropped, as in a namespace; add a v6 socket
    if a direct network ever needs them); a name never resolves here."""

    def __init__(self, transport: asyncio.DatagramTransport, proto: _PlainProto) -> None:
        self._transport, self._proto = transport, proto

    @classmethod
    async def open(cls, sock: socket.socket | None = None, *, apple: bool = False) -> PlainUdpSession:
        """`sock`: a UDP socket made elsewhere (in the session's network namespace); else one of this host."""
        loop = asyncio.get_running_loop()
        if apple:
            sock = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                _bind_apple_udp(sock)
            except OSError:
                sock.close()
                raise
        if sock is None:
            # a client socket of the direct network (as a browser's), bound to no particular interface
            transport, proto = await loop.create_datagram_endpoint(_PlainProto, local_addr=("0.0.0.0", 0))  # noqa: S104
        else:
            sock.setblocking(False)
            transport, proto = await loop.create_datagram_endpoint(_PlainProto, sock=sock)
        return cls(transport, proto)

    def send(self, host: str, port: int, payload: bytes) -> None:
        try:
            if ipaddress.ip_address(host).version != 4:
                return
        except ValueError:
            return
        self._transport.sendto(payload, (host, port))

    async def recv(self, timeout: float = 5) -> tuple[str, int, bytes]:
        try:
            return await asyncio.wait_for(self._proto.queue.get(), timeout)
        except TimeoutError:
            raise DialError("udp_timeout", "no UDP reply") from None

    async def close(self) -> None:
        self._transport.close()


OpenSession = Callable[[], Awaitable[Socks5UdpSession | PlainUdpSession]]
Resolve = Callable[[str], Awaitable[list[str]]]
# a TCP connection to (host, port) through the profile's network (the route's gateway), for the TCP requests
OpenTcp = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
# a TLS connection to (host, port) as a name through it, its plaintext (lds.runtime.tls_proxy.stream.open_tls)
OpenTls = Callable[[str, int, str], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
TCP_ACCEPT_S = 30.0  # a TCP request's loopback port waits this long for its one connection
TCP_DIAL_S = 20.0
Key = tuple[str, int]


async def _dns_tcp(dialer: Dialer, server: str, query: bytes) -> bytes:
    host, _, port = server.rpartition(":") if server.count(":") == 1 else (server, "", "")
    r, w = await dialer.open_tcp(host or server, int(port or 53))
    try:
        w.write(struct.pack("!H", len(query)) + query)
        await w.drain()
        (size,) = struct.unpack("!H", await asyncio.wait_for(r.readexactly(2), 8))
        return await asyncio.wait_for(r.readexactly(size), 8)
    finally:
        w.close()


async def _dns_https(dialer: Dialer, url: str, query: bytes, ssl_ctx: ssl.SSLContext | None) -> bytes:
    """DNS over HTTPS (RFC 8484, POST) through the proxy: port 443 passes where providers block 53. `url` may be a
    template in Chromium's form (".../dns-query{?dns}"): POST needs no variable."""
    u = urllib.parse.urlsplit(url.split("{", 1)[0])
    host = u.hostname or ""
    r, w = await dialer.open_tcp(host, u.port or 443)
    try:
        if ssl_ctx is None:
            ssl_ctx = client_context()
            # some front ends answer 406 without ALPN; some DoH servers refuse HTTP/1.1 (Quad9: 505)
            ssl_ctx.set_alpn_protocols(["h2", "http/1.1"])
        await w.start_tls(ssl_ctx, server_hostname=host)
        tls = w.get_extra_info("ssl_object")
        if tls is not None and tls.selected_alpn_protocol() == "h2":
            return await asyncio.wait_for(_doh_h2(r, w, host, u.path or "/dns-query", query), 8)
        w.write(
            (
                f"POST {u.path or '/dns-query'} HTTP/1.1\r\nHost: {host}\r\n"
                "Content-Type: application/dns-message\r\nAccept: application/dns-message\r\n"
                f"Content-Length: {len(query)}\r\nConnection: close\r\n\r\n"
            ).encode()
            + query
        )
        await w.drain()
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 8)
        if head.split(b" ", 2)[1:2] != [b"200"]:
            raise LdsError("doh_failed", head.split(b"\r\n", 1)[0].decode(errors="replace"))
        m = re.search(rb"(?im)^content-length:\s*(\d+)", head)
        return await asyncio.wait_for(r.readexactly(int(m.group(1))) if m else r.read(65535), 8)
    finally:
        w.close()


async def _doh_h2(r: asyncio.StreamReader, w: asyncio.StreamWriter, host: str, path: str, query: bytes) -> bytes:
    """The RFC 8484 POST of _dns_https over HTTP/2 (h2, as the TLS proxy's): the answer's body."""
    import h2.config
    import h2.connection
    import h2.events
    import h2.exceptions

    conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding="utf-8"))
    conn.initiate_connection()
    sid = conn.get_next_available_stream_id()
    conn.send_headers(sid, [(":method", "POST"), (":scheme", "https"), (":authority", host), (":path", path),
                            ("content-type", "application/dns-message"), ("accept", "application/dns-message"),
                            ("content-length", str(len(query)))])  # fmt: skip
    conn.send_data(sid, query, end_stream=True)
    status, body = "", b""
    try:
        while True:
            w.write(conn.data_to_send())
            await w.drain()
            data = await r.read(65535)
            if not data:
                raise LdsError("doh_failed", "the DoH server closed the connection")
            for ev in conn.receive_data(data):
                if isinstance(ev, h2.events.ResponseReceived) and ev.stream_id == sid:
                    status = str(dict(ev.headers).get(":status", ""))
                elif isinstance(ev, h2.events.DataReceived) and ev.stream_id == sid:
                    body += ev.data
                    conn.acknowledge_received_data(ev.flow_controlled_length, sid)
                    if len(body) > 65535:  # no DNS message is larger
                        raise LdsError("doh_failed", "the DoH answer is too large")
                elif isinstance(ev, h2.events.StreamEnded) and ev.stream_id == sid:
                    if status != "200":
                        raise LdsError("doh_failed", f"HTTP/2 {status or 'without a status'}")
                    return body
                elif isinstance(ev, h2.events.StreamReset | h2.events.ConnectionTerminated):
                    raise LdsError("doh_failed", f"the DoH server ended the stream ({type(ev).__name__})")
    except h2.exceptions.H2Error as e:
        raise LdsError("doh_failed", f"HTTP/2: {e}"[:200]) from e


AAAA = 28  # the DNS type of IPv6 addresses
# what one resolver's failure raises (resolve_one): the next one is asked
DNS_ERRORS = (LdsError, OSError, TimeoutError, asyncio.IncompleteReadError, ValueError, struct.error)


async def resolve_one(
    dialer: Dialer, server: str, name: str, ssl_ctx: ssl.SSLContext | None = None, qtype: int = 1
) -> list[str]:
    """IPv4 addresses of `name` (IPv6 with `qtype` AAAA) from one resolver through the profile's network: "ip" or
    "ip:port" (DNS over TCP, which some proxies refuse: some allow no port 53) or "https://..." (DoH,
    HTTP/2 or HTTP/1.1); raises one of DNS_ERRORS when it gives no answer."""
    from lds.network.manager import dns_answers, dns_query

    qid, query = dns_query(name, qtype)
    if server.startswith("https://"):
        answer = await _dns_https(dialer, server, query, ssl_ctx)
    else:
        answer = await _dns_tcp(dialer, server, query)
    return [a for a in dns_answers(answer, qid) if ipaddress.ip_address(a).version == (6 if qtype == AAAA else 4)]


async def resolve_through_proxy(
    dialer: Dialer, servers: list[str], name: str, ssl_ctx: ssl.SSLContext | None = None, qtype: int = 1
) -> list[str]:
    """IPv4 addresses of `name` (IPv6 with `qtype` AAAA) from the first of `servers` that answers through the
    profile's proxy (resolve_one)."""
    for server in servers:
        with contextlib.suppress(*DNS_ERRORS):
            return await resolve_one(dialer, server, name, ssl_ctx, qtype)
    return []


STUN_COOKIE = b"\x21\x12\xa4\x42"
_STUN_AUTH = {0x0006, 0x0008, 0x001C}  # USERNAME, MESSAGE-INTEGRITY(-SHA256): an ICE check to a peer carries them
_DIRECT_TRIES = 2  # a STUN server the proxy may carry gets the first send and one retransmission (Chrome's RTO 250 ms)
_STUN_KEEP = 512  # transactions and sockets remembered for the tiers


def stun_binding(payload: bytes) -> bytes | None:
    """The transaction ID of an RFC 5389 Binding request to a STUN server; None for any other datagram (an ICE
    connectivity check or consent check to a peer carries USERNAME and MESSAGE-INTEGRITY)."""
    if len(payload) < 20 or payload[:2] != b"\x00\x01" or payload[4:8] != STUN_COOKIE:
        return None
    if 20 + int.from_bytes(payload[2:4], "big") != len(payload):
        return None
    pos = 20
    while pos + 4 <= len(payload):
        attr, size = struct.unpack("!HH", payload[pos : pos + 4])
        if attr in _STUN_AUTH:
            return None
        pos += 4 + size + (-size % 4)
    return payload[8:20]


def stun_answer(tid: bytes, ip: str, port: int) -> bytes:
    """A Binding success response with XOR-MAPPED-ADDRESS `ip`:`port` (IPv4), as a STUN server sends."""
    x = bytes(a ^ b for a, b in zip(socket.inet_aton(ip), STUN_COOKIE, strict=True))
    attr = struct.pack("!HHBBH", 0x0020, 8, 0, 1, port ^ 0x2112) + x
    return struct.pack("!HH", 0x0101, len(attr)) + STUN_COOKIE + tid + attr


def _mapped_port(reply: bytes) -> int | None:
    """The XOR-MAPPED-ADDRESS port of a Binding success response (None without one)."""
    from lds.network.manager import stun_mapped

    with contextlib.suppress(LdsError, ValueError):
        return stun_mapped(reply, reply[8:20])[1]
    return None


@dataclass
class StunPlan:
    """What the relay does with a page's STUN Binding requests the proxy does not carry (module docstring): `servers`
    ("host:port" on a port the proxy carries, tier 2, `resolve` finds them through the proxy) and `exit_ip` (tier 3;
    None: no tier 3). `delay`: a tier-3 answer waits as long as a round trip through a proxy would."""

    exit_ip: str | None = None
    servers: list[str] = field(default_factory=list)
    resolve: Resolve | None = None
    delay: float = field(default_factory=lambda: 0.06 + secrets.randbelow(90) / 1000)


@dataclass
class _Flow:
    pending: list[tuple[str, int, bytes]] = field(default_factory=list)
    session: Socks5UdpSession | PlainUdpSession | None = None
    task: asyncio.Task[None] | None = None
    last: float = field(default_factory=time.monotonic)
    dead_until: float = 0.0


class _UdpFlows:
    """Associations per local socket; front-ends call submit() and implement _deliver().

    `open_session` None: no association is ever opened ("resolve only"); datagrams are counted as `blocked`.
    """

    def __init__(
        self,
        open_session: OpenSession | None,
        *,
        max_flows: int = 128,
        idle_s: float = 120,
        block_local: bool = True,
        resolvers: frozenset[str] = frozenset(),
        ports: frozenset[int] = frozenset(),
        stun: StunPlan | None = None,
    ) -> None:
        self._open = open_session
        self.stun = stun
        self._stun_servers: list[tuple[str, int]] | None = None  # tier 2's, once resolved
        self._stun_task: asyncio.Task[None] | None = None
        self._stun_tries: dict[bytes, int] = {}  # transaction ID -> sends so far
        self._stun_asked: dict[bytes, tuple[str, int]] = {}  # tier 2: transaction ID -> the server the page asked
        self._stun_ports: dict[Key, int] = {}  # a tier-2 mapping or the socket's own port for tier 3
        self.max_flows = max_flows
        self.idle_s = idle_s
        self.block_local = block_local
        self.resolvers = resolvers  # DNS servers the user configured: port 53 to them passes block_local
        self.ports = ports  # empty: every port
        self._flows: dict[Key, _Flow] = {}
        self.stats: dict[str, Any] = {
            "opened": 0,
            "failed": 0,
            "datagrams_up": 0,
            "datagrams_down": 0,
            "dropped": 0,
            "blocked": 0,  # resolve only: datagrams the proxy cannot carry; and names of the block lists
            "blocked_local": 0,  # datagrams to loopback, link-local or private destinations
            "blocked_port": 0,  # datagrams to a port the proxy does not relay (`ports`)
            "last_error": None,
            # STUN Binding requests answered per tier (StunPlan): by the server asked, by a server on a port the
            # proxy carries, here with the exit IP
            "stun_tier1": 0,
            "stun_tier2": 0,
            "stun_tier3": 0,
        }

    def snapshot(self) -> dict[str, Any]:
        return dict(
            self.stats,
            mode="resolve_only" if self._open is None else "web_ports" if self.ports else "relay",
            ports=sorted(self.ports) or None,
            block_local=self.block_local,
            flows=sum(1 for f in self._flows.values() if f.session is not None),
            stun=None if self.stun is None else {"servers": self.stun.servers, "exit_ip": bool(self.stun.exit_ip)},
        )

    def _deliver(self, key: Key, host: str, port: int, payload: bytes) -> bool:
        raise NotImplementedError

    async def _close_flows(self) -> None:
        tasks = [f.task for f in self._flows.values() if f.task is not None]
        if self._stun_task is not None:
            tasks.append(self._stun_task)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._flows.clear()

    def _stun(self, key: Key, dst: str, dport: int, payload: bytes, tid: bytes) -> tuple[str, int] | None:
        """Where a STUN Binding request goes (StunPlan): the destination to send it to (the server asked, or tier 2's),
        or None (answered here, waiting for tier 2's servers, or nowhere to go)."""
        assert self.stun is not None
        tries = self._stun_tries.pop(tid, 0)
        self._stun_tries[tid] = tries + 1  # newest last: the oldest are forgotten first
        while len(self._stun_tries) > _STUN_KEEP:
            self._stun_tries.pop(next(iter(self._stun_tries)))
        carried = self._open is not None and (not self.ports or dport in self.ports)
        if carried and tries < _DIRECT_TRIES:
            return dst, dport  # tier 1: the proxy may carry it
        tries -= _DIRECT_TRIES if carried else 0
        if self._open is not None and self.stun.servers:
            if self._stun_servers is None:  # resolved once, through the proxy; this send waits for it
                if self._stun_task is None:
                    self._stun_task = asyncio.create_task(self._resolve_stun())
                self._stun_task.add_done_callback(lambda t: t.cancelled() or self.submit(key, dst, dport, payload))
                self._stun_tries[tid] -= 1
                return None
            if tries < len(self._stun_servers):  # each retransmission asks the next server
                to = self._stun_servers[(hash((dst, dport)) + tries) % len(self._stun_servers)]
                self._stun_asked[tid] = (dst, dport)
                while len(self._stun_asked) > _STUN_KEEP:
                    self._stun_asked.pop(next(iter(self._stun_asked)))
                return to
        if self.stun.exit_ip and ":" not in dst:  # tier 3 (an IPv6 socket's server: an IPv4 exit maps none)
            # A port-preserving NAT unless an actual mapping is already known.
            port = self._stun_ports.setdefault(key, key[1])
            while len(self._stun_ports) > _STUN_KEEP:
                self._stun_ports.pop(next(iter(self._stun_ports)))
            self.stats["stun_tier3"] += 1
            reply = stun_answer(tid, self.stun.exit_ip, port)
            asyncio.get_running_loop().call_later(self.stun.delay, self._deliver, key, dst, dport, reply)
            return None
        return dst, dport  # nothing else to try: as without a plan

    def _prefetch_stun(self) -> None:
        """Tier 2's servers resolved when the relay starts, before a page asks (a page's ICE waits for no lookup)."""
        if self.stun is not None and self.stun.servers and self._open is not None and self._stun_task is None:
            self._stun_task = asyncio.create_task(self._resolve_stun())

    async def _resolve_stun(self) -> None:
        """Tier 2's servers as addresses, on a port the proxy carries and not local, all looked up at once."""
        assert self.stun is not None
        stun = self.stun

        async def one(server: str) -> tuple[str, int] | None:
            host, _, port = server.rpartition(":")
            if not host or not port.isdigit() or (self.ports and int(port) not in self.ports):
                return None
            try:
                addresses = [str(ipaddress.IPv4Address(host))]
            except ValueError:
                addresses = []
                with contextlib.suppress(*DNS_ERRORS):
                    addresses = await stun.resolve(host) if stun.resolve else []
            if not addresses or (self.block_local and is_local_destination(addresses[0])):
                return None
            return addresses[0], int(port)

        found: list[tuple[str, int]] = []
        try:
            found = [x for x in await asyncio.gather(*(one(s) for s in stun.servers)) if x is not None]
        finally:  # set even when it fails: the requests waiting for it go on to tier 3
            self._stun_servers = found

    def _stun_reply(self, key: Key, host: str, port: int, payload: bytes) -> tuple[str, int]:
        """A STUN response's source as the engine must see it: tier 2's, the server the page asked."""
        if len(payload) < 20 or payload[0] != 0x01 or payload[4:8] != STUN_COOKIE:
            return host, port
        tid = payload[8:20]
        asked = self._stun_asked.get(tid)
        if asked is not None and (host, port) in (self._stun_servers or ()):
            if (mapped := _mapped_port(payload)) is not None:
                self._stun_ports[key] = mapped  # tier 3 on this socket then answers with the same port
            self.stats["stun_tier2"] += 1
            return asked
        if tid in self._stun_tries:
            self.stats["stun_tier1"] += 1
        return host, port

    def submit(self, key: Key, dst: str, dport: int, payload: bytes) -> None:
        if _local_only(dst):
            self.stats["dropped"] += 1
            return
        if self.stun is not None and (tid := stun_binding(payload)) is not None:
            to = self._stun(key, dst, dport, payload, tid)
            if to is None:
                return
            dst, dport = to
        if self._open is None:
            self.stats["blocked"] += 1
            return
        if self.ports and dport not in self.ports:
            self.stats["blocked_port"] += 1
            return
        if self.block_local and is_local_destination(dst) and not (dport == 53 and dst in self.resolvers):
            self.stats["blocked_local"] += 1
            return
        now = time.monotonic()
        flow = self._flows.get(key)
        if flow is not None and flow.dead_until and now >= flow.dead_until:
            del self._flows[key]
            flow = None
        if flow is None:
            if len(self._flows) >= self.max_flows:
                oldest = min(self._flows, key=lambda k: self._flows[k].last)
                old = self._flows.pop(oldest)
                if old.task is not None:
                    old.task.cancel()
            flow = self._flows[key] = _Flow()
            flow.task = asyncio.create_task(self._run(key, flow))
        if flow.dead_until:
            self.stats["dropped"] += 1
            return
        flow.last = now
        self.stats["datagrams_up"] += 1
        if flow.session is not None:
            flow.session.send(dst, dport, payload)
        elif len(flow.pending) < 32:
            flow.pending.append((dst, dport, payload))
        else:
            self.stats["dropped"] += 1

    async def _run(self, key: Key, flow: _Flow) -> None:
        assert self._open is not None  # submit() opens no flow without it
        try:
            flow.session = await self._open()
        except (LdsError, OSError) as e:
            self.stats["failed"] += 1
            self.stats["last_error"] = e.message if isinstance(e, LdsError) else str(e)
            log.info("udp_association_failed", error=self.stats["last_error"])
            flow.pending.clear()
            flow.dead_until = time.monotonic() + _RETRY_AFTER_S
            return
        self.stats["opened"] += 1
        answered = False
        try:
            for item in flow.pending:
                flow.session.send(*item)
            flow.pending.clear()
            while True:
                try:
                    host, port, payload = await flow.session.recv(timeout=self.idle_s)
                except DialError as e:  # nothing for idle_s, a malformed datagram, or the proxy ended it
                    if e.code == "udp_closed":  # RFC 1928: the next datagram opens a new association
                        self.stats["last_error"] = e.message
                        if not answered:  # a proxy that ends every association at once: back off, as after a failure
                            self.stats["failed"] += 1
                            log.info("udp_association_failed", error=e.message)
                            flow.dead_until = time.monotonic() + _RETRY_AFTER_S
                        break
                    if time.monotonic() - flow.last >= self.idle_s:
                        break
                    continue
                answered = True
                if self.stun is not None:
                    host, port = self._stun_reply(key, host, port, payload)
                if not self._deliver(key, host, port, payload):
                    self.stats["dropped"] += 1
                    continue
                flow.last = time.monotonic()
                self.stats["datagrams_down"] += 1
        finally:
            if self._flows.get(key) is flow and not flow.dead_until:  # a backed-off flow stays to drop datagrams
                del self._flows[key]
            session, flow.session = flow.session, None
            await session.close()


class TunUdpRelay(_UdpFlows):
    def __init__(self, fd: int, open_session: OpenSession, **kw: Any) -> None:
        super().__init__(open_session, **kw)
        self.fd = fd  # owned: closed by stop()

    def start(self) -> None:
        asyncio.get_running_loop().add_reader(self.fd, self._readable)
        self._prefetch_stun()

    async def stop(self) -> None:
        asyncio.get_running_loop().remove_reader(self.fd)
        await self._close_flows()
        os.close(self.fd)

    def _readable(self) -> None:
        for _ in range(64):  # bounded batch per wakeup
            try:
                pkt = os.read(self.fd, 65535)
            except BlockingIOError:
                return
            except OSError as e:
                self.stats["last_error"] = f"tun: {e}"
                return
            parsed = parse_ipv4_udp(pkt)
            if parsed is None:
                self.stats["dropped"] += 1
                continue
            src, sport, dst, dport, payload = parsed
            self.submit((src, sport), dst, dport, payload)

    def _deliver(self, key: Key, host: str, port: int, payload: bytes) -> bool:
        try:
            pkt = build_ipv4_udp(host, port, key[0], key[1], payload)
        except OSError:  # a reply from a non-IPv4 source: the namespace has no IPv6
            return False
        with contextlib.suppress(BlockingIOError):  # tun queue full: drop, as a router would
            os.write(self.fd, pkt)
        return True


class _LoopbackProto(asyncio.DatagramProtocol):
    def __init__(self, relay: LoopbackUdpRelay) -> None:
        self.relay = relay

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.relay._datagram(data, (addr[0], addr[1]))


class LoopbackUdpRelay(_UdpFlows):
    """SOCKS5 UDP endpoint of the profile on 127.0.0.1 and [::1] (same port), for Chromium's WebRTC sockets.

    Chromium cannot authenticate to it, so, as the TCP gateway does, it serves only sockets of this user.
    shortcut: the owner is checked when a sender port is first seen; a port reused by another user within
    the idle window rides the existing association — check per datagram if that ever matters.
    """

    def __init__(
        self,
        open_session: OpenSession | None,
        resolve: Resolve | None = None,
        blocked: frozenset[str] = frozenset(),
        open_tcp: OpenTcp | None = None,
        open_tls: OpenTls | None = None,
        resolve6: Resolve | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(open_session, **kw)
        self.blocked = blocked  # the profile's tracker block lists, as the TCP gateway's: QUIC must not get around them
        self._open_tcp, self._open_tls = open_tcp, open_tls
        self.port = 0
        self._transports: dict[int, asyncio.DatagramTransport] = {}
        self._resolve = resolve
        self._resolve6 = resolve6  # AAAA (Chromium 0117: its IPv6 port's lookups); without it they get no address
        self._names: dict[tuple[str, int], tuple[float, list[str]]] = {}  # (name, DNS type) -> (expires, addresses)
        self._tasks: set[asyncio.Task[None]] = set()
        self.stats["refused"] = 0
        self.stats["resolved"] = 0
        self.stats.update(tcp_opened=0, tcp_failed=0, tcp_refused=0)
        self._tcp_bytes = [0, 0]  # the TCP requests' connections, up and down, counted as they pipe

    def snapshot(self) -> dict[str, Any]:
        return {**super().snapshot(), "tcp_bytes_up": self._tcp_bytes[0], "tcp_bytes_down": self._tcp_bytes[1]}

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        t4, _ = await loop.create_datagram_endpoint(lambda: _LoopbackProto(self), local_addr=("127.0.0.1", 0))
        self.port = t4.get_extra_info("sockname")[1]
        self._transports[socket.AF_INET] = t4
        with contextlib.suppress(OSError):  # no IPv6 loopback: IPv6 WebRTC sockets then get no UDP at all
            t6, _ = await loop.create_datagram_endpoint(lambda: _LoopbackProto(self), local_addr=("::1", self.port))
            self._transports[socket.AF_INET6] = t6
        self._prefetch_stun()
        self._warm()
        return self.port

    async def stop(self) -> None:
        for t in self._transports.values():
            t.close()
        for task in list(self._tasks):
            task.cancel()
        await self._close_flows()

    def _datagram(self, data: bytes, key: Key) -> None:
        if key not in self._flows and not udp_port_is_this_user(key[1]):
            self.stats["refused"] += 1
            return
        if data[:4] == b"\x00\x00\xfe\x03" and len(data) > 5:  # name resolution request (patch 0003)
            try:
                name = data[5 : 5 + data[4]].decode("ascii")  # Chromium sends names in punycode
            except UnicodeDecodeError:
                self.stats["dropped"] += 1
                return
            if self.blocked and blocklist.matches(name, self.blocked):  # no address: QUIC fails as TCP is refused
                self.stats["blocked"] += 1
                self._reply([], key)
                return
            # the request's port field: 28 (AAAA) for an IPv6 port's lookup (Chromium 0117), else A
            qtype = AAAA if data[5 + data[4] : 7 + data[4]] == AAAA.to_bytes(2, "big") else 1
            task = asyncio.create_task(self._answer(name, key, qtype))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return
        # TCP to an address (WebKit 0082, mac 0037): \0\0\xfd and its SOCKS5 address; TLS to it as a name (0083):
        # \0\0\xfc, the address, the name's length and the name (ASCII)
        if data[:3] in (b"\x00\x00\xfd", b"\x00\x00\xfc"):
            try:
                host, port, rest = parse_udp_header(b"\x00\x00\x00" + data[3:])
                tls_name = None
                if data[2] == 0xFC:
                    if not rest or not rest[0] or len(rest) != 1 + rest[0]:
                        raise DialError("bad_request", "no TLS name")
                    tls_name = rest[1:].decode("ascii")
            except (DialError, UnicodeDecodeError):
                self.stats["dropped"] += 1
                return
            task = asyncio.create_task(self._tcp(host, port, key, tls_name))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return
        try:
            host, port, payload = parse_udp_header(data)
        except DialError:
            self.stats["dropped"] += 1
            return
        if self.blocked and blocklist.matches(host, self.blocked):  # a name in the SOCKS5 header (IPs never match)
            self.stats["blocked"] += 1
            return
        self.submit(key, host, port, payload)

    async def _answer(self, name: str, key: Key, qtype: int = 1) -> None:
        cached = self._names.get((name, qtype))
        if cached and (cached[0] > time.monotonic() or cached[1]):
            self._reply(cached[1], key)  # an expired answer still goes out at once; a fresh one replaces it after
            if cached[0] > time.monotonic():
                return
        addresses = await self._lookup(name, qtype)
        if not (cached and cached[1]):
            self._reply(addresses, key)

    async def _lookup(self, name: str, qtype: int = 1) -> list[str]:
        """`name`'s addresses through the proxy, cached (a failure briefly: retried soon)."""
        resolve = self._resolve6 if qtype == AAAA else self._resolve
        addresses = await resolve(name) if resolve else []
        self._names[(name, qtype)] = (time.monotonic() + (300 if addresses else 5), addresses)
        self.stats["resolved"] += 1
        return addresses

    def _warm(self) -> None:
        """With a StunPlan, the STUN server most pages ask (Google's) resolved when the relay starts: a page's
        first ICE gathering waits for no lookup through the proxy (about a second, the time some pages give it)."""
        if self.stun is None or self._resolve is None:
            return
        for name in WARM_NAMES:
            task = asyncio.create_task(self._lookup(name))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _reply(self, addresses: list[str], key: Key) -> None:
        packed = [ipaddress.ip_address(a).packed for a in addresses[:16]]
        reply = (
            b"\x00\x00\xfe" + bytes([len(packed)]) + b"".join((b"\x01" if len(p) == 4 else b"\x04") + p for p in packed)
        )
        self._send(reply, key)

    def _send(self, datagram: bytes, key: Key) -> None:
        t = self._transports.get(socket.AF_INET6 if ":" in key[0] else socket.AF_INET)
        if t is not None:
            t.sendto(datagram, key)

    async def _tcp(self, host: str, port: int, key: Key, tls_name: str | None = None) -> None:
        """The answer to a TCP request: \\0\\0\\xfd, a SOCKS5 reply code (0: done) and a port on 127.0.0.1 that takes
        one connection of this user within TCP_ACCEPT_S and joins it to `host`:`port` through the profile's network
        (`open_tcp`: the route's gateway, with its block lists, local-destination rule and the network's DNS). The
        connection is made when the browser's socket connects: a refused or unreachable destination closes it. No
        `open_tcp` (Chromium's relay: its TCP takes the proxy itself) or a blocked name: code 2, no port. With
        `tls_name` (\\0\\0\\xfc) the port carries the plaintext of `open_tls`'s connection there as that name: a failed
        handshake (a wrong certificate) closes it as an unreachable destination."""
        kind = b"\x00\x00\xfc" if tls_name else b"\x00\x00\xfd"
        if (
            self._open_tcp is None
            or (tls_name and self._open_tls is None)
            or (self.blocked and blocklist.matches(host, self.blocked))
        ):
            self.stats["tcp_refused"] += 1
            self._send(kind + b"\x02\x00\x00", key)
            return
        open_tcp, open_tls, accepted = self._open_tcp, self._open_tls, asyncio.Event()

        async def joined(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            peer = writer.get_extra_info("peername")
            if accepted.is_set() or not peer or not peer_is_this_user(peer[1], server_port):
                writer.close()
                return
            accepted.set()
            server.close()  # one connection per request
            if (task := asyncio.current_task()) is not None:  # stop() ends it with the relay
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            dial = open_tls(host, port, tls_name) if tls_name and open_tls else open_tcp(host, port)
            try:
                ur, uw = await asyncio.wait_for(dial, TCP_DIAL_S)
            except (DialError, OSError, TimeoutError) as e:
                self.stats["tcp_failed"] += 1
                why = e.message if isinstance(e, DialError) else e or "timeout"
                self.stats["last_error"] = f"{'TLS' if tls_name else 'TCP'} {why}"
                writer.close()
                return
            self.stats["tcp_opened"] += 1
            await relay(reader, writer, ur, uw, self._tcp_bytes)

        server = await asyncio.start_server(joined, "127.0.0.1", 0)
        server_port = server.sockets[0].getsockname()[1]
        self._send(kind + b"\x00" + struct.pack("!H", server_port), key)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(accepted.wait(), TCP_ACCEPT_S)
        server.close()

    def _deliver(self, key: Key, host: str, port: int, payload: bytes) -> bool:
        t = self._transports.get(socket.AF_INET6 if ":" in key[0] else socket.AF_INET)
        if t is None:
            return False
        t.sendto(b"\x00\x00\x00" + encode_socks5_addr(host, port) + payload, key)
        return True


class _ForwardProto(asyncio.DatagramProtocol):
    def __init__(self, forward: UdpForward) -> None:
        self.forward = forward

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.forward._datagram(data, (addr[0], addr[1]))


class UdpForward(_UdpFlows):
    """A UDP port on 127.0.0.1 whose datagrams go to the one destination `dst`:`dport` through the flows'
    associations (one per local sender), and whose replies from it come back: a WebKit session's QUIC to an origin
    through the profile's SOCKS5 relay (lds.runtime.tls_proxy). Only this user's sockets are served."""

    def __init__(self, open_session: OpenSession, dst: str, dport: int, **kw: Any) -> None:
        super().__init__(open_session, **kw)
        self.dst, self.dport, self.port = dst, dport, 0
        self._transport: asyncio.DatagramTransport | None = None

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _ForwardProto(self), local_addr=("127.0.0.1", 0)
        )
        self.port = self._transport.get_extra_info("sockname")[1]
        return self.port

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
        await self._close_flows()

    def _datagram(self, data: bytes, key: Key) -> None:
        if key not in self._flows and not udp_port_is_this_user(key[1]):
            self.stats["dropped"] += 1
            return
        self.submit(key, self.dst, self.dport, data)

    def _deliver(self, key: Key, host: str, port: int, payload: bytes) -> bool:
        if self._transport is None or (host, port) != (self.dst, self.dport):
            return False
        self._transport.sendto(payload, key)
        return True
