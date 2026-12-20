"""Native WebKit patches 0011-0015 on the real engine: a device's screen (available area,
color gamut, dynamic range, orientation), its window and viewport (a phone's 980 px layout, the safe area) and
Safari's event surface (no Touch Events API on a Mac, GestureEvent, window.orientation, DeviceOrientationEvent in
iOS's shape with requestPermission), each from webkit.run's `device` (engines.webkit_device), in the page and checked
against what the stock engine shows without it. The interactive session is test_webkit_live.py."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc

needs_webkit = pytest.mark.usefixtures("webkit_engine")  # the LDS prefix, else fail (stock) or skip (none)
META = '<meta name="viewport" content="width=device-width, initial-scale=1.0">'  # the capture page's
# The page asks for the motion permission itself, as it loads: a script the runner evaluates counts as a user gesture
# (WebKitGTK's API forces one), the page's own does not.
ASK = ("<script>const D = window.DeviceOrientationEvent; window.asked = D && D.requestPermission ? "
       "D.requestPermission().then((v) => v, (e) => e.name + ': ' + e.message) : 'none';</script>")  # fmt: skip
PAGES = {
    "/": f"<!doctype html><meta charset=utf-8>{META}<title>lds</title><body><p>device</p>{ASK}",
    "/wide": "<!doctype html><meta charset=utf-8><title>lds</title><body><p>no viewport meta</p>",
}


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0], "").encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def url():
    """Pages on 127.0.0.1: a secure context, as the device's https capture (DeviceOrientationEvent is [SecureContext])."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


# What a page reads of the surfaces (an async function body for call_async).
SURFACE = """
  const mq = (q) => matchMedia(q).matches, s = screen, o = s.orientation, w = window;
  const fails = (f) => { try { f(); return 'ok'; } catch (e) { return e.name; } };
  const DOE = w.DeviceOrientationEvent, GE = w.GestureEvent;
  const out = {
    avail: [s.availLeft, s.availTop, s.availWidth, s.availHeight], screen: [s.width, s.height],
    gamut: ['rec2020', 'p3', 'srgb'].filter((g) => mq('(color-gamut: ' + g + ')')),
    range: ['high', 'standard'].filter((r) => mq('(dynamic-range: ' + r + ')')),
    orientation: o ? [o.type, o.angle] : null, windowOrientation: 'orientation' in w ? w.orientation : 'absent',
    touch: [typeof w.TouchEvent, typeof w.Touch, typeof w.TouchList, typeof document.createTouch,
            fails(() => document.createEvent('TouchEvent'))],
    gesture: [typeof GE, 'ongesturestart' in w, 'ongesturechange' in document.body, fails(() => new GE('x'))],
    orient: [typeof DOE, typeof w.DeviceMotionEvent, 'ondeviceorientation' in w,
             typeof DOE === 'function' ? typeof DOE.requestPermission : 'none',
             typeof DOE === 'function' && 'webkitCompassHeading' in DOE.prototype,
             typeof DOE === 'function' && 'absolute' in DOE.prototype,
             fails(() => document.createEvent('DeviceOrientationEvent'))],
  };
  if (typeof GE === 'function') {
    const e = document.createEvent('GestureEvent');
    e.initGestureEvent('gesturechange', true, true, window, 0, 0, 0, 10, 20, false, false, true, false, null, 1.5, 45);
    out.gestureEvent = [e instanceof GE, e instanceof UIEvent, e.type, e.scale, e.rotation, e.shiftKey,
                        Object.getOwnPropertyNames(GE.prototype).sort()];
  }
  if (typeof DOE === 'function' && DOE.requestPermission)  // the page's own call, no user gesture: iOS's NotAllowedError
    out.permission = await window.asked;
  return JSON.stringify(out);
"""
IPHONE = engines.webkit_device(docs_of(iphone_doc()))
MAC = engines.webkit_device(docs_of(safari_doc()))
IPHONE_ENV = {"screen": {"width": 390, "height": 844}, "device_scale_factor": 3}
MAC_ENV = {"screen": {"width": 1440, "height": 900}, "device_scale_factor": 2}
GESTURE_PROTO = ["altKey", "constructor", "ctrlKey", "initGestureEvent", "metaKey", "rotation", "scale", "shiftKey",
                 "target"]  # fmt: skip
# the engine's own Touch Events API without a device: WebKitGTK compiles it in; the Cocoa port has none without a touch
# device's parameters (mac 0022), as Safari on macOS
STOCK_TOUCH = (["undefined"] * 4 + ["NotSupportedError"]) if webkit.MAC else (["function"] * 4 + ["ok"])


