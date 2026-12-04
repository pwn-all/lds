"""Saved flow execution over REST and MCP, using the browser tool boundary."""

import asyncio
import json

from lds.automation import flows
from lds.core.errors import LdsError


async def create_profile(api, *, enabled=True):
    response = await api.post("/profiles", json={"name": "Test profile", "automation": {"cdp_enabled": enabled}})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def create_flow(api, steps):
    response = await api.post("/automation/flows", json={"name": "Test flow", "steps": steps})
    assert response.status_code == 201, response.text
    return response.json()


async def test_saved_run_uses_its_original_steps_and_numbering(api, container, monkeypatch):
    seen = []
    original = flows.run_job
    gate = asyncio.Event()

    async def hold(c, ctx):
        await gate.wait()
        return await original(c, ctx)

    async def run_tool(_c, name, args, _actor, subject):
        seen.append((subject.id, name, args))
        return {}

    container.jobs.register(flows.KIND, lambda ctx: hold(container, ctx))
    monkeypatch.setattr(flows.T, "call_tool", run_tool)
    profile_id = await create_profile(api)
    flow = await create_flow(api, [{"type": "press", "key": "Enter"}, {"type": "type", "value": "Hello {{user}}"}])
    endpoint = f"/automation/flows/{flow['id']}"
    start = await api.post(
        f"{endpoint}/run",
        json={
            "profile_id": profile_id,
            "only": 1,
            "vars": {"user": "default"},
            "rows": [{"user": "Ada"}, {"user": "Lin"}],
        },
    )
    assert start.status_code == 202, start.text
    job_id = start.json()["job_id"]
    assert (await api.delete(endpoint)).status_code == 204
    gate.set()
    job = await container.jobs.wait(job_id, timeout=5)
    assert job.status == "succeeded", job.error
    typed = [(profile_id, "type", {"text": f"Hello {n}", "input": "natural"}) for n in ("Ada", "Lin")]
    assert seen == typed
    assert [(s["row"], s["step"]) for s in job.result["steps"]] == [(0, 1), (1, 1)]
    result = (await api.get(f"/jobs/{job_id}")).json()
    assert result["params"] == {"flow_id": flow["id"], "profile_id": profile_id, "only": 1}


