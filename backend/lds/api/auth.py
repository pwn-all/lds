from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from lds.api.deps import C, User
from lds.core.errors import LdsError
from lds.security.auth import SESSION_COOKIE

router = APIRouter(prefix="/auth", tags=["auth"])


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(min_length=10, max_length=256)


class SetupBody(Credentials):
    setup_token: str


class LoginBody(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class PasswordBody(BaseModel):
    current: str
    new: str = Field(min_length=10, max_length=256)


class TokenBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    # automation: only the routes an agent needs, on profiles with Automation on (lds.api.scopes)
    scope: Literal["full", "automation"] = "full"


def _set_cookie(resp: Response, raw: str, ttl_s: int) -> None:
    resp.set_cookie(SESSION_COOKIE, raw, httponly=True, samesite="strict", max_age=ttl_s, path="/")


@router.get("/status")
async def status(request: Request, c: C) -> dict[str, Any]:
    raw = request.cookies.get(SESSION_COOKIE)
    p = await c.auth.principal_from_session(raw) if raw else None
    return {
        "setup_required": not await c.auth.has_users(),
        "authenticated": p is not None,
        "user": p.name if p else None,
        "csrf_token": p.csrf_token if p else None,
        "role": p.role if p else None,
    }


@router.post("/setup")
async def setup(body: SetupBody, request: Request, response: Response, c: C) -> dict[str, Any]:
    await c.auth.setup(body.setup_token, body.username, body.password)
    c.setup_token = None
    raw, sess = await c.auth.login(body.username, body.password, request.client.host if request.client else "?")
    _set_cookie(response, raw, int(c.auth.ttl.total_seconds()))
    await c.audit.record("auth.setup", actor=body.username)
    return {"user": body.username, "csrf_token": sess.csrf_token, "role": "owner"}


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response, c: C) -> dict[str, Any]:
    client = request.client.host if request.client else "?"
    try:
        raw, sess = await c.auth.login(body.username, body.password, client)
    except LdsError:
        await c.audit.record("auth.login", actor=body.username, outcome="denied")
        raise
    _set_cookie(response, raw, int(c.auth.ttl.total_seconds()))
    await c.audit.record("auth.login", actor=body.username)
    p = await c.auth.principal_from_session(raw)
    return {"user": body.username, "csrf_token": sess.csrf_token, "role": p.role if p else None}


@router.post("/logout")
async def logout(request: Request, response: Response, c: C, _u: User) -> dict[str, bool]:
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        await c.auth.logout(raw)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
async def me(u: User) -> dict[str, Any]:
    return {"user": u.name, "via": u.via, "csrf_token": u.csrf_token, "role": u.role}


@router.post("/password")
async def change_password(body: PasswordBody, c: C, u: User) -> dict[str, bool]:
    if u.user_id is None:
        raise LdsError("forbidden", "API tokens cannot change the password", status=403)
    await c.auth.change_password(u.user_id, body.current, body.new)
    await c.audit.record("auth.password", actor=u.name)
    return {"ok": True}


@router.get("/members")
async def members(c: C, _u: User) -> list[dict[str, str]]:
    return [{"id": member.id, "username": member.username} for member in await c.auth.list_members()]


@router.post("/members", status_code=201)
async def create_member(body: Credentials, c: C, u: User) -> dict[str, str]:
    member = await c.auth.create_member(body.username, body.password)
    await c.audit.record("auth.member.create", actor=u.name, target_type="user", target_id=member.id)
    return {"id": member.id, "username": member.username}


@router.delete("/members/{user_id}")
async def remove_member(user_id: str, c: C, u: User) -> dict[str, bool]:
    await c.auth.remove_member(user_id)
    await c.audit.record("auth.member.remove", actor=u.name, target_type="user", target_id=user_id)
    return {"ok": True}


@router.get("/tokens")
async def tokens(c: C, _u: User) -> list[dict[str, Any]]:
    return [
        {
            "id": t.id,
            "name": t.name,
            "prefix": t.prefix,
            "scope": t.scope,
            "created_at": t.created_at,
            "last_used_at": t.last_used_at,
        }
        for t in await c.auth.list_tokens()
    ]


@router.post("/tokens")
async def create_token(body: TokenBody, c: C, u: User) -> dict[str, Any]:
    raw, tok = await c.auth.create_token(body.name, body.scope)
    await c.audit.record("auth.token.create", actor=u.name, details={"name": body.name, "scope": body.scope})
    return {"id": tok.id, "name": tok.name, "scope": tok.scope, "token": raw, "note": "shown once; store it now"}


@router.delete("/tokens/{token_id}")
async def delete_token(token_id: str, c: C, u: User) -> dict[str, bool]:
    await c.auth.delete_token(token_id)
    await c.audit.record("auth.token.delete", actor=u.name, target_id=token_id)
    return {"ok": True}
