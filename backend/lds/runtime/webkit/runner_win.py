# mypy: ignore-errors
"""WebKit runner for the Windows port (the LDS WebKit for Windows, native/webkit/win): runner.py's request and answers
on WebKit's own WebDriver and MiniBrowser. Standard library only, so it runs under any Python 3 (LDS's).

Request: runner.py's, plus "bin": the directory of WebDriver.exe, MiniBrowser.exe and the WebKit DLLs (the LDS
WebKit for Windows); the caller's environment carries the LDS patches' parameters (LDS_*), as for runner.py, and
WebDriver passes it on to MiniBrowser and WebKit's processes. Answers: runner.py's one JSON line ({"ok": true,
"result": ...}, {"ok": true, "png_base64": ...}, {"ok": false, "error": ...}; {"ok": false, "lib": ...,
"missing": [...]} for a library without the request's "markers").

Applied on Windows: the LDS patches' parameters (environment), user_agent, languages (navigator.language,
Accept-Language, Intl's default locale), the timezone (Date and Intl; ICU on Windows reads the system's zone, not TZ),
"switches" (WebKit feature switches by key), "settings" (the generic font families and sizes), "proxy" with "bypass",
"permissions" (navigator.permissions.query's answers and the requests' outcome: granted, denied, or a prompt nobody
answers), env.geolocation (the position a granted request gets), "trust" (per host, exactly the leaf certificate
allowed, by the engine's LDS_TLS_ALLOW, win/0018; no other certificate that fails verification is taken; "trust_proxy"
as runner.py's) and "message_handlers" (window.webkit.messageHandlers, posts ignored), through MiniBrowser's
LDS_MINIBROWSER_* variables
(native/webkit/win patch 0006), the device's pixel ratio (LDS_MINIBROWSER_SCALE) and window: the view at the inner
size, the outer one reported (outerWidth/outerHeight) with the browser's bars above the view, as runner.py lays it out.
"serve" is runner.py's live session on WebDriver: its input messages become WebDriver actions (mouse, wheel, keys, text;
a touch is a touch pointer: touch events, and win/0013's tap and drag). "mock_capture" is the MockCaptureDevicesEnabled
switch (the device's cameras and microphones, 0039 and 0056). "cpu_rate" (lds.platform.cpu_quota): the job's
processes run 1/rate of every 10 ms (cap_cpu), Windows's form of runner.py's cgroup. Not here: "cgroup" (Linux's
cgroup): a request with it is refused, never run without it.
`runner_win.py --probe MARKER...` prints runner.py's probe ({"lib": ..., "missing": [...]}) for LDS_WEBKIT_BIN."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# request keys this runner cannot apply yet: refused rather than run without them (see the docstring)
UNSUPPORTED = ("cgroup",)
LIBRARIES = ("WebKit2.dll", "WebCore.dll", "JavaScriptCore.dll", "libGLESv2.dll")  # libGLESv2: ANGLE (0018, 0019)


def answer(out: dict) -> None:
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def patch_check(bin_dir: Path, markers) -> tuple[str, list[str]]:
    """The LDS patches' parameter names in the WebKit DLLs (runner.py's check: a stock WebKit is refused)."""
    data = b"".join((bin_dir / name).read_bytes() for name in LIBRARIES if (bin_dir / name).is_file())
    missing = [m for m in markers if m.encode() not in data and m.encode("utf-16-le") not in data]
    return str(bin_dir / LIBRARIES[0]), missing


def to_string(value) -> str:
    """A WebDriver result as JSC's toString gives the value (runner.py's evaluate_javascript_finish().to_string())."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def minibrowser_env(req: dict) -> dict[str, str]:
    """The LDS_MINIBROWSER_* variables of patch win/0006 for this request."""
    env = req.get("env") or {}
    out = {}
    if env.get("user_agent"):
        out["LDS_MINIBROWSER_USER_AGENT"] = str(env["user_agent"])
    languages = [str(x) for x in env.get("languages") or [] if x]
    if languages:
        out["LDS_MINIBROWSER_LANGUAGES"] = ",".join(languages)
    switches = dict(req.get("switches") or {})
    if req.get("mock_capture"):  # runner.py's enable-mock-capture-devices (0039, 0056 name and play them)
        switches["MockCaptureDevicesEnabled"] = True
    if switches:
        # GTK's identifier is the preference key less a trailing "Enabled"; the C API takes the key, and an unknown key
        # is a no-op, so both forms go
        keys = ((k, v) for i, v in switches.items() for k in ((i,) if i.endswith("Enabled") else (i, i + "Enabled")))
        out["LDS_MINIBROWSER_SWITCHES"] = ",".join(f"{k}={1 if v else 0}" for k, v in keys)
    dsf = env.get("device_scale_factor")
    if dsf:
        out["LDS_MINIBROWSER_SCALE"] = str(float(dsf))
    if env.get("timezone"):
        out["LDS_MINIBROWSER_TIMEZONE"] = str(env["timezone"])
    fonts = req.get("settings") or {}
    if fonts:
        out["LDS_MINIBROWSER_FONTS"] = ";".join(f"{k}={v}" for k, v in fonts.items())
    if req.get("proxy"):
        # curl (this port's network stack) resolves names itself on socks5:// and socks4://; libsoup's SOCKS hands them
        # to the proxy, as curl's socks5h:// and socks4a:// do: names never resolve on this host
        scheme, sep, rest = str(req["proxy"]).partition("://")
        out["LDS_MINIBROWSER_PROXY"] = {"socks5": "socks5h", "socks4": "socks4a"}.get(scheme, scheme) + sep + rest
        out["LDS_MINIBROWSER_PROXY_BYPASS"] = ",".join(str(b) for b in req.get("bypass") or [])
    permissions = req.get("permissions") or {}
    if permissions:
        out["LDS_MINIBROWSER_PERMISSIONS"] = ",".join(f"{k}={v}" for k, v in permissions.items())
    position = env.get("geolocation") or {}
    if position.get("latitude") is not None and position.get("longitude") is not None:
        fix = (position["latitude"], position["longitude"], position.get("accuracy") or 50)
        out["LDS_MINIBROWSER_GEOLOCATION"] = ",".join(str(float(x)) for x in fix)
    handlers = [str(n) for n in req.get("message_handlers") or []]
    if handlers:
        out["LDS_MINIBROWSER_MESSAGE_HANDLERS"] = ",".join(handlers)
    if req.get("trust_proxy") and req.get("proxy"):  # runner.py's: the proxy verifies every origin itself
        out["LDS_MINIBROWSER_TRUST_PROXY"] = "1"
    inner, outer = window_sizes(req)
    out["LDS_MINIBROWSER_VIEWPORT"] = f"{inner['width']},{inner['height']}"
    out["LDS_MINIBROWSER_OUTER"] = f"{outer['width']},{outer['height']}"
    return out