def surface(url, env=None, device=None, path="/"):
    r = webkit.run(env or {}, url + path, action="call_async", script=SURFACE, timeout_ms=30000, device=device)
    return json.loads(r["result"])


@needs_webkit
def test_an_iphone_has_its_screen_and_safari_on_ios_event_surface(url):
    """The available screen, P3 and HDR, portrait at angle 0 (window.orientation 0), GestureEvent with its
    handlers, DeviceOrientationEvent in iOS's shape whose requestPermission needs a user gesture, Touch Events."""
    out = surface(url, IPHONE_ENV, IPHONE)
    assert out["avail"] == [0, 0, 390, 844] and out["screen"] == [390, 844], out
    assert (out["gamut"], out["range"]) == (["p3", "srgb"], ["high", "standard"]), out
    assert (out["orientation"], out["windowOrientation"]) == (["portrait-primary", 0], 0), out
    assert out["touch"] == ["function", "function", "function", "function", "ok"], out
    assert out["gesture"] == ["function", True, True, "TypeError"], out  # no constructor, as Safari's
    assert out["gestureEvent"] == [True, True, "gesturechange", 1.5, 45, True, GESTURE_PROTO], out
    assert out["orient"] == ["function", "function", True, "function", True, False, "ok"], out
    assert out["permission"] == (
        "NotAllowedError: Requesting device orientation access requires a user gesture to prompt"
    ), out


@needs_webkit
def test_a_mac_has_no_touch_events_api_and_the_desktop_shape(url):
    """Safari on macOS has no TouchEvent, Touch, TouchList or document.createTouch, and createEvent('TouchEvent')
    throws; SD5: GestureEvent without the ongesture* handlers, the W3C DeviceOrientationEvent without requestPermission,
    landscape at angle 0, the available area below the menu bar."""
    out = surface(url, MAC_ENV, MAC)
    assert out["touch"] == ["undefined", "undefined", "undefined", "undefined", "NotSupportedError"], out
    assert out["avail"] == [0, 25, 1440, 875] and out["orientation"] == ["landscape-primary", 0], out
    assert (out["gamut"], out["range"], out["windowOrientation"]) == (["p3", "srgb"], ["high", "standard"], "absent")
    assert out["gesture"] == ["function", False, False, "TypeError"], out
    assert out["orient"] == ["function", "function", True, "undefined", False, True, "ok"], out
    assert "permission" not in out


@needs_webkit
def test_without_a_device_the_engine_is_stock(url):
    """No device parameters: WebKitGTK's own surface (the stock package's): Touch Events, no GestureEvent, no device
    orientation or screen.orientation, sRGB without HDR, the whole screen available. The Cocoa port's own is Safari on
    macOS's: no Touch Events, screen.orientation (landscape at angle 0)."""
    out = surface(url, MAC_ENV)
    assert out["touch"] == STOCK_TOUCH, out
    assert out["gesture"][:3] == ["undefined", False, False] and "gestureEvent" not in out, out
    assert out["orient"][:3] == ["undefined", "undefined", False] and out["orient"][-1] == "NotSupportedError", out
    stock_orientation = ["landscape-primary", 0] if webkit.MAC else None
    assert (out["orientation"], out["windowOrientation"]) == (stock_orientation, "absent"), out
    assert (out["gamut"], out["range"], out["avail"]) == (["srgb"], ["standard"], [0, 0, 1440, 900]), out


@needs_webkit
def test_malformed_device_parameters_are_stock(url, monkeypatch):
    """A value outside a parameter's contract leaves the stock behaviour (each is checked by the engine)."""
    for name, value in (("LDS_TOUCH_EVENTS", "None"), ("LDS_SCREEN_AVAIL", "0,0,1440"), ("LDS_COLOR_GAMUT", "P3"),
                        ("LDS_DYNAMIC_RANGE", "hdr"), ("LDS_SCREEN_ORIENTATION", "portrait-primary,45"),
                        ("LDS_GESTURE_EVENTS", "iOS"), ("LDS_DEVICE_ORIENTATION", "1")):  # fmt: skip
        monkeypatch.setenv(name, value)
    out = surface(url, MAC_ENV, {"device_orientation": "w3c"} | {"orientation": None})
    assert out["touch"][0] == STOCK_TOUCH[0] and out["avail"] == [0, 0, 1440, 900], out
    assert (out["gamut"], out["range"], out["gesture"][0]) == (["srgb"], ["standard"], "undefined"), out
    assert out["orient"][4:6] == [False, True], out  # the W3C shape


