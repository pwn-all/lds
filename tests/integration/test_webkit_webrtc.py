"""WebRTC on the LDS WebKitGTK: with the session's UDP relay (patch 0009) a page's RTCPeerConnection
gathers host candidates under an mDNS name only, none with an address of this host, no ICE-TCP, and its STUN
requests leave through the profile's network: this host's UDP from LDS's relay on a direct network, the SOCKS5
relay of a proxy that relays UDP (its port is the server-reflexive one), nothing on a proxy without UDP. A Device
Lab session reports it (network.webrtc_ice) and has RTCPeerConnection as the Safari it claims.

Runs as lds with the LDS WebKitGTK prefix (LDS_WEBKIT_PREFIX) and curl_cffi (the route needs the 'tls' extra). The
STUN server listens on a non-loopback address of this host: librice ignores loopback server-reflexive addresses.
On macOS the same tests run on the Cocoa port (libwebrtc, mac patch 0017), which also keeps its network process's
sockets on loopback and announces no mDNS name on this Mac's LAN."""

import asyncio
import contextlib
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

import psutil
import pytest

from lds.devicelab import tls, webrtc
from lds.diagnostics.testlab import TestLab
from lds.runtime import tls_proxy, webkit
from tests.conftest import SAFARI_TURN_JA4, allow_local_destinations, no_webkitgtk, tls_turn_server, webkit_or_fail

pytestmark = [
    pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host"),
    pytest.mark.skipif(not tls_proxy.available(), reason="curl_cffi (the 'tls' extra) is not installed"),
]
TARGET = "safari270_ios"


def host_addresses() -> set[str]:
    return {a.address.split("%")[0] for addrs in psutil.net_if_addrs().values() for a in addrs if a.family.name in
            ("AF_INET", "AF_INET6")}  # fmt: skip


def private_ipv4() -> str:
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family != socket.AF_INET:
                continue
            ip = ipaddress.ip_address(a.address)
            if ip.version == 4 and not ip.is_loopback and not ip.is_link_local:
                return str(ip)
    pytest.skip("no non-loopback IPv4 on this host")


async def network(api, spec):
    r = await api.post("/networks", json=spec)
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize("kind", ["direct", "socks5", "http"])
async def test_ice_leaves_through_the_profiles_network_and_offers_no_host_address(api, container, kind):
    webkit_or_fail()
    await allow_local_destinations(api)
    lab = TestLab(host=private_ipv4())
    await lab.start_stun()
    browser = {}
    if kind == "socks5":
        await lab.start_socks5()
        h, p = lab.endpoints["socks5"]
        browser["network_id"] = await network(api, {"name": "s5", "kind": "socks5",
                                                    "proxy": {"host": h, "port": p, "udp_associate": True}})  # fmt: skip
    elif kind == "http":
        await lab.start_http_proxy()
        h, p = lab.endpoints["http_proxy"]
        browser["network_id"] = await network(api, {"name": "http", "kind": "http", "proxy": {"host": h, "port": p}})
    route = await tls.open_route(container, browser, TARGET)
    assert isinstance(route, tls.Route), route
    stun = "{}:{}".format(*lab.endpoints["stun"])
    try:
        lines = await asyncio.to_thread(webrtc.probe, {}, route, stun)
        expected = await webrtc.exit_through(route, stun)
        relayed = route.udp.stats["datagrams_up"]
    finally:
        await route.close()
        await lab.stop()
    cands = webrtc.parse(lines)
    hosts = [c for c in cands if c["type"] == "host"]
    assert hosts and all(c["address"].endswith(".local") for c in hosts), lines  # Safari's mDNS host candidates
    assert {c["protocol"] for c in cands} == {"udp"} and all(c["raddr"] in ("", "0.0.0.0") for c in cands), lines
    srflx = [c for c in cands if c["type"] == "srflx"]
    mine = host_addresses()
    assert not any(c["address"] in mine for c in hosts), lines
    if kind == "http":  # resolve only: nothing reached the STUN server, no server-reflexive candidate
        assert not srflx and not lab.stats.stun_from and expected is None, lines
        return
    assert relayed and lab.stats.stun_from, lines
    assert {c["address"] for c in srflx} == {expected}, (lines, expected)
    seen_ports = {port for _h, port in lab.stats.stun_from}
    assert {int(line.split()[5]) for line in lines if " typ srflx" in line} <= seen_ports  # the port STUN saw
    if kind == "socks5":  # every STUN request came from the SOCKS5 relay, none from WebKit or this host directly
        assert seen_ports <= set(lab.stats.udp_relay_ports), (seen_ports, lab.stats.udp_relay_ports)


