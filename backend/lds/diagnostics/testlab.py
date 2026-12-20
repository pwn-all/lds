"""Local test servers for network and WebRTC checks: TCP/UDP echo, HTTP(S) proxy, SOCKS5 (with UDP
ASSOCIATE), DNS (and a DNS leak beacon), IP echo, a TLS/HTTP2 fingerprint echo, STUN and SSH, and a relay that drops,
delays or refuses traffic in front of any of them (FaultRelay). Used by the test suite and by `lds testlab` for manual
checks.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import ipaddress
import json
import os
import socket
import ssl
import struct
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.network.proxies.dialers import encode_socks5_addr, read_socks5_addr, relay
from lds.network.proxies.socks5_udp import parse_udp_header


def self_signed(common_name: str = "localhost", ips: tuple[str, ...] = ()) -> tuple[bytes, bytes]:
    """EC P-256 cert for `common_name`, 127.0.0.1 and `ips` (SAN), valid 30 days."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(common_name)] + [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ("127.0.0.1", *ips)]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
    )


def server_ssl(cert_pem: bytes, key_pem: bytes) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "c.pem").write_bytes(cert_pem)
        (Path(d) / "k.pem").write_bytes(key_pem)
        ctx.load_cert_chain(Path(d) / "c.pem", Path(d) / "k.pem")
    return ctx


@dataclass
class Stats:
    tcp_connects: list[str] = field(default_factory=list)
    udp_datagrams: int = 0
    stun_from: list[tuple[str, int]] = field(default_factory=list)  # who asked the STUN server
    quic_from: list[tuple[str, int]] = field(default_factory=list)  # who sent the QUIC server a long-header packet
    udp_refused_ports: list[int] = field(default_factory=list)  # SOCKS5 UDP datagrams to ports the proxy does not relay
    udp_relay_ports: list[int] = field(default_factory=list)  # ports of the SOCKS5 UDP relays handed out
    dns_queries: list[str] = field(default_factory=list)
    dns_from: list[tuple[str, str]] = field(default_factory=list)  # (name, address of the resolver that asked)
    auth_failures: int = 0


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.handler(self, data, addr)


