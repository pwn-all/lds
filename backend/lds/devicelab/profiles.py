"""Lab profiles ("configuration profiles"): settings applied on top of a snapshot, stored apart from it.
Every update raises profile_version; the change history is the audit log."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select

from lds.core.errors import LdsError, NotFound
from lds.devicelab.registry import changed
from lds.devicelab.schemas import (
    AdapterSet,
    ConfigurationSettings,
    LabProfileCreate,
    LabProfileOut,
    LabProfileUpdate,
    PerformanceSettings,
    ValidationReport,
)
from lds.devicelab.validator import PROFILE_VALIDATOR_VERSION, validate_profile
from lds.models.orm import AuditEvent, LabProfile, LabSnapshot

SECTIONS = ("enabled_adapters", "configuration_settings", "performance_settings")
# A profile's values only from devices of its own platform, a host's own values only on a host of it,
# a CPU class and font preset of it: create and update refuse them (422, each at its setting); a stored or imported
# profile that breaks them is INVALID (resolve)
REFUSED = ("foreign_platform", "host_platform", "cpu_class_platform", "preset_platform")


def spec_of(row: LabProfile) -> LabProfileCreate:
    return LabProfileCreate(
        name=row.name,
        description=row.description,
        source_snapshot_id=row.source_snapshot_id,
        enabled_adapters=AdapterSet.model_validate(row.enabled_adapters),
        configuration_settings=ConfigurationSettings.model_validate(row.configuration_settings),
        performance_settings=PerformanceSettings.model_validate(row.performance_settings),
    )


def referenced(spec: LabProfileCreate) -> set[str]:
    """Snapshots the profile uses: its source, composed categories and the throttling target. (A calibration
    only names its target; the resolver ignores it unless that is the current target.)"""
    ids = {spec.source_snapshot_id, *spec.configuration_settings.sources.values()}
    target = spec.performance_settings.target_snapshot_id
    return ids | ({target} if target else set())


def own_seed(seed: str | None, used: set[Any]) -> str:
    """P17: a lab profile's noise seed is its own: the given one unless another lab profile has it, else a new one."""
    return seed if seed and seed not in used else secrets.token_hex(16)