# a data channel offer with one STUN server, its sockets kept open for 8 s
HOLD = """const pc = new RTCPeerConnection({iceServers: [{urls: 'stun:' + __STUN__}]});
const lines = [];
pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) lines.push(e.candidate.candidate); };
pc.createDataChannel('lds');
await pc.setLocalDescription(await pc.createOffer());
await new Promise((done) => setTimeout(done, 8000));
return JSON.stringify(lines);"""


def network_process_sockets(found: set[str], seconds: float) -> None:
    """The internet sockets of the LDS WebKit's network processes (lsof's protocol and name columns), for `seconds`."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(1)
        pids = subprocess.run(["pgrep", "-f", "LDS/lds-webkit-.*com.apple.WebKit.Networking"], capture_output=True,
                              text=True).stdout  # fmt: skip
        for pid in pids.split():
            out = subprocess.run(["lsof", "-nP", "-a", "-p", pid, "-i"], capture_output=True, text=True).stdout
            found |= {" ".join(line.split()[7:]) for line in out.splitlines()[1:]}


@pytest.mark.skipif(sys.platform != "darwin", reason="the Cocoa port's network process (mac patch 0017)")
async def test_cocoa_ice_stays_on_loopback_and_announces_no_mdns_name(api, container):
    """Mac 0017: while a page gathers with a STUN server, the network process's only UDP socket is the one to the
    session's relay on 127.0.0.1, and the page's mDNS host name resolves nowhere on this Mac's LAN."""
    webkit_or_fail()
    await allow_local_destinations(api)
    lab = TestLab(host=private_ipv4())
    await lab.start_stun()
    route = await tls.open_route(container, {}, TARGET)
    assert isinstance(route, tls.Route), route
    found: set[str] = set()
    watcher = threading.Thread(target=network_process_sockets, args=(found, 10))
    watcher.start()
    script = HOLD.replace("__STUN__", json.dumps("{}:{}".format(*lab.endpoints["stun"])))
    try:
        out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=script,
                                      build_features=("webrtc",), webrtc_relay=route.udp_port, proxy=route.url,
                                      timeout_ms=30000)  # fmt: skip
        lines = json.loads(out["result"])
    finally:
        watcher.join()
        await route.close()
        await lab.stop()
    udp = [s for s in found if s.startswith("UDP")]
    assert udp and all(s.startswith("UDP 127.0.0.1:") and f"->127.0.0.1:{route.udp_port}" in s for s in udp), found
    names = {c["address"] for c in webrtc.parse(lines) if c["type"] == "host"}
    assert names and all(n.endswith(".local") for n in names), lines
    for name in names:  # mDNSResponder would answer a name this Mac registered at once; nothing did
        with pytest.raises(socket.gaierror):
            await asyncio.to_thread(socket.getaddrinfo, name, None)


