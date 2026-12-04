from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Form, Query, UploadFile

from lds.api.deps import C, User
from lds.core.errors import LdsError
from lds.models.orm import Profile
from lds.network import settings as net_settings
from lds.network.manager import NetworkManager
from lds.schemas.network import (
    NetworkBody,
    NetworkCheckRequest,
    NetworkOut,
    NetworkSettings,
    NetworkTestRequest,
    ProxyImportRequest,
)
from lds.services import diag_settings

router = APIRouter(prefix="/networks", tags=["networks"])


def _out(n: Any) -> NetworkOut:
    """Compatibility comes from the kind: every network gets today's notes and warnings."""
    compat = NetworkManager.compatibility(n.kind)
    return NetworkOut.model_validate(n).model_copy(
        update={
            "compatibility": compat,
            "validation_state": "warning" if compat["warnings"] else n.validation_state,
        }
    )


def _kill_switch_on(body: NetworkBody) -> None:
    if not body.kill_switch:
        raise LdsError(
            "kill_switch_always_on",
            "the kill switch cannot be turned off: a profile never reaches the internet around its network (OS "
            "isolation: the namespace has no other route; proxy mode: the gateway never connects directly)",
            status=422,
            hint="leave kill_switch out (or true)",
        )


@router.get("")
async def list_networks(c: C, _u: User) -> list[NetworkOut]:
    return [_out(n) for n in await c.networks.list()]


@router.get("/settings")
async def get_network_settings(c: C, _u: User) -> NetworkSettings:
    return await net_settings.load(c.db)


@router.put("/settings")
async def put_network_settings(body: NetworkSettings, c: C, u: User) -> NetworkSettings:
    await net_settings.save(c.db, body)
    await c.audit.record("settings.network", actor=u.name, target_type="settings", target_id="network")
    return body


@router.get("/blocklists")
async def list_blocklists(c: C, _u: User) -> list[dict[str, Any]]:
    return await net_settings.blocklists(c.db)


@router.post("/blocklists", status_code=201)
async def import_blocklist(c: C, u: User, file: UploadFile, name: str | None = Form(None)) -> dict[str, Any]:
    """A hosts file or a plain domain list; profiles with tracker blocking use it from their next start."""
    data = await file.read(net_settings.MAX_LIST_FILE + 1)
    item = await net_settings.import_blocklist(c.db, c.settings.data_dir, file.filename or "blocklist", data, name)
    await c.audit.record("blocklist.import", actor=u.name, target_type="blocklist", target_id=item["id"])
    await _revalidate(c, lambda p: (p.environment or {}).get("block_trackers"))
    return item


@router.delete("/blocklists/{list_id}")
async def delete_blocklist(list_id: str, c: C, u: User) -> dict[str, bool]:
    await net_settings.delete_blocklist(c.db, c.settings.data_dir, list_id)
    await c.audit.record("blocklist.delete", actor=u.name, target_type="blocklist", target_id=list_id)
    await _revalidate(c, lambda p: (p.environment or {}).get("block_trackers"))
    return {"ok": True}


async def _revalidate(c: Any, which: Callable[[Profile], Any]) -> None:
    """Profile reports depend on the block lists (tracker blocking) and on their network (kind, SOCKS4 warning)."""
    profiles, _ = await c.profiles.list(archived=None, limit=100000)
    for p in profiles:
        if which(p):
            await c.profiles.revalidate(p.id)


async def _with_defaults(req: NetworkTestRequest, c: Any) -> tuple[NetworkTestRequest, Path | None, Path | None]:
    """Endpoints the user chose in Settings → Diagnostics fill the ones a request leaves out; the local GeoIP City
    and ASN databases."""
    d = await diag_settings.load(c)
    filled = req.model_copy(
        update={
            "ip_echo_url": req.ip_echo_url or d.ip_echo_url or None,
            "ip_echo_field": req.ip_echo_field or d.ip_echo_field or None,
            "stun_server": req.stun_server or d.stun_server or None,
            "quic_probe": req.quic_probe or d.quic_probe or None,
            "geo_url": req.geo_url or d.geo_url or None,
            "ping_url": req.ping_url or d.ping_url or None,
        }
    )
    return filled, Path(d.geoip_db) if d.geoip_db else None, Path(d.geoip_asn_db) if d.geoip_asn_db else None


async def _check_before_save(
    c: Any, body: NetworkBody, network_id: str | None, force: bool, geo_url: str | None, stun_server: str | None
) -> dict[str, Any]:
    req, geoip, asn = await _with_defaults(NetworkTestRequest(geo_url=geo_url, stun_server=stun_server), c)
    report: dict[str, Any] = await c.networks.check(body, req, network_id, geoip, asn)
    if not report["summary"]["valid"] and not force:
        raise LdsError(
            "network_check_failed",
            "the network did not pass the check: " + ", ".join(report["summary"]["failed"] or ["no check succeeded"]),
            status=422,
            hint="fix the settings, or save anyway with force=true",
            details={"report": report},
        )
    return report


