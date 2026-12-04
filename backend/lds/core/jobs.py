"""Persistent local job dispatcher: bounded workers, priorities, cancel, restart recovery."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, update

from lds.core.errors import LdsError, NotFound
from lds.core.events import EventBus
from lds.core.logging import get_logger
from lds.models.db import Database
from lds.models.orm import Job

log = get_logger(__name__)


class JobCancelled(Exception):
    pass


class JobContext:
    def __init__(self, dispatcher: JobDispatcher, job: Job) -> None:
        self._d = dispatcher
        self.job_id = job.id
        self.kind = job.kind
        self.params: dict[str, Any] = dict(job.params)
        self.correlation_id = job.correlation_id
        # one progress write at a time: a job's own tasks report at once (open fonts: 232 downloads), and as many
        # concurrent writers ran SQLite past its busy timeout on a loaded host ("database is locked" failed the job)
        self._progress_lock = asyncio.Lock()

    async def progress(self, fraction: float, message: str = "") -> None:
        fraction = max(0.0, min(1.0, fraction))
        async with self._progress_lock, self._d.db.session() as s:
            await s.execute(update(Job).where(Job.id == self.job_id).values(progress=fraction, message=message))
            await s.commit()
            cancel = await s.scalar(select(Job.cancel_requested).where(Job.id == self.job_id))
        self._d.bus.publish("job.progress", id=self.job_id, kind=self.kind, progress=fraction, message=message)
        if cancel:
            raise JobCancelled()


Handler = Callable[[JobContext], Coroutine[Any, Any, dict[str, Any] | None]]


@dataclass
class _Reg:
    handler: Handler
    retry_on_restart: bool


class JobDispatcher:
    def __init__(self, db: Database, bus: EventBus, workers: int = 4) -> None:
        self.db = db
        self.bus = bus
        self.workers = workers
        self._handlers: dict[str, _Reg] = {}
        self._wake = asyncio.Event()
        self._tasks: builtins.list[asyncio.Task[None]] = []
        self._running: dict[str, asyncio.Task[Any]] = {}

    def register(self, kind: str, handler: Handler, *, retry_on_restart: bool = False) -> None:
        self._handlers[kind] = _Reg(handler, retry_on_restart)

    async def submit(
        self,
        kind: str,
        params: dict[str, Any] | None = None,
        *,
        correlation_id: str | None = None,
        priority: int = 0,
        not_before: datetime | None = None,
    ) -> Job:
        if kind not in self._handlers:
            raise LdsError("unknown_job", f"no handler for job kind {kind}")
        job = Job(
            kind=kind,
            params=params or {},
            correlation_id=correlation_id,
            priority=priority,
            not_before=not_before,
            retry_on_restart=self._handlers[kind].retry_on_restart,
        )
        async with self.db.session() as s:
            s.add(job)
            await s.commit()
        self.bus.publish("job.queued", id=job.id, kind=kind)
        self._wake.set()
        return job

    async def get(self, job_id: str) -> Job:
        async with self.db.session() as s:
            job = await s.get(Job, job_id)
        if job is None:
            raise NotFound("job", job_id)
        return job

    async def list(self, limit: int = 100, status: str | None = None) -> builtins.list[Job]:
        async with self.db.session() as s:
            q = select(Job).order_by(Job.created_at.desc()).limit(limit)
            if status:
                q = q.where(Job.status == status)
            return list((await s.scalars(q)).all())

    async def cancel(self, job_id: str) -> Job:
        async with self.db.session() as s:
            job = await s.get(Job, job_id)
            if job is None:
                raise NotFound("job", job_id)
            if job.status == "queued":
                job.status = "cancelled"
                job.finished_at = datetime.now(UTC)
            elif job.status == "running":
                job.cancel_requested = True
            await s.commit()
        task = self._running.get(job_id)
        if task is not None:
            task.cancel()
        self.bus.publish("job.cancel", id=job_id)
        return await self.get(job_id)

    async def wait(self, job_id: str, timeout: float = 600) -> Job:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            job = await self.get(job_id)
            if job.status in {"succeeded", "failed", "cancelled", "interrupted"}:
                return job
            if loop.time() > deadline:
                raise LdsError("timeout", f"job {job_id} still {job.status}", status=504)
            await asyncio.sleep(0.1)

    async def start(self) -> None:
        async with self.db.session() as s:
            for job in (await s.scalars(select(Job).where(Job.status == "running"))).all():
                if job.retry_on_restart:
                    job.status, job.started_at, job.progress = "queued", None, 0.0
                else:
                    job.status, job.finished_at = "interrupted", datetime.now(UTC)
                    job.error = {"code": "interrupted", "message": "server stopped while the job ran"}
            await s.commit()
        self._tasks = [asyncio.create_task(self._worker(i)) for i in range(self.workers)]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in list(self._running.values()):
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        self._tasks = []

    async def _claim(self) -> Job | None:
        now = datetime.now(UTC)
        async with self.db.session() as s:
            q = (
                select(Job)
                .where(Job.status == "queued", or_(Job.not_before.is_(None), Job.not_before <= now))
                .order_by(Job.priority.desc(), Job.created_at)
                .limit(5)
            )
            for job in (await s.scalars(q)).all():
                res = await s.execute(
                    update(Job).where(Job.id == job.id, Job.status == "queued").values(status="running", started_at=now)
                )
                await s.commit()
                if getattr(res, "rowcount", 0) == 1:
                    job.status = "running"
                    return job
        return None

    async def _worker(self, _n: int) -> None:
        while True:
            job = await self._claim()
            if job is None:
                self._wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=1.0)
                continue
            await self._run(job)

    async def _run(self, job: Job) -> None:
        reg = self._handlers.get(job.kind)
        ctx = JobContext(self, job)
        self.bus.publish("job.started", id=job.id, kind=job.kind)
        status, result, error = "succeeded", None, None
        if reg is None:
            status, error = "failed", {"code": "unknown_job", "message": job.kind}
        else:
            task = asyncio.create_task(reg.handler(ctx))
            self._running[job.id] = task
            try:
                result = await task
            except JobCancelled:
                status = "cancelled"
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if me is not None and me.cancelling():  # the worker itself is stopping: leave it "running"
                    raise
                status = "cancelled"
            except LdsError as e:
                status, error = "failed", e.to_dict()
            except Exception as e:  # handler bug: record it, keep the worker alive
                log.exception("job_failed", job=job.id, kind=job.kind)
                status, error = "failed", {"code": "internal", "message": f"{type(e).__name__}: {e}"}
            finally:
                self._running.pop(job.id, None)
        async with self.db.session() as s:
            await s.execute(
                update(Job)
                .where(Job.id == job.id)
                .values(
                    status=status,
                    result=result,
                    error=error,
                    finished_at=datetime.now(UTC),
                    progress=1.0 if status == "succeeded" else Job.progress,
                )
            )
            await s.commit()
        self.bus.publish(f"job.{status}", id=job.id, kind=job.kind, error=error)