# the second connection after the first one's host candidate: WebKit's mDNS name of a document and address is kept
# once its registration answered (WebMDNSRegister), so two registrations at once get a name each, in Safari too
TURN_TWICE = """const turn = {iceServers: [{urls: 'turn:' + __TURN__ + '?transport=udp', username: 'u', credential: 'p'}]};
const lines = [];
for (const pc of [new RTCPeerConnection(turn), new RTCPeerConnection(turn)]) {
  const host = new Promise((done) => { setTimeout(done, 3000); pc.onicecandidate = (e) => {
    if (e.candidate && e.candidate.candidate) { lines.push(e.candidate.candidate); if (/ typ host/.test(e.candidate.candidate)) done(); }
  }; });
  pc.createDataChannel('lds');
  await pc.setLocalDescription(await pc.createOffer());
  await host;
}
await new Promise((done) => setTimeout(done, 4000));
return JSON.stringify(lines);"""


TURN_URLS = """const out = {};
for (const q of ['', '?transport=udp', '?transport=tcp', '?TRANSPORT=udp', '?foo=1', '?transport=udp&x=1']) {
  try { new RTCPeerConnection({iceServers: [{urls: 'turn:192.0.2.1:3478' + q, username: 'u', credential: 'p'}]});
        out[q] = 'ok'; } catch (e) { out[q] = e.name; }
}
return JSON.stringify(out);"""


async def test_a_turn_url_takes_one_transport_parameter_as_safari(api, container):
    """Patch 0065: a TURN URL with a transport parameter is accepted, any other query is a SyntaxError, as in Safari
    27.2 (WebKit 319365@main); 2.54.3 alone refused every TURN URL with a query string."""
    webkit_or_fail()
    route = await tls.open_route(container, {}, TARGET)
    assert isinstance(route, tls.Route), route
    try:
        out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=TURN_URLS,
                                      build_features=("webrtc",), webrtc_relay=route.udp_port, proxy=route.url)
    finally:
        await route.close()
    want = {"": "ok", "?transport=udp": "ok", "?transport=tcp": "ok", "?TRANSPORT=udp": "ok", "?foo=1": "SyntaxError",
            "?transport=udp&x=1": "SyntaxError"}  # fmt: skip
    if sys.platform == "darwin":  # Cocoa: libwebrtc's own TURN URL check (Safari's) takes the name in lower case
        want["?TRANSPORT=udp"] = "InvalidAccessError"
    assert json.loads(out["result"]) == want, out


async def test_a_turn_server_does_not_end_the_web_process(api, container):
    """Two RTCPeerConnections with a TURN server, as fingerprinting pages' WebRTC checks make
    (patch 0040): librice takes the TURN configs it gathers with and WebKit freed them again (free(): invalid pointer,
    the web process ended). The gathering goes on; the allocation fails (no TURN server there, bug 310005)."""
    webkit_or_fail()
    await allow_local_destinations(api)
    lab = TestLab(host=private_ipv4())
    await lab.start_stun()
    route = await tls.open_route(container, {}, TARGET)
    assert isinstance(route, tls.Route), route
    script = TURN_TWICE.replace("__TURN__", json.dumps("{}:{}".format(*lab.endpoints["stun"])))
    try:
        out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=script,
                                      build_features=("webrtc",), webrtc_relay=route.udp_port, proxy=route.url,
                                      timeout_ms=20000)  # fmt: skip
    finally:
        await route.close()
        await lab.stop()
    lines = json.loads(out["result"])
    hosts = [c for c in webrtc.parse(lines) if c["type"] == "host"]
    if sys.platform == "darwin":  # Cocoa: WebMDNSRegister keeps one name per document and address, as in Safari
        assert len({line.split()[5] for line in lines if " typ host" in line}) == 2, out  # each its own socket
        assert len({c["address"] for c in hosts}) == 1 and hosts[0]["address"].endswith(".local"), out
        return
    assert len({c["address"] for c in hosts}) == 2, out  # both connections gathered, each its own mDNS name


TURN_RELAY = """const pc = new RTCPeerConnection({iceTransportPolicy: 'relay',
  iceServers: [{urls: 'turn:' + __TURN__ + '?transport=udp', username: 'lds', credential: 'pw'}]});
const lines = [];
pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) lines.push(e.candidate.candidate); };
pc.createDataChannel('lds');
await pc.setLocalDescription(await pc.createOffer());
await new Promise((done) => setTimeout(done, 5000));
return JSON.stringify(lines);"""