def window_sizes(req: dict) -> tuple[dict, dict]:
    """runner.py's window: the view at the inner size, the outer window (the bars above the view) at least as big."""
    env = req.get("env") or {}
    size = env.get("screen") or env.get("viewport") or {}
    whole = {"width": int(size.get("width", 1024)), "height": int(size.get("height", 768))}
    window = req.get("window") or {}
    inner = window.get("inner") or whole
    outer = window.get("outer") or inner
    iw, ih = int(inner["width"]), int(inner["height"])
    return {"width": iw, "height": ih}, {"width": max(int(outer["width"]), iw), "height": max(int(outer["height"]), ih)}


# the live view's KeyboardEvent.key names -> WebDriver's key codes (one character: itself)
KEYS = {"Enter": "\ue007", "Backspace": "\ue003", "Tab": "\ue004", "Escape": "\ue00c", "Delete": "\ue017",
        "ArrowLeft": "\ue012", "ArrowUp": "\ue013", "ArrowRight": "\ue014", "ArrowDown": "\ue015", "Home": "\ue011",
        "End": "\ue010", "PageUp": "\ue00e", "PageDown": "\ue00f", "Shift": "\ue008", "Control": "\ue009",
        "Alt": "\ue00a", "Meta": "\ue03d", "Insert": "\ue016"}  # fmt: skip
MODIFIERS = ((1, "\ue00a"), (2, "\ue009"), (4, "\ue03d"), (8, "\ue008"))  # the live view's bits: alt, ctrl, meta, shift
BUTTONS = {"left": 0, "middle": 1, "right": 2}


