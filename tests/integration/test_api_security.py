import asyncio

import httpx
import pytest

from lds.api.app import create_app
from tests.conftest import ADMIN


async def setup_admin(anon, container):
    r = await anon.post("/auth/setup", json={"setup_token": "wrong", "username": ADMIN[0], "password": ADMIN[1]})
    assert r.status_code == 403
    r = await anon.post("/auth/setup", json={"setup_token": container.setup_token, "username": ADMIN[0],
                                             "password": ADMIN[1]})
    assert r.status_code == 200, r.text
    return r.json()["csrf_token"]


async def test_setup_requires_local_token_and_happens_once(anon, container):
    assert (await anon.get("/health")).json()["setup_required"] is True
    await setup_admin(anon, container)
    r = await anon.post("/auth/setup", json={"setup_token": "x", "username": "b", "password": "y" * 12})
    assert r.status_code == 409
    assert not (container.settings.data_dir / "setup-token").exists()


async def test_session_needs_csrf_and_same_origin(anon, container):
    csrf = await setup_admin(anon, container)
    body = {"name": "p1"}
    assert (await anon.post("/profiles", json=body)).status_code == 403  # no CSRF header
    r = await anon.post("/profiles", json=body, headers={"X-CSRF-Token": csrf, "Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "bad_origin"
    r = await anon.post("/profiles", json=body, headers={"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:8765"})
    assert r.status_code == 201, r.text
    assert (await anon.get("/profiles")).status_code == 200  # safe method, cookie is enough
    await anon.post("/auth/logout", headers={"X-CSRF-Token": csrf})
    assert (await anon.get("/profiles")).status_code == 401


async def test_wrong_password_and_lockout(anon, container):
    await setup_admin(anon, container)
    anon.cookies.clear()
    codes = [(await anon.post("/auth/login", json={"username": ADMIN[0], "password": "nope"})).status_code
             for _ in range(5)]
    assert codes[0] == 401 and 429 in codes


async def test_host_header_guard_blocks_dns_rebinding(container):
    app = create_app(container, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://attacker.example:8765") as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 421


async def test_bearer_token_and_security_headers(api, anon):
    r = await api.get("/profiles")
    assert r.status_code == 200
    assert r.headers["x-frame-options"] == "DENY" and "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store" and r.headers["x-correlation-id"]
    assert (await anon.get("/profiles", headers={"Authorization": "Bearer lds_bogus"})).status_code == 401
    created = (await api.post("/auth/tokens", json={"name": "ci"})).json()
    r = await anon.get("/profiles", headers={"Authorization": f"Bearer {created['token']}"})
    assert r.status_code == 200
    await api.delete(f"/auth/tokens/{created['id']}")
    assert (await anon.get("/profiles", headers={"Authorization": f"Bearer {created['token']}"})).status_code == 401


async def test_websocket_rejects_foreign_origin_and_anonymous(container, live_server):
    import websockets

    token = (container.settings.data_dir / "cli-token").read_text().strip()
    url = f"ws://{live_server}/api/v1/ws"
    for kwargs in ({"origin": "http://evil.example"}, {}):
        with pytest.raises(websockets.InvalidStatus) as e:  # closed before accept -> HTTP 403
            async with websockets.connect(url, **kwargs):
                pass
        assert e.value.response.status_code == 403
    async with websockets.connect(f"{url}?token={token}") as ws:
        await asyncio.sleep(0.1)
        container.bus.publish("test.event", n=1)
        assert '"test.event"' in await asyncio.wait_for(ws.recv(), 5)
    # a page served from another origin cannot ride on the session cookie
    with pytest.raises(websockets.InvalidStatus):
        async with websockets.connect(f"ws://{live_server}/api/v1/ws", origin="http://evil.example",
                                      additional_headers={"Cookie": "lds_session=whatever"}):
            pass


async def test_websocket_accepts_case_insensitive_bearer_header_and_rejects_non_bearer(api, container, live_server):
    import websockets

    token = (container.settings.data_dir / "cli-token").read_text().strip()
    url = f"ws://{live_server}/api/v1/ws"
    async with websockets.connect(url, additional_headers={"Authorization": f"bearer {token}"}) as ws:
        await asyncio.sleep(0.1)
        container.bus.publish("test.bearer", ok=True)
        assert '"test.bearer"' in await asyncio.wait_for(ws.recv(), 5)

    with pytest.raises(websockets.InvalidStatus) as e:
        async with websockets.connect(url, additional_headers={"Authorization": f"Basic {token}"}):
            pass
    assert e.value.response.status_code == 403

    # token_only WebSocket (/cdp) also accepts case-insensitive Bearer and refuses non-Bearer
    p = (await api.post("/profiles", json={"name": "cdp-ws"})).json()
    cdp_url = f"ws://{live_server}/api/v1/profiles/{p['id']}/cdp"
    with pytest.raises(websockets.InvalidStatus) as e:
        async with websockets.connect(cdp_url, additional_headers={"Authorization": f"Basic {token}"}):
            pass
    assert e.value.response.status_code == 403
    with pytest.raises(websockets.InvalidStatus) as e:
        async with websockets.connect(cdp_url, additional_headers={"Authorization": token}):
            pass
    assert e.value.response.status_code == 403
    async with websockets.connect(cdp_url, additional_headers={"Authorization": f"bearer {token}"}) as ws:
        # authenticated and accepted; closed with 4409 because the profile is not running
        with pytest.raises(websockets.ConnectionClosed) as closed:
            await asyncio.wait_for(ws.recv(), 5)
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 4409


async def test_screencast_reencodes_json_and_blocks_newline_injection(api, container, live_server):
    import json

    import websockets

    from lds.runtime.control import ControlServer

    p = (await api.post("/profiles", json={"name": "sc-ws"})).json()
    received: list[str] = []
    finished = asyncio.Event()

    async def handle(_params, reader: asyncio.StreamReader, _writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                received.append(line.decode())
        finally:
            finished.set()

    server = ControlServer(container.browsers.socket_path(p["id"]))
    server.streams["screencast"] = handle
    await server.start()
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    try:
        async with websockets.connect(
            f"ws://{live_server}/api/v1/profiles/{p['id']}/screencast",
            additional_headers={"Authorization": f"Bearer {token}"},
        ) as ws:
            await ws.send('{"type":"text","text":"line1\\nline2"}')
            # non-JSON frame with raw newline closes the socket instead of reaching the runtime pipe
            await ws.send('{"type":"x"}\n{"injected":true}')
            with pytest.raises(websockets.ConnectionClosed):
                await asyncio.wait_for(ws.recv(), 5)
        await asyncio.wait_for(finished.wait(), 5)
    finally:
        await server.stop()

    assert len(received) == 1
    assert received[0].count("\n") == 1
    assert json.loads(received[0]) == {"type": "text", "text": "line1\nline2"}