class FaultRelay:
    """A TCP and UDP forwarder from one loopback port to `target` that injects faults while traffic flows:

    * `delay`: seconds each TCP chunk and UDP datagram waits before it is forwarded, either way (order is kept);
    * `drop`: UDP datagrams are lost, new TCP connections are reset at once; `cut()` resets the established ones
      (a proxy that dies mid-stream);
    * `refuse(True)`: nothing listens on the port (TCP connect refused, UDP answered by ICMP port unreachable) until
      `refuse(False)` listens on the same port again.
    """

    def __init__(self, target: tuple[str, int], host: str = "127.0.0.1") -> None:
        self.target, self.host, self.port = target, host, 0
        self.delay = 0.0
        self.drop = False
        self.stats = {"tcp_accepted": 0, "tcp_reset": 0, "udp_forwarded": 0, "udp_dropped": 0}
        self._server: asyncio.Server | None = None
        self._udp: asyncio.DatagramTransport | None = None
        self._flows: dict[tuple[str, int], asyncio.DatagramTransport] = {}  # client -> its socket to the target
        self._conns: set[asyncio.StreamWriter] = set()

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        self._server = await asyncio.start_server(self._tcp, self.host, self.port)
        self.port = int(self._server.sockets[0].getsockname()[1])
        self._udp, _ = await loop.create_datagram_endpoint(
            lambda: _Udp(lambda _p, data, addr: self._later(self._up, data, addr)), local_addr=(self.host, self.port)
        )
        return self.port

    async def refuse(self, on: bool) -> None:
        if on:
            self.close(keep_conns=True)
            await asyncio.sleep(0.01)  # the transports close their sockets on the next loop iterations
        elif self._server is None:
            await self.start()

    def close(self, keep_conns: bool = False) -> None:
        if self._server is not None:
            self._server.close()
        for t in (self._udp, *self._flows.values()):
            if t is not None:
                t.close()
        self._server, self._udp = None, None
        self._flows.clear()
        if not keep_conns:
            self.cut()

    def cut(self) -> int:
        """Resets every established TCP connection, both sides; returns how many sockets were reset."""
        n = len(self._conns)
        for w in list(self._conns):
            self._reset(w)
        return n

    def _reset(self, w: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):  # SO_LINGER 0: the close sends RST, not FIN
            w.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        w.transport.abort()
        self._conns.discard(w)
        self.stats["tcp_reset"] += 1

    def _later(self, fn: Any, *args: Any) -> None:
        if self.drop:
            self.stats["udp_dropped"] += 1
        elif self.delay:
            asyncio.get_running_loop().call_later(self.delay, fn, *args)
        else:
            fn(*args)

    def _up(self, data: bytes, client: tuple[str, int]) -> None:
        t = self._flows.get(client)
        if t is None:
            task = asyncio.ensure_future(self._open_flow(client, data))
            task.add_done_callback(lambda f: f.cancelled() or f.exception())  # failing to open: a lost datagram
            return
        t.sendto(data)
        self.stats["udp_forwarded"] += 1

    async def _open_flow(self, client: tuple[str, int], first: bytes) -> None:
        def back(data: bytes) -> None:
            if self._udp is not None:
                self._udp.sendto(data, client)

        def down(_p: _Udp, data: bytes, _a: tuple[str, int]) -> None:
            self._later(back, data)

        t, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: _Udp(down), remote_addr=self.target)
        if client in self._flows:  # two first datagrams raced
            t.close()
        else:
            self._flows[client] = t  # type: ignore[assignment]
        self._up(first, client)

    async def _tcp(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.stats["tcp_accepted"] += 1
        self._conns.add(w)
        if self.drop:
            self._reset(w)
            return
        try:
            ur, uw = await asyncio.open_connection(*self.target)
        except OSError:
            self._conns.discard(w)
            w.close()
            return
        self._conns.add(uw)

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            with contextlib.suppress(OSError, asyncio.IncompleteReadError):
                while data := await src.read(65536):
                    if self.delay:
                        await asyncio.sleep(self.delay)
                    dst.write(data)
                    await dst.drain()
            with contextlib.suppress(OSError):
                dst.close()

        await asyncio.gather(pipe(r, uw), pipe(ur, w))
        self._conns.discard(w)
        self._conns.discard(uw)


class TestLab:
    """Starts servers on loopback with ephemeral ports; `endpoints` tells where they listen."""

    def __init__(self, host: str = "127.0.0.1") -> None:
        self.host = host
        self.stats = Stats()
        self.endpoints: dict[str, tuple[str, int]] = {}
        self._servers: list[Any] = []
        self._transports: list[asyncio.BaseTransport] = []
        self._ssh_conns: list[Any] = []
        self._conns: set[asyncio.StreamWriter] = set()
        # "*.zone" answers every name under zone; the proxies resolve names through this DNS once it runs
        self.dns_records: dict[str, str] = {"lds.test": "127.0.0.1", "example.lds.test": "192.0.2.10"}
        self.cert_pem, self.key_pem = self_signed()

    async def stop(self) -> None:
        for s in self._servers:
            s.close()
        # A stopped service drops its connections too (a closed listener alone keeps keep-alive and
        # proxied sessions running, which is not what "the proxy went down" means).
        for w in list(self._conns):
            w.close()
        for c in self._ssh_conns:
            c.abort()
        for t in self._transports:
            t.close()

    async def _tcp(
        self, name: str, handler: Any, ssl_ctx: ssl.SSLContext | None = None, host: str | None = None
    ) -> None:
        async def tracked(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            self._conns.add(w)
            try:
                await handler(r, w)
            finally:
                self._conns.discard(w)

        srv = await asyncio.start_server(tracked, host or self.host, 0, ssl=ssl_ctx)
        self._servers.append(srv)
        self.endpoints[name] = (host or self.host, srv.sockets[0].getsockname()[1])

    async def _udp(self, name: str, handler: Any) -> _Udp:
        loop = asyncio.get_running_loop()
        transport, proto = await loop.create_datagram_endpoint(lambda: _Udp(handler), local_addr=(self.host, 0))
        self._transports.append(transport)
        self.endpoints[name] = (self.host, transport.get_extra_info("sockname")[1])
        return proto

    # ---- plain services ------------------------------------------------------------
    async def start_tcp_echo(self) -> None:
        async def h(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            with contextlib.suppress(ConnectionError):
                while data := await r.read(65536):
                    w.write(data)
                    await w.drain()
            w.close()

        await self._tcp("tcp_echo", h)

    async def start_udp_echo(self) -> None:
        def h(proto: _Udp, data: bytes, addr: tuple[str, int]) -> None:
            self.stats.udp_datagrams += 1
            assert proto.transport is not None
            proto.transport.sendto(data, addr)

        await self._udp("udp_echo", h)

    async def start_ip_echo(self, tls: bool = False, as_json: bool = False, ipv6: bool = False) -> None:
        """HTTP(S) endpoint answering with the caller's address (plain text, or JSON {"ip", "meta": {"ip"}});
        `ipv6`: listens on ::1 only. Pages may read the answer (CORS)."""

        async def h(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
                ip = w.get_extra_info("peername")[0]
                body = json.dumps({"ip": ip, "meta": {"ip": ip}}) if as_json else ip
                kind = "application/json" if as_json else "text/plain"
                w.write(
                    f"HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n"
                    f"Access-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n{body}".encode()
                )
                await w.drain()
            w.close()

        name = ("https_ip_echo" if tls else "http_ip_echo") + ("_json" if as_json else "") + ("_v6" if ipv6 else "")
        await self._tcp(name, h, server_ssl(self.cert_pem, self.key_pem) if tls else None, "::1" if ipv6 else None)

    async def start_geo(self) -> None:
        """JSON IP-geolocation endpoint shaped like ipinfo.io: the caller's address and a fixed location."""

        async def h(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
                body = json.dumps(
                    {
                        "ip": w.get_extra_info("peername")[0],
                        "city": "Berlin",
                        "region": "Land Berlin",
                        "country": "DE",
                        "loc": "52.5244,13.4105",
                        "org": "AS64500 LDS Test Lab",
                        "timezone": "Europe/Berlin",
                    }
                ).encode()
                w.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nAccess-Control-Allow-Origin: *\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                    + body
                )
                await w.drain()
            w.close()

        await self._tcp("geo", h)

    def _record(self, name: str) -> str | None:
        name = name.lower()
        return self.dns_records.get(name) or self.dns_records.get("*." + name.partition(".")[2])

    def _dns_reply(self, data: bytes, peer: str) -> bytes | None:
        if len(data) < 12:
            return None
        qid, _flags, _qd = struct.unpack("!HHH", data[:6])
        pos, labels = 12, []
        while pos < len(data) and data[pos]:
            ln = data[pos]
            labels.append(data[pos + 1 : pos + 1 + ln].decode(errors="replace"))
            pos += ln + 1
        qtype = struct.unpack("!H", data[pos + 1 : pos + 3])[0] if pos + 3 <= len(data) else 0
        question = data[12 : pos + 5]
        name = ".".join(labels).lower()
        self.stats.dns_queries.append(name)
        self.stats.dns_from.append((name, peer))
        ip = self._record(name)
        if ip and qtype == 1:
            answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + ipaddress.IPv4Address(ip).packed
            return struct.pack("!HHHHHH", qid, 0x8180, 1, 1, 0, 0) + question + answer
        return struct.pack("!HHHHHH", qid, 0x8183, 1, 0, 0, 0) + question  # NXDOMAIN

    async def start_dns(self) -> None:
        """DNS with `dns_records`: UDP ("dns"), TCP ("dns_tcp", RFC 1035 length-prefixed), HTTPS ("doh", RFC 8484)."""

        def h(proto: _Udp, data: bytes, addr: tuple[str, int]) -> None:
            resp = self._dns_reply(data, addr[0])
            if resp is not None:
                assert proto.transport is not None
                proto.transport.sendto(resp, addr)

        async def t(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
                while True:
                    (size,) = struct.unpack("!H", await r.readexactly(2))
                    resp = self._dns_reply(await r.readexactly(size), w.get_extra_info("peername")[0])
                    if resp is None:
                        break
                    w.write(struct.pack("!H", len(resp)) + resp)
                    await w.drain()
            w.close()

        async def doh(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:  # RFC 8484 POST
            with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError, ValueError, ssl.SSLError):
                head = (await r.readuntil(b"\r\n\r\n")).decode("latin-1")
                size = next(
                    int(v)
                    for k, _, v in (ln.partition(":") for ln in head.split("\r\n"))
                    if k.lower() == "content-length"
                )
                resp = self._dns_reply(await r.readexactly(size), w.get_extra_info("peername")[0]) or b""
                w.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/dns-message\r\n"
                    + f"Content-Length: {len(resp)}\r\nConnection: close\r\n\r\n".encode()
                    + resp
                )
                await w.drain()
            w.close()

        await self._udp("dns", h)
        await self._tcp("dns_tcp", t)
        await self._tcp("doh", doh, server_ssl(self.cert_pem, self.key_pem))

    async def start_tls_echo(self, name: str = "lds.test") -> Any:
        """JA3/JA4 + HTTP/2 fingerprint echo (lds.diagnostics.tls_echo) with a self-signed certificate for `name`
        (lds.test: the lab's DNS answers it, so the lab proxies reach it by name). Returns the echo: a client trusts
        its cert_pem."""
        from lds.diagnostics.tls_echo import TlsEcho  # it imports this module

        echo = TlsEcho(name, self.host)
        self._servers.append(echo)
        self.endpoints["tls_echo"] = (self.host, echo.port)
        return echo

    async def start_dns_beacon(self, zone: str = "beacon.lds.test") -> str:
        """DNS leak beacon (needs start_dns): every name under `zone` resolves to this lab, and an HTTP request for
        one answers which resolvers asked the lab DNS for it, as JSON [{"ip": ...}] (with CORS). Returns the URL
        for Settings → Diagnostics."""
        self.dns_records["*." + zone] = self.host

        async def h(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            with contextlib.suppress(Exception):
                head = (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)).decode("latin-1")
                host = next(v for k, _, v in (ln.partition(":") for ln in head.split("\r\n")) if k.lower() == "host")
                name = host.strip().rsplit(":", 1)[0].lower()
                seen = dict.fromkeys(ip for n, ip in self.stats.dns_from if n == name)
                body = json.dumps([{"ip": ip} for ip in seen])
                w.write(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nAccess-Control-Allow-Origin: *\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode()
                )
                await w.drain()
            w.close()

        await self._tcp("dns_beacon", h)
        return f"http://{{token}}.{zone}:{self.endpoints['dns_beacon'][1]}/"

    async def _resolve(self, host: str) -> str:
        """A name the lab DNS knows, resolved through it as a proxy's resolver would; other names stay names."""
        if "dns" not in self.endpoints or self._record(host) is None:
            return host
        from lds.network.manager import dns_answers, dns_query

        qid, packet = dns_query(host)
        loop = asyncio.get_running_loop()
        reply: asyncio.Future[bytes] = loop.create_future()

        def answered(_p: _Udp, data: bytes, _a: tuple[str, int]) -> None:
            if not reply.done():
                reply.set_result(data)

        transport, _ = await loop.create_datagram_endpoint(lambda: _Udp(answered), remote_addr=self.endpoints["dns"])
        try:
            transport.sendto(packet)
            answers = dns_answers(await asyncio.wait_for(reply, 2), qid)
        except (TimeoutError, LdsError):
            return host
        finally:
            transport.close()
        return answers[0] if answers else host

    async def start_stun(self) -> None:
        """RFC 5389 Binding responder (XOR-MAPPED-ADDRESS) so WebRTC can gather srflx candidates."""

        def h(proto: _Udp, data: bytes, addr: tuple[str, int]) -> None:
            if len(data) < 20 or data[:2] != b"\x00\x01" or data[4:8] != b"\x21\x12\xa4\x42":
                return
            tid = data[8:20]
            self.stats.stun_from.append((addr[0], addr[1]))
            ip = ipaddress.ip_address(addr[0])
            xport = addr[1] ^ 0x2112
            if ip.version == 4:
                xaddr = bytes(a ^ b for a, b in zip(ip.packed, b"\x21\x12\xa4\x42", strict=True))
                attr_val = struct.pack("!BBH", 0, 1, xport) + xaddr
            else:
                key = b"\x21\x12\xa4\x42" + tid
                xaddr = bytes(a ^ b for a, b in zip(ip.packed, key, strict=True))
                attr_val = struct.pack("!BBH", 0, 2, xport) + xaddr
            attr = struct.pack("!HH", 0x0020, len(attr_val)) + attr_val
            resp = struct.pack("!HHI", 0x0101, len(attr), 0x2112A442) + tid + attr
            assert proto.transport is not None
            proto.transport.sendto(resp, addr)

        await self._udp("stun", h)

    async def start_quic(self) -> None:
        """Answers a QUIC long-header packet of 1200 bytes or more with Version Negotiation (RFC 9000 §6, offering
        version 1), as every QUIC server does for a version it does not speak; it never opens a connection."""

        def h(proto: _Udp, data: bytes, addr: tuple[str, int]) -> None:
            if len(data) < 1200 or not data[0] & 0x80:
                return
            dcid = data[6 : 6 + data[5]]
            pos = 6 + data[5]
            scid = data[pos + 1 : pos + 1 + data[pos]]
            self.stats.quic_from.append((addr[0], addr[1]))
            assert proto.transport is not None
            vn = b"\x80" + bytes(4) + bytes([len(scid)]) + scid + bytes([len(dcid)]) + dcid + b"\x00\x00\x00\x01"
            proto.transport.sendto(vn, addr)

        await self._udp("quic", h)

    # ---- proxies ------------------------------------------------------------------
    async def start_http_proxy(self, users: dict[str, str] | None = None, tls: bool = False) -> None:
        async def h(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            try:
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
                lines = head.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ", 2)
                headers = {k.lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
                if users:
                    cred = headers.get("proxy-authorization", "")
                    ok = False
                    if cred.lower().startswith("basic "):
                        u, _, p = base64.b64decode(cred[6:]).decode().partition(":")
                        ok = users.get(u) == p
                    if not ok:
                        self.stats.auth_failures += 1
                        w.write(
                            b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                            b'Proxy-Authenticate: Basic realm="lds"\r\nContent-Length: 0\r\n\r\n'
                        )
                        await w.drain()
                        return
                if method != "CONNECT":
                    w.write(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
                    await w.drain()
                    return
                host, _, port = target.rpartition(":")
                host = host.strip("[]")
                self.stats.tcp_connects.append(f"{host}:{port}")
                try:
                    ur, uw = await asyncio.wait_for(asyncio.open_connection(await self._resolve(host), int(port)), 10)
                except (OSError, TimeoutError):
                    w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                    await w.drain()
                    return
                w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await w.drain()
                await relay(r, w, ur, uw)
            except (asyncio.IncompleteReadError, TimeoutError, ValueError, ConnectionError, ssl.SSLError):
                pass
            finally:
                w.close()

        name = "https_proxy" if tls else "http_proxy"
        await self._tcp(name, h, server_ssl(self.cert_pem, self.key_pem) if tls else None)

    async def start_socks5(
        self,
        users: dict[str, str] | None = None,
        udp: bool = True,
        name: str = "socks5",
        udp_ports: frozenset[int] | None = None,
    ) -> None:
        """`udp_ports`: relay UDP only to these destination ports and drop the rest without a word, as residential
        proxies that relay UDP to web ports only do."""

        async def h(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            try:
                await self._socks5_session(r, w, users, udp, udp_ports)
            except (asyncio.IncompleteReadError, ConnectionError, ValueError):
                pass
            finally:
                w.close()

        await self._tcp(name, h)

    async def _socks5_session(
        self,
        r: asyncio.StreamReader,
        w: asyncio.StreamWriter,
        users: dict[str, str] | None,
        udp: bool,
        udp_ports: frozenset[int] | None = None,
    ) -> None:
        ver, n = await r.readexactly(2)
        methods = await r.readexactly(n)
        if ver != 5:
            return
        need = 2 if users else 0
        if need not in methods:
            w.write(b"\x05\xff")
            await w.drain()
            return
        w.write(bytes([5, need]))
        await w.drain()
        if users:
            _v, ul = await r.readexactly(2)
            u = (await r.readexactly(ul)).decode()
            pl = (await r.readexactly(1))[0]
            p = (await r.readexactly(pl)).decode()
            if users.get(u) != p:
                self.stats.auth_failures += 1
                w.write(b"\x01\x01")
                await w.drain()
                return
            w.write(b"\x01\x00")
            await w.drain()
        _v, cmd, _ = await r.readexactly(3)
        host, port = await read_socks5_addr(r)  # type: ignore[arg-type]
        if cmd == 1:
            self.stats.tcp_connects.append(f"{host}:{port}")
            try:
                ur, uw = await asyncio.wait_for(asyncio.open_connection(await self._resolve(host), port), 10)
            except (OSError, TimeoutError):
                w.write(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
                await w.drain()
                return
            w.write(b"\x05\x00\x00" + encode_socks5_addr("0.0.0.0", 0))  # noqa: S104 - unspecified BND
            await w.drain()
            await relay(r, w, ur, uw)
        elif cmd == 3 and udp:
            await self._udp_associate(r, w, udp_ports)
        else:
            w.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            await w.drain()

    async def _udp_associate(
        self, r: asyncio.StreamReader, w: asyncio.StreamWriter, udp_ports: frozenset[int] | None = None
    ) -> None:
        loop = asyncio.get_running_loop()
        client: list[tuple[str, int] | None] = [None]

        def on_dgram(proto: _Udp, data: bytes, addr: tuple[str, int]) -> None:
            assert proto.transport is not None
            if client[0] is None or addr == client[0]:
                client[0] = addr
                try:
                    host, port, payload = parse_udp_header(data)
                except Exception:  # noqa: BLE001 - drop malformed datagrams like a real relay
                    return
                if udp_ports is not None and port not in udp_ports:
                    self.stats.udp_refused_ports.append(port)
                    return
                self.stats.udp_datagrams += 1
                proto.transport.sendto(payload, (host, port))
            else:  # reply from a remote peer -> wrap and return to the client
                proto.transport.sendto(b"\x00\x00\x00" + encode_socks5_addr(addr[0], addr[1]) + data, client[0])

        transport, _ = await loop.create_datagram_endpoint(lambda: _Udp(on_dgram), local_addr=(self.host, 0))
        bnd = transport.get_extra_info("sockname")
        self.stats.udp_relay_ports.append(bnd[1])
        w.write(b"\x05\x00\x00" + encode_socks5_addr(bnd[0], bnd[1]))
        await w.drain()
        try:
            while await r.read(1024):  # association lives as long as the TCP control connection
                pass
        finally:
            transport.close()

    async def start_fault_relay(self, of: str, name: str | None = None) -> FaultRelay:
        """A FaultRelay in front of the service `of` (TCP and UDP), listed as `name` (default "<of>_faulty")."""
        relay = FaultRelay(self.endpoints[of], self.host)
        await relay.start()
        self._servers.append(relay)
        self.endpoints[name or f"{of}_faulty"] = (self.host, relay.port)
        return relay

    async def start_ssh(self, users: dict[str, str], authorized_key: str | None = None) -> str:
        """SSH server permitting direct-tcpip; returns its host key as a known_hosts line."""
        import asyncssh

        host_key = asyncssh.generate_private_key("ssh-ed25519")
        lab = self

        class Server(asyncssh.SSHServer):
            def connection_made(self, conn: asyncssh.SSHServerConnection) -> None:
                lab._ssh_conns.append(conn)

            def begin_auth(self, username: str) -> bool:
                return True

            def password_auth_supported(self) -> bool:
                return True

            def validate_password(self, username: str, password: str) -> bool:
                ok = users.get(username) == password
                if not ok:
                    lab.stats.auth_failures += 1
                return ok

            def public_key_auth_supported(self) -> bool:
                return authorized_key is not None

            def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
                if authorized_key is None:
                    return False
                return bool(key.export_public_key().decode().split()[1] == authorized_key.split()[1])

            def connection_requested(self, dest_host: str, dest_port: int, orig_host: str, orig_port: int) -> bool:
                lab.stats.tcp_connects.append(f"{dest_host}:{dest_port}")
                return True

        srv = await asyncssh.create_server(Server, self.host, 0, server_host_keys=[host_key])
        self._servers.append(srv)
        port = srv.sockets[0].getsockname()[1]
        self.endpoints["ssh"] = (self.host, port)
        pub = host_key.export_public_key("openssh").decode().strip()
        return f"[{self.host}]:{port} {pub}"


async def run_testlab() -> None:
    lab = TestLab(os.environ.get("LDS_TESTLAB_HOST", "127.0.0.1"))
    for start in (
        lab.start_tcp_echo,
        lab.start_udp_echo,
        lab.start_ip_echo,
        lab.start_dns,
        lab.start_stun,
        lab.start_http_proxy,
        lab.start_socks5,
    ):
        await start()
    await lab.start_ip_echo(tls=True)
    await lab.start_http_proxy(users={"lds": "lds-test-pass"}, tls=True)
    known = await lab.start_ssh({"lds": "lds-test-pass"})
    beacon = await lab.start_dns_beacon()
    echo = await lab.start_tls_echo()
    cert = Path(tempfile.mkdtemp(prefix="lds-testlab-")) / "tls-echo.pem"
    cert.write_bytes(echo.cert_pem)
    for name, (h, p) in sorted(lab.endpoints.items()):
        print(f"{name:<16} {h}:{p}")
    print(f"ssh host key     {known}")
    print(f"dns beacon URL   {beacon} (names resolve through the lab proxies)")
    print(f"tls echo URL     https://lds.test:{echo.port}/ (through the lab proxies; certificate {cert})")
    print("credentials      lds / lds-test-pass (https_proxy, ssh); others without auth")
    await asyncio.Event().wait()
