"""tcp_ip-4: a network's dns_servers resolve the page's names in the profile's gateway, through the network's dialer;
a name they do not know is an unreachable host, never the upstream's own answer."""

from __future__ import annotations

import asyncio
import socket
import struct

from lds.network.gateway import Socks5Gateway
from lds.network.proxies.dialers import DirectDialer


async def _dns_over_tcp(known: dict[str, str]) -> tuple[asyncio.Server, list[str]]:
    """A DNS-over-TCP server on loopback answering A records of `known`; the names it was asked."""
    asked: list[str] = []

    async def answer(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        (size,) = struct.unpack("!H", await r.readexactly(2))
        q = await r.readexactly(size)
        labels, p = [], 12
        while q[p]:
            labels.append(q[p + 1 : p + 1 + q[p]].decode())
            p += 1 + q[p]
        name, question = ".".join(labels), q[12 : p + 5]
        asked.append(name)
        ip = known.get(name)
        head = q[:2] + struct.pack("!HHHHH", 0x8180 if ip else 0x8183, 1, 1 if ip else 0, 0, 0)
        rr = struct.pack("!HHHIH", 0xC00C, 1, 1, 60, 4) + socket.inet_aton(ip) if ip else b""
        body = head + question + rr
        w.write(struct.pack("!H", len(body)) + body)
        await w.drain()
        w.close()

    return await asyncio.start_server(answer, "127.0.0.1", 0), asked


async def _connect(port: int, name: str, target: int) -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(b"\x05\x01\x00")
    await r.readexactly(2)
    w.write(b"\x05\x01\x00\x03" + bytes([len(name)]) + name.encode() + struct.pack("!H", target))
    reply = await r.readexactly(10)
    w.close()
    return reply


def test_the_gateway_resolves_page_names_with_the_networks_dns_servers():
    async def run() -> None:
        dns, asked = await _dns_over_tcp({"page.test": "127.0.0.1"})
        site = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
        resolvers = [f"127.0.0.1:{dns.sockets[0].getsockname()[1]}"]
        gw = Socks5Gateway(DirectDialer(), block_local=False, resolvers=resolvers)
        await gw.start()
        try:
            target = site.sockets[0].getsockname()[1]
            assert (await _connect(gw.port, "page.test", target))[1] == 0  # dialed the address the server gave
            assert (await _connect(gw.port, "nowhere.test", target))[1] == 4  # host unreachable, no other answer
            assert asked == ["page.test", "nowhere.test"] and gw.stats["dns_failed"] == 1
        finally:
            await gw.stop()
            dns.close()
            site.close()

    asyncio.run(run())


def test_a_name_the_networks_dns_points_at_this_host_is_refused():
    async def run() -> None:
        dns, _asked = await _dns_over_tcp({"rebind.test": "127.0.0.1"})
        gw = Socks5Gateway(DirectDialer(), resolvers=[f"127.0.0.1:{dns.sockets[0].getsockname()[1]}"])
        await gw.start()
        try:  # block_local: a name can point anywhere (DNS rebinding)
            assert (await _connect(gw.port, "rebind.test", 9))[1] == 2 and gw.stats["blocked_local"] == 1
        finally:
            await gw.stop()
            dns.close()

    asyncio.run(run())


def _dns_answer(q: bytes, known: dict[str, str]) -> bytes:
    labels, p = [], 12
    while q[p]:
        labels.append(q[p + 1 : p + 1 + q[p]].decode())
        p += 1 + q[p]
    ip = known.get(".".join(labels))
    head = q[:2] + struct.pack("!HHHHH", 0x8180 if ip else 0x8183, 1, 1 if ip else 0, 0, 0)
    return head + q[12 : p + 5] + (struct.pack("!HHHIH", 0xC00C, 1, 1, 60, 4) + socket.inet_aton(ip) if ip else b"")


async def _doh_h2_only(ssl_ctx, known: dict[str, str]) -> tuple[asyncio.Server, list[str]]:
    """A DoH server as Quad9's: RFC 8484 POST over HTTP/2, 505 to HTTP/1.1; the protocols it was spoken to in."""
    import h2.config
    import h2.connection
    import h2.events

    seen: list[str] = []

    async def serve(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        alpn = w.get_extra_info("ssl_object").selected_alpn_protocol()
        seen.append(alpn or "")
        if alpn != "h2":
            await r.readuntil(b"\r\n\r\n")
            w.write(b"HTTP/1.1 505 HTTP Version Not Supported\r\nContent-Length: 0\r\n\r\n")
            await w.drain()
            w.close()
            return
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False))
        conn.initiate_connection()
        body = b""
        while data := await r.read(65535):
            for ev in conn.receive_data(data):
                if isinstance(ev, h2.events.DataReceived):
                    body += ev.data
                elif isinstance(ev, h2.events.StreamEnded):
                    answer = _dns_answer(body, known)
                    conn.send_headers(ev.stream_id, [(":status", "200"), ("content-type", "application/dns-message"),
                                                     ("content-length", str(len(answer)))])  # fmt: skip
                    conn.send_data(ev.stream_id, answer, end_stream=True)
            w.write(conn.data_to_send())
            await w.drain()
        w.close()

    return await asyncio.start_server(serve, "127.0.0.1", 0, ssl=ssl_ctx), seen