def input_actions(msg: dict) -> list[dict] | None:
    """WebDriver's Perform Actions sources for one live-view input message (runner.py's: mouse, wheel, touch, key,
    text), held modifiers around it; None for anything else. A touch finger is a "touch" pointer of its own id, so the
    page gets touch events (win/0013); the mouse keeps its state between messages, as WebDriver's input state does."""
    kind, event = msg.get("type"), msg.get("event")
    x, y = round(float(msg.get("x") or 0)), round(float(msg.get("y") or 0))
    move = {"type": "pointerMove", "x": x, "y": y, "origin": "viewport", "duration": 0}
    if kind == "mouse" and event in ("mouseMoved", "mousePressed", "mouseReleased"):
        button = BUTTONS.get(msg.get("button"), 0)
        steps = [move] + ([{"type": "pointerDown" if event == "mousePressed" else "pointerUp", "button": button}]
                          if event != "mouseMoved" else [])  # fmt: skip
        source = {"type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"}, "actions": steps}
    elif kind == "wheel":
        scroll = {"type": "scroll", "x": x, "y": y, "deltaX": round(float(msg.get("deltaX") or 0)),
                  "deltaY": round(float(msg.get("deltaY") or 0)), "origin": "viewport", "duration": 0}  # fmt: skip
        source = {"type": "wheel", "id": "wheel", "actions": [scroll]}
    elif kind == "touch" and event in ("touchStart", "touchMove", "touchEnd", "touchCancel"):
        steps = {"touchStart": [move, {"type": "pointerDown", "button": 0}], "touchMove": [move]}.get(
            event, [{"type": "pointerUp", "button": 0}])  # fmt: skip
        source = {"type": "pointer", "id": f"finger{int(msg.get('id') or 0)}", "parameters": {"pointerType": "touch"},
                  "actions": steps}  # fmt: skip
    elif kind == "key" and event in ("keyDown", "keyUp"):
        key = str(msg.get("key") or "")
        value = key if len(key) == 1 else KEYS.get(key)
        if not value:
            return None
        return [{"type": "key", "id": "keyboard", "actions": [{"type": event, "value": value}]}]
    elif kind == "text":
        typed = [{"type": t, "value": ch} for ch in str(msg.get("text") or "")[:4096] for t in ("keyDown", "keyUp")]
        return [{"type": "key", "id": "keyboard", "actions": typed}] if typed else None
    else:
        return None
    held = [k for bit, k in MODIFIERS if int(msg.get("modifiers") or 0) & bit]
    if not held:
        return [source]
    pause = [{"type": "pause", "duration": 0}]
    keys = ([{"type": "keyDown", "value": k} for k in held] + pause * len(source["actions"])
            + [{"type": "keyUp", "value": k} for k in held])  # fmt: skip
    source["actions"] = pause * len(held) + source["actions"] + pause * len(held)
    return [{"type": "key", "id": "keyboard", "actions": keys}, source]


def trust_file(trust: dict, directory: str) -> str:
    """LDS_TLS_ALLOW's file (win/0018): each host's line, then the PEM of the one leaf certificate allowed for it."""
    path = Path(directory) / "trust.pem"
    with path.open("w", encoding="ascii", newline="\n") as f:
        f.writelines(f"{host}\n{pem.strip()}\n" for host, pem in trust.items())
    return str(path)


class WebDriverError(RuntimeError):
    def __init__(self, message: str, error: str | None) -> None:
        super().__init__(message)
        self.error = error  # WebDriver's error code ("javascript error", "no such window", ...)


class WebDriver:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"
        # never through the session's proxy: its http_proxy/https_proxy are in this process's environment (for WebKit)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method: str, path: str, body=None, timeout: float = 120):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,  # noqa: S310 (this WebDriver's URL)
                                     headers={"Content-Type": "application/json"})  # fmt: skip
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}").get("value")
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read()).get("value") or {}
            except ValueError:
                err = {}
            raise WebDriverError(err.get("message") or err.get("error") or f"WebDriver answered {e.code}",
                                 err.get("error")) from e  # fmt: skip


_JOB = None  # the job's handle, open for this process's life


def kill_with_this_process(affinity: int = 0) -> None:
    """Windows: this runner and every process it starts (WebDriver, MiniBrowser, WebKit's) in one job object that ends
    when the runner does, killed on a timeout included: the Windows form of runner.py's own process group. `affinity`:
    a mask of the logical CPUs the job's processes may run on (lds.platform.cpu_affinity), 0 for all."""
    global _JOB
    if sys.platform != "win32" or _JOB is not None:
        return
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]  # fmt: skip

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_ulonglong * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]  # fmt: skip

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if affinity:
        info.BasicLimitInformation.LimitFlags |= 0x10  # JOB_OBJECT_LIMIT_AFFINITY
        info.BasicLimitInformation.Affinity = affinity
    if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # extended limits
        k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())
        _JOB = job


