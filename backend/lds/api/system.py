from __future__ import annotations

import os
import platform
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Form, Query, UploadFile

from lds import __version__
from lds.api.deps import C, User
from lds.automation.flows import KIND as FLOW_JOB_KIND
from lds.automation.flows import check_run_access
from lds.core.errors import LdsError
from lds.schemas.network import DiagnosticsSettings
from lds.services.capabilities import capability_report

router = APIRouter(tags=["system"])


@router.get("/health")
async def health(c: C) -> dict[str, Any]:
    return {"status": "ok", "version": __version__, "setup_required": not await c.auth.has_users()}


@router.get("/capabilities")
async def capabilities(c: C, _u: User) -> dict[str, Any]:
    return await capability_report(c)


@router.get("/system")
async def system(c: C, _u: User) -> dict[str, Any]:
    profiles, _ = await c.profiles.list(archived=None, limit=100000)
    by_status: dict[str, int] = {}
    for p in profiles:
        by_status[p.status] = by_status.get(p.status, 0) + 1
    extras = {k: await v.summary() for k, v in c.extras.items() if hasattr(v, "summary")}
    extras["network"] = await network_summary(c, [p for p in profiles if p.status == "RUNNING"])
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "data_dir": str(c.settings.data_dir),
        "profiles_total": len(profiles),
        "profiles_by_status": by_status,
        "scheduler": {
            "queued": c.scheduler.queued(),
            "limits": c.scheduler.limits,
            "running": {k: c.scheduler.running(k) for k in c.scheduler.limits},
        },
        "stats": list(c.stats),
        "subsystems": extras,
    }


async def network_summary(c: Any, running: list[Any]) -> dict[str, Any]:
    """Active tunnels and proxy connections across running profiles (for the dashboard)."""
    from lds.core.errors import LdsError as _E

    out = {"profiles_with_network": 0, "tunnels": 0, "tunnels_down": 0, "proxy_connections": 0, "proxy_failures": 0}
    for p in running:
        if not p.network_id:
            continue
        out["profiles_with_network"] += 1
        if p.isolation == "os" and c.extras.get("isolation") is not None:
            st = await c.extras["isolation"].status(p.id)
            if st.get("kind") in {"wireguard", "openvpn"}:
                out["tunnels"] += 1
                out["tunnels_down"] += 0 if st.get("tunnel_up") else 1
        try:
            gw = (await c.browsers.runtime_status(p.id)).get("gateway") or {}
        except _E:
            continue
        out["proxy_connections"] += int(gw.get("active", 0))
        out["proxy_failures"] += int(gw.get("failed", 0))
    return out


@router.get("/events")
async def events(
    c: C, _u: User, limit: int = Query(100, le=1000), before_id: int | None = None
) -> list[dict[str, Any]]:
    rows = await c.audit.list(limit, before_id)
    return [
        {
            "id": e.id,
            "ts": e.ts,
            "actor": e.actor,
            "action": e.action,
            "target_type": e.target_type,
            "target_id": e.target_id,
            "outcome": e.outcome,
            "correlation_id": e.correlation_id,
            "details": e.details,
        }
        for e in rows
    ]


@router.get("/diagnostics")
async def diagnostics(c: C, _u: User) -> dict[str, Any]:
    report: dict[str, Any] = await c.extras["diagnostics"].doctor()
    rep = await c.extras["diagnostics"].save("doctor", None, None, report["status"], report)
    report["report_id"] = rep.id
    return report


