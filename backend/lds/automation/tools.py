"""The agent tool contract shared by ai-agent (REST, MCP, the Chromium engine), ai-flows (flow steps), ai-live
(the recorder) and ai-wk (WebKit lab sessions). Only the final merge changes this file.

A tool is TOOLS[name][kind]: one name, one engine per subject kind (a browser profile, a Device Lab session, or
nothing). Every engine of a name takes the same arguments model, so a client sees one schema per name (input_schema);
the names of ARGS are the shared tools every engine implements with these models. call_tool() checks the arguments,
runs the gates of the subject's kind (the profile gate below: Automation must be on; a package adds its own
with register_gate, such as a pending handoff refusing the input tools) and then the handler.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from lds.core.errors import LdsError
from lds.schemas.environment import Strict

if TYPE_CHECKING:
    from lds.core.container import Container

SubjectKind = Literal["profile", "lab_session", "none"]
ID_FIELD: dict[SubjectKind, str] = {"profile": "profile_id", "lab_session": "session_id"}  # the subject's argument
Px = Annotated[float, Field(ge=0, le=100_000)]
Delta = Annotated[float, Field(ge=-100_000, le=100_000)]
TargetId = Annotated[str | None, Field(min_length=1, max_length=64)]
# natural: a person's input with the profile's motor profile (lds.runtime.input.natural_events); instant: all at once
InputMode = Literal["natural", "instant"]


def automation_on(automation: Mapping[str, Any] | None) -> bool:
    """The one rule of a profile under automation: its automation channel (cdp_enabled) is on."""
    return bool(automation and automation.get("cdp_enabled"))


class Target(Strict):
    """Where an action acts: exactly one of css, text, role (with an optional accessible name), ref or xy.

    ref: a backendDOMNodeId from a snapshot of the same page, valid only in the main frame's process (an
    out-of-process iframe: xy from a screenshot) and never stored in a flow. xy: [x, y] in the viewport's CSS px.
    exact: text and name match whole and case-sensitively, not as a substring. fragile: the recorder found no unique
    css, role or text (xy, or a match that was not unique)."""

    css: str | None = Field(default=None, min_length=1, max_length=1000)
    text: str | None = Field(default=None, min_length=1, max_length=1000)
    role: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=1000)
    ref: int | None = Field(default=None, ge=1)
    xy: tuple[Px, Px] | None = None
    fragile: bool = False
    exact: bool = False

    @model_validator(mode="after")
    def _one(self) -> Target:
        given = [k for k in ("css", "text", "role", "ref", "xy") if getattr(self, k) is not None]
        if len(given) != 1:
            raise ValueError(f"exactly one of css, text, role, ref, xy (given: {', '.join(given) or 'none'})")
        if self.name is not None and self.role is None:
            raise ValueError("name needs role")
        return self


StepType = Literal["goto", "click", "type", "press", "scroll", "wait", "extract", "screenshot", "handoff"]
STEP_NEEDS: dict[str, str] = {"goto": "value", "click": "target", "type": "value", "press": "key"}


class Step(Strict):
    """One step of a flow, as the recorder (ai-live) writes it and the flow editor (ai-flows) edits it: goto (value: the
    URL), click, type (value: the text, into target or the focused element), press (key), scroll (target, value: "dx,dy"
    in CSS px), wait (target, or value: milliseconds), extract, screenshot, handoff (value: the message). ai-flows adds
    its wasm step in its own schema."""

    type: StepType
    target: Target | None = None
    value: str | None = Field(default=None, max_length=4096)
    key: str | None = Field(default=None, min_length=1, max_length=64)
    optional: bool = False  # a step that fails is skipped instead of failing the flow
    timeout_ms: int | None = Field(default=None, ge=1, le=120_000)
    input: InputMode = "natural"  # of a click, type, press or scroll step

    @model_validator(mode="after")
    def _complete(self) -> Step:
        if (need := STEP_NEEDS.get(self.type)) and getattr(self, need) is None:
            raise ValueError(f"a {self.type} step needs {need}")
        if self.target is not None and self.target.ref is not None:
            raise ValueError("a flow step cannot target a ref: it names a node of one page load")
        return self


@dataclass(frozen=True)
class Subject:
    """What a tool acts on: a browser profile, a Device Lab session (its id) or nothing (id None)."""

    kind: SubjectKind
    id: str | None = None


# handler(container, subject, the validated arguments model, actor) -> the tool's JSON result
Handler = Callable[["Container", Subject, Any, str], Awaitable[dict[str, Any]]]
# gate(container, tool, subject, the validated arguments): raises an LdsError to refuse the call
Gate = Callable[["Container", "Tool", Subject, Any], Awaitable[None]]


@dataclass(frozen=True)
class Tool:
    name: str
    kind: SubjectKind
    description: str  # shown to the agent: it states the limits (ref only in the main frame's process, caps)
    args: type[BaseModel]
    handler: Handler
    input: bool = False  # sends input to the page (click, type, press, scroll): gates may refuse it


# ---- the shared arguments ------------------------------------------------------------------------------------------
class PageArgs(Strict):
    target_id: TargetId = None  # the page (a target id from tabs); none: the most recently attached page


class TabsArgs(Strict):
    pass


class OpenArgs(Strict):
    url: str = Field(default="about:blank", pattern=r"^(https?://|about:blank$)", max_length=8192)


class NavigateArgs(PageArgs):
    url: str = Field(pattern=r"^https?://", max_length=8192)


class SnapshotArgs(PageArgs):
    """The page's accessibility tree as text, one line per node, two spaces of indent per depth:

        - <role> "<name>" [ref=<n>]

    followed by {value: "...", checked: true, disabled: true} when the node has them; <n> is the node's
    backendDOMNodeId, a Target.ref on this page load. At max_bytes (UTF-8) the text ends with a line
    '... (truncated)'."""

    max_bytes: int = Field(default=40_960, ge=1024, le=40_960)


class ScreenshotArgs(PageArgs):
    pass


class InputArgs(PageArgs):
    input: InputMode = "natural"


class ClickArgs(InputArgs):
    target: Target
    button: Literal["left", "middle", "right"] = "left"
    count: int = Field(default=1, ge=1, le=3)  # 2: a double click


class TypeArgs(InputArgs):
    text: str = Field(min_length=1, max_length=4096)
    target: Target | None = None  # clicked first; none: the focused element


class PressArgs(InputArgs):
    key: str = Field(min_length=1, max_length=64)  # a KeyboardEvent.key value, modifiers joined by + ("Control+a")


class ScrollArgs(InputArgs):
    target: Target | None = None  # scrolled at this element; none: at the viewport's centre
    dx: Delta = 0
    dy: Delta = 0


class WaitArgs(PageArgs):
    target: Target | None = None  # until it exists; none: until the page has loaded
    timeout_ms: int = Field(default=10_000, ge=1, le=120_000)


class ExtractArgs(PageArgs):
    target: Target | None = None  # none: the whole document
    max_bytes: int = Field(default=40_960, ge=1024, le=40_960)


class LocateArgs(PageArgs):
    target: Target


class HandoffArgs(Strict):
    message: str = Field(min_length=1, max_length=500)  # what the person should do, shown in the live view
    timeout_s: int = Field(default=300, ge=1, le=900)


ARGS: dict[str, type[BaseModel]] = {
    "tabs": TabsArgs,
    "open": OpenArgs,
    "navigate": NavigateArgs,
    "snapshot": SnapshotArgs,
    "screenshot": ScreenshotArgs,
    "page_connection": PageArgs,
    "click": ClickArgs,
    "type": TypeArgs,
    "press": PressArgs,
    "scroll": ScrollArgs,
    "wait": WaitArgs,
    "extract": ExtractArgs,
    "locate": LocateArgs,
    "handoff": HandoffArgs,
}

# ---- the table -----------------------------------------------------------------------------------------------------
TOOLS: dict[str, dict[SubjectKind, Tool]] = {}
GATES: dict[SubjectKind, list[Gate]] = {}


def register(tool: Tool) -> Tool:
    """Adds an engine of a tool; one per (name, kind), and every engine of a name takes the same arguments model."""
    kinds = TOOLS.get(tool.name, {})
    if tool.kind in kinds:
        raise ValueError(f"tool {tool.name} is registered twice for {tool.kind}")
    same = ARGS.get(tool.name) or next((t.args for t in kinds.values()), tool.args)
    if tool.args is not same:
        raise ValueError(f"tool {tool.name} takes {same.__name__}, not {tool.args.__name__}")
    TOOLS[tool.name] = {**kinds, tool.kind: tool}
    return tool


def register_gate(kind: SubjectKind, gate: Gate) -> Gate:
    GATES.setdefault(kind, []).append(gate)
    return gate


async def _profile_gate(c: Container, _tool: Tool, subject: Subject, _args: Any) -> None:
    profile = await c.profiles.get(str(subject.id))  # not_found
    if not automation_on(profile.automation):
        raise LdsError(
            "automation_disabled",
            f"profile {profile.name} has Automation disabled",
            status=409,
            hint="turn on Automation in the profile editor of LDS; an agent cannot turn it on",
        )


register_gate("profile", _profile_gate)


async def call_tool(c: Container, name: str, args: dict[str, Any], actor: str, subject: Subject) -> dict[str, Any]:
    kinds = TOOLS.get(name)
    if not kinds:
        raise LdsError("unknown_tool", f"no tool {name}", status=404)
    tool = kinds.get(subject.kind)
    if tool is None:
        raise LdsError(
            "wrong_subject",
            f"{name} works on {' or '.join(kinds)}, not {subject.kind}",
            status=422,
            hint="call it with " + " or ".join(ID_FIELD.get(k, "no subject") for k in kinds),
        )
    try:
        parsed = tool.args.model_validate(args)
    except ValidationError as e:  # the errors without their input: typed text may be a secret
        details = [{"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in e.errors()]
        msg = f"the arguments of {name} do not match its schema"
        raise LdsError("bad_arguments", msg, status=422, details=details) from e
    for gate in GATES.get(subject.kind, []):
        await gate(c, tool, subject, parsed)
    return await tool.handler(c, subject, parsed, actor)


def input_schema(name: str) -> dict[str, Any]:
    """The JSON schema of a tool's arguments plus its subject: profile_id and/or session_id, exactly one required
    (none for a tool that also works without a subject)."""
    kinds = TOOLS.get(name)
    if not kinds:
        raise LdsError("unknown_tool", f"no tool {name}", status=404)
    schema = next(iter(kinds.values())).args.model_json_schema()
    ids = [ID_FIELD[k] for k in kinds if k in ID_FIELD]
    subject = {f: {"type": "string", "description": f"the {f.removesuffix('_id')} the tool acts on"} for f in ids}
    schema["properties"] = {**subject, **schema.get("properties", {})}
    if ids and "none" not in kinds:
        if len(ids) == 1:
            schema["required"] = [ids[0], *schema.get("required", [])]
        else:
            schema["oneOf"] = [{"required": [f]} for f in ids]
    return schema


def subject_of(args: Mapping[str, Any]) -> tuple[Subject, dict[str, Any]]:
    """The subject named by a call's profile_id or session_id (at most one), and the other arguments."""
    rest = dict(args)
    given = {k: rest.pop(f) for k, f in ID_FIELD.items() if f in rest}
    if len(given) > 1:
        raise LdsError("bad_arguments", "give profile_id or session_id, not both", status=422)
    if not given:
        return Subject("none"), rest
    ((kind, ident),) = given.items()
    if not isinstance(ident, str) or not ident:
        raise LdsError("bad_arguments", f"{ID_FIELD[kind]} must be a non-empty string", status=422)
    return Subject(kind, ident), rest