DUTY_PERIOD = 0.01  # s: each 10 ms the run's processes run 1/rate of it (cap_cpu)


def cap_cpu(cpu_rate: float | None) -> None:
    """`cpu_rate` (lds.platform.cpu_quota, above 1): the job's processes but this runner (WebDriver, MiniBrowser,
    WebKit's) run 1/rate of every 10 ms and are suspended for the rest (duty_cycle), the form of runner.py's cgroup and
    of Chromium's DevTools throttling, which suspends its renderer's main thread for (rate-1)/rate of each 200 us
    (ThreadCPUThrottler). Not the job's hard CPU cap (JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP): Windows enforces it over
    a long interval, so work of tens of milliseconds ran unthrottled (x1.2 at rate 9: the control set's benchmarks).
    Started once MiniBrowser is up: WebDriver gives the browser seconds to connect, which a throttled start missed
    ("127.0.0.1:port is not reachable"), and the quota is for the pages, as Chrome's CPU throttling is."""
    if not cpu_rate or cpu_rate <= 1:
        return
    if _JOB is None:
        raise OSError(0, "no job object holds the run's processes")
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                              ctypes.c_void_p]  # fmt: skip

    class Ids(ctypes.Structure):  # JOBOBJECT_BASIC_PROCESS_ID_LIST, room for 256 processes
        _fields_ = [("assigned", wintypes.DWORD), ("listed", wintypes.DWORD), ("ids", ctypes.c_size_t * 256)]

    def pids() -> list[int]:
        ids = Ids()
        if not k32.QueryInformationJobObject(_JOB, 3, ctypes.byref(ids), ctypes.sizeof(ids), None):
            return []
        return [pid for pid in ids.ids[: ids.listed] if pid != os.getpid()]

    threading.Thread(target=duty_cycle, args=(float(cpu_rate), pids), daemon=True).start()


