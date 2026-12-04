"""REST endpoints for saved automation flows, run artifacts and WASM modules."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import FileResponse

from lds.api.deps import C, User
from lds.automation import flows, wasm
from lds.core.errors import LdsError
from lds.schemas.automation import MODULE_NAME, FlowBody, FlowOut, FlowRun

router = APIRouter(prefix="/automation", tags=["automation"])


@router.get("/flows")
async def list_flows(c: C, _u: User) -> list[FlowOut]:
    return await flows.list_flows(c)


@router.post("/flows", status_code=201)
async def create_flow(body: FlowBody, c: C, u: User) -> FlowOut:
    return await flows.save(c, body, u.name)


@router.get("/flows/{flow_id}")
async def get_flow(flow_id: str, c: C, _u: User) -> FlowOut:
    return flows.out(await flows.get_flow(c, flow_id))


@router.put("/flows/{flow_id}")
async def update_flow(flow_id: str, body: FlowBody, c: C, u: User) -> FlowOut:
    return await flows.save(c, body, u.name, flow_id)


@router.delete("/flows/{flow_id}", status_code=204)
async def delete_flow(flow_id: str, c: C, u: User) -> None:
    await flows.delete(c, flow_id, u.name)


@router.post("/flows/{flow_id}/run", status_code=202)
async def run_flow(flow_id: str, body: FlowRun, c: C, u: User, request: Request) -> dict[str, Any]:
    """Queue an automation.flow job after checking the profile has Automation enabled."""
    job = await flows.submit(c, flow_id, body, u.name, request.state.correlation_id, allow_secrets=u.scope == "full")
    return {"job_id": job.id}


@router.get("/runs/{job_id}/{file}")
async def run_file(job_id: str, file: str, c: C, u: User) -> FileResponse:
    await flows.check_run_access(c, await c.jobs.get(job_id), full=u.scope == "full", require_flow=True)
    return FileResponse(flows.run_file(c, job_id, file), media_type="image/jpeg")


@router.get("/modules")
async def list_modules(c: C, _u: User) -> dict[str, Any]:
    return {"modules": wasm.list_modules(c), "unavailable": wasm.unavailable() or None, "limits": vars(wasm.LIMITS)}


@router.post("/modules", status_code=201)
async def upload_module(
    c: C, u: User, file: UploadFile, name: str | None = Form(None, pattern=MODULE_NAME)
) -> dict[str, Any]:
    """multipart: file (a .wasm, at most 16 MiB) and name (default: the file's name in lower case)."""
    limit = wasm.LIMITS.module_bytes
    if why := wasm.unavailable():
        raise LdsError("wasm_unavailable", why, status=503, hint=wasm.EXTRA)
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise LdsError("too_large", f"a module is at most {limit >> 20} MiB", status=413)
    name = name or re.sub(r"[^a-z0-9_-]+", "-", (file.filename or "module").lower().removesuffix(".wasm")).strip("-_")
    if not re.fullmatch(MODULE_NAME, name):
        raise LdsError("bad_name", f"a module name is {MODULE_NAME}", status=422)
    await asyncio.to_thread(wasm.compile_module, data)
    doc = wasm.save_module(c, name, data, u.name)
    await c.audit.record(
        "module.upload",
        actor=u.name,
        target_type="module",
        target_id=name,
        details={"sha256": doc["sha256"], "size": doc["size"]},
    )
    return doc


@router.delete("/modules/{name}", status_code=204)
async def delete_module(name: str, c: C, u: User) -> None:
    wasm.delete_module(c, name)
    await c.audit.record("module.delete", actor=u.name, target_type="module", target_id=name)
