"""Record input through the project's live view and run a saved flow via the scoped API."""

import json

import httpx
import pytest
import websockets

from tests.conftest import ADMIN, NATIVE_CHROME, chromium_or_skip
from tests.integration.test_agent_tools_browser import (
    page_log,
    stand,  # noqa: F401
    started,
    tools,
)
from tests.integration.test_live_share import until

pytestmark = pytest.mark.chromium


async def test_a_recorded_click_becomes_a_runnable_flow(api, container, live_server, stand):  # noqa: F811
    chromium_or_skip()
    pid = await started(api, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    assert (await tool("navigate", url=stand))["status"] == "loaded"
    box = (await tool("locate", target={"css": "#buy"}))["box"]
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    owner = (container.settings.data_dir / "cli-token").read_text().strip()
    endpoint = f"ws://{live_server}/api/v1/profiles/{pid}/screencast?token={owner}"
    async with websockets.connect(endpoint) as live:
        await until(live, "started")
        await live.send(json.dumps({"type": "record", "on": True}))
        assert (await until(live, "recording"))["active"]
        for phase in ("mousePressed", "mouseReleased"):
            await live.send(json.dumps({"type": "mouse", "event": phase, "x": x, "y": y, "button": "left"}))
        await live.send(json.dumps({"type": "record", "on": False}))
        step = (await until(live, "step"))["step"]
        assert step == {"type": "click", "target": {"css": "#buy"}}
        assert not (await until(live, "recording"))["active"]

    created = await api.post("/automation/flows", json={"name": "Record test", "steps": [step]})
    assert created.status_code == 201
    token, _ = await container.auth.create_token("workflow agent", "automation")
    async with httpx.AsyncClient(
        base_url=f"http://{live_server}/api/v1", headers={"Authorization": f"Bearer {token}"}
    ) as agent:
        queued = await agent.post(f"/automation/flows/{created.json()['id']}/run", json={"profile_id": pid})
        assert queued.status_code == 202, queued.text
        job_id = queued.json()["job_id"]
        await container.jobs.wait(job_id, timeout=10)
        job = (await agent.get(f"/jobs/{job_id}")).json()
        assert job["status"] == "succeeded" and len(job["result"]["steps"]) == 1
    clicks = [ev for ev in await page_log(container, pid) if ev["type"] == "click" and ev["target"] == "buy"]
    assert len(clicks) == 2


async def test_flow_editor_can_save_and_run_a_flow(api, container, live_server, stand):  # noqa: F811
    from playwright.async_api import async_playwright, expect

    chromium_or_skip()
    pid = await started(api, automation={"cdp_enabled": True})
    await container.auth.setup(container.setup_token, *ADMIN)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=NATIVE_CHROME, headless=True)
        page = await browser.new_page()
        await page.goto(f"http://{live_server}/#/automation")
        await page.get_by_label("Username").fill(ADMIN[0])
        await page.get_by_label("Password").fill(ADMIN[1])
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_role("heading", name="Automation", exact=True).wait_for()
        await page.get_by_label("Flow name").fill("Local workflow")
        await page.get_by_role("button", name="Add step").click()
        await page.get_by_label("URL", exact=True).fill(stand)
        await page.get_by_role("button", name="Save flow", exact=True).click()
        await page.get_by_label("Browser profile").select_option(pid)
        await page.get_by_role("button", name="Run flow", exact=True).click()
        await expect(page.get_by_role("status").filter(has_text="succeeded")).to_be_visible(timeout=10000)
        assert (await tools(api, pid)("tabs"))["tabs"][0]["url"] == stand
        await browser.close()
