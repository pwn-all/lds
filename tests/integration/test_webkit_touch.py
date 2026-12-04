"""Native WebKit patch 0007: LDS_MAX_TOUCH_POINTS, LDS_POINTER and LDS_HOVER are parameters of the
LDS-patched WebKitGTK, read by the web process. The tests run on a library that has 0007 (its parameter names are
compiled in: the LDS WebKitGTK prefix, LDS_WEBKIT_PREFIX or the newest /opt/lds-webkitgtk-*, see native/webkit) and
skip on one without it."""

import json
import mmap
import sys
import urllib.parse
from pathlib import Path

import pytest

from lds.runtime import webkit

needs_webkit = pytest.mark.usefixtures("webkit_engine")  # patched WebKitGTK, else fail (stock) or skip (none)
TOUCH = ("LDS_MAX_TOUCH_POINTS", "LDS_POINTER", "LDS_HOVER")

# What a realm sees: navigator.maxTouchPoints (and whether its getter is the engine's), the touch event surface and, on
# the page, the four media features in matchMedia and in a stylesheet.
PROBE = (
    "(function () { var d = Object.getOwnPropertyDescriptor(self.Navigator ? Navigator.prototype : {}, 'maxTouchPoints');"
    " var r = {points: 'maxTouchPoints' in navigator ? navigator.maxTouchPoints : 'absent',"
    "  native: !!d && /\\[native code\\]/.test(Function.prototype.toString.call(d.get)), touchEvent: typeof TouchEvent};"
    " if (!self.document) return r;"
    " var m = function (q) { return matchMedia('(' + q + ')').matches; };"
    " r.ontouch = 'ontouchstart' in window && 'ontouchend' in document.documentElement;"
    " r.pointer = ['fine', 'coarse', 'none'].filter(function (p) { return m('pointer: ' + p); });"
    " r.anyPointer = ['fine', 'coarse'].filter(function (p) { return m('any-pointer: ' + p); });"
    " r.hover = m('hover: hover'); r.anyHover = m('any-hover: hover');"
    " r.css = getComputedStyle(document.body).marginLeft; return r; })()"
)
PAGE = (
    "<!doctype html><meta charset=utf8><style>body{margin-left:1px}"
    "@media (pointer: coarse) and (hover: none) and (any-pointer: coarse) and (any-hover: none){body{margin-left:7px}}"
    "</style><body><script>window.__w='pending';"
    "var w=new Worker(URL.createObjectURL(new Blob(['self.postMessage(' + {probe} + ')'],{type:'text/javascript'})));"
    "w.onmessage=function(e){window.__w=e.data};</script>"
)


def has_0007() -> bool:
    """The library the runner loads has 0007's parameter names (what lds.runtime.webkit's marker probe looks for). On
    Windows: the WebKit DLLs, as runner_win checks them (win/0007 reads LDS_MAX_TOUCH_POINTS in WebCore.dll)."""
    if sys.platform == "win32":
        from lds.runtime.webkit import runner_win

        return not runner_win.patch_check(Path(webkit.status()[1]).parent, TOUCH)[1]
    if sys.platform == "darwin":  # the Cocoa port: mac 0022 reads 0007's pointer and hover in WebKit.framework
        from lds.runtime.webkit import runner_mac

        frameworks = Path(webkit.status()[1]).parents[3]  # Frameworks/WebCore.framework/Versions/A/WebCore
        data = b"".join((frameworks / b).read_bytes() for b in runner_mac.BINARIES if (frameworks / b).is_file())
        return all(name.encode() + b"\0" in data for name in TOUCH)
    with open(webkit.status()[1], "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        return all(m.find(name.encode() + b"\0") >= 0 for name in TOUCH)


def surface(monkeypatch, **params: str) -> dict:
    """PROBE on the page and in a dedicated worker, with the given LDS_* parameters in the runner's environment."""
    if not has_0007():
        pytest.skip(f"the WebKitGTK this host loads ({webkit.status()[1]}) lacks native/webkit patch 0007")
    for name in TOUCH:
        monkeypatch.delenv(name, raising=False)
    for name, value in params.items():
        monkeypatch.setenv(name, value)
    url = "data:text/html," + urllib.parse.quote(PAGE.replace("{probe}", json.dumps(PROBE)))
    script = "JSON.stringify({main: " + PROBE + ", worker: window.__w})"
    r = json.loads(webkit.run({}, url, script=script, settle_ms=1500, timeout_ms=30000)["result"])
    assert isinstance(r["worker"], dict), r
    return r


# the Cocoa port has no Touch Events without a touch device's parameters (mac 0022), as Safari on macOS
STOCK = {"points": 0, "native": True, "touchEvent": "undefined" if sys.platform == "darwin" else "function",
         "ontouch": False, "pointer": ["fine"], "anyPointer": ["fine"], "hover": True, "anyHover": True,
         "css": "1px"}  # fmt: skip
WORKER = {"points": "absent", "native": False, "touchEvent": "undefined"}  # as in Safari: Window-only surface


@needs_webkit
def test_iphone_touch_points_pointer_and_hover_are_the_engines(monkeypatch):
    """An iPhone: 5 touch points, the ontouch* attributes, a coarse pointer without hover in every media feature (and
    in a stylesheet); the getter is the engine's own. A worker has no maxTouchPoints, as in Safari."""
    r = surface(monkeypatch, LDS_MAX_TOUCH_POINTS="5", LDS_POINTER="coarse", LDS_HOVER="none")
    iphone = {"points": 5, "native": True, "touchEvent": "function", "ontouch": True, "pointer": ["coarse"],
              "anyPointer": ["coarse"], "hover": False, "anyHover": False, "css": "7px"}  # fmt: skip
    assert (r["main"], r["worker"]) == (iphone, WORKER), r


@needs_webkit
def test_without_parameters_the_host_values_stay(monkeypatch):
    """Unset (Xvfb has a mouse and no touch screen): WebKitGTK's own values, as the stock library gives them."""
    r = surface(monkeypatch)
    assert (r["main"], r["worker"]) == (STOCK, WORKER), r


@needs_webkit
def test_each_parameter_applies_alone(monkeypatch):
    """The three are independent: touch points without the pointer, the pointer without hover, and 0 touch points
    (a desktop) is no touch screen."""
    r = surface(monkeypatch, LDS_MAX_TOUCH_POINTS="10")["main"]
    assert (r["points"], r["ontouch"], r["pointer"], r["hover"]) == (10, True, ["fine"], True), r
    r = surface(monkeypatch, LDS_POINTER="coarse")["main"]
    coarse = (0, False, ["coarse"], ["coarse"], True)
    assert (r["points"], r["ontouch"], r["pointer"], r["anyPointer"], r["hover"]) == coarse, r
    r = surface(monkeypatch, LDS_HOVER="none", LDS_MAX_TOUCH_POINTS="0")["main"]
    assert (r["points"], r["ontouch"], r["pointer"], r["hover"], r["anyHover"]) == (0, False, ["fine"], False, False), r


@needs_webkit
def test_malformed_or_empty_parameters_are_stock(monkeypatch):
    """A value outside the contract (touch points 0-10, coarse/fine, none/hover) leaves the stock behaviour."""
    for points, pointer, hover in (("11", "COARSE", "yes"), ("-1", "none", "Hover"), ("abc", "", ""), ("", "x", "1")):
        r = surface(monkeypatch, LDS_MAX_TOUCH_POINTS=points, LDS_POINTER=pointer, LDS_HOVER=hover)
        assert r["main"] == STOCK, (points, pointer, hover, r)
