"""LDS-patched Chromium: --lds-quic-relay (patch 0018) carries QUIC/HTTP-3 of a profile behind
its SOCKS5 proxy through the profile's UDP relay (--lds-udp-relay, patch 0003). Stock Chromium never speaks QUIC
through a SOCKS proxy. The page's origin `h3.test` is reached through a test SOCKS5 proxy and advertises HTTP/3 with
Alt-Svc; a test relay on loopback plays the profile runtime's LoopbackUdpRelay: it answers name lookups (FRAG 0xFE)
with 192.0.2.10 (TEST-NET-1, not routed) and forwards SOCKS5-framed datagrams. Launched directly with Playwright,
with LDS's --host-resolver-rules, so this machine's DNS knows no name.

Needs a build installed by native/chromium/build.sh; LDS_NATIVE_CHROME names its `chrome`. Each test skips when the
build's lds-build.json does not list quic_udp_relay. The HTTP/3 test also needs Chromium's own QUIC server
(LDS_QUIC_SERVER, from `ninja -C out/lds quic_server` in the build tree) and skips without it. Runs as a regular user.
"""

import asyncio
import base64
import contextlib
import datetime
import hashlib
import os
import select
import socket
import ssl
import struct
import subprocess
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_native_network import RULES
from tests.integration.test_native_switches import FEATURES, NATIVE, needs, run_headless

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

HOST = "h3.test"
FAKE_IP = "192.0.2.10"  # what the relay answers for HOST; only the relay knows where it is

# Fetches until one goes over HTTP/3 or `tries` ran out; the protocol of each.
FETCHES = """async tries => { const seen = [];
  for (let i = 0; i < tries && seen.at(-1) !== 'h3'; i++) {
    const url = new URL(`/100?i=${i}`, location.href).href;
    await (await fetch(url, {cache: 'no-store'})).text();
    seen.push(performance.getEntriesByName(url).pop().nextHopProtocol);
    await new Promise(r => setTimeout(r, 400));
  }
  return seen; }"""


def free_port(kind: int) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def cert(tmp_path: Path) -> dict[str, Any]:
    """A self-signed certificate for HOST: PEM for the TLS origin, PKCS#8 DER key for quic_server, and the SPKI hash
    the browser is told to accept (--ignore-certificate-errors-spki-list)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # quic_server signs with RSA-PSS only
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.UTC)
    crt = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .sign(key, hashes.SHA256())
    )  # fmt: skip
    pem = tmp_path / "cert.pem"
    pem.write_bytes(crt.public_bytes(serialization.Encoding.PEM))
    pkcs8 = serialization.PrivateFormat.PKCS8
    keyfile = tmp_path / "key.pem"
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, pkcs8, serialization.NoEncryption()))
    der = tmp_path / "key.der"
    der.write_bytes(key.private_bytes(serialization.Encoding.DER, pkcs8, serialization.NoEncryption()))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return {"pem": pem, "key": keyfile, "der": der, "spki": base64.b64encode(hashlib.sha256(spki).digest()).decode()}


def https_origin(cert: dict[str, Any], alt_port: int) -> ThreadingHTTPServer:
    """HOST over TCP and TLS: every answer says 'tcp' and advertises HTTP/3 on UDP `alt_port` (only HOST's: the
    browser's own background requests reach this server too, through the proxy)."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            body = b"tcp"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            if self.headers.get("Host", "").split(":")[0] == HOST:
                self.send_header("Alt-Svc", f'h3=":{alt_port}"; ma=600')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert["pem"], cert["key"])
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Socks5:
    """A SOCKS5 proxy (no authentication, CONNECT only) that sends every connection to the origin's port."""

    def __init__(self, target_port: int) -> None:
        self.target_port = target_port
        self.hosts: list[str] = []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn, contextlib.suppress(OSError, IndexError):  # the browser may drop a connection it no longer needs
            n = conn.recv(2)[1]
            conn.recv(n)
            conn.sendall(b"\x05\x00")
            head = conn.recv(4)
            if head[3] == 3:
                self.hosts.append(conn.recv(conn.recv(1)[0]).decode())
            else:
                self.hosts.append(socket.inet_ntop(socket.AF_INET if head[3] == 1 else socket.AF_INET6,
                                                   conn.recv(4 if head[3] == 1 else 16)))  # fmt: skip
            conn.recv(2)
            with socket.create_connection(("127.0.0.1", self.target_port)) as up:
                conn.sendall(b"\x05\x00\x00\x01" + bytes(6))
                pipes = {conn: up, up: conn}
                while True:
                    ready, _, _ = select.select(list(pipes), [], [], 30)
                    if not ready:
                        return
                    for s in ready:
                        data = s.recv(65536)
                        if not data:
                            return
                        pipes[s].sendall(data)

    def close(self) -> None:
        self.sock.close()


