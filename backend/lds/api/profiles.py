from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ValidationError

from lds.api.deps import C, User
from lds.automation import handoff
from lds.core.errors import LdsError
from lds.schemas.profile import (
    BulkAction,
    CloneRequest,
    PasswordChange,
    ProfileCreate,
    ProfileOut,
    ProfileUpdate,
    StartRequest,
)

router = APIRouter(prefix="/profiles", tags=["profiles"])


def out(p: Any) -> ProfileOut:
    return ProfileOut.model_validate(p)


@router.get("")
async def list_profiles(
    c: C,
    _u: User,
    q: str | None = None,
    group: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    archived: bool = False,
    limit: int = Query(500, le=5000),
    offset: int = 0,
) -> dict[str, Any]:
    rows, total = await c.profiles.list(
        q=q, group=group, status=status, tag=tag, archived=archived, limit=limit, offset=offset
    )
    return {"items": [out(p) for p in rows], "total": total}


@router.post("", status_code=201)
async def create_profile(body: ProfileCreate, c: C, u: User) -> ProfileOut:
    return out(await c.profiles.create(body, u.name, new_defaults=True))


@router.post("/ranges")
async def environment_ranges(body: dict[str, Any], c: C, _u: User) -> dict[str, Any]:
    """Values a real Chrome reports for this environment: the OS comes from its User-Agent / Client Hints /
    platform, the version from `browser_build_id` (or the build profiles get by default). For the editor."""
    from pydantic import ValidationError

    from lds.models.orm import Profile
    from lds.schemas.environment import BrowserEnvironmentConfig
    from lds.services.chrome_ranges import ranges
    from lds.services.consistency import host_os

    builds = [b for b in await c.browsers.list_builds() if b.available]
    build = next((b for b in builds if b.id == body.get("browser_build_id")), None)
    if build is None:  # the same choice as a profile without a build gets at launch
        build = await c.browsers.resolve_build(Profile())
    if build is None:
        raise LdsError("no_browser", "no Chromium build is available", status=409)
    data = body.get("environment") or {}
    try:
        env = BrowserEnvironmentConfig.model_validate(data)
    except ValidationError:  # a draft being edited: only the fields that tell the OS matter
        ch = data.get("client_hints") if isinstance(data.get("client_hints"), dict) else {}
        keep = {k: data[k] for k in ("user_agent", "platform", "mobile") if isinstance(data.get(k), str | bool)}
        if ch and isinstance(ch.get("platform"), str):
            keep["client_hints"] = {"platform": ch["platform"]}
        try:
            env = BrowserEnvironmentConfig.model_validate(keep)
        except ValidationError:
            env = BrowserEnvironmentConfig()
    return {**ranges(env, build.major, host_os()), "build": {"id": build.id, "version": build.version}}


@router.get("/groups")
async def groups(c: C, _u: User) -> list[dict[str, Any]]:
    return await c.profiles.groups()


@router.get("/font-presets")
async def font_presets(c: C, _u: User, user_agent: str = "", platform: str = "") -> dict[str, Any]:
    """Font sets like a default installation of an OS, the families this machine has (system fonts and the
    font library's files of the profile's OS, by its `user_agent` and `platform`: fonts.env_platform): the editor marks
    the families pages here would not see, and the set a profile without one shows here while it keeps this host's
    identity (the host's families and the Linux desktop ones of the library; null: the host's fonts as they are)."""
    from lds.devicelab.fonts import env_platform
    from lds.runtime.browser.android_fonts import RELEASES
    from lds.schemas.environment import BrowserEnvironmentConfig
    from lds.services.font_presets import PRESETS, android_font_set, host_identity_fonts, metric_substitutions

    lib = c.extras["device_lab"].fonts
    host = await host_identity_fonts(BrowserEnvironmentConfig(), lib)
    android = await android_font_set(RELEASES[-1], lib)  # fonts.xml of the newest release, over this host's files
    presets = [*PRESETS]
    if android:
        presets.insert(2, {"id": "android", "name": f"Android {RELEASES[-1]} (fonts.xml)", **android.model_dump()})
    available = await lib.available_families(env_platform({"user_agent": user_agent, "platform": platform}))
    return {
        "presets": presets,
        "available": sorted(available),
        "metric_substitutions": metric_substitutions(available),
        "host_identity": host.model_dump() if host else None,
    }


