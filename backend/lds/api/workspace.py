"""Shared profile descriptions and notes, without browser sessions or credentials."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from lds.api.deps import C, User
from lds.core.errors import NotFound
from lds.schemas.profile import ProfileUpdate

router = APIRouter(prefix="/workspace", tags=["workspace"])


class Card(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    group_name: str
    description: str
    notes: str
    tags: list[str]
    updated_at: datetime


class Notes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: str = Field(max_length=20000)
    updated_at: AwareDatetime


@router.get("/profiles")
async def list_profiles(c: C, _u: User, offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, list[Card] | int]:
    rows, total = await c.profiles.list(limit=100, offset=offset)
    return {"items": [Card.model_validate(row) for row in rows], "total": total}


@router.patch("/profiles/{profile_id}")
async def update_notes(profile_id: str, body: Notes, c: C, u: User) -> Card:
    profile = await c.profiles.get(profile_id)
    if profile.archived_at is not None:
        raise NotFound("profile", profile_id)
    updated = await c.profiles.update(
        profile_id, ProfileUpdate(notes=body.notes), u.name, expected_updated_at=body.updated_at
    )
    return Card.model_validate(updated)
