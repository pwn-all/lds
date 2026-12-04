"""JSON-lines control protocol between `lds serve` and `lds-runtime` over a unix socket. Windows: Python has no unix
sockets there, so a loopback TCP port, written into the socket's path (the private run directory), and both ends check
that the other is a process of this user (lds.network.gateway.peer_is_this_user), never another local user's."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError
from lds.network.gateway import peer_is_this_user

Method = Callable[[dict[str, Any]], Awaitable[Any]]
StreamMethod = Callable[[dict[str, Any], asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
MAX_LINE = 64 * 1024 * 1024
WINDOWS = sys.platform == "win32"


class ControlServer:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.methods: dict[str, Method] = {}
        self.streams: dict[str, StreamMethod] = {}
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self.path.unlink(missing_ok=True)
        if WINDOWS:
            self._server = await asyncio.start_server(self._guarded, "127.0.0.1", 0, limit=MAX_LINE)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(str(self._server.sockets[0].getsockname()[1]), encoding="ascii")
            tmp.replace(self.path)
            return
        old = os.umask(0o177)
        try:
            self._server = await asyncio.start_unix_server(self._handle, path=str(self.path), limit=MAX_LINE)
        finally:
            os.umask(old)
        self.path.chmod(0o600)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        self.path.unlink(missing_ok=True)

    async def _guarded(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not await _this_user(writer):
            writer.close()
            return
        await self._handle(reader, writer)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                req = json.loads(line)
                rid, method, params = req.get("id"), req.get("method", ""), req.get("params") or {}
                if method in self.streams:
                    writer.write(json.dumps({"id": rid, "result": "stream"}).encode() + b"\n")
                    await writer.drain()
                    await self.streams[method](params, reader, writer)
                    return
                fn = self.methods.get(method)
                try:
                    if fn is None:
                        raise LdsError("unknown_method", method)
                    resp = {"id": rid, "result": await fn(params)}
                except LdsError as e:
                    resp = {"id": rid, "error": {**e.to_dict(), "status": e.status}}
                except Exception as e:  # noqa: BLE001 - report to the caller instead of killing the runtime
                    resp = {"id": rid, "error": {"code": "internal", "message": f"{type(e).__name__}: {e}"}}
                writer.write(json.dumps(resp, default=str).encode() + b"\n")
                await writer.drain()
        except (ConnectionError, json.JSONDecodeError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()


async def _this_user(writer: asyncio.StreamWriter) -> bool:
    """Windows: whether the other end of this loopback connection is a process of this user."""
    peer, own = writer.get_extra_info("peername")[1], writer.get_extra_info("sockname")[1]
    return await asyncio.to_thread(peer_is_this_user, peer, own)


async def _connect(path: Path | str, timeout: float) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    path = Path(path)  # a str too, as a Unix socket takes it: Windows reads the port from the file
    try:
        if not WINDOWS:
            return await asyncio.wait_for(asyncio.open_unix_connection(str(path), limit=MAX_LINE), timeout)
        port = int(path.read_text(encoding="ascii"))
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port, limit=MAX_LINE), timeout)
    except (OSError, ValueError, TimeoutError) as e:
        raise LdsError("runtime_unreachable", f"runtime socket {path.name}: {e}", status=503) from e
    if not await _this_user(writer):  # the runtime is gone and another user's process took its port
        writer.close()
        raise LdsError("runtime_unreachable", f"runtime socket {path.name}: the port is not this user's", status=503)
    return reader, writer


async def call(path: Path | str, method: str, params: dict[str, Any] | None = None, timeout: float = 10) -> Any:
    reader, writer = await _connect(path, timeout)
    try:
        writer.write(json.dumps({"id": 1, "method": method, "params": params or {}}).encode() + b"\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout)
    except (OSError, TimeoutError) as e:
        raise LdsError("runtime_unreachable", f"runtime did not answer {method}: {e}", status=503) from e
    finally:
        writer.close()
    if not line:
        raise LdsError("runtime_unreachable", f"runtime closed the socket during {method}", status=503)
    resp = json.loads(line)
    if "error" in resp:
        err = resp["error"]
        # a 4xx of the runtime (409 automation_disabled, obscured, handoff_pending) is the caller's; the rest is ours
        status = err["status"] if 400 <= err.get("status", 0) < 500 else 502
        raise LdsError(err.get("code", "runtime_error"), err.get("message", ""), status=status, hint=err.get("hint"))
    return resp["result"]


async def open_stream(
    path: Path, method: str, params: dict[str, Any] | None = None, timeout: float = 10
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await _connect(path, timeout)
    writer.write(json.dumps({"id": 1, "method": method, "params": params or {}}).encode() + b"\n")
    await writer.drain()
    resp = json.loads(await asyncio.wait_for(reader.readline(), timeout) or b"{}")
    if resp.get("result") != "stream":
        writer.close()
        err = resp.get("error") or {}
        raise LdsError(err.get("code", "runtime_error"), err.get("message", "stream refused"), status=502)
    return reader, writer
