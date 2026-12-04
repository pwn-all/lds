"""Profile state machine."""

from __future__ import annotations

from lds.core.errors import Conflict

TRANSITIONS: dict[str, frozenset[str]] = {
    "CREATED": frozenset({"VALIDATING"}),
    "STOPPED": frozenset({"VALIDATING"}),
    "ERROR": frozenset({"VALIDATING", "STOPPED"}),
    "CRASHED": frozenset({"VALIDATING", "STOPPED"}),
    "VALIDATING": frozenset({"QUEUED", "ERROR", "STOPPED"}),
    "QUEUED": frozenset({"STARTING", "STOPPED", "ERROR"}),
    "STARTING": frozenset({"RUNNING", "ERROR", "STOPPING", "CRASHED"}),
    "RUNNING": frozenset({"STOPPING", "CRASHED", "STOPPED"}),
    "STOPPING": frozenset({"STOPPED", "CRASHED", "ERROR"}),
    "IMPORT_FAILED": frozenset({"CREATED"}),
}

ACTIVE = frozenset({"VALIDATING", "QUEUED", "STARTING", "RUNNING", "STOPPING"})
STARTABLE = frozenset({"CREATED", "STOPPED", "ERROR", "CRASHED"})


def check_transition(current: str, new: str) -> None:
    if new not in TRANSITIONS.get(current, frozenset()):
        raise Conflict(f"profile cannot go from {current} to {new}")