class LabProfiles:
    def __init__(self, c: Any, lab: Any) -> None:
        self.c = c
        self.lab = lab
        # P17: the check that a seed is unused and the insert are one step (create here, import in Portability)
        self.seed_lock = asyncio.Lock()

    async def _row(self, s: Any, profile_id: str) -> LabProfile:
        """The row in this session: a DELETE may have committed since an earlier get()."""
        row: LabProfile | None = await s.get(LabProfile, profile_id)
        if row is None:
            raise NotFound("lab profile", profile_id)
        return row

    async def out(self, rows: builtins.list[LabProfile]) -> builtins.list[LabProfileOut]:
        async with self.c.db.session() as s:
            q = select(LabSnapshot.id, LabSnapshot.device_id).where(
                LabSnapshot.id.in_({r.source_snapshot_id for r in rows})
            )
            device_of = dict((await s.execute(q)).all())
        return [
            LabProfileOut.model_validate(r).model_copy(
                update={
                    # the API always returns full settings, normalised by the schema
                    "configuration_settings": ConfigurationSettings.model_validate(r.configuration_settings).model_dump(
                        mode="json"
                    ),
                    "device_id": device_of.get(r.source_snapshot_id),
                    "composite": any(
                        v != r.source_snapshot_id for v in r.configuration_settings.get("sources", {}).values()
                    ),
                }
            )
            for r in rows
        ]

    async def list(self, archived: bool = False) -> builtins.list[LabProfileOut]:
        async with self.c.db.session() as s:
            q = select(LabProfile).order_by(LabProfile.created_at)
            if not archived:
                q = q.where(LabProfile.archived_at.is_(None))
            rows = builtins.list((await s.scalars(q)).all())
        return await self.out(rows)

    async def get(self, profile_id: str) -> LabProfile:
        async with self.c.db.session() as s:
            return await self._row(s, profile_id)

    async def validate(self, spec: LabProfileCreate, refuse: bool = False) -> ValidationReport:
        """`refuse`: a 422 for what the profile may not take (REFUSED), naming each setting (the editor's fields)."""
        docs, status = await self.lab.registry.docs(referenced(spec))
        missing = sorted(referenced(spec) - set(docs))
        if missing:
            raise LdsError("bad_reference", f"snapshot {', '.join(missing)} does not exist", status=422)
        noised = await self.lab.registry.browser_noise(set(docs))
        rep: ValidationReport = validate_profile(spec, docs, await self.lab.host_info(), status, noised)
        if refuse and (bad := [i for i in rep.issues if i.code in REFUSED]):
            where = [{"loc": ["body", *(i.parameter or "").split(".")], "msg": i.message, "type": i.code} for i in bad]
            raise LdsError(bad[0].code, "; ".join(i.message for i in bad), status=422, hint=bad[0].hint, details=where)
        return rep

    async def _seeded(self, body: LabProfileCreate) -> LabProfileCreate:
        """A new lab profile (e.g. a duplicate) gets its own noise seed."""
        cfg = body.configuration_settings
        async with self.c.db.session() as s:
            used = {(c or {}).get("noise_seed") for c in await s.scalars(select(LabProfile.configuration_settings))}
        cfg = cfg.model_copy(update={"noise_seed": own_seed(cfg.noise_seed, used)})
        return body.model_copy(update={"configuration_settings": cfg})

    async def create(self, body: LabProfileCreate, actor: str, action: str = "create") -> LabProfile:
        async with self.seed_lock:
            body = await self._seeded(body)
            rep = await self.validate(body, refuse=True)
            async with self.c.db.session() as s:
                row = LabProfile(
                    **body.model_dump(mode="json"), validation_status=rep.status, validation=rep.model_dump(mode="json")
                )
                s.add(row)
                await s.commit()
        await changed(self.c, "profile", action, row.id, actor, {"name": row.name, "status": rep.status})
        return row

    async def update(self, profile_id: str, body: LabProfileUpdate, actor: str) -> LabProfile:
        current = await self.get(profile_id)
        if body.configuration_settings is not None:  # the stored seed is kept: every session has the same noise
            seed = current.configuration_settings.get("noise_seed") or secrets.token_hex(16)
            body = body.model_copy(
                update={"configuration_settings": body.configuration_settings.model_copy(update={"noise_seed": seed})}
            )
        fields = {k: v for k, v in body.model_dump(mode="json", exclude_unset=True).items() if v is not None}
        archived = fields.pop("archived", None)
        spec = spec_of(current).model_copy(update={k: getattr(body, k) for k in fields})
        # a change of what the profile takes is refused; archiving one a rule now makes INVALID is not
        rep = await self.validate(spec, refuse=bool({"source_snapshot_id", "configuration_settings"} & fields.keys()))
        async with self.c.db.session() as s:
            row = await self._row(s, profile_id)
            for k, v in fields.items():
                setattr(row, k, v)
            if archived is not None:
                row.archived_at = datetime.now(UTC) if archived else None
            row.profile_version += 1
            row.validation_status, row.validation = rep.status, rep.model_dump(mode="json")
            await s.commit()
        action = "update" if fields or archived is None else ("archive" if archived else "unarchive")
        await changed(
            self.c,
            "profile",
            action,
            profile_id,
            actor,
            {"fields": sorted(fields), "profile_version": row.profile_version},
        )
        return row

    async def delete(self, profile_id: str, actor: str) -> None:
        await self.get(profile_id)
        async with self.c.db.session() as s:
            await s.execute(delete(LabProfile).where(LabProfile.id == profile_id))
            await s.commit()
        await changed(self.c, "profile", "delete", profile_id, actor)

    async def duplicate(self, profile_id: str, actor: str) -> LabProfile:
        spec = spec_of(await self.get(profile_id))
        return await self.create(spec.model_copy(update={"name": f"{spec.name} (copy)"[:128]}), actor, "duplicate")

    async def revalidate(self, profile_id: str, actor: str) -> LabProfile:
        rep = await self.validate(spec_of(await self.get(profile_id)))
        async with self.c.db.session() as s:
            row = await self._row(s, profile_id)
            row.validation_status, row.validation = rep.status, rep.model_dump(mode="json")
            await s.commit()
        await changed(self.c, "profile", "validate", profile_id, actor, {"status": rep.status})
        return row

    async def revalidate_stale(self) -> int:
        """Validate again, once, every lab profile whose stored report an older profile validator wrote (the platform
        rule makes some INVALID), so lists show their status truthfully; returns how many."""
        async with self.c.db.session() as s:
            rows = (await s.execute(select(LabProfile.id, LabProfile.validation))).all()
        stale = sorted(pid for pid, v in rows if (v or {}).get("validator_version") != PROFILE_VALIDATOR_VERSION)
        for pid in stale:
            with contextlib.suppress(LdsError):  # deleted meanwhile, or a composed snapshot is gone: as it was
                await self.revalidate(pid, "system")
        return len(stale)

    async def resolved(self, profile_id: str) -> dict[str, Any]:
        from lds.devicelab import engines
        from lds.devicelab.resolve import resolve

        spec = spec_of(await self.get(profile_id))
        docs, _ = await self.lab.registry.docs(referenced(spec))
        host = await self.lab.host_info()
        noised = await self.lab.registry.browser_noise(set(docs))
        out = resolve(spec, docs, host, noised).to_dict()
        for row in out["rows"]:  # the preview names this host's WebKit port, as a session's report does (on_this_port)
            row["reason"], row["mechanism"] = engines.port_text(row["reason"]), engines.port_text(row["mechanism"])
        return {**out, "host": host.summary()}

    async def webkit_verify(self, profile_id: str) -> dict[str, Any]:
        """Verify a WebKit-engine profile (Safari/iOS, incl. iOS Chrome) on the real WebKit backend, not Chromium."""
        from lds.devicelab import engines
        from lds.devicelab.resolve import resolve
        from lds.runtime import webkit

        spec = spec_of(await self.get(profile_id))
        docs, status = await self.lab.registry.docs(referenced(spec))
        browser = spec.configuration_settings.sources.get("browser", spec.source_snapshot_id)
        engine = engines.snapshot_engine({"browser": docs[browser]}) if browser in docs else None
        if not webkit.wants_webkit(engine):
            raise LdsError(
                "not_webkit",
                f"this device's engine is {engine or 'unknown'}; the WebKit backend is for Safari/iOS devices",
                status=409,
                hint="start a Chromium session for a Blink device",
            )
        if not webkit.available():
            raise LdsError("webkit_unavailable", f"no WebKit backend: {webkit.status()[1]}", status=503)
        res = resolve(spec, docs, await self.lab.host_info(), await self.lab.registry.browser_noise(set(docs)))
        if res.env is None or "INVALID" in status.values() or any(i.severity == "error" for i in res.issues):
            raise LdsError("invalid_profile", "cannot verify an invalid profile", status=422)
        docs = engines.selected_docs(docs, res.sources)
        env = res.env.model_dump(mode="json", exclude_none=True)
        return await asyncio.to_thread(engines.webkit_verify, env, docs, res.rows, font_dir=self.lab.fonts.dir)

    async def history(self, profile_id: str) -> builtins.list[dict[str, Any]]:
        async with self.c.db.session() as s:
            q = select(AuditEvent).where(AuditEvent.target_type == "lab_profile", AuditEvent.target_id == profile_id)
            rows = (await s.scalars(q.order_by(AuditEvent.id.desc()))).all()
        return [
            {"id": e.id, "ts": e.ts, "actor": e.actor, "action": e.action, "outcome": e.outcome, "details": e.details}
            for e in rows
        ]
