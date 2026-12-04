"""Links from the desktop: `lds open URL` posts here, with a full token; never an automation token.

The link opens in the profile the person set for links (Settings → Links), started if needed; without one the LDS UI
asks which profile (bus event links.choose with a request id only: the URL itself is fetched by the UI, so the event
stream does not carry the person's links).
"""

from __future__ import annotations

import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator

from lds.api.deps import C, User
from lds.core.container import Container
from lds.core.errors import LdsError
from lds.desktop import LINKS_SETTING
from lds.models.orm import Setting
from lds.runtime import control

router = APIRouter(prefix="/open", tags=["links"])
CHOICE_TTL_S = 600
MAX_PENDING = 100


class OpenBody(BaseModel):
    # http(s) only, as every other way into a profile: a file:// page would see this machine's files
    url: str = Field(pattern=r"^https?://", max_length=8192)
    profile_id: str | None = Field(default=None, max_length=64)
    request_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if not parsed.hostname or "\\" in parsed.netloc or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("expected an HTTP or HTTPS URL with a host")
        # Access port explicitly because urlsplit defers validating it.
        if parsed.port == 0:
            raise ValueError("port must be between 1 and 65535")
        return value


class LinkSettings(BaseModel):
    default_profile_id: str | None = Field(default=None, max_length=64)  # null: ask in the UI


async def _settings(c: Container) -> LinkSettings:
    async with c.db.session() as s:
        row = await s.get(Setting, LINKS_SETTING)
    return LinkSettings.model_validate(dict(row.value) if row else {})


def _expire(c: Container) -> None:
    now = time.monotonic()
    for rid, (_url, since) in list(c.pending_links.items()):
        if now - since > CHOICE_TTL_S:
            c.pending_links.pop(rid)


@router.post("")
async def open_link(body: OpenBody, c: C, u: User) -> dict[str, Any]:
    _expire(c)
    pending = None
    pid = body.profile_id
    if (rid := body.request_id) is not None:
        if not pid:
            raise LdsError("profile_required", "choose a profile for this link", status=422)
        pending = c.pending_links.get(rid)
        if pending is None:
            raise LdsError("not_found", "no link waits for this choice", status=404)
        if pending[0] != body.url:
            raise LdsError("link_changed", "the URL differs from the pending link", status=409)
        c.pending_links.pop(rid)
    elif pid is None:
        pid = (await _settings(c)).default_profile_id
        if pid is None:
            if len(c.pending_links) >= MAX_PENDING:
                raise LdsError("link_queue_full", "too many links are waiting for a profile", status=429)
            rid = secrets.token_urlsafe(12)
            c.pending_links[rid] = (body.url, time.monotonic())
            c.bus.publish("links.choose", request_id=rid)
            return {"status": "choose", "request_id": rid}

    try:
        result = await _open_in_profile(c, u.name, pid, body.url)
    except BaseException:
        if rid is not None and pending is not None:
            c.pending_links[rid] = pending
        raise
    await c.audit.record(
        "links.open", actor=u.name, target_type="profile", target_id=pid, details={"host": urlsplit(body.url).hostname}
    )
    return {"status": "opened", "profile_id": pid, "target_id": result.get("target_id")}


async def _open_in_profile(c: Container, actor: str, pid: str, url: str) -> dict[str, Any]:
    p = await c.profiles.get(pid)
    if p.runtime == "android_avd":
        raise LdsError("wrong_runtime", f"profile {p.name} is an Android VM", status=409)
    if p.archived_at is not None:
        raise LdsError("profile_archived", f"profile {p.name} is archived", status=409)
    if p.status != "RUNNING":
        if p.data_key is not None:
            raise LdsError("password_required", f"profile {p.name} has a password", status=409,
                           hint="start it in LDS with its password, then open the link again")  # fmt: skip
        p = await c.browsers.request_start(pid, actor, wait=True)
        if p.status != "RUNNING":
            raise LdsError("not_running", f"profile {p.name} is {p.status}", status=409)
    result: dict[str, Any] = await control.call(c.browsers.socket_path(pid), "open_url", {"url": url})
    return result


@router.get("/pending/{request_id}")
async def pending_link(request_id: str, c: C, _u: User) -> dict[str, Any]:
    _expire(c)
    pending = c.pending_links.get(request_id)
    if pending is None:
        raise LdsError("not_found", "no link waits for this choice", status=404)
    return {"request_id": request_id, "url": pending[0]}


@router.get("/settings")
async def get_link_settings(c: C, _u: User) -> LinkSettings:
    return await _settings(c)


@router.put("/settings")
async def put_link_settings(body: LinkSettings, c: C, u: User) -> LinkSettings:
    if body.default_profile_id is not None:
        profile = await c.profiles.get(body.default_profile_id)
        if profile.runtime == "android_avd" or profile.archived_at is not None:
            raise LdsError("link_profile_unavailable", "choose an active browser profile for links", status=422)
    async with c.db.session() as s:
        row = await s.get(Setting, LINKS_SETTING)
        if row is None:
            s.add(Setting(key=LINKS_SETTING, value=body.model_dump()))
        else:
            row.value = body.model_dump()
        await s.commit()
    await c.audit.record("settings.links", actor=u.name, target_type="settings", target_id=LINKS_SETTING,
                         details=body.model_dump())  # fmt: skip
    return body
