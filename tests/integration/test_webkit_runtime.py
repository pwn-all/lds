"""WebKit backend: engine selection (always) and a real WebKitGTK launch (when the host can run it).

The launches need the LDS WebKitGTK prefix (native/webkit/build.sh: /opt/lds-webkitgtk-*, or LDS_WEBKIT_PREFIX):
without one, or with a stock library, they fail with the reason (the backend refuses it), and they skip only on a host
without WebKitGTK. Every value LDS sets is a parameter of the engine, checked on the page and in a dedicated worker.
LDS_STOCK_WEBKIT_LIB (a directory holding the distribution's libwebkit2gtk-4.1.so.0) adds the check that the backend
refuses the stock library; LDS is never compared with it."""

import contextlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import webkit
from tests.conftest import is_web_process, stock_webkit_or_skip

# the port's own navigator.platform without parameters (Win32, MacIntel, Linux x86_64)
STOCK_PLATFORM = {"win32": "Win", "darwin": "Mac"}.get(sys.platform, "Linux")

SAFARI = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Safari/605.1.15"
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
needs_webkit = pytest.mark.usefixtures("webkit_engine")  # patched WebKitGTK, else fail (stock) or skip (none)

# What a realm sees of the parameters; `native`: the getters are the engine's own, not a script's.
SURFACE = (
    "({platform: navigator.platform, cores: navigator.hardwareConcurrency,"
    " standalone: ('standalone' in navigator) ? navigator.standalone : 'absent',"
    " audioSession: ('audioSession' in navigator), AudioSession: typeof AudioSession,"
    " native: ['platform', 'hardwareConcurrency', 'standalone', 'audioSession'].every(function (k) {"
    "   var d = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(navigator), k);"
    "   return !d || /\\[native code\\]/.test(Function.prototype.toString.call(d.get)); })})"
)


def webgl(kind: str = "webgl") -> str:
    """WebGL strings in a realm (a canvas on the page, an OffscreenCanvas in a worker; null where it has no WebGL)."""
    return (
        "(function () { var gl = (self.document ? document.createElement('canvas') : new OffscreenCanvas(8, 8))"
        f" .getContext('{kind}'); if (!gl) return null;"
        " var dbg = gl.getExtension('WEBGL_debug_renderer_info'), ext = gl.getSupportedExtensions();"
        " return {vendor: gl.getParameter(gl.VENDOR), renderer: gl.getParameter(gl.RENDERER),"
        " listed: ext.indexOf('WEBGL_debug_renderer_info') >= 0, dbg: !!dbg,"
        " shaders: ext.indexOf('WEBGL_debug_shaders') >= 0 || !!gl.getExtension('WEBGL_debug_shaders'),"
        " unmaskedVendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(0x9245),"
        " unmaskedRenderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(0x9246)}; })()"
    )


DEJAVU = ["DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono"]
# three families of this host for the font-set test (Windows has no DejaVu: three of its own fonts)
HOST_FAMILIES = ["Verdana", "Georgia", "Consolas"] if sys.platform == "win32" else DEJAVU
# Which of DEJAVU and HOST_FAMILIES a realm's 2D canvas can use (a width probe against the generic families).
FONTS = (
    "(function () { var c = new OffscreenCanvas(8, 8).getContext('2d'), g = ['monospace', 'serif', 'sans-serif'];"
    " var w = function (f) { c.font = '72px ' + f; return c.measureText('mmmmmmmmmmlli1WwQ@#').width; };"
    " var b = g.map(w); return __FAMILIES__.filter(function (f) {"
    "   return g.some(function (x, i) { return w(JSON.stringify(f) + ',' + x) !== b[i]; }); }); })()"
).replace("__FAMILIES__", json.dumps(list(dict.fromkeys(DEJAVU + HOST_FAMILIES))))
# The engine surface a page sees without parameters: UA, every property name on the window, navigator and document
# prototype chains (one per compiled-in feature: speechSynthesis, getGamepads, ...), the CSS properties a style
# declaration has and a computed style lists (one per compiled-in property: -webkit-touch-callout, ...) and the WebGL
# answers.
def page_and_worker(env: dict, expr: str = SURFACE, **params) -> dict:
    """`expr` evaluated on the page and in a dedicated worker, with the profile `env` and engine `params` applied."""
    worker = "self.postMessage(" + expr + ")"
    page = (
        "<!doctype html><meta charset=utf8><script>window.__w='pending';"
        "try{var b=new Blob([" + json.dumps(worker) + "],{type:'text/javascript'});"
        "var w=new Worker(URL.createObjectURL(b));w.onmessage=function(e){window.__w=e.data};}"
        "catch(e){window.__w='ERR:'+e}</script>"
    )
    script = "JSON.stringify({main: " + expr + ", worker: window.__w})"
    url = "data:text/html," + urllib.parse.quote(page)
    out = webkit.run(env, url, script=script, settle_ms=1500, timeout_ms=30000, **params)
    r = json.loads(out["result"])
    assert r["worker"] != "pending" and not str(r["worker"]).startswith("ERR:"), r
    return r


