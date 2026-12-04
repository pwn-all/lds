"""AuditManager: append-only record of state-changing actions."""

from __future__ import annotations

import builtins
from typing import Any

from sqlalchemy import select

from lds.core.events import EventBus
from lds.core.logging import redactor
from lds.models.db import Database
from lds.models.orm import AuditEvent


class AuditManager:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self.db = db
        self.bus = bus

    async def record(
        self,
        action: str,
        *,
        actor: str = "system",
        target_type: str | None = None,
        target_id: str | None = None,
        outcome: str = "ok",
        correlation_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        clean = redactor(None, "", dict(details or {}))
        async with self.db.session() as s:
            s.add(
                AuditEvent(
                    actor=actor,
                    action=action,
                    target_type=target_type,
                    target_id=target_id,
                    outcome=outcome,
                    correlation_id=correlation_id,
                    details=dict(clean),
                )
            )
            await s.commit()
        self.bus.publish("audit", action=action, target_type=target_type, target_id=target_id, outcome=outcome)

    async def list(self, limit: int = 100, before_id: int | None = None) -> builtins.list[AuditEvent]:
        async with self.db.session() as s:
            q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
            if before_id is not None:
                q = q.where(AuditEvent.id < before_id)
            return list((await s.scalars(q)).all())
