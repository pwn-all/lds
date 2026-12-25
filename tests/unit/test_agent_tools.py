"""The agent's page tools (lds.runtime.browser.agent) on a fake CDP connection, and the REST route's gate."""

import asyncio
import base64
from types import SimpleNamespace

import pytest

from lds.automation import tools as T
from lds.core.errors import LdsError
from lds.runtime import control
from lds.runtime import input as I
from lds.runtime.browser import agent as A
from lds.schemas.environment import BrowserEnvironmentConfig

AX = [
    {"nodeId": "1", "role": {"value": "RootWebArea"}, "name": {"value": "Stand"}, "backendDOMNodeId": 1,
     "childIds": ["2", "3", "7"]},
    {"nodeId": "2", "parentId": "1", "role": {"value": "generic"}, "name": {"value": ""}, "backendDOMNodeId": 5,
     "childIds": ["4"]},
    {"nodeId": "4", "parentId": "2", "role": {"value": "button"}, "name": {"value": "Buy"}, "backendDOMNodeId": 10,
     "childIds": ["5"]},
    {"nodeId": "5", "parentId": "4", "role": {"value": "StaticText"}, "name": {"value": "Buy"},
     "backendDOMNodeId": 11, "childIds": ["6"]},
    {"nodeId": "6", "parentId": "5", "role": {"value": "InlineTextBox"}, "name": {"value": "Buy"}, "childIds": []},
    {"nodeId": "3", "parentId": "1", "role": {"value": "textbox"}, "name": {"value": "Email"},
     "value": {"value": "a@b.c"}, "backendDOMNodeId": 12, "properties": [{"name": "disabled", "value": {"value": True}}]},
    {"nodeId": "7", "parentId": "1", "ignored": True, "role": {"value": "none"}, "childIds": ["8", "9"]},
    {"nodeId": "8", "parentId": "7", "role": {"value": "checkbox"}, "name": {"value": "Agree"}, "backendDOMNodeId": 14,
     "properties": [{"name": "checked", "value": {"value": "true"}}]},
    {"nodeId": "9", "parentId": "7", "role": {"value": "StaticText"}, "name": {"value": "Terms \"v2\""},
     "backendDOMNodeId": 15},
]  # fmt: skip
SNAPSHOT = """- RootWebArea "Stand" [ref=1]
  - button "Buy" [ref=10]
  - textbox "Email" [ref=12] {value: "a@b.c", disabled: true}
  - checkbox "Agree" [ref=14] {checked: true}
  - StaticText "Terms \\"v2\\"\""""

BUTTON = {"backendNodeId": 10, "localName": "button", "attributes": ["id", "buy", "class", "primary big wide"]}
OVERLAY = {"backendNodeId": 99, "localName": "div", "attributes": ["id", "overlay", "class", "modal"]}
QUAD = [10, 10, 110, 10, 110, 40, 10, 40]  # centre (60, 25)


class FakeCdp:
    """Answers per method; `answers[method]` is a dict or a function of the params."""

    def __init__(self, **answers):
        self.sent = []
        self.answers = {
            "DOM.getDocument": {"root": {"nodeId": 1, "backendNodeId": 1, "children": [{"nodeId": 2, "nodeType": 1}]}},
            "DOM.querySelectorAll": {"nodeIds": [7]},
            "DOM.describeNode": self.describe,
            "DOM.scrollIntoViewIfNeeded": {},
            "DOM.getContentQuads": {"quads": [QUAD]},
            "Page.getLayoutMetrics": {"cssVisualViewport": {"pageX": 0, "pageY": 100, "clientWidth": 800,
                                                            "clientHeight": 600}},
            "DOM.getNodeForLocation": {"backendNodeId": 11},  # the button's span
            "Accessibility.getFullAXTree": {"nodes": AX},
            "Page.getNavigationHistory": {"currentIndex": 0, "entries": [{"url": "http://stand/", "title": "Stand"}]},
            "Page.captureScreenshot": {"data": base64.b64encode(b"\xff\xd8jpeg").decode()},
            "Page.getFrameTree": {"frameTree": {"frame": {"id": "F", "loaderId": "L"}}},
            "Page.createIsolatedWorld": {"executionContextId": 5},
            **answers,
        }  # fmt: skip
        self.handlers = {}

    def describe(self, p):
        if p.get("depth") == -1:
            return {"node": {**BUTTON, "children": [{"backendNodeId": 11, "children": [{"backendNodeId": 13}]}]}}
        if p.get("backendNodeId") == 99:
            return {"node": OVERLAY}
        return {"node": BUTTON}

    async def send(self, method, params=None, session_id=None, timeout=30):
        self.sent.append((method, params or {}, session_id))
        a = self.answers.get(method, {})
        if isinstance(a, Exception):
            raise a
        return a(params or {}) if callable(a) else a

    def on(self, method, handler):
        self.handlers.setdefault(method, []).append(handler)

    def off(self, method, handler):
        self.handlers.get(method, []).remove(handler)

    def methods(self):
        return [m for m, _p, _s in self.sent]

    def events(self, prefix="Input."):
        return [p for m, p, _s in self.sent if m.startswith(prefix)]