@router.post("/font-substitutions")
async def font_substitutions(body: dict[str, Any], c: C, _u: User) -> dict[str, Any]:
    """What a launch with automatic substitutions draws each missing family of `families` with (the same rule:
    font_presets.similar_substitutions, over the library files of the OS of `user_agent` and `platform`):
    {family: {family, how}}, `how` "metric" or its kind. For the editor."""
    from lds.services.font_presets import similar_substitutions

    families = body.get("families")
    if not isinstance(families, list) or len(families) > 2000 or not all(isinstance(f, str) for f in families):
        raise LdsError("invalid_families", "families: a list of at most 2000 family names", status=422)
    from lds.devicelab.fonts import env_platform

    env = {k: v for k in ("user_agent", "platform") if isinstance(v := body.get(k), str)}  # the profile's OS's files
    available = await c.extras["device_lab"].fonts.available_families(env_platform(env))
    chosen = similar_substitutions(families, available)
    return {"substitutions": {f: {"family": t, "how": how} for f, (t, how) in chosen.items()}}


@router.post("/bulk")
async def bulk(body: BulkAction, c: C, u: User, request: Request) -> dict[str, Any]:
    job = await c.jobs.submit(
        "profiles.bulk",
        {**body.model_dump(mode="json"), "actor": u.name},
        correlation_id=request.state.correlation_id,
        not_before=body.not_before,  # scheduled start: the dispatcher holds the job until then
    )
    return {"job_id": job.id}


@router.get("/{profile_id}")
async def get_profile(profile_id: str, c: C, _u: User) -> ProfileOut:
    return out(await c.profiles.get(profile_id))


@router.patch("/{profile_id}")
async def update_profile(profile_id: str, body: ProfileUpdate, c: C, u: User) -> ProfileOut:
    return out(await c.profiles.update(profile_id, body, u.name))


@router.delete("/{profile_id}")
async def delete_profile(profile_id: str, c: C, u: User, delete_backups: bool = False) -> dict[str, Any]:
    """The profile and its browser data. Its snapshot archives and exported packages stay (backups) unless
    delete_backups=true; the answer counts them either way."""
    await c.profiles.delete(profile_id, u.name)
    backups = await c.extras["snapshots"].profile_backups(profile_id, delete=delete_backups, actor=u.name)
    return {"ok": True, "backups": {**backups, "deleted": delete_backups}}


@router.post("/{profile_id}/start")
async def start(profile_id: str, c: C, u: User, wait: bool = False, body: StartRequest | None = None) -> ProfileOut:
    """`body.password`: a profile with a password (its data is encrypted while it is closed)."""
    p = await c.profiles.get(profile_id)
    if u.scope == "automation":
        await handoff.require_available(c, profile_id)
        if p.data_key is not None:
            raise LdsError("password_required", "start the encrypted profile in LDS", status=409)
    if p.runtime == "android_avd":  # the profile's VM is its Android device
        await c.extras["android"].profile_action(p, "start", u.name, wait=wait)
        return out(p)
    password = body.password if body else None
    return out(await c.browsers.request_start(profile_id, u.name, wait=wait, password=password))


@router.post("/{profile_id}/password")
async def change_password(profile_id: str, body: PasswordChange, c: C, u: User) -> ProfileOut:
    """Set, change or remove the password that encrypts the profile's browser data while it is closed."""
    return out(await c.profiles.change_password(profile_id, body.password, body.new_password, u.name))


@router.post("/{profile_id}/stop")
async def stop(profile_id: str, c: C, u: User, wait: bool = True) -> ProfileOut:
    if u.scope == "automation":
        await handoff.require_available(c, profile_id)
    p = await c.profiles.get(profile_id)
    if p.runtime == "android_avd":
        await c.extras["android"].profile_action(p, "stop", u.name)
        return out(p)
    return out(await c.browsers.stop(profile_id, u.name, wait=wait))


@router.post("/{profile_id}/clone", status_code=201)
async def clone(profile_id: str, body: CloneRequest, c: C, u: User) -> list[ProfileOut]:
    return [out(p) for p in await c.profiles.clone(profile_id, body, u.name)]


@router.post("/{profile_id}/archive")
async def archive(profile_id: str, c: C, u: User) -> ProfileOut:
    return out(await c.profiles.set_archived(profile_id, True, u.name))


@router.post("/{profile_id}/unarchive")
async def unarchive(profile_id: str, c: C, u: User) -> ProfileOut:
    return out(await c.profiles.set_archived(profile_id, False, u.name))


