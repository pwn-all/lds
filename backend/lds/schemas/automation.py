"""Flows: a saved list of the agent's steps (lds.automation.tools.Step) plus the wasm step, run as a job.

A step's strings may name variables as {{name}}; a variable's value may be secret:<id> (lds.security.secrets), resolved
when the run starts and masked by the log redaction. A saved step never targets a ref (it names a node of one page
load); xy works, the editor marks it fragile.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from lds.automation.tools import Step
from lds.schemas.environment import Strict

MODULE_NAME = r"^[a-z0-9][a-z0-9_-]{0,63}$"
VarName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
Vars = dict[VarName, Annotated[str, Field(max_length=4096)]]


class WasmStep(Strict):
    """A module of the library (lds.automation.wasm) reads {input, vars, page} and proposes variables and steps; it
    acts on nothing itself."""

    type: Literal["wasm"]
    module: str = Field(pattern=MODULE_NAME)
    input: JsonValue = None
    optional: bool = False


FlowStep = Annotated[Step | WasmStep, Field(discriminator="type")]


class FlowBody(Strict):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    steps: list[FlowStep] = Field(default_factory=list, max_length=1000)


class FlowOut(FlowBody):
    id: str
    created_at: datetime
    updated_at: datetime


class RunOptions(Strict):
    """rows: the flow runs once per row, the row's variables over vars. start_at: from this step (0-based) on; only:
    just this step."""

    vars: Vars = Field(default_factory=dict)
    rows: list[Vars] | None = Field(default=None, min_length=1, max_length=10_000)
    start_at: int | None = Field(default=None, ge=0)
    only: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_range(self) -> RunOptions:
        if self.start_at is not None and self.only is not None:
            raise ValueError("give start_at or only, not both")
        return self


class FlowRun(RunOptions):
    profile_id: str = Field(min_length=1, max_length=64)


class WasmOutput(Strict):
    """What a module writes to stdout (one JSON object); its steps are inserted after the wasm step."""

    vars: Vars | None = None
    steps: list[FlowStep] | None = None
    result: JsonValue = None
    error: str | None = Field(default=None, max_length=2000)
