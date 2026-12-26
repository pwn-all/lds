"""A device's screen, window, inputs and keyboard in the LDS Chromium build (patches 0041-0043),
through real profiles and no DevTools Emulation command: a desktop's available area, window position and size, screen
label, keyboard layout, popups and fullscreen; a phone's window (its screen), toolbar (lvh/svh/dvh), on-screen keyboard,
orientation lock, fullscreen, touches from the mouse (DevTools' Input domain as the live view sends it, and the X
display through xdotool) and its keyboard's events (keyCode 229, composition); a touch laptop's pointers. A Device Lab
session of an Android device captured with collector 1.3.0 (synthetic values) is checked against the plan. Needs a build
installed by native/chromium/build.sh with patches 0041-0043 (LDS_NATIVE_CHROME selects it); runs as a regular user."""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lds.runtime import control
from lds.runtime.browser import emulation, screencast
from lds.runtime.input import FIRST_PAINT_JS
from tests.conftest import NATIVE_CHROME, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
NEEDED = {"screen_avail", "screen_label", "mobile_window", "browser_controls", "virtual_keyboard", "orientation_lock",
          "fullscreen_viewport", "popup_viewport", "touch_input", "keyboard_layout", "soft_keyboard"}  # fmt: skip


def _manifest() -> dict[str, Any]:
    try:
        return json.loads(lds_build_json(NATIVE).read_text())  # type: ignore[no-any-return]
    except (OSError, ValueError):
        return {}


MANIFEST = _manifest()
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not set(MANIFEST.get("features", [])) >= NEEDED, reason=f"no LDS Chromium build with {sorted(NEEDED)}"
    ),
]

UA = {
    "android": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile "
    "Safari/537.36",
    "macos": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/{major}.0.0.0 Safari/537.36",
    "windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
    "Safari/537.36",
}
HINTS = {
    "android": {"platform": "Android", "platform_version": "17.0.0", "mobile": True, "model": "Pixel 9a"},
    "macos": {"platform": "macOS", "platform_version": "26.7.3", "architecture": "arm", "bitness": "64"},
    "windows": {"platform": "Windows", "platform_version": "19.0.0", "architecture": "x86", "bitness": "64"},
}
GERMAN = {"KeyY": "z", "KeyZ": "y", "KeyA": "a", "Semicolon": "ö"}

PAGE = b"""<!doctype html><meta name="viewport" content="width=device-width"><title>lds</title>
<input id="i" style="position:absolute;left:10px;top:10px;width:200px;height:40px">
<div style="height:3000px"></div>
<iframe id="f" src="http://localhost:PORT/frame" style="position:absolute;top:300px"></iframe>
<script>
window.log = [];
for (const t of ['keydown', 'keyup', 'beforeinput', 'input', 'compositionstart', 'compositionupdate', 'compositionend',
                 'pointerdown', 'pointermove', 'touchstart', 'touchend', 'mousemove', 'mousedown', 'click', 'wheel'])
  addEventListener(t, (e) => log.push([t, e.pointerType ?? e.key ?? e.data ?? null, e.keyCode ?? null,
    e.inputType ?? null, e.pointerType ? [e.width, e.height, e.pressure, e.screenX - e.clientX,
    e.screenY - e.clientY] : null]), true);
window.units = () => Object.fromEntries(['svh', 'lvh', 'dvh'].map((u) => {
  const d = document.createElement('div');
  d.style.cssText = `position:absolute;top:0;width:1px;height:100${u}`;
  document.body.appendChild(d);
  const h = d.getBoundingClientRect().height;
  d.remove();
  return [u, h];
}));
</script>"""
# the cross-site child frame (another process) answers a message with the screen it sees (it kept the angle
# it had when the phone turned)
FRAME = b"""<p>frame</p><script>addEventListener("message", () => parent.postMessage([screen.width, screen.height,
  screen.orientation.type, screen.orientation.angle], "*"))</script>"""