@router.post("/{profile_id}/validate")
async def validate(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    return (await c.profiles.revalidate(profile_id)).to_dict()


@router.post("/{profile_id}/network-location")
async def apply_network_location(profile_id: str, c: C, u: User) -> dict[str, Any]:
    """Write the timezone and coordinates the profile's network check found for the exit into the profile, once:
    later checks or launches change nothing. The source goes to the audit log (profile.network_location); the validation
    report names the network's current check the values match."""
    from lds.network.manager import network_location

    p = await c.profiles.get(profile_id)
    if not p.network_id:
        raise LdsError("no_network", "the profile has no network", status=409)
    loc = network_location(await c.networks.get(p.network_id))
    env, applied = dict(p.environment), {}
    if loc["timezone"]:
        env["timezone"] = applied["timezone"] = loc["timezone"]
    if loc["latitude"] is not None and loc["longitude"] is not None:
        accuracy = (env.get("geolocation") or {}).get("accuracy")  # kept: an IP lookup does not tell one
        geo = {"latitude": loc["latitude"], "longitude": loc["longitude"]}
        env["geolocation"] = applied["geolocation"] = {**geo, **({"accuracy": accuracy} if accuracy else {})}
    if not applied:
        raise LdsError(
            "no_network_location",
            "the network's last check found no timezone or coordinates for the exit",
            status=409,
            hint="check the network in Network Center with a GeoIP database or geolocation service set "
            "(Settings → Diagnostics)",
        )
    try:  # the values come from a geolocation service or database
        patch = ProfileUpdate.model_validate({"environment": env})
    except ValidationError as e:
        raise LdsError(
            "bad_network_location",
            "the network check's timezone or coordinates are not valid for a profile",
            status=422,
            details=e.errors(include_url=False, include_context=False),
        ) from e
    updated = await c.profiles.update(profile_id, patch, u.name)
    await c.audit.record(  # the source stays on record after the network is checked again
        "profile.network_location",
        actor=u.name,
        target_type="profile",
        target_id=profile_id,
        details={"applied": applied, "source": loc},
    )
    return {"applied": applied, "source": loc, "profile": out(updated)}


@router.get("/{profile_id}/runtime")
async def runtime(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    p = await c.profiles.get(profile_id)
    if p.status != "RUNNING":
        raise LdsError("not_running", f"profile is {p.status}", status=409)
    return await c.browsers.runtime_status(profile_id)


@router.post("/{profile_id}/open")
async def open_url(profile_id: str, body: dict[str, str], c: C, _u: User) -> dict[str, Any]:
    from lds.runtime import control

    p = await c.profiles.get(profile_id)
    if p.status != "RUNNING":
        raise LdsError("not_running", f"profile is {p.status}", status=409)
    result: dict[str, Any] = await control.call(
        c.browsers.socket_path(profile_id), "open_url", {"url": body.get("url", "about:blank")}
    )
    return result


class ScreenRotation(BaseModel):
    angle: Literal[0, 90, 180, 270]


@router.post("/{profile_id}/screen/rotation")
async def rotate_screen(profile_id: str, body: ScreenRotation, c: C, _u: User) -> dict[str, Any]:
    """Turn a running phone's or tablet's screen as the device turned (patch 0041; a desktop: 409):
    screen.orientation's type and angle, the screen's and the view's sides, and the page's change events."""
    from lds.runtime import control

    p = await c.profiles.get(profile_id)
    if p.status != "RUNNING":
        raise LdsError("not_running", f"profile is {p.status}", status=409)
    result: dict[str, Any] = await control.call(
        c.browsers.socket_path(profile_id), "screen.rotate", {"angle": body.angle}
    )
    return result


@router.get("/{profile_id}/network/routes")
async def network_routes(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    """Read IPv4 and IPv6 routing tables in a running profile's own network namespace."""
    profile = await c.profiles.get(profile_id)
    isolation = c.extras.get("isolation")
    if profile.isolation != "os" or isolation is None or profile.status != "RUNNING":
        raise LdsError("not_applicable", "route diagnostics need a running profile with OS isolation", status=409)
    result: dict[str, Any] = await isolation.routes(profile_id)
    return result


@router.post("/{profile_id}/network/mtu")
async def network_mtu(profile_id: str, c: C, _u: User, host: str) -> dict[str, Any]:
    """Path MTU through the profile's tunnel (OS isolation profiles; ICMP to an IP you choose)."""
    p = await c.profiles.get(profile_id)
    iso = c.extras.get("isolation")
    if p.isolation != "os" or iso is None or p.status != "RUNNING":
        raise LdsError("not_applicable", "MTU probing needs a running profile with OS isolation", status=409)
    result: dict[str, Any] = await iso.mtu(profile_id, host)
    return result


@router.post("/{profile_id}/diagnostics")
async def diagnostics(profile_id: str, c: C, _u: User, camera: bool = False, stun: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = await c.extras["diagnostics"].browser_report(profile_id, stun=stun, camera=camera)
    return result