def free_udp_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


async def test_a_turn_server_gives_relay_candidates_through_the_sessions_relay(api, container, tmp_path):
    """On 2.54.3 TURN allocates from WebKit's own local socket (bug 310005), which patch 0009 points at
    LDS's UDP relay: a coturn server gives the page relay candidates on its address, and only LDS's relay talked to it."""
    webkit_or_fail()
    turn = shutil.which("turnserver") or pytest.skip("no coturn's turnserver (apt install coturn)")
    await allow_local_destinations(api)
    ip = private_ipv4()
    port = free_udp_port(ip)
    log = tmp_path / "turn.log"
    proc = subprocess.Popen([turn, "-n", "--listening-ip", ip, "--relay-ip", ip, "--listening-port", str(port),
                             "--min-port", "49160", "--max-port", "49260", "--lt-cred-mech", "--user", "lds:pw",
                             "--realm", "lds.test", "--no-tls", "--no-dtls", "--no-cli", "--no-tcp",
                             "--userdb", str(tmp_path / "turn.db"), "--pidfile", str(tmp_path / "turn.pid"),
                             "--log-file", str(log), "--simple-log", "--verbose"])  # fmt: skip
    route = await tls.open_route(container, {}, TARGET)
    assert isinstance(route, tls.Route), route
    try:
        await asyncio.sleep(1)  # the listener opens
        out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async",
                                      script=TURN_RELAY.replace("__TURN__", json.dumps(f"{ip}:{port}")),
                                      build_features=("webrtc",), webrtc_relay=route.udp_port, proxy=route.url,
                                      timeout_ms=20000)  # fmt: skip
    finally:
        await route.close()
        proc.terminate()
        proc.wait(10)
    lines = json.loads(out["result"])
    relays = [c for c in webrtc.parse(lines) if c["type"] == "relay"]
    assert relays and {c["address"] for c in relays} == {ip}, (lines, log.read_text())
    assert all(c["type"] == "relay" for c in webrtc.parse(lines)), lines  # iceTransportPolicy relay


TURN_STREAM = """const pc = new RTCPeerConnection({iceTransportPolicy: 'relay',
  iceServers: [{urls: __URLS__, username: __USER__, credential: __PASS__}]});
const lines = [];
pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) lines.push(e.candidate.candidate); };
pc.createDataChannel('lds');
await pc.setLocalDescription(await pc.createOffer());
await new Promise((done) => setTimeout(done, 8000));
return JSON.stringify(lines);"""


def tcp_peers_of(
    targets: set[tuple[str, int]], found: dict[int, set[str]], webkit_off_loopback: set[str], seconds: float
) -> None:
    """For `seconds`: the processes with a TCP connection to one of `targets` (pid -> local ends), and every peer off
    loopback of a WebKit process (its name and the peer; psutil sees every user's sockets as root or Administrator)."""
    names: dict[int, str] = {}
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            conns = [(c.pid, c) for c in psutil.net_connections("tcp")]
        except psutil.AccessDenied:  # macOS without root: this user's processes, one by one
            conns = []
            for proc in psutil.process_iter():
                with contextlib.suppress(psutil.Error):
                    conns += [(proc.pid, c) for c in proc.net_connections("tcp")]
        for pid, c in conns:
            if not c.raddr or not pid:
                continue
            if (c.raddr.ip, c.raddr.port) in targets:
                found.setdefault(pid, set()).add(f"{c.laddr.ip}:{c.laddr.port}")
            if not ipaddress.ip_address(c.raddr.ip.split("%")[0]).is_loopback:
                if pid not in names:
                    with contextlib.suppress(psutil.Error):
                        names[pid] = psutil.Process(pid).name()
                if "WebKit" in names.get(pid, ""):  # WebKitNetworkProcess, com.apple.WebKit.Networking
                    webkit_off_loopback.add(f"{names[pid]} -> {c.raddr.ip}:{c.raddr.port}")
        time.sleep(0.2)


