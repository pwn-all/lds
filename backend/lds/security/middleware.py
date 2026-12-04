"""HTTP guards: Host allowlist (DNS rebinding), Origin and CSRF checks, security headers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
CSP = (
    "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def allowed_host_values(host: str, port: int, extra: list[str]) -> set[str]:
    names = {"127.0.0.1", "localhost", "[::1]", *extra}
    if host not in {"127.0.0.1", "0.0.0.0", "::", "localhost"}:  # noqa: S104 - list of bind values to recognise
        names.add(host)
    return {f"{n}:{port}" for n in names} | set(extra)


class HostGuard:
    """Rejects requests whose Host header is not ours: a rebinding page cannot reach the API."""

    def __init__(self, app: ASGIApp, allowed: set[str]) -> None:
        self.app = app
        self.allowed = allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            host = ""
            for k, v in scope.get("headers", []):
                if k == b"host":
                    host = v.decode("latin-1").lower()
                    break
            if host not in self.allowed:
                if scope["type"] == "http":
                    resp = JSONResponse({"code": "bad_host", "message": "Host header not allowed"}, status_code=421)
                    await resp(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


def origin_allowed(origin: str | None, allowed_hosts: set[str]) -> bool:
    if origin is None:
        return True  # non-browser client; it still needs a session cookie + CSRF or a bearer token
    for scheme in ("http://", "https://"):
        if origin.startswith(scheme) and origin[len(scheme) :].lower() in allowed_hosts:
            return True
    return False


async def security_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    resp = await call_next(request)
    resp.headers.setdefault("Content-Security-Policy", CSP)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp
