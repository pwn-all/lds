"""The routes an automation-scoped API token may call; every other route is full-scope only (api/deps.py enforces it).

Each package lists its routes in its own module lds/api/scopes/<package>.py:

    AUTOMATION: dict[Route, Check | None] = {("POST", "/api/v1/profiles/{profile_id}/agent/{tool}"): PROFILE}

The key is (the HTTP method, or "WS" for a WebSocket, and the full route template as create_app() has it). A Check is
async (container, path_params) -> bool and must hold too; PROFILE: the path's profile has Automation on
(lds.automation.tools.automation_on).

FastAPI includes routers lazily: request.scope["route"].path is the route's own template without the /api/v1 of its
include; fastapi.routing.iter_route_contexts(app.routes) gives the full ones (tests/unit/test_scopes_registry.py).
"""

from __future__ import annotations

import functools
import importlib
import pkgutil
from collections.abc import Awaitable, Callable, Iterable
from types import ModuleType
from typing import TYPE_CHECKING

from lds.automation.tools import automation_on

if TYPE_CHECKING:
    from lds.core.container import Container

Route = tuple[str, str]
Check = Callable[["Container", dict[str, str]], Awaitable[bool]]


async def PROFILE(c: Container, path: dict[str, str]) -> bool:
    """A missing profile raises not_found (404)."""
    return automation_on((await c.profiles.get(path["profile_id"])).automation)


def merge(modules: Iterable[ModuleType]) -> dict[Route, Check | None]:
    out: dict[Route, Check | None] = {}
    owner: dict[Route, str] = {}
    for mod in modules:
        for route, check in getattr(mod, "AUTOMATION", {}).items():
            if route in owner:
                raise ValueError(f"{route} is listed by both {owner[route]} and {mod.__name__}")
            owner[route], out[route] = mod.__name__, check
    return out


@functools.cache
def automation_routes() -> dict[Route, Check | None]:
    """Every package's AUTOMATION, merged; a route two modules list raises, naming both."""
    return merge(importlib.import_module(f"{__name__}.{m.name}") for m in pkgutil.iter_modules(__path__))
