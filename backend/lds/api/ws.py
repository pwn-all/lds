"""WebSockets: event stream, profile live view, a WebKit session's live view, authenticated CDP relay for automation."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from lds.api.deps import ws_principal
from lds.api.devicelab import lab
from lds.api.devicelab_sessions import LIVE_INPUT
from lds.automation import registry
from lds.core.errors import LdsError
from lds.runtime import control
from lds.services import sync

router = APIRouter()


async def _accept(ws: WebSocket) -> Any:
    c = ws.app.state.container
    if await ws_principal(ws, c) is None:
        return None
    await ws.accept()
    return c


@router.websocket("/ws")
async def events(ws: WebSocket) -> None:
    c = await _accept(ws)
    if c is None:
        return
    q = c.bus.subscribe()
    try:
        while True:
            event = await q.get()
            await ws.send_text(json.dumps(event, default=str))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        c.bus.unsubscribe(q)


@router.websocket("/profiles/{profile_id}/screencast")
async def screencast(ws: WebSocket, profile_id: str) -> None:
    c = await _accept(ws)
    if c is None:
        return
    keys = ("target_id", "quality", "max_width", "max_height")
    params = {k: ws.query_params[k] for k in keys if k in ws.query_params}
    try:
        reader, writer = await control.open_stream(c.browsers.socket_path(profile_id), "screencast", params)
    except LdsError as e:
        await ws.send_text(json.dumps({"type": "error", "message": e.message}))
        await ws.close()
        return

    fan = sync.Fanout(c, profile_id, params.get("target_id"))

    async def down() -> None:
        while line := await reader.readline():
            fan.down(line)
            await ws.send_text(line.decode())

    async def up() -> None:
        while True:  # one JSON line per message: re-encoded, so no raw newline reaches the runtime
            payload = json.dumps(json.loads(await ws.receive_text()))
            writer.write(payload.encode() + b"\n")
            await writer.drain()
            fan.put(payload)

    tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        writer.close()
        await fan.close()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await ws.close()


@router.websocket("/device-lab/sessions/{session_id}/screencast")
async def lab_screencast(ws: WebSocket, session_id: str) -> None:
    """The live view of a running WebKit session: the profile screencast's protocol ("started", "frame"
    with its "format", "url", "exit" down; the live view's input up: mouse, wheel, key, touch, text, navigate,
    reload)."""
    c = await _accept(ws)
    if c is None:
        return
    try:
        live = lab(c).sessions.live(session_id)
    except LdsError as e:
        await ws.send_text(json.dumps({"type": "error", "message": e.message}))
        await ws.close()
        return

    async def down(q: asyncio.Queue[dict[str, Any]]) -> None:
        while True:
            msg = await q.get()
            await ws.send_text(json.dumps(msg))
            if msg.get("type") == "exit":
                return

    async def up() -> None:
        while True:
            msg = json.loads(await ws.receive_text())
            if isinstance(msg, dict) and msg.get("type") in LIVE_INPUT:
                await live.send(msg)

    with contextlib.suppress(WebSocketDisconnect, RuntimeError, ValueError, ConnectionError):
        async with live.frames() as q:
            await ws.send_text(json.dumps({"type": "started", "target_id": session_id, "url": live.url}))
            tasks = [asyncio.create_task(down(q)), asyncio.create_task(up())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    with contextlib.suppress(Exception):
        await ws.close()


@router.websocket("/profiles/{profile_id}/cdp")
async def cdp_relay(ws: WebSocket, profile_id: str) -> None:
    """Playwright `connect_over_cdp(ws://127.0.0.1:<port>/api/v1/profiles/<id>/cdp?token=...)`. The runtime host
    multiplexes the client over its own DevTools pipe: Chromium has no debugging port another local user could reach."""
    c = ws.app.state.container
    # Automation clients are scripts: require an API token, never an ambient browser cookie.
    client = await ws_principal(ws, c, token_only=True)
    if client is None:
        return
    await ws.accept()
    sock_path = c.browsers.socket_path(profile_id)
    try:
        status = await control.call(sock_path, "status")
        if not status.get("cdp_relay"):
            raise LdsError("cdp_disabled", "enable automation (CDP) in the profile and restart it")
        reader, writer = await control.open_stream(sock_path, "cdp_relay")
    except LdsError as e:
        await ws.close(code=4409, reason=e.message[:120])
        return

    async def down() -> None:
        while line := await reader.readline():
            await ws.send_text(line.decode().rstrip("\n"))

    async def up() -> None:
        while True:  # one JSON line per message: re-encoded, so no raw newline reaches the runtime
            writer.write(json.dumps(json.loads(await ws.receive_text())).encode() + b"\n")
            await writer.drain()

    registry.relay(c, profile_id, client.name, 1, "automation")
    tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        registry.relay(c, profile_id, client.name, -1, "automation")
        for t in tasks:
            t.cancel()
        writer.close()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await ws.close()