@router.post("/check")
async def check_network(body: NetworkCheckRequest, c: C, _u: User) -> dict[str, Any]:
    """Check a configuration before saving it: reachability and ping, credentials, exit IP and location, UDP."""
    _kill_switch_on(body.network)
    req, geoip, asn = await _with_defaults(NetworkTestRequest(**body.model_dump(exclude={"network", "network_id"})), c)
    return await c.networks.check(body.network, req, body.network_id, geoip, asn)


@router.post("", status_code=201)
async def create_network(
    body: NetworkBody,
    c: C,
    u: User,
    check: bool = False,
    force: bool = False,
    geo_url: str | None = None,
    stun_server: str | None = None,
) -> NetworkOut:
    """`check=true` runs the network check first and refuses a network that fails it unless `force=true`."""
    _kill_switch_on(body)
    report = await _check_before_save(c, body, None, force, geo_url, stun_server) if check else None
    n = await c.networks.create(body, u.name)
    if report is not None:
        n = await c.networks.store_test(n.id, report, "save")
    return _out(n)


@router.post("/import", status_code=201)
async def import_network(
    c: C, u: User, file: UploadFile, name: str | None = Form(None), dry_run: bool = Form(False)
) -> dict[str, Any]:
    from lds.importers.network_files import MAX_FILE, import_network_file

    data = await file.read(MAX_FILE + 1)
    return await import_network_file(c.networks, file.filename or "config", data, name, u.name, dry_run=dry_run)


@router.post("/import-proxies")
async def import_proxies(body: ProxyImportRequest, c: C, u: User) -> dict[str, Any]:
    """Bulk proxy import from lines: preview with an error per line (dry_run, the default), then create the valid ones.
    Passwords go to the secret store and are never returned."""
    from lds.importers.proxy_list import import_proxies as run

    return await run(c.networks, body.text, body.kind, body.name_prefix, u.name, dry_run=body.dry_run)


@router.post("/host-exit/test")
async def test_host_exit(body: NetworkTestRequest, c: C, _u: User) -> dict[str, Any]:
    """Check this machine's own exit (direct, what a profile without a network uses): exit IP, location and timezone,
    AS. Profiles without a network and with the timezone source "network" take its zone."""
    req, geoip, asn = await _with_defaults(body, c)
    report = await c.networks.test_host(req, geoip, asn)
    profiles, _ = await c.profiles.list(archived=None, limit=100000)
    for p in profiles:
        if p.network_id is None:
            await c.profiles.revalidate(p.id)
    return report


@router.get("/host-exit/checks")
async def host_exit_checks(c: C, _u: User, limit: int = Query(20, ge=1, le=50)) -> list[dict[str, Any]]:
    return [_check_out(r) for r in await c.networks.history(None, limit)]


@router.get("/{network_id}")
async def get_network(network_id: str, c: C, _u: User) -> NetworkOut:
    return _out(await c.networks.get(network_id))


@router.put("/{network_id}")
async def update_network(
    network_id: str,
    body: NetworkBody,
    c: C,
    u: User,
    check: bool = False,
    force: bool = False,
    geo_url: str | None = None,
    stun_server: str | None = None,
) -> NetworkOut:
    _kill_switch_on(body)
    report = await _check_before_save(c, body, network_id, force, geo_url, stun_server) if check else None
    n = await c.networks.update(network_id, body, u.name)
    if report is not None:
        n = await c.networks.store_test(n.id, report, "save")
    await _revalidate(c, lambda p: p.network_id == network_id)
    return _out(n)


@router.delete("/{network_id}")
async def delete_network(network_id: str, c: C, u: User) -> dict[str, bool]:
    await c.networks.delete(network_id, u.name)
    return {"ok": True}


@router.post("/{network_id}/test")
async def test_network(network_id: str, body: NetworkTestRequest, c: C, u: User) -> dict[str, Any]:
    req, geoip, asn = await _with_defaults(body, c)
    report: dict[str, Any] = await c.networks.test(network_id, req, u.name, geoip, asn)
    await _revalidate(c, lambda p: p.network_id == network_id)  # the exit's zone feeds their timezone checks
    return report


def _check_out(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "network_id": row.network_id,
        "trigger": row.trigger,
        "status": row.status,
        "created_at": row.created_at,
        "report": row.report,
    }


@router.get("/{network_id}/checks")
async def network_checks(network_id: str, c: C, _u: User, limit: int = Query(20, ge=1, le=50)) -> list[dict[str, Any]]:
    """The network's check history, newest first: manual tests, checks on save and checks on start."""
    await c.networks.get(network_id)
    return [_check_out(r) for r in await c.networks.history(network_id, limit)]


@router.get("/{network_id}/status")
async def network_status(network_id: str, c: C, _u: User) -> dict[str, Any]:
    n = await c.networks.get(network_id)
    users, _ = await c.profiles.list(archived=None, limit=100000)
    active = [p.id for p in users if p.network_id == network_id and p.status == "RUNNING"]
    tunnels = {}
    iso = c.extras.get("isolation")
    if iso is not None:
        for pid in active:
            tunnels[pid] = await iso.status(pid)
    return {
        "id": n.id,
        "kind": n.kind,
        "last_test": n.last_test,
        "last_test_at": n.last_test_at,
        "active_profiles": active,
        "tunnels": tunnels,
        "compatibility": NetworkManager.compatibility(n.kind),
    }
