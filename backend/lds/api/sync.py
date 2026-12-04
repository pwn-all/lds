"""Synchronized windows: a running profile leads, others follow its live-view input (lds.services.sync)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from lds.api.deps import C, User
from lds.core.errors import NotFound
from lds.runtime import control
from lds.services import sync

router = APIRouter(prefix="/profiles", tags=["sync"])


class SyncBody(BaseModel):
    target_id: str = Field(min_length=1, max_length=128)
    followers: list[str] = Field(min_length=1, max_length=32)


@router.get("/{profile_id}/sync")
async def get_sync(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    return sync.of(c).status(profile_id)


@router.put("/{profile_id}/sync")
async def set_sync(profile_id: str, body: SyncBody, c: C, _u: User) -> dict[str, Any]:
    profile = await c.profiles.get(profile_id)
    if profile.runtime in {"chromium", "chromium_mobile"} and profile.status == "RUNNING":
        runtime = await control.call(c.browsers.socket_path(profile_id), "status")
        if body.target_id not in {tab["id"] for tab in runtime["pages"]}:
            raise NotFound("tab", body.target_id)
    return await sync.of(c).set(profile_id, body.followers, body.target_id)


@router.delete("/{profile_id}/sync")
async def end_sync(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    sync.of(c).end(profile_id)
    return sync.of(c).status(profile_id)
