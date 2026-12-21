"""Device Lab API: devices, snapshots, lab (configuration) profiles, validation, comparison, import/export, font
library, LAN capture and its inbox, capture page and capability matrix."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Form, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import Field, TypeAdapter, ValidationError

from lds.api.data import _read_limited
from lds.api.deps import C, User
from lds.core.errors import LdsError
from lds.devicelab import fonts as lab_fonts
from lds.devicelab import open_fonts
from lds.devicelab.capabilities import matrix
from lds.devicelab.fonts import MAX_FONT
from lds.devicelab.portability import MAX_UPLOAD, Decision
from lds.devicelab.registry import changed, snapshot_out
from lds.devicelab.schemas import (
    BundleRequest,
    DeviceCreate,
    DeviceOut,
    DeviceSnapshotDoc,
    DeviceUpdate,
    LabProfileCreate,
    LabProfileOut,
    LabProfileUpdate,
    LanCaptureStart,
    SnapshotCreate,
    SnapshotOut,
    ValidationReport,
)
from lds.devicelab.validator import validate_snapshot
from lds.schemas.environment import Strict

router = APIRouter(prefix="/device-lab", tags=["device-lab"])
_DECISIONS = TypeAdapter(dict[str, Decision])


class NoteBody(Strict):
    note: str = Field(max_length=4000)


def lab(c: Any) -> Any:
    m = c.extras.get("device_lab")
    if m is None:
        raise LdsError("unavailable", "the Device Lab is not available", status=503)
    return m


def page(items: list[Any]) -> dict[str, Any]:
    return {"items": items, "total": len(items)}


@router.get("/capabilities")
async def capabilities(c: C, _u: User) -> dict[str, Any]:
    return matrix(await lab(c).host_info())


# ---- devices -------------------------------------------------------------------------------------------------------
@router.get("/devices")
async def list_devices(c: C, _u: User, archived: bool = False) -> dict[str, Any]:
    """archived=true also lists archived devices."""
    return page(await lab(c).registry.list_devices(archived))


@router.post("/devices", status_code=201)
async def create_device(body: DeviceCreate, c: C, u: User) -> DeviceOut:
    row = await lab(c).registry.create_device(body, u.name)
    out: DeviceOut = await lab(c).registry.device_out(row.id)
    return out


@router.get("/devices/{device_id}")
async def get_device(device_id: str, c: C, _u: User) -> DeviceOut:
    out: DeviceOut = await lab(c).registry.device_out(device_id)
    return out


@router.patch("/devices/{device_id}")
async def update_device(device_id: str, body: DeviceUpdate, c: C, u: User) -> DeviceOut:
    await lab(c).registry.update_device(device_id, body, u.name)
    out: DeviceOut = await lab(c).registry.device_out(device_id)
    return out


@router.delete("/devices/{device_id}")
async def delete_device(device_id: str, c: C, u: User) -> dict[str, bool]:
    await lab(c).registry.delete_device(device_id, u.name)
    return {"ok": True}


# ---- snapshots (immutable: only the note changes) ------------------------------------------------------------------
@router.get("/snapshots")
async def list_snapshots(c: C, _u: User, device_id: str | None = None) -> dict[str, Any]:
    return page(await lab(c).registry.list_snapshots(device_id))


@router.post("/snapshots", status_code=201)
async def create_snapshot(body: SnapshotCreate, c: C, u: User) -> SnapshotOut:
    return snapshot_out(await lab(c).registry.create_snapshot(body, u.name), with_data=True)


@router.get("/snapshots/{snapshot_id}")
async def get_snapshot(snapshot_id: str, c: C, _u: User) -> SnapshotOut:
    return snapshot_out(await lab(c).registry.get_snapshot(snapshot_id), with_data=True)


@router.patch("/snapshots/{snapshot_id}")
async def set_snapshot_note(snapshot_id: str, body: NoteBody, c: C, u: User) -> SnapshotOut:
    return snapshot_out(await lab(c).registry.set_note(snapshot_id, body.note, u.name))


@router.delete("/snapshots/{snapshot_id}")
async def delete_snapshot(snapshot_id: str, c: C, u: User) -> dict[str, bool]:
    await lab(c).registry.delete_snapshot(snapshot_id, u.name)
    return {"ok": True}


@router.get("/snapshots/{snapshot_id}/observations")
async def snapshot_observations(snapshot_id: str, c: C, _u: User) -> dict[str, Any]:
    data = (await lab(c).registry.get_snapshot(snapshot_id)).data
    return {**page(data.get("observations", [])), "errors": data.get("errors", [])}


@router.post("/snapshots/{snapshot_id}/validate")
async def revalidate_snapshot(snapshot_id: str, c: C, u: User) -> SnapshotOut:
    return snapshot_out(await lab(c).registry.revalidate(snapshot_id, u.name))


@router.post("/validate")
async def validate_document(body: dict[str, Any], _u: User) -> ValidationReport:
    """Validate a document that is not saved (structure errors become issues, not a 422)."""
    return validate_snapshot(body)


@router.get("/compare")
async def compare(c: C, _u: User, snapshot_ids: str = Query(min_length=1)) -> dict[str, Any]:
    ids = [i for i in snapshot_ids.split(",") if i][:20]
    result: dict[str, Any] = await lab(c).registry.compare(ids)
    return result


# ---- lab profiles --------------------------------------------------------------------------------------------------
@router.get("/profiles")
async def list_profiles(c: C, _u: User, archived: bool = False) -> dict[str, Any]:
    return page(await lab(c).profiles.list(archived))


async def _profile_out(c: Any, row: Any) -> LabProfileOut:
    out: list[LabProfileOut] = await lab(c).profiles.out([row])
    return out[0]


@router.post("/profiles", status_code=201)
async def create_profile(body: LabProfileCreate, c: C, u: User) -> LabProfileOut:
    return await _profile_out(c, await lab(c).profiles.create(body, u.name))


@router.get("/profiles/{profile_id}")
async def get_profile(profile_id: str, c: C, _u: User) -> LabProfileOut:
    return await _profile_out(c, await lab(c).profiles.get(profile_id))


@router.patch("/profiles/{profile_id}")
async def update_profile(profile_id: str, body: LabProfileUpdate, c: C, u: User) -> LabProfileOut:
    return await _profile_out(c, await lab(c).profiles.update(profile_id, body, u.name))


@router.delete("/profiles/{profile_id}")
async def delete_profile(profile_id: str, c: C, u: User) -> dict[str, bool]:
    await lab(c).profiles.delete(profile_id, u.name)
    return {"ok": True}


@router.post("/profiles/{profile_id}/duplicate", status_code=201)
async def duplicate_profile(profile_id: str, c: C, u: User) -> LabProfileOut:
    return await _profile_out(c, await lab(c).profiles.duplicate(profile_id, u.name))


@router.post("/profiles/{profile_id}/validate")
async def revalidate_profile(profile_id: str, c: C, u: User) -> LabProfileOut:
    return await _profile_out(c, await lab(c).profiles.revalidate(profile_id, u.name))


@router.get("/profiles/{profile_id}/resolved")
async def resolved_profile(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    result: dict[str, Any] = await lab(c).profiles.resolved(profile_id)
    return result


@router.post("/profiles/{profile_id}/verify-webkit")
async def verify_webkit(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    """Run a WebKit-engine profile (Safari/iOS) on the real WebKit backend and compare to its device snapshot."""
    result: dict[str, Any] = await lab(c).profiles.webkit_verify(profile_id)
    return result


@router.get("/profiles/{profile_id}/history")
async def profile_history(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    await lab(c).profiles.get(profile_id)
    return page(await lab(c).profiles.history(profile_id))


# ---- import / export -----------------------------------------------------------------------------------------------
def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


@router.get("/export")
async def export(
    c: C, _u: User, kind: Literal["device", "snapshot", "benchmarks", "profile"], id: str = Query(min_length=1)
) -> JSONResponse:
    doc = await lab(c).portability.export(kind, id)
    name = f"lds-{kind}-{re.sub(r'[^A-Za-z0-9-]', '', id[:8])}-{_stamp()}.json"
    return JSONResponse(doc, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/export/bundle")
async def export_bundle(body: BundleRequest, c: C, _u: User) -> Response:
    data = await lab(c).portability.bundle(body)
    name = f"lds-device-lab-{_stamp()}.ldslab"
    return Response(
        data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


@router.post("/import")
async def import_file(
    c: C,
    u: User,
    file: UploadFile,
    mode: str = Form("dry_run"),
    decisions: str = Form("{}"),
    device_id: str | None = Form(None),
) -> dict[str, Any]:
    """Export document, bundle (.ldslab) or capture-page snapshot. decisions: JSON {item id: copy|replace|skip}."""
    try:
        parsed = _DECISIONS.validate_json(decisions or "{}")
    except ValidationError as e:
        raise LdsError("bad_decision", "decisions must map item ids to copy, replace or skip", status=422) from e
    data = await _read_limited(file, MAX_UPLOAD)
    result: dict[str, Any] = await lab(c).portability.import_data(
        data, mode=mode, decisions=parsed, device_id=device_id or None, actor=u.name
    )
    return result


# ---- font library --------------------------------------------------------------------------------------------------
@router.get("/fonts")
async def list_fonts(c: C, _u: User) -> dict[str, Any]:
    fonts = lab(c).fonts
    return {**page(await fonts.list()), "available_families": sorted(await fonts.available_families())}


@router.post("/fonts", status_code=201)
async def upload_font(c: C, u: User, file: UploadFile) -> dict[str, Any]:
    entry: dict[str, Any] = await lab(c).fonts.add(file.filename or "font", await _read_limited(file, MAX_FONT))
    await changed(c, "font", "upload", entry["name"], u.name)
    return entry


class OpenFontSets(Strict):
    sets: list[str] = Field(default_factory=lambda: list(open_fonts.DEFAULT_SETS), min_length=1, max_length=8)


@router.get("/fonts/open")
async def open_font_sets(c: C, _u: User) -> dict[str, Any]:
    """The open font sets LDS can download into the library (lds.devicelab.open_fonts), and how much of each is in."""
    return open_fonts.summary(await lab(c).fonts.hashes())


@router.post("/fonts/open", status_code=202)
async def fetch_open_fonts(body: OpenFontSets, c: C, u: User) -> dict[str, Any]:
    """Download the open fonts of `sets` (default: all) from their official sources into the library: a job."""
    open_fonts.selected(body.sets)  # an unknown set: 422 now, not a failed job
    job = await c.jobs.submit("device_lab.open_fonts", {"sets": body.sets, "actor": u.name})
    return {"job_id": job.id}


class SystemFontImport(Strict):
    snapshot_id: str | None = Field(default=None, max_length=36)
    dry_run: bool = False


@router.post("/fonts/system", status_code=202)
async def import_system_fonts(body: SystemFontImport, c: C, u: User) -> dict[str, Any]:
    """Copy this machine's own font files into the library (a licensed Mac or Windows PC's), only the
    device's files by SHA-256 when a snapshot is named: a job."""
    if body.snapshot_id:
        await lab(c).registry.get_snapshot(body.snapshot_id)  # an unknown snapshot: 404 now, not a failed job
    job = await c.jobs.submit("device_lab.system_fonts", {**body.model_dump(), "actor": u.name})
    return {"job_id": job.id}