def test_engine_selection():
    assert webkit.wants_webkit("webkit")
    assert not webkit.wants_webkit("blink")
    assert not webkit.wants_webkit(None)


@needs_webkit
def test_webkit_applies_identity_and_keeps_the_safari_engine_surface():
    env = {"user_agent": SAFARI, "platform": "MacIntel", "timezone": "Europe/Vienna"}
    script = (
        "JSON.stringify({ua:navigator.userAgent, platform:navigator.platform, vendor:navigator.vendor,"
        " productSub:navigator.productSub, tz:Intl.DateTimeFormat().resolvedOptions().timeZone,"
        " hasUAData:('userAgentData' in navigator), battery:(typeof navigator.getBattery),"
        " netinfo:('connection' in navigator), standalone:('standalone' in navigator) ? navigator.standalone : 'absent',"
        " audioSession:('audioSession' in navigator),"
        " webkit3d:!!document.createElement('canvas').getContext('webkit-3d')})"
    )
    # macOS Safari has navigator.audioSession and navigator.standalone (false in a tab); LDS passes the engine both
    r = json.loads(webkit.run(env, "about:blank", script=script, standalone=False, audio_session=True)["result"])
    # the profile identity is applied
    assert "Version/27.2 Safari" in r["ua"]
    assert r["platform"] == "MacIntel"
    assert r["vendor"] == "Apple Computer, Inc."
    assert r["productSub"] == "20030107"
    assert r["tz"] == "Europe/Vienna"
    # ...the real WebKit engine surface is native — exactly what Blink cannot reproduce
    assert r["hasUAData"] is False
    assert r["battery"] == "undefined"
    assert r["netinfo"] is False
    assert r["webkit3d"] is True
    # ...and the Apple-only surface is the patched engine's own (native/webkit 0003/0004), exactly as the device had it
    assert r["audioSession"] is True
    assert r["standalone"] is False


@needs_webkit
def test_webkit_screenshots_a_page_at_the_device_resolution():
    import base64

    env = {"user_agent": SAFARI, "platform": "MacIntel", "screen": {"width": 1024, "height": 768}}
    out = webkit.run(env, "about:blank", action="screenshot", settle_ms=150, timeout_ms=30000)
    png = base64.b64decode(out["png_base64"])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"  # a real PNG (the pycairo surface converter worked)


@needs_webkit
def test_webkit_sets_navigator_platform_natively_in_workers():
    """Patched WebKitGTK (native/webkit 0001) applies navigator.platform from LDS_NAVIGATOR_PLATFORM in every realm,
    so a Web Worker reports the device value too."""
    r = page_and_worker({"user_agent": SAFARI, "platform": "MacIntel"})
    assert r["main"]["platform"] == "MacIntel" and r["worker"]["platform"] == "MacIntel", r