def coturn(tmp_path, ip: str) -> tuple[subprocess.Popen[bytes], int, int, str]:
    """A coturn on `ip` with TCP and TLS listeners only (--no-udp) and a certificate for `ip`: (process, TCP port, TLS
    port, the certificate's file)."""
    turn = shutil.which("turnserver") or pytest.skip("no coturn's turnserver (apt install coturn; or LDS_TEST_TURN)")
    port = free_udp_port(ip)
    with socket.socket() as s:  # a free TCP port for coturn's TLS listener
        s.bind((ip, 0))
        tls_port = s.getsockname()[1]
    cert, key = tmp_path / "turn.pem", tmp_path / "turn.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-subj", "/CN=lds-turn", "-addext", f"subjectAltName=IP:{ip}", "-days", "1", "-keyout", str(key),
                    "-out", str(cert)], check=True, capture_output=True)  # fmt: skip
    proc = subprocess.Popen([turn, "-n", "--listening-ip", ip, "--relay-ip", ip, "--listening-port", str(port),
                             "--tls-listening-port", str(tls_port), "--cert", str(cert), "--pkey", str(key),
                             "--min-port", "49260", "--max-port", "49360", "--lt-cred-mech", "--user", "lds:pw",
                             "--realm", "lds.test", "--no-udp", "--no-dtls", "--no-cli",
                             "--userdb", str(tmp_path / "turn.db"), "--pidfile", str(tmp_path / "turn.pid"),
                             "--log-file", str(tmp_path / "turn.log"), "--simple-log", "--verbose"])  # fmt: skip
    return proc, port, tls_port, str(cert)


def cocoa_or_turn_tls() -> bool:
    """TURN's TLS is Safari's: Network.framework's on macOS, the relay's on GTK and Windows (0083)."""
    return sys.platform == "darwin" or "webrtc_turn_tls" in webkit.features()


