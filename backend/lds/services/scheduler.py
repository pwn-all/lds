"""ResourceScheduler: bounded parallel launches, priorities, free RAM/disk checks, launch timeouts."""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

from lds.core.events import EventBus
from lds.core.logging import get_logger

log = get_logger(__name__)
Launch = Callable[[str], Awaitable[None]]


@dataclass(order=True)
class _Item:
    sort: tuple[int, int]
    profile_id: str = field(compare=False)
    kind: str = field(compare=False)
    ram_mb: int = field(compare=False)
    launch: Launch = field(compare=False)
    future: asyncio.Future[None] = field(compare=False)


class ResourceScheduler:
    def __init__(
        self,
        bus: EventBus,
        data_dir: Path,
        *,
        limits: dict[str, int],
        min_free_ram_mb: int,
        min_free_disk_mb: int,
        launch_timeout_s: float,
    ) -> None:
        self.bus = bus
        self.data_dir = data_dir
        self.limits = dict(limits)  # kind -> max concurrently running
        self.min_free_ram_mb = min_free_ram_mb
        self.min_free_disk_mb = min_free_disk_mb
        self.launch_timeout_s = launch_timeout_s
        self._queue: list[_Item] = []
        self._seq = itertools.count()
        self._held: dict[str, str] = {}  # profile_id -> kind (slot held while running)
        self._pending: dict[str, asyncio.Future[None]] = {}
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.waiting_reason: dict[str, str] = {}
        self._launches: set[asyncio.Task[None]] = set()

    def running(self, kind: str) -> int:
        return sum(1 for k in self._held.values() if k == kind)

    def hold(self, profile_id: str, kind: str) -> None:
        """Account for a runtime adopted after a restart."""
        self._held[profile_id] = kind

    def release(self, profile_id: str) -> None:
        if self._held.pop(profile_id, None) is not None:
            self._wake.set()

    def submit(
        self, profile_id: str, kind: str, priority: int, launch: Launch, ram_mb: int = 0
    ) -> asyncio.Future[None]:
        # Each caller may time out independently. Only cancel(profile_id) cancels a queued launch.
        if (pending := self._pending.get(profile_id)) is not None:
            return asyncio.shield(pending)
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._pending[profile_id] = fut
        heapq.heappush(self._queue, _Item((-priority, next(self._seq)), profile_id, kind, ram_mb, launch, fut))
        self._wake.set()
        return asyncio.shield(fut)

    def cancel(self, profile_id: str) -> bool:
        for item in list(self._queue):
            if item.profile_id == profile_id:
                self._queue.remove(item)
                heapq.heapify(self._queue)
                self._pending.pop(profile_id, None)
                item.future.cancel()
                self.waiting_reason.pop(profile_id, None)
                return True
        return False

    def queued(self) -> list[dict[str, Any]]:
        return [
            {
                "profile_id": i.profile_id,
                "kind": i.kind,
                "priority": -i.sort[0],
                "waiting": self.waiting_reason.get(i.profile_id),
            }
            for i in sorted(self._queue)
        ]

    def _resources_ok(self, item: _Item) -> str | None:
        limit = self.limits.get(item.kind, 1)
        if self.running(item.kind) >= limit:
            return f"{self.running(item.kind)}/{limit} {item.kind} runtimes already running"
        avail = psutil.virtual_memory().available // (1024 * 1024)
        if avail < self.min_free_ram_mb + item.ram_mb:
            return f"only {avail} MiB RAM free (need {self.min_free_ram_mb + item.ram_mb})"
        free = shutil.disk_usage(self.data_dir).free // (1024 * 1024)
        if free < self.min_free_disk_mb:
            return f"only {free} MiB disk free (need {self.min_free_disk_mb})"
        return None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        while True:
            self._wake.clear()
            launched = False
            for item in sorted(self._queue):
                if item.profile_id in self._held:
                    continue
                reason = self._resources_ok(item)
                if reason:
                    if self.waiting_reason.get(item.profile_id) != reason:
                        self.waiting_reason[item.profile_id] = reason
                        self.bus.publish("profile.queued", id=item.profile_id, reason=reason)
                    continue
                self._queue.remove(item)
                heapq.heapify(self._queue)
                self.waiting_reason.pop(item.profile_id, None)
                self._held[item.profile_id] = item.kind
                task = asyncio.create_task(self._run(item))
                self._launches.add(task)
                task.add_done_callback(self._launches.discard)
                launched = True
                break
            if launched:
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), 2.0)  # re-check RAM/disk periodically

    async def _run(self, item: _Item) -> None:
        try:
            await asyncio.wait_for(item.launch(item.profile_id), self.launch_timeout_s)
            if not item.future.done():
                item.future.set_result(None)
        except asyncio.CancelledError:
            self.release(item.profile_id)
            item.future.cancel()
            raise
        except Exception as e:  # noqa: BLE001 - the launch callback records the profile error; we only free the slot
            self.release(item.profile_id)
            if not item.future.done():
                item.future.set_exception(e)
            log.info("launch_failed", profile=item.profile_id, error=str(e))
        finally:
            if self._pending.get(item.profile_id) is item.future:
                self._pending.pop(item.profile_id, None)
