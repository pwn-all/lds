"""The pinned reference MCP client (mcp 2.3.0, pyproject dev) drives a running profile over `lds mcp` (stdio) and over
HTTP (POST /api/v1/mcp) with an automation token; a handoff ends with Done from a person's session.

The client runs in its own interpreter, LDS_MCP_PYTHON (a venv with mcp==2.3.0), so its dependencies never mix with
LDS's; the test skips without it."""

import asyncio
import json
import os
import sys
import textwrap

import httpx
import pytest

from lds.automation import handoff
from tests.conftest import ADMIN, chromium_or_skip
from tests.integration.test_agent_tools_browser import stand, started  # noqa: F401 (fixture)

pytestmark = pytest.mark.chromium

CLIENT = textwrap.dedent(
    """
    import asyncio, json, os, sys
    import httpx2
    from mcp import Client, StdioServerParameters
    from mcp.client.streamable_http import streamable_http_client

    async def main():
        steps = json.loads(os.environ["MCP_STEPS"])
        if sys.argv[1] == "http":
            http = httpx2.AsyncClient(headers={"Authorization": "Bearer " + os.environ["LDS_TOKEN"]}, timeout=150)
            server = streamable_http_client(os.environ["MCP_URL"], http_client=http)
        else:
            server = StdioServerParameters(command=os.environ["BRIDGE_PYTHON"], args=json.loads(os.environ["BRIDGE_ARGS"]),
                                           env={k: os.environ[k] for k in ("LDS_TOKEN", "PYTHONPATH", "HOME", "PATH")})
        out = {"results": []}
        async with Client(server, read_timeout_seconds=150) as c:
            out["protocol"] = c.protocol_version
            out["tools"] = sorted(t.name for t in (await c.list_tools()).tools)
            for name, args in steps:
                r = await c.call_tool(name, args)
                out["results"].append({"name": name, "error": r.is_error,
                                       "content": [b.model_dump(mode="json", by_alias=True) for b in r.content]})
        print(json.dumps(out))

    asyncio.run(main())
    """
)


def mcp_python() -> str:
    python = os.environ.get("LDS_MCP_PYTHON")
    if not python:
        pytest.skip("LDS_MCP_PYTHON: an interpreter with the pinned client (pip install mcp==2.3.0 in a private venv)")
    return python


async def run_client(kind: str, steps: list, env: dict) -> dict:
    proc = await asyncio.create_subprocess_exec(
        mcp_python(), "-c", CLIENT, kind, env={**env, "MCP_STEPS": json.dumps(steps)},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    out, err = await asyncio.wait_for(proc.communicate(), 600)
    assert proc.returncode == 0, err.decode()[-3000:]
    return json.loads(out.decode().splitlines()[-1])


def texts(result: dict) -> list[str]:
    return [b["text"] for b in result["content"] if b["type"] == "text"]


async def test_the_pinned_client_over_stdio_and_http(api, container, live_server, stand):  # noqa: F811
    chromium_or_skip()
    mcp_python()
    pid = await started(api, automation={"cdp_enabled": True})
    token, _ = await container.auth.create_token("claude", "automation")
    env = {
        "LDS_TOKEN": token,
        "MCP_URL": f"http://{live_server}/api/v1/mcp",
        "BRIDGE_PYTHON": sys.executable,
        "BRIDGE_ARGS": json.dumps(
            [
                "-m",
                "lds.cli.main",
                "--data-dir",
                str(container.settings.data_dir),
                "mcp",
                "--url",
                f"http://{live_server}",
            ]
        ),
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
        "HOME": os.environ.get("HOME", "/"),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    }
    p = {"profile_id": pid}
    stdio = await run_client("stdio", [
        ["profiles", {}], ["start", p], ["navigate", {**p, "url": stand}], ["page_connection", p], ["snapshot", p],
        ["click", {**p, "target": {"role": "button", "name": "Buy now", "exact": True}}],
        ["type", {**p, "text": "hello", "target": {"css": "#q"}}], ["click", {**p, "target": {"css": "#covered"}}],
        ["screenshot", p], ["extract", {**p, "target": {"css": "#intro"}}],
    ], env)  # fmt: skip
    assert stdio["protocol"] == "2025-11-25" and {"snapshot", "click", "handoff", "profiles"} <= set(stdio["tools"])
    by = {r["name"]: r for r in stdio["results"]}
    assert pid in texts(by["profiles"])[0] and json.loads(texts(by["start"])[0]) == {"status": "running"}
    assert json.loads(texts(by["page_connection"])[0])["observation"]["http_status"] == 200
    assert texts(by["snapshot"])[0].startswith('- RootWebArea "Agent stand"')
    covered = [r for r in stdio["results"] if r["name"] == "click"][1]
    assert covered["error"] and texts(covered)[0].startswith("obscured: div#overlay covers")
    assert (
        by["screenshot"]["content"][0]["type"] == "image" and by["screenshot"]["content"][0]["mimeType"] == "image/jpeg"
    )
    assert texts(by["extract"])[0] == "The quick brown fox jumps over the lazy dog."

    await container.auth.setup(container.setup_token, *ADMIN)
    raw, sess = await container.auth.login(*ADMIN, "test")
    person = httpx.AsyncClient(base_url=f"http://{live_server}/api/v1", cookies={"lds_session": raw},
                               headers={"X-CSRF-Token": sess.csrf_token, "Origin": f"http://{live_server}"})  # fmt: skip

    async def answer_done():
        path = f"/profiles/{pid}/handoff"
        while (pending := handoff.view(pid)) is None:
            await asyncio.sleep(0.1)
        async with httpx.AsyncClient(base_url=person.base_url, headers={"Authorization": f"Bearer {token}"}) as agent:
            assert (await agent.post(f"/profiles/{pid}/agent/snapshot", json={})).json()["code"] == "handoff_pending"
            assert (await agent.post(f"/profiles/{pid}/stop")).json()["code"] == "handoff_pending"
        r = await person.post(path, json={"action": "done", "request_id": "stale"})
        assert r.status_code == 409, r.text
        r = await person.post(path, json={"action": "done", "request_id": pending["request_id"]})
        assert r.status_code == 200, r.text

    answering = asyncio.create_task(answer_done())
    http = await run_client("http", [
        ["snapshot", p], ["handoff", {**p, "message": "Please review the consent dialog", "timeout_s": 120}],
        ["stop", p],
    ], env)  # fmt: skip
    await answering
    await person.aclose()
    by = {r["name"]: r for r in http["results"]}
    assert http["protocol"] == "2025-11-25" and not by["snapshot"]["error"]
    assert json.loads(texts(by["handoff"])[0]) == {"status": "done", "by": ADMIN[0]}
    assert json.loads(texts(by["stop"])[0])["status"] == "STOPPED"

    rows = [e for e in (await api.get("/events", params={"limit": 300})).json()]
    tools = [e for e in rows if e["action"] == "automation.tool"]
    assert {e["actor"] for e in tools} == {"token:claude"}
    assert {e["details"]["tool"] for e in tools} >= {"start", "navigate", "snapshot", "click", "type", "stop"}
    typed = next(e for e in tools if e["details"]["tool"] == "type")
    assert typed["details"]["args"] == {"text_length": 5, "target": {"css": "#q"}}
    ends = [(e["actor"], e["details"]["state"]) for e in rows if e["action"] == "automation.handoff"]
    assert ends == [(ADMIN[0], "done"), ("token:claude", "pending")]