@pytest.mark.parametrize("transport", ["tcp", "tls"])
@pytest.mark.parametrize("kind", ["direct", "http"])
async def test_turn_over_tcp_and_tls_goes_through_the_profiles_network(
    api, container, tmp_path, monkeypatch, transport, kind
):
    """WebKit 0082, mac 0037: a TURN server over TCP (turn:...?transport=tcp) or TLS (turns: without a
    transport, TLS over TCP as in Safari) gives the page relay candidates; the network process asks the session's relay
    for each connection, and the relay makes it through the route's gateway: on an HTTP proxy network (no UDP at all)
    the proxy CONNECTs to the TURN server, only LDS holds a connection to it and no WebKit process holds TCP to anything
    but loopback. A local coturn (TCP and TLS listeners only), or the one LDS_TEST_TURN names ("host:tcp_port:tls_port",
    LDS_TEST_TURN_AUTH "user:password", LDS_TEST_TURN_CA its certificate unless the host's trust has it: Windows and
    macOS have no coturn; on macOS Network.framework checks TLS with the system's trust only). On GTK and Windows the
    relay makes the TLS (0083) with curl_cffi's trust, in this process."""
    webkit_or_fail()
    if "webrtc_tcp_relay" not in webkit.features() or (transport == "tls" and not cocoa_or_turn_tls()):
        pytest.fail("this LDS WebKit has no webrtc_tcp_relay or webrtc_turn_tls (patches 0082, 0083; mac 0037)")
    await allow_local_destinations(api)
    proc, user, password = None, "lds", "pw"
    if external := os.environ.get("LDS_TEST_TURN"):
        host, port_s, tls_s = external.rsplit(":", 2)
        port, tls_port, cert = int(port_s), int(tls_s), os.environ.get("LDS_TEST_TURN_CA")
        user, _, password = os.environ.get("LDS_TEST_TURN_AUTH", "lds:pw").partition(":")
        relay_ips = {socket.gethostbyname(host)}
    else:
        host = private_ipv4()
        relay_ips = {host}
        proc, port, tls_port, cert = coturn(tmp_path, host)
    lab, browser = TestLab(host=private_ipv4()), {}
    if kind == "http":
        await lab.start_http_proxy()
        h, p = lab.endpoints["http_proxy"]
        browser["network_id"] = await network(api, {"name": "http", "kind": "http", "proxy": {"host": h, "port": p}})
    route = await tls.open_route(container, browser, TARGET)
    assert isinstance(route, tls.Route), route
    target_port = tls_port if transport == "tls" else port
    url = f"turns:{host}:{tls_port}" if transport == "tls" else f"turn:{host}:{port}?transport=tcp"
    if transport == "tcp" and kind == "http" and sys.platform != "darwin":
        url = url.replace("?transport=", "?TRANSPORT=")
    found: dict[int, set[str]] = {}
    off: set[str] = set()
    targets = {(ip, target_port) for ip in relay_ips}
    watcher = threading.Thread(target=tcp_peers_of, args=(targets, found, off, 14))
    if cert:
        import curl_cffi.curl

        monkeypatch.setattr(curl_cffi.curl, "DEFAULT_CACERT", cert)  # the relay's TLS (0083) trusts coturn's
    script = TURN_STREAM.replace("__URLS__", json.dumps([url]))
    script = script.replace("__USER__", json.dumps(user)).replace("__PASS__", json.dumps(password))
    try:
        await asyncio.sleep(1)  # the listeners open
        watcher.start()
        out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=script,
                                      build_features=("webrtc",), webrtc_relay=route.udp_port, proxy=route.url,
                                      timeout_ms=30000)  # fmt: skip
        stats = route.udp.snapshot()
        watcher.join()
    finally:
        await route.close()
        await lab.stop()
        if proc is not None:
            proc.terminate()
            proc.wait(10)
    lines = json.loads(out["result"])
    relays = [c for c in webrtc.parse(lines) if c["type"] == "relay"]
    log = (tmp_path / "turn.log").read_text()[-3000:] if proc is not None else ""
    assert relays and {c["address"] for c in relays} <= relay_ips, (lines, stats, log)
    assert stats["tcp_opened"] >= 1 and stats["tcp_bytes_down"] > 0 and stats["datagrams_up"] == 0, stats
    assert set(found) == {os.getpid()}, found  # only LDS's gateway (or the lab's proxy, here in-process) reached it
    assert not off, off  # no WebKit process held TCP off loopback
    if kind == "http":
        assert {f"{ip}:{target_port}" for ip in relay_ips} & set(lab.stats.tcp_connects) or (
            f"{host}:{target_port}" in lab.stats.tcp_connects), lab.stats.tcp_connects  # fmt: skip


