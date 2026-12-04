"""Per-profile local SOCKS5 gateway: Chromium -> 127.0.0.1 -> dialer -> upstream."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

from lds.core.logging import get_logger
from lds.network import blocklist
from lds.network.proxies.dialers import Dialer, DialError, DirectDialer, read_socks5_addr, relay

log = get_logger(__name__)


def peer_uid(peer_port: int, local_port: int) -> int | None:
    """Owner uid of the TCP socket connected to us from loopback (Linux /proc/net/tcp, own namespace)."""
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) > 7 and f[1].endswith(f":{peer_port:04X}") and f[2].endswith(f":{local_port:04X}"):
                return int(f[7])
    return None


def udp_port_owner(port: int) -> int | None:
    """Owner uid of the UDP socket bound to `port` (Linux /proc/net/udp, own namespace)."""
    for table in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            rows = Path(table).read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) > 7 and f[1].endswith(f":{port:04X}"):
                return int(f[7])
    return None


def peer_is_this_user(peer_port: int, local_port: int) -> bool:
    """Whether the loopback TCP connection from `peer_port` to our `local_port` comes from a process of this user (the
    browser LDS started), never another local user's: Linux by its socket's owner, Windows by its process's user."""
    if sys.platform == "win32":
        from lds.platform import windows

        return windows.pid_is_this_user(windows.tcp_peer_pid(peer_port, local_port))
    if sys.platform.startswith("linux"):
        return peer_uid(peer_port, local_port) == os.getuid()
    return True  # shortcut: no socket owner lookup on macOS yet (libproc's socket info); add it with the macOS port


def udp_port_is_this_user(port: int) -> bool:
    """Whether the UDP socket bound to loopback `port` belongs to a process of this user (as peer_is_this_user)."""
    if sys.platform == "win32":
        from lds.platform import windows

        return windows.pid_is_this_user(windows.udp_port_pid(port))
    if sys.platform.startswith("linux"):
        return udp_port_owner(port) == os.getuid()
    return True  # shortcut: as peer_is_this_user on macOS


_REPLY_FOR = {"timeout": 4, "host_unreachable": 4, "connect_failed": 5, "proxy_refused": 5, "proxy_auth": 2}
_REFUSED = b"\x05\x02\x00\x01\x00\x00\x00\x00\x00\x00"  # connection not allowed by ruleset
_SHARED = ipaddress.ip_network("100.64.0.0/10")  # carrier-grade NAT, also VPN overlays (Tailscale)


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
        return True
    except ValueError:
        return False


def is_local_destination(host: str) -> bool:
    """Loopback, private, link-local, unspecified and multicast addresses and localhost names: this host or its
    local network, never a site. Other names are not resolved here."""
    h = host.strip("[]").rstrip(".").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        a = ipaddress.ip_address(h.split("%", 1)[0])
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    # shortcut: a NAT64 address (64:ff9b::/96) embedding a private IPv4 is not caught; add it if a host uses NAT64
    return a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified or a.is_multicast or a in _SHARED


async def upstream_is_local(spec: dict[str, Any]) -> bool:
    """Whether local destinations through this dialer spec are this host's loopback and network: a direct network,
    or a proxy or SSH server on this host or its LAN. Through a remote server they are that server's network (an
    intranet behind an SSH bastion), not this host's. Resolved here, in the caller's (root) namespace."""
    host = str(spec.get("host") or "")
    if spec.get("kind", "direct") == "direct" or not host or is_local_destination(host):
        return True
    try:
        infos = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, None), 5)
    except (OSError, TimeoutError):
        return True  # unknown: refused, as for a server here
    return any(is_local_destination(str(i[4][0])) for i in infos)


# shortcut: one TTL for every answer (dns_answers keeps no record TTL), as Chromium's host cache caps system answers
# at a minute; read the records' TTL if a site's short-lived records matter
NAME_TTL_S = 60.0
NAME_CACHE_SIZE = 1024


