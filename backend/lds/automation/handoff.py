"""Handing the page to a person: the agent asks with the tool handoff, the live view shows the message with
Done and Cancel while the person acts in the page, for instance to sign in or review consent.

One pending handoff per profile, in memory (`lds serve` is one process). While it is pending, the tools that
read or change the page, or start or stop the browser, are refused (409 handoff_pending).
Only a person's session closes it (POST /profiles/{id}/handoff), never an API token; both ends are audited
(automation.handoff).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from lds.automation import tools as T
from lds.automation.agent_tools import MAX_WAIT_S, PAGE_TOOLS, run_mode
from lds.core.errors import LdsError

if TYPE_CHECKING:
    from lds.core.container import Container

KEEP_RESULT_S = 600  # an answer the agent has not collected yet comes back on its next handoff call for this long
PAUSED_TOOLS = set(PAGE_TOOLS) | {"start", "stop"}


@dataclass
class Pending:
    profile_id: str
    message: str
    actor: str
    since: float
    deadline: float
    request_id: str = field(default_factory=lambda: uuid4().hex)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    result: Literal["done", "cancelled", "timeout"] | None = None
    by: str | None = None
    ended: float | None = None

    def view(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "request_id": self.request_id,
            "message": self.message,
            "actor": self.actor,
            "since": self.since,
            "deadline": self.deadline,
            "state": self.result or "pending",
            "by": self.by,
        }


PENDING: dict[str, Pending] = {}
_STOPPED_STATES = frozenset({"STOPPING", "STOPPED", "CRASHED", "ERROR"})


def _watch(c: Container) -> None:
    """Cancel any open handoff when its profile stops or crashes, waking waiting agents and unblocking start."""
    entry = c.extras.get("handoff_watcher")
    if entry is not None and not entry[0].done():
        return
    q = c.bus.subscribe()

    async def run() -> None:
        try:
            while True:
                ev = await q.get()
                if ev.get("type") != "profile.status" or ev.get("status") not in _STOPPED_STATES:
                    continue
                pid = str(ev.get("id") or "")
                p = PENDING.get(pid)
                if p is not None and p.result is None:
                    await finish(c, p, "cancelled", "system")
        finally:
            c.bus.unsubscribe(q)

    c.extras["handoff_watcher"] = (asyncio.create_task(run()), q)


async def close(c: Container) -> None:
    entry = c.extras.pop("handoff_watcher", None)
    if entry is not None:
        task, q = entry
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        c.bus.unsubscribe(q)


async def finish(c: Container, p: Pending, result: Literal["done", "cancelled", "timeout"], by: str) -> None:
    p.result, p.by, p.ended = result, by, time.time()
    p.done.set()
    await c.audit.record(
        "automation.handoff",
        actor=by,
        target_type="profile",
        target_id=p.profile_id,
        details={"state": result, "asked_by": p.actor, "seconds": round(p.ended - p.since)},
    )
    c.bus.publish("automation.handoff", **p.view())


async def current(c: Container, profile_id: str) -> Pending | None:
    """The profile's open handoff; one past its deadline ends as timeout here."""
    p = PENDING.get(profile_id)
    if p is not None and p.result is None and time.time() >= p.deadline:
        await finish(c, p, "timeout", "system")
    return p if p is not None and p.result is None else None


def view(profile_id: str) -> dict[str, Any] | None:
    p = PENDING.get(profile_id)
    return p.view() if p is not None and p.result is None and time.time() < p.deadline else None


async def _handoff(c: Container, subject: T.Subject, args: Any, actor: str) -> dict[str, Any]:
    pid = str(subject.id)
    p = await current(c, pid)
    if p is not None and (p.actor, p.message) != (actor, args.message):
        raise LdsError("handoff_pending", "another handoff is pending", status=409)
    if p is None:
        old = PENDING.get(pid)
        # answered while the agent was not waiting; another message is a new request the person sees
        kept = old and old.ended and time.time() - old.ended < KEEP_RESULT_S
        if kept and old and (old.actor, old.message) == (actor, args.message):
            PENDING.pop(pid, None)
            return result(old)
        if await run_mode(c, pid) != "automation":
            raise LdsError("not_running", "start the profile with Automation enabled before a handoff", status=409)
        if await current(c, pid) is not None:
            raise LdsError("handoff_pending", "another handoff is pending", status=409)
        now = time.time()
        p = PENDING[pid] = Pending(pid, args.message, actor, now, now + args.timeout_s)
        _watch(c)
        await c.audit.record(
            "automation.handoff",
            actor=actor,
            target_type="profile",
            target_id=pid,
            details={"state": "pending", "timeout_s": args.timeout_s},
        )
        c.bus.publish("automation.handoff", **p.view())
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(p.done.wait(), max(0.0, min(MAX_WAIT_S, p.deadline - time.time())))
    if p.result is None and time.time() >= p.deadline:
        await finish(c, p, "timeout", "system")
    if p.result is None:
        left = round(p.deadline - time.time())
        return {"status": "waiting", "left_s": left, "hint": "the person has not answered yet: call handoff again"}
    if PENDING.get(pid) is p:
        del PENDING[pid]
    return result(p)


def result(p: Pending) -> dict[str, Any]:
    out: dict[str, Any] = {"status": "done" if p.result == "done" else "cancelled", "by": p.by}
    if p.result == "timeout":
        out["reason"] = "timeout"
    return out


async def answer(
    c: Container, profile_id: str, request_id: str, action: Literal["done", "cancel"], actor: str
) -> dict[str, Any]:
    p = await current(c, profile_id)
    if p is None:
        raise LdsError("no_handoff", "the profile has no open handoff", status=404)
    if p.request_id != request_id:
        raise LdsError("stale_handoff", "the handoff has changed", status=409)
    await finish(c, p, "done" if action == "done" else "cancelled", actor)
    return {"status": p.result}


async def require_available(c: Container, profile_id: str) -> None:
    if await current(c, profile_id) is not None:
        raise LdsError(
            "handoff_pending",
            "a person has the page",
            status=409,
            hint="call handoff again to wait for the person's answer",
        )


async def _gate(c: Container, tool: T.Tool, subject: T.Subject, _args: Any) -> None:
    if tool.name in PAUSED_TOOLS:
        await require_available(c, str(subject.id))


T.register(
    T.Tool(
        "handoff",
        "profile",
        "Ask a person to act in the page in LDS's live view, such as signing in or reviewing a consent screen. "
        f"Wait for done, cancelled, or waiting after {MAX_WAIT_S} s (call "
        "handoff again: the request continues until timeout_s). Page tools and start/stop pause during the handoff.",
        T.ARGS["handoff"],
        _handoff,
    )
)
T.register_gate("profile", _gate)
