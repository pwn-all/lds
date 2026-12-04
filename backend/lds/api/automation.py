"""The agent's tools over REST: POST /profiles/{id}/agent/{tool} runs lds.automation.tools.call_tool."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body
from pydantic import BaseModel

from lds.api.deps import C, User
from lds.automation import agent_tools, handoff, registry
from lds.automation import tools as T
from lds.core.errors import LdsError
from lds.runtime import input as I
from lds.schemas.environment import BrowserEnvironmentConfig

router = APIRouter(tags=["automation"])
assert agent_tools.PAGE_TOOLS  # imported for its registrations


@router.post("/profiles/{profile_id}/agent/{tool}")
async def agent_tool(
    profile_id: str, tool: str, c: C, u: User, body: Annotated[dict[str, Any] | None, Body()] = None
) -> dict[str, Any]:
    """The tool's arguments as the body; the result as the tool gives it (lds.automation.tools.TOOLS)."""
    return await T.call_tool(c, tool, body or {}, u.name, T.Subject("profile", profile_id))


@router.get("/profiles/{profile_id}/agent")
async def agent_state(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    """The last agent call (actor, tool, time, mode), the CDP relay clients connected now and the motor profile of the
    tools' natural input (lds.runtime.input.motor_summary; a change takes effect at the next start)."""
    p = await c.profiles.get(profile_id)
    env = BrowserEnvironmentConfig.model_validate(p.environment or {})
    motor = I.motor_summary(env, (p.automation or {}).get("input_speed"))
    return {"profile_id": profile_id, **registry.state(profile_id), "motor": motor}


@router.get("/profiles/{profile_id}/handoff")
async def handoff_state(profile_id: str, c: C, _u: User) -> dict[str, Any]:
    await c.profiles.get(profile_id)
    return {"pending": handoff.view(profile_id)}


class HandoffAnswer(BaseModel):
    request_id: str
    action: Literal["done", "cancel"]


@router.post("/profiles/{profile_id}/handoff")
async def handoff_answer(profile_id: str, body: HandoffAnswer, c: C, u: User) -> dict[str, Any]:
    """A person's answer from the live view: only a browser session, never an API token (the agent's)."""
    if u.via != "session":
        raise LdsError("session_only", "a person answers a handoff in LDS's live view", status=403)
    return await handoff.answer(c, profile_id, body.request_id, body.action, u.name)
