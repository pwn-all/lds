"""Request dependencies: container access, authentication, CSRF and Origin enforcement."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import Depends, Request, WebSocket

from lds.core.container import Container
from lds.core.errors import LdsError
from lds.security.auth import SESSION_COOKIE, Principal
from lds.security.middleware import UNSAFE, origin_allowed


def container(request: Request) -> Container:
    c: Container = request.app.state.container
    return c


C = Annotated[Container, Depends(container)]

MEMBER_ROUTES = {
    ("GET", "/api/v1/auth/me"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/password"),
    ("GET", "/api/v1/workspace/profiles"),
    ("PATCH", "/api/v1/workspace/profiles/{profile_id}"),
}


async def _principal(c: Container, headers: Any, cookies: dict[str, str], query: Any) -> Principal | None:
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return await c.auth.principal_from_token(auth[7:].strip())
    raw = cookies.get(SESSION_COOKIE)
    if raw:
        return await c.auth.principal_from_session(raw)
    return None


def _route_template(scope: Mapping[str, Any]) -> str | None:
    # the route FastAPI chose: its effective context (WebSocket routes have no scope["route"]), else scope["route"]
    ctx = (scope.get("fastapi") or {}).get("effective_route_context")
    path: str | None = ctx.path if ctx is not None else getattr(scope.get("route"), "path", None)
    return path


async def scope_allows(c: Container, scope: Mapping[str, Any], method: str) -> bool:
    """An automation token may call (method or "WS", the route's full template) only when lds.api.scopes lists it and
    its check holds; every other route is full scope only."""
    from lds.api.scopes import automation_routes

    template = _route_template(scope)
    routes = automation_routes()
    if template is None or (method, template) not in routes:
        return False
    check = routes[(method, template)]
    return check is None or await check(c, dict(scope.get("path_params") or {}))


async def principal(request: Request, c: C) -> Principal:
    p = await _principal(c, request.headers, request.cookies, request.query_params)
    if p is None:
        raise LdsError("unauthenticated", "log in or send an API token", status=401)
    if p.role == "member" and (request.method, _route_template(request.scope)) not in MEMBER_ROUTES:
        raise LdsError("workspace_scope", "workspace members can only access shared profile information", status=403)
    if p.scope != "full" and not await scope_allows(c, request.scope, request.method):
        raise LdsError(
            "token_scope",
            f"an automation token may not call {request.method} {request.url.path}",
            status=403,
            hint="the agent's routes only, on profiles with Automation on; use a full token or the UI",
        )
    if p.via == "session" and request.method in UNSAFE:
        if not origin_allowed(request.headers.get("origin"), request.app.state.allowed_hosts):
            raise LdsError("bad_origin", "cross-origin request refused", status=403)
        if request.headers.get("x-csrf-token") != p.csrf_token:
            raise LdsError("csrf", "missing or wrong X-CSRF-Token header", status=403)
    request.state.actor = p.name
    return p


User = Annotated[Principal, Depends(principal)]


async def ws_principal(ws: WebSocket, c: Container, *, token_only: bool = False) -> Principal | None:
    """Every WebSocket route's gate: same-origin browser with a session cookie, or an API token from `?token=` or
    `Authorization: Bearer` (token_only: API token only). A refused socket is closed before accept, 4401 without a
    login or 4403 for a route an automation token may not use (lds.api.scopes), and None is returned."""
    origin = ws.headers.get("origin")
    p: Principal | None = None
    if origin is None or origin_allowed(origin, ws.app.state.allowed_hosts):
        token = ws.query_params.get("token")
        if not token:
            auth = ws.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        raw = ws.cookies.get(SESSION_COOKIE)
        if token:
            p = await c.auth.principal_from_token(token)
        elif raw and origin is not None and not token_only:  # cookie auth only from our own pages
            p = await c.auth.principal_from_session(raw)
    if p is None:
        await ws.close(code=4401)
        return None
    if p.role == "member":
        await ws.close(code=4403)
        return None
    try:
        allowed = p.scope == "full" or await scope_allows(c, ws.scope, "WS")
    except LdsError:  # the check's profile does not exist
        allowed = False
    if not allowed:
        await ws.close(code=4403)
        return None
    return p
