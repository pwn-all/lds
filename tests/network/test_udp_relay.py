"""Built-in UDP relay (lds.network.udp_relay): IPv4/UDP packets in, SOCKS5 UDP ASSOCIATE out.

A SOCK_DGRAM socketpair stands in for the tun device (one packet per read, like tun with IFF_NO_PI).
"""

import asyncio
import socket
import ssl
import struct

import pytest

from lds.network.proxies.socks5_udp import Socks5UdpSession
from lds.network.udp_relay import TunUdpRelay, _checksum, build_ipv4_udp, parse_ipv4_udp

ME = "198.18.0.1"


def test_packets_round_trip_with_valid_checksums():
    pkt = build_ipv4_udp("10.0.0.1", 5353, "192.0.2.7", 53, b"odd-length")
    assert _checksum(pkt[:20]) == 0  # IPv4 header checksum
    ulen = len(pkt) - 20
    pseudo = pkt[12:20] + struct.pack("!BBH", 0, 17, ulen)
    assert _checksum(pseudo + pkt[20:]) == 0  # UDP checksum over the pseudo-header
    assert parse_ipv4_udp(pkt) == ("10.0.0.1", 5353, "192.0.2.7", 53, b"odd-length")
    frag = pkt[:6] + struct.pack("!H", 0x2000) + pkt[8:]  # MF set: a fragment
    tcp = pkt[:9] + b"\x06" + pkt[10:]
    v6 = b"\x60" + pkt[1:]
    assert parse_ipv4_udp(frag) is None and parse_ipv4_udp(tcp) is None and parse_ipv4_udp(v6) is None
    assert parse_ipv4_udp(pkt[:30]) is None  # truncated


async def _reply(sock: socket.socket, timeout: float = 5) -> tuple[str, int, str, int, bytes]:
    data = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(sock, 65535), timeout)
    parsed = parse_ipv4_udp(data)
    assert parsed is not None
    return parsed


def _pair() -> tuple[socket.socket, socket.socket]:
    tun, ns = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    tun.setblocking(False)
    ns.setblocking(False)
    return tun, ns


async def test_each_local_socket_gets_its_own_association(lab):
    await lab.start_socks5()
    await lab.start_udp_echo()
    sh, sp = lab.endpoints["socks5"]
    eh, ep = lab.endpoints["udp_echo"]
    tun, ns = _pair()
    relay = TunUdpRelay(tun.detach(), lambda: Socks5UdpSession.open(sh, sp), block_local=False)  # lab: loopback
    relay.start()
    try:
        for port, payload in ((40000, b"first"), (40001, b"second"), (40000, b"again")):
            ns.send(build_ipv4_udp(ME, port, eh, ep, payload))
            assert await _reply(ns) == (eh, ep, ME, port, payload)
        for dst in ("224.0.0.251", "255.255.255.255", "0.0.0.0"):  # mDNS, broadcast: never sent to the proxy
            ns.send(build_ipv4_udp(ME, 5353, dst, 5353, b"local"))
        await asyncio.sleep(0.1)
        snap = relay.snapshot()
        assert snap["opened"] == 2 and snap["flows"] == 2  # two local ports, two associations
        assert snap["datagrams_up"] == 3 and snap["datagrams_down"] == 3 and snap["dropped"] == 3
        assert lab.stats.udp_datagrams == 6  # 3 through the SOCKS5 relay + 3 at the echo server
    finally:
        await relay.stop()
        ns.close()


async def test_proxy_without_udp_is_reported_and_backs_off(lab):
    await lab.start_socks5(udp=False)
    await lab.start_udp_echo()
    sh, sp = lab.endpoints["socks5"]
    eh, ep = lab.endpoints["udp_echo"]
    tun, ns = _pair()
    attempts = 0

    async def open_session() -> Socks5UdpSession:
        nonlocal attempts
        attempts += 1
        return await Socks5UdpSession.open(sh, sp)

    relay = TunUdpRelay(tun.detach(), open_session, block_local=False)
    relay.start()
    try:
        ns.send(build_ipv4_udp(ME, 41000, eh, ep, b"x"))
        for _ in range(50):
            await asyncio.sleep(0.05)
            if relay.stats["failed"]:
                break
        for _ in range(5):  # within the back-off window: dropped, not redialed
            ns.send(build_ipv4_udp(ME, 41000, eh, ep, b"x"))
        await asyncio.sleep(0.2)
        assert attempts == 1 and relay.stats["failed"] == 1
        assert relay.stats["last_error"] == "SOCKS5: command not supported"
        assert relay.stats["dropped"] == 5 and lab.stats.udp_datagrams == 0
        with pytest.raises(TimeoutError):  # nothing comes back, nothing leaks
            await _reply(ns, timeout=0.3)
    finally:
        await relay.stop()
        ns.close()


