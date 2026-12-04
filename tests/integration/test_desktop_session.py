"""A session's browser as a physical window on this user's own desktop session while LDS runs outside it (over SSH, as
a service: lds.platform.desktop), with the live view and the agent's input as before. Windows and macOS: opt-in
(LDS_TEST_DESKTOP=1), as the windows open on the desktop of whoever is logged in as this user (and are closed again).
Linux: a throwaway Xvfb poses as the desktop session, no person's desktop."""

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys

import psutil
import pytest
import websockets

from lds.platform import desktop
from lds.runtime.browser import manager as manager_mod
from tests.conftest import chromium_or_skip, webkit_or_fail
from tests.integration.test_agent_tools_browser import needs, page_log, stand, tools  # noqa: F401
from tests.integration.test_live_share import frames_for, until

WINDOW = {"x": 40, "y": 30, "width": 1100, "height": 760}
OPT_IN = pytest.mark.skipif(os.environ.get("LDS_TEST_DESKTOP") != "1" or sys.platform not in ("win32", "darwin"),
                            reason="opens windows on this user's desktop session: LDS_TEST_DESKTOP=1 (Windows, macOS)")  # fmt: skip
# the top-level windows of a process tree as the desktop session sees them, in physical pixels (Windows)
WINDOWS_OF = r"""
import ctypes, json, sys
from ctypes import wintypes
import psutil
u32 = ctypes.WinDLL("user32")
u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: physical pixels
root = psutil.Process(int(sys.argv[1]))
pids = {root.pid, *(c.pid for c in root.children(recursive=True))}
found = []
@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def each(hwnd, _):
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value in pids and u32.IsWindowVisible(hwnd):
        r = wintypes.RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(r))
        found.append({"pid": pid.value, "name": psutil.Process(pid.value).name(), "x": r.left, "y": r.top,
                      "width": r.right - r.left, "height": r.bottom - r.top, "scale": u32.GetDpiForWindow(hwnd) / 96})
    return True
u32.EnumWindows(each, 0)
print(json.dumps(found), flush=True)
"""

# a process tree's browser windows minimized (7: SW_SHOWMINNOACTIVE) or restored (4: SW_SHOWNOACTIVATE) in the desktop
# session, as a person's minimize button does to the window but without activating another one: whoever's window was in
# front stays there; prints whether each is minimized afterwards
SHOW = r"""
import ctypes, json, sys
from ctypes import wintypes
import psutil
u32 = ctypes.WinDLL("user32")
root = psutil.Process(int(sys.argv[1]))
pids = {root.pid, *(c.pid for c in root.children(recursive=True))}
found = []
@ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
def each(hwnd, _):
    pid, name = wintypes.DWORD(), ctypes.create_unicode_buffer(64)
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    u32.GetClassNameW(hwnd, name, 64)
    if pid.value in pids and u32.IsWindowVisible(hwnd) and name.value == "Chrome_WidgetWin_1" and \
            u32.GetWindowTextLengthW(hwnd):
        found.append(hwnd)
    return True
u32.EnumWindows(each, 0)
for hwnd in found:
    u32.ShowWindow(hwnd, int(sys.argv[2]))
print(json.dumps([bool(u32.IsIconic(h)) for h in found]), flush=True)
"""
MINIMIZE, RESTORE = 7, 4

# a WebGL canvas on the page (made once): its pixel and whether its context was lost since
WEBGL = """(() => { let c = document.getElementById('lds-gl'); if (!c) { c = document.createElement('canvas');
c.id = 'lds-gl'; c.width = c.height = 64; document.body.append(c); } const g = c.getContext('webgl',
{preserveDrawingBuffer: true}); if (!g) return 'no webgl'; g.clearColor(1, 0, 0, 1); g.clear(g.COLOR_BUFFER_BIT);
const p = new Uint8Array(4); g.readPixels(0, 0, 1, 1, g.RGBA, g.UNSIGNED_BYTE, p); return p.join() + ' lost=' +
g.isContextLost(); })()"""


