"""The interactive WebKit session (lds.runtime.webkit.Live) on the real engine: the device's window and
viewport, focus, frames for the live view, and input for a person and an agent: a tap on a phone is a touch sequence
the page sees as Safari on iOS delivers it (touch and pointer events of type touch, then a tap's compatibility mouse
events and click, no mouse-type pointer events), keys and text reach a focused field, requestPermission() asked in a
tap is answered like a person who declines. The Device Lab session around it is test_devicelab_sessions.py."""

import asyncio
import base64
import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.unit.test_devicelab_engines import docs_of, iphone_doc

needs_webkit = pytest.mark.usefixtures("webkit_engine")  # the LDS prefix, else fail (stock) or skip (none)
PAGE = b"""<!doctype html><meta charset=utf-8>
<meta name="viewport" content="width=device-width, initial-scale=1.0"><title>lds</title>
<body style="margin:0"><button id=b style="position:absolute;left:50px;top:50px;width:120px;height:60px">tap</button>
<input id=i style="position:absolute;left:10px;top:200px;width:200px;height:30px">
<script>
window.log = [];
for (const t of ['touchstart', 'touchend', 'pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click'])
  addEventListener(t, (e) => log.push(t + (e.pointerType !== undefined ? ':' + e.pointerType : '')
    + (e.isTrusted ? '' : ':untrusted')), true);
window.asked = null;
document.getElementById('b').addEventListener('click', () => DeviceOrientationEvent.requestPermission()
  .then((v) => { window.asked = v; }, (e) => { window.asked = e.name; }));
</script>"""


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


IPHONE = engines.webkit_device(docs_of(iphone_doc()))
IPHONE_ENV = {"screen": {"width": 390, "height": 844}, "device_scale_factor": 3, "touch": True,
              "max_touch_points": 5}  # fmt: skip


async def read(live, script):
    r = await live.request({"type": "evaluate", "script": script})
    assert r["ok"], r
    return json.loads(r["result"])


async def tap(live, x, y):
    for event in ("touchStart", "touchEnd"):
        await live.send({"type": "touch", "event": event, "x": x, "y": y, "id": 0})
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.6)


@needs_webkit
async def test_a_person_or_an_agent_taps_and_types_on_an_iphone(url):
    live = await webkit.Live.start(IPHONE_ENV, url, device=IPHONE, pointer="coarse", hover=False)
    try:
        assert live.url == url
        state = await read(live, "JSON.stringify([innerWidth, innerHeight, outerWidth, outerHeight, "
                                 "devicePixelRatio, document.hasFocus(), document.visibilityState])")  # fmt: skip
        assert state == [390, 699, 390, 699, 3, True, "visible"], state
        async with live.frames() as q:  # the live view: a PNG of the view at CSS pixels
            frame = await asyncio.wait_for(q.get(), 15)
        assert frame["type"] == "frame" and frame["format"] == "png", frame.keys()
        png = base64.b64decode(frame["data"])
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", png[16:24]) == (390, 699)
        assert frame["metadata"] == {"deviceWidth": 390, "deviceHeight": 699}

        await tap(live, 110, 80)  # the button
        log = await read(live, "JSON.stringify(log)")
        assert log == ["pointerdown:touch", "touchstart", "pointerup:touch", "touchend", "mousedown", "mouseup",
                       "click:mouse"], log  # fmt: skip
        assert await read(live, "JSON.stringify(window.asked)") == "denied"  # asked in a tap: a person who declines

        await tap(live, 100, 215)  # the field, then an agent types
        await live.send({"type": "text", "text": "Hello"})
        for event in ("keyDown", "keyUp"):
            await live.send({"type": "key", "event": event, "key": "Backspace"})
        await asyncio.sleep(0.5)
        assert await read(live, "JSON.stringify([document.activeElement.id, document.getElementById('i').value])") \
            == ["i", "Hell"]  # fmt: skip

        shot = await live.request({"type": "screenshot"})
        assert base64.b64decode(shot["png_base64"])[:4] == b"\x89PNG"
        await read(live, "document.body.style.minHeight = '4000px', 1")
        full = await live.request({"type": "screenshot", "full_page": True})
        height = lambda s: int.from_bytes(base64.b64decode(s["png_base64"])[20:24], "big")  # noqa: E731 PNG IHDR
        assert height(full) > height(shot)  # the whole document, not the view
        await live.send({"type": "navigate", "url": url + "?again"})
        for _ in range(50):
            if live.url.endswith("?again"):
                break
            await asyncio.sleep(0.1)
        assert live.url == url + "?again"
    finally:
        await live.close()
    assert live.ended.is_set() and live.proc is not None and live.proc.returncode is not None