async def test_loopback_relay_serves_framed_datagrams_of_this_user(lab, monkeypatch):
    """What the LDS-patched Chromium does in proxy mode: SOCKS5-framed datagrams to the runtime on loopback."""
    from lds.network import udp_relay
    from lds.network.proxies.dialers import encode_socks5_addr
    from lds.network.proxies.socks5_udp import parse_udp_header

    await lab.start_socks5()
    await lab.start_udp_echo()
    sh, sp = lab.endpoints["socks5"]
    eh, ep = lab.endpoints["udp_echo"]
    relay = udp_relay.LoopbackUdpRelay(lambda: Socks5UdpSession.open(sh, sp), block_local=False)  # lab: loopback
    port = await relay.start()
    loop = asyncio.get_running_loop()
    chrome = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    chrome.bind(("0.0.0.0", 0))  # WebRTC binds the any-address under default_public_interface_only
    chrome.setblocking(False)
    try:
        chrome.sendto(b"\x00\x00\x00" + encode_socks5_addr(eh, ep) + b"ping", ("127.0.0.1", port))
        data, src = await asyncio.wait_for(loop.sock_recvfrom(chrome, 65535), 5)
        assert src == ("127.0.0.1", port)
        assert parse_udp_header(data) == (eh, ep, b"ping")  # the header names the real peer
        assert relay.snapshot()["opened"] == 1 and lab.stats.udp_datagrams == 2  # SOCKS relay + echo
        chrome.sendto(b"\x00\x00\x00" + encode_socks5_addr("224.0.0.251", 5353) + b"mdns", ("127.0.0.1", port))
        chrome.sendto(b"garbage", ("127.0.0.1", port))
        await asyncio.sleep(0.1)
        assert relay.stats["dropped"] == 2 and lab.stats.udp_datagrams == 2

        monkeypatch.setattr(udp_relay, "udp_port_is_this_user", lambda port: False)
        other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # a new sender "of another user"
        other.sendto(b"\x00\x00\x00" + encode_socks5_addr(eh, ep) + b"x", ("127.0.0.1", port))
        other.close()
        await asyncio.sleep(0.1)
        assert relay.stats["refused"] == 1 and lab.stats.udp_datagrams == 2
    finally:
        chrome.close()
        await relay.stop()


async def test_webrtc_names_are_resolved_through_the_proxy(lab):
    """Patch 0003 asks the relay for WebRTC host names; the relay asks a DNS server over TCP via the proxy."""
    from lds.network.factory import build_dialer
    from lds.network.udp_relay import LoopbackUdpRelay, resolve_through_proxy

    await lab.start_socks5()
    await lab.start_dns()
    sh, sp = lab.endpoints["socks5"]
    dns = "{}:{}".format(*lab.endpoints["dns_tcp"])
    dialer = build_dialer({"kind": "socks5", "host": sh, "port": sp})
    assert await resolve_through_proxy(dialer, ["127.0.0.1:9", dns], "lds.test") == ["127.0.0.1"]  # first one down
    assert dns in lab.stats.tcp_connects  # the query went through the proxy
    assert await resolve_through_proxy(dialer, [dns], "missing.lds.test") == []
    ctx = ssl.create_default_context(cadata=lab.cert_pem.decode() if isinstance(lab.cert_pem, bytes) else lab.cert_pem)
    doh = "https://127.0.0.1:{}/dns-query".format(lab.endpoints["doh"][1])
    assert await resolve_through_proxy(dialer, [doh], "lds.test", ctx) == ["127.0.0.1"]  # DNS over HTTPS

    relay = LoopbackUdpRelay(lambda: Socks5UdpSession.open(sh, sp), lambda n: resolve_through_proxy(dialer, [dns], n))
    port = await relay.start()
    loop = asyncio.get_running_loop()
    chrome = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    chrome.setblocking(False)
    asked = lab.stats.dns_queries.count("lds.test")
    try:
        for _ in range(2):  # the second answer comes from the cache
            chrome.sendto(b"\x00\x00\xfe\x03" + bytes([len("lds.test")]) + b"lds.test\x00\x00", ("127.0.0.1", port))
            data = await asyncio.wait_for(loop.sock_recv(chrome, 512), 5)
            assert data == b"\x00\x00\xfe\x01\x01" + socket.inet_aton("127.0.0.1")
        assert relay.stats["resolved"] == 1 and lab.stats.dns_queries.count("lds.test") == asked + 1
    finally:
        chrome.close()
        await relay.stop()
        await dialer.close()


