"""The signed-in user and a guest view the same running tab through separate connections."""

import asyncio
import contextlib
import json
import time

import httpx
import pytest
import websockets

from lds.services import shares
from tests.conftest import NATIVE_CHROME, chromium_or_skip
from tests.integration.test_agent_tools_browser import (
    needs,
    stand,  # noqa: F401
    started,
    tools,
)

pytestmark = pytest.mark.chromium


async def until(sock, kind):
    async with asyncio.timeout(10):
        while (message := json.loads(await sock.recv()))["type"] != kind:
            pass
    return message


async def frames_for(live, seconds: float) -> int:
    """The live view's frames in `seconds`."""
    n, end = 0, asyncio.get_running_loop().time() + seconds
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout_at(end):
            while True:
                n += json.loads(await live.recv())["type"] == "frame"
    return n


async def test_a_live_view_of_a_tab_behind_another_keeps_its_frames(api, container, live_server, stand):  # noqa: F811
    """Patch 0082 (feature screencast_hidden): a tab another one covers is hidden, as Chrome makes it, and yet paints
    for the live view on it (Chrome's hidden-but-painting state); a window minimized while an agent works through the
    live view is the same case (test_desktop_session)."""
    from lds.runtime import control

    chromium_or_skip()
    needs("screencast_hidden")
    pid = await started(api, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    back = (await tool("open", url=stand))["target_id"]
    sock = container.browsers.socket_path(pid)

    async def page(js: str):
        got = await control.call(sock, "evaluate", {"expression": f"JSON.stringify({js})", "target_id": back})
        return json.loads(got)

    assert (await tool("wait", target={"css": "#buy"}))["status"] == "done"
    # the page changes once a second (a hidden page's timers run at most that often), so a painting page has frames
    await page("(setInterval(() => intro.textContent = Date.now(), 250), 1)")
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    live_path = f"ws://{live_server}/api/v1/profiles/{pid}/screencast?target_id={back}&token={token}"
    async with websockets.connect(live_path, max_size=None) as live:
        await until(live, "frame")
        await tool("open", url="about:blank")  # a tab in front of it
        await asyncio.sleep(1)
        if await page("document.visibilityState") != "hidden":
            pytest.skip("each tab is a window of its own in this display mode: none is behind another")
        assert await frames_for(live, 4) >= 2


async def test_a_guest_sees_one_tab_without_input_and_loses_access_on_revoke(api, container, live_server, stand):  # noqa: F811
    chromium_or_skip()
    pid = await started(api, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    target = (await tool("open", url="about:blank"))["target_id"]
    await tool("navigate", target_id=target, url=stand)
    path = f"/profiles/{pid}/shares"
    assert (await api.post(path, json={"target_id": "missing"})).status_code == 404
    r = await api.post(path, json={"target_id": target, "max_viewers": 1})
    assert r.status_code == 201, r.text
    link = r.json()
    guest_path = link["path"]
    socket = f"ws://{live_server}/api/v1{guest_path}/ws"
    async with httpx.AsyncClient(base_url=f"http://{live_server}") as guest:
        page = await guest.get(guest_path)
        assert page.status_code == 200 and "text/html" in page.headers["content-type"]
        assert "script-src 'sha256-" in page.headers["content-security-policy"]
        assert page.headers["referrer-policy"] == "no-referrer" and page.headers["cache-control"] == "no-store"
        assert "set-cookie" not in page.headers
        assert (await guest.get("/api/v1" + path)).status_code == 401
        with pytest.raises(websockets.InvalidStatus):
            await websockets.connect(socket, origin="https://foreign.invalid")

        token = (container.settings.data_dir / "cli-token").read_text().strip()
        owner_path = f"ws://{live_server}/api/v1/profiles/{pid}/screencast?target_id={target}&token={token}"
        async with websockets.connect(owner_path) as owner, websockets.connect(socket) as viewer:
            assert (await until(owner, "started"))["target_id"] == target
            assert (await until(viewer, "started"))["target_id"] == target
            assert (await until(owner, "frame"))["data"]
            assert (await until(viewer, "frame"))["data"]
            async with websockets.connect(socket) as extra:
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    await extra.recv()
                assert closed.value.rcvd.code == 4409
            await viewer.send(json.dumps({"type": "navigate", "url": "about:blank"}))
            await asyncio.sleep(0.2)
            tabs = (await tool("tabs"))["tabs"]
            assert next(tab for tab in tabs if tab["target_id"] == target)["url"] == stand
            assert (await api.delete(f"{path}/{link['id']}")).status_code == 200
            await asyncio.wait_for(viewer.wait_closed(), 5)
            assert viewer.close_code == 4410
            await owner.send(json.dumps({"type": "navigate", "url": stand + "#owner"}))
            async with asyncio.timeout(5):
                while True:
                    tabs = (await tool("tabs"))["tabs"]
                    if any(tab["target_id"] == target and tab["url"] == stand + "#owner" for tab in tabs):
                        break
                    await asyncio.sleep(0.05)
        assert (await guest.get(guest_path)).status_code == 404
    audit = str([row.__dict__ for row in await container.audit.list(200)])
    assert guest_path.split("/")[-1] not in audit


async def test_expiry_and_profile_stop_close_guest_sockets(api, container, live_server, stand):  # noqa: F811
    chromium_or_skip()
    pid = await started(api, automation={"cdp_enabled": True})
    target = (await tools(api, pid)("navigate", url=stand))["target_id"]
    path = f"/profiles/{pid}/shares"
    links = shares.of(container)
    first = (await api.post(path, json={"target_id": target})).json()
    async with websockets.connect(f"ws://{live_server}/api/v1{first['path']}/ws") as viewer:
        await until(viewer, "started")
        share = links.links[first["id"]]
        share.timer.cancel()
        share.expires_at = time.time() + 0.1
        share.timer = asyncio.get_running_loop().call_later(0.1, links._expire, share.id)
        await asyncio.wait_for(viewer.wait_closed(), 5)
        assert viewer.close_code == 4410
    second = (await api.post(path, json={"target_id": target})).json()
    async with websockets.connect(f"ws://{live_server}/api/v1{second['path']}/ws") as viewer:
        await until(viewer, "started")
        await api.post(f"/profiles/{pid}/stop", params={"wait": True})
        await asyncio.wait_for(viewer.wait_closed(), 5)
    assert (await api.get(path)).json() == []


async def test_share_page_renders_in_a_guest_browser(api, live_server, stand):  # noqa: F811
    from playwright.async_api import async_playwright

    chromium_or_skip()
    pid = await started(api, automation={"cdp_enabled": True})
    target = (await tools(api, pid)("navigate", url=stand))["target_id"]
    path = f"/profiles/{pid}/shares"
    link = (await api.post(path, json={"target_id": target})).json()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=NATIVE_CHROME, headless=True)
        page = await browser.new_page()
        await page.goto(f"http://{live_server}{link['path']}")
        canvas = page.get_by_role("img", name="Shared browser tab")
        await canvas.wait_for()
        # a selector, not wait_for_function: the page's CSP has no 'unsafe-eval' for Playwright's predicate, which
        # failed with an EvalError at times (2 of 6 runs on Windows)
        await page.locator("canvas[width]").wait_for()
        assert await canvas.get_attribute("tabindex") is None
        await api.delete(f"{path}/{link['id']}")
        await page.get_by_text("This link has ended").wait_for()
        await browser.close()
