"""The profile gateway and the UDP relay against a network that fails: the test bed's FaultRelay sits between
them and the lab's proxy or echo servers and drops, delays or refuses traffic while it flows."""

import asyncio
import socket
import time

import pytest

from lds.diagnostics.testlab import FaultRelay
from lds.network import udp_relay
from lds.network.gateway import Socks5Gateway
from lds.network.manager import NetworkManager
from lds.network.proxies.dialers import DialError, Socks5Dialer, encode_socks5_addr
from lds.network.proxies.socks5_udp import Socks5UdpSession, parse_udp_header


async def echo(reader, writer, payload: bytes = b"ping-lds", timeout: float = 5) -> bytes:
    writer.write(payload)
    await writer.drain()
    return await asyncio.wait_for(reader.readexactly(len(payload)), timeout)


async def test_the_fault_relay_drops_delays_and_refuses(lab):
    await lab.start_tcp_echo()
    await lab.start_udp_echo()
    tcp = await lab.start_fault_relay("tcp_echo")
    udp = await lab.start_fault_relay("udp_echo")
    r, w = await asyncio.open_connection(*lab.endpoints["tcp_echo_faulty"])
    assert await echo(r, w) == b"ping-lds"
    tcp.delay = 0.2
    t0 = time.monotonic()
    assert await echo(r, w) == b"ping-lds" and time.monotonic() - t0 >= 0.4  # both ways
    assert tcp.cut() == 2  # the client's and the upstream connection
    with pytest.raises((ConnectionResetError, asyncio.IncompleteReadError)):
        await echo(r, w)
    w.close()
    tcp.delay, tcp.drop = 0, True
    r, w = await asyncio.open_connection(*lab.endpoints["tcp_echo_faulty"])
    with pytest.raises((ConnectionResetError, asyncio.IncompleteReadError)):
        await echo(r, w)
    w.close()
    tcp.drop = False
    await tcp.refuse(True)
    with pytest.raises(ConnectionRefusedError):
        await asyncio.open_connection(*lab.endpoints["tcp_echo_faulty"])
    await tcp.refuse(False)  # the same port again
    r, w = await asyncio.open_connection(*lab.endpoints["tcp_echo_faulty"])
    assert await echo(r, w) == b"ping-lds"
    w.close()

    loop = asyncio.get_running_loop()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setblocking(False)
    s.connect(lab.endpoints["udp_echo_faulty"])
    try:
        s.send(b"one")
        assert await asyncio.wait_for(loop.sock_recv(s, 64), 5) == b"one"
        udp.drop = True
        s.send(b"lost")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(loop.sock_recv(s, 64), 0.3)
        udp.drop, udp.delay = False, 0.2
        t0 = time.monotonic()
        s.send(b"late")
        assert await asyncio.wait_for(loop.sock_recv(s, 64), 5) == b"late" and time.monotonic() - t0 >= 0.4
        await udp.refuse(True)
        s.send(b"refused")  # answered with ICMP port unreachable
        with pytest.raises(ConnectionRefusedError):
            await asyncio.wait_for(loop.sock_recv(s, 64), 5)
    finally:
        s.close()
    assert udp.stats["udp_dropped"] == 1 and lab.stats.udp_datagrams == 2  # "one" and "late" reached the echo


async def test_a_connection_to_a_target_that_is_down_is_closed_and_not_counted_by_cut():
    down = socket.socket()
    down.bind(("127.0.0.1", 0))
    target = down.getsockname()
    down.close()  # nothing listens there
    faults = FaultRelay(target)
    try:
        r, w = await asyncio.open_connection("127.0.0.1", await faults.start())
        assert await asyncio.wait_for(r.read(), 5) == b""
        w.close()
        assert faults.cut() == 0 and faults.stats["tcp_reset"] == 0
    finally:
        faults.close()


# ---- the profile's SOCKS5 gateway with a failing upstream proxy -----------------------------------------------------


async def gateway_to(lab, timeout: float = 15.0) -> tuple[Socks5Gateway, object]:
    """A gateway whose upstream is the lab's SOCKS5 proxy behind a FaultRelay; returns it and the relay."""
    await lab.start_tcp_echo()
    await lab.start_socks5()
    faults = await lab.start_fault_relay("socks5")
    gw = Socks5Gateway(Socks5Dialer(*lab.endpoints["socks5_faulty"], timeout=timeout), block_local=False)  # lab: loopback
    await gw.start()
    return gw, faults


async def through(gw: Socks5Gateway, lab, timeout: float = 5) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A CONNECT to the lab's TCP echo through the gateway, as Chromium makes it."""
    return await asyncio.wait_for(Socks5Dialer("127.0.0.1", gw.port).open_tcp(*lab.endpoints["tcp_echo"]), timeout)