@router.post("/fonts/import", status_code=202)
async def import_fonts(
    c: C,
    u: User,
    files: list[UploadFile],
    platform: str = Form(""),
    dry_run: bool = Form(False),
) -> dict[str, Any]:
    """The user's own font files (their licence, their risk), as files and zip/tar archives, into the
    library, each file's platform given (macos, windows, android, linux) or detected (fonts.import_fonts): a job. The
    files wait in <data>/font-imports until it ran."""
    plat = {"mac": "macos"}.get(platform.strip().lower(), platform.strip().lower()) or None
    if plat is not None and plat not in lab_fonts.PLATFORMS:
        raise LdsError("bad_platform", f"{platform!r}: the platform is macos, windows, android or linux", status=422)
    if not files or sum(f.size or 0 for f in files) > lab_fonts.MAX_IMPORT_UPLOAD:
        raise LdsError("too_large", f"one import takes 1 to {MAX_FILES} files of {lab_fonts.MAX_IMPORT_UPLOAD >> 30} "
                       "GiB together; split it", status=413)  # fmt: skip
    staging = await asyncio.to_thread(_staging, c.settings.data_dir / "font-imports", files)
    job = await c.jobs.submit("device_lab.import_fonts", {"staging": str(staging), "platform": plat,
                                                           "dry_run": dry_run, "actor": u.name})  # fmt: skip
    return {"job_id": job.id}


