"""The WebKit backend on Windows (native/webkit/win, runner_win.py): the runner's own helpers and refusals, and the
backend's Windows branch (its environment, fonts and prefix), checked on any host."""

import io
import json
import os
import sys
from pathlib import Path

import pytest

from lds.runtime import webkit
from lds.runtime.webkit import runner_win


def test_results_read_as_javascripts_own_strings():
    assert [runner_win.to_string(v) for v in ("a", True, False, None, 6, 6.0, 1.5)] == [
        "a", "true", "false", "null", "6", "6", "1.5"]  # fmt: skip


def test_minibrowser_gets_the_profiles_values_through_its_variables():
    req = {"env": {"user_agent": "UA", "languages": ["de-DE", "de"]}, "switches": {"WebGLEnabled": True, "Gamepad": False},
           "proxy": "socks5://127.0.0.1:9", "bypass": ["127.0.0.1:8790"],
           "settings": {"serif-font-family": "Times New Roman", "default-font-size": 16}}  # fmt: skip
    assert runner_win.minibrowser_env(req) == {"LDS_MINIBROWSER_VIEWPORT": "1024,768", "LDS_MINIBROWSER_OUTER": "1024,768",
        "LDS_MINIBROWSER_USER_AGENT": "UA", "LDS_MINIBROWSER_LANGUAGES": "de-DE,de",
        "LDS_MINIBROWSER_SWITCHES": "WebGLEnabled=1,Gamepad=0,GamepadEnabled=0",
        "LDS_MINIBROWSER_FONTS": "serif-font-family=Times New Roman;default-font-size=16",
        "LDS_MINIBROWSER_PROXY": "socks5h://127.0.0.1:9", "LDS_MINIBROWSER_PROXY_BYPASS": "127.0.0.1:8790"}  # fmt: skip
    window = {"LDS_MINIBROWSER_VIEWPORT": "1024,768", "LDS_MINIBROWSER_OUTER": "1024,768"}
    assert runner_win.minibrowser_env({}) == window
    assert runner_win.minibrowser_env({"mock_capture": True})["LDS_MINIBROWSER_SWITCHES"] == (
        "MockCaptureDevicesEnabled=1")  # fmt: skip
    assert runner_win.minibrowser_env({"env": {"device_scale_factor": 3}}) == {"LDS_MINIBROWSER_SCALE": "3.0", **window}
    assert runner_win.minibrowser_env({"env": {"timezone": "Asia/Tokyo"}}) == {
        "LDS_MINIBROWSER_TIMEZONE": "Asia/Tokyo", **window}  # fmt: skip
    # runner.py's window: the view at the inner size, the outer window (the bars above it) at least as big
    phone = {"env": {"screen": {"width": 402, "height": 874}},
             "window": {"inner": {"width": 402, "height": 760}, "outer": {"width": 402, "height": 874}}}  # fmt: skip
    got = runner_win.minibrowser_env(phone)
    assert (got["LDS_MINIBROWSER_VIEWPORT"], got["LDS_MINIBROWSER_OUTER"]) == ("402,760", "402,874")
    assert (
        runner_win.minibrowser_env({"env": {"screen": {"width": 402, "height": 874}}})["LDS_MINIBROWSER_OUTER"]
        == "402,874"
    )
    assert "LDS_MINIBROWSER_TRUST_PROXY" not in runner_win.minibrowser_env({"trust_proxy": True})  # only with a proxy
    # curl's socks5:// and socks4:// resolve names on this host; the proxy gets them, as from libsoup
    assert runner_win.minibrowser_env({"proxy": "socks4://h:1"})["LDS_MINIBROWSER_PROXY"] == "socks4a://h:1"
    assert runner_win.minibrowser_env({"proxy": "http://h:1"})["LDS_MINIBROWSER_PROXY"] == "http://h:1"
    assert (
        runner_win.minibrowser_env({"trust_proxy": True, "proxy": "http://127.0.0.1:9"})["LDS_MINIBROWSER_TRUST_PROXY"]
        == "1"
    )
    assert runner_win.minibrowser_env({
        "permissions": {"geolocation": "granted", "notifications": "prompt"}, "message_handlers": ["a", "b"],
        "env": {"geolocation": {"latitude": 35.68, "longitude": 139.69}}}) == {
        "LDS_MINIBROWSER_PERMISSIONS": "geolocation=granted,notifications=prompt",
        "LDS_MINIBROWSER_GEOLOCATION": "35.68,139.69,50.0", "LDS_MINIBROWSER_MESSAGE_HANDLERS": "a,b", **window}  # fmt: skip


