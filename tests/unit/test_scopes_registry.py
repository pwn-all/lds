"""The automation-token route registry (lds.api.scopes): every listed route exists, a route is listed once."""

import sys
from types import SimpleNamespace

import pytest
from fastapi import routing
from fastapi.routing import APIRoute, APIWebSocketRoute

from lds.api import scopes
from lds.api.app import create_app
from lds.core.container import Container
from lds.core.errors import NotFound


def app_routes(settings) -> set[tuple[str, str]]:
    """(method or WS, full template) of create_app(); FastAPI includes routers lazily, so app.routes alone does not
    list them and a route's own .path lacks the /api/v1 of its include."""
    app = create_app(Container(settings), manage_lifecycle=False)
    out = set()
    contexts = getattr(routing, "iter_route_contexts", None)
    routes = ((c.original_route, c.path) for c in contexts(app.routes)) if contexts else ((r, r.path) for r in app.routes)
    for route, path in routes:
        if isinstance(route, APIRoute):
            out |= {(m, path) for m in route.methods}
        elif isinstance(route, APIWebSocketRoute):
            out.add(("WS", path))
    return out


def test_every_listed_route_is_a_route_of_the_app(settings):
    routes = app_routes(settings)
    assert ("GET", "/api/v1/profiles/{profile_id}") in routes  # the templates are create_app()'s, with the prefix
    scopes.automation_routes.cache_clear()
    assert set(scopes.automation_routes()) <= routes


def test_a_route_two_modules_list_raises_naming_both(tmp_path, monkeypatch):
    key = '("POST", "/api/v1/profiles/{profile_id}/agent/{tool}")'
    for name in ("pkg_a", "pkg_b"):
        (tmp_path / f"{name}.py").write_text(f"from lds.api.scopes import PROFILE\nAUTOMATION = {{{key}: PROFILE}}\n")
        monkeypatch.delitem(sys.modules, f"lds.api.scopes.{name}", raising=False)
    monkeypatch.setattr(scopes, "__path__", [str(tmp_path)])
    scopes.automation_routes.cache_clear()
    try:
        with pytest.raises(ValueError, match=r"listed by both lds\.api\.scopes\.pkg_a and lds\.api\.scopes\.pkg_b"):
            scopes.automation_routes()
        (tmp_path / "pkg_b.py").write_text("AUTOMATION = {('GET', '/api/v1/profiles'): None}\n")
        monkeypatch.delitem(sys.modules, "lds.api.scopes.pkg_b")
        scopes.automation_routes.cache_clear()
        assert set(scopes.automation_routes()) == {
            ("POST", "/api/v1/profiles/{profile_id}/agent/{tool}"),
            ("GET", "/api/v1/profiles"),
        }
    finally:
        sys.modules.pop("lds.api.scopes.pkg_a", None)
        sys.modules.pop("lds.api.scopes.pkg_b", None)
        scopes.automation_routes.cache_clear()


@pytest.mark.parametrize(
    ("automation", "ok"),
    [({}, False), ({"cdp_enabled": True}, True), ({"human_input": True}, False)],
)
async def test_profile_check_is_automation_on(automation, ok):
    async def get(pid):
        if pid != "p1":
            raise NotFound("profile", pid)
        return SimpleNamespace(automation=automation)

    c = SimpleNamespace(profiles=SimpleNamespace(get=get))
    assert await scopes.PROFILE(c, {"profile_id": "p1"}) is ok
    with pytest.raises(NotFound):
        await scopes.PROFILE(c, {"profile_id": "nope"})