@needs_webkit
def test_a_phone_lays_pages_out_as_safari_on_ios(url):
    """The viewport meta's width (device-width: the device's 390 px), 980 px without one, the view scaled to fit;
    a desktop keeps the window's width. The window is the device's: inner and outer size, focused and visible. 0100:
    the scaled page's devicePixelRatio stays the screen's 3 (Safari on iOS delegates the scale; GTK, Windows and macOS
    scale in WebCore: 3 x 390/980 = 1.19 before)."""
    read = ("JSON.stringify([innerWidth, innerHeight, document.documentElement.clientWidth, visualViewport.scale, "
            "outerWidth, outerHeight, document.hasFocus(), document.visibilityState, devicePixelRatio])")  # fmt: skip
    meta = json.loads(webkit.run(IPHONE_ENV, url + "/", script=read, device=IPHONE)["result"])
    assert meta == [390, 699, 390, 1, 390, 699, True, "visible", 3], meta
    wide = json.loads(webkit.run(IPHONE_ENV, url + "/wide", script=read, device=IPHONE)["result"])
    assert wide[0] == wide[2] == 980 and abs(wide[3] - 390 / 980) < 0.01, wide
    assert wide[4:] == [390, 699, True, "visible", 3], wide
    mac = json.loads(webkit.run(MAC_ENV, url + "/wide", script=read, device=MAC)["result"])
    assert mac == [1440, 789, 1440, 1, 1440, 875, True, "visible", 2], mac  # Safari's bars: outer 875, the page 789


# Safari's fingerprinting protection as a page reads it: the capture's known-answer canvas (opaque 1x1 cells, each
# unlike its neighbours: WebKit noises a pixel within its neighbours' bounds) read back, one oscillator rendered twice
# (equal sums: no noise), the screen, available area and window
PROTECTION = """
  const c = document.createElement('canvas'); c.width = c.height = 16; const g = c.getContext('2d');
  const cell = (x, y) => [(x * 37 + y * 11) % 256, (x * 13 + y * 41) % 256, (x * 7 + y * 29 + 64) % 256];
  for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) { g.fillStyle = `rgb(${cell(x, y)})`; g.fillRect(x, y, 1, 1); }
  const px = g.getImageData(0, 0, 16, 16).data; let changed = 0;
  for (let i = 0; i < px.length; i += 4) {
    const e = cell((i / 4) % 16, Math.floor(i / 64));
    if (px[i] !== e[0] || px[i + 1] !== e[1] || px[i + 2] !== e[2] || px[i + 3] !== 255) changed++;
  }
  const render = async () => { const a = new OfflineAudioContext(1, 4410, 44100), o = a.createOscillator();
    o.connect(a.destination); o.start(); return (await a.startRendering()).getChannelData(0).reduce((s, v) => s + Math.abs(v), 0); };
  const s = screen;
  return JSON.stringify({changed, audio_same: await render() === await render(),
    screen: [s.width, s.height, s.availLeft, s.availTop, s.availWidth, s.availHeight],
    window: [innerWidth, innerHeight, outerWidth, outerHeight, screenX, screenY]});
"""


@needs_webkit
def test_an_iphones_safari_protection_noises_and_answers_ioss_screen_sizes(url):
    """0103 (0087's protection with iOS's screen rule; every port, macOS too: WebPage.cpp's non-iOS function): an iPhone
    whose Safari has its fingerprinting protection reads canvas and audio back noised, its screen and available area are
    iOS's fixed size for the device's width (WebPageIOS.mm: 390 stays 390x844, a 393-wide iPhone answers 414x896) and
    its outer size the inner one; without it the engine reads back exact."""
    if "fingerprinting_protections_ios" not in webkit.features():
        pytest.skip("the prefix has no 0103 (fingerprinting_protections_ios)")

    def read(env, device):
        r = webkit.run(env, url + "/", action="call_async", script=PROTECTION, timeout_ms=30000, device=device)
        return json.loads(r["result"])

    afp = {**IPHONE, "fingerprinting_protections": "ios"}
    on = read(IPHONE_ENV, afp)
    assert on["changed"] > 0 and on["audio_same"] is False, on
    assert on["screen"] == [390, 844, 0, 0, 390, 844] and on["window"] == [390, 699, 390, 699, 0, 0], on
    wider = read({**IPHONE_ENV, "screen": {"width": 393, "height": 852}}, afp)
    assert wider["screen"] == [414, 896, 0, 0, 414, 896], wider
    off = read(IPHONE_ENV, IPHONE)
    assert off["changed"] == 0 and off["audio_same"] is True, off


