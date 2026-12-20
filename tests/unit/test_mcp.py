"""MCP over HTTP (lds.api.mcp) and the stdio bridge `lds mcp` (lds.cli.mcp)."""

import asyncio
import io
import json
import os
import sys
import tomllib
from pathlib import Path

import httpx

from lds.api import mcp as M
from lds.automation import agent_tools, handoff
from lds.automation import tools as T
from lds.cli import mcp as bridge_cli

ROOT = Path(__file__).resolve().parents[2]
PINNED = "2.3.0"  # the reference client in pyproject's dev extra
PINNED_HANDSHAKE = "2025-11-25"  # its newest initialize version (mcp_types.version.LATEST_HANDSHAKE_VERSION)


def rpc(method, params=None, rid=1):
    return {"jsonrpc": "2.0", "id": rid, "method": method, **({"params": params} if params is not None else {})}


async def result(api, method, params=None, **kw):
    r = await api.post("/mcp", json=rpc(method, params), **kw)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["jsonrpc"] == "2.0" and body["id"] == 1, body
    return body


async def call(api, name, **arguments):
    body = await result(api, "tools/call", {"name": name, "arguments": arguments})
    return body["result"]


def test_the_versions_include_the_pinned_client_s():
    dev = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]["dev"]
    assert f"mcp=={PINNED}" in dev
    assert M.PROTOCOL_VERSIONS[0] == PINNED_HANDSHAKE and len(set(M.PROTOCOL_VERSIONS)) == len(M.PROTOCOL_VERSIONS)
    if python := os.environ.get("LDS_MCP_PYTHON"):  # the pinned client's own constant, when its venv is at hand
        import subprocess

        out = subprocess.run([python, "-c", "import mcp_types.version as v, importlib.metadata as m; "
                              "print(v.LATEST_HANDSHAKE_VERSION, m.version('mcp'))"],
                             capture_output=True, text=True, check=True).stdout.split()  # fmt: skip
        assert out == [PINNED_HANDSHAKE, PINNED]


