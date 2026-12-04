"""Device Lab sessions: a lab profile applied to an ephemeral browser profile, its verification report and CPU
throttling calibration. Starting and calibrating are jobs (GET /jobs/{job_id}). A WebKit session (Safari/iOS) has no
browser profile: its interactive runner takes input, scripts and screenshots here, and the live view's frames and
input on the WebSocket /device-lab/sessions/{id}/screencast."""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from lds.api.deps import C, User
from lds.api.devicelab import lab, page
from lds.core.errors import LdsError
from lds.devicelab.schemas import CalibrateRequest, SessionCreate, SessionOut

router = APIRouter(prefix="/device-lab/sessions", tags=["device-lab"])


@router.get("")
async def list_sessions(c: C, _u: User) -> dict[str, Any]:
    return page([SessionOut.model_validate(r) for r in await lab(c).sessions.list()])


@router.post("", status_code=202)
async def start_session(body: SessionCreate, c: C, u: User) -> dict[str, Any]:
    """422 invalid_profile (details: the issues) for an INVALID lab profile, or the fail-closed code (e.g.
    build_unverified) when that is why; 409 web_ui_not_built."""
    row, job_id = await lab(c).sessions.create(body, u.name)
    return {**SessionOut.model_validate(row).model_dump(mode="json"), "job_id": job_id}


@router.get("/{session_id}")
async def get_session(session_id: str, c: C, _u: User) -> SessionOut:
    return SessionOut.model_validate(await lab(c).sessions.get(session_id))


@router.post("/{session_id}/verify")
async def verify_session(session_id: str, c: C, u: User) -> SessionOut:
    """Runs the capture page in the session now (and the control set when throttled); a runtime failure is 502,
    another session being measured 409."""
    return SessionOut.model_validate(await lab(c).sessions.verify(session_id, u.name))


@router.post("/{session_id}/calibrate", status_code=202)
async def calibrate_session(session_id: str, body: CalibrateRequest, c: C, u: User) -> dict[str, str]:
    """409 unless the session runs with relative throttling applied."""
    return {"job_id": await lab(c).sessions.request_calibration(session_id, body, u.name)}


@router.post("/{session_id}/stop")
async def stop_session(session_id: str, c: C, u: User) -> SessionOut:
    """A starting session's job is cancelled first."""
    return SessionOut.model_validate(await lab(c).sessions.stop(session_id, u.name))


@router.delete("/{session_id}")
async def delete_session(session_id: str, c: C, u: User) -> dict[str, bool]:
    await lab(c).sessions.delete(session_id, u.name)
    return {"ok": True}


# A running WebKit session's interactive runner: what the live view sends, for an agent too.
LIVE_INPUT = frozenset({"mouse", "wheel", "key", "touch", "text", "navigate", "reload"})


class LiveEvaluate(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    script: str = Field(min_length=1, max_length=200_000)
    is_async: bool = Field(default=False, alias="async")  # an async function body whose result is awaited


@router.post("/{session_id}/input", status_code=204)
async def session_input(session_id: str, body: dict[str, Any], c: C, _u: User) -> Response:
    """One input message for the page of a running WebKit session, as the live view sends it: mouse {event:
    mousePressed|mouseReleased|mouseMoved, x, y, button}, wheel {x, y, deltaX, deltaY}, key {event: keyDown|keyUp,
    key}, touch {event: touchStart|touchMove|touchEnd, x, y, id}, text {text}, navigate {url}, reload; coordinates in
    the view's CSS pixels (the device's: on a phone's scaled layout a page's getBoundingClientRect() times
    visualViewport.scale). 409 for a session without a WebKit runner."""
    if body.get("type") not in LIVE_INPUT:
        raise LdsError("bad_input", f"input type must be one of {', '.join(sorted(LIVE_INPUT))}", status=422)
    await lab(c).sessions.live(session_id).send(body)
    return Response(status_code=204)


@router.post("/{session_id}/evaluate")
async def session_evaluate(session_id: str, body: LiveEvaluate, c: C, _u: User) -> dict[str, Any]:
    """Runs `script` in the page of a running WebKit session (an expression, or with "async" an async function
    body); the result is its JSON string. It runs as a user gesture (WebKitGTK's script API forces one). A page error
    is 422."""
    live = lab(c).sessions.live(session_id)
    r = await live.request({"type": "evaluate", "script": body.script, "async": body.is_async})
    if not r.get("ok"):
        raise LdsError("script_failed", str(r.get("error"))[:500], status=422)
    return {"result": r.get("result")}


@router.get("/{session_id}/screenshot")
async def session_screenshot(session_id: str, c: C, _u: User, full_page: bool = False) -> Response:
    """The visible page of a running WebKit session, as PNG; with full_page the whole document."""
    r = await lab(c).sessions.live(session_id).request({"type": "screenshot", "full_page": full_page})
    return Response(base64.b64decode(r.get("png_base64") or ""), media_type="image/png")
