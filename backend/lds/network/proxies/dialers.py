"""Outbound TCP dialers: direct, HTTP(S) CONNECT, SOCKS4/4a, SOCKS5 (RFC 1928/1929), SSH direct-tcpip."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import socket
import ssl
import struct
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from lds.core.errors import LdsError


class Reader(Protocol):
    async def read(self, n: int = -1) -> bytes: ...


class Writer(Protocol):
    def write(self, data: bytes) -> None: ...
    async def drain(self) -> None: ...
    def close(self) -> None: ...


Conn = tuple[Any, Any]


class DialError(LdsError):
    def __init__(self, code: str, message: str, *, hint: str | None = None) -> None:
        super().__init__(code, message, status=502, hint=hint)


async def _read_exact(reader: asyncio.StreamReader, n: int) -> bytes:
    try:
        return await reader.readexactly(n)
    except asyncio.IncompleteReadError as e:
        raise DialError("proxy_closed", "proxy closed the connection during the handshake") from e


def encode_socks5_addr(host: str, port: int) -> bytes:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        name = host.encode("idna")
        if len(name) > 255:
            raise DialError("bad_host", "host name too long for SOCKS5") from None
        return b"\x03" + bytes([len(name)]) + name + struct.pack("!H", port)
    if ip.version == 4:
        return b"\x01" + ip.packed + struct.pack("!H", port)
    return b"\x04" + ip.packed + struct.pack("!H", port)


async def read_socks5_addr(reader: asyncio.StreamReader) -> tuple[str, int]:
    atyp = (await _read_exact(reader, 1))[0]
    if atyp == 1:
        host = str(ipaddress.IPv4Address(await _read_exact(reader, 4)))
    elif atyp == 4:
        host = str(ipaddress.IPv6Address(await _read_exact(reader, 16)))
    elif atyp == 3:
        ln = (await _read_exact(reader, 1))[0]
        host = (await _read_exact(reader, ln)).decode("idna")
    else:
        raise DialError("socks_protocol", f"unknown SOCKS5 address type {atyp}")
    (port,) = struct.unpack("!H", await _read_exact(reader, 2))
    return host, port


SOCKS5_REPLIES = {
    1: "general SOCKS server failure",
    2: "connection not allowed by ruleset",
    3: "network unreachable",
    4: "host unreachable",
    5: "connection refused",
    6: "TTL expired",
    7: "command not supported",
    8: "address type not supported",
}


async def socks5_handshake(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, username: str | None, password: str | None
) -> None:
    methods = b"\x00\x02" if username else b"\x00"
    writer.write(b"\x05" + bytes([len(methods)]) + methods)
    await writer.drain()
    ver, method = await _read_exact(reader, 2)
    if ver != 5:
        raise DialError("socks_protocol", "server is not a SOCKS5 proxy")
    if method == 0xFF:
        raise DialError(
            "proxy_auth",
            "SOCKS5 server accepted none of our auth methods",
            hint="set username/password if the proxy requires them",
        )
    if method == 2:
        if not username:
            raise DialError("proxy_auth", "SOCKS5 server requires username/password")
        u, p = username.encode(), (password or "").encode()
        if len(u) > 255 or len(p) > 255:
            raise DialError("proxy_auth", "SOCKS5 credentials longer than 255 bytes")
        writer.write(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
        await writer.drain()
        _v, status = await _read_exact(reader, 2)
        if status != 0:
            raise DialError("proxy_auth", "SOCKS5 username/password rejected")
    elif method != 0:
        raise DialError("socks_protocol", f"SOCKS5 server chose unsupported method {method}")


async def socks5_request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, cmd: int, host: str, port: int
) -> tuple[str, int]:
    writer.write(b"\x05" + bytes([cmd]) + b"\x00" + encode_socks5_addr(host, port))
    await writer.drain()
    ver, rep, _rsv = await _read_exact(reader, 3)
    if ver != 5:
        raise DialError("socks_protocol", "bad SOCKS5 reply")
    bnd = await read_socks5_addr(reader)
    if rep != 0:
        code = "udp_associate_unsupported" if (cmd == 3 and rep == 7) else "proxy_refused"
        raise DialError(code, f"SOCKS5: {SOCKS5_REPLIES.get(rep, f'error {rep}')}")
    return bnd


Connector = Callable[[str, int], Awaitable[socket.socket]]


class Dialer(ABC):
    kind = "abstract"
    # In a profile network namespace the upstream proxy is outside: lds-helper opens the TCP connection in
    # the root namespace and hands over the socket. None = connect directly.
    connector: Connector | None = None
    # The profile's ip_family ipv4 (LDS gateway, proxy mode): IPv6 address targets are refused; the proxy resolves
    # names itself and picks the family on its side (not controllable from here).
    ipv4_only = False

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    async def _upstream(
        self, host: str, port: int, *, ssl_ctx: ssl.SSLContext | None = None, server_hostname: str | None = None
    ) -> Conn:
        if self.connector is not None:
            sock = await self.connector(host, port)
            return await asyncio.open_connection(sock=sock, ssl=ssl_ctx, server_hostname=server_hostname)
        return await asyncio.open_connection(host, port, ssl=ssl_ctx, server_hostname=server_hostname)

    @abstractmethod
    async def _open(self, host: str, port: int) -> Conn: ...

    async def open_tcp(self, host: str, port: int) -> Conn:
        if self.ipv4_only and ":" in host:  # an IPv6 literal (names and IPv4 have no colon)
            raise DialError("ipv6_refused", f"{host} is an IPv6 address and the profile's IP family is ipv4")
        try:
            return await asyncio.wait_for(self._open(host, port), self.timeout)
        except TimeoutError as e:
            raise DialError("timeout", f"{self.kind}: connecting to {host}:{port} timed out") from e
        except OSError as e:
            raise DialError("connect_failed", f"{self.kind}: {e}") from e

    async def close(self) -> None:
        return None

    def describe(self) -> dict[str, Any]:
        return {"kind": self.kind}


class DirectDialer(Dialer):
    kind = "direct"

    async def _open(self, host: str, port: int) -> Conn:
        return await asyncio.open_connection(host, port)


class _ProxyDialer(Dialer):
    def __init__(
        self, host: str, port: int, username: str | None = None, password: str | None = None, timeout: float = 15.0
    ) -> None:
        super().__init__(timeout)
        self.host, self.port, self.username, self.password = host, port, username, password

    def describe(self) -> dict[str, Any]:
        return {"kind": self.kind, "endpoint": f"{self.host}:{self.port}", "auth": bool(self.username)}


class HttpProxyDialer(_ProxyDialer):
    """HTTP CONNECT (TCP only). `tls=True` speaks TLS to the proxy itself (an "HTTPS proxy")."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str | None = None,
        password: str | None = None,
        *,
        tls: bool = False,
        verify_tls: bool = True,
        ca_file: str | None = None,
        timeout: float = 15.0,
    ) -> None:
        super().__init__(host, port, username, password, timeout)
        self.tls, self.verify_tls, self.ca_file = tls, verify_tls, ca_file
        self.kind = "https" if tls else "http"

    def _ssl(self) -> ssl.SSLContext | None:
        if not self.tls:
            return None
        ctx = ssl.create_default_context(cafile=self.ca_file)
        if not self.verify_tls:  # explicit per-network opt-out, surfaced as a warning in the UI
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    async def _open(self, host: str, port: int) -> Conn:
        try:
            reader, writer = await self._upstream(
                self.host, self.port, ssl_ctx=self._ssl(), server_hostname=self.host if self.tls else None
            )
        except ssl.SSLCertVerificationError as e:
            raise DialError(
                "proxy_tls",
                f"proxy TLS certificate rejected: {e.verify_message}",
                hint="add the proxy CA file or fix the proxy certificate",
            ) from e
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        lines = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
        if self.username:
            cred = base64.b64encode(f"{self.username}:{self.password or ''}".encode()).decode()
            lines.append(f"Proxy-Authorization: Basic {cred}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        await writer.drain()
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
            writer.close()
            raise DialError("proxy_closed", "HTTP proxy closed the connection or sent an oversized reply") from e
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = status_line.split(" ", 2)
        code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if code == 200:
            return reader, writer
        writer.close()
        if code == 407:
            raise DialError(
                "proxy_auth", "HTTP proxy requires authentication (407)", hint="check the proxy username and password"
            )
        raise DialError("proxy_refused", f"HTTP proxy answered: {status_line}")


class Socks4Dialer(_ProxyDialer):
    """SOCKS4 (IPv4 only) or SOCKS4a (`remote_dns=True`: the proxy resolves names)."""

    def __init__(self, host: str, port: int, user_id: str = "", remote_dns: bool = True, timeout: float = 15.0) -> None:
        super().__init__(host, port, user_id or None, None, timeout)
        self.remote_dns = remote_dns
        self.kind = "socks4a" if remote_dns else "socks4"

    async def _open(self, host: str, port: int) -> Conn:
        try:
            ip = ipaddress.ip_address(host)
            if ip.version != 4:
                raise DialError("bad_host", "SOCKS4 cannot reach IPv6 addresses")
            addr, tail = ip.packed, b""
        except ValueError:
            if self.remote_dns:
                addr, tail = b"\x00\x00\x00\x01", host.encode("idna") + b"\x00"
            else:
                infos = await asyncio.get_running_loop().getaddrinfo(host, port, family=socket.AF_INET)
                addr, tail = ipaddress.IPv4Address(infos[0][4][0]).packed, b""
        reader, writer = await self._upstream(self.host, self.port)
        writer.write(b"\x04\x01" + struct.pack("!H", port) + addr + (self.username or "").encode() + b"\x00" + tail)
        await writer.drain()
        _vn, cd = (await _read_exact(reader, 8))[:2]
        if cd != 0x5A:
            writer.close()
            raise DialError("proxy_refused", f"SOCKS4 request rejected (code {cd:#x})")
        return reader, writer


class Socks5Dialer(_ProxyDialer):
    kind = "socks5"

    async def _open(self, host: str, port: int) -> Conn:
        reader, writer = await self._upstream(self.host, self.port)
        try:
            await socks5_handshake(reader, writer, self.username, self.password)
            await socks5_request(reader, writer, 1, host, port)
        except BaseException:
            writer.close()
            raise
        return reader, writer


class SshDialer(Dialer):
    """SSH `direct-tcpip` channels over one shared, keepalive-checked, auto-reconnecting connection."""

    kind = "ssh"

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        *,
        password: str | None = None,
        private_key: str | None = None,
        passphrase: str | None = None,
        use_agent: bool = False,
        known_hosts: str | None,
        keepalive_s: int = 15,
        timeout: float = 15.0,
    ) -> None:
        super().__init__(timeout)
        self.host, self.port, self.username = host, port, username
        self.password, self.private_key, self.passphrase = password, private_key, passphrase
        self.use_agent, self.known_hosts, self.keepalive_s = use_agent, known_hosts, keepalive_s
        self._conn: Any = None
        self._lock = asyncio.Lock()
        self.reconnects = 0
        self.log: list[str] = []

    def describe(self) -> dict[str, Any]:
        return {
            "kind": "ssh",
            "endpoint": f"{self.host}:{self.port}",
            "user": self.username,
            "reconnects": self.reconnects,
            "log": self.log[-20:],
            "udp": False,
        }

    async def _connect(self) -> Any:
        import asyncssh

        if not self.known_hosts:
            raise DialError(
                "ssh_host_key_unknown",
                "no trusted host key for this SSH server",
                hint="run the network test, check the fingerprint and trust it",
            )
        keys = None
        if self.private_key:
            keys = [asyncssh.import_private_key(self.private_key, self.passphrase)]
        try:
            sock = await self.connector(self.host, self.port) if self.connector is not None else None
            conn = await asyncssh.connect(
                self.host,
                self.port,
                sock=sock,
                username=self.username,
                password=self.password,
                client_keys=keys,
                agent_path=None if not self.use_agent else (),
                known_hosts=asyncssh.import_known_hosts(self.known_hosts),
                keepalive_interval=self.keepalive_s,
                keepalive_count_max=3,
                connect_timeout=self.timeout,
            )
        except asyncssh.HostKeyNotVerifiable as e:
            raise DialError(
                "ssh_host_key_mismatch",
                f"SSH host key not trusted: {e}",
                hint="the server key changed or is not the one you trusted",
            ) from e
        except asyncssh.PermissionDenied as e:
            raise DialError("ssh_auth", "SSH authentication failed") from e
        except (asyncssh.Error, OSError) as e:
            raise DialError("ssh_connect", f"SSH connection failed: {e}") from e
        self.log.append(f"connected to {self.host}:{self.port}")
        return conn

    async def connection(self) -> Any:
        async with self._lock:
            if self._conn is not None and self._conn.is_closed():
                self._conn = None
                self.reconnects += 1
                self.log.append("connection lost; reconnecting")
            if self._conn is None:
                self._conn = await self._connect()
            return self._conn

    async def _open(self, host: str, port: int) -> Conn:
        import asyncssh

        conn = await self.connection()
        try:
            reader, writer = await conn.open_connection(host, port)
            return reader, writer
        except asyncssh.ChannelOpenError as e:
            raise DialError("ssh_forward", f"SSH server refused forwarding to {host}:{port}: {e.reason}") from e

    async def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            with contextlib.suppress(Exception):
                await self._conn.wait_closed()
            self._conn = None


