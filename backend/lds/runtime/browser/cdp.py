"""Minimal Chrome DevTools Protocol client over `--remote-debugging-pipe` (NUL-delimited JSON)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

from lds.core.logging import get_logger

log = get_logger(__name__)
EventHandler = Callable[[dict[str, Any], str | None], Awaitable[None] | None]


class CdpError(Exception):
    def __init__(self, method: str, error: dict[str, Any]) -> None:
        super().__init__(f"{method}: {error.get('message', error)}")
        self.method = method
        self.error = error


class CdpClosed(Exception):
    pass


class CdpConnection:
    def __init__(self, reader: asyncio.StreamReader, write: Callable[[bytes], Awaitable[None]]) -> None:
        self._reader = reader
        self._write = write
        self._next_id = 0
        self._pending: dict[int, tuple[str, asyncio.Future[dict[str, Any]]]] = {}
        self._handlers: dict[str, list[EventHandler]] = {}
        self._any_handlers: list[EventHandler] = []
        self.routers: list[Callable[[dict[str, Any]], bool]] = []  # take a message for a relay client (True)
        self.closed = asyncio.Event()
        self._task = asyncio.create_task(self._read_loop())
        self._bg: set[asyncio.Task[Any]] = set()

    @classmethod
    async def from_fds(cls, read_fd: int, write_fd: int) -> CdpConnection:
        return await cls.from_pipes(os.fdopen(read_fd, "rb", 0), os.fdopen(write_fd, "wb", 0))

    @classmethod
    async def from_pipes(cls, read_pipe: Any, write_pipe: Any) -> CdpConnection:
        """Over two pipe objects the loop takes (files on POSIX, overlapped PipeHandles on Windows)."""
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=512 * 1024 * 1024)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), read_pipe)
        transport, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, write_pipe)
        writer = asyncio.StreamWriter(transport, protocol, None, loop)

        async def write(data: bytes) -> None:
            writer.write(data)
            await writer.drain()

        return cls(reader, write)

    def on(self, method: str, handler: EventHandler) -> None:
        self._handlers.setdefault(method, []).append(handler)

    def off(self, method: str, handler: EventHandler) -> None:
        handlers = self._handlers.get(method, [])
        if handler in handlers:
            handlers.remove(handler)

    def on_any(self, handler: EventHandler) -> None:
        self._any_handlers.append(handler)

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None, timeout: float = 30
    ) -> dict[str, Any]:
        if self.closed.is_set():
            raise CdpClosed(method)
        msg_id = self.next_id()
        msg: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = (method, fut)
        try:
            await self._write(json.dumps(msg).encode() + b"\0")
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(msg_id, None)

    def next_id(self) -> int:
        """A message id no other sender on this pipe uses (LDS's own calls and every relay client share them)."""
        self._next_id += 1
        return self._next_id

    async def send_raw(self, msg: dict[str, Any]) -> None:
        """Forward a client message as is (used by the CDP relay, which owns its own ids)."""
        await self._write(json.dumps(msg).encode() + b"\0")

    def _dispatch(self, handler: EventHandler, params: dict[str, Any], session: str | None) -> None:
        res = handler(params, session)
        if asyncio.iscoroutine(res):
            t = asyncio.create_task(res)
            self._bg.add(t)
            t.add_done_callback(self._bg.discard)

    async def _read_loop(self) -> None:
        try:
            while True:
                raw = await self._reader.readuntil(b"\0")
                msg = json.loads(raw[:-1])
                if "id" in msg and msg["id"] in self._pending:
                    method, fut = self._pending[msg["id"]]
                    if not fut.done():
                        if "error" in msg:
                            fut.set_exception(CdpError(method, msg["error"]))
                        else:
                            fut.set_result(msg.get("result", {}))
                    continue
                if any(route(msg) for route in self.routers):
                    continue
                method = msg.get("method")
                if method:
                    session = msg.get("sessionId")
                    for h in self._handlers.get(method, []):
                        self._dispatch(h, msg.get("params", {}), session)
                for h in self._any_handlers:
                    self._dispatch(h, msg, msg.get("sessionId"))
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.LimitOverrunError):
            pass
        except json.JSONDecodeError:
            log.error("cdp_bad_message")
        finally:
            self.closed.set()
            for _method, fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(CdpClosed(_method))

    async def close(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task


class RelayClient:
    """One automation client (Playwright connect_over_cdp) on the runtime's own DevTools pipe, so Chromium opens no
    debugging port. The client gets a browser session of its own (Target.attachToBrowserTarget): its
    sessionless messages go there, and its auto-attach, discovery and events stay apart from LDS's supervisor."""

    def __init__(self, cdp: CdpConnection) -> None:
        self.cdp = cdp
        self.out: asyncio.Queue[dict[str, Any]] = asyncio.Queue()  # what the client receives, in pipe order
        self.root = ""
        self.sessions: set[str] = set()  # the root and every session attached under it
        self.ids: dict[int, Any] = {}  # pipe id -> the client's own id

    async def open(self) -> None:
        self.root = str((await self.cdp.send("Target.attachToBrowserTarget"))["sessionId"])
        self.sessions.add(self.root)
        self.cdp.routers.append(self.route)

    async def close(self) -> None:
        # detached first: events of its sessions until then (a popup attaching) must not reach LDS's supervisor
        with contextlib.suppress(CdpError, CdpClosed, TimeoutError):  # ends the client's sessions with it
            await self.cdp.send("Target.detachFromTarget", {"sessionId": self.root}, timeout=5)
        if self.route in self.cdp.routers:
            self.cdp.routers.remove(self.route)

    async def send(self, msg: dict[str, Any]) -> None:
        sid = msg.get("sessionId") or self.root
        if sid not in self.sessions:  # LDS's own sessions are not the client's to drive; Chromium's answer
            error = {"code": -32001, "message": "Session with given id not found."}
            self.out.put_nowait({"id": msg.get("id"), "error": error})
            return
        pipe_id = self.cdp.next_id()
        self.ids[pipe_id] = msg.get("id")
        await self.cdp.send_raw({**msg, "id": pipe_id, "sessionId": sid})

    def route(self, msg: dict[str, Any]) -> bool:
        """Take the answers to the client's calls and the events of its sessions; leave everything else."""
        if "id" in msg:
            if msg["id"] not in self.ids:
                return False
            msg = {**msg, "id": self.ids.pop(msg["id"])}
            if isinstance(sid := (msg.get("result") or {}).get("sessionId"), str):  # Target.attachToTarget
                self.sessions.add(sid)
        elif msg.get("sessionId") not in self.sessions:
            return False
        elif msg.get("method") == "Target.attachedToTarget":
            self.sessions.add(msg["params"]["sessionId"])
        elif msg.get("method") == "Target.detachedFromTarget":
            self.sessions.discard(msg["params"].get("sessionId"))
        if msg.get("sessionId") == self.root:  # the client's browser session is its sessionless connection
            msg = {k: v for k, v in msg.items() if k != "sessionId"}
        self.out.put_nowait(msg)
        return True
