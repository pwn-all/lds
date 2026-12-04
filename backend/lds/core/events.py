"""In-process event bus feeding WebSocket subscribers."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any


class EventBus:
    def __init__(self, queue_size: int = 1000) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self._queue_size = queue_size

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(self._queue_size)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs.discard(q)

    def publish(self, type_: str, **data: Any) -> None:
        event = {"type": type_, "ts": datetime.now(UTC).isoformat(), **data}
        for q in list(self._subs):
            if q.full():  # slow consumer: drop its oldest event rather than block producers
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            q.put_nowait(event)
