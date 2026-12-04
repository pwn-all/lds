"""Follow a physical layout change between two local Chromium profiles."""

import asyncio
import json

import pytest
import websockets

from lds.runtime import control
from lds.services import sync
from tests.conftest import chromium_or_skip
from tests.integration.test_agent_tools_browser import (
    page_log,
    stand,  # noqa: F401
    started,
    tools,
)
from tests.integration.test_live_share import until

pytestmark = pytest.mark.chromium


async def test_synchronize_a_click_and_then_stop(api, container, live_server, stand):  # noqa: F811
    chromium_or_skip()
    leader = await started(api, automation={"cdp_enabled": True})
    follower = await started(api, automation={"cdp_enabled": True})
    lead = tools(api, leader)
    target = (await lead("navigate", url=stand))["target_id"]
    await tools(api, follower)("navigate", url=stand)
    follower_sock = container.browsers.socket_path(follower)
    await control.call(
        follower_sock,
        "evaluate",
        {
            "expression": "document.querySelector('#buy').style.marginLeft = '240px'",
        },
    )
    path = f"/profiles/{leader}/sync"
    r = await api.put(path, json={"target_id": "missing", "followers": [follower]})
    assert r.status_code == 404
    r = await api.put(path, json={"target_id": target, "followers": [follower]})
    assert r.status_code == 200 and [f["id"] for f in r.json()["followers"]] == [follower]

    box = (await lead("locate", target={"css": "#buy"}))["box"]
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    path_ws = f"ws://{live_server}/api/v1/profiles/{leader}/screencast?target_id={target}&token={token}"
    async with websockets.connect(path_ws) as ws:
        await until(ws, "started")
        await until(ws, "viewport")
        for phase in ("mousePressed", "mouseReleased"):
            await ws.send(json.dumps({"type": "mouse", "event": phase, "x": x, "y": y, "button": "left"}))
        async with asyncio.timeout(8):
            while not any(e["type"] == "click" and e["target"] == "buy" for e in await page_log(container, follower)):
                await asyncio.sleep(0.05)
        assert sync.of(container).groups[leader].followers[follower].anchored >= 1
        assert (await api.delete(path)).json()["leader"] is None
        await ws.send(json.dumps({"type": "navigate", "url": stand + "#leader"}))
        await asyncio.sleep(0.3)
        assert (await tools(api, follower)("tabs"))["tabs"][0]["url"] == stand
