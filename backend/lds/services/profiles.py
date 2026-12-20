"""ProfileManager: profile CRUD, state transitions, clone/archive, consistency validation."""

from __future__ import annotations

import asyncio
import builtins
import os
import secrets
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select

from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.events import EventBus
from lds.core.paths import ProfilePaths, ensure_private_dir
from lds.core.states import ACTIVE, check_transition
from lds.models.db import Database
from lds.models.orm import AndroidInstance, BrowserBuild, Camera, DeviceTemplate, NetworkConfig, Profile
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.profile import CloneRequest, ProfileCreate, ProfileUpdate
from lds.services import data_lock
from lds.services.audit import AuditManager
from lds.services.consistency import Context, Report, validate
from lds.services.templates import TemplateService

ContextBuilder = Callable[[Profile], Awaitable[Context]]
_REFS: dict[str, Any] = {
    "template_id": DeviceTemplate,
    "browser_build_id": BrowserBuild,
    "network_id": NetworkConfig,
    "camera_id": Camera,
    "android_instance_id": AndroidInstance,
}
# Fields a PATCH may clear with null (unbind); for all others null means "leave as is".
_NULLABLE = frozenset({"template_id", "browser_build_id", "network_id", "camera_id", "android_instance_id"})


def stored_env(env: BrowserEnvironmentConfig) -> dict[str, Any]:
    """The stored form of an environment. Every profile has a noise seed, drawn once (in every noise mode, so
    switching to "profile" later keeps it) and kept until it is explicitly replaced (spec P17)."""
    seed = env.noise_seed or secrets.token_hex(16)
    return env.model_copy(update={"noise_seed": seed}).model_dump(mode="json", exclude_none=True)


# Every protection on for a browser profile made from scratch (GPU identity masked is a generalised bucket for every
# profile), unless its body sets them: protections the user chooses per
# profile. Clones, packages and Device Lab sessions copy their source's values. The other schema defaults stay the
# browser's own behaviour; WebRTC auto, QUIC (Chromium's own) and WebGL auto are schema defaults.
NEW_PROFILE_ENV: dict[str, Any] = {
    "noise": "profile",
    # getImageData gets the exports' noise too (patch 0059, idempotent), so a canvas exported, decoded and drawn again
    # reads back as the original (a page's canvas round trip)
    "noise_readback": True,
    "webgl_identity": {"mode": "masked"},
    "global_privacy_control": True,
    "strip_tracking_params": True,
    "battery": "fixed",
    "netinfo": "4g",
    "block_trackers": True,
    "disable_background_networking": True,
    "block_sensors": True,
    "webgpu": "disabled",
}

_RUNTIME_FOR_BACKEND = {
    "chromium_desktop": "chromium",
    "chromium_mobile_emulation": "chromium_mobile",
    "android_avd": "android_avd",
}