def make_host(cdp, mobile=False, touch=None, cdp_relay=True):
    pages = [{"targetId": "T1", "sessionId": "S1", "type": "page", "url": "http://stand/", "title": "Stand"}]
    sup = SimpleNamespace(
        pages=lambda: pages,
        sessions={"S1": pages[0]},
        page_session=lambda tid=None: ("T1", "S1") if tid in (None, "T1") else None,
    )
    return SimpleNamespace(
        spec=SimpleNamespace(cdp_relay=cdp_relay, args=[], file_switches={}, input_speed=None),
        env=BrowserEnvironmentConfig(mobile=mobile, touch=touch, noise_seed="0" * 32),
        cdp=cdp,
        supervisor=sup,
        control=SimpleNamespace(methods={}),
    )


@pytest.fixture(autouse=True)
def no_waits(monkeypatch):
    """Natural input's deadlines pass at once here; tests/unit/test_input_natural.py plays them in real time."""

    async def sleep(_s):
        return None

    fast = SimpleNamespace(sleep=sleep, get_running_loop=asyncio.get_running_loop, gather=asyncio.gather)
    monkeypatch.setattr(I, "asyncio", fast)


async def agent(cdp=None, **kw):
    ext = A.AgentExtension()
    host = make_host(cdp or FakeCdp(), **kw)
    await ext.start(host)
    return ext, host


async def call(host, name, **args):
    return await host.control.methods[f"agent.{name}"](args)


def test_the_snapshot_text_and_its_refs():
    text, lines, truncated = A.ax_text(AX, 40_960)
    assert text == SNAPSHOT and lines == 5 and truncated is False
    many = [{"nodeId": "r", "role": {"value": "RootWebArea"}, "childIds": [str(i) for i in range(500)]}] + [
        {"nodeId": str(i), "parentId": "r", "role": {"value": "link"}, "name": {"value": f"link {i}"},
         "backendDOMNodeId": 100 + i} for i in range(500)
    ]  # fmt: skip
    text, lines, truncated = A.ax_text(many, 1024)
    assert truncated and text.endswith("\n... (truncated)") and len(text.encode()) <= 1024
    assert text.splitlines()[1] == '  - link "link 0" [ref=100]' and lines == len(text.splitlines()) - 1


async def test_snapshot_tool_and_screenshot():
    _ext, host = await agent()
    snap = await call(host, "snapshot")
    assert snap["text"] == SNAPSHOT and snap["target_id"] == "T1" and snap["title"] == "Stand"
    shot = await call(host, "screenshot")
    assert shot["mime"] == "image/jpeg" and base64.b64decode(shot["data"]).startswith(b"\xff\xd8")
    assert ("Page.captureScreenshot", {"format": "jpeg", "quality": 80}, "S1") in host.cdp.sent


