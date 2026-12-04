"""Synchronized windows: one live view's input mirrored to other running
profiles for cross-device QA. Groups live in server memory: a restart ends them, and so does the leader's stop.

The leader's live-view WebSocket (api/ws.py screencast) hands each message to Fanout.send: input, navigate and reload
go to every follower's runtime "input" stream (runtime/browser/screencast.py), where its own sink plays them (X or
CDP: on a phone follower the mouse is its finger through patch 0042). Moves are proportional to the viewport; a press
or release carries the leader's anchor (input.anchor: the element's CSS path and the point's fraction of its box), so
the follower clicks the same element, or the proportional point when it has none (counted unanchored). Keys pass
unchanged to whatever the anchored click focused. Chromium profiles only."""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any, cast

from lds.core.errors import LdsError
from lds.core.logging import get_logger
from lds.runtime import control

log = get_logger(__name__)
MIRRORED = {"mouse", "wheel", "key", "touch", "navigate", "reload"}  # what a follower gets
ANCHORED = {"mousePressed", "mouseReleased", "touchStart", "touchEnd"}  # these carry the leader's anchor
MAX_FOLLOWERS = 8
NO_WEBKIT = (
    "not a Chromium profile: a WebKit session (Device Lab) or an Android VM has no live-view input stream to follow"
)


def mirrored(msg: Any) -> bool:
    """A leader's message a follower plays: input, navigate and reload; never record, pick or anything else."""
    return isinstance(msg, dict) and msg.get("type") in MIRRORED


def anchored(msg: dict[str, Any]) -> bool:
    return msg.get("type") in {"mouse", "touch"} and msg.get("event") in ANCHORED


def refusal(g: Group, fid: str, runtime: str, status: str, in_group: str | None) -> str | None:
    """Why a profile cannot follow group g's leader, or None."""
    if fid == g.leader:
        return "the leader itself"
    if runtime not in {"chromium", "chromium_mobile"}:
        return NO_WEBKIT
    if status != "RUNNING":
        return f"not running ({status})"
    if in_group is not None:
        return "already in another group"
    if len(g.followers) >= MAX_FOLLOWERS:
        return f"at most {MAX_FOLLOWERS} followers"
    return None


@dataclass
class Follower:
    id: str
    name: str
    state: str = "following"  # or "left"
    anchored: int = 0
    unanchored: int = 0
    last_error: str | None = None


@dataclass
class Group:
    leader: str
    target_id: str | None = None
    followers: dict[str, Follower] = field(default_factory=dict)
    refused: list[dict[str, str]] = field(default_factory=list)

    def snapshot(self) -> dict[str, Any]:
        return {
            "leader": self.leader,
            "target_id": self.target_id,
            "followers": [asdict(f) for f in self.followers.values()],
            "refused": self.refused,
        }


class Sync:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.groups: dict[str, Group] = {}
        self.watcher: asyncio.Task[None] | None = None
        self.events: asyncio.Queue[dict[str, Any]] | None = None
        self.configuring = asyncio.Lock()

    def leader_of(self, profile_id: str) -> str | None:
        """The group a profile is in: its leader's id (itself when it leads)."""
        for g in self.groups.values():
            if profile_id == g.leader or profile_id in g.followers:
                return g.leader
        return None

    async def set(self, leader: str, followers: list[str], target_id: str | None = None) -> dict[str, Any]:
        async with self.configuring:
            lead = await self.c.profiles.get(leader)
            if lead.status != "RUNNING" or lead.runtime not in {"chromium", "chromium_mobile"}:
                raise LdsError("not_running", "the leader must be a running Chromium profile", status=409)
            if self.leader_of(leader) not in (None, leader):
                raise LdsError("sync_follower", "this profile follows another profile's window", status=409)
            g = Group(leader, target_id)
            for fid in dict.fromkeys(followers):
                try:
                    p = await self.c.profiles.get(fid)
                except LdsError:
                    g.refused.append({"id": fid, "reason": "no such profile"})
                    continue
                if reason := refusal(
                    g, fid, p.runtime, p.status, self.leader_of(fid) if self.leader_of(fid) != leader else None
                ):
                    g.refused.append({"id": fid, "reason": reason})
                else:
                    g.followers[fid] = Follower(fid, p.name)
            self.groups.pop(leader, None)
            if g.followers:
                self.groups[leader] = g
                self._watch()
            return g.snapshot()

    def end(self, leader: str) -> None:
        self.groups.pop(leader, None)

    def status(self, leader: str) -> dict[str, Any]:
        g = self.groups.get(leader)
        return g.snapshot() if g else {"leader": None, "target_id": None, "followers": [], "refused": []}

    def _watch(self) -> None:
        """A stopped leader ends its group; a stopped follower leaves it, with the reason."""
        if self.watcher is not None and not self.watcher.done():
            return

        q = self.events = self.c.bus.subscribe()

        async def run() -> None:
            try:
                while True:
                    ev = await q.get()
                    if ev.get("type") != "profile.status" or ev.get("status") == "RUNNING":
                        continue
                    pid = str(ev.get("id"))
                    self.groups.pop(pid, None)
                    for g in self.groups.values():
                        if (f := g.followers.get(pid)) and f.state == "following":
                            f.state, f.last_error = "left", f"the profile stopped ({ev.get('status')})"
            finally:
                self.c.bus.unsubscribe(q)

        self.watcher = asyncio.create_task(run())


