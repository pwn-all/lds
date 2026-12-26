"""Natural input of the agent's tools on a running Chromium profile (human input):
tests/support/pages/agent_input_stand.html records what the page sees, with its hover menu, debounced search and
one-time-code boxes."""

import asyncio
import signal
import sys
import time

import psutil
import pytest

from tests.conftest import chromium_or_skip
from tests.integration.test_agent_tools_browser import needs, page_log, stand, started, tools  # noqa: F401 (fixture)

pytestmark = pytest.mark.chromium
SEED = "5a" * 16  # a fixed noise seed: the same motor profile, so the same timing, at every run


def first(log, kind, **match):
    return next(e for e in log if e["type"] == kind and all(e.get(k) == v for k, v in match.items()))


async def test_a_desktop_profile_hovers_types_per_key_and_scrolls_in_notches(api, container, stand):  # noqa: F811
    chromium_or_skip()
    pid = await started(api, environment={"noise_seed": SEED}, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    assert (await tool("navigate", url=stand.replace("agent_stand", "agent_input_stand")))["status"] == "loaded"
    motor = (await api.get(f"/profiles/{pid}/agent")).json()["motor"]

    clicked = await tool("click", target={"css": "#products"})
    assert clicked["input"] == "natural" and clicked["duration_ms"] > 150
    log = await page_log(container, pid)
    kinds = [e["type"] for e in log]
    assert kinds.index("menu-open") < kinds.index("mousedown")  # the hover-intent menu opened before the press
    assert kinds[: kinds.index("pointerdown")].count("pointermove") >= 5  # a path, not a jump
    down, up = first(log, "pointerdown"), first(log, "pointerup")
    assert down["isTrusted"] and down["pointerType"] == "mouse" and 25 <= up["t"] - down["t"] <= 320

    typed = await tool("type", text="laptop", target={"css": "#search"})
    await asyncio.sleep(0.3)  # the last debounce
    searches = await page_log(container, pid, "searches")
    assert searches[-1] == "laptop" and len(searches) >= 3 and all("laptop".startswith(s) for s in searches)
    assert 0.5 * 6 * 12_000 / motor["wpm"] < typed["duration_ms"]  # 6 keys at the profile's pace (12000 ms/wpm a key)

    await tool("type", text="123456", target={"css": ".otp input"})
    await asyncio.sleep(0.1)
    assert await page_log(container, pid, "otp") == list("123456")  # each box got its key after the focus moved
    keys = [e for e in await page_log(container, pid) if e["type"] == "keydown"]
    assert [e["code"] for e in keys[-6:]] == [f"Digit{d}" for d in "123456"] and all(e["isTrusted"] for e in keys)

    await tool("scroll", dy=360)
    await asyncio.sleep(0.3)
    wheel = [e["deltaY"] for e in await page_log(container, pid) if e["type"] == "wheel"]
    assert wheel and set(wheel) == {motor["notch"]}  # whole notches of the profile's wheel
    assert await page_log(container, pid, "scrollY") > 0


async def test_instant_input_still_sends_everything_at_once(api, container, stand):  # noqa: F811
    chromium_or_skip()
    pid = await started(api, environment={"noise_seed": SEED}, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    await tool("navigate", url=stand.replace("agent_stand", "agent_input_stand"))
    clicked = await tool("click", target={"css": "#products"}, input="instant")
    assert clicked["input"] == "instant" and clicked["duration_ms"] == 0
    typed = await tool("type", text="laptop", target={"css": "#search"}, input="instant")
    assert typed["duration_ms"] == 0
    await asyncio.sleep(0.3)
    assert await page_log(container, pid, "searches") == ["laptop"]  # one burst: the debounce fired once
    kinds = [e["type"] for e in await page_log(container, pid)]
    assert "mousedown" in kinds and kinds.count("pointermove") <= 2  # a jump to the button


@pytest.mark.parametrize("mode", ["natural", "instant"])
async def test_input_waits_for_the_pages_first_paint(api, container, stand, mode):  # noqa: F811
    """Until a page's first frame is on the screen Chromium drops presses and keys and lets mouse moves through: on a
    slow host input right after a load reported success and the page got nothing."""
    chromium_or_skip()
    pid = await started(api, environment={"noise_seed": SEED}, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    await tool("navigate", url=stand.replace("agent_stand", "agent_slow_paint_stand"))
    await tool("press", key="a", input=mode)
    await tool("click", target={"css": "#go"}, input=mode)
    kinds = [e["type"] for e in await page_log(container, pid)]
    assert [k for k in kinds if k != "pointermove"] == ["keydown", "pointerdown", "mousedown", "click"], kinds


@pytest.mark.skipif(sys.platform == "win32", reason="no SIGSTOP")
async def test_input_waits_while_the_gpu_process_draws_no_frame(api, container, stand):  # noqa: F811
    """A machine whose GPU process is late (a cold start, no GPU): the page has loaded and has had no frame for seconds.
    The mouse moves arrived, the press was dropped."""
    chromium_or_skip()
    pid = await started(api, environment={"noise_seed": SEED}, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    mine = psutil.Process().children(recursive=True)
    gpu = [p for p in mine if "--type=gpu-process" in " ".join(p.cmdline())]
    assert gpu, "the browser has no GPU process"

    def tell(sig: signal.Signals) -> None:
        for p in gpu:
            p.send_signal(sig)

    tell(signal.SIGSTOP)
    late = asyncio.get_running_loop().call_later(4, tell, signal.SIGCONT)
    try:
        await tool("navigate", url=stand.replace("agent_stand", "agent_input_stand"))
        await tool("click", target={"css": "#products"})
        assert late.when() < asyncio.get_running_loop().time()  # it waited for the frames
    finally:
        late.cancel()
        tell(signal.SIGCONT)
    assert "mousedown" in [e["type"] for e in await page_log(container, pid)]


async def test_input_on_a_page_that_paints_nothing_does_not_wait_long(api, container, stand):  # noqa: F811
    chromium_or_skip()
    pid = await started(api, environment={"noise_seed": SEED}, automation={"cdp_enabled": True})
    tool = tools(api, pid)
    await tool("navigate", url=stand.replace("agent_stand", "agent_blank_stand"))
    began = time.monotonic()
    await tool("press", key="a", input="instant")
    assert time.monotonic() - began < 3


async def test_a_phone_profile_taps_without_hover_and_scrolls_with_its_finger(api, container, stand):  # noqa: F811
    """Patch 0042 (touch_input): natural taps are the phone's finger with a tap's hold; a scroll drags, no wheel."""
    chromium_or_skip()
    needs("touch_input")
    pid = await started(api, template_id="android-chrome-phone", automation={"cdp_enabled": True})
    tool = tools(api, pid)
    await tool("navigate", url=stand.replace("agent_stand", "agent_input_stand"))
    assert (await api.get(f"/profiles/{pid}/agent")).json()["motor"]["device"] == "phone"
    tapped = await tool("click", target={"css": "#tap"})
    assert tapped["input"] == "natural" and tapped["duration_ms"] > 50
    log = await page_log(container, pid)
    start, end = first(log, "touchstart", target="tap"), first(log, "touchend", target="tap")
    assert start["isTrusted"] and 25 <= end["t"] - start["t"] <= 320  # a finger's tap, held as a person holds it
    assert first(log, "pointerdown")["pointerType"] == "touch"
    assert not [e for e in log if e["type"] == "pointermove" and e["t"] < start["t"]]  # a finger does not hover
    assert any(e["type"] == "click" and e["target"] == "tap" for e in log)

    await tool("scroll", dy=500)
    await asyncio.sleep(0.5)
    log = await page_log(container, pid)
    assert not [e for e in log if e["type"] == "wheel"]  # a phone has no wheel
    assert sum(e["type"] == "touchstart" for e in log) >= 3  # the tap and two drags
    assert await page_log(container, pid, "scrollY") > 250