def test_trust_is_one_leaf_per_host_in_the_engines_file(tmp_path):
    pem = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
    path = runner_win.trust_file({"a.example": pem, "b.example": pem}, str(tmp_path))
    assert Path(path).read_text() == f"a.example\n{pem}b.example\n{pem}"


def test_a_library_without_the_lds_patches_is_refused(tmp_path):
    (tmp_path / "WebKit2.dll").write_bytes(b"\0LDS_NAVIGATOR_PLATFORM\0")
    (tmp_path / "WebCore.dll").write_bytes("LDS_SCREEN_WIDTH".encode("utf-16-le"))
    lib, missing = runner_win.patch_check(tmp_path, ["LDS_NAVIGATOR_PLATFORM", "LDS_SCREEN_WIDTH", "LDS_NOT_THERE"])
    assert lib.endswith("WebKit2.dll") and missing == ["LDS_NOT_THERE"]


def run(monkeypatch, capsys, req):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(req) + "\n"))
    runner_win.main()
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_what_the_windows_runner_cannot_apply_yet_is_refused_never_run_without(tmp_path, monkeypatch, capsys):
    for exe in ("WebDriver.exe", "MiniBrowser.exe"):
        (tmp_path / exe).write_bytes(b"")
    base = {"bin": str(tmp_path), "url": "about:blank"}
    assert (
        "no WebDriver.exe" in run(monkeypatch, capsys, {"url": "about:blank", "bin": str(tmp_path / "none")})["error"]
    )
    for extra, word in (({"cgroup": "/sys/fs/cgroup/x"}, "cgroup"),):
        out = run(monkeypatch, capsys, {**base, **extra})
        assert out["ok"] is False and word in out["error"] and "not yet on the Windows port" in out["error"], out


def test_the_backends_windows_branch(monkeypatch, tmp_path):
    assert "LDS_WEBRTC_UDP_RELAY" in webkit.required_markers()  # this host's (Linux) library has every patch
    # the Windows port's (ABSENT and MAC are set at import: a Mac running this test has its own)
    monkeypatch.setattr(webkit, "WINDOWS", True)
    monkeypatch.setattr(webkit, "MAC", False)
    monkeypatch.setattr(webkit, "ABSENT", webkit.WINDOWS_ABSENT)
    assert set(webkit.PATCH_MARKERS) - set(webkit.required_markers()) == set(webkit.WINDOWS_ABSENT) & set(
        webkit.PATCH_MARKERS)  # fmt: skip
    monkeypatch.setenv("PATH", "C:\\Windows")
    env = webkit.runner_env(tmp_path)
    assert env["LDS_WEBKIT_BIN"] == str(tmp_path / "bin") and env["PATH"].startswith(str(tmp_path / "bin"))
    assert "GST_PLUGIN_SYSTEM_PATH_1_0" not in env  # a build without GStreamer
    (tmp_path / "gstreamer" / "bin").mkdir(parents=True)  # win/0015: the prefix's own GStreamer and only its plugins
    env = webkit.runner_env(tmp_path)
    assert env["PATH"].split(os.pathsep)[:2] == [str(tmp_path / "bin"), str(tmp_path / "gstreamer" / "bin")]
    assert env["GST_PLUGIN_SYSTEM_PATH_1_0"] == str(tmp_path / "gstreamer" / "lib" / "gstreamer-1.0")
    assert "LDS_CA_BUNDLE" not in env
    (tmp_path / "cacert.pem").write_text("")  # win/0018: the manifest's CA bundle
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    env = webkit.runner_env(tmp_path)  # also the ICE agent's OpenSSL roots (TURN over TLS, 0082)
    assert env["LDS_CA_BUNDLE"] == env["SSL_CERT_FILE"] == str(tmp_path / "cacert.pem")
    monkeypatch.setenv("SSL_CERT_FILE", "C:\\ca\\own.pem")  # this host's own store stays
    assert "SSL_CERT_FILE" not in webkit.runner_env(tmp_path)
    # Safari's families where Windows has them, else its metric-compatible fonts, else its generic family
    have = ["Arial", "Times New Roman", "Courier New", "Papyrus", "Segoe UI Emoji"]
    got = webkit.windows_font_settings({"platform": "MacIntel"}, have)
    assert (got["serif-font-family"], got["sans-serif-font-family"], got["monospace-font-family"]) == (
        "Times New Roman", "Arial", "Courier New")  # fmt: skip
    assert got["fantasy-font-family"] == "Papyrus" and got["cursive-font-family"] == "Comic Sans MS"
    assert got["pictograph-font-family"] == "Segoe UI Emoji" and got["default-font-size"] == 16
    assert (
        webkit.windows_font_settings({"platform": "MacIntel"}, ["Arial"])["pictograph-font-family"] == "Times New Roman"
    )
    assert webkit.windows_families() == [] or sys.platform == "win32"  # the registry exists on Windows only
    # the prefixes LDS finds on Windows: lds-webkit-<version> under %ProgramData%\LDS, the newest build
    monkeypatch.delenv(webkit.PREFIX_ENV, raising=False)
    monkeypatch.setattr(webkit, "WIN_OPT", tmp_path)
    for name, when in (("lds-webkit-2.54.2", "2026-11-01T00:00:00Z"), ("lds-webkit-2.54.3", "2026-11-26T00:00:00Z")):
        (tmp_path / name).mkdir()
        (tmp_path / name / webkit.MANIFEST).write_text(json.dumps({"built_at": when}))
    assert webkit.prefix() == Path(tmp_path / "lds-webkit-2.54.3")


