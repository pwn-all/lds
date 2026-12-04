"""Automation tokens: only the routes of lds.api.scopes and their checks; every other route refuses them,
also routes added later (fail closed). Full tokens and sessions are unchanged."""

import re

import httpx
import pytest
import websockets

from lds.api import scopes
from lds.api.app import create_app
from tests.unit.test_scopes_registry import app_routes


@pytest.fixture
async def tokens(container):
    auto, _ = await container.auth.create_token("agent", "automation")
    full = (container.settings.data_dir / "cli-token").read_text().strip()
    return {"auto": auto, "full": full}


@pytest.fixture
async def as_token(container, tokens):
    app = create_app(container, manage_lifecycle=False)
    clients = {}
    for kind, tok in tokens.items():
        clients[kind] = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765/api/v1",
                                          headers={"Authorization": f"Bearer {tok}"}, timeout=60)  # fmt: skip
    clients["anon"] = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765/api/v1")
    yield clients
    for c in clients.values():
        await c.aclose()


async def profiles(api):
    auto = (await api.post("/profiles", json={"name": "agent's", "automation": {"cdp_enabled": True}})).json()
    manual = (await api.post("/profiles", json={"name": "manual"})).json()
    return auto["id"], manual["id"]


def refused(r: httpx.Response) -> bool:
    return r.status_code == 403 and r.json()["code"] == "token_scope"


async def test_the_scope_is_stored_listed_and_audited(api, container):
    r = await api.post("/auth/tokens", json={"name": "mcp", "scope": "automation"})
    assert r.status_code == 200 and r.json()["scope"] == "automation"
    assert (await api.post("/auth/tokens", json={"name": "x", "scope": "root"})).status_code == 422
    listed = {t["name"]: t["scope"] for t in (await api.get("/auth/tokens")).json()}
    assert listed["mcp"] == "automation" and listed["cli (local file)"] == "full"  # cli-token stays full
    p = await container.auth.principal_from_token(r.json()["token"])
    assert (p.scope, p.via) == ("automation", "token")
    row = next(e for e in (await api.get("/events")).json() if e["action"] == "auth.token.create")
    assert row["details"] == {"name": "mcp", "scope": "automation"}


async def test_an_automation_token_reaches_the_agent_routes_of_automation_profiles_only(api, as_token):
    auto, manual = await profiles(api)
    a = as_token["auto"]
    assert (await a.get("/profiles")).status_code == 200
    assert (await a.get(f"/profiles/{manual}")).status_code == 200  # reading is listed without a check
    assert (await a.get(f"/profiles/{auto}/agent")).status_code == 200
    r = await a.post(f"/profiles/{auto}/agent/tabs", json={})
    assert r.status_code == 409 and r.json()["code"] == "not_running"
    assert refused(await a.get(f"/profiles/{auto}/handoff"))
    assert refused(await a.post(f"/profiles/{manual}/agent/tabs", json={}))
    assert refused(await a.post(f"/profiles/{manual}/start"))
    assert refused(await a.get(f"/profiles/{manual}/handoff"))
    assert refused(await a.get(f"/profiles/{manual}/runtime"))  # a person's tabs (URL, title) and gateway
    assert refused(await a.get(f"/profiles/{manual}/agent"))
    assert (await a.get(f"/profiles/{auto}/runtime")).json()["code"] == "not_running"  # the check held
    assert (await a.get("/profiles/nope/agent")).status_code == 404  # the check's profile lookup
    for method, path in [
        ("DELETE", f"/profiles/{auto}"),
        ("PATCH", f"/profiles/{auto}"),  # only a full token can edit profiles
        ("GET", f"/profiles/{auto}/cookies"),
        ("POST", "/auth/tokens"),  # nor mint itself a full token
        ("POST", f"/profiles/{auto}/handoff"),  # a person answers a handoff
        ("GET", "/events"),
        ("GET", "/jobs"),
        ("POST", "/open"),
        ("GET", f"/profiles/{auto}/network/routes"),
    ]:
        r = await a.request(method, path, json={"automation": {"cdp_enabled": False}})
        assert refused(r), (method, path, r.status_code, r.text)
    assert (await api.get(f"/profiles/{auto}")).json()["automation"]["cdp_enabled"] is True
    f = as_token["full"]  # a full token as before
    assert (await f.get(f"/profiles/{auto}/cookies")).status_code == 409
    assert (await f.delete(f"/profiles/{manual}")).status_code == 200


