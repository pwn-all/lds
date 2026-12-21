"""The verify run's press lands on the capture page itself, not on the blank tab before it (audio.output_latency
was 'nothing observed' when a cold session's first second still showed about:blank)."""

import asyncio
from types import SimpleNamespace

from lds.diagnostics import browser


class FakeCdp:
    def __init__(self, pages, active=(True,), world=False):
        self.pages, self.active, self.sent, self.world, self.in_world = list(pages), list(active), [], world, []

    async def send(self, method, params=None, session=None):
        self.sent.append(method)
        if method == "Page.getFrameTree" and self.world:
            return {"frameTree": {"frame": {"id": "F1"}}}
        if method == "Page.createIsolatedWorld" and self.world:
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            expr = (params or {}).get("expression", "")
            if (params or {}).get("contextId") == 7:
                self.in_world.append(expr)
            if "addEventListener('pointerdown'" in expr:
                return {"result": {"value": 1}}
            if "userActivation" in expr:
                val = self.active.pop(0) if len(self.active) > 1 else self.active[0]
            else:
                val = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
            return {"result": {"value": val}}
        return {}


def test_the_press_waits_for_the_capture_page():
    ext = browser.DiagnosticsExtension()
    cdp = FakeCdp(["blank complete", "/lab.html loading", "/lab.html interactive", "/lab.html complete"])
    ext.host = SimpleNamespace(cdp=cdp, supervisor=SimpleNamespace(page_session=lambda t: (t, "s1")))
    asyncio.run(ext._press("t1"))
    # interactive is not enough: the page's module script (its pointerdown listener) runs after it
    assert cdp.sent == [
        "Runtime.evaluate",
        "Runtime.evaluate",
        "Runtime.evaluate",
        "Runtime.evaluate",
        "Page.bringToFront",
        "Page.getFrameTree",  # no isolated world here: the press waits for activation alone
        "Input.dispatchMouseEvent",
        "Input.dispatchMouseEvent",
        "Runtime.evaluate",
    ]


def test_the_press_retries_until_user_activation_lands():
    """A dropped press before first paint or under load must be retried until hasBeenActive is true."""
    ext = browser.DiagnosticsExtension()
    cdp = FakeCdp(["/lab.html complete"], active=[False, False, True])
    ext.host = SimpleNamespace(cdp=cdp, supervisor=SimpleNamespace(page_session=lambda t: (t, "s1")))
    asyncio.run(ext._press("t1"))
    assert cdp.sent.count("Input.dispatchMouseEvent") == 6


def test_the_press_never_clicks_blank_if_page_never_completes(monkeypatch):
    async def fast_sleep(_delay):
        return None

    monkeypatch.setattr(browser.asyncio, "sleep", fast_sleep)
    ext = browser.DiagnosticsExtension()
    cdp = FakeCdp(["blank complete"])
    ext.host = SimpleNamespace(cdp=cdp, supervisor=SimpleNamespace(page_session=lambda t: (t, "s1")))
    asyncio.run(ext._press("t1"))
    assert "Input.dispatchMouseEvent" not in cdp.sent


def test_the_press_waits_for_the_pages_own_pointerdown():
    """A phone's first touch dropped before the page's first frame leaves the next press a move: its end activates
    the page with no pointerdown, which browser.tap records. An isolated world (no global the page could list) waits
    for two frames, then sees the pointerdown; the press repeats until it and activation are there."""
    ext = browser.DiagnosticsExtension()
    cdp = FakeCdp(["/lab.html complete"], active=[False, True], world=True)
    ext.host = SimpleNamespace(cdp=cdp, supervisor=SimpleNamespace(page_session=lambda t: (t, "s1")))
    asyncio.run(ext._press("t1"))
    assert cdp.sent.count("Input.dispatchMouseEvent") == 4
    arm, *checks = cdp.in_world
    assert "addEventListener('pointerdown'" in arm and "requestAnimationFrame" in arm
    assert checks and all(c.startswith("pressed && ") for c in checks)
    assert cdp.sent.index("Page.createIsolatedWorld") < cdp.sent.index("Input.dispatchMouseEvent")