class Socks5Gateway:
    def __init__(
        self,
        dialer: Dialer,
        *,
        local_bypass: set[tuple[str, int]] | None = None,
        blocked: frozenset[str] = frozenset(),
        block_local: bool = True,
        resolvers: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.dialer = dialer
        # the network's own DNS servers (dns_servers: "ip[:port]" over TCP or a DoH URL): page names resolve with them
        # through the upstream (udp_relay.resolve_through_proxy), not with the proxy's resolver
        self.resolvers = list(resolvers)
        self._names: dict[str, tuple[float, list[str]]] = {}  # their answers: name -> (expiry, addresses)
        self.local_bypass = local_bypass or set()  # LDS-owned loopback endpoints (diagnostics page)
        self.blocked = blocked  # domains of the tracker block lists (Chromium hands the gateway host names)
        # Settings → Network block_local_destinations, for an upstream where they are this host's (upstream_is_local):
        # a page never reaches this host's loopback or local network
        self.block_local = block_local
        self._direct = DirectDialer()
        self._server: asyncio.Server | None = None
        self._open: dict[asyncio.Task[Any], asyncio.StreamWriter] = {}  # connections being served: stop() ends them
        self._bytes = [0, 0]  # updated by relay() per chunk
        self.port = 0
        self.stats: dict[str, Any] = {
            "connections": 0,
            "active": 0,
            "failed": 0,
            "bytes_up": 0,
            "bytes_down": 0,
            "last_error": None,
            "blocked": 0,  # connections refused by the block lists
            "blocklist_domains": len(blocked),
            "blocked_local": 0,  # connections refused: loopback, link-local or private destination
        }

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        self._server = await asyncio.start_server(self._handle, host, port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            # a relay lasts as long as its upstream (a WebSocket, a long poll) and wait_closed() waits for it: cut
            # both sides now (abort: nothing is flushed to a client that may not read; the cancel closes the upstream)
            for task, writer in self._open.items():
                writer.transport.abort()
                task.cancel()
            if self._open:
                await asyncio.wait(list(self._open), timeout=5)
            with contextlib.suppress(Exception):  # bounded: a connection the loop never let go (lds.platform.proactor)
                await asyncio.wait_for(self._server.wait_closed(), 5)
        await self.dialer.close()

    def snapshot(self) -> dict[str, Any]:
        return dict(self.stats, bytes_up=self._bytes[0], bytes_down=self._bytes[1], block_local=self.block_local)

    def refuses(self, host: str, port: int) -> bool:
        """A destination given as a local address or localhost name that is not an LDS endpoint (no DNS lookup)."""
        return self.block_local and (host, port) not in self.local_bypass and is_local_destination(host)

    async def _direct_addresses(self, host: str, port: int, family: int = 0) -> list[str]:
        """A direct or plain SOCKS4 dialer resolves names here: the addresses to dial, none when one of them is local
        (a name can point anywhere, e.g. DNS rebinding). The checked addresses are dialed, never the name again."""
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
        except OSError as e:
            raise DialError("connect_failed", f"{host}: {e}") from e
        addresses = list(dict.fromkeys(str(i[4][0]) for i in infos))
        return [] if any(is_local_destination(a) for a in addresses) else addresses

    async def _resolved(self, host: str) -> list[str]:
        """The addresses of `host` from the network's DNS servers through the upstream (resolvers): an error when
        they give none (the page sees an unreachable host, never the proxy's answer instead), none when one of them
        is local and block_local is on (a name can point anywhere, e.g. DNS rebinding)."""
        from lds.network.udp_relay import resolve_through_proxy

        now = time.monotonic()
        expiry, addresses = self._names.get(host, (0.0, []))
        if expiry <= now:
            addresses = await resolve_through_proxy(self.dialer, self.resolvers, host)
            if addresses:
                if len(self._names) >= NAME_CACHE_SIZE:
                    self._names = {k: v for k, v in self._names.items() if v[0] > now}
                if len(self._names) < NAME_CACHE_SIZE:
                    self._names[host] = (now + NAME_TTL_S, addresses)
        if not addresses:
            self.stats["dns_failed"] = self.stats.get("dns_failed", 0) + 1
            raise DialError("host_unreachable", f"{host}: no address from the network's DNS servers")
        return [] if self.block_local and any(is_local_destination(a) for a in addresses) else addresses

    @staticmethod
    async def _dial(dialer: Dialer, targets: list[str], port: int) -> tuple[Any, Any]:
        for target in targets[:-1]:  # the resolved addresses in order, as a client dialing a name would
            with contextlib.suppress(DialError):
                return await dialer.open_tcp(target, port)
        return await dialer.open_tcp(targets[-1], port)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Chromium cannot authenticate to a SOCKS5 proxy, so the gateway checks who connected instead:
        # only processes of this user (the profile's browser) may use the profile's upstream.
        peer = writer.get_extra_info("peername")
        if not peer or not peer_is_this_user(peer[1], self.port):
            self.stats["refused"] = self.stats.get("refused", 0) + 1
            writer.close()
            return
        if self._server is None or not self._server.is_serving():  # accepted as stop() began: it ends no relay late
            writer.transport.abort()
            return
        task = asyncio.current_task()
        assert task is not None  # a stream handler runs in its own task
        self._open[task] = writer
        self.stats["connections"] += 1
        self.stats["active"] += 1
        try:
            await self._serve(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError, DialError):
            pass
        finally:
            del self._open[task]
            self.stats["active"] -= 1
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        ver, n = await reader.readexactly(2)
        methods = await reader.readexactly(n)
        if ver != 5 or 0 not in methods:
            writer.write(b"\x05\xff")
            await writer.drain()
            return
        writer.write(b"\x05\x00")
        await writer.drain()
        ver, cmd, _ = await reader.readexactly(3)
        host, port = await read_socks5_addr(reader)
        if cmd != 1:  # only CONNECT: Chromium never asks for UDP ASSOCIATE or BIND
            writer.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            return
        if self.blocked and blocklist.matches(host, self.blocked):
            self.stats["blocked"] += 1
            writer.write(_REFUSED)
            await writer.drain()
            return
        dialer = self._direct if (host, port) in self.local_bypass else self.dialer
        try:
            targets = [host]
            if dialer is self.dialer and self.resolvers and not _is_address(host):
                targets = await self._resolved(host)
            # direct and plain SOCKS4 (IPv4 only) resolve names on this host: check and dial the addresses
            elif dialer is self.dialer and self.block_local and dialer.kind in ("direct", "socks4"):
                family = socket.AF_INET if dialer.kind == "socks4" else 0
                targets = await self._direct_addresses(host, port, family)
            if not targets or self.refuses(host, port):  # fail fast: the page sees a refused connection
                self.stats["blocked_local"] += 1
                log.info("gateway_local_refused", port=port)
                writer.write(_REFUSED)
                await writer.drain()
                return
            ur, uw = await self._dial(dialer, targets, port)
        except DialError as e:
            self.stats["failed"] += 1
            self.stats["last_error"] = e.message
            log.info("gateway_dial_failed", code=e.code, error=e.message)
            writer.write(b"\x05" + bytes([_REPLY_FOR.get(e.code, 1)]) + b"\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            return
        writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        await writer.drain()
        await relay(reader, writer, ur, uw, self._bytes)
        self.stats["bytes_up"], self.stats["bytes_down"] = self._bytes
