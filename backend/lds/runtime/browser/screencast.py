"""Runtime-host extension: live view (CDP screencast + input) and the automation CDP relay over the pipe."""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from typing import Any

from lds.core.errors import LdsError
from lds.runtime.browser import targets
from lds.runtime.browser.cdp import CdpClosed, CdpError, RelayClient
from lds.runtime.browser.recorder import Recorder

_MOUSE = {"mousePressed", "mouseReleased", "mouseMoved"}
_KEYS = {"keyDown", "keyUp", "rawKeyDown", "char"}
_BUTTONS = {"none", "left", "middle", "right"}


Command = tuple[str, dict[str, Any]]


class Swipe:
    """A touch-screen phone's wheel in the live view: the phone's browser turns the mouse into a finger
    (patch 0042) and a phone has no wheel, so wheel ticks become a finger's swipes, which give the page touch events and
    a touch scroll, never a WheelEvent. Ticks add up until a swipe passes the touch slop; a swipe drags against the
    wheel's direction, at most 300 px, and ends still (no fling), each later than the one before."""

    MIN, MAX, LONG = 40.0, 300.0, 0.12  # px, px, s

    def __init__(self) -> None:
        self.dx = self.dy = self.last = 0.0

    def commands(self, msg: dict[str, Any], now: float | None = None) -> list[Command]:
        self.dx += float(msg.get("deltaX") or 0)
        self.dy += float(msg.get("deltaY") or 0)
        if max(abs(self.dx), abs(self.dy)) < self.MIN:
            return []
        x, y = float(msg.get("x") or 0), float(msg.get("y") or 0)
        ex = max(0.0, x - max(-self.MAX, min(self.MAX, self.dx)))
        ey = max(0.0, y - max(-self.MAX, min(self.MAX, self.dy)))
        self.dx = self.dy = 0.0
        t = max((time.time() if now is None else now) - self.LONG, self.last + 0.001)
        self.last = t + self.LONG
        mid = ((x + ex) / 2, (y + ey) / 2)
        steps = [
            ("mousePressed", (x, y), 0.0),
            ("mouseMoved", mid, 0.04),
            ("mouseMoved", (ex, ey), 0.08),
            ("mouseMoved", (ex, ey), 0.11),
            ("mouseReleased", (ex, ey), self.LONG),
        ]
        out: list[Command] = []
        for kind, (px, py), dt in steps:
            clicks = 0 if kind == "mouseMoved" else 1
            params = {"type": kind, "x": px, "y": py, "button": "left", "clickCount": clicks, "timestamp": t + dt}
            out.append(("Input.dispatchMouseEvent", params))
        return out