async def test_every_other_route_refuses_an_automation_token(settings, as_token, tokens, live_server):
    """Fail closed, also for the routes other packages add: each route of create_app() that needs a login and is not
    in lds.api.scopes answers an automation token 403 token_scope; a WebSocket closes before accept (HTTP 403)."""
    scopes.automation_routes.cache_clear()
    listed = set(scopes.automation_routes())
    checked, sockets = 0, set()
    for method, template in sorted(app_routes(settings) - listed):
        if method == "WS":
            path = re.sub(r"\{[^}]+\}", "x", template)
            with pytest.raises(websockets.InvalidStatus) as e:
                async with websockets.connect(f"ws://{live_server}{path}?token={tokens['auto']}"):
                    pass
            assert e.value.response.status_code == 403, template
            sockets.add(template)
            continue
        if method in {"HEAD", "OPTIONS"}:
            continue
        path = re.sub(r"\{[^}]+\}", "x", template).removeprefix("/api/v1")
        if (await as_token["anon"].request(method, path)).status_code != 401:
            continue  # public (health, login) or its own credentials (capture uploads)
        r = await as_token["auto"].request(method, path)
        assert refused(r), (method, template, r.status_code, r.text[:200])
        checked += 1
    assert checked > 100
    # the raw CDP relay, and an Android device's screen (it applies input to the device)
    assert {"/api/v1/profiles/{profile_id}/cdp", "/api/v1/devices/{device_id}/screen"} <= sockets


async def test_websockets_follow_the_same_rule(api, container, live_server, tokens):
    auto, manual = await profiles(api)
    base = f"ws://{live_server}/api/v1"
    for path in ("ws", f"profiles/{auto}/screencast", f"profiles/{manual}/screencast", f"profiles/{auto}/cdp",
                 "devices/nope/screen"):  # fmt: skip
        with pytest.raises(websockets.InvalidStatus) as e:  # closed before accept (4403) -> HTTP 403
            async with websockets.connect(f"{base}/{path}?token={tokens['auto']}"):
                pass
        assert e.value.response.status_code == 403, path
    # the raw relay forwards every CDP method (a file:// page would read <data>/cli-token): full tokens only
    async with websockets.connect(f"{base}/profiles/{auto}/cdp?token={tokens['full']}") as ws:
        with pytest.raises(websockets.ConnectionClosed) as e:  # accepted, then closed: the profile does not run
            await ws.recv()
        assert e.value.rcvd.code == 4409
    async with websockets.connect(f"{base}/devices/nope/screen?token={tokens['full']}") as ws:
        assert "not found" in await ws.recv()
    async with websockets.connect(f"{base}/profiles/{manual}/cdp?token={tokens['full']}") as ws:
        with pytest.raises(websockets.ConnectionClosed):
            await ws.recv()


def test_the_agent_routes_are_the_brief_s():
    from lds.api.scopes import ai_agent

    profile_checked = {r for r, check in ai_agent.AUTOMATION.items() if check is scopes.PROFILE}
    assert ("POST", "/api/v1/profiles/{profile_id}/agent/{tool}") in profile_checked
    assert ("GET", "/api/v1/profiles/{profile_id}/runtime") in profile_checked
    assert not any(t.endswith("/cdp") for _m, t in ai_agent.AUTOMATION)  # the raw relay is full scope only
    assert not any(m == "POST" and t.endswith("/handoff") for m, t in ai_agent.AUTOMATION)
    assert not any(m in {"PATCH", "PUT", "DELETE"} for m, _t in ai_agent.AUTOMATION)
