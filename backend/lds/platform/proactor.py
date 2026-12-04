"""Windows' asyncio loop (the proactor): a connection whose peer reset it before the loop saw the reset (its reading
paused, as uvicorn's HTTP pauses it) is closed with a socket shutdown() that raises ConnectionResetError (WinError
10054). CPython 3.12 to 3.14 then skip the rest of _ProactorBasePipeTransport._call_connection_lost: the socket stays
open and its server never detaches it, so Server.wait_closed() waits forever (uvicorn's shutdown, the gateway's stop:
a test server's teardown hung for 6 hours). install() puts CPython's own steps in its place with
that one error ignored; lds/__init__.py runs it in every LDS process on Windows."""

from __future__ import annotations

import contextlib
import socket
import sys
from typing import Any


def call_connection_lost(self: Any, exc: BaseException | None) -> None:
    """CPython's _ProactorBasePipeTransport._call_connection_lost; a reset socket's shutdown() may fail."""
    # shortcut: a copy of CPython 3.12-3.14's method, drop it once CPython ignores the error itself
    if self._called_connection_lost:
        return
    try:
        self._protocol.connection_lost(exc)
    finally:
        if hasattr(self._sock, "shutdown") and self._sock.fileno() != -1:
            with contextlib.suppress(OSError):  # the peer reset the connection: closed already
                self._sock.shutdown(socket.SHUT_RDWR)
        self._sock.close()
        self._sock = None
        server = self._server
        if server is not None:
            if sys.version_info >= (3, 13):  # 3.13 tracks its clients (Server.close_clients)
                server._detach(self)
            else:
                server._detach()
            self._server = None
        self._called_connection_lost = True


def install() -> None:
    from asyncio import proactor_events

    proactor_events._ProactorBasePipeTransport._call_connection_lost = call_connection_lost  # type: ignore[attr-defined]