async def test_running_flows_do_not_interleave_on_a_profile(api, container, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def run_tool(*_args):
        entered.set()
        await release.wait()
        return {}

    monkeypatch.setattr(flows.T, "call_tool", run_tool)
    profile_id = await create_profile(api)
    flow = await create_flow(api, [{"type": "press", "key": "Enter"}])
    run = f"/automation/flows/{flow['id']}/run"

    async def submit():
        response = await api.post(run, json={"profile_id": profile_id})
        assert response.status_code == 202, response.text
        return response.json()["job_id"]

    first = await submit()
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        second = await container.jobs.wait(await submit(), timeout=5)
        assert second.error["code"] == "flow_busy"
        await api.post(f"/jobs/{first}/cancel")
        assert (await container.jobs.wait(first, timeout=5)).status == "cancelled"
    finally:
        release.set()
    assert (await container.jobs.wait(await submit(), timeout=5)).status == "succeeded"


async def test_required_failure_keeps_results_and_screenshot(api, container, monkeypatch):
    async def run_tool(_c, name, _args, _actor, _subject):
        if name == "screenshot":
            return {"data": "/9j/2Q=="}
        raise LdsError("not_found", "button unavailable", status=404)

    monkeypatch.setattr(flows.T, "call_tool", run_tool)
    profile_id = await create_profile(api)
    flow = await create_flow(
        api,
        [
            {"type": "click", "target": {"css": "#dismiss"}, "optional": True},
            {"type": "wait", "value": "²"},
            {"type": "press", "key": "Enter"},
        ],
    )
    response = await api.post(f"/automation/flows/{flow['id']}/run", json={"profile_id": profile_id})
    assert response.status_code == 202, response.text
    job = await container.jobs.wait(response.json()["job_id"], timeout=5)
    assert job.status == "failed"
    details = job.error["details"]
    assert details["code"] == "bad_step"
    assert details["step"] == 1
    assert details["steps"][0]["skipped"] is True
    shot = await api.get(f"/automation/runs/{job.id}/{details['screenshot']}")
    assert shot.status_code == 200 and shot.headers["content-type"] == "image/jpeg"


async def test_automation_token_runs_saved_flows_but_cannot_edit_or_resolve_secrets(api, container):
    profile_id = await create_profile(api)
    manual_id = await create_profile(api, enabled=False)
    flow = await create_flow(api, [{"type": "wait", "value": "0"}])
    token, _ = await container.auth.create_token("flows", "automation")
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = f"/automation/flows/{flow['id']}"
    assert (await api.get(endpoint, headers=headers)).status_code == 200
    assert (await api.put(endpoint, json={"name": "Edited"}, headers=headers)).status_code == 403
    assert (await api.delete(endpoint, headers=headers)).status_code == 403
    assert (
        await api.post("/automation/modules", files={"file": ("demo.wasm", b"wasm")}, headers=headers)
    ).status_code == 403
    assert (await api.post(f"{endpoint}/run", headers=headers, json={"profile_id": manual_id})).json()[
        "code"
    ] == "automation_disabled"
    invalid = await api.post(
        f"{endpoint}/run",
        headers=headers,
        json={
            "profile_id": profile_id,
            "rows": [{"password": "secret:9ff7d564-77c3-4e81-9616-dafc38622042"}],
        },
    )
    assert invalid.status_code == 403
    assert invalid.json()["code"] == "flow_secret_scope"

    async def mcp(name: str, arguments: dict) -> dict:
        response = await api.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert response.status_code == 200, response.text
        return response.json()["result"]

    available = await mcp("flows", {})
    assert json.loads(available["content"][0]["text"])["flows"][0]["flow_id"] == flow["id"]
    args = {"flow_id": flow["id"], "profile_id": profile_id}
    denied = await mcp("run_flow", {**args, "vars": {"password": "secret:9ff7d564-77c3-4e81-9616-dafc38622042"}})
    assert denied["structuredContent"]["code"] == "flow_secret_scope"
    run = await mcp("run_flow", args)
    assert not run["isError"] and json.loads(run["content"][0]["text"])["status"] == "succeeded"

    response = await api.post(f"{endpoint}/run", headers=headers, json={"profile_id": profile_id, "only": 1})
    assert response.status_code == 422 and response.json()["code"] == "bad_step"


async def test_wasm_can_propose_steps_and_runs_separately_from_secrets(api, container, monkeypatch):
    from pathlib import Path

    import pytest

    wasmtime = pytest.importorskip("wasmtime")
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "automation"
    for name in ("echo", "pick"):
        data = wasmtime.wat2wasm((fixtures / f"{name}.wat").read_text())
        upload = await api.post("/automation/modules", files={"file": (f"{name}.wasm", bytes(data))})
        assert upload.status_code == 201, upload.text

    clicked = []

    async def tool(_c, name, args, _actor, _subject):
        if name == "extract":
            return {"text": "Press the button labelled Submit", "target_id": "page"}
        if name == "tabs":
            return {"tabs": [{"target_id": "page", "url": "http://127.0.0.1/", "title": "Test stand"}]}
        assert name == "click"
        clicked.append(args["target"])
        return {}

    monkeypatch.setattr(flows.T, "call_tool", tool)
    secret = await container.secrets.create("test", "password", "test-credential")
    profile_id = await create_profile(api)
    flow = await create_flow(
        api,
        [
            {"type": "wasm", "module": "pick"},
            {"type": "wasm", "module": "echo", "input": "{{choice}}"},
        ],
    )
    response = await api.post(
        f"/automation/flows/{flow['id']}/run",
        json={
            "profile_id": profile_id,
            "vars": {"password": f"secret:{secret.id}", "public": "example"},
        },
    )
    assert response.status_code == 422 and response.json()["code"] == "flow_secret_scope"
    response = await api.post(
        f"/automation/flows/{flow['id']}/run",
        json={"profile_id": profile_id, "vars": {"public": "example"}},
    )
    assert response.status_code == 202, response.text
    job = await container.jobs.wait(response.json()["job_id"], timeout=10)
    assert job.status == "succeeded", job.error
    assert clicked == [{"role": "button", "name": "Submit", "fragile": False, "exact": True}]
    steps = job.result["steps"]
    assert [(s["step"], s["sub"]) for s in steps] == [(0, None), (0, 0), (1, None)]
    assert steps[-1]["value"]["vars"] == {"choice": "Submit", "public": "example"}
    assert steps[-1]["value"]["input"] == "Submit"
    token, _ = await container.auth.create_token("flow reader", "automation")
    public = await api.get(f"/jobs/{job.id}", headers={"Authorization": f"Bearer {token}"})
    assert public.status_code == 200 and "vars" not in public.json()["params"]
