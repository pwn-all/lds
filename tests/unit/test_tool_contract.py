"""The agent tool contract (lds.automation.tools) shared by ai-agent, ai-flows, ai-live and ai-wk."""

from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ValidationError

from lds.automation import tools as T
from lds.core.errors import LdsError, NotFound


@pytest.fixture
def table(monkeypatch):
    """A private copy of the table and gates, so the test's tools do not leak into other tests."""
    monkeypatch.setattr(T, "TOOLS", {})
    monkeypatch.setattr(T, "GATES", {k: list(v) for k, v in T.GATES.items()})
    return T.TOOLS


def container(automation=None):
    async def get(pid):
        if automation is None:
            raise NotFound("profile", pid)
        return SimpleNamespace(id=pid, name="Shop", automation=automation)

    return SimpleNamespace(profiles=SimpleNamespace(get=get))


async def echo(_c, subject, args, actor):
    return {"subject": [subject.kind, subject.id], "args": args.model_dump(), "actor": actor}


def tool(name="click", kind="profile", args=None, **kw):
    return T.Tool(name, kind, f"{name} on {kind}", args or T.ARGS[name], echo, **kw)


@pytest.mark.parametrize(
    "target",
    [{"css": "#a"}, {"text": "Buy"}, {"role": "button"}, {"role": "button", "name": "Buy", "exact": True},
     {"ref": 12}, {"xy": [10, 20.5], "fragile": True}],
)
def test_a_target_is_exactly_one_kind(target):
    assert T.Target.model_validate(target).model_dump(exclude_defaults=True) == {
        **target,
        **({"xy": tuple(target["xy"])} if "xy" in target else {}),
    }


@pytest.mark.parametrize(
    "target",
    [{}, {"css": "#a", "text": "b"}, {"name": "Buy"}, {"text": "x", "name": "y"}, {"xy": [-1, 2]}, {"xy": [1]},
     {"ref": 0}, {"css": "a", "other": 1}, {"xy": [float("nan"), 1]}],
)
def test_a_bad_target_is_refused(target):
    with pytest.raises(ValidationError):
        T.Target.model_validate(target)


def test_the_flow_step_contract():
    step = {"type": "click", "target": {"css": "#buy"}, "optional": True, "timeout_ms": 5000}
    assert T.Step.model_validate(step).model_dump(exclude_defaults=True) == step
    T.Step.model_validate({"type": "goto", "value": "https://example.com/"})
    T.Step.model_validate({"type": "screenshot"})
    for bad in [
        {"type": "click"},  # no target
        {"type": "goto"},  # no URL
        {"type": "press"},  # no key
        {"type": "click", "target": {"ref": 3}},  # a ref names one page load
        {"type": "wasm", "value": "m"},  # ai-flows' own schema
        {"type": "wait", "timeout_ms": 120_001},
        {"type": "screenshot", "extra": 1},
    ]:
        with pytest.raises(ValidationError):
            T.Step.model_validate(bad)


def test_shared_args_caps():
    assert T.SnapshotArgs().max_bytes == 40_960
    for model, bad in [
        (T.SnapshotArgs, {"max_bytes": 40_961}),
        (T.TypeArgs, {"text": "x" * 4097}),
        (T.WaitArgs, {"timeout_ms": 120_001}),
        (T.HandoffArgs, {"message": "x" * 501}),
        (T.HandoffArgs, {"message": "solve it", "timeout_s": 901}),
        (T.NavigateArgs, {"url": "file:///etc/passwd"}),
        (T.ClickArgs, {"target": {"css": "a"}, "unknown": 1}),
    ]:
        with pytest.raises(ValidationError):
            model.model_validate(bad)
    assert set(T.ARGS) == {"tabs", "open", "navigate", "snapshot", "screenshot", "click", "type", "press", "scroll",
                           "wait", "extract", "locate", "handoff", "page_connection"}  # fmt: skip
    assert "[ref=<n>]" in T.SnapshotArgs.__doc__ and "... (truncated)" in T.SnapshotArgs.__doc__


def test_register_refuses_a_duplicate_and_another_args_model(table):
    T.register(tool())
    with pytest.raises(ValueError, match="twice"):
        T.register(tool())

    class MyClick(BaseModel):
        x: int

    with pytest.raises(ValueError, match="takes ClickArgs"):
        T.register(tool(kind="lab_session", args=MyClick))
    T.register(tool(kind="lab_session"))
    assert set(table["click"]) == {"profile", "lab_session"}
    T.register(tool("run_flow", args=MyClick))  # not a shared name: its own model, then the same for every engine
    with pytest.raises(ValueError, match="takes MyClick"):
        T.register(tool("run_flow", kind="lab_session", args=T.ClickArgs))


