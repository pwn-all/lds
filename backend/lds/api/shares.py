"""Share links of the signed-in user and the temporary, read-only Live View."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import HTMLResponse
from pydantic import Field

from lds.api.deps import C, User
from lds.core.errors import LdsError, NotFound
from lds.runtime import control
from lds.schemas.environment import Strict
from lds.security.middleware import origin_allowed
from lds.services import shares
from lds.services.shares import MAX_VIEWERS, TTL_MINUTES

router = APIRouter(tags=["shares"])
page = APIRouter()
SHARE_PAGE = "share.html"  # the Vite build's self-contained viewer (frontend/share.html)
CLOSE_GONE, CLOSE_NOT_FOUND, CLOSE_FULL, CLOSE_THROTTLED = 4410, 4404, 4409, 4429


class ShareBody(Strict):
    target_id: str = Field(min_length=1, max_length=128)
    ttl_minutes: int = Field(default=TTL_MINUTES[2], ge=TTL_MINUTES[0], le=TTL_MINUTES[1])
    max_viewers: int = Field(default=MAX_VIEWERS[2], ge=MAX_VIEWERS[0], le=MAX_VIEWERS[1])


@router.post("/profiles/{profile_id}/shares", status_code=201)
async def create_share(profile_id: str, body: ShareBody, request: Request, c: C, u: User) -> dict[str, Any]:
    profile = await c.profiles.get(profile_id)
    if profile.runtime == "android_avd" or profile.status != "RUNNING":
        raise LdsError("not_running", "share a running profile", status=409)
    runtime = await control.call(c.browsers.socket_path(profile_id), "status")
    if body.target_id not in {tab["id"] for tab in runtime["pages"]}:
        raise NotFound("tab", body.target_id)
    s, token = await shares.of(c).create(profile_id, body.target_id, body.ttl_minutes, body.max_viewers, u.name)
    path = request.url_for("share_page", token=token).path
    return {**s.public(), "path": path}


@router.get("/profiles/{profile_id}/shares")
async def list_shares(profile_id: str, c: C, _u: User) -> list[dict[str, Any]]:
    return shares.of(c).of_profile(profile_id)


@router.delete("/profiles/{profile_id}/shares/{share_id}")
async def revoke_share(profile_id: str, share_id: str, c: C, u: User) -> dict[str, Any]:
    s = shares.of(c).links.get(share_id)
    if s is None or s.profile_id != profile_id or not await shares.of(c).revoke(share_id, u.name):
        raise NotFound("share link", share_id)
    return {"ok": True}


def _lookup(c: Any, token: str, client: str) -> shares.Share:
    """The token's live link; 404 (and a failed attempt for the throttle) for anything else."""
    key = f"share:{client}"
    c.auth._throttle(key)  # 429 while too many wrong tokens came from this client
    s = shares.of(c).find(token)
    if s is None:
        c.auth._fail(key)
        raise NotFound("share link", "?")
    return s


@page.get("/s/{token}", include_in_schema=False)
async def share_page(token: str, request: Request) -> HTMLResponse:
    from lds.api.app import WEB_DIR
    from lds.devicelab.lan import csp_for

    c = request.app.state.container
    _lookup(c, token, request.client.host if request.client else "?")
    path = WEB_DIR / SHARE_PAGE
    if not path.is_file():
        raise LdsError("no_share_page", "the share page is not built; run `npm run build` in frontend/", status=503)
    html = path.read_text(encoding="utf-8")
    headers = {"Content-Security-Policy": csp_for(html), "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    return HTMLResponse(html, headers=headers)


@router.websocket("/s/{token}/ws")
async def share_socket(ws: WebSocket, token: str) -> None:
    c = ws.app.state.container
    if not origin_allowed(ws.headers.get("origin"), ws.app.state.allowed_hosts):
        await ws.close(code=4403)
        return
    peer = ws.client.host if ws.client else "?"
    try:
        s = _lookup(c, token, peer)
    except LdsError as e:
        await ws.close(code=CLOSE_THROTTLED if e.status == 429 else CLOSE_NOT_FOUND)
        return
    links = shares.of(c)
    ended = links.admit(s)
    if ended is None:  # a known link: the viewer is told why
        await ws.accept()
        await ws.close(code=CLOSE_FULL, reason="the link has its viewers already")
        return
    try:
        await ws.accept()
        await c.audit.record("share.opened", actor="share-viewer", target_type="profile", target_id=s.profile_id,
                             details={"share": s.id, "peer": peer})  # fmt: skip
        await ws.send_text(json.dumps({"type": "share", "expires_at": s.expires_at}))
        params: dict[str, Any] = {
            k: ws.query_params[k] for k in ("quality", "max_width", "max_height") if k in ws.query_params
        }
        params.update(target_id=s.target_id, read_only=True)
        try:
            reader, writer = await control.open_stream(c.browsers.socket_path(s.profile_id), "screencast", params)
        except LdsError as e:
            await ws.send_text(json.dumps({"type": "error", "message": e.message}))
            return

        async def down() -> None:
            while line := await reader.readline():
                await ws.send_text(line.decode())

        async def receive_until_disconnect() -> None:
            while (await ws.receive())["type"] != "websocket.disconnect":
                pass

        tasks = [
            asyncio.create_task(down()),
            asyncio.create_task(receive_until_disconnect()),
            asyncio.create_task(ended.wait()),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            writer.close()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        links.leave(s, ended)
        with contextlib.suppress(Exception):
            await ws.close(code=CLOSE_GONE if ended.is_set() else 1000)