SWIPE_LOG = """window.slog = [];
for (const t of ['touchstart', 'touchmove', 'touchend', 'pointerdown', 'pointermove', 'pointerup', 'pointercancel',
  'wheel', 'mousedown', 'click']) addEventListener(t, (e) => { const k = t + (e.isTrusted ? '' : ':untrusted');
  if (!slog.includes(k)) slog.push(k); }, {capture: true, passive: true});
document.body.style.minHeight = '8000px'; scrollTo(0, 0); 1"""


@needs_webkit
async def test_a_finger_swipe_scrolls_on_with_momentum_and_is_no_wheel(url):
    """A swipe on an iPhone is the device's: trusted touch and pointer events (on Cocoa the pointer is cancelled
    when the pan starts, as iOS's scroll view takes it: mac 0024), the page follows the finger and scrolls on after
    it lifts (momentum), and no listener sees a wheel event (0073) or a click. The agent's wheel is such a flick
    (Live.finger_input) and scrolls back."""
    live = await webkit.Live.start(IPHONE_ENV, url, device=IPHONE, pointer="coarse", hover=False)
    try:
        assert await read(live, SWIPE_LOG) == 1
        await asyncio.sleep(1)  # the page's new height reaches the scrolling tree, as a laid-out page has it
        for i in range(11):  # 300 px up in 160 ms, lifted while moving
            event = "touchStart" if i == 0 else "touchMove"
            await live.send({"type": "touch", "event": event, "x": 195, "y": 600 - 30 * i, "id": 0})
            await asyncio.sleep(0.016)
        await live.send({"type": "touch", "event": "touchEnd", "x": 195, "y": 300, "id": 0})
        await asyncio.sleep(0.3)
        lifted = await read(live, "scrollY")
        await asyncio.sleep(2.5)
        settled, log = await read(live, "JSON.stringify([scrollY, slog])")
        assert 250 < lifted < settled and settled > 450, (lifted, settled)  # on after the lift, past the finger
        after = (["pointercancel"] if webkit.MAC else ["pointerup"]) + ["touchend"]  # GTK's drag keeps the pointer
        assert log == ["pointerdown", "touchstart", "pointermove", "touchmove", *after], log
        await live.send({"type": "wheel", "x": 195, "y": 300, "deltaX": 0, "deltaY": -300})  # an agent's wheel
        await asyncio.sleep(3)
        back, log = await read(live, "JSON.stringify([scrollY, slog])")
        assert back < settled - 250 and "wheel" not in log and "click" not in log, (settled, back, log)
    finally:
        await live.close()


@needs_webkit
async def test_a_desktop_session_takes_the_mouse(url):
    """A Mac: mouse-type pointer events and a click from the mouse, no Touch Events API (0011)."""
    mac = {"window": {"inner": {"width": 1412, "height": 761}, "outer": {"width": 1412, "height": 813}},
           "touch_events": False}  # fmt: skip
    live = await webkit.Live.start({"screen": {"width": 1470, "height": 956}}, url, device=mac)
    try:
        for event in ("mouseMoved", "mousePressed", "mouseReleased"):
            await live.send({"type": "mouse", "event": event, "x": 110, "y": 80, "button": "left"})
        await asyncio.sleep(0.6)
        log = await read(live, "JSON.stringify([log, typeof TouchEvent, outerHeight, innerHeight])")
        assert log == [["pointerdown:mouse", "mousedown", "pointerup:mouse", "mouseup", "click:mouse"], "undefined",
                       813, 761], log  # fmt: skip
        failed = await live.request({"type": "evaluate", "script": "nope("})  # the page's error goes back
        assert failed["ok"] is False and "SyntaxError" in failed["error"], failed
    finally:
        await live.close()


ZONE = "JSON.stringify([Intl.DateTimeFormat().resolvedOptions().timeZone, new Date(2026, 6, 1).getTimezoneOffset()])"


@needs_webkit
async def test_a_new_exits_zone_reaches_the_next_page(url):
    """A new exit's zone mid-session (Live.set_timezone, the Device Lab's exit re-check). WebKitGTK: the
    page keeps its zone and the next navigation runs in a new web process with the new TZ; the Cocoa and Windows
    ports take the zone only at start and say so."""
    live = await webkit.Live.start({"timezone": "America/New_York"}, url)
    try:
        assert await read(live, ZONE) == ["America/New_York", 240]
        why = await live.set_timezone("Asia/Tokyo")
        if webkit.WINDOWS or webkit.MAC:
            assert why and "only when the session starts" in why
            return
        assert why is None and await read(live, ZONE) == ["America/New_York", 240]  # this page keeps its zone
        await live.send({"type": "navigate", "url": url + "?next"})
        for _ in range(100):
            if live.url.endswith("?next"):
                break
            await asyncio.sleep(0.1)
        assert await read(live, ZONE) == ["Asia/Tokyo", -540] and not live.ended.is_set()
    finally:
        await live.close()