async def test_resolve_only_relay_answers_names_and_sends_no_datagram(lab):
    """A gateway whose proxy carries no UDP still gets the relay: WebRTC names resolve through the proxy, and every
    datagram is dropped here, whatever the browser's prefs say."""
    from lds.network.proxies.dialers import encode_socks5_addr
    from lds.network.udp_relay import LoopbackUdpRelay

    await lab.start_udp_echo()
    asked = []

    async def resolve(name):
        asked.append(name)
        return ["203.0.113.7"]

    relay = LoopbackUdpRelay(None, resolve)
    port = await relay.start()
    loop = asyncio.get_running_loop()
    chrome = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    chrome.setblocking(False)
    try:
        chrome.sendto(b"\x00\x00\x00" + encode_socks5_addr("203.0.113.9", 3478) + b"stun", ("127.0.0.1", port))
        chrome.sendto(b"\x00\x00\xfe\x03\x08turn.lds\x00\x00", ("127.0.0.1", port))
        data = await asyncio.wait_for(loop.sock_recv(chrome, 512), 5)
        assert data == b"\x00\x00\xfe\x01\x01" + socket.inet_aton("203.0.113.7") and asked == ["turn.lds"]
        await asyncio.sleep(0.1)
        snap = relay.snapshot()
        assert snap["mode"] == "resolve_only" and snap["blocked"] == 1 and snap["opened"] == 0, snap
        assert lab.stats.udp_datagrams == 0
    finally:
        chrome.close()
        await relay.stop()


async def test_relay_resolves_no_listed_domain(lab):
    """Tracker blocking reaches QUIC too: the relay answers a listed domain (or a subdomain) with no address, without
    asking the proxy, and drops a datagram addressed to such a name; other names resolve."""
    from lds.network.proxies.dialers import encode_socks5_addr
    from lds.network.udp_relay import LoopbackUdpRelay

    asked = []

    async def resolve(name):
        asked.append(name)
        return ["203.0.113.7"]

    relay = LoopbackUdpRelay(None, resolve, blocked=frozenset({"tracker.test"}))
    port = await relay.start()
    loop = asyncio.get_running_loop()
    chrome = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    chrome.setblocking(False)
    try:
        name = b"ads.tracker.test"
        chrome.sendto(b"\x00\x00\xfe\x03" + bytes([len(name)]) + name + b"\x01\xbb", ("127.0.0.1", port))
        assert await asyncio.wait_for(loop.sock_recv(chrome, 512), 5) == b"\x00\x00\xfe\x00" and asked == []
        chrome.sendto(b"\x00\x00\x00" + encode_socks5_addr("tracker.test", 443) + b"quic", ("127.0.0.1", port))
        chrome.sendto(b"\x00\x00\xfe\x03\x08site.lds\x01\xbb", ("127.0.0.1", port))
        data = await asyncio.wait_for(loop.sock_recv(chrome, 512), 5)
        assert data == b"\x00\x00\xfe\x01\x01" + socket.inet_aton("203.0.113.7") and asked == ["site.lds"]
        assert relay.snapshot()["blocked"] == 2 and relay.snapshot()["resolved"] == 1
    finally:
        chrome.close()
        await relay.stop()