@needs_webkit
def test_webkit_parameters_apply_natively_on_the_page_and_in_a_worker():
    """iPhone: cores (0002), navigator.standalone (0003) and navigator.audioSession (0004) are engine parameters.
    Native getters on the page; the worker sees the same cores and, as on iOS Safari, has neither standalone nor
    audioSession (WorkerNavigator lacks them)."""
    env = {"user_agent": IPHONE, "platform": "iPhone", "hardware_concurrency": 6}
    r = page_and_worker(env, standalone=False, audio_session=True)
    main, worker = r["main"], r["worker"]
    assert isinstance(worker, dict), r
    assert (main["platform"], main["cores"], worker["platform"], worker["cores"]) == ("iPhone", 6, "iPhone", 6), r
    assert main["standalone"] is False and main["audioSession"] is True and main["AudioSession"] == "function", r
    assert main["native"] is True and worker["native"] is True, r  # no script-defined getters anywhere
    assert worker["standalone"] == "absent" and worker["audioSession"] is False, r
    assert worker["AudioSession"] == "undefined", r
    # a home-screen web app reports true
    assert page_and_worker({"platform": "iPhone"}, standalone=True)["main"]["standalone"] is True


@needs_webkit
def test_webkit_without_parameters_is_stock():
    """Unset parameters: none of the LDS surface appears and WebKit's own values stay (page and worker)."""
    r = page_and_worker({})
    stock_cores = 4 if (os.cpu_count() or 1) < 8 else 8  # WebKit's own clamp
    for realm in (r["main"], r["worker"]):
        assert realm["platform"].startswith(STOCK_PLATFORM) and realm["cores"] == stock_cores, r
        assert realm["standalone"] == "absent" and realm["audioSession"] is False, r
        assert realm["AudioSession"] == "undefined", r
    stock_gl = {"vendor": "WebKit", "renderer": "WebKit WebGL", "listed": True, "dbg": True, "shaders": True,
                "unmaskedVendor": "Apple Inc.", "unmaskedRenderer": "Apple GPU"}  # fmt: skip
    gl = page_and_worker({}, webgl())
    assert gl["main"] == stock_gl and gl["worker"] in (None, stock_gl), gl  # None: no WebGL in a worker


@needs_webkit
def test_webkit_empty_parameters_are_unset(monkeypatch):
    """An empty LDS_* variable is the same as an unset one (stock behaviour), for every parameter."""
    for name in ("LDS_NAVIGATOR_PLATFORM", "LDS_HARDWARE_CONCURRENCY", "LDS_NAVIGATOR_STANDALONE",
                 "LDS_NAVIGATOR_AUDIO_SESSION", "LDS_WEBGL_MASKED", "LDS_WEBGL_VENDOR", "LDS_WEBGL_RENDERER",
                 "LDS_WEBGL_UNMASKED_VENDOR", "LDS_WEBGL_UNMASKED_RENDERER"):  # fmt: skip
        monkeypatch.setenv(name, "")
    r = json.loads(webkit.run({}, "about:blank", script="JSON.stringify({s: " + SURFACE + ", gl: " + webgl() + "})")["result"])
    assert r["s"]["platform"].startswith(STOCK_PLATFORM) and r["s"]["standalone"] == "absent", r
    assert r["s"]["audioSession"] is False and r["s"]["AudioSession"] == "undefined", r
    assert r["gl"]["listed"] is True and r["gl"]["shaders"] is True and r["gl"]["vendor"] == "WebKit", r


def fake_prefix(tmp_path: Path, lib_from: Path, real: Path, *, runtime: bool = True) -> Path:
    """A prefix with a copy of the library `lib_from` and a manifest with its SHA-256; `runtime`: also the real
    prefix's JavaScriptCore, typelibs and GStreamer WebRTC library (a stock library runs with the host's). Its web
    process is the real prefix's (that path is compiled in) and loads the library of LD_LIBRARY_PATH."""
    data = json.loads((real / webkit.MANIFEST).read_text())
    where = tmp_path / "prefix"
    (where / "lib").mkdir(parents=True)
    for f in (real / "lib").iterdir() if runtime else ():
        if not f.name.startswith("libwebkit2gtk-4.1.so"):
            (where / "lib" / f.name).symlink_to(f)
    shutil.copy(lib_from, where / data["lib"])
    (where / "lib" / "libwebkit2gtk-4.1.so.0").symlink_to(Path(data["lib"]).name)
    data["lib_sha256"] = webkit.binary_sha256(where / data["lib"])
    (where / webkit.MANIFEST).write_text(json.dumps(data))
    return where


