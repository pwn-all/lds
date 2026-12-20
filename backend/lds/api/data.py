"""Snapshots, profile packages (export/import) and config-file imports."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Form, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from lds.api.deps import C, User
from lds.core.errors import LdsError, NotFound
from lds.core.paths import safe_join
from lds.services import browser_import
from lds.services.snapshots import is_encrypted

router = APIRouter(tags=["data"])
MAX_UPLOAD = 8 * 1024 * 1024 * 1024


class SnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=500)
    stop_if_running: bool = False
    passphrase: str | None = Field(default=None, min_length=8, max_length=256)  # encrypts the archive


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passphrase: str | None = Field(default=None, max_length=256)


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_user_data: bool = False
    include_network: bool = True
    passphrase: str | None = Field(default=None, min_length=8, max_length=256)


def snap_out(s: Any) -> dict[str, Any]:
    return {
        "id": s.id,
        "profile_id": s.profile_id,
        "created_at": s.created_at,
        "size_bytes": s.size_bytes,
        "sha256": s.sha256,
        "file_count": s.file_count,
        "note": s.note,
        "encrypted": is_encrypted(s),
    }


@router.post("/profiles/{profile_id}/snapshot", status_code=201)
async def create_snapshot(profile_id: str, body: SnapshotRequest, c: C, u: User) -> dict[str, Any]:
    snap = await c.extras["snapshots"].create(
        profile_id, body.note, stop_if_running=body.stop_if_running, passphrase=body.passphrase, actor=u.name
    )
    return snap_out(snap)


@router.get("/profiles/{profile_id}/snapshots")
async def list_snapshots(profile_id: str, c: C, _u: User) -> list[dict[str, Any]]:
    return [snap_out(s) for s in await c.extras["snapshots"].list(profile_id)]


@router.post("/profiles/{profile_id}/snapshots/cleanup")
async def cleanup_snapshots(profile_id: str, c: C, u: User, keep: int = 5) -> dict[str, Any]:
    removed = await c.extras["snapshots"].cleanup(profile_id, max(0, keep))
    await c.audit.record(
        "snapshot.cleanup",
        actor=u.name,
        target_type="profile",
        target_id=profile_id,
        details={"removed": len(removed), "keep": keep},
    )
    return {"removed": removed}


@router.post("/snapshots/{snapshot_id}/verify")
async def verify_snapshot(snapshot_id: str, c: C, _u: User) -> dict[str, Any]:
    result: dict[str, Any] = await c.extras["snapshots"].verify(snapshot_id)
    return result


@router.post("/snapshots/{snapshot_id}/restore")
async def restore_snapshot(snapshot_id: str, c: C, u: User, body: RestoreRequest | None = None) -> dict[str, Any]:
    passphrase = body.passphrase if body else None
    result: dict[str, Any] = await c.extras["snapshots"].restore(snapshot_id, u.name, passphrase=passphrase)
    return result


@router.delete("/snapshots/{snapshot_id}")
async def delete_snapshot(snapshot_id: str, c: C, u: User) -> dict[str, bool]:
    await c.extras["snapshots"].delete(snapshot_id, u.name)
    return {"ok": True}


@router.get("/snapshots/{snapshot_id}/download")
async def download_snapshot(snapshot_id: str, c: C, _u: User) -> FileResponse:
    snap = await c.extras["snapshots"].get(snapshot_id)
    if not Path(snap.path).is_file():
        raise NotFound("snapshot archive", snapshot_id)
    if is_encrypted(snap):
        return FileResponse(
            snap.path, media_type="application/octet-stream", filename=f"snapshot-{snapshot_id[:8]}.tar.gz.enc"
        )
    return FileResponse(snap.path, media_type="application/gzip", filename=f"snapshot-{snapshot_id[:8]}.tar.gz")


@router.post("/profiles/{profile_id}/export")
async def export_profile(profile_id: str, body: ExportRequest, c: C, u: User) -> dict[str, Any]:
    path = await c.extras["packages"].export_profile(
        profile_id,
        include_user_data=body.include_user_data,
        passphrase=body.passphrase,
        include_network=body.include_network,
        actor=u.name,
    )
    return {"file": path.name, "size_bytes": path.stat().st_size, "download": f"api/v1/exports/{path.name}"}


@router.get("/exports")
async def list_exports(c: C, _u: User) -> list[dict[str, Any]]:
    d = c.extras["packages"].exports
    return [
        {"file": p.name, "size_bytes": p.stat().st_size, "modified": p.stat().st_mtime}
        for p in sorted(d.glob("*.ldsprofile"), key=lambda p: p.stat().st_mtime, reverse=True)
    ]


@router.get("/exports/{name}")
async def download_export(name: str, c: C, _u: User) -> FileResponse:
    path = safe_join(c.extras["packages"].exports, name)
    if not path.is_file() or path.suffix != ".ldsprofile":
        raise LdsError("not_found", "no such export", status=404)
    return FileResponse(path, media_type="application/zip", filename=path.name)


@router.get("/profiles/{profile_id}/cookies")
async def export_cookies(profile_id: str, c: C, u: User, format: str = "json") -> Response:
    """The running profile's cookies as a file (JSON or Netscape cookies.txt). NOT encrypted."""
    from lds.services.cookies import WARNING

    text, count = await c.extras["cookies"].export(profile_id, format, u.name)
    p = await c.profiles.get(profile_id)
    name = f"cookies-{re.sub(r'[^A-Za-z0-9_.-]+', '_', p.name)[:60]}-{profile_id[:8]}"  # ASCII: a header value
    return Response(
        text,
        media_type="application/json" if format == "json" else "text/plain",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.{"json" if format == "json" else "txt"}"',
            "Cache-Control": "no-store",
            "X-LDS-Cookies": str(count),
            "X-LDS-Warning": WARNING,
        },
    )


