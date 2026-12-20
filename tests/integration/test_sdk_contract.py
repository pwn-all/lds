from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from lds.automation import tools as agent_tools

ROOT = Path(__file__).resolve().parents[2]


def _load_python_sdk() -> Any:
    sdk_init = ROOT / "sdk" / "python" / "lds_client" / "__init__.py"
    spec = importlib.util.spec_from_file_location("lds_client", sdk_init)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def test_python_sdk_live_contract_and_token_scopes(api, container, live_server):
    sdk = _load_python_sdk()
    full_token = (container.settings.data_dir / "cli-token").read_text().strip()
    auto_token, _ = await container.auth.create_token("sdk-agent", "automation")
    base_url = f"http://{live_server}"

    p_auto = (await api.post("/profiles", json={"name": "sdk-auto", "automation": {"cdp_enabled": True}})).json()
    p_plain = (await api.post("/profiles", json={"name": "sdk-plain", "automation": {"cdp_enabled": False}})).json()
    flow_resp = await api.post(
        "/automation/flows",
        json={"name": "sdk-flow", "steps": [{"type": "wait", "value": "10"}]},
    )
    assert flow_resp.status_code in (200, 201), flow_resp.text
    flow = flow_resp.json()

    def exercise_full() -> None:
        client = sdk.Client(url=base_url, token=full_token, timeout=30)
        listed = client.profiles()
        assert {p["id"] for p in listed} == {p_auto["id"], p_plain["id"]}
        assert client.profile(p_auto["id"])["name"] == "sdk-auto"
        assert client.cdp_url(p_auto["id"]).startswith(f"ws://{live_server}/api/v1/profiles/{p_auto['id']}/cdp?token=")

        init = client.mcp("initialize", {"protocolVersion": "2025-11-25"})
        assert init["protocolVersion"] == "2025-11-25" and init["serverInfo"]["name"] == "lds"

        oa_tools = client.openai_tools()
        assert {t["function"]["name"] for t in oa_tools} == set(agent_tools.TOOLS)

        res = client.call_tool("profiles")
        assert res["isError"] is False
        body = json.loads(res["content"][0]["text"])
        assert len(body["profiles"]) == 2

        with pytest.raises(sdk.LdsError) as err:
            client.profile("nonexistent-id")
        assert err.value.status == 404 and err.value.code == "not_found" and err.value.correlation_id

    def exercise_automation() -> None:
        client = sdk.Client(url=base_url, token=auto_token, timeout=30)

        # Automation token sees automation flags via MCP, cannot call tools on non-automation profiles,
        # and cannot read settings, cookies, or non-automation profile details via REST
        res = client.call_tool("profiles")
        assert res["isError"] is False
        body = json.loads(res["content"][0]["text"])
        by_id = {p["profile_id"]: p for p in body["profiles"]}
        assert by_id[p_auto["id"]]["automation"] is True
        assert by_id[p_plain["id"]]["automation"] is False

        denied = client.call_tool("tabs", {"profile_id": p_plain["id"]})
        assert denied["isError"] is True and "automation" in denied["content"][0]["text"].lower()

        for method, path in (
            ("GET", "settings/diagnostics"),
            ("GET", "networks/settings"),
            ("GET", "auth/tokens"),
            ("GET", f"profiles/{p_auto['id']}/cookies"),
            ("GET", f"profiles/{p_plain['id']}/runtime"),
            ("POST", f"profiles/{p_plain['id']}/start"),
        ):
            with pytest.raises(sdk.LdsError) as err:
                client.request(method, path)
            assert err.value.status == 403 and err.value.code == "token_scope", (method, path, err.value)

        # Automation token cannot run a flow on a profile without Automation enabled
        with pytest.raises(sdk.LdsError) as err:
            client.run_flow(flow["id"], p_plain["id"])
        assert err.value.code == "automation_disabled"

        # Automation token can run a flow on an automation-enabled profile and poll its job
        run = client.run_flow(flow["id"], p_auto["id"])
        job = client.wait_job(run["job_id"], timeout=30, poll=0.05)
        assert job["id"] == run["job_id"] and job["status"] == "succeeded"

    await asyncio.to_thread(exercise_full)
    await asyncio.to_thread(exercise_automation)