@needs_webkit
def test_webkit_backend_refuses_the_stock_library(monkeypatch, tmp_path):
    """Project rule: stock WebKitGTK is not supported. Without an LDS prefix the backend is unavailable and
    says why; a prefix whose library is stock (its manifest matches, the LDS patch markers are missing) too; nothing
    runs on either."""
    stock = stock_webkit_or_skip()
    real = webkit.prefix()
    assert real is not None and webkit.status()[0] == "ok"
    monkeypatch.setattr(webkit, "OPT", tmp_path / "none")
    monkeypatch.delenv(webkit.PREFIX_ENV, raising=False)
    state, why = webkit.status()
    assert state == "stock" and not webkit.available() and "no LDS WebKitGTK prefix" in why, (state, why)
    assert "native/webkit/build.sh" in why, why
    with pytest.raises(webkit.WebKitUnavailable, match="no LDS WebKitGTK prefix"):
        webkit.run({}, "about:blank")
    where = fake_prefix(tmp_path, Path(stock) / "libwebkit2gtk-4.1.so.0", real, runtime=False)
    monkeypatch.setenv(webkit.PREFIX_ENV, str(where))
    state, why = webkit.status()
    assert state == "stock" and str(where) in why and "LDS_NOISE_KEY" in why and "native/webkit" in why, why
    with pytest.raises(webkit.WebKitUnavailable, match="not the LDS-patched library"):
        webkit.run({}, "about:blank")


@needs_webkit
def test_webkit_backend_refuses_a_library_replaced_under_a_running_lds(monkeypatch, tmp_path):
    """A long-running LDS (lds.service) whose prefix library is replaced (by hand, or by a stock one): status() probes
    the replaced file again and refuses it (its lds-webkit.json names another SHA-256), and a runner refuses the stock
    library it loads even when status() was not asked."""
    stock = stock_webkit_or_skip()
    real = webkit.prefix()
    assert real is not None and webkit.status()[0] == "ok"
    where = fake_prefix(tmp_path, Path(webkit.status()[1]), real)  # the patched library this test runs on
    monkeypatch.setenv(webkit.PREFIX_ENV, str(where))
    lib = where / json.loads((where / webkit.MANIFEST).read_text())["lib"]
    assert webkit.status() == ("ok", str(lib))
    platform = "JSON.stringify(navigator.platform)"
    assert json.loads(webkit.run({"platform": "iPhone"}, "about:blank", script=platform)["result"]) == "iPhone"
    shutil.copy(Path(stock) / "libwebkit2gtk-4.1.so.0", tmp_path / "new")
    os.replace(tmp_path / "new", lib)  # how dpkg and install(1) put a library in place
    for jsc in (where / "lib").glob("libjavascriptcoregtk*"):  # the stock library runs with the host's
        jsc.unlink()
    state, why = webkit.status()
    assert state == "unverified" and str(lib) in why and "replaced" in why, (state, why)
    monkeypatch.setattr(webkit, "status", lambda: ("ok", str(lib)))  # a status() answered before the swap
    with pytest.raises(webkit.WebKitUnavailable, match=r"not the LDS-patched library.*LDS_NOISE_KEY"):
        webkit.run({"platform": "iPhone", "hardware_concurrency": 6, "noise": "profile", "noise_seed": "5a" * 16},
                   "about:blank", script=platform)  # fmt: skip


