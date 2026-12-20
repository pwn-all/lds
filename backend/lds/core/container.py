"""Application container: constructs managers and wires their dependencies."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import time
from collections import deque
from typing import Any

import psutil

from lds.automation import flows, handoff
from lds.core.config import Settings
from lds.core.events import EventBus
from lds.core.jobs import JobDispatcher
from lds.core.logging import get_logger
from lds.core.paths import ensure_private_dir, lock_data_dir
from lds.models.db import Database, migrate
from lds.network.manager import NetworkManager
from lds.runtime.browser.manager import BrowserRuntimeManager
from lds.security.auth import AuthManager
from lds.security.secrets import SecretManager
from lds.services.audit import AuditManager
from lds.services.profiles import ProfileManager
from lds.services.scheduler import ResourceScheduler
from lds.services.templates import TemplateService

log = get_logger(__name__)


class Container:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        ensure_private_dir(settings.data_dir)
        ensure_private_dir(settings.profiles_dir)
        self.db = Database(settings.db_path)
        self.bus = EventBus()
        self.pending_links: dict[str, tuple[str, float]] = {}
        self.audit = AuditManager(self.db, self.bus)
        self.secrets = SecretManager(self.db, settings.data_dir, settings.secrets_backend)
        self.auth = AuthManager(self.db, settings.data_dir, settings.session_ttl_hours)
        self.jobs = JobDispatcher(self.db, self.bus, settings.job_workers)
        self.active_flow_profiles: set[str] = set()
        self.jobs.register(flows.KIND, lambda ctx: flows.run_job(self, ctx))  # flows
        self.templates = TemplateService(self.db)
        self.profiles = ProfileManager(self.db, self.bus, self.audit, settings.profiles_dir, self.templates)
        self.networks = NetworkManager(self.db, self.bus, self.audit, self.secrets)
        self.scheduler = ResourceScheduler(
            self.bus,
            settings.data_dir,
            limits={"browser": settings.max_parallel_browsers, "android": settings.max_parallel_android},
            min_free_ram_mb=settings.min_free_ram_mb,
            min_free_disk_mb=settings.min_free_disk_mb,
            launch_timeout_s=settings.start_timeout_s,
        )
        self.browsers = BrowserRuntimeManager(
            settings, self.db, self.bus, self.audit, self.profiles, self.networks, self.scheduler
        )
        self.profiles.context_builder = self.browsers.context_for
        self.profiles.on_status = lambda pid, status: handoff.status_changed(self, pid, status)
        self.extras: dict[str, Any] = {}  # optional subsystems (android, cameras, isolation, ...)
        self.setup_token: str | None = None
        self.stats: deque[dict[str, Any]] = deque(maxlen=720)  # 1 h at 5 s
        self._lock_fd: int | None = None
        self._tasks: list[asyncio.Task[None]] = []

    def _acquire_data_lock(self) -> None:
        self._lock_fd = lock_data_dir(self.settings.data_dir)

    async def start(self) -> None:
        self._acquire_data_lock()
        await asyncio.to_thread(migrate, self.settings.db_path)
        await self.templates.load_builtin()
        await self.browsers.refresh_builds()
        await asyncio.to_thread(self.secrets.open)
        await self.secrets.preload_redaction()
        await self.auth.ensure_cli_token()
        self.setup_token = await self.auth.ensure_setup_token()
        from lds.services.wiring import attach_optional_subsystems

        await attach_optional_subsystems(self)
        await self.jobs.start()
        await self.scheduler.start()
        adopted = await self.browsers.adopt_all()
        log.info("runtimes_adopted", **adopted)
        for name, sub in self.extras.items():
            if hasattr(sub, "start_service"):
                try:
                    await sub.start_service()
                except Exception:  # an optional subsystem must not keep the server from starting
                    log.exception("subsystem_start_failed", subsystem=name)
        self._tasks.append(asyncio.create_task(self._sample_stats()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for name, sub in self.extras.items():
            if hasattr(sub, "stop_service"):
                with contextlib.suppress(Exception):
                    await sub.stop_service()
                log.info("subsystem_stopped", subsystem=name)
        from lds.services import shares, sync

        await shares.close(self)
        await sync.close(self)
        await self.browsers.shutdown()
        await self.scheduler.stop()
        await self.jobs.stop()
        await self.db.close()
        if self._lock_fd is not None:
            os.close(self._lock_fd)

    async def _sample_stats(self) -> None:
        psutil.cpu_percent(None)
        while True:
            await asyncio.sleep(5)
            vm = psutil.virtual_memory()
            du = shutil.disk_usage(self.settings.data_dir)
            sample = {
                "ts": time.time(),
                "cpu": psutil.cpu_percent(None),
                "ram_used": vm.used,
                "ram_total": vm.total,
                "disk_free": du.free,
                "disk_total": du.total,
            }
            self.stats.append(sample)
            self.bus.publish("system.stats", **sample)