GEOMETRY = """({window: [outerWidth, outerHeight, screenX, screenY], inner: [innerWidth, innerHeight],
  screen: [screen.width, screen.height, screen.availLeft, screen.availTop, screen.availWidth, screen.availHeight],
  orientation: [screen.orientation.type, screen.orientation.angle]})"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = FRAME if self.path.startswith("/frame") else PAGE.replace(b"PORT", str(self.server.server_port).encode())
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)  # 127.0.0.1: a secure context (navigator.keyboard)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


def identity(os_name: str) -> dict[str, Any]:
    major = MANIFEST["chromium_version"].split(".")[0]
    return {"user_agent": UA[os_name].format(major=major), "client_hints": HINTS[os_name]}


PHONE = {"screen": {"width": 412, "height": 915}, "viewport": {"width": 412, "height": 839}, "mobile": True,
         "device_scale_factor": 2.625, "max_touch_points": 5}  # fmt: skip
MAC = {"screen": {"width": 1470, "height": 956}, "viewport": {"width": 1470, "height": 752}, "device_scale_factor": 2,
       "screen_avail": {"x": 0, "y": 37, "width": 1470, "height": 833},
       "window": {"x": 0, "y": 37, "width": 1470, "height": 833}, "screen_label": "Built-in Retina Display",
       "screen_internal": True, "keyboard_layout": GERMAN}  # fmt: skip


async def start(api, container, env: dict[str, Any], permissions: dict[str, str] | None = None):
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    # SwiftShader's bucket on every host: a Windows identity's masked WebGL has none for another OS's GPU
    env = {"webgl": "swiftshader", **env}
    body = {"name": "screen-window", "environment": env, "browser_build_id": builds[str(NATIVE.resolve())]["id"],
            "permissions": permissions or {}}  # fmt: skip
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    return p, container.browsers.socket_path(p["id"])


async def run(sock, expression: str, gesture: bool = False, target: str | None = None) -> Any:
    return await control.call(
        sock, "evaluate", {"expression": expression, "user_gesture": gesture, "timeout": 60, "target_id": target}
    )


async def settled(sock, expression: str, check, tries: int = 40) -> Any:
    """The value once the browser's change reached the page (visual properties arrive asynchronously)."""
    for _ in range(tries):
        seen = await run(sock, expression)
        if check(seen):
            break
        await asyncio.sleep(0.25)
    return seen


async def at_rest(sock, expression: str) -> Any:
    """The value once it stops changing: a swipe goes on scrolling after its first pixels, and would take the page
    away again from where a script then puts it."""
    last = await run(sock, expression)
    for _ in range(20):
        await asyncio.sleep(0.4)
        seen = await run(sock, expression)
        if seen == last:
            break
        last = seen
    return last


async def session_of(sock) -> tuple[str, str]:
    """(target, a flat DevTools session on it): what the live view's screencast sends its input to, once the page's
    first paint is on the screen, as the live view shows it (a tap before it lost its touches on Windows: only the
    click came, 1 in 5 fresh profiles; the agent's input waits as well, lds.runtime.input.FIRST_PAINT_JS)."""
    infos = (await control.call(sock, "cdp", {"method": "Target.getTargets"}))["targetInfos"]
    target = next(t["targetId"] for t in infos if t["type"] == "page" and t["url"].startswith("http://127.0.0.1"))
    sid = (await control.call(sock, "cdp", {"method": "Target.attachToTarget",
                                            "params": {"targetId": target, "flatten": True}}))["sessionId"]  # fmt: skip
    await run(sock, FIRST_PAINT_JS)
    return target, sid


SWIPE = screencast.Swipe()  # the live view's wheel on a phone (one per screencast)


async def live(sock, sid: str, msg: dict[str, Any]) -> None:
    """One live view message (frontend Screencast.vue) through the screencast's own mapping to CDP (a phone's)."""
    cmds = SWIPE.commands(msg) if msg["type"] == "wheel" else [screencast.input_command(msg)]
    for cmd in cmds:
        assert cmd is not None
        await asyncio.wait_for(control.call(sock, "cdp", {"method": cmd[0], "params": cmd[1], "session_id": sid}), 20)


async def tap(sock, sid: str, x: float, y: float) -> None:
    for event in ("mousePressed", "mouseReleased"):
        await live(sock, sid, {"type": "mouse", "event": event, "x": x, "y": y, "button": "left", "clickCount": 1})


async def type_keys(sock, sid: str, text: str) -> None:
    """Keys as the live view sends them: keyDown, char (printable), keyUp."""
    for ch in text:
        code = "Space" if ch == " " else f"Key{ch.upper()}"
        key = {"type": "key", "key": ch, "code": code, "keyCode": ord(ch.upper())}
        await live(sock, sid, {**key, "event": "keyDown"})
        await live(sock, sid, {**key, "event": "char", "text": ch})
        await live(sock, sid, {**key, "event": "keyUp"})