def input_command(msg: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Map a UI input message to one CDP Input/Page command; anything else is ignored."""
    kind = msg.get("type")

    def num(k: str, d: float = 0.0) -> float:
        return float(msg.get(k) or d)

    mods = int(msg.get("modifiers", 0)) & 0xF
    if kind == "mouse" and msg.get("event") in _MOUSE:
        button = msg.get("button", "left") if msg.get("button") in _BUTTONS else "left"
        return "Input.dispatchMouseEvent", {
            "type": msg["event"],
            "x": num("x"),
            "y": num("y"),
            "button": button,
            "clickCount": int(msg.get("clickCount", 1)),
            "modifiers": mods,
        }
    if kind == "wheel":
        return "Input.dispatchMouseEvent", {
            "type": "mouseWheel",
            "x": num("x"),
            "y": num("y"),
            "deltaX": num("deltaX"),
            "deltaY": num("deltaY"),
            "modifiers": mods,
        }
    if kind == "key" and msg.get("event") in _KEYS:
        params: dict[str, Any] = {"type": msg["event"], "modifiers": mods}
        for k in ("key", "code", "text"):
            if isinstance(msg.get(k), str) and len(msg[k]) <= 32:
                params[k] = msg[k]
        if "keyCode" in msg:
            params["windowsVirtualKeyCode"] = int(msg["keyCode"])
        return "Input.dispatchKeyEvent", params
    if kind == "touch" and msg.get("event") in {"touchStart", "touchMove", "touchEnd"}:
        points = [] if msg["event"] == "touchEnd" else [{"x": num("x"), "y": num("y")}]
        return "Input.dispatchTouchEvent", {"type": msg["event"], "touchPoints": points, "modifiers": mods}
    if kind == "navigate" and isinstance(msg.get("url"), str) and msg["url"].startswith(("http://", "https://")):
        return "Page.navigate", {"url": msg["url"]}
    if kind == "reload":
        return "Page.reload", {}
    return None


def scale_points(msg: dict[str, Any], sx: float, sy: float) -> dict[str, Any]:
    return {**msg, "x": float(msg["x"]) * sx, "y": float(msg["y"]) * sy}


async def _send(writer: asyncio.StreamWriter, lock: asyncio.Lock, msg: dict[str, Any]) -> None:
    async with lock:
        with contextlib.suppress(ConnectionError, RuntimeError):
            writer.write(json.dumps(msg).encode() + b"\n")
            await writer.drain()


class Viewer:
    """Each viewer writes frames independently so a slow connection cannot stall the others."""

    def __init__(self, writer: asyncio.StreamWriter, lock: asyncio.Lock) -> None:
        self.writer, self.lock = writer, lock
        self.latest: dict[str, Any] | None = None
        self.viewport: tuple[int, int] | None = None
        self.task: asyncio.Task[None] | None = None


class _Cast:
    """One page's screencast for every live view on it (its user's, share links' viewers): Chromium runs one
    screencast per DevTools session. A frame is acked at once and offered to each viewer's slot: a slow viewer gets
    the newest frame when it is ready again, the frames in between are dropped for it only."""

    def __init__(self, cdp: Any, session: str) -> None:
        self.cdp, self.session = cdp, session
        self.subs: dict[int, Viewer] = {}
        self.last: dict[str, Any] | None = None  # the latest frame, for a viewer that joins a still page

    def offer(self, v: Viewer, p: dict[str, Any]) -> None:
        v.latest = p
        if v.task is None or v.task.done():
            v.task = asyncio.create_task(self._pump(v))

    async def _pump(self, v: Viewer) -> None:
        while (p := v.latest) is not None:
            v.latest = None
            meta = p["metadata"]
            viewport = (meta["deviceWidth"], meta["deviceHeight"])
            if v.viewport != viewport:
                v.viewport = viewport
                await _send(v.writer, v.lock, {"type": "viewport", "width": viewport[0], "height": viewport[1]})
            await _send(v.writer, v.lock, {"type": "frame", "data": p["data"], "metadata": meta})

    async def on_frame(self, p: dict[str, Any], sid: str | None) -> None:
        if sid != self.session:
            return
        self.last = p
        with contextlib.suppress(CdpError, CdpClosed):
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}, self.session)
        for v in list(self.subs.values()):
            self.offer(v, p)


class ScreencastExtension:
    def __init__(self) -> None:
        self.host: Any = None
        self.casts: dict[str, _Cast] = {}
        self.cast_lock = asyncio.Lock()

    async def start(self, host: Any) -> None:
        self.host = host
        host.control.streams["screencast"] = self.screencast
        host.control.streams["cdp_relay"] = self.cdp_relay
        host.control.methods["input.anchor"] = self.anchor
        host.control.streams["input"] = self.input_stream

    async def stop(self) -> None:
        return None

    async def screencast(
        self, params: dict[str, Any], reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        host = self.host
        found = host.supervisor.page_session(params.get("target_id")) if host.supervisor else None
        target, session = found if found else (None, None)
        if session is None:
            writer.write(json.dumps({"type": "error", "message": "no page to show"}).encode() + b"\n")
            await writer.drain()
            return
        cdp = host.cdp
        lock = asyncio.Lock()
        swipe = self._swipe()

        async def step(value: dict[str, Any]) -> None:
            await _send(writer, lock, {"type": "step", "step": value})

        recorder = (
            None
            if params.get("read_only")
            else Recorder(
                lambda x, y: targets.pick(cdp, session, x, y),
                lambda: targets.focused_password(cdp, session),
                step,
            )
        )
        viewer = Viewer(writer, lock)
        async with self.cast_lock:
            cast = self.casts.get(session)
            if cast is None:
                cast = _Cast(cdp, session)
                cdp.on("Page.screencastFrame", cast.on_frame)
                try:
                    await cdp.send(
                        "Page.startScreencast",
                        {
                            "format": "jpeg",
                            "quality": max(10, min(90, int(params.get("quality", 60)))),
                            "maxWidth": max(1, min(1920, int(params.get("max_width", 1600)))),
                            "maxHeight": max(1, min(1200, int(params.get("max_height", 1000)))),
                        },
                        session,
                    )
                except (ValueError, TypeError, CdpError, CdpClosed) as e:
                    cdp.off("Page.screencastFrame", cast.on_frame)
                    await _send(writer, lock, {"type": "error", "message": str(e)})
                    return
                except asyncio.CancelledError:
                    cdp.off("Page.screencastFrame", cast.on_frame)
                    raise
                self.casts[session] = cast
            cast.subs[id(viewer)] = viewer

        try:
            await _send(writer, lock, {"type": "started", "target_id": target})
            if cast.last is not None:
                cast.offer(viewer, cast.last)
            while line := await reader.readline():
                if params.get("read_only"):
                    continue
                try:
                    msg = json.loads(line)
                    if not isinstance(msg, dict):
                        continue
                    if recorder is not None:
                        with contextlib.suppress(LdsError, CdpError, KeyError):
                            await recorder.feed(msg)
                        if msg.get("type") == "record":
                            await _send(writer, lock, {"type": "recording", "active": recorder.on})
                    await self._input(session, msg, swipe)
                except (ValueError, TypeError, AttributeError):
                    continue
        except CdpError as e:  # e.g. the tab closed between choosing it and starting the screencast
            with contextlib.suppress(ConnectionError, RuntimeError):
                writer.write(json.dumps({"type": "error", "message": str(e)}).encode() + b"\n")
                await writer.drain()
        except (ConnectionError, CdpClosed):
            pass
        finally:
            async with self.cast_lock:
                cast.subs.pop(id(viewer), None)
                if not cast.subs:
                    cdp.off("Page.screencastFrame", cast.on_frame)
                    del self.casts[session]
                    with contextlib.suppress(CdpError, CdpClosed):
                        await cdp.send("Page.stopScreencast", {}, session)
            if viewer.task is not None:
                viewer.task.cancel()
                await asyncio.gather(viewer.task, return_exceptions=True)

    def _swipe(self) -> Swipe | None:
        env = self.host.spec.environment or {}
        phone = bool(env.get("mobile")) and env.get("touch") is not False
        return Swipe() if phone and "touch_input" in self.host.spec.native_features else None

    async def _input(self, session: str, msg: dict[str, Any], swipe: Swipe | None) -> None:
        commands = swipe.commands(msg) if swipe is not None and msg.get("type") == "wheel" else [input_command(msg)]
        for command in commands:
            if command is not None:
                with contextlib.suppress(CdpError):
                    await self.host.cdp.send(*command, session)

    async def anchor(self, params: dict[str, Any]) -> dict[str, Any] | None:
        found = self.host.supervisor.page_session(params.get("target_id"))
        if found is None:
            raise LdsError("no_page", "no page", status=404)
        return await targets.anchor(self.host.cdp, found[1], float(params["x"]), float(params["y"]))

    async def input_stream(
        self, params: dict[str, Any], reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        found = self.host.supervisor.page_session(params.get("target_id"))
        lock = asyncio.Lock()
        if found is None:
            await _send(writer, lock, {"type": "error", "message": "no page to synchronize"})
            return
        _target, session = found
        swipe = self._swipe()
        cdp = self.host.cdp
        while line := await reader.readline():
            try:
                msg = json.loads(line)
                if not isinstance(msg, dict):
                    continue
                box = msg.get("vp")
                if (
                    "x" in msg
                    and "y" in msg
                    and isinstance(box, list)
                    and len(box) == 2
                    and all(isinstance(v, int | float) and math.isfinite(v) and v > 0 for v in box)
                ):
                    metrics = (await cdp.send("Page.getLayoutMetrics", {}, session))["cssVisualViewport"]
                    msg = scale_points(msg, metrics["clientWidth"] / box[0], metrics["clientHeight"] / box[1])
                if isinstance(info := msg.get("anchor"), dict):
                    point = await targets.resolve(cdp, session, info)
                    if point is not None:
                        msg["x"], msg["y"] = point
                    await _send(writer, lock, {"type": "anchored" if point else "unanchored"})
                await self._input(session, msg, swipe)
            except (ValueError, TypeError, KeyError, IndexError, LdsError, CdpError):
                continue
            except (ConnectionError, CdpClosed):
                return

    async def cdp_relay(
        self, _params: dict[str, Any], reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """One automation client, a CDP message per JSON line each way, multiplexed over the DevTools pipe (only when
        automation is enabled; the server's token relay checks that first)."""
        cdp = self.host.cdp
        if not self.host.spec.cdp_relay or cdp is None:
            return
        client = RelayClient(cdp)
        await client.open()

        async def down() -> None:
            while True:
                writer.write(json.dumps(await client.out.get()).encode() + b"\n")
                await writer.drain()

        async def up() -> None:
            while line := await reader.readline():
                await client.send(json.loads(line))

        tasks = [asyncio.create_task(c) for c in (down(), up(), cdp.closed.wait())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await client.close()