def test_the_live_views_input_becomes_webdriver_actions():
    move = {"type": "pointerMove", "x": 10, "y": 21, "origin": "viewport", "duration": 0}
    mouse = {"type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"}}
    assert runner_win.input_actions({"type": "mouse", "event": "mouseMoved", "x": 10.2, "y": 20.6}) == [
        {**mouse, "actions": [move]}]  # fmt: skip
    assert runner_win.input_actions({"type": "mouse", "event": "mousePressed", "x": 10, "y": 21, "button": "right"}) == [
        {**mouse, "actions": [move, {"type": "pointerDown", "button": 2}]}]  # fmt: skip
    # a finger is a touch pointer of its own: touch events, not mouse ones
    finger = {"type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"}}
    assert runner_win.input_actions({"type": "touch", "event": "touchStart", "id": 1, "x": 10, "y": 21}) == [
        {**finger, "actions": [move, {"type": "pointerDown", "button": 0}]}]  # fmt: skip
    assert runner_win.input_actions({"type": "touch", "event": "touchEnd", "id": 1})[0]["actions"] == [
        {"type": "pointerUp", "button": 0}]  # fmt: skip
    assert runner_win.input_actions({"type": "wheel", "x": 5, "y": 6, "deltaY": 120})[0]["actions"][0]["deltaY"] == 120
    assert runner_win.input_actions({"type": "key", "event": "keyDown", "key": "Enter"}) == [
        {"type": "key", "id": "keyboard", "actions": [{"type": "keyDown", "value": "\ue007"}]}]  # fmt: skip
    assert runner_win.input_actions({"type": "key", "event": "keyDown", "key": "F13"}) is None
    assert len(runner_win.input_actions({"type": "text", "text": "ab"})[0]["actions"]) == 4
    assert runner_win.input_actions({"type": "navigate"}) is None
    # held modifiers (the live view's bits) are down around the pointer's steps, tick by tick
    keys, pointer = runner_win.input_actions(
        {"type": "mouse", "event": "mousePressed", "x": 10, "y": 21, "modifiers": 8}
    )
    assert [a["type"] for a in keys["actions"]] == ["keyDown", "pause", "pause", "keyUp"]
    assert [a["type"] for a in pointer["actions"]] == ["pause", "pointerMove", "pointerDown", "pause"]


