"""Devices and their immutable snapshots: once stored, a snapshot's document and sha256 never change."""

from __future__ import annotations

import builtins
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from lds.core.errors import Conflict, LdsError, NotFound
from lds.devicelab.noise import browser_noise
from lds.devicelab.schemas import (
    MAX_DOC_BYTES,
    DeviceCreate,
    DeviceOut,
    DeviceSnapshotDoc,
    DeviceUpdate,
    Origin,
    SnapshotCreate,
    SnapshotOut,
    canonical_json,
    canonical_sha256,
)
from lds.devicelab.validator import VALIDATOR_VERSION as VERSION
from lds.devicelab.validator import stored_os, validate_snapshot
from lds.models.orm import LabDevice, LabProfile, LabSnapshot, new_id

TARGET_TYPES = {
    "device": "lab_device",
    "snapshot": "lab_snapshot",
    "profile": "lab_profile",
    "session": "lab_session",
    "font": "font",
    "lan_capture": "lan_capture",
    "inbox": "inbox",
}
# Shown side by side by compare: the observations that tell devices apart.
KEY_OBSERVATIONS = (
    ("platform", "os_family"),
    ("platform", "os_version"),
    ("browser", "family"),
    ("browser", "version"),
    ("cpu", "logical_processors"),
    ("cpu", "device_memory_gb"),
    ("gpu", "webgl.unmasked_renderer"),
    ("gpu", "backend"),
    ("display", "screen_width"),
    ("display", "screen_height"),
    ("display", "device_pixel_ratio"),
    ("audio", "sample_rate"),
    ("audio", "max_channel_count"),
)


async def changed(
    c: Any, entity: str, action: str, target_id: str | None, actor: str, details: dict[str, Any] | None = None
) -> None:
    """Audit `device_lab.<entity>.<action>` and tell the UI."""
    await c.audit.record(
        f"device_lab.{entity}.{action}",
        actor=actor,
        target_type=TARGET_TYPES[entity],
        target_id=target_id,
        details=details,
    )
    c.bus.publish("device_lab.changed", entity=entity, id=target_id, action=action)


def snapshot_out(r: LabSnapshot, with_data: bool = False, os_family: str | None = None) -> SnapshotOut:
    return SnapshotOut(
        id=r.id,
        device_id=r.device_id,
        schema_version=r.schema_version,
        captured_at=r.captured_at,
        collector_version=r.collector_version,
        origin=r.origin,
        sha256=r.sha256,
        validation_status=r.validation_status,
        validation=r.validation,
        note=r.note,
        created_at=r.created_at,
        data=r.data if with_data else None,
        os_family=stored_os(r.data) if with_data else os_family,
    )


def new_snapshot(
    device_id: str,
    doc: DeviceSnapshotDoc,
    origin: Origin,
    note: str = "",
    others: builtins.list[DeviceSnapshotDoc] | None = None,
    **kw: Any,
) -> LabSnapshot:
    """A snapshot row with its sha256 and validation; the document is stored exactly as validated. `others`: the
    device's other captures (a browser's own noise, lds.devicelab.noise)."""
    data = doc.model_dump(mode="json")
    if len(canonical_json(data)) > MAX_DOC_BYTES:
        raise LdsError("too_large", f"snapshot documents are limited to {MAX_DOC_BYTES >> 20} MiB", status=413)
    rep = validate_snapshot(doc, others or ())
    return LabSnapshot(
        device_id=device_id,
        schema_version=doc.schema_version,
        captured_at=doc.captured_at,
        collector_version=doc.collector_version,
        origin=origin,
        sha256=canonical_sha256(doc),
        data=data,
        validation_status=rep.status,
        validation=rep.model_dump(mode="json"),
        note=note,
        **kw,
    )


