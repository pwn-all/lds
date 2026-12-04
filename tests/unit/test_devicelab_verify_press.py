"""The verify run's press lands on the capture page itself, not on the blank tab before it (audio.output_latency
was 'nothing observed' when a cold session's first second still showed about:blank)."""

import asyncio
from types import SimpleNamespace

from lds.diagnostics import browser


class FakeCdp:
    def __init__(self, pages):
        self.pages, self.sent = list(pages), []

    async def send(self, method, params=None, session=None):
        self.sent.append(method)
        if method == "Runtime.evaluate":
            return {"result": {"value": self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]}}
        return {}


def test_the_press_waits_for_the_capture_page():
    ext = browser.DiagnosticsExtension()
    cdp = FakeCdp(["blank complete", "/lab.html loading", "/lab.html interactive", "/lab.html complete"])
    ext.host = SimpleNamespace(cdp=cdp, supervisor=SimpleNamespace(page_session=lambda t: (t, "s1")))
    asyncio.run(ext._press("t1"))
    # interactive is not enough: the page's module script (its pointerdown listener) runs after it
    assert cdp.sent == ["Runtime.evaluate"] * 4 + ["Input.dispatchMouseEvent"] * 2
