"""FastAPI application: routers, guards, error mapping, bundled web UI."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from lds import __version__
from lds.api import auth, automation, flows, mcp, networks, profiles, shares, sync, system, templates, workspace, ws
from lds.api import open as links
from lds.core.container import Container
from lds.core.errors import LdsError
from lds.core.logging import get_logger
from lds.security.middleware import HostGuard, allowed_host_values, security_headers

log = get_logger(__name__)
WEB_DIR = Path(__file__).resolve().parents[1] / "web" / "dist"


def create_app(c: Container, *, manage_lifecycle: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if manage_lifecycle:
            await c.start()
        try:
            yield
        finally:
            if manage_lifecycle:
                await c.stop()

    app = FastAPI(
        title="Local Device Studio API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )
    app.state.container = c
    hosts = allowed_host_values(c.settings.host, c.settings.port, c.settings.allowed_hosts)
    app.state.allowed_hosts = {h.lower() for h in hosts}

    @app.middleware("http")
    async def correlation(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        cid = request.headers.get("x-correlation-id") or str(uuid.uuid4())
        cid = cid[:64]
        request.state.correlation_id = cid
        request.state.actor = "anonymous"
        structlog.contextvars.bind_contextvars(correlation_id=cid)
        try:
            resp = await call_next(request)
        finally:
            structlog.contextvars.unbind_contextvars("correlation_id")
        resp.headers["X-Correlation-ID"] = cid
        return resp

    app.middleware("http")(security_headers)

    @app.exception_handler(LdsError)
    async def lds_error(request: Request, e: LdsError) -> JSONResponse:
        body = e.to_dict()
        body["correlation_id"] = getattr(request.state, "correlation_id", None)
        return JSONResponse(body, status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, e: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": list(err.get("loc", [])), "msg": err.get("msg"), "type": err.get("type")} for err in e.errors()
        ]
        return JSONResponse(
            {
                "code": "invalid_request",
                "message": "request validation failed",
                "details": errors,
                "correlation_id": getattr(request.state, "correlation_id", None),
            },
            status_code=422,
        )

    api = APIRouter(prefix="/api/v1")
    for r in (auth.router, profiles.router, templates.router, networks.router, system.router, ws.router):
        api.include_router(r)
    api.include_router(links.router)
    api.include_router(automation.router)
    api.include_router(flows.router)
    api.include_router(mcp.router)
    api.include_router(shares.router)
    api.include_router(sync.router)
    api.include_router(workspace.router)
    app.include_router(shares.page)
    from lds.api.optional import routers as optional_routers

    for r in optional_routers():
        api.include_router(r)
    app.include_router(api)

    if (WEB_DIR / "index.html").is_file() and (WEB_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

        @app.get("/favicon.svg", include_in_schema=False)
        async def favicon() -> FileResponse:
            return FileResponse(WEB_DIR / "favicon.svg")
    else:

        @app.get("/", include_in_schema=False)
        async def no_ui() -> JSONResponse:
            return JSONResponse({"message": "web UI not built; run `npm run build` in frontend/ (API at /api/docs)"})

    # Outermost: reject foreign Host headers before anything else runs.
    app.add_middleware(HostGuard, allowed=app.state.allowed_hosts)
    return app