async def test_the_gateway_answers_a_refusing_proxy_at_once_and_recovers(lab):
    gw, faults = await gateway_to(lab)
    try:
        await faults.refuse(True)
        t0 = time.monotonic()
        with pytest.raises(DialError) as e:
            await through(gw, lab)
        assert e.value.code == "proxy_refused" and "connection refused" in e.value.message  # SOCKS5 reply 5
        assert time.monotonic() - t0 < 2
        assert gw.snapshot()["failed"] == 1 and "connect call failed" in gw.snapshot()["last_error"].lower()
        await faults.refuse(False)
        r, w = await through(gw, lab)
        assert await echo(r, w) == b"ping-lds"
        w.close()
    finally:
        await gw.stop()


async def test_the_gateway_times_out_a_stalled_proxy_and_carries_a_slow_one(lab):
    gw, faults = await gateway_to(lab, timeout=0.5)
    try:
        faults.delay = 2  # the handshake answer comes after the dialer's timeout
        t0 = time.monotonic()
        with pytest.raises(DialError) as e:
            await through(gw, lab)
        assert e.value.message == "SOCKS5: host unreachable" and time.monotonic() - t0 < 1.5  # the gateway's reply 4
        assert "timed out" in gw.snapshot()["last_error"]
        faults.delay = 0.05  # slower than a LAN, within the timeout: carried, in order
        r, w = await through(gw, lab)
        for i in range(5):
            assert await echo(r, w, f"chunk-{i}".encode()) == f"chunk-{i}".encode()
        w.close()
    finally:
        await gw.stop()


async def test_a_proxy_that_dies_mid_stream_ends_the_tunnel(lab):
    gw, faults = await gateway_to(lab)
    try:
        r, w = await through(gw, lab)
        assert await echo(r, w) == b"ping-lds" and gw.snapshot()["active"] == 1
        faults.cut()
        with pytest.raises((ConnectionResetError, asyncio.IncompleteReadError)):
            await echo(r, w)  # the browser sees the connection end, not a hang
        w.close()
        for _ in range(50):
            if gw.snapshot()["active"] == 0:
                break
            await asyncio.sleep(0.05)
        assert gw.snapshot()["active"] == 0
        faults.drop = True  # the proxy resets every new connection: a SOCKS5 failure reply, no hang
        with pytest.raises(DialError):
            await through(gw, lab)
        faults.drop = False
        r, w = await through(gw, lab)
        assert await echo(r, w) == b"ping-lds"
        w.close()
    finally:
        await gw.stop()


# ---- the UDP relay (WebRTC in proxy mode) with a failing path -------------------------------------------------------


class Chrome:
    """What patch 0003 does: SOCKS5-framed datagrams from a WebRTC socket to the profile's relay on loopback."""

    def __init__(self, relay_port: int, peer: tuple[str, int]) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.relay, self.peer = ("127.0.0.1", relay_port), peer

    def send(self, payload: bytes) -> None:
        self.sock.sendto(b"\x00\x00\x00" + encode_socks5_addr(*self.peer) + payload, self.relay)

    async def recv(self, timeout: float = 5) -> bytes:
        data = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(self.sock, 65535), timeout)
        host, port, payload = parse_udp_header(data)
        assert (host, port) == self.peer
        return payload


async def udp_setup(lab, proxy: str = "socks5", peer: str = "udp_echo"):
    sh, sp = lab.endpoints[proxy]
    relay = udp_relay.LoopbackUdpRelay(lambda: Socks5UdpSession.open(sh, sp, timeout=2), block_local=False)  # loopback
    return relay, Chrome(await relay.start(), lab.endpoints[peer])


async def test_udp_loss_and_delay_on_the_path_keep_the_association(lab):
    await lab.start_socks5()
    await lab.start_udp_echo()
    path = await lab.start_fault_relay("udp_echo")  # between the proxy and the peer
    relay, chrome = await udp_setup(lab, peer="udp_echo_faulty")
    try:
        chrome.send(b"first")
        assert await chrome.recv() == b"first"
        path.drop = True
        for i in range(3):
            chrome.send(f"lost-{i}".encode())
        with pytest.raises(TimeoutError):
            await chrome.recv(timeout=0.3)
        path.drop, path.delay = False, 0.15
        t0 = time.monotonic()
        for i in range(3):
            chrome.send(f"late-{i}".encode())
        assert [await chrome.recv() for _ in range(3)] == [b"late-0", b"late-1", b"late-2"]  # in order
        assert time.monotonic() - t0 >= 0.3
        snap = relay.snapshot()
        assert snap["opened"] == 1 and snap["flows"] == 1 and snap["failed"] == 0  # one association throughout
        assert snap["datagrams_up"] == 7 and snap["datagrams_down"] == 4 and path.stats["udp_dropped"] == 3
    finally:
        await relay.stop()
        chrome.sock.close()


