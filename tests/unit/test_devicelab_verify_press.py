"""The verify run's press lands on the capture page itself, not on the blank tab before it (audio.output_latency
was 'nothing observed' when a cold session's first second still showed about:blank)."""

import asyncio
from types import SimpleNamespace

from lds.diagnostics import browser


class FakeCdp:
    def __init__(self, pages):
        self.pages, self.sent = list(pages), []
        self.pressed = False

    async def send(self, method, params=None, session=None):
        self.sent.append(method)
        if method == "Input.dispatchMouseEvent" and (params or {}).get("type") == "mouseReleased":
            self.pressed = True
        if method == "Runtime.evaluate":
            expr = (params or {}).get("expression") or ""
            if "__ldsTapSeen" in expr:
                return {"result": {"value": 1 if self.pressed else 0}}
            return {"result": {"value": self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]}}
        return {}


def test_the_press_waits_for_the_capture_page():
    ext = browser.DiagnosticsExtension()
    cdp = FakeCdp(["blank complete", "/lab.html loading", "/lab.html interactive", "/lab.html complete"])
    ext.host = SimpleNamespace(cdp=cdp, supervisor=SimpleNamespace(page_session=lambda t: (t, "s1")))
    asyncio.run(ext._press("t1"))
    # interactive is not enough: the page's module script (its pointerdown listener) runs after it
    assert cdp.sent[:4] == ["Runtime.evaluate"] * 4
    assert cdp.sent.count("Input.dispatchMouseEvent") == 2
    assert cdp.pressed


def test_the_press_is_sent_again_until_the_page_saw_it():
    """Acknowledged input can miss the page's pointerdown listener; the press is repeated until it landed."""

    class MissOnce(FakeCdp):
        def __init__(self):
            super().__init__(["/lab.html complete"])
            self.releases = 0

        async def send(self, method, params=None, session=None):
            if method == "Input.dispatchMouseEvent" and (params or {}).get("type") == "mouseReleased":
                self.releases += 1
                self.pressed = self.releases >= 2
                self.sent.append(method)
                return {}
            return await super().send(method, params, session)

    ext = browser.DiagnosticsExtension()
    cdp = MissOnce()
    ext.host = SimpleNamespace(cdp=cdp, supervisor=SimpleNamespace(page_session=lambda t: (t, "s1")))
    asyncio.run(ext._press("t1"))
    assert cdp.releases == 2