@needs_webkit
def test_the_safe_area_follows_the_pages_viewport_fit(url):
    """env(safe-area-inset-*) as captured on the device: the insets under viewport-fit auto, and cover's once the
    page asks for it (the capture page's probe, engines.PROBE)."""
    insets = {"auto": [0, 0, 0, 0], "cover": [47, 0, 34, 0]}
    body = engines.probe_script({}).split("return (() => {")[0] + "return JSON.stringify([safeAuto, safeCover, wide]);"
    r = webkit.run(IPHONE_ENV, url + "/", action="call_async", script=body, device={**IPHONE, "safe_area": insets})
    assert json.loads(r["result"]) == [[0, 0, 0, 0], [47, 0, 34, 0], 980], r
    stock = webkit.run(IPHONE_ENV, url + "/", action="call_async", script=body)  # no mobile viewport, no insets
    assert json.loads(stock["result"]) == [[0, 0, 0, 0], [0, 0, 0, 0], 390], stock  # the window's width


@needs_webkit
def test_the_webkit_verify_reports_an_iphones_device_rows_applied():
    """The Device Lab check (engines.webkit_verify) of the iPhone 17e's capture: every device row (screen, window,
    viewport, Safari's event surface) APPLIED with its mechanism and accuracy, a phone's viewport included."""
    doc = iphone_doc()
    docs = docs_of(doc)
    from tests.unit.test_devicelab_engines import plan

    r = plan(doc)
    env = r.env.model_dump(mode="json", exclude_none=True)
    rows = {x["parameter"]: x for x in engines.webkit_verify(env, docs, r.rows, timeout_ms=60000)["rows"]}
    # Safari's platform rows of the optional patches 0033-0039: test_webkit_platform.py, on a prefix that has them
    shown = [p for p, (_a, key) in engines.DEVICE_ROWS.items() if key not in engines.FEATURE_KEYS]
    for p in [*shown, "display.viewport", "platform.mobile", "display.screen", "display.refresh_rate_hz"]:
        if p.removeprefix("capabilities.apis.") in engines.SAFARI_APIS and rows[p]["result"] == "UNSUPPORTED":
            assert "lacks" in rows[p]["reason"], rows[p]  # the plan's host (no prefix features) lacks it
        elif p in rows:
            assert rows[p]["result"] == "APPLIED", rows[p]
    assert rows["capabilities.apis.gesture_event"]["accuracy"] == "class"
    assert rows["platform.mobile"]["mechanism"] == "NATIVE (LDS patch)"


# engines.PROBE's measurement: the most frequent frame interval (ms) over 60 frames
RATE = engines.PROBE.split("let last = ")[1].split("meta.content")[0].replace("i < 30", "i < 60")
RATE = "let last = " + RATE + "return JSON.stringify(hz);"


@needs_webkit
def test_requestanimationframe_runs_at_the_devices_rate(url):
    """The display timer at the device's measured rate (the iPhone 17e's 58.8 Hz is max_fps 59) or any
    other (45 Hz), not WebKitGTK's own 1000 / 60 ms timer (62.5 Hz) under the virtual display."""
    def rate(env):
        return json.loads(webkit.run(env, url + "/", action="call_async", script=RATE)["result"])

    # stock: WebKitGTK's 16 ms frames; Cocoa's display link at 60 Hz (mac 0013's timer without a display over SSH)
    assert abs(rate(IPHONE_ENV) - (60 if webkit.MAC else 62.5)) <= engines.FPS_TOLERANCE
    for fps in (59, 45):
        assert abs(rate({**IPHONE_ENV, "max_fps": fps}) - fps) <= engines.FPS_TOLERANCE, fps


@needs_webkit
def test_landscape_angle_in_window_and_frame(url):
    device = {**IPHONE, "orientation": {"type": "landscape-primary", "angle": 270}}
    script = """
      const child = document.body.appendChild(document.createElement('iframe')).contentWindow;
      const read = w => [w.screen.orientation.type, w.screen.orientation.angle, w.orientation];
      return JSON.stringify([read(window), read(child)]);
    """
    env = {**IPHONE_ENV, "screen": {"width": 844, "height": 390}}
    out = webkit.run(env, url + "/", action="call_async", script=script, device=device)
    assert json.loads(out["result"]) == [["landscape-primary", 270, -90]] * 2


@needs_webkit
def test_missing_screen_coordinate_keeps_the_monitor_area(url, monkeypatch):
    monkeypatch.setenv("LDS_SCREEN_AVAIL", "0,,1,1200,800")
    assert surface(url, MAC_ENV)["avail"] == [0, 0, 1440, 900]