@pytest.fixture
def on_desktop(settings):
    """This user's desktop session, with this process outside it; the container runs its sessions there."""
    if manager_mod.display_available():
        pytest.skip("this process runs on the desktop itself: nothing to relay")
    if (desk := desktop.find()) is None:
        pytest.skip("no desktop session of this user (log in graphically first)")
    settings.desktop_session = True
    return desk


async def windows_of(desk, pid: int) -> list[dict]:
    """The visible top-level windows of `pid`'s process tree, asked in the desktop session itself (EnumWindows lists
    the caller's desktop only)."""
    if sys.platform != "win32":
        return []  # shortcut: macOS lists no windows here (CGWindowList); the project's check is visual
    proc = await desktop.open_pipes(desk.session, [sys.executable, "-c", WINDOWS_OF, str(pid)], dict(os.environ))
    try:
        return json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))
    finally:
        await proc.wait()


def session_of(pid: int) -> str | None:
    if sys.platform != "win32":
        return None
    from lds.platform import windows

    return next((str(s) for s, p, _name, _mine in windows.sessions()[1] if p == pid), None)


async def frame_and_click(api, container, live_server, pid, stand):  # noqa: F811
    """The live view's frames arrive and the agent's click reaches the page."""
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    async with websockets.connect(f"ws://{live_server}/api/v1/profiles/{pid}/screencast?token={token}",
                                  max_size=None) as live:  # fmt: skip
        await until(live, "started")
        frame = await until(live, "frame")
        assert frame["data"] and frame["metadata"]["deviceWidth"] > 0
    tool = tools(api, pid)
    assert (await tool("navigate", url=stand))["status"] == "loaded"
    assert (await tool("click", target={"css": "#buy"}))["node"] == "button#buy"
    assert [e for e in await page_log(container, pid) if e["type"] == "click" and e["target"] == "buy"]


@OPT_IN
@pytest.mark.desktop
@pytest.mark.chromium
async def test_a_chromium_session_is_a_window_on_the_desktop(api, container, live_server, stand, on_desktop):  # noqa: F811
    chromium_or_skip()
    body = {"name": "desktop", "automation": {"cdp_enabled": True}, "environment": {"window": WINDOW}}
    p = (await api.post("/profiles", json=body)).json()
    assert not {"headless_fallback", "no_display"} & {i["code"] for i in p["validation"]["issues"]}
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["status"] == "RUNNING", r.text
    status = (await api.get(f"/profiles/{p['id']}/runtime")).json()
    browser, host = status["browser_pid"], status["host_pid"]
    try:
        assert status["display_mode"] == "desktop" and not status["headless"]
        if sys.platform == "win32":  # the browser and its runtime host in the desktop's session, not this one
            assert session_of(browser) == session_of(host) == on_desktop.session != session_of(os.getpid())
            shown = [w for w in await windows_of(on_desktop, browser) if w["width"] > 200]
            print("windows", shown)
            assert len(shown) == 1, shown
            w, scale = shown[0], shown[0]["scale"]
            assert abs(w["width"] - WINDOW["width"] * scale) <= 2 and abs(w["height"] - WINDOW["height"] * scale) <= 2
        await frame_and_click(api, container, live_server, p["id"], stand)
    finally:
        assert (await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})).json()["status"] == "STOPPED"
    await asyncio.sleep(1)
    assert not psutil.pid_exists(browser) and not psutil.pid_exists(host)


# 10 full-screen passes of a shader at 1024x1024 (the investigation's fill bench): about 15 ms on the
# Windows server's Intel UHD 770, 120 ms on SwiftShader
FILL = """(() => { const c = document.createElement('canvas'); c.width = c.height = 1024; document.body.append(c);
const gl = c.getContext('webgl', {antialias: false}); if (!gl) return {error: 'no webgl'};
const e = gl.getExtension('WEBGL_debug_renderer_info'); const sh = (t, s) => { const o = gl.createShader(t);
gl.shaderSource(o, s); gl.compileShader(o); return o; }; const p = gl.createProgram();
gl.attachShader(p, sh(gl.VERTEX_SHADER, 'attribute vec2 a; void main(){gl_Position=vec4(a,0.,1.);}'));
gl.attachShader(p, sh(gl.FRAGMENT_SHADER, 'precision highp float; void main(){ vec2 q = gl_FragCoord.xy / 1024.;'
+ ' float v = 0.; for (int i = 0; i < 32; i++) { v += sin(q.x * float(i) + v) * cos(q.y + v); }'
+ ' gl_FragColor = vec4(fract(v), q, 1.); }')); gl.linkProgram(p); gl.useProgram(p);
gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
const px = new Uint8Array(4), sync = () => gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
gl.drawArrays(gl.TRIANGLES, 0, 3); sync(); const t = performance.now();
for (let i = 0; i < 10; i++) gl.drawArrays(gl.TRIANGLES, 0, 3); sync();
return {renderer: e && gl.getParameter(e.UNMASKED_RENDERER_WEBGL), fill_ms: performance.now() - t}; })()"""


