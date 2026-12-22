"""TLS-rewriting MITM proxy (TLS fingerprint "variant 2"): make a browser's HTTPS traffic reach the destination with a
chosen TLS fingerprint (JA3/JA4) instead of the engine's own.

A browser's JA3/JA4 is fixed by its TLS library (WebKitGTK -> GnuTLS here), which does not match Safari on Apple. The
only way to change it is to re-originate the TLS handshake. This proxy does exactly that: the browser is pointed at it
as an HTTP proxy; on CONNECT it terminates the browser's TLS with a locally-trusted leaf cert (ca.py), reads the plain
HTTP request, and re-issues it to the destination through curl_cffi with a Safari impersonation profile — so the
destination sees Safari's ClientHello. The outbound request can be dialed through an upstream IP proxy (SOCKS5 /
HTTP CONNECT), which only tunnels bytes, so the destination sees Safari's JA3/JA4 AND the upstream's exit IP.

Scope (see README): the browser side is HTTP/2 over TLS (ALPN h2, http/1.1: WebSockets and plain-HTTP requests stay
HTTP/1.1); the outbound leg is what curl_cffi negotiates with the Safari fingerprint: h2 or HTTP/1.1, and HTTP/3 to an
origin that advertised it (Alt-Svc), as Safari does, where the session's network carries UDP (`h3`). Each response
names that hop in X-LDS-Next-Hop (WebKit patch 0010 makes it nextHopProtocol and drops the header). The outbound
verifies the real upstream certificate and fails closed (502 + X-LDS-TLS-Error). Request headers are the browser's
own, shaped as the claimed browser's network layer sends them (profiles.request_headers: for Safari, CFNetwork's order
and the values it adds) and sent in that order: curl adds none of its model's (default_headers off) and keeps the
order given (HTTPHEADER_ORDER); a plain http:// request goes as HTTP/1.1, without curl's h2c upgrade, which Safari
never sends. Only processes of this user may use the proxy (it may front a profile's authenticated upstream).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import socket
import socketserver
import ssl
import struct
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from lds.network.gateway import peer_is_this_user
from lds.runtime.tls_proxy.ca import LocalCA
from lds.runtime.tls_proxy.profiles import header_order, request_headers

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

DEFAULT_IMPERSONATE = "safari18_0"
NEXT_HOP = "x-lds-next-hop"  # the protocol of the proxy's hop to the origin, for WebKit patch 0010 (never forwarded)
# headers a proxy must not forward, plus body-framing ones we recompute because we buffer and strip encoding
_HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
    "transfer-encoding", "upgrade", "content-encoding", "content-length", NEXT_HOP,
})  # fmt: skip
_VERSIONS = {1: "http/1.0", 2: "http/1.1", 3: "h2", 30: "h3", 31: "h3"}  # CURLINFO_HTTP_VERSION -> ALPN name
_H3 = re.compile(r'(?:^|,)\s*h3="([^"]*)"([^,]*)')  # Alt-Svc: h3="<host>:<port>"; ma=<seconds>
H3_RETRY_S = 300.0  # an origin whose HTTP/3 failed is asked over TCP for this long
H2_WORKERS = 6  # upstream requests of one browser HTTP/2 connection at a time (as WebKit's HTTP/1.1 connections)
_H2_FORBIDDEN = frozenset({"proxy-connection"})  # connection-specific (RFC 9113 §8.2.2), beyond _HOP_BY_HOP


def available() -> bool:
    """True when the JA3 engine (curl_cffi / curl-impersonate: the 'tls' extra) and the HTTP/2 server side (h2) are
    importable."""
    try:
        import curl_cffi  # noqa: F401
        import h2  # noqa: F401

        return True
    except Exception:  # noqa: BLE001 - any import failure means the engine is unavailable
        return False


def supports(target: str) -> bool:
    """True when the installed curl_cffi has the impersonate `target` (older releases lack the newer Safari ones)."""
    try:
        from curl_cffi.requests import BrowserType

        return target in {b.value for b in BrowserType}
    except Exception:  # noqa: BLE001 - no engine, no target
        return False


def _read_headers(fp: Any) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    while True:
        line = fp.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        name, _, value = line.decode("latin1").partition(":")
        headers.append((name.strip(), value.strip()))
    return headers


def _get(headers: Iterable[tuple[str, str]], name: str) -> str | None:
    for k, v in headers:
        if k.lower() == name:
            return v
    return None


class TlsProxy:
    """A local MITM proxy that re-originates TLS with a Safari fingerprint. Start it, point a browser's proxy at
    `url`, and have the browser trust `ca_cert_path`. Not started until `start()`."""

    def __init__(
        self,
        *,
        ca_dir: str | Path,
        impersonate: str = DEFAULT_IMPERSONATE,
        upstream: str | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
        connect_timeout: float = 30.0,
    ) -> None:
        self.ca = LocalCA(ca_dir)
        self.impersonate = impersonate
        self.partitioned_cookies = False
        self.upstream = upstream
        self.timeout = connect_timeout
        # HTTP/3 to origins that advertise it, on the session's UDP path: False where the network carries no UDP.
        # `quic_via`: (host, port) -> the local UDP forwarder to that origin through the network's UDP relay (a SOCKS5
        # association), or None to refuse; unset: curl's own UDP (this process's network: direct, or a namespace).
        self.h3 = False
        self.quic_via: Callable[[str, int], tuple[str, int] | None] | None = None
        self._alt: dict[str, float] = {}  # "host:port" -> until when it offers h3 (Alt-Svc), or -until it failed
        self.legs: dict[str, int] = {}  # browser TLS connections by the protocol they chose (ALPN)
        self._host, self._port = host, port
        self._server: socketserver.TCPServer | None = None
        self._thread: threading.Thread | None = None
        self._ctx: dict[str, ssl.SSLContext] = {}
        self._ctx_lock = threading.Lock()
        # a duplicate of each browser connection being served (wrap_socket detaches the original); None once stopped
        self._open: set[socket.socket] | None = set()
        self._open_lock = threading.Lock()
        self.last_error = ""  # the last upstream failure ("ExceptionName: message"), for reports
        # (host, port) -> True: refused before any upstream request, as a closed port (Socks5Gateway.refuses)
        self.refuse: Callable[[str, int], bool] | None = None
        self.header_order: str | None = None  # profiles.SAFARI_ORDERS' key when not the target's (Chrome on iOS)

    def context_for(self, host: str) -> ssl.SSLContext:
        """A cached server-side SSLContext presenting the leaf cert for `host`; offers h2 and http/1.1."""
        with self._ctx_lock:
            ctx = self._ctx.get(host)
            if ctx is not None:
                return ctx
            cert_pem, key_pem = self.ca.leaf_for(host)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            with tempfile.TemporaryDirectory(prefix="lds-tls-") as tmp:  # load_cert_chain reads files only
                cert_file, key_file = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
                cert_file.write_bytes(cert_pem)
                key_file.write_bytes(key_pem)
                ctx.load_cert_chain(str(cert_file), str(key_file))
            ctx.set_alpn_protocols(["h2", "http/1.1"])
            self._ctx[host] = ctx
            return ctx

    def learn_alt_svc(self, origin: str, value: str | None) -> None:
        """An origin's Alt-Svc header: h3 on its own host (`h3=":443"`) until its max-age (24 h by default, at most a
        day); "clear" forgets it."""
        if not value:
            return
        if value.strip() == "clear":
            self._alt.pop(origin, None)
            return
        if -self._alt.get(origin, 0.0) > time.monotonic():
            return  # its HTTP/3 failed lately: TCP until H3_RETRY_S has passed
        for alt, params in _H3.findall(value):
            if alt.rpartition(":")[0] not in ("", origin.rpartition(":")[0]):
                continue  # another host: Safari connects to it, LDS keeps to the origin (the proxy's routing)
            ma = re.search(r"ma=(\d+)", params)
            self._alt[origin] = time.monotonic() + min(int(ma.group(1)) if ma else 86400, 86400)
            return

    def offers_h3(self, origin: str) -> bool:
        return self.h3 and self._alt.get(origin, 0.0) > time.monotonic()

    def h3_failed(self, origin: str) -> None:
        self._alt[origin] = -(time.monotonic() + H3_RETRY_S)  # negative: not offered; learn_alt_svc may renew it

    def leaf_pem(self, host: str) -> str:
        """The certificate the proxy presents for `host`: what a browser allows for that host alone (webkit.run's
        `trust`) instead of trusting the CA or ignoring TLS errors."""
        return self.ca.leaf_for(host)[0].decode()

    def start(self) -> tuple[str, int]:
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                # as the profile gateway: only this user's processes (the browser LDS started) may use the proxy
                if not peer_is_this_user(self.client_address[1], proxy._port):
                    return
                ref = self.request.dup()
                with proxy._open_lock:
                    if proxy._open is None:  # stopped
                        ref.close()
                        return
                    proxy._open.add(ref)
                try:
                    with contextlib.suppress(OSError):  # a connection cut by either side (stop() too) just ends
                        _handle_connection(self.request, proxy)
                finally:
                    with proxy._open_lock:
                        if proxy._open is not None:
                            proxy._open.discard(ref)
                    ref.close()

        server = socketserver.ThreadingTCPServer((self._host, self._port), Handler, bind_and_activate=False)
        server.daemon_threads = True
        server.allow_reuse_address = True
        server.server_bind()
        server.server_activate()
        self._host, self._port = str(server.server_address[0]), int(server.server_address[1])
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="lds-tls-proxy", daemon=True)
        self._thread.start()
        return self._host, self._port

    def stop(self) -> None:
        """Stop accepting and end the connections being served (a WebSocket, a long poll): the browser's side closes
        now; a handler blocked on its upstream ends when that connection goes (the route's gateway cuts it)."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        with self._open_lock:
            for ref in self._open or ():
                with contextlib.suppress(OSError):
                    ref.shutdown(socket.SHUT_RDWR)  # shutdown, not close: the handler's own socket shares it
            self._open = None

    @property
    def address(self) -> tuple[str, int]:
        return self._host, self._port

    @property
    def url(self) -> str:
        """Its HTTP face (CONNECT); the same port serves SOCKS5 (`webkit.run` gives WebKit that one)."""
        return f"http://{self._host}:{self._port}"

    @property
    def ca_cert_path(self) -> Path:
        return self.ca.ca_cert_path

    def __enter__(self) -> TlsProxy:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


class PassingListener:
    """The loopback address of a TlsProxy that runs in another network namespace (a WebKit session of a profile with
    OS isolation, lds.devicelab.tls): it accepts this user's connections here and passes each socket (SCM_RIGHTS) over
    the unix socket `path` to that proxy (`serve_passed`), which serves it; the proxy's own connections leave from
    its namespace. Closing the listener ends the proxy."""

    def __init__(self, path: str | Path) -> None:
        self._ctl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._ctl.connect(str(path))
        self._srv = socket.create_server(("127.0.0.1", 0))
        self.port = int(self._srv.getsockname()[1])
        threading.Thread(target=self._accept, name="lds-tls-pass", daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _accept(self) -> None:
        while True:
            try:
                conn, addr = self._srv.accept()
            except OSError:  # closed
                return
            with conn:  # only this user's processes (the browser LDS started), as TlsProxy itself checks
                if peer_is_this_user(addr[1], self.port):
                    try:
                        socket.send_fds(self._ctl, [b"c"], [conn.fileno()])
                    except OSError:  # the proxy is gone: refuse what comes
                        self.close()
                        return

    def close(self) -> None:
        _close_quietly(self._srv)
        _close_quietly(self._ctl)


def serve_passed(proxy: TlsProxy, path: str | Path, accept_timeout: float = 60.0) -> None:
    """Serve the connections a PassingListener of this user passes over the unix socket `path` with `proxy`'s rules,
    until that listener closes (or none connects within `accept_timeout`)."""
    srv = _bind_private(path)
    srv.settimeout(accept_timeout)
    try:
        while True:
            ctl, _ = srv.accept()
            if _same_user(ctl):
                break
            ctl.close()
    finally:
        srv.close()
    with ctl:
        while True:
            msg, fds, _flags, _addr = socket.recv_fds(ctl, 1, 4)
            for fd in fds:
                threading.Thread(target=_serve_passed, args=(socket.socket(fileno=fd), proxy), daemon=True).start()
            if not msg:
                return


def _bind_private(path: str | Path) -> socket.socket:
    """A listening unix socket at `path` (0600) that appears only once it accepts: LDS connects as soon as it exists."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    tmp = Path(f"{path}.tmp")
    srv.bind(str(tmp))
    tmp.chmod(0o600)
    srv.listen(16)
    tmp.rename(path)
    return srv


def _same_user(conn: socket.socket) -> bool:
    if sys.platform == "darwin":  # SOL_LOCAL's LOCAL_PEERCRED: struct xucred (cr_version, cr_uid, ...), 76 bytes
        cred = struct.unpack_from("2I", conn.getsockopt(0, socket.LOCAL_PEERCRED, 76))
    else:  # struct ucred: pid, uid, gid
        cred = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    uid: int = cred[1]
    return uid == os.getuid()


def _namespace_tcp(proxy: TlsProxy | None, host: str, port: int) -> socket.socket:
    """A TCP connection made in this namespace: through its gateway to the network's proxy where the proxy has one
    (`proxy.upstream`, a SOCKS5 CONNECT), else straight out (a tunnel's namespace; an offline one has no route)."""
    from lds.network.proxies.dialers import encode_socks5_addr

    upstream = urlsplit(proxy.upstream) if proxy is not None and proxy.upstream else None
    s = socket.create_connection((host, port) if upstream is None else (upstream.hostname, upstream.port), timeout=15)
    if upstream is None:
        s.settimeout(None)  # blocking, as the receiver takes it (the flag goes with the descriptor)
        return s
    try:
        s.sendall(b"\x05\x01\x00")
        if _recv_exact(s, 2) != b"\x05\x00":
            raise OSError("the namespace's gateway refused the SOCKS5 greeting")
        s.sendall(b"\x05\x01\x00" + encode_socks5_addr(host, port))
        _ver, rep, _rsv, atyp = _recv_exact(s, 4)
        if rep:
            raise OSError(f"the namespace's gateway refused {host}:{port} (SOCKS5 reply {rep})")
        _recv_exact(s, {1: 4, 4: 16}.get(atyp) or _recv_exact(s, 1)[0])
        _recv_exact(s, 2)
    except BaseException:
        s.close()
        raise
    s.settimeout(None)
    return s


def serve_udp_requests(path: str | Path, proxy: TlsProxy | None = None) -> None:
    """In the session's network namespace: on the unix socket `path`, give this user a UDP socket made here (b"u",
    SCM_RIGHTS: its datagrams take the namespace's routes), the IPv4 addresses of a name from the namespace's
    resolver (b"r" + name, a JSON list) or a TCP connection made here (b"t" + JSON [host, port], _namespace_tcp; b"e"
    and why when it fails). Serves until the process ends (a daemon thread of it)."""
    srv = _bind_private(path)

    def answer(conn: socket.socket) -> None:
        with conn:
            if not _same_user(conn):
                return
            req = conn.recv(300)
            if req == b"u":
                udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                with udp:
                    socket.send_fds(conn, [b"u"], [udp.fileno()])
            elif req[:1] == b"r":
                try:
                    infos = socket.getaddrinfo(req[1:].decode("idna"), None, socket.AF_INET, socket.SOCK_DGRAM)
                    addresses = sorted({str(i[4][0]) for i in infos})
                except (OSError, UnicodeError):
                    addresses = []
                conn.sendall(json.dumps(addresses).encode())
            elif req[:1] == b"t":
                try:
                    host, port = json.loads(req[1:])
                    tcp = _namespace_tcp(proxy, str(host), int(port))
                except (OSError, ValueError, TypeError) as e:
                    conn.sendall(b"e" + str(e).encode()[:200])
                    return
                with tcp:
                    socket.send_fds(conn, [b"t"], [tcp.fileno()])

    def loop() -> None:
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=answer, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, name="lds-tls-udp", daemon=True).start()


def namespace_udp_socket(path: str | Path) -> socket.socket:
    """A UDP socket made in the session's network namespace (serve_udp_requests at `path`)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(10)
        c.connect(str(path))
        c.sendall(b"u")
        _msg, fds, _flags, _addr = socket.recv_fds(c, 1, 1)
    if not fds:
        raise OSError("the session's network namespace gave no UDP socket")
    return socket.socket(fileno=fds[0])


def namespace_tcp_socket(path: str | Path, host: str, port: int) -> socket.socket:
    """A TCP connection to `host`:`port` made in the session's network namespace (serve_udp_requests at `path`)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(30)
        c.connect(str(path))
        c.sendall(b"t" + json.dumps([host, port]).encode())
        msg, fds, _flags, _addr = socket.recv_fds(c, 300, 1)
    if not fds:
        raise OSError(msg[1:].decode(errors="replace") or "the session's network namespace gave no TCP connection")
    return socket.socket(fileno=fds[0])


def namespace_resolve(path: str | Path, name: str) -> list[str]:
    """The IPv4 addresses of `name` from the session's network namespace's resolver (serve_udp_requests)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(15)
        c.connect(str(path))
        c.sendall(b"r" + name.encode("idna")[:255])
        data = b""
        while chunk := c.recv(65536):
            data += chunk
    found = json.loads(data or b"[]")
    return [str(a) for a in found] if isinstance(found, list) else []


def _serve_passed(sock: socket.socket, proxy: TlsProxy) -> None:
    try:
        _handle_connection(sock, proxy)
    finally:
        _close_quietly(sock)


def _recv_exact(sock: Any, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            raise OSError("the client closed the connection")
        out += chunk
    return out


def _socks5(sock: Any, proxy: TlsProxy) -> tuple[str, int] | None:
    """A SOCKS5 CONNECT (RFC 1928; no authentication: only this user's processes reach the proxy, as its HTTP face):
    the destination, after the success reply; None after a refusal (a refused destination as a closed port)."""
    _ver, n = _recv_exact(sock, 2)
    if 0 not in _recv_exact(sock, n):
        sock.sendall(b"\x05\xff")
        return None
    sock.sendall(b"\x05\x00")
    _ver, cmd, _rsv, atyp = _recv_exact(sock, 4)
    if atyp == 1:
        host = socket.inet_ntop(socket.AF_INET, _recv_exact(sock, 4))
    elif atyp == 4:
        host = socket.inet_ntop(socket.AF_INET6, _recv_exact(sock, 16))
    elif atyp == 3:
        host = _recv_exact(sock, _recv_exact(sock, 1)[0]).decode("idna")
    else:
        sock.sendall(b"\x05\x08\x00\x01" + bytes(6))  # address type not supported
        return None
    (port,) = struct.unpack(">H", _recv_exact(sock, 2))
    if cmd != 1 or (proxy.refuse is not None and proxy.refuse(host, port)):
        sock.sendall((b"\x05\x07" if cmd != 1 else b"\x05\x02") + b"\x00\x01" + bytes(6))
        return None
    sock.sendall(b"\x05\x00\x00\x01" + bytes(6))
    return host, port


def _tunnel(sock: Any, proxy: TlsProxy, host: str, port: int, *, sniff: bool = False) -> None:
    """A tunnel to `host`:`port` from the browser: its TLS ends here with the host's leaf (HTTP/2 when it offers it);
    `sniff`: a tunnel whose first byte is no TLS record is plain HTTP (SOCKS5 to an http:// origin)."""
    name = f"[{host}]" if ":" in host else host
    if sniff and sock.recv(1, socket.MSG_PEEK) != b"\x16":
        _serve(sock, sock.makefile("rb"), proxy, base=f"http://{name}:{port}")
        return
    try:
        tls = proxy.context_for(host).wrap_socket(sock, server_side=True)
    except (ssl.SSLError, OSError):
        return
    base = f"https://{name}:{port}"
    alpn = tls.selected_alpn_protocol() or "http/1.1"
    proxy.legs[alpn] = proxy.legs.get(alpn, 0) + 1
    try:
        if alpn == "h2":
            _serve_h2(tls, proxy, base)
        else:
            _serve(tls, tls.makefile("rb"), proxy, base=base)
    finally:
        _close_quietly(tls)


def _handle_connection(sock: Any, proxy: TlsProxy) -> None:
    """One browser connection: SOCKS5 (WebKit's: libsoup offers HTTP/2 only off HTTP proxies) or HTTP (CONNECT, or an
    absolute-form plain-HTTP request), on the same port."""
    sock.settimeout(proxy.timeout)
    try:
        if sock.recv(1, socket.MSG_PEEK) == b"\x05":
            target = _socks5(sock, proxy)
            if target is not None:
                _tunnel(sock, proxy, *target, sniff=True)
            return
    except (OSError, UnicodeError, ValueError):
        return
    fp = sock.makefile("rb")
    first = fp.readline()
    if not first:
        return
    parts = first.decode("latin1").split()
    if len(parts) < 3:
        sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
        return
    if parts[0].upper() == "CONNECT":
        if _refused(proxy, parts[1], 443):
            return  # closed without a tunnel: the browser sees a failed connection, as for a closed port
        try:
            dest = urlsplit(f"//{parts[1]}")
            host, port = dest.hostname or "", dest.port or 443
        except ValueError:
            host, port = "", 0
        if not host:
            sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            return
        _read_headers(fp)  # drain the CONNECT headers
        sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        _tunnel(sock, proxy, host, port)
    elif parts[1].startswith(("http://", "https://")):
        # a plain (non-CONNECT) HTTP proxy request has an absolute-form target (GET http://host/path); no TLS to end
        _serve(sock, fp, proxy, base="", first_line=first)
    else:
        sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")  # not a proxy request


def _refused(proxy: TlsProxy, netloc: str, default_port: int) -> bool:
    if proxy.refuse is None:
        return False
    try:
        u = urlsplit(f"//{netloc}")
        return proxy.refuse(u.hostname or "", u.port or default_port)
    except ValueError:  # an unparsable host or port
        return True


def _close_quietly(sock: Any) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()


def _read_chunked(fp: Any) -> bytes:
    out = bytearray()
    while True:
        size_line = fp.readline().split(b";", 1)[0].strip()
        if not size_line:
            break
        size = int(size_line, 16)
        if size == 0:
            while fp.readline().strip():  # consume trailers up to the blank line
                pass
            break
        out += fp.read(size)
        fp.readline()  # the CRLF after the chunk
    return bytes(out)


def _read_body(fp: Any, headers: list[tuple[str, str]]) -> bytes:
    if "chunked" in (_get(headers, "transfer-encoding") or "").lower():
        return _read_chunked(fp)
    length = _get(headers, "content-length")
    return fp.read(int(length)) if length and length.isdigit() else b""


def _session(proxy: TlsProxy, *, h3: bool = False, curl_options: dict[Any, Any] | None = None) -> Any:
    """A curl_cffi session of the proxy's model: over its upstream (`h3` False), or HTTP/3 only without a proxy (curl
    cannot carry QUIC through one): on this process's UDP, or the forwarder `curl_options` point it to."""
    from curl_cffi import requests as creq

    # "all", not per scheme: curl_cffi picks the proxy by URL scheme, and ws:// / wss:// must go upstream too
    proxies: Any = {"all": proxy.upstream} if proxy.upstream and not h3 else None
    # trust_env=False: no_proxy/http_proxy of LDS's environment never route a request around the upstream.
    # discard_cookies: the browser's own Cookie header is the only one sent; a session jar would keep every
    # Set-Cookie and add it to later requests the browser sent without (cross-site XHR, blocked third-party cookies):
    # BrowserAudit's same-origin and cookie tests failed 17 times on WebKit sessions that way.
    # default_headers=False: none of the model's navigation headers (sec-fetch-*, priority u=0, upgrade-insecure-
    # requests) is added to a request the browser sent without them
    return creq.Session(impersonate=proxy.impersonate, proxies=proxies, verify=True, trust_env=False,
                        curl_options=dict(curl_options or {}), discard_cookies=True,
                        default_headers=False)  # fmt: skip


class _Upstream:
    """One browser connection's (or HTTP/2 worker's) way out: a curl_cffi session over the proxy's upstream, and one
    HTTP/3 session per origin that offers it, each reused as a browser reuses its connections."""

    def __init__(self, proxy: TlsProxy) -> None:
        self.proxy, self.tcp = proxy, _session(proxy)
        self._h3: dict[str, tuple[Any, Path | None]] = {}

    def _h3_session(self, host: str, port: int) -> Any | None:
        """HTTP/3 only (V3ONLY never falls back to a direct TCP connection). With a forwarder, curl reaches the origin
        through it (an Alt-Svc entry to the forwarder keeps the origin's name for SNI and the certificate) and
        resolves the origin to loopback, never with this host's resolver."""
        from curl_cffi.const import CurlOpt

        origin = f"{host}:{port}"
        if origin in self._h3:
            return self._h3[origin][0]
        options, alt = None, None
        if self.proxy.quic_via is not None:
            via = self.proxy.quic_via(host, port)
            if via is None:
                return None
            fd, name = tempfile.mkstemp(prefix="lds-altsvc-", suffix=".txt")
            alt = Path(name)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f'h3 {host} {port} h3 {via[0]} {via[1]} "20991231 00:00:00" 0 0\n')
            options = {CurlOpt.ALTSVC: str(alt), CurlOpt.ALTSVC_CTRL: 1 << 5 | 1 << 2,  # H3, read-only file
                       CurlOpt.RESOLVE: [f"{host}:{port}:{via[0]}"]}  # fmt: skip
        self._h3[origin] = (_session(self.proxy, h3=True, curl_options=options), alt)
        return self._h3[origin][0]

    def _drop_h3(self, origin: str) -> None:
        session, alt = self._h3.pop(origin, (None, None))
        with contextlib.suppress(Exception):
            session.close()
        if alt is not None:
            alt.unlink(missing_ok=True)

    def fetch(self, method: str, url: str, headers: dict[str, str], body: bytes) -> tuple[Any, str]:
        """The upstream response (streamed) and the protocol of its hop: HTTP/3 to an origin that offers it, else
        over the upstream (any HTTP/3 failure too: the origin is then asked over TCP for H3_RETRY_S)."""
        from curl_cffi.const import CurlHttpVersion, CurlOpt

        shaped = request_headers(self.proxy.impersonate, list(headers.items()), self.proxy.header_order, method)
        order = header_order(shaped)
        request = {"method": method, "headers": shaped, "data": body or None, "allow_redirects": False, "url": url,
                   "stream": True}  # fmt: skip
        u = urlsplit(url)
        origin = f"{u.hostname}:{u.port or 443}"
        resp = None
        if u.scheme == "https" and self.proxy.offers_h3(origin):
            try:
                h3 = self._h3_session(u.hostname or "", u.port or 443)
                wait = min(self.proxy.timeout, 10)  # an origin whose UDP is dropped answers over TCP soon after
                if h3 is not None and order:
                    h3.curl_options[CurlOpt.HTTP3_HTTPHEADER_ORDER] = order
                resp = None if h3 is None else h3.request(**request, http_version=CurlHttpVersion.V3ONLY, timeout=wait)
            except Exception:  # noqa: BLE001 - any QUIC failure: the request goes over TCP instead
                resp = None
            if resp is None:
                self._drop_h3(origin)
                self.proxy.h3_failed(origin)
        if resp is None:
            if order:  # read per request (curl_options): the order of this request's headers
                self.tcp.curl_options[CurlOpt.HTTPHEADER_ORDER] = order
            plain = {"http_version": CurlHttpVersion.V1_1} if u.scheme == "http" else {}  # no h2c upgrade
            resp = self.tcp.request(**request, timeout=self.proxy.timeout, **plain)
        if u.scheme == "https":
            self.proxy.learn_alt_svc(origin, resp.headers.get("alt-svc"))
        return resp, _VERSIONS.get(int(getattr(resp, "http_version", 0) or 0), "")

    def close(self) -> None:
        for origin in list(self._h3):
            self._drop_h3(origin)
        with contextlib.suppress(Exception):
            self.tcp.close()


def _serve(conn: Any, fp: Any, proxy: TlsProxy, *, base: str, first_line: bytes | None = None) -> None:
    upstream = _Upstream(proxy)
    try:
        while True:
            request_line = first_line if first_line is not None else fp.readline()
            first_line = None
            if not request_line:
                return
            try:
                method, target, _ = request_line.decode("latin1").split(" ", 2)
            except ValueError:
                return
            headers = _read_headers(fp)
            body = _read_body(fp, headers)
            forward = {k: v for k, v in headers if k.lower() not in _HOP_BY_HOP}
            keep_alive = (_get(headers, "connection") or "").lower() != "close"
            url = target if target.startswith(("http://", "https://")) else f"{base}{target}"
            u = urlsplit(url)
            if not base and _refused(proxy, u.netloc, 443 if u.scheme == "https" else 80):
                return  # a plain-HTTP request to a refused destination: closed without an answer
            if "websocket" in (_get(headers, "upgrade") or "").lower():
                _serve_websocket(conn, fp, proxy, upstream.tcp, url, headers)
                return
            try:
                resp, hop = upstream.fetch(method, url, forward, body)
            except Exception as exc:  # noqa: BLE001 - any upstream failure becomes a gateway error to the browser
                _bad_gateway(conn, proxy, exc)
                return
            _write_response(conn, resp, keep_alive, no_body=method.upper() == "HEAD", hop=hop)
            if not keep_alive:
                return
    finally:
        upstream.close()


def _bad_gateway(conn: Any, proxy: TlsProxy, exc: Exception) -> None:
    proxy.last_error = f"{type(exc).__name__}: {exc}"[:500]
    conn.sendall(
        b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n"
        b"X-LDS-TLS-Error: " + type(exc).__name__.encode("latin1") + b"\r\n\r\n"
    )


def _serve_websocket(
    conn: Any, fp: Any, proxy: TlsProxy, session: Any, url: str, headers: list[tuple[str, str]]
) -> None:
    from curl_cffi import CurlOpt, CurlWsFlag

    from lds.runtime.tls_proxy import websocket

    ws_url = url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    skip = _HOP_BY_HOP | {"host", "upgrade"}
    extra = {k: v for k, v in headers if k.lower() not in skip and not k.lower().startswith("sec-websocket")}
    response = io.BytesIO()
    # What the site answers, without the CONNECT answer of a proxy before it
    options: dict[str, Any] = {"curl_options": {CurlOpt.HEADERDATA: response, CurlOpt.SUPPRESS_CONNECT_HEADERS: 1}}
    if proxy.partitioned_cookies:
        # Only WebKit can select the cookies and top site for each hop.
        options["allow_redirects"] = False

    def answer() -> tuple[list[bytes], bytes]:
        """The status line's parts and the cookies of the final answer, after early hints.

        The Set-Cookie fields stay separate: an Expires date has a comma.
        """
        status, *fields = response.getvalue().rstrip(b"\r\n").rsplit(b"\r\n\r\n", 1)[-1].split(b"\r\n")
        cookies = [
            f + b"\r\n" for f in fields if f.lower().startswith(b"set-cookie:") and not re.search(rb"[\r\n\0]", f)
        ]
        return status.split(None, 2), b"".join(cookies) if proxy.partitioned_cookies else b""

    try:
        upstream = session.ws_connect(ws_url, headers=extra, autoclose=False, **options)  # relay() closes it
    except Exception as exc:  # noqa: BLE001 - upstream WS refused
        status, cookies = answer()
        if len(status) < 2 or not re.fullmatch(rb"[2-5]\d\d", status[1]):
            _bad_gateway(conn, proxy, exc)
            return
        # The site answered, but not with a WebSocket: its status and cookies go to the browser
        line = b" ".join([b"HTTP/1.1", *status[1:]])
        conn.sendall(line + b"\r\nConnection: close\r\nContent-Length: 0\r\n" + cookies + b"\r\n")
        return
    _, cookies = answer()
    accept = websocket.accept_key(_get(headers, "sec-websocket-key") or "")
    conn.sendall(
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        b"Sec-WebSocket-Accept: " + accept.encode("latin1") + b"\r\n" + cookies + b"\r\n"
    )
    try:
        websocket.relay(conn, fp, upstream, CurlWsFlag)
    finally:
        with contextlib.suppress(Exception):
            upstream.close()


def _chunks(resp: Any) -> Any:
    """The body of a streamed response chunk by chunk, of a read one at once.

    curl_cffi 0.17 streams without a `queue` attribute and leaves `.content` empty until the stream is read.
    """
    content = getattr(resp, "content", b"") or b""
    if content:
        return [content]
    try:
        return resp.iter_content()
    except AssertionError:  # stream mode is not enabled: the body is already in .content
        return [content]


def _headers(resp: Any) -> list[tuple[str, str]]:
    """The upstream response's headers to forward (Content-Encoding/Length/Transfer-Encoding are recomputed)."""
    items = resp.headers.multi_items() if hasattr(resp.headers, "multi_items") else resp.headers.items()
    return [(name, value) for name, value in items if name.lower() not in _HOP_BY_HOP]


def _write_response(tls: Any, resp: Any, keep_alive: bool, *, no_body: bool = False, hop: str = "") -> None:
    reason = getattr(resp, "reason", "") or ""
    out = [f"HTTP/1.1 {resp.status_code} {reason}".encode("latin1")]
    out += [f"{name}: {value}".encode("latin1") for name, value in _headers(resp)]
    if hop:
        out.append(f"X-LDS-Next-Hop: {hop}".encode("latin1"))
    empty = no_body or resp.status_code in (204, 304) or resp.status_code < 200
    out.append(b"Connection: " + (b"keep-alive" if keep_alive else b"close"))
    if empty:
        out += [b"Content-Length: 0", b"\r\n"]
        tls.sendall(b"\r\n".join(out))
        resp.close()
        return
    # stream the (already decoded) body as chunked, so large responses are not buffered in memory
    out += [b"Transfer-Encoding: chunked", b"\r\n"]
    tls.sendall(b"\r\n".join(out))
    try:
        for chunk in _chunks(resp):  # curl chooses the chunk size
            if chunk:
                tls.sendall(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
        tls.sendall(b"0\r\n\r\n")
    finally:
        resp.close()


def _serve_h2(conn: ssl.SSLSocket, proxy: TlsProxy, base: str) -> None:
    """A browser connection that chose HTTP/2: each stream's request is re-originated (_fetch) by a worker with its own
    curl_cffi session, and its response streamed back within the browser's flow-control windows."""
    import h2.config
    import h2.connection
    import h2.errors
    import h2.events
    import h2.exceptions

    h2c = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding="utf-8",
                                                               validate_inbound_headers=False))  # fmt: skip
    cond = threading.Condition()  # guards h2c and writes to conn; notified on window updates, resets and the end
    requests: dict[int, tuple[list[tuple[str, str]], bytearray]] = {}
    gone: set[int] = set()
    local = threading.local()
    upstreams: list[_Upstream] = []
    closed = threading.Event()

    def flush() -> None:  # under cond
        if data := h2c.data_to_send():
            conn.sendall(data)

    def respond(stream: int, headers: list[tuple[str, str]], body: bytes) -> None:
        if not hasattr(local, "upstream"):
            local.upstream = _Upstream(proxy)
            upstreams.append(local.upstream)
        pseudo = {k: v for k, v in headers if k.startswith(":")}
        method, url = pseudo.get(":method", "GET"), f"{base}{pseudo.get(':path', '/')}"
        forward: dict[str, str] = {}
        for k, v in headers:
            if k.startswith(":") or k in _HOP_BY_HOP:
                continue
            # HTTP/2 may split the Cookie header: one again, where its first part was
            forward[k] = f"{forward[k]}; {v}" if k == "cookie" and k in forward else v
        try:
            resp, hop = local.upstream.fetch(method, url, forward, body)
        except Exception as exc:  # noqa: BLE001 - any upstream failure becomes a gateway error to the browser
            proxy.last_error = f"{type(exc).__name__}: {exc}"[:500]
            with cond, contextlib.suppress(h2.exceptions.H2Error, OSError):
                h2c.send_headers(stream, [(":status", "502"), ("x-lds-tls-error", type(exc).__name__)], end_stream=True)
                flush()
            return
        try:
            out = [(":status", str(resp.status_code)),
                   *((k.lower(), v) for k, v in _headers(resp) if k.lower() not in _H2_FORBIDDEN)]  # fmt: skip
            if hop:
                out.append((NEXT_HOP, hop))
            empty = method == "HEAD" or resp.status_code in (204, 304)
            with cond:
                h2c.send_headers(stream, out, end_stream=empty)
                flush()
            if empty:
                return
            for chunk in _chunks(resp):
                view = memoryview(chunk)
                while view:
                    with cond:
                        while not closed.is_set() and stream not in gone and h2c.local_flow_control_window(stream) <= 0:
                            cond.wait(30)
                        if closed.is_set() or stream in gone:
                            return
                        n = min(len(view), h2c.local_flow_control_window(stream), h2c.max_outbound_frame_size)
                        h2c.send_data(stream, view[:n].tobytes())
                        flush()
                    view = view[n:]
            with cond:
                h2c.end_stream(stream)
                flush()
        except (h2.exceptions.H2Error, OSError):  # the browser reset the stream or went away
            return
        except Exception as exc:  # noqa: BLE001 - the upstream failed mid-body: the stream ends with an error
            proxy.last_error = f"{type(exc).__name__}: {exc}"[:500]
            with cond, contextlib.suppress(h2.exceptions.H2Error, OSError):
                h2c.reset_stream(stream, h2.errors.ErrorCodes.INTERNAL_ERROR)
                flush()
        finally:
            resp.close()

    pool = ThreadPoolExecutor(max_workers=H2_WORKERS, thread_name_prefix="lds-tls-h2")
    try:
        with cond:
            h2c.initiate_connection()
            flush()
        while True:
            try:
                data = conn.recv(65536)
            except (OSError, ssl.SSLError):
                return
            if not data:
                return
            with cond:
                try:
                    events = h2c.receive_data(data)
                except h2.exceptions.H2Error:
                    flush()
                    return
                for ev in events:
                    if isinstance(ev, h2.events.RequestReceived):
                        requests[ev.stream_id] = ([(str(k), str(v)) for k, v in ev.headers], bytearray())
                    elif isinstance(ev, h2.events.DataReceived):
                        if ev.stream_id in requests:
                            requests[ev.stream_id][1].extend(ev.data)
                        h2c.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
                    elif isinstance(ev, h2.events.StreamReset):
                        gone.add(ev.stream_id)
                        requests.pop(ev.stream_id, None)
                    elif isinstance(ev, h2.events.ConnectionTerminated):
                        flush()
                        return
                    if isinstance(ev, (h2.events.RequestReceived, h2.events.DataReceived)) and ev.stream_ended:
                        headers, body = requests.pop(ev.stream_id, ([], bytearray()))
                        pool.submit(respond, ev.stream_id, headers, bytes(body))
                cond.notify_all()  # window updates, resets
                flush()
    finally:
        closed.set()
        with cond:
            cond.notify_all()
        pool.shutdown(wait=True, cancel_futures=True)  # a worker may be in a curl call on its upstream: wait for it
        for up in upstreams:
            up.close()