@router.post("/profiles/{profile_id}/cookies/import")
async def import_cookies(
    profile_id: str, c: C, u: User, file: UploadFile, dry_run: bool = Form(False)
) -> dict[str, Any]:
    """Preview (dry_run) or set a JSON / Netscape cookie file's cookies in the running profile."""
    from lds.services.cookies import MAX_FILE

    data = await _read_limited(file, MAX_FILE)
    result: dict[str, Any] = await c.extras["cookies"].import_file(profile_id, data, dry_run=dry_run, actor=u.name)
    return result


async def _read_limited(file: UploadFile, limit: int) -> bytes:
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise LdsError("too_large", f"upload larger than {limit // (1 << 20)} MiB", status=413)
    return data


@router.post("/imports/package")
async def import_package(
    c: C,
    u: User,
    file: UploadFile,
    mode: str = Form("new"),
    passphrase: str | None = Form(None),
    target_profile_id: str | None = Form(None),
    sync_revision: str | None = Form(None, max_length=64),
) -> dict[str, Any]:
    data = await _read_limited(file, MAX_UPLOAD)
    result: dict[str, Any] = await c.extras["packages"].import_package(
        data,
        mode=mode,
        passphrase=passphrase or None,
        target_profile_id=target_profile_id or None,
        sync_revision=sync_revision,
        actor=u.name,
    )
    return result


@router.post("/imports/profiles")
async def import_profiles(c: C, u: User, file: UploadFile, dry_run: bool = Form(False)) -> dict[str, Any]:
    data = await _read_limited(file, 2 * 1024 * 1024)
    result: dict[str, Any] = await c.extras["packages"].import_profiles_file(
        file.filename or "profiles.json", data, dry_run=dry_run, actor=u.name
    )
    return result


@router.post("/imports/browser", status_code=201)
async def import_browser_profile(
    c: C,
    u: User,
    source: Annotated[browser_import.BrowserSource, Form()],
    name: Annotated[str, Form(min_length=1, max_length=128)],
    bookmarks: UploadFile | None = None,
    preferences: UploadFile | None = None,
) -> dict[str, Any]:
    limit = browser_import.MAX_BROWSER_FILE
    body, data, imported = browser_import.prepare(
        name,
        await _read_limited(bookmarks, limit) if bookmarks else None,
        await _read_limited(preferences, limit) if preferences else None,
    )
    profile = await c.profiles.create(body, u.name, new_defaults=True, bookmarks=data)
    await c.audit.record(
        "browser.import",
        actor=u.name,
        target_type="profile",
        target_id=profile.id,
        details={"source": source, **imported},
    )
    return {"profile_id": profile.id, **imported}