async def test_a_refusing_proxy_backs_off_then_the_relay_associates_again(lab, monkeypatch):
    monkeypatch.setattr(udp_relay, "_RETRY_AFTER_S", 0.3)
    await lab.start_socks5()
    await lab.start_udp_echo()
    control = await lab.start_fault_relay("socks5")
    await control.refuse(True)
    relay, chrome = await udp_setup(lab, proxy="socks5_faulty")
    try:
        chrome.send(b"x")
        for _ in range(50):
            if relay.stats["failed"]:
                break
            await asyncio.sleep(0.02)
        assert relay.stats["failed"] == 1 and "unreachable" in relay.stats["last_error"]
        chrome.send(b"within the back-off")
        await asyncio.sleep(0.05)
        assert relay.stats["dropped"] == 1 and lab.stats.udp_datagrams == 0  # not redialed, nothing leaked
        await control.refuse(False)
        await asyncio.sleep(0.35)
        chrome.send(b"after")
        assert await chrome.recv() == b"after"
        assert relay.snapshot()["opened"] == 1 and relay.stats["failed"] == 1
    finally:
        await relay.stop()
        chrome.sock.close()


async def test_a_cut_control_connection_ends_the_association_and_the_next_datagram_opens_one(lab):
    """RFC 1928: the association ends with its TCP connection. A proxy that drops it closes its UDP relay; the
    relay must not keep sending into it until the flow has been idle for idle_s (120 s)."""
    await lab.start_socks5()
    await lab.start_udp_echo()
    control = await lab.start_fault_relay("socks5")
    relay, chrome = await udp_setup(lab, proxy="socks5_faulty")
    try:
        chrome.send(b"before")
        assert await chrome.recv() == b"before"
        assert control.cut() == 2
        for _ in range(50):  # the flow ends with its control connection
            if relay.snapshot()["flows"] == 0:
                break
            await asyncio.sleep(0.02)
        assert relay.snapshot()["flows"] == 0
        chrome.send(b"after")
        assert await chrome.recv() == b"after"
        assert relay.snapshot()["opened"] == 2 and relay.stats["failed"] == 0
    finally:
        await relay.stop()
        chrome.sock.close()


async def test_a_session_hands_out_what_arrived_before_the_proxy_ended_it(lab):
    await lab.start_socks5()
    await lab.start_udp_echo()
    control = await lab.start_fault_relay("socks5")
    session = await Socks5UdpSession.open(*lab.endpoints["socks5_faulty"], timeout=2)
    try:
        session.send(*lab.endpoints["udp_echo"], b"queued")
        for _ in range(100):  # the echo is back in the session's queue, not read yet
            if not session._proto.queue.empty():
                break
            await asyncio.sleep(0.01)
        control.cut()
        await asyncio.sleep(0.05)
        assert await session.recv(timeout=1) == (*lab.endpoints["udp_echo"], b"queued")
        t0 = time.monotonic()
        with pytest.raises(DialError) as e:
            await session.recv(timeout=5)
        assert e.value.code == "udp_closed" and time.monotonic() - t0 < 1  # at once, not after the timeout
    finally:
        await session.close()


async def associate_and_close() -> tuple[asyncio.Server, socket.socket, list[int]]:
    """A broken SOCKS5 proxy: it answers UDP ASSOCIATE with a relay that never replies, then ends the association."""
    sink = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sink.bind(("127.0.0.1", 0))
    accepted = [0]

    async def serve(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        accepted[0] += 1
        await r.readexactly(3)  # 05 01 00: no auth
        w.write(b"\x05\x00")
        await r.readexactly(10)  # 05 03 00 01 0.0.0.0:0
        w.write(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + sink.getsockname()[1].to_bytes(2, "big"))
        await w.drain()
        w.close()

    return await asyncio.start_server(serve, "127.0.0.1", 0), sink, accepted


async def test_a_proxy_that_ends_every_association_at_once_is_not_redialed_per_datagram(monkeypatch):
    monkeypatch.setattr(udp_relay, "_RETRY_AFTER_S", 1)
    server, sink, accepted = await associate_and_close()
    port = server.sockets[0].getsockname()[1]
    # block_local off: the peer 192.0.2.1 (documentation range) counts as private to Python's ipaddress
    relay = udp_relay.LoopbackUdpRelay(lambda: Socks5UdpSession.open("127.0.0.1", port, timeout=2), block_local=False)
    chrome = Chrome(await relay.start(), ("192.0.2.1", 3478))
    try:
        t0 = time.monotonic()
        while time.monotonic() - t0 < 0.3:  # ICE retransmits
            chrome.send(b"binding request")
            await asyncio.sleep(0.02)
        snap = relay.snapshot()
        assert accepted[0] == 1 and snap["opened"] == 1 and snap["failed"] == 1 and snap["flows"] == 0, snap
        assert snap["dropped"] >= 5 and "ended the UDP association" in snap["last_error"]
    finally:
        await relay.stop()
        chrome.sock.close()
        server.close()
        sink.close()


async def test_the_udp_check_names_a_proxy_that_ended_the_association():
    server, sink, _ = await associate_and_close()
    try:
        t0 = time.monotonic()
        with pytest.raises(DialError) as e:
            await NetworkManager._udp_stun({"host": "127.0.0.1", "port": server.sockets[0].getsockname()[1]},
                                           "192.0.2.1:3478")
        assert e.value.code == "udp_closed" and time.monotonic() - t0 < 2  # not three 3 s timeouts as "no_reply"
    finally:
        server.close()
        sink.close()