async def close(c: Any) -> None:
    if (service := c.extras.pop("window_sync", None)) is not None:
        service.groups.clear()
        if service.watcher is not None:
            service.watcher.cancel()
            await asyncio.gather(service.watcher, return_exceptions=True)
        if service.events is not None:
            c.bus.unsubscribe(service.events)


def of(c: Any) -> Sync:
    if (service := c.extras.get("window_sync")) is None:
        service = c.extras["window_sync"] = Sync(c)
    return cast(Sync, service)


class Fanout:
    """A leader's live view to its followers: the leader's messages, its viewport and anchors, to each follower's
    runtime input stream (opened on the first message, closed when the follower leaves the group). put() queues a
    message for the fan-out's own task, in order: anchors and slow followers never hold the leader's next message."""

    def __init__(self, c: Any, leader: str, target_id: str | None) -> None:
        self.sync, self.leader, self.target_id = of(c), leader, target_id
        self.sock = c.browsers.socket_path(leader)
        self.vp: list[float] | None = None
        self.streams: dict[str, tuple[asyncio.StreamWriter, asyncio.Task[None]]] = {}
        self.queue: asyncio.Queue[tuple[Group, str]] = asyncio.Queue(maxsize=128)
        self.task: asyncio.Task[None] | None = None

    def put(self, text: str) -> None:
        group = self.sync.groups.get(self.leader)
        if group is None or group.target_id not in (None, self.target_id):
            return
        try:
            self.queue.put_nowait((group, text))
        except asyncio.QueueFull:
            self.sync.end(self.leader)  # dropping individual press/release events could trigger an unintended action
            return
        if self.task is None:
            self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            group, text = await self.queue.get()
            try:
                if self.sync.groups.get(self.leader) is group:
                    await self.send(text)
            except Exception as e:  # noqa: BLE001  # one message's failure never ends the group's fan-out
                log.info("sync_fanout_failed", error=str(e))

    def down(self, line: bytes) -> None:
        """A line the leader's runtime sends its live view: the viewport's size for proportional mapping."""
        if line.startswith(b'{"type": "started"'):
            self.target_id = json.loads(line).get("target_id")
        elif line.startswith(b'{"type": "viewport"'):
            with contextlib.suppress(ValueError, KeyError, TypeError):
                v = json.loads(line)
                self.vp = [float(v["width"]), float(v["height"])]

    async def send(self, text: str) -> None:
        g = self.sync.groups.get(self.leader)
        if g is None:
            await self._drop_all()
            return
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not mirrored(msg):
            return
        if self.vp:
            msg["vp"] = self.vp
        if anchored(msg):
            with contextlib.suppress(LdsError, TypeError, ValueError):
                params = {"x": float(msg.get("x", 0)), "y": float(msg.get("y", 0)), "target_id": self.target_id}
                if a := await control.call(self.sock, "input.anchor", params, timeout=5):
                    msg["anchor"] = a
        line = json.dumps(msg).encode() + b"\n"
        for fid in [f for f in self.streams if f not in g.followers or g.followers[f].state != "following"]:
            await self._drop(fid)
        for f in g.followers.values():
            if self.sync.groups.get(self.leader) is not g:
                await self._drop_all()
                return
            if f.state != "following":
                continue
            try:
                writer = await self._stream(f)
                if self.sync.groups.get(self.leader) is not g or f.state != "following":
                    await self._drop(f.id)
                    continue
                writer.write(line)
                await asyncio.wait_for(writer.drain(), 2)
            except (LdsError, ConnectionError, RuntimeError, TimeoutError) as e:
                f.state, f.last_error = "left", str(e)
                await self._drop(f.id)

    async def _stream(self, f: Follower) -> asyncio.StreamWriter:
        if f.id in self.streams:
            return self.streams[f.id][0]
        reader, writer = await control.open_stream(self.sync.c.browsers.socket_path(f.id), "input", {}, timeout=2)

        async def answers() -> None:
            with contextlib.suppress(ConnectionError, ValueError):
                while line := await reader.readline():
                    kind = json.loads(line).get("type")
                    if kind == "anchored":
                        f.anchored += 1
                    elif kind == "unanchored":
                        f.unanchored += 1
                    elif kind == "error":
                        f.state, f.last_error = "left", json.loads(line).get("message")

        self.streams[f.id] = (writer, asyncio.create_task(answers()))
        return writer

    async def _drop(self, fid: str) -> None:
        if (s := self.streams.pop(fid, None)) is not None:
            s[0].close()
            s[1].cancel()
            await asyncio.gather(s[1], return_exceptions=True)

    async def _drop_all(self) -> None:
        for fid in list(self.streams):
            await self._drop(fid)

    async def close(self) -> None:
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        await self._drop_all()