async def test_initialize_ping_and_notifications(api):
    init = (await result(api, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "t", "version": "1"}}))["result"]  # fmt: skip
    assert init["protocolVersion"] == "2025-06-18" and init["serverInfo"]["name"] == "lds"
    assert init["capabilities"] == {"tools": {"listChanged": False}} and "handoff" in init["instructions"]
    later = (await result(api, "initialize", {"protocolVersion": "2099-01-01"}))["result"]
    assert later["protocolVersion"] == M.PROTOCOL_VERSIONS[0]  # unknown: the newest we speak
    assert (await result(api, "ping"))["result"] == {}
    r = await api.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (r.status_code, r.content) == (202, b"")
    r = await api.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "result": {}})  # a response to us: accepted
    assert r.status_code == 202
    r = await api.post("/mcp", json=rpc("ping"), headers={"MCP-Protocol-Version": "2025-11-25"})
    assert r.status_code == 200
    r = await api.post("/mcp", json=rpc("ping"), headers={"MCP-Protocol-Version": "1999-01-01"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32600


async def test_tools_list_has_every_tool_with_its_input_schema(api):
    tools = (await result(api, "tools/list"))["result"]["tools"]
    assert {t["name"] for t in tools} == set(T.TOOLS)
    for t in tools:
        assert t["inputSchema"] == T.input_schema(t["name"]) and t["description"], t["name"]
    click = next(t for t in tools if t["name"] == "click")
    assert click["inputSchema"]["required"][0] == "profile_id" and "target" in click["inputSchema"]["required"]
    assert "profile_id" not in next(t for t in tools if t["name"] == "profiles")["inputSchema"]["properties"]


async def test_protocol_and_tool_errors(api):
    for method in ("server/discover", "resources/list", "prompts/list"):  # discover: clients fall back to initialize
        body = (await api.post("/mcp", json=rpc(method))).json()
        assert body["error"]["code"] == -32601 and body["id"] == 1
    body = (await api.post("/mcp", json=rpc("tools/call", {"name": "nope"}))).json()
    assert body["error"]["code"] == -32602
    r = await api.post("/mcp", content=b"{nope", headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700
    r = await api.post("/mcp", json=[rpc("ping")])
    assert r.status_code == 400 and r.json()["error"]["code"] == -32600
    bad = await call(api, "click", profile_id="p1", target={"css": "a", "text": "secret"})
    assert bad["isError"] and bad["structuredContent"]["code"] == "bad_arguments" and "secret" not in json.dumps(bad)
    manual = (await api.post("/profiles", json={"name": "manual"})).json()
    off = await call(api, "snapshot", profile_id=manual["id"])
    assert off["isError"] and off["structuredContent"]["code"] == "automation_disabled"
    assert off["structuredContent"]["status"] == 409 and "hint: turn on Automation" in off["content"][0]["text"]
    both = await call(api, "tabs", profile_id="a", session_id="b")
    assert both["isError"] and both["structuredContent"]["code"] == "bad_arguments"
    listed = await call(api, "profiles")
    assert not listed["isError"]
    rows = json.loads(listed["content"][0]["text"])["profiles"]
    assert {"profile_id": manual["id"], "name": "manual", "status": "CREATED", "automation": False,
            "mode": "off"} in rows  # fmt: skip


async def test_only_a_bearer_token_from_no_foreign_origin(api, anon, container):
    assert (await anon.post("/mcp", json=rpc("ping"))).status_code == 401
    await container.auth.setup(container.setup_token, "admin", "correct horse battery")
    raw, sess = await container.auth.login("admin", "correct horse battery", "test")
    anon.cookies.set("lds_session", raw)
    for headers in ({}, {"X-CSRF-Token": sess.csrf_token}):  # a session (with or without CSRF) is not a token
        r = await anon.post("/mcp", json=rpc("ping"), headers=headers)
        assert r.status_code == 401 and r.json()["code"] == "unauthenticated"
    anon.cookies.clear()
    r = await api.post("/mcp", json=rpc("ping"), headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "bad_origin"  # DNS rebinding: refused with a token too
    assert (await api.post("/mcp", json=rpc("ping"), headers={"Origin": "http://127.0.0.1:8765"})).status_code == 200
    assert (await api.get("/mcp")).status_code == 405
    auto, _ = await container.auth.create_token("agent", "automation")
    r = await anon.post("/mcp", json=rpc("tools/list"), headers={"Authorization": f"Bearer {auto}"})
    assert r.status_code == 200 and r.json()["result"]["tools"]


async def test_every_wait_is_capped_and_answers_waiting(api, monkeypatch):
    assert agent_tools.MAX_WAIT_S == 120 and M.CALL_LIMIT_S < bridge_cli.TIMEOUT_S == 150
    assert T.WaitArgs.model_fields["timeout_ms"].metadata[-1].le == 120_000
    monkeypatch.setattr(handoff, "MAX_WAIT_S", 0.2)

    async def running_automation(_container, _profile):
        return "automation"

    monkeypatch.setattr(handoff, "run_mode", running_automation)
    p = (await api.post("/profiles", json={"name": "auto", "automation": {"cdp_enabled": True}})).json()
    res = await call(api, "handoff", profile_id=p["id"], message="log in please", timeout_s=900)
    out = json.loads(res["content"][0]["text"])
    assert not res["isError"] and out["status"] == "waiting" and 890 < out["left_s"] <= 900
    conflict = await call(api, "handoff", profile_id=p["id"], message="other", timeout_s=5)
    assert conflict["structuredContent"]["code"] == "handoff_pending"
    continued = await call(api, "handoff", profile_id=p["id"], message="log in please", timeout_s=5)
    again = json.loads(continued["content"][0]["text"])
    assert again["status"] == "waiting" and again["left_s"] > 800  # the same request continues
    blocked = await call(api, "click", profile_id=p["id"], target={"xy": [1, 1]})
    assert blocked["structuredContent"]["code"] == "handoff_pending"
    handoff.PENDING.pop(p["id"])


async def test_handoff_cancels_when_profile_stops_or_crashes(api, container, monkeypatch):
    async def running_automation(_container, _profile):
        return "automation"

    monkeypatch.setattr(handoff, "run_mode", running_automation)
    p = (await api.post("/profiles", json={"name": "auto-stop", "automation": {"cdp_enabled": True}})).json()
    await container.profiles.set_status(p["id"], "RUNNING", force=True)

    task = asyncio.create_task(call(api, "handoff", profile_id=p["id"], message="sign in", timeout_s=300))
    for _ in range(50):
        if handoff.view(p["id"]) is not None:
            break
        await asyncio.sleep(0.02)
    assert handoff.view(p["id"]) is not None

    await container.profiles.set_status(p["id"], "CRASHED", "browser died", force=True)
    assert handoff.view(p["id"]) is None
    res = await asyncio.wait_for(task, 5)
    out = json.loads(res["content"][0]["text"])
    assert not res["isError"] and out == {"status": "cancelled", "by": "system"}
    assert handoff.view(p["id"]) is None
    await handoff.require_available(container, p["id"])  # start is no longer blocked by handoff_pending


def test_a_screenshot_is_image_content_and_a_snapshot_plain_text():
    shot = M.tool_result("screenshot", {"target_id": "T", "mime": "image/jpeg", "data": "/9j/"})
    assert shot["content"][0] == {"type": "image", "data": "/9j/", "mimeType": "image/jpeg"}
    assert json.loads(shot["content"][1]["text"]) == {"target_id": "T", "mime": "image/jpeg"}
    snap = M.tool_result("snapshot", {"text": '- button "Buy" [ref=3]', "truncated": False})
    assert snap["content"][0] == {"type": "text", "text": '- button "Buy" [ref=3]'}


def test_the_bridge_prints_one_line_per_request_and_nothing_for_notifications():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        msg = sent[-1]
        if "id" not in msg:
            return httpx.Response(202)
        if msg["method"] == "secret":
            return httpx.Response(401, json={"code": "unauthenticated", "message": "log in or send an API token"})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": msg["method"]}})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    out = io.StringIO()
    lines = [json.dumps(rpc("initialize", rid=1)) + "\n", json.dumps({"jsonrpc": "2.0", "method": "n/initialized"}) + "\n",
             "\n", json.dumps(rpc("tools/list", rid="b")) + "\n", json.dumps(rpc("secret", rid=3)) + "\n", "{bad\n"]  # fmt: skip
    bridge_cli.bridge(lines, out, lambda body: http.post("http://lds/api/v1/mcp", content=body))
    printed = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(sent) == 4 and [m.get("id") for m in sent] == [1, None, "b", 3]  # the notification was POSTed
    assert [p["id"] for p in printed] == [1, "b", 3, None]  # ... and printed nothing
    assert printed[1]["result"] == {"ok": "tools/list"}
    assert printed[2]["error"]["message"] == "LDS answered HTTP 401: log in or send an API token"
    assert printed[3]["error"]["code"] == -32700


async def test_the_bridge_takes_no_cli_token_and_talks_to_a_live_server(api, container, live_server):
    env = {k: v for k, v in os.environ.items() if k not in {"LDS_TOKEN", "LDS_URL"}}
    argv = [sys.executable, "-m", "lds.cli.main", "--data-dir", str(container.settings.data_dir), "mcp"]
    proc = await asyncio.create_subprocess_exec(*argv, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)  # fmt: skip
    out, err = await proc.communicate()
    assert proc.returncode == 2 and out == b"" and b"LDS_TOKEN" in err  # the cli-token there is not used
    auto, _ = await container.auth.create_token("agent", "automation")
    proc = await asyncio.create_subprocess_exec(*argv, "--url", f"http://{live_server}", env={**env, "LDS_TOKEN": auto},
                                                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)  # fmt: skip
    lines = [rpc("initialize", {"protocolVersion": "2025-11-25"}), {"jsonrpc": "2.0", "method": "notifications/initialized"},
             rpc("tools/list", rid=2)]  # fmt: skip
    out, _ = await asyncio.wait_for(proc.communicate("".join(json.dumps(m) + "\n" for m in lines).encode()), 60)
    printed = [json.loads(line) for line in out.decode().splitlines()]
    assert [p["id"] for p in printed] == [1, 2]
    assert printed[0]["result"]["protocolVersion"] == "2025-11-25" and printed[1]["result"]["tools"]


async def test_mcp_rejects_falsy_non_object_params_arguments_and_non_string_method(api, container):
    auto, _ = await container.auth.create_token("agent", "automation")
    hdr = {"Authorization": f"Bearer {auto}"}

    for bad_params in ([], "", 0, False, None):
        r = await api.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "ping", "params": bad_params})
        err = r.json()["error"]
        assert r.status_code == 200 and err["code"] == -32602 and "params" in err["message"], (bad_params, r.text)

    for bad_args in ([], "", 0, False, None):
        r = await api.post(
            "/mcp",
            headers=hdr,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "profiles", "arguments": bad_args}},
        )
        err = r.json()["error"]
        assert r.status_code == 200 and err["code"] == -32602 and "arguments" in err["message"], (bad_args, r.text)

    r = await api.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 3, "method": 123, "params": {}})
    err = r.json()["error"]
    assert r.status_code == 200 and err["code"] == -32600 and "method" in err["message"], r.text