@OPT_IN
@pytest.mark.desktop
@pytest.mark.chromium
async def test_a_desktop_session_renders_webgl_on_its_gpu(api, container, on_desktop):
    """Two modes: the desktop session's own probe (through its relay) finds its GPU, so WebGL auto
    renders there, at the GPU's speed, under the masked bucket of this platform; the runtime names what renders."""
    chromium_or_skip()
    from lds.runtime.browser import gpu
    from lds.runtime.control import call

    container.settings.gpu_probe = True  # this context's probe, as a server's first launch there runs it
    body = {"name": "gpu", "environment": {"window": WINDOW, "webgl_identity": {"mode": "masked"}}}
    p = (await api.post("/profiles", json=body)).json()
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["status"] == "RUNNING", r.text
    try:
        status = (await api.get(f"/profiles/{p['id']}/runtime")).json()
        ctx = container.browsers.launch_context()[0]
        build = await container.browsers.resolve_build(await container.profiles.get(p["id"]))
        seen = container.browsers.gpu.get(build.id, ctx)
        print("context", ctx, seen.get("gpu.unmasked_renderer"), status.get("webgl_rendering"))
        if ctx.endswith(":rdp") and not seen["gpu.hardware"]:
            pytest.skip(f"an RDP session without the RDS hardware-adapter policy: {gpu.RDS_POLICY}")
        assert status["display_mode"] == "desktop" and seen["gpu.hardware"] is True, seen
        assert status["webgl_rendering"] == seen["gpu.unmasked_renderer"] and not gpu.is_software(seen["gpu.unmasked_renderer"])
        got = await call(container.browsers.socket_path(p["id"]), "evaluate", {"expression": FILL})
        print("fill", got)
        bucket, _ = gpu.bucket_for("gpu", seen, gpu.host_os())
        assert got["renderer"] == bucket["strings"][1] and got["fill_ms"] < 30, got  # SwiftShader: about 120
    finally:
        assert (await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})).json()["status"] == "STOPPED"


async def show(desk, pid: int, command: int) -> list[bool]:
    """SHOW in the desktop session: `pid`'s browser windows minimized or restored; whether each is minimized now."""
    proc = await desktop.open_pipes(desk.session, [sys.executable, "-c", SHOW, str(pid), str(command)],
                                    dict(os.environ))  # fmt: skip
    try:
        return json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))
    finally:
        await proc.wait()