@needs_webkit
def test_webkit_audio_session_is_the_apple_api():
    """navigator.audioSession: an AudioSession EventTarget whose type starts "auto" and keeps what the page sets."""
    script = (
        "(function () { var a = navigator.audioSession, t0 = a.type; a.type = 'playback'; var t1 = a.type;"
        " a.type = 'no-such-type'; return JSON.stringify({t0: t0, t1: t1, t2: a.type, same: a === navigator.audioSession,"
        " tag: Object.prototype.toString.call(a), target: a instanceof EventTarget, proto: a instanceof AudioSession,"
        " state: 'state' in a}); })()"
    )
    r = json.loads(webkit.run({}, "about:blank", script=script, audio_session=True)["result"])
    assert r == {"t0": "auto", "t1": "playback", "t2": "playback", "same": True, "tag": "[object AudioSession]",
                 "target": True, "proto": True, "state": False}  # fmt: skip


@needs_webkit
@pytest.mark.parametrize("kind", ["webgl", "webgl2"])
def test_webkit_gpu_identity_is_a_parameter(kind, monkeypatch):
    """GPU identity (0005, as Chromium 0006) in WebGL 1 and 2: device strings reported, WEBGL_debug_shaders hidden with
    an unmasked renderer; masked is WebKit's own "Apple Inc."/"Apple GPU" with both extensions offered, as in Safari
   ; LDS_WEBGL_MASKED itself still hides WEBGL_debug_renderer_info. A worker gets the same where it has WebGL."""
    ident = {"mode": "device", "vendor": "LDS Vendor", "renderer": "LDS Renderer", "unmasked_vendor": "LDS GPU Inc.",
             "unmasked_renderer": "Apple M2 GPU"}  # fmt: skip
    r = page_and_worker({"webgl_identity": ident}, webgl(kind))
    gl = r["main"]
    assert (gl["vendor"], gl["renderer"]) == ("LDS Vendor", "LDS Renderer"), gl
    assert (gl["unmaskedVendor"], gl["unmaskedRenderer"]) == ("LDS GPU Inc.", "Apple M2 GPU"), gl
    assert gl["listed"] is True and gl["shaders"] is False, gl  # a translated shader would name the host's backend
    assert r["worker"] in (None, gl), r
    r = page_and_worker({"webgl_identity": {"mode": "masked"}}, webgl(kind))
    gl = r["main"]
    assert gl["listed"] is True and gl["dbg"] is True and gl["shaders"] is True, gl
    assert (gl["unmaskedVendor"], gl["unmaskedRenderer"]) == ("Apple Inc.", "Apple GPU"), gl
    assert r["worker"] in (None, gl), r
    monkeypatch.setenv("LDS_WEBGL_MASKED", "1")  # the patch's own masked parameter, which LDS no longer passes
    r = page_and_worker({}, webgl(kind))
    gl = r["main"]
    assert gl["listed"] is False and gl["dbg"] is False, gl
    assert gl["unmaskedVendor"] is None and gl["unmaskedRenderer"] is None, gl  # INVALID_ENUM: no value
    assert (gl["vendor"], gl["renderer"], gl["shaders"]) == ("WebKit", "WebKit WebGL", True), gl  # nothing else changes
    assert r["worker"] in (None, gl), r


@needs_webkit
def test_webkit_font_set_is_the_profiles_fontconfig():
    """The profile's font set reaches the web process as FONTCONFIG_FILE, as on Chromium: a family outside it is
    visible neither on the page nor in a worker, and the Device Lab probe (on its page, as a session runs it) sees the
    same. A profile with three of this host's families shows them; one with two of them shows only those (a session
    without a set has macOS's preset, which shows no family of this host under its own name)."""
    from lds.devicelab.engines import _CapturePage, probe_script

    wide = page_and_worker({"fonts": {"families": HOST_FAMILIES, "aliases": {}}}, FONTS)
    if wide["main"] != HOST_FAMILIES:
        pytest.skip(f"needs {', '.join(HOST_FAMILIES)} as this host's fonts (Linux: fonts-dejavu)")
    assert wide["worker"] == wide["main"], wide
    env = {"fonts": {"families": HOST_FAMILIES[:2], "aliases": {}}}
    r = page_and_worker(env, FONTS)
    assert r["main"] == r["worker"] == HOST_FAMILIES[:2], r
    page = _CapturePage()
    try:
        out = webkit.run(env, page.probe_url(), action="call_async", script=probe_script(env))
    finally:
        page.shutdown()
        page.server_close()
    seen = [f for f in json.loads(out["result"])["fonts.families"] if f in DEJAVU + HOST_FAMILIES]
    assert seen == HOST_FAMILIES[:2], seen