class Relay:
    """The profile runtime's UDP relay on loopback (backend LoopbackUdpRelay, minus the proxy): answers a lookup of
    HOST with `answer` (other names: none) and, with `forward`, carries each sender's datagrams to 127.0.0.1:forward
    and the replies back."""

    def __init__(self, answer: list[str], forward: int | None = None) -> None:
        self.answer, self.forward = answer, forward
        self.names: list[str] = []
        self.up: list[tuple[str, int, bytes]] = []  # (destination, port, payload) as the browser framed them
        self.down = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.upstream: dict[tuple[str, int], socket.socket] = {}
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                data, sender = self.sock.recvfrom(65535)
            except OSError:
                return
            if data[:4] == b"\x00\x00\xfe\x03":  # name lookup (patch 0003 format)
                self.names.append(data[5 : 5 + data[4]].decode())
                packed = [socket.inet_aton(a) for a in self.answer] if self.names[-1] == HOST else []
                self.sock.sendto(b"\x00\x00\xfe" + bytes([len(packed)]) + b"".join(b"\x01" + p for p in packed), sender)
            elif data[:4] == b"\x00\x00\x00\x01":
                dst, (port,) = socket.inet_ntoa(data[4:8]), struct.unpack("!H", data[8:10])
                self.up.append((dst, port, data[10:]))
                if self.forward:
                    self._upstream(sender, data[:10]).sendto(data[10:], ("127.0.0.1", self.forward))

    def _upstream(self, sender: tuple[str, int], header: bytes) -> socket.socket:
        if sender not in self.upstream:
            s = self.upstream[sender] = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", 0))

            def back() -> None:
                while True:
                    try:
                        reply = s.recv(65535)
                    except OSError:
                        return
                    self.down += 1
                    self.sock.sendto(header + reply, sender)  # the header names the peer the browser asked for

            threading.Thread(target=back, daemon=True).start()
        return self.upstream[sender]

    def close(self) -> None:
        for s in [self.sock, *self.upstream.values()]:
            s.close()


@pytest.fixture
def lab(cert) -> Iterator[dict[str, Any]]:
    alt = free_port(socket.SOCK_DGRAM)
    origin = https_origin(cert, alt)
    socks = Socks5(origin.server_port)
    yield {"alt": alt, "origin": origin, "socks": socks, "url": f"https://{HOST}:{origin.server_port}/"}
    socks.close()
    origin.shutdown()


async def browse(user_data: Path, lab: dict[str, Any], cert: dict[str, Any], relay: Relay, *args: str,
                 tries: int) -> list[str]:  # fmt: skip
    """Opens the origin through the SOCKS5 proxy, then fetches from it; the protocol of each fetch."""
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(user_data), executable_path=str(NATIVE), headless=True,
            args=[f"--proxy-server=socks5://127.0.0.1:{lab['socks'].port}", "--proxy-bypass-list=<-loopback>", RULES,
                  f"--ignore-certificate-errors-spki-list={cert['spki']}", f"--lds-udp-relay={relay.port}", *args],
        )  # fmt: skip
        try:
            page = await context.new_page()
            await page.goto(lab["url"])
            return list(await page.evaluate(FETCHES, tries))
        finally:
            await context.close()


async def test_quic_goes_only_through_the_relay(lab, cert, tmp_path):
    """Stock Chromium behind a SOCKS5 proxy ignores the origin's Alt-Svc h3 (no datagram reaches the relay); with
    --lds-quic-relay the relay resolves the name and gets the QUIC handshake, framed for the address it answered.
    The relay has no QUIC server behind it here, so every fetch goes on over TCP through the proxy. A name the relay
    cannot resolve gives no QUIC datagram at all (this machine's DNS is not asked)."""
    needs("quic_udp_relay")
    relay = Relay([FAKE_IP])
    try:
        stock = await browse(tmp_path / "stock", lab, cert, relay, tries=6)
        assert set(stock) == {"http/1.1"} and relay.names == [] and relay.up == [], (stock, relay.names)

        relayed = await browse(tmp_path / "relayed", lab, cert, relay, "--lds-quic-relay", tries=6)
        assert set(relayed) == {"http/1.1"}, relayed  # no answer over QUIC: TCP through the proxy, as stock
        assert relay.names and set(relay.names) == {HOST}, relay.names
        assert relay.up and {(d, p) for d, p, _ in relay.up} == {(FAKE_IP, lab["alt"])}, relay.up[:3]
        first = relay.up[0][2]
        assert first[0] & 0xC0 == 0xC0 and first[1:5] == b"\x00\x00\x00\x01", first[:8].hex()  # long header, v1
        assert len(first) >= 1200  # a client Initial, padded as RFC 9000 asks: the whole datagram was relayed
        assert HOST in lab["socks"].hosts  # TCP named the host to the proxy
    finally:
        relay.close()

    unresolved = Relay([])
    try:
        protocols = await browse(tmp_path / "unresolved", lab, cert, unresolved, "--lds-quic-relay", tries=4)
        assert set(protocols) == {"http/1.1"} and HOST in unresolved.names and unresolved.up == [], protocols
    finally:
        unresolved.close()