@router.get("/diagnostics/reports")
async def reports(c: C, _u: User, kind: str | None = None, target_id: str | None = None) -> list[dict[str, Any]]:
    rows = await c.extras["diagnostics"].list(kind, target_id)
    return [
        {
            "id": r.id,
            "kind": r.kind,
            "target_type": r.target_type,
            "target_id": r.target_id,
            "status": r.status,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.get("/diagnostics/reports/{report_id}")
async def report(report_id: str, c: C, _u: User) -> dict[str, Any]:
    from lds.core.errors import NotFound
    from lds.models.orm import DiagnosticReport

    async with c.db.session() as s:
        r = await s.get(DiagnosticReport, report_id)
    if r is None:
        raise NotFound("report", report_id)
    return {
        "id": r.id,
        "kind": r.kind,
        "target_type": r.target_type,
        "target_id": r.target_id,
        "status": r.status,
        "created_at": r.created_at,
        "data": r.data,
    }


@router.get("/browser-builds")
async def builds(c: C, _u: User) -> list[dict[str, Any]]:
    return [
        {
            "id": b.id,
            "name": b.name,
            "path": b.path,
            "version": b.version,
            "major": b.major,
            "source": b.source,
            "available": b.available,
            "lds_patch": b.lds_patch,
            "sha256": b.sha256,
        }
        for b in await c.browsers.list_builds()
    ]


@router.post("/browser-builds/refresh")
async def refresh_builds(c: C, _u: User) -> list[dict[str, Any]]:
    await c.browsers.refresh_builds()
    return await builds(c, _u)


async def _save_upload(file: UploadFile, dest_dir: Path) -> Path:
    import tempfile

    fd, name = tempfile.mkstemp(prefix="lds-upload-", dir=dest_dir)
    with os.fdopen(fd, "wb") as out:
        while chunk := await file.read(1 << 20):
            out.write(chunk)
    return Path(name)


@router.get("/settings/diagnostics")
async def get_diagnostics_settings(c: C, _u: User) -> dict[str, Any]:
    """Endpoints used by network checks; `geoip` describes the configured MaxMind DB file."""
    from lds.services import diag_settings

    d = await diag_settings.load(c)
    return {**d.model_dump(), "geoip": _geoip_info(d.geoip_db), "geoip_asn": _geoip_info(d.geoip_asn_db, asn=True)}


@router.put("/settings/diagnostics")
async def put_diagnostics_settings(body: DiagnosticsSettings, c: C, u: User) -> dict[str, Any]:
    from lds.services import diag_settings

    if body.geoip_db:
        from lds.network.geoip import describe

        describe(Path(body.geoip_db))  # refuses a missing or non-MaxMind file before it is saved
    if body.geoip_asn_db:
        from lds.network.geoip import describe_asn

        describe_asn(Path(body.geoip_asn_db))  # and a City database given as the AS one
    await diag_settings.save(c, body)
    await c.audit.record("settings.diagnostics", actor=u.name, target_type="settings", target_id="diagnostics")
    return {
        **body.model_dump(),
        "geoip": _geoip_info(body.geoip_db),
        "geoip_asn": _geoip_info(body.geoip_asn_db, asn=True),
    }


@router.post("/settings/diagnostics/geoip", status_code=201)
async def upload_geoip(c: C, u: User, file: UploadFile, asn: bool = False) -> dict[str, Any]:
    """Upload a MaxMind DB (.mmdb, e.g. GeoLite2-City; `asn=true`: GeoLite2-ASN) into the data directory and use it."""
    import re

    from lds.network.geoip import describe, describe_asn, forget
    from lds.services import diag_settings

    dest_dir = c.settings.data_dir / "geoip"
    dest_dir.mkdir(mode=0o700, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(file.filename or "geoip.mmdb").name)[:80]
    dest = dest_dir / (name if name.endswith(".mmdb") else f"{name}.mmdb")
    d = await diag_settings.load(c)
    if str(dest) == (d.geoip_db if asn else d.geoip_asn_db):  # the other slot's file: never overwritten
        other = "City" if asn else "AS"
        raise LdsError("geoip_name_taken", f"{dest.name} is the configured {other} database", status=409)
    tmp = await _save_upload(file, dest_dir)
    try:  # checked before it replaces anything: a refused file never touches the configured database
        info = {**(describe_asn(tmp) if asn else describe(tmp)), "path": str(dest)}
    except LdsError:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        forget(tmp)
    tmp.replace(dest)
    await diag_settings.save(c, d.model_copy(update={"geoip_asn_db" if asn else "geoip_db": str(dest)}))
    await c.audit.record("settings.geoip_upload", actor=u.name, target_type="settings", target_id=dest.name)
    return info


def _geoip_info(path: str, asn: bool = False) -> dict[str, Any] | None:
    if not path:
        return None
    from lds.network.geoip import describe, describe_asn

    try:
        return describe_asn(Path(path)) if asn else describe(Path(path))
    except LdsError as e:
        return {"path": path, "error": e.message}


@router.post("/browser-builds/import", status_code=201)
async def import_build(
    c: C,
    u: User,
    file: UploadFile,
    sha256: str = Form(...),
    name: str | None = Form(None),
    signature: str | None = Form(None),
    public_key: str | None = Form(None),
) -> dict[str, Any]:
    """Register a Chromium build from a zip/tar archive; the SHA-256 (and optional Ed25519 signature) must match."""
    importer = c.extras["runtime_imports"]
    tmp = await _save_upload(file, importer.browsers_dir)
    try:
        build = await importer.import_browser(
            tmp, sha256, name=name, signature=signature or None, public_key=public_key or None, actor=u.name
        )
    finally:
        tmp.unlink(missing_ok=True)
    return {
        "id": build.id,
        "name": build.name,
        "path": build.path,
        "version": build.version,
        "sha256": build.sha256,
        "lds_patch": build.lds_patch,
    }


@router.delete("/browser-builds/{build_id}")
async def delete_build(build_id: str, c: C, u: User) -> dict[str, bool]:
    await c.extras["runtime_imports"].delete_browser(build_id, u.name)
    return {"ok": True}


@router.post("/devices/images/import", status_code=201)
async def import_system_image(
    c: C,
    u: User,
    file: UploadFile,
    sha256: str = Form(...),
    signature: str | None = Form(None),
    public_key: str | None = Form(None),
) -> dict[str, Any]:
    importer = c.extras["runtime_imports"]
    tmp = await _save_upload(file, c.settings.data_dir)
    try:
        result: dict[str, Any] = await importer.import_system_image(
            tmp, sha256, signature=signature or None, public_key=public_key or None, actor=u.name
        )
    finally:
        tmp.unlink(missing_ok=True)
    return result


@router.get("/jobs")
async def jobs(c: C, _u: User, status: str | None = None, limit: int = Query(100, le=1000)) -> list[dict[str, Any]]:
    return [job_out(j) for j in await c.jobs.list(limit, status)]


@router.get("/jobs/{job_id}")
async def job(job_id: str, c: C, u: User) -> dict[str, Any]:
    existing = await c.jobs.get(job_id)
    await check_run_access(c, existing, full=u.scope == "full")
    return job_out(existing)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, c: C, u: User) -> dict[str, Any]:
    await check_run_access(c, await c.jobs.get(job_id), full=u.scope == "full")
    return job_out(await c.jobs.cancel(job_id))


def job_out(j: Any) -> dict[str, Any]:
    return {
        "id": j.id,
        "kind": j.kind,
        "status": j.status,
        "progress": j.progress,
        "message": j.message,
        "params": (
            {k: j.params[k] for k in ("flow_id", "profile_id", "start_at", "only") if k in j.params}
            if j.kind == FLOW_JOB_KIND
            else j.params
        ),
        "result": j.result,
        "error": j.error,
        "correlation_id": j.correlation_id,
        "created_at": j.created_at,
        "started_at": j.started_at,
        "finished_at": j.finished_at,
    }