MAX_FILES = 1000  # Starlette's multipart limit; more files go in an archive (the CLI sends a tar)


def _staging(root: Path, files: list[UploadFile]) -> Path:
    """A new directory under `root` with each upload as <n>/<its file name> (a name only: no directory of the client's
    reaches the disk); an earlier import's left behind by a restart older than a day goes."""
    root.mkdir(mode=0o700, exist_ok=True)
    for old in root.iterdir():
        with contextlib.suppress(OSError):
            if old.is_dir() and time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old)
    staging = Path(tempfile.mkdtemp(prefix="import-", dir=root))
    for n, f in enumerate(files):
        name = lab_fonts.safe_name(Path((f.filename or "font").replace("\\", "/")).name)[:120].lstrip(".") or "font"
        (staging / str(n)).mkdir()
        with (staging / str(n) / name).open("wb") as out:
            f.file.seek(0)
            shutil.copyfileobj(f.file, out, 1 << 20)
    return staging


@router.delete("/fonts/{name}")
async def delete_font(name: str, c: C, u: User) -> dict[str, bool]:
    lab(c).fonts.delete(name)
    await changed(c, "font", "delete", name, u.name)
    return {"ok": True}


# ---- LAN capture and inbox -----------------------------------------------------------------------------------------
@router.post("/lan-capture", status_code=201)
async def start_lan_capture(body: LanCaptureStart, c: C, u: User) -> dict[str, Any]:
    status: dict[str, Any] = await lab(c).lan.start(body, u.name)
    return status