@OPT_IN
@pytest.mark.desktop
@pytest.mark.chromium
async def test_a_minimized_chromium_window_keeps_the_live_view(api, container, live_server, stand, on_desktop):  # noqa: F811
    """A person minimizes the window while an agent works through the live view: the page sees what Chrome shows a
    minimized window's page (hidden), yet its frames keep coming to the live view (patch 0082, feature
    screencast_hidden; without it 1 frame in 4 s) and the agent's click lands; restored, it is visible again."""
    from lds.runtime import control

    chromium_or_skip()
    needs("screencast_hidden")
    if sys.platform != "win32":  # shortcut: Win32's ShowWindow only; macOS' miniaturize once its GUI login is there
        pytest.skip("minimizes with Win32's ShowWindow")
    body = {"name": "minimized", "automation": {"cdp_enabled": True}, "environment": {"window": WINDOW}}
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    status = (await api.get(f"/profiles/{p['id']}/runtime")).json()
    sock, browser = container.browsers.socket_path(p["id"]), status["browser_pid"]
    tool = tools(api, p["id"])

    async def page(js: str):
        return json.loads(await control.call(sock, "evaluate", {"expression": f"JSON.stringify({js})"}))

    token = (container.settings.data_dir / "cli-token").read_text().strip()
    try:
        assert (await tool("navigate", url=stand))["status"] == "loaded"
        # the page changes once a second (a hidden page's timers run at most that often), so a painting page has frames
        await page("(setInterval(() => intro.textContent = Date.now(), 250), 1)")
        async with websockets.connect(f"ws://{live_server}/api/v1/profiles/{p['id']}/screencast?token={token}",
                                      max_size=None) as live:  # fmt: skip
            await until(live, "frame")
            assert await show(on_desktop, browser, MINIMIZE) == [True]
            await asyncio.sleep(1)
            seen = await page("[document.visibilityState, document.hasFocus(), innerWidth, innerHeight]")
            frames = await frames_for(live, 4)
            print("minimized", seen, "frames", frames)
            assert seen[0] == "hidden" and seen[2] > 0, seen  # as Chrome's own minimized window
            assert frames >= 2
            assert (await tool("click", target={"css": "#buy"}))["node"] == "button#buy"
            assert [e for e in await page_log(container, p["id"]) if e["type"] == "click" and e["target"] == "buy"]
            assert await show(on_desktop, browser, RESTORE) == [False]
            await asyncio.sleep(1)
            assert await page("document.visibilityState") == "visible"
            assert await frames_for(live, 2) >= 1
    finally:
        with contextlib.suppress(Exception):
            await show(on_desktop, browser, RESTORE)
        assert (await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})).json()["status"] == "STOPPED"


@OPT_IN
@pytest.mark.desktop
async def test_a_webkit_session_is_a_window_on_the_desktop(api, container, live_server, on_desktop):
    from lds.diagnostics.browser import CAPTURE_PAGE
    from tests.integration.test_devicelab_sessions import lab_profile, live_view, safari_doc, session

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    webkit_or_fail()
    prof = await lab_profile(api, safari_doc())
    s = await session(api, container, prof["id"])
    lab = container.extras["device_lab"]
    live = lab.sessions.live(s["id"])
    runner = live.proc.pid
    try:
        assert s["runtime_version"]["display"] == "desktop" and live.display_mode == "desktop"
        if sys.platform == "win32":
            assert session_of(runner) == on_desktop.session != session_of(os.getpid())
            shown = [w for w in await windows_of(on_desktop, runner) if w["name"].lower() == "minibrowser.exe"]
            print("windows", shown)
            assert shown and shown[0]["width"] > 200, shown
        script = {"script": "JSON.stringify([document.hasFocus(), document.visibilityState, innerWidth > 0])"}
        e = await api.post(f"/device-lab/sessions/{s['id']}/evaluate", json=script)
        assert e.status_code == 200 and json.loads(e.json()["result"]) == [True, "visible", True], e.text
        # the window's compositor draws to its swap chain (win/0022 offscreen only without a desktop): a WebGL canvas on
        # the page keeps its context through the composites, and reads back what it drew
        gl = {"script": WEBGL}
        await api.post(f"/device-lab/sessions/{s['id']}/evaluate", json=gl)
        await asyncio.sleep(2)
        e = await api.post(f"/device-lab/sessions/{s['id']}/evaluate", json=gl)
        assert e.status_code == 200 and e.json()["result"] == "255,0,0,255 lost=false", e.text
        shot = await api.get(f"/device-lab/sessions/{s['id']}/screenshot")
        assert shot.status_code == 200 and shot.content[:4] == b"\x89PNG"
        click = {"type": "mouse", "event": "mousePressed", "x": 5, "y": 5, "button": "left"}
        assert (await api.post(f"/device-lab/sessions/{s['id']}/input", json=click)).status_code == 204
        await live_view(container, live_server, s["id"])
    finally:
        assert (await api.post(f"/device-lab/sessions/{s['id']}/stop")).json()["status"] == "stopped"
    await asyncio.sleep(1)
    assert not psutil.pid_exists(runner)