async def test_relay_drops_udp_to_local_destinations(lab):
    """Through the proxy, a datagram to a loopback or private address would reach the proxy's local network (this
    host for a proxy here); the relay drops it unless Settings → Network allows local destinations."""
    await lab.start_socks5()
    await lab.start_udp_echo()
    sh, sp = lab.endpoints["socks5"]
    eh, ep = lab.endpoints["udp_echo"]  # 127.0.0.1
    tun, ns = _pair()
    relay = TunUdpRelay(tun.detach(), lambda: Socks5UdpSession.open(sh, sp), resolvers=frozenset({eh}))
    relay.start()
    try:
        for dst in (eh, "10.0.0.5", "192.168.1.1", "169.254.169.254", "100.64.0.9"):
            ns.send(build_ipv4_udp(ME, 40100, dst, ep, b"local"))
        await asyncio.sleep(0.1)
        snap = relay.snapshot()
        assert snap["blocked_local"] == 5 and snap["opened"] == 0 and snap["block_local"] is True
        assert lab.stats.udp_datagrams == 0
        relay.submit((ME, 40101), eh, 53, b"dns")  # the network's own DNS server (namespace resolv.conf) passes
        assert relay.snapshot()["blocked_local"] == 5 and relay.snapshot()["datagrams_up"] == 1
        relay.block_local = False
        ns.send(build_ipv4_udp(ME, 40100, eh, ep, b"allowed"))
        assert await _reply(ns) == (eh, ep, ME, 40100, b"allowed")
    finally:
        await relay.stop()
        ns.close()


