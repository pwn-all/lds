"""The agent's tools on a running Chromium profile: CDP Accessibility, DOM, Input and Page on LDS's own pipe
drive tests/support/pages/agent_stand.html, which records what the page sees in its DOM."""

import base64
import contextlib
import json
import re
import ssl
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import control
from tests.conftest import NATIVE_CHROME, allow_local_destinations, chromium_or_skip, lds_build_json
from tests.integration.test_storage_privacy_browser import TwoSites, sites  # noqa: F401 (fixture)
from tests.support.stand import result_js

pytestmark = pytest.mark.chromium
PAGES = Path(__file__).resolve().parents[1] / "support" / "pages"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_a):
        pass


@pytest.fixture
def stand():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(PAGES)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/agent_stand.html"
    server.shutdown()


def build_features() -> set[str]:
    with contextlib.suppress(OSError, ValueError, KeyError):
        return set(json.loads(lds_build_json(NATIVE_CHROME).read_text())["features"])
    return set()


def needs(*features: str) -> None:
    """A proof of native behaviour: it runs on a build whose lds-build.json lists the features."""
    if missing := [f for f in features if f not in build_features()]:
        pytest.skip(f"the build's lds-build.json has no {', '.join(missing)} (proof for the final build)")


def jpeg_size(data: bytes) -> tuple[int, int]:
    """(width, height) from a JPEG's SOF marker."""
    i = 2
    while i < len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2 : i + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[i + 7 : i + 9], "big"), int.from_bytes(data[i + 5 : i + 7], "big")
        i += 2 + length
    raise AssertionError("no SOF marker")


async def started(api, **body) -> str:
    p = (await api.post("/profiles", json={"name": "agent", **body})).json()
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["status"] == "RUNNING", r.text
    return p["id"]


def tools(api, pid):
    async def tool(name, expect=200, **args):
        r = await api.post(f"/profiles/{pid}/agent/{name}", json=args)
        assert r.status_code == expect, r.text
        return r.json()

    return tool


async def page_log(container, pid, key="events"):
    return await control.call(container.browsers.socket_path(pid), "evaluate", {"expression": result_js(key)})


def ref_of(snapshot: str, role: str, name: str) -> int:
    m = re.search(rf'- {role} "{re.escape(name)}" \[ref=(\d+)\]', snapshot)
    assert m, snapshot
    return int(m.group(1))


async def test_the_agent_drives_the_stand_page(api, container, stand):
    chromium_or_skip()
    pid = await started(api, automation={"cdp_enabled": True, "stealth": False})
    tool = tools(api, pid)
    assert (await tool("navigate", url=stand))["status"] == "loaded"
    assert (await tool("wait", target={"css": "#buy"}))["status"] == "done"

    snap = await tool("snapshot")
    assert snap["title"] == "Agent stand" and not snap["truncated"]
    assert snap["text"].startswith('- RootWebArea "Agent stand" [ref=')
    buy = ref_of(snap["text"], "button", "Buy now")
    clicked = await tool("click", target={"ref": buy})
    assert clicked["node"] == "button#buy" and clicked["path"] == "cdp"
    events = await page_log(container, pid)
    down = next(e for e in events if e["type"] == "pointerdown")
    click = next(e for e in events if e["type"] == "click")
    assert down["isTrusted"] and down["pointerType"] == "mouse" and down["pressure"] == 0.5  # input.MOUSE_FORCE
    assert click["isTrusted"] and click["target"] in {"buy", "SPAN"}
    assert await page_log(container, pid, "webdriver") is True  # Automation on: the page knows

    r = await api.post(f"/profiles/{pid}/agent/click", json={"target": {"css": "#covered"}})
    assert r.status_code == 409 and r.json()["code"] == "obscured", r.text
    assert "div#overlay covers button#covered" in r.json()["message"]
    assert not [e for e in await page_log(container, pid) if e["target"] == "covered"]
    # a pointer-events: none layer (a gradient) lets a real click through, so the tool clicks too
    assert (await tool("click", target={"css": "#glazed"}))["node"] == "button#glazed"
    assert any(e["type"] == "click" and e["target"] == "glazed" for e in await page_log(container, pid))

    await tool("type", text="hello", target={"role": "textbox", "name": "Search", "exact": True})
    assert '{value: "hello"}' in (await tool("snapshot"))["text"]
    await tool("press", key="Enter")
    assert await page_log(container, pid, "submitted") == "hello"
    keys = [e for e in await page_log(container, pid) if e["type"] == "keydown"]
    assert [e["key"] for e in keys][-6:] == ["h", "e", "l", "l", "o", "Enter"] and all(e["isTrusted"] for e in keys)

    far = await tool("click", target={"text": "far below"})  # scrolled into view first
    assert far["node"] == "button#far" and 0 < far["y"] < 2000
    assert any(e["type"] == "click" and e["target"] == "far" for e in await page_log(container, pid))

    text = (await tool("extract"))["text"]
    assert "The quick brown fox jumps over the lazy dog." in text and "dataset" not in text  # no script text
    assert (await tool("extract", target={"css": "#intro"}))["text"] == "The quick brown fox jumps over the lazy dog."
    loc = await tool("locate", target={"text": "Buy now", "exact": False})
    assert loc["node"] == "button#buy" and loc["box"]["width"] > 0

    shot = await tool("screenshot")
    assert shot["mime"] == "image/jpeg"
    size = await control.call(
        container.browsers.socket_path(pid),
        "evaluate",
        {"expression": "[innerWidth * devicePixelRatio, innerHeight * devicePixelRatio].map(Math.round)"},
    )
    assert list(jpeg_size(base64.b64decode(shot["data"]))) == size

    tabs = (await tool("tabs"))["tabs"]
    assert any(t["url"] == stand for t in tabs)
    opened = await tool("open", url=stand)
    assert opened["target_id"] in [t["target_id"] for t in (await tool("tabs"))["tabs"]]

    rows = [e for e in (await api.get("/events", params={"limit": 200})).json() if e["action"] == "automation.tool"]
    typed = next(e for e in rows if e["details"]["tool"] == "type")
    assert typed["details"]["args"]["text_length"] == 5 and "hello" not in str(typed)  # only its length
    assert {e["details"]["tool"] for e in rows} >= {"navigate", "snapshot", "click", "type", "press", "extract"}
    assert next(e for e in rows if e["details"]["tool"] == "click" and e["outcome"] == "error")["details"]["error"] == (
        "obscured"
    )
    state = (await api.get(f"/profiles/{pid}/agent")).json()
    assert state["last"]["actor"].startswith("token:") and state["last"]["mode"] == "automation"
    assert (await api.get(f"/profiles/{pid}/runtime")).json()["agent"]["mode"] == "automation"