class ProfileManager:
    def __init__(
        self, db: Database, bus: EventBus, audit: AuditManager, profiles_dir: Path, templates: TemplateService
    ) -> None:
        self.db = db
        self.bus = bus
        self.audit = audit
        self.profiles_dir = profiles_dir
        self.templates = templates
        self.context_builder: ContextBuilder | None = None
        self.on_status: Callable[[str, str], Awaitable[None]] | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, profile_id: str) -> asyncio.Lock:
        return self._locks.setdefault(profile_id, asyncio.Lock())

    def paths(self, profile_id: str) -> ProfilePaths:
        return ProfilePaths(self.profiles_dir, profile_id)

    async def _check_refs(self, fields: dict[str, Any]) -> None:
        async with self.db.session() as s:
            for key, model in _REFS.items():
                ref = fields.get(key)
                if ref is not None and await s.get(model, ref) is None:
                    raise LdsError("bad_reference", f"{key}={ref} does not exist", status=422)

    async def create(
        self,
        body: ProfileCreate,
        actor: str = "system",
        *,
        status: str = "CREATED",
        new_defaults: bool = False,
        bookmarks: bytes | None = None,
        staged_data: Path | None = None,
    ) -> Profile:
        """`new_defaults`: a browser profile made from scratch (API/editor, config-file import, a template) gets every
        protection (third-party cookies blocked and NEW_PROFILE_ENV) unless its body sets them; an Android VM gets
        none (no LDS gateway, no Chromium switches or prefs). Without it (a clone, an imported package, a Device Lab
        session) the body's values are stored as they are."""
        data = body.model_dump()
        await self._check_refs(data)
        env = body.environment
        if body.template_id:
            doc = await self.templates.doc(body.template_id)
            if env is None and doc.environment is not None:
                env = doc.environment
            if "runtime" not in body.model_fields_set:
                data["runtime"] = _RUNTIME_FOR_BACKEND[doc.backend]
        if data["runtime"] == "android_avd":
            data["isolation"] = "vm"
        env = env or BrowserEnvironmentConfig()
        # an Android VM has no LDS gateway and takes no Chromium switches or prefs: these would do nothing there
        if new_defaults and data["runtime"] != "android_avd":
            if "third_party_cookies" not in body.storage.model_fields_set:
                data["storage"]["third_party_cookies"] = "block"
            # set explicitly = in the body: a stored template is a full dump, so it "sets" every key (to the default)
            given = body.environment.model_fields_set if body.environment else set()
            new = {k: v for k, v in NEW_PROFILE_ENV.items() if k not in given}
            fonts = body.environment.fonts if body.environment else None
            if fonts and not fonts.android and "auto_substitute" not in fonts.model_fields_set:
                new["fonts"] = fonts.model_copy(update={"auto_substitute": True})
            env = BrowserEnvironmentConfig.model_validate({**env.model_dump(), **new})
        data["environment"] = stored_env(env)  # a template's has no seed: a new one
        profile = Profile(**data, status=status)
        async with self.db.session() as s:
            s.add(profile)
            await s.flush()
            paths = self.paths(profile.id)
            try:
                paths.create()
                if staged_data is not None:
                    self.require_kept_data(profile)
                    paths.user_data.rmdir()
                    staged_data.rename(paths.user_data)
                    ensure_private_dir(paths.user_data)
                if bookmarks is not None:
                    default = ensure_private_dir(paths.user_data / "Default")
                    fd = os.open(default / "Bookmarks", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(bookmarks)
                await s.commit()
            except Exception:
                shutil.rmtree(paths.root, ignore_errors=True)
                raise
        await self.revalidate(profile.id)
        await self.audit.record(
            "profile.create", actor=actor, target_type="profile", target_id=profile.id, details={"name": profile.name}
        )
        self.bus.publish("profile.created", id=profile.id)
        return await self.get(profile.id)

    async def get(self, profile_id: str) -> Profile:
        async with self.db.session() as s:
            p = await s.get(Profile, profile_id)
        if p is None:
            raise NotFound("profile", profile_id)
        return p

    async def list(
        self,
        *,
        q: str | None = None,
        group: str | None = None,
        status: str | None = None,
        tag: str | None = None,
        archived: bool | None = False,
        limit: int = 500,
        offset: int = 0,
    ) -> tuple[list[Profile], int]:
        stmt = select(Profile)
        if q:
            like = f"%{q.replace('%', '').replace('_', '')}%"
            stmt = stmt.where(or_(Profile.name.ilike(like), Profile.description.ilike(like), Profile.id == q))
        if group:
            stmt = stmt.where(Profile.group_name == group)
        if status:
            stmt = stmt.where(Profile.status == status)
        if archived is not None:
            stmt = stmt.where(Profile.archived_at.is_not(None) if archived else Profile.archived_at.is_(None))
        async with self.db.session() as s:
            rows = list((await s.scalars(stmt.order_by(Profile.name))).all())
        if tag:
            rows = [r for r in rows if tag in (r.tags or [])]
        return rows[offset : offset + limit], len(rows)

    async def groups(self) -> builtins.list[dict[str, Any]]:
        async with self.db.session() as s:
            res = await s.execute(select(Profile.group_name, func.count()).group_by(Profile.group_name))
            return [{"name": g, "count": n} for g, n in res.all()]

    async def update(
        self,
        profile_id: str,
        patch: ProfileUpdate,
        actor: str = "system",
        *,
        whole_storage: bool = False,
        expected_updated_at: datetime | None = None,
        require_stopped: bool = False,
        staged_data: Path | None = None,
    ) -> Profile:
        """`whole_storage`: the patch's storage replaces the stored one (a package replace import), not merged."""
        fields = patch.model_dump(exclude_unset=True)
        await self._check_refs(fields)
        async with self.lock(profile_id), self.db.session() as s:
            p = await s.get(Profile, profile_id)
            if p is None:
                raise NotFound("profile", profile_id)
            if expected_updated_at is not None and p.updated_at != expected_updated_at:
                raise Conflict("the target profile changed. Reload it and try again")
            if (require_stopped or staged_data is not None) and p.status in ACTIVE:
                raise Conflict("stop the target profile first")
            if p.status in ACTIVE and ({"runtime", "isolation"} & fields.keys()):
                raise Conflict("stop the profile before changing its runtime or isolation")
            for key, value in fields.items():
                if key == "environment" and value is not None:
                    # keys left out keep their stored values (the seed too); an explicit null unsets one (a null
                    # seed draws a new one), so a one-key PATCH cannot reset a new profile's protections
                    stored = dict(p.environment or {})
                    # a locale the PATCH leaves out follows its languages, as at create; shortcut: "locale": null
                    # without languages keeps the stored locale (the schema cannot tell it from a left-out one)
                    if "languages" in value:
                        stored.pop("locale", None)
                    value = stored_env(BrowserEnvironmentConfig.model_validate({**stored, **value}))
                if key == "storage" and value is not None and not whole_storage:  # keys left out keep theirs
                    value = {**(p.storage or {}), **value}
                if value is None and key not in _NULLABLE:  # PATCH: None means "unchanged" here
                    continue
                setattr(p, key, value)
            if p.status == "IMPORT_FAILED":
                check_transition(p.status, "CREATED")
                p.status = "CREATED"
            if staged_data is None:
                await s.commit()
            else:
                self.require_kept_data(p)
                paths = self.paths(profile_id)
                if await asyncio.to_thread(data_lock.in_use, paths):
                    raise Conflict("profile data is in use by a running browser")
                # Keep the previous data until the new settings commit under the same profile lock.
                old = paths.root / f"user-data.old-{secrets.token_hex(8)}"
                if paths.user_data.exists():
                    paths.user_data.rename(old)
                try:
                    staged_data.rename(paths.user_data)
                    ensure_private_dir(paths.user_data)
                    await s.commit()
                except BaseException:
                    if paths.user_data.exists():
                        paths.user_data.rename(staged_data)
                    if old.exists():
                        old.rename(paths.user_data)
                    raise
                await asyncio.to_thread(shutil.rmtree, old, True)
        await self.revalidate(profile_id)
        await self.audit.record(
            "profile.update",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            details={"fields": sorted(fields)},
        )
        self.bus.publish("profile.updated", id=profile_id)
        return await self.get(profile_id)

    async def set_status(
        self, profile_id: str, new: str, reason: str | None = None, *, force: bool = False, **extra: Any
    ) -> Profile:
        async with self.db.session() as s:
            p = await s.get(Profile, profile_id)
            if p is None:
                raise NotFound("profile", profile_id)
            if not force:
                check_transition(p.status, new)
            old = p.status
            p.status = new
            p.status_reason = reason
            now = datetime.now(UTC)
            if new == "RUNNING":
                p.last_started_at = now
            if new in {"STOPPED", "CRASHED"} and old in {"RUNNING", "STOPPING", "STARTING"}:
                p.last_stopped_at = now
            for k, v in extra.items():
                setattr(p, k, v)
            await s.commit()
        self.bus.publish("profile.status", id=profile_id, status=new, previous=old, reason=reason)
        if self.on_status is not None:
            await self.on_status(profile_id, new)
        return p

    async def delete(self, profile_id: str, actor: str = "system") -> None:
        async with self.lock(profile_id):
            p = await self.get(profile_id)
            if p.status in ACTIVE:
                raise Conflict("stop the profile before deleting it")
            async with self.db.session() as s:
                row = await s.get(Profile, profile_id)
                if row is not None:
                    await s.delete(row)
                    await s.commit()
            root = self.paths(profile_id).root
            await asyncio.to_thread(shutil.rmtree, root, ignore_errors=True)
        await self.audit.record(
            "profile.delete", actor=actor, target_type="profile", target_id=profile_id, details={"name": p.name}
        )
        self.bus.publish("profile.deleted", id=profile_id)

    async def set_archived(self, profile_id: str, archived: bool, actor: str = "system") -> Profile:
        async with self.lock(profile_id), self.db.session() as s:
            p = await s.get(Profile, profile_id)
            if p is None:
                raise NotFound("profile", profile_id)
            if archived and (p.status in ACTIVE or await asyncio.to_thread(data_lock.in_use, self.paths(profile_id))):
                raise Conflict("stop the profile before archiving it")
            p.archived_at = datetime.now(UTC) if archived else None
            await s.commit()
        await self.audit.record(
            "profile.archive" if archived else "profile.unarchive",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
        )
        self.bus.publish("profile.updated", id=profile_id)
        return p

    @staticmethod
    def require_kept_data(p: Profile) -> None:
        """Snapshots, restore and copies of browser data work on the stored user-data, which an ephemeral profile
        neither reads nor writes and a profile with a password keeps encrypted: refuse them instead of handing out
        stale data or writing plaintext beside the encrypted data."""
        if (p.storage or {}).get("ephemeral"):
            raise Conflict(
                "this profile does not keep site data (storage.ephemeral)",
                hint="turn off 'Do not keep site data' to work with its stored browser data",
            )
        if p.data_key is not None:
            raise Conflict(
                "this profile's browser data is encrypted with its password",
                hint="remove the profile's password to snapshot, restore, export or copy its browser data",
            )

    async def change_password(
        self, profile_id: str, password: str | None, new_password: str | None, actor: str = "system"
    ) -> Profile:
        """Set, change or remove the profile's password (data_lock). Setting it seals the data at once; changing it
        seals the data again under a new key pair, so an older copy of the key document and the old password open no
        later data; removing it opens the data for good. Every step leaves the data whole: the marker keeps the
        plaintext the data until a seal under the stored key has finished (data_lock.recover)."""
        from lds.security import crypto

        async with self.lock(profile_id):
            p = await self.get(profile_id)
            if p.runtime == "android_avd":
                raise LdsError("not_applicable", "an Android VM keeps its data in the device", status=409)
            if p.status in ACTIVE:
                raise Conflict("stop the profile before changing its password")
            paths = self.paths(profile_id)
            if await asyncio.to_thread(data_lock.in_use, paths):  # e.g. a browser left by a crashed runtime
                raise Conflict("a browser still runs on the profile's data", hint="wait until it exits, then retry")
            doc = None
            if p.data_key is None:
                if new_password is None:
                    raise LdsError("no_password", "the profile has no password", status=409)
                doc = await asyncio.to_thread(crypto.new_data_key, new_password)
                await asyncio.to_thread(data_lock.mark_unsealed, paths)  # the plaintext stays the data until sealed
                action = "set"
            else:
                if password is None:
                    raise LdsError("password_required", "give the profile's current password", status=422)
                try:
                    key = await asyncio.to_thread(crypto.open_data_key, p.data_key, password)
                except LdsError as e:  # a wrong password leaves a trace (never the password itself)
                    if e.code == "bad_password":
                        action = "change" if new_password is not None else "remove"
                        await self.audit.record(
                            "profile.password",
                            actor=actor,
                            target_type="profile",
                            target_id=profile_id,
                            outcome="denied",
                            details={"action": action, "reason": e.code},
                        )
                    raise
                await asyncio.to_thread(data_lock.unseal, paths, key)  # the marker makes the plaintext the data
                if new_password is not None:
                    doc = await asyncio.to_thread(crypto.new_data_key, new_password)
                    action = "change"
                else:
                    await self._set_data_key(profile_id, None)
                    await asyncio.to_thread(data_lock.recover, paths, None)  # the sealed copy goes
                    action = "remove"
            unsealed = None
            if doc is not None:
                await self._set_data_key(profile_id, doc)
                try:
                    await asyncio.to_thread(data_lock.seal, paths, doc["public"])
                except OSError as e:  # e.g. no room for the second copy a seal writes: the plaintext stays the data
                    unsealed = str(e)
        await self.audit.record(
            "profile.password",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            outcome="ok" if unsealed is None else "error",
            details={"action": action, **({"error": unsealed} if unsealed else {})},
        )
        self.bus.publish("profile.updated", id=profile_id)
        if unsealed is not None:
            raise LdsError(
                "seal_failed",
                "the password is set, but the profile's data stays unencrypted until its next run ends or the server "
                f"restarts: {unsealed}",
                status=507,
                hint="free disk space: sealing writes a second copy of the browser data",
            )
        return await self.get(profile_id)

    async def _set_data_key(self, profile_id: str, doc: dict[str, Any] | None) -> None:
        async with self.db.session() as s:
            row = await s.get(Profile, profile_id)
            if row is None:
                raise NotFound("profile", profile_id)
            row.data_key = doc
            await s.commit()

    async def clone(self, profile_id: str, req: CloneRequest, actor: str = "system") -> builtins.list[Profile]:
        out: builtins.list[Profile] = []
        lock = self.lock(profile_id) if req.include_user_data else None
        if lock is not None:
            await lock.acquire()
        try:
            src = await self.get(profile_id)
            if req.include_user_data and src.status in ACTIVE:
                raise Conflict("stop the profile before copying its browser data")
            if req.include_user_data:
                self.require_kept_data(src)
                if await asyncio.to_thread(data_lock.in_use, self.paths(profile_id)):
                    raise Conflict("profile data is in use by a running browser")
            for i in range(req.count):
                name = req.name or f"{src.name} (copy)"
                if req.count > 1:
                    name = f"{name} {i + 1}"
                body = ProfileCreate(
                    name=name[:128],
                    group_name=src.group_name,
                    tags=list(src.tags),
                    description=src.description,
                    notes=src.notes,
                    runtime=src.runtime,
                    isolation=src.isolation,  # type: ignore[arg-type]
                    template_id=src.template_id,
                    browser_build_id=src.browser_build_id,
                    network_id=src.network_id if req.include_network else None,
                    camera_id=src.camera_id,
                    environment=BrowserEnvironmentConfig.model_validate(src.environment).model_copy(
                        update={"noise_seed": None}  # a copy is another profile: its own noise
                    ),
                    permissions=dict(src.permissions),
                    media=src.media,
                    automation=src.automation,  # type: ignore[arg-type]
                    storage=src.storage,
                    resource_limits=src.resource_limits,  # type: ignore[arg-type]
                    start_urls=list(src.start_urls),
                    priority=src.priority,
                )
                if req.include_user_data:
                    with tempfile.TemporaryDirectory(dir=self.profiles_dir) as tmp:
                        staging = Path(tmp) / "user-data"
                        await asyncio.to_thread(
                            shutil.copytree,
                            self.paths(src.id).user_data,
                            staging,
                            symlinks=True,
                            ignore=shutil.ignore_patterns("Singleton*", "DevToolsActivePort", "lds.lock"),
                        )
                        copy = await self.create(body, actor, staged_data=staging)
                else:
                    copy = await self.create(body, actor)
                out.append(copy)
        finally:
            if lock is not None:
                lock.release()
        await self.audit.record(
            "profile.clone",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            details={"count": req.count, "user_data": req.include_user_data},
        )
        return out

    async def seed_used(self, seed: str, besides: str | None = None) -> bool:
        """Whether a profile other than `besides` has this noise seed (seeds stay unique on import)."""
        q = select(Profile.id).where(func.json_extract(Profile.environment, "$.noise_seed") == seed)
        if besides:
            q = q.where(Profile.id != besides)
        async with self.db.session() as s:
            return (await s.scalar(q.limit(1))) is not None

    async def revalidate(self, profile_id: str) -> Report:
        p = await self.get(profile_id)
        if self.context_builder is None:
            return Report()
        ctx = await self.context_builder(p)
        report = validate(BrowserEnvironmentConfig.model_validate(p.environment), ctx)
        async with self.db.session() as s:
            row = await s.get(Profile, profile_id)
            if row is not None:
                row.validation_state = report.state
                row.validation = report.to_dict()
                row.compatibility = {"params": report.params, "accuracy": report.accuracy}
                await s.commit()
        return report