def test_a_doh_server_that_refuses_http1_answers_over_http2(tmp_path, monkeypatch):
    """tcp_ip-4: the form's own example (Quad9) answers HTTP/1.1 with 505; the gateway's DoH offers h2 first and
    speaks HTTP/2 where the server picks it, so the page's name resolves; a repeated name is answered from the
    gateway's cache (each lookup through a residential proxy costs a second)."""
    import ssl

    from lds.runtime.tls_proxy.ca import LocalCA

    ca = LocalCA(tmp_path / "ca")
    cert, key = ca.leaf_for("localhost")
    (tmp_path / "leaf.pem").write_bytes(cert + key)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(tmp_path / "leaf.pem")
    server_ctx.set_alpn_protocols(["h2", "http/1.1"])
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.ca_cert_path))  # the default context the gateway's DoH makes

    async def run() -> None:
        doh, seen = await _doh_h2_only(server_ctx, {"page.test": "127.0.0.1"})
        site = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
        url = f"https://localhost:{doh.sockets[0].getsockname()[1]}/dns-query{{?dns}}"
        gw = Socks5Gateway(DirectDialer(), block_local=False, resolvers=[url])
        await gw.start()
        try:
            target = site.sockets[0].getsockname()[1]
            assert (await _connect(gw.port, "page.test", target))[1] == 0
            assert (await _connect(gw.port, "nowhere.test", target))[1] == 4  # NXDOMAIN over HTTP/2: unreachable
            assert (await _connect(gw.port, "page.test", target))[1] == 0
            assert seen == ["h2", "h2"], seen  # the second page.test came from the cache
        finally:
            await gw.stop()
            doh.close()
            site.close()

    asyncio.run(run())


def test_the_network_check_resolves_a_name_with_each_of_its_dns_servers(tmp_path, monkeypatch):
    """The gateway resolves every page name only with the network's dns_servers, so the network check asks
    each of them through the network; none answering (a proxy refusing port 53, as some residential proxies' rulesets) fails the
    check with the DoH hint instead of a passed check and dead browsing."""
    import ssl

    from lds.core.errors import LdsError
    from lds.network.manager import NetworkManager
    from lds.runtime.tls_proxy.ca import LocalCA

    ca = LocalCA(tmp_path / "ca")
    cert, key = ca.leaf_for("localhost")
    (tmp_path / "leaf.pem").write_bytes(cert + key)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(tmp_path / "leaf.pem")
    server_ctx.set_alpn_protocols(["h2"])
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.ca_cert_path))

    async def run() -> None:
        doh, _seen = await _doh_h2_only(server_ctx, {"example.com": "93.184.215.14"})
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))  # bound, never listening: refused at once
        dead = f"https://localhost:{closed.getsockname()[1]}/dns-query"
        good = f"https://localhost:{doh.sockets[0].getsockname()[1]}/dns-query"
        try:
            got = await NetworkManager._dns_servers(DirectDialer(), [dead, good], "example.com")
            assert [bool(r.get("addresses")) for r in got["servers"]] == [False, True], got
            assert got["servers"][1]["addresses"] == ["93.184.215.14"]
            # one dead server of two is not ok: every page name waits for it first
            assert got["status"] == "warning" and dead in got["message"], got
            assert "status" not in await NetworkManager._dns_servers(DirectDialer(), [good], "example.com")
            try:
                await NetworkManager._dns_servers(DirectDialer(), [dead], "example.com")
                raise AssertionError("a network whose DNS servers all fail passed")
            except LdsError as e:
                assert e.code == "dns_servers_failed" and "DoH" in (e.hint or ""), e
        finally:
            closed.close()
            doh.close()

    asyncio.run(run())
    report = {"checks": [{"name": "egress_ip", "status": "ok", "ip": "198.51.100.1"},
                         {"name": "dns_servers", "status": "failed", "code": "dns_servers_failed"}]}  # fmt: skip
    NetworkManager._finish(report)
    assert report["status"] == "failed" and report["summary"]["failed"] == ["dns_servers"]
    report = {"checks": [{"name": "egress_ip", "status": "ok", "ip": "198.51.100.1"},
                         {"name": "dns_servers", "status": "warning", "message": "a DNS server ... did not"}]}  # fmt: skip
    NetworkManager._finish(report)
    assert report["status"] == "warning" and report["summary"]["valid"] and not report["summary"]["failed"]
    assert report["summary"]["warnings"] == ["a DNS server ... did not"]