def test_webdriver_is_reached_directly_not_through_the_sessions_proxy(monkeypatch):
    """The session's http_proxy/https_proxy are in the runner's environment (for WebKit): WebDriver's own calls on
    loopback never go through them."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Status(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"value": {"ready": true}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Status)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")  # nothing listens there
        assert runner_win.WebDriver(server.server_port).call("GET", "/status", timeout=5) == {"ready": True}
    finally:
        server.shutdown()


def test_evaluate_names_the_pages_errors_as_runner_py():
    """WebDriver's message has no error name: the sync script catches it in the page, the async wrapper's only
    synchronous JavaScript error is its body's syntax."""
    answers = iter([{"ok": True, "v": 2}, {"ok": False, "e": "TypeError: x is null"}])
    assert runner_win.evaluate(lambda *_a: next(answers), "s", "1 + 1", False) == (True, "2")
    assert runner_win.evaluate(lambda *_a: next(answers), "s", "x.y", False) == (False, "TypeError: x is null")

    def broken(error):
        def call(*_a):
            raise runner_win.WebDriverError("Unexpected end of script", error)

        return call

    assert runner_win.evaluate(broken("javascript error"), "s", "nope(", True) == (
        False, "SyntaxError: Unexpected end of script")  # fmt: skip
    with pytest.raises(runner_win.WebDriverError):
        runner_win.evaluate(broken("no such window"), "s", "1", True)


def test_a_full_page_screenshot_is_the_document_elements():
    calls = []

    def call(method, path, body=None):
        calls.append((method, path, body))
        return {"element-6066-11e4-a52f-4f735a0be5a2": "e1"} if path.endswith("/element") else "PNG"

    assert runner_win.screenshot(call, "s", full_page=False) == "PNG" and calls == [
        ("GET", "/session/s/screenshot", None)
    ]
    calls.clear()
    assert runner_win.screenshot(call, "s", full_page=True) == "PNG"
    assert calls == [("POST", "/session/s/element", {"using": "css selector", "value": ":root"}),
                     ("GET", "/session/s/element/e1/screenshot", None)]  # fmt: skip


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows duty cycle (NtSuspendProcess)")
def test_a_cpu_quota_is_a_duty_cycle_that_slows_short_work_by_the_rate():
    """lds.platform.cpu_quota on Windows: the rate itself, which runner_win runs as a duty cycle of the job's
    processes (1/rate of every 10 ms): a process spinning 100 ms of CPU at a time takes about rate times as long, as
    the control set's short benchmarks must (the job's hard CPU cap let them run at x1.2 at rate 9)."""
    import subprocess
    import threading

    from lds.platform import cpu_quota

    with cpu_quota.cpu_quota(3) as quota:
        assert quota == 3.0
    spin = ("import time\nfor _ in range(4):\n    t, c = time.perf_counter(), time.thread_time()\n"
            "    while time.thread_time() - c < 0.1: pass\n    print(time.perf_counter() - t, flush=True)")  # fmt: skip
    python = getattr(sys, "_base_executable", sys.executable)  # a venv's python.exe starts it as another process
    child = subprocess.Popen([python, "-c", spin], stdout=subprocess.PIPE, text=True)
    stop = threading.Event()
    duty = threading.Thread(target=runner_win.duty_cycle, args=(4.0, lambda: [child.pid], stop))
    duty.start()
    try:
        walls = sorted(float(line) for line in child.stdout)
    finally:
        stop.set()
        duty.join()
        child.wait(30)
    assert len(walls) == 4 and 2.5 <= walls[1] / 0.1 <= 6, walls  # x4, with the 15.6 ms CPU clock's grain


def test_the_windows_build_takes_build_shs_apple_icu():
    """win/ports/icu builds the Apple ICU source build.sh builds for Linux, with build.sh's data, and build.cmd overlays
    it on vcpkg's ICU."""
    native = Path(__file__).resolve().parents[2] / "native/webkit"
    build_sh = (native / "build.sh").read_text()
    port = (native / "win/ports/icu/portfile.cmake").read_text()
    for name in ("APPLE_ICU_TAG", "APPLE_ICU_COMMIT"):
        value = build_sh.split(f"\n{name}=")[1].split()[0]
        assert f"set({name} {value})" in port, name
    assert "LDS_APPLE_ICU_DATA" in port and "APPLE_ICU_DATA_SHA256" in port
    cmd = (native / "win/build.cmd").read_text()
    assert r"set VCPKG_OVERLAY_PORTS=%~dp0ports" in cmd and "VCPKG_KEEP_ENV_VARS=LDS_APPLE_ICU_DATA" in cmd