@pytest.mark.chromium
@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("Xvfb"), reason="Linux with Xvfb")
async def test_on_linux_a_desktop_sessions_display_gets_the_window(api, container, live_server, stand, monkeypatch):  # noqa: F811
    """A throwaway Xvfb poses as this user's X11 login (its DISPLAY and cookie as the session would give them): the
    browser is headed on that display, no LDS Xvfb of its own, and its window is the profile's size there."""
    chromium_or_skip()
    xvfb = subprocess.Popen(["Xvfb", "-displayfd", "1", "-screen", "0", "1600x1000x24", "-nolisten", "tcp"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        display = f":{xvfb.stdout.readline().decode().strip()}"
        container.settings.desktop_session = True
        monkeypatch.setattr(manager_mod, "display_available", lambda: False)
        monkeypatch.setattr(desktop, "find", lambda: desktop.Desktop("c9", {"DISPLAY": display}))
        body = {"name": "desktop", "automation": {"cdp_enabled": True}, "environment": {"window": WINDOW}}
        p = (await api.post("/profiles", json=body)).json()
        r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
        assert r.json()["status"] == "RUNNING", r.text
        status = (await api.get(f"/profiles/{p['id']}/runtime")).json()
        try:
            assert status["display_mode"] == "desktop" and not status["xvfb"] and not status["headless"]
            env = psutil.Process(status["browser_pid"]).environ()
            assert env["DISPLAY"] == display
            tree = subprocess.run(["xwininfo", "-root", "-tree", "-display", display], capture_output=True,
                                  text=True).stdout if shutil.which("xwininfo") else ""  # fmt: skip
            if tree:
                size = f"{WINDOW['width']}x{WINDOW['height']}+"
                assert size in tree, tree[-2000:]
            await frame_and_click(api, container, live_server, p["id"], stand)
        finally:
            assert (await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})).json()["status"] == "STOPPED"
    finally:
        xvfb.kill()
        xvfb.wait()


@pytest.mark.chromium
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' window stations")
async def test_without_a_desktop_windows_runs_headed_on_a_window_station_of_its_own(api, container, live_server, stand):  # noqa: F811
    """No desktop session at all (desktop.find stays None here): headed on a private window station and desktop
    (fewer headless traits than --headless), invisible to everyone, with the live view and the agent as before, when
    the profile's window fits the station's screen (this session's display); a larger one runs headless, as Windows
    would clamp its window (1920x1040 came out 1044x788)."""
    from lds.platform import windows
    from lds.runtime import control

    chromium_or_skip()
    if manager_mod.display_available():
        pytest.skip("this process runs on the desktop itself")
    container.settings.desktop_session = True
    w, h = windows.private_desktop_screen()
    fits = {"screen": {"width": w, "height": h}, "window": {"x": 0, "y": 0, "width": w - 24, "height": h - 28},
            "device_scale_factor": 1}  # fmt: skip
    big = {**fits, "window": {"x": 0, "y": 0, "width": w + 200, "height": h}}
    for environment, expected in ((fits, "private"), (big, "headless")):
        body = {"name": "station", "automation": {"cdp_enabled": True}, "environment": environment}
        p = (await api.post("/profiles", json=body)).json()
        issues = {i["code"] for i in p["validation"]["issues"]}
        assert ("headless_fallback" in issues) == (expected == "headless"), issues
        r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
        assert r.json()["status"] == "RUNNING", r.text
        try:
            status = (await api.get(f"/profiles/{p['id']}/runtime")).json()
            assert status["display_mode"] == expected and status["headless"] == (expected == "headless")
            if expected == "private":
                await frame_and_click(api, container, live_server, p["id"], stand)
                js = "JSON.stringify([navigator.userAgent, outerWidth, outerHeight])"
                got = await control.call(container.browsers.socket_path(p["id"]), "evaluate", {"expression": js})
                ua, *size = json.loads(got)
                assert "Headless" not in ua and size == [w - 24, h - 28], got  # the profile's window
        finally:
            assert (await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})).json()["status"] == "STOPPED"
