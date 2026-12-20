"""Snapshot Manager: consistent user-data snapshots (stopped profiles only), integrity, quota, restore."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import json
import shutil
import tarfile
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import select

from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.paths import ensure_private_dir
from lds.core.states import ACTIVE
from lds.models.orm import ProfileSnapshot, new_id
from lds.security.crypto import decrypt_file, encrypt_file
from lds.services.archive import extract_tar, sha256_file, tar_user_data
from lds.services.data_lock import profile_in_use


def _sidecar(archive: Path) -> Path:
    """<id>.json beside <id>.tar.gz or <id>.tar.gz.enc: per-file checksums (none for an encrypted archive)."""
    return archive.with_name(archive.name.split(".", 1)[0] + ".json")


def is_encrypted(snap: ProfileSnapshot) -> bool:
    return snap.path.endswith(".enc")


class SnapshotManager:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.root = ensure_private_dir(c.settings.data_dir / "snapshots")

    def _dir(self, profile_id: str) -> Path:
        return ensure_private_dir(self.root / profile_id)

    async def create(
        self,
        profile_id: str,
        note: str = "",
        *,
        stop_if_running: bool = False,
        passphrase: str | None = None,
        actor: str = "system",
    ) -> ProfileSnapshot:
        p = await self.c.profiles.get(profile_id)
        self.c.profiles.require_kept_data(p)
        if p.status in ACTIVE:
            if not stop_if_running:
                raise Conflict(
                    "Chromium has no consistent online snapshot; stop the profile first",
                    hint="pass stop_if_running=true for a controlled stop",
                )
            await self.c.browsers.stop(profile_id, actor)
        async with self.c.profiles.lock(profile_id):
            paths = self.c.profiles.paths(profile_id)
            if profile_in_use(paths.lock):
                raise Conflict("profile data is in use by a running browser")
            snap_id = new_id()
            archive = self._dir(profile_id) / f"{snap_id}.tar.gz"
            sums = await asyncio.to_thread(tar_user_data, paths.user_data, archive)
            if passphrase:  # the file list names site origins: it stays inside the encrypted archive
                plain, archive = archive, archive.with_name(archive.name + ".enc")
                try:
                    await asyncio.to_thread(encrypt_file, plain, archive, passphrase)
                except BaseException:
                    archive.unlink(missing_ok=True)
                    raise
                finally:
                    plain.unlink()
            _sidecar(archive).write_text(json.dumps({"files": {} if passphrase else sums}), encoding="utf-8")
            snap = ProfileSnapshot(
                id=snap_id,
                profile_id=profile_id,
                path=str(archive),
                size_bytes=archive.stat().st_size,
                sha256=await asyncio.to_thread(sha256_file, archive),
                file_count=len(sums),
                note=note[:500],
            )
            async with self.c.db.session() as s:
                s.add(snap)
                await s.commit()
        removed = await self.enforce_quota(profile_id, keep=snap_id)
        await self.c.audit.record(
            "snapshot.create",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            details={
                "snapshot": snap_id,
                "files": len(sums),
                "encrypted": bool(passphrase),
                "removed_by_quota": removed,
            },
        )
        self.c.bus.publish("snapshot.created", id=snap_id, profile_id=profile_id)
        return snap

    async def list(self, profile_id: str) -> builtins.list[ProfileSnapshot]:
        async with self.c.db.session() as s:
            q = select(ProfileSnapshot).where(ProfileSnapshot.profile_id == profile_id)
            return list((await s.scalars(q.order_by(ProfileSnapshot.created_at.desc()))).all())

    async def get(self, snapshot_id: str) -> ProfileSnapshot:
        async with self.c.db.session() as s:
            snap: ProfileSnapshot | None = await s.get(ProfileSnapshot, snapshot_id)
        if snap is None:
            raise NotFound("snapshot", snapshot_id)
        return snap

    async def verify(self, snapshot_id: str) -> dict[str, Any]:
        snap = await self.get(snapshot_id)
        archive = Path(snap.path)
        if not archive.is_file():
            return {"ok": False, "reason": "archive file is missing"}
        if await asyncio.to_thread(sha256_file, archive) != snap.sha256:
            return {"ok": False, "reason": "archive checksum mismatch"}
        if is_encrypted(snap):  # contents authenticate on restore (AES-GCM), with the passphrase
            return {"ok": True, "files": snap.file_count, "mismatched": [], "encrypted": True}
        sidecar = _sidecar(archive)
        try:
            doc = json.loads(sidecar.read_text(encoding="utf-8"))
            manifest = doc["files"]
            if not isinstance(manifest, dict):
                raise ValueError("files must be an object")
        except (OSError, ValueError, KeyError, TypeError):
            return {"ok": False, "reason": "snapshot manifest is missing or corrupt"}

        def check_members() -> builtins.list[str]:
            import hashlib

            bad = []
            with tarfile.open(archive, "r:gz") as tar:
                seen = set()
                for m in tar.getmembers():
                    if not m.isfile():
                        continue
                    seen.add(m.name)
                    f = tar.extractfile(m)
                    h = hashlib.sha256(f.read() if f else b"").hexdigest()
                    if manifest.get(m.name) != h:
                        bad.append(m.name)
                bad += sorted(set(manifest) - seen)
            return bad

        bad = await asyncio.to_thread(check_members)
        return {"ok": not bad, "files": snap.file_count, "mismatched": bad[:20]}

    async def restore(self, snapshot_id: str, actor: str = "system", passphrase: str | None = None) -> dict[str, Any]:
        snap = await self.get(snapshot_id)
        p = await self.c.profiles.get(snap.profile_id)
        self.c.profiles.require_kept_data(p)
        if p.status in ACTIVE:
            raise Conflict("stop the profile before restoring a snapshot")
        if is_encrypted(snap) and not passphrase:
            raise LdsError("passphrase_required", "this snapshot is encrypted; give its passphrase", status=422)
        check = await self.verify(snapshot_id)
        if not check["ok"]:
            raise LdsError("integrity", f"snapshot failed verification: {check.get('reason') or check['mismatched']}")
        async with self.c.profiles.lock(p.id):
            paths = self.c.profiles.paths(p.id)
            if profile_in_use(paths.lock):
                raise Conflict("profile data is in use by a running browser")
            staging = paths.root / "user-data.restore"
            shutil.rmtree(staging, ignore_errors=True)
            archive = Path(snap.path)
            if is_encrypted(snap):
                manifest: dict[str, str] = {}
            else:
                try:
                    manifest = json.loads(_sidecar(archive).read_text(encoding="utf-8"))["files"]
                except (OSError, ValueError, KeyError, TypeError) as e:
                    raise LdsError("integrity", "snapshot manifest is missing or corrupt") from e
            plain = paths.root / "user-data.restore.tar.gz"
            try:
                if passphrase and is_encrypted(snap):
                    await asyncio.to_thread(decrypt_file, archive, plain, passphrase)
                    archive = plain
                await asyncio.to_thread(
                    extract_tar, archive, staging, max_bytes=50 * snap.size_bytes + (1 << 30), expected=manifest
                )
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            finally:
                plain.unlink(missing_ok=True)
            old = paths.root / "user-data.old"
            shutil.rmtree(old, ignore_errors=True)
            paths.user_data.rename(old)
            staging.rename(paths.user_data)
            await asyncio.to_thread(shutil.rmtree, old, True)
        await self.c.audit.record(
            "snapshot.restore", actor=actor, target_type="profile", target_id=p.id, details={"snapshot": snapshot_id}
        )
        return {"restored": snapshot_id, "profile_id": p.id, "files": snap.file_count}

    async def delete(self, snapshot_id: str, actor: str = "system") -> None:
        snap = await self.get(snapshot_id)
        Path(snap.path).unlink(missing_ok=True)
        _sidecar(Path(snap.path)).unlink(missing_ok=True)
        async with self.c.db.session() as s:
            row = await s.get(ProfileSnapshot, snapshot_id)
            if row is not None:
                await s.delete(row)
                await s.commit()
        await self.c.audit.record(
            "snapshot.delete",
            actor=actor,
            target_type="profile",
            target_id=snap.profile_id,
            details={"snapshot": snapshot_id},
        )

    def backups(self, profile_id: str) -> builtins.list[Path]:
        """Files with this profile's browser data that outlive it: snapshot archives (and their manifests) and
        exported packages (matched by the manifest's source_profile_id, not by the file name alone)."""
        snaps = self.root / profile_id
        files = sorted(snaps.iterdir()) if snaps.is_dir() else []
        exports = self.c.settings.data_dir / "exports"
        for pkg in sorted(exports.glob(f"*-{profile_id[:8]}.ldsprofile")):
            with contextlib.suppress(OSError, ValueError, KeyError, zipfile.BadZipFile), zipfile.ZipFile(pkg) as z:
                if json.loads(z.read("manifest.json")).get("source_profile_id") == profile_id:
                    files.append(pkg)
        return files

    async def profile_backups(self, profile_id: str, *, delete: bool = False, actor: str = "system") -> dict[str, int]:
        """Count a profile's backups; with delete=True (only when asked: they are backups) delete them."""
        files = await asyncio.to_thread(self.backups, profile_id)
        counts = {
            "snapshots": sum(f.name.endswith((".tar.gz", ".tar.gz.enc")) for f in files),
            "exports": sum(f.suffix == ".ldsprofile" for f in files),
        }
        if delete:
            for f in files:
                f.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                (self.root / profile_id).rmdir()
            await self.c.audit.record(
                "profile.backups_delete", actor=actor, target_type="profile", target_id=profile_id, details=counts
            )
        return counts

    async def enforce_quota(self, profile_id: str, keep: str | None = None) -> builtins.list[str]:
        quota = self.c.settings.snapshot_quota_mb * 1024 * 1024
        snaps = await self.list(profile_id)  # newest first
        total, removed = 0, []
        for snap in snaps:
            total += snap.size_bytes
            if total > quota and snap.id != keep:
                await self.delete(snap.id)
                removed.append(snap.id)
        return removed

    async def cleanup(self, profile_id: str, keep_last: int) -> builtins.list[str]:
        removed = []
        for snap in (await self.list(profile_id))[max(0, keep_last) :]:
            await self.delete(snap.id)
            removed.append(snap.id)
        return removed
