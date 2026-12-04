"""Optional runtime-host features, loaded by `lds-runtime` at start."""

from __future__ import annotations

from typing import Any


def load_extensions(host: Any) -> list[Any]:
    from lds.diagnostics.browser import DiagnosticsExtension
    from lds.runtime.browser.agent import AgentExtension
    from lds.runtime.browser.screencast import ScreencastExtension

    return [DiagnosticsExtension(), ScreencastExtension(), AgentExtension()]