async def _fake_socks5(bnd: bytes, udp_port_box: list[int]) -> asyncio.Server:
    """A SOCKS5 server that answers UDP ASSOCIATE with `bnd` (ATYP + address + port) and relays on 127.0.0.1."""
    from lds.network.proxies.dialers import encode_socks5_addr
    from lds.network.proxies.socks5_udp import parse_udp_header

    loop = asyncio.get_running_loop()

    class Relay(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.t = transport

        def datagram_received(self, data, addr):  # an echo "peer" behind the relay
            host, port, payload = parse_udp_header(data)
            self.t.sendto(b"\x00\x00\x00" + encode_socks5_addr(host, port) + payload, addr)

    transport, _ = await loop.create_datagram_endpoint(Relay, local_addr=("127.0.0.1", 0))
    udp_port_box.append(transport.get_extra_info("sockname")[1])

    async def handle(r, w):
        _ver, n = await r.readexactly(2)
        await r.readexactly(n)
        w.write(b"\x05\x00")
        await r.readexactly(4 + 4 + 2)  # VER CMD RSV ATYP=1 0.0.0.0:0
        w.write(b"\x05\x00\x00" + bnd.replace(b"PORT", struct.pack("!H", udp_port_box[0])))
        await w.drain()
        await r.read()
        transport.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


@pytest.mark.parametrize("bnd", [b"\x01" + socket.inet_aton("10.255.0.9") + b"PORT",  # the proxy's private side
                                 b"\x01" + socket.inet_aton("0.0.0.0") + b"PORT",  # "any"
                                 b"\x01" + socket.inet_aton("100.64.0.9") + b"PORT",  # carrier-grade NAT side
                                 b"\x03\x09localhost" + b"PORT"])  # a name, resolved to loopback
async def test_udp_associate_client_replaces_a_local_relay_address_with_the_proxys(bnd):
    """A relay address on loopback, a private or link-local network, "any" or a name resolving there is
    replaced with the proxy's own address; replies are taken only from the relay."""
    box: list[int] = []
    server = await _fake_socks5(bnd, box)
    port = server.sockets[0].getsockname()[1]
    try:
        sess = await Socks5UdpSession.open("127.0.0.1", port)
        try:
            assert sess.relay == ("127.0.0.1", box[0])
            sess.send("203.0.113.1", 9, b"hi")
            assert await sess.recv(3) == ("203.0.113.1", 9, b"hi")
        finally:
            await sess.close()
    finally:
        server.close()


async def test_udp_associate_errors_are_dial_errors():
    from lds.network.proxies.dialers import DialError
    from lds.network.proxies.socks5_udp import _Proto, parse_udp_header

    box: list[int] = []
    server = await _fake_socks5(b"\x03\x11lds-relay.invalid" + b"PORT", box)  # a name that does not resolve
    try:
        with pytest.raises(DialError) as e:
            await Socks5UdpSession.open("127.0.0.1", server.sockets[0].getsockname()[1])
        assert e.value.code == "udp_relay_unreachable"
    finally:
        server.close()
    server = await _fake_socks5(b"\x01" + socket.inet_aton("203.0.113.1") + b"\x00\x00", [0])  # BND port 0
    try:
        with pytest.raises(DialError) as e:
            await Socks5UdpSession.open("127.0.0.1", server.sockets[0].getsockname()[1])
        assert e.value.code == "socks_protocol" and "port 0" in e.value.message
    finally:
        server.close()
    for bad in (b"\x00\x00\x00\x01\x7f", b"\x00\x00\x00\x03\x09ab", b"\x00\x00\x00\x03\x02\xff\xfe\x00\x35",
                b"\x00\x00\x00\x04\x00", b"\x00\x00\x00\x09"):
        with pytest.raises(DialError):
            parse_udp_header(bad)
    proto = _Proto(source=("192.0.2.1", 5000))  # a datagram from anyone but the relay is dropped
    proto.datagram_received(b"x", ("192.0.2.2", 5000))
    proto.datagram_received(b"y", ("::ffff:192.0.2.1", 5000, 0, 0))
    assert proto.foreign == 1 and proto.queue.qsize() == 1


async def test_relay_tcp_request_joins_one_loopback_connection_to_the_destination(monkeypatch):
    """WebKit 0082 and mac 0037 (TURN over TCP and TLS): \\0\\0\\xfd with a SOCKS5 address gets a loopback
    port whose first connection reaches the destination through `open_tcp` (the route's gateway), bytes both ways;
    a second connection to it is refused, a blocked name or a relay without `open_tcp` gets code 2, and a destination
    that cannot be dialed closes the connection."""
    from lds.network.proxies.dialers import DialError, encode_socks5_addr
    from lds.network.udp_relay import LoopbackUdpRelay

    async def echo(reader, writer):
        while data := await reader.read(65536):
            writer.write(data.upper())
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    eport = server.sockets[0].getsockname()[1]
    dialed = []

    async def open_tcp(host, port):
        dialed.append((host, port))
        if host == "unreachable.test":
            raise DialError("connect_failed", "refused")
        return await asyncio.open_connection("127.0.0.1", eport)  # the gateway's work, here a direct connection

    loop = asyncio.get_running_loop()
    relay = LoopbackUdpRelay(None, open_tcp=open_tcp, blocked=frozenset({"tracker.test"}))
    bare = LoopbackUdpRelay(None)  # Chromium's: its TCP takes the proxy itself
    port, bare_port = await relay.start(), await bare.start()
    browser = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    browser.setblocking(False)

    async def ask(host, to=port):
        browser.sendto(b"\x00\x00\xfd" + encode_socks5_addr(host, 3478), ("127.0.0.1", to))
        return await asyncio.wait_for(loop.sock_recv(browser, 512), 5)

    try:
        answer = await ask("198.51.100.4")
        assert answer[:4] == b"\x00\x00\xfd\x00" and len(answer) == 6, answer
        (tcp_port,) = struct.unpack("!H", answer[4:])
        r, w = await asyncio.open_connection("127.0.0.1", tcp_port)
        w.write(b"allocate")
        await w.drain()
        assert await asyncio.wait_for(r.readexactly(8), 5) == b"ALLOCATE"
        assert dialed == [("198.51.100.4", 3478)]
        with pytest.raises(OSError):  # one connection per request: the port is closed now
            await asyncio.open_connection("127.0.0.1", tcp_port)
        w.close()
        assert await ask("turn.tracker.test") == b"\x00\x00\xfd\x02\x00\x00"
        assert await ask("198.51.100.4", bare_port) == b"\x00\x00\xfd\x02\x00\x00"
        (bad_port,) = struct.unpack("!H", (await ask("unreachable.test"))[4:])
        r2, w2 = await asyncio.open_connection("127.0.0.1", bad_port)
        assert await asyncio.wait_for(r2.read(10), 5) == b""  # closed: the destination could not be dialed
        w2.close()
        await asyncio.sleep(0.1)
        snap = relay.snapshot()
        assert snap["tcp_opened"] == 1 and snap["tcp_failed"] == 1 and snap["tcp_refused"] == 1, snap
        assert snap["tcp_bytes_up"] == 8 and snap["tcp_bytes_down"] == 8, snap
        monkeypatch.setattr("lds.network.udp_relay.TCP_ACCEPT_S", 0.2)  # nobody connects: the port closes
        (idle_port,) = struct.unpack("!H", (await ask("198.51.100.5"))[4:])
        await asyncio.sleep(0.5)
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", idle_port)
    finally:
        browser.close()
        await relay.stop()
        await bare.stop()
        server.close()



async def test_relay_tls_request_carries_safaris_turn_tls_and_checks_the_name(tmp_path, monkeypatch):
    """WebKit 0083: \\0\\0\\xfc with an address and a name gets a loopback port whose connection carries
    the plaintext of a TLS connection made to the address through `open_tcp` (lds.runtime.tls_proxy.stream): Safari's
    TURN ClientHello (curl-impersonate's model, ALPN off; SNI for a name, none for an IP), the certificate checked for
    the name with curl_cffi's trust. An untrusted certificate, another name's, or a name's for an IP closes the
    connection; a relay without `open_tls` refuses the request (code 2)."""
    pytest.importorskip("curl_cffi")
    import curl_cffi.curl

    from lds.diagnostics.tls_echo import ja4, parse_client_hello
    from lds.network.proxies.dialers import encode_socks5_addr
    from lds.network.udp_relay import LoopbackUdpRelay
    from lds.runtime.tls_proxy import stream
    from lds.runtime.tls_proxy.ca import LocalCA
    from tests.conftest import SAFARI_TURN_JA4, tls_turn_server

    ca, stranger = LocalCA(tmp_path / "ca"), LocalCA(tmp_path / "stranger")
    monkeypatch.setattr(curl_cffi.curl, "DEFAULT_CACERT", str(ca.ca_cert_path))  # curl_cffi's trust (the proxy's)
    hellos: list[bytes] = []
    server = {"port": 0}

    async def open_tcp(host, port):
        assert (host, port) == ("198.51.100.4", 5349)
        return await asyncio.open_connection("127.0.0.1", server["port"])

    async def open_tls(host, port, name):
        return await stream.open_tls(open_tcp, host, port, name, "safari270")

    loop = asyncio.get_running_loop()
    relay = LoopbackUdpRelay(None, open_tcp=open_tcp, open_tls=open_tls)
    tcp_only = LoopbackUdpRelay(None, open_tcp=open_tcp)
    port, tcp_only_port = await relay.start(), await tcp_only.start()
    browser = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    browser.setblocking(False)

    async def connect(name, cert, to=port):
        server["port"] = tls_turn_server("127.0.0.1", cert, hellos, tmp_path)
        request = b"\x00\x00\xfc" + encode_socks5_addr("198.51.100.4", 5349) + bytes([len(name)]) + name.encode()
        browser.sendto(request, ("127.0.0.1", to))
        answer = await asyncio.wait_for(loop.sock_recv(browser, 512), 5)
        if answer[3]:
            return answer
        r, w = await asyncio.open_connection("127.0.0.1", struct.unpack("!H", answer[4:])[0])
        w.write(b"allocate")
        await w.drain()
        got = await asyncio.wait_for(r.read(8), 20)
        w.close()
        return got

    try:
        assert await connect("turn.test", ca.leaf_for("turn.test")) == b"ALLOCATE"
        assert await connect("198.51.100.4", ca.leaf_for("198.51.100.4")) == b"ALLOCATE"
        named, by_ip = (parse_client_hello(h) for h in hellos)
        assert not named["alpn"] and not by_ip["alpn"], (named, by_ip)
        assert ja4(named) == SAFARI_TURN_JA4["name"] and ja4(by_ip) == SAFARI_TURN_JA4["ip"], (named, by_ip)
        assert b"turn.test" in hellos[0] and b"198.51.100.4" not in hellos[1]  # SNI for the name only
        assert await connect("turn.test", ca.leaf_for("other.test")) == b""  # another name's certificate
        assert await connect("198.51.100.4", ca.leaf_for("turn.test")) == b""  # a name's certificate for an IP
        assert await connect("turn.test", stranger.leaf_for("turn.test")) == b""  # untrusted
        assert await connect("turn.test", ca.leaf_for("turn.test"), tcp_only_port) == b"\x00\x00\xfc\x02\x00\x00"
        snap = relay.snapshot()
        assert snap["tcp_opened"] == 2 and snap["tcp_failed"] == 3, snap
        assert snap["last_error"].startswith("TLS "), snap
        assert snap["tcp_bytes_up"] == 16 and snap["tcp_bytes_down"] == 16, snap
    finally:
        browser.close()
        await relay.stop()
        await tcp_only.stop()