AUDIO = (
    "const a = new AudioContext(); const out = {channels: a.destination.maxChannelCount, rate: a.sampleRate};"
    " const o = a.createOscillator(); o.connect(a.destination); o.start(); await new Promise((r) => setTimeout(r, 300));"
    " o.stop(); await a.close(); return JSON.stringify(out);"
)


@needs_webkit
def test_webkit_audio_without_a_host_audio_server():
    """A page that asks for the audio output (AudioContext: GStreamer enumerates the audio sinks) and plays no
    longer takes the web process down: the session has its own PulseAudio server, and the planned channel count
    reaches AudioContext through WebKitGTK's stock WEBKIT_GST_MAX_NUMBER_OF_AUDIO_OUTPUT_CHANNELS. Patch 0025
    applies the requested sample rate; earlier builds use 44100 Hz."""
    env = {"audio_output": {"sample_rate": 48000, "channels": 6}}
    planned = json.loads(webkit.run(env, "about:blank", action="call_async", script=AUDIO)["result"])
    rate = 48000 if "audio_sample_rate" in webkit.features() else 44100
    assert planned == {"channels": 6, "rate": rate}, planned
    own = json.loads(webkit.run({}, "about:blank", action="call_async", script=AUDIO)["result"])
    assert own["rate"] == 44100, own  # no crash; the count is WebKitGTK's own (0: the server's sink has a range)


@needs_webkit
def test_a_crashed_web_process_ends_the_run_with_the_reason(monkeypatch):
    """The runner reports a web process that dies (here: killed) at once, not as a timeout or a JS error."""
    import psutil

    mark = uuid.uuid4().hex
    monkeypatch.setenv("LDS_TEST_RUN", mark)  # inherited by this run's processes only

    def kill_web_process() -> None:
        time.sleep(3)  # loaded and waiting in the page
        for p in psutil.process_iter(["name"]):
            with contextlib.suppress(psutil.Error):
                web = is_web_process(p.info["name"])
                if web and p.environ().get("LDS_TEST_RUN") == mark:
                    p.kill()  # SIGKILL; TerminateProcess on Windows

    threading.Thread(target=kill_web_process, daemon=True).start()
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="web process crashed: crashed"):
        webkit.run({}, "about:blank", action="call_async", script="await new Promise((r) => setTimeout(r, 25000))",
                   timeout_ms=40000)  # fmt: skip
    assert time.monotonic() - started < 20