@pytest.mark.parametrize("form", ["ip", "name", "ip_with_a_names_certificate", "ip_transport_udp"])
async def test_turn_over_tls_sends_safaris_client_hello(api, container, tmp_path, monkeypatch, form):
    """WebKit 0083 (on macOS mac 0037, Network.framework's own): a turns: server sees Safari's TURN
    ClientHello from a session, no ALPN, SNI for a name and none for an IP (SAFARI_TURN_JA4, captured from the Mac
    host's Safari WebKit). On GTK and Windows the session's relay makes the handshake (curl-impersonate's model, ALPN
    off) and checks the certificate for the URL's host: a certificate for a name fails a turns: URL by IP, as in
    Safari. turns: with transport=udp is TLS over TCP too (Safari sends no DTLS). The name resolves through the
    relay (its cache, filled here as the network's DNS would answer)."""
    import curl_cffi.curl

    from lds.diagnostics.tls_echo import hello_fields, ja4, parse_client_hello
    from lds.runtime.tls_proxy.ca import LocalCA

    webkit_or_fail()
    cocoa = sys.platform == "darwin"
    if not cocoa_or_turn_tls():
        pytest.fail("this LDS WebKit has no webrtc_turn_tls (patch 0083): rebuild it")
    await allow_local_destinations(api)
    ip, name, hellos = private_ipv4(), "turn.lds.test", []
    ca = LocalCA(tmp_path / "ca")
    monkeypatch.setattr(curl_cffi.curl, "DEFAULT_CACERT", str(ca.ca_cert_path))  # the relay's trust, in this process
    port = tls_turn_server(ip, ca.leaf_for(name if form in ("name", "ip_with_a_names_certificate") else ip), hellos,
                           tmp_path)  # fmt: skip
    url = f"turns:{name if form == 'name' else ip}:{port}" + ("?transport=udp" if form == "ip_transport_udp" else "")
    route = await tls.open_route(container, {}, TARGET)
    assert isinstance(route, tls.Route) and route.udp is not None, route
    route.udp._names[(name, 1)] = (time.monotonic() + 60, [ip])  # (name, DNS type A), as the relay caches it
    script = TURN_STREAM.replace("__URLS__", json.dumps([url]))
    script = script.replace("__USER__", json.dumps("lds")).replace("__PASS__", json.dumps("pw"))
    try:
        await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=script,
                                build_features=("webrtc",), webrtc_relay=route.udp_port, proxy=route.url,
                                timeout_ms=30000)  # fmt: skip
        stats = route.udp.snapshot()
    finally:
        await route.close()
    assert hellos, stats
    hello = parse_client_hello(hellos[0])
    want = SAFARI_TURN_JA4["name" if form == "name" else "ip"]
    assert ja4(hello) == want and not hello["alpn"], hello_fields(hello)
    assert (name.encode() in hellos[0]) == (form == "name"), hellos[0]  # SNI: the name only
    if cocoa:  # Network.framework checks the certificate with this Mac's trust only (the test CA is not in it)
        return
    if form == "ip_with_a_names_certificate":
        assert not stats["tcp_opened"] and "IPv4 address" in (stats["last_error"] or ""), stats
    else:
        assert stats["tcp_opened"] >= 1 and stats["tcp_bytes_down"] > 0 and not stats["datagrams_up"], stats


@pytest.mark.parametrize("tier", [2, 3])
async def test_a_pages_stun_shows_the_exit_where_the_proxy_does_not_carry_it(api, container, tier):
    """The session's relay answers what the proxy does not carry. Tier 3, an HTTP proxy (no UDP):
    the exit IP of the session's check on start, nothing reaches the STUN server. Tier 2, a SOCKS5 proxy that relays
    UDP only to the redirect server's port: that server's real mapping through the proxy, given from the server the
    page asked. Never an address of this host; the report row says which tier answered."""
    webkit_or_fail()
    await allow_local_destinations(api)
    lab = TestLab(host=private_ipv4())
    await lab.start_stun()
    stun_host, stun_port = lab.endpoints["stun"]
    if tier == 3:
        await lab.start_http_proxy()
        h, p = lab.endpoints["http_proxy"]
        net = await network(api, {"name": "http", "kind": "http", "proxy": {"host": h, "port": p}})
        page = f"{stun_host}:{stun_port}"
    else:
        await lab.start_socks5(udp_ports=frozenset({stun_port}))
        h, p = lab.endpoints["socks5"]
        net = await network(api, {"name": "s5 web ports", "kind": "socks5",
                                  "proxy": {"host": h, "port": p, "udp_associate": True}})  # fmt: skip
        current = (await api.get("/networks/settings")).json()
        r = await api.put("/networks/settings", json={**current, "stun_redirect_servers": [f"{stun_host}:{stun_port}"]})
        assert r.status_code == 200, r.text
        page = f"{stun_host}:19302"  # a port this proxy drops
    route = await tls.open_route(container, {"network_id": net}, TARGET, start_check={"summary": {"ip": "203.0.113.77"}})
    assert isinstance(route, tls.Route), route
    try:
        lines = await asyncio.to_thread(webrtc.probe, {}, route, page)
        expected = await webrtc.exit_through(route, page)
        stats = dict(route.udp.stats)
        reason = webrtc.tiers(route)
    finally:
        await route.close()
        await lab.stop()
    cands = webrtc.parse(lines)
    srflx = {c["address"] for c in cands if c["type"] == "srflx"}
    assert not srflx & host_addresses() or tier == 2, lines  # tier 2 here: the lab's proxy is on this host
    assert all(c["address"].endswith(".local") for c in cands if c["type"] == "host"), lines
    if tier == 3:
        assert srflx == {"203.0.113.77"} == {expected} and not lab.stats.stun_from, (lines, expected)
        assert stats["stun_tier3"] >= 1 and "tier 3" in reason, (stats, reason)
    else:
        assert srflx == {expected} and expected == stun_host, (lines, expected)  # what the server saw: the proxy
        assert lab.stats.stun_from and {port for _h, port in lab.stats.stun_from} <= set(lab.stats.udp_relay_ports)
        assert stats["stun_tier2"] >= 1 and "tier 2" in reason, (stats, reason)