def test_a_stun_answer_on_a_web_port_says_nothing_of_the_others():
    """A residential proxy that relays UDP to 443 only: a STUN server on 443 answers through it, one on 3478 does not.
    An answer on 80/443 is not "full" (any port): untested, with a warning to ask a STUN port."""
    from lds.network.manager import NetworkManager, udp_class

    quic = {"name": "udp_quic", "status": "ok", "udp_associate_set": True}
    for server, want in [("stun.example:3478", "full"), ("stun.example:443", "untested"), ("192.0.2.53:53", "full")]:
        key = "dns_server" if server.endswith(":53") else "stun_server"
        rows = {"udp_associate": {"name": "udp_associate", "status": "ok", key: server, "udp_associate_set": True},
                "udp_quic": quic}  # fmt: skip
        assert udp_class(rows) == want, server
    stun = {"name": "udp_associate", "status": "ok", "stun_server": "stun.example:443", "udp_associate_set": True}
    report = {"checks": [{"name": "egress_ip", "status": "ok", "ip": "198.51.100.1"}, stun, quic]}
    NetworkManager._finish(report)
    assert report["summary"]["udp"] == "untested" and any("port 80 or 443" in w for w in report["summary"]["warnings"])


def test_the_relay_answers_an_ipv6_ports_lookup_with_aaaa_through_the_network():
    """Chromium's IPv6 WebRTC port asks the relay for a STUN/TURN name with 28 (AAAA) in the request's port
    field; the relay asks the network's DNS server for AAAA, an IPv4 port's request (0, as before) for A, and keeps
    the two answers apart. Without an AAAA resolver (a WebKit session's relay) the answer has no address."""
    from lds.network.udp_relay import AAAA, LoopbackUdpRelay, resolve_through_proxy

    v4, v6 = "203.0.113.5", "2001:db8::5"

    async def run() -> None:
        asked: list[int] = []

        async def answer(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            (size,) = struct.unpack("!H", await r.readexactly(2))
            q = await r.readexactly(size)
            p = 12
            while q[p]:
                p += 1 + q[p]
            (qtype,) = struct.unpack("!H", q[p + 1 : p + 3])
            asked.append(qtype)
            rdata = socket.inet_pton(socket.AF_INET6, v6) if qtype == AAAA else socket.inet_aton(v4)
            rr = struct.pack("!HHHIH", 0xC00C, qtype, 1, 60, len(rdata)) + rdata
            body = q[:2] + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0) + q[12 : p + 5] + rr
            w.write(struct.pack("!H", len(body)) + body)
            await w.drain()
            w.close()

        dns = await asyncio.start_server(answer, "127.0.0.1", 0)
        servers = [f"127.0.0.1:{dns.sockets[0].getsockname()[1]}"]

        async def resolve(name: str) -> list[str]:
            return await resolve_through_proxy(DirectDialer(), servers, name)

        async def resolve6(name: str) -> list[str]:
            return await resolve_through_proxy(DirectDialer(), servers, name, qtype=AAAA)

        loop = asyncio.get_running_loop()
        for relay, want6 in ((LoopbackUdpRelay(None, resolve, resolve6=resolve6), True),
                             (LoopbackUdpRelay(None, resolve), False)):  # fmt: skip
            port = await relay.start()
            chrome = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            chrome.setblocking(False)
            try:
                for field in (b"\x00\x1c", b"\x00\x00", b"\x00\x1c"):  # the third from the cache
                    chrome.sendto(b"\x00\x00\xfe\x03\x08stun.lds" + field, ("127.0.0.1", port))
                    got = await asyncio.wait_for(loop.sock_recv(chrome, 512), 5)
                    if field == b"\x00\x00":
                        assert got == b"\x00\x00\xfe\x01\x01" + socket.inet_aton(v4), got
                    else:
                        assert got == (b"\x00\x00\xfe\x01\x04" + socket.inet_pton(socket.AF_INET6, v6) if want6
                                       else b"\x00\x00\xfe\x00"), got  # fmt: skip
            finally:
                chrome.close()
                await relay.stop()
        assert asked == [AAAA, 1, 1], asked  # cached per type; no AAAA query without resolve6
        dns.close()

    asyncio.run(run())