@pytest.mark.parametrize(
    ("target", "method", "params"),
    [
        ({"css": "#buy"}, "DOM.querySelectorAll", {"nodeId": 1, "selector": "#buy"}),
        ({"role": "button", "name": "Buy", "exact": True}, "Accessibility.queryAXTree",
         {"backendNodeId": 1, "role": "button", "accessibleName": "Buy"}),
        ({"role": "button"}, "Accessibility.queryAXTree", {"backendNodeId": 1, "role": "button"}),
        ({"text": "Buy"}, "DOM.performSearch",
         {"query": A.text_xpath("Buy", exact=False), "includeUserAgentShadowDOM": False}),
        ({"ref": 10}, "DOM.describeNode", {"backendNodeId": 10}),
    ],
)  # fmt: skip
async def test_each_target_kind_resolves_with_its_cdp_method(target, method, params):
    cdp = FakeCdp(
        **{
            "Accessibility.queryAXTree": {"nodes": [{"backendDOMNodeId": 10, "name": {"value": "Buy"}}]},
            "DOM.performSearch": {"searchId": "s", "resultCount": 1},
            "DOM.getSearchResults": {"nodeIds": [7]},
        }
    )
    _ext, host = await agent(cdp)
    res = await call(host, "click", target=target)
    assert (method, params, "S1") in cdp.sent
    assert res["node"] == "button#buy.primary.big" and (res["x"], res["y"]) == (60, 25)
    if "text" in target:
        assert ("DOM.discardSearchResults", {"searchId": "s"}, "S1") in cdp.sent


async def test_text_xpath_and_role_name_matching():
    m = 'contains(translate(normalize-space(.), "КУПИТЬ", "купить"), "купить")'
    assert A.text_xpath("Купить", exact=False) == f"//*[{A.NOT_TEXT} and {m}][not(*[{A.NOT_TEXT} and {m}])]"
    assert "normalize-space(.)='He said \"hi\" now'" in A.text_xpath(' He said "hi"  now', exact=True)
    assert A.xpath_literal("a\"b'c") == 'concat("a", \'"\', "b\'c")'
    cdp = FakeCdp(
        **{"Accessibility.queryAXTree": {"nodes": [{"backendDOMNodeId": 3, "name": {"value": "Sell"}},
                                                   {"backendDOMNodeId": 10, "name": {"value": "BUY now"}}]}}
    )  # fmt: skip
    ext, _host = await agent(cdp)
    assert await ext._resolve("S1", T.Target(role="button", name="buy")) == [10]  # substring in any case
    cdp.answers["DOM.querySelectorAll"] = {"nodeIds": []}
    with pytest.raises(LdsError) as e:
        await ext._resolve_one("S1", T.Target(css=".none"))
    assert (e.value.code, e.value.status) == ("no_target", 404) and "snapshot" in e.value.hint


async def test_a_target_not_rendered_uses_the_next_match_or_says_so():
    cdp = FakeCdp(**{"DOM.querySelectorAll": {"nodeIds": [6, 7]}})
    seen = []

    def quads(p):
        seen.append(p["backendNodeId"])
        return {"quads": [[0, 0, 0, 0, 0, 0, 0, 0]] if len(seen) == 1 else [QUAD]}

    cdp.answers["DOM.getContentQuads"] = quads
    _ext, host = await agent(cdp)
    assert (await call(host, "click", target={"css": "button"}))["y"] == 25
    cdp.answers["DOM.getContentQuads"] = {"quads": []}
    with pytest.raises(LdsError) as e:
        await call(host, "click", target={"css": "button"})
    assert e.value.code == "not_visible"


async def test_a_span_inside_the_button_is_not_obscured_a_covering_layer_is():
    _ext, host = await agent()
    await call(host, "click", target={"css": "#buy"}, input="instant")
    # getNodeForLocation takes document coordinates: the viewport point plus the scroll offset
    # without ignorePointerEventsNone: Blink skips pointer-events: none layers, as a real click passes through them
    assert ("DOM.getNodeForLocation", {"x": 60, "y": 125}, "S1") in host.cdp.sent
    assert [e["type"] for e in host.cdp.events()] == ["mouseMoved", "mousePressed", "mouseReleased"]
    cover = FakeCdp(**{"DOM.getNodeForLocation": {"backendNodeId": 99}})
    _ext, host = await agent(cover)
    with pytest.raises(LdsError) as e:
        await call(host, "click", target={"ref": 10})
    assert (e.value.code, e.value.status) == ("obscured", 409)
    assert "div#overlay.modal covers button#buy" in e.value.message and "div#overlay.modal" in e.value.hint
    assert cover.events() == []  # nothing was clicked