async def ssh_host_key_fingerprint(host: str, port: int, timeout: float = 10) -> dict[str, str]:
    """Fetch the server host key without authenticating, for trust-on-explicit-approval."""
    import asyncssh

    try:
        key = await asyncio.wait_for(asyncssh.get_server_host_key(host, port), timeout)
    except (asyncssh.Error, OSError, TimeoutError) as e:
        raise DialError("ssh_connect", f"cannot fetch SSH host key: {e}") from e
    if key is None:
        raise DialError("ssh_connect", "server sent no host key")
    line = key.export_public_key("openssh").decode().strip()
    return {
        "fingerprint": key.get_fingerprint("sha256"),
        "known_hosts_line": f"[{host}]:{port} {line}" if port != 22 else f"{host} {line}",
    }


# The loop keeps only weak references to tasks: a relay whose transports left the selector would be collected while
# pending (and, resurrected by a stream finalizer, stepped once more at shutdown: "cannot reuse already awaited
# coroutine"). Running pipes stay referenced here.
_PIPES: set[asyncio.Task[None]] = set()


async def relay(r1: Any, w1: Any, r2: Any, w2: Any, counter: list[int] | None = None) -> None:
    """Copy both directions until either side closes; counter = [bytes a->b, bytes b->a]. Cancelled, it cancels
    and awaits both pipes before it closes the writers."""

    async def pipe(src: Any, dst: Any, idx: int) -> None:
        try:
            while True:
                data = await src.read(65536)
                if not data:
                    break
                dst.write(data)
                await dst.drain()
                if counter is not None:
                    counter[idx] += len(data)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                # asyncio writers expose can_write_eof(); SSH writers just have write_eof().
                if not hasattr(dst, "can_write_eof") or dst.can_write_eof():
                    dst.write_eof()

    pipes = (asyncio.create_task(pipe(r1, w2, 0)), asyncio.create_task(pipe(r2, w1, 1)))
    _PIPES.update(pipes)
    for task in pipes:
        task.add_done_callback(_PIPES.discard)
    try:
        await asyncio.gather(*pipes)
    finally:
        for task in pipes:
            task.cancel()
        try:
            await asyncio.gather(*pipes, return_exceptions=True)
        finally:
            for writer in (w1, w2):
                with contextlib.suppress(Exception):
                    writer.close()
