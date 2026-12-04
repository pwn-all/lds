"""Media library: photos, videos and audio files used as camera and microphone sources."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select

from lds.api.deps import C, User
from lds.core.errors import LdsError
from lds.models.orm import Camera, Profile

router = APIRouter(prefix="/media", tags=["media"])


def lib(c: Any) -> Any:
    m = c.extras.get("media")
    if m is None:
        raise LdsError("unavailable", "media library is not available", status=503)
    return m


async def _chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await file.read(1 << 20):
        yield chunk


async def _users(c: Any, path: str) -> list[str]:
    async with c.db.session() as s:
        cams = [cam.name for cam in (await s.scalars(select(Camera))).all() if (cam.source or {}).get("path") == path]
        profs = [
            p.name
            for p in (await s.scalars(select(Profile))).all()
            if path
            in {(p.media or {}).get("microphone_file"), ((p.media or {}).get("microphone_source") or {}).get("path")}
        ]
    return [f"camera {n}" for n in cams] + [f"profile {n}" for n in profs]


@router.get("")
async def list_media(c: C, _u: User) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = await lib(c).list()
    return result


@router.post("", status_code=201)
async def upload_media(c: C, u: User, file: UploadFile) -> dict[str, Any]:
    entry: dict[str, Any] = await lib(c).save(file.filename or "media", _chunks(file))
    await c.audit.record("media.upload", actor=u.name, target_type="media", target_id=entry["name"])
    return entry


@router.put("/{name}")
async def replace_media(name: str, c: C, u: User, file: UploadFile) -> dict[str, Any]:
    """New content under the same name: running cameras and microphones using it switch to it."""
    entry: dict[str, Any] = await lib(c).save(file.filename or name, _chunks(file), replace=name)
    await c.audit.record("media.replace", actor=u.name, target_type="media", target_id=name)
    cams = c.extras.get("cameras")
    if cams is not None:
        entry["applied_to"] = await cams.source_changed(entry["path"])
    return entry


@router.get("/{name}")
async def get_media(name: str, c: C, _u: User) -> FileResponse:
    return FileResponse(lib(c).path(name))


@router.delete("/{name}")
async def delete_media(name: str, c: C, u: User) -> dict[str, bool]:
    m = lib(c)
    m.delete(name, await _users(c, str(m.path(name))))
    await c.audit.record("media.delete", actor=u.name, target_type="media", target_id=name)
    return {"ok": True}