async def test_a_huge_target_gets_a_box_test():
    big = {"node": {"backendNodeId": 10, "children": [{"backendNodeId": 1000 + i} for i in range(A.SUBTREE_MAX)]}}
    cdp = FakeCdp(**{"DOM.getNodeForLocation": {"backendNodeId": 99}})
    cdp.answers["DOM.describeNode"] = lambda p: big if p.get("depth") == -1 else {"node": BUTTON}
    inner = [20, 15, 30, 15, 30, 20, 20, 20]
    cdp.answers["DOM.getContentQuads"] = lambda p: {"quads": [QUAD if p["backendNodeId"] == 10 else inner]}
    _ext, host = await agent(cdp)
    await call(host, "click", target={"ref": 10})  # 99 lies within the button's box
    cdp.answers["DOM.getContentQuads"] = lambda p: {"quads": [QUAD if p["backendNodeId"] == 10 else [0, 0, 500, 0,
                                                                                                     500, 500, 0, 500]]}  # fmt: skip
    with pytest.raises(LdsError, match="covers"):
        await call(host, "click", target={"ref": 10})


async def test_every_cdp_method_is_accessibility_dom_input_or_page():
    """But one: before input, the wait for the page's first paint in LDS's isolated world, which the page cannot see
    (no Runtime.enable, nothing in the page's own world)."""
    cdp = FakeCdp(
        **{
            "Accessibility.queryAXTree": {"nodes": [{"backendDOMNodeId": 10}]},
            "DOM.performSearch": {"searchId": "s", "resultCount": 1},
            "DOM.getSearchResults": {"nodeIds": [7]},
            "DOM.getOuterHTML": {"outerHTML": "<html><body><p>Hi <b>there</b></p><script>x()</script></body></html>"},
            "Page.navigate": {"frameId": "F", "loaderId": "L"},
        }
    )
    ext, host = await agent(cdp)

    async def fire_load():  # what Chromium sends once lifecycle events are on
        while not cdp.handlers.get("Page.lifecycleEvent"):
            await asyncio.sleep(0.01)
        for h in list(cdp.handlers["Page.lifecycleEvent"]):
            h({"name": "load", "frameId": "F", "loaderId": "L"}, "S1")

    task = asyncio.create_task(fire_load())
    assert (await call(host, "navigate", url="http://stand/"))["status"] == "loaded"
    await task
    task = asyncio.create_task(fire_load())
    assert (await call(host, "wait", timeout_ms=2000))["status"] == "done"
    await task
    for name, args in [
        ("tabs", {}), ("snapshot", {}), ("screenshot", {}), ("click", {"target": {"text": "Buy"}}),
        ("type", {"text": "hi\n", "target": {"role": "button"}}), ("press", {"key": "Control+a"}),
        ("scroll", {"dy": 300}), ("scroll", {"target": {"css": "#buy"}, "dx": 5}),
        ("wait", {"target": {"ref": 10}, "timeout_ms": 50}), ("extract", {}), ("extract", {"target": {"css": "p"}}),
        ("locate", {"target": {"css": "#buy"}}), ("locate", {"target": {"xy": [5, 5]}}),
    ]:  # fmt: skip
        await call(host, name, **args)
    domains = {m.split(".")[0] for m in cdp.methods()}
    assert domains <= {"Accessibility", "DOM", "Input", "Page", "Runtime"}, domains
    asked = {(m, p.get("contextId"), p.get("expression")) for m, p, _s in cdp.sent if m.startswith("Runtime.")}
    assert asked == {("Runtime.evaluate", 5, I.FIRST_PAINT_JS)}  # 5: FakeCdp's isolated world
    assert "Input.insertText" not in cdp.methods()
    assert ext.status()["agent"]["calls"] == 15 and ext.status()["agent"]["mode"] == "automation"


async def test_extract_is_visible_text():
    assert A.html_text("<div>A <b>b</b></div><p>c</p><script>no()</script><style>x{}</style><td>1</td><td>2</td>") == (
        "A b\nc\n1 2"
    )
    text, cut = A.cut("é" * 3000, 1024)
    assert cut and len(text.encode()) <= 1024 and text.endswith("... (truncated)")


