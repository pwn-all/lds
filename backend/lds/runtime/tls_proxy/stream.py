"""A TLS byte stream in the session's model (TURN over TLS of a WebKit session, WebKit patch 0083).

Safari's TURN over TLS is Network.framework's TLS with no ALPN, SNI for a name (none for an IP address) and the
certificate checked for the turns: URL's host. On a Mac its
ClientHello is curl-impersonate's Safari model with ALPN off, byte class for byte class (JA3, JA4, the extension
order). `open_tls` makes that connection with curl_cffi (BoringSSL, the model of the session's HTTPS proxy) through
the route's `open_tcp` and hands the caller the plaintext: the GTK and Windows ICE agents then speak plain TURN in
it instead of their own OpenSSL handshake.

curl_cffi declares neither curl_easy_send nor curl_easy_recv: they are called on the libcurl-impersonate it runs on,
its extension module where it links it statically (Linux, macOS: the symbols are exported) or the DLL it links
dynamically on Windows (curl_cffi.libs).
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import select
import socket
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from lds.network.gateway import peer_is_this_user
from lds.network.proxies.dialers import DialError, relay

OpenTcp = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
HANDSHAKE_S = 15.0  # with the guard below, within the relay's TCP_DIAL_S
_AGAIN = 81  # CURLE_AGAIN
_io: tuple[Any, Any] | None = None


def _raw_io() -> tuple[Any, Any]:
    """curl_easy_send and curl_easy_recv of curl_cffi's libcurl-impersonate."""
    global _io
    if _io is None:
        import curl_cffi
        from curl_cffi import _wrapper

        dlls = sorted((Path(curl_cffi.__file__).parent.parent / "curl_cffi.libs").glob("libcurl-impersonate*.dll"))
        lib = ctypes.CDLL(str(dlls[0] if dlls else _wrapper.__file__))
        for f in (lib.curl_easy_send, lib.curl_easy_recv):
            f.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
            f.restype = ctypes.c_int
        _io = (lib.curl_easy_send, lib.curl_easy_recv)
    return _io


def _handshake(name: str, port: int, impersonate: str) -> Any:
    """A curl handle connected over TLS to 127.0.0.1:`port` as `name` (CONNECT_ONLY): raises curl's error."""
    from curl_cffi import Curl, CurlOpt

    host = name.strip("[]")
    url_host = f"[{host}]" if ":" in host else host
    curl = Curl()
    try:
        curl.impersonate(impersonate, default_headers=False)
        curl.setopt(CurlOpt.URL, f"https://{url_host}:{port}/")
        curl.setopt(CurlOpt.RESOLVE, [f"{url_host}:{port}:127.0.0.1"])  # the port leads to the destination
        curl.setopt(CurlOpt.PROXY, "")  # never a proxy of the environment
        curl.setopt(CurlOpt.CONNECT_ONLY, 1)
        curl.setopt(CurlOpt.SSL_ENABLE_ALPN, 0)  # TURN names no protocol (the Mac capture)
        curl.setopt(CurlOpt.CONNECTTIMEOUT_MS, int(HANDSHAKE_S * 1000))
        curl.perform()  # verifies the chain (curl_cffi's trust, as the proxy's) and `name`
    except BaseException:
        curl.close()
        raise
    return curl


def _pump(curl: Any, plain: socket.socket) -> None:
    """Plaintext between `plain` and the TLS connection of `curl` until either side ends."""
    from curl_cffi import CurlInfo
    from curl_cffi._wrapper import ffi

    send, recv = _raw_io()
    handle = ctypes.c_void_p(int(ffi.cast("uintptr_t", curl._curl)))
    tls = curl.getinfo(CurlInfo.ACTIVESOCKET)
    buf, n = ctypes.create_string_buffer(65536), ctypes.c_size_t()
    pending = b""
    while True:
        # all curl holds: BoringSSL may keep decrypted bytes the socket no longer shows as readable
        while (rc := recv(handle, buf, len(buf), ctypes.byref(n))) == 0 and n.value:
            plain.sendall(buf.raw[: n.value])
        if rc != _AGAIN:
            return  # the server closed (0 bytes) or the connection failed
        while pending and (rc := send(handle, pending, len(pending), ctypes.byref(n))) == 0:
            pending = pending[n.value :]
        if pending and rc != _AGAIN:
            return
        readable, _, _ = select.select([plain, tls] if len(pending) < 1 << 18 else [tls], [tls] if pending else [], [])
        if plain in readable:
            data = plain.recv(65536)
            if not data:
                return
            pending += data


def _settle(done: asyncio.Future[None], error: BaseException | None) -> None:
    if done.done():
        return
    if error is None:
        done.set_result(None)
    else:
        done.set_exception(error)


async def open_tls(
    open_tcp: OpenTcp, host: str, port: int, name: str, impersonate: str
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A TLS connection to `host`:`port` through `open_tcp` in curl-impersonate's model `impersonate` without ALPN,
    SNI and the certificate check for `name` (an IP address: no SNI, the certificate must name the address): its
    plaintext as a stream. A failed handshake (an untrusted or wrong certificate) raises ConnectionError."""
    loop = asyncio.get_running_loop()
    joined = asyncio.Event()

    async def join(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        if joined.is_set() or not peer or not peer_is_this_user(peer[1], lport):
            writer.close()
            return
        joined.set()
        server.close()  # curl's one connection
        try:
            up_r, up_w = await open_tcp(host, port)
        except (DialError, OSError):
            writer.close()
            return
        await relay(reader, writer, up_r, up_w)

    server = await asyncio.start_server(join, "127.0.0.1", 0)
    lport = server.sockets[0].getsockname()[1]
    mine, theirs = socket.socketpair()
    done: asyncio.Future[None] = loop.create_future()

    def run() -> None:
        try:
            curl = _handshake(name, lport, impersonate)
        except BaseException as e:  # noqa: BLE001 - every failure fails the connection closed
            theirs.close()
            with contextlib.suppress(RuntimeError):  # the loop is gone: nobody waits
                loop.call_soon_threadsafe(_settle, done, ConnectionError(f"TLS to {name}: {e}"))
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_settle, done, None)
        try:
            _pump(curl, theirs)
        except OSError:
            pass
        finally:
            curl.close()
            theirs.close()

    threading.Thread(target=run, name="lds-tls-stream", daemon=True).start()
    try:
        await asyncio.wait_for(asyncio.shield(done), HANDSHAKE_S + 5)
    except BaseException:
        mine.close()  # the pump ends when it next reads
        raise
    finally:
        server.close()
    return await asyncio.open_connection(sock=mine)
