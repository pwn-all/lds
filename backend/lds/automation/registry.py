"""Who drives a profile: the last agent tool call and the open CDP relay clients.

In memory: `lds serve` is one process, and a restart forgets nothing the audit log does not keep. Every
tool call is audited (automation.tool; typed text only by its length) and announced on the bus (automation.activity),
which the live view shows as "Controlled by agent: <token name>".
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

if TYPE_CHECKING:
    from lds.core.container import Container

LAST: dict[str, dict[str, Any]] = {}  # profile id -> the last tool call
RELAY: dict[str, dict[str, int]] = {}  # profile id -> actor -> open relay connections


def summary(args: BaseModel) -> dict[str, Any]:
    """The arguments as the audit log keeps them: typed text only by its length (it may be a password)."""
    out = args.model_dump(mode="json", exclude_defaults=True)
    if "text" in out:
        out["text_length"] = len(out.pop("text"))
    return out


async def record(
    c: Container, profile_id: str, actor: str, tool: str, args: BaseModel, mode: str, error: str | None = None
) -> None:
    LAST[profile_id] = {"actor": actor, "tool": tool, "at": time.time(), "mode": mode, "error": error}
    details: dict[str, Any] = {"tool": tool, "args": summary(args), "mode": mode}
    if error:
        details["error"] = error
    await c.audit.record(
        "automation.tool",
        actor=actor,
        target_type="profile",
        target_id=profile_id,
        outcome="error" if error else "ok",
        details=details,
    )
    c.bus.publish("automation.activity", profile_id=profile_id, actor=actor, tool=tool, mode=mode, error=error)


def relay(c: Container, profile_id: str, actor: str, delta: int, mode: str) -> None:
    """A CDP relay client of `actor` connected (+1) or left (-1); `mode` is the run's (lds.runtime.browser.agent)."""
    clients = RELAY.setdefault(profile_id, {})
    clients[actor] = max(0, clients.get(actor, 0) + delta)
    if not clients[actor]:
        del clients[actor]
    c.bus.publish(
        "automation.activity",
        profile_id=profile_id,
        actor=actor,
        tool="cdp",
        mode=mode,
        relay_clients=count(profile_id),
    )


def count(profile_id: str) -> int:
    return sum(RELAY.get(profile_id, {}).values())


def state(profile_id: str) -> dict[str, Any]:
    return {
        "last": LAST.get(profile_id),
        "relay_clients": count(profile_id),
        "relay_actors": sorted(RELAY.get(profile_id, {})),
    }