@needs_webkit
@pytest.mark.parametrize(
    ("path", "title"),
    [("/redirect", "end"), ("/later", "end"), ("/download", "download"), ("/file", None), ("/refused", None)],
)
def test_a_load_the_page_replaces_is_not_a_failed_load(path, title):
    """A script that navigates on before the load is over ends on the page it goes to, a download leaves the page;
    no page at all (the address is a file, nothing listens there) is an error."""
    pages = {
        "/redirect": "<title>start</title><img src=/slow><script>location.href = '/end'</script>",
        "/later": "<title>start</title><img src=/slow><script>setTimeout(() => location.href = '/end', 50)</script>",
        "/download": "<title>download</title><img src=/slow><script>location.href = '/file'</script>",
        "/end": "<title>end</title>",
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/slow":
                time.sleep(1)
            body = pages.get(self.path, "").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if self.path in pages else "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(ConnectionError):
                self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = 1 if path == "/refused" else server.server_port
        try:
            url = f"http://127.0.0.1:{port}{path}"
            if title is None:
                with pytest.raises(RuntimeError, match="load failed: "):
                    webkit.run({}, url, script="document.title", timeout_ms=15000)
            else:
                assert webkit.run({}, url, script="document.title", timeout_ms=15000)["result"] == title
        finally:
            server.shutdown()


@needs_webkit
def test_webkit_touch_pointer_and_hover_are_engine_parameters():
    """native/webkit 0007: an iPhone's maxTouchPoints, touch events and coarse pointer without hover on the page,
    and no maxTouchPoints in a worker (as in Safari); without the parameters the engine's own mouse values stay."""
    if "touch" not in webkit.features():
        pytest.skip(webkit.NO_TOUCH)
    probe = (
        "({points: navigator.maxTouchPoints, ontouch: self.document ? 'ontouchstart' in window : null,"
        " touchEvent: typeof TouchEvent, pointer: self.matchMedia ? ['fine', 'coarse', 'none'].find(function (p) {"
        " return matchMedia('(pointer: ' + p + ')').matches; }) : null,"
        " anyPointer: self.matchMedia ? matchMedia('(any-pointer: coarse)').matches : null,"
        " hover: self.matchMedia ? matchMedia('(hover: hover)').matches : null,"
        " anyHover: self.matchMedia ? matchMedia('(any-hover: hover)').matches : null})"
    )
    env = {"user_agent": IPHONE, "platform": "iPhone", "touch": True, "max_touch_points": 5}
    r = page_and_worker(env, probe, pointer="coarse", hover=False)
    main = r["main"]
    assert (main["points"], main["ontouch"], main["touchEvent"]) == (5, True, "function"), r
    assert (main["pointer"], main["anyPointer"], main["hover"], main["anyHover"]) == ("coarse", True, False, False), r
    assert "points" not in r["worker"], r  # as in Safari: WorkerNavigator has no maxTouchPoints
    stock = page_and_worker({}, probe)["main"]
    assert (stock["points"], stock["ontouch"], stock["pointer"], stock["hover"]) == (0, False, "fine", True), stock


FONT_PROBE = (
    "JSON.stringify((function () { var c = document.createElement('canvas').getContext('2d'),"
    " g = ['monospace', 'serif', 'sans-serif']; var w = function (f) { c.font = '72px ' + f;"
    " return c.measureText('mmmmmmmmmmlli1WwQ@#').width; }; var b = g.map(w);"
    " var seen = ['Bitstream Vera Sans Mono', 'Bitstream Vera Sans', 'LDS User Alias', 'DejaVu Sans'].filter("
    "   function (f) { return g.some(function (x, i) { return w(JSON.stringify(f) + ',' + x) !== b[i]; }); });"
    " var span = function (f) { var d = document.createElement('span'); d.style.fontFamily = f;"
    "   d.textContent = 'mmmmmmmmmmlli1WwQ@#'; document.body.append(d); var r = d.getBoundingClientRect().width;"
    "   d.remove(); return r; };"
    " return {seen: seen, standard: span(''), serif: span('serif'), sans: span('sans-serif')}; })())"
)


@needs_webkit
def test_webkit_session_fonts_are_closed_and_safari_defaults(monkeypatch, tmp_path):
    """No distribution alias (Bitstream Vera -> DejaVu) and no fontconfig of the service user's HOME reach the
    page; a profile's set hides every other host family; the standard font is Safari's (Times, a serif)."""
    if page_and_worker({"fonts": {"families": DEJAVU, "aliases": {}}}, FONTS)["main"] != DEJAVU:
        pytest.skip("needs the DejaVu fonts (fonts-dejavu), the distribution's aliases' targets")
    user = tmp_path / "config" / "fontconfig"
    user.mkdir(parents=True)
    (user / "fonts.conf").write_text(
        '<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd"><fontconfig><alias binding="same">'
        "<family>LDS User Alias</family><prefer><family>DejaVu Sans</family></prefer></alias></fontconfig>"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    page = "data:text/html,<body></body>"
    r = json.loads(webkit.run({}, page, script=FONT_PROBE)["result"])
    assert r["seen"] == [], r  # macOS's preset: no family of this host by its name, no alias, no user configuration
    assert r["standard"] == r["serif"] != r["sans"], r  # Safari's standard family is Times, a serif
    one = {"fonts": {"families": ["DejaVu Serif"], "aliases": {}}}
    assert json.loads(webkit.run(one, page, script=FONT_PROBE)["result"])["seen"] == []


@needs_webkit
@pytest.mark.skipif(webkit.MAC, reason="the Cocoa port has no fontconfig")
def test_webkit_a_face_is_found_only_under_the_sets_names():
    """A face's other family name (fontconfig gives one face several) is no family of the session unless the set
    lists it (scan rules, emulation.fontconfig_scan): WebKitGTK's local() looks the family up by that name and does
    not find it. local(), not a width probe: this host's faces with two names draw no Latin letters, and in a set of
    one family every generic is that family."""
    import subprocess

    from lds.platform import fontconfig

    fc = ["fc-list", "--format", "%{file}|%{family}\\n"]  # Windows: the prefix's library answers (no tool)
    out = subprocess.run(fc, capture_output=True, text=True).stdout if shutil.which("fc-list") else fontconfig.emulate(fc)[1]
    names = next((x.split("|")[1].split(",")[:2] for x in out.splitlines() if x.count("|") == 1 and "," in x
                  and any(Path(x.split("|")[0]).is_relative_to(d) for d in webkit.FONT_DIRS)), None)  # fmt: skip
    if names is None:
        pytest.skip("no installed face with two family names")
    probe = (
        f"var names = {json.dumps(names)}, out = {{}};"
        " for (var i = 0; i < names.length; i++) { out[names[i]] = false;"
        "   try { await new FontFace('p' + i, 'local(\"' + names[i] + '\")').load(); out[names[i]] = true; }"
        "   catch (e) {} }"
        " return JSON.stringify(out);"
    )
    page, first, extra = "data:text/html,<body></body>", *names

    def found(families: list[str]) -> dict[str, bool]:
        env = {"fonts": {"families": families, "aliases": {}}}
        return json.loads(webkit.run(env, page, action="call_async", script=probe)["result"])

    assert found([first]) == {first: True, extra: False}
    assert found(names) == {first: True, extra: True}


@needs_webkit
def test_webkit_a_substitute_font_is_not_found_under_its_own_name():
    """A device family the font library lacks renders with its substitute (the alias), but the substitute is not a
    family of the device: a page asking for it by name finds nothing (it was found: Liberation and DejaVu on every
    iPhone and Mac profile)."""
    sub = "Verdana" if webkit.WINDOWS else "DejaVu Sans"  # a family this host has (Windows has no DejaVu)
    env = {"fonts": {"families": ["Arial", "DejaVu Serif"], "aliases": {"Arial": sub}}}
    names = json.dumps(["Arial", sub, sub.lower().replace(" ", "")])
    probe = (
        "JSON.stringify((function () { var c = document.createElement('canvas').getContext('2d');"
        " var w = function (f) { c.font = '72px ' + f; return c.measureText('mmmmmmmmmmlli1WwQ@#').width; };"
        f" var b = w('serif'); return {names}.filter("
        "   function (f) { return w(JSON.stringify(f) + ', serif') !== b; }); })())"
    )
    assert json.loads(webkit.run(env, "data:text/html,<body></body>", script=probe)["result"]) == ["Arial"]


@needs_webkit
def test_webkit_runs_do_not_share_website_data():
    """Every run has its own HOME and XDG directories, so WebKit's website data (localStorage here) of one run
    is not in the next, nor in the service user's home."""

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><p>x</p>")

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    keep = "(function () { var o = localStorage.getItem('lds'); localStorage.setItem('lds', 'kept'); return String(o); })()"
    try:
        first = webkit.run({}, url, script=keep)
        second = webkit.run({}, url, script=keep)
    finally:
        server.shutdown()
    assert (first["result"], second["result"]) == ("null", "null")