class Registry:
    def __init__(self, c: Any, lab: Any) -> None:
        self.c = c
        self.lab = lab
        self._os: dict[str, str | None] = {}  # snapshot id -> stored_os: a snapshot never changes

    # ---- devices ---------------------------------------------------------------------------------------------
    async def _stats(self, s: AsyncSession) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        snap_device: dict[str, str] = {}
        q = select(LabSnapshot.id, LabSnapshot.device_id, LabSnapshot.captured_at, LabSnapshot.validation_status)
        for sid, did, at, status in (await s.execute(q.order_by(LabSnapshot.captured_at))).all():
            snap_device[sid] = did
            d = out.setdefault(did, {"snapshot_count": 0, "profile_ids": []})
            d.update(snapshot_count=d["snapshot_count"] + 1, last_captured_at=at, last_validation_status=status)
        for pid, sid in (await s.execute(select(LabProfile.id, LabProfile.source_snapshot_id))).all():
            if sid in snap_device:
                out[snap_device[sid]]["profile_ids"].append(pid)
        return out

    async def list_devices(self, archived: bool = False) -> builtins.list[DeviceOut]:
        async with self.c.db.session() as s:
            q = select(LabDevice).order_by(LabDevice.created_at)
            if not archived:
                q = q.where(LabDevice.archived_at.is_(None))
            rows = (await s.scalars(q)).all()
            stats = await self._stats(s)
        return [DeviceOut.model_validate(r).model_copy(update=stats.get(r.id, {})) for r in rows]

    async def device_out(self, device_id: str) -> DeviceOut:
        row = await self.get_device(device_id)
        async with self.c.db.session() as s:
            stats = await self._stats(s)
        return DeviceOut.model_validate(row).model_copy(update=stats.get(row.id, {}))

    async def get_device(self, device_id: str) -> LabDevice:
        async with self.c.db.session() as s:
            row: LabDevice | None = await s.get(LabDevice, device_id)
        if row is None:
            raise NotFound("device", device_id)
        return row

    async def create_device(self, body: DeviceCreate, actor: str) -> LabDevice:
        async with self.c.db.session() as s:
            row = LabDevice(**body.model_dump())
            s.add(row)
            await s.commit()
        await changed(self.c, "device", "create", row.id, actor, {"name": row.name})
        return row

    async def update_device(self, device_id: str, body: DeviceUpdate, actor: str) -> LabDevice:
        fields = body.model_dump(exclude_unset=True)
        async with self.c.db.session() as s:
            row: LabDevice | None = await s.get(LabDevice, device_id)
            if row is None:
                raise NotFound("device", device_id)
            archived = fields.pop("archived", None)
            for k, v in fields.items():
                if v is not None:
                    setattr(row, k, v)
            if archived is not None:
                row.archived_at = datetime.now(UTC) if archived else None
            await s.commit()
        action = "update" if fields or archived is None else ("archive" if archived else "unarchive")
        await changed(self.c, "device", action, device_id, actor, {"fields": sorted(fields)})
        return row

    async def _cascade(self, s: AsyncSession, snapshot_ids: set[str]) -> builtins.list[str]:
        """Lab profiles built on these snapshots (they go with them); refuses when another profile still uses one
        as a composed category or throttling target."""
        from lds.devicelab.profiles import referenced, spec_of

        gone, users = [], []
        for p in await s.scalars(select(LabProfile)):
            if p.source_snapshot_id in snapshot_ids:
                gone.append(p.id)
            elif referenced(spec_of(p)) & snapshot_ids:
                users.append(p.name)
        if users:
            raise Conflict(
                f"lab profiles {', '.join(sorted(users))} use the snapshot (composed category or throttling target)",
                hint="change or delete those profiles first",
            )
        return gone

    async def _delete(self, actor: str, device_id: str | None, snapshot_ids: set[str]) -> None:
        """Deletes the device (with its snapshots) or the snapshots; their lab profiles go too (ON DELETE CASCADE),
        and each of them is audited."""
        async with self.c.db.session() as s:
            profiles = await self._cascade(s, snapshot_ids)
            if device_id is not None:
                await s.execute(delete(LabDevice).where(LabDevice.id == device_id))
            else:
                await s.execute(delete(LabSnapshot).where(LabSnapshot.id.in_(snapshot_ids)))
            await s.commit()
        cause = {"device_id": device_id} if device_id else {}
        for pid in profiles:
            await changed(self.c, "profile", "delete", pid, actor, {"cascade": True, **cause})
        for sid in sorted(snapshot_ids):
            await changed(self.c, "snapshot", "delete", sid, actor, {"cascade": True, **cause} if device_id else None)
        if device_id is not None:
            await changed(self.c, "device", "delete", device_id, actor)

    async def delete_device(self, device_id: str, actor: str) -> None:
        """Snapshots and the lab profiles built from them go with it (ON DELETE CASCADE)."""
        await self.get_device(device_id)
        async with self.c.db.session() as s:
            ids = set((await s.scalars(select(LabSnapshot.id).where(LabSnapshot.device_id == device_id))).all())
        await self._delete(actor, device_id, ids)

    # ---- snapshots -------------------------------------------------------------------------------------------
    async def list_snapshots(self, device_id: str | None = None) -> builtins.list[SnapshotOut]:
        async with self.c.db.session() as s:
            q = select(LabSnapshot).options(defer(LabSnapshot.data)).order_by(LabSnapshot.captured_at)
            if device_id is not None:
                q = q.where(LabSnapshot.device_id == device_id)
            rows = (await s.scalars(q)).all()
            if missing := {r.id for r in rows} - self._os.keys():
                q2 = select(LabSnapshot.id, LabSnapshot.data).where(LabSnapshot.id.in_(missing))
                self._os |= {sid: stored_os(data) for sid, data in (await s.execute(q2)).all()}
            return [snapshot_out(r, os_family=self._os.get(r.id)) for r in rows]

    async def get_snapshot(self, snapshot_id: str) -> LabSnapshot:
        async with self.c.db.session() as s:
            row: LabSnapshot | None = await s.get(LabSnapshot, snapshot_id)
        if row is None:
            raise NotFound("snapshot", snapshot_id)
        return row

    async def docs(self, ids: set[str]) -> tuple[dict[str, DeviceSnapshotDoc], dict[str, str]]:
        """Documents and validation statuses of the snapshots that exist among `ids`."""
        async with self.c.db.session() as s:
            rows = (await s.scalars(select(LabSnapshot).where(LabSnapshot.id.in_(ids)))).all()
        return (
            {r.id: DeviceSnapshotDoc.model_validate(r.data) for r in rows},
            {r.id: r.validation_status for r in rows},
        )

    async def _device_docs(self, s: AsyncSession, device_ids: set[str]) -> dict[str, tuple[str, DeviceSnapshotDoc]]:
        """snapshot id -> (device id, document) of every capture of these devices."""
        rows = (await s.scalars(select(LabSnapshot).where(LabSnapshot.device_id.in_(device_ids)))).all()
        return {r.id: (r.device_id, DeviceSnapshotDoc.model_validate(r.data)) for r in rows}

    async def browser_noise(self, ids: set[str]) -> dict[str, dict[str, str]]:
        """Each snapshot's browser noise (lds.devicelab.noise), judged with the other captures of its device."""
        async with self.c.db.session() as s:
            devices = set((await s.scalars(select(LabSnapshot.device_id).where(LabSnapshot.id.in_(ids)))).all())
            docs = await self._device_docs(s, devices)
        return {
            sid: browser_noise(doc, [d for o, (dev, d) in docs.items() if dev == device and o != sid])
            for sid, (device, doc) in docs.items()
            if sid in ids
        }

    async def revalidate_stale(self) -> int:
        """Validate again every snapshot whose stored report an older validator wrote (VALIDATOR_VERSION), with its
        device's other captures; returns how many changed."""
        async with self.c.db.session() as s:
            q = select(LabSnapshot).options(defer(LabSnapshot.data))
            stale = {r.id for r in (await s.scalars(q)).all() if r.validation.get("validator_version") != VERSION}
        for sid in sorted(stale):
            await self.revalidate(sid, "system")
        return len(stale)

    async def create_snapshot(self, body: SnapshotCreate, actor: str) -> LabSnapshot:
        if body.inbox_id is None:
            assert body.doc is not None  # SnapshotCreate requires exactly one of doc / inbox_id
            return await self._create_snapshot(body, body.doc, "capture", actor)
        with self.lab.lan.inbox_take(body.inbox_id) as item:  # one submission makes one snapshot
            return await self._create_snapshot(body, DeviceSnapshotDoc.model_validate(item["doc"]), "lan", actor)

    async def _create_snapshot(
        self, body: SnapshotCreate, doc: DeviceSnapshotDoc, origin: Origin, actor: str
    ) -> LabSnapshot:
        device_id = body.device_id or new_id()
        new_device = None
        if body.device_id is not None:
            await self.get_device(body.device_id)
        else:
            hint = body.device or DeviceCreate(**doc.device.model_dump())
            new_device = LabDevice(id=device_id, **hint.model_dump())
        async with self.c.db.session() as s:
            if new_device is not None:
                s.add(new_device)
                await s.flush()
            others = [d for _, d in (await self._device_docs(s, {device_id})).values()]
            row = new_snapshot(device_id, doc, origin, body.note, others)
            s.add(row)
            await s.commit()
        if new_device is not None:
            await changed(self.c, "device", "create", new_device.id, actor, {"name": new_device.name})
        await changed(
            self.c,
            "snapshot",
            "create",
            row.id,
            actor,
            {"origin": origin, "sha256": row.sha256, "status": row.validation_status},
        )
        return row

    async def set_note(self, snapshot_id: str, note: str, actor: str) -> LabSnapshot:
        async with self.c.db.session() as s:
            row: LabSnapshot | None = await s.get(LabSnapshot, snapshot_id)
            if row is None:
                raise NotFound("snapshot", snapshot_id)
            row.note = note
            await s.commit()
        await changed(self.c, "snapshot", "note", snapshot_id, actor)
        return row

    async def delete_snapshot(self, snapshot_id: str, actor: str) -> None:
        """Lab profiles built from it go with it (ON DELETE CASCADE)."""
        await self.get_snapshot(snapshot_id)
        await self._delete(actor, None, {snapshot_id})

    async def revalidate(self, snapshot_id: str, actor: str) -> LabSnapshot:
        async with self.c.db.session() as s:
            row: LabSnapshot | None = await s.get(LabSnapshot, snapshot_id)
            if row is None:
                raise NotFound("snapshot", snapshot_id)
            others = [d for sid, (_, d) in (await self._device_docs(s, {row.device_id})).items() if sid != row.id]
            rep = validate_snapshot(DeviceSnapshotDoc.model_validate(row.data), others)
            row.validation_status, row.validation = rep.status, rep.model_dump(mode="json")
            await s.commit()
        await changed(self.c, "snapshot", "validate", snapshot_id, actor, {"status": rep.status})
        return row

    async def compare(self, ids: builtins.list[str]) -> dict[str, Any]:
        """Measured numbers side by side; ratio = median / median of the first snapshot that has the benchmark."""
        docs, _ = await self.docs(set(ids))
        missing = [i for i in ids if i not in docs]
        if missing:
            raise NotFound("snapshot", ", ".join(missing))
        async with self.c.db.session() as s:
            q = select(LabSnapshot.id, LabSnapshot.device_id, LabSnapshot.validation_status, LabDevice.name)
            meta = {r[0]: r for r in (await s.execute(q.join(LabDevice).where(LabSnapshot.id.in_(ids)))).all()}
        benches: dict[tuple[str, int], builtins.list[dict[str, Any]]] = {}
        for sid in ids:
            for b in docs[sid].benchmarks:
                st = b.stats
                benches.setdefault((b.name, b.version), []).append(
                    {
                        "snapshot_id": sid,
                        "median": st.median if st else None,
                        "p95": st.p95 if st else None,
                        "cv": st.cv if st else None,
                        "stability": b.stability,
                        "correct": b.correct,
                    }
                )
        for values in benches.values():
            base = next((v["median"] for v in values if v["median"]), None)
            for v in values:
                v["ratio"] = v["median"] / base if base and v["median"] is not None else None
        return {
            "snapshots": [
                {
                    "id": sid,
                    "device_id": meta[sid][1],
                    "device_name": meta[sid][3],
                    "captured_at": docs[sid].captured_at,
                    "validation_status": meta[sid][2],
                }
                for sid in ids
            ],
            "benchmarks": [{"name": n, "version": ver, "values": vals} for (n, ver), vals in sorted(benches.items())],
            "observations": [
                {
                    "category": cat,
                    "name": name,
                    "values": [
                        {
                            "snapshot_id": sid,
                            "value": o.value if (o := docs[sid].obs(cat, name)) else None,
                            "status": o.status if o else "missing",
                        }
                        for sid in ids
                    ],
                }
                for cat, name in KEY_OBSERVATIONS
            ],
        }