async def test_a_phone_gets_mouse_events_without_hover_and_per_character_keys():
    _ext, host = await agent(mobile=True)
    await call(host, "type", text="ab", target={"css": "#email"}, input="instant")
    ev = host.cdp.events()
    mouse = [e["type"] for e in ev if e["type"].startswith("mouse")]
    assert mouse == ["mousePressed", "mouseReleased"]  # patch 0042 turns them into the profile's finger
    assert all("force" not in e for e in ev)  # the finger's force is the patch's, not CDP's
    keys = [(e["type"], e.get("key")) for e in ev if not e["type"].startswith("mouse")]
    assert keys == [("keyDown", "a"), ("keyUp", "a"), ("keyDown", "b"), ("keyUp", "b")]
    methods = {m for m, _p, _s in host.cdp.sent if m.startswith("Input.")}
    assert methods == {"Input.dispatchMouseEvent", "Input.dispatchKeyEvent"}
    sent = [(m, p.get("contextId")) for m, p, _s in host.cdp.sent]  # the page's first frames, in LDS's world, first
    assert sent.index(("Runtime.evaluate", 5)) < sent.index(("Input.dispatchMouseEvent", None))


async def test_natural_input_is_the_default_and_reports_its_duration():
    _ext, host = await agent(mobile=True)
    res = await call(host, "type", text="ab", target={"css": "#email"})
    assert res["input"] == "natural" and res["duration_ms"] > res["clicked"]["duration_ms"] > 0
    assert [e["type"] for e in host.cdp.events() if e["type"].startswith("mouse")] == ["mousePressed", "mouseReleased"]
    _ext, host = await agent()
    res = await call(host, "click", target={"css": "#buy"})
    assert sum(e["type"] == "mouseMoved" for e in host.cdp.events()) > 5 and res["duration_ms"] > 100
    assert (await call(host, "scroll", dy=200))["input"] == "natural"
    assert [e["deltaY"] for e in host.cdp.events() if e["type"] == "mouseWheel"] == [120, 120]  # notches


async def test_a_right_click_and_a_triple_click():
    _ext, host = await agent()
    await call(host, "click", target={"xy": [5, 6]}, button="right", count=3, input="instant")
    presses = [(e["button"], e["clickCount"], e["buttons"]) for e in host.cdp.events() if e["type"] == "mousePressed"]
    assert presses == [("right", 1, 2), ("right", 2, 2), ("right", 3, 2)]
    _ext, host = await agent()
    await call(host, "click", target={"xy": [5, 6]}, button="middle", input="instant")
    assert [e["buttons"] for e in host.cdp.events() if e["type"] == "mousePressed"] == [4]


async def test_a_run_without_automation_refuses_with_409_through_the_control_socket(tmp_path):
    ext, host = await agent(cdp_relay=False)
    server = control.ControlServer(tmp_path / "c.sock")
    server.methods.update(host.control.methods)
    await server.start()
    try:
        with pytest.raises(LdsError) as e:
            await control.call(server.path, "agent.snapshot", {})
        assert (e.value.code, e.value.status) == ("automation_disabled", 409) and "restart" in e.value.hint
        host.spec.cdp_relay = True
        assert (await control.call(server.path, "agent.tabs", {}))["tabs"][0]["target_id"] == "T1"
        assert ext.status()["agent"]["mode"] == "automation"
        with pytest.raises(LdsError) as e:
            await control.call(server.path, "agent.click", {"target": {"css": "a", "xy": [1, 2]}})
        assert (e.value.code, e.value.status) == ("bad_arguments", 422)
    finally:
        await server.stop()


