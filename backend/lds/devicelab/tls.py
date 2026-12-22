"""The Safari TLS/HTTP2 fingerprint of a WebKit Device Lab session.

WebKitGTK speaks TLS through GnuTLS and HTTP/2 through libsoup: its ClientHello (JA3/JA4) and HTTP/2 settings are not
Safari's, so a session claiming Safari would carry a network stack inconsistent with the browser it claims. The session
starts its own LDS TLS proxy (lds.runtime.tls_proxy: loopback, a throwaway CA per session) and the runner sends every
request through it; the proxy re-originates each request with curl_cffi's model of the snapshot's Safari/iOS
(impersonate_for_doc), so what leaves the host has that ClientHello and those HTTP/2 settings. WebKit allows exactly
the proxy's certificate per host it loads over TLS (webkit.run `trust`); the proxy verifies the real upstream
certificate and answers 502 when it is bad (fail closed).

The proxy's outbound is the profile's network through LDS's own dialers: a SOCKS5 gateway (lds.network.gateway) on
build_dialer(NetworkManager.resolved_spec), secrets from SecretManager, for direct, HTTP(S), SOCKS4(a)/5 and SSH, with
the tracker block lists where the Chromium runtime's gateway applies them (block_trackers on a proxy network). curl
hands names to the gateway (socks5h) and the dialer to the upstream, so proxied names are resolved there, not on this
host (plain SOCKS4 resolves on this host, as for Chromium: socks4_local_dns).

A profile with OS isolation gets the proxy inside a network namespace of the session, which lds-helper
prepares as for a browser profile and starts the proxy in (`python -m lds.runtime.tls_proxy`): on a WireGuard or
OpenVPN network the tunnel is its only way out (kill switch included), names resolve with the tunnel's DNS; on a proxy
or SSH network the namespace has only loopback, and the proxy's outbound is a SOCKS5 gateway in it whose dialer reaches
the network's proxy through sockets lds-helper opens (netns.connect), as the Chromium runtime's does (with SOCKS5 UDP,
also the namespace's tun relay); without a network the namespace has no way out at all and the session is offline.
The runner still reaches the proxy on this host's loopback: LDS accepts WebKit's connections there and passes each
socket into the namespace (tls_proxy.PassingListener); the certificates come from one CA directory both share. The
namespace goes with the session (after an LDS crash, with Sessions.recover). A direct network has no egress in OS
isolation (as for Chromium): no route (UNSUPPORTED), the session sends nothing off this host.

UDP takes the same network: the route's LoopbackUdpRelay is the session's WebRTC relay (WebKit patch
0009 sends every ICE datagram to it SOCKS5-framed, `udp_port`), and the proxy sends HTTP/3 to an origin that advertised
it (Alt-Svc) only where the network carries UDP: direct (this host's UDP), SOCKS5 with UDP ASSOCIATE (an association
per flow; QUIC through a UdpForward per origin), a tunnel or a SOCKS5 namespace with its tun relay (UDP sockets made in
the namespace). HTTP(S), SOCKS4 and SSH proxies, SOCKS5 without UDP and an offline namespace carry none: the relay is
resolve-only (ICE gets no UDP out: no server-reflexive candidate, as LDS Chromium) and every request stays on TCP.
WebRTC's TCP (TURN over TCP and TLS: WebKit 0082, mac 0037) asks the same relay for a connection to an
address, which it makes through the route's gateway (`Route.open_tcp`) or in the namespace (`NetnsRoute.open_tcp`):
on every network kind, as the page's other TCP. TURN over TLS on GTK and Windows (0083) asks for TLS to the address
as the turns: URL's host: the route makes that handshake in the session's model (`Route.open_tls`, Safari's TURN
ClientHello) and the ICE agent speaks plain TURN in it; Cocoa's is Network.framework's own.

Verified when a fingerprint echo is set (Settings → Diagnostics, tls_echo_url; empty by default): curl_cffi reads it
directly (the expected fingerprint) and WebKit through the route (observed), both through the profile's network (in a
namespace, curl_cffi reads it through the proxy's own outbound there: both legs then share that model, and the check
shows that WebKit's requests take the route).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import os
import socket
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil

from lds.core.errors import LdsError
from lds.devicelab.resolve import ON_DEVICE
from lds.devicelab.schemas import ExpectedRow, ReportRow
from lds.models.orm import Profile
from lds.network import blocklist
from lds.network import settings as net_settings
from lds.network.factory import build_dialer
from lds.network.gateway import Socks5Gateway, upstream_is_local
from lds.network.proxies.dialers import socks5_handshake, socks5_request
from lds.network.proxies.socks5_udp import Socks5UdpSession
from lds.network.udp_relay import (
    WEB_PORTS,
    LoopbackUdpRelay,
    OpenSession,
    PlainUdpSession,
    StunPlan,
    UdpForward,
    resolve_through_proxy,
)
from lds.runtime import tls_proxy, webkit
from lds.runtime.tls_proxy import stream as tls_stream
from lds.schemas.network import PROXY_KINDS, TUNNEL_KINDS
from lds.services import accuracy
from lds.services.consistency import PROXY_MODE_KINDS

PARAMETER = "network.tls_fingerprint"
MECHANISM = "EMULATED (LDS TLS proxy, curl-impersonate model)"
ACCURACY = accuracy.BY_KEY["tls"]  # the claimed Safari's fingerprint as curl_cffi models it, not the device's handshake
NEEDS = "needs the 'tls' extra (curl_cffi, h2) in LDS's Python environment"
HINT = "install it: <LDS venv>/bin/pip install 'local-device-studio[tls]' (from source: '.[tls]'), restart LDS"
UPGRADE = "<LDS venv>/bin/pip install -U 'local-device-studio[tls]', restart LDS"
NO_TARGET = (
    "the installed curl_cffi has no impersonate target '{target}' (the 'tls' extra needs curl_cffi>=0.17); upgrade it: "
    + UPGRADE
)
NEWEST = "safari270"  # the newest target LDS maps a device to (tls_proxy.profiles): curl_cffi>=0.17 has it
PLAN_REASON = (
    "every request of the session goes through a per-session LDS TLS proxy on the session's network (the base "
    "profile's, direct without one; with OS isolation inside a network namespace of the session), so the TLS "
    "ClientHello and HTTP/2 settings are consistent with the claimed Safari"
)
LIMITS = (
    "curl-impersonate's model of {target}, not captured from the device (a page cannot read its own handshake); WebKit "
    "speaks HTTP/2 to the local proxy, which names its own hop to the origin for nextHopProtocol (patch 0010); session "
    "resumption, 0-RTT and ECH are not modelled"
)
OS_ISOLATION = (
    "the base profile uses OS isolation on a direct network, which has no egress in OS isolation (as for Chromium): "
    "LDS opens no TLS route and the session sends nothing off this host"
)
# HTTP/3: its own row next to the TLS one
H3_PARAMETER = "network.http3"
H3_PLAN = (
    "HTTP/3 to an origin that advertised it (Alt-Svc), as Safari: the session's TLS proxy sends QUIC with "
    "curl-impersonate's HTTP/3 model of {target} through the session's network ({path}), and WebKit's "
    "nextHopProtocol shows h3 (patch 0010); any QUIC failure falls back to TCP for that origin"
)
H3_NONE = (
    "the session's network carries no UDP ({why}): every request of the session goes over TCP (h2, http/1.1), where "
    "Safari would use HTTP/3 with an origin that offers it"
)
UDP_RELAY = "SOCKS5 UDP ASSOCIATE of the network's proxy"
UDP_WEB_PORTS = "SOCKS5 UDP ASSOCIATE of the network's proxy, to ports 80/443 only (its check)"
UDP_DIRECT = "this host's UDP: the direct network"
UDP_NAMESPACE = "the UDP of the session's network namespace"
NO_UDP = {
    "proxy": "an HTTP(S), SOCKS4 or SSH proxy, or SOCKS5 without UDP ASSOCIATE, carries no UDP",
    "offline": "OS isolation without a network: the session is offline",
    "checked": "the check found the SOCKS5 proxy relays no UDP",
}
NO_NAMESPACE = "the session's TLS proxy could not start in a network namespace through lds-helper ({why})"
NO_ECHO = "not verified: no TLS fingerprint echo is set (Settings → Diagnostics)"
# a proxy whose rules refuse the echo's port (some residential proxies refuse :8443) must not make a session that
# sent the right ClientHello a MISMATCH
UNREACHABLE = "not verified: the echo {echo} is not reachable through the session's network ({why})"
FIELDS = ("ja3_hash", "ja4", "akamai_hash", "http_version")


class Route:
    """A session's route: the LDS TLS proxy (`url`, what the runner gets) over a SOCKS5 gateway on the profile's
    dialer (`upstream`, what curl_cffi gets; `verify`: what it checks certificates with), and the session's UDP:
    `udp`, the WebRTC relay (`udp_port`, WebKit patch 0009), `udp_path` how it leaves ("" when the network carries
    none: the relay is resolve-only and the proxy stays on TCP)."""

    verify: bool | str = True
    udp: LoopbackUdpRelay | None = None
    udp_path = ""
    udp_none = "proxy"  # why the network carries no UDP: a key of NO_UDP

    def __init__(self, gateway: Socks5Gateway, proxy: tls_proxy.TlsProxy, ca: tempfile.TemporaryDirectory[str]) -> None:
        self.gateway, self.proxy, self._ca = gateway, proxy, ca
        self.upstream = f"socks5h://127.0.0.1:{gateway.port}"
        self.forwards: dict[tuple[str, int], UdpForward] = {}

    @property
    def url(self) -> str:
        return self.proxy.url

    @property
    def udp_port(self) -> int | None:
        return self.udp.port if self.udp is not None else None

    async def open_tcp(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """A TCP connection to `host`:`port` through the route's gateway, with its rules (block lists, local
        destinations, the network's DNS): the WebRTC relay's TCP requests (TURN over TCP and TLS)."""
        r, w = await asyncio.open_connection("127.0.0.1", self.gateway.port)
        try:
            await socks5_handshake(r, w, None, None)
            await socks5_request(r, w, 1, host, port)
        except BaseException:
            w.close()
            raise
        return r, w

    async def open_tls(self, host: str, port: int, name: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """TURN over TLS (WebKit 0083): a TLS connection to `host`:`port` through `open_tcp` in the session's model
        (the proxy's impersonate target, ALPN off as Safari's TURN), SNI and the certificate for `name`: its
        plaintext."""
        return await tls_stream.open_tls(self.open_tcp, host, port, name, self.proxy.impersonate)

    async def _start_udp(self, open_session: OpenSession | None, resolve: Any, path: str, **kw: Any) -> None:
        """The session's WebRTC relay; HTTP/3 where `open_session` carries UDP (`path`)."""
        self.udp = LoopbackUdpRelay(open_session, resolve, open_tcp=self.open_tcp, open_tls=self.open_tls, **kw)
        await self.udp.start()
        self.udp_path = path if open_session is not None else ""
        self.proxy.h3 = bool(self.udp_path)

    def trust(self, url: str) -> dict[str, str]:
        """webkit.run `trust` for an https `url`: its host -> the certificate the proxy presents for it."""
        u = urlsplit(url)
        return {u.hostname: self.proxy.leaf_pem(u.hostname)} if u.scheme == "https" and u.hostname else {}

    async def close(self) -> None:
        await asyncio.to_thread(self.proxy.stop)  # shutdown() waits for the serve loop
        for f in self.forwards.values():
            await f.stop()
        if self.udp is not None:
            await self.udp.stop()
        await self.gateway.stop()
        self._ca.cleanup()