@pytest.fixture
def quic_server(cert, lab) -> Iterator[int]:
    """Chromium's own QUIC server on the origin's Alt-Svc port; it answers /<n> with n bytes, and a WebTransport
    session on /echo echoes its streams (quiche's EchoWebTransportSessionVisitor)."""
    binary = os.environ.get("LDS_QUIC_SERVER")
    if not binary or not Path(binary).is_file():
        pytest.skip("LDS_QUIC_SERVER (Chromium's quic_server) not set")
    proc = subprocess.Popen(
        [binary, f"--port={lab['alt']}", f"--certificate_file={cert['pem']}", f"--key_file={cert['der']}",
         "--generate_dynamic_responses", "--enable_webtransport"], stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:  # listening once the port is taken
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                try:
                    probe.bind(("127.0.0.1", lab["alt"]))
                except OSError:
                    break
            assert proc.poll() is None, "quic_server exited"
            time.sleep(0.1)
        yield lab["alt"]
    finally:
        proc.terminate()
        proc.wait(10)


async def test_http3_through_the_relay(lab, cert, quic_server, tmp_path):
    """End to end: with --lds-quic-relay a fetch goes over HTTP/3 to a real QUIC server that only the relay can
    reach (the browser was told 192.0.2.10), and every datagram both ways passed the relay. Stock: TCP only.
    --origin-to-force-quic-on only lets QUIC accept the test certificate (an unknown root) for HOST; through a SOCKS
    proxy it forces nothing (HttpNetworkSession::ShouldForceQuic)."""
    needs("quic_udp_relay")
    test_root = f"--origin-to-force-quic-on={HOST}:{quic_server}"
    relay = Relay([FAKE_IP], forward=quic_server)
    try:
        stock = await browse(tmp_path / "stock", lab, cert, relay, test_root, tries=4)
        assert set(stock) == {"http/1.1"} and relay.up == [], stock
        protocols = await browse(tmp_path / "h3", lab, cert, relay, test_root, "--lds-quic-relay", tries=20)
        assert protocols[-1] == "h3", (protocols, relay.names, len(relay.up), relay.down)
        assert set(relay.names) == {HOST}, relay.names
        assert len(relay.up) >= 2 and relay.down >= 2, (len(relay.up), relay.down)
        assert {(d, p) for d, p, _ in relay.up} == {(FAKE_IP, quic_server)}
    finally:
        relay.close()


# A WebTransport session to /echo on the QUIC server: one bidirectional stream's echo, or the error
WEBTRANSPORT_ECHO = """async url => { try {
  const wt = new WebTransport(url); await wt.ready;
  const s = await wt.createBidirectionalStream(); const w = s.writable.getWriter();
  await w.write(new TextEncoder().encode('lds-wt')); await w.close();
  const r = s.readable.getReader(); let got = '';
  for (;;) { const {value, done} = await r.read(); if (done) break; got += new TextDecoder().decode(value); }
  wt.close(); return got;
} catch (e) { return 'ERR ' + e; } }"""


async def test_webtransport_through_the_relay(lab, cert, quic_server, tmp_path):
    """behind one SOCKS5 proxy WebTransport goes through the relay as HTTP/3 does (patch 0018, feature
    webtransport_udp_relay): the relay resolves the name and carries every datagram to the server the browser only
    knows as 192.0.2.10, and a stream echoes. Stock behind a proxy: refused (ERR_TUNNEL_CONNECTION_FAILED), nothing
    reaches the relay."""
    needs("webtransport_udp_relay")
    from playwright.async_api import async_playwright

    test_root = f"--origin-to-force-quic-on={HOST}:{quic_server}"  # WebTransport accepts the test root for it only
    results = {}
    for name, extra in (("stock", []), ("relayed", ["--lds-quic-relay"])):
        relay = Relay([FAKE_IP], forward=quic_server)
        try:
            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(
                    str(tmp_path / name), executable_path=str(NATIVE), headless=True,
                    args=[f"--proxy-server=socks5://127.0.0.1:{lab['socks'].port}", "--proxy-bypass-list=<-loopback>",
                          RULES, f"--ignore-certificate-errors-spki-list={cert['spki']}", test_root,
                          f"--lds-udp-relay={relay.port}", *extra],
                )  # fmt: skip
                try:
                    page = await context.new_page()
                    await page.goto(lab["url"])
                    results[name] = await page.evaluate(WEBTRANSPORT_ECHO, f"https://{HOST}:{quic_server}/echo")
                finally:
                    await context.close()
            results[name + "_relay"] = (list(relay.names), {(d, p) for d, p, _ in relay.up}, relay.down)
        finally:
            relay.close()
    assert results["stock"].startswith("ERR") and results["stock_relay"][1] == set(), results
    assert results["relayed"] == "lds-wt", results
    names, up, down = results["relayed_relay"]
    assert HOST in names and up == {(FAKE_IP, quic_server)} and down >= 2, results


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


async def test_http3_through_the_backend_launch(api, container, lab, cert, quic_server, monkeypatch):
    """Through LDS's own launch: a profile on a SOCKS5 network with UDP ASSOCIATE (the test lab's proxy)
    gets --lds-quic-relay next to --lds-udp-relay; the runtime host starts it only after it saw both switches on the
    network service's command line; a fetch then goes over HTTP/3, its datagrams through the runtime's relay and the
    proxy's UDP association, and the name resolved through the proxy."""
    import psutil

    from lds.diagnostics.testlab import TestLab
    from lds.runtime import control
    from lds.runtime.browser import emulation
    from lds.runtime.host import network_service_switches
    from tests.conftest import UNLOCATED, allow_local_destinations

    needs("quic_udp_relay")
    flags = emulation.chromium_flags
    # the test certificate only: QUIC accepts an unknown root for a host in --origin-to-force-quic-on (not forced:
    # through a proxy that switch forces nothing)
    extra = [f"--ignore-certificate-errors-spki-list={cert['spki']}", f"--origin-to-force-quic-on={HOST}:{quic_server}"]
    monkeypatch.setattr(emulation, "chromium_flags", lambda env, features=(): [*flags(env, features), *extra])
    proxy = TestLab()
    try:
        await proxy.start_socks5(udp=True)
        await proxy.start_dns()
        proxy.dns_records[HOST] = "127.0.0.1"  # the origin and the QUIC server, known only to the proxy's resolver
        await allow_local_destinations(api)
        current = (await api.get("/networks/settings")).json()
        resolver = "{}:{}".format(*proxy.endpoints["dns_tcp"])
        r = await api.put("/networks/settings", json={**current, "stun_fallback_resolvers": [resolver]})
        assert r.status_code == 200, r.text
        sh, sp = proxy.endpoints["socks5"]
        net = (await api.post("/networks", json={"name": "socks udp", "kind": "socks5", "proxy": {
            "host": sh, "port": sp, "udp_associate": True}})).json()["id"]  # fmt: skip
        p = (await api.post("/profiles", json={"name": "h3", "network_id": net, "environment": UNLOCATED})).json()
        assert p["compatibility"]["params"]["quic"] == "NATIVE (LDS patch)", p["compatibility"]["params"]
        r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
        assert r.json()["status"] == "RUNNING", r.text
        try:
            runtime = (await api.get(f"/profiles/{p['id']}/runtime")).json()
            browser = " ".join(psutil.Process(runtime["browser_pid"]).cmdline()).split()
            relay = next(a for a in browser if a.startswith("--lds-udp-relay="))
            service = network_service_switches(runtime["browser_pid"])
            assert service and relay in service and "--lds-quic-relay" in service and service != browser
            effective = (await api.get(f"/profiles/{p['id']}")).json()["isolation_effective"]
            assert effective["quic"].startswith("NATIVE (LDS patch, --lds-quic-relay)"), effective
            sock = container.browsers.socket_path(p["id"])
            assert (await control.call(sock, "navigate", {"url": lab["url"]}))["ok"]
            protocols = await control.call(sock, "evaluate", {"expression": f"({FETCHES})(20)", "timeout": 60},
                                           timeout=90)  # fmt: skip
            udp = (await api.get(f"/profiles/{p['id']}/runtime")).json()["udp_relay"]
            assert protocols[-1] == "h3", (protocols, udp, proxy.stats.udp_datagrams)
            assert udp["mode"] == "relay" and udp["resolved"] >= 1 and udp["datagrams_down"] >= 2, udp
            assert proxy.stats.udp_datagrams >= 2 and HOST in proxy.stats.dns_queries  # the proxy carried QUIC
            assert resolver in proxy.stats.tcp_connects  # the name went to the proxy's resolver through the proxy
        finally:
            await api.post(f"/profiles/{p['id']}/stop")
    finally:
        await proxy.stop()


def test_quic_relay_needs_the_udp_relay():
    """The QUIC relay is the UDP relay's: --lds-quic-relay alone, or with a value, stops the browser (exit 64)."""
    needs("quic_udp_relay")
    for switches in (["--lds-quic-relay"], ["--lds-udp-relay=40000", "--lds-quic-relay=1"]):
        r = run_headless(*switches)
        assert r.returncode == 64 and "LDS: --lds-quic-relay " in r.stderr, (switches, r.returncode, r.stderr[-500:])


@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_direct_platform_transport(tmp_path, cert, platform):
    """Use a working-network hint, drop HTTP/3 packets, and inspect the actual fallback timer."""
    import json

    from playwright.async_api import async_playwright

    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig

    needs("client_sockets")
    if not Path("/proc/net/tcp").is_file():
        pytest.skip("needs Linux socket timers")
    registrations = []
    ports = []

    class Origin(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            ports.append(self.client_address[1])
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "2")
            self.send_header("Alt-Svc", f'h3=":{udp.getsockname()[1]}"; ma=600')
            algorithms = "RS256" if self.path.endswith("=1") else "ES256 RS256"
            self.send_header("Secure-Session-Registration", f'({algorithms});path="/register";challenge="test"')
            self.end_headers()
            self.wfile.write(b"ok")

        def do_POST(self):
            registrations.append(self.path)
            self.send_error(404)

        def log_message(self, *args):
            pass

    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp,
        ThreadingHTTPServer(("127.0.0.1", 0), Origin) as server,
    ):
        udp.bind(server.server_address)
        udp.settimeout(2)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert["pem"], cert["key"])
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        data = tmp_path / "profile"
        default = data / "Default"
        default.mkdir(parents=True)
        prefs = {"version": 5, "servers": [], "supports_quic": {"used_quic": True, "address": server.server_address[0]}}
        (default / "Network Persistent State").write_text(json.dumps({"net": {"http_server_properties": prefs}}))
        log = tmp_path / "log.json"
        env = BrowserEnvironmentConfig(
            client_hints={"platform": {"android": "Android", "macos": "macOS", "windows": "Windows"}[platform]},
            quic=True,
        )
        args = [
            *emulation.chromium_flags(env),
            *emulation.platform_flags(env, {"features": list(FEATURES)}),
            f"--host-resolver-rules=MAP {HOST} {server.server_address[0]}",
            f"--log-net-log={log}",
            f"--ignore-certificate-errors-spki-list={cert['spki']}",
            "--enable-quic",
            "--no-proxy-server",
        ]
        try:
            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(
                    str(data), executable_path=str(NATIVE), args=args, headless=True
                )
                try:
                    page = await context.new_page()
                    await page.goto(f"https://{HOST}:{server.server_port}/")
                    protocols = await page.evaluate(FETCHES, 3)
                    assert set(protocols) == {"http/1.1"}
                    assert not registrations
                    rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
                    timers = [
                        row[5]
                        for row in rows
                        if int(row[1].split(":")[1], 16) in ports
                        and int(row[2].split(":")[1], 16) == server.server_port
                        and row[3] == "01"
                    ]
                    assert timers and all(
                        timer.startswith("00:" if platform == "android" else "02:") for timer in timers
                    ), timers
                    packet, (_, port) = await asyncio.to_thread(udp.recvfrom, 65535)
                    assert len(packet) >= 1200
                    if platform != "android":
                        assert all(49152 <= p <= 65535 for p in [*ports, port])
                finally:
                    await context.close()
        finally:
            server.shutdown()
    trace = json.loads(log.read_text())
    delayed = trace["constants"]["logEventTypes"]["HTTP_STREAM_JOB_DELAYED"]
    delays = [e["params"]["delay"] for e in trace["events"] if e["type"] == delayed]
    delays.extend(
        e["params"]["tcp_based_attempt_delay"]
        for e in trace["events"]
        if "tcp_based_attempt_delay" in e.get("params", {})
    )
    assert (400 if platform == "android" else 300) in delays, delays