async def test_the_rest_route_refuses_a_profile_without_automation_with_409(api):
    p = (await api.post("/profiles", json={"name": "manual"})).json()
    r = await api.post(f"/profiles/{p['id']}/agent/snapshot", json={})
    assert r.status_code == 409 and r.json()["code"] == "automation_disabled"
    auto = (await api.post("/profiles", json={"name": "auto", "automation": {"cdp_enabled": True}})).json()
    r = await api.post(f"/profiles/{auto['id']}/agent/snapshot", json={})
    assert r.status_code == 409 and r.json()["code"] == "not_running"
    r = await api.post(f"/profiles/{auto['id']}/agent/click", json={"target": {}})
    assert r.status_code == 422 and r.json()["code"] == "bad_arguments"
    r = await api.post(f"/profiles/{auto['id']}/agent/profiles", json={})
    assert r.status_code == 422 and r.json()["code"] == "wrong_subject"
    state = (await api.get(f"/profiles/{auto['id']}/agent")).json()
    motor = state.pop("motor")
    assert state == {"profile_id": auto["id"], "last": None, "relay_clients": 0, "relay_actors": []}
    assert motor["device"] == "pc" and motor["speed"] == 1 and 35 <= motor["wpm"] <= 70 and "seed" not in motor
    await api.patch(f"/profiles/{auto['id']}", json={"automation": {"cdp_enabled": True, "input_speed": 2}})
    assert abs((await api.get(f"/profiles/{auto['id']}/agent")).json()["motor"]["wpm"] - 2 * motor["wpm"]) < 0.01
    bad = await api.patch(f"/profiles/{auto['id']}", json={"automation": {"cdp_enabled": True, "input_speed": 5}})
    assert bad.status_code == 422
    assert [e for e in (await api.get("/events")).json() if e["action"] == "automation.tool"] == []  # none ran
    assert (await api.get("/profiles/nope/agent")).status_code == 404


async def test_the_agent_tools_are_registered_with_their_limits():
    from lds.automation import agent_tools, handoff  # noqa: F401

    assert {"tabs", "open", "navigate", "snapshot", "screenshot", "click", "type", "press", "scroll", "wait",
            "extract", "locate", "handoff", "profiles", "start", "stop"} <= set(T.TOOLS)  # fmt: skip
    assert (
        "OOPIF" in T.TOOLS["snapshot"]["profile"].description and "40 KB" in T.TOOLS["snapshot"]["profile"].description
    )
    assert {n for n, k in T.TOOLS.items() if "profile" in k and k["profile"].input} == {
        "click",
        "type",
        "press",
        "scroll",
    }
    assert set(T.TOOLS["profiles"]) == {"none"}
    for name in ("click", "type", "press", "scroll"):
        schema = T.input_schema(name)["properties"]["input"]
        assert schema["enum"] == ["natural", "instant"] and schema["default"] == "natural"
    assert agent_tools.call_timeout("type", T.TypeArgs(text="x")) == I.NATURAL_MAX_S + 45
    assert agent_tools.call_timeout("type", T.TypeArgs(text="x", input="instant")) == 45


async def test_audit_bus_and_relay_name_the_run_s_mode_not_the_stored_settings(api, container, tmp_path, monkeypatch):
    """Audit and bus entries report the running profile's automation mode."""
    from lds.automation import agent_tools, registry

    p = (await api.post("/profiles", json={"name": "s", "automation": {"cdp_enabled": True}})).json()
    _ext, host = await agent(cdp_relay=True)
    server = control.ControlServer(tmp_path / "c.sock")
    server.methods.update(host.control.methods)
    await server.start()
    monkeypatch.setattr(container.browsers, "socket_path", lambda _pid: server.path)
    q = container.bus.subscribe()
    try:
        await container.profiles.set_status(p["id"], "RUNNING", force=True)
        r = await api.patch(f"/profiles/{p['id']}", json={"automation": {"cdp_enabled": False}})
        assert r.status_code == 200 and r.json()["automation"]["cdp_enabled"] is False
        assert (await api.post(f"/profiles/{p['id']}/agent/tabs", json={})).status_code == 409
        await api.patch(f"/profiles/{p['id']}", json={"automation": {"cdp_enabled": True}})
        assert (await api.post(f"/profiles/{p['id']}/agent/tabs", json={})).status_code == 200
        row = next(e for e in (await api.get("/events")).json() if e["action"] == "automation.tool")
        assert row["details"]["mode"] == "automation"
        assert registry.LAST[p["id"]]["mode"] == "automation"
        events = [q.get_nowait() for _ in range(q.qsize())]
        assert [e["mode"] for e in events if e.get("type") == "automation.activity"] == ["automation"]
        registry.relay(container, p["id"], "token:x", +1, await agent_tools.run_mode(container, p["id"]))
        assert q.get_nowait()["mode"] == "automation"
        registry.relay(container, p["id"], "token:x", -1, "automation")
    finally:
        container.bus.unsubscribe(q)
        await container.profiles.set_status(p["id"], "STOPPED", force=True)
        await server.stop()
    monkeypatch.undo()
    assert await agent_tools.run_mode(container, p["id"]) == "unknown"  # no run answers
