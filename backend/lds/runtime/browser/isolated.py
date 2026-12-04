"""Read a tab in LDS’s isolated script world."""

from __future__ import annotations

import weakref
from typing import Any

from lds.core.errors import LdsError
from lds.runtime.browser.cdp import CdpError

WORLD = "lds"
# per connection: {session: (frame id, loaderId, execution context id)} of the main frame's current document
_worlds: weakref.WeakKeyDictionary[Any, dict[str, tuple[str, str, int]]] = weakref.WeakKeyDictionary()


async def _context(cdp: Any, session_id: str, fresh: bool) -> int:
    """The world of the main frame's document: created once per (session, frame, loaderId), then cached."""
    frame = (await cdp.send("Page.getFrameTree", {}, session_id))["frameTree"]["frame"]
    doc = (frame["id"], frame["loaderId"])
    known = _worlds.setdefault(cdp, {})
    if not fresh and (hit := known.get(session_id)) and hit[:2] == doc:
        return hit[2]
    made = await cdp.send(
        "Page.createIsolatedWorld",
        {"frameId": doc[0], "worldName": WORLD, "grantUniveralAccess": False},  # sic: CDP's spelling
        session_id,
    )
    known[session_id] = (*doc, int(made["executionContextId"]))
    return known[session_id][2]


async def evaluate(cdp: Any, session_id: str, expression: str, timeout: float = 30, await_promise: bool = True) -> Any:
    """The expression's value (returnByValue) in the "lds" world; a world that went away with its document is made
    again once."""
    for fresh in (False, True):
        ctx = await _context(cdp, session_id, fresh)
        params = {"expression": expression, "contextId": ctx, "awaitPromise": await_promise, "returnByValue": True}
        try:
            res = await cdp.send("Runtime.evaluate", params, session_id, timeout=timeout)
        except CdpError as e:
            if fresh or "Cannot find context" not in str(e):
                raise LdsError("cdp_error", str(e)) from e
            continue
        if "exceptionDetails" in res:
            d = res["exceptionDetails"]
            raise LdsError("js_exception", str((d.get("exception") or {}).get("description") or d.get("text")))
        return res.get("result", {}).get("value")
    raise AssertionError("unreachable")
