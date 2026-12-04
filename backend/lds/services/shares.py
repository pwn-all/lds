"""Expiring, revocable links to one tab of a running profile."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, cast

from lds.core.errors import LdsError

TTL_MINUTES = (1, 1440, 30)  # min, max, default
MAX_VIEWERS = (1, 10, 3)


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


@dataclass
class Share:
    id: str
    profile_id: str
    digest: bytes
    target_id: str
    created_at: float
    expires_at: float
    max_viewers: int
    viewers: dict[int, asyncio.Event] = field(default_factory=dict)  # each open socket's "close now"
    timer: asyncio.TimerHandle | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "profile_id": self.profile_id,
            "target_id": self.target_id,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "max_viewers": self.max_viewers,
            "viewers": len(self.viewers),
        }


class Shares:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.links: dict[str, Share] = {}
        self.watcher: asyncio.Task[None] | None = None
        self.events: asyncio.Queue[dict[str, Any]] | None = None
        self.pending: set[asyncio.Task[bool]] = set()

    async def create(
        self, profile_id: str, target_id: str, ttl_minutes: int, max_viewers: int, actor: str
    ) -> tuple[Share, str]:
        if not TTL_MINUTES[0] <= ttl_minutes <= TTL_MINUTES[1] or not MAX_VIEWERS[0] <= max_viewers <= MAX_VIEWERS[1]:
            raise LdsError("bad_share", "ttl_minutes 1..1440, max_viewers 1..10")
        token = secrets.token_urlsafe(32)
        now = time.time()
        s = Share(secrets.token_hex(8), profile_id, digest(token), target_id, now, now + ttl_minutes * 60, max_viewers)
        s.timer = asyncio.get_running_loop().call_later(ttl_minutes * 60, self._expire, s.id)
        self.links[s.id] = s
        self._watch()
        await self.c.audit.record("share.created", actor=actor, target_type="profile", target_id=profile_id,
                                  details={"share": s.id, "target_id": target_id, "ttl_minutes": ttl_minutes,
                                           "max_viewers": max_viewers})  # fmt: skip
        return s, token

    def find(self, token: str) -> Share | None:
        """The live link of a token: every link compared in constant time, an expired one is none."""
        d, hit = digest(token), None
        for s in self.links.values():
            if hmac.compare_digest(s.digest, d):
                hit = s
        return hit if hit is not None and hit.expires_at > time.time() else None

    def of_profile(self, profile_id: str) -> list[dict[str, Any]]:
        return [s.public() for s in self.links.values() if s.profile_id == profile_id]

    def admit(self, s: Share) -> asyncio.Event | None:
        """A viewer's "close now" event, or None over the cap."""
        if s.id not in self.links or s.expires_at <= time.time() or len(s.viewers) >= s.max_viewers:
            return None
        ev = asyncio.Event()
        s.viewers[id(ev)] = ev
        return ev

    def leave(self, s: Share, ev: asyncio.Event) -> None:
        s.viewers.pop(id(ev), None)

    async def close(self) -> None:
        if self.watcher is not None:
            self.watcher.cancel()
            await asyncio.gather(self.watcher, return_exceptions=True)
        if self.events is not None:
            self.c.bus.unsubscribe(self.events)
        if self.pending:
            await asyncio.gather(*self.pending, return_exceptions=True)
        for share_id in list(self.links):
            await self.revoke(share_id, "system", why="the server stopped")

    async def revoke(self, share_id: str, actor: str, action: str = "share.revoked", why: str = "revoked") -> bool:
        s = self.links.pop(share_id, None)
        if s is None:
            return False
        if s.timer is not None:
            s.timer.cancel()
        for ev in s.viewers.values():
            ev.set()
        await self.c.audit.record(action, actor=actor, target_type="profile", target_id=s.profile_id,
                                  details={"share": s.id, "reason": why, "viewers": len(s.viewers)})  # fmt: skip
        return True

    def _expire(self, share_id: str) -> None:
        t = asyncio.create_task(self.revoke(share_id, "system", "share.expired", "expired"))
        self.pending.add(t)  # held until done: the loop keeps only weak references to tasks
        t.add_done_callback(self.pending.discard)

    def _watch(self) -> None:
        """A profile's stop revokes its links (and so closes their sockets)."""
        if self.watcher is not None and not self.watcher.done():
            return

        q = self.events = self.c.bus.subscribe()

        async def run() -> None:
            try:
                while True:
                    ev = await q.get()
                    if ev.get("type") != "profile.status" or ev.get("status") == "RUNNING":
                        continue
                    for s in [s for s in self.links.values() if s.profile_id == ev.get("id")]:
                        await self.revoke(s.id, "system", why=f"the profile stopped ({ev.get('status')})")
            finally:
                self.c.bus.unsubscribe(q)

        self.watcher = asyncio.create_task(run())


async def close(c: Any) -> None:
    if (links := c.extras.pop("shares", None)) is not None:
        await links.close()


def of(c: Any) -> Shares:
    if (links := c.extras.get("shares")) is None:
        links = c.extras["shares"] = Shares(c)
    return cast(Shares, links)
