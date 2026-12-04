"""The SDKs (sdk/python, sdk/node, sdk/rust) against a running profile with an automation token; Playwright,
Puppeteer and chromiumoxide read document.title through the SDK's cdp_url with a full token (the raw relay is full
scope only).

Test-only tools live outside LDS's environments: LDS_PUPPETEER_CORE (the path of a puppeteer-core package),
LDS_SDK_RUST_BIN (a directory with lds-sdk-live and lds-cdp-title, built from sdk/rust: `cargo build --release
--examples --features cdp-example`); the Node SDK needs sdk/node/dist (`frontend/node_modules/.bin/tsc -p sdk/node`).
Each test skips with the reason when its tool is missing."""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from tests.conftest import chromium_or_skip
from tests.integration.test_agent_tools_browser import stand, started  # noqa: F401 (fixture)

pytestmark = pytest.mark.chromium
SDK = Path(__file__).resolve().parents[2] / "sdk"
EXPECTED = {"navigate": "loaded", "title": "Agent stand", "http_status": 200, "clicked": "button#buy", "jpeg": True,
            "error": {"code": "obscured", "status": 409}}  # fmt: skip


@pytest.fixture
async def agent(api, container, live_server, stand):  # noqa: F811
    chromium_or_skip()
    pid = await started(api, automation={"cdp_enabled": True})
    token, _ = await container.auth.create_token("sdk", "automation")
    env = {**os.environ, "LDS_URL": f"http://{live_server}", "LDS_TOKEN": token}
    full = (container.settings.data_dir / "cli-token").read_text().strip()
    return {"pid": pid, "token": token, "env": env, "url": f"http://{live_server}", "stand": stand,
            "full": full, "full_env": {**env, "LDS_TOKEN": full}}  # fmt: skip


def full_cdp_url(a: dict) -> str:
    sys.path.insert(0, str(SDK / "python"))
    from lds_client import Client

    return Client(a["url"], token=a["full"]).cdp_url(a["pid"])


async def run(argv: list[str], env: dict, cwd: Path | None = None) -> dict:
    proc = await asyncio.create_subprocess_exec(*argv, env=env, cwd=cwd, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)  # fmt: skip
    out, err = await asyncio.wait_for(proc.communicate(), 300)
    assert proc.returncode == 0, err.decode()[-3000:]
    return json.loads(out.decode().splitlines()[-1])


def python_sdk(a: dict) -> dict:
    sys.path.insert(0, str(SDK / "python"))
    from lds_client import Client, LdsError

    lds = Client(a["url"], token=a["token"])
    out = {
        "navigate": lds.navigate(a["pid"], a["stand"])["status"],
        "title": lds.snapshot(a["pid"])["title"],
        "http_status": lds.page_connection(a["pid"])["observation"]["http_status"],
        "clicked": lds.click(a["pid"], {"role": "button", "name": "Buy now", "exact": True})["node"],
        "jpeg": lds.screenshot(a["pid"])[:2] == b"\xff\xd8",
    }
    try:
        lds.click(a["pid"], {"css": "#covered"})
    except LdsError as e:
        out["error"] = {"code": e.code, "status": e.status}
    try:
        lds.request("DELETE", f"profiles/{a['pid']}")
    except LdsError as e:
        out["delete"] = e.code
    out["cdp_url"] = lds.cdp_url(a["pid"])
    return out


async def test_the_python_sdk(agent):
    out = await asyncio.to_thread(python_sdk, agent)  # urllib blocks: the server runs in this loop
    assert {k: out[k] for k in EXPECTED} == EXPECTED and out["delete"] == "token_scope"


async def test_playwright_reads_the_title_through_cdp_url(agent):
    from playwright.async_api import async_playwright

    out = await asyncio.to_thread(python_sdk, agent)  # the tab at the stand page
    with pytest.raises(Exception, match="403"):  # an automation token: closed before accept
        async with async_playwright() as pw:
            await pw.chromium.connect_over_cdp(out["cdp_url"], timeout=10_000)
    url = full_cdp_url(agent)
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(url)
        page = next(p for c in browser.contexts for p in c.pages if p.url == agent["stand"])
        assert await page.evaluate("document.title") == "Agent stand"
        await browser.close()  # the relay client's connection, not the profile's browser


def node() -> str:
    if not (exe := shutil.which("node")):
        pytest.skip("no node on PATH")
    if not (SDK / "node" / "dist" / "index.js").exists():
        pytest.skip("sdk/node/dist is not built: frontend/node_modules/.bin/tsc -p sdk/node")
    return exe


async def test_the_node_sdk(agent):
    env = {k: v for k, v in agent["env"].items() if k != "LDS_PUPPETEER_CORE"}
    out = await run([node(), "test/live.mjs", agent["pid"], agent["stand"]], env, cwd=SDK / "node")
    assert {k: out[k] for k in EXPECTED} == EXPECTED and "puppeteer_title" not in out


async def test_puppeteer_reads_the_title_through_cdp_url(agent):
    if not (core := os.environ.get("LDS_PUPPETEER_CORE")):
        pytest.skip("LDS_PUPPETEER_CORE: the path of a pinned puppeteer-core package (npm install in a private dir)")
    env = {**agent["full_env"], "LDS_PUPPETEER_CORE": core}
    out = await run([node(), "test/live.mjs", agent["pid"], agent["stand"]], env, cwd=SDK / "node")
    assert out["puppeteer_title"] == "Agent stand"


def rust_bin(name: str) -> str:
    if not (d := os.environ.get("LDS_SDK_RUST_BIN")) or not (Path(d) / name).exists():
        pytest.skip(
            f"LDS_SDK_RUST_BIN: a directory with {name} (cargo build --release --examples --features cdp-example)"
        )
    return str(Path(d) / name)


async def test_the_rust_sdk(agent):
    out = await run([rust_bin("lds-sdk-live"), agent["pid"], agent["stand"]], agent["env"])
    assert {k: out[k] for k in EXPECTED} == EXPECTED and out["profiles"] >= 1


async def test_chromiumoxide_reads_the_title_through_cdp_url(agent):
    exe = rust_bin("lds-cdp-title")
    await asyncio.to_thread(python_sdk, agent)  # the tab at the stand page
    proc = await asyncio.create_subprocess_exec(exe, agent["pid"], agent["stand"],
                                                env=agent["full_env"], stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)  # fmt: skip
    out, err = await asyncio.wait_for(proc.communicate(), 120)
    assert proc.returncode == 0, err.decode()[-2000:]
    assert out.decode().strip() == "Agent stand"


async def test_python_sdk_runs_and_waits_for_a_saved_flow(agent, api):
    sys.path.insert(0, str(SDK / "python"))
    from lds_client import Client

    steps = [
        {"type": "goto", "value": agent["stand"]},
        {"type": "type", "target": {"css": "#q"}, "value": "{{q}}"},
    ]
    flow = await api.post("/automation/flows", json={"name": "sdk", "steps": steps})
    assert flow.status_code == 201, flow.text

    def run_flow():
        client = Client(agent["url"], token=agent["token"])
        job = client.run_flow(flow.json()["id"], agent["pid"], vars={"q": "hello"})
        return client.wait_job(job["job_id"], timeout=20, poll=0.1)

    result = await asyncio.to_thread(run_flow)
    assert result["status"] == "succeeded" and len(result["result"]["steps"]) == 2