async def test_a_profile_without_automation_gets_409(api, stand):
    chromium_or_skip()
    pid = await started(api)
    r = await api.post(f"/profiles/{pid}/agent/snapshot", json={})
    assert r.status_code == 409 and r.json()["code"] == "automation_disabled"
    # turned on while it runs: this run started unmarked (webdriver false), so the runtime still refuses
    assert (await api.patch(f"/profiles/{pid}", json={"automation": {"cdp_enabled": True}})).status_code == 200
    r = await api.post(f"/profiles/{pid}/agent/snapshot", json={})
    assert r.status_code == 409 and r.json()["code"] == "automation_disabled" and "restart" in r.json()["hint"]


@pytest.mark.parametrize("proxy", [False, True])
async def test_connection_observes_the_current_document_via_rest_and_mcp(api, container, stand, lab, sites, proxy):  # noqa: F811
    chromium_or_skip()
    config = {"automation": {"cdp_enabled": True}}
    if proxy:
        await allow_local_destinations(api)
        await lab.start_http_proxy({"qa": "proxy-password"})
        host, port = lab.endpoints["http_proxy"]
        response = await api.post("/networks", json={
            "name": "test HTTP proxy", "kind": "http",
            "proxy": {"host": host, "port": port, "username": "qa", "password": "proxy-password"},
        })
        assert response.status_code == 201, response.text
        config["network_id"] = response.json()["id"]
        config["environment"] = {"follow_exit": False}  # an unlocated lab proxy: the profile keeps its own place
    pid = await started(api, **config)
    token, _ = await container.auth.create_token("connection QA", "automation")
    api.headers["Authorization"] = f"Bearer {token}"
    tool = tools(api, pid)
    first = await tool("page_connection")
    assert first == {
        "target_id": first["target_id"], "isolation": "process", "gateway_kind": "http" if proxy else None,
        "observation": None,
    }
    main = first["target_id"]
    assert (await tool("navigate", url=sites.url("127.0.0.1", "/top"), target_id=main))["status"] == "loaded"
    reply = await api.post("/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "page_connection", "arguments": {"profile_id": pid, "target_id": main}},
    })
    result = reply.json()["result"]
    assert not result["isError"], result
    tls = json.loads(result["content"][0]["text"])
    observed = tls["observation"]
    assert set(tls) == set(first)
    assert observed == {
        "http_status": 200, "http_protocol": "http/1.1", "source": "browser_response",
        "connection_reused": observed["connection_reused"], "tls": observed["tls"],
    }
    assert isinstance(observed["connection_reused"], bool)
    assert observed["tls"]["cipher"]
    assert set(observed["tls"]) == {"version", "cipher"}
    sec_ch_ua, version_at_origin = sites.transport["127.0.0.1", "/top"]
    assert version_at_origin in {"TLSv1.2", "TLSv1.3"}
    assert observed["tls"]["version"] == version_at_origin.replace("TLSv", "TLS ")
    brands = await control.call(
        container.browsers.socket_path(pid), "evaluate", {"expression": "navigator.userAgentData.brands"}
    )
    assert brands and sec_ch_ua == ", ".join(
        f'{json.dumps(brand["brand"])};v={json.dumps(brand["version"])}' for brand in brands
    )
    assert tls["gateway_kind"] == first["gateway_kind"]
    if proxy:
        assert f"127.0.0.1:{sites.port}" in lab.stats.tcp_connects
    assert (await tool("navigate", url=stand, target_id=main))["status"] == "loaded"
    http = await tool("page_connection", target_id=main)
    assert http["observation"]["tls"] is None and http["observation"]["http_status"] == 200
    blank = await tool("open")
    assert (await tool("page_connection", target_id=blank["target_id"]))["observation"] is None
    assert (await tool("page_connection", target_id=main)) == http