@pytest.mark.skipif(sys.platform != "linux", reason="GTK relay environment")
async def test_empty_relay_does_not_offer_interface_candidates(monkeypatch):
    webkit_or_fail()
    launch = webkit._launch

    def empty_relay(*args, **kwargs):
        session = launch(*args, **kwargs)
        session.procenv["LDS_WEBRTC_UDP_RELAY"] = ""
        return session

    monkeypatch.setattr(webkit, "_launch", empty_relay)
    script = """
      const pc = new RTCPeerConnection(), lines = [];
      pc.onicecandidate = e => { if (e.candidate?.candidate) lines.push(e.candidate.candidate); };
      pc.createDataChannel('test');
      await pc.setLocalDescription(await pc.createOffer());
      await new Promise(done => setTimeout(done, 3000));
      pc.close();
      return JSON.stringify(lines);
    """
    out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=script,
                                  build_features=("webrtc",), webrtc_relay=1)
    assert json.loads(out["result"]) == []


@pytest.mark.skipif(sys.platform != "linux", reason="GTK Rice relay")
async def test_ipv6_ice_uses_the_loopback_relay():
    """Record the relay protocol only. No request is forwarded to a STUN or TURN server."""
    webkit_or_fail()
    host = "2001:db8::2"
    packed = ipaddress.ip_address(host).packed
    requests = []

    class Relay(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            requests.append(data)
            if data.startswith(b"\x00\x00\xfc"):
                self.transport.sendto(b"\x00\x00\xfc\x01\x00\x00", addr)

    relay, _ = await asyncio.get_running_loop().create_datagram_endpoint(Relay, local_addr=("127.0.0.1", 0))
    script = """
      const pc = new RTCPeerConnection({iceServers: [
        {urls: 'stun:[2001:db8::2]:3478'},
        {urls: 'turns:[2001:db8::2]:5349', username: 'u', credential: 'p'}]});
      const hosts = [];
      pc.onicecandidate = e => {
        const line = e.candidate?.candidate;
        if (line?.includes(' typ host')) hosts.push(line.split(' ')[4]);
      };
      pc.createDataChannel('test');
      await pc.setLocalDescription(await pc.createOffer());
      await new Promise(done => setTimeout(done, 3000));
      pc.close();
      return JSON.stringify(hosts);
    """
    try:
        out = await asyncio.to_thread(webkit.run, {}, "about:blank", action="call_async", script=script,
                                      build_features=("webrtc",), webrtc_relay=relay.get_extra_info("sockname")[1])
    finally:
        relay.close()
    hosts = json.loads(out["result"])
    assert len(hosts) == 1 and hosts[0].endswith(".local")
    assert any(d.startswith(b"\x00\x00\x00\x04" + packed + (3478).to_bytes(2, "big")) for d in requests)
    assert b"\x00\x00\xfc\x04" + packed + (5349).to_bytes(2, "big") + bytes([len(host)]) + host.encode() in requests
