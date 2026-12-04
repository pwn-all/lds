"""The Chromium profile engine of the agent tools, registered on lds.automation.tools.

Page tools run in the profile's runtime host (lds.runtime.browser.agent, control methods agent.<tool>); profiles, start
and stop run here. No tool changes a profile's settings: only a person turns Automation on, in the editor.
Every server-side wait ends within MAX_WAIT_S; a tool that would wait longer answers "waiting" and is called again.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from lds.automation import registry
from lds.automation import tools as T
from lds.core.errors import LdsError
from lds.runtime import control
from lds.runtime.browser.agent import NAVIGATE_WAIT_S
from lds.runtime.input import NATURAL_MAX_S
from lds.schemas.environment import Strict

if TYPE_CHECKING:
    from lds.core.container import Container

MAX_WAIT_S = 120  # every call answers within this (MCP clients time out at 150-300 s)
START_WAIT_S = 100
REF_LIMIT = (
    "A ref is a node of the page load its snapshot came from, and only in the main frame's process: an element in a "
    "cross-site iframe (OOPIF) has none, click it by xy from a screenshot."
)
TARGET = (
    "target is exactly one of css, text (substring in any case; exact: true for the whole text), role (with an "
    "optional name), ref (from snapshot) or xy (viewport CSS px)."
)
INPUT = (
    "input: natural (default) acts as a person on the profile's device would, with its motor profile (a mouse path, "
    f"typing rhythm, a phone's taps), and reports duration_ms; at most {NATURAL_MAX_S:.0f} s per call (split longer "
    "text); instant sends the events at once."
)
PAGE_TOOLS: dict[str, str] = {
    "tabs": "List the profile's open tabs: target_id, url, title. Pass a target_id to the other tools to pick a tab; "
    "without one they act on the most recently opened tab.",
    "open": "Open a new tab at url (http, https or about:blank) and return its target_id; it does not wait for the "
    "load (call wait).",
    "navigate": f"Load url in the tab and wait up to {NAVIGATE_WAIT_S} s for its load event: status loaded, or "
    "waiting while it still loads (then call wait).",
    "snapshot": "The tab's accessibility tree as text, one node per line: '- role \"name\" [ref=N]' with "
    "{value, checked, disabled} where set, two spaces of indent per level. At most 40 KB (max_bytes); a longer tree "
    "ends with '... (truncated)'. " + REF_LIMIT,
    "screenshot": "A JPEG of the tab's viewport. Use it to find xy for elements a snapshot has no ref for.",
    "page_connection": "Read Chromium's HTTP status, HTTP protocol, TLS version and cipher for the tab's current "
    "top-level document, when observed. Reports the profile's configured gateway kind and known response source. "
    "This tool makes no network requests of its own and returns no headers or URLs.",
    "click": "Click an element: it is scrolled into view and clicked at its centre with real input events (a "
    "phone profile: a tap). Refused with obscured when another element (a dialog, a banner) covers it. "
    + TARGET
    + " "
    + INPUT,
    "type": "Type text key by key into target (clicked first) or into the focused element; a newline presses Enter. "
    "The audit log keeps only the length of the text. " + TARGET + " " + INPUT,
    "press": "Press one key (a KeyboardEvent.key value such as Enter, Tab, Escape, ArrowDown or a character), with "
    "modifiers joined by + (Control+a). " + INPUT,
    "scroll": "Scroll by dx, dy CSS px at target, or at the viewport's centre: the mouse wheel (natural: whole "
    "notches, a Mac's trackpad), a phone's finger drags. " + TARGET + " " + INPUT,
    "wait": "Wait until target exists, or without target until the page has loaded; at most timeout_ms (120 s): "
    "status done or timeout. " + TARGET,
    "extract": "The visible text of target, or of the whole page, without markup; at most 40 KB (max_bytes). " + TARGET,
    "locate": "Where target is: its ref, tag, box in viewport CSS px and the number of matches. " + TARGET,
}
INPUT_TOOLS = {"click", "type", "press", "scroll"}


def call_timeout(name: str, args: Any) -> float:
    """How long the server waits for the runtime's answer: past the tool's own wait, within MAX_WAIT_S + a margin."""
    if name == "wait":
        return float(args.timeout_ms) / 1000 + 15
    if name in INPUT_TOOLS and args.input == "natural":
        return NATURAL_MAX_S + 45
    return {"navigate": NAVIGATE_WAIT_S * 2 + 15, "snapshot": 75, "screenshot": 75}.get(name, 45)


async def run_mode(c: Container, profile_id: str) -> str:
    """The mode the profile's current run started with: audit, bus and the live view name it, not the stored settings,
    which a person may change while the profile runs. "unknown" when no run answers (stopped, runtime gone)."""
    try:
        return str(await control.call(c.browsers.socket_path(profile_id), "agent.mode"))
    except LdsError:
        return "unknown"


async def _running(c: Container, profile_id: str) -> Any:
    p = await c.profiles.get(profile_id)
    if p.runtime == "android_avd":
        raise LdsError(
            "wrong_runtime", f"profile {p.name} is an Android VM: the agent tools drive browsers", status=409
        )
    if p.status != "RUNNING":
        raise LdsError("not_running", f"profile {p.name} is {p.status}", status=409, hint="call start first")
    return p


def _page_tool(name: str) -> T.Handler:
    async def handler(c: Container, subject: T.Subject, args: Any, actor: str) -> dict[str, Any]:
        p = await _running(c, str(subject.id))
        mode = await run_mode(c, p.id)
        try:
            sock = c.browsers.socket_path(p.id)
            res: dict[str, Any] = await control.call(
                sock, f"agent.{name}", args.model_dump(mode="json"), timeout=call_timeout(name, args)
            )
            if name == "page_connection":
                res["isolation"] = (p.isolation_effective or {}).get("level")
        except LdsError as e:
            await registry.record(c, p.id, actor, name, args, mode, e.code)
            raise
        await registry.record(c, p.id, actor, name, args, mode)
        return res

    return handler


class NoArgs(Strict):
    pass


async def _profiles(c: Container, _s: T.Subject, _a: Any, _actor: str) -> dict[str, Any]:
    rows, _total = await c.profiles.list(limit=500)
    return {
        "profiles": [
            {
                "profile_id": p.id,
                "name": p.name,
                "status": p.status,
                "automation": T.automation_on(p.automation),  # the tools work only where this is true
                "mode": "automation" if T.automation_on(p.automation) else "off",
            }
            for p in rows
            if p.runtime != "android_avd"
        ]
    }


async def _start(c: Container, subject: T.Subject, args: BaseModel, actor: str) -> dict[str, Any]:
    p = await c.profiles.get(str(subject.id))
    if p.data_key is not None:
        raise LdsError(
            "password_required",
            f"profile {p.name} has a password",
            status=409,
            hint="a person starts it in LDS with its password (an agent never gets it); then the agent can use it",
        )
    await c.browsers.request_start(p.id, actor)
    deadline = time.monotonic() + START_WAIT_S
    while (p := await c.profiles.get(p.id)).status in {"VALIDATING", "QUEUED", "STARTING"}:
        if time.monotonic() > deadline:
            return {"status": "waiting", "profile_status": p.status, "hint": "call start again to keep waiting"}
        await asyncio.sleep(0.5)
    if p.status != "RUNNING":
        raise LdsError("start_failed", f"profile {p.name} is {p.status}: {p.status_reason}", status=409)
    await registry.record(c, p.id, actor, "start", args, await run_mode(c, p.id))
    return {"status": "running"}


async def _stop(c: Container, subject: T.Subject, args: BaseModel, actor: str) -> dict[str, Any]:
    mode = await run_mode(c, str(subject.id))  # before the run ends
    p = await c.browsers.stop(str(subject.id), actor, wait=True)
    await registry.record(c, p.id, actor, "stop", args, mode)
    return {"status": p.status}


for _name, _desc in PAGE_TOOLS.items():
    T.register(T.Tool(_name, "profile", _desc, T.ARGS[_name], _page_tool(_name), input=_name in INPUT_TOOLS))
T.register(
    T.Tool(
        "profiles",
        "none",
        "List the browser profiles: profile_id, name, status and automation (whether the agent tools work on it: "
        "a person turned on Automation in LDS; an agent cannot).",
        NoArgs,
        _profiles,
    )
)
T.register(
    T.Tool(
        "start",
        "profile",
        f"Start the profile and wait up to {START_WAIT_S} s until it runs (status running, or waiting: call start "
        "again). A profile with a password is started by a person in LDS.",
        NoArgs,
        _start,
    )
)
T.register(T.Tool("stop", "profile", "Stop the profile's browser.", NoArgs, _stop))