async def x_display(api, container, profile_id: str) -> dict[str, str]:
    """DISPLAY and XAUTHORITY of the profile's LDS-managed Xvfb (runtime "xvfb"; the cookie in its run directory)."""
    xvfb = (await api.get(f"/profiles/{profile_id}/runtime")).json().get("xvfb") or {}
    auth = container.browsers.tmp_dir(profile_id) / "Xauthority"
    return {"DISPLAY": xvfb["display"], "XAUTHORITY": str(auth)} if xvfb.get("display") and auth.is_file() else {}


async def test_a_phone_has_its_window_toolbar_keyboard_and_orientation_lock(api, container, port):
    p, sock = await start(api, container, {**identity("android"), **PHONE})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        page = await run(sock, GEOMETRY)
        assert page["window"] == [412, 915, 0, 0], page  # a phone's window is its screen (Pixel 9a: outer = screen)
        assert page["inner"] == [412, 839] and page["screen"] == [412, 915, 0, 0, 412, 915], page
        assert page["orientation"] == ["portrait-primary", 0], page
        for _ in range(40):
            infos = (await control.call(sock, "cdp", {"method": "Target.getTargets"}))["targetInfos"]
            frame = next((t for t in infos if t["type"] == "iframe"), None)
            if frame:
                break
            await asyncio.sleep(0.25)
        assert frame, infos
        assert (await run(sock, GEOMETRY, target=frame["targetId"]))["window"] == [412, 915, 0, 0]  # the OOPIF too
        units = await run(sock, "units()")  # Chrome on Android's toolbar (56) shown at the page's top
        assert abs(units["svh"] - 839) <= 1 and abs(units["lvh"] - units["svh"] - 56) <= 0.5, units
        assert units["dvh"] == units["svh"], units
        assert await run(sock, "navigator.keyboard.getLayoutMap().then((m) => m.size)") == 0  # Android: no layout
        lock = "screen.orientation.lock('landscape').then(() => 'locked', (e) => `${e.name}: ${e.message}`)"
        assert await run(sock, lock, gesture=True) == (
            "SecurityError: The page needs to be fullscreen in order to call screen.orientation.lock()."
        )
        assert await run(sock, "document.documentElement.requestFullscreen().then(() => 'fs')", gesture=True) == "fs"
        full = await settled(sock, GEOMETRY, lambda g: g["inner"] == [412, 915])
        assert full["inner"] == [412, 915] and full["window"] == [412, 915, 0, 0], full  # fullscreen: the screen
        assert await run(sock, lock, gesture=True) == "locked"
        turned = await settled(sock, GEOMETRY, lambda g: g["screen"][0] == 915)
        assert turned["screen"][:2] == [915, 412] and turned["window"] == [915, 412, 0, 0], turned
        assert turned["inner"] == [915, 412] and turned["orientation"] == ["landscape-primary", 90], turned
        assert await run(sock, "window.orientation") == 90
        assert await run(sock, "document.exitFullscreen().then(() => 'out')", gesture=True) == "out"
        back = await settled(sock, GEOMETRY, lambda g: g["inner"] == [412, 839])
        assert back == page, back  # leaving fullscreen released the lock
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        for key, acc in (("mobile_window", "bit_exact"), ("browser_controls", "class"), ("orientation_lock", "class"),
                         ("virtual_keyboard", "plausible")):  # fmt: skip
            assert report["params"][key] == "NATIVE (LDS patch)" and report["accuracy"][key] == acc, (key, report)
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_phones_available_area_leaves_its_status_and_navigation_bars_out(api, container, port):
    """A Samsung A37's Chrome: availTop and availHeight leave its 35 px status bar and 48 px
    navigation bar out, as Chrome on Android reports them, while the window stays the screen (patch 0041: Blink's
    phone emulation took the whole screen)."""
    env = {**identity("android"), "screen": {"width": 384, "height": 832}, "viewport": {"width": 384, "height": 692},
           "mobile": True, "device_scale_factor": 2.8125, "max_touch_points": 5,
           "screen_avail": {"x": 0, "y": 35, "width": 384, "height": 749}}  # fmt: skip
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        page = await run(sock, GEOMETRY)
        assert page["screen"] == [384, 832, 0, 35, 384, 749] and page["window"] == [384, 832, 0, 0], page
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_phone_is_touched_and_typed_on_as_a_phone(api, container, port):
    p, sock = await start(api, container, {**identity("android"), **PHONE})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        _target, sid = await session_of(sock)
        await live(sock, sid, {"type": "mouse", "event": "mouseMoved", "x": 300, "y": 200, "button": "none"})
        await tap(sock, sid, 60, 30)  # the input
        assert await settled(sock, "document.activeElement.id", lambda a: a == "i") == "i"
        log = await run(sock, "log.splice(0)")
        down = [e for e in log if e[0] == "pointerdown"]
        assert down and down[0][1] == "touch" and down[0][4][:2] == [24, 24], log  # a fingertip: radius 12
        assert abs(down[0][4][2] - 0.45) < 1e-3 and down[0][4][3:] == [0, 80], log  # force; status bar + toolbar
        assert [e[0] for e in log if e[0] in ("touchstart", "touchend", "click")] == ["touchstart", "touchend",
                                                                                     "click"], log  # fmt: skip
        assert log.index(next(e for e in log if e[0] == "touchend")) < log.index(next(e for e in log if e[0] ==
               "mousemove")), log  # fmt: skip  # no hover: the move before the press reached nothing
        vv = await settled(sock, "visualViewport.height", lambda h: h < 600)  # the on-screen keyboard appeared
        assert abs(vv - (839 - 300)) <= 1 and await run(sock, "innerHeight") == 839, vv
        await type_keys(sock, sid, "hi ")
        events = await run(sock, "log.splice(0)")
        keys = [(e[0], e[1], e[2]) for e in events if e[0] in ("keydown", "keyup")]
        assert keys == [("keydown", "Unidentified", 229), ("keyup", "Unidentified", 229)] * 3, events
        assert [(e[0], e[1]) for e in events if e[0].startswith("composition")] == [
            ("compositionstart", ""), ("compositionupdate", "h"), ("compositionupdate", "hi"),
            ("compositionend", "hi")]  # fmt: skip
        inputs = [e[3] for e in events if e[0] == "input"]
        assert inputs == ["insertCompositionText", "insertCompositionText", "insertText"], events
        assert await run(sock, "document.getElementById('i').value") == "hi "
        # rollover, as typing at speed: b goes down before a comes up, and both keyups stay the keyboard's 229
        a, b = ({"type": "key", "key": c, "code": f"Key{c.upper()}", "keyCode": ord(c.upper())} for c in "ab")
        for msg in ({**a, "event": "keyDown"}, {**a, "event": "char", "text": "a"}, {**b, "event": "keyDown"},
                    {**b, "event": "char", "text": "b"}, {**a, "event": "keyUp"}, {**b, "event": "keyUp"}):  # fmt: skip
            await live(sock, sid, msg)
        rolled = await run(sock, "log.splice(0)")
        assert [(e[0], e[1], e[2]) for e in rolled if e[0] in ("keydown", "keyup")] == [
            *[("keydown", "Unidentified", 229)] * 2, *[("keyup", "Unidentified", 229)] * 2], rolled  # fmt: skip
        assert await run(sock, "document.getElementById('i').value") == "hi ab"
        await run(sock, "document.getElementById('i').blur()")
        assert await settled(sock, "visualViewport.height", lambda h: h > 800) > 800  # the keyboard went
        top = "visualViewport.pageTop"  # the page or, zoomed into the input as on a phone, the visual viewport
        await asyncio.sleep(3)  # for about a second after the keyboard went, a swipe does not scroll yet
        before = await run(sock, top)
        await live(sock, sid, {"type": "wheel", "x": 360, "y": 640, "deltaX": 0, "deltaY": 300})  # a swipe
        scrolled = await settled(sock, top, lambda y: y > before)
        swipe = await run(sock, "log.splice(0).map((e) => e[0])")
        assert scrolled > before, (scrolled, swipe)
        assert "touchstart" in swipe and "wheel" not in swipe, swipe  # a finger's scroll, no WheelEvent

        await at_rest(sock, top)
        await run(sock, "scrollTo(0, 0)")  # the input in view
        assert await at_rest(sock, top) == 0
        x = await x_display(api, container, p["id"])
        if shutil.which("xdotool") and "DISPLAY" in x:  # the X display: the mouse is a finger there too
            xenv = {**os.environ, **x}
            await asyncio.to_thread(subprocess.run, ["xdotool", "mousemove", "540", "1600", "click", "1"],
                                    env=xenv, check=True, timeout=20)  # fmt: skip
            await asyncio.sleep(1)
            seen = await run(sock, "log.splice(0)")
            assert any(e[0] == "pointerdown" and e[1] == "touch" for e in seen), seen
            assert not any(e[0] == "pointerdown" and e[1] == "mouse" for e in seen), seen
            # no window manager on the Xvfb gives the window the keyboard: X keys go to the focused X window
            focus = ["xdotool", "search", "--onlyvisible", "--class", "chrom", "windowfocus", "--sync"]
            await asyncio.to_thread(subprocess.run, focus, env=xenv, check=True, timeout=20)
            await tap(sock, sid, 60, 30)  # the input again, now in the focused window
            assert await settled(sock, "document.activeElement.id", lambda a: a == "i") == "i"
            await asyncio.sleep(0.5)
            await run(sock, "log.splice(0); document.getElementById('i').value = ''")
            await asyncio.to_thread(subprocess.run, ["xdotool", "type", "--delay", "80", "ok"], env=xenv, check=True,
                                    timeout=20)  # fmt: skip
            typed = await settled(sock, "document.getElementById('i').value", lambda v: v == "ok")
            assert typed == "ok", await run(sock, "log")
            xkeys = [(e[0], e[2]) for e in await run(sock, "log.splice(0)") if e[0] in ("keydown", "keyup")]
            assert xkeys and all(code == 229 for _, code in xkeys), xkeys
        else:
            pytest.skip(f"xdotool or the profile's DISPLAY is missing ({sorted(x)})")
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif(
    "android_process_key" not in MANIFEST.get("features", []), reason="no build with android_process_key"
)
@pytest.mark.parametrize(
    ("os_name", "env", "want"), [("android", PHONE, 229), ("macos", MAC, 65)], ids=["android", "mac"]
)
async def test_a_process_key_is_keycode_229_on_an_android_profile_only(api, container, port, os_name, env, want):
    """Patch 0043 (android_process_key): Blink's Android branch of KeyboardEvent, a key whose native key code is
    VKEY_PROCESSKEY (DevTools' nativeVirtualKeyCode 229) has keyCode 229, outside an editable too; a desktop's keeps
    its windowsVirtualKeyCode."""
    p, sock = await start(api, container, {**identity(os_name), **env})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        _target, sid = await session_of(sock)
        await run(sock, "log.splice(0)")
        for kind in ("rawKeyDown", "keyUp"):
            key = {"type": kind, "key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 229}
            await control.call(sock, "cdp", {"method": "Input.dispatchKeyEvent", "params": key, "session_id": sid})
        log = await settled(sock, "log", lambda lg: sum(e[0] == "keyup" for e in lg) == 1)
        assert [(e[0], e[2]) for e in log if e[0] in ("keydown", "keyup")] == [("keydown", want), ("keyup", want)], log
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_desktop_has_its_available_area_window_label_layout_popups_and_fullscreen(api, container, port):
    p, sock = await start(api, container, {**identity("macos"), **MAC}, {"window-management": "granted"})
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        main, sid = await session_of(sock)  # the page itself: a popup becomes the most recent target

        async def run(sock, expression: str, gesture: bool = False) -> Any:
            return await control.call(
                sock, "evaluate", {"expression": expression, "user_gesture": gesture, "timeout": 60, "target_id": main}
            )

        async def settled(sock, expression: str, check, tries: int = 40) -> Any:
            for _ in range(tries):
                seen = await run(sock, expression)
                if check(seen):
                    break
                await asyncio.sleep(0.25)
            return seen

        page = await run(sock, GEOMETRY)
        assert page["window"] == [1470, 833, 0, 37] and page["inner"] == [1470, 752], page  # under the menu bar
        assert page["screen"] == [1470, 956, 0, 37, 1470, 833], page
        detail = "getScreenDetails().then((d) => [d.screens.length, d.currentScreen.label, d.currentScreen.isInternal])"
        assert await run(sock, detail, gesture=True) == [1, "Built-in Retina Display", True]
        assert await run(sock, "navigator.keyboard.getLayoutMap().then((m) => Object.fromEntries(m))") == GERMAN
        lock = "screen.orientation.lock('landscape').then(() => 'locked', (e) => e.name)"
        assert await run(sock, lock, gesture=True) == "NotSupportedError"  # as on macOS
        opened = "(window.pop = open('/frame', 'pop', 'popup,width=500,height=400,left=100,top=120')) ? 1 : 0"
        assert await run(sock, opened, gesture=True) == 1
        size = "pop && [pop.innerWidth, pop.innerHeight, pop.screenX, pop.screenY]"
        popup = await settled(sock, size, lambda s: s and s[0] == 500)
        assert popup[0] == 500 and abs(popup[1] - 400) <= 1 and popup[2:] == [100, 120], popup  # what the page asked
        await run(sock, "pop.close()")
        assert await run(sock, "document.documentElement.requestFullscreen().then(() => 'fs')", gesture=True) == "fs"
        full = await settled(sock, GEOMETRY, lambda g: g["inner"] == [1470, 956])
        assert full["window"] == [1470, 956, 0, 0] and full["inner"] == [1470, 956], full
        assert await run(sock, "document.exitFullscreen().then(() => 'out')", gesture=True) == "out"
        back = await settled(sock, GEOMETRY, lambda g: g["inner"] == [1470, 752])
        assert back["window"] == [1470, 833, 0, 37], back
        await tap(sock, sid, 60, 30)
        down = next(e for e in await run(sock, "log") if e[0] == "pointerdown")
        assert down[1] == "mouse", down  # a desktop's mouse stays a mouse
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        for key in ("screen_avail", "screen_label", "keyboard_layout"):
            assert report["params"][key] == "NATIVE (LDS patch)", (key, report["params"])
        assert report["accuracy"]["screen_avail"] == "bit_exact" and report["params"]["window"] == "NATIVE"
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


@pytest.mark.skipif("window_pixels" not in MANIFEST.get("features", []), reason="a build without window_pixels (0041)")
@pytest.mark.parametrize(
    "window", [{"x": 0, "y": 0, "width": 866, "height": 1386}, {"x": 10, "y": 7, "width": 801, "height": 1301}]
)
async def test_a_desktop_window_at_a_fractional_scale_is_its_size(api, container, port, window):
    """An Android tablet's Chrome in desktop mode (Lenovo Yoga Tab Plus: 866x1386 at 2.125): the window's pixels are
    those inside its DIP bounds (patch 0041), so outerWidth/outerHeight and screenX/screenY are the device's; stock
    Chromium rounded the DIPs out twice (867x1387)."""
    env = {"screen": {"width": 866, "height": 1386}, "viewport": {"width": 866, "height": 1250},
           "device_scale_factor": 2.125, "window": window}  # fmt: skip
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        page = await run(sock, GEOMETRY)
        assert page["window"] == [window["width"], window["height"], window["x"], window["y"]], page
        assert page["inner"] == [866, 1250] and await run(sock, "devicePixelRatio") == 2.125, page
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_a_touch_laptop_has_a_fine_pointer_and_a_touch_screen(api, container, port):
    env = {**identity("windows"), "screen": {"width": 1920, "height": 1080}, "viewport": {"width": 1920, "height": 945},
           "touch": True, "max_touch_points": 10}  # fmt: skip
    assert emulation.pointer_settings(browser_env_of(env)) == (
        "primaryPointerType=4,availablePointerTypes=6,primaryHoverType=2,availableHoverTypes=3"
    )
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{port}/"}))["ok"]
        mq = """['(pointer: fine)', '(any-pointer: coarse)', '(any-pointer: fine)', '(hover: hover)',
                 '(any-hover: hover)', '(any-hover: none)'].map((q) => matchMedia(q).matches)"""
        assert await run(sock, mq) == [True, True, True, True, True, True]
        assert await run(sock, "[navigator.maxTouchPoints, 'ontouchstart' in window]") == [10, True]
        # no captured area: Windows 11's (platform_version 19) above its 48 px taskbar, not the whole Xvfb screen
        avail = "[screen.availLeft, screen.availTop, screen.availWidth, screen.availHeight]"
        assert await run(sock, avail) == [0, 0, 1920, 1032]
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        assert (report["params"]["screen_avail"], report["accuracy"]["screen_avail"]) == ("NATIVE (LDS patch)",
                                                                                          "plausible")  # fmt: skip
        # The inferred Windows frame fills the available area around the captured viewport.
        page = await run(sock, GEOMETRY)
        assert page["window"][:2] == [1920, 1032] and page["inner"] == [1920, 945], page
        assert (report["params"]["window"], report["accuracy"]["window"]) == ("NATIVE", "plausible")
        assert report["params"]["screen_label"].startswith("NONE (") and "screen_label" not in report["accuracy"]
        # without a captured layout, Windows' layout of the profile's language, never this host's
        assert report["params"]["keyboard_layout"] == "NATIVE (LDS patch)", report["params"]
        # Chrome's Windows palette (emulation.WINDOWS_SYSTEM_COLORS), never this host's
        assert (report["params"]["system_colors"], report["accuracy"]["system_colors"]) == ("NATIVE (LDS patch)", "class")
        assert await run(sock, "(d => (d.style.color = 'LinkText', document.body.append(d), getComputedStyle(d).color))"
                               "(document.createElement('div'))") == "rgb(0, 102, 204)"  # fmt: skip
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


def browser_env_of(env: dict[str, Any]):
    from lds.schemas.environment import BrowserEnvironmentConfig

    return BrowserEnvironmentConfig.model_validate(env)


async def test_a_device_lab_session_of_an_android_device_applies_and_checks_its_screen_and_inputs(api, container):
    """Collector 1.3.0 values of an Android device (synthetic: no real capture has them yet) against the session: the
    session's capture page is pressed once (diagnostics/browser.py), which the phone's browser makes a touch."""
    from lds.diagnostics.browser import CAPTURE_PAGE
    from tests.integration.test_devicelab_sessions import lab_profile, need_patched_build, rows, session
    from tests.integration.test_devicelab_sessions import stop as stop_session

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    await need_patched_build(container)
    doc = json.loads((FIXTURES / "android_chrome.json").read_text())
    lab = await lab_profile(api, doc, enabled_adapters={"webgl": False, "audio": False, "fonts": False})
    s = await session(api, container, lab["id"])
    got = rows(s)
    for parameter, acc in (("display.outer", "bit_exact"), ("display.viewport_units", "class"),
                           ("browser.tap", "class"), ("browser.keyboard_layout", "bit_exact"),
                           ("browser.any_pointer", "bit_exact"), ("browser.any_hover", "bit_exact"),
                           ("display.avail", "bit_exact"), ("display.orientation", "bit_exact")):  # fmt: skip
        row = got[parameter]
        assert row["result"] == "APPLIED" and row["accuracy"] == acc, row
    assert got["browser.tap"]["observed"]["pointer_type"] == "touch", got["browser.tap"]
    assert got["display.virtual_keyboard"]["result"] == got["browser.soft_keyboard"]["result"] == "INFO"
    await stop_session(api, s)


def test_the_live_views_wheel_is_a_still_ending_swipe_on_a_phone():
    wheel = {"type": "wheel", "x": 100, "y": 400, "deltaX": 0, "deltaY": 120}
    assert screencast.input_command(wheel)[1]["type"] == "mouseWheel"  # a desktop's wheel
    swipe = screencast.Swipe()
    assert swipe.commands({**wheel, "deltaY": 20}, now=1000.0) == []  # below the touch slop: it adds up
    cmds = swipe.commands(wheel, now=1000.0)
    kinds = [c[1]["type"] for c in cmds]
    assert kinds == ["mousePressed", "mouseMoved", "mouseMoved", "mouseMoved", "mouseReleased"]
    assert (cmds[0][1]["y"], cmds[-1][1]["y"]) == (400, 260)  # 140 against the wheel: the content moves up
    assert cmds[-2][1]["y"] == cmds[-1][1]["y"] and cmds[-1][1]["timestamp"] - cmds[-2][1]["timestamp"] > 0  # still
    later = swipe.commands(wheel, now=1000.0)  # the next swipe starts after this one ended
    assert later[0][1]["timestamp"] > cmds[-1][1]["timestamp"]


def test_layouts_and_labels_reach_the_switches():
    env = browser_env_of({**identity("macos"), **MAC})
    flags = emulation.native_flags(env, frozenset(MANIFEST.get("features", [])))
    layout = next(f for f in flags if f.startswith("--lds-keyboard-layout="))
    assert json.loads(base64.b64decode(layout.partition("=")[2])) == GERMAN
    assert "--lds-screen-avail=0,37,1470,833" in flags and "--lds-screen-internal" in flags