async def test_profile_tls_minimum_rejects_older_server_and_restores_default(api, lab, sites):  # noqa: F811
    chromium_or_skip()
    old = await TwoSites(lab).start(max_tls=ssl.TLSVersion.TLSv1_2)
    try:
        pid = await started(api, environment={"tls_min_version": "tls1.3"}, automation={"cdp_enabled": True})
        path = f"/profiles/{pid}"
        tool = tools(api, pid)
        runtime = await api.get(f"{path}/runtime")
        assert runtime.json()["emulation"]["tls_min_version"] == "tls1.3", runtime.text

        old_url = old.url("127.0.0.1", "/")
        failure = await tool("navigate", expect=422, url=old_url)
        assert failure["code"] == "navigation_failed", failure
        assert old.seen == []
        assert (await tool("navigate", url=sites.url("127.0.0.1", "/")))["status"] == "loaded"
        assert (await tool("page_connection"))["observation"]["tls"]["version"] == "TLS 1.3"

        response = await api.post(f"{path}/stop", params={"wait": True})
        assert response.json()["status"] == "STOPPED", response.text
        update = await api.patch(path, json={"environment": {"tls_min_version": None}})
        assert update.status_code == 200 and update.json()["environment"].get("tls_min_version") is None, update.text
        restart = await api.post(f"{path}/start", params={"wait": True})
        assert restart.json()["status"] == "RUNNING", restart.text
        runtime = await api.get(f"{path}/runtime")
        assert runtime.json()["emulation"]["tls_min_version"] is None, runtime.text
        assert (await tool("navigate", url=old_url))["status"] == "loaded"
        assert (await tool("page_connection"))["observation"]["tls"]["version"] == "TLS 1.2"
    finally:
        old.stop()


# ---- proofs of native behaviour: they run on the final build --------------------------------------------------------


async def test_proof_a_phone_profile_taps_and_types_with_its_soft_keyboard(api, container, stand):
    """Patches 0042 (touch_input) and 0043 (soft_keyboard): an agent's click is the phone's finger, its typing the
    phone's keyboard (keyCode 229 with composition events), as the live view's input."""
    chromium_or_skip()
    needs("touch_input", "soft_keyboard")
    pid = await started(api, template_id="android-chrome-phone", automation={"cdp_enabled": True})
    tool = tools(api, pid)
    await tool("navigate", url=stand)
    await tool("click", target={"css": "#buy"})
    down = next(e for e in await page_log(container, pid) if e["type"] == "pointerdown")
    assert down["pointerType"] == "touch" and down["isTrusted"]
    await tool("type", text="ab", target={"css": "#q"})
    events = await page_log(container, pid)
    assert [e["keyCode"] for e in events if e["type"] == "keydown"][-2:] == [229, 229]
    assert any(e["type"] == "compositionstart" for e in events)
    assert any(e["type"] == "input" and e["inputType"] == "insertCompositionText" for e in events)


async def test_proof_a_phone_snapshot_and_screenshot_come_within_10_s_of_the_start(api, stand):
    """B3 (no InitialWebUISurfaceSync with --lds-mobile) on the final build: the first frame of a phone profile."""
    chromium_or_skip()
    needs("touch_input")
    t0 = time.monotonic()
    pid = await started(api, template_id="android-chrome-phone", automation={"cdp_enabled": True})
    tool = tools(api, pid)
    assert (await tool("snapshot"))["text"].startswith("- RootWebArea")
    assert (await tool("screenshot"))["data"]
    assert time.monotonic() - t0 < 10