def duty_cycle(rate: float, pids, stop: threading.Event | None = None, period: float = DUTY_PERIOD) -> None:
    """Until `stop`: the processes `pids()` lists (looked up again every quarter second) run period/rate of each period
    and are suspended for the rest (NtSuspendProcess, NtResumeProcess; every suspension resumed)."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    nt = ctypes.WinDLL("ntdll")
    nt.NtSuspendProcess.argtypes = nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
    handles: dict[int, int] = {}
    run, looked = period / rate, 0.0
    due = time.perf_counter()
    while not (stop and stop.is_set()):
        if due - looked >= 0.25:
            for pid in pids():
                if pid not in handles and (h := k32.OpenProcess(0x0800, False, pid)):  # PROCESS_SUSPEND_RESUME
                    handles[pid] = h
            looked = due
        due += run
        time.sleep(max(0.0, due - time.perf_counter()))
        held = list(handles.values())
        for h in held:
            nt.NtSuspendProcess(h)
        try:
            due += period - run
            time.sleep(max(0.0, due - time.perf_counter()))
        finally:
            for h in held:
                nt.NtResumeProcess(h)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    try:
        req = json.loads(sys.stdin.readline() or "{}")
    except ValueError as e:
        return answer({"ok": False, "error": f"bad request json: {e}"})
    bin_dir = Path(req.get("bin") or os.environ.get("LDS_WEBKIT_BIN") or ".")
    if not (bin_dir / "WebDriver.exe").is_file() or not (bin_dir / "MiniBrowser.exe").is_file():
        return answer({"ok": False, "error": f"webkit unavailable: no WebDriver.exe and MiniBrowser.exe in {bin_dir}"})
    lib, missing = patch_check(bin_dir, req.get("markers") or ())
    if missing:
        return answer({"ok": False, "lib": lib, "missing": missing})
    action = req.get("action", "evaluate")
    refused = [k for k in UNSUPPORTED if req.get(k)]
    if refused:
        return answer({"ok": False, "error": f"not yet on the Windows port: {', '.join(refused)}"})

    kill_with_this_process()
    port = free_port()
    child_env = {**os.environ, **minibrowser_env(req)}
    scratch = Path(tempfile.mkdtemp(prefix="lds-webkit-"))
    child_env["LDS_WEBKIT_DATA_DIR"] = str(scratch / "data")  # win/0012: the run's own website data, as on Linux
    child_env["LDS_VIEW_ACTIVE"] = "1"  # win/0013: the device's frontmost browser (WebDriver's window is hidden)
    if not req.get("visible"):  # win/0022: the compositor draws offscreen (no swap chain without a desktop)
        child_env["LDS_VIEW_OFFSCREEN"] = "1"
    child_env["LDS_AUTOMATION_SCREENSHOTS"] = "1"  # win/0013: at CSS pixels, a full-document one (screenshot())
    child_env["LDS_AUTOMATION_USER_GESTURE"] = "1"  # win/0013: a script is a user gesture, as WebKitGTK's API runs it
    child_env["LDS_AUTOMATION_HIDDEN"] = "1"  # win/0025: navigator.webdriver false, as on WebKitGTK (no WebDriver)
    terminated = scratch / "terminated"  # 0006: why a web process ended, as WebKitGTK's web-process-terminated
    child_env["LDS_MINIBROWSER_TERMINATED"] = str(terminated)
    if req.get("trust"):
        child_env["LDS_TLS_ALLOW"] = trust_file(req["trust"], scratch)  # win/0018: the engine takes those only
    driver = subprocess.Popen([str(bin_dir / "WebDriver.exe"), f"--port={port}"], env=child_env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    wd = WebDriver(port)
    timeout_ms = int(req.get("timeout_ms", 20000))
    sid = None
    out: dict = {"ok": True}
    try:
        for _ in range(100):  # WebDriver listens within a second or two
            try:
                wd.call("GET", "/status", timeout=2)
                break
            except (OSError, RuntimeError):
                time.sleep(0.1)
        caps = {"capabilities": {"alwaysMatch": {
            "webkit:browserOptions": {"binary": str(bin_dir / "MiniBrowser.exe"), "args": ["--automation"]},
            "timeouts": {"script": timeout_ms, "pageLoad": timeout_ms}}}}  # fmt: skip
        sid = wd.call("POST", "/session", caps)["sessionId"]  # MiniBrowser opens at the device's window (0006)
        try:
            cap_cpu(req.get("cpu_rate"))
        except OSError as e:  # a CPU quota this host refuses: never run a page unthrottled
            raise RuntimeError(f"the CPU quota could not be set: {e}") from e
        wd.call("POST", f"/session/{sid}/url", {"url": str(req.get("url") or "about:blank")})
        if int(req.get("settle_ms", 0)) > 0:
            time.sleep(int(req["settle_ms"]) / 1000)
        script = str(req.get("script") or "")
        if action == "serve":
            serve(wd, sid, window_sizes(req)[0])
            out = None
        elif action == "screenshot":
            out["png_base64"] = screenshot(wd.call, sid, full_page=True)  # runner.py's: the whole document
        else:
            ok, value = evaluate(wd.call, sid, script, action == "call_async", timeout_ms / 1000 + 30)
            out = {"ok": True, "result": value} if ok else {"ok": False, "error": value}
    except (OSError, RuntimeError, KeyError, TypeError) as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        # a crashed web process ends the run with its reason, as runner.py's; a dying one fails the call first
        for _ in range(10 if out is not None and not out.get("ok") else 1):
            if terminated.exists():
                out = {"ok": False, "error": f"web process crashed: {terminated.read_text(encoding='ascii').strip()}"}
                break
            time.sleep(0.05)
        if sid:
            with contextlib.suppress(OSError, RuntimeError):
                wd.call("DELETE", f"/session/{sid}", timeout=20)
        driver.kill()
        driver.wait()
        for _ in range(50):  # WebKit's processes let go of the run's website data a moment after the session ends
            shutil.rmtree(scratch, ignore_errors=True)
            if not scratch.exists():
                break
            time.sleep(0.1)
    if out is not None:
        answer(out)


def screenshot(call, sid: str, full_page: bool) -> str:
    """runner.py's snapshot at CSS pixels (win/0013's LDS_AUTOMATION_SCREENSHOTS): the visible view, or the whole
    document (the document element's screenshot; WebDriver's own clips to the viewport)."""
    if not full_page:
        return call("GET", f"/session/{sid}/screenshot")
    root = call("POST", f"/session/{sid}/element", {"using": "css selector", "value": ":root"})
    return call("GET", f"/session/{sid}/element/{next(iter(root.values()))}/screenshot")


def evaluate(call, sid: str, script: str, is_async: bool, timeout: float = 120):
    """runner.py's evaluate (an expression) or call_async (an async function body) on WebDriver: (ok, result|error).
    `timeout`: the HTTP call's, past the request's own script timeout (WebDriver's, timeout_ms): a long page (a 4096²
    canvas encoded seven times) ran out of the 120 s default first."""
    if is_async:
        body = ("const done = arguments[arguments.length - 1];"
                f"(async function () {{\n{script}\n}})().then("
                "(v) => done({ok: true, v: v === undefined ? 'undefined' : String(v)}),"
                "(e) => done({ok: false, e: String(e)}));")  # fmt: skip
        try:
            got = call("POST", f"/session/{sid}/execute/async", {"script": body, "args": []}, timeout)
        except WebDriverError as e:  # the wrapper runs nothing before the body parses: its one JavaScript error
            if e.error != "javascript error":
                raise
            return False, f"SyntaxError: {e}"
        return (True, got["v"]) if got.get("ok") else (False, got.get("e"))
    # the error as the page names it ("SyntaxError: ..."), as runner.py's; WebDriver's message alone has no name
    body = ("try { const v = (0, eval)(arguments[0]); return {ok: true, v: v === undefined ? 'undefined' : v}; }"
            " catch (e) { return {ok: false, e: String(e)}; }")  # fmt: skip
    got = call("POST", f"/session/{sid}/execute/sync", {"script": body, "args": [script]}, timeout)
    return (True, to_string(got["v"])) if got.get("ok") else (False, got.get("e"))


def serve(wd: WebDriver, sid: str, viewport: dict) -> None:
    """runner.py's "serve" on WebDriver: stdin messages drive the page until "close" or end of input; frames (the
    viewport's PNG, at the page's pixel ratio) every 200 ms while someone watches and the page changed, a "url" message
    after each navigation the page or a message made."""
    lock, out_lock, stop = threading.Lock(), threading.Lock(), threading.Event()

    def call(method: str, path: str, body=None, timeout: float = 120):
        with lock:  # one WebDriver command at a time
            return wd.call(method, path, body, timeout)

    def emit(msg: dict) -> None:
        with out_lock:
            answer(msg)

    cast = {"on": False, "last": ""}
    url = [call("GET", f"/session/{sid}/url")]
    meta = {"deviceWidth": viewport["width"], "deviceHeight": viewport["height"]}

    def watch() -> None:
        while not stop.wait(0.2):
            try:
                now = call("GET", f"/session/{sid}/url", timeout=30)
                if now != url[0]:
                    url[0] = now
                    emit({"type": "url", "url": now})
                if cast["on"] and (png := call("GET", f"/session/{sid}/screenshot", timeout=30)) != cast["last"]:
                    cast["last"] = png
                    emit({"type": "frame", "format": "png", "data": png, "metadata": meta})
            except (OSError, RuntimeError):  # a frame missed while the page navigates
                continue

    threading.Thread(target=watch, daemon=True).start()
    emit({"type": "started", "url": url[0]})
    error = ""
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        try:
            if kind == "close":
                break
            if kind == "screencast":
                cast["on"], cast["last"] = bool(msg.get("on")), ""  # a new viewer gets the current frame
            elif kind == "navigate" and str(msg.get("url") or "").startswith(("http://", "https://")):
                call("POST", f"/session/{sid}/url", {"url": str(msg["url"])})
            elif kind == "reload":
                call("POST", f"/session/{sid}/refresh", {})
            elif kind == "evaluate":
                ok, value = evaluate(call, sid, str(msg.get("script") or ""), bool(msg.get("async")))
                emit(
                    {"type": "result", "id": msg.get("id"), "ok": ok, **({"result": value} if ok else {"error": value})}
                )
            elif kind == "screenshot":
                png = screenshot(call, sid, full_page=bool(msg.get("full_page")))
                emit({"type": "screenshot", "id": msg.get("id"), "png_base64": png})
            elif (actions := input_actions(msg)) is not None:
                call("POST", f"/session/{sid}/actions", {"actions": actions})
        except (OSError, RuntimeError, KeyError, TypeError) as e:
            if kind == "evaluate":
                emit({"type": "result", "id": msg.get("id"), "ok": False, "error": f"{type(e).__name__}: {e}"})
            elif kind == "screenshot":
                emit({"type": "screenshot", "id": msg.get("id"), "error": f"{type(e).__name__}: {e}"})
            elif kind in ("navigate", "reload"):
                error = f"{type(e).__name__}: {e}"
    stop.set()
    emit({"type": "exit", "error": error})


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        found_lib, absent = patch_check(Path(os.environ.get("LDS_WEBKIT_BIN") or "."), sys.argv[2:])
        answer({"lib": found_lib, "missing": absent})
    else:
        main()