@router.get("/lan-capture")
async def lan_capture_status(c: C, _u: User) -> dict[str, Any]:
    status: dict[str, Any] = lab(c).lan.status()
    return status


@router.delete("/lan-capture")
async def stop_lan_capture(c: C, u: User) -> dict[str, bool]:
    await lab(c).lan.stop(actor=u.name)
    return {"ok": True}


@router.get("/inbox")
async def list_inbox(c: C, _u: User) -> dict[str, Any]:
    return page(lab(c).lan.inbox_list())


@router.get("/inbox/{item_id}")
async def get_inbox_item(item_id: str, c: C, _u: User) -> dict[str, Any]:
    item: dict[str, Any] = lab(c).lan.inbox_get(item_id)
    return {**item, "validation": validate_snapshot(DeviceSnapshotDoc.model_validate(item["doc"]))}


@router.delete("/inbox/{item_id}")
async def delete_inbox_item(item_id: str, c: C, u: User) -> dict[str, bool]:
    lab(c).lan.inbox_delete(item_id)
    await changed(c, "inbox", "delete", item_id, u.name)
    return {"ok": True}


@router.get("/capture-page")
async def capture_page(c: C, _u: User) -> FileResponse:
    """The standalone capture page, to open from file:// on another device."""
    path = lab(c).lan.page
    if not path.is_file():
        raise LdsError(
            "web_ui_not_built", "the capture page is not built", status=409, hint="run `npm run build` in frontend/"
        )
    return FileResponse(path, media_type="text/html", filename="lds-capture.html")