def test_bridge_forwards_non_object_json_and_prints_server_error():
    def handler(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        if not isinstance(msg, dict):
            return httpx.Response(400, json={"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "no batches"}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": {}})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    out = io.StringIO()
    bridge_cli.bridge(['[{"jsonrpc":"2.0","id":1,"method":"ping"}]\n'], out, lambda b: http.post("http://lds/api/v1/mcp", content=b))
    printed = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(printed) == 1 and printed[0]["error"]["code"] == -32600


async def test_handoff_cannot_open_after_stop_during_mode_check(api, container, monkeypatch):
    pid = (await api.post("/profiles", json={"name": "closing", "automation": {"cdp_enabled": True}})).json()["id"]
    await container.profiles.set_status(pid, "RUNNING", force=True)

    async def last_reply(c, profile_id):
        await c.profiles.set_status(profile_id, "STOPPED")
        return "automation"

    monkeypatch.setattr(handoff, "run_mode", last_reply)
    monkeypatch.setattr(handoff, "MAX_WAIT_S", 0.01)
    res = await call(api, "handoff", profile_id=pid, message="review", timeout_s=300)
    assert json.loads(res["content"][0]["text"]) == {"status": "cancelled", "by": "system"}
    assert handoff.view(pid) is None


async def test_mcp_invalid_request_is_not_a_notification(api):
    for msg in ({"id": 3}, {}, {"method": False}):
        response = await api.post("/mcp", json={"jsonrpc": "2.0", **msg})
        assert response.status_code == 200 and response.json()["error"]["code"] == -32600


def test_bridge_reports_invalid_objects_without_a_method():
    out = io.StringIO()
    error = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    bridge_cli.bridge(['{"jsonrpc":"2.0","id":3}'], out, lambda _: httpx.Response(200, json=error))
    assert json.loads(out.getvalue()) == {**error, "id": 3}