@pytest.mark.parametrize(
    ("automation", "ok"), [({}, False), ({"cdp_enabled": True}, True), ({"cdp_enabled": False}, False)]
)
def test_automation_on(automation, ok):
    assert T.automation_on(automation) is ok
    assert T.automation_on(None) is False


async def test_call_tool_order_of_checks(table):
    T.register(tool())
    T.register(tool("tabs", kind="none"))
    sub = T.Subject("profile", "p1")
    args = {"target": {"css": "#buy"}}
    with pytest.raises(LdsError) as e:
        await T.call_tool(container({"cdp_enabled": True}), "nope", {}, "me", sub)
    assert (e.value.code, e.value.status) == ("unknown_tool", 404)
    with pytest.raises(LdsError) as e:
        await T.call_tool(container({"cdp_enabled": True}), "click", args, "me", T.Subject("lab_session", "s1"))
    assert (e.value.code, e.value.status, e.value.hint) == ("wrong_subject", 422, "call it with profile_id")
    with pytest.raises(LdsError) as e:  # arguments before the gates: no profile lookup for a malformed call
        await T.call_tool(container(None), "click", {"target": {"css": "a", "text": "secret"}}, "me", sub)
    assert (e.value.code, e.value.status) == ("bad_arguments", 422)
    assert e.value.details and all(set(d) == {"loc", "msg", "type"} for d in e.value.details)  # never the input
    assert "secret" not in str(e.value.details)
    with pytest.raises(NotFound):
        await T.call_tool(container(None), "click", args, "me", sub)
    with pytest.raises(LdsError) as e:
        await T.call_tool(container({"cdp_enabled": False, "human_input": True}), "click", args, "me", sub)
    assert (e.value.code, e.value.status) == ("automation_disabled", 409)
    assert "Automation" in e.value.hint and "agent cannot" in e.value.hint
    res = await T.call_tool(container({"cdp_enabled": True}), "click", args, "agent:ci", sub)
    assert res["subject"] == ["profile", "p1"] and res["actor"] == "agent:ci"
    assert res["args"]["target"]["css"] == "#buy" and res["args"]["button"] == "left"
    assert (await T.call_tool(container(None), "tabs", {}, "me", T.Subject("none")))["subject"] == ["none", None]


async def test_a_registered_gate_runs_after_the_profile_gate(table):
    seen = []

    async def handoff_gate(_c, t, subject, _args):
        seen.append(t.name)
        if t.input:
            raise LdsError("handoff_pending", "a person has the page", status=409)

    T.register(tool(input=True))
    T.register(tool("screenshot"))
    T.register_gate("profile", handoff_gate)
    c, sub = container({"cdp_enabled": True}), T.Subject("profile", "p1")
    with pytest.raises(LdsError) as e:
        await T.call_tool(c, "click", {"target": {"xy": [1, 2]}}, "me", sub)
    assert (e.value.code, e.value.status) == ("handoff_pending", 409)
    assert await T.call_tool(c, "screenshot", {}, "me", sub)
    assert seen == ["click", "screenshot"]
    with pytest.raises(LdsError, match="disabled"):  # the profile gate still comes first
        await T.call_tool(container({}), "click", {"target": {"xy": [1, 2]}}, "me", sub)
    assert seen == ["click", "screenshot"]


def test_input_schema_adds_the_subject(table):
    T.register(tool())
    s = T.input_schema("click")
    assert s["required"][0] == "profile_id" and "target" in s["required"]
    assert s["properties"]["profile_id"]["type"] == "string" and "oneOf" not in s
    T.register(tool(kind="lab_session"))
    s = T.input_schema("click")
    assert s["oneOf"] == [{"required": ["profile_id"]}, {"required": ["session_id"]}]
    assert {"profile_id", "session_id", "target", "button", "count", "target_id"} <= set(s["properties"])
    T.register(tool("tabs", kind="none"))
    assert "profile_id" not in T.input_schema("tabs")["properties"]
    with pytest.raises(LdsError, match="no tool"):
        T.input_schema("nope")


def test_subject_of():
    assert T.subject_of({"profile_id": "p1", "url": "u"}) == (T.Subject("profile", "p1"), {"url": "u"})
    assert T.subject_of({"session_id": "s1"}) == (T.Subject("lab_session", "s1"), {})
    assert T.subject_of({"url": "u"}) == (T.Subject("none"), {"url": "u"})
    for bad in ({"profile_id": "p1", "session_id": "s1"}, {"profile_id": 3}, {"session_id": ""}):
        with pytest.raises(LdsError) as e:
            T.subject_of(bad)
        assert (e.value.code, e.value.status) == ("bad_arguments", 422)


def test_the_contract_imports_no_container_at_runtime():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(T))
    top = [n for n in tree.body if isinstance(n, ast.ImportFrom | ast.Import)]
    assert all("container" not in (getattr(n, "module", "") or "") for n in top)