class NetnsRoute(Route):
    """A route whose proxy runs in a network namespace of the session (OS isolation): `url` is the PassingListener
    here; `proxy` only issues the certificates (the CA directory the proxy there uses too); curl_cffi reads through
    the route itself, trusting the session's CA. The WebRTC relay runs here (its owner check reads this host's
    sockets), each flow on a UDP socket made in the namespace (tls_proxy.udp_socket) and names resolved there."""

    def __init__(
        self,
        proxy: tls_proxy.TlsProxy,
        work: tempfile.TemporaryDirectory[str],
        listener: tls_proxy.PassingListener,
        release: Callable[[], Awaitable[Any]],
    ) -> None:
        self.proxy, self._ca, self._listener, self._release = proxy, work, listener, release
        self.upstream, self.verify = listener.url, str(proxy.ca_cert_path)
        self.forwards = {}
        self.udp_socket = ""  # the namespace's unix socket for UDP sockets, names and TCP (serve_udp_requests)

    async def open_tcp(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """A TCP connection to `host`:`port` made in the session's namespace (its tunnel or its gateway to a proxy)."""
        sock = await asyncio.to_thread(tls_proxy.namespace_tcp_socket, self.udp_socket, host, port)
        return await asyncio.open_connection(sock=sock)

    @property
    def url(self) -> str:
        return self._listener.url

    async def close(self) -> None:
        if self.udp is not None:
            await self.udp.stop()
        self._listener.close()  # the proxy in the namespace ends with its control socket
        with contextlib.suppress(LdsError):
            await self._release()  # the namespace and whatever still runs in it
        self._ca.cleanup()


async def _netns_route(
    c: Any,
    browser: dict[str, Any],
    target: str,
    session_id: str | None,
    env: dict[str, Any] | None = None,
    start_check: dict[str, Any] | None = None,
    header_order: str | None = None,
    partitioned_cookies: bool = False,
) -> Route | str:
    """The route of a profile with OS isolation: its proxy in a network namespace of the session (`session_id`, a
    UUID, names it) on the profile's network, or why there is none. `env`: the session's environment (its presented
    OS's TCP SYN on a tunnel, lds.network.tcpfp)."""
    net = await c.networks.get(browser["network_id"]) if browser.get("network_id") else None
    if net is not None and net.kind not in TUNNEL_KINDS and net.kind not in PROXY_KINDS and net.kind != "ssh":
        return OS_ISOLATION
    iso = c.extras.get("isolation")
    if iso is None or not session_id or not await iso.available():
        return NO_NAMESPACE.format(why="lds-helper is not running or has no network namespaces")
    ns_profile = Profile(id=session_id, network_id=net.id if net is not None else None, environment=env or {})
    work = tempfile.TemporaryDirectory(prefix="lds-tls-netns-")
    root = Path(work.name)
    proxy = tls_proxy.TlsProxy(ca_dir=root / "ca", impersonate=target)  # the CA both sides issue certificates from
    sock, udp_sock, spec, log = root / "proxy.sock", root / "udp.sock", root / "proxy.json", root / "proxy.log"
    try:
        info = (await iso.prepare(ns_profile))["namespace"]
        kind, udp = info.get("kind"), net is not None and (net.kind in TUNNEL_KINDS or bool(info.get("udp_tun")))
        body: dict[str, Any] = {"ca_dir": str(root / "ca"), "impersonate": target, "header_order": header_order,
                                "socket": str(sock), "udp_socket": str(udp_sock), "h3": udp}  # fmt: skip
        body["partitioned_cookies"] = partitioned_cookies
        if kind == "proxy" and net is not None:  # the proxy's way out: a gateway there on lds-helper's sockets
            nets = await net_settings.load(c.db)
            blocked = (browser.get("environment") or {}).get("block_trackers") and net.kind in PROXY_MODE_KINDS
            gw = await c.networks.resolved_spec(net.id)
            body["gateway"] = {"spec": gw, "helper_socket": str(c.settings.helper_socket), "profile_id": session_id,
                               "udp_tun": info.get("udp_tun"), "dns_servers": list(net.config.get("dns_servers") or []),
                               "block_local": nets.block_local_destinations and await upstream_is_local(gw),
                               "blocklists": [str(b) for b in await net_settings.blocklist_paths(
                                   c.db, c.settings.data_dir)] if blocked else []}  # fmt: skip
        fd = os.open(spec, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # the gateway's secrets: deleted on read
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(body, f)
        pid = await iso.spawn(ns_profile, [sys.executable, "-m", "lds.runtime.tls_proxy", "--spec", str(spec)], log)
        for _ in range(400):
            if (sock.exists() and udp_sock.exists()) or not psutil.pid_exists(pid):
                break
            await asyncio.sleep(0.05)
        if not sock.exists():
            tail = log.read_text(errors="replace", encoding="utf-8")[-300:] if log.exists() else ""
            raise LdsError("tls_proxy_failed", f"the proxy did not start: {tail or 'no log'}")
        listener = tls_proxy.PassingListener(sock)
        route = NetnsRoute(proxy, work, listener, lambda: iso.release(session_id))
        route.udp_socket = str(udp_sock)

        async def open_session() -> PlainUdpSession:
            sock = await asyncio.to_thread(tls_proxy.namespace_udp_socket, udp_sock)
            return await PlainUdpSession.open(sock, apple=True)

        async def resolve(name: str) -> list[str]:
            return await asyncio.to_thread(tls_proxy.namespace_resolve, udp_sock, name)

        route.udp_none = "proxy" if net is not None else "offline"
        # a proxy's exit (tiers 2 and 3 of a page's STUN, StunPlan); a tunnel carries UDP, an offline one has no exit
        stun = await _stun(c, browser, start_check) if kind == "proxy" else None
        plan = StunPlan(**stun, resolve=resolve) if stun is not None else None
        # the namespace is the isolation: the tunnel's network is the session's (a proxy's tun relay there applies
        # block_local_destinations itself, as Chromium's), so this side refuses no destination by address
        await route._start_udp(open_session if udp else None, resolve, UDP_NAMESPACE, block_local=False, stun=plan)
    except BaseException as e:
        with contextlib.suppress(LdsError):
            await iso.release(session_id)
        work.cleanup()
        spec.unlink(missing_ok=True)
        if isinstance(e, (LdsError, OSError)):  # OSError: the proxy's socket refused the listener
            return NO_NAMESPACE.format(why=e.message if isinstance(e, LdsError) else str(e))
        raise
    return route


async def open_route(
    c: Any,
    browser: dict[str, Any],
    target: str,
    session_id: str | None = None,
    env: dict[str, Any] | None = None,
    start_check: dict[str, Any] | None = None,
    header_order: str | None = None,
    partitioned_cookies: bool = False,
) -> Route | str:
    """The session's route on the base profile's network (`browser`: the session's browser profile fields), or why
    there is none. `session_id` names the network namespace of a profile with OS isolation; `env`: the session's
    environment, whose presented OS's TCP SYN a tunnel namespace sends; `start_check`: the session's check on start
    (its exit IP and what UDP the proxy carries, as Chromium's launch takes them)."""
    if not tls_proxy.available():
        return f"{NEEDS}; {HINT}"
    if not tls_proxy.supports(target):  # every request would fail with a 502 ImpersonateError
        return NO_TARGET.format(target=target)
    if (browser.get("isolation") or "process") != "process":
        return await _netns_route(c, browser, target, session_id, env, start_check, header_order, partitioned_cookies)
    spec: dict[str, Any] = {"kind": "direct"}
    blocked: frozenset[str] = frozenset()
    resolvers: list[str] = []  # the network's DNS servers: page names resolve with them through it (tcp_ip-4)
    if browser.get("network_id"):
        net = await c.networks.get(browser["network_id"])
        if net.kind in TUNNEL_KINDS:  # the profile model requires OS isolation for them; never dialed from the host
            return NO_NAMESPACE.format(why="a WireGuard/OpenVPN network needs OS isolation")
        spec = await c.networks.resolved_spec(net.id)
        resolvers = list(net.config.get("dns_servers") or [])
        # the tracker lists where the Chromium runtime's gateway applies them (browser/manager.py: a proxy network)
        if (browser.get("environment") or {}).get("block_trackers") and net.kind in PROXY_MODE_KINDS:
            blocked = blocklist.load(await net_settings.blocklist_paths(c.db, c.settings.data_dir))
    # loopback, link-local and private destinations of this host are refused (Settings → Network), except LDS's own
    # endpoints; through a remote proxy or SSH server they are that server's network
    block_local = (await net_settings.load(c.db)).block_local_destinations and await upstream_is_local(spec)
    gateway = Socks5Gateway(build_dialer(spec), blocked=blocked, block_local=block_local, resolvers=resolvers)
    ca = tempfile.TemporaryDirectory(prefix="lds-tls-session-")
    route = None
    try:  # the gateway holds the profile's dialer and secrets: any failure below stops it
        await gateway.start()
        route = Route(gateway, tls_proxy.TlsProxy(ca_dir=ca.name, impersonate=target), ca)
        route.proxy.upstream = route.upstream
        route.proxy.header_order = header_order
        route.proxy.partitioned_cookies = partitioned_cookies
        route.proxy.refuse = gateway.refuses  # fail fast in the proxy, before any upstream request
        await _udp(c, route, spec, browser, blocked, block_local, start_check)
        route.proxy.start()
    except BaseException:
        if route is not None and route.udp is not None:
            await route.udp.stop()
        await gateway.stop()
        ca.cleanup()
        raise
    return route


async def _stun(c: Any, browser: dict[str, Any], start_check: dict[str, Any] | None) -> dict[str, Any] | None:
    """The relay's StunPlan fields for the session's network (the browser profile's webrtc_no_udp), as Chromium's
    launch makes them (lds.runtime.browser.manager.plan_stun); None without a network or with hide."""
    from lds.runtime.browser.manager import plan_stun

    if not browser.get("network_id"):
        return None
    no_udp = (browser.get("environment") or {}).get("webrtc_no_udp")
    servers = (await net_settings.load(c.db)).stun_redirect_servers
    return await plan_stun(c.networks, no_udp, browser["network_id"], start_check, servers)


async def _udp(
    c: Any,
    route: Route,
    spec: dict[str, Any],
    browser: dict[str, Any],
    blocked: frozenset[str],
    block_local: bool,
    start_check: dict[str, Any] | None = None,
) -> None:
    """The process-isolation route's UDP: this host's on a direct network, a SOCKS5 association per flow where the
    proxy relays UDP (to 80/443 only where the check found it relays no other port), none (resolve-only) on any other
    proxy or where the check found it relays none, as Chromium's launch decides; names through the proxy, as the
    gateway's. A proxy's relay answers a page's STUN by the profile's webrtc_no_udp (StunPlan, _stun)."""
    from lds.runtime.browser.manager import udp_relayed

    network_id = browser.get("network_id")

    nets = await net_settings.load(c.db)
    dns = [*((await c.networks.get(network_id)).config.get("dns_servers") or [] if network_id else []),
           *nets.stun_fallback_resolvers]  # fmt: skip
    loop = asyncio.get_running_loop()
    kw: dict[str, Any] = {"blocked": blocked, "block_local": block_local}
    if spec["kind"] == "direct":

        async def resolve(name: str) -> list[str]:  # the direct network's names are this host's resolver's
            with contextlib.suppress(OSError):
                return sorted({str(a[4][0]) for a in await loop.getaddrinfo(name, None, family=socket.AF_INET)})
            return []

        await route._start_udp(lambda: PlainUdpSession.open(apple=True), resolve, UDP_DIRECT, **kw)
        return

    async def via_proxy(name: str) -> list[str]:
        return await resolve_through_proxy(route.gateway.dialer, dns, name)

    if (stun := await _stun(c, browser, start_check)) is not None:
        kw["stun"] = StunPlan(**stun, resolve=via_proxy)
    socks_udp = spec["kind"] == "socks5" and bool(spec.get("udp_associate"))
    relayed = udp_relayed(start_check, await c.networks.get(network_id)) if socks_udp and network_id else None
    if not socks_udp or relayed == "none":
        route.udp_none = "checked" if relayed == "none" else "proxy"
        await route._start_udp(None, via_proxy, "", **kw)
        return
    if relayed == "web_ports":
        kw["ports"] = WEB_PORTS

    async def associate() -> Socks5UdpSession:
        return await Socks5UdpSession.open(spec["host"], spec["port"], spec.get("username"), spec.get("password"),
                                           timeout=15)  # fmt: skip

    await route._start_udp(associate, via_proxy, UDP_WEB_PORTS if relayed == "web_ports" else UDP_RELAY, **kw)

    async def forward(host: str, port: int) -> tuple[str, int] | None:
        if blocked and blocklist.matches(host, blocked):
            return None
        if (host, port) not in route.forwards:
            addresses = [host] if _is_ip(host) else await via_proxy(host)
            if not addresses:
                return None
            fwd = UdpForward(associate, addresses[0], port, **{"block_local": block_local})
            await fwd.start()
            route.forwards[(host, port)] = fwd
        return "127.0.0.1", route.forwards[(host, port)].port

    def quic_via(host: str, port: int) -> tuple[str, int] | None:  # from the proxy's threads
        return asyncio.run_coroutine_threadsafe(forward(host, port), loop).result(30)

    route.proxy.quic_via = quic_via


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def fingerprint(body: str) -> dict[str, Any]:
    """The fields LDS compares from an echo's answer: the tls.peet.ws /api/all shape (TrackMe, `lds testlab`), or a
    flat JSON of the ClientHello's fields, as other public TLS echoes answer."""
    try:
        d = json.loads(body)
        tls, h2 = d.get("tls") or d, d.get("http2") or {}
        out = {"ja3_hash": tls.get("ja3_hash"), "ja4": tls.get("ja4"), "http_version": d.get("http_version"),
               "akamai_hash": h2.get("akamai_fingerprint_hash") or d.get("akamai_hash")}  # fmt: skip
    except (ValueError, AttributeError):
        return {"error": f"not a fingerprint echo answer: {body[:120]!r}"}
    return out if out["ja3_hash"] and out["ja4"] else {"error": f"no ja3_hash/ja4 in the answer: {body[:120]!r}"}


def _expected(route: Route, url: str) -> dict[str, Any]:
    from curl_cffi import requests as creq

    proxies: Any = {"all": route.upstream}
    verify: Any = route.verify  # curl_cffi takes a CA file path too (CAINFO), though typed bool
    try:
        with creq.Session(impersonate=route.proxy.impersonate, proxies=proxies, verify=verify, trust_env=False) as s:
            return fingerprint(s.get(url, timeout=30).text)
    except Exception as e:  # noqa: BLE001 - any failure to read the echo is reported in the row
        return {"error": f"{type(e).__name__}: {e}"[:300]}


def _observed(route: Route, url: str, env: dict[str, Any]) -> dict[str, Any]:
    route.proxy.last_error = ""
    try:
        out = webkit.run(env, url, script="document.documentElement.innerText", proxy=route.url,
                         trust=route.trust(url), timeout_ms=30000)  # fmt: skip
        seen = fingerprint(str(out.get("result") or ""))  # the page text: the echo's JSON
    except (RuntimeError, ValueError) as e:
        seen = {"error": f"{type(e).__name__}: {e}"[:300]}
    if "error" in seen and route.proxy.last_error:  # fail closed: the page got a 502, not the upstream's content
        seen["error"] = f"the LDS TLS proxy refused the upstream ({route.proxy.last_error})"
    return seen


def h3_row(planned: ExpectedRow, route: Route | str) -> ReportRow:
    """The session's HTTP/3 row: the route's UDP path, or why the network carries none. INFO, not APPLIED: a page
    cannot read its own QUIC handshake (tests/integration/test_webkit_http3.py checks it on an HTTP/3 echo)."""
    base = planned.model_dump(exclude={"plan", "mechanism", "reason", "alternative", "accuracy"})
    if isinstance(route, str):
        return ReportRow(**base, mechanism="UNSUPPORTED", result="UNSUPPORTED", reason=route, alternative=ON_DEVICE)
    if not route.udp_path:
        why = H3_NONE.format(why=NO_UDP[route.udp_none])
        return ReportRow(**base, mechanism="UNSUPPORTED", result="UNSUPPORTED", reason=why, alternative=ON_DEVICE)
    why = H3_PLAN.format(target=route.proxy.impersonate, path=route.udp_path)
    return ReportRow(**base, mechanism=MECHANISM, accuracy=ACCURACY, result="INFO",
                     reason=f"{why}; a page cannot read its QUIC handshake, so it is not verified here")  # fmt: skip


def report_row(planned: ExpectedRow, route: Route | str, echo_url: str, env: dict[str, Any]) -> ReportRow:
    """The session's row: `route` (or why there is none), checked against the echo when one is set."""
    base = planned.model_dump(exclude={"plan", "mechanism", "reason", "alternative", "accuracy"})
    if isinstance(route, str):
        return ReportRow(**base, mechanism="UNSUPPORTED", result="UNSUPPORTED", reason=route,
                         alternative=ON_DEVICE)  # fmt: skip
    limits = LIMITS.format(target=route.proxy.impersonate)
    if route.udp_none == "offline":  # OS isolation without a network: nothing leaves, no echo is reachable
        return ReportRow(**base, mechanism=MECHANISM, accuracy=ACCURACY, result="INFO",
                         reason=f"{PLAN_REASON}; {NO_UDP['offline']}: nothing leaves it; {limits}")  # fmt: skip
    if not echo_url:
        return ReportRow(**base, mechanism=MECHANISM, accuracy=ACCURACY, result="INFO",
                         reason=f"{PLAN_REASON}; {NO_ECHO}; {limits}")  # fmt: skip
    expected, observed = _expected(route, echo_url), _observed(route, echo_url, env)
    if "error" in expected:  # curl_cffi could not read it through the network either: nothing to compare with
        return ReportRow(**base, observed=observed, mechanism=MECHANISM, accuracy=ACCURACY, result="INFO",
                         reason=f"{PLAN_REASON}; {UNREACHABLE.format(echo=echo_url, why=expected['error'])}; "
                         f"{limits}")  # fmt: skip
    requested = {**(base["requested"] or {}), **{k: expected.get(k) for k in FIELDS}}
    errors = "; ".join(f"{side}: {d['error']}" for side, d in (("expected", expected), ("observed", observed))
                       if "error" in d)  # fmt: skip
    if errors:
        why = f"the echo {echo_url} was not read ({errors})"
    elif observed == expected and not all(isinstance(expected.get(k), str) and expected[k] for k in FIELDS):
        return ReportRow(
            **{**base, "requested": requested},
            observed=observed,
            mechanism=MECHANISM,
            accuracy=ACCURACY,
            result="INFO",
            reason=f"the echo did not report a complete TLS and HTTP/2 fingerprint; {limits}",
        )
    elif observed != expected:
        diff = [k for k in FIELDS if observed.get(k) != expected.get(k)]
        why = f"the echo saw another {', '.join(diff)} through the session than curl_cffi sends for the profile"
    else:
        return ReportRow(**{**base, "requested": requested}, observed=observed, mechanism=MECHANISM,
                         accuracy=ACCURACY, result="APPLIED", reason=f"the echo {echo_url} saw the same JA3, JA4, "
                         f"HTTP/2 (Akamai) fingerprint and HTTP version through the session as from curl_cffi; "
                         f"{limits}")  # fmt: skip
    return ReportRow(**{**base, "requested": requested}, observed=observed, mechanism=MECHANISM, accuracy=ACCURACY,
                     result="MISMATCH", reason=f"{why}; {limits}")  # fmt: skip
