"""Flows: saved steps run as the job automation.flow on one profile, each step through the agent's tools
(lds.automation.tools.call_tool with Subject("profile", id)), so the profile gate (Automation enabled) and the
handoff gate hold for every step, and every call is audited like an agent's (automation.tool).

{{name}} in a step's strings is a variable of vars or of the row; a value secret:<id> is resolved when the row starts
(SecretManager.resolve registers it with the log redaction) and masked in results, events and the audit log. A WASM
module never gets secret variables, and the steps it proposes cannot name them. rows run the flow once per row; a run
is at most BUDGET steps, inserted ones included. Screenshots go to <data>/automation/runs/<job>/, the last KEEP_RUNS
runs are kept. Each step announces itself on the bus as job.step {id, row, step, sub, type, state, ms, error}.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy import select

from lds.automation import agent_tools, handoff, wasm
from lds.automation import tools as T
from lds.core.errors import LdsError, NotFound
from lds.core.logging import redactor
from lds.core.paths import ensure_private_dir
from lds.models.orm import AutomationFlow, Job
from lds.schemas.automation import FlowBody, FlowOut, FlowRun, FlowStep, RunOptions, WasmOutput, WasmStep
from lds.security.secrets import is_ref

if TYPE_CHECKING:
    from lds.core.container import Container
    from lds.core.jobs import JobContext

assert agent_tools.PAGE_TOOLS and handoff.PENDING is not None  # imported for their registrations
KIND = "automation.flow"
BUDGET = 10_000  # steps per run, rows and inserted steps included
KEEP_RUNS = 50  # run directories with screenshots
VALUE_MAX = 8192  # characters of a step's value kept in the result
LOAD_WAIT_MS = 30_000  # goto: how long a still-loading page is waited for after navigate's own 30 s
VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
STEP: TypeAdapter[FlowStep] = TypeAdapter(FlowStep)
RUN_FILE = re.compile(r"^[A-Za-z0-9_.-]{1,128}\.jpg$")


# ---- storage ---------------------------------------------------------------------------------------------------------
def out(f: AutomationFlow) -> FlowOut:
    return FlowOut(
        id=f.id, name=f.name, description=f.description, steps=f.steps, created_at=f.created_at, updated_at=f.updated_at
    )


def stored(body: FlowBody) -> list[Any]:
    return [s.model_dump(mode="json", exclude_defaults=True) | {"type": s.type} for s in body.steps]


async def list_flows(c: Container) -> list[FlowOut]:
    async with c.db.session() as s:
        return [out(f) for f in (await s.scalars(select(AutomationFlow).order_by(AutomationFlow.name))).all()]


async def get_flow(c: Container, flow_id: str) -> AutomationFlow:
    async with c.db.session() as s:
        f = await s.get(AutomationFlow, flow_id)
    if f is None:
        raise NotFound("flow", flow_id)
    return f


async def save(c: Container, body: FlowBody, actor: str, flow_id: str | None = None) -> FlowOut:
    async with c.db.session() as s:
        f = AutomationFlow() if flow_id is None else await s.get(AutomationFlow, flow_id)
        if f is None:
            raise NotFound("flow", str(flow_id))
        f.name, f.description, f.steps = body.name, body.description, stored(body)
        s.add(f)
        await s.commit()
        await s.refresh(f)
    action = "flow.create" if flow_id is None else "flow.update"
    await c.audit.record(action, actor=actor, target_type="flow", target_id=f.id, details={"name": f.name})
    return out(f)


async def delete(c: Container, flow_id: str, actor: str) -> None:
    async with c.db.session() as s:
        f = await s.get(AutomationFlow, flow_id)
        if f is None:
            raise NotFound("flow", flow_id)
        await s.delete(f)
        await s.commit()
    await c.audit.record("flow.delete", actor=actor, target_type="flow", target_id=flow_id, details={"name": f.name})


def runs_dir(c: Container) -> Path:
    return c.settings.data_dir / "automation" / "runs"


def run_file(c: Container, job_id: str, name: str) -> Path:
    if not re.fullmatch(r"[0-9a-f-]{36}", job_id) or not RUN_FILE.fullmatch(name):
        raise NotFound("run file", f"{job_id}/{name}")
    path = runs_dir(c) / job_id / name
    if not path.is_file():
        raise NotFound("run file", f"{job_id}/{name}")
    return path


# ---- running ---------------------------------------------------------------------------------------------------------
async def submit(
    c: Container,
    flow_id: str,
    run: FlowRun,
    actor: str,
    correlation_id: str | None = None,
    *,
    allow_secrets: bool = False,
) -> Job:
    """Checks the profile and the step range now (409, 422) and queues the job."""
    private = any(is_ref(value) for group in (run.vars, *(run.rows or [])) for value in group.values())
    if private and not allow_secrets:
        raise LdsError("flow_secret_scope", "secret references require a full-access REST caller", status=403)
    flow = await get_flow(c, flow_id)
    profile = await c.profiles.get(run.profile_id)
    if not T.automation_on(profile.automation):
        raise LdsError(
            "automation_disabled",
            f"profile {profile.name} has Automation disabled",
            status=409,
            hint="turn on Automation in the profile editor of LDS; a flow runs only there",
        )
    if not flow.steps:
        raise LdsError("empty_flow", f"flow {flow.name} has no steps", status=422)
    for field, at in (("start_at", run.start_at), ("only", run.only)):
        if at is not None and at >= len(flow.steps):
            raise LdsError("bad_step", f"{field} {at}: flow {flow.name} has {len(flow.steps)} steps", status=422)
    selected = flow.steps[run.only : run.only + 1] if run.only is not None else flow.steps[run.start_at or 0 :]
    if private and any(step["type"] == "wasm" for step in selected):
        raise LdsError("flow_secret_scope", "run steps with secret references separately from WASM", status=422)
    if len(selected) * len(run.rows or [{}]) > BUDGET:
        raise LdsError("flow_budget", f"the run would exceed its budget of {BUDGET} steps", status=422)
    params = {
        "flow_id": flow.id,
        "steps": selected,
        "private": private,
        **run.model_dump(mode="json", exclude_none=True),
        "actor": actor,
    }
    job = await c.jobs.submit(KIND, params, correlation_id=correlation_id)
    rows = len(run.rows) if run.rows else None
    await c.audit.record(
        "flow.run",
        actor=actor,
        target_type="profile",
        target_id=run.profile_id,
        details={"flow_id": flow.id, "name": flow.name, "job_id": job.id, "rows": rows},
    )
    return job


async def check_run_access(c: Container, job: Job, *, full: bool, require_flow: bool = False) -> None:
    if full and not require_flow:
        return
    if job.kind != KIND:
        raise LdsError("token_scope", "this job is outside the automation scope", status=403)
    if full:
        return
    if job.params.get("private"):
        raise LdsError("flow_secret_scope", "this run used secret references and requires full access", status=403)
    profile = await c.profiles.get(job.params["profile_id"])
    if not T.automation_on(profile.automation):
        raise LdsError("automation_disabled", "the profile has Automation disabled", status=403)


async def run_job(c: Container, ctx: JobContext) -> dict[str, Any]:
    profile_id = ctx.params["profile_id"]
    if profile_id in c.active_flow_profiles:
        raise LdsError("flow_busy", "another flow is running on this profile", status=409)
    c.active_flow_profiles.add(profile_id)
    try:
        return await _execute(c, ctx)
    finally:
        c.active_flow_profiles.remove(profile_id)


async def _execute(c: Container, ctx: JobContext) -> dict[str, Any]:
    p = ctx.params
    profile = await c.profiles.get(p["profile_id"])
    if not T.automation_on(profile.automation):
        raise LdsError("automation_disabled", f"automation has been disabled for {profile.name}", status=409)
    steps = [STEP.validate_python(s) for s in p["steps"]]
    start = p.get("only", p.get("start_at", 0))
    rows: list[dict[str, str]] = p.get("rows") or [{}]
    run = Run(c, ctx, T.Subject("profile", p["profile_id"]), p["actor"], len(steps) * len(rows))
    for r, row in enumerate(rows):
        values, secret = await run.values({**p.get("vars", {}), **row})
        queue: deque[tuple[int, int | None, FlowStep, int]] = deque(
            (i, None, step, 0) for i, step in enumerate(steps, start)
        )
        subs: dict[int, int] = {}
        while queue:
            i, sub, step, depth = queue.popleft()
            items = []
            for s in await run.step(r, i, sub, step, depth, values, secret):
                n = subs[i] = subs.get(i, -1) + 1  # inserted steps of flow step i, numbered as they come
                items.append((i, n, s, depth + 1))
            queue.extendleft(reversed(items))  # they run next, in the module's order
    return {"flow_id": p["flow_id"], "rows": len(rows), "used": run.used, "steps": run.results}


def fill(step: FlowStep, values: dict[str, str], secrets: set[str] | frozenset[str] = frozenset()) -> FlowStep:
    """Fill variables. Secret values may be passed only to the text supplied to a type step."""

    def sub(m: re.Match[str], allow_secret: bool) -> str:
        name = m.group(1)
        if name in secrets and not allow_secret:
            raise LdsError("flow_var", f"secret {name} may only be typed into a page", status=422)
        if name not in values:
            raise LdsError("flow_var", f"no variable {name}", status=422, hint="give it in vars or in the row")
        return values[name]

    raw = step.model_dump(mode="json", exclude_none=True)
    typed_text = raw.pop("value", None) if step.type == "type" else None
    filled = _strings(raw, lambda s: VAR.sub(lambda m: sub(m, False), s))
    if typed_text is not None:
        filled["value"] = VAR.sub(lambda m: sub(m, True), typed_text)
        raw["value"] = typed_text
    if filled == raw:
        return step
    try:
        return STEP.validate_python(filled)
    except ValidationError as e:  # without the input: a filled-in value may be a secret
        details = [{"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in e.errors()]
        raise LdsError(
            "bad_step", "the step does not fit its schema with the variables filled in", status=422, details=details
        ) from e


def _strings(obj: Any, fn: Callable[[str], str]) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {k: _strings(v, fn) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_strings(v, fn) for v in obj]
    return obj


def _delta(value: str | None) -> tuple[float, float]:
    try:
        dx, dy = (float(v) for v in (value or "").split(","))
    except ValueError as e:
        raise LdsError("bad_step", f"a scroll step's value is dx,dy in CSS px, not {value!r}", status=422) from e
    return dx, dy


class Run:
    def __init__(self, c: Container, ctx: JobContext, subject: T.Subject, actor: str, total: int) -> None:
        self.c, self.ctx, self.subject, self.actor, self.total = c, ctx, subject, actor, max(1, total)
        self.done = self.used = 0
        self.results: list[dict[str, Any]] = []
        self.dir: Path | None = None

    async def values(self, raw: dict[str, str]) -> tuple[dict[str, str], set[str]]:
        values, secret = {}, set()
        for k, v in raw.items():
            values[k] = await self.c.secrets.resolve(v)
            if is_ref(v):
                secret.add(k)
        return values, secret

    async def tool(self, name: str, args: dict[str, Any], timeout_ms: int | None = None) -> dict[str, Any]:
        call = T.call_tool(self.c, name, args, self.actor, self.subject)
        try:
            return await (asyncio.wait_for(call, timeout_ms / 1000) if timeout_ms else call)
        except TimeoutError as e:
            raise LdsError("timeout", f"{name} took longer than {timeout_ms} ms", status=504) from e

    def event(self, entry: dict[str, Any], state: str) -> None:
        keys = ("row", "step", "sub", "type", "ms", "error")
        self.c.bus.publish("job.step", id=self.ctx.job_id, kind=KIND, state=state, **{k: entry.get(k) for k in keys})

    async def step(
        self, r: int, i: int, sub: int | None, step: FlowStep, depth: int, values: dict[str, str], secret: set[str]
    ) -> list[FlowStep]:
        self.used += 1
        if self.used > BUDGET:
            raise LdsError("flow_budget", f"the run reached its budget of {BUDGET} steps", status=422)
        await self.ctx.progress(self.done / self.total, f"row {r + 1}, step {i + 1}: {step.type}")  # cancel point
        self.done += sub is None
        entry: dict[str, Any] = {"row": r, "step": i, "sub": sub, "type": step.type, "ok": True, "ms": 0}
        self.event(entry, "running")
        label = f"row{r}-step{i}" + ("" if sub is None else f"-{sub}")
        t0 = time.monotonic()
        inserted: list[FlowStep] = []
        try:
            filled = fill(step, values, secret)
            value, inserted = await self.act(filled, label, depth, values, secret)
            if step.type == "screenshot":
                entry["screenshot"] = value
            elif value is not None:
                entry["value"] = redactor.scrub(value)[:VALUE_MAX] if isinstance(value, str) else value
        except LdsError as e:
            entry.update(ok=False, ms=round((time.monotonic() - t0) * 1000), error=f"{e.code}: {e.message}")
            if step.optional:
                self.record(entry | {"skipped": True}, "skipped")
                return []
            entry["screenshot"] = await self.shot(f"{label}-failed.jpg")
            clean = self.record(entry, "failed")
            where = (
                f"step {i + 1}" + ("" if sub is None else f" (inserted {sub + 1})") + (f", row {r + 1}" if r else "")
            )
            raise LdsError(
                "flow_step_failed",
                f"{where} ({step.type}) failed: {clean['error']}",
                status=422,
                hint="the screenshot is GET /automation/runs/{job_id}/{file}" if clean["screenshot"] else None,
                details={
                    "row": r,
                    "step": i,
                    "sub": sub,
                    "code": e.code,
                    "screenshot": clean["screenshot"],
                    "steps": self.results,
                },
            ) from e
        entry["ms"] = round((time.monotonic() - t0) * 1000)
        self.record(entry, "ok")
        return inserted

    def record(self, entry: dict[str, Any], state: str) -> dict[str, Any]:
        clean = dict(redactor(None, "", entry))  # registered secret values and sensitive keys become ***
        self.results.append(clean)
        self.event(clean, state)
        return clean

    async def act(
        self, s: FlowStep, label: str, depth: int, values: dict[str, str], secret: set[str]
    ) -> tuple[Any, list[FlowStep]]:
        if isinstance(s, WasmStep):
            return await self.wasm(s, depth, values, secret)
        at = {"target": s.target.model_dump(mode="json", exclude_none=True)} if s.target else {}
        limit = s.timeout_ms
        if s.type == "goto":
            if (await self.tool("navigate", {"url": s.value}, limit)).get("status") == "waiting":
                await self.wait({}, limit or LOAD_WAIT_MS, "the page did not finish loading")
        elif s.type == "click":
            await self.tool("click", {**at, "input": s.input}, limit)
        elif s.type == "type":
            await self.tool("type", {"text": s.value, **at, "input": s.input}, limit)
        elif s.type == "press":
            await self.tool("press", {"key": s.key, "input": s.input}, limit)
        elif s.type == "scroll":
            dx, dy = _delta(s.value)
            await self.tool("scroll", {**at, "dx": dx, "dy": dy, "input": s.input}, limit)
        elif s.type == "wait" and (at or s.value is None):
            await self.wait(at, limit or 10_000, "the target did not appear" if at else "the page did not load")
        elif s.type == "wait":
            if not re.fullmatch(r"[0-9]{1,6}", s.value or "") or int(str(s.value)) > 120_000:
                raise LdsError("bad_step", "a wait step's value is milliseconds, at most 120000", status=422)
            await asyncio.sleep(int(str(s.value)) / 1000)
        elif s.type == "extract":
            return (await self.tool("extract", at, limit))["text"], []
        elif s.type == "screenshot":
            shot = await self.tool("screenshot", {}, limit)
            return self.save(shot["data"], f"{label}.jpg"), []
        elif s.type == "handoff":
            msg = (s.value or "Finish this in the live view, then press Done")[:500]
            args = {"message": msg, "timeout_s": max(1, min(900, (s.timeout_ms or 300_000) // 1000))}
            while (res := await self.tool("handoff", args))["status"] == "waiting":
                pass
            if res["status"] != "done":
                raise LdsError("handoff_cancelled", f"the handoff ended: {res.get('reason', 'cancelled')}", status=409)
        return None, []

    async def wait(self, at: dict[str, Any], timeout_ms: int, failed: str) -> None:
        if (await self.tool("wait", {**at, "timeout_ms": min(timeout_ms, 120_000)}))["status"] != "done":
            raise LdsError("wait_timeout", f"{failed} within {timeout_ms} ms", status=504)

    async def wasm(
        self, s: WasmStep, depth: int, values: dict[str, str], secret: set[str]
    ) -> tuple[Any, list[FlowStep]]:
        lim = wasm.LIMITS
        if depth >= lim.nesting:
            raise LdsError("wasm_nesting", f"wasm steps nest deeper than {lim.nesting}", status=422)
        module = await asyncio.to_thread(wasm.load, self.c, s.module)
        page = await self.page()
        public = {k: v for k, v in values.items() if k not in secret}
        stdin = json.dumps({"input": s.input, "vars": public, "page": page}).encode()
        raw = await asyncio.to_thread(wasm.run_module, module, stdin)
        try:
            res = WasmOutput.model_validate_json(raw)
        except ValidationError as e:
            details = [{"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in e.errors()[:20]]
            raise LdsError(
                "wasm_output",
                "the module's stdout is not one JSON object {vars, steps, result, error} with valid flow steps",
                status=422,
                details=details,
            ) from e
        if res.error:
            raise LdsError("wasm_failed", f"the module says: {res.error}", status=422)
        steps = res.steps or []
        if len(steps) > lim.steps:
            raise LdsError("wasm_steps", f"the module proposed {len(steps)} steps, at most {lim.steps}", status=422)
        if self.used + len(steps) > BUDGET:
            raise LdsError("flow_budget", f"the module's steps would pass the run's budget of {BUDGET}", status=422)
        updates = res.vars or {}
        if secret & updates.keys():
            raise LdsError("wasm_vars", "a module cannot overwrite a secret variable", status=422)
        values.update(updates)
        return res.result, steps

    async def page(self) -> dict[str, Any]:
        text = await self.tool("extract", {})
        tabs = (await self.tool("tabs", {}))["tabs"]
        tab: dict[str, Any] = next((t for t in tabs if t["target_id"] == text["target_id"]), {})
        return {"url": tab.get("url"), "title": tab.get("title"), "text": text["text"]}

    def save(self, b64: str, name: str) -> str:
        if self.dir is None:
            root = ensure_private_dir(runs_dir(self.c))
            old = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
            for d in old[KEEP_RUNS - 1 :]:
                shutil.rmtree(d, ignore_errors=True)
            self.dir = ensure_private_dir(root / self.ctx.job_id)
        (self.dir / name).write_bytes(base64.b64decode(b64))
        return name

    async def shot(self, name: str) -> str | None:
        """The page when a step failed, if a screenshot still works."""
        try:
            return self.save((await self.tool("screenshot", {}, 30_000))["data"], name)
        except LdsError:
            return None


# ---- the agent's tools: flows and run_flow ---------------------------------------------------------------------------
class RunFlowArgs(RunOptions):
    flow_id: str = Field(min_length=1, max_length=64)
    job_id: str | None = Field(default=None, max_length=64)  # a run this tool answered "waiting" for


async def _flows(c: Container, _s: T.Subject, _a: Any, _actor: str) -> dict[str, Any]:
    return {
        "flows": [
            {"flow_id": f.id, "name": f.name, "description": f.description, "steps": len(f.steps)}
            for f in await list_flows(c)
        ]
    }


async def _run_flow(c: Container, subject: T.Subject, a: RunFlowArgs, actor: str) -> dict[str, Any]:
    if a.job_id is None:
        run = FlowRun(profile_id=str(subject.id), **a.model_dump(include={"vars", "rows", "start_at", "only"}))
        job = await submit(c, a.flow_id, run, actor)
    else:
        job = await c.jobs.get(a.job_id)
        await check_run_access(c, job, full=False)
        if job.kind != KIND or (job.params.get("flow_id"), job.params.get("profile_id")) != (a.flow_id, subject.id):
            raise NotFound("run of this flow on this profile", a.job_id)
    deadline = time.monotonic() + agent_tools.MAX_WAIT_S
    while (job := await c.jobs.get(job.id)).status in {"queued", "running"}:
        if time.monotonic() > deadline:
            return {
                "status": "waiting",
                "job_id": job.id,
                "progress": job.progress,
                "message": job.message,
                "hint": "call run_flow again with this job_id to keep waiting",
            }
        await asyncio.sleep(0.5)
    return {"status": job.status, "job_id": job.id, "result": job.result, "error": job.error}


T.register(
    T.Tool(
        "flows",
        "none",
        "List the flows a person saved in LDS's automation builder: flow_id, name, description, number of steps.",
        agent_tools.NoArgs,
        _flows,
    )
)
T.register(
    T.Tool(
        "run_flow",
        "profile",
        f"Run a saved flow on the profile (vars fill its {{{{name}}}} placeholders; rows: once per row) and wait up to "
        f"{agent_tools.MAX_WAIT_S} s: status succeeded or failed with each step's result, or waiting with job_id "
        "(call run_flow again with it). A failed step names its number and the screenshot taken then.",
        RunFlowArgs,
        _run_flow,
    )
)
